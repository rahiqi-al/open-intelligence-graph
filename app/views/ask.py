"""Ask page: secured agentic question answering with citations, sources, agent steps and checks."""
import pandas as pd
import streamlit as st

from common import allowed_levels, config, sidebar_user, status_badge, warm_models
from open_intelligence.agent import graph as agent_graph
from open_intelligence.observability import tracing
from open_intelligence.security import secure_answer

user = sidebar_user()
st.title("Ask the papers")
st.caption(f"Signed in as **{user.user_id}** ({user.role}) · reads {', '.join(allowed_levels(user))} papers")

with st.sidebar:
    st.subheader("Options")
    use_agent = st.toggle("Agent (routing + retry)", value=True, key="use_agent")
    use_graph = st.toggle("Knowledge graph", value=True, key="use_graph")
    use_rerank = st.toggle("Reranker", value=True, key="use_rerank")
    filter_years = st.checkbox("Filter by year", key="filter_years")
    years = st.slider("Years", 2015, 2026, (2020, 2026), key="years", disabled=not filter_years)
    if st.button("Clear conversation", icon=":material/delete:"):
        st.session_state["history"] = []

warm_models()
history = st.session_state.setdefault("history", [])


def render_answer(result, trace_id) -> None:
    left, right = st.columns([4, 1])
    with left:
        st.markdown(result.text)
    with right:
        status_badge(result.status)
        total = (result.timings or {}).get("total")
        if total:
            st.caption(f"{total:.0f} s")
        if trace_id:
            st.link_button("Trace", tracing.trace_url(trace_id), icon=":material/timeline:")

    if result.references:
        st.markdown("**References**")
        for ref in result.references:
            chunk = result.sources[ref["n"] - 1]
            with st.expander(f"[{ref['n']}] {ref['citation']}"):
                st.caption(f"paper {chunk.paper_id} · found by {chunk.source} · access {chunk.access_level}")
                for reason in chunk.extra.get("graph_reasons") or []:
                    st.caption(f"graph: {reason}")
                st.write(chunk.text)
                if chunk.doi:
                    st.markdown(f"[doi.org/{chunk.doi}](https://doi.org/{chunk.doi})")

    sources_tab, agent_tab, checks_tab = st.tabs(["All sources", "Agent steps", "Checks"])
    with sources_tab:
        if result.sources:
            st.dataframe(pd.DataFrame([{
                "#": n, "paper": c.title, "year": c.year, "section": c.section, "found by": c.source,
                "rerank score": c.extra.get("rerank_logit"), "access": c.access_level,
            } for n, c in enumerate(result.sources, start=1)]), hide_index=True, width="stretch")
        else:
            st.caption("No sources were used.")
    with agent_tab:
        agent = (result.retrieval or {}).get("agent")
        if agent:
            plan = agent["plan"]
            st.markdown(f"Route **{plan['route']}**: {plan['reason']}")
            if plan["sub_questions"]:
                st.markdown("Sub-questions: " + ", ".join(f"`{s}`" for s in plan["sub_questions"]))
            if agent["attempts"]:
                st.markdown(f"Retried with the query `{agent['final_query']}`")
            st.dataframe(pd.DataFrame([{"step": s["step"], "seconds": s["seconds"],
                                        "details": str({k: v for k, v in s.items() if k not in ("step", "seconds")})}
                                       for s in agent["trace"]]), hide_index=True, width="stretch")
        else:
            st.caption("The agent was off (plain hybrid pipeline).")
        if (result.retrieval or {}).get("entities"):
            st.caption("Graph entities in the question: " + ", ".join(result.retrieval["entities"]))
    with checks_tab:
        v = result.verification or {}
        if v:
            a, b, c = st.columns(3)
            a.metric("Citation coverage", f"{v['citation_coverage']:.0%}")
            b.metric("Supported by sources", f"{v['supported_ratio']:.0%}")
            c.metric("Invalid citations", len(v["invalid_citations"]))
            for p in v.get("problems", []):
                st.warning(f"{p['status']} (support {p['support']}): {p['sentence']}")
        sec = result.security or {}
        st.markdown("**Security**")
        st.json({"injection score": sec.get("question_scan", {}).get("score"),
                 "matched patterns": sec.get("question_scan", {}).get("matches"),
                 "access levels": sec.get("access_levels"),
                 "chunks removed": sec.get("chunks_removed"),
                 "output guard": sec.get("output")}, expanded=False)


for item in history:
    with st.chat_message("user"):
        st.write(item["question"])
    with st.chat_message("assistant"):
        render_answer(item["result"], item["trace_id"])

if not history:
    st.info("Try: *How does Self-RAG decide when to retrieve?* · *Compare dense and sparse retrieval* · "
            "*Which papers combine large language models with knowledge graphs?*")

question = st.chat_input("Ask about RAG, knowledge graphs, LLMs, graph neural networks...")
if question:
    with st.chat_message("user"):
        st.write(question)
    with st.chat_message("assistant"):
        with st.status("Searching and writing the answer (1 to 3 minutes on a CPU)...", expanded=False) as box:
            result = secure_answer.ask(
                question, user, use_graph=use_graph, use_rerank=use_rerank,
                year_from=years[0] if filter_years else None, year_to=years[1] if filter_years else None,
                cfg=config()["security"], answer_fn=agent_graph.answer_fn if use_agent else None)
            trace_id = tracing.trace_answer(result, user)
            tracing.flush()
            box.update(label=f"Done: {result.status.replace('_', ' ')}", state="complete")
        render_answer(result, trace_id)
    history.append({"question": question, "result": result, "trace_id": trace_id})