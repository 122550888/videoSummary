import os
from pathlib import Path
from blinker import signal

# 定义 3 个核心生命周期信号（对齐原版 BiliNote 的 Blinker 机制）
transcription_finished = signal("transcription-finished")
task_completed = signal("task-completed")
task_failed = signal("task-failed")

_registered = False


def _should_cleanup_temp() -> bool:
    return os.getenv("CLEANUP_TEMP_MEDIA", "true").strip().lower() not in (
        "0", "false", "no", "off"
    )


def _safe_unlink(path: Path | None, tag: str) -> None:
    if not path or not path.exists():
        return
    try:
        path.unlink()
        print(f"[event:{tag}] 已清理临时文件: {path}")
    except OSError as exc:
        print(f"[event:{tag}] 清理失败 {path}: {exc}")


def _on_transcription_finished(
    sender,
    task_id: str = "",
    audio_path: Path | None = None,
    **kwargs,
) -> None:
    # 转录缓存 (.transcript.json) 已落盘后，可安全删掉临时音频
    if _should_cleanup_temp():
        _safe_unlink(audio_path, "transcription_finished")


def _on_task_completed(
    sender,
    task_id: str = "",
    temp_video: Path | None = None,
    **kwargs,
) -> None:
    if _should_cleanup_temp():
        _safe_unlink(temp_video, "task_completed")
    print(f"[event:task_completed] task_id={task_id}")


def _on_task_failed(
    sender,
    task_id: str = "",
    temp_video: Path | None = None,
    error: str = "",
    **kwargs,
) -> None:
    if _should_cleanup_temp():
        _safe_unlink(temp_video, "task_failed")
    print(f"[event:task_failed] task_id={task_id} error={error}")


def register_event_handlers() -> None:
    """在 FastAPI lifespan 启动阶段调用一次，幂等防止 --reload 重复注册。"""
    global _registered
    if _registered:
        return
    transcription_finished.connect(_on_transcription_finished)
    task_completed.connect(_on_task_completed)
    task_failed.connect(_on_task_failed)
    _registered = True
    print("[startup 1/2] Blinker 事件处理器已注册")