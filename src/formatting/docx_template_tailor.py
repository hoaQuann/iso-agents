"""In-Place DOCX Template Tailor Engine (Phương án A — Giữ nguyên 100% layout file .docx gốc).

Hỗ trợ đọc & chỉnh sửa trực tiếp văn bản trên bản sao file Word (.docx) mẫu của doanh nghiệp:
- Giữ nguyên tuyệt đối: font, cỡ chữ, đậm/nghiêng/màu (`w:rPr`), viền bảng, ô gộp (merged cells),
  logo/ảnh (`w:drawing`, `w:pict`), Header/Footer Banner (kể cả first_page/even_page),
  tab/field codes (`PAGE`, `NUMPAGES`), và cả TextBox/Shape (`w:txbxContent`).
- An toàn với trường hợp Word tách 1 cụm từ qua nhiều `<w:r>` liên tiếp (do spellcheck/`proofErr`).
- Tự động chuẩn hóa toàn bộ text về Unicode dựng sẵn TCVN 6909:2001 (NFC).
"""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from pydantic import BaseModel, Field, field_validator

from src.core.state import CompanyProfile, DocumentPlanItem, QAReport
from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.template_tailor")

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
TAG_P = f"{{{W_NS}}}p"
TAG_R = f"{{{W_NS}}}r"
TAG_T = f"{{{W_NS}}}t"
TAG_FLD_CHAR = f"{{{W_NS}}}fldChar"
TAG_INSTR_TEXT = f"{{{W_NS}}}instrText"
TAG_TXBX_CONTENT = f"{{{W_NS}}}txbxContent"
TAG_HYPERLINK = f"{{{W_NS}}}hyperlink"
TAG_TBL = f"{{{W_NS}}}tbl"
TAG_TR = f"{{{W_NS}}}tr"
TAG_TC = f"{{{W_NS}}}tc"
TAG_DRAWING = f"{{{W_NS}}}drawing"
TAG_PICT = f"{{{W_NS}}}pict"

MAX_PROMPT_CHARS = 22_000
MAX_SLOTS_IN_PROMPT = 360


# ==============================================================================
# 1. PYDANTIC SCHEMA CHO KẾ HOẠCH CHỈNH SỬA IN-PLACE (LLM STRUCTURED OUTPUT)
# ==============================================================================


class TextReplacement(BaseModel):
    """Một cặp tìm-và-thay áp dụng trên toàn bộ file .docx (body, bảng, header, footer, textbox)."""

    old_text: str = Field(..., description="Chuỗi cũ xuất hiện nguyên văn trong file mẫu cần thay.")
    new_text: str = Field(..., description="Chuỗi mới thay vào (để rỗng hoặc placeholder '[Bổ sung ...]' nếu cần xóa dữ liệu khách hàng cũ).")
    case_insensitive: bool = Field(default=False, description="True nếu muốn khớp không phân biệt hoa/thường.")
    reason: str = Field(default="", description="Lý do ngắn gọn (VD: tên công ty cũ, MST, địa chỉ, năm tiêu chuẩn).")

    @field_validator("old_text")
    @classmethod
    def validate_old_text_length(cls, value: str) -> str:
        """Kiểm tra độ dài tối thiểu bằng Python sau khi parse thay vì ép vào JSON Schema."""
        if len(value.strip()) < 2:
            raise ValueError("old_text phải có ít nhất 2 ký tự.")
        return value


class SlotUpdate(BaseModel):
    """Cập nhật có kiểm soát 1 đoạn văn / ô bảng cụ thể theo slot_id (VD: S001)."""

    slot_id: str = Field(..., description="Mã slot đúng nguyên văn dạng S001, S002... từ danh sách trích xuất.")
    new_text: str = Field(..., description="Nội dung mới đầy đủ của đoạn/ô đó (giữ nguyên nhãn đầu dòng như 'Địa chỉ:' nếu có).")
    reason: str = Field(default="", description="Lý do chỉnh sửa (VD: cập nhật phạm vi, phòng ban, điều khoản ISO 9001:2026).")


class TemplateEditPlan(BaseModel):
    """Kế hoạch chỉnh sửa tối thiểu, có kiểm soát lên file .docx mẫu gốc."""

    legacy_entities: list[str] = Field(
        default_factory=list,
        description="Danh sách tên công ty cũ / tên viết tắt cũ / MST cũ phát hiện trong mẫu (phục vụ QA chống rò rỉ).",
    )
    global_replacements: list[TextReplacement] = Field(
        default_factory=list,
        description="Danh sách thay thế toàn tài liệu (tên công ty IN HOA & thường, viết tắt, MST, địa chỉ, SĐT/email cũ, năm phiên bản ISO).",
    )
    slot_updates: list[SlotUpdate] = Field(
        default_factory=list,
        description="Chỉ liệt kê các slot THẬT SỰ cần căn chỉnh câu chữ/phạm vi/phòng ban/điều khoản; KHÔNG lặp lại đoạn giữ nguyên.",
    )
    summary_vi: str = Field(default="", description="Tóm tắt ngắn gọn các hạng mục đã sửa.")

    @field_validator("global_replacements", mode="before")
    @classmethod
    def filter_short_replacements(cls, value: Any) -> Any:
        """Lọc bỏ mục old_text quá ngắn từ LLM trước khi validate từng phần tử."""
        if not isinstance(value, list):
            return value
        return [
            item
            for item in value
            if not (isinstance(item, dict) and isinstance(item.get("old_text"), str) and len(item["old_text"].strip()) < 2)
        ]


@dataclass
class ParagraphSlot:
    """Ánh xạ 1:1 giữa mã slot (`S001`) và phần tử XML `<w:p>` thực tế trong `.docx`."""

    slot_id: str
    location: str
    p_el: Any
    text: str
    has_field_code: bool


# ==============================================================================
# 2. DUYỆT TOÀN BỘ `<w:p>` AN TOÀN (BODY + BẢNG + HEADER/FOOTER + TEXTBOX)
# ==============================================================================


def _direct_text_elements(p_el: Any) -> list[Any]:
    """Lấy toàn bộ `<w:t>` thuộc đoạn `p_el` (bao gồm trong `<w:hyperlink>`),
    NHƯNG KHÔNG đi sâu vào `<w:txbxContent>` lồng bên trong (tránh sửa đúp TextBox)."""
    t_elems: list[Any] = []
    for child in p_el:
        if child.tag == TAG_R:
            for sub in child:
                if sub.tag == TAG_T:
                    t_elems.append(sub)
        elif child.tag == TAG_HYPERLINK:
            for sub in child:
                if sub.tag == TAG_R:
                    for leaf in sub:
                        if leaf.tag == TAG_T:
                            t_elems.append(leaf)
    return t_elems


def _paragraph_has_field_code(p_el: Any) -> bool:
    """Phát hiện đoạn chứa field Word động (`PAGE`, `NUMPAGES`, `TOC`, `REF`...)."""
    for child in p_el:
        if child.tag == TAG_R:
            for sub in child:
                if sub.tag in (TAG_FLD_CHAR, TAG_INSTR_TEXT):
                    return True
    return False


def _paragraph_plain_text(p_el: Any) -> str:
    return "".join((t.text or "") for t in _direct_text_elements(p_el))


def _set_t_text(t_el: Any, value: str) -> None:
    t_el.text = value
    if value and (value[0].isspace() or value[-1].isspace()):
        t_el.set(XML_SPACE, "preserve")
    elif XML_SPACE in t_el.attrib:
        del t_el.attrib[XML_SPACE]


def _walk_container_paragraphs(
    container_el: Any,
    location_prefix: str,
    seen_p_els: set[Any],
    out: list[tuple[str, Any]],
) -> None:
    """Duyệt thứ tự tự nhiên body/header/footer/table cell + các TextBox lồng nhau.
    Giữ trực tiếp `lxml._Element` trong `seen_p_els` (không dùng `id()` để tránh tái sử dụng địa chỉ sau GC);
    duyệt `<w:tc>` trực tiếp từ XML nên ô gộp (`gridSpan`) không bao giờ bị lặp."""
    tbl_idx = 0
    for child in container_el:
        if child.tag == TAG_P:
            if child not in seen_p_els:
                seen_p_els.add(child)
                out.append((location_prefix, child))
            # Duyệt các TextBox (`w:txbxContent`) neo bên trong đoạn văn này (Word lưu ở cả Choice & Fallback)
            for txbx in child.iter(TAG_TXBX_CONTENT):
                _walk_container_paragraphs(txbx, f"{location_prefix}_TXBX", seen_p_els, out)
        elif child.tag == TAG_TBL:
            tbl_idx += 1
            t_loc = f"{location_prefix}_T{tbl_idx}"
            for tr in child.findall(TAG_TR):
                for tc in tr.findall(TAG_TC):
                    _walk_container_paragraphs(tc, t_loc, seen_p_els, out)


def collect_document_slots(doc: Document) -> list[ParagraphSlot]:
    """Thu thập mọi đoạn văn `<w:p>` có chữ (Header, Footer, Body, Bảng, TextBox) của file `.docx`."""
    raw_items: list[tuple[str, Any]] = []
    seen_p: set[Any] = set()
    seen_hf_el: set[Any] = set()

    # 1. Headers & Footers của tất cả Sections (kể cả first_page & even_page)
    for s_idx, sec in enumerate(doc.sections, start=1):
        hf_pairs = [
            (f"S{s_idx}_HDR", sec.header),
            (f"S{s_idx}_FHDR", sec.first_page_header),
            (f"S{s_idx}_EHDR", sec.even_page_header),
            (f"S{s_idx}_FTR", sec.footer),
            (f"S{s_idx}_FFTR", sec.first_page_footer),
            (f"S{s_idx}_EFTR", sec.even_page_footer),
        ]
        for label, hf in hf_pairs:
            if hf is None or hf.is_linked_to_previous:
                continue
            el = hf._element
            if el in seen_hf_el:
                continue
            seen_hf_el.add(el)
            _walk_container_paragraphs(el, label, seen_p, raw_items)

    # 2. Body chính (đoạn + bảng + bảng lồng + TextBox)
    _walk_container_paragraphs(doc.element.body, "BODY", seen_p, raw_items)

    slots: list[ParagraphSlot] = []
    counter = 0
    for loc, p_el in raw_items:
        txt = _paragraph_plain_text(p_el)
        if not txt.strip():
            continue
        counter += 1
        slots.append(
            ParagraphSlot(
                slot_id=f"S{counter:03d}",
                location=loc,
                p_el=p_el,
                text=normalize_tcvn6909(txt),
                has_field_code=_paragraph_has_field_code(p_el),
            )
        )
    return slots


def extract_full_text_from_docx(docx_path: str | Path) -> str:
    """Trích toàn bộ text thực tế từ file `.docx` (bao gồm Header/Footer, Bảng & TextBox) phục vụ QA."""
    doc = Document(str(docx_path))
    slots = collect_document_slots(doc)
    return "\n".join(s.text for s in slots if s.text.strip())


# ==============================================================================
# 3. THAY THẾ VĂN BẢN GIỮ NGUYÊN RUN FORMATTING (`w:rPr`)
# ==============================================================================


def _replace_span_across_t_elements(t_elems: list[Any], start: int, end: int, replacement: str) -> None:
    """Thay thế đoạn ký tự `[start:end]` trên danh sách `<w:t>` liên tiếp, giữ nguyên `w:rPr` của run đầu tiên."""
    pos = 0
    inserted = False
    for t_el in t_elems:
        chunk = t_el.text or ""
        c_len = len(chunk)
        c_start = pos
        c_end = pos + c_len
        pos = c_end
        if c_end <= start or c_start >= end:
            continue
        local_s = max(0, start - c_start)
        local_e = min(c_len, end - c_start)
        if not inserted:
            new_chunk = chunk[:local_s] + replacement + chunk[local_e:]
            _set_t_text(t_el, new_chunk)
            inserted = True
        else:
            new_chunk = chunk[:local_s] + chunk[local_e:]
            _set_t_text(t_el, new_chunk)


def _match_case_style(matched: str, replacement: str) -> str:
    """Giữ kiểu IN HOA nếu cụm gốc trong mẫu là toàn bộ IN HOA (VD: tên công ty trên tiêu ngữ/banner).
    Không tự viết HOA giá trị thay thế cho placeholder dạng `{{...}}` hoặc `[...]`."""
    stripped = matched.strip()
    if (stripped.startswith("{{") and stripped.endswith("}}")) or (stripped.startswith("[") and stripped.endswith("]")):
        return replacement
    letters = [c for c in stripped if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):
        rep_letters = [c for c in replacement if c.isalpha()]
        if rep_letters and not all(c.isupper() for c in rep_letters):
            return replacement.upper()
    return replacement


def apply_substring_replacement(
    p_el: Any,
    old_text: str,
    new_text: str,
    *,
    case_insensitive: bool = False,
    preserve_all_caps: bool = True,
) -> int:
    """Tìm và thay `old_text` -> `new_text` bên trong 1 `<w:p>` (kể cả khi bị tách qua nhiều run)."""
    needle = normalize_tcvn6909(old_text)
    if not needle:
        return 0
    rep_base = normalize_tcvn6909(new_text)
    t_elems = _direct_text_elements(p_el)
    if not t_elems:
        return 0

    # Chuẩn hóa NFC từng run trước khi tính offset để vị trí khớp tuyệt đối
    for t_el in t_elems:
        if t_el.text:
            norm = normalize_tcvn6909(t_el.text)
            if norm != t_el.text:
                _set_t_text(t_el, norm)

    full = "".join((t.text or "") for t in t_elems)
    if not full:
        return 0

    flags = re.IGNORECASE if case_insensitive else 0
    matches = list(re.finditer(re.escape(needle), full, flags=flags))
    if not matches:
        return 0

    # Thay từ cuối lên đầu để không lệch offset của các match phía trước
    for m in reversed(matches):
        rep = _match_case_style(m.group(0), rep_base) if preserve_all_caps else rep_base
        _replace_span_across_t_elements(t_elems, m.start(), m.end(), rep)
    return len(matches)


def rewrite_paragraph_preserving_style(p_el: Any, new_text: str) -> bool:
    """Ghi đè nội dung 1 đoạn `<w:p>` nhưng vẫn bảo toàn `w:rPr` (và giữ nguyên nhãn đậm trước dấu `:` nếu khớp)."""
    if _paragraph_has_field_code(p_el):
        return False
    t_elems = _direct_text_elements(p_el)
    if not t_elems:
        return False

    norm_new = normalize_tcvn6909(new_text)
    old_full = normalize_tcvn6909("".join((t.text or "") for t in t_elems))
    if old_full == norm_new:
        return False

    # Giữ nguyên style riêng của nhãn trước dấu ':' (VD: "**Địa chỉ:** cũ" -> "**Địa chỉ:** mới")
    if ":" in old_full and ":" in norm_new:
        old_prefix, _old_rest = old_full.split(":", 1)
        new_prefix, new_rest = norm_new.split(":", 1)
        if old_prefix.strip().lower() == new_prefix.strip().lower() and len(old_prefix) <= 60:
            # Chuẩn hóa NFC rồi chỉ thay phần sau dấu ':'
            for t_el in t_elems:
                if t_el.text:
                    _set_t_text(t_el, normalize_tcvn6909(t_el.text))
            colon_idx = old_full.index(":") + 1
            _replace_span_across_t_elements(t_elems, colon_idx, len(old_full), new_rest)
            return True

    # Chọn run có chữ đầu tiên làm run đích để giữ font/size/màu/bold
    anchor_idx = 0
    for idx, t_el in enumerate(t_elems):
        if (t_el.text or "").strip():
            anchor_idx = idx
            break
    for idx, t_el in enumerate(t_elems):
        if idx == anchor_idx:
            _set_t_text(t_el, norm_new)
        else:
            _set_t_text(t_el, "")
    return True


def normalize_all_runs_nfc(doc: Document) -> int:
    """Chuẩn hóa toàn bộ `<w:t>` trong body, bảng, header, footer & textbox sang TCVN 6909:2001 (NFC)."""
    changed = 0
    for slot in collect_document_slots(doc):
        for t_el in _direct_text_elements(slot.p_el):
            txt = t_el.text or ""
            if not txt:
                continue
            norm = normalize_tcvn6909(txt)
            if norm != txt:
                _set_t_text(t_el, norm)
                changed += 1
    return changed


# ==============================================================================
# 4. XÂY DỰNG KẾ HOẠCH SỬA TỰ ĐỘNG (LLM + LỚP AN TOÀN DETERMINISTIC)
# ==============================================================================


def detect_legacy_company_names(full_text: str, target_company_name: str = "") -> list[str]:
    """Tự phát hiện các cụm tên công ty mẫu cũ trong văn bản `.docx` (bỏ qua đúng tên công ty khách hàng mới)."""
    target_low = normalize_tcvn6909(target_company_name).strip().lower()
    patterns = [
        r"CÔNG\s+TY\s+(?:TNHH|CỔ\s+PHẦN|CP|MTV|TRÁCH\s+NHIỆM\s+HỮU\s+HẠN)[^\n,|.;:\[\]()]{2,70}",
        r"DOANH\s+NGHIỆP\s+TƯ\s+NHÂN[^\n,|.;:\[\]()]{2,60}",
    ]
    found: list[str] = []
    seen: set[str] = set()
    for pat in patterns:
        for m in re.findall(pat, full_text, flags=re.IGNORECASE):
            cand = re.sub(r"\s+", " ", m).strip(" .,:;-–—")
            if len(cand) < 10:
                continue
            # Bỏ qua placeholder trống như "CÔNG TY TNHH ...." hoặc "CÔNG TY TNHH [TÊN]"
            if re.search(r"\.{3,}|_{3,}|\[|\]|\{\{", cand):
                continue
            low = cand.lower()
            if target_low and (low == target_low or target_low in low or low in target_low):
                continue
            if low not in seen:
                seen.add(low)
                found.append(cand)
    # Ưu tiên cụm dài hơn trước để thay không bị cắt dở
    found.sort(key=len, reverse=True)
    return found[:10]


def _build_deterministic_replacements(
    profile: CompanyProfile,
    doc_item: DocumentPlanItem,
    full_text: str,
    extra_legacy_names: list[str] | None = None,
) -> tuple[list[TextReplacement], list[str]]:
    """Sinh danh sách thay thế an toàn (placeholder chuẩn + tên công ty cũ + nâng cấp năm tiêu chuẩn nếu chọn 2026)."""
    today_str = datetime.now().strftime("%d/%m/%Y")
    exec_addr = "; ".join(profile.execution_addresses) if profile.execution_addresses else profile.hq_address
    scope_txt = profile.scopes.application_scope or profile.scopes.assessment_scope

    reps: list[TextReplacement] = [
        # Placeholder chuẩn hay gặp trong template ISO
        TextReplacement(old_text="{{COMPANY_NAME}}", new_text=profile.company_full_name, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{COMPANY_SHORT_NAME}}", new_text=profile.company_short_name, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{TAX_CODE}}", new_text=profile.tax_code, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{HQ_ADDRESS}}", new_text=profile.hq_address, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{ADDRESS}}", new_text=exec_addr, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{SCOPE}}", new_text=scope_txt, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="{{EFFECTIVE_DATE}}", new_text=today_str, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[TÊN CÔNG TY]", new_text=profile.company_full_name, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[TÊN DOANH NGHIỆP]", new_text=profile.company_full_name, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[MÃ SỐ THUẾ]", new_text=profile.tax_code, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[ĐỊA CHỈ]", new_text=exec_addr, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[PHẠM VI ÁP DỤNG]", new_text=scope_txt, case_insensitive=True, reason="placeholder"),
        TextReplacement(old_text="[NGÀY BAN HÀNH]", new_text=today_str, case_insensitive=True, reason="placeholder"),
    ]

    detected_legacy = detect_legacy_company_names(full_text, target_company_name=profile.company_full_name)
    all_legacy: list[str] = []
    seen_leg: set[str] = set()
    target_low = profile.company_full_name.strip().lower()
    for name in list(extra_legacy_names or []) + detected_legacy:
        clean = re.sub(r"\s+", " ", str(name or "")).strip()
        if len(clean) < 8:
            continue
        low = clean.lower()
        if low == target_low or target_low in low:
            continue
        if low not in seen_leg:
            seen_leg.add(low)
            all_legacy.append(clean)
    all_legacy.sort(key=len, reverse=True)

    for leg in all_legacy:
        reps.append(
            TextReplacement(
                old_text=leg,
                new_text=profile.company_full_name,
                case_insensitive=True,
                reason="Tên công ty mẫu cũ phát hiện tự động",
            )
        )

    # Tự đồng bộ phiên bản tiêu chuẩn (VD: khách chọn ISO 9001:2026 nhưng mẫu còn ghi ISO 9001:2015)
    stds_all = list(doc_item.standards_covered or []) + list(profile.management_systems or [])
    for std in stds_all:
        m = re.search(r"\b(9001|14001)\s*:\s*(2026)\b", std)
        if m:
            code, yr = m.group(1), m.group(2)
            old_std = f"ISO {code}:2015"
            new_std = f"ISO {code}:{yr}"
            if old_std.lower() in full_text.lower():
                reps.append(
                    TextReplacement(
                        old_text=old_std,
                        new_text=new_std,
                        case_insensitive=True,
                        reason=f"Đồng bộ phiên bản {new_std}",
                    )
                )
            old_tcvn = f"TCVN ISO {code}:2015"
            if old_tcvn.lower() in full_text.lower():
                reps.append(
                    TextReplacement(
                        old_text=old_tcvn,
                        new_text=f"TCVN ISO {code}:{yr}",
                        case_insensitive=True,
                        reason=f"Đồng bộ phiên bản TCVN {new_std}",
                    )
                )

    return reps, all_legacy


def build_template_edit_plan(
    *,
    template_docx_path: str | Path,
    profile: CompanyProfile,
    doc_item: DocumentPlanItem,
    rag_hits: list[dict[str, Any]],
    router: Any,
    prior_qa: QAReport | None = None,
    research_brief_vi: str = "",
    system_instruction: str = "",
    tier: str = "flash",
    extra_legacy_names: list[str] | None = None,
) -> tuple[TemplateEditPlan, str, list[str]]:
    """Phân tích toàn bộ slot trong file `.docx` mẫu và sinh `TemplateEditPlan` (LLM + fallback deterministic).

    Returns:
        `(edit_plan, drafted_by, detected_legacy_names)`
    """
    doc = Document(str(template_docx_path))
    slots = collect_document_slots(doc)
    full_text = "\n".join(s.text for s in slots)
    det_reps, detected_legacy = _build_deterministic_replacements(
        profile, doc_item, full_text, extra_legacy_names=extra_legacy_names
    )

    # Tầng 2 Tự Học: nạp bản đồ slot đã học (`template_slot_maps`) theo SHA-256 của file mẫu gốc (0 token LLM!)
    cached_slot_updates: list[SlotUpdate] = []
    cached_tpl_sha = ""
    try:
        from src.formatting.docx_edit_delta import build_slot_updates_from_cached_map, compute_file_sha256
        from src.knowledge.learning_store import get_learning_store

        cached_tpl_sha = compute_file_sha256(template_docx_path)
        lstore = get_learning_store()
        rec = lstore.get_template_slot_map(cached_tpl_sha)
        if rec and rec.get("slot_map"):
            cached_slot_updates = build_slot_updates_from_cached_map(rec["slot_map"], profile)
            if cached_slot_updates:
                lstore.increment_template_map_hit(cached_tpl_sha)
    except Exception as exc:
        logger.debug("Bỏ qua đọc template_slot_maps cache: %s", exc)

    if router is None or getattr(router, "is_dry_run", True):
        plan = TemplateEditPlan(
            legacy_entities=detected_legacy,
            global_replacements=det_reps,
            slot_updates=cached_slot_updates,
            summary_vi=(
                f"Chế độ chuẩn hóa cục bộ (dry-run): {len(det_reps)} quy tắc thay thế"
                + (f" + {len(cached_slot_updates)} slot tái sử dụng từ template_slot_maps." if cached_slot_updates else ".")
            ),
        )
        return plan, "template_clone_deterministic", detected_legacy

    # Đóng gói các slot văn bản có gắn nhãn [S001] [VỊ_TRÍ] để LLM nhìn trọn tài liệu mẫu
    slot_lines: list[str] = []
    used_chars = 0
    for s in slots[:MAX_SLOTS_IN_PROMPT]:
        fld_tag = " [HAS_FIELD]" if s.has_field_code else ""
        line = f"[{s.slot_id}] ({s.location}{fld_tag}) {s.text}"
        if used_chars + len(line) + 1 > MAX_PROMPT_CHARS:
            slot_lines.append(f"... (còn {len(slots) - len(slot_lines)} slot tiếp theo, dùng global_replacements để bao phủ toàn file)")
            break
        slot_lines.append(line)
        used_chars += len(line) + 1
    slots_block = "\n".join(slot_lines)

    rag_block = "\n\n".join(
        f"- [{h.get('bucket', '')}] {h.get('source_file', '')}: {str(h.get('content', ''))[:450]}"
        for h in rag_hits[:4]
    )
    qa_feedback = ""
    if prior_qa and not prior_qa.passed:
        qa_lines = "\n".join(f"- [{i.layer}] {i.message} ({i.suggestion})" for i in prior_qa.issues if i.severity == "error")
        if qa_lines:
            qa_feedback = f"\n\n### LỖI QA VÒNG TRƯỚC BẮT BUỘC SỬA SẠCH:\n{qa_lines}"

    depts = profile.org_tree.department_names() if profile.org_tree else list(profile.departments_raw or [])
    brief_block = f"\n\n### Tóm tắt đối chiếu tiêu chuẩn từ Sub-Agents:\n{research_brief_vi[:1200]}" if research_brief_vi else ""
    today_str = datetime.now().strftime("%d/%m/%Y")

    prompt = (
        f"Bạn là chuyên gia tư vấn ISO đang CHỈNH SỬA TRỰC TIẾP (in-place) trên bản sao file Word mẫu gốc: "
        f"'{Path(template_docx_path).name}' (mã kế hoạch: {doc_item.doc_code}).\n"
        f"MỤC TIÊU: GIỮ NGUYÊN 100% bố cục, văn phong, cấu trúc mục lục và bảng biểu của file mẫu — "
        f"CHỈ thay thế thông tin doanh nghiệp cũ sang doanh nghiệp mới và căn chỉnh gọn các đoạn đặc thù ngành / "
        f"phiên bản tiêu chuẩn ({', '.join(doc_item.standards_covered or profile.management_systems)}).\n\n"
        f"### Thông tin doanh nghiệp MỚI (KHÁCH HÀNG):\n"
        f"- Tên đầy đủ: {profile.company_full_name}\n"
        f"- Tên viết tắt: {profile.company_short_name}\n"
        f"- Mã số thuế: {profile.tax_code}\n"
        f"- Địa chỉ trụ sở: {profile.hq_address}\n"
        f"- Địa chỉ nhà xưởng: {'; '.join(profile.factory_addresses) or '(Không khai báo)'}\n"
        f"- Địa chỉ thực hiện: {'; '.join(profile.execution_addresses)}\n"
        f"- Phạm vi đánh giá: {profile.scopes.assessment_scope}\n"
        f"- Phạm vi chứng nhận: {profile.scopes.certification_scope}\n"
        f"- Phạm vi áp dụng: {profile.scopes.application_scope}\n"
        f"- Tiêu chuẩn áp dụng: {', '.join(profile.management_systems)}\n"
        f"- Công cụ NSCL: {', '.join(profile.productivity_tools) or '(Không)'}\n"
        f"- Quy mô: {profile.employee_count or '(chưa rõ)'} nhân sự, {profile.department_count or len(depts) or '(chưa rõ)'} phòng ban\n"
        f"- Danh sách phòng ban: {', '.join(depts) or '(chưa rõ)'}\n"
        f"- Ngày ban hành gợi ý: {today_str}\n"
        f"- Tên công ty cũ hệ thống nghi ngờ sẵn: {detected_legacy}\n\n"
        f"### Trích dẫn tiêu chuẩn liên quan từ kho RAG:\n{rag_block or '(Không có)'}"
        f"{brief_block}"
        f"{qa_feedback}\n\n"
        f"### QUY TẮC BẮT BUỘC:\n"
        f"1. Liệt kê mọi tên công ty cũ / tên viết tắt cũ / MST cũ tìm thấy vào `legacy_entities`.\n"
        f"2. Dùng `global_replacements` cho tên công ty cũ (dạng đầy đủ, viết tắt), MST cũ, địa chỉ cũ, email/website/SĐT/fax cũ, "
        f"và năm phiên bản ISO cũ nếu khách chọn phiên bản mới hơn (VD: ISO 9001:2015 -> ISO 9001:2026).\n"
        f"3. TUYỆT ĐỐI KHÔNG bịa SĐT, email, website, số Quyết định, hay tên Giám đốc mới nếu không có ở trên — "
        f"nếu mẫu có dữ liệu riêng của công ty cũ, thay bằng '[Bổ sung ...]' hoặc '....'.\n"
        f"4. Chỉ đưa vào `slot_updates` những slot THẬT SỰ cần chỉnh sửa câu chữ (phạm vi, cơ cấu phòng ban, mô tả sản phẩm/quá trình, "
        f"căn cứ điều khoản mới). KHÔNG đưa các slot có gắn `[HAS_FIELD]` vào `slot_updates`.\n"
        f"5. Nếu 1 slot bắt đầu bằng nhãn có dấu ':' (VD: 'Địa chỉ: ...'), giữ nguyên nhãn đầu dòng.\n"
        f"6. Toàn bộ tiếng Việt phải dùng Unicode dựng sẵn TCVN 6909:2001 (NFC).\n\n"
        f"### Toàn bộ nội dung có chữ trong file mẫu ({len(slots)} slot):\n{slots_block}"
    )

    try:
        llm_plan = router.generate_structured(
            prompt,
            TemplateEditPlan,
            system_instruction=system_instruction,
            tier=tier,
        )
    except Exception as exc:
        logger.warning("LLM TemplateEditPlan lỗi cho '%s' (%s) -> fallback deterministic.", doc_item.doc_code, exc)
        llm_plan = None

    if llm_plan is None:
        plan = TemplateEditPlan(
            legacy_entities=detected_legacy,
            global_replacements=det_reps,
            slot_updates=cached_slot_updates,
            summary_vi=(
                f"Fallback thay thế tất định ({len(det_reps)} quy tắc"
                + (f" + {len(cached_slot_updates)} slot từ bộ nhớ mẫu đã học" if cached_slot_updates else "")
                + ") do LLM tạm gián đoạn."
            ),
        )
        return plan, "template_clone_deterministic", detected_legacy

    # Gộp thực thể cũ & bổ sung lớp an toàn deterministic + cached slot_map phía sau
    merged_legacy = list(dict.fromkeys([*llm_plan.legacy_entities, *detected_legacy]))
    seen_old = {r.old_text.strip().lower() for r in llm_plan.global_replacements if r.old_text.strip()}
    merged_reps = [r for r in llm_plan.global_replacements if len(r.old_text.strip()) >= 2]
    for dr in det_reps:
        key = dr.old_text.strip().lower()
        if key not in seen_old:
            seen_old.add(key)
            merged_reps.append(dr)

    llm_slot_updates = list(llm_plan.slot_updates or [])
    llm_slot_ids = {u.slot_id.strip() for u in llm_slot_updates}
    for cu in cached_slot_updates:
        if cu.slot_id not in llm_slot_ids:
            llm_slot_updates.append(cu)

    # Sắp xếp old_text dài trước để tránh thay chuỗi con làm hỏng chuỗi dài
    merged_reps.sort(key=lambda r: len(r.old_text), reverse=True)
    merged_plan = TemplateEditPlan(
        legacy_entities=merged_legacy,
        global_replacements=merged_reps,
        slot_updates=llm_slot_updates,
        summary_vi=llm_plan.summary_vi or f"Đã lập kế hoạch sửa {len(merged_reps)} chuỗi & {len(llm_slot_updates)} đoạn.",
    )
    return merged_plan, "template_clone_llm", merged_legacy


def clone_and_apply_template_edits(
    source_docx_path: str | Path,
    output_docx_path: str | Path,
    edit_plan: TemplateEditPlan,
    *,
    target_company_name: str = "",
) -> dict[str, Any]:
    """Sao chép nguyên file `.docx` gốc sang `output_docx_path` và áp dụng `TemplateEditPlan` giữ nguyên layout XML."""
    src = Path(source_docx_path)
    dst = Path(output_docx_path)
    if not src.is_file():
        raise FileNotFoundError(f"Không tìm thấy file mẫu .docx gốc: {src}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src), str(dst))

    doc = Document(str(dst))
    slots = collect_document_slots(doc)
    slot_map = {s.slot_id: s for s in slots}

    slot_edits_applied = 0
    # 1. Áp dụng slot_updates cụ thể trước (khi slot_id khớp nguyên bản lúc đọc)
    for upd in edit_plan.slot_updates:
        slot = slot_map.get(upd.slot_id.strip())
        if slot is None or slot.has_field_code:
            continue
        new_txt = normalize_tcvn6909(upd.new_text)
        if not new_txt.strip():
            continue
        if rewrite_paragraph_preserving_style(slot.p_el, new_txt):
            slot_edits_applied += 1

    # 2. Áp dụng global_replacements lên TẤT CẢ slot (body, bảng, header/footer, textbox, cả Choice & Fallback)
    target_low = normalize_tcvn6909(target_company_name).strip().lower()
    ordered_reps = sorted(
        [r for r in edit_plan.global_replacements if len(r.old_text.strip()) >= 3],
        key=lambda r: len(r.old_text),
        reverse=True,
    )
    global_hits = 0
    for rep in ordered_reps:
        old_clean = normalize_tcvn6909(rep.old_text)
        new_clean = normalize_tcvn6909(rep.new_text)
        if old_clean == new_clean:
            continue
        old_low = old_clean.strip().lower()
        # Chống tự thay đè / lặp chuỗi nếu old_text là 1 phần của chính tên công ty khách hàng mới (VD: "Công ty TNHH")
        if target_low and (old_low == target_low or (old_low in target_low and target_low in new_clean.lower())):
            continue
        for slot in slots:
            global_hits += apply_substring_replacement(
                slot.p_el,
                old_clean,
                new_clean,
                case_insensitive=rep.case_insensitive,
                preserve_all_caps=True,
            )

    # 3. Chuẩn hóa Unicode dựng sẵn TCVN 6909:2001 (NFC) toàn file
    nfc_runs = normalize_all_runs_nfc(doc)
    doc.save(str(dst))

    return {
        "output_path": str(dst),
        "total_slots": len(slots),
        "slot_edits_applied": slot_edits_applied,
        "global_replacements_applied": global_hits,
        "nfc_runs_normalized": nfc_runs,
    }
