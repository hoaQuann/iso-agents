"""ISOCERT Sales Pricing Calculator & Scale/Industry Classifier.

Driven 1:1 by `configs/sales_kb/pricing_catalog.yaml`, `company_scales.yaml`,
`industry_systems.yaml`, and `universal_systems.yaml`, with DB snapshot overlay
from `sales_pricing_audit_log` (Vercel read-only FS safe) and RBAC `max_discount_pct` enforcement.
"""

from __future__ import annotations

import copy
from datetime import datetime
from functools import lru_cache
import json
import logging
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.exchange_rate import (
    DEFAULT_FALLBACK_SELL,
    ExchangeRateInfo,
    convert_vnd_to_usd,
    format_currency_amount,
    format_currency_display,
    format_vi_mandays,
    format_vnd,
    resolve_quotation_fx,
)
from src.sales.prompts_loader import (
    SalesKnowledgeCatalog,
    contains_keyword_bounded,
    get_sales_knowledge_catalog,
)
from src.sales.schemas import (
    DeploymentOption,
    IndustryAnalysis,
    NormalizedCustomerProfile,
    QuotationLineItem,
    QuotationOptionTotals,
    QuotationProposal,
    RecommendedStandard,
    ScaleClassification,
    ScaleTier,
    SessionPricingConfig,
    StandardPriority,
)

logger = logging.getLogger("iso_agent.sales_pricing")

SALES_KB_DIR = PROJECT_ROOT / "configs" / "sales_kb"
DEFAULT_IAF_MARK_VND = 6_000_000
DEFAULT_LAYOUT_FEE_PER_SITE_VND = 5_000_000
DEFAULT_AWARENESS_CERT_FEE_VND = 300_000
DEFAULT_INTERNAL_AUDIT_CERT_FEE_VND = 500_000

DEFAULT_TRAINING_COMPONENTS: list[dict[str, str]] = [
    {
        "key": "process_building_training",
        "name": "Đào tạo xây dựng quy trình hệ thống",
        "description": "Tư vấn xây dựng -> Ban hành tài liệu hệ thống.",
    },
    {
        "key": "awareness_training",
        "name": "Đào tạo nhận thức chung",
        "description": "Đào tạo nhận thức chung & thành lập Ban ISO.",
    },
    {
        "key": "implementation_training",
        "name": "Đào tạo áp dụng thực tế bộ tài liệu đã ban hành",
        "description": "Cố vấn vận hành thực tế & tạo hồ sơ minh chứng.",
    },
    {
        "key": "internal_audit_training",
        "name": "Đào tạo đánh giá nội bộ / Tập huấn Nông nghiệp",
        "description": "Đào tạo đánh giá viên nội bộ & tiền đánh giá.",
    },
]

_AGRI_STD_KEYWORDS: tuple[str, ...] = (
    "vietgap",
    "globalgap",
    "globalg.a.p",
    "11401",
    "11041",
    "hữu cơ",
    "huu co",
    "organic",
)


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _norm(val: Any) -> str:
    return _nfc(val).lower()


def _normalize_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _nfc(obj)
    if isinstance(obj, list):
        return [_normalize_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {_normalize_obj(k): _normalize_obj(v) for k, v in obj.items()}
    return obj


def _load_yaml(name: str, kb_dir: Path | None = None) -> dict[str, Any]:
    path = (kb_dir or SALES_KB_DIR) / name
    if not path.is_file():
        return {}
    loaded = yaml.safe_load(_nfc(path.read_text(encoding="utf-8"))) or {}
    return _normalize_obj(loaded) if isinstance(loaded, dict) else {}


@lru_cache(maxsize=4)
def load_pricing_catalog(kb_dir_str: str = "") -> dict[str, Any]:
    base = Path(kb_dir_str) if kb_dir_str else SALES_KB_DIR
    return _load_yaml("pricing_catalog.yaml", base)


def clear_pricing_cache() -> None:
    load_pricing_catalog.cache_clear()


def load_effective_pricing_catalog(
    db: DualDatabaseAdapter | None = None,
    *,
    kb_dir_str: str = "",
) -> dict[str, Any]:
    """Load `pricing_catalog.yaml` and overlay latest `sales_pricing_audit_log` snapshot when newer/valid."""
    base = copy.deepcopy(load_pricing_catalog(kb_dir_str))
    if db is None:
        return base
    try:
        row = db.fetchone(
            "SELECT snapshot_json, created_at FROM sales_pricing_audit_log ORDER BY created_at DESC LIMIT 1"
        )
    except Exception as exc:
        logger.debug("Bỏ qua overlay sales_pricing_audit_log: %s", exc)
        return base

    if not row or not row[0]:
        return base

    try:
        raw_snap = row[0]
        snap = raw_snap if isinstance(raw_snap, dict) else json.loads(str(raw_snap))
        if not isinstance(snap, dict) or not snap:
            return base
        yaml_path = (Path(kb_dir_str) if kb_dir_str else SALES_KB_DIR) / "pricing_catalog.yaml"
        use_snapshot = True
        if yaml_path.is_file() and row[1]:
            try:
                snap_ts = datetime.fromisoformat(str(row[1]).strip()).timestamp()
                yaml_mtime = yaml_path.stat().st_mtime
                if yaml_mtime > snap_ts + 2.0:
                    use_snapshot = False
            except Exception as ts_exc:
                logger.debug("Bỏ qua so sánh timestamp bảng giá: %s", ts_exc)
                use_snapshot = True
        if use_snapshot:
            merged = dict(base)
            merged.update(_normalize_obj(snap))
            return merged
    except Exception as exc:
        logger.debug("Không parse được snapshot bảng giá từ DB: %s", exc)
    return base


def fmt_vnd(amount: int | float | None, currency: str = "VND") -> str:
    if amount is None:
        return "Không áp dụng"
    return format_vnd(amount, decimals=0, include_unit=bool(currency))


def _round_100k(val: float) -> int:
    return int(round(float(val) / 100_000.0) * 100_000)


def _parse_duration_weeks(raw: Any, default: int = 16) -> int:
    if isinstance(raw, int):
        return raw
    s = _nfc(raw)
    if not s:
        return default
    m = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*tuần", s, flags=re.IGNORECASE)
    if m:
        return int(m.group(2))
    nums = [int(n) for n in re.findall(r"\d+", s)]
    return nums[-1] if nums else default


def _is_agriculture_area_scope(
    profile: NormalizedCustomerProfile,
    primary_group_key: str = "",
) -> bool:
    text = _norm(f"{profile.business_scope} {' '.join(profile.requested_standards)}")
    if any(k in text for k in _AGRI_STD_KEYWORDS):
        return True
    if primary_group_key == "nong_nghiep":
        return True
    if profile.farming_area_ha is not None and profile.farming_area_ha > 0:
        return True
    return False


def classify_company_scale(
    profile: NormalizedCustomerProfile,
    *,
    use_farming_area_rules: bool | None = None,
    catalog: SalesKnowledgeCatalog | None = None,
) -> ScaleClassification:
    """Dual scale classification driven by `configs/sales_kb/company_scales.yaml`."""
    kb = catalog or get_sales_knowledge_catalog()
    scales_list = kb.get_all_scales()
    use_area = (
        use_farming_area_rules
        if use_farming_area_rules is not None
        else _is_agriculture_area_scope(profile)
    )

    if use_area and profile.farming_area_ha is not None and float(profile.farming_area_ha) > 0:
        area = float(profile.farming_area_ha)
        area_str = f"{area:g}".replace(".", ",")

        # Read Ha thresholds from company_scales.yaml (<=10, <=20, <=50, >50)
        small_max = 10.0
        sm_max = 20.0
        ml_max = 50.0
        for sc in scales_list:
            c = str(sc.get("code") or "").upper()
            if c == "SMALL" and sc.get("agri_area_max_ha") is not None:
                small_max = float(sc["agri_area_max_ha"])
            elif c == "SMALL_TO_MEDIUM" and sc.get("agri_area_max_ha") is not None:
                sm_max = float(sc["agri_area_max_ha"])
            elif c == "MEDIUM_TO_LARGE" and sc.get("agri_area_max_ha") is not None:
                ml_max = float(sc["agri_area_max_ha"])

        if area <= small_max:
            tier = ScaleTier.SMALL
            area_band = f"<= {small_max:g} ha"
            rationale_str = (
                f"Áp dụng quy tắc nông nghiệp (VietGAP / Hữu cơ TCVN 11401-11041 / GlobalG.A.P.): "
                f"Diện tích vùng trồng / vùng nuôi đạt {area_str} ha (<= {small_max:g} ha) — phân hạng Quy mô nhỏ (không tính theo số nhân sự)."
            )
        elif area <= sm_max:
            tier = ScaleTier.SMALL_TO_MEDIUM
            area_band = f"> {small_max:g} đến {sm_max:g} ha"
            rationale_str = (
                f"Áp dụng quy tắc nông nghiệp (VietGAP / Hữu cơ TCVN 11401-11041 / GlobalG.A.P.): "
                f"Diện tích vùng trồng / vùng nuôi đạt {area_str} ha (từ trên {small_max:g} ha đến {sm_max:g} ha) — phân hạng Quy mô nhỏ -> vừa (không tính theo số nhân sự)."
            )
        elif area <= ml_max:
            tier = ScaleTier.MEDIUM_TO_LARGE
            area_band = f"> {sm_max:g} đến {ml_max:g} ha"
            rationale_str = (
                f"Áp dụng quy tắc nông nghiệp (VietGAP / Hữu cơ TCVN 11401-11041 / GlobalG.A.P.): "
                f"Diện tích vùng trồng / vùng nuôi đạt {area_str} ha (từ trên {sm_max:g} ha đến {ml_max:g} ha) — phân hạng Quy mô vừa -> lớn (không tính theo số nhân sự)."
            )
        else:
            tier = ScaleTier.LARGE
            area_band = f"> {ml_max:g} ha"
            rationale_str = (
                f"Áp dụng quy tắc nông nghiệp (VietGAP / Hữu cơ TCVN 11401-11041 / GlobalG.A.P.): "
                f"Diện tích vùng trồng / vùng nuôi đạt {area_str} ha (trên {ml_max:g} ha) — phân hạng Quy mô lớn (không tính theo số nhân sự)."
            )

        spec = kb.get_scale_spec(tier)
        base_name = _nfc(spec.get("name") or tier.value).replace(" (Khối Tập đoàn)", "")
        rec_opt = DeploymentOption(spec.get("recommended_option", "OPTION_1_INTENSIVE"))
        alt_raw = spec.get("alternative_option")
        alt_opt = DeploymentOption(alt_raw) if alt_raw else None
        ban_text = _nfc(spec.get("ban_iso_recommendation", ""))
        return ScaleClassification(
            scale_tier=tier,
            scale_label_vi=_nfc(f"{base_name} (Vùng trồng/nuôi {area_band})"),
            scale_basis="FARMING_AREA_HA",
            rationale_vi=_nfc(rationale_str),
            detected_org_signals=[_nfc(f"Diện tích vùng trồng/nuôi: {area_str} ha")],
            recommended_option=rec_opt,
            alternative_option=alt_opt,
            recommended_duration_weeks=_parse_duration_weeks(spec.get("recommended_duration_weeks"), 16),
            ban_iso_structure={
                "summary": ban_text,
                "typical_departments": _nfc(spec.get("typical_departments_label", "")),
            },
            farming_area_ha=area,
            confidence=0.96,
        )

    emp = int(profile.total_employees or 15)
    depts = int(profile.department_count or 3)
    org_text = _norm(
        f"{profile.company_name} {profile.legal_entity_type} {profile.department_details} {profile.business_scope}"
    )

    detected_signals: dict[ScaleTier, list[str]] = {t: [] for t in ScaleTier}
    small_emp_max = 50
    sm_emp_max = 100
    ml_emp_max = 200
    for sc in scales_list:
        try:
            t = ScaleTier(str(sc["code"]))
        except Exception as scale_exc:
            logger.debug("Bỏ qua mã quy mô không hợp lệ (%s): %s", sc.get("code"), scale_exc)
            continue
        if t == ScaleTier.SMALL and sc.get("employee_max") is not None:
            small_emp_max = int(sc["employee_max"])
        elif t == ScaleTier.SMALL_TO_MEDIUM and sc.get("employee_max") is not None:
            sm_emp_max = int(sc["employee_max"])
        elif t == ScaleTier.MEDIUM_TO_LARGE and sc.get("employee_max") is not None:
            ml_emp_max = int(sc["employee_max"])
        for kw in sc.get("signal_keywords", []):
            if _norm(kw) in org_text:
                detected_signals[t].append(str(kw))

    rationale_parts: list[str] = []
    if emp > ml_emp_max or (len(detected_signals[ScaleTier.LARGE]) >= 2 and emp >= 180):
        tier = ScaleTier.LARGE
        rationale_parts.append(
            f"Tổng nhân sự đạt {emp} người (> {ml_emp_max} người) — thuộc nhóm Quy mô lớn (Khối Tập đoàn / đa đơn vị)."
        )
    elif emp >= (sm_emp_max + 1) or (depts >= 8 and len(detected_signals[ScaleTier.MEDIUM_TO_LARGE]) >= 2):
        tier = ScaleTier.MEDIUM_TO_LARGE
        rationale_parts.append(
            f"Tổng nhân sự {emp} người (mức {sm_emp_max + 1} – {ml_emp_max} người) với {depts} phòng ban — thuộc nhóm Quy mô vừa -> lớn."
        )
    elif emp >= (small_emp_max + 1) or (depts >= 5 and emp >= 40):
        tier = ScaleTier.SMALL_TO_MEDIUM
        rationale_parts.append(
            f"Tổng nhân sự {emp} người (mức {small_emp_max + 1} – {sm_emp_max} người) với {depts} phòng ban — thuộc nhóm Quy mô nhỏ -> vừa."
        )
    else:
        tier = ScaleTier.SMALL
        rationale_parts.append(
            f"Tổng nhân sự {emp} người (<= {small_emp_max} người) và {depts} phòng ban cơ bản — thuộc nhóm Quy mô nhỏ."
        )

    spec = kb.get_scale_spec(tier)
    signals_found = detected_signals[tier]
    if signals_found:
        rationale_parts.append(f"Ghi nhận tín hiệu đặc trưng cơ cấu bộ máy: {', '.join(signals_found)}.")

    dep_min = int(spec.get("department_min", 1) or 1)
    dep_max = int(spec.get("department_max", 999) or 999)
    if dep_min <= depts <= dep_max:
        confidence = 0.95
        rationale_parts.append(
            f"Số phòng ban ({depts}) tương thích chặt chẽ với chuẩn nhóm {spec.get('name', tier.value)} ({spec.get('typical_departments_label', '')})."
        )
    else:
        confidence = 0.84
        rationale_parts.append(
            f"Lưu ý cho Sales: số phòng ban ({depts}) hơi lệch so với mức thông thường ({spec.get('typical_departments_label', '')}); "
            "cần xác nhận thêm mức độ phân tách phòng chức năng khi trao đổi trực tiếp."
        )

    if use_area and profile.farming_area_ha is None:
        rationale_parts.append(
            "LƯU Ý PHÂN HẠNG NÔNG NGHIỆP: VietGAP, Nông nghiệp Hữu cơ (TCVN 11401/11041) và GlobalG.A.P. "
            "phân hạng theo diện tích vùng trồng/vùng nuôi (<= 10 ha: Nhỏ; > 10–20 ha: Nhỏ->Vừa; > 20–50 ha: Vừa->Lớn; > 50 ha: Lớn). "
            "Chưa nhận được số Ha nên hệ thống tạm phân hạng sơ bộ — Sales cần bổ sung diện tích (Ha) để chốt chính xác."
        )

    rec_opt = DeploymentOption(spec.get("recommended_option", "OPTION_1_INTENSIVE"))
    alt_raw = spec.get("alternative_option")
    alt_opt = DeploymentOption(alt_raw) if alt_raw else None
    ban_text = _nfc(spec.get("ban_iso_recommendation", ""))

    return ScaleClassification(
        scale_tier=tier,
        scale_label_vi=_nfc(spec.get("name") or tier.value),
        scale_basis="EMPLOYEES_AND_DEPTS",
        rationale_vi=_nfc(" ".join(rationale_parts)),
        detected_org_signals=[_nfc(s) for s in signals_found],
        recommended_option=rec_opt,
        alternative_option=alt_opt,
        recommended_duration_weeks=_parse_duration_weeks(spec.get("recommended_duration_weeks"), 16),
        ban_iso_structure={
            "summary": ban_text,
            "typical_departments": _nfc(spec.get("typical_departments_label", "")),
        },
        farming_area_ha=profile.farming_area_ha,
        confidence=confidence,
    )


def classify_industry_group(
    profile: NormalizedCustomerProfile,
    *,
    catalog: SalesKnowledgeCatalog | None = None,
    external_rag_hits: list[dict[str, Any]] | None = None,
) -> IndustryAnalysis:
    """Full 8-industry + Universal system classification driven by YAML KB."""
    kb = catalog or get_sales_knowledge_catalog()
    extra_txt = f"{profile.company_name} {profile.department_details} {' '.join(profile.requested_standards)}"
    matched_industries = kb.match_industries(
        business_scope=profile.business_scope,
        extra_text=extra_txt,
    )
    primary_ind = matched_industries[0] if matched_industries else {}
    primary_group_key = str(primary_ind.get("group_key", "co_ban"))
    use_area_scale = _is_agriculture_area_scope(profile, primary_group_key)
    scale = classify_company_scale(profile, use_farming_area_rules=use_area_scale, catalog=kb)

    requires_testing = any(bool(ind.get("requires_product_testing", False)) for ind in matched_industries[:2])
    testing_notes = [str(ind.get("testing_note", "")).strip() for ind in matched_industries[:2] if ind.get("testing_note")]
    testing_alert = _nfc(testing_notes[0]) if testing_notes else ""
    if requires_testing and not testing_alert:
        testing_alert = (
            "Phạm vi dự án liên quan đến thực phẩm / hàng nông sản: doanh nghiệp BẮT BUỘC thực hiện thử nghiệm sản phẩm "
            "(và mẫu môi trường đất/nước nếu tiêu chuẩn yêu cầu) tại phòng thử nghiệm độc lập được công nhận (ISO/IEC 17025) "
            "hoặc cơ quan nhà nước chỉ định. Tiến độ Phương pháp luận CHƯA BAO GỒM thời gian và chi phí gửi mẫu thử nghiệm bên thứ 3."
        )

    # 1. Universal systems + IT/HSE department boosts
    org_low = _norm(f"{profile.department_details} {profile.business_scope}")
    universal_recs: list[RecommendedStandard] = []
    for st in kb.get_universal_standards():
        prio_str = str((st.get("priority_by_scale") or {}).get(scale.scale_tier.value, "OPTIONAL"))
        if st.get("code") == "ISO/IEC 27001:2022" and any(
            contains_keyword_bounded(org_low, k)
            for k in ("it", "bigdata", "big data", "data warehouse", "phần mềm", "cntt")
        ):
            prio_str = "CORE"
        if st.get("code") == "ISO 45001:2018" and contains_keyword_bounded(org_low, "hse"):
            prio_str = "CORE"
        if scale.scale_tier.value in st.get("applicable_scales", []) or prio_str != "OPTIONAL":
            universal_recs.append(
                RecommendedStandard(
                    code=_nfc(st["code"]),
                    name=_nfc(st["name"]),
                    origin="UNIVERSAL",
                    priority=StandardPriority(prio_str),
                    rationale=_nfc(st.get("summary", "")),
                    requires_product_testing=False,
                )
            )

    # 2. Industry-specific systems
    industry_recs: list[RecommendedStandard] = []
    seen_codes: set[str] = set()
    selected_inds = [primary_ind] if primary_ind else []
    for extra_ind in matched_industries[1:2]:
        if extra_ind.get("group_key") != "co_ban":
            selected_inds.append(extra_ind)
    for ind in selected_inds:
        for st in ind.get("standards", []):
            code = _nfc(st.get("code", ""))
            if not code or code in seen_codes:
                continue
            if scale.scale_tier.value in st.get("applicable_scales", []):
                seen_codes.add(code)
                industry_recs.append(
                    RecommendedStandard(
                        code=code,
                        name=_nfc(st.get("name", code)),
                        origin="INDUSTRY_SPECIFIC",
                        priority=StandardPriority(st.get("priority", "RECOMMENDED")),
                        rationale=_nfc(st.get("rationale", "")),
                        requires_product_testing=bool(ind.get("requires_product_testing", False)),
                    )
                )

    # 3. Bundle selection
    requested_clean = list(dict.fromkeys([_nfc(s) for s in profile.requested_standards if _nfc(s)]))
    bundle: list[str] = []
    if requested_clean:
        bundle.extend(requested_clean)
    else:
        for st in industry_recs:
            if st.priority == StandardPriority.CORE and st.code not in bundle:
                bundle.append(st.code)
        for st in universal_recs:
            if st.priority == StandardPriority.CORE and st.code not in bundle:
                if scale.scale_tier == ScaleTier.SMALL and len(bundle) >= 2:
                    continue
                bundle.append(st.code)
        if not bundle:
            bundle.append("ISO 9001:2015")

    # Combined details (deduped)
    details_map: dict[str, RecommendedStandard] = {}
    for st in [*industry_recs, *universal_recs]:
        if st.code not in details_map:
            details_map[st.code] = st

    scale_spec = kb.get_scale_spec(scale.scale_tier)
    advisory_notes = [
        f"Phân hạng {scale.scale_label_vi}: {scale_spec.get('advanced_systems_readiness', '')}",
        (
            "Phương án ưu tiên đề xuất cho khách hàng: Phương án 2 (Cơ bản — tinh gọn 5 bước)."
            if scale.recommended_option == DeploymentOption.OPTION_2_BASIC
            else "Phương án ưu tiên đề xuất cho khách hàng: Phương án 1 (Chuyên sâu — trọn gói 8 bước)."
        ),
        f"Gợi ý bộ tiêu chuẩn mở đầu cho {profile.company_name}: {', '.join(bundle)}.",
    ]
    if scale.alternative_option is not None:
        advisory_notes.append(
            "Sales nên trình bày bảng so sánh song song Phương án 1 (Chuyên sâu) và Phương án 2 (Cơ bản) để Ban Lãnh đạo khách hàng dễ cân nhắc ngân sách và mức độ đào tạo nội bộ."
        )
    if requires_testing:
        advisory_notes.append(
            "CẢNH BÁO SALES CẦN BÁO TRƯỚC KHÁCH HÀNG: Sản phẩm thuộc nhóm Thực phẩm/Nông sản nên bắt buộc thử nghiệm mẫu tại phòng lab độc lập (ISO/IEC 17025); cần nhắc khách chuẩn bị ngân sách và thời gian gửi mẫu tách biệt với tiến độ tư vấn/chứng nhận."
        )
    if profile.audit_sites_count > 1:
        advisory_notes.append(
            f"Đa địa điểm ({profile.audit_sites_count} sites): áp dụng phụ phí đánh giá hiện trường bổ sung."
        )
    if profile.include_layout_consulting:
        advisory_notes.append(
            f"Đã kèm gói Tư vấn Layout xưởng/kho ({profile.layout_facility_count} cơ sở)."
        )

    for h in (external_rag_hits or [])[:2]:
        snippet = str(h.get("content", "")).replace("\n", " ").strip()[:240]
        if snippet:
            advisory_notes.append(f"TRI THỨC RAG NỘI BỘ ([{h.get('title', 'Tài liệu RAG')}]): {snippet}...")

    expected_docs = [_nfc(d) for d in (primary_ind.get("expected_documents") or []) if _nfc(d)]
    participating_depts = [
        tok.strip()
        for tok in re.split(r"[,;/]", _nfc(profile.department_details or ""))
        if tok.strip()
    ] or ["Ban Giám đốc", "Phòng Hành chính - Nhân sự", "Bộ phận Sản xuất / Vận hành", "Phòng Kinh doanh"]

    return IndustryAnalysis(
        scale=scale,
        primary_group_key=primary_group_key,
        primary_group_name_vi=_nfc(primary_ind.get("name", "Sản xuất, Cơ khí & Dịch vụ cơ bản")),
        requires_product_testing=requires_testing,
        testing_alert_vi=testing_alert,
        recommended_standards=bundle,
        combo_code="COMBO_IMS" if len(bundle) >= 2 else "COMBO_NONE",
        notes_vi=[_nfc(n) for n in advisory_notes],
        recommended_standard_details=list(details_map.values()),
        legal_context=_nfc(primary_ind.get("legal_context", "")),
        expected_documents=expected_docs,
        participating_departments=participating_depts,
        matched_industries=[_nfc(i.get("name", "")) for i in matched_industries],
        primary_industry_id=str(primary_ind.get("id", "")),
        universal_standards=universal_recs,
        industry_specific_standards=industry_recs,
    )


def evaluate_discount_policy(principal: AuthPrincipal, discount_pct: float) -> dict[str, Any]:
    """Check requested discount_pct against principal.permissions.max_discount_pct."""
    req_d = max(0.0, float(discount_pct or 0.0))
    limit = 100.0 if principal.is_admin else float(principal.permissions.max_discount_pct)
    exceeds = (not principal.is_admin) and (req_d > limit + 1e-6)
    return {
        "requested_discount_pct": round(req_d, 2),
        "max_discount_pct": round(limit, 2),
        "max_allowed_pct": round(limit, 2),
        "allowed_directly": not exceeds,
        "requires_admin_approval": exceeds,
        "lifecycle_status": "PENDING_DISCOUNT_APPROVAL" if exceeds else "DRAFT_DEMO",
    }


def find_combo(pricing_data: dict[str, Any], combo_code: str) -> dict[str, Any]:
    for c in pricing_data.get("combos", []):
        if c.get("code") == combo_code:
            return c
    return {
        "code": "COMBO_NONE",
        "name": "Giá khung tiêu chuẩn",
        "discount_percent": 0.0,
        "free_iaf_fee": False,
    }


def resolve_service_entry(pricing_data: dict[str, Any], std_code: str) -> tuple[str, dict[str, Any]]:
    """Return ('ISO_MATRIX', entry) or ('PRODUCT_SERVICE', entry) from `pricing_catalog.yaml`."""
    target = _norm(std_code)
    prod_list: list[dict[str, Any]] = pricing_data.get("product_services", [])
    for p in prod_list:
        pc = _norm(p.get("code", ""))
        if pc == target or (pc and (pc in target or target in pc)):
            return "PRODUCT_SERVICE", p

    iso_list: list[dict[str, Any]] = pricing_data.get("iso_pricing_matrix", [])
    for entry in iso_list:
        ec = _norm(entry.get("code", ""))
        es = _norm(entry.get("short_label", ""))
        if ec == target or es == target or (ec and (ec in target or target in ec)):
            return "ISO_MATRIX", entry

    for token in (
        "fssc",
        "22000",
        "27001",
        "13485",
        "14064",
        "14001",
        "45001",
        "50001",
        "9001",
        "haccp",
        "vietgap",
        "gmp",
    ):
        if token in target:
            for entry in iso_list:
                if token in _norm(entry.get("code", "")):
                    return "ISO_MATRIX", entry

    for kw, cat in [
        ("tccs", "TECHNICAL_STANDARD_TCCS"),
        ("tiêu chuẩn cơ sở", "TECHNICAL_STANDARD_TCCS"),
        ("qcvn 16", "PRODUCT_CONFORMITY"),
        ("hợp quy", "PRODUCT_CONFORMITY"),
        ("qcvn", "PRODUCT_CONFORMITY"),
        ("hợp chuẩn", "PRODUCT_CONFORMITY"),
        ("tcvn", "PRODUCT_CONFORMITY"),
        ("ocop", "SPECIAL_PROGRAM"),
        ("layout", "LAYOUT_CONSULTING"),
        ("bố trí xưởng", "LAYOUT_CONSULTING"),
        ("bố trí kho", "LAYOUT_CONSULTING"),
    ]:
        if kw in target:
            for p in prod_list:
                if kw == "qcvn 16" and "qcvn 16" in _norm(p.get("code", "")):
                    return "PRODUCT_SERVICE", p
                if (
                    kw in ("hợp chuẩn", "tcvn")
                    and "hợp chuẩn" in _norm(p.get("code", ""))
                    and "qcvn" not in _norm(p.get("code", ""))
                ):
                    return "PRODUCT_SERVICE", p
            for p in prod_list:
                if p.get("service_category") == cat:
                    return "PRODUCT_SERVICE", p

    if iso_list:
        fallback = dict(iso_list[0])
        fallback["code"] = std_code
        fallback["name"] = std_code
        return "ISO_MATRIX", fallback
    return "ISO_MATRIX", {
        "code": std_code,
        "short_label": std_code,
        "name": std_code,
        "training_retail_rate": 6_000_000,
        "iaf_eligible": True,
        "iaf_fee_per_mark": DEFAULT_IAF_MARK_VND,
        "scales": {
            "SMALL": {"certification_fee": 12_000_000, "iaf_fee": 6_000_000, "annual_surveillance_fee": 7_000_000},
            "SMALL_TO_MEDIUM": {"certification_fee": 18_000_000, "iaf_fee": 6_000_000, "annual_surveillance_fee": 8_000_000},
            "MEDIUM_TO_LARGE": {"certification_fee": 24_000_000, "iaf_fee": 6_000_000, "annual_surveillance_fee": 10_000_000},
            "LARGE": {"certification_fee": 30_000_000, "iaf_fee": 6_000_000, "annual_surveillance_fee": 12_000_000},
        },
    }


def evaluate_iso_iaf_eligibility(
    pricing_data: dict[str, Any],
    iso_entry: dict[str, Any],
    scale_tier: ScaleTier,
    business_scope: str = "",
) -> tuple[bool, int, str]:
    """Check whether an ISO system is eligible for IAF accreditation mark and return (eligible, fee, note)."""
    iaf_cfg = pricing_data.get("iaf_config") or {}
    default_fee = int(iaf_cfg.get("default_fee_per_mark", DEFAULT_IAF_MARK_VND))
    cell = (iso_entry.get("scales") or {}).get(scale_tier.value, {})

    if "iaf_eligible" in iso_entry:
        eligible = bool(iso_entry.get("iaf_eligible"))
    else:
        eligible = int(iso_entry.get("iaf_fee_per_mark", cell.get("iaf_fee", 0)) or 0) > 0

    if not eligible:
        note = str(
            iso_entry.get("iaf_scope_note")
            or f"{iso_entry.get('short_label', iso_entry.get('code', ''))} hiện chưa nằm trong phạm vi công nhận dấu IAF."
        )
        return False, 0, _nfc(note)

    raw_fee = iso_entry.get("iaf_fee_per_mark")
    if raw_fee is None:
        raw_fee = cell.get("iaf_fee")
    unit_fee = int(raw_fee) if (raw_fee is not None and int(raw_fee) > 0) else default_fee

    categories = [str(c).strip() for c in (iso_entry.get("iaf_accredited_categories") or []) if str(c).strip()]
    scope_low = (business_scope or "").lower()
    if categories and scope_low:
        matched = any(
            cat.lower() in scope_low or any(tok in scope_low for tok in cat.lower().split() if len(tok) >= 3)
            for cat in categories
        )
        if not matched:
            return (
                True,
                unit_fee,
                _nfc(
                    f"Cần kiểm tra đối chiếu danh mục sản phẩm của DN với phạm vi công nhận IAF của "
                    f"{iso_entry.get('short_label', iso_entry.get('code', ''))} ({', '.join(categories[:5])})."
                ),
            )
        return True, unit_fee, ""
    if not categories:
        return (
            True,
            unit_fee,
            "Dấu IAF chỉ áp dụng cho danh mục sản phẩm / lĩnh vực nằm trong Quyết định công nhận chính thức (cần đối chiếu phạm vi trước khi xác nhận).",
        )
    return True, unit_fee, ""


def _build_layout_standard_guidance(selected_standards: list[str]) -> str:
    joined = " ".join(selected_standards).lower()
    parts: list[str] = []
    if any(k in joined for k in ("22000", "haccp", "fssc", "gmp")):
        parts.append(
            "phân luồng 01 chiều chống nhiễm chéo (nguyên liệu -> sơ chế -> chế biến -> đóng gói -> kho thành phẩm), "
            "khu thay đồ/rửa tay khử trùng, tách biệt kho hóa chất & kiểm soát côn trùng"
        )
    if "13485" in joined:
        parts.append(
            "phân cấp phòng sạch / kiểm soát môi trường, airlock, tách luồng nhân sự – vật tư và khu biệt trữ chờ kiểm/NC theo ISO 13485"
        )
    if any(k in joined for k in ("14001", "45001")):
        parts.append(
            "bố trí lối thoát hiểm, phân làn xe nâng – người đi bộ, khu PCCC và kho lưu giữ chất thải nguy hại chống tràn đổ (HSE)"
        )
    if any(k in joined for k in ("vietgap", "globalg", "11401", "11041", "hữu cơ")):
        parts.append("quy hoạch khu tập kết/sơ chế nông sản tách biệt kho phân bón – thuốc BVTV – vật tư nông nghiệp")
    if not parts:
        parts.append(
            "quy hoạch mặt bằng 5S, bố trí kho nguyên liệu – sản xuất – thành phẩm, khu IQC/PQC/OQC và khu biệt trữ sản phẩm không phù hợp (NC)"
        )
    return (
        "Tư vấn & hướng dẫn khách xây dựng bản vẽ Layout xưởng/kho đáp ứng tiêu chuẩn ("
        + "; ".join(parts)
        + "). Không thu dấu IAF và không có phí giám sát thường niên."
    )


def _resolve_effective_vat_percent(pricing_data: dict[str, Any], cfg: SessionPricingConfig) -> float:
    if not cfg.include_vat:
        return 0.0
    if "vat_rate" in cfg.model_fields_set:
        raw = float(cfg.vat_rate)
        return raw * 100.0 if raw <= 1.0 else raw
    return float(pricing_data.get("vat_rate_percent", 5))


def calculate_option_pricing(
    pricing_data: dict[str, Any],
    scale_tier: ScaleTier,
    option_mode: DeploymentOption,
    selected_standards: list[str] | None = None,
    standards_count: int = 1,
    pricing_config: SessionPricingConfig | None = None,
    business_scope: str = "",
    audit_sites_count: int = 1,
    *,
    enabled_activities: set[str] | None = None,
    package_def: dict[str, Any] | None = None,
    org_attribution: dict[str, str] | None = None,
) -> tuple[list[QuotationLineItem], QuotationOptionTotals]:
    """Calculate full line items & totals driven by org `enabled_activities` & flexible `package_def`."""
    cfg = pricing_config or SessionPricingConfig()
    disp_mode = cfg.currency_mode or "VND"
    usd_rate = float(cfg.exchange_rate_vnd_per_usd or DEFAULT_FALLBACK_SELL)

    eff_acts = set(enabled_activities) if enabled_activities is not None else {"TRAINING", "CONSULTING", "CERTIFICATION"}
    pkg_acts = set(str(a).upper() for a in (package_def.get("included_activities") or [])) if isinstance(package_def, dict) else set()
    active_acts = (eff_acts & pkg_acts) if pkg_acts else eff_acts
    allow_training = "TRAINING" in active_acts
    allow_consulting = "CONSULTING" in active_acts
    allow_certification = "CERTIFICATION" in active_acts
    pkg_mode = str((package_def or {}).get("pricing_mode") or "").upper()
    attr_map = org_attribution or {}
    train_owner = attr_map.get("TRAINING") or attr_map.get("CONSULTING") or ""
    cert_owner = attr_map.get("CERTIFICATION") or ""
    train_tag = f" [Đơn vị thực hiện: {train_owner}]" if (train_owner and cert_owner and train_owner != cert_owner) else ""
    cert_tag = f" [Đơn vị thực hiện: {cert_owner}]" if (train_owner and cert_owner and train_owner != cert_owner) else ""

    def _fmt(amt: int | float | None) -> str:
        return format_currency_display(amt, currency_mode=disp_mode, vnd_per_usd=usd_rate)

    def _fmt_md(v: float) -> str:
        return f"{v:g}" if disp_mode == "USD" else format_vi_mandays(v)

    vat_rate_pct = _resolve_effective_vat_percent(pricing_data, cfg)
    ims_factor = float(pricing_data.get("ims_additional_standard_factor", 0.60))
    training_comps: list[dict[str, Any]] = pricing_data.get("training_components") or DEFAULT_TRAINING_COMPONENTS
    sched_row = (pricing_data.get("base_training_schedule") or {}).get(scale_tier.value, {})
    combo = find_combo(pricing_data, cfg.combo_code)

    std_list = list(selected_standards or [])
    if not std_list:
        std_list = ["ISO 9001:2015"] * max(1, standards_count)

    iso_entries: list[dict[str, Any]] = []
    prod_entries: list[dict[str, Any]] = []
    seen_iso_codes: set[str] = set()
    seen_prod_codes: set[str] = set()
    for s in std_list:
        kind, entry = resolve_service_entry(pricing_data, s)
        code_key = _norm(entry.get("code", s))
        if kind == "ISO_MATRIX":
            if code_key not in seen_iso_codes:
                seen_iso_codes.add(code_key)
                iso_entries.append(entry)
        else:
            if code_key not in seen_prod_codes:
                seen_prod_codes.add(code_key)
                prod_entries.append(entry)

    is_pa1 = (
        pkg_mode == "MANDAYS_TRAINING"
        if pkg_mode in ("MANDAYS_TRAINING", "STANDARDIZATION_FLAT")
        else (option_mode != DeploymentOption.OPTION_2_BASIC)
    )
    if isinstance(package_def, dict) and str(package_def.get("label_vi") or "").strip():
        opt_label = _nfc(package_def["label_vi"])
    elif not allow_certification:
        opt_label = (
            "Gói 1: Tư vấn & Đào tạo Triển khai Toàn diện"
            if is_pa1
            else "Gói 2: Chuẩn hóa Hồ sơ & Hệ thống Tinh gọn"
        )
    elif not (allow_training or allow_consulting):
        opt_label = "Gói Đánh giá Chứng nhận Độc lập (GĐ1 + GĐ2)"
    else:
        opt_label = (
            "Phương án 1 — Chuyên sâu (Trọn gói 08 bước)"
            if is_pa1
            else "Phương án 2 — Cơ bản (Tinh gọn 05 bước)"
        )

    line_items: list[QuotationLineItem] = []
    subtotal_year1 = 0
    total_mandays = 0.0
    surveillance_per_year = 0
    stt = 1

    # Breakdown accumulators
    implementation_subtotal_vnd = 0
    system_standardization_vnd = 0
    certification_vnd = 0
    iaf_mark_vnd = 0
    tccs_total_vnd = 0
    conformity_total_vnd = 0
    ocop_total_vnd = 0
    layout_consulting_vnd = 0
    multi_site_cert_surcharge_vnd = 0
    multi_site_surv_surcharge_vnd = 0
    awareness_cert_trainee_fee_vnd = 0
    internal_audit_cert_trainee_fee_vnd = 0
    retail_rate = int(sched_row.get("training_retail_rate", 6_000_000) or 6_000_000)
    iaf_eligible_labels: list[str] = []
    iaf_ineligible_labels: list[str] = []
    iaf_scope_warnings: list[str] = []

    if iso_entries:
        def _cert_price(e: dict[str, Any]) -> int:
            return int((e.get("scales") or {}).get(scale_tier.value, {}).get("certification_fee", 12_000_000))

        sorted_isos = sorted(iso_entries, key=_cert_price, reverse=True)
        std_names_tag = ", ".join(e["code"] for e in sorted_isos)

        base_bd = sched_row.get("training_mandays_breakdown", {})
        base_retail = int(sched_row.get("training_retail_rate", 6_000_000) or 6_000_000)
        primary_retail = int(sorted_isos[0].get("training_retail_rate") or base_retail)
        retail_rate = int(cfg.custom_unit_price_overrides.get("training_retail_rate", primary_retail))
        ims_md_multiplier = 1.0 + max(0, len(sorted_isos) - 1) * ims_factor

        if (allow_training or allow_consulting) and is_pa1 and allow_training:
            tc_cfg = pricing_data.get("training_certificate_config") or {}
            aw_incl = int(tc_cfg.get("awareness_included_trainees", 10) or 0)
            aw_fee = int(tc_cfg.get("awareness_fee_per_certificate", DEFAULT_AWARENESS_CERT_FEE_VND) or 0)
            ia_incl = int(tc_cfg.get("internal_audit_included_trainees", 5) or 0)
            ia_fee = int(tc_cfg.get("internal_audit_fee_per_certificate", DEFAULT_INTERNAL_AUDIT_CERT_FEE_VND) or 0)

            for c in training_comps:
                k = str(c["key"])
                raw_md = float(base_bd.get(k, 0.0))
                md = float(cfg.custom_mandays_overrides.get(k, round(raw_md * ims_md_multiplier, 1)))
                if md <= 0:
                    continue
                md_amt = int(round(md * retail_rate))
                cert_extra_amt = 0
                unit_str = f"{_fmt_md(md)} manday × {_fmt(retail_rate)}"
                note_str = str(c.get("description", ""))

                if k == "awareness_training":
                    trainees = int(cfg.awareness_cert_trainees or 0)
                    if trainees > 0:
                        billable = max(0, trainees - aw_incl)
                        cert_extra_amt = billable * aw_fee
                        awareness_cert_trainee_fee_vnd += cert_extra_amt
                        if cert_extra_amt > 0:
                            unit_str += (
                                f" + {billable} CC vượt định mức ({trainees} HV) × {_fmt(aw_fee)}"
                                if aw_incl > 0
                                else f" + {trainees} CC × {_fmt(aw_fee)}"
                            )
                            note_str += (
                                f" (Cấp chứng chỉ Nhận thức chung cho {trainees} học viên: "
                                + (
                                    f"gồm sẵn {aw_incl} CC + phụ thu {billable} CC × {_fmt(aw_fee)})."
                                    if aw_incl > 0
                                    else f"thu {trainees} CC × {_fmt(aw_fee)})."
                                )
                            )
                        else:
                            unit_str += f" (Kèm {trainees} CC trong định mức)"
                            note_str += f" (Đã bao gồm cấp chứng chỉ Nhận thức chung cho {trainees}/{aw_incl} học viên trong định mức gói)."
                    else:
                        note_str += (
                            f" (Định mức gói gồm sẵn tối đa {aw_incl} chứng chỉ; vượt định mức phụ thu {_fmt(aw_fee)}/CC)."
                            if aw_incl > 0
                            else f" (Phí cấp chứng chỉ Nhận thức chung theo số lượng học viên: {_fmt(aw_fee)}/CC)."
                        )
                elif k == "internal_audit_training":
                    trainees = int(cfg.internal_audit_cert_trainees or 0)
                    if trainees > 0:
                        billable = max(0, trainees - ia_incl)
                        cert_extra_amt = billable * ia_fee
                        internal_audit_cert_trainee_fee_vnd += cert_extra_amt
                        if cert_extra_amt > 0:
                            unit_str += (
                                f" + {billable} CC vượt định mức ({trainees} HV) × {_fmt(ia_fee)}"
                                if ia_incl > 0
                                else f" + {trainees} CC × {_fmt(ia_fee)}"
                            )
                            note_str += (
                                f" (Cấp chứng chỉ Đánh giá nội bộ cho {trainees} học viên: "
                                + (
                                    f"gồm sẵn {ia_incl} CC + phụ thu {billable} CC × {_fmt(ia_fee)})."
                                    if ia_incl > 0
                                    else f"thu {trainees} CC × {_fmt(ia_fee)})."
                                )
                            )
                        else:
                            unit_str += f" (Kèm {trainees} CC trong định mức)"
                            note_str += f" (Đã bao gồm cấp chứng chỉ Đánh giá nội bộ cho {trainees}/{ia_incl} học viên trong định mức gói)."
                    else:
                        note_str += (
                            f" (Định mức gói gồm sẵn tối đa {ia_incl} chứng chỉ; vượt định mức phụ thu {_fmt(ia_fee)}/CC)."
                            if ia_incl > 0
                            else f" (Phí cấp chứng chỉ Đánh giá nội bộ theo số lượng học viên: {_fmt(ia_fee)}/CC)."
                        )
                else:
                    note_str += " (Tính theo mandays phụ thuộc quy mô số lượng phòng ban và nhân sự — không tính theo số lượng chứng chỉ học viên)."

                amt = md_amt + cert_extra_amt
                subtotal_year1 += amt
                implementation_subtotal_vnd += amt
                total_mandays += md
                desc_txt = _nfc(f"{c['name']} [{std_names_tag}]")
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key=k,
                        service_name=desc_txt,
                        category="TRAINING",
                        unit=_nfc(unit_str),
                        mandays=md,
                        unit_price=retail_rate,
                        quantity=md,
                        line_total=amt,
                        amount_display=_fmt(amt),
                        notes=_nfc(note_str + train_tag),
                    )
                )
                stt += 1
        elif allow_training or allow_consulting:
            std_fee_raw = sched_row.get("system_standardization_fee")
            ov_std = cfg.custom_unit_price_overrides.get("system_standardization_fee")
            if ov_std is not None and int(ov_std) >= 0:
                std_fee = int(ov_std)
                subtotal_year1 += std_fee
                system_standardization_vnd = std_fee
                implementation_subtotal_vnd = std_fee
                desc_txt = _nfc(f"Chi phí chuẩn hóa hệ thống / Tư vấn tinh gọn PA2 [{std_names_tag}]")
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key="system_standardization_fee",
                        service_name=desc_txt,
                        category="TRAINING",
                        unit="Trọn gói (PA2 — Đã điều chỉnh)",
                        mandays=0.0,
                        unit_price=std_fee,
                        quantity=1.0,
                        line_total=std_fee,
                        amount_display=_fmt(std_fee),
                        notes="Đơn giá điều chỉnh theo thỏa thuận phiên tư vấn (gói tinh gọn chuẩn hóa hệ thống).",
                    )
                )
                stt += 1
            elif std_fee_raw is not None and float(std_fee_raw) > 0:
                std_fee = _round_100k(float(std_fee_raw) * ims_md_multiplier)
                subtotal_year1 += std_fee
                system_standardization_vnd = std_fee
                implementation_subtotal_vnd = std_fee
                desc_txt = _nfc(f"Chi phí chuẩn hóa hệ thống / Tư vấn tinh gọn PA2 [{std_names_tag}]")
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key="system_standardization_fee",
                        service_name=desc_txt,
                        category="TRAINING",
                        unit="Trọn gói (PA2 — Chuẩn hóa hệ thống)",
                        mandays=0.0,
                        unit_price=std_fee,
                        quantity=1.0,
                        line_total=std_fee,
                        amount_display=_fmt(std_fee),
                        notes=_nfc("Gói tinh gọn chuẩn hóa hệ thống (không gồm Đào tạo nhận thức & ĐGNB tách rời)." + train_tag),
                    )
                )
                stt += 1
            else:
                desc_txt = _nfc(f"Chi phí chuẩn hóa hệ thống PA2 [{std_names_tag}] — KHÔNG ÁP DỤNG")
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key="system_standardization_fee",
                        service_name=desc_txt,
                        category="TRAINING",
                        unit="Không áp dụng",
                        mandays=0.0,
                        unit_price=0,
                        quantity=0.0,
                        line_total=0,
                        amount_display="Không áp dụng (Vui lòng chọn PA1)",
                        notes="Gói chuẩn hóa PA2 không áp dụng hoặc đã tắt trong bảng giá.",
                    )
                )
                stt += 1

        # 1b. Initial certification, Multi-site & IAF mark (ONLY when CERTIFICATION enabled)
        iaf_cfg = pricing_data.get("iaf_config") or {}
        default_iaf_fee = int(cfg.custom_unit_price_overrides.get("iaf_mark", iaf_cfg.get("default_fee_per_mark", DEFAULT_IAF_MARK_VND)))
        ov_cert_fee = cfg.custom_unit_price_overrides.get("initial_certification_fee")
        ov_surv_fee = cfg.custom_unit_price_overrides.get("annual_surveillance_fee")
        ms_cfg = pricing_data.get("multi_site_config") or {}
        effective_sites = max(1, int(cfg.audit_sites_count_override or audit_sites_count or 1))
        extra_sites = max(0, effective_sites - 1) if allow_certification else 0

        total_cert_base_year1 = 0
        total_iso_surv_base = 0
        total_iaf_fee = 0

        for idx, iso in enumerate(sorted_isos if allow_certification else []):
            cell = (iso.get("scales") or {}).get(scale_tier.value, {})
            cert_base = int(cell.get("certification_fee", 12_000_000))
            if ov_cert_fee is not None and int(ov_cert_fee) >= 0 and idx == 0:
                cert_base = int(ov_cert_fee)
                cert_amt = cert_base
            else:
                cert_amt = cert_base if idx == 0 else _round_100k(cert_base * 0.80)
            total_cert_base_year1 += cert_amt
            certification_vnd += cert_amt
            subtotal_year1 += cert_amt
            desc_txt = _nfc(f"Chi phí Đánh giá Chứng nhận lần đầu — {iso['code']} (01 địa điểm chính)")
            line_items.append(
                QuotationLineItem(
                    stt=stt,
                    service_key="initial_certification_fee",
                    service_name=desc_txt,
                    category="CERTIFICATION",
                    unit=f"Quy mô {scale_tier.value}" + (" (IMS tích hợp -20%)" if idx > 0 else ""),
                    mandays=0.0,
                    unit_price=cert_base,
                    quantity=1.0,
                    line_total=cert_amt,
                    amount_display=_fmt(cert_amt),
                    notes=_nfc("Đánh giá Giai đoạn 1 & Giai đoạn 2 tại địa điểm chính, Thẩm xét hồ sơ và Cấp GCN hiệu lực 03 năm." + cert_tag),
                )
            )
            stt += 1

            is_elig, iaf_unit_fee, warn_msg = evaluate_iso_iaf_eligibility(
                pricing_data, iso, scale_tier, business_scope=business_scope
            )
            short_lbl = str(iso.get("short_label") or iso["code"])
            if is_elig and iaf_unit_fee > 0:
                eff_iaf_unit = default_iaf_fee if "iaf_mark" in cfg.custom_unit_price_overrides else iaf_unit_fee
                total_iaf_fee += eff_iaf_unit
                iaf_eligible_labels.append(short_lbl)
                if warn_msg and warn_msg not in iaf_scope_warnings:
                    iaf_scope_warnings.append(warn_msg)
            else:
                iaf_ineligible_labels.append(short_lbl)

            surv_base = int(cell.get("annual_surveillance_fee", 0))
            if ov_surv_fee is not None and int(ov_surv_fee) >= 0 and idx == 0:
                iso_surv_amt = int(ov_surv_fee)
            else:
                iso_surv_amt = surv_base if idx == 0 else _round_100k(surv_base * 0.80)
            total_iso_surv_base += iso_surv_amt
            surveillance_per_year += iso_surv_amt

        if extra_sites > 0:
            fixed_per_site = int(ms_cfg.get("additional_site_cert_fixed_fee", 0) or 0)
            pct_per_site = float(ms_cfg.get("additional_site_cert_fee_percent", 30) or 30)
            surv_pct_per_site = float(ms_cfg.get("additional_site_surveillance_percent", 25) or 25)

            if fixed_per_site > 0:
                per_site_cert = (
                    fixed_per_site
                    if len(sorted_isos) == 1
                    else _round_100k(fixed_per_site * (1.0 + (len(sorted_isos) - 1) * 0.80))
                )
                extra_cert_total = per_site_cert * extra_sites
                extra_unit = f"{extra_sites} địa điểm thêm × {_fmt(per_site_cert)} (Tổng {effective_sites} địa điểm)"
            else:
                per_site_cert = _round_100k(total_cert_base_year1 * (pct_per_site / 100.0))
                extra_cert_total = per_site_cert * extra_sites
                extra_unit = f"{extra_sites} địa điểm thêm × {pct_per_site:g}% phí CN (Tổng {effective_sites} địa điểm)"

            subtotal_year1 += extra_cert_total
            multi_site_cert_surcharge_vnd = extra_cert_total
            extra_surv = _round_100k(total_iso_surv_base * (surv_pct_per_site / 100.0) * extra_sites)
            multi_site_surv_surcharge_vnd = extra_surv
            surveillance_per_year += extra_surv

            desc_txt = _nfc(
                f"Chi phí Đánh giá Chứng nhận bổ sung — {extra_sites} địa điểm đánh giá thêm (Multi-site)"
            )
            line_items.append(
                QuotationLineItem(
                    stt=stt,
                    service_key="additional_audit_sites_cert_fee",
                    service_name=desc_txt,
                    category="MULTISITE",
                    unit=_nfc(extra_unit),
                    mandays=0.0,
                    unit_price=per_site_cert,
                    quantity=float(extra_sites),
                    line_total=extra_cert_total,
                    amount_display=_fmt(extra_cert_total),
                    notes=_nfc(
                        f"Phát sinh thêm chi phí đánh giá tại hiện trường cho {extra_sites} địa điểm bổ sung "
                        f"(phí giám sát thường niên cộng thêm {_fmt(extra_surv)}/năm). "
                        "Các địa điểm bổ sung phải có giấy tờ pháp lý chứng minh thuộc doanh nghiệp."
                    ),
                )
            )
            stt += 1

        # Preserved canonical service_key="iaf_mark" (ONLY when CERTIFICATION enabled)
        if allow_certification and cfg.include_iaf_mark:
            if total_iaf_fee > 0:
                if combo.get("free_iaf_fee"):
                    iaf_amt = 0
                    iaf_unit = f"Miễn phí theo Combo ({len(iaf_eligible_labels)} dấu IAF: {', '.join(iaf_eligible_labels)})"
                    iaf_disp = f"Miễn phí ({_fmt(0)})"
                else:
                    iaf_amt = total_iaf_fee
                    iaf_unit = f"{len(iaf_eligible_labels)} dấu × {_fmt(default_iaf_fee)} ({', '.join(iaf_eligible_labels)})"
                    iaf_disp = _fmt(iaf_amt)
                note_parts = ["Khách hàng đã chọn đăng ký dấu Công nhận quốc tế IAF."]
                if iaf_ineligible_labels:
                    note_parts.append(
                        f"Không tính dấu IAF cho {', '.join(iaf_ineligible_labels)} (ngoài phạm vi công nhận IAF)."
                    )
                if iaf_scope_warnings:
                    note_parts.append(iaf_scope_warnings[0])
                iaf_mark_vnd = iaf_amt
                subtotal_year1 += iaf_amt
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key="iaf_mark",
                        service_name=_nfc("Phí sử dụng dấu Công nhận quốc tế (IAF) — [Khách hàng đã chọn]"),
                        category="IAF",
                        unit=_nfc(iaf_unit),
                        mandays=0.0,
                        unit_price=default_iaf_fee,
                        quantity=float(len(iaf_eligible_labels)),
                        line_total=iaf_amt,
                        amount_display=iaf_disp,
                        notes=_nfc(" ".join(note_parts)),
                    )
                )
                stt += 1
            else:
                line_items.append(
                    QuotationLineItem(
                        stt=stt,
                        service_key="iaf_mark",
                        service_name=_nfc("Phí sử dụng dấu Công nhận quốc tế (IAF) — [Ngoài phạm vi công nhận]"),
                        category="IAF",
                        unit="Không áp dụng",
                        mandays=0.0,
                        unit_price=0,
                        quantity=0.0,
                        line_total=0,
                        amount_display=f"Không áp dụng ({_fmt(0)})",
                        notes=_nfc(
                            f"Các tiêu chuẩn đã chọn ({', '.join(iaf_ineligible_labels)}) hiện chưa nằm trong phạm vi công nhận dấu IAF."
                        ),
                    )
                )
                stt += 1
        elif allow_certification and iaf_eligible_labels:
            opt_disp = f"Không chọn ({_fmt(0)})" if disp_mode != "USD" else f"Not selected ({_fmt(0)})"
            line_items.append(
                QuotationLineItem(
                    stt=stt,
                    service_key="iaf_mark",
                    service_name=_nfc("Phí sử dụng dấu Công nhận quốc tế (IAF) — [Tùy chọn, DN chưa đăng ký]"),
                    category="IAF",
                    unit=_nfc(f"Tùy chọn: {_fmt(default_iaf_fee)} / 01 dấu ({', '.join(iaf_eligible_labels)})"),
                    mandays=0.0,
                    unit_price=default_iaf_fee,
                    quantity=0.0,
                    line_total=0,
                    amount_display=opt_disp,
                    notes=_nfc(
                        f"Không cộng vào tổng báo giá. Nếu doanh nghiệp có nhu cầu sử dụng dấu IAF, đơn giá mặc định là {_fmt(default_iaf_fee)} / 01 dấu "
                        "(chỉ áp dụng cho hệ thống & danh mục sản phẩm thuộc Phạm vi công nhận IAF)."
                    ),
                )
            )
            stt += 1

    # 2. Product Services: TCCS, QCVN/TCVN Conformity, OCOP (SPECIAL_PROGRAM), Layout Consulting
    tccs_added = False
    conf_added = False
    ocop_added = False
    layout_added = False
    has_iso9001 = any("9001" in e.get("code", "") for e in iso_entries)
    iso_codes_list = [e.get("code", "") for e in iso_entries] or list(std_list)

    for p in prod_entries:
        cat = str(p.get("service_category", "PRODUCT_CONFORMITY"))
        unit_p = int(p.get("unit_price", 5_000_000))
        note_text = str(p.get("notes", ""))
        if cat == "TECHNICAL_STANDARD_TCCS":
            qty = max(1, int(cfg.tccs_product_count or 0))
            unit_p = int(cfg.custom_unit_price_overrides.get("technical_standard_tccs", unit_p))
            tccs_added = True
            line_total = unit_p * qty
            tccs_total_vnd += line_total
            skey = "technical_standard_tccs"
            unit_str = f"{qty} sản phẩm/phạm vi SP × {_fmt(unit_p)}"
        elif cat == "LAYOUT_CONSULTING":
            qty = max(1, int(cfg.layout_facility_count or 1))
            unit_p = int(cfg.custom_unit_price_overrides.get("layout_consulting", unit_p))
            layout_added = True
            line_total = unit_p * qty
            layout_consulting_vnd += line_total
            skey = "layout_consulting"
            unit_str = f"{qty} xưởng/cơ sở × {_fmt(unit_p)}"
            note_text = _build_layout_standard_guidance(iso_codes_list)
        elif cat == "SPECIAL_PROGRAM":
            qty = max(1, int(cfg.ocop_product_count or 0))
            unit_p = int(cfg.custom_unit_price_overrides.get("special_program", unit_p))
            ocop_added = True
            line_total = unit_p * qty
            ocop_total_vnd += line_total
            skey = "special_program"
            unit_str = f"{qty} bộ hồ sơ OCOP × {_fmt(unit_p)}"
        elif cat == "PRODUCT_CONFORMITY":
            qty = max(1, int(cfg.conformity_product_groups or 0))
            unit_p = int(cfg.custom_unit_price_overrides.get("product_conformity", unit_p))
            conf_added = True
            line_total = unit_p * qty
            conformity_total_vnd += line_total
            skey = "product_conformity"
            unit_str = f"{qty} nhóm SP × {_fmt(unit_p)}"
            if allow_certification and p.get("has_annual_surveillance", True):
                surv_unit = int(p.get("surveillance_fee_per_year", 10_000_000))
                surveillance_per_year += _round_100k(surv_unit * qty * (0.75 if has_iso9001 else 1.0))
        else:
            qty = 1
            line_total = unit_p
            skey = cat.lower()
            unit_str = str(p.get("unit_label", "Trọn gói"))

        subtotal_year1 += line_total
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key=skey,
                service_name=_nfc(p["name"]),
                category=cat,
                unit=_nfc(unit_str),
                mandays=0.0,
                unit_price=unit_p,
                quantity=float(qty),
                line_total=line_total,
                amount_display=_fmt(line_total),
                notes=_nfc(note_text),
            )
        )
        stt += 1

    if cfg.include_layout_consulting and not layout_added:
        _, layout_p = resolve_service_entry(pricing_data, "LAYOUT_CONSULTING")
        unit_p = int(cfg.custom_unit_price_overrides.get("layout_consulting", layout_p.get("unit_price", DEFAULT_LAYOUT_FEE_PER_SITE_VND)))
        qty = max(1, int(cfg.layout_facility_count or 1))
        line_total = unit_p * qty
        layout_consulting_vnd += line_total
        subtotal_year1 += line_total
        std_tag = f" [{' / '.join(iso_codes_list[:3])}]" if iso_entries else ""
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key="layout_consulting",
                service_name=_nfc(f"{layout_p['name']}{std_tag}"),
                category="LAYOUT",
                unit=f"{qty} xưởng/cơ sở × {_fmt(unit_p)}",
                mandays=0.0,
                unit_price=unit_p,
                quantity=float(qty),
                line_total=line_total,
                amount_display=_fmt(line_total),
                notes=_nfc(_build_layout_standard_guidance(iso_codes_list)),
            )
        )
        stt += 1

    if int(cfg.tccs_product_count or 0) > 0 and not tccs_added:
        _, tccs_p = resolve_service_entry(pricing_data, "TCCS")
        unit_p = int(cfg.custom_unit_price_overrides.get("technical_standard_tccs", tccs_p.get("unit_price", 5_000_000)))
        qty = int(cfg.tccs_product_count)
        line_total = unit_p * qty
        tccs_total_vnd += line_total
        subtotal_year1 += line_total
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key="technical_standard_tccs",
                service_name=_nfc(tccs_p["name"]),
                category="TECHNICAL_STANDARD_TCCS",
                unit=f"{qty} sản phẩm/phạm vi SP × {_fmt(unit_p)}",
                mandays=0.0,
                unit_price=unit_p,
                quantity=float(qty),
                line_total=line_total,
                amount_display=_fmt(line_total),
                notes=_nfc(tccs_p.get("notes", "")),
            )
        )
        stt += 1

    if int(cfg.conformity_product_groups or 0) > 0 and not conf_added:
        _, conf_p = resolve_service_entry(pricing_data, "Chứng nhận & Công bố Hợp quy (CR / QCVN)")
        unit_p = int(cfg.custom_unit_price_overrides.get("product_conformity", conf_p.get("unit_price", 22_000_000)))
        qty = int(cfg.conformity_product_groups)
        line_total = unit_p * qty
        conformity_total_vnd += line_total
        subtotal_year1 += line_total
        surv_unit = int(conf_p.get("surveillance_fee_per_year", 10_000_000))
        surveillance_per_year += _round_100k(surv_unit * qty * (0.75 if has_iso9001 else 1.0))
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key="product_conformity",
                service_name=_nfc(conf_p["name"]),
                category="PRODUCT_CONFORMITY",
                unit=f"{qty} nhóm SP × {_fmt(unit_p)}",
                mandays=0.0,
                unit_price=unit_p,
                quantity=float(qty),
                line_total=line_total,
                amount_display=_fmt(line_total),
                notes=_nfc(conf_p.get("notes", "")),
            )
        )
        stt += 1

    if int(cfg.ocop_product_count or 0) > 0 and not ocop_added:
        _, ocop_p = resolve_service_entry(pricing_data, "OCOP")
        unit_p = int(cfg.custom_unit_price_overrides.get("special_program", ocop_p.get("unit_price", 18_000_000)))
        qty = int(cfg.ocop_product_count)
        line_total = unit_p * qty
        ocop_total_vnd += line_total
        subtotal_year1 += line_total
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key="special_program",
                service_name=_nfc(ocop_p["name"]),
                category="SPECIAL_PROGRAM",
                unit=f"{qty} bộ hồ sơ OCOP × {_fmt(unit_p)}",
                mandays=0.0,
                unit_price=unit_p,
                quantity=float(qty),
                line_total=line_total,
                amount_display=_fmt(line_total),
                notes=_nfc(ocop_p.get("notes", "")),
            )
        )
        stt += 1

    # 3. Combo, Extra Discount, VAT & Grand Total
    combo_pct = float(combo.get("discount_percent", 0.0) or 0.0)
    extra_pct = float(cfg.discount_pct or 0.0)
    effective_pct = min(50.0, combo_pct + extra_pct)
    discount_amount = _round_100k(subtotal_year1 * (effective_pct / 100.0)) if effective_pct > 0 else 0
    combo_disc_amt = _round_100k(subtotal_year1 * (min(50.0, combo_pct) / 100.0)) if combo_pct > 0 else 0
    extra_disc_amt = max(0, discount_amount - combo_disc_amt)
    after_discount = max(0, subtotal_year1 - discount_amount)
    vat_amount = int(round(after_discount * (vat_rate_pct / 100.0))) if (cfg.include_vat and vat_rate_pct > 0) else 0
    grand_total = after_discount + vat_amount

    if discount_amount > 0:
        disc_label = (
            f"Ưu đãi / Chiết khấu ({combo.get('name', 'Combo')}"
            + (f" + Chiết khấu Sales {_fmt_md(extra_pct)}%" if extra_pct > 0 else "")
            + f" — Tổng giảm {_fmt_md(effective_pct)}%)"
        )
        line_items.append(
            QuotationLineItem(
                stt=stt,
                service_key="discount",
                service_name=_nfc(disc_label),
                category="DISCOUNT",
                unit=f"-{_fmt_md(effective_pct)}%",
                quantity=1.0,
                line_total=-discount_amount,
                amount_display=f"-{_fmt(discount_amount)}",
                notes="Khấu trừ trực tiếp vào tổng giá trị Năm 1 trước VAT",
            )
        )
        stt += 1

    line_items.append(
        QuotationLineItem(
            stt=stt,
            service_key="subtotal_after_discount",
            service_name="Cộng thành tiền Năm thứ nhất (Chưa bao gồm VAT)",
            category="SUMMARY",
            unit="Tổng",
            mandays=round(total_mandays, 1),
            quantity=1.0,
            line_total=after_discount,
            amount_display=_fmt(after_discount),
            notes=(
                f"Tổng thời lượng đào tạo PA1: {_fmt_md(total_mandays)} mandays"
                if is_pa1
                else "Gói Chuẩn hóa hệ thống (PA2)"
            ),
        )
    )
    stt += 1

    vat_label_pct = int(round(vat_rate_pct)) if float(vat_rate_pct).is_integer() else vat_rate_pct
    line_items.append(
        QuotationLineItem(
            stt=stt,
            service_key="vat",
            service_name=f"Thuế Giá trị Gia tăng (VAT {vat_label_pct}%)",
            category="TAX",
            unit=f"{vat_label_pct}%",
            quantity=1.0,
            line_total=vat_amount,
            amount_display=_fmt(vat_amount),
            notes="Theo quy định thuế hiện hành",
        )
    )
    stt += 1

    line_items.append(
        QuotationLineItem(
            stt=stt,
            service_key="grand_total",
            service_name="TỔNG CỘNG THANH TOÁN NĂM THỨ NHẤT (ĐÃ BAO GỒM VAT)",
            category="TOTAL",
            unit="Trọn gói Năm 1",
            quantity=1.0,
            line_total=grand_total,
            amount_display=_fmt(grand_total),
            notes="Chưa bao gồm phí thử nghiệm sản phẩm bên thứ 3 (nếu có)",
        )
    )

    totals = QuotationOptionTotals(
        option_name=opt_label,
        subtotal_vnd=subtotal_year1,
        discount_pct=round(extra_pct, 2),
        discount_amount_vnd=discount_amount,
        total_before_vat_vnd=after_discount,
        vat_amount_vnd=vat_amount,
        grand_total_vnd=grand_total,
        annual_surveillance_vnd=surveillance_per_year,
        grand_total_usd=convert_vnd_to_usd(grand_total, usd_rate),
        implementation_subtotal_vnd=implementation_subtotal_vnd,
        system_standardization_vnd=system_standardization_vnd,
        certification_vnd=certification_vnd,
        iaf_mark_vnd=iaf_mark_vnd,
        surveillance_year2_vnd=surveillance_per_year,
        surveillance_year3_vnd=surveillance_per_year,
        total_mandays=round(total_mandays, 1),
        unit_manday_price_vnd=retail_rate,
        tccs_total_vnd=tccs_total_vnd,
        conformity_total_vnd=conformity_total_vnd,
        ocop_total_vnd=ocop_total_vnd,
        layout_consulting_vnd=layout_consulting_vnd,
        multi_site_cert_surcharge_vnd=multi_site_cert_surcharge_vnd,
        multi_site_surv_surcharge_vnd=multi_site_surv_surcharge_vnd,
        awareness_cert_trainee_fee_vnd=awareness_cert_trainee_fee_vnd,
        internal_audit_cert_trainee_fee_vnd=internal_audit_cert_trainee_fee_vnd,
        combo_discount_vnd=combo_disc_amt,
        extra_discount_vnd=extra_disc_amt,
        combo_code=str(combo.get("code", "COMBO_NONE")),
        combo_name=_nfc(str(combo.get("name", ""))),
        combo_discount_percent=round(combo_pct, 2),
        iaf_mark_eligible=bool(iaf_eligible_labels),
        iaf_mark_note=_nfc(" ".join(iaf_scope_warnings)) if iaf_scope_warnings else "",
        formatted_grand_total=format_currency_amount(grand_total, currency_mode=disp_mode, vnd_per_usd=usd_rate),
    )
    return line_items, totals


def _merge_org_catalogs(
    primary_cat: dict[str, Any],
    partner_cat: dict[str, Any] | None,
    primary_acts: list[str],
    partner_acts: list[str],
    base_fallback: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Merge primary (+ optional JV partner) org catalogs and record activity attribution."""
    merged = copy.deepcopy(primary_cat or base_fallback)
    attribution: dict[str, str] = {}
    p_set = set(primary_acts)
    j_set = set(partner_acts)

    for act in ("CONSULTING", "TRAINING", "CERTIFICATION", "TESTING"):
        if act in p_set:
            attribution[act] = "PRIMARY"
        elif act in j_set:
            attribution[act] = "PARTNER"

    if partner_cat:
        if "CERTIFICATION" not in p_set and "CERTIFICATION" in j_set:
            merged["iso_pricing_matrix"] = copy.deepcopy(
                partner_cat.get("iso_pricing_matrix") or base_fallback.get("iso_pricing_matrix") or []
            )
            if partner_cat.get("iaf_config"):
                merged["iaf_config"] = copy.deepcopy(partner_cat["iaf_config"])
            if partner_cat.get("multi_site_config"):
                merged["multi_site_config"] = copy.deepcopy(partner_cat["multi_site_config"])
        if not (p_set & {"TRAINING", "CONSULTING"}) and (j_set & {"TRAINING", "CONSULTING"}):
            merged["base_training_schedule"] = copy.deepcopy(
                partner_cat.get("base_training_schedule") or base_fallback.get("base_training_schedule") or {}
            )
            if partner_cat.get("training_components"):
                merged["training_components"] = copy.deepcopy(partner_cat["training_components"])
            if partner_cat.get("training_certificate_config"):
                merged["training_certificate_config"] = copy.deepcopy(partner_cat["training_certificate_config"])

    # Ensure iso_pricing_matrix has lookup entries for service resolution if CERTIFICATION is enabled
    if ("CERTIFICATION" in p_set or "CERTIFICATION" in j_set) and not (merged.get("iso_pricing_matrix") or []):
        merged["iso_pricing_matrix"] = copy.deepcopy(base_fallback.get("iso_pricing_matrix") or [])
    if not (merged.get("base_training_schedule") or {}) and base_fallback.get("base_training_schedule"):
        merged["base_training_schedule"] = copy.deepcopy(base_fallback["base_training_schedule"])
    return merged, attribution


def _build_jv_packages(
    primary_pkgs: list[dict[str, Any]],
    partner_acts: list[str],
    combined_acts: list[str],
    partner_name: str,
) -> list[dict[str, Any]]:
    """Expand primary org packages to include complementary partner activities in JV mode."""
    p_acts_set = set(partner_acts)
    extra_acts = [a for a in ("CERTIFICATION", "TRAINING", "CONSULTING") if a in p_acts_set and a not in set(primary_pkgs[0].get("included_activities") or [])] if primary_pkgs else []
    if not extra_acts:
        return primary_pkgs
    out: list[dict[str, Any]] = []
    for pkg in primary_pkgs:
        inc = list(dict.fromkeys([*(pkg.get("included_activities") or []), *extra_acts]))
        inc = [a for a in ("CONSULTING", "TRAINING", "CERTIFICATION", "TESTING") if a in set(inc) and a in set(combined_acts)]
        out.append({
            **pkg,
            "label_vi": _nfc(f"{pkg['label_vi']} + Liên danh {partner_name}" if partner_name and partner_name not in pkg["label_vi"] else pkg["label_vi"]),
            "included_activities": inc,
        })
    return out


def _default_offline_org_context(
    p_code: str,
    j_code: str,
    jv_on: bool,
    pricing_cfg: SessionPricingConfig,
    base_fallback: dict[str, Any],
) -> dict[str, Any]:
    default_acts = ["TRAINING", "CONSULTING", "CERTIFICATION"]
    return {
        "provider_org_code": p_code,
        "provider_org_name": pricing_cfg.provider_org_name or p_code,
        "partner_org_code": j_code,
        "partner_org_name": pricing_cfg.partner_org_name or j_code,
        "is_joint_venture": jv_on,
        "enabled_activities": default_acts,
        "catalog": base_fallback,
        "packages": [
            {"package_code": "PA1_INTENSIVE", "label_vi": "Phương án 1 — Chuyên sâu (Trọn gói 08 bước)", "included_activities": default_acts, "pricing_mode": "MANDAYS_TRAINING", "is_active": True},
            {"package_code": "PA2_BASIC", "label_vi": "Phương án 2 — Cơ bản (Tinh gọn 05 bước)", "included_activities": ["CONSULTING", "CERTIFICATION"], "pricing_mode": "STANDARDIZATION_FLAT", "is_active": True},
        ],
        "org_attribution": {},
    }


def _filter_selected_packages(
    packages: list[dict[str, Any]],
    selected_package_codes: list[str] | None,
) -> list[dict[str, Any]]:
    codes = {str(c).strip().upper() for c in (selected_package_codes or []) if str(c).strip()}
    if not codes:
        return packages
    filtered = [pk for pk in packages if str(pk.get("package_code") or "").upper() in codes]
    return filtered or packages


def _load_jv_partner_profile(
    db: DualDatabaseAdapter,
    p_code: str,
    j_code: str,
    pricing_cfg: SessionPricingConfig,
    base_fallback: dict[str, Any],
) -> tuple[dict[str, Any] | None, str, list[str]]:
    if not (j_code and j_code != p_code):
        return None, "", []
    from src.crm.org_pricing_catalog_service import get_org_pricing_catalog

    part = get_org_pricing_catalog(db, j_code, fallback_isocert_catalog=base_fallback)
    j_name = _nfc(pricing_cfg.partner_org_name or part.get("org_name") or j_code)
    j_acts = list(part.get("enabled_activities") or [])
    return part, j_name, j_acts


def _resolve_combined_activities(p_acts: list[str], j_acts: list[str]) -> list[str]:
    act_union = set(p_acts) | set(j_acts)
    combined = [a for a in ("CONSULTING", "TRAINING", "CERTIFICATION", "TESTING") if a in act_union]
    return combined or ["TRAINING", "CONSULTING", "CERTIFICATION"]


def _build_org_name_map(role_map: dict[str, str], p_name: str, j_name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for act, role in role_map.items():
        name = p_name if role == "PRIMARY" else j_name
        if name:
            out[act] = name
    return out


def _extract_primary_meta(prim: dict[str, Any], pricing_cfg: SessionPricingConfig, p_code: str) -> tuple[str, list[str], list[dict[str, Any]]]:
    p_name = _nfc(pricing_cfg.provider_org_name or prim.get("org_name") or p_code)
    p_acts = list(prim.get("enabled_activities") or ["TRAINING", "CONSULTING", "CERTIFICATION"])
    p_pkgs = [pk for pk in (prim.get("packages") or []) if pk.get("is_active", True)]
    return p_name, p_acts, p_pkgs


def _resolve_org_pricing_context(
    db: DualDatabaseAdapter | None,
    pricing_cfg: SessionPricingConfig,
    base_fallback: dict[str, Any],
) -> dict[str, Any]:
    """Resolve primary org (+ optional JV partner), effective activities, merged catalog & packages."""
    p_code = _nfc(pricing_cfg.provider_org_code or "ISOCERT").upper() or "ISOCERT"
    jv_on = bool(pricing_cfg.is_joint_venture and _nfc(pricing_cfg.partner_org_code))
    j_code = _nfc(pricing_cfg.partner_org_code).upper() if jv_on else ""
    if db is None:
        return _default_offline_org_context(p_code, j_code, jv_on, pricing_cfg, base_fallback)

    from src.crm.org_pricing_catalog_service import get_org_pricing_catalog

    prim = get_org_pricing_catalog(db, p_code, fallback_isocert_catalog=base_fallback)
    p_name, p_acts, p_pkgs = _extract_primary_meta(prim, pricing_cfg, p_code)
    part, j_name, j_acts = _load_jv_partner_profile(db, p_code, j_code, pricing_cfg, base_fallback) if jv_on else (None, "", [])
    combined_acts = _resolve_combined_activities(p_acts, j_acts)
    merged_cat, role_map = _merge_org_catalogs(
        prim.get("catalog") or {}, (part.get("catalog") or {}) if part else None, p_acts, j_acts, base_fallback,
    )
    has_jv = bool(jv_on and part)
    eff_pkgs = _filter_selected_packages(
        _build_jv_packages(p_pkgs, j_acts, combined_acts, j_name) if has_jv else p_pkgs,
        pricing_cfg.selected_package_codes,
    )
    return {
        "provider_org_code": p_code, "provider_org_name": p_name,
        "partner_org_code": j_code if has_jv else "", "partner_org_name": j_name if has_jv else "",
        "is_joint_venture": has_jv, "enabled_activities": combined_acts, "catalog": merged_cat,
        "packages": eff_pkgs or p_pkgs, "org_attribution": _build_org_name_map(role_map, p_name, j_name),
    }


def _compute_joint_venture_split(
    items: list[QuotationLineItem],
    totals: QuotationOptionTotals,
    vat_rate_pct: float,
    include_vat: bool,
    primary_code: str,
    primary_name: str,
    partner_code: str,
    partner_name: str,
) -> dict[str, Any]:
    """Compute transparent per-organization cost split for Joint-Venture quotes."""
    prim_sub = 0
    part_sub = 0
    non_bill = {"DISCOUNT", "SUMMARY", "TAX", "TOTAL"}
    for it in items:
        cat = str(it.category or "").upper()
        if cat in non_bill:
            continue
        if cat in ("CERTIFICATION", "MULTISITE", "IAF", "PRODUCT_CONFORMITY"):
            part_sub += int(it.line_total or 0)
        else:
            prim_sub += int(it.line_total or 0)
    tot_sub = max(1, prim_sub + part_sub)
    prim_share = prim_sub / tot_sub
    disc_tot = int(totals.discount_amount_vnd or 0)
    prim_disc = _round_100k(disc_tot * prim_share) if disc_tot > 0 else 0
    part_disc = max(0, disc_tot - prim_disc)
    prim_before_vat = max(0, prim_sub - prim_disc)
    part_before_vat = max(0, part_sub - part_disc)
    vat_mult = (vat_rate_pct / 100.0) if (include_vat and vat_rate_pct > 0) else 0.0
    prim_vat = int(round(prim_before_vat * vat_mult))
    part_vat = int(round(part_before_vat * vat_mult))
    return {
        "primary": {
            "org_code": primary_code,
            "org_name": primary_name,
            "subtotal_vnd": prim_sub,
            "discount_vnd": prim_disc,
            "before_vat_vnd": prim_before_vat,
            "vat_vnd": prim_vat,
            "grand_total_vnd": prim_before_vat + prim_vat,
        },
        "partner": {
            "org_code": partner_code,
            "org_name": partner_name,
            "subtotal_vnd": part_sub,
            "discount_vnd": part_disc,
            "before_vat_vnd": part_before_vat,
            "vat_vnd": part_vat,
            "grand_total_vnd": part_before_vat + part_vat,
        },
        "independence_note": _nfc(
            f"Báo giá liên danh tách bạch hoàn toàn chi phí giữa {primary_name} (Đào tạo / Tư vấn) "
            f"và {partner_name} (Đánh giá Chứng nhận độc lập bên thứ 3) theo ISO/IEC 17021-1."
        ),
    }


def _tailored_payment_terms(
    catalog: dict[str, Any],
    effective_acts: set[str],
    is_jv: bool,
    primary_name: str,
    partner_name: str,
) -> list[str]:
    has_cert = "CERTIFICATION" in effective_acts
    if not has_cert:
        return [
            _nfc("Đợt 1 (50% giá trị hợp đồng): Thanh toán ngay sau khi hai bên ký kết Hợp đồng Tư vấn – Đào tạo."),
            _nfc("Đợt 2 (50% giá trị còn lại): Thanh toán sau khi hoàn thành bàn giao bộ tài liệu & nghiệm thu kết quả triển khai (sẵn sàng đánh giá chứng nhận bên thứ 3)."),
        ]
    if is_jv:
        return [
            _nfc(f"Phần {primary_name} (Tư vấn – Đào tạo): Đợt 1 tạm ứng 50% khi ký hợp đồng; Đợt 2 thanh toán 50% khi nghiệm thu bàn giao hệ thống."),
            _nfc(f"Phần {partner_name} (Đánh giá Chứng nhận): Đợt 1 thanh toán 50% trước Đánh giá GĐ1; Đợt 2 thanh toán 50% trước khi cấp Giấy chứng nhận bản gốc."),
        ]
    p_terms = catalog.get("payment_terms") or {}
    return [
        _nfc(
            f"Đợt 1 ({p_terms.get('installment_1_percent', 50)}% giá trị hợp đồng): "
            f"{p_terms.get('installment_1_milestone', 'Thanh toán ngay khi ký hợp đồng.')}"
        ),
        _nfc(
            f"Đợt 2 ({p_terms.get('installment_2_percent', 50)}% giá trị hợp đồng còn lại): "
            f"{p_terms.get('installment_2_milestone', 'Thanh toán trước khi nhận Giấy chứng nhận bản gốc.')}"
        ),
    ]


def _build_tailored_special_notes(
    *,
    catalog: dict[str, Any],
    eff_cfg: SessionPricingConfig,
    effective_acts: set[str],
    effective_sites: int,
    analysis: IndustryAnalysis,
    is_jv: bool,
    primary_name: str,
    partner_name: str,
) -> list[str]:
    notes: list[str] = []
    if is_jv:
        notes.append(
            _nfc(
                f"Mô hình Báo giá Liên danh độc lập: {primary_name} phụ trách Đào tạo/Tư vấn hệ thống; "
                f"{partner_name} phụ trách Đánh giá Chứng nhận bên thứ 3 độc lập (tuân thủ ISO/IEC 17021-1)."
            )
        )
    if "TRAINING" in effective_acts:
        tc_cfg = catalog.get("training_certificate_config") or {}
        aw_incl = int(tc_cfg.get("awareness_included_trainees", 10) or 0)
        aw_fee = int(tc_cfg.get("awareness_fee_per_certificate", DEFAULT_AWARENESS_CERT_FEE_VND) or 0)
        ia_incl = int(tc_cfg.get("internal_audit_included_trainees", 5) or 0)
        ia_fee = int(tc_cfg.get("internal_audit_fee_per_certificate", DEFAULT_INTERNAL_AUDIT_CERT_FEE_VND) or 0)
        notes.append(
            _nfc(
                "Quy tắc chi phí Đào tạo: Đào tạo xây dựng quy trình hệ thống & Đào tạo áp dụng thực tế tính theo mandays. "
                f"Riêng Đào tạo nhận thức chung (gồm sẵn {aw_incl} CC, vượt định mức {format_vnd(aw_fee)}/CC) và "
                f"Đào tạo đánh giá nội bộ (gồm sẵn {ia_incl} CC, vượt định mức {format_vnd(ia_fee)}/CC) phụ thuộc thêm số lượng nhân sự đăng ký cấp chứng chỉ."
            )
        )
    if "CERTIFICATION" in effective_acts:
        iaf_cfg = catalog.get("iaf_config") or {}
        iaf_default_fee = int(iaf_cfg.get("default_fee_per_mark", DEFAULT_IAF_MARK_VND))
        notes.append(_nfc(f"Phạm vi địa điểm đánh giá chứng nhận: Báo giá tính cho {effective_sites:02d} địa điểm đánh giá."))
        notes.append(
            _nfc(
                f"Chính sách dấu Công nhận quốc tế (IAF): Đơn giá mặc định {format_vnd(iaf_default_fee)} / 01 dấu "
                f"({'ĐÃ CHỌN đăng ký dấu IAF' if eff_cfg.include_iaf_mark else 'CHƯA CHỌN dấu IAF — 0 VND'})."
            )
        )
    else:
        notes.append(
            _nfc("Phạm vi dịch vụ: Báo giá CHỈ bao gồm hoạt động Tư vấn / Đào tạo — KHÔNG bao gồm lệ phí đánh giá chứng nhận & dấu IAF bên thứ 3.")
        )
    if eff_cfg.custom_note:
        notes.insert(0, _nfc(f"Ghi chú ưu đãi từ Sales: {eff_cfg.custom_note}"))
    if analysis.requires_product_testing:
        notes.insert(
            0,
            "LƯU Ý BẮT BUỘC (THỰC PHẨM / HÀNG NÔNG SẢN): Chi phí và tiến độ trong Báo giá này CHƯA BAO GỒM chi phí, thời gian gửi mẫu thử nghiệm tại phòng lab độc lập ISO/IEC 17025.",
        )
    return notes


def calculate_quotation(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_cfg: SessionPricingConfig,
    *,
    principal: AuthPrincipal,
    exchange_rate: ExchangeRateInfo | None = None,
    pricing_data: dict[str, Any] | None = None,
    db: DualDatabaseAdapter | None = None,
    session_id: str = "DEMO",
) -> QuotationProposal:
    """Calculate flexible 1-N org-aware packages (Solo / Cert-only / Mixed / Joint-Venture) + RBAC cap."""
    base_catalog = pricing_data if pricing_data is not None else load_effective_pricing_catalog(db=db)
    fx = resolve_quotation_fx(pricing_cfg, exchange_rate, allow_network=False)

    eff_cfg = pricing_cfg.model_copy(deep=True)
    eff_cfg.exchange_rate_vnd_per_usd = fx.sell
    if not _nfc(eff_cfg.provider_org_code) or (eff_cfg.provider_org_code == "ISOCERT" and _nfc(getattr(profile, "provider_org_code", "")) not in ("", "ISOCERT")):
        eff_cfg.provider_org_code = _nfc(getattr(profile, "provider_org_code", "ISOCERT")).upper() or "ISOCERT"
        eff_cfg.provider_org_name = _nfc(getattr(profile, "provider_org_name", ""))
    if not eff_cfg.is_joint_venture and getattr(profile, "is_joint_venture", False):
        eff_cfg.is_joint_venture = True
        eff_cfg.partner_org_code = _nfc(getattr(profile, "partner_org_code", "")).upper()
        eff_cfg.partner_org_name = _nfc(getattr(profile, "partner_org_name", ""))
    if not eff_cfg.selected_package_codes and getattr(profile, "selected_package_codes", None):
        eff_cfg.selected_package_codes = list(profile.selected_package_codes)

    org_ctx = _resolve_org_pricing_context(db, eff_cfg, base_catalog)
    catalog = org_ctx["catalog"]
    effective_acts: list[str] = org_ctx["enabled_activities"]
    effective_acts_set = set(effective_acts)
    packages: list[dict[str, Any]] = org_ctx["packages"]
    org_attr: dict[str, str] = org_ctx["org_attribution"]
    is_jv: bool = org_ctx["is_joint_venture"]

    if eff_cfg.include_iaf_mark is None:
        eff_cfg.include_iaf_mark = bool(profile.include_iaf_mark) if ("CERTIFICATION" in effective_acts_set) else False
    elif "CERTIFICATION" not in effective_acts_set:
        eff_cfg.include_iaf_mark = False
    if eff_cfg.include_layout_consulting is None:
        eff_cfg.include_layout_consulting = bool(profile.include_layout_consulting)
    if eff_cfg.layout_facility_count is None:
        eff_cfg.layout_facility_count = max(1, int(profile.layout_facility_count or 1))
    if eff_cfg.awareness_cert_trainees is None:
        eff_cfg.awareness_cert_trainees = int(profile.awareness_cert_trainees or 0)
    if eff_cfg.internal_audit_cert_trainees is None:
        eff_cfg.internal_audit_cert_trainees = int(profile.internal_audit_cert_trainees or 0)
    if "tccs_product_count" not in pricing_cfg.model_fields_set and eff_cfg.tccs_product_count == 0:
        eff_cfg.tccs_product_count = int(getattr(profile, "tccs_product_count", 0) or 0)
    if "conformity_product_groups" not in pricing_cfg.model_fields_set and eff_cfg.conformity_product_groups == 0:
        eff_cfg.conformity_product_groups = int(getattr(profile, "conformity_product_groups", 0) or 0)
    if "ocop_product_count" not in pricing_cfg.model_fields_set and eff_cfg.ocop_product_count == 0:
        eff_cfg.ocop_product_count = int(getattr(profile, "ocop_product_count", 0) or 0)

    tier = analysis.scale.scale_tier
    stds = list(analysis.recommended_standards or profile.requested_standards or ["ISO 9001:2015"])
    std_count = max(1, len(stds))
    effective_sites = max(1, int(eff_cfg.audit_sites_count_override or profile.audit_sites_count or 1))

    dynamic_options: list[dict[str, Any]] = []
    priced_pairs: list[tuple[list[QuotationLineItem], QuotationOptionTotals]] = []
    for idx, pkg in enumerate(packages):
        mode = DeploymentOption.OPTION_1_INTENSIVE if idx == 0 else DeploymentOption.OPTION_2_BASIC
        p_items, p_totals = calculate_option_pricing(
            pricing_data=catalog,
            scale_tier=tier,
            option_mode=mode,
            selected_standards=stds,
            standards_count=std_count,
            pricing_config=eff_cfg,
            business_scope=profile.business_scope,
            audit_sites_count=effective_sites,
            enabled_activities=effective_acts_set,
            package_def=pkg,
            org_attribution=org_attr,
        )
        priced_pairs.append((p_items, p_totals))
        dynamic_options.append({
            "package_code": pkg.get("package_code", f"PKG_{idx + 1}"),
            "label_vi": p_totals.option_name,
            "description_vi": pkg.get("description_vi", ""),
            "included_activities": list(pkg.get("included_activities") or effective_acts),
            "pricing_mode": pkg.get("pricing_mode", ""),
            "steps_count": int(pkg.get("steps_count") or 6),
            "items": [it.model_dump() for it in p_items],
            "totals": p_totals.model_dump(),
        })

    opt1_items, opt1_totals = priced_pairs[0] if priced_pairs else ([], QuotationOptionTotals())
    opt2_items, opt2_totals = priced_pairs[1] if len(priced_pairs) >= 2 else ([], QuotationOptionTotals())

    policy = evaluate_discount_policy(principal, eff_cfg.discount_pct)
    vat_rate_pct = _resolve_effective_vat_percent(catalog, eff_cfg)
    validity_days = int(catalog.get("quotation_validity_days", 30))
    disp_mode = eff_cfg.currency_mode or "VND"

    if "CERTIFICATION" in effective_acts_set:
        surv_amt = opt1_totals.surveillance_year2_vnd or opt2_totals.surveillance_year2_vnd
        surv_disp = format_currency_display(surv_amt, currency_mode=disp_mode, vnd_per_usd=fx.sell) if surv_amt > 0 else "Không áp dụng (0 VND)"
    else:
        surv_disp = "Không áp dụng (Tổ chức chỉ Tư vấn / Đào tạo)"

    payment_terms = _tailored_payment_terms(
        catalog, effective_acts_set, is_jv, org_ctx["provider_org_name"], org_ctx["partner_org_name"]
    )
    md_txt = f"{opt1_totals.total_mandays:g}" if disp_mode == "USD" else format_vi_mandays(opt1_totals.total_mandays)
    if "TRAINING" in effective_acts_set and "CERTIFICATION" in effective_acts_set:
        mandays_note = _nfc(f"{opt1_totals.option_name}: {md_txt} mandays đào tạo | {std_count} tiêu chuẩn ({analysis.scale.scale_label_vi})")
    elif "CERTIFICATION" in effective_acts_set:
        mandays_note = _nfc(f"Chứng nhận độc lập: {std_count} tiêu chuẩn — {analysis.scale.scale_label_vi}")
    else:
        mandays_note = _nfc(f"Tư vấn & Đào tạo ({org_ctx['provider_org_name']}): {md_txt} mandays — {analysis.scale.scale_label_vi}")

    assumptions = [
        _nfc(f"Phân hạng áp dụng: {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis})."),
        _nfc(f"Tỷ giá quy đổi: {format_vnd(fx.sell)} / USD ({fx.source})."),
    ]
    if analysis.requires_product_testing and analysis.testing_alert_vi:
        assumptions.append(analysis.testing_alert_vi)

    special_notes = _build_tailored_special_notes(
        catalog=catalog, eff_cfg=eff_cfg, effective_acts=effective_acts_set,
        effective_sites=effective_sites, analysis=analysis,
        is_jv=is_jv, primary_name=org_ctx["provider_org_name"], partner_name=org_ctx["partner_org_name"],
    )
    jv_split = (
        _compute_joint_venture_split(
            opt1_items, opt1_totals, vat_rate_pct, eff_cfg.include_vat,
            org_ctx["provider_org_code"], org_ctx["provider_org_name"],
            org_ctx["partner_org_code"], org_ctx["partner_org_name"],
        )
        if (is_jv and opt1_items)
        else {}
    )

    now = datetime.now()
    return QuotationProposal(
        currency_mode=disp_mode,
        exchange_rate_sell=fx.sell,
        exchange_rate_source=fx.source,
        option_1_items=opt1_items,
        option_2_items=opt2_items,
        option_1_totals=opt1_totals,
        option_2_totals=opt2_totals,
        discount_policy=policy,
        assumptions_vi=assumptions,
        quotation_code=f"BG-{org_ctx['provider_org_code'][:6]}-{now.strftime('%Y')}-{str(session_id or 'DEMO')[:6].upper()}",
        issue_date=now.strftime("%d/%m/%Y"),
        validity_days=validity_days,
        vat_rate_percent=int(round(vat_rate_pct)),
        surveillance_year2_display=surv_disp,
        surveillance_year3_display=surv_disp,
        estimated_mandays_note=mandays_note,
        payment_terms=payment_terms,
        special_notes=special_notes,
        uses_placeholder_pricing=bool(catalog.get("use_placeholder_numbers", False)),
        provider_org_code=org_ctx["provider_org_code"],
        provider_org_name=org_ctx["provider_org_name"],
        enabled_activities=effective_acts,
        is_joint_venture=is_jv,
        partner_org_code=org_ctx["partner_org_code"],
        partner_org_name=org_ctx["partner_org_name"],
        dynamic_options=dynamic_options,
        joint_venture_split=jv_split,
    )
