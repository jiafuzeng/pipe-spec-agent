export const examples = [
  "CJJ 181—2012 的编制目的与适用范围是什么？",
  "CCTV、QV、声纳三种检测方式的官方术语定义分别是什么？各自的适用条件有何差异？",
  "管道结构性缺陷与功能性缺陷的普查周期分别是多久？哪些情形下应缩短检测周期？",
  "从适用管径与水位条件、可识别缺陷类型、检测效率与安全风险、对现场配合的要求四个维度，列表对比 CCTV、QV、声纳、人工下井、潜水五种检测方式，并给出选择结论。",
  "声纳检测为何不能单独作为结构性缺陷的判定依据？检查井检测应安排在管道检测之前还是之后？检查井的核心检查项目有哪些？",
  "场景分析与方案规划：某 DN800 混凝土污水管，埋深约 4.5 m，管内水位约 60%，积泥较厚，位于城市次干道，现场不具备停水降水条件。请 Agent 自主规划检测方案：先判断信息是否充分并追问缺失条件，再给出推荐的检测方式与设备组合、检测顺序、安全措施及选择理由，均标注规程依据。",
  "说明 RI 的计算公式及地区重要性参数 K 的取值分档；在此基础上固定其余参数，令 K 分别取 0、3、6、10，调用计算工具与绘图工具，输出 RI 随 K 变化的曲线图，并解释曲线走势的工程含义。",
  "帮我算一下这条管道的修复指数 RI。",
  "DN1200 混凝土管道，位于城市主干道（K=6），管龄 35 年，土质为流砂；管段存在 2 处重度错口（单处分值 5），缺陷纵向间距 1.2 m，无其他缺陷。\n（1）计算 S、Smax、F 与 RI，判定修复等级并给出处置建议，注明各参数取值与公式的规程依据。\n（2）在其余条件不变的前提下，令土质参数 T 分别取 0、6、8、10，计算多组 RI，调用绘图工具输出 RI 随 T 变化的曲线，并解释土质条件对修复决策的影响。",
];
export const api = "/api/v1/knowledge";
export const offline = location.protocol === "file:";
export function listSessions() {
  return request("/api/v1/sessions");
}
export function renameSession(id, title) {
  return request("/api/v1/sessions/" + id, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
}
export async function deleteSession(id) {
  const response = await fetch("/api/v1/sessions/" + id, { method: "DELETE" });
  if (!response.ok) throw new Error("删除失败（" + response.status + "）");
}
function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function request(path, options = {}) {
  const method = String(options.method || "GET").toUpperCase();
  const tries = method === "GET" || method === "HEAD" ? 5 : 1;
  let last;
  for (let i = 0; i < tries; i++) {
    try {
      const response = await fetch(path, options);
      if (response.ok) return response.json();
      const error = await response.json().catch(() => ({}));
      last = new Error(
        typeof error.detail === "string"
          ? error.detail
          : "请求失败（" + response.status + "）",
      );
      if (response.status < 500) throw last;
    } catch (error) {
      last = error instanceof Error ? error : new Error("请求失败");
      if (i === tries - 1) throw last;
    }
    await wait(350 * (i + 1));
  }
  throw last;
}
export async function streamTurn(
  session,
  message,
  onEvent,
  subject = "default",
  signal,
) {
  const res = await fetch("/api/v1/sessions/" + session + "/turns", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, subject_id: subject }),
    signal,
  });
  if (res.status === 404) return false;
  if (!res.ok) throw new Error("问答请求失败（" + res.status + "）");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let runId;
  let lastId = -1;
  let finished = false;
  function deliver(type, data) {
    if (Number.isInteger(data.event_id)) {
      if (data.event_id <= lastId) return;
      lastId = data.event_id;
    }
    runId = data.run_id || runId;
    onEvent({ type, data });
    finished = type === "error" || (type === "answer" && !data.partial);
  }
  async function replay() {
    if (!runId || signal?.aborted) return;
    const path = "/api/v1/runs/" + encodeURIComponent(runId) + "/events?after_event_id=" + lastId;
    const response = await fetch(path, { signal });
    if (!response.ok) return;
    for (const data of (await response.json()).events) deliver(data.type, data);
  }
  try {
    let pending = reader.read();
    while (!finished) {
      let timer;
      let chunk;
      try {
        // Keep the same pending read while checking the persisted event stream.
        chunk = runId ? await Promise.race([
          pending,
          new Promise((resolve) => { timer = setTimeout(resolve, 5000); }),
        ]) : await pending;
      } finally {
        clearTimeout(timer);
      }
      if (!chunk) {
        await replay().catch(() => {});
        continue;
      }
      buffer += (chunk.value || "").replaceAll("\r", "");
      let end;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const lines = buffer.slice(0, end).split("\n");
        buffer = buffer.slice(end + 2);
        const type = lines.find((line) => line.startsWith("event:"));
        const data = lines.find((line) => line.startsWith("data:"));
        if (type && data) deliver(type.slice(6).trim(), JSON.parse(data.slice(5)));
      }
      if (finished) break;
      if (chunk.done) throw new Error("连接已中断，可重新打开本次会话查看结果。");
      pending = reader.read();
    }
  } catch (error) {
    if (signal?.aborted) throw error;
    await replay();
    if (!finished) throw error;
  } finally {
    void reader.cancel().catch(() => {});
  }
  return true;
}
export const states = {
  queued: "排队中",
  parsing: "解析中",
  chunking: "切片中",
  embedding: "向量化中",
  built_pending_review: "自动发布中",
  active_approved: "已发布",
  superseded: "历史版本",
  failed: "失败",
  deleted: "已删除",
};
