"""Quét mã giới thiệu trong thư mục ảnh đã tải từ Zalo."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sys

from PIL import Image
from pytesseract import TesseractError

from ocr import configure_tesseract
from referral_code import read_referral_code


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def main():
    parser = argparse.ArgumentParser(description="Quét mã giới thiệu trong cả thư mục ảnh.")
    parser.add_argument("folder", type=Path, help="Thư mục chứa ảnh đã tải về")
    args = parser.parse_args()
    folder = args.folder.resolve()
    if not folder.is_dir():
        parser.error(f"Không tìm thấy thư mục: {folder}")

    images = sorted(path for path in folder.rglob("*")
                    if path.suffix.lower() in IMAGE_EXTENSIONS and path.is_file())
    if not images:
        parser.error("Thư mục chưa có ảnh ở định dạng hỗ trợ (PNG, JPG, WebP, BMP, GIF, TIFF).")

    try:
        configure_tesseract()
    except RuntimeError as error:
        parser.exit(1, f"{error}\n")

    rows = []
    counts = Counter()
    for index, path in enumerate(images, start=1):
        name = path.relative_to(folder).as_posix()
        print(f"[{index}/{len(images)}] Đang quét {name}…", flush=True)
        try:
            code = read_referral_code(path)
        except (OSError, RuntimeError, ValueError, Image.DecompressionBombError, TesseractError) as error:
            print(f"  Lỗi xử lý ảnh: {error}", flush=True)
            rows.append({"file": name, "status": "error", "error": str(error)})
            continue
        if code:
            code = code.upper()
            counts[code] += 1
            print(f"  Có mã giới thiệu: {code}", flush=True)
        else:
            print("  Không phát hiện mã giới thiệu.", flush=True)
        rows.append({"file": name, "status": "found" if code else "not_found", "referral_code": code})

    errors = sum(row["status"] == "error" for row in rows)
    found = counts.total()
    report = {
        "total_images": len(images),
        "images_with_code": found,
        "images_without_detected_code": len(images) - found - errors,
        "errors": errors,
        "distinct_codes": len(counts),
        "code_counts": dict(counts.most_common()),
        "images": rows,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    output = folder / f"ket_qua_quet_thu_muc_{stamp}.json"
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"\n{len(images) - errors}/{len(images)} ảnh đã quét · {found} ảnh có mã · "
          f"{len(counts)} mã khác nhau · {errors} ảnh lỗi.")
    for code, count in counts.most_common():
        print(f"  {code} — {count} ảnh")
    print(f"Đã lưu báo cáo: {output}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    main()
