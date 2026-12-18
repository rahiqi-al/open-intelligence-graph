"""Build the retrieval test set: manual questions (checked against Postgres) + LLM-generated ones.

python scripts/build_eval_set.py                 # 40 generated + manual (about 15-20 min on CPU)
python scripts/build_eval_set.py --generate 10   # quick
python scripts/build_eval_set.py --generate 0    # manual questions only
"""
import argparse
import logging
from collections import Counter

from open_intelligence import settings
from open_intelligence.database import postgres
from open_intelligence.evaluation import dataset


def main() -> None:
    cfg = settings.load_config()["evaluation"]
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", type=int, default=cfg["generated_questions"])
    parser.add_argument("--seed", type=int, default=cfg["seed"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    manual = dataset.load(dataset.path("manual_questions"))
    with postgres.connect() as conn:
        ids = sorted({p for q in manual for p in q["relevant_paper_ids"]})
        found = dataset.existing_papers(conn, ids)
        missing = sorted(set(ids) - found)
        if missing:
            print(f"WARNING: these manual paper ids are not in Postgres and are dropped: {missing}")
        kept = []
        for q in manual:
            q = {**q, "relevant_paper_ids": [p for p in q["relevant_paper_ids"] if p in found]}
            if q["relevant_paper_ids"]:
                kept.append(q)
        generated = dataset.generate(args.generate, args.seed, conn=conn) if args.generate else []

    questions = kept + generated
    dataset.save(questions, dataset.path("questions"))
    print(f"\nsaved {len(questions)} questions to {dataset.path('questions')}: "
          f"{dict(Counter(q['type'] for q in questions))}")


if __name__ == "__main__":
    main()