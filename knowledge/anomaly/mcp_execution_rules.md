# Industrial Anomaly Detection — End-to-End MCP Execution Rules

Authoritative operational playbook for building, calibrating, deploying, and verifying industrial time-series anomaly detection analyses on SAS Viya / SAS Analytics for IoT (AIoT) via `sas-viya-mcp`.

Evidence tags:
- **[VERIFIED]**: Proven on live SAS Viya 2026.08 AIoT deployments (8-worker CAS grid, 42+ production analyses across multi-plant chillers and cooling towers).
- **[RESEARCH]**: Grounded in Wenig, Schmidl & Papenbrock (2024), Wu & Keogh (2021), Deng & Hooi (2021), and KU Leuven `SSDO` (Vercruyssen, Meert & Davis).

---

## 0. Critical Rules (Read First)

1. **Always Separate Data Selection Scoping from Fleet Aggregation:** Scope each Data Selection to a tight, homogeneous equipment cohort (e.g., 1 chiller train or 2–4 sister cooling towers with shared sensor topology) so Step 1 transpose tables stay compact (`< 200k` rows) and `STABLE_PERIOD` inspection is responsive. Aggregate across plants afterwards via `QASAnlOut.FLEET_ASSET_STATUS` and `QASAnlOut.FLEET_EPISODES_ALL`. **[VERIFIED]**
2. **Never Train or Score Un-Gated Start/Stop Transients:** Equipment cycling between `OFF`, `STARTUP`, and `RUN_STEADY` creates massive multimodal variance that masks subtle in-service faults. Gate every model on steady-state operating tags (`RUN_STEADY`, `HMI`, or `FAN_ST >= 0.5`) plus post-startup settling samples. **[VERIFIED]**
3. **Never Bypass `VARSCREEN` or Baseline Health Audit:** Elapsed-time counters (`RH_HRS`, `|corr(x, DATETIME)| >= 0.90`), flat setpoints (`STABLE_RANGE <= 0`), and binary status flags destroy covariance and kernel boundaries. Contaminated `STABLE_PERIOD` windows (`>4-sigma` excursions inside training) blind thresholds silently. **[VERIFIED]**
4. **Never Leave Stale Analyses After a CAF Model Upgrade:** Updating an active analysis type (`PUT /iotAnalysisModels/models/{name}`) bumps `model.modifiedTimeStamp` past every existing analysis's `modifiedTimeStamp`, displaying `"The analysis type has been modified after the analysis was run."` in the UI until rerun. Always finish with `audit_iot_folder_analyses` → `rerun_iot_analyses_batch`. **[VERIFIED]**
5. **Never Skip Live Rendering & Lookup QA:** Local XML validation alone cannot catch AIoT's live `POST .../outputs` entity unescaping or `/possibleValues` key mismatches. Always verify via `test_iot_step_lookups`, `inspect_iot_step_output`, and `verify_iot_step_rendering` / `verify_report_rendering`. **[VERIFIED]**

---

## 1. Stage 1 — Data Selection Coverage Minimization & Topology Check

1. **Inspect Available Assets & Tags First:** Use `list_data_selections_tool` + `get_data_selection_details` (or `query_data` on `QASMartStore.DEVICES` / `TAG_DIM`) to verify:
   - Exact asset IDs (`PAM_ASSET_ID`) and human-readable descriptions (`DEVICE_DESC`).
   - Exact tag coverage per asset, timestamp range, sampling cadence (e.g., 5-minute `MEAN` aggregation), and whether operating-state tags (`RUN_STEADY`, `HMI`, `FAN_ST`) exist.
2. **Keep Cohort Sizes Bounded:** Prefer **1–6 homogeneous assets per Data Selection** (same asset class, e.g., centrifugal chillers vs. cooling tower cells). Mixing chillers and cooling towers in one Data Selection creates sparse transposed matrices with structural missingness.
3. **Enforce Single-Asset Selection Integrity:** Every anomaly CAF's `SM_ASSET_VARIABLE` (`SINGLESELECT`) and `SCORE_ASSET_VARIABLE` (`DROPDOWN`) holds **one asset key** (`IDCP_CH18B`), never a comma-separated list (`IDCP_CH18A,IDCP_CH18B`). Storing comma-separated strings in a single-select control breaks downstream `where="PAM_ASSET_ID='...'"` lookups and wipes `INPUTVARS`/`TARGETVAR`/`STABLE_PERIOD` on step open. **[VERIFIED]**

---

## 2. Stage 2 — Operating-State Gating & Post-Startup Settling

Before computing `VARSCREEN`, `STDSTAT`, or fitting any detector: **[VERIFIED]**

1. **Detect Operating-State Columns Automatically:** Inspect transposed columns for canonical active-state indicators in priority order:
   - `RUN_STEADY` (`>= 0.5` indicates already-settled steady operation).
   - `HMI` (chiller/equipment run command/status `>= 0.5`).
   - `FAN_ST` (cooling-tower fan running status `>= 0.5`).
   - Fallback when no discrete status tag exists: active load proxy (e.g., `PWR_KW > min_active_kw` or `CHWFR_GPM > min_flow`).
2. **Apply Post-Startup Settling Mask:** When gating via raw `HMI` or `FAN_ST` (rather than pre-computed `RUN_STEADY`), exclude the first $k_{\text{settle}}$ consecutive active samples after each `0 -> 1` transition (e.g., `3–6` intervals at 5-minute cadence = `15–30` minutes) so thermal inertia ramps do not inflate baseline variance or trigger startup false alarms.
3. **Exclude Gating Flags from Behavioral Model Inputs:** Keep `RUN_STEADY`, `HMI`, and `FAN_ST` strictly as gating columns — never feed binary `0/1` status flags into `SVDD`, `ROBUST_PCA`, `MTS`, or `AUTOENCODER` behavioral inputs.

---

## 3. Stage 3 — Pre-Training `VARSCREEN` Filtering

Run automated in-CAS variable screening (`simple.correlation` + `simple.summary`) before fitting any anomaly detector: **[VERIFIED]**

| Check | Rule / Threshold | Action | Rationale |
| :--- | :--- | :--- | :--- |
| **Elapsed-Time / Monotone Counter** | `abs(corr(x, DATETIME)) >= 0.90` | `DROP` | Odometers (e.g., `RH_HRS`, `|r| = 0.957`) monotonically leave the training range and pin out-of-window scores at ceiling. |
| **Constant / Degenerate Baseline** | `STABLE_RANGE <= 0` or `SD <= 1e-12` | `DROP` | Zero-variance tags (e.g., constant setpoint `TSP_DEGC = 4.0`) produce division-by-zero in z-scoring and singular covariance matrices. |
| **Binary / Discrete Status Tag** | `N_UNIQUE <= 2` or name in `('RUN_STEADY','HMI','FAN_ST')` | `DROP` | Binary indicators distort continuous distance kernels and belong in operating-state gating, not behavioral scoring. |
| **Excessive Missingness** | Missing rate `> 50%` in active baseline | `DROP` | Prevents listwise deletion from collapsing training sample size. |
| **Low Baseline Span Coverage** | `STABLE_COVER < 0.25` (baseline span vs. full span) | `WARN` only | Do **not** auto-drop: healthy sensors often experience wide real fault transients outside `STABLE_PERIOD`. |
| **Collinear Duplicates (Covariance Models)** | `|r| >= COLLIN_R2_THRESH` / `PROC VARCLUS` | Prune for covariance/graph learners | Retain for `UNIVARIATE_MAXAFTER`, prune collinear clones before `MTS`/`ROBUST_PCA`/`GMM` to avoid singular inversions. |
| **Minimum Feature Floor** | `SCREEN_MIN_KEEP = 2` | Guardrail | Never drop below 2 surviving behavioral features if enough non-constant sensors exist. |

Always persist `<PREFIX>_VARSCREEN_<id>` in `QASAnlOut` and reload `where DECISION not like 'DROP%'` in Step 3 so training and scoring use the **exact same feature list**.

---

## 4. Stage 4 — Baseline Health Audit (`BASELINE_STATUS`)

Before accepting any model's calibrated threshold, audit the selected `STABLE_PERIOD` (or full-history fallback when unsupervised) and publish `<PREFIX>_BASE_AUDIT_<id>` + `BASELINE_QUALITY_MSG`: **[VERIFIED]**

1. **Settled-Active Coverage Check:** Measure `ACTIVE_SETTLED_PCT` (share of baseline timestamps that pass operating-state gating + settling) and total settled rows `N_SETTLED`. Flag `WARN` if settled rows are sparse or cover too short a calendar span to represent diurnal/ambient variation.
2. **`>4-Sigma` Robust Excursion Check:** Compute robust baseline location (`median`) and scale (`1.4826 * MAD`) per surviving behavioral sensor inside `STABLE_PERIOD`, and count timestamps where `|z_robust| > 4.0` (excursion fraction).
   - **`PASS`:** Sufficient settled samples and low `>4-sigma` excursion rate; baseline is clean for threshold calibration.
   - **`WARN`:** Elevated `>4-sigma` excursions inside `STABLE_PERIOD` (indicating an unlabeled fault, maintenance spike, or un-gated transient inside the chosen training window) or low settled coverage. Surface `BASELINE_QUALITY_MSG` prominently on the VA Summary tab so engineers tighten `STABLE_PERIOD` before trusting production alerts.
   - **`FAIL`:** Zero settled rows or `< SCREEN_MIN_KEEP` valid sensors — halt gracefully with an actionable diagnostic message rather than emitting bogus `0`/`1` scores.

---

## 5. Stage 5 — Model Training, Frozen Calibration & Holdout Scoring

1. **Choose the Right Model:** Default to **`ANOMALY_ENSEMBLE`** for production monitoring and cross-plant fleets; add targeted specialist views (`ROBUST_PCA`, `SENSOR_GRAPH_GDN`, `GMM_REGIME`, `KT_MWPCA`, `SVDD_ASSET`, `ISOLATION_FOREST`, `AUTOENCODER`, `UNIVARIATE_BASE`) when diagnosing specific fault physics. → See [`references/model_taxonomy.md`](references/model_taxonomy.md).
2. **Freeze Step 2 Calibration Artifacts:** Persist into `QASAnlOut` (uppercase, `<= 32` chars, ending strictly with `_&g_instance_nm`):
   - `VARSCREEN` (surviving features), `STDSTAT` (baseline `LOCATION`/`SCALE`), `POTCAL` / `THRESH_*` / `DMAX_*` (frozen threshold & scaling ceiling), `WARN_RUNLEN` (minimum consecutive samples before escalating `Watch` → `Warning`/`Alarm`), and per-asset `ASTORE` / scoring code tables.
3. **Human-Readable Operator UX Enrichment:** Run `%_clean_tags_desc`, `%_enrich_asset_desc`, and `%_apply_cas_col_labels` in Step 1 (`templates/clean_tags_and_asset_desc.sas`), and emit `DEFAULT_ASSET_DESC` + `TOP_GLOBAL_VAR` (Step 2) and `DEFAULT_ASSET_SCO_DESC` + `TOP_GLOBAL_VAR_SCO` (Step 3). → See [`references/operator_ux_contract.md`](references/operator_ux_contract.md).
4. **Holdout Scoring (Step 3):** Filter Step 3 by `PAM_ASSET_ID` and `SCORE_PERIOD` **before** standardising/joining (`8x` speedup), apply Step 2's frozen `STDSTAT` (`method=in(...)`) and frozen `THRESH_*` / `DMAX_*` / `POTCAL`, and never recompute control limits on the scoring window. **[VERIFIED]**

---

## 6. Stage 6 — Step 4 `SSDO` Active Operator Feedback Loop

For `ANOMALY_ENSEMBLE` (4-step production workflow): **[VERIFIED]**
1. Review top-ranked consolidated episodes (`ENS_EP_UI_<id>`, ranked by $A(E_\ell) = 0.6 \max P_{\text{ens}} + 0.4 \max U_{\text{disagree}}$).
2. Assign three-way operator verdicts in Step 4 (`ANOMALY_ENSEMBLE_4`):
   - **`FAULT_EPISODES` (`+1`):** Confirmed physical fault → boosts accurate engines via multiplicative Hedge re-weighting and places positive `SSDO` RBF attractors.
   - **`NOISE_EPISODES` (`0`):** Telemetry/sensor glitch → masked without distorting healthy thermodynamics.
   - **`NOVEL_EPISODES` (`-1`):** Verified new normal operating mode → suppressed via negative `SSDO` RBF prototypes while preserving the **Novelty Reject Option** ($\eta < 0.15$) for unseen anomalies.
3. Persist verdicts durably in `QASAnlOut.ANOM_FDBK_<KEY8>.sashdat` (deduplicated per `(PAM_ASSET_ID, DATETIME)` before re-ingesting into Step 2/3) and optionally export the Champion `ENS_SSDO_<KEY8>_AST_<id>` `ASTORE`. → See [`references/fleet_rollup_and_ssdo.md`](references/fleet_rollup_and_ssdo.md).

---

## 7. Stage 7 — Fleet Command Center Rollup

1. **Lock-Free Per-Instance Staging:** Never write concurrently from parallel AIoT Step 2/3 jobs into a shared `FLEET_ASSET_STATUS` table (causes CAS lock/promotion races). Have each ensemble run emit its own per-instance staging tables `QASAnlOut.FLEET_STG_A_<8hex>` and `QASAnlOut.FLEET_STG_E_<8hex>` (saved as `.sashdat`). **[VERIFIED]**
2. **Client-Agnostic Atomic Rollup & 1-Step `FLEET_CMD` CAF:** Run the idempotent rollup rebuilder (via `FLEET_CMD` Step 1 `REBUILD_ROLLUP=true`, `PRUNE_ORPHANS=true`, `PRIMARY_PREFIX=BM`, or dynamic batch trigger) after batch runs to prune deleted-analysis staging tables, deduplicate `(ANALYSIS_ID, PAM_ASSET_ID)` using Tier 1 `PRIMARY_PREFIX` + Tier 2 recency/severity fallback (`IS_PRIMARY_PORTFOLIO = 'Y'`), and atomically promote + save `QASAnlOut.FLEET_ASSET_STATUS` and `QASAnlOut.FLEET_EPISODES_ALL` feeding the 3-page `FLEET_CMD` Visual Analytics dashboard. → See [`references/fleet_rollup_and_ssdo.md`](references/fleet_rollup_and_ssdo.md).

---

## 8. Stage 8 — Mandatory Live QA Verification via MCP Tools

Never mark an anomaly deployment or model upgrade complete until **all five** live MCP checks pass: **[VERIFIED]**

1. **Package Deployment & Validation:**
   - `deploy_local_analysis_type_package(path="...", mode="auto", activate=True)` — confirms `0` static blocking errors (including `&amp;` XML entity trap, `gen2_table_name_too_long`, and `RESOLVEONUI` checks) and active model state.
2. **Folder-Wide Health, ICU Hygiene & Staleness Audit:**
   - `audit_iot_folder_analyses(folder_id="<folder-uuid>", check_outputs=True, check_lookups=True)` — surfaces every stale analysis (`analysis.modifiedTimeStamp < model.modifiedTimeStamp`), non-completed step, missing required param (`errorCode 76250`), malformed output XML, broken lookup, and `broken_icu_members` (`iot-analysis-api-icu.type.*.msg` stray Data Selections or standalone VA reports; remediate via `remove_folder_member_tool` / `move_folder_member_tool`).
3. **Bounded Wave Rerun for Stale/Failed Analyses:**
   - `rerun_iot_analyses_batch(folder_id="<folder-uuid>", only_stale=True, start_step=1, max_concurrency=5, verify_outputs=True)` — executes `Step 1 → N` in strict model step order, scans compute logs for `ERROR:`, and clears every `"The analysis type has been modified after the analysis was run."` banner.
4. **Per-Analysis Browser Lookup & Live Output Verification:**
   - `test_iot_step_lookups(analysis_id="<uuid>")` — verifies `100%` key retention on `SINGLESELECT`/`MULTISELECT`/`DROPDOWN`, `0` comma-separated single-select corruptions, and resolved `STABLEPERIOD` metadata.
   - `inspect_iot_step_output(analysis_id="<uuid>", step_id="<step-uuid>", check_cas_schema=True)` — confirms valid live `POST .../outputs` BIRD XML, `0` unresolved `{{.` / `<no value>` tokens, and every referenced CAS table/column exists with `row_count > 0`.
   - `verify_iot_step_rendering(analysis_id="<uuid>", step_id="<step-uuid>")` — renders **every `<Section>`** through Visual Analytics `/reportImages/jobs`, scans every SVG for VA error banners (`Insufficient information`, `Cannot display`, `Unable to`, `No data`, `Error`), and automatically cleans up the transient report.
5. **Fleet Command Center Report QA:**
   - `verify_report_rendering(report_id="<fleet-va-report-uuid>", sections="all")` — confirms `status="pass"` across all Fleet Command Center pages after rollup refresh.
