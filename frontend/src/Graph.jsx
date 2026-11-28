import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import { request } from "./api.js";
import dagre from "@dagrejs/dagre";
import "@xyflow/react/dist/style.css";

const NODE_W = 168;
const NODE_H = 56;

const titles = {
  main: "主图", retrieve: "条文问答", compare: "方案对比", compute: "计算推演",
  __start__: "开始", __end__: "结束", load_context: "加载会话与待办", recognize: "识别意图",
  dispatch: "路由与恢复", review: "检查结果与待办", publish: "发布答复",
  plan: "生成计划", collect: "并发收集证据", coverage: "检查覆盖",
  supplement: "定向补检", synthesize: "汇总与引用", visualize: "比较图表",
  schema: "获取审核规则", collect_parameters: "核对必填参数", verify_defects: "查表核对缺陷",
  calculate: "基准与情景计算", plot: "绘制曲线", report: "解释结果",
};

function layoutGraph(graph, direction = "TB") {
  const g = new dagre.graphlib.Graph().setDefaultEdgeLabel(() => ({}));
  g.setGraph({
    rankdir: direction,
    nodesep: 48,
    ranksep: 64,
    marginx: 24,
    marginy: 24,
  });

  const rawNodes = graph.nodes.map((id) => ({
    id,
    type: "topology",
    data: {title: titles[id] || id, name: id, kind: id.startsWith("__") ? "terminal" : "step"},
    position: { x: 0, y: 0 },
    sourcePosition: direction === "LR" ? "right" : "bottom",
    targetPosition: direction === "LR" ? "left" : "top",
  }));
  const rawEdges = graph.edges.map(([source, target], index) => ({
    id: `${source}->${target}-${index}`,
    source,
    target,
    type: "smoothstep",
    markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18, color: "#176954" },
    style: { stroke: "#176954", strokeWidth: 1.6 },
  }));

  rawNodes.forEach((node) => g.setNode(node.id, { width: NODE_W, height: NODE_H }));
  rawEdges.forEach((edge) => g.setEdge(edge.source, edge.target));
  dagre.layout(g);

  const nodes = rawNodes.map((node) => {
    const pos = g.node(node.id);
    return {
      ...node,
      position: {
        x: pos.x - NODE_W / 2,
        y: pos.y - NODE_H / 2,
      },
    };
  });
  return { nodes, edges: rawEdges };
}

function TopologyNode({ data, sourcePosition, targetPosition }) {
  return (
    <div className={"topo-node" + (data.kind === "terminal" ? " terminal" : "") + (data.lane ? " " + data.lane : "")}>
      <Handle type="target" position={targetPosition || Position.Top} className="topo-handle" />
      <strong>{data.title}</strong>
      <small>{data.note ? data.name + " · " + data.note : data.name}</small>
      <Handle type="source" position={sourcePosition || Position.Bottom} className="topo-handle" />
    </div>
  );
}

const nodeTypes = { topology: TopologyNode };

function FlowCanvas({ graph }) {
  const initial = useMemo(() => layoutGraph(graph, "TB"), [graph]);
  const [nodes, setNodes, onNodesChange] = useNodesState(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(initial.edges);

  const onLayout = useCallback(
    (direction) => {
      const next = layoutGraph(graph, direction);
      setNodes(next.nodes);
      setEdges(next.edges);
    },
    [graph, setNodes, setEdges],
  );

  return (
    <div className="topo-canvas">
      <div className="topo-toolbar">
        <button type="button" onClick={() => onLayout("TB")}>
          纵向排布
        </button>
        <button type="button" onClick={() => onLayout("LR")}>
          横向排布
        </button>
      </div>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        fitView
        fitViewOptions={{ padding: 0.16 }}
        minZoom={0.35}
        maxZoom={1.6}
        nodesDraggable
        nodesConnectable={false}
        elementsSelectable
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={18} color="#d7e4dc" />
        <MiniMap
          pannable
          zoomable
          nodeColor={(node) =>
            node.data?.kind === "terminal" ? "#176954" : "#ffffff"
          }
        />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

export function Graph() {
  const [graphs, setGraphs] = useState(null);
  const [active, setActive] = useState("main");
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    request("/api/v1/workflow/graphs").then(data => {
      if (live) setGraphs(data);
    }).catch(() => { if (live) setError("流程图暂时无法加载"); });
    return () => { live = false; };
  }, []);
  if (!graphs) return <p role="status">{error || "正在加载流程图…"}</p>;
  return (
    <figure className="graph topology">
      <label>查看流程 <select value={active} onChange={e => setActive(e.target.value)}>
        {Object.keys(graphs).map(name => <option key={name} value={name}>{titles[name]}</option>)}
      </select></label>
      <ReactFlowProvider key={active}>
        <FlowCanvas graph={graphs[active]} />
      </ReactFlowProvider>
    </figure>
  );
}
