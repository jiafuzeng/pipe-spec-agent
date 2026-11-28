"""回答事件推送。"""

from __future__ import annotations

import logging

from app.agent.answers import REFUSAL, normalize_citations
from app.agent.tools import emit
from app.agent.utils.answer_blocks import answer_blocks

log = logging.getLogger(__name__)


def _markdown_body(text: str, *, final: bool = True) -> str:
    """final=False 用于追问缺参的消息：保留「依据 表 8.3.4-1」这类裸表号。"""
    return normalize_citations(text, final=final) or REFUSAL


def emit_partial_answer(text: str, items: list) -> None:
    """推送流式中间回答（Markdown）。"""
    body = _markdown_body(text)
    emit(
        "answer",
        dict(
            text=body,
            blocks=answer_blocks(body),
            format="markdown",
            citations=[item["evidence_id"] for item in items],
            partial=True,
        ),
    )


def emit_final_answer(text: str, items: list, *, status: str, task_id: str) -> dict:
    """推送最终回答（Markdown），并返回节点状态更新。"""
    n = len(items)
    body = _markdown_body(text, final=status != "waiting_input")
    log.info("answer markdown (%d evidence):\n%s", n, body)
    step = "回答校验：已定稿" + (f"（依据 {n} 条）" if n else "（无相关依据）")
    if status != "completed":
        step = f"回答校验：{status}"
    emit("plan_step", dict(text=step))
    emit(
        "answer",
        dict(
            text=body,
            blocks=answer_blocks(body),
            format="markdown",
            citations=[item["evidence_id"] for item in items if item.get("evidence_id")],
            partial=False,
            summary="回答校验",
            task_id=task_id,
        ),
        status=status,
    )
    return dict(evidence=items, draft_answer=body, route="end")
