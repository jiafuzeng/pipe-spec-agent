/** 轻量 Markdown → 安全 HTML（标题 / 列表 / 粗体 / 行内代码 / 段落 / 公式）。 */

import katex from "katex";

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMath(tex, displayMode) {
  return katex.renderToString(String(tex).trim(), {
    displayMode,
    throwOnError: false,
    strict: "ignore",
  });
}

function inlineMarkdown(text) {
  return String(text)
    .split(/(\$(?!\$)[^$\n]+\$|\\\([^)\n]+\\\))/g)
    .map((part) => {
      const math =
        /^\$(?!\$)([^$\n]+)\$$/.exec(part) || /^\\\(([^)\n]+)\\\)$/.exec(part);
      if (math) return renderMath(math[1], false);
      return escapeHtml(part)
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>");
    })
    .join("");
}

function toLatex(body) {
  return body
    .replaceAll("Smax", "S_{\\max}")
    .replaceAll("ΣP_i1", "\\sum P_{i_1}")
    .replaceAll("ΣP_i2", "\\sum P_{i_2}")
    .replaceAll("n1", "n_{1}")
    .replaceAll("n2", "n_{2}")
    .replaceAll("α", "\\alpha")
    .replaceAll("×", "\\times ")
    .replaceAll("(1/n)", "\\dfrac{1}{n}")
    .replaceAll("(1/2)", "\\dfrac{1}{2}")
    .replaceAll("max{P_i}", "\\max\\{P_i\\}")
    .replaceAll("，", ",\\ ")
    .replace(/[\u4e00-\u9fff]+/g, (text) => `\\text{${text}}`);
}

function formulaHtml(line) {
  let body = line.trim().replace(/。\s*$/, "");
  if (body.startsWith("**") && body.endsWith("**")) body = body.slice(2, -2).trim();
  if (!body) return "";
  let note = "";
  const clause = /（([^）]+)）\s*$/.exec(body);
  if (clause) {
    note = clause[0];
    body = body.slice(0, -clause[0].length).trim();
  }
  // 模型自带的 LaTeX 定界符：$$...$$ / \[...\] / $...$
  const patterns = [/^\$\$([\s\S]+)\$\$$/, /^\\\[([\s\S]+)\\\]$/, /^\$(?!\$)([\s\S]+)\$$/];
  for (const source of note ? [line.trim(), body] : [body]) {
    for (const pattern of patterns) {
      const math = pattern.exec(source);
      if (!math || !math[1].trim()) continue;
      const caption =
        source === body && note ? `<figcaption>${escapeHtml(note)}</figcaption>` : "";
      return `<figure class="formula">${renderMath(math[1], true)}${caption}</figure>`;
    }
  }
  if (!/^(?:当\s*)?(?:Smax|S|F|RI|MI|n)\s*=/.test(body) && !/^当\s*Smax/.test(body)) return "";
  const math = renderMath(toLatex(body), true);
  const caption = note ? `<figcaption>${escapeHtml(note)}</figcaption>` : "";
  return `<figure class="formula">${math}${caption}</figure>`;
}

/** 把跨行 $$ ... $$ 合并成单行，交给 formulaHtml 统一渲染。 */
function joinDisplayMath(source) {
  const out = [];
  let pending = null;
  for (const line of String(source).split("\n")) {
    const head = line.trim();
    if (pending === null) {
      if (head.startsWith("$$") && !(head.length > 4 && head.endsWith("$$"))) {
        pending = head.slice(2);
      } else {
        out.push(line);
      }
      continue;
    }
    if (head.endsWith("$$")) {
      out.push("$$" + pending.replace(/\n/g, " ") + " " + head.slice(0, -2) + "$$");
      pending = null;
    } else {
      pending += "\n" + line;
    }
  }
  if (pending !== null) out.push("$$" + pending.replace(/\n/g, " ") + "$$");
  return out.join("\n");
}

/**
 * @param {string} source
 * @returns {string}
 */
export function renderMarkdown(source) {
  const lines = joinDisplayMath(String(source || "").replace(/\r\n/g, "\n")).split("\n");
  const html = [];
  let list = null; // { ordered: bool, items: string[] }

  function flushList() {
    if (!list) return;
    const tag = list.ordered ? "ol" : "ul";
    html.push(
      `<${tag}>` +
        list.items.map((item) => `<li>${inlineMarkdown(item)}</li>`).join("") +
        `</${tag}>`,
    );
    list = null;
  }

  function cells(line) {
    return line.trim().slice(1, -1).split(/(?<!\\)\|/).map(s => inlineMarkdown(s.trim().replaceAll("\\|", "|")));
  }

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    if (raw.trimStart().startsWith("|") && /^\|(?:\s*:?-{3,}:?\s*\|)+$/.test((lines[i + 1] || "").trimStart())) {
      flushList();
      const headCells = cells(raw);
      const headers = headCells.map(c => `<th>${c}</th>`).join("");
      const rows = [];
      i++;
      while (lines[i + 1]?.trimStart().startsWith("|")) {
        const row = cells(lines[++i]);
        while (row.length < headCells.length) row.push("");
        if (row.length > headCells.length) row.length = headCells.length;
        rows.push("<tr>" + row.map(c => `<td>${c}</td>`).join("") + "</tr>");
      }
      html.push(`<div class="answer-table-scroll" role="region" aria-label="回答表格" tabindex="0"><table><thead><tr>${headers}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
      continue;
    }
    const line = raw.trimEnd();
    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    const ul = /^[-*]\s+(.+)$/.exec(line);
    const ol = /^(\d+)\.\s+(.+)$/.exec(line);

    if (heading) {
      flushList();
      const level = heading[1].length;
      html.push(`<h${level}>${inlineMarkdown(heading[2].trim())}</h${level}>`);
      continue;
    }
    if (ul) {
      if (!list || list.ordered) {
        flushList();
        list = { ordered: false, items: [] };
      }
      list.items.push(ul[1]);
      continue;
    }
    if (ol) {
      if (!list || !list.ordered) {
        flushList();
        list = { ordered: true, items: [] };
      }
      list.items.push(ol[2]);
      continue;
    }
    if (!line.trim()) {
      flushList();
      continue;
    }
    flushList();
    const formula = formulaHtml(line.trim());
    html.push(formula || `<p>${inlineMarkdown(line.trim())}</p>`);
  }
  flushList();
  return html.join("");
}
