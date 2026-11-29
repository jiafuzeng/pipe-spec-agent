# agentEval

验证集只有 `gold_answers.json`：任务书九题的标准答案。执行器调用与 Web 相同的入口，按标准答案里的要点判断实际回答是否覆盖。

```bash
.venv/bin/python -m agentEval
```

报告写到 `agentEval/last_report.json`，页面通过 `GET /api/v1/evaluations/agent` 读取。标准答案本身由 `GET /api/v1/evaluations/agent/standards` 提供。

命令行和网页使用同一套评分逻辑。每轮按最终回答（含缺参追问）和实际返回的图表评分。中间草稿、检索片段和工具调用日志不计分。覆盖率的分母包含全部预定轮次的必答要点和图表检查，执行失败的题目仍计入统计。
