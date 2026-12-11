# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tier 15 — Custom Analysis Framework (authoring AIoT analysis types).

Tier 12 runs the analyses a Viya deployment already offers. This tier builds the
*types* those analyses are instances of: the input form, the SAS code, and the
Visual Analytics report the results render into, packaged as the zip
``/iotAnalysisModels`` transports.

The format is unforgiving in ways that fail silently — a report token with no
producer renders an empty page and raises nothing — so the write tools validate
before they upload and say what is wrong in terms of the fix. Two tools exist
specifically to keep a model off the two hardest paths:

* :func:`describe_caf_schema` discloses the format a layer at a time, so the
  vocabularies do not have to be in context to author against them;
* ``templatize_va_report`` converts a report that already works in Visual
  Analytics into a step template, instead of generating BIRD XML blind.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastmcp import Context, FastMCP
from pydantic import BeforeValidator, Field

from ..config import MAX_UPLOAD_BYTES, VIYA_ENDPOINT
from ..helpers import caf_helpers as caf
from ..helpers import report_export_helpers
from ..helpers.caf_registry import (
    COLLECTION_ACCEPT,
    LOOKUPS_PATH,
    MODEL_ACCEPT,
    MODEL_PATH,
    MODEL_STEPS_PATH,
    MODELS_PATH,
    REPORT_CONTENT_PATH,
    REPORT_CONTENT_XML_ACCEPT,
    ZIP_MEDIA_TYPE,
)
from ..viya_client import (
    delete_resource,
    get_json,
    get_paged_items,
    logger,
    raise_for_viya_status,
    url_path_segment,
)
from ._common import check_local_file_access, coerce_json_dict, make_session_helpers

JsonDict = Annotated[dict[str, Any], BeforeValidator(coerce_json_dict)]


async def _fetch_package(client: Any, name: str) -> dict[str, Any]:
    """GET an analysis type as its zip and unpack it."""
    safe_name = url_path_segment(name, "name")
    resp = await client.get(
        f"{VIYA_ENDPOINT}{MODEL_PATH.format(name=safe_name)}",
        headers={"Accept": ZIP_MEDIA_TYPE},
    )
    raise_for_viya_status(resp)
    return caf.read_package(resp.content)


def register(mcp: FastMCP, get_token: Callable[[Context], Awaitable[str]]) -> None:
    """Register Tier 15 (Custom Analysis Framework) tools on *mcp*."""

    viya_session, _ = make_session_helpers(get_token)

    # --- learning the format -------------------------------------------------

    @mcp.tool()
    async def describe_caf_schema(
        ctx: Context,
        topic: Annotated[
            str | None,
            Field(
                default=None,
                description="One of: overview, package, registration, parameters, lookups, "
                "containers, interactions, code, output, tokens, gotchas.",
            ),
        ] = None,
        control: Annotated[
            str | None,
            Field(default=None, description="Document one display control, e.g. 'STABLEPERIOD'."),
        ] = None,
    ) -> dict[str, Any]:
        """Explains the Custom Analysis Framework package format, one layer at a time.

        Call with no arguments for the index, then drill into the layer you are
        writing. Read `topic='tokens'` before writing any step that produces a
        report: the rule that an output param named X is read as `{{.X}}` is the
        whole name mapping, and getting it wrong fails silently at runtime.

        Args:
            topic: Which layer of the format to describe.
            control: A display control name to document on its own.
        """
        return caf.describe(topic=topic, control=control)

    # --- reading what is deployed --------------------------------------------

    @mcp.tool()
    async def list_analysis_types(
        ctx: Context,
        analysis_type: Annotated[
            str | None, Field(default=None, description="Filter to CUSTOM, STANDARD or ALERTS.")
        ] = None,
        key_group: Annotated[
            str | None, Field(default=None, description="Filter to PRODUCT, ASSET or PRD_ASSET.")
        ] = None,
        limit: Annotated[int, Field(default=100, ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Lists the AIoT analysis types installed in this deployment.

        These are the templates users create analyses from — the shipped standard
        ones and any custom ones. Use get_analysis_type or export_analysis_type
        to read one, including a SAS-shipped one, as a worked example.

        Args:
            analysis_type: Restrict to one registration type.
            key_group: Restrict to one key group.
            limit: Maximum number of types to return.
        """
        async with viya_session("list_analysis_types", ctx) as client:
            items, total = await get_paged_items(MODELS_PATH, client, limit=limit)
            # The collection spells three of these differently from the package
            # and from the OpenAPI spec: analysisType, domainGroup, activeFlag.
            # Verified against a live deployment — reading 'type'/'keyGroup'/
            # 'active' here returns None for every row and silently empties the
            # filters below. The documented names are kept as fallbacks.
            rows = [
                {
                    "name": i.get("name"),
                    "display_name": i.get("displayName"),
                    "type": i.get("analysisType", i.get("type")),
                    "key_group": i.get("domainGroup", i.get("keyGroup")),
                    "active": i.get("activeFlag", i.get("active")),
                    "description": i.get("description"),
                    "step_count": i.get("stepCount"),
                    "modified": i.get("modifiedTimeStamp"),
                }
                for i in items
            ]
            if analysis_type:
                rows = [r for r in rows if str(r.get("type", "")).upper() == analysis_type.upper()]
            if key_group:
                rows = [r for r in rows if str(r.get("key_group", "")).upper() == key_group.upper()]
            return {"count": len(rows), "total_available": total, "analysis_types": rows}

    @mcp.tool()
    async def get_analysis_type(
        name: Annotated[str, Field(description="The analysis type's name, e.g. 'PARETO_PRODUCT'.")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Summarizes one analysis type: its steps, parameters, outputs and interactions.

        Reads the deployed package and reports its shape — what each step
        publishes and which tokens its report template reads — without returning
        the XML, which runs to hundreds of kilobytes.

        Args:
            name: The analysis type to describe.
        """
        async with viya_session("get_analysis_type", ctx) as client:
            package = await _fetch_package(client, name)
            summary = caf.summarize_package(package)
            summary["hint"] = (
                "export_analysis_type returns the same package's input.xml and templates as text "
                "when you need to copy a working construct verbatim."
            )
            return summary

    @mcp.tool()
    async def export_analysis_type(
        name: Annotated[str, Field(description="The analysis type to export.")],
        ctx: Context,
        include_templates: Annotated[
            bool,
            Field(default=False, description="Include the full report templates. These are large."),
        ] = False,
        step_id: Annotated[
            str | None,
            Field(default=None, description="With include_templates, return only this step's template."),
        ] = None,
    ) -> dict[str, Any]:
        """Exports an analysis type's source: input.xml, and optionally its report templates.

        The fastest way to answer a format question is to read a type that
        already works. Templates are withheld by default because a single one
        can exceed 800KB; ask for one step's at a time.

        Args:
            name: The analysis type to export.
            include_templates: Return the Go/BIRD report templates too.
            step_id: Limit the returned template to this step.
        """
        async with viya_session("export_analysis_type", ctx) as client:
            package = await _fetch_package(client, name)
            result: dict[str, Any] = {
                "name": name,
                "folder": package["folder"],
                "input_xml": package["input_xml"],
                "template_files": sorted(f"{k}{caf.TEMPLATE_SUFFIX}" for k in package["templates"]),
            }
            if include_templates:
                templates = package["templates"]
                if step_id:
                    key = caf.template_filename(step_id)[: -len(caf.TEMPLATE_SUFFIX)]
                    templates = {k: v for k, v in templates.items() if k == key}
                    if not templates:
                        result["note"] = f"No template for step '{step_id}'. Available: {result['template_files']}"
                result["templates"] = templates
            else:
                result["sizes"] = {k: len(v) for k, v in package["templates"].items()}
                result["hint"] = "Pass include_templates=true with a step_id to read one template."
            return result

    @mcp.tool()
    def read_local_analysis_type_package(
        path: Annotated[str, Field(description="The absolute path to the local CAF analysis type .zip file.")],
        include_templates: Annotated[
            bool,
            Field(default=False, description="Include the full report templates. These are large."),
        ] = False,
        step_id: Annotated[
            str | None,
            Field(default=None, description="With include_templates, return only this step's template."),
        ] = None,
    ) -> dict[str, Any]:
        """Reads a local CAF analysis type .zip package from disk and parses it into a spec.

        This is used to import, inspect, and reverse-engineer analysis packages
        that exist on the local filesystem (e.g. distributed by an engineering team)
        rather than on the SAS Viya server.

        Args:
            path: Absolute path to the .zip file on the local filesystem.
            include_templates: Return the Go/BIRD report templates too.
            step_id: Return only this step's template.
        """
        file_path, path_err = check_local_file_access(path)
        if path_err is not None or file_path is None:
            if path_err and path_err.get("status") == "file_not_found":
                return {"status": "error", "message": f"File not found: {path}"}
            return path_err or {"status": "error", "message": f"File not found: {path}"}

        file_size = file_path.stat().st_size
        if file_size > MAX_UPLOAD_BYTES:
            return {
                "status": "file_too_large",
                "message": f"Package size ({file_size} bytes) exceeds MAX_UPLOAD_BYTES ({MAX_UPLOAD_BYTES} bytes).",
            }

        with open(file_path, "rb") as f:
            data = f.read()

        package = caf.read_package(data)
        all_templates = dict(package.get("templates", {}))
        result = caf.summarize_package(package)
        if include_templates:
            templates = all_templates
            if step_id:
                tmpl_name = caf.template_filename(step_id)[:-len(caf.TEMPLATE_SUFFIX)]
                templates = {k: v for k, v in all_templates.items() if k == tmpl_name}
                if not templates:
                    return {
                        "status": "error",
                        "message": (
                            f"Template for step '{step_id}' not found. "
                            f"Available: {sorted(all_templates.keys())}"
                        ),
                    }
            result["input_xml"] = package["input_xml"]
            result["templates"] = templates
        else:
            result["sizes"] = {k: len(v) for k, v in all_templates.items()}
            result["hint"] = "Pass include_templates=true with a step_id to read one template."
        return result

    @mcp.tool()
    async def list_analysis_type_lookups(
        ctx: Context,
        limit: Annotated[int, Field(default=100, ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        """Lists the shared platform lookups an analysis type's parameters can reference.

        A parameter can carry its own inline lookup, or reference one of these by
        id — which is what most shipped parameters do, since the platform already
        knows how to resolve domains, usage types and the like.

        Args:
            limit: Maximum number of lookups to return.
        """
        async with viya_session("list_analysis_type_lookups", ctx) as client:
            data = await get_json(LOOKUPS_PATH, client, params={"limit": limit}, accept=COLLECTION_ACCEPT)
            items = data.get("items", data if isinstance(data, list) else [])
            return {
                "count": len(items),
                "lookups": [
                    {
                        "id": i.get("id"),
                        "name": i.get("name"),
                        "type": i.get("type"),
                        "description": i.get("description"),
                    }
                    for i in items
                ],
            }

    @mcp.tool()
    async def get_analysis_type_steps(
        name: Annotated[str, Field(description="The analysis type's name.")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Lists an analysis type's steps as the service itself reports them.

        The service's own view of the steps, which is what the runtime uses to
        chain them — useful when a package's step order and the deployed order
        appear to disagree.

        Args:
            name: The analysis type whose steps to list.
        """
        async with viya_session("get_analysis_type_steps", ctx) as client:
            data = await get_json(MODEL_STEPS_PATH.format(name=name), client, accept=COLLECTION_ACCEPT)
            items = data.get("items", data if isinstance(data, list) else [])
            return {"name": name, "count": len(items), "steps": items}

    # --- authoring, offline --------------------------------------------------

    @mcp.tool()
    async def validate_analysis_type_spec(
        spec: Annotated[JsonDict, Field(description="The analysis type spec to check.")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Checks an analysis type spec for the mistakes that fail silently at runtime.

        Run this before create_analysis_type — it is the same check the create
        tool runs, exposed on its own so a spec can be fixed without a round trip.
        It catches unknown display controls and #ctx methods, lookups that
        interpolate a live value without RESOLVEONUI, self-retriggering cascades,
        form items pointing at parameters that do not exist, and above all report
        tokens with no producer, which render a blank page and raise nothing.

        Args:
            spec: The analysis type spec (see describe_caf_schema for its shape).
        """
        issues = caf.validate_spec(spec)
        errors = caf.blocking(issues)
        xml = caf.render_input_xml(spec)
        return {
            "valid": not errors,
            "errors": errors,
            "warnings": [i for i in issues if i.get("severity") == "warning"],
            "info": [i for i in issues if i.get("severity") == "info"],
            "input_xml_lines": len(xml.splitlines()),
            "steps": [
                {
                    "id": s.get("id"),
                    "template_file": caf.template_filename(str(s.get("id", ""))),
                    "publishes": sorted(
                        set().union(*caf.code_tokens(s.get("code", "")).values())  # type: ignore[arg-type]
                    ),
                    "template_tokens": sorted(
                        caf.template_tokens(s.get("vaoutput_template") or s.get("template") or "")
                    ),
                }
                for s in spec.get("steps", [])
            ],
        }

    @mcp.tool()
    async def build_output_contract(
        tables: Annotated[
            list[str],
            Field(description="Tables to publish, as lib.MEMBER — e.g. ['work.SAMPLE', 'casuser.SCORED']."),
        ],
        ctx: Context,
        output_variables: Annotated[
            list[str] | None,
            Field(default=None, description="Scalar macro variables to publish alongside them."),
        ] = None,
    ) -> dict[str, Any]:
        """Writes the SAS tail that publishes a step's outputs, and names the tokens it creates.

        This is the half of the name mapping that lives in SAS. Paste the result
        at the end of the step's code; the tokens it reports are exactly what the
        step's report template may read as `{{.TOKEN}}`.

        Args:
            tables: The tables to promote, qualified as lib.MEMBER.
            output_variables: Macro variable names to publish as scalar outputs.
        """
        code = caf.output_contract(tables, output_variables or [])
        tokens = [t.strip().rsplit(".", 1)[-1].upper() for t in tables]
        return {
            "sas_code": code + "%afi_caf_postprocess;",
            "tokens": tokens + [v.upper() for v in (output_variables or [])],
            "promoted_as": [f"<ANALYSIS_TYPE>_{t}_<SHORT_ID> in QASANLOUT" for t in tokens],
            "note": (
                "The token is the BARE MEMBER NAME, uppercase — the libref says where the table is "
                "read from, not what it is called downstream. Reference each token in the report "
                "template on both CasResource/@table and the enclosing DataSource/@label."
            ),
        }

    @mcp.tool()
    async def templatize_va_report(
        report_id: Annotated[str, Field(description="Id of a Visual Analytics report that already works.")],
        table_tokens: Annotated[
            JsonDict,
            Field(description='Runtime table name to token, e.g. {"DEMO_SAMPLE_9F2A1B": "SAMPLE"}.'),
        ],
        ctx: Context,
        column_tokens: Annotated[
            JsonDict | None,
            Field(default=None, description="Column name to token, when the run's columns vary."),
        ] = None,
    ) -> dict[str, Any]:
        """Converts a working VA report into a step's output template.

        The reliable way to build the output layer: design the report in Visual
        Analytics against a real run's output tables, then run it through here to
        swap those live table names for `{{.TOKEN}}` slots. Both attributes that
        carry a table name are rewritten — CasResource/@table and the enclosing
        DataSource/@label — which is the step most often missed when doing it by
        hand. Writing BIRD XML from scratch instead is how reports end up blank.

        Args:
            report_id: The report to read back as BIRD XML.
            table_tokens: Map each runtime CAS table name to the token to put in its place.
            column_tokens: Map column names to tokens, if the columns vary per run.
        """
        async with viya_session("templatize_va_report", ctx) as client:
            resp = await client.get(
                f"{VIYA_ENDPOINT}{REPORT_CONTENT_PATH.format(report_id=report_id)}",
                headers={"Accept": REPORT_CONTENT_XML_ACCEPT},
            )
            raise_for_viya_status(resp)
            template, report = caf.tokenize_report_xml(resp.text, table_tokens, column_tokens)
            return {
                "template": template,
                "chars": len(template),
                **report,
                "next": (
                    "Put this in the step's `vaoutput_template`, and make the step's SAS code "
                    "publish every token listed — build_output_contract writes that tail. "
                    "validate_analysis_type_spec then confirms the two sides agree."
                ),
            }

    # --- writing to the deployment -------------------------------------------

    @mcp.tool()
    async def create_analysis_type(
        spec: Annotated[
            JsonDict,
            Field(
                description="The analysis type spec: name, display_name, type, key_group and a "
                "steps list. Call describe_caf_schema() first for the shape."
            ),
        ],
        ctx: Context,
        skip_validation: Annotated[
            bool,
            Field(default=False, description="Upload even if validation reports errors."),
        ] = False,
    ) -> dict[str, Any]:
        """Creates a new AIoT analysis type from a spec, packaged and uploaded.

        Renders input.xml and a report template per step, zips them under a
        folder named after the type, and POSTs the result. Validation runs first
        and blocks the upload on errors, because most of what is wrong with a CAF
        package is invisible until a user runs it.

        A step given no `vaoutput_template` gets the minimal legal report, which
        is the right default for a step that computes without visualizing.

        Args:
            spec: The analysis type to create.
            skip_validation: Upload despite validation errors. Rarely the right call.
        """
        issues = caf.validate_spec(spec)
        errors = caf.blocking(issues)
        if errors and not skip_validation:
            return {
                "status": "validation_failed",
                "errors": errors,
                "warnings": [i for i in issues if i.get("severity") == "warning"],
                "message": "Nothing was uploaded. Fix these, or pass skip_validation=true.",
            }

        data, manifest = caf.build_package(spec)
        name = spec.get("name", "")
        async with viya_session("create_analysis_type", ctx) as client:
            result = await caf.upload_package(client, MODELS_PATH, data, f"{name}.zip")
        return {
            **result,
            "name": name,
            "package": manifest,
            "bytes": len(data),
            "warnings": [i for i in issues if i.get("severity") == "warning"],
            "next": (
                "New types are inactive until set_analysis_type_state(name, 'active') — which "
                "needs an administrator."
                if result.get("status") == "ok"
                else None
            ),
        }

    @mcp.tool()
    async def update_analysis_type(
        name: Annotated[str, Field(description="The existing analysis type to replace.")],
        spec: Annotated[JsonDict, Field(description="The full replacement spec.")],
        ctx: Context,
        skip_validation: Annotated[bool, Field(default=False)] = False,
    ) -> dict[str, Any]:
        """Replaces an existing analysis type with a new package.

        This is a whole-package replacement, not a merge: the spec you pass
        becomes the type. Export the current one first if you mean to change part
        of it. Analyses already created from this type keep running against the
        new definition, so a change to a step's outputs can break their reports.

        Args:
            name: The analysis type to replace.
            spec: The complete replacement spec.
            skip_validation: Upload despite validation errors.
        """
        issues = caf.validate_spec(spec)
        errors = caf.blocking(issues)
        if errors and not skip_validation:
            return {
                "status": "validation_failed",
                "errors": errors,
                "message": "Nothing was uploaded. Fix these, or pass skip_validation=true.",
            }
        if spec.get("name") and spec["name"] != name:
            return {
                "status": "name_mismatch",
                "message": (
                    f"spec.name is '{spec['name']}' but the target is '{name}'. The package folder "
                    "is named from spec.name and the service keys on the path, so these must agree."
                ),
            }

        data, manifest = caf.build_package(spec)
        safe_name = url_path_segment(name, "name")
        async with viya_session("update_analysis_type", ctx) as client:
            result = await caf.upload_package(
                client, MODEL_PATH.format(name=safe_name), data, f"{name}.zip", method="PUT"
            )
        return {**result, "name": name, "package": manifest, "bytes": len(data)}

    @mcp.tool()
    async def set_analysis_type_state(
        name: Annotated[str, Field(description="The analysis type to activate or deactivate.")],
        state: Annotated[str, Field(description="'active' or 'inactive'.")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Activates or deactivates an analysis type.

        An inactive type is hidden from users without being deleted, which is how
        a type is withdrawn without breaking the analyses already created from
        it. Requires an administrator.

        Args:
            name: The analysis type to change.
            state: 'active' or 'inactive'.
        """
        if state not in ("active", "inactive"):
            return {"status": "invalid_state", "message": "state must be 'active' or 'inactive'."}
        safe_name = url_path_segment(name, "name")
        async with viya_session("set_analysis_type_state", ctx) as client:
            resp = await client.patch(
                f"{VIYA_ENDPOINT}{MODEL_PATH.format(name=safe_name)}",
                params={"state": state},
                headers={"Accept": MODEL_ACCEPT},
            )
            raise_for_viya_status(resp)
            return {"status": "ok", "name": name, "state": state, "http_status": resp.status_code}

    @mcp.tool()
    async def delete_analysis_type(
        name: Annotated[str, Field(description="The analysis type to delete.")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Deletes an analysis type.

        Removes the type itself. Analyses users already created from it depend on
        this definition — deactivating with set_analysis_type_state is the
        reversible way to withdraw a type.

        Args:
            name: The analysis type to delete.
        """
        safe_name = url_path_segment(name, "name")
        async with viya_session("delete_analysis_type", ctx) as client:
            await delete_resource(MODEL_PATH.format(name=safe_name), client)
            return {"status": "deleted", "name": name}

    @mcp.tool()
    async def deploy_local_analysis_type_package(
        path: Annotated[
            str,
            Field(description="Absolute path to a local CAF .zip file or CAF directory containing spec.json."),
        ],
        ctx: Context,
        name: Annotated[
            str | None,
            Field(default=None, description="Target analysis type name; defaults to spec.name."),
        ] = None,
        mode: Annotated[
            Literal["auto", "create", "update"],
            Field(
                default="auto",
                description="'auto' probes GET /iotAnalysisModels/models/{name} (PUT if 200, POST if 404); "
                "'create' forces POST; 'update' forces PUT.",
            ),
        ] = "auto",
        activate: Annotated[
            bool,
            Field(default=False, description="If true, PATCH ?state=active immediately after upload."),
        ] = False,
        skip_validation: Annotated[
            bool,
            Field(default=False, description="Upload even if validation reports errors."),
        ] = False,
    ) -> dict[str, Any]:
        """Validates and deploys a local CAF .zip package or CAF source folder directly from disk.

        Accepts either a built ``.zip`` archive or a canonical CAF source directory
        (``spec.json`` + ``steps/*.sas`` + ``output/*_vaoutput.template``), runs
        ``validate_spec()`` (including BIRD XML entity and simulated-parse checks),
        and uploads via ``POST`` (create) or ``PUT`` with ``If-Match`` (update).

        Args:
            path: Absolute path to a ``.zip`` file or CAF source directory.
            name: Optional target analysis type name (must agree with ``spec.name`` if given).
            mode: Deployment mode — ``"auto"`` (default), ``"create"``, or ``"update"``.
            activate: Activate the model via ``PATCH ?state=active`` after upload.
            skip_validation: Upload despite blocking validation errors.
        """
        file_path, path_err = check_local_file_access(path, allow_dir=True)
        if path_err is not None or file_path is None:
            return path_err or {"status": "error", "message": f"Path not found: {path}"}

        if file_path.is_dir():
            try:
                spec = caf.hydrate_local_caf_folder(file_path)
            except (FileNotFoundError, ValueError) as exc:
                return {"status": "error", "message": str(exc)}
            data, manifest = caf.build_package(spec)
            if len(data) > MAX_UPLOAD_BYTES:
                return {
                    "status": "file_too_large",
                    "message": (
                        f"Built package size ({len(data)} bytes) exceeds MAX_UPLOAD_BYTES "
                        f"({MAX_UPLOAD_BYTES} bytes)."
                    ),
                }
        else:
            file_size = file_path.stat().st_size
            if file_size > MAX_UPLOAD_BYTES:
                return {
                    "status": "file_too_large",
                    "message": (
                        f"Package size ({file_size} bytes) exceeds MAX_UPLOAD_BYTES ({MAX_UPLOAD_BYTES} bytes)."
                    ),
                }
            data = file_path.read_bytes()
            try:
                package = caf.read_package(data)
            except ValueError as exc:
                return {"status": "error", "message": str(exc)}
            spec = package["spec"]
            for step in spec.get("steps", []):
                tmpl_key = caf.template_filename(str(step.get("id", "")))[: -len(caf.TEMPLATE_SUFFIX)]
                if tmpl_key in package["templates"]:
                    step["vaoutput_template"] = package["templates"][tmpl_key]
            manifest = {
                "folder": package["folder"],
                "templates": {k: f"{len(v)} chars" for k, v in package["templates"].items()},
            }

        spec_name = str(spec.get("name", ""))
        if name and spec_name and name != spec_name:
            return {
                "status": "name_mismatch",
                "message": (
                    f"spec.name is '{spec_name}' but target name is '{name}'. "
                    "The package folder and service path must agree."
                ),
            }
        target_name = name or spec_name

        issues = caf.validate_spec(spec)
        errors = caf.blocking(issues)
        warnings = [i for i in issues if i.get("severity") == "warning"]
        if errors and not skip_validation:
            return {
                "status": "validation_failed",
                "name": target_name,
                "errors": errors,
                "warnings": warnings,
                "message": "Nothing was uploaded. Fix these, or pass skip_validation=true.",
            }

        safe_target_name = url_path_segment(target_name, "name") if target_name else ""
        async with viya_session("deploy_local_analysis_type_package", ctx) as client:
            if mode == "create":
                method, url, mode_used = "POST", MODELS_PATH, "create"
            elif mode == "update":
                method, url, mode_used = "PUT", MODEL_PATH.format(name=safe_target_name), "update"
            else:
                probe = await client.get(
                    f"{VIYA_ENDPOINT}{MODEL_PATH.format(name=safe_target_name)}",
                    headers={"Accept": MODEL_ACCEPT},
                )
                if probe.status_code == 200:
                    method, url, mode_used = "PUT", MODEL_PATH.format(name=safe_target_name), "update"
                elif probe.status_code == 404:
                    method, url, mode_used = "POST", MODELS_PATH, "create"
                else:
                    raise_for_viya_status(probe)
                    method, url, mode_used = "POST", MODELS_PATH, "create"

            result = await caf.upload_package(client, url, data, f"{target_name}.zip", method=method)
            if result.get("status") != "ok":
                return {
                    **result,
                    "name": target_name,
                    "mode_used": mode_used,
                    "warnings": warnings,
                    "bytes": len(data),
                }

            activated = False
            if activate:
                patch_resp = await client.patch(
                    f"{VIYA_ENDPOINT}{MODEL_PATH.format(name=safe_target_name)}",
                    params={"state": "active"},
                    headers={"Accept": MODEL_ACCEPT},
                )
                raise_for_viya_status(patch_resp)
                activated = True

        body = result.get("response")
        modified_ts = body.get("modifiedTimeStamp") if isinstance(body, dict) else None
        return {
            "status": "ok",
            "name": target_name,
            "mode_used": mode_used,
            "http_status": result.get("http_status"),
            "encoding": result.get("encoding"),
            "etag": result.get("etag"),
            "modified_timestamp": modified_ts,
            "activated": activated,
            "package": manifest,
            "warnings": warnings,
            "bytes": len(data),
        }

    @mcp.tool()
    async def inspect_iot_step_output(
        analysis_id: Annotated[str, Field(description="AIoT analysis instance ID.")],
        step_id: Annotated[str, Field(description="Step ID whose live VA output to inspect.")],
        ctx: Context,
        check_cas_schema: Annotated[
            bool,
            Field(
                default=True,
                description="Verify each <CasResource> table exists in CAS and contains every referenced xref column.",
            ),
        ] = True,
    ) -> dict[str, Any]:
        """Inspects an AIoT step's live ``POST .../outputs`` BIRD XML without mutating Viya.

        Calls the exact browser endpoint (``POST /iotAnalysis/analyses/{analysis_id}/steps/{step_id}/outputs``),
        validates that the rendered ``outputValue`` parses as XML (catching AIoT entity-unescaping
        corruption), scans for unresolved ``{{...}}`` tokens, ``<no value>``, and empty ``table=""`` slots,
        and optionally checks each referenced CAS table and ``xref`` column via ``/casManagement``.

        Args:
            analysis_id: AIoT analysis instance ID.
            step_id: Step ID to inspect.
            check_cas_schema: When true (default), verify CAS tables, row counts, and referenced columns.
        """
        safe_analysis_id = url_path_segment(analysis_id, "analysis_id")
        safe_step_id = url_path_segment(step_id, "step_id")
        async with viya_session("inspect_iot_step_output", ctx) as client:
            resp = await client.post(
                f"{VIYA_ENDPOINT}/iotAnalysis/analyses/{safe_analysis_id}/steps/{safe_step_id}/outputs",
                json={},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
            raise_for_viya_status(resp)
            payload = resp.json()
            xml_text = str(payload.get("outputValue") or "")
            inspection = caf.inspect_live_output_xml(xml_text)

            cas_checks: list[dict[str, Any]] = []
            cas_schema_ok: bool | None = None
            if check_cas_schema and inspection["xml_valid"]:
                for ds in inspection["data_sources"]:
                    server = ds.get("server") or "cas-shared-default"
                    library = ds.get("library") or ""
                    table = ds.get("table") or ""
                    if not library or not table:
                        cas_checks.append(
                            {
                                "data_source": ds["name"],
                                "server": server,
                                "library": library,
                                "table": table,
                                "exists": False,
                                "row_count": 0,
                                "missing_columns": list(ds["columns"]),
                            }
                        )
                        continue
                    safe_server = url_path_segment(server, "server")
                    safe_library = url_path_segment(library, "library")
                    safe_table = url_path_segment(table, "table")
                    tbl_resp = await client.get(
                        f"{VIYA_ENDPOINT}/casManagement/servers/{safe_server}/caslibs/{safe_library}/tables/{safe_table}",
                        headers={"Accept": "application/json"},
                    )
                    if tbl_resp.status_code == 404:
                        cas_checks.append(
                            {
                                "data_source": ds["name"],
                                "server": server,
                                "library": library,
                                "table": table,
                                "exists": False,
                                "row_count": 0,
                                "missing_columns": list(ds["columns"]),
                            }
                        )
                        continue
                    raise_for_viya_status(tbl_resp)
                    tbl_data = tbl_resp.json()
                    row_count = tbl_data.get("rowCount", tbl_data.get("rows", 0))
                    cols_resp = await client.get(
                        f"{VIYA_ENDPOINT}/casManagement/servers/{safe_server}/caslibs/{safe_library}/tables/{safe_table}/columns",
                        params={"limit": 500},
                        headers={"Accept": "application/json"},
                    )
                    raise_for_viya_status(cols_resp)
                    cols_items = cols_resp.json().get("items", [])
                    available_cols = {str(c.get("name", "")).upper() for c in cols_items}
                    missing = [c for c in ds["columns"] if c.upper() not in available_cols]
                    cas_checks.append(
                        {
                            "data_source": ds["name"],
                            "server": server,
                            "library": library,
                            "table": table,
                            "exists": True,
                            "row_count": row_count,
                            "column_count": len(available_cols),
                            "missing_columns": missing,
                        }
                    )
                cas_schema_ok = all(c["exists"] and not c["missing_columns"] for c in cas_checks)

        healthy = (
            inspection["xml_valid"]
            and not inspection["unresolved_tokens"]
            and inspection["no_value_count"] == 0
            and inspection["empty_table_attrs"] == 0
            and cas_schema_ok is not False
        )
        return {
            "status": "ok" if healthy else "issues_found",
            "analysis_id": analysis_id,
            "step_id": step_id,
            **inspection,
            "cas_checks": cas_checks,
            "cas_schema_ok": cas_schema_ok,
        }

    @mcp.tool()
    async def verify_iot_step_rendering(
        analysis_id: Annotated[str, Field(description="AIoT analysis instance ID.")],
        step_id: Annotated[str, Field(description="Step ID whose live VA output to render-test.")],
        ctx: Context,
        parent_folder_uri: Annotated[
            str | None,
            Field(
                default=None,
                description="Target folder URI for the transient VA report; defaults to caller's @myFolder.",
            ),
        ] = None,
        size: Annotated[
            str,
            Field(default="1400x900", description="Render size passed to /reportImages/jobs."),
        ] = "1400x900",
    ) -> dict[str, Any]:
        """End-to-end live Visual Analytics rendering test for an AIoT step's output.

        Fetches the live ``outputValue`` via ``POST .../outputs``, fails fast if the XML
        is malformed, creates a transient VA report in *parent_folder_uri* (or ``@myFolder``),
        uploads the raw XML, renders every ``<Section>`` via ``/reportImages/jobs`` to scan for
        VA error banners, and always deletes the temporary report in a ``finally`` block.

        Args:
            analysis_id: AIoT analysis instance ID.
            step_id: Step ID to render-test.
            parent_folder_uri: Optional folder URI for the transient report.
            size: Image render size (default ``"1400x900"``).
        """
        safe_analysis_id = url_path_segment(analysis_id, "analysis_id")
        safe_step_id = url_path_segment(step_id, "step_id")
        async with viya_session("verify_iot_step_rendering", ctx) as client:
            out_resp = await client.post(
                f"{VIYA_ENDPOINT}/iotAnalysis/analyses/{safe_analysis_id}/steps/{safe_step_id}/outputs",
                json={},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
            raise_for_viya_status(out_resp)
            xml_text = str(out_resp.json().get("outputValue") or "")
            inspection = caf.inspect_live_output_xml(xml_text)
            if not inspection["xml_valid"]:
                return {
                    "status": "xml_invalid",
                    "analysis_id": analysis_id,
                    "step_id": step_id,
                    "xml_error": inspection["xml_error"],
                    "line": inspection.get("line"),
                    "column": inspection.get("column"),
                    "snippet": inspection.get("snippet"),
                }

            folder_uri = parent_folder_uri
            if not folder_uri:
                folder_resp = await client.get(
                    f"{VIYA_ENDPOINT}/folders/folders/@myFolder",
                    headers={"Accept": "application/json"},
                )
                raise_for_viya_status(folder_resp)
                folder_uri = f"/folders/folders/{folder_resp.json()['id']}"

            create_resp = await client.post(
                f"{VIYA_ENDPOINT}/reports/reports",
                params={"parentFolderUri": folder_uri},
                json={
                    "name": f"_tmp_caf_verify_{step_id}_{uuid.uuid4().hex[:8]}",
                    "description": "Transient CAF step render verification report",
                },
                headers={
                    "Content-Type": "application/vnd.sas.report+json",
                    "Accept": "application/vnd.sas.report+json, application/json",
                },
            )
            raise_for_viya_status(create_resp)
            temp_report_id = create_resp.json()["id"]
            etag = create_resp.headers.get("etag")
            temp_deleted = False

            try:
                if not etag:
                    meta_resp = await client.get(
                        f"{VIYA_ENDPOINT}/reports/reports/{temp_report_id}",
                        headers={"Accept": "application/vnd.sas.report+json, application/json"},
                    )
                    raise_for_viya_status(meta_resp)
                    etag = meta_resp.headers.get("etag") or "*"

                put_resp = await client.put(
                    f"{VIYA_ENDPOINT}/reports/reports/{temp_report_id}/content",
                    content=xml_text.encode("utf-8"),
                    headers={
                        "Content-Type": REPORT_CONTENT_XML_ACCEPT,
                        "Accept": REPORT_CONTENT_XML_ACCEPT,
                        "If-Match": etag,
                    },
                )
                raise_for_viya_status(put_resp)
                render_result = await report_export_helpers.verify_report_rendering_helper(
                    temp_report_id, client, sections="all", size=size
                )
            finally:
                try:
                    del_resp = await client.delete(f"{VIYA_ENDPOINT}/reports/reports/{temp_report_id}")
                    temp_deleted = del_resp.status_code < 400
                except Exception:
                    logger.warning("Failed to delete temporary CAF verification report %s", temp_report_id)

        return {
            **render_result,
            "analysis_id": analysis_id,
            "step_id": step_id,
            "put_http_status": put_resp.status_code,
            "temp_report_deleted": temp_deleted,
        }
