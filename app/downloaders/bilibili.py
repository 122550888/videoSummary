import os
from app.downloaders.base import BaseDownloader


class BilibiliDownloader(BaseDownloader):
    platform = "bilibili"
    preferred_sub_langs = ("zh-CN", "zh-Hans", "ai-zh", "zh", "zh-Hant", "en")
    # 关键：排除 B 站弹幕轨道，避免误把弹幕当字幕
    excluded_sub_langs = ("danmaku",)

    def extra_ydl_opts(self) -> dict:
        cookie = os.getenv("BILI_COOKIE", "").strip()
        if cookie:
            return {"http_headers": {"Cookie": cookie}}
        return {}

    def build_timestamp_url(self, webpage_url: str, seconds: int) -> str:
        sep = "&" if "?" in webpage_url else "?"
        return f"{webpage_url}{sep}t={max(0, int(seconds))}"