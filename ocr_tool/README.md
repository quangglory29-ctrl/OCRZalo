# OCR cơ bản bằng Python

## Chạy server bằng Docker

Từ thư mục gốc, mở Docker Desktop rồi chạy `docker compose up -d --build`.
Server nghe ở cổng 8765 trên máy chạy Docker. Với Cloudflare Tunnel chạy trên cùng máy,
giữ đích `http://127.0.0.1:8765` và đặt `SCAN_SERVER_ORIGIN` trong `ocr_tool/.env`
bằng địa chỉ HTTPS người dùng mở.

Docker lưu dữ liệu server trong volume `ocr-zalo_ocr-data`. Khi chuyển từ bản chạy
trực tiếp, dừng server cũ rồi sao lưu và chuyển `QuickCode.json`, cơ sở dữ liệu ảnh
và cơ sở dữ liệu tài khoản vào volume trước khi bật container. Cơ sở dữ liệu tài
khoản giữ cả tài khoản, mã kết nối extension và cấu hình AI.

Nếu khởi tạo mới, tạo tài khoản bằng
`docker compose run --rm ocr python ocr_tool/scan_server.py create-admin admin`.
Xem trạng thái bằng `docker compose ps`, xem nhật ký bằng `docker compose logs -f ocr`
và cập nhật bằng `docker compose up -d --build`. Dùng `docker compose down` để dừng và
giữ dữ liệu. Chrome và extension chạy trên máy quét như trước.

## Dùng Gemini để đọc mã ảnh Zalo Web

Đặt `GEMINI_API_KEY` trong `ocr_tool/.env` hoặc trong phiên PowerShell chạy backend.
Chạy từ thư mục `ocr_tool`:

```powershell
.\chay_bot.cmd
```

File này khởi động server ở cổng 8765 và tự mở trang đăng nhập. Nếu cổng đã có
server cũ, dừng server đó trước khi chạy. Nếu cài trên máy mới, tạo tài khoản
admin bằng `.\.venv\Scripts\python.exe scan_server.py create-admin admin`.
Đặt `ZALO_BOT_TOKEN` trong `.env` nếu muốn tự khởi động bot khi mở file.
Xem [hướng dẫn Zalo OCR và QuickCode](../REFACTOR_ZALO.md) để cấu hình extension
và các nguồn đọc ảnh trên server.

## Giao diện web kéo thả

Bổ sung tìm viền màn hình cho ảnh có bóng/phản chiếu. Nếu không tìm thấy màn hình, OCR so sánh cả ảnh xám gốc và ảnh đã lọc để tránh xóa mất chữ; tối đa 9 lượt OCR thay vì 5 trong trường hợp này. Điểm tin cậy chỉ dùng chọn phương án, không bảo đảm dữ liệu đúng.

**Tự tìm và nắn màn hình điện thoại** (mặc định bật trong chế độ cải thiện): dùng OpenCV tìm vùng sáng gần hình chữ nhật có viền tối, cắt nền và nắn phối cảnh. Không cài model nhận diện điện thoại. Web hiện ảnh vùng đã cắt để bạn kiểm tra; nếu cắt nhầm, bỏ chọn tính năng này rồi đọc lại. Không tìm được vùng đủ chắc chắn thì giữ nguyên ảnh. Chưa hỗ trợ mọi loại màn hình tối, ảnh quá mờ hoặc nhiều điện thoại. CLI có `--no-auto-crop`; Python có `read_image("anh.png", auto_crop=False)`.

Chế độ cải thiện tự thử hướng chữ 0/90/180/270 độ, so sánh độ tin cậy của chữ rồi chọn hướng đọc. Có thêm xử lý nền cục bộ cho ảnh chụp màn hình điện thoại có nền tối. Bước này chạy tối đa 5 lượt OCR nên chậm hơn bản chỉ đọc một lượt, nhưng không thêm thư viện/model. Chưa tự nắn phối cảnh màn hình nghiêng hoặc khôi phục chữ bị vết nứt che. Với CLI có thể dùng `--no-auto-rotate` để bỏ bước tìm hướng. Từ Python: `read_image("anh.png", auto_rotate=False)`.

Mặc định dùng **Cải thiện chữ nhỏ, nhạt**: phóng ảnh nhỏ tối đa 3 lần (cạnh dài tối đa 2400 px và tối đa 8 triệu pixel khi phóng), làm rõ chữ bằng tách nền sáng, dùng chế độ nhận dạng nhiều khối theo thứ tự. Không thêm model hay thư viện. Ảnh lớn giữ nguyên kích thước. Có thể chọn **Nhanh (bản cũ)** nếu ảnh đã rõ hoặc ảnh chụp bị mất chi tiết khi làm rõ. OCR vẫn có thể sai dấu, mã và bỏ sót chữ trong nút.

Dòng lệnh hỗ trợ `--mode enhanced` (mặc định) và `--mode fast`. Từ Python: `read_image("anh.png", mode="enhanced")`. Sau khi cập nhật, dừng server cũ bằng Ctrl+C, chạy lại `web.py` và tải lại trang.

Mở PowerShell trong thư mục này:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe web.py
```

Mở http://127.0.0.1:5000 trong trình duyệt. Kéo thả ảnh (hoặc bấm chọn), chọn ngôn ngữ và bấm **Đọc chữ từ ảnh**. Có thể sửa, sao chép và tải kết quả `.txt`. Giới hạn 15 MB/ảnh. Giữ PowerShell mở khi dùng; nhấn Ctrl+C để dừng server. Giao diện chỉ chạy trên máy hiện tại.

Chạy từ dòng lệnh: đưa vào một ảnh, nhận file văn bản UTF-8. Hỗ trợ tiếng Việt và tiếng Anh, chạy OCR trên máy.

## Chạy ngay trên máy hiện tại

Đã chuẩn bị `.venv`, thư viện Python và dữ liệu Việt/Anh. Mở PowerShell trong thư mục `ocr_tool`, chạy:

```powershell
.\.venv\Scripts\python.exe ocr.py anh_mau.png -o ket_qua.txt
```

Để đọc ảnh của bạn:

```powershell
.\.venv\Scripts\python.exe ocr.py "C:\anh\hoa_don.jpg" -o "hoa_don.txt"
```

Nếu đã kích hoạt môi trường Python có đủ thư viện thì dùng `python ocr.py ...` như bình thường.

Tùy chọn:

- `-o`: file đích; nếu bỏ qua, lưu `.txt` cùng tên cạnh ảnh.
- `--lang vie`: chỉ tiếng Việt; `--lang eng`: chỉ tiếng Anh; mặc định `vie+eng`.
- File đích đã tồn tại sẽ báo lỗi để tránh ghi đè; chọn tên file mới.

## Cài lại trên máy khác

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
winget install --id UB-Mannheim.TesseractOCR --exact
```

Tesseract là engine riêng; `pip install pytesseract` chưa cài engine. Tool tự tìm ở PATH và các thư mục Windows thông thường. Nếu cài ở chỗ khác:

```powershell
$env:TESSERACT_CMD = 'D:\Tesseract-OCR\tesseract.exe'
```

Giữ thư mục `tessdata` đi kèm: tool ưu tiên dữ liệu Việt/Anh trong đó. Các file này lấy từ [tessdata_fast chính thức](https://github.com/tesseract-ocr/tessdata_fast), giấy phép Apache 2.0 đi kèm tại `LICENSE-tessdata.txt`.

Trên Windows, nếu thư mục dự án có dấu, tool sao chép dữ liệu ngôn ngữ vào `%LOCALAPPDATA%\PythonOCR\tessdata` để Tesseract đọc được đường dẫn.

## Gọi từ mã Python

```python
from ocr import read_image

text = read_image("anh_mau.png")
print(text)
```

Đọc PNG, JPG, BMP, TIFF, WebP. Phù hợp chữ in rõ; chữ viết tay hoặc ảnh mờ có thể nhận dạng sai. Với TIFF nhiều trang chỉ đọc trang đầu; chưa hỗ trợ PDF.

Tài liệu: [pytesseract](https://pypi.org/project/pytesseract/) · [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html).
