"""Voice output: LOCAL text to speech with Piper (ONNX voice, CPU)."""
import io
import wave

from .config import ROOT, SETTINGS

_VOICE = None


def voice():
    global _VOICE
    if _VOICE is None:
        from piper import PiperVoice

        path = ROOT / SETTINGS.piper_voice
        if not path.exists():
            raise FileNotFoundError(f"Piper voice not found at {path}. Run: python scripts/download_models.py")
        _VOICE = PiperVoice.load(str(path))
    return _VOICE


def synthesize(text: str) -> bytes:
    """Return WAV bytes for `text`."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        v = voice()
        if hasattr(v, "synthesize_wav"):   # piper-tts >= 1.3
            v.synthesize_wav(text, wf)
        else:                              # piper-tts 1.2
            v.synthesize(text, wf)
    return buf.getvalue()
