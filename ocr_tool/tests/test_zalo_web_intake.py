from datetime import datetime, timedelta
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

import web
import zalo_web_intake as intake
from quickcode_sync import QUICKCODE_ADDRESS, QuickCodeStore, quickcode_app
from zalo_batches import write_records


class ZaloWebIntakeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GEMINI_API_KEY": ""}))
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db_patch = patch.object(intake, "DB_PATH", Path(self.directory.name) / "photos.sqlite3")
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.ocr_patch = patch.object(intake, "read_referral_code", return_value="K380")
        self.ocr = self.ocr_patch.start()
        self.addCleanup(self.ocr_patch.stop)
        self.sync_patch = patch.object(intake, "urlopen", side_effect=OSError("QuickCode unavailable in test"))
        self.sync_patch.start()
        self.addCleanup(self.sync_patch.stop)
        self.origin = "http://127.0.0.1:5000"
        self.client = web.app.test_client()
        image = BytesIO()
        Image.new("RGB", (10, 10), "white").save(image, format="PNG")
        self.image = image.getvalue()
        self.sent = datetime.now(intake.VN_TIME) - timedelta(days=3)

    def submit(self, sender_id="42", chat_id="g91", name="Triển", sent=None, source=True, scan_batch="",
               reverse=False, reverse_matching="strict", closing_marker="", headers=None):
        sent = sent or self.sent
        source_id = f"{int(sent.timestamp() * 1000)}.{sender_id}.{chat_id}"
        return self.client.post(
            "/api/nhan-anh", base_url=self.origin, headers=headers or {"Origin": self.origin},
            data={"sender": name, "conversation": "App Thắng",
                  "sent_at": sent.strftime("%Y-%m-%dT%H:%M"),
                  "zalo_photo_id": source_id if source else "",
                  "scan_batch": scan_batch,
                  "closing_marker": closing_marker,
                  "reverse_lookup": "true" if reverse else "",
                  "reverse_matching": reverse_matching,
                  "image": (BytesIO(self.image), "zalo.png")},
        )

    def test_extension_can_upload_zalo_photos_directly_to_local_ocr(self):
        extension = {"Origin": "chrome-extension://" + "a" * 32, "X-Zalo-OCR-Extension": "1"}
        capabilities = self.client.get("/api/nhan-anh/capabilities", base_url=self.origin)
        self.assertTrue(capabilities.get_json()["extension_upload"])
        self.assertEqual(self.submit(headers={"Origin": extension["Origin"]}).status_code, 403)
        self.assertEqual(self.submit(headers={**extension, "Origin": "https://example.test"}).status_code, 403)
        self.assertEqual(self.submit(source=False, headers=extension).status_code, 400)
        response = self.submit(headers=extension)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["code"], "K380")

    def test_extension_uses_gemini_and_retries_an_incomplete_result(self):
        extension = {"Origin": "chrome-extension://" + "a" * 32, "X-Zalo-OCR-Extension": "1"}
        result = {"candidates": [{"finishReason": "MAX_TOKENS"}]}

        def gemini_http(request, timeout):
            self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
            self.assertNotIn("test-key", request.full_url)
            part = json.loads(request.data)["contents"][0]["parts"][0]["inlineData"]
            self.assertEqual(part["mimeType"], "image/png")
            return BytesIO(json.dumps(result).encode())

        with (patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
              patch("gemini_reader.urlopen", side_effect=gemini_http) as gemini):
            response = self.submit(headers=extension)
            self.assertEqual(response.status_code, 502)
            result["candidates"][0] = {
                "finishReason": "STOP",
                "content": {"parts": [{"text": '{"codes":["0919803535"]}'}]},
            }
            saved = self.submit(headers=extension).get_json()
            self.assertEqual(saved["code"], "0919803535")
            self.assertFalse(saved["duplicate"])
            self.assertTrue(self.submit(headers=extension).get_json()["duplicate"])
            self.assertEqual(gemini.call_count, 2)
            self.ocr.assert_not_called()

    def test_queued_upload_resumes_by_id_and_counts_once_per_batch(self):
        store = QuickCodeStore(Path(self.directory.name) / "QuickCode.json")
        write_records(store.path, [{"id": "one", "name": "K380", "used": 0, "limit": 50}])
        batch = "/api/scan-batches/%23OCR-041226-QUANGNGUYEN-A1"
        img = BytesIO()
        Image.new("RGB", (400, 400), "white").save(img, "PNG")
        base = int(self.sent.replace(second=0, microsecond=0).timestamp() * 1000)

        def upload(numbers, path=batch):
            data = {}
            items = []
            for index, number in enumerate(numbers):
                items.append({"sender": "A", "conversation": "Nhóm", "zalo_photo_id": f"{base + number}.42.g91",
                              "sent_at": self.sent.strftime("%Y-%m-%dT%H:%M")})
                data[f"image_{index}"] = (BytesIO(img.getvalue()), "photo.png")
            return self.client.post(path, data={**data, "manifest": json.dumps(items)}).get_json()["photos"]

        with (patch.dict(web.app.config, {"INTAKE_QUEUE_UPLOAD": True}),
              patch.object(intake, "QUICKCODE", store),
              patch.object(intake, "read_codes", return_value={"K380"}) as gemini):
            progress_path = batch + "/progress"
            response = self.client.post(progress_path, json={
                "phase": "interrupted", "total": 30, "filtered": 30, "selected": 30,
                "gaps": [{"id": f"{base + 29}.42.g91", "position": 30,
                          "stage": "upload_failed", "day": self.sent.date().isoformat()}],
            })
            self.assertEqual(response.status_code, 204)
            for start in (0, 10):
                self.assertTrue(all(row["status"] == 202 for row in upload(range(start, start + 10))))
            uploaded = {row["source_id"] for row in self.client.get(batch).get_json()["photos"]}
            remaining = [number for number in range(30) if f"{base + number}.42.g91" not in uploaded]
            self.assertEqual(remaining, list(range(20, 30)))
            upload(remaining)
            self.assertEqual(self.client.get(progress_path).get_json()["progress"]["phase"], "submitted")
            upload([0, 20])
            upload([0], batch[:-1] + "2")
            for _ in range(62):
                self.assertTrue(intake.process_photo_job("test-key"))
            self.assertFalse(intake.process_photo_job("test-key"))
            self.assertEqual(gemini.call_count, 31)
            self.assertEqual(store.read()[0]["used"], 31)
            photos = self.client.get(batch).get_json()["photos"]
            self.assertTrue(all(row["state"] == "counted" and row["bytes"] > 0 and row["sender"] == "A"
                                for row in photos))
            with intake.evidence_db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM scan_photo_gaps").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM scan_events WHERE kind = 'counted'").fetchone()[0], 31)

    def test_queued_gemini_matches_candidates_exactly_then_soft_without_guessing(self):
        store = QuickCodeStore(Path(self.directory.name) / "QuickCode.json")
        write_records(store.path, [
            {"id": "one", "name": "Mục 0906431755", "used": 0, "limit": 10},
            {"id": "two", "name": "Mục 0906431756", "used": 0, "limit": 10},
            {"id": "three", "name": "Mục 28103", "used": 0, "limit": 10},
        ])
        batch = "#OCR-000000000012"
        cases = [
            ("", {"0906431755", "28104"}, "0906431755", "counted"),
            ("soft", {"28104", "5555555555"}, "28103", "counted"),
            ("soft", {"0906431757"}, None, "needs_review"),
            ("soft", {"0906431755", "0906431756"}, None, "needs_review"),
            ("strict", {"28104"}, None, "unmatched"),
            ("soft", set(), None, "no_code"),
        ]
        with intake.evidence_db() as db:
            for photo_id, (matching, _, _, _) in enumerate(cases, 1):
                db.execute("""
                    INSERT INTO photos (id, conversation, sender, sent_at, sent_day, conversation_key,
                                        sender_key, digest, mime, image)
                    VALUES (?, 'Chat', 'Sender', '2026-12-05T12:34', '2026-12-05', 'g123', '1', ?, 'image/png', X'0102')
                """, (photo_id, str(photo_id)))
                db.execute("INSERT INTO photo_jobs (photo_id,batch,source_id,matching) VALUES (?,?,?,?)",
                           (photo_id, batch, str(photo_id), matching))
        with (patch.object(intake, "QUICKCODE", store),
              patch.object(intake, "read_codes", side_effect=[codes for _, codes, _, _ in cases]) as gemini):
            while intake.process_photo_job("test-key"):
                pass
        self.assertEqual(gemini.call_count, len(cases))
        self.assertTrue(all(call.kwargs["reverse"] for call in gemini.call_args_list))
        with intake.evidence_db() as db:
            rows = db.execute("""
                SELECT photos.code, photo_jobs.state, scan_events.detail FROM photo_jobs JOIN photos ON photos.id=photo_id
                JOIN scan_events ON subject=batch AND item=CAST(photo_id AS TEXT) AND kind='gemini_result'
                ORDER BY photo_id
            """).fetchall()
        self.assertEqual([tuple(row) for row in rows], [(code, state, ", ".join(sorted(codes)))
                                                        for _, codes, code, state in cases])
        self.assertEqual([row["used"] for row in store.read()], [1, 0, 1])

    def test_queued_reverse_combines_client_ocr_and_gemini(self):
        store = QuickCodeStore(Path(self.directory.name) / "QuickCode.json")
        write_records(store.path, [{"id": "one", "name": "Mục 28103", "used": 0, "limit": 10}])
        batch = "/api/scan-batches/%23OCR-041226-QUANGNGUYEN-A1"
        base = int(self.sent.replace(second=0, microsecond=0).timestamp() * 1000)

        def upload(number, matching, candidates):
            image = BytesIO()
            Image.new("RGB", (400, 400), (number, 255, 255)).save(image, "PNG")
            image.seek(0)
            item = {"sender": "A", "conversation": "Nhóm", "zalo_photo_id": f"{base + number}.42.g91",
                    "sent_at": self.sent.strftime("%Y-%m-%dT%H:%M"), "reverse_lookup": "true",
                    "reverse_matching": matching, "ocr_candidates": json.dumps(candidates), "ocr_text": "Original OCR 28104"}
            return self.client.post(batch, data={"manifest": json.dumps([item]),
                                                 "image_0": (image, "photo.png")}).get_json()["photos"][0]

        with (patch.dict(web.app.config, {"INTAKE_QUEUE_UPLOAD": True}),
              patch.object(intake, "QUICKCODE", store),
              patch.object(intake, "read_codes", side_effect=[set(), {"28103"}, set()])):
            self.assertEqual(upload(0, "soft", ["invalid code"])["status"], 400)
            self.assertEqual(upload(1, "soft", ["28104"])["status"], 202)
            self.assertEqual(upload(2, "soft", ["28104"])["status"], 202)
            self.assertEqual(upload(3, "strict", ["28104"])["status"], 202)
            while intake.process_photo_job("test-key"):
                pass
        self.assertEqual(store.read()[0]["used"], 2)
        with intake.evidence_db() as db:
            rows = db.execute("SELECT state, sources FROM photo_jobs JOIN photo_ai_results USING(photo_id) ORDER BY photo_id").fetchall()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM scan_ocr_text WHERE raw='Original OCR 28104'").fetchone()[0], 3)
        self.assertEqual([row["state"] for row in rows], ["counted", "counted", "unmatched"])
        ocr = json.loads(rows[0]["sources"])[-1]
        self.assertEqual((ocr["name"], ocr["codes"], ocr["matched"]), ("OCR máy khách", ["28104"], "28103"))

    def test_marker_batch_scans_an_already_recorded_image_and_counts_each_batch(self):
        image = BytesIO()
        Image.new("RGB", (450, 600), "white").save(image, format="PNG")
        self.image = image.getvalue()
        original = self.submit().get_json()
        first = self.submit(scan_batch="#OCR-000000000001").get_json()
        retry = self.submit(scan_batch="#OCR-000000000001").get_json()
        second = self.submit(scan_batch="#OCR-000000000002", closing_marker="#OCR-000000000003").get_json()
        self.assertFalse(first["duplicate"])
        self.assertEqual(first["id"], retry["id"])
        self.assertEqual(len({original["id"], first["id"], second["id"]}), 3)
        self.assertEqual(self.ocr.call_count, 4)
        report = self.client.get("/nhan-anh", query_string={"day": self.sent.date().isoformat()},
                                 base_url=self.origin).get_data(as_text=True)
        self.assertEqual(report.count("<code>#OCR-000000000001</code>"), 2)
        self.assertEqual(report.count("<code>#OCR-000000000003</code>"), 2)
        self.assertNotIn("#OCR-000000000002", report)

    def test_marker_batch_rejects_thumbnail_before_ocr(self):
        image = BytesIO()
        Image.new("RGB", (225, 300), "white").save(image, format="PNG")
        self.image = image.getvalue()
        response = self.submit(scan_batch="#OCR-000000000001")
        self.assertEqual(response.status_code, 422)
        self.assertTrue(response.get_json()["thumbnail"])
        self.assertIn("225 × 300", response.get_json()["error"])
        self.ocr.assert_not_called()

    def test_group_images_are_counted_on_original_day_and_can_be_replayed(self):
        first = self.submit()
        self.assertEqual(first.status_code, 200)
        replay = self.submit(name="Tên mới", closing_marker="#OCR-000000000004").get_json()
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["id"], first.get_json()["id"])
        self.assertEqual(self.ocr.call_count, 1)
        day = self.sent.date().isoformat()
        refs = [{"name": "Mục K380", "used": 7, "limit": 30},
                {"name": "Mục XK380", "used": 9, "limit": 30}]
        with patch.object(intake.QUICKCODE, "read", return_value=refs):
            report = self.client.get("/nhan-anh?day=" + day, base_url=self.origin).get_data(as_text=True)
        self.assertRegex(report, r">K380</a></td>\s*<td><strong>1</strong></td>")
        self.assertIn("Mục K380 · <strong>7 / 30</strong>", report)
        self.assertNotIn("Mục XK380", report)
        self.assertIn("Người gửi 42", report)
        self.assertEqual(report.count("<code>#OCR-000000000004</code>"), 2)
        self.assertRegex(report, r"<td>Triển</td>\s*<td>App Thắng</td>\s*<td>")
        today_report = self.client.get("/nhan-anh", base_url=self.origin).get_data(as_text=True)
        self.assertNotIn(">K380</a>", today_report)
        evidence = self.client.get(
            "/nhan-anh/bang-chung/" + str(replay["id"]), base_url=self.origin
        )
        self.assertEqual(evidence.data, self.image)

    def test_different_group_or_sender_does_not_share_count(self):
        ids = {
            self.submit().get_json()["id"],
            self.submit(sender_id="43").get_json()["id"],
            self.submit(chat_id="g92").get_json()["id"],
        }
        self.assertEqual(len(ids), 3)

    def test_manual_dates_and_invalid_source_ids_are_rejected(self):
        self.assertEqual(self.submit(source=False).status_code, 400)
        self.assertEqual(self.submit(chat_id="43").status_code, 400)
        future = datetime.now(intake.VN_TIME) + timedelta(hours=1)
        self.assertEqual(self.submit(sent=future).status_code, 400)
        self.assertEqual(self.ocr.call_count, 0)

    def test_existing_private_identity_is_compatible(self):
        first = self.submit(chat_id="42")
        self.assertEqual(first.status_code, 200)
        self.assertTrue(self.submit(chat_id="42", name="Đổi tên").get_json()["duplicate"])

    def test_accepts_small_clock_difference_for_zalo_photos(self):
        sent = datetime.now(intake.VN_TIME) + timedelta(seconds=75)
        self.assertEqual(self.submit(sent=sent).status_code, 200)
        self.assertEqual(self.submit(sent=sent, source=False).status_code, 400)

    def test_log_confirms_quickcode_increment_and_replay_does_not_increment_twice(self):
        store = QuickCodeStore(Path(self.directory.name) / "QuickCode.json")
        write_records(store.path, [{"id": "one", "name": "MB K380", "used": 7, "limit": 30}])
        quickcode = quickcode_app(store).test_client()

        def send_to_quickcode(call, timeout):
            response = quickcode.post("/api/quickcode/dem-anh", base_url=QUICKCODE_ADDRESS,
                                      data=call.data, content_type="application/json",
                                      headers={"Origin": self.origin})
            self.assertEqual(response.status_code, 200)
            return BytesIO(response.data)

        with patch.object(intake, "urlopen", side_effect=send_to_quickcode):
            first = self.submit().get_json()
            repeat = self.submit().get_json()
        self.assertEqual(first["quickcode"], "counted")
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(store.read()[0]["used"], 8)
        with patch.object(intake, "QUICKCODE", store):
            report = self.client.get("/nhan-anh", query_string={"day": self.sent.date().isoformat()},
                                     base_url=self.origin).get_data(as_text=True)
        self.assertIn("Đã +1", report)

    def test_reverse_scan_counts_only_one_exact_configured_code_and_is_safe_to_retry(self):
        store = QuickCodeStore(Path(self.directory.name) / "QuickCode.json")
        write_records(store.path, [
            {"id": "vp", "name": "VPBank 28103 100c 150k T11 banker", "used": 7, "limit": 30},
            {"id": "lp", "name": "Lp 0919803535 20c 48k T11 banker", "used": 5, "limit": 30},
            {"id": "a", "name": "MB", "lastCode": "K380", "used": 0, "limit": 30},
            {"id": "b", "name": "MB K380", "used": 0, "limit": 30},
        ])
        store.set_strict_matching(False)
        quickcode = quickcode_app(store).test_client()
        image = BytesIO()
        Image.new("RGB", (450, 600), "white").save(image, format="PNG")
        self.image = image.getvalue()

        def send_to_quickcode(call, timeout):
            endpoint = urlsplit(call.full_url).path
            self.assertEqual(endpoint, "/api/quickcode/dem-anh-doc-nguoc")
            response = quickcode.post(endpoint, base_url=QUICKCODE_ADDRESS, data=call.data,
                                      content_type="application/json", headers={"Origin": self.origin})
            self.assertEqual(response.status_code, 200)
            return BytesIO(response.data)

        with (patch.object(intake, "QUICKCODE", store),
              patch.object(intake, "urlopen", side_effect=send_to_quickcode) as sync,
              patch("referral_code.read_image_details", return_value={"text": "VPBank\n28103\nVPBANK"}) as ocr_text,
              patch("referral_code.recognize_data", return_value={"text": []})):
            batch = "#OCR-000000000001"
            first = self.submit(scan_batch=batch, reverse=True).get_json()
            repeat = self.submit(scan_batch=batch, reverse=True).get_json()
            self.assertEqual(first["code"], "28103")
            self.assertEqual(first["quickcode"], "counted")
            self.assertEqual(first["id"], repeat["id"])
            self.assertEqual(sync.call_count, 2)
            misses = ("28105", "128103", "28103@example.com", "28103\n0919803535", "K380", "100C\n150K\nT11")
            for index, text in enumerate(misses, 2):
                with self.subTest(text=text):
                    ocr_text.return_value = {"text": text}
                    result = self.submit(scan_batch=f"#OCR-{index:012}", reverse=True).get_json()
                    self.assertIsNone(result["code"])
                    self.assertIsNone(result["quickcode"])
            self.assertEqual(sync.call_count, 2)

            ocr_text.return_value = {"text": "28105 0919803536"}
            tie = self.submit(scan_batch="#OCR-000000000010", reverse=True, reverse_matching="soft").get_json()
            self.assertIsNone(tie["code"])
            self.assertEqual(sync.call_count, 2)

            ocr_text.return_value = {"text": "28103 0919803536"}
            exact = self.submit(scan_batch="#OCR-000000000011", reverse=True, reverse_matching="soft").get_json()
            self.assertEqual(exact["code"], "28103")

            ocr_text.return_value = {"text": "0919803536"}
            args = {"scan_batch": "#OCR-000000000012", "reverse": True, "reverse_matching": "soft"}
            near = self.submit(**args).get_json()
            self.assertEqual(near["code"], "0919803535")
            self.assertEqual(near["quickcode"], "counted")
            self.assertEqual(self.submit(**args).get_json()["id"], near["id"])
        self.ocr.assert_not_called()
        self.assertEqual([row["used"] for row in store.read()], [9, 6, 0, 0])


if __name__ == "__main__":
    unittest.main()
