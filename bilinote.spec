# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：把 BiliNote Mini 打成一个免安装的 onedir 目录。

构建方式（推荐直接用脚本）：
    .\build_exe.ps1
或：
    .venv\Scripts\python.exe -m PyInstaller --noconfirm --clean bilinote.spec
产物：
    dist\BiliNoteMini\BiliNoteMini.exe
"""

from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH)
sys.path.insert(0, str(ROOT))
from app.version import APP_VERSION, version_tuple  # noqa: E402

# Windows「文件属性 → 详细信息」里的版本号，与 app/version.py 保持一致
VERSION_RESOURCE = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=version_tuple(),
        prodvers=version_tuple(),
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "BiliNote Mini"),
                        StringStruct("FileDescription", "BiliNote Mini - AI 视频笔记工作台"),
                        StringStruct("FileVersion", APP_VERSION),
                        StringStruct("InternalName", "BiliNoteMini"),
                        StringStruct("LegalCopyright", ""),
                        StringStruct("OriginalFilename", "BiliNoteMini.exe"),
                        StringStruct("ProductName", "BiliNote Mini"),
                        StringStruct("ProductVersion", APP_VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

# 默认窗口版（无黑色控制台）；设置环境变量 BILINOTE_CONSOLE=1 可打调试用的控制台版
CONSOLE = os.environ.get("BILINOTE_CONSOLE", "0") == "1"

# ---------------------------------------------------------------- 资源文件
datas = [
    (str(ROOT / "frontend"), "frontend"),      # index.html / graph.html
    (str(ROOT / ".env_example"), "."),         # 配置模板，方便用户复制成 .env
]
binaries = []

# ---------------------------------------------------------------- 隐式依赖
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    # faster-whisper / ctranslate2 / tokenizers 的子模块（只用模块名，由 modulegraph 静态解析，不执行导入）
    "faster_whisper.audio",
    "faster_whisper.feature_extractor",
    "faster_whisper.tokenizer",
    "faster_whisper.transcribe",
    "faster_whisper.utils",
    "faster_whisper.vad",
    "faster_whisper.assets",
    "ctranslate2",
    "ctranslate2.extensions",
    "ctranslate2.logging",
    "ctranslate2.version",
    "ctranslate2.converters",
    "ctranslate2.converters.converter",
    "tokenizers",
    "onnxruntime",
    "av",
]
hiddenimports += collect_submodules("app")
hiddenimports += collect_submodules("asr_polish")

# ---------------------------------------------------------------- 原生依赖的数据文件与动态库
# 注意：这里刻意不使用 collect_all("faster_whisper") —— 它会在隔离子进程里真正 import 整个包
# （连带 ctranslate2 / av / onnxruntime / numpy 原生库），在内存紧张的构建机上会随机失败。
# collect_data_files / collect_dynamic_libs 只按 find_spec 找目录、不执行包代码，稳定且快。
datas += collect_data_files("faster_whisper")        # assets/silero_vad_v6.onnx 等
datas += collect_data_files("asr_polish")            # data/corrections.json 术语词表
binaries += collect_dynamic_libs("ctranslate2")      # ctranslate2.dll / libiomp5md.dll 等
binaries += collect_dynamic_libs("tokenizers")
for _dist in ("faster-whisper", "ctranslate2", "tokenizers"):
    try:
        datas += copy_metadata(_dist)
    except Exception as _exc:  # 元数据缺失不影响运行
        print(f"[spec] 跳过 {_dist} 元数据: {_exc}")

# 纯 Python 包 / 惰性导入包（_LazyModule）静态分析看不到全部子模块：
# 这里不走 collect_submodules —— 它在隔离子进程里解析 faster_whisper 时会连带加载
# numpy / onnxruntime / ctranslate2 原生库，内存紧张的构建机上会 OpenBLAS 分配失败直接退出。
# 改为在当前进程里用 pkgutil 只列 .py 文件（不 import 任何包），等价且稳定。
def _list_submodules(pkg_name: str) -> list[str]:
    import importlib.util
    import pkgutil

    spec = importlib.util.find_spec(pkg_name)
    if spec is None or not spec.submodule_search_locations:
        return [pkg_name]
    names = [pkg_name]
    for info in pkgutil.walk_packages(spec.submodule_search_locations, prefix=pkg_name + "."):
        if not info.ispkg and info.name.rsplit(".", 1)[-1].startswith("_"):
            continue
        names.append(info.name)
    return names


for _pkg in ("faster_whisper", "ctranslate2", "tokenizers", "huggingface_hub"):
    hiddenimports += _list_submodules(_pkg)

# ---------------------------------------------------------------- 分析与打包
a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "PIL",
        "scipy",
        "pandas",
        "torch",
        "IPython",
        "pytest",
        "notebook",
    ],
    noarchive=False,
)

# ---------------------------------------------------------------- 统一 VC++ / UCRT 运行时
# PyInstaller 按 PATH 顺序解析 DLL 依赖：构建机 PATH 里若混入旧版 VC 运行时（例如 JDK8 的
# F:\j8\bin\msvcp140.dll 14.12），会把系统新版覆盖掉，而 ctranslate2 / onnxruntime / av 等
# 原生扩展是按 VS2022 运行时编译的，加载时直接 0xc0000005 崩溃（表现为窗口版 exe 静默退出）。
# 这里把整个 VC 运行时族清掉，统一从 System32 取同一版本（14.5x）；api-ms-win-* 是 Win10+
# 系统自带的 API set 映射，不再随包携带（旧 JDK 里的 2017 版反而有害）。
SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
VC_RUNTIME_DLLS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll",
    "concrt140.dll",
    "ucrtbase.dll",
)
VC_RUNTIME_SET = {name.lower() for name in VC_RUNTIME_DLLS}


def _is_vc_runtime(dest_name: str) -> bool:
    name = Path(dest_name).name.lower()
    if name in VC_RUNTIME_SET:
        return True
    # 注意只匹配顶层 API set 存根；numpy.libs\msvcp140-<hash>.dll 这类带哈希的私有副本必须保留
    return name.startswith(("api-ms-win-crt-", "api-ms-win-core-"))


a.binaries = [entry for entry in a.binaries if not _is_vc_runtime(entry[0])]
for _dll in VC_RUNTIME_DLLS:
    _src = SYSTEM32 / _dll
    if _src.exists():
        a.binaries.append((_dll, str(_src), "BINARY"))
    else:
        print(f"[spec] WARN: 未在 System32 找到 {_dll}，将依赖目标机器的系统运行时")

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BiliNoteMini",
    debug=False,
    strip=False,
    upx=False,
    console=CONSOLE,       # False=窗口版（无控制台，日志写 work/server.log）；True=调试版
    disable_windowed_traceback=False,
    icon=None,
    version=VERSION_RESOURCE,  # exe 右键「属性 → 详细信息」显示版本号
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="BiliNoteMini",
)
