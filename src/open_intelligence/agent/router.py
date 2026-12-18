"""Decide how to search for a question. Rules, no LLM: fast, free and predictable on a CPU.

vector     "how / what / why" questions about one thing: text similarity is enough
graph      relationship questions about known entities ("which methods outperform Self-RAG"):
           graph results get more weight in the fusion
decompose  comparisons ("compare A and B", "A vs B"): one search per item, merged, reranked once
hybrid     everything else
"""
import re
from dataclasses import dataclass, field

RELATION_RE = re.compile(
    r"\b(outperform\w*|better than|beats?|improv\w* (on|over|upon)|based on|built on|extends?|"
    r"compared? (with|to)|evaluated on|benchmark\w*|datasets? (used|for)|used (by|for|in|to)|uses?|"
    r"which (papers?|methods?|models?|works?|approaches)|who (proposed|introduced)|proposed by|"
    r"cites?|cited by|related to|alternatives? to|builds? on)\b", re.IGNORECASE)
COMPARE_RES = [
    re.compile(r"\b(?:compare|comparison (?:of|between)|differences? between)\s+(.+?)\s+(?:and|vs\.?|versus|with|to)\s+(.+?)\s*[?.!]*$",
               re.IGNORECASE),
    re.compile(r"^(?:what is |how does )?(.+?)\s+(?:vs\.?|versus)\s+(.+?)\s*[?.!]*$", re.IGNORECASE),
    re.compile(r"\bhow (?:does|do|is|are)\s+(.+?)\s+differ (?:from|with)\s+(.+?)\s*[?.!]*$", re.IGNORECASE),
]
DEFINITION_RE = re.compile(r"^\s*(how|what|why|explain|describe|define|summari[sz]e)\b", re.IGNORECASE)
QUESTION_WORDS = re.compile(r"\b(what|which|how|why|does|do|is|are|the|a|an|of|in|on|for|to|about|explain|"
                            r"describe|tell|me|please|can|you)\b", re.IGNORECASE)


@dataclass
class Plan:
    route: str                      # vector | graph | decompose | hybrid
    reason: str
    sub_questions: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"route": self.route, "reason": self.reason, "sub_questions": self.sub_questions}


def split_comparison(question: str, max_items: int = 3) -> list[str]:
    for rx in COMPARE_RES:
        m = rx.search(question.strip())
        if m:
            items = [part for group in m.groups() for part in re.split(r"\s*,\s*|\s+and\s+", group)]
            items = [i.strip(" ,.?") for i in items if len(i.strip(" ,.?")) >= 2]
            if len(items) >= 2:
                # "dense and sparse retrieval" -> "dense retrieval", "sparse retrieval"
                tail = items[-1].split()[1:]
                if tail:
                    items = [f"{i} {' '.join(tail)}" if len(i.split()) == 1 else i for i in items[:-1]] + items[-1:]
                return items[:max_items]
    return []


def plan(question: str, entity_names: list[str], max_sub_questions: int = 3) -> Plan:
    """entity_names: graph entities found in the question (from the graph retriever's entity index)."""
    items = split_comparison(question, max_sub_questions)
    if items:
        return Plan("decompose", f"comparison of {len(items)} items", items)
    if RELATION_RE.search(question):
        if entity_names:
            return Plan("graph", f"relationship question about {', '.join(entity_names[:3])}")
        return Plan("hybrid", "relationship question, but no known entity in the graph")
    if DEFINITION_RE.search(question):
        return Plan("vector", "explanation question")
    return Plan("hybrid", "general question")


def keyword_query(question: str) -> str:
    """Rewrite used when retrieval was weak: keep only the content words ('how does X work' -> 'X work')."""
    words = QUESTION_WORDS.sub(" ", question)
    return " ".join(re.sub(r"[?!.,;:]", " ", words).split())