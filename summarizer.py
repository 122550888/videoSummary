import os
from openai import OpenAI

def summarize(title: str, segments: list[dict]) -> str:
    client = OpenAI(
        api_key=os.environ["LLM_API_KEY"],
        base_url=os.environ["LLM_BASE_URL"],  # 支持 DeepSeek / OpenAI / Ollama 等
    )
    transcript = "\n".join(f"[{s['start']}s] {s['text']}" for s in segments)

    resp = client.chat.completions.create(
        model=os.environ["LLM_MODEL"],
        messages=[
            {
                "role": "system",
                "content": "你是一个视频笔记助手。请根据带时间戳的转录文本，输出结构清晰的 Markdown 笔记，包含：核心摘要、分节要点（保留关键时间戳如 [120s]）。",
            },
            {
                "role": "user",
                "content": f"视频标题：{title}\n\n转录内容：\n{transcript}",
            },
        ],
    )
    return resp.choices[0].message.content