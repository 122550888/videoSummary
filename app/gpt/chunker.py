import os
from app.gpt.prompt_builder import format_mmss


def get_chunk_max_chars() -> int:
    raw = os.getenv("CHUNK_MAX_CHARS", "10000").strip()
    try:
        return max(300, int(raw))
    except ValueError:
        return 10000


def chunk_segments(segments: list[dict], max_chars: int | None = None) -> list[str]:
    """
    按字符上限切分转录片段，始终保持单条字幕/句子完整不截断。
    返回可直接喂给 LLM 的文本块列表。
    """
    if not segments:
        return []

    limit = max_chars if max_chars is not None else get_chunk_max_chars()
    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for seg in segments:
        line = f"[{format_mmss(seg['start'])}] {seg['text']}"
        line_len = len(line) + 1  # 预留换行符

        # 如果当前块已有内容，且追加本行会超限，则先落盘当前块
        if current_lines and current_len + line_len > limit:
            chunks.append("\n".join(current_lines))
            current_lines = []
            current_len = 0

        current_lines.append(line)
        current_len += line_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks