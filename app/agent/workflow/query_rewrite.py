"""业务分支共用的检索问题改写节点。"""

from app.agent.language import rewrite_query
from app.agent.state import State
from app.agent.tools import emit
from log import trace


async def node_rewrite(state: State):
    """将原问题改写为检索查询，再进入 ReAct。"""
    q = state["query"]
    intent = state.get("intent") or "retrieve"
    search_query = await rewrite_query(q, intent) or q
    trace("rewrite.node", search_query=search_query)
    emit(
        "plan_step",
        dict(
            text="问题改写为检索查询",
            original=q,
            search_query=search_query,
            questions=[search_query],
        ),
    )
    return dict(search_query=search_query)
