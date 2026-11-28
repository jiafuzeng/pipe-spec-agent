"""条文问答的计划、初检、覆盖检查、补检与逐项回答。"""

from app.agent.workflow.research import build_research_graph
from app.agent.workflow.runtime import run_branch

retrieval_graph = build_research_graph()


async def node_retrieve(state):
    return await run_branch(retrieval_graph, state)
