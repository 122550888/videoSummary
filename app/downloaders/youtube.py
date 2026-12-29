import os
from pathlib import Path
from app.downloaders.base import BaseDownloader


class YouTubeDownloader(BaseDownloader):
    platform = "youtube"
    preferred_sub_langs = ("zh-Hans", "zh-CN", "zh", "zh-Hant", "en", "en-orig")

    def extra_ydl_opts(self) -> dict:
        # 方式 1（Windows 最稳）：导出 cookies.txt 路径
        cookie_file = os.getenv("YT_COOKIE_FILE", "").strip()
        if cookie_file and Path(cookie_file).exists():
            return {"cookiefile": cookie_file}

        # 方式 2：直接从浏览器读取（firefox 最稳；Chrome/Edge 在 Windows 运行时会锁库）
        browser = os.getenv("YT_COOKIES_FROM_BROWSER", "").strip()
        if browser:
            return {"cookiesfrombrowser": (browser,)}

        return {}

    def build_timestamp_url(self, webpage_url: str, seconds: int) -> str:
        sep = "&" if "?" in webpage_url else "?"
        return f"{webpage_url}{sep}t={max(0, int(seconds))}s"