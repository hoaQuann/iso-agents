"""Base Messaging Gateway (Đề xuất 4 — Blueprint v3.0 Hybrid).

Cung cấp lớp bảo mật Zero-Trust dùng chung cho mọi Adapter di động (Telegram / Zalo / Slack):
1. Fail-Closed Allowlist: Từ chối khởi động Gateway nếu `GATEWAY_ALLOWED_USER_IDS` trống.
2. Ký số HMAC-SHA256 kèm hạn dùng cho mọi Callback Button (`<= 64 bytes` chuẩn Telegram) chống giả mạo & replay attack.
3. Định tuyến mỏng về đúng lõi hệ thống: `main_workflow.py` (HITL #1), `staging_memory.py` (Staging 7 ngày), `chat_memory_agent.py` (Chat + Voice).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import hashlib
import hmac
import logging
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from src.agents.chat_memory_agent import run_chat_with_memory
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.graphs.main_workflow import ISOAgentOrchestrator, get_orchestrator

logger = logging.getLogger("iso_agent.base_gateway")
from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store
from src.tools.markdown_converter import build_frontmatter_markdown, convert_file_to_structured_markdown


def parse_allowed_user_ids(raw: str) -> set[str]:
    """Tách danh sách ID người dùng được phép truy cập từ chuỗi cấu hình (phân tách bằng `,` hoặc `;`)."""
    items = [p.strip() for p in (raw or "").replace(";", ",").split(",") if p.strip()]
    return set(items)


def resolve_admin_user_ids(raw_admin_ids: str, allowed_ids: set[str]) -> set[str]:
    """Xác định danh sách Telegram Admin ID; nếu bỏ trống `GATEWAY_ADMIN_USER_IDS`, tương thích ngược coi allowlist là admin."""
    explicit = parse_allowed_user_ids(raw_admin_ids)
    return explicit if explicit else set(allowed_ids)


def ensure_gateway_allowed_users(raw_allowed_ids: str, raw_admin_ids: str = "") -> set[str]:
    """Rào chắn Fail-Closed bắt buộc: Từ chối khởi động Gateway nếu cả `GATEWAY_ALLOWED_USER_IDS` và `GATEWAY_ADMIN_USER_IDS` đều rỗng!"""
    allowed = parse_allowed_user_ids(raw_allowed_ids) | parse_allowed_user_ids(raw_admin_ids)
    if not allowed:
        raise RuntimeError(
            "FAIL-CLOSED SECURITY: Không thể bật Messaging Gateway khi cả `GATEWAY_ALLOWED_USER_IDS` và `GATEWAY_ADMIN_USER_IDS` đều rỗng. "
            "Hãy điền ít nhất 1 Telegram User ID hợp lệ vào `.env` để chống lộ bot công khai."
        )
    return allowed


def sign_callback_payload(
    kind: str,
    entity_id: str,
    action: str,
    *,
    secret: str,
    ttl_seconds: int = 172800,
    now_ts: int | None = None,
) -> str:
    """Ký số HMAC-SHA256 gọn nhẹ (`<= 64 bytes` tương thích Telegram inline button).
    - `kind`: `'h'` (HITL #1) hoặc `'s'` (Staging 7 ngày)
    - `action`: `'ok'` (duyệt) hoặc `'no'` (hủy / loại bỏ)
    """
    if not secret.strip():
        raise ValueError("Thiếu khóa bí mật HMAC (`GATEWAY_HMAC_SECRET`) để ký nút Callback.")
    k = kind.strip().lower()[:2]
    eid = entity_id.strip()
    act = action.strip().lower()[:6]
    exp_ts = int((now_ts if now_ts is not None else time.time()) + max(60, ttl_seconds))
    exp_hex = f"{exp_ts:x}"
    body = f"{k}:{eid}:{act}:{exp_hex}"
    sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    token = f"{body}:{sig}"
    if len(token.encode("utf-8")) > 64:
        raise ValueError(f"Callback payload vượt giới hạn 64 byte của Telegram ({len(token)} bytes).")
    return token


def verify_callback_payload(
    token: str,
    *,
    secret: str,
    now_ts: int | None = None,
) -> tuple[bool, dict[str, Any], str]:
    """Xác thực chữ ký HMAC-SHA256 & thời hạn của Callback Button. Trả về `(ok, parsed_dict, error_reason)`."""
    if not secret.strip():
        return False, {}, "Thiếu khóa bí mật HMAC."
    parts = (token or "").strip().split(":")
    if len(parts) != 5:
        return False, {}, "Định dạng callback không hợp lệ."

    kind, entity_id, action, exp_hex, supplied_sig = parts
    body = f"{kind}:{entity_id}:{action}:{exp_hex}"
    expected_sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(supplied_sig, expected_sig):
        return False, {}, "Chữ ký HMAC callback không khớp (từ chối truy cập)."

    try:
        exp_ts = int(exp_hex, 16)
    except ValueError:
        return False, {}, "Dấu thời gian callback không hợp lệ."

    current = int(now_ts if now_ts is not None else time.time())
    if current > exp_ts:
        return False, {}, "Nút duyệt này đã hết hạn hiệu lực."

    return True, {"kind": kind, "entity_id": entity_id, "action": action, "expires_at": exp_ts}, ""


@dataclass
class GatewayRuntimeConfig:
    enabled: bool = False
    bot_token: str = ""
    allowed_user_ids: set[str] = field(default_factory=set)
    hmac_secret: str = ""
    admin_user_ids: set[str] = field(default_factory=set)

    def effective_admin_ids(self) -> set[str]:
        return set(self.admin_user_ids) if self.admin_user_ids else set(self.allowed_user_ids)


class BaseMessagingGateway(ABC):
    """Lớp nền mỏng điều phối tin nhắn/nút bấm/giọng nói về lõi ISO Agent Platform."""

    def __init__(
        self,
        config: GatewayRuntimeConfig,
        *,
        orchestrator: ISOAgentOrchestrator | None = None,
        staging_store: KnowledgeStagingStore | None = None,
        router: GeminiRouter | None = None,
    ) -> None:
        merged_allowed = set(config.allowed_user_ids) | set(config.admin_user_ids)
        if config.enabled and not merged_allowed:
            raise RuntimeError("FAIL-CLOSED: `allowed_user_ids` và `admin_user_ids` không được cùng rỗng khi bật Gateway.")
        config.allowed_user_ids = merged_allowed
        self.config = config
        self._orchestrator = orchestrator
        self._staging = staging_store
        self._router = router

    def get_user_principal(self, user_id: str | int):
        from src.core.user_auth import get_user_auth_store

        return get_user_auth_store().resolve_telegram_principal(
            user_id,
            admin_ids=self.config.effective_admin_ids(),
            allowed_ids=self.config.allowed_user_ids,
        )

    def is_user_allowed(self, user_id: str | int) -> bool:
        return self.get_user_principal(user_id) is not None

    def is_user_admin(self, user_id: str | int) -> bool:
        principal = self.get_user_principal(user_id)
        return bool(principal is not None and principal.is_admin)

    def owner_filter_for(self, user_id: str | int) -> set[str] | None:
        principal = self.get_user_principal(user_id)
        if principal is None:
            return set()
        return None if principal.is_admin else set(principal.owner_keys)

    def _admin_recipients(self) -> list[str]:
        admin_ids = set(self.config.effective_admin_ids())
        return sorted(uid for uid in self.config.allowed_user_ids if uid in admin_ids) or sorted(admin_ids)

    def _get_orchestrator(self) -> ISOAgentOrchestrator:
        return self._orchestrator or get_orchestrator()

    def _get_staging(self) -> KnowledgeStagingStore:
        return self._staging or get_staging_store()

    def _get_router(self) -> GeminiRouter:
        return self._router or get_gemini_router()

    def _get_chat_router(self) -> GeminiRouter:
        return self._router or get_chat_router()

    def _handle_memory_command(self, session_id: str, clean: str) -> dict[str, Any]:
        mem = get_web_memory_store()
        low_arg = clean[len("/memory") :].strip().lower()
        if low_arg in ("clear", "reset", "xoa het", "xóa hết"):
            _, msg_vi = mem.delete_client_memory_fact(session_id, clear_all=True)
            return {"allowed": True, "session_id": session_id, "reply": msg_vi}
        m_del = re.match(r"^(?:del|delete|rm|xoa|xóa)\s+(\d+)$", low_arg)
        if m_del:
            _, msg_vi = mem.delete_client_memory_fact(session_id, index_1based=int(m_del.group(1)))
            return {"allowed": True, "session_id": session_id, "reply": msg_vi}
        facts = [f for r in mem.get_client_memory(session_id, limit=3) for f in r.get("learned_facts", [])]
        if not facts:
            return {
                "allowed": True,
                "session_id": session_id,
                "reply": "Hiện chưa có mục trí nhớ dài hạn nào được lưu riêng cho bạn. Cứ trò chuyện tự nhiên — bot sẽ tự nhớ các thông tin/ưu tiên quan trọng!",
            }
        lines = [f"Trí nhớ dài hạn đã lưu ({len(facts)} mục):", *[f"{i}. {it[:180]}" for i, it in enumerate(facts, start=1)], "\nĐể xóa 1 mục: `/memory del <số>` • Xóa tất cả: `/memory clear`"]
        return {"allowed": True, "session_id": session_id, "reply": "\n".join(lines)}

    def _dispatch_slash_command(
        self,
        user_id: str | int,
        session_id: str,
        clean: str,
        *,
        is_admin: bool = True,
        owner_ids: set[str] | None = None,
        permissions: Any = None,
        principal: Any = None,
    ) -> dict[str, Any] | None:
        cmd = clean.lower().split()[0] if clean else ""
        can_delivery = is_admin or (True if permissions is None else bool(getattr(permissions, "can_use_delivery", True)))
        can_sales = is_admin or (True if permissions is None else bool(getattr(permissions, "can_use_sales", True)))
        if cmd in ("/sales", "/tuvan", "/quote", "/baogia", "/hs", "/crm"):
            if not can_sales:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Tư vấn & Bán hàng (Sales).",
                }
            if principal is None:
                principal = self.get_user_principal(user_id)
            if principal is None:
                return {"allowed": False, "ok": False, "session_id": session_id, "reply": ""}
            from api.gateways.telegram_sales import (
                handle_hs_command,
                handle_quote_command,
                render_crm_view,
                render_sales_menu,
            )

            arg_text = clean[len(cmd) :].strip()
            if cmd in ("/sales", "/tuvan"):
                return render_sales_menu(principal, session_id, self.config.hmac_secret)
            if cmd == "/hs":
                return handle_hs_command(principal, session_id, arg_text, self.config.hmac_secret)
            if cmd in ("/quote", "/baogia"):
                return handle_quote_command(principal, session_id, arg_text, self.config.hmac_secret)
            return render_crm_view(principal, session_id, self.config.hmac_secret)
        if cmd in ("/start", "/help", "/menu"):
            from api.gateways.telegram_ui import render_home_menu

            return render_home_menu(user_id, get_web_memory_store(), self.config.hmac_secret, is_admin=is_admin, owner_ids=owner_ids)
        if cmd in ("/build", "/taohoso", "/xaydung", "/projects", "/hoso", "/duan", "/forms", "/bieumau") and not can_delivery:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng chức năng Sản xuất hồ sơ ISO (Delivery / Tab 2).",
            }
        if cmd in ("/build", "/taohoso", "/xaydung"):
            from api.gateways.telegram_wizard import render_wizard_start

            return render_wizard_start(user_id, get_web_memory_store(), self.config.hmac_secret, edit_message=False)
        if cmd in ("/cancel", "/huy"):
            from api.gateways.telegram_ui import _signed_btn, frame_box
            from api.gateways.telegram_wizard import clear_wizard_state

            clear_wizard_state(user_id, get_web_memory_store())
            msg = frame_box("ĐÃ HỦY QUY TRÌNH NHẬP HỒ SƠ", ["Đã thoát trình hướng dẫn nhập liệu. Bạn có thể hỏi đáp hoặc bắt đầu lại bất cứ lúc nào."])
            return {
                "allowed": True,
                "ok": True,
                "session_id": session_id,
                "reply": msg,
                "message": msg,
                "parse_mode": "HTML",
                "buttons": [[_signed_btn("📝 Bắt đầu Wizard", "w", "start", "go", secret=self.config.hmac_secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=self.config.hmac_secret)]],
            }
        if cmd in ("/projects", "/hoso", "/duan"):
            from api.gateways.telegram_ui import render_bundles_list

            return render_bundles_list(user_id, get_web_memory_store(), self.config.hmac_secret, page=0, is_admin=is_admin, owner_ids=owner_ids)
        if cmd in ("/forms", "/bieumau"):
            from api.gateways.telegram_ui import get_selected_task, render_bundles_list, render_forms_page

            st = get_web_memory_store()
            tid = get_selected_task(user_id, st)
            if tid and not st.can_access_task(tid, owner_ids):
                tid = ""
            if not tid:
                tid = (st.list_document_bundles(limit=1, owner_ids=owner_ids) or [{}])[0].get("task_id", "")
            return (
                render_forms_page(tid, st, self.config.hmac_secret, page=0, edit_message=False)
                if tid
                else render_bundles_list(user_id, st, self.config.hmac_secret, page=0, is_admin=is_admin, owner_ids=owner_ids)
            )
        if cmd in ("/research", "/nghiencuu", "/stats", "/import", "/digest") and not is_admin:
            from api.gateways.telegram_ui import _signed_btn, frame_box

            msg = frame_box(
                "CHỨC NĂNG DÀNH RIÊNG CHO QUẢN TRỊ VIÊN",
                [
                    "Lệnh <code>" + cmd + "</code> thuộc khu vực quản trị (Tab 3: Nạp RAG, Nghiên cứu sâu, Kiểm tra mã & Staging).",
                    "Tài khoản của bạn được phép hỏi đáp kiến thức ISO, xây dựng bộ tài liệu doanh nghiệp riêng và duyệt biểu mẫu HITL #3 của mình.",
                ],
            )
            return {
                "allowed": True,
                "ok": True,
                "session_id": session_id,
                "reply": msg,
                "message": msg,
                "parse_mode": "HTML",
                "buttons": [[_signed_btn("🏠 Menu chính", "m", "home", "go", secret=self.config.hmac_secret)]],
            }
        if cmd in ("/research", "/nghiencuu"):
            from api.gateways.telegram_ui import get_selected_task, render_research_monitor

            st = get_web_memory_store()
            return render_research_monitor(st, self.config.hmac_secret, selected_task_id=get_selected_task(user_id, st))
        if cmd == "/stats":
            from api.gateways.telegram_ui import render_stats_view

            res_stats = render_stats_view(get_web_memory_store(), self.config.hmac_secret)
            res_stats["session_id"] = session_id
            return res_stats
        if cmd == "/memory":
            return self._handle_memory_command(session_id, clean)
        if cmd == "/import":
            buckets_str = ", ".join(load_yaml_config("knowledge_buckets.yaml").get("buckets", {}).keys())
            return {
                "allowed": True,
                "session_id": session_id,
                "reply": (
                    "Để nạp tài liệu thẳng vào Kho RAG từ Telegram:\n"
                    "Gửi đính kèm tệp `.md`, `.docx`, `.txt`, `.xlsx` hoặc `.pdf` kèm chú thích (caption):\n"
                    "- `/import` (tự đọc `target_bucket` trong YAML Frontmatter hoặc tự phân loại)\n"
                    "- `/import kb_vietnam_laws` (chỉ định đích danh kho)\n"
                    f"7 kho hợp lệ: {buckets_str}"
                ),
            }
        if cmd == "/digest":
            digest = self._get_staging().build_weekly_digest(warn_before_hours=48)
            return {"allowed": True, "session_id": session_id, "digest": digest, "reply": digest["digest_markdown"]}
        return None

    def handle_incoming_text(self, user_id: str | int, text: str) -> dict[str, Any]:
        """Xử lý tin nhắn văn bản từ người dùng trong danh sách trắng, đồng bộ chung DB phiên với Web SPA."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"allowed": False, "reply": ""}
        owner_ids = None if principal.is_admin else set(principal.owner_keys)

        session_id = f"TG-{str(user_id).strip()}"
        clean = (text or "").strip()
        cmd_res = self._dispatch_slash_command(
            user_id,
            session_id,
            clean,
            is_admin=principal.is_admin,
            owner_ids=owner_ids,
            permissions=principal.permissions,
            principal=principal,
        )
        if cmd_res is not None:
            return cmd_res

        if not principal.is_admin and not principal.permissions.can_use_chat:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
            }

        from api.gateways.telegram_ui import (
            build_chat_next_step_buttons,
            get_selected_task,
            markdown_to_telegram_html,
            set_last_topic,
        )
        from api.gateways.telegram_wizard import handle_wizard_text, has_active_wizard

        st = get_web_memory_store()
        st.ensure_session(session_id, owner_id=principal.primary_owner_id)
        if has_active_wizard(user_id, st):
            wiz_res = handle_wizard_text(user_id, clean, st, self.config.hmac_secret, owner_ids=owner_ids)
            wiz_res.setdefault("session_id", session_id)
            return wiz_res

        set_last_topic(user_id, clean, st)
        res = run_chat_with_memory(
            session_id=session_id,
            user_message=clean,
            store=st,
            staging=self._get_staging(),
            router=self._router,
            user_role=principal.role,
            owner_id=principal.primary_owner_id,
            owner_ids=owner_ids,
            selected_task_id=get_selected_task(user_id, st),
            can_use_sales=bool(principal.is_admin or principal.permissions.can_use_sales),
            principal=principal,
        )
        artifacts = res.get("artifacts", [])
        out: dict[str, Any] = {
            "allowed": True,
            "session_id": session_id,
            "reply": markdown_to_telegram_html(res["assistant_message"]["content"]),
            "parse_mode": "HTML",
            "tool_calls_used": res.get("tool_calls_used", []),
            "artifacts": artifacts,
            "buttons": build_chat_next_step_buttons(
                user_id,
                artifacts=artifacts,
                store=st,
                secret=self.config.hmac_secret,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
            ),
        }
        if res.get("hitl_1_proposal"):
            out["hitl_1_proposal"] = res["hitl_1_proposal"]
        return out

    def handle_incoming_voice(
        self,
        user_id: str | int,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
    ) -> dict[str, Any]:
        """Voice-to-Action: Phiên âm ghi âm bằng Gemini Audio -> đưa thẳng vào Chat Memory Agent."""
        if not self.is_user_allowed(user_id):
            return {"allowed": False, "reply": ""}

        transcript = self._get_router().transcribe_audio_bytes(audio_bytes, mime_type=mime_type)
        if not transcript.strip():
            return {
                "allowed": True,
                "transcript": "",
                "reply": "Không thể phiên âm đoạn ghi âm (hãy đảm bảo đã cấu hình GEMINI_API_KEY để dùng Gemini Audio).",
            }
        chat_res = self.handle_incoming_text(user_id, transcript)
        chat_res["transcript"] = transcript
        chat_res["reply"] = f"[Nội dung ghi âm]: {transcript}\n\n{chat_res['reply']}"
        return chat_res

    def _extract_attachment_text(self, file_bytes: bytes, safe_leaf: str, suffix: str) -> tuple[str, str]:
        with tempfile.TemporaryDirectory(prefix="tg_doc_") as td:
            tmp_path = Path(td) / safe_leaf
            tmp_path.write_bytes(file_bytes)
            if suffix in (".md", ".txt"):
                return tmp_path.read_text(encoding="utf-8", errors="replace"), "telegram_markdown_direct"
            conv = convert_file_to_structured_markdown(tmp_path, router=self._get_router())
            return conv.markdown_body, conv.converter_engine

    def _import_attachment_to_rag(
        self,
        raw_text: str,
        safe_leaf: str,
        cap: str,
        engine: str,
        save_copy: bool,
    ) -> dict[str, Any]:
        import yaml

        kb_cfg = load_yaml_config("knowledge_buckets.yaml")
        valid_buckets = set(kb_cfg.get("buckets", {}).keys())
        norm = normalize_tcvn6909(raw_text).lstrip("\ufeff").strip()
        fm_meta: dict[str, Any] = {}
        body = norm
        m_fm = re.match(r"^(?:---+|—\s*-*)\s*\r?\n([\s\S]*?)\r?\n(?:---+|—\s*-*)\s*(?:\r?\n|$)([\s\S]*)$", norm)
        if m_fm:
            raw_y = m_fm.group(1).replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
            try:
                parsed = yaml.safe_load(raw_y)
                if isinstance(parsed, dict):
                    fm_meta = parsed
                    body = m_fm.group(2).strip()
            except Exception as exc:
                logger.debug("Bỏ qua YAML frontmatter không hợp lệ khi nạp file đính kèm gateway: %s", exc)

        parts = cap.split()
        toks = parts[1:] if cap.lower().startswith("/import") else parts
        explicit_bkt = next((t.strip() for t in toks if t.strip() in valid_buckets), "")
        fm_bkt = str(fm_meta.get("target_bucket") or fm_meta.get("bucket") or "").strip()
        bucket_id = explicit_bkt or (fm_bkt if fm_bkt in valid_buckets else classify_document_to_bucket(file_name=safe_leaf, text_preview=body[:2500]))

        doc_code = str(fm_meta.get("doc_code") or "").strip()
        source_name = f"{re.sub(r'[^0-9A-Za-zÀ-ỹ._-]+', '_', doc_code).strip('_')}.md" if doc_code else f"{Path(safe_leaf).stem}.md"
        meta = {**{k: v for k, v in fm_meta.items() if k not in ("bucket", "source_file")}, "converter_engine": engine, "ingested_via": "telegram_import"}

        if save_copy:
            bdir = PROJECT_ROOT / kb_cfg["buckets"][bucket_id]["source_dir"]
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / source_name).write_text(build_frontmatter_markdown(markdown_body=body, metadata=meta), encoding="utf-8")

        added = ingest_text_to_bucket(
            raw_text=body,
            source_name=source_name,
            bucket_id=bucket_id,
            extra_metadata=meta,
            router=self._get_router(),
        )
        return {
            "allowed": True,
            "imported": True,
            "bucket": bucket_id,
            "source_name": source_name,
            "chunks_added": added,
            "reply": f"Đã nạp thành công `{source_name}` vào kho `{bucket_id}` (+{added} chunks, đồng bộ FTS5 sẵn sàng tra cứu ngay!).",
        }

    def handle_incoming_document(
        self,
        user_id: str | int,
        file_bytes: bytes,
        file_name: str,
        *,
        caption: str = "",
        save_copy: bool = True,
        store: PersistentWebMemoryStore | None = None,
    ) -> dict[str, Any]:
        """P1.5: Xử lý tệp đính kèm (.md/.docx/.txt/.xlsx/.pdf) gửi qua Telegram."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"allowed": False, "reply": ""}
        if not file_bytes:
            return {"allowed": True, "reply": "Tệp gửi lên bị rỗng."}
        if len(file_bytes) > 20 * 1024 * 1024:
            return {"allowed": True, "reply": "Tệp vượt quá giới hạn 20 MB của Telegram Gateway."}

        safe_leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(file_name or "document.md").name).strip(". ") or "document.md"
        suffix = Path(safe_leaf).suffix.lower()
        if suffix not in {".md", ".docx", ".txt", ".xlsx", ".pdf"}:
            return {"allowed": True, "reply": f"Chưa hỗ trợ định dạng `{suffix}`. Hãy gửi `.md`, `.docx`, `.txt`, `.xlsx` hoặc `.pdf`."}

        cap = (caption or "").strip()
        wants_import = cap.lower().startswith("/import") or ("nạp kho" in cap.lower()) or ("nap kho" in cap.lower())
        if wants_import and not principal.is_admin:
            return {
                "allowed": True,
                "imported": False,
                "reply": "⛔ Chức năng nạp tài liệu vào 7 Kho RAG (`/import` / Tab 3) chỉ dành cho Quản trị viên.",
            }

        raw_text, engine = self._extract_attachment_text(file_bytes, safe_leaf, suffix)
        if not raw_text.strip():
            return {"allowed": True, "reply": f"Không trích xuất được nội dung chữ từ `{safe_leaf}`."}

        if wants_import:
            return self._import_attachment_to_rag(raw_text, safe_leaf, cap, engine, save_copy)

        question = cap or f"Hãy tóm tắt ngắn gọn các ý chính trong tệp `{safe_leaf}` giúp tôi."
        combined_msg = f"{question}\n\n[Nội dung tệp đính kèm `{safe_leaf}`]:\n{normalize_tcvn6909(raw_text)[:6000]}"
        session_id = f"TG-{str(user_id).strip()}"
        res = run_chat_with_memory(
            session_id=session_id,
            user_message=combined_msg,
            store=store,
            staging=self._get_staging(),
            router=self._router,
            user_role=principal.role,
            owner_id=principal.primary_owner_id,
            can_use_sales=bool(principal.is_admin or principal.permissions.can_use_sales),
            principal=principal,
        )
        return {
            "allowed": True,
            "imported": False,
            "session_id": session_id,
            "reply": res["assistant_message"]["content"],
            "artifacts": res.get("artifacts", []),
        }

    def handle_signed_callback(
        self,
        user_id: str | int,
        callback_data: str,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Xác thực Allowlist + chữ ký HMAC-SHA256 rồi thực thi lệnh duyệt HITL #1 hoặc Staging 7 ngày."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"ok": False, "error": "Người dùng không thuộc danh sách trắng (GATEWAY_ALLOWED_USER_IDS)."}
        owner_ids = None if principal.is_admin else set(principal.owner_keys)

        valid, payload, err = verify_callback_payload(
            callback_data,
            secret=self.config.hmac_secret,
            now_ts=now_ts,
        )
        if not valid:
            return {"ok": False, "error": err}

        kind = payload["kind"]
        entity_id = payload["entity_id"]
        action = payload["action"]

        if kind in {"m", "p", "d", "f", "r", "n", "w"}:
            if kind in {"p", "d", "f", "w"} and not principal.is_admin and not principal.permissions.can_use_delivery:
                return {"ok": False, "error": "⛔ Tài khoản của bạn không có quyền truy cập chức năng Sản xuất hồ sơ ISO (Delivery)."}
            from api.gateways.telegram_actions import handle_interactive_callback

            return handle_interactive_callback(
                self,
                user_id,
                kind,
                entity_id,
                action,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
                owner_id=principal.primary_owner_id,
            )

        if kind == "q":
            from api.gateways.telegram_sales import handle_sales_callback

            return handle_sales_callback(
                principal,
                f"TG-{str(user_id).strip()}",
                entity_id,
                action,
                self.config.hmac_secret,
            )

        if kind == "s":
            if not principal.is_admin:
                return {"ok": False, "error": "⛔ Chỉ Quản trị viên mới được duyệt Hàng chờ Tự học (Staging / Tab 3)."}
            decision = "approve" if action == "ok" else "reject"
            rev = self._get_staging().review_candidates(
                [{"candidate_id": entity_id, "decision": decision}],
                router=self._get_router(),
            )
            verb = "ĐÃ DUYỆT LƯU" if decision == "approve" else "ĐÃ LOẠI BỎ"
            return {
                "ok": True,
                "kind": "staging",
                "entity_id": entity_id,
                "decision": decision,
                "result": rev,
                "message": f"{verb} mục `{entity_id}` thành công (+{rev['total_chunks_added']} chunks, +{rev['skill_patches_applied']} bản vá Skill).",
            }

        if kind == "h":
            if not principal.is_admin and not principal.permissions.can_use_delivery:
                return {"ok": False, "error": "⛔ Tài khoản của bạn không có quyền thực thi kế hoạch HITL #1."}
            if not get_web_memory_store().can_access_task(entity_id, owner_ids):
                return {"ok": False, "error": "⛔ Bạn không có quyền thực thi kế hoạch HITL #1 của người dùng khác."}
            if action == "ok":
                from api.gateways.telegram_ui import set_selected_task
                from api.gateways.telegram_wizard import render_hitl2_result_card

                res = self._get_orchestrator().approve_and_execute(entity_id)
                set_selected_task(user_id, entity_id, get_web_memory_store())
                card = render_hitl2_result_card(entity_id, res, self.config.hmac_secret)
                card["kind"] = "hitl_1"
                card["entity_id"] = entity_id
                card["decision"] = "approve"
                return card
            return {
                "ok": True,
                "kind": "hitl_1",
                "entity_id": entity_id,
                "decision": "cancel",
                "message": f"Đã hủy thực thi kế hoạch HITL #1 `{entity_id}` theo yêu cầu của bạn.",
            }

        return {"ok": False, "error": f"Loại callback '{kind}' không được hỗ trợ."}

    @abstractmethod
    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> bool:
        """Gửi tin nhắn kèm nút inline (nếu có) tới người dùng."""

    async def notify_staging_digest(self, digest: dict[str, Any]) -> int:
        """Đẩy bản tóm tắt các mục Staging sắp hết hạn <= 48h kèm nút duyệt HMAC tới toàn bộ user trong allowlist."""
        urgent = digest.get("expiring_soon_items") or []
        if not urgent:
            return 0

        sent_count = 0
        gov = digest.get("governor_summary") if isinstance(digest.get("governor_summary"), dict) else None
        gov_line = ""
        if gov and "governance_score" in gov:
            gov_line = (
                f"\n[SK-18: {gov.get('governance_score')}/100 • tự chặn {gov.get('rejected_count', 0)} "
                f"(poisoning: {gov.get('poisoning_blocked_count', 0)}) • khuyến nghị duyệt {gov.get('recommended_count', 0)}]"
            )
        for uid in self._admin_recipients():
            header = (
                f"[NHẮC DUYỆT STAGING 48H] Có {len(urgent)}/{digest.get('total_pending', len(urgent))} mục "
                f"trong Bộ nhớ tạm 7 ngày sắp hết hạn:{gov_line}"
            )
            await self.send_text(uid, header)
            for item in urgent[:8]:
                cid = str(item["candidate_id"])
                is_skill = item.get("entry_type") == "skill_patch"
                tag = "[SKILL PATCH]" if is_skill else f"[RAG: {item.get('suggested_bucket', '')}]"
                body = (
                    f"{tag} `{cid}` — {item['title']}\n"
                    f"Còn {item['hours_remaining']} giờ • Tin cậy {int(float(item['confidence_score']) * 100)}%\n"
                    f"{str(item.get('synthesized_content', ''))[:420]}"
                )
                ok_tok = sign_callback_payload("s", cid, "ok", secret=self.config.hmac_secret)
                no_tok = sign_callback_payload("s", cid, "no", secret=self.config.hmac_secret)
                buttons = [
                    [
                        {"text": "Duyệt vá Skill" if is_skill else "Lưu vào Kho RAG", "callback_data": ok_tok},
                        {"text": "Loại bỏ", "callback_data": no_tok},
                    ]
                ]
                if await self.send_text(uid, body, buttons=buttons):
                    sent_count += 1
        return sent_count

    async def notify_hitl1_plan(
        self,
        task_id: str,
        summary_vi: str,
        doc_count: int,
        *,
        target_user_id: str | None = None,
    ) -> int:
        """Gửi thông báo kế hoạch HITL #1 kèm nút [Duyệt chạy] / [Hủy] ký HMAC về điện thoại."""
        ok_tok = sign_callback_payload("h", task_id, "ok", secret=self.config.hmac_secret)
        no_tok = sign_callback_payload("h", task_id, "no", secret=self.config.hmac_secret)
        buttons = [
            [
                {"text": "Duyệt chạy xuất hồ sơ", "callback_data": ok_tok},
                {"text": "Hủy kế hoạch", "callback_data": no_tok},
            ]
        ]
        msg = f"[HITL #1 — `{task_id}`]\nSố tài liệu dự kiến: {doc_count}\n{summary_vi[:700]}"
        recipients = [str(target_user_id).strip()] if target_user_id else self._admin_recipients()
        sent = 0
        for uid in recipients:
            if await self.send_text(uid, msg, buttons=buttons):
                sent += 1
        return sent
