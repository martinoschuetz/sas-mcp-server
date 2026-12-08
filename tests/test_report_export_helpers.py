# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the report_export helpers — pure logic, no MCP or network.

These exercise the validation and query-param building that back the
``export_report`` tool, which is the reusability win of the helpers split.
"""

import json
from typing import Any

import httpx
import pytest
from fastmcp import Client, FastMCP

from sas_mcp_server.helpers import report_export_helpers
from sas_mcp_server.helpers.report_export_helpers import (
    REPORT_EXPORT_FORMATS,
    SVG_ERROR_PATTERNS,
    ReportExportRequest,
    build_export_params,
    get_report_xml_helper,
    put_report_xml_helper,
    scan_svg_for_errors,
    validate_export_request,
    verify_report_rendering_helper,
)
from sas_mcp_server.tools import reports as report_tools


def _req(**kw):
    kw.setdefault("report_id", "rep1")
    return ReportExportRequest(**kw)


# --- request normalisation ------------------------------------------------


def test_request_normalises_none_objects():
    assert _req(export_format="summary", report_objects=None).report_objects == []


def test_request_normalises_string_object():
    assert _req(export_format="csv", report_objects="ve1").report_objects == ["ve1"]


# --- validation -----------------------------------------------------------


def test_validate_unsupported_format():
    err = validate_export_request(_req(export_format="docx"))
    assert err["status"] == "unsupported_format"
    assert "package" in err["supported"]


def test_validate_summary_rejects_objects():
    err = validate_export_request(_req(export_format="summary", report_objects=["ve1"]))
    assert err["status"] == "invalid_request"


def test_validate_data_requires_object():
    err = validate_export_request(_req(export_format="csv"))
    assert err["status"] == "invalid_request"


def test_validate_data_rejects_multiple_objects():
    err = validate_export_request(_req(export_format="xlsx", report_objects=["a", "b"]))
    assert err["status"] == "invalid_request"


def test_validate_image_requires_size():
    err = validate_export_request(_req(export_format="png", report_objects=["ve1"]))
    assert err["status"] == "invalid_request"


def test_validate_accepts_valid_requests():
    assert validate_export_request(_req(export_format="package")) is None
    assert validate_export_request(
        _req(export_format="package", report_objects=["a", "b"])
    ) is None
    assert validate_export_request(
        _req(export_format="png", report_objects=["ve1"], image_size="800px,600px")
    ) is None
    assert validate_export_request(_req(export_format="csv", report_objects=["ve1"])) is None


# --- param building -------------------------------------------------------


def test_params_multi_object_comma_joined():
    fmt = REPORT_EXPORT_FORMATS["package"]
    params = build_export_params(fmt, _req(export_format="package", report_objects=["a", "b"]))
    assert params == {"reportObjects": "a,b"}


def test_params_single_object_uses_singular_key():
    fmt = REPORT_EXPORT_FORMATS["csv"]
    params = build_export_params(fmt, _req(export_format="csv", report_objects=["ve1"]))
    assert params == {"reportObject": "ve1"}


def test_params_image_includes_size():
    fmt = REPORT_EXPORT_FORMATS["png"]
    params = build_export_params(
        fmt, _req(export_format="png", report_objects=["ve1"], image_size="800px,600px")
    )
    assert params["reportObject"] == "ve1"
    assert params["size"] == "800px,600px"


def test_params_pdf_passes_options_as_strings():
    fmt = REPORT_EXPORT_FORMATS["pdf"]
    params = build_export_params(
        fmt, _req(export_format="pdf", options={"orientation": "landscape", "includeCoverPage": True})
    )
    assert params["orientation"] == "landscape"
    assert params["includeCoverPage"] == "True"


def test_params_summary_has_none():
    fmt = REPORT_EXPORT_FORMATS["summary"]
    assert build_export_params(fmt, _req(export_format="summary")) == {}


# --- BIRD XML & live multi-section rendering verification -----------------

_TEST_VIYA = "https://test.viya.com"
_TWO_SECTION_XML = (
    '<SASReport xmlns="http://www.sas.com/sasreportmodel/bird-4.53.0">'
    '<View><Section name="vi1" label="Fleet Overview"/>'
    '<Section name="vi2" label="Sensor Diagnostics"/></View>'
    "</SASReport>"
)

_THREE_SECTION_XML = (
    '<SASReport xmlns="http://www.sas.com/sasreportmodel/bird-4.53.0">'
    '<View><Section name="vi1" label="Fleet Overview"/>'
    '<Section name="vi2" label="Sensor Diagnostics"/>'
    '<Section name="vi3" label="Episode Matrix"/></View>'
    "</SASReport>"
)


def _tool_result(call) -> dict[str, Any]:
    return call.data if call.data is not None else json.loads(call.content[0].text)


def test_scan_svg_for_errors_detects_all_patterns_and_ignores_clean_svg():
    hits, snippets = scan_svg_for_errors("<svg><text>Chiller Fleet KPI: 99.4%</text></svg>")
    assert hits == []
    assert snippets == []

    for pat in SVG_ERROR_PATTERNS:
        svg = f"<svg><text>Banner: {pat.title()} in visual ve10</text></svg>"
        found, snips = scan_svg_for_errors(svg)
        assert pat in found
        assert snips


@pytest.mark.asyncio
async def test_verify_report_rendering_helper_polls_and_scans_sections(monkeypatch):
    monkeypatch.setattr(report_export_helpers, "VIYA_ENDPOINT", _TEST_VIYA)
    polls: dict[str, int] = {}
    post_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if method == "GET" and path == "/reports/reports/rep-1/content":
            return httpx.Response(200, text=_TWO_SECTION_XML)
        if method == "POST" and path == "/reportImages/jobs":
            body = json.loads(request.content.decode("utf-8"))
            post_bodies.append(body)
            assert body["selectionType"] == "perSection"
            assert body["layoutType"] == "entireSection"
            assert "sectionIndex" not in body
            job_id = f"job-{len(post_bodies)}"
            polls[job_id] = 0
            return httpx.Response(201, json={"id": job_id, "state": "running"})
        if method == "GET" and path.startswith("/reportImages/jobs/") and path.endswith("/state"):
            job_id = path.split("/")[3]
            polls[job_id] += 1
            return httpx.Response(200, text="running" if polls[job_id] == 1 else "completed")
        if method == "GET" and path.startswith("/reportImages/jobs/job-"):
            job_id = path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "id": job_id,
                    "state": "completed",
                    "images": [
                        {"sectionIndex": 0, "links": [{"rel": "image", "href": "/images/sec-0"}]},
                        {"sectionIndex": 1, "links": [{"rel": "image", "href": "/images/sec-1"}]},
                    ],
                },
            )
        if method == "GET" and path == "/images/sec-0":
            return httpx.Response(200, text="<svg><text>Healthy Overview</text></svg>")
        if method == "GET" and path == "/images/sec-1":
            return httpx.Response(200, text="<svg><text>Cannot display the visual.</text></svg>")
        return httpx.Response(404, json={"message": f"unrouted {method} {path}"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=_TEST_VIYA) as client:
        res_all = await verify_report_rendering_helper("rep-1", client, sections="all", poll_interval_s=0)
        assert len(post_bodies) == 1
        assert res_all["status"] == "fail"
        assert res_all["total_sections"] == 2
        assert res_all["failed_sections"] == [1]
        assert res_all["sections"][0]["label"] == "Fleet Overview"
        assert res_all["sections"][0]["error_hits"] == []
        assert res_all["sections"][1]["label"] == "Sensor Diagnostics"
        assert "cannot display" in res_all["sections"][1]["error_hits"]

        res_first_only = await verify_report_rendering_helper("rep-1", client, sections=[0], poll_interval_s=0)
        assert len(post_bodies) == 2
        assert res_first_only["status"] == "pass"
        assert res_first_only["failed_sections"] == []


@pytest.mark.asyncio
async def test_verify_report_rendering_helper_catches_section_2_error_and_maps_section_index(monkeypatch):
    """Single perSection POST scans each section's own SVG independently (out-of-order and positional)."""
    monkeypatch.setattr(report_export_helpers, "VIYA_ENDPOINT", _TEST_VIYA)
    post_count = 0
    images_mode = "out_of_order"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        path, method = request.url.path, request.method
        if method == "GET" and path == "/reports/reports/rep-3/content":
            return httpx.Response(200, text=_THREE_SECTION_XML)
        if method == "POST" and path == "/reportImages/jobs":
            post_count += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body["selectionType"] == "perSection"
            assert "sectionIndex" not in body
            if images_mode == "out_of_order":
                # Deliberately return sections out of order with explicit sectionIndex
                images = [
                    {"sectionIndex": 2, "links": [{"rel": "image", "href": "/images/s2"}]},
                    {"sectionIndex": 0, "links": [{"rel": "image", "href": "/images/s0"}]},
                    {"sectionIndex": 1, "links": [{"rel": "image", "href": "/images/s1"}]},
                ]
            else:
                # Missing sectionIndex falls back to list position (0, 1, 2)
                images = [
                    {"links": [{"rel": "image", "href": "/images/s0"}]},
                    {"links": [{"rel": "image", "href": "/images/s1"}]},
                    {"links": [{"rel": "image", "href": "/images/s2"}]},
                ]
            return httpx.Response(201, json={"id": f"job-{post_count}", "state": "completed", "images": images})
        if method == "GET" and path == "/images/s0":
            return httpx.Response(200, text="<svg><text>Section 0 Clean</text></svg>")
        if method == "GET" and path == "/images/s1":
            return httpx.Response(200, text="<svg><text>Section 1 Clean</text></svg>")
        if method == "GET" and path == "/images/s2":
            return httpx.Response(
                200,
                text="<svg><text>Insufficient information to fulfill the request.</text></svg>",
            )
        return httpx.Response(404, json={"message": f"unrouted {method} {path}"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=_TEST_VIYA) as client:
        # 1. Explicit out-of-order sectionIndex: Section 0 & 1 clean, Section 2 fails
        res = await verify_report_rendering_helper("rep-3", client, sections="all", poll_interval_s=0)
        assert post_count == 1
        assert res["status"] == "fail"
        assert res["total_sections"] == 3
        assert res["failed_sections"] == [2]
        assert res["sections"][0]["error_hits"] == []
        assert res["sections"][1]["error_hits"] == []
        assert "insufficient information" in res["sections"][2]["error_hits"]

        # 2. Positional fallback when sectionIndex is omitted
        images_mode = "positional"
        res_pos = await verify_report_rendering_helper("rep-3", client, sections="all", poll_interval_s=0)
        assert post_count == 2
        assert res_pos["status"] == "fail"
        assert res_pos["failed_sections"] == [2]
        assert res_pos["sections"][0]["error_hits"] == []
        assert res_pos["sections"][1]["error_hits"] == []
        assert "insufficient information" in res_pos["sections"][2]["error_hits"]

        # 3. Subset sections=[0] passes even when Section 2 has an error
        res_sub = await verify_report_rendering_helper("rep-3", client, sections=[0], poll_interval_s=0)
        assert post_count == 3
        assert res_sub["status"] == "pass"
        assert res_sub["failed_sections"] == []
        assert len(res_sub["sections"]) == 1
        assert res_sub["sections"][0]["index"] == 0
        assert res_sub["sections"][0]["error_hits"] == []


@pytest.mark.asyncio
async def test_verify_report_rendering_helper_fetches_detail_when_post_returns_pending_image_stubs(monkeypatch):
    """Cold Viya jobs return pending images[] stubs without links on POST; detail GET must still run."""
    monkeypatch.setattr(report_export_helpers, "VIYA_ENDPOINT", _TEST_VIYA)
    detail_gets: list[str] = []
    job_mode = "fail_sec2"

    def handler(request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if method == "GET" and path == "/reports/reports/rep-cold/content":
            return httpx.Response(200, text=_THREE_SECTION_XML)
        if method == "POST" and path == "/reportImages/jobs":
            job_id = "cold-1" if job_mode == "fail_sec2" else "cold-2"
            return httpx.Response(
                201,
                json={
                    "id": job_id,
                    "state": "running",
                    "images": [
                        {"sectionIndex": 0, "state": "pending"},
                        {"sectionIndex": 1, "state": "pending"},
                        {"sectionIndex": 2, "state": "pending"},
                    ],
                },
            )
        if method == "GET" and path in {"/reportImages/jobs/cold-1/state", "/reportImages/jobs/cold-2/state"}:
            return httpx.Response(200, text="completed")
        if method == "GET" and path in {"/reportImages/jobs/cold-1", "/reportImages/jobs/cold-2"}:
            detail_gets.append(path)
            sec2_href = "/images/cold-s2-err" if path.endswith("cold-1") else "/images/cold-s2-ok"
            return httpx.Response(
                200,
                json={
                    "id": path.rsplit("/", 1)[-1],
                    "state": "completed",
                    "images": [
                        {"sectionIndex": 0, "links": [{"rel": "image", "href": "/images/cold-s0"}]},
                        {"sectionIndex": 1, "links": [{"rel": "image", "href": "/images/cold-s1"}]},
                        {"sectionIndex": 2, "links": [{"rel": "image", "href": sec2_href}]},
                    ],
                },
            )
        if method == "GET" and path == "/images/cold-s0":
            return httpx.Response(200, text="<svg><text>Section 0 Clean</text></svg>")
        if method == "GET" and path == "/images/cold-s1":
            return httpx.Response(200, text="<svg><text>Section 1 Clean</text></svg>")
        if method == "GET" and path == "/images/cold-s2-err":
            return httpx.Response(
                200,
                text="<svg><text>Insufficient information to fulfill the request.</text></svg>",
            )
        if method == "GET" and path == "/images/cold-s2-ok":
            return httpx.Response(200, text="<svg><text>Section 2 Clean</text></svg>")
        return httpx.Response(404, json={"message": f"unrouted {method} {path}"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=_TEST_VIYA) as client:
        res_fail = await verify_report_rendering_helper("rep-cold", client, sections="all", poll_interval_s=0)
        assert detail_gets == ["/reportImages/jobs/cold-1"]
        assert res_fail["status"] == "fail"
        assert res_fail["total_sections"] == 3
        assert res_fail["failed_sections"] == [2]
        assert res_fail["sections"][0]["error_hits"] == []
        assert res_fail["sections"][1]["error_hits"] == []
        assert "insufficient information" in res_fail["sections"][2]["error_hits"]

        job_mode = "clean_all"
        res_pass = await verify_report_rendering_helper("rep-cold", client, sections="all", poll_interval_s=0)
        assert detail_gets == ["/reportImages/jobs/cold-1", "/reportImages/jobs/cold-2"]
        assert res_pass["status"] == "pass"
        assert res_pass["total_sections"] == 3
        assert res_pass["failed_sections"] == []
        assert all(sec["error_hits"] == [] and sec["svg_bytes"] > 0 for sec in res_pass["sections"])


@pytest.mark.asyncio
async def test_get_and_put_report_xml_helpers(monkeypatch):
    monkeypatch.setattr(report_export_helpers, "VIYA_ENDPOINT", _TEST_VIYA)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, method = request.url.path, request.method
        if method == "GET" and path == "/reports/reports/rep-1/content":
            return httpx.Response(200, text=_TWO_SECTION_XML, headers={"ETag": '"etag-xml-1"'})
        if method == "GET" and path == "/reports/reports/rep-1":
            return httpx.Response(200, json={"id": "rep-1"}, headers={"ETag": '"etag-meta-2"'})
        if method == "PUT" and path == "/reports/reports/rep-1/content":
            assert request.headers.get("If-Match") == '"etag-meta-2"'
            assert request.headers.get("Content-Type") == "application/vnd.sas.report.content+xml"
            return httpx.Response(200, headers={"ETag": '"etag-meta-3"'})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=_TEST_VIYA) as client:
        got = await get_report_xml_helper("rep-1", client)
        assert got["etag"] == '"etag-xml-1"'
        assert len(got["sections"]) == 2
        assert got["xml"] == _TWO_SECTION_XML

        put_ok = await put_report_xml_helper("rep-1", _TWO_SECTION_XML, client)
        assert put_ok["status"] == "ok"
        assert put_ok["etag"] == '"etag-meta-3"'

        # Invalid XML fails fast before any HTTP call
        before = len(seen)
        put_bad = await put_report_xml_helper("rep-1", "<SASReport><Broken></SASReport>", client)
        assert put_bad["status"] == "xml_invalid"
        assert len(seen) == before


@pytest.mark.asyncio
async def test_tier3_report_tools_wired_end_to_end(monkeypatch):
    monkeypatch.setattr(report_export_helpers, "VIYA_ENDPOINT", _TEST_VIYA)
    import sas_mcp_server.tools._common as common

    def handler(request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if method == "GET" and path == "/reports/reports/rep-1/content":
            return httpx.Response(200, text=_TWO_SECTION_XML, headers={"ETag": '"e1"'})
        if method == "GET" and path == "/reports/reports/rep-1":
            return httpx.Response(200, json={"id": "rep-1"}, headers={"ETag": '"e1"'})
        if method == "PUT" and path == "/reports/reports/rep-1/content":
            return httpx.Response(204, headers={"ETag": '"e2"'})
        if method == "POST" and path == "/reportImages/jobs":
            return httpx.Response(
                201,
                json={
                    "id": "j-1",
                    "state": "completed",
                    "images": [{"links": [{"rel": "image", "href": "/images/j-1"}]}],
                },
            )
        if method == "GET" and path == "/images/j-1":
            return httpx.Response(200, text="<svg><text>All Good</text></svg>")
        return httpx.Response(404)

    async def _token(_ctx):
        return "tok"

    original = common.make_client
    common.make_client = lambda _t: httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=_TEST_VIYA)
    try:
        mcp = FastMCP("reports-test")
        report_tools.register(mcp, _token)
        async with Client(mcp) as client:
            xml_res = _tool_result(await client.call_tool("get_report_xml", {"report_id": "rep-1"}))
            assert xml_res["etag"] == '"e1"'
            assert len(xml_res["sections"]) == 2

            put_res = _tool_result(
                await client.call_tool("put_report_xml", {"report_id": "rep-1", "xml_content": _TWO_SECTION_XML})
            )
            assert put_res["status"] == "ok"

            ver_res = _tool_result(
                await client.call_tool("verify_report_rendering", {"report_id": "rep-1", "sections": [0]})
            )
            assert ver_res["status"] == "pass"
            assert ver_res["failed_sections"] == []
    finally:
        common.make_client = original

