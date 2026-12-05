"""Central Zalo intake and QuickCode, behind an HTTPS reverse proxy."""

from getpass import getpass
import logging
import os
import sqlite3
import sys
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

from werkzeug.serving import make_server

from account_access import ACCOUNT_DB, add_account, enabled_image_profiles, install_accounts
from bot_dashboard import BotDashboard, dashboard_app
from zalo_web_intake import process_photo_job


def load_server_env():
    """Load simple KEY=VALUE settings; the process environment takes priority."""
    path = Path(__file__).with_name(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if separator and name in {"GEMINI_API_KEY", "SCAN_SERVER_ORIGIN"}:
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            os.environ.setdefault(name, value)


def create_app(origin):
    url = urlsplit(origin)
    if url.scheme not in {"http", "https"} or not url.hostname:
        raise SystemExit("SCAN_SERVER_ORIGIN phải là một URL HTTP hoặc HTTPS.")
    app = dashboard_app(BotDashboard())
    app.config.update(INTAKE_QUEUE_UPLOAD=True, INTAKE_ORIGIN=origin,
                      TRUSTED_HOSTS=["127.0.0.1", url.hostname],
                      QUICKCODE_UI_ORIGIN=origin, MAX_CONTENT_LENGTH=32 * 1024 * 1024)
    install_accounts(app, secure=url.scheme == "https")
    return app


def main():
    load_server_env()
    if len(sys.argv) > 1:
        if len(sys.argv) != 3 or sys.argv[1] != "create-admin":
            raise SystemExit("Dùng: python scan_server.py create-admin TEN_DANG_NHAP")
        password = getpass("Mật khẩu admin: ")
        if password != getpass("Nhập lại mật khẩu: "):
            raise SystemExit("Mật khẩu không khớp.")
        try:
            username = add_account(ACCOUNT_DB, sys.argv[2], password, "admin")
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        print(f"Đã tạo admin {username}.")
        return
    origin = os.environ.get("SCAN_SERVER_ORIGIN", "http://127.0.0.1:8765").rstrip("/")
    app = create_app(origin)
    server = make_server("127.0.0.1", 8765, app, threaded=True)
    stop = Event()

    def work():
        while not stop.is_set():
            try:
                readers = enabled_image_profiles()
                if not readers or not process_photo_job(readers=readers):
                    stop.wait(1)
            except sqlite3.Error:
                logging.exception("Lỗi SQLite khi xử lý hàng đợi ảnh")
                stop.wait(1)

    worker = Thread(target=work, daemon=True)
    worker.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        worker.join()
        server.server_close()


if __name__ == "__main__":
    main()
