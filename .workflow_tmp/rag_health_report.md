# Báo Cáo Kiểm Toán Sức Khỏe 7 Kho RAG (`iso-agent-platform`)

> **Huy hiệu Xác thực:** **100% Read-Only Verified** (`read_only_verified_after_p3: true`)  
> **Thời điểm kiểm toán:** `2026-12-17T14:20:18` • **Cơ sở dữ liệu:** `data/iso_agent.db` (`62.71 MB`, SHA-256: `99e1396784e9a5d9623c5006dd18002b808adf8eedda53f46920573f50aa24c4`)  
> **Phạm vi bảo toàn:** Toàn bộ kiểm toán mở SQLite ở chế độ `mode=ro`, benchmark và đánh giá `SK-17` chạy trên bản sao tạm trong RAM/temp; `data/iso_agent.db`, `outputs/traces/` và `knowledge_base/` giữ nguyên vẹn byte-by-byte.

---

## 1. Tổng quan Sức khỏe RAG & Đánh giá SK-17 (`>= 24/25`)

- **Trạng thái tổng thể RAG:** **VÀNG** *(Nền tảng FTS5, toàn vẹn bảng, độ trễ warm và chất lượng truy xuất đều khỏe, nhưng chưa đạt ngưỡng mục tiêu `SK-17 rag_health >= 24/25` do còn vector lệch chiều và 2 kho mỏng).*
- **Điểm `SK-17 rag_health` thực tế:** **`21/25`** (mục tiêu: **`>= 24/25`**, còn thiếu **3 điểm** để đạt mục tiêu và **4 điểm** so với mức tối đa):
  - Trừ **3 điểm** (`medium`, `mixed_or_hash_embeddings`): lẫn 2 chiều vector (`1024` vs `3072`) trong `rag_chunks` (`1721` chunks `1024d` và `98` chunks `3072d`; tỷ lệ `hash_fallback_256` = `0/1819` = `0.0%`).
  - Trừ **1 điểm** (`low`, `sparse_rag_buckets`): `2/7` kho mỏng `< 10` chunks (`kb_formatting_tcvn6909` và `kb_training_audit`).
- **Tổng điểm `SK-17 coherence_score`:** **`86/100`** (trạng thái hệ thống: `healthy`), phân bổ 4 chiều:
  - `skills_parity`: **`25/25`**
  - `python_vault`: **`25/25`**
  - `rag_health`: **`21/25`**
  - `telemetry_resilience`: **`15/25`** *(bị trừ điểm do 2 phát hiện ngoài RAG là `high_model_fallback_rate` `54.3%` = `19/35` lượt chat gần nhất và `high_p95_latency` `p95 = 324152 ms`, trung bình `86803 ms`).*
- **Huy hiệu bảo toàn Read-Only:** **100% Read-Only Verified** — `read_only_verified_after_p3 = true`, không ghi/sửa/xóa hay reindex bất kỳ bản ghi nào trên `data/iso_agent.db`, `outputs/traces/` hoặc `knowledge_base/`.

### 3–4 điểm nghẽn / lỗi nghiêm trọng nhất cần xử lý
1. **Lệch chiều vector (`3072d` vs `1024d`) trên 98/1819 chunks (5.39%):** Tồn tại `98` chunks dùng `gemini:gemini-embedding-001` (`3072d`) trộn lẫn với `1721` chunks `ollama:bge-m3` (`1024d`) tại `kb_iso_standards` (`76` chunks) và `kb_conformity_regulations` (`22` chunks). Lỗi này trực tiếp làm `SK-17 rag_health` mất **3 điểm** và khiến `98` chunks đó bị loại khỏi phép tính cosine vector `1024d` khi truy vấn với `ollama:bge-m3`.
2. **2/7 kho RAG còn quá mỏng (`THIN_<10`):** `kb_formatting_tcvn6909` chỉ có **`2` chunks** (`1` tệp) và `kb_training_audit` chỉ có **`9` chunks** (`3` tệp). Hậu quả là `SK-17 rag_health` bị trừ **1 điểm** (`sparse_rag_buckets`) và truy vấn `Q09` vào `kb_formatting_tcvn6909` chỉ trả về được `2` kết quả dù ngưỡng `top_k = 5`.
3. **Mất cân đối phân bổ & tồn dư nhiễu ngắn/dấu chấm tại `kb_iso_standards`:** `kb_iso_standards` chiếm tới `1664/1819` chunks (`91.48%`), đồng thời là kho duy nhất còn `5` chunks ngắn `< 60` ký tự (`40–57` ký tự, chủ yếu là marker trang PDF / tiêu đề phụ lục) và `1` chunk chứa chuỗi `>= 5` dấu chấm (`1d131a3e52cf8f66f508`). Trong khi đó `5/7` kho (`kb_productivity_tools`, `kb_training_audit`, `kb_doc_control_and_ims`, `kb_formatting_tcvn6909`, `kb_vietnam_laws`) đều dưới mốc `50` chunks.
4. **Độ trễ khởi động nguội Ollama & chênh lệch độ trễ warm theo kích thước kho:** Lần thăm dò `ollama:bge-m3` ban đầu mất `10244.38 ms`, truy vấn `Q01` cold mất `2408.53 ms` (`cold p95 = 1552.09 ms`). Ở trạng thái warm, 3 truy vấn vào kho lớn `kb_iso_standards` (`Q01–Q03`) mất `80.82–126.09 ms`, cao gấp nhiều lần so với `1.37–3.54 ms` ở 6 kho còn lại (`Q04–Q10`).

---

## 2. Pha 1 — Toàn vẹn Bảng, Phân bổ 7 Kho & Vector `1024d`

### 2.1. Phân bổ 7 ngăn chuẩn (`rag_chunks`)
| STT | `bucket_id` | Số chunks | Số tệp | Trạng thái | Ghi chú |
| :-: | :--- | ---: | ---: | :---: | :--- |
| 1 | `kb_iso_standards` | 1664 | 13 | `OK` | Chiếm `91.48%` tổng chunks; có `76` chunks `3072d` |
| 2 | `kb_productivity_tools` | 15 | 2 | `OK` | Đạt ngưỡng `>= 10`, nhưng còn ít tệp nguồn (`2` tệp) |
| 3 | `kb_conformity_regulations` | 54 | 5 | `OK` | Đạt mốc `>= 50`; có `22` chunks `3072d` |
| 4 | `kb_training_audit` | 9 | 3 | `THIN_<10` | Thiếu `>= 1` chunk để thoát ngưỡng mỏng `< 10` |
| 5 | `kb_doc_control_and_ims` | 29 | 3 | `OK` | Đạt ngưỡng `>= 10`, dưới mốc dày `50` |
| 6 | `kb_formatting_tcvn6909` | 2 | 1 | `THIN_<10` | Kho mỏng nhất hệ thống (`2` chunks / `1` tệp) |
| 7 | `kb_vietnam_laws` | 46 | 5 | `OK` | Sát mốc `50` (còn thiếu `4` chunks) |
| **Tổng** | **7/7 ngăn chuẩn** | **1819** | **32** | — | **`unknown_buckets = []` • `empty_buckets = []`** |

- **Ngăn lạ (`unknown_buckets`):** `0` (không có).
- **Ngăn trống (`empty_buckets`):** `0` (không có).
- **Ngăn mỏng (`thin_buckets_lt10`):** `2` ngăn (`kb_training_audit`, `kb_formatting_tcvn6909`).

### 2.2. Kiểm tra Vector `1024d` (`ollama:bge-m3`) & Toàn vẹn Schema
- **Chuẩn `1024d` (`ollama:bge-m3`):** **`1721 / 1819` chunks (`94.61%`)** (`col_dim = 1024`, `actual_json_dim = 1024`).
- **Lệch chiều (`3072d` — `gemini:gemini-embedding-001`):** **`98 / 1819` chunks (`5.39%`)** (`col_dim = 3072`, `actual_json_dim = 3072`), nằm ở đúng **2 kho / 2 tệp** sau:
  1. Kho **`kb_iso_standards`** — **`76` chunks** — Tệp: `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_VietGAP_TCVN_11892-1_2026_Tieu_Chuan_Quoc_Gia_Thuc_Hanh_Nong_Nghiep_Tot.pdf` (`gemini:gemini-embedding-001`, `actual_dim = 3072`).
  2. Kho **`kb_conformity_regulations`** — **`22` chunks** — Tệp: `curated_WEB-1F74821A.md` (`gemini:gemini-embedding-001`, `actual_dim = 3072`).
- **Chunk `hash_fallback` giả (`hash_fallback_count`):** **`0`** (`0.0%`).
- **Lỗi JSON embedding (`malformed_json_count`):** **`0`**.
- **Lệch giữa cột `embedding_dim` và độ dài mảng JSON (`col_vs_json_dim_mismatch`):** **`0`**.

### 2.3. Đối khớp FTS5 & Toàn vẹn SQLite
- **Tỷ lệ khớp 1-1 `rag_chunks` ↔ `rag_chunks_fts`:** **`1819 / 1819` (`100%`, `is_exact_1to1 = true`)**.
  - `missing_in_fts_count`: **`0`** (`[]`)
  - `orphan_in_fts_count`: **`0`** (`[]`)
  - `duplicate_in_fts_count`: **`0`**
- **`PRAGMA quick_check`:** **`ok`** (`["ok"]`).

---

## 3. Pha 2 — Chất lượng Ngữ nghĩa, Chunk Nhiễu & Rò rỉ Dữ liệu

### 3.1. Tổng hợp kết quả quét theo tiêu chí `filter_noisy_rag_chunks()` (`1819` chunks)
| Tiêu chí kiểm tra | Số lượng | Phân bổ theo kho | Ghi chú kỹ thuật |
| :--- | ---: | :--- | :--- |
| Ngắn `< 60` ký tự (`short_lt_60`) | **5** | `kb_iso_standards`: 5 | Toàn bộ nằm trong dải `40–57` ký tự |
| Cực ngắn `< 40` ký tự (`short_lt_40`) | **0** | Không có | Đạt ngưỡng lọc mặc định `min_chars = 40` |
| Chỉ ký tự phân cách (`separator_only`) | **0** | Không có | Sạch 100% |
| Mục lục dấu chấm nghiêm ngặt (`toc_dotted_strict`) | **0** | Không có | Sạch 100% theo quy tắc TOC nghiêm ngặt |
| Chứa `>= 5` dấu chấm / dấu chấm lửng (`contains_5_dots_or_ellipsis`) | **1** | `kb_iso_standards`: 1 | Chỉ `1` cụm (`dot_runs = 1`) trong chunk `636` ký tự |
| Running footer PDF (`running_footer`) | **0** | Không có | Sạch 100% |
| Trùng hash nội kho (`duplicate_within_same_bucket`) | **0** | Không có | `duplicate_hash_groups = 0`, `duplicate_extra_chunks = 0` |
| Trùng hash liên kho (`duplicate_cross_bucket`) | **0** | Không có | Sạch 100% |

*(6 kho ngoài `kb_iso_standards` đều đạt `0` chunk nhiễu ở mọi tiêu chí.)*

### 3.2. Danh sách mẫu `chunk_id` & `source_file` thật phát hiện trong Pha 2
**Nhóm `< 60` ký tự (`short_lt_60` — 5/5 mẫu tại `kb_iso_standards`):**
1. `chunk_id`: `7446865c197627d116be` (`chunk_index: 103`, `len: 57`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_14001_2026_He_Thong_QL_Moi_Truong.docx`  
   Snippet: `"## Phụ lục A (tham khảo) Hướng dẫn sử dụng tài liệu này"`
2. `chunk_id`: `706d9c13b5791aa3fa8c` (`chunk_index: 126`, `len: 40`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_22000_2018_He_Thong_QL_An_Toan_Thuc_Pham.pdf`  
   Snippet: `"<!-- Trang 81-83 --> TCVN ISO 22000:2018"`
3. `chunk_id`: `a6de2ce1db56cbbc9c98` (`chunk_index: 92`, `len: 40`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf`  
   Snippet: `"<!-- Trang 41-48 --> TCVN ISO 13485:2017"`
4. `chunk_id`: `6deb58805f84be057090` (`chunk_index: 99`, `len: 49`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf`  
   Snippet: `"45 TCVN ISO 13485:2017 ## Phụ lục B (tham khảo)"`
5. `chunk_id`: `bd150160f924c0a3b681` (`chunk_index: 110`, `len: 44`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_TCVN_ISO_13485_2017_He_Thong_QL_Chat_Luong_Trang_Thiet_Bi_Y_Te.pdf`  
   Snippet: `"50 <!-- Trang 49-54 --> TCVN ISO 13485:2017"`

**Nhóm chứa `>= 5` dấu chấm liên tiếp (`contains_5_dots_or_ellipsis` — 1/1 mẫu tại `kb_iso_standards`):**
- `chunk_id`: `1d131a3e52cf8f66f508` (`chunk_index: 48`, `len: 636`, `dot_runs: 1`) — `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_VietGAP_TCVN_11892-1_2026_Tieu_Chuan_Quoc_Gia_Thuc_Hanh_Nong_Nghiep_Tot.pdf`  
  Snippet: `"### D.1 Danh mục kiểm tra xây dựng hợp lý để đảm bảo giảm thiểu nguy cơ ô nhiễm cho sản phẩm, đảm bảo an toàn cho người "`  
  *(Nhận xét: Đây là chunk nội dung dài `636` ký tự, chỉ có 1 đoạn dấu chấm trong danh mục kiểm tra chứ không phải trang mục lục rác, nên rule `toc_dotted_strict` bằng `0` là chính xác.)*

### 3.3. Kiểm toán rò rỉ dữ liệu Google Drive Trụ cột 01 & `_HET_HIEU_LUC`
| Hạng mục rò rỉ | Đường dẫn / Tên tệp | Chỉ nhắc thuật ngữ trong nội dung văn bản hợp lệ | Kết luận |
| :--- | ---: | ---: | :--- |
| Nhãn `_HET_HIEU_LUC` | **0** (`het_hieu_luc_in_path_or_filename = 0`) | **0** (`het_hieu_luc_in_prose_only = 0`) | Sạch hoàn toàn |
| Hồ sơ mẫu Google Drive Trụ cột 01 (`01_TAI_LIEU_MAU_TEMPLATES/`) | **0** (`pillar01_drive_sample_in_path_or_filename = 0`) | **0** (`pillar01_or_tpl_in_prose_only = 0`) | Sạch hoàn toàn |

---

## 4. Pha 3 — Hiệu năng Cold/Warm & Độ liên quan 10 Truy vấn Lai (`FTS5 + Vector RRF + RAM Cache`)

### 4.1. Trạng thái mô hình & tóm tắt chỉ số hiệu năng
- **Trạng thái `ollama:bge-m3` lúc chạy Phase 3:** **`online = true`** (`vector_dim = 1024`, `probe_ms = 10244.38 ms`, `error = ""`). Router chính cấu hình `router_provider = "gemini"`, `router_is_dry_run = false`; cả **`10/10`** truy vấn đều bật `vector_plan_enabled = true` và `vector_plan_use_local_ollama = true` (dùng `ollama:bge-m3` 1024d cục bộ để khớp chiều kho).
- **Độ trễ Cold (lần đầu):** `cold p50 = 169.52 ms` • `cold p95 = 1552.09 ms` • `cold max = 2408.53 ms` (`Q01`).
- **Độ trễ Warm (có RAM Cache):** `warm p50 = 2.99 ms` • `warm p95 = 125.77 ms` • `warm max = 126.09 ms` (`Q02`).
- **Đạt mục tiêu `warm <= 200 ms`:** **`10/10` (`100%`)** (`warm_over_200ms_ids = []`).
- **Dưới ngưỡng Corrective RAG (`< 0.45`):** **`0/10` (`0%`)** (`below_045_ids = []`). Điểm top-1: `score_avg = 1.3339`, `score_min = 0.8267` (`Q05`), `score_max = 2.0041` (`Q01`).
- **Độ chính xác `auto_route` đoán kho:** **`10/10` (`100%`)** (`auto_route_miss_ids = []`).

### 4.2. Bảng chi tiết 10 truy vấn (`Q01..Q10`)
| ID | Kho mục tiêu | `auto_route` (Trúng?) | `cold_ms` | `warm_ms` | `<=200ms?` | `top_score` | `<0.45?` | Tệp top-1 (`chunk_id`) |
| :-: | :--- | :--- | ---: | ---: | :-: | ---: | :-: | :--- |
| **Q01** | `kb_iso_standards` | `kb_iso_standards` (Trúng) | 2408.53 | 125.37 | Đạt | 2.0041 | Không | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_9001_2026_He_Thong_QL_Chat_Luong.pdf` (`53955604ae5e488e8b11`) |
| **Q02** | `kb_iso_standards` | `kb_iso_standards` (Trúng) | 505.32 | 126.09 | Đạt | 1.6789 | Không | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_9001_2015_He_Thong_QLCL.pdf` (`d8705c12d7ac67b5c8b2`) |
| **Q03** | `kb_iso_standards` | `kb_iso_standards` (Trúng) | 226.46 | 80.82 | Đạt | 1.4689 | Không | `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_ISO_14001_2015_He_Thong_QL_Moi_Truong.pdf` (`6c8a0248985c97a68704`) |
| **Q04** | `kb_productivity_tools` | `kb_productivity_tools`, `kb_formatting_tcvn6909` (Trúng) | 142.69 | 2.01 | Đạt | 1.0477 | Không | `curated_WEB-6E699D56.md` (`28eb6269a0d4cfe40a44`) |
| **Q05** | `kb_productivity_tools` | `kb_productivity_tools` (Trúng) | 141.18 | 1.74 | Đạt | 0.8267 | Không | `curated_WEB-6E699D56.md` (`ceab9d90b3394cc4571c`) |
| **Q06** | `kb_conformity_regulations` | `kb_conformity_regulations`, `kb_training_audit`, `kb_vietnam_laws` (Trúng) | 192.53 | 3.41 | Đạt | 1.2772 | Không | `curated_WEB-26E6ADD6.md` (`7d1d8addf8880f02f7f1`) |
| **Q07** | `kb_training_audit` | `kb_iso_standards`, `kb_training_audit` (Trúng) | 131.05 | 1.78 | Đạt | 1.3653 | Không | `training_and_internal_audit_guide.md` (`071e6e323730cbf015fc`) |
| **Q08** | `kb_doc_control_and_ims` | `kb_iso_standards`, `kb_doc_control_and_ims` (Trúng) | 152.82 | 2.56 | Đạt | 1.0407 | Không | `ims_hls_merge_matrix.md` (`2232912d105cc4410d2d`) |
| **Q09** | `kb_formatting_tcvn6909` | `kb_conformity_regulations`, `kb_formatting_tcvn6909`, `kb_vietnam_laws` (Trúng) | 127.24 | 1.37 | Đạt | 1.3492 | Không | `tcvn6909_formatting_rules.md` (`ccbf316849a2a6b0f9ed`) *(chỉ có `hits_count = 2` do kho chỉ có 2 chunks)* |
| **Q10** | `kb_vietnam_laws` | `kb_vietnam_laws` (Trúng) | 186.22 | 3.54 | Đạt | 1.2802 | Không | `vietnam_iso_legal_framework.md` (`f8566e1265b759b608e1`) |

---

## 5. Kế hoạch Đề xuất Vệ sinh & Bổ sung Tài liệu cho TỪNG KHO (7/7 Kho)

> **Lưu ý nguyên tắc Read-Only:** Các bước dưới đây là **đề xuất vận hành** sau khi kiểm toán; hệ thống **chưa** thực thi thay đổi nào lên `data/iso_agent.db`. Mục tiêu kỹ thuật là đưa `SK-17 rag_health` từ **`21/25` → `24/25`** (sau khi đồng nhất `1024d` cho `98` chunks lệch chiều) và lên **`25/25`** (sau khi kéo 2 kho `THIN_<10` lên `>= 10` chunks).

### Lộ trình lệnh ưu tiên đề xuất (sau khi người dùng xác nhận)
1. **Bước 1 — Đồng nhất `98` chunks `3072d` → `1024d` (`+3` điểm `SK-17 rag_health` → `24/25`):**  
   Chạy kiểm thử trước: `uv run python scripts/reindex_embeddings.py --dry-run`  
   Sau đó thực thi với bản sao lưu WAL-safe: `uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup`
2. **Bước 2 — Vệ sinh chọn lọc `5` chunks ngắn `< 60` ký tự ở `kb_iso_standards`:**  
   Kiểm thử trước: `uv run python scripts/reindex_embeddings.py --clean-short --min-chars 60 --dry-run` *(tránh dùng `--min-chars 150` mặc định nếu chưa kiểm tra ảnh hưởng lên các kho chuyên đề)*.
3. **Bước 3 — Bổ sung tài liệu chuẩn TCVN 6909:2001 (Unicode NFC) cho các kho mỏng (`+1` điểm `SK-17 rag_health` → `25/25`):**  
   Nạp qua `uv run python scripts/import_curated_kb.py "<file_hoac_link_gdoc>" --save-copy` (hoặc `/import`).

### Chi tiết hành động cho từng kho (7/7 kho)

1. **`kb_iso_standards` (`1664` chunks | `13` tệp | `OK`)**
   - **Reindex `1024d`:** **CÓ** — cần reindex **`76` chunks** từ tệp `02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/01_Tieu_Chuan_ISO_Goc/TC_VietGAP_TCVN_11892-1_2026_Tieu_Chuan_Quoc_Gia_Thuc_Hanh_Nong_Nghiep_Tot.pdf` (đang ở `3072d`, `gemini:gemini-embedding-001`) về `1024d` (`ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **CÓ (nhẹ, có chọn lọc)** — xử lý `5` chunks `< 60` ký tự chỉ chứa marker trang/tiêu đề phụ lục (`7446865c197627d116be`, `706d9c13b5791aa3fa8c`, `a6de2ce1db56cbbc9c98`, `6deb58805f84be057090`, `bd150160f924c0a3b681`). Riêng `1d131a3e52cf8f66f508` (`len = 636`, `dot_runs = 1`) là nội dung danh mục kiểm tra D.1 có nghĩa, **không** cần xóa tự động. Không có trùng hash, footer hay TOC nghiêm ngặt.
   - **Bổ sung tài liệu:** Kho đã rất dày (`91.48%` toàn DB). Chỉ cần bổ sung định hướng nếu cần: bản cập nhật **Climate Action Changes Amd 1:2024** (điều khoản `4.1` và `4.2` của ISO 9001/14001/45001/22000/27001) hoặc tài liệu áp dụng ISO 50001 / IATF 16949 còn thiếu.

2. **`kb_productivity_tools` (`15` chunks | `2` tệp | `OK`)**
   - **Reindex `1024d`:** **KHÔNG** (`100%` đã ở `1024d` `ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Kho mới có `15` chunks / `2` tệp (dưới mốc dày `50`), khiến truy vấn `Q05` có điểm thấp nhất nhóm thử nghiệm (`0.8267`) và rơi vào đoạn tổng hợp chung (`ceab9d90b3394cc4571c`). Cần bổ sung tài liệu chuyên sâu tách riêng theo chủ đề: **TPM & công thức/phân tích OEE (6 tổn thất lớn)**, **MFCA (ISO 14051)**, **Six Sigma (DMAIC)**, **FMEA theo AIAG-VDA (chỉ số ưu tiên hành động AP)**, **7 QC Tools (Biểu đồ Pareto 80/20, Ishikawa, SPC)** và **Lean / 7 lãng phí (TIMWOOD) & VSM**.

3. **`kb_conformity_regulations` (`54` chunks | `5` tệp | `OK`)**
   - **Reindex `1024d`:** **CÓ** — cần reindex **`22` chunks** từ tệp `curated_WEB-1F74821A.md` (đang ở `3072d`, `gemini:gemini-embedding-001`) về `1024d` (`ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Kho đã đạt mốc dày `54` chunks (`>= 50`). Để tăng độ bao phủ thực hành, nên bổ sung tài liệu về **nhãn hàng hóa bắt buộc & nhãn phụ (Nghị định 43/2017/NĐ-CP & 111/2021/NĐ-CP)**, **điều kiện kinh doanh dịch vụ đánh giá sự phù hợp (Nghị định 107/2016/NĐ-CP)** và bảng đối chiếu **TCVN / TCCS / QCVN**.

4. **`kb_training_audit` (`9` chunks | `3` tệp | `THIN_<10`)** *(Ưu tiên cao để kéo thoát `THIN_<10`)*
   - **Reindex `1024d`:** **KHÔNG** (`100%` đã ở `1024d` `ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Cần nạp thêm tối thiểu **`1+` chunk** để thoát cảnh báo `SK-17 sparse_rag_buckets` và khuyến nghị nâng lên **`>= 50` chunks**. Tập trung bổ sung:
     - Hướng dẫn lập **chương trình, kế hoạch & thực hiện đánh giá nội bộ theo TCVN ISO 19011:2018**;
     - Phương pháp viết **báo cáo sự không phù hợp (NCR)**, phân tích nguyên nhân gốc rễ (**5-Why, xương cá**) và hành động khắc phục;
     - **Tiêu chí đánh giá năng lực chuyên gia đánh giá nội bộ & tính ngày công đánh giá**;
     - **Quy trình đào tạo nhận thức & đánh giá hiệu lực đào tạo (điều khoản 7.2)** kèm ngân hàng câu hỏi kiểm tra và checklist đánh giá mẫu.

5. **`kb_doc_control_and_ims` (`29` chunks | `3` tệp | `OK`)**
   - **Reindex `1024d`:** **KHÔNG** (`100%` đã ở `1024d` `ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Tuy đã `OK` (`29` chunks) nhưng vẫn dưới mốc `50` chunks. Nên bổ sung tài liệu chuẩn hóa về: **ma trận tích hợp HLS / Annex SL (ISO 9001 + 14001 + 45001)**, **quy trình kiểm soát thông tin dạng văn bản (điều khoản 7.5)** và mã hóa tài liệu, **danh mục tài liệu nội bộ/bên ngoài & ma trận phân quyền hồ sơ**, và **quy trình xem xét của lãnh đạo (điều khoản 9.3)** cho hệ thống tích hợp IMS.

6. **`kb_formatting_tcvn6909` (`2` chunks | `1` tệp | `THIN_<10`)** *(Ưu tiên cao nhất để kéo thoát `THIN_<10`)*
   - **Reindex `1024d`:** **KHÔNG** (`100%` đã ở `1024d` `ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Kho mỏng nhất hệ thống (chỉ `2` chunks / `1` tệp, khiến `Q09` bị giới hạn ở `2` hits). Cần nạp thêm tối thiểu **`8+` chunks** (khuyến nghị **`15–50` chunks**) về:
     - **Chuẩn bộ mã ký tự tiếng Việt Unicode dựng sẵn NFC theo TCVN 6909:2001** và bảng xử lý lỗi tổ hợp dấu (NFD/TCVN3/VNI);
     - **Thể thức & kỹ thuật trình bày văn bản hành chính theo Nghị định 30/2020/NĐ-CP** (khổ A4, căn lề, phông chữ, đánh số trang, phụ lục);
     - **Quy tắc trình bày tiêu chuẩn, đánh số điều mục (`A./I./1./a.`), `Page Break` / `Landscape Section Break`, bảng biểu, banner Header/Footer** và viện dẫn quy phạm TCVN.

7. **`kb_vietnam_laws` (`46` chunks | `5` tệp | `OK`)**
   - **Reindex `1024d`:** **KHÔNG** (`100%` đã ở `1024d` `ollama:bge-m3`).
   - **Lọc nhiễu/trùng/TOC/ngắn:** **KHÔNG** (`0` chunk nhiễu).
   - **Bổ sung tài liệu:** Chỉ thiếu **`4` chunks** để đạt mốc dày `50` chunks. Nên bổ sung các văn bản pháp luật cốt lõi phục vụ nghĩa vụ tuân thủ (điều khoản `6.1.3`):
     - **Luật An toàn, vệ sinh lao động 84/2015/QH13 & Nghị định 44/2016/NĐ-CP** (huấn luyện ATVSLĐ, hồ sơ đánh giá rủi ro, quan trắc môi trường lao động);
     - **Nghị định 08/2022/NĐ-CP** hướng dẫn Luật BVMT `72/2020/QH14` (báo cáo công tác BVMT định kỳ);
     - **Nghị định 13/2023/NĐ-CP** (bảo vệ dữ liệu cá nhân cho doanh nghiệp áp dụng ISO 27001);
     - **Luật Chất lượng sản phẩm, hàng hóa 05/2007/QH12 & Nghị định 132/2008/NĐ-CP** cùng **Nghị định 15/2018/NĐ-CP** (an toàn thực phẩm & tự công bố sản phẩm).
