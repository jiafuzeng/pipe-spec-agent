# Pipe Spec Agent · 管道规程工作台

基于《CJJ 181—2012》的排水管道规程问答工作台。支持文档导入与自动发布、混合检索、带原文引用的流式问答，以及独立 MCP 提供的 RI / MI 计算和图表数据。React 前端负责渲染表格、曲线和选型图。

## 服务器部署 · HTTP 80

适用于 Ubuntu / Debian。需要 Python 3.11、Node.js 22.12 或以上、npm、curl 和 Nginx。以 root 登录服务器，在项目根目录执行：

```bash
cd /root/pipe-spec-agent
apt-get update && apt-get install -y nginx
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

已有虚拟环境和依赖时，可以跳过对应的安装命令。如果 pip 安装时因 `/tmp` 空间不足失败，可为本次安装指定磁盘上的临时目录：

```bash
mkdir -p "$HOME/.cache/pip-tmp"
TMPDIR="$HOME/.cache/pip-tmp" .venv/bin/python -m pip install -r requirements.txt
```

根据下文配置项目根目录的 `.env`，再将 `YOUR_SERVER_IP` 换成浏览器实际访问的服务器 IPv4 地址或域名：

```bash
bash serve.sh deploy YOUR_SERVER_IP
```

脚本根据锁文件安装前端依赖并构建 `frontend/dist`，使用项目的 `.venv/bin/python` 启动 MCP 和 API，安装并重载 [Nginx 站点配置](deploy/nginx.conf)，最后经 Nginx 检查首页和会话 API。成功后访问 `http://服务器IP/` 或对应域名。API 直接读取项目内的构建产物，无需复制到 `/var/www`。Nginx 监听 80，API 和 MCP 分别监听本机的 8000 和 8001，问答 SSE 通过 `/api/` 转发。若浏览器无法连接，检查云安全组及服务器防火墙的 TCP 80 入站规则。

工作台包含文档删除入口；符合发布条件的索引构建完成后会自动发布。外部访问请通过受控入口或限制来源地址。

### 部署脚本用法

| 命令 | 用途 |
| --- | --- |
| `bash serve.sh deploy YOUR_SERVER_IP` | 首次部署或重新发布前端及 Nginx 配置，构建后重启脚本管理的应用进程 |
| `bash serve.sh status` | 查看前端、API 和 MCP 的运行状态 |
| `bash serve.sh start` | 启动前端、API 和 MCP（使用已部署的 Nginx 静态前端时只启动 API 和 MCP） |
| `bash serve.sh stop` | 停止前端、API 和 MCP |
| `bash serve.sh restart` | 重启前端、API 和 MCP（使用已部署的 Nginx 静态前端时重建前端并重启 API 和 MCP） |
| `SERVE_FRONTEND=0 bash serve.sh start` | 使用已有 `frontend/dist` 启动服务器上的 API 和 MCP |

本地开发时，`start` 默认启动 Vite、API 和 MCP；Ubuntu 服务器部署后，`start`/`restart` 会根据 Nginx 配置自动使用 `frontend/dist`，管理 API 和 MCP。仅修改前端且依赖未变化时，在项目根目录执行 `npm --prefix frontend run build` 后刷新浏览器。若端口已被手动启动的进程占用，先在原终端停止对应进程。

### 查看日志与检查服务

```bash
tail -n 100 -F logs/services/api.log logs/services/mcp.log
tail -n 100 -F /var/log/nginx/access.log /var/log/nginx/error.log
journalctl -u nginx -n 100 --no-pager
```

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8001/health
curl -fsSI -H 'Host: YOUR_SERVER_IP' http://127.0.0.1/
curl -fsS -H 'Host: YOUR_SERVER_IP' http://127.0.0.1/api/v1/sessions
```

若 Nginx 本机检查返回 404，先确认 `Host` 与部署时传给脚本的地址相同，再用 `nginx -T` 确认 `pipe-spec-agent` 站点已加载。

## 本地开发

配置 `.env` 并安装 Python 依赖后，在项目根目录执行：

```bash
npm --prefix frontend ci --include=dev --include=optional
bash serve.sh start
```

打开 [前端工作台](http://127.0.0.1:5173/) 或 [API 文档](http://127.0.0.1:8000/docs)。Vite 把 `/api/` 转发到本机 API，开发日志在 `logs/services/frontend.log`。使用 Cursor 时也可在「运行和调试」中选择「启动工作台」。

容器方式可执行 `docker compose --profile mcp up --build`，从本机 5173 端口访问前端。独立运行 MCP 可在项目根目录执行 `.venv/bin/python -m pipe_assessment_mcp`，API 通过 `MCP_URL` 指定计算服务。

## 配置与知识库

项目从根目录的 `.env` 或进程环境变量读取配置。密钥保存在服务器环境中。

| 配置 | 用途 |
| --- | --- |
| `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY` | 向量模型固定为 `text-embedding-3-small`，默认接口为 `https://api.agicto.cn/v1`。若 `CHAT_BASE_URL` 与向量接口地址相同，可复用 `CHAT_API_KEY` |
| `RERANKER_BASE_URL`、`RERANKER_API_KEY`、`RERANKER_MODEL` | 远程重排可使用 `qwen3-rerank`。未配置远程地址时，可通过 `RERANKER_MODEL` 指定本地 CrossEncoder |
| `CHAT_BASE_URL`、`CHAT_API_KEY`、`CHAT_MODEL` | 配置 Agent 使用的聊天模型。接口地址包含 `/v1` |
| `KNOWLEDGE_DIR`、`LANGGRAPH_DB`、`MCP_DATA_DIR` | 默认分别为 `data/knowledge`、`data/agent/langgraph.sqlite`、`data/mcp` |

1. 在「导入文档」页上传 [规程 PDF](docs/CJJ%20181-2012%20城镇排水管道检测与评估技术规程.pdf)，选择切片策略并提交构建。需要时可关联 DocMind 解析产物。
2. 符合项目来源和向量模型配置的索引会在构建完成后自动发布；服务器启动时也会自动发布符合条件的旧待发布索引。**正式问答只使用已发布的规程索引。**
3. 更换向量模型后，用当前模型重建索引，再运行 RAG 和 Agent 评测。来源或模型配置不符合发布条件的索引会显示阻止原因，不会参与问答。

计算规则单独审核。已复核的规则放在 `pipe_assessment_mcp/rules/published/`，流程见 [规则说明](pipe_assessment_mcp/rules/README.md)。`RULE_FIXTURE=1` 仅用于评测夹具。MCP 离线时，文档导入与规程检索仍可使用。

## 评测与工程入口

```bash
AGENT_MODEL_ENABLED=0 .venv/bin/python -m pytest -q
npm --prefix frontend test
.venv/bin/python -m ragEval.retrieval --output ragEval/hybrid_scores.json
.venv/bin/python -m agentEval
```

RAG 评测默认使用已发布索引，可用 `--hybrid-job JOB_ID` 对指定的已构建索引做离线评测。Agent 评测以 [九题标准答案](agentEval/gold_answers.json) 为基准，报告写入 `agentEval/last_report.json`。对比不同模型时，请先确认报告使用的索引版本。

- `app/server/routes/` 提供 HTTP 接口，`app/agent/graph.py` 和 `app/agent/workflow/` 管理 Agent 工作流。
- `app/knowledge/` 管理文档、索引、召回和重排，`pipe_assessment_mcp/` 提供独立计算服务。
- `frontend/src/` 是 React 工作台源码，`frontend/dist/` 是构建产物。
- 备份时停止应用进程，并保存知识库目录、LangGraph SQLite 数据库和 MCP 数据目录。
