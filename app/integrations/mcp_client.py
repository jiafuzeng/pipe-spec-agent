import asyncio
from app import settings
import json
from uuid import uuid4


async def call_tool(name, args):
    """Invoke the separately deployed Streamable HTTP service."""
    url = settings.MCP_URL
    if url == "offline":
        raise ConnectionError("MCP offline")

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    import httpx

    async with (
        asyncio.timeout(settings.MCP_TIMEOUT),
        httpx.AsyncClient(
            headers=settings.MCP_HEADERS, timeout=settings.MCP_TIMEOUT
        ) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            if result.isError:
                raise RuntimeError("工具执行失败")
            return result.structuredContent or json.loads(result.content[0].text)


async def fetch_artifact(resource_id):
    import httpx
    from fastapi import HTTPException

    url = settings.MCP_URL
    base = url.rstrip("/").removesuffix("/mcp")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                base + "/artifacts/" + resource_id, headers=settings.MCP_HEADERS
            )
            if response.status_code == 404:
                raise HTTPException(404, "资源不存在")
            response.raise_for_status()
            return response.content, response.headers.get("content-type", "image/png")
    except httpx.HTTPError as exc:
        raise HTTPException(503, "图表服务不可用") from exc


def _param_text(params):
    shown = [
        f"{key}={params[key]}"
        for key in ("F", "K", "E", "T", "D", "soil")
        if isinstance(params, dict) and key in params
    ]
    return "，".join(shown)


def _working(name, args):
    if name == "get_calculation_schema":
        return f"正在读取 {args.get('calculation_type', '')} 计算规则"
    if name == "lookup_defect_score":
        return f"正在核对缺陷分值：{args.get('defect')}，等级 {args.get('grade')}"
    if name == "suggest_ri_sweep_baseline":
        return "正在按规则选取演示参数"
    if name == "calculate_index":
        detail = _param_text(args.get("parameters"))
        kind = args.get("calculation_type") or "指标"
        return f"正在计算 {kind}" + (f"（{detail}）" if detail else "")
    if name == "plot_curve":
        axis = args.get("x_axis") or args.get("axis") or ""
        count = len(args.get("result_ids") or [])
        return f"正在绘制 {args.get('y_axis') or '指标'} 随 {axis} 变化的曲线（{count} 个点）"
    if name == "plot_comparison":
        return f"正在整理对比表（{len(args.get('entries') or [])} 格）"
    if name == "search_clauses":
        return f"正在检索条款「{args.get('query', '')}」"
    return f"正在调用 {name}"


def _finished(name, args, output):
    if output.get("error"):
        return output.get("message") or output.get("reason") or output.get("error")
    if name == "get_calculation_schema":
        mode = {"published": "已发布规则", "fixture": "评测夹具", "worksheet": "待审规则"}.get(
            output.get("rule_mode"), output.get("status") or "规则"
        )
        soils = (output.get("alternate_inputs") or {}).get("soil_columns") or []
        extra = f"，可核对 {len(soils)} 个土质列" if soils else ""
        return f"已读取 {output.get('calculation_type')} 规则（{mode}）{extra}"
    if name == "lookup_defect_score":
        row = output.get("row") or {}
        return f"{args.get('defect')} 等级 {args.get('grade')}，分值 {row.get('score')}"
    if name == "calculate_index":
        params = output.get("parameters") or args.get("parameters") or {}
        where = _param_text(params)
        return (
            f"{output.get('calculation_type')} = {output.get('value')}"
            + (f"（{where}）" if where else "")
            + f"，等级 {output.get('grade')}"
        )
    if name == "plot_curve":
        points = output.get("points") or []
        if len(points) >= 2:
            return (
                f"曲线已生成：{output.get('x_axis')} {points[0][0]}→{points[-1][0]}，"
                f"{output.get('y_axis')} {points[0][1]}→{points[-1][1]}"
            )
        return "曲线已生成"
    if name == "plot_comparison":
        return f"对比表已生成（{len(output.get('entries') or [])} 格）"
    if name == "search_clauses":
        return output.get("message") or "检索完成"
    return "完成"


async def invoke(name, args, caller=call_tool):
    from app.agent.tools import emit

    for attempt in (1, 2):
        progress_id = uuid4().hex
        retry = "，第 2 次尝试" if attempt == 2 else ""
        emit("plan_step", dict(progress_id=progress_id, text=_working(name, args) + retry))
        try:
            output = await caller(name, args)
            if not isinstance(output, dict):
                raise ValueError("MCP 返回格式无效")
        except Exception:
            output = {"error": "TOOL_UNAVAILABLE", "message": "工具超时或不可用"}
        status = "failed" if "error" in output else "succeeded"
        emit(
            "tool_call",
            dict(
                progress_id=progress_id,
                tool=name,
                inputs=args,
                output=output,
                via="mcp",
                attempt=attempt,
                outcome=status,
                summary=_finished(name, args, output),
            ),
            status,
        )
        if output.get("error") != "TOOL_UNAVAILABLE":
            break
    return output
