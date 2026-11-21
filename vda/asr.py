"""Voice input: LOCAL speech recognition with faster-whisper (English-only model, CPU int8)."""
import io

from .config import ROOT, SETTINGS

_MODEL = None


def model():
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel

        _MODEL = WhisperModel(SETTINGS.whisper_model, device="cpu", compute_type="int8",
                              download_root=str(ROOT / "models" / "whisper"))
    return _MODEL


def transcribe(audio, vocabulary: list[str] = ()) -> str:
    """audio: wav bytes, a file-like object or a path. vocabulary: database values used as
    'hotwords' so Whisper is more likely to spell domain names correctly."""
    if isinstance(audio, (bytes, bytearray)):
        audio = io.BytesIO(audio)
    hot = ", ".join(vocabulary[:40]) or None
    segments, _ = model().transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                     hotwords=hot, condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segments).strip()
