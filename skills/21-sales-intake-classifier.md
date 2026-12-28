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
Chuẩn hóa 6 nhóm thông tin khách hàng tư vấn ISO và trích xuất dữ liệu từ ảnh/PDF Giấy ĐKKD (`POST /api/v1/sales/intake/ocr`), đồng thời phân loại chính xác 4 hạng quy mô và 8 nhóm ngành ISOCERT từ `configs/sales_kb/`.

## 2. Quy tắc Tiếp nhận, OCR & Kiểm tra thiếu trường
- **OCR ĐKKD / PDF (`analyze_business_license_document`):** Hỗ trợ ảnh JPG/PNG/WEBP và PDF (<= 10 MB) qua `SalesLLMBridge` (Gemini/OpenAI Vision `response_schema` + `attachments`, có fallback trích text PDF qua `pypdf`).
- **Bộ tách tin nhắn Sales (`_extract_from_raw_sales_message`):** Tự động trích tên công ty, MST, địa chỉ trụ sở/xưởng (nhận diện từ khóa `trùng`), nhân sự chính thức/thời vụ, phòng ban và diện tích `Ha`.
- **Kiểm tra danh mục thiếu (`missing_fields` & `follow_up_questions_for_sales`):** Tự động phát hiện trường thiếu và cảnh báo hồ sơ pháp lý đa địa điểm (`factory_legal_proof_warning`).

## 3. Phân Hạng Quy Mô Kép & 8 Nhóm Ngành (`company_scales.yaml` + `industry_systems.yaml` + `universal_systems.yaml`)
- **Nông nghiệp (`FARMING_AREA_HA`):** VietGAP / Hữu cơ (TCVN 11401, 11041) / GlobalG.A.P. có `farming_area_ha > 0` phân hạng theo ngưỡng `<= 10 ha` (`SMALL`), `<= 20 ha` (`SMALL_TO_MEDIUM`), `<= 50 ha` (`MEDIUM_TO_LARGE`), `> 50 ha` (`LARGE`).
- **Nhân sự & Phòng ban (`EMPLOYEES_AND_DEPTS`):** Ngưỡng `<= 50 NV` (`SMALL`), `51–100 NV` (`SMALL_TO_MEDIUM`), `101–200 NV` (`MEDIUM_TO_LARGE`), `> 200 NV` (`LARGE`) kèm tín hiệu cơ cấu Ban ISO (`ban_iso_structure`).
- **8 nhóm ngành & tăng cường IT/HSE (khớp ranh giới từ Unicode):** Ánh xạ đủ 8 nhóm ngành kèm `legal_context`, `expected_documents`, `testing_note` bằng regex ranh giới từ `contains_keyword_bounded` (chống khớp nhầm âm tiết con như `"cá" ⊂ "các"`, `"ai" ⊂ "thương mại"`, `"it" ⊂ "vietgap"`, `"trà" ⊂ "kiểm tra"`); tự động nâng `ISO/IEC 27001:2022` khi có bộ phận IT/BigData và `ISO 45001:2018` khi có bộ phận HSE.
- **Phân luồng Dịch vụ phi hàng hóa vs Sản xuất/Thương mại hàng hóa:** Tự động nhận diện các lĩnh vực dịch vụ chuyên biệt (vận hành sân golf/cơ sở thể thao, khách sạn/resort, phần mềm/CNTT, thi công xây lắp, giáo dục, xử lý môi trường, quản lý tòa nhà...) để chuyển hướng chính xác sang `SK-22` mà không gán nhầm cờ thử nghiệm thực phẩm.
- **Ràng buộc an toàn:** Chỉ ngành `thuc_pham` và `nong_nghiep` mới bật cờ thử nghiệm mẫu `ISO/IEC 17025`. Giữ nguyên Mã số thuế; tự động che CCCD, số thẻ và API key trước khi ghi log.
