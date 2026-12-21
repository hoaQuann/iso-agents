# NGUYÊN TẮC QUẢN TRỊ VÀ MỞ RỘNG KHO TRI THỨC (KNOWLEDGE BASE)

Hệ thống AI Agent được thiết kế theo kiến trúc **Tách biệt Tri thức khỏi Mã nguồn (Knowledge-Driven Architecture)**. Bạn có thể nạp thêm ngành nghề, tiêu chuẩn chung, tiêu chuẩn đặc thù hoặc bảng đơn giá mới mà **không cần sửa code**.

## 1. Cấu trúc các tệp Kho Tri Thức (`knowledge_base/`)

| Tệp | Vai trò | Khi nào cần cập nhật |
| :--- | :--- | :--- |
| `company_scales.yaml` | Quy tắc phân hạng 04 nhóm quy mô (`SMALL`, `SMALL_TO_MEDIUM`, `MEDIUM_TO_LARGE`, `LARGE`) | Khi điều chỉnh ngưỡng nhân sự, phòng ban hoặc gợi ý gói PA1/PA2 |
| `universal_systems.yaml` | **Hệ thống quản lý chung** (áp dụng được cho mọi ngành nghề) | Khi bạn gửi thêm danh mục hệ thống chung của đơn vị |
| `industry_systems.yaml` | **Phân biệt lĩnh vực ngành nghề** & Hệ thống quản lý tiên tiến đặc thù + Cờ bắt buộc thử nghiệm (`requires_product_testing`) | Khi mở rộng ngành mới, tiêu chuẩn mới hoặc cập nhật từ khóa ngành |
| `pricing_catalog.yaml` | Khung bảng đơn giá & điều khoản thanh toán | Khi nạp bảng phí chính thức (đặt `use_placeholder_numbers: true` sau khi điền số) |
| `templates/` | 02 tệp tài liệu chuẩn mực gốc (`methodology_framework_tcvn6909.md`, `document_design_standard_tcvn6909.md`) | Khi cập nhật phiên bản Phương pháp luận hoặc Tiêu chuẩn thiết kế tài liệu |

## 2. Quy tắc chuẩn hóa khi nạp thêm dữ liệu

1. **Mã hóa ký tự:** Mọi tệp `.yaml` và `.md` bắt buộc lưu dạng **UTF-8 (Unicode NFC — TCVN 6909:2001)**.
2. **Phân biệt rạch ròi Chung vs Đặc thù:**
   - Tiêu chuẩn áp dụng đa ngành → đưa vào `universal_systems.yaml`.
   - Tiêu chuẩn đặc thù theo lĩnh vực → đưa vào đúng khối ngành trong `industry_systems.yaml`.
3. **Cờ bắt buộc Thử nghiệm sản phẩm (`requires_product_testing`):**
   - Mọi ngành liên quan đến **thực phẩm** hoặc **hàng nông sản** phải đặt `requires_product_testing: true` để AI Agent tự động chèn đầy đủ cảnh báo thử nghiệm độc lập bên thứ 3 vào Phương pháp luận, Báo giá và Slide thuyết trình.
4. **Nạp nóng không cần khởi động lại Server:**
   - Sau khi cập nhật file YAML, gọi API `POST /api/v1/knowledge/reload` hoặc chạy lại lệnh CLI.
