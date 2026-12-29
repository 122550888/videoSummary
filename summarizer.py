import os
from openai import OpenAI


def _fmt_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def summarize(
    title: str,
    segments: list[dict],
    enable_link: bool = True,
    enable_screenshot: bool = False,
) -> str:
    client = OpenAI(
        api_key=os.environ["LLM_API_KEY"],
        base_url=os.environ["LLM_BASE_URL"],
    )

    transcript = "\n".join(
        f"[{_fmt_mmss(s['start'])}] {s['text']}" for s in segments
    )

    rules = [
        "1. 输出结构清晰的 Markdown 笔记，包含：核心摘要、分节要点、总结。",
        "2. 内容忠实于转录文本，不要编造未提到的信息。",
    ]
    if enable_link:
        rules.append(
            "3. 在每个关键要点后保留对应时间戳，严格使用 [MM:SS] 或 [HH:MM:SS] 格式（例如 [01:25]），不要加任何 URL。"
        )
    if enable_screenshot:
        rules.append(
            "4. 在最需要看画面的 2～5 个关键时刻（如 PPT、图表、代码、演示步骤）单独一行插入占位符：*[Screenshot:MM:SS]（例如 *[Screenshot:01:25]），不要滥用。"
        )

    system_prompt = "你是一个专业的视频笔记助手。请遵守以下要求：\n" + "\n".join(rules)

    resp = client.chat.completions.create(
        model=os.environ["LLM_MODEL"],
        messages=[
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": f"视频标题：{title}\n\n带时间戳的转录内容：\n{transcript}",
            },
        ],
    )
    return resp.choices[0].message.content or ""