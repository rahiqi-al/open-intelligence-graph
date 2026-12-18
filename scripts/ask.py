"""Ask a question and get an answer with citations, references and the citation check.

python scripts/ask.py "how does self-rag decide when to retrieve"
python scripts/ask.py "what metrics does RAGAS use to evaluate RAG" --show-sources
python scripts/ask.py "who won the world cup in 2022"          # should say the sources do not answer
python scripts/ask.py "graph neural networks for recommendation" --json > answer.json
"""
import argparse
import json
import logging
import textwrap

from open_intelligence.generation import answer as answer_module


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--access", nargs="+", default=None)
    parser.add_argument("--year-from", type=int)
    parser.add_argument("--year-to", type=int)
    parser.add_argument("--no-graph", action="store_true")
    parser.add_argument("--no-rerank", action="store_true")
    parser.add_argument("--show-sources", action="store_true", help="print every source given to the LLM")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    result = answer_module.answer(args.question, access_levels=args.access, year_from=args.year_from,
                                  year_to=args.year_to, use_graph=not args.no_graph,
                                  use_rerank=not args.no_rerank)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, default=str))
        return

    print(f"\nQ: {result.question}\n")
    print(textwrap.fill(result.text, width=100, replace_whitespace=False))
    print("\nReferences:")
    for ref in result.references:
        doi = f"  https://doi.org/{ref['doi']}" if ref["doi"] else ""
        print(f"  [{ref['n']}] {ref['citation']}  (paper {ref['paper_id']}, {ref['source']}){doi}")
    if not result.references:
        print("  none")

    v = result.verification
    print(f"\nstatus: {result.status}")
    if v:
        print(f"citation coverage: {v['citation_coverage']}  supported: {v['supported_ratio']}  "
              f"invalid citations: {v['invalid_citations']}")
        for p in v["problems"]:
            print(f"  ! {p['status']} (support={p['support']}): {p['sentence'][:120]}")
    print(f"entities: {result.retrieval.get('entities')}  retrieval: {result.retrieval.get('counts')}")
    if result.retrieval.get("errors"):
        print(f"retrieval errors: {result.retrieval['errors']}")
    print(f"llm: {result.llm}")
    print(f"timings (s): {result.timings}")

    if args.show_sources:
        print("\nSources given to the LLM:")
        for n, c in enumerate(result.sources, start=1):
            print(f"  [{n}] {c.citation()}  ({c.source})")
            print(textwrap.indent(textwrap.fill(c.text[:300] + "...", width=96), "      "))


if __name__ == "__main__":
    main()