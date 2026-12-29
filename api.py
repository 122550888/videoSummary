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


def run_pipeline(task_id: str, video_url: str) -> None:
    try:
        # A1: PARSING — 匹配平台下载器并读取元信息
        update_status(task_id, TaskStatus.PARSING, "正在解析视频元信息...")
        downloader = get_downloader(video_url)
        meta = downloader.get_meta(video_url)

        cache_path = WORK_DIR / f"{meta.video_id}.transcript.json"
        segments: list[dict] | None = None
        transcript_source = ""

        # 1. 先查本地转录/字幕缓存
        if cache_path.exists():
            segments = json.loads(cache_path.read_text(encoding="utf-8"))
            transcript_source = "cache"

        # 2. A2: 字幕优先（命中则完全跳过音频下载和 Whisper 转写）
        if not segments:
            update_status(task_id, TaskStatus.PARSING, f"正在尝试获取 {meta.platform} 字幕...")
            segments = downloader.fetch_subtitles(video_url, WORK_DIR)
            if segments:
                transcript_source = "subtitle"
                cache_path.write_text(
                    json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
                )

        # 3. 无字幕时优雅降级：下载音频 -> faster-whisper 转写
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
        markdown = summarize(meta.title, segments)

        update_status(task_id, TaskStatus.FORMATTING, "正在格式化输出...")
        # （下一步 v0.3b 在这里实装：时间跳转链接 + FFmpeg 关键帧截图）

        update_status(task_id, TaskStatus.SAVING, "正在保存结果...")
        out_md = WORK_DIR / f"{task_id}.md"
        out_md.write_text(markdown, encoding="utf-8")

        update_status(
            task_id,
            TaskStatus.SUCCESS,
            f"生成完成（文本来源：{transcript_source}）",
            result={
                "title": meta.title,
                "platform": meta.platform,
                "video_id": meta.video_id,
                "transcript_source": transcript_source,
                "segment_count": len(segments),
                "markdown": markdown,
                "markdown_path": str(out_md),
            },
        )
    except Exception as exc:
        update_status(task_id, TaskStatus.FAILED, "任务执行失败", error=str(exc))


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