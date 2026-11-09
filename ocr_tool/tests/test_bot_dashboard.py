from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

import bot_dashboard as dashboard
import zalo_ocr
from zalo_batches import load_records, write_records


class DashboardTests(unittest.TestCase):
    def test_dates_and_reset_leave_scan_history_available(self):
        with TemporaryDirectory() as directory:
            results = Path(directory) / "results.json"
            batches = Path(directory) / "batches.json"
            now = datetime.fromisoformat("2026-11-07T01:05:00+07:00")
            cutoff = datetime.fromisoformat("2026-11-07T00:30:00+07:00").timestamp()
            write_records(results, [
                {"message_id": "yesterday", "referral_code": "A123", "scanned_at": "2026-11-06T16:59:00+00:00"},
                {"message_id": "before", "referral_code": "B234", "scanned_at": "2026-11-06T17:05:00+00:00"},
                {"message_id": "after", "referral_code": "C345", "scanned_at": "2026-11-06T17:31:00+00:00"},
            ])
            write_records(batches, [{"chat_id": "chat", "batch_code": "batch", "last_image_at": now.timestamp(),
                                    "photos": [{"message_id": "pending", "status": "pending"},
                                               {"message_id": "blank", "status": "not_found"}]}])
            with (patch.object(zalo_ocr, "RESULTS_PATH", results), patch.object(zalo_ocr, "BATCHES_PATH", batches)):
                resets = [{"day": "2026-11-07", "reset_at": cutoff}]
                report = dashboard.dashboard_report("today", 1, resets, now)
                self.assertEqual((report["today_count"], report["period_count"], report["pending_count"]), (1, 1, 1))
                self.assertEqual(report["checked_count"], 3)
                self.assertEqual({row["message_id"] for row in report["history"]}, {"before", "after", "pending", "blank"})
                self.assertEqual(dashboard.dashboard_report("yesterday", 1, resets, now)["period_count"], 1)
                self.assertEqual(dashboard.dashboard_report("month", 1, resets, now)["period_count"], 2)
                self.assertEqual(len(load_records(results)), 3)

    def test_web_can_start_stop_and_reset_without_exposing_token(self):
        with TemporaryDirectory() as directory:
            reset_path = Path(directory) / "resets.json"
            controller = dashboard.BotDashboard()
            started = Event()

            def run(token, stop, progress):
                progress("photo", {"message_id": "photo", "phase": "ocr"})
                started.set()
                stop.wait(2)

            url = dashboard.QUICKCODE_ADDRESS
            headers = {"Origin": url}
            client = dashboard.dashboard_app(controller).test_client()
            with (patch.object(dashboard, "RESET_PATH", reset_path), patch.object(dashboard, "history_rows", return_value=[]),
                  patch.object(zalo_ocr, "configure_tesseract"), patch.object(zalo_ocr, "run", run)):
                self.assertEqual(client.post("/api/bot/start", json={"token": "123:fake"}, base_url=url).status_code, 403)
                self.assertEqual(client.post("/api/bot/start", json={"token": "123:fake"}, headers=headers, base_url=url).status_code, 200)
                self.assertTrue(started.wait(1))
                response = client.get("/api/bot/status", base_url=url)
                self.assertNotIn(b"123:fake", response.data)
                self.assertEqual(response.get_json()["current_photo"]["phase"], "ocr")
                self.assertEqual(client.post("/api/bot/stop", headers=headers, base_url=url).status_code, 200)
                for _ in range(50):
                    if controller.state == "stopped":
                        break
                    time.sleep(0.01)
                self.assertEqual(controller.state, "stopped")
                self.assertEqual(client.post("/api/bot/reset", headers=headers, base_url=url).status_code, 200)
                self.assertEqual(len(load_records(reset_path)), 1)

    def test_chat_count_uses_whole_period_and_is_independent_of_quickcode(self):
        now = datetime.fromisoformat("2026-11-07T12:00:00+07:00")
        timestamp = now.timestamp()
        history = [
            {"chat_id": "A", "status": "found", "timestamp": timestamp, "quickcode_matches": []},
            {"chat_id": "A", "status": "found", "timestamp": timestamp - 1, "quickcode_matches": ["1", "2"]},
            {"chat_id": "A", "status": "found", "timestamp": timestamp - 3600},
            {"chat_id": "B", "status": "not_found", "timestamp": timestamp - 2},
            {"chat_id": None, "status": "found", "timestamp": timestamp - 3},
            {"chat_id": "A", "status": "found", "timestamp": timestamp - 86400},
        ]
        resets = [{"day": "2026-11-07", "reset_at": timestamp - 30}]
        with (patch.object(dashboard, "PAGE_SIZE", 1), patch.object(dashboard, "history_rows", return_value=history)):
            self.assertEqual(dashboard.dashboard_report("today", 1, resets, now)["history"][0]["chat_count"], 2)
            self.assertEqual(dashboard.dashboard_report("today", 4, resets, now)["history"][0]["chat_count"], 0)
            self.assertIsNone(dashboard.dashboard_report("today", 5, resets, now)["history"][0]["chat_count"])
            self.assertEqual(dashboard.dashboard_report("month", 1, resets, now)["history"][0]["chat_count"], 3)
