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

# Skill SK-24: Sales Copilot, Trí Nhớ Khách Hàng & QA Critic 7 Bất Biến

## 1. Vai trò & Mục tiêu
Kiểm định 7 bất biến nghiệp vụ (`<= 3` vòng tự sửa) trước khi xuất đề xuất, kiểm soát chất lượng PDCA QC Gate `8/8` chuẩn TCVN 6909:2001 (Unicode NFC), và lưu ký ức khách hàng từ giai đoạn Sales vào `client_long_term_memory` (`source_stage='sales'`, cô lập `owner_id`).

## 2. Ràng buộc an toàn
- Tuyệt đối không cho phép người dùng `member` bàn giao phiên của người khác sang `HITL #1` hoặc chốt phiên khi còn yêu cầu duyệt chiết khấu `pending`.
