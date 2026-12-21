# Báo Cáo Kiểm Toán Toàn Diện Hệ Thống Tri Thức 2 Tầng (`iso-agent-platform`)

> **Thời điểm đo:** `2026-12-21T10:14:47` | **Chế độ kiểm toán:** Chỉ đọc (`read_only_verified: true`) | **Chuẩn mã hóa:** TCVN 6909:2001 (Unicode NFC)

---

## 1. Tóm tắt Điều hành & Điểm SK-17 RAG Health

Hệ thống tri thức 2 tầng đang vận hành **ổn định và toàn vẹn về mặt cấu trúc** (`status: "healthy"`, **SK-17: `85/100`**). Không phát hiện hỏng hóc cơ sở dữ liệu, không có bản ghi mồ côi giữa bảng vector và chỉ mục FTS5, không còn chunk rơi về `hash_fallback_256`, và cơ chế phân tách RBAC 2 tầng hoạt động chính xác. Hai điểm nghẽn chính cần xử lý ở Bước 09 (`/boost`) là **phân mảnh không gian vector** (`1024d` vs `3072d`) và **4/9 kho còn mỏng (`< 10` chunks)**.

### 1.1. Bảng Kiểm tra Toàn vẹn Hệ thống (Phase 1)

| Hạng mục kiểm toán | Kết quả đo thực tế | Trạng thái | Ghi chú |
| :--- | :--- | :--- | :--- |
| `PRAGMA quick_check` | `["ok"]` | Đạt | Cơ sở dữ liệu SQLite toàn vẹn |
| Đối soát `rag_chunks` ↔ `rag_chunks_fts` | `1.826` ↔ `1.826` (`rag_missing_in_fts: 0`, `fts_orphan: 0`) | Đạt | Khớp 1–1 tuyệt đối |
| Danh mục kho YAML vs DB | `9` kho hợp lệ; `unknown_buckets_in_db: []`; `empty_buckets: []` | Đạt | Không có kho lạ, không có kho rỗng |
| `hash_fallback_256` | `0/1.826` (`0,0%`) | Đạt | Toàn bộ chunk đều có vector ngữ nghĩa thật |
| `sales_hs_catalog_fts` ↔ `sales_hs_catalog_base` | `2.424` ↔ `2.424` | Đạt | Khớp 1–1 toàn bộ danh mục mã HS |
| 6 bảng SQL Multi-CTE pháp lý | `73` bản ghi tổng cộng (chi tiết bên dưới) | Đạt | Vận hành bình thường |
| Slot domain dự kiến | `marketing` — *"Marketing (Dự kiến)"* (`status: "planned"`, `required_permission: "can_use_marketing"`, `buckets: []`) | Đạt | Đã giữ chỗ RBAC, chưa gắn kho |

### 1.2. Chi tiết 6 Bảng SQL Multi-CTE Pháp lý & Seed YAML

| Bảng dữ liệu | Số bản ghi | Tệp YAML seed ghi nhận |
| :--- | :---: | :--- |
| `legal_documents` | `15` | `00_core_foundation.yaml` |
| `legal_document_relations` | `11` | `01_sector_food_packaged_beverage.yaml` |
| `industry_sectors` | `4` | `02_sector_industrial_precision_mfg.yaml` |
| `legal_obligations` | `11` | `_schema_template.yaml` *(tệp mẫu schema)* |
| `sector_obligation_map` | `11` | — |
| `obligation_iso_clause_map` | `21` | — |
| **Tổng cộng (6 bảng)** | **`73`** | **`4` tệp YAML** |

### 1.3. Cơ cấu Điểm SK-17 (`85/100` — `healthy`)

| Thành phần điểm | Điểm đạt | Nhận định theo dữ liệu đo |
| :--- | :---: | :--- |
| `skills_parity` | `25` | Đạt |
| `python_vault` | `25` | Đạt |
| `rag_health` | `20` | Bị trừ điểm do pha trộn chiều vector và kho mỏng |
| `telemetry_resilience` | `15` | Đạt |
| **Tổng SK-17** | **`85`** | `golden_eval: null`; `baseline_delta: {}` |

**Hai phát hiện (`findings`) từ SK-17:**
1. **Mức `medium` (`mixed_or_hash_embeddings`):** `0/1.826` chunks (`0,0%`) dùng `hash_fallback_256`, nhưng phân bố chiều vector bị pha trộn giữa `1024d` (`1.721` chunks — `94,25%`) và `3072d` (`105` chunks — `5,75%`).
2. **Mức `low` (`sparse_rag_buckets`):** `4/9` kho RAG có `< 10` chunks: `kb_formatting_tcvn6909` (`2`), `kb_org_products` (`3`), `kb_sales_playbook` (`4`), `kb_training_audit` (`9`).

---

## 2. Phân tích Không gian Vector theo Từng Kho (9 Kho RAG)

Toàn bộ `1.826` chunks đang sử dụng **2 mô hình embedding khác chiều**:
- **`ollama:bge-m3` (`1024d`):** `1.721` chunks (**`94,25%`**)
- **`gemini:gemini-embedding-001` (`3072d`):** `105` chunks (**`5,75%`**)

| STT | Kho RAG (`bucket`) | `ollama:bge-m3` (`1024d`) | `gemini:gemini-embedding-001` (`3072d`) | Tổng chunks | Tỷ trọng toàn hệ thống | Tình trạng không gian vector |
| :---: | :--- | :---: | :---: | :---: | :---: | :--- |
| 1 | `kb_iso_standards` | `1.588` (`95,43%`) | `76` (`4,57%`) | **`1.664`** | `91,13%` | **Pha trộn (kho cũ)** |
| 2 | `kb_conformity_regulations` | `32` (`59,26%`) | `22` (`40,74%`) | **`54`** | `2,96%` | **Pha trộn (kho cũ)** |
| 3 | `kb_vietnam_laws` | `46` (`100%`) | `0` | **`46`** | `2,52%` | Thuần `1024d` |
| 4 | `kb_doc_control_and_ims` | `29` (`100%`) | `0` | **`29`** | `1,59%` | Thuần `1024d` |
| 5 | `kb_productivity_tools` | `15` (`100%`) | `0` | **`15`** | `0,82%` | Thuần `1024d` |
| 6 | `kb_training_audit` | `9` (`100%`) | `0` | **`9`** | `0,49%` | Thuần `1024d` *(mỏng `< 10`)* |
| 7 | `kb_sales_playbook` | `0` | `4` (`100%`) | **`4`** | `0,22%` | **Thuần `3072d` (kho mới, mỏng `< 10`)** |
| 8 | `kb_org_products` | `0` | `3` (`100%`) | **`3`** | `0,16%` | **Thuần `3072d` (kho mới, mỏng `< 10`)** |
| 9 | `kb_formatting_tcvn6909` | `2` (`100%`) | `0` | **`2`** | `0,11%` | Thuần `1024d` *(mỏng `< 10`)* |
| — | **Tổng cộng (9 kho)** | **`1.721`** (`94,25%`) | **`105`** (`5,75%`) | **`1.826`** | **`100,00%`** | **2 kho pha trộn, 2 kho thuần `3072d`, 5 kho thuần `1024d`** |

**Nhận định kiến trúc quan trọng:**
- Sự phân mảnh không gian `3072d` **không chỉ xuất hiện ở 2 kho mới** (`kb_org_products`: `3` chunks; `kb_sales_playbook`: `4` chunks — cộng `7` chunks, chiếm `6,67%` tổng số vector `3072d`).
- **Phần lớn vector `3072d` nằm ở 2 kho cũ** (`98/105` chunks, chiếm **`93,33%`** tổng số `3072d`): `kb_iso_standards` có `76` chunks `3072d` và `kb_conformity_regulations` có `22` chunks `3072d` (gần `41%` kho quy chuẩn hợp quy bị trộn chiều).
- Mất cân đối dung lượng rất rõ: riêng `kb_iso_standards` chiếm **`91,13%`** tổng tri thức (`1.664/1.826`), trong khi 8 kho còn lại cộng lại chỉ có `162` chunks (`8,87%`).

---

## 3. Chất lượng Chunk & Phân tách RBAC 2 Tầng

### 3.1. Kết quả Quét Nhiễu Chunk (`noise_stats`)

| Tiêu chí quét nhiễu | Số lượng | Tỷ lệ / `1.826` | Đánh giá |
| :--- | :---: | :---: | :--- |
| Chunk quá ngắn (`< 60` ký tự) | **`5`** | `0,27%` | **Cần dọn nhẹ** (tất cả thuộc `kb_iso_standards`) |
| Mục lục dấu chấm (`toc_dotted`) | `0` | `0,00%` | Sạch |
| Trùng mã băm (`duplicate_hash`) | `0` | `0,00%` | Sạch |
| Chỉ chứa ký tự phân tách (`separator_only`) | `0` | `0,00%` | Sạch |
| Rò rỉ Trụ cột 01 / `_HET_HIEU_LUC` | `0` | `0,00%` | **Sạch tuyệt đối** |

**Chi tiết 5 chunk ngắn `< 60` ký tự (đều thuộc `kb_iso_standards`):**

| `chunk_id` | Tệp nguồn | Độ dài (ký tự) |
| :--- | :--- | :---: |
| `7446865c197627d116be` | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_14001_2026_He_Thong_QL_Moi_Truong.docx` | `57` |
| `706d9c13b5791aa3fa8c` | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_22000_2018_He_Thong_QL_An_Toan_Thuc_Pham.pdf` | `40` |
| `a6de2ce1db56cbbc9c98` | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf` | `40` |
| `6deb58805f84be057090` | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf` | `49` |
| `bd150160f924c0a3b681` | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf` | `44` |

*(Phân bố nguồn: `3` chunks từ PDF `ISO 13485:2017`, `1` chunk từ PDF `ISO 22000:2018`, `1` chunk từ DOCX `ISO 14001:2026`.)*

### 3.2. Xác minh Phân tách RBAC 2 Tầng (`allowed_buckets_for_principal()`)

| Vai trò kiểm thử | Số kho được phép | Kho dùng chung | Kho bị chặn | Kết luận xác minh |
| :--- | :---: | :--- | :--- | :--- |
| `admin` | **`9/9`** | Toàn bộ 9 kho | Không | Đạt |
| `delivery_only` | **`8/9`** | `kb_iso_standards`, `kb_productivity_tools`, `kb_conformity_regulations`, `kb_training_audit`, `kb_vietnam_laws`, `kb_org_products` *(+ 2 kho Delivery: `kb_doc_control_and_ims`, `kb_formatting_tcvn6909`)* | `kb_sales_playbook` | `delivery_blocked_from_sales_playbook: true` (**Đạt**) |
| `sales_only` | **`7/9`** | `kb_iso_standards`, `kb_productivity_tools`, `kb_conformity_regulations`, `kb_training_audit`, `kb_vietnam_laws`, `kb_org_products` *(+ 1 kho Sales: `kb_sales_playbook`)* | `kb_doc_control_and_ims`, `kb_formatting_tcvn6909` | `sales_blocked_from_delivery_buckets: true` (**Đạt**) |

---

## 4. Hiệu năng Thực tế (HS FTS5, SQL Multi-CTE & 12 Truy vấn Chéo 9 Kho)

### 4.1. Danh mục Mã HS FTS5 (`sales_hs_catalog_fts`, `2.424` dòng)

| Truy vấn | Độ trễ (ms) | So với `<= 200 ms` | Số hits | `top_hs` trả về | Ghi nhận chất lượng truy hồi |
| :--- | :---: | :---: | :---: | :--- | :--- |
| `"cà phê rang xay"` | `34,48` | Đạt | `5` | `2101.12.92, 2101.12.99` | Khớp nhóm cà phê hòa tan/chế phẩm |
| `"sau rieng tuoi"` | `7,20` | Đạt | `5` | `0206.80.00, 0206.90.00, 02.07, 01.05, 0207.11.00, 0207.12.00` | **Cảnh báo lệch mã:** trả về nhóm `01.xx–02.xx` thay vì trái cây |
| `"nước yến sào"` | `7,67` | Đạt | `5` | `4201.00.00` | **Cảnh báo lệch mã:** trả về mã `4201.00.00` |
| `"0902"` | `4,01` | Đạt | `2` | `0902.30, 0902.30.10, 0902.30.90, 0902.40, 0902.40.10, 0902.40.90` | Khớp đúng tiền tố mã `0902` |
| `"thép không gỉ"` | `15,50` | Đạt | `5` | `72.27, 7227.10.00, 7227.20.00, 7227.90, 7227.90.10, 7227.90.90` | Khớp đúng nhóm thép `72.27` |

- **Tổng hợp độ trễ HS FTS5:** nhỏ nhất `4,01 ms`, lớn nhất `34,48 ms`, trung bình **`13,77 ms`** (`5/5` đạt ngưỡng `<= 200 ms`).
- **Phát hiện cần lưu ý:** Tốc độ FTS5 rất nhanh, nhưng **chất lượng truy hồi từ khóa** trên 2 truy vấn `"sau rieng tuoi"` và `"nước yến sào"` trả về mã lệch nhóm sản phẩm (`01.05`/`02.06`/`02.07` và `4201.00.00`). Cần rà soát tokenizer/bỏ dấu tiếng Việt và trọng số cột FTS5.

### 4.2. SQL Multi-CTE Pháp lý

| Tác vụ | Độ trễ (ms) | Trạng thái | So với `<= 200 ms` | Tham chiếu |
| :--- | :---: | :---: | :---: | :--- |
| `query_matrix` | `22,80` | `query_matrix_ok: true` | Đạt | — |
| `audit_gap` | `29,74` | `audit_gap_ok: true` | Đạt | `audit_gap_task_id: "ISO-16B35B35"` |

### 4.3. Benchmark 12 Truy vấn Chéo 9 Kho (`rag_12_queries_bench`)

| `qid` | `target_buckets` | `returned_buckets` | Hits | `top_score` | `< 0.45` (CRAG) | Cold (ms) | Đạt `<= 200 ms` (Cold) | Warm (ms) | Đạt `<= 200 ms` (Warm) | Lỗi |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Q01_ISO_9001` | `kb_iso_standards` | `kb_iso_standards` | `3` | `2,0578` | `false` | `9.982,32` | **Vượt** | `128,78` | Đạt | — |
| `Q02_ISO_2026` | `kb_iso_standards` | `kb_iso_standards` | `3` | `1,4684` | `false` | `371,72` | **Vượt** | `75,39` | Đạt | — |
| `Q03_NSCL_5S` | `kb_productivity_tools` | `kb_productivity_tools` | `3` | `0,9993` | `false` | `80,51` | Đạt | `2,14` | Đạt | — |
| `Q04_QCVN_PT5` | `kb_conformity_regulations` | `kb_conformity_regulations` | `3` | `1,1610` | `false` | `202,11` | **Vượt** *(sát ngưỡng)* | `2,92` | Đạt | — |
| `Q05_AUDIT_19011` | `kb_training_audit` | `kb_training_audit` | `3` | `1,3094` | `false` | `74,88` | Đạt | `1,76` | Đạt | — |
| `Q06_IMS_HLS` | `kb_doc_control_and_ims` | `kb_doc_control_and_ims` | `3` | `0,9421` | `false` | `170,27` | Đạt | `2,66` | Đạt | — |
| `Q07_TCVN_6909` | `kb_formatting_tcvn6909` | `kb_formatting_tcvn6909` | `2` | `1,1866` | `false` | `131,75` | Đạt | `1,55` | Đạt | — |
| `Q08_VN_LAWS` | `kb_vietnam_laws` | `kb_vietnam_laws` | `3` | `1,1718` | `false` | `172,41` | Đạt | `3,35` | Đạt | — |
| `Q09_ORG_PRODUCTS_3072D` | `kb_org_products` | `kb_org_products` | `3` | `1,0991` | `false` | `1.260,25` | **Vượt** | `1,77` | Đạt | — |
| `Q10_SALES_PLAYBOOK_3072D` | `kb_sales_playbook` | `kb_sales_playbook` | `3` | `1,0376` | `false` | `483,47` | **Vượt** | `1,88` | Đạt | — |
| `Q11_CROSS_DIM_1024_3072` | `kb_iso_standards`, `kb_org_products` | `kb_iso_standards`, `kb_org_products` | `6` | `1,2365` | `false` | `613,14` | **Vượt** | `76,53` | Đạt | — |
| `Q12_CROSS_DIM_SALES_IMS` | `kb_doc_control_and_ims`, `kb_sales_playbook` | `kb_doc_control_and_ims`, `kb_sales_playbook` | `6` | `1,0902` | `false` | `568,15` | **Vượt** | `4,26` | Đạt | — |

**Phân tích tổng hợp Benchmark 12 Truy vấn:**
- **Độ chính xác định tuyến & lỗi:** `12/12` câu trả về đúng `target_buckets` (kể cả `Q11`, `Q12` xuyên chiều `1024d ↔ 3072d`, mỗi câu `6` hits), `0/12` lỗi runtime.
- **Ngưỡng CRAG `< 0.45`:** **`0/12` câu rơi dưới `0,45`** (`top_score` dao động từ `0,9421` ở `Q06_IMS_HLS` đến `2,0578` ở `Q01_ISO_9001`). Do giá trị vượt `1,0`, cần lưu ý đây là thang điểm tổng hợp/hybrid (không phải cosine thuần) và hệ thống chưa có `golden_eval` (`null`) để đo Recall/MRR khách quan.
- **Độ trễ Warm (so với `<= 200 ms`):** **`12/12` đạt (100%)** — min `1,55 ms` (`Q07`), max `128,78 ms` (`Q01`), trung bình **`25,25 ms`**. Ba câu warm cao nhất (`Q01`: `128,78 ms`, `Q11`: `76,53 ms`, `Q02`: `75,39 ms`) đều truy vấn kho lớn nhất `kb_iso_standards` (`1.664` chunks), trong khi các kho nhỏ đạt `1,55–4,26 ms`.
- **Độ trễ Cold (so với `<= 200 ms`):** chỉ **`5/12` đạt** (`Q03`, `Q05`, `Q06`, `Q07`, `Q08`) và **`7/12` vượt ngưỡng** — trung bình **`1.175,92 ms`** (nếu loại trừ ngoại lai khởi tạo lạnh `Q01` `9.982,32 ms`, trung bình `11` câu còn lại vẫn là **`375,33 ms`**).
- **Bằng chứng chi phí xuyên chiều `Q09`–`Q12`:** **Tất cả `4/4` câu chạm không gian `3072d` đều vượt mạnh ngưỡng `200 ms` ở lần chạy cold**: `Q09` (`1.260,25 ms`), `Q10` (`483,47 ms`), `Q11` (`613,14 ms`), `Q12` (`568,15 ms`). Điều này cho thấy chi phí cold rõ rệt khi hệ thống phải gọi/nạp embedding `3072d` hoặc điều phối 2 provider trên cùng luồng truy vấn.

---

## 5. Khuyến nghị Kiến trúc & Lộ trình Xử lý Bước 09 (`/boost`)

### 5.1. So sánh Trade-off: (A) Chuẩn hóa `1024d` vs (B) Tách không gian vector theo provider

| Tiêu chí | Phương án A: Chuẩn hóa toàn bộ về `1024d ollama:bge-m3` (`--only-mismatched`) | Phương án B: Tách không gian vector theo provider (`1024d` & `3072d`) |
| :--- | :--- | :--- |
| Phạm vi thay đổi dữ liệu | Chỉ re-embed **`105/1.826` chunks (`5,75%`)**: `76` (`kb_iso_standards`) + `22` (`kb_conformity_regulations`) + `4` (`kb_sales_playbook`) + `3` (`kb_org_products`). | Không cần re-embed; giữ nguyên `105` chunks `3072d` và `1.721` chunks `1024d`. |
| Tính nhất quán toán học | **1 không gian vector duy nhất**, so khớp trực tiếp nội bộ và liên kho không cần quy đổi. | Phải tách 2 chỉ mục/collection và hợp nhất kết quả qua tầng trung gian (phức tạp hóa scoring/ranking). |
| Hiệu năng cold & xuyên kho | Loại bỏ hoàn toàn chi phí cold do provider thứ hai (`Q09`–`Q12`: `483,47`–`1.260,25 ms` ở trạng thái hiện tại). | Tiếp tục chịu độ trễ cao ở truy vấn liên kho khi phải nhúng truy vấn bằng cả 2 provider. |
| Chi phí vận hành & phụ thuộc ngoài | Local-first, không phát sinh chi phí/độ trễ API ngoài ở pha truy vấn; chỉ cần Ollama sẵn sàng khi ingest/reindex. | Phụ thuộc đồng thời cả Ollama và Gemini API cho mỗi truy vấn liên kho; tăng điểm lỗi vận hành. |
| Tương thích domain `marketing` | Mọi kho mới dùng chuẩn duy nhất `ollama:bge-m3` (`1024d`). | Dễ tái diễn pha trộn chiều khi mở rộng thêm kho mới. |
| Tác động điểm SK-17 | **Đóng dứt điểm** finding `medium` (`mixed_or_hash_embeddings`). | Không xóa được bản chất đa chiều trong hệ thống (`kb_iso_standards` và `kb_conformity_regulations` vẫn bị phân mảnh nếu không tách kho con). |

### 5.2. Chốt Phương án Kiến trúc Tối ưu

> **Khuyến nghị chốt: Phương án (A) — Chuẩn hóa toàn bộ hệ thống về `1024d ollama:bge-m3`.**

Lý do quyết định: tỷ lệ lệch chiều chỉ **`5,75%` (`105/1.826` chunks)** nên chi phí chuẩn hóa rất thấp, có cơ chế sao lưu an toàn (`--backup`), giải quyết đồng thời cả **pha trộn trong cùng kho** (`kb_iso_standards`, `kb_conformity_regulations`) lẫn **lệch chiều xuyên kho** (`Q11`, `Q12`), loại bỏ độ trễ cold của luồng `3072d`, và đưa SK-17 về trạng thái sạch phát hiện `mixed_or_hash_embeddings`.

Lệnh thực thi chuẩn (khi bật Ollama):
```bash
uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --backup
```

### 5.3. Danh sách Bồi đắp cho 4 Kho Mỏng (`< 10` chunks)

Thực hiện nạp tài liệu chuẩn hóa qua `scripts/import_curated_kb.py` hoặc lệnh `/import` trên Telegram (ưu tiên theo thứ tự mỏng nhất và phạm vi sử dụng):

| Ưu tiên | Kho RAG | Hiện có | Phạm vi RBAC | Lưu ý kỹ thuật khi bồi đắp |
| :---: | :--- | :---: | :--- | :--- |
| 1 | `kb_formatting_tcvn6909` | **`2`** | `delivery_only` / `admin` | Mỏng nhất toàn hệ thống; bổ sung quy chuẩn định dạng TCVN 6909:2001, biểu mẫu trình bày chuẩn |
| 2 | `kb_org_products` | **`3`** | Dùng chung (Delivery & Sales) | Cần bồi đắp và chuẩn hóa từ `3072d` về `1024d` để xóa độ trễ cold `1.260,25 ms` ở `Q09` |
| 3 | `kb_sales_playbook` | **`4`** | `sales_only` / `admin` | Cần bồi đắp và chuẩn hóa từ `3072d` về `1024d` để xóa độ trễ cold `483,47 ms` ở `Q10` |
| 4 | `kb_training_audit` | **`9`** | Dùng chung (Delivery & Sales) | Sát ngưỡng `10` chunks; chỉ cần bổ sung tối thiểu tài liệu đào tạo/đánh giá nội bộ để thoát diện cảnh báo SK-17 |

### 5.4. Lộ trình Thực thi Bước 09 (`/boost`)

1. **Chuẩn hóa vector (`P0`):** Chạy `uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --backup` để đồng nhất `105` chunks `3072d` về `1024d`.
2. **Dọn nhiễu nhẹ (`P1`):** Rà soát/gộp hoặc loại bỏ `5` chunk ngắn `< 60` ký tự trong `kb_iso_standards` (`3` chunks `ISO 13485:2017 PDF`, `1` chunk `ISO 22000:2018 PDF`, `1` chunk `ISO 14001:2026 DOCX`).
3. **Bồi đắp 4 kho mỏng (`P1`):** Nạp bổ sung qua `scripts/import_curated_kb.py` / `/import` theo thứ tự bảng mục 5.3, đưa cả 4 kho vượt mốc `>= 10` chunks bằng chuẩn `ollama:bge-m3` (`1024d`).
4. **Sửa chất lượng tìm kiếm HS FTS5 (`P1`):** Điều tra và hiệu chỉnh xử lý bỏ dấu tiếng Việt/trọng số token trên `sales_hs_catalog_fts` đối với 2 ca lỗi thực tế (`"sau rieng tuoi"` → `0206/0207/01.05`, `"nước yến sào"` → `4201.00.00`).
5. **Ổn định cold-start & đo lường chuẩn (`P2`):** Bổ sung cơ chế warm-up cho truy vấn đầu tiên trên `kb_iso_standards` (`Q01` cold `9.982,32 ms` → warm `128,78 ms`), thiết lập bộ `golden_eval` (hiện `null`) và ghi nhận `baseline_delta` cho SK-17.
6. **Sẵn sàng domain tương lai (`P3`):** Giữ nguyên slot `marketing` (`status: "planned"`, `required_permission: "can_use_marketing"`, `buckets: []`) và quy định bắt buộc dùng `ollama:bge-m3` (`1024d`) khi bắt đầu nạp dữ liệu.
