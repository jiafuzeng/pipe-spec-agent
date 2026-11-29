import React, { useEffect, useState } from "react";
import { request } from "./api.js";

function statusOf(row) {
  if (row.score == null) return "库外题 · 不计分";
  if (row.score === 100) return "通过";
  if (row.evidence_score < 100) return "未命中";
  return "引用未对齐";
}

function statusClass(status) {
  if (status === "通过") return "pass";
  if (status === "库外题 · 不计分") return "wait";
  if (status === "引用未对齐") return "cite";
  return "fail";
}

function CaseResult({ row, open = false }) {
  const status = statusOf(row);
  const missed = row.matches.filter((item) => item.rank == null);
  const uncited = row.matches.filter((item) => item.rank != null && item.citation_rank == null);
  const outsideHits = row.score == null && row.top5.length > 0;
  const failed = status !== "通过" && !(status.startsWith("库外题") && !outsideHits);
  const citeRanks = new Set(uncited.map((item) => item.rank));
  return (
    <details className="eval-case" open={open}>
      <summary>
        <small>{row.id}</small>
        <strong>{row.query}</strong>
        <span className={statusClass(outsideHits ? "未命中" : status)}>{status}</span>
      </summary>
      <div className="eval-detail">
        <div className="eval-panes">
          <section className={"eval-pane result" + (failed ? (status === "引用未对齐" ? " cite" : " fail") : " pass")}>
            <h3>
              检索结果
              {row.score == null ? "" : ` · 正文 ${row.evidence_score} 分 · 引用 ${row.score} 分`}
            </h3>
            <div className="pane-body">
              {row.top5.length === 0 && <p className="eval-empty">未返回候选。</p>}
              {row.top5.map((hit, index) => {
                const rank = index + 1;
                const kind = outsideHits ? "fail-chart" : citeRanks.has(rank) ? "fail-forbid" : "";
                return (
                  <p key={hit.id} className={kind}>
                    <strong>
                      第 {rank} 名 · {hit.clause || "条款未知"} · {hit.page == null ? "页码未知" : "PDF 第 " + hit.page + " 页"}
                    </strong>
                    {hit.retrieval_sources && <><br />召回来源 {hit.retrieval_sources.join("、")}{hit.reranker_score != null && " · 重排分 " + hit.reranker_score.toFixed(3)}</>}
                    <br />
                    {hit.quote || hit.id}
                  </p>
                );
              })}
            </div>
            {(missed.length > 0 || uncited.length > 0 || outsideHits) && (
              <div className="eval-fails">
                <h4>未通过</h4>
                {missed.map((item) => (
                  <p key={item.quote} className="fail-miss">未命中：{item.clause} {item.quote}</p>
                ))}
                {uncited.map((item) => (
                  <p key={item.quote} className="fail-forbid">引用未对齐：{item.clause} 正文在第 {item.rank} 名，条款或页序不一致</p>
                ))}
                {outsideHits && <p className="fail-chart">库外题仍返回了 {row.top5.length} 条候选</p>}
              </div>
            )}
          </section>
          <section className="eval-pane standard">
            <h3>标注依据</h3>
            <div className="pane-body">
              {row.matches.length === 0 && <p className="eval-empty">这道题没有标注依据。</p>}
              {row.matches.map((item) => {
                const kind = item.rank == null ? "fail-miss" : item.citation_rank == null ? "fail-forbid" : "";
                const note = item.rank == null
                  ? "未命中"
                  : item.citation_rank == null
                    ? `正文第 ${item.rank} 名，引用未对齐`
                    : `第 ${item.citation_rank} 名`;
                return (
                  <p key={item.clause + item.quote} className={kind}>
                    <strong>{item.clause} · PDF 第 {item.page_pdf} 页 · {note}</strong>
                    <br />
                    {item.quote}
                  </p>
                );
              })}
            </div>
          </section>
        </div>
      </div>
    </details>
  );
}

function progressLine(progress) {
  const total = progress.total || 0;
  const done = progress.finished?.length || 0;
  if (!progress.index) return progress.phase || "正在启动评测";
  const phase = progress.phase && progress.phase !== "已完成" ? ` · ${progress.phase}` : "";
  const title = progress.title ? ` ${progress.title}` : "";
  return `已完成 ${done} / ${total} · 正在评测第 ${progress.index} 题${title}${phase}`;
}

export function RagEval() {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("all");
  const [progress, setProgress] = useState(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function follow(start) {
      try {
        if (start) {
          const started = await request("/api/v1/evaluations/rag/runs", {
            method: "POST",
            signal: controller.signal,
          });
          if (!controller.signal.aborted) setProgress(started);
        }
        const current = await request("/api/v1/evaluations/rag/progress", {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setProgress(current);
        if (current.active) {
          timer = setTimeout(() => follow(false), 1000);
          return;
        }
        if (revision > 0 && current.status === "failed") {
          setError(current.error || "RAG 评测失败");
          return;
        }
        const data = await request("/api/v1/evaluations/rag?mode=hybrid", { signal: controller.signal });
        if (!controller.signal.aborted) setReport(data);
      } catch (e) {
        if (!controller.signal.aborted) setError(e.message);
      }
    }
    setError("");
    if (revision > 0) setReport(null);
    follow(revision > 0);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [revision]);

  const running = Boolean(progress?.active);
  const finished = running ? (progress?.finished || []) : [];
  const current = running && progress?.id && !finished.some((row) => row.id === progress.id)
    ? progress
    : null;
  const rows = (running ? [] : report?.results || []).filter((row) =>
    filter === "all" || (filter === "outside" ? row.score == null :
      row.score != null && row.score < 100));
  const summary = !running && report?.summary;
  const done = finished.length;
  const total = progress?.total || 0;
  const percent = total ? Math.round((done / total) * 100) : 0;
  return (
    <div className="eval-page">
      <div className="crumb">知识库 / RAG 评测</div>
      <div className="pagehead"><h1>RAG 检索评测</h1>
        <button disabled={running} onClick={() => setRevision(n => n + 1)}>刷新报告</button>
      </div>
      <p>检索方式：多路召回 + 相关性重排</p>
      {running && (
        <div className="eval-progress" role="status">
          <p>{progressLine(progress)}</p>
          <div className="eval-bar" aria-hidden="true"><i style={{ width: `${percent}%` }} /></div>
        </div>
      )}
      {error && <p className="warning" role="alert">{error}</p>}
      {!report && !running && !error && <p role="status">正在读取评测报告…</p>}
      {summary && <>
        <p>{report.mode === "production" ? "已发布索引混合检索" : "指定索引混合检索"}{report.reranker_model && " · " + report.reranker_model} · {report.dataset} · 共 {report.results.length} 题</p>
        <div className="eval-metrics">
          {[
            ["正文全部命中", summary.all_evidence_at_5 + " / " + summary.answerable],
            ["引用全部正确", summary.all_citations_at_5 + " / " + summary.answerable],
            ["首个命中倒数排名 MRR@5", summary.mrr_at_5?.toFixed(3) ?? "—"],
            ["返回候选的库外题", summary.negative_queries_with_candidates + " / " + (report.results.length - summary.answerable)],
          ].map(([label, value]) => <div key={label}><small>{label}</small><strong>{value}</strong></div>)}
        </div>
      </>}
      {(running || report) && (
        <section className="panel">
          <div className="pagehead"><h2>逐题结果</h2>
            {!running && (
              <select aria-label="筛选评测题目" value={filter} onChange={e => setFilter(e.target.value)}>
                <option value="all">全部题目</option><option value="incomplete">引用未满分</option><option value="outside">库外题</option>
              </select>
            )}
          </div>
          <p className="standard-note">每一题上栏是检索结果，下栏是标注依据。未通过的内容分三种颜色。</p>
          <p className="eval-legend">
            <span className="swatch miss">未命中</span>
            <span className="swatch forbid">引用未对齐</span>
            <span className="swatch chart">库外返回候选</span>
          </p>
          {current && (
            <details open className="eval-case current">
              <summary>
                <small>{current.id}</small>
                <strong>{current.title}</strong>
                <span className="run">进行中</span>
              </summary>
              <p className="eval-empty">正在检索这一题</p>
            </details>
          )}
          {running && [...finished].reverse().map((row, index) => (
            <CaseResult key={row.id} row={row} open={index === 0 && !current} />
          ))}
          {!running && rows.map(row => <CaseResult key={row.id} row={row} />)}
          {!running && !rows.length && <p>当前筛选下没有题目。</p>}
        </section>
      )}
    </div>
  );
}
