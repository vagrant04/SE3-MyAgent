"""Skill: 东京旅游攻略，查找东京的旅游信息、天气信息和各种开销价格等，总结关键信息"""
from skill_core import FileBasedSkill


class TokyoTravelSkill(FileBasedSkill):
    skill_dir = "tokyo_travel"
