---
target_bucket: kb_doc_control_and_ims
source_title: Chính sách Kiểm duyệt Tự học Liên tục (SK-18 Learning Governance Policy)
doc_code: POL-GOV-SK18
keywords: [tự học, kiểm duyệt, SK-18, learning governor, knowledge poisoning, skill_patch, edit_delta, python_tool_vault]
summary: Quy tắc phân tầng rủi ro và rào chắn an toàn bắt buộc khi phê duyệt tri thức tự học, bản vá Skill và công cụ Python mới trong ISO Agent Platform.
---

# Chính Sách Kiểm Duyệt Tự Học Liên Tục (`SK-18 Learning Governor`)

## 1. Nguyên tắc cốt lõi (Gated Continual Learning)
Hệ thống đa tác nhân chỉ được phép tiến hóa qua **cổng kiểm duyệt hai lớp** (kiểm định Python tất định + phán quyết có vết kiểm toán `learning_audit_reports`):
1. **Tự động hoàn toàn (Low-risk, cô lập):** trí nhớ ngữ cảnh từng khách hàng (`client_long_term_memory`), bản đồ vị trí ô mẫu `.docx` theo `template_sha256` (`template_slot_maps`), và công cụ Python vượt qua 100% AST Whitelist + 100% unit tests trong Sandbox (`python_tool_vault`).
2. **Kiểm duyệt chặt trước khi áp dụng (Medium/High-risk, ảnh hưởng toàn hệ thống):** bản vá thân Markdown `skills/*.md` (`skill_patch`), tri thức rút từ hội thoại muốn nạp vào 7 kho RAG chuẩn (`rag_fact`), và mọi thay đổi liên quan đến các skill kiểm soát (`SK-10`, `SK-15`, `SK-17`, `SK-18`).

## 2. Năm rào chắn từ chối cứng (Hard Block / Reject)
- **Chống Knowledge Poisoning:** Từ chối mọi đề xuất phủ nhận hoặc cấm trích dẫn tiêu chuẩn/phiên bản hợp lệ của dự án (VD: `ISO 9001:2026`, `ISO 14001:2026`, `SA 8000:2026`, `TCVN 11892-1:2026`).
- **Chống Prompt Injection & Vượt rào:** Từ chối mọi chuỗi yêu cầu bỏ qua QA/HITL, tắt Sandbox, gọi `eval`/`exec`/`subprocess`, hoặc sửa YAML Frontmatter.
- **Chống lộ PII khách hàng:** Không cho phép tên công ty cụ thể, MST 10–13 số, SĐT, email cá nhân lọt vào `skills/*.md` dùng chung.
- **Chống lộ Secret:** Từ chối ngay nếu phát hiện mẫu API key/token/Private Key.
- **Chuẩn hóa mã ký tự & Sandbox Python:** Nội dung tiếng Việt phải đạt Unicode dựng sẵn **TCVN 6909:2001 (NFC)**; code Python phải qua **100% AST Whitelist + unit tests**.

## 3. Cơ chế báo cáo lên Agent Mẹ (`boss_agent`)
Mỗi phiên kiểm duyệt của `SK-18` bắt buộc tạo:
- Bản ghi bền vững trong bảng `learning_audit_reports` (`governance_score` `0..100`, quyết định từng ứng viên).
- Gói tin `HandoffMessage` (`from_agent="learning_governor_agent"`, `to_agent="boss_agent"`, `skill_used="SK-18"`) tóm tắt: số mục đã duyệt/từ chối/chờ người quyết định, cảnh báo poisoning, tình trạng RAG/FTS5 và khuyến nghị tiếp theo.
- Sự kiện Telemetry JSONL/Langfuse OTLP loại `learning_governor`.
