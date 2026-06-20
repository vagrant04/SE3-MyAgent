"""
技能管理器 (Skill Manager)

负责用户上传技能的完整生命周期管理：
- 发现：扫描 skills/ 目录下的 .py 文件
- 验证：检查技能文件是否定义了合法的 BaseTool 子类
- 加载：动态导入并实例化技能模块
- 注册/注销：维护 registry.json 记录
- 交互式创建：通过 CLI 向导生成技能模板

设计原则：
- 所有技能相关逻辑集中在此文件，其他文件仅做最小修改
- 使用 importlib 动态加载，不污染 sys.modules 命名空间
- 注册表与文件系统分离，支持启用/禁用
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from tools.base import BaseTool


# ── 异常 ────────────────────────────────────────────────────────────────────────

class SkillError(Exception):
    """技能验证或加载失败时抛出的异常"""
    pass


# ── 技能管理器 ──────────────────────────────────────────────────────────────────

class SkillManager:
    """
    技能生命周期管理器。

    目录结构：
      skills/
        __init__.py      — 包标记
        template.py      — 参考模板（不会被加载）
        registry.json    — 注册表
        *.py             — 用户上传的技能文件
    """

    DEFAULT_SKILLS_DIR = Path("skills")
    DEFAULT_REGISTRY_FILE = Path("skills/registry.json")
    # 不会被自动加载的文件名
    SKIP_FILES = {"__init__.py", "template.py"}

    def __init__(
        self,
        skills_dir: Path | None = None,
        registry_file: Path | None = None,
    ) -> None:
        self.skills_dir = Path(skills_dir or self.DEFAULT_SKILLS_DIR)
        self.registry_file = Path(registry_file or self.DEFAULT_REGISTRY_FILE)
        # 缓存已加载的模块和工具实例
        self._module_cache: dict[str, Any] = {}
        self._tool_cache: dict[str, BaseTool] = {}

        # 确保目录和注册表文件存在
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        if not self.registry_file.exists():
            self._save_registry({"skills": {}})

    # ── 注册表持久化 ─────────────────────────────────────────────────────────────

    def _load_registry(self) -> dict[str, Any]:
        """读取注册表 JSON 文件"""
        try:
            text = self.registry_file.read_text(encoding="utf-8")
            data = json.loads(text)
            if not isinstance(data, dict) or "skills" not in data:
                return {"skills": {}}
            return data
        except (FileNotFoundError, json.JSONDecodeError):
            return {"skills": {}}

    def _save_registry(self, data: dict[str, Any]) -> None:
        """写入注册表 JSON 文件"""
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        self.registry_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ── 发现 ────────────────────────────────────────────────────────────────────

    def discover_skill_files(self) -> list[Path]:
        """
        扫描 skills/ 目录，返回所有候选 .py 文件。
        排除 __init__.py、template.py 等特殊文件。
        """
        if not self.skills_dir.exists():
            return []
        files: list[Path] = []
        for entry in sorted(self.skills_dir.iterdir()):
            if not entry.is_file():
                continue
            if not entry.suffix == ".py":
                continue
            if entry.name in self.SKIP_FILES:
                continue
            files.append(entry)
        return files

    # ── 查找 BaseTool 子类 ──────────────────────────────────────────────────────

    def _find_tool_class(self, module: Any) -> type[BaseTool]:
        """
        在已加载的模块中查找 BaseTool 子类。

        规则：
        - 必须有且仅有一个 BaseTool 的直接或间接子类
        - 排除 BaseTool 自身
        """
        candidates: list[type[BaseTool]] = []
        for _name, obj in inspect.getmembers(module, inspect.isclass):
            # 排除 BaseTool 自身（通过名称或直接比较）
            if obj is BaseTool:
                continue
            if obj.__name__ == "BaseTool":
                continue
            try:
                if issubclass(obj, BaseTool):
                    candidates.append(obj)
            except TypeError:
                continue

        if len(candidates) == 0:
            raise SkillError(
                "技能文件中未找到继承 BaseTool 的类。"
                "请确保文件中定义了一个 BaseTool 子类。"
            )
        if len(candidates) > 1:
            names = [c.__name__ for c in candidates]
            raise SkillError(
                f"技能文件中定义了多个 BaseTool 子类: {names}。"
                "每个技能文件只能定义一个工具类。"
            )
        return candidates[0]

    # ── 验证 ────────────────────────────────────────────────────────────────────

    def validate_skill_file(self, filepath: Path) -> dict[str, Any]:
        """
        验证一个 .py 文件是否为合法的技能文件。

        返回格式：
          {"valid": bool, "tool_name": str|None, "error": str|None}
        """
        filepath = Path(filepath)
        if not filepath.exists():
            return {"valid": False, "tool_name": None, "error": f"文件不存在: {filepath}"}
        if not filepath.suffix == ".py":
            return {"valid": False, "tool_name": None, "error": "技能文件必须是 .py 文件"}

        # 动态导入模块
        module_name = f"_skill_validate_{filepath.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, filepath)
            if spec is None or spec.loader is None:
                return {"valid": False, "tool_name": None, "error": "无法解析技能文件"}
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except SyntaxError as e:
            return {
                "valid": False,
                "tool_name": None,
                "error": f"Python 语法错误: {e.msg} (行 {e.lineno})",
            }
        except ImportError as e:
            return {
                "valid": False,
                "tool_name": None,
                "error": f"导入依赖失败: {e}",
            }
        except Exception as e:
            return {"valid": False, "tool_name": None, "error": f"加载模块异常: {e}"}

        # 查找 BaseTool 子类
        try:
            tool_class = self._find_tool_class(module)
        except SkillError as e:
            return {"valid": False, "tool_name": None, "error": str(e)}

        # 实例化并检查必要属性
        try:
            instance = tool_class()
        except Exception as e:
            return {
                "valid": False,
                "tool_name": None,
                "error": f"技能类实例化失败: {e}",
            }

        # 检查 name
        try:
            tool_name = instance.name
        except Exception as e:
            return {"valid": False, "tool_name": None, "error": f"获取 name 属性失败: {e}"}

        if not tool_name or not isinstance(tool_name, str):
            return {"valid": False, "tool_name": None, "error": "技能 name 不能为空"}

        # 检查是否与内置工具重名
        builtin_names = self._get_builtin_tool_names()
        if tool_name in builtin_names:
            return {
                "valid": False,
                "tool_name": tool_name,
                "error": f"技能名 '{tool_name}' 与内置工具重名，请更换",
            }

        # 检查 description
        try:
            desc = instance.description
            if not desc or not isinstance(desc, str):
                return {"valid": False, "tool_name": tool_name, "error": "description 不能为空"}
        except Exception as e:
            return {"valid": False, "tool_name": tool_name, "error": f"获取 description 失败: {e}"}

        # 检查 parameters
        try:
            params = instance.parameters
            if not isinstance(params, dict):
                return {"valid": False, "tool_name": tool_name, "error": "parameters 必须是 dict"}
        except Exception as e:
            return {"valid": False, "tool_name": tool_name, "error": f"获取 parameters 失败: {e}"}

        # 检查 to_openai_function
        try:
            func_def = instance.to_openai_function()
            if not isinstance(func_def, dict) or "function" not in func_def:
                return {
                    "valid": False,
                    "tool_name": tool_name,
                    "error": "to_openai_function() 格式不正确",
                }
        except Exception as e:
            return {"valid": False, "tool_name": tool_name, "error": f"to_openai_function() 失败: {e}"}

        return {"valid": True, "tool_name": tool_name, "error": None}

    def _get_builtin_tool_names(self) -> set[str]:
        """获取内置工具的名称集合（用于重名检测）"""
        from tools import get_all_tools as _get_builtin
        return {t.name for t in _get_builtin()}

    # ── 加载 ────────────────────────────────────────────────────────────────────

    def load_skill(self, filename: str) -> BaseTool:
        """
        从 skills/ 目录加载指定文件名的技能，返回工具实例。

        使用模块缓存，相同文件不会重复导入。
        """
        filepath = self.skills_dir / filename
        if not filepath.exists():
            raise SkillError(f"技能文件不存在: {filepath}")

        # 检查缓存
        cache_key = filename
        if cache_key in self._tool_cache:
            return self._tool_cache[cache_key]

        # 动态导入
        module_name = f"skills.{filepath.stem}"
        try:
            # 如果已在 sys.modules 中，先移除（强制重新加载）
            if module_name in sys.modules:
                del sys.modules[module_name]

            spec = importlib.util.spec_from_file_location(module_name, filepath)
            if spec is None or spec.loader is None:
                raise SkillError(f"无法解析技能文件: {filepath}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        except SkillError:
            raise
        except Exception as e:
            # 清理失败的模块
            sys.modules.pop(module_name, None)
            raise SkillError(f"加载技能模块失败: {e}")

        # 查找并实例化工具类
        try:
            tool_class = self._find_tool_class(module)
            instance = tool_class()
        except SkillError:
            raise
        except Exception as e:
            raise SkillError(f"实例化技能类失败: {e}")

        # 缓存
        self._module_cache[cache_key] = module
        self._tool_cache[cache_key] = instance
        return instance

    def get_dynamic_tools(self) -> list[BaseTool]:
        """
        返回所有已启用技能的实例列表。
        这是与 tools/__init__.py 集成的入口方法。
        """
        registry = self._load_registry()
        tools: list[BaseTool] = []
        for _name, entry in registry.get("skills", {}).items():
            if entry.get("status", "disabled") != "enabled":
                continue
            filename = entry.get("filename", "")
            if not filename:
                continue
            try:
                tool = self.load_skill(filename)
                tools.append(tool)
            except SkillError:
                # 单个技能加载失败不影响其他技能
                continue
        return tools

    def get_dynamic_tool_by_name(self, name: str) -> BaseTool | None:
        """按名称查找动态工具"""
        for tool in self.get_dynamic_tools():
            if tool.name == name:
                return tool
        return None

    def reload_skills(self) -> list[BaseTool]:
        """
        清除缓存并重新加载所有技能。
        在技能文件被修改或新增后调用。
        """
        # 清理 sys.modules 中的技能模块
        to_remove = [
            key for key in sys.modules
            if key.startswith("skills.") and key != "skills"
        ]
        for key in to_remove:
            del sys.modules[key]

        self._module_cache.clear()
        self._tool_cache.clear()
        return self.get_dynamic_tools()

    # ── 管理 ────────────────────────────────────────────────────────────────────

    def register_skill(self, source_path: Path | str) -> dict[str, Any]:
        """
        注册一个新技能：复制文件 → 验证 → 写入注册表。

        返回格式：
          {"status": "success"|"error", "tool_name": str|None, "error": str|None}
        """
        source_path = Path(source_path)

        # 验证
        validation = self.validate_skill_file(source_path)
        if not validation["valid"]:
            return {
                "status": "error",
                "tool_name": validation.get("tool_name"),
                "error": validation["error"],
            }

        tool_name = validation["tool_name"]
        if not tool_name:
            return {"status": "error", "tool_name": None, "error": "无法获取技能名称"}

        # 检查是否已存在同名技能
        registry = self._load_registry()
        existing = registry.get("skills", {}).get(tool_name)
        if existing:
            return {
                "status": "error",
                "tool_name": tool_name,
                "error": f"技能 '{tool_name}' 已存在（文件: {existing.get('filename')}）。请先移除旧技能。",
            }

        # 复制文件到 skills/ 目录
        dest_filename = source_path.name
        dest_path = self.skills_dir / dest_filename
        if dest_path.exists():
            # 文件名冲突，添加后缀
            import uuid
            dest_filename = f"{source_path.stem}_{uuid.uuid4().hex[:6]}.py"
            dest_path = self.skills_dir / dest_filename

        try:
            shutil.copy2(source_path, dest_path)
        except OSError as e:
            return {
                "status": "error",
                "tool_name": tool_name,
                "error": f"复制文件失败: {e}",
            }

        # 写入注册表
        registry["skills"][tool_name] = {
            "filename": dest_filename,
            "status": "enabled",
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save_registry(registry)

        # 预加载以验证
        try:
            self.load_skill(dest_filename)
        except SkillError as e:
            # 回滚：删除文件和注册表条目
            if dest_path.exists():
                dest_path.unlink()
            del registry["skills"][tool_name]
            self._save_registry(registry)
            return {"status": "error", "tool_name": tool_name, "error": f"加载失败: {e}"}

        return {"status": "success", "tool_name": tool_name, "error": None}

    def unregister_skill(self, name: str, delete_file: bool = False) -> dict[str, Any]:
        """
        注销一个技能：从注册表移除，可选删除文件。

        返回格式：
          {"status": "success"|"error", "error": str|None}
        """
        registry = self._load_registry()
        skills = registry.get("skills", {})
        if name not in skills:
            return {"status": "error", "error": f"技能 '{name}' 不存在"}

        entry = skills.pop(name)
        filename = entry.get("filename", "")
        registry["skills"] = skills
        self._save_registry(registry)

        # 清除缓存
        if filename in self._tool_cache:
            del self._tool_cache[filename]
        if filename in self._module_cache:
            del self._module_cache[filename]

        # 清理 sys.modules
        module_name = f"skills.{Path(filename).stem}"
        if module_name in sys.modules:
            del sys.modules[module_name]

        # 可选删除文件
        if delete_file and filename:
            filepath = self.skills_dir / filename
            if filepath.exists():
                try:
                    filepath.unlink()
                except OSError:
                    pass

        return {"status": "success", "error": None}

    def list_skills(self) -> list[dict[str, Any]]:
        """列出注册表中所有技能（含状态信息）"""
        registry = self._load_registry()
        result: list[dict[str, Any]] = []
        for name, entry in registry.get("skills", {}).items():
            result.append({
                "name": name,
                "filename": entry.get("filename", ""),
                "status": entry.get("status", "disabled"),
                "installed_at": entry.get("installed_at", ""),
            })
        return result

    def enable_skill(self, name: str) -> bool:
        """启用一个技能"""
        registry = self._load_registry()
        if name not in registry.get("skills", {}):
            return False
        registry["skills"][name]["status"] = "enabled"
        self._save_registry(registry)
        return True

    def disable_skill(self, name: str) -> bool:
        """禁用一个技能"""
        registry = self._load_registry()
        if name not in registry.get("skills", {}):
            return False
        registry["skills"][name]["status"] = "disabled"
        self._save_registry(registry)
        return True

    # ── 交互式创建 ──────────────────────────────────────────────────────────────

    def create_skill_interactive(self) -> dict[str, Any]:
        """
        通过 questionary 交互式创建一个新技能文件。

        返回格式：
          {"status": "success"|"cancelled"|"error",
           "tool_name": str|None, "filename": str|None, "error": str|None}
        """
        try:
            import questionary  # type: ignore
        except ImportError:
            return {
                "status": "error",
                "tool_name": None,
                "filename": None,
                "error": "需要安装 questionary 库: pip install questionary",
            }

        # Step 1: 技能名称
        name = questionary.text(
            "技能名称（英文，用于 LLM function calling，如 get_local_time）:",
            validate=lambda x: bool(x.strip()) and " " not in x.strip(),
        ).ask()
        if not name:
            return {"status": "cancelled", "tool_name": None, "filename": None, "error": None}
        name = name.strip()

        # 检查重名
        builtin = self._get_builtin_tool_names()
        registry = self._load_registry()
        if name in builtin or name in registry.get("skills", {}):
            return {
                "status": "error",
                "tool_name": name,
                "filename": None,
                "error": f"技能名 '{name}' 已存在，请使用其他名称",
            }

        # Step 2: 描述
        description = questionary.text(
            "技能描述（中文，告诉 LLM 这个工具的功能）:",
            validate=lambda x: bool(x.strip()),
        ).ask()
        if not description:
            return {"status": "cancelled", "tool_name": None, "filename": None, "error": None}

        # Step 3: 参数
        params_text = questionary.text(
            "参数定义（逗号分隔 name:type，如 city:string, days:integer）:",
        ).ask()
        params_text = (params_text or "").strip()

        # 解析参数
        properties: dict[str, dict[str, str]] = {}
        required: list[str] = []
        if params_text:
            for part in params_text.split(","):
                part = part.strip()
                if ":" not in part:
                    continue
                pname, ptype = part.split(":", 1)
                pname = pname.strip()
                ptype = ptype.strip()
                if not pname or not ptype:
                    continue
                properties[pname] = {"type": ptype, "description": f"{pname}参数"}
                required.append(pname)

        # Step 4: 类名（必须是合法的 Python 标识符）
        class_name = "".join(word.capitalize() for word in name.replace("-", "_").split("_")) + "Skill"
        class_name_suggestion = questionary.text(
            "Python 类名:",
            default=class_name,
            validate=lambda x: x.strip().isidentifier() or "类名必须是合法的 Python 标识符（仅字母/数字/下划线，不能以数字开头）",
        ).ask()
        if not class_name_suggestion:
            return {"status": "cancelled", "tool_name": None, "filename": None, "error": None}
        class_name = class_name_suggestion.strip()

        # Step 5: 文件名
        filename_suggestion = name.replace(" ", "_").lower() + ".py"
        filename = questionary.text(
            "保存文件名 (.py):",
            default=filename_suggestion,
        ).ask()
        if not filename:
            return {"status": "cancelled", "tool_name": None, "filename": None, "error": None}
        filename = filename.strip()
        if not filename.endswith(".py"):
            filename += ".py"

        # 生成代码
        code = self._generate_skill_template(
            class_name=class_name,
            tool_name=name,
            description=description,
            properties=properties,
            required=required,
        )

        # 写入文件
        filepath = self.skills_dir / filename
        try:
            filepath.write_text(code, encoding="utf-8")
        except OSError as e:
            return {
                "status": "error",
                "tool_name": name,
                "filename": filename,
                "error": f"写入文件失败: {e}",
            }

        # 写入注册表
        registry["skills"][name] = {
            "filename": filename,
            "status": "enabled",
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save_registry(registry)

        # 预加载
        try:
            self.load_skill(filename)
        except SkillError as e:
            self.unregister_skill(name, delete_file=True)
            return {"status": "error", "tool_name": name, "filename": filename, "error": str(e)}

        return {
            "status": "success",
            "tool_name": name,
            "filename": filename,
            "error": None,
        }

    def _generate_skill_template(
        self,
        class_name: str,
        tool_name: str,
        description: str,
        properties: dict[str, dict[str, str]],
        required: list[str],
    ) -> str:
        """生成技能 .py 文件的源代码"""
        import textwrap

        # 参数属性代码
        props_lines: list[str] = []
        for pname, pinfo in properties.items():
            props_lines.append(
                f'                "{pname}": {{"type": "{pinfo["type"]}", '
                f'"description": "{pinfo["description"]}"}},'
            )

        # JSON Schema 类型 → Python 类型注解 & 默认值
        _type_map = {
            "string": ("str", '""'),
            "integer": ("int", "0"),
            "number": ("float", "0.0"),
            "boolean": ("bool", "False"),
            "array": ("list", "None"),
            "object": ("dict", "None"),
        }

        # _execute 参数签名（用合法的 Python 类型）
        param_pieces: list[str] = []
        for p in required:
            json_type = properties[p].get("type", "string")
            py_type, py_default = _type_map.get(json_type, ("str", '""'))
            param_pieces.append(f'{p}: {py_type} = {py_default}')
        execute_params = ", ".join(param_pieces)

        # _execute 返回构造：每个字段独立一行，且末尾都带逗号
        result_lines: list[str] = []
        for p in required:
            result_lines.append(f'                "{p}": {p},')

        code = f'''"""
技能: {tool_name} — {description}

自动生成于: {datetime.now(timezone.utc).isoformat()}
如需自定义逻辑，请修改 _execute 方法。
"""
from tools.base import BaseTool
from typing import Any, Dict


class {class_name}(BaseTool):
    @property
    def name(self) -> str:
        return "{tool_name}"

    @property
    def description(self) -> str:
        return {json.dumps(description, ensure_ascii=False)}

    @property
    def parameters(self) -> Dict[str, Any]:
        return {{
            "type": "object",
            "properties": {{
{chr(10).join(props_lines)}
            }},
            "required": {json.dumps(required)},
        }}

    def _execute(self{', ' + execute_params if execute_params else ''}) -> Dict[str, Any]:
        """TODO: 在此实现真实逻辑（API调用、计算等）"""
        return {{
            "status": "success",
            "data": {{
{chr(10).join(result_lines)}
                "note": "这是自动生成的骨架代码，请编辑 _execute 方法实现真实逻辑",
            }},
        }}

    def _provider_name(self) -> str:
        return "{tool_name}"
'''
        return textwrap.dedent(code).lstrip()


# ── 单例 ────────────────────────────────────────────────────────────────────────

_skill_manager: SkillManager | None = None


def get_skill_manager() -> SkillManager:
    """获取 SkillManager 单例（惰性初始化）"""
    global _skill_manager
    if _skill_manager is None:
        _skill_manager = SkillManager()
    return _skill_manager
