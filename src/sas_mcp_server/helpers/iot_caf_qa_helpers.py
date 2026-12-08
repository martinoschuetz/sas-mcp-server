# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pure async helpers for AIoT CAF QA: lookup simulation, folder audits, and wave reruns."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any
from xml.etree import ElementTree as ET

import httpx

from ..config import VIYA_ENDPOINT

_TRAILING_INT_RE = re.compile(r"(\d+)$")
_UNRESOLVED_TOKEN_RE = re.compile(r"\{\{[^}]*\}\}")
_EMPTY_TABLE_RE = re.compile(r"""\btable\s*=\s*(?:""|'')""")
_SAS_LOG_ERROR_RE = re.compile(r"^\s*ERROR(?:\s+\d+-\d+)?\s*:", re.IGNORECASE)
_JOB_ID_FROM_HREF_RE = re.compile(r"/jobExecution/jobs/([^/?#]+)")
_ANALYSIS_ID_FROM_URI_RE = re.compile(r"/iotAnalysis/analyses/([^/?#]+)")

_TERMINAL_JOB_STATES = frozenset(
    {
        "completed",
        "warning",
        "failed",
        "canceled",
        "cancelled",
        "error",
        "timedout",
        "timed_out",
    }
)
_SUCCESS_JOB_STATES = frozenset({"completed", "warning"})
_LOOKUP_TYPES = frozenset({"CASTABLE", "RESTAPI"})
_SINGLE_SELECT_CONTROLS = frozenset({"SINGLESELECT", "DROPDOWN"})


def _url(client: httpx.AsyncClient, path: str) -> str:
    """Resolve *path* against *client.base_url* when configured, otherwise ``VIYA_ENDPOINT``."""
    if path.startswith(("http://", "https://")):
        return path
    if str(client.base_url):
        return path
    return f"{VIYA_ENDPOINT}{path}"


def _local_tag(tag: str) -> str:
    """Return the XML tag name stripped of any Clark-notation namespace prefix."""
    return tag.rsplit("}", 1)[-1]


def _find_child(parent: ET.Element, tag_name: str) -> ET.Element | None:
    """Find the first direct child of *parent* whose local tag equals *tag_name*."""
    for child in parent:
        if _local_tag(child.tag) == tag_name:
            return child
    return None


def _iter_children(parent: ET.Element, tag_name: str) -> list[ET.Element]:
    """Return all direct children of *parent* whose local tag equals *tag_name*."""
    return [child for child in parent if _local_tag(child.tag) == tag_name]


def _parse_int_or_none(value: str | None) -> int | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _infer_step_order(step_id: str, raw_order: str | None, fallback_index: int) -> int:
    parsed = _parse_int_or_none(raw_order)
    if parsed is not None:
        return parsed
    match = _TRAILING_INT_RE.search(step_id or "")
    if match:
        return int(match.group(1))
    return fallback_index


def _extract_default_value(param_el: ET.Element) -> str | None:
    defaults_el = _find_child(param_el, "DefaultValues")
    if defaults_el is None:
        return None
    value_els = _iter_children(defaults_el, "Values")
    if value_els:
        keys: list[str] = []
        for val_el in value_els:
            key = val_el.get("key")
            if key is None:
                key = val_el.get("value")
            if key is None:
                key = (val_el.text or "").strip()
            if key is not None:
                keys.append(key)
        if not keys:
            return None
        if len(keys) == 1:
            return keys[0]
        return ",".join(k for k in keys if k != "")
    text = (defaults_el.text or "").strip()
    return text if text else None


def parse_model_ui_steps(model_ui_xml: str) -> list[dict[str, Any]]:
    """Parse AIoT ``model.ui+xml`` or ``analysis.ui+xml`` into ordered step metadata.

    Each returned step contains ``id``, ``modelStepId``, ``order``, and ``parameters``
    (each with ``name``, ``displayControl``, ``required``, ``lookupType``,
    ``defaultValue``, and ``hasLookup``).
    """
    if not model_ui_xml or not model_ui_xml.strip():
        return []

    root = ET.fromstring(model_ui_xml)  # noqa: S314 - authenticated Viya XML payload
    step_elements = [el for el in root.iter() if _local_tag(el.tag) == "Step"]

    parsed_steps: list[tuple[int, int, dict[str, Any]]] = []
    for idx, step_el in enumerate(step_elements):
        step_id = (step_el.get("id") or "").strip()
        model_step_id = (step_el.get("modelStepId") or step_id).strip()
        order = _infer_step_order(model_step_id or step_id, step_el.get("order"), idx + 1)

        params_holder = _find_child(step_el, "Parameters")
        param_els = (
            _iter_children(params_holder, "Parameter")
            if params_holder is not None
            else _iter_children(step_el, "Parameter")
        )

        params: list[dict[str, Any]] = []
        for param_el in param_els:
            lookup_el = _find_child(param_el, "LookupMetadata")
            has_lookup = lookup_el is not None
            lookup_type: str | None = None
            if lookup_el is not None:
                raw_type = (lookup_el.get("type") or "").strip().upper()
                if raw_type:
                    lookup_type = raw_type
                elif _find_child(lookup_el, "CASTable") is not None:
                    lookup_type = "CASTABLE"
                elif _find_child(lookup_el, "Rest") is not None:
                    lookup_type = "RESTAPI"

            params.append(
                {
                    "name": (param_el.get("name") or "").strip(),
                    "displayControl": (param_el.get("displayControl") or "").strip(),
                    "required": (param_el.get("required") or "").strip().lower() == "true",
                    "lookupType": lookup_type,
                    "defaultValue": _extract_default_value(param_el),
                    "hasLookup": has_lookup,
                }
            )

        step_dict: dict[str, Any] = {
            "id": step_id,
            "modelStepId": model_step_id,
            "order": order,
            "parameters": params,
        }
        parsed_steps.append((order, idx, step_dict))

    parsed_steps.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in parsed_steps]


def extract_required_param_defaults(model_ui_xml: str, model_step_id: str) -> dict[str, str]:
    """Return ``{param_name: default_key}`` for all ``required="true"`` parameters on *model_step_id*."""
    steps = parse_model_ui_steps(model_ui_xml)
    target = (model_step_id or "").strip()
    if not target:
        return {}

    matched: dict[str, Any] | None = None
    for step in steps:
        if step["id"] == target or step.get("modelStepId") == target:
            matched = step
            break
    if matched is None:
        target_upper = target.upper()
        for step in steps:
            if step["id"].upper() == target_upper or str(step.get("modelStepId") or "").upper() == target_upper:
                matched = step
                break
    if matched is None:
        return {}

    defaults: dict[str, str] = {}
    for param in matched.get("parameters", []):
        if param.get("required"):
            default_val = param.get("defaultValue")
            if default_val is not None and default_val != "":
                defaults[param["name"]] = str(default_val)
    return defaults


def validate_live_output_xml(xml_text: str) -> dict[str, Any]:
    """Validate live BIRD XML returned by ``POST /iotAnalysis/analyses/{id}/steps/{sid}/outputs``."""
    text = xml_text or ""

    seen_tokens: set[str] = set()
    unresolved_tokens: list[str] = []
    for tok in _UNRESOLVED_TOKEN_RE.findall(text):
        if tok not in seen_tokens:
            seen_tokens.add(tok)
            unresolved_tokens.append(tok)

    has_no_value = ("<no value>" in text) or ("&lt;no value&gt;" in text)
    has_empty_table = bool(_EMPTY_TABLE_RE.search(text))

    xml_error: str | None = None
    if not text.strip():
        xml_error = "Empty output XML"
    else:
        try:
            ET.fromstring(text)  # noqa: S314 - authenticated Viya output payload
        except ET.ParseError as exc:
            line, col = getattr(exc, "position", (None, None))
            snippet = ""
            if isinstance(line, int) and line >= 1:
                lines = text.splitlines()
                if line <= len(lines):
                    raw_line = lines[line - 1]
                    start = max(0, (col or 0) - 40)
                    snippet = f" | near: {raw_line[start : start + 80]!r}"
            xml_error = f"XML parse error (line {line}, col {col}): {exc}{snippet}"

    valid = (xml_error is None) and (not unresolved_tokens) and (not has_no_value) and (not has_empty_table)
    return {
        "valid": valid,
        "xml_error": xml_error,
        "unresolved_tokens": unresolved_tokens,
        "has_no_value": has_no_value,
        "has_empty_table": has_empty_table,
    }


def _parse_iso_timestamp(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    cleaned = ts.strip()
    if not cleaned:
        return None
    try:
        return datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_analysis_stale(analysis_modified: str | None, model_modified: str | None) -> bool:
    if not analysis_modified or not model_modified:
        return False
    dt_analysis = _parse_iso_timestamp(analysis_modified)
    dt_model = _parse_iso_timestamp(model_modified)
    if dt_analysis is not None and dt_model is not None:
        return dt_analysis < dt_model
    return str(analysis_modified) < str(model_modified)


def _extract_possible_value_items(payload: Any) -> list[dict[str, str]]:
    """Normalize ``/possibleValues`` response payloads into ``[{"key": ..., "value": ...}]``."""
    raw_items: list[Any]
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            raw_items = payload["items"]
        elif isinstance(payload.get("possibleValues"), list):
            raw_items = payload["possibleValues"]
        else:
            raw_items = []
    else:
        raw_items = []

    normalized: list[dict[str, str]] = []
    for item in raw_items:
        if isinstance(item, dict):
            key = item.get("key")
            if key is None:
                key = item.get("id")
            if key is None:
                key = item.get("name")
            val = item.get("value")
            if val is None:
                val = item.get("name")
            if val is None:
                val = key
            if key is not None:
                normalized.append({"key": str(key), "value": "" if val is None else str(val)})
        elif item is not None:
            text = str(item)
            normalized.append({"key": text, "value": text})
    return normalized


def _extract_output_xml_from_response(resp: httpx.Response) -> str:
    """Extract BIRD XML string from a ``POST .../outputs`` HTTP response."""
    if not resp.content:
        return ""
    try:
        body = resp.json()
    except ValueError:
        return resp.text
    if isinstance(body, dict):
        if "outputValue" in body and body["outputValue"] is not None:
            return str(body["outputValue"])
        items = body.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return str(items[0].get("outputValue") or "")
    return resp.text


def _order_analysis_steps(
    analysis_steps: list[dict[str, Any]],
    ui_steps: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any] | None, int]]:
    """Order JSON analysis steps strictly by model UI step ``order`` (or trailing step number)."""
    ui_by_id: dict[str, dict[str, Any]] = {}
    for ui_step in ui_steps:
        if ui_step.get("id"):
            ui_by_id[ui_step["id"]] = ui_step
        if ui_step.get("modelStepId"):
            ui_by_id[ui_step["modelStepId"]] = ui_step

    ordered: list[tuple[int, int, dict[str, Any], dict[str, Any] | None]] = []
    for idx, step in enumerate(analysis_steps):
        model_step_id = str(step.get("modelStepId") or step.get("id") or "")
        ui_match = ui_by_id.get(model_step_id) or ui_by_id.get(str(step.get("id") or ""))
        if ui_match is not None:
            step_order = int(ui_match["order"])
        else:
            step_order = _infer_step_order(model_step_id, None, 10000 + idx)
        ordered.append((step_order, idx, step, ui_match))

    ordered.sort(key=lambda entry: (entry[0], entry[1]))
    return [(entry[2], entry[3], entry[0]) for entry in ordered]


async def _fetch_model_ui_xml(
    client: httpx.AsyncClient,
    model_name: str,
    analysis_id: str | None = None,
) -> str:
    """Fetch ``model.ui+xml`` (or fallback ``analysis.ui+xml``) cleanly."""
    if analysis_id:
        resp = await client.get(
            _url(client, f"/iotAnalysis/analyses/{analysis_id}"),
            headers={"Accept": "application/vnd.sas.iot.analysis.ui+xml"},
        )
        if resp.status_code == 200 and resp.text.strip():
            return resp.text

    if model_name:
        resp = await client.get(
            _url(client, f"/iotAnalysisModels/models/{model_name}"),
            headers={"Accept": "application/vnd.sas.iot.analysis.model.ui+xml"},
        )
        if resp.status_code == 200 and resp.text.strip():
            return resp.text
    return ""


async def simulate_step_lookups(
    client: httpx.AsyncClient,
    analysis_id: str,
    step_id: str | None = None,
) -> dict[str, Any]:
    """Simulate AIoT UI ``POST .../possibleValues`` lookups and verify saved key retention."""
    resp_anl = await client.get(
        _url(client, f"/iotAnalysis/analyses/{analysis_id}"),
        headers={"Accept": "application/vnd.sas.iot.analysis+json"},
    )
    resp_anl.raise_for_status()
    analysis = resp_anl.json()

    analysis_name = str(analysis.get("name") or "")
    model_name = str(analysis.get("modelName") or "")
    analysis_steps = analysis.get("steps") or []

    ui_xml = await _fetch_model_ui_xml(client, model_name=model_name, analysis_id=analysis_id)
    ui_steps = parse_model_ui_steps(ui_xml) if ui_xml else []

    # Merge all steps' outputParameters + inputParameters into live values dict
    merged_values: dict[str, str] = {}
    saved_by_step: dict[str, dict[str, str]] = {}

    for st in analysis_steps:
        for out_p in st.get("outputParameters") or []:
            pname = out_p.get("parameterName")
            pval = out_p.get("parameterValue")
            if pname and pval is not None:
                merged_values[str(pname)] = str(pval)

    for st in analysis_steps:
        step_map: dict[str, str] = {}
        for in_p in st.get("inputParameters") or []:
            pname = in_p.get("parameterName")
            pval = in_p.get("parameterValue")
            if pname:
                str_val = "" if pval is None else str(pval)
                step_map[str(pname)] = str_val
                if str_val or str(pname) not in merged_values:
                    merged_values[str(pname)] = str_val
        if st.get("id"):
            saved_by_step[str(st["id"])] = step_map
        if st.get("modelStepId"):
            saved_by_step[str(st["modelStepId"])] = step_map

    ordered_pairs = _order_analysis_steps(analysis_steps, ui_steps)
    if step_id is not None:
        filtered = [
            pair
            for pair in ordered_pairs
            if pair[0].get("id") == step_id
            or pair[0].get("modelStepId") == step_id
            or (pair[1] is not None and (pair[1].get("id") == step_id or pair[1].get("modelStepId") == step_id))
        ]
        if not filtered:
            return {
                "analysis_id": analysis_id,
                "analysis_name": analysis_name,
                "model_name": model_name,
                "status": "fail",
                "issues": [f"Step '{step_id}' not found in analysis '{analysis_id}'"],
                "parameters": [],
            }
        ordered_pairs = filtered

    issues: list[str] = []
    param_results: list[dict[str, Any]] = []

    for anl_step, ui_step, _order in ordered_pairs:
        if ui_step is None:
            continue
        anl_step_id = str(anl_step.get("id") or "")
        model_step_id = str(anl_step.get("modelStepId") or ui_step.get("modelStepId") or ui_step.get("id") or "")
        step_saved = saved_by_step.get(model_step_id) or saved_by_step.get(anl_step_id) or {}
        step_values = {**merged_values, **step_saved}

        for param in ui_step.get("parameters", []):
            lookup_type = (param.get("lookupType") or "").upper()
            if lookup_type not in _LOOKUP_TYPES:
                continue

            param_name = param["name"]
            display_control = (param.get("displayControl") or "").upper()
            saved_value = step_saved.get(param_name, merged_values.get(param_name, ""))

            pv_url = _url(
                client,
                f"/iotAnalysis/analyses/{analysis_id}/steps/{model_step_id}/inputs/{param_name}/possibleValues",
            )
            resp_pv = await client.post(
                pv_url,
                json={"values": step_values},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )

            entry: dict[str, Any] = {
                "step_id": anl_step_id,
                "model_step_id": model_step_id,
                "parameter_name": param_name,
                "display_control": display_control,
                "lookup_type": lookup_type,
                "saved_value": saved_value,
                "http_status": resp_pv.status_code,
            }

            if resp_pv.status_code >= 400:
                msg = f"{model_step_id}.{param_name}: HTTP {resp_pv.status_code} from possibleValues"
                issues.append(msg)
                entry["status"] = "fail"
                entry["error"] = msg
                param_results.append(entry)
                continue

            items = _extract_possible_value_items(resp_pv.json())
            returned_keys = [it["key"] for it in items]
            key_set = set(returned_keys)
            meta_map_ci = {it["key"].upper(): it["value"] for it in items}

            entry["returned_count"] = len(returned_keys)
            entry["sample_keys"] = returned_keys[:10]

            if display_control == "STABLEPERIOD":
                lib = meta_map_ci.get("LIBRARYNAME", "")
                tbl = meta_map_ci.get("TABLENAME", "")
                key_col = meta_map_ci.get("KEYCOLUMNNAME", "")
                val_col = meta_map_ci.get("VALUECOLUMNNAME", "")
                where_cond = meta_map_ci.get("WHERECONDITION", "")
                resolve_on_ui = meta_map_ci.get("RESOLVEONUI", "")

                table_exists = False
                column_exists = False
                columns_count = 0

                if lib and tbl:
                    cols_url = _url(
                        client,
                        f"/casManagement/servers/cas-shared-default/caslibs/{lib}/tables/{tbl}/columns",
                    )
                    resp_cols = await client.get(
                        cols_url,
                        params={"limit": 500},
                        headers={"Accept": "application/json"},
                    )
                    if resp_cols.status_code == 200:
                        table_exists = True
                        col_items = (resp_cols.json() or {}).get("items") or []
                        columns_count = len(col_items)
                        col_names_upper = {
                            str(c.get("name") or "").upper()
                            for c in col_items
                            if isinstance(c, dict) and c.get("name")
                        }
                        column_exists = bool(val_col) and val_col.upper() in col_names_upper

                entry["stableperiod_meta"] = {
                    "resolve_on_ui": resolve_on_ui,
                    "library": lib,
                    "table": tbl,
                    "key_column": key_col,
                    "value_column": val_col,
                    "where": where_cond,
                    "table_exists": table_exists,
                    "column_exists": column_exists,
                    "columns_count": columns_count,
                }

                step_issues: list[str] = []
                if not lib or not tbl:
                    step_issues.append(
                        f"{model_step_id}.{param_name} (STABLEPERIOD): missing LibraryName/TableName in metadata"
                    )
                elif not table_exists:
                    step_issues.append(
                        f"{model_step_id}.{param_name} (STABLEPERIOD): CAS table {lib}.{tbl} not found"
                    )
                elif not val_col:
                    step_issues.append(
                        f"{model_step_id}.{param_name} (STABLEPERIOD): empty ValueColumnName in metadata"
                    )
                elif not column_exists:
                    step_issues.append(
                        f"{model_step_id}.{param_name} (STABLEPERIOD): target column '{val_col}' "
                        f"not found in {lib}.{tbl}"
                    )

                if step_issues:
                    issues.extend(step_issues)
                    entry["status"] = "fail"
                    entry["retained"] = False
                else:
                    entry["status"] = "pass"
                    entry["retained"] = True

            elif display_control in _SINGLE_SELECT_CONTROLS:
                multi_value_in_single_select = False
                retained = True

                if "RESOLVEONUI" in meta_map_ci:
                    retained = False
                    issues.append(
                        f"{model_step_id}.{param_name} ({display_control}): RESOLVEONUI metadata returned "
                        "instead of data rows (wipes saved selection)"
                    )
                elif saved_value:
                    if "," in saved_value and saved_value not in key_set:
                        multi_value_in_single_select = True
                        retained = False
                        issues.append(
                            f"{model_step_id}.{param_name} ({display_control}): comma-separated value "
                            f"{saved_value!r} is not a valid single key"
                        )
                    elif saved_value not in key_set:
                        retained = False
                        issues.append(
                            f"{model_step_id}.{param_name} ({display_control}): saved value {saved_value!r} "
                            f"not present in {len(returned_keys)} returned possibleValues keys"
                        )

                entry["multi_value_in_single_select"] = multi_value_in_single_select
                entry["retained"] = retained
                entry["status"] = "pass" if retained else "fail"

            elif display_control == "MULTISELECT":
                tokens = [t.strip() for t in saved_value.split(",") if t.strip()] if saved_value else []
                missing_tokens: list[str] = []
                retained = True

                if "RESOLVEONUI" in meta_map_ci:
                    retained = False
                    missing_tokens = list(tokens)
                    issues.append(
                        f"{model_step_id}.{param_name} (MULTISELECT): RESOLVEONUI metadata returned "
                        "instead of data rows (wipes saved selection)"
                    )
                elif tokens:
                    missing_tokens = [tok for tok in tokens if tok not in key_set]
                    if missing_tokens:
                        retained = False
                        issues.append(
                            f"{model_step_id}.{param_name} (MULTISELECT): missing tokens {missing_tokens} "
                            f"not in {len(returned_keys)} returned possibleValues keys"
                        )

                entry["missing_tokens"] = missing_tokens
                entry["retained"] = retained
                entry["status"] = "pass" if retained else "fail"

            else:
                entry["retained"] = True
                entry["status"] = "pass"

            param_results.append(entry)

    return {
        "analysis_id": analysis_id,
        "analysis_name": analysis_name,
        "model_name": model_name,
        "status": "fail" if issues else "pass",
        "issues": issues,
        "parameters": param_results,
    }


async def _list_folder_analysis_ids(client: httpx.AsyncClient, folder_id: str) -> list[tuple[str, str]]:
    """Return ``[(analysis_id, member_name), ...]`` for all analysis members in *folder_id*."""
    members: list[dict[str, Any]] = []
    start = 0
    limit = 200
    while True:
        params: dict[str, Any] = {"limit": limit}
        if start > 0:
            params["start"] = start
        resp = await client.get(
            _url(client, f"/folders/folders/{folder_id}/members"),
            params=params,
            headers={"Accept": "application/vnd.sas.collection+json, application/json"},
        )
        resp.raise_for_status()
        data = resp.json() or {}
        page = data.get("items") or []
        members.extend(page)
        total = int(data.get("count") or len(members))
        if not page or len(members) >= total or len(page) < limit:
            break
        start += len(page)

    results: list[tuple[str, str]] = []
    for member in members:
        content_type = str(member.get("contentType") or "").lower()
        uri = str(member.get("uri") or "")
        if content_type != "analysis" and not uri.startswith("/iotAnalysis/analyses/"):
            continue
        match = _ANALYSIS_ID_FROM_URI_RE.search(uri)
        aid = match.group(1) if match else str(member.get("id") or "")
        if aid:
            results.append((aid, str(member.get("name") or "")))
    return results


async def _get_cached_model_meta(
    client: httpx.AsyncClient,
    model_name: str,
    cache: dict[str, dict[str, Any]],
    locks: dict[str, asyncio.Lock],
    locks_guard: asyncio.Lock,
    *,
    include_detail: bool = True,
) -> dict[str, Any]:
    if model_name in cache and (not include_detail or "modifiedTimeStamp" in cache[model_name]):
        return cache[model_name]

    async with locks_guard:
        model_lock = locks.setdefault(model_name, asyncio.Lock())

    async with model_lock:
        if model_name in cache and (not include_detail or "modifiedTimeStamp" in cache[model_name]):
            return cache[model_name]

        modified_ts: str | None = None
        ui_steps: list[dict[str, Any]] = []

        if include_detail:
            resp_meta = await client.get(
                _url(client, f"/iotAnalysisModels/models/{model_name}"),
                headers={
                    "Accept": (
                        "application/vnd.sas.iot.analysis.model+json, "
                        "application/vnd.sas.iot.analysis.model.detail+json, application/json"
                    )
                },
            )
            if resp_meta.status_code == 200:
                try:
                    body = resp_meta.json()
                    if isinstance(body, dict):
                        modified_ts = body.get("modifiedTimeStamp") or body.get("modifiedTime")
                except ValueError:
                    pass

        resp_ui = await client.get(
            _url(client, f"/iotAnalysisModels/models/{model_name}"),
            headers={"Accept": "application/vnd.sas.iot.analysis.model.ui+xml"},
        )
        if resp_ui.status_code == 200 and resp_ui.text.strip():
            try:
                ui_steps = parse_model_ui_steps(resp_ui.text)
            except ET.ParseError:
                ui_steps = []

        entry: dict[str, Any] = {"ui_steps": ui_steps}
        if include_detail:
            entry["modifiedTimeStamp"] = modified_ts
        cache[model_name] = entry
        return entry


async def _detect_broken_icu_members(
    client: httpx.AsyncClient,
    folder_id: str,
) -> list[dict[str, Any]]:
    """Query ``POST /iotAnalysis/folderMembers`` for ``iot-analysis-api-icu.*`` broken folder entries."""
    try:
        resp = await client.post(
            _url(client, "/iotAnalysis/folderMembers"),
            json={"resources": [folder_id]},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/vnd.sas.collection+json, application/json",
            },
        )
    except httpx.HTTPError:
        return []
    if resp.status_code != 200:
        return []
    try:
        body = resp.json()
    except ValueError:
        return []
    items = (body.get("items") or []) if isinstance(body, dict) else []
    broken: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        display_type = str(item.get("displayType") or "").strip()
        if not display_type.startswith("iot-analysis-api-icu."):
            continue
        item_type = str(item.get("type") or "")
        dt_lower = display_type.lower()
        type_lower = item_type.lower()
        if "dataselection" in dt_lower or type_lower == "dataselection":
            remediation = (
                "Remove the redundant folder member via remove_folder_member_tool; "
                "AIoT links Data Selections automatically via analysis.dataSelectionId "
                "while keeping them owned in My Folder."
            )
        elif "report" in dt_lower or type_lower == "report":
            remediation = (
                "Move the standalone VA report to My Folder via move_folder_member_tool "
                "and wrap it in a 1-step dataSelectionRequired=false CAF (e.g. FLEET_CMD) "
                "inside the AIoT project folder."
            )
        else:
            remediation = (
                "Remove or move this unsupported folder member out of the AIoT project folder "
                "to clear the broken iot-analysis-api-icu entry."
            )
        broken.append(
            {
                "id": str(item.get("id") or ""),
                "name": str(item.get("name") or ""),
                "type": item_type,
                "displayType": display_type,
                "remediation": remediation,
            }
        )
    return broken


async def audit_folder_analyses(
    client: httpx.AsyncClient,
    folder_id: str,
    model_name: str | None = None,
    check_outputs: bool = True,
    check_lookups: bool = False,
    max_concurrency: int = 8,
) -> dict[str, Any]:
    """Audit every AIoT analysis in *folder_id* for staleness, step status, required params, XML, and lookups."""
    entries, broken_icu_members = await asyncio.gather(
        _list_folder_analysis_ids(client, folder_id),
        _detect_broken_icu_members(client, folder_id),
    )
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))
    model_cache: dict[str, dict[str, Any]] = {}
    model_locks: dict[str, asyncio.Lock] = {}
    locks_guard = asyncio.Lock()
    model_filter_upper = model_name.strip().upper() if model_name else None

    async def _inspect_one(aid: str, fallback_name: str) -> dict[str, Any] | None:
        async with sem:
            resp = await client.get(
                _url(client, f"/iotAnalysis/analyses/{aid}"),
                headers={"Accept": "application/vnd.sas.iot.analysis+json"},
            )
            resp.raise_for_status()
            analysis = resp.json() or {}

            mname = str(analysis.get("modelName") or "")
            if model_filter_upper and mname.upper() != model_filter_upper:
                return None

            model_meta = (
                await _get_cached_model_meta(client, mname, model_cache, model_locks, locks_guard)
                if mname
                else {"modifiedTimeStamp": None, "ui_steps": []}
            )

            anl_modified = analysis.get("modifiedTimeStamp")
            model_modified = model_meta.get("modifiedTimeStamp")
            is_stale = _is_analysis_stale(anl_modified, model_modified)

            analysis_steps = analysis.get("steps") or []
            ui_steps: list[dict[str, Any]] = model_meta.get("ui_steps") or []
            ordered_pairs = _order_analysis_steps(analysis_steps, ui_steps)

            non_completed_steps: list[dict[str, Any]] = []
            missing_required_params: list[dict[str, str]] = []

            for anl_step, ui_step, _order in ordered_pairs:
                status_val = str(anl_step.get("status") or "")
                if status_val.upper() != "COMPLETED":
                    non_completed_steps.append(
                        {
                            "id": anl_step.get("id"),
                            "modelStepId": anl_step.get("modelStepId"),
                            "status": status_val,
                        }
                    )

                if ui_step is not None:
                    present_params = {
                        str(p.get("parameterName") or ""): p.get("parameterValue")
                        for p in (anl_step.get("inputParameters") or [])
                        if p.get("parameterName")
                    }
                    m_step_id = str(anl_step.get("modelStepId") or ui_step.get("id") or "")
                    for param in ui_step.get("parameters", []):
                        if param.get("required"):
                            pname = param["name"]
                            if pname not in present_params or present_params[pname] in (None, ""):
                                missing_required_params.append({"step": m_step_id, "parameter": pname})

            output_xml_issues: list[dict[str, Any]] = []
            if check_outputs and ordered_pairs:
                steps_to_check = ordered_pairs if len(ordered_pairs) == 1 else ordered_pairs[1:]
                for anl_step, _ui_step, _order in steps_to_check:
                    sid = str(anl_step.get("id") or "")
                    if not sid:
                        continue
                    out_resp = await client.post(
                        _url(client, f"/iotAnalysis/analyses/{aid}/steps/{sid}/outputs"),
                        json={},
                        headers={"Accept": "application/json"},
                    )
                    if out_resp.status_code >= 400:
                        output_xml_issues.append(
                            {
                                "step_id": sid,
                                "modelStepId": anl_step.get("modelStepId"),
                                "valid": False,
                                "xml_error": f"HTTP {out_resp.status_code} from outputs endpoint",
                                "unresolved_tokens": [],
                                "has_no_value": False,
                                "has_empty_table": False,
                            }
                        )
                    else:
                        xml_text = _extract_output_xml_from_response(out_resp)
                        validation = validate_live_output_xml(xml_text)
                        if not validation["valid"]:
                            output_xml_issues.append(
                                {
                                    "step_id": sid,
                                    "modelStepId": anl_step.get("modelStepId"),
                                    **validation,
                                }
                            )

            lookup_issues: list[str] = []
            if check_lookups:
                lkp_res = await simulate_step_lookups(client, aid)
                if lkp_res.get("status") != "pass":
                    lookup_issues = list(lkp_res.get("issues") or [])

            healthy = (
                (not is_stale)
                and (not non_completed_steps)
                and (not missing_required_params)
                and (not output_xml_issues)
                and (not lookup_issues)
            )
            return {
                "id": aid,
                "name": str(analysis.get("name") or fallback_name),
                "modelName": mname,
                "modifiedTimeStamp": anl_modified,
                "modelModifiedTimeStamp": model_modified,
                "is_stale": is_stale,
                "healthy": healthy,
                "failed_steps": non_completed_steps,
                "missing_required_params": missing_required_params,
                "output_xml_issues": output_xml_issues,
                "lookup_issues": lookup_issues,
            }

    raw_results = await asyncio.gather(*(_inspect_one(aid, name) for aid, name in entries))
    analyses_out = [r for r in raw_results if r is not None]

    return {
        "folder_id": folder_id,
        "total": len(analyses_out),
        "healthy": sum(1 for a in analyses_out if a["healthy"]),
        "stale": sum(1 for a in analyses_out if a["is_stale"]),
        "failed_steps": sum(1 for a in analyses_out if a["failed_steps"]),
        "xml_invalid": sum(1 for a in analyses_out if a["output_xml_issues"]),
        "lookup_broken": sum(1 for a in analyses_out if a["lookup_issues"]),
        "broken_icu_members": broken_icu_members,
        "broken_icu_count": len(broken_icu_members),
        "analyses": analyses_out,
    }


def _extract_job_info(run_res: dict[str, Any], step_id: str) -> tuple[str | None, str | None]:
    """Extract ``(job_id, poll_url)`` from a ``POST .../steps/{sid}/jobs`` response."""
    links = run_res.get("links") or []
    for link in links:
        if link.get("rel") == "job":
            href = str(link.get("href") or link.get("uri") or "")
            if href:
                match = _JOB_ID_FROM_HREF_RE.search(href)
                return (match.group(1) if match else None), href

    if job_id := run_res.get("jobId"):
        return str(job_id), f"/jobExecution/jobs/{job_id}"

    for link in links:
        if link.get("rel") == "analysis-step-status":
            href = str(link.get("href") or link.get("uri") or "")
            if href:
                return None, href

    return None, f"/iotAnalysis/analysisActions/status?stepId={step_id}"


async def _poll_step_job_state(
    client: httpx.AsyncClient,
    job_id: str | None,
    poll_url: str | None,
    poll_interval_s: float,
    timeout_s: float,
) -> str:
    """Poll job state via ``/jobExecution/jobs/{jobId}/state`` (or fallback URL) until terminal."""
    deadline = time.monotonic() + timeout_s
    use_state_endpoint = job_id is not None

    while True:
        state = ""
        if use_state_endpoint and job_id:
            resp = await client.get(
                _url(client, f"/jobExecution/jobs/{job_id}/state"),
                headers={"Accept": "text/plain, application/json"},
            )
            if resp.status_code == 404:
                use_state_endpoint = False
                continue
            resp.raise_for_status()
            try:
                body = resp.json()
                if isinstance(body, dict):
                    state = str(body.get("state") or body.get("status") or "").strip().lower()
                else:
                    state = str(body).strip().lower()
            except ValueError:
                state = resp.text.strip().strip('"').lower()
        elif poll_url:
            resp = await client.get(
                _url(client, poll_url),
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            body = resp.json() or {}
            state = str(body.get("state") or body.get("status") or "").strip().lower()
        else:
            return "failed"

        if state in _TERMINAL_JOB_STATES:
            return state
        if time.monotonic() >= deadline:
            return "timedout"
        await asyncio.sleep(poll_interval_s)


async def _fetch_job_log_error_count(client: httpx.AsyncClient, job_id: str | None) -> int:
    """Fetch a job execution log and count SAS ``ERROR:`` lines."""
    if not job_id:
        return 0

    log_text = ""
    resp = await client.get(
        _url(client, f"/jobExecution/jobs/{job_id}/log/content"),
        headers={"Accept": "text/plain"},
    )
    if resp.status_code == 200:
        log_text = _extract_log_text(resp)
    else:
        job_resp = await client.get(
            _url(client, f"/jobExecution/jobs/{job_id}"),
            headers={"Accept": "application/json"},
        )
        if job_resp.status_code == 200:
            try:
                job_data = job_resp.json() or {}
            except ValueError:
                job_data = {}
            log_link = next(
                (lk for lk in (job_data.get("links") or []) if lk.get("rel") == "log"),
                None,
            )
            if log_link:
                log_href = str(log_link.get("href") or log_link.get("uri") or "")
                if log_href:
                    l_resp = await client.get(
                        _url(client, log_href),
                        headers={"Accept": "text/plain, application/json"},
                    )
                    if l_resp.status_code == 200:
                        try:
                            l_json = l_resp.json()
                            content_link = next(
                                (lk for lk in (l_json.get("links") or []) if lk.get("rel") == "content"),
                                None,
                            )
                            if content_link:
                                c_href = str(content_link.get("href") or content_link.get("uri") or "")
                                if c_href:
                                    c_resp = await client.get(
                                        _url(client, c_href),
                                        headers={"Accept": "text/plain"},
                                    )
                                    if c_resp.status_code == 200:
                                        log_text = _extract_log_text(c_resp)
                            else:
                                log_text = _extract_log_text(l_resp)
                        except ValueError:
                            log_text = l_resp.text

    if not log_text:
        return 0
    return sum(1 for line in log_text.splitlines() if _SAS_LOG_ERROR_RE.search(line))


def _extract_log_text(resp: httpx.Response) -> str:
    """Extract plain log lines from either ``text/plain`` or Viya JSON ``{items: [{line}]}``."""
    text = resp.text or ""
    if text.lstrip().startswith("{"):
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("items"), list):
                return "\n".join(
                    str(item.get("line", "")) if isinstance(item, dict) else str(item) for item in body["items"]
                )
        except ValueError:
            pass
    return text


async def rerun_analyses_waves(
    client: httpx.AsyncClient,
    analysis_ids: list[str],
    start_step: int = 1,
    max_concurrency: int = 5,
    poll_interval_s: float = 3.0,
    timeout_s: float = 1200.0,
    verify_outputs: bool = True,
) -> dict[str, Any]:
    """Rerun *analysis_ids* in bounded concurrent waves, executing steps strictly in model order."""
    sem = asyncio.Semaphore(max(1, int(max_concurrency)))
    model_cache: dict[str, dict[str, Any]] = {}
    model_locks: dict[str, asyncio.Lock] = {}
    locks_guard = asyncio.Lock()

    async def _run_one_analysis(aid: str) -> dict[str, Any]:
        async with sem:
            try:
                resp_anl = await client.get(
                    _url(client, f"/iotAnalysis/analyses/{aid}"),
                    headers={"Accept": "application/vnd.sas.iot.analysis+json"},
                )
                resp_anl.raise_for_status()
                analysis = resp_anl.json() or {}
            except httpx.HTTPError as exc:
                return {
                    "analysis_id": aid,
                    "analysis_name": "",
                    "model_name": "",
                    "status": "failed",
                    "error": f"Failed to fetch analysis: {exc}",
                    "steps": [],
                    "output_checks": [],
                }

            analysis_name = str(analysis.get("name") or "")
            model_name = str(analysis.get("modelName") or "")
            analysis_steps = analysis.get("steps") or []

            ui_steps: list[dict[str, Any]] = []
            if model_name:
                model_meta = await _get_cached_model_meta(
                    client, model_name, model_cache, model_locks, locks_guard, include_detail=False
                )
                ui_steps = model_meta.get("ui_steps") or []
            if not ui_steps:
                ui_xml = await _fetch_model_ui_xml(client, model_name="", analysis_id=aid)
                if ui_xml:
                    try:
                        ui_steps = parse_model_ui_steps(ui_xml)
                    except ET.ParseError:
                        ui_steps = []

            ordered_pairs = _order_analysis_steps(analysis_steps, ui_steps)
            step_results: list[dict[str, Any]] = []
            analysis_failed = False

            for step_pos, (anl_step, _ui_step, step_order) in enumerate(ordered_pairs, start=1):
                if step_pos < start_step:
                    continue
                sid = str(anl_step.get("id") or "")
                m_step_id = str(anl_step.get("modelStepId") or sid)

                try:
                    run_resp = await client.post(
                        _url(client, f"/iotAnalysis/analyses/{aid}/steps/{sid}/jobs"),
                        json={},
                        headers={"Accept": "application/json"},
                    )
                    run_resp.raise_for_status()
                    run_data = run_resp.json() if run_resp.content else {}
                except httpx.HTTPError as exc:
                    step_results.append(
                        {
                            "step_id": sid,
                            "modelStepId": m_step_id,
                            "order": step_order,
                            "job_id": None,
                            "state": "failed",
                            "error_lines": 0,
                            "ok": False,
                            "error": str(exc),
                        }
                    )
                    analysis_failed = True
                    break

                job_id, poll_url = _extract_job_info(run_data, sid)
                state = await _poll_step_job_state(client, job_id, poll_url, poll_interval_s, timeout_s)
                error_lines = await _fetch_job_log_error_count(client, job_id)
                step_ok = (state in _SUCCESS_JOB_STATES) and (error_lines == 0)

                step_results.append(
                    {
                        "step_id": sid,
                        "modelStepId": m_step_id,
                        "order": step_order,
                        "job_id": job_id,
                        "state": state,
                        "error_lines": error_lines,
                        "ok": step_ok,
                    }
                )
                if not step_ok:
                    analysis_failed = True
                    break

            output_checks: list[dict[str, Any]] = []
            if verify_outputs and not analysis_failed and ordered_pairs:
                steps_to_check = ordered_pairs if len(ordered_pairs) == 1 else ordered_pairs[1:]
                for anl_step, _ui_step, _order in steps_to_check:
                    sid = str(anl_step.get("id") or "")
                    if not sid:
                        continue
                    out_resp = await client.post(
                        _url(client, f"/iotAnalysis/analyses/{aid}/steps/{sid}/outputs"),
                        json={},
                        headers={"Accept": "application/json"},
                    )
                    if out_resp.status_code >= 400:
                        output_checks.append(
                            {
                                "step_id": sid,
                                "modelStepId": anl_step.get("modelStepId"),
                                "valid": False,
                                "xml_error": f"HTTP {out_resp.status_code} from outputs endpoint",
                                "unresolved_tokens": [],
                                "has_no_value": False,
                                "has_empty_table": False,
                            }
                        )
                    else:
                        validation = validate_live_output_xml(_extract_output_xml_from_response(out_resp))
                        output_checks.append(
                            {
                                "step_id": sid,
                                "modelStepId": anl_step.get("modelStepId"),
                                **validation,
                            }
                        )

            return {
                "analysis_id": aid,
                "analysis_name": analysis_name,
                "model_name": model_name,
                "status": "failed" if analysis_failed else "completed",
                "steps": step_results,
                "output_checks": output_checks,
            }

    results = list(await asyncio.gather(*(_run_one_analysis(aid) for aid in analysis_ids)))

    completed_analyses = sum(1 for r in results if r["status"] == "completed")
    failed_analyses = len(results) - completed_analyses
    ok_steps = sum(1 for r in results for st in r["steps"] if st.get("ok"))
    failed_steps = sum(1 for r in results for st in r["steps"] if not st.get("ok"))
    xml_ok = sum(1 for r in results for oc in r["output_checks"] if oc.get("valid"))
    xml_bad = sum(1 for r in results for oc in r["output_checks"] if not oc.get("valid"))

    return {
        "total_analyses": len(analysis_ids),
        "completed_analyses": completed_analyses,
        "failed_analyses": failed_analyses,
        "ok_steps": ok_steps,
        "failed_steps": failed_steps,
        "xml_ok": xml_ok,
        "xml_bad": xml_bad,
        "results": results,
    }
