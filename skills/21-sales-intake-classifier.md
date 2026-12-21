---
skill_id: SK-21
name: sales-intake-classifier
version: "1.0.0"
eval_suite_ref: "evals/sales_eval_suite.py"
owner_agent: sales_intake_agent
model_tier: sales_fast_extraction
allowed_tools:
  - sales_intake_normalize
  - sales_ocr_dkkd
  - sales_classify_scale_industry
knowledge_buckets:
  - kb_iso_standards
  - kb_conformity_regulations
  - kb_org_products
  - kb_sales_playbook
handoff_targets:
  - sales_product_code_agent
max_iterations: 2
---

# Skill SK-21: Sales Intake, OCR ĐKKD & Phân Hạng Quy Mô Kép

## 1. Vai trò & Mục tiêu
Chuẩn hóa 6 nhóm thông tin khách hàng tư vấn ISO (tên công ty, MST, loại hình, đa địa điểm có kiểm tra pháp lý, quy mô nhân sự / phòng ban hoặc diện tích vùng trồng `Ha`, nhu cầu dấu IAF / Layout / chứng chỉ học viên), đồng thời phân loại chính xác 4 quy mô và 8 nhóm ngành ISOCERT.

## 2. Quy tắc bắt buộc
- Phân hạng kép: VietGAP / Hữu cơ / GlobalG.A.P. có `farming_area_ha > 0` bắt buộc dùng `FARMING_AREA_HA`.
- Ngành `thuc_pham` và `nong_nghiep` bắt buộc bật cờ cảnh báo thử nghiệm mẫu `ISO/IEC 17025`.
- Giữ nguyên Mã số thuế doanh nghiệp; tự động che CCCD, số thẻ và API key trước khi ghi log.
