import os
from contextlib import asynccontextmanager
from datetime import datetime

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.db.sqlite import init_db, seed_default_from_env
from app.paths import FRONTEND_DIR, app_dir
from app.routers import chat, llm_config, note
from app.services.events import register_event_handlers
from app.services.log_buffer import (
    all_text,
    install_capture,
    install_file_mirror,
    log_file_path,
    log_file_tail,
    recent_lines,
)
from app.services.pipeline import SCREENSHOTS_DIR, WORK_DIR, executor
from app.version import APP_VERSION

# 尽早接管 stdout/stderr：这样 uvicorn 启动日志与 print 的任务进度都能被 /api/sys_logs 看到
install_capture()
# 日志同时落盘到 work/server.log（源码 / Docker / 窗口版通用），方便离线排查崩溃
install_file_mirror(app_dir() / "work" / "server.log")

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


# 如果你之前安装了 fastapi-offline，把下面几行保留成你现有能打开 /docs 的版本即可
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

# 注册业务路由（以后 v0.6 的 RAG 问答只需再加一行 app.include_router(chat.router)）
app.include_router(note.router)
app.include_router(llm_config.router)
app.include_router(chat.router)

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/graph.html", include_in_schema=False)
def graph_page():
    return FileResponse(FRONTEND_DIR / "graph.html")


@app.get("/logs.html", include_in_schema=False)
@app.get("/logs", include_in_schema=False)
def logs_page():
    return FileResponse(FRONTEND_DIR / "logs.html")


@app.get("/api/sys_logs", tags=["system"])
def sys_logs(
    lines: int = Query(300, ge=1, le=2000, description="返回最近多少行"),
    grep: str = Query("", description="可选：只保留包含该关键字（忽略大小写）的行"),
):
    """当前进程的实时日志（环形缓冲，最多保留最近 2000 行）。"""
    items = recent_lines(lines)
    if grep:
        needle = grep.lower()
        items = [line for line in items if needle in line.lower()]
    path = log_file_path()
    return {
        "lines": items,
        "count": len(items),
        "desktop": os.environ.get("BILINOTE_DESKTOP") == "1",
        "log_file": str(path.resolve()) if path else "",
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.get("/api/sys_logs/download", tags=["system"])
def sys_logs_download():
    """下载完整日志：窗口版优先返回 work/server.log 尾部（跨多次运行），否则返回当前缓冲。"""
    text = log_file_tail() or all_text()
    return PlainTextResponse(
        text,
        headers={"Content-Disposition": 'attachment; filename="bilinote-server.log"'},
    )


@app.get("/api/sys_health", tags=["system"])
def sys_health():
    return {
        "status": "ok",
        "app": "bilinote-mini",
        "version": APP_VERSION,
        # 桌面版（launcher 启动的 exe）为 True：前端据此显示「退出」按钮并允许调用 sys_shutdown
        "desktop": os.environ.get("BILINOTE_DESKTOP") == "1",
    }


@app.post("/api/sys_shutdown", tags=["system"])
def sys_shutdown(request: Request):
    """桌面版专用：让本地服务优雅退出（供页面「退出」按钮调用）。"""
    if os.environ.get("BILINOTE_DESKTOP") != "1":
        raise HTTPException(status_code=403, detail="仅桌面版支持退出")
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="仅允许本机调用")

    server = getattr(request.app.state, "uvicorn_server", None)
    if server is None:
        raise HTTPException(status_code=503, detail="当前服务不支持退出")
    server.should_exit = True
    return {"status": "shutting_down"}