import json
import sys
from pathlib import Path
from dotenv import load_dotenv
from downloader import fetch_audio
from transcriber import transcribe
from summarizer import summarize

def main(url: str):
    load_dotenv()
    work = Path("work")
    title, audio_path = fetch_audio(url, work)
    print(f"[1/3] 下载完成: {title} -> {audio_path}")

    cache_path = audio_path.with_suffix(".transcript.json")
    if cache_path.exists():
        segments = json.loads(cache_path.read_text(encoding="utf-8"))
        print("[2/3] 命中转录缓存")
    else:
        segments = transcribe(audio_path)
        cache_path.write_text(json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[2/3] 转写完成，共 {len(segments)} 段")

    md = summarize(title, segments)
    out_md = audio_path.with_suffix(".md")
    out_md.write_text(md, encoding="utf-8")
    print(f"[3/3] 笔记已生成: {out_md}")

if __name__ == "__main__":
    main(sys.argv[1])