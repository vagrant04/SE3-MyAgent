"""
技能模板文件 — 复制此文件并修改以创建你自己的技能。

技能编写规则：
1. 文件放在 skills/ 目录下，文件名任意（不含特殊字符）
2. 必须定义一个且仅一个 BaseTool 的子类
3. 实现四个必需属性/方法：name, description, parameters, _execute

使用方式：
  - 交互式创建：在 CLI 中输入 /skill → "交互式创建技能"
  - 手动上传：/skill → "上传新技能" → 选择 .py 文件
"""

from tools.base import BaseTool
from typing import Any, Dict
from datetime import datetime


class TemplateSkill(BaseTool):
    """
    示例技能：查询当地当前时间。
    你可以将此类重命名，并在 _execute 中实现真实逻辑（API调用、计算等）。
    """

    @property
    def name(self) -> str:
        """工具名称（英文），用于 LLM function calling。必须全局唯一。"""
        return "get_local_time"

    @property
    def description(self) -> str:
        """工具描述（中文），告诉 LLM 这个工具的功能和使用场景。"""
        return (
            "查询指定城市或时区的当前日期和时间，"
            "用于旅行规划中的时差判断和行程时间安排。"
        )

    @property
    def parameters(self) -> Dict[str, Any]:
        """
        JSON Schema 参数定义。
        支持类型：string, number, integer, boolean, array, object
        """
        return {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "城市名称，如 '东京'、'纽约'、'伦敦'",
                },
            },
            "required": ["city"],
        }

    def _execute(self, city: str = "") -> Dict[str, Any]:
        """
        执行实际逻辑。

        参数名和类型必须与 parameters 中定义的 properties 一致。
        返回格式建议直接返回 {"status": "success", "data": {...}}
        或 {"status": "error", "error": {"code": "...", "message": "..."}}
        —— BaseTool.execute() 会自动包装。
        """
        # TODO: 在此处实现真实逻辑（API调用、数据库查询等）
        # 示例：返回模拟数据
        now = datetime.now()
        return {
            "status": "success",
            "data": {
                "city": city,
                "current_time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "timezone": "Asia/Shanghai (mock)",
                "note": f"这是模拟数据，你可以编辑 skills/template.py 添加真实逻辑",
            },
        }

    def _provider_name(self) -> str:
        """可选覆盖：返回数据提供方名称，记录在执行元数据中。"""
        return "template"
