"""
WebSearchTool — 通用网络搜索工具

支持多种搜索后端（通过 WEB_SEARCH_PROVIDER 环境变量切换）:
- bing_web: 直接抓取 Bing 网页搜索结果，无需 Key 零注册，国内可直连，默认方案
- bing: Bing Search API（Azure），高质量，需 API Key
- duckduckgo: DuckDuckGo 搜索，免费无 API Key（需代理）
- brave: Brave Search API，$5/月免费额度
- serper: Serper.dev API，Google 搜索结果
- searxng: 公网 SearXNG 实例聚合搜索，免费无 Key（需代理或自建实例）
- mock: 返回模拟数据，用于开发和测试

配置项 (在 .env 中):
  WEB_SEARCH_PROVIDER=bing_web       # 搜索服务商
  BING_SEARCH_KEY=                  # Bing Search API Key（使用 bing provider 时才需要）
  SEARXNG_INSTANCE=                 # 自定义 SearXNG 实例地址（可选）
  BRAVE_SEARCH_KEY=                 # Brave Search API Key
  SERPER_KEY=                       # Serper.dev API Key
"""

from __future__ import annotations

import html as _html
import os
from typing import Any

import httpx

from tools.base import BaseTool


class WebSearchTool(BaseTool):
    """通用网络搜索"""

    def __init__(self) -> None:
        self._mock = os.getenv("MOCK_MODE", "false").lower() == "true"
        self._provider = os.getenv("WEB_SEARCH_PROVIDER", "bing_web").lower()
        self._searxng_instance = os.getenv("SEARXNG_INSTANCE", "").strip()
        if self._mock:
            self._provider = "mock"

        # 公网 SearXNG 实例列表（按优先级，自动选择一个可用的）
        self._searxng_fallbacks = [
            "https://search.bus-hit.me",
            "https://searx.be",
            "https://search.sapti.me",
            "https://search.privacyguides.net",
            "https://searx.tiekoetter.com",
        ]

    @property
    def name(self) -> str:
        return "web_search"

    @property
    def description(self) -> str:
        return (
            "在互联网上搜索旅行相关信息：景点最新动态、餐厅推荐、酒店评价、"
            "当地活动、交通攻略、签证政策、天气趋势等。"
            "当用户询问的信息超出内置工具能力范围时（如'最近新开的店'、"
            "'某地的节庆活动'、'当地特色美食推荐'），使用此工具进行搜索。"
            "返回结果包含标题、摘要和 URL，可选择抓取感兴趣的 URL 获取详细内容。"
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜索关键词，建议包含地点+主题，如'东京2026新开拉面店'",
                },
                "count": {
                    "type": "integer",
                    "description": "返回结果数量，默认5，最大10",
                },
            },
            "required": ["query"],
        }

    def _execute(self, query: str = "", count: int = 5) -> dict[str, Any]:
        if not query.strip():
            return self.error_response("INVALID_PARAM", "搜索关键词不能为空")

        count = max(1, min(count, 10))

        if self._provider == "bing_web":
            return self._search_bing_web(query, count)
        elif self._provider == "bing":
            return self._search_bing(query, count)
        elif self._provider == "searxng":
            return self._search_searxng(query, count)
        elif self._provider == "duckduckgo":
            return self._search_duckduckgo(query, count)
        elif self._provider == "brave":
            return self._search_brave(query, count)
        elif self._provider == "serper":
            return self._search_serper(query, count)
        elif self._provider == "mock":
            return self._search_mock(query, count)
        else:
            return self.error_response(
                "UNKNOWN_PROVIDER",
                f"未知的搜索服务商: {self._provider}。可选: searxng, duckduckgo, brave, serper, mock",
            )

    # ── Bing Web 抓取（零 Key、零注册） ─────────────────────────────────

    def _search_bing_web(self, query: str, count: int) -> dict[str, Any]:
        """
        直接抓取 Bing 网页搜索结果页 HTML，解析出标题+链接+摘要。
        不需要 API Key，不需要注册，国内可直连。
        """
        import re

        # 判断查询语言：英文/ASCII 用 en-US，中文用 zh-CN
        ascii_chars = sum(1 for c in query if ord(c) < 128)
        is_english_query = ascii_chars / max(len(query), 1) > 0.7
        mkt = "en-US" if is_english_query else "zh-CN"

        try:
            resp = httpx.get(
                "https://www.bing.com/search",
                params={"q": query, "count": count, "mkt": mkt, "setlang": mkt[:2]},
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/125.0.0.0 Safari/537.36"
                    ),
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
                timeout=12.0,
                follow_redirects=True,
            )
            resp.raise_for_status()
            html = resp.text
        except httpx.RequestError as e:
            return self.error_response("NETWORK_ERROR", f"访问 Bing 失败: {e}。bing_web 提供商会直接抓取 Bing 网页搜索结果，无需 Key。如果持续失败，可能是当前网络环境无法访问 bing.com。")

        # 解析搜索结果
        # Bing 网页版的搜索结果在 <li class="b_algo"> 中
        # 标题: <h2><a href="...">title</a></h2>
        # 摘要: <p> 或 <div class="b_caption">
        results: list[dict] = []

        # 方法1: 用正则提取每个 b_algo 块
        algo_pattern = re.compile(
            r'<li\s+class="b_algo"[^>]*>(.*?)</li>',
            re.DOTALL,
        )
        # 标题在 <h2> 标签内的 <a> 中
        h2_link_pattern = re.compile(
            r'<h2[^>]*>.*?<a\s+(?:[^>]*\s)?href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE,
        )
        # 备选: 非 h2 包裹的 a 标签
        any_link_pattern = re.compile(
            r'<a\s+(?:[^>]*\s)?href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE,
        )
        snippet_pattern = re.compile(
            r'<(?:p|div)\s+class="(?:b_lineclamp[^"]*|b_caption[^"]*)"[^>]*>(.*?)</(?:p|div)>',
            re.DOTALL,
        )
        strip_tags = re.compile(r'<[^>]+>')

        for algo_match in algo_pattern.finditer(html):
            if len(results) >= count:
                break
            block = algo_match.group(1)

            # 先尝试从 <h2> 中提取
            link_match = h2_link_pattern.search(block)
            if not link_match:
                link_match = any_link_pattern.search(block)
            if not link_match:
                continue
            url = link_match.group(1)
            if not url.startswith("http"):
                continue
            # 跳过 Bing 自己的链接
            if any(skip in url for skip in ["bing.com", "microsoft.com", "go.microsoft.com"]):
                continue

            # 从 <a> 标签中提取纯文本标题
            raw_title = strip_tags.sub("", link_match.group(2)).strip()
            raw_title = _html.unescape(raw_title)
            # 标题通常以 › 结尾的路径形式出现，取其最右边的有意义文本
            if "›" in raw_title:
                # 如 "baidu.com › item › 杭州" → 取最后一段
                parts = [p.strip() for p in raw_title.split("›")]
                title = parts[-1] if parts[-1] else (parts[-2] if len(parts) >= 2 else raw_title)
            else:
                title = raw_title

            if not title or len(title) < 2:
                continue
            # 跳过 Bing 自己的链接
            if "bing.com" in url or "microsoft.com/bing" in url:
                continue

            # 提取摘要
            snippet = ""
            snip_match = snippet_pattern.search(block)
            if snip_match:
                snippet = strip_tags.sub("", snip_match.group(1)).strip()
                snippet = _html.unescape(snippet)
            if not snippet:
                # 备选: 取 block 中所有 <p> 文本
                paras = re.findall(r"<p[^>]*>(.*?)</p>", block, re.DOTALL)
                texts = [strip_tags.sub("", p).strip() for p in paras]
                snippet = " ".join(t for t in texts if t)

            results.append({
                "title": title,
                "url": url,
                "snippet": snippet[:500],
            })

        if not results:
            # 备选方案: 降级到简单解析
            # 匹配页面中所有 https:// 链接及其周围的描述文本
            simple_links = re.findall(
                r'<a\s+href="(https?://[^"]+)"[^>]*>(.*?)</a>',
                html,
                re.DOTALL,
            )
            for url, raw_title in simple_links:
                if len(results) >= count:
                    break
                title = strip_tags.sub("", raw_title).strip()
                if not title or not url.startswith("http"):
                    continue
                if any(skip in url for skip in ["bing.com", "microsoft.com", "go.microsoft.com"]):
                    continue
                if len(title) < 5:
                    continue
                results.append({
                    "title": title,
                    "url": url,
                    "snippet": "",
                })

        if not results:
            return self.error_response(
                "EMPTY_RESULTS",
                f"Bing 网页搜索未返回可解析的结果。可尝试: 1) 用英文关键词搜索 2) 设置 WEB_SEARCH_PROVIDER=bing 并配置 BING_SEARCH_KEY",
            )

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": len(results),
                "results": results,
                "provider": "bing_web (free, no key)",
            },
        }

    # ── Bing Search (Azure) ───────────────────────────────────────────

    def _search_bing(self, query: str, count: int) -> dict[str, Any]:
        """
        Bing Web Search API (Azure)。
        国内可直连，免费层 1000 次/月。
        注册: https://portal.azure.com → 创建 Bing Search 资源 → 复制 Key
        """
        api_key = os.getenv("BING_SEARCH_KEY", "")
        if not api_key:
            return self.error_response(
                "INVALID_KEY",
                "未配置 BING_SEARCH_KEY 环境变量。免费获取: portal.azure.com → 创建 Bing Search v7 资源 → Keys → 复制 Key1",
            )

        try:
            resp = httpx.get(
                "https://api.bing.microsoft.com/v7.0/search",
                params={"q": query, "count": count, "mkt": "zh-CN"},
                headers={"Ocp-Apim-Subscription-Key": api_key},
                timeout=12.0,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                return self.error_response("INVALID_KEY", "Bing Search API Key 无效")
            if e.response.status_code == 403:
                return self.error_response("ACCESS_DENIED", "Bing Search API Key 权限不足或配额已用完")
            return self.error_response("SEARCH_ERROR", f"Bing Search 请求失败 (HTTP {e.response.status_code}): {e}")
        except httpx.RequestError as e:
            return self.error_response("NETWORK_ERROR", f"网络请求失败: {e}")

        results = []
        for r in data.get("webPages", {}).get("value", [])[:count]:
            results.append({
                "title": r.get("name", ""),
                "url": r.get("url", ""),
                "snippet": r.get("snippet", ""),
            })

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": len(results),
                "results": results,
            },
        }

    # ── SearXNG ───────────────────────────────────────────────────────

    def _search_searxng(self, query: str, count: int) -> dict[str, Any]:
        """
        通过公网 SearXNG 实例搜索。
        自动尝试多个实例，取第一个可用的结果。
        SearXNG 聚合 Google、Bing、Wikipedia 等多引擎结果。
        """
        import httpx

        # 构建实例列表：用户自定义的优先
        instances = []
        if self._searxng_instance:
            instances.append(self._searxng_instance)
        instances.extend(self._searxng_fallbacks)

        last_error = None
        for instance in instances:
            try:
                url = f"{instance.rstrip('/')}/search"
                resp = httpx.get(
                    url,
                    params={"q": query, "format": "json", "categories": "general"},
                    headers={"Accept": "application/json", "User-Agent": "TravelAgent/1.0"},
                    timeout=12.0,
                )
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                last_error = str(e)
                continue

            raw_results = data.get("results", [])
            if not raw_results:
                last_error = f"{instance} 返回空结果"
                continue

            results = []
            for r in raw_results[:count]:
                results.append({
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": (r.get("content", "") or r.get("snippet", ""))[:500],
                    "engine": ", ".join(r.get("engines", [])),
                })

            return {
                "status": "success",
                "data": {
                    "query": query,
                    "total": len(results),
                    "results": results,
                    "provider": f"searxng ({instance})",
                },
            }

        return self.error_response(
            "SEARCH_ERROR",
            f"所有 SearXNG 实例均不可用。最后的错误: {last_error}。"
            "可尝试设置 SEARXNG_INSTANCE 指向你的私有实例。",
        )

    # ── DuckDuckGo ────────────────────────────────────────────────────

    def _search_duckduckgo(self, query: str, count: int) -> dict[str, Any]:
        # 优先使用新版 ddgs 库，回退到旧版 duckduckgo_search
        DDGS = None
        try:
            from ddgs import DDGS  # 新版库名
        except ImportError:
            try:
                from duckduckgo_search import DDGS  # 旧版兼容
            except ImportError:
                return self.error_response(
                    "MISSING_DEPENDENCY",
                    "需要安装 ddgs 库: pip install ddgs",
                )

        try:
            with DDGS() as ddgs:
                raw = list(ddgs.text(query, max_results=count))
        except Exception as e:
            return self.error_response(
                "SEARCH_ERROR",
                f"DuckDuckGo 搜索失败: {e}。提示：DuckDuckGo 在中国大陆可能需要代理。可尝试设置 WEB_SEARCH_PROVIDER=brave 并配置 BRAVE_SEARCH_KEY。",
            )

        results = []
        for r in raw:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("href", ""),
                "snippet": r.get("body", ""),
            })

        if not results:
            return {
                "status": "success",
                "data": {
                    "query": query,
                    "total": 0,
                    "results": [],
                    "note": "未找到相关结果，建议更换关键词或用英文搜索",
                },
            }

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": len(results),
                "results": results,
            },
        }

    # ── Brave Search ──────────────────────────────────────────────────

    def _search_brave(self, query: str, count: int) -> dict[str, Any]:
        api_key = os.getenv("BRAVE_SEARCH_KEY", "")
        if not api_key:
            return self.error_response(
                "INVALID_KEY",
                "未配置 BRAVE_SEARCH_KEY 环境变量。免费申请: https://brave.com/search/api/",
            )

        try:
            resp = httpx.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": count},
                headers={
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip",
                    "X-Subscription-Token": api_key,
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                return self.error_response("INVALID_KEY", "Brave Search API Key 无效")
            if e.response.status_code == 429:
                return self.error_response("RATE_LIMITED", "Brave Search 免费额度已用完，请下月再试或切换到 duckduckgo")
            return self.error_response("SEARCH_ERROR", f"Brave Search 请求失败 (HTTP {e.response.status_code})")
        except httpx.RequestError as e:
            return self.error_response("NETWORK_ERROR", f"网络请求失败: {e}")

        results = []
        web_results = data.get("web", {}).get("results", [])
        for r in web_results[:count]:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("description", ""),
            })

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": len(results),
                "results": results,
            },
        }

    # ── Serper (Google) ───────────────────────────────────────────────

    def _search_serper(self, query: str, count: int) -> dict[str, Any]:
        api_key = os.getenv("SERPER_KEY", "")
        if not api_key:
            return self.error_response(
                "INVALID_KEY",
                "未配置 SERPER_KEY 环境变量。免费申请: https://serper.dev",
            )

        try:
            resp = httpx.post(
                "https://google.serper.dev/search",
                json={"q": query, "num": count},
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                timeout=15.0,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (401, 403):
                return self.error_response("INVALID_KEY", "Serper API Key 无效")
            return self.error_response("SEARCH_ERROR", f"Serper 请求失败 (HTTP {e.response.status_code})")
        except httpx.RequestError as e:
            return self.error_response("NETWORK_ERROR", f"网络请求失败: {e}")

        results = []
        for r in data.get("organic", [])[:count]:
            results.append({
                "title": r.get("title", ""),
                "url": r.get("link", ""),
                "snippet": r.get("snippet", ""),
            })

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": len(results),
                "results": results,
            },
        }

    # ── Mock ──────────────────────────────────────────────────────────

    def _search_mock(self, query: str, count: int) -> dict[str, Any]:
        """返回模拟搜索结果，用于开发测试"""
        city = "东京" if "东京" in query else ("上海" if "上海" in query else query[:6])
        topic = query.replace(city, "").strip() or "旅游推荐"

        mock_results = [
            {
                "title": f"{city}{topic} — 2026年最新攻略 [携程]",
                "url": f"https://www.ctrip.com/search?q={city}{topic}",
                "snippet": f"携程旅行网提供{city}最新{topic}攻略：景点推荐、门票价格、游玩路线...",
            },
            {
                "title": f"【马蜂窝】{city}{topic}必去清单·本地人推荐",
                "url": f"https://www.mafengwo.cn/search/{city}",
                "snippet": f"马蜂窝用户分享{city}小众{topic}打卡地，避开人流的秘密路线...",
            },
            {
                "title": f"{city}{topic}最新资讯 — 小红书",
                "url": f"https://www.xiaohongshu.com/search/{city}",
                "snippet": f"小红书达人推荐{city}2026年新开{topic}，人均消费+真实评价...",
            },
            {
                "title": f"TripAdvisor: {city} Top {topic} Attractions 2026",
                "url": f"https://www.tripadvisor.com/Search?q={city}+{topic}",
                "snippet": f"Top-rated {topic} in {city} with reviews, photos, and price comparisons...",
            },
            {
                "title": f"{city}{topic}交通指南 — 穷游网",
                "url": f"https://www.qyer.com/search/{city}",
                "snippet": f"穷游网整理{city}{topic}交通信息：地铁线路、巴士时刻表、打车费用参考...",
            },
        ]

        return {
            "status": "success",
            "data": {
                "query": query,
                "total": min(count, len(mock_results)),
                "results": mock_results[:count],
                "_mock": True,
            },
        }

    def _provider_name(self) -> str:
        return self._provider
