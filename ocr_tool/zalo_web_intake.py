"""Nhận và lưu ảnh người dùng chọn từ hội thoại Zalo."""

from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
import time
from urllib.request import Request, urlopen

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, send_file, url_for
from PIL import Image

from gemini_reader import ENDPOINT, MAX_IMAGE_BYTES, MAX_READER_DEBUG_CHARS, GeminiReadError, read_codes
from openai_reader import OPENAI_ENDPOINT, read_openai_codes
from referral_code import read_known_referral_code, read_referral_code
from quickcode_sync import (NOTICE_CYCLE, OCR_KEYS, QUICKCODE, QUICKCODE_ADDRESS, REFERRAL_CODE_FORMAT,
                            branch_referral_index, matching_rows, nearest_known_referral_codes, normalize_branch, reverse_referral_index,
                            web_photo_counter_key)


intake = Blueprint("zalo_web_intake", __name__)
DB_PATH = Path(os.environ.get("SCAN_DATA_DIR", Path(__file__).parent)) / "anh_zalo.sqlite3"
VN_TIME = timezone(timedelta(hours=7))
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
PAGE_SIZE = 20
OCR_MARKER_FORMAT = re.compile(r"#OCR-(?:[A-Z0-9]{12}|[0-9]{6}-[A-Z0-9]{1,40}-[A-Z0-9]{2})")
PHOTO_MARKER_SQL = """
    COALESCE(photo_scan_markers.marker,
        CASE WHEN photos.conversation_key LIKE 'zalo-web:%' AND instr(photos.digest, ':') > 0
             THEN substr(photos.digest, instr(photos.digest, ':') + 1) END)
"""
NEXT_PHOTO_ID_SQL = """MAX(
    COALESCE((SELECT MAX(id) FROM photos), 0),
    COALESCE((SELECT last_id FROM photo_id_watermark WHERE slot = 1), 0)
) + 1"""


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
                CREATE TABLE IF NOT EXISTS photo_id_watermark (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1), last_id INTEGER NOT NULL
                )
            """)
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
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photo_jobs (
                    photo_id INTEGER PRIMARY KEY, batch TEXT NOT NULL, source_id TEXT NOT NULL,
                    matching TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL DEFAULT 0,
                    error TEXT, UNIQUE (batch, source_id)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS photo_jobs_pending ON photo_jobs (state, available_at)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photo_ai_results (
                    photo_id INTEGER PRIMARY KEY, codes TEXT NOT NULL, sources TEXT NOT NULL, flags TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photo_branch_targets (
                    photo_id INTEGER PRIMARY KEY, branch TEXT NOT NULL, record_id TEXT NOT NULL, name TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS photo_local_ocr (photo_id INTEGER PRIMARY KEY, codes TEXT NOT NULL)
            """)
            connection.execute("""
                CREATE VIEW IF NOT EXISTS ocr_photo_codes AS
                SELECT id AS photo_id, code FROM photos WHERE code IS NOT NULL
                UNION
                SELECT photo_id, candidate.value FROM photo_ai_results, json_each(photo_ai_results.codes) candidate
                WHERE candidate.key > 0
            """)
            connection.execute("CREATE TABLE IF NOT EXISTS notice_groups (chat_id TEXT PRIMARY KEY)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS quickcode_notices (
                    chat_id TEXT NOT NULL, record_id TEXT NOT NULL, state TEXT NOT NULL,
                    claim TEXT, cycle INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (chat_id, record_id)
                )
            """)
            if "cycle" not in {row["name"] for row in connection.execute("PRAGMA table_info(quickcode_notices)")}:
                try:
                    connection.execute("ALTER TABLE quickcode_notices ADD COLUMN cycle INTEGER NOT NULL DEFAULT 0")
                except sqlite3.OperationalError:
                    if "cycle" not in {row["name"] for row in connection.execute("PRAGMA table_info(quickcode_notices)")}:
                        raise
            connection.execute("""
                CREATE TABLE IF NOT EXISTS scan_events (
                    id INTEGER PRIMARY KEY, happened TEXT NOT NULL, kind TEXT NOT NULL,
                    subject TEXT NOT NULL, item TEXT NOT NULL, detail TEXT NOT NULL
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS scan_events_subject ON scan_events (subject, id)")
            connection.execute("CREATE INDEX IF NOT EXISTS scan_events_item ON scan_events (subject, item, id)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS scan_progress (
                    batch TEXT PRIMARY KEY, updated TEXT NOT NULL, phase TEXT NOT NULL,
                    total INTEGER NOT NULL, filtered INTEGER NOT NULL, selected INTEGER NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS scan_photo_gaps (
                    batch TEXT NOT NULL, source_id TEXT NOT NULL, position INTEGER NOT NULL,
                    sent_day TEXT NOT NULL, stage TEXT NOT NULL, updated TEXT NOT NULL,
                    PRIMARY KEY (batch, source_id)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS scan_ocr_text (
                    batch TEXT NOT NULL, source_id TEXT NOT NULL, sent_day TEXT NOT NULL, raw TEXT NOT NULL,
                    PRIMARY KEY (batch, source_id)
                )
            """)
            yield connection
    finally:
        connection.close()


def audit_event(db, kind, subject, item="", detail=""):
    db.execute("INSERT INTO scan_events (happened, kind, subject, item, detail) VALUES (?, ?, ?, ?, ?)",
               (datetime.now(VN_TIME).isoformat(timespec="seconds"), kind, subject, str(item), detail))

def debug_text(value):
    return value[:MAX_READER_DEBUG_CHARS].encode("utf-8", errors="replace").decode("utf-8")


@intake.get("/admin/nhat-ky")
def admin_audit():
    if not current_app.config.get("AUTH_ACCOUNTS_ENABLED"):
        abort(404)
    subject = request.args.get("q", "").strip()[:100]
    sections = ("batches", "gaps", "jobs", "notices", "events")
    page_numbers = {name + "_page": max(1, min(1_000_000, request.args.get(name + "_page", 1, type=int)))
                    for name in sections}

    def page_params(name):
        return PAGE_SIZE + 1, (page_numbers[name + "_page"] - 1) * PAGE_SIZE

    with evidence_db() as db:
        batches = db.execute("""
            SELECT s.*, (SELECT COUNT(*) FROM photo_jobs j WHERE j.batch=s.batch) AS received
            FROM scan_progress s WHERE ? = '' OR s.batch = ?
            ORDER BY updated DESC, batch DESC LIMIT ? OFFSET ?
        """, (subject, subject, *page_params("batches"))).fetchall()
        gaps = db.execute("""
            SELECT g.*, t.raw AS raw_ocr FROM scan_photo_gaps g
            LEFT JOIN scan_ocr_text t ON t.batch=g.batch AND t.source_id=g.source_id
            WHERE (? = '' OR g.batch = ?)
            AND NOT EXISTS (SELECT 1 FROM photo_jobs j WHERE j.batch=g.batch AND j.source_id=g.source_id)
            ORDER BY updated DESC, batch DESC, position LIMIT ? OFFSET ?
        """, (subject, subject, *page_params("gaps"))).fetchall()
        events = db.execute("""
            SELECT * FROM scan_events WHERE ? = '' OR subject = ? ORDER BY id DESC LIMIT ? OFFSET ?
        """, (subject, subject, *page_params("events"))).fetchall()
        jobs = db.execute("""
            SELECT j.batch, j.state, j.source_id, j.photo_id, j.attempts, j.error, j.matching,
                   p.sender, p.conversation, p.code, length(p.image) AS bytes,
                   a.sources, a.codes, a.flags, local.codes AS local_codes, t.raw AS raw_ocr, branch.name AS branch_name
            FROM photo_jobs j JOIN photos p ON p.id = j.photo_id
            LEFT JOIN photo_ai_results a ON a.photo_id=j.photo_id
            LEFT JOIN photo_branch_targets branch ON branch.photo_id=j.photo_id
            LEFT JOIN photo_local_ocr local ON local.photo_id=j.photo_id
            LEFT JOIN scan_ocr_text t ON t.batch=j.batch AND t.source_id=j.source_id
            WHERE ? = '' OR j.batch = ? ORDER BY j.photo_id DESC LIMIT ? OFFSET ?
        """, (subject, subject, *page_params("jobs"))).fetchall()
        notices = db.execute("""
            SELECT chat_id, record_id, state FROM quickcode_notices
            WHERE state NOT IN ('baseline', 'released') AND (? = '' OR chat_id = ?)
            ORDER BY rowid DESC LIMIT ? OFFSET ?
        """, (subject, subject, *page_params("notices"))).fetchall()
    rows_by_section = dict(batches=batches, gaps=gaps, jobs=jobs, notices=notices, events=events)
    pages = {}
    for name, rows in rows_by_section.items():
        field = name + "_page"
        number = page_numbers[field]
        links = {direction: url_for(".admin_audit", q=subject, _anchor=name, **{**page_numbers, field: target})
                 for direction, target, available in (("prev", number - 1, number > 1),
                                                       ("next", number + 1, len(rows) > PAGE_SIZE)) if available}
        pages[name] = dict(number=number, **links)
    display = {name: rows[:PAGE_SIZE] for name, rows in rows_by_section.items()}
    display["jobs"] = []
    for job in jobs[:PAGE_SIZE]:
        sources = json.loads(job["sources"] or "[]")
        if job["local_codes"] is not None and not any(source["name"] == "OCR máy khách" for source in sources):
            sources.append({"name": "OCR máy khách", "codes": json.loads(job["local_codes"]), "pending": True})
        display["jobs"].append(dict(job, sources=sources, codes=json.loads(job["codes"] or "[]"),
                                    flags=json.loads(job["flags"] or "[]")))
    return render_template("admin_audit.html", pages=pages, subject=subject, **display)


def erase_ocr_records(db, start, end):
    db.execute("DELETE FROM scan_ocr_text WHERE sent_day BETWEEN ? AND ?", (start, end))
    removed_gaps = db.execute("DELETE FROM scan_photo_gaps WHERE sent_day BETWEEN ? AND ?", (start, end)).rowcount
    db.execute("CREATE TEMP TABLE erase_photos (id INTEGER PRIMARY KEY, batch TEXT)")
    removed = db.execute("""
        INSERT INTO erase_photos
        SELECT photos.id, photo_jobs.batch FROM photos LEFT JOIN photo_jobs ON photo_jobs.photo_id = photos.id
        WHERE sent_day BETWEEN ? AND ? AND (photo_jobs.state IS NULL OR photo_jobs.state NOT IN ('queued', 'syncing'))
    """, (start, end)).rowcount
    if not removed:
        return removed_gaps
    # QuickCode identifies credited images by photo ID, so erased IDs must never be reused.
    db.execute("""
        INSERT INTO photo_id_watermark VALUES (1, (SELECT MAX(id) FROM photos))
        ON CONFLICT (slot) DO UPDATE SET last_id = MAX(last_id, excluded.last_id)
    """)
    db.execute("""
        DELETE FROM scan_events WHERE kind IN ('received', 'gemini_requested', 'gemini_result', 'gemini_read',
            'no_code', 'counted', 'unmatched', 'needs_review', 'failed', 'retry')
        AND (subject, item) IN (SELECT batch, CAST(id AS TEXT) FROM erase_photos WHERE batch IS NOT NULL)
    """)
    for table in ("web_quickcode", "reverse_web_quickcode", "photo_scan_markers", "photo_ai_results", "photo_branch_targets",
                  "photo_local_ocr", "photo_jobs"):
        db.execute(f"DELETE FROM {table} WHERE photo_id IN (SELECT id FROM erase_photos)")
    db.execute("""
        DELETE FROM scan_progress WHERE batch IN (SELECT batch FROM erase_photos)
        AND NOT EXISTS (SELECT 1 FROM photo_jobs WHERE photo_jobs.batch = scan_progress.batch)
    """)
    db.execute("DELETE FROM photos WHERE id IN (SELECT id FROM erase_photos)")
    return removed + removed_gaps


@intake.route("/admin/anh", methods=["GET", "POST"])
def admin_photos():
    if not current_app.config.get("AUTH_ACCOUNTS_ENABLED"):
        abort(404)
    can_delete = g.auth_user["role"] == "admin"
    today = datetime.now(VN_TIME).date().isoformat()
    params = request.form if request.method == "POST" else request.args
    try:
        selected = date.fromisoformat(params.get("day", today))
    except (TypeError, ValueError):
        abort(400)
    period = params.get("period", "day")
    if period not in {"day", "week", "month"} or selected.isoformat() > today:
        abort(400)
    first_day = last_day = selected
    if period == "week":
        first_day = selected - timedelta(days=selected.weekday())
        last_day = first_day + timedelta(days=6)
    elif period == "month":
        first_day = selected.replace(day=1)
        last_day = selected.replace(day=monthrange(selected.year, selected.month)[1])
    bounds = first_day.isoformat(), last_day.isoformat()
    day = selected.isoformat()
    with evidence_db() as db:
        if request.method == "POST":
            if not can_delete:
                abort(403)
            current_app.extensions["check_account_csrf"]()
            action = request.form.get("action", "images")
            if request.form.get("confirm") != "yes" or action not in {"images", "records"}:
                abort(400, "Hãy xác nhận thao tác xóa trong khoảng đã chọn.")
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE")
            if action == "records":
                removed = erase_ocr_records(db, *bounds)
            else:
                removed = db.execute("""
                    UPDATE photos SET image = X''
                    WHERE sent_day BETWEEN ? AND ? AND length(image) > 0 AND NOT EXISTS (
                        SELECT 1 FROM photo_jobs WHERE photo_id = photos.id AND state IN ('queued', 'syncing')
                    )
                """, bounds).rowcount
            if removed:
                kind = "ocr_records_deleted" if action == "records" else "images_deleted"
                description = "bản ghi OCR" if action == "records" else "tệp ảnh"
                audit_event(db, kind, " – ".join(dict.fromkeys(bounds)), g.auth_user["username"],
                            f"Đã xóa {removed} {description}.")
            return redirect(url_for(".admin_photos", day=day, period=period, removed=removed, action=action), code=303)
        page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
        summary = db.execute("""
            SELECT COUNT(*) AS records, COUNT(photo_jobs.photo_id) AS pending,
                   COUNT(CASE WHEN length(image) > 0 THEN 1 END) AS total,
                   COUNT(CASE WHEN length(image) > 0 AND photo_jobs.photo_id IS NOT NULL THEN 1 END) AS pending_images
            FROM photos LEFT JOIN photo_jobs ON photo_jobs.photo_id = photos.id
                AND photo_jobs.state IN ('queued', 'syncing')
            WHERE sent_day BETWEEN ? AND ?
        """, bounds).fetchone()
        photos = db.execute("""
            SELECT id, sender, conversation, sent_at, code, length(image) AS bytes
            FROM photos WHERE sent_day BETWEEN ? AND ? AND length(image) > 0
            ORDER BY sent_at DESC, id DESC LIMIT ? OFFSET ?
        """, (*bounds, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    return render_template("admin_photos.html", day=day, today=today, period=period, first_day=first_day, last_day=last_day,
                           summary=summary, removed_action=request.args.get("action"),
                           photos=photos[:PAGE_SIZE], page=page, more=len(photos) > PAGE_SIZE,
                           can_delete=can_delete, removed=request.args.get("removed", type=int) if can_delete else None)


@intake.get("/nhan-anh/caution")
def caution():
    if not current_app.config.get("INTAKE_QUEUE_UPLOAD"):
        abort(404)
    today = datetime.now(VN_TIME).date().isoformat()
    try:
        day = date.fromisoformat(request.args.get("day", today)).isoformat()
    except ValueError:
        abort(400)
    categories = {
        "all": "Tất cả",
        "error": "Lỗi xử lý",
        "uncertain": "Chưa chắc chắn",
        "unmatched": "Không khớp QuickCode",
        "no_code": "Không đọc ra mã",
    }
    category = request.args.get("category", "all")
    if category not in categories:
        abort(400)
    page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
    with evidence_db() as db:
        rows = db.execute("""
            WITH flagged AS (
                SELECT photos.id, sender, conversation, sent_at, batch, state, jobs.error,
                       length(image) > 0 AS has_image, COALESCE(codes, '[]') AS codes,
                       COALESCE(sources, '[]') AS sources, COALESCE(flags, '[]') AS flags,
                       CASE
                           WHEN state = 'failed' OR jobs.error IS NOT NULL
                                OR EXISTS (SELECT 1 FROM json_each(a.sources) source
                                           WHERE json_extract(source.value, '$.error') IS NOT NULL) THEN 'error'
                           WHEN state IN ('unmatched', 'no_code') THEN state
                           WHEN state = 'needs_review' OR a.flags <> '[]' THEN 'uncertain'
                       END AS category
                FROM photos JOIN photo_jobs jobs ON jobs.photo_id=photos.id
                LEFT JOIN photo_ai_results a ON a.photo_id=photos.id
                WHERE sent_day=?
            )
            SELECT * FROM flagged WHERE category IS NOT NULL AND (? = 'all' OR category = ?)
            ORDER BY id DESC LIMIT ? OFFSET ?
        """, (day, category, category, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    cases = [dict(row, **{field: json.loads(row[field]) for field in ("codes", "sources", "flags")}) for row in rows[:PAGE_SIZE]]
    return render_template("ocr_caution.html", cases=cases, day=day, today=today, category=category,
                           categories=categories, page=page, more=len(rows) > PAGE_SIZE)


@intake.get("/nhan-anh")
def index():
    today = datetime.now(VN_TIME).date()
    try:
        day = date.fromisoformat(request.args.get("day", today.isoformat())).isoformat()
    except ValueError:
        abort(400)
    code = request.args.get("code", "").strip()
    page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
    authenticated = current_app.config.get("AUTH_ACCOUNTS_ENABLED", False)
    is_admin = authenticated and g.auth_user["role"] == "admin"
    code = code[:100]
    log_page = max(1, min(1_000_000, request.args.get("log_page", 1, type=int)))
    where = "sent_day = ?"
    params = [day]
    scanned_where = "photos.sent_day = ?"
    scanned_params = [day]
    is_null_code = code.lower() in ("chưa tìm thấy mã", "chua tim thay ma", "chưa tìm thấy", "chua tim thay", "chưa có mã", "chua co ma", "chưa", "none", "null", "__none__")
    if is_null_code:
        where += " AND code IS NULL AND branch.photo_id IS NULL"
        scanned_where += " AND 0"
    elif code:
        search_pattern = "%" + "%".join(code.split()) + "%"
        where += " AND (EXISTS (SELECT 1 FROM ocr_photo_codes WHERE photo_id=photos.id AND ocr_photo_codes.code LIKE ?) OR sender LIKE ? OR branch.name LIKE ?)"
        params.extend([search_pattern, search_pattern, search_pattern])
        scanned_where += " AND (ocr_photo_codes.code LIKE ? OR photos.sender LIKE ?)"
        scanned_params.extend([search_pattern, search_pattern])
    with evidence_db() as db:
        batches = db.execute("""
            SELECT batch, MAX(updated) AS updated FROM (
                SELECT batch, updated FROM scan_progress WHERE updated >= ? AND updated < ?
                UNION ALL
                SELECT batch, sent_at FROM photo_jobs JOIN photos ON photos.id = photo_jobs.photo_id
                WHERE sent_day = ?
            ) GROUP BY batch ORDER BY updated DESC LIMIT 20
        """, (day, day + 'T24', day)).fetchall()
        scanned = db.execute(f"""
            SELECT photos.id, photos.sent_at, photos.sender, ocr_photo_codes.code,
                   CASE WHEN ocr_photo_codes.code = photos.code THEN web_quickcode.code ELSE ocr_photo_codes.code END AS queued_code,
                   ocr_photo_codes.code <> photos.code AS secondary,
                   length(photos.image) > 0 AS has_image,
                   CASE WHEN photos.conversation_key LIKE 'zalo-web:g%' THEN photos.conversation END AS group_name,
                   {PHOTO_MARKER_SQL} AS ocr_marker,
                   reverse_web_quickcode.photo_id IS NOT NULL AS reverse_lookup, photo_jobs.batch
            FROM photos JOIN ocr_photo_codes ON photos.id=ocr_photo_codes.photo_id
            LEFT JOIN web_quickcode ON photos.id = web_quickcode.photo_id
            LEFT JOIN photo_jobs ON photos.id = photo_jobs.photo_id
            LEFT JOIN reverse_web_quickcode ON photos.id = reverse_web_quickcode.photo_id
            LEFT JOIN photo_scan_markers ON photos.id = photo_scan_markers.photo_id
            WHERE {scanned_where}
            ORDER BY photos.id DESC LIMIT ? OFFSET ?
        """, (*scanned_params, PAGE_SIZE + 1, (log_page - 1) * PAGE_SIZE)).fetchall()
        counts = db.execute("""
            SELECT ocr_photo_codes.code, COUNT(*) AS total FROM photos JOIN ocr_photo_codes ON photos.id=ocr_photo_codes.photo_id
            WHERE sent_day = ? GROUP BY ocr_photo_codes.code ORDER BY total DESC, ocr_photo_codes.code
        """, (day,)).fetchall()
        image_count = db.execute("SELECT COUNT(*) FROM photos WHERE sent_day=? AND code IS NOT NULL", (day,)).fetchone()[0]
        rows = db.execute(f"""
            SELECT id, conversation, sender, sent_at, code, length(image) > 0 AS has_image,
                   {PHOTO_MARKER_SQL} AS ocr_marker,
                   CASE WHEN conversation_key LIKE 'zalo-web:%'
                        THEN substr(digest, 1, instr(digest || ':', ':') - 1) END AS zalo_photo_id,
                   CASE WHEN conversation_key LIKE 'zalo-web:%' THEN substr(sender_key, 10) END AS zalo_sender_id,
                   branch.name AS branch_name, jobs.state AS job_state
            FROM photos LEFT JOIN photo_scan_markers ON photos.id = photo_scan_markers.photo_id
            LEFT JOIN photo_branch_targets branch ON branch.photo_id=photos.id
            LEFT JOIN photo_jobs jobs ON jobs.photo_id=photos.id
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
    for item in scanned[:PAGE_SIZE]:
        receipt = web_photo_counter_key(item["id"])
        credited = (any(receipt in ref.get(OCR_KEYS, []) for ref in exact_index.get(item["code"], []))
                    if item["secondary"] else receipt in credited_keys)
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
        scan_log.append((item, status, bool(item["queued_code"] and not credited and not changed and not item["secondary"])))
    return render_template("zalo_web_intake.html", day=day, today=today.isoformat(),
                           batches=batches, selected_batch=request.args.get("batch", "")[:55],
                           comparison=comparison, image_count=image_count, scan_log=scan_log, log_page=log_page,
                           caution_available=current_app.config.get("INTAKE_QUEUE_UPLOAD", False),
                           more_log=len(scanned) > PAGE_SIZE,
                           quickcode_error=quickcode_error,
                           quickcode_url="/" if authenticated else QUICKCODE_ADDRESS + "/",
                           code=code, photos=rows[:PAGE_SIZE], page=page, more=len(rows) > PAGE_SIZE,
                           home=current_app.config["INTAKE_HOME"], is_admin=is_admin,
                           authenticated=authenticated)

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
    if current_app.config.get("INTAKE_QUEUE_UPLOAD"):
        try:
            matches = QUICKCODE.count_referral(row["code"], "zalo-web", str(photo_id), 0,
                                               reverse=bool(row["reverse_lookup"]))
            return "counted" if matches else "unmatched"
        except (OSError, ValueError):
            return "pending"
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
    try:
        branch_scan = current_app.config.get("INTAKE_QUEUE_UPLOAD", False) and bool(branch_referral_index(QUICKCODE.read()))
    except (OSError, ValueError):
        branch_scan = False
    return jsonify(scan_batch=True, thumbnail_guard=True, reverse_lookup=True, reverse_soft_matching=True,
                   branch_scan=branch_scan,
                   extension_upload=current_app.config.get("INTAKE_EXTENSION_UPLOAD", False),
                   queued_upload=current_app.config.get("INTAKE_QUEUE_UPLOAD", False),
                   full_notices=current_app.config.get("AUTH_ACCOUNTS_ENABLED", False))


@intake.route("/api/quickcode/full-notices/<chat_id>", methods=["GET", "POST"])
def full_quickcode_notices(chat_id):
    if not current_app.config.get("AUTH_ACCOUNTS_ENABLED", False):
        abort(404)
    if not re.fullmatch(r"g[1-9][0-9]{0,24}", chat_id):
        abort(400)
    data = request.get_json(silent=True) if request.method == "POST" else {}
    action = data.get("action") if isinstance(data, dict) else None
    if request.method == "POST" and action not in {"enable", "claim", "sent", "release", "uncertain"}:
        return jsonify(error="Thao tác thông báo không hợp lệ."), 400
    record_id = data.get("id") if isinstance(data, dict) else None
    if action not in (None, "enable") and not isinstance(record_id, str):
        abort(400)
    full = {}
    if action in (None, "enable", "claim"):
        try:
            full = {row["id"]: (" ".join(row["name"].split()), row.get(NOTICE_CYCLE, 0)) for row in QUICKCODE.read()
                    if row["used"] >= row["limit"] and row["name"].strip()}
        except (OSError, ValueError):
            return jsonify(error="Chưa đọc được QuickCode."), 503
    with evidence_db() as db:
        if action == "enable":
            created = db.execute("INSERT OR IGNORE INTO notice_groups VALUES (?)", (chat_id,)).rowcount
            if created:
                db.executemany("INSERT INTO quickcode_notices VALUES (?, ?, 'baseline', NULL, ?)",
                               [(chat_id, key, cycle) for key, (_, cycle) in full.items()])
            return jsonify(enabled=True, baseline=len(full) if created else 0)
        if not db.execute("SELECT 1 FROM notice_groups WHERE chat_id = ?", (chat_id,)).fetchone():
            return jsonify(error="Nhóm chưa được bật nhận thông báo."), 409
        if request.method == "GET":
            noted = {row["record_id"]: row["cycle"] for row in db.execute(
                "SELECT record_id, cycle FROM quickcode_notices WHERE chat_id = ? AND state <> 'released'", (chat_id,))}
            return jsonify(records=[{"id": key} for key, (_, cycle) in full.items() if noted.get(key, -1) < cycle][:10])
        if action == "claim":
            if record_id not in full:
                return jsonify(claimed=False)
            record, cycle = full[record_id]
            claim = token_urlsafe(24)
            reserved = db.execute("""
                INSERT INTO quickcode_notices VALUES (?, ?, 'claimed', ?, ?)
                ON CONFLICT (chat_id, record_id) DO UPDATE SET state='claimed', claim=excluded.claim, cycle=excluded.cycle
                WHERE quickcode_notices.cycle < excluded.cycle OR
                      (quickcode_notices.cycle = excluded.cycle AND quickcode_notices.state = 'released')
            """, (chat_id, record_id, claim, cycle)).rowcount
            if not reserved:
                return jsonify(claimed=False)
            audit_event(db, "notice_claimed", chat_id, record_id, record[:300])
            return jsonify(claimed=True, claim=claim, record=record)
        claim = data.get("claim")
        if not isinstance(claim, str):
            abort(400)
        state = "released" if action == "release" else action
        changed = db.execute("""
            UPDATE quickcode_notices SET state = ?, claim = NULL
            WHERE chat_id = ? AND record_id = ? AND claim = ? AND state = 'claimed'
        """, (state, chat_id, record_id, claim)).rowcount
        if changed:
            audit_event(db, "notice_" + action, chat_id, record_id)
        return jsonify(ok=bool(changed))


def save_photo_marker(db, photo_id, marker):
    if marker:
        db.execute("""
            INSERT INTO photo_scan_markers (photo_id, marker) VALUES (?, ?)
            ON CONFLICT (photo_id) DO NOTHING
        """, (photo_id, marker))


def valid_ocr_form_origin():
    return (request.headers.get("Origin") == current_app.config["INTAKE_ORIGIN"]
            or (current_app.config.get("AUTH_ACCOUNTS_ENABLED")
                and current_app.extensions["valid_account_csrf"](request.form.get("csrf", ""))))


@intake.post("/api/nhan-anh")
def scan():
    origin = request.headers.get("Origin", "")
    extension_upload = (
        current_app.config.get("INTAKE_EXTENSION_UPLOAD", False)
        and request.host == "127.0.0.1:5000"
        and re.fullmatch(r"chrome-extension://[a-p]{32}", origin)
        and request.headers.get("X-Zalo-OCR-Extension") == "1"
    )
    if not extension_upload and not valid_ocr_form_origin():
        return jsonify(error="Hãy gửi ảnh từ trang nhận ảnh cục bộ."), 403
    return accept_photo(request.form, request.files.get("image"), require_source=extension_upload)


@intake.route("/api/scan-batches/<batch>/progress", methods=["GET", "POST"])
def scan_batch_progress(batch):
    if not current_app.config.get("INTAKE_QUEUE_UPLOAD", False):
        abort(404)
    if not OCR_MARKER_FORMAT.fullmatch(batch):
        return jsonify(error="Mốc lượt quét không hợp lệ."), 400
    with evidence_db() as db:
        if request.method == "POST":
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or data.get("phase") not in (
                "filtering", "uploading", "submitted", "interrupted"
            ):
                return jsonify(error="Trạng thái lượt quét không hợp lệ."), 400
            total, filtered, selected = (data.get(field) for field in ("total", "filtered", "selected"))
            if (any(type(value) is not int for value in (total, filtered, selected))
                    or not 0 <= filtered <= total <= 100000 or not 0 <= selected <= total):
                return jsonify(error="Số lượng ảnh không hợp lệ."), 400
            gaps = data.get("gaps", [])
            if not isinstance(gaps, list) or len(gaps) > 50:
                return jsonify(error="Danh sách trạng thái ảnh không hợp lệ."), 400
            updated = datetime.now(VN_TIME).isoformat(timespec="seconds")
            changes = []
            debug_rows = []
            for gap in gaps:
                if not isinstance(gap, dict):
                    return jsonify(error="Trạng thái ảnh không hợp lệ."), 400
                source_id, position, stage = (gap.get(key) for key in ("id", "position", "stage"))
                if (not isinstance(source_id, str) or not re.fullmatch(r"[0-9A-Za-z_.-]{1,160}", source_id)
                        or type(position) is not int or not 1 <= position <= total
                        or stage not in ("filtered", "image_error", "ocr_error", "pending_upload", "upload_failed")):
                    return jsonify(error="Trạng thái ảnh không hợp lệ."), 400
                try:
                    sent_day = date.fromisoformat(gap.get("day")).isoformat()
                except (TypeError, ValueError):
                    return jsonify(error="Ngày gửi ảnh không hợp lệ."), 400
                changes.append((batch, source_id, position, sent_day, stage, updated))
                raw_ocr = gap.get("ocr_text")
                if raw_ocr is not None:
                    if stage != "filtered" or not isinstance(raw_ocr, str) or len(raw_ocr) > MAX_READER_DEBUG_CHARS:
                        return jsonify(error="Văn bản OCR không hợp lệ."), 400
                    debug_rows.append((batch, source_id, sent_day, debug_text(raw_ocr)))
            db.execute("""
                INSERT INTO scan_progress VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch) DO UPDATE SET updated=excluded.updated, phase=excluded.phase,
                    total=excluded.total, filtered=excluded.filtered, selected=excluded.selected
            """, (batch, updated, data["phase"], total, filtered, selected))
            db.executemany("""
                INSERT INTO scan_photo_gaps VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch, source_id) DO UPDATE SET position=excluded.position,
                    sent_day=excluded.sent_day, stage=excluded.stage, updated=excluded.updated
            """, changes)
            db.executemany("""
                INSERT INTO scan_ocr_text VALUES (?, ?, ?, ?)
                ON CONFLICT(batch, source_id) DO UPDATE SET sent_day=excluded.sent_day, raw=excluded.raw
            """, debug_rows)
            return "", 204
        page = max(1, min(1_000_000, request.args.get("page", 1, type=int)))
        progress = db.execute("SELECT * FROM scan_progress WHERE batch = ?", (batch,)).fetchone()
        totals = db.execute("""
            SELECT COUNT(*) AS received, COUNT(CASE WHEN state = 'queued' THEN 1 END) AS queued,
                   COUNT(CASE WHEN state = 'queued' AND (
                       SELECT kind FROM scan_events WHERE subject = jobs.batch AND item = CAST(jobs.photo_id AS TEXT)
                       ORDER BY id DESC LIMIT 1
                   ) = 'gemini_requested' THEN 1 END) AS running
            FROM photo_jobs jobs WHERE batch = ?
        """, (batch,)).fetchone()
        rows = db.execute("""
            SELECT jobs.photo_id AS id, state, code, sender, error, length(image) > 0 AS has_image,
                   a.codes AS resolved_codes, branch.name AS branch_name,
                   (SELECT kind FROM scan_events WHERE subject = jobs.batch AND item = CAST(jobs.photo_id AS TEXT)
                    ORDER BY id DESC LIMIT 1) AS event,
                   (SELECT detail FROM scan_events WHERE subject = jobs.batch AND item = CAST(jobs.photo_id AS TEXT)
                    AND kind = 'gemini_result' ORDER BY id DESC LIMIT 1) AS result
            FROM photo_jobs jobs JOIN photos ON photos.id = jobs.photo_id
            LEFT JOIN photo_ai_results a ON a.photo_id=jobs.photo_id
            LEFT JOIN photo_branch_targets branch ON branch.photo_id=jobs.photo_id
            WHERE batch = ? ORDER BY jobs.photo_id DESC LIMIT ? OFFSET ?
        """, (batch, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    return jsonify(progress=dict(progress) if progress else None, totals=dict(totals), more=len(rows) > PAGE_SIZE,
                   photos=[dict(row, image_url=url_for(".evidence", photo_id=row["id"]) if row["has_image"] else None,
                                resolved_codes=json.loads(row["resolved_codes"]) if row["resolved_codes"] else None)
                           for row in rows[:PAGE_SIZE]])


@intake.route("/api/scan-batches/<batch>", methods=["POST", "GET"])
def scan_batch_upload(batch):
    if not current_app.config.get("INTAKE_QUEUE_UPLOAD", False):
        abort(404)
    if not OCR_MARKER_FORMAT.fullmatch(batch):
        return jsonify(error="Mã lượt quét không hợp lệ."), 400
    if request.method == "GET":
        with evidence_db() as db:
            rows = db.execute("""
                SELECT source_id, photo_id AS id, state, error, code, sender, conversation,
                       sent_at, attempts, length(image) AS bytes
                FROM photo_jobs JOIN photos ON photos.id = photo_jobs.photo_id
                WHERE batch = ? ORDER BY photo_id
            """, (batch,)).fetchall()
        return jsonify(photos=[dict(row) for row in rows]), 200, {"Cache-Control": "no-store"}

    try:
        items = json.loads(request.form.get("manifest", ""))
    except ValueError:
        items = None
    if not isinstance(items, list) or not 1 <= len(items) <= 10 or any(
        not isinstance(item, dict) or not all(isinstance(value, str) for value in item.values())
        for item in items
    ):
        return jsonify(error="Danh sách tải cần từ 1 đến 10 ảnh."), 400
    results = []
    for index, item in enumerate(items):
        form = {**item, "scan_batch": batch}
        response = current_app.make_response(
            accept_photo(form, request.files.get(f"image_{index}"), require_source=True, queued=True)
        )
        results.append({"source_id": form.get("zalo_photo_id"), "status": response.status_code,
                        **response.get_json()})
    rejected = [result for result in results if result["status"] >= 400]
    if rejected:
        with evidence_db() as db:
            for result in rejected:
                audit_event(db, "upload_rejected", batch, str(result["source_id"] or "")[:80],
                            result.get("error", "Ảnh chưa được lưu."))
    return jsonify(photos=results)


def accept_photo(form, upload, *, require_source=False, queued=False):
    sender = form.get("sender", "").strip()
    conversation = form.get("conversation", "").strip()
    if not sender or not conversation or max(len(sender), len(conversation)) > 200:
        return jsonify(error="Hãy nhập tên người gửi và tên nhóm hoặc cuộc trò chuyện."), 400
    now = datetime.now(VN_TIME)
    try:
        sent = datetime.strptime(form.get("sent_at", ""), "%Y-%m-%dT%H:%M").replace(tzinfo=VN_TIME)
    except ValueError:
        return jsonify(error="Hãy nhập ngày giờ gửi gốc trên Zalo."), 400
    source_id = form.get("zalo_photo_id", "")
    if require_source and not source_id:
        return jsonify(error="Thiếu ID ảnh Zalo."), 400
    scan_batch = form.get("scan_batch", "")
    closing_marker = form.get("closing_marker", "")
    reverse = form.get("reverse_lookup") == "true"
    reverse_matching = form.get("reverse_matching", "strict")
    if reverse_matching not in ("strict", "soft") or (not reverse and reverse_matching == "soft"):
        return jsonify(error="Chế độ so khớp Đọc ngược không hợp lệ."), 400
    ocr_candidates = None
    raw_ocr = form.get("ocr_text") if queued else None
    if raw_ocr is not None and len(raw_ocr) > MAX_READER_DEBUG_CHARS:
        return jsonify(error="Văn bản OCR quá dài."), 400
    if queued and "ocr_candidates" in form:
        try:
            raw_candidates = form["ocr_candidates"]
            if len(raw_candidates) > 1000:
                raise ValueError
            ocr_candidates = json.loads(raw_candidates)
            if not isinstance(ocr_candidates, list) or len(ocr_candidates) > 20 or any(
                not isinstance(code, str) or not REFERRAL_CODE_FORMAT.fullmatch(code) for code in ocr_candidates
            ):
                raise ValueError
        except (ValueError, RecursionError):
            return jsonify(error="Danh sách mã ứng viên OCR không hợp lệ."), 400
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
    if upload is None or not upload.filename:
        return jsonify(error="Hãy chọn ảnh từ Zalo."), 400
    image = upload.read()
    if queued and len(image) > MAX_IMAGE_BYTES:
        return jsonify(error="Ảnh vượt 14 MiB. Hãy giảm dung lượng trước khi tải."), 413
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
                return jsonify(error="Chỉ hỗ trợ ảnh PNG, JPG và WebP.", reacquire=True), 400
            if scan_batch and max(source.size) <= 320:
                width, height = source.size
                return jsonify(thumbnail=True, error=f"Ảnh từ Zalo chỉ có {width} × {height} px. "
                               "Mở ảnh trong Zalo để tải bản rõ hơn hoặc gửi lại ảnh dưới dạng tệp."), 422
            source.verify()
    except (OSError, ValueError, Image.DecompressionBombError):
        return jsonify(error="File ảnh bị lỗi hoặc vượt giới hạn kích thước.", reacquire=True), 400
    if queued:
        with evidence_db() as db:
            db.execute(f"""
                INSERT INTO photos (id, sent_day, conversation_key, sender_key, digest, conversation,
                                    sender, sent_at, mime, image)
                VALUES ({NEXT_PHOTO_ID_SQL}, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (sent_day, conversation_key, sender_key, digest) DO NOTHING
            """, (*key, conversation, sender, sent.isoformat(timespec="minutes"), mime, image))
            row = db.execute(select_photo, key).fetchone()
            save_photo_marker(db, row["id"], closing_marker)
            added = db.execute("""
                INSERT INTO photo_jobs (photo_id, batch, source_id, matching)
                VALUES (?, ?, ?, ?) ON CONFLICT (batch, source_id) DO NOTHING
            """, (row["id"], scan_batch, source_id, reverse_matching if reverse else "soft")).rowcount
            if added:
                if ocr_candidates is not None:
                    db.execute("INSERT INTO photo_local_ocr VALUES (?, ?)", (row["id"], json.dumps(sorted(set(ocr_candidates)))))
                audit_event(db, "received", scan_batch, row["id"], f"{len(image)} bytes")
            if raw_ocr is not None:
                db.execute("""
                    INSERT INTO scan_ocr_text VALUES (?, ?, ?, ?)
                    ON CONFLICT(batch, source_id) DO UPDATE SET sent_day=excluded.sent_day, raw=excluded.raw
                """, (scan_batch, source_id, sent.date().isoformat(), debug_text(raw_ocr)))
            db.execute("DELETE FROM scan_photo_gaps WHERE batch=? AND source_id=?", (scan_batch, source_id))
            db.execute("""
                UPDATE scan_progress SET phase='submitted', updated=?
                WHERE batch=? AND phase='interrupted' AND filtered=total
                    AND selected=(SELECT COUNT(*) FROM photo_jobs WHERE batch=?)
            """, (now.isoformat(timespec="seconds"), scan_batch, scan_batch))
            job = db.execute("SELECT state FROM photo_jobs WHERE photo_id = ?", (row["id"],)).fetchone()
        return jsonify(id=row["id"], state=job["state"]), 202
    if reverse:
        try:
            code_index = reverse_referral_index(QUICKCODE.read())
        except (OSError, ValueError):
            return jsonify(error="Chưa đọc được QuickCode.json để đối chiếu mã."), 503
    try:
        settings = current_app.extensions.get("gemini_settings")
        endpoint, gemini_key = settings() if settings else (ENDPOINT, os.environ.get("GEMINI_API_KEY", "").strip())
        if gemini_key:
            codes = read_codes(image, mime, gemini_key, reverse=reverse, endpoint=endpoint)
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
        saved = db.execute(f"""
            INSERT INTO photos (id, sent_day, conversation_key, sender_key, digest, conversation,
                                sender, sent_at, code, mime, image)
            VALUES ({NEXT_PHOTO_ID_SQL}, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


def read_image_sources(job, readers, *, branch_scan=False):
    def read(profile):
        result = {"name": profile["name"], "codes": []}

        def capture(raw):
            if raw:
                result["raw"] = debug_text(raw)

        def capture_branch(body):
            status = body.get("referralStatus")
            result["referral_status"] = status if status in ("empty", "filled") else "unknown"
            branch = body.get("branch")
            if isinstance(branch, str) and 0 < len(branch.strip()) <= 160:
                result["branch"] = debug_text(branch.strip())

        options = {"capture_branch": capture_branch} if branch_scan else {}
        try:
            if profile["endpoint"] == OPENAI_ENDPOINT:
                observed = read_openai_codes(job["image"], job["mime"], profile["api_key"], profile["model"],
                                             capture_text=capture, **options)
            else:
                observed = read_codes(job["image"], job["mime"], profile["api_key"], reverse=True,
                                      endpoint=profile["endpoint"], capture_text=capture, **options)
            result["codes"] = sorted(observed)
        except GeminiReadError as error:
            result["error"] = str(error)
        return result

    if len(readers) == 1:
        return [read(readers[0])]
    with ThreadPoolExecutor(max_workers=min(8, len(readers))) as pool:
        return list(pool.map(read, readers))


def assess_image_sources(sources, matching, index):
    observed = {code for source in sources for code in source["codes"]}
    codes, flags = set(), set()
    for source in sources:
        if "error" in source:
            flags.add("Có cấu hình đọc ảnh bị lỗi")
            continue
        if not source["codes"]:
            continue
        exact = set(source["codes"]).intersection(index)
        matches = exact
        if not matches and matching == "soft":
            matches = nearest_known_referral_codes(source["codes"], index)
        candidate = next(iter(matches)) if len(matches) == 1 else None
        if candidate and len(index[candidate]) == 1:
            codes.add(candidate)
            source["matched"] = candidate
            source["mode"] = "exact" if exact else "soft"
            if not exact:
                flags.add("So khớp mềm")
        elif matches:
            flags.add("Một cấu hình khớp nhiều mã hoặc mục QuickCode")
            source["candidates"] = sorted(matches)
        else:
            flags.add("Có kết quả chưa khớp QuickCode")
    if len(codes) > 1:
        flags.add("Các cấu hình khớp mã khác nhau")
    elif len({tuple(source["codes"]) for source in sources if source["codes"]}) > 1:
        flags.add("Các cấu hình đọc ra ứng viên khác nhau")
    confirmed_count = sum("matched" in source for source in sources)
    if codes and len(sources) > 1 and confirmed_count < len(sources):
        flags.add("Một số cấu hình chưa xác nhận được mã")
    if not observed and not flags:
        flags.add("AI chưa tìm thấy mã")
    ambiguous = any("candidates" in source for source in sources)
    state = "syncing" if codes else "needs_review" if ambiguous else "unmatched" if observed else "no_code"
    return sorted(codes), sorted(flags), sorted(observed), state


def assess_branch(sources, codes, code_index, branches):
    readings = [source for source in sources if source.get("branch") and not source.get("error")]
    values = {normalize_branch(source["branch"]) for source in readings}
    recognized = values.intersection(branches)
    if not recognized:
        return None, None
    if len(values) != 1:
        return None, "Các nguồn đọc ra chi nhánh khác nhau"
    branch = next(iter(recognized))
    matches = branches[branch]
    if len(matches) != 1:
        return None, "Chi nhánh khớp nhiều mục QuickCode"
    row = matches[0]
    if any("candidates" in source for source in sources):
        return None, "Có nhiều mã giới thiệu có thể khớp cùng ảnh chi nhánh"
    if any(code_index[code][0]["id"] != row["id"] for code in codes):
        return None, "Mã giới thiệu và chi nhánh khớp hai mục khác nhau"
    filled = any(source.get("referral_status") == "filled" and not source.get("error") for source in sources)
    if not codes and (filled or {source["referral_status"] for source in readings} != {"empty"}):
        return None, "Chưa xác nhận ô mã giới thiệu trống"
    return (branch, row["id"], row["branchName"]), None


def process_photo_job(api_key=None, *, endpoint=ENDPOINT, readers=None):
    """Run one job. The central service runs a single worker against this database."""
    with evidence_db() as db:
        job = db.execute("""
            SELECT photo_jobs.*, photos.image, photos.mime, photos.code, local.codes AS local_ocr_codes
            FROM photo_jobs JOIN photos ON photos.id = photo_jobs.photo_id
            LEFT JOIN photo_local_ocr local ON local.photo_id=photos.id
            WHERE state IN ('queued', 'syncing') AND available_at <= ?
            ORDER BY available_at, photo_id LIMIT 1
        """, (time.time(),)).fetchone()
    if job is None:
        return False
    photo_id = job["photo_id"]
    try:
        if job["state"] == "queued":
            rows = QUICKCODE.read()
            branches = branch_referral_index(rows)
            code_index = reverse_referral_index(rows)
            with evidence_db() as db:
                audit_event(db, "gemini_requested", job["batch"], photo_id)
            sources = read_image_sources(job, readers or [{"name": "Gemini", "endpoint": endpoint, "api_key": api_key}],
                                         branch_scan=bool(branches))
            matching = job["matching"] or "soft"
            if job["local_ocr_codes"] is not None:
                sources.append({"name": "OCR máy khách", "codes": json.loads(job["local_ocr_codes"])})
            codes, flags, observed, state = assess_image_sources(sources, matching, code_index)
            branch, review = assess_branch(sources, codes, code_index, branches)
            if review:
                flags.append(review)
                codes, state = [], "needs_review"
            elif branch:
                flags = [flag for flag in flags if flag != "AI chưa tìm thấy mã"]
                state = "syncing"
            code = codes[0] if codes else None
            errors = [source["name"] + ": " + source["error"] for source in sources if "error" in source]
            retry = bool(errors and not codes and not branch and not review)
            with evidence_db() as db:
                db.execute("""INSERT OR REPLACE INTO photo_ai_results VALUES (?, ?, ?, ?)""",
                           (photo_id, json.dumps(codes), json.dumps(sources, ensure_ascii=False), json.dumps(flags, ensure_ascii=False)))
                if not retry:
                    db.execute("UPDATE photos SET code = ? WHERE id = ?", (code, photo_id))
                    if branch:
                        db.execute("INSERT OR REPLACE INTO photo_branch_targets VALUES (?, ?, ?, ?)", (photo_id, *branch))
                    if code:
                        db.execute("INSERT OR IGNORE INTO web_quickcode (photo_id, code) VALUES (?, ?)", (photo_id, code))
                        db.execute("INSERT OR IGNORE INTO reverse_web_quickcode VALUES (?)", (photo_id,))
                    db.execute("UPDATE photo_jobs SET state = ?, matching = ?, attempts = 0, error = NULL WHERE photo_id = ?",
                               (state, matching, photo_id))
                    audit_event(db, "gemini_result", job["batch"], photo_id, ", ".join(observed))
                    audit_event(db, "gemini_read" if code or branch else state, job["batch"], photo_id,
                                ", ".join(codes) or (branch[2] if branch else ""))
            if retry:
                raise GeminiReadError(" · ".join(errors)[:500])
            return True
        # The same receipt key is used by the existing QuickCode API and web UI.
        with evidence_db() as db:
            row = db.execute("SELECT code FROM web_quickcode WHERE photo_id = ?", (photo_id,)).fetchone()
            result = db.execute("SELECT codes, flags FROM photo_ai_results WHERE photo_id = ?", (photo_id,)).fetchone()
            branch = db.execute("SELECT branch, record_id, name FROM photo_branch_targets WHERE photo_id=?", (photo_id,)).fetchone()
        credited_codes = job["code"] or ""
        if branch:
            matched = QUICKCODE.count_photo_branch(branch["branch"], branch["record_id"], json.loads(result["codes"]), photo_id)
            state = "counted" if matched else "needs_review"
            credited_codes = branch["name"] if matched else ""
            if not matched:
                flags = json.loads(result["flags"]) + ["Cấu hình QuickCode đã thay đổi trước khi cộng chi nhánh"]
                with evidence_db() as db:
                    db.execute("UPDATE photo_ai_results SET flags=? WHERE photo_id=?", (json.dumps(flags, ensure_ascii=False), photo_id))
        elif row is None or row["code"] != job["code"]:
            state = "needs_review"
        elif result:
            intended = json.loads(result["codes"])
            confirmed = QUICKCODE.count_photo_codes(intended, photo_id)
            credited_codes = ", ".join(sorted(confirmed))
            state = "counted" if confirmed else "unmatched"
            if set(intended) != confirmed:
                flags = json.loads(result["flags"])
                flags.append("QuickCode đã thay đổi trước khi cộng lượt")
                with evidence_db() as db:
                    db.execute("UPDATE photo_ai_results SET flags = ? WHERE photo_id = ?",
                               (json.dumps(flags, ensure_ascii=False), photo_id))
        else:
            matches = QUICKCODE.count_referral(job["code"], "zalo-web", str(photo_id), 0,
                                               reverse=bool(job["matching"]))
            state = "counted" if matches else "unmatched"
        with evidence_db() as db:
            db.execute("UPDATE photo_jobs SET state = ?, error = NULL WHERE photo_id = ?", (state, photo_id))
            audit_event(db, state, job["batch"], photo_id, credited_codes)
    except (GeminiReadError, OSError, ValueError) as error:
        attempts = job["attempts"] + 1
        state = job["state"] if attempts < 4 else "failed"
        message = str(error) if isinstance(error, GeminiReadError) else "Chưa xử lý được dữ liệu QuickCode."
        with evidence_db() as db:
            db.execute("""
                UPDATE photo_jobs SET state = ?, attempts = ?, available_at = ?, error = ? WHERE photo_id = ?
            """, (state, attempts, time.time() + min(120, 5 * 2**attempts), message, photo_id))
            audit_event(db, "failed" if state == "failed" else "retry", job["batch"], photo_id,
                        f"Lần {attempts}: {message}")
    return True


@intake.post("/nhan-anh/dong-bo/<int:photo_id>")
def retry_quickcode(photo_id):
    if not valid_ocr_form_origin():
        abort(403)
    with evidence_db() as db:
        photo = db.execute("SELECT sent_day FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if photo is None:
        abort(404)
    sync_web_photo(photo_id)
    return redirect(url_for(".index", day=photo["sent_day"], _anchor="scan-log"), code=303)


@intake.post("/nhan-anh/sua-ma/<int:photo_id>")
def correct_code(photo_id):
    if not valid_ocr_form_origin():
        abort(403)
    code = request.form.get("code", "").strip().upper()
    if code and not REFERRAL_CODE_FORMAT.fullmatch(code):
        abort(400, "Mã có chữ cần ít nhất 2 ký tự. Mã chỉ gồm số cần ít nhất 3 chữ số. Tối đa 20 ký tự.")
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
    if row is None or not row["image"]:
        abort(404)
    response = send_file(BytesIO(row["image"]), mimetype=row["mime"], etag=False, conditional=False)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
