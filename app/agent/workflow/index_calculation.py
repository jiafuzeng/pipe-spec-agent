"""参数收集、规则校验、计算及绘图子图。数值运算和查表归属远程 MCP。"""

import asyncio
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from app.agent.state import State
from app.agent.tools import emit
from app.agent.workflow.defect_inputs import observations
from app.agent.workflow.research import structured
from app.agent.workflow.runtime import run_branch
from app.integrations.mcp_client import call_tool, invoke


class CalcState(State, total=False):
    kind: str
    rule: dict
    params: dict
    axis: str
    series: list[str]
    wants_chart: bool
    results: list[dict]
    scenario_ids: list[str]
    baseline: bool
    issue: str
    caveat: str
    stated_soil: str
    side_notes: list
    chart: dict


class Slot(BaseModel):
    name: str
    value: str
    quote: str


class Slots(BaseModel):
    slots: list[Slot]


NUMBER = r"[+-]?\d+(?:\.\d+)?"
SWEEP = re.compile(
    r"([KT])\s*(?:分别)?\s*(?:=|取值?为?|为)\s*("
    + NUMBER
    + r"(?:\s*[,，、]\s*"
    + NUMBER
    + r")+)",
    re.I,
)


def needs_domain_rule(question):
    """题面要推导 S/Smax/F 或核对土质列时，才读取待审规则包。"""
    return bool(re.search(r"Smax|流砂|错口|土质|缺陷纵向|单处分值", question))


def needs_formula_text(question):
    """公式、分档和修复指数用工作底稿说明，不必等正式发布。"""
    return bool(re.search(r"公式|分档|修复指数|\bRI\b", question or "", re.I))


def usable_rule(rule, allow_fixture):
    mode, status = rule.get("rule_mode"), rule.get("status")
    if not rule.get("fields"):
        return False
    if status == "approved" and mode == "published":
        return True
    if status == "worksheet" and mode == "worksheet":
        return True
    return bool(allow_fixture and status == "approved" and mode == "fixture")


def plan(state):
    original = state["original_query"]
    kind = "MI" if re.search(r"\bMI\b|养护指数", original, re.I) else "RI"
    chart = bool(
        re.search(r"曲线|绘图|画图|可视化", original)
        and not re.search(r"(?:不[要需用]?|无需)画图", original)
    )
    emit(
        "plan_step",
        dict(
            text=f"获取 {kind} 规则 → 核对参数 → 执行计算"
            + (" → 生成曲线" if chart else "")
        ),
    )
    return dict(kind=kind, wants_chart=chart, results=[], issue="", chart={}, caveat="")


def waiting(state, text, params, axis, series):
    notes = [note for note in state.get("side_notes") or [] if note]
    if notes:
        text = text.rstrip() + "\n\n" + "\n\n".join(notes)
    emit("clarification_required", dict(text=text, confirmed=params))
    return dict(
        outcome="waiting_input",
        draft_answer=text,
        resume_data=dict(
            params=params,
            version=state["rule"]["rule_version"],
            axis=axis,
            series=series,
        ),
    )


async def collect_parameters(state):
    emit(
        "plan_step",
        dict(progress_id="calc-params", text=f"正在核对 {state['kind']} 的计算参数"),
    )
    q, rule = state["query"], state["rule"]
    saved = state.get("resume_data", {})
    key = state["kind"] + "/" + rule["rule_version"]
    confirmed = dict(state.get("confirmed", {}))
    subject = dict(confirmed.get(state["subject_id"], {}))
    params = dict(subject.get(key, {}))
    if saved.get("version") == rule["rule_version"]:
        params = dict(saved.get("params", {}))
    match = SWEEP.search(q)
    axis, series = saved.get("axis", ""), saved.get("series", [])
    if match:
        axis, series = match[1].upper(), re.findall(NUMBER, match[2])
        q = q[: match.start()] + q[match.end() :]
    alternate = rule.get("alternate_inputs") or {}
    if alternate:
        params.update(observations(q, alternate))
    columns = alternate.get("soil_columns") or []
    basis_rows = {
        item["name"]: item
        for item in (alternate.get("answer_basis") or [])
        if isinstance(item, dict) and item.get("column") in columns
    }
    stated_soil = ""
    soil_unmapped = bool(params.get("soil") and params["soil"] not in columns)
    caveat = ""
    defer_soil = False
    if soil_unmapped and params["soil"] in basis_rows and "T" not in params:
        stated_soil = params["soil"]
        chosen = basis_rows[stated_soil]
        params["soil"] = chosen["column"]
        caveat = chosen.get("note") or (
            f"表 8.3.4-3 未单列{stated_soil}，本题按{chosen['column']}取值。"
        )
        soil_unmapped = False
    if soil_unmapped and "T" not in params:
        soil_name = params.pop("soil")
        issues_soil = (
            f"土质「{soil_name}」不在表8.3.4-3的土质列中，不能自行对应 T。"
            f"请确认表列（{'、'.join(columns)}），或直接给出基准 T。"
        )
        # 已给定的 T 序列不依赖土名映射，先完成推演；基准 T 仍须确认。
        if axis == "T" and len(set(series)) >= 2:
            caveat, issues_soil, defer_soil = issues_soil, "", True
    else:
        if soil_unmapped:
            params.pop("soil", None)
        issues_soil = ""
    issues = []
    for field in rule["fields"]:
        name = field["name"]
        values = re.findall(
            r"(?<![a-zA-Z])"
            + re.escape(name)
            + r"\s*(?:[=＝为是]|取值?为?)\s*("
            + NUMBER
            + ")",
            q,
            re.I,
        )
        if re.search(re.escape(name) + r"\s*(?:不是|未知|不确定|待定)", q, re.I):
            params.pop(name, None)
            issues.append(f"{name} 尚未确认")
        elif len(set(values)) > 1:
            params.pop(name, None)
            issues.append(f"{name} 出现多个取值，请确认")
        elif values:
            params[name] = values[0]
            if name == "T" and "soil" in params and not match:
                params.pop("soil")
    # Model may only extract explicitly quoted facts and cannot map soil/road classes.
    missing_fields = [
        f for f in rule["fields"] if f["name"] not in params and f["name"] != axis
    ]
    if missing_fields and not issues:
        extracted = await structured(
            Slots,
            "仅提取用户明示的确定参数，不推算、查表或提取假设值。逐项引用含字段名和值的原句。",
            dict(message=q, fields=missing_fields),
        )
        for slot in extracted.slots if extracted else []:
            if (
                any(
                    f["name"] == slot.name
                    and (
                        slot.name in slot.quote
                        or f.get("label_zh", slot.name) in slot.quote
                    )
                    for f in missing_fields
                )
                and slot.quote in q
                and slot.value in slot.quote
            ):
                params[slot.name] = slot.value
    for f in rule["fields"]:
        name = f["name"]
        values = ([params[name]] if name in params else []) + (
            series if name == axis else []
        )
        derived = (
            name == "F"
            and "defects" in params
            and "gap_m" in params
            or name == "E"
            and "D" in params
            or name == "T"
            and params.get("soil") in alternate.get("soil_columns", [])
        )
        need_baseline = name == axis and "defects" in params and not defer_soil
        if name == "T" and issues_soil:
            issues.append(issues_soil)
        elif (not values or (need_baseline and name not in params)) and not derived:
            hint = f.get("description") or "用于计算该指标的参数项"
            if name == "E" and "管径" not in hint:
                hint += "；也可给出管径"
            if name == "K" and "地区" not in hint:
                hint += "；也可给出地区类别"
            if name == "T" and "土质" not in hint:
                hint += "；也可给出土质"
            issues.append(
                f"{name}（{f.get('label_zh', name)}）：{hint}。依据 {'、'.join(f.get('evidence_refs', []))}"
            )
        for value in values:
            try:
                number = Decimal(str(value))
                valid = number.is_finite() and Decimal(
                    str(f["minimum"])
                ) <= number <= Decimal(str(f["maximum"]))
                if f.get("enum"):
                    valid = valid and number in [Decimal(str(v)) for v in f["enum"]]
            except (InvalidOperation, ValueError):
                valid = False
            if not valid:
                issues.append(
                    f"{name} 的取值 {value} 超出规则范围，请确认（{'、'.join(f.get('evidence_refs', []))}）"
                )
                params.pop(name, None)
                break
    if state["wants_chart"] and not series:
        issues.append("请提供横轴 K 或 T 及至少两个不同的取值。")
    if series and (len(series) > 100 or len(set(series)) < 2):
        issues.append("曲线需要 2 至 100 个点，至少两个不同取值。")
    if issues:
        brief = issues[0] if len(issues) == 1 else f"{issues[0]}；另有 {len(issues) - 1} 项"
        emit("plan_step", dict(progress_id="calc-params", text="参数未齐，等待确认：" + brief))
        return waiting(
            state,
            "现在不能计算。补齐之前不调用计算工具。\n"
            + _formula_note(state)
            + "请补充或确认：\n"
            + "\n".join("- " + x for x in issues),
            params,
            axis,
            series,
        )
    known = "，".join(
        f"{key}={params[key]}" for key in ("F", "K", "E", "T", "D", "soil") if key in params
    )
    if series:
        known += f"；{axis} 取 {'、'.join(series)}"
    if stated_soil:
        known += f"（题面土质 {stated_soil}，计算按 {params['soil']}）"
    emit("plan_step", dict(progress_id="calc-params", text="参数已齐：" + known))
    return dict(
        params=params,
        axis=axis,
        series=series,
        baseline=bool(series and "defects" in params and not defer_soil),
        caveat=caveat,
        stated_soil=stated_soil,
    )


def references(record):
    refs = []
    for item in record.get("evidence", []):
        ref = item.get("clause_no") if isinstance(item, dict) else item
        if ref and ref not in refs:
            refs.append(ref)
    return refs


def _embedded_quotes(rule, clauses):
    lines = []
    for item in rule.get("evidence") or []:
        if not isinstance(item, dict) or item.get("clause_no") not in clauses:
            continue
        quote = str(item.get("quote") or "").strip()
        line = quote + "（" + item["clause_no"] + "）"
        if len(quote) >= 8 and line not in lines:
            lines.append(line)
    return "\n".join(lines)


def _formula_note(state):
    query = state["original_query"]
    if not needs_formula_text(query):
        return ""
    rule = state["rule"]
    allowed = set(references(rule))
    quotes = []
    for item in state.get("evidence") or []:
        if isinstance(item, dict) and item.get("clause_no") in allowed and item.get("quote"):
            line = item["quote"] + "（" + item["clause_no"] + "）"
            if line not in quotes:
                quotes.append(line)
    embedded = ""
    if re.search(r"分档|K", query):
        embedded = _embedded_quotes(rule, {"表8.3.4-1"})
    head = f"{rule.get('formula', '')}（{'、'.join(references(rule))}）"
    return "\n".join(part for part in (head, *quotes, embedded) if part) + "\n"


def _cite(refs):
    items = []
    for ref in refs or []:
        if isinstance(ref, str) and ref and ref not in items:
            items.append(ref)
    return f"（{'、'.join(items)}）" if items else ""


def _derivation_lines(steps):
    counts = {}
    rows = {}
    order = []
    metrics = None
    notes = []
    for step in steps or []:
        if "table_row" in step and isinstance(step["table_row"], dict):
            row = step["table_row"]
            key = (row.get("defect"), row.get("grade"), row.get("score"))
            counts[key] = counts.get(key, 0) + 1
            if key not in rows:
                rows[key] = row
                order.append(key)
            continue
        if {"S", "Smax", "F"} <= step.keys():
            metrics = step
            continue
        if "structural_grade" in step:
            continue
        if "soil" in step and "T" in step:
            notes.append(
                f"- 土质列 {step['soil']} 对应 T = {step['T']}{_cite([step.get('evidence')])}"
            )
        elif "D" in step and "E" in step:
            notes.append(
                f"- 管径 D = {step['D']} 对应 E = {step['E']}{_cite([step.get('evidence')])}"
            )
    lines = []
    for key in order:
        row = rows[key]
        count = counts[key]
        prefix = f"{count} 处" if count > 1 else ""
        place = f"{prefix}" if prefix else ""
        lines.append(
            f"- {place}{row.get('defect')}，等级 {row.get('grade')}，分值 {row.get('score')}"
            f"{_cite([row.get('evidence')])}"
        )
    lines.extend(notes)
    if metrics:
        group = f"，间距分组 {metrics['group']}" if metrics.get("group") else ""
        spacing = ""
        if metrics.get("group") == "n2" and metrics.get("alpha"):
            spacing = f"，纵向净距 {metrics.get('gap_m')} m，α = {metrics['alpha']}"
        taken = {"S": "，F 取平均分 S", "Smax": "，F 取最严重处分值 Smax"}.get(
            metrics.get("F_from"), ""
        )
        if metrics.get("group") == "overlap":
            taken = "，纵向 1 m 内分值叠加后计为 1 处"
        lines.append(
            f"- S = {metrics['S']}，Smax = {metrics['Smax']}，F = {metrics['F']}"
            f"{group}{spacing}{taken}{_cite(metrics.get('evidence'))}"
        )
    for step in steps or []:
        if "structural_grade" in step:
            lines.append(
                f"- 结构性缺陷等级 {step['structural_grade']}"
                f"{_cite([step.get('evidence')])}"
            )
    return lines


def _result_lines(res):
    lines = [res["formula"]]
    for field in res["parameter_trace"]:
        lines.append(
            f"- {field['name']} = {field['value']}{_cite(field.get('evidence_refs'))}"
        )
    lines.extend(_derivation_lines(res.get("intermediate_steps")))
    lines.append(
        f"**{res['calculation_type']} = {res['value']}**，等级 {res['grade']}。"
        f"{res['recommendation']}"
    )
    return lines


def _curve_lines(state, results):
    axis = state["axis"]
    kind = state["kind"]
    lines = [f"### {kind} 随 {axis} 变化", f"| {axis} | {kind} | 等级 |", "| --- | --- | --- |"]
    for res in results:
        lines.append(
            f"| {res['parameters'][axis]} | {res['value']} | {res['grade']} |"
        )
    chart = state.get("chart") or {}
    if chart.get("points"):
        x1, y1 = chart["points"][0]
        x2, y2 = chart["points"][-1]
        lines.append(
            f"其余参数固定，{axis} 从 {x1} 到 {x2}，{kind} 从 {y1} 变为 {y2}。"
        )
    lines.append(_decision_line(state, results))
    return lines


def _reading_suffix(state, same_grade):
    reading = (state.get("chart") or {}).get("reading") or {}
    parts = []
    if reading.get("expression"):
        parts.append(reading["expression"] + "。")
    if same_grade and reading.get("band_lower") and reading.get("band_upper"):
        parts.append(
            f"这些取值都大于 {reading['band_lower']}、不超过 {reading['band_upper']}。"
        )
    cross = reading.get("cross_above") or {}
    if same_grade and cross.get("above") and cross.get("grade"):
        parts.append(
            f"要进入 {cross['grade']} 级，{cross['axis']} 需大于 {cross['above']}。"
        )
    return "".join(parts)


def _decision_line(state, results, *, with_reading=True):
    axis, kind = state["axis"], state["kind"]
    label = "修复" if kind == "RI" else "养护"
    grades = [res["grade"] for res in results]
    advice = results[-1]["recommendation"]
    if len(set(grades)) == 1:
        ordered = sorted(results, key=lambda res: Decimal(str(res["parameters"][axis])))
        deltas = [
            Decimal(str(b["value"])) - Decimal(str(a["value"]))
            for a, b in zip(ordered, ordered[1:])
        ]
        if deltas and all(item > 0 for item in deltas):
            subject = "土质" if axis == "T" else "该参数"
            trend = (
                f"{subject}只改变同一等级内的紧迫程度，不改变{label}等级。"
                f"{kind} 随 {axis} 增大而提高。"
            )
        elif deltas and all(item < 0 for item in deltas):
            trend = f"{kind} 随 {axis} 增大而降低。"
        elif deltas and all(item == 0 for item in deltas):
            trend = f"{kind} 不随 {axis} 变化。"
        else:
            trend = ""
        return (
            f"这些取值的{label}等级均为 {grades[0]}，{label}建议保持为：{advice}。{trend}"
            + (_reading_suffix(state, True) if with_reading else "")
        )
    pairs = "、".join(
        f"{axis}={res['parameters'][axis]} 为 {res['grade']} 级" for res in results
    )
    return (
        f"{label}等级随 {axis} 变化：{pairs}。应按变化后的等级执行对应处置。"
        + (_reading_suffix(state, False) if with_reading else "")
    )


def _fixed_lines(results, axis):
    lines = []
    for field in results[0]["parameter_trace"]:
        if field["name"] == axis:
            continue
        same = all(
            any(
                item["name"] == field["name"] and item["value"] == field["value"]
                for item in res["parameter_trace"]
            )
            for res in results
        )
        if same:
            lines.append(
                f"- {field['name']} = {field['value']}{_cite(field.get('evidence_refs'))}"
            )
    return lines


def _clause_numbers(text):
    found = []
    for group in re.findall(r"（([^（）\n]+)）", text or ""):
        for part in re.split(r"[、,，]\s*", group):
            part = part.strip()
            if re.fullmatch(r"(?:表)?\d+(?:\.\d+)+(?:-\d+)?", part) and part not in found:
                found.append(part)
    return found


def _passage(matches):
    usable = [item for item in matches if len(item.get("quote") or "") >= 16]
    pool = usable or matches
    src = min(pool, key=lambda item: len(item.get("quote") or "￾"))
    quote = re.sub(r"\s+", " ", src.get("quote") or "").strip()
    if len(quote) > 280:
        quote = quote[:280].rstrip() + "…"
    return src, quote


def _with_citations(state, text):
    pool = [
        item
        for item in (state.get("rule") or {}).get("evidence") or []
        if isinstance(item, dict) and item.get("clause_no")
    ]
    try:
        from pipe_assessment_mcp.domain import worksheet

        for kind in ("RI", "defect_score", state.get("kind") or ""):
            book = worksheet(kind) or {}
            pool.extend(
                item
                for item in book.get("evidence") or []
                if isinstance(item, dict) and item.get("clause_no")
            )
    except Exception:
        pass
    existing = list(state.get("evidence") or [])
    seen = {item.get("clause_no") for item in existing}
    added = []
    for clause in _clause_numbers(text):
        if clause in seen:
            continue
        matches = [item for item in pool if item.get("clause_no") == clause]
        src, quote = _passage(matches) if matches else ({}, "")
        item = {
            "evidence_id": src.get("evidence_id") or f"clause:{clause}",
            "clause_no": clause,
            "quote": quote,
            "page_pdf": src.get("page_pdf"),
        }
        emit("evidence", item)
        added.append(item)
        seen.add(clause)
    return existing + added


def _metrics(steps):
    for step in steps or []:
        if {"S", "Smax", "F"} <= step.keys():
            return step
    return None


def _trace_field(res, name):
    for field in res.get("parameter_trace") or []:
        if field.get("name") == name:
            return field
    return {}


def _named_step(steps, *keys):
    for step in steps or []:
        if set(keys) <= step.keys():
            return step
    return {}


def _diameter_phrase(step):
    if not step or not step.get("D") or step.get("below_low_f"):
        return ""
    unit = " mm" if step.get("evidence") == "表8.3.4-2" else ""
    left = right = ""
    if step.get("lower") is not None:
        left = f"{step['lower']}{unit} {'≤' if step.get('include_lower') else '<'} "
    if step.get("upper") is not None:
        right = f" {'≤' if step.get('include_upper') else '<'} {step['upper']}{unit}"
    if not left and not right:
        return f"D = {step['D']}{unit}"
    return f"{left}D = {step['D']}{unit}{right}"


def _index_phrase(kind, value, lower, upper):
    if value is None or lower is None:
        return ""
    if upper is None:
        return f"{kind} = {value} > {lower}"
    if Decimal(str(lower)) == 0:
        return f"{kind} = {value} ≤ {upper}"
    return f"{lower} < {kind} = {value} ≤ {upper}"


def _low_f_clause(diameter, f_value, *, zero_name, applied=False):
    """F < 4 的表行。K 由题给，计算器不改写；E 在低于下限时已由工具取定。"""
    low = diameter.get("low_f")
    if not low or f_value in (None, ""):
        return ""
    if diameter.get("below_low_f"):
        if not applied:
            return ""
        return f"，F < {low}，{zero_name}取 {diameter.get('E', '0')}"
    return f"；F = {f_value}，不满足 F < {low}，{zero_name}不取 0"


def _soils_at(state, value):
    soils = ((state.get("rule") or {}).get("alternate_inputs") or {}).get("soil_values") or {}
    names = []
    for name, raw in soils.items():
        try:
            if Decimal(str(raw)) == Decimal(str(value)):
                names.append(name)
        except InvalidOperation:
            continue
    return "、".join(names)


def _parameter_table(res, metrics, stated_soil=""):
    steps = res.get("intermediate_steps") or []
    diameter = _named_step(steps, "D", "E")
    soil = _named_step(steps, "soil", "T")
    structural = _named_step(steps, "structural_grade")
    rows = [("参数", "取值", "依据")]
    if _trace_field(res, "F"):
        if (metrics or {}).get("F_from") == "S":
            basis = "式（8.3.1-2），Smax < S，取平均分"
        elif (metrics or {}).get("F_from") == "Smax":
            basis = "式（8.3.1-1），Smax ≥ S，取最严重处"
        else:
            basis = "式（8.1.4），1 m 内分值叠加"
        rows.append(("F", _trace_field(res, "F").get("value", ""), basis))
    f_value = (metrics or {}).get("F") or (_trace_field(res, "F") or {}).get("value", "")
    if _trace_field(res, "K"):
        field = _trace_field(res, "K")
        basis = _cite(field.get("evidence_refs")) + "，题给" + _low_f_clause(
            diameter, f_value, zero_name="K "
        )
        rows.append(("K", field.get("value", ""), basis))
    if _trace_field(res, "E"):
        basis = "（表8.3.4-2）"
        phrase = _diameter_phrase(diameter)
        if phrase:
            basis += "，" + phrase
        basis += _low_f_clause(diameter, f_value, zero_name="E ", applied=True)
        rows.append(("E", _trace_field(res, "E").get("value", ""), basis))
    if _trace_field(res, "T"):
        basis = "（表8.3.4-3）" + (f"，{soil['soil']}" if soil else "")
        if stated_soil:
            basis += f"；表未单列{stated_soil}"
        rows.append(("T", _trace_field(res, "T").get("value", ""), basis))
    if structural:
        bound = ""
        if structural.get("structural_lower") and structural.get("structural_upper"):
            bound = f"{structural['structural_lower']} < F ≤ {structural['structural_upper']}，"
        rows.append((
            "结构性缺陷等级",
            structural["structural_grade"],
            bound + (structural.get("evidence") or "表8.3.3-1"),
        ))
    lines = [
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join("---" for _ in rows[0]) + " |",
    ]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows[1:])
    return lines


def _counting_paragraph(metrics):
    if not metrics or metrics.get("group") not in {"n1", "n2"}:
        return ""
    gap, overlap, near = metrics.get("gap_m"), metrics.get("overlap_m"), metrics.get("near_m")
    alpha, n1, n2 = metrics.get("alpha"), metrics.get("n1"), metrics.get("n2")
    if not all(item not in (None, "") for item in (gap, overlap, near, alpha, n1, n2)):
        return ""
    return (
        f"两处缺陷纵向净距 {gap} m。"
        f"净距不大于 {overlap} m 时，按 8.1.4 在 {overlap} m 内分值叠加；"
        f"大于 {overlap} m 且不大于 {near} m 的计入 n2，结构性缺陷影响系数 α = {alpha}；"
        f"大于 {near} m 的计入 n1。"
        f"本题 n1 = {n1}，n2 = {n2}。"
    )


def _defect_sentence(steps, metrics):
    counts = {}
    rows = {}
    order = []
    for step in steps or []:
        row = step.get("table_row") if isinstance(step, dict) else None
        if not isinstance(row, dict):
            continue
        key = (row.get("defect"), row.get("grade"), row.get("score"))
        counts[key] = counts.get(key, 0) + 1
        if key not in rows:
            rows[key] = row
            order.append(key)
    parts = []
    for key in order:
        row = rows[key]
        count = f"{counts[key]} 处" if counts[key] > 1 else ""
        parts.append(
            f"{count}{row.get('defect')}，等级 {row.get('grade')}，分值 {row.get('score')}"
            f"{_cite([row.get('evidence')])}"
        )
    if metrics and metrics.get("group") == "n2" and metrics.get("alpha"):
        parts.append("间距分组 n2，F 取平均分 S")
    elif metrics and metrics.get("F_from") == "Smax":
        parts.append("F 取最严重处分值 Smax")
    elif metrics and metrics.get("group") == "overlap":
        parts.append("纵向 1 m 内分值叠加后计为 1 处")
    return "。".join(parts) + ("。" if parts else "")


def _calculation_book(state, results):
    """按题目分问写计算书：结论、公式、参数表、推演表。"""
    headline = results[0]
    steps = headline.get("intermediate_steps") or []
    metrics = _metrics(steps)
    kind = headline["calculation_type"]
    label = "修复" if kind == "RI" else "养护"
    sweep = results[1:] if state.get("baseline") and len(results) > 1 else results
    two_parts = bool(state.get("axis") and len(sweep) > 1)
    blocks = []
    conclusion = []
    if metrics:
        conclusion.append(
            f"**S = {metrics['S']}，Smax = {metrics['Smax']}，F = {metrics['F']}"
            + (f"，{kind} = {headline['value']}。" if state.get("baseline") else "。")
            + "**"
        )
    if state.get("baseline"):
        conclusion.append(f"{label}等级 {headline['grade']}。{headline['recommendation']}")
    if conclusion:
        blocks.append(" ".join(conclusion))
    if state.get("stated_soil") and state.get("caveat"):
        blocks.append(state["caveat"])

    section = ["### （1）S、Smax、F 与修复指数" if two_parts else "### 计算"]
    counting = _counting_paragraph(metrics)
    defect = _defect_sentence(steps, metrics)
    if counting or defect:
        section.extend(["", "**缺陷**", ""])
        if counting:
            section.append(counting)
        if defect:
            section.append(defect)
    formulas = [f"{line['text']}（{line['clause']}）" for line in (metrics or {}).get("formula_lines") or []]
    if headline.get("formula"):
        formulas.append(headline["formula"] + ("（8.3.4）" if kind == "RI" else ""))
    if formulas:
        section.extend(["", "**公式**", "", *formulas])
    if headline.get("substitution"):
        section.extend(["", "**代入**", "", headline["substitution"]])
    section.extend(["", "**参数**", "", *_parameter_table(headline, metrics, state.get("stated_soil") or "")])
    if state.get("baseline"):
        structural = _named_step(steps, "structural_grade")
        repair = _index_phrase(
            kind,
            headline.get("value"),
            headline.get("index_lower"),
            headline.get("index_upper"),
        )
        grade = (
            (repair + "，" if repair else "")
            + f"{label}等级 {headline['grade']}。{headline['recommendation']}"
        )
        if structural:
            bound = ""
            if structural.get("structural_lower") and structural.get("structural_upper"):
                bound = f"{structural['structural_lower']} < F ≤ {structural['structural_upper']}，"
            grade = (
                f"{bound}结构性缺陷等级 {structural['structural_grade']}"
                f"{_cite([structural.get('evidence')])}。" + grade
            )
        section.extend(["", "**等级**", "", grade])
    notes = [note for note in state.get("side_notes") or [] if note]
    if notes:
        section.extend(["", "**不进入该式**", "", *notes])
    blocks.append("\n".join(section))

    if two_parts:
        blocks.append(_influence_section(state, sweep, kind, label))
    return blocks


def _band_paragraph(reading, kind, axis, label):
    parts = []
    if reading.get("band_lower") and reading.get("band_upper") and reading.get("grade"):
        if Decimal(str(reading["band_lower"])) == 0:
            span = f"{kind} ≤ {reading['band_upper']}"
        else:
            span = f"{reading['band_lower']} < {kind} ≤ {reading['band_upper']}"
        parts.append(f"这些取值都落在 {span}，{label}等级保持 {reading['grade']}。")
    if reading.get("coefficient"):
        parts.append(f"{kind} 对 {axis} 的变化率为 {reading['coefficient']}。")
    if reading.get("from_value") and reading.get("to_value") and reading.get("span"):
        parts.append(
            f"{kind} 从 {reading['from_value']} 变为 {reading['to_value']}，变化 {reading['span']}。"
        )
    cross = reading.get("cross_above") or {}
    if cross.get("above") and cross.get("grade"):
        sentence = f"要进入 {cross['grade']} 级，{cross['axis']} 需大于 {cross['above']}"
        if (
            reading.get("table_max") is not None
            and Decimal(str(reading["table_max"])) < Decimal(str(cross["above"]))
        ):
            sentence += (
                f"；表列 {axis} 最大为 {reading['table_max']}，小于 {cross['above']}，到不了该等级"
            )
        parts.append(sentence + "。")
    below = reading.get("cross_below") or {}
    if below.get("at_or_below") is not None and below.get("grade"):
        sentence = f"要降到 {below['grade']} 级，{below['axis']} 需不大于 {below['at_or_below']}"
        if (
            reading.get("table_min") is not None
            and Decimal(str(reading["table_min"])) > Decimal(str(below["at_or_below"]))
        ):
            sentence += (
                f"；表列 {axis} 最小为 {reading['table_min']}，仍大于 {below['at_or_below']}，"
                "降不到该等级"
            )
        parts.append(sentence + "。")
    fixed = reading.get("fixed_contributions") or []
    if fixed:
        named = "，".join(
            f"{item['name']} 的贡献为 {item['contribution']}" for item in fixed
        )
        rest = "、".join(item["name"] for item in fixed[1:])
        if rest:
            named += f"；{fixed[0]['name']} 大于 {rest}"
        parts.append(named + "。")
    return "".join(parts)


def _influence_section(state, results, kind, label):
    axis = state["axis"]
    title = "土质参数 T 对修复决策的影响" if axis == "T" and kind == "RI" else f"{axis} 对{kind}的影响"
    lines = [f"### （2）{title}", ""]
    reading = (state.get("chart") or {}).get("reading") or {}
    if reading.get("expression"):
        lines.extend(["**关系式**", "", reading["expression"] + "。", ""])
    soils = any(_soils_at(state, res["parameters"][axis]) for res in results)
    if soils:
        lines.extend(
            [
                f"| {axis} | 表列土质 | {kind} | {label}等级 | 处置建议 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
    else:
        lines.extend(
            [
                f"| {axis} | {kind} | {label}等级 | 处置建议 |",
                "| --- | --- | --- | --- |",
            ]
        )
    for res in results:
        value = res["parameters"][axis]
        if soils:
            lines.append(
                f"| {value} | {_soils_at(state, value)} | {res['value']} | {res['grade']} | {res['recommendation']} |"
            )
        else:
            lines.append(
                f"| {value} | {res['value']} | {res['grade']} | {res['recommendation']} |"
            )
    lines.extend(["", "**等级是否变化**", "", _decision_line(state, results, with_reading=False)])
    band = _band_paragraph(reading, kind, axis, label)
    if band:
        lines.extend(["", "**分档**", "", band])
    if (state.get("chart") or {}).get("points"):
        lines.extend(["", "曲线见下方。"])
    return "\n".join(lines)


def report(state):
    results = state["results"]
    emit(
        "plan_step",
        dict(
            progress_id="calc-report",
            text="正在整理计算结果" + ("和曲线结论" if state.get("chart") else ""),
        ),
    )
    paired = any(_metrics(res.get("intermediate_steps")) for res in results)
    blocks = _calculation_book(state, results) if paired else []
    if not paired:
        note = _formula_note(state).strip()
        if note:
            blocks.append(note)
        chart = state.get("chart") or {}
        if state.get("baseline") and results:
            body = _result_lines(results[0])
            if note:
                body = body[1:]
            blocks.append("### 本次计算\n" + "\n".join(body))
            if chart and len(results) > 1:
                blocks.append("\n".join(_curve_lines(state, results[1:])))
        elif chart and results:
            head = [] if note else [results[0]["formula"]]
            head.extend(_fixed_lines(results, state["axis"]))
            head.extend(_derivation_lines(results[0].get("intermediate_steps")))
            if head:
                blocks.append("\n".join(head))
            blocks.append("\n".join(_curve_lines(state, results)))
        else:
            blocks.extend("\n".join(_result_lines(res)) for res in results)
    if not paired:
        for note in state.get("side_notes") or []:
            if note:
                blocks.append(note)
    if state.get("caveat") and not state.get("stated_soil"):
        blocks.append(state["caveat"])
    if state["issue"]:
        blocks.append(state["issue"])
    lines = blocks
    outcome = "completed"
    resume = None
    if state["issue"]:
        outcome = "partial" if state["results"] else "blocked"
    elif state.get("caveat") and state["results"] and not state.get("stated_soil"):
        outcome = "waiting_input"
        resume = dict(
            params=dict(state["params"]),
            version=state["rule"]["rule_version"],
            axis=state["axis"],
            series=list(state["series"]),
        )
    confirmed = dict(state.get("confirmed", {}))
    if state["results"]:
        subject = dict(confirmed.get(state["subject_id"], {}))
        subject[state["kind"] + "/" + state["rule"]["rule_version"]] = dict(
            state["params"]
        )
        confirmed[state["subject_id"]] = subject
    draft = "\n\n".join(lines)
    evidence = _with_citations(state, draft) if state["results"] else list(state.get("evidence") or [])
    published = dict(
        draft_answer=draft,
        outcome=outcome,
        confirmed=confirmed,
        evidence=evidence,
    )
    if resume:
        published["resume_data"] = resume
    return published


def build_calculation(caller=call_tool, *, allow_fixture=False):
    async def schema(state):
        args = {"calculation_type": state["kind"]}
        question = state["original_query"]
        if needs_domain_rule(question) or needs_formula_text(question):
            args["include_worksheet"] = True
        rule = await invoke("get_calculation_schema", args, caller)
        if rule.get("error"):
            return dict(outcome="blocked", draft_answer="规则服务不可用，未执行计算。")
        if not usable_rule(rule, allow_fixture):
            reason = rule.get("reason") or "本次计算缺少已发布的正式规则。"
            emit("plan_step", dict(text=reason, code="RULE_NOT_PUBLISHED"))
            kind = state["kind"]
            question = state["original_query"]
            paired = kind == "RI" and "smax" in question.lower()
            outputs = "S、Smax、F、RI、修复等级及处置建议" if paired else kind
            lines = [f"**{kind} 正式计算暂不可用。** 当前没有可用的已审核发布规则。",
                     f"本次未计算{outputs}。"]
            if state["wants_chart"]:
                sweep = SWEEP.search(question)
                scenarios = f"{sweep[1].upper()} 取 {sweep[2]} 的各场景" if sweep else "各场景"
                lines.append(f"{scenarios}尚无计算结果，无法生成曲线数据。")
            packages = "同版本的 RI 与缺陷查分规则" if paired else f"{kind} 规则"
            lines.append(f"请由规则维护人员完成双人复核、校验并发布{packages}，再提交本题。")
            return dict(outcome="blocked", draft_answer="\n\n".join(lines))
        if "Smax" in state["original_query"] and not rule.get("alternate_inputs"):
            return dict(
                outcome="blocked",
                draft_answer="双缺陷参数推导规则尚未发布，无法核对 S、Smax 和 F。",
            )
        evidence = []
        if "公式" in state["original_query"] and "分档" in state["original_query"]:
            from app.agent.workflow.research import passages, search_evidence

            items, _ = await search_evidence("计算公式 地区重要性参数 K 表8.3.4-1 分档")
            for item in passages(items):
                if item["clause_no"] in references(rule):
                    evidence.append(item)
                    emit("evidence", item)
        return dict(rule=rule, evidence=evidence)

    async def side_facts(state):
        from app.agent.workflow.side_facts import collect_side_facts
        from app.knowledge.retrieval import search_approved_lexical

        async def search(query):
            try:
                return await asyncio.to_thread(search_approved_lexical, query), "succeeded"
            except Exception:
                return [], "failed"

        notes, found, traces = await collect_side_facts(
            state.get("original_query") or "",
            state["rule"]["fields"],
            search,
        )
        if traces:
            emit(
                "plan_step",
                dict(progress_id="calc-side", text="正在检索不进入公式的题面事实"),
            )
        for trace in traces:
            emit(
                "tool_call",
                dict(
                    progress_id="calc-side",
                    tool="search_clauses",
                    via="in_process",
                    inputs={"query": trace["query"]},
                    outcome=trace["status"],
                    summary=(
                        f"{trace['label']}命中可引用原文"
                        if trace["hit"]
                        else f"{trace['label']}未命中可引用原文"
                    ),
                ),
                trace["status"] if trace["status"] in {"succeeded", "failed"} else "running",
            )
        for item in found:
            emit("evidence", item)
        return dict(
            side_notes=notes,
            evidence=list(state.get("evidence") or []) + found,
        )

    async def verify_defects(state):
        params = state["params"]
        if params.get("defects"):
            emit(
                "plan_step",
                dict(progress_id="calc-defects", text="正在用分值表核对题给缺陷"),
            )
        version = state["rule"]["rule_version"]
        checked = {}
        for defect in params.get("defects", []):
            key = (defect["defect"], defect["grade"])
            if key not in checked:
                response = await invoke(
                    "lookup_defect_score",
                    {
                        "defect": key[0],
                        "grade": key[1],
                        "rule_version": version,
                    },
                    caller,
                )
                if "row" not in response:
                    return dict(
                        outcome="blocked",
                        draft_answer="缺陷分值表未能核对，未调用计算器。",
                    )
                checked[key] = response["row"]
            if "score" in defect and Decimal(str(checked[key]["score"])) != Decimal(
                str(defect["score"])
            ):
                emit(
                    "plan_step",
                    dict(progress_id="calc-defects", text="题给缺陷分值与表项不一致，等待确认"),
                )
                return waiting(
                    state,
                    "题给缺陷分值与审核表项不一致，请确认缺陷等级和分值。",
                    params,
                    state["axis"],
                    state["series"],
                )
        if checked:
            checked_text = "、".join(
                f"{name} 等级 {grade} 分值 {row.get('score')}"
                for (name, grade), row in checked.items()
            )
            emit("plan_step", dict(progress_id="calc-defects", text="缺陷分值已核对：" + checked_text))
        return {}

    async def calculate(state):
        params, axis = state["params"], state["axis"]
        scenarios = []
        if state["baseline"] or not state["series"]:
            scenarios.append((params, False))
        for value in state["series"]:
            point = dict(params, **{axis: value})
            if axis == "T":
                point.pop("soil", None)
            scenarios.append((point, True))
        results, ids = [], []
        issue = ""
        for point, swept in scenarios:
            args = dict(
                calculation_type=state["kind"],
                rule_version=state["rule"]["rule_version"],
                parameters=point,
            )
            digest = hashlib.sha256(
                json.dumps(args, sort_keys=True).encode()
            ).hexdigest()
            out = await invoke(
                "calculate_index", dict(args, idempotency_key=digest), caller
            )
            if out.get("error"):
                issue = f"场景 {point}：{out.get('message') or out['error']}。"
                if not results and out["error"] in {
                    "INVALID_PARAMETER",
                    "MISSING_PARAMETERS",
                    "AMBIGUOUS_MAPPING",
                }:
                    return waiting(state, issue, params, axis, state["series"])
                break
            if (
                out.get("calculation_type") != state["kind"]
                or out.get("rule_version") != state["rule"]["rule_version"]
                or not all(
                    k in out
                    for k in (
                        "result_id",
                        "parameters",
                        "formula",
                        "grade",
                        "value",
                        "recommendation",
                        "parameter_trace",
                        "intermediate_steps",
                    )
                )
            ):
                issue = "工具返回的指标、版本或明细未能核对，已停止后续计算。"
                break
            results.append(out)
            if swept:
                ids.append(out["result_id"])
        return dict(results=results, scenario_ids=ids, issue=issue)

    async def plot(state):
        chart = await invoke(
            "plot_curve",
            dict(
                result_ids=state["scenario_ids"],
                x_axis=state["axis"],
                y_axis=state["kind"],
                rule_version=state["rule"]["rule_version"],
            ),
            caller,
        )
        if (
            chart.get("chart_type") != "line"
            or chart.get("x_axis") != state["axis"]
            or chart.get("y_axis") != state["kind"]
            or chart.get("result_ids") != state["scenario_ids"]
            or len(chart.get("points", [])) != len(state["series"])
        ):
            return dict(issue="计算已完成，曲线生成失败。")
        emit("chart", chart)
        return dict(chart=chart)

    g = StateGraph(CalcState)
    for name, fn in (
        ("plan", plan),
        ("schema", schema),
        ("side_facts", side_facts),
        ("collect_parameters", collect_parameters),
        ("verify_defects", verify_defects),
        ("calculate", calculate),
        ("plot", plot),
        ("report", report),
    ):
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_edge("plan", "schema")
    g.add_conditional_edges(
        "schema",
        lambda s: END if s["outcome"] == "blocked" else "side_facts",
        [END, "side_facts"],
    )
    g.add_edge("side_facts", "collect_parameters")
    g.add_conditional_edges(
        "collect_parameters",
        lambda s: END if s["outcome"] == "waiting_input" else "verify_defects",
        [END, "verify_defects"],
    )
    g.add_conditional_edges(
        "verify_defects",
        lambda s: END if s["outcome"] in ("waiting_input", "blocked") else "calculate",
        [END, "calculate"],
    )

    def after_calculation(s):
        if s["outcome"] == "waiting_input":
            return END
        return "plot" if s["wants_chart"] and not s["issue"] else "report"

    g.add_conditional_edges("calculate", after_calculation, [END, "plot", "report"])
    g.add_edge("plot", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=False)


calculation_graph = build_calculation()


async def node_compute(state):
    return await run_branch(calculation_graph, state)
