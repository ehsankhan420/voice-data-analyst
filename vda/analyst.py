"""The pipeline: question text -> correction -> schema retrieval -> LLM plan -> guard ->
execute -> self repair -> chart + spoken summary. Speech in/out is handled by the UI
(asr.py / tts.py) so this module can be tested with typed text and a fake LLM."""
import re
from dataclasses import dataclass, field

import pandas as pd

from . import explain, guard, viz
from .config import SETTINGS
from .conversation import Conversation, Pending, Turn
from .corrector import CorrectionResult, Corrector
from .llm import LLM
from .profiler import pii_columns, profile, reference_periods, schema_text
from .prompts import PLAN_SCHEMA, PLAN_SYSTEM
from .repair import ask_repair, suspicious
from .retriever import Retriever
from .sources import Source
from .timing import StageTimer

FULL_SCHEMA_MAX = 40   # a source this small can be shown whole when retrieval missed a table
SAFETY_REASONS = ("only SELECT", "only one statement", "forbidden operation", "function '",
                  "system table", "table functions", "row locking")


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
        question, was_clarification = conv.resolve(text)

        with timer.stage("correction"):
            corr = self.corrector.correct(question)
        q = corr.text
        if corr.ambiguities and not was_clarification:
            amb = corr.ambiguities[0]
            ask = f"Did you mean {' or '.join(amb['options'][:3])}?"
            conv.pending = Pending(question=q, ask=ask, options=amb["options"][:3], heard=amb["heard"])
            return self._done(Answer("clarify", text, q, ask, corr), timer)

        with timer.stage("retrieval"):
            prev = conv.last
            extra = [(prev.source, t) for t in prev.tables] if prev else []
            matched = [c for m in corr.matches for c in m.columns]
            named = self.named_sources(text)  # what the USER said this turn, not our own question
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

        if plan["intent"] == "refuse" and plan.get("refusal_type") == "not_in_data":
            plan = {**plan, "intent": "clarify", "clarification_question": self._not_found_question(corr, plan)}
        if plan["intent"] == "refuse":
            reason = plan.get("refusal_reason") or "I can't help with that request."
            return self._done(Answer("refuse", text, q, reason, blocked_by="llm", **base), timer)
        if plan["intent"] == "clarify" and plan.get("clarification_question"):
            ask = plan["clarification_question"]
            conv.pending = Pending(question=q, ask=ask)
            for s in corr.suggestions:  # "Did you mean Led Zeppelin?" -> a "yes" picks that value
                offered = [o for o in s["options"] if o.lower() in ask.lower()]
                if offered and s["heard"] in q:
                    conv.pending.options, conv.pending.heard = offered, s["heard"]
                    break
            return self._done(Answer("clarify", text, q, plan["clarification_question"], **base), timer)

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
    def named_sources(self, text: str) -> set[str]:
        """Sources the user mentions by name ("in the olist data", "use chinook")."""
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        return {n for n in self.sources if set(re.findall(r"[a-z0-9]+", n.lower())) <= words}

    @staticmethod
    def _not_found_question(corr: CorrectionResult, plan: dict) -> str:
        """The planner said a name is not in the data: ask instead of refusing."""
        if corr.suggestions:
            s = corr.suggestions[0]
            opts = s["options"]
            said = opts[0] if len(opts) == 1 else ", ".join(opts[:-1]) + " or " + opts[-1]
            return f"I couldn't find \"{s['heard']}\". Did you mean {said}?"
        if plan.get("clarification_question"):
            return plan["clarification_question"]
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
                f"- '{m.value}' found in {', '.join(m.columns[:3])}"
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
