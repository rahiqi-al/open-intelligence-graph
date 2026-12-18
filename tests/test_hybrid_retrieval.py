"""Graph retrieval, fusion and rerank tests: no Neo4j, Qdrant, Postgres or model needed."""
from types import SimpleNamespace

from open_intelligence.retrieval import fusion, graph_retriever, hybrid
from open_intelligence.retrieval.graph_retriever import EntityIndex, EntityMatch, PaperHit
from open_intelligence.retrieval.models import RetrievedChunk

ENTITIES = [
    {"key": "selfrag", "name": "Self-RAG", "aliases": ["SELF-RAG"], "n_papers": 3},
    {"key": "retrievalaugmentedgeneration", "name": "Retrieval-Augmented Generation",
     "aliases": ["RAG"], "n_papers": 60},
    {"key": "hotpotqa", "name": "HotpotQA", "aliases": [], "n_papers": 8},
    {"key": "gpt4", "name": "GPT-4", "aliases": [], "n_papers": 20},
    {"key": "gpt4o", "name": "GPT-4o", "aliases": [], "n_papers": 5},
]


def chunk(cid, paper_id=1, source="vector", **extra):
    return RetrievedChunk(chunk_id=cid, paper_id=paper_id, text=f"text {cid}", score=0.5, source=source,
                          extra=extra)


# ---------------------------------------------------------------- entity linking
def test_link_spellings_aliases_and_longest_match():
    index = EntityIndex(ENTITIES)
    found = {m.key: m.text for m in index.link("How does self rag improve Retrieval Augmented Generation on HotpotQA?")}
    assert found == {"selfrag": "self rag", "retrievalaugmentedgeneration": "Retrieval Augmented Generation",
                     "hotpotqa": "HotpotQA"}
    assert [m.key for m in index.link("Is RAG better than fine-tuning?")] == ["retrievalaugmentedgeneration"]


def test_link_keeps_versions_apart_and_ignores_question_words():
    index = EntityIndex(ENTITIES)
    assert [m.key for m in index.link("compare GPT-4o")] == ["gpt4o"]
    assert [m.key for m in index.link("what is the best model for this task?")] == []


# ---------------------------------------------------------------- graph scoring
def test_score_papers_ranks_proposer_first_and_explains():
    matches = [EntityMatch("selfrag", "Self-RAG", "self-rag", 3)]
    direct = [
        {"key": "selfrag", "entity": "Self-RAG", "paper_id": 10, "title": "Self-RAG", "year": 2023,
         "doi": None, "rel": "PROPOSES"},
        {"key": "selfrag", "entity": "Self-RAG", "paper_id": 11, "title": "Uses it", "year": 2024,
         "doi": None, "rel": "USES"},
    ]
    neighbors = [{"key": "selfrag", "entity": "Self-RAG", "rel": "OUTPERFORMS", "outgoing": False,
                  "neighbor_key": "crag", "neighbor": "CRAG", "n_papers": 2, "paper_ids": [12, 99]}]
    evidence = [{"paper_id": 12, "title": "CRAG", "year": 2024, "doi": None}]  # 99 is not visible
    proposers = [{"neighbor_key": "crag", "paper_id": 12, "title": "CRAG", "year": 2024, "doi": None}]
    citing = [{"seed": 10, "paper_id": 13, "title": "Cites", "year": 2025, "doi": None}]

    top = graph_retriever.score_papers(matches, direct, neighbors, evidence, proposers, citing).top(10)
    assert [p.paper_id for p in top] == [10, 12, 11, 13]
    assert 99 not in [p.paper_id for p in top]  # access filter is respected
    assert top[0].reasons == ["proposes Self-RAG"]
    assert top[1].reasons[0] == "states: CRAG OUTPERFORMS Self-RAG"
    assert top[3].reasons == ["cites the paper that proposes Self-RAG"]


def test_rare_entities_weigh_more():
    assert graph_retriever.entity_weight(1) > graph_retriever.entity_weight(60)


def test_papers_to_chunks_order_and_missing():
    papers = [PaperHit(1, title="A", score=2.0, reasons=["proposes X"]), PaperHit(2, score=1.0),
              PaperHit(3, score=0.5)]
    hit = lambda cid, pid: SimpleNamespace(id=cid, score=0.8, payload={"paper_id": pid, "text": "t"})
    groups = {1: [hit("a", 1), hit("b", 1)], 3: [hit("c", 3)]}
    chunks, missing = graph_retriever.papers_to_chunks(papers, groups, k=10)
    assert [c.chunk_id for c in chunks] == ["a", "b", "c"] and missing == 1
    assert chunks[0].source == "graph" and chunks[0].extra["graph_reasons"] == ["proposes X"]
    assert [c.rank for c in chunks] == [1, 2, 3]


# ---------------------------------------------------------------- fusion and rerank
def test_rrf_rewards_agreement_and_dedupes():
    vector = [chunk("a"), chunk("b"), chunk("c")]
    graph = [chunk("c", source="graph", graph_reasons=["proposes X"]), chunk("d", source="graph")]
    fused = fusion.rrf({"vector": vector, "graph": graph}, rrf_k=60)
    assert [c.chunk_id for c in fused][0] == "c"            # found by both -> first
    assert len(fused) == 4                                   # deduplicated
    c = fused[0]
    assert c.source == "both" and c.extra["vector_rank"] == 3 and c.extra["graph_rank"] == 1
    assert c.extra["graph_reasons"] == ["proposes X"]
    assert vector[2].source == "vector"                      # inputs are not modified


class FakeCrossEncoder:
    def predict(self, pairs, **kwargs):
        return [5.0 if "good" in text else -5.0 for _q, text in pairs]


def test_rerank_reorders_and_keeps_top_k():
    chunks = [chunk("x"), chunk("y"), chunk("z")]
    chunks[2].text = "a good answer"
    for rank, c in enumerate(chunks, start=1):
        c.rank = rank
    kept = fusion.rerank("q", chunks, top_k=2, cfg={}, model=FakeCrossEncoder())
    assert [c.chunk_id for c in kept] == ["z", "x"]
    assert kept[0].extra["fused_rank"] == 3 and kept[0].score > 0.99 and kept[0].rank == 1


# ---------------------------------------------------------------- hybrid
CFG = {"indexing": {"query_prefix": ""},
       "retrieval": {"rerank_top_k": 2, "default_access_levels": ["public"], "rrf_k": 60,
                     "rerank_candidates": 10}}


def test_hybrid_survives_graph_failure(monkeypatch):
    monkeypatch.setattr(hybrid.embedder, "embed_query", lambda q, cfg: [0.1])
    monkeypatch.setattr(hybrid.vector_retriever, "retrieve", lambda *a, **k: [chunk("a"), chunk("b")])

    def broken(*a, **k):
        raise RuntimeError("neo4j down")
    monkeypatch.setattr(hybrid.graph_retriever, "retrieve", broken)

    result = hybrid.search("question", cfg=CFG, use_rerank=False)
    assert [c.chunk_id for c in result.chunks] == ["a", "b"]
    assert "graph" in result.errors and result.counts["vector"] == 2


def test_hybrid_fuses_and_filters_graph_by_year(monkeypatch):
    seen = {}
    monkeypatch.setattr(hybrid.embedder, "embed_query", lambda q, cfg: [0.1])

    def fake_vector(question, **kwargs):
        seen.update(kwargs)
        return [chunk("a"), chunk("b")]
    monkeypatch.setattr(hybrid.vector_retriever, "retrieve", fake_vector)
    old = chunk("old", source="graph")
    old.year = 2019
    new = chunk("b", source="graph")
    new.year = 2024
    monkeypatch.setattr(hybrid.graph_retriever, "retrieve",
                        lambda *a, **k: graph_retriever.GraphRetrieval(chunks=[old, new]))

    result = hybrid.search("question", cfg=CFG, use_rerank=False, year_from=2022, access_levels=["internal"])
    assert seen["access_levels"] == ["internal"] and seen["vector"] == [0.1]  # embedded once, passed on
    assert [c.chunk_id for c in result.chunks] == ["b", "a"]   # b found by both -> first
    assert result.counts["graph"] == 1                          # 2019 chunk filtered out