import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.db.sqlite import update_task
from app.downloaders import get_downloader
from app.gpt.summarizer import summarize
from app.services.events import task_completed, task_failed, transcription_finished
from app.services.media import (
    format_timestamp_links,
    has_screenshot_markers,
    inject_screenshots,
)
from app.services.task_store import TaskStatus, update_status
from app.services.transcript_ops import auto_correct as auto_correct_segments
from app.services.transcript_ops import to_md_transcript, to_srt
from app.transcriber.whisper import transcribe

WORK_DIR = Path("work")
SCREENSHOTS_DIR = WORK_DIR / "screenshots"
executor = ThreadPoolExecutor(max_workers=3)

_locks_guard = threading.Lock()
_video_locks: dict[str, threading.Lock] = {}


def get_video_lock(video_id: str) -> threading.Lock:
    with _locks_guard:
        if video_id not in _video_locks:
            _video_locks[video_id] = threading.Lock()
        return _video_locks[video_id]


def run_pipeline(
    task_id: str,
    video_url: str,
    style: str = "detailed",
    extras: str = "",
    enable_link: bool = True,
    enable_screenshot: bool = False,
    llm_config: dict | None = None,
    auto_correct: bool = False,
    export_srt: bool = True,
) -> None:
    temp_video: Path | None = None
    try:
        update_status(task_id, TaskStatus.PARSING, "正在解析视频元信息...")
        update_task(task_id, status=TaskStatus.PARSING.value)
        downloader = get_downloader(video_url)
        meta = downloader.get_meta(video_url)
        update_task(
            task_id,
            video_id=meta.video_id,
            platform=meta.platform,
            title=meta.title,
        )

        cache_path = WORK_DIR / f"{meta.video_id}.transcript.json"
        segments: list[dict] | None = None
        transcript_source = ""

        with get_video_lock(meta.video_id):
            if cache_path.exists():
                segments = json.loads(cache_path.read_text(encoding="utf-8"))
                transcript_source = "cache"

            if not segments:
                update_status(task_id, TaskStatus.PARSING, f"正在尝试获取 {meta.platform} 字幕...")
                segments = downloader.fetch_subtitles(video_url, WORK_DIR)
                if segments:
                    transcript_source = "subtitle"
                    cache_path.write_text(
                        json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
                    )

            if not segments:
                update_status(task_id, TaskStatus.DOWNLOADING, "未获取到字幕，正在降级下载音频...")
                update_task(task_id, status=TaskStatus.DOWNLOADING.value)
                audio_path = downloader.fetch_audio(video_url, WORK_DIR)

                update_status(task_id, TaskStatus.TRANSCRIBING, "正在使用 faster-whisper 转写音频...")
                update_task(task_id, status=TaskStatus.TRANSCRIBING.value)
                segments = transcribe(
                    audio_path,
                    on_progress=lambda msg: update_status(task_id, TaskStatus.TRANSCRIBING, msg),
                )
                transcript_source = "whisper"
                cache_path.write_text(
                    json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                transcription_finished.send(
                    "pipeline", task_id=task_id, audio_path=audio_path
                )

        # 生成笔记前先用 asr-polish 做离线术语订正（同音/形近专业术语，零 LLM 调用）
        # 订正结果回写转录缓存并置标记，同一视频再次生成笔记时不重复校对
        corrected = False
        corrected_flag = WORK_DIR / f"{meta.video_id}.corrected.flag"
        if auto_correct and segments:
            if corrected_flag.exists():
                update_status(task_id, TaskStatus.PARSING, "转录缓存已订正，跳过重复校对")
            else:
                def _on_correct_progress(msg: str, prog: dict | None = None) -> None:
                    update_status(task_id, TaskStatus.PARSING, msg, progress=prog)

                segments = auto_correct_segments(
                    segments,
                    on_progress=_on_correct_progress,
                )
                corrected = True
                cache_path.write_text(
                    json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                corrected_flag.write_text("1", encoding="utf-8")

        subtitle_path = ""
        if export_srt and segments:
            subtitle_path = str(WORK_DIR / f"{task_id}.srt")
            Path(subtitle_path).write_text(to_srt(segments), encoding="utf-8")
            md_transcript = WORK_DIR / f"{task_id}.transcript.md"
            md_transcript.write_text(to_md_transcript(segments), encoding="utf-8")

        update_task(task_id, status=TaskStatus.SUMMARIZING.value, transcript_source=transcript_source)
        markdown, chunk_count, llm_stats = summarize(
            meta.title,
            segments,
            style=style,
            extras=extras,
            enable_link=enable_link,
            enable_screenshot=enable_screenshot,
            on_progress=lambda msg, prog: update_status(
                task_id, TaskStatus.SUMMARIZING, msg, progress=prog
            ),
            api_key=llm_config["api_key"] if llm_config else None,
            base_url=llm_config["base_url"] if llm_config else None,
            model=llm_config["model_name"] if llm_config else None,
        )

        update_status(
            task_id,
            TaskStatus.FORMATTING,
            "正在处理时间跳转链接与关键帧截图...",
            progress={**llm_stats, "phase": "formatting", "percent": 96},
        )
        screenshots: list[str] = []
        if enable_screenshot and has_screenshot_markers(markdown):
            temp_video = downloader.fetch_video(video_url, WORK_DIR)
            public_base = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8483")
            markdown, screenshots = inject_screenshots(
                markdown=markdown,
                video_path=temp_video,
                task_id=task_id,
                screenshots_root=SCREENSHOTS_DIR,
                public_base_url=public_base,
                duration=meta.duration,
            )

        if enable_link:
            markdown = format_timestamp_links(markdown, downloader, meta.webpage_url)

        update_status(
            task_id,
            TaskStatus.SAVING,
            "正在保存结果...",
            progress={**llm_stats, "phase": "saving", "percent": 99},
        )
        out_md = WORK_DIR / f"{task_id}.md"
        out_md.write_text(markdown, encoding="utf-8")

        model_used = llm_config["model_name"] if llm_config else os.getenv("LLM_MODEL", "")
        update_task(
            task_id,
            status=TaskStatus.SUCCESS.value,
            transcript_source=transcript_source,
            chunk_count=chunk_count,
            screenshots=screenshots,
            markdown_path=str(out_md),
            elapsed_sec=llm_stats["elapsed_sec"],
            error="",
        )
        update_status(
            task_id,
            TaskStatus.SUCCESS,
            f"生成完成（来源：{transcript_source}，模型：{model_used}，耗时：{llm_stats['elapsed_sec']}s）",
            progress={**llm_stats, "phase": "done", "percent": 100},
            result={
                "title": meta.title,
                "platform": meta.platform,
                "video_id": meta.video_id,
                "style": style,
                "model_name": model_used,
                "chunk_count": chunk_count,
                "transcript_source": transcript_source,
                "segment_count": len(segments),
                "screenshots": screenshots,
                "llm_stats": llm_stats,
                "markdown": markdown,
                "markdown_path": str(out_md),
                "subtitle_path": subtitle_path,
                "corrected": corrected,
            },
        )
        task_completed.send("pipeline", task_id=task_id, temp_video=temp_video)
    except Exception as exc:
        update_task(task_id, status=TaskStatus.FAILED.value, error=str(exc))
        update_status(task_id, TaskStatus.FAILED, "任务执行失败", error=str(exc))
        task_failed.send("pipeline", task_id=task_id, temp_video=temp_video, error=str(exc))