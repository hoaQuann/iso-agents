"""Bộ kiểm thử tự động toàn diện (Evals & Verification Suite) cho ISO Agent Platform."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

# Đảm bảo bộ test tự động chạy tất định offline, không gọi tốn quota Gemini API hay đụng Ollama/Drive thật của người dùng
os.environ["LLM_PROVIDER"] = "gemini"
os.environ["CHAT_LLM_PROVIDER"] = "auto"
os.environ["CHAT_MODEL_TIER"] = "gemini_flash"
os.environ["ISO_AGENT_DRY_RUN"] = "true"
os.environ["GDRIVE_AUTH_MODE"] = "local"
os.environ["GDRIVE_ROOT_FOLDER_ID"] = ""
os.environ["ACCESS_PASSWORD"] = ""
os.environ["ENABLE_GATEWAY"] = "false"
os.environ["SANDBOX_PREFER_DOCKER"] = "false"
os.environ["DATABASE_URL"] = ""
os.environ["POSTGRES_URL"] = ""

import pytest
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_LINE_SPACING
from fastapi.testclient import TestClient

from api.main import app
from src.core.skill_loader import SkillRegistry
from src.core.state import (
    BannerMetadata,
    CompanyProfile,
    ConformityStandardItem,
    ConformityType,
    DeliverableMode,
    DocumentAST,
    DocumentBlock,
    DocumentTable,
    IntegrationPreference,
    ScopeInfo,
    TraineeItem,
)
from src.formatting.org_chart_renderer import render_org_tree_png
from src.formatting.tcvn6909_docx_engine import TCVN6909DocxEngine, audit_docx_xml_compliance
from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909
from src.graphs.main_workflow import ISOAgentOrchestrator
from src.knowledge.ingestion import ingest_all_knowledge_buckets
from src.knowledge.rag_pipeline import PartitionedAgenticRAG
from src.protocols.mcp_client import DriveMCPClient
from src.tools.multimodal_parsers import parse_org_chart_pdf


def _sample_complex_profile() -> CompanyProfile:
    """Hồ sơ thử nghiệm phức hợp: 2 ISO (IMS) + 2 NSCL + 2 Hợp chuẩn/Hợp quy + Cả 2 nhánh đầu ra + Trống ngày đào tạo."""
    return CompanyProfile(
        company_full_name="Công ty Cổ phần Sản xuất Công nghiệp Minh Phát",
        tax_code="0109876543",
        hq_address="Số 25 Đường Nguyễn Trãi, Quận Thanh Xuân, Thành phố Hà Nội",
        factory_addresses=["Lô CN-04, Khu công nghiệp Quang Minh, Huyện Mê Linh, Thành phố Hà Nội"],
        use_hq_as_execution=False,
        use_factory_as_execution=True,
        scopes=ScopeInfo(
            assessment_scope="Sản xuất cấu kiện kim loại và vật liệu xây dựng phục vụ công trình dân dụng",
        ),
        management_systems=["ISO 9001:2015", "ISO 14001:2015"],
        productivity_tools=["5S", "Kaizen"],
        conformity_standards=[
            ConformityStandardItem(
                conformity_type=ConformityType.HOP_QUY,
                standard_code="QCVN 16:2023/BXD",
                product_scope="Cấu kiện kim loại xây dựng",
                assessment_method="Phương thức 5 (PT5)",
            ),
            ConformityStandardItem(
                conformity_type=ConformityType.HOP_CHUAN,
                standard_code="TCVN 7570:2006",
                product_scope="Cốt liệu cho bê tông và vữa",
                assessment_method="Phương thức 5 (PT5)",
            ),
        ],
        integration_preference=IntegrationPreference.AUTO_INTEGRATE,
        deliverable_modes=[DeliverableMode.CONSULTING_DOCS, DeliverableMode.TRAINING_AUDIT],
        employee_count=85,
        department_count=5,
        departments_raw=[
            "Phòng Hành chính - Nhân sự",
            "Phòng Kế hoạch - Kinh doanh",
            "Phòng Kỹ thuật - Công nghệ",
            "Phân xưởng Sản xuất",
            "Phòng Quản lý Chất lượng (QA/QC)",
        ],
        factory_area_m2=3200.0,
        trainees=[
            TraineeItem(full_name="Nguyễn Văn An", position="Trưởng phòng QA/QC", department="Phòng Quản lý Chất lượng (QA/QC)"),
            TraineeItem(full_name="Trần Thị Bình", position="Quản đốc", department="Phân xưởng Sản xuất"),
        ],
        training_contents=["Đào tạo nhận thức chung ISO 9001 & 14001", "Đào tạo Đánh giá viên nội bộ ISO 19011"],
        training_dates=None,  # Bỏ trống để kiểm chứng placeholder tự động
    )


def test_tcvn6909_charset_validator_and_normalizer() -> None:
    vi_nfc = "Tiêu chuẩn Việt Nam TCVN 6909:2001 — Bộ mã kí tự tiếng Việt 16-bit: Ă, Â, Đ, Ê, Ô, Ơ, Ư, ệ, ữ, “chuẩn”."
    res_ok = validate_tcvn6909(vi_nfc)
    assert res_ok.valid is True
    assert res_ok.has_uncomposed_combining_marks is False

    # Tạo chuỗi NFD lỗi dấu tổ hợp rời và kiểm tra validator phát hiện + normalizer sửa sạch
    vi_nfd = unicodedata.normalize("NFD", "Đánh giá nội bộ hệ thống quản lý chất lượng")
    res_bad = validate_tcvn6909(vi_nfd)
    assert res_bad.valid is False
    assert res_bad.has_uncomposed_combining_marks is True

    fixed = normalize_tcvn6909(vi_nfd)
    assert validate_tcvn6909(fixed).valid is True
    assert fixed == "Đánh giá nội bộ hệ thống quản lý chất lượng"


def test_tcvn6909_docx_engine_layout_numbering_landscape_and_banners(tmp_path: Path) -> None:
    ast = DocumentAST(
        doc_code="ST-IMS-TEST",
        doc_title="Sổ tay kiểm thử định dạng chuẩn TCVN 6909:2001",
        doc_type="ims_manual",
        banner=BannerMetadata(
            company_name="Công ty Cổ phần Sản xuất Công nghiệp Minh Phát",
            company_short_name="MINHPHAT",
            document_title="Sổ tay Hệ thống Quản lý Tích hợp",
            doc_code="ST-IMS-TEST",
        ),
        blocks=[
            DocumentBlock(block_type="heading", level=1, text="Mục đích và phạm vi áp dụng"),
            DocumentBlock(block_type="heading", level=2, text="Phạm vi triển khai tại nhà xưởng"),
            DocumentBlock(block_type="heading", level=3, text="Yêu cầu chung về kiểm soát"),
            DocumentBlock(block_type="heading", level=4, text="Trách nhiệm cập nhật hồ sơ"),
            DocumentBlock(block_type="paragraph", text="Đoạn văn bản nội dung chuẩn phải giữ left=0, right=0, spacing before/after 6pt và line spacing single."),
            DocumentBlock(block_type="bullet_list", items=["Mục gạch đầu dòng thứ nhất", "Mục gạch đầu dòng thứ hai"]),
            DocumentBlock(block_type="heading", level=1, text="Phụ lục: Bảng ma trận nhiều cột", page_break_before=True),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng ma trận 8 cột tự chuyển Landscape bằng Section Break",
                    headers=["STT", "Cột 2", "Cột 3", "Cột 4", "Cột 5", "Cột 6", "Cột 7", "Cột 8"],
                    rows=[["1", "A", "B", "C", "D", "E", "F", "G"]],
                    prefer_landscape=True,
                ),
            ),
            DocumentBlock(block_type="paragraph", text="Đoạn kết luận sau bảng phải tự động quay về hướng trang Portrait."),
        ],
    )

    out_docx = tmp_path / "test_tcvn6909.docx"
    TCVN6909DocxEngine().render(ast, out_docx)
    assert out_docx.exists()

    # 1. Kiểm định ngược XML compliance
    issues = audit_docx_xml_compliance(out_docx, doc_code="ST-IMS-TEST")
    assert issues == [], f"Phát hiện lỗi XML/TCVN 6909: {issues}"

    # 2. Xác minh chi tiết từng thông số người dùng yêu cầu
    doc = Document(str(out_docx))
    # Phải có 3 section: Portrait -> Landscape (bảng 8 cột) -> Portrait (đoạn kết)
    assert len(doc.sections) == 3
    assert doc.sections[0].orientation == WD_ORIENT.PORTRAIT
    assert doc.sections[1].orientation == WD_ORIENT.LANDSCAPE
    assert doc.sections[2].orientation == WD_ORIENT.PORTRAIT

    for sec in doc.sections:
        assert abs(sec.top_margin.inches - 0.79) < 0.02
        assert abs(sec.bottom_margin.inches - 0.79) < 0.02
        assert abs(sec.left_margin.inches - 1.18) < 0.02
        assert abs(sec.right_margin.inches - 0.59) < 0.02
        assert abs(sec.gutter.inches - 0.0) < 0.01
        assert sec.header.tables[0].alignment == WD_TABLE_ALIGNMENT.CENTER
        assert sec.footer.tables[0].alignment == WD_TABLE_ALIGNMENT.CENTER

    # Kiểm tra đánh đề mục đúng nguyên tắc A. -> I. -> 1. -> a. -> B.
    texts = [p.text for p in doc.paragraphs if p.text.strip()]
    assert any(t.startswith("A. MỤC ĐÍCH") for t in texts)
    assert any(t.startswith("I. Phạm vi triển khai") for t in texts)
    assert any(t.startswith("1. Yêu cầu chung") for t in texts)
    assert any(t.startswith("a. Trách nhiệm cập nhật") for t in texts)
    assert any(t.startswith("B. PHỤ LỤC:") for t in texts)

    # Kiểm tra đoạn văn Body: left=0, right=0, before=6pt, after=6pt, single
    body_p = next(p for p in doc.paragraphs if "Đoạn văn bản nội dung chuẩn" in p.text)
    assert body_p.paragraph_format.left_indent.inches == 0.0
    assert body_p.paragraph_format.right_indent.inches == 0.0
    assert body_p.paragraph_format.space_before.pt == 6.0
    assert body_p.paragraph_format.space_after.pt == 6.0
    assert body_p.paragraph_format.line_spacing_rule == WD_LINE_SPACING.SINGLE


def test_sixteen_markdown_skills_registry() -> None:
    registry = SkillRegistry()
    all_skills = registry.list_all()
    assert len(all_skills) == 16
    for idx in range(1, 17):
        sk = registry.get(f"SK-{idx:02d}")
        assert sk.instructions_md.strip()
        assert sk.owner_agent
        assert "[SKILL METADATA]" in sk.build_system_prompt()


def test_partitioned_rag_multi_bucket_routing(tmp_path: Path) -> None:
    db_file = tmp_path / "rag_test.db"
    counts = ingest_all_knowledge_buckets(db_path=db_file, clear_existing=True)
    assert len(counts) == 7
    assert all(c > 0 for c in counts.values())

    rag = PartitionedAgenticRAG(db_path=db_file)
    hits_ims = rag.multi_bucket_search(
        "tích hợp IMS lược bỏ trùng lặp điều khoản 7.5 và Luật Bảo vệ Môi trường 72/2020",
        buckets=["kb_doc_control_and_ims", "kb_vietnam_laws"],
        top_k_per_bucket=2,
    )
    returned_buckets = {h.bucket for h in hits_ims}
    assert "kb_doc_control_and_ims" in returned_buckets
    assert "kb_vietnam_laws" in returned_buckets


def _write_minimal_pdf(output_path: Path, lines: list[str]) -> None:
    """Tạo file PDF chuẩn hợp lệ bằng thuần Python (không cần PyMuPDF) để kiểm thử pypdf."""
    escaped = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
    stream_cmds = ["BT", "/F1 12 Tf", "50 760 Td", "16 TL"]
    for idx, line in enumerate(escaped):
        stream_cmds.append(f"({line}) Tj" if idx == 0 else f"T* ({line}) Tj")
    stream_cmds.append("ET")
    stream_bytes = ("\n".join(stream_cmds) + "\n").encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"endstream\nendobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    output_path.write_bytes(bytes(buf))


def test_drive_tree_first_and_multimodal_org_pdf(tmp_path: Path) -> None:
    # 1. Google Drive Tree-First
    drive = DriveMCPClient()
    tree = drive.get_directory_tree(max_depth=5)
    assert tree["total_nodes"] > 0
    assert "ST-IMS-01" in tree["ascii_tree"]

    matches = drive.search_tree_nodes(tree["nodes"], keywords=["IMS", "So_Tay"], top_k=2)
    assert len(matches) >= 1
    inspected = drive.fetch_and_inspect_template(matches[0]["id"])
    assert inspected["exists"] is True
    assert any("MẪU ABC" in name.upper() for name in inspected["legacy_company_names"])

    # 2. Tạo file PDF sơ đồ phòng ban giả lập -> Scan thành OrgTree nhiều cấp -> Vẽ ảnh PNG
    pdf_path = tmp_path / "co_cau_to_chuc.pdf"
    _write_minimal_pdf(
        pdf_path,
        [
            "SO DO CO CAU TO CHUC",
            "Ban Giam doc",
            "1. Phong Hanh chinh - Nhan su (10 NS)",
            "2. Phong Ky thuat - San xuat (45 NS)",
            "   - To Gia cong Co khi (25 NS)",
            "   - To Lap rap (20 NS)",
            "3. Phong Quan ly Chat luong QA/QC (12 NS)",
        ],
    )

    org_tree = parse_org_chart_pdf(pdf_path)
    assert len(org_tree.nodes) >= 5
    assert any(n.level == 2 for n in org_tree.nodes)

    png_path = render_org_tree_png(org_tree, tmp_path / "org_chart.png")
    assert png_path.exists() and png_path.stat().st_size > 1000


def test_full_six_agent_langgraph_workflow_with_hitl_and_qa() -> None:
    profile = _sample_complex_profile()
    orch = ISOAgentOrchestrator()

    # Pha 1: Dừng tại HITL #1
    res1 = orch.create_plan_hitl1(profile)
    assert res1["status"] == "awaiting-hitl-1"
    plan = res1["master_plan"]
    assert plan.is_integrated_ims is True
    assert len(plan.deduplicated_items) >= 2  # Đã lược bỏ quy trình trùng lặp ISO 14001
    # Tách riêng 2 hồ sơ Hợp chuẩn / Hợp quy
    conf_docs = [d for d in plan.documents if d.doc_type == "conformity_dossier"]
    assert len(conf_docs) == 2

    # Pha 2: Phê duyệt HITL #1 -> Chạy trọn luồng tạo file Word & kiểm định QA 3 tầng
    res2 = orch.approve_and_execute(res1["task_id"])
    assert res2["status"] == "completed"
    assert res2["qa_passed_all"] is True
    assert len(res2["rendered_files"]) == len(plan.documents)

    # Xác minh placeholder ngày đào tạo khi bỏ trống & không sót tên DN mẫu cũ
    tr_doc_path = Path(res2["rendered_files"]["DT-ISO-02"])
    assert tr_doc_path.exists()
    tr_doc = Document(str(tr_doc_path))
    tr_full = "\n".join(p.text for p in tr_doc.paragraphs)
    assert "Ngày .... tháng .... năm 20...." in tr_full
    assert "MẪU ABC" not in tr_full.upper()


def test_fastapi_endpoints_and_a2a_card() -> None:
    from api.index import app as vercel_app

    client = TestClient(vercel_app)

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert "capabilities" in health_resp.json()
    assert client.get("/").status_code == 200
    assert client.get("/styles.css").status_code == 200
    assert client.get("/config.js").status_code == 200
    assert client.get("/app.js").status_code == 200

    card = client.get("/.well-known/agent.json").json()
    assert card["name"] == "ISO Agent Platform"
    assert len(card["skills"]) == 16

    assert len(client.get("/api/v1/skills").json()) == 16
    assert client.get("/api/v1/drive/tree").json()["total_nodes"] > 0

    # 1. Tạo phiên trò chuyện bền vững & kiểm chứng trí nhớ hội thoại nhiều lượt
    ses = client.post("/api/v1/conversations", json={"title": "Test Vercel Memory"}).json()
    sid = ses["session_id"]

    c1 = client.post(
        f"/api/v1/conversations/{sid}/chat",
        json={"message": "Hãy ghi nhớ giúp tôi: Xưởng 2 ở Bình Dương chỉ sản xuất cấu kiện thép theo ISO 9001."},
    )
    assert c1.status_code == 200
    assert c1.json()["memory_fact_saved"]

    c2 = client.post(
        f"/api/v1/conversations/{sid}/chat",
        json={"message": "Nhắc lại thông tin tôi vừa nói và lịch sử phiên này giúp tôi?"},
    )
    assert c2.status_code == 200
    assert "Bình Dương" in c2.json()["assistant_message"]["content"]

    # 2. Lập kế hoạch HITL #1 gắn cùng session_id -> Chạy từng tài liệu (chống timeout Vercel)
    profile = _sample_complex_profile()
    plan_resp = client.post("/api/v1/plan", json={"profile": profile.model_dump(mode="json"), "session_id": sid})
    assert plan_resp.status_code == 200
    task_id = plan_resp.json()["task_id"]
    first_code = plan_resp.json()["master_plan"]["documents"][0]["doc_code"]

    single_resp = client.post(f"/api/v1/execute/{task_id}/doc/{first_code}")
    assert single_resp.status_code == 200
    assert single_resp.json()["qa_report"]["passed"] is True

    # 3. Tải file .docx lẻ & gói .zip trực tiếp từ DB bền vững
    doc_dl = client.get(f"/api/v1/download/{task_id}/doc/{first_code}")
    assert doc_dl.status_code == 200
    assert len(doc_dl.content) > 5000

    zip_resp = client.get(f"/api/v1/download/{task_id}/bundle.zip")
    assert zip_resp.status_code == 200
    assert len(zip_resp.content) > 5000

    # 4. Khôi phục toàn bộ phiên sau F5 / reload & kiểm tra API đồng bộ Drive + Bộ nhớ tạm 7 ngày
    detail = client.get(f"/api/v1/conversations/{sid}").json()
    assert len(detail["messages"]) >= 5
    assert len(detail["generated_documents"]) >= 1

    sync_resp = client.post("/api/v1/rag/sync-from-drive", json={"folder_link_or_id": ""})
    assert sync_resp.status_code == 200
    assert sync_resp.json()["total_scanned_files"] >= 6

    digest_resp = client.get("/api/v1/staging/digest")
    assert digest_resp.status_code == 200
    assert digest_resp.json()["total_pending"] >= 1

    # Dọn phiên test & mục staging test để không lẫn vào DB thật của người dùng
    assert client.delete(f"/api/v1/conversations/{sid}").status_code == 200
    from src.knowledge.staging_memory import get_staging_store

    get_staging_store().db.execute("DELETE FROM knowledge_staging_buffer WHERE session_id = ?", (sid,))


def test_drive_link_extract_and_sync_to_seven_rag_buckets_three_pillars(tmp_path: Path) -> None:
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.ingestion import sync_drive_folder_to_rag
    from src.tools.drive_tree_tools import extract_gdrive_folder_id

    # 1. Trích xuất Folder ID từ mọi dạng link chia sẻ Google Drive
    assert extract_gdrive_folder_id("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQr?usp=sharing") == "1AbCdEfGhIjKlMnOpQr"
    assert extract_gdrive_folder_id("https://drive.google.com/drive/u/0/folders/1XyZ9876543210abcd") == "1XyZ9876543210abcd"
    assert extract_gdrive_folder_id("https://drive.google.com/open?id=1OpenLinkId1234567") == "1OpenLinkId1234567"

    # 2. Kiểm tra Drive Navigator khóa chặt role_filter='template': KHÔNG trả về file Luật/PP/_HET_HIEU_LUC/99_DAU_RA
    drive = DriveMCPClient()
    tree = drive.get_directory_tree(max_depth=5)
    law_attempt = drive.search_tree_nodes(tree["nodes"], keywords=["LUAT", "Moi_Truong", "HIRA", "Khach_Hang_Cu"], top_k=10)
    assert all(n["asset_role"] == "template" for n in law_attempt)

    # 3. Chế độ mặc định sync_scope='auto' (khi cây có Trụ cột 02/03 -> CHỈ nạp 02 & 03 vào RAG, giữ 01 làm Mẫu & chặn _HET_HIEU_LUC/99_DAU_RA)
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "drive_sync_3p.db")
    auto_res = sync_drive_folder_to_rag("", sync_scope="auto", db=db)
    assert auto_res["effective_scope"] == "standards_and_laws"
    assert "kb_vietnam_laws" in auto_res["chunks_per_bucket"]
    assert "kb_iso_standards" in auto_res["chunks_per_bucket"]
    synced_paths = [f["file"] for f in auto_res["synced_files"]]
    assert all(f.get("converter_engine") for f in auto_res["synced_files"])
    assert any("LUAT_72-2020" in p for p in synced_paths)
    assert any("PP_ISO45001" in p for p in synced_paths)
    assert not any("_HET_HIEU_LUC" in p for p in synced_paths)
    assert not any("99_DU_AN_KHACH_HANG_DAU_RA" in p for p in synced_paths)
    assert not any("ST-IMS-01" in p for p in synced_paths)  # Trụ cột 01 Mẫu không bị trộn vào RAG

    # 4. Chế độ 'all_except_ignored' nạp cả file Mẫu nhưng VẪN chặn tuyệt đối _HET_HIEU_LUC & 99_DU_AN_KHACH_HANG_DAU_RA
    all_res = sync_drive_folder_to_rag("", sync_scope="all_except_ignored", db=db)
    assert "kb_conformity_regulations" in all_res["chunks_per_bucket"]
    assert "kb_productivity_tools" in all_res["chunks_per_bucket"]
    assert "kb_training_audit" in all_res["chunks_per_bucket"]
    all_synced_paths = [f["file"] for f in all_res["synced_files"]]
    assert not any("_HET_HIEU_LUC" in p for p in all_synced_paths)
    assert not any("99_DU_AN_KHACH_HANG_DAU_RA" in p for p in all_synced_paths)

    # 5. Chạy lại lần nữa -> bỏ qua 100% file không đổi nhờ SHA-256
    repeat = sync_drive_folder_to_rag("", sync_scope="all_except_ignored", db=db)
    assert repeat["synced_count"] == 0


def test_drive_to_markdown_converter_agent_docx_xlsx_pdf(tmp_path: Path) -> None:
    import openpyxl

    from src.agents.drive_markdown_agent import run_drive_file_to_markdown_agent
    from src.tools.markdown_converter import chunk_markdown_by_headings

    # 1. File Word (.docx) có Heading + đoạn văn + danh sách + bảng biểu
    docx_path = tmp_path / "TC_ISO_9001_2015_Mau.docx"
    doc = Document()
    doc.add_heading("Tiêu chuẩn ISO 9001:2015 — Kiểm soát thông tin dạng văn bản", level=1)
    doc.add_heading("7.5.1 Khái quát", level=2)
    doc.add_paragraph("Hệ thống quản lý chất lượng phải bao gồm thông tin dạng văn bản theo yêu cầu của ISO 9001:2015.")
    doc.add_paragraph("• Kiểm soát mã hiệu và lần ban hành", style="List Bullet")
    tbl = doc.add_table(rows=2, cols=3)
    tbl.rows[0].cells[0].text = "Điều khoản"
    tbl.rows[0].cells[1].text = "Yêu cầu chính"
    tbl.rows[0].cells[2].text = "Minh chứng"
    tbl.rows[1].cells[0].text = "7.5.3"
    tbl.rows[1].cells[1].text = "Kiểm soát phân phối và lưu trữ"
    tbl.rows[1].cells[2].text = "Danh mục tài liệu hiệu lực"
    doc.save(str(docx_path))

    res_docx = run_drive_file_to_markdown_agent(
        docx_path,
        drive_file_id="DRV-DOCX-1",
        rel_path="02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_9001_2015_Mau.docx",
        asset_role="standard_methodology",
        target_bucket="kb_iso_standards",
        save_markdown_copy=False,
    )
    assert res_docx["success"] is True
    assert res_docx["converter_engine"] == "python_docx_structured_md"
    assert res_docx["markdown_document"].startswith("---\n")
    assert "target_bucket: kb_iso_standards" in res_docx["markdown_document"]
    assert "# Tiêu chuẩn ISO 9001:2015" in res_docx["markdown_body"]
    assert "## 7.5.1 Khái quát" in res_docx["markdown_body"]
    assert "| Điều khoản | Yêu cầu chính | Minh chứng |" in res_docx["markdown_body"]
    assert "| --- | --- | --- |" in res_docx["markdown_body"]
    assert validate_tcvn6909(res_docx["markdown_document"]).valid is True
    assert any("ISO 9001:2015" in r.upper() for r in res_docx["detected_references"])

    # Kiểm chứng heading-aware chunker bỏ frontmatter và bảo toàn bảng biểu
    chunks = chunk_markdown_by_headings(res_docx["markdown_document"], chunk_size=1200, overlap=150)
    assert len(chunks) >= 1
    assert not chunks[0].startswith("---")
    assert "| 7.5.3 | Kiểm soát phân phối và lưu trữ |" in "\n".join(chunks)

    # 2. File Excel (.xlsx) gồm 2 Sheet -> chuyển thành 2 mục ## Sheet + Markdown Table
    xlsx_path = tmp_path / "BM_NSCL_QCVN.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Danh_Muc_QCVN"
    ws1.append(["Mã QCVN", "Sản phẩm", "Phương thức"])
    ws1.append(["QCVN 16:2023/BXD", "Vật liệu xây dựng", "PT5"])
    ws2 = wb.create_sheet("Tieu_Chi_5S")
    ws2.append(["Bước", "Nội dung"])
    ws2.append(["S1", "Sàng lọc vật tư không cần thiết"])
    wb.save(str(xlsx_path))

    res_xlsx = run_drive_file_to_markdown_agent(
        xlsx_path,
        drive_file_id="DRV-XLSX-1",
        rel_path="02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/02_Phuong_Phap_Cong_Cu_NSCL/BM_NSCL_QCVN.xlsx",
        asset_role="standard_methodology",
        target_bucket="kb_productivity_tools",
        save_markdown_copy=False,
    )
    assert res_xlsx["success"] is True
    assert res_xlsx["converter_engine"] == "openpyxl_structured_md"
    assert "## Sheet: Danh_Muc_QCVN" in res_xlsx["markdown_body"]
    assert "## Sheet: Tieu_Chi_5S" in res_xlsx["markdown_body"]
    assert "| QCVN 16:2023/BXD | Vật liệu xây dựng | PT5 |" in res_xlsx["markdown_body"]

    # 3. File PDF văn bản pháp luật -> nâng cấp Chương/Điều thành Heading Markdown & bắt mã thông tư
    pdf_path = tmp_path / "TT_28_2012_TT-BKHCN.pdf"
    _write_minimal_pdf(
        pdf_path,
        [
            "THONG TU 28/2012/TT-BKHCN QUY DINH VE CONG BO HOP CHUAN HOP QUY",
            "CHUONG I. QUY DINH CHUNG",
            "Dieu 1. Pham vi dieu chinh ve chung nhan hop quy theo QCVN 16:2023/BXD va TCVN 7570:2006.",
            "Ap dung phuong thuc danh gia su phu hop PT5 va PT7.",
        ],
    )
    res_pdf = run_drive_file_to_markdown_agent(
        pdf_path,
        drive_file_id="DRV-PDF-1",
        rel_path="03_VAN_BAN_PHAP_LUAT_VIET_NAM/01_Hop_Chuan_Hop_Quy_CLSPHH/TT_28_2012_TT-BKHCN.pdf",
        asset_role="vietnam_law",
        target_bucket="kb_vietnam_laws",
        legal_domain="conformity",
        save_markdown_copy=False,
    )
    assert res_pdf["success"] is True
    assert res_pdf["converter_engine"] in ("pypdf_structured_md", "pymupdf_structured_md", "docling_markdown")
    assert "legal_domain: conformity" in res_pdf["markdown_document"]
    assert "effective_status: in_force" in res_pdf["markdown_document"]
    assert any("28/2012/TT-BKHCN" in r.upper() for r in res_pdf["detected_references"])


def test_seven_day_knowledge_staging_expiry_digest_and_review(tmp_path: Path) -> None:
    from datetime import datetime, timedelta

    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.staging_memory import KnowledgeStagingStore

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "staging_7d.db")
    staging = KnowledgeStagingStore(adapter=db)
    base_time = datetime(2026, 12, 1, 10, 0, 0)

    # 1. Câu xã giao KHÔNG được đưa vào bộ nhớ tạm
    ignored = staging.extract_and_stage_from_chat(
        session_id="SES-1",
        user_message="Xin chào",
        assistant_reply="Chào bạn!",
        now=base_time,
    )
    assert ignored == []

    # 2. Kiến thức chuyên môn được tự động phân loại & lưu tạm đúng 7 ngày
    s1 = staging.extract_and_stage_from_chat(
        session_id="SES-1",
        user_message="Quy tắc công bố hợp quy QCVN 16 theo phương thức 5 cần thử nghiệm mẫu điển hình và đánh giá quá trình sản xuất",
        assistant_reply="Theo Thông tư 02/2017/TT-BKHCN, Phương thức 5 kết hợp thử nghiệm mẫu điển hình và đánh giá quá trình sản xuất định kỳ.",
        now=base_time,
    )
    s2 = staging.extract_and_stage_from_chat(
        session_id="SES-1",
        user_message="Tiêu chí chấm điểm 5S và Kaizen cho phân xưởng cơ khí cần tách riêng khu vực thẻ đỏ",
        assistant_reply="Thực hành 5S S1-S5 gắn thẻ đỏ Red Tag và phiếu cải tiến Kaizen trước-sau giúp giảm lãng phí thao tác.",
        now=base_time,
    )
    s3 = staging.extract_and_stage_from_chat(
        session_id="SES-1",
        user_message="Quy trình đào tạo đánh giá viên nội bộ ISO 19011 phải có 7 nguyên tắc đánh giá và bài kiểm tra cuối khóa",
        assistant_reply="ISO 19011 quy định 7 nguyên tắc đánh giá dựa trên bằng chứng và tiếp cận theo rủi ro.",
        now=base_time,
    )
    assert len(s1) == 1 and s1[0]["suggested_bucket"] == "kb_conformity_regulations"
    assert len(s2) == 1 and s2[0]["suggested_bucket"] == "kb_productivity_tools"
    assert len(s3) == 1 and s3[0]["suggested_bucket"] == "kb_training_audit"

    # 3. Giả lập Ngày thứ 6 (còn 24 giờ trước hạn 7 ngày) -> phải bật cảnh báo sắp hết hạn + bản tóm tắt
    day_6 = base_time + timedelta(days=6)
    digest_d6 = staging.build_weekly_digest(warn_before_hours=48, now=day_6)
    assert digest_d6["total_pending"] == 3
    assert digest_d6["expiring_soon_count"] == 3
    assert "CẢNH BÁO SẮP HẾT HẠN 7 NGÀY" in digest_d6["digest_markdown"]

    # 4. Người dùng duyệt: Lưu s1 vào RAG, Loại bỏ s2, bỏ mặc s3 quá 7 ngày
    rev = staging.review_candidates(
        [
            {"candidate_id": s1[0]["candidate_id"], "decision": "approve", "target_bucket": "kb_conformity_regulations"},
            {"candidate_id": s2[0]["candidate_id"], "decision": "reject"},
        ]
    )
    assert rev["approved_count"] == 1
    assert rev["rejected_count"] == 1
    assert rev["total_chunks_added"] >= 1

    # Kiểm chứng s1 đã thực sự nằm trong kho RAG và truy xuất được!
    rag = PartitionedAgenticRAG(db=db)
    hits = rag.search_bucket("kb_conformity_regulations", "Phương thức 5 thử nghiệm mẫu điển hình QCVN 16", top_k=3)
    assert any(f"curated_{s1[0]['candidate_id']}.md" == h.source_file for h in hits)

    # 5. Giả lập Ngày thứ 8 (quá 7 ngày) -> mục s3 chưa duyệt tự động chuyển 'expired'
    day_8 = base_time + timedelta(days=8)
    digest_d8 = staging.build_weekly_digest(now=day_8)
    assert digest_d8["total_pending"] == 0
    assert digest_d8["newly_expired_count"] == 1


def test_ollama_local_llm_provider_and_access_password_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from pydantic import BaseModel

    from src.agents.chat_memory_agent import run_chat_with_memory
    from src.core.llm_router import GeminiRouter, reset_gemini_router
    from src.core.settings import get_settings
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.persistent_store import PersistentWebMemoryStore
    from src.knowledge.rag_pipeline import PartitionedAgenticRAG
    from src.knowledge.staging_memory import KnowledgeStagingStore

    class _MiniISO(BaseModel):
        clause: str
        summary: str

    class _DummyResp:
        def __init__(self, data: dict) -> None:
            self._data = data

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._data

    class _FakeOllamaClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, json: dict) -> _DummyResp:
            if url.endswith("/api/embed"):
                return _DummyResp({"embeddings": [[0.25, 0.75, 0.5] for _ in json["input"]]})
            if json.get("format"):
                return _DummyResp(
                    {
                        "message": {"content": '```json\n{"clause": "7.5", "summary": "Kiểm soát thông tin dạng văn bản"}\n```'},
                        "prompt_eval_count": 30,
                        "eval_count": 20,
                    }
                )
            return _DummyResp(
                {
                    "message": {"content": "Trả lời từ Ollama Local qwen2.5:7b chuẩn TCVN 6909:2001."},
                    "prompt_eval_count": 20,
                    "eval_count": 15,
                }
            )

    monkeypatch.setattr(httpx, "Client", _FakeOllamaClient)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "false")
    monkeypatch.setenv("OLLAMA_MODEL_PRO", "qwen2.5:7b")
    monkeypatch.setenv("OLLAMA_MODEL_EMBEDDING", "bge-m3")
    reset_gemini_router()

    try:
        router = GeminiRouter()
        assert router.provider == "ollama"
        assert router.auth_mode == "ollama_local"
        assert router.is_dry_run is False
        assert router.resolve_model_name("gemini_pro") == "qwen2.5:7b"
        assert router.resolve_model_name("gemini_embedding") == "bge-m3"

        txt = router.generate_text("Giải thích điều khoản 7.5 ISO 9001", tier="gemini_pro", max_tokens=1024)
        assert "Ollama Local" in txt

        parsed = router.generate_structured("Trích xuất điều khoản", _MiniISO, tier="gemini_pro")
        assert parsed is not None
        assert parsed.clause == "7.5"

        embs = router.embed_texts(["ISO 9001:2015", "TCVN 6909:2001"])
        assert len(embs) == 2 and len(embs[0]) == 3

        # Kiểm chứng nhánh chat chạy thật (not is_dry_run) qua Ollama để bắt lỗi truyền sai tham số như max_tokens
        iso_db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "ollama_chat.db")
        chat_res = run_chat_with_memory(
            session_id="TG-OLLAMA-LIVE",
            user_message="Xin chào, hôm nay bạn có khỏe không?",
            store=PersistentWebMemoryStore(adapter=iso_db),
            rag=PartitionedAgenticRAG(db=iso_db, router=router),
            staging=KnowledgeStagingStore(adapter=iso_db),
            router=router,
        )
        assert "Ollama Local" in chat_res["assistant_message"]["content"]
        assert chat_res["routed_buckets"] == []  # Câu xã giao không nhồi RAG thừa vào GPU Local

        # Kiểm chứng lớp bảo vệ ACCESS_PASSWORD tùy chọn cho Cloudflare Tunnel
        monkeypatch.setenv("ACCESS_PASSWORD", "mat-khau-nhom-2026")
        get_settings.cache_clear()
        client = TestClient(app)
        assert client.get("/health").json()["auth_required"] is True
        assert client.get("/api/v1/skills").status_code == 401
        assert client.get("/api/v1/skills", headers={"X-Access-Password": "mat-khau-nhom-2026"}).status_code == 200
    finally:
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
        monkeypatch.setenv("ACCESS_PASSWORD", "")
        reset_gemini_router()


def test_option_a_hybrid_chat_gemini_and_local_ollama_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kiểm chứng Phương án A: Tác vụ nền giữ Ollama Local, Chat Web/Telegram dùng Gemini Flash (multi-turn) + tự dự phòng về Ollama nếu lỗi mạng."""
    from src.agents.chat_memory_agent import run_chat_with_memory
    from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router, reset_gemini_router
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.persistent_store import PersistentWebMemoryStore
    from src.knowledge.rag_pipeline import PartitionedAgenticRAG
    from src.knowledge.staging_memory import KnowledgeStagingStore

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("CHAT_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("CHAT_MODEL_TIER", "gemini_flash")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeHybridChatKey1234567890")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "false")
    reset_gemini_router()

    captured_calls: list[dict] = []

    def _fake_generate_chat(self: GeminiRouter, messages, **kwargs) -> str:
        captured_calls.append({"provider": self.provider, "messages": messages, "kwargs": kwargs})
        if self.provider == "gemini" and any("TRIGGER_FALLBACK" in m["content"] for m in messages):
            raise RuntimeError("Simulated Gemini network outage")
        return f"Phản hồi tự nhiên từ {self.provider} ({len(messages)} lượt)."

    monkeypatch.setattr(GeminiRouter, "generate_chat", _fake_generate_chat)
    monkeypatch.setattr(
        GeminiRouter,
        "embed_texts",
        lambda self, texts, **kw: [[0.5, 0.5, 0.5] for _ in texts],
    )
    monkeypatch.setattr(GeminiRouter, "generate_structured", lambda self, *a, **kw: None)
    try:
        core_router = get_gemini_router()
        chat_router = get_chat_router()
        assert core_router.provider == "ollama"
        assert chat_router.provider == "gemini"

        db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "hybrid_chat.db")
        store = PersistentWebMemoryStore(adapter=db)
        rag = PartitionedAgenticRAG(db=db, router=core_router)
        staging = KnowledgeStagingStore(adapter=db)

        # 1. Câu hỏi đời thường -> dùng Gemini Flash, KHÔNG nhồi RAG thừa
        r1 = run_chat_with_memory(
            session_id="TG-HYBRID",
            user_message="AI Agent khác chatbot thường ở điểm nào?",
            store=store,
            rag=rag,
            staging=staging,
        )
        assert "từ gemini" in r1["assistant_message"]["content"]
        assert r1["routed_buckets"] == []

        # 2. Câu hỏi chuyên môn ISO ở lượt 2 -> truyền lịch sử nhiều lượt + truy xuất RAG nội bộ
        r2 = run_chat_with_memory(
            session_id="TG-HYBRID",
            user_message="Điều khoản 7.5 ISO 9001:2015 kiểm soát thông tin dạng văn bản thế nào?",
            store=store,
            rag=rag,
            staging=staging,
        )
        assert "từ gemini" in r2["assistant_message"]["content"]
        assert len(r2["routed_buckets"]) >= 1
        assert len(captured_calls[-1]["messages"]) == 3  # user 1 -> assistant 1 -> user 2

        # 3. Giả lập Gemini mất mạng -> tự động hạ cánh dự phòng sang Ollama Local không lỗi
        r3 = run_chat_with_memory(
            session_id="TG-HYBRID",
            user_message="TRIGGER_FALLBACK kiểm tra dự phòng offline",
            store=store,
            rag=rag,
            staging=staging,
        )
        assert "từ ollama" in r3["assistant_message"]["content"]
    finally:
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("CHAT_LLM_PROVIDER", "auto")
        monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
        reset_gemini_router()


def test_agent9_sk14_modality_detection_and_hybrid_ollama_to_gemini_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.agents.llm_modality_router_agent import (
        detect_file_modality_and_route_llm,
        get_router_for_decision,
    )
    from src.core.llm_router import reset_gemini_router

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "false")
    monkeypatch.setenv("GEMINI_API_KEY", "AQ.FakeHybridTestKey123456")
    reset_gemini_router()

    try:
        # 1. File Markdown -> NATIVE_MARKDOWN -> giữ Ollama Local (0đ)
        md_file = tmp_path / "huong_dan.md"
        md_file.write_text("# ISO 9001:2015\nNội dung chuẩn.", encoding="utf-8")
        d_md = detect_file_modality_and_route_llm(md_file)
        assert d_md.modality_tag == "NATIVE_MARKDOWN"
        assert d_md.selected_llm_provider == "ollama"
        assert d_md.auto_switched_provider is False

        # 2. File DOCX -> STRUCTURED_DOCX -> giữ Ollama Local (0đ)
        docx_file = tmp_path / "quy_trinh.docx"
        doc = Document()
        doc.add_paragraph("Quy trình kiểm soát tài liệu ISO 9001:2015.")
        doc.save(str(docx_file))
        d_docx = detect_file_modality_and_route_llm(docx_file)
        assert d_docx.modality_tag == "STRUCTURED_DOCX"
        assert d_docx.selected_llm_provider == "ollama"
        assert d_docx.auto_switched_provider is False

        # 3. File PDF có lớp chữ (>= 120 ký tự/trang) -> PDF_TEXT_LAYER -> giữ Ollama Local (0đ)
        pdf_text = tmp_path / "text_layer.pdf"
        _write_minimal_pdf(
            pdf_text,
            [
                "TIEU CHUAN QUOC GIA TCVN ISO 9001:2015 HE THONG QUAN LY CHAT LUONG",
                "Dieu khoan 7.5 Thong tin dang van ban: To chuc phai kiem soat viec tao lap, cap nhat va luu tru.",
                "Bao dam tinh san sang, thich hop cho su dung va bao ve day du tinh bao mat cung nhu toan ven.",
            ],
        )
        d_pdf_text = detect_file_modality_and_route_llm(pdf_text)
        assert d_pdf_text.modality_tag == "PDF_TEXT_LAYER"
        assert d_pdf_text.selected_llm_provider == "ollama"
        assert d_pdf_text.auto_switched_provider is False

        # 4. File PDF scan ảnh (0 ký tự chữ) -> PDF_SCANNED_IMAGE -> TỰ ĐỘNG chuyển sang Gemini Native PDF OCR!
        pdf_scan = tmp_path / "scanned_image_only.pdf"
        _write_minimal_pdf(pdf_scan, [""])
        d_pdf_scan = detect_file_modality_and_route_llm(pdf_scan)
        assert d_pdf_scan.modality_tag == "PDF_SCANNED_IMAGE"
        assert d_pdf_scan.selected_llm_provider == "gemini"
        assert d_pdf_scan.auto_switched_provider is True
        assert d_pdf_scan.requires_cloud_ocr is True
        assert d_pdf_scan.recommended_engine == "gemini_native_pdf_ocr_md"

        ocr_router = get_router_for_decision(d_pdf_scan)
        assert ocr_router.provider == "gemini"
        assert ocr_router.is_dry_run is False
    finally:
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
        reset_gemini_router()


def test_v3_bounded_hot_memory_fts5_tenant_isolation_and_lineage(tmp_path: Path) -> None:
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.persistent_store import PersistentWebMemoryStore
    from src.knowledge.session_compressor import (
        MAX_PROJECT_RULES_CHARS,
        MAX_USER_PREFERENCES_CHARS,
        build_bounded_hot_memory,
        maybe_compress_session_lineage,
    )

    # 1. Bounded Hot Memory: vượt trần 2.000 / 1.200 ký tự phải tự động hợp nhất gọn vào đúng trần cứng
    huge_rules = [f"Quy tắc kiểm soát dự án số {i}: luôn tuân thủ chuẩn ISO 9001:2015 và TCVN 6909:2001 cho nhà xưởng khu công nghiệp." for i in range(40)]
    huge_prefs = [f"Ưu tiên người dùng số {i}: trình bày ngắn gọn, đánh số A. I. 1. a. rõ ràng cho ban giám đốc." for i in range(30)]
    hot = build_bounded_hot_memory(project_rules=huge_rules, user_preferences=huge_prefs)
    assert hot["project_rules_consolidated"] is True
    assert hot["user_preferences_consolidated"] is True
    assert len(hot["project_rules_block"]) <= MAX_PROJECT_RULES_CHARS
    assert len(hot["user_preferences_block"]) <= MAX_USER_PREFERENCES_CHARS

    # 2. Cold Session Archive FTS5 + Cô lập đa khách hàng (Tenant Isolation)
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "v3_fts5.db")
    store = PersistentWebMemoryStore(adapter=db)
    store.create_session(session_id="SES-A1", title="Khách A Phiên 1", company_name="Công ty Alpha", tax_code="MST-ALPHA")
    store.create_session(session_id="SES-B1", title="Khách B Phiên 1", company_name="Công ty Beta", tax_code="MST-BETA")

    store.append_message(
        "SES-A1",
        role="user",
        content="Nhà máy Alpha cần tích hợp quy chuẩn QCVN 16 cho dây chuyền thép tiền chế tại Bắc Ninh.",
        client_key="MST-ALPHA",
    )
    store.append_message(
        "SES-B1",
        role="user",
        content="Nhà máy Beta sản xuất thực phẩm đông lạnh theo ISO 22000 tại Cần Thơ (tuyệt mật).",
        client_key="MST-BETA",
    )

    # Tìm đúng của khách A (kể cả gõ không dấu) và TUYỆT ĐỐI không rò rỉ dữ liệu khách B
    hits_a = store.search_past_sessions("QCVN 16 Bac Ninh", client_key="MST-ALPHA", limit=5)
    assert len(hits_a) == 1
    assert hits_a[0]["session_id"] == "SES-A1"

    cross_attempt = store.search_past_sessions("ISO 22000 Can Tho", client_key="MST-ALPHA", limit=5)
    assert cross_attempt == []

    # 3. Session Lineage Compression: chuỗi tóm tắt phải gắn đúng parent_summary_id
    for idx in range(1, 15):
        store.append_message(
            "SES-A1",
            role="user" if idx % 2 else "assistant",
            content=f"Lượt trao đổi chi tiết số {idx}: " + ("Nội dung phân tích điều khoản ISO 9001 & 14001. " * 12),
            client_key="MST-ALPHA",
        )
    msgs_1 = store.get_messages("SES-A1", limit=50)
    lin_1 = maybe_compress_session_lineage(
        session_id="SES-A1",
        client_key="MST-ALPHA",
        messages=msgs_1,
        store=store,
        max_history_chars=1500,
        keep_recent_turns=4,
    )
    assert lin_1["compressed_now"] is True
    assert lin_1["latest_summary_id"].startswith("SUM-")
    assert lin_1["parent_summary_id"] == ""
    assert len(lin_1["recent_messages"]) == 4

    # Thêm tiếp lượt mới để kích hoạt vòng nén phả hệ thứ 2 -> parent_summary_id phải trỏ về bản tóm tắt thứ 1
    for idx in range(15, 25):
        store.append_message(
            "SES-A1",
            role="user" if idx % 2 else "assistant",
            content=f"Lượt bổ sung số {idx}: " + ("Cập nhật danh mục hồ sơ hợp quy phương thức 5 PT5. " * 12),
            client_key="MST-ALPHA",
        )
    msgs_2 = store.get_messages("SES-A1", limit=60)
    lin_2 = maybe_compress_session_lineage(
        session_id="SES-A1",
        client_key="MST-ALPHA",
        messages=msgs_2,
        store=store,
        max_history_chars=1500,
        keep_recent_turns=4,
    )
    assert lin_2["compressed_now"] is True
    assert lin_2["parent_summary_id"] == lin_1["latest_summary_id"]


def test_v3_hardware_profiler_and_llama_cpp_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from src.core.hardware_profiler import evaluate_hardware_profile
    from src.core.llm_router import GeminiRouter, reset_gemini_router

    # 1. Mock GPU 4 GB (GTX 1650 + 16 GB RAM) chạy qwen2.5:7b -> YELLOW, ctx=4096, sequential=True
    p_4g = evaluate_hardware_profile(
        provider="ollama",
        dry_run=False,
        model_name="qwen2.5:7b",
        configured_num_ctx=4096,
        keep_alive="15m",
        nvidia_smi_output="NVIDIA GeForce GTX 1650, 4096, 3900",
        ram_override_mb=(16384, 10000),
    )
    assert p_4g.hardware_fit == "yellow"
    assert p_4g.effective_num_ctx == 4096
    assert p_4g.sequential_subagents_recommended is True
    assert p_4g.idle_unload_minutes == 15

    # 2. Mock GPU 8 GB chạy qwen2.5:7b -> GREEN, tự nới ctx >= 8192
    p_8g = evaluate_hardware_profile(
        provider="ollama",
        dry_run=False,
        model_name="qwen2.5:7b",
        configured_num_ctx=4096,
        nvidia_smi_output="NVIDIA GeForce RTX 4060, 8192, 7600",
        ram_override_mb=(16384, 10000),
    )
    assert p_8g.hardware_fit == "green"
    assert p_8g.effective_num_ctx >= 8192

    # 3. Mock GPU 24 GB -> GREEN, tự nới ctx = 16384
    p_24g = evaluate_hardware_profile(
        provider="ollama",
        dry_run=False,
        model_name="qwen2.5:7b",
        configured_num_ctx=4096,
        nvidia_smi_output="NVIDIA GeForce RTX 4090, 24576, 23000",
        ram_override_mb=(65536, 48000),
    )
    assert p_24g.hardware_fit == "green"
    assert p_24g.effective_num_ctx == 16384

    # 4. Mock thiếu VRAM & RAM -> RED, hạ ctx xuống 2048
    p_red = evaluate_hardware_profile(
        provider="ollama",
        dry_run=False,
        model_name="qwen2.5:14b",
        configured_num_ctx=4096,
        nvidia_smi_output="",
        ram_override_mb=(4096, 1500),
    )
    assert p_red.hardware_fit == "red"
    assert p_red.effective_num_ctx == 2048

    # 5. Môi trường Cloud / Dry-Run -> cloud_managed tức thì
    p_cloud = evaluate_hardware_profile(provider="gemini", dry_run=True)
    assert p_cloud.hardware_fit == "cloud_managed"

    # 6. Kiểm chứng backend tùy chọn LOCAL_BACKEND=llama_cpp (OpenAI-compatible)
    class _DummyResp:
        def __init__(self, payload: dict) -> None:
            self._p = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._p

    class _FakeLlamaServerClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def post(self, url: str, json: dict) -> _DummyResp:
            if url.endswith("/v1/embeddings"):
                return _DummyResp({"data": [{"embedding": [0.1, 0.2, 0.3]} for _ in json["input"]]})
            assert url.endswith("/v1/chat/completions")
            return _DummyResp(
                {
                    "choices": [{"message": {"content": "Phản hồi từ llama-server cục bộ."}}],
                    "usage": {"total_tokens": 42},
                }
            )

    monkeypatch.setattr(httpx, "Client", _FakeLlamaServerClient)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LOCAL_BACKEND", "llama_cpp")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "false")
    reset_gemini_router()
    try:
        r = GeminiRouter()
        assert r.is_llama_cpp is True
        assert r.auth_mode == "llama_cpp_local"
        assert "llama-server" in r.generate_text("Xin chào", tier="gemini_pro")
        assert len(r.embed_texts(["ISO 9001"])[0]) == 3
    finally:
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("LOCAL_BACKEND", "ollama")
        monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
        reset_gemini_router()


def test_v3_safe_skill_evolution_staging_backup_and_frontmatter_lock(tmp_path: Path) -> None:
    import shutil

    from src.agents.skill_reflector import reflect_on_qa_recovery
    from src.core.settings import PROJECT_ROOT
    from src.core.skill_loader import _frontmatter_sha256, apply_skill_patch_safely, validate_skill_file
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.staging_memory import KnowledgeStagingStore

    tmp_skills = tmp_path / "skills"
    tmp_skills.mkdir(parents=True, exist_ok=True)
    src_sk05 = PROJECT_ROOT / "skills" / "05-iso-document-tailoring.md"
    dst_sk05 = tmp_skills / src_sk05.name
    shutil.copy2(src_sk05, dst_sk05)
    original_content = dst_sk05.read_text(encoding="utf-8")
    original_fm_hash = _frontmatter_sha256(original_content)

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "v3_skill_evo.db")
    staging = KnowledgeStagingStore(adapter=db)

    # 1. Không chạy nếu retry_count == 0 (chỉ học khi đã từng lỗi và tự sửa đạt!)
    no_patch = reflect_on_qa_recovery(
        session_id="SES-EVO",
        task_id="ISO-EVO-1",
        retry_count=0,
        qa_passed_all=True,
        prior_error_messages=["Lỗi giả định"],
        staging_store=staging,
    )
    assert no_patch is None

    # 2. Giả lập QA fail vòng 1 (sót tên DN mẫu cũ) -> sửa đạt ở vòng 2 -> đẩy vào Staging (entry_type='skill_patch')
    staged = reflect_on_qa_recovery(
        session_id="SES-EVO",
        task_id="ISO-EVO-1",
        retry_count=1,
        qa_passed_all=True,
        prior_error_messages=["[ST-IMS-01] Phát hiện rò rỉ tên doanh nghiệp mẫu cũ 'CÔNG TY MẪU ABC' trong bảng phụ lục."],
        default_target_skill_id="SK-05",
        staging_store=staging,
    )
    assert staged is not None
    assert staged["entry_type"] == "skill_patch"
    assert staged["target_skill_id"] == "SK-05"
    # Tuyệt đối chưa tự ghi đè file Skill trước khi con người duyệt!
    assert dst_sk05.read_text(encoding="utf-8") == original_content

    # 3. Con người duyệt bản vá -> tự backup vào skills/_history/, vá thân Markdown & giữ nguyên 100% SHA-256 Frontmatter
    rev = staging.review_candidates(
        [{"candidate_id": staged["candidate_id"], "decision": "approve"}],
        skills_dir=tmp_skills,
    )
    assert rev["approved_count"] == 1
    assert rev["skill_patches_applied"] == 1
    backups = list((tmp_skills / "_history").glob("05-iso-document-tailoring_*.md"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original_content

    patched_content = dst_sk05.read_text(encoding="utf-8")
    assert "Skill Patch" in patched_content
    assert _frontmatter_sha256(patched_content) == original_fm_hash
    assert validate_skill_file(dst_sk05).skill_id == "SK-05"

    # 4. Chặn đứng 100% bản vá cố sửa allowed_tools / YAML Frontmatter (No Privilege Escalation)
    with pytest.raises(ValueError, match="No Privilege Escalation|YAML Frontmatter"):
        apply_skill_patch_safely(
            skill_id="SK-05",
            proposed_section="Negative Constraints",
            markdown_addition="allowed_tools:\n  - delete_all_databases",
            skills_dir=tmp_skills,
        )


def test_v3_bounded_dynamic_subagents_max3_budget_guard_and_gpu_sequential(tmp_path: Path) -> None:
    from src.agents.sub_agent_runner import (
        MAX_SUBAGENTS,
        execute_single_subagent,
        plan_bounded_subtasks,
        run_research_aggregator_node,
        run_sequential_bounded_research_node,
        should_run_sequential_for_hardware,
    )
    from src.core.hardware_profiler import evaluate_hardware_profile
    from src.core.llm_router import GeminiRouter
    from src.core.state import SubTaskSpec

    profile = _sample_complex_profile()

    # 1. Boss đề xuất 5 nhánh con -> tự cắt cứng tối đa 3 nhánh (MAX_SUBAGENTS = 3)
    five_candidates = [
        SubTaskSpec(sub_task_id=f"SUB-{i}", topic=f"Chủ đề {i}", query=f"ISO 9001 mục {i}", allowed_buckets=["kb_iso_standards"])
        for i in range(1, 6)
    ]
    bounded = plan_bounded_subtasks(profile, candidate_subtasks=five_candidates)
    assert len(bounded) == MAX_SUBAGENTS == 3

    # 2. Chế độ Sequential tự bật trên GPU 4 GB (YELLOW) và tắt trên Cloud
    hw_4g = evaluate_hardware_profile(
        provider="ollama",
        dry_run=False,
        model_name="qwen2.5:7b",
        nvidia_smi_output="NVIDIA GeForce GTX 1650, 4096, 3900",
        ram_override_mb=(16384, 10000),
    )
    hw_cloud = evaluate_hardware_profile(provider="gemini", dry_run=False)
    assert should_run_sequential_for_hardware(hw_profile=hw_4g) is True
    assert should_run_sequential_for_hardware(hw_profile=hw_cloud) is False

    # 3. Chạy thực tế Sequential Bounded trên RAG cục bộ
    db_file = tmp_path / "subagent_rag.db"
    ingest_all_knowledge_buckets(db_path=db_file, clear_existing=True)
    rag = PartitionedAgenticRAG(db_path=db_file)

    seq_res = run_sequential_bounded_research_node(
        {"task_id": "T-SUB", "company_profile": profile, "sub_tasks": plan_bounded_subtasks(profile)},  # type: ignore[arg-type]
        rag=rag,
    )
    findings = seq_res["sub_agent_findings"]
    assert 2 <= len(findings) <= 3
    assert all(f.execution_mode == "sequential_bounded" for f in findings)
    agg = run_research_aggregator_node({"task_id": "T-SUB", "sub_agent_findings": findings})  # type: ignore[arg-type]
    assert "### [SUB-" in agg["research_brief_vi"]

    # 4. Giả lập ngân sách Token cạn còn dưới 25% -> dừng sớm an toàn
    low_budget_router = GeminiRouter()
    low_budget_router.total_tokens_used = int(low_budget_router.max_budget_tokens * 0.80)
    aborted = execute_single_subagent(bounded[0], rag=rag, router=low_budget_router)
    assert aborted.aborted_due_to_budget is True
    assert aborted.execution_mode == "skipped_budget"


def test_v3_sandbox_hardening_blocks_attacks_and_runs_valid_analysis() -> None:
    from src.tools.sandbox_executor import MAX_SANDBOX_OUTPUT_CHARS, run_sandboxed_analysis

    # 1. Chặn tuyệt đối các payload tấn công hệ thống & thoát sandbox
    malicious_payloads = [
        "import os\nos.system('echo hacked')",
        "print(open('.env').read())",
        "__import__('subprocess').run(['cmd'])",
        "x = ().__class__.__bases__[0].__subclasses__()",
        "from pathlib import Path\nprint(Path('.env').read_text())",
    ]
    for payload in malicious_payloads:
        res = run_sandboxed_analysis(payload, prefer_docker=False, timeout_seconds=3.0)
        assert res.success is False
        assert res.mode == "blocked_security"
        assert res.blocked_reason

    # 2. Chặn và ngắt cứng vòng lặp vô tận đúng timeout
    loop_res = run_sandboxed_analysis("while True:\n    pass", prefer_docker=False, timeout_seconds=1.2)
    assert loop_res.success is False
    assert loop_res.timed_out is True

    # 3. Thực thi mã phân tích bảng dữ liệu CSV/JSON hợp lệ & trả JSON sạch
    valid_code = """
import csv, io, json, statistics
rows = list(csv.DictReader(io.StringIO(INPUT_DATA['csv_text'])))
scores = [float(r['score']) for r in rows]
out = {'count': len(rows), 'total': sum(scores), 'avg': round(statistics.mean(scores), 2)}
print(json.dumps(out, ensure_ascii=False))
"""
    ok_res = run_sandboxed_analysis(
        valid_code,
        input_data={"csv_text": "dept,score\nQA,92\nSX,88\nKho,90\n"},
        prefer_docker=False,
        timeout_seconds=5.0,
    )
    assert ok_res.success is True
    assert ok_res.mode == "subprocess_ast"
    assert ok_res.parsed_json == {"count": 3, "total": 270.0, "avg": 90.0}

    # 4. Cắt ngắn stdout vượt 8.000 ký tự để không nổ cửa sổ ngữ cảnh
    spam_res = run_sandboxed_analysis("print('A' * 12000)", prefer_docker=False, timeout_seconds=3.0)
    assert spam_res.success is True
    assert spam_res.truncated is True
    assert len(spam_res.stdout) <= MAX_SANDBOX_OUTPUT_CHARS + 60


def test_v3_gateway_fail_closed_allowlist_hmac_and_cron_digest(tmp_path: Path) -> None:
    import asyncio
    from datetime import datetime, timedelta

    from api.gateways.base_gateway import (
        BaseMessagingGateway,
        GatewayRuntimeConfig,
        ensure_gateway_allowed_users,
        sign_callback_payload,
        verify_callback_payload,
    )
    from api.scheduler import run_daily_staging_digest_once
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.staging_memory import KnowledgeStagingStore

    # 1. Fail-Closed: từ chối khởi động nếu GATEWAY_ALLOWED_USER_IDS trống
    with pytest.raises(RuntimeError, match="FAIL-CLOSED"):
        ensure_gateway_allowed_users("   ")

    # 2. Ký số HMAC-SHA256 gọn <= 64 bytes (chuẩn Telegram), chống giả mạo & chống hết hạn
    secret = "super-secret-hmac-key-2026"
    tok = sign_callback_payload("s", "STG-12345678", "ok", secret=secret, ttl_seconds=3600, now_ts=1_700_000_000)
    assert len(tok.encode("utf-8")) <= 64

    ok, parsed, err = verify_callback_payload(tok, secret=secret, now_ts=1_700_000_100)
    assert ok is True and err == ""
    assert parsed["entity_id"] == "STG-12345678" and parsed["action"] == "ok"

    # Giả mạo chữ ký -> bị chặn
    bad_tok = tok[:-1] + ("0" if tok[-1] != "0" else "1")
    ok_bad, _, err_bad = verify_callback_payload(bad_tok, secret=secret, now_ts=1_700_000_100)
    assert ok_bad is False and "HMAC" in err_bad

    # Hết hạn -> bị chặn
    ok_exp, _, err_exp = verify_callback_payload(tok, secret=secret, now_ts=1_700_009_999)
    assert ok_exp is False and "hết hạn" in err_exp

    # 3. Kiểm chứng Gateway Allowlist + duyệt Staging qua nút HMAC + Voice-to-Action + Cron 48h
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "v3_gateway.db")
    staging = KnowledgeStagingStore(adapter=db)
    base_time = datetime(2026, 12, 1, 8, 30, 0)
    staged = staging.extract_and_stage_from_chat(
        session_id="TG-99999",
        user_message="Quy chuẩn QCVN 16 áp dụng phương thức 5 kiểm soát quá trình sản xuất định kỳ 12 tháng.",
        assistant_reply="Theo TT 02/2017/TT-BKHCN, phương thức 5 kết hợp thử nghiệm mẫu điển hình và giám sát nhà máy.",
        now=base_time,
    )
    assert len(staged) == 1
    cid = staged[0]["candidate_id"]

    class _MockGateway(BaseMessagingGateway):
        def __init__(self, cfg: GatewayRuntimeConfig, **kw) -> None:
            super().__init__(cfg, **kw)
            self.sent_messages: list[dict] = []

        async def send_text(self, chat_id: str, text: str, *, buttons=None) -> bool:
            self.sent_messages.append({"chat_id": chat_id, "text": text, "buttons": buttons})
            return True

    gw = _MockGateway(
        GatewayRuntimeConfig(enabled=True, bot_token="mock", allowed_user_ids={"99999"}, hmac_secret=secret),
        staging_store=staging,
    )

    # Người lạ ngoài danh sách trắng bị chặn hoàn toàn
    stranger_msg = gw.handle_incoming_text("88888", "Xin chào")
    assert stranger_msg["allowed"] is False

    # Cron chạy ở Ngày thứ 6 (còn 24h <= 48h) -> đẩy thông báo có nút duyệt HMAC về đúng user 99999
    day_6 = base_time + timedelta(days=6)
    cron_report = asyncio.run(run_daily_staging_digest_once(gateway=gw, staging_store=staging, now=day_6))
    assert cron_report["expiring_soon_count"] == 1
    assert cron_report["notifications_sent"] == 1
    assert any(m["buttons"] for m in gw.sent_messages)

    # Lấy nút Approve từ chính tin nhắn Cron vừa đẩy ra và bấm duyệt
    approve_cb = next(m["buttons"][0][0]["callback_data"] for m in gw.sent_messages if m["buttons"])
    # Người lạ giả mạo bấm nút -> bị chặn
    assert gw.handle_signed_callback("88888", approve_cb)["ok"] is False
    # Chủ nhân bấm nút -> duyệt thành công & nạp vào RAG!
    cb_ok = gw.handle_signed_callback("99999", approve_cb)
    assert cb_ok["ok"] is True
    assert cb_ok["result"]["approved_count"] == 1
    assert cb_ok["result"]["total_chunks_added"] >= 1

    # Voice-to-Action chạy được mượt (dry-run offline trả transcript mẫu)
    voice_res = gw.handle_incoming_voice("99999", b"OggS-fake-voice-bytes", mime_type="audio/ogg")
    assert voice_res["allowed"] is True
    assert "Nội dung ghi âm" in voice_res["reply"]


def test_persistent_memory_across_serverless_cold_start(tmp_path: Path) -> None:
    """Mô phỏng 2 Serverless Instance khác nhau trên Vercel dùng chung 1 Database (không chia sẻ RAM)."""
    from src.knowledge.db_adapter import DualDatabaseAdapter
    from src.knowledge.persistent_store import PersistentWebMemoryStore

    shared_db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "vercel_sim.db")
    store_instance_1 = PersistentWebMemoryStore(adapter=shared_db)
    orch_instance_1 = ISOAgentOrchestrator(web_store=store_instance_1)

    profile = _sample_complex_profile()
    res_plan = orch_instance_1.create_plan_hitl1(profile, session_id="SES-COLD-TEST")
    task_id = res_plan["task_id"]
    target_code = res_plan["master_plan"].documents[0].doc_code

    # Giả lập Serverless Instance #2 khởi động lạnh (RAM hoàn toàn trống!)
    store_instance_2 = PersistentWebMemoryStore(adapter=shared_db)
    orch_instance_2 = ISOAgentOrchestrator(web_store=store_instance_2)
    assert task_id not in orch_instance_2._sessions

    # Instance #2 vẫn khôi phục state từ DB và xuất thành công tài liệu + lưu bytes vào DB
    res_doc = orch_instance_2.execute_single_document(task_id, target_code)
    assert res_doc["qa_report"]["passed"] is True

    # Xóa file tạm trên đĩa (mô phỏng Vercel xóa /tmp) -> vẫn lấy được file .docx từ DB!
    rendered_path = Path(res_doc["qa_report"]["docx_path"])
    if rendered_path.exists():
        rendered_path.unlink()
    stored = store_instance_2.get_generated_docx_bytes(task_id, target_code)
    assert stored is not None
    assert len(stored[2]) > 5000


def test_streamlit_ui_headless_apptest() -> None:
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    ui_path = Path(__file__).resolve().parents[1] / "ui" / "app.py"
    at = AppTest.from_file(str(ui_path), default_timeout=25).run()
    assert not at.exception, f"Streamlit UI lỗi khi tải trang: {at.exception}"

    # Bấm Bước 1: Lập kế hoạch tích hợp IMS (HITL #1)
    at.button(key="btn_run_plan").click().run(timeout=25)
    assert not at.exception, f"Streamlit UI lỗi ở Bước 1 HITL #1: {at.exception}"
    assert at.session_state["plan_state"] is not None
    assert at.session_state["plan_state"]["status"] == "awaiting-hitl-1"

    # Bấm Bước 2: Phê duyệt HITL #1 & Sản xuất trọn bộ file Word chuẩn TCVN 6909:2001
    at.button(key="btn_approve_exec").click().run(timeout=30)
    assert not at.exception, f"Streamlit UI lỗi ở Bước 2 HITL #2: {at.exception}"
    assert at.session_state["exec_state"] is not None
    assert at.session_state["exec_state"]["qa_passed_all"] is True
    assert len(at.session_state["exec_state"]["rendered_files"]) >= 7
