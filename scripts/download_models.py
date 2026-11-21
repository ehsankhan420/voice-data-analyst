"""Download the local speech models (run once):
  * Piper voice en_US-lessac-medium (~60 MB) -> models/piper/
  * faster-whisper model (small.en by default, ~250 MB) -> models/whisper/
  * MiniLM sentence embeddings for schema retrieval (~90 MB, fastembed cache)
"""
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/{name}/{quality}/en_US-{name}-{quality}.onnx"
VOICES = [("lessac", "medium")]


def get(url: str, dest: Path):
    if dest.exists():
        print(f"ok   {dest.relative_to(ROOT)}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"get  {url}")
    urllib.request.urlretrieve(url, dest)


def main(extra_voices: bool = False):
    voices = VOICES + ([("amy", "medium"), ("ryan", "medium"), ("joe", "medium")] if extra_voices else [])
    for name, quality in voices:
        url = PIPER_BASE.format(name=name, quality=quality)
        dest = ROOT / "models" / "piper" / f"en_US-{name}-{quality}.onnx"
        get(url, dest)
        get(url + ".json", dest.with_suffix(".onnx.json"))

    print("loading whisper (downloads on first use)...")
    from vda import asr
    asr.model()
    print("loading embeddings (downloads on first use)...")
    from vda.retriever import _embedder
    _embedder()
    print("done")


if __name__ == "__main__":
    main(extra_voices="--eval-voices" in sys.argv)
