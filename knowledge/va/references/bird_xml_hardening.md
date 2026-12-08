# Visual Analytics BIRD XML Hardening Playbook

Battle-tested BIRD XML rules (SAS Viya 2026.08 / BIRD 4.42.0) preventing silent Visual Analytics crashes in standalone reports and AIoT CAF `*_vaoutput.template` packages.

---

## 1. CRITICAL: The AIoT `&amp;` / `&lt;` / `&gt;` / `&quot;` Entity-Unescaping Trap (`[VERIFIED]`)

**NEVER write `&amp;`, `&lt;`, `&gt;`, or `&quot;` inside labels, titles, descriptions, or attributes of any CAF `*_vaoutput.template`!**

### Exact Root Cause (AIoT Go Backend Bug)
When AIoT hydrates `<STEP_ID>_vaoutput.template` during `POST /iotAnalysis/analyses/{id}/steps/{stepId}/outputs`, its Go backend runs an HTML/XML entity-decoding pass on `outputValue` **after** template substitution:

```xml
<!-- Looks 100% valid in local *_vaoutput.template: -->
<Section name="vi12" label="Alert Triage &amp; Diagnosis">

<!-- Live POST .../outputs returns HTTP 200 with CORRUPTED XML: -->
<Section name="vi12" label="Alert Triage & Diagnosis">
```

### Exact Failure Cascade
1. `POST /iotAnalysis/analyses/{id}/steps/{stepId}/outputs` returns **`HTTP 200`** (no error in AIoT!).
2. Parsing `outputValue` fails with `xml.etree.ElementTree.ParseError: not well-formed (invalid token)`.
3. Uploading that XML via `PUT /reports/reports/{id}/content` fails with **`HTTP 400 errorCode 10759`**.
4. In the AIoT browser UI, the Visual Analytics viewer aborts before issuing any data query — displaying **`"Insufficient information to fulfill the request."`** with console parse errors and **`0` `/reportData/` requests**!

### Exact Rule & Safe Alternatives
| Entity | Status in `*_vaoutput.template` | Safe Replacement |
| :--- | :--- | :--- |
| `&amp;` | **FORBIDDEN** (decodes to raw `&` → breaks XML!) | Use `and` or `/` (e.g., `label="Alert Triage and Diagnosis"`) |
| `&lt;` | **FORBIDDEN** (decodes to raw `<` → breaks XML!) | Use `lt`, `below`, `under`, or `less than` |
| `&gt;` | **FORBIDDEN** (decodes to raw `>` → breaks XML!) | Use `gt`, `above`, `over`, or `greater than` |
| `&quot;` | **FORBIDDEN** in double-quoted XML attributes (decodes to raw `"` → breaks attribute!) | Omit quotes or rephrase cleanly |
| `&apos;` | **SAFE inside `<Expression>`** (decodes to `'`, valid inside double-quoted XML text/expressions, e.g. `eq(${bi10,raw}, &apos;Y&apos;)`) | Allowed inside `<Expression>` only |

> **Verification Gate:** `validate_analysis_type_spec` (`va_template_unsafe_entity` + `va_template_simulated_parse`) blocks `&amp;`/`&lt;`/`&gt;`/`&quot;` before upload, and `inspect_iot_step_output` parses live `POST .../outputs` to guarantee `0` XML parse errors.

---

## 2. Dynamic `Prompt` + `Interaction` Wiring (Bar Chart → Scatter Plot + Top-Variable Default) (`[VERIFIED]`)

In anomaly Global Explainer tabs, operators expect two behaviors simultaneously:
1. Opening the tab with **no bar clicked** immediately renders the Scatter Plot X-axis for the **#1 highest-importance sensor** (`{{.TOP_GLOBAL_VAR}}` in Step 2, `{{.TOP_GLOBAL_VAR_SCO}}` in Step 3) — never a blank chart or arbitrary alphabetical tag.
2. Clicking **any bar** in the Global Importance bar chart dynamically updates the Scatter Plot X-axis to that clicked sensor.

### Verified BIRD XML Pattern
1. **Sensor Control Prompt (`required="true"`, defaulted to `{{.TOP_GLOBAL_VAR}}`):**
   ```xml
   <Prompt required="true" resultDefinitions="dd952" name="ve953" data="dd950"
           label="Drop-down list - Sensor (X-Axis)" selectionDisabled="true"
           applyDynamicBrushes="promptsOnly" sourceInteractionVariables="bi951">
     <EditorProperties>
       <Property key="autoChartCategory">CONTROL</Property>
       <Property key="isAutoLabel">false</Property>
     </EditorProperties>
     <DefaultValue>
       <String>{{.TOP_GLOBAL_VAR}}</String>
     </DefaultValue>
     <ComboBox valueVariable="bi951"/>
   </Prompt>
   ```
2. **Asset Control Prompt (`required="true"`, defaulted to `{{.DEFAULT_ASSET_DESC}}`):**
   - Bind `xref="PAM_ASSET_ID_DESC"` with `<DefaultValue><String>{{.DEFAULT_ASSET_DESC}}</String></DefaultValue>` (or `<String dynamicValue="first" behavior="dynamic"/>` when no explicit scalar token is published).
   - Never place `required="true"` on `<NumericRangeConstraint>` (violates `bird-4.42.0.xsd`).
3. **Explicit Filter `<Interaction>` Chain:**
   - Wire `Asset Prompt -> Slider`, `Asset Prompt -> Bar Chart`, `Asset Prompt -> Sensor Prompt`, `Asset Prompt -> Scatter Plot`, `Sensor Prompt -> Scatter Plot`, and `Bar Chart -> Scatter Plot` via explicit `<Interaction type="filter">` rules (mapping `GIMPORTANCE.Variable` / `TAG_ID_DESC` to `TS_TRANS._NAME_` / `TAG_DESC`).
   - On Local Explainer bar-to-scatter mapping (`InternalDataSourceMapping`), map strictly on `(vname -> _NAME_, PAM_ASSET_ID)` — **omit `DATETIME`** so clicking a SHAP bar shows the sensor's full trajectory while the `DATETIME` prompt highlights the peak timestamp.

---

## 3. Rule 11 High-Frequency Rendering & Performance Hardening (`[VERIFIED]`)

Battle-tested on `45,779+` 5-minute intervals (`640k–778k` transposed sensor/SHAP rows):

1. **Omit `autoInteractionMode="oneWayFilter"` on `graphType="custom"` Objects:**
   - Custom VA graphs (SPC charts, threshold overlays, Scatter+Series templates) reject automatic section actions (*"Automatic actions are not supported"*). Always remove `autoInteractionMode="oneWayFilter"` and wire explicit `<Interaction type="filter">` rules with the asset key in both the slider's `MultidimensionalDataDefinition` (`applyDynamicBrushes="promptsOnly"`) and the graph's `ParentDataDefinition`.
2. **Always Reset `<SASReportState><View/></SASReportState>`:**
   - Exporting a report after interactive testing embeds hardcoded `<PromptState>` asset codes (e.g., `'KaHA231D'`) and epoch slider bounds inside `<SASReportState>`, locking future analyses to stale filters or triggering `HTTP 400 errorCode 15404`. Always reset to `<SASReportState><View/></SASReportState>`.
3. **Use Continuous `<SeriesPlot connectOrder="xaxis">` + `<TimeOpts>` — Never Discrete `<LineChart>`:**
   - Discrete `<LineChart>` (`<XAxisOpts type="discrete">`) turns `45,779` timestamps into `45,779` categorical strings and crashes `sas-report-images` with `HTTP 500` / `EOF`.
4. **Stay Under the `250,000`-Cell `sas-report-data` Limit:**
   - `maxRowsLookup="graphDefault"` / `"heatmap"` / `"scatter"` paired with `maxRowsBehavior="noData"` causes silent blank visuals (`dataTruncatedToNothing`) once `rows × columns > 250,000`.
   - Always set `maxRows="250000" maxRowsBehavior="truncate"`, set `detail="false"` on long transposed tables, and trim `MultidimensionalDataDefinition` to strictly plotted/tip columns (`<= 3` columns supports up to `83,333` timestamps/asset untruncated).
5. **Drive Dense Time-Series Tabs from a 1-Row/Timestamp Table:**
   - Never query a $p\times$ transposed sensor table (`640k+` rows) to draw Tab 1 score curves, sliders, or `DATETIME` prompts. Publish a dedicated slim 1-row/timestamp series table (`*_TS_SER_*`, `45k` rows) for Tab 1 and sliders, delete dead unused `<DataDefinition>`s inside `synchronized` blocks, and omit `display="ALL"` markers or 45k-point `<ScatterPlot>` `<circle>` overlays (`4.3 MB` SVG DOM stalls).
6. **Strict Alphanumeric BI IDs & `listTable` Structure for `<Table>` Objects:**
   - On VA `<Table>` objects (`listTable`), use strict alphanumeric `bi` IDs (e.g., `bi9101`–`bi9316`), `detail="false"`, include hidden filter columns inside `<Columns>`, and use standard named SAS formats — otherwise VA returns `"A server data request was not fulfilled"`.
7. **Dual-Attribute Table Tokenization:**
   - Always tokenize **both** `DataSource/@label="{{.TOKEN}}"` and `CasResource/@table="{{.TOKEN}}"` (`templatize_va_report` enforces this automatically).

---

## 4. CAF Enlarge / Reduce (`⤢` / `⤡`) 4-Part / 6-Point Recipe (`[VERIFIED]`)

Reports exported from `create_report` + `templatize_va_report` omit embedded AIoT object chrome by default (leaving `<Stylesheet><![CDATA[]]></Stylesheet>` empty, `theme="light2025"`, no `loadedFromXML`, and `isAutoLabel=true`), hiding the upper-right **Enlarge / Reduce (`⤢` / `⤡`)** button on charts and tables. Apply all **4 BIRD XML parts / 6 points** (`validate_analysis_type_spec` checks this via `va_enlarge_controls_missing`):

```xml
<!-- Part 1: Explicit non-auto Title + isAutoLabel=false + clean label on EVERY primary Graph/Table -->
<Graph graphType="timeSeries" name="ve41" data="dd42" label="Fleet Health Matrix">
  <EditorProperties>
    <Property key="isAutoLabel">false</Property>
  </EditorProperties>
  <Title auto="false"><P><Span>Fleet Health Matrix</Span></P></Title>
  ...
</Graph>

<!-- Part 2: Plain <Header> (no location="top") + child-matched <Weights> for mt5/mt4/mt3 -->
<View>
  <Header>...</Header>
  <Section name="vi33" label="Executive Fleet Health">
    <Body>
      <MediaContainer target="mt2">
        <ResponsiveLayout orientation="vertical" overflow="fit">
          <Weights mediaTarget="mt5" unit="percent"><Weight value="58%"/><Weight value="42%"/></Weights>
          <Weights mediaTarget="mt4" unit="percent"><Weight value="58%"/><Weight value="42%"/></Weights>
          <Weights mediaTarget="mt3" unit="percent"><Weight value="58%"/><Weight value="42%"/></Weights>
        </ResponsiveLayout>
        ...
      </MediaContainer>
    </Body>
  </Section>
</View>

<!-- Part 3: Active AIoT theme + 7px ReportElementContainer padding for EVERY primary visual -->
<MediaSchemes>
  <MediaScheme name="ms1">
    <BaseStylesheetResource theme="{{.REPORT_THEME}}"/>
    <Stylesheet><![CDATA[
#ve41 .ReportElementContainer {
  padding: 7px;
}
#ve51 .ReportElementContainer {
  padding: 7px;
}
]]></Stylesheet>
  </MediaScheme>
</MediaSchemes>

<!-- Part 4: Enable embedded VA object chrome & toolbar -->
<Properties>
  <Property key="displayDataSource">ds17</Property>
  <Property key="loadedFromXML">true</Property>
</Properties>
```

**6-Point Checklist:** (1) `<Property key="loadedFromXML">true</Property>`, (2) `<BaseStylesheetResource theme="{{.REPORT_THEME}}"/>`, (3) `#veXX .ReportElementContainer { padding: 7px; }` for every primary `<Graph>` and `<Table>` (excluding supplemental `<Table>`s referenced in `supplementalVisuals="..."` and `<VisualContainer>`s), (4) `<Title auto="false">` + `<Property key="isAutoLabel">false</Property>` + clean human-readable `label="..."`, (5) plain `<Header>` (no `location="top"`), and (6) `<Weights>` matching child count across `mt5`, `mt4`, `mt3`.

---

## 5. `<ResponsiveLayout>` Orientation Semantics Warning (`[VERIFIED]`)

**SAS VA BIRD XML `<ResponsiveLayout orientation="...">` is inverted compared to CSS Flexbox!**

| BIRD XML Attribute | Actual Visual Layout in VA | Typical Use |
| :--- | :--- | :--- |
| `orientation="vertical"` | Places children **side-by-side horizontally** (in columns, left-to-right) | KPI row (`4` tiles side-by-side) or split chart + detail table (`58%` / `42%`) |
| `orientation="horizontal"` | Stacks children **vertically** (in rows, top-to-bottom) | KPI strip above a full-width table or stacked multi-chart section |

Always pair `<ResponsiveLayout>` with explicit `<Weights mediaTarget="mt5|mt4|mt3" unit="percent">` whose `<Weight value="..."/>` count matches the number of layout children and sums to `100%`.

---

## 6. Cross-Datasource `<DataSourceMappings>` & Hidden `<Table>` Filter Columns (`[VERIFIED]`)

1. **Cross-Datasource Interactions (`va_cross_ds_mapping_missing`):**
   - Whenever an `<Interaction>` links a source visual bound to `dsA` and a target visual bound to a different `dsB` (`src_ds != tgt_ds`), `<DataSourceMappings>` **must** declare a matching `<InternalDataSourceMapping source="dsA" target="dsB"/>` mapping the shared join column(s) (`PAM_ASSET_ID`, `PLANT`, etc.). Without it, clicks/prompts silently fail to filter the target visual.
2. **Hidden `<Table>` Filter Columns (`va_table_filter_col_missing`):**
   - When an `<Interaction type="filter">` targets a `<Table>` business item (`<InteractionElementReference purpose="target" ref="veXX" variable="bi780 bi779"/>` — VA serializes multi-column targets space-separated), **every** referenced `bi` token must exist in **both**:
     1. The table's `ParentDataDefinition` `<Axis type="column">/<BusinessItem ref="bi780"/>`, **and**
     2. The `<Table>`'s `<Columns>/<Column variable="bi780" .../>` (set `isVisible="false"` when the filter key should remain hidden from the table grid).
   - Missing a target column from either `<Axis type="column">` or `<Columns>` causes table filtering to silently fail or raise VA data-request errors.
