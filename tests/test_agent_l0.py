import unittest

from agentEval.run import grade_standard, grade_turn, load_cases


class GoldGradeTests(unittest.TestCase):
    def test_standard_answers_cover_their_grade(self):
        problems = [item for case in load_cases() for item in grade_standard(case)]
        self.assertEqual(problems, [])

    def test_empty_answer_misses_the_standard(self):
        case = load_cases()[0]
        result = grade_turn(case["grade"][0], "", has_chart=False)
        self.assertFalse(result["passed"])
        self.assertIn("加强城镇排水管道检测管理", result["missing"])

    def test_early_index_is_rejected(self):
        case = next(row for row in load_cases() if row["id"] == "SPEC-08")
        text = case["answer"] + "\nRI = 6.25"
        result = grade_turn(case["grade"][0], text, has_chart=False)
        self.assertIn("算出了具体指数", result["forbidden"])

    def test_only_delivered_answer_and_chart_score(self):
        from agentEval.run import score_events

        case = dict(id="one", title="曲线", query="说明", grade=[{"must": ["要点"], "chart": True}])
        events = [
            dict(type="evidence", quote="要点"),
            dict(type="answer", partial=True, text="要点"),
            dict(tool="plot_curve", status="succeeded"),
            dict(type="clarification_required", text="请补充参数"),
        ]
        row = score_events(case, [events])
        self.assertFalse(row["passed"])
        self.assertEqual(row["turns"][0]["answer"], "请补充参数")
        self.assertEqual(row["missing"], ["要点"])
        self.assertTrue(row["turns"][0]["chart_failure"])

    def test_failed_case_still_counts_in_coverage(self):
        from agentEval.run import _coverage

        cases = [dict(id="one", grade=[{"must": ["要点"], "chart": True}])]
        self.assertEqual(_coverage(cases, [dict(id="one", turns=[])]), (2, 0))

    def test_final_answer_includes_only_referenced_clause_numbers(self):
        from agentEval.run import score_events

        case = dict(id="one", title="检查井", query="检查项目", grade=[{"must": ["表 9.0.2-1"]}])
        events = [
            dict(type="evidence", evidence_id="well", clause_no="表9.0.2-1", quote="原文"),
            dict(type="evidence", evidence_id="other", clause_no="3.0.1", quote="其他"),
            dict(type="answer", text="检查井盖和井壁。", citations=["well"]),
        ]
        turn = score_events(case, [events])["turns"][0]
        self.assertTrue(turn["passed"])
        self.assertEqual(turn["references"], ["表9.0.2-1"])
