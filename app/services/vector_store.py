import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from app.gpt.prompt_builder import format_mmss

INDEX_DIR = Path("work/indexes")
_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    """中英混合轻量分词：英文按词切分，中文按 2-gram + 单字兜底切分。"""
    lowered = text.lower()
    tokens: list[str] = _WORD_RE.findall(lowered)

    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            # 2-gram 覆盖绝大多数中文双字词，同时提升子串召回
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
            if len(run) <= 4:
                tokens.extend(list(run))
    return tokens


def _slice_segments(
    segments: list[dict],
    target_chars: int = 380,
    overlap_segments: int = 1,
) -> list[dict[str, Any]]:
    """按字符上限做带重叠滑窗切片，保留精确起止时间戳。"""
    chunks: list[dict[str, Any]] = []
    n = len(segments)
    idx = 0

    while idx < n:
        buf: list[dict] = []
        char_len = 0
        j = idx
        while j < n:
            seg = segments[j]
            seg_text = (seg.get("text") or "").strip()
            line_len = len(seg_text) + 12
            if buf and char_len + line_len > target_chars:
                break
            if seg_text:
                buf.append(seg)
                char_len += line_len
            j += 1

        if buf:
            start = float(buf[0].get("start", 0.0))
            end = float(buf[-1].get("end", start))
            text = "\n".join(f"[{format_mmss(float(s.get('start', 0.0)))}] {s['text'].strip()}" for s in buf)
            chunks.append(
                {
                    "chunk_id": len(chunks),
                    "start": start,
                    "end": end,
                    "time_label": format_mmss(start),
                    "text": text,
                }
            )

        if j >= n:
            break
        idx = max(idx + 1, j - overlap_segments)

    return chunks


def _index_path(task_id: str) -> Path:
    return INDEX_DIR / f"{task_id}.index.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".index.tmp")
    # allow_nan=False：防止任何 NaN/Infinity 浮点值混入索引 JSON
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def build_index(task_id: str, meta: dict[str, Any], segments: list[dict]) -> dict[str, Any]:
    """为指定任务构建转录切片 + 视频元信息索引并落盘。"""
    chunks = _slice_segments(segments)

    meta_text = " ".join(
        str(meta.get(k) or "") for k in ("title", "platform", "video_id", "style")
    ).strip()
    if meta_text:
        chunks.insert(
            0,
            {
                "chunk_id": -1,
                "start": 0.0,
                "end": 0.0,
                "time_label": "元信息",
                "text": f"视频标题：{meta.get('title', '')}\n平台：{meta.get('platform', '')}\n视频ID：{meta.get('video_id', '')}",
            },
        )

    doc_tokens = [tokenize(c["text"]) for c in chunks]
    doc_lens = [len(t) for t in doc_tokens]
    avgdl = sum(doc_lens) / len(doc_lens) if doc_lens else 1.0

    df: Counter[str] = Counter()
    for toks in doc_tokens:
        for tok in set(toks):
            df[tok] += 1

    payload = {
        "task_id": task_id,
        "chunk_count": len(chunks),
        "segment_count": len(segments),
        "avgdl": round(avgdl, 4),
        "df": dict(df),
        "chunks": [
            {
                **c,
                "tf": dict(Counter(toks)),
                "doc_len": dlen,
            }
            for c, toks, dlen in zip(chunks, doc_tokens, doc_lens)
        ],
    }
    _atomic_write_json(_index_path(task_id), payload)
    return {"task_id": task_id, "indexed": True, "chunk_count": len(chunks), "segment_count": len(segments)}


def get_index_status(task_id: str) -> dict[str, Any]:
    path = _index_path(task_id)
    if not path.exists():
        return {"task_id": task_id, "indexed": False, "chunk_count": 0, "segment_count": 0}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "task_id": task_id,
        "indexed": True,
        "chunk_count": data.get("chunk_count", 0),
        "segment_count": data.get("segment_count", 0),
    }


def search(task_id: str, query: str, top_k: int = 4) -> list[dict[str, Any]]:
    """BM25 相关性检索，返回最相关的转录切片列表。"""
    path = _index_path(task_id)
    if not path.exists():
        return []

    data = json.loads(path.read_text(encoding="utf-8"))
    chunks: list[dict[str, Any]] = data.get("chunks") or []
    if not chunks:
        return []

    q_tokens = tokenize(query)
    if not q_tokens:
        return [
            {k: c[k] for k in ("chunk_id", "start", "end", "time_label", "text")}
            for c in chunks[:top_k]
        ]

    n_docs = len(chunks)
    avgdl = max(1.0, float(data.get("avgdl") or 1.0))
    df: dict[str, int] = data.get("df") or {}
    k1, b = 1.5, 0.75

    scored: list[tuple[float, dict[str, Any]]] = []
    for c in chunks:
        tf: dict[str, int] = c.get("tf") or {}
        dlen = float(c.get("doc_len") or 0.0)
        score = 0.0
        for tok in q_tokens:
            freq = tf.get(tok, 0)
            if freq <= 0:
                continue
            doc_freq = df.get(tok, 0)
            idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dlen / avgdl))
            score += idf * (freq * (k1 + 1.0) / max(1e-9, denom))

        if not math.isfinite(score):
            score = 0.0
        if score > 0:
            scored.append((score, c))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    # 无词面命中时返回开头切片兜底
    selected = scored[:top_k] if scored else [(0.0, c) for c in chunks[:top_k]]
    return [
        {
            "chunk_id": c["chunk_id"],
            "start": c["start"],
            "end": c["end"],
            "time_label": c["time_label"],
            "text": c["text"],
            "score": round(s, 3),
        }
        for s, c in selected
    ]


def delete_index(task_id: str) -> None:
    path = _index_path(task_id)
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass


def search_all(
    tasks: list[dict[str, Any]],
    query: str,
    top_k: int = 8,
    max_per_video: int = 2,
) -> list[dict[str, Any]]:
    """
    跨多个任务执行全局 BM25 检索：
    - 重算全局 df / avgdl，保证长短视频打分公平可比
    - 按 max_per_video 限制单一视频占坑，尽量返回多视频来源
    """
    global_chunks: list[dict[str, Any]] = []
    global_df: Counter[str] = Counter()
    total_len = 0

    for task in tasks:
        task_id = task["task_id"]
        path = _index_path(task_id)
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        title = task.get("title") or task.get("video_url") or task_id
        for c in data.get("chunks") or []:
            tf = c.get("tf") or {}
            dlen = int(c.get("doc_len") or 0)
            total_len += dlen
            for tok in tf.keys():
                global_df[tok] += 1
            global_chunks.append(
                {
                    "task_id": task_id,
                    "video_id": task.get("video_id", ""),
                    "title": title,
                    "platform": task.get("platform", ""),
                    "chunk_id": c.get("chunk_id", -1),
                    "start": c.get("start", 0.0),
                    "end": c.get("end", 0.0),
                    "time_label": c.get("time_label", "00:00"),
                    "text": c.get("text", ""),
                    "tf": tf,
                    "doc_len": dlen,
                }
            )

    if not global_chunks:
        return []

    q_tokens = tokenize(query)
    if not q_tokens:
        return [
            {k: c[k] for k in ("task_id", "video_id", "title", "platform", "chunk_id", "start", "end", "time_label", "text")}
            | {"score": 0.0}
            for c in global_chunks[:top_k]
        ]

    n_docs = len(global_chunks)
    avgdl = max(1.0, total_len / max(1, n_docs))
    k1, b = 1.5, 0.75

    scored: list[tuple[float, dict[str, Any]]] = []
    for c in global_chunks:
        tf = c["tf"]
        dlen = float(c["doc_len"])
        score = 0.0
        for tok in q_tokens:
            freq = tf.get(tok, 0)
            if freq <= 0:
                continue
            doc_freq = global_df.get(tok, 0)
            idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dlen / avgdl))
            score += idf * (freq * (k1 + 1.0) / max(1e-9, denom))

        if not math.isfinite(score):
            score = 0.0
        if score > 0:
            scored.append((score, c))

    scored.sort(key=lambda pair: pair[0], reverse=True)

    # 先按单视频上限挑选以保证多样性；不够 top_k 再从溢出项补齐
    picked: list[tuple[float, dict[str, Any]]] = []
    overflow: list[tuple[float, dict[str, Any]]] = []
    per_task_count: Counter[str] = Counter()

    for pair in scored:
        tid = pair[1]["task_id"]
        if per_task_count[tid] < max_per_video:
            picked.append(pair)
            per_task_count[tid] += 1
            if len(picked) >= top_k:
                break
        else:
            overflow.append(pair)

    if len(picked) < top_k:
        picked.extend(overflow[: top_k - len(picked)])

    return [
        {
            "task_id": c["task_id"],
            "video_id": c["video_id"],
            "title": c["title"],
            "platform": c["platform"],
            "chunk_id": c["chunk_id"],
            "start": c["start"],
            "end": c["end"],
            "time_label": c["time_label"],
            "text": c["text"],
            "score": round(s, 3),
        }
        for s, c in picked
    ]