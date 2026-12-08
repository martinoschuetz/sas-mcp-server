# SAS Visual Analytics — Authoring, BIRD XML Hardening & Live QA Rules

Authoritative execution rules for creating standalone SAS Visual Analytics reports and hardening AIoT CAF BIRD XML templates (`*_vaoutput.template`) via `sas-viya-mcp`.

Evidence tags:
- **[VERIFIED]**: Confirmed on live SAS Viya 2026.08 `/reports`, `/reportImages/jobs`, `/reportData`, and `/iotAnalysis/.../outputs`.
- **[DOC]**: Derived from SAS Visual Analytics BIRD 4.42.0 XSD and REST API documentation.

---

## 0. Critical Rules (Read First)

1. **Never Trust a Local `.template` File Alone:** A CAF `*_vaoutput.template` can pass local `xml.etree.ElementTree.fromstring()` cleanly and still crash in the browser because AIoT's Go backend **entity-decodes** XML entities (`&amp;` → `&`, `&lt;` → `<`, `&gt;` → `>`, `&quot;` → `"`) during `POST .../outputs`! Always validate both statically (`validate_analysis_type_spec`) **and** live (`inspect_iot_step_output` + `verify_iot_step_rendering`). **[VERIFIED]**
2. **Always Render Every Section (`0..N-1`) via `/reportImages/jobs`:** Visual Analytics lazily evaluates pages. Page 1 passing does not prove Page 2, Page 3, or Page 4 renders cleanly (e.g., Tab 4 `<Table>` BI ID errors or broken `<InternalDataSourceMapping>` only fail when that tab is rendered). Always run `verify_report_rendering(report_id, sections="all")` or `verify_iot_step_rendering(analysis_id, step_id)`. **[VERIFIED]**
3. **Never Hand-Write BIRD XML From Scratch:** Start from `create_report` + `apply_report_operations` (inspecting valid schemas via `describe_report_objects` first) OR export a proven CAF template (`export_analysis_type`), then refine and tokenize via `templatize_va_report` / `get_report_xml` / `put_report_xml`. **[VERIFIED]**
4. **Always Verify CAS Table Promotion & Non-Empty Row Counts First:** VA reads global-scope promoted tables in CAS. Before debugging BIRD XML, confirm the underlying CAS tables exist in `QASAnlOut` (or target caslib) with `row_count > 0` and exact column names (`get_castable_info` / `get_castable_columns`). **[VERIFIED]**
5. **Respect `<ResponsiveLayout>` Orientation Semantics & CAF Enlarge/Reduce Chrome:** In BIRD XML, `<ResponsiveLayout orientation="vertical">` places children **side-by-side (columns)** and `orientation="horizontal"` stacks children **vertically (rows)** — the opposite of CSS Flexbox. On CAF templates, always apply the 4-Part / 6-Point Enlarge/Reduce (`⤢`/`⤡`) recipe (`va_enlarge_controls_missing`) and verify cross-datasource `<InternalDataSourceMapping>` (`va_cross_ds_mapping_missing`) and `<Table>` filter target columns (`va_table_filter_col_missing`). **[VERIFIED]**

---

## 1. API-Based VA Report Authoring Workflow (Standalone Dashboards)

Use Tier 3 tools for standalone reports (e.g., Fleet Command Centers, executive summaries): **[VERIFIED]**

1. **Inspect Supported Object Specs:** Call `describe_report_objects` to confirm exact visual types, roles, and operation syntax before calling `apply_report_operations`.
2. **Create & Populate Incrementally:**
   - Call `create_report` with target `parent_folder_uri` and CAS data source(s).
   - **Page 1 Cleanliness Guardrail:** `create_report` initializes a default blank Page 1 (`vi6`). Either populate Page 1 directly or delete the unused starter section before adding custom pages so users never land on a blank Page 1!
   - Apply structured layouts, prompts, filters, and visuals via `apply_report_operations`.
3. **Inspect Structure & Fine-Tune XML When Needed:**
   - Call `get_report_outline(report_id)` to verify sections, visual names, and bindings.
   - When BIRD features beyond high-level operations are needed (e.g., custom `Prompt` dynamic defaults, explicit cross-table `<Interaction>` rules, `<TimeOpts>`, `<SASReportState>` cleanup), fetch raw BIRD XML with `get_report_xml(report_id)`, edit carefully, and upload with `put_report_xml(report_id, xml_content)` (automatically validates `ET.fromstring` and sends `If-Match: <ETag>`).
4. **Render-Verify Every Section:**
   - Run `verify_report_rendering(report_id, sections="all")` (`layoutType="entireSection"`, `selectionType="perSection"` via `/reportImages/jobs`).
   - Confirm `status == "pass"` and `0` error hits across all sections.
   - Note: Export **sections** (`entireSection`), not individual static `<Text>` objects (VA `/reportImages/jobs` can return `404` on standalone text-only visual exports).

---

## 2. CAF BIRD XML Output Template Workflow (`*_vaoutput.template`)

Use Tier 15 + Tier 3 tools together for AIoT CAF step outputs: **[VERIFIED]**

1. **Build Prototype or Clone Verified Template:**
   - Run the SAS step once so live output tables exist in `QASAnlOut`, build/verify the report, and call `templatize_va_report(report_id, table_tokens=...)` to tokenize **both** `DataSource/@label` and `CasResource/@table`.
2. **Enforce Entity, Rule 11, Enlarge/Reduce & Interaction Hardening Before Packaging:**
   - Strip **all** `&amp;`, `&lt;`, `&gt;`, `&quot;` from labels, titles, descriptions, and attributes (replace with `and`, `lt`, `gt`, plain text). Keep `&apos;` strictly inside `<Expression>` string literals.
   - Reset `<SASReportState><View/></SASReportState>`.
   - Wire explicit `<Interaction type="filter">` rules + `required="true"` `<Prompt>` defaults (`{{.DEFAULT_ASSET_DESC}}`, `{{.TOP_GLOBAL_VAR}}`) instead of `autoInteractionMode="oneWayFilter"` on `graphType="custom"`.
   - Confirm `maxRows="250000" maxRowsBehavior="truncate"`, `detail="false"` on long transposed tables, and continuous `<SeriesPlot connectOrder="xaxis">` + `<TimeOpts>`.
   - Apply the **4-Part / 6-Point Enlarge / Reduce (`⤢`/`⤡`) recipe** (`<Property key="loadedFromXML">true</Property>`, `<BaseStylesheetResource theme="{{.REPORT_THEME}}"/>`, `#veXX .ReportElementContainer { padding: 7px; }` CSS for every primary `<Graph>`/`<Table>`, `<Title auto="false">` + `isAutoLabel=false` + clean `label`, plain `<Header>`, child-matched `<Weights>`).
   - Ensure every cross-datasource `<Interaction>` declares `<InternalDataSourceMapping source="dsA" target="dsB"/>`, and every `<Table>` filter target BI (`variable="biX ..."`) appears in both `<Axis type="column">` and `<Columns>`.
   - → See [`references/bird_xml_hardening.md`](references/bird_xml_hardening.md).
3. **Static Gate (`0` Blocking Errors):**
   - Run `validate_analysis_type_spec` (and `python build_package.py --check`) — must pass `va_template_unsafe_entity`, `va_template_simulated_parse`, `va_enlarge_controls_missing`, `va_cross_ds_mapping_missing`, `va_table_filter_col_missing`, and token/producer symmetry with `0` blocking errors.
4. **Live Output Inspection (`POST .../outputs`):**
   - After deploying and running the step, call `inspect_iot_step_output(analysis_id, step_id, check_cas_schema=True)`.
   - Confirm: valid XML (`xml_error: null`), `0` unresolved `{{.` or `<no value>` tokens, `0` empty `table=""`, and every referenced `CasResource` table + `DataItem/@xref` column exists in `QASAnlOut` with `row_count > 0`.
5. **Live All-Section Render Verification:**
   - Call `verify_iot_step_rendering(analysis_id, step_id)` — creates a transient VA report, `PUT`s the exact live `outputValue` XML to `/reports/reports/{id}/content`, renders **every `<Section>` (`0..N-1`)** via `/reportImages/jobs`, scans every SVG for VA error banners, and deletes the temporary report automatically in `finally:`.
   - Confirm `put_http_status == 200` and `status == "pass"` on every section before marking done!

---

## 3. Standard VA Error Banner Signatures Checked by Render QA

Both `verify_report_rendering` and `verify_iot_step_rendering` inspect every rendered section SVG for these Visual Analytics runtime failure strings:
- `Insufficient information` (`"Insufficient information to fulfill the request."`)
- `Cannot display` (`"Cannot display the object"`)
- `Unable to` (`"Unable to fulfill"`, `"Unable to load"`)
- `No data` / `Data is not available`
- `A server data request was not fulfilled`
- `Invalid` / `Error`

Any match fails the section check with the exact section index, label, and text snippet for immediate diagnosis via [`references/troubleshooting.md`](references/troubleshooting.md).
