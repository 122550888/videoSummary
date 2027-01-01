"""基于 asr-polish 的中文 ASR 术语订正与字幕导出。

1. ``auto_correct()``：调用 ``asr-polish`` 的术语订正引擎，修正 ASR 把
   SQL / Python / 异步 / 缓存 等中文技术术语转成的同音、形近错字。
   离线、零第三方依赖、零 LLM 调用；依赖整篇词频与上下文佐证避免误改，
   仅替换命中的错字片段，严格保持段数、时间戳、顺序及换行/缩进/列表等原有格式不变。
2. ``to_srt()`` / ``to_lrc()`` / ``to_md_transcript()``：把 segments 导出为
   SubRip（SRT）、歌词（LRC）、Markdown 逐字稿三种格式（对应 TingShuo 的 -f srt|lrc|md）。

可选自定义词表：设置环境变量 ``ASR_POLISH_LEXICON`` 指向 JSON 词表；
未设置时使用 asr-polish 内置词表并自动合并用户词表
（Windows: ``%APPDATA%/asr-polish/lexicon.json``）。
任何异常一律回退为原片段，不让订正环节拖垮主流程。
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable

from asr_polish import Corrector, Lexicon

from app.gpt.prompt_builder import format_mmss

# 用换行拼成整篇文本后再订正，让 asr-polish 的「文档级主题证据」生效。
# 只按订正结果里的精确 [start, end) 偏移替换命中的错字，绝不重建或规范化原文，
# 从而完整保留每段内的换行、缩进、列表符号、首尾空格等原有格式。
_SEGMENT_SEP = "\n"


def _load_lexicon() -> Lexicon | None:
    """读取可选的项目自定义词表；未配置时交给 asr-polish 默认逻辑。"""
    path = os.getenv("ASR_POLISH_LEXICON", "").strip()
    return Lexicon(path) if path else None


def auto_correct(
    segments: list[dict],
    on_progress: Callable[..., None] | None = None,
    **_legacy_kwargs: object,
) -> list[dict]:
    """用 asr-polish 订正逐段转录中的同音/形近术语错字，保持段数与时间戳不变。

    ``api_key`` / ``base_url`` / ``model`` 等旧 LLM 参数仅以 ``**_legacy_kwargs``
    兼容保留，不再使用；订正完全在本地完成，无需配置模型。
    """
    if not segments:
        return segments

    start_time = time.monotonic()
    emit_lock = threading.Lock()

    def _emit(msg: str, progress: dict | None = None) -> None:
        if not on_progress:
            return
        with emit_lock:
            try:
                on_progress(msg, progress)
            except TypeError:
                on_progress(msg)

    def _progress_payload() -> dict:
        return {
            "phase": "correcting",
            "percent": 8,
            "correct_done": 1,
            "correct_total": 1,
            "elapsed_sec": round(time.monotonic() - start_time, 1),
        }

    _emit("正在进行 asr-polish 术语订正（离线词表引擎）...", _progress_payload())

    try:
        # 原样拼接（不 strip、不替换换行），同时记录每段在整篇文本中的精确区间
        texts = [str(seg.get("text", "")) for seg in segments]
        pieces: list[str] = []
        spans: list[tuple[int, int, int]] = []  # (段下标, 起点, 终点)
        pos = 0
        for idx, text in enumerate(texts):
            if idx:
                pieces.append(_SEGMENT_SEP)
                pos += len(_SEGMENT_SEP)
            pieces.append(text)
            spans.append((idx, pos, pos + len(text)))
            pos += len(text)
        joined = "".join(pieces)
        result = Corrector(_load_lexicon()).correct(joined)
    except Exception as exc:  # noqa: BLE001 - 订正失败必须回退原转录
        _emit(f"术语订正失败，回退原转录：{str(exc)[:80]}", _progress_payload())
        print(f"[asr-polish] 订正失败，回退原转录：{str(exc)[:120]}", flush=True)
        return segments

    # 把每处订正归属到对应段，并换算为段内偏移
    edits_by_segment: dict[int, list[tuple[int, int, str]]] = {}
    for corr in result.corrections:
        for idx, start, end in spans:
            if start <= corr.start and corr.end <= end:
                edits_by_segment.setdefault(idx, []).append(
                    (corr.start - start, corr.end - start, corr.corrected)
                )
                break

    fixed: list[dict] = []
    changed = 0
    for idx, seg in enumerate(segments):
        edits = edits_by_segment.get(idx)
        if not edits:
            fixed.append(seg)
            continue
        new_text = texts[idx]
        for a, b, replacement in sorted(edits, key=lambda item: -item[0]):
            new_text = new_text[:a] + replacement + new_text[b:]
        if new_text != texts[idx]:
            item = dict(seg)
            item["text"] = new_text
            fixed.append(item)
            changed += 1
        else:
            fixed.append(seg)

    elapsed = round(time.monotonic() - start_time, 1)
    summary = result.summary()
    _emit(
        f"术语订正完成：修正 {changed}/{len(segments)} 段（{summary}，耗时 {elapsed}s）",
        _progress_payload(),
    )
    print(
        f"[asr-polish] {summary}，修正 {changed}/{len(segments)} 段，耗时 {elapsed}s",
        flush=True,
    )
    return fixed


# ---------------------------------------------------------------------------
# 字幕导出（SRT / LRC / Markdown 逐字稿）—— 对应 TingShuo 的 -f srt|lrc|md
# ---------------------------------------------------------------------------

def _srt_ts(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds) * 1000)))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(segments: list[dict]) -> str:
    blocks: list[str] = []
    for idx, seg in enumerate(segments, 1):
        start = float(seg.get("start", 0))
        end = float(seg.get("end", start + 1))
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        blocks.append(f"{idx}\n{_srt_ts(start)} --> {_srt_ts(end)}\n{text}\n")
    return "\n".join(blocks)


def to_lrc(segments: list[dict], title: str = "") -> str:
    lines: list[str] = []
    if title:
        lines.append(f"[ti:{title}]")
    lines.append("[re:BiliNote Mini]")
    lines.append("")
    for seg in segments:
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        total_cs = max(0, int(round(float(seg.get("start", 0)) * 100)))
        m, rem = divmod(total_cs, 6000)
        s, cs = divmod(rem, 100)
        lines.append(f"[{m:02d}:{s:02d}.{cs:02d}]{text}")
    return "\n".join(lines) + "\n"


def to_md_transcript(segments: list[dict]) -> str:
    """按时间段分组的 Markdown 逐字稿（无 LLM 时的简单分段，TingShuo 的 fallback）。"""
    if not segments:
        return ""
    chunks: list[str] = []
    bucket: list[str] = []
    bucket_start: float | None = None
    for seg in segments:
        start = float(seg.get("start", 0))
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        if bucket_start is None:
            bucket_start = start
        bucket.append(text)
        # 每 ~60 秒或累计 ~300 字切一段
        if start - bucket_start >= 60 or sum(len(x) for x in bucket) >= 300:
            chunks.append(f"### [{format_mmss(bucket_start)}]\n\n" + " ".join(bucket))
            bucket, bucket_start = [], None
    if bucket:
        chunks.append(f"### [{format_mmss(bucket_start or 0)}]\n\n" + " ".join(bucket))
    return "\n\n".join(chunks) + "\n"
