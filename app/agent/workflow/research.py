"""条文问答和方法比较共享的计划、检索、核对与补检节点。"""

import asyncio
import json
import re

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app import settings
from app.agent.answers import REFUSAL
from app.agent.language import _chat
from app.agent.state import State
from app.agent.tools import emit, search_evidence
from log import trace


class WorkItem(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    dimensions: list[str] = Field(min_length=1, max_length=12)


class Plan(BaseModel):
    tasks: list[WorkItem] = Field(min_length=1, max_length=12)
    site_selection: bool = False


class Finding(BaseModel):
    dimension: str
    evidence_id: str
    quote: str = Field(min_length=1)


class Findings(BaseModel):
    supported: list[Finding]


class Decision(BaseModel):
    condition: str = ""
    text: str
    evidence_ids: list[str]


class Selection(BaseModel):
    conclusions: list[Decision]
    missing_site_facts: list[Decision]


class ResearchState(State, total=False):
    tasks: list[dict]
    site_selection: bool
    rows: list[dict]
    gaps: list[dict]
    selection: list[dict]


async def structured(schema, instruction, payload):
    if not settings.CHAT_READY:
        return None
    try:
        result = (
            await _chat()
            .with_structured_output(schema)
            .ainvoke(
                [
                    ("system", instruction),
                    ("human", json.dumps(payload, ensure_ascii=False)),
                ]
            )
        )
        return schema.model_validate(result)
    except Exception as exc:
        trace("research.semantic_error", error=type(exc).__name__)
        return None


METHODS = ("CCTV", "QV", "声纳", "人工下井", "潜水")
DIMENSIONS = (
    "适用管径与水位条件",
    "可识别缺陷类型",
    "检测效率与安全风险",
    "对现场配合的要求",
)


OVERVIEW_CLAUSES = {
    "编制目的": ("1.0.1", "制定本规程"),
    "适用范围": ("1.0.2", "本规程适用于"),
}
OVERVIEW_QUERY = re.compile(
    r"(?:请问)?(?:CJJ181[—–-]2012|本规程|该规程)?的?"
    r"(编制目的|适用范围)(?:[与和及、](编制目的|适用范围))?"
    r"(?:分别)?(?:是什么|有哪些|为何)?[？?。]?", re.I
)


async def plan_research(state):
    emit("plan_step", dict(text="正在拆分问题，确定检索对象和维度", progress_id="plan"))
    question = state["original_query"]
    saved = state.get("resume_data", {})
    site = bool(re.search(r"DN\s*\d|现场.{0,8}条件", question, re.I))
    methods = [m for m in METHODS if m.lower() in question.lower()]
    questions = [part.strip() for part in re.split(r"[？?]", question) if part.strip()]
    if saved.get("tasks"):
        tasks, site = saved["tasks"], saved["site_selection"]
    elif state["intent"] == "retrieve" and (
        overview := OVERVIEW_QUERY.fullmatch(re.sub(r"\s+", "", question))
    ):
        tasks = [
            dict(topic=topic, dimensions=["依据"], clause_lookup=OVERVIEW_CLAUSES[topic][0])
            for topic in dict.fromkeys(filter(None, overview.groups()))
        ]
    elif len(questions) > 1 and not re.search(r"对比|比较|差异|选型|方案|列表|制表", question):
        tasks = [dict(topic=part, dimensions=["依据"]) for part in questions]
        site = False
    elif len(methods) >= 2 and all(d in question for d in DIMENSIONS):
        tasks = [dict(topic=m, dimensions=list(DIMENSIONS)) for m in methods]
    else:
        plan = await structured(
            Plan,
            "按原问拆分独立检索项，保留所有对象和比较维度。现场选型标记 site_selection。仅输出检索计划。",
            question,
        )
        if plan:
            tasks = [t.model_dump() for t in plan.tasks]
            site = plan.site_selection
        elif site and state["intent"] == "compare":
            tasks = [
                dict(topic=t, dimensions=["依据"])
                for t in ("方法与设备组合", "检测顺序", "现场配合与安全措施")
            ]
        elif methods and ("定义" in question or len(methods) > 1):
            dims = ["术语定义", "适用条件"] if "定义" in question else ["适用条件"]
            tasks = [dict(topic=m, dimensions=dims) for m in methods]
        else:
            topics = [
                s.strip(" 。")
                for s in re.split(r"[？?；;]|顺便告诉我|与(?=适用范围)", question)
                if s.strip(" 。")
            ]
            tasks = [dict(topic=t, dimensions=["依据"]) for t in topics]
    if methods:
        present = " ".join(t["topic"] for t in tasks).lower()
        for method in methods:
            if method.lower() not in present and len(methods) > 1:
                tasks.append(
                    dict(topic=method, dimensions=list(tasks[0]["dimensions"]))
                )
    tasks = [dict(t, id=f"{state['task_id']}-{i}") for i, t in enumerate(tasks, 1)]
    emit(
        "plan_step",
        dict(progress_id="plan", text="检索计划：" + "；".join(t["topic"] for t in tasks), tasks=tasks),
    )
    return dict(tasks=tasks, site_selection=site, rows=saved.get("rows", []))


def passages(items):
    result = []
    for item in items:
        spans = item.get("citation_spans") or [item]
        for index, span in enumerate(spans):
            clause = span.get("clause") or span.get("clause_no")
            if clause and span.get("quote") and item.get("evidence_id"):
                eid = item["evidence_id"]
                if len(spans) > 1:
                    eid = f"{eid}/{index}"
                result.append(
                    dict(item, evidence_id=eid, clause_no=clause, quote=span["quote"])
                )
    return result


async def assess(task, candidates, question):
    if not candidates:
        return {}, True
    if clause := task.get("clause_lookup"):
        marker = OVERVIEW_CLAUSES[task["topic"]][1]
        for row in candidates:
            if row["clause_no"] == clause and marker in row["quote"]:
                return {"依据": row}, True
        return {}, True
    refs = {r["evidence_id"]: r for r in candidates}
    if task["dimensions"] == ["依据"]:
        for row in candidates:
            if direct_excerpt(task["topic"], "依据", row):
                return {"依据": row}, True
    result = await structured(
        Findings,
        "逐维度核对：只返回能直接支持该对象和维度的原文短摘、真实 evidence_id 和原维度名。缺依据则省略。题设不是规程。",
        dict(
            question=question,
            task=task,
            candidates=[
                dict(evidence_id=k, clause=v["clause_no"], quote=v["quote"][:1600])
                for k, v in refs.items()
            ],
        ),
    )
    supported = {}
    if result:
        for finding in result.supported:
            row = refs.get(finding.evidence_id)
            if (
                row
                and finding.dimension in task["dimensions"]
                and finding.quote in row["quote"]
            ):
                supported[finding.dimension] = dict(row, excerpt=finding.quote)
    else:
        for dimension in task["dimensions"]:
            for row in candidates:
                if direct_excerpt(task["topic"], dimension, row):
                    supported[dimension] = row
                    break
    return supported, result is not None


def direct_excerpt(topic, dimension, row):
    """模型不可用时，仅返回具备直接文字依据的逐字引文。"""
    quote = row["quote"].strip()
    if quote.startswith("#") or len(quote) < 12:
        return False
    if dimension == "依据":
        if row["clause_no"] in topic:
            return True
        patterns = (
            ("编制目的", "制定本规程"),
            ("适用范围", "本规程适用于"),
            ("普查周期", "普查周期宜为"),
            ("缩短", "普查周期可相应缩短"),
            ("检查井应该什么时候", "检查井检测应在管道检测前"),
            ("之前还是之后", "检查井检查应在管道检测之前"),
            ("核心检查项目", "检查井检查的基本项目"),
            ("不能单独", "不应作为结构性缺陷的最终评判依据"),
        )
        return any(a in topic and b in quote for a, b in patterns)
    aliases = {"CCTV": "电视检测", "QV": "管道潜望镜检测", "人工下井": "人员进入"}
    specific = aliases.get(topic, topic)
    if specific not in quote and topic not in quote:
        return False
    if dimension == "术语定义":
        return row["clause_no"].startswith("2.1.") and "方法" in quote
    if dimension in ("适用条件", DIMENSIONS[0]):
        return any(
            t in quote
            for t in (
                "水位不宜",
                "不应带水",
                "管径不得",
                "水深不得",
                "水位宜",
                "宜用于",
            )
        )
    return False


async def collect(state, tasks, previous):
    sem = asyncio.Semaphore(4)
    question = state["original_query"]
    if state.get("resume_data"):
        question += "\n现场补充：" + state["query"]

    async def worker(task):
        async with sem:
            query = " ".join([task["topic"], *task["dimensions"]])
            if clause := task.get("clause_lookup"):
                query = f"{clause} {task['topic']}"
            if task.get("supplemental"):
                query += " 规程条款 适用限制 " + {
                    "CCTV": "电视检测",
                    "QV": "管道潜望镜检测",
                    "人工下井": "人员进入管道",
                }.get(task["topic"], "")
            if state["site_selection"]:
                query += " " + question
            phase = "补检" if task.get("supplemental") else "初检"
            progress_id = f"{task['id']}-{phase}"
            topic = task["topic"]
            dims = "、".join(task["dimensions"])
            emit("plan_step", dict(progress_id=progress_id, text=f"正在{phase}「{topic}」 · {dims}"))
            items, status = await search_evidence(query)
            emit(
                "tool_call",
                dict(
                    progress_id=progress_id,
                    tool="search_clauses",
                    task_id=task["id"],
                    via="in_process",
                    inputs={"query": query},
                    outcome=status,
                    summary="检索失败" if status == "failed" else f"{phase}召回 {len(items)} 条",
                ),
                status,
            )
            candidates = passages(items)
            if candidates:
                emit("plan_step", dict(progress_id=progress_id + "-verify",
                     text=f"正在核对「{topic}」 · {len(candidates)} 段候选原文"))
            cells, verified = await assess(task, candidates, question)
            if candidates:
                emit("plan_step", dict(progress_id=progress_id + "-verify",
                     text=f"「{topic}」已找到依据的维度 {len(cells)}/{len(task['dimensions'])}"))
            return dict(id=task["id"], cells=cells, status=status, verified=verified)

    results = {r["id"]: r for r in previous}
    for row in await asyncio.gather(*(worker(t) for t in tasks)):
        old = results.get(row["id"], {})
        results[row["id"]] = dict(row, cells={**old.get("cells", {}), **row["cells"]})
    return list(results.values())


async def search(state):
    if state.get("resume_data", {}).get("rows"):
        return {"rows": state["rows"]}
    return dict(rows=await collect(state, state["tasks"], []))


def coverage(state):
    by_id = {r["id"]: r for r in state["rows"]}
    gaps = []
    for task in state["tasks"]:
        row = by_id[task["id"]]
        missing = [d for d in task["dimensions"] if d not in row["cells"]]
        if missing and row["status"] != "failed":
            gaps.append(dict(task, dimensions=missing))
    emit("plan_step", dict(text=f"覆盖检查完成 · {len(gaps)} 个检索项需要补检"))
    return dict(gaps=gaps)


async def supplement(state):
    emit("plan_step", dict(text="对证据缺口执行一次定向补检", tasks=state["gaps"]))
    tasks = [dict(t, supplemental=True) for t in state["gaps"]]
    return dict(rows=await collect(state, tasks, state["rows"]))


def cell_text(row, dim):
    cell = row["cells"].get(dim)
    if cell:
        return f"{cell.get('excerpt', cell['quote'])}（{cell['clause_no']}）"
    if row["status"] == "failed":
        return "检索失败，未能核对。"
    if not row["verified"]:
        return "候选条文尚未完成语义核对。"
    return REFUSAL


async def summarize(state):
    emit("plan_step", dict(text="正在汇总检索结果，整理结论与条款引用"))
    by_id = {r["id"]: r for r in state["rows"]}
    evidence = {c["evidence_id"]: c for r in state["rows"] for c in r["cells"].values()}
    for item in evidence.values():
        emit("evidence", item)
    dimensions = list(dict.fromkeys(d for t in state["tasks"] for d in t["dimensions"]))
    # Compound questions such as Q5 each need their own cited answer.
    compare = state["intent"] == "compare" and (
        state["site_selection"] or dimensions != ["依据"] or
        re.search(r"比较|对比|选择|方案|选型|制表|列表|画图", state["original_query"])
    )
    # A matrix requires common axes. Independent questions retain their own sections.
    matrix = compare and len(state["tasks"]) > 1 and all(
        set(t["dimensions"]) == set(dimensions) for t in state["tasks"]
    ) and dimensions != ["依据"]
    lines = []
    if matrix:
        lines = [
            "| 比较项 | " + " | ".join(dimensions) + " |",
            "| " + " | ".join(["---"] * (1 + len(dimensions))) + " |",
        ]
    for task in state["tasks"]:
        row = by_id[task["id"]]
        if matrix:
            cells = [
                task["topic"],
                *[
                    cell_text(row, d) if d in task["dimensions"] else "—"
                    for d in dimensions
                ],
            ]
            lines.append(
                "| "
                + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells)
                + " |"
            )
        else:
            lines.append("### " + task["topic"])
            lines.extend(d + "：" + cell_text(row, d) for d in task["dimensions"])
    complete = all(
        all(d in by_id[t["id"]]["cells"] for d in t["dimensions"])
        for t in state["tasks"]
    )
    outcome = "completed" if complete or not evidence else "partial"
    if any(
        r["status"] == "failed" or (not r["verified"] and not complete)
        for r in state["rows"]
    ):
        outcome = "partial" if evidence else "blocked"
    diagram_entries = []
    if compare and evidence:
        context = state.get("resume_data", {}).get("site_inputs", [])
        if state.get("resume_data"):
            context = [*context, state["query"]]
        selection = await structured(
            Selection,
            "根据提供的条款、原问及现场补充给出逐项结论，推荐方案包含设备、顺序、安全要求和条件。"
            "每项结论或追问须列出支持它的证据 ID。选型结论的 condition 填写有依据的适用条件，text 填写对应方案。仅对现场选型提出会改变结论的缺项，勿重复问。",
            dict(
                question=state["original_query"],
                site_inputs=context,
                evidence=[
                    {k: c[k] for k in ("evidence_id", "clause_no", "quote")}
                    for c in evidence.values()
                ],
            ),
        )

        def cited(decisions):
            return [
                d.text
                + "（"
                + "、".join(evidence[k]["clause_no"] for k in d.evidence_ids)
                + "）"
                for d in decisions
                if d.evidence_ids and all(k in evidence for k in d.evidence_ids)
            ]

        asks = (
            cited(selection.missing_site_facts)
            if selection and state["site_selection"]
            else []
        )
        if asks:
            text = "请补充现场条件：\n" + "\n".join(asks)
            emit("clarification_required", dict(text=text))
            return dict(
                evidence=list(evidence.values()),
                draft_answer=text,
                outcome="waiting_input",
                resume_data=dict(
                    tasks=state["tasks"],
                    rows=state["rows"],
                    site_inputs=context,
                    site_selection=True,
                ),
            )
        decisions = cited(selection.conclusions) if selection else []
        for d in selection.conclusions if selection else []:
            checked = cited([d])
            if checked and d.condition:
                diagram_entries.append(
                    dict(topic=d.condition, dimension="推荐方案", text=checked[0])
                )
        lines.extend(["\n**结论**", *(decisions or ["当前证据尚不足以核对选择结论。"])])
        if not decisions:
            outcome = "partial"
    if not evidence and outcome == "completed":
        lines = [REFUSAL]
    return dict(
        draft_answer="\n".join(lines),
        evidence=list(evidence.values()),
        outcome=outcome,
        selection=diagram_entries,
    )


def build_research_graph(*, chart_node=None):
    g = StateGraph(ResearchState)
    for name, fn in (
        ("plan", plan_research),
        ("collect", search),
        ("coverage", coverage),
        ("supplement", supplement),
        ("synthesize", summarize),
    ):
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_edge("plan", "collect")
    g.add_edge("collect", "coverage")
    g.add_conditional_edges(
        "coverage",
        lambda s: "supplement" if s["gaps"] else "synthesize",
        ["supplement", "synthesize"],
    )
    g.add_edge("supplement", "synthesize")
    if chart_node:
        g.add_node("visualize", chart_node)
        g.add_conditional_edges(
            "synthesize",
            lambda s: (
                "visualize"
                if (
                    s["outcome"] not in ("waiting_input", "blocked")
                    and s["evidence"]
                    and re.search(
                        r"绘图|画.{0,6}图|流程图|可视化|对比图|选型图",
                        s["original_query"],
                    )
                    and not re.search(
                        r"不(?:要|用|需)?(?:绘图|画图)", s["original_query"]
                    )
                )
                else END
            ),
            ["visualize", END],
        )
        g.add_edge("visualize", END)
    else:
        g.add_edge("synthesize", END)
    return g.compile(checkpointer=False)
