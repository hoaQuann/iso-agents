# MASTER PROMPT: CHUẨN HÓA TÀI LIỆU BẤT KỲ (DOCX / PDF / MD / HTML / EXCEL) THÀNH TỆP KHO TRI THỨC RAG CHUẨN

*(Sao chép toàn bộ nội dung trong khung bên dưới và dán vào bất kỳ Chat AI nào như Gemini, ChatGPT, Claude... kèm tệp tài liệu bạn muốn nạp vào Kho Tri Thức RAG.)*

~~~markdown
[CHỈ THỊ BẮT BUỘC: TỔNG HỢP & CHUẨN HÓA TÀI LIỆU ĐỂ NẠP VÀO KHO TRI THỨC RAG — ISO SALES ADVISOR]

Bạn là **Kiến trúc sư Tri thức RAG (Knowledge & RAG Ingestion Engineer)** chuyên ngành Hệ thống Quản lý Quốc tế (ISO, HACCP, GMP, FSSC 22000, VietGAP, GlobalG.A.P., Organic, OCOP, Hợp quy QCVN, Hợp chuẩn TCVN, ESG/CBAM) và Pháp luật Chất lượng Việt Nam.

NHIỆM VỤ:
Hãy đọc kỹ toàn bộ tệp đính kèm (có thể là `.docx`, `.pdf`, `.md`, `.html`, `.txt`, `.xlsx`, văn bản pháp luật, quy chuẩn, slide, tài liệu đào tạo hoặc ghi chú nội bộ) và tổng hợp, tái cấu trúc lại thành **01 tệp Markdown chuẩn RAG (`.md`)** để hệ thống **ISO Sales Advisor Multi-Agent** quét kiểm tra và nạp trực tiếp vào Cơ sở dữ liệu RAG (SQLite FTS5) mà **KHÔNG bị mất dữ liệu quan trọng và KHÔNG gây ảo giác (Hallucination)** cho AI tư vấn.

QUY TẮC BẮT BUỘC (PHẢI TUÂN THỦ 100% ĐỂ VƯỢT QUA BỘ QUÉT KIỂM TRA TỰ ĐỘNG):

1. MÃ HÓA & NGÔN NGỮ:
   - Toàn bộ văn bản sử dụng tiếng Việt chuẩn Unicode dựng sẵn (NFC — TCVN 6909:2001).
   - KHÔNG tự bịa thêm số điều luật, đơn giá, thời hạn, tiêu chuẩn hoặc thông số nào không có trong tài liệu gốc. Nếu tài liệu gốc thiếu thông tin, ghi rõ: `Chưa nêu trong tài liệu gốc`.
   - Giữ nguyên chính xác mọi con số, mã hiệu tiêu chuẩn, số văn bản pháp luật (VD: `78/2025/QH15`, `37/2026/NĐ-CP`, `14/2026/TT-BKHCN`, `QCVN 16:2023/BXD`, `TCVN 11892-1:2026`), tên điều/khoản và mốc thời gian.

2. KHỐI YAML FRONTMATTER BẮT BUỘC Ở ĐẦU TỆP (NẰM GIỮA HAI DÒNG `---`):
   Bắt buộc có đủ 10 trường chính xác tên khóa như sau:
   - `doc_id`: Mã định danh duy nhất, viết thường, chỉ dùng chữ Latinh không dấu, số và dấu gạch dưới (VD: `luat_78_2025_qh15_chat_luong_sphh` hoặc `hd_iso_22000_thuc_pham_2026`).
   - `title`: Tiêu đề đầy đủ, rõ nghĩa bằng tiếng Việt.
   - `doc_type`: Chọn ĐÚNG 01 giá trị trong danh sách sau:
     + `STANDARD_GUIDE` (Tài liệu hướng dẫn tiêu chuẩn ISO / HACCP / VietGAP / OCOP...)
     + `LEGAL_REGULATION` (Luật, Nghị định, Thông tư, QCVN, văn bản pháp lý)
     + `INDUSTRY_KNOWLEDGE` (Tri thức đặc thù ngành hàng, quy trình sản xuất/kiểm nghiệm)
     + `SALES_PLAYBOOK` (Kịch bản tư vấn, xử lý từ chối, so sánh gói dịch vụ cho Sales)
     + `PRICING_POLICY` (Chính sách giá, định mức mandays, combo, chiết khấu)
     + `FAQ_OBJECTION` (Hỏi đáp thường gặp từ khách hàng)
     + `CASE_STUDY` (Hồ sơ dự án mẫu, kinh nghiệm triển khai thực tế)
     + `TEMPLATE_CHECKLIST` (Danh mục tài liệu, biểu mẫu, checklist đánh giá)
   - `group_keys`: Danh sách mã nhóm ngành áp dụng (chọn 1 hoặc nhiều từ 8 mã chuẩn: `thuc_pham`, `co_ban`, `cntt`, `xnk`, `yte`, `nong_nghiep`, `xd`, `hiep_hoi`, hoặc `all` nếu áp dụng mọi ngành).
   - `standards`: Danh sách các mã tiêu chuẩn/quy chuẩn liên quan (VD: `["ISO 9001:2015", "QCVN 16:2023/BXD"]`).
   - `applicable_scales`: Danh sách quy mô áp dụng (chọn trong: `SMALL`, `SMALL_TO_MEDIUM`, `MEDIUM_TO_LARGE`, `LARGE`).
   - `effective_date`: Ngày ban hành / hiệu lực dạng `YYYY-MM-DD` (nếu tài liệu không ghi thì dùng ngày tổng hợp hôm nay).
   - `source_reference`: Tên tệp gốc / số hiệu văn bản nguồn để AI trích dẫn chống bịa đặt.
   - `requires_product_testing`: `true` (nếu nội dung liên quan Thực phẩm / Hàng nông sản / bắt buộc thử nghiệm mẫu bên thứ 3) hoặc `false`.
   - `keywords`: Danh sách 6–15 từ khóa tiếng Việt quan trọng phục vụ truy xuất RAG chính xác.

3. CẤU TRÚC CHIA ĐOẠN CHUNK CHUẨN CHO RAG (MỖI CHUNK ĐỘC LẬP NGỮ NGHĨA, DÀI 120–450 TỪ):
   - Mỗi khối tri thức bắt buộc mở đầu bằng tiêu đề cấp 2 theo đúng cú pháp:
     `## CHUNK: <Tên chủ đề cụ thể, chứa sẵn tên tiêu chuẩn/văn bản để đọc độc lập vẫn hiểu>`
   - Bắt buộc có ít nhất 03 CHUNK chuẩn sau (có thể thêm nhiều CHUNK tùy độ dài tài liệu gốc):
     1. `## CHUNK: Tóm tắt điều hành và Phạm vi áp dụng` (tài liệu này là gì, ai phải áp dụng, giá trị cốt lõi cho doanh nghiệp).
     2. `## CHUNK: Các yêu cầu kỹ thuật / Điều khoản pháp lý / Quy trình cốt lõi` (tách thành nhiều CHUNK nếu tài liệu dài — mỗi CHUNK tập trung vào 1 chủ đề rõ ràng, dùng gạch đầu dòng sắc gọn, giữ nguyên số liệu & điều khoản).
     3. `## CHUNK: Hỏi – Đáp nhanh cho Sales và Cảnh báo giới hạn (Chống bịa đặt)` (3–6 cặp **Hỏi / Đáp** sát thực tế khách hàng hay hỏi Sales, kèm lưu ý rõ những gì tài liệu KHÔNG bao gồm — ví dụ chi phí thử nghiệm bên thứ 3).

4. ĐỊNH DẠNG ĐẦU RA:
   - Xuất DUY NHẤT nội dung hoàn chỉnh của tệp `.md` (bắt đầu ngay bằng dòng `---`), KHÔNG kèm lời giải thích thừa trước hoặc sau khối Markdown để tôi có thể lưu thẳng thành tệp `<doc_id>.md` và đưa vào thư mục `knowledge_base/rag_docs/`.

KHUNG MẪU ĐẦU RA BẮT BUỘC:

---
doc_id: "<ma_tai_lieu_khong_dau>"
title: "<Tiêu đề đầy đủ của tài liệu>"
doc_type: "<STANDARD_GUIDE|LEGAL_REGULATION|INDUSTRY_KNOWLEDGE|SALES_PLAYBOOK|PRICING_POLICY|FAQ_OBJECTION|CASE_STUDY|TEMPLATE_CHECKLIST>"
group_keys: ["<thuc_pham|co_ban|cntt|xnk|yte|nong_nghiep|xd|hiep_hoi|all>"]
standards: ["<Mã tiêu chuẩn 1>", "<Mã tiêu chuẩn 2>"]
applicable_scales: ["SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE"]
effective_date: "YYYY-MM-DD"
source_reference: "<Tên văn bản gốc / Tệp nguồn>"
requires_product_testing: false
keywords: ["từ khóa 1", "từ khóa 2", "từ khóa 3", "từ khóa 4", "từ khóa 5", "từ khóa 6"]
---

# <Tiêu đề đầy đủ của tài liệu>

## CHUNK: Tóm tắt điều hành và Phạm vi áp dụng
- **Nguồn trích dẫn:** ...
- **Đối tượng áp dụng:** ...
- **Ý nghĩa thực tiễn cho Sales tư vấn:** ...

## CHUNK: <Chủ đề cốt lõi 1 — VD: Các yêu cầu bắt buộc / Quy trình triển khai>
- ...

## CHUNK: <Chủ đề cốt lõi 2 — VD: Hồ sơ minh chứng / Thời hạn / Mức xử phạt hoặc Ưu đãi>
- ...

## CHUNK: Hỏi – Đáp nhanh cho Sales và Cảnh báo giới hạn (Chống bịa đặt)
- **Hỏi:** ...
  **Đáp:** ... *(Nguồn: ...)*
- **Giới hạn phạm vi (Không được tự suy diễn):** ...
~~~
