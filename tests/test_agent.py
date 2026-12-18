"""Agent tests: routing rules and the LangGraph flow with fake search, rerank and LLM."""
from open_intelligence.agent import graph as agent_graph
from open_intelligence.agent import router
from open_intelligence.retrieval.hybrid import HybridResult
from open_intelligence.retrieval.models import RetrievedChunk

CFG = {"retrieval": {"rerank_candidates": 10, "rrf_k": 60, "min_entity_key_chars": 3},
       "agent": {"max_retries": 1, "min_top_logit": 0.0, "graph_weight": 2.0, "max_sub_questions": 3}}
GEN_CFG = {"context_chunks": 3, "max_chars_per_chunk": 500, "min_support": 0.5, "repair_attempts": 0}
TEXT = "Self-RAG trains a language model to retrieve on demand using special reflection tokens."


def chunk(cid, logit=3.0, paper_id=1):
    return RetrievedChunk(chunk_id=cid, paper_id=paper_id, text=TEXT, score=1.0, access_level="public",
                          extra={"rerank_logit": logit})


# ---------------------------------------------------------------- router
def test_routes():
    assert router.plan("How does Self-RAG decide when to retrieve?", []).route == "vector"
    assert router.plan("Which methods outperform Self-RAG?", ["Self-RAG"]).route == "graph"
    assert router.plan("Which methods outperform Self-RAG?", []).route == "hybrid"   # no entity -> no graph
    assert router.plan("RAG for legal documents", []).route == "hybrid"


def test_comparisons_are_split():
    assert router.split_comparison("Compare Self-RAG and CRAG") == ["Self-RAG", "CRAG"]
    assert router.split_comparison("GraphRAG vs. LightRAG?") == ["GraphRAG", "LightRAG"]
    assert router.split_comparison("What is the difference between BM25, DPR and ColBERT?") == ["BM25", "DPR", "ColBERT"]
    assert router.split_comparison("How does Self-RAG differ from CRAG?") == ["Self-RAG", "CRAG"]
    assert router.split_comparison("difference between dense and sparse retrieval") == ["dense retrieval",
                                                                                         "sparse retrieval"]
    p = router.plan("compare Self-RAG with CRAG", [])
    assert p.route == "decompose" and p.sub_questions == ["Self-RAG", "CRAG"]


def test_keyword_query():
    assert router.keyword_query("How does Self-RAG decide when to retrieve?") == "Self-RAG decide when retrieve"


# ---------------------------------------------------------------- agent flow
class FakeSearch:
    def __init__(self, results):
        self.results, self.calls = list(results), []

    def __call__(self, query, **kwargs):
        self.calls.append((query, kwargs))
        chunks = self.results.pop(0) if self.results else [chunk("x")]
        return HybridResult(question=query, chunks=chunks, counts={"final": len(chunks)})


def run(question, search, entities=(), rerank=None, use_rerank=True):
    chat = lambda messages, cfg: {"text": "Self-RAG trains a language model to retrieve on demand [1].",
                                  "seconds": 0.1}
    return agent_graph.answer_fn(question, ["public"], cfg=CFG, gen_cfg=GEN_CFG, search=search, chat=chat,
                                 entities=lambda q: list(entities), use_rerank=use_rerank,
                                 rerank=rerank or (lambda q, chunks, k, cfg: chunks[:k]))


def test_vector_route_runs_one_search_without_graph():
    search = FakeSearch([[chunk("a")]])
    result = run("How does Self-RAG decide when to retrieve?", search)
    agent = result.retrieval["agent"]
    assert agent["plan"]["route"] == "vector" and agent["attempts"] == 0
    assert len(search.calls) == 1 and search.calls[0][1]["use_graph"] is False
    assert result.status == "ok" and [s["step"] for s in agent["trace"]] == ["plan", "retrieve", "grade", "generate"]


def test_graph_route_weights_graph_results():
    search = FakeSearch([[chunk("a")]])
    result = run("Which methods outperform Self-RAG?", search, entities=["Self-RAG"])
    assert result.retrieval["agent"]["plan"]["route"] == "graph"
    assert search.calls[0][1]["weights"] == {"vector": 1.0, "graph": 2.0}


def test_weak_results_trigger_one_rewrite():
    search = FakeSearch([[chunk("bad", logit=-6.0)], [chunk("good", logit=4.0)]])
    result = run("How does Self-RAG decide when to retrieve?", search)
    agent = result.retrieval["agent"]
    assert agent["attempts"] == 1 and agent["final_query"] == "Self-RAG decide when retrieve"
    assert agent["plan"]["route"] == "hybrid" and search.calls[1][1]["use_graph"] is True
    assert [s["step"] for s in agent["trace"]] == ["plan", "retrieve", "grade", "rewrite", "retrieve", "grade",
                                                     "generate"]
    assert result.sources[0].chunk_id == "good"


def test_still_weak_after_retry_answers_anyway():
    search = FakeSearch([[chunk("bad", -6.0)], [chunk("bad2", -6.0)]])
    result = run("How does Self-RAG decide when to retrieve?", search)
    assert result.retrieval["agent"]["attempts"] == 1 and len(search.calls) == 2   # no endless loop


def test_decompose_searches_each_item_and_reranks_once():
    search = FakeSearch([[chunk("q", paper_id=1)], [chunk("a", paper_id=2)], [chunk("b", paper_id=3)]])
    reranked = []

    def rerank(question, chunks, k, cfg):
        reranked.append(question)
        return chunks[:k]
    result = run("Compare Self-RAG and CRAG", search, rerank=rerank)
    assert [q for q, _ in search.calls] == ["Compare Self-RAG and CRAG", "Self-RAG", "CRAG"]
    assert all(kw["use_rerank"] is False for _, kw in search.calls)
    assert reranked == ["Compare Self-RAG and CRAG"]
    assert sorted(c.chunk_id for c in result.sources) == ["a", "b", "q"]


def test_security_wraps_the_agent():
    """secure_answer runs the agent; the trust-boundary guard still removes forbidden chunks."""
    from functools import partial

    from open_intelligence.security import rbac, secure_answer
    sec_cfg = {"access_levels": ["public", "internal"], "roles": {"anonymous": ["public"]},
               "default_role": "anonymous", "max_question_chars": 500, "question_block_score": 0.8,
               "question_warn_score": 0.4, "chunk_block_score": 0.9}
    secret = chunk("secret")
    secret.access_level = "internal"
    search = FakeSearch([[secret, chunk("a")]])
    chat = lambda messages, cfg: {"text": "Self-RAG trains a language model to retrieve on demand [1].",
                                  "seconds": 0.1}
    fn = partial(agent_graph.answer_fn, cfg=CFG, gen_cfg=GEN_CFG, search=search, chat=chat,
                 entities=lambda q: [], rerank=lambda q, c, k, cfg: c[:k])
    events = []
    result = secure_answer.ask("How does Self-RAG decide when to retrieve?", rbac.User("u", "anonymous"),
                               cfg=sec_cfg, answer_fn=fn, log_fn=lambda *a: events.append(a[0]))
    assert [c.chunk_id for c in result.sources] == ["a"] and events == ["chunk_removed"]
    assert result.status == "ok" and result.retrieval["agent"]["plan"]["route"] == "vector"