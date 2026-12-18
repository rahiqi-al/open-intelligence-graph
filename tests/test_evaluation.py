"""Evaluation code tests: metrics, test-set helpers and the evaluation loop with fake systems."""
import math

from open_intelligence.evaluation import dataset, metrics, retrieval_eval
from open_intelligence.retrieval.hybrid import HybridResult
from open_intelligence.retrieval.models import RetrievedChunk


def test_metrics_by_hand():
    ranked, relevant = [7, 3, 9, 1], {3, 1}
    assert metrics.recall_at_k(ranked, relevant, 2) == 0.5
    assert metrics.recall_at_k(ranked, relevant, 4) == 1.0
    assert metrics.hit_at_k(ranked, relevant, 1) == 0.0 and metrics.hit_at_k(ranked, relevant, 2) == 1.0
    assert metrics.reciprocal_rank(ranked, relevant) == 0.5
    expected = (1 / math.log2(3) + 1 / math.log2(5)) / (1 / math.log2(2) + 1 / math.log2(3))
    assert abs(metrics.ndcg_at_k(ranked, relevant, 4) - expected) < 1e-9
    assert metrics.ndcg_at_k([3, 1], relevant, 2) == 1.0
    assert metrics.reciprocal_rank([5, 6], {1}) == 0.0


def test_unique_papers_keeps_first_rank():
    chunks = [RetrievedChunk(chunk_id=str(i), paper_id=p, text="", score=0) for i, p in enumerate([4, 4, 2, 4, 9])]
    assert metrics.unique_papers(chunks) == [4, 2, 9]


def test_question_helpers():
    assert dataset.leaks_title("How does self-reflective retrieval critique generations?",
                               "Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection") is False
    assert dataset.leaks_title("What is learning to retrieve generate and critique through self reflection?",
                               "Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection") is True
    assert dataset.clean_question('Question: "How do models forget"') == "How do models forget?"


def test_generate_rejects_title_copies():
    class Conn:
        def execute(self, sql):
            return type("R", (), {"fetchall": lambda s: [(1, "Graph Neural Networks for Recommendation", "a" * 500),
                                                         (2, "Dense Passage Retrieval", "b" * 500)]})()
    replies = {"a": "What are graph neural networks for recommendation?",
               "b": "Can learned vector representations beat keyword search for open questions?"}

    def chat(messages, cfg):
        return {"text": replies[messages[0]["content"].strip()[-1]]}
    questions = dataset.generate(5, seed=1, chat=chat, conn=Conn())
    assert [q["relevant_paper_ids"] for q in questions] == [[2]]


def test_evaluate_loop_with_fake_systems():
    def chunk(p):
        return RetrievedChunk(chunk_id=f"c{p}", paper_id=p, text="", score=0)

    def search(question, k, access_levels, cfg, use_graph, use_rerank):
        order = [1, 2, 3] if use_rerank else [3, 2, 1]
        return HybridResult(question=question, chunks=[chunk(p) for p in order])

    questions = [{"id": "q1", "type": "vector", "question": "x", "relevant_paper_ids": [1]}]
    report = retrieval_eval.evaluate(questions, ["vector", "vector+rerank"], cfg={}, levels=["public"],
                                     k_values=(1, 3), search=search)
    assert report["summary"]["vector"]["mrr"] == round(1 / 3, 4)
    assert report["summary"]["vector+rerank"]["mrr"] == 1.0
    assert report["summary"]["vector+rerank"]["recall@1"] == 1.0
    assert "vector" in report["by_type"]["vector"]
    assert "| vector+rerank |" in retrieval_eval.table(report["summary"])