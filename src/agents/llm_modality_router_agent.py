"""Agent 9: LLM Modality Router Agent (Skill SK-14) — Nhận diện tag định dạng tài liệu & tự động chuyển đổi LLM (Ollama Local <-> Gemini Native PDF OCR)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry

ModalityTag = Literal[
    "NATIVE_MARKDOWN",
    "STRUCTURED_DOCX",
    "STRUCTURED_XLSX",
    "PLAIN_TEXT",
    "PDF_TEXT_LAYER",
    "PDF_SCANNED_IMAGE",
    "IMAGE_DIAGRAM",
    "UNSUPPORTED",
]

ProviderChoice = Literal["ollama", "gemini", "none"]

SCANNED_PDF_MIN_CHARS_PER_PAGE = 120.0


class ModalityRoutingDecision(BaseModel):
    """Kết quả nhận diện định dạng & quyết định chọn LLM của Agent 9 (SK-14)."""

    file_name: str
    modality_tag: ModalityTag
    selected_llm_provider: ProviderChoice
    selected_model: str = ""
    recommended_engine: str = ""
    requires_cloud_ocr: bool = False
    auto_switched_provider: bool = False
    pdf_page_count: int = 0
    pdf_avg_chars_per_page: float = 0.0
    pdf_sparse_page_count: int = 0
    file_size_mb: float = 0.0
    recommended_batch_pages: int = 8
    external_ocr_mcp: str = ""
    external_ocr_available: bool = False
    reason_vi: str = ""


def _probe_pdf_text_density(file_path: Path) -> tuple[int, float, int, bool]:
    """Khảo sát nhanh số trang, mật độ chữ trung bình & số trang ảnh scan (< 80 ký tự chữ/số)."""
    import re

    page_texts: list[str] = []
    is_encrypted = False

    try:
        import pymupdf  # type: ignore

        with pymupdf.open(str(file_path)) as pdf:
            is_encrypted = bool(getattr(pdf, "is_encrypted", False))
            page_texts = [(page.get_text("text") or "").strip() for page in pdf]
    except Exception:
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(file_path))
            is_encrypted = bool(reader.is_encrypted)
            if not is_encrypted:
                page_texts = [(page.extract_text() or "").strip() for page in reader.pages]
        except Exception:
            return 1, 0.0, 1, False

    page_count = max(1, len(page_texts))
    total_chars = sum(len(t) for t in page_texts)
    avg_chars = total_chars / page_count
    sparse_count = sum(1 for t in page_texts if len(re.findall(r"[0-9A-Za-zÀ-ỹ]", t)) < 80)
    return page_count, round(avg_chars, 1), sparse_count, is_encrypted


def _route_pdf_modality(
    path: Path,
    *,
    settings: Any,
    base_provider: ProviderChoice,
    size_mb: float,
) -> ModalityRoutingDecision:
    from src.tools.tesseract_ocr_tools import is_tesseract_ocr_ready

    tess_ready = bool(settings.ocr_prefer_tesseract and is_tesseract_ocr_ready())
    tess_mcp_name = "tesseract_ocr_mcp" if tess_ready else ""
    page_count, avg_chars, sparse_pages, is_encrypted = _probe_pdf_text_density(path)
    if not is_encrypted and avg_chars >= SCANNED_PDF_MIN_CHARS_PER_PAGE:
        model_name = settings.ollama_model_pro if base_provider == "ollama" else settings.gemini_model_flash
        hybrid_note = (
            f" (có {sparse_pages}/{page_count} trang phụ lục ảnh sẽ được bù tự động bằng {tess_mcp_name})"
            if (sparse_pages > 0 and tess_ready)
            else ""
        )
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="PDF_TEXT_LAYER",
            selected_llm_provider=base_provider,
            selected_model=model_name,
            recommended_engine="pypdf_structured_md",
            requires_cloud_ocr=False,
            auto_switched_provider=False,
            pdf_page_count=page_count,
            pdf_avg_chars_per_page=avg_chars,
            pdf_sparse_page_count=sparse_pages,
            file_size_mb=size_mb,
            external_ocr_mcp=tess_mcp_name,
            external_ocr_available=tess_ready,
            reason_vi=(
                f"PDF có lớp chữ sạch ({page_count} trang, trung bình {avg_chars:.0f} ký tự/trang){hybrid_note} "
                f"— trích xuất cục bộ và chạy bằng {base_provider.upper()}."
            ),
        )

    if settings.has_valid_gemini_api_key and not settings.dry_run:
        avg_mb_per_page = size_mb / max(1, page_count)
        batch_pages = max(3, min(8, int(6.0 / avg_mb_per_page))) if avg_mb_per_page > 0.7 else 8
        switched = base_provider != "gemini"
        mcp_hint = "ưu tiên quét 100% trang qua `tesseract_ocr_mcp` (clone/tesseract) + dự phòng " if tess_ready else ""
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="PDF_SCANNED_IMAGE",
            selected_llm_provider="gemini",
            selected_model=settings.gemini_model_flash,
            recommended_engine="gemini_native_pdf_ocr_md",
            requires_cloud_ocr=True,
            auto_switched_provider=switched,
            pdf_page_count=page_count,
            pdf_avg_chars_per_page=avg_chars,
            pdf_sparse_page_count=sparse_pages,
            file_size_mb=size_mb,
            recommended_batch_pages=batch_pages,
            external_ocr_mcp=tess_mcp_name,
            external_ocr_available=tess_ready,
            reason_vi=(
                f"Phát hiện PDF scan ảnh ({page_count} trang, {size_mb:.1f} MB, {avg_chars:.0f} ký tự/trang) — "
                f"{mcp_hint}{'tự động chuyển từ Ollama Local sang' if switched else 'sử dụng'} Gemini Native PDF OCR "
                f"(chia lô {batch_pages} trang/lượt) để đọc tiếng Việt chuẩn TCVN 6909."
            ),
        )

    if tess_ready:
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="PDF_SCANNED_IMAGE",
            selected_llm_provider=base_provider,
            selected_model="tesseract:vie",
            recommended_engine="tesseract_mcp_ocr",
            requires_cloud_ocr=False,
            auto_switched_provider=False,
            pdf_page_count=page_count,
            pdf_avg_chars_per_page=avg_chars,
            pdf_sparse_page_count=sparse_pages,
            file_size_mb=size_mb,
            external_ocr_mcp=tess_mcp_name,
            external_ocr_available=True,
            reason_vi=f"Phát hiện PDF scan ảnh ({page_count} trang) — quét cục bộ 100% số trang bằng `tesseract_ocr_mcp` (`vie`, 0đ API).",
        )

    vision_model = settings.ollama_model_vision.strip()
    return ModalityRoutingDecision(
        file_name=path.name,
        modality_tag="PDF_SCANNED_IMAGE",
        selected_llm_provider="ollama" if vision_model else base_provider,
        selected_model=vision_model,
        recommended_engine="ollama_vision_pdf_ocr_md" if vision_model else "ocr_unavailable",
        requires_cloud_ocr=not bool(vision_model),
        auto_switched_provider=False,
        pdf_page_count=page_count,
        pdf_avg_chars_per_page=avg_chars,
        pdf_sparse_page_count=sparse_pages,
        file_size_mb=size_mb,
        recommended_batch_pages=4 if vision_model else 8,
        reason_vi=(
            f"Phát hiện PDF scan ảnh ({page_count} trang) — dùng Ollama Vision ({vision_model})."
            if vision_model
            else f"Phát hiện PDF scan ảnh ({page_count} trang) nhưng chưa cấu hình Tesseract MCP, GEMINI_API_KEY hoặc OLLAMA_MODEL_VISION."
        ),
    )


def _route_image_modality(
    path: Path,
    *,
    suffix: str,
    settings: Any,
    base_provider: ProviderChoice,
    size_mb: float,
) -> ModalityRoutingDecision:
    from src.tools.tesseract_ocr_tools import is_tesseract_ocr_ready

    tess_ready = bool(settings.ocr_prefer_tesseract and is_tesseract_ocr_ready())
    tess_mcp_name = "tesseract_ocr_mcp" if tess_ready else ""
    if settings.has_valid_gemini_api_key and not settings.dry_run:
        switched = base_provider != "gemini"
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="IMAGE_DIAGRAM",
            selected_llm_provider="gemini",
            selected_model=settings.gemini_model_flash,
            recommended_engine="tesseract_mcp_ocr" if tess_ready else "gemini_vision",
            requires_cloud_ocr=not tess_ready,
            auto_switched_provider=switched,
            file_size_mb=size_mb,
            external_ocr_mcp=tess_mcp_name,
            external_ocr_available=tess_ready,
            reason_vi=(
                f"Phát hiện tệp ảnh scan ({suffix}) — quét qua `tesseract_ocr_mcp` (`vie`) kèm dự phòng Gemini Vision."
                if tess_ready
                else f"Phát hiện tệp hình ảnh ({suffix}) — {'tự động chuyển từ Ollama Local sang' if switched else 'dùng'} Gemini Vision."
            ),
        )
    vision_model = settings.ollama_model_vision.strip()
    return ModalityRoutingDecision(
        file_name=path.name,
        modality_tag="IMAGE_DIAGRAM",
        selected_llm_provider="ollama",
        selected_model="tesseract:vie" if tess_ready else vision_model,
        recommended_engine="tesseract_mcp_ocr" if tess_ready else ("ollama_vision" if vision_model else "vision_unavailable"),
        requires_cloud_ocr=False,
        auto_switched_provider=False,
        file_size_mb=size_mb,
        external_ocr_mcp=tess_mcp_name,
        external_ocr_available=tess_ready,
        reason_vi=(
            f"Tệp ảnh scan ({suffix}) — quét cục bộ bằng `tesseract_ocr_mcp` (`vie`, 0đ API)."
            if tess_ready
            else "Tệp hình ảnh — sử dụng Ollama Vision cục bộ (nếu đã cấu hình OLLAMA_MODEL_VISION)."
        ),
    )


def detect_file_modality_and_route_llm(
    file_path: str | Path,
    *,
    default_provider: str | None = None,
) -> ModalityRoutingDecision:
    """Chạy Agent 9 (SK-14): Phân tích tệp -> gắn Modality Tag -> tự động chọn Tesseract MCP / Ollama Local / Gemini OCR."""
    _ = get_skill_registry().get("SK-14")
    settings = get_settings()
    base_provider: ProviderChoice = (
        "ollama"
        if (default_provider or settings.effective_llm_provider).lower() == "ollama"
        else "gemini"
    )

    path = Path(file_path)
    suffix = path.suffix.lower()
    size_mb = round((path.stat().st_size / (1024 * 1024)), 2) if path.exists() else 0.0

    simple_map: dict[str, tuple[ModalityTag, str, str]] = {
        ".md": ("NATIVE_MARKDOWN", "native_markdown", "Tệp Markdown thuần — giữ nguyên cấu trúc và dùng LLM cục bộ (0đ API)."),
        ".docx": ("STRUCTURED_DOCX", "python_docx_structured_md", "Tệp Word (.docx) có cấu trúc XML/bảng — chuyển trực tiếp sang Markdown và dùng LLM mặc định."),
        ".doc": ("STRUCTURED_DOCX", "olefile_msdoc_structured_md", "Tệp Word (.doc) truyền thống — giải mã Piece Table/RTF/bảng sang Markdown và dùng LLM mặc định."),
        ".xlsx": ("STRUCTURED_XLSX", "openpyxl_structured_md", "Tệp Excel (.xlsx) có cấu trúc Sheet/ô — chuyển trực tiếp sang Markdown Table và dùng LLM mặc định."),
        ".xls": ("STRUCTURED_XLSX", "xlrd_structured_md", "Tệp Excel (.xls) truyền thống — chuyển từng Sheet/ô sang Markdown Table và dùng LLM mặc định."),
        ".txt": ("PLAIN_TEXT", "text_to_structured_md", "Tệp văn bản thuần — chuẩn hóa đề mục Markdown và dùng LLM mặc định."),
        ".yaml": ("PLAIN_TEXT", "text_to_structured_md", "Tệp cấu hình YAML — chuẩn hóa Markdown và dùng LLM mặc định."),
        ".yml": ("PLAIN_TEXT", "text_to_structured_md", "Tệp cấu hình YAML — chuẩn hóa Markdown và dùng LLM mặc định."),
        ".json": ("PLAIN_TEXT", "text_to_structured_md", "Tệp dữ liệu JSON — chuẩn hóa Markdown và dùng LLM mặc định."),
    }
    if suffix in simple_map:
        tag, engine, reason = simple_map[suffix]
        model_name = settings.ollama_model_pro if base_provider == "ollama" else settings.gemini_model_flash
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag=tag,
            selected_llm_provider=base_provider,
            selected_model=model_name,
            recommended_engine=engine,
            requires_cloud_ocr=False,
            auto_switched_provider=False,
            file_size_mb=size_mb,
            reason_vi=reason,
        )

    if suffix == ".pdf":
        return _route_pdf_modality(path, settings=settings, base_provider=base_provider, size_mb=size_mb)

    if suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        return _route_image_modality(path, suffix=suffix, settings=settings, base_provider=base_provider, size_mb=size_mb)

    return ModalityRoutingDecision(
        file_name=path.name,
        modality_tag="UNSUPPORTED",
        selected_llm_provider="none",
        recommended_engine="unsupported",
        file_size_mb=size_mb,
        reason_vi=f"Định dạng '{suffix}' chưa nằm trong danh mục hỗ trợ chuyển đổi Markdown.",
    )


def get_router_for_decision(
    decision: ModalityRoutingDecision,
    *,
    fallback_router: GeminiRouter | None = None,
) -> GeminiRouter:
    """Trả về đúng thực thể GeminiRouter tương ứng với quyết định của Agent 9 (hỗ trợ chuyển nóng sang Gemini OCR mà không làm đổi cấu hình Ollama toàn cục)."""
    if decision.selected_llm_provider == "gemini" and decision.auto_switched_provider:
        return GeminiRouter(provider_override="gemini")
    if decision.selected_llm_provider == "ollama" and fallback_router is not None and not fallback_router.is_ollama:
        return GeminiRouter(provider_override="ollama")
    return fallback_router or get_gemini_router()
