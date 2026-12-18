"""Question -> hybrid retrieval -> LLM answer with citations -> citation check.

The answer keeps the source numbers [n] of the prompt; references lists only the sources it cites.
No chunks found -> no LLM call: we say so instead of letting the model guess.
"""
import logging
import time
from dataclasses import dataclass, field

from open_intelligence.generation import citations, llm_client, prompt
from open_intelligence.retrieval import hybrid

logger = logging.getLogger(__name__)


@dataclass
class Answer:
    question: str
    text: str
    status: str                                    # ok | needs_review | no_answer | no_sources | llm_error
    references: list = field(default_factory=list)   # {n, chunk_id, paper_id, citation, doi, source}
    verification: dict = field(default_factory=dict)
    sources: list = field(default_factory=list)      # all chunks given to the LLM (RetrievedChunk)
    retrieval: dict = field(default_factory=dict)    # counts, entities, errors from hybrid search
    llm: dict = field(default_factory=dict)          # model, tokens, seconds
    timings: dict = field(default_factory=dict)
    security: dict = field(default_factory=dict)     # set by security.secure_answer (Day 15)

    def to_dict(self) -> dict:
        return {"question": self.question, "answer": self.text, "status": self.status,
                "references": self.references, "verification": self.verification,
                "retrieval": self.retrieval, "llm": self.llm, "timings": self.timings,
                "security": self.security, "sources": [c.to_dict() for c in self.sources]}


def references_for(chunks: list, cited: list[int]) -> list[dict]:
    refs = []
    for n in cited:
        c = chunks[n - 1]
        refs.append({"n": n, "chunk_id": c.chunk_id, "paper_id": c.paper_id, "citation": c.citation(),
                     "doi": c.doi, "source": c.source})
    return refs


def answer(question: str, access_levels: list | None = None, year_from: int | None = None,
           year_to: int | None = None, use_graph: bool = True, use_rerank: bool = True,
           gen_cfg: dict | None = None, search=None, chat=None, prepare_chunks=None) -> Answer:
    """search and chat can be replaced in tests (defaults: hybrid.search and llm_client.chat).
    prepare_chunks: applied to the retrieved chunks before the prompt (the security trust boundary).
    Use security.secure_answer.ask() for user-facing questions: it adds RBAC and the guards."""
    gen_cfg = gen_cfg or llm_client.get_config()
    search = search or hybrid.search
    chat = chat or llm_client.chat
    started = time.time()

    found = search(question, k=gen_cfg["context_chunks"], access_levels=access_levels, year_from=year_from,
                   year_to=year_to, use_graph=use_graph, use_rerank=use_rerank)
    chunks = found.chunks
    if prepare_chunks is not None:
        chunks = prepare_chunks(chunks)
    chunks = chunks[: gen_cfg["context_chunks"]]
    retrieval = {"counts": found.counts, "errors": found.errors, "timings": found.timings,
                 "entities": [e.name for e in found.entities]}
    result = Answer(question=question, text="", status="no_sources", sources=chunks, retrieval=retrieval)
    result.timings["retrieval"] = round(time.time() - started, 2)

    if not chunks:
        result.text = prompt.NO_ANSWER
        result.timings["total"] = round(time.time() - started, 2)
        return result

    messages = prompt.build_messages(question, chunks, gen_cfg["max_chars_per_chunk"])
    try:
        reply = chat(messages, gen_cfg)
    except llm_client.LLMError as e:
        logger.error("generation failed: %s", e)
        result.status, result.text = "llm_error", f"The answer could not be generated: {e}"
        result.timings["total"] = round(time.time() - started, 2)
        return result

    source_texts = [prompt.shorten(c.text, gen_cfg["max_chars_per_chunk"]) for c in chunks]
    labels = [c.citation() for c in chunks]
    reply = {**reply, "text": citations.remove_source_labels(reply["text"], labels)}
    check = citations.verify(reply["text"], source_texts, gen_cfg["min_support"])
    llm_seconds = reply.get("seconds") or 0

    # small models often forget the [n] format: ask once to rewrite with source numbers
    if needs_repair(check) and gen_cfg.get("repair_attempts", 0) > 0:
        retry = messages + [{"role": "assistant", "content": reply["text"]},
                            {"role": "user", "content": prompt.REPAIR_PROMPT.format(n=len(chunks))}]
        try:
            second = chat(retry, gen_cfg)
            second = {**second, "text": citations.remove_source_labels(second["text"], labels)}
            second_check = citations.verify(second["text"], source_texts, gen_cfg["min_support"])
            llm_seconds += second.get("seconds") or 0
            if better(second_check, check):
                reply, check = second, second_check
                result.llm["repaired"] = True
        except llm_client.LLMError as e:
            logger.warning("repair call failed, keeping the first answer: %s", e)

    result.llm.update({k: v for k, v in reply.items() if k != "text"})
    result.timings["generation"] = round(llm_seconds, 2)
    result.text = citations.remove_invalid(reply["text"], set(range(1, len(chunks) + 1)))
    result.status = check.status
    result.verification = check.summary()
    result.references = references_for(chunks, check.cited_sources)
    result.timings["total"] = round(time.time() - started, 2)
    return result


def needs_repair(check) -> bool:
    return check.status == "needs_review" and (check.citation_coverage < 0.8 or bool(check.invalid_citations))


def better(new, old) -> bool:
    """Prefer the answer with more cited sentences; on a tie, the better supported one."""
    if new.status == "no_answer":
        return False
    return (new.citation_coverage, new.supported_ratio) > (old.citation_coverage, old.supported_ratio)