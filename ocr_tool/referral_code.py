"""Kiểm tra ảnh có mã giới thiệu bằng OCR cục bộ."""

import argparse
from difflib import SequenceMatcher
from itertools import groupby
from math import sqrt
import re
import sys
import unicodedata

from PIL import Image, ImageFilter, ImageOps

from ocr import data_to_text, prepare_image, read_image, read_image_details, recognize_data
from quickcode_sync import CODE_TOKEN, nearest_known_referral_codes


REFERRAL_LABEL = re.compile(r"\b(?:gioi thieu|ma uu dai|ma nhan vien|ma rm)\b")
REFERRAL_SECTION = "thong tin gioi thieu"
REFERRAL_SECTION_FIELDS = {"dao sale", "ma gioi thieu", "nguoi gioi thieu"}
NUMERIC_CODE = re.compile(r"[0-9]{3,8}")
SHORT_LABEL_CODE = re.compile(r"(?:[A-Z]{2,5}|[A-Za-z][0-9]|[0-9][A-Za-z]|(?=[A-Za-z0-9]{3}$)(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9]+)")
REFERRER_HEADING = "nguoi gioi thieu cua toi"
REFERRER_PHONE = re.compile(r"0[0-9]{9}")
REFERRER_INFO_LABEL = re.compile(r"thong tin nguoi gioi thieu(?: neu co)?")
VIKKI_REFERRER_NAME = r"[^\W\d_]+(?:\s+[^\W\d_]+)+"
VIKKI_REFERRER_DETAILS = re.compile(rf"{VIKKI_REFERRER_NAME}\s*[-–—~=]?\s*([0-9]{{9}})\s*[>›]?")
SHORT_CODE = re.compile(r"[A-Za-z][0-9]{3,5}")
DASHED_CODE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")
LETTER_DASH_CODE = re.compile(r"[A-Z]{4,12}-[0-9]{1,3}")
SHB_CODE_MISREAD = re.compile(r"\$([0-9]{5})")
TPBANK_CODE = re.compile(r"\bD[0-9]{8}(?:PDT|TKD)[0-9]{6}\b", re.IGNORECASE)
NEARBY_LINES = 3


def normalize_label(text):
    decomposed = unicodedata.normalize("NFD", text.lower())
    unaccented = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z]+", unaccented))


def looks_like_code(token):
    if SHORT_CODE.fullmatch(token):
        return True
    if DASHED_CODE.fullmatch(token):
        return (6 <= len(token) <= 20 and any(char.isalpha() for char in token)
                and any(char.isdigit() for char in token))
    return (
        6 <= len(token) <= 20
        and token.isascii()
        and any(char.isalpha() for char in token)
        and sum(char.isdigit() for char in token) >= 2
    )


def code_on_line(line):
    tokens = re.findall(r"[^\W_]+(?:[-–—][^\W_]+)*", line)
    for token in tokens:
        token = token.replace("–", "-").replace("—", "-")
        if looks_like_code(token):
            return token

    # OCR đôi khi chèn khoảng trắng giữa hai phần của mã.
    for left, right in zip(tokens, tokens[1:]):
        if (any(char.isdigit() for char in left)
                and any(char.isdigit() for char in right)
                and looks_like_code(left + right)):
            return left + right
    return None


def find_vikki_referral_code(text):
    if not re.search(r"\bvikki\b", text, re.IGNORECASE):
        return None
    lines = [line.strip() for line in text.splitlines() if re.search(r"\w", line)]
    labels = [normalize_label(line) for line in lines]
    codes = set()
    for index, details in enumerate(lines[1:], 1):
        if (labels[index - 1] != "nguoi gioi thieu"
                or labels[index].startswith(("so can cuoc", "so the can cuoc", "so cmnd", "so cccd",
                                             "so dinh danh", "so chung minh"))):
            continue
        match = VIKKI_REFERRER_DETAILS.fullmatch(details)
        if match:
            codes.add(match[1])
        elif (re.fullmatch(VIKKI_REFERRER_NAME, details) and index + 1 < len(lines)
              and re.fullmatch(r"[0-9]{9}", lines[index + 1])):
            codes.add(lines[index + 1])
    return codes.pop() if len(codes) == 1 else None


def find_referral_section_code(lines, labels):
    codes = set()
    for index, label in enumerate(labels):
        if label != REFERRAL_SECTION:
            continue
        for position in range(index + 1, min(len(lines), index + 4)):
            value = lines[position].replace("–", "-").replace("—", "-")
            if NUMERIC_CODE.fullmatch(value) or SHORT_LABEL_CODE.fullmatch(value) or code_on_line(value) == value:
                codes.add(value.upper() if SHORT_LABEL_CODE.fullmatch(value) else value)
                break
            if labels[position] not in REFERRAL_SECTION_FIELDS and re.search(r"\w", value):
                break
    return codes.pop() if len(codes) == 1 else None


def find_referral_code(text):
    vikki_code = find_vikki_referral_code(text)
    if vikki_code:
        return vikki_code
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    labels = [normalize_label(line) for line in lines]
    section_code = find_referral_section_code(lines, labels)
    if section_code:
        return section_code
    candidates = []
    for index, label in enumerate(labels):
        if label == REFERRAL_SECTION:
            continue
        next_label = labels[index + 1] if index + 1 < len(labels) else ""
        label_end = index
        if not REFERRAL_LABEL.search(label):
            if REFERRAL_LABEL.search(next_label) or not REFERRAL_LABEL.search(f"{label} {next_label}"):
                continue
            label_end += 1
        start = max(0, index - NEARBY_LINES)
        end = min(len(lines), label_end + NEARBY_LINES + 1)
        for position in range(start, end):
            # In the referral field, the letter S can look like a dollar sign.
            shb = SHB_CODE_MISREAD.fullmatch(lines[position]) if position == label_end + 1 else None
            code = "S" + shb[1] if shb else code_on_line(lines[position])
            if code is None and position in (label_end, label_end + 1):
                # Mã chỉ gồm số phải nằm ngay sau nhãn hoặc đứng riêng trên dòng kế tiếp.
                value = lines[position]
                if position == label_end:
                    _, _, value = value.rpartition(":")
                value = value.strip()
                if NUMERIC_CODE.fullmatch(value):
                    code = value
                elif SHORT_LABEL_CODE.fullmatch(value):
                    code = value.upper()
            if code:
                distance = max(index - position, position - label_end, 0)
                candidates.append((distance, position < index, position, code))
    return min(candidates)[-1] if candidates else None


def has_referral_code(text):
    return find_referral_code(text) is not None


def find_vpbank_sale_code(text):
    if not re.search(r"\bvp\s*bank\b", text, re.IGNORECASE):
        return None
    lines = [line.strip() for line in text.splitlines() if re.search(r"\w", line)]
    codes = {value for label, value in zip(lines, lines[1:])
             if re.search(r"\bdao sale$", normalize_label(label)) and re.fullmatch(r"[0-9]{5}", value)}
    return codes.pop() if len(codes) == 1 else None


def reread_referrer_phone(gray, data, scale):
    """Đọc lại số bên phải hoặc ngay dưới nhãn người giới thiệu."""
    def line_key(index):
        return tuple(data[field][index] for field in ("block_num", "par_num", "line_num"))

    def box(index):
        return tuple(data[field][index] for field in ("left", "top", "width", "height"))

    words = [index for index, word in enumerate(data["text"]) if word.strip()]
    headings = []
    fields = []
    info_fields = []
    for _, line in groupby(words, key=line_key):
        labels = [index for index in line if normalize_label(data["text"][index])]
        label = normalize_label(" ".join(data["text"][index] for index in labels))
        is_info_field = REFERRER_INFO_LABEL.fullmatch(label)
        if label in {REFERRER_HEADING, "ma gioi thieu"} or is_info_field:
            boxes = [box(index) for index in labels]
            top = min(y for _, y, _, _ in boxes)
            bottom = max(y + height for _, y, _, height in boxes)
            if is_info_field:
                info_fields.append((min(x for x, _, _, _ in boxes), top, bottom))
            elif label == REFERRER_HEADING:
                headings.append((top, bottom))
            else:
                fields.append((max(x + width for x, _, width, _ in boxes), top, bottom))

    right_fields = []
    if len(headings) == 1:
        heading_top, heading_bottom = headings[0]
        right_fields = [(right, top, bottom) for right, top, bottom in fields
                        if heading_bottom <= top <= heading_bottom + 4 * (heading_bottom - heading_top)]
    if not right_fields and not info_fields:
        return None
    candidates = set()
    for index in words:
        if not re.fullmatch(r"[0-9]{9,11}", data["text"][index].strip()):
            continue
        x, y, width, height = box(index)
        beside = any(x >= right and top <= y + height / 2 <= bottom for right, top, bottom in right_fields)
        below = any(0 <= y - bottom <= bottom - top and abs(x - left) <= bottom - top
                    for left, top, bottom in info_fields)
        if beside or below:
            candidates.add((x, y, width, height))

    if len(candidates) != 1:
        return None
    x, y, width, height = candidates.pop()
    margin = height / 2
    left, top, right, bottom = (round(value / scale) for value in
                               (x - margin, y - margin, x + width + margin, y + height + margin))
    crop = gray.crop((max(0, left), max(0, top), min(gray.width, right), min(gray.height, bottom)))
    crop = ImageOps.autocontrast(crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS))
    clean = data_to_text(recognize_data(crop, "eng", 7))
    sharpened = crop.filter(ImageFilter.UnsharpMask(radius=2, percent=180, threshold=2))
    if REFERRER_PHONE.fullmatch(clean) and clean == data_to_text(recognize_data(sharpened, "eng", 7)):
        return clean
    return None


def reread_code_line(image, code, *, numeric=False):
    with Image.open(image) as source:
        gray = prepare_image(ImageOps.exif_transpose(source), "fast")
    gray.thumbnail((2400, 2400))
    data = recognize_data(gray, "vie+eng", 11)
    anchor_code = code
    if numeric:
        alternate = find_referral_code(data_to_text(data))
        if alternate and re.fullmatch(r"[0-9]{5}", alternate) and sum(
            original != observed for original, observed in zip(code, alternate)
        ) <= 1:
            anchor_code = alternate

    def similarity(text):
        if numeric:
            return int(text.strip() == anchor_code)
        token = re.sub(r"[^A-Z0-9-]", "", text.upper())
        return SequenceMatcher(None, code, token).ratio() if "-" in token else 0

    index = max(range(len(data["text"])), key=lambda i: similarity(data["text"][i]), default=None)
    if index is None or similarity(data["text"][index]) < 0.6:
        return code
    x, y, width, height = (data[field][index] for field in ("left", "top", "width", "height"))
    left_margin = height if numeric else 2 * height
    bottom_margin = height // 4 if numeric else height // 8
    crop = gray.crop((max(0, x - left_margin), max(0, y - height // 3),
                      min(gray.width, x + width + height), min(gray.height, y + height + bottom_margin)))
    crop = ImageOps.autocontrast(crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS))
    clean = data_to_text(recognize_data(crop, "eng", 7)).upper()
    binary = crop.point(lambda value: 0 if value < 140 else 255)
    confirmed = data_to_text(recognize_data(binary, "eng", 7)).upper()
    if numeric:
        if (clean == confirmed and re.fullmatch(r"[0-9]{5}", clean)
                and sum(a != b for a, b in zip(code, clean)) == 1):
            return clean
        return code
    if (clean == confirmed and LETTER_DASH_CODE.fullmatch(clean)
            and clean.rsplit("-", 1)[1] == code.rsplit("-", 1)[1] and similarity(clean) >= 0.7):
        return clean
    return code


def referral_views(image):
    with Image.open(image) as source:
        gray = prepare_image(source, "fast")
    scale = min(4, 2400 / max(gray.size), sqrt(8_000_000 / (gray.width * gray.height)))
    scaled = gray.resize((max(1, round(gray.width * scale)), max(1, round(gray.height * scale))),
                         Image.Resampling.LANCZOS) if scale != 1 else gray
    sharpened = scaled.filter(ImageFilter.UnsharpMask(radius=2, percent=180, threshold=2))
    return gray, scaled, sharpened, scale


def read_known_referral_code(image, codes, *, strict=True):
    if not codes:
        return None

    def tokens(text):
        text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", " ", text, flags=re.IGNORECASE)
        return set(CODE_TOKEN.findall(text.upper().replace("–", "-").replace("—", "-")))

    observed = tokens(read_image_details(image)["text"])
    found = codes & observed
    if not found:
        gray, scaled, sharpened, scale = referral_views(image)
        gray_data = recognize_data(scaled, "vie+eng", 11)
        sharp_data = recognize_data(sharpened, "vie+eng", 11)
        observed.update(tokens(data_to_text(gray_data)))
        observed.update(tokens(data_to_text(sharp_data)))
        found = codes & observed
        if not found:
            code = reread_referrer_phone(gray, sharp_data, scale)
            if code in codes:
                return code
            if code:
                observed.add(code)
            if not strict:
                found = nearest_known_referral_codes(observed, codes)
    return found.pop() if len(found) == 1 else None


def read_referral_code(image):
    result = read_image_details(image)
    primary_text = result["text"]
    tpbank_screen = re.search(r"\btp\s*bank\b", primary_text, re.IGNORECASE)
    code = find_referral_code(primary_text)
    if tpbank_screen and not (code and TPBANK_CODE.fullmatch(code)):
        complete_codes = set(TPBANK_CODE.findall(primary_text.upper()))
        if len(complete_codes) == 1:
            return complete_codes.pop()
    # Nếu vùng cắt bỏ sót nhãn hoặc mã, đọc lại toàn ảnh.
    if code is None and result["screen_detected"]:
        code = find_referral_code(read_image(image, auto_crop=False))
    if code and LETTER_DASH_CODE.fullmatch(code.upper()):
        return reread_code_line(image, code.upper())
    if code and re.fullmatch(r"[0-9]{5}", code) and re.search(r"\bSHB\b", result["text"], re.IGNORECASE):
        return reread_code_line(image, code, numeric=True)
    if code and re.fullmatch(r"[0-9]{3}G[0-9]{6}", code, re.IGNORECASE):
        # The full-page pass can add a spur to C on compressed screenshots.
        with Image.open(image) as source:
            gray = prepare_image(ImageOps.exif_transpose(source), "fast")
        gray.thumbnail((2400, 2400))
        expected = code[:3] + "C" + code[4:]
        sharpened = gray.filter(ImageFilter.UnsharpMask(radius=2, percent=180, threshold=2))
        if all(find_referral_code(data_to_text(recognize_data(view, "vie+eng", 11))) == expected
               for view in (gray, sharpened)):
            return expected
    # Only reconsider a numeric SHB result when a second pass confirms the
    # same five digits with an S prefix. Other numeric codes remain valid.
    possible_shb_prefix = (
        code is not None and re.fullmatch(r"5[0-9]{5}", code)
        and re.search(r"\bSHB\b", result["text"], re.IGNORECASE)
    )
    if code and not possible_shb_prefix:
        return code

    # Trên ảnh bị thu nhỏ, chữ màu xám của nhãn có thể mất trước dòng mã.
    gray, scaled, sharpened, scale = referral_views(image)
    data = recognize_data(sharpened, "vie+eng", 11)
    text = data_to_text(data)
    second_code = find_referral_code(text)
    if possible_shb_prefix:
        return second_code if second_code == "S" + code[1:] else code
    code = second_code
    if code:
        return code
    if re.search(r"\btp\s*bank\b", text + "\n" + result["text"], re.IGNORECASE):
        match = TPBANK_CODE.search(text)
        if match:
            return match.group()
    sale_code = find_vpbank_sale_code(text)
    if sale_code:
        gray_text = data_to_text(recognize_data(scaled, "vie+eng", 11))
        if find_vpbank_sale_code(gray_text) == sale_code:
            return sale_code
    code = reread_referrer_phone(gray, data, scale)
    if code is None and any(normalize_label(line) == REFERRER_HEADING
                            for line in (primary_text + "\n" + text).splitlines()):
        # Làm nét có thể làm hỏng chữ nhỏ của nhãn dù vẫn đọc đúng dãy số.
        code = reread_referrer_phone(gray, recognize_data(scaled, "vie+eng", 11), scale)
    return code


def referral_status(image):
    code = read_referral_code(image)
    return f"Có mã giới thiệu {code}" if code else "Không phát hiện mã giới thiệu"


def main():
    parser = argparse.ArgumentParser(description="Kiểm tra ảnh có mã giới thiệu.")
    parser.add_argument("image", help="Đường dẫn ảnh")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    print(referral_status(args.image))


if __name__ == "__main__":
    main()
