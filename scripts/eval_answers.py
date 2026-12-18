"""Judge full answers with RAGAS (faithfulness, answer relevancy) and send the scores to Langfuse.

python scripts/eval_answers.py                       # 8 manual questions (~30 min on CPU)
python scripts/eval_answers.py --limit 2             # quick check (~8 min)
python scripts/eval_answers.py --metrics faithfulness context_relevance --judge qwen2.5:7b

Results: data/evaluation/results/answers_<time>.json/.csv and answers_latest.json.
"""
import argparse
import logging
import math

from open_intelligence import settings
from open_intelligence.agent import graph as agent_graph
from open_intelligence.evaluation import answer_eval, dataset
from open_intelligence.generation import llm_client
from open_intelligence.observability import tracing
from open_intelligence.security import rbac, secure_answer


def main() -> None:
    config = settings.load_config()
    ecfg = config["evaluation"]
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=ecfg["answer_questions"])
    parser.add_argument("--type", nargs="+", dest="types", default=ecfg["answer_types"])
    parser.add_argument("--metrics", nargs="+", default=ecfg["ragas_metrics"],
                        choices=["faithfulness", "answer_relevancy", "context_relevance"])
    parser.add_argument("--judge", default=ecfg["judge_model"], help="Ollama model used as the RAGAS judge")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for noisy in ("httpx", "neo4j", "sentence_transformers", "huggingface_hub", "openai", "instructor"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    llm_client.check_ready({**llm_client.get_config(), "model": args.judge})
    questions = [q for q in dataset.load(dataset.path("questions")) or dataset.load(dataset.path("manual_questions"))
                 if q.get("type") in args.types][: args.limit]
    if not questions:
        raise SystemExit("no questions: run scripts/build_eval_set.py first")

    user = rbac.User(user_id="evaluation", role="admin")
    sec_cfg = rbac.get_config()

    def ask(question):
        return secure_answer.ask(question, user, cfg=sec_cfg, answer_fn=agent_graph.answer_fn)

    def to_langfuse(answer, row):
        trace_id = tracing.trace_answer(answer, user)
        tracing.add_scores(trace_id, {k: row.get(k) for k in args.metrics}, comment=f"RAGAS judge {args.judge}")
        row["trace_id"] = trace_id

    metrics = answer_eval.build_metrics(args.metrics, args.judge, config["indexing"]["model"])
    rows = answer_eval.evaluate(questions, ask, metrics, config["generation"]["max_chars_per_chunk"], to_langfuse)
    tracing.flush()
    summary = answer_eval.summarize(rows, args.metrics)
    out = answer_eval.save(rows, summary, settings.ROOT / ecfg["results_dir"],
                           {"questions": len(rows), "metrics": args.metrics, "judge": args.judge,
                            "generator": llm_client.get_config()["model"]})

    print(f"\n{len(rows)} answers judged by {args.judge}\n")
    for key, value in summary.items():
        print(f"  {key:<22} {value}")
    print("\nper question:")
    for r in rows:
        scores = "  ".join(f"{m}={r.get(m):.2f}" if isinstance(r.get(m), float) and not math.isnan(r[m]) else f"{m}=n/a"
                           for m in args.metrics)
        print(f"  {r['id']:<6} {r['status']:<13} {scores}  coverage={r['citation_coverage']}  {r['question'][:60]}")
    trace_ids = [r["trace_id"] for r in rows if r.get("trace_id")]
    if trace_ids:
        print(f"\nLangfuse: {tracing.trace_url(trace_ids[0]).rsplit('/trace/', 1)[0]}/traces")
    print(f"saved {out}")


if __name__ == "__main__":
    main()