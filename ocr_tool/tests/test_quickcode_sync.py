from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from quickcode_sync import QUICKCODE_ADDRESS, REFERRAL_CODE_FORMAT, QuickCodeStore, quickcode_app
from zalo_batches import load_records, write_records
import zalo_ocr


def row(id, name, used=0, last_code=""):
    return {"id": id, "name": name, "used": used, "limit": 30, "lastCode": last_code, "locked": False}


class QuickCodeSyncTests(unittest.TestCase):
    def test_matches_short_letter_code_in_quickcode_name_exactly(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            write_records(path, [row("1", "Bắc_á ZFM"), row("2", "ZFM giao dịch")])
            store = QuickCodeStore(path)
            self.assertEqual(store.count_photo_codes(["ZFN"], 1), set())
            self.assertEqual(store.count_photo_codes(["ZFM"], 2), {"ZFM"})
            self.assertEqual(store.count_photo_codes(["ZFM"], 2), {"ZFM"})
            self.assertEqual([item["used"] for item in store.read()], [1, 0])

    def test_short_codes_require_two_characters_with_letters_or_three_digits(self):
        for code in ("AB", "A2", "2A", "007", "ABCD", "AB12", "AC-46"):
            self.assertIsNotNone(REFERRAL_CODE_FORMAT.fullmatch(code), code)
        for code in ("A", "7", "07", "12", "A-2"):
            self.assertIsNone(REFERRAL_CODE_FORMAT.fullmatch(code), code)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            write_records(path, [row("1", "Bắc A2 50c T12"), row("2", "SHB 007 20c"), row("3", "Bắc AB")])
            store = QuickCodeStore(path)
            self.assertEqual(store.count_photo_codes(["A3", "008", "AC"], 1), set())
            self.assertEqual(store.count_photo_codes(["A2", "007", "AB"], 2), {"A2", "007", "AB"})

    def test_matching_setting_persists_and_near_match_never_guesses_a_tie(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            write_records(path, [row("1", "SHB 03761"), row("2", "SHB 03762")])
            store = QuickCodeStore(path)
            self.assertEqual(store.count_referral("05761", "chat", "first", 0), [])
            client = quickcode_app(store).test_client()
            response = client.put("/api/quickcode/settings", json={"strict_matching": False},
                                  headers={"Origin": QUICKCODE_ADDRESS}, base_url=QUICKCODE_ADDRESS)
            self.assertEqual(response.status_code, 200)
            reopened = QuickCodeStore(path)
            self.assertEqual(reopened.count_referral("05761", "chat", "first", 0), ["1"])
            self.assertEqual(reopened.count_referral("03763", "chat", "tie", 0), [])
            self.assertEqual(reopened.count_referral("03762", "chat", "exact", 0), ["2"])
            self.assertEqual(reopened.count_referral("05761", "chat", "first", 0), ["1"])
            self.assertEqual([item["used"] for item in reopened.read()], [1, 1])

    def test_import_initial_counts_without_overwriting_existing_data(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            client = quickcode_app(QuickCodeStore(path)).test_client()
            headers = {"Origin": QUICKCODE_ADDRESS}
            payload = {"refs": [row("1", "MB K380", 7)]}
            imported = client.post("/api/quickcode", json=payload, headers=headers, base_url=QUICKCODE_ADDRESS)
            self.assertEqual(imported.status_code, 201)
            self.assertEqual(imported.get_json()["refs"][0]["used"], 7)
            again = client.post("/api/quickcode", json={"refs": []}, headers=headers, base_url=QUICKCODE_ADDRESS)
            self.assertEqual(again.status_code, 409)
            self.assertEqual(load_records(path), payload["refs"])
            replacement = {"refs": [row("2", "MB K381", 9)],
                           "replace_revision": imported.get_json()["revision"]}
            saved = client.post("/api/quickcode", json=replacement, headers=headers, base_url=QUICKCODE_ADDRESS)
            self.assertEqual(saved.status_code, 201)
            self.assertEqual(load_records(path), replacement["refs"])
            backup, = path.parent.glob("QuickCode.backup-*.json")
            self.assertEqual(load_records(backup), payload["refs"])
            stale = client.post("/api/quickcode", json=replacement, headers=headers, base_url=QUICKCODE_ADDRESS)
            self.assertEqual(stale.status_code, 409)

    def test_matches_whole_codes_and_counts_each_photo_once(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            write_records(path, [row("1", "MB K380", 3), row("2", "MB", 8, "k380"), row("3", "MB K3800", 2)])
            store = QuickCodeStore(path)
            for _ in range(2):
                self.assertEqual(store.count_referral("K380", "chat", "photo", 1), ["1", "2"])
            self.assertEqual([item["used"] for item in load_records(path)], [4, 9, 2])
            self.assertEqual(store.count_referral("M999", "chat", "other", 1), [])

    def test_page_saves_without_overwriting_new_ocr_counts(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "QuickCode.json"
            write_records(path, [row("1", "MB K380", 3)])
            store = QuickCodeStore(path)
            client = quickcode_app(store).test_client()
            headers = {"Origin": QUICKCODE_ADDRESS}
            base_url = QUICKCODE_ADDRESS
            view = client.get("/api/quickcode", base_url=base_url).get_json()
            store.count_referral("K380", "chat", "photo", 1)
            view["refs"][0]["used"] += 1
            saved = client.put("/api/quickcode", json=view, headers=headers, base_url=base_url)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.get_json()["refs"][0]["used"], 5)
            stale = client.put("/api/quickcode", json=view, headers=headers, base_url=base_url)
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(load_records(path)[0]["used"], 5)

    def test_pending_result_can_retry_after_counter_was_already_written(self):
        with TemporaryDirectory() as directory:
            quickcode_path = Path(directory) / "QuickCode.json"
            results_path = Path(directory) / "results.json"
            write_records(quickcode_path, [row("1", "MB K380")])
            store = QuickCodeStore(quickcode_path)
            store.count_referral("K380", "chat", "photo", 1)
            with (patch.object(zalo_ocr, "QUICKCODE", store), patch.object(zalo_ocr, "RESULTS_PATH", results_path)):
                self.assertEqual(zalo_ocr.save_referral_code("photo", "K380", 1, "chat", "batch"), (True, ["1"]))
                self.assertEqual(zalo_ocr.save_referral_code("photo", "K380", 1, "chat", "batch"), (False, ["1"]))
            self.assertEqual(load_records(quickcode_path)[0]["used"], 1)
            self.assertEqual(load_records(results_path)[0]["quickcode_matches"], ["1"])
