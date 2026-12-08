---
name: sas-va
description: >-
  Domain playbook for authoring, hardening, inspecting, and verifying SAS Visual Analytics (VA) reports and BIRD XML templates on SAS Viya via the sas-viya-mcp server. Use when building standalone VA dashboards via Tier 3 APIs (describe_report_objects, create_report, apply_report_operations, get_report_outline, export_report, verify_report_rendering, get_report_xml, put_report_xml), engineering or debugging AIoT CAF BIRD XML output templates (*_vaoutput.template, templatize_va_report, inspect_iot_step_output, verify_iot_step_rendering), wiring dynamic Prompt and Interaction filters (bar chart selection to scatter plot X-axis with TOP_GLOBAL_VAR default), fixing AIoT Go backend XML entity-unescaping bugs (&amp;/&lt;/&gt;/&quot; -> errorCode 10759 / "Insufficient information to fulfill the request."), enforcing Rule 11 high-frequency rendering guardrails (<250k cells, continuous SeriesPlot, clean SASReportState), or scanning multi-section SVG renders via /reportImages/jobs.
metadata:
  version: "1.1.0"
  source: >-
    SAS Viya 2026.08 Visual Analytics BIRD 4.42.0 schema, Tier 3 Report & Export MCP tools (reports.py, report_export_helpers.py), Tier 15 CAF Output Layer inspection/rendering tools (caf.py), live /reportImages/jobs SVG QA diagnostics, and Qatar Cool multi-page VA & CAF deployment lessons.
  mcp_server: sas-viya-mcp
---

# SAS Visual Analytics — Report Authoring, BIRD XML Hardening & Render QA (`sas-va`)

Authoritative playbook for building standalone SAS Visual Analytics reports and hardening tokenized BIRD XML templates (`*_vaoutput.template`) for SAS Analytics for IoT (AIoT), with mandatory live multi-section rendering verification.

Start by reading [`mcp_execution_rules.md`](mcp_execution_rules.md) — Visual Analytics defects frequently save with `HTTP 200` and fail silently in the viewer (`"Insufficient information to fulfill the request."`, blank charts, or truncated `250,000`-cell queries).

---

## Choosing Your Authoring Path

| Scenario | Recommended Path | MCP Tools (`sas-viya-mcp`) |
| :--- | :--- | :--- |
| **Standalone VA Dashboard** (e.g., Fleet Command Center, executive KPI report) | **API-Based VA Authoring** (Tier 3) | `describe_report_objects`, `create_report`, `apply_report_operations`, `get_report_outline`, `export_report`, `verify_report_rendering` |
| **Fine-Grained BIRD XML Inspection / Patching** (Prompts, `<Interaction>`, `<CasResource>`, `<SASReportState>`) | **Direct BIRD XML Tooling** (Tier 3) | `get_report_xml`, `put_report_xml`, `verify_report_rendering` |
| **AIoT CAF Step Output Template** (`output/<STEP_ID>_vaoutput.template`) | **CAF BIRD XML Template Pipeline** (Tier 15) | `templatize_va_report`, `validate_analysis_type_spec`, `inspect_iot_step_output`, `verify_iot_step_rendering` |

---

## Non-Negotiable Visual Analytics Rules (Summary)

1. **Never Use `&amp;`, `&lt;`, `&gt;`, or `&quot;` in CAF `*_vaoutput.template` Labels, Titles, or Attributes:** AIoT's Go backend entity-decodes `outputValue` on `POST .../outputs`, turning `label="Alert Triage &amp; Diagnosis"` into raw `label="Alert Triage & Diagnosis"`. That breaks XML parsing (`HTTP 400 errorCode 10759`) and causes VA to display `"Insufficient information to fulfill the request."` with zero `/reportData/` requests! Use plain words (`and`, `lt`, `gt`) — only `&apos;` inside `<Expression>` unescapes safely.
2. **Never Trust Local `.template` Alone — Always Validate Live `POST .../outputs`:** Always run `inspect_iot_step_output(analysis_id, step_id, check_cas_schema=True)` to verify the live hydrated XML parses cleanly, has zero unresolved `{{.` or `<no value>` tokens, and matches live CAS tables/columns (`row_count > 0`).
3. **Verify Every Section via `/reportImages/jobs`:** Never declare a standalone report or CAF template working until `verify_report_rendering(report_id, sections="all")` or `verify_iot_step_rendering(analysis_id, step_id)` renders **every section (`0..N-1`)** with `0` VA error banners (`Insufficient information`, `Cannot display`, `Unable to`, `No data`, `Error`).
4. **Reset `<SASReportState><View/></SASReportState>`:** Strip saved interactive `<PromptState>` asset codes and epoch slider bounds so templates never lock new analyses to stale assets (`errorCode 15404` or missing columns).
5. **Dual-Attribute Table Binding:** Always tokenize **both** `DataSource/@label` and `CasResource/@table` (`{{.TOKEN}}`) via `templatize_va_report`.
6. **Respect Rule 11 High-Frequency Rendering Limits:** Omit `autoInteractionMode="oneWayFilter"` on `graphType="custom"` objects (wire explicit `<Interaction type="filter">` + `required="true"` `<Prompt>` defaults), stay under the `250,000`-cell `sas-report-data` ceiling (`maxRows="250000" maxRowsBehavior="truncate"`, `detail="false"`), use continuous `<SeriesPlot connectOrder="xaxis">` + `<TimeOpts>` instead of discrete `<LineChart>`, and drive dense time-series tabs from a 1-row/timestamp table rather than $p\times$ transposed rows.
7. **CAF Enlarge / Reduce (`⤢`/`⤡`) 4-Part / 6-Point Recipe (`va_enlarge_controls_missing`):** Reports from `create_report` + `templatize_va_report` omit interactive maximize/restore chrome. Always include `<Property key="loadedFromXML">true</Property>`, `<BaseStylesheetResource theme="{{.REPORT_THEME}}"/>`, `#veXX .ReportElementContainer { padding: 7px; }` for every primary `<Graph>`/`<Table>`, `<Title auto="false">` + `<Property key="isAutoLabel">false</Property>` + clean `label="..."`, plain `<Header>` (no `location="top"`), and child-matched `<Weights>`.
8. **Inverted `<ResponsiveLayout>` Orientation Semantics:** In SAS VA BIRD XML, `orientation="vertical"` lays out children **side-by-side in horizontal columns**, whereas `orientation="horizontal"` stacks children **vertically in rows** (inverted from CSS Flexbox).
9. **Cross-Datasource `<DataSourceMappings>` & Hidden `<Table>` Filter Columns (`va_cross_ds_mapping_missing`, `va_table_filter_col_missing`):** Every cross-datasource `<Interaction>` (`dsA -> dsB`) requires a matching `<InternalDataSourceMapping source="dsA" target="dsB"/>`, and every `<Interaction type="filter">` target business item on a `<Table>` (`variable="biX ..."`) must appear in **both** the table's `<Axis type="column">` and `<Columns>/<Column variable="..."/>` (`isVisible="false"` when hidden).

---

## Topic References (Load on Demand)

- [`mcp_execution_rules.md`](mcp_execution_rules.md): Non-negotiable VA authoring, BIRD XML hardening (Rule 11, Rule 14, Rule 16 Enlarge/Reduce, `<ResponsiveLayout>`, cross-DS & table filter invariants), and multi-section live render QA workflow.
- [`references/bird_xml_hardening.md`](references/bird_xml_hardening.md): Deep dive on the AIoT `&amp;` entity-unescaping trap, dynamic `Prompt` + `Interaction` wiring (bar chart → scatter plot X-axis + `{{.TOP_GLOBAL_VAR}}` default), Rule 11 high-frequency rendering guardrails, CAF Enlarge/Reduce (`⤢`/`⤡`) 4-part / 6-point recipe, `<ResponsiveLayout>` orientation warning, and cross-datasource / table-filter rules.
- [`references/troubleshooting.md`](references/troubleshooting.md): Symptom → Root Cause → Exact Fix matrix for `"Insufficient information to fulfill the request."` (`10759` vs `15404`), blank Page 1 on API-created reports, missing `⤢`/`⤡` Enlarge/Reduce controls (`va_enlarge_controls_missing`), inverted `<ResponsiveLayout>` layouts, broken cross-datasource or `<Table>` filter interactions (`va_cross_ds_mapping_missing`, `va_table_filter_col_missing`), `404` on text-object exports, and empty visuals.
