"""Graph retrieval (GraphRAG): question -> entities -> connected papers in Neo4j -> their best chunks.

1. Entity linking: find entity names from the graph inside the question ("Self-RAG", "HotpotQA"),
   with the same name rules as the graph build (entity_resolution.entity_key), so spellings,
   plurals and known acronyms match.
2. Graph walk (Neo4j), always filtered on Paper.access_level:
   hop 1  papers that PROPOSE / USE / COMPARE the entity
          papers that state a relation of the entity (e.g. X OUTPERFORMS Self-RAG)
          papers that propose a related entity
   hop 2  papers citing a paper that proposes the entity
3. Each paper gets a score (rarer entities and stronger links count more) and readable reasons.
4. The best chunks of the top papers come from Qdrant (one grouped query).
"""
import math
import re
import time
from dataclasses import dataclass, field

from open_intelligence.graph import neo4j_store
from open_intelligence.graph.entity_resolution import clean_name, entity_key
from open_intelligence.indexing import qdrant_store
from open_intelligence.retrieval.models import RetrievedChunk

# how much each kind of link counts (times the entity weight)
DIRECT = {"PROPOSES": 1.0, "USES": 0.6, "COMPARED_WITH": 0.5}
RELATION_EVIDENCE = 0.7    # the paper states a relation of the entity
NEIGHBOR_PROPOSER = 0.35   # the paper proposes a related entity
CITES_PROPOSER = 0.2       # the paper cites a paper that proposes the entity

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-.'+]*")
STOP_KEYS = {
    "what", "which", "how", "why", "when", "who", "doe", "do", "is", "are", "the", "and", "for", "with",
    "about", "between", "paper", "method", "model", "approach", "use", "used", "using", "work", "result",
    "data", "dataset", "task", "metric", "tool", "system", "compare", "compared", "best", "new",
}
MAX_NGRAM = 6
INDEX_TTL_S = 300

DIRECT_CYPHER = """
MATCH (p:Paper)-[r:PROPOSES|USES|COMPARED_WITH]->(e:Entity)
WHERE e.key IN $keys AND p.access_level IN $levels
WITH e, p, r ORDER BY CASE type(r) WHEN 'PROPOSES' THEN 0 WHEN 'USES' THEN 1 ELSE 2 END,
                      coalesce(p.cited_by_count, 0) DESC
WITH e, collect({paper_id: p.paper_id, title: p.title, year: p.year, doi: p.doi, rel: type(r)})[..$per_entity] AS rows
UNWIND rows AS row
RETURN e.key AS key, e.name AS entity, row.paper_id AS paper_id, row.title AS title,
       row.year AS year, row.doi AS doi, row.rel AS rel
"""

NEIGHBOR_CYPHER = """
MATCH (e:Entity)-[r]-(n:Entity)
WHERE e.key IN $keys AND NOT n.key IN $keys
RETURN e.key AS key, e.name AS entity, type(r) AS rel, startNode(r) = e AS outgoing,
       n.key AS neighbor_key, n.name AS neighbor, coalesce(n.n_papers, 1) AS n_papers,
       coalesce(r.paper_ids, []) AS paper_ids
ORDER BY size(coalesce(r.paper_ids, [])) DESC
LIMIT $limit
"""

PAPERS_CYPHER = """
MATCH (p:Paper) WHERE p.paper_id IN $ids AND p.access_level IN $levels
RETURN p.paper_id AS paper_id, p.title AS title, p.year AS year, p.doi AS doi
"""

NEIGHBOR_PROPOSERS_CYPHER = """
MATCH (p:Paper)-[:PROPOSES]->(n:Entity)
WHERE n.key IN $keys AND p.access_level IN $levels
RETURN n.key AS neighbor_key, p.paper_id AS paper_id, p.title AS title, p.year AS year, p.doi AS doi
LIMIT $limit
"""

CITING_CYPHER = """
MATCH (c:Paper)-[:CITES]->(s:Paper)
WHERE s.paper_id IN $seeds AND c.access_level IN $levels AND NOT c.paper_id IN $seeds
RETURN s.paper_id AS seed, c.paper_id AS paper_id, c.title AS title, c.year AS year, c.doi AS doi
ORDER BY coalesce(c.cited_by_count, 0) DESC
LIMIT $limit
"""


# ---------------------------------------------------------------- entity linking
@dataclass
class EntityMatch:
    key: str
    name: str
    text: str          # the words of the question that matched
    n_papers: int


class EntityIndex:
    """All graph entities, findable by every spelling we know (name, aliases)."""

    def __init__(self, entities: list[dict], min_key_chars: int = 3):
        self.min_key_chars = min_key_chars
        self.entities = {e["key"]: e for e in entities}
        self.lookup: dict[str, set] = {}
        for e in entities:
            for spelling in [e["key"], e.get("name") or "", *(e.get("aliases") or [])]:
                key = entity_key(clean_name(spelling))
                if key:
                    self.lookup.setdefault(key, set()).add(e["key"])

    def link(self, question: str) -> list[EntityMatch]:
        """Longest phrases first; words already matched are not used again."""
        tokens = [t.strip(".'") for t in TOKEN_RE.findall(question)]
        used = [False] * len(tokens)
        matches: dict[str, EntityMatch] = {}
        for size in range(min(MAX_NGRAM, len(tokens)), 0, -1):
            for i in range(len(tokens) - size + 1):
                if any(used[i:i + size]):
                    continue
                phrase = " ".join(tokens[i:i + size])
                key = entity_key(clean_name(phrase))
                if len(key) < self.min_key_chars or key in STOP_KEYS:
                    continue
                targets = self.lookup.get(key)
                if not targets:
                    continue
                used[i:i + size] = [True] * size
                for target in sorted(targets):
                    e = self.entities[target]
                    matches.setdefault(target, EntityMatch(target, e.get("name") or target, phrase,
                                                           int(e.get("n_papers") or 1)))
        return list(matches.values())


_INDEX: tuple[float, EntityIndex] | None = None


def get_entity_index(session, min_key_chars: int = 3) -> EntityIndex:
    """Loaded from Neo4j once, refreshed every few minutes (the graph changes only in the weekly DAG)."""
    global _INDEX
    if _INDEX is None or time.time() - _INDEX[0] > INDEX_TTL_S:
        rows = session.run("MATCH (e:Entity) RETURN e.key AS key, e.name AS name, "
                           "e.aliases AS aliases, e.n_papers AS n_papers").data()
        _INDEX = (time.time(), EntityIndex(rows, min_key_chars))
    return _INDEX[1]


# ---------------------------------------------------------------- paper scoring
def entity_weight(n_papers: int) -> float:
    """A rare entity says more about a paper than one that appears everywhere."""
    return 1.0 / math.log2(2 + max(int(n_papers or 1), 1))


@dataclass
class PaperHit:
    paper_id: int
    title: str | None = None
    year: int | None = None
    doi: str | None = None
    score: float = 0.0
    reasons: list = field(default_factory=list)  # (weight, text)


class PaperScores:
    def __init__(self):
        self.papers: dict[int, PaperHit] = {}

    def add(self, row: dict, weight: float, reason: str) -> None:
        hit = self.papers.setdefault(int(row["paper_id"]), PaperHit(int(row["paper_id"])))
        hit.title = hit.title or row.get("title")
        hit.year = hit.year or row.get("year")
        hit.doi = hit.doi or row.get("doi")
        hit.score += weight
        hit.reasons.append((weight, reason))

    def top(self, n: int) -> list[PaperHit]:
        ranked = sorted(self.papers.values(), key=lambda h: (-h.score, h.paper_id))[:n]
        for hit in ranked:
            hit.reasons = [text for _w, text in sorted(hit.reasons, key=lambda r: -r[0])]
        return ranked


def score_papers(matches: list[EntityMatch], direct: list[dict], neighbors: list[dict],
                 evidence_papers: list[dict], neighbor_proposers: list[dict], citing: list[dict]) -> PaperScores:
    """Pure function: rows from the Cypher queries -> scored papers with reasons."""
    weights = {m.key: entity_weight(m.n_papers) for m in matches}
    scores = PaperScores()

    for row in direct:
        scores.add(row, DIRECT[row["rel"]] * weights.get(row["key"], 0.5),
                   f"{row['rel'].lower().replace('_', ' ')} {row['entity']}")

    evidence = {int(p["paper_id"]): p for p in evidence_papers}
    for n in neighbors:
        statement = (f"{n['entity']} {n['rel']} {n['neighbor']}" if n["outgoing"]
                     else f"{n['neighbor']} {n['rel']} {n['entity']}")
        for paper_id in n["paper_ids"]:
            if int(paper_id) in evidence:  # only papers the user may see
                scores.add(evidence[int(paper_id)], RELATION_EVIDENCE * weights.get(n["key"], 0.5),
                           f"states: {statement}")

    by_neighbor = {n["neighbor_key"]: n for n in neighbors}
    for row in neighbor_proposers:
        n = by_neighbor.get(row["neighbor_key"])
        if n:
            scores.add(row, NEIGHBOR_PROPOSER * weights.get(n["key"], 0.5) * entity_weight(n["n_papers"]),
                       f"proposes {n['neighbor']} (related: {n['rel']} {n['entity']})")

    proposed_by = {}
    for row in direct:
        if row["rel"] == "PROPOSES":
            proposed_by.setdefault(int(row["paper_id"]), (row["key"], row["entity"]))
    for row in citing:
        key, entity = proposed_by.get(int(row["seed"]), (None, "it"))
        scores.add(row, CITES_PROPOSER * weights.get(key, 0.5), f"cites the paper that proposes {entity}")
    return scores


def find_papers(session, matches: list[EntityMatch], levels: list, cfg: dict) -> PaperScores:
    keys = [m.key for m in matches]
    direct = session.run(DIRECT_CYPHER, keys=keys, levels=levels,
                         per_entity=cfg["graph_papers_per_entity"]).data()
    neighbors, evidence, proposers, citing = [], [], [], []
    if cfg["max_graph_hops"] >= 1:
        neighbors = session.run(NEIGHBOR_CYPHER, keys=keys, limit=100).data()
        ids = sorted({int(i) for n in neighbors for i in n["paper_ids"]})
        if ids:
            evidence = session.run(PAPERS_CYPHER, ids=ids, levels=levels).data()
        neighbor_keys = sorted({n["neighbor_key"] for n in neighbors})
        if neighbor_keys:
            proposers = session.run(NEIGHBOR_PROPOSERS_CYPHER, keys=neighbor_keys, levels=levels, limit=100).data()
    if cfg["max_graph_hops"] >= 2:
        seeds = sorted({int(r["paper_id"]) for r in direct if r["rel"] == "PROPOSES"})
        if seeds:
            citing = session.run(CITING_CYPHER, seeds=seeds, levels=levels, limit=30).data()
    return score_papers(matches, direct, neighbors, evidence, proposers, citing)


# ---------------------------------------------------------------- retrieval
@dataclass
class GraphRetrieval:
    chunks: list = field(default_factory=list)
    entities: list = field(default_factory=list)      # EntityMatch
    papers: list = field(default_factory=list)        # PaperHit, best first
    papers_without_chunks: int = 0


def papers_to_chunks(papers: list[PaperHit], groups: dict, k: int) -> tuple[list[RetrievedChunk], int]:
    """Order: best paper first, then its best chunks. Sets rank."""
    chunks, missing = [], 0
    for paper in papers:
        hits = groups.get(paper.paper_id)
        if not hits:
            missing += 1
            continue
        for point in hits:
            p = point.payload or {}
            chunks.append(RetrievedChunk(
                chunk_id=str(point.id), paper_id=paper.paper_id, text=p.get("text", ""),
                score=round(paper.score, 4), source="graph", section=p.get("section"),
                page_start=p.get("page_start"), page_end=p.get("page_end"),
                access_level=p.get("access_level"), year=paper.year or p.get("year"),
                title=paper.title, doi=paper.doi,
                extra={"graph_reasons": paper.reasons[:3], "similarity": round(float(point.score), 4)},
            ))
    chunks = chunks[:k]
    for rank, chunk in enumerate(chunks, start=1):
        chunk.rank = rank
    return chunks, missing


def retrieve(question: str, vector: list, access_levels: list, cfg: dict, driver=None, client=None,
             k: int | None = None) -> GraphRetrieval:
    """cfg: {'indexing': ..., 'retrieval': ...}. vector: the question embedding (used to pick chunks)."""
    rcfg, icfg = cfg["retrieval"], cfg["indexing"]
    k = k or rcfg["graph_top_k"]
    driver = driver or neo4j_store.get_driver()
    with driver.session() as session:
        matches = get_entity_index(session, rcfg["min_entity_key_chars"]).link(question)
        if not matches:
            return GraphRetrieval()
        papers = find_papers(session, matches, access_levels, rcfg).top(rcfg["graph_max_papers"])
    if not papers:
        return GraphRetrieval(entities=matches)

    client = client or qdrant_store.get_client()
    groups = qdrant_store.search_per_paper(client, icfg["collection"], vector, [p.paper_id for p in papers],
                                           per_paper=rcfg["max_chunks_per_paper"], access_levels=access_levels)
    chunks, missing = papers_to_chunks(papers, groups, k)
    return GraphRetrieval(chunks=chunks, entities=matches, papers=papers, papers_without_chunks=missing)