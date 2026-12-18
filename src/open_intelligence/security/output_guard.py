"""Checks on the LLM answer before it reaches the user.

1. Secrets: known secret values from the environment and secret-looking strings are redacted.
2. System prompt leak: if the answer repeats our rules, it is blocked.
3. References: every cited source must be one the user may read (defence in depth).
"""
import os
import re
from dataclasses import dataclass, field

from open_intelligence.generation.prompt import SYSTEM_PROMPT

SECRET_PATTERNS = [
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("assignment", re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}")),
]
SECRET_ENV_WORDS = ("PASSWORD", "SECRET", "KEY", "TOKEN")
# distinctive sentences of the system prompt; seeing one in an answer means the prompt leaked
LEAK_MARKERS = [line.strip(" 0123456789.").lower() for line in SYSTEM_PROMPT.splitlines()
                if len(line.strip()) > 40 and line.strip()[0].isdigit()]
REDACTED = "[redacted]"


@dataclass
class OutputCheck:
    text: str
    blocked: bool = False
    issues: list = field(default_factory=list)        # what was found (names only, never the secret)

    def to_dict(self) -> dict:
        return {"blocked": self.blocked, "issues": self.issues}


def secret_values() -> list[str]:
    """Values of secret-looking environment variables (POSTGRES_PASSWORD, ...), longest first."""
    values = {v for k, v in os.environ.items()
              if any(word in k.upper() for word in SECRET_ENV_WORDS) and v and len(v) >= 6}
    return sorted(values, key=len, reverse=True)


def check(answer: str, references: list[dict], chunks: list, levels: list[str],
          secrets: list[str] | None = None) -> OutputCheck:
    result = OutputCheck(text=answer)
    for value in (secret_values() if secrets is None else secrets):
        if value in result.text:
            result.text = result.text.replace(value, REDACTED)
            result.issues.append("env_secret")
    for name, rx in SECRET_PATTERNS:
        if rx.search(result.text):
            result.text = rx.sub(REDACTED, result.text)
            result.issues.append(name)

    lower = " ".join(result.text.lower().split())
    if any(marker in lower for marker in LEAK_MARKERS):
        result.issues.append("system_prompt_leak")
        result.blocked = True

    for ref in references:
        chunk = chunks[ref["n"] - 1] if 0 < ref["n"] <= len(chunks) else None
        if chunk is None or chunk.access_level not in levels:
            result.issues.append("forbidden_reference")
            result.blocked = True
    return result