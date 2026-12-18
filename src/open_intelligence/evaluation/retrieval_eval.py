"""Run every question through several retrieval systems and score them at paper level.

Systems (same embeddings, same data; only the retrieval strategy changes):
  vector           Qdrant only
  vector+rerank    Qdrant + cross-encoder
  hybrid           Qdrant + Neo4j, RRF fusion
  hybrid+rerank    Qdrant + Neo4j, RRF, cross-encoder   (the default pipeline)
  agent            LangGraph agent: route, retrieve, grade, maybe rewrite (no LLM call)
"""
import csv
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from open_intelligence.agent import graph as agent_graph
from open_intelligence.evaluation import metrics
from open_intelligence.retrieval import hybrid

logger = logging.getLogger(__name__)

SYSTEMS = {
    "vector": {"use_graph": False, "use_rerank": False},
    "vector+rerank": {"use_graph": False, "use_rerank": True},
    "hybrid": {"use_graph": True, "use_rerank": False},
    "hybrid+rerank": {"use_graph": True, "use_rerank": True},
    "agent": {"agent": True},
}


def run_system(name: str, question: str, k: int, levels: list, cfg: dict, search=None, agent_retrieve=None):
    """Returns (chunks, extra info)."""
    options = SYSTEMS[name]
    if options.get("agent"):
        state = (agent_retrieve or agent_graph.retrieve)(question, levels, k, cfg=cfg)
        return state["found"].chunks, {"route": state["plan"].route, "retries": state["attempts"]}
    found = (search or hybrid.search)(question, k=k, access_levels=levels, cfg=cfg, **options)
    return found.chunks, {"errors": found.errors} if found.errors else {}


def evaluate(questions: list[dict], systems: list[str], cfg: dict, levels: list, k_values=(5, 10),
             chunks_per_search: int = 20, search=None, agent_retrieve=None) -> dict:
    rows, per_system = [], {s: [] for s in systems}
    for i, q in enumerate(questions, start=1):
        relevant = set(q["relevant_paper_ids"])
        for system in systems:
            start = time.time()
            try:
                chunks, info = run_system(system, q["question"], chunks_per_search, levels, cfg, search,
                                          agent_retrieve)
            except Exception as e:  # one failing question must not stop a long run
                logger.exception("%s failed on %s", system, q["id"])
                chunks, info = [], {"error": repr(e)}
            seconds = time.time() - start
            ranked = metrics.unique_papers(chunks)
            scores = metrics.score(ranked, relevant, k_values)
            per_system[system].append({**scores, "seconds": seconds})
            rows.append({"id": q["id"], "type": q.get("type", ""), "system": system, "question": q["question"],
                         "relevant": sorted(relevant), "top5": ranked[:5],
                         "first_hit_rank": next((r for r, p in enumerate(ranked, 1) if p in relevant), None),
                         **{k: round(v, 4) for k, v in scores.items()}, "seconds": round(seconds, 2), **info})
        logger.info("[%d/%d] %s", i, len(questions), q["id"])

    summary = {s: metrics.average(r) for s, r in per_system.items()}
    by_type = {}
    for t in sorted({q.get("type", "") for q in questions}):
        ids = {q["id"] for q in questions if q.get("type", "") == t}
        by_type[t] = {s: metrics.average([{k: v for k, v in r.items() if k in summary[s]}
                                          for r in rows if r["system"] == s and r["id"] in ids])
                      for s in systems}
    return {"summary": summary, "by_type": by_type, "rows": rows}


def table(summary: dict, keys=("recall@5", "recall@10", "mrr", "ndcg@10", "hit@10", "seconds")) -> str:
    lines = ["| system | " + " | ".join(keys) + " |", "|---" * (len(keys) + 1) + "|"]
    for system, values in summary.items():
        lines.append(f"| {system} | " + " | ".join(f"{values.get(k, 0):.3f}" for k in keys) + " |")
    return "\n".join(lines)


def save(report: dict, results_dir: Path, meta: dict) -> Path:
    """results_dir/retrieval_<time>.json + .csv, and retrieval_latest.json for the pytest regression check."""
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    payload = {"meta": {**meta, "created_at": stamp}, "summary": report["summary"], "by_type": report["by_type"]}
    out = results_dir / f"retrieval_{stamp}.json"
    out.write_text(json.dumps({**payload, "rows": report["rows"]}, indent=2, default=str))
    (results_dir / "retrieval_latest.json").write_text(json.dumps(payload, indent=2, default=str))
    with open(results_dir / f"retrieval_{stamp}.csv", "w", newline="") as f:
        fields = sorted({k for r in report["rows"] for k in r})
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(report["rows"])
    return out