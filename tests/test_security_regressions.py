# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Security regression tests covering injection, SSRF, path confinement,
read-only enforcement, signing-key hardening, URL segment encoding, ReDoS,
and streaming zip decompression limits."""

from __future__ import annotations

import importlib
import io
import ipaddress
import json
import sys
import zipfile
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastmcp import Client, FastMCP

from sas_mcp_server.exceptions import ConfigError
from sas_mcp_server.helpers import caf_helpers as caf
from sas_mcp_server.helpers.fedsql_helpers import screen_query
from sas_mcp_server.tools import data_ops, register_tools
from sas_mcp_server.tools._access import READ_ONLY_TOOLS, WRITE_TOOLS
from sas_mcp_server.tools._common import check_local_file_access
from sas_mcp_server.tools.iot import _sanitize_sql_where
from sas_mcp_server.tools.knowledge import _search, _validate_regex_pattern
from sas_mcp_server.viya_client import url_path_segment

# ---------------------------------------------------------------------------
# 1. SAS Macro & SQL Injection in evaluate_subpopulation_lift_and_coverage_tool
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "clause",
    [
        "PRIM_REPL_PART_CD = '9-040'",
        "SELLING_DEALER_CD IN ('A01103', 'A01104') AND COST > 100",
        "CSTMR_NAME = 'O''Brien' AND (FLAG = 'Y' OR FLAG = 'N')",
    ],
)
def test_sanitize_sql_where_accepts_valid_predicates(clause):
    assert _sanitize_sql_where(clause, "alert_where") == clause


@pytest.mark.parametrize(
    "clause",
    [
        "",
        "   ",
        "X = '%sysfunc(getoption(work))'",
        "X = '&sysuserid'",
        "X = 1 %put injected",
        "X = 'a'; quit; data hack; run;",
        'X = "abc"',
        "X = 1 -- comment",
        "X = 1 /* block */",
        "X = 'unterminated",
        "X = 1) OR (1=1",
        "(X = 1",
        "X IN (SELECT id FROM secret)",
        "X = 1 UNION ALL SELECT 1",
        "X = 1 OR DROP TABLE t",
        "X = 'a\x00b'",
    ],
)
def test_sanitize_sql_where_rejects_unsafe_predicates(clause):
    with pytest.raises(ValueError):
        _sanitize_sql_where(clause, "hypothesis_where")


# ---------------------------------------------------------------------------
# 2. FedSQL query_data Macro Screening Bypass via -- Line Comments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "select a from t -- %sysfunc(getoption(work))",
        "select a from t -- &sysuserid",
        "select a from t\n-- %put injected\nwhere x = 1",
    ],
)
def test_fedsql_screen_blocks_macro_triggers_after_line_comment(query):
    """SAS expands macro triggers on `--` lines before PROC FEDSQL parses comments."""
    result = screen_query(query, 10, 0)
    assert result is not None
    assert result["status"] == "invalid_query"
    assert "macro" in result["message"].lower()


def test_fedsql_screen_still_allows_benign_line_comment():
    assert screen_query("select a from t -- normal SQL comment", 10, 0) is None


# ---------------------------------------------------------------------------
# 3. SSRF Protection in upload_data / upload_file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/data.csv",
        "https://user:pass@example.com/data.csv",
        "http://localhost/secret.csv",
        "http://sub.localhost/secret.csv",
        "http://svc.cluster.local/data.csv",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal.csv",
        "http://172.16.0.10/internal.csv",
        "http://192.168.1.1/router.csv",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://[fe80::1]/linklocal",
    ],
)
async def test_validate_upload_url_blocks_ssrf_targets(bad_url):
    err = await data_ops._validate_upload_url(bad_url)
    assert err is not None
    assert err["status"] == "url_not_allowed"


async def test_validate_upload_url_blocks_dns_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(
        data_ops,
        "_resolve_host_ips",
        lambda host, port: [ipaddress.ip_address("10.1.2.3")],
    )
    err = await data_ops._validate_upload_url("https://rebind.example.com/data.csv")
    assert err is not None
    assert err["status"] == "url_not_allowed"


async def test_validate_upload_url_enforces_host_allowlist(monkeypatch):
    monkeypatch.setenv("ALLOWED_UPLOAD_HOSTS", "data.trusted.org, .corp-cdn.example")
    monkeypatch.setattr(
        data_ops,
        "_resolve_host_ips",
        lambda host, port: [ipaddress.ip_address("93.184.215.14")],
    )
    assert await data_ops._validate_upload_url("https://data.trusted.org/a.csv") is None
    assert await data_ops._validate_upload_url("https://files.corp-cdn.example/b.csv") is None
    blocked = await data_ops._validate_upload_url("https://untrusted.example/c.csv")
    assert blocked is not None
    assert blocked["status"] == "url_not_allowed"


async def test_resolve_source_bytes_blocks_redirect_to_metadata(monkeypatch):
    """A public URL redirecting to 169.254.169.254 must be stopped before fetching the hop."""
    monkeypatch.setattr(
        data_ops,
        "_resolve_host_ips",
        lambda host, port: [ipaddress.ip_address("93.184.215.14")],
    )
    seen_urls: list[str] = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler))
    )
    raw, err = await data_ops._resolve_source_bytes(None, "https://public.example.com/redirect.csv")
    assert raw is None
    assert err is not None
    assert err["status"] == "url_not_allowed"
    assert seen_urls == ["https://public.example.com/redirect.csv"]


async def test_resolve_source_bytes_follows_safe_public_redirect(monkeypatch):
    monkeypatch.setattr(
        data_ops,
        "_resolve_host_ips",
        lambda host, port: [ipaddress.ip_address("93.184.215.14")],
    )
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start.csv":
            return httpx.Response(302, headers={"Location": "https://cdn.example.com/final.csv"})
        return httpx.Response(200, content=b"col1\n42\n")

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler))
    )
    raw, err = await data_ops._resolve_source_bytes(None, "https://public.example.com/start.csv")
    assert err is None
    assert raw == b"col1\n42\n"


# ---------------------------------------------------------------------------
# 4. Local File Upload Fail-Safe, LOCAL_UPLOAD_ROOT, and CAF Folder Confinement
# ---------------------------------------------------------------------------


def test_local_file_access_fails_safe_on_remote_http(tmp_path, monkeypatch):
    sample = tmp_path / "data.csv"
    sample.write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.delenv("ALLOW_LOCAL_FILE_UPLOAD", raising=False)
    monkeypatch.setenv("MCP_BASE_URL", "https://mcp.corp.example.com")
    path, err = check_local_file_access(str(sample))
    assert path is None
    assert err is not None
    assert err["status"] == "file_upload_disabled"


def test_local_file_access_enforces_local_upload_root(tmp_path, monkeypatch):
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    inside = allowed_dir / "ok.csv"
    inside.write_text("a\n1\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    monkeypatch.setenv("ALLOW_LOCAL_FILE_UPLOAD", "true")
    monkeypatch.setenv("LOCAL_UPLOAD_ROOT", str(allowed_dir))

    ok_path, ok_err = check_local_file_access(str(inside))
    assert ok_err is None
    assert ok_path == inside.resolve()

    bad_path, bad_err = check_local_file_access(str(outside))
    assert bad_path is None
    assert bad_err is not None
    assert bad_err["status"] == "file_path_not_allowed"

    traversal = str(allowed_dir / ".." / "secret.txt")
    trav_path, trav_err = check_local_file_access(traversal)
    assert trav_path is None
    assert trav_err is not None
    assert trav_err["status"] == "file_path_not_allowed"


def test_hydrate_local_caf_folder_blocks_path_traversal_and_absolute_paths(tmp_path):
    secret = tmp_path / "outside.sas"
    secret.write_text("%put secret;", encoding="utf-8")
    caf_dir = tmp_path / "my_caf"
    caf_dir.mkdir()

    # Relative traversal in code_file
    (caf_dir / "spec.json").write_text(
        json.dumps({"name": "TEST_MODEL", "steps": [{"id": "S1", "code_file": "../outside.sas"}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="escapes CAF folder"):
        caf.hydrate_local_caf_folder(caf_dir)

    # Absolute path in vaoutput_template_file
    (caf_dir / "spec.json").write_text(
        json.dumps({"name": "TEST_MODEL", "steps": [{"id": "S1", "vaoutput_template_file": str(secret)}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="absolute paths are not allowed"):
        caf.hydrate_local_caf_folder(caf_dir)


# ---------------------------------------------------------------------------
# 5. Streaming Zip Decompression Guard in caf_helpers.read_package
# ---------------------------------------------------------------------------


def test_read_package_enforces_streaming_decompression_cap(monkeypatch):
    """Actual decompressed bytes are capped even if ZipInfo.file_size is spoofed."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DEMO/input.xml", "<AnalysisModel>" + ("A" * 4096) + "</AnalysisModel>")
    raw_zip = buf.getvalue()

    monkeypatch.setattr(caf, "_MAX_PACKAGE_UNCOMPRESSED_BYTES", 512)
    orig_infolist = zipfile.ZipFile.infolist

    class _SpoofedInfo:
        file_size = 1

    def spoofed_infolist(self):
        return [_SpoofedInfo() for _ in orig_infolist(self)]

    monkeypatch.setattr(zipfile.ZipFile, "infolist", spoofed_infolist)
    with pytest.raises(ValueError, match="decompressed size exceeds safety limit"):
        caf.read_package(raw_zip)


# ---------------------------------------------------------------------------
# 6. MCP_SIGNING_KEY Fail-Fast on Non-Localhost Authenticated HTTP
# ---------------------------------------------------------------------------


def test_config_rejects_default_signing_key_on_non_localhost(monkeypatch):
    monkeypatch.setenv("VIYA_ENDPOINT", "https://test.viya.com")
    monkeypatch.setenv("MCP_BASE_URL", "https://mcp.corp.example.com")
    monkeypatch.setenv("VIYA_AUTH", "true")
    monkeypatch.delenv("POSIT_CONNECT_OAUTH", raising=False)
    monkeypatch.delenv("MCP_SIGNING_KEY", raising=False)
    with patch("dotenv.load_dotenv"), pytest.raises(ConfigError, match="MCP_SIGNING_KEY"):
        importlib.reload(sys.modules["sas_mcp_server.config"])

    # Succeeds once a non-default signing key is provided, and restores valid module state.
    monkeypatch.setenv("MCP_SIGNING_KEY", "a-strong-random-production-secret-key")
    with patch("dotenv.load_dotenv"):
        cfg = importlib.reload(sys.modules["sas_mcp_server.config"])
    assert cfg.MCP_SIGNING_KEY == "a-strong-random-production-secret-key"

    # Restore localhost default for subsequent tests.
    monkeypatch.delenv("MCP_BASE_URL", raising=False)
    monkeypatch.setenv("MCP_SIGNING_KEY", "test-key")
    with patch("dotenv.load_dotenv"):
        importlib.reload(sys.modules["sas_mcp_server.config"])


# ---------------------------------------------------------------------------
# 7. MCP_READ_ONLY Policy Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool_name",
    [
        "evaluate_subpopulation_lift_and_coverage_tool",
        "build_alert_issues_tool",
        "list_alerts_for_run_tool",
        "triage_emerging_issue_runs_tool",
        "inspect_emerging_issue_alert_context_tool",
        "run_fqa_preflight_checks_tool",
        "screen_common_cause_candidates_tool",
        "read_local_analysis_type_package",
        "query_genai_agent",
    ],
)
async def test_compute_and_local_file_tools_withheld_in_read_only_mode(tool_name):
    assert tool_name in WRITE_TOOLS
    assert tool_name not in READ_ONLY_TOOLS

    mcp = FastMCP("ro-security-test")

    async def get_token(ctx):
        return "tok"

    register_tools(mcp, get_token, read_only=True)
    async with Client(mcp) as client:
        names = {t.name for t in await client.list_tools()}
    assert tool_name not in names


# ---------------------------------------------------------------------------
# 8. URL Path Segment Encoding & Traversal Rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cas-shared-default", "cas-shared-default"),
        ("@myFolder", "@myFolder"),
        ("CASUSER(jdoe)", "CASUSER(jdoe)"),
        ("my project", "my%20project"),
    ],
)
def test_url_path_segment_encodes_valid_values(raw, expected):
    assert url_path_segment(raw) == expected


@pytest.mark.parametrize(
    "bad",
    ["", "   ", ".", "..", "../admin", "a/b", "a\\b", "id?foo=bar", "id#frag", "bad\x00id", "bad\nid"],
)
def test_url_path_segment_rejects_traversal_and_delimiters(bad):
    with pytest.raises(ValueError, match="Invalid URL path segment"):
        url_path_segment(bad, "id")


async def test_esp_tool_rejects_path_traversal_before_http_call():
    from sas_mcp_server.tools import esp

    mcp = FastMCP("esp-sec")
    mock_get = AsyncMock()

    async def get_token(ctx):
        return "tok"

    esp.register(mcp, get_token)
    with patch("sas_mcp_server.tools.esp.get_json", mock_get):
        async with Client(mcp) as client:
            with pytest.raises(Exception, match="Invalid URL path segment"):
                await client.call_tool("esp_get_project_xml", {"project_name": "../../identities/users"})
    mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# 9. ReDoS Protection in knowledge.search_knowledge
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [
        "(a+)+$",
        "(.*)+x",
        "([a-z]+){2,}",
        "((a|aa)+)+b",
        "a" * 300,
    ],
)
def test_validate_regex_pattern_rejects_redos_and_overlong(pattern):
    err = _validate_regex_pattern(pattern)
    assert err is not None


@pytest.mark.parametrize(
    "pattern",
    [
        r"EIENTERPRISE_[A-Z]+",
        r"\b(foo|bar)\b",
        r"errorCode\s+76250",
    ],
)
def test_validate_regex_pattern_allows_safe_regexes(pattern):
    assert _validate_regex_pattern(pattern) is None


def test_knowledge_search_rejects_nested_quantifier_quickly(tmp_path):
    (tmp_path / "SKILL.md").write_text("a" * 500 + "!\n", encoding="utf-8")
    result = _search(tmp_path, "(a+)+$", regex=True, path_glob=None, max_results=10)
    assert "nested quantifiers" in result.lower()
