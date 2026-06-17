"""
上下文工程：记忆分层 + 对话历史管理

三层记忆架构：
1. 短期记忆（ShortTermMemory）：当前会话的即时事件，滑动窗口 + 溢出摘要压缩
2. 工作记忆（WorkingMemory）：跨轮持久的关键信息，自动压缩保持精炼
3. 长期记忆（LongTermMemory）：持久化存储，按相关性检索注入上下文

对话历史管理：
- 滑动窗口：短期记忆保留最近 N 条，超出部分压缩为摘要
- 摘要压缩：溢出事件通过LLM生成精炼摘要，保留关键信息
- 跨轮摘要：每轮结束时将关键信息提炼到工作记忆
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _tokenize(text: str) -> set[str]:
    clean = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return {tok for tok in clean.split() if len(tok) > 1}


def _similarity(a: str, b: str) -> float:
    ta = _tokenize(a)
    tb = _tokenize(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _estimate_tokens(text: str) -> int:
    """粗略估算token数（中文约1.5字/token，英文约4字符/token）"""
    chinese_chars = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    other_chars = len(text) - chinese_chars
    return int(chinese_chars / 1.5 + other_chars / 4)


# ── 短期记忆：滑动窗口 + 溢出摘要 ──────────────────────────────────────────

@dataclass
class ShortTermMemory:
    """短期记忆：当前会话的即时事件，带滑动窗口和溢出摘要压缩"""

    events: list[dict] = field(default_factory=list)
    overflow_summary: str = ""          # 溢出事件的摘要
    window_size: int = 20               # 滑动窗口大小
    _settings: Any = None               # 用于调用LLM生成摘要

    def add(self, event_type: str, content: str) -> None:
        self.events.append({"type": event_type, "content": content, "ts": int(time.time())})
        # 超出窗口时触发压缩
        if len(self.events) > self.window_size * 2:
            self._compress_overflow()

    def recent(self, limit: int | None = None) -> list[dict]:
        if limit is None:
            limit = self.window_size
        return self.events[-limit:]

    def get_context_with_summary(self, limit: int | None = None) -> str:
        """获取带溢出摘要的上下文，用于注入prompt"""
        parts = []
        if self.overflow_summary:
            parts.append(f"[早期对话摘要] {self.overflow_summary}")
        recent_events = self.recent(limit)
        if recent_events:
            event_lines = []
            for ev in recent_events:
                event_lines.append(f"[{ev['type']}] {ev['content']}")
            parts.append("\n".join(event_lines))
        return "\n".join(parts)

    def _compress_overflow(self) -> None:
        """将超出窗口的旧事件压缩为摘要"""
        if len(self.events) <= self.window_size:
            return

        overflow = self.events[:len(self.events) - self.window_size]
        self.events = self.events[len(self.events) - self.window_size:]

        # 构建溢出事件的文本描述
        overflow_text = "\n".join(
            f"[{ev['type']}] {ev['content'][:200]}" for ev in overflow
        )

        # 如果有LLM设置，调用LLM生成摘要；否则简单拼接
        if self._settings:
            try:
                summary = self._llm_summarize(overflow_text)
            except Exception:
                summary = self._simple_summarize(overflow_text)
        else:
            summary = self._simple_summarize(overflow_text)

        # 合并到已有的溢出摘要
        if self.overflow_summary:
            self.overflow_summary = f"{self.overflow_summary} | {summary}"
        else:
            self.overflow_summary = summary

        # 溢出摘要本身也不能太长
        if len(self.overflow_summary) > 500:
            self.overflow_summary = self.overflow_summary[:500] + "..."

    def _simple_summarize(self, overflow_text: str) -> str:
        """简单摘要：提取关键事件类型和内容"""
        tool_calls = []
        observations = []
        thoughts = []
        for line in overflow_text.split("\n"):
            if line.startswith("[tool_call]"):
                tool_calls.append(line.split("]", 1)[1].strip()[:60])
            elif line.startswith("[observation]"):
                observations.append(line.split("]", 1)[1].strip()[:80])
            elif line.startswith("[thought]"):
                thoughts.append(line.split("]", 1)[1].strip()[:60])

        parts = []
        if tool_calls:
            parts.append(f"调用工具: {', '.join(tool_calls[:5])}")
        if observations:
            parts.append(f"观察结果: {'; '.join(observations[:3])}")
        if thoughts:
            parts.append(f"思考: {'; '.join(thoughts[:3])}")
        return " | ".join(parts) if parts else overflow_text[:200]

    def _llm_summarize(self, overflow_text: str) -> str:
        """调用LLM生成高质量摘要"""
        import httpx
        url = self._settings.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._settings.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._settings.model_name,
            "messages": [
                {"role": "system", "content": "你是一个摘要生成器。将以下对话事件压缩为1-2句话的精炼摘要，保留关键信息（目的地、预算、偏好、已完成的操作）。只输出摘要，不要多余文字。"},
                {"role": "user", "content": overflow_text[:2000]},
            ],
            "temperature": 0.0,
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.post(url, headers=headers, json=payload)
        if response.status_code >= 400:
            return self._simple_summarize(overflow_text)
        data = response.json()
        choices = data.get("choices", [])
        if choices:
            content = choices[0].get("message", {}).get("content", "")
            return content.strip() if content else self._simple_summarize(overflow_text)
        return self._simple_summarize(overflow_text)

    def clear(self) -> None:
        self.events.clear()
        self.overflow_summary = ""


# ── 工作记忆：跨轮持久的关键信息 ────────────────────────────────────────────

@dataclass
class WorkingMemory:
    """
    工作记忆：跨轮持久的关键信息，自动压缩保持精炼

    与短期记忆的区别：
    - 短期记忆：当前会话的即时事件，会话结束后清空
    - 工作记忆：跨轮持久，记录用户需求、约束、已确认的信息

    与长期记忆的区别：
    - 长期记忆：持久化存储所有历史，按相关性检索
    - 工作记忆：只保留当前任务相关的精炼信息，始终注入prompt
    """

    objective: str = ""                # 用户核心目标
    constraints: list[str] = field(default_factory=list)  # 已确认的约束
    confirmed_facts: list[str] = field(default_factory=list)  # 已确认的事实
    pending_questions: list[str] = field(default_factory=list)  # 待确认的问题
    max_chars: int = 800               # 工作记忆最大字符数

    def update_objective(self, user_input: str) -> None:
        """更新核心目标"""
        if not self.objective:
            self.objective = f"初始需求: {user_input}"
        else:
            self.objective += f"\n新一轮输入: {user_input}"
        self._trim_if_needed()

    def add_constraint(self, constraint: str) -> None:
        """添加已确认的约束"""
        # 去重
        if constraint not in self.constraints:
            self.constraints.append(constraint)
        self._trim_if_needed()

    def add_fact(self, fact: str) -> None:
        """添加已确认的事实（如工具查询结果）"""
        if fact not in self.confirmed_facts:
            self.confirmed_facts.append(fact)
        self._trim_if_needed()

    def add_pending_question(self, question: str) -> None:
        """添加待确认的问题"""
        if question not in self.pending_questions:
            self.pending_questions.append(question)

    def remove_pending_question(self, question: str) -> None:
        """移除已回答的问题"""
        self.pending_questions = [q for q in self.pending_questions if q != question]

    def render(self) -> str:
        """渲染为可注入prompt的文本"""
        parts = []
        if self.objective:
            parts.append(f"【核心目标】{self.objective}")
        if self.constraints:
            parts.append("【已确认约束】\n" + "\n".join(f"- {c}" for c in self.constraints))
        if self.confirmed_facts:
            parts.append("【已确认事实】\n" + "\n".join(f"- {f}" for f in self.confirmed_facts[-10:]))
        if self.pending_questions:
            parts.append("【待确认问题】\n" + "\n".join(f"- {q}" for q in self.pending_questions))
        return "\n".join(parts)

    def _trim_if_needed(self) -> None:
        """超过最大字符数时压缩"""
        total = len(self.render())
        if total <= self.max_chars:
            return

        # 优先压缩：facts截断 > constraints截断 > objective截断
        while len(self.confirmed_facts) > 3 and len(self.render()) > self.max_chars:
            self.confirmed_facts = self.confirmed_facts[-3:]
        while len(self.constraints) > 5 and len(self.render()) > self.max_chars:
            self.constraints = self.constraints[-5:]
        if len(self.objective) > 400:
            self.objective = self.objective[:400] + "..."

    def clear(self) -> None:
        self.objective = ""
        self.constraints.clear()
        self.confirmed_facts.clear()
        self.pending_questions.clear()


# ── 长期记忆：持久化存储 + 相关性检索 ───────────────────────────────────────

@dataclass
class LongTermMemory:
    """长期记忆：持久化存储，按相关性检索注入上下文"""

    file_path: Path

    def add(self, content: str, tags: list[str] | None = None) -> None:
        item = {
            "content": content,
            "tags": tags or [],
            "ts": int(time.time()),
        }
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        with self.file_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    def _load_all(self) -> list[dict]:
        if not self.file_path.exists():
            return []
        lines = self.file_path.read_text(encoding="utf-8").splitlines()
        items: list[dict] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return items

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        """按相关性检索长期记忆"""
        items = self._load_all()
        scored = []
        for item in items:
            content = str(item.get("content", ""))
            score = _similarity(query, content)
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def search_by_tags(self, tags: list[str], top_k: int = 5) -> list[dict]:
        """按标签检索长期记忆"""
        items = self._load_all()
        scored = []
        for item in items:
            item_tags = set(item.get("tags", []))
            overlap = len(set(tags) & item_tags)
            if overlap > 0:
                scored.append((overlap, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def get_recent(self, limit: int = 5) -> list[dict]:
        """获取最近添加的记录"""
        items = self._load_all()
        return items[-limit:]

    def render_for_context(self, query: str, top_k: int = 3, max_chars: int = 500) -> str:
        """检索并渲染为可注入prompt的文本"""
        results = self.search(query, top_k=top_k)
        if not results:
            return ""
        parts = []
        total_chars = 0
        for item in results:
            content = str(item.get("content", ""))[:200]
            tags = ", ".join(item.get("tags", []))
            line = f"[长期记忆 | 标签: {tags}] {content}"
            if total_chars + len(line) > max_chars:
                break
            parts.append(line)
            total_chars += len(line)
        return "\n".join(parts)
