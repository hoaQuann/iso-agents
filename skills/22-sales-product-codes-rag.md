---
skill_id: SK-22
name: sales-product-codes-rag
version: "1.0.0"
eval_suite_ref: "evals/sales_eval_suite.py"
owner_agent: sales_product_code_agent
model_tier: sales_fast_extraction
allowed_tools:
  - search_sales_hs_catalog
  - map_vsic_iaf_iso22003
knowledge_buckets:
  - kb_conformity_regulations
  - kb_vietnam_laws
handoff_targets:
  - sales_roadmap_agent
max_iterations: 2
---

# Skill SK-22: Tra Cứu Mã HS FTS5 (2 Tầng Dòng Thuế), 28 Nhóm Ngành VSIC/IAF & Cổng Xác Minh Chéo 4 Chiều

## 1. Vai trò & Mục tiêu
Tra cứu chính xác mã hàng hóa HS Code trên bảng riêng `sales_hs_catalog_fts` (cô lập khỏi kho vector `rag_chunks`), kết hợp từ điển 28 nhóm ngành `HS_VSIC_IAF_CATALOG`, đối chiếu mã ngành `VSIC 2018`, mã công nhận `IAF/EA` (39 lĩnh vực IAF ID 1) và phân nhóm chuỗi thực phẩm `ISO 22003-1` kèm cổng tự xác minh chéo `verify_and_reconcile_product_codes`.

## 2. Giao thức Tra Cứu & Xác Minh 4 Bước (Chống Nhiễu & Ảo Giác Mã Ngành)
1. **Lọc từ dừng nghiệp vụ & Phân tích cây dòng thuế (`extract_domain_keywords` + `_score_and_extract_tariff_lines`):**
   - Loại bỏ toàn bộ từ dừng chung (`sản xuất`, `kinh doanh`, `cung cấp`, `dịch vụ`, `thiết bị`, `dụng cụ`, `các`, `tiêu chuẩn`...) trước khi truy vấn FTS5 để không biến `"kinh doanh"` thành `"kính"` (Chương 70) và không làm rớt từ khóa chính (như `golf` / `gôn`) khỏi top token.
   - Mở rộng từ đồng nghĩa song ngữ Việt–Anh (`golf ↔ gôn`, `plastic ↔ nhựa`...), phạt các dòng loại trừ (`trừ ...` / `other than ...`) và trích xuất đúng các phân nhóm con (`- -`) trong bảng Biểu thuế XNK (ví dụ nhóm gậy & bóng golf `9506.31.00 / 9506.32.00 / 9506.39.00` tách sạch khỏi bóng bàn `9506.40` và xe điện sân golf `8703.10.10`).
2. **Định tuyến Dịch vụ phi hàng hóa vs Hàng hóa vật lý:**
   - Phạm vi thuần dịch vụ (vận hành sân golf/CLB thể thao `VSIC 9311 / IAF 39`, phần mềm `VSIC 6201 / IAF 33`, thi công `VSIC 4102 / IAF 28`, lưu trú `IAF 30`, giáo dục `IAF 37`, xử lý môi trường `IAF 24/27/39`...) trả về `Không áp dụng (Dịch vụ...)` và tuyệt đối không chèn mã HS vật lý từ FTS5 vào `primary_hs_codes`.
   - Phạm vi hỗn hợp (ví dụ vừa vận hành sân golf vừa bán gậy/bóng golf) tách rõ từng dòng `ProductCodeItem` cho phần dịch vụ và phần hàng hóa.
3. **Cổng đối chiếu chéo 4 chiều (`verify_and_reconcile_product_codes`):**
   - Đặt mã HS đã xác minh của `ProductCodeItem` lên trước, chỉ cho phép bổ sung mã FTS5 cùng nhóm 4 chữ số (`Heading`).
   - **Khóa cứng `ISO 22003-1`:** Tự động xóa sạch `food_chain_category` và `iso22003_categories` (và bác bỏ mã ảo giác `VSIC 0321/1020`, `IAF 01/03`) khi phạm vi không thuộc chuỗi Thực phẩm / Nông sản / Thức ăn chăn nuôi / Bao bì thực phẩm.
4. **Song song Dual-Track & Nạp Sales KB (Admin-only):**
   - `GET /api/v1/sales/rag/search` kết hợp HS FTS5 với kho RAG 2 tầng theo RBAC (`allowed_buckets_for_principal`).
   - Hỗ trợ quét (`GET /api/v1/sales/rag/docs/scan`) và nạp tài liệu (`POST /api/v1/sales/rag/docs/upload`) vào `kb_sales_playbook` hoặc `kb_org_products`.

## 3. Ràng buộc an toàn
- Không bao giờ nạp `danh_muc_ma_hs_code.md` vào bảng `rag_chunks`.
- Luôn gắn nhãn `[ĐÃ XÁC MINH HS/VSIC/IAF]` kèm lý giải rõ ràng trong `confidence_note_vi` và nhắc đối chiếu Biểu thuế XNK & Giấy ĐKKD chính thức.
