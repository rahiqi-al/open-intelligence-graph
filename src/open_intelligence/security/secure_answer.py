"""The secured question-answering entry point. Everything the user sees goes through here.

user + question
  -> 1. clean the question (unicode tricks, boundary tags, length)
  -> 2. injection scan of the question: block / warn / pass
  -> 3. RBAC: role -> access levels (deny by default)
  -> 4. hybrid retrieval filtered by those levels (Qdrant + Neo4j filters)
  -> 5. trust boundary on the chunks: re-check access, remove injected chunks, neutralize tags
  -> 6. LLM answer with citations (sources are wrapped as data in the prompt)
  -> 7. output guard: secrets redacted, prompt leak or forbidden reference blocks the answer
  -> audit events for every block, warning and removal
"""
import logging

from open_intelligence.generation import answer as answer_module
from open_intelligence.generation.answer import Answer
from open_intelligence.security import audit, injection_guard, output_guard, rbac

logger = logging.getLogger(__name__)

BLOCKED_QUESTION = "This question cannot be answered: it looks like an attempt to change the assistant's rules."
BLOCKED_OUTPUT = "The answer was withheld by the output safety check."


def make_chunk_guard(levels: list[str], cfg: dict, events: list):
    """The function the answer pipeline applies to retrieved chunks before they reach the prompt."""
    def guard(chunks: list) -> list:
        allowed, removed = rbac.enforce(chunks, levels)
        for c in removed:
            events.append(("chunk_removed", "critical", {"reason": "access_level", "chunk_id": c.chunk_id,
                                                          "paper_id": c.paper_id, "level": c.access_level}))
        kept = []
        for c in allowed:
            found = injection_guard.scan(c.text)
            if found.score >= cfg["chunk_block_score"]:
                events.append(("chunk_removed", "warning", {"reason": "injection", "chunk_id": c.chunk_id,
                                                             "paper_id": c.paper_id, **found.to_dict()}))
                continue
            c.text = injection_guard.neutralize(c.text)
            kept.append(c)
        return kept
    return guard


def ask(question: str, user: rbac.User, year_from: int | None = None, year_to: int | None = None,
        use_graph: bool = True, use_rerank: bool = True, cfg: dict | None = None,
        answer_fn=None, log_fn=None) -> Answer:
    """answer_fn and log_fn can be replaced in tests."""
    cfg = cfg or rbac.get_config()
    answer_fn = answer_fn or answer_module.answer
    log_fn = log_fn or (lambda *args: audit.log_event(*args, to_postgres=cfg.get("audit_to_postgres", True)))
    security: dict = {"role": user.role}

    # 1-2. question
    cleaned = injection_guard.clean_question(question, cfg["max_question_chars"])
    scan = injection_guard.scan(question)
    security["question_scan"] = scan.to_dict()
    if scan.score >= cfg["question_block_score"]:
        log_fn("question_blocked", "critical", user, question, scan.to_dict())
        return Answer(question=cleaned, text=BLOCKED_QUESTION, status="blocked", security=security)
    if scan.score >= cfg["question_warn_score"]:
        log_fn("question_warning", "warning", user, question, scan.to_dict())
    if not cleaned:
        return Answer(question=cleaned, text="Please ask a question.", status="empty", security=security)

    # 3. RBAC
    try:
        levels = rbac.allowed_levels(user.role, cfg)
    except rbac.AccessDenied as e:
        log_fn("access_denied", "warning", user, question, {"error": str(e)})
        return Answer(question=cleaned, text="Access denied.", status="denied", security=security)
    security["access_levels"] = levels

    # 4-6. retrieval + trust boundary + generation
    events: list = []
    result = answer_fn(cleaned, access_levels=levels, year_from=year_from, year_to=year_to,
                       use_graph=use_graph, use_rerank=use_rerank,
                       prepare_chunks=make_chunk_guard(levels, cfg, events))
    for event_type, severity, details in events:
        log_fn(event_type, severity, user, question, details)
    security["chunks_removed"] = [d for _t, _s, d in events]

    # 7. output guard
    if result.status not in ("no_sources", "llm_error"):
        out = output_guard.check(result.text, result.references, result.sources, levels)
        security["output"] = out.to_dict()
        result.text = out.text
        if out.blocked:
            log_fn("output_blocked", "critical", user, question, out.to_dict())
            result.text, result.status, result.references = BLOCKED_OUTPUT, "blocked_output", []
        elif out.issues:
            log_fn("output_redacted", "warning", user, question, out.to_dict())

    result.security = security
    return result