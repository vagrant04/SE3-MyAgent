"""
技能: local_events — 查询目标城市的近期活动、节日、展览信息
"""
from tools.base import BaseTool
from typing import Any, Dict
from datetime import date


class LocalEventsSkill(BaseTool):
    """查询指定城市的近期活动信息"""

    @property
    def name(self) -> str:
        return "search_local_events"

    @property
    def description(self) -> str:
        return (
            "查询指定城市在特定日期附近的当地活动、节日庆典、展览演出等信息。"
            "用于旅行规划时确认目的地是否有特别的节庆活动可以参与。"
        )

    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "城市名称，如'杭州'、'上海'",
                },
                "date": {
                    "type": "string",
                    "description": "目标日期（YYYY-MM-DD），默认为今天",
                },
            },
            "required": ["city"],
        }

    def _execute(self, city: str, date: str = "") -> Dict[str, Any]:
        # 城市活动数据库（模拟数据）
        events_db = {
            "杭州": [
                {"name": "西湖荷花节", "date_range": "2026-06-20 ~ 2026-08-31", "type": "节庆", "venue": "西湖风景区", "price": "免费", "rating": 4.8},
                {"name": "宋城千古情", "date_range": "常年", "type": "演出", "venue": "宋城景区", "price": "320元", "rating": 4.7},
                {"name": "中国国际动漫节", "date_range": "2026-04-28 ~ 2026-05-03", "type": "展览", "venue": "杭州国际博览中心", "price": "50-150元", "rating": 4.5},
                {"name": "印象西湖", "date_range": "2026-03-15 ~ 2026-11-30", "type": "演出", "venue": "西湖岳湖景区", "price": "260元", "rating": 4.6},
                {"name": "龙井茶文化节", "date_range": "2026-04-01 ~ 2026-05-15", "type": "节庆", "venue": "龙井村", "price": "免费", "rating": 4.4},
            ],
            "上海": [
                {"name": "上海国际电影节", "date_range": "2026-06-14 ~ 2026-06-23", "type": "节庆", "venue": "上海大剧院等", "price": "60-200元", "rating": 4.9},
                {"name": "上海迪士尼烟花秀", "date_range": "常年（每晚）", "type": "演出", "venue": "上海迪士尼乐园", "price": "含门票", "rating": 4.8},
                {"name": "外滩灯光秀", "date_range": "常年（每晚）", "type": "观光", "venue": "外滩", "price": "免费", "rating": 4.7},
            ],
            "北京": [
                {"name": "故宫博物院特展", "date_range": "常年", "type": "展览", "venue": "故宫博物院", "price": "60元", "rating": 4.9},
                {"name": "国家大剧院演出季", "date_range": "常年", "type": "演出", "venue": "国家大剧院", "price": "100-500元", "rating": 4.8},
            ],
            "成都": [
                {"name": "成都国际美食节", "date_range": "2026-09-15 ~ 2026-10-07", "type": "节庆", "venue": "成都世纪城", "price": "免费入场", "rating": 4.6},
                {"name": "川剧变脸秀", "date_range": "常年", "type": "演出", "venue": "锦里古街", "price": "80-180元", "rating": 4.5},
            ],
        }

        city_events = events_db.get(city, [])
        if not city_events:
            return {
                "status": "success",
                "data": {
                    "city": city,
                    "events": [],
                    "tip": f"暂无{city}的活动数据。你可以编辑 skills/local_events.py 添加更多城市的活动信息，或接入真实的 Events API。",
                },
            }

        return {
            "status": "success",
            "data": {
                "city": city,
                "total": len(city_events),
                "events": city_events,
            },
        }

    def _provider_name(self) -> str:
        return "local_events_mock"
