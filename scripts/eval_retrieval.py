"""Score the retrieval systems on the test set: Recall@K, Hit@K, MRR, nDCG@K, latency.

python scripts/eval_retrieval.py                               # all systems, all questions
python scripts/eval_retrieval.py --systems vector hybrid+rerank --limit 10
python scripts/eval_retrieval.py --type graph comparison        # only some question types

Results: data/evaluation/results/retrieval_<time>.json/.csv and retrieval_latest.json (used by pytest).
"""
import argparse
import logging

from open_intelligence import settings
from open_intelligence.agent import graph as agent_graph
from open_intelligence.evaluation import dataset, retrieval_eval


def main() -> None:
    config = settings.load_config()
    ecfg = config["evaluation"]
    parser = argparse.ArgumentParser()
    parser.add_argument("--systems", nargs="+", default=list(retrieval_eval.SYSTEMS),
                        choices=list(retrieval_eval.SYSTEMS))
    parser.add_argument("--limit", type=int, help="first N questions only")
    parser.add_argument("--type", nargs="+", dest="types", help="vector | graph | comparison | generated")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for noisy in ("httpx", "neo4j", "sentence_transformers", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    questions = dataset.load(dataset.path("questions")) or dataset.load(dataset.path("manual_questions"))
    if args.types:
        questions = [q for q in questions if q.get("type") in args.types]
    questions = questions[: args.limit] if args.limit else questions
    if not questions:
        raise SystemExit("no questions: run scripts/build_eval_set.py first")

    levels = config["security"]["access_levels"]  # evaluate on everything (admin view)
    cfg = agent_graph.get_config()
    report = retrieval_eval.evaluate(questions, args.systems, cfg, levels, tuple(ecfg["k_values"]),
                                     ecfg["chunks_per_search"])
    out = retrieval_eval.save(report, settings.ROOT / ecfg["results_dir"],
                              {"questions": len(questions), "systems": args.systems,
                               "types": args.types, "levels": levels})

    print(f"\n{len(questions)} questions\n")
    print(retrieval_eval.table(report["summary"]))
    for qtype, summary in report["by_type"].items():
        n = sum(1 for q in questions if q.get("type") == qtype)
        print(f"\n{qtype} ({n} questions)")
        print(retrieval_eval.table(summary, keys=("recall@10", "mrr", "ndcg@10")))
    misses = [r for r in report["rows"] if r["system"] == args.systems[-1] and r["first_hit_rank"] is None]
    if misses:
        print(f"\nmissed by {args.systems[-1]} (no relevant paper in the results):")
        for r in misses[:15]:
            print(f"  {r['id']}: {r['question'][:90]}  relevant={r['relevant']} got={r['top5']}")
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()