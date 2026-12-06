"""Bảng điều khiển cục bộ cho bot OCR Zalo."""

from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from threading import Event, Lock, Thread
import time
from urllib.request import Request, urlopen
import webbrowser

from flask import jsonify, request, render_template
from werkzeug.serving import make_server

from quickcode_sync import QUICKCODE, QUICKCODE_ADDRESS, quickcode_app, serve_quickcode
from zalo_batches import load_records, write_records
import zalo_ocr
from zalo_web_intake import intake


RESET_PATH = zalo_ocr.RESULTS_PATH.with_name("bot_count_resets.json")
VN_TIME = timezone(timedelta(hours=7))
PAGE_SIZE = 25
PERIODS = {"today", "yesterday", "week", "month", "last_month", "all"}


def parse_time(value):
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
    return None


def history_rows():
    results = load_records(zalo_ocr.RESULTS_PATH)
    result_by_photo = {
        (row.get("chat_id"), row.get("message_id"), row.get("photo_index", 1)): row for row in results
    }
    history = []

    def add(chat_id, batch_code, message_id, photo_index, status, timestamp, result):
        if result:
            timestamp = parse_time(result.get("scanned_at")) or timestamp
            status = "found"
        if timestamp is not None:
            history.append({"chat_id": chat_id, "batch_code": batch_code, "message_id": message_id,
                            "photo_index": photo_index, "status": status, "timestamp": timestamp,
                            "referral_code": result.get("referral_code") if result else None,
                            "quickcode_matches": result.get("quickcode_matches") if result else None,
                            "quickcode_pending": bool(result and "quickcode_matches" in result
                                                      and result["quickcode_matches"] is None)})

    for batch in load_records(zalo_ocr.BATCHES_PATH):
        chat_id = batch.get("chat_id")
        for photo in batch.get("photos", []):
            message_id = photo.get("message_id")
            photo_index = photo.get("photo_index", 1)
            result = result_by_photo.pop((chat_id, message_id, photo_index), None)
            if result is None:
                result = result_by_photo.pop((None, message_id, photo_index), None)
            timestamp = parse_time(photo.get("finished_at") or photo.get("received_at") or batch.get("last_image_at"))
            add(chat_id, batch.get("batch_code"), message_id, photo_index,
                photo.get("status", "pending"), timestamp, result)

    for (chat_id, message_id, photo_index), result in result_by_photo.items():
        add(chat_id, result.get("batch_code"), message_id, photo_index, "found", None, result)
    return sorted(history, key=lambda row: row["timestamp"], reverse=True)


def dashboard_report(period, page, reset_rows, now=None):
    today = (now or datetime.now(VN_TIME)).astimezone(VN_TIME).date()
    month_start = today.replace(day=1)
    last_month_end = month_start - timedelta(days=1)
    ranges = {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1), today - timedelta(days=1)),
        "week": (today - timedelta(days=6), today),
        "month": (month_start, today),
        "last_month": (last_month_end.replace(day=1), last_month_end),
    }
    bounds = ranges.get(period)
    cutoffs = {row["day"]: row["reset_at"] for row in reset_rows}
    filtered, daily, chat_counts = [], Counter(), Counter()
    today_count = pending = 0
    for row in history_rows():
        date = datetime.fromtimestamp(row["timestamp"], VN_TIME).date()
        key = date.isoformat()
        row["counted"] = row["status"] == "found" and row["timestamp"] > cutoffs.get(key, -1)
        if row["counted"] and date == today:
            today_count += 1
        if row["status"] == "pending":
            pending += 1
        if bounds is None or bounds[0] <= date <= bounds[1]:
            filtered.append(row)
            daily[key] += int(row["counted"])
            if row["chat_id"] and row["counted"]:
                chat_counts[row["chat_id"]] += 1

    if bounds is not None:
        start, end = bounds
        for offset in range((end - start).days + 1):
            daily.setdefault((start + timedelta(days=offset)).isoformat(), 0)
    page_count = max(1, (len(filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), page_count)
    offset = (page - 1) * PAGE_SIZE
    history = filtered[offset:offset + PAGE_SIZE]
    for row in history:
        row["chat_count"] = chat_counts[row["chat_id"]] if row["chat_id"] else None
    return {"today_count": today_count, "period_count": sum(daily.values()), "pending_count": pending,
            "checked_count": sum(row["status"] != "pending" for row in filtered),
            "daily": [{"day": key, "count": daily[key]} for key in sorted(daily, reverse=True)],
            "history": history, "page": page, "pages": page_count,
            "reset_at": cutoffs.get(today.isoformat())}


class BotDashboard:
    def __init__(self):
        self.lock = Lock()
        self.token = os.environ.get("ZALO_BOT_TOKEN", "").strip()
        self.state = "stopped"
        self.connection = None
        self.photo = None
        self.error = None
        self.stop_event = Event()

    def progress(self, field, value):
        with self.lock:
            setattr(self, field, value)

    def start(self, supplied_token):
        with self.lock:
            if self.state in {"running", "starting", "stopping"}:
                return False
            token = (supplied_token or "").strip() or self.token
            if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
                raise ValueError("Nhập token Zalo Bot hợp lệ để khởi động.")
            self.token = token
            self.state = "starting"
            self.connection = "connecting"
            self.error = None
            self.stop_event = Event()
            Thread(target=self.run, args=(token, self.stop_event), daemon=True).start()
            return True

    def run(self, token, stop):
        error_text = None
        try:
            zalo_ocr.configure_tesseract()
            with self.lock:
                if not stop.is_set():
                    self.state = "running"
            if not stop.is_set():
                zalo_ocr.run(token, stop, self.progress)
        except Exception as error:
            error_text = str(error).replace(token, "[token]") or type(error).__name__
        finally:
            with self.lock:
                self.state = "error" if error_text else "stopped"
                self.connection = None
                self.photo = None
                self.error = error_text

    def stop(self):
        with self.lock:
            if self.state not in {"running", "starting"}:
                return False
            self.state = "stopping"
            self.stop_event.set()
            return True

    def reset_today(self):
        with self.lock:
            now = datetime.now(VN_TIME)
            day = now.date().isoformat()
            rows = [row for row in load_records(RESET_PATH) if row["day"] != day]
            rows.append({"day": day, "reset_at": now.timestamp()})
            write_records(RESET_PATH, rows)

    def status(self, period, page):
        with self.lock:
            state = {"state": self.state, "connection": self.connection, "current_photo": self.photo,
                     "error": self.error, "token_configured": bool(self.token)}
            resets = load_records(RESET_PATH)
        return {**state, **dashboard_report(period, page, resets)}


def dashboard_app(controller):
    app = quickcode_app(QUICKCODE)
    app.config.update(INTAKE_ORIGIN=QUICKCODE_ADDRESS, INTAKE_HOME="/bot")
    app.register_blueprint(intake)

    @app.get("/bot")
    def index_bot():
        return render_template("bot_dashboard.html")

    @app.get("/api/bot/status")
    def bot_status():
        period = request.args.get("period", "today")
        page = request.args.get("page", 1, type=int)
        if period not in PERIODS:
            return jsonify(error="Khoảng thời gian không hợp lệ."), 400
        try:
            return jsonify(controller.status(period, page)), 200, {"Cache-Control": "no-store"}
        except (OSError, ValueError) as error:
            return jsonify(error=str(error)), 500

    @app.post("/api/bot/<action>")
    def bot_action(action):
        if request.headers.get("Origin") != app.config.get("QUICKCODE_UI_ORIGIN", QUICKCODE_ADDRESS):
            return jsonify(error="Thao tác phải được thực hiện từ bảng điều khiển cục bộ."), 403
        try:
            if action == "start":
                body = request.get_json(silent=True) or {}
                token = body.get("token") if isinstance(body, dict) else None
                if token is not None and not isinstance(token, str):
                    raise ValueError("Token không hợp lệ.")
                if not controller.start(token):
                    return jsonify(error="Bot đang chạy hoặc đang dừng."), 409
            elif action == "stop":
                if not controller.stop():
                    return jsonify(error="Bot không ở trạng thái có thể dừng."), 409
            elif action == "reset":
                controller.reset_today()
            else:
                return jsonify(error="Thao tác không tồn tại."), 404
        except (OSError, ValueError) as error:
            return jsonify(error=str(error)), 400
        return jsonify(ok=True)

    return app


def service_ready(address):
    try:
        with urlopen(address, timeout=2) as response:
            return response.status == 200
    except OSError:
        return False

def main():
    from web import app as ocr_app

    ocr_origin = ocr_app.config["INTAKE_ORIGIN"]
    ocr_address = ocr_origin + "/nhan-anh"
    bot_address = QUICKCODE_ADDRESS + "/bot"
    status_address = QUICKCODE_ADDRESS + "/api/bot/status"
    servers = []
    try:
        ocr_running = service_ready(ocr_address)
        if ocr_running:
            try:
                with urlopen(ocr_origin + "/api/nhan-anh/capabilities", timeout=2) as response:
                    capabilities = json.load(response)
                    batch_supported = capabilities.get("scan_batch") is True and capabilities.get("extension_upload") is True
            except (OSError, ValueError, AttributeError):
                batch_supported = False
            if not batch_supported:
                print("OCR bản cũ vẫn chạy trên cổng 5000. Dừng cửa sổ OCR cũ bằng Ctrl+C, "
                      "rồi mở lại chay_bot.cmd.", file=sys.stderr)
                return 1
        if not service_ready(bot_address):
            servers.append(serve_quickcode(dashboard_app(BotDashboard())))
        if not ocr_running:
            server = make_server("127.0.0.1", 5000, ocr_app, threaded=True)
            Thread(target=server.serve_forever, daemon=True).start()
            servers.append(server)

        try:
            with urlopen(status_address, timeout=2) as response:
                bot = json.load(response)
            if bot["state"] == "stopped" and bot["token_configured"]:
                start = Request(QUICKCODE_ADDRESS + "/api/bot/start", data=b"{}", headers={
                    "Origin": QUICKCODE_ADDRESS, "Content-Type": "application/json",
                })
                with urlopen(start, timeout=3):
                    print("Đã yêu cầu khởi động bot Zalo.")
            elif not bot["token_configured"]:
                print("Chưa có token. Bạn có thể nhập token trên bảng điều khiển bot.")
        except (OSError, ValueError, KeyError):
            print("Chưa tự khởi động được bot. Xem trạng thái trên bảng điều khiển.")

        for address in (QUICKCODE_ADDRESS + "/", ocr_address):
            webbrowser.open_new_tab(address)
        print("OCR và QuickCode đang chạy. Nhấn Ctrl+C để đóng cửa sổ và dừng dịch vụ do nó khởi động.")
        if len(servers) < 2:
            print("Có dịch vụ chạy từ trước. Để dừng các dịch vụ đó, hãy dùng cửa sổ đã khởi động chúng.")
            print(f"Bạn cũng có thể dừng bot Zalo trên bảng điều khiển: {bot_address}")
        while True:
            time.sleep(1)
    except (OSError, SystemExit):
        print("Không mở được dịch vụ. Kiểm tra chương trình đang dùng cổng 5000 hoặc 8765.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        for server in reversed(servers):
            server.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
