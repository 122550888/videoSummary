import json
import os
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


def update_status(
    task_id: str,
    status: TaskStatus,
    message: str = "",
    result: dict | None = None,
    error: str | None = None,
) -> dict:
    payload = {
        "task_id": task_id,
        "status": status.value,
        "message": message,
        "result": result,
        "error": error,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    target = _status_path(task_id)
    tmp = TASKS_DIR / f"{task_id}.status.tmp"

    # 先写临时文件，再用 os.replace 原子替换目标文件
    # （Windows 下目标文件已存在时，os.rename 会报错，必须用 os.replace）
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return payload


def read_status(task_id: str) -> dict | None:
    target = _status_path(task_id)
    if not target.exists():
        return None
    return json.loads(target.read_text(encoding="utf-8"))