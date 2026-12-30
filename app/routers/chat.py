import re
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.chat_service import (
    ask_knowledge_base,
    ask_video_question,
    ensure_all_indexes,
    ensure_task_index,
    get_kb_status,
    search_knowledge_base,
)
from app.services.vector_store import get_index_status

router = APIRouter(prefix="/api/chat", tags=["chat"])

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _check_task_id(task_id: str) -> str:
    if not _TASK_ID_RE.fullmatch(task_id):
        raise HTTPException(status_code=400, detail="无效的 task_id")
    return task_id


class ChatAskRequest(BaseModel):
    task_id: str
    question: str
    history: list[dict[str, str]] = []
    model_id: int | None = None


class KbAskRequest(BaseModel):
    question: str
    history: list[dict[str, str]] = []
    model_id: int | None = None


class KbSearchRequest(BaseModel):
    query: str
    top_k: int = 8


# ---------- 单视频问答（v0.6） ----------

@router.post("/index/{task_id}")
def build_chat_index(task_id: str, force: bool = False):
    _check_task_id(task_id)
    try:
        return ensure_task_index(task_id, force_rebuild=force)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/status/{task_id}")
def chat_index_status(task_id: str):
    _check_task_id(task_id)
    return get_index_status(task_id)


@router.post("/ask")
def chat_ask(req: ChatAskRequest):
    _check_task_id(req.task_id)
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    try:
        return ask_video_question(
            task_id=req.task_id,
            question=question,
            history=req.history,
            model_id=req.model_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------- 跨视频全局知识库（v0.6b） ----------

@router.post("/index_all")
def build_all_indexes(force: bool = False):
    return ensure_all_indexes(force_rebuild=force)


@router.get("/kb_status")
def chat_kb_status():
    return get_kb_status()


@router.post("/search_all")
def chat_search_all(req: KbSearchRequest):
    q = req.query.strip()
    if not q:
        raise HTTPException(status_code=400, detail="query 不能为空")
    hits = search_knowledge_base(q, top_k=req.top_k)
    return {"query": q, "count": len(hits), "hits": hits}


@router.post("/ask_all")
def chat_ask_all(req: KbAskRequest):
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    try:
        return ask_knowledge_base(
            question=question,
            history=req.history,
            model_id=req.model_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))