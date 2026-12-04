"""Nhận và lưu ảnh người dùng chọn từ hội thoại Zalo."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.request import Request, urlopen

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, send_file, url_for
from PIL import Image

from gemini_reader import GeminiReadError, read_codes
from referral_code import read_known_referral_code, read_referral_code
from quickcode_sync import (OCR_KEYS, QUICKCODE, QUICKCODE_ADDRESS, REFERRAL_CODE_FORMAT,
                            matching_rows, nearest_known_referral_codes, reverse_referral_index,
                            web_photo_counter_key)


intake = Blueprint("zalo_web_intake", __name__)
DB_PATH = Path(__file__).with_name("anh_zalo.sqlite3")
VN_TIME = timezone(timedelta(hours=7))
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
PAGE_SIZE = 50
OCR_MARKER_FORMAT = re.compile(r"#OCR-[A-Z0-9]{12}")
PHOTO_MARKER_SQL = """
    COALESCE(photo_scan_markers.marker,
        CASE WHEN photos.conversation_key LIKE 'zalo-web:%' AND instr(photos.digest, ':') > 0
             THEN substr(photos.digest, instr(photos.digest, ':') + 1) END)
"""


@contextmanager
def evidence_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photos (
                    id INTEGER PRIMARY KEY,
                    conversation TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    sent_day TEXT NOT NULL,
                    conversation_key TEXT NOT NULL,
                    sender_key TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    code TEXT,
                    mime TEXT NOT NULL,
                    image BLOB NOT NULL,
                    UNIQUE (sent_day, conversation_key, sender_key, digest)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS photos_day_code ON photos (sent_day, code)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_quickcode (
                    photo_id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS reverse_web_quickcode (photo_id INTEGER PRIMARY KEY)
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photo_scan_markers (photo_id INTEGER PRIMARY KEY, marker TEXT NOT NULL)
            """)
            yield connection
    finally:
        connection.close()


@intake.get("/nhan-anh")
def index():
    today = datetime.now(VN_TIME).date()
    try:
        day = date.fromisoformat(request.args.get("day", today.isoformat())).isoformat()
    except ValueError:
        abort(400)
    code = request.args.get("code", "").strip()
    page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
    log_page = max(1, min(1_000_000, request.args.get("log_page", 1, type=int)))
    where = "sent_day = ?"
    params = [day]
    scanned_where = "photos.sent_day = ? AND photos.code IS NOT NULL"
    scanned_params = [day]
    is_null_code = code.lower() in ("chưa tìm thấy mã", "chua tim thay ma", "chưa tìm thấy", "chua tim thay", "chưa có mã", "chua co ma", "chưa", "none", "null", "__none__")
    if is_null_code:
        where += " AND code IS NULL"
        scanned_where += " AND 0"
        limit_scanned = 0
        offset_scanned = 0
    elif code:
        search_pattern = "%" + "%".join(code.split()) + "%"
        where += " AND (code LIKE ? OR sender LIKE ?)"
        params.extend([search_pattern, search_pattern])
        scanned_where += " AND (photos.code LIKE ? OR photos.sender LIKE ?)"
        scanned_params.extend([search_pattern, search_pattern])
        limit_scanned = 10000
        offset_scanned = 0
    else:
        limit_scanned = PAGE_SIZE + 1
        offset_scanned = (log_page - 1) * PAGE_SIZE
    with evidence_db() as db:
        scanned = db.execute(f"""
            SELECT photos.id, photos.sent_at, photos.sender, photos.code, web_quickcode.code AS queued_code,
                   CASE WHEN photos.conversation_key LIKE 'zalo-web:g%' THEN photos.conversation END AS group_name,
                   {PHOTO_MARKER_SQL} AS ocr_marker,
                   reverse_web_quickcode.photo_id IS NOT NULL AS reverse_lookup
            FROM photos LEFT JOIN web_quickcode ON photos.id = web_quickcode.photo_id
            LEFT JOIN reverse_web_quickcode ON photos.id = reverse_web_quickcode.photo_id
            LEFT JOIN photo_scan_markers ON photos.id = photo_scan_markers.photo_id
            WHERE {scanned_where}
            ORDER BY photos.id DESC LIMIT ? OFFSET ?
        """, (*scanned_params, limit_scanned, offset_scanned)).fetchall()
        counts = db.execute("""
            SELECT code, COUNT(*) AS total FROM photos
            WHERE sent_day = ? AND code IS NOT NULL GROUP BY code ORDER BY total DESC, code
        """, (day,)).fetchall()
        rows = db.execute(f"""
            SELECT id, conversation, sender, sent_at, code,
                   {PHOTO_MARKER_SQL} AS ocr_marker,
                   CASE WHEN conversation_key LIKE 'zalo-web:%'
                        THEN substr(digest, 1, instr(digest || ':', ':') - 1) END AS zalo_photo_id,
                   CASE WHEN conversation_key LIKE 'zalo-web:%' THEN substr(sender_key, 10) END AS zalo_sender_id
            FROM photos LEFT JOIN photo_scan_markers ON photos.id = photo_scan_markers.photo_id
            WHERE {where} ORDER BY sent_at DESC, id DESC LIMIT ? OFFSET ?
        """, (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    try:
        refs = QUICKCODE.read()
        strict = QUICKCODE.strict_matching()
        quickcode_error = False
    except (OSError, ValueError):
        refs = []
        strict = True
        quickcode_error = True
    comparison = [
        (item, matching_rows(refs, item["code"], strict))
        for item in counts
    ]
    matches_by_code = {item["code"]: matches for item, matches in comparison}
    exact_index = reverse_referral_index(refs)
    credited_keys = {key for ref in refs for key in ref.get(OCR_KEYS, [])}
    scan_log = []
    for item in (scanned if code else scanned[:PAGE_SIZE]):
        credited = web_photo_counter_key(item["id"]) in credited_keys
        changed = bool(item["queued_code"] and item["queued_code"] != item["code"])
        matched = (len(exact_index.get(item["code"], [])) == 1 if item["reverse_lookup"]
                   else bool(matches_by_code.get(item["code"])))
        if quickcode_error:
            status = "Không đọc được QuickCode"
        elif credited:
            status = "Đã +1 theo mã " + item["queued_code"] if changed else "Đã +1"
        elif changed:
            status = "Chưa +1 cho mã đã sửa"
        elif not matched:
            status = "Không có mã khớp trong QuickCode"
        else:
            status = "Chờ đồng bộ" if item["queued_code"] else "Chưa +1"
        scan_log.append((item, status, bool(item["queued_code"] and not credited and not changed)))
    return render_template("zalo_web_intake.html", day=day, today=today.isoformat(),
                           comparison=comparison, scan_log=scan_log, log_page=log_page,
                           more_log=False if code else len(scanned) > PAGE_SIZE,
                           quickcode_error=quickcode_error, quickcode_url=QUICKCODE_ADDRESS + "/",
                           code=code, photos=rows[:PAGE_SIZE], page=page, more=len(rows) > PAGE_SIZE,
                           home=current_app.config["INTAKE_HOME"])

def sync_web_photo(photo_id):
    with evidence_db() as db:
        row = db.execute("""
            SELECT web_quickcode.code, reverse_web_quickcode.photo_id IS NOT NULL AS reverse_lookup
            FROM web_quickcode JOIN photos ON photos.id = web_quickcode.photo_id
            LEFT JOIN reverse_web_quickcode ON photos.id = reverse_web_quickcode.photo_id
            WHERE photos.id = ? AND photos.code = web_quickcode.code
        """, (photo_id,)).fetchone()
    if row is None:
        return "not_queued"
    data = json.dumps({"id": photo_id, "code": row["code"]}).encode()
    endpoint = "/api/quickcode/dem-anh-doc-nguoc" if row["reverse_lookup"] else "/api/quickcode/dem-anh"
    call = Request(QUICKCODE_ADDRESS + endpoint, data=data, headers={
        "Content-Type": "application/json", "Origin": current_app.config["INTAKE_ORIGIN"],
    })
    try:
        with urlopen(call, timeout=2) as response:
            return "counted" if json.load(response)["matches"] else "unmatched"
    except (OSError, ValueError, KeyError):
        return "pending"


@intake.get("/api/nhan-anh/capabilities")
def intake_capabilities():
    return jsonify(scan_batch=True, thumbnail_guard=True, reverse_lookup=True, reverse_soft_matching=True,
                   extension_upload=current_app.config.get("INTAKE_EXTENSION_UPLOAD", False))


def save_photo_marker(db, photo_id, marker):
    if marker:
        db.execute("""
            INSERT INTO photo_scan_markers (photo_id, marker) VALUES (?, ?)
            ON CONFLICT (photo_id) DO NOTHING
        """, (photo_id, marker))


@intake.post("/api/nhan-anh")
def scan():
    origin = request.headers.get("Origin", "")
    extension_upload = (
        current_app.config.get("INTAKE_EXTENSION_UPLOAD", False)
        and request.host == "127.0.0.1:5000"
        and re.fullmatch(r"chrome-extension://[a-p]{32}", origin)
        and request.headers.get("X-Zalo-OCR-Extension") == "1"
    )
    if origin != current_app.config["INTAKE_ORIGIN"] and not extension_upload:
        return jsonify(error="Hãy gửi ảnh từ trang nhận ảnh cục bộ."), 403
    sender = request.form.get("sender", "").strip()
    conversation = request.form.get("conversation", "").strip()
    if not sender or not conversation or max(len(sender), len(conversation)) > 200:
        return jsonify(error="Hãy nhập tên người gửi và tên nhóm hoặc cuộc trò chuyện."), 400
    now = datetime.now(VN_TIME)
    try:
        sent = datetime.strptime(request.form.get("sent_at", ""), "%Y-%m-%dT%H:%M").replace(tzinfo=VN_TIME)
    except ValueError:
        return jsonify(error="Hãy nhập ngày giờ gửi gốc trên Zalo."), 400
    source_id = request.form.get("zalo_photo_id", "")
    if extension_upload and not source_id:
        return jsonify(error="Thiếu ID ảnh Zalo."), 400
    scan_batch = request.form.get("scan_batch", "")
    closing_marker = request.form.get("closing_marker", "")
    reverse = request.form.get("reverse_lookup") == "true"
    reverse_matching = request.form.get("reverse_matching", "strict")
    if reverse_matching not in ("strict", "soft") or (not reverse and reverse_matching == "soft"):
        return jsonify(error="Chế độ so khớp Đọc ngược không hợp lệ."), 400
    if reverse and not scan_batch:
        return jsonify(error="Chế độ Đọc ngược cần mã lượt quét Zalo."), 400
    if scan_batch and (not source_id or not OCR_MARKER_FORMAT.fullmatch(scan_batch)):
        return jsonify(error="Mã lượt quét không hợp lệ."), 400
    if closing_marker and (not source_id or not OCR_MARKER_FORMAT.fullmatch(closing_marker)):
        return jsonify(error="Mốc #OCR không hợp lệ."), 400
    if not source_id and sent > now:
        return jsonify(error="Giờ gửi đang ở tương lai. Hãy kiểm tra AM/PM và giờ gửi gốc."), 400
    if not source_id and sent.date() != now.date():
        return jsonify(error="Ảnh tải thủ công phải có giờ gửi gốc trong hôm nay."), 400
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return jsonify(error="Hãy chọn ảnh từ Zalo."), 400
    image = upload.read()
    day = sent.date().isoformat()
    if source_id:
        source = re.fullmatch(r"([0-9]{13})\.([1-9][0-9]{0,24})\.(g?[1-9][0-9]{0,24})", source_id)
        if source is None or (not source[3].startswith("g") and source[3] != source[2]):
            return jsonify(error="ID ảnh Zalo không hợp lệ."), 400
        source_time = datetime.fromtimestamp(int(source[1]) / 1000, VN_TIME)
        if source_time > now + timedelta(minutes=2):
            return jsonify(error="Giờ gửi ảnh Zalo vượt quá giờ máy hơn 2 phút."), 400
        if source_time.replace(second=0, microsecond=0) != sent:
            return jsonify(error="Giờ gửi không khớp với ảnh Zalo."), 400
        chat_key = f"zalo-web:{source[3]}"
        sender_key = f"zalo-web:{source[2]}"
        key = (day, chat_key, sender_key, f"{source_id}:{scan_batch}" if scan_batch else source_id)
    else:
        key = (day, " ".join(conversation.casefold().split()), " ".join(sender.casefold().split()),
               sha256(image).hexdigest())
    select_photo = """
        SELECT id, code FROM photos
        WHERE sent_day = ? AND conversation_key = ? AND sender_key = ? AND digest = ?
    """
    if not scan_batch:
        with evidence_db() as db:
            previous = db.execute(select_photo, key).fetchone()
            if previous:
                save_photo_marker(db, previous["id"], closing_marker)
        if previous:
            return jsonify(id=previous["id"], code=previous["code"], duplicate=True,
                           quickcode=sync_web_photo(previous["id"]) if previous["code"] else None)

    try:
        with Image.open(BytesIO(image)) as source:
            mime = IMAGE_TYPES.get(source.format)
            if mime is None:
                return jsonify(error="Chỉ hỗ trợ ảnh PNG, JPG và WebP."), 400
            if scan_batch and max(source.size) <= 320:
                width, height = source.size
                return jsonify(thumbnail=True, error=f"Ảnh từ Zalo chỉ có {width} × {height} px. "
                               "Mở ảnh trong Zalo để tải bản rõ hơn hoặc gửi lại ảnh dưới dạng tệp."), 422
            source.verify()
    except (OSError, ValueError, Image.DecompressionBombError):
        return jsonify(error="File ảnh bị lỗi hoặc vượt giới hạn kích thước."), 400
    if reverse:
        try:
            code_index = reverse_referral_index(QUICKCODE.read())
        except (OSError, ValueError):
            return jsonify(error="Chưa đọc được QuickCode.json để đối chiếu mã."), 503
    try:
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if gemini_key:
            codes = read_codes(image, mime, gemini_key, reverse=reverse)
            if reverse:
                exact = codes.intersection(code_index)
                codes = exact if exact or reverse_matching == "strict" else nearest_known_referral_codes(codes, code_index)
            code = next(iter(codes)) if len(codes) == 1 else None
            if reverse and code is not None and len(code_index[code]) != 1:
                code = None
        elif reverse:
            code = read_known_referral_code(BytesIO(image), code_index.keys(), strict=reverse_matching == "strict")
            if len(code_index.get(code, [])) != 1:
                code = None
        else:
            code = read_referral_code(BytesIO(image))
    except GeminiReadError as error:
        return jsonify(error=str(error)), error.status
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError):
        return jsonify(error="OCR chưa đọc được ảnh. Bạn có thể thử lại."), 422
    code = code.upper() if code else None
    with evidence_db() as db:
        saved = db.execute("""
            INSERT INTO photos (sent_day, conversation_key, sender_key, digest, conversation,
                                sender, sent_at, code, mime, image)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (sent_day, conversation_key, sender_key, digest) DO NOTHING
        """, (*key, conversation, sender, sent.isoformat(timespec="minutes"), code, mime, image))
        row = db.execute(select_photo, key).fetchone()
        save_photo_marker(db, row["id"], closing_marker)
        if saved.rowcount and code:
            db.execute("INSERT INTO web_quickcode (photo_id, code) VALUES (?, ?)", (row["id"], code))
            if reverse:
                db.execute("INSERT INTO reverse_web_quickcode (photo_id) VALUES (?)", (row["id"],))
    return jsonify(id=row["id"], code=row["code"], duplicate=not scan_batch and not bool(saved.rowcount),
                   quickcode=sync_web_photo(row["id"]) if row["code"] else None)


@intake.post("/nhan-anh/dong-bo/<int:photo_id>")
def retry_quickcode(photo_id):
    if request.headers.get("Origin") != current_app.config["INTAKE_ORIGIN"]:
        abort(403)
    with evidence_db() as db:
        photo = db.execute("SELECT sent_day FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if photo is None:
        abort(404)
    sync_web_photo(photo_id)
    return redirect(url_for(".index", day=photo["sent_day"], _anchor="scan-log"), code=303)


@intake.post("/nhan-anh/sua-ma/<int:photo_id>")
def correct_code(photo_id):
    if request.headers.get("Origin") != current_app.config["INTAKE_ORIGIN"]:
        abort(403)
    code = request.form.get("code", "").strip().upper()
    if code and not REFERRAL_CODE_FORMAT.fullmatch(code):
        abort(400, "Nhập mã dài 4–20 ký tự, gồm chữ, số hoặc gạch nối giữa các phần.")
    with evidence_db() as db:
        row = db.execute("UPDATE photos SET code = ? WHERE id = ? RETURNING sent_day",
                         (code or None, photo_id)).fetchone()
    if row is None:
        abort(404)
    return redirect(url_for(".index", day=row["sent_day"]), code=303)


@intake.get("/nhan-anh/bang-chung/<int:photo_id>")
def evidence(photo_id):
    with evidence_db() as db:
        row = db.execute("SELECT image, mime FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if row is None:
        abort(404)
    response = send_file(BytesIO(row["image"]), mimetype=row["mime"], etag=False, conditional=False)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
