"""按验证集逐题评估 Top 5 检索结果，输出 JSON 评分报告。"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from statistics import mean
from tempfile import NamedTemporaryFile

from dotenv import load_dotenv

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.knowledge.registry import Registry, knowledge_root
from app.knowledge.retrieval import search, search_indexes


def compact(value):
    return re.sub(r"\s+", "", value or "")


def evaluate(case, hits, hashes):
    matches = []
    for gold in case["evidence"]:
        ranks = [
            (rank, hit) for rank, hit in enumerate(hits, 1)
            if hit["source_hash"] in hashes and compact(gold["quote"]) in compact(hit["quote"])
        ]
        citation = next((rank for rank, hit in ranks if any(
            compact(span["clause"]) == compact(gold["clause"])
            and span["page"] == gold["page_pdf"]
            and compact(gold["quote"]) in compact(span["quote"])
            for span in hit["citation_spans"]
        )), None)
        matches.append(dict(quote=gold["quote"], clause=gold["clause"], page_pdf=gold["page_pdf"], rank=ranks[0][0] if ranks else None,
                            citation_rank=citation))
    count = len(matches)
    evidence_count = sum(m["rank"] is not None for m in matches)
    citation_count = sum(m["citation_rank"] is not None for m in matches)
    return dict(id=case["id"], query=case["query"], expected_evidence_count=count,
                evidence_score=round(100 * evidence_count / count, 2) if count else None,
                score=round(100 * citation_count / count, 2) if count else None,
                matches=matches, top5=[
        dict(id=h["evidence_id"], clause=h["clause_no"], page=h["page_pdf"], quote=h["quote"],
             citation_spans=h["citation_spans"], retrieval_sources=h.get("retrieval_sources", ["bm25"]), reranker_score=h.get("reranker_score")) for h in hits
    ])


class EvalError(ValueError):
    pass


def dataset_path(dataset=None):
    if not dataset or dataset == "validation":
        path = Path(__file__).with_name("rag_validation.json")
    else:
        path = Path(dataset)
    if not path.is_file():
        raise EvalError(f"验证集不存在：{path}")
    return path


def _usable_job(registry, hashes, job_id=None):
    states = {"built_pending_review", "active_approved", "superseded"}
    jobs = [j for j in registry.jobs() if j["state"] in states and j["source"] in hashes]
    if job_id:
        job = next((j for j in registry.jobs() if j["id"] == job_id), None)
        if not job or job["state"] not in states:
            raise EvalError("请选择已经完成构建的索引")
        if job["source"] not in hashes:
            raise EvalError("索引与验证集来源不一致")
        return job
    active = [j for j in jobs if j["state"] == "active_approved"]
    if active:
        return active[0]
    if jobs:
        return jobs[0]
    raise EvalError("没有可评测的索引，请先导入并构建规程")


def build_report(mode="hybrid", *, dataset=None, job_id=None, automatic=False, progress=None):
    """按验证集评估多路召回加相关性重排的 Top 5。"""
    if mode != "hybrid":
        raise EvalError("只支持多路召回")
    load_dotenv()
    path = dataset_path(dataset)
    data = json.loads(path.read_text(encoding="utf-8"))
    root = knowledge_root()
    registry = Registry(root)
    hashes = data["source_sha256"]
    active = [row["id"] for row in registry.active()]
    evaluated = job_id
    if not os.getenv("RERANKER_MODEL") and not os.getenv("RERANKER_BASE_URL"):
        raise EvalError("请设置 RERANKER_MODEL 或配置远程重排服务")
    reranker = os.getenv("RERANKER_MODEL", "qwen3-rerank")
    published = [row["id"] for row in registry.active() if row["source"] in hashes]
    if job_id or (automatic and not published):
        job = _usable_job(registry, hashes, job_id)
        evaluated = job["id"]
        status = "pending_review" if job["state"] == "built_pending_review" else "approved"
        label = "offline_hybrid"

        def retrieve(query, job=job, status=status):
            return search_indexes(root, [job], query, 5, review_status=status)
    else:
        if not active:
            raise EvalError("没有已发布索引；可用 --hybrid-job 对指定索引做离线混合评测")
        label = "production"

        def retrieve(query):
            return search(root, registry, query, limit=5)
    cases = data["cases"]
    total = len(cases)
    results = []
    for index, case in enumerate(cases, 1):
        if progress:
            progress("start", index, total, case, None)
        result = evaluate(case, retrieve(case["query"]), hashes)
        results.append(result)
        if progress:
            progress("done", index, total, case, result)
    positive = [r["matches"] for r in results if r["matches"]]
    ranks = [[m["rank"] for m in group if m["rank"]] for group in positive]
    summary = {
        "answerable": len(positive),
        "hit_at_5": mean(bool(r) for r in ranks) if positive else None,
        "macro_recall_at_5": mean(len(r) / len(g) for r, g in zip(ranks, positive)) if positive else None,
        "mrr_at_5": mean(1 / min(r) if r else 0 for r in ranks) if positive else None,
        "all_evidence_at_5": sum(len(r) == len(g) for r, g in zip(ranks, positive)),
        "all_citations_at_5": sum(all(m["citation_rank"] for m in g) for g in positive),
        "negative_queries_with_candidates": sum(bool(r["top5"]) for r in results if not r["matches"]),
    }
    return dict(
        mode=label,
        dataset=path.name,
        reranker_model=reranker,
        scoring="evidence_score 为 Top 5 正文证据覆盖率（百分制）；score 另要求条款/表号及 PDF 页序同时正确。库外题两项均为 null。",
        active_jobs=active,
        evaluated_job=evaluated,
        summary=summary,
        results=results,
    )


def write_report(report, output: Path):
    text = json.dumps(report, ensure_ascii=False, indent=2)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=output.parent, delete=False, encoding="utf-8") as f:
        f.write(text + "\n")
    os.replace(f.name, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hybrid-job", help="对指定已构建索引运行多路召回和相关性重排")
    parser.add_argument("--output", type=Path, help="成功后写入完整 JSON 报告")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("input_file", nargs="?", help="验证集 JSON 路径")
    inputs.add_argument("--dataset", help="验证集路径，默认 rag_validation.json")
    args = parser.parse_args()
    try:
        report = build_report(
            dataset=args.input_file or args.dataset,
            job_id=args.hybrid_job,
        )
    except EvalError as exc:
        parser.error(str(exc))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        write_report(report, args.output)
    else:
        print(text)


if __name__ == "__main__":
    main()
