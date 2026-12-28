[CHỈ THỊ BẮT BUỘC VỀ TIÊU CHUẨN THIẾT KẾ TÀI LIỆU: WORD (.DOCX), WEB (.HTML), MARKDOWN (.MD)]

Khi tạo mới hoặc chỉnh sửa bất kỳ tài liệu nào thuộc nhóm Báo giá, Thuyết minh, Phương pháp luận, Quy trình hay Hồ sơ dự án, bạn BẮT BUỘC phải tuân thủ tuyệt đối 100% các quy chuẩn kỹ thuật sau đây:

1. CHUẨN MÃ KÝ TỰ TIẾNG VIỆT (TCVN 6909:2001):
- Toàn bộ nội dung mã hóa UTF-8 (Unicode chuẩn hóa NFC - dựng sẵn).
- Tuyệt đối không dùng bảng mã cũ (TCVN3/ABC, VNI-Windows) hay tổ hợp dấu tách rời (NFD); sử dụng dấu ngoặc kép chuẩn (U+201C “ và U+201D ”), dấu cách không ngắt dòng (NBSP U+00A0) khi nối số với đơn vị.
- Font chữ chuẩn Unicode hỗ trợ đầy đủ TCVN 6909:2001 (Ưu tiên Times New Roman).

2. THIẾT LẬP TRANG IN (PAGE SETUP):
- Khổ giấy: A4 (8.27 inch × 11.69 inch / 210 mm × 297 mm).
- Căn lề: Top 0.79", Bottom 0.79", Left 1.18", Right 0.59", Gutter 0".
- Hướng trang: Mặc định Portrait; chỉ chuyển Landscape cho trang chứa bảng biểu rộng từ 7 cột trở lên (như Kế hoạch Gantt), đóng bằng Section Break để trả về Portrait ngay sau bảng.

3. ĐỊNH DẠNG ĐOẠN VĂN BẢN (PARAGRAPH FORMATTING):
- Thụt lề đoạn: Left = 0, Right = 0, First Line = 0.
- Giãn cách đoạn: Before = 6 pt, After = 6 pt.
- Giãn dòng: Single (1.0) trong Word (tương đương line-height: 1.15 trong HTML/CSS).

4. QUY TẮC NGẮT TRANG & NGẮT PHẦN:
- Chuyển mục lớn / Phụ lục: dùng Page Break (`<!-- PAGE_BREAK -->`), KHÔNG dùng nhiều dòng Enter trống.
- Tách trang ngang: dùng Section Break (`<!-- SECTION_BREAK: LANDSCAPE_START -->` ... `<!-- SECTION_BREAK: PORTRAIT_RESUME -->`) và tắt "Link to Previous" ở Header/Footer.

5. HỆ THỐNG ĐÁNH ĐỀ MỤC 4 CẤP & THỤT LỀ BẬC THANG BẮT BUỘC (MỖI CẤP CÁCH 0.20 INCH ~ 0.5 CM):
- Cấp 1: A., B., C., D. ... (IN HOA, in đậm — thụt lề trái 0.00 inch)
- Cấp 2: I., II., III. ... (Số La Mã IN HOA, in đậm — thụt lề trái 0.20 inch)
- Cấp 3: 1., 2., 3. ... (Số Ả Rập, in đậm — thụt lề trái 0.40 inch)
- Cấp 4: a., b., c. ... (Chữ cái thường — ký hiệu tại 0.60 inch, hanging indent -0.20 inch)
- Cấp 5a — Bullet mức 1 (- / •): ký hiệu tại 0.80 inch, hanging indent -0.18 inch
- Cấp 5b — Bullet mức 2 (+ / –): ký hiệu tại 1.00 inch, hanging indent -0.18 inch
- Đoạn văn bản mô tả thông thường giữ thẳng lề trái (0.00 inch), không bao giờ nhảy số đề mục.

6. QUY CHUẨN BANNER HEADER & FOOTER (CHỐNG CẮT TRANG):
- Căn giữa, vừa khít 100% vùng in an toàn: Portrait tối đa 6.50 inch; Landscape tối đa 9.92 inch.
- Đầy đủ nhận diện đơn vị, mã hiệu tài liệu, thông tin liên hệ và số trang (Trang X / Y).
