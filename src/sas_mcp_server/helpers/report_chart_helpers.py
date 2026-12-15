# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers for the ``show_report_object`` tool: one VA report object as chart data.

The tool brings a Visual Analytics chart into a chat that renders MCP Apps.
It does not embed VA itself. The VA SDK signs in with the browser's Viya
session, and a view runs in a sandboxed frame with an opaque origin, so that
sign-in cannot reach Viya. Instead the server reads the object's data with the
caller's token, and the ``va-chart`` view draws it. Steps:

1. Read the report definition (BIRD content) and find the object by label or
   ``ve*`` name. :func:`reduce_content_outline` already walks it.
2. Read the object's data through the VA CSV export
   (:func:`report_export_helpers.execute_export`), which returns the
   aggregated values the object itself shows, not the source table.
3. Classify the columns (category or measure) and pick a chart kind. An
   explicit ``chart_type`` wins, then a hint from the VA element, then the
   shape of the data.

Everything except the two HTTP reads is pure, so it is tested without Viya.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

import httpx

from sas_mcp_server.config import VIYA_ENDPOINT
from sas_mcp_server.helpers import report_export_helpers
from sas_mcp_server.helpers.report_authoring_helpers import reduce_content_outline, viewer_url
from sas_mcp_server.helpers.report_authoring_registry import CONTENT_ACCEPT, CONTENT_PATH
from sas_mcp_server.viya_client import url_path_segment

#: Chart kinds the view draws. ``table`` is the fallback for anything else.
CHART_KINDS: tuple[str, ...] = ("bar", "hbar", "bar_line", "line", "pie", "scatter", "kpi", "table")

DEFAULT_MAX_ROWS = 300
MAX_ROWS_LIMIT = 5000
MAX_REFERENCE_LINES = 6
_REF_STYLES: tuple[str, ...] = ("solid", "dashed", "dotted")
_REF_AXES: tuple[str, ...] = ("left", "right")

# VA element types that carry no data, so there is nothing to chart.
_NON_DATA_ELEMENTS = {"Text", "Image", "Container", "Visual", "Section", "WebContent", "Prompt", "Button"}

# Words in a VA element (its graph type, editor properties or label) that name
# a chart kind. The first match wins, so the more specific words come first.
_KIND_WORDS: tuple[tuple[str, str], ...] = (
    ("pareto", "bar_line"),
    ("barline", "bar_line"),
    ("bar line", "bar_line"),
    ("dualaxis", "bar_line"),
    ("dual axis", "bar_line"),
    ("horizontalbar", "hbar"),
    ("scatter", "scatter"),
    ("bubble", "scatter"),
    ("pie", "pie"),
    ("donut", "pie"),
    ("line", "line"),
    ("timeseries", "line"),
    ("time series", "line"),
    ("area", "line"),
    ("needle", "bar"),
    ("waterfall", "bar"),
    ("bar", "bar"),
    ("keyvalue", "kpi"),
    ("key value", "kpi"),
    ("gauge", "kpi"),
    ("crosstab", "table"),
    ("listtable", "table"),
    ("list table", "table"),
)

_DATE_LIKE = re.compile(
    r"^(\d{4}[-/]\d{1,2}([-/]\d{1,2})?|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}[A-Za-z]{3}\d{2,4}|"
    r"[A-Za-z]{3,9}\.? ?\d{2,4}|Q[1-4] ?\d{4}|\d{4} ?Q[1-4]|\d{4})$"
)
_NUMBER_JUNK = re.compile(r"[\s,$€£¥%]")


# --- finding the object ---------------------------------------------------------


def flatten_objects(outline: dict[str, Any]) -> list[dict[str, Any]]:
    """Every object of an outline, each with the label of the page it is on."""
    found: list[dict[str, Any]] = []
    for page in outline.get("pages") or []:
        for obj in page.get("objects") or []:
            found.append({**obj, "page": page.get("label")})
    return found


def chartable(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The objects that show data and have a label to export them by."""
    return [o for o in objects if o.get("label") and o.get("type") not in _NON_DATA_ELEMENTS]


def find_object(objects: list[dict[str, Any]], ref: str | None) -> dict[str, Any]:
    """Resolve *ref* (a label or a ``ve*`` name) to one object.

    Returns ``{"status": "ok", "object": ...}``. Otherwise returns
    ``choose_object`` with the candidates, which happens when *ref* is empty
    and there is more than one choice, or when it matches nothing or more than
    one object. The view lists the candidates so the person can pick one.
    """
    candidates = chartable(objects)
    if not ref or not ref.strip():
        if len(candidates) == 1:
            return {"status": "ok", "object": candidates[0]}
        return _choose(candidates, "Name the report object to show.")
    needle = ref.strip().casefold()
    exact = [o for o in objects if needle in (str(o.get("name", "")).casefold(), str(o.get("label", "")).casefold())]
    if len(exact) == 1:
        return {"status": "ok", "object": exact[0]}
    partial = exact or [o for o in candidates if needle in str(o.get("label", "")).casefold()]
    if len(partial) == 1:
        return {"status": "ok", "object": partial[0]}
    if partial:
        return _choose(partial, f"'{ref}' matches {len(partial)} objects; pass the exact label or ve* name.")
    return _choose(candidates, f"No report object is labelled or named '{ref}'.")


def _choose(candidates: list[dict[str, Any]], message: str) -> dict[str, Any]:
    return {
        "status": "choose_object",
        "message": message,
        "objects": [
            {"name": o.get("name"), "label": o.get("label"), "type": o.get("type"), "page": o.get("page")}
            for o in candidates
        ],
    }


# --- the chart kind the report uses ---------------------------------------------


def find_element(content: dict[str, Any], name: str) -> dict[str, Any] | None:
    """Return the visual element with ``name`` from the report content, or None."""
    for element in content.get("visualElements") or []:
        if isinstance(element, dict) and element.get("name") == name:
            return element
    return None


def va_kind(element: dict[str, Any] | None, label: str | None = None) -> str | None:
    """The chart kind a VA element shows, if anything in it says so.

    The BIRD content has no single field for the chart type. Its graph
    definition, editor properties and the default label (for example "Bar -
    Origin 1") all hint at it. The function searches the element's keys and
    string values, then the label, for a word in :data:`_KIND_WORDS`. If
    nothing matches it returns None, and the kind is inferred from the data.
    """
    words: list[str] = []
    if isinstance(element, dict):
        if element.get("@element") == "Table":
            return "table"
        if element.get("@element") == "Crosstab":
            return "table"
        _strings(element, words, depth=0)
    blob = " ".join(words).casefold().replace("_", "")
    for word, kind in _KIND_WORDS:
        if word in blob:
            return kind
    if label:
        lower = label.casefold()
        for word, kind in _KIND_WORDS:
            if lower.startswith(word):
                return kind
    return None


def _is_type_key(key: str) -> bool:
    k = key.casefold()
    return k == "@element" or "type" in k or "template" in k


def _strings(node: Any, out: list[str], depth: int) -> None:
    """Collect the values of fields that name a type.

    Those are keys such as ``graphType``, ``@element`` or ``templateType``, and
    property entries whose ``key`` or ``name`` names a type. Style keys
    (``lineThickness`` on a bar chart) and labels or data names (a column
    called "Line") are skipped, so they cannot decide the kind.
    """
    if depth > 16 or len(out) > 500:
        return
    if isinstance(node, dict):
        prop_key = node.get("key") or node.get("name")
        if isinstance(prop_key, str) and _is_type_key(prop_key):
            value = node.get("value")
            if isinstance(value, str):
                out.append(value)
        for key, value in node.items():
            if isinstance(value, str):
                if _is_type_key(key) and len(value) <= 80:
                    out.append(value)
            else:
                _strings(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _strings(value, out, depth + 1)


# --- the data ----------------------------------------------------------------


def parse_number(text: str | None) -> float | None:
    """Return the number in a formatted cell such as "1,234.5", "$12", "45%"
    or "(3.2)", or None if the cell is not a number."""
    if text is None:
        return None
    s = text.strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1]
    s = _NUMBER_JUNK.sub("", s)
    try:
        value = float(s)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return -value if negative else value


def parse_csv(text: str) -> tuple[list[str], list[list[str]]]:
    """Split a VA CSV export into its header and data rows.

    The export starts with a byte order mark and may end with blank lines.
    Duplicate column names get a numeric suffix, so rows can become dicts.
    """
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return [], []
    header: list[str] = []
    seen: dict[str, int] = {}
    for raw in rows[0]:
        name = raw.strip() or "Column"
        if name in seen:
            seen[name] += 1
            name = f"{name} ({seen[name]})"
        else:
            seen[name] = 1
        header.append(name)
    width = len(header)
    body = [(row + [""] * width)[:width] for row in rows[1:]]
    return header, body


def classify_columns(header: list[str], body: list[list[str]]) -> dict[str, str]:
    """Label each column ``measure`` (every non-empty cell is a number) or
    ``category`` (anything else, including a column with no values)."""
    types: dict[str, str] = {}
    for i, name in enumerate(header):
        cells = [row[i] for row in body if row[i].strip()]
        numeric = bool(cells) and all(parse_number(c) is not None for c in cells)
        types[name] = "measure" if numeric else "category"
    return types


def infer_kind(header: list[str], types: dict[str, str], body: list[list[str]]) -> str:
    """Choose a chart kind from the shape of the data alone."""
    categories = [c for c in header if types[c] == "category"]
    measures = [c for c in header if types[c] == "measure"]
    if not measures:
        return "table"
    if len(body) == 1 and not categories:
        return "kpi"
    if not categories:
        return "scatter" if len(measures) >= 2 else "bar"
    if len(categories) > 2:
        return "table"
    first = header.index(categories[0])
    values = [row[first].strip() for row in body if row[first].strip()]
    if values and len(values) >= 4 and all(_DATE_LIKE.match(v) for v in values):
        return "line"
    return "bar"


def build_chart(header: list[str], body: list[list[str]], *, hint: str | None, requested: str | None) -> dict[str, Any]:
    """Return the chart spec the view draws: the kind, the category column, any
    group column (a second category that splits the series), and the measures."""
    types = classify_columns(header, body)
    categories = [c for c in header if types[c] == "category"]
    measures = [c for c in header if types[c] == "measure"]
    inferred = infer_kind(header, types, body)
    kind = requested or hint or inferred
    source = "requested" if requested else "va" if hint else "inferred"
    # A hint the data cannot satisfy falls back to the inferred kind; a request
    # is honoured as far as possible and the view degrades to a table if not.
    if not requested and kind != "table" and not measures:
        kind, source = "table", "inferred"
    if not requested and kind in ("scatter", "bar_line") and len(measures) < 2:
        kind, source = inferred, "inferred"
    return {
        "kind": kind,
        "kind_source": source,
        "category": categories[0] if categories else None,
        "group": categories[1] if len(categories) > 1 and kind in ("bar", "hbar", "line") else None,
        "measures": measures,
        "column_types": types,
    }


def rows_as_records(header: list[str], body: list[list[str]], types: dict[str, str]) -> list[dict[str, Any]]:
    """Rows as dicts, with measures parsed to numbers (None when blank)."""
    out: list[dict[str, Any]] = []
    for row in body:
        record: dict[str, Any] = {}
        for name, cell in zip(header, row, strict=True):
            record[name] = parse_number(cell) if types[name] == "measure" else cell
        out.append(record)
    return out


# --- execution ---------------------------------------------------------------


def validate_show(chart_type: str | None, max_rows: int) -> dict[str, Any] | None:
    if chart_type is not None and chart_type not in CHART_KINDS:
        return {
            "status": "invalid_request",
            "message": f"chart_type must be one of {', '.join(CHART_KINDS)}; got '{chart_type}'.",
        }
    if not 1 <= max_rows <= MAX_ROWS_LIMIT:
        return {"status": "invalid_request", "message": f"max_rows must be between 1 and {MAX_ROWS_LIMIT}."}
    return None


async def _report_name(report_id: str, client: httpx.AsyncClient) -> str | None:
    safe_id = url_path_segment(report_id, "report_id")
    try:
        resp = await client.get(f"{VIYA_ENDPOINT}/reports/reports/{safe_id}", headers={"Accept": "application/json"})
        if resp.status_code < 400:
            name = resp.json().get("name")
            return name if isinstance(name, str) else None
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return None


async def execute_show(
    report_id: str,
    report_object: str | None,
    client: httpx.AsyncClient,
    *,
    chart_type: str | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> dict[str, Any]:
    """Read one report object's definition and data and return the chart spec."""
    safe_id = url_path_segment(report_id, "report_id")
    resp = await client.get(
        f"{VIYA_ENDPOINT}{CONTENT_PATH.format(report_id=safe_id)}",
        headers={"Accept": CONTENT_ACCEPT},
    )
    if resp.status_code == 404:
        return {"status": "not_found", "report_id": report_id, "message": f"No report with id '{report_id}'."}
    if resp.status_code >= 400:
        return {
            "status": "content_failed",
            "report_id": report_id,
            "http_status": resp.status_code,
            "message": f"Viya refused the report definition (HTTP {resp.status_code}): {resp.text[:300]}",
        }
    try:
        content = resp.json()
    except (json.JSONDecodeError, ValueError):
        return {
            "status": "content_failed",
            "report_id": report_id,
            "message": "The content endpoint returned non-JSON.",
        }
    content = content if isinstance(content, dict) else {}

    objects = flatten_objects(reduce_content_outline(content))
    found = find_object(objects, report_object)
    name = await _report_name(report_id, client)
    open_url = viewer_url(report_id)
    if found["status"] != "ok":
        return {**found, "report_id": report_id, "report_name": name, "open_url": open_url}
    obj = found["object"]

    exported = await report_export_helpers.execute_export(
        report_export_helpers.ReportExportRequest(
            report_id=report_id, export_format="csv", report_objects=[obj["label"]]
        ),
        client,
    )
    if not isinstance(exported, str):
        failure = exported if isinstance(exported, dict) else {"status": "export_failed"}
        return {
            **failure,
            "status": "data_failed",
            "report_id": report_id,
            "report_name": name,
            "object": obj,
            "open_url": open_url,
            "message": (
                f"Could not read the data behind '{obj['label']}'. "
                + str(failure.get("message", ""))
                + " Open the report in VA instead."
            ).strip(),
        }

    header, body = parse_csv(exported)
    total = len(body)
    body = body[:max_rows]
    hint = va_kind(find_element(content, obj.get("name", "")), obj.get("label"))
    chart = build_chart(header, body, hint=hint, requested=chart_type)
    rows = rows_as_records(header, body, chart["column_types"])
    return {
        "status": "ok",
        "report_id": report_id,
        "report_name": name,
        "object": {k: obj.get(k) for k in ("name", "label", "type", "page")},
        "va_kind": hint,
        "chart": chart,
        "columns": header,
        "rows": rows,
        "row_count": len(rows),
        "total_rows": total,
        "truncated": total > len(rows),
        "open_url": open_url,
        "hint": (
            "The chat shows this as an interactive chart where MCP Apps are supported. "
            "Summarise the data in words; do not paste the rows back. open_url opens the report in VA."
        ),
    }


# --- inline data (show_chart_data) --------------------------------------------------

#: Most columns an inline chart may carry; the view is a chart, not a data grid.
INLINE_MAX_COLUMNS = 12
_INLINE_TEXT_LIMIT = 200


def _clip(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:_INLINE_TEXT_LIMIT] or None


def _inline_error(message: str) -> dict[str, Any]:
    return {"status": "invalid_request", "message": message}


def _parse_reference_lines(
    reference_lines: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], str | None]:
    if reference_lines is None:
        return [], None
    if not isinstance(reference_lines, list) or not all(isinstance(r, dict) for r in reference_lines):
        return [], "reference_lines must be an array of objects."
    if len(reference_lines) > MAX_REFERENCE_LINES:
        return [], f"at most {MAX_REFERENCE_LINES} reference_lines; got {len(reference_lines)}."
    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(reference_lines):
        raw_val = item.get("value")
        if isinstance(raw_val, int | float) and not isinstance(raw_val, bool):
            val: float | None = float(raw_val)
            if val != val or val in (float("inf"), float("-inf")):
                val = None
        else:
            val = parse_number(None if raw_val is None else str(raw_val))
        if val is None:
            return [], f"reference_lines[{idx}].value must be a finite number."
        style = str(item.get("style") or "dashed").strip().lower()
        if style not in _REF_STYLES:
            return [], f"reference_lines[{idx}].style must be one of {', '.join(_REF_STYLES)}; got '{style}'."
        axis = str(item.get("axis") or "left").strip().lower()
        if axis not in _REF_AXES:
            return [], f"reference_lines[{idx}].axis must be one of {', '.join(_REF_AXES)}; got '{axis}'."
        entry: dict[str, Any] = {"value": val, "style": style, "axis": axis}
        lbl = _clip(item.get("label"))
        if lbl:
            entry["label"] = lbl
        parsed.append(entry)
    return parsed, None


def execute_inline(
    *,
    title: str,
    rows: list[dict[str, Any]],
    kind: str,
    measures: list[str] | None = None,
    category: str | None = None,
    group: str | None = None,
    subtitle: str | None = None,
    source: str | None = None,
    open_url: str | None = None,
    band_lower: str | None = None,
    band_upper: str | None = None,
    reference_lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Shape data the caller already has like a ``show_report_object`` result,
    so the ``va-chart`` view draws it. Nothing is read from Viya.

    Columns keep the order category, group, measures, band bounds, then any
    other keys in the order they first appear. Measures and band bounds are
    parsed to numbers (``None`` when a cell is blank or not a number); every
    other column is a category.
    """
    label = _clip(title)
    if not label:
        return _inline_error("title is required.")
    if kind not in CHART_KINDS:
        return _inline_error(f"kind must be one of {', '.join(CHART_KINDS)}; got '{kind}'.")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return _inline_error("rows must be a non-empty array of objects.")
    if len(rows) > MAX_ROWS_LIMIT:
        return _inline_error(f"rows may hold at most {MAX_ROWS_LIMIT} entries; got {len(rows)}.")
    measures = [m for m in (measures or []) if isinstance(m, str) and m]
    if kind != "table" and not measures:
        return _inline_error(f"kind '{kind}' needs at least one measure.")
    if kind == "scatter" and len(measures) < 2:
        return _inline_error("kind 'scatter' needs two measures (x, then y).")
    if kind == "bar_line" and len(measures) < 2:
        return _inline_error("kind 'bar_line' needs at least two measures (bar measure, then line measure).")
    if (band_lower is None) != (band_upper is None):
        return _inline_error("band_lower and band_upper must both be set together.")
    if open_url is not None and not re.match(r"^https?://", str(open_url)):
        return _inline_error("open_url must be an http(s) URL.")
    parsed_refs, ref_err = _parse_reference_lines(reference_lines)
    if ref_err is not None:
        return _inline_error(ref_err)

    seen: list[str] = []
    for row in rows:
        for key in row:
            if key not in seen:
                seen.append(str(key))
    band_cols = [band_lower, band_upper] if (band_lower and band_upper) else []
    named = [c for c in (category, group, *measures, *band_cols) if c]
    missing = [c for c in named if c not in seen]
    if missing:
        return _inline_error(f"column(s) not in any row: {', '.join(missing)}.")
    columns = list(dict.fromkeys([*named, *seen]))
    if len(columns) > INLINE_MAX_COLUMNS:
        return _inline_error(f"at most {INLINE_MAX_COLUMNS} columns; got {len(columns)}.")

    numeric_cols = set(measures) | set(band_cols)
    types = {c: ("measure" if c in numeric_cols else "category") for c in columns}
    records: list[dict[str, Any]] = []
    for row in rows:
        record: dict[str, Any] = {}
        for c in columns:
            cell = row.get(c)
            if types[c] == "measure":
                record[c] = (
                    cell
                    if isinstance(cell, int | float) and not isinstance(cell, bool)
                    else parse_number(None if cell is None else str(cell))
                )
            else:
                record[c] = "" if cell is None else str(cell)
        records.append(record)

    chart_spec: dict[str, Any] = {
        "kind": kind,
        "kind_source": "requested",
        "category": category,
        "group": group if kind in ("bar", "hbar", "line") else None,
        "measures": measures,
        "column_types": types,
    }
    if band_lower and band_upper:
        chart_spec["band"] = {"lower": band_lower, "upper": band_upper}
    if parsed_refs:
        chart_spec["reference_lines"] = parsed_refs

    return {
        "status": "ok",
        "report_id": None,
        "report_name": _clip(source),
        "object": {
            "name": None,
            "label": label,
            "type": "Table" if kind == "table" else "Graph",
            "page": _clip(subtitle),
        },
        "va_kind": None,
        "chart": chart_spec,
        "columns": columns,
        "rows": records,
        "row_count": len(records),
        "total_rows": len(records),
        "truncated": False,
        "open_url": open_url,
        "hint": (
            "The chat shows this as an interactive chart where MCP Apps are supported. "
            "Summarise the data in words; do not paste the rows back."
        ),
    }
