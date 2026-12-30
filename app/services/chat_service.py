import json
import os
from pathlib import Path
from typing import Any

from openai import APIStatusError, BadRequestError, OpenAI

from app.db.sqlite import get_task, resolve_model_config
from app.gpt.prompt_builder import format_mmss
from app.services.pipeline import WORK_DIR
from app.services.vector_store import build_index, get_index_status, search
from app.db.sqlite import get_task, list_tasks, resolve_model_config
from app.services.vector_store import build_index, get_index_status, search, search_all

# 对齐原版 BiliNote 的 3 个内置工具
CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_transcript",
            "description": "按关键词或时间范围（秒）回查视频原始带时间戳转录文本。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "要查找的关键词（可选，留空时配合 start_sec/end_sec 使用）",
                    },
                    "start_sec": {
                        "type": "integer",
                        "description": "起始秒数（可选）",
                    },
                    "end_sec": {
                        "type": "integer",
                        "description": "结束秒数（可选）",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_video_info",
            "description": "获取当前视频的标题、平台、链接、生成风格、使用模型等元信息。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_note_content",
            "description": "读取当前视频已经生成的完整 Markdown 总结笔记内容。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _load_segments(task_row: dict[str, Any]) -> list[dict]:
    video_id = (task_row.get("video_id") or "").strip()
    if not video_id:
        return []
    cache_path = WORK_DIR / f"{video_id}.transcript.json"
    if not cache_path.exists():
        return []
    return json.loads(cache_path.read_text(encoding="utf-8"))


def _load_note_markdown(task_row: dict[str, Any]) -> str:
    md_path = Path(task_row["markdown_path"]) if task_row.get("markdown_path") else None
    if not md_path or not md_path.exists():
        return ""
    return md_path.read_text(encoding="utf-8", errors="ignore")


def ensure_task_index(task_id: str, force_rebuild: bool = False) -> dict[str, Any]:
    task = get_task(task_id)
    if not task:
        raise ValueError("任务不存在")

    if not force_rebuild:
        status = get_index_status(task_id)
        if status["indexed"]:
            return status

    segments = _load_segments(task)
    if not segments:
        raise ValueError("未找到该视频的转录缓存（.transcript.json），请先完成笔记生成")

    return build_index(task_id, task, segments)


def _exec_tool(
    name: str,
    args: dict[str, Any],
    task_row: dict[str, Any],
) -> str:
    if name == "get_video_info":
        return json.dumps(
            {
                "title": task_row.get("title", ""),
                "platform": task_row.get("platform", ""),
                "video_url": task_row.get("video_url", ""),
                "video_id": task_row.get("video_id", ""),
                "style": task_row.get("style", ""),
                "model_name": task_row.get("model_name", ""),
                "transcript_source": task_row.get("transcript_source", ""),
            },
            ensure_ascii=False,
        )

    if name == "get_note_content":
        md = _load_note_markdown(task_row)
        return md[:6000] if md else "（暂无笔记内容）"

    if name == "lookup_transcript":
        segments = _load_segments(task_row)
        keyword = str(args.get("keyword") or "").strip().lower()
        start_sec = args.get("start_sec")
        end_sec = args.get("end_sec")

        matched = []
        for s in segments:
            st = float(s.get("start", 0.0))
            txt = (s.get("text") or "").strip()
            if start_sec is not None and st < float(start_sec):
                continue
            if end_sec is not None and st > float(end_sec):
                continue
            if keyword and keyword not in txt.lower():
                continue
            matched.append(f"[{format_mmss(st)}] {txt}")
            if len(matched) >= 25:
                break

        return "\n".join(matched) if matched else "未找到匹配的转录片段，请尝试换个关键词或放宽时间范围。"

    return f"未知工具: {name}"


def _build_client(model_id: int | None) -> tuple[OpenAI, str]:
    cfg = resolve_model_config(model_id)
    if model_id is not None and cfg is None:
        raise ValueError("指定的模型不存在或所属供应商已禁用")

    api_key = cfg["api_key"] if cfg else os.environ["LLM_API_KEY"]
    base_url = cfg["base_url"] if cfg else os.environ["LLM_BASE_URL"]
    model_name = cfg["model_name"] if cfg else os.environ["LLM_MODEL"]
    return OpenAI(api_key=api_key, base_url=base_url), model_name


def ask_video_question(
    task_id: str,
    question: str,
    history: list[dict[str, str]] | None = None,
    model_id: int | None = None,
    max_tool_steps: int = 3,
) -> dict[str, Any]:
    task = get_task(task_id)
    if not task:
        raise ValueError("任务不存在")

    # 1. 确保索引就绪并做初始 BM25 检索
    ensure_task_index(task_id, force_rebuild=False)
    hits = search(task_id, question, top_k=4)
    context_text = "\n\n".join(
        f"--- 片段 ({h['time_label']}) ---\n{h['text']}" for h in hits
    )
    citations = [
        {"time_label": h["time_label"], "start": h["start"], "score": h.get("score", 0.0)}
        for h in hits
        if h["chunk_id"] >= 0
    ]

    system_prompt = (
        "你是一个视频内容问答助手，请严格依据视频转录和笔记回答用户问题，尽量保留关键时间戳（如 [01:25]）。\n"
        "如果下方初始检索片段不足以回答，可以主动调用 lookup_transcript、get_video_info 或 get_note_content 工具补查。\n"
        "回答不了的内容请如实说明视频中未提及，不要编造。\n\n"
        f"视频标题：{task.get('title') or task.get('video_url')}\n"
        f"初始检索到的相关片段：\n{context_text}"
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for m in (history or [])[-8:]:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})

    client, model_name = _build_client(model_id)
    tool_trace: list[dict[str, Any]] = []
    mode = "agent"

    try:
        # 2. Function Calling 最多循环 3 轮，防止无限调用
        for _ in range(max_tool_steps):
            resp = client.chat.completions.create(
                model=model_name,
                messages=messages,
                tools=CHAT_TOOLS,
                tool_choice="auto",
            )
            msg = resp.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None) or []

            if not tool_calls:
                return {
                    "answer": (msg.content or "").strip(),
                    "citations": citations,
                    "tool_calls": tool_trace,
                    "mode": mode,
                    "model_name": model_name,
                }

            # 手动构造干净字典，兼容各家 OpenAI 协议服务商
            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )
            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_output = _exec_tool(tc.function.name, args, task)
                tool_trace.append({"name": tc.function.name, "args": args})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_output,
                    }
                )

        # 达到最大轮次后做一次无工具收口总结
        final_resp = client.chat.completions.create(model=model_name, messages=messages)
        return {
            "answer": (final_resp.choices[0].message.content or "").strip(),
            "citations": citations,
            "tool_calls": tool_trace,
            "mode": mode,
            "model_name": model_name,
        }

    except (BadRequestError, APIStatusError) as exc:
        # 兼容不支持 Function Calling 的免费/本地小模型：优雅降级为纯 RAG（附带笔记摘要）
        if isinstance(exc, APIStatusError) and exc.status_code not in (400, 404, 422, 501):
            raise
        mode = "rag_fallback"
        note_excerpt = _load_note_markdown(task)[:4000]
        fallback_msgs = [
            {
                "role": "system",
                "content": (
                    f"{system_prompt}\n\n"
                    f"参考笔记内容：\n{note_excerpt or '（无）'}"
                ),
            },
            *[m for m in messages[1:] if m.get("role") in ("user", "assistant")],
        ]
        fb_resp = client.chat.completions.create(model=model_name, messages=fallback_msgs)
        return {
            "answer": (fb_resp.choices[0].message.content or "").strip(),
            "citations": citations,
            "tool_calls": [],
            "mode": mode,
            "model_name": model_name,
        }
    
# ==================== v0.6b 跨视频全局知识库 ====================

KB_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_videos",
            "description": "列出当前知识库中所有已索引的历史视频（含 task_id、标题、平台、生成时间）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_all_videos",
            "description": "在所有历史视频的转录切片中执行全局 BM25 关键词检索。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或短语"},
                    "top_k": {"type": "integer", "description": "返回条数（默认 6，最大 12）"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_video_note",
            "description": "根据 task_id 读取某一条历史视频的完整总结笔记内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "历史任务的 task_id"},
                },
                "required": ["task_id"],
            },
        },
    },
]


def _unique_success_tasks(limit: int = 200) -> list[dict[str, Any]]:
    """取出所有 SUCCESS 任务，并按 video_id 去重（保留最新生成的一条）。"""
    rows = list_tasks(limit=limit)
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for r in rows:
        if r.get("status") != "SUCCESS":
            continue
        key = (r.get("video_id") or "").strip() or r["task_id"]
        if key in seen:
            continue
        seen.add(key)
        unique.append(r)
    return unique


def get_kb_status() -> dict[str, Any]:
    tasks = _unique_success_tasks()
    indexed_count = 0
    total_chunks = 0
    for t in tasks:
        st = get_index_status(t["task_id"])
        if st["indexed"]:
            indexed_count += 1
            total_chunks += st["chunk_count"]
    return {
        "video_count": len(tasks),
        "indexed_count": indexed_count,
        "total_chunks": total_chunks,
    }


def ensure_all_indexes(force_rebuild: bool = False) -> dict[str, Any]:
    tasks = _unique_success_tasks()
    indexed_count = 0
    built_now = 0
    skipped = 0
    total_chunks = 0

    for t in tasks:
        tid = t["task_id"]
        try:
            st = ensure_task_index(tid, force_rebuild=force_rebuild)
            if st.get("indexed"):
                indexed_count += 1
                total_chunks += st.get("chunk_count", 0)
                if force_rebuild:
                    built_now += 1
        except ValueError:
            skipped += 1

    return {
        "video_count": len(tasks),
        "indexed_count": indexed_count,
        "built_now": built_now,
        "skipped": skipped,
        "total_chunks": total_chunks,
    }


def search_knowledge_base(query: str, top_k: int = 8) -> list[dict[str, Any]]:
    ensure_all_indexes(force_rebuild=False)
    tasks = _unique_success_tasks()
    return search_all(tasks, query, top_k=max(1, min(20, int(top_k))))


def _exec_kb_tool(name: str, args: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    if name == "list_videos":
        return json.dumps(
            [
                {
                    "task_id": t["task_id"],
                    "title": t.get("title") or t.get("video_url"),
                    "platform": t.get("platform", ""),
                    "created_at": t.get("created_at", ""),
                }
                for t in tasks[:50]
            ],
            ensure_ascii=False,
        )

    if name == "search_all_videos":
        q = str(args.get("query") or "").strip()
        if not q:
            return "query 不能为空"
        top_k = max(1, min(12, int(args.get("top_k") or 6)))
        hits = search_all(tasks, q, top_k=top_k)
        if not hits:
            return "未命中相关片段，请换个关键词重试。"
        return "\n\n".join(
            f"[《{h['title']}》 | task_id={h['task_id']} | {h['time_label']}]\n{h['text']}"
            for h in hits
        )

    if name == "get_video_note":
        tid = str(args.get("task_id") or "").strip()
        row = get_task(tid)
        if not row or row.get("status") != "SUCCESS":
            return f"未找到已完成的视频任务: {tid}"
        md = _load_note_markdown(row)
        return f"《{row.get('title', tid)}》笔记内容：\n{md[:4500]}" if md else "（该任务笔记文件为空）"

    return f"未知工具: {name}"


def ask_knowledge_base(
    question: str,
    history: list[dict[str, str]] | None = None,
    model_id: int | None = None,
    max_tool_steps: int = 3,
) -> dict[str, Any]:
    ensure_all_indexes(force_rebuild=False)
    tasks = _unique_success_tasks()
    if not tasks:
        raise ValueError("知识库中暂无已完成的视频笔记，请先生成至少一条视频笔记")

    hits = search_all(tasks, question, top_k=6, max_per_video=2)
    context_text = "\n\n".join(
        f"--- 来源：《{h['title']}》 | {h['time_label']} | task_id={h['task_id']} ---\n{h['text']}"
        for h in hits
    )
    citations = [
        {
            "task_id": h["task_id"],
            "title": h["title"],
            "time_label": h["time_label"],
            "start": h["start"],
            "score": h.get("score", 0.0),
        }
        for h in hits
        if h.get("chunk_id", -1) >= 0
    ]

    system_prompt = (
        "你是一个个人视频知识库助手，负责综合多个历史视频回答用户问题。\n"
        "请严格依据检索到的片段和工具返回内容作答，引用观点时明确标注出处（如《视频标题》[01:25]）。\n"
        "如果初始检索不足以回答或用户要求列出/对比历史视频，请主动调用 list_videos、search_all_videos 或 get_video_note 工具。\n"
        "知识库中未提及的内容请如实说明，不要编造。\n\n"
        f"当前知识库共有 {len(tasks)} 个唯一视频。\n"
        f"初始跨视频检索片段：\n{context_text}"
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for m in (history or [])[-8:]:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})

    client, model_name = _build_client(model_id)
    tool_trace: list[dict[str, Any]] = []
    mode = "agent"

    try:
        for _ in range(max_tool_steps):
            resp = client.chat.completions.create(
                model=model_name,
                messages=messages,
                tools=KB_TOOLS,
                tool_choice="auto",
            )
            msg = resp.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None) or []

            if not tool_calls:
                return {
                    "answer": (msg.content or "").strip(),
                    "citations": citations,
                    "tool_calls": tool_trace,
                    "mode": mode,
                    "model_name": model_name,
                    "searched_videos": len(tasks),
                }

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )
            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_output = _exec_kb_tool(tc.function.name, args, tasks)
                tool_trace.append({"name": tc.function.name, "args": args})
                messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": tool_output}
                )

        final_resp = client.chat.completions.create(model=model_name, messages=messages)
        return {
            "answer": (final_resp.choices[0].message.content or "").strip(),
            "citations": citations,
            "tool_calls": tool_trace,
            "mode": mode,
            "model_name": model_name,
            "searched_videos": len(tasks),
        }

    except (BadRequestError, APIStatusError) as exc:
        if isinstance(exc, APIStatusError) and exc.status_code not in (400, 404, 422, 501):
            raise
        mode = "rag_fallback"
        fallback_msgs = [m for m in messages if m.get("role") in ("system", "user", "assistant")]
        fb_resp = client.chat.completions.create(model=model_name, messages=fallback_msgs)
        return {
            "answer": (fb_resp.choices[0].message.content or "").strip(),
            "citations": citations,
            "tool_calls": [],
            "mode": mode,
            "model_name": model_name,
            "searched_videos": len(tasks),
        }