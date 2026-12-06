"""Accounts and access policy for the central scan server."""

from contextlib import closing, contextmanager
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from flask import abort, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from gemini_reader import ENDPOINT, GEMINI_URL
from openai_reader import OPENAI_ENDPOINT, OPENAI_MODEL


ACCOUNT_DB = Path(os.environ.get("SCAN_DATA_DIR", Path(__file__).parent)) / "scan_accounts.sqlite3"
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,39}")
SCANNER_ENDPOINTS = {"zalo_web_intake.scan_batch_upload", "zalo_web_intake.intake_capabilities",
                     "zalo_web_intake.full_quickcode_notices", "zalo_web_intake.scan_batch_progress"}
VIEWER_ENDPOINTS = {"index", "refs", "settings", "owned_quickcode_view", "manage_owned_quickcode", "zalo_web_intake.index",
                    "zalo_web_intake.scan", "zalo_web_intake.correct_code", "zalo_web_intake.retry_quickcode"}
VIEWER_READ_ENDPOINTS = {"zalo_web_intake.evidence", "zalo_web_intake.admin_photos", "zalo_web_intake.scan_batch_progress",
                         "zalo_web_intake.caution", "member_account"}


@contextmanager
def account_db(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin', 'viewer'))
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS gemini_profiles (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, endpoint TEXT NOT NULL, api_key TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS image_reader_options (
            profile_id INTEGER PRIMARY KEY, model TEXT NOT NULL DEFAULT '', parallel INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS image_reader_switches (profile_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS login_attempts (address TEXT NOT NULL, at INTEGER NOT NULL)")
        yield db


def add_account(path, username, password, role="viewer"):
    username = username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise ValueError("Tên đăng nhập cần 3–40 ký tự, gồm a–z, 0–9, dấu chấm, gạch ngang hoặc gạch dưới.")
    if not 10 <= len(password) <= 128:
        raise ValueError("Mật khẩu cần 10–128 ký tự.")
    try:
        with account_db(path) as db:
            db.execute("INSERT INTO users VALUES (?, ?, ?)", (username, generate_password_hash(password), role))
    except sqlite3.IntegrityError:
        raise ValueError("Tên đăng nhập đã tồn tại.") from None
    return username


def default_gemini_profile(db):
    stored = dict(db.execute("SELECT name, value FROM settings WHERE name IN ('gemini_url', 'gemini_key')"))
    key = stored.get("gemini_key")
    switch = db.execute("SELECT enabled FROM image_reader_switches WHERE profile_id=0").fetchone()
    return {"id": 0, "name": "Cấu hình đã lưu trước đây" if key else "Cấu hình từ .env", "model": "",
            "enabled": switch["enabled"] if switch else 0,
            "endpoint": stored.get("gemini_url", ENDPOINT),
            "api_key": key or os.environ.get("GEMINI_API_KEY", "").strip()}


def gemini_settings(path=ACCOUNT_DB):
    for profile in enabled_image_profiles(path):
        if GEMINI_URL.fullmatch(profile["endpoint"]):
            return profile["endpoint"], profile["api_key"]
    return ENDPOINT, ""


def image_profiles(db):
    return [*db.execute("""
        SELECT p.*, COALESCE(o.model, '') AS model, COALESCE(s.enabled, 0) AS enabled
        FROM gemini_profiles p LEFT JOIN image_reader_options o ON o.profile_id=p.id
        LEFT JOIN image_reader_switches s ON s.profile_id=p.id ORDER BY p.id DESC
    """), default_gemini_profile(db)]


def enabled_image_profiles(path=ACCOUNT_DB):
    with account_db(path) as db:
        return [dict(profile) for profile in image_profiles(db) if profile["enabled"] and profile["api_key"]]


def install_accounts(app, path=ACCOUNT_DB, *, secure=True, scanner_token=""):
    with account_db(path) as db:
        if db.execute("INSERT OR IGNORE INTO settings VALUES ('image_reader_switches_migrated', '1')").rowcount:
            db.execute("""
                INSERT OR IGNORE INTO image_reader_switches VALUES (COALESCE((
                    SELECT p.id FROM gemini_profiles p JOIN settings s ON p.id=s.value WHERE s.name='gemini_profile_id'
                ), 0), 1)
            """)
            db.execute("""
                INSERT OR IGNORE INTO image_reader_switches SELECT profile_id, 1 FROM image_reader_options WHERE parallel=1
            """)
        db.execute("INSERT OR IGNORE INTO settings VALUES ('session_key', ?)", (secrets.token_hex(32),))
        app.secret_key = db.execute("SELECT value FROM settings WHERE name = 'session_key'").fetchone()[0]
        db.execute("INSERT OR IGNORE INTO settings VALUES ('scanner_token', ?)", (secrets.token_urlsafe(32),))
        if not scanner_token:
            scanner_token = db.execute("SELECT value FROM settings WHERE name = 'scanner_token'").fetchone()[0]
    app.config.update(SESSION_COOKIE_NAME="zalo_scan_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=secure,
                      AUTH_ACCOUNTS_ENABLED=True)
    dummy_hash = generate_password_hash(secrets.token_hex(16))

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def valid_csrf(value):
        expected = session.get("csrf", "")
        return bool(expected and hmac.compare_digest(expected.encode(), value.encode()))

    def check_csrf():
        if not valid_csrf(request.form.get("csrf", "")):
            abort(400)

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.extensions["check_account_csrf"] = check_csrf
    app.extensions["valid_account_csrf"] = valid_csrf
    app.extensions["gemini_settings"] = lambda: gemini_settings(path)

    @app.before_request
    def enforce_roles():
        g.auth_user = None
        endpoint = request.endpoint
        if endpoint in {None, "login", "static"}:
            return None
        if endpoint in SCANNER_ENDPOINTS:
            scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
            if scheme.lower() == "bearer" and hmac.compare_digest(scanner_token.encode(), supplied.encode()):
                return None
        username = session.get("username")
        if username:
            with account_db(path) as db:
                g.auth_user = db.execute("SELECT username, role FROM users WHERE username = ?", (username,)).fetchone()
        if g.auth_user is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Cần đăng nhập hoặc mã máy quét."), 401
            if endpoint == "zalo_web_intake.index":
                return redirect(url_for("login", page="ocr"))
            return redirect(url_for("login"))
        if (g.auth_user["role"] == "admin" or endpoint in VIEWER_ENDPOINTS or endpoint == "logout"
                or (endpoint in VIEWER_READ_ENDPOINTS and request.method in {"GET", "HEAD"})):
            return None
        abort(403)

    @app.after_request
    def private_pages(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/dang-nhap", methods=["GET", "POST"])
    def login():
        destination = "zalo_web_intake.index" if request.args.get("page") == "ocr" else "index"
        if request.method == "GET":
            if session.get("username"):
                with account_db(path) as db:
                    if db.execute("SELECT 1 FROM users WHERE username = ?", (session["username"],)).fetchone():
                        return redirect(url_for(destination))
                session.clear()
            return render_template("account_login.html")
        if not valid_csrf(request.form.get("csrf", "")):
            return render_template("account_login.html",
                                   error="Phiên đăng nhập đã thay đổi. Vui lòng nhập lại thông tin."), 400
        name = request.form.get("username", "").strip().lower()[:40]
        password = request.form.get("password", "")
        now = int(time.time())
        address = (request.remote_addr or "") + ":" + name
        with account_db(path) as db:
            db.execute("DELETE FROM login_attempts WHERE at <= ?", (now - 300,))
            count = db.execute("SELECT COUNT(*) FROM login_attempts WHERE address = ?", (address,)).fetchone()[0]
            if count >= 10:
                return render_template("account_login.html", error="Thử đăng nhập lại sau vài phút."), 429
            db.execute("INSERT INTO login_attempts VALUES (?, ?)", (address, now))
            user = db.execute("SELECT password_hash FROM users WHERE username = ?", (name,)).fetchone()
        if len(password) > 128 or not check_password_hash(user["password_hash"] if user else dummy_hash, password) or not user:
            return render_template("account_login.html", error="Tên đăng nhập hoặc mật khẩu không đúng."), 401
        session.clear()
        session["username"] = name
        return redirect(url_for(destination))

    @app.route("/dang-xuat", methods=["GET", "POST"])
    def logout():
        if request.method == "POST":
            check_csrf()
            session.clear()
            return redirect(url_for("login"))
        return render_template("account_logout.html")

    @app.get("/tai-khoan")
    def member_account():
        return render_template("member_account.html", scanner_token=scanner_token)

    @app.route("/admin/tai-khoan", methods=["GET", "POST"])
    def accounts():
        error = ""
        if request.method == "POST":
            check_csrf()
            try:
                add_account(path, request.form.get("username", ""), request.form.get("password", ""))
            except ValueError as exc:
                error = str(exc)
            else:
                return redirect(url_for("accounts"))
        with account_db(path) as db:
            users = db.execute("SELECT username, role FROM users ORDER BY username").fetchall()
        return render_template("account_admin.html", users=users, scanner_token=scanner_token, error=error), 400 if error else 200

    @app.route("/admin/tich-hop", methods=["GET", "POST"])
    def integrations():
        error = ""
        if request.method == "POST":
            check_csrf()
            action = request.form.get("action")
            profile_id = request.form.get("profile_id", type=int)
            with account_db(path) as db:
                if action in {"enable", "disable"}:
                    profile = (default_gemini_profile(db) if profile_id == 0 else
                               db.execute("SELECT * FROM gemini_profiles WHERE id = ?", (profile_id,)).fetchone())
                    if not profile or not profile["api_key"]:
                        error = "Cấu hình không tồn tại hoặc chưa có API key."
                    else:
                        db.execute("""INSERT INTO image_reader_switches VALUES (?, ?)
                                      ON CONFLICT(profile_id) DO UPDATE SET enabled=excluded.enabled""",
                                   (profile_id, int(action == "enable")))
                elif action in {"create", "edit"}:
                    name = request.form.get("name", "").strip()
                    endpoint = request.form.get("endpoint", "").strip()
                    key = request.form.get("api_key", "").strip()
                    provider = request.form.get("provider", "gemini")
                    model = request.form.get("model", "").strip() if provider == "openai" else ""
                    if provider == "openai":
                        endpoint = OPENAI_ENDPOINT
                    if not 1 <= len(name) <= 80:
                        error = "Nhập tên cấu hình từ 1–80 ký tự."
                    elif provider == "openai" and not OPENAI_MODEL.fullmatch(model):
                        error = "Nhập tên model GPT hỗ trợ đọc ảnh."
                    elif provider not in {"gemini", "openai"} or (provider == "gemini" and not GEMINI_URL.fullmatch(endpoint)):
                        error = "Nhập URL generateContent chính thức của Gemini, không kèm API key hoặc query."
                    elif (key or action == "create") and not re.fullmatch(r"[\x21-\x7e]{1,512}", key):
                        error = "Nhập API key hợp lệ."
                    elif action == "edit":
                        changed = db.execute("""
                            UPDATE gemini_profiles SET name = ?, endpoint = ?, api_key = COALESCE(NULLIF(?, ''), api_key)
                            WHERE id = ?
                        """, (name, endpoint, key, profile_id))
                        if not changed.rowcount:
                            error = "Không tìm thấy cấu hình để sửa."
                    else:
                        created = db.execute("INSERT INTO gemini_profiles (name, endpoint, api_key) VALUES (?, ?, ?)",
                                             (name, endpoint, key))
                        profile_id = created.lastrowid
                    if not error:
                        db.execute("""INSERT INTO image_reader_options (profile_id, model) VALUES (?, ?)
                                      ON CONFLICT(profile_id) DO UPDATE SET model=excluded.model""", (profile_id, model))
                else:
                    error = "Thao tác không hợp lệ."
            if not error:
                return redirect(url_for("integrations", saved=action), code=303)
        with account_db(path) as db:
            profiles = [profile for profile in image_profiles(db) if profile["id"] or profile["api_key"]]
            profiles.sort(key=lambda profile: not profile["enabled"])
        return render_template("admin_integrations.html", profiles=profiles,
                               default_endpoint=ENDPOINT, error=error, saved=request.args.get("saved")), 400 if error else 200
