# BiliNote Mini

受 [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) 启发的学习复现项目，以渐进式方式从零手写拆解 AI 视频笔记工具的全栈架构（核心管道 → 异步状态机 → 可插拔下载器 → 字幕优先降级 → 富媒体后处理 → 流式进度与工程健壮性 → SQLite 持久化与多模型管理 → 分层架构重构 → 单视频/跨视频 RAG 知识库与离线脑图 → Docker + Nginx 容器化部署 → 奶油手账风 UI 与小狗动画）。

## 核心功能总览（v0.8）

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
- **`FORMATTING` 富媒体后处理**：
  - **时间戳跳转链接**：正则将 `[MM:SS]` 替换为 B 站 `?t=` / YouTube `&t=s` 可点击链接
  - **FFmpeg 关键帧自动截图**：仅在开启截图且 LLM 输出 `*[Screenshot:MM:SS]` 时按需拉流、`-ss` 快进截帧（单任务上限 8 张），挂载 `/static/screenshots` 对外访问
- **SQLite 持久化与动态多模型管理（`work/bili_note.db`，WAL 模式）**：
  - **职责分层**：高频流式进度写 `.status.json`，低频结构化数据（`video_tasks`、`providers`、`models`）存 SQLite
  - **历史任务管理**：支持 **`＋ 新建`** 一键清空表单开始新任务（不影响后台运行中的旧任务）、刷新不丢失、点击秒开历史笔记、一键删除并同步清理 `.md` / `.status.json` / 截图目录 / 问答索引
  - **多供应商/模型热切换**：首次启动自动从 `.env` 种子化默认供应商与模型；网页在线增删与切换默认模型，API Key 统一脱敏返回（如 `sk-****abcd`）并前置校验纯 ASCII
- **单视频 RAG 问答 + 跨视频全局知识库（零重型向量库依赖）**：
  - **滑窗切片 + 中英 BM25 检索**：持久化为 `work/indexes/{task_id}.index.json`（开启 `allow_nan=False` 防异常浮点污染）
  - **单视频模式**：`lookup_transcript` / `get_video_info` / `get_note_content` 三工具（最多 3 轮），不支持 `tools` 的模型自动降级为纯 RAG
  - **跨视频知识库模式**：全局重算 `df`/`avgdl` + `video_id` 去重 + 单视频上限 `max_per_video=2`；`list_videos` / `search_all_videos` / `get_video_note` 三工具 + 零 LLM 成本纯检索接口 `/api/chat/search_all`；来源引用徽章可点击跳回对应历史笔记
- **奶油手账风零依赖 Web 工作台（v0.8）**：
  - **100% 离线原创内联 SVG 线条小狗动画**：顶栏可点击伴读小狗（冒爱心）、随 8 阶段状态自动切换动作/道具的联动小狗、进度条领跑小狗、空状态瞌睡小狗，支持 **`动效：开/关`** 切换与系统 `prefers-reduced-motion`
  - 双栏布局，支持 **4 视图切换：`预览` | `源码` | `脑图`（100% 离线可折叠树形导图）| `AI 问答`（支持「当前视频 / 全部视频」切换）**
- **Docker + Nginx 容器编排（v0.7）**：`python:3.11-slim` + `uv` 分层构建、Nginx 直出前端与截图并反代 `/api/`、`depends_on: condition: service_healthy` 健康检查门控、挂载 `./work` 与 Whisper 模型缓存卷 `hf_cache`

## 快速启动

### 方式一：本地开发模式（推荐日常学习调试）

环境要求：Python 3.11+、[uv](https://docs.astral.sh/uv/)、FFmpeg（`ffmpeg` 与 `ffprobe` 在 `PATH` 中）。

```bash
# 1. 安装依赖（含 yt-dlp[default,deno] 与 blinker；SQLite 与 BM25 均使用标准库）
uv sync

# 2. 配置环境变量（首次启动会自动导入 SQLite 作为默认供应商与模型）
cp .env.example .env
# 编辑 .env 填入你的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

# 3. 启动服务
uv run uvicorn main:app --reload --port 8483
```

访问：
- Web 工作台：`http://127.0.0.1:8483/`
- 接口文档：`http://127.0.0.1:8483/docs`

### 方式二：Docker Compose + Nginx 反代模式

环境要求：Docker Engine / Docker Desktop（Windows 需先启动并等待左下角 `Engine running`）。

```bash
# 1. 确保 .env 已配置完成
cp .env.example .env

# 2. 构建并后台启动（Nginx 会等待 backend 健康检查通过后启动）
docker compose up -d --build

# 3. 查看状态与实时日志（过滤高频轮询）
docker compose ps
docker compose logs -f backend | Select-String -NotMatch "/api/task_status"
```

访问：
- Web 工作台：`http://localhost/`
- 接口文档：`http://localhost/docs`
- 健康检查：`http://localhost/api/sys_health`

> **热更新与排障小提示**：
> - 修改 `frontend/index.html`：因已挂载到 Nginx，保存后浏览器 **`Ctrl + F5`** 立即生效，无需重建镜像。
> - 修改 `app/` 下 Python 代码：执行 `docker compose up -d --build backend` 快速重建（依赖层命中缓存）。
> - 前端按钮失灵时优先按 **`F12` → `Console`** 查看 JS 报错；接口异常查看 `docker compose logs --tail=80 backend` 与 `nginx`。
> - 若本机 `80` 端口被占用，将 `docker-compose.yml` 中的 `"80:80"` 改为 `"8080:80"` 并同步更新 `PUBLIC_BASE_URL`。
> - 容器内访问宿主机 Ollama 需将 `Base URL` 改为 `http://host.docker.internal:11434/v1`；YouTube Cookie 需挂载进 `/app/youtube_cookies.txt` 并覆盖 `YT_COOKIE_FILE`。
> - 后端保持单 Worker 运行（`--host 0.0.0.0 --port 8483`），以确保进程内 `ThreadPoolExecutor` 与 `video_id` 锁一致。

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

# 是否通过 Blinker 事件自动清理临时音视频（默认 true）
# CLEANUP_TEMP_MEDIA=true
```

## 核心接口

- **系统与配置**：`GET /api/sys_health`、`GET /api/styles`
- **供应商与模型（`app/routers/llm_config.py`）**：
  - `GET /api/providers`、`POST /api/providers`、`DELETE /api/providers/{provider_id}`（Key 脱敏）
  - `GET /api/models`、`POST /api/models`、`PUT /api/models/{model_id}/default`、`DELETE /api/models/{model_id}`
- **笔记生成与历史（`app/routers/note.py`）**：
  - `POST /api/generate_note`、`GET /api/task_status/{task_id}`
  - `GET /api/tasks`、`GET /api/tasks/{task_id}`、`DELETE /api/tasks/{task_id}`
- **RAG 问答与知识库（`app/routers/chat.py`）**：
  - 单视频：`POST /api/chat/index/{task_id}?force=false`、`GET /api/chat/status/{task_id}`、`POST /api/chat/ask`
  - 跨视频：`POST /api/chat/index_all?force=false`、`GET /api/chat/kb_status`、`POST /api/chat/search_all`、`POST /api/chat/ask_all`

## 目录结构

```text
├── main.py                      # 薄入口：FastAPI、lifespan、CORS、静态挂载与路由注册
├── Dockerfile                   # python:3.11-slim + ffmpeg + uv 分层构建镜像
├── docker-compose.yml           # backend + nginx 双服务编排、健康检查与持久卷
├── .dockerignore                # 排除 .venv / work / .env / Cookie 等无关或敏感文件
├── nginx/
│   └── default.conf             # 静态托管前端与截图、反向代理 /api/ 与 /docs
├── frontend/
│   └── index.html               # 奶油手账风工作台（线条小狗动效、新建/历史、4 视图与双模式问答）
└── app/
    ├── routers/                 # 接口层
    │   ├── note.py              # 笔记生成、风格、状态查询与历史 CRUD
    │   ├── llm_config.py        # 供应商与模型管理接口
    │   └── chat.py              # 单视频 RAG 与跨视频知识库检索/问答接口
    ├── services/                # 业务编排与事件层
    │   ├── pipeline.py          # 核心流水线、ThreadPoolExecutor 与 video_id 并发锁
    │   ├── task_store.py        # 8 阶段状态枚举与原子 JSON 快照（含 Windows 重试）
    │   ├── events.py            # Blinker 生命周期事件与临时媒体清理
    │   ├── media.py             # FORMATTING 后处理：FFmpeg 截帧与跳转链接替换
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
        └── sqlite.py            # SQLite 引擎（WAL/外键）、三表 DAO、Key 脱敏与种子化
```

> **安全提示**：`.env`、`*cookies*.txt` 与 `work/`（含 `bili_note.db` 数据库、字幕缓存、截图、BM25 索引和笔记产物）均已在 `.gitignore` 与 `.dockerignore` 中忽略，请勿手动强制提交。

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

</details>