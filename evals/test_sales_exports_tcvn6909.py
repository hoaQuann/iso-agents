"""Ported M6 tests: Full 9-Artifact Exports, TCVN 6909:2001 8/8 PDCA QC Gate, 7-Invariant QA Critic, Sales RAG Ingestor & Script Guard."""

from __future__ import annotations

import io
import json
import re
import unicodedata
from pathlib import Path

import pytest
from docx import Document
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from scripts.ingest_sales_rag_docs import main as ingest_script_main
from src.core.settings import PROJECT_ROOT, get_settings
from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal, normalize_permissions_for_role, reset_user_auth_store
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal, clear_rag_vector_cache
from src.sales.agents.qa_critic import run_sales_qa_critic
from src.sales.exporters.tcvn6909 import is_strict_nfc, normalize_nfc, run_pdca_qc_gate
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.rag_ingestor import (
    R2_SALES_RAG_DOCS,
    scan_sales_rag_docs,
    upload_sales_rag_document,
    validate_safe_upload_filename,
)
from src.sales.schemas import (
    CustomerIntakeInput,
    DeploymentOption,
    FinalizeProposalRequest,
)


@pytest.fixture(autouse=True)
def _isolated_exports_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "test_sales_exports.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("ACCESS_PASSWORD", "")
    get_settings.cache_clear()
    reset_user_auth_store()
    clear_rag_vector_cache()
    yield
    get_settings.cache_clear()
    reset_user_auth_store()
    clear_rag_vector_cache()


def _make_orch(tmp_path: Path) -> SalesAdvisorOrchestrator:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "test_sales_exports.db")
    init_rag_schema(db)
    return SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")


def test_full_export_bundle_tcvn6909_geometry_charts_pptx_and_8_point_qc(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="HTX Chè Sen Đặc Sản Thái Nguyên",
            tax_code="4601112223",
            headquarters_address="Xã Tân Cương, TP. Thái Nguyên",
            factory_address="trùng",
            business_scope="Kinh doanh, sản xuất và đóng gói Chè xanh, và chè sen",
            official_employees=18,
            contract_employees=12,
            department_count=3,
            department_details="Văn phòng, Kinh doanh, Xưởng sản xuất đóng gói",
        ),
    )

    finalized = orch.finalize_session(
        ADMIN_PRINCIPAL,
        rec.session_id,
        FinalizeProposalRequest(
            selected_option=DeploymentOption.COMPARE_BOTH,
            export_formats=[
                "methodology_md",
                "methodology_html",
                "methodology_docx",
                "quotation_md",
                "quotation_html",
                "quotation_docx",
                "presentation_html",
                "presentation_pptx",
                "charts",
            ],
        ),
    )

    assert finalized.lifecycle_status == "AGREED_FINAL"
    assert finalized.qc_report is not None
    assert finalized.qc_report.passed_count == 8
    assert finalized.qc_report.total_count == 8
    assert finalized.qc_report.all_passed is True, [
        (c.id, c.criterion, c.passed, c.details) for c in finalized.qc_report.checks
    ]

    # Verify all 9 artifact keys + 4 legacy alias keys exist on disk
    for key in (
        "methodology_md",
        "methodology_html",
        "methodology_docx",
        "quotation_md",
        "quotation_html",
        "quotation_docx",
        "presentation_html",
        "presentation_pptx",
        "ROADMAP_FLOW",
        "MANDAYS_INDEPENDENCE",
        "GANTT_36M",
        "md",
        "html",
        "docx",
        "pptx",
    ):
        assert key in finalized.exported_files, f"Missing export key: {key}"
        assert Path(finalized.exported_files[key]).is_file(), f"Missing file on disk for {key}"

    # Verify DOCX A4 dimensions, margins, gutter, 3 sections (Portrait -> Landscape -> Portrait), unlinked header
    docx_path = Path(finalized.exported_files["methodology_docx"])
    doc = Document(str(docx_path))
    assert len(doc.sections) == 3
    assert abs(doc.sections[0].top_margin.inches - 0.79) < 0.02
    assert abs(doc.sections[0].bottom_margin.inches - 0.79) < 0.02
    assert abs(doc.sections[0].left_margin.inches - 1.18) < 0.02
    assert abs(doc.sections[0].right_margin.inches - 0.59) < 0.02
    assert abs(doc.sections[0].gutter.inches - 0.0) < 0.01
    assert doc.sections[1].page_width.inches > doc.sections[1].page_height.inches
    assert doc.sections[2].page_height.inches > doc.sections[2].page_width.inches
    assert doc.sections[1].header.is_linked_to_previous is False

    # Verify 6-level stepped indentation: L1=0.0, L2=0.2, L3=0.4, L4=0.6, B1=0.8, B2=1.0
    visual_levels: dict[str, float] = {}
    for p in doc.paragraphs:
        txt = p.text.strip()
        li = p.paragraph_format.left_indent.inches if p.paragraph_format.left_indent else 0.0
        fi = p.paragraph_format.first_line_indent.inches if p.paragraph_format.first_line_indent else 0.0
        v = round(li + fi, 2)
        if "L1" not in visual_levels and re.match(r"^A\.\s+", txt):
            visual_levels["L1"] = v
        elif "L2" not in visual_levels and re.match(r"^I\.\s+", txt):
            visual_levels["L2"] = v
        elif "L3" not in visual_levels and re.match(r"^1\.\s+", txt):
            visual_levels["L3"] = v
        elif "L4" not in visual_levels and re.match(r"^a\.\s+", txt):
            visual_levels["L4"] = v
        elif "B1" not in visual_levels and txt.startswith("• "):
            visual_levels["B1"] = v
        elif "B2" not in visual_levels and txt.startswith("– "):
            visual_levels["B2"] = v

    assert visual_levels == {"L1": 0.0, "L2": 0.2, "L3": 0.4, "L4": 0.6, "B1": 0.8, "B2": 1.0}, visual_levels

    # Verify 3 embedded 300-DPI PNG charts in DOCX
    assert len(doc.inline_shapes) == 3

    # Verify methodology HTML: 6 stepped CSS classes, @page landscape, >=3 inline SVG charts
    method_html = Path(finalized.exported_files["methodology_html"]).read_text(encoding="utf-8")
    for cls in ("h-level-1", "h-level-2", "h-level-3", "h-level-4", "bullet-l1", "bullet-l2"):
        assert cls in method_html
    assert "@page landscape" in method_html
    assert method_html.count("<svg ") >= 3
    assert "LƯU ĐỒ LỘ TRÌNH TRIỂN KHAI TỔNG THỂ" in method_html
    assert "CƠ CẤU MANDAYS ĐÀO TẠO" in method_html
    assert "BIỂU ĐỒ TIẾN ĐỘ GANTT TRỰC QUAN" in method_html

    # Direct run_pdca_qc_gate check passes 8/8
    method_md = Path(finalized.exported_files["methodology_md"]).read_text(encoding="utf-8")
    qc_direct = run_pdca_qc_gate(method_md, html_text=method_html, docx_path=docx_path)
    assert qc_direct.all_passed is True and qc_direct.passed_count == 8

    # Verify 12-slide PPTX (>=15 click_action target_slide hyperlinks, >=2 pictures, speaker notes)
    pptx_path = Path(finalized.exported_files["presentation_pptx"])
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == 12
    assert prs.slides[0].notes_slide.notes_text_frame.text.strip() != ""
    slide_hyperlink_count = 0
    picture_count = 0
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                picture_count += 1
            try:
                if shape.click_action and shape.click_action.target_slide is not None:
                    slide_hyperlink_count += 1
            except Exception:
                pass
    assert slide_hyperlink_count >= 15
    assert picture_count >= 2

    # Verify interactive HTML presentation deck
    pres_html = Path(finalized.exported_files["presentation_html"]).read_text(encoding="utf-8")
    assert "goToSlideId('method_pa1')" in pres_html
    assert "goToSlideId('method_pa2')" in pres_html
    assert "goToSlideId('compare_hub')" in pres_html
    assert "<svg" in pres_html

    # Verify food-testing & IAF disclosures in methodology & quotation MD
    quot_md = Path(finalized.exported_files["quotation_md"]).read_text(encoding="utf-8")
    assert "chưa bao gồm thời gian, chi phí và công việc của việc doanh nghiệp gửi mẫu đi thử nghiệm" in method_md.lower()
    assert "đào tạo xây dựng quy trình hệ thống" in quot_md.lower()
    assert "phí sử dụng dấu công nhận quốc tế (iaf)" in quot_md.lower()
    assert "tổng cộng thanh toán năm thứ nhất" in quot_md.lower()
    assert "chưa bao gồm chi phí, thời gian" in quot_md.lower()


def test_qa_critic_7_invariants_auto_repair_and_trace_logging(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="HTX Yến Sào Khánh Hòa QA Test",
            tax_code="4201234567",
            business_scope="Sản xuất và đóng lọ nước yến sào",
            estimated_total_employees=22,
            department_count=3,
            include_layout_consulting=True,
            layout_facility_count=1,
            include_iaf_mark=False,
        ),
    )
    assert rec.qa_critic is not None and rec.qa_critic.passed is True
    assert rec.roadmap is not None and rec.quotation is not None and rec.deck is not None

    # Inject multiple broken invariants (NFD text, missing 17025 note, non-zero IAF fee when IAF off)
    rec.customer_profile.company_name = unicodedata.normalize("NFD", rec.customer_profile.company_name)
    rec.roadmap.legal_and_testing_notes = ["Ghi chú chung"]
    for it in rec.quotation.option_1_items:
        if it.service_key == "iaf_mark":
            it.line_total = 6_000_000
    rec.quotation.option_1_totals.iaf_mark_vnd = 6_000_000

    repaired = run_sales_qa_critic(
        rec.customer_profile,
        rec.analysis,
        rec.quotation,
        rec.deck,
        principal=ADMIN_PRINCIPAL,
        roadmap=rec.roadmap,
        pricing_cfg=rec.pricing_config,
        repo=orch.repo,
        session_id=rec.session_id,
    )
    assert repaired.passed is True
    assert repaired.checked_invariants == 7
    assert repaired.attempts >= 2
    assert len(repaired.repairs_applied) >= 3
    assert is_strict_nfc(rec.customer_profile.company_name)
    assert any("17025" in n for n in rec.roadmap.legal_and_testing_notes)
    assert rec.quotation.option_1_totals.iaf_mark_vnd == 0


VALID_RAG_MD = """---
doc_id: "hd_iso_22000_che_xanh_test"
title: "Hướng dẫn Triển khai ISO 22000:2018 cho Cơ sở Chế biến Chè"
doc_type: "STANDARD_GUIDE"
group_keys: ["thuc_pham"]
standards: ["ISO 22000:2018", "HACCP (TCVN 5603:2023)"]
---

# Hướng dẫn Triển khai ISO 22000:2018 cho Cơ sở Chế biến Chè

## CHUNK: Tóm tắt điều hành và Phạm vi áp dụng cho xưởng chế biến chè
- **Nguồn trích dẫn:** Tài liệu kỹ thuật nội bộ ISOCERT 2026 dành cho cơ sở sơ chế, sao sấy và đóng gói chè xanh, chè sen.

## CHUNK: Hỏi – Đáp nhanh cho Sales và Cảnh báo giới hạn
- **Hỏi:** Xưởng đóng gói chè xanh có bắt buộc thử nghiệm sản phẩm trước Đánh giá Giai đoạn 2 không?
  **Đáp:** Có. Doanh nghiệp phải gửi mẫu chè kiểm nghiệm chỉ tiêu an toàn thực phẩm tại phòng thử nghiệm độc lập đạt ISO/IEC 17025 trước khi thẩm xét cấp chứng nhận.
"""


def _make_minimal_text_pdf_bytes(text_ascii: str) -> bytes:
    stream_str = f"BT /F1 12 Tf 72 720 Td ({text_ascii}) Tj ET"
    stream_bytes = stream_str.encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("ascii") + stream_bytes + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for o in objs:
        offsets.append(len(out))
        out.extend(o)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def test_scan_7_r2_kb_docs_and_upload_md_docx_pdf_html_validation(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "test_sales_rag.db")
    init_rag_schema(db)

    # 1. Verify all 7 R2 Sales KB docs exist on disk & are strict Unicode NFC
    scan_res = scan_sales_rag_docs(db=db, check_nfc=True, knowledge_dir=PROJECT_ROOT / "knowledge_base")
    assert scan_res["ok"] is True
    r2_items = {r["filename"]: r for r in scan_res["results"] if r["category"] == "r2_kb_doc"}
    assert set(r2_items.keys()) == set(R2_SALES_RAG_DOCS.keys())
    for fname, item in r2_items.items():
        assert item["exists_on_disk"] is True, f"Missing R2 KB doc: {fname}"
        assert item["nfc_valid"] is True, f"Non-NFC R2 KB doc: {fname}"
        assert item["passed"] is True, f"Failed scan: {fname} -> {item['errors']}"
        assert "chunks_count" in item and item["chunks_count"] == item["rag_chunks_count"]

    # 2. Validation guards: path traversal, invalid bucket, non-admin PermissionError, unsupported ext
    member_p = AuthPrincipal(
        user_id="m_rag",
        username="m_rag",
        display_name="Member",
        role="member",
        telegram_user_id="",
        owner_keys=frozenset({"usr:m_rag"}),
        primary_owner_id="usr:m_rag",
        permissions=normalize_permissions_for_role("member", {"can_use_sales": True}),
    )
    with pytest.raises(PermissionError):
        upload_sales_rag_document(
            filename="test.md",
            content_bytes=VALID_RAG_MD.encode("utf-8"),
            bucket_id="kb_sales_playbook",
            principal=member_p,
            db=db,
        )
    with pytest.raises(ValueError):
        upload_sales_rag_document(
            filename="test.md",
            content_bytes=VALID_RAG_MD.encode("utf-8"),
            bucket_id="kb_vietnam_laws",
            principal=ADMIN_PRINCIPAL,
            db=db,
        )
    for bad_name in ("../evil.md", "dir/sub.md", "bad\\path.md", ".hidden.md", "script.exe"):
        with pytest.raises(ValueError):
            validate_safe_upload_filename(bad_name)

    # 3. Upload .md (including NFD input auto-normalized to NFC)
    nfd_md = unicodedata.normalize("NFD", VALID_RAG_MD)
    up_md = upload_sales_rag_document(
        filename="hd_che_xanh_nfd.md",
        content_bytes=nfd_md.encode("utf-8"),
        bucket_id="kb_sales_playbook",
        principal=ADMIN_PRINCIPAL,
        db=db,
        extra_metadata={"title": "Hướng dẫn Chè Xanh", "doc_type": "STANDARD_GUIDE", "group_keys": ["thuc_pham"]},
    )
    assert up_md["ok"] is True and up_md["chunks_ingested"] >= 1
    assert any("NFC" in w for w in up_md["warnings"])
    row_meta = db.fetchone("SELECT metadata_json FROM rag_chunks WHERE source_file = ? LIMIT 1", ("hd_che_xanh_nfd.md",))
    assert row_meta is not None
    meta_parsed = json.loads(row_meta[0])
    assert meta_parsed.get("title") == "Hướng dẫn Chè Xanh"
    assert meta_parsed.get("doc_type") == "STANDARD_GUIDE"
    assert meta_parsed.get("group_keys") == ["thuc_pham"]

    # 4. Upload .docx (headings + tables) into kb_org_products
    doc = Document()
    doc.add_heading("Quyết định Phạm vi Công nhận Dấu IAF ISOCERT 2026", level=1)
    doc.add_paragraph("Danh mục ngành nghề và sản phẩm được cấp dấu công nhận quốc tế IAF cho cà phê rang xay.")
    tbl = doc.add_table(rows=2, cols=3)
    tbl.rows[0].cells[0].text = "Mã IAF / EA"
    tbl.rows[0].cells[1].text = "Tiêu chuẩn"
    tbl.rows[0].cells[2].text = "Danh mục sản phẩm"
    tbl.rows[1].cells[0].text = "EA 03"
    tbl.rows[1].cells[1].text = "ISO 9001:2015"
    tbl.rows[1].cells[2].text = "Cà phê rang xay đặc sản Buôn Ma Thuột"
    docx_buf = io.BytesIO()
    doc.save(docx_buf)

    up_docx = upload_sales_rag_document(
        filename="Quyet_dinh_IAF_Ca_Phe_2026.docx",
        content_bytes=docx_buf.getvalue(),
        bucket_id="kb_org_products",
        principal=ADMIN_PRINCIPAL,
        db=db,
    )
    assert up_docx["ok"] is True and up_docx["chunks_ingested"] >= 1

    # 5. Upload .pdf
    pdf_bytes = _make_minimal_text_pdf_bytes(
        "ISO 14001:2015 Environmental Management Guideline for Solar Panel Manufacturing Scope EA 19 IAF Accreditation."
    )
    up_pdf = upload_sales_rag_document(
        filename="ISO_14001_Solar_Guide.pdf",
        content_bytes=pdf_bytes,
        bucket_id="kb_sales_playbook",
        principal=ADMIN_PRINCIPAL,
        db=db,
    )
    assert up_pdf["ok"] is True and up_pdf["chunks_ingested"] >= 1

    # 6. Upload .html
    html_bytes = (
        "<html><body><h1>Chính sách Ưu đãi Combo QCVN</h1>"
        "<p>Áp dụng giảm giá đặc biệt cho nhóm sản phẩm vật liệu xây dựng QCVN 16:2023/BXD.</p></body></html>"
    ).encode("utf-8")
    up_html = upload_sales_rag_document(
        filename="chinh_sach_qcvn.html",
        content_bytes=html_bytes,
        bucket_id="kb_sales_playbook",
        principal=ADMIN_PRINCIPAL,
        db=db,
    )
    assert up_html["ok"] is True and up_html["chunks_ingested"] >= 1

    # 7. Dual-track RAG retrieval finds uploaded docs (both routed by trigger keywords and explicit bucket list)
    rag = PartitionedAgenticRAG(db=db)
    hits_coffee = rag.multi_bucket_search(
        "danh mục sản phẩm dấu công nhận iaf cà phê rang xay đặc sản Buôn Ma Thuột EA 03",
        top_k_per_bucket=3,
        allowed_buckets=allowed_buckets_for_principal(ADMIN_PRINCIPAL),
    )
    assert any("Buôn Ma Thuột" in h.content or "EA 03" in h.content for h in hits_coffee)

    hits_pdf = rag.multi_bucket_search(
        "Solar Panel Manufacturing EA 19",
        buckets=["kb_sales_playbook"],
        top_k_per_bucket=3,
        allowed_buckets=allowed_buckets_for_principal(ADMIN_PRINCIPAL),
    )
    assert any("Solar Panel" in h.content for h in hits_pdf)

    # 8. scan_sales_rag_docs after ingestion includes chunks_count == rag_chunks_count > 0 for uploaded_db_doc
    post_scan = scan_sales_rag_docs(db=db, check_nfc=True, knowledge_dir=PROJECT_ROOT / "knowledge_base")
    uploaded_rows = {r["filename"]: r for r in post_scan["results"] if r["filename"] == "hd_che_xanh_nfd.md"}
    assert "hd_che_xanh_nfd.md" in uploaded_rows
    assert uploaded_rows["hd_che_xanh_nfd.md"]["chunks_count"] >= 1
    assert uploaded_rows["hd_che_xanh_nfd.md"]["chunks_count"] == uploaded_rows["hd_che_xanh_nfd.md"]["rag_chunks_count"]


def test_api_rag_upload_preserves_title_doc_type_and_group_keys_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import api.main as api_main
    import api.sales_routes as sales_routes
    from src.core.user_auth import UserAuthStore, get_session_signing_secret, issue_session_token

    db_path = tmp_path / "test_sales_exports.db"
    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    u_adm = auth.create_user(username="rag_admin", password="password123", role="admin")
    tok_adm = issue_session_token(auth.to_principal(u_adm), secret=get_session_signing_secret(db))
    admin_headers = {"Authorization": f"Bearer {tok_adm}"}

    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(sales_routes, "_get_orchestrator", lambda: orch)

    client = TestClient(api_main.app)
    r_up = client.post(
        "/api/v1/sales/rag/docs/upload",
        headers=admin_headers,
        files={"file": ("meta_guide.md", "# Guide\n\n## CHUNK: Meta\nNội dung kiểm thử metadata RAG.", "text/markdown")},
        data={
            "bucket_id": "kb_sales_playbook",
            "title": "Sổ tay Bán hàng Nông sản",
            "doc_type": "LEGAL_REGULATION",
            "group_keys": "thuc_pham, nong_nghiep",
        },
    )
    assert r_up.status_code == 200
    assert r_up.json()["ok"] is True and r_up.json()["chunks_ingested"] >= 1
    row_meta = db.fetchone("SELECT metadata_json FROM rag_chunks WHERE source_file = ? LIMIT 1", ("meta_guide.md",))
    assert row_meta is not None
    meta_parsed = json.loads(row_meta[0])
    assert meta_parsed.get("title") == "Sổ tay Bán hàng Nông sản"
    assert meta_parsed.get("doc_type") == "LEGAL_REGULATION"
    assert meta_parsed.get("group_keys") == ["thuc_pham", "nong_nghiep"]


def test_ingest_sales_rag_docs_script_dry_run_and_non_hash_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    temp_db = tmp_path / "ingest_guard.db"

    # 1. --rag-only --dry-run must report all 7 R2 docs resolved without modifying DB
    rc_dry = ingest_script_main(["--rag-only", "--dry-run", "--db", str(temp_db)])
    assert rc_dry == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert len(out_dry["rag_docs"]) == 7
    assert all(d["status"] == "would_ingest" for d in out_dry["rag_docs"])
    assert out_dry["rag_chunks_after"] == 0

    # 2. Without --allow-hash-fallback under dry-run, script MUST abort (exit code 2) before poisoning DB
    rc_abort = ingest_script_main(["--rag-only", "--db", str(temp_db)])
    assert rc_abort == 2
    out_abort = json.loads(capsys.readouterr().out)
    assert out_abort["ok"] is False
    assert "hash_fallback" in out_abort["error"]
    assert out_abort["rag_chunks_after"] == 0

    # 3. With explicit --allow-hash-fallback on isolated temp DB, script ingests all 7 R2 docs
    rc_ok = ingest_script_main(["--rag-only", "--allow-hash-fallback", "--db", str(temp_db)])
    assert rc_ok == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert len(out_ok["rag_docs"]) == 7
    assert all(d["status"] == "ingested" and d["chunks"] >= 1 for d in out_ok["rag_docs"])
    assert out_ok["rag_chunks_after"] > 0
