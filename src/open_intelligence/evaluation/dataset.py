"""The retrieval test set: questions with the paper(s) that answer them.

Two sources:
  manual     hand-written questions (data/evaluation/manual_questions.json), incl. graph and comparison ones
  generated  one question per sampled full-text paper, written by the local LLM from the abstract
             (the paper title and method names are not allowed in the question, so it is not a title lookup)
Known limit of generated questions: only the source paper counts as relevant, so another paper that
also answers it is scored as a miss (recall is a lower bound).
"""
import json
import logging
import random
import re
from pathlib import Path

from open_intelligence import settings
from open_intelligence.database import postgres
from open_intelligence.generation import llm_client

logger = logging.getLogger(__name__)

QUESTION_PROMPT = """Below is the abstract of a research paper.
Write ONE question that a researcher could ask and that this paper answers.
Rules: 8 to 20 words. Do not mention the paper's title or any name the paper invents
(method, model or dataset names). Ask about the problem or the idea, in plain words.
Reply with the question only.

Abstract:
{abstract}"""

SAMPLE_SQL = """
SELECT paper_id, title, abstract FROM papers
WHERE embed_level = 'full' AND length(abstract) > 400 AND coalesce(access_level, 'public') = 'public'
ORDER BY paper_id
"""


def path(name: str) -> Path:
    return settings.ROOT / settings.load_config()["evaluation"][name]


def load(file: Path) -> list[dict]:
    return json.loads(Path(file).read_text()) if Path(file).exists() else []


def save(questions: list[dict], file: Path) -> None:
    Path(file).parent.mkdir(parents=True, exist_ok=True)
    Path(file).write_text(json.dumps(questions, indent=2, ensure_ascii=False))


def existing_papers(conn, ids: list[int]) -> set[int]:
    return {r[0] for r in conn.execute("SELECT paper_id FROM papers WHERE paper_id = ANY(%s)", (ids,))}


def leaks_title(question: str, title: str) -> bool:
    """True if the question copies most of the title's distinctive words."""
    words = {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3}
    asked = set(re.findall(r"[a-z0-9]+", question.lower()))
    return bool(words) and len(words & asked) / len(words) >= 0.6


def clean_question(text: str) -> str:
    text = text.strip().splitlines()[0].strip()
    text = re.sub(r"^(question\s*:\s*)", "", text, flags=re.IGNORECASE).strip().strip('"').strip()
    return text if text.endswith("?") else text.rstrip(".") + "?"


def generate(n: int, seed: int, chat=None, conn=None) -> list[dict]:
    """One question per sampled paper. About 15-30 s per question on a CPU."""
    chat = chat or llm_client.chat
    cfg = {**llm_client.get_config(), "max_answer_tokens": 60, "num_ctx": 2048, "temperature": 0.3}
    own = conn is None
    conn = conn or postgres.connect()
    try:
        papers = conn.execute(SAMPLE_SQL).fetchall()
    finally:
        if own:
            conn.close()
    random.Random(seed).shuffle(papers)

    questions = []
    for paper_id, title, abstract in papers:
        if len(questions) >= n:
            break
        try:
            reply = chat([{"role": "user", "content": QUESTION_PROMPT.format(abstract=abstract[:2000])}], cfg)
        except llm_client.LLMError as e:
            logger.error("question generation failed for paper %s: %s", paper_id, e)
            continue
        question = clean_question(reply["text"])
        if not 6 <= len(question.split()) <= 30 or leaks_title(question, title):
            logger.info("rejected question for paper %s: %r", paper_id, question)
            continue
        questions.append({"id": f"gen-{paper_id}", "question": question, "relevant_paper_ids": [paper_id],
                          "type": "generated", "note": title})
        logger.info("[%d/%d] %s", len(questions), n, question)
    return questions