"""
Multi-Agent 协作框架

架构设计：
- PlannerAgent: 负责理解需求、制定计划、分配任务
- ToolAgent: 负责执行工具调用、收集信息
- ReviewerAgent: 负责审核结果、校验一致性、补充遗漏

混合推理模式：
- workflow模式: 按固定流程执行（Plan → Tool → Review → Output）
- autonomous模式: ReAct自治循环（原有模式）
- hybrid模式: 先workflow确定框架，关键节点用自治循环深入

执行模式选择策略：
- 简单查询（单城市、单需求）→ workflow模式
- 复杂规划（多城市、多约束）→ hybrid模式
- 开放探索（模糊需求）→ autonomous模式
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from config import Settings
from knowledge_base import KnowledgeBase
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


# ── 执行模式 ────────────────────────────────────────────────────────────────

class ExecutionMode:
    WORKFLOW = "workflow"       # 固定流程模式
    AUTONOMOUS = "autonomous"   # 自治循环模式
    HYBRID = "hybrid"          # 混合模式

    @staticmethod
    def select_mode(user_input: str) -> str:
        """根据用户输入自动选择执行模式"""
        complexity_indicators = [
            r"多[个城市]", r"几个城市", r"串联", r"路线规划",
            r"同时", r"对比", r"分别", r"以及",
        ]
        simple_indicators = [
            r"天气", r"多少钱", r"门票", r"怎么去", r"距离",
            r"汇率", r"开放时间",
        ]
        open_indicators = [
            r"推荐", r"建议", r"随便", r"都行", r"帮我安排",
        ]

        complexity_score = sum(1 for p in complexity_indicators if re.search(p, user_input))
        simple_score = sum(1 for p in simple_indicators if re.search(p, user_input))
        open_score = sum(1 for p in open_indicators if re.search(p, user_input))

        if complexity_score >= 2 or (complexity_score >= 1 and open_score >= 1):
            return ExecutionMode.HYBRID
        if simple_score >= 1 and complexity_score == 0:
            return ExecutionMode.WORKFLOW
        return ExecutionMode.HYBRID  # 默认使用混合模式


# ── 子Agent基类 ─────────────────────────────────────────────────────────────

class SubAgent:
    """子Agent基类，共享LLM调用能力"""

    def __init__(self, settings: Settings, role: str) -> None:
        self.settings = settings
        self.role = role

    def _request_chat_completion(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        url = self.settings.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
        }
        import httpx
        payload = {
            "model": self.settings.model_name,
            "messages": messages,
            "temperature": temperature,
        }
        with httpx.Client(timeout=60.0) as client:
            response = client.post(url, headers=headers, json=payload)
        if response.status_code >= 400:
            preview = response.text[:300].replace("\n", " ")
            raise ValueError(f"HTTP {response.status_code} 调用失败，响应片段: {preview}")
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            preview = response.text[:300].replace("\n", " ")
            raise ValueError(f"JSON 解析失败: {preview}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"模型接口返回结构异常: {type(data)}")
        return data


# ── PlannerAgent: 规划Agent ─────────────────────────────────────────────────

class PlannerAgent(SubAgent):
    """负责理解需求、制定计划、分配任务"""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, "planner")
        self.tools = get_all_tools()

    def analyze_and_plan(
        self,
        user_input: str,
        rag_context: str = "",
        history_context: str = "",
        allowed_tool_names: set[str] | None = None,
    ) -> dict[str, Any]:
        """分析用户需求，生成结构化任务分配

        allowed_tool_names: 若给定，则只展示这些已启用的工具给 Planner；None 表示全部
        """
        # 注入真实工具名和描述，防止LLM编造工具名
        visible_tools = [
            t for t in self.tools
            if allowed_tool_names is None or t.name in allowed_tool_names
        ]
        tool_list = "\n".join(
            f"- {t.name}: {t.description}" for t in visible_tools
        )
        system_prompt = (
            "你是旅行规划团队的 Planner。你的职责是：\n"
            "1. 分析用户需求，提取关键约束（目的地、天数、人数、预算、偏好等）\n"
            "2. 制定工作计划，将任务分配给专业Agent\n"
            "3. 确定执行模式\n\n"
            "可用Agent：\n"
            "- ToolAgent: 负责调用工具查询天气、景点、交通、预算等\n"
            "- ReviewerAgent: 负责审核行程合理性、检查遗漏\n\n"
            f"可用工具（tools_needed 必须使用以下真实工具名）：\n{tool_list}\n\n"
            "请输出JSON格式的计划。"
        )

        user_prompt = {
            "user_input": user_input,
            "rag_context": rag_context,
            "output_schema": {
                "constraints": {
                    "destinations": "list[str], 目的地列表",
                    "days": "int, 出行天数",
                    "people": "int, 出行人数",
                    "budget": "str, 预算描述",
                    "preferences": "list[str], 偏好列表",
                },
                "plan_steps": [
                    {
                        "step": "int, 步骤编号",
                        "agent": "str, 负责的Agent (planner/tool_agent/reviewer)",
                        "task": "str, 任务描述",
                        "tools_needed": "list[str], 需要调用的工具名",
                    }
                ],
                "execution_mode": "str, 建议的执行模式 (workflow/autonomous/hybrid)",
            },
        }
        if history_context:
            user_prompt["history_context"] = history_context

        try:
            completion = self._request_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                ],
                temperature=0.3,
            )
            content = _extract_model_content(completion)
            result = _safe_json_loads(content)
            # 防御：LLM可能返回list而非dict
            if isinstance(result, list):
                if result and isinstance(result[0], dict):
                    result = result[0]
                else:
                    result = {}
            return result if isinstance(result, dict) else {}
        except Exception as e:
            return {
                "constraints": {"destinations": [], "days": 0, "people": 1, "budget": "未知", "preferences": []},
                "plan_steps": [],
                "execution_mode": "hybrid",
                "error": str(e),
            }


# ── ToolAgent: 工具执行Agent ────────────────────────────────────────────────

class ToolAgent(SubAgent):
    """负责执行工具调用、收集信息"""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, "tool_agent")
        self.tools = get_all_tools()

    def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        allowed_tool_names: set[str] | None = None,
    ) -> dict[str, Any]:
        """执行指定工具

        allowed_tool_names: 若给定，禁用工具会被直接拒绝
        """
        if allowed_tool_names is not None and tool_name not in allowed_tool_names:
            return {
                "status": "error",
                "error": f"工具 {tool_name} 已被用户禁用，无法调用",
            }
        target_tool = next((t for t in self.tools if t.name == tool_name), None)
        if not target_tool:
            return {"status": "error", "error": f"未找到名为 {tool_name} 的工具"}
        try:
            return target_tool.execute(**arguments)
        except Exception as e:
            return {"status": "error", "error": f"工具执行异常: {e}"}

    def decide_tool_call(
        self,
        task: str,
        available_tools: list[dict],
        context: str = "",
    ) -> dict[str, Any]:
        """根据任务描述决定调用哪个工具及参数"""
        system_prompt = (
            "你是旅行规划团队的 ToolAgent，专门负责调用工具获取信息。\n"
            "根据任务描述，选择最合适的工具并构造参数。\n"
            "请仅输出JSON。"
        )
        user_prompt = {
            "task": task,
            "context": context,
            "available_tools": available_tools,
            "output_schema": {
                "thought": "string, 为什么选择这个工具",
                "tool_name": "string, 工具名称",
                "arguments": "object, 工具参数",
            },
        }
        try:
            completion = self._request_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                ],
                temperature=0.1,
            )
            content = _extract_model_content(completion)
            result = _safe_json_loads(content)
            # 防御：LLM可能返回list而非dict
            if isinstance(result, list):
                if result and isinstance(result[0], dict):
                    result = result[0]
                else:
                    result = {}
            return result if isinstance(result, dict) else {"thought": "解析异常", "tool_name": "", "arguments": {}}
        except Exception as e:
            return {"thought": f"决策失败: {e}", "tool_name": "", "arguments": {}}


# ── ReviewerAgent: 审核Agent ────────────────────────────────────────────────

class ReviewerAgent(SubAgent):
    """负责审核结果、校验一致性、补充遗漏"""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, "reviewer")

    def review_result(
        self,
        user_input: str,
        plan: str,
        collected_info: list[dict[str, Any]],
        draft_response: str,
        conversation_history: str = "",
    ) -> dict[str, Any]:
        """审核规划结果"""
        system_prompt = (
            "你是旅行规划团队的 Reviewer，负责审核最终输出。\n"
            "你的审核维度：\n"
            "1. 完整性：是否覆盖了用户所有需求（目的地、天数、预算等）\n"
            "2. 一致性：行程安排是否自洽（时间不冲突、预算不超支）\n"
            "3. 可行性：交通时间是否合理、景点是否开放\n"
            "4. 出处标注：是否标注了信息来源\n"
            "5. 上下文一致性：回答是否与之前的对话历史一致，不能丢失用户已提供的信息\n\n"
            "请输出JSON格式的审核结果。"
        )
        user_prompt = {
            "user_input": user_input,
            "plan": plan,
            "collected_info": collected_info,
            "draft_response": draft_response,
        }
        if conversation_history:
            user_prompt["conversation_history"] = conversation_history
        user_prompt["output_schema"] = {
            "review_result": "pass | needs_revision",
            "issues": "list[str], 发现的问题",
            "suggestions": "list[str], 改进建议",
            "missing_info": "list[str], 缺失的信息",
            "revised_response": "string, 修正后的回答（仅当needs_revision时）",
        }
        try:
            completion = self._request_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_prompt, ensure_ascii=False)},
                ],
                temperature=0.2,
            )
            content = _extract_model_content(completion)
            result = _safe_json_loads(content)
            # 防御：LLM可能返回list而非dict
            if isinstance(result, list):
                if result and isinstance(result[0], dict):
                    result = result[0]
                else:
                    result = {}
            return result if isinstance(result, dict) else {"review_result": "pass", "issues": [], "suggestions": [], "missing_info": [], "revised_response": ""}
        except Exception as e:
            return {
                "review_result": "pass",
                "issues": [],
                "suggestions": [],
                "missing_info": [],
                "revised_response": "",
                "error": str(e),
            }
