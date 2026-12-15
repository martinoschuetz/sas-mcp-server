# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the report_chart helpers behind ``show_report_object``.

The helpers do the object lookup, CSV parsing, column roles and chart-kind
choice. ``execute_show`` is tested with a mock client that serves the report
content, the report metadata and the CSV export by URL.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from sas_mcp_server.helpers import report_chart_helpers as rc

CONTENT = {
    "view": {
        "sections": [
            {
                "name": "vi1",
                "label": "Overview",
                "body": {
                    "mediaContainerList": [
                        {"@element": "Visual", "ref": "ve10"},
                        {"@element": "Visual", "ref": "ve11"},
                        {"@element": "Visual", "ref": "ve12"},
                    ]
                },
            },
            {
                "name": "vi2",
                "label": "Trend",
                "body": {"mediaContainerList": [{"@element": "Visual", "ref": "ve20"}]},
            },
        ]
    },
    "visualElements": [
        {"@element": "Graph", "name": "ve10", "labelAttribute": "Bar - Origin 1"},
        {"@element": "Text", "name": "ve11", "labelAttribute": "Text 1"},
        {
            "@element": "Graph",
            "name": "ve12",
            "labelAttribute": "Sales by region",
            "editorProperties": [{"key": "graphType", "value": "pie"}, {"key": "lineThickness", "value": "2"}],
        },
        {"@element": "Graph", "name": "ve20", "labelAttribute": "Monthly sales"},
    ],
}


def _objects():
    from sas_mcp_server.helpers.report_authoring_helpers import reduce_content_outline

    return rc.flatten_objects(reduce_content_outline(CONTENT))


# --- finding the object --------------------------------------------------------


def test_flatten_carries_the_page_label():
    objs = {o["name"]: o for o in _objects()}
    assert objs["ve10"]["page"] == "Overview"
    assert objs["ve20"]["page"] == "Trend"


def test_find_by_exact_label_name_and_case():
    objs = _objects()
    assert rc.find_object(objs, "Sales by region")["object"]["name"] == "ve12"
    assert rc.find_object(objs, "ve20")["object"]["label"] == "Monthly sales"
    assert rc.find_object(objs, "  sales BY region ")["object"]["name"] == "ve12"


def test_find_by_unique_partial_label():
    assert rc.find_object(_objects(), "monthly")["object"]["name"] == "ve20"


def test_ambiguous_or_missing_ref_lists_chartable_candidates():
    objs = _objects()
    many = rc.find_object(objs, "sales")
    assert many["status"] == "choose_object"
    assert {o["name"] for o in many["objects"]} == {"ve12", "ve20"}
    none = rc.find_object(objs, "nope")
    assert none["status"] == "choose_object"
    assert "ve11" not in {o["name"] for o in none["objects"]}, "text objects carry no data"


def test_no_ref_picks_the_only_chart_or_asks():
    only = [{"name": "ve1", "label": "Chart", "type": "Graph"}, {"name": "ve2", "label": "T", "type": "Text"}]
    assert rc.find_object(only, None)["object"]["name"] == "ve1"
    assert rc.find_object(_objects(), "")["status"] == "choose_object"


# --- the kind VA uses --------------------------------------------------------------


def test_va_kind_reads_type_properties_not_style_keys():
    assert rc.va_kind(rc.find_element(CONTENT, "ve12")) == "pie"
    style_only = {"@element": "Graph", "lineThickness": "2", "barWidth": "4"}
    assert rc.va_kind(style_only) is None


def test_va_kind_falls_back_to_the_default_label():
    assert rc.va_kind(rc.find_element(CONTENT, "ve10"), "Bar - Origin 1") == "bar"
    assert rc.va_kind({"@element": "Graph"}, "Line - Date 1") == "line"
    assert rc.va_kind({"@element": "Graph"}, "Monthly sales") is None


def test_va_kind_tables():
    assert rc.va_kind({"@element": "Table"}) == "table"
    assert rc.va_kind({"@element": "Crosstab"}) == "table"


def test_va_kind_ignores_data_names():
    element = {"@element": "Graph", "data": "Line", "labelAttribute": "x"}
    assert rc.va_kind(element) is None


# --- parsing ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [("1,234.5", 1234.5), ("$12", 12.0), ("45%", 45.0), ("(3.2)", -3.2), ("-7", -7.0), (" 8 ", 8.0)],
)
def test_parse_number_formats(text, value):
    assert rc.parse_number(text) == value


@pytest.mark.parametrize("text", ["", "  ", "Asia", "2024-01", "nan", "inf", None])
def test_parse_number_rejects(text):
    assert rc.parse_number(text) is None


def test_parse_csv_strips_bom_blank_lines_and_dedupes_names():
    header, body = rc.parse_csv('﻿Region,Sales,Sales\r\nAsia,"1,000",3\r\n\r\nEurope,5\r\n')
    assert header == ["Region", "Sales", "Sales (2)"]
    assert body == [["Asia", "1,000", "3"], ["Europe", "5", ""]]


def test_parse_csv_empty():
    assert rc.parse_csv("") == ([], [])


# --- roles and kind --------------------------------------------------------------


def _shape(csv_text, **kw):
    header, body = rc.parse_csv(csv_text)
    return rc.build_chart(header, body, hint=kw.get("hint"), requested=kw.get("requested"))


def test_bar_from_category_and_measures():
    chart = _shape("Region,Sales,Profit\nAsia,10,2\nEurope,20,3\n")
    assert chart["kind"] == "bar" and chart["kind_source"] == "inferred"
    assert chart["category"] == "Region" and chart["measures"] == ["Sales", "Profit"]


def test_line_from_date_like_category():
    chart = _shape("Month,Sales\n2024-01,1\n2024-02,2\n2024-03,3\n2024-04,4\n")
    assert chart["kind"] == "line"


def test_kpi_from_a_single_measure_row():
    assert _shape("Revenue\n1234\n")["kind"] == "kpi"


def test_scatter_from_two_measures_and_no_category():
    assert _shape("x,y\n1,2\n3,4\n")["kind"] == "scatter"


def test_group_column_splits_series():
    chart = _shape("Region,Product,Sales\nAsia,A,1\nAsia,B,2\n")
    assert chart["category"] == "Region" and chart["group"] == "Product"


def test_text_only_data_is_a_table_even_with_a_hint():
    chart = _shape("Name,Comment\na,b\n", hint="bar")
    assert chart["kind"] == "table"


def test_hint_beats_inference_and_request_beats_hint():
    assert _shape("Region,Sales\nAsia,1\n", hint="pie")["kind"] == "pie"
    chart = _shape("Region,Sales\nAsia,1\n", hint="pie", requested="hbar")
    assert chart["kind"] == "hbar" and chart["kind_source"] == "requested"


def test_scatter_hint_without_two_measures_falls_back():
    assert _shape("Region,Sales\nAsia,1\nEurope,2\n", hint="scatter")["kind"] == "bar"


def test_records_parse_measures_and_keep_categories():
    header, body = rc.parse_csv('Region,Sales\nAsia,"1,000"\nEurope,\n')
    types = rc.classify_columns(header, body)
    assert rc.rows_as_records(header, body, types) == [
        {"Region": "Asia", "Sales": 1000.0},
        {"Region": "Europe", "Sales": None},
    ]


def test_validate_show():
    assert rc.validate_show(None, 300) is None
    assert rc.validate_show("donut", 300)["status"] == "invalid_request"
    assert rc.validate_show("bar", 0)["status"] == "invalid_request"
    assert rc.validate_show("bar", rc.MAX_ROWS_LIMIT + 1)["status"] == "invalid_request"


# --- execute_show with a mock client ---------------------------------------------


def _resp(status=200, json_body=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = json_body
    r.text = text
    return r


def _client(csv_text="Region,Sales\nAsia,10\nEurope,20\nAmericas,5\n", content=CONTENT, csv_status=200):
    client = AsyncMock()

    async def get(url, **kwargs):
        if url.endswith("/content"):
            return _resp(200, content) if content is not None else _resp(404)
        if "/visualAnalytics/reports/" in url and url.endswith("/csv"):
            client.export_params = kwargs.get("params")
            return _resp(csv_status, text=csv_text if csv_status < 400 else "boom")
        return _resp(200, {"name": "Retail"})

    client.get.side_effect = get
    return client


async def test_execute_show_happy_path():
    client = _client()
    out = await rc.execute_show("r1", "Sales by region", client)
    assert out["status"] == "ok"
    assert client.export_params == {"reportObject": "Sales by region"}
    assert out["report_name"] == "Retail"
    assert out["object"] == {"name": "ve12", "label": "Sales by region", "type": "Graph", "page": "Overview"}
    assert out["va_kind"] == "pie" and out["chart"]["kind"] == "pie"
    assert out["rows"][0] == {"Region": "Asia", "Sales": 10.0}
    assert out["truncated"] is False
    assert out["open_url"].endswith("reportUri=/reports/reports/r1")


async def test_execute_show_caps_rows():
    out = await rc.execute_show("r1", "ve12", _client(), max_rows=2)
    assert out["row_count"] == 2 and out["total_rows"] == 3 and out["truncated"] is True


async def test_execute_show_lists_candidates():
    out = await rc.execute_show("r1", None, _client())
    assert out["status"] == "choose_object" and out["report_name"] == "Retail"
    assert out["open_url"]


async def test_execute_show_not_found():
    out = await rc.execute_show("missing", "x", _client(content=None))
    assert out["status"] == "not_found"


async def test_execute_show_export_failure_is_structured():
    out = await rc.execute_show("r1", "ve12", _client(csv_status=500))
    assert out["status"] == "data_failed"
    assert out["http_status"] == 500 and "Open the report in VA" in out["message"]


async def test_execute_show_content_http_error_and_non_json():
    err_client = AsyncMock()
    err_client.get.return_value = _resp(503, text="service unavailable")
    out = await rc.execute_show("r1", "ve12", err_client)
    assert out["status"] == "content_failed"
    assert out["http_status"] == 503

    bad_json_resp = _resp(200, text="<html>not json</html>")
    bad_json_resp.json.side_effect = ValueError("not json")
    bad_client = AsyncMock()
    bad_client.get.return_value = bad_json_resp
    out2 = await rc.execute_show("r1", "ve12", bad_client)
    assert out2["status"] == "content_failed"
    assert "non-JSON" in out2["message"]


async def test_execute_show_rejects_path_traversal_report_id():
    client = _client()
    with pytest.raises(ValueError, match="Invalid URL path segment"):
        await rc.execute_show("../../identities/users", "ve12", client)
    client.get.assert_not_called()


async def test_execute_show_auto_resolves_single_object_report():
    single_content = {
        "view": {
            "sections": [
                {
                    "name": "vi1",
                    "label": "Summary",
                    "body": {"mediaContainerList": [{"@element": "Visual", "ref": "ve1"}]},
                }
            ]
        },
        "visualElements": [
            {"@element": "Graph", "name": "ve1", "labelAttribute": "Bar - Total Revenue"},
        ],
    }
    client = _client(
        csv_text="Quarter,Revenue\nQ1 2026,120\nQ2 2026,180\n",
        content=single_content,
    )
    out = await rc.execute_show("r-single", None, client)
    assert out["status"] == "ok"
    assert out["object"]["name"] == "ve1"
    assert out["chart"]["kind"] == "bar"
    assert out["row_count"] == 2


async def test_show_report_object_mcp_tool_end_to_end_and_view_binding():
    """End-to-end FastMCP registration, read-only exposure, MCP Apps view binding, and tool execution."""
    from unittest.mock import patch

    from fastmcp import Client, FastMCP

    from sas_mcp_server import tools

    mcp = FastMCP("show-report-object-test")

    async def get_token(ctx):
        return "tok"

    tools.register_tools(mcp, get_token, tiers="3", read_only=True, apps=True)
    mock_client = _client()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    async with Client(mcp) as client:
        listed_tools = await client.list_tools()
        tool_map = {t.name: t for t in listed_tools}
        assert "show_report_object" in tool_map
        meta = tool_map["show_report_object"].meta or {}
        view_uri = meta.get("ui", {}).get("resourceUri")
        assert isinstance(view_uri, str)
        assert view_uri.startswith("ui://sas-viya/va-chart/show_report_object.")
        assert view_uri.endswith(".html")

        # The va-chart view HTML is readable as an MCP Apps resource and uses no unsafe DOM sinks.
        resources = await client.list_resources()
        res_uris = {str(r.uri) for r in resources}
        assert view_uri in res_uris
        rendered = await client.read_resource(view_uri)
        html_text = rendered[0].text
        assert "choose_object" in html_text
        assert "innerHTML" not in html_text
        assert "eval(" not in html_text

        # Validation error short-circuits before opening a Viya client.
        bad = (
            await client.call_tool(
                "show_report_object",
                {"report_id": "r1", "chart_type": "radar"},
            )
        ).data
        assert bad["status"] == "invalid_request"

        # Valid call resolves the object and returns interactive chart data.
        with patch("sas_mcp_server.tools._common.make_client", return_value=mock_client):
            ok = (
                await client.call_tool(
                    "show_report_object",
                    {"report_id": "r1", "report_object": "ve12", "chart_type": "hbar", "max_rows": 2},
                )
            ).data
        assert ok["status"] == "ok"
        assert ok["chart"]["kind"] == "hbar"
        assert ok["chart"]["kind_source"] == "requested"
        assert ok["row_count"] == 2
        assert ok["truncated"] is True


# --- show_chart_data ----------------------------------------------------------------


def _inline(**kw):
    args = {
        "title": "Claims by part",
        "kind": "bar",
        "category": "Part",
        "measures": ["Claims", "Cost"],
        "rows": [{"Part": "Pump", "Claims": 12, "Cost": "1,200"}, {"Part": "Valve", "Claims": 7, "Cost": None}],
    }
    args.update(kw)
    return rc.execute_inline(**args)


def test_inline_has_the_show_report_object_shape():
    res = _inline(subtitle="Model A", source="FQA agent", open_url="https://viya.example/x")
    assert res["status"] == "ok"
    assert res["object"] == {"name": None, "label": "Claims by part", "type": "Graph", "page": "Model A"}
    assert res["report_name"] == "FQA agent" and res["open_url"] == "https://viya.example/x"
    assert res["chart"]["kind"] == "bar" and res["chart"]["category"] == "Part"
    assert res["chart"]["column_types"] == {"Part": "category", "Claims": "measure", "Cost": "measure"}
    assert res["columns"] == ["Part", "Claims", "Cost"]
    assert res["rows"][0] == {"Part": "Pump", "Claims": 12, "Cost": 1200.0}
    assert res["rows"][1]["Cost"] is None
    assert res["row_count"] == 2 and res["truncated"] is False


def test_inline_orders_named_columns_first_and_keeps_extra_ones_as_categories():
    res = _inline(rows=[{"Note": "x", "Claims": 1, "Part": "Pump", "Cost": 2}], measures=["Claims"])
    assert res["columns"] == ["Part", "Claims", "Note", "Cost"]
    assert res["chart"]["column_types"]["Cost"] == "category"


def test_inline_group_only_for_bar_and_line():
    rows = [{"Month": "2026-01", "Model": "A", "Claims": 3}]
    assert (
        _inline(kind="line", category="Month", group="Model", measures=["Claims"], rows=rows)["chart"]["group"]
        == "Model"
    )
    assert (
        _inline(kind="pie", category="Month", group="Model", measures=["Claims"], rows=rows)["chart"]["group"] is None
    )


def test_inline_table_needs_no_measures():
    res = _inline(kind="table", measures=None, category=None)
    assert res["status"] == "ok" and res["object"]["type"] == "Table"


@pytest.mark.parametrize(
    ("kw", "fragment"),
    [
        ({"title": "  "}, "title"),
        ({"kind": "donut"}, "kind must be one of"),
        ({"rows": []}, "non-empty"),
        ({"rows": ["a"]}, "non-empty"),
        ({"measures": None}, "at least one measure"),
        ({"kind": "scatter", "measures": ["Claims"]}, "two measures"),
        ({"category": "Dealer"}, "Dealer"),
        ({"open_url": "javascript:alert(1)"}, "http"),
        ({"rows": [{f"c{i}": i for i in range(13)}], "category": None, "measures": ["c0"]}, "12 columns"),
    ],
)
def test_inline_refuses_bad_requests(kw, fragment):
    res = _inline(**kw)
    assert res["status"] == "invalid_request"
    assert fragment in res["message"]


def test_inline_row_cap():
    res = _inline(rows=[{"Part": str(i), "Claims": i, "Cost": i} for i in range(rc.MAX_ROWS_LIMIT + 1)])
    assert res["status"] == "invalid_request"


async def test_show_chart_data_mcp_tool_end_to_end_and_view_binding():
    """End-to-end FastMCP registration, read-only exposure, JSON coercion, and va-chart view binding."""
    from fastmcp import Client, FastMCP

    from sas_mcp_server import tools

    mcp = FastMCP("show-chart-data-test")

    async def get_token(ctx):
        return "tok"

    tools.register_tools(mcp, get_token, tiers="3", read_only=True, apps=True)
    async with Client(mcp) as client:
        listed_tools = await client.list_tools()
        tool_map = {t.name: t for t in listed_tools}
        assert "show_chart_data" in tool_map
        meta = tool_map["show_chart_data"].meta or {}
        view_uri = meta.get("ui", {}).get("resourceUri")
        assert isinstance(view_uri, str)
        assert view_uri.startswith("ui://sas-viya/va-chart/show_chart_data.")
        assert view_uri.endswith(".html")

        # Accepts JSON-encoded string inputs (BeforeValidator coercion) and returns chart shape.
        ok = (
            await client.call_tool(
                "show_chart_data",
                {
                    "title": "FQA Pareto",
                    "kind": "bar",
                    "category": "Part",
                    "measures": "Claims",
                    "rows": '[{"Part":"Pump","Claims":12},{"Part":"Valve","Claims":7}]',
                },
            )
        ).data
        assert ok["status"] == "ok"
        assert ok["chart"]["kind"] == "bar"
        assert ok["rows"] == [{"Part": "Pump", "Claims": 12}, {"Part": "Valve", "Claims": 7}]

        # Rejects non-http(s) open_url cleanly.
        bad = (
            await client.call_tool(
                "show_chart_data",
                {
                    "title": "Bad link",
                    "kind": "bar",
                    "category": "Part",
                    "measures": ["Claims"],
                    "rows": [{"Part": "Pump", "Claims": 12}],
                    "open_url": "javascript:alert(1)",
                },
            )
        ).data
        assert bad["status"] == "invalid_request"


# --- bar_line (Pareto), confidence/control bands, reference lines & reload config ---


def test_va_kind_recognizes_pareto_and_dual_axis_bar_line():
    assert rc.va_kind({"@element": "Graph", "graphType": "pareto"}) == "bar_line"
    assert rc.va_kind({"@element": "Graph", "templateType": "dualAxisBarLine"}) == "bar_line"
    assert rc.va_kind({"@element": "Graph"}, label="Pareto - Primary Labor Code") == "bar_line"


def test_build_chart_bar_line_requires_two_measures_on_hint():
    chart_two = rc.build_chart(
        ["Part", "Claims", "Cumulative %"],
        [["Pump", "40", "66.7%"], ["Valve", "20", "100%"]],
        hint="bar_line",
        requested=None,
    )
    assert chart_two["kind"] == "bar_line"
    assert chart_two["kind_source"] == "va"

    chart_one = rc.build_chart(
        ["Part", "Claims"],
        [["Pump", "40"], ["Valve", "20"]],
        hint="bar_line",
        requested=None,
    )
    assert chart_one["kind"] == "bar"
    assert chart_one["kind_source"] == "inferred"


def test_inline_bar_line_pareto_and_right_axis_reference_line():
    res = rc.execute_inline(
        title="Primary Labor Code Pareto",
        kind="bar_line",
        category="Labor Code",
        measures=["Claims", "Cumulative %"],
        rows=[
            {"Labor Code": "9-040", "Claims": 335, "Cumulative %": "55.8%"},
            {"Labor Code": "2-020", "Claims": 165, "Cumulative %": "83.3%"},
            {"Labor Code": "1-005", "Claims": 100, "Cumulative %": "100%"},
        ],
        reference_lines=[{"value": 80, "label": "80% Pareto", "style": "dashed", "axis": "right"}],
    )
    assert res["status"] == "ok"
    assert res["chart"]["kind"] == "bar_line"
    assert res["chart"]["measures"] == ["Claims", "Cumulative %"]
    assert res["chart"]["reference_lines"] == [
        {"value": 80.0, "label": "80% Pareto", "style": "dashed", "axis": "right"}
    ]
    assert res["rows"][0]["Cumulative %"] == 55.8

    too_few = rc.execute_inline(
        title="Bad Pareto",
        kind="bar_line",
        category="Labor Code",
        measures=["Claims"],
        rows=[{"Labor Code": "9-040", "Claims": 335}],
    )
    assert too_few["status"] == "invalid_request"
    assert "bar_line" in too_few["message"]


def test_inline_line_with_confidence_band_and_reference_lines():
    res = rc.execute_inline(
        title="Event Forecast (95% CI)",
        kind="line",
        category="Month",
        measures=["Forecast"],
        band_lower="Lower 95%",
        band_upper="Upper 95%",
        reference_lines=[
            {"value": 120, "label": "UCL (+2σ)", "style": "dashed"},
            {"value": 60, "label": "CL", "style": "solid"},
        ],
        rows=[
            {"Month": "2026-01", "Forecast": 80, "Lower 95%": "65.5", "Upper 95%": "94.5"},
            {"Month": "2026-02", "Forecast": 95, "Lower 95%": 78, "Upper 95%": 112},
        ],
    )
    assert res["status"] == "ok"
    assert res["chart"]["band"] == {"lower": "Lower 95%", "upper": "Upper 95%"}
    assert res["chart"]["column_types"]["Lower 95%"] == "measure"
    assert res["chart"]["column_types"]["Upper 95%"] == "measure"
    assert res["rows"][0]["Lower 95%"] == 65.5
    assert res["rows"][0]["Upper 95%"] == 94.5
    assert len(res["chart"]["reference_lines"]) == 2


def test_inline_band_and_reference_line_validation_errors():
    base_rows = [{"Month": "2026-01", "Val": 10, "Lo": 5, "Hi": 15}]
    res1 = rc.execute_inline(
        title="Half band", kind="line", category="Month", measures=["Val"], rows=base_rows, band_lower="Lo"
    )
    assert res1["status"] == "invalid_request"
    assert "both be set" in res1["message"]

    res2 = rc.execute_inline(
        title="Missing band",
        kind="line",
        category="Month",
        measures=["Val"],
        rows=base_rows,
        band_lower="Lo",
        band_upper="Nope",
    )
    assert res2["status"] == "invalid_request"
    assert "Nope" in res2["message"]

    for bad_refs, needle in [
        ([{"value": "abc"}], "finite number"),
        ([{"value": float("nan")}], "finite number"),
        ([{"value": True}], "finite number"),
        ([{"value": 10, "style": "wavy"}], "style"),
        ([{"value": 10, "axis": "top"}], "axis"),
        ([{"value": i} for i in range(rc.MAX_REFERENCE_LINES + 1)], "at most"),
    ]:
        err = rc.execute_inline(
            title="Bad refs",
            kind="line",
            category="Month",
            measures=["Val"],
            rows=base_rows,
            reference_lines=bad_refs,
        )
        assert err["status"] == "invalid_request", f"expected error for {bad_refs}"
        assert needle in err["message"]


async def test_show_chart_data_tool_bar_line_band_and_ref_coercion():
    from fastmcp import Client, FastMCP

    from sas_mcp_server import tools

    mcp = FastMCP("show-chart-data-rich-test")

    async def get_token(ctx):
        return "tok"

    tools.register_tools(mcp, get_token, tiers="3", read_only=True, apps=True)
    async with Client(mcp) as client:
        res = (
            await client.call_tool(
                "show_chart_data",
                {
                    "title": "Control Trend",
                    "kind": "line",
                    "category": "Month",
                    "measures": ["Rate"],
                    "band_lower": "LCL",
                    "band_upper": "UCL",
                    "reference_lines": '[{"value": 1.5, "label": "CL", "style": "solid"}]',
                    "rows": [
                        {"Month": "2026-01", "Rate": 1.4, "LCL": 0.9, "UCL": 2.1},
                        {"Month": "2026-02", "Rate": 2.3, "LCL": 0.9, "UCL": 2.1},
                    ],
                },
            )
        ).data
        assert res["status"] == "ok"
        assert res["chart"]["band"] == {"lower": "LCL", "upper": "UCL"}
        assert res["chart"]["reference_lines"] == [{"value": 1.5, "label": "CL", "style": "solid", "axis": "left"}]


def test_va_chart_html_contains_bar_line_band_and_ref_support():
    from pathlib import Path

    view_path = Path(__file__).resolve().parents[1] / "src" / "sas_mcp_server" / "ui" / "views" / "va-chart.html"
    html = view_path.read_text(encoding="utf-8")
    assert '<option value="bar_line">' in html
    assert "function drawBarLine(" in html
    assert "function drawRefLines(" in html
    assert "band-fill" in html


def test_main_uses_mcp_reload_default_false(monkeypatch):
    from unittest.mock import MagicMock

    from sas_mcp_server import config
    from sas_mcp_server import main as app_main

    assert config.MCP_RELOAD is False
    run_mock = MagicMock()
    monkeypatch.setattr(app_main.uvicorn, "run", run_mock)
    monkeypatch.setattr(app_main, "MCP_RELOAD", False)
    app_main.main()
    run_mock.assert_called_once_with(
        "sas_mcp_server.mcp_server:app", host="0.0.0.0", port=app_main.HOST_PORT, reload=False
    )

    run_mock.reset_mock()
    monkeypatch.setattr(app_main, "MCP_RELOAD", True)
    app_main.main()
    run_mock.assert_called_once_with(
        "sas_mcp_server.mcp_server:app", host="0.0.0.0", port=app_main.HOST_PORT, reload=True
    )
