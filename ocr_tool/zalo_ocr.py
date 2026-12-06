"""Kiểm tra mã giới thiệu trong các ảnh mới gửi đến Zalo Bot."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import getpass
import io
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import pytesseract
from PIL import Image

from ocr import configure_tesseract
from quickcode_sync import QUICKCODE, QUICKCODE_ADDRESS, serve_quickcode
from referral_code import read_referral_code
from zalo_batches import BatchLedger, load_records, write_records


MAX_IMAGE_BYTES = 16 * 1024 * 1024
RESULTS_PATH = Path(os.environ.get("SCAN_DATA_DIR", Path(__file__).parent)) / "ket_qua_ma_gioi_thieu.json"
BATCHES_PATH = RESULTS_PATH.with_name("luot_quet_zalo.json")


def get_update(token):
    request = Request(
        f"https://bot-api.zaloplatforms.com/bot{token}/getUpdates",
        data=b'{"timeout": "30"}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=40) as response:
            payload = json.load(response)
    except HTTPError as error:
        with error:
            payload = {"ok": False, "error_code": error.code}

    if payload.get("ok"):
        return payload.get("result")

    code = payload.get("error_code")
    if code == 408:
        return None
    if code == 429 or (isinstance(code, int) and code >= 500):
        raise OSError(f"Zalo HTTP {code}")
    raise RuntimeError(
        f"getUpdates thất bại (mã {code}). Kiểm tra token và cấu hình webhook của bot."
    )


def send_batch_marker(token, chat_id, batch_code, photo_count):
    text = f"Mã lượt quét: {batch_code}\nĐã nhận {photo_count} ảnh trong lượt này."
    request = Request(
        f"https://bot-api.zaloplatforms.com/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=15) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            if error.code != 429:
                raise
        else:
            if payload.get("ok"):
                return (payload.get("result") or {}).get("message_id")
            if payload.get("error_code") != 429:
                raise RuntimeError("Zalo từ chối gửi mã lượt quét.")
        if attempt < 2:
            time.sleep(2)
    raise RuntimeError("Zalo giới hạn số lượt gửi mã quét.")


def save_referral_code(message_id, code, photo_index, chat_id, batch_code):
    results = load_records(RESULTS_PATH)
    existing = next((row for row in results if
        row.get("message_id") == message_id and row.get("photo_index", 1) == photo_index
        and row.get("chat_id") in (None, chat_id)
    ), None)
    if existing is not None:
        return False, sync_quickcode(results, existing)

    row = {
        "message_id": message_id,
        "photo_index": photo_index,
        "referral_code": code,
        "chat_id": chat_id,
        "batch_code": batch_code,
        "scanned_at": datetime.now(UTC).isoformat(),
        "quickcode_matches": None,
    }
    results.append(row)
    write_records(RESULTS_PATH, results)
    return True, sync_quickcode(results, row)


def sync_quickcode(results, row):
    matches = row.get("quickcode_matches", [])
    if matches is not None:
        return matches

    try:
        matches = QUICKCODE.count_referral(row["referral_code"], row["chat_id"],
                                           row["message_id"], row["photo_index"])
        row["quickcode_matches"] = matches
        write_records(RESULTS_PATH, results)
    except (OSError, ValueError) as error:
        row["quickcode_matches"] = None
        print(f"[QuickCode] Ảnh {row['message_id']} đang chờ đồng bộ: {error}", file=sys.stderr, flush=True)
        return None
    return matches


def recognize_photo(message_id, photo_url, image_number, photo_index, chat_id, batch_code, progress=None):
    label = f"[Ảnh #{image_number} | ID {message_id} | Lượt {batch_code}]"
    print(f"\n{label} Đang tải ảnh…", flush=True)
    if progress is not None:
        progress("photo", {"message_id": message_id, "photo_index": photo_index,
                           "chat_id": chat_id, "batch_code": batch_code, "phase": "download"})
    try:
        if not isinstance(photo_url, str) or urlsplit(photo_url).scheme != "https":
            raise ValueError("Sự kiện không có đường dẫn ảnh HTTPS hợp lệ.")
        with urlopen(photo_url, timeout=20) as response:
            image = response.read(MAX_IMAGE_BYTES + 1)
        if len(image) > MAX_IMAGE_BYTES:
            raise ValueError("Ảnh vượt quá 16 MB.")
        print(f"{label} Đang chạy OCR và kiểm tra mã giới thiệu…", flush=True)
        if progress is not None:
            progress("photo", {"message_id": message_id, "photo_index": photo_index,
                               "chat_id": chat_id, "batch_code": batch_code, "phase": "ocr"})
        code = read_referral_code(io.BytesIO(image))
    except (OSError, ValueError, RuntimeError, Image.DecompressionBombError,
            pytesseract.TesseractError) as error:
        print(f"{label} Xử lý ảnh thất bại ({type(error).__name__}).",
              file=sys.stderr, flush=True)
        return "error"
    else:
        if code:
            print(f"{label} Có mã giới thiệu: {code}", flush=True)
            try:
                saved, matches = save_referral_code(message_id, code, photo_index, chat_id, batch_code)
            except (OSError, ValueError) as error:
                print(f"{label} Lưu JSON thất bại: {error}", file=sys.stderr, flush=True)
                return "error"
            else:
                status = "Đã lưu vào" if saved else "Đã có bản ghi trong"
                print(f"{label} {status} {RESULTS_PATH.name}", flush=True)
                if saved and matches is not None:
                    note = f"Cộng +1 cho {len(matches)} dòng." if matches else "Không tìm thấy dòng chứa mã."
                    print(f"{label} QuickCode: {note}", flush=True)
                return "found"
        else:
            print(f"{label} Không phát hiện mã giới thiệu.", flush=True)
            return "not_found"


def poll_updates(token, inbox, stop, progress=None):
    while not stop.is_set():
        try:
            result = get_update(token)
        except (OSError, ValueError) as error:
            if progress is not None:
                progress("connection", "retrying")
            print(f"Lỗi kết nối hoặc dữ liệu Zalo ({type(error).__name__}). Thử lại sau 5 giây.",
                  file=sys.stderr, flush=True)
            stop.wait(5)
            continue
        except Exception as error:
            inbox.put((time.time(), "poll_error", error))
            return
        if progress is not None:
            progress("connection", "connected")
        if result:
            inbox.put((time.time(), "updates", result))


def collect_updates(ledger, result, received_at):
    updates = result if isinstance(result, list) else [result]
    for update in updates:
        if not isinstance(update, dict):
            continue
        event = update.get("event_name")
        message = update.get("message") or {}
        if event == "message.image.received":
            if (message.get("from") or {}).get("is_bot"):
                continue
            chat_id = (message.get("chat") or {}).get("id")
            message_id = message.get("message_id")
            photos = message.get("photo_url")
            if isinstance(photos, str):
                photos = [photos]
            if not chat_id or not message_id or not isinstance(photos, list) or not photos:
                print("[Zalo] Bỏ qua sự kiện ảnh thiếu chat.id, message_id hoặc photo_url.", flush=True)
                continue
            count = ledger.add(chat_id, message_id, photos, received_at)
            if count:
                print(f"[Zalo] Chat {chat_id} nhận {count} ảnh mới. Đang gom lượt…", flush=True)
        elif event == "message.unsupported.received":
            message_type = message.get("message_type", "không rõ")
            print(f"[Zalo] Sự kiện không hỗ trợ ({message_type}).", flush=True)


def run(token, stop=None, progress=None):
    results = load_records(RESULTS_PATH)
    ledger = BatchLedger(BATCHES_PATH, results)
    for row in results:
        if row.get("quickcode_matches", []) is None:
            sync_quickcode(results, row)
    inbox = Queue()
    controlled = stop is not None
    if stop is None:
        stop = Event()
    progress_args = () if progress is None else (progress,)
    poller = Thread(target=poll_updates, args=(token, inbox, stop, *progress_args), daemon=True)
    image_number = 0
    sending_chats = set()
    waiting_markers = defaultdict(deque)

    def scan_photo(*args):
        try:
            return recognize_photo(*args, *progress_args)
        finally:
            if progress is not None:
                progress("photo", None)

    def scan_batch(batch):
        nonlocal image_number
        for photo in batch["photos"]:
            if photo["status"] != "pending":
                continue
            image_number += 1
            job = ocr_worker.submit(scan_photo, photo["message_id"], photo["photo_url"],
                                    image_number, photo["photo_index"], batch["chat_id"], batch["batch_code"])
            job.add_done_callback(lambda future, item=photo: inbox.put((time.time(), "scan", (item, future))))

    def dispatch_batch(batch):
        if batch["marker_status"] == "pending":
            chat_id = batch["chat_id"]
            if chat_id in sending_chats:
                waiting_markers[chat_id].append(batch)
                return
            sending_chats.add(chat_id)
            batch["marker_status"] = "sending"
            ledger.save()
            job = send_worker.submit(send_batch_marker, token, batch["chat_id"], batch["batch_code"],
                                     len(batch["photos"]))
            job.add_done_callback(lambda future: inbox.put((time.time(), "marker", (batch, future))))
        else:
            if batch["marker_status"] == "sending":
                # Lần trước dừng trong khi gửi. Zalo không trả khóa chống gửi trùng.
                batch["marker_status"] = "unknown"
                ledger.save()
            scan_batch(batch)

    def record_completion(kind, data):
        item, future = data
        try:
            result = future.result()
        except Exception as error:
            if kind == "marker":
                rejected = isinstance(error, RuntimeError) or (
                    isinstance(error, HTTPError) and 400 <= error.code < 500 and error.code != 408
                )
                item["marker_status"] = "failed" if rejected else "unknown"
                status = "Gửi mốc thất bại" if rejected else "Chưa xác nhận được Zalo đã gửi mốc"
                print(f"[Lượt {item['batch_code']}] {status} ({type(error).__name__}).",
                      file=sys.stderr, flush=True)
            else:
                item["status"] = "error"
                print(f"[OCR] Lỗi xử lý ảnh ({type(error).__name__}).", file=sys.stderr, flush=True)
        else:
            if kind == "marker":
                item["marker_status"] = "sent"
                item["marker_message_id"] = result
                print(f"[Lượt {item['batch_code']}] Đã gửi mốc vào chat {item['chat_id']}.", flush=True)
            else:
                item["status"] = result
        if kind == "scan":
            item["finished_at"] = time.time()
            item.pop("photo_url", None)
        ledger.save()

    try:
        # Gửi mốc cho các chat độc lập với polling và với worker OCR ghi JSON.
        with ThreadPoolExecutor(max_workers=1) as ocr_worker, ThreadPoolExecutor(max_workers=4) as send_worker:
            poller.start()
            try:
                for batch in ledger.batches:
                    if batch["closed_at"] is not None:
                        dispatch_batch(batch)
                while not stop.is_set():
                    deadline = ledger.deadline()
                    timeout = None if deadline is None else max(0, deadline - time.time())
                    if controlled:
                        timeout = 0.5 if timeout is None else min(timeout, 0.5)
                    try:
                        received_at, kind, data = inbox.get(timeout=timeout)
                    except Empty:
                        if stop.is_set():
                            break
                        for batch in ledger.close_due(time.time()):
                            dispatch_batch(batch)
                        continue
                    # Dùng thời điểm nhận từ poller để tách lượt cả khi hàng đợi đang bận.
                    for batch in ledger.close_due(received_at):
                        dispatch_batch(batch)
                    if kind == "updates":
                        collect_updates(ledger, data, received_at)
                    elif kind == "poll_error":
                        raise data
                    else:
                        record_completion(kind, data)
                        if kind == "marker":
                            batch = data[0]
                            chat_id = batch["chat_id"]
                            sending_chats.discard(chat_id)
                            waiting = waiting_markers.get(chat_id)
                            if waiting:
                                dispatch_batch(waiting.popleft())
                                if not waiting:
                                    del waiting_markers[chat_id]
                            scan_batch(batch)
            finally:
                stop.set()
    finally:
        if controlled and poller.ident is not None:
            poller.join()
        # Ghi nhận các tác vụ vừa hoàn tất trong lúc tắt, và giữ ảnh chưa chạy để mở lại.
        while not inbox.empty():
            received_at, kind, data = inbox.get_nowait()
            if kind in {"marker", "scan"}:
                record_completion(kind, data)
            elif kind == "updates":
                ledger.close_due(received_at)
                collect_updates(ledger, data, received_at)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

    try:
        configure_tesseract()
        token = os.environ.get("ZALO_BOT_TOKEN") or getpass.getpass("Nhập token Zalo Bot: ")
        token = token.strip()
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
            raise RuntimeError("Token Zalo Bot không đúng định dạng.")
        server = serve_quickcode()
        try:
            print(f"QuickCode đồng bộ: {QUICKCODE_ADDRESS}/", flush=True)
            print("Đang chờ ảnh gửi vào Zalo Bot. Nhấn Ctrl+C để dừng.", flush=True)
            run(token)
        finally:
            server.shutdown()
            server.server_close()
    except (RuntimeError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nĐã dừng.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
