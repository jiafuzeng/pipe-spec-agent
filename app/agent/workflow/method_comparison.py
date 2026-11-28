"""方案对比及证据表可视化。"""

import re

from app.agent.tools import emit
from app.agent.workflow.research import build_research_graph, cell_text
from app.agent.workflow.runtime import run_branch
from app.integrations.mcp_client import invoke


async def visualize(state):
    if re.search(r"曲线|雷达图|柱状图|饼图", state["original_query"]):
        return dict(
            outcome="partial",
            draft_answer=state["draft_answer"]
            + "\n\n当前绘图工具仅支持定性对比表图及参数曲线，本次请求的比较图形未生成。",
        )
    rows = {r["id"]: r for r in state["rows"]}
    entries = [
        {"topic": t["topic"], "dimension": d, "text": cell_text(rows[t["id"]], d)}
        for t in state["tasks"]
        for d in t["dimensions"]
    ]
    args = {"entries": entries}
    if re.search(r"流程图|选型图|决策树", state["original_query"]):
        if not state.get("selection"):
            return dict(
                outcome="partial",
                draft_answer=state["draft_answer"]
                + "\n\n缺少有条款依据的条件与方案对应关系，未生成选型图。",
            )
        args = {"entries": state["selection"], "layout": "selection"}
    chart = await invoke("plot_comparison", args)
    if chart.get("chart_type") != args.get("layout", "table") or chart.get("entries") != args["entries"]:
        return dict(
            outcome="partial",
            draft_answer=state["draft_answer"] + "\n\n对比图生成失败。",
        )
    emit("chart", chart)
    return {}


comparison_graph = build_research_graph(chart_node=visualize)


async def node_compare(state):
    return await run_branch(comparison_graph, state)
