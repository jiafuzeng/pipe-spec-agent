import json
import os
import subprocess
import sys
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentEval.run import grade_standard, load_cases, main
from app.server.routes import evaluations

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "agentEval" / "gold_answers.json"


def _ri(f, k, e, t):
    q = Decimal
    return q("0.7") * q(f) + q("0.1") * q(k) + q("0.05") * q(e) + q("0.15") * q(t)


def _cells(line):
    return [part.strip() for part in line.strip().strip("|").split("|")]


class GoldAnswerTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(GOLD.read_text(encoding="utf-8"))
        self.cases = {row["id"]: row for row in self.data["cases"]}

    def test_covers_the_nine_task_questions(self):
        self.assertEqual(list(self.cases), [f"SPEC-{i:02d}" for i in range(1, 10)])
        self.assertIn("既有城镇排水管道", self.cases["SPEC-01"]["answer"])
        self.assertIn("5～10", self.cases["SPEC-03"]["answer"])
        self.assertIn("1～2", self.cases["SPEC-03"]["answer"])
        for item in ("流砂易发", "管龄 30", "施工质量差", "重要管道", "有特殊要求"):
            self.assertIn(item, self.cases["SPEC-03"]["answer"])
        self.assertIn("不应作为结构性缺陷的最终评判依据", self.cases["SPEC-05"]["answer"])
        self.assertIn("管道检测之前", self.cases["SPEC-05"]["answer"])
        self.assertIn("井壁渗漏", self.cases["SPEC-05"]["answer"])
        self.assertNotIn("雨水算", self.cases["SPEC-05"]["answer"])

    def test_tables_keep_a_stable_column_count(self):
        for row in self.data["cases"]:
            lines = row["answer"].splitlines()
            for index, line in enumerate(lines[:-1]):
                rule = lines[index + 1]
                if not (line.startswith("|") and rule.startswith("|") and set(rule.replace("|", "").strip()) <= {"-", ":", " "}):
                    continue
                width = len(_cells(line))
                self.assertGreaterEqual(width, 2, row["id"])
                cursor = index + 2
                while cursor < len(lines) and lines[cursor].startswith("|"):
                    self.assertEqual(len(_cells(lines[cursor])), width, row["id"])
                    cursor += 1

    def test_repair_index_matches_the_formula(self):
        seventh = self.cases["SPEC-07"]["answer"]
        for k, value in ((0, "3.65"), (3, "3.95"), (6, "4.25"), (10, "4.65")):
            self.assertEqual(_ri(5, k, 3, 0), Decimal(value))
            self.assertIn(value, seventh)
        self.assertIn("演示固定", seventh)

        ninth = self.cases["SPEC-09"]["answer"]
        self.assertEqual(_ri("5.5", 6, 6, 10), Decimal("6.25"))
        for t, value in ((0, "4.75"), (6, "5.65"), (8, "5.95"), (10, "6.25")):
            self.assertEqual(_ri("5.5", 6, 6, t), Decimal(value))
            self.assertIn(value, ninth)
        self.assertIn("粉砂层", ninth)
        self.assertIn("表 8.3.4-3 没有“流砂”", ninth)
        self.assertIn("1.1", ninth)

    def test_missing_parameters_do_not_invent_an_index(self):
        eighth = self.cases["SPEC-08"]["answer"]
        self.assertIn("不调用计算工具", eighth)
        self.assertIn("缺陷记录", eighth)
        self.assertNotIn("RI = 6", eighth)

    def test_grade_rules_are_covered_by_the_standard_text(self):
        problems = [item for case in load_cases() for item in grade_standard(case)]
        self.assertEqual(problems, [])

    def test_standards_endpoint_serves_the_file(self):
        app = FastAPI()
        app.include_router(evaluations.router)
        with TestClient(app) as client:
            response = client.get("/api/v1/evaluations/agent/standards")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [row["id"] for row in response.json()["cases"]],
            [f"SPEC-{i:02d}" for i in range(1, 10)],
        )

    def test_unpublished_index_still_evaluates_each_case(self):
        def ask(client, case, on_turn):
            return {"id": case["id"], "passed": False, "turns": []}

        with TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.json"
            with (
                patch.dict(os.environ, KNOWLEDGE_DIR=tmp),
                patch("agentEval.run.REPORT", report),
                patch("agentEval.run.PROGRESS", Path(tmp) / "progress.json"),
                patch("agentEval.run._ask", side_effect=ask) as asked,
            ):
                self.assertEqual(main([]), 0)
            data = json.loads(report.read_text())
            self.assertEqual(asked.call_count, 9)
            self.assertIn("没有已发布", data["knowledge_warning"])

    def test_agent_eval_package_entrypoint(self):
        result = subprocess.run(
            [sys.executable, "-m", "agentEval", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--output", result.stdout)

    def test_web_worker_records_invalid_standard_without_exiting(self):
        from agentEval.worker import run
        from agentEval.run import read_progress

        with (
            TemporaryDirectory() as tmp,
            patch("agentEval.run.PROGRESS", Path(tmp) / "progress.json"),
            patch("agentEval.run.grade_standard", return_value=["SPEC-01 缺少评分要点"]),
        ):
            run()
            progress = read_progress()
        self.assertEqual(progress["status"], "failed")
        self.assertIn("SPEC-01 缺少评分要点", progress["error"])

    def test_progress_shows_the_question_being_graded(self):
        started = threading.Event()
        release = threading.Event()

        def fake_run(*args, **kwargs):
            started.set()
            release.wait(3)
            return subprocess.CompletedProcess(args[0], 0)

        try:
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "progress.json"
                with (
                    patch("agentEval.run.PROGRESS", path),
                    patch("app.server.routes.evaluations.subprocess.run", side_effect=fake_run),
                ):
                    app = FastAPI()
                    app.include_router(evaluations.router)
                    with TestClient(app) as client:
                        idle = client.get("/api/v1/evaluations/agent/progress")
                        self.assertEqual(idle.json()["status"], "idle")
                        self.assertFalse(idle.json()["active"])
                        response = client.post("/api/v1/evaluations/agent/runs")
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["status"], "running")
                        self.assertEqual(response.json()["phase"], "正在启动评测")
                        self.assertEqual(response.json()["total"], 9)
                        self.assertTrue(response.json()["active"])
                        self.assertTrue(started.wait(2))
                        again = client.post("/api/v1/evaluations/agent/runs")
                        self.assertEqual(again.json()["phase"], "正在启动评测")
                    release.set()
                    thread = evaluations._runner["thread"]
                    if thread is not None:
                        thread.join(3)
        finally:
            release.set()
            thread = evaluations._runner["thread"]
            if thread is not None:
                thread.join(3)
                evaluations._runner["thread"] = None

    def test_failed_run_is_reported_as_progress(self):
        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 1, stderr=b"boom")

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "progress.json"
            with (
                patch("agentEval.run.PROGRESS", path),
                patch("app.server.routes.evaluations.subprocess.run", side_effect=fake_run),
            ):
                app = FastAPI()
                app.include_router(evaluations.router)
                with TestClient(app) as client:
                    client.post("/api/v1/evaluations/agent/runs")
                    thread = evaluations._runner["thread"]
                    self.assertIsNotNone(thread)
                    thread.join(3)
                    body = client.get("/api/v1/evaluations/agent/progress").json()
        self.assertEqual(body["status"], "failed")
        self.assertIn("boom", body["error"])
        self.assertFalse(body["active"])
        evaluations._runner["thread"] = None
