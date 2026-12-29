from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
import os
import re
import yt_dlp


@dataclass
class VideoMeta:
    video_id: str
    title: str
    platform: str
    webpage_url: str
    duration: float | None = None


_TIME_RE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _to_seconds(h: str | None, m: str, s: str, ms: str) -> float:
    hours = int(h) if h else 0
    return round(hours * 3600 + int(m) * 60 + int(s) + int(ms) / 1000, 1)


def parse_vtt_or_srt(content: str) -> list[dict]:
    """将 VTT / SRT 字幕统一转换为与 faster-whisper 相同的 [{start, end, text}] 结构。"""
    segments: list[dict] = []
    blocks = re.split(r"\r?\n\r?\n+", content.strip())

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue

        time_idx = next((i for i, ln in enumerate(lines) if _TIME_RE.search(ln)), None)
        if time_idx is None:
            continue

        m = _TIME_RE.search(lines[time_idx])
        start = _to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))

        raw_text = " ".join(lines[time_idx + 1 :])
        text = _TAG_RE.sub("", raw_text).strip()
        if not text:
            continue

        # 自动字幕（尤其是 YouTube VTT）常有相邻行重复，做一次简单去重
        if segments and segments[-1]["text"] == text:
            segments[-1]["end"] = max(segments[-1]["end"], end)
            continue

        segments.append({"start": start, "end": end, "text": text})

    return segments


class BaseDownloader(ABC):
    platform: str = "unknown"
    preferred_sub_langs: tuple[str, ...] = ("zh-CN", "zh-Hans", "zh", "zh-Hant", "en")
    excluded_sub_langs: tuple[str, ...] = ()

    def extra_ydl_opts(self) -> dict:
        """子类可覆盖以注入 Cookie / 请求头等平台专属配置。"""
        return {}

    def _base_opts(self) -> dict:
        opts = {
            "no_color": True,
            "noplaylist": True,
            "quiet": True,
            "overwrites": False,
        }
        opts.update(self.extra_ydl_opts())
        return opts

    def get_meta(self, url: str) -> VideoMeta:
        with yt_dlp.YoutubeDL(self._base_opts()) as ydl:
            info = ydl.extract_info(url, download=False)
        return VideoMeta(
            video_id=str(info["id"]),
            title=info.get("title") or "untitled",
            platform=self.platform,
            webpage_url=info.get("webpage_url") or url,
            duration=info.get("duration"),
        )

    def _pick_subtitle_lang(self, info: dict) -> tuple[str | None, bool]:
        """优先选人工字幕，其次自动字幕；返回 (语言代码, 是否自动字幕)。"""
        for is_auto, key in ((False, "subtitles"), (True, "automatic_captions")):
            tracks = {
                lang: fmts
                for lang, fmts in (info.get(key) or {}).items()
                if lang not in self.excluded_sub_langs and fmts
            }
            if not tracks:
                continue

            for target in self.preferred_sub_langs:
                if target in tracks:
                    return target, is_auto

            # 退一步按前缀匹配（如 en-orig / zh-Hans-xxx）
            for target in self.preferred_sub_langs:
                prefix = target.split("-")[0]
                for lang in tracks:
                    if lang == prefix or lang.startswith(prefix + "-"):
                        return lang, is_auto

        return None, False

    def fetch_subtitles(self, url: str, out_dir: Path) -> list[dict] | None:
        """尝试抓取并解析字幕；拿不到或出错时返回 None，由上层降级走 Whisper。"""
        subs_dir = out_dir / "subs"
        subs_dir.mkdir(parents=True, exist_ok=True)

        try:
            with yt_dlp.YoutubeDL(self._base_opts()) as ydl:
                info = ydl.extract_info(url, download=False)

            lang, is_auto = self._pick_subtitle_lang(info)
            if not lang:
                return None

            video_id = str(info["id"])
            opts = {
                **self._base_opts(),
                "skip_download": True,
                "writesubtitles": not is_auto,
                "writeautomaticsub": is_auto,
                "subtitleslangs": [lang],
                "subtitlesformat": "vtt/srt/best",
                "outtmpl": str(subs_dir / "%(id)s.%(ext)s"),
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])

            candidates = [
                p for p in subs_dir.glob(f"{video_id}.{lang}.*")
                if p.suffix.lower() in (".vtt", ".srt") and p.stat().st_size > 0
            ]
            if not candidates:
                return None

            content = candidates[0].read_text(encoding="utf-8", errors="ignore")
            segments = parse_vtt_or_srt(content)
            return segments or None
        except Exception as exc:
            print(f"[{self.platform}] 字幕获取失败，将降级为音频转写: {exc}")
            return None

    def fetch_audio(self, url: str, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        opts = {
            **self._base_opts(),
            "format": "bestaudio/best[acodec!=none]/b",
            "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            audio_path = Path(ydl.prepare_filename(info))

        if not audio_path.exists() or audio_path.stat().st_size == 0:
            raise RuntimeError(f"下载文件不存在或为空: {audio_path}")
        if info.get("acodec") == "none":
            raise RuntimeError("该视频不包含音轨，无法进行语音转写")
        return audio_path

    def fetch_video(self, url: str, out_dir: Path) -> Path:
        """按需下载低清视频流（仅用于 FFmpeg 截图，截完即删）。"""
        out_dir.mkdir(parents=True, exist_ok=True)
        opts = {
            **self._base_opts(),
            # 截图不需要高码率或音轨，优先 <=480p 单文件 mp4
            "format": "best[height<=480][ext=mp4]/best[height<=480]/bestvideo[height<=480]/worst",
            "outtmpl": str(out_dir / "%(id)s_video.%(ext)s"),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            video_path = Path(ydl.prepare_filename(info))

        if not video_path.exists() or video_path.stat().st_size == 0:
            raise RuntimeError(f"视频文件下载失败或为空: {video_path}")
        return video_path

    @abstractmethod
    def build_timestamp_url(self, webpage_url: str, seconds: int) -> str:
        """为 v0.3b 的时间跳转链接预留统一接口。"""