from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

import web
import zalo_web_intake as intake
from quickcode_sync import QUICKCODE_ADDRESS, QuickCodeStore, quickcode_app
from zalo_batches import write_records


class ZaloWebIntakeTests(unittest.TestCase):
    def setUp(self):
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

    def submit(self, sender_id="42", chat_id="g91", name="Triển", sent=None, source=True, scan_batch=""):
        sent = sent or self.sent
        source_id = f"{int(sent.timestamp() * 1000)}.{sender_id}.{chat_id}"
        return self.client.post(
            "/api/nhan-anh", base_url=self.origin, headers={"Origin": self.origin},
            data={"sender": name, "conversation": "App Thắng",
                  "sent_at": sent.strftime("%Y-%m-%dT%H:%M"),
                  "zalo_photo_id": source_id if source else "",
                  "scan_batch": scan_batch,
                  "image": (BytesIO(self.image), "zalo.png")},
        )

    def test_marker_batch_scans_an_already_recorded_image_and_counts_each_batch(self):
        image = BytesIO()
        Image.new("RGB", (450, 600), "white").save(image, format="PNG")
        self.image = image.getvalue()
        original = self.submit().get_json()
        first = self.submit(scan_batch="#OCR-000000000001").get_json()
        retry = self.submit(scan_batch="#OCR-000000000001").get_json()
        second = self.submit(scan_batch="#OCR-000000000002").get_json()
        self.assertFalse(first["duplicate"])
        self.assertEqual(first["id"], retry["id"])
        self.assertEqual(len({original["id"], first["id"], second["id"]}), 3)
        self.assertEqual(self.ocr.call_count, 4)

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
        replay = self.submit(name="Tên mới").get_json()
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


if __name__ == "__main__":
    unittest.main()
