"""运行路径解析：同时兼容源码运行（uvicorn / Docker）与 PyInstaller 打包后的可执行文件。"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包产物中。"""
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """只读资源根目录（其下包含 frontend/ 等随包分发的文件）。

    - 打包后：PyInstaller 解包目录（onedir 模式下为 `_internal/`，即 sys._MEIPASS）
    - 源码运行：项目根目录
    """
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def app_dir() -> Path:
    """可执行文件（或项目入口）所在目录，用于定位可写的 work/ 与 .env。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


FRONTEND_DIR = resource_root() / "frontend"
