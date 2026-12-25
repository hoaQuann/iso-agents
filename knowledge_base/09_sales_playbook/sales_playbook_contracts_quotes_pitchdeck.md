---
doc_id: sales_playbook_contracts_quotes_pitchdeck
target_bucket: kb_sales_playbook
tier: domain
domain: sales
required_permission: can_use_sales
---

# Cẩm nang Nghiệp vụ Sales (Hợp đồng, Báo giá, Pitch Deck, Gói Sản phẩm & Phương pháp luận)

## 1. Khung Báo giá 2 Phương án & Combo Sản phẩm
Mọi báo giá tư vấn và chứng nhận ISO phải bám sát bảng giá khung trong `configs/sales_kb/pricing_catalog.yaml` và trình bày rõ 2 phương án để khách hàng so sánh:
- **Phương án 1 — Chuyên sâu (Trọn gói):** Bao gồm đào tạo nhận thức chung, đào tạo đánh giá viên nội bộ, hướng dẫn thực chiến hồ sơ, đánh giá chứng nhận chính thức và duy trì giám sát hằng năm.
- **Phương án 2 — Tiêu chuẩn (Tự vận hành):** Rút gọn ngày công đào tạo/hướng dẫn cơ bản, doanh nghiệp tự hoàn thiện hồ sơ theo khung tài liệu mẫu.
- **Quy tắc combo IMS (`COMBO_IMS`):** Khi khách hàng triển khai từ 2 hệ thống quản lý trở lên (VD: ISO 9001 + ISO 14001 + ISO 45001), áp dụng tích hợp HLS để tối ưu ngày công và chi phí.
- **Quy tắc quy đổi tiền tệ:** Mặc định xuất VND; khi chọn `USD` hoặc `BOTH`, quy đổi theo tỷ giá bán Vietcombank (`get_vietcombank_usd_rate`).

## 2. Chính sách Chiết khấu & Kiểm soát RBAC
- Nhân viên Sales (`member`) chỉ được chốt báo giá trực tiếp trong trần `max_discount_pct` được Admin cấp (mặc định tối đa `10%`, giới hạn cứng `0%–50%`).
- Khi đề xuất chiết khấu vượt trần (`discount_pct > max_discount_pct`), hệ thống **bắt buộc khóa phiên** ở trạng thái `PENDING_DISCOUNT_APPROVAL`, tạo bản ghi trong `sales_discount_approvals` và chặn xuất hợp đồng/chuyển giao cho đến khi Admin duyệt (`approved`).

## 3. Cấu trúc Bộ Biểu mẫu Hợp đồng & Điều khoản Bảo vệ
Một bộ hợp đồng dịch vụ tư vấn/chứng nhận chuẩn gồm:
1. Thông tin pháp nhân chính xác (tên đầy đủ, MST, địa chỉ trụ sở, địa chỉ đánh giá thực tế kèm bằng chứng pháp lý).
2. Phạm vi chứng nhận (liệt kê sản phẩm/dịch vụ, mã HS/VSIC/IAF EA khi áp dụng).
3. Ranh giới trách nhiệm thử nghiệm mẫu: Với ngành `thuc_pham` và `nong_nghiep`, ghi rõ chi phí và thời gian gửi mẫu phòng lab ISO/IEC 17025 **chưa bao gồm** trong phí tư vấn nếu không tách phụ lục riêng.
4. Điều khoản thanh toán theo mốc triển khai, phí duy trì giám sát định kỳ năm 2 & năm 3, và bảo mật thông tin khách hàng.

## 4. Cấu trúc Pitch Deck 10 Slide Chuẩn
1. Trang bìa & thông tin doanh nghiệp / chuyên viên phụ trách.
2. Bối cảnh pháp lý & yêu cầu thị trường (đấu thầu, FDI, xuất khẩu).
3. Phân tích ngành nghề, mã HS/VSIC/IAF và cảnh báo thử nghiệm ISO/IEC 17025 (nếu có).
4. Phân hạng quy mô kép (`EMPLOYEES_AND_DEPTS` hoặc `FARMING_AREA_HA`).
5. Đề xuất danh mục tiêu chuẩn & gói combo IMS.
6. Phương pháp luận triển khai PDCA (5 giai đoạn).
7. Lộ trình tổng thể & 10 mốc kiểm soát `M1–M10`.
8. Bảng so sánh chi phí 2 phương án (`VND` / `USD`).
9. Quyền lợi dấu công nhận IAF, đào tạo học viên & tư vấn Layout (nếu chọn).
10. Kế hoạch hành động tiếp theo & thông tin liên hệ ký kết.

## 5. Phương pháp luận Triển khai `M1–M10` & Chuyển giao Delivery (`HITL #1`)
- Gồm 5 giai đoạn PDCA gắn với 10 mốc (`M1` Khởi động & Khảo sát → `M2–M3` Đào tạo & Thiết kế hệ thống → `M4–M6` Áp dụng & Ghi nhận hồ sơ → `M7–M8` Đánh giá nội bộ & Xem xét lãnh đạo → `M9–M10` Đánh giá chứng nhận & Khắc phục NC).
- Khi phiên đạt `AGREED_FINAL` hoặc `CONTRACTED` và người dùng có quyền `can_handoff_to_delivery`, nhấn **Chuyển giao HITL #1** để đẩy hồ sơ khách hàng sang Tab 2 (Chuyên gia / Delivery) kèm bảo toàn `owner_id` và ghi nhớ `sales_handoff` vào `client_long_term_memory`.
