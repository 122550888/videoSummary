# BiliNote Mini

受 [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) 启发的学习复现项目，以渐进式方式手写拆解 AI 视频笔记工具的核心架构（核心管道 → 异步状态机 → 可插拔下载器 → 字幕优先降级 → 富媒体后处理 → 流式进度与工程健壮性 → SQLite 持久化与多模型管理 → 分层架构重构 → 单视频/跨视频 RAG 知识库问答与脑图视图）。

## 当前已实现功能（v0.6b）

- **分层包结构（对齐原版 `BiliNote/backend/app/`）**：`main.py` 薄入口 + `routers` / `services` / `downloaders` / `transcriber` / `gpt` / `db` 六层清晰解耦
- **可插拔下载层**：`BaseDownloader` 抽象基类 + `BilibiliDownloader` / `YouTubeDownloader` 工厂分发，支持防 SSRF 域名白名单校验及按需下载 `<=480p` 低清视频流
- **字幕优先与降级转写**：优先抓取平台字幕（B 站显式排除 `danmaku` 弹幕，YouTube 支持 Cookie 与 Deno JS 解算），命中跳过音频下载与转写；无字幕自动降级为 `faster-whisper` 本地转写
- **异步任务调度与并发安全**：`ThreadPoolExecutor` 并发执行 + 8 阶段状态机 + `{task_id}.status.json` 原子写入（`os.replace` 含 Windows 冲突重试），并按 `video_id` 加锁防止重复下载/转写撞文件
- **多风格 Prompt 与长视频分块流式输出**：
  - 预设 5 种风格（`detailed` / `concise` / `tutorial` / `academic` / `meeting`）及自定义附加要求 `extras`
  - 短视频 `stream=True` 流式直出；长视频（超过 `CHUNK_MAX_CHARS`）走 **并发 Map 提取 + 流式 Reduce 汇总**
  - 内置指数退避重试与 `0.4s` 节流快照更新
- **事件解耦清理（Blinker）**：转写缓存落盘后发信号清理临时音频（保留 `.transcript.json` 供重跑与问答检索），任务完成/失败发信号清理临时低清视频
- **`FORMATTING` 富媒体后处理**：
  - **时间戳跳转链接**：正则将 `[MM:SS]` 替换为 B 站 `?t=` / YouTube `&t=s` 可点击链接
  - **FFmpeg 关键帧自动截图**：仅在开启截图且 LLM 输出 `*[Screenshot:MM:SS]` 时按需拉流、`-ss` 快进截帧（单任务上限 8 张），通过 `StaticFiles` 挂载 `/static/screenshots`
- **SQLite 持久化与动态多模型管理（`work/bili_note.db`，WAL 模式）**：
  - **职责分层**：高频流式进度写 `.status.json`，低频结构化数据（`video_tasks`、`providers`、`models`）存 SQLite
  - **历史任务管理**：刷新不丢失、点击秒开历史笔记、一键删除并同步清理 `.md` / `.status.json` / 截图目录 / 问答索引
  - **多供应商/模型热切换**：首次启动自动从 `.env` 种子化默认供应商与模型；网页在线增删供应商/模型、切换默认模型，无需改 `.env` 重启
  - **API Key 安全脱敏**：所有接口统一掩码返回（如 `sk-****abcd`），录入时前置校验纯 ASCII 字符
- **单视频 RAG 问答 + 跨视频全局知识库（零重型向量库依赖）**：
  - **滑窗切片 + 中英 BM25 检索**：持久化为 `work/indexes/{task_id}.index.json`（开启 `allow_nan=False` 防异常浮点污染）
  - **单视频模式**：内置 `lookup_transcript`、`get_video_info`、`get_note_content` 三工具（最多 3 轮防死循环），对不支持 `tools` 的模型自动降级为纯 RAG
  - **跨视频知识库模式（v0.6b）**：重算全局 `df` / `avgdl` 保证长短视频打分公平可比；按 `video_id` 去重（保留最新 `SUCCESS` 笔记）并限制单视频占坑上限（`max_per_video=2`）；内置 `list_videos`、`search_all_videos`、`get_video_note` 三工具及零 LLM 成本纯检索接口 `/api/chat/search_all`
  - **可点击溯源与过程可视化**：对话气泡下方展示模式标签、工具调用记录与来源引用徽章，点击跨视频引用直接跳转回对应历史笔记
- **双栏零依赖 Web 工作台**：左侧历史任务侧边栏 + 右侧工作台（模型/风格选择、附加要求、供应商/模型管理面板、`1s` 轮询进度条），支持 **4 视图切换：`预览` | `源码` | `脑图`（100% 离线可折叠树形导图）| `AI 问答`（支持「当前视频 / 全部视频」切换）**

## 环境要求

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)（包与虚拟环境管理）
- FFmpeg（确保 `ffmpeg` 和 `ffprobe` 在 `PATH` 中）

## 快速启动

```bash
# 1. 安装依赖（含 yt-dlp[default,deno] 与 blinker；SQLite 与 BM25 检索均使用标准库）
uv sync

# 2. 配置环境变量（首次启动会自动导入 SQLite 作为默认供应商与模型）
cp .env.example .env
# 编辑 .env 填入你的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

# 3. 启动服务
uv run uvicorn main:app --reload --port 8483
```

启动后访问：
- Web 工作台：`http://127.0.0.1:8483/`
- 接口文档：`http://127.0.0.1:8483/docs`

### 可选环境变量（`.env`）

```env
# 平台 Cookie（按需开启）
# BILI_COOKIE=
# YT_COOKIE_FILE=youtube_cookies.txt
# YT_COOKIES_FROM_BROWSER=firefox

# 截图访问前缀（默认 http://127.0.0.1:8483）
# PUBLIC_BASE_URL=http://127.0.0.1:8483

# 长视频分块阈值与 Map 并发度（免费限流严可设 CHUNK_MAP_WORKERS=1）
# CHUNK_MAX_CHARS=10000
# CHUNK_MAP_WORKERS=2

# 是否通过 Blinker 事件自动清理临时音视频（默认 true）
# CLEANUP_TEMP_MEDIA=true
```

## 核心接口

- **系统与配置**
  - `GET /api/sys_health`：健康检查
  - `GET /api/styles`：获取预设笔记风格列表
- **供应商与模型管理（`app/routers/llm_config.py`）**
  - `GET /api/providers`、`POST /api/providers`、`DELETE /api/providers/{provider_id}`（Key 脱敏返回）
  - `GET /api/models`、`POST /api/models`、`PUT /api/models/{model_id}/default`、`DELETE /api/models/{model_id}`
- **笔记生成与历史任务（`app/routers/note.py`）**
  - `POST /api/generate_note`：提交任务（立即返回 `task_id`）
    ```json
    {
      "video_url": "https://www.bilibili.com/video/BVxxxxxxxx",
      "style": "detailed",
      "extras": "",
      "enable_link": true,
      "enable_screenshot": false,
      "model_id": null
    }
    ```
  - `GET /api/task_status/{task_id}`：查询实时状态、`progress`（`chars_generated`、`speed_cps`、`elapsed_sec`、`percent`、`partial_markdown`）及最终 `result`
  - `GET /api/tasks`、`GET /api/tasks/{task_id}`、`DELETE /api/tasks/{task_id}`
- **RAG 单视频与跨视频知识库问答（`app/routers/chat.py`）**
  - 单视频：`POST /api/chat/index/{task_id}?force=false`、`GET /api/chat/status/{task_id}`、`POST /api/chat/ask`
  - 跨视频知识库：`POST /api/chat/index_all?force=false`、`GET /api/chat/kb_status`、`POST /api/chat/search_all`（纯 BM25 检索，零 LLM 成本）、`POST /api/chat/ask_all`

## 目录结构

```text
├── main.py                      # 薄入口：FastAPI、lifespan、CORS、静态挂载与路由注册
├── frontend/
│   └── index.html               # 双栏单页工作台（历史栏、模型管理、4 视图与双模式问答）
└── app/
    ├── routers/                 # 接口层（仅负责路由、校验与 HTTP 状态码）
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
    │   └── summarizer.py        # 流式 LLM 调用、并发 Map-Reduce 与退避重试
    └── db/                      # 数据持久层
        └── sqlite.py            # SQLite 引擎（WAL/外键）、三表 DAO、Key 脱敏与种子化
```

> **说明**：当前检索层使用零依赖 BM25（擅长专有名词、命令与字面匹配）；后续如需语义同义词召回，只需替换 `app/services/vector_store.py` 接入 Embedding 向量 + BM25 混合检索（RRF 融合），上层接口与前端无需大改。
>
> **安全提示**：运行时产物（`work/` 下的 `bili_note.db`、`tasks/`、`subs/`、`screenshots/`、`indexes/`、`*.transcript.json`、`*.md`）以及 `.env`、`*cookies*.txt` 均已在 `.gitignore` 中忽略，请勿手动强制提交。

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
```

- [x] **v0.1 CLI 最小闭环**（下载 → Whisper → LLM）
- [x] **v0.2 FastAPI 后端骨架**（线程池 + 8 阶段状态机 + 原子快照）
- [x] **v0.3a 下载器抽象与字幕优先**（URL 校验 + Deno 解算 + 极简轮询网页）
- [x] **v0.3b `FORMATTING` 后处理**（时间跳转链接 + FFmpeg 关键帧截图 + Markdown 预览）
- [x] **v0.4 工程健壮性与流式进度**（多风格 Prompt + 并发分块摘要 + 流式字符进度 + Blinker 清理 + 并发锁）
- [x] **v0.5 数据持久化、多模型管理与分层重构**（SQLite 三表 + 历史侧边栏 + 供应商/模型热切换 + `app/` 六层结构）
- [x] **v0.6 单视频 RAG 问答与离线脑图**（BM25 检索 + Function Calling 3 工具 + 自动降级 + 可折叠树形导图）
- [x] **v0.6b 跨视频全局知识库检索**（全局 IDF/avgdl BM25 + `video_id` 去重 + 跨视频 3 工具 + 可点击溯源引用）
- [ ] **v0.7 容器化部署**（Dockerfile + docker-compose + Nginx 反向代理）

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
- [ ] **v0.7**：多阶段 `Dockerfile`、`docker-compose.yml` 与 `nginx` 反代配置（对齐原版部署编排）

</details>