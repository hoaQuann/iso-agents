import os
import qrcode
from dotenv import load_dotenv

load_dotenv()

FIXED_PUBLIC_URL = os.getenv("FIXED_PUBLIC_URL")


def create_permanent_qr(url: str, output_file: str = "agent_fixed_qr.png") -> None:
    """
    Sinh ảnh mã QR chất lượng cao với mức sửa lỗi cao (ERROR_CORRECT_H)
    từ đường link trung gian cố định.
    """
    if not url:
        raise ValueError("Chưa cấu hình FIXED_PUBLIC_URL trong tệp .env")

    # Dùng ERROR_CORRECT_H (khôi phục tới 30% vùng hỏng) giúp mã QR dễ quét khi in ấn hoặc mờ nhẹ
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=12,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")
    img.save(output_file)
    print(f"[QR OK] Đã tạo mã QR cố định tại '{output_file}' trỏ tới: {url}")


if __name__ == "__main__":
    create_permanent_qr(FIXED_PUBLIC_URL)