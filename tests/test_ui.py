"""Streamlit UI smoke tests with AppTest: every page renders; the Ask page shows an answer (fake pipeline)."""
from pathlib import Path

import pytest

from open_intelligence.generation.answer import Answer
from open_intelligence.retrieval.models import RetrievedChunk

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py")


@pytest.fixture(autouse=True)
def no_models_no_tracing(monkeypatch):
    from open_intelligence.indexing import embedder
    from open_intelligence.observability import tracing
    from open_intelligence.retrieval import fusion
    monkeypatch.setattr(embedder, "_model", lambda *a: None)
    monkeypatch.setattr(fusion, "_cross_encoder", lambda *a: None)
    monkeypatch.setattr(tracing, "get_client", lambda: None)


def fake_answer(question, user, **kwargs):
    chunk = RetrievedChunk(chunk_id="c1", paper_id=3715, text="Self-RAG uses reflection tokens.", score=0.9,
                           title="Self-RAG", year=2023, section="Method", source="both", access_level="public",
                           extra={"rerank_logit": 5.2, "graph_reasons": ["proposes Self-RAG"]})
    trace = [{"step": "plan", "seconds": 0.1, "route": "vector"}, {"step": "generate", "seconds": 9.0}]
    return Answer(question=question, text="Self-RAG uses reflection tokens [1].", status="ok",
                  references=[{"n": 1, "citation": "Self-RAG (2023), Method", "paper_id": 3715, "doi": None,
                               "source": "both", "chunk_id": "c1"}],
                  verification={"citation_coverage": 1.0, "supported_ratio": 1.0, "invalid_citations": [],
                                "problems": []},
                  sources=[chunk], timings={"total": 9.1},
                  retrieval={"entities": ["Self-RAG"], "agent": {"plan": {"route": "vector", "reason": "explanation",
                                                                          "sub_questions": []},
                                                                 "attempts": 0, "final_query": question, "trace": trace}},
                  security={"role": user.role, "question_scan": {"score": 0.0, "matches": []},
                            "access_levels": ["public"], "chunks_removed": [], "output": {"blocked": False}})


def test_ask_page_renders_and_answers(monkeypatch):
    from open_intelligence.security import secure_answer
    seen = {}

    def ask(question, user, **kwargs):
        seen.update(user=user, kwargs=kwargs)
        return fake_answer(question, user, **kwargs)
    monkeypatch.setattr(secure_answer, "ask", ask)

    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "Ask the papers"
    at.selectbox(key="role").select("researcher").run()
    at.chat_input[0].set_value("How does Self-RAG decide when to retrieve?").run()
    assert not at.exception
    assert seen["user"].role == "researcher" and seen["kwargs"]["answer_fn"] is not None
    assert any("reflection tokens" in m.value for m in at.markdown)
    assert any("Self-RAG (2023), Method" in e.label for e in at.expander)


def test_other_pages_render_without_services():
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.switch_page("views/evaluation.py").run()
    assert not at.exception and at.title[0].value == "Evaluation"
    at.switch_page("views/explore.py").run()
    assert not at.exception and at.title[0].value == "Explore papers"