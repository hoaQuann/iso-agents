# Kịch Bản (Script / Prompt) Hướng Dẫn AI Khác Chuẩn Hóa & Nạp Kho Tri Thức RAG

Tài liệu này gồm **2 kịch bản sẵn dùng (copy-paste)**:
1. **Kịch bản 1 — Giao cho AI Web (ChatGPT, Gemini, Claude, NotebookLM):** Đọc tài liệu thô (PDF scan, Word, Google Docs, Luật, slide, ảnh chụp...) và xuất ra **1 file `.md` (hoặc Google Doc) chuẩn RAG 100%** khớp chính xác hệ thống `iso-agent-platform`.
2. **Kịch bản 2 — Giao cho Coding AI Agent khác (Claude Code, Cursor, Codex, CLI Agent):** Tự động kiểm tra chất lượng và nạp thẳng file `.md` / `.docx` / **link Google Docs** vào đúng 1 trong 7 kho của `data/iso_agent.db` bằng `scripts/import_curated_kb.py`.

---

## Bảng 7 `bucket_id` Hợp Lệ Của Hệ Thống

| `bucket_id` (Dùng chính xác chuỗi này) | Thư mục lưu bản sao | Nội dung thuộc kho |
| :--- | :--- | :--- |
| `kb_iso_standards` | `knowledge_base/01_iso_standards` | Tiêu chuẩn ISO/HACCP gốc & hướng dẫn điều khoản (ISO 9001, 14001, 45001, 22000, 13485, 17025, 27001, 50001, IATF 16949, HACCP...) |
| `kb_productivity_tools` | `knowledge_base/02_productivity_tools` | Công cụ NSCL: 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, tiêu chí chấm điểm |
| `kb_conformity_regulations` | `knowledge_base/03_conformity_regulations` | Hợp chuẩn (TCVN), Hợp quy (QCVN), phương thức đánh giá PT1–PT8, dấu CR/CS, hồ sơ công bố |
| `kb_training_audit` | `knowledge_base/04_training_audit` | Đào tạo nhận thức, đánh giá viên nội bộ ISO 19011:2018, ngân hàng câu hỏi, checklist đánh giá |
| `kb_doc_control_and_ims` | `knowledge_base/05_doc_control_and_ims` | Tích hợp hệ thống IMS / HLS (Annex SL), ma trận Gộp–Lược bỏ–Giữ riêng, quy tắc đặt mã hiệu & kiểm soát tài liệu |
| `kb_formatting_tcvn6909` | `knowledge_base/06_formatting_tcvn6909` | Chuẩn trình bày & bộ mã tiếng Việt TCVN 6909:2001, lề A4, đề mục `A./I./1./a.`, Banner Header/Footer, Landscape |
| `kb_vietnam_laws` | `knowledge_base/07_vietnam_laws` | Văn bản pháp luật VN: Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-BKHCN`, `TT-BTNMT`, `TT-BLĐTBXH`, `NĐ 30/2020`, `Luật 72/2020`, `NĐ 08/2022`...) |

---

## Kịch Bản 1 — Copy-Paste Cho AI Web (ChatGPT / Gemini / Claude / NotebookLM)

*(Dán đoạn prompt dưới đây kèm file PDF/Word/ảnh/nội dung Google Doc của bạn. AI sẽ xuất ra 1 file Markdown chuẩn để lưu thành `.md` hoặc dán vào Google Docs.)*

```text
Bạn là Chuyên gia Biên soạn Tri thức RAG (Knowledge Engineer) cho hệ thống ISO Agent Platform (tiếng Việt).
Nhiệm vụ của bạn là đọc toàn bộ tài liệu tôi cung cấp và chuyển đổi thành **01 tài liệu Markdown chuẩn hóa, sạch, tối ưu cho truy xuất Hybrid Search (BM25 + Vector Embedding)**.

### QUY TẮC BẮT BUỘC (KHÔNG ĐƯỢC VI PHẠM)

1. **Mở đầu bằng khối YAML Frontmatter chuẩn** (nằm trong cặp `---`):
   - `target_bucket`: CHỈ chọn ĐÚNG 1 trong 7 giá trị sau:
     - `kb_iso_standards` (Tiêu chuẩn ISO, HACCP, điều khoản gốc)
     - `kb_productivity_tools` (5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools)
     - `kb_conformity_regulations` (Hợp chuẩn TCVN, Hợp quy QCVN, phương thức PT1-PT8, CR/CS)
     - `kb_training_audit` (Đào tạo nhận thức, đánh giá nội bộ ISO 19011, checklist, câu hỏi thi)
     - `kb_doc_control_and_ims` (Tích hợp IMS, HLS/Annex SL, quy tắc mã hiệu, kiểm soát tài liệu/hồ sơ)
     - `kb_formatting_tcvn6909` (Trình bày văn bản, TCVN 6909:2001, lề, font, banner)
     - `kb_vietnam_laws` (Luật, Nghị định NĐ-CP, Thông tư TT-... của Việt Nam)
   - `source_title`: Tên đầy đủ tiếng Việt của tài liệu.
   - `doc_code`: Mã ngắn không dấu, không khoảng trắng (VD: `TC_ISO_9001_2015`, `LUAT_72_2020_QH14`, `ND_08_2022_ND_CP`, `PP_5S_KAIZEN`).
   - `standard_codes`: Danh sách mã tiêu chuẩn/văn bản liên quan (VD: `["ISO 9001:2015", "TCVN ISO 9001:2015"]`).
   - `legal_doc_no`: Số hiệu văn bản pháp luật (nếu là luật/nghị định/thông tư, ngược lại để `""`).
   - `legal_domain`: Một trong `environmental | ohs_safety | food_safety | conformity | document_admin | general`.
   - `effective_status`: `in_force` (còn hiệu lực) hoặc `amended` (đã sửa đổi bổ sung).
   - `effective_date`: Ngày hiệu lực dạng `YYYY-MM-DD` (nếu có).
   - `keywords`: 8–15 từ khóa tìm kiếm quan trọng (gồm cả viết tắt & từ đồng nghĩa thực tế).
   - `summary`: Tóm tắt 2–3 câu về phạm vi và giá trị sử dụng của tài liệu.

2. **Tối ưu cấu trúc chia đoạn (Chunking 600–1.100 ký tự/mục):**
   - Hệ thống cắt tri thức tự động theo ranh giới tiêu đề `#`, `##`, `###` (ngưỡng tối đa **1.200 ký tự/chunk**).
   - **Mỗi mục `##` hoặc `###` PHẢI tự đủ ngữ cảnh** khi đọc riêng lẻ:
     - Ghi rõ tên tiêu chuẩn/luật + số điều khoản ngay trong tiêu đề.
       - ✅ ĐÚNG: `### ISO 9001:2015 — Điều khoản 7.5.3: Kiểm soát thông tin dạng văn bản`
       - ❌ SAI: `### 7.5.3 Kiểm soát` (khi tách chunk riêng sẽ mất ngữ cảnh là của tiêu chuẩn nào!).
     - Nếu 1 Điều luật hoặc Điều khoản dài > 1.100 ký tự, hãy chia nhỏ thành nhiều `###` con (VD: `Khoản 1–3`, `Khoản 4–6`), KHÔNG để 1 khối dài 3.000–5.000 ký tự.
     - Cuối mỗi mục `###`, thêm đúng 1 dòng:
       `**Từ khóa tra cứu:** <4–7 cụm từ người dùng hay hỏi bằng tiếng Việt tự nhiên>`
       (Ví dụ: `**Từ khóa tra cứu:** lưu trữ hồ sơ, kiểm soát tài liệu, phân phối văn bản, ISO 9001 7.5.3, bảo mật hồ sơ`).

3. **Bảo toàn 100% độ chính xác — KHÔNG tóm tắt mất ý:**
   - Giữ nguyên toàn bộ **yêu cầu "phải" (shall)**, số liệu, định mức, thời hạn, mức phạt, công thức, mã điều khoản, viện dẫn chéo.
   - Tuyệt đối **không tự bịa** số điều khoản, số hiệu văn bản hay ngày hiệu lực nếu tài liệu gốc không có (nếu trang bị mờ/thiếu chữ, ghi `[KHÔNG ĐỌC RÕ TRONG BẢN GỐC]`).
   - Bỏ qua rác OCR: số trang, header/footer lặp lại, mục lục chấm chấm `.....`, watermark.

4. **Bảng biểu & Tiếng Việt chuẩn:**
   - Mọi bảng biểu phải chuyển thành **GitHub-Flavored Markdown Table** sạch (`| Cột 1 | Cột 2 |`). Không để dòng trống giữa các hàng trong bảng. Nếu trong ô có dấu `|`, escape thành `\|`.
   - Tiếng Việt dùng **Unicode dựng sẵn chuẩn TCVN 6909:2001 (NFC)**, sửa lỗi dính chữ/ngắt dòng sai từ PDF.

5. **Khử dữ liệu mật / tên doanh nghiệp mẫu cũ:**
   - Nếu tài liệu có tên khách hàng thật, MST, SĐT, email cá nhân không thuộc quy định công khai -> thay bằng `[TÊN DOANH NGHIỆP]`, `[MST]`.

6. **Đầu ra:**
   - Trả về **duy nhất 01 khối code Markdown** (hoặc nội dung sạch để tôi lưu thẳng thành file `.md` / dán vào Google Docs), không thêm lời bình rườm rà ở đầu/cuối.
   - Nếu tài liệu gốc quá dài không xuất hết trong 1 lượt, hãy xuất trọn vẹn từng phần theo đúng thứ tự Chương/Điều, dừng tại ranh giới `##` sạch và báo `--- HẾT PHẦN X (hãy nhắn "Tiếp tục" để tôi xuất từ Điều/Mục Y) ---`.

### MẪU ĐẦU RA CHUẨN (THAM KHẢO NHANH)

---
target_bucket: kb_vietnam_laws
source_title: "Thông tư 28/2012/TT-BKHCN quy định về công bố hợp chuẩn, công bố hợp quy và phương thức đánh giá sự phù hợp"
doc_code: "TT_28_2012_TT_BKHCN"
standard_codes: ["TT 28/2012/TT-BKHCN", "TT 02/2017/TT-BKHCN"]
legal_doc_no: "28/2012/TT-BKHCN"
legal_domain: "conformity"
effective_status: "amended"
effective_date: "2013-01-27"
keywords: ["công bố hợp chuẩn", "công bố hợp quy", "phương thức đánh giá", "PT1", "PT5", "PT7", "dấu CR", "dấu CS"]
summary: "Quy định nguyên tắc, hồ sơ, trình tự công bố hợp chuẩn/hợp quy và 8 phương thức đánh giá sự phù hợp (PT1–PT8) tại Việt Nam."
---

# Thông tư 28/2012/TT-BKHCN — Công bố hợp chuẩn, hợp quy

## Chương I. Quy định chung

### TT 28/2012/TT-BKHCN — Điều 5: Các phương thức đánh giá sự phù hợp (PT1–PT8)
| Mã PT | Tên phương thức | Hoạt động chính | Phạm vi áp dụng điển hình |
| --- | --- | --- | --- |
| PT1 | Thử nghiệm mẫu điển hình | Lấy mẫu và thử nghiệm tại phòng thử nghiệm | Sản phẩm sản xuất ổn định |
| PT5 | Thử nghiệm mẫu điển hình và đánh giá quá trình sản xuất | Thử nghiệm mẫu + đánh giá nhà máy + giám sát định kỳ | Sản xuất hàng loạt (hiệu lực thường 3 năm) |
| PT7 | Thử nghiệm, đánh giá lô sản phẩm, hàng hóa | Lấy mẫu thống kê và thử nghiệm theo từng lô | Hàng nhập khẩu hoặc sản xuất theo lô |

**Từ khóa tra cứu:** phương thức 5, PT5, phương thức 7, PT7, chứng nhận hợp quy lô hàng, TT 28/2012/TT-BKHCN.
```

---

## Kịch Bản 2 — Copy-Paste Cho Coding AI Agent Khác (Nạp Thẳng Vào Hệ Thống)

*(Dùng khi bạn muốn giao 1 AI Agent có terminal đọc file `.md`, `.docx`, thư mục hoặc **link Google Docs** rồi tự nạp thẳng vào `iso-agent-platform`.)*

```text
Hãy nạp tài liệu tri thức sau vào hệ thống RAG của dự án `iso-agent-platform` tại:
`C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform`

Nguồn tài liệu cần nạp:
- <DÁN ĐƯỜNG DẪN FILE .MD / .DOCX / THƯ MỤC HOẶC LINK GOOGLE DOCS TẠI ĐÂY>
- Kho đích mong muốn (bỏ qua nếu file đã có `target_bucket` trong YAML Frontmatter): <AUTO hoặc 1 trong 7 bucket_id>

### Quy trình bắt buộc:
1. KHÔNG xóa bảng `rag_chunks` hay chạy `ingest_all_knowledge_buckets(clear_existing=True)` (sẽ làm mất dữ liệu các tài liệu khác đã nạp).
2. Kiểm tra file có YAML Frontmatter (`target_bucket`, `source_title`, `doc_code`, `keywords`, `summary`), tiêu đề `#`/`##`/`###` tự đủ ngữ cảnh (~600–1.100 ký tự/mục) và tiếng Việt Unicode dựng sẵn TCVN 6909:2001 (NFC) chưa. Nếu nguồn là tài liệu thô chưa có cấu trúc, hãy chuẩn hóa sang 1 file `.md` sạch trước (lưu vào thư mục tạm hoặc `knowledge_base/<bucket>/`).
3. Chạy kiểm tra trước (KHÔNG ghi DB):
   ```powershell
   uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "<NGUON>" --dry-run
   ```
   (Nếu là thư mục nhiều file, thêm `--recursive`. Nếu muốn ép kho, thêm `--bucket <bucket_id>`.)
4. Nếu kết quả `--dry-run` ổn (0 lỗi, độ dài trung bình chunk khoảng 500–1.200 ký tự, đúng `bucket_id`), chạy nạp thật và lưu kèm bản sao `.md` vào `knowledge_base/`:
   ```powershell
   uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "<NGUON>" --save-copy --stats
   ```
   *(Lưu ý v0.3.0: hệ thống tự chạy bộ lọc nhiễu `filter_noisy_rag_chunks()` để bỏ mục lục chấm bi `.....`, phân cách `---`, footer PDF ngắn `< 150` ký tự và chunk trùng hash. Nếu Ollama đang tắt lúc nạp, chunk sẽ tạm gắn `hash_fallback_256` — hãy chạy lệnh re-index `bge-m3` bên dưới ngay sau khi nạp. Nếu muốn nạp qua API đang chạy thì thêm `--api http://localhost:8000`.)*
5. Nếu nạp lúc Ollama đang tắt (chế độ Local Hybrid), đồng bộ vector `ollama:bge-m3` cho các chunk mới:
   ```powershell
   uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup
   ```
6. Báo cáo lại ngắn gọn: tên file đã nạp, `bucket_id`, số chunk mới thêm (và số chunk nhiễu đã lọc nếu có), đường dẫn bản sao `.md`, trạng thái `embedding_model`, và bảng thống kê tổng số chunk sau khi nạp.
```

---

## Lệnh Chạy Nhanh Dành Cho Bạn (PowerShell)

```powershell
# Xem nhanh thống kê 7 kho hiện tại
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py --stats

# Kiểm thử trước 1 file Markdown (.md) hoặc Word (.docx)
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "C:\Users\hoang\Downloads\ten_file.md" --dry-run

# Nạp thật file .md / .docx + lưu bản sao vào knowledge_base/
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "C:\Users\hoang\Downloads\ten_file.md" --save-copy

# Nạp trực tiếp từ link Google Docs (đã share Service Account HOẶC mở công khai "Ai có link đều xem được")
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "https://docs.google.com/document/d/ID_CUA_BAN/edit" --save-copy

# Nạp nguyên 1 thư mục nhiều file .md và .docx
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/import_curated_kb.py "C:\Users\hoang\Downloads\Kho_Tri_Thuc_Moi" --recursive --save-copy

# Re-index vector bge-m3 (tự bật Ollama tạm rồi tự tắt, có backup DB)
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup

# Kiểm chứng chất lượng RAG & SK-17 sau khi nạp tri thức lớn
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python evals/rag_eval.py --min-hit5 0.85
uv --directory "C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform" run python scripts/run_coherence_review.py --skip-rag-eval
```

> **Mẹo nhanh qua Telegram (v0.3.0):** Nếu đã bật Telegram Bot Gateway (`ENABLE_GATEWAY=true`), bạn có thể gửi thẳng file `.md` / `.docx` kèm caption `/import` hoặc gửi lệnh `/import <link Google Docs>` để nạp nhanh vào 7 kho RAG. Chi tiết toàn bộ 7 kho, bộ lọc nhiễu, OCR PDF scan chịu lỗi và công cụ Agent xem tại [AGENT_TOOLS_AND_OPERATIONS_GUIDE.md](AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).
