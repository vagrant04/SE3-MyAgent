"""
工具层入口
自动注册所有工具（内置 + 用户上传），提供统一的工具列表供Agent核心使用
"""
from .base import BaseTool
from .attraction import AttractionSearchTool
from .weather import WeatherQueryTool, set_mock_weather_scenario
from .transport import TransportDistanceTool
from .budget import BudgetCurrencyTool, ExchangeRateTool


def _get_builtin_tools() -> list[BaseTool]:
    """返回内置工具的实例列表"""
    return [
        AttractionSearchTool(),
        WeatherQueryTool(),
        TransportDistanceTool(),
        BudgetCurrencyTool(),
        ExchangeRateTool(),
    ]


def get_builtin_tool_names() -> set[str]:
    """返回所有内置工具的名称集合（不含动态技能）"""
    return {t.name for t in _get_builtin_tools()}


def get_all_tools() -> list[BaseTool]:
    """返回所有已注册工具的实例列表（内置 + 用户上传技能）"""
    tools = _get_builtin_tools()
    try:
        from skill_manager import get_skill_manager
        dynamic = get_skill_manager().get_dynamic_tools()
        tools = tools + dynamic
    except Exception:
        # 技能目录损坏或加载失败时优雅降级，不影响内置工具
        pass
    return tools


def get_tool_by_name(name: str) -> BaseTool | None:
    """按名称查找工具"""
    for tool in get_all_tools():
        if tool.name == name:
            return tool
    return None


__all__ = [
    "BaseTool",
    "AttractionSearchTool",
    "WeatherQueryTool",
    "TransportDistanceTool",
    "BudgetCurrencyTool",
    "ExchangeRateTool",
    "get_all_tools",
    "get_tool_by_name",
    "get_builtin_tool_names",
    "set_mock_weather_scenario",
]
