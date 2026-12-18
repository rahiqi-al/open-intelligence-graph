"""Explore page: find a paper, see its metadata, its progress through the pipeline and its graph links."""
import pandas as pd
import streamlit as st

from common import allowed_levels, sidebar_user
from open_intelligence.ui import explore

user = sidebar_user()
levels = allowed_levels(user)
st.title("Explore papers")
st.caption(f"Showing papers you may read: {', '.join(levels)}")

query = st.text_input("Search titles and abstracts", value=st.session_state.get("explore_query", "retrieval"),
                      key="explore_query")
try:
    papers = explore.search_papers(query, levels)
except Exception as e:
    st.error(f"Postgres is not reachable: {e}")
    st.stop()

if not papers:
    st.info("No paper found.")
    st.stop()

st.dataframe(pd.DataFrame(papers), hide_index=True, width="stretch")
labels = {p["paper_id"]: f"{p['title']} ({p['year']})" for p in papers}
paper_id = st.selectbox("Open a paper", list(labels), format_func=labels.get, key="explore_paper")

paper = explore.paper_details(paper_id, levels)
if paper is None:
    st.warning("You may not read this paper.")
    st.stop()

st.subheader(paper["title"])
st.caption(" · ".join(filter(None, [
    str(paper["year"] or ""), f"cited by {paper['cited_by_count'] or 0}", f"access {paper['access_level']}",
    ", ".join(paper["authors"][:6]) + (" et al." if len(paper["authors"]) > 6 else "")])))
links = []
if paper.get("doi"):
    links.append(f"[DOI](https://doi.org/{paper['doi']})")
if paper.get("arxiv_id"):
    links.append(f"[arXiv](https://arxiv.org/abs/{paper['arxiv_id']})")
if links:
    st.markdown(" · ".join(links))
with st.expander("Abstract"):
    st.write(paper["abstract"] or "No abstract.")

st.markdown("**Offline pipeline status** (where this paper is in the pipeline)")
st.dataframe(pd.DataFrame(paper["pipeline"]), hide_index=True, width="stretch")

st.markdown("**Knowledge graph**")
try:
    graph = explore.paper_graph(paper_id, levels)
except Exception as e:
    st.error(f"Neo4j is not reachable: {e}")
    st.stop()

if not any(graph.values()):
    st.caption("No graph links yet (no extracted entities and no internal citations).")
else:
    st.graphviz_chart(explore.to_dot(paper["title"], graph), width="stretch")
    left, right = st.columns(2)
    with left:
        st.markdown("Entities")
        st.dataframe(pd.DataFrame(graph["entities"]), hide_index=True, width="stretch")
        st.markdown("Entity relations")
        st.dataframe(pd.DataFrame([{
            "statement": f"{r['entity']} {r['relation']} {r['other']}" if r["outgoing"]
            else f"{r['other']} {r['relation']} {r['entity']}", "papers": r["papers"]}
            for r in graph["entity_links"]]), hide_index=True, width="stretch")
    with right:
        st.markdown("Cites")
        st.dataframe(pd.DataFrame(graph["cites"]), hide_index=True, width="stretch")
        st.markdown("Cited by")
        st.dataframe(pd.DataFrame(graph["cited_by"]), hide_index=True, width="stretch")
        st.markdown("Topics")
        st.dataframe(pd.DataFrame(graph["topics"]), hide_index=True, width="stretch")