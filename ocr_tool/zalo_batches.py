"""Lưu mốc và ảnh chờ OCR riêng cho từng cuộc trò chuyện Zalo."""

import json
from pathlib import Path
from secrets import token_hex
from tempfile import NamedTemporaryFile
import time


BATCH_DELAY = 5


def load_records(path):
    try:
        with path.open(encoding="utf-8") as stream:
            records = json.load(stream)
    except FileNotFoundError:
        return []
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ValueError(f"{path.name} phải chứa một danh sách bản ghi JSON.")
    return records


def write_records(path, records):
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=f".{path.name}.", delete=False)
    temp_path = Path(stream.name)
    try:
        with stream:
            json.dump(records, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        for attempt in range(4):
            try:
                temp_path.replace(path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05)
    finally:
        temp_path.unlink(missing_ok=True)


class BatchLedger:
    def __init__(self, path, past_results):
        self.path = path
        self.batches = load_records(path)
        self.open_batches = {row["chat_id"]: row for row in self.batches if row["closed_at"] is None}
        self.codes = {row["batch_code"] for row in self.batches}
        self.seen = {
            (batch["chat_id"], photo["message_id"], photo["photo_index"])
            for batch in self.batches for photo in batch["photos"]
        }
        self.legacy_seen = {
            (row.get("message_id"), row.get("photo_index", 1))
            for row in past_results if not row.get("chat_id")
        }

    def save(self):
        write_records(self.path, self.batches)

    def add(self, chat_id, message_id, urls, received_at):
        photos = []
        for index, url in enumerate(urls, 1):
            key = (chat_id, message_id, index)
            if key in self.seen or (message_id, index) in self.legacy_seen:
                continue
            self.seen.add(key)
            photos.append({"message_id": message_id, "photo_index": index, "received_at": received_at,
                           "photo_url": url, "status": "pending"})
        if not photos:
            return 0

        batch = self.open_batches.get(chat_id)
        if batch is None:
            code = token_hex(5).upper()
            while code in self.codes:
                code = token_hex(5).upper()
            self.codes.add(code)
            batch = {"batch_code": code, "chat_id": chat_id, "closed_at": None,
                     "marker_status": "pending", "photos": []}
            self.open_batches[chat_id] = batch
            self.batches.append(batch)
        batch["last_image_at"] = received_at
        batch["photos"].extend(photos)
        self.save()
        return len(photos)

    def deadline(self):
        return min((row["last_image_at"] + BATCH_DELAY for row in self.open_batches.values()),
                   default=None)

    def close_due(self, now):
        closed = []
        for chat_id, row in list(self.open_batches.items()):
            deadline = row["last_image_at"] + BATCH_DELAY
            if deadline <= now:
                row["closed_at"] = deadline
                closed.append(self.open_batches.pop(chat_id))
        if closed:
            self.save()
        return closed
