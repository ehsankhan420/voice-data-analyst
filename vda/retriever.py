"""Schema linking: pick only the tables that matter for a question.

A large schema does not fit in a prompt, and irrelevant tables confuse the LLM. Every
table (across ALL connected sources) becomes a short text "card". We rank cards with
  * BM25 keyword overlap (exact words: "payment", "seller"),
  * sentence embeddings (all-MiniLM-L6-v2, local CPU) for meaning ("revenue" ~ "price"),
  * a boost for tables whose columns contain a value the corrector recognised,
then add join neighbours (declared or inferred foreign keys) of the best tables.
"""
import re
from dataclasses import dataclass

import numpy as np
from rank_bm25 import BM25Okapi

from .profiler import table_card

_EMBEDDER = None


def _embedder():
    global _EMBEDDER
    if _EMBEDDER is None:
        try:
            from fastembed import TextEmbedding

            _EMBEDDER = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2")
        except Exception as e:  # offline / not installed -> BM25 only
            print(f"[retriever] embeddings disabled: {e}")
            _EMBEDDER = False
    return _EMBEDDER


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower().replace("_", " "))
    return [_stem(w) for w in words]


def _stem(w: str) -> str:
    """Crude suffix folding so 'rented' / 'rental' / 'rentals' all match 'rent'."""
    for suf in ("ings", "ing", "als", "al", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


@dataclass
class TableRef:
    source: str
    table: str
    score: float


class Retriever:
    def __init__(self, profiles: list[dict]):
        self.profiles = {p["source"]: p for p in profiles}
        self.refs = [(p["source"], t) for p in profiles for t in p["tables"]]
        self.cards = [table_card(self.profiles[s], t) for s, t in self.refs]
        self.bm25 = BM25Okapi([_tokens(c) for c in self.cards]) if self.cards else None
        emb = _embedder()
        self.vectors = np.array(list(emb.embed(self.cards))) if emb and self.cards else None

    def search(self, question: str, matched_columns: list[str] = (), extra: list[tuple] = (),
               k: int = 5, max_tables: int = 9, only_sources: set[str] | None = None) -> dict[str, list[str]]:
        """Return {source: [tables]} for the question (only from `only_sources` if given)."""
        if not self.refs:
            return {}
        bm = np.array(self.bm25.get_scores(_tokens(question)), dtype=float)
        score = bm / bm.max() if bm.max() > 0 else bm
        if self.vectors is not None:
            q = np.array(list(_embedder().embed([question])))[0]
            cos = self.vectors @ q / (np.linalg.norm(self.vectors, axis=1) * np.linalg.norm(q) + 1e-9)
            cos = (cos - cos.min()) / (cos.max() - cos.min() + 1e-9)
            score = 0.5 * score + 0.5 * cos
        boosted = {tuple(c.split(".")[:2]) for c in matched_columns}  # (source, table)
        for i, ref in enumerate(self.refs):
            if ref in boosted:
                score[i] += 0.6
            if ref in extra:  # tables used in the previous turn (follow-ups)
                score[i] += 0.4

        if only_sources:  # the user named the data source ("in the olist data")
            score = np.where([s in only_sources for s, _ in self.refs], score + 1e-6, -np.inf)
        order = np.argsort(-score)
        chosen = [self.refs[i] for i in order[:k] if score[i] > 0]
        if not chosen and only_sources:  # nothing matched by words: still show the named source
            chosen = [self.refs[i] for i in order[:k] if np.isfinite(score[i])]
        # add join neighbours of the best tables (and of last turn's tables, for follow-ups)
        # so the LLM can write the joins and reach e.g. the table that holds the order date
        for src, t in list(chosen[:3]) + [e for e in extra if e in self.refs and (not only_sources or e[0] in only_sources)]:
            if (src, t) not in chosen and len(chosen) < max_tables:
                chosen.append((src, t))
            for r in self.profiles[src]["relationships"]:
                a, b = r["from"].split(".")[0], r["to"].split(".")[0]
                for x, y in ((a, b), (b, a)):
                    if x == t and (src, y) not in chosen and len(chosen) < max_tables:
                        chosen.append((src, y))
        out: dict[str, list[str]] = {}
        for src, t in chosen:
            out.setdefault(src, []).append(t)
        return out
