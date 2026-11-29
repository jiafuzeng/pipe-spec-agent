# Pipe Spec Agent · 管道规程工作台

当前实现提供知识库导入与审核、条款检索、SSE 对话和独立 MCP 服务。唯一可发布的知识源由规程 PDF 的 SHA-256 锁定。生产计算规则默认未发布；评测用 `RULE_FIXTURE=1` + `agentEval/fixtures/rules/`。正式包经双审后放入 `pipe_assessment_mcp/rules/published/`（流程见 `specs/04-development/rule-dual-review.md`）。

## 本地运行

使用 Python 3.11，项目目录内执行：

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e ./pipe_assessment_mcp
.venv/bin/python -m pipe_assessment_mcp
```

计算 MCP 独立进程：提供 Schema、查分、RI·MI 和结构化图表数据，**不含**条文检索。检索在 API 进程内完成；MCP 离线时导入与条文问答仍可用。

MCP 是独立进程。修改 `pipe_assessment_mcp/` 后，在 MCP 终端停止并重新启动。API 的热重载只覆盖 `app/`，不会更新 MCP 的工具列表。

另开两个终端，分别运行 API 和前端：

```sh
.venv/bin/uvicorn main:app --port 8000 --reload --reload-dir app
```

```sh
cd frontend
npm install
npm run dev
```

浏览器打开 http://127.0.0.1:5173。8000 只提供接口，不提供页面。前端开发服务器把 `/api` 转到 8000。

在 Cursor 的「运行和调试」里选择「启动工作台」，会按上面三个进程一起启动，并在前端就绪后打开浏览器。单独调试时可分别选择 MCP、API 或前端。

容器入口为 `docker compose --profile mcp up --build`，Compose 从项目 .env 读取配置；容器里同样打开 http://127.0.0.1:5173，API 映射在 8000。

- Embedding 使用 `OLLAMA_BASE_URL` 上的 bge-m3，请求为 `POST /api/embed`，正文是 `{"model":"bge-m3","input":"..."}`。OLLAMA_MODEL_VERSION 记录模型版本。DashScope 使用 DASHSCOPE_API_KEY 和 DASHSCOPE_MODEL_VERSION。
- 远程重排在后端 .env 配置 RERANKER_BASE_URL、RERANKER_MODEL=qwen3-rerank 和 RERANKER_API_KEY，使用 POST /rerank。未指定远程地址时，RERANKER_MODEL 支持本地 CrossEncoder。证据筛选使用 CHAT_BASE_URL（含 /v1）、CHAT_MODEL=qwen3.8-flash、CHAT_API_KEY。两个进程从 .env 或服务端环境变量读取配置。
- 导入演示选择 docs 下的 PDF。可在页面关联已有 DocMind JSON/Markdown。本地标准 PDF 会按 SHA 复用仓库样本，其他 PDF 缺少解析产物时调用 DocMind。
- 查看机制和验收接口可访问 http://127.0.0.1:8000/docs。未审核索引不可用于问答。没有证据时走固定拒答，依赖服务失败时单独报告错误。
- KNOWLEDGE_DIR 默认 data/knowledge。停止 API 与 MCP 后整体备份或恢复该目录，包括原文、解析产物、SQLite、Chroma。中断的构建在 API 重启时标为失败，可重新提交原始输入。API 使用单 worker。会话、管段、已确认参数、工具步骤和事件保存在 AGENT_DB（默认 data/agent/app.sqlite）。重启后继续待追问任务，重放中断回合时复用计算幂等键。
- 页面为单机演示管理员设计，审核与删除入口仅应绑定本机或通过受控入口访问。

## Ubuntu / Debian 服务器手动部署（HTTP 80）

在服务器的 `/root/pipe-spec-agent` 安装 Python 项目依赖与 Node.js，配置项目根目录的 `.env`，然后以 root 执行。把 `YOUR_SERVER_IP` 换成实际访问的服务器 IPv4 地址或域名。

```sh
cd /root/pipe-spec-agent
apt-get update && apt-get install -y nginx
bash serve.sh deploy YOUR_SERVER_IP
```

脚本使用本项目的 `.venv/bin/python` 启动 MCP 和 API。API 直接提供项目内 `frontend/dist` 的静态文件，Nginx 将页面和 `/api/` 转发到本机 API，并保留 SSE 流式输出。浏览器访问 `http://服务器IP/`，服务器入站需允许 TCP 80。公网部署时应通过受控入口访问管理页面。

```sh
bash serve.sh status
bash serve.sh stop
SERVE_FRONTEND=0 bash serve.sh start
```

`stop` 只停止脚本管理的应用进程。仅更新前端时，执行 `npm --prefix frontend run build` 后刷新页面。Nginx 配置更新后，再执行一次 `deploy`。若已有手动启动的进程占用 8000 或 8001，先在原终端停止它们。

## 前端

工作台是独立的 React 19 应用，源码在 `frontend/src`，由 Vite 构建。API 镜像不包含页面。使用问答和导入时打开前端地址。

| 页面 | Spec | 主要交互 |
| --- | --- | --- |
| 规程问答 | `04-development/` knowledge / agent-dialogue / calculation-mcp / web-demo | 九题入口、逐轮 SSE、确认参数、展开 MCP 记录、跳转引用原页、下载曲线和点值 |
| 导入文档 | `04-development/rag-ingestion-v1.md`、WEB-07/08 | 上传原文，选择切片和模型，预览后提交同一组配置 |

修改页面后执行：

```sh
cd frontend
npm install
npm test
npm run build
```

构建产物在 `frontend/dist`，由前端容器的 nginx 提供，并把 `/api` 转到 API。浏览器保存会话标识，刷新后从 API 恢复消息与事件。

## 验证

```sh
python -m rag.manifest
python -m unittest discover -s tests -v
```

manifest 输出原文和解析产物哈希、52 页 DocMind 来源清单、章节/条款定位和待核验状态。集成测试使用仓库 PDF、真实 LlamaIndex 和持久化 Chroma，embedding 使用测试替身。测试目录使用临时数据，不发布实际规程。

## 尚待验收

未发布 RI/MI 或缺陷分值规则，Web 对计算请求返回核验状态。指数计算器能按已批准字段、权重和分档处理已确认因子；题 9 双缺陷推导的正式包验收、九题现场答卷、真实规则曲线与现场截图仍待完成。文档审核由演示管理员逐项核对，排序阈值与模型选择还需人工标注集评测。

## 工程入口与验证

HTTP 路由位于 `app/server/routes/`，主图在 `app/agent/graph.py` 装配，主图节点和各业务分支位于 `app/agent/workflow/`，管段状态与事件存储位于 `app/agent/store.py`。知识库注册与文档来源位于 `app/knowledge/`，切片、召回和重排位于 `app/rag/`。后端通过 `app/integrations/mcp_client.py` 调用独立计算服务、代读图表。

单独部署 MCP 可在其目录执行 `pip install .` 后运行 `pipe-assessment-mcp`，或用该目录作为 Docker 构建上下文。外部计算服务的地址通过后端 `MCP_URL` 指定。只启动问答应用和前端时执行 `docker compose up --build`。备份时还需保存 Agent 的 SQLite 文件和 MCP 自己的结果目录。表格、指标曲线和选型图均由前端渲染，历史图片仍可通过原资源接口读取。

执行 `.venv/bin/python -m agentEval`，按 `agentEval/gold_answers.json` 的九题标准答案检查回答是否覆盖要点。报告可通过 `GET /api/v1/evaluations/agent` 读取。生产计算仍依赖经双人审核的规则包。设置 `AGENT_MODEL_ENABLED=0` 可禁用模型辅助意图和槽位抽取，证据复核单独由 `EVIDENCE_LLM_VERIFY` 控制。
