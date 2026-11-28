import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from agentEval.run import parse_sse

from rag.dialogue import REFUSAL


class TurnTests(unittest.TestCase):
    def setUp(self):
        from app.server.application import create_app

        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = patch.dict(
            "os.environ",
            {"LANGGRAPH_DB": str(Path(self._tmp.name) / "langgraph.sqlite")},
        )
        env.start()
        self.addCleanup(env.stop)
        offline = patch("app.settings.CHAT_READY", False)
        offline.start()
        self.addCleanup(offline.stop)
        self._client_cm = TestClient(create_app())
        self.api = self._client_cm.__enter__()
        self.addCleanup(self._client_cm.__exit__, None, None, None)
        sid = self.api.post("/api/v1/sessions").json()["session_id"]
        self.url = f"/api/v1/sessions/{sid}/turns"

    def test_chitchat_skips_retrieval_and_summary(self):
        with patch("app.agent.tools.search_clauses") as search:
            text = self.api.post(self.url, json={"message": "你好"}).text
        search.assert_not_called()
        self.assertIn("意图识别：闲聊", text)
        self.assertIn('"intent":"chitchat"', text.replace(" ", ""))
        self.assertIn("基础条文与概念检索", text)
        self.assertIn("检测方法与方案对比", text)
        self.assertIn("计算推理、智能问数与可视化", text)
        self.assertIn("排水管道规程助手", text)
        self.assertIn("event: answer", text)
        self.assertIn("CJJ 181", text)
        self.assertNotIn("ReAct：LLM 总结输出", text)

    def test_compare_skips_calculation_tools(self):
        evidence = [
            {
                "evidence_id": "a",
                "clause_no": "2.1.1",
                "quote": "CCTV 检测即电视检测。",
            },
            {
                "evidence_id": "b",
                "clause_no": "2.1.2",
                "quote": "QV 检测即潜望镜检测。",
            },
        ]
        with patch(
            "app.agent.tools.search_clauses", return_value={"evidence": evidence}
        ):
            text = self.api.post(
                self.url,
                json={
                    "message": "CCTV 与 QV 的适用条件有何差异？",
                },
            ).text
        self.assertIn("event: plan_step", text)
        self.assertIn("检索计划", text)
        self.assertIn("event: tool_call", text)
        self.assertNotIn("calculate_index", text)
        self.assertIn(REFUSAL, text)
        self.assertNotIn("尚未完成语义核对", text)
        self.assertIn("CCTV", text)
        self.assertIn("QV", text)
        self.assertIn("回答校验", text)

    def test_plan_without_evidence_refuses(self):
        with patch("app.agent.tools.search_clauses", return_value={"evidence": []}):
            text = self.api.post(
                self.url,
                json={"message": "请给出检测方案。"},
            ).text
        self.assertIn(REFUSAL, text)

    def test_kn04_no_evidence(self):
        with patch("app.agent.tools.search_clauses", return_value={"evidence": []}):
            self.assertIn(
                REFUSAL, self.api.post(self.url, json={"message": "库外问题"}).text
            )

    def test_search_does_not_call_mcp(self):
        with patch(
            "app.agent.tools.search_clauses", return_value={"evidence": []}
        ) as search:
            self.api.post(self.url, json={"message": "第1.0.1条写了什么？"})
            self.assertEqual(search.call_count, 2)  # 初检与一次定向补检

    def test_index_question_requires_mcp_schema(self):
        text = self.api.post(self.url, json={"message": "计算养护指数"}).text
        events = parse_sse(text)
        self.assertTrue(any(e.get("tool") == "get_calculation_schema" for e in events))
        self.assertEqual(events[-1]["status"], "blocked")

    def test_model_failure_can_return_direct_clause_with_verified_id(self):
        evidence = [
            {
                "evidence_id": "p1",
                "clause_no": "1.0.1",
                "quote": "1.0.1 为加强城镇排水管道检测管理，制定本规程。",
            }
        ]
        with patch(
            "app.agent.tools.search_clauses", return_value={"evidence": evidence}
        ):
            events = parse_sse(
                self.api.post(self.url, json={"message": "编制目的是什么？"}).text
            )
        self.assertEqual(events[-1]["citations"], ["p1"])
        self.assertIn("制定本规程", events[-1]["text"])
        # 正文不写条款号，引用走 citations
        self.assertNotIn("1.0.1", events[-1]["text"])

    def test_remote_timeout_uses_approved_lexical_retrieval(self):
        evidence = [
            {
                "evidence_id": "p1",
                "clause_no": "1.0.1",
                "quote": "为加强城镇排水管道检测管理，制定本规程。",
            }
        ]
        with (
            patch("app.agent.tools.search_clauses", side_effect=TimeoutError),
            patch("app.agent.tools.search_approved_lexical", return_value=evidence),
        ):
            events = parse_sse(
                self.api.post(self.url, json={"message": "编制目的是什么？"}).text
            )
        self.assertTrue(any(e.get("outcome") == "lexical_fallback" for e in events))
        self.assertEqual(events[-1]["citations"], ["p1"])

    def test_all_retrieval_paths_failed(self):
        with (
            patch("app.agent.tools.search_clauses", side_effect=TimeoutError),
            patch("app.agent.tools.search_approved_lexical", side_effect=RuntimeError),
        ):
            events = parse_sse(
                self.api.post(self.url, json={"message": "编制目的是什么？"}).text
            )
        self.assertEqual(events[-1]["status"], "blocked")
        self.assertNotIn(REFUSAL, events[-1]["text"])
