# Custom Analysis Framework (CAF) — Authoring & Execution Rules

Authoritative rules for building, validating, deploying, and testing SAS Analytics for IoT (AIoT) **Custom Analysis Framework (CAF)** analysis types via Tier 15 (`src/sas_mcp_server/tools/caf.py`) and Tier 12 (`src/sas_mcp_server/tools/iot.py`).

A CAF package is uniquely unforgiving: almost every defect imports cleanly (`HTTP 200`/`202`) and fails **silently at runtime** — wiping saved parameters when a user reopens a step, leaving an interactive time-series picker blank, or rendering an empty Visual Analytics container with zero error banner. Every rule below is tagged with its evidence level:
- **[VERIFIED]**: Confirmed on live SAS Viya AIoT deployments (`iot.viya-azure-gpu.unx.sas.com`), PostgreSQL `mfgapp` metadata tables, and reverse-engineered AIoT UI bundles (`app.js`, `4983.bundle.js`).
- **[DOC]**: Taken from SAS Analytics for IoT documentation.

---

## 0. Critical Rules (Read First)

1. **`RESOLVEONUI=true` belongs STRICTLY on `STABLEPERIOD` (and `MULTIINPCHKTABLE`) lookups — NEVER on `DROPDOWN`, `SINGLESELECT`, or `MULTISELECT`.** In `app.js` (`fetchPossibleValues`), every control except `STABLEPERIOD` and `MULTIINPCHKTABLE` intersects `currentValues` with the keys returned by `/possibleValues`. Because `RESOLVEONUI=true` causes `/possibleValues` to return 6 metadata rows (`RESOLVEONUI`, `LibraryName`, `TableName`, `KeyColumnName`, `ValueColumnName`, `WhereCondition`) instead of data rows, setting it on `SINGLESELECT` or `MULTISELECT` **wipes saved user selections to `[]` on step open**, and setting it on `DROPDOWN` renders literal metadata keys as dropdown options! → See §6 & `references/ui_lookups_and_interactions.md`. **[VERIFIED]**
2. **Never guard step-open lookup cascades with `#ctx.getCurrentStep()`.** When a user opens a step in the AIoT UI (`_paramChanged == false`), `#ctx.getCurrentStep()` returns `""` (empty string), silently blocking `#ctx.fetchPossibleValues(...)` so `STABLEPERIOD` plots and child pickers stay blank on step load. Keep `<Condition></Condition>` empty whenever `sourceParamName` is unique to its step. → See §7. **[VERIFIED]**
3. **Every CAS table in `QASAnlOut` must be uppercase, `<= 32` chars, and end strictly with `_&g_instance_nm`.** Violating `<= 32` chars crashes SAS (`ERROR: Invalid data set name`), and putting anything after `_&g_instance_nm` crashes Step 1 re-runs in `%qas_cas_output_lifetime` (`accessControl.updSomeAcsTable`). Include self-healing Step 1 pre-cleanup (`remACs=true` + `deleteSource`) whenever Steps 2+ save custom tables/ASTOREs. → See §4. **[VERIFIED]**
4. **Never write `?g_cas`, `?analysisID`, `?g_metadata`, `?limit`, `?append`, or `?filter` in comments.** The AIoT mid-tier substitutes each `?token` **once, at its first occurrence in `<Code>` — including inside `/* ... */` comments**. → See §9. **[VERIFIED]**
5. **Tokenize BOTH `DataSource/@label` and `CasResource/@table` in BIRD XML templates, and ensure every `{{.TOKEN}}` has a producer.** Use `templatize_va_report` + `build_output_contract` + `validate_analysis_type_spec` (`0` blocking errors required). → See §3 & §5. **[VERIFIED]**
6. **Quote comma-separated multi-select and multi-period values with `%superq` / `%nrbquote`.** Both `MULTISELECT` tags and `STABLEPERIOD` multi-window strings (`W1,W2,W3`) contain literal commas. Unquoted `%scan(&G_PARAM., &i.)` splits on commas as macro argument delimiters! → See §8. **[VERIFIED]**
7. **Never put `&amp;`, `&lt;`, `&gt;`, or `&quot;` in `*_vaoutput.template` labels/titles/attributes (Rule 14).** AIoT's Go backend entity-decodes `outputValue` on `POST .../outputs`, breaking XML parsing (`HTTP 400 errorCode 10759`) and showing `"Insufficient information to fulfill the request."` with `0` `/reportData/` requests! → See §13. **[VERIFIED]**
8. **Enforce Single-Select Key Integrity, `errorCode 76250` Backfill & Post-Update Stale Reruns (Rule 15).** Never store comma-separated strings in `SINGLESELECT`/`DROPDOWN`, let `update_analysis_step_parameters_tool` backfill newly required defaults, and run `audit_iot_folder_analyses` + `rerun_iot_analyses_batch` after every active model update. → See §14. **[VERIFIED]**
9. **Enforce Rule 16 Enlarge/Reduce Chrome, Gen 2 `<= 32`-Char Budget & AIoT Folder Hygiene.** Apply the 6-point Enlarge/Reduce recipe (`va_enlarge_controls_missing`), keep Gen 2 promoted table names `<Name>_<TBL>_<8HEX>` `<= 32` chars (`gen2_table_name_too_long`), wrap standalone dashboards in `dataSelectionRequired="false"` 1-step CAFs (`FLEET_CMD` pattern), and never place `/dataSelection/` or `/reports/` objects in AIoT project folders (`iot-analysis-api-icu.type.*.msg`). → See §15–§17. **[VERIFIED]**

---

## 1. Canonical Single-Folder CAF Architecture

Author each CAF analysis type in a clean, self-contained folder using `templates/build_package.py` rather than hand-editing XML CDATA sections: **[VERIFIED]**

```text
<CAF_FOLDER>/
├── README.md                              # Methodology, step I/O contracts, Viya test matrix
├── spec.json                              # Registration, parameters, lookups, containers & SpEL interactions
├── build_package.py                       # Deterministic builder & validator (templates/build_package.py)
├── <CAF_FOLDER>.zip                       # Generated deployable archive (<MODEL_NAME>/input.xml + *.template)
├── steps/                                 # Pure UTF-8 (LF) SAS compute code per step
│   ├── <MODEL_NAME>_1.sas
│   └── <MODEL_NAME>_2.sas
├── input/                                 # Generated by build_package.py (never hand-edit)
│   ├── input_layer.xml                    # Pure UI/Input XML without embedded SAS code (fast review/diff)
│   └── input.xml                          # Full compiled CAF input.xml packaged inside the .zip
└── output/                                # Tokenized Visual Analytics BIRD XML templates
    ├── <MODEL_NAME>_1_vaoutput.template
    └── <MODEL_NAME>_2_vaoutput.template
```

---

## 2. Schema Discovery & Corpus Reuse

1. Call `describe_caf_schema()` for the topic index, then drill into `registration`, `parameters`, `lookups`, `containers`, `interactions`, `code`, `output`, `tokens`, or `gotchas`. Vocabularies (`displayControl`, `dataType`, `KeyGroup`, `#ctx.*` methods, `<Property>` keys) live in `helpers/caf_registry.py` (extracted across 38 deployed `STANDARD`, `ALERTS`, and `CUSTOM` models, including `KeyGroup="BATCH"` and controls `PQOPTIMIZATION`, `PQLINERCONSTRAINT`, `STABLEPERIODGRAPH`). **[VERIFIED]**
2. When unsure how a construct works, inspect a live working package with `get_analysis_type("<NAME>")`, `export_analysis_type("<NAME>")`, or `read_local_analysis_type_package("<PATH>.zip")`. Copying a proven pattern (`SVDD_ASSET`, `ISOLATION_FOREST`, `MTS`, `STABILITY_ASSET`) always beats guessing XML structure. **[VERIFIED]**

---

## 3. Token/Producer Symmetry (`{{.TOKEN}}`)

A VA report template reads `{{.TOKEN}}`. At report render time, Go `text/template` resolves `{{.TOKEN}}` from: **[VERIFIED]**
1. **Step Output Parameters (`analysisStepOutputParams`):** Published by this step or an earlier step either declaratively via `%let g_output_table_N = lib.MEMBER;` + `%afi_caf_postprocess;` (Generation 2 — token is the **uppercase bare `MEMBER` name**, e.g. `work.Filtered` → `{{.FILTERED}}`), or explicitly via `PROC HTTP POST` to `/iotAnalysis/analyses/&G_INSTANCEID./steps/&G_ANALYSISID./outputParams` (Generation 1 — recognized directly by `validate_analysis_type_spec` without false-positive `"code declares no outputs"` warnings).
2. **Step Input Parameters:** Any `<Parameter name="..."/>` declared on the step.
3. **Ambient Framework Tokens:** `CASSERVERNAME`, `LOCALE`, `REPORT_THEME`, `REPORTVAR`, `__ANALYSISNAME__`, `USERTITLE`, `USERSUBTITLE`, `USERFOOTNOTE` (`caf_registry.AMBIENT_TOKENS`).
4. **Companion Suffixes & Positional Aliases:** `_DESC`, `_LABEL`, `_FORMAT`, and `OUTPUTTABLENAME1`…`OUTPUTTABLENAME29` (`STANDARD` types).

Any unresolved `{{.TOKEN}}` renders a blank VA object with zero runtime error. Always verify `0` blocking errors via `validate_analysis_type_spec` before uploading. **[VERIFIED]**

---

## 4. CAS Output Table Naming (`<= 32` Chars) & Step 1 Pre-Cleanup

1. **Strict Suffix, Generation 2 Promotion Budget & Length Rule:** Every table promoted or saved as `.sashdat` in `QASAnlOut` **must** be uppercase, `<= 32` characters total (SAS dataset name limit), and end strictly with `_&g_instance_nm` (where `&g_instance_nm` is the 8-char CRC32 hex `shortId`, e.g., `A995BD6E`). **[VERIFIED]**
   - **Generation 2 (`%afi_caf_postprocess`) Name Budget (`gen2_table_name_too_long`):** `%afi_caf_postprocess` promotes `%let g_output_table_N = <lib>.<TBL>;` into `QASAnlOut.<NAME>_<TBL>_<8HEX>`, consuming `len(NAME) + 1 + len(TBL) + 9` characters! If `len(NAME) + 1 + len(TBL) + 9 > 32`, SAS crashes with `ERROR: Invalid data set name` (`validate_analysis_type_spec` blocks this via rule `gen2_table_name_too_long`). For example, `FLEET_CMD` (`9` chars) leaves at most `32 - 9 - 1 - 9 = 13` chars for `<TBL>` (`work.STATUS` = `6`, `work.EPISODES` = `8` → `FLEET_CMD_EPISODES_<8HEX>` = `27 <= 32`).
   - **Good:** `ISOLATION_GIMPORTANCE_&g_instance_nm` (`30` chars), `ISOLATION_IDCP_CHB_M1_&g_instance_nm` (`30` chars).
   - **Bad:** `SVDD_&g_instance_nm._GIMPORTANCE` (`_&g_instance_nm` not last — breaks `%qas_cas_output_lifetime` cleanup), `ISOLATION_LONG_ASSET_NAME_AST2_&g_instance_nm` (`> 32` chars — fails with `ERROR: Invalid data set name`).
   - For per-asset model ASTOREs, hash asset IDs longer than 8 characters into a deterministic 8-char key (`substr(clean,1,4) || substr(CRC32(raw),1,4)` — see `templates/multistep_stableperiod_time_filter.sas`). **[VERIFIED]**
2. **Self-Healing Step 1 Pre-Cleanup:** When Steps 2+ promote custom tables or save `.sashdat` files into `QASAnlOut`, re-running Step 1 triggers `%qas_cas_output_lifetime`, which can crash in `accessControl.updSomeAcsTable` if stale Step 2/3 tables with custom ACS rules remain loaded. At the very top of Step 1 (before `%qas_getconnections`), run an isolated `PROC CAS` session that drops `*_${shortId}` in-memory tables (`remACs=true`) and deletes `*_${shortId}.sashdat` files, then restores the original `options sessref`. **[VERIFIED]**
3. **Concurrency-Safe Scratch Tables & `.sashdat` Reload:** Suffix any temporary `QASAnlOut` tables with `_&g_instance_nm` (`_IF_SC1_&g_instance_nm`, `_IF_SPC_&g_instance_nm`) so concurrent users never collide, and guard Steps 2+ with `table.tableExists` → `table.loadTable` from `.sashdat` in case CAS memory evicted Step 1/2 tables between runs. **[VERIFIED]**

---

## 5. Visual Analytics BIRD XML Output Layer (Rule 11 & Performance)

1. **Dual-Attribute Table Binding:** Every CAS table in BIRD XML appears in **two** attributes that must **both** carry `{{.TOKEN}}`: **[VERIFIED]**
   ```xml
   <DataSource name="ds7" type="relational" label="{{.GIMPORTANCE_TABLE}}">
     <CasResource server="{{.CASSERVERNAME}}" library="QASANLOUT" table="{{.GIMPORTANCE_TABLE}}" locale="{{.LOCALE}}"/>
   ```
   Rewriting `CasResource/@table` while leaving `DataSource/@label` hardcoded causes VA data binding to fail silently.
2. **Never Hand-Write BIRD XML from Scratch:** Run the SAS step once so real output tables exist in `QASAnlOut`, build or adapt a working VA report (`create_report` / `apply_report_operations` or clone an exported `_vaoutput.template`), and run `templatize_va_report(report_id, table_tokens=...)`. Steps without visualization omit `vaoutput_template` (receiving the minimal legal stub automatically). **[VERIFIED]**
3. **Production VA Hardening & High-Frequency Rendering Rules (`Rule 11`):**
   - **Never rely on `autoInteractionMode="oneWayFilter"` with `graphType="custom"`** (e.g., SPC/Scatter+Series templates): add `PAM_ASSET_ID` to both slider (`applyDynamicBrushes="promptsOnly"`) and graph `ParentDataDefinition`, add `required="true"` + dynamic `first` `<DefaultValue>` on `<Prompt>` (never `<NumericRangeConstraint>`), and wire explicit `<Interaction type="filter">` rules.
   - **Reset `<SASReportState><View/></SASReportState>`** to strip saved `<PromptState>` asset codes and epoch slider bounds.
   - **Stay under the 250,000-cell `sas-report-data` ceiling & keep `detail="false"`** on long transposed tables; use `maxRows="250000" maxRowsBehavior="truncate"` (never `noData`), trim `MultidimensionalDataDefinition` columns (`<= 3`), and use continuous `<SeriesPlot connectOrder="xaxis">` + `<TimeOpts>` instead of discrete `<LineChart>` (`HTTP 500` on >10k points).
   - **Separate 1-row/timestamp series tables from $p\times$ transposed tables**, strip dead unused `<DataDefinition>`s inside `synchronized` blocks, omit `display="ALL"` markers / 45k-point `<ScatterPlot>` circles when line curves suffice, and keep Local Explainer `InternalDataSourceMapping` on `(vname -> _NAME_, PAM_ASSET_ID)` without `DATETIME`. → See `references/va_output_templates.md` §4 & `references/anomaly_caf_design_and_patterns.md` §3. **[VERIFIED]**

---

## 6. Dynamic Lookups & The Exact `RESOLVEONUI=true` Rule

Understanding how the AIoT mid-tier and React client (`app.js` offset `194747` & `1563012`) process `<LookupMetadata>` is essential: **[VERIFIED]**

1. **What `RESOLVEONUI=true` Actually Does on the Server:**
   When `<Property key="RESOLVEONUI">true</Property>` is present inside `<LookupMetadata><Properties>`, calling `POST /iotAnalysis/analyses/{id}/steps/{modelStepId}/inputs/{param}/possibleValues` does **not** query the CAS table or REST endpoint. Instead, it interpolates Go templates (`{{getCurrentValue $.values "..."}}`) and returns **6 metadata key/value items**:
   - For `CASTABLE`: `RESOLVEONUI`, `LibraryName`, `TableName`, `KeyColumnName`, `ValueColumnName`, `WhereCondition`.
   - For `RESTAPI`: `RESOLVEONUI`, `Method`, `URI`, `Headers`, `resKeyName`, `resValueName`.
2. **How Each UI Control Handles `/possibleValues` in `app.js`:**
   - **`STABLEPERIOD` (chunk `4983.bundle.js`):** Expects those 6 metadata items from `/possibleValues`, preserves `currentValues` untouched, and issues a client-side `POST /casRowSets/servers/cas-shared-default/caslibs/{LibraryName}/tables/{TableName}/rowSets` request to render the interactive time-series plot. **Therefore, `STABLEPERIOD` lookups MUST set `"RESOLVEONUI": "true"`.**
   - **`DROPDOWN`, `SINGLESELECT`, and `MULTISELECT` (`app.js`):** Expect `/possibleValues` to return the **actual option rows** (`[{"key": "IDCP_CH18B", "value": "..."}, ...]`) queried server-side by the mid-tier! Furthermore, `fetchPossibleValues` runs:
     ```js
     // app.js — wipes currentValues if keys don't match possibleValues!
     for (let e of l.currentValues)
       for (let t of l.possibleValues)
         if (t.key == e.key) { a.push({...t}); break; }
     l.displayControl !== MULTIINPCHKTABLE && l.displayControl !== STABLEPERIOD || !l.currentValues
       ? this.setCurrentValues(e, t, a)
       : this.setCurrentValues(e, t, l.currentValues);
     ```
     If you set `RESOLVEONUI=true` on `SINGLESELECT` or `MULTISELECT`, `l.possibleValues` contains the 6 metadata keys instead of asset/tag keys, so `a` becomes `[]` and **all saved user selections are wiped out in the UI whenever the step is opened!** On `DROPDOWN`, the literal words `RESOLVEONUI`, `LibraryName`, `TableName` appear as dropdown choices!
3. **How Cascading `DROPDOWN` / `SINGLESELECT` / `MULTISELECT` Lookups Stay Fresh Without `RESOLVEONUI`:**
   Keep `"properties": {}` on their `lookup`, write `{{getCurrentValue $.values "PARENT_PARAM"}}` in `uri` or `where`, and add a SpEL `<Interaction>` on `PARENT_PARAM` that calls `#ctx.fetchPossibleValues('CHILD_PARAM')`. When triggered, the browser POSTs the live `{"values": ...}` map to `/possibleValues`, and the server evaluates the Go template against the live parent selection and returns fresh rows.
   - *Validator note:* `validate_analysis_type_spec` emits a **non-blocking `warning`** when a lookup interpolates `{{...}}` without `RESOLVEONUI=true`. For `DROPDOWN`, `SINGLESELECT`, and `MULTISELECT` backed by a `#ctx.fetchPossibleValues(...)` interaction, **leave `RESOLVEONUI` unset** and treat that lint warning as expected. **[VERIFIED]**

---

## 7. SpEL `<Interactions>` & The `#ctx.getCurrentStep()` Step-Open Trap

`<Interactions>` are model-level Spring Expression Language (SpEL) rules evaluated against `#ctx` (strictly stay within the 29 methods in `caf_registry.CTX_METHODS`; never write JavaScript `function(...)`). **[VERIFIED]**

1. **The `#ctx.getCurrentStep()` Initialization Trap:**
   When a user opens a step in the AIoT UI, initial interactions run with `_paramChanged == false`. During this pass, `#ctx.getCurrentStep()` returns `""` (empty string)! If a lookup cascade (`SEL_CASLIB -> SEL_SASTABLE`, `SM_ASSET_VARIABLE -> INPUTVARS/TARGETVAR`, `TARGETVAR -> STABLE_PERIOD`, `SCORE_ASSET_VARIABLE -> SCORE_TARGET_VARIABLE`, `SCORE_TARGET_VARIABLE -> SCORE_PERIOD`) has `<Condition>#ctx.getCurrentStep() == 'MY_MODEL_2'</Condition>`, it evaluates to `false` on step open and **never populates child lookups or `STABLEPERIOD` charts**.
   - **Rule:** Keep `<Condition></Condition>` **empty** whenever `sourceParamName` is unique to a single step. Only use `#ctx.getCurrentStep()` when two steps share the exact same parameter name and the rule must fire strictly on interactive user edits. **[VERIFIED]**
2. **Preventing Infinite Self-Fetch Loops:**
   To populate a root lookup on step open (`_paramChanged == false`, where `getChangedParamName()` is `""`) without infinite recursion when the user changes that parameter:
   ```spel
   #ctx.getChangedParamName() != 'SM_ASSET_VARIABLE' ? #ctx.fetchPossibleValues('SM_ASSET_VARIABLE') : #ctx.getChangedParamName()
   #ctx.fetchPossibleValues('INPUTVARS')
   #ctx.fetchPossibleValues('TARGETVAR')
   ```

---

## 8. `STABLEPERIOD` Multi-Window Picker & Defensive SAS Macro Quoting

1. **Serialization Format:** The `STABLEPERIOD` widget (`4983.bundle.js`) supports selecting $k \ge 1$ non-overlapping windows, sorted chronologically and serialized as comma-separated SAS datetime ranges:
   `29APR24:02:05:35-12MAY24:23:55:00,16MAY24:00:00:00-28MAY24:23:55:00,01JUN24:00:00:00-11JUN24:01:44:55` **[VERIFIED]**
2. **Optional `STABLEPERIOD` (`required: false`):** Unsupervised algorithms such as Isolation Forest (`PROC FOREST ... ISOLATION`) do not strictly require a labeled healthy baseline. Setting `"required": false` on `STABLE_PERIOD` (`"properties": {"SKIP_VALIDATION": "true"}`) allows users either to leave it blank (falling back in SAS to `G_TIME_FILTER = (1=1)` across full asset history) or to pick 1 or more normal windows. **[VERIFIED]**
3. **Avoid Length Truncation & Unquoted Comma Traps in SAS:**
   - Read `STABLE_PERIOD` / `SCORE_PERIOD` directly from `mfgapp.analysis_ins_step_input` via `PROC SQL` (`select coalesce(param_value_txt, '') into :G_STABLE_PERIOD trimmed`) so multi-window strings (`> 100` chars) are never truncated by `$100` helper tables.
   - Always scan comma-separated parameters (`INPUTVARS`, `SM_ASSET_VARIABLE`, `STABLE_PERIOD`, `SCORE_PERIOD`) using `%superq(VAR)` or `%nrbquote(&VAR.)` and explicit `%str(,)`:
     `%let PART = %scan(%superq(G_STABLE_PERIOD), &i., %str(,));`
   - In `PROC SQL`, always write `INTO :VAR SEPARATED BY ','` (never `separated ','`). **[VERIFIED]**

---

## 9. The `?token` One-Shot Substitution Trap

The AIoT mid-tier performs a single-pass, first-occurrence string replacement on `<Code>` for `?g_cas`, `?analysisID`, `?g_metadata`, `?limit`, `?append`, and `?filter` — **even inside `/* ... */` comments**. Writing `/* Uses ?g_cas and ?analysisID */` at line 2 consumes both tokens and leaves literal `?g_cas` and `?analysisID` in `%qas_getconnections` / `%anl_getanalysisattributes`! Never write literal `?token` strings in comments. **[VERIFIED]**

---

## 10. Package & XML Invariants

- **ZIP Top-Level Folder:** Must equal `<Registration><Name>` (`build_package` enforces this). **[VERIFIED]**
- **Template Filenames:** Derived from `<Step id="...">` (strip trailing `_DEFAULT`, append `_vaoutput.template`). **[VERIFIED]**
- **Lookup ID Length (`<= 36` Chars):** Every `LookupMetadata/@id` and `@name` must be `<= 36` characters; longer IDs fail upload with `HTTP 400 errorCode 124206`. **[VERIFIED]**
- **Contiguous Step Order:** `<Step order="..."/>` must be `1, 2, 3, ...` with no gaps. **[VERIFIED]**
- **Mandatory Empty Tags:** `<Properties/>` and `<UIGroup/>` are required on every `<Parameter>` (`caf.render_input_xml` handles element ordering automatically). **[VERIFIED]**

---

## 11. Deploying, Updating & Activating Analysis Types

1. **Creating & Activating (`create_analysis_type` + `set_analysis_type_state`):**
   - `POST /iotAnalysisModels/models` (`create_analysis_type`) uploads a new package as `inactive`. Call `set_analysis_type_state(name, "active")` (`PATCH /iotAnalysisModels/models/{name}?state=active`) so users can select it in the AIoT **Analysis Types** dialog under its `KeyGroup` (`ASSET`, `PRODUCT`, etc.). **[VERIFIED]**
   - **Authorization (`403 upsert embeded models`):** Writing to `/iotAnalysisModels/models` requires administrative / `SAS Solutions` authorization on the tenant. If a user's token receives `403 "not authorized to execute this api upsert embeded models"`, report `status: "forbidden"` clearly rather than mutating the spec. **[VERIFIED]**
2. **In-Place Updates (`update_analysis_type`):**
   - Models with existing analysis instances cannot be deleted (`DELETE` returns `HTTP 423 Locked`). Replace them in-place with `update_analysis_type` (`PUT /iotAnalysisModels/models/{name}` with `Accept: application/vnd.sas.iot.analysis.model+json, application/json, */*` and `If-Match: <ETag>` — handled automatically by `caf_helpers.upload_package`).
   - `update_analysis_type` is a **whole-package replacement, not a merge**. Whenever adding or removing steps on an existing model, increment `"revision_no"` in `spec.json`. Follow with `set_analysis_type_state(name, "active")` to ensure the updated model stays active. **[VERIFIED]**
3. **Live REST Field Spellings & Export Headers (`/iotAnalysisModels/models`):**
   - List JSON fields are spelled `analysisType`, `domainGroup`, and `activeFlag` (not `type`, `keyGroup`, `active`).
   - Raw exports: `Accept: application/zip` downloads the full deployable `.zip`; `Accept: application/vnd.sas.iot.analysis.model.ui+xml` returns raw `input.xml` (plain `application/xml` returns `406`); `POST /iotAnalysisModels/models/{name}/copy` clones an existing type. **[VERIFIED]**

---

## 12. Live Step Execution, Preamble Injection & `steps[0]` Update Semantics

1. **SAS Preamble Parameter Injection:**
   When `POST /iotAnalysis/analyses/{id}/steps/{stepId}/jobs` executes a step, `sas-iot-analysis` matches the step's PostgreSQL `analysis_ins_step_input` rows against the parameters declared in the model's `input.xml` and prepends `%GLOBAL` macro assignments (or exposes them via `%anl_getanalysisattributes(?analysisID)` / `mfgapp.analysis_ins_step_input`). `jobRequest.arguments` is empty (`{"_contextName": "qasComputeContext"}`). If a parameter is missing from `input.xml`, its macro variable injects blank! **[VERIFIED]**
2. **`PUT /iotAnalysis/analyses/{id}` Only Updates `steps[0]`:**
   A critical quirk of `sas-iot-analysis`: `PUT /iotAnalysis/analyses/{id}` only persists `inputParameters` modifications on the **first element (`steps[0]`)** of the `steps` array in the JSON body while leaving all other steps in PostgreSQL intact! Sending all 3 steps in `[step1, step2, step3]` order silently ignores edits to Step 2 and Step 3. Always use `update_analysis_step_parameters_tool` (which sends `{"steps": [target_step]}` as `steps[0]`). **[VERIFIED]**
3. **Job URI Resolution & Mandatory Smoke Test:**
   `POST /iotAnalysis/analyses/{id}/steps/{stepId}/jobs` returns a step summary (`id == stepId`) whose actual compute job URI is in `links[rel='job']` (`/jobExecution/jobs/{uuid}` — handled automatically by `run_analysis_step_and_wait_tool`). Before declaring any CAF work complete:
   - Run every step end-to-end (`run_analysis_step_and_wait_tool`).
   - Inspect both the compute JSON log and redirected `*.log.txt` (`get_iot_analysis_step_log_tool`), confirming **`0` `ERROR:` lines** (note: AIoT's standard Step 1 `%anl_getstab_attributes` may emit benign `errorCode 5710` warning on `PAM_UNIQUE_ID` drop list, while actual `ERROR:` lines in SAS compute must be `0`).
   - Verify all `outputParameters` CAS tables exist and contain expected row counts (`get_castable_data`), and run live QA via `test_iot_step_lookups`, `inspect_iot_step_output`, and `verify_iot_step_rendering` (`status == "pass"` across all sections). **[VERIFIED]**

---

## 13. Rule 14 — No `&amp;` / `&lt;` / `&gt;` / `&quot;` in `*_vaoutput.template`

1. **Exact Failure Signature:** When `POST /iotAnalysis/analyses/{id}/steps/{stepId}/outputs` renders `<STEP_ID>_vaoutput.template`, AIoT's Go backend entity-decodes XML entities inside `outputValue` after Go template substitution (`label="Alert Triage &amp; Diagnosis"` → `label="Alert Triage & Diagnosis"`): **[VERIFIED]**
   - `POST .../outputs` still returns **`HTTP 200`** with raw `&`, `<`, `>`, or `"` inside XML attributes/text.
   - `PUT /reports/reports/{id}/content` rejects the corrupted payload with **`HTTP 400 errorCode 10759`** (`xml.etree.ElementTree.ParseError`).
   - The AIoT Visual Analytics viewer displays **`"Insufficient information to fulfill the request."`** with browser console XML errors and **`0` `/reportData/` requests**.
2. **Non-Negotiable Rule:** Never use `&amp;`, `&lt;`, `&gt;`, or `&quot;` anywhere in `*_vaoutput.template` labels, titles, descriptions, or attributes (use plain words: `and`, `lt`, `gt`, or omit quotes). Only `&apos;` inside `<Expression>` unescapes safely to `'`.
3. **Two-Layer Guard:** `validate_analysis_type_spec` (`va_template_unsafe_entity` + `va_template_simulated_parse`) blocks unsafe entities before deployment (`deploy_local_analysis_type_package`), and `inspect_iot_step_output` + `verify_iot_step_rendering` verify the live hydrated XML and rendered SVGs across every section. → See `references/va_output_templates.md` §5 and `sas-va` (`references/bird_xml_hardening.md`). **[VERIFIED]**

---

## 14. Rule 15 — Single-Select Key Integrity, `errorCode 76250` Backfill & Post-Update Stale-Analysis Lifecycle

1. **Single-Select Key Integrity:** Never store comma-separated multi-asset strings (e.g., `"IDCP_CH18A,IDCP_CH18B"`) inside a `SINGLESELECT` or `DROPDOWN` parameter (`SM_ASSET_VARIABLE`, `SCORE_ASSET_VARIABLE`, `TARGETVAR`). Downstream `CASTABLE` lookups interpolate `where="PAM_ASSET_ID='IDCP_CH18A,IDCP_CH18B'"` — returning `0` rows and silently wiping `INPUTVARS`, `TARGETVAR`, and `STABLE_PERIOD` on step open! Both `update_analysis_step_parameters_tool` (`strict_single_select=True`) and `test_iot_step_lookups` enforce this invariant. **[VERIFIED]**
2. **Required-Parameter Backfill on Model Upgrades (`HTTP 400 errorCode 76250`):** When an upgraded CAF adds a new `required: true` parameter to an existing step, calling `PUT /iotAnalysis/analyses/{id}` on older instances fails with `HTTP 400 errorCode 76250` (*"One or more required input parameter is missing"*). `update_analysis_step_parameters_tool` (`backfill_required_defaults=True`) automatically reads the model's `ui+xml`, backfills missing required parameters from `<DefaultValues>`, and retries the `PUT` cleanly. **[VERIFIED]**
3. **Post-Update Stale-Analysis Rerun Lifecycle:** Updating an active analysis type via `deploy_local_analysis_type_package` / `update_analysis_type` advances `model.modifiedTimeStamp` ahead of every existing analysis's `modifiedTimeStamp`, triggering the UI warning banner `"The analysis type has been modified after the analysis was run."` on every instance. Always complete every active model rollout with: **[VERIFIED]**
   - `audit_iot_folder_analyses(folder_id="<uuid>", check_outputs=True, check_lookups=True)` to inventory stale/unhealthy analyses.
   - `rerun_iot_analyses_batch(folder_id="<uuid>", only_stale=True, start_step=1, max_concurrency=5, verify_outputs=True)` to rerun `Step 1 → N` in strict model step order and confirm `0` stale analyses, `0` log errors, and valid live output XML across the folder.

---

## 15. Rule 16 — Mandatory Object Enlarge / Reduce (`⤢` / `⤡`) Controls on Every CAF Visual

Every primary visual object (`<Graph>` or `<Table>`, excluding supplemental/hidden tables and layout containers) in a CAF step's `*_vaoutput.template` **must** be enlargeable and reducible back using the standard CAF / SAS Visual Analytics maximize/restore icon (`⤢` / `⤡`) in the upper-right corner of the object. Reports freshly exported from `create_report` + `templatize_va_report` omit the required chrome by default (leaving `<Stylesheet><![CDATA[]]></Stylesheet>` empty, `theme="light2025"`, no `loadedFromXML`, and `isAutoLabel=true`), which suppresses or clips the upper-right Enlarge/Reduce icon in the embedded AIoT viewer! **[VERIFIED]**

Always apply this **6-point Object Enlarge/Reduce Hardening Checklist** to every `*_vaoutput.template` before building the `.zip`:

1. **`loadedFromXML` Report Property:** Inside `<Properties>`, include `<Property key="loadedFromXML">true</Property>` so AIoT's embedded Visual Analytics viewer activates full interactive object chrome and hover action bars.
2. **Active AIoT Report Theme:** Inside `<MediaSchemes><MediaScheme name="ms1">`, replace any hardcoded theme (e.g., `theme="light2025"`) with `<BaseStylesheetResource theme="{{.REPORT_THEME}}"/>`.
3. **Explicit `.ReportElementContainer` Padding for Every Primary Visual:** Never leave `<Stylesheet><![CDATA[]]></Stylesheet>` empty. Emit `#veXX .ReportElementContainer { padding: 7px; }` for **every** primary `<Graph>` and `<Table>` `name="veXX"` across every `<Section>` (omit supplemental `<Table>` IDs and `<VisualContainer>` IDs).
4. **Dedicated Non-Auto Title Bar & Clean Label:** On every primary visual (`<Graph>` / `<Table>`), set `<Property key="isAutoLabel">false</Property>`, a clean human-readable `label="..."` (no auto-generated `"Dual axis time - DATETIME 1"` labels and no `&amp;` entities per Rule 14), and `<Title auto="false"><P><Span>...</Span></P></Title>` so Visual Analytics always renders the header bar where the upper-right `⤢` / `⤡` icon docks.
5. **Standard `<Header>` Element:** Use plain `<Header>` (strip `location="top"` emitted by `create_report`).
6. **Child-Matched `<Weights>`:** Ensure every `<ResponsiveLayout>` inside `<Section><Body><MediaContainer>` and `<Container>` declares exact `<Weight value="...%"/>` entries matching its child count across `mt5`, `mt4`, and `mt3` (summing to `100%`). → See `references/va_output_templates.md` §6 for the exact BIRD XML snippet, and validate statically against `va_enlarge_controls_missing`, `va_cross_ds_mapping_missing`, and `va_table_filter_col_missing`. **[VERIFIED]**

---

## 16. Standalone Dashboard / No-Data-Selection CAF Pattern (`dataSelectionRequired="false"`)

When delivering a cross-plant, governance, or executive Visual Analytics report inside AIoT (such as `FLEET_CMD`, `WCBM_GOV`, or `EFX_*`), **never** drop a standalone VA report directly into an AIoT project folder. Instead, wrap it as a **1-step Generation 2 CAF** with `"data_selection_required": false`: **[VERIFIED]**

1. **Model Configuration (`spec.json`):**
   - Set `"data_selection_required": false`, `"type": "CUSTOM"`, `"key_group": "ASSET"` (or target domain), and a unique `"order_no"` (e.g., `FLEET_CMD` uses `29`, avoiding collisions with `SPECTROGRAM=27` and `Exploration_Pro=28`).
   - Provide lightweight runtime toggles (e.g., `REBUILD_ROLLUP` checkbox, optional `PRIMARY_PREFIX` text input, `PRUNE_ORPHANS` checkbox) — zero `STABLEPERIOD` or `RESTAPI` Data Selection lookups required.
2. **Generation 2 Table Length Budget (`gen2_table_name_too_long`):**
   - `%afi_caf_postprocess` promotes `work.<TBL>` to `QASAnlOut.<NAME>_<TBL>_<8HEX>`. Keep `len(NAME) + 1 + len(TBL) + 9 <= 32` (validated statically as a blocking error by `gen2_table_name_too_long`).
3. **Creating Instances via MCP (`create_iot_analysis_tool`):**
   - Pass `data_selection_id=None` cleanly: `create_iot_analysis_tool(name="QC_Fleet_Anomaly_Command_Center", model_name="FLEET_CMD", data_selection_id=None, folder_id="<project-folder-uuid>")`.
4. **Hardened Multi-Page BIRD XML (`FLEET_CMD_1_vaoutput.template`):**
   - Apply Rule 14 (no `&amp;`/`&lt;`/`&gt;`/`&quot;`), Rule 16 (6-point Enlarge/Reduce `⤢`/`⤡` chrome via `va_enlarge_controls_missing`), explicit `<InternalDataSourceMapping>` (`va_cross_ds_mapping_missing`), and visible/hidden `<Table>` filter columns in `<Axis type="column">` + `<Columns>` (`va_table_filter_col_missing`).

---

## 17. AIoT Project Folder Hygiene (`iot-analysis-api-icu.type.*.msg`)

When AIoT's browser UI opens a project folder, it issues `POST /iotAnalysis/folderMembers` with `{"resources": ["<folder_id>"]}`: **[VERIFIED]**

1. **Never Add `/dataSelection/` or `/reports/` Objects to AIoT Project Folders:**
   - Adding a Data Selection reference or a standalone VA report into an AIoT project folder causes `POST /iotAnalysis/folderMembers` to emit broken UI rows whose `displayType` is `iot-analysis-api-icu.type.dataselection.msg` or `iot-analysis-api-icu.type.report.msg`.
   - Data Selections belong strictly as `type="child"` items in `My Folder` (`@myFolder`); AIoT automatically links and surfaces them under `Type = Data Selection` via `analysis.dataSelectionId`.
   - `add_folder_member_tool` emits an explicit guardrail warning whenever targeting a non-`@myFolder` folder with `/dataSelection/` or `/reports/` URIs.
2. **Detecting & Remediating Broken ICU Entries:**
   - Run `audit_iot_folder_analyses(folder_id="<uuid>")` — it queries `POST /iotAnalysis/folderMembers` and returns `broken_icu_members` (with `broken_icu_count` and per-item remediation hints).
   - Remove stray Data Selection references with `remove_folder_member_tool(folder_id, member_id)`.
   - **Never `DELETE` a `type="child"` VA report** to move it — relocate standalone VA reports safely to `My Folder` (`@myFolder` or its UUID) via `move_folder_member_tool(src_folder_id, member_id, target_folder_id)` (atomic `GET` + `PUT` with `If-Match`), and wrap the dashboard in a 1-step `dataSelectionRequired="false"` CAF inside the AIoT project folder.

---

## 18. References

- Deep-dive topics in this domain: `references/aiot_platform_and_etl.md`, `references/anomaly_caf_design_and_patterns.md`, `references/ui_lookups_and_interactions.md`, `references/sas_cas_plumbing.md`, `references/va_output_templates.md`, `references/troubleshooting.md`, `references/case_study_isolation_forest.md`.
- Companion skills: `sas-anomaly` (`read_knowledge_topic(domain="anomaly", topic="SKILL")`) and `sas-va` (`read_knowledge_topic(domain="va", topic="SKILL")`).
- Boilerplate templates: `templates/build_package.py`, `templates/gen2_single_step_skeleton.sas`, `templates/multistep_stableperiod_time_filter.sas`.
- Official SAS Docs: [Working with Custom Analysis Types](https://go.documentation.sas.com/doc/en/aniotcdc/default/aniotcat/titlepage.htm) | [SpEL Reference](https://docs.spring.io/spring-framework/reference/core/expressions.html) | [Go `text/template`](https://pkg.go.dev/text/template).
