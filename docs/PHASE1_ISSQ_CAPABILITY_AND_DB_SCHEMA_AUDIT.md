# Pha 1: Báo cáo Khảo sát Bảng Hồ sơ Năng lực Viện ISSQ & Đối chiếu Schema 42 Bảng DB Hiện tại

**Ngày khảo sát:** 2026-12-28  
**Nhánh làm việc:** `feat/integrate-sales-and-rbac`  
**Phạm vi:** Đọc cấu trúc thực tế toàn bộ các sheet trong *Bảng hồ sơ năng lực của Viện ISSQ - Dự án* (`1WOb6-aKx5ja-A797g01IW6b6oHIj3uMvTvbQSNejCeA`), kiểm kê 42 bảng logic hiện có trong `data/iso_agent.db`, và thiết kế ánh xạ dữ liệu cho 4 trụ cột Enterprise ISO CRM + Granular RBAC fail-closed.

---

## 1. Trạng thái truy cập & Tổng quan Bảng Hồ sơ Năng lực Viện ISSQ

- **Google Spreadsheet ID:** `1WOb6-aKx5ja-A797g01IW6b6oHIj3uMvTvbQSNejCeA`
- **Trạng thái truy cập:** **ACCESSIBLE (Read-Only)** qua HTTPS XLSX export (`https://docs.google.com/spreadsheets/d/1WOb6-aKx5ja-A797g01IW6b6oHIj3uMvTvbQSNejCeA/export?format=xlsx`), kiểm tra bằng `openpyxl` trên bản tải tạm trong thư mục scratch (đã xóa ngay sau khi phân tích, không ghi nhận/in thông tin nhạy cảm).
- **Tổng số sheet thực tế:** **21 sheet** (20 sheet nghiệp vụ lõi + 1 sheet phụ trợ trùng lặp `Trang tính25`, bản sao làm việc của `TN.2989`).
- **Quy mô dữ liệu cốt lõi:**
  - `Năng lực tổng hợp`: **1,417 dòng năng lực** (trên tổng 1,418 dòng khác rỗng gồm 1 dòng tiêu đề), phủ **14 số giấy chứng nhận** và **5 phân nhóm hoạt động đang kích hoạt** (`CNSP`: 1,248; `TNTB`: 129; `KĐKT`: 19; `CNHT`: 13; `GĐHH`: 8).
  - `VB đi kèm`: **80 dòng liên kết văn bản pháp lý / giấy chứng nhận** (trên 81 dòng khác rỗng), phủ **17 mã chứng nhận/quyết định/thông báo** (`Giấy chứng nhận`: 25 dòng, `Quyết định`: 45 dòng, `Thông báo`: 10 dòng).
  - **37 liên kết URL duy nhất (embedded hyperlinks)** đính kèm trong các ô bảng tính (bản scan PDF SharePoint của giấy chứng nhận và văn bản quy phạm pháp luật trên `thuvienphapluat.vn`, `most.gov.vn`).

### 1.1 Kiểm kê chi tiết 21 Sheet trong Bảng Hồ sơ Năng lực Viện ISSQ

| STT | Tên Sheet | Dòng khác rỗng | Cấu trúc cột / Vai trò nghiệp vụ |
| :-: | :--- | :---: | :--- |
| 1 | `Mã nhóm năng lực` | 7 | Bảng từ điển 6 nhóm năng lực: `Mã nhóm năng lực`, `Nhóm năng lực` (`CN`, `GĐ`, `KĐ`, `TN`, `ĐT`, `HG`) |
| 2 | `Tên năng lực` | 12 | Bố cục 2 khối ngang ánh xạ 6 nhóm sang 11 `Mã tên năng lực` (`CNHT`, `CNSP`, `GĐHH`, `GĐQT`, `KĐKT`, `KĐMT`, `TNTB`, `ĐTCG`, `ĐTDN`, `HGTB`, `HGPL`) |
| 3 | `Năng lực tổng hợp` | 1,418 | Bảng tổng hợp 5 cột: `Số giấy chứng nhận năng lực`, `Mã tên năng lực`, `Tên năng lực cụ thể`, `Phép thử`, `Tên tiêu chuẩn/ quy chuẩn kỹ thuật` |
| 4 | `DS nhanh cần tìm năng lực` | 1,557 | Giao diện lọc nhanh theo `Năng lực cần tìm` (`Số giấy chứng nhận`, `Mã tên năng lực`, `Tên năng lực cụ thể`, `Phép thử`, `Tiêu chuẩn/QCVN`) |
| 5 | `Trang tính22` | 2 | Công thức Google Sheets `QUERY('Năng lực tổng hợp'!A2:E; ...)` phục vụ tra cứu cho `DS nhanh cần tìm năng lực` |
| 6 | `VB đi kèm` | 81 | 8 cột: `Số giấy chứng nhận năng lực`, `Loại văn bản`, `Ngày ký (Ngày bắt đầu có hiệu lực)`, `Thời gian hiệu lực (năm)`, `Ngày kết thúc hiệu lực`, `Số đăng ký`, `Các văn bản đi kèm`, `Ngày ký` |
| 7 | `CN.1026` | 636 | Chi tiết chứng nhận `1026/TĐC-HCHQ` (5 cột chuẩn như `Năng lực tổng hợp` + hyperlink PDF SharePoint) |
| 8 | `CN.1999` | 10 | Chi tiết chứng nhận `1999/TĐC-HCHQ` (5 cột chuẩn) |
| 9 | `GĐ.3623` | 9 | Chi tiết năng lực giám định `3623/...` (5 cột chuẩn) |
| 10 | `TN.2576` | 120 | Chi tiết năng lực thử nghiệm `2576/...` (5 cột chuẩn) |
| 11 | `KĐ.1238` | 20 | Chi tiết năng lực kiểm định `1238/...` (5 cột chuẩn) |
| 12 | `CN.1461` | 20 | Chi tiết chứng nhận `1461/...` (5 cột chuẩn) |
| 13 | `CN.1290` | 304 | Chi tiết chứng nhận `1290/...` (5 cột chuẩn) |
| 14 | `CN.155` | 171 | Chi tiết chứng nhận `155/...` (5 cột chuẩn) |
| 15 | `CN.963` | 43 | Chi tiết chứng nhận `963/...` (5 cột chuẩn) |
| 16 | `CNPH.45` | 65 | Chi tiết chứng nhận hợp chuẩn/hợp quy `45/...` (5 cột chuẩn) |
| 17 | `CN.126` | 7 | Chi tiết chứng nhận `126/...` (5 cột chuẩn) |
| 18 | `CN.34` | 7 | Chi tiết chứng nhận `34/GCN-TCTS-KHCN&HTQT` (5 cột chuẩn) |
| 19 | `CN.39` | 8 | Chi tiết chứng nhận `39/QĐ-CN-TTPC` (5 cột chuẩn) |
| 20 | `TN.2989` | 11 | Chi tiết năng lực thử nghiệm `2989/TĐC-HCHQ` (5 cột chuẩn) |
| 21 | `Trang tính25` | 11 | Sheet phụ trợ trùng lặp với `TN.2989` (10 dòng phạm vi thử nghiệm) |

### 1.2 Các điểm dị biệt dữ liệu cần chuẩn hóa khi đưa vào DB

1. **Chênh lệch mã chứng nhận giữa các sheet:** `34/GCN-TCTS-KHCN&HTQT` (trong `Năng lực tổng hợp` / `CN.34`) tương ứng với `34/QĐ-TCTS-KHCN&HTQT` (trong `VB đi kèm`). Cần trường `cert_number` chuẩn hóa kèm liên kết khóa ngoại `cert_id` và bảng tham chiếu `capability_certificate_legal_refs`.
2. **Chứng nhận chỉ có ở `VB đi kèm`:** 3 văn bản (`1726/QĐ-TĐC`, `2347/QĐ-BKHCN`, `2944/TB-SCT`) xuất hiện ở `VB đi kèm` nhưng không có dòng phạm vi trong `Năng lực tổng hợp`. Bảng `capability_certificates` phải độc lập với `capability_scopes` (`cert_id` có thể tồn tại trước khi có `capability_scopes`).
3. **Trạng thái hiệu lực hỗn hợp:** Có chứng nhận ghi thời hạn `VĨNH VIỄN` (`2944/TB-SCT` -> `is_perpetual=1`), chứng nhận còn hạn (`1026/TĐC-HCHQ`, `1999/TĐC-HCHQ` đến `2027-04-24`; `39/QĐ-CN-TTPC` đến `2027-03-14`), và chứng nhận đã hết hạn giai đoạn `2023–2026`. Bảng `capability_certificates` phải có đầy đủ `signed_date`, `validity_years`, `is_perpetual`, `expiry_date`, `validity_status`.
4. **Dữ liệu không chỉ giới hạn ở Viện ISSQ:** Giai đoạn Enterprise CRM cần quản lý đa tổ chức với 4 tổ chức ưu tiên (`ISOCERT`, `ISSQ` / `Viện ISSQ`, `QUACERT`, `TQC`) và cấu trúc mở rộng cho các phòng lab/đối tác mới thông qua `provider_organizations`.

---

## 2. Kiểm kê Schema 42 Bảng Logic Hiện tại (`data/iso_agent.db`)

Kiểm tra trực tiếp (read-only) trên `data/iso_agent.db` cho thấy có **58 đối tượng bảng trong `sqlite_master`**, trong đó loại trừ `sqlite_stat1` và 15 bảng shadow nội bộ của FTS5 (`*_data`, `*_idx`, `*_docsize`, `*_config`, `*_content`), hệ thống đang có đúng **42 bảng logic** (**39 bảng nền + 3 bảng ảo FTS5**):

| Nhóm miền nghiệp vụ | Số bảng | Danh sách bảng & Số dòng thực tế |
| :--- | :---: | :--- |
| **1. Hội thoại, Phiên & Trí nhớ dài hạn** | **7** | `conversations` (7), `conversation_messages` (108), `conversation_messages_fts` [FTS5] (108), `session_summaries` (21), `client_long_term_memory` (7), `chat_artifacts` (8), `gateway_kv_state` (8) |
| **2. Luồng Delivery, Biểu mẫu & Template** | **4** | `client_projects` (6), `generated_documents` (437), `operational_forms` (150), `template_slot_maps` (76) |
| **3. RAG Phân vùng & Đồng bộ Drive** | **3** | `rag_chunks` (6,224), `rag_chunks_fts` [FTS5] (6,224), `drive_sync_registry` (37) |
| **4. Nghiên cứu tự động & Web Crawl** | **4** | `knowledge_staging_buffer` (32), `research_question_queue` (27), `web_crawl_registry` (65), `web_source_approval_queue` (34) |
| **5. Python Tool Vault, Self-Evolving & SK-20** | **8** | `python_tool_vault` (10), `python_tool_versions` (10), `tool_failure_events` (0), `skill_failure_clusters` (2), `skill_metrics_snapshots` (505), `learning_audit_reports` (40), `code_improvement_proposals` (255), `cron_stage_checkpoints` (76) |
| **6. Xác thực & Phân quyền nền** | **1** | `platform_users` (4) |
| **7. Ma trận Pháp lý Multi-CTE (`001_add_legal_cte_matrix.sql`)** | **6** | `legal_documents` (15), `legal_document_relations` (11), `industry_sectors` (4), `legal_obligations` (11), `sector_obligation_map` (11), `obligation_iso_clause_map` (21) |
| **8. Miền Sales & HS FTS5 (`002_add_sales_domain_and_rbac.sql`)** | **9** | `sales_companies` (11), `sales_sessions` (34), `sales_discount_approvals` (4), `sales_pricing_audit_log` (1), `sales_workflow_checkpoints` (34), `sales_agent_traces` (91), `sales_hs_catalog` (2,424), `sales_hs_catalog_fts` [FTS5] (2,424), `sales_rag_file_manifest` (1) |
| **Tổng cộng** | **42** | **39 bảng nền + 3 bảng ảo FTS5** |

---

## 3. Ánh xạ & Điểm giao thoa với 4 Trụ cột Enterprise ISO CRM (Migration 003)

Migration `003_enterprise_crm_4_pillars` bổ sung **15 bảng nền + 2 bảng ảo FTS5** (+ bảng theo dõi phiên bản `schema_migrations`), giữ nguyên 100% cấu trúc và dữ liệu của 42 bảng hiện có:

### Trụ cột 1: `crm_*` — Khách hàng, Nghiệp vụ & Cây thư mục 2 tầng + 4 thư mục con chuẩn
- **Bảng mới:** `crm_customers`, `crm_engagements`, `crm_folder_nodes`, `crm_folder_artifacts`.
- **Giao thoa với schema hiện tại:**
  - `crm_customers.sales_company_key` ↔ `sales_companies.company_key`; `crm_customers.industry_sector_code` ↔ `industry_sectors.sector_code`.
  - `crm_engagements.sales_session_id` ↔ `sales_sessions.session_id` (Luồng 6 Sales).
  - `crm_engagements.delivery_task_id` ↔ `client_projects.task_id` (Luồng 2 Delivery HITL #1–#3), liên kết tới `generated_documents` & `operational_forms` qua `crm_folder_artifacts(source_table, source_record_id)`.
  - Cây thư mục chuẩn hóa 2 tầng nghiệp vụ + tầng thư mục con chuẩn trên Drive `99_DU_AN_KHACH_HANG_DAU_RA` và local:
    - Tầng 1 (`tier_level=1`): `<Ma_DN>_<Ten_Viet_Tat>`
    - Tầng 2 (`tier_level=2`): `<Ma_Nghiep_Vu>_<Loai_Dich_Vu>`
    - Tầng 3 (`tier_level=3`): `01_Ho_So_Sales` (`SALES_DOCS`), `02_Tai_Lieu_Khach_Hang` (`CUSTOMER_DOCS`), `03_Du_Thao_Delivery` (`DELIVERY_DRAFTS`), `04_Ban_Ban_Giao` (`FINAL_HANDOVER`).

### Trụ cột 2: `knowledge_document_catalog` (+ `knowledge_document_catalog_fts`) — AI Knowledge Hub
- **Bảng mới:** `knowledge_document_catalog` + `knowledge_document_catalog_fts` (FTS5 `unicode61 remove_diacritics 2` + 3 trigger đồng bộ `_ai`, `_ad`, `_au`).
- **Giao thoa với schema hiện tại:**
  - Bổ sung lớp danh mục tài liệu có tóm tắt `summary_vi`, link Google Drive (`drive_file_id`, `drive_web_link`), trạng thái hiệu lực (`validity_status`), và phạm vi phân quyền (`publish_status`, `visibility_scope`) cho `rag_chunks` (6,224 chunks), `drive_sync_registry`, và `legal_documents` mà không thay đổi cấu trúc `rag_chunks` hiện tại.

### Trụ cột 3: `provider_organizations` & `capability_*` (+ `capability_scopes_fts`) — Năng lực Đa tổ chức
- **Bảng mới:** `provider_organizations`, `capability_groups`, `capability_subtypes`, `capability_certificates`, `capability_certificate_legal_refs`, `capability_scopes` + `capability_scopes_fts` (FTS5 `unicode61 remove_diacritics 2` + 3 trigger `_ai`, `_ad`, `_au`).
- **Ánh xạ trực tiếp từ 20 sheet ISSQ & khả năng mở rộng:**
  - `provider_organizations`: Khởi tạo 4 tổ chức ưu tiên (`ISOCERT`, `ISSQ`, `QUACERT`, `TQC` với `is_priority=1`) và mở rộng cho các phòng lab/đối tác khác (`TESTING_LAB`, `INSPECTION_BODY`, `CALIBRATION_BODY`, `PARTNER`).
  - `capability_groups` (6 nhóm `CN`, `GĐ`, `KĐ`, `TN`, `ĐT`, `HG`) & `capability_subtypes` (11 mã `CNHT`..`HGPL`).
  - `capability_certificates` & `capability_certificate_legal_refs`: Lưu toàn bộ dữ liệu sheet `VB đi kèm`, link PDF/Drive, `is_perpetual`, `expiry_date`, `validity_status`, và nối sang `legal_documents.doc_code` qua `linked_legal_doc_code`.
  - `capability_scopes`: Lưu các dòng `Năng lực tổng hợp` / `CN_*` / `CNPH_45` / `TN_*` / `GĐ_3623` / `KĐ_1238` cùng `standard_code_norm` và `hs_code_hint` (giao thoa `sales_hs_catalog.hs_code`).

### Trụ cột 4: `service_pricing_catalog` & `multi_org_quotes*` — Báo giá & So sánh Đa tổ chức
- **Bảng mới:** `service_pricing_catalog`, `multi_org_quotes`, `multi_org_quote_items`.
- **Giao thoa với schema hiện tại:**
  - Mở rộng `configs/sales_kb/pricing_catalog.yaml`, `sales_pricing_audit_log`, `sales_discount_approvals`, và cache tỷ giá VCB (`data/vcb_rate_cache.json` / `src/sales/exchange_rate.py`) sang mô hình đa tổ chức bao phủ đủ 4 nhóm hoạt động (`TESTING`, `CERTIFICATION`, `TRAINING`, `CONSULTING`).
  - Tách bạch giá vốn (`cost_price`, `annual_surveillance_cost`, `unit_cost_vnd`, `line_cost_vnd`, `total_cost_vnd`) với giá bán (`sell_price`, `unit_sell_vnd`, ...) và khóa trần chiết khấu `max_discount_pct` tại DB (`CHECK` constraints) lẫn tầng RBAC.

### Phân quyền Granular RBAC Fail-Closed (`rbac_resource_grants` + `src/core/enterprise_rbac.py`)
- **Bảng mới:** `rbac_resource_grants` (lưu ngoại lệ quyền theo tài nguyên `PRICING_COST`, `PRICING_COMMERCIAL`, `QUOTE`, `KNOWLEDGE_DOC`, `CAPABILITY_DOC`, `CRM_ENGAGEMENT`, hỗ trợ thời hạn `expires_at` và `max_discount_pct_override`).
- **Tích hợp `AuthPrincipal` & `UserPermissions` (`src/core/user_auth.py`):**
  - Đánh giá theo vị từ năng lực trực giao kết hợp `rbac_resource_grants`, mặc định **fail-closed** (`principal is None` bị từ chối).
  - `Admin`: toàn quyền xem/sửa giá vốn, giá bán, `max_discount_pct`, văn bản năng lực và quản lý `rbac_resource_grants`.
  - `Sales`: xem/so sánh giá bán và bị giới hạn bởi `min(item.max_discount_pct, user_cap)`, ẩn hoàn toàn mọi trường giá vốn (trừ khi có grant `PRICING_COST`), chỉ xem/tải văn bản năng lực đã phát hành (`PUBLISHED`).
  - `Chuyên gia` (`Expert`): ẩn toàn bộ thông tin giá thương mại & giá vốn (trừ khi có grant riêng), xem/tải và quản lý hồ sơ kỹ thuật & văn bản năng lực (`can_use_delivery`), chỉ truy cập hồ sơ CRM được phân công (`assigned_expert_id`), sở hữu (`owner_id`), hoặc được cấp grant.
