import unittest

from app.agent.workflow.side_facts import collect_side_facts

QUERY = "DN1200 混凝土管道，管龄 35 年。计算 RI。"
FIELDS = [{"name": name} for name in ("F", "K", "E", "T")]
AGE = (
    "3.0.4 以结构性状况为目的的普查周期宜为 5a～10a。"
    "当遇到下列情况之一时，普查周期可相应缩短：2 管龄 30a 以上的管道；"
)


def _row(clause, quote):
    return {
        "evidence_id": "e-" + clause,
        "clause_no": clause,
        "quote": quote,
        "page_pdf": 6,
        "citation_spans": [{"clause": clause, "quote": quote, "page": 6}],
    }


class SideFactTests(unittest.IsolatedAsyncioTestCase):
    async def test_age_is_cited_only_from_matching_passage(self):
        async def search(query):
            if "3.0.4" in query:
                return [_row("3.0.4", AGE), _row("3.0.1", "从事检测的单位应具备资质")], "succeeded"
            return [_row("4.1.1", "电视检测不应带水作业")], "succeeded"

        notes, evidence, traces = await collect_side_facts(QUERY, FIELDS, search)
        age = next(note for note in notes if note.startswith("管龄"))
        self.assertIn("不进入该式", age)
        self.assertIn("（3.0.4）", age)
        self.assertIn("管龄 30a 以上", age)
        self.assertNotIn("5 有特殊要求管道", age)
        self.assertFalse(any(note.startswith("管道材质") for note in notes))
        self.assertEqual([item["clause_no"] for item in evidence], ["3.0.4"])
        self.assertEqual([item["label"] for item in traces], ["管道材质", "管龄"])
        self.assertEqual([item["hit"] for item in traces], [False, True])

    async def test_failed_search_does_not_invent_a_clause(self):
        async def search(_query):
            raise RuntimeError("index down")

        notes, evidence, traces = await collect_side_facts(QUERY, FIELDS, search)
        self.assertTrue(all("（" not in note for note in notes))
        self.assertEqual(evidence, [])
        self.assertTrue(all(item["status"] == "failed" for item in traces))
