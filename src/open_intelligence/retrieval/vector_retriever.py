"""Vector retrieval: question -> embedding -> Qdrant search (with filters) -> best, varied chunks.

Steps:
1. embed the question (BGE, with the query prefix)
2. fetch more candidates than needed from Qdrant, with the security filter on access_level
3. drop weak matches (min_score) and keep at most N chunks per paper
4. add paper details (title, year, DOI) from Postgres in one query
"""
from psycopg.rows import dict_row

from open_intelligence import settings
from open_intelligence.database import postgres
from open_intelligence.indexing import embedder, qdrant_store
from open_intelligence.retrieval.models import RetrievedChunk


def get_config() -> dict:
    config = settings.load_config()
    return {"indexing": config["indexing"], "retrieval": config["retrieval"]}


def to_chunk(point) -> RetrievedChunk:
    """A Qdrant point -> RetrievedChunk (only the payload fields we know about)."""
    p = point.payload or {}
    return RetrievedChunk(
        chunk_id=str(point.id), paper_id=int(p["paper_id"]), text=p.get("text", ""),
        score=float(point.score), source="vector", section=p.get("section"),
        page_start=p.get("page_start"), page_end=p.get("page_end"),
        access_level=p.get("access_level"), year=p.get("year"), title=p.get("title"),
    )


def diversify(chunks: list[RetrievedChunk], k: int, max_per_paper: int, min_score: float) -> list[RetrievedChunk]:
    """Keep the best chunks, at most max_per_paper per paper, none below min_score. Sets rank."""
    kept, per_paper = [], {}
    for chunk in sorted(chunks, key=lambda c: c.score, reverse=True):
        if chunk.score < min_score:
            break  # sorted: everything after is weaker
        if per_paper.get(chunk.paper_id, 0) >= max_per_paper:
            continue
        per_paper[chunk.paper_id] = per_paper.get(chunk.paper_id, 0) + 1
        kept.append(chunk)
        if len(kept) == k:
            break
    for rank, chunk in enumerate(kept, start=1):
        chunk.rank = rank
    return kept


def attach_papers(chunks: list[RetrievedChunk], conn) -> None:
    """Fill title, year and DOI from the papers table (one query for all chunks)."""
    ids = sorted({c.paper_id for c in chunks})
    if not ids:
        return
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM papers WHERE paper_id = ANY(%s)", (ids,)).fetchall()
    papers = {row["paper_id"]: row for row in rows}
    for chunk in chunks:
        paper = papers.get(chunk.paper_id)
        if not paper:
            continue
        chunk.title = paper.get("title") or chunk.title
        chunk.year = paper.get("publication_year") or paper.get("year") or chunk.year
        chunk.doi = paper.get("doi")


def retrieve(question: str, k: int | None = None, access_levels: list | None = None,
             year_from: int | None = None, year_to: int | None = None, sections: list | None = None,
             paper_ids: list | None = None, client=None, conn=None, cfg: dict | None = None,
             vector: list | None = None) -> list[RetrievedChunk]:
    """The top chunks for a question. access_levels=None uses the safe default from settings (public).
    vector: the question embedding, if the caller already has it (hybrid search embeds once)."""
    cfg = cfg or get_config()
    rcfg, icfg = cfg["retrieval"], cfg["indexing"]
    k = k or rcfg["vector_top_k"]
    access_levels = access_levels or rcfg["default_access_levels"]
    if not question.strip():
        return []

    vector = vector or embedder.embed_query(question, icfg)
    client = client or qdrant_store.get_client()
    points = qdrant_store.search(
        client, icfg["collection"], vector, k=max(k, rcfg["vector_candidates"]),
        access_levels=access_levels, year_from=year_from, year_to=year_to,
        sections=sections, paper_ids=paper_ids,
    )
    chunks = diversify([to_chunk(p) for p in points], k, rcfg["max_chunks_per_paper"], rcfg["min_score"])

    if conn is not None:
        attach_papers(chunks, conn)
    else:
        with postgres.connect() as own_conn:
            attach_papers(chunks, own_conn)
    return chunks