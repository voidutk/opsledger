"""Rule-book search: finds the policy sections that best match a question.

This is keyword search (the method is called BM25). A section scores higher when it contains
the question's words, and rare words count for more than common ones.
"""
import math
import re
from pathlib import Path

from pydantic import BaseModel

DOCS = Path(__file__).parent.parent / "docs"
MIN_SHARED = 2      # a section that shares this many words with the question is worth showing
MIN_COVERAGE = 0.5  # with fewer shared words, they must make up at least half of the question

STOP_WORDS = set("""a an the is are was be been do does did i me my you your we our it its this that
to of in on for from with at by and or if not no can could will would should have has had what which
when where who how why there they them their any get got please tell about much many long just want
need know us am happen happens after
week weeks year years today yesterday ago
still also already even""".split())  # lengths of time are not topics


class Section(BaseModel):
    id: str      # such as "RP-2"
    doc: str     # such as "Refund Policy"
    title: str
    text: str
    changes: list[str] = []  # sections this one overrides, such as AD-1 changing RP-2


def words(text: str) -> list[str]:
    found = re.findall(r"[a-z]+", text.lower())  # numbers are skipped: "40 days" is not a topic
    return [_root(w) for w in found if w not in STOP_WORDS]


def _root(word: str) -> str:
    """Trim common endings so "refunds" and "refunded" both match "refund"."""
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            word = word[: -len(ending)]
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def load_sections() -> list[Section]:
    sections = []
    for path in sorted(DOCS.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        doc = re.search(r"^# (.+)$", text, re.M).group(1)
        for sid, title, body in re.findall(r"^## ([A-Z]{2}-\d) (.+)\n((?:(?!## ).+\n?)*)", text, re.M):
            changes = [other for other in re.findall(r"\b[A-Z]{2}-\d\b", body) if other != sid]
            sections.append(Section(id=sid, doc=doc, title=title, text=body.strip(), changes=changes))
    return sections


class Search:
    def __init__(self):
        self.sections = load_sections()
        self.bags = [words(f"{s.doc} {s.title} {s.text}") for s in self.sections]
        self.average = sum(map(len, self.bags)) / len(self.bags)

    def _rarity(self, word: str) -> float:
        n = sum(word in bag for bag in self.bags)
        return math.log(1 + (len(self.bags) - n + 0.5) / (n + 0.5))

    def find(self, question: str, top: int = 4) -> list[tuple[Section, float]]:
        """Best sections with scores. An empty list means: the rule book doesn't cover this."""
        asked = set(words(question))
        total = sum(self._rarity(w) for w in asked)
        results = []
        for section, bag in zip(self.sections, self.bags):
            hits = [w for w in asked if w in bag]
            if not hits:
                continue
            coverage = sum(self._rarity(w) for w in hits) / total
            if len(hits) < MIN_SHARED and coverage < MIN_COVERAGE:
                continue
            score = 0.0
            for w in hits:
                count = bag.count(w)
                score += self._rarity(w) * count * 2.5 / (
                    count + 1.5 * (0.25 + 0.75 * len(bag) / self.average))
            results.append((section, round(score, 2)))
        return sorted(results, key=lambda r: -r[1])[:top]
