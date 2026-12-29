from pathlib import Path
import yt_dlp


def fetch_audio(url: str, out_dir: Path) -> tuple[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        # 优先拿纯音频流（m4a/webm），拿不到再退回带音轨的视频流
        "format": "bestaudio/best",
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "no_color": True,        # 避免报错信息带 ANSI 颜色乱码
        "noplaylist": True,      # 只下单个视频
        "overwrites": False,     # 已有完整文件时避免重复覆盖撞车
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        audio_path = Path(ydl.prepare_filename(info))

        if not audio_path.exists() or audio_path.stat().st_size == 0:
            raise RuntimeError(f"下载文件不存在或为空: {audio_path}")

        if info.get("acodec") == "none":
            raise RuntimeError("该视频不包含音轨，无法进行语音转写")

        return info.get("title", "untitled"), audio_path