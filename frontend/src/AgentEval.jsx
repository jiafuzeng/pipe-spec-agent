import React, { useEffect, useState } from "react";
import AnswerChart from "./AnswerChart.jsx";
import { request } from "./api.js";
import { renderMarkdown } from "./markdown.js";

function listed(value) {
  if (value == null) return "";
  if (Array.isArray(value)) return value.map(listed).join("、");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function markFor(row, progress, result) {
  if (progress?.status === "running") {
    const done = (progress.finished || []).find((item) => item.id === row.id);
    if (done) return done.passed ? "通过" : "未覆盖";
    if (progress.id === row.id) return "进行中";
    return "等待";
  }
  if (result) return result.passed ? "通过" : "未覆盖";
  return row.module;
}

function statusClass(status) {
  if (status === "通过") return "pass";
  if (status === "未覆盖") return "fail";
  if (status === "进行中") return "run";
  return "wait";
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function highlight(html, phrases, className) {
  const unique = [...new Set((phrases || []).filter((item) => item && String(item).length >= 2 && /[\u4e00-\u9fff0-9%]/.test(item)))];
  unique.sort((a, b) => b.length - a.length);
  let next = html;
  for (const phrase of unique) {
    const needle = escapeHtml(phrase);
    next = next.split(/(<[^>]+>)/).map((part) => (
      part.startsWith("<") ? part : part.split(needle).join(`<mark class="${className}">${needle}</mark>`)
    )).join("");
  }
  return next;
}

function Failures({ turn }) {
  const missing = turn?.missing || [];
  const forbidden = turn?.forbidden || [];
  const chart = turn?.chart_failure;
  if (!missing.length && !forbidden.length && !chart) return null;
  return (
    <div className="eval-fails">
      <h4>未通过</h4>
      {missing.map((item) => <p key={item} className="fail-miss">未覆盖：{item}</p>)}
      {forbidden.map((item) => <p key={item} className="fail-forbid">超出标准：{item}</p>)}
      {chart && <p className="fail-chart">{chart}</p>}
    </div>
  );
}

function Compare({ standard, turn, round }) {
  const failed = Boolean(turn && !turn.passed);
  const standardHtml = highlight(renderMarkdown(standard), turn?.missing, "fail-miss");
  const resultHtml = highlight(renderMarkdown(turn?.answer || ""), turn?.forbidden, "fail-forbid");
  return (
    <div className="eval-panes">
      <section className={"eval-pane result" + (turn ? (failed ? " fail" : " pass") : " empty")}>
        <h3>系统结果{round}{turn ? (turn.passed ? " · 通过" : " · 未通过") : ""}</h3>
        <div className="pane-body">
          {turn?.answer
            ? <div className="reply markdown"><div className="reply-md" dangerouslySetInnerHTML={{ __html: resultHtml }} /></div>
            : <p className="eval-empty">{turn ? "这一轮系统没有写出回答" : "还没有系统结果"}</p>}
          {turn?.references?.length > 0 && <p className="eval-cite">回答引用：{listed(turn.references)}</p>}
          {(turn?.charts || []).map((chart, index) => (
            <AnswerChart key={chart.event_id ?? index} data={chart} events={[]} display={(text) => text} />
          ))}
        </div>
        <Failures turn={turn} />
      </section>
      <section className="eval-pane standard">
        <h3>标准答案{round}</h3>
        <div className="pane-body reply markdown">
          <div className="reply-md" dangerouslySetInnerHTML={{ __html: standardHtml }} />
        </div>
      </section>
    </div>
  );
}

function revealed(cases, progress) {
  const order = new Map(cases.map((row, index) => [row.id, index]));
  const rows = [];
  const seen = new Set();
  for (const item of progress?.finished || []) {
    const row = cases.find((candidate) => candidate.id === item.id);
    if (row && !seen.has(row.id)) {
      seen.add(row.id);
      rows.push(row);
    }
  }
  if (progress?.id && !seen.has(progress.id)) {
    const current = cases.find((candidate) => candidate.id === progress.id);
    if (current) rows.push(current);
  }
  rows.sort((a, b) => order.get(b.id) - order.get(a.id));
  return rows;
}

function progressLine(progress) {
  const total = progress.total || 0;
  const done = progress.finished?.length || 0;
  if (!progress.index) return progress.phase || "正在启动评测";
  const phase = progress.phase && progress.phase !== "已完成" ? ` · ${progress.phase}` : "";
  return `已完成 ${done} / ${total} · 正在评测第 ${progress.index} 题 ${progress.title}${phase}`;
}

function Gold({ row, result, mark }) {
  const status = mark || row.module;
  const realTurns = result?.turns || [];
  const turns = realTurns.length
    ? realTurns
    : [result ? { answer: "", passed: Boolean(result.passed), missing: result.missing || [], forbidden: [], chart_failure: "" } : null];
  const sections = turns.length > 1
    ? String(row.answer || "").split(/\n(?=### 续轮)/)
    : [row.answer];
  return (
    <details open className={status === "进行中" ? "eval-case gold-case current" : "eval-case gold-case"}>
      <summary>
        <small>{row.id}</small>
        <strong>{row.title}</strong>
        <span className={statusClass(status)}>{status}</span>
      </summary>
      <div className="eval-detail">
        <p className="eval-query">{row.query}</p>
        <p className="eval-cite"><strong>依据条款</strong> {listed(row.citations)}</p>
        {row.continuation && <p className="eval-cite"><strong>评测续问</strong> {row.continuation.query}</p>}
        {turns.map((turn, index) => (
          <Compare
            key={turn?.index ?? index}
            standard={sections[index] || ""}
            turn={turn}
            round={turns.length > 1 ? ` · 第 ${index + 1} 轮` : ""}
          />
        ))}
      </div>
    </details>
  );
}

export function AgentEval() {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [standards, setStandards] = useState(null);
  const [standardsError, setStandardsError] = useState("");
  const [progress, setProgress] = useState(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    request("/api/v1/evaluations/agent/standards", { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setStandards(data); })
      .catch((e) => { if (!controller.signal.aborted) setStandardsError(e.message); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function follow(start) {
      try {
        if (start) {
          const started = await request("/api/v1/evaluations/agent/runs", {
            method: "POST",
            signal: controller.signal,
          });
          if (!controller.signal.aborted) setProgress(started);
        }
        const current = await request("/api/v1/evaluations/agent/progress", {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setProgress(current);
        if (current.active) {
          timer = setTimeout(() => follow(false), 1000);
          return;
        }
        const data = await request("/api/v1/evaluations/agent", { signal: controller.signal });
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
  const shown = running ? null : report;
  const gold = shown?.dataset === "gold_answers";
  const summary = gold && shown.summary?.total ? shown.summary : null;
  const byId = new Map(
    (running
      ? (progress?.finished || []).filter((row) => Array.isArray(row.turns))
      : (gold ? shown.results || [] : [])
    ).map((row) => [row.id, row]),
  );
  const cases = standards?.cases || [];
  const visible = running ? revealed(cases, progress) : cases;
  const done = progress?.finished?.length || 0;
  const total = progress?.total || standards?.cases?.length || 0;
  const percent = total ? Math.round((done / total) * 100) : 0;
  return (
    <div className="eval-page">
      <div className="crumb">评测 / Agent 评测</div>
      <div className="pagehead"><h1>Agent 评测</h1>
        <button disabled={running} onClick={() => setRevision((n) => n + 1)}>
          重新评测
        </button>
      </div>
      {error && (
        <p className="warning" role="alert">
          {error}
          <button type="button" onClick={() => setRevision((n) => n + 1)}>重试</button>
        </p>
      )}
      {progress?.status === "failed" && !running && (
        <p className="warning" role="alert">
          {progress.error || "评测没有完成"}
          <button type="button" onClick={() => setRevision((n) => n + 1)}>重试</button>
        </p>
      )}
      {running && (
        <div className="eval-progress" role="status">
          <p>{progressLine(progress)}</p>
          <div className="eval-bar" aria-hidden="true"><i style={{ width: `${percent}%` }} /></div>
        </div>
      )}
      {shown?.knowledge_warning && <p className="warning">{shown.knowledge_warning}</p>}
      {summary && (
        <div className="eval-metrics">
          {[
            ["通过", summary.passed + " / " + summary.total],
            ["要点覆盖", summary.coverage?.toFixed(3) ?? "—"],
          ].map(([label, value]) => <div key={label}><small>{label}</small><strong>{value}</strong></div>)}
        </div>
      )}
      <section className="panel">
        <h2>任务书九题标准答案</h2>
        <p className="standard-note">每一题上栏是系统结果，下栏是标准答案。未通过的内容分三种颜色。</p>
        <p className="eval-legend">
          <span className="swatch miss">未覆盖</span>
          <span className="swatch forbid">超出标准</span>
          <span className="swatch chart">图表不符</span>
        </p>
        {standardsError && <p className="warning" role="alert">{standardsError}</p>}
        {!standards && !standardsError && <p role="status">正在读取标准答案…</p>}
        {visible.map((row) => (
          <Gold
            key={row.id}
            row={row}
            result={byId.get(row.id)}
            mark={markFor(row, running ? progress : null, byId.get(row.id))}
          />
        ))}
      </section>
      {!shown && !error && !running && <p role="status">正在读取评测报告…</p>}
      {shown && !gold && <p>已有报告不是按这九题标准答案评测的。重新评测后会按标准答案覆盖要点。</p>}
      {gold && !shown.summary?.total && <p>还没有评测结果。重新评测时，这里会显示做到哪一题。</p>}
    </div>
  );
}
