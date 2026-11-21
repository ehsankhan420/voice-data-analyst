"""Settings loaded from .env (see .env.example). One place for every knob."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    llm_provider: str = _get("LLM_PROVIDER", "gemini").lower()
    gemini_api_key: str = _get("GEMINI_API_KEY")
    gemini_model: str = _get("GEMINI_MODEL", "gemini-3.8-flash")
    gemini_fallbacks: str = _get("GEMINI_FALLBACK_MODELS",
                                 "gemini-3.7-flash,gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite")
    anthropic_api_key: str = _get("ANTHROPIC_API_KEY")
    anthropic_model: str = _get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    sources: str = _get("VDA_SOURCES")
    whisper_model: str = _get("WHISPER_MODEL", "small.en")
    piper_voice: str = _get("PIPER_VOICE", "models/piper/en_US-lessac-medium.onnx")
    max_rows: int = int(_get("MAX_ROWS", "1000"))
    query_timeout_s: int = int(_get("QUERY_TIMEOUT_S", "15"))
    max_repairs: int = int(_get("MAX_REPAIRS", "2"))


SETTINGS = Settings()
CACHE_DIR = ROOT / "cache"
LOG_DIR = ROOT / "logs"
CACHE_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)
