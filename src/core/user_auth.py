"""Xác thực tài khoản đa người dùng (RBAC Admin vs Member), ký session token & cô lập dữ liệu sở hữu."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl
from uuid import uuid4

from pydantic import BaseModel

from src.core.settings import PlatformSettings, get_settings
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.user_auth")

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,40}$")
_VALID_ROLES = {"admin", "member"}
_TOKEN_PREFIX = "iso1."
_PBKDF2_ROUNDS = 210_000


class UserPermissions(BaseModel):
    """Granular RBAC permissions synchronized across Web, API, Chat Tools, and Telegram."""

    can_use_chat: bool = True
    can_use_sales: bool = True
    can_export_sales_files: bool = True
    can_handoff_to_delivery: bool = True
    can_use_delivery: bool = True
    max_discount_pct: float = 10.0
    can_view_pricing_catalog: bool = True
    can_edit_pricing_catalog: bool = False
    can_view_all_users_data: bool = False
    can_manage_kb_and_users: bool = False


_ADMIN_LOCKED_FALSE_FIELDS: tuple[str, ...] = (
    "can_edit_pricing_catalog",
    "can_view_all_users_data",
    "can_manage_kb_and_users",
)
_MEMBER_BOOL_FIELDS: tuple[str, ...] = (
    "can_use_chat",
    "can_use_sales",
    "can_export_sales_files",
    "can_handoff_to_delivery",
    "can_use_delivery",
    "can_view_pricing_catalog",
)


def normalize_permissions_for_role(
    role: str,
    raw: dict[str, Any] | UserPermissions | str | None = None,
) -> UserPermissions:
    """Normalize permissions and hard-lock admin-only flags off for members."""
    if str(role or "member").strip().lower() == "admin":
        return UserPermissions(
            can_use_chat=True,
            can_use_sales=True,
            can_export_sales_files=True,
            can_handoff_to_delivery=True,
            can_use_delivery=True,
            max_discount_pct=100.0,
            can_view_pricing_catalog=True,
            can_edit_pricing_catalog=True,
            can_view_all_users_data=True,
            can_manage_kb_and_users=True,
        )
    data: dict[str, Any] = {}
    if isinstance(raw, UserPermissions):
        data = raw.model_dump()
    elif isinstance(raw, dict):
        data = dict(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {}

    defaults = UserPermissions()
    merged: dict[str, Any] = defaults.model_dump()
    for fname in _MEMBER_BOOL_FIELDS:
        if fname in data and data[fname] is not None:
            merged[fname] = bool(data[fname])
    raw_disc = data.get("max_discount_pct")
    if raw_disc is not None:
        try:
            merged["max_discount_pct"] = max(0.0, min(50.0, float(raw_disc)))
        except (TypeError, ValueError):
            merged["max_discount_pct"] = 10.0
    for locked in _ADMIN_LOCKED_FALSE_FIELDS:
        merged[locked] = False
    return UserPermissions(**merged)


@dataclass(frozen=True)
class AuthPrincipal:
    """Thông tin định danh & phạm vi sở hữu dữ liệu của người dùng đang thao tác."""

    user_id: str
    username: str
    display_name: str
    role: str
    telegram_user_id: str
    owner_keys: frozenset[str]
    primary_owner_id: str
    permissions: UserPermissions = field(default_factory=UserPermissions)
    organization_code: str = ""
    organization_name: str = ""

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def canonical_owner_id(self) -> str:
        return self.primary_owner_id

    @property
    def allowed_owner_ids(self) -> frozenset[str]:
        return self.owner_keys


def assert_owner_access(principal: AuthPrincipal, resource_owner_id: str) -> None:
    """Raise PermissionError if non-admin principal attempts to access another owner's resource."""
    if principal.is_admin:
        return
    clean_owner = str(resource_owner_id or "").strip()
    if not clean_owner or clean_owner not in principal.allowed_owner_ids:
        raise PermissionError("Bạn không có quyền truy cập dữ liệu của tài khoản khác.")


def assert_permission(principal: AuthPrincipal, perm_name: str) -> None:
    """Raise PermissionError if non-admin principal lacks the requested granular permission."""
    if principal.is_admin:
        return
    if not bool(getattr(principal.permissions, perm_name, False)):
        raise PermissionError(f"Tài khoản không được cấp quyền `{perm_name}`.")


ADMIN_PRINCIPAL = AuthPrincipal(
    user_id="admin",
    username="admin",
    display_name="Quản trị viên",
    role="admin",
    telegram_user_id="",
    owner_keys=frozenset({"admin"}),
    primary_owner_id="admin",
    permissions=normalize_permissions_for_role("admin", None),
)


def hash_password(plain: str) -> str:
    """Băm mật khẩu an toàn bằng PBKDF2-SHA256 kèm salt ngẫu nhiên 16 byte."""
    raw = str(plain or "")
    if len(raw) < 6:
        raise ValueError("Mật khẩu phải có ít nhất 6 ký tự.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), bytes.fromhex(salt), _PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt}${dk.hex()}"


def verify_password(plain: str, stored_hash: str) -> bool:
    """Kiểm tra mật khẩu thô khớp với chuỗi băm PBKDF2-SHA256 theo thời gian hằng số."""
    parts = str(stored_hash or "").split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        rounds = int(parts[1])
        salt_bytes = bytes.fromhex(parts[2])
        expected_hex = parts[3]
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", str(plain or "").encode("utf-8"), salt_bytes, max(10_000, rounds))
    return hmac.compare_digest(dk.hex(), expected_hex)


def _normalize_tg_id(tg_id: str | int | None) -> str:
    clean = str(tg_id or "").strip()
    if clean and not re.fullmatch(r"\d{3,20}", clean):
        raise ValueError("Telegram User ID chỉ được chứa chữ số (3–20 ký tự).")
    return clean


class UserAuthStore:
    """Kho tài khoản `platform_users` (chạy đồng nhất cả SQLite lẫn PostgreSQL)."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_db()

    def _init_db(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS platform_users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'member',
                    telegram_user_id TEXT NOT NULL DEFAULT '',
                    permissions_json TEXT NOT NULL DEFAULT '{}',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_platform_users_tg ON platform_users(telegram_user_id)")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_kv_state (
                    kv_key TEXT PRIMARY KEY,
                    kv_value TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
        self.db.ensure_column("platform_users", "permissions_json", "TEXT NOT NULL DEFAULT '{}'")
        self.db.ensure_column("platform_users", "organization_code", "TEXT NOT NULL DEFAULT ''")
        self.db.ensure_column("platform_users", "organization_name", "TEXT NOT NULL DEFAULT ''")
        try:
            with self.db.connect() as conn:
                conn.cursor().execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_platform_users_tg_unique "
                    "ON platform_users(telegram_user_id) "
                    "WHERE telegram_user_id IS NOT NULL AND telegram_user_id != ''"
                )
        except Exception as exc:
            logger.warning("Không thể tạo partial unique index idx_platform_users_tg_unique: %s", exc)

    @staticmethod
    def _resolve_org_display(db: DualDatabaseAdapter, org_code: str | None, org_name: str | None) -> tuple[str, str]:
        clean_code = re.sub(r"[^A-Z0-9_-]+", "", str(org_code or "").strip().upper())[:40]
        clean_name = str(org_name or "").strip()[:120]
        if not clean_code:
            return "", ""
        if not clean_name:
            try:
                row = db.fetchone(
                    "SELECT org_name FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
                    (clean_code,),
                )
                if row and str(row[0] or "").strip():
                    clean_name = str(row[0]).strip()
            except Exception as exc:
                logger.debug("Bỏ qua tra cứu tên tổ chức '%s': %s", clean_code, exc)
        return clean_code, clean_name or clean_code

    @staticmethod
    def _row_to_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        role = str(row[3] or "member")
        raw_perm = row[8] if len(row) > 8 else "{}"
        org_code = str(row[9] or "").strip().upper() if len(row) > 9 else ""
        org_name = str(row[10] or "").strip() if len(row) > 10 else ""
        perms = normalize_permissions_for_role(role, raw_perm)
        return {
            "user_id": str(row[0]),
            "username": str(row[1]),
            "display_name": str(row[2] or ""),
            "role": role,
            "telegram_user_id": str(row[4] or ""),
            "is_active": bool(row[5]),
            "created_at": str(row[6] or ""),
            "updated_at": str(row[7] or ""),
            "permissions": perms.model_dump(),
            "organization_code": org_code,
            "organization_name": org_name,
        }

    @staticmethod
    def to_principal(user_row: dict[str, Any]) -> AuthPrincipal:
        uid = str(user_row["user_id"])
        uname = str(user_row["username"]).strip()
        role = "admin" if user_row.get("role") == "admin" else "member"
        tg_id = str(user_row.get("telegram_user_id") or "").strip()
        canonical = f"usr:{uname}"
        keys = {canonical, uid}
        if tg_id:
            keys.update({f"tg:{tg_id}", f"TG-{tg_id}"})
        if role == "admin":
            keys.add("admin")
        perms = normalize_permissions_for_role(role, user_row.get("permissions"))
        return AuthPrincipal(
            user_id=uid,
            username=uname,
            display_name=str(user_row.get("display_name") or uname),
            role=role,
            telegram_user_id=tg_id,
            owner_keys=frozenset(keys),
            primary_owner_id=canonical,
            permissions=perms,
            organization_code=str(user_row.get("organization_code") or "").strip().upper(),
            organization_name=str(user_row.get("organization_name") or "").strip(),
        )

    def has_any_users(self) -> bool:
        row = self.db.fetchone("SELECT 1 FROM platform_users LIMIT 1")
        return row is not None

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT user_id, username, display_name, role, telegram_user_id, is_active, created_at, updated_at,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, '')
            FROM platform_users WHERE user_id = ?
            """,
            (str(user_id).strip(),),
        )
        return self._row_to_dict(row) if row else None

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT user_id, username, display_name, role, telegram_user_id, is_active, created_at, updated_at,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, '')
            FROM platform_users WHERE LOWER(username) = LOWER(?)
            """,
            (str(username or "").strip(),),
        )
        return self._row_to_dict(row) if row else None

    def get_user_by_telegram_id(self, tg_id: str | int) -> dict[str, Any] | None:
        clean_tg = str(tg_id or "").strip()
        if not clean_tg:
            return None
        row = self.db.fetchone(
            """
            SELECT user_id, username, display_name, role, telegram_user_id, is_active, created_at, updated_at,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, '')
            FROM platform_users WHERE telegram_user_id = ?
            ORDER BY updated_at DESC LIMIT 1
            """,
            (clean_tg,),
        )
        return self._row_to_dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT user_id, username, display_name, role, telegram_user_id, is_active, created_at, updated_at,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, '')
            FROM platform_users
            ORDER BY role ASC, username ASC
            """
        )
        return [self._row_to_dict(r) for r in rows]

    def list_active_telegram_ids(self) -> set[str]:
        rows = self.db.fetchall(
            "SELECT telegram_user_id FROM platform_users WHERE is_active = 1 AND telegram_user_id != ''"
        )
        return {str(r[0]).strip() for r in rows if str(r[0] or "").strip()}

    def create_user(
        self,
        *,
        username: str,
        password: str,
        display_name: str = "",
        role: str = "member",
        telegram_user_id: str | int = "",
        is_active: bool = True,
        permissions: dict[str, Any] | UserPermissions | None = None,
        organization_code: str = "",
        organization_name: str = "",
    ) -> dict[str, Any]:
        uname = str(username or "").strip()
        if not _USERNAME_RE.fullmatch(uname):
            raise ValueError("Username chỉ gồm chữ, số, `.`, `_`, `-` (3–40 ký tự).")
        clean_role = str(role or "member").strip().lower()
        if clean_role not in _VALID_ROLES:
            raise ValueError("Vai trò phải là `admin` hoặc `member`.")
        clean_tg = _normalize_tg_id(telegram_user_id)
        if self.get_user_by_username(uname) is not None:
            raise ValueError(f"Tên đăng nhập `{uname}` đã tồn tại.")
        if clean_tg and self.get_user_by_telegram_id(clean_tg) is not None:
            raise ValueError(f"Telegram ID `{clean_tg}` đã được gắn cho tài khoản khác.")

        norm_perms = normalize_permissions_for_role(clean_role, permissions)
        perms_json = json.dumps(norm_perms.model_dump(), ensure_ascii=False)
        org_code, org_name = self._resolve_org_display(self.db, organization_code, organization_name)
        pw_hash = hash_password(password)
        uid = f"USR-{uuid4().hex[:10].upper()}"
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO platform_users
            (user_id, username, display_name, password_hash, role, telegram_user_id, permissions_json, organization_code, organization_name, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, uname, str(display_name or uname).strip(), pw_hash, clean_role, clean_tg, perms_json, org_code, org_name, 1 if is_active else 0, now, now),
        )
        created = self.get_user_by_id(uid)
        assert created is not None
        return created

    def _resolve_updated_fields(
        self,
        user_id: str,
        cur_row: tuple[Any, ...],
        *,
        display_name: str | None,
        role: str | None,
        telegram_user_id: str | int | None,
        is_active: bool | None,
        new_password: str | None,
        permissions: dict[str, Any] | UserPermissions | None,
    ) -> tuple[str, str, str, int, str, str]:
        cur_username, cur_name, cur_role, cur_tg, cur_active, cur_hash, cur_perms_raw = cur_row
        next_name = (str(display_name).strip() or str(cur_username)) if display_name is not None else str(cur_name or "")
        next_role = self._validate_next_role(cur_role, role)
        next_tg = self._validate_next_tg(user_id, cur_tg, telegram_user_id)
        next_active = (1 if is_active else 0) if is_active is not None else int(cur_active or 0)
        next_hash = hash_password(new_password) if new_password else str(cur_hash or "")
        perm_source = permissions if permissions is not None else str(cur_perms_raw or "{}")
        next_perms_json = json.dumps(normalize_permissions_for_role(next_role, perm_source).model_dump(), ensure_ascii=False)
        return next_name, next_role, next_tg, next_active, next_hash, next_perms_json

    @staticmethod
    def _validate_next_role(cur_role: Any, role: str | None) -> str:
        if role is None:
            return str(cur_role or "member")
        clean_role = str(role).strip().lower()
        if clean_role not in _VALID_ROLES:
            raise ValueError("Vai trò phải là `admin` hoặc `member`.")
        return clean_role

    def _validate_next_tg(self, user_id: str, cur_tg: Any, telegram_user_id: str | int | None) -> str:
        if telegram_user_id is None:
            return str(cur_tg or "")
        next_tg = _normalize_tg_id(telegram_user_id)
        if next_tg:
            other = self.get_user_by_telegram_id(next_tg)
            if other is not None and other["user_id"] != user_id:
                raise ValueError(f"Telegram ID `{next_tg}` đã thuộc về tài khoản `{other['username']}`.")
        return next_tg

    def update_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        role: str | None = None,
        telegram_user_id: str | int | None = None,
        is_active: bool | None = None,
        new_password: str | None = None,
        permissions: dict[str, Any] | UserPermissions | None = None,
        organization_code: str | None = None,
        organization_name: str | None = None,
    ) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT username, display_name, role, telegram_user_id, is_active, password_hash,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, '')
            FROM platform_users WHERE user_id = ?
            """,
            (user_id,),
        )
        if row is None:
            return None
        next_name, next_role, next_tg, next_active, next_hash, next_perms_json = self._resolve_updated_fields(
            user_id,
            row[:7],
            display_name=display_name,
            role=role,
            telegram_user_id=telegram_user_id,
            is_active=is_active,
            new_password=new_password,
            permissions=permissions,
        )
        cur_org_code, cur_org_name = str(row[7] or ""), str(row[8] or "")
        if organization_code is not None:
            next_org_code, next_org_name = self._resolve_org_display(self.db, organization_code, organization_name)
        elif organization_name is not None:
            next_org_code, next_org_name = self._resolve_org_display(self.db, cur_org_code, organization_name)
        else:
            next_org_code, next_org_name = cur_org_code, cur_org_name
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            UPDATE platform_users
            SET display_name = ?, role = ?, telegram_user_id = ?, is_active = ?, password_hash = ?,
                permissions_json = ?, organization_code = ?, organization_name = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (next_name, next_role, next_tg, next_active, next_hash, next_perms_json, next_org_code, next_org_name, now, user_id),
        )
        return self.get_user_by_id(user_id)

    def delete_user(self, user_id: str) -> bool:
        if self.get_user_by_id(user_id) is None:
            return False
        self.db.execute("DELETE FROM platform_users WHERE user_id = ?", (str(user_id).strip(),))
        return True

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        settings: PlatformSettings | None = None,
    ) -> AuthPrincipal | None:
        uname = str(username or "").strip()
        pw = str(password or "")
        if not uname or not pw:
            return None
        row = self.db.fetchone(
            """
            SELECT user_id, username, display_name, role, telegram_user_id, is_active, created_at, updated_at,
                   COALESCE(permissions_json, '{}'), COALESCE(organization_code, ''), COALESCE(organization_name, ''), password_hash
            FROM platform_users WHERE LOWER(username) = LOWER(?)
            """,
            (uname,),
        )
        if row is not None:
            user_dict = self._row_to_dict(row[:11])
            if not user_dict["is_active"]:
                return None
            if not verify_password(pw, str(row[11] or "")):
                return None
            return self.to_principal(user_dict)

        cfg = settings or get_settings()
        env_pw = (cfg.access_password or "").strip()
        env_admin = (cfg.admin_username or "admin").strip() or "admin"
        if env_pw and uname.lower() == env_admin.lower() and hmac.compare_digest(pw.encode("utf-8"), env_pw.encode("utf-8")):
            return AuthPrincipal(
                user_id="admin",
                username=env_admin,
                display_name="Quản trị viên",
                role="admin",
                telegram_user_id="",
                owner_keys=frozenset({"admin"}),
                primary_owner_id="admin",
                permissions=normalize_permissions_for_role("admin", None),
            )
        return None

    def resolve_telegram_principal(
        self,
        tg_user_id: str | int,
        *,
        admin_ids: set[str],
        allowed_ids: set[str],
    ) -> AuthPrincipal | None:
        uid = str(tg_user_id or "").strip()
        if not uid:
            return None
        db_user = self.get_user_by_telegram_id(uid)
        if db_user is not None:
            if not db_user["is_active"]:
                return None
            is_admin = (uid in admin_ids) or (db_user["role"] == "admin")
            canonical = f"usr:{db_user['username']}"
            keys = {canonical, db_user["user_id"], f"tg:{uid}", f"TG-{uid}"}
            if is_admin:
                keys.add("admin")
            role = "admin" if is_admin else "member"
            perms = normalize_permissions_for_role(role, db_user.get("permissions"))
            return AuthPrincipal(
                user_id=db_user["user_id"],
                username=db_user["username"],
                display_name=db_user["display_name"] or db_user["username"],
                role=role,
                telegram_user_id=uid,
                owner_keys=frozenset(keys),
                primary_owner_id=canonical,
                permissions=perms,
                organization_code=str(db_user.get("organization_code") or "").strip().upper(),
                organization_name=str(db_user.get("organization_name") or "").strip(),
            )

        is_admin = uid in admin_ids
        if not (is_admin or (uid in allowed_ids)):
            return None
        keys = {f"tg:{uid}", f"TG-{uid}"}
        if is_admin:
            keys.add("admin")
        role = "admin" if is_admin else "member"
        return AuthPrincipal(
            user_id=f"tg:{uid}",
            username=f"tg_{uid}",
            display_name=f"Telegram {uid}",
            role=role,
            telegram_user_id=uid,
            owner_keys=frozenset(keys),
            primary_owner_id=f"tg:{uid}",
            permissions=normalize_permissions_for_role(role, None),
        )


def get_session_signing_secret(adapter: DualDatabaseAdapter | None = None) -> str:
    """Lấy hoặc tự sinh khóa ký Session Token và lưu bền trong `gateway_kv_state`."""
    s = get_settings()
    for raw in (s.gateway_hmac_secret, s.access_password):
        if raw and raw.strip():
            return hashlib.sha256(f"iso-session-key:{raw.strip()}".encode("utf-8")).hexdigest()

    db = adapter or DualDatabaseAdapter()
    try:
        with db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_kv_state (
                    kv_key TEXT PRIMARY KEY,
                    kv_value TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(db._adapt_sql("SELECT kv_value FROM gateway_kv_state WHERE kv_key = ?"), ("auth_signing_secret",))
            row = cur.fetchone()
            if row and str(row[0] or "").strip():
                return str(row[0]).strip()
            new_secret = secrets.token_hex(32)
            now = datetime.now().isoformat(timespec="seconds")
            cur.execute(
                db._adapt_sql("INSERT INTO gateway_kv_state (kv_key, kv_value, updated_at) VALUES (?, ?, ?)"),
                ("auth_signing_secret", new_secret, now),
            )
            return new_secret
    except Exception as exc:
        logger.warning("Không đọc/lưu được auth_signing_secret trong DB, dùng ephemeral fallback: %s", exc)
        return hashlib.sha256(str(s.sqlite_db_path).encode("utf-8")).hexdigest()


def issue_session_token(
    principal: AuthPrincipal,
    *,
    secret: str,
    ttl_seconds: int = 7 * 86400,
    now_ts: int | None = None,
) -> str:
    """Ký Session Token dạng `iso1.<b64url_json>.<hmac_hex32>` cho đăng nhập Web SPA."""
    now = int(now_ts if now_ts is not None else time.time())
    payload = {
        "uid": principal.user_id,
        "uname": principal.username,
        "role": principal.role,
        "tg": principal.telegram_user_id,
        "exp": now + max(300, int(ttl_seconds)),
    }
    raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{_TOKEN_PREFIX}{b64}.{sig}"


def verify_session_token(
    token: str,
    *,
    secret: str,
    store: UserAuthStore,
    now_ts: int | None = None,
) -> AuthPrincipal | None:
    """Xác thực HMAC & hạn token; đối chiếu lại DB với user thường để thu hồi tức thì khi khóa."""
    raw = str(token or "").strip()
    if not raw.startswith(_TOKEN_PREFIX):
        return None
    body = raw[len(_TOKEN_PREFIX) :]
    if "." not in body:
        return None
    b64, supplied_sig = body.rsplit(".", 1)
    expected_sig = hmac.new(secret.encode("utf-8"), b64.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(supplied_sig, expected_sig):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception as exc:
        logger.debug("Token payload không hợp lệ: %s", exc)
        return None
    now = int(now_ts if now_ts is not None else time.time())
    if int(payload.get("exp") or 0) < now:
        return None
    uid = str(payload.get("uid") or "").strip()
    if not uid:
        return None
    if uid == "admin":
        uname = str(payload.get("uname") or "admin")
        return AuthPrincipal(
            user_id="admin",
            username=uname,
            display_name="Quản trị viên",
            role="admin",
            telegram_user_id="",
            owner_keys=frozenset({"admin"}),
            primary_owner_id="admin",
            permissions=normalize_permissions_for_role("admin", None),
        )
    if uid.startswith("tg:"):
        tg_id = uid[3:].strip()
        if not tg_id:
            return None
        s = get_settings()
        allowed_ids = _parse_gateway_id_set(s.gateway_allowed_user_ids) | _parse_gateway_id_set(
            s.gateway_admin_user_ids
        )
        admin_ids = _resolve_gateway_admin_ids(s.gateway_admin_user_ids, allowed_ids)
        return store.resolve_telegram_principal(
            tg_id,
            admin_ids=admin_ids,
            allowed_ids=allowed_ids,
        )
    row = store.get_user_by_id(uid)
    if row is None or not row["is_active"]:
        return None
    return store.to_principal(row)


def _parse_gateway_id_set(raw: str) -> set[str]:
    return {p.strip() for p in (raw or "").replace(";", ",").split(",") if p.strip()}


def _resolve_gateway_admin_ids(raw_admin_ids: str, allowed_ids: set[str]) -> set[str]:
    explicit = _parse_gateway_id_set(raw_admin_ids)
    return explicit if explicit else set(allowed_ids)


def verify_telegram_webapp_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 3600,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Xác thực chữ ký HMAC-SHA256 `WebAppData` của Telegram Mini App (fail-closed)."""
    raw_init = str(init_data or "").strip()
    clean_token = str(bot_token or "").strip()
    if not raw_init or not clean_token:
        raise ValueError("Thiếu initData hoặc bot_token để xác thực Telegram Mini App.")

    raw_pairs = parse_qsl(raw_init, keep_blank_values=True)
    if not raw_pairs:
        raise ValueError("Telegram initData rỗng hoặc không đúng định dạng query string.")

    seen_keys: set[str] = set()
    supplied_hash = ""
    pairs: list[tuple[str, str]] = []
    param_map: dict[str, str] = {}
    for k, v in raw_pairs:
        if k in seen_keys:
            raise ValueError("Telegram initData chứa tham số trùng lặp.")
        seen_keys.add(k)
        if k == "hash":
            supplied_hash = str(v or "").strip().lower()
        else:
            pairs.append((k, v))
            param_map[k] = v

    if not supplied_hash:
        raise ValueError("Thiếu tham số hash trong Telegram initData.")

    # Chỉ loại bỏ `hash`, giữ nguyên `signature` và mọi trường khác theo chuẩn Telegram WebAppData
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs, key=lambda kv: kv[0]))
    secret_key = hmac.new(b"WebAppData", clean_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied_hash, expected_hash):
        raise ValueError("Chữ ký HMAC Telegram initData không hợp lệ.")

    raw_auth_date = param_map.get("auth_date")
    if raw_auth_date is None or not str(raw_auth_date).strip():
        raise ValueError("Thiếu auth_date trong Telegram initData.")
    try:
        auth_date = int(str(raw_auth_date).strip())
    except ValueError as exc:
        raise ValueError("auth_date trong Telegram initData không hợp lệ.") from exc

    now = int(now_ts if now_ts is not None else time.time())
    bounded_max_age = max(60, min(86400, int(max_age_seconds)))
    if auth_date > now + 60:
        raise ValueError("auth_date trong Telegram initData không hợp lệ (ở tương lai).")
    if now - auth_date > bounded_max_age:
        raise ValueError("Telegram initData đã hết hạn.")

    raw_user = param_map.get("user")
    if not raw_user:
        raise ValueError("Thiếu thông tin user trong Telegram initData.")
    try:
        user_obj = json.loads(raw_user)
    except Exception as exc:
        raise ValueError("Dữ liệu user JSON trong Telegram initData không hợp lệ.") from exc
    if not isinstance(user_obj, dict):
        raise ValueError("Dữ liệu user trong Telegram initData phải là object.")

    raw_uid = user_obj.get("id")
    if raw_uid is None or isinstance(raw_uid, bool) or isinstance(raw_uid, float):
        raise ValueError("user.id trong Telegram initData không hợp lệ.")
    if isinstance(raw_uid, str):
        clean_uid = raw_uid.strip()
        if not re.fullmatch(r"[0-9]+", clean_uid):
            raise ValueError("user.id trong Telegram initData phải là số nguyên dương.")
        int_id = int(clean_uid)
    elif isinstance(raw_uid, int):
        int_id = raw_uid
    else:
        raise ValueError("user.id trong Telegram initData không hợp lệ.")
    if int_id <= 0:
        raise ValueError("user.id trong Telegram initData phải lớn hơn 0.")
    tg_user_id = str(int_id)

    return {
        "tg_user_id": tg_user_id,
        "user": user_obj,
        "auth_date": auth_date,
        "start_param": str(param_map.get("start_param") or ""),
    }


_MEMBER_ANY_PATHS = {
    "/api/v1/auth/status",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/auth/me",
    "/api/v1/auth/change-password",
    "/api/v1/tg-webapp/auth",
    "/api/v1/tg-webapp/bootstrap",
}
_MEMBER_CHAT_GET_PATHS = {"/api/v1/rag/buckets", "/api/v1/memory/clients"}
_MEMBER_DELIVERY_GET_PATHS = {"/api/v1/projects"}
_MEMBER_DELIVERY_POST_PATHS = {
    "/api/v1/upload/org-pdf",
    "/api/v1/upload/flowchart-image",
    "/api/v1/upload/trainees",
    "/api/v1/plan",
}
_MEMBER_DELIVERY_GET_PREFIXES = ("/api/v1/stream/", "/api/v1/topology/", "/api/v1/download/")


def _is_sales_member_allowed(m: str, p: str, perms: UserPermissions) -> bool:
    if not perms.can_use_sales:
        return False
    if m == "GET" and (p.startswith("/api/v1/topology/") or (p.startswith("/api/v1/stream/") and p.endswith("/topology"))):
        return True
    if not p.startswith("/api/v1/sales"):
        return False
    if (
        p.startswith("/api/v1/sales/discount-approvals")
        or p.startswith("/api/v1/sales/traces")
        or p == "/api/v1/sales/evals"
        or p.startswith("/api/v1/sales/evals/")
        or p == "/api/v1/sales/rag/docs"
        or p.startswith("/api/v1/sales/rag/docs/")
        or p.startswith("/api/v1/sales/knowledge/reload")
    ):
        return False
    if p == "/api/v1/sales/pricing-catalog":
        return m == "GET" and perms.can_view_pricing_catalog
    if p.endswith("/handoff"):
        return perms.can_handoff_to_delivery
    if p.endswith("/finalize") or "/export" in p or "/files/" in p:
        return perms.can_export_sales_files
    if "/preview/" in p:
        return True
    if p in ("/api/v1/sales/mcp", "/api/v1/sales/a2a"):
        return True
    return True


def _is_chat_member_path(m: str, p: str) -> bool:
    if p == "/api/v1/conversations" or p.startswith("/api/v1/conversations/"):
        return True
    if m != "GET":
        return False
    return p in _MEMBER_CHAT_GET_PATHS or (p.startswith("/api/v1/chat-artifacts/") and p.endswith("/download"))


def _is_delivery_member_path(m: str, p: str) -> bool:
    if p.startswith("/api/v1/forms/"):
        return True
    if m == "GET":
        return p in _MEMBER_DELIVERY_GET_PATHS or p.startswith(_MEMBER_DELIVERY_GET_PREFIXES)
    if m == "POST":
        return p in _MEMBER_DELIVERY_POST_PATHS or p.startswith("/api/v1/execute/")
    return False


def _is_enterprise_member_allowed(m: str, p: str, perms: UserPermissions) -> bool:
    if p.startswith("/api/v1/enterprise/rbac/"):
        return False
    if p == "/api/v1/enterprise/pricing/items" and m != "GET":
        return False
    if p == "/api/v1/enterprise/knowledge/sync-drive-catalog":
        return False
    if p == "/api/v1/enterprise/capabilities/organizations" and m != "GET":
        return False
    if p.startswith("/api/v1/enterprise/knowledge/"):
        return bool(perms.can_use_chat or perms.can_use_sales or perms.can_use_delivery) if m == "GET" else perms.can_use_delivery
    if p.startswith("/api/v1/enterprise/capabilities/"):
        return bool(perms.can_use_chat or perms.can_use_sales or perms.can_use_delivery) if m == "GET" else perms.can_use_delivery
    if p.startswith("/api/v1/enterprise/pricing/") or p == "/api/v1/enterprise/quotes" or p.startswith("/api/v1/enterprise/quotes/"):
        return bool(perms.can_use_sales or perms.can_use_delivery)
    if p.startswith("/api/v1/enterprise/crm/"):
        return bool(perms.can_use_sales or perms.can_use_delivery)
    return False


def is_member_route_allowed(
    method: str,
    path: str,
    principal: AuthPrincipal | None = None,
) -> bool:
    """Fail-Closed Allowlist enforcing granular permissions for Member across Chat/Delivery/Sales."""
    m = str(method or "GET").upper()
    p = str(path or "").rstrip("/") or "/"
    if p in _MEMBER_ANY_PATHS:
        return True
    perms = principal.permissions if principal is not None else normalize_permissions_for_role("member", None)

    if _is_chat_member_path(m, p):
        return perms.can_use_chat
    if _is_delivery_member_path(m, p):
        return perms.can_use_delivery
    if p == "/api/v1/tg-webapp/hitl2" or p.startswith("/api/v1/tg-webapp/hitl2/"):
        return perms.can_use_delivery
    if p == "/api/v1/tg-webapp/hitl3" or p.startswith("/api/v1/tg-webapp/hitl3/"):
        return perms.can_use_delivery
    if p == "/api/v1/tg-webapp/sales" or p.startswith("/api/v1/tg-webapp/sales/"):
        return perms.can_use_sales
    if p.startswith("/api/v1/sales/"):
        return _is_sales_member_allowed(m, p, perms)
    if p.startswith("/api/v1/enterprise/"):
        return _is_enterprise_member_allowed(m, p, perms)
    return False


_STORE_SINGLETON: UserAuthStore | None = None


def get_user_auth_store() -> UserAuthStore:
    global _STORE_SINGLETON
    if _STORE_SINGLETON is None:
        _STORE_SINGLETON = UserAuthStore()
    return _STORE_SINGLETON


def reset_user_auth_store() -> None:
    global _STORE_SINGLETON
    _STORE_SINGLETON = None
