"""FastAPI Auth & Admin RBAC Routes (`username + password` login, session tokens & user management)."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from src.core.settings import get_settings
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    AuthPrincipal,
    get_session_signing_secret,
    get_user_auth_store,
    issue_session_token,
)

logger = logging.getLogger("iso_agent.auth_routes")
auth_router = APIRouter(prefix="/api/v1", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = ""
    password: str = Field(..., min_length=1)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6, max_length=128)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=6, max_length=128)
    display_name: str = Field(default="", max_length=100)
    role: Literal["admin", "member"] = "member"
    telegram_user_id: str = Field(default="", max_length=24)
    is_active: bool = True
    permissions: dict[str, Any] | None = None
    organization_code: str = Field(default="", max_length=40)
    organization_name: str = Field(default="", max_length=120)


class UpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    role: Literal["admin", "member"] | None = None
    telegram_user_id: str | None = Field(default=None, max_length=24)
    is_active: bool | None = None
    new_password: str | None = Field(default=None, min_length=6, max_length=128)
    permissions: dict[str, Any] | None = None
    organization_code: str | None = Field(default=None, max_length=40)
    organization_name: str | None = Field(default=None, max_length=120)


def _principal_to_json(p: AuthPrincipal) -> dict[str, Any]:
    return {
        "user_id": p.user_id,
        "username": p.username,
        "display_name": p.display_name,
        "role": p.role,
        "is_admin": p.is_admin,
        "telegram_user_id": p.telegram_user_id,
        "primary_owner_id": p.primary_owner_id,
        "canonical_owner_id": p.canonical_owner_id,
        "allowed_owner_ids": sorted(p.allowed_owner_ids),
        "permissions": p.permissions.model_dump(),
        "organization_code": p.organization_code,
        "organization_name": p.organization_name,
    }


def _require_admin(request: Request) -> AuthPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal):
        principal = ADMIN_PRINCIPAL
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Chỉ Quản trị viên (Admin) mới được phép truy cập chức năng này.")
    return principal


@auth_router.get("/auth/status")
def auth_status() -> dict[str, Any]:
    s = get_settings()
    store = get_user_auth_store()
    has_users = store.has_any_users()
    return {
        "auth_required": bool((s.access_password or "").strip()) or has_users,
        "has_users": has_users,
        "admin_username": (s.admin_username or "admin").strip() or "admin",
    }


@auth_router.post("/auth/login")
def auth_login(req: LoginRequest) -> dict[str, Any]:
    s = get_settings()
    store = get_user_auth_store()
    uname = (req.username or "").strip() or ((s.admin_username or "admin").strip() or "admin")
    principal = store.authenticate(uname, req.password, settings=s)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail="Sai tên đăng nhập hoặc mật khẩu (hoặc tài khoản đã bị vô hiệu hóa).",
        )
    secret = get_session_signing_secret(store.db)
    token = issue_session_token(principal, secret=secret)
    return {
        "ok": True,
        "token": token,
        "user": _principal_to_json(principal),
    }


@auth_router.get("/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal):
        principal = ADMIN_PRINCIPAL
    return {"user": _principal_to_json(principal)}


@auth_router.post("/auth/logout")
def auth_logout() -> dict[str, Any]:
    return {"ok": True}


@auth_router.post("/auth/change-password")
def auth_change_password(req: ChangePasswordRequest, request: Request) -> dict[str, Any]:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal) or principal.user_id == "admin":
        raise HTTPException(
            status_code=400,
            detail="Tài khoản Quản trị mặc định quản lý mật khẩu qua `ACCESS_PASSWORD` trong `.env`.",
        )
    store = get_user_auth_store()
    verified = store.authenticate(principal.username, req.current_password)
    if verified is None:
        raise HTTPException(status_code=401, detail="Mật khẩu hiện tại không đúng.")
    try:
        store.update_user(principal.user_id, new_password=req.new_password)
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.OperationalError as exc:
        logger.warning("DB tạm bận khi đổi mật khẩu '%s': %s", principal.username, exc)
        raise HTTPException(
            status_code=503,
            detail="Cơ sở dữ liệu đang bận xử lý tác vụ khác. Vui lòng thử lại sau vài giây.",
        ) from exc
    return {"ok": True, "message": "Đã cập nhật mật khẩu thành công."}


@auth_router.get("/admin/users")
def admin_list_users(request: Request) -> dict[str, Any]:
    _require_admin(request)
    s = get_settings()
    store = get_user_auth_store()
    available_orgs: list[dict[str, Any]] = []
    try:
        from src.crm.org_pricing_catalog_service import list_pricing_catalog_orgs

        available_orgs = list_pricing_catalog_orgs(store.db)
    except Exception as exc:
        logger.debug("Bỏ qua tải danh sách tổ chức cho admin/users: %s", exc)
    return {
        "users": store.list_users(),
        "available_organizations": available_orgs,
        "env_admin_username": (s.admin_username or "admin").strip() or "admin",
        "gateway_allowed_user_ids": [x.strip() for x in (s.gateway_allowed_user_ids or "").replace(";", ",").split(",") if x.strip()],
        "gateway_admin_user_ids": [x.strip() for x in (s.gateway_admin_user_ids or "").replace(";", ",").split(",") if x.strip()],
    }


@auth_router.post("/admin/users")
def admin_create_user(req: CreateUserRequest, request: Request) -> dict[str, Any]:
    _require_admin(request)
    store = get_user_auth_store()
    try:
        user = store.create_user(
            username=req.username,
            password=req.password,
            display_name=req.display_name,
            role=req.role,
            telegram_user_id=req.telegram_user_id,
            is_active=req.is_active,
            permissions=req.permissions,
            organization_code=req.organization_code,
            organization_name=req.organization_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=400,
            detail="Tên đăng nhập hoặc Telegram User ID đã tồn tại trong hệ thống.",
        ) from exc
    except sqlite3.OperationalError as exc:
        logger.warning("DB tạm bận khi tạo tài khoản '%s': %s", req.username, exc)
        raise HTTPException(
            status_code=503,
            detail="Cơ sở dữ liệu đang bận (có thể đang nạp/OCR tài liệu). Vui lòng thử lại sau vài giây.",
        ) from exc
    return {"ok": True, "user": user}


@auth_router.patch("/admin/users/{user_id}")
def admin_update_user(user_id: str, req: UpdateUserRequest, request: Request) -> dict[str, Any]:
    _require_admin(request)
    store = get_user_auth_store()
    try:
        updated = store.update_user(
            user_id,
            display_name=req.display_name,
            role=req.role,
            telegram_user_id=req.telegram_user_id,
            is_active=req.is_active,
            new_password=req.new_password,
            permissions=req.permissions,
            organization_code=req.organization_code,
            organization_name=req.organization_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=400,
            detail="Tên đăng nhập hoặc Telegram User ID đã thuộc về tài khoản khác.",
        ) from exc
    except sqlite3.OperationalError as exc:
        logger.warning("DB tạm bận khi cập nhật tài khoản '%s': %s", user_id, exc)
        raise HTTPException(
            status_code=503,
            detail="Cơ sở dữ liệu đang bận xử lý tác vụ khác. Vui lòng thử lại sau vài giây.",
        ) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tài khoản '{user_id}'.")
    return {"ok": True, "user": updated}


@auth_router.delete("/admin/users/{user_id}")
def admin_delete_user(user_id: str, request: Request) -> dict[str, Any]:
    _require_admin(request)
    try:
        deleted = get_user_auth_store().delete_user(user_id)
    except sqlite3.OperationalError as exc:
        logger.warning("DB tạm bận khi xóa tài khoản '%s': %s", user_id, exc)
        raise HTTPException(
            status_code=503,
            detail="Cơ sở dữ liệu đang bận xử lý tác vụ khác. Vui lòng thử lại sau vài giây.",
        ) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tài khoản '{user_id}'.")
    return {"ok": True, "deleted": user_id}
