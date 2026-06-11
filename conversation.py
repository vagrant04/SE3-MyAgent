from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_DATA_DIR = Path("data/conversations")


@dataclass
class ConversationManager:
    data_dir: Path = field(default_factory=lambda: DEFAULT_DATA_DIR)
    _meta_path: Path = field(init=False)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._meta_path = self.data_dir / "meta.json"
        if not self._meta_path.exists():
            self._write_meta({"active_id": None, "conversations": []})

    # -- meta helpers --

    def _read_meta(self) -> dict:
        try:
            return json.loads(self._meta_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {"active_id": None, "conversations": []}

    def _write_meta(self, data: dict) -> None:
        self._meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _get_conv_index(self, conversation_id: str) -> int | None:
        meta = self._read_meta()
        for i, c in enumerate(meta["conversations"]):
            if c["id"] == conversation_id:
                return i
        return None

    # -- public api --

    def create_conversation(self, title: str = "") -> str:
        conversation_id = str(uuid.uuid4())
        now = int(time.time())
        entry = {
            "id": conversation_id,
            "title": title or "新建对话",
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "status": "active",
        }
        meta = self._read_meta()
        meta["conversations"].append(entry)
        meta["active_id"] = conversation_id
        self._write_meta(meta)
        # touch empty jsonl
        self._conv_path(conversation_id).touch(exist_ok=True)
        return conversation_id

    def write_record(self, conversation_id: str, record: dict) -> None:
        if "ts" not in record:
            record["ts"] = int(time.time())
        path = self._conv_path(conversation_id)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._update_meta_entry(conversation_id, {"updated_at": int(time.time())})

    def _conv_path(self, conversation_id: str) -> Path:
        return self.data_dir / f"{conversation_id}.jsonl"

    def _update_meta_entry(self, conversation_id: str, updates: dict) -> None:
        meta = self._read_meta()
        idx = self._get_conv_index(conversation_id)
        if idx is not None:
            entry = meta["conversations"][idx]
            for k, v in updates.items():
                if k == "message_count_increment":
                    entry["message_count"] = entry.get("message_count", 0) + int(v)
                else:
                    entry[k] = v
            self._write_meta(meta)

    def get_active_id(self) -> str | None:
        return self._read_meta().get("active_id")

    def get_active_title(self) -> str | None:
        meta = self._read_meta()
        active_id = meta.get("active_id")
        if not active_id:
            return None
        for c in meta["conversations"]:
            if c["id"] == active_id:
                return c["title"]
        return None

    def get_records(self, conversation_id: str) -> list[dict]:
        path = self._conv_path(conversation_id)
        if not path.exists():
            return []
        records: list[dict] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

    def rename_conversation(self, conversation_id: str, title: str) -> bool:
        if self._get_conv_index(conversation_id) is None:
            return False
        self._update_meta_entry(conversation_id, {"title": title})
        return True

    def list_conversations(self) -> list[dict]:
        convs = self._read_meta().get("conversations", [])
        convs.sort(key=lambda c: c.get("updated_at", 0), reverse=True)
        return convs

    def set_active(self, conversation_id: str) -> bool:
        if self._get_conv_index(conversation_id) is None:
            return False
        meta = self._read_meta()
        meta["active_id"] = conversation_id
        self._write_meta(meta)
        self._update_meta_entry(conversation_id, {"updated_at": int(time.time())})
        return True
        return True

    def delete_conversation(self, conversation_id: str) -> bool:
        meta = self._read_meta()
        idx = self._get_conv_index(conversation_id)
        if idx is None:
            return False
        meta["conversations"].pop(idx)
        if meta["active_id"] == conversation_id:
            meta["active_id"] = None
        self._write_meta(meta)
        path = self._conv_path(conversation_id)
        if path.exists():
            path.unlink()
        return True

    def increment_message_count(self, conversation_id: str) -> None:
        self._update_meta_entry(conversation_id, {"message_count_increment": 1})
