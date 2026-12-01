# Kho Tri Thức 06: Quy Chuẩn Trích Xuất & Định Dạng Văn Bản TCVN 6909:2001

## 1. Bộ mã ký tự tiếng Việt 16-bit theo TCVN 6909:2001
- Tương thích ISO/IEC 10646-1:2000 và Unicode 3.0 BMP.
- Tập ký tự cơ bản (119 ký tự) + Tập ký tự mở rộng (120 nguyên âm mang dấu thanh dựng sẵn tại vùng `00C0-00FD`, `0102-01B0`, `1EA0-1EF9`, dấu ngoặc kép `201C-201D`).
- Bắt buộc chuẩn hóa **Unicode NFC** dựng sẵn; không sử dụng bảng mã cũ (TCVN3/ABC, VNI-Windows) hay dấu tổ hợp rời NFD.

## 2. Thông số Trình bày Văn bản Word Bắt buộc
- **Font chữ:** Times New Roman.
- **Khổ giấy:** A4 (`8.27 x 11.69 inch`).
- **Lề trang (Page Setup):** Top `0.79 inch`, Bottom `0.79 inch`, Left `1.18 inch`, Right `0.59 inch`, Gutter `0`.
- **Hướng trang:** Portrait mặc định; chỉ dùng **Section Break** chuyển **Landscape** cho trang chứa bảng quá rộng/nhiều cột (từ 7 cột trở lên), sau bảng trả về Portrait.
- **Paragraph:** Body text `Left = 0`, `Right = 0`; Spacing `Before = 6 pt`, `After = 6 pt`, Line Spacing `Single`.
- **Ngắt trang:** Dùng **Page Break** khi chuyển sang các mục lớn như Phụ lục; không lạm dụng Section Break.
- **Phân cấp đề mục 4 cấp:**
  - Cấp 1: `A.`, `B.`, `C.` (Chữ cái Latinh IN HOA, in đậm).
  - Cấp 2: `I.`, `II.`, `III.` (Số La Mã IN HOA, in đậm).
  - Cấp 3: `1.`, `2.`, `3.` (Số Ả Rập, in đậm).
  - Cấp 4: `a.`, `b.`, `c.` (Chữ cái Latinh in thường).
- **Header & Footer Banner:** Căn giữa tuyệt đối, khóa chiều rộng đúng vùng in (`6.50 inch` dọc / `9.92 inch` ngang) để không bị cắt trang.
