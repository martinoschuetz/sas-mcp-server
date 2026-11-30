# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tier 12 — FQA issue building: group Emerging Issues alerts into issues.

Two tools, registered from :func:`sas_mcp_server.tools.iot.register`:

* ``build_alert_issues_tool`` (read-only) pools the alerts of the completed
  Emerging Issues runs, groups alerts that stand for the same vehicles into
  issues, matches them with the issue registry, and gives every issue a trend,
  relations to other issues and recommended actions.
* ``save_alert_issue_registry_tool`` (write) stores the result as a snapshot in
  the issue registry, so the next run can tell new alerts from tracked issues.

SAS computes every number in two compute snippets
(:mod:`sas_mcp_server.helpers.fqa_issue_sas`); the grouping and the rules are
pure Python (:mod:`sas_mcp_server.helpers.fqa_issues`).
"""

import asyncio
import datetime as dt
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from fastmcp import Context, FastMCP

from ..helpers import fqa_issue_sas as sas
from ..helpers import fqa_issues as fi
from ..viya_client import logger
from ..viya_utils import run_one_snippet

_PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
_SAS_EPOCH = dt.date(1960, 1, 1)
UNIT_DEFINITION = (
    "An alert's vehicles are the units built in the alert's build window that have a claim with the alert's "
    "claim-level codes (part, labor) and its unit-level codes (model, country, state). The run's data-selection "
    "filter is not applied, so n_claims can differ from the Events_AP that FQA reports for the alert."
)


def _ym_add(ym: int, months: int) -> int:
    index = (ym // 100) * 12 + (ym % 100 - 1) + months
    return (index // 12) * 100 + index % 12 + 1


def _sas_date(value: Any) -> str | None:
    try:
        return (_SAS_EPOCH + dt.timedelta(days=int(float(value)))).isoformat()
    except (TypeError, ValueError):
        return None


def prepare_alerts(rows: Sequence[Mapping[str, Any]], window_edge_months: int = 2) -> list[dict[str, Any]]:
    """Alert rows from SAS as alert dicts for the grouping, with the window-edge flag.

    An alert is a window-edge alert when it starts within the first
    ``window_edge_months`` build months seen in its run: such alerts are often
    an artifact of where the monitoring window begins.
    """
    first_ym: dict[str, int] = {}
    for row in rows:
        if row.get("start_ym") is not None:
            run = str(row.get("run_short"))
            first_ym[run] = min(first_ym.get(run, 999999), int(row["start_ym"]))
    alerts = []
    for row in rows:
        alert = dict(row)
        for field in ("start_ym", "end_ym"):
            if alert.get(field) is not None:
                alert[field] = int(alert[field])
        alert["is_new"] = bool(row.get("is_new"))
        codes = [str(alert.get(column) or "") for column in sas.BREAKOUT_COLUMNS]
        alert["signature"] = "|".join([*codes, str(alert.get("start_ym")), str(alert.get("end_ym"))])
        run = str(row.get("run_short"))
        start = alert.get("start_ym")
        alert["window_edge"] = bool(
            start is not None and run in first_ym and start < _ym_add(first_ym[run], window_edge_months)
        )
        alerts.append(alert)
    return alerts


def prepare_pairs(rows: Sequence[Mapping[str, Any]], sequence_units_min: int = 5) -> list[dict[str, Any]]:
    """Pair rows from SAS with the two derived similarity components.

    ``build_sim`` is the mean of the build-month and the geography overlap.
    ``seq_share`` is the share of shared vehicles on which one alert's first
    claim precedes the other's; it is only set when at least
    ``sequence_units_min`` vehicles show that order, and left out otherwise
    (two alerts on the same claims have no order, which says nothing).
    """
    pairs = []
    for row in rows:
        pair = dict(row)
        sims = [v for v in (row.get("month_sim"), row.get("geo_sim")) if v is not None]
        pair["build_sim"] = sum(sims) / len(sims) if sims else None
        ordered = max(row.get("n_a_before_b") or 0.0, row.get("n_b_before_a") or 0.0)
        shared = row.get("n_shared") or 0.0
        pair["seq_share"] = ordered / shared if shared and ordered >= sequence_units_min else None
        pairs.append(pair)
    return pairs


def prepare_issue_pairs(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Issue-pair rows from SAS with the mean lead time in days between the two first claims."""
    pairs = []
    for row in rows:
        pair = dict(row)
        ordered = (row.get("n_a_before_b") or 0.0) + (row.get("n_b_before_a") or 0.0)
        lead = row.get("lead_days_sum")
        pair["lead_days_mean"] = round(lead / ordered, 1) if ordered and lead else None
        pairs.append(pair)
    return pairs


def describe_issue(
    issue: Mapping[str, Any], alerts: Mapping[str, Mapping[str, Any]], max_alerts: int = 10
) -> dict[str, Any]:
    """What an issue is about: its breakout values, build window, runs and strongest alerts."""
    members = [alerts[key] for key in issue["alert_keys"] if key in alerts]

    def values(column: str) -> list[str]:
        counts: dict[str, int] = {}
        for alert in members:
            if alert.get(column):
                counts[str(alert[column])] = counts.get(str(alert[column]), 0) + 1
        return [value for value, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    breakout = {column: values(column) for column in sas.BREAKOUT_COLUMNS if values(column)}
    starts = [a["start_ym"] for a in members if a.get("start_ym")]
    ends = [a["end_ym"] for a in members if a.get("end_ym")]
    strongest = sorted(members, key=lambda a: (-(a.get("score") or 0.0), str(a["key"])))
    label_parts = [", ".join(vals[:3]) + (" …" if len(vals) > 3 else "") for vals in breakout.values()]
    return {
        "label": " | ".join(label_parts),
        "breakout": breakout,
        "build_window": {"from_ym": min(starts) if starts else None, "to_ym": max(ends) if ends else None},
        "runs": sorted({str(a.get("run_short")) for a in members}),
        "max_score": max((a.get("score") or 0.0 for a in members), default=0.0),
        "max_cost_score": max((a.get("cost_score") or 0.0 for a in members), default=0.0),
        "alerts": [
            {
                "key": a["key"], "run": a.get("run_short"), "is_new": a.get("is_new"),
                **{c: a[c] for c in sas.BREAKOUT_COLUMNS if a.get(c)},
                "start_ym": a.get("start_ym"), "end_ym": a.get("end_ym"), "score": a.get("score"),
                "vehicles": a.get("n_units"), "claims": a.get("n_claims"), "events_ap_fqa": a.get("events_ap"),
                "window_edge": a.get("window_edge"),
            }
            for a in strongest[:max_alerts]
        ],
        "alerts_shown": min(len(strongest), max_alerts),
    }


def _fail(stage: str, parsed: Mapping[str, Any], log: str) -> dict[str, Any]:
    tail = [line for line in (log or "").splitlines() if line.strip()][-15:]
    return {
        "status": "error",
        "stage": stage,
        "message": f"The SAS program for {stage} did not complete.",
        "sas_errors": parsed.get("errors", [])[:20],
        "skipped_runs": parsed.get("skipped", []),
        "log_tail": tail,
    }


async def discover_runs(
    token: str, analysis_ids: Sequence[str] | None, new_analysis_ids: Sequence[str] | None
) -> list[dict[str, Any]]:
    """The completed Emerging Issues runs to pool, with short id, alert table and the new flag."""
    from .iot import _validate_sas_identifier, get_iot_analysis, list_iot_analyses

    candidates: list[dict[str, Any]] = []
    if analysis_ids:
        candidates = [{"id": aid} for aid in analysis_ids]
    else:
        start, page = 0, 100
        while True:
            items = (await list_iot_analyses(token, start=start, limit=page)).get("items", [])
            for item in items:
                model, name = str(item.get("modelName") or "").upper(), str(item.get("name") or "").upper()
                if ("EI" in model or "EMERGING" in model or "EMERGING" in name) and "completed" in str(
                    item.get("status") or ""
                ).lower():
                    candidates.append(item)
            if len(items) < page:
                break
            start += page

    details: dict[str, dict[str, Any]] = {}

    async def fetch(meta: dict[str, Any]) -> None:
        rid = str(meta.get("id") or "")
        if not rid:
            return
        merged = dict(meta)
        try:
            merged.update(await get_iot_analysis(rid, token))
        except Exception:
            logger.warning("Could not read Emerging Issues run %s", rid)
        details[rid] = merged

    async with asyncio.TaskGroup() as tg:
        for meta in candidates:
            tg.create_task(fetch(meta))

    new_ids = {str(i) for i in (new_analysis_ids or [])}
    runs = []
    for rid, meta in details.items():
        model_name = str(meta.get("modelName") or "EIENTERPRISE_PRODUCT")
        if not model_name.upper().startswith("EIENTERPRISE"):
            continue                                  # On Demand / Threshold runs have other output tables
        short = _validate_sas_identifier(
            str(meta.get("shortId") or rid.split("-")[0]).strip(), "short_id", allow_leading_digit=True
        )
        prefix = model_name.split("_")[0].upper()
        runs.append({
            "id": rid, "short_id": short.upper(), "name": meta.get("name"), "lastRunDate": meta.get("lastRunDate"),
            "table": f"{prefix}_ALERTS_{short}".upper(),
            "is_new": (rid in new_ids) if new_ids else True,
        })
    return sorted(runs, key=lambda r: str(r.get("lastRunDate") or ""))


async def compute_alert_issues(
    token: str,
    *,
    analysis_ids: Sequence[str] | None = None,
    new_analysis_ids: Sequence[str] | None = None,
    link_threshold: float = fi.DEFAULT_LINK_THRESHOLD,
    weights: Mapping[str, float] | None = None,
    pair_floor: float = 0.05,
    max_pairs: int = 20000,
    registry_caslib: str | None = None,
    alert_gap_months: int = 3,
    lag_months: int = 1,
    trend_months: int = 12,
    forecast_min_months: int = 24,
) -> dict[str, Any]:
    """Run both SAS programs and the grouping; returns the full, unpaged result."""
    if weights:
        unknown = set(weights) - set(fi.DEFAULT_WEIGHTS)
        if unknown:
            allowed = sorted(fi.DEFAULT_WEIGHTS)
            return {"status": "error", "message": f"Unknown weight(s) {sorted(unknown)}; use {allowed}."}
    runs = await discover_runs(token, analysis_ids, new_analysis_ids)
    if not runs:
        return {"status": "empty", "message": "No completed Emerging Issues (EIENTERPRISE) run was found."}

    try:
        program = sas.pair_program(runs, registry_caslib=registry_caslib, pair_floor=pair_floor, max_pairs=max_pairs)
    except sas.IssueSasError as exc:
        return {"status": "error", "message": str(exc)}
    first = await run_one_snippet(program, "build_alert_issues_pairs", token)
    parsed = sas.parse_log(first.get("log", ""))
    if not parsed["done"]:
        return _fail("alert pairs", parsed, first.get("log", ""))
    if not parsed["alerts"]:
        return {
            "status": "empty", "message": "The pooled runs hold no production-period alerts.",
            "skipped_runs": parsed["skipped"], "sas_errors": parsed["errors"][:20],
        }

    alerts = prepare_alerts(parsed["alerts"])
    by_key = {str(a["key"]): a for a in alerts}
    registry_issues = {str(r["issue_id"]): r for r in parsed["registry"]}
    grouped = fi.build_issue_groups(
        alerts, prepare_pairs(parsed["pairs"]), registry_issues, weights=weights, link_threshold=link_threshold
    )
    warnings = list(parsed["errors"][:20])
    result: dict[str, Any] = dict(grouped)
    series: dict[str, list[dict[str, Any]]] = {}
    meta2: dict[str, Any] = {}
    if grouped["issues"]:
        mapping = [(key, issue["issue_id"]) for issue in grouped["issues"] for key in issue["alert_keys"]]
        try:
            program2 = sas.issue_program(
                runs, mapping, registry_caslib=registry_caslib, lag_months=lag_months, trend_months=trend_months,
                forecast_min_months=forecast_min_months,
            )
        except sas.IssueSasError as exc:
            return {"status": "error", "message": str(exc)}
        second = await run_one_snippet(program2, "build_alert_issues_issues", token)
        parsed2 = sas.parse_log(second.get("log", ""))
        if not parsed2["done"]:
            return _fail("issue numbers", parsed2, second.get("log", ""))
        warnings += parsed2["errors"][:20]
        meta2 = parsed2["meta"]
        stats = {str(row["issue_id"]): row for row in parsed2["issues"]}
        result = fi.finalize_issues(
            grouped, stats, prepare_issue_pairs(parsed2["issue_pairs"]), alert_gap_months=alert_gap_months
        )
        for row in parsed2["series"]:
            series.setdefault(str(row["issue_id"]), []).append(
                {"ym": int(row["ym"]), "failures": row["claims"], "at_risk": row["at_risk"], "per_1000": row["rate"]}
            )
    else:
        result["relations"] = []

    for issue in result["issues"]:
        issue.update(describe_issue(issue, by_key))
        issue["series"] = series.get(issue["issue_id"], [])
        issue["outlook_12m"] = (
            {"failures_expected": round(issue["forecast_12m"], 1), "method": "exponential smoothing, damped trend"}
            if issue.get("forecast_12m") is not None
            else {
                "failures_expected": None,
                "reason": f"not enough history ({int(issue.get('history_months') or 0)} of "
                          f"{forecast_min_months} months)",
            }
        )
    pooled_runs = sorted({str(a.get("run_short")) for a in alerts})
    result.update({
        "status": "ok",
        "as_of": _sas_date(parsed["meta"].get("asof")),
        "series_end": _sas_date(meta2.get("series_end")),
        "runs": [r for r in runs if r["short_id"] in pooled_runs or not parsed["skipped"]],
        "skipped_runs": parsed["skipped"],
        "pairs_with_shared_vehicles": int(parsed["meta"].get("pairs") or 0),
        "pairs_truncated": int(parsed["meta"].get("pairs") or 0) > max_pairs,
        "pair_floor": pair_floor,
        "registry": {"caslib": registry_caslib, "tracked_issues": len(registry_issues)},
        "alerts": by_key,
        "unit_definition": UNIT_DEFINITION,
        "warnings": warnings,
    })
    return result


def _issue_sort_key(sort_by: str) -> Callable[[Mapping[str, Any]], Any]:
    if sort_by == "priority":
        return lambda i: (
            _PRIORITY_RANK.get((i.get("guidance") or {}).get("priority", ""), 9),
            -(i.get("n_units") or 0),
            i["issue_id"],
        )
    return lambda i: (-(i.get(sort_by) or 0), i["issue_id"])


def page_result(
    result: Mapping[str, Any], *, start: int, limit: int, sort_by: str, include_series: bool, max_links: int = 5
) -> dict[str, Any]:
    """The tool answer: summary plus one page of issues, without the bulky internals."""
    if result.get("status") != "ok":
        return dict(result)
    issues = sorted(result["issues"], key=_issue_sort_key(sort_by))
    page = []
    for issue in issues[start:start + limit]:
        item = {k: v for k, v in issue.items() if k not in ("alert_keys", "links", "series")}
        item["links"] = issue.get("links", [])[:max_links]
        item["links_total"] = len(issue.get("links", []))
        item["relations"] = issue.get("relations", [])[:max_links]
        item["relations_total"] = len(issue.get("relations", []))
        if include_series:
            item["series"] = issue.get("series", [])
        page.append(item)
    total = len(issues)
    remaining = max(0, total - start - len(page))
    status_counts: dict[str, int] = {}
    priority_counts: dict[str, int] = {}
    for issue in issues:
        status_counts[issue.get("status", "?")] = status_counts.get(issue.get("status", "?"), 0) + 1
        prio = (issue.get("guidance") or {}).get("priority", "?")
        priority_counts[prio] = priority_counts.get(prio, 0) + 1
    relation_counts: dict[str, int] = {}
    for rel in result.get("relations", []):
        relation_counts[rel["type"]] = relation_counts.get(rel["type"], 0) + 1
    alerts = result["alerts"]
    in_issues = sum(i["n_alerts"] for i in issues)
    return {
        "status": "ok",
        "summary": {
            "as_of": result.get("as_of"),
            "alerts_pooled": len(alerts),
            "issues": total,
            "issues_with_several_alerts": sum(1 for i in issues if i["n_alerts"] > 1),
            "tracked_watch_items": sum(1 for i in issues if i["n_alerts"] == 1),
            "alerts_in_issues": in_issues,
            "single_alerts": len(alerts) - in_issues,
            "issues_by_status": status_counts,
            "issues_by_priority": priority_counts,
            "relations_by_type": relation_counts,
            "new_alert_overlap": result["overlap"],
            "grouping_stability": result["stability"],
            "link_threshold": result["link_threshold"],
            "weights": result["weights"],
            "pairs_with_shared_vehicles": result["pairs_with_shared_vehicles"],
            "pairs_scored": result["n_pairs_scored"],
            "pairs_truncated": result["pairs_truncated"],
            "pair_floor": result["pair_floor"],
            "runs": result["runs"],
            "skipped_runs": result["skipped_runs"],
            "registry": result["registry"],
            "unit_definition": result["unit_definition"],
            "warnings": result["warnings"],
        },
        "issues": {
            "items": page, "total": total, "start": start, "limit": limit, "returned_count": len(page),
            "sort_by": sort_by, "has_more": remaining > 0, "remaining_count": remaining,
            "next_start": start + len(page) if remaining > 0 else None,
        },
    }


def register(mcp: FastMCP, get_token: Callable[[Context], Awaitable[str]]) -> None:
    """Register the FQA issue-building tools on *mcp*."""

    @mcp.tool()
    async def build_alert_issues_tool(
        ctx: Context,
        analysis_ids: list[str] | None = None,
        new_analysis_ids: list[str] | None = None,
        link_threshold: float = fi.DEFAULT_LINK_THRESHOLD,
        weights: dict[str, float] | None = None,
        registry_caslib: str | None = None,
        pair_floor: float = 0.05,
        max_pairs: int = 20000,
        alert_gap_months: int = 3,
        lag_months: int = 1,
        trend_months: int = 12,
        forecast_min_months: int = 24,
        start: int = 0,
        limit: int = 10,
        sort_by: str = "priority",
        include_series: bool = False,
    ) -> dict:
        """
        Bundled FQA issue building (`knowledge/fqa/references/issue-building.md`): groups the alerts of all
        completed Emerging Issues runs into ISSUES and gives each issue a trend, relations and guidance.
        Read-only; two SAS compute calls.

        1. Describe: every production-period alert is resolved to its vehicles (units built in the alert window
           with a claim on the alert's codes). Runs with different breakouts (part, labor, model, country, state)
           are pooled.
        2. Compare: per pair of alerts that share vehicles, SAS computes the shared vehicles (Jaccard), the
           build-profile overlap (build month, geography), the repair sequence and, with enough comments, the
           text-term overlap. The components are combined with `weights`.
        3. Group: alerts are merged while the average similarity stays >= `link_threshold`. Every link names its
           reasons. `grouping_stability` shows how the result changes at threshold +/- 0.1.
        4. Match: with `registry_caslib`, alerts stored by `save_alert_issue_registry_tool` keep their issue; each
           new alert is JOINS_TRACKED, REOPENED, NEW_ISSUE or SINGLE.
        5. Per issue: vehicles counted once, population at risk, monthly failures per 1,000 vehicles with trend
           (NEW / GROWING / STABLE / COOLING / NOT_ENOUGH_HISTORY), 12-month outlook, relations to other issues
           (SHARED_CAUSE, EARLY_SIGN_TO_FAILURE, BROAD_TO_SPECIFIC) and rule-based guidance for field and
           engineering, each action with its rule id and evidence.

        Args:
            analysis_ids: Emerging Issues run IDs to pool. Default: every completed EIENTERPRISE run.
            new_analysis_ids: Runs whose alerts count as "new" in the overlap summary. Default: all pooled runs
                (an alert already in the registry is never new).
            link_threshold: Minimum combined similarity (0..1) to group alerts (default 0.5).
            weights: Similarity weights, keys `vehicles`, `build`, `text`, `sequence`
                (default 0.40 / 0.25 / 0.20 / 0.15). A component SAS could not compute is left out.
            registry_caslib: Caslib of the issue registry tables (FQAAGENT_ISSUES, FQAAGENT_ISSUE_ALERTS).
                Omit to group without matching against tracked issues.
            pair_floor: Alert pairs below this vehicle Jaccard are not scored (default 0.05).
            max_pairs: Maximum scored pairs, strongest first (default 20000).
            alert_gap_months: An issue with no alert cell for more months than this is COOLING (default 3).
            lag_months: Latest months left out of the trend because claims are still arriving (default 1).
            trend_months: Months in the trend regression (default 12).
            forecast_min_months: History needed for the 12-month outlook (default 24).
            start: Offset into the sorted issue list (default 0).
            limit: Issues to return (default 10).
            sort_by: `priority` (default; then vehicles), or a numeric issue field such as `n_units`,
                `n_alerts`, `max_score`, `max_cost_score`, `at_risk_units`.
            include_series: Also return each issue's monthly series (default False).
        """
        logger.info("--- TOOL USED: build_alert_issues_tool ---")
        token = await get_token(ctx)
        result = await compute_alert_issues(
            token, analysis_ids=analysis_ids, new_analysis_ids=new_analysis_ids, link_threshold=link_threshold,
            weights=weights, pair_floor=pair_floor, max_pairs=max_pairs, registry_caslib=registry_caslib,
            alert_gap_months=alert_gap_months, lag_months=lag_months, trend_months=trend_months,
            forecast_min_months=forecast_min_months,
        )
        return page_result(result, start=start, limit=limit, sort_by=sort_by, include_series=include_series)

    @mcp.tool()
    async def save_alert_issue_registry_tool(
        registry_caslib: str,
        ctx: Context,
        confirm: bool = False,
        analysis_ids: list[str] | None = None,
        link_threshold: float = fi.DEFAULT_LINK_THRESHOLD,
        weights: dict[str, float] | None = None,
        pair_floor: float = 0.05,
        max_pairs: int = 20000,
        snapshot_date: str | None = None,
    ) -> dict:
        """
        Stores the current issues as a snapshot in the FQA issue registry, so later runs can tell new alerts
        from tracked issues. WRITES two CAS tables in `registry_caslib`: FQAAGENT_ISSUES (one row per issue and
        snapshot, appended) and FQAAGENT_ISSUE_ALERTS (the alerts of every issue, merged by alert).

        The issues are computed exactly as by `build_alert_issues_tool` with the same grouping arguments, matched
        against the existing registry. Alerts that stay single are stored too, as watch items (an issue of
        one alert), so the same alert in a later run is recognised as tracked. With `confirm=False` (default)
        nothing is written: the tool reports what it would store. Call again with `confirm=True` after the
        user has approved.

        Args:
            registry_caslib: Caslib that holds (or will hold) the registry tables.
            confirm: True to write. False (default) for a dry run.
            analysis_ids: Emerging Issues run IDs to pool. Default: every completed EIENTERPRISE run.
            link_threshold: Minimum combined similarity to group alerts (default 0.5).
            weights: Similarity weights (see build_alert_issues_tool).
            pair_floor: Alert pairs below this vehicle Jaccard are not scored (default 0.05).
            max_pairs: Maximum scored pairs (default 20000).
            snapshot_date: Snapshot date YYYY-MM-DD (default: today). Saving twice on one date replaces
                that date's issue rows.
        """
        logger.info("--- TOOL USED: save_alert_issue_registry_tool (%s) ---", registry_caslib)
        token = await get_token(ctx)
        result = await compute_alert_issues(
            token, analysis_ids=analysis_ids, link_threshold=link_threshold, weights=weights,
            pair_floor=pair_floor, max_pairs=max_pairs, registry_caslib=registry_caslib,
        )
        if result.get("status") != "ok":
            return result
        snapshot = snapshot_date or dt.datetime.now(dt.UTC).date().isoformat()
        issue_rows = [
            {
                "issue_id": i["issue_id"], "status": "OPEN", "trend": i.get("trend"),
                "priority": (i.get("guidance") or {}).get("priority"), "n_alerts": i["n_alerts"],
                "n_units": i.get("n_units"),
            }
            for i in result["issues"]
        ]
        alert_rows = [
            {**result["alerts"][key], "issue_id": i["issue_id"]}
            for i in result["issues"]
            for key in i["alert_keys"]
            if key in result["alerts"]
        ]
        # A single alert is stored as a watch item (an issue of one alert), so that the same alert in a
        # later run, or a new alert that groups with it, is recognised as tracked.
        grouped_keys = {row["key"] for row in alert_rows}
        watch = [alert for key, alert in sorted(result["alerts"].items()) if key not in grouped_keys]
        for alert in watch:
            watch_id = fi.new_issue_id([str(alert["key"])])
            issue_rows.append({
                "issue_id": watch_id, "status": "OPEN", "trend": None, "priority": None, "n_alerts": 1,
                "n_units": alert.get("n_units"),
            })
            alert_rows.append({**alert, "issue_id": watch_id})
        plan = {
            "registry_caslib": registry_caslib,
            "snapshot_date": snapshot,
            "tables": [sas.REGISTRY_ISSUES, sas.REGISTRY_ALERTS],
            "issues": len(issue_rows) - len(watch),
            "watch_items": len(watch),
            "alerts": len(alert_rows),
            "new_issues": sum(1 for i in result["issues"] if not i["tracked"]),
            "tracked_issues": sum(1 for i in result["issues"] if i["tracked"]),
            "new_alert_overlap": result["overlap"],
        }
        if not issue_rows:
            return {"status": "empty", "message": "No issue to store: no alerts were grouped.", **plan}
        if not confirm:
            return {
                "status": "dry_run",
                "message": "Nothing was written. Call again with confirm=True to store this snapshot.",
                **plan,
            }
        try:
            program = sas.save_program(registry_caslib, issue_rows, alert_rows, snapshot)
        except sas.IssueSasError as exc:
            return {"status": "error", "message": str(exc), **plan}
        saved = await run_one_snippet(program, "save_alert_issue_registry", token)
        parsed = sas.parse_log(saved.get("log", ""))
        if not parsed["saved"]:
            return {**_fail("registry save", parsed, saved.get("log", "")), **plan}
        return {
            "status": "saved",
            "message": (
                f"Stored {len(issue_rows) - len(watch)} issues and {len(watch)} single-alert watch items "
                f"({len(alert_rows)} alerts) in caslib {registry_caslib}."
            ),
            "rows_in_registry": parsed["saved"],
            "warnings": parsed["errors"][:20],
            **plan,
        }
