"""End-to-end tests for `.doc`, `.docx`, `.xls`, `.xlsx` parsing across Drive Sync & RAG Upload."""

from __future__ import annotations

import struct
from pathlib import Path

import openpyxl
from docx import Document

from src.core.llm_router import GeminiRouter
from src.core.user_auth import ADMIN_PRINCIPAL
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_single_file_to_bucket
from src.sales.rag_ingestor import SUPPORTED_UPLOAD_EXTENSIONS, upload_sales_rag_document
from src.tools.drive_tree_tools import SUPPORTED_EXTS, GoogleDriveTreeService
from src.tools.markdown_converter import convert_file_to_structured_markdown


def _build_ole2_cfb(streams: dict[str, bytes]) -> bytes:
    """Build a valid minimal OLE2 Compound File Binary (512-byte sectors) in pure Python for deterministic testing."""
    sector_size = 512

    def _pad(data: bytes) -> bytes:
        rem = len(data) % sector_size
        return data if rem == 0 else data + b"\x00" * (sector_size - rem)

    # Sector layout:
    # Sector 0: FAT
    # Sector 1: Directory (up to 4 entries of 128 bytes: Root + up to 3 streams)
    # Sector 2+: Stream payloads (> 4096 bytes so mini-stream is bypassed cleanly!)
    stream_items = list(streams.items())
    assert len(stream_items) <= 3

    next_sec = 2
    fat: list[int] = [0xFFFFFFFD, 0xFFFFFFFE]  # Sector 0 = FATSECT, Sector 1 = ENDOFCHAIN (Directory)
    payload_blobs: list[bytes] = []
    dir_meta: list[tuple[str, int, int]] = []

    for name, raw in stream_items:
        # Pad payload in memory only if needed; ensure >= 4096 bytes so standard sectors (not mini-FAT) are used
        eff_raw = raw if len(raw) >= 4096 else (raw + b"\x00" * (4096 - len(raw)))
        padded = _pad(eff_raw)
        n_secs = len(padded) // sector_size
        start_sec = next_sec
        for s_i in range(n_secs):
            fat.append(0xFFFFFFFE if s_i == n_secs - 1 else (start_sec + s_i + 1))
        next_sec += n_secs
        payload_blobs.append(padded)
        dir_meta.append((name, start_sec, len(eff_raw)))

    while len(fat) < 128:
        fat.append(0xFFFFFFFF)
    fat_sector = struct.pack("<128I", *fat[:128])

    def _dir_entry(
        name: str,
        obj_type: int,
        left_id: int,
        right_id: int,
        child_id: int,
        start_sec: int,
        size: int,
    ) -> bytes:
        u16 = name.encode("utf-16-le") + b"\x00\x00"
        name_buf = u16.ljust(64, b"\x00")
        buf = bytearray(128)
        buf[0:64] = name_buf
        struct.pack_into("<HBBIII", buf, 64, len(u16), obj_type, 1, left_id, right_id, child_id)
        struct.pack_into("<II", buf, 116, start_sec, size)
        return bytes(buf)

    # Balanced BST for up to 3 stream children (indices 1, 2, 3)
    entries: list[bytes] = []
    if len(dir_meta) == 2:
        # Root child = 1, right of 1 = 2
        entries.append(_dir_entry("Root Entry", 5, 0xFFFFFFFF, 0xFFFFFFFF, 1, 0xFFFFFFFE, 0))
        entries.append(_dir_entry(dir_meta[0][0], 2, 0xFFFFFFFF, 2, 0xFFFFFFFF, dir_meta[0][1], dir_meta[0][2]))
        entries.append(_dir_entry(dir_meta[1][0], 2, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, dir_meta[1][1], dir_meta[1][2]))
        entries.append(b"\x00" * 128)
    elif len(dir_meta) == 1:
        entries.append(_dir_entry("Root Entry", 5, 0xFFFFFFFF, 0xFFFFFFFF, 1, 0xFFFFFFFE, 0))
        entries.append(_dir_entry(dir_meta[0][0], 2, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, dir_meta[0][1], dir_meta[0][2]))
        entries.extend([b"\x00" * 128, b"\x00" * 128])
    else:
        raise AssertionError("Unsupported test stream count")

    dir_sector = b"".join(entries)

    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HH", header, 24, 0x003E, 0x0003)  # Minor/Major v3
    struct.pack_into("<HHH", header, 28, 0xFFFE, 9, 6)  # Little-endian, 512B sector, 64B mini
    struct.pack_into("<I", header, 44, 1)  # 1 FAT sector
    struct.pack_into("<I", header, 48, 1)  # First dir sector = 1
    struct.pack_into("<I", header, 56, 0x00001000)  # Mini-stream cutoff 4096
    struct.pack_into("<II", header, 60, 0xFFFFFFFE, 0)  # No mini-FAT
    struct.pack_into("<II", header, 68, 0xFFFFFFFE, 0)  # No DIFAT
    struct.pack_into("<I", header, 76, 0)  # FAT at sector 0
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + i * 4, 0xFFFFFFFF)

    return bytes(header) + fat_sector + dir_sector + b"".join(payload_blobs)


def _build_msdoc_binary(text_with_tables: str) -> bytes:
    """Create a genuine OLE2 MS-DOC binary (`WordDocument` FIB + `1Table` Clx PlcPcd UTF-16LE)."""
    text_offset = 0x0800
    utf16_payload = text_with_tables.encode("utf-16-le")
    wdoc = bytearray(max(4096, text_offset + len(utf16_payload) + 64))
    struct.pack_into("<H", wdoc, 0x0000, 0xA5EC)  # wIdent Word 97-2003
    struct.pack_into("<H", wdoc, 0x000A, 0x0200)  # fWhichTblStm = 1 ("1Table")

    char_count = len(text_with_tables)
    # PlcPcd: cp[0]=0, cp[1]=char_count (8 bytes) + 1 Pcd (8 bytes, fc at bytes [2:6] uncompressed UTF-16LE)
    pcd = bytearray(8)
    struct.pack_into("<I", pcd, 2, text_offset)  # bit 30 == 0 -> UTF-16LE at byte offset `text_offset`
    plc = struct.pack("<II", 0, char_count) + bytes(pcd)
    clx = b"\x02" + struct.pack("<I", len(plc)) + plc

    fc_clx = 64
    tbl = bytearray(max(4096, fc_clx + len(clx) + 64))
    tbl[fc_clx : fc_clx + len(clx)] = clx
    struct.pack_into("<II", wdoc, 0x01A2, fc_clx, len(clx))
    wdoc[text_offset : text_offset + len(utf16_payload)] = utf16_payload

    return _build_ole2_cfb({"WordDocument": bytes(wdoc), "1Table": bytes(tbl)})


def _build_biff8_xls_binary(sheet_name: str, rows: list[list[str]]) -> bytes:
    """Create a genuine OLE2 BIFF8 Excel 97–2003 `.xls` binary readable by `xlrd`."""

    def _rec(opcode: int, payload: bytes = b"") -> bytes:
        return struct.pack("<HH", opcode, len(payload)) + payload

    def _biff8_unicode(s: str) -> bytes:
        raw = s.encode("utf-16-le")
        return struct.pack("<HB", len(s), 0x01) + raw

    def _biff8_short_unicode(s: str) -> bytes:
        raw = s.encode("utf-16-le")
        return struct.pack("<BB", len(s), 0x01) + raw

    # Build Worksheet substream first so we know exact BOUNDSHEET byte offset
    all_strings: list[str] = []
    cell_records: list[bytes] = []
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            sst_idx = len(all_strings)
            all_strings.append(val)
            # LABELSST (0x00FD): row(H), col(H), xf(H), sst_idx(I)
            cell_records.append(_rec(0x00FD, struct.pack("<HHHI", r_idx, c_idx, 0, sst_idx)))

    sheet_stream = (
        _rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0010, 0x0DBB, 1996, 0, 0x0006))  # BOF Worksheet
        + _rec(0x0200, struct.pack("<IIHH", 0, len(rows), 0, max((len(r) for r in rows), default=1)))  # DIMENSIONS
        + b"".join(cell_records)
        + _rec(0x000A)  # EOF
    )

    sst_payload = struct.pack("<II", len(all_strings), len(all_strings)) + b"".join(
        _biff8_unicode(s) for s in all_strings
    )

    globals_prefix = (
        _rec(0x0809, struct.pack("<HHHHII", 0x0600, 0x0005, 0x0DBB, 1996, 0, 0x0006))  # BOF Workbook Globals
        + _rec(0x0042, struct.pack("<H", 1200))  # CODEPAGE UTF-16
        + _rec(0x00E0, b"\x00" * 20)  # Dummy XF record index 0
    )
    boundsheet_body_without_pos = struct.pack("<H", 0x0000) + _biff8_short_unicode(sheet_name)
    boundsheet_len = 4 + 4 + len(boundsheet_body_without_pos)
    globals_suffix = _rec(0x00FC, sst_payload) + _rec(0x000A)  # SST + EOF
    sheet_bof_offset = len(globals_prefix) + boundsheet_len + len(globals_suffix)
    boundsheet_rec = _rec(0x0085, struct.pack("<I", sheet_bof_offset) + boundsheet_body_without_pos)

    workbook_stream = globals_prefix + boundsheet_rec + globals_suffix + sheet_stream
    return _build_ole2_cfb({"Workbook": workbook_stream})


def test_extensions_enabled_in_drive_and_sales_upload() -> None:
    for ext in (".docx", ".doc", ".xlsx", ".xls", ".pdf", ".md", ".txt"):
        assert ext in SUPPORTED_EXTS
        assert ext in SUPPORTED_UPLOAD_EXTENSIONS


def test_convert_and_ingest_doc_xls_xlsx_docx_and_drive_scan(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "test_rag.db")
    router = GeminiRouter()

    # 1. Native OLE2 .doc with Vietnamese headings & Word table (\x07)
    doc_path = tmp_path / "QT_Kiem_Soat_Tai_Lieu_Cu.doc"
    doc_raw_content = (
        "CHƯƠNG I QUY ĐỊNH KIỂM SOÁT TÀI LIỆU ISO 9001\r"
        "Điều 1. Phạm vi áp dụng cho toàn bộ quy trình kiểm soát hồ sơ chất lượng.\r"
        "Mã biểu mẫu\x07Tên biểu mẫu\x07\x07\r"
        "BM-01\x07Danh mục tài liệu nội bộ đang hiệu lực\x07\x07\r"
    )
    doc_path.write_bytes(_build_msdoc_binary(doc_raw_content))
    conv_doc = convert_file_to_structured_markdown(doc_path, router=router)
    assert conv_doc.converter_engine == "olefile_msdoc_structured_md"
    assert "QUY ĐỊNH KIỂM SOÁT TÀI LIỆU ISO 9001" in conv_doc.markdown_body
    assert "| Mã biểu mẫu | Tên biểu mẫu |" in conv_doc.markdown_body
    assert "| BM-01 | Danh mục tài liệu nội bộ đang hiệu lực |" in conv_doc.markdown_body

    # 2. Native BIFF8 .xls read via xlrd
    xls_path = tmp_path / "Bang_Danh_Muc_Thiet_Bi.xls"
    xls_bytes = _build_biff8_xls_binary(
        "ThietBiDo",
        [
            ["Mã TB", "Tên thiết bị đo lường", "Chu kỳ hiệu chuẩn"],
            ["TB-01", "Cân phân tích điện tử phòng QA", "12 tháng"],
            ["TB-02", "Nhiệt kế hồng ngoại kho lạnh", "06 tháng"],
        ],
    )
    xls_path.write_bytes(xls_bytes)
    conv_xls = convert_file_to_structured_markdown(xls_path, router=router)
    assert conv_xls.converter_engine == "xlrd_structured_md"
    assert "## Sheet: ThietBiDo" in conv_xls.markdown_body
    assert "| TB-01 | Cân phân tích điện tử phòng QA | 12 tháng |" in conv_xls.markdown_body

    # 3. Native .xlsx read via openpyxl
    xlsx_path = tmp_path / "Bao_Gia_Khung_Dich_Vu.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BangGiaISO"
    ws.append(["Gói dịch vụ", "Tiêu chuẩn", "Số ngày công"])
    ws.append(["Tư vấn trọn gói PA1", "ISO 9001:2015", 8])
    wb.save(xlsx_path)
    conv_xlsx = convert_file_to_structured_markdown(xlsx_path, router=router)
    assert conv_xlsx.converter_engine == "openpyxl_structured_md"
    assert "## Sheet: BangGiaISO" in conv_xlsx.markdown_body
    assert "Tư vấn trọn gói PA1" in conv_xlsx.markdown_body

    # 4. Native .docx read via python-docx
    docx_path = tmp_path / "So_Tay_Chat_Luong.docx"
    d = Document()
    d.add_heading("Sổ tay chất lượng doanh nghiệp", level=1)
    d.add_paragraph("Áp dụng hệ thống quản lý chất lượng theo tiêu chuẩn quốc tế.")
    d.save(docx_path)

    # 5. Ingest all 4 formats into General/Domain RAG & Sales KB upload
    c_doc = ingest_single_file_to_bucket(doc_path, "kb_doc_control_and_ims", db=db, router=router)
    c_xls = ingest_single_file_to_bucket(xls_path, "kb_productivity_tools", db=db, router=router)
    c_xlsx = ingest_single_file_to_bucket(xlsx_path, "kb_org_products", db=db, router=router)
    c_docx = ingest_single_file_to_bucket(docx_path, "kb_iso_standards", db=db, router=router)
    assert c_doc >= 1 and c_xls >= 1 and c_xlsx >= 1 and c_docx >= 1

    up_doc = upload_sales_rag_document(
        filename="Quy_Trinh_Chao_Thau_Cu.doc",
        content_bytes=doc_path.read_bytes(),
        bucket_id="kb_sales_playbook",
        principal=ADMIN_PRINCIPAL,
        db=db,
        router=router,
    )
    up_xls = upload_sales_rag_document(
        filename="Khung_Gia_Cu_2025.xls",
        content_bytes=xls_bytes,
        bucket_id="kb_sales_playbook",
        principal=ADMIN_PRINCIPAL,
        db=db,
        router=router,
    )
    assert up_doc["ok"] is True and up_doc["chunks_ingested"] >= 1
    assert up_xls["ok"] is True and up_xls["chunks_ingested"] >= 1

    # 6. Local Google Drive tree scanner discovers .doc, .xls, .xlsx, .docx
    drive_root = tmp_path / "mock_drive"
    (drive_root / "02_Tieu_Chuan_Va_Phuong_Phap").mkdir(parents=True)
    for src_fp in (doc_path, xls_path, xlsx_path, docx_path):
        (drive_root / "02_Tieu_Chuan_Va_Phuong_Phap" / src_fp.name).write_bytes(src_fp.read_bytes())

    client = GoogleDriveTreeService()
    tree = client._scan_local_mirror_tree(drive_root)
    discovered_exts = {n["extension"] for n in tree["nodes"] if n["kind"] == "file"}
    assert {".doc", ".xls", ".xlsx", ".docx"}.issubset(discovered_exts)
