"""Decimal evaluator for versioned, reviewed index rules with confirmed factors."""

import hashlib
import json
import os
from decimal import Decimal, InvalidOperation
from math import ceil, floor
from pathlib import Path

PDF_SHA = "caf966e093bb99f59e73aa3b48a617b7fb08407b56a06b54036c26c27071178a"

ROOT = Path(__file__).resolve().parents[1]


def _rule_search_paths(kind):
    """Yield candidate rule JSON paths. Fixtures only under RULE_FIXTURE=1; never worksheets/."""
    names = (f"{kind}.json", f"{kind}.min.json")
    if os.environ.get("RULE_FIXTURE") == "1":
        fixture_dir = ROOT / "agentEval" / "fixtures" / "rules"
        for name in names:
            yield fixture_dir / name, True
    if os.environ.get("RULES_DIR"):
        dirs = [Path(os.environ["RULES_DIR"])]
    else:
        mcp_rules = ROOT / "pipe_assessment_mcp" / "rules"
        dirs = [mcp_rules / "published"]
    for rules_dir in dirs:
        for name in names:
            path = rules_dir / name
            # Worksheets and reviews are never loadable production paths.
            if "worksheets" in path.parts or "reviews" in path.parts:
                continue
            yield path, False


def _case_value_grade(case):
    expected = case.get("expected") or {}
    return case.get("value", expected.get("RI") or expected.get("value")), case.get(
        "grade", expected.get("grade")
    )


def worksheet(kind, version=None):
    """Load a review worksheet for interactive derivation. Not a published rule."""
    if kind not in {"RI", "MI", "defect_score"}:
        raise ValueError("未知规则")
    path = (
        ROOT
        / "pipe_assessment_mcp"
        / "rules"
        / "worksheets"
        / f"{kind}.pending.json"
    )
    if not path.is_file():
        return None
    rule = json.loads(path.read_bytes())
    if version and rule.get("version") != version:
        return None
    cap = (rule.get("paired_defect_rules") or {}).get("score_cap", "10")
    rule["fields"] = [
        dict(field, maximum=cap) if field.get("maximum") is None else dict(field)
        for field in rule.get("fields") or []
    ]
    return rule


def rulebook(kind, version=None):
    if kind not in {"RI", "MI", "defect_score"}:
        raise ValueError("未知规则")
    for file, fixture_mode in _rule_search_paths(kind):
        if not file.is_file():
            continue
        rule = json.loads(file.read_bytes())
        if rule.get("status") != "approved":
            continue
        if fixture_mode:
            if not rule.get("fixture_only"):
                continue
        else:
            from pipe_assessment_mcp.validate_rules import validate_package

            if validate_package(file):
                continue
            if rule.get("fixture_only"):
                continue
            if (
                rule.get("source_hash") != PDF_SHA
                or len(set(rule.get("reviewers", []))) < 2
                or not rule.get("reference_cases")
                or not rule.get("evidence")
            ):
                continue
        if version and rule.get("version") != version:
            continue
        if kind in {"RI", "MI"}:
            if any(
                field.get("minimum") is None or field.get("maximum") is None
                for field in rule["fields"]
            ):
                continue
            cases = rule.get("reference_cases") or []
            if not fixture_mode and not cases:
                continue
            ok = True
            for case in cases:
                value, grade = _case_value_grade(case)
                result = evaluate(rule, case["parameters"])
                if (
                    numeric(result["value"]) != numeric(value)
                    or result["grade"] != grade
                ):
                    ok = False
                    break
            if not ok:
                continue
        return rule
    return None


def missing_fields(fields, values):
    return [
        field
        for field in fields
        if field["name"] not in values or values[field["name"]] is None
    ]


def numeric(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("参数须为有限数值") from exc
    if not result.is_finite():
        raise ValueError("参数须为有限数值")
    return result


def plain_number(value):
    text = format(numeric(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def substitution_text(rule, parameters, contributions, total):
    """拼出代入式。各项乘积使用 evaluate 已经算好的贡献。"""
    names = [field["name"] for field in rule["fields"]]
    terms = " + ".join(
        f"{plain_number(rule['coefficients'][name])}×{plain_number(parameters[name])}"
        for name in names
    )
    parts = " + ".join(plain_number(contributions[name]) for name in names)
    left = str(rule.get("formula") or "").split("=", 1)[0].strip() or "指数"
    return f"{left} = {terms} = {parts} = {plain_number(total)}"


def band_span(bands, total):
    lower = Decimal(0)
    previous = None
    for index, band in enumerate(bands or []):
        upper = band.get("upper")
        if upper is None or numeric(total) <= numeric(upper):
            return dict(index=index, lower=lower, band=band, previous=previous)
        previous = band
        lower = numeric(upper)
    if not bands:
        return None
    last = len(bands) - 1
    return dict(index=last, lower=lower, band=bands[last], previous=previous)


def structural_grade(bands, value):
    found = band_span(bands, value)
    if not found:
        return None
    band = found["band"]
    upper = band.get("upper")
    return dict(
        structural_grade=band["grade"],
        structural_lower=plain_number(found["lower"]),
        structural_upper=None if upper is None else plain_number(upper),
        evidence="表8.3.3-1",
    )


def _largest_contribution(row, axis):
    best = None
    for step in row.get("intermediate_steps") or []:
        name = step.get("parameter")
        if not name or name == axis or step.get("contribution") is None:
            continue
        if best is None or abs(numeric(step["contribution"])) > abs(numeric(best["contribution"])):
            best = step
    if not best:
        return None
    return {"name": best["parameter"], "contribution": plain_number(best["contribution"])}


def sweep_reading(rule, axis, rows):
    """由已算出的各点、系数和分档得到直线式与跨越下一等级的阈值。"""
    coefficients = rule.get("coefficients") or {}
    bands = rule.get("bands") or []
    if axis not in coefficients or len(rows) < 2 or not bands:
        return {}
    coeff = numeric(coefficients[axis])
    ordered = sorted(rows, key=lambda row: numeric(row["parameters"][axis]))
    intercept = numeric(ordered[0]["value"]) - coeff * numeric(
        ordered[0]["parameters"][axis]
    )
    if any(
        numeric(row["value"]) != intercept + coeff * numeric(row["parameters"][axis])
        for row in ordered
    ):
        return {}
    dependent = ordered[0].get("calculation_type") or ""
    driver = _largest_contribution(ordered[0], axis)
    reading = dict(
        intercept=plain_number(intercept),
        coefficient=plain_number(coeff),
        expression=f"{dependent} = {plain_number(intercept)} + {plain_number(coeff)}×{axis}",
        from_value=plain_number(ordered[0]["value"]),
        to_value=plain_number(ordered[-1]["value"]),
        span=plain_number(numeric(ordered[-1]["value"]) - numeric(ordered[0]["value"])),
    )
    if driver:
        reading["driver"] = driver
    fixed = [
        {"name": step["parameter"], "contribution": plain_number(step["contribution"])}
        for step in ordered[0].get("intermediate_steps") or []
        if step.get("parameter")
        and step.get("parameter") != axis
        and step.get("contribution") is not None
    ]
    if fixed:
        reading["fixed_contributions"] = fixed
    soils = (rule.get("paired_defect_rules") or {}).get("soils") or {}
    if axis == "T" and soils:
        soil_values = [numeric(value) for value in soils.values()]
        reading["table_max"] = plain_number(max(soil_values))
        reading["table_min"] = plain_number(min(soil_values))
    if len({row["grade"] for row in ordered}) != 1:
        values = [numeric(row["value"]) for row in ordered]
        lower, upper = min(values), max(values)
        reading["guides"] = [
            dict(value=plain_number(band["upper"]), label=f"{band['grade']}/{next_band['grade']}")
            for band, next_band in zip(bands, bands[1:])
            if band.get("upper") is not None and lower <= numeric(band["upper"]) < upper
        ]
        return reading
    found = band_span(bands, ordered[0]["value"])
    band = found["band"]
    reading["grade"] = band["grade"]
    reading["band_lower"] = plain_number(found["lower"])
    upper = band.get("upper")
    if upper is not None:
        reading["band_upper"] = plain_number(upper)
    if upper is not None and coeff > 0 and found["index"] + 1 < len(bands):
        threshold = (numeric(upper) - intercept) / coeff
        reading["cross_above"] = dict(
            axis=axis,
            above=plain_number(threshold),
            grade=bands[found["index"] + 1]["grade"],
        )
    if coeff > 0 and found["lower"] > 0 and found.get("previous"):
        downward = (found["lower"] - intercept) / coeff
        reading["cross_below"] = dict(
            axis=axis,
            at_or_below=plain_number(downward),
            grade=found["previous"]["grade"],
        )
    guides = []
    if found["lower"] > 0 and found["previous"]:
        guides.append(
            dict(
                value=plain_number(found["lower"]),
                label=f"{found['previous']['grade']}/{band['grade']}",
            )
        )
    if upper is not None and found["index"] + 1 < len(bands):
        guides.append(
            dict(
                value=plain_number(upper),
                label=f"{band['grade']}/{bands[found['index'] + 1]['grade']}",
            )
        )
    if guides:
        reading["guides"] = guides
    return reading


def evaluate(rule, parameters):
    if missing_fields(rule["fields"], parameters):
        raise ValueError("缺少参数")
    trace = {}
    for field in rule["fields"]:
        name = field["name"]
        value = numeric(parameters[name])
        if value < numeric(field["minimum"]) or value > numeric(field["maximum"]):
            raise ValueError(f"{name} 超出范围")
        if "enum" in field and value not in map(numeric, field["enum"]):
            raise ValueError(f"{name} 不在已审核分档内")
        trace[name] = str(value * numeric(rule["coefficients"][name]))
    total = sum(map(Decimal, trace.values()))
    found = band_span(rule["bands"], total)
    if not found:
        raise ValueError("规则没有分档")
    band = found["band"]
    upper = band.get("upper")
    return dict(
        value=str(total),
        grade=band["grade"],
        advice=band["advice"],
        formula=rule["formula"],
        parameters=parameters,
        contributions=trace,
        evidence=rule.get("evidence") or [],
        index_lower=plain_number(found["lower"]),
        index_upper=None if upper is None else plain_number(upper),
    )


def suggest_ri_baseline(rule, k_values):
    """Choose legal fixed values for a K sweep, preferring a visible grade change."""
    policy = rule.get("paired_defect_rules") or {}
    if not policy.get("diameters") or not policy.get("soils"):
        return None
    fields = {field["name"]: field for field in rule["fields"]}
    ks = sorted(set(map(numeric, k_values)))
    if len(ks) < 2:
        return None
    f_field = fields["F"]
    minimum = max(numeric(f_field["minimum"]), numeric(policy["low_f"]))
    maximum = numeric(f_field["maximum"])
    if f_field.get("enum"):
        fs = sorted(f for f in map(numeric, f_field["enum"]) if minimum <= f <= maximum)
    else:
        fs = range(ceil(minimum), floor(maximum) + 1)
    diameter_rows = {numeric(row["E"]): row for row in reversed(policy["diameters"])}
    # Prefer a pipe diameter band with a contribution and keep the soil effect small.
    es = sorted(diameter_rows, key=lambda value: (value == 0, value))
    soil_rows = {}
    for name, score in policy["soils"].items():
        soil_rows.setdefault(numeric(score), name)
    fallback = None
    for t in sorted(soil_rows):
        for e in es:
            for f in fs:
                fixed = dict(F=plain_number(f), E=plain_number(e), T=plain_number(t))
                try:
                    grades = {evaluate(rule, dict(fixed, K=k))["grade"] for k in ks}
                except ValueError:
                    continue
                crosses_grade = len(grades) > 1
                candidate = dict(
                    parameters=fixed,
                    basis=dict(
                        diameter=diameter_rows[e],
                        soil=soil_rows[t],
                        f_minimum=plain_number(minimum),
                        f_maximum=plain_number(maximum),
                        crosses_grade=crosses_grade,
                    ),
                )
                if crosses_grade:
                    return candidate
                if fallback is None:
                    fallback = candidate
    return fallback


def result_id(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
