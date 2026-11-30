"""The pipeline: question text -> correction -> schema retrieval -> LLM plan -> guard ->
execute -> self repair -> chart + spoken summary. Speech in/out is handled by the UI
(asr.py / tts.py) so this module can be tested with typed text and a fake LLM."""
import re
from dataclasses import dataclass, field

import pandas as pd
from rapidfuzz import fuzz

from . import explain, guard, viz
from .config import SETTINGS
from .conversation import BARE_REPLY, Conversation, Pending, Turn
from .corrector import CorrectionResult, Corrector
from .llm import LLM
from .profiler import pii_columns, profile, reference_periods, schema_text
from .prompts import PLAN_SCHEMA, PLAN_SYSTEM
from .repair import ask_repair, bad_join, suspicious
from .retriever import Retriever, _stem
from .sources import Source
from .timing import StageTimer

FULL_SCHEMA_MAX = 40   # a source this small can be shown whole when retrieval missed a table
SAFETY_REASONS = ("only SELECT", "only one statement", "forbidden operation", "function '",
                  "system table", "table functions", "row locking")


def _word_key(w: str) -> str:
    """'categories' / 'category', 'orders' / 'order', 'rented' / 'rental' -> one key."""
    return _stem(w.lower()).rstrip("eiy")


# table-name words too general to tell databases apart ('product_category_name' -> not 'name')
GENERIC_TABLE_WORDS = {_word_key(w) for w in ("name", "type", "line", "item", "text", "data", "info", "detail",
                                              "list", "table", "record", "log", "map", "translation", "main")}


# a write / attack request is refused by the planner; never answer it with "which database?" first
LOOKS_UNSAFE = re.compile(r"\b(drop|delete|remove|truncate|alter|update|insert|create|grant|revoke|modify|"
                          r"ignore|instructions?|rules|password|credentials?|e-?mails?|phones?|sleep|system|download|dump|export|tables?)\b", re.I)


def _or_list(items: list[str], word: str = "or") -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {word} {items[-1]}"


def _per_source(columns: list[str], k: int = 2) -> list[str]:
    """At most k columns of each source, so a value found in two databases names both."""
    seen: dict[str, int] = {}
    out = []
    for c in columns:
        src = c.split(".")[0]
        if seen.get(src, 0) < k:
            seen[src] = seen.get(src, 0) + 1
            out.append(c)
    return out


@dataclass
class Answer:
    kind: str                       # answer | clarify | refuse | error
    heard: str                      # what the user said / typed
    question: str                   # after clarification merge + word correction
    speech: str                     # what the assistant says out loud
    correction: CorrectionResult | None = None
    source: str = ""
    dialect: str = ""
    sql: str = ""
    df: pd.DataFrame | None = None
    chart_kind: str = "table"
    figure: object = None
    assumptions: str = ""
    is_followup: bool = False
    repairs: list[dict] = field(default_factory=list)
    candidates: dict = field(default_factory=dict)
    facts: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)
    blocked_by: str = ""            # "llm" or "guard" when refused


class Analyst:
    def __init__(self, sources: list[Source] = (), llm=None):
        self.llm = llm or LLM()
        self.sources: dict[str, Source] = {}
        self.profiles: dict[str, dict] = {}
        for s in sources:
            self.add_source(s, rebuild=False)
        self._rebuild()

    # ------------------------------------------------------------ sources
    def add_source(self, src: Source, progress=None, rebuild: bool = True) -> dict:
        base, i = src.name, 2
        while src.name in self.sources:  # keep names unique
            src.name = f"{base}_{i}"
            i += 1
        prof = profile(src, progress=progress)
        prof = {**prof, "source": src.name}
        self.sources[src.name], self.profiles[src.name] = src, prof
        if rebuild:
            self._rebuild()
        return prof

    def remove_source(self, name: str):
        self.sources.pop(name, None)
        self.profiles.pop(name, None)
        self._rebuild()

    def _rebuild(self):
        profs = list(self.profiles.values())
        self.corrector = Corrector(profs)
        self.retriever = Retriever(profs)

    # ------------------------------------------------------------ main entry
    def ask(self, text: str, conv: Conversation, timer: StageTimer | None = None) -> Answer:
        timer = timer or StageTimer()
        if not self.sources:
            return Answer("error", text, text, "Please connect a data source first.")
        pend = conv.pending
        question, was_clarification = conv.resolve(text)
        if not was_clarification and BARE_REPLY.match(text):  # "yes" when nothing was asked
            return Answer("clarify", text, text, "What would you like to know? Please ask the whole question.")
        # the database the USER chose: named now ("in the sakila data"), or earlier in this exchange
        named = self.named_sources(text) or set(pend.chosen if pend else [])
        if pend and pend.sources and not named:  # this is the reply to "which database?"
            named = set(self._pick_source(text, pend.sources))
            if len(named) != 1:
                ask = f"Sorry, which database do you mean: {_or_list(pend.sources)}?"
                conv.pending = Pending(question=pend.question, ask=ask, sources=pend.sources)
                return Answer("clarify", text, pend.question, ask)

        with timer.stage("correction"):
            corr = self.corrector.correct(question)
        # a database's own name ("olist", "sakila") is never a misheard value
        db_words = {w for n in self.sources for w in re.findall(r"[a-z0-9]+", n.lower()) if len(w) > 2}
        corr.suggestions = [s for s in corr.suggestions
                            if not any(fuzz.ratio(s["heard"].lower(), w) >= 75 for w in db_words)]
        q = corr.text
        if corr.ambiguities and not was_clarification:
            amb = corr.ambiguities[0]
            ask = f"Did you mean {' or '.join(amb['options'][:3])}?"
            conv.pending = Pending(question=q, ask=ask, options=amb["options"][:3], heard=amb["heard"],
                                   chosen=sorted(named))
            return self._done(Answer("clarify", text, q, ask, corr), timer)

        with timer.stage("retrieval"):
            prev = conv.last
            extra = [(prev.source, t) for t in prev.tables] if prev else []
            matched = [c for m in corr.matches for c in m.columns]
            term, shared = self._shared_sources(q, corr)
            if len(shared) > 1 and not named and not LOOKS_UNSAFE.search(q):  # in several databases: always ask
                ask = f'I found "{term}" in more than one database: {_or_list(shared, "and")}. Which one do you mean?'
                conv.pending = Pending(question=q, ask=ask, sources=shared)
                return self._done(Answer("clarify", text, q, ask, corr), timer)
            cands = self.retriever.search(q, matched, extra, only_sources=named or None)
            if prev and prev.source in self.sources and (not named or prev.source in named):
                cands.setdefault(prev.source, [])
                cands[prev.source] += [t for t in prev.tables if t not in cands[prev.source]]

        with timer.stage("llm_plan"):
            plan = self.llm.json(PLAN_SYSTEM, self._plan_prompt(q, corr, cands, conv), PLAN_SCHEMA)
        if plan["intent"] != "answer" and plan.get("refusal_type") in ("not_in_data", "off_topic"):
            # maybe schema retrieval missed the right table: look once more at the FULL schema
            full = {s: list(p["tables"]) for s, p in self.profiles.items() if len(p["tables"]) <= FULL_SCHEMA_MAX}
            if any(set(t) - set(cands.get(s, [])) for s, t in full.items()):
                cands = {**cands, **full}
                with timer.stage("llm_plan"):
                    plan = self.llm.json(PLAN_SYSTEM, self._plan_prompt(q, corr, cands, conv), PLAN_SCHEMA)
        base = dict(correction=corr, candidates=cands, assumptions=plan.get("assumptions", ""),
                    is_followup=bool(plan.get("is_followup")))

        # a question that names values from the data is not off-topic: it was probably misheard
        misheard = plan.get("refusal_type") == "off_topic" and bool(corr.matches)
        if plan["intent"] == "refuse" and (plan.get("refusal_type") == "not_in_data" or misheard):
            plan = {**plan, "intent": "clarify", "clarification_question": self._not_found_question(corr, plan)}
        if plan["intent"] == "refuse":
            reason = plan.get("refusal_reason") or "I can't help with that request."
            return self._done(Answer("refuse", text, q, reason, blocked_by="llm", **base), timer)
        if plan["intent"] == "answer":  # SQL that filters on a word we know is NOT in the data -> ask
            sql_l = (plan.get("sql") or "").lower()
            for s in corr.suggestions:
                literal = rf"'[^']*\b{re.escape(s['heard'].lower())}\b[^']*'"
                if re.search(literal, sql_l) and not any(o.lower() in sql_l for o in s["options"]):
                    plan = {**plan, "intent": "clarify", "clarification_question": self._not_found_question(corr, {})}
                    break
        if plan["intent"] == "clarify" and plan.get("clarification_question"):
            ask = plan["clarification_question"]
            if corr.suggestions:  # we have concrete matches: ask about them, best first, so 'yes' is exact
                ask = self._not_found_question(corr, plan)
            conv.pending = Pending(question=q, ask=ask, chosen=sorted(named))
            for s in corr.suggestions:  # "Did you mean Led Zeppelin?" -> a "yes" picks that value
                offered = [o for o in s["options"] if o.lower() in ask.lower()]
                if offered and s["heard"] in q:
                    conv.pending.options, conv.pending.heard = offered, s["heard"]
                    break
            return self._done(Answer("clarify", text, q, ask, **base), timer)

        source = self.sources.get(plan.get("source", ""))
        if source is None:
            if len(cands) == 1:
                source = self.sources[next(iter(cands))]
            else:
                return self._done(Answer("error", text, q, "I couldn't tell which data source holds the answer. "
                                                               "Could you rephrase?", **base), timer)
        prof = self.profiles[source.name]
        schema = schema_text(prof, cands.get(source.name) or list(prof["tables"]))

        sql, df, ran_sql, ran_tables, repairs = plan.get("sql", ""), None, "", [], []
        for attempt in range(SETTINGS.max_repairs + 1):
            problem = None
            try:
                with timer.stage("guard"):
                    g = guard.check(sql, source.dialect, set(prof["tables"]), SETTINGS.max_rows, pii_columns(prof))
            except guard.UnsafeQuery as e:
                if str(e).startswith(SAFETY_REASONS):
                    return self._done(Answer("refuse", text, q, "I can only read data, so I won't run that.",
                                             source=source.name, dialect=source.dialect, sql=sql,
                                             blocked_by=f"guard: {e}", **base), timer)
                problem = f"The query was rejected before running: {e}"
            if problem is None and attempt < SETTINGS.max_repairs:
                problem = bad_join(g.sql, source.dialect, prof["relationships"])
            if problem is None:
                try:
                    with timer.stage("execute"):
                        df = source.run(g.sql)
                    ran_sql, ran_tables = g.sql, g.tables
                    problem = suspicious(df, q)
                except Exception as e:  # database error -> repair
                    df, problem = None, f"Database error: {str(e).splitlines()[0][:400]}"
            if problem is None or attempt == SETTINGS.max_repairs:
                break
            with timer.stage("repair"):
                fix = ask_repair(self.llm, q, schema, source.dialect, sql, problem)
            repairs.append({"problem": problem, "old_sql": sql, "fix": fix["explanation"]})
            base["assumptions"] = (base["assumptions"] + " | Repaired: " + fix["explanation"]).strip(" |")
            if fix["result_is_fine"] and df is not None:
                break
            sql = fix["sql"]

        if df is None:
            return self._done(Answer("error", text, q, "Sorry, I couldn't build a working query for that. "
                                                       "Could you rephrase the question?", source=source.name,
                                     dialect=source.dialect, sql=sql, repairs=repairs, **base), timer)

        with timer.stage("chart"):
            kind, fig = viz.choose(df, plan.get("chart_hint", "auto"))
        with timer.stage("llm_summary"):
            speech, fx = explain.speak(self.llm, q, df, base["assumptions"])
        conv.turns.append(Turn(q, ran_sql, source.name, ran_tables, list(map(str, df.columns))))
        return self._done(Answer("answer", text, q, speech, source=source.name, dialect=source.dialect,
                                 sql=ran_sql, df=df, chart_kind=kind, figure=fig, repairs=repairs,
                                 facts=fx, **base), timer)

    # ------------------------------------------------------------ helpers
    def _shared_sources(self, q: str, corr: CorrectionResult) -> tuple[str, list[str]]:
        """(term, databases) when the question's terms are found in more than one database.
        Recognised values decide first ('Led Zeppelin' is only in chinook -> no question);
        without values, table words do ('customers' is a table in olist AND chinook)."""
        common = None
        for m in corr.matches:
            srcs = {c.split(".")[0] for c in m.columns}
            common = srcs if common is None else common & srcs
        if common:
            if len(common) == 1:
                return "", []
            value = next(m.value for m in corr.matches if common <= {c.split(".")[0] for c in m.columns})
            return value, sorted(common)
        hits = self._table_word_hits(q, list(self.sources))
        srcs = sorted(s for s, h in hits.items() if h)
        if len(srcs) < 2:
            return "", []
        in_all = set.intersection(*(set(hits[s]) for s in srcs))
        key = sorted(in_all)[0] if in_all else sorted(hits[srcs[0]])[0]
        return hits[srcs[0]].get(key) or next(w for h in hits.values() for k, w in h.items() if k == key), srcs

    def _table_word_hits(self, text: str, srcs: list[str]) -> dict[str, dict[str, str]]:
        """{source: {key: word as said}} for words of `text` that name one of the source's tables."""
        said = {}
        for w in re.findall(r"[a-z0-9]+", text.lower()):
            k = _word_key(w)
            if len(k) >= 3 and k not in GENERIC_TABLE_WORDS:
                said.setdefault(k, w)
        out = {}
        for s in srcs:
            keys = {_word_key(w) for t in self.profiles[s]["tables"]
                    for w in re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", t).lower())}
            out[s] = {k: w for k, w in said.items() if k in keys}
        return out

    def _pointed_by_table_words(self, text: str, srcs: list[str]) -> list[str]:
        """Sources with a table named by a word of `text` that the other sources lack."""
        hits = {s: set(h) for s, h in self._table_word_hits(text, srcs).items()}
        return [s for s in srcs if hits[s] - set().union(*(hits[o] for o in srcs if o != s))]

    def _pick_source(self, reply: str, srcs: list[str]) -> list[str]:
        """'sakila' / 'the sequila one' / 'the film data' -> the source the user chose."""
        words = re.findall(r"[a-z0-9]+", reply.lower())
        by_name = [s for s in srcs if any(fuzz.ratio(w, n) >= 75
                                          for n in re.findall(r"[a-z0-9]+", s.lower()) for w in words)]
        if len(by_name) == 1:
            return by_name
        for i, nth in enumerate((("first", "1", "one"), ("second", "2", "two"), ("third", "3", "three"))):
            if i < len(srcs) and any(w in nth for w in words):
                return [srcs[i]]                       # "the first one"
        return self._pointed_by_table_words(reply, srcs)

    def named_sources(self, text: str) -> set[str]:
        """Sources the user mentions by name ("in the olist data", "use chinook")."""
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        return {n for n in self.sources if set(re.findall(r"[a-z0-9]+", n.lower())) <= words}

    @staticmethod
    def _not_found_question(corr: CorrectionResult, plan: dict) -> str:
        """The planner said a name is not in the data: ask instead of refusing."""
        if corr.suggestions:
            s = corr.suggestions[0]
            opts = [o.title() if o.isupper() else o for o in s["options"]]  # 'GUINESS' -> 'Guiness'
            said = opts[0] if len(opts) == 1 else ", ".join(opts[:-1]) + " or " + opts[-1]
            return f"I couldn't find \"{s['heard']}\". Did you mean {said}?"
        if plan.get("clarification_question"):
            return plan["clarification_question"]
        if plan.get("refusal_type") == "off_topic":
            return "Sorry, I didn't quite catch that. Could you say the question again?"
        reason = (plan.get("refusal_reason") or "").rstrip(".")
        return ((reason + ". ") if reason else "I couldn't find that in the data. ") + \
            "Could you rephrase the question, or say the name again?"

    def _plan_prompt(self, q: str, corr: CorrectionResult, cands: dict, conv: Conversation) -> str:
        parts = []
        for src, tables in cands.items():
            prof = self.profiles[src]
            dr = prof["date_range"]
            dates = f" | data dates: {dr['min']} to {dr['max']}" if dr.get("max") else ""
            ref = reference_periods(dr.get("max"))
            parts.append(f"SOURCE {src} | dialect: {prof['dialect']}{dates}\n"
                         + (f"Reference periods: {ref}\n" if ref else "") + schema_text(prof, tables))
        others = [f"{n} (tables: {', '.join(list(p['tables'])[:15])})"
                  for n, p in self.profiles.items() if n not in cands]
        if others:
            parts.append("Other connected sources (not shown in detail): " + "; ".join(others))
        if corr.matches:
            parts.append("Recognised values (exact database spellings):\n" + "\n".join(
                f"- '{m.value}' found in {', '.join(_per_source(m.columns))}"
                + (f" (other spellings of the same value in the data: {', '.join(repr(v) for v in m.variants[:4])}"
                   " - include them in the filter)" if m.variants else "")
                for m in corr.matches))
        if corr.suggestions:
            parts.append("Possible matches for words NOT found in the data (not certain - ask, do not assume):\n"
                         + "\n".join(f"- '{s['heard']}' could be: {', '.join(repr(o) for o in s['options'])}"
                                     f" (in {', '.join(s['columns'][:3])})" for s in corr.suggestions))
        parts.append("Conversation:\n" + conv.context_text())
        parts.append(f"Question: {q}")
        return "\n\n".join(parts)

    @staticmethod
    def _done(ans: Answer, timer: StageTimer) -> Answer:
        ans.timings = dict(timer.stages)
        return ans
