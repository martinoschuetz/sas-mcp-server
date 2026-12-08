# AGENTS.md — Universal Agent Instructions & Skill Catalog

This file follows the open `AGENTS.md` standard (supported by OpenAI Codex, Google Antigravity, Cursor, Windsurf, Goose, Amp, and GitHub Copilot) and mirrors [`CLAUDE.md`](./CLAUDE.md) and [`GEMINI.md`](./GEMINI.md).

> **Cross-Agent Continuity Protocol:** On session start (and before ending a session or switching between Claude Code and Google Antigravity/Gemini), read and update [`_docs/HANDOFF.md`](./_docs/HANDOFF.md) for current tool counts, container deployment tags, skill versions, and next actionable steps.

## 1. Repository Development Rules
- **SAS Coding Standards & Performance**: Read [`knowledge/standards/sas.md`](./knowledge/standards/sas.md) for DATA step optimizations, `PROC FedSQL` usage in CAS, and macro best practices.
- **Python Concurrency & Architecture**: Read [`knowledge/standards/python.md`](./knowledge/standards/python.md) for async, structured concurrency, and HTTP client patterns.
- **Tool Tiers & Access Control (`266` Tools = `123` Read-Only + `143` Write)**: All MCP tools live in `src/sas_mcp_server/tools/` (grouped into 17 tiers `0`–`16`: `143` in `0`–`11` + `123` solution tools in `12`–`16`) and must be classified in `src/sas_mcp_server/tools/_access.py` as `READ_ONLY_TOOLS` or `WRITE_TOOLS` (fail-closed).
- **Testing**: Run `uv run --no-sync python -m pytest -m "not integration"` and update tool counts/classifications in `src/sas_mcp_server/tools/_access.py`, `tests/test_read_only.py`, and `tests/test_tier_selection.py` whenever adding or removing MCP tools.

## 2. Installed Domain Skills (`knowledge/` & `.agents/skills/` & `.claude/skills/`)

Run `python scripts/install_agent_skills.py` to link all 9 skills into your local and global agent directories (`.claude/skills`, `~/.claude/skills`, `.agents/skills`, `~/.agents/skills`, `~/.gemini/config/plugins/sas/skills`).

| Skill ID | Canonical Path | Key Playbooks & References | Trigger & Critical Domain Rules |
|---|---|---|---|
| **`sas-fqa`** (`v0.6.0`) | [`knowledge/fqa/`](./knowledge/fqa/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md`, `references/workflow.md`, `references/population-scoping.md`, `references/early-warning.md`, `references/standard-models-caf.md`, `references/object-lifecycle-and-api-traps.md` (18 guides) | SAS Field Quality Analytics (FQA): Emerging Issues (Special Cause) & 4-Quadrant Common Cause screening, 3rd time dimension (Sales Lag `C_ijk`), Weibull $\beta$ CI overlap test, Data Selections/Launchers/Picklists across domains, and all 14 `STANDARD` + 3 `ALERTS` analyses. **Phase 3 Population Expansion Rule:** Always widen the population before running *Text Mining* or *Failure Relationships* if Phase 2 narrowed to a small leaf where variables are fixed/pinned to 1 level. |
| **`sas-caf`** (`v2.3.0`) | [`knowledge/caf/`](./knowledge/caf/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md`, 7 `references/*.md`, `templates/build_package.py` | Custom Analysis Framework (CAF) in SAS Analytics for IoT (`ASSET` & `PRODUCT` KeyGroups): single-folder `spec.json` + `steps/*.sas` packages, `RESOLVEONUI="true"` strictly on `STABLEPERIOD`, **Rule 14 (no `&amp;`/`&lt;`/`&gt;`/`&quot;` in `*_vaoutput.template`)**, **Rule 16 (`⤢`/`⤡` Enlarge/Reduce controls)**, standalone `dataSelectionRequired=false` CAF pattern + ICU folder hygiene, single-select key integrity + `errorCode 76250` backfill, `deploy_local_analysis_type_package`, `inspect_iot_step_output`, `verify_iot_step_rendering`, `test_iot_step_lookups`, `audit_iot_folder_analyses`, and `rerun_iot_analyses_batch`. |
| **`sas-anomaly`** (`v1.1.0`) | [`knowledge/anomaly/`](./knowledge/anomaly/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md`, `references/{model_taxonomy,operator_ux_contract,fleet_rollup_and_ssdo}.md`, `templates/clean_tags_and_asset_desc.sas` | Industrial time-series anomaly detection on SAS Viya / AIoT: 13-model taxonomy (`ANOMALY_ENSEMBLE`, `SVDD_ASSET`, `ISOLATION_FOREST`, `AUTOENCODER`, `GMM_REGIME`, `KT_MWPCA`, `MTS_SIMPLE`, `ROBUST_PCA`, `SENSOR_GRAPH_GDN`, `UNIVARIATE_BASE`, `STABILITY_ASSET`, `SPECTROGRAM`, `EXPLORATION_PRO`), operating-state gating, `VARSCREEN`, Operator-First UX (`PAM_ASSET_ID_DESC`/`TAG_ID_DESC`/`TOP_GLOBAL_VAR`), Step 4 `SSDO`, and client-agnostic lock-free Fleet Command Center rollups (`PRIMARY_PREFIX` + `PRUNE_ORPHANS`). |
| **`sas-va`** (`v1.1.0`) | [`knowledge/va/`](./knowledge/va/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md`, `references/{bird_xml_hardening,troubleshooting}.md` | SAS Visual Analytics authoring & BIRD XML hardening: Tier 3 API authoring (`create_report`, `apply_report_operations`, `verify_report_rendering`, `get_report_xml`, `put_report_xml`), AIoT Go backend entity-unescaping trap (`errorCode 10759`), `<ResponsiveLayout>` orientation semantics, Enlarge/Reduce 4-part/6-point recipe, `<DataSourceMappings>` & hidden table filter columns, Rule 11 guardrails, and per-section SVG render verification. |
| **`sas-esp`** | [`knowledge/esp/`](./knowledge/esp/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md`, `references/{kafka_connector,python_window,cas_adapter,esp_studio_rest_api,troubleshooting,case_study_candf_bioreactor}.md` | SAS Event Stream Processing (ESP): XML model rules, Confluent Kafka `opaquestring` publishers, Python window JSON flattening, `dfesp_cas_adapter` subscribers, and ESP Studio v4 REST API deployment. |
| **`sas-forecasting`** | [`knowledge/forecasting/`](./knowledge/forecasting/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md` | SAS Visual Forecasting & hybrid `ATSM` / `EXTLANG` / `MP-CONNECT` time-series pipelines, data definitions, filters, Borda ranking, and `MinT` reconciliation. |
| **`sas-api`** | [`knowledge/api/`](./knowledge/api/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md` | SAS Viya REST API conventions, pagination, vendor media types, `If-Match` ETags, and OpenAPI spec discovery (`docs/APIs/` via `scripts/download_specs.py`). |
| **`sas-core`** | [`knowledge/sas/`](./knowledge/sas/SKILL.md) | `SKILL.md`, `mcp_execution_rules.md` | General SAS 9 & SAS Viya coding best practices, CAS data management, machine learning, macros, Viya deployment, and text analytics. |
| **`sas-standards`** | [`knowledge/standards/`](./knowledge/standards/SKILL.md) | `SKILL.md`, `sas.md`, `python.md` | Engineering standards for the SAS MCP Server codebase. |

## 3. Accessing Skills via MCP (For Remote / Non-Filesystem Agents)

If you are connected to `sas-mcp-server` as an MCP client without direct workspace file access:
1. Call `list_knowledge_domains()` to inspect all available skills and their trigger descriptions.
2. Call `read_knowledge_topic(domain="<domain>", topic="SKILL")` or `read_knowledge_topic(domain="<domain>", topic="mcp_execution_rules")` to load the domain playbook.
3. Call `search_knowledge(domain="<domain>", pattern="<keyword>")` to search across all references, manuals, and templates.
4. Or read the MCP resource URI `skill://<domain>` (e.g. `skill://fqa`, `skill://caf`).
