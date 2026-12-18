"""Retrieval metrics at paper level (binary relevance: a paper answers the question or not).

ranked:   paper ids in the order the system returned them (duplicates already removed)
relevant: the set of paper ids that answer the question
"""
import math


def unique_papers(chunks) -> list[int]:
    """Chunks -> paper ids in first-seen order (a paper counts once, at its best rank)."""
    seen, ranked = set(), []
    for c in chunks:
        if c.paper_id not in seen:
            seen.add(c.paper_id)
            ranked.append(c.paper_id)
    return ranked


def recall_at_k(ranked: list, relevant: set, k: int) -> float:
    """Share of the relevant papers found in the top k."""
    return len(set(ranked[:k]) & relevant) / len(relevant) if relevant else 0.0


def hit_at_k(ranked: list, relevant: set, k: int) -> float:
    """1 if at least one relevant paper is in the top k."""
    return 1.0 if set(ranked[:k]) & relevant else 0.0


def reciprocal_rank(ranked: list, relevant: set) -> float:
    """1 / rank of the first relevant paper (0 if none). Averaged over questions = MRR."""
    for i, paper in enumerate(ranked, start=1):
        if paper in relevant:
            return 1.0 / i
    return 0.0


def ndcg_at_k(ranked: list, relevant: set, k: int) -> float:
    """Rewards relevant papers near the top; 1.0 = all relevant papers ranked first."""
    dcg = sum(1.0 / math.log2(i + 2) for i, p in enumerate(ranked[:k]) if p in relevant)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(relevant), k)))
    return dcg / ideal if ideal else 0.0


def score(ranked: list, relevant: set, k_values=(5, 10)) -> dict:
    result = {"mrr": reciprocal_rank(ranked, relevant)}
    for k in k_values:
        result[f"recall@{k}"] = recall_at_k(ranked, relevant, k)
        result[f"hit@{k}"] = hit_at_k(ranked, relevant, k)
        result[f"ndcg@{k}"] = ndcg_at_k(ranked, relevant, k)
    return result


def average(rows: list[dict]) -> dict:
    if not rows:
        return {}
    return {key: round(sum(r[key] for r in rows) / len(rows), 4) for key in rows[0]}