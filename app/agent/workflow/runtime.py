"""子图在独立状态中运行，沿用父图的 SSE 通道。"""

from app.agent.tools import bind_stream_writer, reset_stream_writer


async def run_branch(graph, state):
    token = bind_stream_writer()
    try:
        result = await graph.ainvoke(state)
    finally:
        reset_stream_writer(token)
    return {
        key: result[key]
        for key in ("draft_answer", "evidence", "outcome", "resume_data", "confirmed")
        if key in result
    }
