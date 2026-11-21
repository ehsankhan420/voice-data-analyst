"""Per-stage timer. Every answer records how long each stage took (needed for the evaluation:
time from the end of the question to the start of the spoken answer, per stage)."""
import json
import time
from contextlib import contextmanager

from .config import LOG_DIR


class StageTimer:
    def __init__(self):
        self.stages: dict[str, float] = {}

    @contextmanager
    def stage(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.stages[name] = self.stages.get(name, 0.0) + time.perf_counter() - t0

    @property
    def total(self) -> float:
        return sum(self.stages.values())

    def log(self, **extra):
        with open(LOG_DIR / "timings.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "stages": self.stages, "total": self.total, **extra}) + "\n")
