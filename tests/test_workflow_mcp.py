import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

from agentEval.run import parse_sse
from app.agent.answers import TASK_CASES
from app.agent.workflow.index_calculation import build_calculation
from app.agent.workflow.runtime import run_branch
from app.server.application import create_app
from pipe_assessment_mcp import server, storage


K_SWEEP_NEEDS_INPUTS = TASK_CASES[7][0].replace("在此基础上固定其余参数，", "")


async def protocol(name, args):
    async with create_connected_server_and_client_session(server.server) as client:
        response = await client.call_tool(name, args)
        return json.loads(response.content[0].text)


class GraphProtocolTests(unittest.TestCase):
    def exercise(self, questions, graph):
        async def compute(state):
            return await run_branch(graph, state)

        with TestClient(create_app(branches={"compute": compute})) as api:
            sid = api.post("/api/v1/sessions").json()["session_id"]
            events = [
                parse_sse(
                    api.post(f"/api/v1/sessions/{sid}/turns", json={"message": q}).text
                )
                for q in questions
            ]
            self.assertEqual(
                api.get(f"/api/v1/sessions/{sid}").json()["messages"][-1]["events"],
                events[-1],
            )
            topology = api.get("/api/v1/workflow/graphs").json()
            self.assertEqual(set(topology), {"main", "compute", "compare", "retrieve"})
            self.assertIn("verify_defects", topology["compute"]["nodes"])
            for turn in events:
                for chart in (e for e in turn if e["type"] == "chart"):
                    self.assertEqual(chart["chart_type"], "line")
                    self.assertNotIn("resource_id", chart)
            return events

    def test_unpublished_rules_explain_missing_outputs(self):
        async def pending(name, args):
            self.assertEqual(name, "get_calculation_schema")
            return {"status": "pending_review"}

        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LANGGRAPH_DB": tmp + "/db"}),
            patch("app.settings.CHAT_READY", False),
        ):
            (events,) = self.exercise([TASK_CASES[9][0]], build_calculation(pending))
        answer = events[-1]
        self.assertEqual(answer["status"], "blocked")
        for expected in ("RI", "Smax", "修复等级", "T", "规则", "发布"):
            self.assertIn(expected, answer["text"])
        self.assertFalse(any(e["type"] in ("chart", "clarification_required") for e in events))

    def test_k_sensitivity_reports_unavailable_baseline_tool(self):
        async def older_mcp(name, args):
            if name == "suggest_ri_sweep_baseline":
                raise RuntimeError("unknown tool")
            return await protocol(name, args)

        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LANGGRAPH_DB": tmp + "/db", "RULE_FIXTURE": "0"}),
            patch("app.settings.CHAT_READY", False),
            patch("app.agent.workflow.index_calculation.structured") as extractor,
        ):
            (events,) = self.exercise([TASK_CASES[7][0]], build_calculation(older_mcp))

        extractor.assert_not_called()
        self.assertEqual(events[-1]["status"], "blocked")
        self.assertIn("无法调用自动选参工具", events[-1]["text"])
        self.assertFalse(any(e["type"] in {"clarification_required", "chart"} for e in events))

    def test_k_sensitivity_completes_with_a_labeled_example(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp, "RULE_FIXTURE": "0"},
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            events, assessment = self.exercise(
                [
                    TASK_CASES[7][0],
                    "请按现场实测数据计算并画图。" + TASK_CASES[7][0],
                ],
                build_calculation(protocol),
            )
            (explicit,) = self.exercise(
                [TASK_CASES[7][0] + " 固定 F=6、E=6、T=0。"],
                build_calculation(protocol),
            )

        answer = events[-1]
        self.assertEqual(assessment[-1]["status"], "waiting_input", assessment[-1]["text"])
        self.assertFalse(any(e.get("tool") == "calculate_index" for e in assessment))
        explicit_chart = next(e for e in explicit if e["type"] == "chart")
        self.assertEqual([Decimal(y) for _, y in explicit_chart["points"]],
                         list(map(Decimal, ("4.5", "4.8", "5.1", "5.5"))))
        self.assertEqual(answer["status"], "completed", answer["text"])
        self.assertFalse(any(e["type"] == "clarification_required" for e in events))
        self.assertEqual(sum(e.get("tool") == "calculate_index" for e in events), 4)
        self.assertEqual(sum(e.get("tool") == "plot_curve" for e in events), 1)
        chart = next(e for e in events if e["type"] == "chart")
        self.assertEqual([(int(x), Decimal(y)) for x, y in chart["points"]],
                         list(zip((0, 3, 6, 10), map(Decimal, ("3.65", "3.95", "4.25", "4.65")))))
        self.assertEqual(chart["guides"], [{"value": "4", "label": "Ⅱ/Ⅲ"}])
        for fact in ("F = 5", "E = 3", "T = 0", "待审核", "中心商业", "应做修复计划", "应尽快修复"):
            self.assertIn(fact, answer["text"])
        self.assertEqual(answer["text"].count("\n| ---"), 1)
        self.assertIn("600 mm ≤ D ≤ 1000 mm", answer["text"])
        self.assertIn("一般土层", answer["text"])

    def test_curve_protocol_and_rule_gate(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp, "RULE_FIXTURE": "1"},
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            (unofficial,) = self.exercise(
                [TASK_CASES[8][0]], build_calculation(protocol)
            )
            self.assertEqual(unofficial[-1]["status"], "blocked")
            asked, done = self.exercise(
                [K_SWEEP_NEEDS_INPUTS, "补充 F=6 E=6 T=0"],
                build_calculation(protocol, allow_fixture=True),
            )
            self.assertEqual(asked[-1]["status"], "waiting_input")
            self.assertEqual(asked[-1]["task_id"], done[-1]["task_id"])
            results = [e["output"] for e in done if e.get("tool") == "calculate_index"]
            chart = next(e for e in done if e["type"] == "chart")
            self.assertEqual(chart["result_ids"], [r["result_id"] for r in results])
            self.assertEqual(
                [Decimal(y) for _, y in chart["points"]],
                list(map(Decimal, ["4.5", "4.8", "5.1", "5.5"])),
            )
            self.assertEqual(list((storage.data_root() / "artifacts").iterdir()), [])
            self.assertEqual(done[-1]["status"], "completed")

    def test_missing_parameter_reference_keeps_pending_assessment(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp, "RULE_FIXTURE": "0"}),
            patch("app.settings.CHAT_READY", False),
        ):
            first, guide, partial, remaining, done = self.exercise(
                [
                    "帮我算一下这条管道的修复指数 RI。",
                    "给出缺失参数的取值参考。",
                    "F=5、K=6",
                    "剩余参数怎么取？",
                    "E=3、T=0",
                ],
                build_calculation(protocol),
            )
        for turn in (first, guide, partial, remaining):
            self.assertEqual(turn[-1]["status"], "waiting_input", turn[-1]["text"])
            self.assertEqual(turn[-1]["task_id"], first[-1]["task_id"])
            self.assertFalse(any(e.get("tool") in {"calculate_index", "plot_curve"} for e in turn))
        checklist = next(b for b in first[-1]["blocks"] if b["type"] == "table")
        self.assertEqual(checklist["columns"], ["缺失参数", "作用", "请提供", "规程出处"])
        self.assertEqual(
            [row[-1] for row in checklist["rows"]],
            ["8.3.1、8.3.2", "表8.3.4-1", "表8.3.4-2", "表8.3.4-3"],
        )
        for fact in ("Smax", "0、3、6、10", "0、6、8、10"):
            self.assertIn(fact, guide[-1]["text"])
        self.assertNotIn("管段结构性缺陷参数", remaining[-1]["text"])
        self.assertNotIn("地区重要性参数", remaining[-1]["text"])
        self.assertEqual(done[-1]["status"], "completed")

    def test_unpublished_formula_asks_then_calculates_from_worksheet(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp},
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            os.environ.pop("RULE_FIXTURE", None)
            (missing,) = self.exercise(
                [TASK_CASES[8][0]], build_calculation(protocol)
            )
            asked, done = self.exercise(
                [K_SWEEP_NEEDS_INPUTS, "F=6、E=6、T=0，按刚才那四个 K 画图。"],
                build_calculation(protocol),
            )
        text = missing[-1]["text"]
        self.assertEqual(missing[-1]["status"], "waiting_input", text)
        for fact in ("不能计算", "不调用计算工具", "管径", "土质", "表8.3.4-1", "表8.3.4-2", "表8.3.4-3"):
            self.assertIn(fact, text.replace(" ", ""))
        self.assertFalse(any(e.get("tool") == "calculate_index" for e in missing))
        self.assertFalse(any(e["type"] == "chart" for e in missing))
        self.assertNotRegex(text, r"RI\s*[=＝为]\s*[1-9]")
        self.assertEqual(asked[-1]["status"], "waiting_input", asked[-1]["text"])
        self.assertIn("中心商业", asked[-1]["text"])
        self.assertIn("交通干道", asked[-1]["text"])
        self.assertIn("其他行车道路", asked[-1]["text"])
        self.assertIn("所有其他区域", asked[-1]["text"])
        self.assertNotRegex(asked[-1]["text"], r"RI\s*[=＝为]\s*[1-9]")
        self.assertFalse(any(e["type"] == "chart" for e in asked))
        self.assertEqual(done[-1]["status"], "completed", done[-1]["text"])
        chart = next(e for e in done if e["type"] == "chart")
        self.assertEqual(
            [Decimal(y) for _, y in chart["points"]],
            list(map(Decimal, ["4.5", "4.8", "5.1", "5.5"])),
        )
        self.assertIn("Ⅲ", done[-1]["text"])

    def test_k_sensitivity_keeps_explanation_and_results_in_separate_turns(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp}),
            patch("app.settings.CHAT_READY", False),
        ):
            os.environ.pop("RULE_FIXTURE", None)
            asked, guide, f_guide, done = self.exercise(
                [K_SWEEP_NEEDS_INPUTS, "F E T 的取值范围", "F 还是不明确", "F、E、T 都是10"],
                build_calculation(protocol),
            )
        self.assertEqual(asked[-1]["status"], "waiting_input")
        self.assertEqual(asked[-1]["text"].count("中心商业"), 1)
        self.assertNotIn("Smax", asked[-1]["text"])
        self.assertFalse(any(e.get("tool") in {"calculate_index", "plot_curve"} for e in asked))
        self.assertEqual(guide[-1]["status"], "completed", guide[-1]["text"])
        self.assertNotEqual(guide[-1]["task_id"], asked[-1]["task_id"])
        self.assertIn("Smax", guide[-1]["text"])
        self.assertIn("0、3、6、10", guide[-1]["text"])
        self.assertIn("0、6、8、10", guide[-1]["text"])
        self.assertFalse(any(e.get("tool") in {"calculate_index", "plot_curve"} for e in guide))
        self.assertEqual(f_guide[-1]["status"], "completed", f_guide[-1]["text"])
        self.assertIn("F = 5", f_guide[-1]["text"])
        self.assertIn("纵向净距", f_guide[-1]["text"])
        self.assertIn("直接指定", f_guide[-1]["text"])
        self.assertFalse(any(e.get("tool") in {"calculate_index", "plot_curve"} for e in f_guide))
        self.assertEqual(done[-1]["status"], "completed", done[-1]["text"])
        self.assertNotIn("中心商业", done[-1]["text"])
        self.assertNotIn("Smax", done[-1]["text"])
        chart = next(e for e in done if e["type"] == "chart")
        self.assertEqual(
            [(Decimal(x), Decimal(y)) for x, y in chart["points"]],
            list(zip(map(Decimal, ["0", "3", "6", "10"]), map(Decimal, ["9", "9.3", "9.6", "10"]))),
        )
        self.assertEqual(chart["guides"][0]["value"], "7")
        self.assertIn("Ⅳ", done[-1]["text"])
        self.assertEqual(asked[-1]["task_id"], done[-1]["task_id"])
        self.assertEqual(sum(e.get("tool") == "calculate_index" for e in done), 4)
        self.assertEqual(sum(e.get("tool") == "plot_curve" for e in done), 1)
        self.assertEqual(sum(block["type"] == "table" for block in done[-1]["blocks"]), 1)
        refs = {event["evidence_id"]: event["clause_no"] for event in done if event["type"] == "evidence"}
        self.assertIn("表8.3.5", [refs[key] for key in done[-1]["citations"]])

    def test_question_nine_asks_then_plots_from_worksheet(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp},
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            os.environ.pop("RULE_FIXTURE", None)
            (done,) = self.exercise(
                [TASK_CASES[9][0]],
                build_calculation(protocol),
            )
        text = done[-1]["text"]
        self.assertEqual(done[-1]["status"], "completed", text)
        self.assertIn("未单列流砂", text)
        self.assertIn("粉砂层", text)
        self.assertIn("α = 1.1", text)
        self.assertIn("S = 5.5", text)
        self.assertIn("RI = 6.25", text)
        self.assertIn("0.7×5.5", text)
        self.assertIn("(1/n)(ΣP_i1 + αΣP_i2)", text)
        self.assertIn("Smax = max{P_i}", text)
        self.assertIn("当 Smax < S 时，F = S", text)
        self.assertIn("RI = 0.7 × F + 0.1 × K + 0.05 × E + 0.15 × T", text)
        self.assertIn("### （1）S、Smax、F 与修复指数", text)
        self.assertIn("### （2）土质参数 T 对修复决策的影响", text)
        self.assertIn("| 参数 | 取值 | 依据 |", text)
        self.assertIn("**公式**", text)
        self.assertIn("**代入**", text)
        self.assertIn("**等级是否变化**", text)
        self.assertIn("1000 mm < D = 1200 mm ≤ 1500 mm", text)
        self.assertIn("3 < F ≤ 6", text)
        self.assertIn("4 < RI = 6.25 ≤ 7", text)
        self.assertIn("n1 = 0", text)
        self.assertIn("n2 = 2", text)
        self.assertIn("n = n1 + n2", text)
        self.assertIn("不满足 F < 4", text)
        self.assertIn("一般土层", text)
        self.assertIn("土质只改变同一等级内的紧迫程度", text)
        self.assertIn("F 的贡献为 3.85", text)
        self.assertIn("K 的贡献为 0.6", text)
        self.assertIn("降不到该等级", text)
        self.assertIn("表列 T 最大为 10", text)
        self.assertLess(text.index("**缺陷**"), text.index("**公式**"))
        self.assertIn("结构性缺陷等级 Ⅲ", text)
        self.assertIn("修复等级均为 Ⅲ", text)
        self.assertIn("0.15×T", text)
        self.assertIn("需大于 15", text)
        self.assertNotIn("土质列 流砂", text)
        self.assertNotIn("不能自行对应", text)
        self.assertNotIn("正式计算暂不可用", text)
        calculated = [e["output"] for e in done if e.get("tool") == "calculate_index"]
        self.assertEqual(len(calculated), 5)
        self.assertEqual(calculated[0]["source_parameters"].get("soil"), "粉砂层")
        self.assertTrue(all("soil" not in item.get("source_parameters", {}) for item in calculated[1:]))
        chart = next(e for e in done if e["type"] == "chart")
        self.assertEqual(
            [Decimal(y) for _, y in chart["points"]],
            list(map(Decimal, ["4.75", "5.65", "5.95", "6.25"])),
        )
        self.assertEqual([item["value"] for item in chart["guides"]], ["4", "7"])
        self.assertIn("Smax", text)
        trace = "\n".join(
            (e.get("text") or e.get("summary") or "")
            for e in done
            if e["type"] in {"plan_step", "tool_call"}
        )
        self.assertIn("参数已齐", trace)
        self.assertIn("T=0", trace)
        self.assertIn("曲线已生成", trace)
        cited = [e.get("clause_no") for e in done if e["type"] == "evidence"]
        self.assertIn("8.3.4", cited)
        self.assertIn("表8.2.3", cited)
        self.assertTrue(done[-1].get("citations"))

    def test_pair_requires_soil_then_separates_baseline_from_sweep(self):
        # Domain draft exercises pipeline wiring only and never enters the published rules directory.
        from rag.draft_rules import candidate_rules, ROOT

        rules = dict(candidate_rules(ROOT))
        # Draft F has no published upper bound. Supply the test contract's
        # bounded input schema solely for the temporary server instance.
        fixture = Path(ROOT) / "agentEval/fixtures/rules/RI.min.json"
        rules["RI"]["fields"] = json.loads(fixture.read_text())["fields"]

        def contract_rule(kind, version=None):
            return rules.get(kind)

        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp}),
            patch("app.settings.CHAT_READY", False),
            patch.object(server, "rulebook", side_effect=contract_rule),
        ):
            first, done = self.exercise(
                [TASK_CASES[9][0], "补充：确认土质表列为粉砂层"],
                build_calculation(protocol),
            )
            self.assertEqual(first[-1]["status"], "waiting_input")
            self.assertEqual(sum(e.get("tool") == "calculate_index" for e in first), 4)
            self.assertTrue(
                all(
                    "soil" not in e["output"].get("source_parameters", {})
                    for e in first
                    if e.get("tool") == "calculate_index"
                )
            )
            self.assertEqual(done[-1]["status"], "completed", done[-1]["text"])
            self.assertEqual(
                sum(e.get("tool") == "lookup_defect_score" for e in done), 1
            )
            calculated = [
                e["output"] for e in done if e.get("tool") == "calculate_index"
            ]
            self.assertEqual(len(calculated), 5)
            self.assertIn("soil", calculated[0]["source_parameters"])
            chart = next(e for e in done if e["type"] == "chart")
            self.assertEqual(
                chart["result_ids"], [r["result_id"] for r in calculated[1:]]
            )
            self.assertIn("Smax", done[-1]["text"])

    def test_plot_failure_preserves_calculations(self):
        async def no_plot(name, args):
            if name == "plot_curve":
                return {"error": "RESULT_NOT_FOUND"}
            return await protocol(name, args)

        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {"LANGGRAPH_DB": tmp + "/db", "MCP_DATA_DIR": tmp, "RULE_FIXTURE": "1"},
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            (done,) = self.exercise(
                ["计算 RI，F=6 E=6 T=0，K=0、3，画曲线图。"],
                build_calculation(no_plot, allow_fixture=True),
            )
        self.assertEqual(done[-1]["status"], "partial")
        self.assertIn("曲线生成失败", done[-1]["text"])
        self.assertEqual(sum(e.get("tool") == "calculate_index" for e in done), 2)
        self.assertFalse(any(e["type"] == "chart" for e in done))
