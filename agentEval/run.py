"""用任务书九题标准答案评测 Web 上的同一个 Agent。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

GOLD = Path(__file__).resolve().parent / "gold_answers.json"
REPORT = Path(__file__).resolve().parent / "last_report.json"
PROGRESS = Path(__file__).resolve().parent / "progress.json"


def parse_sse(text: str) -> list[dict]:
    events = []
    kind = None
    data_lines = []
    for line in text.splitlines():
        if line.startswith("event:"):
            kind = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
        elif line == "" and data_lines:
            events.append(_payload(kind, data_lines))
            kind = None
            data_lines = []
    if data_lines:
        events.append(_payload(kind, data_lines))
    return events


def _payload(kind, data_lines):
    raw = "\n".join(data_lines)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {"raw": raw}
    if isinstance(payload, dict) and kind and "type" not in payload:
        payload["type"] = kind
    return payload


def load_cases() -> list[dict]:
    return json.loads(GOLD.read_text(encoding="utf-8"))["cases"]


def write_progress(payload: dict) -> None:
    tmp = PROGRESS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(PROGRESS)


def read_progress() -> dict:
    empty = {
        "status": "idle",
        "index": 0,
        "total": 0,
        "id": "",
        "title": "",
        "phase": "",
        "finished": [],
    }
    if not PROGRESS.is_file():
        return empty
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    return data if isinstance(data, dict) else empty


def normalize(text: str) -> str:
    text = re.sub(r"\s+", "", text or "")
    text = re.sub(r"(?<=\d)[aA](?!\w)", "", text)
    text = re.sub(r"[～~－—–−-]", "~", text)
    return text.replace("年", "").casefold()


def contains(text: str, fact: str) -> bool:
    return normalize(fact) in normalize(text)


def answer_sections(case: dict) -> list[str]:
    text = case.get("answer") or ""
    if len(case.get("grade") or []) < 2:
        return [text]
    head, _, tail = text.partition("### 续轮")
    return [head, tail or text]


def grade_turn(spec: dict, text: str, *, has_chart: bool) -> dict:
    missing = []
    for item in spec.get("must") or []:
        options = item if isinstance(item, list) else [item]
        if not any(contains(text, option) for option in options):
            missing.append(" / ".join(options))
    forbidden = [fact for fact in spec.get("forbid") or [] if contains(text, fact)]
    pattern = spec.get("forbid_pattern")
    if pattern and re.search(pattern, text or ""):
        forbidden.append("算出了具体指数")
    chart = spec.get("chart")
    chart_failure = ""
    if chart is True and not has_chart:
        chart_failure = "没有输出曲线"
    elif chart is False and has_chart:
        chart_failure = "在参数确认前输出了曲线"
    return {
        "missing": missing,
        "forbidden": forbidden,
        "chart_failure": chart_failure,
        "passed": not missing and not forbidden and not chart_failure,
    }


def grade_standard(case: dict) -> list[str]:
    """标准答案自身必须覆盖它的评分要点。"""
    problems = []
    for index, (spec, text) in enumerate(zip(case.get("grade") or [], answer_sections(case))):
        result = grade_turn(spec, text, has_chart=bool(spec.get("chart")))
        if not result["passed"]:
            problems.append(f"{case['id']} 第{index + 1}轮 {result}")
    return problems


def messages_for(case: dict) -> list[str]:
    grade = case.get("grade") or [{}]
    messages = [case["query"]]
    for spec in grade[1:]:
        messages.append(spec.get("message") or case["continuation"]["query"])
    return messages


def score_events(case: dict, turns: list[list[dict]]) -> dict:
    grade = case["grade"]
    messages = messages_for(case)
    observed = []
    for index, (spec, events) in enumerate(zip(grade, turns, strict=True)):
        final = [event for event in events if event.get("type") == "answer"
                 and event.get("text") and not event.get("partial")]
        cited = {key for event in final for key in event.get("citations", [])}
        references = list(dict.fromkeys(
            event["clause_no"] for event in events if event.get("type") == "evidence"
            and event.get("evidence_id") in cited and event.get("clause_no")
        ))
        answers = [event["text"] for event in final]
        if not answers:
            answers = [event["text"] for event in events
                       if event.get("type") == "clarification_required" and event.get("text")]
        if not answers:
            raise ValueError(f"第 {index + 1} 轮没有返回最终回答或追问")
        answer = "\n".join(answers)
        charts = [event for event in events if event.get("type") == "chart"]
        observed.append({
            "index": index,
            "message": messages[index],
            "answer": answer,
            "charts": charts,
            "references": references,
            **grade_turn(spec, "\n".join([answer, *references]), has_chart=bool(charts)),
        })
    missing = [item for turn in observed for item in turn["missing"]]
    return {
        "id": case["id"],
        "title": case["title"],
        "origin": case.get("origin"),
        "passed": bool(observed) and all(turn["passed"] for turn in observed),
        "missing": missing,
        "turns": observed,
    }


def _ask(client, case: dict, on_turn=None) -> dict:
    session = client.post("/api/v1/sessions").raise_for_status().json()["session_id"]
    captured = []
    for index, message in enumerate(messages_for(case), 1):
        if on_turn:
            on_turn(f"第 {index} 轮")
        response = client.post(
            f"/api/v1/sessions/{session}/turns",
            json={"message": message, "subject_id": case["id"]},
        )
        response.raise_for_status()
        captured.append(parse_sse(response.text))
    return score_events(case, captured)


def _coverage(cases: list[dict], results: list[dict]) -> tuple[int, int]:
    checks = hits = 0
    for case, row in zip(cases, results, strict=True):
        for index, spec in enumerate(case["grade"]):
            count = len(spec.get("must", [])) + int("chart" in spec)
            checks += count
            if index < len(row["turns"]):
                turn = row["turns"][index]
                hits += count - len(turn["missing"]) - bool(turn["chart_failure"])
    return checks, hits


def mark_failed(message: str) -> None:
    current = read_progress()
    current["status"] = "failed"
    current["phase"] = "评测没有完成"
    current["error"] = message
    current.pop("active", None)
    write_progress(current)


class InvalidStandard(ValueError):
    """标准答案与评分规则不一致。"""


def run_suite() -> dict:
    from fastapi.testclient import TestClient

    from app.server.application import create_app

    cases = load_cases()
    problems = [item for case in cases for item in grade_standard(case)]
    if problems:
        raise InvalidStandard("标准答案没有覆盖自己的评分要点：\n" + "\n".join(problems))
    warning = knowledge_readiness_error()
    if warning:
        print(warning, file=sys.stderr)
    results = []

    def publish(status: str, index: int, case: dict | None, phase: str) -> None:
        write_progress(
            {
                "status": status,
                "index": index,
                "total": len(cases),
                "id": case["id"] if case else "",
                "title": (case or {}).get("title") or "",
                "phase": phase,
                "finished": results,
            }
        )

    publish("running", 0, None, "正在准备评测")
    with TemporaryDirectory() as tmp:
        previous = os.environ.get("LANGGRAPH_DB")
        os.environ["LANGGRAPH_DB"] = str(Path(tmp) / "lg.sqlite")
        try:
            with TestClient(create_app()) as client:
                for index, case in enumerate(cases, 1):
                    def on_turn(phase: str, current: dict = case, position: int = index) -> None:
                        publish("running", position, current, phase)

                    try:
                        row = _ask(client, case, on_turn)
                    except Exception as exc:
                        row = {
                            "id": case["id"],
                            "title": case.get("title"),
                            "origin": case.get("origin"),
                            "passed": False,
                            "missing": [f"评测失败：{exc}"],
                            "turns": [],
                        }
                    results.append(row)
                    publish("running", index, case, "已完成")
        finally:
            if previous is None:
                os.environ.pop("LANGGRAPH_DB", None)
            else:
                os.environ["LANGGRAPH_DB"] = previous
    checks, hits = _coverage(cases, results)
    report = {
        "dataset": "gold_answers",
        "agent_entry": "main:app / app.agent.workflow",
        "summary": {
            "total": len(results),
            "passed": sum(1 for row in results if row["passed"]),
            "coverage": (hits / checks) if checks else 0,
        },
        "results": results,
    }
    if warning:
        report["knowledge_warning"] = warning
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    publish("done", len(cases), None, "评测完成")
    return report


def knowledge_readiness_error() -> str | None:
    from app import settings
    from app.knowledge.registry import Registry, knowledge_root
    from app.knowledge.source import DOCUMENT_MD_SHA, PDF_SHA

    jobs = Registry(knowledge_root()).jobs()
    active = [row for row in jobs if row["state"] == "active_approved"]
    if not active:
        pending = [row for row in jobs if row["state"] == "built_pending_review"]
        if pending and all(
            row["source"] not in {PDF_SHA, DOCUMENT_MD_SHA} for row in pending
        ):
            return "待审核索引的来源与指定规程不一致。请使用 docs 目录中的 CJJ 181-2012 原始 PDF 或内置 document.md 构建索引，审核发布后重跑 Agent 评测。"
        return "知识库没有已发布的规程索引。请审核并发布索引后重跑 Agent 评测。"
    for row in active:
        config = json.loads(row["config"])
        if (
            config.get("embedding_profile_id") != settings.EMBEDDING_PROFILE
            or config.get("embedding_model_version") != settings.EMBEDDING_MODEL_VERSION
        ):
            return "已发布索引与当前 embedding 配置不一致。请重建并审核发布 text-embedding-3-small 索引后重跑 Agent 评测。"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按九题标准答案评测 Agent")
    parser.add_argument("--output", default=str(REPORT))
    args = parser.parse_args(argv)
    try:
        report = run_suite()
    except InvalidStandard as exc:
        print(exc, file=sys.stderr)
        return 1
    if Path(args.output).resolve() != REPORT.resolve():
        Path(args.output).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    summary = report["summary"]
    print(
        f"覆盖 {summary['passed']}/{summary['total']} · 要点 {summary['coverage']:.3f} → {args.output}"
    )
    for row in report["results"]:
        print(("OK " if row["passed"] else "FAIL ") + row["id"])
        for item in row.get("missing") or []:
            print(f"    - 未覆盖 {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
