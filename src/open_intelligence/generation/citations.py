"""Check the answer's citations: do they exist, does every claim have one, do the sources support it?

Support is a simple lexical check (share of the sentence's content words found in the cited sources).
It catches invented citations and claims with nothing behind them; it is not a full fact check
(RAGAS faithfulness on Day 17 measures that with an LLM judge).
"""
import re
from dataclasses import dataclass, field

from open_intelligence.generation.prompt import NO_ANSWER

CITE_RE = re.compile(r"\[(\d+(?:\s*[-,–]\s*\d+)*)\]")
TRAILING_CITES_RE = re.compile(r"([.!?])[ \t]*((?:\[\d[^\]]*\][ \t]*)+)")
WORD_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STOPWORDS = set("""a an the and or but of to in on for with by from as at is are was were be been being this that
these those it its their there which who whom what when where how why than then also such can could may might
will would should not no more most other some any each both into over under about between through during while
we our they them he she his her you your i using use used based uses paper papers source sources study""".split())
MIN_WORDS = 4  # shorter sentences (headings, "In short:") are not checked


@dataclass
class SentenceCheck:
    text: str
    cited: list
    support: float | None       # None = not checked (too short or no citation)
    status: str                 # supported | weak | uncited | invalid_citation | skipped


@dataclass
class Verification:
    status: str                 # ok | needs_review | no_answer
    sentences: list = field(default_factory=list)
    cited_sources: list = field(default_factory=list)
    invalid_citations: list = field(default_factory=list)
    citation_coverage: float = 0.0   # checked sentences with at least one valid citation
    supported_ratio: float = 0.0     # cited sentences whose support >= min_support

    def summary(self) -> dict:
        return {"status": self.status, "citation_coverage": self.citation_coverage,
                "supported_ratio": self.supported_ratio, "cited_sources": self.cited_sources,
                "invalid_citations": self.invalid_citations,
                "problems": [{"sentence": s.text, "status": s.status, "support": s.support}
                             for s in self.sentences if s.status in ("weak", "uncited", "invalid_citation")]}


def parse_citations(text: str) -> list[int]:
    """'[1]', '[2, 3]', '[4-6]' -> [1, 2, 3, 4, 5, 6] (in order, no duplicates)."""
    found = []
    for group in CITE_RE.findall(text):
        for part in re.split(r"\s*,\s*", group):
            bounds = re.split(r"\s*[-–]\s*", part)
            if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                lo, hi = int(bounds[0]), int(bounds[1])
                numbers = range(lo, hi + 1) if 0 < hi - lo < 20 else [lo, hi]
            else:
                numbers = [int(bounds[0])]
            for n in numbers:
                if n not in found:
                    found.append(n)
    return found


def split_sentences(text: str) -> list[str]:
    """Sentence split. A citation placed after the period ('... retrieval. [2] Next') is moved before
    it first, so it stays with its own sentence."""
    text = TRAILING_CITES_RE.sub(lambda m: f" {m.group(2).strip()}{m.group(1)} ", text)
    pieces = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line)  # list markers
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"(])", line):
            part = " ".join(part.split())
            if part:
                pieces.append(part)
    return pieces


def content_words(text: str) -> set:
    return {w for w in WORD_RE.findall(CITE_RE.sub(" ", text.lower())) if len(w) > 2 and w not in STOPWORDS}

def remove_source_labels(text: str, labels: list[str]) -> str:
    """Small models sometimes copy the source headers ('Ragas: ... (2023), Abstract, p. 1') into the answer.
    Those are not claims: remove them (and the citation right after them) before checking and showing.
    A citation just before a label belongs to the previous sentence and is kept."""
    for label in sorted(set(labels), key=len, reverse=True):
        if len(label) < 12:
            continue
        text = re.sub(re.escape(label) + r"[ \t]*(?:\[\d+\])?", " ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return "\n".join(line.strip() for line in text.splitlines()).strip()

def remove_invalid(text: str, valid: set) -> str:
    """Drop citation numbers that point to no source ('[2][9]' -> '[2]' with 8 sources), merge repeats
    ('[4][4][4]' -> '[4]') and remove citations placed before any words at the start of the answer."""
    def fix(match):
        kept = [n for n in parse_citations(match.group(0)) if n in valid]
        return "".join(f"[{n}]" for n in kept)
    text = CITE_RE.sub(fix, text)
    text = re.sub(r"\[\d+\](?:[ \t]*\[\d+\])*",
                  lambda m: "".join(f"[{n}]" for n in parse_citations(m.group(0))), text)
    text = re.sub(r"[ \t]+([.,;:])", r"\1", text)
    return re.sub(r"^(?:\s*\[\d+\])+\s*", "", text).strip()


def verify(answer: str, source_texts: list[str], min_support: float = 0.5) -> Verification:
    """source_texts[i] is the text of source i+1."""
    if NO_ANSWER.lower().rstrip(".") in answer.lower():
        return Verification(status="no_answer")

    valid = set(range(1, len(source_texts) + 1))
    source_words = {n: content_words(source_texts[n - 1]) for n in valid}
    result = Verification(status="ok")
    invalid = set()

    for sentence in split_sentences(answer):
        cited = parse_citations(sentence)
        bad = [n for n in cited if n not in valid]
        invalid.update(bad)
        good = [n for n in cited if n in valid]
        words = content_words(sentence)
        if len(words) < MIN_WORDS:
            result.sentences.append(SentenceCheck(sentence, good, None, "skipped"))
            continue
        if not good:
            status = "invalid_citation" if bad else "uncited"
            result.sentences.append(SentenceCheck(sentence, [], None, status))
            continue
        cited_words = set().union(*(source_words[n] for n in good))
        support = round(len(words & cited_words) / len(words), 2)
        result.sentences.append(SentenceCheck(sentence, good, support,
                                              "supported" if support >= min_support else "weak"))

    checked = [s for s in result.sentences if s.status != "skipped"]
    cited = [s for s in checked if s.cited]
    result.citation_coverage = round(len(cited) / len(checked), 2) if checked else 0.0
    result.supported_ratio = round(sum(s.status == "supported" for s in cited) / len(cited), 2) if cited else 0.0
    result.cited_sources = sorted({n for s in result.sentences for n in s.cited})
    result.invalid_citations = sorted(invalid)
    if not checked or invalid or result.citation_coverage < 0.8 or result.supported_ratio < 0.8:
        result.status = "needs_review"
    return result