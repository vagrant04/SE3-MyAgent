"""
真正的 Skill 核心基类

Skill（技能）是一组能力的组合体，包含：
- 领域知识：注入 LLM 上下文的事实性信息
- 系统提示片段：指导 LLM 如何为特定领域做规划
- 工具偏好：哪些工具在特定领域更相关
- 工作流模板：推荐的步骤序列
- 输出模板：如何格式化最终结果
- 可选的自定义工具：Skill 独家提供的 BaseTool 子类

与旧版「工具插件系统」（skill_manager.py）的区别：
- 旧版：一个 .py 文件 = 一个 BaseTool = 一个可调用函数
- 新版：一个目录包 = 知识 + 提示 + 工具 + 工作流 = 一项专业能力
"""

from __future__ import annotations

import importlib
import inspect
import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from tools.base import BaseTool


class BaseSkill(ABC):
    """
    组合式 Skill 抽象基类。

    子类可以直接在代码中定义所有属性，也可以继承 FileBasedSkill
    从目录文件自动加载内容。
    """

    # ── 必须实现的属性 ──────────────────────────────────────────────────

    @property
    @abstractmethod
    def name(self) -> str:
        """Skill 唯一标识符，如 'hangzhou_travel'"""
        ...

    @property
    @abstractmethod
    def description(self) -> str:
        """人类可读的 Skill 功能描述"""
        ...

    # ── 可选：触发式激活 ────────────────────────────────────────────────

    @property
    def triggers(self) -> list[str]:
        """
        触发关键词列表。用户输入中包含任一关键词时自动激活此 Skill。
        大小写不敏感，子串匹配。
        例：['杭州', '西湖', '灵隐寺', 'hangzhou']
        """
        return []

    @property
    def priority(self) -> int:
        """
        激活优先级。多个 Skill 同时匹配时，优先级高的排前面。
        范围建议 -10..10，默认 0。
        """
        return 0

    # ── 可选：注入 LLM 的内容片段 ───────────────────────────────────────

    @property
    def domain_knowledge(self) -> str:
        """
        领域知识，注入到 LLM context_prompt 中作为参考信息。
        例：'西湖有十景，环湖约15公里...'
        """
        return ""

    @property
    def system_prompt_fragment(self) -> str:
        """
        规划指导，注入到 LLM system_prompt 中作为行为准则。
        例：'对于杭州旅行，必须先查天气，因为西湖户外景点受天气影响大...'
        """
        return ""

    @property
    def tool_preferences(self) -> dict[str, int]:
        """
        工具优先级权重 (name -> 0-100)。激活时提示 LLM 优先使用这些工具。
        例：{'search_attractions': 95, 'query_weather': 90}
        """
        return {}

    @property
    def output_template(self) -> str:
        """
        输出格式建议，注入 context_prompt。
        例：'## {city} {days}日游攻略\n### Day 1\n...'
        """
        return ""

    # ── 可选：工作流模板 ────────────────────────────────────────────────

    @property
    def workflow_templates(self) -> list[dict[str, Any]]:
        """
        推荐的步骤序列，供 PlannerAgent 参考。
        每条模板：{'name': str, 'steps': [{'task': str, 'tool': str}, ...]}
        """
        return []

    # ── 可选：Skill 独有工具 ────────────────────────────────────────────

    def get_tools(self) -> list[BaseTool]:
        """Skill 提供的自定义工具，激活时加入 Agent 工具列表。"""
        return []

    # ── 生命周期钩子 ────────────────────────────────────────────────────

    def on_activate(self) -> None:
        """Skill 被激活时调用。可覆盖做初始化（如预热 API 连接）。"""

    def on_deactivate(self) -> None:
        """Skill 被停用时调用。可覆盖做清理（如释放资源）。"""

    # ── 渲染 ────────────────────────────────────────────────────────────

    def render_context(self) -> str:
        """
        将所有内容片段组合为一段文本，供注入 LLM prompt。
        覆盖此方法可以自定义格式。
        """
        parts: list[str] = []

        if self.system_prompt_fragment:
            parts.append(
                f"## 技能「{self.name}」规划指导（必须遵循）\n"
                f"{self.system_prompt_fragment}"
            )

        if self.domain_knowledge:
            parts.append(
                f"## 技能「{self.name}」领域知识\n"
                f"{self.domain_knowledge}"
            )

        if self.output_template:
            parts.append(
                f"## 技能「{self.name}」输出格式建议\n"
                f"{self.output_template}"
            )

        if self.tool_preferences:
            prefs = ", ".join(
                f"{k}(权重{v})" for k, v in
                sorted(self.tool_preferences.items(), key=lambda x: x[1], reverse=True)
            )
            parts.append(
                f"## 技能「{self.name}」推荐工具优先级\n"
                f"以下工具在此领域更相关，优先使用：{prefs}"
            )

        return "\n\n".join(parts)


# ── FileBasedSkill：从文件系统加载内容的便利基类 ───────────────────────────


class FileBasedSkill(BaseSkill):
    """
    从目录文件中自动加载 Skill 内容的便利基类。

    目录结构要求：
      skills/<skill_name>/
        __init__.py           — 继承 FileBasedSkill 的子类
        skill_manifest.json   — 元数据（name、triggers、priority、tool_preferences）
        domain_knowledge.md   — [可选] 领域知识
        system_prompt.md      — [可选] 规划指导
        output_template.md    — [可选] 输出格式建议
        workflow_templates.json — [可选] 工作流模板
        tools/                — [可选] 自定义工具目录
          __init__.py
          *.py                — BaseTool 子类

    最简 __init__.py 示例：
        from skill_core import FileBasedSkill
        class HangzhouTravelSkill(FileBasedSkill):
            skill_dir = "hangzhou_travel"

    skill_dir 默认为类所在目录的 basename。
    """

    skill_dir: str = ""

    def __init__(self) -> None:
        if not self.skill_dir:
            # 自动推断：取类所在文件的父目录名
            module_file = inspect.getfile(self.__class__)
            self.skill_dir = Path(module_file).parent.name

        # skills/ 包的根目录（skill_core.py 的上级目录中的 skills/）
        self._root = Path(__file__).parent / "skills"
        self._dir = self._root / self.skill_dir

        # 加载 manifest
        self._manifest: dict[str, Any] = {}
        self._load_manifest()

    def _load_manifest(self) -> None:
        mf = self._dir / "skill_manifest.json"
        if mf.exists():
            try:
                self._manifest = json.loads(mf.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass

    def _read_md(self, filename: str) -> str:
        p = self._dir / filename
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
        return ""

    def _read_json(self, filename: str) -> Any:
        p = self._dir / filename
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        return {}

    # ── 从 manifest / 文件实现的属性 ────────────────────────────────────

    @property
    def name(self) -> str:
        return self._manifest.get("name", self.skill_dir)

    @property
    def description(self) -> str:
        return self._manifest.get("description", "")

    @property
    def triggers(self) -> list[str]:
        return self._manifest.get("triggers", [])

    @property
    def priority(self) -> int:
        return self._manifest.get("priority", 0)

    @property
    def domain_knowledge(self) -> str:
        return self._read_md("domain_knowledge.md")

    @property
    def system_prompt_fragment(self) -> str:
        return self._read_md("system_prompt.md")

    @property
    def tool_preferences(self) -> dict[str, int]:
        return self._manifest.get("tool_preferences", {})

    @property
    def output_template(self) -> str:
        return self._read_md("output_template.md")

    @property
    def workflow_templates(self) -> list[dict[str, Any]]:
        data = self._read_json("workflow_templates.json")
        if isinstance(data, dict):
            return data.get("templates", [])
        if isinstance(data, list):
            return data
        return []

    # ── 工具加载 ───────────────────────────────────────────────────────

    def get_tools(self) -> list[BaseTool]:
        tools: list[BaseTool] = []
        tools_dir = self._dir / "tools"
        if not tools_dir.exists() or not tools_dir.is_dir():
            return tools

        # 确保 tools 是包
        init_file = tools_dir / "__init__.py"
        if not init_file.exists():
            init_file.write_text("# Skill tools package\n", encoding="utf-8")

        for py_file in sorted(tools_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            module_name = f"skills.{self.skill_dir}.tools.{py_file.stem}"
            try:
                mod = importlib.import_module(module_name)
                for _name, obj in inspect.getmembers(mod, inspect.isclass):
                    if obj is BaseTool or obj.__name__ == "BaseTool":
                        continue
                    try:
                        if issubclass(obj, BaseTool):
                            tools.append(obj())
                    except TypeError:
                        pass
            except Exception:
                # 单个工具加载失败不阻塞其他工具
                continue

        return tools
