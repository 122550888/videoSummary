import os
import re
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.db.sqlite import (
    create_annotation,
    create_note_link,
    create_task,
    delete_annotation,
    delete_note_link,
    delete_task,
    get_task,
    list_annotations,
    list_note_links,
    list_tasks,
    rename_task,
    resolve_model_config,
    get_graph_data,
    update_task_position,
)
from app.downloaders import validate_video_url
from app.gpt.prompt_builder import list_styles
from app.services.pipeline import SCREENSHOTS_DIR, WORK_DIR, executor, run_pipeline
from app.services.task_store import TASKS_DIR, TaskStatus, read_status, update_status
from app.services.vector_store import delete_index

router = APIRouter(prefix="/api", tags=["note"])

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _check_task_id(task_id: str) -> str:
    if not _TASK_ID_RE.fullmatch(task_id):
        raise HTTPException(status_code=400, detail="无效的 task_id")
    return task_id


class GenerateNoteRequest(BaseModel):
    video_url: str
    style: str = "detailed"
    extras: str = ""
    enable_link: bool = True
    enable_screenshot: bool = False
    model_id: int | None = None


class RenameTaskRequest(BaseModel):
    title: str


class CreateLinkRequest(BaseModel):
    target_task_id: str
    relation_label: str = ""


class CreateAnnotationRequest(BaseModel):
    anchor_text: str
    note_text: str = ""
    color: str = "amber"


@router.get("/styles")
def get_styles():
    return {"styles": list_styles()}


@router.post("/generate_note")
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


@router.get("/task_status/{task_id}")
def task_status(task_id: str):
    _check_task_id(task_id)
    data = read_status(task_id)
    if data is None:
        raise HTTPException(status_code=404, detail="task not found")
    return data


@router.get("/tasks")
def get_task_history(limit: int = Query(default=50, ge=1, le=200)):
    return {"tasks": list_tasks(limit=limit)}


@router.get("/tasks/{task_id}")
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
    row["links"] = list_note_links(task_id)
    row["annotations"] = list_annotations(task_id)
    return row


@router.patch("/tasks/{task_id}")
def api_rename_task(task_id: str, req: RenameTaskRequest):
    _check_task_id(task_id)
    new_title = req.title.strip()
    if not new_title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    if len(new_title) > 200:
        raise HTTPException(status_code=400, detail="标题长度不能超过 200 字")

    updated = rename_task(task_id, new_title)
    if updated is None:
        raise HTTPException(status_code=404, detail="task not found")
    return updated


@router.delete("/tasks/{task_id}")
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
    delete_index(task_id)

    return {"deleted": True, "task_id": task_id}


@router.get("/tasks/{task_id}/links")
def api_list_links(task_id: str):
    _check_task_id(task_id)
    return {"links": list_note_links(task_id)}


@router.post("/tasks/{task_id}/links")
def api_create_link(task_id: str, req: CreateLinkRequest):
    _check_task_id(task_id)
    _check_task_id(req.target_task_id)
    try:
        return create_note_link(task_id, req.target_task_id, req.relation_label)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/links/{link_id}")
def api_delete_link(link_id: int):
    if not delete_note_link(link_id):
        raise HTTPException(status_code=404, detail="link not found")
    return {"deleted": True, "id": link_id}


@router.get("/tasks/{task_id}/annotations")
def api_list_annotations(task_id: str):
    _check_task_id(task_id)
    return {"annotations": list_annotations(task_id)}


@router.post("/tasks/{task_id}/annotations")
def api_create_annotation(task_id: str, req: CreateAnnotationRequest):
    _check_task_id(task_id)
    try:
        return create_annotation(
            task_id=task_id,
            anchor_text=req.anchor_text,
            note_text=req.note_text,
            color=req.color,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/annotations/{annotation_id}")
def api_delete_annotation(annotation_id: int):
    if not delete_annotation(annotation_id):
        raise HTTPException(status_code=404, detail="annotation not found")
    return {"deleted": True, "id": annotation_id}

class PositionRequest(BaseModel):
    x: float
    y: float


@router.get("/graph")
def api_get_graph():
    return get_graph_data()


@router.put("/tasks/{task_id}/position")
def api_update_task_position(task_id: str, req: PositionRequest):
    _check_task_id(task_id)
    if not update_task_position(task_id, req.x, req.y):
        raise HTTPException(status_code=404, detail="task not found")
    return {"ok": True, "task_id": task_id, "x": req.x, "y": req.y}