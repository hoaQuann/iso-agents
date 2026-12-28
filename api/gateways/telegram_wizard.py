"""Telegram Guided Intake Wizard (HITL #1 → #2 → #3) cho ISO Agent Platform."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import tempfile
from typing import Any

from api.gateways.telegram_ui import (
    _short_company,
    _signed_btn,
    escape_tg_html,
    frame_box,
    set_selected_task,
)

try:
    from api.gateways.telegram_media import render_hitl2_kpi_card
except ImportError:  # pragma: no cover - isolated pre-merge fallback
    render_hitl2_kpi_card = None  # type: ignore[assignment]
from src.core.state import (
    CompanyProfile,
    ConformityStandardItem,
    ConformityType,
    DeliverableMode,
    IntegrationPreference,
    ScopeInfo,
    TemplateMode,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store

logger = logging.getLogger("iso_agent.telegram_wizard")

_KV_WIZARD_PREFIX = "tg_wizard:"
MGMT_SYSTEMS: tuple[str, ...] = (
    "ISO 9001:2015", "ISO 9001:2026", "ISO 14001:2015", "ISO 14001:2026",
    "ISO 45001:2018", "ISO 22000:2018", "HACCP (TCVN 5603:2023)", "ISO 13485:2017",
    "ISO/IEC 17025:2017", "ISO/IEC 27001:2022", "ISO 50001:2018", "SA 8000:2026",
)
NSCL_TOOLS: tuple[str, ...] = (
    "5S", "Kaizen", "Lean", "KPI", "MFCA", "TPM", "Six Sigma", "7 QC Tools",
)
_PREV_STEP: dict[str, str] = {
    "a_name": "mode", "a_tax": "a_name", "a_addr": "a_tax", "a_scope": "a_addr",
    "a_depts": "a_scope", "b_sys": "a_depts", "b_sys_custom": "b_sys", "b_nscl": "b_sys",
    "b_conf_yn": "b_nscl", "b_conf_type": "b_conf_yn", "b_conf_input": "b_conf_type",
    "b_intg": "b_conf_yn", "c_trn_yn": "b_intg", "c_trn_input": "c_trn_yn",
    "c_tpl": "c_trn_yn", "review": "c_tpl",
}
_EDIT_MAP: dict[str, str] = {
    "name": "a_name", "tax": "a_tax", "addr": "a_addr", "scop": "a_scope",
    "dept": "a_depts", "sys": "b_sys", "nscl": "b_nscl", "conf": "b_conf_yn",
    "intg": "b_intg", "trn": "c_trn_yn", "tpl": "c_tpl",
}
_SIMPLE_PROMPTS: dict[str, tuple[str, list[str], bool]] = {
    "a_name": (
        "BƯỚC 1/11 • TÊN CÔNG TY (KHỐI A)",
        [
            "Nhập <b>Tên đầy đủ công ty</b> (ví dụ: <code>Công ty TNHH Cơ khí Minh Phát</code>).",
            "",
            "💡 <i>Mẹo nhập nhanh:</i> Có thể dán nhiều dòng (<code>Tên: ...</code>, <code>MST: ...</code>, <code>Địa chỉ: ...</code>, <code>Phạm vi: ...</code>) — hệ thống tự điền toàn bộ Khối A!",
        ],
        False,
    ),
    "a_tax": ("BƯỚC 2/11 • MÃ SỐ THUẾ", ["Nhập <b>Mã số thuế</b> (tối thiểu 5 ký tự, VD: <code>0319876543</code>):"], False),
    "a_addr": ("BƯỚC 3/11 • ĐỊA CHỈ TRỤ SỞ / NHÀ XƯỞNG", ["Nhập <b>Địa chỉ trụ sở chính</b> (xuống dòng ghi thêm nhà xưởng nếu có):"], False),
    "a_scope": ("BƯỚC 4/11 • PHẠM VI ĐÁNH GIÁ / CHỨNG NHẬN", ["Nhập <b>Lĩnh vực / Phạm vi áp dụng</b> (VD: <code>Sản xuất bao bì thực phẩm</code>):"], False),
    "a_depts": ("BƯỚC 5/11 • PHÒNG BAN & NHÂN SỰ (TÙY CHỌN)", ["Gõ phòng ban ngăn cách dấu phẩy (VD: <code>Ban Giám đốc, QA/QC, Sản xuất, Kho</code>) hoặc bấm <b>Mặc định</b>:"], True),
    "b_sys_custom": ("THÊM CHUẨN TÙY CHỈNH", ["Nhập tên chuẩn muốn thêm (VD: <code>IATF 16949:2016, ESG GRI</code>):"], False),
    "c_trn_input": ("CHI TIẾT KHÓA ĐÀO TẠO (TÙY CHỌN)", ["Nhập chuyên đề / ngày đào tạo (VD: <code>Nhận thức ISO 9001 & ĐGNB 19011 | 20/12/2026</code>) hoặc bấm <b>Mặc định</b>:"], True),
}


def _default_wizard_state() -> dict[str, Any]:
    return {
        "active": True, "mode": "new", "source_task_id": "", "step": "mode",
        "company_full_name": "", "tax_code": "", "hq_address": "", "factory_addresses": [],
        "assessment_scope": "", "departments_raw": [], "employee_count": None,
        "management_systems": ["ISO 9001:2026"], "productivity_tools": [],
        "conformity_standards": [], "pending_conf_type": ConformityType.HOP_CHUAN.value,
        "integration_preference": IntegrationPreference.AUTO_INTEGRATE.value,
        "include_training": False, "training_contents": [], "training_dates": "",
        "template_mode": TemplateMode.DRIVE_TEMPLATE_CLONE.value,
    }


def get_wizard_state(user_id: str | int, store: PersistentWebMemoryStore | None = None) -> dict[str, Any] | None:
    st = store or get_web_memory_store()
    raw = str(st.get_kv(f"{_KV_WIZARD_PREFIX}{str(user_id).strip()}", "") or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) and data.get("active") else None
    except Exception as exc:
        logger.debug("Bỏ qua trạng thái wizard lỗi JSON: %s", exc)
        return None


def save_wizard_state(user_id: str | int, state: dict[str, Any], store: PersistentWebMemoryStore | None = None) -> None:
    st = store or get_web_memory_store()
    st.set_kv(f"{_KV_WIZARD_PREFIX}{str(user_id).strip()}", json.dumps({**_default_wizard_state(), **state, "active": True}, ensure_ascii=False))


def clear_wizard_state(user_id: str | int, store: PersistentWebMemoryStore | None = None) -> None:
    (store or get_web_memory_store()).set_kv(f"{_KV_WIZARD_PREFIX}{str(user_id).strip()}", "")


def has_active_wizard(user_id: str | int, store: PersistentWebMemoryStore | None = None) -> bool:
    return get_wizard_state(user_id, store) is not None


def _wizard_nav_row(secret: str, *, allow_skip: bool = False) -> list[dict[str, str]]:
    """Thanh điều hướng Wizard tối đa 2 nút/hàng (chuẩn thumb-friendly trên di động)."""
    if allow_skip:
        btns = [
            _signed_btn("⬅️ Quay lại", "w", "step", "back", secret=secret),
            _signed_btn("⏭️ Mặc định", "w", "step", "skip", secret=secret),
        ]
    else:
        btns = [
            _signed_btn("⬅️ Quay lại", "w", "step", "back", secret=secret),
            _signed_btn("❌ Hủy", "w", "cancel", "go", secret=secret),
        ]
    return [b for b in btns if isinstance(b, dict)]


def _wizard_nav_rows(secret: str, *, allow_skip: bool = False) -> list[list[dict[str, str]]]:
    """Trả về 1–2 hàng nút điều hướng Wizard, mỗi hàng tối đa 2 nút."""
    rows: list[list[dict[str, str]]] = [_wizard_nav_row(secret, allow_skip=allow_skip)]
    if allow_skip:
        cancel_btn = _signed_btn("❌ Hủy", "w", "cancel", "go", secret=secret)
        if isinstance(cancel_btn, dict):
            rows.append([cancel_btn])
    return [r for r in rows if r]


def _resp(msg: str, buttons: list[list[dict[str, str] | None]], *, edit_message: bool = False, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    clean_rows = [[b for b in r if isinstance(b, dict)] for r in buttons]
    out: dict[str, Any] = {
        "ok": True, "allowed": True, "reply": msg, "message": msg, "parse_mode": "HTML",
        "buttons": [r for r in clean_rows if r], "edit_message": edit_message,
    }
    if extra:
        out.update(extra)
    return out


def render_wizard_start(user_id: str | int, store: PersistentWebMemoryStore, secret: str, *, edit_message: bool = False) -> dict[str, Any]:
    save_wizard_state(user_id, {**_default_wizard_state(), "step": "mode"}, store)
    lines = [
        "Trợ lý sẽ dẫn dắt bạn nhập <b>Khối A → Khối B → Khối C</b> giống giao diện Web Tab 2, sau đó duyệt <b>HITL #1 → HITL #2 → HITL #3</b> ngay trên Telegram.",
        "",
        "• <b>Công ty mới:</b> Nhập tên công ty, MST, địa chỉ, phạm vi, chuẩn ISO, tích hợp IMS, đào tạo, TCCS/TCVN/QCVN.",
        "• <b>Xây thêm công ty cũ:</b> Tự nạp sẵn Khối A của doanh nghiệp bạn sở hữu để xây thêm hệ thống/tài liệu.",
    ]
    btns = [
        [_signed_btn("🏢 Công ty mới", "w", "new", "go", secret=secret), _signed_btn("🔄 Xây thêm công ty cũ", "w", "old", "p0", secret=secret)],
        [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
    ]
    return _resp(frame_box("TRỢ LÝ XÂY DỰNG HỒ SƠ & BIỂU MẪU (WIZARD)", lines, footer="Chọn hình thức bắt đầu"), btns, edit_message=edit_message)


def _render_existing_companies(store: PersistentWebMemoryStore, secret: str, *, page: int = 0, owner_ids: set[str] | None = None) -> dict[str, Any]:
    seen: dict[str, dict[str, Any]] = {}
    for b in store.list_document_bundles(limit=40, owner_ids=owner_ids):
        key = (str(b.get("company_name") or "").strip() or b["task_id"]).lower()
        seen.setdefault(key, b)
    companies = list(seen.values())
    if not companies:
        msg = frame_box("CHƯA CÓ DOANH NGHIỆP CŨ", ["Tài khoản của bạn chưa có hồ sơ trước đó.", "Hãy chọn <b>Công ty mới</b> để khởi tạo hồ sơ đầu tiên."])
        return _resp(msg, [[_signed_btn("🏢 Tạo cho Công ty mới", "w", "new", "go", secret=secret)], [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]], edit_message=True)

    total_pages = max(1, (len(companies) + 4) // 5)
    cur = max(0, min(page, total_pages - 1))
    lines = ["Chọn doanh nghiệp muốn <b>nạp sẵn Khối A</b> để xây thêm hệ thống/tài liệu:"]
    buttons: list[list[dict[str, str] | None]] = []
    for idx, b in enumerate(companies[cur * 5 : cur * 5 + 5], start=cur * 5 + 1):
        lines.append(f"{idx}. <b>{escape_tg_html(b.get('company_name') or b['task_id'])}</b> — <i>{escape_tg_html(', '.join(b.get('systems') or ['ISO']))}</i>")
        buttons.append([_signed_btn(f"{idx}. {_short_company(b.get('company_name') or b['task_id'], 26)}", "w", b["task_id"], "pick", secret=secret)])
    nav: list[dict[str, str] | None] = []
    if cur > 0:
        nav.append(_signed_btn("◀️ Trước", "w", "old", f"p{cur - 1}", secret=secret))
    if cur + 1 < total_pages:
        nav.append(_signed_btn("Sau ▶️", "w", "old", f"p{cur + 1}", secret=secret))
    if nav:
        buttons.append(nav)
    buttons.append([_signed_btn("🏢 Công ty mới", "w", "new", "go", secret=secret), _signed_btn("❌ Hủy", "w", "cancel", "go", secret=secret)])
    return _resp(frame_box(f"CHỌN CÔNG TY CŨ ({cur + 1}/{total_pages})", lines, footer="Chỉ hiển thị doanh nghiệp thuộc quyền của bạn"), buttons, edit_message=True)


def _render_toggle_grid(items: tuple[str, ...], chosen: list[str], prefix: str, secret: str) -> list[list[dict[str, str] | None]]:
    cset = set(chosen)
    rows: list[list[dict[str, str] | None]] = []
    cur: list[dict[str, str] | None] = []
    for idx, lbl in enumerate(items):
        cur.append(_signed_btn(f"{'✅ ' if lbl in cset else '⬜ '}{lbl}", "w", prefix, str(idx), secret=secret))
        if len(cur) == 2:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    return rows


def _render_sys_step(state: dict[str, Any], secret: str, *, edit_message: bool = True) -> dict[str, Any]:
    chosen = list(state.get("management_systems") or [])
    buttons = _render_toggle_grid(MGMT_SYSTEMS, chosen, "sys", secret)
    buttons.append([_signed_btn("✍️ Thêm chuẩn khác", "w", "sysc", "ask", secret=secret), _signed_btn(f"➡️ Tiếp tục ({len(chosen)} chuẩn)", "w", "sys", "ok", secret=secret)])
    buttons.extend(_wizard_nav_rows(secret))
    lines = [f"🏢 <b>Doanh nghiệp:</b> {escape_tg_html(state.get('company_full_name') or 'N/A')}", f"📌 <b>Đã chọn ({len(chosen)}):</b> {escape_tg_html(', '.join(chosen) or 'Chưa chọn')}", "", "Chạm vào từng nút để bật/tắt hệ thống quản lý:"]
    return _resp(frame_box("BƯỚC 6/11 • CHỌN HỆ THỐNG QUẢN LÝ (KHỐI B)", lines), buttons, edit_message=edit_message)


def _render_nscl_step(state: dict[str, Any], secret: str, *, edit_message: bool = True) -> dict[str, Any]:
    chosen = list(state.get("productivity_tools") or [])
    buttons = _render_toggle_grid(NSCL_TOOLS, chosen, "nscl", secret)
    next_lbl = f"➡️ Tiếp tục ({len(chosen)} công cụ)" if chosen else "⏭️ Không áp dụng / Tiếp tục"
    buttons.append([_signed_btn(next_lbl, "w", "nscl", "ok", secret=secret)])
    buttons.extend(_wizard_nav_rows(secret))
    lines = [f"🛠️ <b>Công cụ NSCL đã chọn:</b> {escape_tg_html(', '.join(chosen) or 'Không chọn')}", "Chạm để bật/tắt công cụ NSCL (5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC):"]
    return _resp(frame_box("BƯỚC 7/11 • CÔNG CỤ NĂNG SUẤT CHẤT LƯỢNG (NSCL)", lines), buttons, edit_message=edit_message)


def _render_conformity_step(state: dict[str, Any], secret: str, *, edit_message: bool = True) -> dict[str, Any]:
    step = state.get("step", "b_conf_yn")
    if step == "b_conf_yn":
        items = state.get("conformity_standards") or []
        lines = ["Doanh nghiệp có xây dựng thêm <b>Tiêu chuẩn cơ sở (TCCS) / Tiêu chuẩn sản phẩm (TCVN) / Quy chuẩn bắt buộc (QCVN)</b> không?"]
        if items:
            lines.append(f"• Hiện đã nhập: <b>{len(items)}</b> tiêu chuẩn/quy chuẩn.")
        return _resp(frame_box("BƯỚC 8/11 • TCCS / TIÊU CHUẨN SẢN PHẨM / QUY CHUẨN", lines), [[_signed_btn("✅ Có — Thêm TCCS / TCVN / QCVN", "w", "conf", "y", secret=secret), _signed_btn("❌ Không / Tiếp tục", "w", "conf", "n", secret=secret)], *_wizard_nav_rows(secret)], edit_message=edit_message)
    if step == "b_conf_type":
        return _resp(frame_box("CHỌN LOẠI HỢP CHUẨN / HỢP QUY", ["Chọn loại tiêu chuẩn / quy chuẩn muốn thêm:"]), [[_signed_btn("📘 Hợp chuẩn (TCVN / TCCS)", "w", "cft", "hc", secret=secret), _signed_btn("📕 Hợp quy bắt buộc (QCVN)", "w", "cft", "hq", secret=secret)], *_wizard_nav_rows(secret)], edit_message=edit_message)
    ctype = state.get("pending_conf_type") or ConformityType.HOP_CHUAN.value
    lines = [f"Loại: <b>{escape_tg_html(ctype)}</b>", "Gõ 1 dòng: <code>Mã chuẩn | Sản phẩm áp dụng | Phương thức</code>", "VD: <code>QCVN 12-1:2011/BYT | Bao bì nhựa thực phẩm | PT5</code>"]
    return _resp(frame_box("NHẬP CHI TIẾT TCCS / TCVN / QCVN", lines), _wizard_nav_rows(secret), edit_message=edit_message)


def _render_choice_steps(state: dict[str, Any], secret: str, *, edit_message: bool = True) -> dict[str, Any] | None:
    step = str(state.get("step") or "")
    cfg = {
        "b_intg": ("BƯỚC 9/11 • TÍCH HỢP HỆ THỐNG (IMS)?", ["Bạn có muốn <b>tích hợp IMS</b> (gộp quy trình dùng chung HLS, lược trùng lặp) không?"], ("🔗 Có — Tích hợp IMS", "intg", "y"), ("📂 Không — Tách riêng", "intg", "n")),
        "c_trn_yn": ("BƯỚC 10/11 • KÈM ĐÀO TẠO / ĐGNB ISO 19011?", ["Chọn <b>Có</b> nếu muốn lập thêm chương trình đào tạo nhận thức & ĐGNB ISO 19011:"], ("🎓 Có — Kèm Đào tạo/ĐGNB", "trn", "y"), ("📄 Không — Chỉ hồ sơ", "trn", "n")),
        "c_tpl": ("BƯỚC 11/11 • NGUỒN MẪU SOẠN THẢO", ["• <b>Clone mẫu Google Drive:</b> Giữ 100% bố cục Word gốc.\n• <b>Khung HLS 7 file:</b> Dựng mới chuẩn TCVN 6909."], ("🗂️ Clone mẫu Drive", "tpl", "cln"), ("📝 Khung HLS 7 file", "tpl", "hls")),
    }.get(step)
    if cfg is None:
        return None
    title, lines, (l1, e1, a1), (l2, e2, a2) = cfg
    return _resp(frame_box(title, lines), [[_signed_btn(l1, "w", e1, a1, secret=secret), _signed_btn(l2, "w", e2, a2, secret=secret)], *_wizard_nav_rows(secret)], edit_message=edit_message)


def _render_review_card(state: dict[str, Any], secret: str, *, edit_message: bool = True) -> dict[str, Any]:
    confs = state.get("conformity_standards") or []
    conf_txt = "; ".join(f"{c.get('standard_code')} ({c.get('product_scope')})" for c in confs) or "Không"
    intg_txt = "Tích hợp IMS (gộp quy trình chung)" if state.get("integration_preference") == IntegrationPreference.AUTO_INTEGRATE.value else "Tách riêng từng hệ thống"
    trn_txt = "Có (Tư vấn + Đào tạo/ĐGNB ISO 19011)" if state.get("include_training") else "Không (Chỉ bộ tài liệu tư vấn)"
    tpl_txt = "Clone file .docx mẫu Google Drive" if state.get("template_mode") == TemplateMode.DRIVE_TEMPLATE_CLONE.value else "Soạn mới khung HLS 7 tài liệu"
    lines = [
        f"🏢 <b>Công ty:</b> {escape_tg_html(state.get('company_full_name'))}",
        f"🆔 <b>MST:</b> <code>{escape_tg_html(state.get('tax_code'))}</code>  •  📍 {escape_tg_html(state.get('hq_address'))}",
        f"🎯 <b>Phạm vi:</b> {escape_tg_html(state.get('assessment_scope'))}",
        f"🏛️ <b>Phòng ban:</b> {escape_tg_html(', '.join(state.get('departments_raw') or []) or 'Mặc định theo chuẩn')}",
        f"🏷️ <b>Hệ thống ISO:</b> {escape_tg_html(', '.join(state.get('management_systems') or []))}",
        f"🛠️ <b>NSCL:</b> {escape_tg_html(', '.join(state.get('productivity_tools') or []) or 'Không')}",
        f"📘 <b>TCCS / TCVN / QCVN:</b> {escape_tg_html(conf_txt)}",
        f"🔗 <b>IMS:</b> {intg_txt}  •  🎓 <b>Đào tạo:</b> {trn_txt}",
        f"🗂️ <b>Mẫu:</b> {tpl_txt}",
    ]
    btns = [
        [_signed_btn("🚀 Lập kế hoạch HITL #1", "w", "plan", "go", secret=secret)],
        [_signed_btn("✏️ Sửa Tên/MST/ĐC", "w", "edit", "name", secret=secret), _signed_btn("✏️ Sửa Hệ thống ISO", "w", "edit", "sys", secret=secret)],
        [_signed_btn("✏️ Sửa TCCS/QCVN", "w", "edit", "conf", secret=secret), _signed_btn("✏️ Sửa IMS / Đào tạo", "w", "edit", "intg", secret=secret)],
        [_signed_btn("❌ Hủy bỏ", "w", "cancel", "go", secret=secret)],
    ]
    return _resp(frame_box("XÁC NHẬN HỒ SƠ 3 KHỐI TRƯỚC KHI LẬP HITL #1", lines, footer="Kiểm tra rồi bấm Lập kế hoạch"), btns, edit_message=edit_message)


def render_wizard_step(state: dict[str, Any], store: PersistentWebMemoryStore, secret: str, *, user_id: str | int = "", edit_message: bool = False) -> dict[str, Any]:
    step = str(state.get("step") or "mode")
    if step == "mode":
        return render_wizard_start(user_id, store, secret, edit_message=edit_message)
    if step in _SIMPLE_PROMPTS:
        title, lines, allow_skip = _SIMPLE_PROMPTS[step]
        return _resp(frame_box(title, lines), _wizard_nav_rows(secret, allow_skip=allow_skip), edit_message=edit_message)
    if step == "b_sys":
        return _render_sys_step(state, secret, edit_message=edit_message)
    if step == "b_nscl":
        return _render_nscl_step(state, secret, edit_message=edit_message)
    if step in ("b_conf_yn", "b_conf_type", "b_conf_input"):
        return _render_conformity_step(state, secret, edit_message=edit_message)
    choice = _render_choice_steps(state, secret, edit_message=edit_message)
    return choice if choice is not None else _render_review_card(state, secret, edit_message=edit_message)


def _prefill_from_existing_task(task_id: str, store: PersistentWebMemoryStore, *, owner_ids: set[str] | None) -> dict[str, Any] | None:
    if not store.can_access_task(task_id, owner_ids):
        return None
    state = {**_default_wizard_state(), "mode": "existing", "source_task_id": task_id, "step": "b_sys"}
    loaded = store.load_workflow_state_by_task(task_id)
    prof = (loaded[1] or {}).get("company_profile") if loaded else None
    if isinstance(prof, CompanyProfile):
        state.update({
            "company_full_name": prof.company_full_name, "tax_code": prof.tax_code,
            "hq_address": prof.hq_address, "factory_addresses": list(prof.factory_addresses or []),
            "assessment_scope": prof.scopes.assessment_scope, "departments_raw": list(prof.departments_raw or []),
            "employee_count": prof.employee_count, "management_systems": list(prof.management_systems or ["ISO 9001:2026"]),
        })
        return state
    bundle = next((b for b in store.list_document_bundles(limit=50, owner_ids=owner_ids) if b["task_id"] == task_id), None)
    if bundle is None:
        return None
    cname = str(bundle.get("company_name") or "Doanh nghiệp")
    state.update({
        "company_full_name": cname, "tax_code": "0000000000", "hq_address": "Việt Nam",
        "assessment_scope": f"Áp dụng hệ thống quản lý tại {cname}",
        "management_systems": list(bundle.get("systems") or ["ISO 9001:2026"]),
    })
    return state


def _to_conf_item(raw: dict[str, Any], fallback_scope: str) -> ConformityStandardItem:
    ct_val = str(raw.get("conformity_type") or ConformityType.HOP_CHUAN.value)
    ct = ConformityType.HOP_QUY if ("Quy" in ct_val or "QCVN" in ct_val) else ConformityType.HOP_CHUAN
    return ConformityStandardItem(
        conformity_type=ct,
        standard_code=str(raw["standard_code"]),
        product_scope=str(raw.get("product_scope") or fallback_scope or "Sản phẩm áp dụng"),
        assessment_method=str(raw.get("assessment_method") or "Phương thức 5 (PT5)"),
    )


def _build_profile_from_wizard(state: dict[str, Any]) -> CompanyProfile:
    modes = [DeliverableMode.CONSULTING_DOCS, DeliverableMode.TRAINING_AUDIT] if state.get("include_training") else [DeliverableMode.CONSULTING_DOCS]
    scope = normalize_tcvn6909(str(state.get("assessment_scope") or "Hệ thống quản lý ISO").strip())
    confs = [_to_conf_item(r, scope) for r in (state.get("conformity_standards") or []) if isinstance(r, dict) and r.get("standard_code")]
    facs = [str(x).strip() for x in (state.get("factory_addresses") or []) if str(x).strip()]
    return CompanyProfile(
        company_full_name=normalize_tcvn6909(str(state.get("company_full_name") or "").strip()),
        tax_code=re.sub(r"\s+", "", str(state.get("tax_code") or "0000000000").strip()),
        hq_address=normalize_tcvn6909(str(state.get("hq_address") or "Việt Nam").strip()),
        factory_addresses=facs, use_hq_as_execution=True, use_factory_as_execution=bool(facs),
        scopes=ScopeInfo(assessment_scope=scope),
        management_systems=list(state.get("management_systems") or ["ISO 9001:2026"]),
        productivity_tools=list(state.get("productivity_tools") or []),
        conformity_standards=confs,
        integration_preference=IntegrationPreference.AUTO_INTEGRATE if state.get("integration_preference") == IntegrationPreference.AUTO_INTEGRATE.value else IntegrationPreference.SEPARATE,
        template_mode=TemplateMode.DRIVE_TEMPLATE_CLONE if state.get("template_mode") == TemplateMode.DRIVE_TEMPLATE_CLONE.value else TemplateMode.HLS_SCRATCH,
        deliverable_modes=modes, departments_raw=list(state.get("departments_raw") or []),
        employee_count=state.get("employee_count"), training_contents=list(state.get("training_contents") or []),
        training_dates=str(state.get("training_dates") or "").strip() or None,
    )


def _render_hitl1_card(result: dict[str, Any], secret: str) -> dict[str, Any]:
    tid = str(result.get("task_id") or "")
    plan = result.get("master_plan")
    docs = getattr(plan, "documents", None) or []
    summary_vi = getattr(plan, "summary_vi", "") or f"Đã lập kế hoạch gồm {len(docs)} tài liệu."
    lines = [f"📌 <b>Mã kế hoạch:</b> <code>{escape_tg_html(tid)}</code>", f"📝 {escape_tg_html(summary_vi)}", ""]
    lines.extend(f"  {i}. <code>{escape_tg_html(d.doc_code)}</code> — {escape_tg_html(d.doc_title)}" for i, d in enumerate(docs[:10], 1))
    if len(docs) > 10:
        lines.append(f"  <i>... và {len(docs) - 10} tài liệu nữa</i>")
    btns = [
        [_signed_btn("✅ Duyệt HITL #1 & Xuất hồ sơ", "h", tid, "ok", secret=secret), _signed_btn("❌ Hủy kế hoạch", "h", tid, "no", secret=secret)],
        [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
    ]
    return _resp(
        frame_box(f"KẾ HOẠCH HỒ SƠ HITL #1 • {tid}", lines, footer=f"Tổng {len(docs)} tài liệu • Chờ bấm Duyệt để chạy HITL #2"),
        btns,
        extra={"hitl_1_proposal": {"task_id": tid, "doc_count": len(docs), "summary": summary_vi}},
    )


def _extract_hitl2_profile_meta(res: dict[str, Any]) -> tuple[str, list[str] | None]:
    prof = res.get("company_profile")
    if isinstance(prof, CompanyProfile):
        return prof.company_full_name, list(prof.management_systems or [])
    if isinstance(prof, dict):
        return str(prof.get("company_full_name") or "Doanh nghiệp"), list(prof.get("management_systems") or [])
    return "Doanh nghiệp", None


def _build_hitl2_visual_card(
    task_id: str,
    res: dict[str, Any],
    *,
    store: PersistentWebMemoryStore | None = None,
) -> Any | None:
    if render_hitl2_kpi_card is None:
        return None
    try:
        rendered = res.get("rendered_files") or {}
        qa_reports = res.get("qa_reports") or {}
        docs_total = len(rendered) or len(qa_reports)
        if qa_reports:
            passed_flags = [r.passed if hasattr(r, "passed") else bool((r or {}).get("passed")) for r in qa_reports.values()]
            docs_passed = sum(1 for ok in passed_flags if ok)
        else:
            docs_passed = docs_total if res.get("qa_passed_all") else 0
        cname, systems = _extract_hitl2_profile_meta(res)
        st = store or get_web_memory_store()
        forms_count = len(st.list_operational_forms(task_id))
        qa_pct = (docs_passed / docs_total * 100.0) if docs_total > 0 else (100.0 if res.get("qa_passed_all") else None)
        return render_hitl2_kpi_card(
            task_id,
            cname,
            docs_passed=docs_passed,
            docs_total=docs_total,
            forms_count=forms_count,
            qa_score_pct=qa_pct,
            systems=systems,
        )
    except Exception as exc:
        logger.debug("Bỏ qua tạo HITL #2 Visual Card cho %s: %s", task_id, exc)
        return None


def render_hitl2_result_card(
    task_id: str,
    res: dict[str, Any],
    secret: str,
    *,
    store: PersistentWebMemoryStore | None = None,
) -> dict[str, Any]:
    """Thẻ kết quả sau khi chạy HITL #2, đính kèm Visual KPI Card và mở nút tải .zip/.docx/HITL #3."""
    rendered = res.get("rendered_files") or {}
    qa_flag = "ĐẠT 100%" if res.get("qa_passed_all") else "Có cảnh báo QA (kiểm tra trước khi ban hành)"
    lines = [
        f"📌 <b>Mã đợt hồ sơ:</b> <code>{escape_tg_html(task_id)}</code>",
        f"📄 <b>Số tài liệu Word đã xuất:</b> <b>{len(rendered)}</b> file chuẩn TCVN 6909:2001",
        f"🛡️ <b>Kết quả QA 3 tầng:</b> {escape_tg_html(qa_flag)}",
        "",
        "Chọn bước tiếp theo: tải trọn bộ <b>.zip</b>, xem từng file <b>.docx</b>, hoặc sang <b>HITL #3</b> để AI trích xuất biểu mẫu vận hành.",
    ]
    btns = [
        [_signed_btn("📦 Tải trọn bộ .zip (HITL #2)", "p", task_id, "zip", secret=secret), _signed_btn("📄 Xem từng file .docx", "p", task_id, "d0", secret=secret)],
        [_signed_btn("✨ Sang HITL #3 — Đề xuất Biểu mẫu", "p", task_id, "fgen", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
    ]
    card = _build_hitl2_visual_card(task_id, res, store=store)
    extra = {"photos_to_send": [card]} if card is not None else None
    return _resp(frame_box(f"HOÀN TẤT HITL #2 • {task_id}", lines, footer="Sẵn sàng tải hồ sơ hoặc tạo biểu mẫu HITL #3"), btns, extra=extra)


def _execute_wizard_plan(gateway: Any, user_id: str | int, state: dict[str, Any], store: PersistentWebMemoryStore, secret: str, *, owner_id: str) -> dict[str, Any]:
    try:
        profile = _build_profile_from_wizard(state)
    except Exception as exc:
        return {"ok": False, "error": f"Thông tin Khối A/B/C chưa hợp lệ: {exc}"}
    result = gateway._get_orchestrator().create_plan_hitl1(profile, owner_id=owner_id or f"tg:{str(user_id).strip()}")
    tid = str(result.get("task_id") or "")
    if tid:
        set_selected_task(user_id, tid, store)
    clear_wizard_state(user_id, store)
    return _render_hitl1_card(result, secret)


def _text_a_name(clean: str, state: dict[str, Any], secret: str) -> str | None:
    patterns = {
        "company_full_name": r"(?:tên\s*(?:công\s*ty|doanh\s*nghiệp)|company)\s*[:\-]\s*(.+)",
        "tax_code": r"(?:mã\s*số\s*thuế|mst|tax)\s*[:\-]\s*([0-9A-Za-z\-]{5,24})",
        "hq_address": r"(?:địa\s*chỉ|trụ\s*sở|address)\s*[:\-]\s*(.+)",
        "assessment_scope": r"(?:phạm\s*vi|lĩnh\s*vực|ngành|scope)\s*[:\-]\s*(.+)",
    }
    if "\n" in clean and any(re.search(p, clean, flags=re.IGNORECASE | re.MULTILINE) for p in patterns.values()):
        for key, pat in patterns.items():
            m = re.search(pat, clean, flags=re.IGNORECASE | re.MULTILINE)
            if m and m.group(1).strip():
                state[key] = normalize_tcvn6909(m.group(1).strip())
        for nxt_key, nxt_step in (("company_full_name", "a_name"), ("tax_code", "a_tax"), ("hq_address", "a_addr"), ("assessment_scope", "a_scope")):
            if not str(state.get(nxt_key) or "").strip():
                state["step"] = nxt_step
                return None
        state["step"] = "a_depts"
        return None
    if len(clean) < 2:
        return "⚠️ Tên công ty cần tối thiểu 2 ký tự. Vui lòng nhập lại:"
    state["company_full_name"] = clean
    state["step"] = "a_tax"
    return None


def _text_block_a_rest(step: str, clean: str, state: dict[str, Any]) -> str | None:
    if step == "a_tax":
        mst = re.sub(r"\s+", "", clean)
        if len(mst) < 5:
            return "⚠️ Mã số thuế cần tối thiểu 5 ký tự (VD: <code>0319876543</code>). Nhập lại:"
        state["tax_code"] = mst
        state["step"] = "a_addr"
    elif step == "a_addr":
        if len(clean) < 3:
            return "⚠️ Địa chỉ cần tối thiểu 3 ký tự. Vui lòng nhập lại:"
        lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
        state["hq_address"] = lines[0]
        state["factory_addresses"] = lines[1:]
        state["step"] = "a_scope"
    elif step == "a_scope":
        if len(clean) < 2:
            return "⚠️ Phạm vi áp dụng cần tối thiểu 2 ký tự. Nhập lại:"
        state["assessment_scope"] = clean
        state["step"] = "a_depts"
    else:
        state["departments_raw"] = [p.strip() for p in re.split(r"[,;\n]+", clean) if p.strip()]
        state["step"] = "b_sys"
    return None


def _text_conformity_item(clean: str, state: dict[str, Any], secret: str) -> dict[str, Any]:
    parts = [p.strip() for p in clean.split("|")]
    code = parts[0] if parts else clean
    prod = parts[1] if len(parts) > 1 and parts[1] else (state.get("assessment_scope") or "Sản phẩm áp dụng")
    method = parts[2] if len(parts) > 2 and parts[2] else "Phương thức 5 (PT5)"
    confs = list(state.get("conformity_standards") or [])
    confs.append({
        "conformity_type": state.get("pending_conf_type") or ConformityType.HOP_CHUAN.value,
        "standard_code": code,
        "product_scope": prod,
        "assessment_method": method,
    })
    state["conformity_standards"] = confs
    msg = frame_box(
        f"ĐÃ THÊM: {code}",
        [f"• Loại: {escape_tg_html(state.get('pending_conf_type') or '')}", f"• Sản phẩm: {escape_tg_html(prod)}", f"• Tổng đã thêm: <b>{len(confs)}</b>."],
    )
    return _resp(
        msg,
        [[_signed_btn("➕ Thêm chuẩn/quy chuẩn nữa", "w", "conf", "add", secret=secret), _signed_btn("➡️ Tiếp tục sang IMS", "w", "conf", "ok", secret=secret)], *_wizard_nav_rows(secret)],
    )


def _text_block_bc(step: str, clean: str, state: dict[str, Any], secret: str) -> dict[str, Any] | None:
    low = clean.lower()
    is_yes = low in ("có", "co", "yes", "y", "1")
    is_no = low in ("không", "khong", "no", "n", "tách", "tach")
    if step == "b_sys_custom":
        cur = list(state.get("management_systems") or [])
        extra = [p.strip() for p in re.split(r"[,;\n]+", clean) if p.strip()]
        state["management_systems"] = cur + [it for it in extra if it not in cur]
        state["step"] = "b_sys"
    elif step == "b_conf_input":
        return _text_conformity_item(clean, state, secret)
    elif step == "b_conf_yn":
        state["step"] = "b_conf_type" if is_yes else "b_intg"
    elif step == "b_intg":
        state["integration_preference"] = IntegrationPreference.SEPARATE.value if is_no else IntegrationPreference.AUTO_INTEGRATE.value
        state["step"] = "c_trn_yn"
    elif step == "c_trn_yn":
        state["include_training"] = is_yes
        state["step"] = "c_trn_input" if is_yes else "c_tpl"
    elif step == "c_trn_input":
        parts = [p.strip() for p in clean.split("|")]
        state["training_contents"] = [parts[0]] if parts and parts[0] else []
        state["training_dates"] = parts[1] if len(parts) > 1 else ""
        state["step"] = "c_tpl"
    return None


def handle_wizard_text(user_id: str | int, text: str, store: PersistentWebMemoryStore, secret: str, *, owner_ids: set[str] | None = None) -> dict[str, Any]:
    """Xử lý tin nhắn văn bản trong khi Wizard Khối A/B/C đang mở."""
    state = get_wizard_state(user_id, store)
    if state is None:
        return render_wizard_start(user_id, store, secret)
    clean = normalize_tcvn6909((text or "").strip())
    step = str(state.get("step") or "a_name")

    if step == "a_name":
        err = _text_a_name(clean, state, secret)
        if err:
            return _resp(err, _wizard_nav_rows(secret))
    elif step in ("a_tax", "a_addr", "a_scope", "a_depts"):
        err = _text_block_a_rest(step, clean, state)
        if err:
            return _resp(err, _wizard_nav_rows(secret))
    else:
        custom_resp = _text_block_bc(step, clean, state, secret)
        if custom_resp is not None:
            save_wizard_state(user_id, state, store)
            return custom_resp

    save_wizard_state(user_id, state, store)
    return render_wizard_step(state, store, secret, user_id=user_id)


_VOICE_WIZARD_CANCEL_PHRASES = frozenset(
    {
        "hủy",
        "huỷ",
        "hủy bỏ",
        "huỷ bỏ",
        "hủy wizard",
        "huỷ wizard",
        "hủy quy trình",
        "huỷ quy trình",
        "thoát",
        "thoát wizard",
        "/cancel",
        "/huy",
    }
)
_VOICE_WIZARD_BACK_PHRASES = frozenset(
    {
        "quay lại",
        "quay lai",
        "bước trước",
        "buoc truoc",
        "lùi lại",
        "lui lai",
        "trở lại",
        "tro lai",
        "/back",
    }
)
_VOICE_WIZARD_SKIP_PHRASES = frozenset(
    {
        "bỏ qua",
        "bo qua",
        "mặc định",
        "mac dinh",
        "/skip",
    }
)
_VOICE_WIZARD_PLAN_PHRASES = frozenset(
    {
        "lập kế hoạch",
        "lap ke hoach",
        "tạo kế hoạch",
        "tao ke hoach",
        "xác nhận",
        "xac nhan",
        "đồng ý",
        "dong y",
    }
)


def handle_wizard_voice_command(
    gateway: Any,
    user_id: str | int,
    transcript: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
) -> dict[str, Any] | None:
    """Ánh xạ khẩu lệnh tiếng Việt khi Delivery Wizard đang mở (`hủy`, `quay lại`, `bỏ qua`/`mặc định`)."""
    state = get_wizard_state(user_id, store)
    if state is None:
        return None
    low = normalize_tcvn6909((transcript or "").strip()).strip(" .,!?;:\"'").lower()
    if not low:
        return None

    if low in _VOICE_WIZARD_CANCEL_PHRASES:
        res = handle_wizard_callback(
            gateway,
            user_id,
            "cancel",
            "go",
            store,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
        )
        res["edit_message"] = False
        return res

    if low in _VOICE_WIZARD_BACK_PHRASES:
        res = handle_wizard_callback(
            gateway,
            user_id,
            "step",
            "back",
            store,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
        )
        res["edit_message"] = False
        return res

    cur_step = str(state.get("step") or "mode")
    if low in _VOICE_WIZARD_SKIP_PHRASES:
        skip_map: dict[str, tuple[str, str]] = {
            "a_depts": ("step", "skip"),
            "c_trn_input": ("step", "skip"),
            "b_nscl": ("nscl", "ok"),
            "b_conf_yn": ("conf", "n"),
            "b_intg": ("intg", "y"),
            "c_trn_yn": ("trn", "n"),
            "c_tpl": ("tpl", "cln"),
        }
        target = skip_map.get(cur_step)
        if target is None:
            return _resp(
                "⚠️ Bước hiện tại là thông tin bắt buộc, chưa thể bỏ qua. Anh/chị vui lòng đọc hoặc nhập giá trị hợp lệ (hoặc nói <b>Hủy</b> để thoát).",
                _wizard_nav_rows(secret),
                edit_message=False,
            )
        res = handle_wizard_callback(
            gateway,
            user_id,
            target[0],
            target[1],
            store,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
        )
        res["edit_message"] = False
        return res

    if cur_step == "review" and low in _VOICE_WIZARD_PLAN_PHRASES:
        res = handle_wizard_callback(
            gateway,
            user_id,
            "plan",
            "go",
            store,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
        )
        res["edit_message"] = False
        return res

    return None


def _toggle_list_item(state: dict[str, Any], field: str, options: tuple[str, ...], action: str, cur_step: str, next_step: str) -> None:
    if action == "ok":
        if field == "management_systems" and not (state.get(field) or []):
            state[field] = ["ISO 9001:2026"]
        state["step"] = next_step
    elif action.isdigit() and 0 <= int(action) < len(options):
        lbl = options[int(action)]
        cur = list(state.get(field) or [])
        cur.remove(lbl) if lbl in cur else cur.append(lbl)
        state[field] = cur
        state["step"] = cur_step


def _apply_option_cb(entity_id: str, action: str, state: dict[str, Any]) -> None:
    if entity_id == "conf":
        state["step"] = "b_conf_type" if action in ("y", "add") else "b_intg"
    elif entity_id == "cft":
        state["pending_conf_type"] = ConformityType.HOP_QUY.value if action == "hq" else ConformityType.HOP_CHUAN.value
        state["step"] = "b_conf_input"
    elif entity_id == "intg":
        state["integration_preference"] = IntegrationPreference.AUTO_INTEGRATE.value if action == "y" else IntegrationPreference.SEPARATE.value
        state["step"] = "c_trn_yn"
    elif entity_id == "trn":
        state["include_training"] = action in ("y", "ok")
        state["step"] = "c_trn_input" if action == "y" else "c_tpl"
    elif entity_id == "tpl":
        state["template_mode"] = TemplateMode.DRIVE_TEMPLATE_CLONE.value if action == "cln" else TemplateMode.HLS_SCRATCH.value
        state["step"] = "review"


def _apply_step_cb(entity_id: str, action: str, state: dict[str, Any]) -> None:
    if entity_id == "step":
        cur = str(state.get("step") or "mode")
        if action == "back":
            state["step"] = _PREV_STEP.get(cur, "mode")
        else:
            state["step"] = "b_sys" if cur == "a_depts" else ("c_tpl" if cur == "c_trn_input" else "review")
    elif entity_id == "edit":
        state["step"] = _EDIT_MAP.get(action, "a_name")
    elif entity_id == "sys":
        _toggle_list_item(state, "management_systems", MGMT_SYSTEMS, action, "b_sys", "b_nscl")
    elif entity_id == "sysc":
        state["step"] = "b_sys_custom"
    elif entity_id == "nscl":
        _toggle_list_item(state, "productivity_tools", NSCL_TOOLS, action, "b_nscl", "b_conf_yn")
    else:
        _apply_option_cb(entity_id, action, state)


def handle_wizard_callback(
    gateway: Any,
    user_id: str | int,
    entity_id: str,
    action: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
) -> dict[str, Any]:
    """Xử lý mọi nút bấm Wizard Khối A/B/C (`kind='w'`, HMAC-signed `<= 64 bytes`)."""
    if entity_id == "cancel":
        clear_wizard_state(user_id, store)
        msg = frame_box("ĐÃ HỦY QUY TRÌNH NHẬP HỒ SƠ", ["Đã xóa bản nháp. Bạn có thể tiếp tục chat hoặc mở lại Wizard bất cứ lúc nào."])
        return _resp(msg, [[_signed_btn("📝 Bắt đầu lại", "w", "start", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]], edit_message=True)
    if entity_id == "start":
        return render_wizard_start(user_id, store, secret, edit_message=True)
    if entity_id == "new":
        state = {**_default_wizard_state(), "step": "a_name"}
        save_wizard_state(user_id, state, store)
        return render_wizard_step(state, store, secret, user_id=user_id, edit_message=True)
    if entity_id == "old":
        page = int(action[1:]) if action.startswith("p") and action[1:].isdigit() else 0
        return _render_existing_companies(store, secret, page=page, owner_ids=owner_ids)
    if action == "pick":
        prefilled = _prefill_from_existing_task(entity_id, store, owner_ids=owner_ids)
        if prefilled is None:
            return {"ok": False, "error": "⛔ Bạn không có quyền truy cập doanh nghiệp này hoặc hồ sơ không tồn tại."}
        save_wizard_state(user_id, prefilled, store)
        return render_wizard_step(prefilled, store, secret, user_id=user_id, edit_message=True)

    state = get_wizard_state(user_id, store) or _default_wizard_state()
    if entity_id == "plan":
        return _execute_wizard_plan(gateway, user_id, state, store, secret, owner_id=owner_id)
    _apply_step_cb(entity_id, action, state)
    save_wizard_state(user_id, state, store)
    return render_wizard_step(state, store, secret, user_id=user_id, edit_message=True)


def _normalize_delivery_media_name(filename: str, mime_type: str) -> tuple[str, str]:
    safe_leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(filename or "attachment").name).strip(". ") or "attachment"
    suffix = Path(safe_leaf).suffix.lower()
    mlow = (mime_type or "").lower()
    if not suffix and "pdf" in mlow:
        return f"{safe_leaf}.pdf", ".pdf"
    if not suffix and mlow.startswith("image/"):
        return f"{safe_leaf}.jpg", ".jpg"
    return safe_leaf, suffix


def _handle_delivery_pdf_org_chart(
    tmp_path: Path,
    safe_leaf: str,
    user_id: str | int,
    state: dict[str, Any],
    st: PersistentWebMemoryStore,
    secret: str,
    router: Any,
) -> dict[str, Any]:
    from api.gateways.telegram_media import check_telegram_prompt_injection
    from src.tools.multimodal_parsers import parse_org_chart_pdf

    org_tree = parse_org_chart_pdf(tmp_path, router=router)
    parsed = [str(n.name).strip() for n in (org_tree.nodes or []) if int(getattr(n, "level", 1)) >= 1 and str(n.name).strip()]
    if parsed:
        safe_ok, _, block_err = check_telegram_prompt_injection("\n".join(parsed), for_rag_import=False)
        if not safe_ok:
            return {"ok": False, "allowed": True, "error": block_err, "message": frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(block_err)]), "reply": block_err, "parse_mode": "HTML"}
    existing = [str(d).strip() for d in (state.get("departments_raw") or []) if str(d).strip()]
    depts = list(dict.fromkeys([*existing, *parsed]))
    if depts:
        state["departments_raw"] = depts[:25]
    if state.get("step") == "a_depts":
        state["step"] = "b_sys"
    save_wizard_state(user_id, state, st)
    preview = [
        f"📄 <b>Tệp sơ đồ tổ chức:</b> <code>{escape_tg_html(safe_leaf)}</code>",
        f"🏛️ <b>Đã nhận diện {len(org_tree.nodes)} đơn vị/phòng ban</b> (gốc: {escape_tg_html(org_tree.root_title)}):",
        f"• {', '.join(escape_tg_html(d) for d in (state.get('departments_raw') or [])[:8]) or 'Ban Giám đốc'}",
    ]
    next_card = render_wizard_step(state, st, secret, user_id=user_id, edit_message=False)
    next_card["message"] = frame_box("ĐÃ ĐỌC SƠ ĐỒ TỔ CHỨC (DELIVERY)", preview) + "\n\n" + str(next_card["message"])
    next_card["reply"] = next_card["message"]
    return next_card


def _handle_delivery_flowchart_image(
    tmp_path: Path,
    safe_leaf: str,
    caption: str,
    user_id: str | int,
    state: dict[str, Any],
    st: PersistentWebMemoryStore,
    secret: str,
    router: Any,
) -> dict[str, Any]:
    from api.gateways.telegram_media import check_telegram_prompt_injection
    from src.tools.multimodal_parsers import extract_production_flowchart

    flow = extract_production_flowchart(tmp_path, router=router)
    steps = list(flow.steps or [])
    flow_txt = "\n".join([str(flow.title or ""), *[str(s.name or "") for s in steps]]).strip()
    if flow_txt:
        safe_ok, _, block_err = check_telegram_prompt_injection(flow_txt, for_rag_import=False)
        if not safe_ok:
            return {"ok": False, "allowed": True, "error": block_err, "message": frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(block_err)]), "reply": block_err, "parse_mode": "HTML"}
    if state.get("step") == "a_scope" and not str(state.get("assessment_scope") or "").strip() and flow.title:
        state["assessment_scope"] = normalize_tcvn6909(flow.title)
        state["step"] = "a_depts"
    save_wizard_state(user_id, state, st)
    preview = [
        f"🖼️ <b>Lưu đồ quy trình:</b> <code>{escape_tg_html(safe_leaf)}</code>",
        f"⚙️ <b>{escape_tg_html(flow.title)}</b> ({len(steps)} công đoạn)",
        *[f"  {s.step_no}. {escape_tg_html(s.name)}" for s in steps[:5]],
    ]
    if caption:
        preview.append(f"📝 Ghi chú: {escape_tg_html(caption[:160])}")
    next_card = render_wizard_step(state, st, secret, user_id=user_id, edit_message=False)
    next_card["message"] = frame_box("ĐÃ ĐỌC LƯU ĐỒ SẢN XUẤT (DELIVERY)", preview) + "\n\n" + str(next_card["message"])
    next_card["reply"] = next_card["message"]
    return next_card


def handle_delivery_media_intake(
    gateway: Any,
    user_id: str | int,
    file_bytes: bytes,
    filename: str,
    *,
    mime_type: str = "",
    caption: str = "",
    store: PersistentWebMemoryStore | None = None,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Tiếp nhận PDF sơ đồ tổ chức hoặc ảnh lưu đồ sản xuất khi Wizard Delivery đang hoạt động."""
    st = store or get_web_memory_store()
    secret = gateway.config.hmac_secret
    state = get_wizard_state(user_id, st)
    if state is None:
        return render_wizard_start(user_id, st, secret)

    safe_leaf, suffix = _normalize_delivery_media_name(filename, mime_type)
    from api.gateways.telegram_media import check_telegram_prompt_injection, validate_media_upload

    val = validate_media_upload(file_bytes, filename=safe_leaf, mime_type=mime_type)
    if not val.ok:
        return {
            "ok": False,
            "allowed": True,
            "error": val.error,
            "message": frame_box("TỆP DELIVERY KHÔNG HỢP LỆ", [escape_tg_html(val.error)]),
            "reply": val.error,
            "parse_mode": "HTML",
        }
    cap_ok, cap_san, cap_err = check_telegram_prompt_injection(caption, for_rag_import=False)
    if not cap_ok:
        return {
            "ok": False,
            "allowed": True,
            "error": cap_err,
            "message": frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(cap_err)]),
            "reply": cap_err,
            "parse_mode": "HTML",
        }

    router = gateway._get_router()
    with tempfile.TemporaryDirectory(prefix="tg_deliv_media_") as td:
        tmp_path = Path(td) / safe_leaf
        tmp_path.write_bytes(file_bytes)
        if suffix == ".pdf":
            return _handle_delivery_pdf_org_chart(tmp_path, safe_leaf, user_id, state, st, secret, router)
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            return _handle_delivery_flowchart_image(tmp_path, safe_leaf, cap_san, user_id, state, st, secret, router)

    return render_wizard_step(state, st, secret, user_id=user_id, edit_message=False)
