import json
import os
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

TASKS_DIR = Path("work/tasks")
TASKS_DIR.mkdir(parents=True, exist_ok=True)


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    PARSING = "PARSING"
    DOWNLOADING = "DOWNLOADING"
    TRANSCRIBING = "TRANSCRIBING"
    SUMMARIZING = "SUMMARIZING"
    FORMATTING = "FORMATTING"
    SAVING = "SAVING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


def _status_path(task_id: str) -> Path:
    return TASKS_DIR / f"{task_id}.status.json"


def _atomic_write(tmp: Path, target: Path, content: str) -> None:
    tmp.write_text(content, encoding="utf-8")
    # 高频轮询下 Windows 极偶尔会因读取瞬间占用抛出 PermissionError，加轻量重试
    for attempt in range(4):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.015 * (attempt + 1))


def update_status(
    task_id: str,
    status: TaskStatus,
    message: str = "",
    result: dict | None = None,
    error: str | None = None,
    progress: dict | None = None,
) -> dict:
    payload = {
        "task_id": task_id,
        "status": status.value,
        "message": message,
        "progress": progress,
        "result": result,
        "error": error,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    target = _status_path(task_id)
    tmp = TASKS_DIR / f"{task_id}.status.tmp"
    _atomic_write(tmp, target, json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def read_status(task_id: str) -> dict | None:
    target = _status_path(task_id)
    if not target.exists():
        return None
    for attempt in range(3):
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (PermissionError, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(0.015)
    return None