"""Ask a question and see hybrid retrieval: entities found, where each chunk came from, timings.

python scripts/ask_hybrid.py "how does self-rag decide when to retrieve"
python scripts/ask_hybrid.py "which methods outperform Self-RAG" --k 5
python scripts/ask_hybrid.py "datasets used to evaluate RAG" --no-rerank
python scripts/ask_hybrid.py "GraphRAG for summarization" --no-graph      # vector only, to compare
"""
import argparse
import json
import logging
import textwrap

from open_intelligence.retrieval import hybrid


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=None, help="final chunks (default: rerank_top_k)")
    parser.add_argument("--access", nargs="+", default=None)
    parser.add_argument("--year-from", type=int)
    parser.add_argument("--year-to", type=int)
    parser.add_argument("--section", nargs="+", dest="sections")
    parser.add_argument("--no-graph", action="store_true")
    parser.add_argument("--no-rerank", action="store_true")
    parser.add_argument("--chars", type=int, default=250)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    result = hybrid.search(args.question, k=args.k, access_levels=args.access, use_graph=not args.no_graph,
                           use_rerank=not args.no_rerank, year_from=args.year_from, year_to=args.year_to,
                           sections=args.sections)
    if args.json:
        print(json.dumps({"entities": [e.__dict__ for e in result.entities], "counts": result.counts,
                          "timings": result.timings, "errors": result.errors,
                          "chunks": [c.to_dict() for c in result.chunks]}, indent=2, default=str))
        return

    entities = ", ".join(f"{e.name} ({e.n_papers} papers)" for e in result.entities) or "none"
    print(f"\nentities in the question: {entities}")
    print(f"counts: {result.counts}")
    print(f"timings (s): {result.timings}")
    if result.errors:
        print(f"ERRORS: {result.errors}")
    print()
    for c in result.chunks:
        ranks = ", ".join(f"{k.replace('_rank', '')}#{v}" for k, v in c.extra.items() if k.endswith("_rank"))
        score = f"logit={c.extra['rerank_logit']:.2f}" if "rerank_logit" in c.extra else f"score={c.score:.4f}"
        print(f"#{c.rank}  {score}  source={c.source:<6}  [{ranks}]  paper={c.paper_id}")
        print(f"    {c.citation()}")
        for reason in c.extra.get("graph_reasons", []):
            print(f"    graph: {reason}")
        text = c.text[: args.chars] + ("..." if len(c.text) > args.chars else "")
        print(textwrap.indent(textwrap.fill(text, width=100), "    "))
        print()


if __name__ == "__main__":
    main()