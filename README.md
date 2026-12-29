# BiliNote Mini

受 [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote) 启发的学习复现项目，以渐进式方式手写拆解 AI 视频笔记工具的核心架构（核心管道 → 异步状态机 → 可插拔下载器 → 字幕优先降级 → 后处理格式化 → 极简轮询界面）。

## 当前已实现功能（v0.3b）

- **可插拔下载层**：`BaseDownloader` 抽象基类 + `BilibiliDownloader` / `YouTubeDownloader` 工厂分发，支持按需下载低清视频流（`<=480p`）用于截图
- **URL 校验**：域名白名单拦截非目标来源（基础防 SSRF）
- **字幕优先策略**：优先抓取平台字幕（B 站显式排除 `danmaku` 弹幕），命中跳过音频下载与转写；无字幕自动降级为 `faster-whisper` 本地转写
- **异步任务调度**：`ThreadPoolExecutor` 并发执行 + 8 阶段状态机 + `{task_id}.status.json` 原子写入（`os.replace`）
- **结果缓存**：按 `video_id` 缓存 `.transcript.json`，调试 Prompt 秒出结果
- **`FORMATTING` 富媒体后处理**：
  - **时间戳跳转链接**：正则将 `[MM:SS]` 替换为可点击跳转原视频指定秒数的链接（B 站 `?t=` / YouTube `&t=s`）
  - **FFmpeg 关键帧自动截图**：仅在开启截图且 LLM 输出 `*[Screenshot:MM:SS]` 时按需拉取低清视频，`-ss` 快进截帧（单任务上限 8 张），通过 `StaticFiles` 挂载 `/static/screenshots` 对外访问，并在 `finally` 中自动清理临时视频
- **零依赖 Web 界面**：原生 HTML/CSS/JS 单页，支持提交 URL、`enable_link` / `enable_screenshot` 功能开关、输出/查询 `task_id`、每 2.5 秒轮询进度，以及防 XSS 的 **Markdown 预览 / 源码切换** 与复制

## 环境要求

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)（包与虚拟环境管理）
- FFmpeg（确保 `ffmpeg` 和 `ffprobe` 在 `PATH` 中）

## 快速启动

```bash
# 1. 安装依赖（含 yt-dlp[default,deno] 用于 YouTube JS 挑战解算）
uv sync

# 2. 配置环境变量
cp .env.example .env
# 编辑 .env 填入你的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL

# 3. 启动服务
uv run uvicorn api:app --reload --port 8483
```

启动后访问：
- 极简网页：`http://127.0.0.1:8483/`
- 接口文档：`http://127.0.0.1:8483/docs`

### 示例请求（`POST /api/generate_note`）

```json
{
  "video_url": "https://www.bilibili.com/video/BVxxxxxxxx",
  "enable_link": true,
  "enable_screenshot": false
}
```

## 目录结构

```text
├── api.py              # FastAPI 入口、线程池、静态截图挂载与流水线编排
├── task_store.py       # 8 阶段状态枚举与原子 JSON 快照
├── transcriber.py      # faster-whisper 本地转写
├── summarizer.py       # OpenAI 兼容协议 LLM 总结（支持链接/截图 Prompt 开关）
├── media.py            # FORMATTING 后处理：FFmpeg 截帧、跳转链接替换与临时文件清理
├── index.html          # 单页轮询前端（含开关、预览/源码切换）
└── downloaders/        # 下载器抽象与平台实现
    ├── __init__.py     # URL 校验与工厂函数
    ├── base.py         # BaseDownloader、VTT/SRT 解析与低清视频下载
    ├── bilibili.py     # Bilibili 适配器
    └── youtube.py      # YouTube 适配器（支持 Cookie 配置）
```

## 路线图

```mermaid
flowchart LR
    V1["v0.1 CLI 闭环"] --> V2["v0.2 异步状态机"]
    V2 --> V3A["v0.3a 字幕优先 + 简版UI"]
    V3A --> V3B["v0.3b 链接 + 截图"]
    V3B --> V4["v0.4 长视频分块 + 事件"]
    V4 --> V5["v0.5 SQLite 持久化"]
    V5 --> V6["v0.6 RAG 问答"]
```

- [x] **v0.1 CLI 最小闭环**（下载 → Whisper → LLM）
- [x] **v0.2 FastAPI 后端骨架**（线程池 + 8 阶段状态机 + 原子快照）
- [x] **v0.3a 下载器抽象与字幕优先**（URL 校验 + Deno 解算 + 极简轮询网页）
- [x] **v0.3b `FORMATTING` 后处理**（时间跳转链接 + FFmpeg 关键帧截图 + Markdown 预览）
- [ ] **v0.4 工程健壮性**（长文本分块 + 多风格 Prompt + 事件清理）
- [ ] **v0.5 数据持久化**（SQLite 存供应商/模型/历史记录）
- [ ] **v0.6 进阶交互**（RAG 视频问答 + 思维导图视图）

<details>
<summary>点击展开各阶段详细验收清单</summary>

- [x] **v0.1**：`yt-dlp` 拉音频 → `faster-whisper` 转写并缓存 `.transcript.json` → OpenAI 兼容协议生成 `.md`
- [x] **v0.2**：`POST /api/generate_note`、`GET /api/task_status/{task_id}`、`os.replace` 原子写快照
- [x] **v0.3a**：`BaseDownloader` 抽象、防 SSRF 域名白名单、排除 B 站 `danmaku`、`yt-dlp[default,deno]`、单页 `index.html`
- [x] **v0.3b**：Prompt 输出 `[MM:SS]` 与 `*[Screenshot:MM:SS]`、正则替换 `?t=` / `&t=s` 跳转链接、`StaticFiles` 挂载截图目录、自动清理临时大视频、预览/源码切换
- [ ] **v0.4**：长视频 Map-Reduce 分块摘要、多风格 Prompt 模板、Blinker 清理事件
- [ ] **v0.5**：SQLite 三表（`providers` / `models` / `video_tasks`）、网页切换模型与历史列表
- [ ] **v0.6**：转录切片向量检索 + Function Calling 问答工具、Markmap 导图

</details>