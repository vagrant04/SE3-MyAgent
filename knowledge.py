from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path


def _tokenize(text: str) -> set[str]:
    """对中英文均友好的分词：ASCII 单词整体保留，CJK 字符用二元组（bigram）。"""
    tokens: set[str] = set()
    ascii_buf: list[str] = []

    def flush_ascii() -> None:
        if ascii_buf:
            word = "".join(ascii_buf).lower()
            if len(word) > 1:
                tokens.add(word)
            ascii_buf.clear()

    cjk_chars: list[str] = []
    for ch in text:
        if ch.isascii() and ch.isalnum():
            ascii_buf.append(ch)
            continue
        else:
            flush_ascii()
        if "\u4e00" <= ch <= "\u9fff":
            cjk_chars.append(ch)
        else:
            cjk_chars.append("\x00")  # 分隔符，阻断跨标点的 bigram
    flush_ascii()

    # 生成 CJK 字符二元组
    prev: str | None = None
    for ch in cjk_chars:
        if ch == "\x00":
            prev = None
            continue
        if prev is not None:
            tokens.add(prev + ch)
        else:
            tokens.add(ch)  # 单字也作为弱特征
        prev = ch
    return tokens


def _similarity(a: str, b: str) -> float:
    """Jaccard 相似度，用于写入去重。"""
    ta = _tokenize(a)
    tb = _tokenize(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _relevance(query: str, content: str) -> float:
    """检索相关性：重叠系数（交集/较小集），对长内容与短查询更友好。"""
    tq = _tokenize(query)
    tc = _tokenize(content)
    if not tq or not tc:
        return 0.0
    inter = len(tq & tc)
    return inter / min(len(tq), len(tc))


DEFAULT_KNOWLEDGE_FILE = Path("data/shared_knowledge.jsonl")

# 写入去重阈值：与已有条目相似度高于该值视为重复
DEDUP_THRESHOLD = 0.85


@dataclass
class SharedKnowledgeBase:
    """跨对话共享的知识库。

    用于沉淀可跨行程复用的用户偏好/约束，并在新对话中按相关性检索注入。
    """

    file_path: Path = field(default_factory=lambda: DEFAULT_KNOWLEDGE_FILE)

    def __post_init__(self) -> None:
        self.file_path = Path(self.file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)

    def _load_all(self) -> list[dict]:
        if not self.file_path.exists():
            return []
        items: list[dict] = []
        for line in self.file_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return items

    def _rewrite(self, items: list[dict]) -> None:
        with self.file_path.open("w", encoding="utf-8") as f:
            for item in items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    def add(
        self,
        content: str,
        tags: list[str] | None = None,
        source_conversation_id: str | None = None,
    ) -> bool:
        """写入一条共享知识，去重后返回是否实际写入。"""
        content = (content or "").strip()
        if not content:
            return False
        for item in self._load_all():
            if _similarity(content, str(item.get("content", ""))) > DEDUP_THRESHOLD:
                return False
        record = {
            "content": content,
            "tags": tags or [],
            "source_conversation_id": source_conversation_id or "",
            "ts": int(time.time()),
        }
        with self.file_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True

    def search(self, query: str, top_k: int = 3, min_score: float = 0.1) -> list[dict]:
        """按相关性检索，带阈值过滤避免注入无关噪声。"""
        scored = []
        for item in self._load_all():
            score = _relevance(query, str(item.get("content", "")))
            if score >= min_score:
                scored.append((score, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def list_all(self) -> list[dict]:
        items = self._load_all()
        items.sort(key=lambda i: i.get("ts", 0), reverse=True)
        return items

    def delete(self, content: str) -> bool:
        """按内容精确删除一条知识。"""
        items = self._load_all()
        remaining = [i for i in items if str(i.get("content", "")) != content]
        if len(remaining) == len(items):
            return False
        self._rewrite(remaining)
        return True

    def clear(self) -> None:
        self._rewrite([])
