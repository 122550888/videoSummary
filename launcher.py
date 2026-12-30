"""BiliNote Mini 启动入口（源码运行与 PyInstaller 打包共用）。

用法：
    python launcher.py                 # 源码启动，自动打开浏览器
    python launcher.py --port 9000     # 指定端口
    python launcher.py --no-browser    # 不自动打开浏览器

打包后：
    双击 BiliNoteMini.exe 即可，工作目录（work/ 与 .env）位于 exe 同级目录。
    窗口版（无控制台）日志写入 work/server.log，可在网页右上角「退出」按钮停止服务。
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import traceback
import urllib.request
import webbrowser
from pathlib import Path

from app.version import APP_VERSION

APP_TITLE = "BiliNote Mini"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8483


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _base_dir() -> Path:
    if _is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _prepare_runtime(base: Path) -> None:
    """切到程序目录并把随包附带的二进制（ffmpeg / deno）加入 PATH。"""
    os.chdir(base)

    bin_dir = base / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")

    (base / "work").mkdir(parents=True, exist_ok=True)

    # 桌面版标记：/api/sys_health 返回 desktop=true，并允许调用 /api/sys_shutdown
    os.environ["BILINOTE_DESKTOP"] = "1"
    # 限制 BLAS/OpenMP 线程数，降低转写时的内存峰值（内存紧张时多线程预分配会触发 numpy MemoryError）
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")


def _ensure_streams(base: Path) -> None:
    """桌面版把 stdout/stderr 镜像一份到 work/server.log。

    - 窗口版（无控制台）stdout/stderr 为 None，直接重定向到文件；
    - 控制台版（带 --no-browser / 调试运行）也要落盘：从桌面图标启动时 stderr 常被丢弃，
      崩溃栈会看不见。这里在原始流外套一层写文件，同时保留控制台输出。
    """
    log_path = base / "work" / "server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        from app.services.log_buffer import _FileMirror

        stream = _FileMirror(open(log_path, "a", encoding="utf-8", buffering=1))
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
        return
    try:
        from app.services.log_buffer import install_file_mirror

        install_file_mirror(log_path)
    except Exception:
        pass


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _existing_instance_url(host: str, port: int) -> str | None:
    """目标端口上已经跑着一个 BiliNote Mini 时返回它的访问地址（实现单实例）。"""
    url = f"http://{host}:{port}/api/sys_health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, dict) and data.get("app") == "bilinote-mini":
            return f"http://{host}:{port}/"
    except Exception:
        pass
    return None


def _pick_port(host: str, preferred: int, tries: int = 20) -> int:
    for port in range(preferred, preferred + tries):
        if not _port_in_use(host, port):
            return port
    return preferred


def _open_browser_later(url: str, delay: float = 1.2) -> None:
    timer = threading.Timer(delay, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def _report_fatal(base: Path, exc: BaseException) -> None:
    """窗口版没有控制台：把异常写进 work/server.log，并弹窗提示。"""
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        log_path = base / "work" / "server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("\n[FATAL] 启动失败\n" + text + "\n")
    except Exception:
        pass
    if sys.stderr is not None:
        print(text, flush=True)
    if _is_frozen():
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                f"BiliNote Mini 启动失败：\n{exc}\n\n详细日志：{base / 'work' / 'server.log'}",
                "BiliNote Mini",
                0x10,
            )
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{APP_TITLE} 本地启动器")
    parser.add_argument("--host", default=DEFAULT_HOST, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口（默认 8483）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--allow-multi", action="store_true", help="允许多开（不复用已运行的实例）")
    args = parser.parse_args()

    base = _base_dir()
    _prepare_runtime(base)
    _ensure_streams(base)

    # 尽早接管 stdout/stderr，让启动横幅也进入 /api/sys_logs 的环形缓冲
    from app.services.log_buffer import install_capture

    install_capture()

    # 单实例：默认端口上已有本程序在跑，就直接打开它的页面并退出
    if not args.allow_multi:
        running_url = _existing_instance_url(args.host, args.port)
        if running_url:
            print(f"检测到已在运行：{running_url}", flush=True)
            if not args.no_browser:
                webbrowser.open(running_url)
            return

    port = _pick_port(args.host, args.port)
    url = f"http://{args.host}:{port}/"

    import uvicorn

    from main import app

    print("=" * 56, flush=True)
    print(f"  {APP_TITLE} v{APP_VERSION} 已启动", flush=True)
    print(f"  笔记工作台: {url}", flush=True)
    print(f"  知识图谱  : {url}graph.html", flush=True)
    print(f"  数据目录  : {base / 'work'}", flush=True)
    print("  停止服务  : 网页右上角「退出」按钮（窗口版）或 Ctrl+C（控制台版）", flush=True)
    print("=" * 56, flush=True)

    if not args.no_browser:
        _open_browser_later(url)

    # 单 worker：任务状态与 SSE 事件保存在进程内存里，不能开多 worker
    config = uvicorn.Config(
        app,
        host=args.host,
        port=port,
        workers=1,
        log_level="info",
        access_log=False,
    )
    server = uvicorn.Server(config)
    # 供 /api/sys_shutdown 调用：设置 should_exit 即可优雅退出
    app.state.uvicorn_server = server
    server.run()


if __name__ == "__main__":
    _base = _base_dir()
    try:
        main()
    except SystemExit:
        raise
    except BaseException as _exc:  # noqa: BLE001
        _report_fatal(_base, _exc)
        raise
