"""Vector retrieval tests: no Qdrant, no Postgres, no model needed."""
from types import SimpleNamespace

from open_intelligence.indexing import qdrant_store
from open_intelligence.retrieval import vector_retriever
from open_intelligence.retrieval.models import RetrievedChunk

CFG = {
    "indexing": {"collection": "chunks", "query_prefix": "q: "},
    "retrieval": {"vector_top_k": 3, "vector_candidates": 10, "max_chunks_per_paper": 2,
                  "min_score": 0.5, "default_access_levels": ["public"]},
}


def chunk(paper_id, score, cid=None):
    return RetrievedChunk(chunk_id=cid or f"{paper_id}-{score}", paper_id=paper_id, text="t", score=score)


def point(paper_id, score, **payload):
    return SimpleNamespace(id=f"{paper_id}-{score}", score=score,
                           payload={"paper_id": paper_id, "text": "some text", "section": "Method",
                                    "page_start": 2, "page_end": 3, "access_level": "public",
                                    "year": 2024, **payload})


class FakeConn:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def cursor(self, row_factory=None):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                conn.calls += 1
                self.ids = params[0]
                return self

            def fetchall(self):
                return [r for r in conn.rows if r["paper_id"] in self.ids]
        return Cur()


def test_diversify_caps_per_paper_and_ranks():
    chunks = [chunk(1, 0.9), chunk(1, 0.85), chunk(1, 0.8), chunk(2, 0.7), chunk(3, 0.6)]
    kept = vector_retriever.diversify(chunks, k=4, max_per_paper=2, min_score=0.5)
    assert [(c.paper_id, c.score) for c in kept] == [(1, 0.9), (1, 0.85), (2, 0.7), (3, 0.6)]
    assert [c.rank for c in kept] == [1, 2, 3, 4]


def test_diversify_drops_weak_and_stops_at_k():
    chunks = [chunk(1, 0.9), chunk(2, 0.4), chunk(3, 0.8), chunk(4, 0.7)]
    kept = vector_retriever.diversify(chunks, k=2, max_per_paper=2, min_score=0.5)
    assert [c.paper_id for c in kept] == [1, 3]
    assert vector_retriever.diversify([chunk(1, 0.3)], k=5, max_per_paper=2, min_score=0.5) == []


def test_build_filter():
    assert qdrant_store.build_filter() is None
    f = qdrant_store.build_filter(access_levels=["public"], year_from=2022, sections=["Method"], paper_ids=["7"])
    keys = [c.key for c in f.must]
    assert keys == ["access_level", "year", "section", "paper_id"]
    assert f.must[1].range.gte == 2022 and f.must[1].range.lte is None
    assert f.must[3].match.any == [7]


def test_retrieve_end_to_end_with_fakes(monkeypatch):
    seen = {}
    monkeypatch.setattr(vector_retriever.embedder, "embed_query", lambda q, cfg: [0.1, 0.2])

    def fake_search(client, name, vector, k, **filters):
        seen.update(filters, k=k, name=name)
        return [point(1, 0.9), point(1, 0.88), point(1, 0.87), point(2, 0.6), point(3, 0.3)]
    monkeypatch.setattr(vector_retriever.qdrant_store, "search", fake_search)

    conn = FakeConn([{"paper_id": 1, "title": "Self-RAG", "publication_year": 2023, "doi": "10.1/x"}])
    chunks = vector_retriever.retrieve("what is self-rag", client=object(), conn=conn, cfg=CFG)

    assert seen["access_levels"] == ["public"]      # safe default applied
    assert seen["k"] == 10 and seen["name"] == "chunks"
    assert [c.paper_id for c in chunks] == [1, 1, 2]  # cap 2 per paper, 0.3 dropped
    assert chunks[0].title == "Self-RAG" and chunks[0].year == 2023 and chunks[0].doi == "10.1/x"
    assert chunks[2].title is None                     # paper 2 missing in Postgres: still returned
    assert conn.calls == 1                             # one query for all papers
    assert chunks[0].citation() == "Self-RAG (2023), Method, pp. 2-3"


def test_empty_question_returns_nothing():
    assert vector_retriever.retrieve("   ", client=object(), conn=FakeConn([]), cfg=CFG) == []