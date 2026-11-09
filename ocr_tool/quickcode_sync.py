"""Đồng bộ bộ đếm QuickCode giữa bot OCR và trang quản lý cục bộ."""

from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from threading import Lock, Thread
from time import time_ns

from flask import Flask, jsonify, request, send_file
from werkzeug.serving import WSGIRequestHandler, make_server

from zalo_batches import load_records, write_records


QUICKCODE_DIR = Path(__file__).resolve().parent.parent
QUICKCODE_ADDRESS = "http://127.0.0.1:8765"
OCR_KEYS = "ocr_counted"
REFERRAL_CODE_FORMAT = re.compile(r"(?=.{4,20}$)[A-Z0-9]+(?:-[A-Z0-9]+)*")
CODE_TOKEN = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
NAME_METADATA = re.compile(r"(?:[0-9]+[CK]|T[0-9]{1,2})", re.IGNORECASE)


def validate_rows(rows):
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("name"), str)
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
            if self.path.exists():
                if not replace_revision:
                    raise FileExistsError("QuickCode.json đã tồn tại. Làm mới rồi xác nhận thay dữ liệu.")
                current = self.read()
                if snapshot(current)["revision"] != replace_revision:
                    raise FileExistsError("Dữ liệu đã thay đổi. Làm mới rồi thử nhập lại.")
                backup = self.path.with_name(f"{self.path.stem}.backup-{time_ns()}.json")
                write_records(backup, current)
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
                row["used"] += len(current_keys) - visible_count
                if current_keys:
                    row[OCR_KEYS] = current_keys
            write_records(self.path, rows)
            return snapshot(rows), True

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


def reverse_referral_index(rows):
    """Lấy mã từ tên mục và lastCode, bỏ ký hiệu số lượng, giá và tháng."""
    index = {}
    for row in rows:
        tokens = [token for token in CODE_TOKEN.findall(row["name"])
                  if REFERRAL_CODE_FORMAT.fullmatch(token.upper()) and not NAME_METADATA.fullmatch(token)]
        codes = {token.upper() for token in tokens if any(char.isdigit() for char in token)}
        if not codes:
            # Mã chỉ gồm chữ trong tên được viết in hoa, ví dụ mã Shopee.
            letters = {token for token in tokens if re.fullmatch(r"[A-Z]{6,20}", token)}
            if len(letters) == 1:
                codes.update(letters)
        last_code = row.get("lastCode")
        if isinstance(last_code, str) and REFERRAL_CODE_FORMAT.fullmatch(last_code.strip().upper()):
            codes.add(last_code.strip().upper())
        for code in codes:
            index.setdefault(code, []).append(row)
    return index


def matches_referral(row, code):
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])", re.IGNORECASE)
    return any(isinstance(value, str) and pattern.search(value)
               for value in (row["name"], row.get("lastCode")))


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
        tokens = {token.upper() for value in (row["name"], row.get("lastCode"))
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


QUICKCODE = QuickCodeStore(QUICKCODE_DIR / "QuickCode.json")


def quickcode_app(store):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=8 * 1024 * 1024, TRUSTED_HOSTS=["127.0.0.1"])

    @app.get("/")
    def index():
        return send_file(QUICKCODE_DIR / "QuickCode.html", max_age=0)

    @app.route("/api/quickcode/settings", methods=["GET", "PUT"])
    def settings():
        try:
            if request.method == "PUT":
                if request.headers.get("Origin") != QUICKCODE_ADDRESS:
                    return jsonify(error="Hãy chỉnh từ trang QuickCode cục bộ."), 403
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
                if request.headers.get("Origin") != QUICKCODE_ADDRESS:
                    return jsonify(error="Hãy chỉnh sửa từ trang QuickCode cục bộ."), 403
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
        if request.headers.get("Origin") not in (QUICKCODE_ADDRESS, "http://127.0.0.1:5000"):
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
