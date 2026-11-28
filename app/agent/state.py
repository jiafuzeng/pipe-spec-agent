"""主图状态。pending 跨轮保存，其他执行字段在入口初始化。"""

from typing import Literal, Required, TypedDict

from app.agent.language import Intent


Outcome = Literal["completed", "partial", "blocked", "waiting_input"]


class PendingTask(TypedDict):
    subject_id: str
    intent: Intent
    original_query: str
    question: str
    resume_data: dict


class State(TypedDict, total=False):
    query: Required[str]
    subject_id: str
    task_id: str
    original_query: str
    confirmed: dict[str, dict]
    pending: dict[str, PendingTask]
    resume_data: dict
    outcome: Outcome
    search_query: str
    intent: Intent
    draft_answer: str
    evidence: list
    route: str


def route(state: State) -> str:
    if "route" not in state:
        raise KeyError("route")
    return state["route"]
