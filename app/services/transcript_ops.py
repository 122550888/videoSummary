"""TingShuo 风格的正字与字幕导出。

借鉴 cycleuser/TingShuo 的两项核心能力，补足 BiliNote Mini 目前「只出笔记、
不修转录、不导字幕」的空白：

1. ``auto_correct()``：用 LLM 修正逐段转录里的**错别字 / 口误 / 口头禅**，
   严格保持段数、时间戳与顺序不变（TingShuo 的 ``--auto-correct`` 语义）。
2. ``to_srt()`` / ``to_lrc()`` / ``to_md_transcript()``：把 segments 导出为
   SubRip（SRT）、歌词（LRC）、Markdown 逐字稿三种格式，对应 ``-f srt|lrc|md``。

只依赖标准库 + 已安装的 ``openai``，不引入新依赖。失败时一律回退为原片段，
不让正字环节拖垮主流程。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from openai import OpenAI

from app.gpt.prompt_builder import format_mmss

# 口头禅 / 语气词，与 TingShuo 的 auto-correct 说明保持一致
FILLER_WORDS = ("嗯", "啊", "呃", "那个", "这个", "就是说", "um", "uh", "you know")


def _dump_segments(segments: list[dict]) -> str:
    """把 segments 压成一行一个 JSON 的小对象，方便 LLM 按序号回填。"""
    lines = []
    for idx, seg in enumerate(segments):
        start = format_mmss(seg.get("start", 0))
        body = json.dumps(str(seg.get("text", "")).replace("\n", " ").strip(), ensure_ascii=False)
        lines.append('{"i":%d,"s":"%s","t":%s}' % (idx, start, body))
    return "\n".join(lines)


def _parse_corrected(raw: str, expected: int) -> list[str] | None:
    """从 LLM 输出里提取 JSON（容忍 ```json 围栏与首尾解释文字）。"""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, list) or len(data) != expected:
        return None
    out: list[str] = []
    for item in data:
        if isinstance(item, dict):
            value = item.get("t", item.get("text", ""))
        else:
            value = item
        out.append(str(value).strip())
    return out


def auto_correct(
    segments: list[dict],
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> list[dict]:
    """LLM 自动纠错：保持段数与时间戳不变，仅替换文本。"""
    if not segments or not (api_key and base_url and model):
        return segments
    if on_progress:
        on_progress("正在进行 LLM 自动纠错（错别字 / 口误 / 口头禅）...")

    system = (
        "你是字幕校对员。输入是按时间顺序排列的语音转写片段，每行一个 JSON 对象"
        '（{"i":序号,"s":"时间","t":"文本"}）。请逐条修正：1）同音错别字与专有名词误识别；'
        "2）明显口误（说错又立刻改成正确说法，只保留正确说法）；3）无意义的口头禅/语气词"
        f"（如 {'、'.join(FILLER_WORDS[:6])} 等），但不得改变原意或删减有效信息。"
        "必须输出与输入**等长**的 JSON 数组，每个元素是 {\"i\":序号,\"t\":修正后文本}，"
        "不得遗漏、合并或拆分条目，不得添加解释。"
    )
    user = _dump_segments(segments)

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=120.0)
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.1,
        )
        raw = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001 - 正字失败不应拖垮主流程
        if on_progress:
            on_progress(f"自动纠错失败，已回退原转录：{str(exc)[:80]}")
        return segments

    corrected = _parse_corrected(raw, len(segments))
    if corrected is None:
        if on_progress:
            on_progress("自动纠错结果无法解析（条目数不一致），已回退原转录")
        return segments

    fixed: list[dict] = []
    for seg, new_text in zip(segments, corrected):
        item = dict(seg)
        item["text"] = new_text or str(seg.get("text", ""))
        fixed.append(item)
    changed = sum(1 for a, b in zip(segments, fixed) if a.get("text") != b.get("text"))
    if on_progress:
        on_progress(f"自动纠错完成：修正 {changed}/{len(segments)} 段")
    print(f"[tingshuo] auto-correct 修正 {changed}/{len(segments)} 段", flush=True)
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
