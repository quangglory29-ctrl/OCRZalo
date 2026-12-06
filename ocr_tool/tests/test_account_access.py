from datetime import datetime
from io import BytesIO
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from PIL import Image

from account_access import account_db, add_account, enabled_image_profiles, gemini_settings, install_accounts
from gemini_reader import GeminiReadError
from openai_reader import OPENAI_ENDPOINT, read_openai_codes
from bot_dashboard import BotDashboard, dashboard_app
from quickcode_sync import QuickCodeStore
from zalo_batches import write_records
import bot_dashboard
import zalo_web_intake


class AccountAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        root = Path(self.temp)
        self.path = root / "accounts.sqlite3"
        self.origin = "http://127.0.0.1:8765"
        store = QuickCodeStore(root / "QuickCode.json")
        self.store = store
        write_records(store.path, [{"id": "a", "name": "Mục K380", "used": 3, "limit": 30}])
        self.enterContext(patch.object(bot_dashboard, "QUICKCODE", store))
        self.enterContext(patch.object(zalo_web_intake, "QUICKCODE", store))
        self.enterContext(patch.object(zalo_web_intake, "DB_PATH", root / "photos.sqlite3"))
        add_account(self.path, "admin", "admin-test-pass", "admin")
        self.app = dashboard_app(BotDashboard())
        self.app.config["INTAKE_QUEUE_UPLOAD"] = True
        install_accounts(self.app, self.path, secure=False, scanner_token="test-scanner")
        self.client = self.app.test_client()

    def get(self, path, **kwargs):
        return self.client.get(path, base_url=self.origin, **kwargs)

    def post(self, path, **kwargs):
        return self.client.post(path, base_url=self.origin, **kwargs)

    def csrf(self, path):
        page = self.get(path).get_data(as_text=True)
        return re.search(r'(?:name="csrf" value|data-quickcode-csrf)="([^"]+)"', page)[1]

    def login(self, user, password):
        return self.post("/dang-nhap", data={"csrf": self.csrf("/dang-nhap"),
                                              "username": user, "password": password})

    def test_anonymous_and_scanner_have_separate_access(self):
        self.assertEqual(self.get("/").location, "/dang-nhap")
        route = "/api/scan-batches/%23OCR-000000000001"
        self.assertEqual(self.get(route).status_code, 401)
        headers = {"Authorization": "Bearer test-scanner"}
        self.assertEqual(self.get(route, headers=headers).status_code, 200)
        self.assertEqual(self.get("/bot", headers=headers).location, "/dang-nhap")
        self.assertEqual(self.get("/api/quickcode", headers=headers).status_code, 401)
        self.assertEqual(self.get("/tai-khoan").location, "/dang-nhap")
        self.assertEqual(self.get("/tai-khoan", headers=headers).location, "/dang-nhap")

    def test_expired_login_form_issues_a_fresh_csrf_token(self):
        old_token = self.csrf("/dang-nhap?page=ocr")
        self.client.delete_cookie("zalo_scan_session", domain="127.0.0.1")
        form = {"username": "admin", "password": "admin-test-pass"}
        rejected = self.post("/dang-nhap?page=ocr", data={**form, "csrf": old_token})
        self.assertEqual(rejected.status_code, 400)
        page = rejected.get_data(as_text=True)
        self.assertIn("Phiên đăng nhập đã thay đổi", page)
        fresh_token = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        self.assertNotEqual(fresh_token, old_token)
        self.assertEqual(self.get("/bot").location, "/dang-nhap")
        accepted = self.post("/dang-nhap?page=ocr", data={**form, "csrf": fresh_token})
        self.assertEqual(accepted.location, "/nhan-anh")

    def test_full_notices_skip_baseline_and_reserve_once_per_group(self):
        path = "/api/quickcode/full-notices/g123"
        headers = {"Authorization": "Bearer test-scanner"}
        rows = [{"id": "old", "name": "Old full", "used": 2, "limit": 2},
                {"id": "new", "name": "Mục K380", "used": 1, "limit": 2}]
        write_records(self.store.path, rows)

        def action(name, **values):
            return self.post(path, headers=headers, json={"action": name, **values}).get_json()

        self.assertEqual(self.get(path).status_code, 401)
        self.assertEqual(action("enable")["baseline"], 1)
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [])
        rows[1]["used"] = 2
        write_records(self.store.path, rows)
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [{"id": "new"}])
        first = action("claim", id="new")
        self.assertEqual(first["record"], "Mục K380")
        self.assertFalse(action("claim", id="new")["claimed"])
        self.assertFalse(action("release", id="new", claim="wrong")["ok"])
        self.assertTrue(action("release", id="new", claim=first["claim"])["ok"])
        second = action("claim", id="new")
        self.assertTrue(action("sent", id="new", claim=second["claim"])["ok"])
        self.assertFalse(action("claim", id="new")["claimed"])
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [])
        self.store.count_referral("K380", "g123", "still-full", 0)
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [])

        view = self.store.view()
        view["refs"][1]["used"] = 1
        self.assertTrue(self.store.save(view["refs"], view["edit_revision"])[1])
        self.store.count_referral("K380", "g123", "new-crossing", 0)
        # The scanner did not poll while the item was below its limit.
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [{"id": "new"}])
        again = action("claim", id="new")
        self.assertTrue(again["claimed"])
        self.assertFalse(action("sent", id="new", claim=second["claim"])["ok"])
        self.assertTrue(action("sent", id="new", claim=again["claim"])["ok"])
        self.assertEqual(self.get(path, headers=headers).get_json()["records"], [])

    def test_ocr_progress_shows_filter_count_and_gemini_result(self):
        batch = "#OCR-000000000012"
        path = "/api/scan-batches/%23OCR-000000000012/progress"
        headers = {"Authorization": "Bearer test-scanner"}
        update = {"phase": "uploading", "total": 10, "filtered": 10, "selected": 2}
        self.assertEqual(self.get(path).status_code, 401)
        self.assertEqual(self.post(path, json={**update, "selected": 11}, headers=headers).status_code, 400)
        self.assertEqual(self.post(path, json=update, headers=headers).status_code, 204)
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        self.assertEqual(self.post(path, json=update).status_code, 403)
        progress = self.get(path).get_json()["progress"]
        self.assertEqual((progress["filtered"], progress["selected"], progress["total"]), (10, 2, 10))
        with zalo_web_intake.evidence_db() as db:
            db.execute("""
                INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                    sender_key, digest, mime, image)
                VALUES (1, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1',
                        'digest', 'image/png', X'0102')
            """)
            db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (1,?,'source','')", (batch,))

        def gemini_result(*args, **kwargs):
            in_flight = self.get(path).get_json()["photos"][0]
            self.assertEqual(in_flight["event"], "gemini_requested")
            self.assertIsNone(in_flight["result"])
            return {"N124"}

        with patch.object(zalo_web_intake, "read_codes", side_effect=gemini_result):
            self.assertTrue(zalo_web_intake.process_photo_job("fixture-key"))
        self.assertFalse(zalo_web_intake.process_photo_job("fixture-key"))
        photo = self.get(path).get_json()["photos"][0]
        self.assertEqual((photo["state"], photo["result"], photo["code"]), ("unmatched", "N124", None))
        self.assertEqual(self.get(photo["image_url"]).status_code, 200)
        page = self.get("/nhan-anh?day=2026-12-05&batch=%23OCR-000000000012").get_data(as_text=True)
        self.assertIn('data-batch="' + batch + '"', page)
        self.assertIn("Mã ứng viên", page)
        self.assertIn("Mở ảnh #1", page)
        self.assertIn("Sửa mã", page)
        ocr_page = "/nhan-anh?day=2026-12-05"
        corrected = self.post("/nhan-anh/sua-ma/1", data={"csrf": self.csrf(ocr_page), "code": "N125"},
                              headers={"Origin": "https://example.trycloudflare.com"})
        self.assertEqual(corrected.status_code, 303)
        self.assertIn("N125", self.get(ocr_page).get_data(as_text=True))

    def test_admin_audit_shows_separate_sources_and_missing_uploads(self):
        batch = "#OCR-000000000012"
        path = "/api/scan-batches/%23OCR-000000000012/progress"
        headers = {"Authorization": "Bearer test-scanner"}
        gaps = [{"id": "filtered.1", "position": 1, "day": "2026-12-05", "stage": "filtered",
                 "ocr_text": "OCR bỏ qua <ảnh>"},
                {"id": "received.2", "position": 2, "day": "2026-12-05", "stage": "pending_upload"}]
        update = {"phase": "uploading", "total": 2, "filtered": 2, "selected": 1, "gaps": gaps}
        self.assertEqual(self.post(path, json={**update, "gaps": [{"id": "bad"}]}, headers=headers).status_code, 400)
        self.assertEqual(self.post(path, json=update, headers=headers).status_code, 204)
        with zalo_web_intake.evidence_db() as db:
            db.execute("""
                INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                    sender_key, digest, mime, image)
                VALUES (1, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1',
                        'digest', 'image/png', X'0102')
            """)
            db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (1,?,'received.2','strict')", (batch,))
            db.execute("INSERT INTO photo_local_ocr VALUES (1, ?)", ('["OCR123"]',))
            db.execute("INSERT INTO scan_ocr_text VALUES (?, 'received.2', '2026-12-05', 'Nội dung OCR gốc')", (batch,))
        def saved_gemini_text(*args, capture_text, **kwargs):
            capture_text('{"codes":["gem456 "]}')
            return {"GEM456"}

        with patch.object(zalo_web_intake, "read_codes", side_effect=saved_gemini_text) as reader:
            self.assertTrue(zalo_web_intake.process_photo_job("fixture-key"))
        reader.assert_called_once()
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        page = self.get("/admin/nhat-ky?q=%23OCR-000000000012").get_data(as_text=True)
        for value in ("OCR máy khách", "OCR123", "Gemini", "GEM456", "Bộ lọc OCR đã loại", "filtered.1"):
            self.assertIn(value, page)
        self.assertEqual(page.count("received.2"), 1)
        for value in ("Nội dung OCR gốc", "OCR bỏ qua &lt;ảnh&gt;", "gem456 "):
            self.assertIn(value, page)
        caution = self.get("/nhan-anh/caution?day=2026-12-05").get_data(as_text=True)
        for value in ("Nội dung OCR gốc", "OCR bỏ qua", "gem456 "):
            self.assertNotIn(value, caution)

    def test_parallel_sources_count_matches_once_and_show_caution(self):
        path = "/admin/tich-hop"
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        csrf = self.csrf(path)
        with account_db(self.path) as db:
            db.execute("INSERT INTO settings VALUES ('gemini_key', 'test-gemini')")
        form = {"csrf": csrf, "action": "create", "provider": "openai", "name": "GPT dự phòng",
                "model": "gpt-4.1-mini", "api_key": "fixture-gpt"}
        self.assertEqual(self.post(path, data=form).status_code, 303)
        self.assertEqual(len(enabled_image_profiles(self.path)), 1)
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "enable", "profile_id": 1}).status_code, 303)
        readers = enabled_image_profiles(self.path)
        self.assertEqual(len(readers), 2)
        self.assertIn("gpt-4.1-mini", [reader["model"] for reader in readers])
        write_records(self.store.path, [{"id": "a", "name": "Mục K380", "used": 0, "limit": 30},
                                        {"id": "b", "name": "Mục N124", "used": 0, "limit": 30}])
        batch = "#OCR-000000000026"
        with zalo_web_intake.evidence_db() as db:
            for photo_id in range(1, 5):
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, mime, image)
                    VALUES (?, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1', ?, 'image/png', ?)
                """, (photo_id, str(photo_id), bytes([photo_id])))
                db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (?,?,?,'soft')",
                           (photo_id, batch, str(photo_id)))
        barrier = Barrier(2, timeout=5)

        def gemini(image, *args, **kwargs):
            barrier.wait()
            return {"K380"} if image != b"\x04" else {"K380", "N124"}

        def gpt(image, *args, **kwargs):
            barrier.wait()
            if image == b"\x03":
                raise GeminiReadError("OpenAI trả HTTP 429.")
            if image == b"\x04":
                return set()
            return {"N124"} if image == b"\x02" else {"K380"}

        with (patch.object(zalo_web_intake, "read_codes", side_effect=gemini),
              patch.object(zalo_web_intake, "read_openai_codes", side_effect=gpt)):
            while zalo_web_intake.process_photo_job(readers=readers):
                pass
        self.assertEqual([row["used"] for row in self.store.read()], [3, 1])
        self.store.count_photo_codes(["K380", "N124"], 2)
        self.assertEqual([row["used"] for row in self.store.read()], [3, 1])
        self.post("/dang-xuat", data={"csrf": self.csrf("/dang-xuat")})
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        caution = self.get("/nhan-anh/caution?day=2026-12-05").get_data(as_text=True)
        self.assertIn("Các cấu hình khớp mã khác nhau", caution)
        self.assertIn("OpenAI trả HTTP 429", caution)
        self.assertIn("Mã đối chiếu QuickCode <code>K380, N124", caution)
        self.assertNotIn("fixture-gpt", caution)
        self.assertNotIn("Ảnh #1", caution)
        lookup = self.get("/nhan-anh?day=2026-12-05").get_data(as_text=True)
        self.assertIn('id="caution"', lookup)
        self.assertIn("category=uncertain", lookup)
        errors = self.get("/nhan-anh/caution?day=2026-12-05&category=error").get_data(as_text=True)
        self.assertIn("Ảnh #3", errors)
        self.assertNotIn("Ảnh #2", errors)
        uncertain = self.get("/nhan-anh/caution?day=2026-12-05&category=uncertain").get_data(as_text=True)
        self.assertIn("Ảnh #2", uncertain)
        self.assertIn("Ảnh #4", uncertain)
        self.assertNotIn("Ảnh #3", uncertain)
        self.assertEqual(self.get("/nhan-anh/caution?category=invalid").status_code, 400)
        progress = self.get("/api/scan-batches/%23OCR-000000000026/progress").get_json()["photos"]
        self.assertEqual(next(row for row in progress if row["id"] == 2)["resolved_codes"], ["K380", "N124"])
        self.assertEqual(next(row for row in progress if row["id"] == 4)["state"], "needs_review")

    def test_branch_counts_only_for_enabled_unique_match_without_conflicting_code(self):
        branch = "PVcomBank Hoàng Văn Thụ"
        write_records(self.store.path, [
            {"id": "a", "name": "PVcomBank 999", "lastCode": "K380", "used": 0, "limit": 30, "branchName": branch},
            {"id": "b", "name": "Mã N124", "used": 0, "limit": 30},
            {"id": "c", "name": "Mục 1", "used": 0, "limit": 30, "branchName": "PVcomBank Hà Nội"},
            {"id": "d", "name": "Mục 2", "used": 0, "limit": 30, "branchName": "PVCOMBANK Ha Noi"},
        ])
        cases = [
            ("pvcombank  hoang van thu", "empty", set(), "counted"),
            (branch, "filled", {"K380"}, "counted"),
            (branch, "filled", {"N124"}, "needs_review"),
            (branch, "unknown", set(), "needs_review"),
            ("PVcomBank Hà Nội", "empty", set(), "needs_review"),
            ("PVcomBank Chi nhánh khác", "filled", {"N124"}, "counted"),
        ]
        with zalo_web_intake.evidence_db() as db:
            for photo_id, _ in enumerate(cases, 1):
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, mime, image)
                    VALUES (?, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1', ?, 'image/png', ?)
                """, (photo_id, str(photo_id), bytes([photo_id])))
                db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (?,'#OCR-000000000012',?,'strict')",
                           (photo_id, str(photo_id)))
        self.assertEqual(self.get("/api/nhan-anh/capabilities", headers={"Authorization": "Bearer test-scanner"})
                         .get_json()["branch_scan"], True)

        def read_branch(image, *args, capture_branch, **kwargs):
            name, status, codes, _ = cases[image[0] - 1]
            capture_branch({"branch": name, "referralStatus": status})
            return codes

        with patch.object(zalo_web_intake, "read_codes", side_effect=read_branch) as reader:
            while zalo_web_intake.process_photo_job("fixture-key"):
                pass
        self.assertEqual(reader.call_count, len(cases))
        self.assertEqual([ref["used"] for ref in self.store.read()], [2, 1, 0, 0])
        self.assertTrue(self.store.count_photo_branch(zalo_web_intake.normalize_branch(branch), "a", [], 1))
        self.assertEqual(self.store.read()[0]["used"], 2)
        with zalo_web_intake.evidence_db() as db:
            states = [row["state"] for row in db.execute("SELECT state FROM photo_jobs ORDER BY photo_id")]
        self.assertEqual(states, [case[3] for case in cases])
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        caution = self.get("/nhan-anh/caution?day=2026-12-05").get_data(as_text=True)
        self.assertIn("Mã giới thiệu và chi nhánh khớp hai mục khác nhau", caution)
        self.assertIn("Chi nhánh khớp nhiều mục QuickCode", caution)
        history = self.get("/nhan-anh?day=2026-12-05").get_data(as_text=True)
        self.assertIn("Chi nhánh · " + branch, history)

    def test_gpt_reader_uses_image_input_and_reads_structured_output(self):
        def respond(request, timeout):
            self.assertEqual(request.full_url, OPENAI_ENDPOINT)
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            payload = json.loads(request.data)
            self.assertFalse(payload["store"])
            self.assertEqual(payload["input"][0]["content"][0]["image_url"], "data:image/png;base64,YWJj")
            self.assertEqual(payload["text"]["format"]["type"], "json_schema")
            self.assertIn("referralStatus", payload["text"]["format"]["schema"]["required"])
            body = {"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": '{"codes":["k380","0906431755"],"branch":"","referralStatus":"unknown"}'}]}]}
            return BytesIO(json.dumps(body).encode())

        captured = []
        fields = []
        with patch("openai_reader.urlopen", side_effect=respond):
            self.assertEqual(read_openai_codes(b"abc", "image/png", "test-key", "gpt-4.1-mini",
                                               capture_text=captured.append, capture_branch=fields.append),
                             {"K380", "0906431755"})
        self.assertEqual(json.loads(captured[0]), fields[0])

    def test_gemini_reads_branch_in_same_response_as_codes(self):
        raw = {"codes": [], "branch": "PVcomBank Hoàng Văn Thụ", "referralStatus": "empty"}

        def respond(request, timeout):
            payload = json.loads(request.data)
            schema = payload["generationConfig"]["responseSchema"]
            self.assertIn("branch", schema["required"])
            return BytesIO(json.dumps({"candidates": [{"finishReason": "STOP", "content": {
                "parts": [{"text": json.dumps(raw)}]
            }}]}).encode())

        captured = []
        with patch("gemini_reader.urlopen", side_effect=respond) as provider:
            self.assertEqual(zalo_web_intake.read_codes(b"abc", "image/png", "fixture-key", reverse=True,
                                                       capture_branch=captured.append), set())
        provider.assert_called_once()
        self.assertEqual(captured, [raw])

    def test_ocr_returns_only_twenty_rows_per_page_with_search(self):
        day, batch = "2026-12-05", "#OCR-000000000012"
        with zalo_web_intake.evidence_db() as db:
            for photo_id in range(1, 26):
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, code, mime, image)
                    VALUES (?, 'Chat', ?, ?, ?, 'g123', '1', ?, 'N124', 'image/png', X'0102')
                """, (photo_id, "Minh An" if photo_id <= 21 else "Khác", day + "T12:34", day, str(photo_id)))
                db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (?,?,?,'')",
                           (photo_id, batch, str(photo_id)))
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        base = "/nhan-anh?day=" + day
        for suffix, first, last in [("", 25, 6), ("&page=2&log_page=2", 5, 1),
                                    ("&code=Minh+An", 21, 2), ("&code=Minh+An&page=2&log_page=2", 1, 1)]:
            page = self.get(base + suffix).get_data(as_text=True)
            ids = list(range(first, last - 1, -1))
            links = list(map(int, re.findall(r'href="/nhan-anh/bang-chung/(\d+)"', page)))
            self.assertEqual(links, ids + ids)
        path = "/api/scan-batches/%23OCR-000000000012/progress"
        first = self.get(path).get_json()
        self.assertEqual(first["totals"]["received"], 25)
        self.assertTrue(first["more"])
        self.assertEqual([photo["id"] for photo in first["photos"]], list(range(25, 5, -1)))
        second = self.get(path + "?page=2").get_json()
        self.assertFalse(second["more"])
        self.assertEqual([photo["id"] for photo in second["photos"]], list(range(5, 0, -1)))

    def test_admin_grants_account_with_quickcode_and_ocr_access(self):
        self.assertEqual(self.login("admin", "wrong-password").status_code, 401)
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        admin_page = self.get("/").get_data(as_text=True)
        self.assertIn("Điều khiển bot", admin_page)
        self.assertIn('data-quickcode-shared="1"', admin_page)
        self.assertEqual(self.get("/bot").status_code, 200)
        self.assertEqual(self.post("/admin/tai-khoan").status_code, 400)
        new_account = {"csrf": self.csrf("/admin/tai-khoan"), "username": "nguoi-xem",
                       "password": "viewer-test-pass"}
        self.assertEqual(self.post("/admin/tai-khoan", data=new_account).status_code, 302)
        self.assertEqual(self.post("/dang-xuat", data={"csrf": self.csrf("/dang-xuat")}).status_code, 302)
        self.assertEqual(self.login("nguoi-xem", "viewer-test-pass").status_code, 302)
        refs = self.get("/?q=K380").get_data(as_text=True)
        self.assertIn('data-quickcode-shared="1"', refs)
        self.assertNotIn('data-quickcode-viewer="1"', refs)
        self.assertIn('id="refList"', refs)
        self.assertIn('id="btnShowAdd"', refs)
        self.assertIn("Mục K380", [row["name"] for row in self.get("/api/quickcode").get_json()["refs"]])
        self.assertNotIn("Điều khiển bot", refs)
        self.assertIn('href="/tai-khoan">Tài khoản', refs)
        member = self.get("/tai-khoan")
        self.assertEqual(member.status_code, 200)
        self.assertEqual(member.headers["Cache-Control"], "no-store")
        self.assertIn('value="test-scanner"', member.get_data(as_text=True))
        self.assertNotIn("Tài khoản hiện có", member.get_data(as_text=True))
        ocr = self.get("/nhan-anh").get_data(as_text=True)
        self.assertIn("Số liệu OCR Zalo", ocr)
        self.assertIn("Đối chiếu với QuickCode", ocr)
        self.assertIn("Nhật ký ảnh đã lưu", ocr)
        self.assertIn('id="intake-form"', ocr)
        self.assertNotIn('href="/nhan-anh/bang-chung/', ocr)
        for path in ("/bot", "/admin/tai-khoan", "/admin/tich-hop", "/admin/nhat-ky"):
            self.assertEqual(self.get(path).status_code, 403, path)
        self.assertEqual(self.post("/api/quickcode/dem-anh").status_code, 403)
        self.assertEqual(self.get("/nhan-anh/bang-chung/1").status_code, 404)
        self.assertEqual(self.post("/nhan-anh/sua-ma/1").status_code, 403)
        self.assertEqual(self.post("/nhan-anh/sua-ma/1", headers={"Origin": self.origin}).status_code, 404)
        self.assertEqual(self.post("/nhan-anh/dong-bo/1", headers={"Origin": self.origin}).status_code, 404)
        self.assertEqual(self.post("/api/quickcode").status_code, 403)
        self.assertEqual(self.post("/dang-xuat", data={"csrf": self.csrf("/dang-xuat")}).status_code, 302)
        self.assertEqual(self.get("/nhan-anh").location, "/dang-nhap?page=ocr")
        response = self.post("/dang-nhap?page=ocr", data={
            "csrf": self.csrf("/dang-nhap?page=ocr"), "username": "nguoi-xem", "password": "viewer-test-pass"})
        self.assertEqual(response.location, "/nhan-anh")

    def test_viewer_configures_shared_quickcode_through_tunnel(self):
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        path = "/api/quickcode"
        origin = {"Origin": "https://ocr.example.test"}
        headers = {**origin, "X-CSRF-Token": self.csrf("/")}

        def put(path, data, request_headers=headers):
            return self.client.put(path, base_url=self.origin, json=data, headers=request_headers)

        view = self.get(path).get_json()
        original = view["refs"][0]
        original.update(used=4, limit=40, stopped=True)
        payload = {"refs": view["refs"], "edit_revision": view["edit_revision"]}
        self.assertEqual(put(path, payload, origin).status_code, 403)
        self.assertEqual(put(path, payload, {**origin, "X-CSRF-Token": "wrong"}).status_code, 403)
        response = put(path, payload)
        self.assertEqual(response.status_code, 200)
        saved = response.get_json()
        saved["refs"][0]["used"] -= 2
        saved["refs"].append({"id": "b", "name": "Mục N124", "used": 0, "limit": 30})
        response = put(path, {"refs": saved["refs"], "edit_revision": saved["edit_revision"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(row["id"], row["used"], row["limit"]) for row in self.store.read()],
                         [("a", 2, 40), ("b", 0, 30)])
        self.assertTrue(self.store.read()[0]["stopped"])
        self.assertEqual(put(path + "/settings", {"strict_matching": False}).status_code, 200)
        self.assertFalse(self.get(path + "/settings").get_json()["strict_matching"])
        response = self.post(path, headers=headers, json={"refs": [self.store.read()[1]],
                                                          "replace_revision": response.get_json()["revision"]})
        self.assertEqual(response.status_code, 201)
        self.assertEqual([row["id"] for row in self.store.read()], ["b"])
        self.assertEqual(len(list(self.store.path.parent.glob("QuickCode.backup-*.json"))), 1)

    def test_viewer_can_manage_own_rows_and_import_without_replacing(self):
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        csrf = self.csrf("/")
        endpoint = "/quickcode/muc"
        self.assertEqual(self.post(endpoint, data={"action": "delete", "csrf": csrf, "id": "a"}).status_code, 403)
        self.assertEqual(self.post(endpoint, data={"action": "add", "csrf": csrf, "name": "Own Z123",
                                                   "limit": "15", "qc_owner": "admin"}).status_code, 303)
        mine = next(row for row in self.store.read() if row["name"] == "Own Z123")
        self.assertEqual(mine["qc_owner"], "viewer")
        public_refs = {row["id"]: row for row in self.get("/api/quickcode/cua-toi").get_json()["refs"]}
        self.assertTrue(public_refs[mine["id"]]["canEdit"])
        self.assertFalse(public_refs["a"]["canEdit"])
        self.assertNotIn("qc_owner", public_refs[mine["id"]])
        self.store.count_referral("Z123", "g1", "message", 0)
        self.assertEqual(self.post(endpoint, data={"action": "edit", "csrf": csrf, "id": mine["id"],
                                                   "name": "Renamed Z123", "limit": "20"}).status_code, 303)
        edited = next(row for row in self.store.read() if row["id"] == mine["id"])
        self.assertEqual(edited["used"], 1)
        self.assertEqual(edited["limit"], 20)

        incoming = [{"id": "a", "name": "Imported Y123", "limit": 10, "used": 2,
                     "qc_owner": "admin", "ocr_counted": ["forged"]},
                    {"name": "Duplicate K380", "limit": 30}]
        upload = {"action": "import", "csrf": csrf,
                  "json_file": (BytesIO(json.dumps(incoming).encode()), "QuickCode.json")}
        self.assertEqual(self.post(endpoint, data=upload).status_code, 303)
        rows = self.store.read()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["id"], "a")
        self.assertEqual(rows[-1]["qc_owner"], "viewer")
        self.assertNotEqual(rows[-1]["id"], "a")
        self.assertNotIn("ocr_counted", rows[-1])
        self.assertEqual(rows[-1]["used"], 2)
        self.assertEqual(self.post(endpoint, data={"action": "delete", "id": mine["id"]}).status_code, 400)
        self.assertEqual(self.post(endpoint, data={"action": "delete", "csrf": csrf, "id": mine["id"]}).status_code, 303)
        self.assertEqual(len(self.store.read()), 2)

    def test_admin_can_view_edit_enable_and_disable_each_gemini_profile(self):
        path = "/admin/tich-hop"
        self.assertEqual(self.get(path).status_code, 302)
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        csrf = self.csrf(path)
        endpoint = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-test:generateContent"
        old_key, key = "legacy-test-key", "backup-test-key"
        with account_db(self.path) as db:
            db.executemany("INSERT INTO settings VALUES (?, ?)", [("gemini_url", endpoint), ("gemini_key", old_key)])
        self.assertEqual(gemini_settings(self.path), (endpoint, old_key))
        create = {"csrf": csrf, "action": "create", "name": "Dự phòng", "endpoint": endpoint, "api_key": key}
        self.assertEqual(self.post(path, data=create).status_code, 303)
        self.assertEqual(gemini_settings(self.path), (endpoint, old_key))
        response = self.get(path)
        page = response.get_data(as_text=True)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn(old_key, page)
        self.assertIn(key, page)
        self.assertIn("Đang bật", page.split('data-profile-id="0"')[1].split("</section>")[0])
        self.assertIn("Đang tắt", page.split('data-profile-id="1"')[1].split("</section>")[0])
        self.assertEqual(self.post(path, data={"action": "enable", "profile_id": 1}).status_code, 400)
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "enable", "profile_id": 99}).status_code, 400)
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "enable", "profile_id": 1}).status_code, 303)
        self.assertEqual(gemini_settings(self.path), (endpoint, key))
        self.assertEqual({reader["id"] for reader in enabled_image_profiles(self.path)}, {0, 1})
        edit = {**create, "action": "edit", "profile_id": 1, "name": "Gemini chính", "api_key": ""}
        self.assertEqual(self.post(path, data=edit).status_code, 303)
        page = self.get(path).get_data(as_text=True)
        self.assertIn("Đang bật", page.split('data-profile-id="1"')[1].split("</section>")[0])
        self.assertIn("Gemini chính", page)
        self.assertEqual(gemini_settings(self.path), (endpoint, key))
        rejected = self.post(path, data={**edit, "endpoint": "https://example.test/?key=invalid-endpoint-key"})
        self.assertEqual(rejected.status_code, 400)
        self.assertNotIn("invalid-endpoint-key", rejected.get_data(as_text=True))
        self.assertEqual(self.post(path, data={**create, "name": "Gemini số 3", "api_key": "third-test-key"}).status_code, 303)
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "enable", "profile_id": 2}).status_code, 303)
        self.assertEqual({reader["id"] for reader in enabled_image_profiles(self.path)}, {0, 1, 2})
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "disable", "profile_id": 1}).status_code, 303)
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "disable", "profile_id": 2}).status_code, 303)
        self.assertEqual(gemini_settings(self.path), (endpoint, old_key))
        self.assertEqual(self.post(path, data={"csrf": csrf, "action": "disable", "profile_id": 0}).status_code, 303)
        self.assertEqual(enabled_image_profiles(self.path), [])
        self.assertFalse(gemini_settings(self.path)[1])
        self.assertNotIn(key, self.get("/admin/nhat-ky").get_data(as_text=True))
        self.assertNotIn(key, self.get("/nhan-anh").get_data(as_text=True))
        self.post("/dang-xuat", data={"csrf": self.csrf("/dang-xuat")})
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        denied = self.get(path)
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn(key, denied.get_data(as_text=True))
        self.assertEqual(self.get("/admin/nhat-ky").status_code, 403)

    def test_old_primary_and_parallel_profiles_migrate_to_independent_switches(self):
        endpoint, _ = gemini_settings(self.path)
        with account_db(self.path) as db:
            db.execute("DELETE FROM settings WHERE name='image_reader_switches_migrated'")
            db.execute("DELETE FROM image_reader_switches")
            db.execute("INSERT INTO settings VALUES ('gemini_profile_id', '1')")
            db.executemany("INSERT INTO gemini_profiles VALUES (?, ?, ?, ?)",
                           [(number, f"Gemini {number}", endpoint, f"test-{number}") for number in (1, 2, 3)])
            db.execute("INSERT INTO image_reader_options (profile_id, parallel) VALUES (2, 1)")
        install_accounts(dashboard_app(BotDashboard()), self.path, secure=False)
        self.assertEqual({reader["id"] for reader in enabled_image_profiles(self.path)}, {1, 2})
        with account_db(self.path) as db:
            db.execute("UPDATE image_reader_switches SET enabled=0 WHERE profile_id=1")
        install_accounts(dashboard_app(BotDashboard()), self.path, secure=False)
        self.assertEqual({reader["id"] for reader in enabled_image_profiles(self.path)}, {2})

    def test_admin_journal_pages_each_section_after_filtering(self):
        batch, other = "#OCR-000000000012", "#OCR-000000000013"
        with zalo_web_intake.evidence_db() as db:
            for photo_id in range(1, 26):
                subject = batch if photo_id <= 23 else other
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, code, mime, image)
                    VALUES (?, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1', ?, 'N124', 'image/png', X'0102')
                """, (photo_id, str(photo_id)))
                db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (?,?,?,'')",
                           (photo_id, subject, f"photo-{photo_id}"))
                db.execute("INSERT INTO quickcode_notices (chat_id, record_id, state) VALUES (?, ?, 'sent')",
                           (subject, f"notice-{photo_id}"))
                zalo_web_intake.audit_event(db, "received", subject, photo_id, f"event-{photo_id}")
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        path = "/admin/nhat-ky?q=%23OCR-000000000012"
        html = self.get(path).get_data(as_text=True)
        for prefix in ("photo", "notice", "event"):
            self.assertEqual(list(map(int, re.findall(prefix + r"-(\d+)", html))), list(range(23, 3, -1)))
        html = self.get(path + "&jobs_page=2&notices_page=2&events_page=2").get_data(as_text=True)
        for prefix in ("photo", "notice", "event"):
            self.assertEqual(list(map(int, re.findall(prefix + r"-(\d+)", html))), [3, 2, 1])
        self.assertIn("q=%23OCR-000000000012&amp;", html)

    def test_admin_can_delete_images_by_day_without_deleting_metadata(self):
        day, other_day = "2026-12-03", "2026-12-02"
        with zalo_web_intake.evidence_db() as db:
            for photo_id, sent_day in [(1, day), (2, day), (3, other_day)]:
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, code, mime, image)
                    VALUES (?, 'Chat', 'Sender', ?, ?, 'g123', '1', ?, 'K380', 'image/png', X'0102')
                """, (photo_id, sent_day + "T12:34", sent_day, str(photo_id)))
            db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (2,'batch','source','')")
            db.execute("INSERT INTO web_quickcode VALUES (1, 'K380')")
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        path = "/admin/anh?day=" + day
        self.assertIn("Mở ảnh #1", self.get(path).get_data(as_text=True))
        self.assertNotIn("Mở ảnh #3", self.get(path).get_data(as_text=True))
        self.assertEqual(self.get("/nhan-anh/bang-chung/1").status_code, 200)
        csrf = self.csrf(path)
        self.assertEqual(self.post(path, data={"day": day, "csrf": csrf}).status_code, 400)
        self.assertEqual(self.post(path, data={"day": day, "confirm": "yes", "csrf": csrf}).status_code, 303)
        self.assertEqual(self.get("/nhan-anh/bang-chung/1").status_code, 404)
        self.assertEqual(self.get("/nhan-anh/bang-chung/2").status_code, 200)
        self.assertEqual(self.get("/nhan-anh/bang-chung/3").status_code, 200)
        with zalo_web_intake.evidence_db() as db:
            self.assertEqual(db.execute("SELECT code FROM photos WHERE id=1").fetchone()[0], "K380")
            self.assertEqual(db.execute("SELECT code FROM web_quickcode WHERE photo_id=1").fetchone()[0], "K380")
            self.assertEqual(db.execute("SELECT count(*) FROM scan_events WHERE kind='images_deleted'").fetchone()[0], 1)
        self.assertEqual(self.store.read()[0]["used"], 3)
        self.post("/dang-xuat", data={"csrf": self.csrf("/dang-xuat")})
        add_account(self.path, "viewer", "viewer-test-pass")
        self.assertEqual(self.login("viewer", "viewer-test-pass").status_code, 302)
        gallery = self.get(path)
        self.assertEqual(gallery.status_code, 200)
        self.assertIn("Mở ảnh #2", gallery.get_data(as_text=True))
        self.assertNotIn("Xóa dữ liệu", gallery.get_data(as_text=True))
        self.assertEqual(self.get("/nhan-anh/bang-chung/2").data, b"\x01\x02")
        ocr = self.get("/nhan-anh?day=" + day).get_data(as_text=True)
        self.assertIn("/nhan-anh/bang-chung/2", ocr)
        self.assertNotIn("/nhan-anh/bang-chung/1", ocr)
        self.assertEqual(self.post(path, data={"day": day, "confirm": "yes"}).status_code, 403)

    def test_admin_can_erase_weekly_images_and_monthly_ocr_records(self):
        path = "/admin/anh"
        completed_batch, pending_batch = "#OCR-000000000001", "#OCR-000000000002"
        with zalo_web_intake.evidence_db() as db:
            for photo_id, day in ((1, "2026-10-31"), (2, "2026-11-23"), (3, "2026-11-29"), (4, "2026-11-30")):
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, code, mime, image)
                    VALUES (?, 'Chat', 'Sender', ?, ?, 'g123', '1', ?, 'K380', 'image/png', X'0102')
                """, (photo_id, day + "T12:34", day, str(photo_id)))
            db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching,state) VALUES (4,?,'done','','counted')",
                       (completed_batch,))
            db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (3,?,'pending','')", (pending_batch,))
            db.execute("INSERT INTO web_quickcode VALUES (4, 'K380')")
            db.execute("INSERT INTO photo_scan_markers VALUES (4, ?)", (completed_batch,))
            db.execute("INSERT INTO scan_progress VALUES (?, '2026-11-30T12:36', 'submitted', 1, 1, 1)", (completed_batch,))
            zalo_web_intake.audit_event(db, "counted", completed_batch, "4", "K380")
        self.assertEqual(self.login("admin", "admin-test-pass").status_code, 302)
        week_path = path + "?day=2026-11-26&period=week"
        csrf = self.csrf(week_path)
        week = self.get(week_path).get_data(as_text=True)
        self.assertIn("23/11/2026 – 29/11/2026", week)
        self.assertIn("Mở ảnh #2", week)
        self.assertIn("Mở ảnh #3", week)
        self.assertNotIn("Mở ảnh #4", week)
        form = {"csrf": csrf, "confirm": "yes", "day": "2026-11-26", "period": "week", "action": "images"}
        self.assertEqual(self.post(path, data=form).status_code, 303)
        self.assertEqual(self.get("/nhan-anh/bang-chung/2").status_code, 404)
        self.assertEqual(self.get("/nhan-anh/bang-chung/3").status_code, 200)
        month = self.get(path + "?day=2026-11-26&period=month").get_data(as_text=True)
        self.assertIn("01/11/2026 – 30/11/2026", month)
        form.update(period="month", action="records")
        self.assertEqual(self.post(path, data={**form, "confirm": ""}).status_code, 400)
        self.assertEqual(self.post(path, data=form).status_code, 303)
        # A second deletion, with a lower remaining maximum ID, cannot lower the high-water mark.
        self.assertEqual(self.post(path, data={**form, "period": "day", "day": "2026-10-31"}).status_code, 303)
        with zalo_web_intake.evidence_db() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM photos")], [3])
            for table in ("web_quickcode", "photo_jobs", "photo_scan_markers"):
                self.assertIsNone(db.execute(f"SELECT 1 FROM {table} WHERE photo_id=4").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM scan_events WHERE subject=?", (completed_batch,)).fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM scan_progress WHERE batch=?", (completed_batch,)).fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM scan_events WHERE kind='ocr_records_deleted'").fetchone()[0], 2)
        self.assertEqual(self.store.read()[0]["used"], 3)
        image = BytesIO()
        Image.new("RGB", (400, 400), "white").save(image, "PNG")
        image.seek(0)
        sent = datetime.now(zalo_web_intake.VN_TIME)
        manifest = [{"sender": "Sender", "conversation": "Chat", "zalo_photo_id": f"{int(sent.timestamp() * 1000)}.42.g91",
                     "sent_at": sent.strftime("%Y-%m-%dT%H:%M")}]
        response = self.post("/api/scan-batches/%23OCR-000000000003", data={"manifest": json.dumps(manifest),
                                                                           "image_0": (image, "photo.png")})
        self.assertGreater(response.get_json()["photos"][0]["id"], 4)
