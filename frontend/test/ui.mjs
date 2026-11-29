import { Window } from "happy-dom";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
const window = new Window({
  url: "http://localhost",
  settings: { enableJavaScriptEvaluation: true },
});
const html = readFileSync("dist/index.html", "utf8");
window.document.body.innerHTML = '<div id="root"></div>';
let messages = [];
let documents = [];
let approved = false;
let modelAvailable = false;
const chunks = [
  {
    text: "测试条款",
    metadata: {
      clause_no: "1.0.1",
      page_pdf: 2,
      original_filename: "test.pdf",
      edition: "CJJ 181-2012",
      section_path: "总则",
      content_type: "normative_text",
      source_hash: "abc123",
      docmind_layout_ids: "layout-1",
    },
  },
];
let agentProgress = {
  status: "idle",
  active: false,
  index: 0,
  total: 9,
  id: "",
  title: "",
  phase: "",
  finished: [],
};
let runPolls = 0;
let ragProgress = {
  status: "idle",
  active: false,
  index: 0,
  total: 30,
  id: "",
  title: "",
  phase: "",
  finished: [],
};
let ragPolls = 0;
let ragFailNext = false;
window.fetch = async (url, opts = {}) => {
  if (url.includes("/evaluations/agent/standards")) {
    return Response.json(JSON.parse(readFileSync("../agentEval/gold_answers.json", "utf8")));
  }
  if (url.includes("/evaluations/agent/runs")) {
    agentProgress = {
      status: "running",
      active: true,
      index: 1,
      total: 9,
      id: "SPEC-01",
      title: "编制目的与适用范围",
      phase: "第 1 轮",
      finished: [],
    };
    runPolls = 0;
    return Response.json(agentProgress);
  }
  if (url.includes("/evaluations/agent/progress")) {
    if (agentProgress.status === "running") {
      runPolls += 1;
      if (runPolls === 2) {
        agentProgress = {
          status: "running",
          active: true,
          index: 2,
          total: 9,
          id: "SPEC-02",
          title: "三种检测的定义与适用差异",
          phase: "第 1 轮",
          finished: [{
            id: "SPEC-01",
            passed: false,
            turns: [{
              index: 0,
              passed: false,
              answer: "新写出的编制目的",
              missing: ["附属构筑物"],
              forbidden: [],
              chart_failure: "",
            }],
          }],
        };
      } else if (runPolls > 2) {
        agentProgress = {
          ...agentProgress,
          status: "done",
          active: false,
          index: 9,
          phase: "评测完成",
        };
      }
    }
    return Response.json(agentProgress);
  }
  if (url.includes("/evaluations/agent")) {
    return Response.json({
      dataset: "gold_answers",
      agent_entry: "test",
      summary: { passed: 1, total: 9, coverage: 0.2 },
      results: [{
        id: "SPEC-01",
        passed: false,
        missing: ["附属构筑物"],
        turns: [{ index: 0, passed: false, answer: "只写了编制目的", missing: ["附属构筑物"], forbidden: [], chart_failure: "" }],
      }],
    });
  }
  if (url.includes("/evaluations/rag/runs")) {
    if (ragFailNext) {
      ragFailNext = false;
      ragProgress = {
        status: "failed",
        active: false,
        error: "服务器缺少重排器配置",
        finished: [],
      };
      return Response.json(ragProgress);
    }
    ragProgress = {
      status: "running",
      active: true,
      index: 1,
      total: 30,
      id: "RAG-01",
      title: "编制目的与适用范围",
      phase: "正在检索",
      finished: [],
    };
    ragPolls = 0;
    return Response.json(ragProgress);
  }
  if (url.includes("/evaluations/rag/progress")) {
    if (ragProgress.status === "running") {
      ragPolls += 1;
      if (ragPolls === 2) {
        ragProgress = {
          status: "running",
          active: true,
          index: 2,
          total: 30,
          id: "RAG-02",
          title: "三种检测的定义",
          phase: "正在检索",
          finished: [{
            id: "RAG-01",
            query: "新检索到的编制目的",
            score: 100,
            evidence_score: 100,
            matches: [{ clause: "1.0.1", page_pdf: 7, quote: "制定本规程", rank: 1, citation_rank: 1 }],
            top5: [{ id: "h1", clause: "1.0.1", page: 7, quote: "制定本规程" }],
          }],
        };
      } else if (ragPolls > 2) {
        ragProgress = { ...ragProgress, status: "done", active: false, phase: "评测完成" };
      }
    }
    return Response.json(ragProgress);
  }
  if (url.includes("/evaluations/rag")) return Response.json(JSON.parse(readFileSync("../ragEval/hybrid_scores.json", "utf8")));
  if (url.endsWith("/limits"))
    return Response.json({
      chunk_strategies: [
        "按版面结构",
        "按句子",
        "按 Token",
        "按 Markdown 标题",
        "句子窗口",
        "层次",
        "语义",
        "语义双合并",
      ].map((label, i) => ({
        id: ["structure", "sentence", "token", "markdown", "sentence_window", "hierarchical", "semantic", "semantic_merge"][i],
        label,
      })),
    });
  if (url.endsWith("embedding-profiles"))
    return Response.json([
      { profile_id: "openai:text-embedding-3-small", available: modelAvailable, dimension: 1536, health_status: "请检查向量模型服务" },
    ]);
  if (url === "/api/v1/sessions") return Response.json(opts.method === "POST" ? { session_id: "trial" } : []);
  if (url === "/api/v1/sessions/trial") return Response.json({subjects: {}, messages: []});
  if (url.endsWith("/turns")) {
    const body = JSON.parse(opts.body);
    assert.equal(body.subject_id, "default");
    messages.push(body.message);
    return new Response(
      'event: plan_step\ndata: {"text":"检索条款"}\n\nevent: evidence\ndata: {"clause_no":"2.1.2","quote":"2.1.2 声纳检测 sonar inspection  \\n\\n定义原文。"}\n\nevent: chart\ndata: {"chart_type":"line","x_axis":"K","y_axis":"RI","points":[[0,3.65],[3,3.95],[6,4.25],[10,4.65]],"guides":[{"value":"4","label":"Ⅱ/Ⅲ"}],"fixed_parameters_summary":"演示参数 F = 5，E = 3，T = 0"}\n\nevent: chart\ndata: {"chart_type":"selection","entries":[{"topic":"条件A","dimension":"方案","text":"选择B"}]}\n\nevent: chart\ndata: {"chart_type":"table","entries":[{"topic":"测试","dimension":"测试维度","text":"<原文>"}]}\n\nevent: answer\ndata: {"text":"测试回答\\n2.1.2 声纳检测 sonar inspection \\n\\n定义原文。（2.1.2）\\n| 方法 | 条款 |\\n| --- | --- |\\n| CCTV | 4.1.1 |","format":"markdown","blocks":[{"type":"markdown","text":"测试回答\\n2.1.2 声纳检测 sonar inspection \\n\\n定义原文。（2.1.2）"},{"type":"table","columns":["方法","条款"],"rows":[["CCTV（2.1.2）","4.1.1"]]}]}\n\n',
    );
  }
  if (opts.method === "DELETE" && url.includes("/documents/")) {
    documents.forEach((row) => {
      row.state = "deleted";
    });
    return Response.json({ status: "deleted" });
  }
  if (url.endsWith("/documents")) return Response.json(documents);
  if (url.endsWith("/imports/preview"))
    return Response.json({ total: chunks.length, chunks });
  if (url.endsWith("/imports")) {
    documents = [
      {
        id: "job1",
        source: "sha",
        created: "test",
        state: "built_pending_review",
        count: 1,
        config: {
          original_filename: "document.md",
          edition: "CJJ 181-2012",
          index_version: "v1",
          chunk_strategy: "structure",
          chunk_size: 512,
          chunk_overlap: 64,
        },
      },
    ];
    return Response.json({ job_id: "job1" });
  }
  if (url.includes("/chunks?")) return Response.json(chunks);
  if (url.includes("/approve?")) {
    assert.equal(new URL(url, "http://localhost").searchParams.get("actor"), "test-reviewer");
    assert.ok(url.includes("confirmed=true"));
    approved = true;
    documents[0].state = "active_approved";
    return Response.json({ status: "active_approved" });
  }
  throw Error("unexpected " + url);
};
window.TextDecoderStream = TextDecoderStream;
// An HTTP deployment on a server IP cannot rely on secure-context APIs.
Object.defineProperty(window.crypto, "randomUUID", { value: undefined });
const entry = html.match(/<script[^>]+src="(\/assets\/[^"]+)"/)[1];
window.eval(readFileSync("dist" + entry, "utf8"));
const tick = () => new Promise((r) => setTimeout(r, 30));
await tick();
const doc = window.document;
assert.equal(doc.querySelectorAll(".examples button").length, 9);
doc.querySelectorAll(".examples button")[7].click();
await tick();
assert.match(doc.querySelector("textarea").value, /修复指数/);
assert.equal(messages.length, 0);
doc.querySelector(".composer .primary").click();
for (let i = 0; i < 40 && !doc.querySelector(".reply"); i++) await tick();
assert.equal(messages.length, 1);
assert.match(doc.querySelector(".reply").textContent, /测试回答/);
assert.doesNotMatch(doc.querySelector(".reply-md").textContent, /（2\.1\.2）/);
assert.match(doc.querySelector(".citation").textContent, /2\.1\.2/);
assert.equal(doc.querySelector(".answer-table-scroll th[scope=col]").textContent, "方法");
assert.equal(doc.querySelector(".reply td").textContent, "CCTV（2.1.2）");
assert.equal(doc.querySelectorAll(".answer-chart svg circle").length, 4);
assert.match(doc.querySelector(".answer-chart figcaption").textContent, /F = 5，E = 3，T = 0/);
assert.match(doc.querySelector(".answer-chart svg").textContent, /Ⅱ\/Ⅲ · RI = 4/);
assert.match(doc.querySelector(".selection-chart").textContent, /条件A→选择B/);
assert.match(doc.querySelector(".turn").textContent, /<原文>/);
assert.equal(doc.querySelector(".turn img"), null);
if (!doc.querySelector(".think-body")) { doc.querySelector(".think-label").click(); await tick(); }
assert.match(doc.querySelector(".think").textContent, /检索条款/);
window.location.hash = "import";
window.dispatchEvent(new window.Event("hashchange"));
await tick();
assert.equal(doc.querySelector("[name=source_file]").closest("[hidden]"), null);
assert.equal(doc.querySelector("[name=docmind_json]"), null);
assert.equal(doc.querySelector("[name=docmind_markdown]"), null);
assert.equal(doc.querySelector("a[href='#tasks']"), null);
assert.equal([...doc.querySelectorAll("nav a")].some((a) => a.textContent.includes("文档与审核")), false);
window.location.hash = "import";
window.dispatchEvent(new window.Event("hashchange"));
await tick();
const form = doc.querySelector("input[name=source_file]").form;
const file = new window.File(["test"], "test.pdf", { type: "application/pdf" });
const transfer = new window.DataTransfer();
transfer.items.add(file);
form.elements.source_file.files = transfer.files;
form.elements.source_file.dispatchEvent(
  new window.Event("change", { bubbles: true }),
);
await tick();
assert.equal(
  form.querySelector("[name='chunking.strategy']").options.length,
  8,
);
assert.equal(form.querySelector("[value=build]").disabled, true);
form.requestSubmit(form.querySelector("[value=preview]"));
await tick();
assert.match(doc.querySelector(".chunks").textContent, /1.0.1/);
assert.match(doc.querySelector(".chunks").textContent, /原文第 2 页/);
assert.match(doc.querySelector("main").textContent, /共 1 条/);
assert.doesNotMatch(
  doc.querySelector(".chunks").textContent,
  /SHA-256|uniqueId|文档标题|版次|印刷页|pageNum/,
);
assert.match(doc.querySelector(".chunks").textContent, /原文文件/);
assert.match(doc.querySelector(".chunks").textContent, /章节/);
assert.match(doc.querySelector(".chunks").textContent, /原文页码/);
assert.match(doc.querySelector(".chunks").textContent, /条款/);
assert.match(doc.querySelector(".chunks").textContent, /内容类型/);
assert.match(doc.querySelector(".chunks").textContent, /正文/);
assert.match(doc.querySelector(".chunks").textContent, /test\.pdf/);
assert.equal(form.querySelector("[value=build]").disabled, true);
assert.match(form.querySelector('[role=status]').textContent, /请检查向量模型服务/);
modelAvailable = true;
form.querySelector(".actions button[type=button]").click();
await tick();
assert.equal(form.querySelector("[value=build]").disabled, false);
form.requestSubmit(form.querySelector("[value=build]"));
await tick();
assert.match(doc.querySelector("main").textContent, /导入任务已提交/);
assert.match(doc.querySelector("main").textContent, /job1/);
await tick();
assert.match(doc.querySelector(".indexed").textContent, /document\.md/);
window.confirm = () => true;
const review = doc.querySelector(".indexed details");
review.querySelector("button").click();
await tick();
assert.match(review.querySelector(".chunks").textContent, /测试条款/);
const actor = review.querySelector("input");
const inputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
inputSetter.call(actor, "test-reviewer");
actor.dispatchEvent(new window.Event("input", { bubbles:true }));
await tick();
[...review.querySelectorAll("button")].find((b) => b.textContent.includes("确认审核")).click();
await tick();
assert.equal(approved, true);
doc.querySelector(".indexed .danger").click();
await tick();
assert.match(doc.querySelector("main").textContent, /还没有可删除的向量/);
assert.equal(documents[0].state, "deleted");
assert.equal(doc.querySelector(".review"), null);
console.log(
  "PASS: React navigation, nine questions, SSE, import preview and task creation",
);
window.location.hash = "ragEval";
window.dispatchEvent(new window.Event("hashchange"));
for (let i = 0; i < 20 && doc.querySelectorAll(".eval-case").length < 30; i++) await tick();
assert.match(doc.querySelector(".eval-page").textContent, /多路召回 \+ 相关性重排/);
assert.equal(doc.querySelector("option[value=bm25]"), null);
assert.equal(doc.querySelectorAll(".eval-case").length, 30);
assert.match(doc.querySelector(".eval-case").textContent, /正文 100 分 · 引用 100 分/);
assert.match(doc.querySelector(".eval-case").textContent, /通过/);
doc.querySelector(".eval-case").open = true;
await tick();
assert.ok(doc.querySelector(".eval-case .eval-pane.standard"));
assert.match(doc.querySelector(".eval-case .eval-pane.standard").textContent, /标注依据/);
assert.match(doc.querySelector(".eval-case .eval-pane.result").textContent, /检索结果/);
[...doc.querySelectorAll("button")].find((b) => b.textContent.includes("刷新报告")).click();
for (let i = 0; i < 30 && !doc.querySelector(".eval-progress"); i++) await tick();
assert.match(doc.querySelector(".eval-progress").textContent, /已完成 0 \/ 30/);
assert.match(doc.querySelector(".eval-progress").textContent, /正在评测第 1 题 编制目的与适用范围/);
assert.equal(doc.querySelectorAll(".eval-case").length, 1);
assert.match(doc.querySelector(".eval-case").textContent, /进行中/);
assert.match(doc.querySelector(".eval-case").textContent, /正在检索这一题/);
await new Promise((r) => setTimeout(r, 1200));
await tick();
assert.equal(doc.querySelectorAll(".eval-case").length, 2);
assert.match(doc.querySelector(".eval-case").textContent, /进行中/);
assert.match(doc.querySelectorAll(".eval-case")[1].textContent, /新检索到的编制目的/);
await new Promise((r) => setTimeout(r, 1200));
await tick();
assert.equal(doc.querySelector(".eval-progress"), null);
assert.equal(doc.querySelectorAll(".eval-case").length, 30);
const filter = doc.querySelector("[aria-label=筛选评测题目]");
filter.value = "outside";
filter.dispatchEvent(new window.Event("change", { bubbles: true }));
await tick();
assert.equal(doc.querySelectorAll(".eval-case").length, 2);
assert.match(doc.querySelector(".eval-case").textContent, /库外题 · 不计分/);
ragFailNext = true;
[...doc.querySelectorAll("button")].find((b) => b.textContent.includes("刷新报告")).click();
for (let i = 0; i < 30 && !doc.querySelector(".warning"); i++) await tick();
assert.match(doc.querySelector(".warning").textContent, /服务器缺少重排器配置/);
assert.equal(doc.querySelectorAll(".eval-case").length, 0);
window.location.hash = "agentEval";
window.dispatchEvent(new window.Event("hashchange"));
for (let i = 0; i < 20 && doc.querySelectorAll(".gold-case").length < 9; i++) await tick();
assert.equal(doc.querySelectorAll(".gold-case").length, 9);
assert.match(doc.querySelector(".eval-page").textContent, /任务书九题标准答案/);
assert.match(doc.querySelector(".eval-page").textContent, /6\.25/);
assert.match(doc.querySelector(".eval-page").textContent, /粉砂层/);
doc.querySelector(".gold-case").open = true;
await tick();
assert.match(doc.querySelector(".gold-case .eval-pane.standard .reply-md").textContent, /加强城镇排水管道检测管理/);
assert.ok(doc.querySelector(".gold-case .eval-pane.result.fail"));
assert.match(doc.querySelector(".gold-case .eval-pane.result").textContent, /只写了编制目的/);
assert.ok(doc.querySelector(".gold-case .fail-miss"));
assert.match(doc.querySelector(".gold-case").textContent, /未覆盖：附属构筑物/);
assert.doesNotMatch(doc.querySelector(".eval-page").textContent, /合约执行结果|工具次数/);
[...doc.querySelectorAll("button")].find((b) => b.textContent.includes("重新评测")).click();
for (let i = 0; i < 30 && !doc.querySelector(".eval-progress"); i++) await tick();
assert.match(doc.querySelector(".eval-progress").textContent, /已完成 0 \/ 9/);
assert.match(doc.querySelector(".eval-progress").textContent, /正在评测第 1 题 编制目的与适用范围/);
assert.match(doc.querySelector(".eval-progress").textContent, /第 1 轮/);
assert.equal(doc.querySelectorAll(".gold-case").length, 1);
assert.match(doc.querySelector(".gold-case").textContent, /进行中/);
assert.doesNotMatch(doc.querySelector(".gold-case .eval-pane.result").textContent, /只写了编制目的/);
assert.match(doc.querySelector(".gold-case .eval-pane.result").textContent, /还没有系统结果/);
assert.equal(doc.querySelector(".pagehead button").disabled, true);
await new Promise((r) => setTimeout(r, 1200));
await tick();
assert.equal(doc.querySelectorAll(".gold-case").length, 2);
assert.match(doc.querySelector(".gold-case").textContent, /进行中/);
assert.match(doc.querySelectorAll(".gold-case")[1].querySelector(".eval-pane.result").textContent, /新写出的编制目的/);
await new Promise((r) => setTimeout(r, 1200));
await tick();
assert.equal(doc.querySelector(".eval-progress"), null);
assert.equal(doc.querySelectorAll(".gold-case").length, 9);
assert.match(doc.querySelector(".eval-metrics").textContent, /1 \/ 9/);
await window.happyDOM.abort();
await window.close();
