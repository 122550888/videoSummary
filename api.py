import os
from fastapi.staticfiles import StaticFiles
from media import (
    cleanup_file,
    format_timestamp_links,
    has_screenshot_markers,
    inject_screenshots,
)
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel

from downloaders import get_downloader, validate_video_url
from summarizer import summarize
from task_store import TaskStatus, read_status, update_status
from transcriber import transcribe
from fastapi.responses import FileResponse

WORK_DIR = Path("work")

executor = ThreadPoolExecutor(max_workers=3)


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    print("[startup] bilinote-mini API ready")
    yield
    executor.shutdown(wait=False)
    print("[shutdown] executor stopped")


# 如果你刚才安装了 fastapi-offline，把下面几行保留成你现在能打开 /docs 的版本即可
app = FastAPI(title="BiliNote Mini API", lifespan=lifespan, docs_url=None)

SCREENSHOTS_DIR = WORK_DIR / "screenshots"
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static/screenshots", StaticFiles(directory=SCREENSHOTS_DIR), name="screenshots")

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).parent / "index.html")

@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html():
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=app.title + " - Swagger UI",
        swagger_js_url="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js",
        swagger_css_url="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css",
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class GenerateNoteRequest(BaseModel):
    video_url: str
    enable_link: bool = True
    enable_screenshot: bool = False


def run_pipeline(
    task_id: str,
    video_url: str,
    enable_link: bool = True,
    enable_screenshot: bool = False,
) -> None:
    temp_video: Path | None = None
    try:
        update_status(task_id, TaskStatus.PARSING, "正在解析视频元信息...")
        downloader = get_downloader(video_url)
        meta = downloader.get_meta(video_url)

        cache_path = WORK_DIR / f"{meta.video_id}.transcript.json"
        segments: list[dict] | None = None
        transcript_source = ""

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
            audio_path = downloader.fetch_audio(video_url, WORK_DIR)

            update_status(task_id, TaskStatus.TRANSCRIBING, "正在使用 faster-whisper 转写音频...")
            segments = transcribe(audio_path)
            transcript_source = "whisper"
            cache_path.write_text(
                json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        update_status(task_id, TaskStatus.SUMMARIZING, "正在调用 LLM 生成笔记...")
        markdown = summarize(
            meta.title,
            segments,
            enable_link=enable_link,
            enable_screenshot=enable_screenshot,
        )

        # A3 + A4: FORMATTING 阶段（先截图再替换链接）
        update_status(task_id, TaskStatus.FORMATTING, "正在处理时间跳转链接与关键帧截图...")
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

        update_status(task_id, TaskStatus.SAVING, "正在保存结果...")
        out_md = WORK_DIR / f"{task_id}.md"
        out_md.write_text(markdown, encoding="utf-8")

        update_status(
            task_id,
            TaskStatus.SUCCESS,
            f"生成完成（来源：{transcript_source}，截图：{len(screenshots)} 张）",
            result={
                "title": meta.title,
                "platform": meta.platform,
                "video_id": meta.video_id,
                "transcript_source": transcript_source,
                "segment_count": len(segments),
                "screenshots": screenshots,
                "markdown": markdown,
                "markdown_path": str(out_md),
            },
        )
    except Exception as exc:
        update_status(task_id, TaskStatus.FAILED, "任务执行失败", error=str(exc))
    finally:
        # 无论成功或失败，自动清理临时低清视频文件
        cleanup_file(temp_video)


@app.get("/api/sys_health")
def sys_health():
    return {"status": "ok"}


@app.post("/api/generate_note")
def generate_note(req: GenerateNoteRequest):
    try:
        clean_url = validate_video_url(req.video_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    task_id = uuid.uuid4().hex[:12]
    update_status(task_id, TaskStatus.PENDING, "任务已入队，等待执行")
    executor.submit(run_pipeline, task_id, clean_url)
    return {"task_id": task_id, "status": TaskStatus.PENDING.value}


@app.get("/api/task_status/{task_id}")
def task_status(task_id: str):
    data = read_status(task_id)
    if data is None:
        raise HTTPException(status_code=404, detail="task not found")
    return data