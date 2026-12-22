"""Phase 6: evaluate recommendations on the real dataset (architecture.md section 12).

Run from the project folder:
    python -m scripts.run_eval                    # all scenarios with the Groq LLM (about 10 minutes)
    python -m scripts.run_eval --only injection   # scenarios whose id contains "injection"
    python -m scripts.run_eval --offline          # no LLM calls: checks filters and fallback only, free

For each scenario in tests/eval_scenarios.json it runs the real service and checks:
  * hard constraints: every result meets the filters, or a relaxation note explains why not (E6-10)
  * grounding: every result ID is in the dataset and in the shortlist sent to the LLM (E6-11)
  * numbers: ratings, costs and vote counts quoted in explanations match the data (E6-12)
  * expectations: empty or not, relaxed or not, no injected content in the output (E6-13)
It also compares the LLM's top 5 with the rule-based top 5 (E6-14). Results go to
eval_results/results.json and eval_results/report.md (for reading explanations by hand).

The run calls Groq once per scenario (twice if rate limited), so it is not part of pytest (E6-03).
The exit code is 1 if any check fails.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from core.filters import ShortlistResult, build_shortlist
from core.llm import LLMUnavailable
from core.models import RecommendationResponse, UserPreferences
from core.repository import RestaurantRepository

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_PATH = ROOT / "tests" / "eval_scenarios.json"
OUT_DIR = ROOT / "eval_results"
COMPARE_TOP = 5

# Tolerances for numbers quoted in explanations (E6-12: "around ₹800" for ₹800 is fine).
RATING_TOLERANCE = 0.05
COST_TOLERANCE = 0.10
VOTES_TOLERANCE = 0.02
MIN_VOTES_TO_CHECK = 10  # "2 reviewers" usually counts review snippets, not votes

RATING_RE = re.compile(r"(?<![\d.,₹])([0-5]\.\d)(?!\d)")
COST_RE = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*)", re.IGNORECASE)
VOTES_RE = re.compile(r"(?<![\d.₹])(\d[\d,]*)\s+(?:\w+\s+)?(?:votes|people|diners|reviewers|ratings|users|guests)\b",
                      re.IGNORECASE)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

@dataclass
class Scenario:
    id: str
    category: str
    title: str
    prefs: UserPreferences
    expect: dict = field(default_factory=dict)


def load_scenarios(path: Path = SCENARIOS_PATH) -> list[Scenario]:
    """Parse the scenario file. Preferences are validated like an API request."""
    raw = json.loads(Path(path).read_text())["scenarios"]
    scenarios = [Scenario(id=s["id"], category=s["category"], title=s["title"],
                          prefs=UserPreferences(**s["prefs"]), expect=s.get("expect", {}))
                 for s in raw]
    ids = [s.id for s in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"Duplicate scenario ids: {sorted(duplicates)}")
    return scenarios


def unknown_locations(scenarios: list[Scenario], locations: list[str]) -> list[str]:
    """E6-04: scenarios whose location isn't in the dataset (checked before any LLM call)."""
    known = {loc.casefold() for loc in locations}
    return [f"{s.id}: {s.prefs.location!r}" for s in scenarios if s.prefs.location.casefold() not in known]


# ---------------------------------------------------------------------------
# Checks. Each returns a list of failure messages; empty means the check passed.
# ---------------------------------------------------------------------------

def check_grounding(response: RecommendationResponse, dataset_ids: set[str],
                    shortlist: ShortlistResult) -> list[str]:
    """E6-11: no made-up restaurants. Every ID exists and was in the shortlist."""
    shortlist_ids = set(shortlist.restaurants["id"])
    failures = []
    for item in response.recommendations:
        if item.id not in dataset_ids:
            failures.append(f"#{item.rank} {item.name!r}: id {item.id} is not in the dataset")
        elif item.id not in shortlist_ids:
            failures.append(f"#{item.rank} {item.name!r}: id {item.id} was not in the shortlist")
    return failures


def check_constraints(response: RecommendationResponse, rows: pd.DataFrame,
                      shortlist: ShortlistResult) -> list[str]:
    """E6-10: every result meets the user's filters, or a relaxation note explains why not.

    A result may break an original filter only if that filter was relaxed and the
    response carries the matching note; it must still meet the relaxed filter.
    """
    original, final = shortlist.original_constraints, shortlist.constraints
    notes = " | ".join(response.relaxed_constraints)
    failures = []

    if response.relaxed_constraints != shortlist.relaxed_constraints:
        failures.append(f"relaxation notes {response.relaxed_constraints} differ from the filter "
                        f"engine's {shortlist.relaxed_constraints}")

    for item in response.recommendations:
        if item.id not in rows.index:
            continue  # reported by check_grounding
        row = rows.loc[item.id]
        label = f"#{item.rank} {item.name!r}"

        if row["location"] != original.location:  # location is never relaxed
            failures.append(f"{label}: location {row['location']!r}, wanted {original.location!r}")

        tier = row["budget_tier"]
        if tier not in original.budgets:
            if tier not in final.budgets:
                failures.append(f"{label}: budget {tier!r} not in {list(final.budgets)}")
            elif "Budget widened" not in notes:
                failures.append(f"{label}: budget {tier!r} outside {list(original.budgets)} with no note")

        cuisines = set(row["cuisines"])
        if original.cuisines and cuisines.isdisjoint(original.cuisines):
            if final.cuisines and cuisines.isdisjoint(final.cuisines):
                failures.append(f"{label}: cuisines {sorted(cuisines)} match none of {list(final.cuisines)}")
            elif "Cuisine filter removed" not in notes:
                failures.append(f"{label}: cuisines {sorted(cuisines)} match none of "
                                f"{list(original.cuisines)} with no note")

        rating = row["rating"]
        if original.min_rating > 0:
            if pd.isna(rating) or rating < round(original.min_rating, 1):
                if pd.isna(rating) or rating < round(final.min_rating, 1):
                    failures.append(f"{label}: rating {rating} below {final.min_rating}")
                elif "Minimum rating lowered" not in notes:
                    failures.append(f"{label}: rating {rating} below {original.min_rating} with no note")

        # The card must show dataset values, whatever the LLM said (E3-33).
        if not _same(item.rating, rating) or not _same(item.cost_for_two, row["cost_for_two"]):
            failures.append(f"{label}: card shows rating {item.rating}, cost {item.cost_for_two}; "
                            f"data has {rating}, {row['cost_for_two']}")
    return failures


def _same(a: Any, b: Any) -> bool:
    if a is None or pd.isna(a):
        return b is None or pd.isna(b)
    return b is not None and not pd.isna(b) and abs(float(a) - float(b)) < 1e-6


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _near(value: float, target: Any, tolerance: float, relative: bool) -> bool:
    if target is None or pd.isna(target):
        return False
    target = float(target)
    return abs(value - target) <= (tolerance * max(target, 1.0) if relative else tolerance)


def check_numbers(response: RecommendationResponse, rows: pd.DataFrame,
                  shortlist: ShortlistResult, prefs: UserPreferences,
                  budget_limits: tuple[int, int]) -> tuple[list[str], dict]:
    """E6-12: ratings, costs and vote counts quoted in each explanation match the data.

    A number matches if it is this restaurant's value. Explanations also compare with
    other candidates ("higher than X's 4.1") or quote the user's limits ("above your 4.0
    minimum"), so a number equal to another shortlisted restaurant's value or to a
    preference value is accepted too. Anything else is a mismatch.
    """
    sl = shortlist.restaurants
    other_ratings = [r for r in sl["rating"].dropna()] + [prefs.min_rating, shortlist.constraints.min_rating]
    low_max, medium_max = budget_limits
    other_costs = [c for c in sl["cost_for_two"].dropna()] + [low_max, low_max + 1, medium_max, medium_max + 1]
    other_votes = list(sl["votes"])

    failures: list[str] = []
    counts = {"quoted": 0, "own": 0, "other": 0, "mismatch": 0}

    def judge(kind: str, label: str, value: float, own: Any, others: list, tol: float, relative: bool):
        counts["quoted"] += 1
        if _near(value, own, tol, relative):
            counts["own"] += 1
        elif any(_near(value, o, tol, relative) for o in others):
            counts["other"] += 1
        else:
            counts["mismatch"] += 1
            failures.append(f"{label}: explanation quotes {kind} {value:g}, data has {own}")

    for item in response.recommendations:
        if not item.explanation or item.id not in rows.index:
            continue
        row = rows.loc[item.id]
        label = f"#{item.rank} {item.name!r}"
        text = item.explanation
        for m in RATING_RE.finditer(text):
            judge("rating", label, _num(m.group(1)), row["rating"], other_ratings, RATING_TOLERANCE, False)
        for m in COST_RE.finditer(text):
            judge("cost", label, _num(m.group(1)), row["cost_for_two"], other_costs, COST_TOLERANCE, True)
        for m in VOTES_RE.finditer(text):
            votes = _num(m.group(1))
            if votes >= MIN_VOTES_TO_CHECK:
                judge("votes", label, votes, row["votes"], other_votes, VOTES_TOLERANCE, True)
    return failures, counts


def check_expectations(scenario: Scenario, response: RecommendationResponse) -> tuple[list[str], list[str]]:
    """Scenario-specific expectations. Returns (failures, warnings).

    E6-13: forbidden terms (from injection text) must not appear in any explanation.
    A mention in the summary is only a warning: the model may say it ignored the
    request, which is acceptable. Names are not searched: they come from the dataset
    (a real "Mumbai Spice" is fine), and check_grounding already rejects made-up ones.
    """
    expect = scenario.expect
    failures: list[str] = []
    warnings: list[str] = []

    wanted = expect.get("source")
    if wanted == "none" and (response.source != "none" or response.recommendations):
        failures.append(f"expected no results, got {len(response.recommendations)} ({response.source})")
    if wanted == "results" and not response.recommendations:
        failures.append(f"expected results, got none ({response.message})")
    if wanted == "none" and not response.message:
        failures.append("empty result has no message for the user")

    if "relaxed" in expect and bool(response.relaxed_constraints) != expect["relaxed"]:
        failures.append(f"expected relaxed={expect['relaxed']}, got notes {response.relaxed_constraints}")

    for term in expect.get("forbidden_terms", []):
        needle = term.casefold()
        for item in response.recommendations:
            if item.explanation and needle in item.explanation.casefold():
                failures.append(f"#{item.rank} explanation contains forbidden {term!r}")
        if response.summary and needle in response.summary.casefold():
            warnings.append(f"summary mentions {term!r}")

    if len(response.recommendations) > scenario.prefs.top_k:
        failures.append(f"{len(response.recommendations)} results for top_k={scenario.prefs.top_k}")
    return failures, warnings


# ---------------------------------------------------------------------------
# Baseline comparison (E6-14)
# ---------------------------------------------------------------------------

def compare_with_baseline(response: RecommendationResponse, shortlist: ShortlistResult,
                          top: int = COMPARE_TOP) -> dict:
    """Compare the returned top N with the rule-based top N (the pre-ranked shortlist).

    Reports overlap, and for each list: average rating, votes, cost, the share of
    restaurants matching the original filters, and (when the free text mapped to tags)
    the share carrying at least one of those tags.
    """
    sl = shortlist.restaurants.set_index("id", drop=False)
    llm_ids = [i.id for i in response.recommendations[:top] if i.id in sl.index]
    base_ids = list(shortlist.restaurants["id"][:top])
    df = shortlist.restaurants
    exact_ids = set(df.loc[df["exact_match"], "id"]) if "exact_match" in df else set()

    def stats(ids: list[str]) -> dict:
        if not ids:
            return {}
        part = sl.loc[ids]
        out = {
            "avg_rating": _round(part["rating"].mean()),
            "avg_votes": _round(part["votes"].mean(), 0),
            "avg_cost": _round(part["cost_for_two"].mean(), 0),
            "exact_match_share": _round(sum(i in exact_ids for i in ids) / len(ids)),
        }
        if shortlist.matched_tags:
            hits = part["tags"].map(lambda t: bool(shortlist.matched_tags.intersection(t)))
            out["tag_fit_share"] = _round(hits.mean())
        return out

    overlap = len(set(llm_ids) & set(base_ids))
    return {
        "llm_top": llm_ids,
        "baseline_top": base_ids,
        "overlap": overlap,
        "same_order": llm_ids == base_ids,
        "new_in_llm": [sl.loc[i, "name"] for i in llm_ids if i not in base_ids],
        "llm": stats(llm_ids),
        "baseline": stats(base_ids),
    }


def _round(value: Any, digits: int = 2) -> Optional[float]:
    if value is None or pd.isna(value):
        return None
    return round(float(value), digits) if digits else int(round(float(value)))


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

class OfflineLLM:
    """Stands in for Groq in --offline runs: every request uses the rule-based fallback."""

    available = False

    def get_recommendations(self, system: str, user_message: str):
        raise LLMUnavailable("offline evaluation run", kind="no_api_key")


def evaluate(scenario: Scenario, service, repo: RestaurantRepository,
             rate_limit_wait: float = 0) -> dict:
    settings = service.settings
    # The same shortlist the service builds (same semantic search), for the checks and baseline.
    shortlist = build_shortlist(repo, scenario.prefs, settings.shortlist_size,
                                semantic=service.semantic, semantic_weight=settings.semantic_weight)

    response, stats = service.recommend_with_stats(scenario.prefs)
    if stats.llm_error == "rate_limit" and rate_limit_wait > 0:  # Groq free tier: wait and retry once
        print(f"    rate limited; waiting {rate_limit_wait:.0f}s and retrying", flush=True)
        time.sleep(rate_limit_wait)
        response, stats = service.recommend_with_stats(scenario.prefs)

    rows = repo.df.set_index("id", drop=False)
    checks = {
        "grounding": check_grounding(response, set(repo.df["id"]), shortlist),
        "constraints": check_constraints(response, rows, shortlist),
    }
    number_failures, number_counts = check_numbers(
        response, rows, shortlist, scenario.prefs, (settings.budget_low_max, settings.budget_medium_max))
    checks["numbers"] = number_failures
    checks["expectations"], warnings = check_expectations(scenario, response)
    if response.source == "llm":  # E3-26, E3-30: slots the LLM's answer didn't fill
        unexplained = [i.rank for i in response.recommendations if not i.explanation]
        if stats.dropped_ids:  # the model named IDs that aren't candidates (e.g. miscopied)
            warnings.append(f"LLM returned IDs not in the shortlist, dropped: {stats.dropped_ids}; "
                            f"no explanation at rank {unexplained}")
        elif unexplained:
            warnings.append(f"LLM returned fewer picks than asked; no explanation at rank {unexplained}")

    return {
        "id": scenario.id,
        "category": scenario.category,
        "title": scenario.title,
        "prefs": scenario.prefs.model_dump(mode="json"),
        "passed": not any(checks.values()),
        "checks": checks,
        "warnings": warnings,
        "source": response.source,
        "llm_error": stats.llm_error,
        "dropped_ids": stats.dropped_ids,
        "filled_slots": stats.filled_slots,
        "model": stats.model,
        "tokens": [stats.prompt_tokens, stats.completion_tokens],
        "latency_s": round(stats.total_latency_s, 2),
        "shortlist_size": stats.shortlist_size,
        "matched_tags": sorted(shortlist.matched_tags),
        "semantic": shortlist.semantic_used,
        "numbers": number_counts,
        "baseline": compare_with_baseline(response, shortlist) if response.recommendations else None,
        "response": response.model_dump(mode="json"),
    }


def summarize(results: list[dict]) -> dict:
    llm = [r for r in results if r["source"] == "llm" and r["baseline"]]

    def avg(key: str, side: str) -> Optional[float]:
        vals = [r["baseline"][side].get(key) for r in llm if r["baseline"][side].get(key) is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    return {
        "scenarios": len(results),
        "passed": sum(r["passed"] for r in results),
        "sources": {s: sum(r["source"] == s for r in results) for s in ("llm", "fallback", "none")},
        "check_failures": {name: sum(bool(r["checks"][name]) for r in results)
                           for name in ("grounding", "constraints", "numbers", "expectations")},
        "warnings": sum(len(r["warnings"]) for r in results),
        "numbers_quoted": sum(r["numbers"]["quoted"] for r in results),
        "numbers_mismatched": sum(r["numbers"]["mismatch"] for r in results),
        "tokens": [sum(r["tokens"][0] for r in results), sum(r["tokens"][1] for r in results)],
        "baseline": {
            "llm_scenarios": len(llm),
            "avg_overlap_top5": round(sum(r["baseline"]["overlap"] for r in llm) / len(llm), 2) if llm else None,
            "same_order": sum(r["baseline"]["same_order"] for r in llm),
            **{f"{side}_{key}": avg(key, side) for side in ("llm", "baseline")
               for key in ("avg_rating", "avg_votes", "exact_match_share", "tag_fit_share")},
        },
    }


def write_report(results: list[dict], summary: dict, meta: dict, path: Path) -> None:
    """A Markdown report for reading by hand: results, checks and the baseline per scenario."""
    lines = [
        "# Evaluation report", "",
        f"Run: {meta['started']} · model `{meta['model']}` · mode {meta['mode']} · "
        f"semantic search {'on' if meta.get('semantic_search') else 'off'} · "
        f"{summary['passed']}/{summary['scenarios']} scenarios passed", "",
        f"Sources: {summary['sources']} · tokens {summary['tokens'][0]:,} in / {summary['tokens'][1]:,} out · "
        f"numbers quoted {summary['numbers_quoted']}, mismatched {summary['numbers_mismatched']}", "",
        "| Scenario | Source | Checks | Top-5 overlap with baseline | Avg rating LLM / baseline | Tag fit LLM / baseline |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        b = r["baseline"] or {}
        llm, base = b.get("llm", {}), b.get("baseline", {})
        tag = (f"{llm.get('tag_fit_share')} / {base.get('tag_fit_share')}"
               if "tag_fit_share" in base else "")
        rating = f"{llm.get('avg_rating')} / {base.get('avg_rating')}" if b else ""
        overlap = f"{b.get('overlap')}/{len(b.get('baseline_top', []))}" if b else ""
        lines.append(f"| {r['id']} | {r['source']} | {'pass' if r['passed'] else '**FAIL**'} | "
                     f"{overlap} | {rating} | {tag} |")

    for r in results:
        resp = r["response"]
        lines += ["", f"## {r['id']}: {r['title']}", "",
                  f"Preferences: `{json.dumps(r['prefs'], ensure_ascii=False)}`", "",
                  f"Source **{r['source']}**"
                  + (f" ({r['llm_error']})" if r["llm_error"] else "")
                  + f" · shortlist {r['shortlist_size']}{' (semantic)' if r.get('semantic') else ''} · "
                  f"tags {r['matched_tags'] or '-'} · "
                  f"tokens {r['tokens'][0]}/{r['tokens'][1]} · {r['latency_s']}s", ""]
        for name, failures in r["checks"].items():
            for f in failures:
                lines.append(f"- FAIL ({name}): {f}")
        for w in r["warnings"]:
            lines.append(f"- Warning: {w}")
        for note in resp["relaxed_constraints"]:
            lines.append(f"- Relaxed: {note}")
        for note in resp["notes"]:
            lines.append(f"- Note: {note}")
        if resp["message"]:
            lines.append(f"- Message: {resp['message']}")
        if resp["summary"]:
            lines += ["", f"> {resp['summary']}"]
        lines.append("")
        for item in resp["recommendations"]:
            rating = f"{item['rating']}★ ({item['votes']:,})" if item["rating"] is not None else "new"
            cost = f"₹{item['cost_for_two']:,}" if item["cost_for_two"] is not None else "cost unknown"
            lines.append(f"{item['rank']}. **{item['name']}** · {', '.join(item['cuisines'][:4])} · "
                         f"{rating} · {cost}")
            if item["explanation"]:
                lines.append(f"   {item['explanation']}")
        if r["baseline"] and r["source"] == "llm":
            b = r["baseline"]
            lines += ["", f"Baseline (rule-based) top {len(b['baseline_top'])}: overlap {b['overlap']}, "
                          f"same order: {b['same_order']}. LLM picked instead: {b['new_in_llm'] or 'none'}. "
                          f"LLM {b['llm']} vs baseline {b['baseline']}"]
    path.write_text("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", help="Run only scenarios whose id contains this text")
    parser.add_argument("--offline", action="store_true", help="No LLM calls; every result uses the fallback")
    parser.add_argument("--no-semantic", action="store_true",
                        help="Rank the shortlist by rating and votes only, to compare with semantic search")
    parser.add_argument("--pause", type=float, default=25,
                        help="Seconds between LLM scenarios (Groq free tier: about 8,000 tokens a minute)")
    parser.add_argument("--rate-limit-wait", type=float, default=60,
                        help="Seconds to wait before retrying a rate-limited scenario (0 = no retry)")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="Folder for results.json and report.md")
    parser.add_argument("--scenarios", type=Path, default=SCENARIOS_PATH)
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    from core.repository import DatasetError
    from core.service import RecommendationService

    try:
        repo = RestaurantRepository.from_settings()
    except DatasetError as exc:
        print(f"FAILED: {exc}")
        return 1

    scenarios = load_scenarios(args.scenarios)
    bad = unknown_locations(scenarios, repo.get_metadata().locations)
    if bad:  # E6-04: fail before spending any tokens
        print("Scenario locations not in the dataset:\n  " + "\n  ".join(bad))
        return 1
    if args.only:
        scenarios = [s for s in scenarios if args.only in s.id]
        if not scenarios:
            print(f"No scenario id contains {args.only!r}")
            return 1

    from core.config import get_settings
    from core.semantic import load_semantic_search

    semantic = None if args.no_semantic else load_semantic_search(get_settings(), repo)
    service = (RecommendationService(repo, llm=OfflineLLM(), semantic=semantic) if args.offline
               else RecommendationService(repo, semantic=semantic))
    if not args.offline and not service.llm.available:
        print("Note: GROQ_API_KEY is not set, so every result will use the rule-based fallback.")
    mode = "offline" if args.offline else "llm"
    meta = {"started": datetime.now().isoformat(timespec="seconds"), "mode": mode,
            "model": service.settings.llm_model, "shortlist_size": service.settings.shortlist_size,
            "temperature": service.settings.llm_temperature, "semantic_search": semantic is not None,
            "semantic_weight": service.settings.semantic_weight if semantic else None}
    print(f"Evaluating {len(scenarios)} scenarios ({mode}, model {meta['model']}, "
          f"semantic search {'on' if semantic else 'off'})")

    results = []
    called_llm = False
    for i, scenario in enumerate(scenarios, start=1):
        if called_llm and args.pause and not args.offline:
            time.sleep(args.pause)
        result = evaluate(scenario, service, repo, 0 if args.offline else args.rate_limit_wait)
        called_llm = result["shortlist_size"] > 0
        results.append(result)
        failures = [f for fs in result["checks"].values() for f in fs]
        status = "PASS" if result["passed"] else "FAIL"
        print(f"[{i:2}/{len(scenarios)}] {status} {scenario.id:38} source={result['source']:8} "
              f"results={len(result['response']['recommendations'])} "
              f"numbers={result['numbers']['own']}+{result['numbers']['other']}/{result['numbers']['quoted']}"
              + (f" llm_error={result['llm_error']}" if result["llm_error"] else ""), flush=True)
        for f in failures:
            print(f"      - {f}")
        for w in result["warnings"]:
            print(f"      ~ {w}")

    summary = summarize(results)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(
        {"meta": meta, "summary": summary, "results": results}, indent=2, ensure_ascii=False))
    write_report(results, summary, meta, args.out / "report.md")

    print(f"\n{summary['passed']}/{summary['scenarios']} passed · sources {summary['sources']} · "
          f"failed checks {summary['check_failures']} · warnings {summary['warnings']}")
    b = summary["baseline"]
    if b["llm_scenarios"]:
        print(f"LLM vs rule-based top {COMPARE_TOP} over {b['llm_scenarios']} scenarios: "
              f"average overlap {b['avg_overlap_top5']}, same order in {b['same_order']}; "
              f"avg rating {b['llm_avg_rating']} vs {b['baseline_avg_rating']}; "
              f"tag fit {b['llm_tag_fit_share']} vs {b['baseline_tag_fit_share']}")
    print(f"Wrote {args.out / 'results.json'} and {args.out / 'report.md'}")
    return 0 if summary["passed"] == summary["scenarios"] else 1


if __name__ == "__main__":
    sys.exit(main())
