"""Đồng bộ bộ đếm QuickCode giữa bot OCR và trang quản lý cục bộ."""

from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import unicodedata
from threading import Lock, Thread
from time import time_ns
from uuid import uuid4

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.serving import WSGIRequestHandler, make_server

from zalo_batches import load_records, write_records


QUICKCODE_DIR = Path(__file__).resolve().parent.parent
QUICKCODE_ADDRESS = "http://127.0.0.1:8765"
OCR_KEYS = "ocr_counted"
REF_OWNER = "qc_owner"
NOTICE_CYCLE = "notice_cycle"
REFERRAL_CODE_FORMAT = re.compile(r"(?:[A-Z0-9]{3,20}|[A-Z][A-Z0-9]|[0-9][A-Z]|(?=.{4,20}$)[A-Z0-9]+(?:-[A-Z0-9]+)+)")
CODE_TOKEN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
NAME_METADATA = re.compile(r"(?:[0-9]+[CK]|T[0-9]{1,2})", re.IGNORECASE)


def validate_rows(rows):
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("name"), str)
        and isinstance(row.get("branchName", ""), str) and len(row.get("branchName", "")) <= 160
        and all(type(row.get(key)) in (int, float) and isfinite(row[key]) for key in ("limit", "used"))
        and isinstance(row.get(OCR_KEYS, []), list)
        and all(isinstance(key, str) for key in row.get(OCR_KEYS, []))
        for row in rows
    ) or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Dữ liệu QuickCode.json không đúng định dạng hoặc bị trùng ID.")


def snapshot(rows):
    manual_rows = []
    for row in rows:
        manual = row.copy()
        manual["used"] -= len(manual.pop(OCR_KEYS, []))
        manual_rows.append(manual)

    def digest(value):
        return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    return {"refs": rows, "revision": digest(rows), "edit_revision": digest(manual_rows)}


def preserve_notice_cycle(row, previous):
    cycle = previous.get(NOTICE_CYCLE, 0)
    if type(cycle) is not int or cycle < 0:
        cycle = 0
    if previous and previous["used"] >= previous["limit"] and row["used"] < row["limit"]:
        cycle += 1
    if cycle:
        row[NOTICE_CYCLE] = cycle
    else:
        row.pop(NOTICE_CYCLE, None)


def owned_ref(fields):
    if not isinstance(fields, dict):
        raise ValueError("Mỗi mục trong JSON phải là một bản ghi QuickCode.")
    name, code = fields.get("name"), fields.get("lastCode", "")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 300:
        raise ValueError("Tên mục cần từ 1 đến 300 ký tự.")
    if not isinstance(code, str) or (code.strip() and not REFERRAL_CODE_FORMAT.fullmatch(code.strip().upper())):
        raise ValueError("Mã có chữ cần ít nhất 2 ký tự. Mã chỉ gồm số cần ít nhất 3 chữ số. Tối đa 20 ký tự.")
    values = {}
    for field, minimum in (("limit", 1), ("used", 0)):
        raw = fields.get(field, 0 if field == "used" else None)
        if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,9}", raw):
            raw = int(raw)
        if type(raw) not in (int, float) or not minimum <= raw <= 999_999_999 or int(raw) != raw:
            raise ValueError("Giới hạn cần là số nguyên dương và số lượt đã dùng không được âm.")
        values[field] = int(raw)
    return {"name": name.strip(), "lastCode": code.strip().upper(), **values}


class QuickCodeStore:
    def __init__(self, path):
        self.path = path
        self.settings_path = path.with_suffix(".settings.json")
        self.lock = Lock()

    def strict_matching(self):
        try:
            settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return True
        return not isinstance(settings, dict) or settings.get("strict_matching") is not False

    def set_strict_matching(self, strict):
        with self.lock:
            write_records(self.settings_path, {"strict_matching": strict})

    def read(self):
        if not self.path.is_file():
            raise FileNotFoundError(f"Không tìm thấy {self.path.name}.")
        rows = load_records(self.path)
        validate_rows(rows)
        return rows

    def view(self):
        with self.lock:
            return snapshot(self.read())

    def import_rows(self, rows, replace_revision=None):
        validate_rows(rows)
        with self.lock:
            current_by_id = {}
            if self.path.exists():
                if not replace_revision:
                    raise FileExistsError("QuickCode.json đã tồn tại. Làm mới rồi xác nhận thay dữ liệu.")
                current = self.read()
                if snapshot(current)["revision"] != replace_revision:
                    raise FileExistsError("Dữ liệu đã thay đổi. Làm mới rồi thử nhập lại.")
                backup = self.path.with_name(f"{self.path.stem}.backup-{time_ns()}.json")
                write_records(backup, current)
                current_by_id = {row["id"]: row for row in current}
            for row in rows:
                preserve_notice_cycle(row, current_by_id.get(row["id"], {}))
            write_records(self.path, rows)
            return snapshot(rows)

    def save(self, rows, edit_revision):
        validate_rows(rows)
        with self.lock:
            current = self.read()
            current_view = snapshot(current)
            if edit_revision != current_view["edit_revision"]:
                return current_view, False

            current_by_id = {row["id"]: row for row in current}
            for row in rows:
                # Bù các lượt OCR đã phát sinh từ lúc trang đọc đến lúc người dùng lưu.
                visible_count = len(row.pop(OCR_KEYS, []))
                current_keys = current_by_id.get(row["id"], {}).get(OCR_KEYS, [])
                owner = current_by_id.get(row["id"], {}).get(REF_OWNER)
                if owner:
                    row[REF_OWNER] = owner
                row["used"] += len(current_keys) - visible_count
                if current_keys:
                    row[OCR_KEYS] = current_keys
                preserve_notice_cycle(row, current_by_id.get(row["id"], {}))
            write_records(self.path, rows)
            return snapshot(rows), True

    def append_owned(self, owner, items):
        records = [owned_ref(item) for item in items]
        with self.lock:
            rows = self.read() if self.path.exists() else []
            names = {" ".join(row["name"].casefold().split()) for row in rows}
            codes = set(reverse_referral_index(rows))
            added = 0
            for record in records:
                name = " ".join(record["name"].casefold().split())
                record_codes = set(reverse_referral_index([record]))
                if name in names or codes & record_codes:
                    continue
                rows.append({"id": uuid4().hex, REF_OWNER: owner, **record})
                names.add(name)
                codes.update(record_codes)
                added += 1
            if added:
                write_records(self.path, rows)
        return added, len(records) - added

    def change_owned(self, owner, record_id, fields=None):
        with self.lock:
            rows = self.read() if self.path.exists() else []
            record = next((row for row in rows if row.get("id") == record_id and row.get(REF_OWNER) == owner), None)
            if record is None:
                raise LookupError("Bạn chỉ được sửa hoặc xóa mục QuickCode của mình.")
            if record.get("locked"):
                raise LookupError("Mục này đang bị khóa.")
            if fields is None:
                rows.remove(record)
            else:
                updated = owned_ref(fields)
                others = [row for row in rows if row is not record]
                name = " ".join(updated["name"].casefold().split())
                if any(" ".join(row["name"].casefold().split()) == name for row in others) or (
                    reverse_referral_index([updated]).keys() & reverse_referral_index(others).keys()
                ):
                    raise ValueError("Tên hoặc mã này đã có trong QuickCode.")
                updated.pop("used")
                previous = record.copy()
                record.update(updated)
                preserve_notice_cycle(record, previous)
            write_records(self.path, rows)

    def count_referral(self, code, chat_id, message_id, photo_index, *, reverse=False):
        key = json.dumps([chat_id, message_id, photo_index], separators=(",", ":"))
        with self.lock:
            rows = self.read()
            previous = [row["id"] for row in rows if key in row.get(OCR_KEYS, [])]
            if previous:
                return previous

            if reverse:
                matched_rows = reverse_referral_index(rows).get(code, [])
                if len(matched_rows) != 1:
                    return []
            else:
                matched_rows = matching_rows(rows, code, self.strict_matching())
            matches = []
            for row in matched_rows:
                row["used"] += 1
                row.setdefault(OCR_KEYS, []).append(key)
                matches.append(row["id"])
            if matches:
                write_records(self.path, rows)
            return matches

    def count_photo_codes(self, codes, photo_id):
        key = web_photo_counter_key(photo_id)
        with self.lock:
            rows = self.read()
            index = reverse_referral_index(rows)
            confirmed = set()
            changed = False
            for code in codes:
                matches = index.get(code, [])
                if len(matches) != 1:
                    continue
                row = matches[0]
                keys = row.setdefault(OCR_KEYS, [])
                if key not in keys:
                    keys.append(key)
                    row["used"] += 1
                    changed = True
                confirmed.add(code)
            if changed:
                write_records(self.path, rows)
            return confirmed

    def count_photo_branch(self, branch, record_id, codes, photo_id):
        key = web_photo_counter_key(photo_id)
        with self.lock:
            rows = self.read()
            matches = branch_referral_index(rows).get(branch, [])
            if len(matches) != 1 or matches[0]["id"] != record_id:
                return False
            index = reverse_referral_index(rows)
            if any([row["id"] for row in index.get(code, [])] != [record_id] for code in codes):
                return False
            row = matches[0]
            keys = row.setdefault(OCR_KEYS, [])
            if key not in keys:
                keys.append(key)
                row["used"] += 1
                write_records(self.path, rows)
            return True


def normalize_branch(value):
    folded = unicodedata.normalize("NFD", value.casefold()).replace("đ", "d")
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


def branch_referral_index(rows):
    index = {}
    for row in rows:
        branch = normalize_branch(row.get("branchName", ""))
        if branch:
            index.setdefault(branch, []).append(row)
    return index


def reverse_referral_index(rows):
    """Lấy mã từ tên mục và lastCode, bỏ ký hiệu số lượng, giá và tháng."""
    index = {}
    for row in rows:
        name = "" if row.get("branchName", "").strip() else row["name"]
        tokens = [token for token in CODE_TOKEN.findall(name)
                  if REFERRAL_CODE_FORMAT.fullmatch(token.upper()) and not NAME_METADATA.fullmatch(token)]
        codes = {token.upper() for token in tokens if len(token) >= 4 and any(char.isdigit() for char in token)}
        if not codes:
            # Mã chỉ gồm chữ trong tên được viết in hoa, ví dụ mã Shopee.
            letters = {token for token in tokens if re.fullmatch(r"[A-Z]{6,20}", token)}
            if len(letters) == 1:
                codes.update(letters)
            else:
                name = name.strip()
                short_with_digits = {token.upper() for token in tokens if len(token) <= 3 and any(c.isdigit() for c in token)}
                if len(short_with_digits) == 1:
                    codes.update(short_with_digits)
                elif not short_with_digits:
                    short_letters = re.search(r"(?<![\w-])[A-Z]{2,5}$", name)
                    if short_letters:
                        codes.add(short_letters[0])
        last_code = row.get("lastCode")
        if isinstance(last_code, str) and REFERRAL_CODE_FORMAT.fullmatch(last_code.strip().upper()):
            codes.add(last_code.strip().upper())
        for code in codes:
            index.setdefault(code, []).append(row)
    return index


def matches_referral(row, code):
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])", re.IGNORECASE)
    return any(isinstance(value, str) and pattern.search(value) for value in referral_fields(row))


def referral_fields(row):
    if row.get("branchName", "").strip():
        return (row.get("lastCode"),)
    return (row["name"], row.get("lastCode"))


def edit_distance(left, right):
    previous = list(range(len(right) + 1))
    for index, char in enumerate(left, 1):
        current = [index]
        for column, other in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[column] + 1,
                               previous[column - 1] + (char != other)))
        previous = current
    return previous[-1]


def referral_match_tolerance(code):
    if len(code) < 5 or not REFERRAL_CODE_FORMAT.fullmatch(code) or not any(c.isdigit() for c in code):
        return 0
    return 2 if len(code) >= 12 and not code.isdigit() else 1


def nearby_referral_distance(code, candidate, tolerance):
    if (len(candidate) < 5 or abs(len(candidate) - len(code)) > tolerance
            or not any(c.isdigit() for c in candidate) or candidate.isdigit() != code.isdigit()):
        return None
    distance = edit_distance(code, candidate)
    return distance if distance <= tolerance else None


def nearest_known_referral_codes(observed, codes):
    best = float("inf")
    matches = set()
    for code in observed:
        tolerance = referral_match_tolerance(code)
        if not tolerance:
            continue
        for candidate in codes:
            distance = nearby_referral_distance(code, candidate, tolerance)
            if distance is None or distance > best:
                continue
            if distance < best:
                best = distance
                matches.clear()
            matches.add(candidate)
    return matches


def matching_rows(rows, code, strict=True):
    exact = [row for row in rows if matches_referral(row, code)]
    if exact or strict:
        return exact
    code = code.upper()
    tolerance = referral_match_tolerance(code)
    if not tolerance:
        return []
    candidates = []
    for row in rows:
        tokens = {token.upper() for value in referral_fields(row)
                  if isinstance(value, str)
                  for token in CODE_TOKEN.findall(value)}
        for token in tokens:
            distance = nearby_referral_distance(code, token, tolerance)
            if distance is not None:
                candidates.append((distance, row))
    if not candidates:
        return []
    best = min(distance for distance, _ in candidates)
    nearest = [row for distance, row in candidates if distance == best]
    return nearest if len(nearest) == 1 else []


def web_photo_counter_key(photo_id):
    return json.dumps(["zalo-web", str(photo_id), 0], separators=(",", ":"))


QUICKCODE = QuickCodeStore(Path(os.environ.get("SCAN_DATA_DIR", QUICKCODE_DIR)) / "QuickCode.json")


def quickcode_app(store):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=8 * 1024 * 1024, TRUSTED_HOSTS=["127.0.0.1"])

    def can_write_quickcode():
        if request.headers.get("Origin") == app.config.get("QUICKCODE_UI_ORIGIN", QUICKCODE_ADDRESS):
            return True
        return (app.config.get("AUTH_ACCOUNTS_ENABLED") and app.extensions["valid_account_csrf"](
            request.headers.get("X-CSRF-Token", "")))

    @app.get("/")
    def index():
        if app.config.get("AUTH_ACCOUNTS_ENABLED"):
            body = (QUICKCODE_DIR / "QuickCode.html").read_text(encoding="utf-8")
            navigation = ('<nav style="padding:12px;display:flex;flex-wrap:wrap;gap:14px">'
                          '<a href="/nhan-anh">Tra mã OCR</a><a href="/admin/anh">Ảnh đã lưu</a>')
            token = app.jinja_env.globals["csrf_token"]()
            attrs = f'data-quickcode-shared="1" data-quickcode-csrf="{token}"'
            if g.auth_user["role"] == "admin":
                navigation += ('<a href="/bot">Điều khiển bot</a><a href="/admin/tai-khoan">Tài khoản</a>'
                               '<a href="/admin/nhat-ky">Nhật ký</a>'
                               '<a href="/admin/tich-hop">Tích hợp</a>')
            else:
                navigation += f'<a href="{url_for("member_account")}">Tài khoản</a>'
            navigation += '<a href="/dang-xuat">Đăng xuất</a></nav>'
            return body.replace("<body>", f"<body {attrs}>" + navigation, 1)
        return send_file(QUICKCODE_DIR / "QuickCode.html", max_age=0)

    @app.get("/api/quickcode/cua-toi")
    def owned_quickcode_view():
        if not app.config.get("AUTH_ACCOUNTS_ENABLED"):
            abort(404)
        try:
            rows = store.read()
        except FileNotFoundError:
            rows = []
        except (OSError, ValueError):
            return jsonify(error="Chưa đọc được QuickCode."), 503
        fields = ("id", "name", "lastCode", "used", "limit", "locked", "stopped")
        refs = [{**{key: row.get(key) for key in fields},
                 "canEdit": row.get(REF_OWNER) == g.auth_user["username"]} for row in rows]
        return jsonify(snapshot(refs))

    @app.post("/quickcode/muc")
    def manage_owned_quickcode():
        if not app.config.get("AUTH_ACCOUNTS_ENABLED"):
            abort(404)
        app.extensions["check_account_csrf"]()
        owner = g.auth_user["username"]
        action = request.form.get("action")
        message = ""
        try:
            if action == "add":
                added, _ = store.append_owned(owner, [request.form.to_dict()])
                if not added:
                    raise ValueError("Tên hoặc mã này đã có trong QuickCode.")
                message = "Đã thêm mục QuickCode."
            elif action == "import":
                upload = request.files.get("json_file")
                if not upload or not upload.filename:
                    raise ValueError("Hãy chọn file QuickCode JSON.")
                content = upload.read(2 * 1024 * 1024 + 1)
                if len(content) > 2 * 1024 * 1024:
                    raise ValueError("File JSON tối đa 2 MiB.")
                try:
                    rows = json.loads(content.decode("utf-8-sig"))
                except (UnicodeError, ValueError, RecursionError):
                    raise ValueError("File JSON không hợp lệ. Dùng file QuickCode có dung lượng dưới 2 MiB.") from None
                if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
                    raise ValueError("File cần chứa từ 1 đến 1.000 mục QuickCode, tối đa 2 MiB.")
                added, skipped = store.append_owned(owner, rows)
                message = f"Đã nhập {added} mục, bỏ qua {skipped} mục trùng tên hoặc mã."
            elif action in {"edit", "delete"}:
                store.change_owned(owner, request.form.get("id", ""), request.form.to_dict() if action == "edit" else None)
                message = "Đã lưu thay đổi." if action == "edit" else "Đã xóa mục QuickCode."
            else:
                abort(400)
        except LookupError as error:
            if request.accept_mimetypes.best == "application/json":
                return jsonify(error=str(error)), 403
            abort(403, str(error))
        except (OSError, ValueError) as error:
            message = str(error) if isinstance(error, ValueError) else "Chưa lưu được QuickCode."
            if request.accept_mimetypes.best == "application/json":
                return jsonify(error=message), 400
            flash(message, "error")
        else:
            if request.accept_mimetypes.best == "application/json":
                return jsonify(message=message)
            flash(message)
        return redirect(url_for("index"), code=303)

    @app.route("/api/quickcode/settings", methods=["GET", "PUT"])
    def settings():
        try:
            if request.method == "PUT":
                if not can_write_quickcode():
                    return jsonify(error="Hãy mở lại trang QuickCode trước khi lưu."), 403
                body = request.get_json(silent=True)
                if not isinstance(body, dict) or type(body.get("strict_matching")) is not bool:
                    return jsonify(error="Chế độ so khớp không hợp lệ."), 400
                store.set_strict_matching(body["strict_matching"])
            return jsonify(strict_matching=store.strict_matching()), 200, {"Cache-Control": "no-store"}
        except OSError:
            return jsonify(error="Không đọc hoặc lưu được chế độ so khớp."), 503

    @app.route("/api/quickcode", methods=["GET", "PUT", "POST"])
    def refs():
        try:
            if request.method == "GET":
                result, status = store.view(), 200
            else:
                if not can_write_quickcode():
                    return jsonify(error="Hãy mở lại trang QuickCode trước khi lưu."), 403
                body = request.get_json()
                if not isinstance(body, dict):
                    raise ValueError("Dữ liệu lưu QuickCode không hợp lệ.")
                if request.method == "POST":
                    result, status = store.import_rows(body.get("refs"), body.get("replace_revision")), 201
                else:
                    result, saved = store.save(body.get("refs"), body.get("edit_revision"))
                    status = 200 if saved else 409
        except FileExistsError as error:
            result, status = {"error": str(error)}, 409
        except (OSError, ValueError) as error:
            result, status = {"error": str(error)}, 400
        return jsonify(result), status, {"Cache-Control": "no-store"}

    @app.post("/api/quickcode/dem-anh", defaults={"reverse": False})
    @app.post("/api/quickcode/dem-anh-doc-nguoc", defaults={"reverse": True})
    def count_web_photo(reverse):
        if request.headers.get("Origin") not in (
            app.config.get("QUICKCODE_UI_ORIGIN", QUICKCODE_ADDRESS), "http://127.0.0.1:5000"
        ):
            return jsonify(error="Yêu cầu phải đến từ trang OCR cục bộ."), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Dữ liệu ảnh không hợp lệ."), 400
        photo_id, code = body.get("id"), body.get("code")
        if type(photo_id) is not int or photo_id < 1 or not isinstance(code, str) or not REFERRAL_CODE_FORMAT.fullmatch(code):
            return jsonify(error="Dữ liệu ảnh không hợp lệ."), 400
        try:
            matches = store.count_referral(code, "zalo-web", str(photo_id), 0, reverse=reverse)
        except (OSError, ValueError):
            return jsonify(error="Chưa đọc được dữ liệu QuickCode."), 503
        return jsonify(matches=matches)

    return app


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


def serve_quickcode(app=None):
    server = make_server("127.0.0.1", 8765, app or quickcode_app(QUICKCODE), threaded=True,
                         request_handler=QuietHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server
