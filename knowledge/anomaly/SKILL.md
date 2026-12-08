---
name: sas-anomaly
description: >-
  Domain playbook for industrial time-series anomaly detection on SAS Viya and SAS Analytics for IoT (AIoT) via the sas-viya-mcp server. Use when designing, deploying, auditing, or troubleshooting industrial anomaly detection pipelines across chillers, cooling towers, pumps, compressors, and fleet equipment: Data Selection coverage scoping, operating-state gating (RUN_STEADY, HMI, FAN_ST) and post-startup settling, VARSCREEN constant/monotone/elapsed-time filtering, baseline health audits (BASELINE_STATUS, >4-sigma excursion checks), selecting across 10+ anomaly algorithms (ANOMALY_ENSEMBLE, SVDD_ASSET, ISOLATION_FOREST, AUTOENCODER, GMM_REGIME, KT_MWPCA, MTS_SIMPLE, ROBUST_PCA, SENSOR_GRAPH_GDN, UNIVARIATE_BASE, STABILITY_ASSET, SPECTROGRAM, EXPLORATION_PRO), enforcing human-readable Operator-First UX (PAM_ASSET_ID_DESC, TAG_ID_DESC, TOP_GLOBAL_VAR), running Step 4 SSDO feedback loops, or aggregating cross-plant Fleet Anomaly Command Center rollups (FLEET_ASSET_STATUS, FLEET_EPISODES_ALL).
metadata:
  version: "1.1.0"
  source: >-
    SAS Viya 2026.08 AIoT Anomaly Intelligence Suite (10+ production CAF models deployed on 8-worker CAS MPP grid), Qatar Cool multi-plant district cooling program (Chillers & Cooling Towers across WB_P1/P2/P3 and IDCP), Wenig et al. (2024) Multivariate Evaluation Paradox, Wu & Keogh (2021) honest benchmarking, KU Leuven SSDO active feedback, and live MCP QA verification.
  mcp_server: sas-viya-mcp
---

# SAS Analytics for IoT — Industrial Anomaly Detection (`sas-anomaly`)

Production methodology for deploying, calibrating, explaining, and operating **multi-asset industrial time-series anomaly detection** on SAS Viya / SAS Analytics for IoT (AIoT).

Start by reading [`mcp_execution_rules.md`](mcp_execution_rules.md) — industrial anomaly models rarely fail with a SAS syntax error; they fail silently via contaminated baselines, un-gated start/stop transients, elapsed-time odometer leakage (`RH_HRS`), raw tag codes operators cannot read, or stale CAF analyses after model updates.

---

## Non-Negotiable Industrial Anomaly Rules (Summary)

1. **Minimize Data Selection Scope First:** Build tight, equipment-grouped Data Selections (`ASSET`, `TAGS`, `EVENTS`) per plant/train so Step 1 transposes stay fast and `STABLE_PERIOD` windows reflect comparable physics — never dump an entire multi-plant fleet into a single 100-asset Data Selection.
2. **Gate Operating State & Post-Startup Settling:** Always gate training and scoring on steady-state active operation (`RUN_STEADY`, `HMI`, or `FAN_ST >= 0.5`) plus post-startup settling samples so start/stop ramps and idle periods never trigger false alarms or widen thresholds.
3. **Mandatory Pre-Training `VARSCREEN`:** Auto-drop elapsed-time counters/odometers (`|corr(x, DATETIME)| >= 0.90`, e.g., `RH_HRS`), constant/zero-variance training tags (`STABLE_RANGE <= 0`), and binary state flags (`<= 2` unique values, `RUN_STEADY`/`HMI`/`FAN_ST`) while enforcing `SCREEN_MIN_KEEP >= 2`. Persist `VARSCREEN` so Step 3 scores the exact surviving feature set.
4. **Baseline Health Audit Before Trusting Thresholds:** Always evaluate baseline quality (`BASELINE_STATUS`: `PASS` / `WARN` / `FAIL`) inside `STABLE_PERIOD` for `>4-sigma` excursions, low settled-active coverage, and missingness — a contaminated baseline blinds every detector downstream.
5. **Never Trust a Single Learner (Pair `MAX_AFTER` + `CoMuT` Correlation Views):** Per Wenig et al. (2024), univariate `MAX_AFTER` beats complex multivariate models on single-sensor faults (`n = 1`) yet collapses on pure cross-channel correlation breaks (`CoMuT`, `n >= 2`). Use **`ANOMALY_ENSEMBLE`** as the production champion to fuse 7–8 orthogonal CAS engines with `POT-GPD` calibration and fault isolation (`0%` crash rate).
6. **Freeze Everything from Step 2 into Step 3:** Persist `VARSCREEN`, `STDSTAT` (`LOCATION`/`SCALE`), frozen baseline thresholds (`THRESH_*`), scaling ceilings (`DMAX_*`), and `WARN_RUNLEN` from Step 2 into Step 3. Never re-standardise or recompute thresholds on the Step 3 scoring window.
7. **Reject Point-Adjustment (`PA-F1`) Benchmarks:** Evaluate detectors honestly using Episode Count, Alerts/Week, `VUS-PR` / `CONSENSUS_VUS_EST`, Single-Arity Lift, Unique `CoMuT` Catches, and Unique Multivariate Value-Add % against a trivial Rolling-SD / IQR baseline (Wu & Keogh 2021).
8. **Enforce the Operator-First Human-Readable UX Contract:** Operators must see `PAM_ASSET_ID_DESC` and cleaned `TAG_ID_DESC` (never raw asset/tag codes) across Step 2 & Step 3 Properties (`show_key=false`, `table_columns=value`), `STABLEPERIOD` / `Score Data` X-axes (`LABEL=` via `table.alterTable`), and VA Output dropdowns/bars/scatter plots (defaulting to `TOP_GLOBAL_VAR` / `TOP_GLOBAL_VAR_SCO`). → See [`references/operator_ux_contract.md`](references/operator_ux_contract.md).
9. **Close the Loop with Step 4 `SSDO` & Client-Agnostic Lock-Free Fleet Rollup:** Triage ranked episodes (`+1 Fault`, `0 Noise`, `-1 Verified Novelty`) into durable `QASAnlOut.ANOM_FDBK_<KEY8>.sashdat` while preserving the Novelty Reject Option, and aggregate fleet health lock-free via per-instance `FLEET_STG_A_<8hex>` / `FLEET_STG_E_<8hex>` → client-agnostic `PRIMARY_PREFIX` + recency fallback + `PRUNE_ORPHANS` deduplication → canonical `QASAnlOut.FLEET_ASSET_STATUS` / `QASAnlOut.FLEET_EPISODES_ALL` → 1-step `dataSelectionRequired=false` `FLEET_CMD` CAF (`create_iot_analysis_tool(data_selection_id=None)`).
10. **Verify Live via MCP QA Tools Before Done:** After deploying or updating any anomaly model or fleet batch, run `audit_iot_folder_analyses` (verifying `0` stale runs and `broken_icu_members == []`), `test_iot_step_lookups`, `inspect_iot_step_output`, `verify_iot_step_rendering` (all sections `0..N-1`), and `verify_report_rendering` — confirm `0` stale analyses, `0` XML/lookup errors, and `pass` across all VA sections.

---

## MCP Tool Routing

| Task | MCP Tools (`sas-viya-mcp`) |
| :--- | :--- |
| Inspect Data Selections, attributes & CAS telemetry | `list_data_selections_tool`, `get_data_selection_details`, `list_castables`, `get_castable_info`, `get_castable_data`, `query_data` |
| Create, configure & execute anomaly analyses | `create_iot_analysis_tool` (`data_selection_id=None` for `FLEET_CMD`), `get_iot_analysis_details_tool`, `update_analysis_step_parameters_tool`, `run_analysis_step_and_wait_tool`, `get_iot_analysis_step_log_tool` |
| Deploy updated anomaly CAF packages from disk | `validate_analysis_type_spec`, `deploy_local_analysis_type_package`, `set_analysis_type_state` |
| Audit entire anomaly folder, move stray reports & rerun stale analyses | `audit_iot_folder_analyses` (`broken_icu_members`), `move_folder_member_tool`, `remove_folder_member_tool`, `rerun_iot_analyses_batch` |
| Verify browser lookups, live `POST .../outputs` XML & VA rendering | `test_iot_step_lookups`, `inspect_iot_step_output`, `verify_iot_step_rendering`, `verify_report_rendering` |
| Run Fleet Rollup rebuild & ad-hoc CAS diagnostics | `execute_sas_code`, `get_castable_data`, `promote_table_to_memory` |
| Cross-reference CAF packaging & VA BIRD XML hardening | `read_knowledge_topic(domain="caf", topic="SKILL")`, `read_knowledge_topic(domain="va", topic="SKILL")` |

---

## Topic References & Templates (Load on Demand)

- [`mcp_execution_rules.md`](mcp_execution_rules.md): End-to-end 8-stage industrial anomaly deployment, gating, baseline audit, execution, and live MCP QA workflow.
- [`references/model_taxonomy.md`](references/model_taxonomy.md): Practical 13-model selection and comparison matrix (`ANOMALY_ENSEMBLE`, `SVDD_ASSET`, `ISOLATION_FOREST`, `AUTOENCODER`, `GMM_REGIME`, `KT_MWPCA`, `MTS_SIMPLE`, `ROBUST_PCA`, `SENSOR_GRAPH_GDN`, `UNIVARIATE_BASE`, plus companion `STABILITY_ASSET`, `SPECTROGRAM`, `EXPLORATION_PRO`) mapped to `F1`–`F6` physical fault forms.
- [`references/operator_ux_contract.md`](references/operator_ux_contract.md): Complete human-readable Operator-First UX contract for Step 2 & Step 3 Properties, `STABLEPERIOD` / `Score Data` axes, and Visual Analytics Output tabs.
- [`references/fleet_rollup_and_ssdo.md`](references/fleet_rollup_and_ssdo.md): Client-agnostic lock-free multi-asset rollup (`FLEET_STG_A_<8hex>` / `FLEET_STG_E_<8hex>` → `PRIMARY_PREFIX` + recency fallback + `PRUNE_ORPHANS` → `FLEET_ASSET_STATUS` & `FLEET_EPISODES_ALL`), 1-step `FLEET_CMD` CAF dashboard architecture, and Step 4 `SSDO` active feedback loop.
- [`templates/clean_tags_and_asset_desc.sas`](templates/clean_tags_and_asset_desc.sas): Production-ready `%_clean_tags_desc`, `%_enrich_asset_desc`, and `%_apply_cas_col_labels` SAS macros (preserving `options sessref`, safe fallback to `TAG_COLUMN_NM` / `PAM_ASSET_ID`).
