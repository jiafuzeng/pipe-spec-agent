"""Retrieve only the version selected by the approval registry."""

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import httpx

from app import settings
from app.knowledge.ingestion import client, model


def terms(text):
    tokens = re.findall(r"[a-z0-9.]+|[\u3400-\u9fff]", text.lower())
    for phrase in re.findall(r"[\u3400-\u9fff]{2,}", text):
        tokens.extend(phrase[i:i + 2] for i in range(len(phrase) - 1))
    return tokens


def lexical_query_terms(query):
    # Abbreviations in CJJ 181 section 2.1; preserve original terms as well.
    expanded = re.sub(r"(?i)\b(cctv|qv)\b", lambda m: m[0] + " " + {
        "cctv": "电视检测", "qv": "管道潜望镜检测"
    }[m[0].lower()], query, flags=re.ASCII)
    return terms(expanded)


def clause_mentioned(clause, query):
    return bool(re.search(r"(?<![\d.])" + re.escape(clause) + r"(?![\d.-])",
                          re.sub(r"表\s+", "表", query)))


CLAUSE_HEADING = re.compile(
    r"(?m)^[ \t#>]*(?:续(?=表))?(表[ \t]*)?(\d+\.\d+\.\d+(?:-\d+)?)(?=[ \t]|$)"
)


def citation_spans(text, clause, page):
    """Attach a clause only to the contiguous text under its heading in this chunk."""
    spans = []
    start = 0
    for heading in CLAUSE_HEADING.finditer(text):
        prefix = text[start:heading.start()].strip()
        # 章标题不是条款正文，不挂到首个条款上，避免整段以「#」开头被当作标题丢弃。
        if prefix and clause and not prefix.lstrip().startswith("#"):
            spans.append(dict(clause=clause, page=page, quote=prefix))
        clause = ("表" if heading[1] else "") + heading[2]
        start = heading.start()
    tail = text[start:].strip()
    if tail and clause:
        spans.append(dict(clause=clause, page=page, quote=tail))
    return spans


class RemoteReranker:
    def __init__(self, base_url, name, key):
        self.endpoint = base_url.rstrip("/") + "/rerank"
        self.name = name
        self.http = httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=30)

    def predict(self, pairs):
        if not pairs:
            return []
        query = pairs[0][0]
        documents = [document for _, document in pairs]
        try:
            response = self.http.post(self.endpoint, json={
                "model": self.name, "query": query, "documents": documents,
                "top_n": len(documents), "return_documents": False,
            })
        except httpx.RequestError:
            raise RuntimeError("重排服务连接失败") from None
        if not response.is_success:
            raise RuntimeError(f"重排请求失败（HTTP {response.status_code}）")
        payload = response.json()
        rows = payload.get("results", payload.get("data"))
        if not isinstance(rows, list) or not rows or len(rows) > len(documents):
            raise ValueError("重排接口未返回全部候选")
        scores = [None] * len(documents)
        for row in rows:
            index = row["index"]
            score = row["relevance_score"]
            if type(index) is not int or not 0 <= index < len(scores) or scores[index] is not None:
                raise ValueError("重排接口返回无效候选序号")
            if type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("重排接口返回无效分数")
            scores[index] = score
        # Providers such as qwen3-rerank score every document but only return their top hits.
        missing = [index for index, score in enumerate(scores) if score is None]
        if missing:
            floor = min(score for score in scores if score is not None) - 1
            for index in missing:
                scores[index] = floor
        return scores


@lru_cache(maxsize=1)
def reranker():
    if base_url := os.getenv("RERANKER_BASE_URL"):
        key = os.getenv("RERANKER_API_KEY")
        if not key:
            raise ValueError("未配置 RERANKER_API_KEY")
        return RemoteReranker(base_url, os.getenv("RERANKER_MODEL", "qwen3-rerank"), key)
    from sentence_transformers import CrossEncoder

    return CrossEncoder(os.environ["RERANKER_MODEL"])


def search(root, registry, query, limit=5):
    return search_indexes(root, registry.active(), query, limit, review_status="approved")


def search_clauses(query: str, top_k: int = 5) -> dict:
    """进程内召回已发布规程条款。"""
    from app.knowledge.registry import Registry, knowledge_root

    root = knowledge_root()
    registry = Registry(root)
    if not registry.active():
        return {"evidence": []}
    return {"evidence": search(root, registry, query, max(1, min(top_k, 20)))}


def search_indexes(root, indexes, query, limit, *, review_status, lexical_only=False):
    from rank_bm25 import BM25Okapi

    candidates = {}
    sources = {}
    for row in indexes:
        config = json.loads(row["config"])
        if not lexical_only and (
            config.get("embedding_profile_id") != settings.EMBEDDING_PROFILE
            or config.get("embedding_model_version") != settings.EMBEDDING_MODEL_VERSION
        ):
            raise ValueError("索引与当前 text-embedding-3-small 配置不一致，请重建并审核发布索引")
        collection = client(root).get_collection(row["id"])

        def semantic():
            vec = model(config["embedding_profile_id"]).get_query_embedding(query)
            return collection.query(
                query_embeddings=[vec],
                where={"review_status": review_status},
                n_results=min(row["count"], 20),
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = None if lexical_only else pool.submit(semantic)
            corpus = collection.get(where={"review_status": review_status})
            scores = BM25Okapi([terms(t) for t in corpus["documents"]]).get_scores(
                lexical_query_terms(query)
            )
            hits = future.result() if future else {"ids":[[]], "distances":[[]]}
        vector = dict(zip(hits["ids"][0], hits["distances"][0]))
        best = set(
            sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[:20]
        )
        for i, (key, text, meta) in enumerate(
            zip(corpus["ids"], corpus["documents"], corpus["metadatas"])
        ):
            clause = meta.get("clause_no")
            if not clause:
                continue
            sources[key] = (text, meta, config, row)
            spans = citation_spans(text, clause, meta.get("page_pdf"))
            exact = any(
                clause_mentioned(span["clause"], query)
                for span in spans
            )
            if i in best or key in vector or exact:
                candidates[key] = dict(
                    evidence_id=key,
                    quote=text,
                    citation_spans=spans,
                    clause_no=clause,
                    exact=exact,
                    bm25_score=float(scores[i]),
                    vector_distance=vector.get(key),
                    retrieval_sources=[
                        source
                        for source, selected in [
                            ("bm25", i in best),
                            ("vector", key in vector),
                            ("exact", exact),
                        ]
                        if selected
                    ],
                    chapter=meta.get("section_path"),
                    content_type=meta.get("content_type"),
                    docmind_layout_ids=meta.get("docmind_layout_ids"),
                    page_pdf=meta.get("page_pdf"),
                    page_printed=None,
                    document_name=config.get("original_filename") or config.get("title") or "",
                    source_hash=row["source"],
                    review_status=review_status,
                    job_id=row["id"],
                )
    results = list(candidates.values())
    if lexical_only:
        return sorted((r for r in results if r["exact"] or r["bm25_score"] > 0),
                      key=lambda r: (r["exact"], r["bm25_score"]), reverse=True)[:limit]
    if results:
        scores = reranker().predict([(query, r["quote"]) for r in results])
        for r, score in zip(results, scores):
            r["reranker_score"] = float(score)
    ranked = sorted(
        results, key=lambda r: (r["exact"], r["reranker_score"]), reverse=True
    )[:limit]
    return _complete_clauses(ranked, sources, limit, review_status)


def _complete_clauses(ranked, sources, limit, review_status):
    """条款正文被切片拆开时，把同条款的其余片段一起返回，避免定义或列表被截断。"""
    seen = {row["evidence_id"] for row in ranked}
    extra = []
    for row in ranked:
        clause = row.get("clause_no")
        if not clause:
            continue
        for key, (text, meta, config, job) in sources.items():
            if key in seen or meta.get("clause_no") != clause:
                continue
            seen.add(key)
            extra.append(
                dict(
                    evidence_id=key,
                    quote=text,
                    citation_spans=citation_spans(text, clause, meta.get("page_pdf")),
                    clause_no=clause,
                    exact=False,
                    bm25_score=0.0,
                    vector_distance=None,
                    retrieval_sources=["clause"],
                    chapter=meta.get("section_path"),
                    content_type=meta.get("content_type"),
                    docmind_layout_ids=meta.get("docmind_layout_ids"),
                    page_pdf=meta.get("page_pdf"),
                    page_printed=None,
                    document_name=config.get("original_filename")
                    or config.get("title")
                    or "",
                    source_hash=job["source"],
                    review_status=review_status,
                    job_id=job["id"],
                )
            )
            if len(extra) >= limit:
                return ranked + extra
    return ranked + extra


def search_approved_lexical(query, limit=5):
    """外部召回不可用时仅搜索注册表选中的已审核正文。"""
    from app.knowledge.registry import Registry, knowledge_root

    root = knowledge_root()
    return search_indexes(root, Registry(root).active(), query, limit,
                          review_status="approved", lexical_only=True)
