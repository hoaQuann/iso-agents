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
    file_size_mb: float = 0.0
    recommended_batch_pages: int = 8
    reason_vi: str = ""


def _probe_pdf_text_density(file_path: Path) -> tuple[int, float, bool]:
    """Khảo sát nhanh số trang & mật độ lớp chữ trung bình trên mỗi trang PDF (trả về page_count, avg_chars, is_encrypted)."""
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
            return 1, 0.0, False

    page_count = max(1, len(page_texts))
    total_chars = sum(len(t) for t in page_texts)
    avg_chars = total_chars / page_count
    return page_count, round(avg_chars, 1), is_encrypted


def detect_file_modality_and_route_llm(
    file_path: str | Path,
    *,
    default_provider: str | None = None,
) -> ModalityRoutingDecision:
    """Chạy Agent 9 (SK-14): Phân tích tệp -> gắn Modality Tag -> tự động chọn Ollama Local hoặc chuyển sang Gemini Native PDF OCR."""
    # Đảm bảo SK-14 tồn tại trong Skill Registry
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

    # 1. Các định dạng đã có cấu trúc / văn bản sạch -> luôn giữ provider mặc định (ưu tiên Ollama Local 0đ)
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

    # 2. Tệp PDF -> phân tách rạch ròi PDF có lớp chữ vs PDF scan dạng ảnh
    if suffix == ".pdf":
        page_count, avg_chars, is_encrypted = _probe_pdf_text_density(path)
        if not is_encrypted and avg_chars >= SCANNED_PDF_MIN_CHARS_PER_PAGE:
            model_name = settings.ollama_model_pro if base_provider == "ollama" else settings.gemini_model_flash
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
                file_size_mb=size_mb,
                reason_vi=(
                    f"PDF có lớp chữ sạch ({page_count} trang, trung bình {avg_chars:.0f} ký tự/trang) "
                    f"— trích xuất cục bộ không cần OCR và chạy bằng {base_provider.upper()}."
                ),
            )

        # PDF scan dạng ảnh (mật độ chữ < 120 ký tự/trang hoặc 0 ký tự)
        # Tự động chuyển sang Gemini Native PDF OCR nếu có GEMINI_API_KEY (ngay cả khi hệ thống đang đặt LLM_PROVIDER=ollama!)
        if settings.has_valid_gemini_api_key and not settings.dry_run:
            # Tối ưu kích thước lô trang sao cho mỗi cụm PDF gửi lên Gemini luôn < 8 MB và đủ đầu ra sạch
            avg_mb_per_page = size_mb / max(1, page_count)
            batch_pages = 8
            if avg_mb_per_page > 0.7:
                batch_pages = max(3, min(8, int(6.0 / avg_mb_per_page)))
            switched = base_provider != "gemini"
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
                file_size_mb=size_mb,
                recommended_batch_pages=batch_pages,
                reason_vi=(
                    f"Phát hiện PDF scan ảnh ({page_count} trang, {size_mb:.1f} MB, {avg_chars:.0f} ký tự/trang) — "
                    f"{'tự động chuyển từ Ollama Local sang' if switched else 'sử dụng'} Gemini Native PDF OCR "
                    f"(chia lô {batch_pages} trang/lượt) để đọc tiếng Việt chuẩn TCVN 6909."
                ),
            )

        # Fallback: nếu không có GEMINI_API_KEY nhưng có cài OLLAMA_MODEL_VISION
        if settings.ollama_model_vision.strip():
            return ModalityRoutingDecision(
                file_name=path.name,
                modality_tag="PDF_SCANNED_IMAGE",
                selected_llm_provider="ollama",
                selected_model=settings.ollama_model_vision.strip(),
                recommended_engine="ollama_vision_pdf_ocr_md",
                requires_cloud_ocr=False,
                auto_switched_provider=False,
                pdf_page_count=page_count,
                pdf_avg_chars_per_page=avg_chars,
                file_size_mb=size_mb,
                recommended_batch_pages=4,
                reason_vi=(
                    f"Phát hiện PDF scan ảnh ({page_count} trang) — không có GEMINI_API_KEY nên dùng Ollama Vision ({settings.ollama_model_vision})."
                ),
            )

        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="PDF_SCANNED_IMAGE",
            selected_llm_provider=base_provider,
            selected_model="",
            recommended_engine="ocr_unavailable",
            requires_cloud_ocr=True,
            auto_switched_provider=False,
            pdf_page_count=page_count,
            pdf_avg_chars_per_page=avg_chars,
            file_size_mb=size_mb,
            reason_vi=(
                f"Phát hiện PDF scan ảnh ({page_count} trang, {avg_chars:.0f} ký tự/trang) nhưng chưa cấu hình GEMINI_API_KEY "
                "hoặc OLLAMA_MODEL_VISION để OCR."
            ),
        )

    # 3. Tệp hình ảnh sơ đồ / lưu đồ (.png, .jpg, .jpeg, .webp)
    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        if settings.has_valid_gemini_api_key and not settings.dry_run:
            switched = base_provider != "gemini"
            return ModalityRoutingDecision(
                file_name=path.name,
                modality_tag="IMAGE_DIAGRAM",
                selected_llm_provider="gemini",
                selected_model=settings.gemini_model_flash,
                recommended_engine="gemini_vision",
                requires_cloud_ocr=True,
                auto_switched_provider=switched,
                file_size_mb=size_mb,
                reason_vi=(
                    f"Phát hiện tệp hình ảnh ({suffix}) — "
                    f"{'tự động chuyển từ Ollama Local sang' if switched else 'dùng'} Gemini Vision."
                ),
            )
        return ModalityRoutingDecision(
            file_name=path.name,
            modality_tag="IMAGE_DIAGRAM",
            selected_llm_provider="ollama",
            selected_model=settings.ollama_model_vision.strip(),
            recommended_engine="ollama_vision" if settings.ollama_model_vision.strip() else "vision_unavailable",
            requires_cloud_ocr=False,
            auto_switched_provider=False,
            file_size_mb=size_mb,
            reason_vi="Tệp hình ảnh — sử dụng Ollama Vision cục bộ (nếu đã cấu hình OLLAMA_MODEL_VISION).",
        )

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
