from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

from zalo_batches import BatchLedger, load_records
import zalo_ocr


class BatchTests(unittest.TestCase):
    def test_boundaries_and_duplicate_images_survive_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "batches.json"
            legacy = [{"message_id": "old", "referral_code": "K380"}]
            ledger = BatchLedger(path, legacy)
            ledger.add("A", "1", ["first"], 100)
            ledger.add("B", "1", ["other"], 102)
            ledger.add("A", "2", ["second", "third"], 103)
            self.assertEqual(ledger.add("A", "2", ["second", "third"], 106), 0)
            self.assertEqual(ledger.add("A", "old", ["old"], 106), 0)
            self.assertEqual(ledger.close_due(106), [])
            self.assertEqual([row["chat_id"] for row in ledger.close_due(107)], ["B"])

            ledger = BatchLedger(path, legacy)
            old_batch, = ledger.close_due(108)
            self.assertEqual([photo["message_id"] for photo in old_batch["photos"]], ["1", "2", "2"])
            self.assertEqual(ledger.add("A", "2", ["second", "third"], 109), 0)
            ledger.add("A", "3", ["next"], 109)
            next_batch, = ledger.close_due(114)
            self.assertNotEqual(old_batch["batch_code"], next_batch["batch_code"])
            self.assertEqual([photo["message_id"] for photo in next_batch["photos"]], ["3"])

    def test_bot_sends_chat_markers_in_order_and_scans_only_their_photos(self):
        with TemporaryDirectory() as directory:
            batches_path = Path(directory) / "batches.json"
            results_path = Path(directory) / "results.json"
            scans_done = Event()
            b_marker = Event()
            sent = []
            scanned = []

            def image_event(chat, message_id):
                return {"event_name": "message.image.received", "message": {
                    "chat": {"id": chat}, "message_id": message_id, "photo_url": "https://example.com/a.png",
                }}

            def poll(token, inbox, stop):
                now = time.time() - 30
                inbox.put((now, "updates", image_event("A", "a1")))
                inbox.put((now + 1, "updates", image_event("B", "b1")))
                inbox.put((now + 3, "updates", image_event("A", "a2")))
                inbox.put((now + 10, "updates", image_event("A", "a3")))
                inbox.put((now + 15, "updates", image_event("A", "a2")))
                scans_done.wait(3)
                inbox.put((time.time(), "poll_error", RuntimeError("test finished")))

            def send(token, chat_id, batch_code, count):
                sent.append((chat_id, batch_code, count))
                if chat_id == "B":
                    b_marker.set()
                elif count == 2 and not b_marker.wait(2):
                    raise RuntimeError("Chat B waited for chat A")
                return f"marker-{batch_code}"

            def scan(message_id, photo_url, number, photo_index, chat_id, batch_code):
                scanned.append((chat_id, batch_code, message_id))
                if len(scanned) == 4:
                    scans_done.set()
                return "not_found"

            with (patch.object(zalo_ocr, "BATCHES_PATH", batches_path),
                  patch.object(zalo_ocr, "RESULTS_PATH", results_path),
                  patch.object(zalo_ocr, "poll_updates", poll),
                  patch.object(zalo_ocr, "send_batch_marker", send),
                  patch.object(zalo_ocr, "recognize_photo", scan),
                  self.assertRaisesRegex(RuntimeError, "test finished")):
                zalo_ocr.run("test-token")

            batches = load_records(batches_path)
            self.assertEqual([(chat, count) for chat, _, count in sent if chat == "A"], [("A", 2), ("A", 1)])
            self.assertEqual(len(sent), 3)
            self.assertCountEqual(scanned, [
                (batch["chat_id"], batch["batch_code"], photo["message_id"])
                for batch in batches for photo in batch["photos"]
            ])
            self.assertTrue(all(batch["marker_status"] == "sent" for batch in batches))
            self.assertTrue(all(photo["status"] == "not_found" and "photo_url" not in photo
                                for batch in batches for photo in batch["photos"]))
