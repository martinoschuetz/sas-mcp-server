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
2. **Phase B — Idempotent Atomic Rollup Rebuilder (`_rebuild_fleet_rollup`):**
   - Scans `table.tableInfo` and `table.fileInfo` in `QASAnlOut` to discover every `FLEET_STG_A_*` and `FLEET_STG_E_*` (auto-loading any evicted `.sashdat` files into CAS).
   - Unions and deduplicates:
     - **`QASAnlOut.FLEET_ASSET_STATUS`** keyed on `(ANALYSIS_ID, PAM_ASSET_ID)` (keeping latest `LAST_SCORED_DT`).
     - **`QASAnlOut.FLEET_EPISODES_ALL`** keyed on `(ANALYSIS_ID, PAM_ASSET_ID, EPISODE_ID)` (excluding `SEVERITY_LBL = 'CLEAN'`, defaulting missing `OPERATOR_VERDICT` to `'Pending Triage'`, deriving `EVENT_DATE = datepart(START_DT)`).
   - **Canonical Single-Primary-Per-Asset Deduplication (`IS_PRIMARY_PORTFOLIO`):** When both a train/benchmark analysis and an exploratory/ad-hoc analysis score the same asset, rank eligible portfolio analyses deterministically per `PAM_ASSET_ID` (canonical tier → `WORST_SEVERITY_RANK` → `OPEN_EPISODES` → `MAX_P_ENS`) and mark exactly one row per asset `IS_PRIMARY_PORTFOLIO = 'Y'` (propagated onto `FLEET_EPISODES_ALL`). Fleet KPIs filter `IS_PRIMARY_PORTFOLIO = 'Y'` so no asset is double-counted!
   - Atomically `droptable` → `load ... promote` → `save ... replace` both master tables in `QASAnlOut`.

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

## 2. Cross-Plant Fleet Anomaly Command Center (VA Dashboard Architecture)

Bind a standalone SAS Visual Analytics report (e.g., `QC_Fleet_Anomaly_Command_Center`) directly to `QASAnlOut.FLEET_ASSET_STATUS` and `QASAnlOut.FLEET_EPISODES_ALL` (filtered to `IS_PRIMARY_PORTFOLIO = 'Y'`):

1. **Page 1 — Executive Fleet Health & Plant Triage:**
   - Top KPI tiles: Total Monitored Assets, Assets in Alarm/Warning, Open Unreviewed Episodes, Mean `ACTIVE_SETTLED_PCT`, and Feedback Coverage (`FEEDBACK_COUNT`).
   - Plant / `SUB_GROUP` / `ASSET_TYPE` interactive filters + severity-colored Asset Status table showing `PAM_ASSET_ID_DESC`, `WORST_SEVERITY`, `MAX_P_ENS`, `TOP_PATTERN_PLAIN`, `TOP_BROKEN_EDGE_DESC`, `SUGGESTED_CHECK`, and `BASELINE_QUALITY_MSG`.
2. **Page 2 — Active Episode Triage & Root-Cause Queue:**
   - Ranked episode queue from `FLEET_EPISODES_ALL` filtered by `PLANT`, `SEVERITY_LBL`, `OPERATOR_VERDICT`, and `EVENT_DATE`.
   - Highlights `PATTERN_PLAIN` (`F1`–`F6`), broken sensor link (`BROKEN_EDGE_DESC`), and `SUGGESTED_CHECK` so shift engineers prioritize maintenance work orders immediately.
3. **Page 3 — Baseline Health & Model Governance Audit:**
   - Tracks `BASELINE_QUALITY_MSG`, `ACTIVE_SETTLED_PCT`, `LAST_SCORED_DT`, and `OPERATOR_VERDICT` progress across all fleet analyses to catch stale runs or degraded baselines early.
4. **Post-Refresh QA:** After rebuilding `FLEET_ASSET_STATUS` and `FLEET_EPISODES_ALL`, always run `verify_report_rendering(report_id="<uuid>", sections="all")` to verify every page renders cleanly with zero VA error banners.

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
