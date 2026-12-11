# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the FQA issue-building SAS programs, log parser and the two MCP tools."""

from unittest.mock import AsyncMock, patch

import pytest
import respx
from fastmcp import Client, FastMCP
from httpx import Response

from sas_mcp_server.config import VIYA_ENDPOINT
from sas_mcp_server.helpers import fqa_issue_sas as sas
from sas_mcp_server.tools import fqa_issue_tools as tools
from sas_mcp_server.tools._access import WRITE_TOOLS
from sas_mcp_server.tools.iot import register

RUNS = [
    {"short_id": "OLD1", "table": "EIENTERPRISE_ALERTS_OLD1", "is_new": False},
    {"short_id": "9NEW", "table": "EIENTERPRISE_ALERTS_9NEW", "is_new": True},
]


# ----------------------------------------------------------------------------- SAS programs
def test_pair_program_pools_runs_and_applies_limits():
    code = sas.pair_program(RUNS, pair_floor=0.1, max_pairs=50, min_comments=7)
    assert "%_iss_add_run(short=OLD1, tbl=EIENTERPRISE_ALERTS_OLD1, isnew=0);" in code
    assert "%_iss_add_run(short=9NEW, tbl=EIENTERPRISE_ALERTS_9NEW, isnew=1);" in code
    assert ">= 0.1;" in code and "set work._iss_out_p(obs=50);" in code and "n_comments >= 7" in code
    assert "_reg" not in code                       # no registry unless asked for
    assert code.rstrip().endswith("cas _iss terminate;")


def test_pair_program_reads_the_registry_when_given():
    code = sas.pair_program(RUNS, registry_caslib="Public")
    assert 'libname _reg cas caslib="Public" sessref=_iss;' in code
    assert "table.loadTable" in code                # saved tables are loaded after a CAS restart
    assert f"set _reg.{sas.REGISTRY_ALERTS};" in code and "known_issue = ISSUE_ID" in code


@pytest.mark.parametrize(
    "runs",
    [
        [{"short_id": "A; drop", "table": "T"}],
        [{"short_id": "A1", "table": "T; proc delete"}],
        [{"short_id": "A1", "table": "X" * 40}],
    ],
)
def test_programs_refuse_unsafe_identifiers(runs):
    with pytest.raises(sas.IssueSasError):
        sas.pair_program(runs)


def test_pair_program_refuses_unsafe_caslib_and_floor():
    with pytest.raises(sas.IssueSasError):
        sas.pair_program(RUNS, registry_caslib='Public"; x')
    with pytest.raises(sas.IssueSasError):
        sas.pair_program(RUNS, pair_floor=1.5)


def test_issue_program_writes_the_mapping_as_datalines():
    code = sas.issue_program(RUNS, [("21915OLD1_5_93P21823", "ISS-AB12CD34"), ("K2", "ISS-1")], lag_months=0)
    assert "21915OLD1_5_93P21823|ISS-AB12CD34\nK2|ISS-1\n;" in code
    assert "intnx(month, &_iss_asof, -0, b)" in code
    assert "select distinct m.issue_id, p.PRODUCT_ID" in code      # population counted once per issue


@pytest.mark.parametrize("mapping", [[], [("bad key;", "ISS-1")], [("K1", "ISS 1")], [("K1", "I;")]])
def test_issue_program_refuses_bad_mappings(mapping):
    with pytest.raises(sas.IssueSasError):
        sas.issue_program(RUNS, mapping)


def _alert_row(**over):
    row = {
        "issue_id": "ISS-1", "key": "K1", "run_short": "OLD1", "keyset": "PRIM_REPL_PART_CD MODEL_CD",
        "alert_type": "PRODUCTIONPERIOD", "MODEL_CD": "Galacto", "PRIM_REPL_PART_CD": "9-040",
        "start_ym": 201910, "end_ym": 201912, "issue_date": "2020-01-31", "score": 796.4, "events": None,
    }
    row.update(over)
    return row


def test_save_program_writes_rows_and_replaces_tables():
    issues = [{"issue_id": "ISS-1", "trend": "GROWING", "priority": "HIGH", "n_alerts": 2, "n_units": 610.0}]
    code = sas.save_program("Public", issues, [_alert_row()], "2026-11-26")
    assert "ISS-1|OPEN|GROWING|HIGH|2.0|610.0" in code
    row = "ISS-1|K1|OLD1|PRIM_REPL_PART_CD MODEL_CD|PRODUCTIONPERIOD|Galacto|9-040||||201910.0|201912.0|2020-01-31"
    assert row in code
    assert f'load data=work._iss_all_a casout="{sas.REGISTRY_ALERTS}" promote;' in code
    assert f'save casdata="{sas.REGISTRY_ISSUES}" casout="{sas.REGISTRY_ISSUES}" replace;' in code
    assert "table.loadTable" in code                # an unloaded registry is read before it is replaced


@pytest.mark.parametrize(
    ("issues", "alerts", "date"),
    [
        ([{"issue_id": "ISS-1"}], [_alert_row()], "26.11.2026"),
        ([{"issue_id": "ISS;1"}], [_alert_row()], "2026-11-26"),
        ([{"issue_id": "ISS-1"}], [_alert_row(MODEL_CD="Gal;acto")], "2026-11-26"),
        ([{"issue_id": "ISS-1"}], [_alert_row(key="K|1")], "2026-11-26"),
        ([], [_alert_row()], "2026-11-26"),
    ],
)
def test_save_program_refuses_unsafe_or_empty_input(issues, alerts, date):
    with pytest.raises(sas.IssueSasError):
        sas.save_program("Public", issues, alerts, date)


# ----------------------------------------------------------------------------- log parser
def _alert_line(key, run, is_new, known, model, part, start, end, units):
    return (f"ISS_A|{key}|{run}|{is_new}|{known}|PRODUCTIONPERIOD|PRIM_REPL_PART_CD MODEL_CD|{model}|{part}| | | "
            f"|{start}|{end}|2020-01-31| 49.65|48787.6|           .|           .|          {units}|          "
            f"{units + 1}|           0")


def _pair_line(a, b, n_a, n_b, shared, jac, before=0, after=0, lead=0):
    return (f"ISS_P|{a}|{b}|{n_a}|{n_b}|{shared}|{jac}|1.000000|0.900000|{before}|{after}|{lead}| .      ")


def test_parse_log_reads_rows_meta_skips_and_errors():
    log = "\n".join([
        "1    options nonotes nosource linesize=max;",
        "ISS_SKIP|7120F6DD|alert table EIENTERPRISE_ALERTS_7120F6DD is not loaded in QASANLOUT",
        "ISS_R|ISS-1|OPEN|COOLING|2026-11-01",
        "ISS_META|alerts=2|pairs=1|pairs_returned=1|asof=21945",
        _alert_line("K1", "OLD1", 0, "ISS-1", "Sigma", "9-040", 201910, 201912, 33),
        _alert_line("K2", "9NEW", 1, " ", "Sigma", "9-040", 201910, 201912, 33),
        _pair_line("K1", "K2", 33, 33, 33, "1.000000"),
        "ERROR: Something odd happened.",
        "ISS_P|too|few|fields",
        "ISS_DONE|2",
    ])
    parsed = sas.parse_log(log)
    assert parsed["done"] and parsed["meta"]["asof"] == "21945"
    assert parsed["skipped"] == [{"run_short": "7120F6DD", "reason": "alert table EIENTERPRISE_ALERTS_7120F6DD "
                                                                    "is not loaded in QASANLOUT"}]
    assert parsed["registry"] == [{"issue_id": "ISS-1", "status": "OPEN", "trend": "COOLING",
                                   "snapshot_date": "2026-11-01"}]
    first, second = parsed["alerts"]
    assert first["known_issue_id"] == "ISS-1" and first["is_new"] == 0.0 and first["events"] is None
    assert second["known_issue_id"] is None and second["n_units"] == 33.0 and second["MODEL_CD"] == "Sigma"
    assert second["PRIM_LABOR_CD"] is None and second["start_ym"] == 201910.0
    assert parsed["pairs"][0]["jaccard"] == 1.0 and parsed["pairs"][0]["text_sim"] is None
    assert len(parsed["errors"]) == 2 and "Malformed ISS_P" in parsed["errors"][1]


def test_parse_log_of_an_aborted_program_is_not_done():
    parsed = sas.parse_log("ERROR: CAS session could not be started.\n")
    assert not parsed["done"] and parsed["alerts"] == [] and parsed["errors"]


# ----------------------------------------------------------------------------- preparation
def test_prepare_alerts_flags_window_edge_per_run():
    rows = [
        {"key": "A", "run_short": "R1", "start_ym": 201801.0, "end_ym": 201803.0, "is_new": 1.0},
        {"key": "B", "run_short": "R1", "start_ym": 201802.0, "end_ym": 201802.0, "is_new": 0.0},
        {"key": "C", "run_short": "R1", "start_ym": 201803.0, "end_ym": 201812.0, "is_new": 0.0},
        {"key": "D", "run_short": "R2", "start_ym": 201912.0, "end_ym": 201912.0, "is_new": 0.0},
    ]
    alerts = {a["key"]: a for a in tools.prepare_alerts(rows)}
    assert [alerts[k]["window_edge"] for k in "ABCD"] == [True, True, False, True]
    assert alerts["A"]["is_new"] is True and alerts["A"]["start_ym"] == 201801
    assert tools._ym_add(201911, 3) == 202002 and tools._ym_add(201801, -1) == 201712


def test_prepare_pairs_sets_sequence_only_with_enough_ordered_vehicles():
    rows = [
        {"a": "A", "b": "B", "n_shared": 30.0, "n_a_before_b": 24.0, "n_b_before_a": 2.0,
         "month_sim": 1.0, "geo_sim": 0.5},
        {"a": "A", "b": "C", "n_shared": 30.0, "n_a_before_b": 0.0, "n_b_before_a": 0.0,
         "month_sim": 1.0, "geo_sim": None},
        {"a": "B", "b": "C", "n_shared": 4.0, "n_a_before_b": 4.0, "n_b_before_a": 0.0,
         "month_sim": None, "geo_sim": None},
    ]
    first, second, third = tools.prepare_pairs(rows)
    assert first["build_sim"] == 0.75 and first["seq_share"] == 0.8
    assert second["build_sim"] == 1.0 and second["seq_share"] is None      # same claims: no order
    assert third["build_sim"] is None and third["seq_share"] is None       # too few vehicles
    lead = tools.prepare_issue_pairs([{"a": "I1", "b": "I2", "n_a_before_b": 8.0, "n_b_before_a": 2.0,
                                       "lead_days_sum": 450.0}])
    assert lead[0]["lead_days_mean"] == 45.0


# ----------------------------------------------------------------------------- tools end to end
PAIR_LOG = "\n".join([
    "ISS_R|ISS-OLD|OPEN|STABLE|2026-11-01",
    "ISS_META|alerts=5|pairs=3|pairs_returned=3|asof=21945",
    _alert_line("K_OLD", "OLD1", 0, "ISS-OLD", "Galacto", "9-040", 201910, 201912, 610),
    _alert_line("K_NEW", "9NEW", 1, " ", "Galacto", "9-040", 201910, 201912, 610),
    _alert_line("K_N2", "9NEW", 1, " ", "Galacto", "2-020", 201801, 201812, 480),
    _alert_line("K_N3", "9NEW", 1, " ", "Galacto", "1-005", 201802, 201811, 470),
    _alert_line("K_N4", "9NEW", 1, " ", "Abyss", "1-010", 201805, 201809, 27),
    _pair_line("K_NEW", "K_OLD", 610, 610, 610, "1.000000"),
    _pair_line("K_N2", "K_N3", 480, 470, 400, "0.727273", before=120, after=20, lead=4200),
    _pair_line("K_N2", "K_NEW", 480, 610, 60, "0.058252"),
    "ISS_DONE|5",
])


def _issue_line(issue_id, units, pop, slope, p_value, months, idle):
    return (f"ISS_I|{issue_id}|{units}|{units + 30}|{pop}|{pop - units}|US-IL|0.620000|201801|201912|{idle}"
            f"|{slope}|{p_value}|{months}|13.5|673|           .|{months}")


def _issue_log(new_issue_id):
    return "\n".join([
        "ISS_META|asof=21945|series_end=21884",
        _issue_line("ISS-OLD", 610, 6872, "1.2862", "0.0093", 12, 1),
        _issue_line(new_issue_id, 550, 8416, "-0.0361", "0.7200", 12, 13),
        f"ISS_Q|ISS-OLD|{new_issue_id}|610|550|150|120|10|5200|0.100000",
        "ISS_S|ISS-OLD|201911|18|5171|3.4809514601",
        "ISS_S|ISS-OLD|201912|240|6872|34.924",
        "ISS_DONE|5",
    ])


@pytest.fixture
def issue_mcp(mock_env_vars):  # noqa: ARG001
    mcp = FastMCP("fqa-issue-test")

    async def fake_token(ctx):  # noqa: ARG001
        return "fake_token"

    register(mcp, fake_token)
    return mcp


def _mock_runs():
    respx.get(f"{VIYA_ENDPOINT}/iotAnalysis/analyses").mock(return_value=Response(200, json={"items": [
        {"id": "run-old", "name": "EI old", "modelName": "EIENTERPRISE_PRODUCT", "status": "Completed",
         "lastRunDate": "2026-09-01"},
        {"id": "run-new", "name": "EI new", "modelName": "EIENTERPRISE_PRODUCT", "status": "Completed",
         "lastRunDate": "2026-11-01"},
        {"id": "run-od", "name": "Emerging on demand", "modelName": "EIANALYTIC_PRODUCT", "status": "Completed"},
        {"id": "run-bad", "name": "EI failed", "modelName": "EIENTERPRISE_PRODUCT", "status": "Failed"},
    ]}))
    for rid, short in (("run-old", "old1"), ("run-new", "9new"), ("run-od", "od1")):
        respx.get(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/{rid}").mock(return_value=Response(200, json={
            "id": rid, "shortId": short,
            "modelName": "EIANALYTIC_PRODUCT" if rid == "run-od" else "EIENTERPRISE_PRODUCT",
        }))


def test_tools_are_classified():
    # Both tools submit SAS Compute/CAS snippets (server-side work, matching query_data policy).
    assert "build_alert_issues_tool" in WRITE_TOOLS
    assert "save_alert_issue_registry_tool" in WRITE_TOOLS


@pytest.mark.asyncio
@respx.mock
async def test_build_alert_issues_tool_groups_matches_and_guides(issue_mcp):
    _mock_runs()
    new_id = tools.fi.new_issue_id(["K_N2", "K_N3"])
    snippet = AsyncMock(side_effect=[{"log": PAIR_LOG}, {"log": _issue_log(new_id)}])
    with patch("sas_mcp_server.tools.fqa_issue_tools.run_one_snippet", snippet):
        async with Client(issue_mcp) as client:
            res = (await client.call_tool(
                "build_alert_issues_tool", {"registry_caslib": "Public", "include_series": True})).data

    assert snippet.call_count == 2
    pair_code, issue_code = (call.args[0] for call in snippet.call_args_list)
    assert "tbl=EIENTERPRISE_ALERTS_OLD1" in pair_code and "tbl=EIENTERPRISE_ALERTS_9NEW" in pair_code
    assert "OD1" not in pair_code and "run-bad" not in pair_code          # only completed EIENTERPRISE runs
    assert f"K_N2|{new_id}" in issue_code and "K_OLD|ISS-OLD" in issue_code and "K_N4" not in issue_code

    summary = res["summary"]
    assert res["status"] == "ok" and summary["as_of"] == "2020-01-31"
    assert (summary["alerts_pooled"], summary["issues"], summary["single_alerts"]) == (5, 2, 1)
    assert (summary["issues_with_several_alerts"], summary["tracked_watch_items"]) == (2, 0)
    assert summary["new_alert_overlap"]["statement"] == "1 of 4 new alerts belong to issues that are already tracked"
    assert summary["new_alert_overlap"]["new_issue"] == 2 and summary["new_alert_overlap"]["single"] == 1
    assert summary["issues_by_status"] == {"GROWING": 1, "NEW": 1}
    assert summary["registry"] == {"caslib": "Public", "tracked_issues": 1}

    tracked, fresh = res["issues"]["items"]                               # HIGH priority first
    assert tracked["issue_id"] == "ISS-OLD" and tracked["status"] == "GROWING" and tracked["n_units"] == 610
    assert tracked["guidance"]["priority"] == "HIGH" and tracked["at_risk_units"] == 6262
    assert tracked["guidance"]["priority_basis"] == "failure rate is growing" and tracked["n_distinct_alerts"] == 1
    assert [a["rule"] for a in tracked["guidance"]["field"]] == ["F1", "F3"]
    assert tracked["label"] == "Galacto | 9-040" and tracked["build_window"] == {"from_ym": 201910, "to_ym": 201912}
    assert tracked["series"][-1] == {"ym": 201912, "failures": 240.0, "at_risk": 6872.0, "per_1000": 34.924}
    assert tracked["outlook_12m"]["failures_expected"] is None and "12 of 24" in tracked["outlook_12m"]["reason"]
    assert tracked["links"][0]["reasons"][0]["label"] == "same vehicles"

    assert fresh["issue_id"] == new_id and fresh["status"] == "NEW" and fresh["trend"] == "COOLING"
    assert fresh["breakout"]["PRIM_REPL_PART_CD"] == ["1-005", "2-020"]
    reasons = {r["component"] for r in fresh["links"][0]["reasons"]}
    assert reasons == {"vehicles", "build", "sequence"}                   # 120 of 400 shared vehicles in order
    assert [r["type"] for r in fresh["relations"]] == [tools.fi.REL_EARLY]
    assert fresh["relations"][0]["evidence"]["lead_days_mean"] == 40.0
    assert fresh["relations"][0]["evidence"]["share_in_order"] == 0.9231
    assert [a["rule"] for a in fresh["guidance"]["field"]] == ["F2", "F3", "F4"]
    assert fresh["guidance"]["priority"] == "LOW"
    assert fresh["n_distinct_alerts"] == 2
    assert all(a["window_edge"] for a in fresh["alerts"])


@pytest.mark.asyncio
@respx.mock
async def test_build_alert_issues_tool_reports_a_failed_program(issue_mcp):
    _mock_runs()
    snippet = AsyncMock(return_value={"log": "ERROR: Table QASMartStore.CLAIM is not loaded.\n"})
    with patch("sas_mcp_server.tools.fqa_issue_tools.run_one_snippet", snippet):
        async with Client(issue_mcp) as client:
            res = (await client.call_tool("build_alert_issues_tool", {})).data
    assert res["status"] == "error" and res["stage"] == "alert pairs"
    assert res["sas_errors"] == ["ERROR: Table QASMartStore.CLAIM is not loaded."]
    assert snippet.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_build_alert_issues_tool_without_alerts_or_with_bad_weights(issue_mcp):
    _mock_runs()
    snippet = AsyncMock(return_value={"log": "ISS_SKIP|OLD1|alert table X is not loaded in QASANLOUT\nISS_DONE|0"})
    with patch("sas_mcp_server.tools.fqa_issue_tools.run_one_snippet", snippet):
        async with Client(issue_mcp) as client:
            empty = (await client.call_tool("build_alert_issues_tool", {})).data
            bad = (await client.call_tool("build_alert_issues_tool", {"weights": {"colour": 1.0}})).data
    assert empty["status"] == "empty" and empty["skipped_runs"][0]["run_short"] == "OLD1"
    assert bad["status"] == "error" and "colour" in bad["message"]
    assert snippet.call_count == 1                                         # bad weights never reach SAS


@pytest.mark.asyncio
@respx.mock
async def test_save_registry_is_a_dry_run_until_confirmed(issue_mcp):
    _mock_runs()
    new_id = tools.fi.new_issue_id(["K_N2", "K_N3"])
    snippet = AsyncMock(side_effect=[
        {"log": PAIR_LOG}, {"log": _issue_log(new_id)},
        {"log": PAIR_LOG}, {"log": _issue_log(new_id)},
        {"log": "ISS_SAVED|issues_rows=3|alert_rows=5|caslib=Public"},
    ])
    with patch("sas_mcp_server.tools.fqa_issue_tools.run_one_snippet", snippet):
        async with Client(issue_mcp) as client:
            dry = (await client.call_tool("save_alert_issue_registry_tool", {"registry_caslib": "Public"})).data
            assert snippet.call_count == 2                                 # nothing written yet
            done = (await client.call_tool(
                "save_alert_issue_registry_tool",
                {"registry_caslib": "Public", "confirm": True, "snapshot_date": "2026-11-26"})).data

    assert dry["status"] == "dry_run" and (dry["issues"], dry["alerts"], dry["new_issues"]) == (2, 5, 1)
    assert dry["watch_items"] == 1                                         # the single Abyss alert
    assert done["status"] == "saved" and done["rows_in_registry"]["alert_rows"] == "5"
    assert "2 issues and 1 single-alert watch items (5 alerts)" in done["message"]
    watch_id = tools.fi.new_issue_id(["K_N4"])
    assert f"{watch_id}|OPEN|||1.0|27.0" in snippet.call_args_list[-1].args[0]
    assert f"{watch_id}|K_N4|9NEW|" in snippet.call_args_list[-1].args[0]
    save_code = snippet.call_args_list[-1].args[0]
    assert "ISS-OLD|OPEN|GROWING|HIGH|2.0|610.0" in save_code
    assert f"{new_id}|K_N2|9NEW|PRIM_REPL_PART_CD MODEL_CD|PRODUCTIONPERIOD|Galacto|2-020" in save_code
    assert 'input("2026-11-26", yymmdd10.)' in save_code


@pytest.mark.asyncio
@respx.mock
async def test_save_registry_reports_a_failed_write(issue_mcp):
    _mock_runs()
    new_id = tools.fi.new_issue_id(["K_N2", "K_N3"])
    snippet = AsyncMock(side_effect=[
        {"log": PAIR_LOG}, {"log": _issue_log(new_id)},
        {"log": "ERROR: The caslib Public is read-only for user ram-app."},
    ])
    with patch("sas_mcp_server.tools.fqa_issue_tools.run_one_snippet", snippet):
        async with Client(issue_mcp) as client:
            res = (await client.call_tool(
                "save_alert_issue_registry_tool", {"registry_caslib": "Public", "confirm": True})).data
    assert res["status"] == "error" and res["stage"] == "registry save" and "read-only" in res["sas_errors"][0]
