"""Streamable HTTP MCP: calculation and plotting only (specs/03-design/interfaces.md §3.2)."""

from __future__ import annotations

import re
import csv
import io
import os

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from pipe_assessment_mcp import storage
from pipe_assessment_mcp.defects import InputError, resolve_inputs
from pipe_assessment_mcp.domain import (
    evaluate,
    missing_fields,
    result_id,
    rulebook,
    substitution_text,
    suggest_ri_baseline,
    sweep_reading,
    worksheet,
)

load_dotenv()

server = FastMCP(
    "pipe-assessment-mcp",
    host=os.getenv("MCP_HOST", "127.0.0.1"),
    port=int(os.getenv("MCP_PORT", "8001")),
    stateless_http=True,
    json_response=True,
)


@server.custom_route("/health", methods=["GET"])
async def health_check(request):  # noqa: ARG001
    from starlette.responses import JSONResponse

    root = storage.data_root()
    return JSONResponse(
        {
            "status": "ok",
            "service": "pipe-assessment-mcp",
            "data_dir": str(root),
        }
    )


@server.custom_route("/artifacts/{resource_id}", methods=["GET"])
async def artifact(request):
    from starlette.responses import FileResponse, Response

    resource_id = request.path_params["resource_id"]
    if not re.fullmatch(r"[0-9a-f]{64}", resource_id):
        return Response(status_code=404)
    path = storage.artifact_path(resource_id)
    if path.with_suffix(".svg").is_file():
        return FileResponse(path.with_suffix(".svg"), media_type="image/svg+xml")
    return (
        FileResponse(path, media_type="image/png")
        if path.is_file()
        else Response(status_code=404)
    )


def _schema_payload(rule, calculation_type, mode, status):
    paired = rule.get("paired_defect_rules") or {}
    return dict(
        calculation_type=calculation_type,
        status=status,
        fields=rule["fields"],
        formula=rule.get("formula"),
        rule_version=rule["version"],
        evidence=rule.get("evidence", []),
        rule_mode=mode,
        alternate_inputs=(
            {
                "grades": paired["grades"],
                "soil_columns": list(paired["soils"]),
                "soil_values": paired.get("soils") or {},
                "answer_basis": paired.get("answer_basis") or [],
            }
            if calculation_type == "RI" and not rule.get("fixture_only") and paired
            else {}
        ),
    )


@server.tool()
def get_calculation_schema(
    calculation_type: str,
    rule_version: str | None = None,
    include_worksheet: bool = False,
) -> dict:
    rule = rulebook(calculation_type, rule_version)
    if rule:
        return _schema_payload(
            rule,
            calculation_type,
            "fixture" if rule.get("fixture_only") else "published",
            "approved",
        )
    draft = worksheet(calculation_type, rule_version) if include_worksheet else None
    if draft and draft.get("fields"):
        return _schema_payload(draft, calculation_type, "worksheet", "worksheet")
    return dict(
        calculation_type=calculation_type,
        status="pending_review",
        fields=[],
        reason="公式、分值表及算例尚未完成人工双重复核。",
    )


@server.tool()
def lookup_defect_score(defect: str, grade: int, rule_version: str) -> dict:
    rule = rulebook("defect_score", rule_version) or worksheet(
        "defect_score", rule_version
    )
    if not rule:
        return {"error": "RULE_NOT_PUBLISHED"}
    rows = [r for r in rule["rows"] if r["defect"] == defect and r["grade"] == grade]
    if len(rows) != 1:
        return {"error": "AMBIGUOUS_MAPPING", "candidates": rows}
    return {"row": rows[0], "rule_version": rule_version}


@server.tool()
def suggest_ri_sweep_baseline(rule_version: str, k_values: list[str]) -> dict:
    """Choose fixed parameters for an illustrative RI sensitivity analysis."""
    rule = rulebook("RI", rule_version) or worksheet("RI", rule_version)
    if not rule or rule.get("fixture_only"):
        return {"error": "RULE_NOT_AVAILABLE"}
    if not 2 <= len(k_values) <= 100:
        return {"error": "INVALID_PARAMETER"}
    try:
        proposal = suggest_ri_baseline(rule, k_values)
    except ValueError:
        return {"error": "INVALID_PARAMETER"}
    return proposal or {"error": "NO_DEMO_BASELINE"}


@server.tool()
def calculate_index(
    calculation_type: str, rule_version: str, parameters: dict, idempotency_key: str
) -> dict:
    rule = rulebook(calculation_type, rule_version) or worksheet(
        calculation_type, rule_version
    )
    if not rule or calculation_type not in {"RI", "MI"}:
        return {"error": "RULE_NOT_PUBLISHED"}
    raw = parameters
    try:
        parameters, derivation = resolve_inputs(rule, raw, lookup_defect_score)
    except InputError as exc:
        return exc.payload
    except (ValueError, TypeError):
        return {"error": "INVALID_PARAMETER", "message": "原始参数格式不正确"}
    missing = missing_fields(rule["fields"], parameters)
    if missing:
        return {"error": "MISSING_PARAMETERS", "fields": missing}
    try:
        result = evaluate(rule, parameters)
    except ValueError as exc:
        return {"error": "INVALID_PARAMETER", "message": str(exc)}
    result.update(
        calculation_type=calculation_type,
        rule_version=rule_version,
        input_hash=result_id(
            {
                "rule_version": rule_version,
                "calculation_type": calculation_type,
                "parameters": raw,
            }
        ),
        source_parameters=raw,
        parameter_trace=[
            {
                "name": f["name"],
                "value": parameters[f["name"]],
                "unit": f.get("unit"),
                "evidence_refs": f.get("evidence_refs", []),
            }
            for f in rule["fields"]
        ],
        intermediate_steps=derivation
        + [
            {"parameter": name, "contribution": value}
            for name, value in result["contributions"].items()
        ],
        recommendation=result["advice"],
        substitution=substitution_text(
            rule, parameters, result["contributions"], result["value"]
        ),
    )
    digest = result_id(result)
    conflict = storage.save_result(idempotency_key, digest, result)
    if conflict:
        return {
            "error": conflict,
            "message": "同一计算请求已保存过结果，且与本次数值不一致。",
        }
    return result | {"result_id": digest}


@server.tool()
def plot_curve(
    result_ids: list[str],
    axis: str | None = None,
    x_axis: str | None = None,
    y_axis: str | None = None,
    fixed_parameters_summary: str | None = None,
    rule_version: str | None = None,
) -> dict:
    """Prepare curve data from stored results. Prefer x_axis; `axis` kept as transitional alias."""
    independent = x_axis or axis
    if independent not in {"T", "K"} or not 2 <= len(result_ids) <= 100:
        return {"error": "INVALID_PARAMETER"}
    if axis and x_axis and axis != x_axis:
        return {"error": "INVALID_PARAMETER"}

    rows = storage.load_results_by_digest(result_ids)
    if rows is None:
        return {"error": "RESULT_NOT_FOUND"}
    first = rows[0]
    dependent = first["calculation_type"]
    if (rule_version and rule_version != first["rule_version"]) or (
        y_axis and y_axis != dependent
    ):
        return {"error": "INCONSISTENT_POINTS"}

    def fixed(row):
        return (
            row["calculation_type"],
            row["rule_version"],
            {k: v for k, v in row["parameters"].items() if k != independent},
        )

    if any(
        independent not in r["parameters"] or fixed(r) != fixed(first) for r in rows
    ):
        return {"error": "INCONSISTENT_POINTS"}
    points = [(r["parameters"][independent], r["value"]) for r in rows]
    output = io.StringIO()
    csv.writer(output).writerows([(independent, dependent), *points])
    payload = dict(
        chart_type="line",
        points=points,
        result_ids=result_ids,
        x_axis=independent,
        y_axis=dependent,
        rule_version=rule_version or first.get("rule_version"),
        csv=output.getvalue(),
    )
    if fixed_parameters_summary:
        payload["fixed_parameters_summary"] = fixed_parameters_summary
    version = rule_version or first.get("rule_version")
    try:
        rule = rulebook(dependent, version) or worksheet(dependent, version)
    except ValueError:
        rule = None
    reading = sweep_reading(rule, independent, rows) if rule else {}
    if reading.get("guides"):
        payload["guides"] = reading["guides"]
    if reading:
        payload["reading"] = {key: value for key, value in reading.items() if key != "guides"}
    return payload


@server.tool()
def plot_comparison(entries: list[dict], layout: str = "table") -> dict:
    """Validate comparison data for the frontend renderer."""
    if layout not in {"table", "selection"} or not 1 <= len(entries) <= 144:
        return {"error": "INVALID_PARAMETER"}
    fields = ("topic", "dimension", "text")
    if any(not isinstance(entry.get(k), str) for entry in entries for k in fields):
        return {"error": "INVALID_PARAMETER"}
    return {"chart_type": layout, "entries": [{k: entry[k] for k in fields} for entry in entries]}


def main() -> None:
    storage.data_root()
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
