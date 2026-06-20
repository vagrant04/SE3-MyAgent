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
from knowledge_base import KnowledgeBase
from memory import LongTermMemory, ShortTermMemory, WorkingMemory
from multi_agent import ExecutionMode, PlannerAgent, ReviewerAgent, ToolAgent
from skill_registry import SkillRegistry
from tool_registry import get_tool_registry
from tools import get_all_tools, get_builtin_tool_names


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
        # 从持久化注册表恢复"禁用"名单（过滤掉非内置的脏数据），未禁用的全部启用
        disabled = get_tool_registry().get_disabled_builtin(valid_names=get_builtin_tool_names())
        self.enabled_tools: set[str] = {t.name for t in self.tools if t.name not in disabled}
        self.short_memory = ShortTermMemory(window_size=20, _settings=settings)
        self.long_memory = LongTermMemory(settings.long_term_memory_file)
        self.working_memory = WorkingMemory()
        # RAG知识库（外部知识检索+动态更新）
        self.rag_kb = KnowledgeBase(settings.knowledge_base_file)
        # 跨对话共享知识库（用户偏好沉淀）
        self.knowledge_base = knowledge_base or SharedKnowledgeBase()
        self.conversation_manager = conversation_manager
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
        # Multi-Agent 子Agent
        self.planner_agent = PlannerAgent(settings)
        self.tool_agent = ToolAgent(settings)
        self.reviewer_agent = ReviewerAgent(settings)
        # Composite Skill 系统（组合式专业技能包）
        self.skill_registry = SkillRegistry()
        self.skill_registry.load_all()
        # 执行模式
        self.execution_mode: str = ExecutionMode.HYBRID

    def get_status(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "last_session_id": self.last_session_id,
            "trace_events": len(self.trace),
            "turn_index": self.turn_index,
            "has_plan": bool(self.persistent_plan_steps),
            "execution_mode": self.execution_mode,
            "knowledge_base": self.rag_kb.stats(),
        }

    def reload_tools(self) -> list[str]:
        """
        重新加载所有工具（包括用户上传的动态技能 + 组合式Skill工具），
        刷新 enabled_tools 集合时保留已持久化的禁用状态。返回当前工具名称列表。
        """
        self.tools = get_all_tools()
        # 合并激活 Skill 提供的自定义工具（去重）
        skill_tools = self.skill_registry.get_active_tools()
        existing_names = {t.name for t in self.tools}
        for st in skill_tools:
            if st.name not in existing_names:
                self.tools.append(st)
                existing_names.add(st.name)
        # 应用持久化的禁用状态
        disabled = get_tool_registry().get_disabled_builtin(valid_names=get_builtin_tool_names())
        self.enabled_tools = {t.name for t in self.tools if t.name not in disabled}
        return [t.name for t in self.tools]

    def run(self, user_input: str) -> AgentResult:
        session_id = str(uuid.uuid4())
        self.last_session_id = session_id
        self.trace = []
        self.turn_index += 1
        self.status = "planning" if not self.persistent_plan_steps else "executing"

        # 不再检索长期记忆，避免被过往记录误导
        # 改为：检索与当前输入相关的长期记忆，注入上下文
        long_mem_context = self.long_memory.render_for_context(user_input, top_k=3, max_chars=500)

        # ====== Skill系统：扫描用户输入，自动激活匹配的技能包 ======
        activated_skills = self.skill_registry.activate_by_triggers(user_input)
        if activated_skills:
            self._emit(
                session_id,
                "thought",
                {"content": f"[Skill激活] 已自动激活技能: {', '.join(activated_skills)}"},
            )

        # ====== 跨对话知识共享：全量注入已沉淀的用户偏好/约束 ======
        # 库容量由后台压缩任务维持在较小规模（默认 <= 10 条），故无需做相关性筛选；
        # 实测发现按 query 做相关性检索几乎总是 miss（参见 knowledge.py 设计说明）。
        self.shared_knowledge = [
            str(item.get("content", ""))
            for item in self.knowledge_base.list_all()
            if str(item.get("content", "")).strip()
        ]
        if self.shared_knowledge:
            self._emit(
                session_id,
                "thought",
                {"content": "[跨对话知识] 已注入全部用户偏好:\n- " + "\n- ".join(self.shared_knowledge)},
            )

        # ====== 跨轮持久核心目标（只增不减） ======
        if not self.persistent_core_objective:
            self.persistent_core_objective = f"初始需求: {user_input}"
        else:
            self.persistent_core_objective += f"\n新一轮用户输入: {user_input}"

        self._emit(session_id, "thought", {"content": f"收到目标：{user_input}"})
        self.short_memory.add("user_input", user_input)

        # ====== RAG: 检索外部知识库 ======
        rag_results = self.rag_kb.search(query=user_input, top_k=5)
        rag_context = ""
        if rag_results:
            rag_parts = []
            for r in rag_results:
                rag_parts.append(
                    f"[来源: {r['source']} | 分类: {r['category']} | 相关度: {r['score']}]\n{r['content']}"
                )
            rag_context = "\n\n".join(rag_parts)
            self._emit(
                session_id,
                "thought",
                {"content": f"[RAG检索] 从知识库检索到 {len(rag_results)} 条相关知识，来源: {', '.join(r['source'] for r in rag_results)}"},
            )
        else:
            self._emit(session_id, "thought", {"content": "[RAG检索] 知识库中未检索到相关知识"})

        # ====== 执行模式选择 ======
        self.execution_mode = ExecutionMode.select_mode(user_input)
        self._emit(
            session_id,
            "thought",
            {"content": f"[执行模式] 当前模式: {self.execution_mode} (workflow=固定流程, autonomous=自治循环, hybrid=混合)"},
        )

        # ====== Multi-Agent: PlannerAgent 分析需求 ======
        if self.execution_mode in (ExecutionMode.WORKFLOW, ExecutionMode.HYBRID):
            self._emit(session_id, "thought", {"content": "[PlannerAgent] 正在分析需求并分配任务..."})
            # 传入历史上下文，让Planner知道之前已经做了什么
            history_context = ""
            if self.all_turn_records:
                prev_summaries = []
                for t in self.all_turn_records:
                    prev_summaries.append(f"第{t.get('turn', '?')}轮 用户: {t.get('user_input', '')} → 回答: {t.get('final_response', '')[:200]}")
                history_context = "之前对话摘要:\n" + "\n".join(prev_summaries)
            planner_result = self.planner_agent.analyze_and_plan(
                user_input, rag_context, history_context,
                allowed_tool_names=self.enabled_tools,
            )
            if planner_result.get("plan_steps"):
                self._emit(
                    session_id,
                    "thought",
                    {"content": f"[PlannerAgent] 任务分析完成，建议模式: {planner_result.get('execution_mode', self.execution_mode)}"},
                )
                # 如果Planner建议的模式更优，采纳
                suggested_mode = planner_result.get("execution_mode", "")
                if suggested_mode in (ExecutionMode.WORKFLOW, ExecutionMode.AUTONOMOUS, ExecutionMode.HYBRID):
                    self.execution_mode = suggested_mode

        # ====== 根据执行模式分发 ======
        if self.execution_mode == ExecutionMode.WORKFLOW:
            result = self._run_workflow(session_id, user_input, rag_context, planner_result if self.execution_mode in (ExecutionMode.WORKFLOW, ExecutionMode.HYBRID) else {}, long_mem_context)
        elif self.execution_mode == ExecutionMode.AUTONOMOUS:
            result = self._run_autonomous(session_id, user_input, rag_context, long_mem_context)
        else:  # HYBRID
            result = self._run_hybrid(session_id, user_input, rag_context, planner_result if self.execution_mode in (ExecutionMode.WORKFLOW, ExecutionMode.HYBRID) else {}, long_mem_context)

        return result

    # ── Workflow模式: 固定流程 Plan → Tool → Review → Output ──────────────

    def _run_workflow(
        self,
        session_id: str,
        user_input: str,
        rag_context: str,
        planner_result: dict[str, Any],
        long_mem_context: str = "",
    ) -> AgentResult:
        """Workflow模式：按固定流程执行，适合简单查询"""
        self._emit(session_id, "thought", {"content": "[Workflow模式] 开始固定流程执行"})

        # Step 1: Plan（使用PlannerAgent结果或生成新计划）
        if not self.persistent_plan_steps:
            self._emit(session_id, "thought", {"content": "[Workflow-Plan] 正在生成计划..."})
            initial_plan = self._generate_initial_plan(user_input, [])
            self.persistent_plan_steps = self._extract_plan_steps(initial_plan)
            self.persistent_plan_status = {idx: "待处理" for idx in range(1, len(self.persistent_plan_steps) + 1)}
            self._emit(session_id, "thought", {"content": f"[Workflow-Plan] 计划已生成:\n{self._render_plan_with_status()}"})
        high_level_plan = self._render_plan_with_status()
        self.short_memory.add("plan", high_level_plan)

        # Step 2: Tool（按计划步骤依次调用工具）
        collected_info: list[dict[str, Any]] = []

        # 继承上一轮的工具查询结果，避免"继续"时丢失上下文
        for prev_turn in self.all_turn_records:
            for ev in prev_turn.get("trace", []):
                if ev.get("event_type") == "observation":
                    collected_info.append({
                        "tool": ev["data"].get("tool_name", ""),
                        "result": ev["data"].get("result_summary", ""),
                        "from_previous_turn": True,
                    })

        plan_steps_from_planner = planner_result.get("plan_steps", [])

        if plan_steps_from_planner:
            # 只允许选用"已启用"的工具，禁用工具不参与Workflow分配
            real_tool_names = {t.name for t in self.tools if t.name in self.enabled_tools}
            # 使用PlannerAgent分配的任务
            for ps in plan_steps_from_planner:
                if ps.get("agent") == "tool_agent" and ps.get("tools_needed"):
                    # 过滤掉不存在或已禁用的工具名
                    valid_tools = [tn for tn in ps["tools_needed"] if tn in real_tool_names]
                    if not valid_tools:
                        # Planner给了错误工具名，尝试模糊匹配（仍限定在启用工具内）
                        for tn in ps["tools_needed"]:
                            for real_t in self.tools:
                                if real_t.name not in self.enabled_tools:
                                    continue
                                if tn in real_t.name or real_t.name in tn:
                                    valid_tools.append(real_t.name)
                                    break
                    for tool_name in valid_tools:
                        self._emit(session_id, "thought", {"content": f"[Workflow-Tool] 执行任务: {ps.get('task', '')}，工具: {tool_name}"})
                        tool_decision = self.tool_agent.decide_tool_call(
                            task=ps.get("task", ""),
                            available_tools=[{"name": t.name, "description": t.description, "parameters": t.parameters} for t in self.tools if t.name == tool_name],
                            context=rag_context,
                        )
                        # 防御：确保tool_decision是dict
                        if not isinstance(tool_decision, dict):
                            tool_decision = {}
                        if tool_decision.get("tool_name"):
                            tool_result = self.tool_agent.execute_tool(
                                tool_decision["tool_name"],
                                tool_decision.get("arguments", {}),
                                allowed_tool_names=self.enabled_tools,
                            )
                            result_summary = json.dumps(tool_result, ensure_ascii=False)
                            self._emit(session_id, "tool_call", {"tool_name": tool_decision["tool_name"], "params": tool_decision.get("arguments", {})})
                            self._emit(session_id, "observation", {"tool_name": tool_decision["tool_name"], "result_summary": result_summary})
                            collected_info.append({"tool": tool_decision["tool_name"], "result": result_summary})
                            # RAG动态更新
                            try:
                                self.rag_kb.add_entry(
                                    content=f"工具{tool_decision['tool_name']}查询结果: {result_summary[:500]}",
                                    source=f"工具:{tool_decision['tool_name']}",
                                    category="工具结果",
                                    tags=[tool_decision["tool_name"], "动态知识"],
                                )
                            except Exception:
                                pass
        else:
            # 无Planner分配，走ReAct循环但限制步数
            final_response = self._react_loop(session_id, user_input, high_level_plan, rag_context, max_steps=6, long_mem_context=long_mem_context)
            if final_response:
                return self._finalize_run(session_id, user_input, final_response)

        # Step 3: 生成草稿回答
        draft_response = self._generate_draft_response(user_input, high_level_plan, collected_info, rag_context)
        self._emit(session_id, "thought", {"content": f"[Workflow-Draft] 草稿已生成"})

        # Step 4: Review（ReviewerAgent审核）
        self._emit(session_id, "thought", {"content": "[ReviewerAgent] 正在审核结果..."})
        conversation_history = self._build_conversation_history()
        review = self.reviewer_agent.review_result(user_input, high_level_plan, collected_info, draft_response, conversation_history)

        if review.get("review_result") == "needs_revision" and review.get("revised_response"):
            final_response = review["revised_response"]
            self._emit(session_id, "thought", {"content": f"[ReviewerAgent] 审核发现问题: {review.get('issues', [])}，已修正"})
        else:
            final_response = draft_response
            self._emit(session_id, "thought", {"content": "[ReviewerAgent] 审核通过"})

        self.status = "finished"
        self._emit(session_id, "final", {"final_response": final_response, "plan": self._render_plan_with_status()})
        self.long_memory.add(content=f"用户需求: {user_input}\n最终答复: {final_response}", tags=["travel", "final"])

        return self._finalize_run(session_id, user_input, final_response)

    # ── Autonomous模式: 原有ReAct自治循环 ──────────────────────────────────

    def _run_autonomous(
        self,
        session_id: str,
        user_input: str,
        rag_context: str,
        long_mem_context: str = "",
    ) -> AgentResult:
        """Autonomous模式：纯ReAct自治循环，适合开放探索"""
        self._emit(session_id, "thought", {"content": "[Autonomous模式] 开始自治循环"})

        if not self.persistent_plan_steps:
            self._emit(session_id, "thought", {"content": "[Plan阶段] 正在生成初始宏观计划..."})
            initial_plan = self._generate_initial_plan(user_input, [])
            self.persistent_plan_steps = self._extract_plan_steps(initial_plan)
            self.persistent_plan_status = {idx: "待处理" for idx in range(1, len(self.persistent_plan_steps) + 1)}
            self._emit(session_id, "thought", {"content": f"[Plan阶段] 初始计划已生成:\n{self._render_plan_with_status()}"})
        else:
            self._emit(session_id, "thought", {"content": "[Plan阶段] 已存在历史计划，跳过重新制定。"})

        high_level_plan = self._render_plan_with_status()
        self.short_memory.add("plan", high_level_plan)

        final_response = self._react_loop(session_id, user_input, high_level_plan, rag_context, long_mem_context=long_mem_context)

        if not final_response:
            final_response = "达到最大步数，已停止。你可以继续补充偏好，我会基于当前记忆继续规划。"
            self.status = "finished"
            self._emit(session_id, "final", {"final_response": final_response, "plan": self._render_plan_with_status()})

        return self._finalize_run(session_id, user_input, final_response)

    # ── Hybrid模式: Workflow框架 + 关键节点自治 ────────────────────────────

    def _run_hybrid(
        self,
        session_id: str,
        user_input: str,
        rag_context: str,
        planner_result: dict[str, Any],
        long_mem_context: str = "",
    ) -> AgentResult:
        """Hybrid模式：先Workflow确定框架，关键节点用自治循环深入"""
        self._emit(session_id, "thought", {"content": "[Hybrid模式] 开始混合执行"})

        # Phase 1: Plan（PlannerAgent + 原有计划生成）
        if not self.persistent_plan_steps:
            self._emit(session_id, "thought", {"content": "[Hybrid-Plan] 正在生成计划..."})
            initial_plan = self._generate_initial_plan(user_input, [])
            self.persistent_plan_steps = self._extract_plan_steps(initial_plan)
            self.persistent_plan_status = {idx: "待处理" for idx in range(1, len(self.persistent_plan_steps) + 1)}
            self._emit(session_id, "thought", {"content": f"[Hybrid-Plan] 计划已生成:\n{self._render_plan_with_status()}"})
        high_level_plan = self._render_plan_with_status()
        self.short_memory.add("plan", high_level_plan)

        # Phase 2: Execute（ReAct自治循环，但受Planner任务引导）
        final_response = self._react_loop(session_id, user_input, high_level_plan, rag_context, long_mem_context=long_mem_context)

        # Phase 3: Review（ReviewerAgent审核）
        if final_response:
            self._emit(session_id, "thought", {"content": "[ReviewerAgent] 正在审核最终结果..."})
            collected_info = [
                {"tool": ev["data"].get("tool_name", ""), "result": ev["data"].get("result_summary", "")}
                for ev in self.trace if ev.get("event_type") == "observation"
            ]
            review = self.reviewer_agent.review_result(user_input, high_level_plan, collected_info, final_response, self._build_conversation_history())
            if review.get("review_result") == "needs_revision" and review.get("revised_response"):
                self._emit(session_id, "thought", {"content": f"[ReviewerAgent] 审核发现问题: {review.get('issues', [])}，已修正"})
                final_response = review["revised_response"]
            else:
                self._emit(session_id, "thought", {"content": "[ReviewerAgent] 审核通过"})

        if not final_response:
            final_response = "达到最大步数，已停止。你可以继续补充偏好，我会基于当前记忆继续规划。"

        self.status = "finished"
        self._emit(session_id, "final", {"final_response": final_response, "plan": self._render_plan_with_status()})
        self.long_memory.add(content=f"用户需求: {user_input}\n最终答复: {final_response}", tags=["travel", "final"])

        return self._finalize_run(session_id, user_input, final_response)

    # ── ReAct循环（被三种模式复用） ─────────────────────────────────────────

    def _react_loop(
        self,
        session_id: str,
        user_input: str,
        high_level_plan: str,
        rag_context: str,
        max_steps: int | None = None,
        long_mem_context: str = "",
    ) -> str:
        """ReAct自治循环，返回final_response或空字符串"""
        steps = max_steps or self.settings.max_steps
        final_response = ""

        for step in range(1, steps + 1):
            self.status = "executing"
            steps_remaining = steps - step
            convergence_hint = ""
            if steps_remaining <= 2:
                convergence_hint = f"剩余步数仅 {steps_remaining}，请优先输出阶段性收敛结果。"
                self._emit(session_id, "thought", {"content": f"[系统提醒] {convergence_hint}"})

            try:
                decision = self._decide_next_action(
                    user_input=user_input,
                    step=step,
                    high_level_plan=high_level_plan,
                    core_objective=self.working_memory.render(),
                    steps_remaining=steps_remaining,
                    convergence_hint=convergence_hint,
                    rag_context=rag_context,
                    long_mem_context=long_mem_context,
                )
            except Exception as exc:
                self.status = "finished"
                err_msg = f"模型调用失败：{exc}\n请检查 .env 中 BASE_URL 是否是 OpenAI 兼容 API 地址（不是网页地址），并确认 API_KEY 与 MODEL_NAME 可用。"
                self._emit(session_id, "error", {"message": err_msg})
                final_response = "因模型接口配置异常，当前会话已停止。请修正 .env 后重试。"
                self._emit(session_id, "final", {"final_response": final_response, "plan": high_level_plan})
                if self.conversation_manager:
                    self.conversation_manager.write_record(
                        self.conversation_manager.get_active_id() or "",
                        {"role": "agent", "content": self._build_partial_response(final_response), "session_id": session_id, "status": "error"},
                    )
                self._save_eval_record(session_id, user_input, final_response, self.trace)
                return final_response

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
                    # 将重要信息写入工作记忆
                    self.working_memory.add_fact(objective_update)
                    self.short_memory.add("objective", f"追加信息: {objective_update}")

                action = decision.get("action")
                if not isinstance(action, dict):
                    action = {}
                action_type = str(action.get("type", "reflect")).strip()

                if action_type == "tool_call":
                    tool_name = str(action.get("tool_name", "")).strip()
                    arguments = action.get("arguments", {}) or {}
                    tool_event = {"tool_name": tool_name, "params": arguments, "source_spec": "e:/se3/iteration2/agent工具调用需求文档.md"}
                    self._emit(session_id, "tool_call", tool_event)
                    self.short_memory.add("tool_call", json.dumps(tool_event, ensure_ascii=False))

                    target_tool = next((t for t in self.tools if t.name == tool_name), None)
                    if target_tool is None:
                        result_summary = f"未找到名为 {tool_name} 的工具"
                    elif tool_name not in self.enabled_tools:
                        # 已禁用：拒绝执行，回写一条 observation 让模型知道
                        result_summary = (
                            f"工具 {tool_name} 已被用户禁用，无法调用。"
                            f"请改用其他启用的工具或直接基于已有信息回答。"
                        )
                    else:
                        try:
                            tool_result = target_tool.execute(**arguments)
                            result_summary = json.dumps(tool_result, ensure_ascii=False)
                        except Exception as e:
                            result_summary = f"工具执行异常: {e}"

                    observation = {"tool_name": tool_name, "result_summary": result_summary}
                    self._emit(session_id, "observation", observation)
                    self.short_memory.add("observation", observation["result_summary"])

                    # RAG动态更新
                    try:
                        self.rag_kb.add_entry(
                            content=f"工具{tool_name}查询结果: {result_summary[:500]}",
                            source=f"工具:{tool_name}",
                            category="工具结果",
                            tags=[tool_name, "动态知识"],
                        )
                    except Exception:
                        pass
                    continue

                if action_type == "final_answer":
                    final_response = str(action.get("final_answer", "")).strip()
                    if not final_response:
                        final_response = "已完成当前轮规划。"
                    self.status = "finished"
                    self._emit(session_id, "final", {"final_response": final_response, "plan": self._render_plan_with_status()})
                    self.long_memory.add(content=f"用户需求: {user_input}\n最终答复: {final_response}", tags=["travel", "final"])
                    if self.conversation_manager:
                        self.conversation_manager.write_record(
                            self.conversation_manager.get_active_id() or "",
                            {"role": "agent", "content": final_response, "session_id": session_id, "status": "final"},
                        )
                    return final_response

                if action_type == "converge":
                    summary = str(action.get("summary", "")).strip()
                    if not summary:
                        summary = "已进行阶段性收敛，可继续补充约束进入下一轮规划。"
                    final_response = summary
                    self.status = "finished"
                    self._emit(session_id, "final", {"final_response": final_response, "plan": self._render_plan_with_status(), "stage": "intermediate"})
                    self.long_memory.add(content=f"用户需求: {user_input}\n阶段性收敛: {final_response}", tags=["travel", "intermediate"])
                    if self.conversation_manager:
                        self.conversation_manager.write_record(
                            self.conversation_manager.get_active_id() or "",
                            {"role": "agent", "content": final_response, "session_id": session_id, "status": "converge"},
                        )
                    return final_response

                self.short_memory.add("reflect", "继续下一步决策")
            except Exception as exc:
                self.status = "finished"
                final_response = f"执行异常: {exc}"
                self._emit(session_id, "error", {"message": final_response})
                self._emit(session_id, "final", {"final_response": final_response, "plan": high_level_plan})
                if self.conversation_manager:
                    self.conversation_manager.write_record(
                        self.conversation_manager.get_active_id() or "",
                        {"role": "agent", "content": self._build_partial_response(final_response), "session_id": session_id, "status": "error"},
                    )
                self._save_eval_record(session_id, user_input, final_response, self.trace)
                return final_response

        # 步数耗尽，保存记录后返回空字符串（由调用方处理）
        self._save_eval_record(session_id, user_input, "", self.trace)
        return ""  # 步数耗尽

    # ── 辅助方法 ────────────────────────────────────────────────────────────

    def _build_conversation_history(self) -> str:
        """构建对话历史摘要，供ReviewerAgent等使用"""
        parts = []
        working_mem = self.working_memory.render()
        if working_mem:
            parts.append(working_mem)
        for t in self.all_turn_records:
            parts.append(f"第{t.get('turn', '?')}轮 用户: {t.get('user_input', '')} → 回答: {t.get('final_response', '')[:300]}")
        return "\n".join(parts) if parts else ""

    def _generate_draft_response(
        self,
        user_input: str,
        plan: str,
        collected_info: list[dict[str, Any]],
        rag_context: str,
    ) -> str:
        """根据收集的信息生成草稿回答"""
        system_prompt = (
            "你是旅行规划师。根据用户需求、工作计划和收集到的信息，生成完整的旅行规划回答。\n"
            "要求：\n"
            "1. 必须标注信息来源出处，格式：[来源: xxx]\n"
            "2. 行程安排要具体到每天\n"
            "3. 预算要详细列出各项费用\n"
            "4. 如果用户说'继续'，必须基于已有信息继续规划，不要重新提问\n"
        )
        user_prompt = {
            "user_input": user_input,
            "plan": plan,
            "collected_info": collected_info,
            "rag_context": rag_context,
            "core_objective": self.working_memory.render(),
            "all_turn_records_summary": [
                {"turn": t.get("turn"), "user_input": t.get("user_input"), "final_response": t.get("final_response", "")[:200]}
                for t in self.all_turn_records
            ],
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
            return content.strip() if content else "无法生成规划，请补充更多信息。"
        except Exception as e:
            return f"生成回答失败: {e}"

    def _finalize_run(
        self,
        session_id: str,
        user_input: str,
        final_response: str,
    ) -> AgentResult:
        """统一的运行结束处理：记录trace、更新记忆、保存评估记录"""
        important = self._summarize_turn_important_info(user_input=user_input, final_response=final_response)
        self.working_memory.add_fact(f"第{self.turn_index}轮: {important}")

        # ====== 跨对话知识共享：提炼本轮可复用的用户偏好/约束并沉淀 ======
        self._extract_and_store_preferences(user_input=user_input, final_response=final_response)

        # ====== 运行结束后保存 trace 到 eval_records.jsonl ======
        self._save_eval_record(session_id, user_input, final_response, self.trace)
        self.all_turn_records.append({
            "turn": self.turn_index,
            "session_id": session_id,
            "user_input": user_input,
            "trace": self.trace,
            "final_response": final_response,
        })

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
            "示例步骤：\n"
            "- 澄清用户的具体出行天数和预算需求\n"
            "- 查询目标城市的必去景点和最新天气\n"
            "- 估算交通和住宿成本\n"
            "- 拟定每日的具体行程安排并汇总输出\n\n"
            "【输出格式硬约束】\n"
            "只输出 JSON，不要 markdown，不要表情，不要任何解释或额外文字。\n"
            "Schema: {\"steps\": [\"步骤1的简短描述\", \"步骤2的简短描述\", ...]}\n"
            "每个 step 必须是单行短句（不超过 40 字），不要使用编号前缀，不要使用列表符号。\n"
            "如果用户输入不是规划请求（例如只是设置偏好、打招呼、闲聊），返回 {\"steps\": []}。"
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
        rag_context: str = "",
        long_mem_context: str = "",
    ) -> dict[str, Any]:
        # 短期记忆做滑动窗口截断，避免线性增长 + 帮助前缀缓存
        recent_short = self.short_memory.recent(limit=20)
        tool_docs = [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in self.tools if t.name in self.enabled_tools
        ]

        # 输出 schema 是会话内稳定的常量，提到 system_prompt 里以最大化前缀缓存命中
        output_schema = {
            "thought": "string",
            "plan_update": "string, 仅允许写状态标记，例如: 1:已完成;2:进行中",
            "objective_update": "string, 强制总结本轮获得的重要信息/新约束，以累加到核心上下文中",
            "action": {
                "type": "tool_call | final_answer | converge | reflect",
                "tool_name": "string, when type=tool_call",
                "arguments": "object, when type=tool_call",
                "final_answer": "string, when type=final_answer (必须标注知识来源出处)",
                "summary": "string, when type=converge (必须标注知识来源出处)",
            },
        }

        # ── system prompt: 全部为会话内稳定内容，最大化 LLM 服务端前缀缓存命中 ──
        # 命中前缀缓存可让 token 成本降到约 1/10、首 token 延迟降 50%+。
        # 关键约束：本段任何字段都不要塞 step/steps_remaining 等每步变化的值。
        system_prompt = (
            "你是一个自治旅行规划 Agent，不是固定 workflow。\n"
            "你必须每一轮自主选择下一步行动：反思、调用工具、或输出最终答案。\n"
            "你有三层记忆：\n"
            "- 短期记忆（recent_short）：当前会话的即时事件\n"
            "- 工作记忆（working_memory）：跨轮持久的关键信息（核心目标、已确认约束、已确认事实、待确认问题）\n"
            "- 长期记忆（long_term_memory）：历史对话记录\n"
            "请在决策中利用它们。\n"
            "【执行规则】：禁止重新制定计划。你只能在 plan_update 字段里给既有步骤增加状态标记（已完成/进行中）。\n"
            "【工作记忆更新】：你必须在 objective_update 字段中提炼本轮的重要信息/约束，系统会更新到工作记忆中。\n"
            "当信息暂不完整但已可交付阶段结果时，请使用 converge 动作主动收敛。\n"
            "当剩余步数很少时，优先收敛而不是继续发散探索。\n"
            "【RAG知识增强】：如果下方提供了【检索到的外部知识】，你必须在回答中引用并标注出处来源。格式：在相关内容后标注 [来源: xxx]。\n"
            "请仅输出 JSON，不要 markdown，不要多余文字。\n\n"
            "【可用工具列表】\n"
            f"{json.dumps(tool_docs, ensure_ascii=False, indent=2)}\n\n"
            "【输出格式 (output_schema)】\n"
            f"{json.dumps(output_schema, ensure_ascii=False, indent=2)}"
        )

        # ====== 注入激活 Skill 的系统提示片段 ======
        skill_system_prompts = self.skill_registry.render_active_system_prompts()
        if skill_system_prompts:
            system_prompt += "\n\n" + skill_system_prompts

        # 渲染工作记忆
        working_mem_text = self.working_memory.render()

        context_prompt = (
            "=========================================\n"
            "【工作记忆（跨轮持久，绝对不能偏离）】\n"
            f"{working_mem_text}\n"
            "=========================================\n"
            "【跨对话已知用户偏好（供参考，非本轮硬约束；与本次需求冲突时以本次为准）】\n"
            f"{json.dumps(self.shared_knowledge, ensure_ascii=False)}\n"
            "=========================================\n"
            "【当前的工作计划（只允许标注状态，禁止修改原始内容）】\n"
            f"{high_level_plan}\n"
            "=========================================\n"
        )

        # 注入长期记忆
        if long_mem_context:
            context_prompt += (
                "【长期记忆（历史相关记录）】\n"
                f"{long_mem_context}\n"
                "=========================================\n"
            )

        # 注入 RAG 检索结果
        if rag_context:
            context_prompt += (
                "【检索到的外部知识（必须标注出处）】\n"
                f"{rag_context}\n"
                "=========================================\n"
            )

        # ====== 注入激活 Skill 的领域知识和工具偏好 ======
        skill_knowledge = self.skill_registry.render_active_knowledge()
        if skill_knowledge:
            context_prompt += (
                "【激活技能的知识注入】\n"
                f"{skill_knowledge}\n"
                "=========================================\n"
            )

        # user 消息：只含真正每步变化的动态字段；
        # available_tools / output_schema 已上移到 system_prompt 以利前缀缓存。
        user_prompt = {
            "step": step,
            "steps_remaining": steps_remaining,
            "convergence_hint": convergence_hint,
            "goal": user_input,
            "recent_short": recent_short,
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
            # ── 重试机制：把错误输出回传给模型，要求重新格式化为JSON ──
            retry_messages = [
                {"role": "system", "content": system_prompt},
                {"role": "system", "content": context_prompt},
                {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                {"role": "assistant", "content": content},
                {"role": "user", "content": (
                    "你上一次的输出不是合法JSON。请将你上面的想法重新格式化为严格的JSON，"
                    "必须遵循output_schema。只输出JSON，不要任何其他文字。"
                )},
            ]
            try:
                retry_completion = self._request_chat_completion(
                    messages=retry_messages,
                    temperature=0.0,
                )
                retry_content = _extract_model_content(retry_completion) or "{}"
                retry_result = _safe_json_loads(retry_content)
                if isinstance(retry_result, dict) and retry_result.get("action"):
                    return retry_result
            except Exception:
                pass

            # ── 重试也失败，尝试从原始输出中提取意图 ──
            import re
            tool_call_match = re.search(r'"tool_name"\s*:\s*"(\w+)"', content)
            if tool_call_match:
                tool_name = tool_call_match.group(1)
                args_match = re.search(r'"arguments"\s*:\s*(\{[^}]*\})', content)
                arguments = {}
                if args_match:
                    try:
                        arguments = json.loads(args_match.group(1))
                    except json.JSONDecodeError:
                        pass
                return {
                    "thought": f"从非标准输出中提取到工具调用: {tool_name}",
                    "action": {"type": "tool_call", "tool_name": tool_name, "arguments": arguments},
                }

            # 检测是否包含规划内容，直接作为final_answer
            if any(kw in content for kw in ["行程", "推荐", "建议", "天", "预算", "景点"]):
                clean_content = re.sub(r'```[\s\S]*?```', '', content).strip()
                if len(clean_content) > 50:
                    return {
                        "thought": "模型输出了非JSON但包含规划内容，提取为final_answer",
                        "action": {"type": "final_answer", "final_answer": clean_content[:2000]},
                    }

            # 如果步数剩余<=3，基于已有信息强制收敛
            if steps_remaining <= 3:
                # 用core_objective中的信息生成有意义的收敛
                summary = "基于当前已收集的信息进行阶段性总结。"
                if core_objective:
                    summary = f"基于当前信息进行阶段性总结。用户核心需求: {core_objective[:300]}"
                return {
                    "thought": f"模型输出不是合法JSON且步数有限，强制收敛。",
                    "plan_update": high_level_plan,
                    "action": {"type": "converge", "summary": summary},
                }

            # 兜底：reflect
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
            # 只把启用的工具透传给 LLM，禁用工具不应出现在 function calling 协议中
            "tools": [t.to_openai_function() for t in self.tools if t.name in self.enabled_tools],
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
        """
        从 _generate_initial_plan 的返回中提取步骤列表。

        优先按 JSON {"steps": [...]} 解析（新版 prompt 的输出格式）；
        若 JSON 解析失败则回退到旧版"按编号开头切行"启发式（兼容旧路径）。
        过滤明显非步骤的噪声行（markdown 表格、分隔线、开场白等）。
        """
        text = (plan_text or "").strip()
        if not text:
            return ["澄清需求", "查询信息", "形成行程", "收敛输出"]

        # ── 路径 1: JSON 解析（首选）──────────────────────────────────────
        try:
            data = _safe_json_loads(text)
            if isinstance(data, dict):
                raw_steps = data.get("steps", [])
                if isinstance(raw_steps, list):
                    cleaned = [
                        re.sub(r"^\s*\d+[\.、\)]\s*", "", str(s).strip())
                        for s in raw_steps
                        if str(s).strip()
                    ]
                    cleaned = [c for c in cleaned if c]
                    if cleaned:
                        return cleaned
                    # steps 为空数组：表明 LLM 判断这不是规划请求
                    return []
        except (json.JSONDecodeError, ValueError):
            pass

        # ── 路径 2: 旧版编号列表回退（含噪声过滤）──────────────────────────
        # 跳过明显的 markdown / 自然语言噪声
        skip_patterns = (
            r"^[-=*_]{3,}$",        # 分隔线 ---、===、***
            r"^#+\s",               # markdown 标题
            r"^\|.*\|$",            # 表格行
            r"^>",                  # 引用块
            r"^```",                # 代码块围栏
        )
        skip_re = re.compile("|".join(skip_patterns))

        steps: list[str] = []
        for line in text.splitlines():
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if skip_re.match(line_stripped):
                continue
            # 必须以编号开头才认为是步骤
            if re.match(r"^\d+[\.、\)]\s*", line_stripped):
                content = re.sub(r"^\d+[\.、\)]\s*", "", line_stripped)
                # 步骤内容过短或仍是分隔线/markdown 则跳过
                if len(content) < 2:
                    continue
                if skip_re.match(content):
                    continue
                steps.append(content)

        if steps:
            return steps

        # ── 路径 3: 兜底默认计划 ─────────────────────────────────────────
        return ["澄清需求", "查询信息", "形成行程", "收敛输出"]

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

        # 写入后检查容量；如超阈值，后台异步触发压缩
        triggered = self.knowledge_base.maybe_trigger_compact_async(
            llm_caller=self._request_chat_completion,
        )
        if triggered:
            # 不阻塞主流程，只通过 trace 告知一下
            self._emit(
                self.last_session_id or "",
                "thought",
                {"content": "[共享知识] 已达压缩阈值，后台正在合并去重..."},
            )

