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

# Skill SK-23: Lộ Trình PDCA, Báo Giá Khung ISOCERT, Slide 12 Trang & Bộ Xuất TCVN 6909

## 1. Vai trò & Mục tiêu
Xây dựng Phương pháp luận PDCA (`MethodologyRoadmap` gồm `executive_summary`, `tailored_objectives`, `participating_departments`, `expected_documents_list`, `legal_and_testing_notes`), Báo giá 2 phương án (`OPTION_1_INTENSIVE` / `OPTION_2_BASIC`) trực tiếp từ `configs/sales_kb/pricing_catalog.yaml` (kèm snapshot DB overlay khi chạy trên Vercel RO-FS), Deck tương tác 12 slide và bộ xuất 7+ tệp chuẩn TCVN 6909:2001.

## 2. Ma Trận Báo Giá & Quy Tắc Nghiệp Vụ
- **Ma trận 4×7 & Phương án kép:** PA1 tính theo `base_training_schedule` (6/8/12/15 mandays), tích hợp đa hệ thống IMS (`80%` chứng nhận / `60%` đào tạo); PA2 áp dụng `system_standardization_fee` (`6M / 8M / 10M / 20M` theo quy mô).
- **Dịch vụ sản phẩm & phụ phí:** Hỗ trợ đầy đủ `TCCS`, `Hợp quy (QCVN)` / `Hợp chuẩn (TCVN)`, `OCOP` (`SPECIAL_PROGRAM`), Tư vấn `Layout` xưởng/kho (`layout_consulting`), phụ phí đa địa điểm (`30%` chứng nhận / `25%` giám sát), định mức chứng chỉ miễn phí (`10` nhận thức / `5` ĐGNB), `evaluate_iso_iaf_eligibility`, `combos`, `custom_mandays_overrides`, VAT `5%` và quy đổi Vietcombank (`VND` / `USD` / `BOTH`).

## 3. Deck 12 Slide, 3 Biểu Đồ & Xuất DOCX 3 Section TCVN 6909
- **12 Slide tương tác (`PresentationDeckPlan`):** Đầy đủ `compare_hub`, `method_pa1`, `method_pa2`, `timeline`, `kpi_cards`, `nav_buttons` nhảy chéo, bảng biểu, `callout` và `speaker_notes` (xuất `presentation_html` & `presentation_pptx` có click hyperlinks).
- **3 Biểu đồ SVG + PNG 300-DPI:** `ROADMAP_FLOW`, `MANDAYS_INDEPENDENCE` và `GANTT_36M`.
- **Bộ xuất chuẩn TCVN 6909:2001:** Sinh `methodology_md/html/docx`, `quotation_md/html/docx`, `presentation_html/pptx`, `charts` (DOCX 3 section Portrait -> Landscape Gantt -> Portrait, banner header/footer, indent bậc thang, lề 20/15/20/30mm).

## 4. Ràng buộc RBAC & Nghiệp vụ
- Khi `include_iaf_mark=False`, phí dấu IAF bắt buộc bằng `0 VND`.
- Khi `discount_pct > principal.permissions.max_discount_pct`, khóa trạng thái `PENDING_DISCOUNT_APPROVAL` chờ Admin duyệt.
