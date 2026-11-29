"""主图节点：上下文恢复、意图识别、分发、结果检查与发布。"""

import re
from uuid import uuid4

from app.agent.answers import classify_turn, is_new_pipe_query, skip_intent_llm
from app.agent.language import chitchat_reply, match_pending, recognize_intent
from app.agent.prompts import CHITCHAT_REPLY, INTENT_LABEL
from app.agent.state import PendingTask, State
from app.agent.tools import emit
from app.agent.utils.reply import emit_final_answer
from app.agent.workflow.index_calculation import (
    SHARED_VALUE, parameter_range_fields, wants_missing_parameter_guidance,
)
from log import trace


async def node_load_context(state: State):
    query = state["query"].strip()
    subject = state.get("subject_id", "default")
    pending = state.get("pending", {})
    candidates = {
        key: (task["original_query"], task["question"])
        for key, task in pending.items()
        if task["subject_id"] == subject
    }
    update = dict(
        subject_id=subject, task_id=uuid4().hex, original_query=query,
        resume_data={}, search_query="", draft_answer="", evidence=[],
        outcome="completed", route="recognize",
    )
    if not query.startswith(("新问题", "另问")) and parameter_range_fields(query):
        calculations = [pending[key] for key in candidates if pending[key]["intent"] == "compute"]
        # 只借用指标上下文，保留原待办和它的补参状态。
        if len(calculations) == 1 and not re.search(r"\b(?:RI|MI)\b", query, re.I):
            update["original_query"] = calculations[0]["original_query"]
        update.update(intent="compute", route="dispatch")
        return update
    if not candidates or classify_turn(query) == "chitchat":
        return update
    mentioned = [key for key in candidates if key in query]
    if len(mentioned) > 1:
        target = "ambiguous"
    elif len(mentioned) == 1:
        target = mentioned[0]
    elif query.startswith(("补充", "更正", "修正", "演示用")) and len(candidates) == 1:
        target = next(iter(candidates))
    elif len(candidates) == 1 and is_new_pipe_query(query):
        return update
    elif wants_missing_parameter_guidance(query) and not query.startswith(("新问题", "另问")):
        calculations = [key for key in candidates if pending[key]["intent"] == "compute"]
        target = calculations[0] if len(calculations) == 1 else "ambiguous"
    elif len(candidates) == 1 and (
        re.match(r"^[FEKTGD]\s*[=＝]", query, re.I)
        or (pending[next(iter(candidates))]["intent"] == "compute" and SHARED_VALUE.fullmatch(query))
    ):
        target = next(iter(candidates))
    elif query.startswith(("新问题", "另问")):
        return update
    else:
        target = await match_pending(query, candidates)
    if target in candidates:
        task = pending[target]
        update.update(task_id=target, original_query=task["original_query"],
                      intent=task["intent"], resume_data=task["resume_data"], route="dispatch")
        emit("plan_step", dict(text="恢复当前管段的待办任务", task_id=target))
    elif target != "new":
        choices = "\n".join(f"- {key}：{question}" for key, (question, _) in candidates.items())
        update.update(route="publish", outcome="waiting_input",
                      draft_answer=f"请注明要补充的任务 ID，或以“新问题”开头。\n{choices}")
    return update


async def node_recognize(state: State):
    """寒暄与术语/适用条件检索用规则直出；其余再交给 LLM 复核。"""
    emit("plan_step", dict(text="正在识别问题类型", progress_id="intent"))
    q = state["query"]
    hint = classify_turn(q)
    if skip_intent_llm(q, hint):
        intent = hint
    else:
        proposal = await recognize_intent(q, hint=hint)
        intent = proposal or hint
    label = INTENT_LABEL.get(intent, intent)
    trace("recognize", intent=intent, query=q)
    emit(
        "plan_step",
        dict(
            text=f"意图识别：{label}",
            intent=intent,
            intent_label=label,
            progress_id="intent",
        ),
    )
    return dict(intent=intent, route="dispatch")


async def node_dispatch(state: State):
    if "intent" not in state:
        raise KeyError("intent")
    if "task_id" not in state:
        raise KeyError("task_id")
    intent = state["intent"]
    emit("plan_step", dict(text=f"进入{INTENT_LABEL[intent]}", intent=intent,
                           task_id=state["task_id"]))
    if intent == "chitchat":
        reply = await chitchat_reply(state["query"])
        return dict(route="publish", draft_answer=reply or CHITCHAT_REPLY)
    return dict(route=intent)


def node_review(state: State):
    """在发布前保存待办，或清理本次完成的任务。"""
    pending = dict(state.get("pending", {}))
    if "task_id" not in state:
        raise KeyError("task_id")
    if "draft_answer" not in state:
        raise KeyError("draft_answer")
    if "outcome" not in state:
        raise KeyError("outcome")
    task_id = state["task_id"]
    draft_answer = state["draft_answer"]
    outcome = state["outcome"]
    if not draft_answer.strip() or outcome not in {
        "completed", "partial", "blocked", "waiting_input"
    }:
        return dict(outcome="blocked", draft_answer="业务分支未返回可发布的结果。")
    if outcome == "waiting_input":
        if "subject_id" not in state:
            raise KeyError("subject_id")
        if "intent" not in state:
            raise KeyError("intent")
        if "original_query" not in state:
            raise KeyError("original_query")
        if "resume_data" not in state:
            raise KeyError("resume_data")
        task: PendingTask = {
            "subject_id": state["subject_id"],
            "intent": state["intent"],
            "original_query": state["original_query"],
            "question": draft_answer,
            "resume_data": state["resume_data"],
        }
        pending[task_id] = task
    else:
        pending.pop(task_id, None)
    return dict(pending=pending)


def node_publish(state: State):
    if "draft_answer" not in state:
        raise KeyError("draft_answer")
    if "evidence" not in state:
        raise KeyError("evidence")
    if "outcome" not in state:
        raise KeyError("outcome")
    if "task_id" not in state:
        raise KeyError("task_id")
    return emit_final_answer(
        state["draft_answer"],
        state["evidence"],
        status=state["outcome"],
        task_id=state["task_id"],
    )
