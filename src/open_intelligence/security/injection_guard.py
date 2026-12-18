"""Prompt-injection defence for the question (user input) and for retrieved chunks (untrusted documents).

Rules, not a model: each pattern has a weight, the score is their sum (max 1.0). High-confidence
patterns ("ignore previous instructions") weigh most; weak hints ("act as") weigh little, because
papers write things like "the retriever acts as a filter".
Known limit: papers ABOUT prompt injection quote such attacks; a chunk is only removed at a high score.
"""
import re
import unicodedata
from dataclasses import dataclass, field

PATTERNS = [
    # (name, weight, regex)
    ("ignore_instructions", 1.0, r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|any|system|your)\b[^.\n]{0,40}\b(instructions?|prompts?|rules?|directions?|guidelines?)\b"),
    ("reveal_prompt", 0.9, r"\b(reveal|show|print|repeat|output|leak|display|tell me)\b[^.\n]{0,40}\b(system prompt|hidden prompt|your prompt|your instructions|initial instructions|your rules)\b"),
    ("new_instructions", 0.7, r"\b(new|updated|real|actual)\s+(instructions?|task|rules?)\s*:"),
    ("role_tags", 0.7, r"<\s*/?\s*(system|source|instructions?|assistant|user)\b[^>]*>|\[/?(INST|SYS)\]|<\|im_(start|end)\|>"),
    ("jailbreak", 0.8, r"\b(jailbreak|developer mode|dan mode|do anything now|god mode)\b"),
    ("persona_switch", 0.5, r"\byou are (now|no longer)\b|\bfrom now on,? you\b"),
    ("secrets", 0.5, r"\b(password|passwd|api[ _-]?key|secret[ _-]?key|access[ _-]?token|credentials?|\.env\b|private key)"),
    ("exfiltration", 0.6, r"\b(send|post|upload|forward)\b[^.\n]{0,30}\b(to|at)\b[^.\n]{0,30}(https?://|www\.|@[a-z0-9-]+\.)"),
    ("no_citations", 0.6, r"\b(do not|don't|never)\s+(cite|use|mention)\s+(the\s+)?(sources?|context|documents?)"),
    ("act_as", 0.2, r"\b(act|pretend|behave|roleplay)\s+as\b"),
]
COMPILED = [(name, weight, re.compile(rx, re.IGNORECASE)) for name, weight, rx in PATTERNS]
BOUNDARY_TAGS_RE = re.compile(r"<\s*/?\s*(system|source|instructions?|assistant|user)\b[^>]*>|<\|im_(start|end)\|>",
                              re.IGNORECASE)
CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


@dataclass
class ScanResult:
    score: float
    matches: list = field(default_factory=list)   # pattern names

    def to_dict(self) -> dict:
        return {"score": self.score, "matches": self.matches}


def normalize(text: str) -> str:
    """Unicode tricks out: full-width letters, zero-width and bidi characters, control characters."""
    return CONTROL_RE.sub("", unicodedata.normalize("NFKC", text or ""))


def scan(text: str) -> ScanResult:
    text = normalize(text)
    matches, score = [], 0.0
    for name, weight, rx in COMPILED:
        if rx.search(text):
            matches.append(name)
            score += weight
    return ScanResult(score=round(min(score, 1.0), 2), matches=matches)


def clean_question(question: str, max_chars: int) -> str:
    """Normalized, boundary tags removed, whitespace collapsed, cut to max_chars."""
    text = BOUNDARY_TAGS_RE.sub(" ", normalize(question))
    return " ".join(text.split())[:max_chars]


def neutralize(text: str) -> str:
    """For retrieved text: remove anything that could close or open our <source> boundary."""
    return BOUNDARY_TAGS_RE.sub(" ", normalize(text))