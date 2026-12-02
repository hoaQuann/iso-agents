"""Hệ thống Bộ Nhớ Tạm 7 Ngày (Scientific Knowledge Staging Buffer) — Tự tổng hợp, phân loại khoa học, nhắc khi sắp hết hạn và duyệt nạp vào 6 Kho RAG."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.skill_loader import apply_skill_patch_safely, get_skill_registry
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket


DEFAULT_STAGING_TTL_DAYS = 7
DEFAULT_EXPIRY_WARNING_HOURS = 48

CATEGORY_LABELS: dict[str, str] = {
    "iso_requirement": "Yêu cầu tiêu chuẩn ISO / HACCP",
    "ims_merge_rule": "Quy tắc tích hợp IMS & kiểm soát tài liệu",
    "productivity_method": "Phương pháp công cụ NSCL (5S/Kaizen/Lean/KPI)",
    "conformity_regulation": "Quy định Hợp chuẩn (TCVN) & Hợp quy (QCVN)",
    "training_audit_practice": "Thực hành Đào tạo & Đánh giá nội bộ (ISO 19011)",
    "formatting_tcvn6909_rule": "Quy chuẩn trình bày & TCVN 6909:2001",
    "vietnam_law_compliance": "Văn bản Pháp luật Việt Nam (Luật / Nghị định / Thông tư)",
    "domain_best_practice": "Kinh nghiệm tư vấn & áp dụng thực tế",
    "skill_patch_proposal": "Đề xuất bản vá Kỹ năng (Skill Evolution — SK-15)",
}

BUCKET_TO_CATEGORY: dict[str, str] = {
    "kb_iso_standards": "iso_requirement",
    "kb_doc_control_and_ims": "ims_merge_rule",
    "kb_productivity_tools": "productivity_method",
    "kb_conformity_regulations": "conformity_regulation",
    "kb_training_audit": "training_audit_practice",
    "kb_formatting_tcvn6909": "formatting_tcvn6909_rule",
    "kb_vietnam_laws": "vietnam_law_compliance",
}

BUCKET_LABELS: dict[str, str] = {
    "kb_iso_standards": "Kho 1: Tiêu chuẩn Hệ thống Quản lý (ISO/HACCP)",
    "kb_productivity_tools": "Kho 2: Công cụ Cải tiến NSCL (5S/Kaizen/Lean/KPI)",
    "kb_conformity_regulations": "Kho 3: Hợp chuẩn (TCVN) & Hợp quy (QCVN)",
    "kb_training_audit": "Kho 4: Đào tạo Nhận thức & Đánh giá Nội bộ",
    "kb_doc_control_and_ims": "Kho 5: Kiểm soát Tài liệu & Tích hợp IMS/HLS",
    "kb_formatting_tcvn6909": "Kho 6: Quy chuẩn Trình bày & TCVN 6909:2001",
    "kb_vietnam_laws": "Kho 7: Văn bản Pháp luật Việt Nam (Luật, Nghị định, Thông tư)",
    "skill_evolution": "Thư viện Kỹ năng Markdown (skills/*.md)",
}


class ExtractedKnowledgeCandidate(BaseModel):
    """Một mục tri thức được AI tổng hợp & phân loại từ cuộc trò chuyện để đưa vào Bộ nhớ tạm 7 ngày."""

    worth_staging: bool = Field(default=True, description="False nếu chỉ là chào hỏi/xã giao không có giá trị tri thức")
    title: str = Field(..., min_length=4, description="Tiêu đề ngắn gọn, khoa học mô tả tri thức")
    synthesized_content: str = Field(
        ...,
        min_length=15,
        description="Nội dung tri thức đã tổng hợp chuẩn hóa TCVN 6909:2001, đã tổng quát hóa (không lẫn tên riêng khách hàng nhạy cảm)",
    )
    knowledge_category: Literal[
        "iso_requirement",
        "ims_merge_rule",
        "productivity_method",
        "conformity_regulation",
        "training_audit_practice",
        "formatting_tcvn6909_rule",
        "vietnam_law_compliance",
        "domain_best_practice",
    ] = "domain_best_practice"
    suggested_bucket: Literal[
        "kb_iso_standards",
        "kb_productivity_tools",
        "kb_conformity_regulations",
        "kb_training_audit",
        "kb_doc_control_and_ims",
        "kb_formatting_tcvn6909",
        "kb_vietnam_laws",
    ] = "kb_iso_standards"
    confidence_score: float = Field(default=0.8, ge=0.0, le=1.0)


class StagingExtractionBatch(BaseModel):
    candidates: list[ExtractedKnowledgeCandidate] = Field(default_factory=list)


class KnowledgeStagingStore:
    """Quản lý vòng đời 7 ngày của Bộ nhớ Tạm Tri Thức trên Supabase PostgreSQL / SQLite."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()

    def _init_schema(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS knowledge_staging_buffer (
                    candidate_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    synthesized_content TEXT NOT NULL,
                    knowledge_category TEXT NOT NULL,
                    suggested_bucket TEXT NOT NULL,
                    confidence_score REAL NOT NULL DEFAULT 0.8,
                    source_excerpt TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    reviewed_at TEXT NOT NULL DEFAULT '',
                    final_bucket TEXT NOT NULL DEFAULT '',
                    dedup_hash TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_staging_status_expires
                ON knowledge_staging_buffer(status, expires_at)
                """
            )
        # Migration tương thích ngược v3.0: hỗ trợ đồng thời 'rag_fact' và 'skill_patch'
        self.db.ensure_column("knowledge_staging_buffer", "entry_type", "TEXT NOT NULL DEFAULT 'rag_fact'")
        self.db.ensure_column("knowledge_staging_buffer", "payload_json", "TEXT NOT NULL DEFAULT '{}'")

    def stage_skill_patch(
        self,
        *,
        session_id: str,
        proposal: Any,
        now: datetime | None = None,
        ttl_days: int = DEFAULT_STAGING_TTL_DAYS,
    ) -> dict[str, Any] | None:
        """Đưa 1 đề xuất bản vá Skill (`SkillPatchProposal`) vào Bộ nhớ tạm 7 ngày chờ người duyệt."""
        ts_now = now or datetime.now()
        payload_dict = proposal.model_dump(mode="json") if hasattr(proposal, "model_dump") else dict(proposal)
        target_skill_id = str(payload_dict.get("target_skill_id", "SK-05")).strip()
        proposed_section = str(payload_dict.get("proposed_section", "Negative Constraints")).strip()
        addition = normalize_tcvn6909(str(payload_dict.get("markdown_addition", "")).strip())
        trigger_err = normalize_tcvn6909(str(payload_dict.get("trigger_error_summary", "")).strip())
        confidence = float(payload_dict.get("confidence_score", 0.8))

        if not addition or confidence < 0.75:
            return None

        title = normalize_tcvn6909(f"[Skill Patch {target_skill_id} — {proposed_section}] {trigger_err[:80]}")
        dedup_hash = hashlib.sha1(f"skill_patch:{target_skill_id}:{addition.lower()}".encode("utf-8")).hexdigest()[:24]
        existing = self.db.fetchone(
            "SELECT candidate_id FROM knowledge_staging_buffer WHERE dedup_hash = ? AND status = 'pending'",
            (dedup_hash,),
        )
        if existing is not None:
            return None

        cid = f"SKP-{uuid4().hex[:8].upper()}"
        created_iso = ts_now.isoformat(timespec="seconds")
        expires_iso = (ts_now + timedelta(days=ttl_days)).isoformat(timespec="seconds")
        synth_preview = (
            f"Skill đích: {target_skill_id} (Mục: {proposed_section})\n"
            f"Lỗi QA kích hoạt: {trigger_err}\n"
            f"Nội dung đề xuất bổ sung:\n{addition}"
        )
        self.db.execute(
            """
            INSERT INTO knowledge_staging_buffer
            (candidate_id, session_id, title, synthesized_content, knowledge_category, suggested_bucket,
             confidence_score, source_excerpt, status, created_at, expires_at, reviewed_at, final_bucket,
             dedup_hash, entry_type, payload_json)
            VALUES (?, ?, ?, ?, 'skill_patch_proposal', 'skill_evolution', ?, ?, 'pending', ?, ?, '', '', ?, 'skill_patch', ?)
            """,
            (
                cid,
                session_id,
                title,
                synth_preview,
                confidence,
                trigger_err[:320],
                created_iso,
                expires_iso,
                dedup_hash,
                json.dumps(payload_dict, ensure_ascii=False),
            ),
        )
        return {
            "candidate_id": cid,
            "entry_type": "skill_patch",
            "target_skill_id": target_skill_id,
            "title": title,
            "suggested_bucket": "skill_evolution",
            "expires_at": expires_iso,
            "payload": payload_dict,
        }

    @staticmethod
    def _is_trivial_chat(text: str) -> bool:
        cleaned = re.sub(r"[^\wÀ-ỹ\s]", "", text.lower()).strip()
        if len(cleaned) < 20:
            return True
        trivial_starts = ("xin chào", "chào bạn", "hello", "hi ", "ok", "cảm ơn", "thanks", "được rồi", "ừ")
        return any(cleaned == t or (cleaned.startswith(t) and len(cleaned) < 35) for t in trivial_starts)

    _DOMAIN_SIGNALS: tuple[str, ...] = (
        "iso", "tcvn", "qcvn", "hợp chuẩn", "hợp quy", "5s", "kaizen", "lean", "kpi", "mfca",
        "đánh giá", "đào tạo", "quy trình", "tích hợp", "ims", "hls", "lược bỏ", "điều khoản",
        "haccp", "6909", "banner", "landscape", "phương thức", "pt5", "pt7", "quy tắc", "lưu ý",
        "ghi nhớ", "tiêu chuẩn", "hồ sơ", "sổ tay", "kiểm soát",
        "luật", "nghị định", "thông tư", "pháp luật", "nđ-cp", "nghĩa vụ tuân thủ",
    )

    @classmethod
    def _has_domain_signal(cls, text: str) -> bool:
        low_all = (text or "").lower()
        return any(sig in low_all for sig in cls._DOMAIN_SIGNALS)

    def _heuristic_extract(self, user_message: str, assistant_reply: str) -> list[ExtractedKnowledgeCandidate]:
        """Bộ tách lọc & phân loại khoa học tất định (dùng khi offline/dry-run/local GPU hoặc fallback)."""
        if self._is_trivial_chat(user_message):
            return []

        combined = f"{user_message}\n{assistant_reply}"
        # Chỉ đưa vào bộ nhớ tạm nếu có tín hiệu kiến thức nghiệp vụ / quy tắc / tiêu chuẩn
        if not self._has_domain_signal(combined):
            return []

        bucket = classify_document_to_bucket(path_hint="", file_name="", text_preview=combined)
        category = BUCKET_TO_CATEGORY.get(bucket, "domain_best_practice")

        # Tạo tiêu đề ngắn gọn, mạch lạc từ câu hỏi/yêu cầu
        clean_q = re.sub(r"\s+", " ", normalize_tcvn6909(user_message)).strip()
        title = clean_q[:90] + ("..." if len(clean_q) > 90 else "")

        # Tổng hợp nội dung súc tích chuẩn TCVN 6909:2001
        clean_a = re.sub(r"\s+", " ", normalize_tcvn6909(assistant_reply)).strip()
        synth = f"Bối cảnh / Vấn đề: {clean_q}\nNội dung tổng hợp chuẩn hóa: {clean_a[:900]}"

        return [
            ExtractedKnowledgeCandidate(
                worth_staging=True,
                title=title,
                synthesized_content=synth,
                knowledge_category=category,  # type: ignore[arg-type]
                suggested_bucket=bucket,  # type: ignore[arg-type]
                confidence_score=0.78,
            )
        ]

    def extract_and_stage_from_chat(
        self,
        *,
        session_id: str,
        user_message: str,
        assistant_reply: str,
        ttl_days: int = DEFAULT_STAGING_TTL_DAYS,
        now: datetime | None = None,
        router: GeminiRouter | None = None,
    ) -> list[dict[str, Any]]:
        """Tự động tổng hợp tri thức hữu ích từ 1 lượt chat, phân loại khoa học và lưu tạm 7 ngày."""
        if self._is_trivial_chat(user_message):
            return []
        if not self._has_domain_signal(f"{user_message}\n{assistant_reply}"):
            return []

        llm = router or get_gemini_router()
        candidates: list[ExtractedKnowledgeCandidate] = []

        # Trên Local LLM (Ollama / llama.cpp), dùng bộ phân loại tất định (<1ms) thay vì gọi thêm 1 lượt LLM thứ 2 làm chậm phản hồi chat 25-30s!
        if not llm.is_dry_run and not llm.is_ollama:
            try:
                skill = get_skill_registry().get("SK-12")
                prompt = (
                    "Hãy phân tích lượt trò chuyện ISO sau đây. Chỉ trích xuất các kiến thức nghiệp vụ, "
                    "quy tắc chuyên môn, kinh nghiệm áp dụng ISO/NSCL/Hợp chuẩn-Hợp quy/Đào tạo/TCVN 6909:2001 "
                    "CÓ GIÁ TRỊ TÁI SỬ DỤNG cho kho tri thức chung (bỏ qua chào hỏi hoặc dữ liệu mật riêng tư).\n"
                    "Nếu có thông tin tên công ty/MST cụ thể, hãy khử danh tính thành nguyên tắc chung.\n"
                    f"- Người dùng hỏi: {user_message[:1200]}\n"
                    f"- AI trả lời: {assistant_reply[:1800]}\n"
                    "Trả về danh sách tối đa 2 mục tri thức đã tổng hợp sạch chuẩn TCVN 6909:2001."
                )
                batch = llm.generate_structured(
                    prompt,
                    StagingExtractionBatch,
                    system_instruction=skill.build_system_prompt(),
                    tier="gemini_flash",
                )
                if batch is not None:
                    candidates = [c for c in batch.candidates if c.worth_staging]
            except Exception:
                candidates = self._heuristic_extract(user_message, assistant_reply)
        else:
            candidates = self._heuristic_extract(user_message, assistant_reply)

        if not candidates:
            return []

        ts_now = now or datetime.now()
        ts_exp = ts_now + timedelta(days=ttl_days)
        staged: list[dict[str, Any]] = []

        for cand in candidates[:2]:
            clean_title = normalize_tcvn6909(cand.title).strip()
            clean_content = normalize_tcvn6909(cand.synthesized_content).strip()
            dedup_hash = hashlib.sha1(
                f"{cand.suggested_bucket}:{clean_title.lower()}:{clean_content[:160].lower()}".encode("utf-8")
            ).hexdigest()[:20]

            # Chống trùng lặp trong bộ nhớ tạm đang chờ duyệt
            dup = self.db.fetchone(
                "SELECT candidate_id FROM knowledge_staging_buffer WHERE dedup_hash = ? AND status = 'pending'",
                (dedup_hash,),
            )
            if dup is not None:
                continue

            cid = f"KSTG-{uuid4().hex[:8].upper()}"
            excerpt = normalize_tcvn6909(user_message.strip())[:240]
            self.db.execute(
                """
                INSERT INTO knowledge_staging_buffer
                (candidate_id, session_id, title, synthesized_content, knowledge_category, suggested_bucket,
                 confidence_score, source_excerpt, status, created_at, expires_at, reviewed_at, final_bucket, dedup_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, '', '', ?)
                """,
                (
                    cid,
                    session_id,
                    clean_title,
                    clean_content,
                    cand.knowledge_category,
                    cand.suggested_bucket,
                    float(cand.confidence_score),
                    excerpt,
                    ts_now.isoformat(timespec="seconds"),
                    ts_exp.isoformat(timespec="seconds"),
                    dedup_hash,
                ),
            )
            staged.append(
                {
                    "candidate_id": cid,
                    "title": clean_title,
                    "knowledge_category": cand.knowledge_category,
                    "suggested_bucket": cand.suggested_bucket,
                    "expires_at": ts_exp.isoformat(timespec="seconds"),
                }
            )

        return staged

    def expire_overdue_items(self, now: datetime | None = None) -> int:
        """Tự động đánh dấu 'expired' các mục đã quá hạn 7 ngày mà chưa được duyệt."""
        ts_now = (now or datetime.now()).isoformat(timespec="seconds")
        rows = self.db.fetchall(
            "SELECT candidate_id FROM knowledge_staging_buffer WHERE status = 'pending' AND expires_at <= ?",
            (ts_now,),
        )
        if not rows:
            return 0
        self.db.execute(
            "UPDATE knowledge_staging_buffer SET status = 'expired' WHERE status = 'pending' AND expires_at <= ?",
            (ts_now,),
        )
        return len(rows)

    def list_items(
        self,
        *,
        status: str = "pending",
        warn_before_hours: int = DEFAULT_EXPIRY_WARNING_HOURS,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Liệt kê các tri thức trong bộ nhớ tạm kèm số giờ/ngày còn lại trước khi hết hạn 7 ngày."""
        ts_now = now or datetime.now()
        self.expire_overdue_items(now=ts_now)

        if status == "all":
            rows = self.db.fetchall(
                """
                SELECT candidate_id, session_id, title, synthesized_content, knowledge_category,
                       suggested_bucket, confidence_score, source_excerpt, status, created_at,
                       expires_at, reviewed_at, final_bucket, entry_type, payload_json
                FROM knowledge_staging_buffer
                ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT candidate_id, session_id, title, synthesized_content, knowledge_category,
                       suggested_bucket, confidence_score, source_excerpt, status, created_at,
                       expires_at, reviewed_at, final_bucket, entry_type, payload_json
                FROM knowledge_staging_buffer
                WHERE status = ?
                ORDER BY expires_at ASC LIMIT ?
                """,
                (status, limit),
            )

        items: list[dict[str, Any]] = []
        for r in rows:
            exp_dt = datetime.fromisoformat(str(r[10]))
            delta_hours = max(0.0, (exp_dt - ts_now).total_seconds() / 3600.0)
            is_expiring = (str(r[8]) == "pending") and (delta_hours <= float(warn_before_hours))
            entry_type = str(r[13] or "rag_fact")
            try:
                payload = json.loads(str(r[14] or "{}"))
            except Exception:
                payload = {}
            items.append(
                {
                    "candidate_id": r[0],
                    "session_id": r[1],
                    "entry_type": entry_type,
                    "payload": payload,
                    "title": r[2],
                    "synthesized_content": r[3],
                    "knowledge_category": r[4],
                    "category_label": CATEGORY_LABELS.get(str(r[4]), str(r[4])),
                    "suggested_bucket": r[5],
                    "bucket_label": BUCKET_LABELS.get(str(r[5]), str(r[5])),
                    "confidence_score": round(float(r[6]), 2),
                    "source_excerpt": r[7],
                    "status": r[8],
                    "created_at": r[9],
                    "expires_at": r[10],
                    "reviewed_at": r[11],
                    "final_bucket": r[12],
                    "hours_remaining": round(delta_hours, 1),
                    "days_remaining": round(delta_hours / 24.0, 1),
                    "expiring_soon": is_expiring,
                }
            )
        return items

    def build_weekly_digest(
        self,
        *,
        warn_before_hours: int = DEFAULT_EXPIRY_WARNING_HOURS,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Tổng hợp Bản Tóm Tắt Bộ Nhớ Tạm 7 Ngày phân nhóm khoa học theo 6 Kho RAG để hỏi người dùng quyết định."""
        ts_now = now or datetime.now()
        expired_now = self.expire_overdue_items(now=ts_now)
        pending = self.list_items(status="pending", warn_before_hours=warn_before_hours, now=ts_now)
        expiring_soon = [it for it in pending if it["expiring_soon"]]

        grouped: dict[str, list[dict[str, Any]]] = {}
        for it in pending:
            grouped.setdefault(it["suggested_bucket"], []).append(it)

        md_lines: list[str] = []
        if not pending:
            md_lines.append("Hiện không có mục tri thức nào đang chờ duyệt trong Bộ nhớ tạm 7 ngày.")
        else:
            if expiring_soon:
                md_lines.append(
                    f"**CẢNH BÁO SẮP HẾT HẠN 7 NGÀY:** Có **{len(expiring_soon)}/{len(pending)}** tri thức trong bộ nhớ tạm "
                    f"sẽ tự động hết hạn trong vòng <= {warn_before_hours} giờ tới. Mời bạn chọn mục nào **Lưu vào Kho RAG** và mục nào **Loại bỏ**:"
                )
            else:
                md_lines.append(
                    f"**Bản tóm tắt Bộ nhớ tạm 7 ngày:** Hiện có **{len(pending)}** tri thức đã được AI tổng hợp & phân loại khoa học đang chờ bạn duyệt:"
                )

            for bucket_id, b_items in grouped.items():
                md_lines.append(f"\n### {BUCKET_LABELS.get(bucket_id, bucket_id)} ({len(b_items)} mục)")
                for it in b_items:
                    urg = " [SẮP HẾT HẠN]" if it["expiring_soon"] else ""
                    md_lines.append(
                        f"- `{it['candidate_id']}` **{it['title']}**{urg} "
                        f"— *{it['category_label']}* (còn {it['days_remaining']} ngày / {it['hours_remaining']} giờ)"
                    )

        return {
            "total_pending": len(pending),
            "expiring_soon_count": len(expiring_soon),
            "newly_expired_count": expired_now,
            "warn_before_hours": warn_before_hours,
            "items": pending,
            "expiring_soon_items": expiring_soon,
            "grouped_by_bucket": grouped,
            "digest_markdown": normalize_tcvn6909("\n".join(md_lines)),
        }

    def review_candidates(
        self,
        decisions: list[dict[str, Any]],
        *,
        router: GeminiRouter | None = None,
        skills_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Áp dụng quyết định của người dùng:
        - `entry_type='rag_fact'` + Approve -> nạp bền vững vào đúng 1 trong 7 Kho RAG.
        - `entry_type='skill_patch'` + Approve -> sao lưu vào `skills/_history/`, khóa SHA-256 Frontmatter và vá `skills/*.md`.
        - Reject -> loại bỏ.
        """
        ts_now = datetime.now().isoformat(timespec="seconds")
        approved_count = 0
        rejected_count = 0
        skill_patches_applied = 0
        total_chunks = 0
        details: list[dict[str, Any]] = []

        for dec in decisions:
            cid = str(dec.get("candidate_id", "")).strip()
            action = str(dec.get("decision", "")).strip().lower()
            override_bucket = str(dec.get("target_bucket", "") or "").strip()

            row = self.db.fetchone(
                """
                SELECT title, synthesized_content, knowledge_category, suggested_bucket, session_id,
                       entry_type, payload_json
                FROM knowledge_staging_buffer WHERE candidate_id = ?
                """,
                (cid,),
            )
            if row is None:
                details.append({"candidate_id": cid, "status": "not_found"})
                continue

            title, content, category, suggested_bucket, ses_id, entry_type, payload_json = row
            entry_type = str(entry_type or "rag_fact")
            final_bucket = override_bucket or str(suggested_bucket)

            if action == "approve" and entry_type == "skill_patch":
                payload = json.loads(str(payload_json or "{}"))
                patch_res = apply_skill_patch_safely(
                    skill_id=str(payload.get("target_skill_id", "")),
                    proposed_section=str(payload.get("proposed_section", "Negative Constraints")),
                    markdown_addition=str(payload.get("markdown_addition", "")),
                    skills_dir=skills_dir,
                    candidate_id=cid,
                )
                self.db.execute(
                    """
                    UPDATE knowledge_staging_buffer
                    SET status = 'approved', reviewed_at = ?, final_bucket = ?
                    WHERE candidate_id = ?
                    """,
                    (ts_now, f"skill:{patch_res['skill_id']}", cid),
                )
                approved_count += 1
                skill_patches_applied += 1
                details.append(
                    {
                        "candidate_id": cid,
                        "entry_type": "skill_patch",
                        "decision": "approved",
                        **patch_res,
                    }
                )
            elif action == "approve":
                full_doc = (
                    f"# {title}\n"
                    f"- Mã tri thức: {cid}\n"
                    f"- Phân loại khoa học: {CATEGORY_LABELS.get(str(category), str(category))}\n"
                    f"- Nguồn phiên: {ses_id}\n"
                    f"- Ngày phê duyệt nạp RAG: {ts_now}\n\n"
                    f"{content}\n"
                )
                chunks_added = ingest_text_to_bucket(
                    raw_text=full_doc,
                    source_name=f"curated_{cid}.md",
                    bucket_id=final_bucket,
                    extra_metadata={
                        "origin": "curated_staging_7d",
                        "candidate_id": cid,
                        "knowledge_category": str(category),
                    },
                    db=self.db,
                    router=router,
                )
                self.db.execute(
                    """
                    UPDATE knowledge_staging_buffer
                    SET status = 'approved', reviewed_at = ?, final_bucket = ?
                    WHERE candidate_id = ?
                    """,
                    (ts_now, final_bucket, cid),
                )
                approved_count += 1
                total_chunks += chunks_added
                details.append(
                    {
                        "candidate_id": cid,
                        "entry_type": "rag_fact",
                        "decision": "approved",
                        "final_bucket": final_bucket,
                        "chunks_added": chunks_added,
                    }
                )
            elif action == "reject":
                self.db.execute(
                    """
                    UPDATE knowledge_staging_buffer
                    SET status = 'rejected', reviewed_at = ?
                    WHERE candidate_id = ?
                    """,
                    (ts_now, cid),
                )
                rejected_count += 1
                details.append({"candidate_id": cid, "entry_type": entry_type, "decision": "rejected"})

        return {
            "approved_count": approved_count,
            "rejected_count": rejected_count,
            "skill_patches_applied": skill_patches_applied,
            "total_chunks_added": total_chunks,
            "details": details,
        }


_DEFAULT_STAGING: KnowledgeStagingStore | None = None


def get_staging_store() -> KnowledgeStagingStore:
    global _DEFAULT_STAGING
    if _DEFAULT_STAGING is None:
        _DEFAULT_STAGING = KnowledgeStagingStore()
    return _DEFAULT_STAGING
