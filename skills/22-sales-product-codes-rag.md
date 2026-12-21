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

# Skill SK-22: Tra Cứu Mã HS FTS5 (Dual-Track) & Ánh Xạ VSIC / IAF EA

## 1. Vai trò & Mục tiêu
Tra cứu nhanh mã hàng hóa HS Code trên bảng riêng `sales_hs_catalog_fts` (cô lập khỏi 7 kho RAG `ollama:bge-m3`), đồng thời đối chiếu mã ngành `VSIC`, mã công nhận `IAF/EA` và nhóm ngành thực phẩm `ISO 22003`.

## 2. Ràng buộc an toàn
- Không bao giờ nạp `danh_muc_ma_hs_code.md` vào bảng `rag_chunks`.
- Ghi rõ mức độ tự tin khi chưa có mã HS khớp trực tiếp trong FTS5.
