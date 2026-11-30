# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the FQA issue-building helpers (no SAS Viya calls)."""

import pytest

from sas_mcp_server.helpers import fqa_issues as fi


def _pair(a, b, jaccard, build=None, text=None, seq=None):
    return {"a": a, "b": b, "jaccard": jaccard, "build_sim": build, "text_sim": text, "seq_share": seq}


# ----------------------------------------------------------------------------- compare
def test_combine_uses_only_available_components_and_rescales_weights():
    res = fi.combine_similarity(_pair("A", "B", 0.8, build=0.4))
    # vehicles 0.40 and build 0.25 are available: (0.4*0.8 + 0.25*0.4) / 0.65
    assert res["score"] == pytest.approx((0.32 + 0.10) / 0.65, abs=1e-6)
    assert res["missing"] == ["text", "sequence"]
    assert [r["component"] for r in res["reasons"]] == ["vehicles", "build"]


def test_combine_treats_sas_missing_values_as_missing_and_clamps():
    res = fi.combine_similarity(
        {"a": "A", "b": "B", "jaccard": "1.4", "build_sim": ".", "text_sim": "", "seq_share": None})
    assert res["components"] == {"vehicles": 1.0}
    assert res["score"] == 1.0
    assert set(res["missing"]) == {"build", "text", "sequence"}


def test_combine_without_any_component_scores_zero():
    assert fi.combine_similarity({"a": "A", "b": "B"})["score"] == 0.0


def test_weak_components_are_not_given_as_reasons():
    res = fi.combine_similarity(_pair("A", "B", 0.9, build=0.1))
    assert [r["label"] for r in res["reasons"]] == ["same vehicles"]


def test_score_pairs_ignores_self_pairs_and_orders_keys():
    scored = fi.score_pairs([_pair("B", "A", 0.5), _pair("A", "A", 1.0)])
    assert list(scored) == [("A", "B")]


# ----------------------------------------------------------------------------- group
def test_average_linkage_does_not_chain_weakly_connected_alerts():
    # A-B and B-C are strong, A-C is absent (0): a chain, not a group of three.
    sim = {("A", "B"): 0.9, ("B", "C"): 0.6}
    avg = fi.group_average_linkage(["A", "B", "C"], sim, 0.5)
    comp = fi.group_connected_components(["A", "B", "C"], sim, 0.5)
    assert avg == [["A", "B"], ["C"]]          # avg({A,B},C) = 0.6 / 2 = 0.3 < 0.5
    assert comp == [["A", "B", "C"]]


def test_average_linkage_merges_a_tight_group_and_is_order_independent():
    sim = {("A", "B"): 0.9, ("A", "C"): 0.8, ("B", "C"): 0.7, ("D", "E"): 0.6, ("C", "D"): 0.1}
    expected = [["A", "B", "C"], ["D", "E"], ["F"]]
    assert fi.group_average_linkage(list("ABCDEF"), sim, 0.5) == expected
    assert fi.group_average_linkage(list("FEDCBA"), sim, 0.5) == expected


def test_grouping_without_links_leaves_every_alert_single():
    assert fi.group_average_linkage(["A", "B"], {}, 0.5) == [["A"], ["B"]]


def test_adjusted_rand_index_bounds():
    same = [["A", "B"], ["C", "D"]]
    assert fi.adjusted_rand_index(same, same) == 1.0
    assert fi.adjusted_rand_index(same, [["A", "C"], ["B", "D"]]) < 0.01
    assert fi.adjusted_rand_index([["A"]], [["A"]]) == 1.0


def test_stability_reports_threshold_dependence():
    sim = {("A", "B"): 0.55, ("C", "D"): 0.9}
    st = fi.grouping_stability(list("ABCD"), sim, 0.5)
    assert st["base"] == {"issues": 2, "single_alerts": 0, "largest_issue_alerts": 2, "largest_issue_share": 0.5}
    higher = next(v for v in st["variants"] if v["variant"].endswith("0.60"))
    assert higher["issues"] == 1 and higher["agreement"] < 1.0     # A-B breaks at 0.6
    assert st["min_agreement"] == higher["agreement"]


# ----------------------------------------------------------------------------- match
def _alerts(**flags):
    return {key: {"key": key, **value} for key, value in flags.items()}


def test_group_inherits_tracked_issue_and_new_alert_joins():
    alerts = _alerts(K1={"known_issue_id": "ISS-1"}, K2={"known_issue_id": "ISS-1"}, N1={"is_new": True})
    res = fi.assign_issue_ids([["K1", "K2", "N1"]], alerts, {"ISS-1": {"status": "OPEN", "trend": "STABLE"}})
    issue = res["issues"][0]
    assert issue["issue_id"] == "ISS-1" and issue["tracked"] and not issue["reopened"]
    assert issue["n_known_alerts"] == 2 and issue["n_new_alerts"] == 1
    assert res["alert_status"] == {"N1": {"match": fi.MATCH_JOINS, "issue_id": "ISS-1"}}


@pytest.mark.parametrize("prior", [{"status": "CLOSED"}, {"status": "OPEN", "trend": "COOLING"}])
def test_new_alert_on_closed_or_cooling_issue_reopens_it(prior):
    alerts = _alerts(K1={"known_issue_id": "ISS-1"}, N1={"is_new": True})
    res = fi.assign_issue_ids([["K1", "N1"]], alerts, {"ISS-1": prior})
    assert res["alert_status"]["N1"]["match"] == fi.MATCH_REOPENED
    assert res["issues"][0]["reopened"]


def test_new_group_gets_deterministic_id_and_single_alert_is_no_issue():
    alerts = _alerts(N1={"is_new": True}, N2={"is_new": True}, N3={"is_new": True})
    res = fi.assign_issue_ids([["N2", "N1"], ["N3"]], alerts)
    assert [i["issue_id"] for i in res["issues"]] == [fi.new_issue_id(["N1", "N2"])]
    assert res["alert_status"]["N1"]["match"] == fi.MATCH_NEW
    assert res["alert_status"]["N3"] == {"match": fi.MATCH_SINGLE, "issue_id": None}
    assert fi.new_issue_id(["N1", "N2"]) == fi.new_issue_id(["N2", "N1"])


def test_single_known_alert_keeps_its_tracked_issue():
    res = fi.assign_issue_ids([["K1"]], _alerts(K1={"known_issue_id": "ISS-1"}))
    assert res["issues"][0]["issue_id"] == "ISS-1" and res["alert_status"] == {}


def test_merge_and_split_of_tracked_issues():
    alerts = _alerts(
        A1={"known_issue_id": "ISS-A"}, A2={"known_issue_id": "ISS-A"}, A3={"known_issue_id": "ISS-A"},
        B1={"known_issue_id": "ISS-B"}, N1={"is_new": True}, N2={"is_new": True},
    )
    # group 0 holds two ISS-A alerts and the ISS-B alert; group 1 holds the third ISS-A alert.
    res = fi.assign_issue_ids([["A1", "A2", "B1", "N1"], ["A3", "N2"]], alerts)
    first, second = res["issues"]
    assert first["issue_id"] == "ISS-A" and first["merged_from"] == ["ISS-B"]
    assert second["split_from"] == "ISS-A" and not second["tracked"]
    assert res["alert_status"]["N2"]["match"] == fi.MATCH_NEW


def test_overlap_summary_statement():
    status = {
        "a": {"match": fi.MATCH_JOINS}, "b": {"match": fi.MATCH_REOPENED},
        "c": {"match": fi.MATCH_NEW}, "d": {"match": fi.MATCH_SINGLE},
    }
    summary = fi.overlap_summary(status)
    assert summary["in_tracked_issues"] == 2 and summary["in_tracked_issues_share"] == 0.5
    assert summary["statement"] == "2 of 4 new alerts belong to issues that are already tracked"
    assert fi.overlap_summary({})["in_tracked_issues_share"] is None


# ----------------------------------------------------------------------------- guide
@pytest.mark.parametrize(
    ("stats", "tracked", "status", "trend"),
    [
        ({"slope": 0.4, "p_value": 0.01, "n_months": 12, "months_since_last_alert": 0}, True, "GROWING", "GROWING"),
        ({"slope": -0.4, "p_value": 0.01, "n_months": 12, "months_since_last_alert": 1}, True, "COOLING", "COOLING"),
        ({"slope": 0.4, "p_value": 0.30, "n_months": 12, "months_since_last_alert": 0}, True, "STABLE", "STABLE"),
        ({"slope": 0.4, "p_value": 0.30, "n_months": 12, "months_since_last_alert": 9}, True, "COOLING", "COOLING"),
        ({"slope": 0.4, "p_value": 0.01, "n_months": 12, "months_since_last_alert": 9}, True, "GROWING", "GROWING"),
        ({"slope": 0.4, "p_value": 0.01, "n_months": 3, "months_since_last_alert": 9}, True, "COOLING", "COOLING"),
        ({"slope": 0.4, "p_value": 0.01, "n_months": 3}, True, "NOT_ENOUGH_HISTORY", "NOT_ENOUGH_HISTORY"),
        ({"slope": ".", "p_value": ".", "n_months": 12}, True, "NOT_ENOUGH_HISTORY", "NOT_ENOUGH_HISTORY"),
        ({"slope": 0.4, "p_value": 0.01, "n_months": 12}, False, "NEW", "GROWING"),
    ],
)
def test_classify_trend(stats, tracked, status, trend):
    res = fi.classify_trend(stats, tracked=tracked)
    assert (res["status"], res["trend"]) == (status, trend)
    assert res["trend_basis"]


def test_relations_broad_shared_and_early_sign():
    rels = fi.derive_relations([
        {"a": "I1", "b": "I2", "n_a": 100, "n_b": 20, "n_shared": 18},                      # I1 contains I2
        {"a": "I3", "b": "I4", "n_a": 50, "n_b": 50, "n_shared": 20},                       # jaccard 0.25
        {"a": "I5", "b": "I6", "n_a": 40, "n_b": 40, "n_shared": 20, "n_a_before_b": 18,
         "n_b_before_a": 1, "lead_days_mean": 45},
        {"a": "I5", "b": "I9", "n_a": 40, "n_b": 40, "n_shared": 24, "n_a_before_b": 13,
         "n_b_before_a": 11},                                                               # 13:11 is chance
        {"a": "I7", "b": "I8", "n_a": 40, "n_b": 40, "n_shared": 2, "build_sim": 0.9},      # build profile only
        {"a": "I9", "b": "I0", "n_a": 40, "n_b": 40, "n_shared": 1},                        # unrelated
    ])
    by_type = {(r["type"], r["from_issue"], r["to_issue"]) for r in rels}
    assert (fi.REL_BROAD, "I1", "I2") in by_type
    assert (fi.REL_SHARED, "I3", "I4") in by_type
    assert (fi.REL_EARLY, "I5", "I6") in by_type and (fi.REL_EARLY, "I6", "I5") not in by_type
    assert (fi.REL_SHARED, "I7", "I8") not in by_type          # a build profile alone is off by default
    assert not any(r["type"] == fi.REL_EARLY and "I9" in (r["from_issue"], r["to_issue"]) for r in rels)
    assert not any("I0" in (r["from_issue"], r["to_issue"]) for r in rels)
    build_only = [{"a": "I7", "b": "I8", "n_a": 40, "n_b": 40, "n_shared": 2, "build_sim": 0.9}]
    assert [r["type"] for r in fi.derive_relations(build_only, build_min=0.7)] == [fi.REL_SHARED]
    tiny = [{"a": "T1", "b": "T2", "n_a": 3, "n_b": 6, "n_shared": 3, "build_sim": 1.0}]
    assert fi.derive_relations(tiny) == [] and len(fi.derive_relations(tiny, min_units=3)) == 1
    early = next(r for r in rels if r["type"] == fi.REL_EARLY)
    assert early["evidence"] == {
        "vehicles_in_order": 18, "vehicles_in_reverse_order": 1, "share_in_order": 0.9474, "sign_test_p": 7.63e-05,
        "pairs_tested": 2, "share_of_smaller_issue": 0.5, "lead_days_mean": 45.0,
    }


def test_sign_test_and_bonferroni_guard_against_chance_sequences():
    assert fi.sign_test_p(5, 10) == 1.0 and fi.sign_test_p(0, 0) == 1.0
    assert fi.sign_test_p(10, 10) == pytest.approx(2 / 1024)
    assert fi.sign_test_p(1, 10) == fi.sign_test_p(9, 10)
    # 9 of 10 in order: p = 0.021, significant alone, not when 100 pairs are tested
    one = {"a": "A", "b": "B", "n_a": 40, "n_b": 40, "n_shared": 10, "n_a_before_b": 9, "n_b_before_a": 1}
    assert [r["type"] for r in fi.derive_relations([one])] == [fi.REL_EARLY]
    many = [one] + [
        {"a": f"X{i}", "b": f"Y{i}", "n_a": 40, "n_b": 40, "n_shared": 10, "n_a_before_b": 5, "n_b_before_a": 5}
        for i in range(99)
    ]
    assert fi.derive_relations(many) == []
    # too little of the smaller issue is shared: a coincidental overlap, whatever the order
    thin = {"a": "A", "b": "B", "n_a": 300, "n_b": 300, "n_shared": 20, "n_a_before_b": 20, "n_b_before_a": 0}
    assert fi.derive_relations([thin]) == []


def test_guidance_names_rule_and_evidence():
    issue = {
        "issue_id": "I6", "status": "GROWING", "trend": "GROWING", "n_alerts": 4, "tracked": True,
        "at_risk_units": 37, "top_market": "USA", "top_market_share": 0.62, "window_edge_share": 0.75,
    }
    rels = [{"type": fi.REL_EARLY, "from_issue": "I5", "to_issue": "I6",
             "evidence": {"vehicles_in_order": 8, "share_of_shared_vehicles": 0.8, "lead_days_mean": 45.0}}]
    g = fi.build_guidance(issue, rels)
    assert g["priority"] == "HIGH"
    assert [a["rule"] for a in g["field"]] == ["F1", "F2", "F3"]
    assert g["field"][0]["evidence"] == {"at_risk_units": 37}
    assert g["field"][1]["evidence"]["lead_days_mean"] == 45.0
    assert [a["rule"] for a in g["engineering"]] == ["E5", "E1"]


def test_guidance_for_cooling_tracked_issue_asks_to_verify_and_close():
    issue = {"issue_id": "I1", "status": "COOLING", "trend": "COOLING", "n_alerts": 2, "tracked": True,
             "at_risk_units": 12, "months_since_last_alert": 9, "trend_basis": "no alert in recent builds",
             "rate_last": 3.5, "forecast_12m": 373.4}
    g = fi.build_guidance(issue)
    assert g["priority"] == "LOW"
    assert g["field"][0]["evidence"] == {"trend_basis": "no alert in recent builds",
                                         "failures_per_1000_last_month": 3.5, "failures_expected_12m": 373.4}
    assert [a["rule"] for a in g["field"]] == ["F4"]            # no contact campaign for a cooling issue
    assert [a["rule"] for a in g["engineering"]] == ["E4"]


def test_guidance_priority_for_new_issues_and_shared_cause():
    small = fi.build_guidance({"issue_id": "I1", "status": "NEW", "trend": "STABLE", "n_alerts": 2})
    large = fi.build_guidance({"issue_id": "I1", "status": "NEW", "trend": "STABLE", "n_alerts": 3})
    assert (small["priority"], large["priority"]) == ("MEDIUM", "HIGH")
    rels = [{"type": fi.REL_SHARED, "from_issue": "I0", "to_issue": "I1", "evidence": {"jaccard": 0.3}},
            {"type": fi.REL_BROAD, "from_issue": "I1", "to_issue": "I2", "evidence": {"shared_vehicles": 18}}]
    stable = {"issue_id": "I1", "status": "STABLE", "trend": "STABLE", "n_alerts": 2}
    eng = fi.build_guidance(stable, rels)["engineering"]
    assert [(a["rule"], a["evidence"].get("related_issue") or a["evidence"].get("specific_issue")) for a in eng] == [
        ("E2", "I2"), ("E3", "I0")]


def test_priority_rules_in_order_and_capped_actions():
    base = {"issue_id": "I1", "status": "NEW", "n_alerts": 6, "n_distinct_alerts": 2, "at_risk_units": 500}
    # the same alert seen in three runs is one alert: no HIGH from sheer repetition
    assert fi.build_guidance({**base, "trend": "STABLE"})["priority"] == "MEDIUM"
    assert fi.build_guidance({**base, "trend": "STABLE", "n_distinct_alerts": 3})["priority"] == "HIGH"
    top = fi.build_guidance({**base, "trend": "NOT_ENOUGH_HISTORY", "cost_rank": 0.97})
    assert top["priority"] == "HIGH" and top["priority_basis"] == "cost score in the top 3.0 % of the issues"
    assert [a["rule"] for a in top["field"]] == ["F1"]
    # cooling wins over everything; no root-cause start and no field review
    cool = fi.build_guidance({**base, "trend": "COOLING", "cost_rank": 0.99, "n_distinct_alerts": 5})
    assert cool["priority"] == "LOW" and [a["rule"] for a in cool["field"]] == ["F4"]
    assert "E1" not in [a["rule"] for a in cool["engineering"]]
    # a window-edge issue is held at MEDIUM unless it is growing
    edge = {**base, "trend": "STABLE", "cost_rank": 0.99, "window_edge_share": 1.0}
    assert fi.build_guidance(edge)["priority"] == "MEDIUM"
    assert fi.build_guidance({**edge, "trend": "GROWING"})["priority"] == "HIGH"
    rels = [
        {"type": fi.REL_EARLY, "from_issue": f"E{i}", "to_issue": "I1", "evidence": {"share_in_order": 0.7 + i / 100}}
        for i in range(5)
    ]
    f2 = [a for a in fi.build_guidance({**base, "trend": "STABLE"}, rels)["field"] if a["rule"] == "F2"]
    assert [a["evidence"]["early_sign_issue"] for a in f2] == ["E4", "E3", "E2"]
    assert f2[0]["evidence"]["further_early_signs"] == 2


# ----------------------------------------------------------------------------- end to end
def test_fifteen_alerts_example_from_the_slide():
    """The slide example: 15 new alerts -> 6 + 3 join tracked issues, 4 form a new one, 2 stay single."""
    known = {f"KA{i}": {"key": f"KA{i}", "known_issue_id": "ISS-A"} for i in range(2)}
    known |= {f"KB{i}": {"key": f"KB{i}", "known_issue_id": "ISS-B"} for i in range(2)}
    new_a = [f"NA{i}" for i in range(6)]
    new_b = [f"NB{i}" for i in range(3)]
    new_c = [f"NC{i}" for i in range(4)]
    singles = ["NS0", "NS1"]
    alerts = list(known.values()) + [
        {"key": k, "is_new": True, "window_edge": k == "NC0"} for k in new_a + new_b + new_c + singles
    ]
    pairs = []
    for block in (["KA0", "KA1", *new_a], ["KB0", "KB1", *new_b], new_c):
        pairs += [_pair(a, b, 0.7, build=0.8) for i, a in enumerate(block) for b in block[i + 1:]]
    pairs.append(_pair("NS0", "NA0", 0.05, build=0.2))

    grouped = fi.build_issue_groups(alerts, pairs, {"ISS-A": {"status": "OPEN"}, "ISS-B": {"status": "OPEN"}})
    assert grouped["overlap"]["statement"] == "9 of 15 new alerts belong to issues that are already tracked"
    assert grouped["overlap"]["new_issue"] == 4 and grouped["overlap"]["single"] == 2
    assert sorted(i["n_alerts"] for i in grouped["issues"]) == [4, 5, 8]
    assert grouped["stability"]["min_agreement"] == 1.0
    issue_c = next(i for i in grouped["issues"] if not i["tracked"])
    assert issue_c["window_edge_share"] == 0.25 and len(issue_c["links"]) == 6
    assert issue_c["links"][0]["reasons"][0]["label"] == "same build profile"

    stats = {
        "ISS-A": {"n_units": 1240, "slope": 0.5, "p_value": 0.01, "n_months": 18, "months_since_last_alert": 0,
                  "at_risk_units": 80},
        issue_c["issue_id"]: {"n_units": 90, "slope": 0.1, "p_value": 0.4, "n_months": 8},
    }
    final = fi.finalize_issues(
        grouped, stats, [{"a": "ISS-A", "b": issue_c["issue_id"], "n_a": 1240, "n_b": 90, "n_shared": 80}])
    by_id = {i["issue_id"]: i for i in final["issues"]}
    assert by_id["ISS-A"]["status"] == "GROWING" and by_id["ISS-A"]["guidance"]["priority"] == "HIGH"
    assert by_id["ISS-A"]["n_distinct_alerts"] == 8 and "cost_rank" in by_id["ISS-A"]
    assert by_id[issue_c["issue_id"]]["status"] == "NEW" and by_id[issue_c["issue_id"]]["trend"] == "STABLE"
    assert by_id["ISS-B"]["trend"] == "NOT_ENOUGH_HISTORY"      # SAS delivered no numbers for it
    assert final["relations"][0]["type"] == fi.REL_BROAD and final["relations"][0]["from_issue"] == "ISS-A"
    assert [a["rule"] for a in by_id["ISS-A"]["guidance"]["engineering"]] == ["E1", "E2"]

    rows = fi.registry_rows(final, "2026-11-26")
    assert len(rows["issues"]) == 3 and len(rows["issue_alerts"]) == 17
    assert rows["issues"][0].keys() >= {"ISSUE_ID", "SNAPSHOT_DATE", "STATUS", "TREND"}
