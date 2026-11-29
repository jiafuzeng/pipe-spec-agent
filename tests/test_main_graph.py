import unittest
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import compile_graph
from app.agent.prompts import CHITCHAT_REPLY


class MainGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_chitchat_replies_conversationally(self):
        async def turn():
            return [
                e
                async for e in compile_graph().astream(
                    {"query": "你好", "subject_id": "A"}, stream_mode="custom"
                )
            ]

        with patch(
            "app.agent.workflow.main_graph_nodes.chitchat_reply",
            AsyncMock(return_value="在的，想看哪段规程？"),
        ):
            finals = [
                e for e in await turn()
                if e.get("type") == "answer" and not e.get("partial")
            ]
        self.assertEqual(finals[-1]["text"], "在的，想看哪段规程？")

        with patch(
            "app.agent.workflow.main_graph_nodes.chitchat_reply",
            AsyncMock(return_value=None),
        ):
            finals = [
                e for e in await turn()
                if e.get("type") == "answer" and not e.get("partial")
            ]
        self.assertEqual(finals[-1]["text"], CHITCHAT_REPLY)

    async def test_wait_is_scoped_and_resumes_original_task(self):
        calls = []

        async def compute(state):
            calls.append((state["original_query"], state["resume_data"], state["query"]))
            if not state["resume_data"]:
                return dict(outcome="waiting_input", draft_answer="请补充长度", resume_data={"stage": "length"})
            return dict(outcome="completed", draft_answer="参数已接收")

        graph = compile_graph(InMemorySaver(), branches={"compute": compute})
        config = {"configurable": {"thread_id": "test"}}

        async def turn(query, subject):
            events = [e async for e in graph.astream(
                {"query": query, "subject_id": subject}, config, stream_mode="custom"
            )]
            finals = [e for e in events if e.get("type") == "answer" and not e.get("partial")]
            self.assertEqual(len(finals), 1)
            return finals[0]

        question = "帮我算一下这条管道的修复指数 RI。"
        first = await turn(question, "A")
        self.assertEqual(first["status"], "waiting_input")
        await turn("你好", "A")
        second = await turn(question, "B")
        self.assertNotEqual(first["task_id"], second["task_id"])
        final = await turn("补充：长度80米", "A")
        self.assertEqual(final["task_id"], first["task_id"])
        self.assertEqual(calls[-1], (question, {"stage": "length"}, "补充：长度80米"))
        state = (await graph.aget_state(config)).values
        self.assertEqual(set(state["pending"]), {second["task_id"]})

    async def test_comparison_diagram_uses_compare_and_publishes_once(self):
        async def compare(state):
            return dict(draft_answer="比较结果", outcome="partial")

        graph = compile_graph(branches={"compare": compare})
        events = [e async for e in graph.astream(
            {"query": "比较 CCTV 和 QV，画成图。"}, stream_mode="custom"
        )]
        self.assertEqual(events[-1]["status"], "partial")
        self.assertEqual(events[-1]["text"], "比较结果")
        self.assertEqual(sum(e["type"] == "answer" for e in events), 1)

    async def test_new_pipe_question_does_not_resume_an_unrelated_pending_task(self):
        from app.agent.workflow.main_graph_nodes import node_load_context

        pending = {
            "old-task": {
                "subject_id": "default",
                "intent": "compute",
                "original_query": "帮我算 RI",
                "question": "请补充 F、K、E、T",
                "resume_data": {"params": {"F": "6"}},
            }
        }
        with patch(
            "app.agent.workflow.main_graph_nodes.match_pending",
            AsyncMock(return_value="old-task"),
        ) as match:
            result = await node_load_context(
                {
                    "query": "DN1200 新管段 K=3，计算 RI",
                    "subject_id": "default",
                    "pending": pending,
                }
            )

        match.assert_not_awaited()
        self.assertEqual(result["route"], "recognize")
        self.assertNotEqual(result["task_id"], "old-task")
