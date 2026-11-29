"""Web 评测子进程，通过进度接口报告结果。"""

from agentEval.run import mark_failed, run_suite


def run() -> None:
    try:
        run_suite()
    except Exception as exc:
        mark_failed(str(exc) or type(exc).__name__)


if __name__ == "__main__":
    run()
