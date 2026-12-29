import json
import os
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from db import (
    create_model,
    create_provider,
    create_task,
    delete_model,
    delete_provider,
    delete_task,
    get_task,
    init_db,
    list_models,
    list_providers,
    list_tasks,
    resolve_model_config,
    seed_default_from_env,
    set_default_model,
    update_task,
)
from downloaders import get_downloader, validate_video_url
from events import (
    register_event_handlers,
    task_completed,
    task_failed,
    transcription_finished,
)
from media import (
    format_timestamp_links,
    has_screenshot_markers,
    inject_screenshots,
)
from prompt_builder import list_styles
from summarizer import summarize
from task_store import TASKS_DIR, TaskStatus, read_status, update_status
from transcriber import transcribe

WORK_DIR = Path("work")
SCREENSHOTS_DIR = WORK_DIR / "screenshots"
executor = ThreadPoolExecutor(max_workers=3)

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_locks_guard = threading.Lock()
_video_locks: dict[str, threading.Lock] = {}


def get_video_lock(video_id: str) -> threading.Lock:
    with _locks_guard:
        if video_id not in _video_locks:
            _video_locks[video_id] = threading.Lock()
        return _video_locks[video_id]


def _check_task_id(task_id: str) -> str:
    if not _TASK_ID_RE.fullmatch(task_id):
        raise HTTPException(status_code=400, detail="无效的 task_id")
    return task_id


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    register_event_handlers()
    init_db()
    print("[startup 2/4] SQLite 数据库已就绪 (work/bili_note.db)")
    seeded = seed_default_from_env()
    print(
        "[startup 3/4] 已从 .env 种子化默认供应商与模型"
        if seeded
        else "[startup 3/4] 跳过默认种子化（数据库已有配置或 .env 未配置完整）"
    )
    print("[startup 4/4] bilinote-mini API ready")
    yield
    executor.shutdown(wait=False)
    print("[shutdown] executor stopped")


app = FastAPI(title="BiliNote Mini API", lifespan=lifespan, docs_url=None)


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

SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static/screenshots", StaticFiles(directory=SCREENSHOTS_DIR), name="screenshots")


class GenerateNoteRequest(BaseModel):
    video_url: str
    style: str = "detailed"
    extras: str = ""
    enable_link: bool = True
    enable_screenshot: bool = False
    model_id: int | None = None


class ProviderCreateRequest(BaseModel):
    name: str
    base_url: str
    api_key: str


class ModelCreateRequest(BaseModel):
    provider_id: int
    model_name: str
    display_name: str = ""
    is_default: bool = False


def run_pipeline(
    task_id: str,
    video_url: str,
    style: str = "detailed",
    extras: str = "",
    enable_link: bool = True,
    enable_screenshot: bool = False,
    llm_config: dict | None = None,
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
                segments = transcribe(audio_path)
                transcript_source = "whisper"
                cache_path.write_text(
                    json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                transcription_finished.send(
                    "pipeline", task_id=task_id, audio_path=audio_path
                )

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

        model_used = (llm_config["model_name"] if llm_config else os.getenv("LLM_MODEL", ""))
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
            },
        )
        task_completed.send("pipeline", task_id=task_id, temp_video=temp_video)
    except Exception as exc:
        update_task(task_id, status=TaskStatus.FAILED.value, error=str(exc))
        update_status(task_id, TaskStatus.FAILED, "任务执行失败", error=str(exc))
        task_failed.send("pipeline", task_id=task_id, temp_video=temp_video, error=str(exc))


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).parent / "index.html")


@app.get("/api/sys_health")
def sys_health():
    return {"status": "ok"}


@app.get("/api/styles")
def get_styles():
    return {"styles": list_styles()}


# ==================== 供应商管理 API ====================

@app.get("/api/providers")
def api_list_providers():
    return {"providers": list_providers()}


@app.post("/api/providers")
def api_create_provider(req: ProviderCreateRequest):
    name = req.name.strip()
    base_url = req.base_url.strip()
    api_key = req.api_key.strip()

    if not name or not base_url or not api_key:
        raise HTTPException(status_code=400, detail="名称、Base URL 和 API Key 均不能为空")
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Base URL 必须是合法的 http/https 地址")
    if not api_key.isascii():
        raise HTTPException(status_code=400, detail="API Key 必须为纯英文/数字 ASCII 字符")

    return create_provider(name, base_url, api_key)


@app.delete("/api/providers/{provider_id}")
def api_delete_provider(provider_id: int):
    if not delete_provider(provider_id):
        raise HTTPException(status_code=404, detail="provider not found")
    return {"deleted": True, "id": provider_id}


# ==================== 模型管理 API ====================

@app.get("/api/models")
def api_list_models():
    return {"models": list_models()}


@app.post("/api/models")
def api_create_model(req: ModelCreateRequest):
    model_name = req.model_name.strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="model_name 不能为空")
    created = create_model(
        provider_id=req.provider_id,
        model_name=model_name,
        display_name=req.display_name.strip(),
        is_default=req.is_default,
    )
    if created is None:
        raise HTTPException(status_code=404, detail="关联的供应商不存在")
    return created


@app.put("/api/models/{model_id}/default")
def api_set_default_model(model_id: int):
    if not set_default_model(model_id):
        raise HTTPException(status_code=404, detail="model not found")
    return {"ok": True, "default_model_id": model_id}


@app.delete("/api/models/{model_id}")
def api_delete_model(model_id: int):
    if not delete_model(model_id):
        raise HTTPException(status_code=404, detail="model not found")
    return {"deleted": True, "id": model_id}


# ==================== 任务与历史 API ====================

@app.post("/api/generate_note")
def generate_note(req: GenerateNoteRequest):
    try:
        clean_url = validate_video_url(req.video_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    llm_config = resolve_model_config(req.model_id)
    if req.model_id is not None and llm_config is None:
        raise HTTPException(status_code=400, detail="指定的模型不存在或所属供应商已禁用")

    task_id = uuid.uuid4().hex[:12]
    model_name = llm_config["model_name"] if llm_config else os.getenv("LLM_MODEL", "")
    create_task(task_id, clean_url, style=req.style, model_name=model_name)
    update_status(task_id, TaskStatus.PENDING, "任务已入队，等待执行")
    executor.submit(
        run_pipeline,
        task_id,
        clean_url,
        req.style,
        req.extras,
        req.enable_link,
        req.enable_screenshot,
        llm_config,
    )
    return {"task_id": task_id, "status": TaskStatus.PENDING.value, "model_name": model_name}


@app.get("/api/task_status/{task_id}")
def task_status(task_id: str):
    _check_task_id(task_id)
    data = read_status(task_id)
    if data is None:
        raise HTTPException(status_code=404, detail="task not found")
    return data


@app.get("/api/tasks")
def get_task_history(limit: int = Query(default=50, ge=1, le=200)):
    return {"tasks": list_tasks(limit=limit)}


@app.get("/api/tasks/{task_id}")
def get_task_detail(task_id: str):
    _check_task_id(task_id)
    row = get_task(task_id)
    if row is None:
        raise HTTPException(status_code=404, detail="task not found")

    markdown = ""
    md_path = Path(row["markdown_path"]) if row.get("markdown_path") else None
    if md_path and md_path.exists():
        markdown = md_path.read_text(encoding="utf-8", errors="ignore")
    row["markdown"] = markdown
    return row


@app.delete("/api/tasks/{task_id}")
def remove_task(task_id: str):
    _check_task_id(task_id)
    deleted = delete_task(task_id)
    if deleted is None:
        raise HTTPException(status_code=404, detail="task not found")

    for path in (WORK_DIR / f"{task_id}.md", TASKS_DIR / f"{task_id}.status.json"):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
    shot_dir = SCREENSHOTS_DIR / task_id
    if shot_dir.exists():
        shutil.rmtree(shot_dir, ignore_errors=True)

    return {"deleted": True, "task_id": task_id}