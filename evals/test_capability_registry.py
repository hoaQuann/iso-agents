"""Comprehensive tests for Multi-Org Capability Registry, ISSQ Importer, FTS5 Search & RBAC API."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import unicodedata

from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from src.core.user_auth import (
    AuthPrincipal,
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    normalize_permissions_for_role,
)
from src.crm.capability_service import (
    CAPABILITY_FTS_TABLE,
    CAPABILITY_FTS_TABLE_MAPPING,
    CAPABILITY_ITEMS_FTS_ALIAS,
    CapabilityCertificateCreate,
    CapabilityCertificateDriveLinkUpdate,
    CapabilityCertificateUpdate,
    CapabilityItemCreate,
    CapabilityRegistryService,
    CapabilitySearchQuery,
    ProviderOrgCreate,
    ProviderOrgUpdate,
    ascii_fold,
    compute_certificate_validity_status,
    ensure_registry_ready,
    normalize_nfc,
    normalize_standard_code,
    parse_date_iso,
    sanitize_fts5_query,
    sync_capability_fts,
    validate_safe_url,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------


def _mk_principal(
    user_id: str,
    username: str,
    role: str = "member",
    overrides: dict[str, Any] | None = None,
) -> AuthPrincipal:
    return AuthPrincipal(
        user_id=user_id,
        username=username,
        display_name=username,
        role="admin" if role == "admin" else "member",
        telegram_user_id="",
        owner_keys=frozenset({user_id, f"usr:{username}"}),
        primary_owner_id=f"usr:{username}",
        permissions=normalize_permissions_for_role(role, overrides),
    )


def _setup_registry_db(tmp_path: Path, name: str = "cap_registry.db") -> tuple[DualDatabaseAdapter, CapabilityRegistryService]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / name)
    ensure_registry_ready(db)
    return db, CapabilityRegistryService(db)


def _nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def _extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return list(payload["items"])
    if isinstance(payload, list):
        return list(payload)
    raise AssertionError(f"Unexpected list response shape: {payload!r}")


def _build_synthetic_20_sheet_issq_workbook(dest: Path, *, ref_day: date | None = None) -> Path:
    """Build a realistic 20-sheet ISSQ workbook covering all 7 groups, 4 validity states, and NFD text."""
    today = ref_day or date.today()
    d_active = (today + timedelta(days=365)).strftime("%d/%m/%Y")
    d_expiring = (today + timedelta(days=30)).strftime("%d/%m/%Y")
    d_expired = (today - timedelta(days=10)).strftime("%d/%m/%Y")
    d_signed = (today - timedelta(days=400)).strftime("%d/%m/%Y")

    wb = Workbook()
    ws_grp = wb.active
    ws_grp.title = "Mã nhóm năng lực"
    ws_grp.append(["Mã nhóm", "Tên nhóm năng lực", "Nhóm hoạt động"])
    for code, name_vi, act in [
        ("CN", "Chứng nhận phù hợp", "CERTIFICATION"),
        ("CNPH", "Chứng nhận phù hợp (CNPH)", "CERTIFICATION"),
        ("TN", "Thử nghiệm", "TESTING"),
        ("GĐ", "Giám định", "TESTING"),
        ("KĐ", "Kiểm định", "TESTING"),
        ("ĐT", "Tư vấn, đào tạo", "TRAINING"),
        ("TV", "Tư vấn", "CONSULTING"),
    ]:
        ws_grp.append([code, _nfd(name_vi), act])

    ws_tn = wb.create_sheet("Tên năng lực")
    ws_tn.append(["Mã nhóm", "Mã tên", "Tên năng lực"])
    for gcode, scode, sname in [
        ("CN", "CNSP", "Chứng nhận sản phẩm"),
        ("CNPH", "CNPH", "Chứng nhận phù hợp hệ thống"),
        ("TN", "TNTB", "Thử nghiệm thủy sản và môi trường"),
        ("GĐ", "GĐHH", "Giám định hàng hóa xuất nhập khẩu"),
        ("KĐ", "KĐKT", "Kiểm định thiết bị kỹ thuật"),
        ("ĐT", "ĐTTV", "Đào tạo tiêu chuẩn quản lý"),
        ("TV", "TVQL", "Tư vấn hệ thống quản lý chất lượng"),
    ]:
        ws_tn.append([gcode, scode, _nfd(sname)])

    cert_specs = [
        ("1821/QĐ-BKHCN", "Quyết định", d_signed, "5", d_active, "ĐK-1821", "Nghị định 107/2016/NĐ-CP", "01/07/2016", "https://drive.google.com/file/d/issq-cn-1821/view", "drv-cn-1821"),
        ("45/GCN-CNPH", "Giấy chứng nhận", d_signed, "5", d_active, "ĐK-45", "Thông tư 28/2012/TT-BKHCN", "12/12/2012", "https://drive.google.com/file/d/issq-cnph-45/view", "drv-cnph-45"),
        ("VILAS-999", "Quyết định công nhận", d_signed, "3", d_active, d_active, "ISO/IEC 17025:2017", "01/01/2018", "https://drive.google.com/file/d/issq-tn-vilas/view", "drv-tn-vilas"),
        ("3623/QĐ-GĐ", "Quyết định", d_signed, "3", d_expiring, "ĐK-3623", "Nghị định 105/2016/NĐ-CP", "01/07/2016", "https://drive.google.com/file/d/issq-gd-3623/view", "drv-gd-3623"),
        ("1238/QĐ-KĐ", "Quyết định", d_signed, "2", d_expired, "ĐK-1238", "Thông tư 36/2019/TT-BLĐTBXH", "30/12/2019", "https://drive.google.com/file/d/issq-kd-1238/view", "drv-kd-1238"),
        ("01/GCN-ĐT", "Giấy chứng nhận", d_signed, "5", d_active, "ĐK-DT01", "Nghị định 107/2016/NĐ-CP", "01/07/2016", "https://drive.google.com/file/d/issq-dt-01/view", "drv-dt-01"),
        ("01/GCN-TV", "Thông báo", d_signed, "Vĩnh viễn", "Vĩnh viễn", "ĐK-TV01", "Luật Tiêu chuẩn và Quy chuẩn", "29/06/2006", "https://drive.google.com/file/d/issq-tv-01/view", "drv-tv-01"),
        ("1026/QĐ-BKHCN", "Quyết định", d_signed, "5", d_active, "ĐK-1026", "", "", "https://drive.google.com/file/d/issq-cn-1026/view", "drv-cn-1026"),
        ("1999/QĐ-BKHCN", "Quyết định", d_signed, "5", d_active, "ĐK-1999", "", "", "", ""),
        ("1461/QĐ-BKHCN", "Quyết định", d_signed, "5", d_active, "ĐK-1461", "", "", "", ""),
        ("2576/VILAS", "Quyết định", d_signed, "3", d_active, "ĐK-2576", "", "", "", ""),
        ("2989/VILAS", "Quyết định", d_signed, "3", d_expiring, "ĐK-2989", "", "", "", ""),
        ("99/GCN-CNPH", "Giấy chứng nhận", d_signed, "5", d_active, "ĐK-99", "", "", "", ""),
    ]

    ws_vb = wb.create_sheet("VB đi kèm")
    ws_vb.append([
        "Số QĐ/GCN",
        "Loại VB",
        "Ngày ký",
        "Thời hạn (năm)",
        "Ngày hết hạn",
        "Số đăng ký",
        "VB đi kèm",
        "Ngày ký VB",
        "Cơ quan ban hành",
        "drive_file_id",
        "drive_web_link",
    ])
    for r_idx, spec in enumerate(cert_specs, start=2):
        cno, dtype, sdate, yrs, edate, reg, ldoc, ldate, pdf_url, drv_id = spec
        c_cert = ws_vb.cell(row=r_idx, column=1, value=_nfd(cno))
        if pdf_url:
            c_cert.hyperlink = pdf_url
        ws_vb.cell(row=r_idx, column=2, value=_nfd(dtype))
        ws_vb.cell(row=r_idx, column=3, value=sdate)
        ws_vb.cell(row=r_idx, column=4, value=_nfd(yrs))
        ws_vb.cell(row=r_idx, column=5, value=_nfd(edate))
        ws_vb.cell(row=r_idx, column=6, value=reg)
        c_ref = ws_vb.cell(row=r_idx, column=7, value=_nfd(ldoc))
        if ldoc:
            c_ref.hyperlink = "https://thuvienphapluat.vn/van-ban/phap-luat"
        ws_vb.cell(row=r_idx, column=8, value=ldate)
        ws_vb.cell(row=r_idx, column=9, value=_nfd("Bộ Khoa học và Công nghệ"))
        ws_vb.cell(row=r_idx, column=10, value=drv_id)
        ws_vb.cell(row=r_idx, column=11, value=pdf_url)

    scope_headers = ["Số QĐ/GCN", "Mã tên", "Tên năng lực cụ thể", "Phép thử", "Tiêu chuẩn/QCVN", "IAF/EA", "Mã HS"]
    primary_sheet_rows = {
        "CN_1821": [
            ("1821/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận sản phẩm thủy sản tôm đông lạnh"), _nfd("Chỉ tiêu kim loại nặng Chì (Pb)"), "QCVN 8-2:2011/BYT", "IAF 03", "HS 0306"),
            ("1821/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận nước thải công nghiệp quan trắc"), _nfd("Xác định pH và COD theo TCVN 6909:2001"), "TCVN 6909:2001", "IAF 03", "HS 2201"),
        ],
        "CNPH_45": [
            ("45/GCN-CNPH", "CNPH", _nfd("Chứng nhận hệ thống quản lý an toàn thực phẩm"), _nfd("Đánh giá HACCP và ISO 22000"), "ISO/IEC 17021-1:2015", "IAF 03", "HS 0306"),
        ],
        "TN_VILAS": [
            ("VILAS-999", "TNTB", _nfd("Thử nghiệm chỉ tiêu hóa lý thủy sản xuất khẩu"), _nfd("Phân tích hàm lượng thủy ngân và chì"), "ISO/IEC 17025:2017", "IAF 03", "HS 0306"),
            ("VILAS-999", "TNTB", _nfd("Thử nghiệm vi sinh thực phẩm chế biến"), _nfd("Định lượng vi sinh vật theo TCVN 6909:2001"), "TCVN 6909:2001", "IAF 03", "HS 1605"),
        ],
        "GĐ_3623": [
            ("3623/QĐ-GĐ", "GĐHH", _nfd("Giám định lô hàng thủy sản đông lạnh xuất khẩu"), _nfd("Kiểm tra cảm quan và khối lượng"), "QCVN 8-2:2011/BYT", "IAF 03", "HS 0306"),
        ],
        "KĐ_1238": [
            ("1238/QĐ-KĐ", "KĐKT", _nfd("Kiểm định thiết bị nâng hạ an toàn lao động"), _nfd("Thử tải tĩnh và động"), "QCVN 07:2012/BLĐTBXH", "IAF 18", "HS 8426"),
        ],
        "ĐT_01": [
            ("01/GCN-ĐT", "ĐTTV", _nfd("Đào tạo chuyên gia đánh giá nội bộ phòng thử nghiệm"), _nfd("Hướng dẫn áp dụng ISO/IEC 17025:2017"), "ISO/IEC 17025:2017", "IAF 37", ""),
        ],
        "TV_01": [
            ("01/GCN-TV", "TVQL", _nfd("Tư vấn xây dựng hệ thống quản lý chất lượng"), _nfd("Tư vấn tiêu chuẩn TCVN 6909:2001"), "TCVN 6909:2001", "IAF 35", ""),
        ],
    }

    ws_agg = wb.create_sheet("Năng lực tổng hợp")
    ws_agg.append(scope_headers)
    for rows in primary_sheet_rows.values():
        for row in rows:
            ws_agg.append(list(row))

    ws_quick = wb.create_sheet("DS nhanh cần tìm năng lực")
    ws_quick.append(["Từ khóa tìm nhanh", "Nhóm"])
    ws_quick.append([_nfd("Thủy sản chì QCVN 8-2"), "TN"])

    ws_scratch = wb.create_sheet("Trang tính22")
    ws_scratch.append(["Ghi chú tạm"])
    ws_scratch.append(["Nháp nội bộ"])

    for sheet_name, rows in primary_sheet_rows.items():
        ws = wb.create_sheet(sheet_name)
        ws.append(scope_headers)
        for row in rows:
            ws.append(list(row))

    extra_detail_sheets = {
        "CN_1026": ("1026/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận thép cốt bê tông"), _nfd("Thử kéo uốn thép"), "TCVN 1651-2:2018", "IAF 17", "HS 7214"),
        "CN_1999": ("1999/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận xi măng poóc lăng"), _nfd("Độ bền nén 28 ngày"), "TCVN 2682:2020", "IAF 16", "HS 2523"),
        "CN_1461": ("1461/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận vật liệu xây dựng không nung"), _nfd("Cường độ chịu nén"), "TCVN 6477:2016", "IAF 16", "HS 6810"),
        "TN_2576": ("2576/VILAS", "TNTB", _nfd("Thử nghiệm nước sinh hoạt đô thị"), _nfd("Hàm lượng Asen và Chì"), "QCVN 01-1:2018/BYT", "IAF 03", "HS 2201"),
        "TN_2989": ("2989/VILAS", "TNTB", _nfd("Thử nghiệm đồ chơi trẻ em an toàn"), _nfd("Thôi nhiễm kim loại nặng"), "QCVN 3:2019/BKHCN", "IAF 23", "HS 9503"),
        "CNPH_99": ("99/GCN-CNPH", "CNPH", _nfd("Chứng nhận hợp chuẩn bao bì thực phẩm"), _nfd("Thử thôi nhiễm tổng"), "QCVN 12-1:2011/BYT", "IAF 14", "HS 3923"),
        "CN_4010": ("1821/QĐ-BKHCN", "CNSP", _nfd("Chứng nhận sản phẩm chế biến thủy sản"), _nfd("Kiểm tra dư lượng kháng sinh"), "QCVN 8-2:2011/BYT", "IAF 03", "HS 0306"),
    }
    for sheet_name, row in extra_detail_sheets.items():
        ws = wb.create_sheet(sheet_name)
        ws.append(scope_headers)
        ws.append(list(row))

    assert len(wb.sheetnames) == 20, f"Expected 20 sheets, got {len(wb.sheetnames)}: {wb.sheetnames}"
    wb.save(dest)
    return dest


def _build_malformed_and_duplicate_workbooks(tmp_path: Path) -> tuple[Path, Path]:
    """Create malformed (missing required column) and duplicate-cert workbooks for --dry-run tests."""
    missing_col_path = tmp_path / "malformed_missing_col.xlsx"
    wb1 = Workbook()
    ws1 = wb1.active
    ws1.title = "VB đi kèm"
    ws1.append(["Loại VB", "Ngày hết hạn", "Ghi chú"])
    ws1.append(["Giấy chứng nhận", "31/12/2028", "Thiếu cột Số QĐ/GCN"])
    ws_agg1 = wb1.create_sheet("Năng lực tổng hợp")
    ws_agg1.append(["Mã tên", "Phép thử"])
    ws_agg1.append(["CNSP", "Thiếu cột tên năng lực"])
    wb1.save(missing_col_path)

    dup_cert_path = tmp_path / "malformed_duplicate_cert.xlsx"
    wb2 = Workbook()
    ws2 = wb2.active
    ws2.title = "VB đi kèm"
    ws2.append(["Số QĐ/GCN", "Loại VB", "Ngày ký", "Thời hạn (năm)", "Ngày hết hạn", "Số đăng ký", "VB đi kèm", "Ngày ký VB"])
    ws2.append(["DUP-001/QĐ", "Quyết định", "01/01/2025", "5", "01/01/2030", "ĐK-1", "", ""])
    ws2.append(["DUP-001/QĐ", "Quyết định", "01/01/2025", "5", "01/01/2030", "ĐK-1", "", ""])
    ws_agg2 = wb2.create_sheet("Năng lực tổng hợp")
    ws_agg2.append(["Số QĐ/GCN", "Mã tên", "Tên năng lực cụ thể", "Phép thử", "Tiêu chuẩn/QCVN"])
    ws_agg2.append(["DUP-001/QĐ", "CNSP", "Thép xây dựng", "Kéo đứt", "TCVN 1651-2:2018"])
    wb2.save(dup_cert_path)
    return missing_col_path, dup_cert_path


def _seed_search_benchmark_dataset(db: DualDatabaseAdapter, svc: CapabilityRegistryService, admin: AuthPrincipal) -> dict[str, str]:
    """Seed multi-org certificates & scopes covering all 4 validity states, NFD text, and special chars."""
    today = date.today()
    svc.create_or_update_organization(
        admin,
        ProviderOrgCreate(org_code="QUATEST3", org_name="Trung tâm Kỹ thuật 3", org_type="TESTING_LAB", priority_rank=20),
    )

    c_active = svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="1821/QĐ-BKHCN",
            doc_type="Quyết định",
            expiry_date=(today + timedelta(days=365)).isoformat(),
            drive_file_id="drv-active-1821",
            drive_web_link="https://drive.google.com/file/d/drv-active-1821/view",
            attachment_pdf_url="https://drive.google.com/file/d/drv-active-1821/view",
        ),
    )
    c_expiring = svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="3623/QĐ-GĐ",
            doc_type="Quyết định",
            expiry_date=(today + timedelta(days=30)).isoformat(),
            drive_file_id="drv-exp-3623",
            drive_web_link="https://drive.google.com/file/d/drv-exp-3623/view",
        ),
    )
    c_expired = svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="1238/QĐ-KĐ",
            doc_type="Quyết định",
            expiry_date=(today - timedelta(days=10)).isoformat(),
        ),
    )
    c_perpetual = svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="01/GCN-TV",
            doc_type="Thông báo",
            is_perpetual=True,
        ),
    )
    c_draft = svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="DRAFT-999/GCN",
            doc_type="Giấy chứng nhận",
            expiry_date=(today + timedelta(days=200)).isoformat(),
            publish_status="DRAFT",
        ),
    )

    items = [
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_active.cert_id,
            group_code="TN",
            subtype_code="TNTB",
            capability_name_vi=_nfd("Thử nghiệm thủy sản và hải sản đông lạnh"),
            test_method_vi=_nfd("Xác định hàm lượng chì (Pb) và thủy ngân"),
            standard_code="QCVN 8-2:2011/BYT",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_active.cert_id,
            group_code="CN",
            subtype_code="CNSP",
            capability_name_vi=_nfd("Chứng nhận phù hợp phòng thử nghiệm"),
            test_method_vi=_nfd("Đánh giá năng lực hiệu chuẩn"),
            standard_code="ISO/IEC 17025:2017",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_expiring.cert_id,
            group_code="GĐ",
            subtype_code="GĐHH",
            capability_name_vi=_nfd("Giám định chất lượng nước và môi trường"),
            test_method_vi=_nfd("Phân tích chỉ tiêu theo TCVN 6909:2001"),
            standard_code="TCVN 6909:2001",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 2201",
        ),
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_expired.cert_id,
            group_code="KĐ",
            subtype_code="KĐKT",
            capability_name_vi=_nfd("Kiểm định thiết bị nâng hết hạn"),
            test_method_vi="Thử tải tĩnh hết hạn",
            standard_code="QCVN 07:2012/BLĐTBXH",
            iaf_ea_code="IAF 18",
            hs_code_hint="HS 8426",
        ),
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_perpetual.cert_id,
            group_code="TV",
            subtype_code="TVQL",
            capability_name_vi=_nfd("Tư vấn hệ thống quản lý thủy sản vĩnh viễn"),
            test_method_vi="Tư vấn triển khai IAF 03",
            standard_code="ISO 9001:2015",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=c_draft.cert_id,
            group_code="CNPH",
            subtype_code="CNPH",
            capability_name_vi="Năng lực nội bộ nháp chưa công bố",
            test_method_vi="Phép thử nội bộ nháp",
            standard_code="TCVN 6909:2001",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
    ]
    for it in items:
        svc.upsert_capability_item(admin, it)

    for idx in range(54):
        svc.upsert_capability_item(
            admin,
            CapabilityItemCreate(
                org_code="QUATEST3" if idx % 2 else "ISOCERT",
                group_code="CN",
                subtype_code="CNSP",
                capability_name_vi=f"Chứng nhận sản phẩm công nghiệp mẫu số {idx}",
                test_method_vi=f"Phép thử cơ lý mã {idx}",
                standard_code=f"TCVN {7000 + idx}:2020",
                iaf_ea_code="IAF 17",
                hs_code_hint="HS 7214",
            ),
        )
    sync_capability_fts(db)
    return {
        "active": c_active.cert_id,
        "expiring": c_expiring.cert_id,
        "expired": c_expired.cert_id,
        "perpetual": c_perpetual.cert_id,
        "draft": c_draft.cert_id,
    }


# ---------------------------------------------------------------------------
# 1. Service, Normalization, Validity & FTS5 Tests (no external agent deps)
# ---------------------------------------------------------------------------


def test_service_helpers_groups_and_fts_mapping(tmp_path: Path) -> None:
    db, svc = _setup_registry_db(tmp_path)
    assert CAPABILITY_FTS_TABLE == "capability_scopes_fts"
    assert CAPABILITY_ITEMS_FTS_ALIAS == "capability_items_fts"
    assert CAPABILITY_FTS_TABLE_MAPPING["capability_items_fts"] == "capability_scopes_fts"

    groups = svc.list_capability_groups()
    group_codes = {g.group_code for g in groups}
    assert {"CN", "CNPH", "TN", "GĐ", "KĐ", "ĐT", "TV", "HG"}.issubset(group_codes)

    assert normalize_nfc(_nfd("TCVN 6909:2001 Thủy sản")) == "TCVN 6909:2001 Thủy sản"
    assert ascii_fold("Giám định ĐT 6909") == "giam dinh dt 6909"
    assert normalize_standard_code("QCVN 8-2:2011/BYT") == "QCVN822011BYT"
    assert parse_date_iso("24/04/2027") == "2027-04-24"
    assert sanitize_fts5_query("QCVN 8-2:2011/BYT") == '"QCVN" AND "8" AND "2" AND "2011" AND "BYT"'
    assert validate_safe_url("https://drive.google.com/file/d/abc/view").startswith("https://")
    with pytest.raises(ValueError):
        validate_safe_url("javascript:alert(1)")
    with pytest.raises(ValueError):
        validate_safe_url("data:text/html,<script>alert(1)</script>")


def test_service_certificate_validity_and_expiring_soon_60_days(tmp_path: Path) -> None:
    today = date.today()
    assert compute_certificate_validity_status((today + timedelta(days=61)).isoformat(), today=today) == ("ACTIVE", 61)
    assert compute_certificate_validity_status((today + timedelta(days=60)).isoformat(), today=today) == ("EXPIRING_SOON", 60)
    assert compute_certificate_validity_status((today + timedelta(days=30)).isoformat(), today=today) == ("EXPIRING_SOON", 30)
    assert compute_certificate_validity_status((today + timedelta(days=0)).isoformat(), today=today) == ("EXPIRING_SOON", 0)
    assert compute_certificate_validity_status((today - timedelta(days=1)).isoformat(), today=today) == ("EXPIRED", -1)
    assert compute_certificate_validity_status((today - timedelta(days=10)).isoformat(), is_perpetual=True, today=today) == ("ACTIVE", None)
    assert compute_certificate_validity_status((today + timedelta(days=120)).isoformat(), explicit_status="SUSPENDED", today=today) == ("SUSPENDED", 120)

    db, svc = _setup_registry_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal("usr:sales_1", "sales_1", "member", {"can_use_sales": True, "can_use_delivery": False})
    cert_ids = _seed_search_benchmark_dataset(db, svc, admin)

    all_certs = svc.list_certificates(admin, org_code="ISSQ")
    by_id = {c.cert_id: c for c in all_certs}
    assert by_id[cert_ids["active"]].validity_status == "ACTIVE"
    assert by_id[cert_ids["expiring"]].validity_status == "EXPIRING_SOON"
    assert by_id[cert_ids["expiring"]].days_until_expiry == 30
    assert by_id[cert_ids["expired"]].validity_status == "EXPIRED"
    assert by_id[cert_ids["perpetual"]].validity_status == "ACTIVE"
    assert by_id[cert_ids["perpetual"]].is_perpetual is True

    active_only = svc.list_certificates(admin, org_code="ISSQ", only_active=True)
    active_ids = {c.cert_id for c in active_only}
    assert cert_ids["active"] in active_ids
    assert cert_ids["expiring"] in active_ids
    assert cert_ids["perpetual"] in active_ids
    assert cert_ids["expired"] not in active_ids

    expiring = svc.list_expiring_certificates(sales, within_days=60, org_code="ISSQ")
    assert [c.cert_id for c in expiring] == [cert_ids["expiring"]]

    # Sales cannot see DRAFT cert; Admin can
    sales_ids = {c.cert_id for c in svc.list_certificates(sales, org_code="ISSQ")}
    assert cert_ids["draft"] not in sales_ids
    with pytest.raises(PermissionError):
        svc.get_certificate(sales, cert_ids["draft"])

    # Update expiry moves EXPIRING_SOON -> ACTIVE dynamically
    updated = svc.update_certificate(
        admin,
        cert_ids["expiring"],
        CapabilityCertificateUpdate(expiry_date=(today + timedelta(days=120)).isoformat()),
    )
    assert updated.validity_status == "ACTIVE"
    assert svc.list_expiring_certificates(admin, within_days=60, org_code="ISSQ") == []


def test_service_fts5_search_performance_and_special_chars(tmp_path: Path) -> None:
    db, svc = _setup_registry_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal("usr:sales_1", "sales_1", "member", {"can_use_sales": True, "can_use_delivery": False})
    _seed_search_benchmark_dataset(db, svc, admin)

    # Warm-up SQLite page cache & FTS5 index
    warm = svc.search_capabilities(sales, CapabilitySearchQuery(query="thủy sản"))
    assert warm.total >= 1

    queries = [
        ("diacritics", CapabilitySearchQuery(query="thủy sản chì")),
        ("ascii_no_diacritics", CapabilitySearchQuery(product_or_domain="thuy san", test_parameter="chi")),
        ("qcvn_special", CapabilitySearchQuery(query="QCVN 8-2:2011/BYT")),
        ("iso_iec_special", CapabilitySearchQuery(query="ISO/IEC 17025")),
        ("tcvn_6909", CapabilitySearchQuery(query="TCVN 6909:2001")),
        ("iaf_03", CapabilitySearchQuery(iaf_code="IAF 03", only_active=True)),
        ("hs_0306", CapabilitySearchQuery(hs_code="HS 0306", only_active=True)),
        (
            "combined_filters",
            CapabilitySearchQuery(
                org_code="ISSQ",
                group_code="TN",
                standard_code="QCVN 8-2:2011/BYT",
                test_parameter="chì",
                only_active=True,
            ),
        ),
    ]
    for label, q in queries:
        t0 = time.perf_counter()
        res = svc.search_capabilities(sales, q)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        assert res.total >= 1, f"Query {label!r} returned 0 hits"
        assert res.elapsed_ms < 50.0, f"Query {label!r} service elapsed_ms={res.elapsed_ms} >= 50ms"
        assert wall_ms < 50.0, f"Query {label!r} wall_ms={wall_ms:.2f} >= 50ms"
        assert all(hit.validity_status != "EXPIRED" for hit in res.items)
        assert all(hit.publish_status == "PUBLISHED" for hit in res.items)

    # only_active=False surfaces EXPIRED item; only_active=True hides it
    expired_hidden = svc.search_capabilities(sales, CapabilitySearchQuery(query="QCVN 07:2012/BLĐTBXH", only_active=True))
    expired_shown = svc.search_capabilities(sales, CapabilitySearchQuery(query="QCVN 07:2012/BLĐTBXH", only_active=False))
    assert expired_hidden.total == 0
    assert expired_shown.total == 1 and expired_shown.items[0].validity_status == "EXPIRED"

    # Fail-closed when principal is None
    with pytest.raises(PermissionError):
        svc.search_capabilities(None, CapabilitySearchQuery(query="thủy sản"))


def test_service_drive_link_attachment_and_org_crud_rbac(tmp_path: Path) -> None:
    db, svc = _setup_registry_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    expert = _mk_principal("usr:exp_1", "exp_1", "member", {"can_use_sales": False, "can_use_delivery": True})
    sales = _mk_principal("usr:sales_1", "sales_1", "member", {"can_use_sales": True, "can_use_delivery": False})
    cert_ids = _seed_search_benchmark_dataset(db, svc, admin)

    # Expert can attach Drive link; Sales cannot
    with pytest.raises(PermissionError):
        svc.attach_drive_link(
            sales,
            cert_ids["active"],
            CapabilityCertificateDriveLinkUpdate(
                drive_file_id="drv-x",
                drive_web_link="https://drive.google.com/file/d/drv-x/view",
            ),
        )

    attached = svc.attach_drive_link(
        expert,
        cert_ids["active"],
        CapabilityCertificateDriveLinkUpdate(
            drive_file_id="drv-new-99",
            drive_web_link="https://drive.google.com/file/d/drv-new-99/view",
            attachment_pdf_url="https://drive.google.com/uc?id=drv-new-99",
        ),
    )
    assert attached.drive_file_id == "drv-new-99"
    assert attached.drive_web_link == "https://drive.google.com/file/d/drv-new-99/view"
    assert attached.attachment_pdf_url == "https://drive.google.com/uc?id=drv-new-99"

    # Unsafe URLs rejected
    for unsafe in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>"):
        with pytest.raises(ValueError):
            svc.attach_drive_link(
                admin,
                cert_ids["active"],
                CapabilityCertificateDriveLinkUpdate(drive_web_link=unsafe),
            )

    # Legal ref idempotent upsert
    ref1 = svc.upsert_certificate_legal_ref(
        expert,
        cert_ids["active"],
        "Nghị định 107/2016/NĐ-CP",
        legal_signed_date="01/07/2016",
        legal_url="https://thuvienphapluat.vn/nd-107-2016",
    )
    ref2 = svc.upsert_certificate_legal_ref(
        expert,
        cert_ids["active"],
        "Nghị định 107/2016/NĐ-CP",
        legal_signed_date="01/07/2016",
        legal_url="https://thuvienphapluat.vn/nd-107-2016-updated",
    )
    assert ref1.ref_id == ref2.ref_id
    fetched = svc.get_certificate(sales, cert_ids["active"])
    assert fetched is not None and len(fetched.legal_refs) == 1
    assert fetched.legal_refs[0].legal_url.endswith("updated")

    # Org CRUD Admin-only
    with pytest.raises(PermissionError):
        svc.create_or_update_organization(expert, ProviderOrgCreate(org_code="NEWORG", org_name="Test Org"))
    org = svc.create_or_update_organization(admin, ProviderOrgCreate(org_code="NEWORG", org_name=_nfd("Tổ chức Mới")))
    assert org.org_name == "Tổ chức Mới"
    updated_org = svc.update_organization(admin, "NEWORG", ProviderOrgUpdate(is_active=False))
    assert updated_org.is_active is False
    assert svc.delete_organization(admin, "NEWORG", hard_delete=True) is True
    assert svc.get_organization("NEWORG") is None


# ---------------------------------------------------------------------------
# 2. ISSQ 20-Sheet Importer Tests (dry-run, commit, NFC, idempotency, CLI)
# ---------------------------------------------------------------------------


def test_importer_dry_run_malformed_and_duplicate_zero_writes(tmp_path: Path) -> None:
    from scripts.import_capability_excel import import_capability_excel

    missing_col_xlsx, dup_cert_xlsx = _build_malformed_and_duplicate_workbooks(tmp_path)

    # 2a. dry_run on untouched DB path performs ZERO writes (file not created/modified)
    untouched_db_path = tmp_path / "untouched_dry_run.db"
    report_missing = import_capability_excel(missing_col_xlsx, db_path=untouched_db_path, dry_run=True)
    assert report_missing.ok is False
    assert report_missing.dry_run is True
    assert any(iss.severity == "ERROR" for iss in report_missing.issues)
    assert not untouched_db_path.exists()

    # 2b. dry_run on duplicate cert_number with pre-initialized DB writes ZERO rows
    db, _ = _setup_registry_db(tmp_path, name="pre_init_dry.db")
    report_dup = import_capability_excel(dup_cert_xlsx, db=db, dry_run=True)
    assert report_dup.ok is False
    assert report_dup.dry_run is True
    assert any(iss.severity == "ERROR" for iss in report_dup.issues)
    assert int(db.fetchone("SELECT COUNT(*) FROM capability_certificates")[0]) == 0
    assert int(db.fetchone("SELECT COUNT(*) FROM capability_scopes")[0]) == 0
    assert int(db.fetchone("SELECT COUNT(*) FROM capability_certificate_legal_refs")[0]) == 0


def test_importer_20_sheet_commit_nfc_idempotency_and_cli(tmp_path: Path) -> None:
    from scripts.import_capability_excel import import_capability_excel

    xlsx_20 = _build_synthetic_20_sheet_issq_workbook(tmp_path / "issq_20_sheets.xlsx")
    db, svc = _setup_registry_db(tmp_path, name="issq_commit.db")
    admin = _mk_principal("adm-1", "admin", "admin")

    # Dry-run on valid 20-sheet workbook succeeds with 0 DB writes
    dry_ok = import_capability_excel(xlsx_20, db=db, org_code="ISSQ", dry_run=True)
    assert dry_ok.ok is True
    assert dry_ok.dry_run is True
    assert dry_ok.sheet_count == 20
    assert int(db.fetchone("SELECT COUNT(*) FROM capability_certificates")[0]) == 0

    # First commit
    res1 = import_capability_excel(xlsx_20, db=db, org_code="ISSQ", dry_run=False)
    assert res1.ok is True
    assert res1.dry_run is False
    assert res1.sheet_count == 20
    assert res1.certificates_imported >= 7
    assert res1.items_imported >= 7
    assert res1.legal_refs_imported >= 5

    def _snapshot_counts() -> dict[str, int]:
        return {
            "orgs": int(db.fetchone("SELECT COUNT(*) FROM provider_organizations")[0]),
            "certs": int(db.fetchone("SELECT COUNT(*) FROM capability_certificates")[0]),
            "refs": int(db.fetchone("SELECT COUNT(*) FROM capability_certificate_legal_refs")[0]),
            "scopes": int(db.fetchone("SELECT COUNT(*) FROM capability_scopes")[0]),
            "fts": int(db.fetchone(f"SELECT COUNT(*) FROM {CAPABILITY_FTS_TABLE}")[0]),
        }

    snap1 = _snapshot_counts()
    assert snap1["scopes"] == snap1["fts"] and snap1["scopes"] >= 7

    # Second commit -> strictly idempotent (0 duplicates)
    res2 = import_capability_excel(xlsx_20, db=db, org_code="ISSQ", dry_run=False)
    assert res2.ok is True
    snap2 = _snapshot_counts()
    assert snap2 == snap1

    # Verify stored Vietnamese text is NFC-normalized & 4 validity states preserved
    certs = svc.list_certificates(admin, org_code="ISSQ")
    statuses = {c.cert_number: c.validity_status for c in certs}
    assert statuses["1821/QĐ-BKHCN"] == "ACTIVE"
    assert statuses["3623/QĐ-GĐ"] == "EXPIRING_SOON"
    assert statuses["1238/QĐ-KĐ"] == "EXPIRED"
    assert statuses["01/GCN-TV"] == "ACTIVE"

    scope_rows = db.fetchall("SELECT capability_name_vi, test_method_vi, standard_code FROM capability_scopes")
    for cap_name, method_vi, std_code in scope_rows:
        for val in (cap_name, method_vi, std_code):
            if val:
                assert val == unicodedata.normalize("NFC", val)

    # Search works immediately via FTS5 after import
    search_res = svc.search_capabilities(admin, CapabilitySearchQuery(query="TCVN 6909:2001"))
    assert search_res.total >= 1

    # CLI smoke test (--dry-run on malformed -> exit 1; --commit on valid -> exit 0)
    missing_col_xlsx, _ = _build_malformed_and_duplicate_workbooks(tmp_path)
    cli_db = tmp_path / "cli_import.db"
    bad_cli = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "import_capability_excel.py"),
            "--excel",
            str(missing_col_xlsx),
            "--db",
            str(cli_db),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_cli.returncode != 0
    assert not cli_db.exists()

    ok_cli = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "import_capability_excel.py"),
            "--excel",
            str(xlsx_20),
            "--db",
            str(cli_db),
            "--org-code",
            "ISSQ",
            "--commit",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_cli.returncode == 0, ok_cli.stderr
    assert cli_db.exists()


# ---------------------------------------------------------------------------
# 3. FastAPI `/api/v1/capabilities/*` RBAC & Functional Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def capability_api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Mount isolated temp DB + UserAuthStore onto api.main.app for fail-closed RBAC testing."""
    import api.capability_routes as cap_routes
    import api.main as api_main
    import src.core.user_auth as ua_mod
    import src.knowledge.persistent_store as ps_mod

    db, svc = _setup_registry_db(tmp_path, name="cap_api_test.db")
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(api_main, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    if hasattr(cap_routes, "get_capability_db"):
        monkeypatch.setattr(cap_routes, "get_capability_db", lambda: db)
        api_main.app.dependency_overrides[cap_routes.get_capability_db] = lambda: db

    # Create 4 real users so auth_store.has_any_users() is True (auth_required=True)
    auth_store.create_user(username="adm_cap", password="pw-adm-12345", role="admin")
    auth_store.create_user(
        username="sales_cap",
        password="pw-sales-12345",
        role="member",
        permissions={"can_use_chat": True, "can_use_sales": True, "can_use_delivery": False},
    )
    auth_store.create_user(
        username="expert_cap",
        password="pw-expert-12345",
        role="member",
        permissions={"can_use_chat": True, "can_use_sales": False, "can_use_delivery": True},
    )
    auth_store.create_user(
        username="restricted_cap",
        password="pw-rest-12345",
        role="member",
        permissions={"can_use_chat": False, "can_use_sales": False, "can_use_delivery": False},
    )

    secret = get_session_signing_secret(auth_store.db)
    principals = {
        "admin": auth_store.authenticate("adm_cap", "pw-adm-12345"),
        "sales": auth_store.authenticate("sales_cap", "pw-sales-12345"),
        "expert": auth_store.authenticate("expert_cap", "pw-expert-12345"),
        "restricted": auth_store.authenticate("restricted_cap", "pw-rest-12345"),
    }
    headers = {
        role: {"Authorization": f"Bearer {issue_session_token(p, secret=secret)}"}
        for role, p in principals.items()
        if p is not None
    }
    cert_ids = _seed_search_benchmark_dataset(db, svc, principals["admin"])

    try:
        client = TestClient(api_main.app)
        yield {
            "client": client,
            "db": db,
            "svc": svc,
            "headers": headers,
            "cert_ids": cert_ids,
        }
    finally:
        api_main.app.dependency_overrides.clear()


def test_api_fail_closed_unauthenticated_and_restricted_member(capability_api_env: dict[str, Any]) -> None:
    client: TestClient = capability_api_env["client"]
    h_rest = capability_api_env["headers"]["restricted"]
    active_cid = capability_api_env["cert_ids"]["active"]

    # Unauthenticated -> 401
    for method, path in [
        ("GET", "/api/v1/capabilities/groups"),
        ("GET", "/api/v1/capabilities/organizations"),
        ("GET", "/api/v1/capabilities/certificates"),
        ("GET", "/api/v1/capabilities/certificates/expiring?within_days=60"),
        ("GET", "/api/v1/capabilities/search?q=QCVN"),
        ("POST", "/api/v1/capabilities/organizations"),
        ("POST", "/api/v1/capabilities/certificates"),
        ("PATCH", f"/api/v1/capabilities/certificates/{active_cid}/drive-link"),
    ]:
        resp = client.request(method, path, json={}) if method in {"POST", "PATCH"} else client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"

    # Restricted member (all flags False) -> 403 everywhere
    for path in [
        "/api/v1/capabilities/groups",
        "/api/v1/capabilities/organizations",
        "/api/v1/capabilities/certificates",
        "/api/v1/capabilities/certificates/expiring?within_days=60",
        "/api/v1/capabilities/search?q=QCVN",
    ]:
        assert client.get(path, headers=h_rest).status_code == 403


def test_api_sales_expert_admin_rbac_and_endpoints(capability_api_env: dict[str, Any]) -> None:
    client: TestClient = capability_api_env["client"]
    h = capability_api_env["headers"]
    cert_ids = capability_api_env["cert_ids"]

    # 1. Sales: GET 200, DRAFT hidden, all writes 403
    assert client.get("/api/v1/capabilities/groups", headers=h["sales"]).status_code == 200
    assert client.get("/api/v1/capabilities/organizations", headers=h["sales"]).status_code == 200
    sales_certs = _extract_items(client.get("/api/v1/capabilities/certificates", headers=h["sales"]).json())
    assert cert_ids["draft"] not in {c["cert_id"] for c in sales_certs}

    exp_resp = client.get("/api/v1/capabilities/certificates/expiring?within_days=60", headers=h["sales"])
    assert exp_resp.status_code == 200
    assert [c["cert_id"] for c in _extract_items(exp_resp.json())] == [cert_ids["expiring"]]

    search_resp = client.get("/api/v1/capabilities/search?q=QCVN+8-2:2011/BYT", headers=h["sales"])
    assert search_resp.status_code == 200
    assert search_resp.json()["total"] >= 1
    filtered_search = client.get(
        "/api/v1/capabilities/search",
        params={
            "org_code": "ISSQ",
            "group_code": "TN",
            "standard_code": "QCVN 8-2:2011/BYT",
            "test_parameter": "chì",
            "iaf_code": "IAF 03",
            "hs_code": "HS 0306",
            "only_active": "true",
        },
        headers=h["sales"],
    )
    assert filtered_search.status_code == 200 and filtered_search.json()["total"] >= 1
    assert client.get(f"/api/v1/capabilities/certificates/{cert_ids['draft']}", headers=h["sales"]).status_code == 403

    assert client.post(
        "/api/v1/capabilities/organizations",
        headers=h["sales"],
        json={"org_code": "XORG", "org_name": "Blocked"},
    ).status_code == 403
    assert client.post(
        "/api/v1/capabilities/certificates",
        headers=h["sales"],
        json={"org_code": "ISSQ", "cert_number": "NOPE-1"},
    ).status_code == 403
    assert client.put(
        f"/api/v1/capabilities/certificates/{cert_ids['active']}",
        headers=h["sales"],
        json={"notes_vi": "Blocked"},
    ).status_code == 403
    assert client.delete(
        f"/api/v1/capabilities/certificates/{cert_ids['active']}",
        headers=h["sales"],
    ).status_code == 403
    assert client.patch(
        f"/api/v1/capabilities/certificates/{cert_ids['active']}/drive-link",
        headers=h["sales"],
        json={"drive_file_id": "x", "drive_web_link": "https://drive.google.com/file/d/x/view"},
    ).status_code == 403

    # 2. Expert: cert CRUD & Drive link write 200, org write/delete 403
    assert client.post(
        "/api/v1/capabilities/organizations",
        headers=h["expert"],
        json={"org_code": "XORG", "org_name": "Blocked"},
    ).status_code == 403
    assert client.put(
        "/api/v1/capabilities/organizations/ISSQ",
        headers=h["expert"],
        json={"org_name": "Blocked"},
    ).status_code == 403
    assert client.delete("/api/v1/capabilities/organizations/ISSQ", headers=h["expert"]).status_code == 403

    create_cert = client.post(
        "/api/v1/capabilities/certificates",
        headers=h["expert"],
        json={
            "org_code": "ISSQ",
            "cert_number": "EXP-2026/QĐ",
            "expiry_date": (date.today() + timedelta(days=45)).isoformat(),
        },
    )
    assert create_cert.status_code in (200, 201)
    new_cid = create_cert.json()["cert_id"]

    upd_cert = client.put(
        f"/api/v1/capabilities/certificates/{new_cid}",
        headers=h["expert"],
        json={"notes_vi": "Cập nhật bởi chuyên gia"},
    )
    assert upd_cert.status_code == 200 and upd_cert.json()["notes_vi"] == "Cập nhật bởi chuyên gia"

    # Drive link PATCH & GET + unsafe URL 400
    patch_drv = client.patch(
        f"/api/v1/capabilities/certificates/{new_cid}/drive-link",
        headers=h["expert"],
        json={
            "drive_file_id": "drv-exp-777",
            "drive_web_link": "https://drive.google.com/file/d/drv-exp-777/view",
            "attachment_pdf_url": "https://drive.google.com/uc?id=drv-exp-777",
        },
    )
    assert patch_drv.status_code == 200
    get_drv = client.get(f"/api/v1/capabilities/certificates/{new_cid}/drive-link", headers=h["sales"])
    assert get_drv.status_code == 200
    assert get_drv.json()["drive_file_id"] == "drv-exp-777"
    assert get_drv.json()["drive_web_link"] == "https://drive.google.com/file/d/drv-exp-777/view"

    for bad_url in ("javascript:alert(1)", "data:text/html,<svg/onload=alert(1)>"):
        bad_patch = client.patch(
            f"/api/v1/capabilities/certificates/{new_cid}/drive-link",
            headers=h["expert"],
            json={"drive_web_link": bad_url},
        )
        assert bad_patch.status_code == 400

    assert client.delete(f"/api/v1/capabilities/certificates/{new_cid}", headers=h["expert"]).status_code == 200
    assert client.get(f"/api/v1/capabilities/certificates/{new_cid}", headers=h["expert"]).status_code == 404

    # 3. Admin: full org + cert CRUD & sees DRAFT certs
    adm_certs = _extract_items(client.get("/api/v1/capabilities/certificates", headers=h["admin"]).json())
    assert cert_ids["draft"] in {c["cert_id"] for c in adm_certs}

    org_create = client.post(
        "/api/v1/capabilities/organizations",
        headers=h["admin"],
        json={"org_code": "VINACERT", "org_name": "Vinacert Control", "org_type": "CERT_BODY"},
    )
    assert org_create.status_code in (200, 201)
    assert client.put(
        "/api/v1/capabilities/organizations/VINACERT",
        headers=h["admin"],
        json={"org_name": "Vinacert Control Updated"},
    ).status_code == 200
    assert client.delete(
        "/api/v1/capabilities/organizations/VINACERT?hard_delete=true",
        headers=h["admin"],
    ).status_code == 200
