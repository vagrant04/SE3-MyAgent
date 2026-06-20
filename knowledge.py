from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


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

# 期望维持的条数上限：压缩任务会把库压到 ≤ MAX_ENTRIES
MAX_ENTRIES = 10

# 触发后台压缩的阈值倍数：实际条数 ≥ MAX_ENTRIES * COMPACT_TRIGGER_RATIO 时启动压缩
COMPACT_TRIGGER_RATIO = 2.0


@dataclass
class SharedKnowledgeBase:
    """跨对话共享的知识库。

    用于沉淀可跨行程复用的用户偏好/约束。
    检索路径走全量注入（参见 agent_core.run），不再做相关性筛选；
    膨胀控制由后台 compact 任务负责（语义合并 + 冲突解决 + 砍至 MAX_ENTRIES）。
    """

    file_path: Path = field(default_factory=lambda: DEFAULT_KNOWLEDGE_FILE)
    # 防止并发触发多个 compact 任务
    _compact_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _compact_running: bool = field(default=False, init=False, repr=False)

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
            # 用纳秒精度，避免压缩期间并发 add 与 snapshot_ts_max 撞秒导致丢失
            "ts": time.time_ns(),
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

    # ── 容量管理 / 离线压缩 ─────────────────────────────────────────────────

    def count(self) -> int:
        """当前条数。"""
        return len(self._load_all())

    def should_compact(self) -> bool:
        """当前是否达到触发后台压缩的阈值。"""
        return self.count() >= int(MAX_ENTRIES * COMPACT_TRIGGER_RATIO)

    def compact(
        self,
        llm_caller: Callable[[list[dict[str, str]], float], dict] | None = None,
        max_entries: int = MAX_ENTRIES,
        force: bool = False,
    ) -> dict:
        """
        离线压缩：合并语义重复 + 解决冲突 + 砍至 max_entries 条。

        参数:
            llm_caller: 形如 `f(messages, temperature) -> completion_dict` 的函数；
                        如果为 None 则只做规则层兜底（按 ts 倒序截断）。
            max_entries: 目标上限。
            force: True 时即便当前条数 <= max_entries 也会跑 LLM 合并冲突（用户主动触发用）；
                   False 时若未超上限则直接 noop（自动后台触发用）。

        返回:
            {"before": int, "after": int, "mode": "llm"|"truncate"|"noop", "error": str|None}
        """
        # 1. 快照当前库
        snapshot = self._load_all()
        before = len(snapshot)
        if not force and before <= max_entries:
            return {"before": before, "after": before, "mode": "noop", "error": None}
        if before == 0:
            return {"before": 0, "after": 0, "mode": "noop", "error": None}

        snapshot_ts_max = max((int(i.get("ts", 0)) for i in snapshot), default=0)

        compacted: list[dict] | None = None
        mode = "truncate"
        error: str | None = None

        # 2. 尝试用 LLM 做语义压缩
        if llm_caller is not None:
            try:
                compacted = self._llm_compact(snapshot, llm_caller, max_entries)
                mode = "llm"
            except Exception as exc:
                error = f"LLM 压缩失败: {exc}"
                compacted = None

        # 3. 兜底：按 ts 倒序保留最新 max_entries 条
        if compacted is None:
            sorted_items = sorted(snapshot, key=lambda i: int(i.get("ts", 0)), reverse=True)
            compacted = sorted_items[:max_entries]
            mode = "truncate"

        # 4. 合并压缩期间新增的条目（用 ts 边界保护并发写入）
        current = self._load_all()
        appended_during_compact = [
            i for i in current if int(i.get("ts", 0)) > snapshot_ts_max
        ]

        # 5. 对压缩结果 + 增量再做一次字面去重，避免极端重复
        final: list[dict] = []
        for item in compacted + appended_during_compact:
            text = str(item.get("content", "")).strip()
            if not text:
                continue
            dup = False
            for existing in final:
                if _similarity(text, str(existing.get("content", ""))) > DEDUP_THRESHOLD:
                    dup = True
                    break
            if not dup:
                final.append(item)

        self._rewrite(final)
        return {"before": before, "after": len(final), "mode": mode, "error": error}

    def _llm_compact(
        self,
        items: list[dict],
        llm_caller: Callable[[list[dict[str, str]], float], dict],
        max_entries: int,
    ) -> list[dict]:
        """调用 LLM 把 items 合并冲突、去重、压缩至 max_entries 条。"""
        # 构造紧凑的输入（只给 LLM 看 content + ts）
        brief = [
            {"i": idx, "content": str(it.get("content", "")), "ts": int(it.get("ts", 0))}
            for idx, it in enumerate(items)
        ]
        system_prompt = (
            "你是用户偏好库维护助手。下面是用户在多次对话中沉淀下来的偏好/约束条目，"
            "可能存在语义重复（不同措辞表达相同含义）或直接冲突（如「预算3000」与「预算无上限」）。\n\n"
            "请按以下规则压缩这份列表：\n"
            "1. 合并语义重复的条目，保留措辞最清晰、最具体的一条；\n"
            "2. 解决直接冲突：保留 ts 较大（更新）的那一条，丢弃旧的；\n"
            "3. 删除模糊、自相矛盾、或一次性的条目；\n"
            f"4. 最终输出不超过 {max_entries} 条，按重要性从高到低排序。\n\n"
            "只输出 JSON，不要任何解释或 markdown："
            '{"compacted": ["...", "..."]}'
        )
        user_payload = {"entries": brief, "max_entries": max_entries}

        completion = llm_caller(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            0.1,
        )

        # 容错地解析 completion
        content = ""
        if isinstance(completion, dict):
            choices = completion.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                raw = msg.get("content", "")
                if isinstance(raw, str):
                    content = raw
        content = content.strip()
        if content.startswith("```"):
            lines = content.splitlines()
            if len(lines) >= 3:
                content = "\n".join(lines[1:-1]).strip()
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            start = content.find("{")
            end = content.rfind("}")
            if start != -1 and end != -1 and end > start:
                data = json.loads(content[start : end + 1])
            else:
                raise

        compacted_texts = data.get("compacted", []) if isinstance(data, dict) else []
        if not isinstance(compacted_texts, list):
            raise ValueError("LLM 返回的 compacted 字段不是 list")

        # 把字符串结果包装回完整记录格式，ts 用当前时间
        now = time.time_ns()
        result: list[dict] = []
        for text in compacted_texts[:max_entries]:
            text = str(text).strip()
            if not text:
                continue
            # 尝试沿用旧条目的 ts/source（按字面相似度回查），保留溯源信息
            best = None
            best_score = 0.0
            for it in items:
                s = _similarity(text, str(it.get("content", "")))
                if s > best_score:
                    best_score = s
                    best = it
            base = best if (best and best_score >= 0.3) else {}
            result.append({
                "content": text,
                "tags": base.get("tags", ["preference"]),
                "source_conversation_id": base.get("source_conversation_id", ""),
                "ts": int(base.get("ts", now)) if base else now,
            })
        return result

    def maybe_trigger_compact_async(
        self,
        llm_caller: Callable[[list[dict[str, str]], float], dict] | None,
        on_done: Callable[[dict], None] | None = None,
    ) -> bool:
        """
        如果当前已超过触发阈值，异步启动一次压缩。

        返回:
            是否启动了一次压缩（False 表示尚未达到阈值或已有任务在跑）。
        """
        if not self.should_compact():
            return False
        with self._compact_lock:
            if self._compact_running:
                return False
            self._compact_running = True

        def _runner() -> None:
            try:
                result = self.compact(llm_caller=llm_caller)
            except Exception as exc:
                result = {"before": -1, "after": -1, "mode": "error", "error": str(exc)}
            finally:
                with self._compact_lock:
                    self._compact_running = False
                if on_done is not None:
                    try:
                        on_done(result)
                    except Exception:
                        pass

        thread = threading.Thread(target=_runner, name="kb-compact", daemon=True)
        thread.start()
        return True

    def is_compacting(self) -> bool:
        """是否有压缩任务正在后台运行。"""
        with self._compact_lock:
            return self._compact_running
