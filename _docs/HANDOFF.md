# Cross-Agent Handoff & Live State Ledger (`_docs/HANDOFF.md`)

**Last Updated:** 2026-12-15 — **`v1.25.2` (`268` TOOLS = `116` READ-ONLY + `152` WRITE ACROSS `17` TIERS `0`–`16`, `14` MCP APPS INTERACTIVE VIEWS WITH DUAL-AXIS PARETO `bar_line`, CONFIDENCE/CONTROL BAND SHADING & REFERENCE LINES, `MCP_RELOAD=false` PRODUCTION STARTUP, `9` DOMAIN SKILLS [`sas-caf v2.3.0`, `sas-va v1.1.0`, `sas-anomaly v1.1.0`], SECURITY HARDENED, LIVE ON SAS RAM `v19` / `:v1.25.2`).**

**Last Active Agent Platform:** Google Gemini / Antigravity (2026-12-11)
**Next Agent Platform:** Claude Code **or** Google Gemini / Antigravity (interchangeable)

> **Protocol for All Agents (Claude, Gemini, Cursor, Codex):**
> 1. **On Session Start:** Read this file (`_docs/HANDOFF.md`), [`AGENTS.md`](../AGENTS.md), and [`CHANGELOG.md`](../CHANGELOG.md) before modifying tools, skills, or docs.
> 2. **Before Ending a Session or Switching Platforms:** Update sections **1 (Current State)**, **4 (Completed Work Log)**, and **5 (Next Actionable Steps)** so the next agent resumes with zero context loss.

---

## 1. Current Repository & Deployment State

### 1.1 Git, Versioning & Tool Counts
- **Repository:** `C:\Git\sas-mcp-server` (`origin`: `https://github.com/martinoschuetz/sas-mcp-server.git`, branch `main`; `david` / `upstream-local`: `C:\Git\David\sas-mcp-server`, merged through tag **`v1.25.1`** / commit `73029e1`).
- **Package Version (`pyproject.toml`):** **`1.25.2`** (`sasram.azurecr.io/sas-mcp-server-msz:v1.25.2`, `268` tools: `116` read-only + `152` write).
- **Registered Tool Surface (`src/sas_mcp_server/tools/` & `_access.py`):**
  - **Total Registered Tools:** **`268`** across **`17` selectable tiers (`0`–`16`)**
    - **Tiers `0`–`11` (`sassoftware/sas-mcp-server` Core `v1.25.1` + Tier 3 VA QA & `va-chart` Extensions):** **`145` tools** (`70` read-only + `75` write; added `show_report_object` [inline VA chart + `va-chart` MCP Apps view], `show_chart_data` [inline caller-supplied rows in `va-chart` view], `verify_report_rendering` [single `perSection` `/reportImages/jobs` multi-section SVG scan], `get_report_xml`, `put_report_xml`) + **`9` Core Prompt Templates** (`12` total with solution prompts) + **`14` MCP Apps interactive HTML views** (`query_data`, `get_castable_data`, `get_compute_table_data`, `show_report_object`, `show_chart_data`, `execute_sas_code`, `get_job_log`, `submit_batch_job`, `get_glossary_term_type`, `get_glossary_term`, `list_glossary_terms`, `import_glossary_terms`, `get_mas_module_step_signature`, `score_data`).
    - **Tiers `12`–`16` (Solution Extensions):** **`123` tools** (`46` read-only + `77` write: `Tier 12`: IoT, FQA including `build_alert_issues_tool` & `save_alert_issue_registry_tool`, AIoT CAF QA, ICU folder hygiene & batch orchestration [`move_folder_member_tool`, `add_folder_member_tool` ICU guardrails, `create_iot_analysis_tool` optional `data_selection_id`, `test_iot_step_lookups`, `audit_iot_folder_analyses` with `iot-analysis-api-icu.*` detection, `rerun_iot_analyses_batch`, plus `errorCode 76250` backfill on `update_analysis_step_parameters_tool`], and Visual Forecasting; `Tier 13`: GenAI; `Tier 14`: SAS ESP; `Tier 15`: 17 Custom Analysis Framework tools [added `deploy_local_analysis_type_package`, `inspect_iot_step_output`, `verify_iot_step_rendering` + hardened `validate_spec()` with `gen2_table_name_too_long`, `va_enlarge_controls_missing`, `va_cross_ds_mapping_missing`, `va_table_filter_col_missing`, Gen 1 `PROC HTTP .../outputParams` recognition]; `Tier 16`: 3 Dynamic Knowledge Engine tools + `skill://{domain}` MCP resources).
  - **Fail-Closed Access Partition (`MCP_READ_ONLY`):** **`116` `READ_ONLY_TOOLS`** and **`152` `WRITE_TOOLS`** (enforced by `tests/test_read_only.py` and `tests/test_security_regressions.py`).
- **Upstream `v1.25.1` Merged (`2026-12-11`):**
  - **GitHub Copilot Stdio Handshake Fix (`v1.25.1`, #85/#86, `stdio_server.py`, `tests/test_stdio_server.py`):** Restricts stdio mode to the handshake protocol so `server/discover` returns `-32601` (method not found) instead of locking the connection to 2026-07-28 and rejecting the follow-up `initialize` with `-32022`.
  - **Posit Connect OAuth & Interactive Configuration Builder (`v1.24.0`–`v1.25.0`, #75/#84):** Per-user Connect OAuth token exchange (`posit_connect.py`), self-contained `<MCP path>/config` builder (`config_builder.py`, `settings_catalog.py`, `examples/config-builder.html`) covering all 17 tiers (`266` tools) and fork settings (`AIOT_LAUNCH_KEY_DIM`, `AIOT_LAUNCH_TRANSPOSE`).
- **Container Registry (`sasram.azurecr.io/sas-mcp-server-msz`) & Live SAS RAM Rollout (`2026-12-15`):**
  - Exclusive ACR tag: **`sasram.azurecr.io/sas-mcp-server-msz:v1.25.2`** (`linux/amd64`, digest `sha256:d65190d1c96a9055916577a3635282b9b4602c0115a9bbf31e39ae2aba85b46c`; older `:v1.25.1` tag cleaned up via ACR `_tags` API).
  - **Live SAS RAM Tool Server (`7055470e-3a8d-4a94-906e-4316919f15d7`):** Running container template `8aac8ba3-ecfa-4e0f-9a5b-3a3bdaa78e39` **`v19`** (`:v1.25.2`, `deployment: running`, `ping: true`, `268` synced tools, `14` interactive views), hardened with a 43-char secret `MCP_SIGNING_KEY` (zero JWT warning) and `ALLOW_LOCAL_FILE_UPLOAD=false`.
  - **Live FQA Agent Wiring (`FQA_msz` Champion `fqa-va2-msz-dev`, `301bcb2e-fa33-4320-a403-ba796de3dbe0`, Template `v76` = `4j.4.1-va-msz`):** Bound `show_chart_data` (`77` tools total alongside `list_reports`, `get_report_outline`, `show_report_object`); live probe (`"Show me the top alerts"`) verified `show_chart_data` invoked with `has_ui: true` (`va-chart` MCP App view) and zero SVG fallback.

---

## 2. Installed Domain Skillsets (`knowledge/`)

Link all 9 skills into `.claude/skills`, `~/.claude/skills`, `.agents/skills`, `~/.agents/skills`, and `~/.gemini/config/plugins/sas/skills` via:
```powershell
python scripts/install_agent_skills.py
```

| Domain | Skill ID & Version | Key Assets | Recent Highlights |
| :--- | :--- | :--- | :--- |
| `knowledge/caf/` | **`sas-caf` `v2.3.0`** | `SKILL.md`, `mcp_execution_rules.md`, 7 `references/*.md`, `templates/build_package.py`, `evals/evals.json` | 16 live Viya rules: Rule 14 (never use `&amp;`/`&lt;`/`&gt;`/`&quot;` in `*_vaoutput.template`), Rule 15 (single-select key integrity, `errorCode 76250` backfill, stale rerun lifecycle), Rule 16 (`⤢`/`⤡` Enlarge/Reduce controls), standalone `dataSelectionRequired=false` CAF pattern, ICU folder hygiene (`move_folder_member_tool`), and Qatar Cool APA Batch ETL DQ playbook. |
| `knowledge/anomaly/` | **`sas-anomaly` `v1.1.0`** | `SKILL.md`, `mcp_execution_rules.md`, 3 `references/*.md`, `templates/clean_tags_and_asset_desc.sas` | Industrial time-series anomaly playbook: 13-model taxonomy, operating-state gating, `VARSCREEN`, Operator-First UX (`PAM_ASSET_ID_DESC`, `TAG_ID_DESC`, `TOP_GLOBAL_VAR`), Step 4 `SSDO`, and client-agnostic lock-free `FLEET_ASSET_STATUS`/`FLEET_EPISODES_ALL` Command Center rollup (`PRIMARY_PREFIX` + `PRUNE_ORPHANS`). |
| `knowledge/va/` | **`sas-va` `v1.1.0`** | `SKILL.md`, `mcp_execution_rules.md`, 2 `references/*.md` | VA API authoring vs. CAF BIRD XML hardening (`&amp;` unescaping trap / `errorCode 10759`, `<ResponsiveLayout>` orientation semantics, Enlarge/Reduce 4-part/6-point recipe, `<DataSourceMappings>` & hidden table filter columns, Rule 11 guardrails, single `perSection` `/reportImages/jobs` SVG verification). |
| `knowledge/fqa/` | **`sas-fqa` `v0.6.0`** | `SKILL.md`, `mcp_execution_rules.md`, 18 `references/*.md`, `templates/fedsql/` | Added `standard-models-caf.md` (all 17 `STANDARD`/`ALERTS` contracts) and `object-lifecycle-and-api-traps.md` (11-col Launchers, `/copy` `EIENTERPRISE` rules, `@myFolder` ACLs, 423 `76003` details). |
| `knowledge/esp/` | **`sas-esp`** | `SKILL.md`, `mcp_execution_rules.md`, 6 `references/*.md` | Confluent Kafka `opaquestring` + `disableespmetaconsumer=true`, Python EAV flattening, `dfesp_cas_adapter` `commitblocks`, ESP Studio v4 REST XML deploy. |
| `knowledge/forecasting/` | **`sas-forecasting`** | `SKILL.md`, `mcp_execution_rules.md` | Hybrid `ATSM` + `EXTLANG` + `MP-CONNECT` forecasting, Borda `SUM_rk` vs. `SNAIVE` `FVA`, and `MinT` reconciliation. |
| `knowledge/api/` | **`sas-api`** | `SKILL.md`, `mcp_execution_rules.md` | SAS Viya REST pagination, vendor media types, `If-Match` ETags, and OAuth2/JWKS rules. |
| `knowledge/sas/` | **`sas-core`** | `SKILL.md`, `mcp_execution_rules.md`, sub-skills | SAS 9 & Viya DATA step, `PROC FedSQL` in CAS, macros, Viya single-node deployment, ML, text analytics. |
| `knowledge/standards/` | **`sas-standards`** | `SKILL.md`, `sas.md`, `python.md` | Async structured concurrency (`httpx`, `anyio`) and SAS performance standards. |

---

## 3. Connected Solution Repositories (Ecosystem Overview)

| Workstream | Local Path | Current State (2026-11-25) |
| :--- | :--- | :--- |
| **1. Core Viya MCP Server & Skills** | `C:\Git\sas-mcp-server` | **`v1.25.2`** (`268` tools = `116` read + `152` write, `14` MCP Apps views incl. `bar_line` Pareto + bands + ref lines, `MCP_RELOAD=false`, `9` skills, security hardened), `sasram.azurecr.io/sas-mcp-server-msz:v1.25.2`. |
| **2a. Headless SAS RAM MCP Server** | `C:\Git\Manfred\ram-mcp-server` (branch `germsz`) | `63` tools on `:8135`, Keycloak `offline_access` + 30-day keepalive, `run-evals.mjs`. |
| **2b. Production FQA Agent on RAM** | `C:\Git\Manfred\FQA` (branch `germsz`) | Champion `fqa-2h-msz` running Template **`v41`** (`3g-msz`, `fqa-agent==2.23.0`), `47` intents, `73` governed tools (`33` read + `40` write), `565` unit tests, `4.8/5.0` SME Certification. |
| **3. AIoT Custom Analysis Factory (CAF)** | `C:\Git\martinoschuetz\AIoT\custom_analysis` | **`18` live single-folder CAFs** (`0` SAS errors): **`12` `ASSET` Anomaly CAFs** + **`6` `PRODUCT` FQA CAFs**. |
| **4. SAS Optimizer for IoT** | `C:\Git\martinoschuetz\IOT\AIoT_Optimizer` (`feat/optimizer-for-iot-ui-rework`) | `/Products/SAS Optimizer For IoT` (`45/62` WPs `DONE`), `UniMeMo` Wilcoxon tournament, `1.5s`/shift `OPTLSO` solver, React 19 cockpit. |
| **5. SAS ESP Streaming Chains** | `C:\Git\martinoschuetz\projects\CandF` & `Qatar_Cool` | `CandF_UNS_BMC2.xml` (`90,635` rows) + `Qatar_Cool` (`30` assets, `31.52M` APA rows + 4 Grafana boards). |
| **6. SAS Visual Forecasting** | `C:\Git\martinoschuetz\Forecasting` | 11-stage 3-tier `ATSM` + `EXTLANG` + `MP-CONNECT` tournament, 9-metric Borda `SUM_rk`, Dual `MinT`, `unified_report.html`. |

---

## 4. Completed Work Log (`2026-11-17` – `2026-12-11`)

1. **`v1.20.2`–`v1.20.4` Tier 12/15 & Skill Expansions (`a9bb619` .. `afd48ca`):**
   - Added standalone `create_data_selection_tool`, Launcher CRUD, folder members, filter attributes & picklists (`list_data_selection_attributes_tool`, `get_filter_attribute_values_tool`), `423 Locked` (`errorCode 76003`) structured error preservation on `delete_data_selection_tool`, and expanded `sas-caf` `v2.1.0` & `sas-fqa` `v0.6.0`.
2. **Upstream `v1.21.0` + `v1.22.0` Merge, Full Test Suite & ACR `:v1.22.0` Cutover (`2026-11-25`):**
   - Merged `C:\Git\David\sas-mcp-server` `v1.22.0` (`f7889fd`, recording merge parent for clean future upstream merges), fixed `list_iot_analyses` `int | None` type annotations (`pyright` `0 errors`), verified `ruff` on all 18 merged modules (`0 errors`), passed **`1,484` unit tests (`93.23%` coverage)**, and passed live SAS Viya (`https://iot.viya-azure-gpu.unx.sas.com`) smoke tests across Compute, CAS, Decisioning (`open_url`), Data Selections/Picklists, CAF, and Knowledge tools.
   - Purged all legacy `sasram.azurecr.io/sas-mcp-server-msz` tags/manifests locally and on ACR, and built + pushed **`sasram.azurecr.io/sas-mcp-server-msz:v1.22.0`**.

3. **Upstream `v1.23.0` Merge + FQA Issue-Building Commit & ACR `:v1.23.0` Cutover (`2026-11-30`):**
   - Merged `C:\Git\David\sas-mcp-server` `v1.23.0` (`147ca89`, #79/#80/#81/#82) alongside the Tier 12 FQA issue-building tools (`build_alert_issues_tool`, `save_alert_issue_registry_tool`). Reconciled `viya_utils.py` (`shutdown` parallel `gather` + `session_ids`/`forget`), `_access.py` (`256` tools = `118` read-only + `138` write), `test_read_only.py`, `test_tier_selection.py`, `CHANGELOG.md`, `README.md`, `deploy/K8S-DEPLOYMENT.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `_docs/HANDOFF.md`.
   - Verified `1,608` unit tests pass (`4` POSIX-only skipped on Windows) at `93.61%` coverage, `pyright src` `0 errors`, `ruff` `0 errors` on all merged/new modules, and `node --test tests/test_job_view.mjs` pass.
   - Committed as `"Aligned to mcp server v1.23.0"` tagged `v1.23.0`, pushed to `origin`, purged prior local/ACR images for `sasram.azurecr.io/sas-mcp-server-msz`, and rebuilt + pushed `:v1.23.0`.

4. **CAF/AIoT/VA QA Tooling, Static Validator Hardening & New `sas-anomaly` / `sas-va` Skills (`2026-12-02`):**
   - Added 9 new MCP tools (`deploy_local_analysis_type_package`, `inspect_iot_step_output`, `verify_iot_step_rendering`, `test_iot_step_lookups`, `audit_iot_folder_analyses`, `rerun_iot_analyses_batch`, `verify_report_rendering`, `get_report_xml`, `put_report_xml`) bringing the surface to **`265` tools (`123` read-only + `142` write)**.
   - Hardened `caf_helpers.validate_spec()` to block AIoT-unsafe XML entities (`&amp;`/`&lt;`/`&gt;`/`&quot;`) via simulated post-AIoT `ET.fromstring`, forbid `RESOLVEONUI=true` on non-`STABLEPERIOD`/`MULTIINPCHKTABLE` controls, enforce lookup ID/name `<= 36`, and upgraded `update_analysis_step_parameters_tool` with `errorCode 76250` required-parameter backfill + `strict_single_select`.
   - Added `knowledge/anomaly/` (`sas-anomaly v1.0.0`), `knowledge/va/` (`sas-va v1.0.0`), upgraded `knowledge/caf/` (`sas-caf v2.2.0` + `build_package.py --check` template drift check), linked via `install_agent_skills.py`, passed **`1,634` unit tests (`93.14%` coverage, `0` ruff/pyright errors)**, and live-verified against `germsz/QDCC` (`42/42` analyses, `0` stale, `0` failed, `0` XML errors, `QC_Fleet_Anomaly_Command_Center` 3/3 pages pass).

5. **Upstream `v1.24.0` + `v1.25.0` Alignment, Full Test Suite & ACR `:v1.25.0` Cutover (`2026-12-08`):**
   - Merged `C:\Git\David\sas-mcp-server` `v1.25.0` (`1d1170a`: Posit Connect OAuth `#75`, interactive Configuration Builder `#84`, GitHub Pages workflow) cleanly as a two-parent merge commit on top of `a03f975`.
   - Reconciled `.env.sample`, `CHANGELOG.md`, `README.md`, `deploy/K8S-DEPLOYMENT.md`, and `_docs/HANDOFF.md`, added `AIOT_LAUNCH_KEY_DIM` and `AIOT_LAUNCH_TRANSPOSE` to `settings_catalog.py`, and regenerated `examples/config-builder.html` covering all 17 tiers (`265` tools = `123` read-only + `142` write).
   - Verified **`1,704` unit tests pass (`4` POSIX-only skipped on Windows) at `93.20%` coverage**, `pyright src` `0 errors`, `ruff` `0 errors` on all merged/new modules, and `node --test tests/test_job_view.mjs` pass.
   - Committed as `"Aligned to mcp server v1.25.0"` tagged & released as `v1.25.0`, pushed to `origin` + pulled, purged all prior local/ACR versions of `sasram.azurecr.io/sas-mcp-server-msz`, and rebuilt + pushed `:v1.25.0`.

6. **Workstream 1 Hardening (`1A`–`1D`: Multi-Section SVG QA, Cold-Report Stub Fix, ICU Folder Hygiene, 5 CAF/VA Rules & Skill Sync, `2026-12-08`):**
   - **1A (`report_export_helpers.py`):** Fixed `verify_report_rendering_helper` to issue a single `selectionType="perSection"` `/reportImages/jobs` request, index `images[]` by `sectionIndex` (fallback to list position / top-level `links`), trigger `GET /reportImages/jobs/{job_id}` whenever `any(idx not in section_hrefs for idx in target_indices)` so cold `POST /reportImages/jobs` `"pending"` image stubs without `"links"` still fetch full job details, and scan each requested section's own SVG independently (`tests/test_report_export_helpers.py`: 19/19 pass).
   - **1B (`iot.py`, `iot_caf_qa_helpers.py`, `_access.py`):** Removed redundant DS folder-reference POSTs in `create_child_data_selection_and_launch_tool` and `synthesize_root_cause_data_selection_tool`, made `data_selection_id` optional in `create_iot_analysis_tool`, added `move_folder_member_tool` (`GET` + `If-Match` + `PUT` without `DELETE`, classified in `WRITE_TOOLS` & `IDEMPOTENT_WRITE_TOOLS`, bringing total surface to **`266` tools = `123` read-only + `143` write**), upgraded `audit_iot_folder_analyses` to detect `iot-analysis-api-icu.*` broken folder members, and added ICU guardrails in `add_folder_member_tool`.
   - **1C (`caf_helpers.py`):** Added 5 static CAF/VA validation rules (Gen 1 `PROC HTTP .../outputParams` recognition, blocking `gen2_table_name_too_long`, and warnings `va_enlarge_controls_missing`, `va_cross_ds_mapping_missing`, `va_table_filter_col_missing`).
   - **1D (`knowledge/{caf,va,anomaly}/`):** Upgraded `sas-caf` (`v2.3.0`), `sas-va` (`v1.1.0`), `sas-anomaly` (`v1.1.0`), synced all 5 agent targets via `scripts/install_agent_skills.py`, and regenerated `examples/config-builder.html`.
   - **Final Gate 1 & Live Viya Verification:** `pytest` **`1,718 passed, 50 skipped, 0 failed`** (`93.11%` coverage), **`0` ruff/pyright errors**, `install_agent_skills.py` synced (exit `0`), `validate_all_cafs.py` **`24/24 packages OK`**; live Viya verified **`verify_iot_step_rendering` cold 3/3 pass** on `QC_Fleet_Anomaly_Command_Center` `88191a4e`, standalone `b05d2b20` **3/3 pass**, `audit_iot_folder_analyses` **`44/44` `COMPLETED` / `broken_icu_count=0` / `0` Option A stale**, and `Qatar_Cool/src/post_etl_verify.sas` **8/8 pass**.

7. **Upstream `v1.25.1` Alignment, Full Test Suite & ACR `:v1.25.1` Cutover (`2026-12-11`):**
   - Merged `C:\Git\David\sas-mcp-server` `v1.25.1` (`73029e1`: PR #85/#86 GitHub Copilot stdio handshake fix) cleanly as a two-parent merge commit on top of `238e11c`.
   - Reconciled `CHANGELOG.md`, `.env.sample` (`123 of 266 tools`), and `_docs/HANDOFF.md`.
   - Verified **`1,720` unit tests pass (`4` POSIX-only skipped on Windows) at `93.11%` coverage**, `pyright src` `0 errors`, `ruff` `0 errors` on changed files, and `node --test tests/test_job_view.mjs` pass.
   - Committed as `"Aligned to mcp server v1.25.1"` tagged & released as `v1.25.1`, pushed to `origin` + pulled, purged all prior local/ACR versions of `sasram.azurecr.io/sas-mcp-server-msz`, and rebuilt + pushed `:v1.25.1`.

8. **Comprehensive Security Hardening, 81 Regression Tests & ACR `:v1.25.1` Rebuild (`2026-12-11`):**
   - **Injection Fixes:** Added `_sanitize_sql_where()` in `tools/iot.py` (`evaluate_subpopulation_lift_and_coverage_tool`) blocking SAS macro triggers (`%`, `&`), comment delimiters, unbalanced quotes/parens, and DDL/DML/subquery verbs; removed `--[^\n]*` from `COMMENTS_AND_SQ_STRINGS` in `helpers/fedsql_registry.py` so `query_data` blocks SAS macro triggers after SQL line comments.
   - **SSRF & File/Zip Confinement:** Added `_validate_upload_url()` and per-hop redirect validation (`follow_redirects=False`, optional `ALLOWED_UPLOAD_HOSTS`) in `tools/data_ops.py`; added remote-HTTP fail-safe for `ALLOW_LOCAL_FILE_UPLOAD` and optional `LOCAL_UPLOAD_ROOT` confinement in `tools/_common.py` (wired into `data_ops.py`, `caf.py`, `decisioning_content.py`); added `_resolve_within_folder()` path-traversal guard in `caf_helpers.hydrate_local_caf_folder()` and streaming byte cap (`_read_zip_member_bounded`) in `caf_helpers.read_package()`.
   - **Auth, Access Control, URL & ReDoS Hardening:** Enforced fail-fast `ConfigError` in `config.py` when `MCP_SIGNING_KEY` is unset/`"default"` on non-localhost authenticated HTTP; moved 9 compute-executing/local-file/GenAI-query tools to `WRITE_TOOLS` (`114` read-only + `152` write); added `url_path_segment()` in `viya_client.py` and applied it across 10 tool modules; added AST nested-quantifier rejection, length caps, and time budget in `tools/knowledge.py`.
   - **Docs & Verification:** Synced `settings_catalog.py`, `.env.sample`, `examples/config-builder.html`, `README.md`, `CHANGELOG.md`, `AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, and `_docs/HANDOFF.md`; added `tests/test_security_regressions.py` (`81` tests); verified **`1,801` unit tests pass (`4` skipped) at `93.09%` coverage**, `ruff` `0 errors`, `pyright` `0 errors`; purged and rebuilt `sasram.azurecr.io/sas-mcp-server-msz:v1.25.1`.

9. **Merged `origin/mcp-apps` (`show_report_object` + `va-chart` MCP Apps View, `2026-12-11`):**
   - Integrated `5ff57e6` (`show_report_object` Tier 3 read-only tool, `helpers/report_chart_helpers.py`, `ui/views/va-chart.html`, `ui/__init__.py` `va-chart` view binding, and `tests/test_report_chart_helpers.py`; verified `0774bb3` `launch_columns` was already on `main`).
   - Hardened `report_chart_helpers.py` with `url_path_segment()` on `report_id`, added end-to-end FastMCP tool/view/security tests in `tests/test_report_chart_helpers.py` (`43` passed), rebuilt `examples/config-builder.html`, updated docs/handoff (`267` tools = `115` read-only + `152` write, `13` MCP Apps views), and passed **`1,845` unit tests (`4` skipped) at `93.17%` coverage** + `node --test tests/test_job_view.mjs` + `0` ruff/pyright errors.

10. **Merged `origin/feat/show-chart-data` (`show_chart_data` Inline Charts, `2026-12-15`):**
    - Integrated `3d633e3` (`show_chart_data` Tier 3 read-only tool, `report_chart_helpers.execute_inline`, `va-chart` view binding in `ui/__init__.py`, and inline chart unit tests + new end-to-end FastMCP coercion/view/validation tests in `tests/test_report_chart_helpers.py`).
    - Rebuilt `examples/config-builder.html`, synced docs/handoff (`268` tools = `116` read-only + `152` write, `14` MCP Apps views), passed **`1,861` unit tests (`4` skipped) at `93.19%` coverage** + `node --test tests/test_job_view.mjs` + `0` ruff/pyright errors, and rolled out `sasram.azurecr.io/sas-mcp-server-msz:v1.25.2` to SAS RAM Template `v19` (hardened with secret `MCP_SIGNING_KEY` and `ALLOW_LOCAL_FILE_UPLOAD=false`) + wired `show_chart_data` onto FQA Champion `fqa-va2-msz-dev` (`v76`).

11. **Release `v1.25.2` — Richer `va-chart` (`bar_line` Pareto + Bands + Ref Lines) & `MCP_RELOAD=false` (`2026-12-15`):**
    - Gated Uvicorn `WatchFiles` auto-reloader behind `MCP_RELOAD` (default `false`) in `config.py`, `main.py`, `settings_catalog.py`, and `.env.sample` to eliminate dual-process container startup overhead.
    - Extended `report_chart_helpers.py`, `tools/reports.py` (`show_chart_data`), and `ui/views/va-chart.html` with dual-axis `bar_line` (Pareto bars + right-axis cumulative % line), gap-safe `band_lower`/`band_upper` confidence/control shading, and `reference_lines` (`left`/`right` axis, `solid`/`dashed`/`dotted`), with full unit/FastMCP tests and JS syntax verification.
    - Bumped `pyproject.toml` to `1.25.2`, refreshed `uv.lock`, regenerated `examples/config-builder.html`, and updated `CHANGELOG.md` + `_docs/HANDOFF.md`.

---

## 5. Next Actionable Steps

1. **Rebuild & Roll Out `:v1.25.2` (or `:v1.25.3`) Image When Docker Desktop Is Running:** Rebuild `sasram.azurecr.io/sas-mcp-server-msz` from `v1.25.2` so the live RAM pod picks up `MCP_RELOAD=false` (single-process startup) and the new `bar_line` / band / reference-line `va-chart.html` features.
2. **Prune Stale Pre-Scrubbed Remote Branches:** Delete `origin/mcp-apps` and `origin/feat/show-chart-data` (both already cherry-picked onto `main`).
3. **Bind Local Stdio Login to Endpoint (`v1.21.0`):** Optionally run `uv run sas-mcp-login --endpoint https://iot.viya-azure-gpu.unx.sas.com --name iot` to replace the untagged legacy `Default` block in `~/.sas-mcp-server/credentials.json` with an endpoint-scoped block.
4. **Monthly OpenAPI Refresh (`2026.11`):** Run `python scripts/download_specs.py --force` to pull SAS Viya Stable `2026.11` internal/solution specs into `docs/APIs/`.
