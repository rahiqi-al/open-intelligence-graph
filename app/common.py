"""Shared pieces of the Streamlit pages: the demo user picker, cached settings and model warm-up."""
import streamlit as st

from open_intelligence import settings
from open_intelligence.security import rbac

STATUS_COLORS = {"ok": "green", "needs_review": "orange", "no_answer": "gray", "no_sources": "gray",
                 "blocked": "red", "blocked_output": "red", "denied": "red", "llm_error": "red", "empty": "gray"}


@st.cache_data
def config() -> dict:
    return settings.load_config()


def sidebar_user() -> rbac.User:
    """Demo sign-in: pick a name and a role. In production the role would come from real authentication."""
    roles = list(config()["security"]["roles"])
    default = config()["security"]["default_role"]
    with st.sidebar:
        st.subheader("User")
        name = st.text_input("Name", value=st.session_state.get("user_name", "demo-user"), key="user_name")
        role = st.selectbox("Role", roles, index=roles.index(st.session_state.get("role", default)), key="role",
                            help="Demo role picker. The role decides which access levels you can read.")
        levels = config()["security"]["roles"][role]
        st.caption(f"Can read: {', '.join(levels)}")
    return rbac.User(user_id=name or "demo-user", role=role)


def allowed_levels(user: rbac.User) -> list[str]:
    return rbac.allowed_levels(user.role, config()["security"])


@st.cache_resource(show_spinner="Loading the embedding and reranker models (first time only)...")
def warm_models() -> bool:
    """Load the BGE embedder and the cross-encoder once per server, not once per question."""
    from open_intelligence.indexing import embedder
    from open_intelligence.retrieval import fusion
    icfg, rcfg = config()["indexing"], config()["retrieval"]
    embedder._model(icfg["model"], icfg["max_seq_length"])
    fusion._cross_encoder(rcfg["reranker_model"], rcfg["reranker_max_length"])
    return True


def status_badge(status: str) -> None:
    st.badge(status.replace("_", " "), color=STATUS_COLORS.get(status, "gray"))