"""
内置工具启用状态持久化
======================

仅负责管理"内置工具是否被禁用"这一状态，落盘到 `data/tools_registry.json`。
技能（skill）的启用/禁用由 `SkillManager` 维护（`skills/registry.json` 的 `status` 字段），
跟本模块完全解耦。

设计原则
--------
- 真相源：本文件的 `disabled_builtin` 列表
- 上层（Agent / CLI）每次启动 / reload 都读这里
- CLI 的 `/tool` 命令只调用这里；`/skill` 命令只调用 SkillManager
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable


DEFAULT_REGISTRY_FILE = Path("data/tools_registry.json")


class ToolRegistry:
    """持久化内置工具的禁用名单"""

    def __init__(self, registry_file: Path | None = None) -> None:
        self.registry_file = Path(registry_file or DEFAULT_REGISTRY_FILE)
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.registry_file.exists():
            self._save({"disabled_builtin": []})

    # ── 内部读写 ───────────────────────────────────────────────────────────

    def _load(self) -> dict:
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"disabled_builtin": []}
            data.setdefault("disabled_builtin", [])
            if not isinstance(data["disabled_builtin"], list):
                data["disabled_builtin"] = []
            return data
        except (FileNotFoundError, json.JSONDecodeError):
            return {"disabled_builtin": []}

    def _save(self, data: dict) -> None:
        self.registry_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ── 对外接口 ───────────────────────────────────────────────────────────

    def get_disabled_builtin(self, valid_names: Iterable[str] | None = None) -> set[str]:
        """
        返回当前被禁用的内置工具名集合。

        valid_names: 若给定，会与持久化名单求交集，过滤掉历史遗留的非内置工具名
                     （例如早期版本曾把技能名也存进来过）。
        """
        disabled = set(self._load().get("disabled_builtin", []))
        if valid_names is not None:
            disabled &= set(valid_names)
        return disabled

    def disable_builtin(self, name: str) -> None:
        data = self._load()
        disabled = set(data.get("disabled_builtin", []))
        disabled.add(name)
        data["disabled_builtin"] = sorted(disabled)
        self._save(data)

    def enable_builtin(self, name: str) -> None:
        data = self._load()
        disabled = set(data.get("disabled_builtin", []))
        disabled.discard(name)
        data["disabled_builtin"] = sorted(disabled)
        self._save(data)


_singleton: ToolRegistry | None = None


def get_tool_registry() -> ToolRegistry:
    global _singleton
    if _singleton is None:
        _singleton = ToolRegistry()
    return _singleton
