"""The question-answering agent, as a LangGraph state machine.

        START -> plan -> retrieve -> grade --ok--> generate -> END
                            ^          |
                            |        weak (once)
                            +--- rewrite

plan      pick a route (agent.router): vector | graph | decompose | hybrid
retrieve  run the search the route asks for (decompose = one search per item, merged, reranked once)
grade     is the best chunk relevant enough? (reranker score, no LLM call)
rewrite   weak results -> keyword query, broader route, search again (at most agent.max_retries)
generate  the Day 14 answer pipeline on the chosen chunks (citations + citation check)

Security is NOT a node: security.secure_answer.ask() runs the input checks before the agent and the
output guard after it, and passes the trust-boundary chunk guard in as prepare_chunks.
"""
import logging
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from open_intelligence import settings
from open_intelligence.agent import router
from open_intelligence.generation import answer as answer_module
from open_intelligence.generation import llm_client
from open_intelligence.graph import neo4j_store
from open_intelligence.retrieval import fusion, graph_retriever, hybrid
from open_intelligence.retrieval.hybrid import HybridResult

logger = logging.getLogger(__name__)


class AgentState(TypedDict, total=False):
    question: str            # the user's question (already cleaned by the security layer)
    query: str               # what we search for (may be rewritten)
    filters: dict            # access_levels, year_from, year_to
    use_graph: bool
    use_rerank: bool
    plan: router.Plan
    found: HybridResult
    attempts: int
    grade: str               # ok | weak
    answer: Any              # generation.answer.Answer
    trace: list              # [{step, seconds, ...}] for the console now, Langfuse on Day 18


def _step(state: AgentState, step: str, started: float, **info) -> list:
    return [*state.get("trace", []), {"step": step, "seconds": round(time.time() - started, 3), **info}]


def link_entities(question: str, cfg: dict) -> list[str]:
    """Names of graph entities in the question; empty if Neo4j is unavailable."""
    try:
        driver = neo4j_store.get_driver()
        with driver.session() as session:
            index = graph_retriever.get_entity_index(session, cfg["retrieval"]["min_entity_key_chars"])
            return [m.name for m in index.link(question)]
    except Exception as e:
        logger.warning("entity linking skipped: %r", e)
        return []


def build(cfg: dict, gen_cfg: dict, prepare_chunks=None, search=None, rerank=None, chat=None,
          entities=None, retrieve_only: bool = False):
    """Compile the agent. search, rerank, chat and entities can be replaced in tests.
    retrieve_only: stop after grading (no LLM call) - used by the retrieval evaluation."""
    search = search or hybrid.search
    rerank = rerank or fusion.rerank
    entities = entities or (lambda q: link_entities(q, cfg))
    acfg, rcfg = cfg["agent"], cfg["retrieval"]
    k = gen_cfg["context_chunks"]

    def plan_node(state: AgentState) -> AgentState:
        start = time.time()
        names = entities(state["question"]) if state.get("use_graph", True) else []
        p = router.plan(state["question"], names, acfg["max_sub_questions"])
        if not state.get("use_graph", True) and p.route == "graph":
            p = router.Plan("vector", "graph disabled")
        return {"plan": p, "query": state["question"], "attempts": 0,
                "trace": _step(state, "plan", start, **p.to_dict(), entities=names)}

    def retrieve_node(state: AgentState) -> AgentState:
        start = time.time()
        p, f = state["plan"], state["filters"]
        if p.route == "decompose":
            lists, merged = {}, HybridResult(question=state["query"])
            for i, q in enumerate([state["query"], *p.sub_questions]):
                r = search(q, k=rcfg["rerank_candidates"], use_graph=state.get("use_graph", True),
                           use_rerank=False, cfg=cfg, **f)
                lists[f"q{i}"] = r.chunks
                merged.entities += [e for e in r.entities if e not in merged.entities]
                merged.errors.update(r.errors)
            fused = fusion.rrf(lists, rrf_k=rcfg["rrf_k"])[: rcfg["rerank_candidates"]]
            merged.chunks = (rerank(state["question"], fused, k, rcfg) if state.get("use_rerank", True)
                             else fused[:k])
            merged.counts = {"searches": len(lists), "fused": len(fused), "final": len(merged.chunks)}
            found = merged
        else:
            weights = {"vector": 1.0, "graph": acfg["graph_weight"]} if p.route == "graph" else None
            found = search(state["query"], k=k, use_graph=p.route != "vector" and state.get("use_graph", True),
                           use_rerank=state.get("use_rerank", True), cfg=cfg, weights=weights, **f)
        return {"found": found, "trace": _step(state, "retrieve", start, route=p.route, query=state["query"],
                                               counts=found.counts, errors=found.errors)}

    def grade_node(state: AgentState) -> AgentState:
        chunks = state["found"].chunks
        if not chunks:
            grade, best = "weak", None
        elif state.get("use_rerank", True):
            best = max(c.extra.get("rerank_logit", float("-inf")) for c in chunks)
            grade = "ok" if best >= acfg["min_top_logit"] else "weak"
        else:
            grade, best = "ok", None
        return {"grade": grade, "trace": _step(state, "grade", time.time(), grade=grade, best_logit=best)}

    def after_grade(state: AgentState) -> str:
        if state["grade"] == "weak" and state["attempts"] < acfg["max_retries"]:
            if router.keyword_query(state["question"]) != state["query"] or state["plan"].route == "vector":
                return "rewrite"
        return "generate"

    def rewrite_node(state: AgentState) -> AgentState:
        new_query = router.keyword_query(state["question"]) or state["question"]
        old = state["plan"]
        new_plan = router.Plan("hybrid", f"retry after weak results ({old.route})") if old.route != "decompose" else old
        return {"query": new_query, "plan": new_plan, "attempts": state["attempts"] + 1,
                "trace": _step(state, "rewrite", time.time(), query=new_query, route=new_plan.route)}

    def generate_node(state: AgentState) -> AgentState:
        start = time.time()
        found = state["found"]
        result = answer_module.answer(
            state["question"], gen_cfg=gen_cfg, chat=chat, prepare_chunks=prepare_chunks,
            search=lambda question, **kwargs: found)  # retrieval is already done by the agent
        trace = _step(state, "generate", start, status=result.status)
        result.timings["retrieval"] = round(sum(s["seconds"] for s in trace if s["step"] == "retrieve"), 2)
        result.timings["total"] = round(sum(s["seconds"] for s in trace), 2)
        result.retrieval["agent"] = {"plan": state["plan"].to_dict(), "attempts": state["attempts"],
                                     "final_query": state["query"], "trace": trace}
        return {"answer": result, "trace": trace}

    graph = StateGraph(AgentState)
    graph.add_node("plan", plan_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("grade", grade_node)
    graph.add_node("rewrite", rewrite_node)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "retrieve")
    graph.add_edge("retrieve", "grade")
    graph.add_edge("rewrite", "retrieve")
    if retrieve_only:
        graph.add_conditional_edges("grade", after_grade, {"rewrite": "rewrite", "generate": END})
    else:
        graph.add_node("generate", generate_node)
        graph.add_conditional_edges("grade", after_grade, {"rewrite": "rewrite", "generate": "generate"})
        graph.add_edge("generate", END)
    return graph.compile()


def get_config() -> dict:
    config = settings.load_config()
    return {"indexing": config["indexing"], "retrieval": config["retrieval"], "agent": config["agent"]}


def retrieve(question: str, access_levels: list, k: int, use_graph: bool = True, use_rerank: bool = True,
             cfg: dict | None = None, **deps) -> dict:
    """The agent's retrieval only (plan, retrieve, grade, maybe rewrite). Returns the final state:
    state['found'] (HybridResult), state['plan'], state['attempts'], state['trace']."""
    cfg = cfg or get_config()
    agent = build(cfg, {"context_chunks": k}, retrieve_only=True, **deps)
    filters = {"access_levels": access_levels, "year_from": None, "year_to": None}
    return agent.invoke({"question": question, "filters": filters, "use_graph": use_graph,
                         "use_rerank": use_rerank, "trace": []})


def answer_fn(question: str, access_levels: list, year_from: int | None = None, year_to: int | None = None,
              use_graph: bool = True, use_rerank: bool = True, prepare_chunks=None, **deps):
    """Same signature as generation.answer.answer, so secure_answer.ask() can run the agent instead."""
    cfg = deps.pop("cfg", None) or get_config()
    gen_cfg = deps.pop("gen_cfg", None) or llm_client.get_config()
    agent = build(cfg, gen_cfg, prepare_chunks=prepare_chunks, **deps)
    filters = {"access_levels": access_levels, "year_from": year_from, "year_to": year_to}
    state = agent.invoke({"question": question, "filters": filters, "use_graph": use_graph,
                          "use_rerank": use_rerank, "trace": []})
    return state["answer"]