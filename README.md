# BiliNote Mini

受 [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) 启发的学习复现项目，以渐进式方式手写拆解 AI 视频笔记工具的核心架构（核心管道 → 异步状态机 → 可插拔下载器 → 字幕优先降级 → 富媒体后处理 → 流式进度与工程健壮性）。

## 当前已实现功能（v0.4）

- **可插拔下载层**：`BaseDownloader` 抽象基类 + `BilibiliDownloader` / `YouTubeDownloader` 工厂分发，支持防 SSRF 域名白名单校验及按需下载 `<=480p` 低清视频流
- **字幕优先与降级转写**：优先抓取平台字幕（B 站显式排除 `danmaku` 弹幕，YouTube 支持 Cookie 与 Deno 解算），命中跳过音频下载与转写；无字幕自动降级为 `faster-whisper` 本地转写
- **异步任务调度与并发安全**：`ThreadPoolExecutor` 并发执行 + 8 阶段状态机 + `{task_id}.status.json` 原子写入（`os.replace` 含 Windows 冲突重试），并按 `video_id` 加锁防止重复下载/转写撞文件
- **多风格 Prompt 模板**：支持 `detailed`（详细笔记）、`concise`（精简要点）、`tutorial`（教程步骤）、`academic`（学术严谨）、`meeting`（会议纪要）及自定义附加要求 `extras`
- **长视频并发分块摘要与流式输出**：
  - 短视频 `stream=True` 流式直出；长视频（超过 `CHUNK_MAX_CHARS`）走 **并发 Map 提取 + 流式 Reduce 汇总**
  - 内置指数退避重试（自动跳过 400/401 等配置错误）与 `0.4s` 节流快照更新
- **事件解耦清理（Blinker）**：转写缓存落盘后发信号清理临时音频，任务完成/失败发信号清理临时视频文件
- **`FORMATTING` 富媒体后处理**：
  - **时间戳跳转链接**：正则将 `[MM:SS]` 替换为 B 站 `?t=` / YouTube `&t=s` 可点击链接
  - **FFmpeg 关键帧自动截图**：仅在开启截图且 LLM 输出 `*[Screenshot:MM:SS]` 时按需拉流、`-ss` 快进截帧（单任务上限 8 张），通过 `StaticFiles` 挂载 `/static/screenshots`
- **零依赖 Web 界面**：原生 HTML/CSS/JS 单页，支持风格下拉框、附加要求、功能开关、`task_id` 输出/查询、`1s` 轮询实时进度条（字符数/字每秒/耗时/预估百分比）及防 XSS 的流式 Markdown 预览/源码切换

## 环境要求

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)（包与虚拟环境管理）
- FFmpeg（确保 `ffmpeg` 和 `ffprobe` 在 `PATH` 中）

## 快速启动

```bash
# 1. 安装依赖（含 yt-dlp[default,deno] 与 blinker）
uv sync

# 2. 配置环境变量
cp .env.example .env
# 编辑 .env 填入你的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

# 3. 启动服务
uv run uvicorn api:app --reload --port 8483
```

启动后访问：
- Web 界面：`http://127.0.0.1:8483/`
- 接口文档：`http://127.0.0.1:8483/docs`

### 可选环境变量（`.env`）

```env
# 平台 Cookie（按需开启）
# BILI_COOKIE=
# YT_COOKIE_FILE=youtube_cookies.txt
# YT_COOKIES_FROM_BROWSER=firefox

# 截图公网/本地访问前缀（默认 http://127.0.0.1:8483）
# PUBLIC_BASE_URL=http://127.0.0.1:8483

# 长视频分块阈值与 Map 并发度（免费限流严可设 CHUNK_MAP_WORKERS=1）
# CHUNK_MAX_CHARS=10000
# CHUNK_MAP_WORKERS=2

# 是否通过 Blinker 事件自动清理临时音视频（默认 true）
# CLEANUP_TEMP_MEDIA=true
```

### 核心接口

- `GET /api/sys_health`：健康检查
- `GET /api/styles`：获取预设笔记风格列表
- `POST /api/generate_note`：提交任务（立即返回 `task_id`）
  ```json
  {
    "video_url": "https://www.bilibili.com/video/BVxxxxxxxx",
    "style": "detailed",
    "extras": "",
    "enable_link": true,
    "enable_screenshot": false
  }
  ```
- `GET /api/task_status/{task_id}`：查询状态、实时 `progress`（`chars_generated`、`speed_cps`、`elapsed_sec`、`percent`、`partial_markdown`）及最终 `result`

## 目录结构

```text
├── api.py              # FastAPI 入口、线程池、并发锁、静态挂载与流水线编排
├── task_store.py       # 8 阶段状态枚举与原子 JSON 快照（含 Windows 重试）
├── transcriber.py      # faster-whisper 本地转写
├── prompt_builder.py   # 多风格 Prompt 预设与时间戳/截图规则拼装
├── chunker.py          # 按段落边界切分的长文本分块器
├── summarizer.py       # 流式 LLM 调用、并发 Map-Reduce 与退避重试
├── events.py           # Blinker 生命周期事件与临时媒体清理
├── media.py            # FORMATTING 后处理：FFmpeg 截帧与跳转链接替换
├── index.html          # 单页轮询前端（进度条、流式预览/源码切换）
└── downloaders/        # 下载器抽象与平台实现
    ├── __init__.py     # URL 校验与工厂函数
    ├── base.py         # BaseDownloader、VTT/SRT 解析与音视频下载
    ├── bilibili.py     # Bilibili 适配器
    └── youtube.py      # YouTube 适配器（支持 Cookie 配置）
```

## 路线图

```mermaid
flowchart LR
    V1["v0.1 CLI 闭环"] --> V2["v0.2 异步状态机"]
    V2 --> V3A["v0.3a 字幕优先 + 简版UI"]
    V3A --> V3B["v0.3b 链接 + 截图"]
    V3B --> V4["v0.4 分块 + 流式 + 事件"]
    V4 --> V5["v0.5 SQLite 持久化"]
    V5 --> V6["v0.6 RAG 问答"]
```

- [x] **v0.1 CLI 最小闭环**（下载 → Whisper → LLM）
- [x] **v0.2 FastAPI 后端骨架**（线程池 + 8 阶段状态机 + 原子快照）
- [x] **v0.3a 下载器抽象与字幕优先**（URL 校验 + Deno 解算 + 极简轮询网页）
- [x] **v0.3b `FORMATTING` 后处理**（时间跳转链接 + FFmpeg 关键帧截图 + Markdown 预览）
- [x] **v0.4 工程健壮性与流式进度**（多风格 Prompt + 并发分块摘要 + 流式字符进度 + Blinker 清理 + 并发锁）
- [ ] **v0.5 数据持久化**（SQLite 存供应商/模型/历史记录）
- [ ] **v0.6 进阶交互**（RAG 视频问答 + 思维导图视图）

<details>
<summary>点击展开各阶段详细验收清单</summary>

- [x] **v0.1**：`yt-dlp` 拉音频 → `faster-whisper` 转写并缓存 `.transcript.json` → OpenAI 兼容协议生成 `.md`
- [x] **v0.2**：`POST /api/generate_note`、`GET /api/task_status/{task_id}`、`os.replace` 原子写快照
- [x] **v0.3a**：`BaseDownloader` 抽象、防 SSRF 域名白名单、排除 B 站 `danmaku`、`yt-dlp[default,deno]`、单页 `index.html`
- [x] **v0.3b**：Prompt 输出 `[MM:SS]` 与 `*[Screenshot:MM:SS]`、正则替换 `?t=` / `&t=s` 跳转链接、`StaticFiles` 挂载截图目录、自动清理临时大视频、预览/源码切换
- [x] **v0.4**：5 种 Prompt 风格 + `extras`、并发 Map-Reduce 分块摘要、`stream=True` 流式输出 + 节流快照 + 字符/速度进度条、Blinker 事件清理、按 `video_id` 并发互斥锁
- [ ] **v0.5**：SQLite 三表（`providers` / `models` / `video_tasks`）、网页切换模型与历史列表
- [ ] **v0.6**：转录切片向量检索 + Function Calling 问答工具、Markmap 导图

</details>