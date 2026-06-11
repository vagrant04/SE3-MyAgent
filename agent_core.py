from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from config import Settings
from conversation import ConversationManager
from knowledge import SharedKnowledgeBase
from memory import LongTermMemory, ShortTermMemory
from tools import get_all_tools


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json_loads(content: str) -> dict[str, Any]:
    content = content.strip()
    if content.startswith("```"):
        lines = content.splitlines()
        if len(lines) >= 3:
            content = "\n".join(lines[1:-1]).strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(content[start : end + 1])
        raise


def _extract_model_content(completion: Any) -> str:
    # 兼容不同 SDK / 网关返回格式：
    # 1) 标准对象：completion.choices[0].message.content
    # 2) 字典：{"choices":[{"message":{"content":"..."}}]}
    # 3) 字符串：直接返回（有些兼容层会直接给 content）
    if isinstance(completion, str):
        return completion

    if isinstance(completion, dict):
        choices = completion.get("choices", [])
        if choices:
            message = choices[0].get("message", {})
            content = message.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                texts = [
                    str(item.get("text", ""))
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                return "".join(texts)
        return "{}"

    choices = getattr(completion, "choices", None)
    if choices:
        first = choices[0]
        message = getattr(first, "message", None)
        content = getattr(message, "content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = []
            for item in content:
                text = getattr(item, "text", None)
                if text:
                    texts.append(str(text))
            return "".join(texts)

    return "{}"


def _looks_like_html(text: str) -> bool:
    sample = text.lstrip().lower()
    return sample.startswith("<!doctype html") or sample.startswith("<html")


@dataclass
class AgentResult:
    session_id: str
    final_response: str
    trace: list[dict[str, Any]]
    status: str


class AutonomousTravelAgent:
    def __init__(
        self,
        settings: Settings,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        conversation_manager: ConversationManager | None = None,
        knowledge_base: SharedKnowledgeBase | None = None,
    ) -> None:
        self.settings = settings
        self.tools = get_all_tools()
        self.enabled_tools: set[str] = {t.name for t in self.tools}
        self.short_memory = ShortTermMemory()
        self.long_memory = LongTermMemory(settings.long_term_memory_file)
        self.conversation_manager = conversation_manager
        self.knowledge_base = knowledge_base or SharedKnowledgeBase()
        self.shared_knowledge: list[str] = []
        self.event_callback = event_callback
        self.trace: list[dict[str, Any]] = []
        self.status = "idle"
        self.last_session_id: str | None = None
        self.turn_index = 0
        self.persistent_core_objective = ""
        self.persistent_plan_steps: list[str] = []
        self.persistent_plan_status: dict[int, str] = {}
        self.all_turn_records: list[dict[str, Any]] = []

    def get_status(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "last_session_id": self.last_session_id,
            "trace_events": len(self.trace),
            "turn_index": self.turn_index,
            "has_plan": bool(self.persistent_plan_steps),
        }

    def run(self, user_input: str) -> AgentResult:
        session_id = str(uuid.uuid4())
        self.last_session_id = session_id
        self.trace = []
        self.turn_index += 1
        self.status = "planning" if not self.persistent_plan_steps else "executing"

        # 不再检索长期记忆，避免被过往记录误导
        long_memories = []

        # ====== 跨对话知识共享：按相关性检索已沉淀的用户偏好/约束 ======
        self.shared_knowledge = [
            str(item.get("content", ""))
            for item in self.knowledge_base.search(user_input, top_k=3)
        ]
        if self.shared_knowledge:
            self._emit(
                session_id,
                "thought",
                {"content": "[跨对话知识] 已注入相关用户偏好:\n- " + "\n- ".join(self.shared_knowledge)},
            )

        # ====== 跨轮持久核心目标（只增不减） ======
        if not self.persistent_core_objective:
            self.persistent_core_objective = f"初始需求: {user_input}"
        else:
            self.persistent_core_objective += f"\n新一轮用户输入: {user_input}"

        self._emit(session_id, "thought", {"content": f"收到目标：{user_input}"})
        self.short_memory.add("user_input", user_input)

        # ====== Phase 1: Plan 只执行一次 ======
        if not self.persistent_plan_steps:
            self._emit(session_id, "thought", {"content": "[Plan阶段] 正在生成初始宏观计划..."})
            initial_plan = self._generate_initial_plan(user_input, long_memories)
            self.persistent_plan_steps = self._extract_plan_steps(initial_plan)
            self.persistent_plan_status = {idx: "待处理" for idx in range(1, len(self.persistent_plan_steps) + 1)}
            self._emit(
                session_id,
                "thought",
                {"content": f"[Plan阶段] 初始计划已生成:\n{self._render_plan_with_status()}"},
            )
        else:
            self._emit(session_id, "thought", {"content": "[Plan阶段] 已存在历史计划，跳过重新制定。"})

        high_level_plan = self._render_plan_with_status()
        self.short_memory.add("plan", high_level_plan)

        final_response = ""

        # ====== Phase 2: Execute (ReAct 循环阶段) ======
        for step in range(1, self.settings.max_steps + 1):
            self.status = "executing"
            steps_remaining = self.settings.max_steps - step
            convergence_hint = ""
            if steps_remaining <= 2:
                convergence_hint = (
                    f"剩余步数仅 {steps_remaining}，请优先输出阶段性收敛结果。"
                )
                self._emit(
                    session_id,
                    "thought",
                    {"content": f"[系统提醒] {convergence_hint}"},
                )
            try:
                decision = self._decide_next_action(
                    user_input=user_input,
                    step=step,
                    high_level_plan=high_level_plan,
                    core_objective=self.persistent_core_objective,
                    steps_remaining=steps_remaining,
                    convergence_hint=convergence_hint,
                )
            except Exception as exc:
                self.status = "finished"
                err_msg = (
                    "模型调用失败："
                    f"{exc}\n"
                    "请检查 .env 中 BASE_URL 是否是 OpenAI 兼容 API 地址（不是网页地址），"
                    "并确认 API_KEY 与 MODEL_NAME 可用。"
                )
                self._emit(session_id, "error", {"message": err_msg})
                final_response = "因模型接口配置异常，当前会话已停止。请修正 .env 后重试。"
                self._emit(
                    session_id,
                    "final",
                    {"final_response": final_response, "plan": high_level_plan},
                )
                if self.conversation_manager:
                    self.conversation_manager.write_record(
                        self.conversation_manager.get_active_id() or "",
                        {"role": "agent", "content": self._build_partial_response(final_response), "session_id": session_id, "status": "error"},
                    )
                break

            try:
                thought = str(decision.get("thought", "")).strip()
                if thought:
                    self.short_memory.add("thought", thought)
                    self._emit(session_id, "thought", {"content": thought})

                plan_update = str(decision.get("plan_update", "")).strip()
                if plan_update:
                    self._apply_plan_status_update(plan_update)
                    high_level_plan = self._render_plan_with_status()
                    self.short_memory.add("plan", high_level_plan)

                objective_update = str(decision.get("objective_update", "")).strip()
                if objective_update:
                    self.persistent_core_objective = f"{self.persistent_core_objective}\n{objective_update}"
                    self.short_memory.add("objective", f"追加目的: {objective_update}")

                action = decision.get("action")
                if not isinstance(action, dict):
                    action = {}
                action_type = str(action.get("type", "reflect")).strip()

                if action_type == "tool_call":
                    tool_name = str(action.get("tool_name", "")).strip()
                    arguments = action.get("arguments", {}) or {}

                    tool_event = {
                        "tool_name": tool_name,
                        "params": arguments,
                        "source_spec": "e:/se3/iteration2/agent工具调用需求文档.md",
                    }
                    self._emit(session_id, "tool_call", tool_event)
                    self.short_memory.add("tool_call", json.dumps(tool_event, ensure_ascii=False))

                    # 实际执行工具
                    target_tool = next((t for t in self.tools if t.name == tool_name), None)
                    if target_tool:
                        try:
                            tool_result = target_tool.execute(**arguments)
                            result_summary = json.dumps(tool_result, ensure_ascii=False)
                        except Exception as e:
                            result_summary = f"工具执行异常: {e}"
                    else:
                        result_summary = f"未找到名为 {tool_name} 的工具"

                    observation = {
                        "tool_name": tool_name,
                        "result_summary": result_summary,
                    }
                    self._emit(session_id, "observation", observation)
                    self.short_memory.add("observation", observation["result_summary"])
                    continue

                if action_type == "final_answer":
                    final_response = str(action.get("final_answer", "")).strip()
                    if not final_response:
                        final_response = "已完成当前轮规划。"
                    self.status = "finished"
                    self._emit(
                        session_id,
                        "final",
                        {
                            "final_response": final_response,
                            "plan": self._render_plan_with_status(),
                        },
                    )
                    self.long_memory.add(
                        content=f"用户需求: {user_input}\n最终答复: {final_response}",
                        tags=["travel", "final"],
                    )
                    if self.conversation_manager:
                        self.conversation_manager.write_record(
                            self.conversation_manager.get_active_id() or "",
                            {"role": "agent", "content": final_response, "session_id": session_id, "status": "final"},
                        )
                    break

                if action_type == "converge":
                    summary = str(action.get("summary", "")).strip()
                    if not summary:
                        summary = "已进行阶段性收敛，可继续补充约束进入下一轮规划。"
                    final_response = summary
                    self.status = "finished"
                    self._emit(
                        session_id,
                        "final",
                        {
                            "final_response": final_response,
                            "plan": self._render_plan_with_status(),
                            "stage": "intermediate",
                        },
                    )
                    self.long_memory.add(
                        content=f"用户需求: {user_input}\n阶段性收敛: {final_response}",
                        tags=["travel", "intermediate"],
                    )
                    if self.conversation_manager:
                        self.conversation_manager.write_record(
                            self.conversation_manager.get_active_id() or "",
                            {"role": "agent", "content": final_response, "session_id": session_id, "status": "converge"},
                        )
                    break

                self.short_memory.add("reflect", "继续下一步决策")
            except Exception as exc:
                self.status = "finished"
                final_response = f"执行异常: {exc}"
                self._emit(session_id, "error", {"message": final_response})
                self._emit(
                    session_id,
                    "final",
                    {"final_response": final_response, "plan": high_level_plan},
                )
                if self.conversation_manager:
                    self.conversation_manager.write_record(
                        self.conversation_manager.get_active_id() or "",
                        {"role": "agent", "content": self._build_partial_response(final_response), "session_id": session_id, "status": "error"},
                    )
                break

        if self.status != "finished":
            self.status = "finished"
            final_response = (
                "达到最大步数，已停止。你可以继续补充偏好，我会基于当前记忆继续规划。"
            )
            self._emit(
                session_id,
                "final",
                {"final_response": final_response, "plan": self._render_plan_with_status()},
            )
            if self.conversation_manager:
                self.conversation_manager.write_record(
                    self.conversation_manager.get_active_id() or "",
                    {"role": "agent", "content": self._build_partial_response(final_response), "session_id": session_id, "status": "max_steps"},
                )

        # 强制记录本轮重要信息并累加到核心梗概，供下一轮提示词注入
        important = self._summarize_turn_important_info(user_input=user_input, final_response=final_response)
        self.persistent_core_objective += f"\n【第{self.turn_index}轮重要信息】{important}"

        # ====== 跨对话知识共享：提炼本轮可复用的用户偏好/约束并沉淀 ======
        self._extract_and_store_preferences(user_input=user_input, final_response=final_response)

        # ====== 运行结束后保存 trace 到 eval_records.jsonl ======
        self._save_eval_record(session_id, user_input, final_response, self.trace)
        self.all_turn_records.append(
            {
                "turn": self.turn_index,
                "session_id": session_id,
                "user_input": user_input,
                "trace": self.trace,
                "final_response": final_response,
            }
        )

        return AgentResult(
            session_id=session_id,
            final_response=final_response,
            trace=self.trace,
            status=self.status,
        )

    def _generate_initial_plan(self, user_input: str, long_memories: list[dict[str, Any]]) -> str:
        system_prompt = (
            "你是一个旅行规划 Planner。你的任务是根据用户的需求和相关记忆，"
            "制定解决该问题的【工作步骤大纲】（即你将如何一步步完成这个规划），而不是直接生成最终的旅游行程。\n"
            "例如，你的步骤应该类似：\n"
            "1. 澄清用户的具体出行天数和预算需求\n"
            "2. 查询目标城市的必去景点和最新天气\n"
            "3. 估算交通和住宿成本\n"
            "4. 拟定每日的具体行程安排并汇总输出\n\n"
            "请以清晰的编号列表形式输出这个解决过程的计划，不需要调用工具。"
        )
        user_prompt = {
            "goal": user_input,
            "shared_user_preferences": [
                f"【跨对话已知用户偏好（供参考，若与本次需求冲突以本次为准）】：{pref}"
                for pref in self.shared_knowledge
            ] if self.shared_knowledge else [],
            "long_memories": [
                f"【历史参考信息（请注意：这仅是过去的记录，目的地和约束可能与本次完全无关）】：{mem}" 
                for mem in long_memories
            ] if long_memories else []
        }
        try:
            completion = self._request_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                ],
                temperature=0.3,
            )
            content = _extract_model_content(completion)
            return content.strip() if content else "（无初始计划）"
        except Exception as e:
            return f"（生成初始计划失败: {e}）"

    def _save_eval_record(self, session_id: str, user_input: str, final_response: str, trace: list[dict[str, Any]]) -> None:
        import os
        from pathlib import Path
        record_file = Path("data/eval_records.jsonl")
        record_file.parent.mkdir(parents=True, exist_ok=True)
        
        record = {
            "session_id": session_id,
            "timestamp": _utc_now(),
            "user_input": user_input,
            "final_response": final_response,
            "trace": trace
        }
        with open(record_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _decide_next_action(
        self,
        user_input: str,
        step: int,
        high_level_plan: str,
        core_objective: str,
        steps_remaining: int,
        convergence_hint: str,
    ) -> dict[str, Any]:
        # 获取本次会话全部的历史记录（不加 limit）
        recent_short = self.short_memory.recent(limit=None)
        tool_docs = [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in self.tools if t.name in self.enabled_tools
        ]

        system_prompt = (
            "你是一个自治旅行规划 Agent，不是固定 workflow。\n"
            "你必须每一轮自主选择下一步行动：反思、调用工具、或输出最终答案。\n"
            "你有短期记忆（recent_short）和跨轮完整记录（all_previous_turn_records），请在决策中利用它们。\n"
            "【执行规则】：禁止重新制定计划。你只能在 plan_update 字段里给既有步骤增加状态标记（已完成/进行中）。\n"
            "【强制上下文记录】：core_objective 记录了用户的初始需求和多轮以来的核心信息。为了防止遗忘，你必须在 objective_update 字段中提炼并记录本轮的重要信息/约束，系统会将其累加并在下轮强调。\n"
            "当信息暂不完整但已可交付阶段结果时，请使用 converge 动作主动收敛。\n"
            "当剩余步数很少时，优先收敛而不是继续发散探索。\n"
            "请仅输出 JSON，不要 markdown，不要多余文字。"
        )
        
        context_prompt = (
            "=========================================\n"
            "【！！！极其重要的核心目的与上下文（绝对不能偏离）！！！】\n"
            f"{core_objective}\n"
            "=========================================\n"
            "【跨对话已知用户偏好（供参考，非本轮硬约束；与本次需求冲突时以本次为准）】\n"
            f"{json.dumps(self.shared_knowledge, ensure_ascii=False)}\n"
            "=========================================\n"
            "【当前的工作计划（只允许标注状态，禁止修改原始内容）】\n"
            f"{high_level_plan}\n"
            "=========================================\n"
            "【之前轮次的完整记录（必须参考，不可忽略）】\n"
            f"{json.dumps(self.all_turn_records, ensure_ascii=False)}\n"
            "=========================================\n"
        )

        user_prompt = {
            "step": step,
            "steps_remaining": steps_remaining,
            "convergence_hint": convergence_hint,
            "goal": user_input,
            "recent_short": recent_short,
            "available_tools": tool_docs,
            "output_schema": {
                "thought": "string",
                "plan_update": "string, 仅允许写状态标记，例如: 1:已完成;2:进行中",
                "objective_update": "string, 强制总结本轮获得的重要信息/新约束，以累加到核心上下文中",
                "action": {
                    "type": "tool_call | final_answer | converge | reflect",
                    "tool_name": "string, when type=tool_call",
                    "arguments": "object, when type=tool_call",
                    "final_answer": "string, when type=final_answer",
                    "summary": "string, when type=converge",
                },
            },
        }

        completion = self._request_chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "system", "content": context_prompt},
                {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
            ],
            temperature=0.2,
        )

        content = _extract_model_content(completion) or "{}"
        if _looks_like_html(content):
            preview = content[:120].replace("\n", " ")
            raise ValueError(
                "收到 HTML 页面而非模型 JSON 响应。"
                f"响应片段: {preview}"
            )
        try:
            return _safe_json_loads(content)
        except json.JSONDecodeError:
            # 兜底策略：保守地进入反思，避免中断会话。
            return {
                "thought": f"模型输出不是合法 JSON，原始输出: {content[:200]}",
                "plan_update": high_level_plan,
                "action": {"type": "reflect"},
            }

    def _emit(self, session_id: str, event_type: str, data: dict[str, Any]) -> None:
        event = {
            "timestamp": _utc_now(),
            "event_type": event_type,
            "session_id": session_id,
            "data": data,
        }
        self.trace.append(event)
        if self.event_callback:
            self.event_callback(event)

    def _request_chat_completion(
        self,
        messages: list[dict[str, str]],
        temperature: float,
    ) -> dict[str, Any]:
        url = self.settings.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.settings.model_name,
            "messages": messages,
            "temperature": temperature,
            "tools": [t.to_openai_function() for t in self.tools]
        }

        with httpx.Client(timeout=60.0) as client:
            response = client.post(url, headers=headers, json=payload)

        if response.status_code >= 400:
            preview = response.text[:300].replace("\n", " ")
            raise ValueError(
                f"HTTP {response.status_code} 调用失败，响应片段: {preview}"
            )

        content_type = (response.headers.get("content-type") or "").lower()
        if "json" not in content_type:
            preview = response.text[:300].replace("\n", " ")
            raise ValueError(
                "模型接口返回非 JSON 响应。"
                f"content-type={content_type}, 响应片段: {preview}"
            )

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            preview = response.text[:300].replace("\n", " ")
            raise ValueError(f"JSON 解析失败: {preview}") from exc

        if not isinstance(data, dict):
            raise ValueError(f"模型接口返回结构异常: {type(data)}")
        return data

    def _build_partial_response(self, final_msg: str) -> str:
        """将 trace 中的已有输出 + 最终消息拼成完整记录"""
        parts: list[str] = []
        for ev in self.trace:
            et = ev.get("event_type", "")
            data = ev.get("data", {})
            if et == "thought":
                parts.append(f"[思考] {data.get('content', '')}")
            elif et == "tool_call":
                parts.append(f"[工具调用] {data.get('tool_name', '')}")
            elif et == "observation":
                parts.append(f"[观察] {data.get('result_summary', '')[:200]}")
        parts.append(final_msg)
        return "\n".join(parts)

    def _extract_plan_steps(self, plan_text: str) -> list[str]:
        steps: list[str] = []
        for line in plan_text.splitlines():
            text = line.strip()
            if not text:
                continue
            if re.match(r"^\d+[\.、\)]\s*", text):
                text = re.sub(r"^\d+[\.、\)]\s*", "", text)
                steps.append(text)
        if not steps:
            steps = [line.strip() for line in plan_text.splitlines() if line.strip()]
        return steps or ["澄清需求", "查询信息", "形成行程", "收敛输出"]

    def _render_plan_with_status(self) -> str:
        lines = []
        for idx, step_text in enumerate(self.persistent_plan_steps, start=1):
            status = self.persistent_plan_status.get(idx, "待处理")
            lines.append(f"{idx}. [{status}] {step_text}")
        return "\n".join(lines)

    def _apply_plan_status_update(self, plan_update: str) -> None:
        # 只解析状态标记，不接受重写计划文本。
        # 支持格式示例: "1:已完成;2:进行中"
        pairs = re.split(r"[;\n]+", plan_update)
        for pair in pairs:
            item = pair.strip()
            if not item:
                continue
            match = re.match(r"^(\d+)\s*[:：]\s*(已完成|进行中|待处理)$", item)
            if not match:
                continue
            idx = int(match.group(1))
            status = match.group(2)
            if 1 <= idx <= len(self.persistent_plan_steps):
                self.persistent_plan_status[idx] = status

    def _summarize_turn_important_info(self, user_input: str, final_response: str) -> str:
        tool_calls: list[str] = []
        observations: list[str] = []
        for ev in self.trace:
            if ev.get("event_type") == "tool_call":
                data = ev.get("data", {})
                tool_calls.append(str(data.get("tool_name", "")))
            elif ev.get("event_type") == "observation":
                data = ev.get("data", {})
                observations.append(str(data.get("result_summary", ""))[:80])
        tool_part = f"工具调用={tool_calls}" if tool_calls else "工具调用=[]"
        obs_part = f"观察摘要={observations[:3]}" if observations else "观察摘要=[]"
        return f"用户输入={user_input}; {tool_part}; {obs_part}; 阶段输出={final_response[:120]}"

    def _extract_and_store_preferences(self, user_input: str, final_response: str) -> None:
        """提炼本轮可跨对话复用的用户偏好/约束，去重后写入共享知识库。"""
        system_prompt = (
            "你是信息抽取助手。请从下面的对话信息中，提炼出【可跨不同行程复用的用户长期偏好或硬约束】，"
            "例如预算上限、出行风格（如不爱爬山/喜欢自然风光）、忌口、同行人构成、交通偏好等。\n"
            "只提炼明确、稳定、与具体某次目的地无关的偏好；忽略一次性的临时信息和具体行程细节。\n"
            "请仅输出 JSON：{\"preferences\": [\"...\", \"...\"]}，没有可提炼的则返回 {\"preferences\": []}。"
        )
        user_prompt = {
            "user_input": user_input,
            "core_objective": self.persistent_core_objective[-2000:],
            "final_response": final_response[:1500],
        }
        try:
            completion = self._request_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                ],
                temperature=0.1,
            )
            content = _extract_model_content(completion) or "{}"
            data = _safe_json_loads(content)
        except Exception:
            return

        preferences = data.get("preferences", []) if isinstance(data, dict) else []
        if not isinstance(preferences, list):
            return
        source_id = (
            self.conversation_manager.get_active_id()
            if self.conversation_manager
            else None
        )
        for pref in preferences:
            text = str(pref).strip()
            if text:
                self.knowledge_base.add(
                    content=text,
                    tags=["preference"],
                    source_conversation_id=source_id,
                )

