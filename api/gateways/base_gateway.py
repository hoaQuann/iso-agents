"""Base Messaging Gateway (Đề xuất 4 — Blueprint v3.0 Hybrid).

Cung cấp lớp bảo mật Zero-Trust dùng chung cho mọi Adapter di động (Telegram / Zalo / Slack):
1. Fail-Closed Allowlist: Từ chối khởi động Gateway nếu `GATEWAY_ALLOWED_USER_IDS` trống.
2. Ký số HMAC-SHA256 kèm hạn dùng cho mọi Callback Button (`<= 64 bytes` chuẩn Telegram) chống giả mạo & replay attack.
3. Định tuyến mỏng về đúng lõi hệ thống: `main_workflow.py` (HITL #1), `staging_memory.py` (Staging 7 ngày), `chat_memory_agent.py` (Chat + Voice).
"""

from __future__ import annotations

import hashlib
import hmac
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from src.agents.chat_memory_agent import run_chat_with_memory
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.graphs.main_workflow import ISOAgentOrchestrator, get_orchestrator
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store


def parse_allowed_user_ids(raw: str) -> set[str]:
    """Tách danh sách ID người dùng được phép truy cập từ chuỗi cấu hình (phân tách bằng `,` hoặc `;`)."""
    items = [p.strip() for p in (raw or "").replace(";", ",").split(",") if p.strip()]
    return set(items)


def ensure_gateway_allowed_users(raw_allowed_ids: str) -> set[str]:
    """Rào chắn Fail-Closed bắt buộc: Từ chối khởi động Gateway nếu danh sách trắng người dùng rỗng!"""
    allowed = parse_allowed_user_ids(raw_allowed_ids)
    if not allowed:
        raise RuntimeError(
            "FAIL-CLOSED SECURITY: Không thể bật Messaging Gateway khi `GATEWAY_ALLOWED_USER_IDS` đang rỗng. "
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
        if config.enabled and not config.allowed_user_ids:
            raise RuntimeError("FAIL-CLOSED: `allowed_user_ids` không được rỗng khi bật Gateway.")
        self.config = config
        self._orchestrator = orchestrator
        self._staging = staging_store
        self._router = router

    def is_user_allowed(self, user_id: str | int) -> bool:
        return str(user_id).strip() in self.config.allowed_user_ids

    def _get_orchestrator(self) -> ISOAgentOrchestrator:
        return self._orchestrator or get_orchestrator()

    def _get_staging(self) -> KnowledgeStagingStore:
        return self._staging or get_staging_store()

    def _get_router(self) -> GeminiRouter:
        return self._router or get_gemini_router()

    def _get_chat_router(self) -> GeminiRouter:
        return self._router or get_chat_router()

    def handle_incoming_text(self, user_id: str | int, text: str) -> dict[str, Any]:
        """Xử lý tin nhắn văn bản từ người dùng trong danh sách trắng, đồng bộ chung DB phiên với Web SPA."""
        if not self.is_user_allowed(user_id):
            return {"allowed": False, "reply": ""}

        session_id = f"TG-{str(user_id).strip()}"
        clean = (text or "").strip()
        if clean.lower() in ("/start", "/help"):
            return {
                "allowed": True,
                "session_id": session_id,
                "reply": (
                    "Chào bạn! ISO Agent Platform (v3.0 Hybrid) đã kết nối với máy của bạn.\n"
                    "- Nhắn câu hỏi ISO/QCVN/Luật VN bất kỳ (đồng bộ lịch sử với Web).\n"
                    "- Gửi tin nhắn thoại (Voice) để hỏi bằng giọng nói.\n"
                    "- Gõ `/digest` để xem & duyệt ngay các mục Bộ nhớ tạm 7 ngày."
                ),
            }

        if clean.lower() == "/digest":
            digest = self._get_staging().build_weekly_digest(warn_before_hours=48)
            return {
                "allowed": True,
                "session_id": session_id,
                "digest": digest,
                "reply": digest["digest_markdown"],
            }

        res = run_chat_with_memory(
            session_id=session_id,
            user_message=clean,
            staging=self._get_staging(),
            router=self._router,
        )
        return {
            "allowed": True,
            "session_id": session_id,
            "reply": res["assistant_message"]["content"],
        }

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

    def handle_signed_callback(
        self,
        user_id: str | int,
        callback_data: str,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Xác thực Allowlist + chữ ký HMAC-SHA256 rồi thực thi lệnh duyệt HITL #1 hoặc Staging 7 ngày."""
        if not self.is_user_allowed(user_id):
            return {"ok": False, "error": "Người dùng không thuộc danh sách trắng (GATEWAY_ALLOWED_USER_IDS)."}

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

        if kind == "s":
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
            if action == "ok":
                res = self._get_orchestrator().approve_and_execute(entity_id)
                return {
                    "ok": True,
                    "kind": "hitl_1",
                    "entity_id": entity_id,
                    "decision": "approve",
                    "message": (
                        f"ĐÃ PHÊ DUYỆT HITL #1 cho `{entity_id}`! "
                        f"Đã xuất {len(res.get('rendered_files', {}))} tài liệu chuẩn TCVN 6909:2001 "
                        f"(QA: {'ĐẠT 100%' if res.get('qa_passed_all') else 'Có cảnh báo'})."
                    ),
                }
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
        for uid in sorted(self.config.allowed_user_ids):
            header = (
                f"[NHẮC DUYỆT STAGING 48H] Có {len(urgent)}/{digest.get('total_pending', len(urgent))} mục "
                "trong Bộ nhớ tạm 7 ngày sắp hết hạn:"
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

    async def notify_hitl1_plan(self, task_id: str, summary_vi: str, doc_count: int) -> int:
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
        sent = 0
        for uid in sorted(self.config.allowed_user_ids):
            if await self.send_text(uid, msg, buttons=buttons):
                sent += 1
        return sent
