"""题面中不进入指数公式的事实。只引用已审核正文里同时含标记的条款。"""

import re

from app.agent.workflow.research import passages

SPECS = (
    {
        "label": "管龄",
        "pattern": re.compile(r"管龄"),
        "query": "3.0.4 管龄 30a 以上的管道 普查周期",
        "clause": "3.0.4",
        "markers": ("管龄", "30"),
    },
    {
        "label": "管道材质",
        "pattern": re.compile(r"管材|混凝土"),
        "query": "管材 混凝土 修复指数",
        "clause": None,
        "markers": ("管材", "修复指数"),
    },
)


def _match(items, spec):
    found = []
    for row in passages(items or []):
        quote = row.get("quote") or ""
        clause = row.get("clause_no")
        if spec["clause"] and clause != spec["clause"]:
            continue
        if all(marker in quote for marker in spec["markers"]):
            found.append(row)
    if not found:
        return None
    return min(found, key=lambda row: len(row.get("quote") or ""))


def _note(label, row):
    if not row:
        return ""
    quote_text = row.get("quote") or ""
    if "管龄" in quote_text and "30" in quote_text:
        prefix = "流砂易发，或" if "流砂" in quote_text else ""
        return (
            f"{label}不进入该式。{prefix}管龄 30a 以上的管道，普查周期可相应缩短"
            f"（{row['clause_no']}）。"
        )
    quote = re.sub(r"\s+", " ", row["quote"]).strip()
    if len(quote) > 80:
        quote = quote[:80].rstrip() + "…"
    return f"{label}不进入该式。{quote}（{row['clause_no']}）"


async def collect_side_facts(query, fields, search):
    """返回 (说明, 证据, 检索轨迹)。未命中时不写条款号。"""
    names = {field["name"] for field in fields or []}
    found = []
    for spec in SPECS:
        match = spec["pattern"].search(query or "")
        if match and spec["label"] not in names:
            found.append((match.start(), spec))
    notes, evidence, traces = [], [], []
    for _, spec in sorted(found):
        try:
            items, status = await search(spec["query"])
        except Exception:
            items, status = [], "failed"
        hit = _match(items, spec) if status != "failed" else None
        note = _note(spec["label"], hit)
        if note:
            notes.append(note)
        if hit:
            evidence.append(hit)
        traces.append(
            dict(label=spec["label"], query=spec["query"], status=status, hit=bool(hit))
        )
    return notes, evidence, traces
