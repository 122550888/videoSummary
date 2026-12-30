from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.db.sqlite import init_db, seed_default_from_env
from app.routers import llm_config, note
from app.services.events import register_event_handlers
from app.services.pipeline import SCREENSHOTS_DIR, WORK_DIR, executor
from app.routers import chat, llm_config, note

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
    return FileResponse(Path(__file__).parent / "frontend" / "index.html")


@app.get("/api/sys_health", tags=["system"])
def sys_health():
    return {"status": "ok"}