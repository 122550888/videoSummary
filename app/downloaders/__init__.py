from urllib.parse import urlparse
from app.downloaders.base import BaseDownloader
from app.downloaders.bilibili import BilibiliDownloader
from app.downloaders.youtube import YouTubeDownloader

_BILI_HOSTS = ("bilibili.com", "b23.tv")
_YT_HOSTS = ("youtube.com", "youtu.be")
_ALL_ALLOWED = _BILI_HOSTS + _YT_HOSTS


def _matches_host(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def validate_video_url(url: str) -> str:
    """校验 URL 合法性与域名白名单，阻止 SSRF（如 127.0.0.1 / 内网地址）。"""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()

    if parsed.scheme not in ("http", "https") or not _matches_host(host, _ALL_ALLOWED):
        raise ValueError(f"不支持的视频链接来源（当前支持 Bilibili / YouTube）: {url}")
    return cleaned


def get_downloader(url: str) -> BaseDownloader:
    host = (urlparse(url).hostname or "").lower()
    if _matches_host(host, _BILI_HOSTS):
        return BilibiliDownloader()
    if _matches_host(host, _YT_HOSTS):
        return YouTubeDownloader()
    raise ValueError(f"未找到匹配的下载器: {url}")