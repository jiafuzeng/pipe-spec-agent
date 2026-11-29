import os
import unittest
from decimal import Decimal
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pipe_assessment_mcp.domain import evaluate, missing_fields, suggest_ri_baseline, worksheet
from pipe_assessment_mcp.storage import load_results_by_digest, save_result


class CalculationTests(unittest.TestCase):
    def test_ri_sweep_baseline_follows_rule_bands_and_requested_k_values(self):
        rule = worksheet("RI")
        current = suggest_ri_baseline(rule, ["0", "3", "6", "10"])
        limited = suggest_ri_baseline(rule, ["0", "3"])
        self.assertNotEqual(current, limited)
        self.assertNotEqual(
            evaluate(rule, dict(limited["parameters"], K="0"))["grade"],
            evaluate(rule, dict(limited["parameters"], K="3"))["grade"],
        )

        rule["paired_defect_rules"]["diameters"] = [{"E": "6"}]
        rule["paired_defect_rules"]["soils"] = {"粉砂层": "10"}
        changed = suggest_ri_baseline(rule, ["0", "3", "6", "10"])
        self.assertEqual(changed["parameters"]["E"], "6")
        self.assertEqual(changed["parameters"]["T"], "10")
        self.assertEqual(changed["basis"]["soil"], "粉砂层")
        self.assertEqual(changed["basis"]["diameter"], {"E": "6"})

    def test_cal03_grade_boundary(self):
        rule = dict(
            fields=[dict(name="X", minimum=0, maximum=10)],
            formula="I = 0.5 X",
            coefficients={"X": "0.5"},
            bands=[
                {"upper": "1", "grade": "A", "advice": "a"},
                {"upper": None, "grade": "B", "advice": "b"},
            ],
            evidence=["fixture"],
        )
        out = evaluate(rule, {"X": 2})
        self.assertEqual(Decimal(out["value"]), Decimal(1))
        self.assertEqual(out["grade"], "A")
        self.assertEqual(evaluate(rule, {"X": "2.01"})["grade"], "B")
        for x in ["NaN", "Infinity", 11, True]:
            with self.assertRaises(ValueError):
                evaluate(rule, {"X": x})

    def test_ag02_schema_drives_clarification(self):
        fields = [
            dict(name="K", description="用途", evidence_refs=["fixture"]),
            dict(name="T"),
        ]
        self.assertEqual(missing_fields(fields, {"T": 0}), fields[:1])

    def test_cal08_no_published_rules_without_fixture(self):
        import os
        from pipe_assessment_mcp.domain import rulebook

        os.environ.pop("RULE_FIXTURE", None)
        for kind in ("RI", "MI", "defect_score"):
            self.assertIsNone(rulebook(kind))

    def test_fixture_ri_loads_only_with_flag(self):
        import os
        from pipe_assessment_mcp.domain import rulebook

        os.environ.pop("RULE_FIXTURE", None)
        self.assertIsNone(rulebook("RI"))
        os.environ["RULE_FIXTURE"] = "1"
        try:
            rule = rulebook("RI")
            self.assertIsNotNone(rule)
            self.assertTrue(rule.get("fixture_only"))
            self.assertEqual(rule["version"], "CJJ181-2012-fixture-ri-7.1")
        finally:
            os.environ.pop("RULE_FIXTURE", None)

    def test_same_numbers_refresh_stored_explanation(self):
        body = dict(
            calculation_type="RI",
            rule_version="v",
            value="4.75",
            grade="Ⅲ",
            formula="RI = F",
            parameters={"F": "5.5", "K": "6", "E": "6", "T": "0"},
            intermediate_steps=[{"S": "5.5", "group": "n2"}],
        )
        revised = dict(body, intermediate_steps=[{"S": "5.5", "group": "n2", "alpha": "1.1"}])
        changed = dict(body, value="6.25")
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"MCP_DATA_DIR": tmp}):
            self.assertIsNone(save_result("same", "old", body))
            self.assertIsNone(save_result("same", "new", revised))
            stored = load_results_by_digest(["new"])
            self.assertEqual(stored[0]["intermediate_steps"][0]["alpha"], "1.1")
            self.assertIsNone(load_results_by_digest(["old"]))
            self.assertEqual(save_result("same", "other", changed), "IDEMPOTENCY_CONFLICT")

    def test_pair_substitution_grade_and_sweep_threshold(self):
        from pipe_assessment_mcp.server import calculate_index, plot_curve

        defects = [{"defect": "错口", "grade": 3, "score": "5"}] * 2
        common = {"defects": defects, "gap_m": "1.2", "D": "1200", "K": "6"}
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"MCP_DATA_DIR": tmp}):
            os.environ.pop("RULE_FIXTURE", None)
            baseline = calculate_index(
                "RI", "CJJ181-2012-draft1", common | {"soil": "粉砂层"}, "base"
            )
            low = calculate_index(
                "RI", "CJJ181-2012-draft1", common | {"T": "0"}, "low"
            )
            high = calculate_index(
                "RI", "CJJ181-2012-draft1", common | {"T": "10"}, "high"
            )
            refused = calculate_index(
                "RI", "CJJ181-2012-draft1", common | {"soil": "流砂"}, "sand"
            )
            chart = plot_curve(
                [low["result_id"], high["result_id"]],
                x_axis="T",
                y_axis="RI",
                rule_version="CJJ181-2012-draft1",
            )
        self.assertEqual(baseline["value"], "6.25")
        self.assertIn("0.7×5.5", baseline["substitution"])
        formulas = "\n".join(line["text"] for line in baseline["intermediate_steps"][2]["formula_lines"])
        self.assertIn("(1/n)(ΣP_i1 + αΣP_i2)", formulas)
        self.assertIn("Smax = max{P_i} = 5", formulas)
        self.assertIn("F = S = 5.5", formulas)
        self.assertIn("3.85", baseline["substitution"])
        self.assertTrue(baseline["substitution"].endswith("= 6.25"))
        graded = [
            step for step in baseline["intermediate_steps"] if "structural_grade" in step
        ]
        self.assertEqual(graded[0]["structural_grade"], "Ⅲ")
        self.assertEqual(graded[0]["evidence"], "表8.3.3-1")
        self.assertEqual(baseline["index_lower"], "4")
        self.assertEqual(baseline["index_upper"], "7")
        self.assertEqual(baseline["intermediate_steps"][2]["n1"], "0")
        self.assertEqual(baseline["intermediate_steps"][2]["n2"], "2")
        self.assertEqual(refused["error"], "AMBIGUOUS_MAPPING")
        self.assertEqual(chart["reading"]["expression"], "RI = 4.75 + 0.15×T")
        self.assertEqual(chart["reading"]["cross_above"]["above"], "15")
        self.assertEqual(chart["reading"]["cross_below"]["at_or_below"], "-5")
        self.assertEqual(chart["reading"]["cross_below"]["grade"], "Ⅱ")
        self.assertEqual(chart["reading"]["table_min"], "0")
        self.assertEqual([item["value"] for item in chart["guides"]], ["4", "7"])
