"""Conversation state: what the previous turn did (for follow-ups) and whether we are waiting
for the answer to a clarification question."""
from dataclasses import dataclass, field

import re

from rapidfuzz import fuzz, process

YES = re.compile(r"^(yes|yeah|yep|yup|sure|correct|right|exactly|that's right|that one|ok|okay)\b", re.I)
BARE_REPLY = re.compile(r"^\W*(yes|yeah|yep|yup|sure|no|nope|correct|right|exactly|ok|okay)\W*$", re.I)  # nothing else said


@dataclass
class Turn:
    question: str
    sql: str
    source: str
    tables: list[str]
    columns: list[str]


@dataclass
class Pending:
    question: str          # the original (vague) question
    ask: str               # what we asked the user
    options: list[str] = field(default_factory=list)  # set when the corrector found 2 close values
    heard: str = ""        # the ambiguous words in the question
    sources: list[str] = field(default_factory=list)  # set when we asked "which database?"
    chosen: list[str] = field(default_factory=list)   # the database the user already picked


@dataclass
class Conversation:
    turns: list[Turn] = field(default_factory=list)
    pending: Pending | None = None

    @property
    def last(self) -> Turn | None:
        return self.turns[-1] if self.turns else None

    def resolve(self, reply: str) -> tuple[str, bool]:
        """If a clarification is pending, merge the user's reply into the original question.
        Returns (question_to_answer, was_clarification)."""
        p = self.pending
        if p is None:
            return reply, False
        self.pending = None
        if p.options:  # "Did you mean X or Y?" -> substitute the chosen value
            if p.heard and YES.match(reply.strip()):
                return p.question.replace(p.heard, p.options[0], 1), True
            best = process.extractOne(reply, p.options, scorer=fuzz.WRatio)
            if best and best[1] >= 70:
                return p.question.replace(p.heard, best[0]), True
        return f"{p.question}\n(We asked: \"{p.ask}\" The user answered: \"{reply}\")", True

    def context_text(self) -> str:
        if not self.last:
            return "No previous question."
        t = self.last
        return (f"Previous question: {t.question}\nPrevious source: {t.source}\n"
                f"Previous SQL:\n{t.sql}\nPrevious result columns: {', '.join(t.columns)}")
