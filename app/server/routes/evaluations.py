import json
import threading
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter()
_report_lock = threading.Lock()
_agent_lock = threading.Lock()
_rag_lock = threading.Lock()
_runner: dict[str, threading.Thread | None] = {"thread": None}
_rag_runner: dict[str, threading.Thread | None] = {"thread": None}


def _scores(mode: str) -> Path:
    return Path(__file__).resolve().parents[3] / "ragEval" / f"{mode}_scores.json"


def _rag_progress_path() -> Path:
    return Path(__file__).resolve().parents[3] / "ragEval" / "progress.json"


def _read_rag_progress() -> dict:
    empty = {
        "status": "idle",
        "index": 0,
        "total": 0,
        "id": "",
        "title": "",
        "phase": "",
        "finished": [],
    }
    path = _rag_progress_path()
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    return data if isinstance(data, dict) else empty


def _write_rag_progress(payload: dict) -> None:
    path = _rag_progress_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _rag_runner_alive() -> bool:
    thread = _rag_runner["thread"]
    return bool(thread and thread.is_alive())


def _mark_rag_failed(message: str) -> None:
    current = _read_rag_progress()
    current["status"] = "failed"
    current["phase"] = "评测没有完成"
    current["error"] = message
    _write_rag_progress(current)


def _execute_rag_eval() -> None:
    from ragEval.retrieval import EvalError, build_report, write_report

    finished: list[dict] = []

    def note(kind, index, total, case, result):
        if kind == "done" and result is not None:
            finished.append(result)
        _write_rag_progress(
            {
                "status": "running",
                "index": index,
                "total": total,
                "id": case["id"] if case else "",
                "title": (case or {}).get("query") or "",
                "phase": "正在检索" if kind == "start" else "已完成",
                "finished": list(finished),
            }
        )

    try:
        report = build_report("hybrid", automatic=True, progress=note)
    except EvalError as exc:
        _mark_rag_failed(str(exc))
        return
    except Exception as exc:
        _mark_rag_failed(f"评测失败：{exc}")
        return
    write_report(report, _scores("hybrid"))
    current = _read_rag_progress()
    current["status"] = "done"
    current["phase"] = "评测完成"
    current["id"] = ""
    current["title"] = ""
    _write_rag_progress(current)


def _rag_progress_payload() -> dict:
    data = _read_rag_progress()
    data["active"] = _rag_runner_alive()
    return data


def start_rag_eval() -> dict:
    with _rag_lock:
        if _rag_runner_alive():
            return _rag_progress_payload()
        _write_rag_progress(
            {
                "status": "running",
                "index": 0,
                "total": 0,
                "id": "",
                "title": "",
                "phase": "正在启动评测",
                "finished": [],
            }
        )
        thread = threading.Thread(target=_execute_rag_eval, daemon=True)
        _rag_runner["thread"] = thread
        thread.start()
        return _rag_progress_payload()


def _ensure_report(mode: str, refresh: bool):
    path = _scores(mode)
    if path.is_file() and not refresh:
        return path
    with _report_lock:
        if path.is_file() and not refresh:
            return path
        from ragEval.retrieval import EvalError, build_report, write_report

        try:
            write_report(build_report(mode, automatic=True), path)
        except EvalError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(503, f"评测失败：{exc}") from exc
    return path


@router.post("/api/v1/evaluations/rag/runs")
def rag_eval_run():
    return start_rag_eval()


@router.get("/api/v1/evaluations/rag/progress")
def rag_eval_progress():
    return _rag_progress_payload()


@router.get("/api/v1/knowledge/rag-eval")
@router.get("/api/v1/evaluations/rag")
def rag_eval(mode: str = "hybrid", refresh: bool = False):
    if mode != "hybrid":
        raise HTTPException(422, "只支持多路召回")
    return FileResponse(
        _ensure_report(mode, refresh),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


def _agent_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "agentEval"


def _agent_report_path() -> Path:
    return _agent_dir() / "last_report.json"


def _agent_standards_path() -> Path:
    return _agent_dir() / "gold_answers.json"


def _runner_alive() -> bool:
    thread = _runner["thread"]
    return bool(thread and thread.is_alive())


def _mark_failed(message: str) -> None:
    from agentEval.run import read_progress, write_progress

    current = read_progress()
    current["status"] = "failed"
    current["phase"] = "评测没有完成"
    current["error"] = message
    current.pop("active", None)
    write_progress(current)


def _execute_agent_eval() -> None:
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "agentEval"],
            cwd=_agent_dir().parent,
            check=False,
            timeout=900,
            capture_output=True,
        )
    except subprocess.TimeoutExpired:
        _mark_failed("评测超时")
        return
    except OSError as exc:
        _mark_failed(str(exc))
        return
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace").strip()
        _mark_failed(detail.splitlines()[-1] if detail else "评测没有完成")


def _progress_payload() -> dict:
    from agentEval.run import read_progress

    data = read_progress()
    data["active"] = _runner_alive()
    return data


def start_agent_eval() -> dict:
    from agentEval.run import load_cases, write_progress

    with _agent_lock:
        if _runner_alive():
            return _progress_payload()
        write_progress(
            {
                "status": "running",
                "index": 0,
                "total": len(load_cases()),
                "id": "",
                "title": "",
                "phase": "正在启动评测",
                "finished": [],
            }
        )
        thread = threading.Thread(target=_execute_agent_eval, daemon=True)
        _runner["thread"] = thread
        thread.start()
        return _progress_payload()


@router.get("/api/v1/evaluations/agent/standards")
def agent_eval_standards():
    path = _agent_standards_path()
    if not path.is_file():
        raise HTTPException(503, "任务书标准答案不存在")
    return FileResponse(
        path,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/evaluations/agent/progress")
def agent_eval_progress():
    return _progress_payload()


@router.post("/api/v1/evaluations/agent/runs")
def agent_eval_run():
    return start_agent_eval()


@router.get("/api/v1/evaluations/agent")
def agent_eval_report():
    path = _agent_report_path()
    if not path.is_file():
        return {
            "dataset": "gold_answers",
            "summary": {"total": 0, "passed": 0, "coverage": 0},
            "results": [],
        }
    return FileResponse(
        path,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )
