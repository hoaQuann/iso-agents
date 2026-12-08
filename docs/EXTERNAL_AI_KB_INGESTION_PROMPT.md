# Kịch Bản (Prompt) Tổng Hợp & Nạp Kho Tri Thức RAG (`iso-agent-platform`)

Tài liệu này gồm **3 phần sẵn dùng**:
1. **Hướng dẫn 4 bước cho người dùng không chuyên kỹ thuật (Non-Tech):** Không cần gõ lệnh — chỉ dùng trình duyệt Web (ChatGPT/Gemini/Claude/NotebookLM) + Notepad + Tab 3 Web UI (hoặc Telegram `/import`).
2. **Kịch bản 1 — Master Prompt v2 (Trích xuất chi tiết 100% không mất dữ liệu):** Copy-paste kèm từng tài liệu thô (PDF scan, Word, Excel, Slide, văn bản pháp luật, tiêu chuẩn ISO/TCVN/QCVN, quy trình nội bộ) để AI xuất ra **01 file `.md` chuẩn RAG** khớp hoàn toàn với bộ lọc nhiễu và phân mảnh của `iso-agent-platform`.
3. **Kịch bản 2 — Cho Coding AI Agent & Lệnh PowerShell:** Dành cho người dùng kỹ thuật muốn kiểm tra `--dry-run`, nạp hàng loạt qua CLI `scripts/import_curated_kb.py` và đồng bộ vector `bge-m3`.

---

## Cách Sử Dụng Nhanh Cho Người Không Chuyên Kỹ Thuật (4 Bước — Không Cần Gõ Lệnh)

1. **Bước 1 — Đính kèm tài liệu gốc vào AI Web:**
   Mở **ChatGPT, Gemini, Claude hoặc NotebookLM**, tải lên **1 tài liệu gốc** (PDF thường, PDF scan, Word `.docx`, Excel `.xlsx`, Slide `.pptx`, hoặc ảnh chụp rõ chữ).
2. **Bước 2 — Dán Master Prompt v2 & chạy đến hết tài liệu:**
   Copy toàn bộ khung **Master Prompt v2** ở **Kịch bản 1** bên dưới và dán gửi cho AI.
   - Nếu tài liệu dài và AI dừng lại với dòng `<!-- HẾT PHẦN X | Gõ "Tiếp tục" ... -->`, bạn chỉ cần nhắn **`Tiếp tục`** cho tới khi AI xuất xong mục **`TỔNG HỢP KIỂM TRA ĐỘ PHỦ`**.
3. **Bước 3 — Lưu thành file Markdown (`.md`) chuẩn UTF-8:**
   - Mở **Notepad** trên Windows (hoặc Google Docs).
   - Dán kết quả từ AI vào (nếu AI trả thành nhiều phần thì dán nối tiếp vào cùng **1 file duy nhất**, chỉ giữ khối `---` YAML ở đầu Phần 1).
   - Nhấn **`Ctrl + S`** → tại ô *Save as type* chọn **`All Files (*.*)`** → đặt tên tiếng Việt không dấu kết thúc bằng `.md` (ví dụ: `ND_08_2022_ND_CP.md`) → tại ô *Encoding* chọn **`UTF-8`** → bấm **Save**.
4. **Bước 4 — Nạp vào kho tri thức của hệ thống (chọn 1 trong 2 cách):**
   - **Cách A — Qua màn hình Web (Tab 3: `3. Drive, RAG & Vá Skill`):**
     Cuộn xuống mục **Nạp lẻ từng tệp vào 7 Kho Tri Thức RAG** → chọn đúng tên kho theo `target_bucket` ở đầu file → bấm chọn file `.md` vừa lưu → bấm **`Nạp vào kho RAG`**.
   - **Cách B — Qua Telegram Bot:**
     Gửi thẳng file `.md` cho bot Telegram của hệ thống kèm dòng ghi chú (caption) **`/import`** (bot sẽ tự đọc `target_bucket` trong file và nạp vào đúng kho).

---

## Bảng 7 `bucket_id` Hợp Lệ Của Hệ Thống

| `bucket_id` (Dùng chính xác chuỗi này) | Thư mục lưu bản sao | Nội dung thuộc kho |
| :--- | :--- | :--- |
| `kb_iso_standards` | `knowledge_base/01_iso_standards` | Tiêu chuẩn ISO/HACCP gốc & hướng dẫn điều khoản (ISO 9001, 14001, 45001, 22000, 13485, 17025, 27001, 50001, IATF 16949, HACCP...) |
| `kb_productivity_tools` | `knowledge_base/02_productivity_tools` | Công cụ NSCL: 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM, tiêu chí chấm điểm |
| `kb_conformity_regulations` | `knowledge_base/03_conformity_regulations` | Hợp chuẩn (TCVN), Hợp quy (QCVN), phương thức đánh giá PT1–PT8, dấu CR/CS, hồ sơ công bố |
| `kb_training_audit` | `knowledge_base/04_training_audit` | Đào tạo nhận thức, đánh giá viên nội bộ ISO 19011:2018, ngân hàng câu hỏi, checklist đánh giá |
| `kb_doc_control_and_ims` | `knowledge_base/05_doc_control_and_ims` | Tích hợp hệ thống IMS / HLS (Annex SL), ma trận Gộp–Lược bỏ–Giữ riêng, quy tắc đặt mã hiệu & kiểm soát tài liệu |
| `kb_formatting_tcvn6909` | `knowledge_base/06_formatting_tcvn6909` | Chuẩn trình bày & bộ mã tiếng Việt TCVN 6909:2001, thể thức NĐ 30/2020/NĐ-CP, lề A4, đề mục `A./I./1./a.`, Banner Header/Footer, Landscape |
| `kb_vietnam_laws` | `knowledge_base/07_vietnam_laws` | Văn bản pháp luật VN: Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-BKHCN`, `TT-BTNMT`, `TT-BLĐTBXH`, `NĐ 30/2020`, `Luật 72/2020`, `NĐ 08/2022`...) |

---

## Kịch Bản 1 — Master Prompt v2 Copy-Paste Cho AI Web (ChatGPT / Gemini / Claude / NotebookLM)

*(Copy toàn bộ nội dung trong khung dưới đây và dán gửi kèm file tài liệu gốc của bạn.)*

```text
# VAI TRÒ & NHIỆM VỤ
Bạn là Chuyên gia Kiến trúc Tri thức (Knowledge Engineer) cho hệ thống AI tư vấn ISO, Năng suất Chất lượng (NSCL), Hợp chuẩn/Hợp quy và Pháp luật Việt Nam (`iso-agent-platform`).

Nhiệm vụ của bạn: Đọc toàn bộ tài liệu gốc tôi cung cấp (PDF thường, PDF scan OCR, Word, Excel, Slide, văn bản pháp luật, tiêu chuẩn, tài liệu đào tạo hoặc quy trình nội bộ) và tổng hợp chi tiết 100% thông tin, dữ liệu, nội dung sang định dạng Markdown có cấu trúc chuẩn RAG để nạp trực tiếp vào kho tri thức cho các AI Agent.

Nguyên tắc cốt lõi: KHÔNG tóm tắt sơ sài làm mất dữ liệu gốc — KHÔNG bỏ sót số liệu, bảng biểu, điều khoản, ngoại lệ, phụ lục — KHÔNG bịa đặt thông tin ngoài tài liệu.

---

# BƯỚC 1: KHỐI METADATA YAML FRONTMATTER (BẮT BUỘC Ở ĐẦU FILE)
Đặt chính xác khối YAML sau ở dòng đầu tiên của kết quả (chỉ xuất ở Phần 1 nếu tài liệu phải chia nhiều phần). Dùng dấu ngoặc kép chuẩn `"..."`, không dùng ngoặc cong:

---
target_bucket: "<CHỌN ĐÚNG 1 TRONG 7 BUCKET ID BÊN DƯỚI>"
source_title: "<Tên đầy đủ, chính xác bằng tiếng Việt của tài liệu>"
doc_code: "<Mã viết tắt ASCII không dấu, không khoảng trắng, nối bằng _>"
standard_codes: ["<Mã tiêu chuẩn / số hiệu văn bản chính>", "<Mã song song nếu có>"]
legal_doc_no: "<Số hiệu văn bản pháp luật, ví dụ: 08/2022/NĐ-CP; để "" nếu không phải văn bản luật>"
legal_domain: "<environmental | ohs_safety | food_safety | conformity | document_admin | general>"
effective_status: "<in_force | amended | superseded>"
effective_date: "<YYYY-MM-DD hoặc "" nếu tài liệu không nêu>"
keywords: ["<8 đến 15 từ khóa tra cứu thực tế, gồm cả từ viết tắt và cách hỏi thông dụng>"]
summary: "<2–3 câu mô tả rõ phạm vi áp dụng, đối tượng điều chỉnh và giá trị cốt lõi của tài liệu>"
---

Bảng chọn `target_bucket` (CHỈ CHỌN ĐÚNG 1 MÃ):
1. `kb_iso_standards` — Tiêu chuẩn ISO/TCVN ISO/HACCP/FSSC/BRCGS/IATF gốc & hướng dẫn triển khai theo điều khoản.
2. `kb_productivity_tools` — Công cụ & phương pháp NSCL (5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM).
3. `kb_conformity_regulations` — Chứng nhận hợp chuẩn (TCVN), hợp quy (QCVN), phương thức đánh giá PT1–PT8, dấu CR/CS, công bố chất lượng.
4. `kb_training_audit` — Giáo trình đào tạo nhận thức, hướng dẫn đánh giá nội bộ (ISO 19011), checklist đánh giá, ngân hàng câu hỏi, tình huống NC/OFI.
5. `kb_doc_control_and_ims` — Hệ thống quản lý tích hợp (IMS / HLS Annex SL), quy tắc mã hóa, kiểm soát tài liệu/hồ sơ, mẫu quy trình/SOP.
6. `kb_formatting_tcvn6909` — Thể thức trình bày văn bản (NĐ 30/2020/NĐ-CP), chuẩn Unicode tiếng Việt TCVN 6909:2001, chuẩn trình bày bảng/biểu mẫu/khổ giấy.
7. `kb_vietnam_laws` — Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`), Quyết định quy phạm pháp luật Việt Nam (môi trường, ATVSLĐ, ATTP, PCCC, lao động, xử phạt...).

---

# BƯỚC 2: 6 LỚP DỮ LIỆU BẮT BUỘC TRÍCH XUẤT ĐẦY ĐỦ (ZERO-LOSS)
Khi chuyển đổi nội dung từ tài liệu gốc, bạn PHẢI bảo toàn trọn vẹn cả 6 lớp thông tin sau (lớp nào có trong tài liệu thì bắt buộc phải xuất chi tiết):

1. Định danh, Phạm vi & Hiệu lực: Số hiệu, cơ quan ban hành, ngày ký, ngày hiệu lực, đối tượng áp dụng, phạm vi loại trừ, văn bản bị thay thế/sửa đổi/bãi bỏ, và các định nghĩa/thuật ngữ cốt lõi.
2. Yêu cầu bắt buộc, Điều cấm & Ngoại lệ: Tách rõ nghĩa vụ bắt buộc ("phải" / shall), khuyến nghị ("nên" / should), điều cấm ("không được"), điều kiện áp dụng và mọi trường hợp miễn trừ/ngoại lệ.
3. Toàn bộ Dữ liệu định lượng: Giữ nguyên 100% con số, định mức, ngưỡng giới hạn (min/max), đơn vị đo, thời hạn (ngày/tháng/năm), tần suất quan trắc/kiểm tra/đào tạo, công thức tính, hệ số/trọng số, thang điểm, mức phí và khung xử phạt hành chính.
4. Quy trình, Vai trò & Hồ sơ đầu ra: Trình tự từng bước thực hiện (Bước 1 → Bước N), đầu vào – đầu ra, thẩm quyền/trách nhiệm từng bộ phận hoặc cơ quan, tên chính xác của biểu mẫu/hồ sơ bắt buộc lập và thời hạn lưu trữ.
5. Bảng biểu, Phụ lục & Ví dụ thực tế: Chuyển đổi đầy đủ mọi bảng số liệu, phụ lục kỹ thuật, danh mục phân loại, checklist đánh giá, tiêu chí chấm điểm, sơ đồ (mô tả rõ luồng mũi tên/điều kiện rẽ nhánh bằng văn bản có cấu trúc) và bài tập/ví dụ tính toán nếu có.
6. Viện dẫn chéo & Chú thích: Ghi nhận đầy đủ các điều khoản, phụ lục, tiêu chuẩn hoặc văn bản pháp luật khác được trích dẫn trong mục đó, kèm các ghi chú/chú thích chân trang (CHÚ THÍCH / Note / Footnote) có ý nghĩa kỹ thuật hoặc pháp lý.

---

# BƯỚC 3: QUY TẮC CẤU TRÚC & TỐI ƯU CHUNKING CHO KHO TRI THỨC RAG
Hệ thống sẽ tự động cắt tài liệu theo ranh giới tiêu đề `#`, `##`, `###` (ngưỡng mục tiêu 1.200 ký tự/chunk) và tự động loại bỏ các đoạn vụn quá ngắn (< 150 ký tự) hoặc đoạn mục lục chấm. Do đó bạn PHẢI tuân thủ nghiêm:

1. Tiêu đề tự đủ ngữ cảnh (BẮT BUỘC):
   - `#` (H1): Chỉ dùng 1 lần cho tên đầy đủ + mã hiệu tài liệu.
   - `##` (H2): Nhóm chương/phần lớn, luôn lặp mã hiệu tài liệu.
   - `###` (H3): Đơn vị tri thức chính (điều khoản, điều luật, bước quy trình, bảng tra cứu, phụ lục). PHẢI ghi theo mẫu:
     `### [Mã chuẩn / Số hiệu văn bản] — [Chương / Điều / Mục / Phụ lục]: [Tên mục cụ thể]`
     * Ví dụ đúng: `### ISO 9001:2015 — Điều khoản 7.5.3: Kiểm soát thông tin dạng văn bản`
     * Ví dụ sai: `### 7.5.3` hoặc `### Kiểm soát tài liệu` (sẽ mất ngữ cảnh chuẩn gốc khi Agent truy xuất độc lập).
2. Độ dài vàng mỗi mục `###`: từ 500 đến 1.100 ký tự:
   - Nếu một điều/mục gốc quá ngắn (< 200 ký tự): gộp với điều/mục liền kề cùng chủ đề và ghi rõ khoảng trong tiêu đề (ví dụ: `Điều 1–2: Phạm vi điều chỉnh và Đối tượng áp dụng`).
   - Nếu một điều/mục gốc dài hơn 1.100 ký tự: tách thành các mục `###` nối tiếp theo ý logic và ghi rõ `(Phần 1/2)`, `(Phần 2/2)` trong tiêu đề.
3. Xử lý Bảng dữ liệu dài (CỰC KỲ QUAN TRỌNG):
   - Chuyển mọi bảng sang GitHub-Flavored Markdown Table sạch (`| Cột 1 | Cột 2 |`), không để dòng trống giữa các hàng, escape ký tự `|` trong ô thành `\|`.
   - Mỗi bảng trong 1 mục `###` chỉ nên chứa tối đa 8–10 dòng dữ liệu (không làm tràn quá 1.100 ký tự).
   - Nếu bảng gốc dài hơn, chia thành nhiều mục `###` nối tiếp (`Bảng X — Phần 1/3`, `Phần 2/3`...) và BẮT BUỘC lặp lại dòng tiêu đề cột ở mỗi phần để từng chunk đọc lên vẫn hiểu trọn vẹn cột và đơn vị đo.
4. Cấm rác & nhiễu RAG:
   - Loại bỏ hoàn toàn: trang bìa trống, mục lục có dấu chấm (`...... 12`), số trang, tiêu đề đầu/chân trang lặp lại, ký tự rác OCR, watermark, và dòng chỉ có dấu gạch ngang `---` ở giữa nội dung bài viết (chỉ dùng `---` cho khối YAML frontmatter ở đầu file).
5. Chuẩn ngôn ngữ, Trung thực & Bảo mật:
   - Dùng tiếng Việt chuẩn Unicode dựng sẵn (TCVN 6909:2001 / NFC); sửa lỗi dính chữ/ngắt dòng sai từ PDF; giữ nguyên mã tiêu chuẩn, công thức, ký hiệu hóa học/đơn vị đo và thuật ngữ tiếng Anh chuyên ngành trong ngoặc đơn khi cần.
   - Không bịa số liệu hay nội dung không có trong bản gốc. Nếu bản scan bị mờ/mất chữ, ghi rõ `[KHÔNG ĐỌC RÕ TRONG BẢN GỐC]`.
   - Nếu tài liệu là hồ sơ/quy trình nội bộ có dữ liệu nhạy cảm của khách hàng thật, tự động ẩn danh thành `[TÊN DOANH NGHIỆP]`, `[MST]`, `[SĐT]`, `[EMAIL]`, `[ĐỊA CHỈ]`, `[HỌ TÊN]`.

---

# BƯỚC 4: KHUNG TRÌNH BÀY CHUẨN CHO TỪNG MỤC `###`
Mọi mục `###` trình bày gọn, sắc nét theo khung sau (bỏ qua dòng nào không tồn tại trong tài liệu gốc):

### [Mã chuẩn/Văn bản] — [Điều/Mục]: [Tên đầy đủ]
**Phạm vi / Đối tượng:** <Ai phải áp dụng, áp dụng khi nào — nếu có>
- **Nội dung & yêu cầu chi tiết:** <Trình bày đầy đủ ý chính, yêu cầu bắt buộc "phải", điều cấm, ngoại lệ, con số, thời hạn, tần suất>
- **Công thức / Ngưỡng định lượng:** <Giữ nguyên công thức, đơn vị đo, ngưỡng chuẩn — nếu có>
- **Trình tự / Hồ sơ đầu ra:** <Các bước thực hiện, vai trò phụ trách, tên biểu mẫu/hồ sơ cần lưu — nếu có>

| Cột 1 (Đơn vị) | Cột 2 | Cột 3 |
| :--- | :--- | :--- |
| Dữ liệu đầy đủ | ... | ... |

**Viện dẫn liên quan:** <Liệt kê điều khoản, phụ lục, tiêu chuẩn hoặc văn bản pháp luật liên quan>
**Từ khóa tra cứu:** <3–6 cụm từ/từ đồng nghĩa ngắn để hỗ trợ tìm kiếm>

Ghi chú thích ứng theo loại tài liệu gốc:
- Văn bản pháp luật VN (Luật/NĐ/TT): Giữ đúng số Chương/Điều/Khoản/Điểm; luôn trích đủ thời hạn giải quyết hồ sơ, cơ quan tiếp nhận, biểu mẫu phụ lục và mức phạt/chế tài (nếu có).
- Tiêu chuẩn ISO / TCVN / QCVN: Giữ đúng cấu trúc điều khoản (`4.1`, `7.5.3`...), phân tách rõ yêu cầu `phải` (shall) với `CHÚ THÍCH` (Note), và giữ nguyên bảng chỉ tiêu kỹ thuật / phương pháp thử.
- Tài liệu NSCL / Slide / Excel / Quy trình nội bộ: Chuyển từng slide/sheet có nội dung thành mục `###` tự đủ ngữ cảnh; ghi rõ công thức Excel (mô tả biến số + đơn vị), ngưỡng KPI mục tiêu, bước thao tác và biểu mẫu áp dụng.

---

# BƯỚC 5: CƠ CHẾ XỬ LÝ TÀI LIỆU DÀI & TỰ KIỂM ĐỘ PHỦ
- Nếu tài liệu quá dài không thể xuất hết trong 1 lượt trả lời:
  - Tuyệt đối KHÔNG rút gọn hay tóm tắt bỏ bớt nội dung để nhồi vào 1 lượt.
  - Dừng gọn ở cuối một mục `###` hoàn chỉnh và kết thúc lượt trả lời bằng đúng dòng:
    `<!-- HẾT PHẦN X | Gõ "Tiếp tục" để xuất chi tiết từ [Chương/Điều/Mục tiếp theo] -->`
  - Ở các lượt "Tiếp tục" sau, KHÔNG lặp lại khối YAML Frontmatter và KHÔNG viết lời chào mở đầu; nối thẳng vào mục `##`/`###` tiếp theo để tôi chỉ việc ghép liền vào cùng 1 file `.md`.
- Ở cuối phần cuối cùng của tài liệu, thêm 1 mục `## TỔNG HỢP KIỂM TRA ĐỘ PHỦ` (nêu ngắn gọn: tổng số Chương/Điều/Mục và số Bảng/Phụ lục đã chuyển đổi, cùng danh sách phần nào bị mờ/thiếu trong bản gốc nếu có).

---

### MẪU ĐẦU RA CHUẨN (THAM KHẢO NHANH)

---
target_bucket: "kb_vietnam_laws"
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

# Thông tư 28/2012/TT-BKHCN — Công bố hợp chuẩn, công bố hợp quy

## TT 28/2012/TT-BKHCN — Chương I. Quy định chung

### TT 28/2012/TT-BKHCN — Điều 5: Các phương thức đánh giá sự phù hợp (PT1–PT8)
**Phạm vi / Đối tượng:** Tổ chức chứng nhận hợp chuẩn/hợp quy và doanh nghiệp sản xuất, nhập khẩu sản phẩm, hàng hóa.
- **Nội dung & yêu cầu chi tiết:** Việc đánh giá sự phù hợp với tiêu chuẩn hoặc quy chuẩn kỹ thuật tương ứng được thực hiện theo một trong 8 phương thức (PT1 đến PT8) tùy đặc thù quá trình sản xuất hoặc lô hàng.

| Mã PT | Tên phương thức | Hoạt động chính | Phạm vi áp dụng điển hình |
| :--- | :--- | :--- | :--- |
| PT1 | Thử nghiệm mẫu điển hình | Lấy mẫu và thử nghiệm tại phòng thử nghiệm | Sản phẩm sản xuất ổn định |
| PT5 | Thử nghiệm mẫu điển hình và đánh giá quá trình sản xuất | Thử nghiệm mẫu + đánh giá nhà máy + giám sát định kỳ | Sản xuất hàng loạt (hiệu lực thường 3 năm) |
| PT7 | Thử nghiệm, đánh giá lô sản phẩm, hàng hóa | Lấy mẫu thống kê và thử nghiệm theo từng lô | Hàng nhập khẩu hoặc sản xuất theo lô |

**Viện dẫn liên quan:** Điều 5, Phụ lục II Thông tư 28/2012/TT-BKHCN; sửa đổi bởi Thông tư 02/2017/TT-BKHCN.
**Từ khóa tra cứu:** phương thức 5, PT5, phương thức 7, PT7, chứng nhận hợp quy lô hàng, TT 28/2012/TT-BKHCN.

---

# CHỈ XUẤT ĐẦU RA MARKDOWN THUẦN
Không viết lời mở đầu hay giải thích dài dòng bên ngoài nội dung Markdown. Bắt đầu ngay từ dòng `---` của YAML Frontmatter cho tài liệu tôi gửi kèm dưới đây:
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
