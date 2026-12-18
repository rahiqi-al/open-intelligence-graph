"""Change the access level of papers everywhere it is stored: Postgres, Qdrant chunks and Neo4j.

All papers are 'public' today; use this to make a few 'internal' and test RBAC.

python scripts/set_access_level.py --paper 3715 --level internal
python scripts/set_access_level.py --paper 3715 1292 --level public      # back to public
"""
import argparse

from qdrant_client import models

from open_intelligence import settings
from open_intelligence.database import postgres
from open_intelligence.graph import neo4j_store
from open_intelligence.indexing import qdrant_store


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--paper", nargs="+", type=int, required=True, dest="paper_ids")
    parser.add_argument("--level", required=True)
    args = parser.parse_args()

    config = settings.load_config()
    if args.level not in config["security"]["access_levels"]:
        raise SystemExit(f"unknown level {args.level!r}; allowed: {config['security']['access_levels']}")

    with postgres.connect() as conn:
        n_pg = conn.execute("UPDATE papers SET access_level = %s WHERE paper_id = ANY(%s)",
                            (args.level, args.paper_ids)).rowcount

    client = qdrant_store.get_client()
    collection = config["indexing"]["collection"]
    paper_filter = models.Filter(must=[models.FieldCondition(key="paper_id", match=models.MatchAny(any=args.paper_ids))])
    client.set_payload(collection_name=collection, payload={"access_level": args.level}, points=paper_filter)
    n_qdrant = client.count(collection, count_filter=paper_filter, exact=True).count

    driver = neo4j_store.get_driver()
    with driver.session() as session:
        n_neo = session.run("MATCH (p:Paper) WHERE p.paper_id IN $ids SET p.access_level = $level RETURN count(p) AS n",
                            ids=args.paper_ids, level=args.level).single()["n"]
    driver.close()
    print(f"level={args.level}: postgres papers={n_pg}, qdrant chunks={n_qdrant}, neo4j papers={n_neo}")


if __name__ == "__main__":
    main()