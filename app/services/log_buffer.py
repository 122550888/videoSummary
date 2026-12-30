"""进程内日志捕获：把 stdout / stderr（含 uvicorn 访问日志、print 的任务进度）同时收进环形缓冲，
供 `GET /api/sys_logs` 实时查看，用于在网页上直接定位报错（窗口版 exe 没有控制台时尤其有用）。
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections import deque
from pathlib import Path

MAX_LINES = 2000        # 环形缓冲保留的最大行数
MAX_LINE_LEN = 4000     # 单行最大长度，超出截断
_SPLIT_RE = re.compile(r"[\r\n]+")

_lock = threading.RLock()
_lines: deque[str] = deque(maxlen=MAX_LINES)
_pending = ""
_started = False
_file_mirror: object | None = None
_mirror_path: Path | None = None
_file_stream: object | None = None


def _is_noise(line: str) -> bool:
    """过滤 yt-dlp 进度刷屏行，避免把关键日志挤出缓冲。"""
    if not line:
        return True
    if line.startswith("[download]") and "% of" in line and "100%" not in line:
        return True
    return False


def _push_locked(line: str) -> None:
    line = line.rstrip()
    if _is_noise(line):
        return
    if len(line) > MAX_LINE_LEN:
        line = line[:MAX_LINE_LEN] + " …(已截断)"
    _lines.append(line)


def _feed(text: str) -> None:
    """把流式写入的文本按换行/回车切分成行，未结束的尾巴留在 _pending。"""
    global _pending
    if not text:
        return
    with _lock:
        buf = _pending + text
        parts = _SPLIT_RE.split(buf)
        _pending = parts.pop()
        for raw in parts:
            _push_locked(raw)
        if len(_pending) > MAX_LINE_LEN:
            _push_locked(_pending)
            _pending = ""


class _TeeStream:
    """透传到原始流（控制台 / server.log 文件），同时喂给环形缓冲。"""

    def __init__(self, stream, mirror_path: Path | None = None):
        self._stream = stream
        self._mirror_path = mirror_path

    def write(self, data):
        if not isinstance(data, str):
            data = str(data)
        if self._stream is not None:
            try:
                self._stream.write(data)
            except Exception:
                pass
        if self._mirror_path is not None and not isinstance(self._stream, _FileMirror):
            try:
                with open(self._mirror_path, "a", encoding="utf-8") as fh:
                    fh.write(data)
            except Exception:
                pass
        _feed(data)
        return len(data)

    def flush(self):
        if self._stream is not None:
            try:
                self._stream.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _FileMirror:
    """窗口版 stdout/stderr 的落盘目标：同时喂给环形缓冲，避免被 _TeeStream 漏抓。"""

    def __init__(self, fh):
        self._fh = fh

    def write(self, data):
        if not isinstance(data, str):
            data = str(data)
        try:
            self._fh.write(data)
            self._fh.flush()
        except Exception:
            pass
        _feed(data)
        return len(data)

    def flush(self):
        try:
            self._fh.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name):
        return getattr(self._fh, name)


def install_file_mirror(path: Path) -> None:
    """桌面版：把 stdout/stderr 同步追加写进 work/server.log，便于崩溃后离线排查。"""
    global _file_mirror, _mirror_path
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    if _file_mirror is path or _mirror_path == path:
        return
    _mirror_path = path
    if isinstance(sys.stdout, _TeeStream):
        sys.stdout._mirror_path = path
    if isinstance(sys.stderr, _TeeStream):
        sys.stderr._mirror_path = path
    _ensure_mirror_stream(path)


class _MirrorFileHandler(logging.StreamHandler):
    """把 logging 记录写进 work/server.log 的文件 handler。

    logger 的 handlers 列表是按实例全局共享的：uvicorn 子 logger 向根 logger 传播时，
    同一条 record 会依次经过两级 logger 上挂的同一个 handler 实例，所以必须在这里按 record 去重。
    """

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "_bilinote_mirror_done", False):
            return
        record._bilinote_mirror_done = True  # type: ignore[attr-defined]
        super().emit(record)


def _ensure_mirror_stream(path: Path) -> None:
    """把 work/server.log 文件句柄也挂到日志 handler 上，保证 logging 记录同样落盘（源码 / Docker 模式）。"""
    global _file_stream
    if _file_stream is not None:
        return
    try:
        _file_stream = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    for logger_name in ("uvicorn", ""):
        logger = logging.getLogger(logger_name)
        if any(getattr(h, "_bilinote_file_mirror", False) for h in logger.handlers):
            continue
        fh = _MirrorFileHandler(_file_stream)
        fh._bilinote_file_mirror = True  # type: ignore[attr-defined]
        fh.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(fh)


class _BufferLogHandler(logging.Handler):
    """把 logging 记录（uvicorn 启动日志、未捕获异常堆栈等）也收进环形缓冲。

    源码 / Docker 模式下 uvicorn 先于应用导入配置好 logging，日志 handler 绑定的是原始 stderr，
    仅靠替换 sys.stderr 抓不到；因此再挂一个 logging handler 兜底。
    """

    def emit(self, record: logging.LogRecord) -> None:
        # 同一条记录可能同时命中 "uvicorn" 与根 logger 上的多个 handler，这里按 record 去重
        if getattr(record, "_bilinote_file_written", False):
            return
        record._bilinote_file_written = True  # type: ignore[attr-defined]
        try:
            msg = self.format(record) + "\n"
            self.stream.write(msg)
            self.stream.flush()
        except Exception:
            msg = self.format(record) + "\n"
        # 记录已标记 _bilinote_file_written：防止同一条记录在根 logger 的同类 handler 上重复落盘/入缓冲；
        # 若 _BufferLogHandler 挂在文件 handler 之后才创建，这里仍能兜底写入缓冲。
        _feed(msg)


def _install_log_handler() -> None:
    # 只挂 "uvicorn"（uvicorn.error 会向上传播到它，且只捕获一次）与根 logger；
    # uvicorn.access 的 propagate=False，不会把高频轮询访问日志灌进缓冲
    for logger_name in ("uvicorn", ""):
        logger = logging.getLogger(logger_name)
        if any(getattr(h, "_bilinote_capture", False) for h in logger.handlers):
            continue
        handler = _BufferLogHandler()
        handler._bilinote_capture = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(handler)


def install_capture() -> None:
    """把 sys.stdout / sys.stderr 包一层并挂上 logging handler（幂等；可重复调用）。"""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    if not isinstance(sys.stdout, _TeeStream):
        sys.stdout = _TeeStream(sys.stdout, _mirror_path)
    if not isinstance(sys.stderr, _TeeStream):
        sys.stderr = _TeeStream(sys.stderr, _mirror_path)
    _install_log_handler()


def recent_lines(limit: int = 300) -> list[str]:
    with _lock:
        return list(_lines)[-limit:]


def all_text() -> str:
    with _lock:
        lines = list(_lines)
        if _pending:
            lines.append(_pending)
    return "\n".join(lines) + ("\n" if lines else "")


def log_file_path() -> Path | None:
    """窗口版 launcher 会把日志重定向到 work/server.log；源码 / Docker 模式一般不存在该文件。"""
    path = Path("work") / "server.log"
    return path if path.is_file() else None


def log_file_tail(max_bytes: int = 512 * 1024) -> str:
    path = log_file_path()
    if path is None:
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            data = fh.read()
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""
