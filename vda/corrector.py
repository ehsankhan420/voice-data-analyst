"""Domain word correction: fix misheard names BEFORE any SQL is written.

The speech model does not know the database, so "sao paolo" or "cama mesa banyo" come out
wrong. We compare word n-grams of the transcript with the REAL values stored in the
database (collected by the profiler) using
  * rapidfuzz string similarity (spelling-level errors), and
  * a phonetic key (Metaphone), which catches "sounds the same, spelled differently".
Ordinary English words and words used in table/column names are never "corrected".
If two different values are equally likely, we report an ambiguity so the system can
ask the user ("Did you mean X or Y?") instead of guessing.
"""
import re
from dataclasses import dataclass, field

import jellyfish
from rapidfuzz import fuzz, process
from unidecode import unidecode
from wordfreq import zipf_frequency

MIN_SCORE = 85        # fuzzy ratio needed to accept a correction
PHONETIC_MIN = 65     # same-sounding values may be spelled a bit further away
MIN_UNIGRAM_LEN = 4   # never correct very short single words
AMBIGUITY_GAP = 2     # best and runner-up closer than this -> ask the user
LONGER_SPAN_BONUS = 10  # per extra word: prefer the longest matching phrase
COMMON_ZIPF = 4.0     # words at least this frequent in English are never replaced on their own

# Frequent English + analytics words that must never be replaced by a database value.
COMMON = set("""
a an the and or but if then else of in on at to for from by with without about into over under between
during before after above below up down out off again further once here there when where why how all any
both each few more most other some such no nor not only own same so than too very can will just should
now is are was were be been being have has had do does did i me my we our you your he she it its they
them their what which who whom this that these those am give show tell list find get how many much
number count total sum average mean median max maximum min minimum top bottom best worst highest lowest
largest smallest biggest most least per by each every month months monthly year years yearly quarter
quarterly week weekly day days daily date time today yesterday last next previous current first second
third fourth fifth january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday sales sale revenue revenues profit income cost
costs price prices amount value values order orders customer customers product products item items
category categories city cities state states country countries region regions seller sellers buyer buyers
review reviews score scores rating ratings payment payments type types status delivery delivered shipping
freight weight brand brands name names employee employees store stores report trend trends growth share
percent percentage rate ratio compare compared versus against break down breakdown group grouped same
also now like please could would want need see let lets make show me us those ones one two three four
five six seven eight nine ten hundred thousand million billion zero half double average spent spend
bought buy sold sell selling paid pay brought bring made generated generate data table chart graph
""".split())


def normalize(text: str) -> str:
    """Lower-case ASCII words. Symbols are made to match how they are SPOKEN:
    'Alternative & Punk' == 'alternative and punk', 'AC/DC' == 'ac slash dc' == 'ac dc'."""
    text = unidecode(str(text)).lower().replace("_", " ").replace("&", " and ")
    text = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", text)).strip()
    return re.sub(r"(?<=\w) slash (?=\w)", " ", text)


def _phonetic(text: str) -> str:
    return " ".join(jellyfish.metaphone(w) for w in text.split())


@dataclass
class Correction:
    heard: str
    value: str
    columns: list[str]
    score: float
    method: str  # exact | fuzzy | phonetic
    variants: list[str] = field(default_factory=list)  # other spellings of the same value in the data


@dataclass
class CorrectionResult:
    original: str
    text: str
    corrections: list[Correction] = field(default_factory=list)   # changed words
    matches: list[Correction] = field(default_factory=list)       # all recognised values (incl. exact)
    ambiguities: list[dict] = field(default_factory=list)         # {heard, options}


class Corrector:
    def __init__(self, profiles: list[dict]):
        self.entries: dict[str, dict] = {}      # normalized value -> {value, columns}
        self.protected = set(COMMON)
        for prof in profiles:
            for t, info in prof["tables"].items():
                words = normalize(t).split() + [w for c in info["columns"] for w in normalize(c["name"]).split()]
                for w in words:  # schema words, in singular and plural form ('shipper' / 'shippers')
                    self.protected.update({w, w[:-1] if w.endswith("s") else w + "s"})
            for col, vals in prof.get("values", {}).items():
                for v in vals:
                    key = normalize(v)
                    if len(key) < 3 or key.isdigit():
                        continue
                    e = self.entries.setdefault(key, {"value": v, "columns": []})
                    e["columns"].append(f"{prof['source']}.{col}")
        self.keys = list(self.entries)
        self.phonetic: dict[str, list[str]] = {}
        for k in self.keys:
            self.phonetic.setdefault(_phonetic(k), []).append(k)

    def _is_common(self, token: str) -> bool:
        """Ordinary English word or a word from the schema (table/column names)."""
        return token in self.protected or zipf_frequency(token, "en") >= COMMON_ZIPF

    def vocabulary(self, limit: int = 200) -> list[str]:
        """Short value list to bias the speech model (Whisper hotwords)."""
        return sorted(self.keys, key=lambda k: -len(self.entries[k]["columns"]))[:limit]

    def correct(self, text: str) -> CorrectionResult:
        result = CorrectionResult(original=text, text=text)
        if not self.keys or not text.strip():
            return result
        words = [(m.group(), m.start(), m.end()) for m in re.finditer(r"[A-Za-z0-9À-ÿ'_-]+", text)]
        candidates = []  # (score, n, start_word, end_word, Correction, ambiguous_options)
        for n in range(4, 0, -1):
            for i in range(len(words) - n + 1):
                span = words[i:i + n]
                gram = normalize(" ".join(w for w, _, _ in span))
                toks = gram.split()
                if not toks or all(t.isdigit() for t in toks):
                    continue
                all_common = all(self._is_common(t) for t in toks)
                if n == 1 and (all_common or len(gram) < MIN_UNIGRAM_LEN):
                    continue  # never "correct" an ordinary single word
                found = self._lookup(gram, n)
                if found:
                    corr, options = found
                    if all_common and corr.method != "exact" and corr.score < 92:
                        continue  # phrases of everyday words need a near-perfect match
                    # longer phrases win over their own sub-words ("ribeirao preto" > "ribeirao")
                    # the bonus counts words of the matched VALUE, so padding a phrase with
                    # filler words ("of alternative and punk") earns nothing
                    words_matched = min(n, len(normalize(corr.value).split()))
                    candidates.append((corr.score + LONGER_SPAN_BONUS * (words_matched - 1), n, i, i + n, corr, options))

        taken = set()
        replacements = []
        for score, n, a, b, corr, options in sorted(candidates, key=lambda c: (-c[0], -c[1])):
            if any(k in taken for k in range(a, b)):
                continue
            taken.update(range(a, b))
            corr.heard = text[words[a][1]:words[b - 1][2]]
            result.matches.append(corr)
            if options:
                result.ambiguities.append({"heard": corr.heard, "options": options})
            elif corr.method != "exact" or corr.heard.lower() != corr.value.lower():
                # also rewrite exact matches said differently ('AC slash DC' -> 'AC/DC')
                result.corrections.append(corr)
                replacements.append((words[a][1], words[b - 1][2], corr.value))
        for start, end, value in sorted(replacements, reverse=True):
            result.text = result.text[:start] + value + result.text[end:]
        return result

    def _canonical(self, key: str) -> tuple[str, list[str]]:
        """Dirty data holds misspelled copies of a value ('belo horizont', 'sao paluo'). Return the
        most widely used spelling (found in the most columns) and the other spellings as variants."""
        near = [k for k, _, _ in process.extract(key, self.keys, scorer=fuzz.ratio, limit=6, score_cutoff=88)]
        main = max(near or [key], key=lambda k: (len(set(self.entries[k]["columns"])), k == key))
        return main, [self.entries[k]["value"] for k in near if k != main]

    def _lookup(self, gram: str, n: int):
        if gram in self.entries:
            main, variants = self._canonical(gram)
            e = self.entries[main]
            return Correction(gram, e["value"], list(dict.fromkeys(e["columns"])), 100.0,
                              "exact" if main == gram else "variant", variants=variants), None
        hits = process.extract(gram, self.keys, scorer=fuzz.ratio, limit=3, score_cutoff=MIN_SCORE)
        hits = [(k, s) for k, s, _ in hits if abs(len(k.split()) - n) <= 1]
        for k in self.phonetic.get(_phonetic(gram), []):
            # same sound: accept a looser spelling match, with a small bonus
            r = fuzz.ratio(gram, k)
            if len(gram) >= 5 and r >= PHONETIC_MIN and k not in [h[0] for h in hits]:
                hits.append((k, r + 6))
        if not hits:
            return None
        hits.sort(key=lambda h: -h[1])
        if hits[0][1] < MIN_SCORE:
            return None
        close = [(k, s) for k, s in hits if hits[0][1] - s < AMBIGUITY_GAP]
        # Values that are near-identical to each other are spelling variants of ONE thing
        # (real data is dirty: 'sao paulo' / 'sao paluo'). Keep the most widely used spelling.
        groups: list[list[tuple[str, float]]] = []
        for k, s in close:
            for g in groups:
                if fuzz.ratio(k, g[0][0]) >= MIN_SCORE:
                    g.append((k, s))
                    break
            else:
                groups.append([(k, s)])
        best = max(sc for _, sc in groups[0])
        best_key, variants = self._canonical(groups[0][0][0])
        variants += [self.entries[k]["value"] for k, _ in groups[0] if k != best_key]
        e = self.entries[best_key]
        method = "phonetic" if _phonetic(gram) == _phonetic(best_key) else "fuzzy"
        corr = Correction(gram, e["value"], list(dict.fromkeys(e["columns"])), round(min(best, 99.0), 1), method,
                          variants=list(dict.fromkeys(variants)))
        options = None
        if len(groups) > 1:  # genuinely different values sound alike -> ask the user
            options = [e["value"]] + [self.entries[self._canonical(g[0][0])[0]]["value"] for g in groups[1:]]
        return corr, options
