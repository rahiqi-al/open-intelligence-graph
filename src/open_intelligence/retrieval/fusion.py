"""Merge ranked lists (vector + graph) with Reciprocal Rank Fusion, then rerank with a cross-encoder.

RRF: each list gives a chunk 1 / (rrf_k + rank). Only ranks matter, so scores from different
retrievers (cosine similarity vs graph score) never need to be compared.
"""
import math
from copy import deepcopy
from functools import lru_cache

from open_intelligence.retrieval.models import RetrievedChunk


def rrf(lists: dict[str, list[RetrievedChunk]], rrf_k: int = 60,
        weights: dict[str, float] | None = None) -> list[RetrievedChunk]:
    """lists: {'vector': [...], 'graph': [...]} each ranked best first. Returns one list, deduplicated.
    weights: optional trust per list (default 1.0), e.g. {'graph': 2.0} for relationship questions."""
    weights = weights or {}
    merged: dict[str, RetrievedChunk] = {}
    scores: dict[str, float] = {}
    for name, chunks in lists.items():
        for rank, chunk in enumerate(chunks, start=1):
            scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + weights.get(name, 1.0) / (rrf_k + rank)
            if chunk.chunk_id not in merged:
                merged[chunk.chunk_id] = deepcopy(chunk)
                merged[chunk.chunk_id].extra = dict(chunk.extra)
            kept = merged[chunk.chunk_id]
            kept.extra[f"{name}_rank"] = rank
            if kept.source != name:
                kept.source = "both"
            for key, value in chunk.extra.items():  # keep graph reasons when the vector copy came first
                kept.extra.setdefault(key, value)
            kept.title = kept.title or chunk.title
            kept.year = kept.year or chunk.year
            kept.doi = kept.doi or chunk.doi
    fused = sorted(merged.values(), key=lambda c: (-scores[c.chunk_id], c.chunk_id))
    for rank, chunk in enumerate(fused, start=1):
        chunk.score = round(scores[chunk.chunk_id], 6)
        chunk.rank = rank
    return fused


@lru_cache(maxsize=1)
def _cross_encoder(name: str, max_length: int):
    from sentence_transformers import CrossEncoder  # loaded only when reranking is used
    return CrossEncoder(name, max_length=max_length)


def rerank_text(chunk: RetrievedChunk) -> str:
    return f"{chunk.title or ''}\n{chunk.section or ''}\n{chunk.text}"


def rerank(question: str, chunks: list[RetrievedChunk], top_k: int, cfg: dict, model=None) -> list[RetrievedChunk]:
    """Score each (question, chunk) pair with a cross-encoder and keep the best top_k.
    Sorting uses the raw cross-encoder logit (sigmoid values saturate near 1.0 and would tie).
    extra keeps fused_rank and rerank_logit; score becomes a 0-1 relevance."""
    if not chunks:
        return []
    model = model or _cross_encoder(cfg["reranker_model"], cfg["reranker_max_length"])
    raw = model.predict([(question, rerank_text(c)) for c in chunks], batch_size=16, show_progress_bar=False)
    logits = {c.chunk_id: float(x) for c, x in zip(chunks, raw)}
    for chunk in chunks:
        chunk.extra["fused_rank"] = chunk.rank
        chunk.extra["rerank_logit"] = round(logits[chunk.chunk_id], 3)
        chunk.score = 1.0 / (1.0 + math.exp(-logits[chunk.chunk_id]))
    kept = sorted(chunks, key=lambda c: -logits[c.chunk_id])[:top_k]
    for rank, chunk in enumerate(kept, start=1):
        chunk.rank = rank
    return kept