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

# Skill SK-22: Tra Cứu Mã HS FTS5 (Dual-Track), 20 Nhóm Ngành VSIC/IAF & RAG Sales

## 1. Vai trò & Mục tiêu
Tra cứu nhanh mã hàng hóa HS Code trên bảng riêng `sales_hs_catalog_fts` (cô lập khỏi kho vector `rag_chunks`), kết hợp từ điển 20 nhóm ngành `HS_VSIC_IAF_CATALOG`, đối chiếu mã ngành `VSIC`, mã công nhận `IAF/EA` (39 lĩnh vực IAF ID 1) và phân nhóm chuỗi thực phẩm `ISO 22003` cho từng `ProductCodeItem`.

## 2. Chiến lược Dual-Track & Nạp Kho Tri Thức Sales
- **Song song Dual-Track (`GET /api/v1/sales/rag/search`):** Kết hợp tìm kiếm FTS5 trên `sales_hs_catalog_fts` (BM25 không dấu) với truy xuất các kho RAG được phép theo RBAC (`allowed_buckets_for_principal`: `kb_sales_playbook`, `kb_org_products` và 6 kho tổng quát) cùng trích đoạn tri thức từ 7 tài liệu R2.
- **Chuẩn hóa đầu ra `ProductCodeScanResult`:** Trả về danh sách `items: list[ProductCodeItem]` (kèm `hs_code`, `hs_chapter_note`, `vsic_code`, `iaf_ea_code`, `food_chain_category`, `testing_or_conformity_note`) và `rag_references`, có tinh chỉnh bằng LLM khi chạy chế độ live.
- **Nạp tài liệu Sales KB (Admin-only):** Hỗ trợ quét (`GET /api/v1/sales/rag/docs/scan`) và tải lên `.docx`, `.pdf`, `.xlsx`, `.txt`, `.md`, `.html` (`POST /api/v1/sales/rag/docs/upload`) chỉ vào `kb_sales_playbook` hoặc `kb_org_products`.

## 3. Ràng buộc an toàn
- Không bao giờ nạp `danh_muc_ma_hs_code.md` vào bảng `rag_chunks`.
- Ghi rõ mức độ tự tin khi chưa có mã HS khớp trực tiếp trong FTS5 và luôn nhắc đối chiếu Biểu thuế XNK & Giấy ĐKKD chính thức.
