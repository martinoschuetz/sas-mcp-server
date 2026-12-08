# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for AIoT CAF QA helpers and tier-12 orchestration tools."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from fastmcp import Client, FastMCP
from httpx import Response

from sas_mcp_server.config import VIYA_ENDPOINT
from sas_mcp_server.helpers.iot_caf_qa_helpers import (
    _fetch_job_log_error_count,
    _get_cached_model_meta,
    audit_folder_analyses,
    extract_required_param_defaults,
    parse_model_ui_steps,
    rerun_analyses_waves,
    simulate_step_lookups,
    validate_live_output_xml,
)
from sas_mcp_server.tools.iot import register

SAMPLE_MODEL_UI_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AnalysisModel>
  <Steps>
    <Step id="ENSEMBLE_3" order="3">
      <Parameters>
        <Parameter name="SCORE_ASSET" required="true" displayControl="SINGLESELECT">
          <LookupMetadata id="LKP_SCORE_ASSET" type="CASTABLE">
            <CASTable>
              <LibraryName>QASANLOUT</LibraryName>
              <TableName>ASSETS</TableName>
            </CASTable>
          </LookupMetadata>
        </Parameter>
      </Parameters>
    </Step>
    <Step id="ENSEMBLE_1" order="1">
      <Parameters>
        <Parameter name="DATASOURCE" required="true" displayControl="DROPDOWN">
          <DefaultValues>
            <Values key="DATASELECTION" value="Data Selection"/>
          </DefaultValues>
        </Parameter>
        <Parameter name="PERIODICITY" required="true" displayControl="NUMERICSTEPPER">
          <DefaultValues>
            <Values key="15" value="15"/>
          </DefaultValues>
        </Parameter>
        <Parameter name="OPTIONAL_NOTE" required="false" displayControl="TEXT">
          <DefaultValues>
            <Values key="none" value="none"/>
          </DefaultValues>
        </Parameter>
      </Parameters>
    </Step>
    <Step id="ENSEMBLE_2" order="2">
      <Parameters>
        <Parameter name="SM_ASSET_VARIABLE" required="true" displayControl="SINGLESELECT">
          <LookupMetadata id="LKP_ASSET" type="CASTABLE">
            <CASTable>
              <LibraryName>QASANLOUT</LibraryName>
              <TableName>ASSET_LIST</TableName>
            </CASTable>
          </LookupMetadata>
        </Parameter>
        <Parameter name="INPUTVARS" required="false" displayControl="MULTISELECT">
          <LookupMetadata id="LKP_INPUTVARS" type="CASTABLE">
            <CASTable>
              <LibraryName>QASANLOUT</LibraryName>
              <TableName>TAG_LIST</TableName>
            </CASTable>
          </LookupMetadata>
        </Parameter>
        <Parameter name="STABLE_PERIOD" required="false" displayControl="STABLEPERIOD">
          <LookupMetadata id="LKP_STABLE" type="CASTABLE">
            <CASTable>
              <LibraryName>QASANLOUT</LibraryName>
              <TableName>TRANSPOSE_TBL</TableName>
            </CASTable>
          </LookupMetadata>
        </Parameter>
        <Parameter name="CONTAMINATION" required="true" displayControl="NUMERICSTEPPER">
          <DefaultValues>
            <Values key="0.05" value="0.05"/>
          </DefaultValues>
        </Parameter>
        <Parameter name="USE_ROBUST_SCALE" required="true" displayControl="DROPDOWN">
          <DefaultValues>
            <Values key="0" value="No"/>
          </DefaultValues>
        </Parameter>
      </Parameters>
    </Step>
  </Steps>
</AnalysisModel>
"""


def test_parse_model_ui_steps_and_extract_required_defaults():
    steps = parse_model_ui_steps(SAMPLE_MODEL_UI_XML)
    assert [s["id"] for s in steps] == ["ENSEMBLE_1", "ENSEMBLE_2", "ENSEMBLE_3"]
    assert [s["order"] for s in steps] == [1, 2, 3]

    step2 = steps[1]
    params_by_name = {p["name"]: p for p in step2["parameters"]}
    assert params_by_name["SM_ASSET_VARIABLE"]["displayControl"] == "SINGLESELECT"
    assert params_by_name["SM_ASSET_VARIABLE"]["required"] is True
    assert params_by_name["SM_ASSET_VARIABLE"]["lookupType"] == "CASTABLE"
    assert params_by_name["SM_ASSET_VARIABLE"]["hasLookup"] is True
    assert params_by_name["SM_ASSET_VARIABLE"]["defaultValue"] is None

    assert params_by_name["INPUTVARS"]["displayControl"] == "MULTISELECT"
    assert params_by_name["STABLE_PERIOD"]["displayControl"] == "STABLEPERIOD"
    assert params_by_name["CONTAMINATION"]["defaultValue"] == "0.05"
    assert params_by_name["CONTAMINATION"]["hasLookup"] is False
    assert params_by_name["USE_ROBUST_SCALE"]["defaultValue"] == "0"

    # Step 1 required defaults exclude optional params
    req_step1 = extract_required_param_defaults(SAMPLE_MODEL_UI_XML, "ENSEMBLE_1")
    assert req_step1 == {"DATASOURCE": "DATASELECTION", "PERIODICITY": "15"}

    # Step 2 required defaults include "0" and omit required param with no <DefaultValues>
    req_step2 = extract_required_param_defaults(SAMPLE_MODEL_UI_XML, "ENSEMBLE_2")
    assert req_step2 == {"CONTAMINATION": "0.05", "USE_ROBUST_SCALE": "0"}

    # Unknown step or empty XML
    assert extract_required_param_defaults(SAMPLE_MODEL_UI_XML, "UNKNOWN_STEP") == {}
    assert parse_model_ui_steps("") == []


def test_validate_live_output_xml_all_cases():
    valid_xml = (
        '<SASReport><DataDefinitions><CasResource library="QASAnlOut" table="SCORE_TBL"/>'
        '</DataDefinitions><Section label="Overview and Alerts"/></SASReport>'
    )
    res_ok = validate_live_output_xml(valid_xml)
    assert res_ok == {
        "valid": True,
        "xml_error": None,
        "unresolved_tokens": [],
        "has_no_value": False,
        "has_empty_table": False,
    }

    # Raw unescaped '&' (AIoT entity-unescaping trap)
    bad_amp = '<SASReport><Section label="Supply & Return"/></SASReport>'
    res_amp = validate_live_output_xml(bad_amp)
    assert res_amp["valid"] is False
    assert res_amp["xml_error"] is not None
    assert "line 1" in res_amp["xml_error"]

    # Unresolved Go template token
    bad_tok = '<SASReport><CasResource library="QASAnlOut" table="{{.SCORE_TABLE}}"/></SASReport>'
    res_tok = validate_live_output_xml(bad_tok)
    assert res_tok["valid"] is False
    assert res_tok["xml_error"] is None
    assert res_tok["unresolved_tokens"] == ["{{.SCORE_TABLE}}"]

    # Go template <no value>
    bad_noval = '<SASReport><Section label="<no value>"/></SASReport>'
    res_noval = validate_live_output_xml(bad_noval)
    assert res_noval["valid"] is False
    assert res_noval["has_no_value"] is True

    # Empty table=""
    bad_tbl = '<SASReport><CasResource library="QASAnlOut" table=""/></SASReport>'
    res_tbl = validate_live_output_xml(bad_tbl)
    assert res_tbl["valid"] is False
    assert res_tbl["has_empty_table"] is True


@pytest.mark.asyncio
async def test_simulate_step_lookups_clean_and_failure_modes():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        accept = request.headers.get("accept", "")

        if path == "/iotAnalysis/analyses/anl-clean":
            if "ui+xml" in accept:
                return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)
            return httpx.Response(
                200,
                json={
                    "id": "anl-clean",
                    "name": "Clean Ensemble",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "steps": [
                        {
                            "id": "s2-uuid",
                            "modelStepId": "ENSEMBLE_2",
                            "inputParameters": [
                                {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CHILLER_01"},
                                {"parameterName": "INPUTVARS", "parameterValue": "TEMP_A,PRESS_B"},
                                {"parameterName": "TARGETVAR", "parameterValue": "TEMP_A"},
                            ],
                            "outputParameters": [
                                {"parameterName": "TRANSPOSE_TABLE", "parameterValue": "TRANS_CLEAN"},
                            ],
                        }
                    ],
                },
            )

        if path == "/iotAnalysis/analyses/anl-broken":
            if "ui+xml" in accept:
                return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)
            return httpx.Response(
                200,
                json={
                    "id": "anl-broken",
                    "name": "Broken Ensemble",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "steps": [
                        {
                            "id": "s2-bad",
                            "modelStepId": "ENSEMBLE_2",
                            "inputParameters": [
                                {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CHILLER_01,CHILLER_02"},
                                {"parameterName": "INPUTVARS", "parameterValue": "TEMP_A,GHOST_TAG"},
                                {"parameterName": "TARGETVAR", "parameterValue": "MISSING_COL"},
                            ],
                            "outputParameters": [
                                {"parameterName": "TRANSPOSE_TABLE", "parameterValue": "TRANS_BROKEN"},
                            ],
                        }
                    ],
                },
            )

        if path.endswith("/inputs/SM_ASSET_VARIABLE/possibleValues"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"key": "CHILLER_01", "value": "Chiller 1"},
                        {"key": "CHILLER_02", "value": "Chiller 2"},
                    ]
                },
            )

        if path.endswith("/inputs/INPUTVARS/possibleValues"):
            return httpx.Response(
                200,
                json={"items": [{"key": "TEMP_A", "value": "Temp A"}, {"key": "PRESS_B", "value": "Press B"}]},
            )

        if path.endswith("/inputs/STABLE_PERIOD/possibleValues"):
            body = json.loads(request.content)
            vals = body.get("values", {})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"key": "RESOLVEONUI", "value": "true"},
                        {"key": "LibraryName", "value": "QASAnlOut"},
                        {"key": "TableName", "value": vals.get("TRANSPOSE_TABLE", "")},
                        {"key": "KeyColumnName", "value": "DATETIME"},
                        {"key": "ValueColumnName", "value": vals.get("TARGETVAR", "")},
                        {"key": "WhereCondition", "value": 'ASSET="CHILLER_01"'},
                    ]
                },
            )

        if path == "/casManagement/servers/cas-shared-default/caslibs/QASAnlOut/tables/TRANS_CLEAN/columns":
            return httpx.Response(
                200,
                json={"items": [{"name": "DATETIME"}, {"name": "TEMP_A"}, {"name": "PRESS_B"}]},
            )

        if path == "/casManagement/servers/cas-shared-default/caslibs/QASAnlOut/tables/TRANS_BROKEN/columns":
            return httpx.Response(
                200,
                json={"items": [{"name": "DATETIME"}, {"name": "TEMP_A"}]},
            )

        return httpx.Response(404, json={"message": f"Unhandled {path}"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        clean_res = await simulate_step_lookups(client, "anl-clean", step_id="ENSEMBLE_2")
        assert clean_res["status"] == "pass"
        assert clean_res["issues"] == []
        by_param = {p["parameter_name"]: p for p in clean_res["parameters"]}
        assert by_param["SM_ASSET_VARIABLE"]["retained"] is True
        assert by_param["SM_ASSET_VARIABLE"]["multi_value_in_single_select"] is False
        assert by_param["INPUTVARS"]["missing_tokens"] == []
        assert by_param["STABLE_PERIOD"]["stableperiod_meta"]["table_exists"] is True
        assert by_param["STABLE_PERIOD"]["stableperiod_meta"]["column_exists"] is True

        broken_res = await simulate_step_lookups(client, "anl-broken", step_id="ENSEMBLE_2")
        assert broken_res["status"] == "fail"
        assert len(broken_res["issues"]) == 3
        bad_by_param = {p["parameter_name"]: p for p in broken_res["parameters"]}
        assert bad_by_param["SM_ASSET_VARIABLE"]["multi_value_in_single_select"] is True
        assert bad_by_param["SM_ASSET_VARIABLE"]["retained"] is False
        assert bad_by_param["INPUTVARS"]["missing_tokens"] == ["GHOST_TAG"]
        assert bad_by_param["STABLE_PERIOD"]["stableperiod_meta"]["table_exists"] is True
        assert bad_by_param["STABLE_PERIOD"]["stableperiod_meta"]["column_exists"] is False
        assert bad_by_param["STABLE_PERIOD"]["status"] == "fail"


@pytest.mark.asyncio
async def test_audit_folder_analyses_detects_stale_failed_and_broken_xml():
    model_hits = {"detail": 0, "ui": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        accept = request.headers.get("accept", "")

        if path == "/folders/folders/fld-qa/members":
            return httpx.Response(
                200,
                json={
                    "count": 4,
                    "items": [
                        {
                            "id": "m1",
                            "name": "Healthy",
                            "contentType": "analysis",
                            "uri": "/iotAnalysis/analyses/a-ok",
                        },
                        {
                            "id": "m2",
                            "name": "Stale",
                            "contentType": "analysis",
                            "uri": "/iotAnalysis/analyses/a-stale",
                        },
                        {
                            "id": "m3",
                            "name": "BrokenXML",
                            "contentType": "analysis",
                            "uri": "/iotAnalysis/analyses/a-xml",
                        },
                        {
                            "id": "m4",
                            "name": "NotAnAnalysis",
                            "contentType": "report",
                            "uri": "/reports/reports/r1",
                        },
                    ],
                },
            )

        if path == "/iotAnalysisModels/models/ANOMALY_ENSEMBLE":
            if "ui+xml" in accept:
                model_hits["ui"] += 1
                return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)
            model_hits["detail"] += 1
            return httpx.Response(
                200,
                json={"name": "ANOMALY_ENSEMBLE", "modifiedTimeStamp": "2026-12-01T12:00:00Z"},
            )

        if path == "/iotAnalysis/analyses/a-ok":
            return httpx.Response(
                200,
                json={
                    "id": "a-ok",
                    "name": "Healthy",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "modifiedTimeStamp": "2026-12-01T13:00:00Z",
                    "steps": [
                        {
                            "id": "ok-1",
                            "modelStepId": "ENSEMBLE_1",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "DATASOURCE", "parameterValue": "DATASELECTION"},
                                {"parameterName": "PERIODICITY", "parameterValue": "15"},
                            ],
                        },
                        {
                            "id": "ok-2",
                            "modelStepId": "ENSEMBLE_2",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CH1"},
                                {"parameterName": "CONTAMINATION", "parameterValue": "0.05"},
                                {"parameterName": "USE_ROBUST_SCALE", "parameterValue": "0"},
                            ],
                        },
                    ],
                },
            )

        if path == "/iotAnalysis/analyses/a-stale":
            return httpx.Response(
                200,
                json={
                    "id": "a-stale",
                    "name": "Stale",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "modifiedTimeStamp": "2026-11-28T08:00:00Z",
                    "steps": [
                        {
                            "id": "st-1",
                            "modelStepId": "ENSEMBLE_1",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "DATASOURCE", "parameterValue": "DATASELECTION"},
                                {"parameterName": "PERIODICITY", "parameterValue": "15"},
                            ],
                        },
                        {
                            "id": "st-2",
                            "modelStepId": "ENSEMBLE_2",
                            "status": "FAILED",
                            "inputParameters": [
                                {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CH1"},
                            ],
                        },
                    ],
                },
            )

        if path == "/iotAnalysis/analyses/a-xml":
            return httpx.Response(
                200,
                json={
                    "id": "a-xml",
                    "name": "BrokenXML",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "modifiedTimeStamp": "2026-12-01T14:00:00Z",
                    "steps": [
                        {
                            "id": "x-1",
                            "modelStepId": "ENSEMBLE_1",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "DATASOURCE", "parameterValue": "DATASELECTION"},
                                {"parameterName": "PERIODICITY", "parameterValue": "15"},
                            ],
                        },
                        {
                            "id": "x-2",
                            "modelStepId": "ENSEMBLE_2",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CH1"},
                                {"parameterName": "CONTAMINATION", "parameterValue": "0.05"},
                                {"parameterName": "USE_ROBUST_SCALE", "parameterValue": "0"},
                            ],
                        },
                    ],
                },
            )

        if path in (
            "/iotAnalysis/analyses/a-ok/steps/ok-2/outputs",
            "/iotAnalysis/analyses/a-stale/steps/st-2/outputs",
        ):
            return httpx.Response(200, json={"outputValue": '<SASReport><Section label="OK"/></SASReport>'})

        if path == "/iotAnalysis/analyses/a-xml/steps/x-2/outputs":
            return httpx.Response(200, json={"outputValue": '<SASReport><Section label="Bad & Raw"/></SASReport>'})

        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        audit = await audit_folder_analyses(client, "fld-qa", check_outputs=True, check_lookups=False)

    assert audit["folder_id"] == "fld-qa"
    assert audit["total"] == 3
    assert audit["healthy"] == 1
    assert audit["stale"] == 1
    assert audit["failed_steps"] == 1
    assert audit["xml_invalid"] == 1
    assert audit["lookup_broken"] == 0
    assert audit["broken_icu_members"] == []
    assert audit["broken_icu_count"] == 0
    # Model metadata fetched once and cached across all 3 analyses
    assert model_hits == {"detail": 1, "ui": 1}

    by_id = {a["id"]: a for a in audit["analyses"]}
    assert by_id["a-ok"]["healthy"] is True
    assert by_id["a-stale"]["is_stale"] is True
    assert by_id["a-stale"]["failed_steps"][0]["status"] == "FAILED"
    assert {m["parameter"] for m in by_id["a-stale"]["missing_required_params"]} == {
        "CONTAMINATION",
        "USE_ROBUST_SCALE",
    }
    assert by_id["a-xml"]["healthy"] is False
    assert by_id["a-xml"]["output_xml_issues"][0]["valid"] is False


@pytest.mark.asyncio
async def test_rerun_analyses_waves_orders_steps_bounds_concurrency_and_short_circuits():
    executed_steps: dict[str, list[str]] = {"a1": [], "a2": [], "a3": []}
    active = 0
    max_active = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        path = request.url.path

        if path == "/iotAnalysisModels/models/ANOMALY_ENSEMBLE":
            return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)

        # Intentionally return JSON steps OUT OF ORDER (3, 1, 2) to prove strict ordering!
        for aid in ("a1", "a2", "a3"):
            if path == f"/iotAnalysis/analyses/{aid}":
                return httpx.Response(
                    200,
                    json={
                        "id": aid,
                        "name": f"Analysis {aid}",
                        "modelName": "ANOMALY_ENSEMBLE",
                        "steps": [
                            {"id": f"{aid}-s3", "modelStepId": "ENSEMBLE_3"},
                            {"id": f"{aid}-s1", "modelStepId": "ENSEMBLE_1"},
                            {"id": f"{aid}-s2", "modelStepId": "ENSEMBLE_2"},
                        ],
                    },
                )

        if path.endswith("/jobs"):
            parts = path.split("/")
            aid, sid = parts[3], parts[5]
            executed_steps[aid].append(sid)
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return httpx.Response(
                201,
                json={"id": sid, "links": [{"rel": "job", "href": f"/jobExecution/jobs/job-{sid}"}]},
            )

        if path.endswith("/state"):
            job_id = path.split("/")[3]
            if job_id == "job-a2-s2":
                return httpx.Response(200, text="failed")
            return httpx.Response(200, text="completed")

        if path.endswith("/log/content"):
            job_id = path.split("/")[3]
            if job_id == "job-a2-s2":
                return httpx.Response(200, text="NOTE: Starting\nERROR: Singular matrix\n")
            return httpx.Response(200, text="NOTE: Completed cleanly.\n")

        if path.endswith("/outputs"):
            return httpx.Response(200, json={"outputValue": '<SASReport><Section label="Valid"/></SASReport>'})

        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        summary = await rerun_analyses_waves(
            client,
            analysis_ids=["a1", "a2", "a3"],
            start_step=1,
            max_concurrency=2,
            poll_interval_s=0.005,
            timeout_s=10.0,
            verify_outputs=True,
        )

    assert max_active <= 2
    # Strict Step 1 -> Step 2 -> Step 3 execution despite [3, 1, 2] JSON order
    assert executed_steps["a1"] == ["a1-s1", "a1-s2", "a1-s3"]
    assert executed_steps["a3"] == ["a3-s1", "a3-s2", "a3-s3"]
    # Analysis a2 fails on Step 2 and short-circuits (Step 3 never triggered!)
    assert executed_steps["a2"] == ["a2-s1", "a2-s2"]

    assert summary["total_analyses"] == 3
    assert summary["completed_analyses"] == 2
    assert summary["failed_analyses"] == 1
    assert summary["ok_steps"] == 7  # a1(3) + a3(3) + a2(1)
    assert summary["failed_steps"] == 1  # a2 step 2
    assert summary["xml_ok"] == 4  # step 2 & step 3 for a1 and a3
    assert summary["xml_bad"] == 0


@pytest.mark.asyncio
@respx.mock
async def test_update_analysis_step_parameters_76250_backfill_and_single_select_guard(mock_env_vars):
    mcp = FastMCP("iot-qa-update-test")

    async def fake_token(_ctx):
        return "fake-token"

    register(mcp, fake_token)

    analysis_id = "anl-76250"
    step2_id = "step2-uuid"

    respx.get(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/{analysis_id}").mock(
        return_value=Response(
            200,
            headers={"ETag": 'W/"etag-1"'},
            json={
                "id": analysis_id,
                "name": "Ensemble Upgrade",
                "modelName": "ANOMALY_ENSEMBLE",
                "steps": [
                    {
                        "id": step2_id,
                        "modelStepId": "ENSEMBLE_2",
                        "inputParameters": [
                            {"parameterName": "SM_ASSET_VARIABLE", "parameterValue": "CHILLER_01"},
                        ],
                    }
                ],
            },
        )
    )
    respx.get(f"{VIYA_ENDPOINT}/iotAnalysisModels/models/ANOMALY_ENSEMBLE").mock(
        return_value=Response(200, text=SAMPLE_MODEL_UI_XML)
    )

    put_attempts: list[dict] = []

    def handle_put(request: httpx.Request) -> Response:
        body = json.loads(request.content)
        put_attempts.append(body)
        params = {p["parameterName"]: p["parameterValue"] for p in body["steps"][0]["inputParameters"]}
        if "CONTAMINATION" not in params or "USE_ROBUST_SCALE" not in params:
            return Response(
                400,
                json={
                    "errorCode": 76250,
                    "message": "One or more required input parameter is missing.",
                },
            )
        return Response(200, json=body)

    respx.put(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/{analysis_id}").mock(side_effect=handle_put)

    async with Client(mcp) as client:
        # 1. strict_single_select blocks comma-separated values on SINGLESELECT without sending PUT
        blocked = (
            await client.call_tool(
                "update_analysis_step_parameters_tool",
                {
                    "analysis_id": analysis_id,
                    "step_id": "ENSEMBLE_2",
                    "parameters": {"SM_ASSET_VARIABLE": "CHILLER_01,CHILLER_02"},
                },
            )
        ).data
        assert blocked["status"] == "error"
        assert blocked["error"] == "multi_value_in_single_select"
        assert blocked["invalid_parameters"][0]["parameter"] == "SM_ASSET_VARIABLE"
        assert len(put_attempts) == 0

        # 2. Comma-separated value on MULTISELECT is allowed, and 76250 triggers automatic backfill + retry
        updated = (
            await client.call_tool(
                "update_analysis_step_parameters_tool",
                {
                    "analysis_id": analysis_id,
                    "step_id": "ENSEMBLE_2",
                    "parameters": {"INPUTVARS": "TEMP_A,PRESS_B"},
                },
            )
        ).data
        assert len(put_attempts) == 2
        assert set(updated["backfilled_parameters"]) == {"CONTAMINATION", "USE_ROBUST_SCALE"}
        saved_params = {p["parameterName"]: p["parameterValue"] for p in updated["steps"][0]["inputParameters"]}
        assert saved_params["INPUTVARS"] == "TEMP_A,PRESS_B"
        assert saved_params["CONTAMINATION"] == "0.05"
        assert saved_params["USE_ROBUST_SCALE"] == "0"


@pytest.mark.asyncio
@respx.mock
async def test_mcp_registered_qa_tools_end_to_end(mock_env_vars):
    mcp = FastMCP("iot-qa-tools-test")

    async def fake_token(_ctx):
        return "fake-token"

    register(mcp, fake_token)

    respx.get(f"{VIYA_ENDPOINT}/folders/folders/fld-1/members").mock(
        return_value=Response(
            200,
            json={
                "count": 2,
                "items": [
                    {"id": "m1", "name": "Fresh", "contentType": "analysis", "uri": "/iotAnalysis/analyses/a-fresh"},
                    {"id": "m2", "name": "Stale", "contentType": "analysis", "uri": "/iotAnalysis/analyses/a-stale"},
                ],
            },
        )
    )
    respx.post(f"{VIYA_ENDPOINT}/iotAnalysis/folderMembers").mock(return_value=Response(404))
    respx.get(f"{VIYA_ENDPOINT}/iotAnalysisModels/models/ANOMALY_ENSEMBLE").mock(
        side_effect=lambda req: (
            Response(200, text=SAMPLE_MODEL_UI_XML)
            if "ui+xml" in req.headers.get("accept", "")
            else Response(200, json={"name": "ANOMALY_ENSEMBLE", "modifiedTimeStamp": "2026-12-01T12:00:00Z"})
        )
    )
    respx.get(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/a-fresh").mock(
        side_effect=lambda req: (
            Response(200, text=SAMPLE_MODEL_UI_XML)
            if "ui+xml" in req.headers.get("accept", "")
            else Response(
                200,
                json={
                    "id": "a-fresh",
                    "name": "Fresh",
                    "modelName": "ANOMALY_ENSEMBLE",
                    "modifiedTimeStamp": "2026-12-01T15:00:00Z",
                    "steps": [
                        {
                            "id": "f-s1",
                            "modelStepId": "ENSEMBLE_1",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "DATASOURCE", "parameterValue": "DATASELECTION"},
                                {"parameterName": "PERIODICITY", "parameterValue": "15"},
                            ],
                        }
                    ],
                },
            )
        )
    )
    respx.get(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/a-stale").mock(
        return_value=Response(
            200,
            json={
                "id": "a-stale",
                "name": "Stale",
                "modelName": "ANOMALY_ENSEMBLE",
                "modifiedTimeStamp": "2026-11-01T10:00:00Z",
                "steps": [
                    {
                        "id": "st-s1",
                        "modelStepId": "ENSEMBLE_1",
                        "status": "COMPLETED",
                        "inputParameters": [
                            {"parameterName": "DATASOURCE", "parameterValue": "DATASELECTION"},
                            {"parameterName": "PERIODICITY", "parameterValue": "15"},
                        ],
                    }
                ],
            },
        )
    )
    respx.post(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/a-fresh/steps/f-s1/outputs").mock(
        return_value=Response(200, json={"outputValue": "<SASReport/>"})
    )
    respx.post(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/a-stale/steps/st-s1/outputs").mock(
        return_value=Response(200, json={"outputValue": "<SASReport/>"})
    )
    respx.post(f"{VIYA_ENDPOINT}/iotAnalysis/analyses/a-stale/steps/st-s1/jobs").mock(
        return_value=Response(201, json={"jobId": "job-st-1"})
    )
    respx.get(f"{VIYA_ENDPOINT}/jobExecution/jobs/job-st-1/state").mock(
        return_value=Response(200, text="completed")
    )
    respx.get(f"{VIYA_ENDPOINT}/jobExecution/jobs/job-st-1/log/content").mock(
        return_value=Response(200, text="NOTE: OK\n")
    )

    async with Client(mcp) as client:
        tools = {t.name for t in await client.list_tools()}
        assert "test_iot_step_lookups" in tools
        assert "audit_iot_folder_analyses" in tools
        assert "rerun_iot_analyses_batch" in tools

        lkp = (await client.call_tool("test_iot_step_lookups", {"analysis_id": "a-fresh"})).data
        assert lkp["status"] == "pass"

        audit = (await client.call_tool("audit_iot_folder_analyses", {"folder_id": "fld-1"})).data
        assert audit["total"] == 2
        assert audit["stale"] == 1
        assert audit["healthy"] == 1

        batch = (
            await client.call_tool(
                "rerun_iot_analyses_batch",
                {"folder_id": "fld-1", "only_stale": True, "verify_outputs": True},
            )
        ).data
        assert batch["total_analyses"] == 1
        assert batch["completed_analyses"] == 1
        assert batch["skipped_fresh"] == 1
        assert batch["results"][0]["analysis_id"] == "a-stale"


@pytest.mark.asyncio
async def test_edge_cases_lookups_audit_and_waves():
    """Cover edge cases: RESOLVEONUI leaks, missing CAS tables, fallback polling/logs, and start_step."""
    edge_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <AnalysisModel>
      <Steps>
        <Step id="EDGE_1">
          <Parameters>
            <Parameter name="SINGLE_P" required="true" displayControl="SINGLESELECT">
              <DefaultValues><Values key="A"/><Values key="B"/></DefaultValues>
              <LookupMetadata id="L1"><Rest><URI>/x</URI></Rest></LookupMetadata>
            </Parameter>
            <Parameter name="MULTI_P" required="false" displayControl="MULTISELECT">
              <LookupMetadata id="L2"><CASTable><LibraryName>Q</LibraryName></CASTable></LookupMetadata>
            </Parameter>
            <Parameter name="STABLE_P" required="false" displayControl="STABLEPERIOD">
              <LookupMetadata id="L3" type="CASTABLE"/>
            </Parameter>
            <Parameter name="HTTP_ERR_P" required="false" displayControl="DROPDOWN">
              <LookupMetadata id="L4" type="RESTAPI"/>
            </Parameter>
            <Parameter name="OTHER_P" required="false" displayControl="MULTIINPCHKTABLE">
              <LookupMetadata id="L5" type="RESTAPI"/>
            </Parameter>
          </Parameters>
        </Step>
      </Steps>
    </AnalysisModel>
    """
    parsed = parse_model_ui_steps(edge_xml)
    assert parsed[0]["order"] == 1
    by_name = {p["name"]: p for p in parsed[0]["parameters"]}
    assert by_name["SINGLE_P"]["lookupType"] == "RESTAPI"
    assert by_name["SINGLE_P"]["defaultValue"] == "A,B"
    assert by_name["MULTI_P"]["lookupType"] == "CASTABLE"
    assert validate_live_output_xml("")["valid"] is False

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        accept = request.headers.get("accept", "")

        if path == "/iotAnalysis/analyses/edge-1":
            if "ui+xml" in accept:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "id": "edge-1",
                    "name": "Edge",
                    "modelName": "EDGE_MODEL",
                    "modifiedTimeStamp": "not-an-iso-ts",
                    "steps": [
                        {
                            "id": "es-1",
                            "modelStepId": "EDGE_1",
                            "status": "COMPLETED",
                            "inputParameters": [
                                {"parameterName": "SINGLE_P", "parameterValue": "X"},
                                {"parameterName": "MULTI_P", "parameterValue": "T1,T2"},
                                {"parameterName": "HTTP_ERR_P", "parameterValue": "V"},
                            ],
                        }
                    ],
                },
            )

        if path == "/iotAnalysisModels/models/EDGE_MODEL":
            if "ui+xml" in accept:
                return httpx.Response(200, text=edge_xml)
            return httpx.Response(200, json={"name": "EDGE_MODEL", "modifiedTimeStamp": "zzz-newer"})

        if path.endswith("/inputs/SINGLE_P/possibleValues") or path.endswith("/inputs/MULTI_P/possibleValues"):
            return httpx.Response(
                200,
                json={"possibleValues": [{"id": "RESOLVEONUI", "name": "true"}]},
            )
        if path.endswith("/inputs/STABLE_P/possibleValues"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"key": "LibraryName", "value": "QASAnlOut"},
                        {"key": "TableName", "value": "MISSING_TBL"},
                        {"key": "ValueColumnName", "value": "COL1"},
                    ]
                },
            )
        if path.endswith("/inputs/HTTP_ERR_P/possibleValues"):
            return httpx.Response(500, json={"message": "boom"})
        if path.endswith("/inputs/OTHER_P/possibleValues"):
            return httpx.Response(200, json=["RAW_ITEM"])
        if path == "/casManagement/servers/cas-shared-default/caslibs/QASAnlOut/tables/MISSING_TBL/columns":
            return httpx.Response(404)
        if path == "/folders/folders/fld-edge/members":
            return httpx.Response(
                200,
                json={
                    "count": 1,
                    "items": [
                        {
                            "id": "m1",
                            "name": "Edge",
                            "contentType": "analysis",
                            "uri": "/iotAnalysis/analyses/edge-1",
                        }
                    ],
                },
            )
        if path == "/iotAnalysis/analyses/edge-1/steps/es-1/outputs":
            return httpx.Response(500)
        if path == "/iotAnalysis/analyses/edge-1/steps/es-1/jobs":
            return httpx.Response(
                201,
                json={"links": [{"rel": "job", "href": "/jobExecution/jobs/job-fallback"}]},
            )
        if path == "/jobExecution/jobs/job-fallback/state":
            return httpx.Response(404)
        if path == "/jobExecution/jobs/job-fallback":
            return httpx.Response(
                200,
                json={
                    "id": "job-fallback",
                    "state": "completed",
                    "links": [{"rel": "log", "href": "/files/files/log-obj"}],
                },
            )
        if path == "/jobExecution/jobs/job-fallback/log/content":
            return httpx.Response(404)
        if path == "/files/files/log-obj":
            return httpx.Response(
                200,
                json={"links": [{"rel": "content", "href": "/files/files/log-obj/content"}]},
            )
        if path == "/files/files/log-obj/content":
            return httpx.Response(200, json={"items": [{"line": "NOTE: ok"}]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        # Unknown step returns fail
        bad_step = await simulate_step_lookups(client, "edge-1", step_id="NOPE")
        assert bad_step["status"] == "fail"

        # RESOLVEONUI leaks, missing CAS table, and HTTP 500 lookup errors all detected
        lkp = await simulate_step_lookups(client, "edge-1")
        assert lkp["status"] == "fail"
        assert len(lkp["issues"]) == 4

        # Audit with check_lookups=True and model filter
        audit_filtered = await audit_folder_analyses(client, "fld-edge", model_name="OTHER_MODEL")
        assert audit_filtered["total"] == 0

        audit_full = await audit_folder_analyses(client, "fld-edge", check_outputs=True, check_lookups=True)
        assert audit_full["total"] == 1
        assert audit_full["stale"] == 1
        assert audit_full["xml_invalid"] == 1
        assert audit_full["lookup_broken"] == 1

        # Rerun fallback job polling (/state 404 -> /jobs/{id}) + log link + outputs HTTP 500
        wave = await rerun_analyses_waves(
            client,
            analysis_ids=["edge-1", "missing-anl"],
            start_step=1,
            max_concurrency=2,
            poll_interval_s=0.005,
            timeout_s=5.0,
            verify_outputs=True,
        )
        assert wave["completed_analyses"] == 1
        assert wave["failed_analyses"] == 1
        assert wave["xml_bad"] == 1


@pytest.mark.asyncio
async def test_audit_folder_analyses_detects_broken_icu_members():
    """POST /iotAnalysis/folderMembers detects broken DS/report members with iot-analysis-api-icu.* displayType."""
    folder_members_calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/folders/folders/fld-icu/members":
            return httpx.Response(200, json={"count": 0, "items": []})
        if request.method == "POST" and path == "/iotAnalysis/folderMembers":
            folder_members_calls.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "anl-1",
                            "name": "Valid Analysis",
                            "type": "analysis",
                            "displayType": "Analysis",
                        },
                        {
                            "id": "ds-bad-1",
                            "name": "Orphaned DS",
                            "type": "dataSelection",
                            "displayType": "iot-analysis-api-icu.type.dataselection.msg",
                        },
                        {
                            "id": "rep-bad-1",
                            "name": "Standalone VA Report",
                            "type": "report",
                            "displayType": "iot-analysis-api-icu.type.report.msg",
                        },
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        audit = await audit_folder_analyses(client, "fld-icu", check_outputs=False, check_lookups=False)

    assert folder_members_calls == [{"resources": ["fld-icu"]}]
    assert audit["broken_icu_count"] == 2
    assert len(audit["broken_icu_members"]) == 2
    by_id = {m["id"]: m for m in audit["broken_icu_members"]}
    assert set(by_id) == {"ds-bad-1", "rep-bad-1"}
    assert by_id["ds-bad-1"]["displayType"] == "iot-analysis-api-icu.type.dataselection.msg"
    assert by_id["ds-bad-1"]["name"] == "Orphaned DS"
    assert "remove_folder_member_tool" in by_id["ds-bad-1"]["remediation"]
    assert by_id["rep-bad-1"]["displayType"] == "iot-analysis-api-icu.type.report.msg"
    assert by_id["rep-bad-1"]["name"] == "Standalone VA Report"
    assert "move_folder_member_tool" in by_id["rep-bad-1"]["remediation"]


@pytest.mark.asyncio
async def test_fetch_job_log_error_count_ignores_source_put_error_and_counts_real_errors():
    """SAS source lines like `1921  %put ERROR: %str( );` must not count as log errors."""
    logs_by_job = {
        "job-source-only": "NOTE: Starting\n1921  %put ERROR: %str( );\nNOTE: Completed cleanly.\n",
        "job-real-errors": (
            "NOTE: Starting\n"
            "1921  %put ERROR: %str( );\n"
            "ERROR: Singular matrix\n"
            "ERROR 180-322: Bad syntax\n"
            "NOTE: Finished.\n"
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/iotAnalysis/analyses/anl-log":
            return httpx.Response(
                200,
                json={
                    "id": "anl-log",
                    "name": "Log Check",
                    "modelName": "FLEET_CMD",
                    "steps": [{"id": "s1", "modelStepId": "FLEET_CMD_1"}],
                },
            )
        if path == "/iotAnalysisModels/models/FLEET_CMD":
            return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)
        if path == "/iotAnalysis/analyses/anl-log/steps/s1/jobs":
            return httpx.Response(
                201,
                json={"links": [{"rel": "job", "href": "/jobExecution/jobs/job-source-only"}]},
            )
        if path == "/jobExecution/jobs/job-source-only/state":
            return httpx.Response(200, text="completed")
        if path.startswith("/jobExecution/jobs/") and path.endswith("/log/content"):
            job_id = path.split("/")[3]
            return httpx.Response(200, text=logs_by_job[job_id])
        if path == "/iotAnalysis/analyses/anl-log/steps/s1/outputs":
            return httpx.Response(200, json={"outputValue": '<SASReport><Section label="OK"/></SASReport>'})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://mock.viya") as client:
        assert await _fetch_job_log_error_count(client, "job-source-only") == 0
        assert await _fetch_job_log_error_count(client, "job-real-errors") == 2

        wave = await rerun_analyses_waves(
            client,
            analysis_ids=["anl-log"],
            start_step=1,
            poll_interval_s=0.005,
            timeout_s=5.0,
            verify_outputs=True,
        )
        assert wave["completed_analyses"] == 1
        assert wave["results"][0]["steps"][0]["error_lines"] == 0


@pytest.mark.asyncio
async def test_get_cached_model_meta_sends_model_json_accept_header():
    """_get_cached_model_meta must advertise application/vnd.sas.iot.analysis.model+json."""
    accept_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/iotAnalysisModels/models/FLEET_CMD":
            accept = request.headers.get("accept", "")
            accept_headers.append(accept)
            if "ui+xml" in accept:
                return httpx.Response(200, text=SAMPLE_MODEL_UI_XML)
            return httpx.Response(
                200,
                json={"name": "FLEET_CMD", "modifiedTimeStamp": "2026-12-08T12:00:00Z"},
            )
        return httpx.Response(404)

    cache: dict = {}
    locks: dict = {}
    locks_guard = asyncio.Lock()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://mock.viya") as client:
        meta = await _get_cached_model_meta(client, "FLEET_CMD", cache, locks, locks_guard)

    assert meta["modifiedTimeStamp"] == "2026-12-08T12:00:00Z"
    assert any("application/vnd.sas.iot.analysis.model+json" in h for h in accept_headers)



