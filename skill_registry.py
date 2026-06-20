"""
组合式 Skill 注册中心 (SkillRegistry)

负责 Skill 的完整生命周期管理：
- 发现：扫描 skills/ 下含 skill_manifest.json 的子目录
- 加载：动态 import BaseSkill 子类并实例化
- 激活：维护激活状态集合 + 触发词倒排索引
- 渲染：将所有激活 Skill 的内容拼接为 LLM 注入文本

与旧版 skill_manager.py 完全独立，互不干扰：
- 旧版用 registry.json，管理单文件 BaseTool 插件
- 新版用 skill_registry.json，管理目录式组合 Skill 包
"""

from __future__ import annotations

import importlib
import inspect
import json
from pathlib import Path
from typing import Any

from skill_core import BaseSkill


class SkillLoadError(Exception):
    """Skill 包加载失败时抛出"""


class SkillRegistry:
    """
    组合式 Skill 注册中心。

    使用方式：
        registry = SkillRegistry()
        registry.load_all()                        # 发现并加载所有 Skill 包
        registry.activate_by_triggers(user_input)  # 根据用户输入自动激活
        context = registry.render_active_context() # 获取注入 LLM 的文本
        tools = registry.get_active_tools()        # 获取活跃 Skill 的工具
    """

    DEFAULT_SKILLS_DIR = Path("skills")
    DEFAULT_REGISTRY_FILE = Path("skills/skill_registry.json")
    EXCLUDE_DIRS = {"__pycache__", ".venv", "data", "tools"}

    def __init__(
        self,
        skills_dir: Path | None = None,
        registry_file: Path | None = None,
    ) -> None:
        self.skills_dir = Path(skills_dir or self.DEFAULT_SKILLS_DIR)
        self.registry_file = Path(registry_file or self.DEFAULT_REGISTRY_FILE)

        # name → BaseSkill 实例
        self._skills: dict[str, BaseSkill] = {}
        # 当前激活的 name 集合
        self._active: set[str] = set()
        # 触发词 → [skill_name, ...] 倒排索引（小写）
        self._trigger_index: dict[str, list[str]] = {}

        self._ensure_files()

    def _ensure_files(self) -> None:
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        if not self.registry_file.exists():
            self._save_registry({"skills": {}})

    # ── 注册表持久化 ───────────────────────────────────────────────────

    def _load_registry(self) -> dict[str, Any]:
        try:
            return json.loads(self.registry_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {"skills": {}}

    def _save_registry(self, data: dict[str, Any]) -> None:
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        self.registry_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ── 发现 ───────────────────────────────────────────────────────────

    def discover_skill_packages(self) -> list[Path]:
        """
        扫描 skills/ 目录，返回所有包含 skill_manifest.json 的子目录。
        """
        packages: list[Path] = []
        if not self.skills_dir.exists():
            return []

        for entry in sorted(self.skills_dir.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name.startswith(("_", ".")):
                continue
            if entry.name in self.EXCLUDE_DIRS:
                continue

            manifest = entry / "skill_manifest.json"
            if manifest.exists():
                packages.append(entry)

        return packages

    # ── 加载 ───────────────────────────────────────────────────────────

    def load_skill_package(self, package_dir: Path) -> BaseSkill:
        """
        从目录加载一个 Skill 包。

        1. 确保 __init__.py 存在（不存在则自动生成）
        2. import skills.<package_name>
        3. 查找 BaseSkill 子类并实例化
        """
        init_file = package_dir / "__init__.py"
        if not init_file.exists():
            self._create_minimal_init(package_dir)

        module_name = f"skills.{package_dir.name}"
        try:
            # 如果已加载过，强制重新加载
            if module_name in importlib.sys.modules:
                del importlib.sys.modules[module_name]

            mod = importlib.import_module(module_name)
        except Exception as e:
            raise SkillLoadError(
                f"导入 Skill 包 '{package_dir.name}' 失败: {e}"
            ) from e

        skill_class = self._find_skill_class(mod, package_dir.name)
        try:
            instance = skill_class()
        except Exception as e:
            raise SkillLoadError(
                f"实例化 Skill '{package_dir.name}' 失败: {e}"
            ) from e

        return instance

    def _find_skill_class(self, module: Any, pkg_name: str) -> type[BaseSkill]:
        """在模块中查找 BaseSkill 子类（必须有一个，且必须定义在该模块中）。"""
        import skill_core as _sc
        pkg_module_name = f"skills.{pkg_name}"
        candidates: list[type[BaseSkill]] = []
        for _name, obj in inspect.getmembers(module, inspect.isclass):
            # 排除基类自身
            if obj is BaseSkill or obj.__name__ == "BaseSkill":
                continue
            if obj is _sc.FileBasedSkill or obj.__name__ == "FileBasedSkill":
                continue
            try:
                if not issubclass(obj, BaseSkill):
                    continue
            except TypeError:
                continue
            # 只接受定义在本模块中的类（排除从其他模块 import 进来的）
            if obj.__module__ != pkg_module_name:
                continue
            candidates.append(obj)

        if len(candidates) == 0:
            raise SkillLoadError(
                f"Skill 包 'skills/{pkg_name}/__init__.py' 中未找到 BaseSkill 子类。"
                f"请在 __init__.py 中定义一个继承 FileBasedSkill 的类。"
            )
        # 多个子类时取第一个
        return candidates[0]

    @staticmethod
    def _classify_name(name: str) -> str:
        """将目录名转为类名：hangzhou_travel → HangzhouTravelSkill"""
        parts = name.replace("-", "_").split("_")
        return "".join(p.capitalize() for p in parts) + "Skill"

    def _create_minimal_init(self, package_dir: Path) -> None:
        """为没有 __init__.py 的 Skill 目录自动生成最小代码。"""
        class_name = self._classify_name(package_dir.name)
        init_content = (
            f'"""Skill: {package_dir.name}"""\n'
            f"from skill_core import FileBasedSkill\n\n\n"
            f"class {class_name}(FileBasedSkill):\n"
            f'    skill_dir = "{package_dir.name}"\n'
        )
        (package_dir / "__init__.py").write_text(init_content, encoding="utf-8")

    def load_all(self) -> list[str]:
        """
        发现并加载所有 Skill 包。返回成功加载的 Skill 名列表。
        之前激活的 Skill 在重新加载后保持激活状态（如果还存在）。
        """
        self._skills.clear()
        self._trigger_index.clear()
        loaded: list[str] = []

        for pkg_dir in self.discover_skill_packages():
            try:
                skill = self.load_skill_package(pkg_dir)
                self._skills[skill.name] = skill

                # 重建触发词倒排索引
                for trigger in skill.triggers:
                    key = trigger.lower()
                    if key not in self._trigger_index:
                        self._trigger_index[key] = []
                    self._trigger_index[key].append(skill.name)

                loaded.append(skill.name)
            except SkillLoadError as e:
                # 单个包加载失败不影响其他包
                print(f"[SkillRegistry] 警告: {e}")

        # 清理不再存在的 Skill 的激活状态
        self._active = self._active & set(self._skills.keys())

        return loaded

    # ── 触发词匹配 ─────────────────────────────────────────────────────

    def match_triggers(self, user_input: str) -> list[str]:
        """
        返回用户输入匹配到的 Skill 名列表（按 priority 降序排列）。
        大小写不敏感，子串匹配。
        """
        text = user_input.lower()
        matched: dict[str, int] = {}  # name → max priority

        for keyword, names in self._trigger_index.items():
            if keyword in text:
                for name in names:
                    skill = self._skills.get(name)
                    priority = skill.priority if skill else 0
                    if name not in matched or priority > matched[name]:
                        matched[name] = priority

        return sorted(matched, key=lambda n: matched[n], reverse=True)

    # ── 激活 / 停用 ────────────────────────────────────────────────────

    def activate(self, name: str) -> bool:
        """手动激活一个 Skill。返回是否成功。"""
        if name not in self._skills:
            return False
        if name in self._active:
            return True  # 已激活，幂等
        self._active.add(name)
        try:
            self._skills[name].on_activate()
        except Exception:
            pass
        return True

    def deactivate(self, name: str) -> bool:
        """手动停用一个 Skill。返回是否成功。"""
        if name not in self._active:
            return False
        try:
            self._skills[name].on_deactivate()
        except Exception:
            pass
        self._active.discard(name)
        return True

    def activate_by_triggers(self, user_input: str) -> list[str]:
        """
        根据用户输入自动匹配并激活 Skill。
        返回本次新激活的 Skill 名列表。
        """
        matched = self.match_triggers(user_input)
        activated: list[str] = []
        for name in matched:
            if name not in self._active:
                if self.activate(name):
                    activated.append(name)
        return activated

    def deactivate_all(self) -> None:
        """停用所有已激活的 Skill。"""
        for name in list(self._active):
            self.deactivate(name)

    # ── 查询 ───────────────────────────────────────────────────────────

    @property
    def active_skills(self) -> list[BaseSkill]:
        """返回当前激活的 Skill 实例列表。"""
        return [self._skills[n] for n in self._active if n in self._skills]

    def get_skill(self, name: str) -> BaseSkill | None:
        """按名获取 Skill 实例。"""
        return self._skills.get(name)

    def list_skills(self) -> list[dict[str, Any]]:
        """列出所有已发现的 Skill 及状态。"""
        return [
            {
                "name": s.name,
                "description": s.description,
                "triggers": s.triggers,
                "priority": s.priority,
                "active": s.name in self._active,
                "tool_count": len(s.get_tools()),
                "has_knowledge": bool(s.domain_knowledge),
                "has_prompt": bool(s.system_prompt_fragment),
                "has_output_template": bool(s.output_template),
                "has_workflows": len(s.workflow_templates) > 0,
            }
            for s in self._skills.values()
        ]

    # ── 渲染 ───────────────────────────────────────────────────────────

    def render_active_context(self) -> str:
        """
        渲染所有激活 Skill 的内容，拼接为一段文本。
        供 agent_core 注入 LLM system_prompt 和 context_prompt。
        """
        parts: list[str] = []
        for skill in self.active_skills:
            ctx = skill.render_context()
            if ctx:
                parts.append(ctx)
        return "\n\n---\n\n".join(parts)

    def render_active_system_prompts(self) -> str:
        """
        仅渲染激活 Skill 的 system_prompt_fragment（用于注入 system 消息）。
        """
        fragments: list[str] = []
        for skill in self.active_skills:
            frag = skill.system_prompt_fragment
            if frag:
                fragments.append(
                    f"【技能「{skill.name}」专业指导 — 必须遵循】\n{frag}"
                )
        return "\n\n".join(fragments)

    def render_active_knowledge(self) -> str:
        """
        仅渲染激活 Skill 的 domain_knowledge（用于注入 context 消息）。
        """
        parts: list[str] = []
        for skill in self.active_skills:
            knowledge = skill.domain_knowledge
            if knowledge:
                parts.append(
                    f"【技能「{skill.name}」领域知识】\n{knowledge}"
                )

            prefs = skill.tool_preferences
            if prefs:
                prefs_str = ", ".join(
                    f"{k}(权重{v})" for k, v in
                    sorted(prefs.items(), key=lambda x: x[1], reverse=True)
                )
                parts.append(
                    f"【技能「{skill.name}」推荐工具优先级】{prefs_str}"
                )

            tmpl = skill.output_template
            if tmpl:
                parts.append(
                    f"【技能「{skill.name}」输出格式建议】\n{tmpl}"
                )

        return "\n\n".join(parts) if parts else ""

    # ── 工具汇总 ───────────────────────────────────────────────────────

    def get_active_tools(self) -> list[BaseTool]:
        """获取所有激活 Skill 提供的自定义工具。"""
        from tools.base import BaseTool as BT
        tools: list[BT] = []
        seen: set[str] = set()
        for skill in self.active_skills:
            for tool in skill.get_tools():
                if tool.name not in seen:
                    seen.add(tool.name)
                    tools.append(tool)
        return tools

    # ── 交互式创建 ───────────────────────────────────────────────────────

    def create_skill_interactive(self) -> dict[str, Any]:
        """
        通过 questionary 交互式创建一个新的组合式 Skill 包。

        返回格式：
          {"status": "success"|"cancelled"|"error",
           "skill_name": str|None, "dir": str|None, "error": str|None}
        """
        try:
            import questionary
        except ImportError:
            return {
                "status": "error",
                "skill_name": None,
                "dir": None,
                "error": "需要安装 questionary 库: pip install questionary",
            }

        # Step 1: 技能包名称（目录名）
        skill_dir = questionary.text(
            "技能包目录名（英文，如 tokyo_travel、paris_food）:",
            validate=lambda x: bool(x.strip()) and " " not in x.strip() and "/" not in x.strip(),
        ).ask()
        if not skill_dir:
            return {"status": "cancelled", "skill_name": None, "dir": None, "error": None}
        skill_dir = skill_dir.strip()

        # 检查是否已存在
        target_dir = self.skills_dir / skill_dir
        if target_dir.exists():
            return {
                "status": "error",
                "skill_name": None,
                "dir": skill_dir,
                "error": f"目录 'skills/{skill_dir}/' 已存在，请使用其他名称或手动删除",
            }

        # Step 2: 技能名称
        default_name = skill_dir
        skill_name = questionary.text(
            "技能名称（标识符，用于注册表）:",
            default=default_name,
            validate=lambda x: bool(x.strip()),
        ).ask()
        if not skill_name:
            return {"status": "cancelled", "skill_name": None, "dir": None, "error": None}
        skill_name = skill_name.strip()

        # 检查重名
        if skill_name in self._skills:
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"技能名 '{skill_name}' 已被占用",
            }

        # Step 3: 描述
        description = questionary.text(
            "技能描述（中文，一句话说明这个技能做什么）:",
            validate=lambda x: bool(x.strip()),
        ).ask()
        if not description:
            return {"status": "cancelled", "skill_name": None, "dir": None, "error": None}

        # Step 4: 触发词
        triggers_text = questionary.text(
            "触发关键词（逗号分隔，如 东京,浅草寺,寿司,新宿）:",
        ).ask()
        triggers: list[str] = []
        if triggers_text:
            triggers = [t.strip() for t in triggers_text.split(",") if t.strip()]

        # Step 5: 优先级
        priority_str = questionary.text(
            "优先级（-10到10，默认5，越高越优先激活）:",
            default="5",
            validate=lambda x: x.strip() == "" or (x.strip().lstrip("-").isdigit() and -10 <= int(x.strip()) <= 10),
        ).ask()
        priority = int(priority_str.strip()) if priority_str and priority_str.strip() else 5

        # Step 6: 工具偏好
        prefs_text = questionary.text(
            "推荐工具及权重（逗号分隔 name:weight，如 search_attractions:90, query_weather:80）\n"
            "  可用工具: search_attractions, query_weather, calculate_distance, calculate_budget, get_exchange_rate, search_local_events\n"
            "  （回车跳过）:",
        ).ask()
        tool_prefs: dict[str, int] = {}
        if prefs_text and prefs_text.strip():
            for part in prefs_text.split(","):
                part = part.strip()
                if ":" in part:
                    name, weight = part.split(":", 1)
                    try:
                        tool_prefs[name.strip()] = int(weight.strip())
                    except ValueError:
                        pass

        # Step 7: 是否创建 domain_knowledge 模板
        create_knowledge = questionary.confirm(
            "是否创建 domain_knowledge.md 模板？（推荐：是）",
            default=True,
        ).ask()

        # Step 8: 是否创建 system_prompt 模板
        create_prompt = questionary.confirm(
            "是否创建 system_prompt.md 模板？（推荐：是）",
            default=True,
        ).ask()

        # ── 生成文件 ──────────────────────────────────────────────────
        try:
            target_dir.mkdir(parents=True, exist_ok=False)

            # skill_manifest.json
            from datetime import datetime, timezone
            manifest = {
                "name": skill_name,
                "version": "1.0.0",
                "author": "user",
                "description": description.strip(),
                "triggers": triggers,
                "priority": priority,
                "tool_preferences": tool_prefs,
            }
            (target_dir / "skill_manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            # __init__.py
            class_name = self._classify_name(skill_dir)
            init_content = (
                f'"""Skill: {description.strip()}"""\n'
                f"from skill_core import FileBasedSkill\n\n\n"
                f"class {class_name}(FileBasedSkill):\n"
                f'    skill_dir = "{skill_dir}"\n'
            )
            (target_dir / "__init__.py").write_text(init_content, encoding="utf-8")

            # domain_knowledge.md
            if create_knowledge:
                (target_dir / "domain_knowledge.md").write_text(
                    f"# {description.strip()} 领域知识\n\n"
                    "> 在此填写该领域的专业知识，Agent 会在相关对话中自动引用。\n\n"
                    "## 核心信息\n\n\n"
                    "## 参考数据\n\n",
                    encoding="utf-8",
                )

            # system_prompt.md
            if create_prompt:
                (target_dir / "system_prompt.md").write_text(
                    f"# {description.strip()} 规划指导\n\n"
                    "> 在此填写规划原则，Agent 会把它们当作行为准则。\n\n"
                    "## 必须遵循的原则\n\n"
                    "1. \n"
                    "2. \n"
                    "3. \n",
                    encoding="utf-8",
                )

        except OSError as e:
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"创建文件失败: {e}",
            }

        # ── 重新加载以验证 ────────────────────────────────────────────
        try:
            self.load_skill_package(target_dir)
            self.load_all()  # 刷新注册表
        except SkillLoadError as e:
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"技能包创建成功但加载失败: {e}。文件已保留在 skills/{skill_dir}/，请检查。",
            }

        return {
            "status": "success",
            "skill_name": skill_name,
            "dir": skill_dir,
            "error": None,
        }

    # ── 从 LLM 生成内容创建 ───────────────────────────────────────────

    def create_skill_from_content(
        self,
        skill_dir: str,
        skill_name: str,
        description: str,
        triggers: list[str],
        priority: int,
        tool_preferences: dict[str, int] | None = None,
        domain_knowledge: str = "",
        system_prompt: str = "",
    ) -> dict[str, Any]:
        """
        直接从已生成的内容创建 Skill 包，无需交互式问答。
        供 /newskill 命令和 LLM 调用。

        返回: {"status": "success"|"error", "skill_name": ..., "dir": ..., "error": ...}
        """
        target_dir = self.skills_dir / skill_dir
        if target_dir.exists():
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"目录 skills/{skill_dir}/ 已存在，请换一个名字",
            }

        try:
            target_dir.mkdir(parents=True, exist_ok=False)

            # manifest
            manifest = {
                "name": skill_name,
                "version": "1.0.0",
                "author": "llm-generated",
                "description": description,
                "triggers": triggers,
                "priority": priority,
                "tool_preferences": tool_preferences or {},
            }
            (target_dir / "skill_manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            # __init__.py
            class_name = self._classify_name(skill_dir)
            (target_dir / "__init__.py").write_text(
                f'"""Skill: {description}"""\n'
                f"from skill_core import FileBasedSkill\n\n\n"
                f"class {class_name}(FileBasedSkill):\n"
                f'    skill_dir = "{skill_dir}"\n',
                encoding="utf-8",
            )

            # domain_knowledge.md
            if domain_knowledge.strip():
                (target_dir / "domain_knowledge.md").write_text(
                    domain_knowledge.strip(), encoding="utf-8",
                )

            # system_prompt.md
            if system_prompt.strip():
                (target_dir / "system_prompt.md").write_text(
                    system_prompt.strip(), encoding="utf-8",
                )

        except OSError as e:
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"创建文件失败: {e}",
            }

        # 验证并加载
        try:
            self.load_skill_package(target_dir)
            self.load_all()
        except SkillLoadError as e:
            return {
                "status": "error",
                "skill_name": skill_name,
                "dir": skill_dir,
                "error": f"加载失败: {e}。文件保留在 skills/{skill_dir}/",
            }

        return {
            "status": "success",
            "skill_name": skill_name,
            "dir": skill_dir,
            "error": None,
        }
