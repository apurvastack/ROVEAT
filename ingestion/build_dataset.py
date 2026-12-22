"""Phase 1: build the cleaned restaurant dataset.

Loads the Zomato dataset from Hugging Face, cleans it, removes duplicate listings,
derives extra fields and writes data/restaurants.parquet.

Run from the project folder:
    python -m ingestion.build_dataset            # writes DATA_PATH from settings
    python -m ingestion.build_dataset --output /tmp/x.parquet

Edge-case IDs (E1-xx) refer to edge-case.md.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import pandas as pd

DATASET_ID = "ManikaSaini/zomato-restaurant-recommendation"
CITY = "Bangalore"  # E1-67: the dataset only covers Bangalore (checked in Phase 1 exploration)

# Raw column -> internal name. Kept in one place so a schema change is a one-line fix (E1-04).
REQUIRED_COLUMNS = {
    "name": "name",
    "address": "address",
    "location": "location",
    "cuisines": "cuisines",
    "rate": "rate",
    "votes": "votes",
    "approx_cost(for two people)": "cost",
}
OPTIONAL_COLUMNS = {
    "rest_type": "rest_type",
    "online_order": "online_order",
    "book_table": "book_table",
    "dish_liked": "dish_liked",
    "reviews_list": "reviews_list",
    "listed_in(type)": "listing_type",
    "listed_in(city)": "area",
}
# Large columns we never need (menu_item can be huge) are not loaded at all (E1-05).

MAX_SNIPPETS = 3
SNIPPET_MIN_CHARS = 40
SNIPPET_MAX_CHARS = 200
TAGS_REVIEW_LIMIT = 30  # reviews per restaurant scanned for tag keywords

OUTPUT_COLUMNS = [
    "id", "name", "location", "city", "areas", "address", "cuisines", "rest_type",
    "rating", "is_new", "votes", "cost_for_two", "budget_tier", "online_order",
    "book_table", "listing_types", "dish_liked", "tags", "review_snippets",
]


class SchemaError(Exception):
    """Raised when required columns are missing from the raw data."""


# ---------------------------------------------------------------------------
# Value parsers (each one unit-tested)
# ---------------------------------------------------------------------------

def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return False


def fix_text(value: Any) -> Any:
    """Repair text that was wrongly decoded, possibly several times (E1-37).

    The raw data has names like 'CafÃ\\x83Â\\x83...' that should read 'Café'.
    Leftover Windows-1252 characters (curly quotes) are converted too.
    """
    if not isinstance(value, str):
        return value
    text = value
    for _ in range(10):
        if not any(ch in text for ch in "ÃÂâ"):
            break
        try:
            repaired = text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        if repaired == text:
            break
        text = repaired
    # Map C1 control characters (\x80-\x9f) to their Windows-1252 meaning, e.g. \x92 -> ’
    if any("\x80" <= ch <= "\x9f" for ch in text):
        text = "".join(
            bytes([ord(ch)]).decode("cp1252", errors="ignore") if "\x80" <= ch <= "\x9f" else ch
            for ch in text
        )
    return text


def normalize_space(value: Any) -> Optional[str]:
    """Trim and collapse internal whitespace; empty becomes None."""
    if _is_missing(value):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


_RATING_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:/\s*5)?\s*$")


def parse_rating(value: Any) -> Optional[float]:
    """'4.1/5' -> 4.1. 'NEW', '-', empty, out of range or unparseable -> None (E1-10..E1-17)."""
    if _is_missing(value):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        match = _RATING_RE.match(str(value))
        if not match:
            return None
        number = float(match.group(1))
    if not 0 <= number <= 5:
        return None
    return round(number, 1)  # E2-33: avoid float comparison issues later


def is_new_rating(value: Any) -> bool:
    return isinstance(value, str) and value.strip().upper() == "NEW"


def parse_cost(value: Any) -> Optional[int]:
    """'1,200' -> 1200, '₹500' -> 500. Missing, zero or negative -> None (E1-20..E1-25)."""
    if _is_missing(value):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
    else:
        text = str(value).strip()
        if text.startswith("-"):
            return None
        digits = re.sub(r"[^\d]", "", text.split(".")[0])
        if not digits:
            return None
        number = int(digits)
    return number if number > 0 else None


def parse_votes(value: Any) -> int:
    """Votes as a non-negative int; anything invalid becomes 0 (E1-41)."""
    if _is_missing(value):
        return 0
    try:
        number = int(float(str(value).replace(",", "").strip()))
    except ValueError:
        return 0
    return max(number, 0)


def split_list(value: Any) -> list[str]:
    """'North Indian,  chinese ' -> ['north indian', 'chinese'], deduplicated, order kept (E1-30..E1-32)."""
    if _is_missing(value):
        return []
    items: list[str] = []
    for part in str(value).split(","):
        item = re.sub(r"\s+", " ", part).strip().lower()
        if item and item not in items:
            items.append(item)
    return items


def split_cuisines(value: Any) -> list[str]:
    return split_list(value)


def to_bool(value: Any) -> bool:
    """'Yes'/'yes' -> True; anything else -> False (E1-40)."""
    return isinstance(value, str) and value.strip().lower() == "yes"


def budget_tier(cost: Optional[int], low_max: int, medium_max: int) -> Optional[str]:
    """Boundaries are inclusive: cost == low_max is 'low' (E1-65). Unknown cost -> None."""
    if cost is None or _is_missing(cost):
        return None
    if cost <= low_max:
        return "low"
    if cost <= medium_max:
        return "medium"
    return "high"


def make_id(name: str, address: str) -> str:
    """Stable 12-hex-character ID from the normalized name and address (E1-64, E1-68)."""
    key = f"{_dedup_key(name)}|{_dedup_key(address)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Reviews and tags
# ---------------------------------------------------------------------------

def parse_reviews(value: Any) -> list[str]:
    """Parse the stringified list of (rating, text) tuples into clean review texts.

    Malformed input returns [] (E1-50, E1-51). The 'RATED' prefix is removed (E1-52).
    """
    if _is_missing(value):
        return []
    text = str(value).strip()
    if not text or text == "[]":
        return []
    try:
        parsed = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return []
    if not isinstance(parsed, (list, tuple)):
        return []
    reviews: list[str] = []
    for item in parsed:
        body = item[1] if isinstance(item, (list, tuple)) and len(item) >= 2 else item
        if not isinstance(body, str):
            continue
        body = fix_text(body)
        body = re.sub(r"^\s*RATED\s*", "", body)
        body = re.sub(r"\s+", " ", body).strip()
        if body:
            reviews.append(body)
    return reviews


def truncate_at_word(text: str, limit: int = SNIPPET_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…"


def pick_snippets(reviews: list[str], k: int = MAX_SNIPPETS) -> list[str]:
    """Pick up to k short but useful reviews, cut to ~200 characters (E1-53).

    Reviews under SNIPPET_MIN_CHARS (e.g. 'Good') are skipped. Shorter reviews are
    preferred because they fit the prompt budget; duplicates are removed.
    """
    seen: set[str] = set()
    useful: list[str] = []
    for review in reviews:
        if len(review) < SNIPPET_MIN_CHARS:
            continue
        key = review.lower()
        if key in seen:
            continue
        seen.add(key)
        useful.append(review)
    useful.sort(key=len)
    return [truncate_at_word(r) for r in useful[:k]]


# Tag rules live here so they are easy to read and change (implementation plan, Phase 1 step 3).
# Each tag fires if ANY of its conditions match. Review keyword matching is simple on purpose;
# false positives like "not family friendly" are accepted in v1 (E1-56) because the LLM
# also sees review snippets.
_FAMILY_REVIEW_RE = re.compile(r"\b(family|families|kids|children|child[- ]friendly)\b", re.I)
_QUICK_REVIEW_RE = re.compile(
    r"\b(quick|fast|prompt|speedy) (service|delivery)\b|\bserved (quickly|fast|promptly)\b", re.I
)

TAG_RULES = {
    "family_friendly": {
        "rest_type_any": ["casual dining", "family"],
        "review_regex": _FAMILY_REVIEW_RE,
    },
    "quick_service": {
        "rest_type_any": ["quick bites", "food court", "takeaway"],
        "review_regex": _QUICK_REVIEW_RE,
    },
    "delivery": {
        "flag": "online_order",
        "listing_types_any": ["delivery"],
        "rest_type_any": ["delivery"],
    },
    "table_booking": {"flag": "book_table"},
    "cafe": {"rest_type_any": ["cafe"], "listing_types_any": ["cafes"]},
    "bar": {
        "rest_type_any": ["bar", "pub", "lounge", "microbrewery", "club"],
        "listing_types_any": ["pubs and bars", "drinks & nightlife"],
    },
    "buffet": {"listing_types_any": ["buffet"]},
    "desserts": {
        "rest_type_any": ["dessert parlor", "bakery", "sweet shop", "confectionery"],
        "listing_types_any": ["desserts"],
    },
}


def derive_tags(
    rest_type: Optional[str],
    listing_types: Iterable[str],
    online_order: bool,
    book_table: bool,
    reviews: Iterable[str],
) -> list[str]:
    """Return the sorted list of tags whose rule matches (E1-57: may be empty)."""
    rest_text = rest_type if isinstance(rest_type, str) else ""  # None or NaN -> no rest type
    rest_parts = [p.strip().lower() for p in rest_text.split(",") if p.strip()]
    listing = {str(t).strip().lower() for t in listing_types}
    review_text = " ".join(list(reviews)[:TAGS_REVIEW_LIMIT])
    flags = {"online_order": online_order, "book_table": book_table}

    tags = []
    for tag, rule in TAG_RULES.items():
        matched = (
            ("flag" in rule and flags[rule["flag"]])
            or any(part in rule.get("rest_type_any", []) for part in rest_parts)
            or bool(listing & set(rule.get("listing_types_any", [])))
            or ("review_regex" in rule and bool(review_text) and bool(rule["review_regex"].search(review_text)))
        )
        if matched:
            tags.append(tag)
    return sorted(tags)


# ---------------------------------------------------------------------------
# Pipeline steps
# ---------------------------------------------------------------------------

def load_raw() -> pd.DataFrame:
    """Download (or read from the Hugging Face cache) only the columns we need."""
    from datasets import load_dataset  # imported here so tests don't need network or HF

    dataset = load_dataset(DATASET_ID)
    # E1-03: combine every split (currently only 'train').
    frames = []
    for split_name, split in dataset.items():
        wanted = [c for c in list(REQUIRED_COLUMNS) + list(OPTIONAL_COLUMNS) if c in split.column_names]
        frames.append(split.select_columns(wanted).to_pandas())
        print(f"Loaded split '{split_name}': {split.num_rows} rows")
    return pd.concat(frames, ignore_index=True)


def check_columns(df: pd.DataFrame) -> list[str]:
    """Fail on missing required columns; return warnings for missing optional ones (E1-04)."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaError(f"Dataset is missing required columns: {missing}. "
                          f"Found: {list(df.columns)}")
    return [f"Optional column '{c}' missing; using empty values" for c in OPTIONAL_COLUMNS
            if c not in df.columns]


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Rename columns, repair and parse values, drop rows without a name or location."""
    for warning in check_columns(df):
        print(f"WARNING: {warning}")

    mapping = {**REQUIRED_COLUMNS, **OPTIONAL_COLUMNS}
    out = df.rename(columns=mapping).copy()
    for internal in OPTIONAL_COLUMNS.values():
        if internal not in out.columns:
            out[internal] = None

    for col in ["name", "address", "location", "rest_type", "area", "listing_type"]:
        out[col] = out[col].map(fix_text).map(normalize_space)

    out["is_new"] = out["rate"].map(is_new_rating)
    out["rating"] = out["rate"].map(parse_rating)
    out["cost_for_two"] = out["cost"].map(parse_cost).astype("Int64")
    out["votes"] = out["votes"].map(parse_votes).astype("int64")
    out["cuisines"] = out["cuisines"].map(split_cuisines)
    out["dish_liked"] = out["dish_liked"].map(lambda v: [fix_text(d) for d in split_list(v)])
    out["online_order"] = out["online_order"].map(to_bool)
    out["book_table"] = out["book_table"].map(to_bool)

    # E1-34, E1-35: name and location are required.
    out = out[out["name"].notna() & out["location"].notna()].copy()
    return out.drop(columns=["rate", "cost"])


def _dedup_key(value: Any) -> str:
    """Lowercase, collapse spaces, drop punctuation, for comparing names and addresses (E1-63)."""
    text = (normalize_space(fix_text(value)) or "").lower()
    return re.sub(r"[^\w ]", "", text).strip()


def deduplicate(df: pd.DataFrame) -> pd.DataFrame:
    """One row per (name, address); keep the row with the most votes (E1-60..E1-63).

    All listing types and search areas from the duplicate rows are merged into
    'listing_types' and 'areas'. Chains (same name, different address) stay separate.
    """
    work = df.copy()
    work["_key"] = work["name"].map(_dedup_key) + "|" + work["address"].map(_dedup_key)

    def collect(values: pd.Series) -> list[str]:
        return sorted({v for v in values if isinstance(v, str) and v})

    merged = work.groupby("_key").agg(
        listing_types=("listing_type", collect),
        areas=("area", collect),
    )
    # Most votes first; stable tie-break on name so the result is deterministic (E1-68).
    best = (work.sort_values(["_key", "votes", "name"], ascending=[True, False, True], kind="mergesort")
                .drop_duplicates("_key", keep="first")
                .set_index("_key"))
    best = best.drop(columns=["listing_type", "area"]).join(merged)
    return best.reset_index(drop=True)


def derive_fields(df: pd.DataFrame, low_max: int, medium_max: int) -> pd.DataFrame:
    """Add id, city, budget_tier, review_snippets and tags; return the final columns."""
    out = df.copy()
    out["id"] = [make_id(n, a) for n, a in zip(out["name"], out["address"])]
    out["city"] = CITY
    out["budget_tier"] = [
        budget_tier(None if pd.isna(c) else int(c), low_max, medium_max) for c in out["cost_for_two"]
    ]

    reviews = out["reviews_list"].map(parse_reviews)
    out["review_snippets"] = reviews.map(pick_snippets)
    out["tags"] = [
        derive_tags(rt, lt, oo, bt, rv)
        for rt, lt, oo, bt, rv in zip(
            out["rest_type"], out["listing_types"], out["online_order"], out["book_table"], reviews
        )
    ]

    # E1-64: IDs must be unique.
    dupes = out["id"][out["id"].duplicated()]
    if not dupes.empty:
        raise ValueError(f"Duplicate restaurant IDs generated: {dupes.tolist()[:5]}")

    out = out[OUTPUT_COLUMNS].sort_values("id", kind="mergesort").reset_index(drop=True)
    return out


def save(df: pd.DataFrame, path: Path) -> None:
    """Write via a temporary file and rename, so a crash never leaves a broken file (E1-06)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def summarize(raw_rows: int, cleaned: pd.DataFrame, final: pd.DataFrame) -> str:
    tiers = final["budget_tier"].value_counts(dropna=False)
    tag_counts = final["tags"].explode().value_counts()
    lines = [
        f"Rows in:              {raw_rows}",
        f"After cleaning:       {len(cleaned)} ({raw_rows - len(cleaned)} dropped: no name or location)",
        f"After deduplication:  {len(final)} restaurants",
        f"Locations:            {final['location'].nunique()}",
        f"Cuisines:             {final['cuisines'].explode().nunique()}",
        f"Rated:                {final['rating'].notna().sum()}  "
        f"(new: {int(final['is_new'].sum())}, no rating: {final['rating'].isna().sum()})",
        f"Cost known:           {final['cost_for_two'].notna().sum()}  "
        f"(unknown: {final['cost_for_two'].isna().sum()})",
        "Budget tiers:         " + ", ".join(f"{k}={v}" for k, v in tiers.items()),
        f"With review snippets: {(final['review_snippets'].map(len) > 0).sum()}",
        "Tags:                 " + ", ".join(f"{k}={v}" for k, v in tag_counts.items()),
    ]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    from core.config import get_settings

    parser = argparse.ArgumentParser(description="Build the cleaned restaurant dataset.")
    parser.add_argument("--output", type=Path, help="Output Parquet path (default: DATA_PATH)")
    args = parser.parse_args(argv)

    settings = get_settings()
    output = args.output or settings.resolved_data_path
    started = time.perf_counter()

    try:
        raw = load_raw()
    except Exception as exc:  # E1-01, E1-02: network down, dataset moved or private
        print(f"FAILED to load '{DATASET_ID}' from Hugging Face: {exc}\n"
              f"No changes were made to {output}.")
        return 1

    try:
        cleaned = clean(raw)
    except SchemaError as exc:
        print(f"FAILED: {exc}")
        return 1

    final = derive_fields(deduplicate(cleaned), settings.budget_low_max, settings.budget_medium_max)
    save(final, output)

    print(summarize(len(raw), cleaned, final))
    print(f"Budget thresholds:    low <= {settings.budget_low_max} < medium <= "
          f"{settings.budget_medium_max} < high")
    print(f"Wrote {output} in {time.perf_counter() - started:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
