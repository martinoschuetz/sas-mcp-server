# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers for the ``export_report`` tool.

Holds the Visual Analytics export-format registry plus the request validation
and execution logic, so the ``@mcp.tool`` in ``tools.py`` stays a thin wrapper
(matching the ``helpers/`` pattern used elsewhere in the server).
"""

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from xml.etree import ElementTree as ET

import httpx
from fastmcp.utilities.types import File, Image

from sas_mcp_server.config import MAX_EXPORT_INLINE_BYTES, VIYA_ENDPOINT
from sas_mcp_server.viya_client import raise_for_viya_status


# One registry describing every synchronous Visual Analytics report export the
# ``/visualAnalytics/reports/{id}/{suffix}`` endpoints expose. Each entry pins
# the URL suffix, the Accept media type, and how report objects are addressed,
# so the single ``export_report`` tool can validate inputs and shape its result
# (text inline, image content, or an embedded binary file) per format. Adding a
# format the VA service later supports is a one-line change here.
@dataclass(slots=True, frozen=True)
class ReportExportFormat:
    """A single synchronous VA report export endpoint."""

    key: str  # value callers pass as ``export_format``
    suffix: str  # path segment after the report id (the VA endpoint name)
    file_ext: str  # download extension for the result (differs from suffix for zip/txt)
    accept: str  # Accept media type requested and advertised on the result
    object_param: str | None  # query param naming report object(s), or None
    multi_object: bool  # True -> comma-joined list; False -> single label
    object_required: bool  # at least one object label is mandatory
    needs_size: bool  # image_size required (image endpoints)
    is_text: bool  # response is UTF-8 text, returned inline
    is_image: bool  # response is a raster image, returned as Image content


REPORT_EXPORT_FORMATS: dict[str, ReportExportFormat] = {
    fmt.key: fmt
    for fmt in (
        # key      suffix     ext    accept                            obj param       multi  req    size   text   image
        ReportExportFormat("package", "package", "zip", "application/zip",
            "reportObjects", True, False, False, False, False),
        ReportExportFormat("pdf", "pdf", "pdf", "application/pdf",
            "reportObjects", True, False, False, False, False),
        ReportExportFormat("png", "png", "png", "image/png",
            "reportObject", False, False, True, False, True),
        ReportExportFormat("svg", "svg", "svg", "image/svg+xml",
            "reportObject", False, False, True, True, False),
        ReportExportFormat("csv", "csv", "csv", "text/csv",
            "reportObject", False, True, False, True, False),
        ReportExportFormat("tsv", "tsv", "tsv", "text/tsv",
            "reportObject", False, True, False, True, False),
        ReportExportFormat("xlsx", "xlsx", "xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "reportObject", False, True, False, False, False),
        ReportExportFormat("summary", "summary", "txt", "text/plain",
            None, False, False, False, True, False),
    )
}


@dataclass(slots=True, frozen=True)
class ReportExportRequest:
    """A normalised ``export_report`` invocation."""

    report_id: str
    export_format: str
    report_objects: list[str] | None = field(default_factory=list)
    image_size: str | None = None
    options: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        # Tolerate ``None`` and a single label passed as a bare string.
        if self.report_objects is None:
            object.__setattr__(self, 'report_objects', [])
        elif isinstance(self.report_objects, str):
            object.__setattr__(self, 'report_objects', [self.report_objects])


def validate_export_request(req: ReportExportRequest) -> dict[str, Any] | None:
    """Return a structured error dict if *req* is invalid, else ``None``.

    Enforces the per-format rules the VA endpoints impose (object cardinality
    and the required ``image_size``) before any HTTP call is made.
    """
    fmt = REPORT_EXPORT_FORMATS.get(req.export_format)
    if fmt is None:
        return {
            "status": "unsupported_format",
            "export_format": req.export_format,
            "supported": sorted(REPORT_EXPORT_FORMATS),
        }
    objects = req.report_objects
    if fmt.object_param is None and objects:
        return {
            "status": "invalid_request",
            "message": f"export_format '{fmt.key}' does not take report objects.",
        }
    if objects and not fmt.multi_object and len(objects) > 1:
        return {
            "status": "invalid_request",
            "message": (
                f"export_format '{fmt.key}' exports a single report object; "
                f"got {len(objects)}. Pass exactly one label."
            ),
        }
    if fmt.object_required and not objects:
        return {
            "status": "invalid_request",
            "message": (
                f"export_format '{fmt.key}' requires one report object label "
                "in report_objects."
            ),
        }
    if fmt.needs_size and not req.image_size:
        return {
            "status": "invalid_request",
            "message": (
                f"export_format '{fmt.key}' requires image_size, "
                'e.g. "1200px,800px".'
            ),
        }
    return None


def build_export_params(fmt: ReportExportFormat, req: ReportExportRequest) -> dict[str, str]:
    """Build the query parameters for the VA export request."""
    params: dict[str, str] = {}
    if fmt.object_param and req.report_objects:
        params[fmt.object_param] = (
            ",".join(req.report_objects) if fmt.multi_object else req.report_objects[0]
        )
    if fmt.needs_size and req.image_size:
        params["size"] = req.image_size
    if fmt.key == "pdf" and req.options:
        params.update({key: str(value) for key, value in req.options.items()})
    return params


async def execute_export(req: ReportExportRequest, client: httpx.AsyncClient) -> Any:
    """Call the VA export endpoint for a *validated* request and shape the result.

    Returns text inline for text formats, ``Image`` content for ``png``, and an
    embedded binary file (with the correct MIME type) for ``package``/``pdf``/
    ``xlsx``. Binary results over ``MAX_EXPORT_INLINE_BYTES`` are refused with
    guidance rather than streamed through the model context. A Viya HTTP error
    is surfaced as a structured ``export_failed`` dict rather than raised.
    """
    fmt = REPORT_EXPORT_FORMATS[req.export_format]
    params = build_export_params(fmt, req)
    resp = await client.get(
        f"{VIYA_ENDPOINT}/visualAnalytics/reports/{req.report_id}/{fmt.suffix}",
        params=params,
        headers={"Accept": fmt.accept},
        follow_redirects=True,
    )
    if resp.status_code >= 400:
        # Surface why Viya refused (bad object label, an object type that the
        # exporter can't render, a server fault) as a structured error instead
        # of raising an opaque one. Some VA export faults (e.g. data export of a
        # non-tabular object) come back as a bare 500 with no body.
        return {
            "status": "export_failed",
            "export_format": fmt.key,
            "http_status": resp.status_code,
            "report_id": req.report_id,
            "message": (
                f"Viya rejected the {fmt.key} export of report {req.report_id} "
                f"(HTTP {resp.status_code}). The report or object may not support "
                f"this export. Viya said: {resp.text[:400] or '(no response body)'}"
            ),
        }

    if fmt.is_text:
        return resp.text

    content = resp.content
    if len(content) > MAX_EXPORT_INLINE_BYTES:
        return {
            "status": "export_too_large",
            "export_format": fmt.key,
            "size_bytes": len(content),
            "limit_bytes": MAX_EXPORT_INLINE_BYTES,
            "message": (
                f"The {fmt.key} export is {len(content):,} bytes, over the "
                f"{MAX_EXPORT_INLINE_BYTES:,}-byte inline limit. Narrow the "
                "export via report_objects, choose a lighter format, or "
                "raise MAX_EXPORT_INLINE_BYTES."
            ),
        }

    if fmt.is_image:
        return Image(data=content, format=fmt.file_ext)
    # ``format`` sets the embedded resource's filename extension; the explicit
    # mime_type override gives it the real media type (the File helper would
    # otherwise advertise ``application/<format>``).
    return File(
        data=content, format=fmt.file_ext, name=req.report_id
    ).to_resource_content(mime_type=fmt.accept)


# --- BIRD XML & live multi-section SVG rendering verification --------------

REPORT_CONTENT_XML_MEDIA_TYPE = "application/vnd.sas.report.content+xml"

SVG_ERROR_PATTERNS: tuple[str, ...] = (
    "insufficient information",
    "cannot display",
    "unable to",
    "no data",
    "could not",
)

_XML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _extract_bird_sections(xml_text: str) -> list[dict[str, Any]]:
    """Extract ordered ``<Section>`` metadata from BIRD report XML."""
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - authenticated Viya response
    except ET.ParseError:
        return []
    view_el = next((c for c in root if _local_tag(c.tag) == "View"), None)
    section_iter = view_el.iter() if view_el is not None else root.iter()
    sections: list[dict[str, Any]] = []
    for el in section_iter:
        if _local_tag(el.tag) == "Section":
            sections.append(
                {
                    "index": len(sections),
                    "name": el.get("name", ""),
                    "label": el.get("label", ""),
                }
            )
    return sections


def scan_svg_for_errors(svg_text: str) -> tuple[list[str], list[str]]:
    """Scan rendered SVG text for Visual Analytics error banner phrases."""
    plain = _WHITESPACE_RE.sub(" ", _XML_TAG_RE.sub(" ", svg_text or "")).strip()
    target = plain or (svg_text or "")
    lower = target.lower()
    hits: list[str] = []
    snippets: list[str] = []
    for pattern in SVG_ERROR_PATTERNS:
        pos = lower.find(pattern)
        if pos != -1:
            hits.append(pattern)
            start = max(0, pos - 30)
            end = min(len(target), pos + len(pattern) + 50)
            snippets.append(target[start:end].strip())
    return hits, snippets


def _find_image_href(job_data: dict[str, Any]) -> str | None:
    """Locate the ``rel='image'`` link in a ``/reportImages/jobs`` payload."""
    for link in job_data.get("links") or []:
        if isinstance(link, dict) and link.get("rel") == "image":
            href = link.get("href") or link.get("uri")
            if href:
                return str(href)
    for image_entry in job_data.get("images") or []:
        if not isinstance(image_entry, dict):
            continue
        for link in image_entry.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "image":
                href = link.get("href") or link.get("uri")
                if href:
                    return str(href)
    return None


def _extract_section_image_hrefs(detail_data: dict[str, Any]) -> dict[int, str]:
    """Map 0-based section index -> ``rel='image'`` href from a ``/reportImages/jobs`` payload.

    Indexes ``detail_data["images"]`` by explicit ``sectionIndex`` (falling back
    to list position when ``sectionIndex`` is absent) and falls back to top-level
    ``links`` (mapped to section ``0``) for single-section payloads/mocks that
    omit ``images``.
    """
    section_hrefs: dict[int, str] = {}
    for pos, entry in enumerate(detail_data.get("images") or []):
        if not isinstance(entry, dict):
            continue
        raw_idx = entry.get("sectionIndex")
        if raw_idx is not None:
            try:
                sec_idx = int(raw_idx)
            except (TypeError, ValueError):
                sec_idx = pos
        else:
            sec_idx = pos
        for link in entry.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "image":
                href = link.get("href") or link.get("uri")
                if href:
                    section_hrefs[sec_idx] = str(href)
                    break

    if not section_hrefs:
        for link in detail_data.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "image":
                href = link.get("href") or link.get("uri")
                if href:
                    section_hrefs[0] = str(href)
                    break

    return section_hrefs


def _parse_job_state(resp: httpx.Response) -> str:
    text = (resp.text or "").strip()
    if text.startswith("{"):
        try:
            body = resp.json()
            if isinstance(body, dict) and "state" in body:
                return str(body["state"]).strip().lower()
        except ValueError:
            pass
    return text.strip('"').lower()


async def verify_report_rendering_helper(
    report_id: str,
    client: httpx.AsyncClient,
    sections: list[int] | Literal["all"] = "all",
    size: str = "1400x900",
    *,
    poll_interval_s: float = 0.5,
    max_polls: int = 120,
) -> dict[str, Any]:
    """Render all sections via one ``perSection`` ``/reportImages/jobs`` call and scan SVGs for VA errors."""
    content_resp = await client.get(
        f"{VIYA_ENDPOINT}/reports/reports/{report_id}/content",
        headers={"Accept": REPORT_CONTENT_XML_MEDIA_TYPE},
    )
    raise_for_viya_status(content_resp)
    all_sections = _extract_bird_sections(content_resp.text)

    target_indices = (
        (list(range(len(all_sections))) if all_sections else [0])
        if sections == "all"
        else list(sections)
    )

    def _label_for(idx: int) -> str:
        return all_sections[idx]["label"] if 0 <= idx < len(all_sections) else f"Section {idx}"

    job_resp = await client.post(
        f"{VIYA_ENDPOINT}/reportImages/jobs",
        json={
            "reportUri": f"/reports/reports/{report_id}",
            "layoutType": "entireSection",
            "selectionType": "perSection",
            "size": size,
        },
        headers={
            "Content-Type": "application/vnd.sas.report.images.job.request+json",
            "Accept": "application/vnd.sas.report.images.job+json, application/json",
        },
    )
    raise_for_viya_status(job_resp)
    job_data = job_resp.json()
    job_id = job_data.get("id", "")
    state = str(job_data.get("state", "")).strip().lower()

    polls = 0
    while state not in {"completed", "failed", "canceled", "cancelled"} and polls < max_polls:
        if poll_interval_s > 0:
            await asyncio.sleep(poll_interval_s)
        state_resp = await client.get(
            f"{VIYA_ENDPOINT}/reportImages/jobs/{job_id}/state",
            headers={"Accept": "text/plain, application/json"},
        )
        raise_for_viya_status(state_resp)
        state = _parse_job_state(state_resp)
        polls += 1

    section_results: list[dict[str, Any]] = []
    if state != "completed":
        term_state = state or "timeout"
        for idx in target_indices:
            section_results.append(
                {
                    "index": idx,
                    "label": _label_for(idx),
                    "state": term_state,
                    "svg_bytes": 0,
                    "error_hits": [f"job_{term_state}"],
                    "snippets": [],
                }
            )
    else:
        detail_data = job_data
        section_hrefs = _extract_section_image_hrefs(detail_data)
        if job_id and any(idx not in section_hrefs for idx in target_indices):
            detail_resp = await client.get(
                f"{VIYA_ENDPOINT}/reportImages/jobs/{job_id}",
                headers={"Accept": "application/vnd.sas.report.images.job+json, application/json"},
            )
            raise_for_viya_status(detail_resp)
            detail_data = detail_resp.json()
            section_hrefs = _extract_section_image_hrefs(detail_data)

        for idx in target_indices:
            label = _label_for(idx)
            image_href = section_hrefs.get(idx)
            if not image_href:
                section_results.append(
                    {
                        "index": idx,
                        "label": label,
                        "state": "completed",
                        "svg_bytes": 0,
                        "error_hits": ["missing_image_link"],
                        "snippets": [],
                    }
                )
                continue

            image_url = image_href if image_href.startswith("http") else f"{VIYA_ENDPOINT}{image_href}"
            svg_resp = await client.get(image_url, headers={"Accept": "image/svg+xml, */*"})
            raise_for_viya_status(svg_resp)
            error_hits, snippets = scan_svg_for_errors(svg_resp.text)
            section_results.append(
                {
                    "index": idx,
                    "label": label,
                    "state": "completed",
                    "svg_bytes": len(svg_resp.content),
                    "error_hits": error_hits,
                    "snippets": snippets,
                }
            )

    failed_sections = [
        s["index"] for s in section_results if s["state"] != "completed" or bool(s["error_hits"])
    ]
    return {
        "report_id": report_id,
        "status": "pass" if not failed_sections else "fail",
        "total_sections": len(all_sections),
        "failed_sections": failed_sections,
        "sections": section_results,
    }


async def get_report_xml_helper(report_id: str, client: httpx.AsyncClient) -> dict[str, Any]:
    """Fetch a Visual Analytics report's raw BIRD XML content."""
    resp = await client.get(
        f"{VIYA_ENDPOINT}/reports/reports/{report_id}/content",
        headers={"Accept": REPORT_CONTENT_XML_MEDIA_TYPE},
    )
    raise_for_viya_status(resp)
    return {
        "report_id": report_id,
        "etag": resp.headers.get("etag"),
        "bytes": len(resp.content),
        "xml": resp.text,
        "sections": _extract_bird_sections(resp.text),
    }


async def put_report_xml_helper(
    report_id: str,
    xml_content: str,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    """Validate and upload raw BIRD XML to ``/reports/reports/{report_id}/content``."""
    try:
        ET.fromstring(xml_content)  # noqa: S314 - caller-supplied BIRD XML
    except ET.ParseError as exc:
        line, col = exc.position
        return {
            "status": "xml_invalid",
            "report_id": report_id,
            "line": line,
            "column": col,
            "message": f"Invalid BIRD XML at line {line}, column {col}: {exc}",
        }

    meta_resp = await client.get(
        f"{VIYA_ENDPOINT}/reports/reports/{report_id}",
        headers={"Accept": "application/vnd.sas.report+json, application/json"},
    )
    raise_for_viya_status(meta_resp)
    etag = meta_resp.headers.get("etag") or "*"

    payload = xml_content.encode("utf-8")
    put_resp = await client.put(
        f"{VIYA_ENDPOINT}/reports/reports/{report_id}/content",
        content=payload,
        headers={
            "Content-Type": REPORT_CONTENT_XML_MEDIA_TYPE,
            "Accept": REPORT_CONTENT_XML_MEDIA_TYPE,
            "If-Match": etag,
        },
    )
    raise_for_viya_status(put_resp)
    return {
        "status": "ok",
        "report_id": report_id,
        "http_status": put_resp.status_code,
        "etag": put_resp.headers.get("etag"),
        "bytes": len(payload),
    }
