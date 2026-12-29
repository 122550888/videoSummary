import re
import subprocess
from pathlib import Path
from app.downloaders.base import BaseDownloader

SCREENSHOT_RE = re.compile(
    r"\*?\[Screenshot:(\d{1,2}(?::\d{2}){1,2}|\d+s)\]",
    re.IGNORECASE,
)
LINK_RE = re.compile(r"(?<!\!)\[(\d{1,2}(?::\d{2}){1,2}|\d+s)\](?!\()")


def parse_timestamp_to_seconds(ts: str) -> int:
    """支持 '01:25'、'01:02:03' 和 '85s' 三种格式。"""
    ts = ts.strip().lower()
    if ts.endswith("s"):
        return max(0, int(ts[:-1]))
    parts = [int(p) for p in ts.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 0


def has_screenshot_markers(markdown: str) -> bool:
    return bool(SCREENSHOT_RE.search(markdown))


def capture_frame(video_path: Path, seconds: int, output_path: Path) -> bool:
    """调用 FFmpeg 快速 Seek 截取单帧 JPG。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss", str(max(0, seconds)),   # -ss 放 -i 前面：关键帧快速跳转
        "-i", str(video_path),
        "-frames:v", "1",
        "-q:v", "3",
        str(output_path),
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=30,
        )
        return res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0
    except Exception as exc:
        print(f"[ffmpeg] 截图失败 ({seconds}s): {exc}")
        return False


def inject_screenshots(
    markdown: str,
    video_path: Path,
    task_id: str,
    screenshots_root: Path,
    public_base_url: str,
    duration: float | None = None,
    max_shots: int = 8,
) -> tuple[str, list[str]]:
    """将 *[Screenshot:MM:SS] 替换为真实截帧 Markdown 图片。"""
    task_dir = screenshots_root / task_id
    base = public_base_url.rstrip("/")
    saved_urls: list[str] = []
    counter = 0

    def _replace(match: re.Match) -> str:
        nonlocal counter
        if counter >= max_shots:
            return ""
        ts = match.group(1)
        sec = parse_timestamp_to_seconds(ts)
        if duration and duration > 1:
            sec = min(sec, int(duration) - 1)

        counter += 1
        filename = f"shot_{counter}_{sec}s.jpg"
        out_path = task_dir / filename
        if capture_frame(video_path, sec, out_path):
            img_url = f"{base}/static/screenshots/{task_id}/{filename}"
            saved_urls.append(img_url)
            return f"\n\n![关键帧 {ts}]({img_url})\n\n"
        return f"\n\n*(截图失败: {ts})*\n\n"

    updated = SCREENSHOT_RE.sub(_replace, markdown)
    return updated, saved_urls


def format_timestamp_links(
    markdown: str,
    downloader: BaseDownloader,
    webpage_url: str,
) -> str:
    """将 [MM:SS] 替换为可点击跳转原视频指定秒数的 Markdown 链接。"""
    def _replace(match: re.Match) -> str:
        ts = match.group(1)
        sec = parse_timestamp_to_seconds(ts)
        url = downloader.build_timestamp_url(webpage_url, sec)
        return f"[{ts}]({url})"

    return LINK_RE.sub(_replace, markdown)


def cleanup_file(path: Path | None) -> None:
    if path and path.exists():
        try:
            path.unlink()
        except OSError as exc:
            print(f"[cleanup] 删除临时文件失败 {path}: {exc}")