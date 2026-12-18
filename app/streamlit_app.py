"""Open Intelligence Graph: Streamlit UI.

streamlit run app/streamlit_app.py      -> http://localhost:8501
"""
import streamlit as st

st.set_page_config(page_title="Open Intelligence Graph", page_icon=":material/hub:", layout="wide")

pages = st.navigation([
    st.Page("views/ask.py", title="Ask", icon=":material/chat:", default=True),
    st.Page("views/explore.py", title="Explore papers", icon=":material/travel_explore:"),
    st.Page("views/evaluation.py", title="Evaluation", icon=":material/monitoring:"),
])

with st.sidebar:
    st.markdown("### Open Intelligence Graph")
    st.caption("Hybrid Vector RAG + GraphRAG over AI research papers, with RBAC, citation checks and tracing.")

pages.run()