"""Skill: 计算用户一次旅游各项活动的预算，生成一个表格，输出到md文档中。如果不确定用户的旅游规划请先确认用户的计划"""
from skill_core import FileBasedSkill


class BudgetCalcSkill(FileBasedSkill):
    skill_dir = "budget_calc"
