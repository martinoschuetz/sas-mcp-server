# SAS MCP Server & Domain Skills Context (Claude Code / Claude Desktop)

Welcome to the SAS MCP Server project!
When developing in this project or acting as a SAS Viya / Analytics for IoT domain agent, adhere to the following standards, handoff ledger, and skill playbooks.

> **Session Continuity (`_docs/HANDOFF.md`):** Always read [`_docs/HANDOFF.md`](./_docs/HANDOFF.md) at session start and update it before ending a session so Claude Code and Google Antigravity/Gemini stay 100% synchronized.

## Core Architectural Guidelines
- **Tool Development (`266` Tools Across Tiers `0`–`16`)**: `143` core/report tools (`0`–`11`) + `123` solution tools (`12`–`16`), partitioned in `src/sas_mcp_server/tools/_access.py` into **`123` `READ_ONLY_TOOLS`** and **`143` `WRITE_TOOLS`** (fail-closed).
- **Testing**: Run `uv run --no-sync python -m pytest -m "not integration"` and ensure `_access.py`, `tests/test_read_only.py`, and `tests/test_tier_selection.py` stay aligned when adding or removing tools.

## Agent Skills & Domain Playbooks (Extremely Important)

All 9 domain skills live canonically in `knowledge/<domain>/` and are linked into `.claude/skills/`, `~/.claude/skills/`, `.agents/skills/`, and `~/.gemini/config/plugins/sas/skills/` (via `python scripts/install_agent_skills.py`). **Consult the relevant skill's `SKILL.md` and `mcp_execution_rules.md` before executing tools or writing code:**

| Skill Name | Domain Folder | Primary Entry Points | When to Activate |
|---|---|---|---|
| **`sas-fqa`** (`v0.6.0`) | `knowledge/fqa/` | `SKILL.md`, `mcp_execution_rules.md`, `references/workflow.md`, `references/population-scoping.md`, `references/standard-models-caf.md`, `references/object-lifecycle-and-api-traps.md` | Investigating warranty/field-quality issues, Emerging Issues / On Demand / Threshold alerts, 4-Quadrant Common Cause screening, 3rd time dimension (Sales Lag), Data Selections/Launchers/Picklists across domains (`PRODUCT`, `CLAIM`, `LABOR`, `PART`, `CALLCENTER`, `SSD`, `DTC`), or running the 14 FQA analyses. **Critical Phase 3 Rule:** Always widen the population before running *Text Mining* or *Failure Relationships* if Phase 2 narrowed to a small leaf where variables are fixed/pinned to 1 level. |
| **`sas-caf`** (`v2.3.0`) | `knowledge/caf/` | `SKILL.md`, `mcp_execution_rules.md`, 7 `references/*.md` guides, `templates/build_package.py` | Building, validating, packaging, deploying (`deploy_local_analysis_type_package`), or QA-verifying (`inspect_iot_step_output`, `verify_iot_step_rendering`, `test_iot_step_lookups`, `audit_iot_folder_analyses`, `rerun_iot_analyses_batch`) Custom Analysis Framework (CAF) analysis types (`KeyGroup = ASSET` or `PRODUCT`), `RESOLVEONUI`, SpEL `#ctx`, Rule 14 (no `&amp;`/`&lt;`/`&gt;`/`&quot;` in templates), Rule 16 (`⤢`/`⤡` controls), ICU folder hygiene, and BIRD XML templates. |
| **`sas-anomaly`** (`v1.1.0`) | `knowledge/anomaly/` | `SKILL.md`, `mcp_execution_rules.md`, `references/{model_taxonomy,operator_ux_contract,fleet_rollup_and_ssdo}.md`, `templates/clean_tags_and_asset_desc.sas` | Designing, deploying, or auditing industrial time-series anomaly detection on SAS Viya / AIoT across 13 models, operating-state gating, `VARSCREEN`, Operator-First UX (`PAM_ASSET_ID_DESC`/`TAG_ID_DESC`/`TOP_GLOBAL_VAR`), Step 4 `SSDO` feedback, and client-agnostic lock-free Fleet Command Center rollups. |
| **`sas-va`** (`v1.1.0`) | `knowledge/va/` | `SKILL.md`, `mcp_execution_rules.md`, `references/{bird_xml_hardening,troubleshooting}.md` | Authoring, hardening, or verifying SAS Visual Analytics reports (`verify_report_rendering`, `get_report_xml`, `put_report_xml`) and CAF BIRD XML templates (entity-unescaping trap, `<ResponsiveLayout>` orientation semantics, Enlarge/Reduce recipe, `<DataSourceMappings>`, hidden table filter columns, Rule 11 guardrails). |
| **`sas-esp`** | `knowledge/esp/` | `SKILL.md`, `mcp_execution_rules.md`, `references/kafka_connector.md`, `references/cas_adapter.md` | Building, deploying, or debugging SAS Event Stream Processing (ESP) XML projects, Confluent Kafka `opaquestring` connectors, Python windows, and CAS subscribers (`esp_deploy_project`, `esp_get_project_xml`, `esp_delete_project`). |
| **`sas-forecasting`** | `knowledge/forecasting/` | `SKILL.md`, `mcp_execution_rules.md` | Running time-series forecasting pipelines, hybrid `ATSM` / `EXTLANG` / `MP-CONNECT` modeling, data definitions, Borda ranking, and `MinT` hierarchical/temporal reconciliation on SAS Viya. |
| **`sas-api`** | `knowledge/api/` | `SKILL.md`, `mcp_execution_rules.md` | Making direct REST API calls to SAS Viya microservices, pagination, vendor media types, `If-Match` ETags, and OAuth token handling (`docs/APIs/`). |
| **`sas-core`** | `knowledge/sas/` | `SKILL.md`, `mcp_execution_rules.md` | Writing high-performance SAS DATA steps, PROC FedSQL in CAS, macros, Viya administration, ML, and text analytics. |
| **`sas-standards`** | `knowledge/standards/` | `SKILL.md`, `sas.md`, `python.md` | Python async/structured concurrency patterns (`asyncio.TaskGroup`, `httpx`) and SAS coding standards for this repository. |

## How Any Agent System Can Access These Skills

1. **Claude Code (Local / IDE / CLI)**:
   - Skills are automatically discovered from `.claude/skills/<skill-name>/SKILL.md` (workspace) and `~/.claude/skills/<skill-name>/SKILL.md` (global).
2. **OpenAI Codex / Cursor / Windsurf / Goose / Antigravity**:
   - Skills are automatically discovered from `.agents/skills/<skill-name>/SKILL.md`, `~/.agents/skills/<skill-name>/SKILL.md`, `~/.gemini/config/plugins/sas/skills/`, and `AGENTS.md`.
3. **Any Remote MCP Client (Claude Desktop, SAS RAM Agents, Copilot Studio, LibreChat)**:
   - Even without local filesystem access, any MCP client connected to `sas-mcp-server` can discover and read all skills dynamically using:
     - `list_knowledge_domains()` — returns all domains with their `SKILL.md` name and trigger description.
     - `read_knowledge_topic(domain="caf", topic="SKILL")` or `read_knowledge_topic(domain="fqa", topic="references/object-lifecycle-and-api-traps")`.
     - `search_knowledge(domain="caf", pattern="RESOLVEONUI")`.
     - MCP Resource URI: `skill://{domain}` (e.g., `skill://fqa`, `skill://caf`, `skill://esp`, `skill://forecasting`).
