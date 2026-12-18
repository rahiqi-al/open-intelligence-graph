"""Hybrid retrieval = vector RAG + GraphRAG, run in parallel, fused (RRF) and reranked.

question -> embed once -> [vector retriever | graph retriever] in parallel -> RRF -> cross-encoder -> top k
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from open_intelligence.indexing import embedder
from open_intelligence.retrieval import fusion, graph_retriever, vector_retriever

logger = logging.getLogger(__name__)


@dataclass
class HybridResult:
    question: str
    chunks: list = field(default_factory=list)          # final, best first
    entities: list = field(default_factory=list)        # entities found in the question
    counts: dict = field(default_factory=dict)          # vector, graph, both, fused, final
    timings: dict = field(default_factory=dict)         # seconds per step
    errors: dict = field(default_factory=dict)          # a retriever that failed (the other still answers)


def search(question: str, k: int | None = None, access_levels: list | None = None, use_graph: bool = True,
           use_rerank: bool = True, year_from: int | None = None, year_to: int | None = None,
           sections: list | None = None, cfg: dict | None = None,
           weights: dict | None = None) -> HybridResult:
    """weights: RRF weight per retriever, e.g. {'graph': 2.0} (the agent uses it for graph questions)."""
    cfg = cfg or vector_retriever.get_config()
    rcfg = cfg["retrieval"]
    k = k or rcfg["rerank_top_k"]
    levels = access_levels or rcfg["default_access_levels"]
    result = HybridResult(question=question)
    if not question.strip():
        return result

    started = t0 = time.time()
    vector = embedder.embed_query(question, cfg["indexing"])
    result.timings["embed"] = round(time.time() - t0, 3)

    def run_vector():
        start = time.time()
        chunks = vector_retriever.retrieve(question, access_levels=levels, year_from=year_from,
                                           year_to=year_to, sections=sections, cfg=cfg, vector=vector)
        result.timings["vector"] = round(time.time() - start, 3)
        return chunks

    def run_graph():
        start = time.time()
        found = graph_retriever.retrieve(question, vector, levels, cfg)
        result.timings["graph"] = round(time.time() - start, 3)
        return found

    vector_chunks, graph = [], graph_retriever.GraphRetrieval()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {"vector": pool.submit(run_vector)}
        if use_graph:
            futures["graph"] = pool.submit(run_graph)
        for name, future in futures.items():
            try:
                if name == "vector":
                    vector_chunks = future.result()
                else:
                    graph = future.result()
            except Exception as e:  # one retriever down must not kill the answer
                logger.exception("%s retrieval failed", name)
                result.errors[name] = repr(e)

    graph_chunks = graph.chunks
    if year_from or year_to or sections:  # the graph walk has no year/section filter: apply it here
        graph_chunks = [c for c in graph_chunks
                        if (not year_from or (c.year or 0) >= year_from)
                        and (not year_to or (c.year or 9999) <= year_to)
                        and (not sections or c.section in sections)]
    result.entities = graph.entities

    t0 = time.time()
    fused = fusion.rrf({"vector": vector_chunks, "graph": graph_chunks}, rrf_k=rcfg["rrf_k"], weights=weights)
    candidates = fused[: rcfg["rerank_candidates"]]
    result.timings["fuse"] = round(time.time() - t0, 3)

    if use_rerank:
        t0 = time.time()
        result.chunks = fusion.rerank(question, candidates, k, rcfg)
        result.timings["rerank"] = round(time.time() - t0, 3)
    else:
        result.chunks = candidates[:k]

    result.counts = {
        "vector": len(vector_chunks), "graph": len(graph_chunks),
        "both": sum(1 for c in fused if c.source == "both"), "fused": len(fused),
        "final": len(result.chunks), "graph_papers": len(graph.papers),
        "graph_papers_without_chunks": graph.papers_without_chunks,
    }
    result.timings["total"] = round(time.time() - started, 3)  # vector and graph overlap (parallel)
    return result