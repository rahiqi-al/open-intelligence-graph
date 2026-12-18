"""Evaluation page: the latest retrieval scores (Recall@K, MRR, nDCG) and RAGAS answer scores."""
import math

import pandas as pd
import streamlit as st

from common import sidebar_user
from open_intelligence.ui import results

sidebar_user()
st.title("Evaluation")

retrieval = results.latest("retrieval")
answers = results.latest("answers")

# ---------------------------------------------------------------- retrieval
st.header("Retrieval")
if retrieval is None:
    st.info("No retrieval evaluation yet. Run: `python scripts/eval_retrieval.py`")
else:
    meta = retrieval["meta"]
    st.caption(f"{meta.get('questions')} questions · run {meta.get('created_at')} UTC · scored at paper level")
    keys = ["recall@5", "recall@10", "mrr", "ndcg@10", "hit@10", "seconds"]
    table = pd.DataFrame(results.summary_rows(retrieval["summary"], keys)).set_index("system")
    best = table["mrr"].idxmax()
    a, b, c = st.columns(3)
    a.metric("Best system (MRR)", best)
    b.metric("Its Recall@10", f"{table.loc[best, 'recall@10']:.2f}")
    c.metric("Its MRR", f"{table.loc[best, 'mrr']:.2f}")
    st.dataframe(table.style.format("{:.3f}"), width="stretch")
    st.bar_chart(table[["recall@10", "mrr", "ndcg@10"]], stack=False)
    st.caption("vector = Qdrant only · hybrid = Qdrant + Neo4j (RRF) · +rerank = cross-encoder · "
               "agent = routing + retry. Seconds = average time per question.")

    with st.expander("By question type"):
        for qtype, summary in retrieval.get("by_type", {}).items():
            st.markdown(f"**{qtype}**")
            st.dataframe(pd.DataFrame(results.summary_rows(summary, ["recall@10", "mrr", "ndcg@10"]))
                         .set_index("system").style.format("{:.3f}"), width="stretch")

    rows = pd.DataFrame(retrieval.get("rows", []))
    if not rows.empty:
        with st.expander("Questions where a system found no relevant paper"):
            missed = rows[rows["first_hit_rank"].isna()][["system", "id", "question", "relevant", "top5"]]
            st.dataframe(missed, hide_index=True, width="stretch")

    runs = results.history("retrieval")
    if len(runs) > 1:
        with st.expander("History of runs"):
            st.line_chart(pd.DataFrame([{"run": r["created_at"], **{s: v.get("mrr") for s, v in r["summary"].items()}}
                                        for r in runs]).set_index("run"))

# ---------------------------------------------------------------- answers
st.header("Answers (RAGAS)")
if answers is None:
    st.info("No answer evaluation yet. Run: `python scripts/eval_answers.py`")
else:
    meta, summary = answers["meta"], answers["summary"]
    st.caption(f"{meta.get('questions')} answers · generator {meta.get('generator')} · judge {meta.get('judge')} "
               f"· run {meta.get('created_at')} UTC")

    def show(value):
        return "n/a" if value is None or (isinstance(value, float) and math.isnan(value)) else f"{value:.2f}"

    cols = st.columns(4)
    cols[0].metric("Faithfulness", show(summary.get("faithfulness")), help="Share of claims supported by the sources")
    cols[1].metric("Answer relevancy", show(summary.get("answer_relevancy")))
    cols[2].metric("Citation coverage", show(summary.get("citation_coverage")))
    cols[3].metric("Relevant paper in sources", show(summary.get("source_hit")))
    st.caption("Valid judge scores: " + ", ".join(f"{k.removesuffix('_valid')} {v}"
                                                   for k, v in summary.items() if k.endswith("_valid")))
    columns = ["id", "status", "faithfulness", "answer_relevancy", "citation_coverage", "source_hit",
               "answer_seconds", "question", "answer"]
    rows = pd.DataFrame(answers.get("rows", []))
    st.dataframe(rows[[c for c in columns if c in rows]], hide_index=True, width="stretch")