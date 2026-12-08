# Fleet Rollup Architecture, Command Center & Step 4 `SSDO` Feedback

Production pattern for scaling single-analysis anomaly models (`ANOMALY_ENSEMBLE`) across multi-plant fleets (dozens of chillers, cooling towers, pumps, and trains) without CAS lock contention, while closing the human-in-the-loop feedback cycle.

---

## 1. Lock-Free Multi-Asset Rollup (`FLEET_ASSET_STATUS` & `FLEET_EPISODES_ALL`)

### Why Direct Shared-Table Writes Fail in Parallel Batches
When running 4–8 `ANOMALY_ENSEMBLE` analyses concurrently (e.g., via `rerun_iot_analyses_batch`), having each Step 2/3 job directly `dropTable` + `promote` a single shared `QASAnlOut.FLEET_ASSET_STATUS` table causes race conditions, dropped rows, and CAS table-lock errors.

### Canonical Two-Phase Lock-Free Pattern (`[VERIFIED]`)
1. **Phase A — Per-Instance Staging (Inside `ANOMALY_ENSEMBLE` Step 2/3):**
   - Each analysis instance writes strictly to its own 8-hex-suffixed staging tables in `QASAnlOut` (promoted + saved as `.sashdat`):
     - `QASAnlOut.FLEET_STG_A_<8hex>` — 1 row per `(ANALYSIS_ID, PAM_ASSET_ID)` asset status summary.
     - `QASAnlOut.FLEET_STG_E_<8hex>` — 1 row per `(ANALYSIS_ID, PAM_ASSET_ID, EPISODE_ID)` non-`CLEAN` anomaly episode.
   - Zero cross-analysis contention; safe at arbitrary wave concurrency.
2. **Phase B — Client-Agnostic Atomic Rollup Rebuilder (`FLEET_CMD_1` & `%_publish_fleet_rollup`):**
   - **Orphan Staging-Table Pruning (`PRUNE_ORPHANS`, default `true`):** Before unioning `FLEET_STG_A_<8hex>` / `FLEET_STG_E_<8hex>` (auto-loading any evicted `.sashdat` files into CAS), query live analysis IDs via `GET /iotAnalysis/analyses?limit=1000` (via `SAS_URL_SERVICE_TEMPLATE` → `sas-iot-analysis`, with fail-safe fallback to `mfgapp.analysis_ins`) and filter/prune staging rows whose `ANALYSIS_ID` no longer exists (skipping pruning fail-safe if neither source returns rows). Deleted test runs never leave zombie rows in the Command Center.
   - **Union & Deduplicate:**
     - **`QASAnlOut.FLEET_ASSET_STATUS`** keyed on `(ANALYSIS_ID, PAM_ASSET_ID)` (keeping latest `LAST_SCORED_DT`).
     - **`QASAnlOut.FLEET_EPISODES_ALL`** keyed on `(ANALYSIS_ID, PAM_ASSET_ID, EPISODE_ID)` (excluding `SEVERITY_LBL = 'CLEAN'`, defaulting missing `OPERATOR_VERDICT` to `'Pending Triage'`, deriving `EVENT_DATE = datepart(START_DT)`).
   - **Client-Agnostic Single-Primary-Per-Asset Deduplication (`PRIMARY_PREFIX` + Recency Fallback):** Never hardcode client analysis names! Rank live rows per `PAM_ASSET_ID` in two tiers:
     1. **Tier 1 (`_canon_tier = 1`):** `ANALYSIS_NAME` starts with `upcase(strip(PRIMARY_PREFIX))` (default `BM`, matching `BM01_...`..`BM10_...`; set blank for pure recency across all runs). Do **not** honor legacy `IS_PRIMARY_PORTFOLIO='Y'` flags stored in older staging tables, which would override `PRIMARY_PREFIX`.
     2. **Tier 2 fallback (`_canon_tier = 2`):** All other live staging rows for that `PAM_ASSET_ID` (so assets without a `PRIMARY_PREFIX` run—or any new client deployment—still promote their best run automatically).
     - Sort by `PAM_ASSET_ID _canon_tier descending LAST_SCORED_DT descending WORST_SEVERITY_RANK descending OPEN_EPISODES descending MAX_P_ENS ANALYSIS_NAME ANALYSIS_ID`, marking `first.PAM_ASSET_ID` as `IS_PRIMARY_PORTFOLIO = 'Y'` (propagated onto `FLEET_EPISODES_ALL`). Every client asset gets exactly one `IS_PRIMARY_PORTFOLIO = 'Y'` row with zero duplicates!
   - Atomically `droptable` → `load ... promote` → `save ... replace` both master tables in `QASAnlOut`.
   - **Batch Orchestration:** Dynamic batch runners (`run_fleet_ensemble_batch.sas`) query `POST /iotAnalysis/folderMembers` to discover all `ANOMALY_ENSEMBLE` analyses plus `FLEET_CMD`, run Steps `1..3` in pools, and trigger `FLEET_CMD` (`REBUILD_ROLLUP=true`, `PRUNE_ORPHANS=true`) at completion so both shared tables and the CAF dashboard refresh atomically.

### Master Rollup Schemas

**`QASAnlOut.FLEET_ASSET_STATUS`:**
- Identity & Hierarchy: `PLANT`, `SUB_GROUP`, `PAM_ASSET_ID`, `PAM_ASSET_ID_DESC`, `ASSET_TYPE`, `ANALYSIS_ID`, `ANALYSIS_NAME`, `IS_PRIMARY_PORTFOLIO`
- Health & Severity: `LAST_SCORED_DT` (`DATETIME19.`), `WORST_SEVERITY` (`Alarm` / `Warning` / `Watch` / `Clean`), `WORST_SEVERITY_RANK`, `OPEN_EPISODES`, `MAX_P_ENS`, `ACTIVE_SETTLED_PCT`, `FEEDBACK_COUNT`
- Actionable Diagnosis: `TOP_PATTERN_PLAIN`, `TOP_BROKEN_EDGE_DESC`, `SUGGESTED_CHECK`, `BASELINE_QUALITY_MSG`

**`QASAnlOut.FLEET_EPISODES_ALL`:**
- Identity: `PLANT`, `SUB_GROUP`, `PAM_ASSET_ID`, `PAM_ASSET_ID_DESC`, `ASSET_TYPE`, `ANALYSIS_ID`, `ANALYSIS_NAME`, `IS_PRIMARY_PORTFOLIO`, `EPISODE_ID`
- Episode Metrics: `START_DT`, `END_DT`, `EVENT_DATE` (`DATE9.`), `DURATION_H`, `MAX_P_ENS`, `SEVERITY_LBL`
- Root Cause & Triage: `PATTERN_PLAIN`, `BROKEN_EDGE_DESC`, `SUGGESTED_CHECK`, `OPERATOR_VERDICT` (`Pending Triage` / `Confirmed Fault` / `Sensor Noise` / `Verified Novelty`)

---

## 2. Cross-Plant Fleet Anomaly Command Center (`FLEET_CMD` 1-Step CAF Dashboard)

Instead of placing a standalone Visual Analytics report into an AIoT project folder (which creates broken `iot-analysis-api-icu.type.report.msg` rows in `POST /iotAnalysis/folderMembers` — flaggable by `audit_iot_folder_analyses` `broken_icu_members` and remediated via `move_folder_member_tool`), wrap the dashboard as a **1-step Generation 2 CAF (`FLEET_CMD`)** with `dataSelectionRequired="false"` (`order_no=29`, instantiated via `create_iot_analysis_tool(name=..., model_name="FLEET_CMD", data_selection_id=None, folder_id=...)`).

`FLEET_CMD_1.sas` refreshes `QASAnlOut.FLEET_ASSET_STATUS` / `FLEET_EPISODES_ALL` when `REBUILD_ROLLUP=true` (using `PRIMARY_PREFIX` + `PRUNE_ORPHANS`) and publishes `work.STATUS` + `work.EPISODES` (`len(NAME) + 1 + len(TBL) + 9 <= 32`, verified by `gen2_table_name_too_long`) for the 3-page Visual Analytics output (`FLEET_CMD_1_vaoutput.template`, filtered to `IS_PRIMARY_PORTFOLIO = 'Y'`):

1. **Page 1 — Executive Fleet Health & Plant Triage:**
   - Top KPI tiles: Total Monitored Assets, Assets in Alarm/Warning, Open Unreviewed Episodes, Mean `ACTIVE_SETTLED_PCT`, and Feedback Coverage (`FEEDBACK_COUNT`).
   - Plant / `SUB_GROUP` / `ASSET_TYPE` interactive filters + severity-colored Asset Status table showing `PAM_ASSET_ID_DESC`, `WORST_SEVERITY`, `MAX_P_ENS`, `TOP_PATTERN_PLAIN`, `TOP_BROKEN_EDGE_DESC`, `SUGGESTED_CHECK`, and `BASELINE_QUALITY_MSG`.
2. **Page 2 — Active Episode Triage & Root-Cause Queue:**
   - Ranked episode queue from `FLEET_EPISODES_ALL` filtered by `PLANT`, `SEVERITY_LBL`, `OPERATOR_VERDICT`, and `EVENT_DATE`.
   - Highlights `PATTERN_PLAIN` (`F1`–`F6`), broken sensor link (`BROKEN_EDGE_DESC`), and `SUGGESTED_CHECK` so shift engineers prioritize maintenance work orders immediately.
3. **Page 3 — Baseline Health & Model Governance Audit (or Event Cascade Timeline):**
   - Tracks `BASELINE_QUALITY_MSG`, `ACTIVE_SETTLED_PCT`, `LAST_SCORED_DT`, and `OPERATOR_VERDICT` / event cascade progress across all fleet analyses to catch stale runs or degraded baselines early.
4. **BIRD XML & Post-Refresh QA:**
   - Apply Rule 16 Enlarge/Reduce (`⤢`/`⤡`) chrome (`va_enlarge_controls_missing`), explicit cross-datasource `<InternalDataSourceMapping>` (`va_cross_ds_mapping_missing`), and `<Table>` filter columns in `<Axis type="column">` + `<Columns>` (`va_table_filter_col_missing`).
   - After rebuilding `FLEET_ASSET_STATUS` and `FLEET_EPISODES_ALL`, run `verify_iot_step_rendering(analysis_id, step_id)` (or `verify_report_rendering(report_id="<uuid>", sections="all")`) to confirm every section (`0..N-1`) passes with `0` VA error banners.

---

## 3. Step 4 `SSDO` (Semi-Supervised Anomaly Feedback Loop)

`ANOMALY_ENSEMBLE` Step 4 (`ANOMALY_ENSEMBLE_4`) implements KU Leuven **SSDO (Semi-Supervised Detection of Outliers)** with three-way operator semantics: **[VERIFIED]**

1. **Episode Query Ranking (`ENS_EP_UI_<id>`):**
   - Consolidates contiguous alert points into episodes (`TRAIN|EP_xxxx`, `SCORE|EP_xxxx`) ranked by active-learning acquisition score:
     $$A(E_\ell) = 0.6 \max P_{\text{ens}} + 0.4 \max U_{\text{disagree}}$$
   - Prioritizes high-severity and high-disagreement episodes where operator labels yield maximum calibration lift.
2. **Three-Way Verdicts & Durable Ledger (`QASAnlOut.ANOM_FDBK_<KEY8>.sashdat`):**
   - **`+1` Confirmed Fault (`FAULT_EPISODES`):** Increases competence weights $w_m^{(0)} \to w_m^{\text{post}}$ (multiplicative Hedge update) for engines that detected the fault, and places positive `SSDO` RBF attractors ($\psi_+(\mathbf{x}) > 0 \implies P_{\text{post}} \to 1$).
   - **`0` Sensor Noise / Glitch (`NOISE_EPISODES`):** Masks measurement artifacts for Step 1/2 *Noise Accommodation* without distorting healthy thermodynamic baselines.
   - **`-1` Verified Novelty (`NOVEL_EPISODES` or `FDBK_NOVEL_WINDOW`):** Suppresses legitimate new operating modes via negative `SSDO` RBF prototypes ($\psi_-(\mathbf{x}) < 0 \implies P_{\text{post}} \to 0$).
   - **Novelty Reject Option ($\eta < 0.15$):** Far from labeled prototypes, posterior falls back cleanly to the re-weighted unsupervised committee ($P_{\text{post}} = P_{\text{reweight}}$) so **unseen future fault modes are never suppressed**.
3. **Multi-Cycle Deduplication Guardrail:**
   - When Step 2/3 re-ingests `QASAnlOut.ANOM_FDBK_<KEY8>` across multiple feedback cycles, **pre-aggregate and deduplicate by `(PAM_ASSET_ID, DATETIME)`** (`nodupkey`) before joining to telemetry — overlapping episode windows otherwise duplicate timestamps and crash `ktChart.ktMonitor` in CAS!
4. **Champion `ASTORE` Export (`PUBLISH_ASTORE`):**
   - Fits a supervised/semi-supervised Champion `PROC GRADBOOST` `ASTORE` (`ENS_SSDO_<KEY8>_AST_<id>`) on post-`SSDO` scores for downstream ESP / Model Manager deployment (`EXPORT_CAS` or `REGISTER_MM`).
