"""Nhận và lưu ảnh người dùng chọn từ hội thoại Zalo."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
from urllib.request import Request, urlopen

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, send_file, url_for
from PIL import Image

from referral_code import read_referral_code
from quickcode_sync import (OCR_KEYS, QUICKCODE, QUICKCODE_ADDRESS, REFERRAL_CODE_FORMAT,
                            matching_rows, web_photo_counter_key)


intake = Blueprint("zalo_web_intake", __name__)
DB_PATH = Path(__file__).with_name("anh_zalo.sqlite3")
VN_TIME = timezone(timedelta(hours=7))
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
PAGE_SIZE = 50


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
    code = request.args.get("code", "").strip().upper()
    page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
    log_page = max(1, min(1_000_000, request.args.get("log_page", 1, type=int)))
    where = "sent_day = ?"
    params = [day]
    if code:
        where += " AND code = ?"
        params.append(code)
    with evidence_db() as db:
        scanned = db.execute("""
            SELECT photos.id, photos.sent_at, photos.sender, photos.code, web_quickcode.code AS queued_code
            FROM photos LEFT JOIN web_quickcode ON photos.id = web_quickcode.photo_id
            WHERE photos.sent_day = ? AND photos.code IS NOT NULL
            ORDER BY photos.id DESC LIMIT ? OFFSET ?
        """, (day, PAGE_SIZE + 1, (log_page - 1) * PAGE_SIZE)).fetchall()
        counts = db.execute("""
            SELECT code, COUNT(*) AS total FROM photos
            WHERE sent_day = ? AND code IS NOT NULL GROUP BY code ORDER BY total DESC, code
        """, (day,)).fetchall()
        rows = db.execute(f"""
            SELECT id, conversation, sender, sent_at, code,
                   CASE WHEN conversation_key LIKE 'zalo-web:%'
                        THEN substr(digest, 1, instr(digest || ':', ':') - 1) END AS zalo_photo_id,
                   CASE WHEN conversation_key LIKE 'zalo-web:%' THEN substr(sender_key, 10) END AS zalo_sender_id
            FROM photos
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
    credited_keys = {key for ref in refs for key in ref.get(OCR_KEYS, [])}
    scan_log = []
    for item in scanned[:PAGE_SIZE]:
        credited = web_photo_counter_key(item["id"]) in credited_keys
        changed = bool(item["queued_code"] and item["queued_code"] != item["code"])
        if quickcode_error:
            status = "Không đọc được QuickCode"
        elif credited:
            status = "Đã +1 theo mã " + item["queued_code"] if changed else "Đã +1"
        elif changed:
            status = "Chưa +1 cho mã đã sửa"
        elif not matches_by_code.get(item["code"]):
            status = "Không có mã khớp trong QuickCode"
        else:
            status = "Chờ đồng bộ" if item["queued_code"] else "Chưa +1"
        scan_log.append((item, status, bool(item["queued_code"] and not credited and not changed)))
    return render_template("zalo_web_intake.html", day=day, today=today.isoformat(),
                           comparison=comparison, scan_log=scan_log, log_page=log_page,
                           more_log=len(scanned) > PAGE_SIZE,
                           quickcode_error=quickcode_error, quickcode_url=QUICKCODE_ADDRESS + "/",
                           code=code, photos=rows[:PAGE_SIZE], page=page, more=len(rows) > PAGE_SIZE,
                           home=current_app.config["INTAKE_HOME"])

def sync_web_photo(photo_id):
    with evidence_db() as db:
        row = db.execute("""
            SELECT web_quickcode.code FROM web_quickcode JOIN photos ON photos.id = web_quickcode.photo_id
            WHERE photos.id = ? AND photos.code = web_quickcode.code
        """, (photo_id,)).fetchone()
    if row is None:
        return "not_queued"
    data = json.dumps({"id": photo_id, "code": row["code"]}).encode()
    call = Request(QUICKCODE_ADDRESS + "/api/quickcode/dem-anh", data=data, headers={
        "Content-Type": "application/json", "Origin": current_app.config["INTAKE_ORIGIN"],
    })
    try:
        with urlopen(call, timeout=2) as response:
            return "counted" if json.load(response)["matches"] else "unmatched"
    except (OSError, ValueError, KeyError):
        return "pending"


@intake.get("/api/nhan-anh/capabilities")
def intake_capabilities():
    return jsonify(scan_batch=True, thumbnail_guard=True)


@intake.post("/api/nhan-anh")
def scan():
    if request.headers.get("Origin") != current_app.config["INTAKE_ORIGIN"]:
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
    scan_batch = request.form.get("scan_batch", "")
    if scan_batch and (not source_id or not re.fullmatch(r"#OCR-[A-Z0-9]{12}", scan_batch)):
        return jsonify(error="Mã lượt quét không hợp lệ."), 400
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
    try:
        code = read_referral_code(BytesIO(image))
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
        if saved.rowcount and code:
            db.execute("INSERT INTO web_quickcode (photo_id, code) VALUES (?, ?)", (row["id"], code))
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
