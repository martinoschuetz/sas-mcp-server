# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FQA issue building: group Emerging Issues alerts into issues.

Many alerts usually belong to one field problem. This module turns the pair
statistics that SAS computes in CAS into issues, in four steps:

1. **Compare.** :func:`combine_similarity` merges up to four unit-level
   similarities of two alerts into one score: shared vehicles (Jaccard), build
   profile, technician-text terms and repair sequence. A component that SAS
   could not compute (``None``, e.g. too few comments) is left out and the
   remaining weights are rescaled.
2. **Group.** :func:`group_average_linkage` merges alerts while the average
   similarity between two groups stays at or above the link threshold.
   :func:`grouping_stability` repeats the grouping at a lower and a higher
   threshold and with connected components, and reports the agreement, so a
   grouping that depends on the threshold is visible.
3. **Match.** :func:`assign_issue_ids` lets a group that contains alerts of a
   tracked issue inherit that issue, and labels every new alert
   ``JOINS_TRACKED``, ``REOPENED``, ``NEW_ISSUE`` or ``SINGLE``.
4. **Guide.** :func:`classify_trend`, :func:`derive_relations` and
   :func:`build_guidance` turn the issue-level numbers from SAS into a trend
   status, relations between issues and recommended actions. Every action
   names the rule and the numbers that triggered it.

Nothing here calls SAS Viya, and no statistic is estimated here: counts, rates,
slopes and p-values come from SAS. This module only combines, groups and applies
fixed rules.
"""

import hashlib
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

DEFAULT_WEIGHTS: dict[str, float] = {"vehicles": 0.40, "build": 0.25, "text": 0.20, "sequence": 0.15}
DEFAULT_LINK_THRESHOLD = 0.5
REASON_MIN = 0.3

# pair field that carries each similarity component, and how a reason is worded
_COMPONENT_FIELD = {"vehicles": "jaccard", "build": "build_sim", "text": "text_sim", "sequence": "seq_share"}
_COMPONENT_LABEL = {
    "vehicles": "same vehicles",
    "build": "same build profile",
    "text": "same symptom in the text",
    "sequence": "one repair follows the other",
}

MATCH_JOINS = "JOINS_TRACKED"
MATCH_REOPENED = "REOPENED"
MATCH_NEW = "NEW_ISSUE"
MATCH_SINGLE = "SINGLE"

TREND_NEW = "NEW"
TREND_GROWING = "GROWING"
TREND_STABLE = "STABLE"
TREND_COOLING = "COOLING"
TREND_UNKNOWN = "NOT_ENOUGH_HISTORY"

REL_SHARED = "SHARED_CAUSE"
REL_EARLY = "EARLY_SIGN_TO_FAILURE"
REL_BROAD = "BROAD_TO_SPECIFIC"

Pair = tuple[str, str]


def _pair(a: str, b: str) -> Pair:
    return (a, b) if a <= b else (b, a)


def _num(value: Any) -> float | None:
    """A float, or None for missing values (None, '', '.', NaN) as SAS exports them."""
    if value is None or value == "" or value == ".":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number


# --------------------------------------------------------------------------- 1. compare
def combine_similarity(
    pair: Mapping[str, Any], weights: Mapping[str, float] | None = None
) -> dict[str, Any]:
    """Weighted mean of the similarity components that are available for one alert pair.

    Returns ``score`` (0..1), the ``components`` used, the ones that were
    ``missing``, and ``reasons``: the components at or above ``REASON_MIN``,
    strongest first, which is the explanation shown for a link.
    """
    weights = dict(weights or DEFAULT_WEIGHTS)
    components: dict[str, float] = {}
    missing: list[str] = []
    for name, field in _COMPONENT_FIELD.items():
        if weights.get(name, 0.0) <= 0:
            continue
        value = _num(pair.get(field))
        if value is None:
            missing.append(name)
        else:
            components[name] = min(1.0, max(0.0, value))
    total = sum(weights[name] for name in components)
    score = sum(weights[name] * value for name, value in components.items()) / total if total else 0.0
    reasons = [
        {"component": name, "label": _COMPONENT_LABEL[name], "value": round(value, 4)}
        for name, value in sorted(components.items(), key=lambda kv: (-kv[1], kv[0]))
        if value >= REASON_MIN
    ]
    return {"score": round(score, 6), "components": components, "missing": missing, "reasons": reasons}


def score_pairs(
    pairs: Iterable[Mapping[str, Any]], weights: Mapping[str, float] | None = None
) -> dict[Pair, dict[str, Any]]:
    """Combined similarity for every alert pair, keyed by the sorted pair of alert keys."""
    scored: dict[Pair, dict[str, Any]] = {}
    for pair in pairs:
        a, b = str(pair["a"]), str(pair["b"])
        if a != b:
            scored[_pair(a, b)] = combine_similarity(pair, weights)
    return scored


# --------------------------------------------------------------------------- 2. group
def group_average_linkage(
    keys: Sequence[str], similarity: Mapping[Pair, float], threshold: float = DEFAULT_LINK_THRESHOLD
) -> list[list[str]]:
    """Agglomerative grouping: merge two groups while their average pair similarity >= threshold.

    A pair that is absent from ``similarity`` counts as 0, so two groups are
    only merged when their members are similar on average, not because one
    chain of links connects them. Ties are broken by the group keys, so the
    result does not depend on input order.
    """
    members: dict[int, list[str]] = {i: [key] for i, key in enumerate(sorted(set(keys)))}
    index = {group[0]: i for i, group in members.items()}
    sums: dict[tuple[int, int], float] = {}
    for (a, b), value in similarity.items():
        if a in index and b in index and value > 0:
            i, j = sorted((index[a], index[b]))
            sums[(i, j)] = sums.get((i, j), 0.0) + value

    while sums:
        best_key, best_avg = None, threshold
        for (i, j), total in sums.items():
            avg = total / (len(members[i]) * len(members[j]))
            if avg > best_avg or (avg == best_avg and (best_key is None or (i, j) < best_key)):
                best_key, best_avg = (i, j), avg
        if best_key is None or best_avg < threshold:
            break
        keep, drop = best_key
        members[keep].extend(members.pop(drop))
        merged: dict[tuple[int, int], float] = {}
        for (i, j), total in sums.items():
            if (i, j) == best_key:
                continue
            i2, j2 = (keep if i == drop else i), (keep if j == drop else j)
            pair = (i2, j2) if i2 < j2 else (j2, i2)
            merged[pair] = merged.get(pair, 0.0) + total
        sums = merged
    return sorted((sorted(group) for group in members.values()), key=lambda g: (-len(g), g[0]))


def group_connected_components(
    keys: Sequence[str], similarity: Mapping[Pair, float], threshold: float = DEFAULT_LINK_THRESHOLD
) -> list[list[str]]:
    """Groups formed by every chain of links at or above the threshold (single linkage)."""
    parent = {key: key for key in set(keys)}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for (a, b), value in similarity.items():
        if value >= threshold and a in parent and b in parent:
            root_a, root_b = find(a), find(b)
            if root_a != root_b:
                parent[max(root_a, root_b)] = min(root_a, root_b)
    groups: dict[str, list[str]] = defaultdict(list)
    for key in parent:
        groups[find(key)].append(key)
    return sorted((sorted(group) for group in groups.values()), key=lambda g: (-len(g), g[0]))


def adjusted_rand_index(first: Sequence[Sequence[str]], second: Sequence[Sequence[str]]) -> float:
    """Agreement of two groupings of the same alerts: 1 = identical, about 0 = as good as random."""
    label_first = {key: i for i, group in enumerate(first) for key in group}
    label_second = {key: i for i, group in enumerate(second) for key in group}
    keys = sorted(set(label_first) & set(label_second))
    n = len(keys)
    if n < 2:
        return 1.0

    def pairs_of(count: int) -> float:
        return count * (count - 1) / 2

    cells = Counter((label_first[key], label_second[key]) for key in keys)
    rows = Counter(label_first[key] for key in keys)
    cols = Counter(label_second[key] for key in keys)
    index = sum(pairs_of(c) for c in cells.values())
    sum_rows = sum(pairs_of(c) for c in rows.values())
    sum_cols = sum(pairs_of(c) for c in cols.values())
    expected = sum_rows * sum_cols / pairs_of(n)
    maximum = (sum_rows + sum_cols) / 2
    if maximum == expected:
        return 1.0
    return round((index - expected) / (maximum - expected), 6)


def grouping_stability(
    keys: Sequence[str],
    similarity: Mapping[Pair, float],
    threshold: float = DEFAULT_LINK_THRESHOLD,
    delta: float = 0.1,
) -> dict[str, Any]:
    """How much the grouping changes with the threshold and with the grouping method."""
    base = group_average_linkage(keys, similarity, threshold)
    n = len(set(keys))

    def describe(groups: list[list[str]]) -> dict[str, Any]:
        multi = [g for g in groups if len(g) > 1]
        largest = len(groups[0]) if groups else 0
        return {
            "issues": len(multi),
            "single_alerts": len(groups) - len(multi),
            "largest_issue_alerts": largest,
            "largest_issue_share": round(largest / n, 4) if n else 0.0,
        }

    result: dict[str, Any] = {"threshold": threshold, "base": describe(base), "variants": []}
    variants = [
        (f"average linkage, threshold {t:.2f}", group_average_linkage(keys, similarity, t))
        for t in (threshold - delta, threshold + delta)
    ]
    variants.append(
        (f"connected components, threshold {threshold:.2f}", group_connected_components(keys, similarity, threshold))
    )
    for name, groups in variants:
        result["variants"].append({"variant": name, **describe(groups), "agreement": adjusted_rand_index(base, groups)})
    result["min_agreement"] = min(v["agreement"] for v in result["variants"])
    return result


# --------------------------------------------------------------------------- 3. match
def new_issue_id(member_keys: Iterable[str]) -> str:
    """Deterministic id for a new issue: the same alerts always give the same id."""
    digest = hashlib.sha1("|".join(sorted(member_keys)).encode("utf-8"), usedforsecurity=False).hexdigest()
    return f"ISS-{digest[:8].upper()}"


def assign_issue_ids(
    groups: Sequence[Sequence[str]],
    alerts: Mapping[str, Mapping[str, Any]],
    registry_issues: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Give every group an issue id and every alert a match status.

    ``alerts[key]`` may carry ``known_issue_id`` (the alert is stored in the
    registry under that issue) and ``is_new`` (the alert belongs to the run
    under test). ``registry_issues[id]`` may carry ``status`` (``OPEN`` /
    ``CLOSED``) and ``trend``.

    A group inherits the tracked issue most of its known alerts belong to. When
    two groups claim the same tracked issue, the group holding more of its
    alerts keeps the id and the other becomes a new issue with ``split_from``.
    A group that holds alerts of several tracked issues lists the others in
    ``merged_from``. A group of one alert without a tracked issue is no issue:
    the alert is ``SINGLE``.
    """
    registry_issues = registry_issues or {}
    claims: list[tuple[int, int, str]] = []          # (-votes, group index, issue id)
    known_per_group: list[Counter[str]] = []
    for g, group in enumerate(groups):
        known = Counter(
            str(alerts[key]["known_issue_id"]) for key in group if alerts.get(key, {}).get("known_issue_id")
        )
        known_per_group.append(known)
        if known:
            best_id, votes = sorted(known.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            claims.append((-votes, g, best_id))

    owner: dict[str, int] = {}
    for _neg_votes, g, issue_id in sorted(claims):
        owner.setdefault(issue_id, g)

    issues: list[dict[str, Any]] = []
    alert_status: dict[str, dict[str, Any]] = {}
    for g, group in enumerate(groups):
        members = sorted(group)
        known = known_per_group[g]
        claimed = next((issue_id for _v, gi, issue_id in claims if gi == g), None)
        tracked = claimed is not None and owner.get(claimed) == g
        if not tracked and len(members) < 2:
            for key in members:
                if alerts.get(key, {}).get("is_new"):
                    alert_status[key] = {"match": MATCH_SINGLE, "issue_id": None}
            continue
        issue_id = claimed if tracked else new_issue_id(members)
        prior = registry_issues.get(str(issue_id), {}) if tracked else {}
        reopened = tracked and (
            str(prior.get("status", "")).upper() == "CLOSED" or str(prior.get("trend", "")).upper() == TREND_COOLING
        )
        new_members = [key for key in members if alerts.get(key, {}).get("is_new")]
        match = MATCH_NEW if not tracked else (MATCH_REOPENED if reopened else MATCH_JOINS)
        for key in new_members:
            alert_status[key] = {"match": match, "issue_id": issue_id}
        issues.append({
            "issue_id": issue_id,
            "tracked": tracked,
            "reopened": bool(reopened and new_members),
            "alert_keys": members,
            "n_alerts": len(members),
            "n_new_alerts": len(new_members),
            "n_known_alerts": sum(known.values()),
            "merged_from": sorted(i for i in known if i != issue_id) if tracked else [],
            "split_from": claimed if (claimed and not tracked) else None,
        })
    return {"issues": issues, "alert_status": alert_status}


def overlap_summary(alert_status: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """How many of the new alerts fall into tracked issues, new issues, or stay single."""
    counts = Counter(status["match"] for status in alert_status.values())
    total = sum(counts.values())
    tracked = counts[MATCH_JOINS] + counts[MATCH_REOPENED]
    return {
        "new_alerts": total,
        "joins_tracked": counts[MATCH_JOINS],
        "reopened": counts[MATCH_REOPENED],
        "new_issue": counts[MATCH_NEW],
        "single": counts[MATCH_SINGLE],
        "in_tracked_issues": tracked,
        "in_tracked_issues_share": round(tracked / total, 4) if total else None,
        "statement": f"{tracked} of {total} new alerts belong to issues that are already tracked",
    }


def link_reasons(
    members: Sequence[str], scored: Mapping[Pair, Mapping[str, Any]], threshold: float = DEFAULT_LINK_THRESHOLD
) -> list[dict[str, Any]]:
    """The links inside one issue at or above the threshold, strongest first, with their reasons."""
    inside = set(members)
    links = [
        {
            "a": a, "b": b, "score": round(float(info["score"]), 4),
            "reasons": info["reasons"], "missing": info["missing"],
        }
        for (a, b), info in scored.items()
        if a in inside and b in inside and info["score"] >= threshold
    ]
    return sorted(links, key=lambda link: (-link["score"], link["a"], link["b"]))


# --------------------------------------------------------------------------- 4. guide
def classify_trend(
    stats: Mapping[str, Any],
    *,
    tracked: bool,
    alert_gap_months: int = 3,
    min_months: int = 6,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Trend of one issue from the numbers SAS computed.

    ``stats`` holds ``slope`` and ``p_value`` of the monthly failure rate,
    ``n_months`` (months in the regression) and ``months_since_last_alert``
    (months between the latest alert end and the latest data period).

    ``trend`` is GROWING, STABLE, COOLING or NOT_ENOUGH_HISTORY; ``status`` is
    NEW for an issue seen for the first time, otherwise the trend. A significantly
    rising failure rate is GROWING even when recent builds raise no alert. COOLING
    means either a significantly falling rate or no alert in recent builds: the
    vehicles already affected can still fail at a steady rate, which is why the
    guidance for a cooling issue quotes the current rate and the outlook.
    """
    slope, p_value = _num(stats.get("slope")), _num(stats.get("p_value"))
    n_months = int(_num(stats.get("n_months")) or 0)
    idle = _num(stats.get("months_since_last_alert"))
    idle_long = idle is not None and idle > alert_gap_months
    idle_text = f"no alert in the builds of the last {idle or 0:.0f} months (alert gap {alert_gap_months})"
    if n_months < min_months or slope is None or p_value is None:
        if idle_long:
            trend, why = TREND_COOLING, idle_text
        else:
            trend, why = TREND_UNKNOWN, f"{n_months} months of history, {min_months} needed"
    elif p_value < alpha and slope > 0:
        trend, why = TREND_GROWING, f"rate slope {slope:+.4g} per month, p={p_value:.3g}"
    elif idle_long:
        trend = TREND_COOLING
        why = f"{idle_text}; failure rate of the affected vehicles not rising (slope {slope:+.4g}, p={p_value:.3g})"
    elif p_value < alpha and slope < 0:
        trend, why = TREND_COOLING, f"rate slope {slope:+.4g} per month, p={p_value:.3g}"
    else:
        trend, why = TREND_STABLE, f"rate slope {slope:+.4g} per month, p={p_value:.3g} (not significant)"
    return {"status": trend if tracked else TREND_NEW, "trend": trend, "trend_basis": why}


def sign_test_p(k: int, n: int) -> float:
    """Two-sided sign test: chance of a split at least as uneven as k of n if both orders are equally likely."""
    if n <= 0:
        return 1.0
    k = max(k, n - k)
    tail = sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n
    return min(1.0, 2 * tail)


def derive_relations(
    issue_pairs: Iterable[Mapping[str, Any]],
    *,
    shared_min: float = 0.2,
    build_min: float | None = None,
    containment_min: float = 0.8,
    size_ratio_min: float = 1.5,
    sequence_share_min: float = 0.7,
    sequence_units_min: int = 10,
    sequence_overlap_min: float = 0.2,
    alpha: float = 0.05,
    min_units: int = 10,
) -> list[dict[str, Any]]:
    """Relations between issues from unit-level pair numbers computed in SAS.

    Each pair holds ``a``, ``b``, ``n_a``, ``n_b``, ``n_shared`` and optionally
    ``build_sim``, ``n_a_before_b``, ``n_b_before_a`` and ``lead_days_mean``.
    A relation is directed: ``from_issue`` is the broad issue or the early sign.

    * ``BROAD_TO_SPECIFIC``: the smaller issue lies almost entirely
      (``containment_min``) inside a clearly larger one (``size_ratio_min``).
    * ``SHARED_CAUSE``: the vehicle Jaccard reaches ``shared_min``. A matching
      build profile alone only counts when ``build_min`` is set: where most
      issues share one model and one build window it says nothing, so it is
      off by default.
    * ``EARLY_SIGN_TO_FAILURE``: on the shared vehicles one issue's first claim
      precedes the other's far more often than the reverse. Two unrelated
      issues that happen to share vehicles give a 50:50 split, so the split
      must reach ``sequence_share_min`` on at least ``sequence_units_min``
      ordered vehicles and pass a two-sided sign test at ``alpha``,
      Bonferroni-corrected for the number of pairs tested; and the shared
      vehicles must be at least ``sequence_overlap_min`` of the smaller issue.

    Pairs in which one issue has fewer than ``min_units`` vehicles are skipped:
    with a handful of vehicles any overlap is chance.
    """
    usable = []
    for pair in issue_pairs:
        a, b = str(pair["a"]), str(pair["b"])
        n_a, n_b, shared = (_num(pair.get(k)) or 0.0 for k in ("n_a", "n_b", "n_shared"))
        if a != b and min(n_a, n_b) >= max(min_units, 1):
            usable.append((pair, a, b, n_a, n_b, shared))
    n_tests = sum(
        1 for pair, *_rest in usable
        if (_num(pair.get("n_a_before_b")) or 0) + (_num(pair.get("n_b_before_a")) or 0) >= sequence_units_min
    )
    relations: list[dict[str, Any]] = []
    for pair, a, b, n_a, n_b, shared in usable:
        union = n_a + n_b - shared
        jaccard = shared / union if union else 0.0
        containment = shared / min(n_a, n_b)
        build = _num(pair.get("build_sim"))
        if containment >= containment_min and max(n_a, n_b) / min(n_a, n_b) >= size_ratio_min:
            big, small = (a, b) if n_a >= n_b else (b, a)
            relations.append({
                "type": REL_BROAD, "from_issue": big, "to_issue": small,
                "evidence": {"shared_vehicles": int(shared), "share_of_specific_issue": round(containment, 4)},
            })
        elif jaccard >= shared_min or (build_min is not None and build is not None and build >= build_min):
            first, second = sorted((a, b))
            evidence: dict[str, Any] = {"shared_vehicles": int(shared), "jaccard": round(jaccard, 4)}
            if build is not None:
                evidence["build_similarity"] = round(build, 4)
            relations.append({"type": REL_SHARED, "from_issue": first, "to_issue": second, "evidence": evidence})
        ab, ba = int(_num(pair.get("n_a_before_b")) or 0), int(_num(pair.get("n_b_before_a")) or 0)
        ordered = ab + ba
        if ordered >= sequence_units_min and containment >= sequence_overlap_min:
            lead, share = max(ab, ba), max(ab, ba) / ordered
            p_value = sign_test_p(lead, ordered)
            if share >= sequence_share_min and p_value <= alpha / max(n_tests, 1):
                early, late = (a, b) if ab > ba else (b, a)
                relations.append({
                    "type": REL_EARLY, "from_issue": early, "to_issue": late,
                    "evidence": {
                        "vehicles_in_order": lead, "vehicles_in_reverse_order": ordered - lead,
                        "share_in_order": round(share, 4), "sign_test_p": float(f"{p_value:.3g}"),
                        "pairs_tested": n_tests, "share_of_smaller_issue": round(containment, 4),
                        "lead_days_mean": _num(pair.get("lead_days_mean")),
                    },
                })
    return sorted(relations, key=lambda r: (r["type"], r["from_issue"], r["to_issue"]))


def _relation_strength(rel: Mapping[str, Any]) -> float:
    evidence = rel.get("evidence", {})
    for name in ("share_in_order", "share_of_specific_issue", "jaccard"):
        if evidence.get(name) is not None:
            return float(evidence[name])
    return 0.0


def build_guidance(
    issue: Mapping[str, Any],
    relations: Sequence[Mapping[str, Any]] = (),
    *,
    market_share_min: float = 0.5,
    edge_share_min: float = 0.5,
    high_priority_alerts: int = 3,
    cost_rank_min: float = 0.9,
    max_per_rule: int = 3,
) -> dict[str, Any]:
    """Recommended actions for field and engineering, from fixed rules.

    ``issue`` holds ``issue_id``, ``status``, ``trend``, ``n_distinct_alerts``
    (falling back to ``n_alerts``) and, when available, ``cost_rank`` (share of
    issues with a lower cost score), ``at_risk_units``, ``top_market`` /
    ``top_market_share``, ``window_edge_share``, ``months_since_last_alert`` and
    ``tracked``. Every action carries the rule id and the numbers it is based on.

    Priority, first rule that applies: a COOLING issue is LOW; a GROWING issue
    is HIGH; an issue whose alerts mostly start at the edge of the monitoring
    window is MEDIUM until the artifact is ruled out; an issue in the top
    ``1 - cost_rank_min`` by cost score is HIGH; a NEW issue built from at least
    ``high_priority_alerts`` different alerts is HIGH; everything else MEDIUM.
    A rule that fires for several related issues lists the ``max_per_rule``
    strongest and says how many more there are.
    """
    issue_id = issue["issue_id"]
    status, trend = issue.get("status"), issue.get("trend")
    field: list[dict[str, Any]] = []
    engineering: list[dict[str, Any]] = []

    def add(target: list[dict[str, Any]], rule: str, action: str, **evidence: Any) -> None:
        target.append({"rule": rule, "action": action, "evidence": evidence})

    def strongest(kind: str, role: str | None) -> tuple[list[Mapping[str, Any]], int]:
        found = [
            r for r in relations
            if r["type"] == kind
            and (issue_id in (r["from_issue"], r["to_issue"]) if role is None else r[role] == issue_id)
        ]
        found.sort(key=lambda r: (-_relation_strength(r), r["from_issue"], r["to_issue"]))
        return found[:max_per_rule], max(0, len(found) - max_per_rule)

    distinct = int(_num(issue.get("n_distinct_alerts")) or _num(issue.get("n_alerts")) or 0)
    edge = _num(issue.get("window_edge_share"))
    cost_rank = _num(issue.get("cost_rank"))
    if trend == TREND_COOLING:
        priority, basis = "LOW", "issue is cooling"
    elif trend == TREND_GROWING:
        priority, basis = "HIGH", "failure rate is growing"
    elif edge is not None and edge >= edge_share_min:
        priority, basis = "MEDIUM", "possible window-edge artifact, to be ruled out first"
    elif cost_rank is not None and cost_rank >= cost_rank_min:
        priority, basis = "HIGH", f"cost score in the top {max(1.0 - cost_rank, 0.0) * 100:.1f} % of the issues"
    elif status == TREND_NEW and distinct >= high_priority_alerts:
        priority, basis = "HIGH", f"new issue built from {distinct} different alerts"
    else:
        priority, basis = "MEDIUM", "no rule for high or low priority applies"

    at_risk = int(_num(issue.get("at_risk_units")) or 0)
    if at_risk > 0 and priority == "HIGH":
        add(field, "F1", "Review the vehicles of the affected build window that have not failed yet for a "
            "preventive measure.", at_risk_units=at_risk)
    early, more = strongest(REL_EARLY, "to_issue")
    for rel in early:
        add(field, "F2", f"Use issue {rel['from_issue']} as the trigger for a preventive check.",
            early_sign_issue=rel["from_issue"], further_early_signs=more, **rel["evidence"])
    share = _num(issue.get("top_market_share"))
    if share is not None and share >= market_share_min and issue.get("top_market"):
        add(field, "F3", f"Address market {issue['top_market']} first.",
            top_market=issue["top_market"], share_of_affected_vehicles=round(share, 4))
    if trend == TREND_COOLING:
        add(field, "F4", "No new field action for recent builds; keep monitoring the vehicles already affected.",
            trend_basis=issue.get("trend_basis"), failures_per_1000_last_month=_num(issue.get("rate_last")),
            failures_expected_12m=_num(issue.get("forecast_12m")))

    if edge is not None and edge >= edge_share_min:
        add(engineering, "E5", "Check for a window-edge artifact before acting: most alerts start at the first "
            "build period of the analysis window.", window_edge_share=round(edge, 4))
    if trend == TREND_UNKNOWN:
        add(engineering, "E6", "Trend is not reliable yet; re-assess after the next data loads.",
            trend_basis=issue.get("trend_basis"))
    if priority == "HIGH":
        add(engineering, "E1", "Start root-cause analysis now with the affected vehicles of this issue.",
            priority_basis=basis, status=status, trend=trend)
    specific, more = strongest(REL_BROAD, "from_issue")
    for rel in specific:
        add(engineering, "E2", f"Investigate the more specific issue {rel['to_issue']} first.",
            specific_issue=rel["to_issue"], further_specific_issues=more, **rel["evidence"])
    shared_cause, more = strongest(REL_SHARED, None)
    for rel in shared_cause:
        other = rel["to_issue"] if rel["from_issue"] == issue_id else rel["from_issue"]
        add(engineering, "E3", f"Analyse together with issue {other}: possible shared cause.",
            related_issue=other, further_related_issues=more, **rel["evidence"])
    if trend == TREND_COOLING and issue.get("tracked"):
        add(engineering, "E4", "Verify that the fix works, then close the issue.",
            months_since_last_alert=_num(issue.get("months_since_last_alert")), trend_basis=issue.get("trend_basis"))

    return {"priority": priority, "priority_basis": basis, "field": field, "engineering": engineering}


# --------------------------------------------------------------------------- orchestration
def build_issue_groups(
    alerts: Sequence[Mapping[str, Any]],
    pairs: Iterable[Mapping[str, Any]],
    registry_issues: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    weights: Mapping[str, float] | None = None,
    link_threshold: float = DEFAULT_LINK_THRESHOLD,
) -> dict[str, Any]:
    """Steps 1 to 3: score the pairs, group the alerts, match with the registry.

    ``alerts`` are dicts with a unique ``key``; ``pairs`` are the pair rows from
    SAS (``a``, ``b`` and the similarity fields). Returns the issues with their
    link reasons, the match status of every new alert, the overlap summary and
    the stability of the grouping.
    """
    by_key = {str(alert["key"]): alert for alert in alerts}
    keys = sorted(by_key)
    scored = score_pairs(pairs, weights)
    similarity = {pair: info["score"] for pair, info in scored.items()}
    groups = group_average_linkage(keys, similarity, link_threshold)
    assigned = assign_issue_ids(groups, by_key, registry_issues)
    for issue in assigned["issues"]:
        issue["links"] = link_reasons(issue["alert_keys"], scored, link_threshold)
        members = [by_key[key] for key in issue["alert_keys"]]
        edges = [bool(alert.get("window_edge")) for alert in members]
        issue["window_edge_share"] = round(sum(edges) / len(edges), 4)
        # the same alert reported by several runs is one alert, not several
        issue["n_distinct_alerts"] = len({str(alert.get("signature") or alert["key"]) for alert in members})
        issue["max_score"] = max((_num(alert.get("score")) or 0.0 for alert in members), default=0.0)
        issue["max_cost_score"] = max((_num(alert.get("cost_score")) or 0.0 for alert in members), default=0.0)
    return {
        "issues": assigned["issues"],
        "alert_status": assigned["alert_status"],
        "overlap": overlap_summary(assigned["alert_status"]),
        "stability": grouping_stability(keys, similarity, link_threshold),
        "weights": dict(weights or DEFAULT_WEIGHTS),
        "link_threshold": link_threshold,
        "n_alerts": len(keys),
        "n_pairs_scored": len(scored),
    }


def finalize_issues(
    grouped: Mapping[str, Any],
    issue_stats: Mapping[str, Mapping[str, Any]],
    issue_pairs: Iterable[Mapping[str, Any]] = (),
    *,
    alert_gap_months: int = 3,
) -> dict[str, Any]:
    """Step 4: add trend, relations and guidance from the issue-level numbers SAS computed."""
    relations = derive_relations(issue_pairs)
    costs = [_num(issue.get("max_cost_score")) or 0.0 for issue in grouped["issues"]]
    issues: list[dict[str, Any]] = []
    for issue in grouped["issues"]:
        stats = dict(issue_stats.get(issue["issue_id"], {}))
        enriched = {**issue, **stats}
        if len(costs) > 1:
            lower = sum(1 for cost in costs if cost < (_num(issue.get("max_cost_score")) or 0.0))
            enriched["cost_rank"] = round(lower / (len(costs) - 1), 4)
        enriched.update(classify_trend(stats, tracked=issue["tracked"], alert_gap_months=alert_gap_months))
        own = [r for r in relations if issue["issue_id"] in (r["from_issue"], r["to_issue"])]
        enriched["relations"] = own
        enriched["guidance"] = build_guidance(enriched, own)
        issues.append(enriched)
    return {**grouped, "issues": issues, "relations": relations}


def registry_rows(result: Mapping[str, Any], snapshot_date: str) -> dict[str, list[dict[str, Any]]]:
    """Rows for the two registry tables: one per issue and one per issue alert."""
    issue_rows = [
        {
            "ISSUE_ID": issue["issue_id"],
            "SNAPSHOT_DATE": snapshot_date,
            "STATUS": "OPEN",
            "TREND": issue.get("trend") or "",
            "N_ALERTS": issue["n_alerts"],
            "N_UNITS": _num(issue.get("n_units")),
            "PRIORITY": (issue.get("guidance") or {}).get("priority", ""),
        }
        for issue in result["issues"]
    ]
    alert_rows = [
        {"ISSUE_ID": issue["issue_id"], "SNAPSHOT_DATE": snapshot_date, "ALERT_KEY": key}
        for issue in result["issues"]
        for key in issue["alert_keys"]
    ]
    return {"issues": issue_rows, "issue_alerts": alert_rows}
