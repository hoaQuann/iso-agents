---
skill_id: SK-04
name: rag-multi-bucket-routing
version: "1.0.0"
eval_suite_ref: "evals/skill_shadow_cases.yaml#SK-04"
owner_agent: drive_router_agent
model_tier: gemini_flash
allowed_tools:
  - search_kb_iso_standards
  - search_kb_productivity_tools
  - search_kb_conformity_regulations
  - search_kb_training_audit
  - search_kb_doc_control_and_ims
  - search_kb_formatting_tcvn6909
  - search_kb_vietnam_laws
  - multi_bucket_rag_search
knowledge_buckets:
  - kb_iso_standards
  - kb_productivity_tools
  - kb_conformity_regulations
  - kb_training_audit
  - kb_doc_control_and_ims
  - kb_formatting_tcvn6909
  - kb_vietnam_laws
handoff_targets:
  - specialist_agents
max_iterations: 5
---

# Skill SK-04: Định Tuyến Truy Xuất Đa Kho Tri Thức Phân Luồng (Agentic RAG)

## 1. Mục tiêu
Đảm bảo bộ não Gemini gọi **chính xác 1 hoặc nhiều kho tri thức phù hợp nhất** cho từng yêu cầu cụ thể (đặc biệt khi soạn tài liệu tích hợp đa hệ thống), sử dụng quy trình **Agentic RAG 4 bước** để chống nhiễu ngữ cảnh và chống bịa đặt điều khoản.

## 2. Bảng Quy Tắc Phân Luồng 7 Kho Tri Thức

| Tình huống yêu cầu | Kho tri thức cần gọi (có thể gọi song song) | Bộ lọc Metadata ưu tiên |
| :--- | :--- | :--- |
| Soạn tài liệu 1 chuẩn ISO đơn lẻ | `kb_iso_standards` + `kb_doc_control_and_ims` | `standard_code` (VD: `ISO 9001:2015`) |
| Soạn tài liệu tích hợp nhiều chuẩn ISO (IMS) | `kb_iso_standards` (gọi nhiều truy vấn theo từng mã chuẩn) + `kb_doc_control_and_ims` | `standard_code` + `hls_clause` |
| Triển khai 5S, Kaizen, Lean, KPI, MFCA, TPM | `kb_productivity_tools` + `kb_doc_control_and_ims` | `tool_name` |
| Chứng nhận / Công bố Hợp chuẩn, Hợp quy | `kb_conformity_regulations` + `kb_iso_standards` (nếu PT5 yêu cầu HTQLCL) | `regulation_type`, `standard_code`, `assessment_method` |
| Đào tạo nhận thức / Đánh giá nội bộ | `kb_training_audit` + `kb_iso_standards` (lấy đúng yêu cầu chuẩn đang đào tạo) | `training_type`, `target_standard` |
| Kiểm tra trình bày, mã ký tự, lề, đề mục | `kb_formatting_tcvn6909` + `kb_vietnam_laws` (NĐ 30/2020/NĐ-CP) | `rule_type`, `legal_domain` |
| Nghĩa vụ tuân thủ pháp luật VN (BVMT, ATVSLĐ, ATTP, PCCC, Văn thư, Công bố HC/HQ) | `kb_vietnam_laws` + kho tiêu chuẩn tương ứng | `legal_domain`, `effective_status` |

## 3. Luồng Agentic RAG 4 Bước Bắt Buộc
1. **Query Rewrite (Viết lại truy vấn)**: Chuyển yêu cầu chung chung thành 2–3 truy vấn kỹ thuật chính xác có mã điều khoản/từ khóa nghiệp vụ (VD: `"kiểm soát thông tin dạng văn bản ISO 9001:2015 điều khoản 7.5"`, `"quản lý hồ sơ môi trường ISO 14001:2015 điều khoản 7.5"`).
2. **Parallel Hybrid Search**: Gọi `multi_bucket_rag_search` song song trên các kho đã chọn (kết hợp Vector Search + BM25 Keyword Search).
3. **Rerank & Deduplicate**: Chọn lọc Top 5 đoạn tri thức liên quan nhất cho mỗi kho, giữ nguyên thông tin nguồn (`source_file`, `bucket`, `section_title`).
4. **Grading & Fallback**:
   - Đánh giá xem tri thức truy xuất có đủ căn cứ kỹ thuật để soạn mục tài liệu hay không.
   - Nếu không có kết quả hoặc điểm liên quan cao nhất thấp (`< 0.45`): thực hiện Corrective RAG tối đa `3` vòng viết lại/mở rộng từ khóa.
   - Nếu vẫn thiếu dữ liệu đặc thù (VD: QCVN ngành hẹp chưa nạp vào kho): **đánh dấu rõ `[CẦN CHUYÊN GIA BỔ SUNG DỮ LIỆU TIÊU CHUẨN]`** thay vì tự sáng tác thông số kỹ thuật.

## 4. Ràng Buộc Phủ Định
- **KHÔNG** truy vấn bừa toàn bộ 7 kho cùng lúc khi yêu cầu chỉ thuộc 1 lĩnh vực hẹp (gây nhiễu chéo tiêu chuẩn).
- **KHÔNG** tự bịa chỉ tiêu kỹ thuật, giới hạn pháp lý hoặc số hiệu thông tư/quy chuẩn không có trong kết quả RAG hoặc đầu vào người dùng.
