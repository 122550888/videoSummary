# BiliNote Mini

![version](https://img.shields.io/badge/version-v1.1.0-orange)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![platform](https://img.shields.io/badge/platform-Windows%20%7C%20Docker-lightgrey)

受 [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) 启发的学习复现项目，并融合 [cycleuser/TingShuo](https://github.com/cycleuser/TingShuo) 的转录纠错与字幕导出能力；以渐进式方式从零手写拆解 AI 视频笔记工具的全栈架构（核心管道 → 异步状态机 → 可插拔下载器 → 字幕优先降级 → 富媒体后处理 → 流式进度与工程健壮性 → SQLite 持久化与多模型管理 → 分层架构重构 → 单视频/跨视频 RAG 知识库与离线脑图 → Docker + Nginx 容器化部署 → 奶油手账风 UI 与线条小狗动画 → 知识图谱画布、书签标注与笔记互链 → Windows 免安装 exe + 一键灰度发布）。

> 当前版本：**v1.1.0**（版本号唯一来源 `app/version.py`，与 `pyproject.toml` 同步）。下载可运行的 Windows 压缩包请到 [GitHub Releases](https://github.com/122550888/videoSummary/releases)。

## 目录划分

**本仓库（`source\`）即源项目根目录**，包含 `main.py`、`app/`、`frontend/`、构建与发布脚本、依赖锁定文件与 README；`.venv` / `work/` / `releases/` 等本地运行与打包产物均被 `.gitignore` 忽略。

本地工作区把「源码」与「可直接双击运行的成品」并列存放，互不干扰：

```text
D:\learn\bilinote-mini\
├── BiliNoteMini\           # 免安装运行版：双击 BiliNoteMini.exe 即可使用，自带 _internal / bin / work / .env
└── source\                 # 本 Git 仓库：源码、前端、构建与发布脚本
```

> 下文所有命令均在本仓库根目录（`source\`）执行；文中提到的 `..\BiliNoteMini`（旧文档中的 `dist\BiliNoteMini`）即与源码并列的运行版目录。`build_exe.ps1` / `release.ps1` 只覆盖 `..\BiliNoteMini\BiliNoteMini.exe` 与 `_internal\`，保留其中的 `work\` 与 `.env`。

## 核心功能总览（v1.1.0）

- **分层包结构（对齐原版 `BiliNote/backend/app/`）**：`main.py` 薄入口 + `routers` / `services` / `downloaders` / `transcriber` / `gpt` / `db` 六层清晰解耦
- **可插拔下载层**：`BaseDownloader` 抽象基类 + `BilibiliDownloader` / `YouTubeDownloader` 工厂分发，防 SSRF 域名白名单校验，按需下载 `<=480p` 低清视频流
- **字幕优先与降级转写**：优先抓取平台字幕（B 站显式排除 `danmaku` 弹幕，YouTube 支持 Cookie 与 Deno JS 解算），命中跳过音频下载与转写；无字幕自动降级为 `faster-whisper` 本地转写
- **异步任务调度与并发安全**：`ThreadPoolExecutor` 并发执行 + 8 阶段状态机 + `{task_id}.status.json` 原子写入（`os.replace` 含 Windows 冲突重试），按 `video_id` 加锁防止重复下载/转写撞文件
- **多风格 Prompt 与透明流式进度**：
  - 预设 5 种风格（`detailed` / `concise` / `tutorial` / `academic` / `meeting`）及自定义附加要求 `extras`
  - 短视频 `stream=True` 流式直出；长视频（超过 `CHUNK_MAX_CHARS`）走 **并发 Map 提取 + 流式 Reduce 汇总**
  - 内置 **1 秒心跳线程**、**思考 Token 独立统计**（`reasoning_content` / `reasoning`，不混入最终笔记）、显式超时与指数退避重试（`max_retries=0` 交由外层统一控制日志与 UI 提示）
  - **`SUMMARIZING` 四步微进度指示条**：`① 连接首字` → `② 思考推理` → `③ 流式输出` → `④ 收尾保存`，配合实时耗时、思考字数、正文字数、速度（字/秒）与重试提示
- **事件解耦清理（Blinker）**：转写缓存落盘后发信号清理临时音频（保留 `.transcript.json` 供重跑与问答检索），任务完成/失败发信号清理临时低清视频
- **转录术语订正与字幕导出（`app/services/transcript_ops.py`）**：借鉴 `cycleuser/TingShuo` 的 `--auto-correct` 与 `-f srt|lrc|md`，在生成笔记前可选做 **asr-polish 离线术语订正**（修正 ASR 把 SQL / Python / 异步 / 缓存 等技术术语转成的同音、形近错字；内置 87 条词表 + 上下文/整篇主题证据防误改，另可通过 `ASR_POLISH_LEXICON` 或用户词表扩展，零 LLM 调用；**只替换命中的错字片段，完整保留 Markdown 标题/列表/缩进/换行与时间戳**），并带 `.corrected.flag` 缓存避免重复校对；同时把每篇笔记的转录缓存导出为 **SRT / LRC / Markdown 逐字稿**（用法见下文「术语自动订正」）
- **`FORMATTING` 富媒体后处理**：
  - **时间戳跳转链接**：正则将 `[MM:SS]` 替换为 B 站 `?t=` / YouTube `&t=s` 可点击链接
  - **FFmpeg 关键帧自动截图**：仅在开启截图且 LLM 输出 `*[Screenshot:MM:SS]` 时按需拉流、`-ss` 快进截帧（单任务上限 8 张），挂载 `/static/screenshots` 对外访问
- **SQLite 持久化与动态多模型管理（`work/bili_note.db`，WAL 模式）**：
  - **职责分层**：高频流式进度写 `.status.json`，低频结构化数据（`video_tasks`、`providers`、`models`、`note_links`、`note_annotations`）存 SQLite
  - **历史任务管理**：支持 **`＋ 新建`** 一键清空表单开始新任务（不影响后台运行中的旧任务）、刷新不丢失、点击秒开历史笔记、一键删除并同步清理 `.md` / `.status.json` / 截图目录 / 问答索引
  - **多供应商/模型热切换**：首次启动自动从 `.env` 种子化默认供应商与模型；网页在线增删与切换默认模型，API Key 统一脱敏返回（如 `sk-****abcd`）并前置校验纯 ASCII
- **单视频 RAG 问答 + 跨视频全局知识库（零重型向量库依赖）**：
  - **滑窗切片 + 中英 BM25 检索**：持久化为 `work/indexes/{task_id}.index.json`（开启 `allow_nan=False` 防异常浮点污染）
  - **单视频模式**：`lookup_transcript` / `get_video_info` / `get_note_content` 三工具（最多 3 轮），不支持 `tools` 的模型自动降级为纯 RAG
  - **跨视频知识库模式**：全局重算 `df`/`avgdl` + `video_id` 去重 + 单视频上限 `max_per_video=2`；`list_videos` / `search_all_videos` / `get_video_note` 三工具 + 零 LLM 成本纯检索接口 `/api/chat/search_all`；来源引用徽章可点击跳回对应历史笔记
- **奶油手账风零依赖 Web 工作台（v0.8）**：
  - **100% 离线内联 SVG 线条小狗动画**：参考「线条小狗」IP 的马尔济斯 + 小金毛形象重绘（白色蓬松波浪轮廓、米色毛发、粉色项圈、豆豆眼、ω 嘴、腮红），顶栏可点击马尔济斯头像（冒爱心）、随 8 阶段状态切换动作/道具的双狗「贴贴」组合、进度条领跑小金毛、空状态打盹马尔济斯、图谱角落坐姿马尔济斯，支持 **`动效：开/关`** 切换与系统 `prefers-reduced-motion`
  - 双栏布局，支持 **4 视图切换：`预览` | `源码` | `脑图`（100% 离线可折叠树形导图）| `AI 问答`（支持「当前视频 / 全部视频」切换）**
- **知识图谱画布（v0.9，`frontend/graph.html`）**：
  - **Dify 风格节点画布**：笔记卡片节点 + 贝塞尔曲线连线，支持拖拽卡片并持久化坐标（`graph_x` / `graph_y`）、空白处平移与滚轮缩放、BFS 分层自动排版、从端口圆点拖拽拉线、点击连线标签修改或断开关联
  - **箭头沿曲线切线绘制**：按曲线末端一小段实时计算切线方向生成箭头，方向与线条严格平行；连线两端避开端口圆点，关系标签浮于线上方不遮挡
  - **选中高亮关联网络**：选中节点时高亮其邻居与连线，其余元素淡出；右侧抽屉可查看书签与关联、跳转到关联节点
  - **背景字符画水印**：由马尔济斯 + 小金毛参考图二值化生成的盲文字符画（114 列 × 32 行），低透明度倾斜铺在画布中央，不拦截鼠标事件
  - **图谱内笔记弹窗**：点卡片「📖 打开」或双击卡片即可预览（书签高亮）、查看源码、生成脑图，并直接重命名、增删关联笔记、贴/删书签、选中文字标注、复制 Markdown，操作后弹窗与画布实时同步
- **书签标注与笔记互链（v0.9）**：
  - **书签标注（`note_annotations`）**：在预览中选中文字或手动填写锚点即可贴书签，支持 4 种颜色；预览中锚点高亮、脑图节点自动匹配并显示批注卡片、图谱节点显示彩带与书签预览
  - **笔记互链（`note_links`）**：任意两篇笔记可建立带关系标签的有向关联，形成知识网络；主界面「关联笔记」面板与图谱连线双向同步，脑图可生成「合集导图（含关联）」
  - **图谱数据接口**：`GET /api/graph` 一次性返回节点、坐标、书签与关联；主界面顶栏提供「🕸 知识图谱」入口按钮
- **Docker + Nginx 容器编排（v0.7）**：`python:3.11-slim` + `uv` 分层构建、Nginx 直出前端与截图并反代 `/api/`、`depends_on: condition: service_healthy` 健康检查门控、挂载 `./work` 与 Whisper 模型缓存卷 `hf_cache`
- **运行日志中心（v0.9.1）**：`app/services/log_buffer.py` 接管 stdout/stderr 并落盘 `work/server.log` + 进程内 2000 行环形缓冲；`/logs.html` 支持 2 秒自动刷新、关键字过滤、只看错误与一键下载
- **Windows 免安装 exe 与一键灰度发布（v1.0）**：`launcher.py` + `bilinote.spec` + `build_exe.ps1` 产出 onedir 窗口版（附 ffmpeg / ffprobe / deno、统一 VC++ 运行时、单实例与优雅退出），exe 文件属性与 `/api/sys_health` 均带版本号；`release.ps1` 自动升补丁号 → 停旧 exe → 重打包 → 生成不含 `work\` / `.env` 的干净灰度 zip 与 `releases\manifest.json`（SHA256）

## 快速启动

### 方式一：本地开发模式（推荐日常学习调试）

环境要求：Python 3.11+、[uv](https://docs.astral.sh/uv/)、FFmpeg（`ffmpeg` 与 `ffprobe` 在 `PATH` 中）。

```bash
# 1. 安装依赖（含 yt-dlp[default,deno] 与 blinker；SQLite 与 BM25 均使用标准库）
uv sync

# 2. 配置环境变量（首次启动会自动导入 SQLite 作为默认供应商与模型）
cp .env_example .env
# 编辑 .env 填入你的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

# 3. 启动服务
uv run uvicorn main:app --reload --port 8483
# 或用启动器（自动选空闲端口并打开浏览器，与 exe 共用同一入口）
uv run python launcher.py --port 8483
```

访问：
- Web 工作台：`http://127.0.0.1:8483/`
- 知识图谱：`http://127.0.0.1:8483/graph.html`（或从工作台顶栏「🕸 知识图谱」进入）
- 运行日志：`http://127.0.0.1:8483/logs.html`（或从工作台顶栏「📜 日志」进入，实时看任务进度与报错）
- 接口文档：`http://127.0.0.1:8483/docs`

### 方式二：Docker Compose + Nginx 反代模式

环境要求：Docker Engine / Docker Desktop（Windows 需先启动并等待左下角 `Engine running`）。

```bash
# 1. 确保 .env 已配置完成
cp .env_example .env

# 2. 构建并后台启动（Nginx 会等待 backend 健康检查通过后启动）
docker compose up -d --build

# 3. 查看状态与实时日志（过滤高频轮询）
docker compose ps
docker compose logs -f backend | Select-String -NotMatch "/api/task_status"
```

访问：
- Web 工作台：`http://localhost/`
- 知识图谱：`http://localhost/graph.html`（或从工作台顶栏「🕸 知识图谱」进入）
- 运行日志：`http://localhost/logs.html`（或从工作台顶栏「📜 日志」进入）
- 接口文档：`http://localhost/docs`
- 健康检查：`http://localhost/api/sys_health`

> **热更新与排障小提示**：
> - 修改 `frontend/index.html`、`frontend/graph.html` 或 `frontend/logs.html`：因 `./frontend` 已挂载到 Nginx，保存后浏览器 **`Ctrl + F5`** 立即生效，无需重建镜像。
> - 修改 `app/` 下 Python 代码：执行 `docker compose up -d --build backend` 快速重建（依赖层命中缓存）。
> - 前端按钮失灵时优先按 **`F12` → `Console`** 查看 JS 报错；接口异常查看 `docker compose logs --tail=80 backend` 与 `nginx`。
> - 若本机 `80` 端口被占用，将 `docker-compose.yml` 中的 `"80:80"` 改为 `"8080:80"` 并同步更新 `PUBLIC_BASE_URL`。
> - 容器内访问宿主机 Ollama 需将 `Base URL` 改为 `http://host.docker.internal:11434/v1`；YouTube Cookie 需挂载进 `/app/youtube_cookies.txt` 并覆盖 `YT_COOKIE_FILE`。
> - 后端保持单 Worker 运行（`--host 0.0.0.0 --port 8483`），以确保进程内 `ThreadPoolExecutor` 与 `video_id` 锁一致。

### 方式三：打包成免安装可执行文件（Windows，分发给别人用）

环境要求：Windows 10/11 x64、Python 3.11（`uv sync` 生成 `.venv`）。打包机只需装一次 PyInstaller（脚本会自动安装）。

```powershell
# 在项目根目录执行（PowerShell）
.\build_exe.ps1            # 默认：窗口版（无黑色控制台），自动附带 ffmpeg / ffprobe / deno
.\build_exe.ps1 -Console   # 调试版：保留控制台窗口看实时日志
.\build_exe.ps1 -SkipExtras  # 不附带 ffmpeg / deno，体积更小（约省 320MB）
.\build_exe.ps1 -Zip       # 打包后顺手压成 ..\BiliNoteMini-win64.zip
```

#### 项目更新后如何同步 exe（含版本号）

版本号唯一来源是 `app/version.py` 的 `APP_VERSION`（`pyproject.toml` 的 `version` 保持同步）。每次发版：

1. 改 `app/version.py` 中的 `APP_VERSION`（如 `1.1.0` → `1.1.1`），并同步 `pyproject.toml`（用 `release.ps1` 时会自动完成）。
2. 先在网页右上角点「⏻ 退出」关闭正在运行的 `..\BiliNoteMini\BiliNoteMini.exe`（脚本检测到运行中的 exe 会拒绝打包）。
3. 执行 `.\build_exe.ps1`（需要 ZIP 分发时加 `-Zip`）。脚本先在 `build\dist_staging` 打包，再用 `robocopy /MIR` 只覆盖 `BiliNoteMini.exe` 与 `_internal\`，**保留 `work\`（数据库/笔记/截图）与 `.env`**；`frontend\*.html`、`app\` 新增模块与 `asr_polish` 词表会随包更新（`collect_submodules("app")`、`collect_data_files("asr_polish")`）。
4. 验证：exe 右键「属性 → 详细信息」显示 `产品版本 / 文件版本`；启动横幅打印 `BiliNote Mini v<版本>`；`GET /api/sys_health` 返回 `version`，网页顶栏徽章自动同步。

> 注意：仅改 `frontend/*.html` 时源码/Docker 模式刷新即可生效，但**分发给别人的 exe 必须重新打包**才能带上新前端。若 `work\` 里已有用户数据，直接用 `-Zip` 会把 `work\` 一起压进压缩包，建议改用下面的 `release.ps1` 生成干净灰度包。

#### 一键重新推动灰度（`release.ps1`）

改完代码后，**只需一条命令**即可完成「升补丁号 → 自动停旧 exe → 重新打包 → 生成不含 `work\` / `.env` 的干净灰度包 → 写 `releases\manifest.json`（版本、SHA256、时间）」：

```powershell
# 日常推灰度：自动 1.1.0 -> 1.1.1（也可 -Version 1.2.0 指定，或 -NoBump 重推同一版本号）
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1

# 打完顺手复制到灰度共享目录（如 \\nas\gray 或 D:\灰度分发）
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -PushTo "D:\灰度分发"

# 查看当前各处版本：源码 / 本地 exe 属性 / 运行中服务 / 最新灰度包
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -Check
```

产物：`releases\BiliNoteMini-v<版本>-win64.zip`。灰度用户解压覆盖旧程序即可（`work\` 与 `.env` 原样保留），核对版本用 `-Check` 或 exe 右键「属性 → 详细信息」；确认稳定后把同一个 zip 扩大分发范围即完成全量。

产物是 `..\BiliNoteMini\` 整个文件夹（onedir 模式，启动快）：

```text
..\BiliNoteMini\
├── BiliNoteMini.exe     # 双击启动：无控制台窗口，自动选空闲端口（默认 8483）、自动打开浏览器
├── _internal\           # Python 运行时 + 依赖（fastapi / uvicorn / faster-whisper / yt-dlp / asr-polish + 词表 ...）
├── bin\                 # ffmpeg.exe / ffprobe.exe（截图）、deno.exe（YouTube JS 运行时）
├── .env_example         # 配置模板：复制成 .env 并填入 LLM_API_KEY 即可
└── work\                # 首次运行自动生成：bili_note.db、笔记、截图、缓存、server.log 都在这里
```

使用与分发要点：

- **分发**：把整个 `BiliNoteMini` 文件夹压缩后发给别人，对方解压双击 `BiliNoteMini.exe` 即可，无需装 Python / Docker / FFmpeg。
- **配置**：在 `BiliNoteMini.exe` 同级目录放 `.env`（复制 `.env_example` 改名）；也可以不配，启动后在网页「⚙ 设置」里填供应商与模型。
- **启动参数**：`BiliNoteMini.exe --port 9000`、`--no-browser`、`--host 0.0.0.0`（默认只监听 `127.0.0.1`，局域网共享才需要改）、`--allow-multi`（允许多开，默认单实例）。端口被占用时自动顺延到下一个空闲端口。
- **停止服务**：窗口版没有控制台，点网页右上角「⏻ 退出」按钮即可（确认后服务优雅退出，页面提示已停止；该按钮只在桌面版出现，Docker/源码模式不显示）。调试版（`-Console`）可直接关窗口或 `Ctrl+C`。
- **单实例**：再次双击 exe 时若默认端口已有本程序在跑，不会重复启动，只把已有页面重新打开。
- **日志**：所有模式（窗口版 / 控制台版 / Docker）都会把启动日志与报错写入 `work\server.log`；启动阶段崩溃会弹窗提示并附日志路径。运行中随时点网页顶栏「📜 日志」（或直接访问 `http://127.0.0.1:8483/logs.html`）查看实时日志：支持 2 秒自动刷新、关键字过滤、只看错误、一键下载完整日志。
- **排障**：若窗口版中途静默退出、页面报 `NetworkError when attempting to fetch resource` / `Failed to fetch`，说明本地服务已停止——先看 `work\server.log`（或网页顶栏「📜 日志」）最后几行，再到 Windows 事件查看器「Windows 日志 → 应用程序」看 `BiliNoteMini.exe` 的错误模块。常见原因是打包机 `PATH` 中混入旧版 VC++ 运行时（如 JDK8 的 `msvcp140.dll 14.12`），`bilinote.spec` 已强制把 `msvcp140 / vcruntime140 / ucrtbase` 等统一为 System32 的同一版本（14.5x），重新打包即可修复；若目标机器缺失运行库，安装「VC++ 2015-2022 x64 运行库」即可。
- **长视频转写内存不足**（`Unable to allocate ... MiB for an array with shape (1, 111394, 400)`）：`app/transcriber/whisper.py` 已改为按 30 秒分块转写并累加时间偏移，避免一次性构造整段 log-Mel 频谱（峰值内存与视频长度无关），并在日志中显示「第 N/M 段」进度；同时限制 `OPENBLAS_NUM_THREADS=1` / `OMP_NUM_THREADS=1`。若仍报内存不足，关闭其他占用内存的程序或增大系统虚拟内存后重试。
- **数据位置**：`work\` 与 `.env` 都相对 exe 所在目录（启动时会自动切换工作目录，从快捷方式/任意目录启动都一致）。
- **首次转写**：无字幕视频走 faster-whisper，首次使用会联网下载 `tiny` 模型（约 75MB，缓存到 `%USERPROFILE%\.cache\huggingface`）。
- **体积参考**：完整版约 593MB（`_internal` + `bin` 中的 ffmpeg / ffprobe / deno）；`-SkipExtras` 约 290MB，但截图功能需系统 `PATH` 里有 `ffmpeg`，YouTube 解析需系统有 `deno`。
- **未打包 Nginx**：独立 exe 由 FastAPI 直接托管 `index.html` / `graph.html`，不再需要 Nginx 与 Docker。
- 若需改图标或调整打包形态，改 `bilinote.spec` 的 `icon=` / `console=` 即可（`console=False` 即窗口版，`BILINOTE_CONSOLE=1` 环境变量对应控制台版）。

> 说明：`launcher.py` 是打包入口（源码模式也可 `python launcher.py` 直接启动）；`app/paths.py` 负责在「源码运行」与「PyInstaller 冻结运行」之间解析 `frontend/` 等资源路径。

### 可选环境变量（`.env`）

```env
# 平台 Cookie（按需开启）
# BILI_COOKIE=
# YT_COOKIE_FILE=youtube_cookies.txt
# YT_COOKIES_FROM_BROWSER=firefox

# 截图访问前缀（本地模式默认 http://127.0.0.1:8483；Compose 已覆盖为 http://localhost）
# PUBLIC_BASE_URL=http://127.0.0.1:8483

# LLM 请求超时（秒，纯 float，避免慢端点/排队长时间假死；建议搭配快速非推理模型）
# LLM_READ_TIMEOUT_SEC=45

# 长视频分块阈值与 Map 并发度（免费限流严可设 CHUNK_MAP_WORKERS=1）
# CHUNK_MAX_CHARS=10000
# CHUNK_MAP_WORKERS=2

# asr-polish 术语订正：可选自定义词表（默认内置词表 + %APPDATA%/asr-polish/lexicon.json）
# ASR_POLISH_LEXICON=corrections.json

# 是否通过 Blinker 事件自动清理临时音视频（默认 true）
# CLEANUP_TEMP_MEDIA=true
```

## 术语自动订正（asr-polish）使用方式

`asr-polish>=0.19.3` 已加入 `pyproject.toml` / `uv.lock`，`uv sync` 或 Docker 构建会自动安装；打包 exe 时 `bilinote.spec` 会把 `asr_polish` 模块与 `data/corrections.json` 一并打入 `_internal/`。

### 1. 在网页里开启

在提交视频链接的表单中勾选 **「术语自动订正（asr-polish · 离线同音/形近术语纠错）」** 即可：

- 生成笔记前先对整篇转录做一次离线术语订正，**不调用 LLM、不消耗 token**，通常秒级完成；
- 可修正 `色考 → SQL`、`派森 → Python` 这类同音/形近技术术语错误，并结合上下文与整篇用词分布避免误改（如「一部电影」不会被改成「异步」）；
- **按精确位置只替换命中的错字**，不重建文本：段数、时间戳、Markdown 标题/列表/缩进/换行/链接等原有格式全部保留，脑图列表层级不受影响；
- 订正结果写回 `{video_id}.transcript.json`，并置 `{video_id}.corrected.flag`，同一视频再次生成时跳过重复订正；如需重新订正，删除该 flag 并恢复原始转录缓存即可。

### 2. 命令行单独试用 / 自定义词表

```bash
# 直接体验订正引擎（零 LLM）
uv run python -m asr_polish correct "今天讲色考和派森，还有一部电影" -v
# -> 今天讲SQL和Python，还有一部电影

# 查看内置词表
uv run python -m asr_polish lexicon list
```

词表来源（按优先级合并，用户条目优先）：

1. 包内默认词表：`asr_polish/data/corrections.json`（87 条常见编程/AI/工程术语）；
2. 用户全局词表：Windows 为 `%APPDATA%/asr-polish/lexicon.json`，Linux/macOS 为 `~/.config/asr-polish/lexicon.json`（可用 `uv run python -m asr_polish lexicon import 词表.txt` 导入）；
3. 项目自定义词表：在 `.env` 中设置 `ASR_POLISH_LEXICON=corrections.json`（指向一个包含 `{"version": 2, "entries": [...]}` 的 JSON 文件）。

词目示例（把项目/UP 主专属术语加进去即可提升订正准确率）：

```json
{
  "version": 2,
  "entries": [
    {
      "correct": "FastAPI",
      "category": "框架",
      "variants": ["法斯特API", "快API"],
      "context": ["接口", "路由", "后端"]
    }
  ]
}
```

> 能力边界：asr-polish 专攻**中文 ASR 技术术语同音/形近订正**，不做口语口头禅、语病或自由改写；若需要后者，请在「自定义附加要求 `extras`」里让总结模型处理。

## 核心接口

- **系统与配置**：`GET /api/sys_health`、`GET /api/styles`
- **运行日志**：`GET /api/sys_logs?lines=300&grep=ERROR`（进程内环形缓冲，最近 2000 行，含启动日志、任务进度、uvicorn 异常堆栈）、`GET /api/sys_logs/download`（窗口版返回 `work/server.log` 尾部，其余模式返回当前缓冲）
- **供应商与模型（`app/routers/llm_config.py`）**：
  - `GET /api/providers`、`POST /api/providers`、`DELETE /api/providers/{provider_id}`（Key 脱敏）
  - `GET /api/models`、`POST /api/models`、`PUT /api/models/{model_id}/default`、`DELETE /api/models/{model_id}`
- **笔记生成与历史（`app/routers/note.py`）**：
  - `POST /api/generate_note`、`GET /api/task_status/{task_id}`
  - `GET /api/tasks`、`GET /api/tasks/{task_id}`、`PATCH /api/tasks/{task_id}`（重命名）、`DELETE /api/tasks/{task_id}`
  - 转录导出（TingShuo 风格）：`GET /api/tasks/{task_id}/transcript`（返回 `srt` / `lrc` / `md` 与原始 `segments`）、`GET /api/tasks/{task_id}/transcript/download?fmt=srt|lrc|md`（附件下载）
- **书签、关联与知识图谱（`app/routers/note.py`）**：
  - 书签：`GET /api/tasks/{task_id}/annotations`、`POST /api/tasks/{task_id}/annotations`、`DELETE /api/annotations/{annotation_id}`
  - 关联：`GET /api/tasks/{task_id}/links`、`POST /api/tasks/{task_id}/links`、`DELETE /api/links/{link_id}`
  - 图谱：`GET /api/graph`（节点 + 坐标 + 书签 + 关联）、`PUT /api/tasks/{task_id}/position`（保存画布坐标 `{x, y}`）
- **RAG 问答与知识库（`app/routers/chat.py`）**：
  - 单视频：`POST /api/chat/index/{task_id}?force=false`、`GET /api/chat/status/{task_id}`、`POST /api/chat/ask`
  - 跨视频：`POST /api/chat/index_all?force=false`、`GET /api/chat/kb_status`、`POST /api/chat/search_all`、`POST /api/chat/ask_all`

## 目录结构（`source\` 源项目）

```text
├── main.py                      # 薄入口：FastAPI、lifespan、CORS、静态挂载与路由注册
├── launcher.py                  # 启动器 / 打包入口：切工作目录、选端口、自动开浏览器
├── bilinote.spec                # PyInstaller 打包配置（onedir、资源与隐式依赖）
├── build_exe.ps1                # 一键打包脚本（附带 ffmpeg / deno、可选 zip）
├── release.ps1                  # 一键灰度发布：升版本 → 停旧 exe → 重打包 → 干净 zip + manifest.json
├── Dockerfile                   # python:3.11-slim + ffmpeg + uv 分层构建镜像
├── docker-compose.yml           # backend + nginx 双服务编排、健康检查与持久卷
├── .dockerignore                # 排除 .venv / work / .env / Cookie 等无关或敏感文件
├── nginx/
│   └── default.conf             # 静态托管前端与截图、反向代理 /api/ 与 /docs
├── frontend/
│   ├── index.html               # 奶油手账风工作台（线条小狗动效、新建/历史、4 视图与双模式问答）
│   ├── graph.html               # 知识图谱画布（节点拖拽/连线/分层排版、笔记弹窗、书签与关联管理）
│   └── logs.html                # 运行日志查看页（自动刷新、关键字过滤、只看错误、下载）
└── app/
    ├── paths.py                 # 运行路径解析：源码运行 / PyInstaller 冻结运行统一入口
    ├── version.py               # 版本号唯一来源（APP_VERSION / version_tuple）
    ├── routers/                 # 接口层
    │   ├── note.py              # 笔记生成、风格、状态查询与历史 CRUD
    │   ├── llm_config.py        # 供应商与模型管理接口
    │   └── chat.py              # 单视频 RAG 与跨视频知识库检索/问答接口
    ├── services/                # 业务编排与事件层
    │   ├── pipeline.py          # 核心流水线、ThreadPoolExecutor 与 video_id 并发锁
    │   ├── task_store.py        # 8 阶段状态枚举与原子 JSON 快照（含 Windows 重试）
    │   ├── events.py            # Blinker 生命周期事件与临时媒体清理
    │   ├── log_buffer.py        # stdout/stderr 分流 + 进程内日志环形缓冲（供 /api/sys_logs）
    │   ├── media.py             # FORMATTING 后处理：FFmpeg 截帧与跳转链接替换
    │   ├── transcript_ops.py    # asr-polish 离线术语订正 + SRT/LRC/MD 字幕导出
    │   ├── vector_store.py      # 滑窗切片、单视频/跨视频全局 BM25 检索（allow_nan=False）
    │   └── chat_service.py      # 单视频与跨视频 RAG + Function Calling 6 工具与降级
    ├── downloaders/             # 下载适配层
    │   ├── __init__.py          # URL 校验（防 SSRF）与工厂函数
    │   ├── base.py              # BaseDownloader、VTT/SRT 解析与音视频下载
    │   ├── bilibili.py          # Bilibili 适配器（排除 danmaku）
    │   └── youtube.py           # YouTube 适配器（支持 Cookie 配置）
    ├── transcriber/             # 转写适配层
    │   └── whisper.py           # faster-whisper 本地转写
    ├── gpt/                     # LLM 层
    │   ├── prompt_builder.py    # 多风格 Prompt 预设与时间戳/截图规则拼装
    │   ├── chunker.py           # 按段落边界切分的长文本分块器
    │   └── summarizer.py        # 心跳线程、思考 Token 追踪、流式 Map-Reduce 与退避重试
    └── db/                      # 数据持久层
        └── sqlite.py            # SQLite 引擎（WAL/外键）、五表 DAO（任务/供应商/模型/关联/书签）、图谱坐标、Key 脱敏与种子化
```

> **安全提示**：`.env`、`*cookies*.txt`、`work/`（含 `bili_note.db` 数据库、字幕缓存、截图、BM25 索引和笔记产物）、`build/`、`releases/` 以及并列的 `../BiliNoteMini/` 均不含源码版本控制内容（前五项已在 `.gitignore` 中忽略），请勿手动强制提交。

## 发布到 GitHub（版本与 Release）

仓库：`https://github.com/122550888/videoSummary.git`（远程名 `videosummary`），**本目录（`source\`）即 Git 仓库根目录**；`master` 是项目主线，`main` 是早期占位提交。源码与本机运行版 `..\BiliNoteMini\` 分开存放，后者及 `.env` / `work/` / `releases/` 均不会进入仓库。

当前主线已包含 v1.1.0 全部源码与 asr-polish 离线术语订正；推送与打标签：

```bash
# 1. 确认敏感文件与运行产物不会被提交
git status --short

# 2. 提交并推送主线
git add -A && git commit -m "feat(v1.1.0): asr-polish 离线术语订正、源码与运行版分离"
git push videosummary master

# 3. 打标签（已有 v1.0.1，v1.1.0 为本版）
git tag -a v1.1.0 -m "v1.1.0"
git push videosummary v1.1.0
```

发布 Windows 分发包时，先在源码目录执行 `release.ps1 -NoBump` 重新生成**包含当前代码**的干净 zip（不含 `work\` 与 `.env`，约 253 MB），再在 GitHub 网页 **Releases → Draft a new release** 选择标签 `v1.1.0` 并上传 `releases\BiliNoteMini-v1.1.0-win64.zip`。之后每次发版执行 `release.ps1` 自动升补丁号并产出新 zip，再重复「打 tag → 推 tag → 上传 zip」。

> **默认分支提醒**：GitHub 仓库默认分支目前可能指向占位的 `main`，建议在仓库 Settings → Branches 把默认分支切为 `master`（或把 `master` 合并进 `main`），否则访客打开仓库首页看到的会是空的占位 README。

## 路线图

```mermaid
flowchart LR
    V1["v0.1 CLI 闭环"] --> V2["v0.2 异步状态机"]
    V2 --> V3A["v0.3a 字幕优先 + 简版UI"]
    V3A --> V3B["v0.3b 链接 + 截图"]
    V3B --> V4["v0.4 分块 + 流式 + 事件"]
    V4 --> V5["v0.5 SQLite + 分层重构"]
    V5 --> V6["v0.6 RAG 问答 + 脑图"]
    V6 --> V6B["v0.6b 跨视频知识库"]
    V6B --> V7["v0.7 Docker + Nginx"]
    V7 --> V8["v0.8 手账UI + 小狗动效"]
    V8 --> V9["v0.9 知识图谱 + 书签互链 + 线条小狗重绘"]
    V9 --> V10["v1.0 TingShuo 融合 + Win exe + 一键灰度发布"]
```

- [x] **v0.1 CLI 最小闭环**（下载 → Whisper → LLM）
- [x] **v0.2 FastAPI 后端骨架**（线程池 + 8 阶段状态机 + 原子快照）
- [x] **v0.3a 下载器抽象与字幕优先**（URL 校验 + Deno 解算 + 极简轮询网页）
- [x] **v0.3b `FORMATTING` 后处理**（时间跳转链接 + FFmpeg 关键帧截图 + Markdown 预览）
- [x] **v0.4 工程健壮性与流式进度**（多风格 Prompt + 并发分块摘要 + 流式字符进度 + Blinker 清理 + 并发锁）
- [x] **v0.5 数据持久化、多模型管理与分层重构**（SQLite 三表 + 历史侧边栏 + 供应商/模型热切换 + `app/` 六层结构）
- [x] **v0.6 单视频 RAG 问答与离线脑图**（BM25 检索 + Function Calling 3 工具 + 自动降级 + 可折叠树形导图）
- [x] **v0.6b 跨视频全局知识库检索**（全局 IDF/avgdl BM25 + `video_id` 去重 + 跨视频 3 工具 + 可点击溯源引用）
- [x] **v0.7 容器化部署**（`Dockerfile` + `docker-compose.yml` + Nginx 反向代理与健康检查门控）
- [x] **v0.8 界面美化与进度体验升级**（奶油手账风 + 线条小狗联动动画 + `＋ 新建` 任务 + 思考/流式 4 步微进度条 + 心跳与超时保护）
- [x] **v0.9 知识图谱、书签标注与线条小狗 IP 风格重绘**（`graph.html` 节点画布 + 拖拽坐标持久化 + 分层排版 + 曲线切线箭头 + 图谱内笔记弹窗 + 书签/关联管理 + 马尔济斯与小金毛双狗动画）
- [x] **v1.0 TingShuo 能力融合、Windows 免安装 exe 与一键灰度发布**（初版 LLM 自动纠错〔v1.1.0 起已替换为 asr-polish 离线术语订正〕+ SRT/LRC/MD 字幕导出、运行日志中心、`launcher.py`/`bilinote.spec`/`build_exe.ps1` 打包链路、exe 版本资源与 `/api/sys_health` 版本同步、`release.ps1` 干净灰度包 + manifest）

<details>
<summary>点击展开各阶段详细验收清单</summary>

- [x] **v0.1**：`yt-dlp` 拉音频 → `faster-whisper` 转写并缓存 `.transcript.json` → OpenAI 兼容协议生成 `.md`
- [x] **v0.2**：`POST /api/generate_note`、`GET /api/task_status/{task_id}`、`os.replace` 原子写快照
- [x] **v0.3a**：`BaseDownloader` 抽象、防 SSRF 域名白名单、排除 B 站 `danmaku`、`yt-dlp[default,deno]`、单页 `index.html`
- [x] **v0.3b**：Prompt 输出 `[MM:SS]` 与 `*[Screenshot:MM:SS]`、正则替换 `?t=` / `&t=s` 跳转链接、`StaticFiles` 挂载截图目录、自动清理临时大视频、预览/源码切换
- [x] **v0.4**：5 种 Prompt 风格 + `extras`、并发 Map-Reduce 分块摘要、`stream=True` 流式输出 + 节流快照 + 字符/速度进度条、Blinker 事件清理、按 `video_id` 并发互斥锁
- [x] **v0.5**：SQLite 三表（`video_tasks` / `providers` / `models`）、WAL 模式与外键级联、`.env` 自动种子化、API Key 脱敏、历史任务侧边栏、网页在线切换/管理供应商与模型、重构为 `main.py` + `frontend/` + `app/` 六层结构
- [x] **v0.6**：中英 BM25 滑窗索引（`allow_nan=False`）、`lookup_transcript` / `get_video_info` / `get_note_content` 三工具 + 不支持 `tools` 模型的纯 RAG 降级、工具调用与引用可视化、离线可折叠脑图、删任务同步清索引
- [x] **v0.6b**：`search_all()` 全局重算 `df`/`avgdl` + `video_id` 去重 + 单视频上限 `max_per_video=2`、`list_videos` / `search_all_videos` / `get_video_note` 三工具、`POST /api/chat/search_all` 纯检索接口、可点击跳回原笔记的溯源标签
- [x] **v0.7**：`.dockerignore`、`Dockerfile`（`uv` 分层缓存）、`nginx/default.conf`（直出静态前端与截图 + 反代 API/文档）、`docker-compose.yml`（健康检查门控 + `./work` 与 `hf_cache` 持久卷）
- [x] **v0.8**：奶油手账点阵风、原创内联 SVG 线条小狗（顶栏/8 阶段联动/进度条领跑/空状态瞌睡/动效开关）、左侧 `＋ 新建` 按钮、1s 心跳线程、思考 Token 独立统计、`LLM_READ_TIMEOUT_SEC` 超时保护与 4 步微进度条
- [x] **v0.9**：`frontend/graph.html` 知识图谱画布（Dify 风格节点卡片、贝塞尔连线、拖拽保存 `graph_x`/`graph_y`、BFS 分层排版、端口拉线、连线标签编辑、选中高亮关联网络）；箭头按曲线末端切线绘制并与线平行；背景盲文字符画马尔济斯+金毛水印；图谱内笔记弹窗（预览/源码/脑图 + 重命名/关联/书签/选中文字标注）；SQLite 新增 `note_links`、`note_annotations` 两表与 `graph_x`/`graph_y` 迁移；前端小狗全部重绘为「线条小狗」马尔济斯 + 小金毛风格（歪头、耳朵扑扇、摇尾、爱心、汗滴、zzz 等动效）；修复 `init_db()` 建表语法错误导致的 502
- [x] **v1.0**：`app/services/transcript_ops.py`（`auto_correct` 保段数与时间戳、`to_srt`/`to_lrc`/`to_md_transcript`）+ `GET /api/tasks/{task_id}/transcript` 与下载接口；`app/services/log_buffer.py` + `/logs.html`；`launcher.py` / `app/paths.py` / `bilinote.spec` / `build_exe.ps1`（onedir 窗口版、VC++ 运行时统一、单实例与优雅退出）；`app/version.py` 单一版本来源贯穿 exe 版本资源、启动横幅、`/api/sys_health` 与网页徽章；`release.ps1` 自动升号、停旧进程、重打包并产出不含 `work\` / `.env` 的灰度 zip 与 `manifest.json`

</details>