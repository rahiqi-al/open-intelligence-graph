"""Ask a question and see the chunks vector retrieval finds.

python scripts/ask_vectors.py "how does self-rag decide when to retrieve"
python scripts/ask_vectors.py "graph neural networks for recommendation" --k 5 --year-from 2023
python scripts/ask_vectors.py "evaluation of RAG" --section Introduction --access public internal
"""
import argparse
import json
import textwrap
import time

from open_intelligence.retrieval import vector_retriever


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--k", type=int, default=8)
    parser.add_argument("--access", nargs="+", default=None, help="access levels (default: settings)")
    parser.add_argument("--year-from", type=int)
    parser.add_argument("--year-to", type=int)
    parser.add_argument("--section", nargs="+", dest="sections")
    parser.add_argument("--paper", nargs="+", type=int, dest="paper_ids")
    parser.add_argument("--chars", type=int, default=300, help="characters of text to show per chunk")
    parser.add_argument("--json", action="store_true", help="print raw results as JSON")
    args = parser.parse_args()

    start = time.time()
    chunks = vector_retriever.retrieve(
        args.question, k=args.k, access_levels=args.access, year_from=args.year_from,
        year_to=args.year_to, sections=args.sections, paper_ids=args.paper_ids,
    )
    seconds = time.time() - start

    if args.json:
        print(json.dumps([c.to_dict() for c in chunks], indent=2, default=str))
        return
    print(f"\n{len(chunks)} chunks from {len({c.paper_id for c in chunks})} papers in {seconds:.2f}s\n")
    for c in chunks:
        print(f"#{c.rank}  score={c.score:.3f}  paper={c.paper_id}  access={c.access_level}")
        print(f"    {c.citation()}")
        print(textwrap.indent(textwrap.fill(c.text[: args.chars] + ("..." if len(c.text) > args.chars else ""),
                                            width=100), "    "))
        print()


if __name__ == "__main__":
    main()