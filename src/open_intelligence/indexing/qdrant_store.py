"""Qdrant collection for the paper chunks."""
import os

from qdrant_client import QdrantClient, models


def get_client() -> QdrantClient:
    url = os.getenv("QDRANT_URL", "http://localhost:6333")
    try:
        return QdrantClient(url=url, check_compatibility=False)
    except TypeError:  # older qdrant-client (e.g. inside the Airflow image)
        return QdrantClient(url=url)


def ensure_collection(client: QdrantClient, name: str, dim: int) -> None:
    if client.collection_exists(name):
        size = client.get_collection(name).config.params.vectors.size
        if size != dim:
            raise RuntimeError(
                f"collection '{name}' has vector size {size} but the model gives {dim}. "
                "Run scripts/reset_index.py after changing the embedding model."
            )
        return
    client.create_collection(
        collection_name=name,
        vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
    )
    # indexes on the fields we filter by (security filter on access_level, paper, year, section)
    for field, schema in [
        ("paper_id", models.PayloadSchemaType.INTEGER),
        ("access_level", models.PayloadSchemaType.KEYWORD),
        ("year", models.PayloadSchemaType.INTEGER),
        ("section", models.PayloadSchemaType.KEYWORD),
    ]:
        client.create_payload_index(name, field_name=field, field_schema=schema)


def delete_paper(client: QdrantClient, name: str, paper_id: int) -> None:
    client.delete(
        collection_name=name,
        points_selector=models.FilterSelector(filter=models.Filter(must=[
            models.FieldCondition(key="paper_id", match=models.MatchValue(value=paper_id))
        ])),
    )


def upsert_points(client: QdrantClient, name: str, ids: list, vectors: list, payloads: list) -> None:
    client.upsert(
        collection_name=name,
        points=models.Batch(ids=ids, vectors=vectors, payloads=payloads),
    )


def build_filter(access_levels: list | None = None, year_from: int | None = None,
                 year_to: int | None = None, sections: list | None = None,
                 paper_ids: list | None = None) -> models.Filter | None:
    """Qdrant filter from optional conditions. None means: no filter."""
    must = []
    if access_levels:
        must.append(models.FieldCondition(key="access_level", match=models.MatchAny(any=list(access_levels))))
    if year_from is not None or year_to is not None:
        must.append(models.FieldCondition(key="year", range=models.Range(gte=year_from, lte=year_to)))
    if sections:
        must.append(models.FieldCondition(key="section", match=models.MatchAny(any=list(sections))))
    if paper_ids:
        must.append(models.FieldCondition(key="paper_id", match=models.MatchAny(any=[int(p) for p in paper_ids])))
    return models.Filter(must=must) if must else None


def search(client: QdrantClient, name: str, vector: list, k: int = 5, access_levels: list | None = None,
           year_from: int | None = None, year_to: int | None = None, sections: list | None = None,
           paper_ids: list | None = None):
    """Nearest chunks to the vector, with optional filters. Returns Qdrant points (id, score, payload)."""
    query_filter = build_filter(access_levels, year_from, year_to, sections, paper_ids)
    return client.query_points(
        collection_name=name, query=vector, limit=k, query_filter=query_filter, with_payload=True
    ).points



def search_per_paper(client: QdrantClient, name: str, vector: list, paper_ids: list, per_paper: int = 2,
                     access_levels: list | None = None) -> dict[int, list]:
    """Best chunks for each of the given papers (one Qdrant call, grouped by paper_id).
    Returns {paper_id: [points]}; a paper with no chunks is missing from the result."""
    if not paper_ids:
        return {}
    result = client.query_points_groups(
        collection_name=name, query=vector, group_by="paper_id", limit=len(paper_ids),
        group_size=per_paper, with_payload=True,
        query_filter=build_filter(access_levels=access_levels, paper_ids=paper_ids),
    )
    return {int(group.id): group.hits for group in result.groups}