import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError

from app.gpt.chunker import chunk_segments
from app.gpt.prompt_builder import (
    build_chunk_map_prompt,
    build_chunk_reduce_prompt,
    build_direct_prompt,
    format_segments,
)

ProgressCallback = Callable[[str, dict], None]


def _get_map_workers() -> int:
    raw = os.getenv("CHUNK_MAP_WORKERS", "2").strip()
    try:
        return max(1, min(6, int(raw)))
    except ValueError:
        return 2


def _call_llm_stream(
    client: OpenAI,
    model: str,
    system_prompt: str,
    user_prompt: str,
    on_chunk: Callable[[int, str], None] | None = None,
    max_retries: int = 3,
) -> str:
    """流式调用 LLM，边接收边回调 (本片新增字符数, 当前累计文本)。"""
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        pieces: list[str] = []
        emitted_chars = 0
        try:
            stream = client.chat.completions.create(
                model=model,
                stream=True,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta.content or ""
                if not delta:
                    continue
                pieces.append(delta)
                emitted_chars += len(delta)
                if on_chunk:
                    on_chunk(len(delta), "".join(pieces))
            return "".join(pieces).strip()
        except (RateLimitError, APIConnectionError, APITimeoutError) as exc:
            last_exc = exc
        except APIStatusError as exc:
            if exc.status_code not in (429, 500, 502, 503, 504):
                raise
            last_exc = exc

        if attempt < max_retries:
            wait = 2 ** attempt
            print(f"[llm] 第 {attempt} 次流式调用失败，{wait}s 后重试: {last_exc}")
            # 如果本次半路失败，通知上层扣回本轮已累计字符数，防止进度虚高
            if on_chunk and emitted_chars > 0:
                on_chunk(-emitted_chars, "")
            time.sleep(wait)

    assert last_exc is not None
    raise last_exc


def summarize(
    title: str,
    segments: list[dict],
    style: str = "detailed",
    extras: str = "",
    enable_link: bool = True,
    enable_screenshot: bool = False,
    on_progress: ProgressCallback | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> tuple[str, int, dict]:
    """
    返回 (markdown, chunk_count, stats)。
    - 支持动态传入 api_key / base_url / model（来自 SQLite），未传时退回 .env
    """
    final_key = api_key if api_key is not None else os.environ["LLM_API_KEY"]
    final_base = base_url if base_url is not None else os.environ["LLM_BASE_URL"]
    final_model = model if model is not None else os.environ["LLM_MODEL"]

    client = OpenAI(
        api_key=final_key,
        base_url=final_base,
    )
    model = final_model

    chunks = chunk_segments(segments)
    if not chunks:
        return "", 0, {"chars_generated": 0, "elapsed_sec": 0.0, "speed_cps": 0.0}

    start_ts = time.perf_counter()
    lock = threading.Lock()
    state = {
        "last_emit": 0.0,
        "total_chars": 0,
        "final_chars": 0,
    }
    full_transcript = format_segments(segments)
    # 估算最终笔记字数（仅用于单块直出/汇总阶段的平滑百分比展示）
    est_final_chars = max(500, min(3000, int(len(full_transcript) * 0.35)))

    def emit(
        message: str,
        phase: str,
        chunk_done: int,
        chunk_total: int,
        partial_markdown: str = "",
        force: bool = False,
    ) -> None:
        if not on_progress:
            return
        now = time.perf_counter()
        with lock:
            if not force and (now - state["last_emit"]) < 0.4:
                return
            state["last_emit"] = now
            elapsed = max(0.01, now - start_ts)
            chars = state["total_chars"]
            final_c = state["final_chars"]

        speed = round(chars / elapsed, 1)
        if chunk_total == 1:
            # 单块直出：按预估目标做渐近百分比（上限 95%，SUCCESS 时跳 100%）
            percent = min(95, int(round(100 * final_c / (final_c + max(300, est_final_chars * 0.6)))))
        elif phase == "map":
            percent = int(round(65 * (chunk_done / max(1, chunk_total))))
        else:
            reduce_ratio = final_c / (final_c + max(300, est_final_chars * 0.6))
            percent = min(95, 65 + int(round(30 * reduce_ratio)))

        on_progress(
            message,
            {
                "phase": phase,
                "chunk_done": chunk_done,
                "chunk_total": chunk_total,
                "chars_generated": chars,
                "elapsed_sec": round(elapsed, 1),
                "speed_cps": speed,
                "percent": percent,
                "partial_markdown": partial_markdown,
            },
        )

    # ---------- 情况 1：短视频（1 块）流式直出 ----------
    if len(chunks) == 1:
        emit("正在连接 LLM，准备流式生成...", "streaming", 0, 1, "", force=True)
        sys_prompt = build_direct_prompt(
            style_key=style,
            extras=extras,
            enable_link=enable_link,
            enable_screenshot=enable_screenshot,
        )
        user_prompt = f"视频标题：{title}\n\n带时间戳的转录内容：\n{full_transcript}"

        def on_direct_chunk(delta_len: int, text_so_far: str) -> None:
            with lock:
                state["total_chars"] = max(0, state["total_chars"] + delta_len)
                state["final_chars"] = max(0, state["final_chars"] + delta_len)
                cur = state["total_chars"]
            emit(
                f"正在流式生成笔记（已接收 {cur} 字符）...",
                "streaming",
                0,
                1,
                text_so_far,
            )

        markdown = _call_llm_stream(client, model, sys_prompt, user_prompt, on_chunk=on_direct_chunk)
        elapsed = max(0.01, time.perf_counter() - start_ts)
        stats = {
            "chars_generated": len(markdown),
            "elapsed_sec": round(elapsed, 1),
            "speed_cps": round(len(markdown) / elapsed, 1),
            "percent": 95,
        }
        return markdown, 1, stats

    # ---------- 情况 2：长视频（>1 块）并发 Map + 流式 Reduce ----------
    total = len(chunks)
    partials = [""] * total
    done_count = 0
    workers = min(_get_map_workers(), total)
    emit(f"长视频已分为 {total} 块，正在并发提取要点（并发 {workers}）...", "map", 0, total, "", force=True)

    def _run_map_chunk(idx: int, chunk_text: str) -> tuple[int, str]:
        map_sys = build_chunk_map_prompt(
            chunk_index=idx,
            total_chunks=total,
            enable_link=enable_link,
            enable_screenshot=enable_screenshot,
        )
        map_user = f"视频标题：{title}\n\n第 {idx}/{total} 段转录：\n{chunk_text}"

        def on_map_chunk(delta_len: int, _text: str) -> None:
            with lock:
                state["total_chars"] = max(0, state["total_chars"] + delta_len)
                cur = state["total_chars"]
                cur_done = done_count
            emit(
                f"并发分块总结中（完成 {cur_done}/{total}，已生成 {cur} 字符）...",
                "map",
                cur_done,
                total,
            )

        text = _call_llm_stream(client, model, map_sys, map_user, on_chunk=on_map_chunk)
        return idx, text

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_map_chunk, i, ch) for i, ch in enumerate(chunks, 1)]
        for fut in as_completed(futures):
            idx, text = fut.result()
            partials[idx - 1] = text
            with lock:
                done_count += 1
                cur_done = done_count
                cur_chars = state["total_chars"]
            emit(
                f"并发分块总结中（完成 {cur_done}/{total}，已生成 {cur_chars} 字符）...",
                "map",
                cur_done,
                total,
                force=True,
            )

    # Reduce 阶段：流式输出最终整篇 Markdown
    emit(f"分块提取完成，正在流式汇总最终笔记...", "reduce", total, total, "", force=True)
    reduce_sys = build_chunk_reduce_prompt(
        style_key=style,
        extras=extras,
        enable_link=enable_link,
        enable_screenshot=enable_screenshot,
    )
    merged = "\n\n---\n\n".join(
        f"### 第 {i} 段要点\n{text}" for i, text in enumerate(partials, 1)
    )
    reduce_user = f"视频标题：{title}\n\n分段要点汇总：\n{merged}"

    def on_reduce_chunk(delta_len: int, text_so_far: str) -> None:
        with lock:
            state["total_chars"] = max(0, state["total_chars"] + delta_len)
            state["final_chars"] = max(0, state["final_chars"] + delta_len)
            cur = state["total_chars"]
        emit(
            f"正在流式汇总最终笔记（总计 {cur} 字符）...",
            "reduce",
            total,
            total,
            text_so_far,
        )

    markdown = _call_llm_stream(client, model, reduce_sys, reduce_user, on_chunk=on_reduce_chunk)
    elapsed = max(0.01, time.perf_counter() - start_ts)
    stats = {
        "chars_generated": state["total_chars"],
        "elapsed_sec": round(elapsed, 1),
        "speed_cps": round(state["total_chars"] / elapsed, 1),
        "percent": 95,
    }
    return markdown, total, stats