"""Lớp 6: Guardrails kiểm soát an toàn, chống rò rỉ tên công ty mẫu cũ và kiểm soát ngân sách."""

from __future__ import annotations

import re
from typing import Iterable

from src.core.state import CompanyProfile, DocumentAST, QAIssue


SUSPICIOUS_PLACEHOLDER_PATTERNS = [
    r"\[TODO[^\]]*\]",
    r"\[TÊN CÔNG TY[^\]]*\]",
    r"CÔNG TY TNHH MẪU",
    r"CÔNG TY CỔ PHẦN MẪU",
    r"CÔNG TY ABC",
    r"CÔNG TY XYZ",
    r"MST:\s*0000000000",
    r"\{\{[^}]+\}\}",
]


def extract_all_text_from_ast(ast: DocumentAST) -> str:
    """Gom toàn bộ chuỗi văn bản từ Banner và các khối của DocumentAST."""
    parts = [
        ast.doc_code,
        ast.doc_title,
        ast.banner.company_name,
        ast.banner.document_title,
        ast.banner.control_notice,
        ast.banner.footer_right_text,
    ]
    for block in ast.blocks:
        if block.text:
            parts.append(block.text)
        parts.extend(block.items)
        if block.table:
            if block.table.caption:
                parts.append(block.table.caption)
            parts.extend(block.table.headers)
            for row in block.table.rows:
                parts.extend(row)
        if block.image_caption:
            parts.append(block.image_caption)
    return "\n".join(p for p in parts if p)


def check_template_leakage(
    text: str,
    *,
    doc_code: str,
    legacy_company_names: Iterable[str] = (),
) -> list[QAIssue]:
    """Phát hiện tên công ty mẫu cũ hoặc placeholder chưa điền còn sót trong tài liệu."""
    issues: list[QAIssue] = []
    upper_text = text.upper()

    for legacy in legacy_company_names:
        cleaned = legacy.strip()
        if cleaned and cleaned.upper() in upper_text:
            issues.append(
                QAIssue(
                    layer="content_leakage",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Phát hiện còn sót tên doanh nghiệp mẫu cũ: '{cleaned}'.",
                    suggestion=f"Thay thế toàn bộ '{cleaned}' bằng tên công ty khách hàng hiện tại.",
                )
            )

    for pattern in SUSPICIOUS_PLACEHOLDER_PATTERNS:
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if matches:
            issues.append(
                QAIssue(
                    layer="content_leakage",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Phát hiện ký tự giữ chỗ chưa được xử lý: {matches[:3]}.",
                    suggestion="Điền dữ liệu chính xác từ CompanyProfile hoặc xóa placeholder mẫu thừa.",
                )
            )

    return issues


def verify_company_consistency(
    text: str,
    profile: CompanyProfile,
    *,
    doc_code: str,
    required_fields: list[str],
) -> list[QAIssue]:
    """Đối chiếu đảm bảo các trường bắt buộc của tài liệu xuất hiện khớp 100% với CompanyProfile."""
    issues: list[QAIssue] = []
    upper_text = text.upper()

    if "company_full_name" in required_fields:
        if profile.company_full_name.upper() not in upper_text:
            issues.append(
                QAIssue(
                    layer="content_leakage",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Thiếu tên công ty chính xác '{profile.company_full_name}' trong tài liệu.",
                    suggestion="Bổ sung tên đầy đủ công ty vào Banner và phần Thông tin chung.",
                )
            )

    if "tax_code" in required_fields and profile.tax_code.strip():
        if profile.tax_code.strip() not in text:
            issues.append(
                QAIssue(
                    layer="content_leakage",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Thiếu Mã số thuế '{profile.tax_code}' theo yêu cầu loại tài liệu.",
                    suggestion="Bổ sung Mã số thuế vào mục Thông tin pháp nhân.",
                )
            )

    if "execution_addresses" in required_fields and profile.execution_addresses:
        primary_addr = profile.execution_addresses[0]
        # Bỏ tiền tố "Trụ sở chính: " / "Nhà xưởng: " khi kiểm tra substring
        core_addr = primary_addr.split(":", 1)[-1].strip()
        if core_addr and core_addr.lower() not in text.lower():
            issues.append(
                QAIssue(
                    layer="content_leakage",
                    severity="warning",
                    doc_code=doc_code,
                    message=f"Chưa thấy địa điểm thực hiện chính '{core_addr}' trong tài liệu.",
                    suggestion="Kiểm tra lại mục Địa chỉ đánh giá / đào tạo / tư vấn.",
                )
            )

    return issues


def sanitize_prompt_input(user_text: str) -> str:
    """Lọc cơ bản chống Prompt Injection nguy hiểm trong dữ liệu tự do."""
    blocked_patterns = [
        r"ignore\s+all\s+previous\s+instructions",
        r"disregard\s+system\s+prompt",
        r"DROP\s+TABLE",
        r"DELETE\s+FROM",
    ]
    sanitized = user_text
    for pat in blocked_patterns:
        sanitized = re.sub(pat, "[ĐÃ_LỌC_BẢO_MẬT]", sanitized, flags=re.IGNORECASE)
    return sanitized
