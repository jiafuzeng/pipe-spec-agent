"""RI alternate inputs under a reviewed paired-defect rule package."""

from .domain import numeric, structural_grade


class InputError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.payload = {"error": code, "message": message, **details}


def _shown(value):
    text = format(numeric(value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _formula_lines(a, b, alpha, mean, peak, group, basis, n1, n2):
    """规程公式和本次代入。等号右侧使用已经算完的 S、Smax、F。"""
    left, right = _shown(a), _shown(b)
    lines = []
    if group in {"n1", "n2"}:
        lines.append(
            {
                "clause": "8.3.2-3",
                "text": f"n = n1 + n2 = {n1} + {n2} = {_shown(numeric(n1) + numeric(n2))}",
            }
        )
    if group == "n2":
        averaged = (
            f"S = (1/n)(ΣP_i1 + αΣP_i2) = (1/2) × {alpha} × ({left} + {right}) = {_shown(mean)}"
        )
        clause = "8.3.2-1"
    elif group == "n1":
        averaged = (
            f"S = (1/n)(ΣP_i1 + αΣP_i2) = (1/2) × ({left} + {right}) = {_shown(mean)}"
        )
        clause = "8.3.2-1"
    else:
        averaged = f"纵向 1 m 内分值叠加，S = min(P1 + P2, 10) = {_shown(mean)}"
        clause = "8.1.4"
    taken = (
        ("8.3.1-2", f"当 Smax < S 时，F = S = {_shown(max(mean, peak))}")
        if basis == "S"
        else ("8.3.1-1", f"当 Smax ≥ S 时，F = Smax = {_shown(max(mean, peak))}")
        if basis == "Smax"
        else ("8.1.4", f"F = {_shown(max(mean, peak))}")
    )
    lines.extend(
        [
            {"clause": clause, "text": averaged},
            {"clause": "8.3.2-2", "text": f"Smax = max{{P_i}} = {_shown(peak)}"},
            {"clause": taken[0], "text": taken[1]},
        ]
    )
    return lines


def derive_pair(scores, gap_m, policy):
    if len(scores) != 2:
        raise InputError("INVALID_PARAMETER", "双缺陷算例要求两条缺陷记录")
    a, b = map(numeric, scores)
    gap = numeric(gap_m)
    if min(a, b, gap) < 0:
        raise InputError("INVALID_PARAMETER", "分值和纵向净距须为非负数")
    if gap <= numeric(policy["overlap_m"]):
        mean = peak = min(a + b, numeric(policy["score_cap"]))
        group, alpha, basis = "overlap", "1", "overlap"
    else:
        near = gap <= numeric(policy["near_m"])
        mean = (a + b) / 2
        alpha = str(policy["near_weight"]) if near else "1"
        if near:
            mean *= numeric(alpha)
        peak = max(a, b)
        group = "n2" if near else "n1"
        basis = "S" if mean > peak else "Smax"
    n1 = "2" if group == "n1" else "0"
    n2 = "2" if group == "n2" else "0"
    return dict(
        S=str(mean),
        Smax=str(peak),
        F=str(max(mean, peak)),
        group=group,
        gap_m=str(gap),
        alpha=alpha,
        n1=n1,
        n2=n2,
        overlap_m=_shown(policy["overlap_m"]),
        near_m=_shown(policy["near_m"]),
        F_from=basis,
        formula_lines=_formula_lines(a, b, alpha, mean, peak, group, basis, n1, n2),
    )


def resolve_inputs(rule, raw, score_lookup):
    params = dict(raw)
    trace = []
    policy = rule.get("paired_defect_rules")
    if not any(k in params for k in ("defects", "D", "soil")):
        return params, trace
    if not policy or rule.get("fixture_only"):
        raise InputError("RULE_NOT_PUBLISHED", "缺陷推导与映射规则尚未发布")
    if "defects" in params:
        records = params.pop("defects")
        if not isinstance(records, list) or len(records) != 2 or "gap_m" not in params:
            raise InputError("MISSING_PARAMETERS", "请给出两条缺陷记录及纵向净距")
        scores = []
        for record in records:
            if not isinstance(record, dict) or not {"defect", "grade"} <= record.keys():
                raise InputError("MISSING_PARAMETERS", "请提供缺陷类型和等级")
            lookup = score_lookup(record["defect"], record["grade"], rule["version"])
            if "error" in lookup:
                raise InputError(lookup["error"], "缺陷分值表无法唯一核对该记录")
            row = lookup["row"]
            if "score" in record and numeric(record["score"]) != numeric(row["score"]):
                raise InputError(
                    "INVALID_PARAMETER", "题给分值与已审核表项不符", row=row
                )
            scores.append(row["score"])
            trace.append(dict(table_row=row))
        metrics = derive_pair(scores, params.pop("gap_m"), policy)
        if "F" in params and numeric(params["F"]) != numeric(metrics["F"]):
            raise InputError("AMBIGUOUS_MAPPING", "已给 F 与缺陷记录推导结果冲突")
        params["F"] = metrics["F"]
        refs = {
            "S": ["8.3.2-1", "8.3.1-2"],
            "Smax": ["8.3.2-2", "8.3.1-1"],
            "overlap": ["8.1.4"],
        }.get(metrics["F_from"], ["8.3.2"])
        trace.append(dict(metrics, evidence=refs))
    if "D" in params:
        diameter = numeric(params.pop("D"))
        if diameter <= 0 or "F" not in params:
            raise InputError("INVALID_PARAMETER", "管径须为正数且缺陷参数须可核对")
        below_low = numeric(params["F"]) < numeric(policy["low_f"])
        matched = {}
        if below_low:
            value = policy["low_f_E"]
        else:
            rows = [
                r
                for r in policy["diameters"]
                if (
                    r.get("lower") is None
                    or diameter > numeric(r["lower"])
                    or (r.get("include_lower") and diameter == numeric(r["lower"]))
                )
                and (
                    r.get("upper") is None
                    or diameter < numeric(r["upper"])
                    or (r.get("include_upper") and diameter == numeric(r["upper"]))
                )
            ]
            if len(rows) != 1:
                raise InputError("AMBIGUOUS_MAPPING", "管径未匹配唯一表项")
            matched = rows[0]
            value = matched["E"]
        if "E" in params and numeric(params["E"]) != numeric(value):
            raise InputError("AMBIGUOUS_MAPPING", "已给 E 与管径映射冲突")
        params["E"] = str(value)
        trace.append(
            dict(
                D=str(diameter),
                E=params["E"],
                evidence="表8.3.4-2",
                lower=matched.get("lower"),
                upper=matched.get("upper"),
                include_lower=bool(matched.get("include_lower")),
                include_upper=bool(matched.get("include_upper")),
                low_f=str(policy["low_f"]),
                below_low_f=below_low,
            )
        )
    if "soil" in params:
        soil = params.pop("soil")
        if soil not in policy["soils"]:
            raise InputError(
                "AMBIGUOUS_MAPPING",
                "请确认土质表列或直接给出 T",
                candidates=list(policy["soils"]),
            )
        value = policy["soils"][soil]
        if "T" in params and numeric(params["T"]) != numeric(value):
            raise InputError("AMBIGUOUS_MAPPING", "土质表列与已给 T 冲突")
        params["T"] = str(value)
        trace.append(dict(soil=soil, T=params["T"], evidence="表8.3.4-3"))
    bands = policy.get("structural_bands") if policy else None
    if bands and "F" in params:
        graded = structural_grade(bands, params["F"])
        if graded:
            trace.append(graded)
    return params, trace
