from dataclasses import dataclass


@dataclass(frozen=True)
class StylePreset:
    key: str
    label: str
    instruction: str


STYLE_PRESETS: dict[str, StylePreset] = {
    "detailed": StylePreset(
        key="detailed",
        label="详细笔记",
        instruction="输出结构详尽的 Markdown 学习笔记，包含：核心摘要、分节要点（保留关键细节与例子）、关键结论。",
    ),
    "concise": StylePreset(
        key="concise",
        label="精简要点",
        instruction="用高度凝练的语言输出速读笔记，包含：一句话总结、3～7 条核心要点（每条不超过两句话）。",
    ),
    "tutorial": StylePreset(
        key="tutorial",
        label="教程步骤",
        instruction="按操作教程风格整理，包含：前置准备、分步操作流程（保留关键参数/命令/注意事项）、常见问题。",
    ),
    "academic": StylePreset(
        key="academic",
        label="学术严谨",
        instruction="使用客观、严谨的学术风格整理，包含：研究/主题背景、核心概念与定义、论据或方法推导、结论与局限。",
    ),
    "meeting": StylePreset(
        key="meeting",
        label="会议纪要",
        instruction="按会议纪要格式整理，包含：核心议题、讨论要点与共识、待办事项（Action Items，标注责任方/时间如有）。",
    ),
}


def list_styles() -> list[dict]:
    return [{"key": p.key, "label": p.label} for p in STYLE_PRESETS.values()]


def get_style(style_key: str) -> StylePreset:
    return STYLE_PRESETS.get(style_key, STYLE_PRESETS["detailed"])


def format_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def format_segments(segments: list[dict]) -> str:
    return "\n".join(f"[{format_mmss(s['start'])}] {s['text']}" for s in segments)


def _common_media_rules(enable_link: bool, enable_screenshot: bool) -> list[str]:
    rules: list[str] = []
    if enable_link:
        rules.append(
            "在每个关键要点后保留对应时间戳，严格使用 [MM:SS] 或 [HH:MM:SS] 格式（例如 [01:25]），不要加任何 URL。"
        )
    if enable_screenshot:
        rules.append(
            "在最需要看画面的 2～5 个关键时刻（如 PPT、图表、代码、演示步骤）单独一行插入占位符：*[Screenshot:MM:SS]（例如 *[Screenshot:01:25]），不要滥用。"
        )
    return rules


def build_direct_prompt(
    style_key: str,
    extras: str = "",
    enable_link: bool = True,
    enable_screenshot: bool = False,
) -> str:
    preset = get_style(style_key)
    rules = [
        preset.instruction,
        "内容忠实于转录文本，不要编造未提到的信息。",
        *_common_media_rules(enable_link, enable_screenshot),
    ]
    if extras.strip():
        rules.append(f"用户附加要求：{extras.strip()}")

    numbered = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
    return "你是一个专业的视频笔记助手。请严格遵守以下要求：\n" + numbered


def build_chunk_map_prompt(
    chunk_index: int,
    total_chunks: int,
    enable_link: bool = True,
    enable_screenshot: bool = False,
) -> str:
    rules = [
        f"你正在处理长视频的第 {chunk_index}/{total_chunks} 段转录文本，请提取这一段的核心知识点、细节和例子，输出紧凑的 Markdown 要点。",
        "不要写整篇视频的开场白或总结性结语，只忠实概括本段内容。",
    ]
    if enable_link:
        rules.append("每条要点后保留原始时间戳 [MM:SS] 或 [HH:MM:SS]（不要加 URL）。")
    if enable_screenshot:
        rules.append("如本段有非常关键的画面时刻（代码/图表/PPT），可保留最多 1～2 个 *[Screenshot:MM:SS] 标记。")

    numbered = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
    return "你是视频分段摘要助手。请遵守：\n" + numbered


def build_chunk_reduce_prompt(
    style_key: str,
    extras: str = "",
    enable_link: bool = True,
    enable_screenshot: bool = False,
) -> str:
    preset = get_style(style_key)
    rules = [
        "以下是同一个长视频各分段的要点摘要，请合并去重、理顺逻辑，整理成一篇完整连贯的最终笔记。",
        preset.instruction,
        "不要编造摘要之外的信息，不要提及“分段/第几部分摘要”等处理过程字眼。",
        *_common_media_rules(enable_link, enable_screenshot),
    ]
    if extras.strip():
        rules.append(f"用户附加要求：{extras.strip()}")

    numbered = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
    return "你是视频笔记汇总编辑。请严格遵守以下要求：\n" + numbered