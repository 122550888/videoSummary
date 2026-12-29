from pathlib import Path
from faster_whisper import WhisperModel

def transcribe(audio_path: Path, model_size: str = "tiny") -> list[dict]:
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(audio_path))
    return [
        {"start": round(s.start, 1), "end": round(s.end, 1), "text": s.text.strip()}
        for s in segments
    ]