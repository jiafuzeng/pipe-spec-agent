import threading
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

router = APIRouter()
_report_lock = threading.Lock()
_agent_lock = threading.Lock()
_runner: dict[str, threading.Thread | None] = {"thread": None}


def _scores(mode: str) -> Path:
    return Path(__file__).resolve().parents[3] / "ragEval" / f"{mode}_scores.json"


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
