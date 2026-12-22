"""Phase 5: Streamlit front end for the restaurant recommendation API.

Run from the project folder, with the API already running:
    uvicorn api.main:app            # terminal 1
    streamlit run ui/app.py         # terminal 2

Edge-case IDs (E5-xx) refer to edge-case.md.
"""

from __future__ import annotations

import sys
from pathlib import Path

# `streamlit run ui/app.py` puts ui/ on the path, not the project root.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from core.config import get_settings  # noqa: E402
from ui.api_client import ApiClient, ApiError  # noqa: E402
from ui.formatting import (  # noqa: E402
    budget_option_label,
    cuisine_tags,
    escape_md,
    format_cost,
    format_rating,
    truncate,
)

NO_MATCH_TIPS = [
    "Try a nearby location",
    "Lower the minimum rating",
    "Pick a different budget",
    "Remove some cuisines",
]

st.set_page_config(page_title="Restaurant Finder · Bangalore", page_icon="🍽️", layout="centered")


# ---------------------------------------------------------------------------
# Data access (cached)
# ---------------------------------------------------------------------------

@st.cache_resource
def get_client() -> ApiClient:
    settings = get_settings()
    return ApiClient(settings.api_url, timeout=settings.ui_timeout_s)


@st.cache_data(ttl=300, show_spinner=False)  # E5-17: refreshed every 5 minutes
def load_metadata() -> dict:
    return get_client().metadata()  # errors are not cached, so "Try again" works


@st.cache_data(ttl=60, show_spinner=False)
def load_health() -> dict | None:
    try:
        return get_client().health()
    except ApiError:
        return None


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render_card(item: dict, show_missing_explanation: bool) -> None:
    with st.container(border=True):
        st.markdown(f"#### {item['rank']}. {escape_md(item['name'])}")
        st.caption(escape_md(cuisine_tags(item.get("cuisines") or [])))
        details = " · ".join([
            escape_md(format_rating(item.get("rating"), item.get("votes", 0))),
            escape_md(format_cost(item.get("cost_for_two"))),
            f"📍 {escape_md(item.get('location', ''))}",
        ])
        st.markdown(details)
        explanation = item.get("explanation")
        if explanation:
            st.markdown(f"💡 {escape_md(truncate(explanation))}")
        elif show_missing_explanation:
            st.caption("Added from the top-rated matches, so there's no AI explanation for this one.")


def render_results(request: dict, response: dict) -> None:
    recs = response.get("recommendations") or []
    source = response.get("source")

    if source == "none" or not recs:  # E5-07
        st.info(response.get("message") or "No restaurants match these preferences.")
        st.markdown("\n".join(f"- {tip}" for tip in NO_MATCH_TIPS))
        for note in response.get("notes") or []:
            st.caption(escape_md(note))
        return

    st.subheader("Recommendations")

    if source == "fallback":  # E5-08
        st.warning("AI explanations are unavailable right now (the AI service may be busy). "
                   "Showing the top-rated matches instead.", icon="⚠️")

    relaxed = response.get("relaxed_constraints") or []
    if relaxed:  # E5-09
        st.info("We loosened some filters to find enough matches:\n"
                + "\n".join(f"- {escape_md(r)}" for r in relaxed), icon="ℹ️")

    for note in response.get("notes") or []:
        st.caption(f"Note: {escape_md(note)}")

    if response.get("summary"):
        st.markdown(f"**✨ In short:** {escape_md(truncate(response['summary'], 600))}")

    wanted = request.get("top_k", len(recs))
    if len(recs) < wanted:  # E5-14
        st.caption(f"Only {len(recs)} match{'es' if len(recs) != 1 else ''} found.")

    for item in recs:
        render_card(item, show_missing_explanation=(source == "llm"))


def render_sidebar(meta: dict, health: dict | None) -> None:
    with st.sidebar:
        st.markdown("### About")
        st.markdown(
            f"Suggestions come from Zomato data for **{meta.get('restaurant_count', 0):,} restaurants "
            "in Bangalore**. Restaurants are filtered by your preferences, then an AI model ranks "
            "them and explains each pick."
        )
        if health is None:
            st.caption("API status unknown.")
        elif health.get("llm_configured"):
            st.caption(f"AI model: {escape_md(health.get('llm_model', ''))}")
        else:
            st.caption("AI explanations are switched off on the server, so results are sorted by "
                       "rating and votes.")
        st.caption("The free AI tier handles only a few requests a minute. If it's busy, you'll "
                   "still get results, just without explanations.")


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------

def main() -> None:
    st.title("🍽️ Find a restaurant in Bangalore")
    st.caption("Tell us what you're in the mood for, and get ranked suggestions with reasons.")

    try:
        meta = load_metadata()
    except ApiError as exc:  # E5-01
        st.error(exc.message)
        if st.button("Try again"):
            load_metadata.clear()
            st.rerun()
        st.stop()

    locations = meta.get("locations") or []
    tiers = meta.get("budget_tiers") or []
    if not locations or not tiers:  # E5-03
        st.warning("The server has no restaurant data to choose from. Rebuild the dataset and restart the API.")
        st.stop()

    render_sidebar(meta, load_health())
    tier_by_name = {t["tier"]: t for t in tiers}

    # The form keeps its values after submit and after errors (E5-02); one submit = one request (E5-05).
    with st.form("preferences"):
        location = st.selectbox("Location", options=locations, index=None,
                                placeholder="Choose a neighbourhood")
        budget = st.radio("Budget for two", options=list(tier_by_name),
                          format_func=lambda t: budget_option_label(tier_by_name[t]),
                          index=min(1, len(tiers) - 1))
        cuisines = st.multiselect("Cuisines (optional)", options=meta.get("cuisines") or [],
                                  format_func=str.title, placeholder="Any cuisine")
        col1, col2 = st.columns(2)
        with col1:
            min_rating = st.slider("Minimum rating", min_value=0.0, max_value=5.0, value=3.5, step=0.5,
                                   format="%.1f", help="0 includes new restaurants without a rating")
        with col2:
            top_k = st.slider("Number of results", min_value=3, max_value=10, value=5)
        extra = st.text_input("Anything else? (optional)", max_chars=300,
                              placeholder="family-friendly, quick service, date night…")
        submitted = st.form_submit_button("Find restaurants", type="primary", use_container_width=True)

    if submitted:
        if not location:  # E5-04
            st.warning("Please choose a location first.")
        else:
            request = {
                "location": location,
                "budget": budget,
                "cuisines": cuisines,
                "min_rating": min_rating,
                "additional_preferences": extra.strip(),
                "top_k": top_k,
            }
            with st.spinner("Finding restaurants and asking the AI to rank them…"):  # E5-06
                try:
                    st.session_state["result"] = (request, get_client().recommend(request))
                    st.session_state.pop("error", None)
                except ApiError as exc:  # E5-02
                    st.session_state["error"] = exc
                    st.session_state.pop("result", None)

    error: ApiError | None = st.session_state.get("error")
    if error is not None:
        st.error(error.message)
        for detail in error.details:
            st.caption(escape_md(detail))
    elif "result" in st.session_state:
        render_results(*st.session_state["result"])


main()
