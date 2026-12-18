"""Langfuse tracing: one trace per question, built from the finished Answer.

trace "ask"            input: question, output: answer, user, status, route
  span plan            route, reason, entities
  span retrieve        query, counts, and the chunks (paper, section, source, scores)
  span grade/rewrite   best reranker score, retry query
  generation generate  model, prompt/answer tokens, the answer
  span security        question scan, chunks removed, output guard
  scores               citation_coverage, citation_supported (+ RAGAS scores from the answer evaluation)

Tracing never breaks answering: no keys, Langfuse down or any SDK error -> a warning and None.
The trace is written after the answer, from the timings each agent step recorded, so the pipeline
code has no Langfuse calls inside it.
"""
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from open_intelligence import settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_client():
    cfg = settings.load_config().get("observability", {})
    public, secret = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")
    if not cfg.get("langfuse_enabled", False) or not public or not secret:
        return None
    try:
        from langfuse import Langfuse
        return Langfuse(public_key=public, secret_key=secret,
                        host=os.getenv("LANGFUSE_HOST", cfg.get("langfuse_host", "http://localhost:3000")))
    except Exception as e:
        logger.warning("Langfuse disabled: %r", e)
        return None


def chunk_summary(chunks) -> list[dict]:
    return [{"rank": i, "paper_id": c.paper_id, "title": c.title, "section": c.section, "source": c.source,
             "access_level": c.access_level, "score": round(float(c.score), 4),
             "rerank_logit": c.extra.get("rerank_logit"), "graph_reasons": c.extra.get("graph_reasons")}
            for i, c in enumerate(chunks, start=1)]


def trace_answer(result, user, client=None, now: datetime | None = None) -> str | None:
    """Write the answer as a Langfuse trace. Returns the trace id (or None if tracing is off)."""
    client = client or get_client()
    if client is None:
        return None
    try:
        agent = (result.retrieval or {}).get("agent") or {}
        steps = agent.get("trace", [])
        end = now or datetime.now(timezone.utc)
        total = sum(s.get("seconds", 0) for s in steps) or (result.timings or {}).get("total", 0) or 0
        start = end - timedelta(seconds=total)

        trace = client.trace(
            name="ask", user_id=getattr(user, "user_id", None), input=result.question, output=result.text,
            timestamp=start,
            tags=[result.status, agent.get("plan", {}).get("route", "no-agent"), getattr(user, "role", "")],
            metadata={"status": result.status, "role": getattr(user, "role", None),
                      "references": result.references, "timings": result.timings})

        clock = start
        for step in steps:
            step_end = clock + timedelta(seconds=step.get("seconds", 0))
            info = {k: v for k, v in step.items() if k not in ("step", "seconds")}
            if step["step"] == "generate":
                usage = {k: v for k, v in {"input": result.llm.get("prompt_tokens"),
                                           "output": result.llm.get("answer_tokens")}.items() if v is not None}
                trace.generation(name="generate", model=result.llm.get("model"), start_time=clock, end_time=step_end,
                                 input=[{"source": n, **c} for n, c in enumerate(chunk_summary(result.sources), 1)],
                                 output=result.text, usage_details=usage or None,
                                 metadata={**info, "repaired": result.llm.get("repaired", False),
                                           "verification": result.verification})
            else:
                output = info
                if step["step"] == "retrieve" and step is steps_last_retrieve(steps):
                    output = {**info, "chunks": chunk_summary(result.sources)}
                trace.span(name=step["step"], start_time=clock, end_time=step_end, input=info.get("query"),
                           output=output)
            clock = step_end

        if result.security:
            removed = result.security.get("chunks_removed") or []
            level = "WARNING" if removed or result.status.startswith("blocked") else "DEFAULT"
            trace.span(name="security", start_time=start, end_time=start, output=result.security, level=level)

        if result.verification:
            trace.score(name="citation_coverage", value=float(result.verification.get("citation_coverage", 0)))
            trace.score(name="citation_supported", value=float(result.verification.get("supported_ratio", 0)))
        return trace.id
    except Exception as e:
        logger.warning("Langfuse trace failed: %r", e)
        return None


def steps_last_retrieve(steps: list) -> dict | None:
    """The retrieve step whose chunks were used (the last one, after a possible rewrite)."""
    retrieves = [s for s in steps if s["step"] == "retrieve"]
    return retrieves[-1] if retrieves else None


def add_scores(trace_id: str | None, scores: dict, client=None, comment: str | None = None) -> None:
    """Attach scores (e.g. RAGAS faithfulness) to an existing trace."""
    client = client or get_client()
    if client is None or not trace_id:
        return
    try:
        for name, value in scores.items():
            if value is not None and value == value:  # skip None and NaN
                client.score(trace_id=trace_id, name=name, value=float(value), comment=comment)
    except Exception as e:
        logger.warning("Langfuse score failed: %r", e)


def trace_url(trace_id: str | None) -> str | None:
    if not trace_id:
        return None
    host = os.getenv("LANGFUSE_HOST", settings.load_config().get("observability", {}).get("langfuse_host", ""))
    return f"{host.rstrip('/')}/trace/{trace_id}"


def flush(client=None) -> None:
    client = client or get_client()
    if client is not None:
        try:
            client.flush()
        except Exception as e:
            logger.warning("Langfuse flush failed: %r", e)