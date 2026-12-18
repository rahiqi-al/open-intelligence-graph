"""Answer evaluation (RAGAS loop with fake metrics) and Langfuse tracing (fake client). No services needed."""
import math
from datetime import datetime, timezone
from types import SimpleNamespace

from open_intelligence.evaluation import answer_eval
from open_intelligence.generation.answer import Answer
from open_intelligence.observability import tracing
from open_intelligence.retrieval.models import RetrievedChunk
from open_intelligence.security.rbac import User


def chunk(cid, paper_id):
    return RetrievedChunk(chunk_id=cid, paper_id=paper_id, text="Self-RAG uses reflection tokens.", score=0.9,
                          title="Self-RAG", section="Method", source="vector", access_level="public",
                          extra={"rerank_logit": 5.1})


def answer(status="ok"):
    trace = [{"step": "plan", "seconds": 0.1, "route": "vector"},
             {"step": "retrieve", "seconds": 2.0, "query": "q"},
             {"step": "grade", "seconds": 0.0, "grade": "ok"},
             {"step": "generate", "seconds": 10.0, "status": status}]
    return Answer(question="How does Self-RAG work?", text="Self-RAG uses reflection tokens [1].", status=status,
                  references=[{"n": 1}], verification={"citation_coverage": 1.0, "supported_ratio": 0.5},
                  sources=[chunk("a", 3715)], retrieval={"agent": {"plan": {"route": "vector"}, "trace": trace}},
                  llm={"model": "qwen2.5:3b", "prompt_tokens": 900, "answer_tokens": 40},
                  security={"role": "admin", "chunks_removed": []})


# ---------------------------------------------------------------- tracing
class FakeObservation:
    def __init__(self, log, kind, **kwargs):
        self.log, self.id = log, "trace-1"
        log.append((kind, kwargs))

    def span(self, **kwargs):
        return FakeObservation(self.log, "span", **kwargs)

    def generation(self, **kwargs):
        return FakeObservation(self.log, "generation", **kwargs)

    def score(self, **kwargs):
        self.log.append(("score", kwargs))


class FakeClient:
    def __init__(self):
        self.log = []

    def trace(self, **kwargs):
        return FakeObservation(self.log, "trace", **kwargs)

    def score(self, **kwargs):
        self.log.append(("client_score", kwargs))


def test_trace_has_steps_generation_and_scores():
    client = FakeClient()
    end = datetime(2026, 12, 18, 12, 0, 12, tzinfo=timezone.utc)
    trace_id = tracing.trace_answer(answer(), User("u1", "admin"), client=client, now=end)
    kinds = [(k, kw.get("name")) for k, kw in client.log]
    assert trace_id == "trace-1"
    assert kinds == [("trace", "ask"), ("span", "plan"), ("span", "retrieve"), ("span", "grade"),
                     ("generation", "generate"), ("span", "security"),
                     ("score", "citation_coverage"), ("score", "citation_supported")]
    trace_kw = client.log[0][1]
    assert trace_kw["user_id"] == "u1" and trace_kw["timestamp"] == datetime(2026, 12, 18, 11, 59, 59, 900000,
                                                                                tzinfo=timezone.utc)
    generation = client.log[4][1]
    assert generation["model"] == "qwen2.5:3b" and generation["usage_details"] == {"input": 900, "output": 40}
    assert client.log[2][1]["output"]["chunks"][0]["paper_id"] == 3715   # chunks on the retrieve span


def test_tracing_is_off_or_safe(monkeypatch):
    monkeypatch.setattr(tracing, "get_client", lambda: None)          # no keys -> tracing off
    assert tracing.trace_answer(answer(), User("u", "admin")) is None

    class Broken:
        def trace(self, **kwargs):
            raise RuntimeError("langfuse down")
    assert tracing.trace_answer(answer(), User("u", "admin"), client=Broken()) is None


def test_add_scores_skips_nan():
    client = FakeClient()
    tracing.add_scores("t1", {"faithfulness": 0.8, "answer_relevancy": float("nan"), "x": None}, client=client)
    assert [kw["name"] for _, kw in client.log] == ["faithfulness"]


# ---------------------------------------------------------------- answer evaluation
class FakeMetric:
    def __init__(self, value=None, fail=False):
        self.value, self.fail, self.calls = value, fail, []

    async def ascore(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise ValueError("bad JSON from the judge")
        return SimpleNamespace(value=self.value)


def test_strip_citations():
    assert answer_eval.strip_citations("A uses B [1][2]. C [3, 4] and D [5-6].") == "A uses B. C and D."


def test_evaluate_scores_and_skips_refusals():
    faith, relevancy = FakeMetric(0.75), FakeMetric(fail=True)
    metrics = {"faithfulness": faith, "answer_relevancy": relevancy}
    answers = iter([answer("ok"), answer("no_answer")])
    questions = [{"id": "m01", "type": "vector", "question": "How does Self-RAG work?", "relevant_paper_ids": [3715]},
                 {"id": "m02", "type": "vector", "question": "world cup?", "relevant_paper_ids": [1]}]
    seen = []
    rows = answer_eval.evaluate(questions, lambda q: next(answers), metrics, max_chars=100,
                                on_result=lambda a, row: seen.append(row["id"]))
    assert rows[0]["faithfulness"] == 0.75 and math.isnan(rows[0]["answer_relevancy"])
    assert faith.calls[0]["response"] == "Self-RAG uses reflection tokens."     # citations stripped
    assert rows[0]["source_hit"] == 1.0 and rows[1]["source_hit"] == 0.0
    assert math.isnan(rows[1]["faithfulness"]) and len(faith.calls) == 1         # refusal not judged
    assert seen == ["m01", "m02"]
    summary = answer_eval.summarize(rows, ["faithfulness", "answer_relevancy"])
    assert summary["faithfulness"] == 0.75 and summary["faithfulness_valid"] == "1/2"
    assert summary["answer_relevancy"] is None and summary["statuses"] == {"ok": 1, "no_answer": 1}