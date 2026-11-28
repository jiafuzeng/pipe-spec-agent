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


def turn_text(events: list[dict]) -> str:
    parts = []
    for event in events:
        kind = event.get("type")
        if kind in {"answer", "clarification_required"} and event.get("text"):
            parts.append(event["text"])
        elif kind == "evidence":
            parts.append(event.get("quote") or "")
            parts.append(event.get("clause_no") or "")
    return "\n".join(parts)


def saw_chart(events: list[dict]) -> bool:
    return any(
        event.get("type") == "chart"
        or (event.get("tool") == "plot_curve" and event.get("status") == "succeeded")
        for event in events
    )


def messages_for(case: dict) -> list[str]:
    grade = case.get("grade") or [{}]
    messages = [case["query"]]
    for spec in grade[1:]:
        messages.append(spec.get("message") or case["continuation"]["query"])
    return messages


def score_events(case: dict, turns: list[list[dict]]) -> dict:
    grade = case.get("grade") or []
    observed = []
    for index, events in enumerate(turns):
        spec = grade[index] if index < len(grade) else {}
        result = grade_turn(spec, turn_text(events), has_chart=saw_chart(events))
        finals = [
            event
            for event in events
            if event.get("type") == "answer" and event.get("text") and not event.get("partial")
        ]
        if not finals:
            finals = [event for event in events if event.get("type") == "answer" and event.get("text")]
        charts = [event for event in events if event.get("type") == "chart"]
        observed.append(
            {
                "index": index,
                "message": messages_for(case)[index] if index < len(messages_for(case)) else "",
                "answer": "\n".join(event["text"] for event in finals),
                "charts": charts,
                "missing": result["missing"],
                "forbidden": result["forbidden"],
                "chart_failure": result["chart_failure"],
                "passed": result["passed"],
            }
        )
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
    session = client.post("/api/v1/sessions").json()["session_id"]
    captured = []
    for index, message in enumerate(messages_for(case), 1):
        if on_turn:
            on_turn(f"第 {index} 轮")
        response = client.post(
            f"/api/v1/sessions/{session}/turns",
            json={"message": message, "subject_id": case["id"]},
        )
        captured.append(
            parse_sse(response.text)
            if response.status_code == 200
            else [{"type": "answer", "text": response.text}]
        )
    return score_events(case, captured)


def _coverage(cases: list[dict], results: list[dict]) -> tuple[int, int]:
    checks = hits = 0
    by_id = {row["id"]: row for row in results}
    for case in cases:
        row = by_id[case["id"]]
        for turn, spec in zip(row["turns"], case.get("grade") or []):
            groups = spec.get("must") or []
            checks += len(groups) + (1 if "chart" in spec else 0)
            hits += len(groups) - len(turn["missing"])
            if "chart" in spec and not turn["chart_failure"]:
                hits += 1
    return checks, hits


def run_suite() -> dict:
    from fastapi.testclient import TestClient

    from app.server.application import create_app

    cases = load_cases()
    results = []
    finished: list[dict] = []

    def publish(status: str, index: int, case: dict | None, phase: str) -> None:
        write_progress(
            {
                "status": status,
                "index": index,
                "total": len(cases),
                "id": case["id"] if case else "",
                "title": (case or {}).get("title") or "",
                "phase": phase,
                "finished": list(finished),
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
                    finished.append(
                        {
                            "id": row["id"],
                            "title": row.get("title") or "",
                            "passed": bool(row["passed"]),
                        }
                    )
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
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    publish("done", len(cases), None, "评测完成")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按九题标准答案评测 Agent")
    parser.add_argument("--output", default=str(REPORT))
    args = parser.parse_args(argv)
    problems = [item for case in load_cases() for item in grade_standard(case)]
    if problems:
        print("标准答案没有覆盖自己的评分要点：")
        print("\n".join(problems))
        return 1
    report = run_suite()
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
