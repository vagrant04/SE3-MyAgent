"""
RAG 知识增强模块 (Retrieval-Augmented Generation)

功能：
1. 外部知识库存储与检索（TF-IDF 语义匹配）
2. 回答标注出处，提高可信性
3. 动态更新知识（工具结果自动入库 + 手动添加）

存储格式：JSONL，每行一条知识条目
{
    "id": "kb_001",
    "content": "知识内容",
    "source": "来源标识",
    "category": "分类",
    "tags": ["标签"],
    "created_at": 1234567890,
    "updated_at": 1234567890
}
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class KnowledgeEntry:
    """知识条目"""
    id: str
    content: str
    source: str  # 来源标识，如 "工具:query_weather"、"人工录入"、"网页:xxx"
    category: str  # 分类，如 "天气"、"景点"、"交通"、"旅行贴士"
    tags: list[str] = field(default_factory=list)
    created_at: int = 0
    updated_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "source": self.source,
            "category": self.category,
            "tags": self.tags,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> KnowledgeEntry:
        return cls(
            id=d.get("id", ""),
            content=d.get("content", ""),
            source=d.get("source", "未知"),
            category=d.get("category", "未分类"),
            tags=d.get("tags", []),
            created_at=d.get("created_at", 0),
            updated_at=d.get("updated_at", 0),
        )


def _tokenize(text: str) -> list[str]:
    """中文+英文分词：按字符级 n-gram + 英文单词"""
    tokens: list[str] = []
    # 英文单词
    en_words = re.findall(r"[a-zA-Z]{2,}", text.lower())
    tokens.extend(en_words)
    # 中文字符 bigram
    cn_chars = re.findall(r"[\u4e00-\u9fff]", text)
    for i in range(len(cn_chars) - 1):
        tokens.append(cn_chars[i] + cn_chars[i + 1])
    # 单个中文字也作为 token
    tokens.extend(cn_chars)
    return tokens


def _compute_tf(tokens: list[str]) -> dict[str, float]:
    """计算词频 TF"""
    if not tokens:
        return {}
    count: dict[str, int] = {}
    for t in tokens:
        count[t] = count.get(t, 0) + 1
    total = len(tokens)
    return {t: c / total for t, c in count.items()}


class KnowledgeBase:
    """RAG 知识库：支持 TF-IDF 检索、动态更新、出处标注"""

    def __init__(self, file_path: Path) -> None:
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._entries: list[KnowledgeEntry] = []
        self._idf: dict[str, float] = {}
        self._entry_tfs: list[dict[str, float]] = []
        self._load()

    # ── 持久化 ──────────────────────────────────────────────────────────────

    def _load(self) -> None:
        """从 JSONL 文件加载知识条目"""
        if not self.file_path.exists():
            return
        for line in self.file_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                self._entries.append(KnowledgeEntry.from_dict(d))
            except json.JSONDecodeError:
                continue
        self._rebuild_index()

    def _save_entry(self, entry: KnowledgeEntry) -> None:
        """追加写入一条知识"""
        with self.file_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")

    def _rewrite_all(self) -> None:
        """全量重写（用于更新/删除操作后）"""
        with self.file_path.open("w", encoding="utf-8") as f:
            for entry in self._entries:
                f.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")

    # ── 索引构建 ────────────────────────────────────────────────────────────

    def _rebuild_index(self) -> None:
        """重建 TF-IDF 索引"""
        doc_count = len(self._entries)
        if doc_count == 0:
            self._idf = {}
            self._entry_tfs = []
            return

        # 计算每篇文档的 TF
        self._entry_tfs = []
        df: dict[str, int] = {}  # 文档频率
        for entry in self._entries:
            tokens = _tokenize(entry.content)
            tf = _compute_tf(tokens)
            self._entry_tfs.append(tf)
            for term in tf:
                df[term] = df.get(term, 0) + 1

        # 计算 IDF
        self._idf = {
            term: math.log((doc_count + 1) / (freq + 1)) + 1
            for term, freq in df.items()
        }

    # ── 检索 ────────────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        top_k: int = 5,
        category: str | None = None,
        min_score: float = 0.05,
    ) -> list[dict[str, Any]]:
        """
        基于TF-IDF检索与query最相关的知识条目。

        返回格式：
        [
            {
                "id": "kb_001",
                "content": "...",
                "source": "来源",
                "category": "分类",
                "tags": [...],
                "score": 0.85,
            },
            ...
        ]
        """
        if not self._entries:
            return []

        query_tokens = _tokenize(query)
        query_tf = _compute_tf(query_tokens)

        scored: list[tuple[float, int]] = []
        for idx, entry_tf in enumerate(self._entry_tfs):
            # 分类过滤
            if category and self._entries[idx].category != category:
                continue

            # 计算 TF-IDF 余弦相似度
            score = 0.0
            q_norm = 0.0
            d_norm = 0.0
            for term, q_tf_val in query_tf.items():
                idf = self._idf.get(term, 0)
                q_weight = q_tf_val * idf
                d_weight = entry_tf.get(term, 0) * idf
                score += q_weight * d_weight
                q_norm += q_weight ** 2
                d_norm += d_weight ** 2

            if q_norm > 0 and d_norm > 0:
                score = score / (math.sqrt(q_norm) * math.sqrt(d_norm))
            else:
                score = 0.0

            if score >= min_score:
                scored.append((score, idx))

        scored.sort(key=lambda x: x[0], reverse=True)
        results = []
        for score, idx in scored[:top_k]:
            entry = self._entries[idx]
            results.append({
                "id": entry.id,
                "content": entry.content,
                "source": entry.source,
                "category": entry.category,
                "tags": entry.tags,
                "score": round(score, 4),
            })
        return results

    # ── 动态更新 ────────────────────────────────────────────────────────────

    def add_entry(
        self,
        content: str,
        source: str = "动态添加",
        category: str = "未分类",
        tags: list[str] | None = None,
        entry_id: str | None = None,
    ) -> str:
        """
        添加一条知识到知识库，返回条目ID。
        支持动态更新：Agent工具调用结果、用户手动录入等。
        """
        now = int(time.time())
        entry = KnowledgeEntry(
            id=entry_id or f"kb_{uuid.uuid4().hex[:8]}",
            content=content,
            source=source,
            category=category,
            tags=tags or [],
            created_at=now,
            updated_at=now,
        )
        self._entries.append(entry)
        self._save_entry(entry)
        self._rebuild_index()
        return entry.id

    def update_entry(self, entry_id: str, content: str | None = None,
                     source: str | None = None, category: str | None = None,
                     tags: list[str] | None = None) -> bool:
        """更新已有知识条目"""
        for i, entry in enumerate(self._entries):
            if entry.id == entry_id:
                if content is not None:
                    entry.content = content
                if source is not None:
                    entry.source = source
                if category is not None:
                    entry.category = category
                if tags is not None:
                    entry.tags = tags
                entry.updated_at = int(time.time())
                self._rewrite_all()
                self._rebuild_index()
                return True
        return False

    def delete_entry(self, entry_id: str) -> bool:
        """删除知识条目"""
        original_len = len(self._entries)
        self._entries = [e for e in self._entries if e.id != entry_id]
        if len(self._entries) < original_len:
            self._rewrite_all()
            self._rebuild_index()
            return True
        return False

    # ── 统计 ────────────────────────────────────────────────────────────────

    def stats(self) -> dict[str, Any]:
        """返回知识库统计信息"""
        categories: dict[str, int] = {}
        for entry in self._entries:
            categories[entry.category] = categories.get(entry.category, 0) + 1
        return {
            "total_entries": len(self._entries),
            "categories": categories,
            "index_built": bool(self._idf),
        }

    def get_all_entries(self) -> list[KnowledgeEntry]:
        """返回所有知识条目"""
        return list(self._entries)
