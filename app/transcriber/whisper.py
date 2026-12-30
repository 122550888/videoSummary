"""faster-whisper 音频转写。

关键点：faster-whisper 的 WhisperModel.transcribe() 会对传入的整段音频一次性做 STFT，
把 log-Mel 特征全部构造在内存里。对 18 分钟以上的音频，中间数组形状可达
(1, 111394, 400)（float32 ~170 MiB / float64 ~340 MiB），在内存/commit 受限的机器上
会直接抛 numpy "Unable to allocate ... MiB" 错误。

因此这里先把音频解码为 16kHz 单声道 float32，再按 30 秒分片逐块转写并累加时间偏移：
每块的特征数组不超过 (1, 3000, 400)（约 5 MiB），峰值内存与视频长度无关。
"""

from __future__ import annotations

import gc
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.audio import decode_audio

CHUNK_SECONDS = 30
SAMPLING_RATE = 16000


def transcribe(audio_path: Path, model_size: str = "tiny", on_progress=None) -> list[dict]:
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    audio: np.ndarray = decode_audio(str(audio_path), sampling_rate=SAMPLING_RATE)
    chunk_size = CHUNK_SECONDS * SAMPLING_RATE
    total = int(audio.shape[0])
    total_chunks = max(1, (total + chunk_size - 1) // chunk_size)
    segments: list[dict] = []
    language: str | None = None

    for idx, offset in enumerate(range(0, total, chunk_size), 1):
        if on_progress:
            on_progress(f"正在使用 faster-whisper 转写音频（第 {idx}/{total_chunks} 段）")
        chunk = audio[offset : offset + chunk_size]
        # 不足 0.1 秒的尾巴没有可转写内容
        if chunk.size < int(0.1 * SAMPLING_RATE):
            break
        kwargs = {"vad_filter": False, "clip_timestamps": "0"}
        if language:
            kwargs["language"] = language
        chunk_segments, info = model.transcribe(chunk, **kwargs)
        if language is None and info.language:
            language = info.language

        start_offset = offset / SAMPLING_RATE
        for seg in chunk_segments:
            text = seg.text.strip()
            if not text:
                continue
            segments.append(
                {
                    "start": round(seg.start + start_offset, 1),
                    "end": round(seg.end + start_offset, 1),
                    "text": text,
                }
            )
        del chunk, chunk_segments, info
        gc.collect()

    return segments
