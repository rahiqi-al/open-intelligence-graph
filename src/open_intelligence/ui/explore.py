"""Data for the Explore page: find papers, show their metadata, processing status and graph links.

Every query is filtered by the user's access levels (the same RBAC as question answering).
"""
from psycopg.rows import dict_row

from open_intelligence.database import postgres
from open_intelligence.graph import neo4j_store

SEARCH_SQL = """
SELECT paper_id, title, publication_year AS year, cited_by_count, coalesce(embed_level, '-') AS indexed,
       coalesce(access_level, 'public') AS access_level
FROM papers
WHERE coalesce(access_level, 'public') = ANY(%(levels)s)
  AND (title ILIKE %(pattern)s OR abstract ILIKE %(pattern)s)
ORDER BY (title ILIKE %(pattern)s) DESC, cited_by_count DESC NULLS LAST
LIMIT %(limit)s
"""

PAPER_SQL = """
SELECT p.paper_id, p.title, p.abstract, p.publication_year AS year, p.doi, p.arxiv_id, p.openalex_id,
       p.cited_by_count, p.source, coalesce(p.access_level, 'public') AS access_level,
       p.pdf_status, p.pdf_key, p.text_status, p.page_count, p.embed_level, p.chunk_count, p.embedded_at,
       e.status AS extraction_status, e.n_entities, e.n_relations, e.model AS extraction_model
FROM papers p LEFT JOIN paper_extractions e ON e.paper_id = p.paper_id
WHERE p.paper_id = %(paper_id)s AND coalesce(p.access_level, 'public') = ANY(%(levels)s)
"""

AUTHORS_SQL = """
SELECT a.display_name AS name FROM paper_authors pa JOIN authors a ON a.author_id = pa.author_id
WHERE pa.paper_id = %(paper_id)s ORDER BY pa.author_position NULLS LAST LIMIT 30
"""

ENTITIES_CYPHER = """
MATCH (p:Paper {paper_id: $paper_id})-[r:PROPOSES|USES|COMPARED_WITH]->(e:Entity)
WHERE p.access_level IN $levels
RETURN type(r) AS relation, e.name AS entity, e.type AS type, e.n_papers AS papers
ORDER BY CASE type(r) WHEN 'PROPOSES' THEN 0 WHEN 'USES' THEN 1 ELSE 2 END, e.name
"""

ENTITY_LINKS_CYPHER = """
MATCH (p:Paper {paper_id: $paper_id})-[:PROPOSES|USES|COMPARED_WITH]->(e:Entity)-[r]-(n:Entity)
WHERE p.access_level IN $levels
RETURN e.name AS entity, type(r) AS relation, startNode(r) = e AS outgoing, n.name AS other,
       size(coalesce(r.paper_ids, [])) AS papers
ORDER BY papers DESC LIMIT 30
"""

TOPICS_CYPHER = """
MATCH (p:Paper {paper_id: $paper_id})-[h:HAS_TOPIC]->(t:Topic) WHERE p.access_level IN $levels
RETURN t.name AS topic, h.score AS score ORDER BY h.score DESC LIMIT 10
"""

CITES_CYPHER = """
MATCH (p:Paper {paper_id: $paper_id})-[:CITES]->(c:Paper)
WHERE p.access_level IN $levels AND c.access_level IN $levels
RETURN c.paper_id AS paper_id, c.title AS title, c.year AS year, c.cited_by_count AS cited_by_count
ORDER BY c.cited_by_count DESC LIMIT $limit
"""

CITED_BY_CYPHER = """
MATCH (c:Paper)-[:CITES]->(p:Paper {paper_id: $paper_id})
WHERE p.access_level IN $levels AND c.access_level IN $levels
RETURN c.paper_id AS paper_id, c.title AS title, c.year AS year, c.cited_by_count AS cited_by_count
ORDER BY c.cited_by_count DESC LIMIT $limit
"""


def search_papers(text: str, levels: list[str], limit: int = 25, conn=None) -> list[dict]:
    if not text.strip():
        return []
    params = {"pattern": f"%{text.strip()}%", "levels": levels, "limit": limit}
    with (conn or postgres.connect()) as c, c.cursor(row_factory=dict_row) as cur:
        return cur.execute(SEARCH_SQL, params).fetchall()


def paper_details(paper_id: int, levels: list[str], conn=None) -> dict | None:
    """Metadata, authors and the paper's progress through the offline pipeline. None if not allowed."""
    params = {"paper_id": paper_id, "levels": levels}
    with (conn or postgres.connect()) as c, c.cursor(row_factory=dict_row) as cur:
        paper = cur.execute(PAPER_SQL, params).fetchone()
        if paper is None:
            return None
        paper["authors"] = [r["name"] for r in cur.execute(AUTHORS_SQL, params).fetchall()]
    paper["pipeline"] = pipeline_status(paper)
    return paper


def pipeline_status(paper: dict) -> list[dict]:
    """Where the paper is in the offline pipeline: one row per stage (lineage view)."""
    return [
        {"stage": "metadata in Postgres", "status": "done", "detail": f"source: {paper.get('source')}"},
        {"stage": "PDF download (MinIO)", "status": paper.get("pdf_status") or "no pdf",
         "detail": paper.get("pdf_key") or ""},
        {"stage": "text extraction check", "status": paper.get("text_status") or "-",
         "detail": f"{paper.get('page_count') or 0} pages"},
        {"stage": "chunks + embeddings (Qdrant)", "status": paper.get("embed_level") or "not indexed",
         "detail": f"{paper.get('chunk_count') or 0} chunks"},
        {"stage": "entity extraction (LLM)", "status": paper.get("extraction_status") or "not extracted",
         "detail": f"{paper.get('n_entities') or 0} entities, {paper.get('n_relations') or 0} relations"},
    ]


def paper_graph(paper_id: int, levels: list[str], limit: int = 15, driver=None) -> dict:
    params = {"paper_id": paper_id, "levels": levels, "limit": limit}
    own = driver is None
    driver = driver or neo4j_store.get_driver()
    try:
        with driver.session() as session:
            return {
                "entities": session.run(ENTITIES_CYPHER, params).data(),
                "entity_links": session.run(ENTITY_LINKS_CYPHER, params).data(),
                "topics": session.run(TOPICS_CYPHER, params).data(),
                "cites": session.run(CITES_CYPHER, params).data(),
                "cited_by": session.run(CITED_BY_CYPHER, params).data(),
            }
    finally:
        if own:
            driver.close()


def _quote(text) -> str:
    return '"' + str(text).replace("\\", " ").replace('"', "'")[:60] + '"'


def to_dot(title: str, graph: dict, max_papers: int = 6) -> str:
    """A small ego graph in Graphviz DOT: the paper in the middle, entities, topics and citations around it."""
    lines = ["digraph G {", "rankdir=LR; node [shape=box, style=rounded, fontsize=10]; edge [fontsize=8];",
             f"paper [label={_quote(title)}, style=\"rounded,filled\", fillcolor=\"#dff3f1\"];"]
    for i, e in enumerate(graph.get("entities", [])):
        lines.append(f"e{i} [label={_quote(e['entity'] + ' (' + str(e['type']) + ')')}, shape=ellipse];")
        lines.append(f"paper -> e{i} [label={_quote(e['relation'].lower())}];")
    for i, t in enumerate(graph.get("topics", [])[:5]):
        lines.append(f"t{i} [label={_quote(t['topic'])}, shape=note];")
        lines.append(f"paper -> t{i} [label=\"topic\", style=dashed];")
    for i, c in enumerate(graph.get("cites", [])[:max_papers]):
        lines.append(f"c{i} [label={_quote(c['title'])}];")
        lines.append(f"paper -> c{i} [label=\"cites\"];")
    for i, c in enumerate(graph.get("cited_by", [])[:max_papers]):
        lines.append(f"b{i} [label={_quote(c['title'])}];")
        lines.append(f"b{i} -> paper [label=\"cites\"];")
    lines.append("}")
    return "\n".join(lines)