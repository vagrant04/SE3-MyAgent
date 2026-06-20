"""
WebFetchTool — 网页内容提取工具

从指定 URL 提取可读的正文内容，去除广告、导航、侧栏等噪声。

底层使用 trafilatura 库（CJK 最优），支持输出 Markdown 格式。
失败时返回明确的错误信息。

配置项 (在 .env 中):
  WEB_FETCH_PROVIDER=trafilatura   # trafilatura | mock
"""

from __future__ import annotations

import os
from typing import Any

from tools.base import BaseTool


class WebFetchTool(BaseTool):
    """网页内容抓取和提取"""

    def __init__(self) -> None:
        self._mock = os.getenv("MOCK_MODE", "false").lower() == "true"
        self._provider = os.getenv("WEB_FETCH_PROVIDER", "trafilatura").lower()
        if self._mock:
            self._provider = "mock"
        self._max_content_chars = 3000  # 限制长度，避免超出 token 预算

    @property
    def name(self) -> str:
        return "web_fetch"

    @property
    def description(self) -> str:
        return (
            "抓取指定网页 URL 的正文内容，提取为纯文本/Markdown 格式。"
            "用于从搜索结果中选择感兴趣的链接，获取详细内容。"
            "自动去除广告、导航栏、侧栏等无关内容，只保留核心正文。"
            "适合抓取旅行攻略、餐厅评价、景点介绍、交通指南等页面。"
            "返回内容长度限制为 3000 字符。"
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "format": "uri",
                    "description": "要抓取的网页 URL，必须是完整的 http/https 地址",
                },
            },
            "required": ["url"],
        }

    def _execute(self, url: str = "") -> dict[str, Any]:
        if not url.strip():
            return self.error_response("INVALID_PARAM", "URL 不能为空")

        url = url.strip()

        # 基本校验
        if not url.startswith(("http://", "https://")):
            return self.error_response("INVALID_PARAM", f"URL 必须以 http:// 或 https:// 开头，当前: {url}")

        if self._provider == "trafilatura":
            return self._fetch_trafilatura(url)
        elif self._provider == "mock":
            return self._fetch_mock(url)
        else:
            return self.error_response(
                "UNKNOWN_PROVIDER",
                f"未知的抓取服务商: {self._provider}。可选: trafilatura, mock",
            )

    # ── Trafilatura ───────────────────────────────────────────────────

    def _fetch_trafilatura(self, url: str) -> dict[str, Any]:
        try:
            import trafilatura
        except ImportError:
            return self.error_response(
                "MISSING_DEPENDENCY",
                "需要安装 trafilatura 库: pip install trafilatura",
            )

        try:
            downloaded = trafilatura.fetch_url(url)
        except Exception as e:
            return self.error_response("FETCH_ERROR", f"下载网页失败: {e}")

        if downloaded is None:
            return self.error_response(
                "FETCH_ERROR",
                f"无法下载该网页内容。可能原因：网站屏蔽、网络不通、URL 无效。请尝试其他链接。",
            )

        try:
            text = trafilatura.extract(
                downloaded,
                output_format="markdown",
                include_links=True,
                include_images=False,
                favor_recall=True,
            )
        except Exception as e:
            return self.error_response("EXTRACT_ERROR", f"提取正文失败: {e}")

        if not text or not text.strip():
            return self.error_response(
                "EMPTY_CONTENT",
                f"网页下载成功但未提取到正文内容。该页面可能是纯图片/Javascript 渲染页面，请尝试其他链接。",
            )

        # 提取标题
        title = ""
        try:
            title = trafilatura.extract(
                downloaded,
                output_format="txt",
                include_links=False,
                include_images=False,
                favor_recall=False,
            )
            title = (title or "").split("\n")[0][:100] if title else ""
        except Exception:
            pass

        full_text = text.strip()
        truncated = len(full_text) > self._max_content_chars
        content = full_text[:self._max_content_chars]
        if truncated:
            content += f"\n\n...(内容已截断，共 {len(full_text)} 字符，显示前 {self._max_content_chars} 字符)"

        return {
            "status": "success",
            "data": {
                "url": url,
                "title": title or "(未提取到标题)",
                "content": content,
                "length": len(full_text),
                "truncated": truncated,
            },
        }

    # ── Mock ──────────────────────────────────────────────────────────

    def _fetch_mock(self, url: str) -> dict[str, Any]:
        """返回模拟的网页内容"""
        # 根据 URL 关键词生成看起来合理的内容
        if "tokyo" in url.lower() or "东京" in url:
            title = "2026年东京旅游全攻略"
            content = (
                "## 2026年东京旅游全攻略\n\n"
                "### 🗼 必去景点\n"
                "- **浅草寺**：免费参观，建议清晨7点前到达避开人流，雷门+仲见世通商店街是经典路线\n"
                "- **涩谷Sky**：门票2000日元，黄昏时段最热门，需提前2周在官网预约\n"
                "- **teamLab Planets**：门票3200日元，沉浸式数字艺术体验，2026年新增展区\n\n"
                "### 🍣 美食推荐\n"
                "- **筑地场外市场**：寿司大、大和寿司排队1-2小时，预算3000-5000日元\n"
                "- **新宿思い出横丁**：昭和风小巷烧烤，人均2000日元\n"
                "- 2026年新开：银座「鮨 よしたけ」分店，omakase 15000日元起\n\n"
                "### 🚃 交通\n"
                "- Suica卡通用，地铁起步180日元\n"
                "- 成田机场→市区：Skyliner 2470日元/41分钟\n\n"
                "> 本文更新于2026年6月，信息可能有变动，请以实际为准。"
            )
        elif "shanghai" in url.lower() or "上海" in url:
            title = "上海周末漫步指南"
            content = (
                "## 上海周末漫步指南\n\n"
                "### 梧桐区Citywalk\n"
                "武康路-安福路-五原路三角区域是上海最值得步行探索的街区..."
            )
        else:
            title = f"网页内容 — {url[:50]}"
            content = (
                f"## 网页内容提取\n\n"
                f"这是从 {url} 提取的模拟正文内容。\n\n"
                f"在实际使用中，trafilatura 会自动提取网页的核心正文，"
                f"去除广告和导航等无关内容。\n\n"
                f"如需真实抓取，请设置 WEB_FETCH_PROVIDER=trafilatura。"
            )

        truncated = len(content) > self._max_content_chars
        if truncated:
            content = content[:self._max_content_chars] + "\n\n...(已截断)"

        return {
            "status": "success",
            "data": {
                "url": url,
                "title": title,
                "content": content,
                "length": len(content),
                "truncated": truncated,
                "_mock": True,
            },
        }

    def _provider_name(self) -> str:
        return self._provider
