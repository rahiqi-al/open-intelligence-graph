"""Answer evaluation: run the full secured agent on test questions, then judge the answers with RAGAS.

RAGAS metrics (LLM judge = Ollama through its OpenAI-compatible API, no reference answer needed):
  faithfulness        share of the answer's claims supported by the retrieved sources (hallucination check)
  answer_relevancy    does the answer address the question (the judge writes questions back from the
                      answer; their similarity to the real question is the score)
  context_relevance   are the retrieved sources relevant to the question (optional, 2 more judge calls)
Our own metrics, for comparison: citation_coverage, citation_supported (Day 14 lexical check),
source_hit (a relevant paper among the sources), status and latency.

A 3B judge is weak and sometimes returns unusable JSON: a failed metric is NaN and counted, not hidden.
"""
import asyncio
import csv
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from open_intelligence.generation import llm_client

logger = logging.getLogger(__name__)
CITE_RE = re.compile(r"\s*\[\d+(?:\s*[-,–]\s*\d+)*\]")


def strip_citations(text: str) -> str:
    """The judge should see claims, not our [n] markers."""
    return " ".join(CITE_RE.sub("", text).split())


def build_metrics(names: list[str], judge_model: str, embedding_model: str):
    """RAGAS metric objects with an Ollama judge. Imported here so the rest of the project never needs ragas."""
    os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")  # no usage telemetry to the RAGAS servers
    from openai import AsyncOpenAI
    from ragas.embeddings import HuggingFaceEmbeddings
    from ragas.llms import llm_factory
    from ragas.metrics.collections import AnswerRelevancy, ContextRelevance, Faithfulness

    url = llm_client.get_config()["ollama_url"]
    judge = llm_factory(judge_model, provider="openai",
                        client=AsyncOpenAI(base_url=f"{url}/v1", api_key="ollama", timeout=900))
    built = {}
    for name in names:
        if name == "faithfulness":
            built[name] = Faithfulness(llm=judge)
        elif name == "answer_relevancy":
            built[name] = AnswerRelevancy(llm=judge, embeddings=HuggingFaceEmbeddings(model=embedding_model),
                                          strictness=1)
        elif name == "context_relevance":
            built[name] = ContextRelevance(llm=judge)
        else:
            raise ValueError(f"unknown RAGAS metric {name!r}")
    return built


async def _score_one(metrics: dict, question: str, response: str, contexts: list[str]) -> dict:
    scores = {}
    for name, metric in metrics.items():
        start = time.time()
        try:
            if name == "faithfulness":
                result = await metric.ascore(user_input=question, response=response, retrieved_contexts=contexts)
            elif name == "answer_relevancy":
                result = await metric.ascore(user_input=question, response=response)
            else:
                result = await metric.ascore(user_input=question, retrieved_contexts=contexts)
            scores[name] = float(result.value)
        except Exception as e:  # judge failed (timeout, bad JSON from a small model)
            logger.warning("%s failed: %r", name, e)
            scores[name] = float("nan")
        scores[f"{name}_seconds"] = round(time.time() - start, 1)
    return scores


_LOOP = None


def score_answer(metrics: dict, question: str, response: str, contexts: list[str]) -> dict:
    """One event loop for the whole run: the judge's async HTTP client must not change loops."""
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(_score_one(metrics, question, response, contexts))


def evaluate(questions: list[dict], ask, metrics: dict, max_chars: int, on_result=None) -> list[dict]:
    """ask(question) -> Answer (the secured agent). on_result(answer, scores) e.g. sends scores to Langfuse."""
    rows = []
    for i, q in enumerate(questions, start=1):
        start = time.time()
        answer = ask(q["question"])
        answer_seconds = round(time.time() - start, 1)
        relevant = set(q.get("relevant_paper_ids", []))
        row = {"id": q["id"], "type": q.get("type", ""), "question": q["question"], "status": answer.status,
               "answer": answer.text, "answer_seconds": answer_seconds,
               "citation_coverage": (answer.verification or {}).get("citation_coverage"),
               "citation_supported": (answer.verification or {}).get("supported_ratio"),
               "source_hit": float(bool(relevant & {c.paper_id for c in answer.sources})) if relevant else None,
               "route": ((answer.retrieval or {}).get("agent") or {}).get("plan", {}).get("route")}
        if answer.status in ("ok", "needs_review") and answer.sources:
            contexts = [" ".join(c.text.split())[:max_chars] for c in answer.sources]
            row.update(score_answer(metrics, q["question"], strip_citations(answer.text), contexts))
        else:  # no answer to judge (refusal, no sources, LLM error)
            row.update({name: float("nan") for name in metrics})
        if on_result:
            on_result(answer, row)
        rows.append(row)
        logger.info("[%d/%d] %s status=%s %s", i, len(questions), q["id"], answer.status,
                    {k: row.get(k) for k in metrics})
    return rows


def summarize(rows: list[dict], metric_names: list[str]) -> dict:
    keys = [*metric_names, "citation_coverage", "citation_supported", "source_hit", "answer_seconds"]
    summary = {}
    for key in keys:
        values = [r[key] for r in rows if isinstance(r.get(key), (int, float)) and not math.isnan(r[key])]
        summary[key] = round(sum(values) / len(values), 4) if values else None
        if key in metric_names:
            summary[f"{key}_valid"] = f"{len(values)}/{len(rows)}"
    statuses = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    summary["statuses"] = statuses
    return summary


def save(rows: list[dict], summary: dict, results_dir: Path, meta: dict) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = results_dir / f"answers_{stamp}.json"
    out.write_text(json.dumps({"meta": {**meta, "created_at": stamp}, "summary": summary, "rows": rows},
                              indent=2, default=str))
    (results_dir / "answers_latest.json").write_text(json.dumps({"meta": meta, "summary": summary}, indent=2,
                                                                default=str))
    with open(results_dir / f"answers_{stamp}.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=sorted({k for r in rows for k in r}))
        writer.writeheader()
        writer.writerows(rows)
    return out