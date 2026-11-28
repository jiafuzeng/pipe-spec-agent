"""单轮主图：恢复上下文、路由业务分支、保存待办、统一发布。"""

from langgraph.graph import END, START, StateGraph

from app.agent.state import State, route
from app.agent.workflow.method_comparison import node_compare
from app.agent.workflow.index_calculation import node_compute
from app.agent.workflow.main_graph_nodes import (
    node_dispatch, node_load_context, node_publish, node_recognize, node_review,
)
from app.agent.workflow.clause_retrieval import node_retrieve

_graph = None


def compile_graph(checkpointer=None, store=None, *, branches=None):
    handlers = {"retrieve": node_retrieve, "compare": node_compare, "compute": node_compute}
    handlers.update(branches or {})
    g = StateGraph(State)
    g.add_node("load_context", node_load_context)
    g.add_node("recognize", node_recognize)
    g.add_node("dispatch", node_dispatch)
    g.add_node("review", node_review)
    g.add_node("publish", node_publish)
    g.add_edge(START, "load_context")
    g.add_conditional_edges("load_context", route, ["recognize", "dispatch", "publish"])
    g.add_edge("recognize", "dispatch")
    g.add_conditional_edges("dispatch", route, [*handlers, "publish"])
    for name, handler in handlers.items():
        g.add_node(name, handler)
        g.add_edge(name, "review")
    g.add_edge("review", "publish")
    g.add_edge("publish", END)
    return g.compile(checkpointer=checkpointer, store=store)


workflow = compile_graph()


def get_graph():
    return _graph or workflow


def set_graph(compiled):
    global _graph
    _graph = compiled
