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
    on_event: Callable[[dict], None] | None = None,
    max_retries: int = 3,
) -> str:
    """流式调用 LLM，区分思考 Token / 正文 Token / 重试事件。"""
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        pieces: list[str] = []
        emitted_chars = 0
        emitted_reasoning = 0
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
                delta_obj = event.choices[0].delta
                delta = getattr(delta_obj, "content", None) or ""
                reasoning = (
                    getattr(delta_obj, "reasoning_content", None)
                    or getattr(delta_obj, "reasoning", None)
                    or ""
                )

                if reasoning and on_event:
                    emitted_reasoning += len(reasoning)
                    on_event({"type": "reasoning", "delta_len": len(reasoning)})

                if not delta:
                    continue
                pieces.append(delta)
                emitted_chars += len(delta)
                if on_event:
                    on_event(
                        {
                            "type": "content",
                            "delta_len": len(delta),
                            "text": "".join(pieces),
                        }
                    )
            return "".join(pieces).strip()
        except (RateLimitError, APIConnectionError, APITimeoutError) as exc:
            last_exc = exc
        except APIStatusError as exc:
            if exc.status_code not in (429, 500, 502, 503, 504):
                raise
            last_exc = exc

        if attempt < max_retries:
            wait = 2 ** attempt
            short_err = str(last_exc).splitlines()[0][:80]
            print(f"[llm] 第 {attempt}/{max_retries} 次失败，{wait}s 后重试: {short_err}", flush=True)
            if on_event:
                on_event(
                    {
                        "type": "retry",
                        "attempt": attempt,
                        "max_retries": max_retries,
                        "wait": wait,
                        "error": short_err,
                        "rollback_content": emitted_chars,
                        "rollback_reasoning": emitted_reasoning,
                    }
                )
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
    - 内置 1 秒心跳线程：即使等待首字/长思考阶段也持续刷新耗时与子状态
    - 支持动态传入 api_key / base_url / model（来自 SQLite），未传时退回 .env
    """
    final_key = api_key if api_key is not None else os.environ["LLM_API_KEY"]
    final_base = base_url if base_url is not None else os.environ["LLM_BASE_URL"]
    final_model = model if model is not None else os.environ["LLM_MODEL"]
    read_timeout = float(os.getenv("LLM_READ_TIMEOUT_SEC", "45"))

    print(
        f"[llm] connecting model={final_model} base_url={final_base} timeout={read_timeout}s",
        flush=True,
    )

    client = OpenAI(
        api_key=final_key,
        base_url=final_base,
        timeout=read_timeout,  # 纯 float，无需 import httpx
        max_retries=0,         # 统一交给外层 _call_llm_stream 控制重试与日志
    )

    chunks = chunk_segments(segments)
    if not chunks:
        return "", 0, {"chars_generated": 0, "reasoning_chars": 0, "elapsed_sec": 0.0, "speed_cps": 0.0}

    start_ts = time.perf_counter()
    lock = threading.Lock()
    stop_hb = threading.Event()
    full_transcript = format_segments(segments)
    est_final_chars = max(500, min(3000, int(len(full_transcript) * 0.35)))
    total_chunks = len(chunks)

    state: dict = {
        "last_emit": 0.0,
        "total_chars": 0,
        "final_chars": 0,
        "reasoning_chars": 0,
        "chunk_done": 0,
        "phase": "waiting_first_token" if total_chunks == 1 else "map",
        "partial_markdown": "",
        "retry_note": "",
        "stage_label": "waiting_first_token",
    }

    def _build_message(snap: dict, elapsed: float) -> str:
        phase = snap["phase"]
        chars = snap["total_chars"]
        final_c = snap["final_chars"]
        rc = snap["reasoning_chars"]
        cd = snap["chunk_done"]
        if snap["retry_note"]:
            return snap["retry_note"]
        if phase == "waiting_first_token":
            return f"已连接 {final_model}，等待首字响应（已等待 {elapsed:.1f}s）..."
        if phase == "thinking":
            return f"模型正在深度思考（已思考 {rc} 字符，已耗时 {elapsed:.1f}s）..."
        if phase == "streaming":
            return f"正在流式生成笔记（已接收 {chars} 字符，耗时 {elapsed:.1f}s）..."
        if phase == "map":
            if chars == 0 and rc > 0:
                return f"分块思考中（完成 {cd}/{total_chunks}，已思考 {rc} 字符，耗时 {elapsed:.1f}s）..."
            if chars == 0:
                return f"并发分块等待响应中（完成 {cd}/{total_chunks}，已等待 {elapsed:.1f}s）..."
            return f"并发分块总结中（完成 {cd}/{total_chunks}，已生成 {chars} 字符）..."
        if phase == "reduce":
            if final_c == 0 and rc > 0:
                return f"正在汇总思考（已思考 {rc} 字符，耗时 {elapsed:.1f}s）..."
            if final_c == 0:
                return f"分块提取完成，等待汇总首字（已等待 {elapsed:.1f}s）..."
            return f"正在流式汇总最终笔记（已接收 {final_c} 字符，总计 {chars} 字符）..."
        return f"正在处理中（已耗时 {elapsed:.1f}s）..."

    def emit(force: bool = False) -> None:
        if not on_progress:
            return
        now = time.perf_counter()
        with lock:
            if not force and (now - state["last_emit"]) < 0.4:
                return
            state["last_emit"] = now
            snap = dict(state)

        elapsed = max(0.01, now - start_ts)
        chars = snap["total_chars"]
        final_c = snap["final_chars"]
        rc = snap["reasoning_chars"]
        phase = snap["phase"]
        cd = snap["chunk_done"]
        speed = round(chars / elapsed, 1)

        if total_chunks == 1:
            if phase == "waiting_first_token":
                percent = min(12, 3 + int(elapsed * 0.4))
            elif phase == "thinking":
                percent = min(28, 12 + int(rc / 80))
            else:
                percent = min(95, 22 + int(round(73 * final_c / (final_c + max(300, est_final_chars * 0.6)))))
        elif phase == "map":
            percent = min(65, int(round(65 * (cd / max(1, total_chunks)))) + (4 if chars > 0 else 0))
        else:
            reduce_ratio = final_c / (final_c + max(300, est_final_chars * 0.6))
            percent = min(95, 65 + int(round(30 * reduce_ratio)))

        on_progress(
            _build_message(snap, elapsed),
            {
                "phase": phase,
                "model_name": final_model,
                "chunk_done": cd,
                "chunk_total": total_chunks,
                "chars_generated": chars,
                "reasoning_chars": rc,
                "elapsed_sec": round(elapsed, 1),
                "speed_cps": speed,
                "percent": percent,
                "retry_note": snap["retry_note"],
                "partial_markdown": snap["partial_markdown"],
            },
        )

    def _heartbeat() -> None:
        while not stop_hb.wait(1.0):
            emit(force=True)

    hb_thread = threading.Thread(target=_heartbeat, daemon=True)
    hb_thread.start()

    try:
        # ---------- 情况 1：短视频（1 块）流式直出 ----------
        if total_chunks == 1:
            emit(force=True)
            sys_prompt = build_direct_prompt(
                style_key=style,
                extras=extras,
                enable_link=enable_link,
                enable_screenshot=enable_screenshot,
            )
            user_prompt = f"视频标题：{title}\n\n带时间戳的转录内容：\n{full_transcript}"

            def on_direct_event(ev: dict) -> None:
                with lock:
                    if ev["type"] == "reasoning":
                        state["reasoning_chars"] += ev["delta_len"]
                        state["retry_note"] = ""
                        if state["final_chars"] == 0:
                            state["phase"] = "thinking"
                    elif ev["type"] == "content":
                        state["total_chars"] += ev["delta_len"]
                        state["final_chars"] += ev["delta_len"]
                        state["partial_markdown"] = ev["text"]
                        state["retry_note"] = ""
                        state["phase"] = "streaming"
                    elif ev["type"] == "retry":
                        state["total_chars"] = max(0, state["total_chars"] - ev["rollback_content"])
                        state["final_chars"] = max(0, state["final_chars"] - ev["rollback_content"])
                        state["reasoning_chars"] = max(0, state["reasoning_chars"] - ev["rollback_reasoning"])
                        state["partial_markdown"] = ""
                        state["phase"] = "waiting_first_token"
                        state["retry_note"] = (
                            f"第 {ev['attempt']}/{ev['max_retries']} 次请求失败（{ev['error']}），{ev['wait']}s 后重试..."
                        )
                        emit(force=True)
                        return
                emit()

            markdown = _call_llm_stream(client, final_model, sys_prompt, user_prompt, on_event=on_direct_event)
            elapsed = max(0.01, time.perf_counter() - start_ts)
            stats = {
                "chars_generated": len(markdown),
                "reasoning_chars": state["reasoning_chars"],
                "elapsed_sec": round(elapsed, 1),
                "speed_cps": round(len(markdown) / elapsed, 1),
                "model_name": final_model,
                "percent": 95,
            }
            return markdown, 1, stats

        # ---------- 情况 2：长视频（>1 块）并发 Map + 流式 Reduce ----------
        partials = [""] * total_chunks
        workers = min(_get_map_workers(), total_chunks)
        emit(force=True)

        def _run_map_chunk(idx: int, chunk_text: str) -> tuple[int, str]:
            map_sys = build_chunk_map_prompt(
                chunk_index=idx,
                total_chunks=total_chunks,
                enable_link=enable_link,
                enable_screenshot=enable_screenshot,
            )
            map_user = f"视频标题：{title}\n\n第 {idx}/{total_chunks} 段转录：\n{chunk_text}"

            def on_map_event(ev: dict) -> None:
                with lock:
                    if ev["type"] == "reasoning":
                        state["reasoning_chars"] += ev["delta_len"]
                        state["retry_note"] = ""
                    elif ev["type"] == "content":
                        state["total_chars"] += ev["delta_len"]
                        state["retry_note"] = ""
                    elif ev["type"] == "retry":
                        state["total_chars"] = max(0, state["total_chars"] - ev["rollback_content"])
                        state["reasoning_chars"] = max(0, state["reasoning_chars"] - ev["rollback_reasoning"])
                        state["retry_note"] = (
                            f"分块 {idx} 第 {ev['attempt']}/{ev['max_retries']} 次失败（{ev['error']}），{ev['wait']}s 后重试..."
                        )
                        emit(force=True)
                        return
                emit()

            text = _call_llm_stream(client, final_model, map_sys, map_user, on_event=on_map_event)
            return idx, text

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_run_map_chunk, i, ch) for i, ch in enumerate(chunks, 1)]
            for fut in as_completed(futures):
                idx, text = fut.result()
                partials[idx - 1] = text
                with lock:
                    state["chunk_done"] += 1
                emit(force=True)

        with lock:
            state["phase"] = "reduce"
            state["partial_markdown"] = ""
            state["retry_note"] = ""
        emit(force=True)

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

        def on_reduce_event(ev: dict) -> None:
            with lock:
                if ev["type"] == "reasoning":
                    state["reasoning_chars"] += ev["delta_len"]
                    state["retry_note"] = ""
                elif ev["type"] == "content":
                    state["total_chars"] += ev["delta_len"]
                    state["final_chars"] += ev["delta_len"]
                    state["partial_markdown"] = ev["text"]
                    state["retry_note"] = ""
                elif ev["type"] == "retry":
                    state["total_chars"] = max(0, state["total_chars"] - ev["rollback_content"])
                    state["final_chars"] = max(0, state["final_chars"] - ev["rollback_content"])
                    state["reasoning_chars"] = max(0, state["reasoning_chars"] - ev["rollback_reasoning"])
                    state["partial_markdown"] = ""
                    state["retry_note"] = (
                        f"汇总第 {ev['attempt']}/{ev['max_retries']} 次失败（{ev['error']}），{ev['wait']}s 后重试..."
                    )
                    emit(force=True)
                    return
            emit()

        markdown = _call_llm_stream(client, final_model, reduce_sys, reduce_user, on_event=on_reduce_event)
        elapsed = max(0.01, time.perf_counter() - start_ts)
        stats = {
            "chars_generated": state["total_chars"],
            "reasoning_chars": state["reasoning_chars"],
            "elapsed_sec": round(elapsed, 1),
            "speed_cps": round(state["total_chars"] / elapsed, 1),
            "model_name": final_model,
            "percent": 95,
        }
        return markdown, total_chunks, stats
    finally:
        # 务必先停心跳线程再返回，防止后续覆盖 FORMATTING / SUCCESS / FAILED
        stop_hb.set()
        hb_thread.join(timeout=1.5)