import asyncio
import unittest
from unittest.mock import patch

from app.agent.answers import TASK_CASES
from app.agent.graph import compile_graph


class BusinessGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_standard_overview_with_semantic_service_unavailable(self):
        items = [
            dict(evidence_id="purpose", clause_no="1.0.1", quote="规范检测技术，统一评估标准，制定本规程。"),
            dict(evidence_id="scope", clause_no="1.0.2", quote="本规程适用于对既有城镇排水管道及其附属构筑物进行的检测与评估。"),
        ]
        with (
            patch("app.settings.CHAT_READY", False),
            patch("app.agent.workflow.research.structured", return_value=None) as semantic,
            patch("app.agent.workflow.research.search_evidence", return_value=(items, "succeeded")) as search,
        ):
            events = [e async for e in compile_graph().astream(
                {"query": TASK_CASES[0][0]}, stream_mode="custom"
            )]
        semantic.assert_not_awaited()
        self.assertEqual(search.await_count, 2)
        self.assertEqual(events[-1]["status"], "completed")
        for item in items:
            self.assertIn(item["quote"], events[-1]["text"])
            # 正文不写条款号，引用走 citations
            self.assertNotIn(item["clause_no"], events[-1]["text"])
            self.assertIn(item["evidence_id"], events[-1]["citations"])

    async def test_concurrent_search_progress_arrives_before_results(self):
        release = asyncio.Event()
        started = set()
        finished = set()

        async def search(query):
            await asyncio.wait_for(release.wait(), timeout=3)
            return [], "succeeded"

        with (
            patch("app.settings.CHAT_READY", False),
            patch("app.agent.workflow.research.search_evidence", side_effect=search),
        ):
            async for event in compile_graph().astream({"query": TASK_CASES[0][0]}, stream_mode="custom"):
                key = event.get("progress_id", "")
                if key.endswith("-初检"):
                    if event["type"] == "plan_step":
                        started.add(key)
                        if len(started) == 2:
                            release.set()
                    elif event["type"] == "tool_call":
                        self.assertTrue(release.is_set())
                        finished.add(key)
        self.assertEqual(len(started), 2)
        self.assertEqual(started, finished)

    async def test_comparison_plan_precedes_parallel_search(self):
        entered = 0
        parallel = asyncio.Event()

        async def search(query):
            nonlocal entered
            entered += 1
            if entered >= 2:
                parallel.set()
            await asyncio.wait_for(parallel.wait(), 2)
            return [], "succeeded"

        with (
            patch("app.agent.workflow.research.search_evidence", side_effect=search),
            patch("app.settings.CHAT_READY", False),
        ):
            events = [
                e
                async for e in compile_graph().astream(
                    {"query": TASK_CASES[3][0].replace("、潜水五种", "四种")}, stream_mode="custom"
                )
            ]
        plan = next(i for i, e in enumerate(events) if e.get("tasks"))
        self.assertEqual(len(events[plan]["tasks"]), 4)
        self.assertGreater(
            next(i for i, e in enumerate(events) if e["type"] == "tool_call"), plan
        )
        self.assertEqual(events[-1]["type"], "answer")

    async def test_retrieval_failure_is_reported(self):
        with (
            patch(
                "app.agent.workflow.research.search_evidence",
                return_value=([], "failed"),
            ),
            patch("app.settings.CHAT_READY", False),
        ):
            events = [
                e
                async for e in compile_graph().astream(
                    {"query": TASK_CASES[0][0]}, stream_mode="custom"
                )
            ]
        self.assertEqual(events[-1]["status"], "blocked")
        self.assertIn("检索失败", events[-1]["text"])

    async def test_site_selection_resumes_with_cached_evidence(self):
        from langgraph.checkpoint.memory import InMemorySaver
        from app.agent.workflow.research import (
            Plan,
            Findings,
            Finding,
            Selection,
            Decision,
        )

        item = {
            "evidence_id": "site",
            "clause_no": "test-1",
            "quote": "测试场景要求核对现场条件。",
        }

        async def semantic(schema, instruction, payload):
            if schema is Plan:
                return Plan(
                    tasks=[{"topic": "现场选型", "dimensions": ["适用条件"]}],
                    site_selection=True,
                )
            if schema is Findings:
                return Findings(
                    supported=[
                        Finding(
                            dimension="适用条件",
                            evidence_id="site",
                            quote=item["quote"],
                        )
                    ]
                )
            if schema is Selection:
                if payload["site_inputs"]:
                    return Selection(
                        conclusions=[
                            Decision(
                                text="已根据补充条件完成选型", evidence_ids=["site"]
                            )
                        ],
                        missing_site_facts=[],
                    )
                return Selection(
                    conclusions=[],
                    missing_site_facts=[
                        Decision(text="请确认现场条件", evidence_ids=["site"])
                    ],
                )

        graph = compile_graph(InMemorySaver())

        async def turn(q):
            return [
                e
                async for e in graph.astream(
                    {"query": q},
                    {"configurable": {"thread_id": "site"}},
                    stream_mode="custom",
                )
            ]

        with (
            patch("app.agent.workflow.research.structured", side_effect=semantic),
            patch(
                "app.agent.workflow.research.search_evidence",
                return_value=([item], "succeeded"),
            ) as search,
        ):
            first = await turn(TASK_CASES[6][0].replace("现场不具备停水降水条件", "现场条件待确认"))
            second = await turn("补充：现场条件已确认")
        self.assertEqual(search.await_count, 1)
        self.assertEqual(first[-1]["status"], "waiting_input")
        self.assertEqual(first[-1]["task_id"], second[-1]["task_id"])
        self.assertEqual(second[-1]["status"], "completed")
        self.assertIn("site", second[-1]["citations"])
        self.assertNotIn("test-1", second[-1]["text"])
        self.assertIn("已根据补充条件完成选型", second[-1]["text"])
        self.assertNotRegex(second[-1]["text"], r"（(?:表)?\d+\.\d+\.\d+[^）]*）")

    async def test_unverified_semantic_citation_is_dropped(self):
        from app.agent.workflow.research import assess, Findings

        rows = [{"evidence_id": "one", "clause_no": "1", "quote": "原文片段"}]
        fake = Findings(
            supported=[{"dimension": "依据", "quote": "捏造原文", "evidence_id": "one"}]
        )
        with patch("app.agent.workflow.research.structured", return_value=fake):
            cells, _ = await assess(
                {"topic": "问题", "dimensions": ["依据"]}, rows, "问题"
            )
        self.assertEqual(cells, {})

    async def test_comparison_chart_created_by_mcp(self):
        import os
        from tempfile import TemporaryDirectory
        from pipe_assessment_mcp import server, storage
        from app.agent.workflow.method_comparison import visualize
        from app.integrations.mcp_client import invoke

        async def local_tool(name, args):
            self.assertEqual(name, "plot_comparison")
            return server.plot_comparison(**args)

        async def invoke_local(n, a):
            return await invoke(n, a, local_tool)

        record = {"quote": "CCTV <测试>", "clause_no": "测试条款"}
        state = {
            "original_query": "生成对比图",
            "tasks": [{"topic": "CCTV", "id": "a", "dimensions": ["现场"]}],
            "rows": [{"id": "a", "cells": {"现场": record}}],
        }
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_DATA_DIR": tmp}),
            patch(
                "app.agent.workflow.method_comparison.invoke", side_effect=invoke_local
            ),
        ):
            with patch("app.agent.workflow.method_comparison.emit") as send:
                await visualize(state)
            chart = send.call_args.args[1]
            self.assertEqual(chart["chart_type"], "table")
            self.assertIn("CCTV <测试>", chart["entries"][0]["text"])
            artifacts = list((storage.data_root() / "artifacts").glob("*.svg"))
            self.assertEqual(artifacts, [])

    async def test_five_methods_four_dimensions_are_grounded_before_publish(self):
        from app.agent.workflow.inspection_comparison import CLAUSES
        from app.agent.workflow.research import DIMENSIONS, METHODS

        def evidence(query, limit):
            return [dict(evidence_id=c, clause_no=c, quote=f"{c} 测试条款正文")
                    for c in CLAUSES if c in query.split()]

        with (
            patch("app.agent.workflow.research.search_approved_lexical", side_effect=evidence),
            patch("app.settings.CHAT_READY", False),
        ):
            events = [
                e async for e in compile_graph().astream(
                    {"query": TASK_CASES[3][0]}, stream_mode="custom"
                )
            ]
        final = events[-1]
        self.assertEqual(final["status"], "completed")
        self.assertEqual(set(final["citations"]), set(CLAUSES))
        table = next(block for block in final["blocks"] if block["type"] == "table")
        self.assertEqual(table["columns"], ["检测方式", *DIMENSIONS])
        self.assertEqual([row[0] for row in table["rows"]], list(METHODS))
        self.assertTrue(all("待核对" not in row for row in table["rows"]))
        self.assertIn("胶圈脱落", table["rows"][-1][2])
        self.assertIn("量测缺陷", table["rows"][-2][2])
        self.assertIn("按检测目标选择", final["text"])

    async def test_selection_graph_renders_condition_and_cited_choice(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.agent.workflow.method_comparison import visualize
        from pipe_assessment_mcp.server import plot_comparison

        async def render(name, args):
            self.assertEqual(args["layout"], "selection")
            return plot_comparison(**args)

        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"MCP_DATA_DIR": tmp}),
            patch("app.agent.workflow.method_comparison.invoke", side_effect=render),
            patch("app.agent.workflow.method_comparison.emit") as send,
        ):
            await visualize(
                {
                    "original_query": "画选型图",
                    "rows": [],
                    "tasks": [],
                    "selection": [
                        dict(
                            topic="条件 A",
                            dimension="推荐方案",
                            text="方案 B（测试条款）",
                        )
                    ],
                }
            )
            chart = send.call_args.args[1]
            self.assertEqual(chart["chart_type"], "selection")
            self.assertEqual(chart["entries"][0]["topic"], "条件 A")
            self.assertEqual(chart["entries"][0]["text"], "方案 B（测试条款）")


class ExcerptTests(unittest.IsolatedAsyncioTestCase):
    async def test_survey_cycles_use_one_table_and_one_list(self):
        quote = (
            "3.0.4 以结构性状况为目的的普查周期宜为 5a～10a，"
            "以功能性状况为目的的普查周期宜为 1a～2a。"
            "当遇到下列情况之一时，普查周期可相应缩短："
            "1 流砂易发、湿陷性土等特殊地区的管道；2 管龄 30a 以上的管道；"
            "3 施工质量差的管道；4 重要管道；5 有特殊要求管道。"
        )
        items = [dict(evidence_id="cycle", clause_no="3.0.4", quote=quote)]
        with (
            patch("app.agent.workflow.research.search_approved_lexical", return_value=items),
            patch("app.settings.CHAT_READY", False),
        ):
            events = [
                event async for event in compile_graph().astream(
                    {"query": TASK_CASES[2][0]}, stream_mode="custom"
                )
            ]
        answer = events[-1]
        self.assertEqual(answer["status"], "completed")
        self.assertEqual(answer["citations"], ["cycle"])
        table = next(block for block in answer["blocks"] if block["type"] == "table")
        self.assertEqual(table["rows"], [["结构性状况", "5～10 年"], ["功能性状况", "1～2 年"]])
        self.assertEqual(answer["text"].count("管龄"), 1)
        self.assertIn("5. 有特殊要求管道", answer["text"])

    async def test_method_difference_is_explained_without_inline_cites(self):
        from unittest.mock import patch

        from app.agent.answers import TASK_CASES
        from app.agent.workflow import research
        import re
        from pathlib import Path

        document = (Path(__file__).resolve().parents[1] / "data" / "document.md").read_text()

        async def lexical(query):
            rows = []
            for clause in re.findall(r"\b\d+\.\d+\.\d+\b", query):
                match = re.search(
                    rf"(?ms)^{re.escape(clause)}\s+.*?(?=^\d+\.\d+\.\d+\s|^#|\Z)",
                    document,
                )
                if match:
                    rows.append(dict(evidence_id=clause, clause_no=clause, quote=match[0].strip()))
            return rows, "lexical_fallback"

        question = TASK_CASES[1][0]
        state = {
            "original_query": question,
            "query": question,
            "intent": "retrieve",
            "task_id": "t",
            "site_selection": False,
            "resume_data": {},
        }
        with (
            patch.object(research, "structured", return_value=None),
            patch.object(research, "search_evidence", lexical),
        ):
            planned = await research.plan_research(state)
            state.update(planned)
            state["rows"] = (await research.search(state))["rows"]
            gaps = research.coverage(state)["gaps"]
            if gaps:
                state["gaps"] = gaps
                state.update(await research.supplement(state))
            draft = (await research.summarize(state))["draft_answer"]
        from app.agent.utils.answer_blocks import answer_blocks

        blocks = answer_blocks(draft)
        self.assertEqual([block["type"] for block in blocks], ["table", "markdown"])
        self.assertEqual(blocks[0]["columns"], ["检测方式", "术语定义", "适用条件"])
        self.assertIn("### 关键差异", blocks[1]["text"])
        for method in ("CCTV", "QV", "声纳"):
            self.assertIn(f"- **{method}**", blocks[1]["text"])
        self.assertEqual([row[0] for row in blocks[0]["rows"]], ["CCTV", "QV", "声纳"])
        self.assertNotIn("### 适用条件差异", draft)
        self.assertEqual(draft.count("最终评判依据"), 1)
        self.assertIn("不应带水", draft)
        self.assertIn("20%", draft)
        self.assertIn("1/2", draft)
        self.assertIn("50m", draft)
        self.assertIn("300mm", draft)
        self.assertIn("初步评估", draft)
        self.assertIn("最终评判依据", draft)
        self.assertIn("闭路电视系统进行管道检测", draft)
        self.assertIn("水面以下", draft)
        self.assertIn("检查井内对管道进行检测", draft)
        self.assertNotRegex(draft, r"（\d")

    async def test_definition_question_ignores_renamed_model_plan(self):
        from app.agent.answers import TASK_CASES
        from app.agent.workflow.research import Plan, WorkItem, plan_research

        async def semantic(schema, instruction, payload):
            if schema is Plan:
                return Plan(
                    tasks=[
                        WorkItem(topic="CCTV检测官方术语定义", dimensions=["对象", "领域"]),
                    ],
                    site_selection=True,
                )
            return None

        question = TASK_CASES[1][0]
        with patch("app.agent.workflow.research.structured", side_effect=semantic):
            planned = await plan_research(
                {
                    "original_query": question,
                    "query": question,
                    "intent": "retrieve",
                    "task_id": "t",
                    "resume_data": {},
                }
            )
        self.assertEqual([t["topic"] for t in planned["tasks"]], ["CCTV", "QV", "声纳"])
        self.assertEqual(planned["tasks"][0]["dimensions"], ["术语定义", "适用条件"])
        self.assertFalse(planned["site_selection"])

    async def test_cell_text_sorts_table_and_clause_numbers(self):
        from app.agent.workflow.research import cell_text

        cell = {
            "evidence_id": "a",
            "clause_no": "表 9.0.2-1",
            "quote": "井盖埋没、盖框间隙。",
            "extra": [
                {"evidence_id": "b", "clause_no": "9.0.1", "quote": "检查井检查应在管道检测之前。"}
            ],
        }
        row = {"cells": {"核心检查项目": cell}, "status": "succeeded"}
        text = cell_text(row, "核心检查项目")
        self.assertIn("井盖埋没", text)
        self.assertIn("管道检测之前", text)

    async def test_uncovered_question_answers_with_one_refusal(self):
        from app.agent.answers import REFUSAL
        from app.agent.workflow.research import summarize

        tasks = [
            {"id": f"t-{i}", "topic": topic, "dimensions": ["依据"]}
            for i, topic in enumerate(("CJJ 181", "管道阴极保护", "要求"))
        ]
        rows = [
            {"id": f"t-{i}", "status": "succeeded", "verified": True, "cells": {}}
            for i in range(3)
        ]
        state = {
            "original_query": "CJJ 181 对管道阴极保护有什么要求？",
            "query": "CJJ 181 对管道阴极保护有什么要求？",
            "intent": "retrieve",
            "task_id": "t",
            "tasks": tasks,
            "rows": rows,
            "resume_data": {},
        }
        with patch("app.settings.CHAT_READY", False):
            result = await summarize(state)
        self.assertEqual(result["draft_answer"], REFUSAL)
        self.assertNotIn("###", result["draft_answer"])

    async def test_uncovered_section_is_dropped_from_partial_answer(self):
        from app.agent.answers import REFUSAL
        from app.agent.workflow.research import summarize

        tasks = [
            {"id": "t-1", "topic": "CCTV 检测要求", "dimensions": ["依据"]},
            {"id": "t-2", "topic": "井盖材质要求", "dimensions": ["依据"]},
        ]
        rows = [
            {
                "id": "t-1",
                "status": "succeeded",
                "verified": True,
                "cells": {
                    "依据": {
                        "evidence_id": "e1",
                        "clause_no": "4.1.1",
                        "quote": "电视检测不应带水作业，管道内水位不应大于管道直径的20%。",
                    }
                },
            },
            {"id": "t-2", "status": "succeeded", "verified": True, "cells": {}},
        ]
        state = {
            "original_query": "CCTV 检测要求，以及井盖材质要求",
            "query": "CCTV 检测要求，以及井盖材质要求",
            "intent": "retrieve",
            "task_id": "t",
            "tasks": tasks,
            "rows": rows,
            "resume_data": {},
        }
        with patch("app.settings.CHAT_READY", False):
            result = await summarize(state)
        text = result["draft_answer"]
        self.assertIn("不应带水作业", text)
        self.assertNotIn("井盖材质要求", text)
        self.assertNotIn(REFUSAL, text)

    async def test_manhole_items_are_written_out_instead_of_table_dump(self):
        from app.agent.workflow.research import summarize

        row = {
            "id": "t-1",
            "status": "succeeded",
            "verified": True,
            "cells": {
                "依据": {
                    "evidence_id": "e1",
                    "clause_no": "表 9.0.2-1",
                    "quote": (
                        ">表 9.0.2-1 检查井检查的基本项目\n\n"
                        "| |外部检查|内部检查|\n| --- |---|\n"
                        "| 检查项目|井盖埋没|链条或锁具|"
                    ),
                }
            },
        }
        state = {
            "original_query": "检查井的核心检查项目有哪些",
            "query": "检查井的核心检查项目有哪些",
            "intent": "retrieve",
            "task_id": "t",
            "tasks": [
                {
                    "id": "t-1",
                    "topic": "检查井的核心检查项目有哪些",
                    "dimensions": ["依据"],
                }
            ],
            "rows": [row],
            "resume_data": {},
        }
        with patch("app.settings.CHAT_READY", False):
            result = await summarize(state)
        text = result["draft_answer"]
        for fact in ("井盖埋没", "盖框间隙", "井壁渗漏"):
            self.assertIn(fact, text)
        self.assertNotIn("| ---", text)
        self.assertNotIn("依据：", text)

    def test_sonar_depth_is_an_applicability_excerpt(self):
        from app.agent.workflow.research import direct_excerpt

        row = {
            "clause_no": "5.1.1",
            "quote": "声纳检测时，管道内水深应大于 300mm。",
        }
        self.assertTrue(direct_excerpt("声纳", "适用条件", row))

    async def test_chapter_quote_fills_a_dimension_the_model_skipped(self):
        from app.agent.workflow.research import Findings, assess

        task = {"topic": "人工下井", "dimensions": ["检测效率与安全风险"]}
        row = {
            "evidence_id": "e1",
            "clause_no": "7.2.4",
            "quote": "在管道内连续工作时间不得超过1h。遇障碍不得强行通过。",
        }
        with patch(
            "app.agent.workflow.research.structured",
            return_value=Findings(supported=[]),
        ):
            cells, verified = await assess(task, [row], "四种维度对比")
        self.assertTrue(verified)
        self.assertIn("不得超过1h", cells["检测效率与安全风险"]["quote"])

    async def test_high_water_plan_delivers_conditional_steps_without_model(self):
        from app.agent.workflow.research import plan_research, search, summarize

        question = (
            "某 DN800 混凝土污水管，管内水位约 60%，积泥较厚，"
            "现场不具备停水降水条件。请规划检测方案和安全措施。"
        )
        state = dict(original_query=question, query=question, intent="compare", task_id="test")
        with patch("app.settings.CHAT_READY", False):
            state.update(await plan_research(state))
            clauses = state["tasks"][0]["dimensions"]
            items = [dict(evidence_id=c, clause_no=c, quote=f"{c} 测试已审核条款正文") for c in clauses]
            with patch("app.agent.workflow.research.search_approved_lexical", return_value=items):
                state.update(await search(state))
            result = await summarize(state)
        self.assertEqual(result["outcome"], "waiting_input")
        for fact in ("480 mm", "初选", "请确认", "设备", "检测顺序", "安全", "纵断面图"):
            self.assertIn(fact, result["draft_answer"])
        self.assertNotIn("不作推测性补充", result["draft_answer"])
        from app.agent.utils.answer_blocks import answer_blocks

        blocks = answer_blocks(result["draft_answer"])
        table = next(block for block in blocks if block["type"] == "table")
        self.assertEqual(table["columns"], ["方法", "本次判断", "主要原因"])
        self.assertEqual(table["rows"][0][:2], ["声纳", "有条件首选"])
        self.assertIn("1. **踏勘与检查井检查**", result["draft_answer"])
        self.assertIn("### 交付成果", result["draft_answer"])
        self.assertNotIn("规程出处", result["draft_answer"])
        self.assertIn("9.0.1", {item["clause_no"] for item in result["evidence"]})

    def test_site_plan_states_depth_and_method_limits(self):
        from app.agent.workflow.site_inspection import CLAUSES, high_water_site, inspection_plan

        site = high_water_site("某 DN800 混凝土污水管，管内水位约 60%，不具备停水降水条件。")
        evidence = {clause: {} for clause in CLAUSES}
        evidence["表5.3.7"] = {"quote": "| 500～1000 | 8 |"}
        text, _ = inspection_plan(site, evidence, [])
        for fact in (
            "480",
            "20%",
            "不宜大于管径的 1/2",
            "50%",
            "1200",
            "300",
            "检查井检查应在管道检测之前",
            "流速",
            "管段长度",
            "埋没",
            "中止",
            "8 μs",
            "CCTV",
        ):
            self.assertIn(fact, text)
