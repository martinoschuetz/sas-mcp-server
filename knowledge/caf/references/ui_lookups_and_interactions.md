# CAF UI Controls, Dynamic Lookups & SpEL `<Interactions>`

Deep-dive reference on how the SAS Analytics for IoT React UI (`app.js` & `4983.bundle.js`) and mid-tier (`sas-iot-analysis` / `sas-iot-analysis-models`) evaluate `<LookupMetadata>` and SpEL `<Interactions>`.

---

## 1. Control-by-Control `RESOLVEONUI` Matrix (`[VERIFIED]`)

Every parameter lookup in `spec.json` (`<LookupMetadata>` in `input.xml`) uses one of four modes:
- **Static (`lookup` omitted or `type: null` with `possible_values`):** Fixed `<PossibleValues><Values key="..." value="..."/></PossibleValues>`.
- **Shared Platform Lookup (`type: null`, `is_reused: true`, `shared_reference: true`):** References a built-in AIoT lookup by ID (`PERIODICITY_UNIT`, `AGGREGATION_METHOD`, `QUERY_ONLY_CAS`, `TARGET_TRANSFORM`, etc.).
- **Inline `RESTAPI` (`type: "RESTAPI"`):** Queries an internal Viya REST endpoint (e.g., `/casManagement/servers/cas-shared-default/caslibs?limit=100000&dest=123`).
- **Inline `CASTABLE` (`type: "CASTABLE"`):** Queries a promoted CAS table (`LibraryName`, `TableName`, `KeyColumnName`, `ValueColumnName`, `WhereCondition`).

### Which Controls Must Set `RESOLVEONUI=true`?

| `displayControl` | Lookup `properties` | What `POST .../inputs/{param}/possibleValues` Returns | Why (`app.js` Behavior) |
| :--- | :--- | :--- | :--- |
| **`STABLEPERIOD`** | `{"RESOLVEONUI": "true"}` (**REQUIRED**) | 6 metadata rows (`RESOLVEONUI`, `LibraryName`, `TableName`, `KeyColumnName`, `ValueColumnName`, `WhereCondition`) | `4983.bundle.js` reads those 6 metadata items to call `POST /casRowSets/.../rowSets` directly for the interactive time-series plot, and `app.js` skips `currentValues` key-filtering on `STABLEPERIOD`. |
| **`MULTIINPCHKTABLE`** | `{"RESOLVEONUI": "true"}` (when client-queried) | Metadata rows for multi-column table widget | Explicitly exempted from `currentValues` key-filtering in `app.js`. |
| **`SINGLESELECT`** | `{}` (**MUST OMIT `RESOLVEONUI`**) | Server-queried data rows (`[{"key": "IDCP_CH18B", "value": "Chiller 18B"}, ...]`) | `app.js` (`yi` widget + `fetchPossibleValues`) renders `possibleValues` as table rows and **intersects `currentValues` with `possibleValues` keys**! Setting `RESOLVEONUI=true` wipes saved selections to `[]` on step open! |
| **`MULTISELECT`** | `{}` (**MUST OMIT `RESOLVEONUI`**) | Server-queried data rows (`[{"key": "CHWET_DEGC", "value": "CHWET_DEGC"}, ...]`) | `app.js` (`ui` widget + `fetchPossibleValues`) renders `possibleValues` as multi-select rows and **intersects `currentValues` with `possibleValues` keys**! Setting `RESOLVEONUI=true` wipes all saved multi-select items on step open! |
| **`DROPDOWN`** | `{}` (**MUST OMIT `RESOLVEONUI`**) | Server-queried data rows (`[{"key": "QASAnlOut", "value": "QASAnlOut"}, ...]`) | Renders `possibleValues` items verbatim as `<Select>` options and filters `currentValues` against `possibleValues`. Setting `RESOLVEONUI=true` displays literal `"RESOLVEONUI"`, `"LibraryName"`, `"TableName"` in the dropdown! |

### Verified `spec.json` Examples

#### `SINGLESELECT` / `MULTISELECT` Cascading `CASTABLE` Lookup (`properties: {}`)
```json
{
  "name": "INPUTVARS",
  "display_text": "Input Variables",
  "required": false,
  "visible": true,
  "order": 1,
  "data_type": "Array",
  "display_control": "MULTISELECT",
  "properties": {
    "table_columns_headers": "Variable",
    "table_columns": "key",
    "show_key": "false"
  },
  "lookup": {
    "id": "IF_INPUTVARS_LKP",
    "name": "IF_INPUTVARS_LKP",
    "is_reused": false,
    "type": "CASTABLE",
    "properties": {},
    "cas_table": {
      "library": "QASANLOUT",
      "table": "{{getCurrentValue $.values \"TARGET_VAR_TABLE\"}}",
      "key_column": "{{getCurrentValue $.values \"TARGET_VAR_COLUMN_NAME\"}}",
      "value_column": "{{getCurrentValue $.values \"TARGET_VAR_COLUMN_NAME\"}}",
      "where": "{{getCurrentValue $.values \"ASSET_VAR_KEY_COLUMN\"}}='{{getCurrentValue $.values \"SM_ASSET_VARIABLE\"}}'"
    }
  }
}
```

#### `STABLEPERIOD` Lookup (`properties: {"RESOLVEONUI": "true"}`)
```json
{
  "name": "STABLE_PERIOD",
  "display_text": "Stable periods",
  "required": false,
  "visible": true,
  "order": 3,
  "data_type": "String",
  "display_control": "STABLEPERIOD",
  "properties": {
    "SKIP_VALIDATION": "true"
  },
  "lookup": {
    "id": "IF_STABLE_PERIOD_LKP",
    "name": "IF_STABLE_PERIOD_LKP",
    "is_reused": false,
    "type": "CASTABLE",
    "properties": {
      "RESOLVEONUI": "true"
    },
    "cas_table": {
      "library": "QASANLOUT",
      "table": "{{getCurrentValue $.values \"TRANSPOSE_TABLE\"}}",
      "key_column": "DATETIME",
      "value_column": "{{getCurrentValue $.values \"TARGETVAR\"}}",
      "where": "{{getCurrentValue $.values \"ASSET_VAR_KEY_COLUMN\"}}=\"{{getCurrentValue $.values \"SM_ASSET_VARIABLE\"}}\""
    }
  }
}
```
> **Note on Quotes in `STABLEPERIOD` `where`:** Because `/casRowSets` passes `WhereCondition` into a CAS `table.fetch` / `where` clause, wrapping string values in double quotes (`PAM_ASSET_ID="IDCP_CH18B"`) or single quotes both work, while matching `SVDD_ASSET`'s `\"{{getCurrentValue ...}}\"` is live-verified on `4983.bundle.js`.

---

## 2. Canonical SpEL `<Interactions>` Patterns (`[VERIFIED]`)

### Pattern A: Data Selection vs. Existing CAS Table Toggle (Step 1)
```json
{
  "name": "DATASOURCE 01",
  "source_param": "DATASOURCE",
  "model_name": "ISOLATION_FOREST",
  "combinator": "AND",
  "order": 0,
  "condition": "#ctx.currentValue('DATASOURCE')=='SASTABLE'\n",
  "actions": [
    {
      "order": 0,
      "expression": "#ctx.show('SEL_SASTABLE')\n#ctx.show('SEL_CASLIB')\n#ctx.hide('PERIODICITY')\n#ctx.hide('PERIODICITY_UNIT')\n#ctx.hide('AGGREGATION_METHOD')\n#ctx.show('NOTAPPLICABLE')\n#ctx.disable('NOTAPPLICABLE')",
      "condition_result": true
    },
    {
      "order": 0,
      "expression": "#ctx.hide('SEL_CASLIB')\n#ctx.hide('SEL_SASTABLE')\n#ctx.show('PERIODICITY')\n#ctx.show('PERIODICITY_UNIT')\n#ctx.show('AGGREGATION_METHOD')\n#ctx.hide('NOTAPPLICABLE')",
      "condition_result": false
    }
  ]
}
```

### Pattern B: Caslib → CAS Table Cascade (Empty `<Condition>`!)
```json
{
  "name": "SEL_CASLIB 01",
  "source_param": "SEL_CASLIB",
  "model_name": "ISOLATION_FOREST",
  "combinator": "AND",
  "order": 0,
  "condition": "",
  "actions": [
    {
      "order": 0,
      "expression": "#ctx.fetchPossibleValues('SEL_SASTABLE')",
      "condition_result": true
    }
  ]
}
```

### Pattern C: Step 2 Asset → Tags → `STABLE_PERIOD` Cascade (Empty `<Condition>` + Self-Fetch Guard)
```json
[
  {
    "name": "SM_ASSET_VARIABLE 01",
    "source_param": "SM_ASSET_VARIABLE",
    "model_name": "ISOLATION_FOREST",
    "combinator": "AND",
    "order": 0,
    "condition": "",
    "actions": [
      {
        "order": 0,
        "expression": "#ctx.getChangedParamName() != 'SM_ASSET_VARIABLE' ? #ctx.fetchPossibleValues('SM_ASSET_VARIABLE') : #ctx.getChangedParamName()\n#ctx.fetchPossibleValues('INPUTVARS')\n#ctx.fetchPossibleValues('TARGETVAR')",
        "condition_result": true
      }
    ]
  },
  {
    "name": "TARGETVAR 01",
    "source_param": "TARGETVAR",
    "model_name": "ISOLATION_FOREST",
    "combinator": "AND",
    "order": 0,
    "condition": "",
    "actions": [
      {
        "order": 0,
        "expression": "#ctx.fetchPossibleValues('STABLE_PERIOD')",
        "condition_result": true
      }
    ]
  }
]
```

### Pattern D: Step 3 Scored Asset → Display Tag → `SCORE_PERIOD` Cascade
```json
[
  {
    "name": "SCORE_ASSET_VARIABLE 01",
    "source_param": "SCORE_ASSET_VARIABLE",
    "model_name": "ISOLATION_FOREST",
    "combinator": "AND",
    "order": 0,
    "condition": "",
    "actions": [
      {
        "order": 0,
        "expression": "#ctx.getChangedParamName() != 'SCORE_ASSET_VARIABLE' ? #ctx.fetchPossibleValues('SCORE_ASSET_VARIABLE') : #ctx.getChangedParamName()\n#ctx.fetchPossibleValues('SCORE_TARGET_VARIABLE', true)",
        "condition_result": true
      }
    ]
  },
  {
    "name": "SCORE_TARGET_VARIABLE_01",
    "source_param": "SCORE_TARGET_VARIABLE",
    "model_name": "ISOLATION_FOREST",
    "combinator": "AND",
    "order": 0,
    "condition": "",
    "actions": [
      {
        "order": 0,
        "expression": "#ctx.fetchPossibleValues('SCORE_PERIOD')",
        "condition_result": true
      }
    ]
  }
]
```

---

## 3. Human-Readable UI Label Pattern & Single-Select Key Integrity (`[VERIFIED]`)

### Operator-Friendly UI Labels (`_clean_tags_desc`, `_enrich_asset_desc`, CAS `LABEL=`)
Never expose raw internal asset keys (`IDCP_CH18B`) or cryptic SCADA tag codes (`CHWET_DEGC`) in Step 2/3 pickers or `STABLEPERIOD` chart axes when human descriptions exist (`QASMartStore.DEVICES.DEVICE_DESC`, `TAG_ID_DESC`):

1. **Step 1 Enrichment (see `sas-anomaly` `templates/clean_tags_and_asset_desc.sas`):**
   - Run `%_clean_tags_desc(<TAGS_TABLE>)` to strip redundant leading `<PAM_ASSET_ID> | ` prefixes from `TAG_ID_DESC` (safe fallback to `TAG_COLUMN_NM`).
   - Run `%_enrich_asset_desc(<ASSETS_TABLE>)` to populate `PAM_ASSET_ID_DESC $160` from `QASMartStore.DEVICES.DEVICE_DESC` (ignoring `'?'`, safe fallback to `PAM_ASSET_ID`).
   - Run `%_apply_cas_col_labels(<PLOT_TABLE>, <TAGS_TABLE>)` (`table.alterTable` + `table.save`) on **both** `STABLE_PLOT_TABLE` (Step 1 → Step 2 `STABLEPERIOD`) and `FIL_TRANSPOSE_TABLE` (Step 2 → Step 3 `Score Data`) so `STABLEPERIOD` time-series axes display engineering descriptions instead of raw tag codes.
   - Publish `ASSET_VAR_KEY_COLUMN=PAM_ASSET_ID`, `ASSET_VAR_VALUE_COLUMN=PAM_ASSET_ID_DESC`, `TARGET_VAR_COLUMN_NAME=TAG_COLUMN_NM`, and `TARGET_VAR_VALUE_COLUMN=TAG_ID_DESC`.
2. **Value-Only Picker Properties (`spec.json`):**
   On `SM_ASSET_VARIABLE` (`SINGLESELECT`), `INPUTVARS` (`MULTISELECT`), `CONTEXTVARS` (`MULTISELECT`), and `TARGETVAR` (`SINGLESELECT`), set:
   ```json
   "properties": {
     "show_key": "false",
     "table_columns": "value",
     "table_columns_headers": "Variable Label"
   }
   ```
   and bind `lookup.cas_table.key_column` to the raw key (`PAM_ASSET_ID` / `TAG_COLUMN_NM`) while binding `lookup.cas_table.value_column` to `PAM_ASSET_ID_DESC` / `TAG_ID_DESC` (with `lookup.properties = {}`!). Operators see clean descriptions while SAS receives exact machine keys.

### Single-Select Key Integrity (Rule 15)
Never store comma-separated multi-asset strings (e.g., `"IDCP_CH18A,IDCP_CH18B"`) inside a `SINGLESELECT` or `DROPDOWN` parameter (`SM_ASSET_VARIABLE`, `SCORE_ASSET_VARIABLE`, `TARGETVAR`). Downstream `CASTABLE` lookups evaluate `where="PAM_ASSET_ID='IDCP_CH18A,IDCP_CH18B'"`, returning `0` rows and silently wiping `INPUTVARS`, `TARGETVAR`, and `STABLE_PERIOD` on step open!

---

## 4. Simulating Browser UI Retention via MCP & REST (`[VERIFIED]`)

Before marking a multi-step CAF complete, verify parameter retention programmatically using **`test_iot_step_lookups(analysis_id, step_id=...)`** (or the equivalent raw REST flow matching `app.js`):
1. `GET /iotAnalysis/analyses/{analysisId}` (`Accept: application/vnd.sas.iot.analysis+json`) → merge all steps' `inputParameters` and `outputParameters` into `vmap = {name: value}`.
2. `GET /iotAnalysis/analyses/{analysisId}` (`Accept: application/vnd.sas.iot.analysis.ui+xml`) → read `<CurrentValues><Values key="..."/></CurrentValues>` for each parameter on the target step (`ISOLATION_FOREST_2`, `ISOLATION_FOREST_3`).
3. `POST /iotAnalysis/analyses/{analysisId}/steps/{modelStepId}/inputs/{paramName}/possibleValues` with JSON body `{"values": vmap}`:
   - For `SINGLESELECT`, `MULTISELECT`, and `DROPDOWN`: confirm every saved `CurrentValues` key is present in `{item["key"] for item in resp.json()["items"]}` (`100%` retention) and `0` comma-separated values exist in single-select controls.
   - For `STABLEPERIOD`: confirm `resp.json()["items"]` returns the 6 resolved metadata keys (`RESOLVEONUI=true`, non-empty `TableName`, `ValueColumnName`, `WhereCondition`) and that the referenced CAS table/column has rows.

---

## 5. Advanced Corpus SpEL `#ctx` & Go-Template Patterns (`Standard/` & `Alerts/`)

Observed across the 14 unpacked `STANDARD` (`Standard/`) and 3 `ALERTS` (`Alerts/`) AIoT packages (`caf_registry.CTX_METHODS`):

| Pattern | Source Examples | How It Works |
| :--- | :--- | :--- |
| **Step-status field locking (`#ctx.getStepStatus`)** | `EIENTERPRISE_PRODUCT` (`EIENTERPRISE_REPORTVAR_02`) | Disables immutable cohort parameters (`DATADOMAIN`, `BYVAR`, `REPORTVAR`, `ANALYSISVAR`, `M`, `EI_INTERVAL`) once `#ctx.getStepStatus('EIENTERPRISE_PRODUCT') != 'SAVED'`. |
| **Output-driven UI routing (`#ctx.getOutputParamValueByModelStepId`)** | `EIENTERPRISE_PRODUCT` (`EIENTERPRISE_DATADOMAIN_01`) | Dynamically switches `__VECHILDANALYSIS__` (`ve22` vs. `ve80`) from `alert_type` published by the prior run. |
| **Dynamic numeric stepper mutation (`#ctx.updateParamPropValue`)** | `EITHRESHOLD_PRODUCT`, `PARETO_PRODUCT` | Changes `MINSAMPLESIZE` `min`, `max`, and `fraction` live (`0..999999999` `fraction=0` for `count`; `0..100` `fraction=2` for `percent`) when `MINSAMPLESIZETYPE` toggles. |
| **Warranty usage helper methods** | `EITHRESHOLD_PRODUCT`, `PARETO_PRODUCT`, `EXPOSURE_PRODUCT` | `#ctx.usageTypeInteraction('USAGETYPE')`, `#ctx.showUsageType('USAGETYPE')`, `#ctx.hideUsageType('USAGETYPE')` coordinate `USAGEPROFILE` + `USAGETYPE` (`mileage` \| `hours`) + `WRTYUSAGEMAX*` visibility. |
| **Static `RESTAPI` column lookup body (Go template)** | `PARETO_PRODUCT`, `EIENTERPRISE_PRODUCT` | `POST /dataSelection/tableColumns` (`Headers: {"Content-Type": "application/vnd.sas.data.selection.analysis.column.attribute"}`) with `{{if hasCurrentValue $.values "DATADOMAIN"}}{{$cv:=getCurrentValue $.values "DATADOMAIN"}}"domains":[{{toCSV $cv}}],{{end}}` (`key_path="items.key"`, `value_path="value"`). Watch for zero leading/trailing whitespace in headers, URIs, and paths. |
| **Go `text/template` VA helpers** | `EITHRESHOLD_PRODUCT`, `PARETO_PRODUCT`, `RELIABILITY_PRODUCT` | Output templates use `showColumn .COLUMNSTOSHOW "FLAGISSUE"`, `localizeValue`, `getColumnFormat`, `getColumnLabel`, `resolveSelectAndInputControlValue`, and `{{if eq .alert_type "EVENTPERIOD"}}`. |
