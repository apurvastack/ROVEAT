"""Display helpers for the Streamlit app (E5-10..E5-15 in edge-case.md). No Streamlit import,
so they are easy to test."""

from __future__ import annotations

import re
from typing import Optional

MAX_EXPLANATION_CHARS = 400
MAX_CUISINE_TAGS = 5

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|>~$<])")


def escape_md(text: Optional[str]) -> str:
    """Show text literally in st.markdown: no accidental bold, links, headings or
    LaTeX from restaurant names, reviews or LLM output (E5-13)."""
    if not text:
        return ""
    return _MD_SPECIAL.sub(r"\\\1", str(text))


def format_inr(amount: Optional[int]) -> str:
    """Indian digit grouping: 1200 -> '₹1,200', 120000 -> '₹1,20,000' (E5-15)."""
    if amount is None:
        return ""
    digits = str(int(amount))
    if len(digits) <= 3:
        return f"₹{digits}"
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail])


def format_cost(cost: Optional[int]) -> str:
    """E5-11: unknown cost is said plainly, never shown as 'None'."""
    return f"{format_inr(cost)} for two" if cost else "Cost not available"


def format_votes(votes: int) -> str:
    return f"{votes:,} vote{'s' if votes != 1 else ''}"


def format_rating(rating: Optional[float], votes: int) -> str:
    """E5-10: unrated restaurants show as new, never 'None'."""
    if rating is None:
        return "New · not rated yet"
    return f"★ {rating:.1f} ({format_votes(votes)})"


def cuisine_tags(cuisines: list[str], limit: int = MAX_CUISINE_TAGS) -> str:
    """'North Indian · Chinese · +3 more' (E5-12)."""
    if not cuisines:
        return "Cuisine not listed"
    shown = [c.title() for c in cuisines[:limit]]
    extra = len(cuisines) - limit
    if extra > 0:
        shown.append(f"+{extra} more")
    return " · ".join(shown)


def truncate(text: Optional[str], limit: int = MAX_EXPLANATION_CHARS) -> str:
    """Cut very long text at a word boundary (E3-32, E5-12)."""
    if not text:
        return ""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-") + "…"


def budget_option_label(tier: dict) -> str:
    """'Medium · ₹301 – ₹700 for two'."""
    return f"{tier['tier'].title()} · {tier['label']}"
