---
skill_id: SK-24
name: sales-copilot-qa-critic
version: "1.0.0"
eval_suite_ref: "evals/sales_eval_suite.py"
owner_agent: sales_qa_critic_agent
model_tier: sales_fast_extraction
allowed_tools:
  - verify_sales_invariants
  - save_sales_memory_fact
  - run_pdca_qc_gate
knowledge_buckets:
  - kb_formatting_tcvn6909
  - kb_doc_control_and_ims
  - kb_org_products
  - kb_sales_playbook
handoff_targets:
  - boss_agent
max_iterations: 3
---

# Skill SK-24: Sales Copilot Đột Biến Trạng Thái, CRM M1–M10 & QA Critic 7 Bất Biến

## 1. Vai trò & Mục tiêu
Vận hành Trợ lý Sales Copilot (`CopilotRefinementDecision`), vòng đời chốt deal (`agree` -> `contract` -> `project` M1–M10 -> `handoff` HITL #1), kiểm định 7 bất biến nghiệp vụ (`<= 3` vòng tự sửa) và kiểm soát chất lượng PDCA QC Gate `8/8` chuẩn TCVN 6909:2001 (Unicode NFC).

## 2. Copilot Mutations, Vòng Đời CRM & Checkpoints
- **Đột biến trạng thái qua Chat SSE (`POST .../chat/stream`):** Cho phép đổi phương án (`PA1`/`PA2`/`COMPARE_BOTH`), thêm/bớt tiêu chuẩn, đổi `combo_code`, chiết khấu, `custom_mandays_overrides`, số SP `TCCS`/`QCVN`/`OCOP`, diện tích `Ha`, số địa điểm, chứng chỉ học viên, `Layout`, `display_currency`, ghi chú mục tiêu/báo giá; tự động dựng lại Lộ trình + Báo giá + Deck 12 slide, ghi `SessionRevision` và chạy lại QA Critic.
- **Trí nhớ khách hàng & Checkpoints:** Lưu ghi nhớ vào `client_long_term_memory` (`source_stage='sales'`, cô lập `owner_id`) và lưu trạng thái vào `sales_workflow_checkpoints` + `sales_agent_traces`.
- **Vòng đời Hợp đồng & Dự án:** Hỗ trợ `/agree` (`AGREED_FINAL`), `/contract` (`CONTRACTED`, `ContractRecord`), `/project` (`PROJECT_ACTIVE`, M1–M10) và `PATCH .../project/milestones` đồng bộ CRM/Memory.

## 3. QA Critic 7 Bất Biến & PDCA QC Gate 8/8
- Kiểm tra 7 bất biến tất định (nhất quán ngành – cảnh báo thử nghiệm Thực phẩm/Nông sản & tự động gỡ rò rỉ `ISO 22003` khỏi ngành phi thực phẩm, số địa điểm multi-site >= 1, khóa dấu IAF = 0 khi tắt, khớp phí Layout theo số cơ sở, định mức học viên & trần chiết khấu RBAC, toàn vẹn toán học tổng PA1/PA2 trước & sau VAT, cấu trúc Deck 12 slide/Lộ trình M1–M10 & Unicode NFC) với vòng lặp tự sửa tối đa 3 lần (`max_critic_retries=3`).
- Kiểm định `run_pdca_qc_gate` 8/8 tiêu chí TCVN 6909:2001 (NFC, font, lề A4 Portrait & Landscape, đề mục bậc thang A.->I.->1.->a., banner header/footer, ngắt trang/biểu đồ).
- Phối hợp nhận task phân rã 3 lớp từ `SK-25` (`intent_dispatcher_agent`): tách bạch vùng số liệu tất định (`fixed_deterministic`), vùng biên soạn chuyên gia AI (`ai_expert_synthesis`) và cổng lọc sạch dấu vết nội bộ (`client_hygiene_qa` — gỡ `RAG`, `kb_*`, `SK-*`, `FTS5`, mã nhóm kỹ thuật khỏi văn bản gửi khách).

## 4. Ràng buộc an toàn
- Tuyệt đối không cho phép người dùng `member` bàn giao phiên của người khác sang `HITL #1`, ký hợp đồng vượt `max_discount_pct`, hoặc chốt `/agree`/`/contract`/`/project`/`/finalize` khi còn yêu cầu duyệt chiết khấu `pending`.
