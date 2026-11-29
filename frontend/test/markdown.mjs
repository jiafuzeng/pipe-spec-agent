import assert from "node:assert/strict";
import { renderMarkdown } from "../src/markdown.js";

const html = renderMarkdown(
  "依据规程如下：\n\n- **编制目的**：结论。原文：「句。」\n\n- **适用范围**：结论。",
);
assert.match(html, /<p>依据规程如下：<\/p>/);
assert.match(html, /<ul>/);
assert.match(html, /<strong>编制目的<\/strong>/);
assert.match(html, /<strong>适用范围<\/strong>/);
assert.equal(renderMarkdown("<script>x</script>"), "<p>&lt;script&gt;x&lt;/script&gt;</p>");
const formula = renderMarkdown("S = (1/n)(ΣP_i1 + αΣP_i2) = 5.5（8.3.2-1）\n\nn = n1 + n2 = 2（8.3.2-3）");
assert.match(formula, /class="katex"/);
assert.equal(formula.match(/class="formula"/g).length, 2);
assert.match(formula, /8\.3\.2-3/);
assert.match(formula, /8\.3\.2-1/);
assert.doesNotMatch(formula, /<script>/);
const sweep = renderMarkdown("RI = 4.75 + 0.15×T。");
assert.match(sweep, /class="katex"/);
assert.doesNotMatch(sweep, /timesT|katex-error/);
assert.match(sweep, /×/);
const indented = renderMarkdown("说明：\n\n  | 方法 | 条款 |\n  | --- | --- |\n  | CCTV | 4.1.1 |");
assert.match(indented, /class="answer-table-scroll"/);
assert.match(indented, /<td>CCTV<\/td>/);
const padded = renderMarkdown("| 方法 | 条款 |\n| --- | --- |\n| CCTV |\n\n后续段落");
assert.match(padded, /<tr><td>CCTV<\/td><td><\/td><\/tr>/);
assert.match(padded, /<p>后续段落<\/p>/);
const latexBlock = renderMarkdown("$$R I = 0.7 \\times F + 0.1 \\times K$$");
assert.match(latexBlock, /class="katex"/);
assert.doesNotMatch(latexBlock, /\$\$/);
const latexInline = renderMarkdown("式中 $S_{max}$ 为管段的结构性缺陷参数。");
assert.match(latexInline, /class="katex"/);
assert.doesNotMatch(latexInline, /\$S_/);
const latexMultiline = renderMarkdown("$$\nS_{max} = \\lg(1 + x)\n$$");
assert.match(latexMultiline, /class="formula"/);
assert.doesNotMatch(latexMultiline, /\$\$/);
const bracketed = renderMarkdown("\\[RI = 4.75 + 0.15 \\times T\\]");
assert.match(bracketed, /class="formula"/);
console.log("markdown ok");
