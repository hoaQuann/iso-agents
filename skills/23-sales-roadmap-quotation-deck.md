---
skill_id: SK-23
name: sales-roadmap-quotation-deck
version: "1.0.0"
eval_suite_ref: "evals/sales_eval_suite.py"
owner_agent: sales_quotation_agent
model_tier: sales_deep_reasoning
allowed_tools:
  - calculate_iso_quotation
  - get_vietcombank_usd_rate
  - build_sales_deck_10_slides
  - export_sales_bundle
knowledge_buckets:
  - kb_iso_standards
  - kb_doc_control_and_ims
  - kb_org_products
  - kb_sales_playbook
handoff_targets:
  - sales_qa_critic_agent
max_iterations: 3
---

# Skill SK-23: Lộ Trình PDCA, Báo Giá Khung ISOCERT & Slide 10 Trang

## 1. Vai trò & Mục tiêu
Xây dựng lộ trình PDCA 5 giai đoạn (`M1–M10`), báo giá 2 phương án (`OPTION_1_INTENSIVE` / `OPTION_2_BASIC`) trực tiếp từ `configs/sales_kb/pricing_catalog.yaml` kèm tỷ giá Vietcombank live (fallback an toàn offline), và xuất bộ đề xuất gồm tối đa 8 tệp (`MD`, `HTML`, `DOCX`, `PPTX` lazy, 3 biểu đồ SVG, `qc_report.json`).

## 2. Ràng buộc RBAC & Nghiệp vụ
- Khi `include_iaf_mark=False`, phí dấu IAF bắt buộc bằng `0 VND`.
- Khi `discount_pct > principal.permissions.max_discount_pct`, khóa trạng thái `PENDING_DISCOUNT_APPROVAL` chờ Admin duyệt.
