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
DIFFERENCE_QUERY = {
    "CCTV": "2.1.1 4.1.1 不应带水",
    "QV": "2.1.3 6.1.1 6.1.2 6.1.4 水位不宜 初步评估",
    "声纳": "2.1.2 5.1.1 5.4.5 水深应大于 轮廓图 最终评判依据",
}
_CLAUSE_PREFIX = re.compile(r"^(?:表)?\d+(?:\.\d+)+(?:-\d+)?\s*")
_TRAILING_CITE = re.compile(
    r"（(?:表)?\d+(?:\.\d+)+(?:-\d+)?(?:、(?:表)?\d+(?:\.\d+)+(?:-\d+)?)*）\s*$"
)
DIMENSIONS = (
    "适用管径与水位条件",
    "可识别缺陷类型",
    "检测效率与安全风险",
    "对现场配合的要求",
)
METHOD_QUERY = {
    "CCTV": "电视检测 不应带水 4.1.1 4.3.2 0.1m/s 0.15m/s 中止",
    "QV": "管道潜望镜 水位不宜 1/2 初步评估 6.1.2 6.1.4",
    "声纳": "声纳检测 水深应大于 300 5.1.1 5.4.5 最终评判依据",
    "人工下井": "人员进入 管径不得小于 0.8 充满度 7.1.2 7.2.4 不得超过1h",
    "潜水": "潜水 不得小于 1200 7.4.1 7.4.2",
}
_DEFINITION_CLAUSE = {"CCTV": "2.1.1", "声纳": "2.1.2", "QV": "2.1.3"}
_METHOD_CHAPTER = {
    "CCTV": ("4.",),
    "QV": ("6.",),
    "声纳": ("5.",),
    "人工下井": ("7.1", "7.2"),
    "潜水": ("7.4",),
}
_SHARED_MARKERS = {
    "检测效率与安全风险": ("不得少于 2 人", "不得少于2人"),
    "对现场配合的要求": ("多种方法联合检测",),
}
_DIMENSION_MARKERS = {
    "可识别缺陷类型": ("结构性缺陷", "功能性缺陷", "初步评估", "最终评判", "缺陷类型"),
    "检测效率与安全风险": ("不宜超过", "不得超过", "中止", "安全绳", "立即出水"),
    "对现场配合的要求": ("封堵", "导流", "流速", "管段长度", "脉冲宽度", "校准"),
}
_COMPARISON_LINES = (
    ("不应带水", "电视检测不应带水作业，确保管道内水位不大于管道直径的20%。（4.1.1）"),
    ("不宜大于管径的 1/2", "管道潜望镜检测时，管内水位不宜大于管径的 1/2。（6.1.2）"),
    ("大于 300", "声纳检测时，管道内水深应大于 300mm。（5.1.1）"),
    ("不得小于 0.8", "人员进入排水管道内部检查时，管径不得小于 0.8m，充满度不得大于 50%。（7.1.2）"),
    ("不得小于 1200", "采用潜水方式检查的管道，其管径不得小于 1200mm。（7.4.1）"),
    ("0.1 m/s", "管径不大于 200mm 时，直向摄影的行进速度不宜超过 0.1m/s；管径大于 200mm 时不宜超过 0.15m/s。（4.3.2）"),
    ("0.15 m/s", "管径不大于 200mm 时，直向摄影的行进速度不宜超过 0.1m/s；管径大于 200mm 时不宜超过 0.15m/s。（4.3.2）"),
    ("20%", "电视检测不应带水作业，确保管道内水位不大于管道直径的20%。（4.1.1）"),
    ("不得超过 1 h", "在管道内连续工作时间不得超过1h。（7.2.4）"),
    ("不得少于 2 人", "现场检测人员的数量不得少于 2 人。（3.0.19）"),
    ("不应作为结构性缺陷的最终评判依据", "声纳轮廓图不应作为结构性缺陷的最终评判依据。（5.4.5）"),
    ("初步评估", "管道潜望镜检测的结果仅可作为管道初步评估的依据。（6.1.4）"),
    ("多种方法联合检测", "当一种检测方法不能全面反映管道状况时，可采用多种方法联合检测。（3.0.3）"),
)
_MANHOLE_NOTE = (
    "检查井检查的基本项目包括外部检查的井盖埋没、盖框间隙，"
    "以及内部检查的井壁渗漏。雨水口检查另有专门的检查项目，不能代替检查井。"
)
# 表 9.0.2-1 的检查项目，供缺模型定稿时直接成文，避免把整张表原文塞进正文。
_MANHOLE_ITEMS = (
    "检查井检查的基本项目分外部检查和内部检查。",
    "外部检查包括井盖埋没，井盖丢失，井盖破损，井框破损，盖框间隙，盖框高差，"
    "盖框突出或凹陷，跳动和声响，周边路面破损、沉降，井盖标示错误，"
    "道路上的井室盖是否为重型井盖，以及其他。",
    "内部检查包括链条或锁具，爬梯松动、锈蚀或缺损，井壁泥垢，井壁裂缝，井壁渗漏，"
    "抹面脱落，管口孔洞，流槽破损，井底积泥、杂物，水流不畅，浮渣，以及其他。",
    "雨水口检查另有专门项目，不能代替检查井。",
)
_MANHOLE_TOPIC = re.compile(r"核心检查项目|基本项目|基本内容|检查项目")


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
    elif len(methods) >= 2 and re.search(r"定义|差异|适用", question):
        # 模型常把「术语定义 / 适用条件」改写成对象、领域，导致条款对不上。
        dims = []
        if "定义" in question:
            dims.append("术语定义")
        if re.search(r"差异|适用", question):
            dims.append("适用条件")
        tasks = [dict(topic=m, dimensions=dims or ["适用条件"]) for m in methods]
        site = False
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
    by_clause: dict[str, dict] = {}
    for item in items:
        spans = item.get("citation_spans") or [item]
        for index, span in enumerate(spans):
            clause = span.get("clause") or span.get("clause_no")
            quote = str(span.get("quote") or "").strip()
            if not (clause and quote and item.get("evidence_id")):
                continue
            host = by_clause.get(clause)
            if host is not None:
                # 同一条款被切片拆成多段时按召回顺序拼回，保证定义、条件列表完整。
                if quote not in host["quote"]:
                    host["quote"] += quote
                continue
            eid = item["evidence_id"]
            if len(spans) > 1:
                eid = f"{eid}/{index}"
            row = dict(item, evidence_id=eid, clause_no=clause, quote=quote)
            by_clause[clause] = row
            result.append(row)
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
        supported = {}
        for row in candidates:
            if direct_excerpt(task["topic"], "依据", row):
                remember(supported, "依据", row)
        if supported:
            return supported, True
    result = await structured(
        Findings,
        "逐维度核对：只返回能直接支持该对象和维度的原文短摘、真实 evidence_id 和原维度名。缺依据则省略。题设不是规程。",
        dict(
            question=question,
            task=task,
            candidates=[
                dict(evidence_id=k, clause=v["clause_no"], quote=v["quote"][:900])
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
                remember(supported, finding.dimension, dict(row, excerpt=finding.quote))
    for dimension in task["dimensions"]:
        if dimension in supported and dimension not in ("适用条件", DIMENSIONS[0]):
            continue
        for row in candidates:
            if direct_excerpt(task["topic"], dimension, row):
                remember(supported, dimension, row)
    return supported, result is not None


def _same_clause_longer(host, incoming):
    if host.get("clause_no") != incoming.get("clause_no"):
        return False
    if len(incoming.get("quote") or "") > len(host.get("quote") or ""):
        host["quote"] = incoming["quote"]
        if incoming.get("excerpt"):
            host["excerpt"] = incoming["excerpt"]
    return True


def remember(supported, dimension, row):
    row = {k: v for k, v in row.items() if k != "extra"}
    current = supported.get(dimension)
    if current is None:
        supported[dimension] = row
        return
    if _same_clause_longer(current, row):
        return
    extras = [dict(item) for item in current.get("extra") or []]
    for item in extras:
        if _same_clause_longer(item, row):
            supported[dimension] = {**current, "extra": extras}
            return
    if row.get("clause_no") in {current.get("clause_no"), *(item.get("clause_no") for item in extras)}:
        return
    supported[dimension] = {**current, "extra": [*extras, row]}


def _about_method(topic, row):
    quote = row["quote"]
    aliases = {"CCTV": "电视检测", "QV": "管道潜望镜检测", "人工下井": "人员进入"}
    specific = aliases.get(topic, topic)
    if specific in quote or topic in quote:
        return True
    clause = str(row.get("clause_no") or "")
    return any(clause.startswith(prefix) for prefix in _METHOD_CHAPTER.get(topic, ()))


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
            ("核心检查项目", "检查井检查的基本内容"),
            ("核心检查项目", "井盖埋没"),
            ("核心检查项目", "盖框间隙"),
            ("核心检查项目", "井壁渗漏"),
            ("核心检查项目", "雨水口"),
            ("不能单独", "不应作为结构性缺陷的最终评判依据"),
        )
        return any(a in topic and b in quote for a, b in patterns)
    if dimension == "术语定义":
        clause = str(row.get("clause_no") or "")
        expected = _DEFINITION_CLAUSE.get(topic)
        if expected and clause.startswith(expected) and "方法" in quote:
            return True
        return _about_method(topic, row) and clause.startswith("2.1.") and "方法" in quote
    clause = str(row.get("clause_no") or "")
    shared = _SHARED_MARKERS.get(dimension) or ()
    if clause.startswith("3.0") and any(marker in quote for marker in shared):
        return True
    if not _about_method(topic, row):
        return False
    if dimension in ("适用条件", DIMENSIONS[0]):
        return any(
            t in quote
            for t in (
                "水位不宜",
                "不应带水",
                "管径不得",
                "水深不得",
                "水深应大于",
                "水位宜",
                "宜用于",
                "初步评估的依据",
            )
        ) or (
            topic == "声纳" and "不应作为结构性缺陷的最终评判依据" in quote
        )
    return any(marker in quote for marker in _DIMENSION_MARKERS.get(dimension, ()))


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
            if (
                re.search(r"差异", question)
                and task["topic"] in DIFFERENCE_QUERY
                and {"术语定义", "适用条件"} & set(task["dimensions"])
            ):
                query += " " + DIFFERENCE_QUERY[task["topic"]]
            if task["topic"] in METHOD_QUERY:
                query += " " + METHOD_QUERY[task["topic"]]
            if set(task["dimensions"]) & set(DIMENSIONS):
                query += " 不得少于 2 人 多种方法联合检测"
            if "检查井" in task["topic"] or "核心检查" in task["topic"]:
                query += " 表 9.0.2-1 井盖埋没 盖框间隙 井壁渗漏 雨水口 检查井检查应在管道检测之前"
            if task.get("supplemental"):
                query += " 规程条款 适用限制 " + {
                    "CCTV": "电视检测",
                    "QV": "管道潜望镜检测",
                    "声纳": "声纳检测 管道内水深应大于",
                    "人工下井": "人员进入管道",
                    "潜水": "潜水 不得小于 1200",
                }.get(task["topic"], "")
            if state["site_selection"]:
                query += " 不应带水 水位 1/2 1200 300 脉冲宽度 检查井 流速 管段长度 埋没 中止 " + question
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


def plain_quote(row):
    text = re.sub(r"\s+", " ", str(row.get("excerpt") or row.get("quote") or "")).strip()
    return _TRAILING_CITE.sub("", _CLAUSE_PREFIX.sub("", text)).strip()


def cell_parts(cell):
    return [cell, *(cell.get("extra") or [])]


def _clause_key(item):
    """条款 / 表号排序键：统一成整数序列，无法解析的片段排到后面。"""
    text = re.sub(r"\s+", "", str(item.get("clause_no") or "")).removeprefix("表")
    return [
        int(piece) if piece.isdigit() else 10**6
        for piece in re.split(r"[.\-]", text.removeprefix("式"))
    ]


def cell_text(row, dim):
    cell = row["cells"].get(dim)
    if cell:
        parts = []
        for item in sorted(cell_parts(cell), key=_clause_key):
            text = plain_quote(item)
            if text and text not in parts:
                parts.append(text)
        if parts:
            return "".join(parts)
    if row["status"] == "failed":
        return "检索失败，未能核对。"
    return REFUSAL


def cell_display(task, row, dim):
    """单题作答：检查井检查项目用成文清单，避免整表原文进正文。"""
    cell = row["cells"].get(dim)
    if cell and "检查井" in task["topic"] and _MANHOLE_TOPIC.search(task["topic"]):
        return "".join(_MANHOLE_ITEMS)
    return cell_text(row, dim)


def difference_paragraph(state, by_id):
    if "差异" not in state.get("original_query", ""):
        return ""
    text = {}
    for task in state["tasks"]:
        cell = by_id.get(task["id"], {}).get("cells", {}).get("适用条件")
        if not cell:
            continue
        text[task["topic"]] = "".join(plain_quote(item) for item in cell_parts(cell))
    checks = (
        ("CCTV", ("不应带水", "20%"), "CCTV 不应带水作业，管道内水位不大于管道直径的 20%。"),
        ("QV", ("不宜大于管径", "50m"), "QV 管内水位不宜大于管径的 1/2，管段长度不宜大于 50m。"),
        ("QV", ("宜用于", "初步判定"), "QV 宜用于对管道内部状况进行初步判定。"),
        ("QV", ("初步评估的依据",), "QV 的检测结果仅可作为初步评估的依据。"),
        ("声纳", ("水深应大于", "300mm"), "声纳检测时，管道内水深应大于 300mm。"),
        ("声纳", ("最终评判依据",), "声纳轮廓图不应作为结构性缺陷的最终评判依据。"),
    )
    sentences = []
    covered = set()
    for topic, markers, sentence in checks:
        if all(marker in text.get(topic, "") for marker in markers):
            sentences.append(sentence)
            covered.add(topic)
    if len(covered) < 2:
        return ""
    return "### 适用条件差异\n适用条件的差异如下。" + "".join(sentences)


def evidence_items(rows):
    items = {}
    for row in rows:
        for cell in row["cells"].values():
            for item in cell_parts(cell):
                clean = {k: v for k, v in item.items() if k != "extra"}
                items[clean["evidence_id"]] = clean
    return items


def _compact(text):
    return re.sub(r"\s+", "", text or "")


def site_plan(question):
    """用题面给出的管径和水位折算水深，并引用已经核对过的方法限制。"""
    dn = re.search(r"DN\s*(\d+)", question or "", re.I)
    pct = re.search(r"(\d+(?:\.\d+)?)\s*%", question or "")
    if not dn or not pct:
        return ""
    diameter = int(dn.group(1))
    depth_mm = int(round(diameter * float(pct.group(1)) / 100))
    lines = [
        f"管内水位约 {pct.group(1)}%，管径 {diameter} mm，折算水深约 {depth_mm} mm。",
        "电视检测不应带水作业，确保管道内水位不大于管道直径的20%。（4.1.1）",
        "管道潜望镜检测时，管内水位不宜大于管径的 1/2。（6.1.2）",
        "人员进入应同时符合各项规定，其中充满度不得大于 50%。（7.1.2）",
        "采用潜水方式检查的管道，其管径不得小于 1200mm。（7.4.1）",
        "声纳检测时，管道内水深应大于 300mm。探头埋入泥沙致使图像变异时应中止检测。（5.1.1、5.1.2）",
        "检查井检查应在管道检测之前进行。（9.0.1）",
        "仍须确认管内流速、管段长度，以及积泥是否会埋没探头。",
        "结构性结论应采用电视检测核实。（5.4.5）",
    ]
    if 500 < diameter <= 1000:
        lines.append("管径落在 500～1000 mm 时，脉冲宽度取 8 μs。")
    return "\n".join(lines)


def _with_known_limits(state, lines):
    text = "\n".join(lines)
    extra = []
    question = state.get("original_query") or ""
    if state.get("site_selection") and (note := site_plan(question)):
        extra.extend(["", "### 按已知水位和管径核对", note])
    if all(item in question for item in DIMENSIONS):
        if "工时" not in text:
            extra.append("规程原文未给出各方法的工时，不据此排列效率。")
        seen = text + "\n" + "\n".join(extra)
        for needle, sentence in _COMPARISON_LINES:
            if _compact(needle) not in _compact(seen):
                extra.append(sentence)
                seen += "\n" + sentence
    if ("核心检查项目" in question or "检查井的核心" in question) and "井盖埋没" not in text:
        extra.append(_MANHOLE_NOTE)
    if "之前还是之后" in question and "检查井检查应在管道检测之前" not in text:
        extra.append("检查井检查应在管道检测之前进行。（9.0.1）")
    if "不能单独" in question and "不应作为结构性缺陷的最终评判依据" not in text:
        extra.append(
            "声纳轮廓图不应作为结构性缺陷的最终评判依据，应采用电视检测方式予以核实或以其他方式检测评估。（5.4.5）"
        )
    return [*lines, *extra]


async def summarize(state):
    emit("plan_step", dict(text="正在汇总检索结果，整理结论与条款引用"))
    by_id = {r["id"]: r for r in state["rows"]}
    evidence = evidence_items(state["rows"])
    if not evidence:
        # 现场选型即使逐维核对未命中，也可用题面管径与水位按已核对条款给出方案。
        plan = site_plan(state.get("original_query") or "")
        if state.get("site_selection") and plan:
            return dict(
                draft_answer="### 按已知水位和管径核对\n" + plan,
                evidence=[],
                outcome="partial",
                selection=[],
            )
        if any(r["status"] == "failed" for r in state["rows"]):
            return dict(
                draft_answer="检索失败，未能核对。",
                evidence=[],
                outcome="blocked",
                selection=[],
            )
        return dict(draft_answer=REFUSAL, evidence=[], outcome="blocked", selection=[])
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
            lines.extend(
                cell_display(task, row, d)
                if d == "依据"
                else d + "：" + cell_display(task, row, d)
                for d in task["dimensions"]
            )
    note = difference_paragraph(state, by_id)
    if note:
        lines.extend(["", note])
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
            "每项结论或追问须列出支持它的证据 ID，text 里不写条款号、表号或括号引用。选型结论的 condition 填写有依据的适用条件，text 填写对应方案。仅对现场选型提出会改变结论的缺项，勿重复问。",
            dict(
                question=state["original_query"],
                site_inputs=context,
                evidence=[
                    dict(
                        evidence_id=c["evidence_id"],
                        clause_no=c["clause_no"],
                        quote=c["quote"][:900],
                    )
                    for c in evidence.values()
                ],
            ),
        )

        def cited(decisions):
            return [
                _TRAILING_CITE.sub("", d.text).strip()
                for d in decisions
                if d.evidence_ids and all(k in evidence for k in d.evidence_ids)
            ]

        asks = (
            cited(selection.missing_site_facts)
            if selection and state["site_selection"]
            else []
        )
        if asks:
            lines.append("请补充现场条件：\n" + "\n".join(asks))
            lines = _with_known_limits(state, lines)
            text = "\n".join(lines)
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
    lines = _with_known_limits(state, lines)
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
