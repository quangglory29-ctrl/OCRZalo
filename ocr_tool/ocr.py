"""OCR cơ bản: python ocr.py anh.png -o ket_qua.txt"""

import argparse
import base64
import io
import math
import os
from pathlib import Path
import shutil
import sys

from PIL import Image, ImageOps, ImageFilter, ImageChops
import pytesseract
from screen import extract_screen


def configure_tesseract():
    """Tìm Tesseract đã cài trên máy."""
    candidates = [
        os.environ.get("TESSERACT_CMD"),
        shutil.which("tesseract"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Tesseract-OCR/tesseract.exe"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            pytesseract.pytesseract.tesseract_cmd = candidate
            local_data = Path(__file__).resolve().parent / "tessdata"
            if local_data.is_dir():
                # Một số bản Tesseract Windows không đọc được đường dẫn có dấu.
                if os.name == "nt" and not str(local_data).isascii():
                    cache = Path(os.environ["LOCALAPPDATA"]) / "PythonOCR/tessdata"
                    cache.mkdir(parents=True, exist_ok=True)
                    for model in local_data.glob("*.traineddata"):
                        target = cache / model.name
                        if not target.exists() or target.stat().st_size != model.stat().st_size:
                            shutil.copy2(model, target)
                    local_data = cache
                os.environ["TESSDATA_PREFIX"] = str(local_data)
            return
    raise RuntimeError(
        "Chưa tìm thấy Tesseract OCR. Xem README.md để cài, hoặc đặt "
        "TESSERACT_CMD tới đường dẫn tesseract.exe."
    )


def prepare_image(source, mode="enhanced"):
    """Làm rõ chữ nhạt; giới hạn ảnh phóng để tránh tăng RAM quá nhiều."""
    if mode not in {"enhanced", "fast"}:
        raise ValueError("Chế độ phải là enhanced hoặc fast.")
    rgba = ImageOps.exif_transpose(source).convert("RGBA")
    background = Image.new("RGBA", rgba.size, "white")
    background.alpha_composite(rgba)
    gray = ImageOps.grayscale(background)
    if mode == "fast":
        return ImageOps.autocontrast(gray)

    # Chỉ phóng ảnh nhỏ; ảnh đã lớn không cần nhân 3 kích thước.
    scale = min(3.0, 2400 / max(gray.size), math.sqrt(8_000_000 / (gray.width * gray.height)))
    if scale > 1:
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)),
                           Image.Resampling.LANCZOS)
    histogram = gray.histogram()
    total = gray.width * gray.height
    if sum(histogram[:128]) > total / 2:
        gray = ImageOps.invert(gray)
        histogram = gray.histogram()
    # Ước lượng nền sáng để tách cả chữ xám nhạt khỏi nền ảnh giao diện.
    accumulated = 0
    background_level = 255
    for level, count in enumerate(histogram):
        accumulated += count
        if accumulated >= total * 0.9:
            background_level = level
            break
    threshold = max(100, min(230, round(background_level * 0.95)))
    return gray.point(lambda value: 0 if value < threshold else 255)


def photo_text_image(source):
    """Tách chữ trên vùng sáng, tránh nhận nền tối/vân vải thành chữ."""
    gray = prepare_image(source, "fast")
    scale = min(3.0, 2400 / max(gray.size), math.sqrt(8_000_000 / (gray.width * gray.height)))
    if scale > 1:
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)),
                           Image.Resampling.LANCZOS)
    # Chuẩn hóa nền cục bộ thay vì ngưỡng chung cho cả ảnh chụp.
    background = gray.filter(ImageFilter.GaussianBlur(12))
    binary = ImageChops.subtract(gray, background, offset=128).point(
        lambda value: 0 if value < 122 else 255)
    return ImageChops.lighter(binary, background.point(lambda value: 255 if value < 155 else 0))


def recognize_data(image, language, psm):
    return pytesseract.image_to_data(
        image, lang=language, config=f"--psm {psm}",
        output_type=pytesseract.Output.DICT, timeout=20)


def recognition_score(data):
    # Chữ dài, có độ tin cậy tốt đóng góp nhiều hơn biểu tượng/nhiễu.
    return sum(len(text.strip()) * float(confidence) / 100
               for text, confidence in zip(data["text"], data["conf"])
               if len(text.strip()) >= 2 and float(confidence) >= 45)


def data_to_text(data):
    lines = []
    previous = None
    for index, text in enumerate(data["text"]):
        if not text.strip():
            continue
        key = tuple(data[field][index] for field in ("block_num", "par_num", "line_num"))
        if key != previous:
            lines.append([])
            previous = key
        lines[-1].append(text.strip())
    return "\n".join(" ".join(line) for line in lines)


def read_image_details(path, language="vie+eng", mode="enhanced", auto_rotate=True, auto_crop=True):
    """OCR kèm vùng màn hình thực sự được đọc, cho giao diện web."""
    configure_tesseract()
    with Image.open(path) as source:
        # Áp dụng EXIF đúng một lần trước khi thử hướng chữ.
        source = ImageOps.exif_transpose(source)
        corners = None
        if mode == "enhanced" and auto_crop:
            source, corners = extract_screen(source)
        detected = corners is not None
        best_angle = 0
        best_score = None
        if mode == "enhanced" and auto_rotate:
            if detected:
                # Vùng đã cắt không còn nền vải: giữ ảnh xám để tránh làm đậm vết nứt.
                photo = prepare_image(source, "fast")
                scale = min(2.0, 2400 / max(photo.size))
                if scale > 1:
                    photo = photo.resize((round(photo.width * scale), round(photo.height * scale)),
                                         Image.Resampling.LANCZOS)
            else:
                photo = photo_text_image(source)
            originals = None
            if not detected:
                # Giữ phương án ảnh xám gốc: lọc nền có thể xóa chữ trên màn hình bị bóng.
                originals = prepare_image(source, "fast")
                scale = min(2.0, 2400 / max(originals.size))
                if scale > 1:
                    originals = originals.resize(
                        (round(originals.width * scale), round(originals.height * scale)),
                        Image.Resampling.LANCZOS)
            best_angle, best_data, best_score = 0, None, -1
            for angle in (0, 90, 180, 270):
                for candidate in ([photo, originals] if originals is not None else [photo]):
                    data = recognize_data(candidate.rotate(angle, expand=True), language, 11)
                    score = recognition_score(data)
                    if score > best_score:
                        best_angle, best_data, best_score = angle, data, score
            # So sánh với cách làm rõ chữ nhạt cũ ở cùng hướng đã chọn.
            image = (photo.rotate(best_angle, expand=True) if detected else
                     prepare_image(source.rotate(best_angle, expand=True), mode))
            normal_data = recognize_data(image, language, 3)
            if recognition_score(normal_data) >= best_score:
                best_score = recognition_score(normal_data)
                text = data_to_text(normal_data)
            else:
                text = data_to_text(best_data)
        else:
            image = prepare_image(source, "fast" if detected else mode)
            text = pytesseract.image_to_string(
                image, lang=language, config="--psm 3", timeout=90).strip()
        preview = None
        if detected:
            thumbnail = source.rotate(best_angle, expand=True).convert("RGB")
            thumbnail.thumbnail((520, 520))
            buffer = io.BytesIO()
            thumbnail.save(buffer, format="PNG")
            preview = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        warning = None
        if text and best_score is not None and best_score < 15:
            warning = "OCR chưa đọc đủ tin cậy. Thử cắt sát vùng chữ hoặc dùng ảnh gốc rõ hơn."
        return {"text": text, "screen_detected": detected, "screen_preview": preview,
                "warning": warning}


def read_image(path, language="vie+eng", mode="enhanced", auto_rotate=True, auto_crop=True):
    """Đọc ảnh và trả về chuỗi văn bản, mặc định tiếng Việt + Anh."""
    return read_image_details(path, language, mode, auto_rotate, auto_crop)["text"]


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Đọc chữ từ ảnh và lưu thành file .txt.")
    parser.add_argument("image", type=Path, help="Đường dẫn ảnh")
    parser.add_argument("-o", "--output", type=Path, help="File .txt đích; mặc định lưu cạnh ảnh")
    parser.add_argument("-l", "--lang", default="vie+eng", help="vie+eng (mặc định), vie hoặc eng")
    parser.add_argument("--mode", choices=["enhanced", "fast"], default="enhanced",
                        help="enhanced: làm rõ chữ nhỏ/nhạt (mặc định); fast: xử lý như bản cũ")
    parser.add_argument("--no-auto-rotate", action="store_true", help="Bỏ bước thử bốn hướng chữ")
    parser.add_argument("--no-auto-crop", action="store_true", help="Không tự cắt/nắn vùng màn hình")
    args = parser.parse_args()
    try:
        text = read_image(args.image, args.lang, args.mode, not args.no_auto_rotate, not args.no_auto_crop)
        output = args.output or args.image.with_suffix(".txt")
        # Báo lỗi nếu file đã có để tránh ghi đè dữ liệu.
        with output.open("x", encoding="utf-8") as stream:
            stream.write(text)
    except (OSError, RuntimeError, UnicodeError, pytesseract.TesseractError) as error:
        parser.exit(1, f"Lỗi: {error}\n")
    print(f"Đã lưu {len(text)} ký tự vào: {output}")
    if not text:
        print("Không tìm thấy chữ. Hãy thử ảnh rõ hơn hoặc chọn đúng ngôn ngữ.")


if __name__ == "__main__":
    main()
