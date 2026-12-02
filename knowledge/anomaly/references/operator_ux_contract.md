# Operator-First Human-Readable UX Contract (Anomaly CAFs)

Complete UI and Visual Analytics contract forged during the Qatar Cool multi-plant deployment so reliability engineers and plant operators **never see raw internal asset codes (`IDCP_CH18B`) or cryptic SCADA tag codes (`CHWET_DEGC`)** when configuring or reviewing anomaly analyses.

---

## 1. Contract Overview (Properties & Outputs)

Every production anomaly CAF (`ANOMALY_ENSEMBLE`, `SVDD_ASSET`, `ISOLATION_FOREST`, `AUTOENCODER`, `GMM_REGIME`, `KT_MWPCA`, `MTS_SIMPLE`, `ROBUST_PCA`, `SENSOR_GRAPH_GDN`, `UNIVARIATE_BASE`) enforces **seven operator UX invariants**:

| Surface | Control / Visual | Raw Key (Backend / SAS) | Operator Display (UI / VA) | Required Mechanism |
| :--- | :--- | :--- | :--- | :--- |
| **Step 2 & 3 Properties** | Asset (`SM_ASSET_VARIABLE`, `SCORE_ASSET_VARIABLE`) | `PAM_ASSET_ID` | **`PAM_ASSET_ID_DESC`** (from `QASMartStore.DEVICES.DEVICE_DESC`, fallback `PAM_ASSET_ID`) | `%_enrich_asset_desc` + `show_key: "false"`, `table_columns: "value"`, `value_column: ASSET_VAR_VALUE_COLUMN` |
| **Step 2 & 3 Properties** | Input Variables & Input Variable to Display (`INPUTVARS`, `CONTEXTVARS`, `TARGETVAR`, `SCORE_TARGET_VARIABLE`) | `TAG_COLUMN_NM` | Cleaned **`TAG_ID_DESC`** (redundant `<PAM_ASSET_ID> | ` prefix stripped, fallback `TAG_COLUMN_NM`) | `%_clean_tags_desc` + `show_key: "false"`, `table_columns: "value"`, `value_column: TARGET_VAR_VALUE_COLUMN` |
| **Step 2 & 3 Properties** | `STABLEPERIOD` (`STABLE_PERIOD`, `SCORE_PERIOD`) time-series chart | `STABLE_PLOT_TABLE` / `FIL_TRANSPOSE_TABLE` column `TAG_COLUMN_NM` | Human-readable SAS/CAS **`LABEL=`** on every numeric sensor column | `%_apply_cas_col_labels` (`table.alterTable` + `table.save`) |
| **Step 2 & 3 Outputs (Tab 1)** | Model / Threshold Warning Asset Dropdown | `PAM_ASSET_ID` (filter) | **`PAM_ASSET_ID_DESC`** defaulted via `{{.DEFAULT_ASSET_DESC}}` / `{{.DEFAULT_ASSET_SCO_DESC}}` | Enrich `TS_SER*` & `TS_TRANS*` with `PAM_ASSET_ID_DESC`; publish `DEFAULT_ASSET_DESC` / `DEFAULT_ASSET_SCO_DESC` |
| **Step 2 & 3 Outputs (Tab 2)** | Global Explainer Asset Dropdown | `PAM_ASSET_ID` | **`PAM_ASSET_ID_DESC`** defaulted via `{{.DEFAULT_ASSET_DESC}}` / `{{.DEFAULT_ASSET_SCO_DESC}}` | Same `PAM_ASSET_ID_DESC` prompt + explicit `<Interaction type="filter">` |
| **Step 2 & 3 Outputs (Tab 2)** | Global Importance Bar Chart | `Variable` (or `TAG_COLUMN_NM`) | Cleaned **`TAG_ID_DESC`** stored in `GIMPORTANCE` `Variable` (or `TAG_DESC` display item) | Map `TAG_COLUMN_NM -> TAG_ID_DESC` in Step 2 before promoting `GIMPORTANCE` |
| **Step 2 & 3 Outputs (Tab 2)** | Global Explainer Scatter Plot X-Axis | Selected sensor (`_NAME_` / `TAG_DESC`) | Dynamically reflects **selected bar** in Global Importance; **defaults to highest-importance variable (`{{.TOP_GLOBAL_VAR}}` / `{{.TOP_GLOBAL_VAR_SCO}}`)** when no bar is clicked | `<Prompt required="true">` with `<DefaultValue><String>{{.TOP_GLOBAL_VAR}}</String></DefaultValue>` + bar-to-scatter `<Interaction type="filter">` |

---

## 2. Step 1 Enrichment Pipeline (`templates/clean_tags_and_asset_desc.sas`)

Run these three macros at the end of Step 1 (after `DS_ASSETS_LIST`, `DS_TAGS_LIST`, `STABLE_PLOT_TABLE`, and `TRANSPOSE_TABLE` are promoted to `QASAnlOut`):

1. **`%_clean_tags_desc(<TAGS_TABLE>, _sess=myS)`:**
   - Coalesces `TAG_ID_DESC` with `TAG_COLUMN_NM` so missing descriptions never render blank.
   - Strips redundant leading `<PAM_ASSET_ID> | ` prefixes (common in SCADA historians where tag descriptions repeat the asset name, e.g., `IDCP_CH18B | Evaporator Leaving Temp (°C)` → `Evaporator Leaving Temp (°C)`).
   - Promotes and saves `<TAGS_TABLE>.sashdat` back to `QASAnlOut`.
2. **`%_enrich_asset_desc(<TABLE>, _sess=myS)`:**
   - Joins `PAM_ASSET_ID` (case-insensitive `upcase(strip(...))`) against `QASMartStore.DEVICES` (`DEVICE_ID -> DEVICE_DESC`, ignoring `'?'` placeholders).
   - Populates `PAM_ASSET_ID_DESC $160` with safe fallback to existing `PAM_ASSET_ID_DESC` or `PAM_ASSET_ID`.
   - Call on **both** `ASSET_VAR_TABLE` (Step 2/3 Asset lookup) **and** every VA output table carrying `PAM_ASSET_ID`.
3. **`%_apply_cas_col_labels(<PLOT_TABLE>, <TAGS_TABLE>, _sess=myS)`:**
   - Calls `table.alterTable` in `PROC CAS` to assign each numeric sensor column's CAS `label=` from the cleaned `TAG_ID_DESC` (excluding `DATETIME`, `PAM_ASSET_ID`, `ASSET_ID`, `_INDEX_`) and re-saves `.sashdat`.
   - Call on `STABLE_PLOT_TABLE` (Step 1 → Step 2 `STABLE_PERIOD` widget) **and** on `FIL_TRANSPOSE_TABLE` (Step 2 → Step 3 `SCORE_PERIOD` widget) so interactive time-series charts display clean engineering descriptions instead of raw column names.

---

## 3. Step 2 & Step 3 `spec.json` Lookup Properties

For `SM_ASSET_VARIABLE` (`SINGLESELECT`), `INPUTVARS` (`MULTISELECT`), `CONTEXTVARS` (`MULTISELECT`), and `TARGETVAR` (`SINGLESELECT`), configure **value-only display** while keeping raw keys for SAS execution:

```json
{
  "name": "SM_ASSET_VARIABLE",
  "display_text": "Asset",
  "required": true,
  "data_type": "String",
  "display_control": "SINGLESELECT",
  "properties": {
    "table_columns": "value",
    "show_key": "false",
    "table_columns_headers": "Asset"
  },
  "lookup": {
    "id": "EN_SM_ASSET_LKP",
    "name": "EN_SM_ASSET_LKP",
    "type": "CASTABLE",
    "properties": {},
    "cas_table": {
      "library": "QASANLOUT",
      "table": "{{getCurrentValue $.values \"ASSET_VAR_TABLE\"}}",
      "key_column": "{{getCurrentValue $.values \"ASSET_VAR_KEY_COLUMN\"}}",
      "value_column": "{{getCurrentValue $.values \"ASSET_VAR_VALUE_COLUMN\"}}",
      "where": ""
    }
  }
}
```

Key requirements:
- Step 1 outputs `ASSET_VAR_KEY_COLUMN = PAM_ASSET_ID`, `ASSET_VAR_VALUE_COLUMN = PAM_ASSET_ID_DESC`, `TARGET_VAR_COLUMN_NAME = TAG_COLUMN_NM`, and `TARGET_VAR_VALUE_COLUMN = TAG_ID_DESC`.
- Leave `lookup.properties = {}` (never set `RESOLVEONUI=true` on `SINGLESELECT`, `MULTISELECT`, or `DROPDOWN`!).
- On Step 3 `DROPDOWN` controls (`SCORE_ASSET_VARIABLE`, `SCORE_TARGET_VARIABLE`), bind `key_column` to raw ID and `value_column` to `PAM_ASSET_ID_DESC` / `TAG_ID_DESC` so the dropdown shows human descriptions while passing clean keys to SAS.

---

## 4. Step 2 & Step 3 Output Tokens & Dynamic Global Scatter Defaulting

In Step 2 (and mirrored with `_SCO` suffixes in Step 3), compute and publish via `POST .../outputParams`:

1. **`DEFAULT_ASSET_DESC` / `DEFAULT_ASSET_SCO_DESC`:**
   - Look up `PAM_ASSET_ID_DESC` for the selected `DEFAULT_ASSET` (fallback to `DEFAULT_ASSET`).
   - Bind inside Tab 1 (Warning/Score) and Tab 2 (Global Explainer) `<Prompt>` `<DefaultValue><String>{{.DEFAULT_ASSET_DESC}}</String></DefaultValue>`.
2. **`TOP_GLOBAL_VAR` / `TOP_GLOBAL_VAR_SCO`:**
   - Query `GIMPORTANCE` for `DEFAULT_ASSET` ordered by `RelativeImportance desc, Variable asc` (`obs=1`).
   - Fallback to the first cleaned `TAG_ID_DESC` in `TAGS_TABLE`, then `G_TARGETVAR`, so the token is **never empty**.
   - Bind to the Global Explainer Sensor `<Prompt required="true">` `<DefaultValue><String>{{.TOP_GLOBAL_VAR}}</String></DefaultValue>` (mapped to the Scatter Plot X-axis) alongside a filter `<Interaction>` from the Global Importance bar chart to the Scatter Plot.
   - **Result:** When an operator opens Global Explainer without clicking any bar, the Scatter Plot immediately shows the **#1 most important sensor** on the X-axis; clicking any bar in Global Importance dynamically updates the Scatter Plot X-axis to that sensor.
