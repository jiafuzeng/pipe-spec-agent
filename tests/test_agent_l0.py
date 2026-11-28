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
