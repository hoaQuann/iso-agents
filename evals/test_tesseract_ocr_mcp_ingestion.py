"""Kiểm thử toàn diện công cụ ngoài `tesseract_ocr_mcp` (repo `clone/tesseract`) cho Google Drive & Tải tệp KB."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import unicodedata

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
import pytest

from src.core.llm_router import GeminiRouter, reset_gemini_router
from src.core.settings import get_settings
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_single_file_to_bucket, sync_drive_folder_to_rag
from src.protocols.mcp_client import TesseractMCPClient
from src.sales.rag_ingestor import upload_sales_rag_document
from src.tools.markdown_converter import convert_file_to_structured_markdown
from src.tools.tesseract_ocr_tools import get_tesseract_health


def _load_vietnamese_font(size: int = 30) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        p = Path(candidate)
        if p.is_file():
            return ImageFont.truetype(str(p), size=size)
    return ImageFont.load_default()


def _render_scan_page_image(lines: list[str], *, width: int = 1650, height: int = 2200) -> Image.Image:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = _load_vietnamese_font(32)
    y = 90
    for line in lines:
        draw.text((90, y), line, fill=(15, 15, 15), font=font)
        y += 62
    return img


def _build_scanned_image_only_pdf(pdf_path: Path, pages_lines: list[list[str]]) -> Path:
    pil_pages = [_render_scan_page_image(lines) for lines in pages_lines]
    first, rest = pil_pages[0], pil_pages[1:]
    first.save(str(pdf_path), "PDF", resolution=200.0, save_all=True, append_images=rest)
    return pdf_path


def _make_single_digital_text_pdf_bytes(text_lines: list[str]) -> bytes:
    """Tạo 1 trang PDF có lớp chữ ASCII thuần bằng PDF syntax chuẩn để ghép PDF lai."""
    escaped = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in text_lines]
    ops = ["BT", "/F1 12 Tf", "50 780 Td", "18 TL"]
    for idx, ln in enumerate(escaped):
        if idx == 0:
            ops.append(f"({ln}) Tj")
        else:
            ops.append(f"T* ({ln}) Tj")
    ops.append("ET")
    stream_bytes = "\n".join(ops).encode("latin-1", errors="ignore")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("ascii") + stream_bytes + b"\nendstream endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


def test_tesseract_mcp_health_and_cloned_repo_binding() -> None:
    health = get_tesseract_health()
    assert health["available"] is True
    assert health["supports_vietnamese"] is True
    assert "vie" in health["languages"]
    assert "eng" in health["languages"]
    assert health["pdf_renderer"] == "pypdfium2"
    assert health["repo_dir_exists"] is True
    assert health["using_cloned_repo_tessdata"] is True


def test_multipage_scanned_pdf_5_pages_100pct_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    reset_gemini_router()

    pages_content = [
        [
            "CHƯƠNG I: QUY ĐỊNH CHUNG VỀ HỆ THỐNG ISO 9001:2026",
            "Điều 1. Phạm vi áp dụng cho toàn bộ nhà máy sản xuất thiết bị điện tử.",
            "Tài liệu này tuân thủ tiêu chuẩn trình bày TCVN 6909:2001.",
        ],
        [
            "Điều 2. Kiểm soát thông tin dạng văn bản theo điều khoản 7.5.3",
            "Mọi quy trình vận hành chuẩn SOP phải được phê duyệt trước khi ban hành.",
            "Mã nhận diện hồ sơ: QT-KSTL-02 phiên bản 04.",
        ],
        [
            "CHƯƠNG II: ĐÁNH GIÁ NỘI BỘ THEO ISO 19011:2018",
            "Điều 3. Tần suất đánh giá định kỳ tối thiểu 06 tháng một lần.",
            "Trưởng đoàn đánh giá phải độc lập với bộ phận được đánh giá.",
        ],
        [
            "PHỤ LỤC A: QUY CHUẨN KỸ THUẬT VÀ PHÁP LÝ VIỆT NAM",
            "Nghị định 111/2021/NĐ-CP về nhãn hàng hóa lưu thông trên thị trường.",
            "Thông tư 28/2012/TT-BKHCN quy định công bố hợp chuẩn hợp quy.",
        ],
        [
            "PHỤ LỤC B: BẢNG CHỈ TIÊU KIỂM SOÁT CHẤT LƯỢNG CUỐI CÙNG",
            "Mã chỉ tiêu   Giới hạn cho phép   Phương pháp thử",
            "CT-01         Đạt 99 phần trăm    TCVN 7890:2020",
            "CT-05         Không rò rỉ điện    IEC 60335",
        ],
    ]
    scan_pdf = _build_scanned_image_only_pdf(tmp_path / "ho_so_scan_5_trang.pdf", pages_content)

    # Xác minh PDF gốc hoàn toàn là ảnh scan 0 lớp chữ số
    reader = PdfReader(str(scan_pdf))
    assert len(reader.pages) == 5
    assert sum(len((p.extract_text() or "").strip()) for p in reader.pages) == 0

    conv = convert_file_to_structured_markdown(scan_pdf)
    assert conv.converter_engine == "tesseract_mcp_ocr"
    assert conv.used_gemini_ocr is False
    assert conv.ocr_is_complete is True
    assert conv.ocr_missing_pages == []
    assert conv.ocr_report["total_pages"] == 5
    assert conv.ocr_report["covered_pages"] == 5
    assert conv.ocr_report["ocr_pages"] == 5
    assert unicodedata.is_normalized("NFC", conv.markdown_body)

    for pno in range(1, 6):
        assert f"## Trang {pno}/5" in conv.markdown_body

    low_md = conv.markdown_body.lower()
    assert "9001" in low_md
    assert "7.5.3" in low_md or "qt-kstl-02" in low_md
    assert "19011" in low_md
    assert "111/2021" in low_md or "28/2012" in low_md
    assert "iec 60335" in low_md or "ct-05" in low_md


def test_hybrid_pdf_digital_cover_plus_3_scanned_appendices_no_dropped_pages(tmp_path: Path) -> None:
    """Kiểm định lỗi cũ: trang 1 có > 450 ký tự chữ số (avg > 120) kèm 3 trang phụ lục ảnh scan -> phải lấy đủ cả 4/4 trang!"""
    cover_bytes = _make_single_digital_text_pdf_bytes(
        [
            "QUYET DINH BAN HANH SO TAY CHAT LUONG ISO 9001:2015 VA ISO 14001:2015",
            "Can cu Luat Tieu chuan va Quy chuan ky thuat so 68/2006/QH11 va Luat sua doi 78/2025/QH15;",
            "Can cu chuc nang nhiem vu cua Ban Giam doc va Phong Dam bao Chat luong QA/QC;",
            "Dieu 1: Ban hanh kem theo Quyet dinh nay Tron bo Phu luc Quy trinh kiem soat san xuat.",
            "Dieu 2: Cac Truong bo phan San xuat, Kho van, Ky thuat chiu trach nhiem thi hanh.",
            "Ma van ban: QD-STCL-2026-001 - Trang bia ky so dien tu day du mat do chu tren 500 ky tu.",
        ]
    )
    scanned_tail_pdf = _build_scanned_image_only_pdf(
        tmp_path / "tail_3p.pdf",
        [
            ["PHỤ LỤC 01: LƯU ĐỒ KIỂM SOÁT NGUYÊN VẬT LIỆU ĐẦU VÀO KHO CHÍNH", "Mã biểu mẫu: BM-KHO-01"],
            ["PHỤ LỤC 02: QUY ĐỊNH HIỆU CHUẨN THIẾT BỊ ĐO LƯỜNG ISO 17025:2017", "Mã biểu mẫu: BM-TB-02"],
            ["PHỤ LỤC 03: BIÊN BẢN XỬ LÝ SẢN PHẨM KHÔNG PHÙ HỢP ĐIỀU KHOẢN 8.7", "Mã biểu mẫu: BM-KPH-03"],
        ],
    )

    writer = PdfWriter()
    writer.append(io.BytesIO(cover_bytes))
    writer.append(str(scanned_tail_pdf))
    hybrid_pdf = tmp_path / "hybrid_1_digital_3_scan.pdf"
    with hybrid_pdf.open("wb") as fh:
        writer.write(fh)

    conv = convert_file_to_structured_markdown(hybrid_pdf)
    assert conv.converter_engine == "tesseract_mcp_ocr"
    assert conv.ocr_is_complete is True
    assert conv.ocr_report["total_pages"] == 4
    assert conv.ocr_report["digital_pages"] == 1
    assert conv.ocr_report["ocr_pages"] == 3
    assert conv.ocr_report["covered_pages"] == 4

    body_low = conv.markdown_body.lower()
    assert "qd-stcl-2026-001" in body_low
    assert "bm-kho-01" in body_low
    assert "17025" in body_low
    assert "bm-kph-03" in body_low


def test_stdio_mcp_server_and_drive_and_upload_rag_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    reset_gemini_router()

    # 1. Tạo ảnh PNG scan & PDF scan 3 trang trong thư mục mirror Google Drive
    mirror_root = tmp_path / "drive_mirror"
    laws_dir = mirror_root / "03_VAN_BAN_PHAP_LUAT_VIET_NAM"
    stds_dir = mirror_root / "02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG"
    laws_dir.mkdir(parents=True, exist_ok=True)
    stds_dir.mkdir(parents=True, exist_ok=True)

    png_scan = laws_dir / "NGHI_DINH_SCAN_ATTP_15_2018.png"
    _render_scan_page_image(
        [
            "NGHỊ ĐỊNH 15/2018/NĐ-CP QUY ĐỊNH CHI TIẾT LUẬT AN TOÀN THỰC PHẨM",
            "Điều 4. Thủ tục tự công bố sản phẩm thực phẩm đã qua chế biến bao gói sẵn.",
            "Cơ sở sản xuất áp dụng ISO 22000:2018 hoặc HACCP được miễn giấy chứng nhận đủ điều kiện.",
        ]
    ).save(str(png_scan), format="PNG")

    pdf_3p = _build_scanned_image_only_pdf(
        stds_dir / "SO_TAY_HACCP_SCAN_3P.pdf",
        [
            ["TÀI LIỆU HƯỚNG DẪN ÁP DỤNG HACCP VÀ ISO 22000:2018", "Nguyên tắc 1: Phân tích mối nguy sinh học hóa học vật lý."],
            ["Nguyên tắc 2: Xác định các điểm kiểm soát tới hạn CCP1 và CCP2 trong dây chuyền tiệt trùng."],
            ["Nguyên tắc 3: Thiết lập giới hạn tới hạn nhiệt độ 121 độ C trong 15 phút."],
        ],
    )

    # 2. Gọi MCP Server thật qua tiến trình ngoài `stdio` JSON-RPC 2.0
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "tesseract_ocr_local_file", "arguments": {"file_path": str(png_scan)}},
        },
    ]
    stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "src.protocols.tesseract_ocr_mcp_server"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
        check=True,
    )
    out_lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(out_lines) == 3
    assert out_lines[0]["result"]["serverInfo"]["name"] == "tesseract-ocr-iso-mcp"
    tool_names = {t["name"] for t in out_lines[1]["result"]["tools"]}
    assert {
        "tesseract_ocr_health",
        "tesseract_ocr_local_file",
        "tesseract_ocr_drive_file",
        "tesseract_ocr_ingest_to_rag",
        "tesseract_ocr_start_job",
        "tesseract_ocr_job_status",
    } <= tool_names
    call_res = out_lines[2]["result"]["structuredContent"]
    assert call_res["ok"] is True
    assert "15/2018" in call_res["markdown"] or "22000" in call_res["markdown"]

    # 3. Đồng bộ cây Google Drive -> Kho RAG (cả PNG scan & PDF scan 3 trang)
    monkeypatch.setenv("GDRIVE_AUTH_MODE", "local")
    monkeypatch.setenv("GDRIVE_LOCAL_MIRROR_DIR", str(mirror_root))
    get_settings.cache_clear()
    try:
        db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "tess_rag.db")
        router = GeminiRouter()
        sync_res = sync_drive_folder_to_rag(db=db, router=router)
        assert sync_res["failed_count"] == 0
        assert sync_res["synced_count"] == 2
        for item in sync_res["synced_files"]:
            assert item["converter_engine"] == "tesseract_mcp_ocr"
            assert item["ocr_is_complete"] is True
            assert item["chunks_added"] >= 1

        reg_cnt = int(db.fetchone("SELECT COUNT(*) FROM drive_sync_registry")[0])
        assert reg_cnt == 2

        # 4. Nạp lẻ tệp PDF scan & nạp Sales KB từ ảnh PNG scan
        added_direct = ingest_single_file_to_bucket(pdf_3p, "kb_iso_standards", db=db, router=router)
        assert added_direct >= 1

        sales_up = upload_sales_rag_document(
            filename="bang_gia_scan_2026.png",
            content_bytes=png_scan.read_bytes(),
            bucket_id="kb_org_products",
            db=db,
            router=router,
        )
        assert sales_up["ok"] is True
        assert sales_up["converter_engine"] == "tesseract_mcp_ocr"
        assert sales_up["chunks_ingested"] >= 1
    finally:
        monkeypatch.setenv("GDRIVE_LOCAL_MIRROR_DIR", "sample_drive_templates")
        get_settings.cache_clear()


def test_http_ocr_mcp_routes_and_rbac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("ACCESS_PASSWORD", "UnitTestAdminPass123")
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "bg_job.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "bg_outputs"))
    get_settings.cache_clear()
    reset_gemini_router()

    from api.main import app
    from src.core.user_auth import (
        ADMIN_PRINCIPAL,
        AuthPrincipal,
        get_session_signing_secret,
        is_member_route_allowed,
        issue_session_token,
        normalize_permissions_for_role,
    )

    try:
        client = TestClient(app)
        # 1. Không gửi token -> Fail-Closed 401
        r_unauth = client.get("/api/v1/ocr/status")
        assert r_unauth.status_code == 401

        # 2. Admin token -> 200 OK cho cả /status và JSON-RPC /mcp
        secret = get_session_signing_secret()
        admin_token = issue_session_token(ADMIN_PRINCIPAL, secret=secret)
        headers = {"Authorization": f"Bearer {admin_token}"}

        r_status = client.get("/api/v1/ocr/status", headers=headers)
        assert r_status.status_code == 200
        assert r_status.json()["available"] is True

        r_mcp = client.post(
            "/api/v1/ocr/mcp",
            json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"},
            headers=headers,
        )
        assert r_mcp.status_code == 200
        assert len(r_mcp.json()["result"]["tools"]) == 6

        # 3. Kiểm tra RBAC Fail-Closed: Member bị chặn truy cập /api/v1/ocr/*
        member_p = AuthPrincipal(
            user_id="u_mem1",
            username="sales_mem",
            display_name="Sales Member",
            role="member",
            telegram_user_id="",
            owner_keys=frozenset({"usr:sales_mem"}),
            primary_owner_id="usr:sales_mem",
            permissions=normalize_permissions_for_role("member", None),
        )
        assert is_member_route_allowed("GET", "/api/v1/ocr/status", member_p) is False
        assert is_member_route_allowed("POST", "/api/v1/ocr/mcp", member_p) is False
        assert is_member_route_allowed("POST", "/api/v1/ocr/scan-upload", member_p) is False
        assert is_member_route_allowed("POST", "/api/v1/ocr/jobs/upload", member_p) is False
        assert is_member_route_allowed("GET", "/api/v1/ocr/jobs", member_p) is False
    finally:
        get_settings.cache_clear()


def test_parallel_12_page_scanned_pdf_multi_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiểm định OCR đa luồng 3 workers x lô 4 trang trên PDF scan 12 trang, bảo toàn đúng thứ tự 1..12."""
    from src.tools.tesseract_ocr_tools import ocr_pdf_to_markdown_tesseract

    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    reset_gemini_router()

    pages_content = [
        [
            f"TAI LIEU ISO 9001 TRANG {i:02d}",
            f"Ma dinh danh duy nhat: MA-TRANG-{i:02d}",
            "Kiem soat chat luong theo TCVN 6909:2001.",
        ]
        for i in range(1, 13)
    ]
    pdf_12p = _build_scanned_image_only_pdf(tmp_path / "scan_12_trang.pdf", pages_content)
    cp_dir = tmp_path / "checkpoints"

    md, rep = ocr_pdf_to_markdown_tesseract(
        pdf_12p,
        max_workers=3,
        batch_pages=4,
        use_checkpoint=True,
        checkpoint_dir=cp_dir,
    )
    assert rep["is_complete"] is True
    assert rep["total_pages"] == 12
    assert rep["covered_pages"] == 12
    assert rep["ocr_pages"] == 12
    assert rep["workers_used"] == 3
    assert rep["checkpoint_batch_pages"] == 4
    assert rep["resumed_pages"] == 0
    assert rep["cancelled"] is False
    assert rep["checkpoint_deleted"] is True

    positions = [md.index(f"## Trang {i}/12") for i in range(1, 13)]
    assert positions == sorted(positions)
    for i in range(1, 13):
        assert f"ma-trang-{i:02d}" in md.lower()


def test_checkpoint_and_resume_after_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiểm định hủy hợp tác sau lô 1 (4/8 trang) -> giữ checkpoint -> chạy tiếp bỏ qua 4 trang đã xong -> xóa checkpoint."""
    import threading

    from src.tools.tesseract_ocr_tools import ocr_pdf_to_markdown_tesseract

    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    reset_gemini_router()

    pages_content = [
        [
            f"PHU LUC KIEM TRA TRANG {i:02d}",
            f"Noi dung bao dam chat luong so {i:02d}",
        ]
        for i in range(1, 9)
    ]
    pdf_8p = _build_scanned_image_only_pdf(tmp_path / "scan_8_trang_resume.pdf", pages_content)
    cp_dir = tmp_path / "cp_resume"

    cancel_ev = threading.Event()
    batches_seen: list[int] = []

    def _cancel_after_first_batch(done_p: int, total_p: int, resumed_p: int, batch_idx: int) -> None:
        batches_seen.append(batch_idx)
        if batch_idx >= 1:
            cancel_ev.set()

    md_part, rep_part = ocr_pdf_to_markdown_tesseract(
        pdf_8p,
        max_workers=2,
        batch_pages=4,
        use_checkpoint=True,
        checkpoint_dir=cp_dir,
        progress_callback=_cancel_after_first_batch,
        cancel_event=cancel_ev,
    )
    assert rep_part["cancelled"] is True
    assert rep_part["is_complete"] is False
    assert batches_seen == [1]
    assert rep_part["covered_pages"] == 4
    cp_path = Path(rep_part["checkpoint_path"])
    assert cp_path.is_file()
    cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
    assert len(cp_data["pages"]) == 4

    # Lần 2: chạy tiếp từ checkpoint -> khôi phục 4 trang, hoàn tất 8/8, tự xóa checkpoint
    md_full, rep_full = ocr_pdf_to_markdown_tesseract(
        pdf_8p,
        max_workers=2,
        batch_pages=4,
        use_checkpoint=True,
        checkpoint_dir=cp_dir,
    )
    assert rep_full["cancelled"] is False
    assert rep_full["is_complete"] is True
    assert rep_full["resumed_pages"] == 4
    assert rep_full["covered_pages"] == 8
    assert rep_full["checkpoint_deleted"] is True
    assert not cp_path.exists()
    for i in range(1, 9):
        assert f"## Trang {i}/8" in md_full


def test_http_ocr_background_job_e2e_and_member_rbac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiểm định luồng HTTP streaming upload -> OCR job nền -> polling đến khi hoàn tất 100% và nạp RAG."""
    import time

    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("ACCESS_PASSWORD", "UnitTestAdminPass123")
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "bg_job.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "bg_outputs"))
    get_settings.cache_clear()
    reset_gemini_router()

    from api.main import app
    from src.core.user_auth import (
        ADMIN_PRINCIPAL,
        get_session_signing_secret,
        issue_session_token,
    )

    try:
        client = TestClient(app)
        secret = get_session_signing_secret()
        admin_token = issue_session_token(ADMIN_PRINCIPAL, secret=secret)
        headers = {"Authorization": f"Bearer {admin_token}"}

        pdf_3p = _build_scanned_image_only_pdf(
            tmp_path / "bg_job_3p.pdf",
            [
                ["QUY TRINH SAN XUAT ISO 9001:2026 - PHAN 1", "Ma tai lieu: QT-BG-01"],
                ["QUY TRINH KIEM SOAT CHAT LUONG - PHAN 2", "Ma tai lieu: QT-BG-02"],
                ["QUY TRINH DANH GIA NOI BO - PHAN 3", "Ma tai lieu: QT-BG-03"],
            ],
        )

        with pdf_3p.open("rb") as fh:
            r_start = client.post(
                "/api/v1/ocr/jobs/upload",
                headers=headers,
                files={"file": ("bg_job_3p.pdf", fh, "application/pdf")},
                data={
                    "bucket_id": "kb_iso_standards",
                    "force_ocr_all_pages": "true",
                    "ingest_to_rag": "true",
                    "max_workers": "2",
                    "batch_pages": "2",
                },
            )
        assert r_start.status_code == 200
        job_id = r_start.json()["job_id"]
        assert job_id.startswith("ocr_")

        deadline = time.time() + 45.0
        final_snap: dict = {}
        while time.time() < deadline:
            r_poll = client.get(f"/api/v1/ocr/jobs/{job_id}", headers=headers)
            assert r_poll.status_code == 200
            final_snap = r_poll.json()
            if final_snap["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.4)

        assert final_snap.get("status") == "completed", final_snap
        assert final_snap["percent"] == 100.0
        assert final_snap["chunks_added"] >= 1
        assert final_snap["bucket_id"] == "kb_iso_standards"
    finally:
        get_settings.cache_clear()
