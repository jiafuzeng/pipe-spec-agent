import React from "react";
import AnswerTable from "./AnswerTable.jsx";

function formatTick(value) {
  if (!Number.isFinite(value)) return "";
  const rounded = Math.round(value * 1000) / 1000;
  return String(rounded);
}

function Curve({ data }) {
  const points = data.points.map(([x, y]) => [Number(x), Number(y)]);
  const guides = (Array.isArray(data.guides) ? data.guides : [])
    .map(guide => ({ ...guide, value: Number(guide.value) }))
    .filter(guide => Number.isFinite(guide.value));
  if (points.length < 2 || points.some(p => !p.every(Number.isFinite))) {
    return <p>曲线数据不完整。</p>;
  }
  const xs = points.map(p => p[0]);
  const rawYs = points.map(p => p[1]).concat(guides.map(guide => guide.value));
  const left = 74, right = 118, top = 22, bottom = 58;
  const width = 680, height = 360;
  const plotRight = width - right, plotBottom = height - bottom;
  let yMin = Math.min(...rawYs), yMax = Math.max(...rawYs);
  const yPad = (yMax - yMin) * 0.14 || 1;
  yMin -= yPad;
  yMax += yPad;
  const xMin = Math.min(...xs), xMax = Math.max(...xs);
  const X = value => left + (value - xMin) / (xMax - xMin || 1) * (plotRight - left);
  const Y = value => top + (yMax - value) / (yMax - yMin || 1) * (plotBottom - top);
  const yTicks = Array.from({ length: 5 }, (_, i) => yMin + (yMax - yMin) * i / 4);
  const xTicks = new Set(xs).size <= 8 ? [...new Set(xs)] : yTicks.map((_, i) => xMin + (xMax - xMin) * i / 4);
  const label = `${data.y_axis} 随 ${data.x_axis} 的变化`;
  return <figure className="answer-chart">
    <figcaption>{label}{data.fixed_parameters_summary && <small>（{data.fixed_parameters_summary}）</small>}</figcaption>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label + "曲线"}>
      <rect x={left} y={top} width={plotRight - left} height={plotBottom - top} fill="#fffdf8" stroke="#d9d0c1" />
      {guides.length >= 2 && <rect
        x={left}
        y={Y(Math.max(...guides.map(guide => guide.value)))}
        width={plotRight - left}
        height={Y(Math.min(...guides.map(guide => guide.value))) - Y(Math.max(...guides.map(guide => guide.value)))}
        fill="#1f4e79"
        opacity="0.08"
      />}
      {yTicks.map(value => <line key={value} x1={left} x2={plotRight} y1={Y(value)} y2={Y(value)} stroke="#efe8da" />)}
      {guides.map(guide => <g key={guide.value}>
        <line x1={left} x2={plotRight} y1={Y(guide.value)} y2={Y(guide.value)} stroke="#9a6232" strokeDasharray="5 4" />
        <text x={plotRight - 8} y={Y(guide.value) - 6} textAnchor="end" fill="#9a6232">{[guide.label, `${data.y_axis} = ${formatTick(guide.value)}`].filter(Boolean).join(" · ")}</text>
      </g>)}
      {data.reading?.grade && guides.length >= 2 && <text
        x={left + 10}
        y={Y(Math.max(...guides.map(guide => guide.value))) + 16}
        fill="#1f4e79"
      >{data.reading.grade}</text>}
      <polyline points={points.map(p => `${X(p[0])},${Y(p[1])}`).join(" ")} fill="none" stroke="#1f4e79" strokeWidth="2.4" />
      {points.map(([a, b], i) => <g key={i}>
        <circle cx={X(a)} cy={Y(b)} r="4.5" fill="#1f4e79" stroke="#fffdf8" strokeWidth="1.5">
          <title>{data.x_axis}={a}，{data.y_axis}={b}</title>
        </circle>
        <text x={X(a)} y={Y(b) - 10} textAnchor="middle">{formatTick(b)}</text>
      </g>)}
      {yTicks.map(value => <text key={`y${value}`} x={left - 10} y={Y(value) + 4} textAnchor="end">{formatTick(value)}</text>)}
      {xTicks.map(value => <text key={`x${value}`} x={X(value)} y={plotBottom + 22} textAnchor="middle">{formatTick(value)}</text>)}
      <text x={left - 48} y={(top + plotBottom) / 2} textAnchor="middle" transform={`rotate(-90 ${left - 48} ${(top + plotBottom) / 2})`}>{data.y_axis}</text>
      <text x={(left + plotRight) / 2} y={height - 8} textAnchor="middle">{data.x_axis}</text>
      <line x1={plotRight + 16} x2={plotRight + 38} y1={top + 12} y2={top + 12} stroke="#1f4e79" strokeWidth="2.4" />
      <text x={plotRight + 44} y={top + 16}>计算值</text>
      {guides.map((guide, index) => <g key={guide.label || guide.value}>
        <line x1={plotRight + 16} x2={plotRight + 38} y1={top + 36 + index * 22} y2={top + 36 + index * 22} stroke="#9a6232" strokeDasharray="5 4" />
        <text x={plotRight + 44} y={top + 40 + index * 22}>{guide.label || formatTick(guide.value)}</text>
      </g>)}
    </svg>
  </figure>;
}

export default function AnswerChart({ data, events, display }) {
  if (Array.isArray(data.points)) return <Curve data={data} />;
  // Older comparison runs kept the source entries in the corresponding tool event.
  const previous = !data.entries && data.resource_id && events.find(e =>
    e.type === "tool_call" && e.data.tool === "plot_comparison" &&
    e.data.output?.resource_id === data.resource_id)?.data.inputs;
  const entries = data.entries || previous?.entries;
  if (!Array.isArray(entries)) {
    return /^[a-f0-9]{64}$/.test(data.resource_id) ?
      <a href={"/api/v1/artifacts/" + data.resource_id}>查看历史图表文件</a> : null;
  }
  if ((data.chart_type || previous?.layout) === "selection") {
    return <figure className="answer-chart"><figcaption>条件与推荐方案</figcaption>
      <ul className="selection-chart">{entries.map((e, i) => <li key={i}>
        <strong>{e.topic}</strong><span aria-hidden="true">→</span><span>{display(e.text)}</span>
      </li>)}</ul>
    </figure>;
  }
  return <AnswerTable columns={["比较项", "维度", "依据"]} rows={entries.map(e => [e.topic, e.dimension, e.text])} display={display} />;
}
