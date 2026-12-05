"""DOCX Edit-Delta Learner & Template Field-Mapping Inference (Tầng 1 & Tầng 2 Tự Học).

- **Template Field-Mapping Cache:** Tự học `slot_id -> field_role` (VD: `company_upper`, `company_name`,
  `tax_code`, `hq_address`, `exec_address`, `scope_app`, `effective_date`) sau mỗi lượt `template_clone_llm`
  thành công hoặc từ file `.docx` người dùng đã sửa tay. Nhờ đó, khách hàng thứ 2+ và chế độ fallback khi `429`
  vẫn điền đúng 100% ô trống/header mà tốn 0 token LLM.
- **DOCX Edit-Delta Engine:** So sánh file `.docx` AI xuất so với file `.docx` người dùng đã chỉnh tay & chốt,
  khử thông tin riêng tư (tên công ty, MST, SĐT, email) và rút ra ứng viên bài học gửi **SK-18 Learning Governor**
  kiểm duyệt trước khi đề xuất vá `skills/*.md`.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import re
from typing import Any, Literal

from docx import Document
from pydantic import BaseModel, Field

from src.core.state import CompanyProfile
from src.formatting.docx_template_tailor import SlotUpdate, collect_document_slots
from src.formatting.tcvn6909_validator import normalize_tcvn6909


class SlotDeltaItem(BaseModel):
    slot_id: str
    location: str
    category: Literal[
        "company_field_fix",
        "blank_filled",
        "clause_citation_added",
        "phrasing_refined",
        "text_removed",
    ]
    before_excerpt: str
    after_excerpt: str
    inferred_role: str = ""


class EditDeltaReport(BaseModel):
    doc_code: str = ""
    ai_file_name: str = ""
    approved_file_name: str = ""
    total_ai_slots: int = 0
    total_approved_slots: int = 0
    changed_slots_count: int = 0
    category_counts: dict[str, int] = Field(default_factory=dict)
    learned_slot_map: dict[str, dict[str, str]] = Field(default_factory=dict)
    deltas: list[SlotDeltaItem] = Field(default_factory=list)
    reusable_lessons: list[str] = Field(default_factory=list)
    candidate_skill_patches: list[dict[str, Any]] = Field(default_factory=list)
    summary_vi: str = ""


def compute_file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _redact_client_pii(text: str, profile: CompanyProfile | None = None) -> str:
    """Ẩn dữ liệu nhạy cảm khách hàng (tên DN, MST, email, SĐT) trước khi sinh bài học dùng chung."""
    out = normalize_tcvn6909(text or "")
    if profile is not None:
        for val, token in (
            (profile.company_full_name, "[TÊN_DN]"),
            (profile.tax_code, "[MST]"),
            (profile.hq_address, "[ĐỊA_CHỈ]"),
        ):
            v = (val or "").strip()
            if len(v) >= 4:
                out = re.sub(re.escape(v), token, out, flags=re.IGNORECASE)
    out = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[EMAIL]", out)
    out = re.sub(r"(?<!\d)(?:0|\+84)[\d.\-\s]{8,12}\d(?!\d)", "[SDT]", out)
    out = re.sub(r"\b\d{10}(?:-\d{3})?\b", "[MST]", out)
    return out


def _detect_profile_role_in_change(old_txt: str, new_txt: str, profile: CompanyProfile) -> dict[str, str] | None:
    """Xác định xem đoạn `old_txt -> new_txt` có phải là điền trực tiếp 1 trường chuẩn trong `CompanyProfile` không."""
    o = normalize_tcvn6909(old_txt).strip()
    n = normalize_tcvn6909(new_txt).strip()
    if not n or o == n:
        return None

    label_prefix = ""
    n_body = n
    o_body = o
    if ":" in o and ":" in n:
        op, orst = o.split(":", 1)
        np_, nrst = n.split(":", 1)
        if op.strip().lower() == np_.strip().lower() and len(op) <= 55:
            label_prefix = np_.strip() + ": "
            o_body = orst.strip()
            n_body = nrst.strip()

    comp_full = normalize_tcvn6909(profile.company_full_name).strip()
    comp_upper = comp_full.upper()
    tax = (profile.tax_code or "").strip()
    hq = normalize_tcvn6909(profile.hq_address).strip()
    exec_addr = normalize_tcvn6909("; ".join(profile.execution_addresses or [])).strip()
    scope_app = normalize_tcvn6909(profile.scopes.application_scope or profile.scopes.assessment_scope).strip()
    scope_cert = normalize_tcvn6909(profile.scopes.certification_scope or profile.scopes.assessment_scope).strip()

    def _exact_or_colon(target_val: str, role: str) -> dict[str, str] | None:
        if not target_val or len(target_val) < 4:
            return None
        if target_val == n_body and target_val != o_body:
            return {
                "role": role,
                "mode": "after_colon" if label_prefix else "whole_slot",
                "label_prefix": label_prefix,
            }
        return None

    for candidate in (
        _exact_or_colon(comp_upper, "company_upper"),
        _exact_or_colon(comp_full, "company_name"),
        _exact_or_colon(tax, "tax_code"),
        _exact_or_colon(hq, "hq_address"),
        _exact_or_colon(exec_addr, "exec_address"),
        _exact_or_colon(scope_cert, "scope_cert"),
        _exact_or_colon(scope_app, "scope_app"),
    ):
        if candidate is not None:
            return candidate

    # Nếu nhãn chứa từ khóa rõ ràng và toàn bộ vế sau chứa tên công ty / MST
    if label_prefix:
        low_lbl = label_prefix.lower()
        if any(k in low_lbl for k in ("mã số thuế", "mst")) and tax and tax in n_body:
            return {"role": "tax_code", "mode": "after_colon", "label_prefix": label_prefix}
        if any(k in low_lbl for k in ("địa chỉ", "trụ sở")) and hq and hq.lower() in n_body.lower():
            return {"role": "hq_address", "mode": "after_colon", "label_prefix": label_prefix}
        if "phạm vi" in low_lbl and scope_app and scope_app.lower() in n_body.lower():
            return {"role": "scope_app", "mode": "after_colon", "label_prefix": label_prefix}

    return None


def infer_slot_map_from_tailored_docx(
    source_docx_path: str | Path,
    tailored_docx_path: str | Path,
    profile: CompanyProfile,
) -> tuple[dict[str, dict[str, str]], int]:
    """Tự suy luận bản đồ `slot_id -> {role, mode, label_prefix}` bằng cách đối chiếu mẫu gốc vs file đã clone."""
    src_slots = collect_document_slots(Document(str(source_docx_path)))
    dst_slots = collect_document_slots(Document(str(tailored_docx_path)))
    dst_by_id = {s.slot_id: s for s in dst_slots}
    learned: dict[str, dict[str, str]] = {}
    for s in src_slots:
        if s.has_field_code:
            continue
        d = dst_by_id.get(s.slot_id)
        if d is None or d.text == s.text:
            continue
        meta = _detect_profile_role_in_change(s.text, d.text, profile)
        if meta is not None:
            meta["location"] = s.location
            learned[s.slot_id] = meta
    return learned, len(src_slots)


def resolve_role_value(role: str, profile: CompanyProfile) -> str:
    today_str = datetime.now().strftime("%d/%m/%Y")
    mapping = {
        "company_upper": normalize_tcvn6909(profile.company_full_name).strip().upper(),
        "company_name": normalize_tcvn6909(profile.company_full_name).strip(),
        "company_short": normalize_tcvn6909(profile.company_short_name).strip(),
        "tax_code": (profile.tax_code or "").strip(),
        "hq_address": normalize_tcvn6909(profile.hq_address).strip(),
        "exec_address": normalize_tcvn6909("; ".join(profile.execution_addresses or [profile.hq_address])).strip(),
        "scope_app": normalize_tcvn6909(profile.scopes.application_scope or profile.scopes.assessment_scope).strip(),
        "scope_cert": normalize_tcvn6909(profile.scopes.certification_scope or profile.scopes.assessment_scope).strip(),
        "effective_date": today_str,
    }
    return mapping.get(role, "")


def build_slot_updates_from_cached_map(
    cached_slot_map: dict[str, dict[str, str]],
    profile: CompanyProfile,
    *,
    existing_slot_ids: set[str] | None = None,
) -> list[SlotUpdate]:
    """Sinh danh sách `SlotUpdate` từ `template_slot_maps` đã học (tốn 0 token LLM!)."""
    skip = existing_slot_ids or set()
    updates: list[SlotUpdate] = []
    for sid, meta in cached_slot_map.items():
        if sid in skip or not isinstance(meta, dict):
            continue
        role = str(meta.get("role", "")).strip()
        val = resolve_role_value(role, profile)
        if not val:
            continue
        mode = str(meta.get("mode", "whole_slot"))
        prefix = str(meta.get("label_prefix", ""))
        new_txt = f"{prefix}{val}" if (mode == "after_colon" and prefix) else val
        updates.append(
            SlotUpdate(
                slot_id=sid,
                new_text=new_txt,
                reason=f"Tái sử dụng bản đồ slot đã học ({role})",
            )
        )
    return updates


def _is_blank_template_text(text: str) -> bool:
    t = (text or "").strip()
    if ":" in t:
        t = t.split(":", 1)[1].strip()
    if not t:
        return True
    return bool(re.fullmatch(r"[.\-…_\s/\[\]{}()]+", t)) or bool(re.search(r"\[Bổ sung", t, flags=re.IGNORECASE))


def compute_docx_edit_delta(
    ai_docx_path: str | Path,
    approved_docx_path: str | Path,
    *,
    profile: CompanyProfile | None = None,
    doc_code: str = "",
    target_skill_id: str = "SK-05",
    max_deltas: int = 40,
) -> EditDeltaReport:
    """So sánh bản `.docx` AI xuất so với bản `.docx` người dùng sửa tay & chốt để rút bài học an toàn (ẩn PII)."""
    ai_p = Path(ai_docx_path)
    ap_p = Path(approved_docx_path)
    ai_slots = collect_document_slots(Document(str(ai_p)))
    ap_slots = collect_document_slots(Document(str(ap_p)))

    ap_by_id = {s.slot_id: s for s in ap_slots}
    deltas: list[SlotDeltaItem] = []
    cat_counts: dict[str, int] = {}
    learned_map: dict[str, dict[str, str]] = {}
    added_clauses: list[str] = []

    clause_re = re.compile(r"\b(?:ISO|TCVN|QCVN)\s*[0-9A-Z/-]+(?::20\d{2})?|\bđiều\s*\d+(?:\.\d+)*\b", flags=re.IGNORECASE)

    for s in ai_slots:
        if s.has_field_code:
            continue
        ap = ap_by_id.get(s.slot_id)
        if ap is None:
            cat = "text_removed"
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            if len(deltas) < max_deltas:
                deltas.append(
                    SlotDeltaItem(
                        slot_id=s.slot_id,
                        location=s.location,
                        category=cat,
                        before_excerpt=_redact_client_pii(s.text, profile)[:160],
                        after_excerpt="(đã xóa)",
                    )
                )
            continue

        if s.text.strip() == ap.text.strip():
            continue

        role_meta = _detect_profile_role_in_change(s.text, ap.text, profile) if profile is not None else None
        inferred_role = ""
        if role_meta is not None:
            cat = "company_field_fix"
            inferred_role = role_meta["role"]
            role_meta["location"] = s.location
            learned_map[s.slot_id] = role_meta
        elif _is_blank_template_text(s.text) and not _is_blank_template_text(ap.text):
            cat = "blank_filled"
        else:
            old_cl = {m.lower() for m in clause_re.findall(s.text)}
            new_cl = [m for m in clause_re.findall(ap.text) if m.lower() not in old_cl]
            if new_cl:
                cat = "clause_citation_added"
                added_clauses.extend(new_cl[:3])
            else:
                cat = "phrasing_refined"

        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        if len(deltas) < max_deltas:
            deltas.append(
                SlotDeltaItem(
                    slot_id=s.slot_id,
                    location=s.location,
                    category=cat,
                    before_excerpt=_redact_client_pii(s.text, profile)[:160],
                    after_excerpt=_redact_client_pii(ap.text, profile)[:160],
                    inferred_role=inferred_role,
                )
            )

    total_changed = sum(cat_counts.values())
    reusable_lessons: list[str] = []
    candidate_patches: list[dict[str, Any]] = []

    if cat_counts.get("company_field_fix", 0) > 0:
        roles = sorted({v["role"] for v in learned_map.values()})
        reusable_lessons.append(
            f"Đã học {len(learned_map)} vị trí trường doanh nghiệp ({', '.join(roles)}) để tự điền chính xác cho các khách hàng sau."
        )
    if cat_counts.get("blank_filled", 0) >= 2:
        msg = (
            f"Người dùng phải tự điền bổ sung {cat_counts['blank_filled']} ô biểu mẫu còn trống (`....` / `[Bổ sung]`) "
            f"trên nhóm tài liệu `{doc_code or ai_p.stem}`."
        )
        reusable_lessons.append(msg)
        candidate_patches.append(
            {
                "target_skill_id": target_skill_id,
                "trigger_error_summary": f"Edit-Delta: {cat_counts['blank_filled']} ô trống biểu mẫu chưa tự điền",
                "root_cause_category": "edge_case_sop",
                "proposed_section": "SOP",
                "markdown_addition": normalize_tcvn6909(
                    f"- **Quy tắc từ bản duyệt người dùng (Edit-Delta):** Khi chỉnh sửa biểu mẫu tương tự `{ai_p.stem}`, "
                    "rà soát đầy đủ các trường sau dấu `:` và ô chấm `....` có thể suy ra từ `CompanyProfile` "
                    "(tên doanh nghiệp, phạm vi, địa chỉ, phòng ban, ngày ban hành) để giảm thao tác điền tay."
                ),
                "confidence_score": 0.86,
                "origin": "user_edit_delta",
            }
        )
    unique_clauses = list(dict.fromkeys(added_clauses))[:5]
    if unique_clauses:
        reusable_lessons.append(
            f"Người dùng bổ sung tham chiếu tiêu chuẩn/điều khoản: {', '.join(unique_clauses)}."
        )
        candidate_patches.append(
            {
                "target_skill_id": target_skill_id,
                "trigger_error_summary": f"Edit-Delta: thiếu tham chiếu {', '.join(unique_clauses[:3])}",
                "root_cause_category": "rag_routing_hint",
                "proposed_section": "SOP",
                "markdown_addition": normalize_tcvn6909(
                    f"- **Tham chiếu ưu tiên (Edit-Delta):** Khi may đo tài liệu nhóm `{ai_p.stem}`, "
                    f"đối chiếu & trích dẫn rõ các điều khoản/chuẩn: {', '.join(unique_clauses)} (khi phù hợp phạm vi)."
                ),
                "confidence_score": 0.84,
                "origin": "user_edit_delta",
            }
        )
    if cat_counts.get("phrasing_refined", 0) >= 3:
        reusable_lessons.append(
            f"Người dùng tinh chỉnh văn phong/câu chữ tại {cat_counts['phrasing_refined']} đoạn (đã ẩn PII trong báo cáo delta)."
        )

    summary = (
        f"Edit-Delta `{doc_code or ai_p.name}`: phát hiện {total_changed} slot thay đổi "
        f"(học {len(learned_map)} vị trí trường DN, {len(candidate_patches)} đề xuất bài học chờ SK-18 kiểm duyệt)."
    )
    return EditDeltaReport(
        doc_code=doc_code,
        ai_file_name=ai_p.name,
        approved_file_name=ap_p.name,
        total_ai_slots=len(ai_slots),
        total_approved_slots=len(ap_slots),
        changed_slots_count=total_changed,
        category_counts=cat_counts,
        learned_slot_map=learned_map,
        deltas=deltas,
        reusable_lessons=reusable_lessons,
        candidate_skill_patches=candidate_patches,
        summary_vi=summary,
    )
