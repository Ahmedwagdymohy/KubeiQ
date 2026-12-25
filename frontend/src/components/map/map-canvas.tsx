"use client";

import "@xyflow/react/dist/base.css";

import {
  Background,
  BackgroundVariant,
  Controls,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import { useEffect, useRef, useState } from "react";

import { KubeEdge } from "@/components/map/kube-edge";
import { KubeNode } from "@/components/map/kube-node";
import { useMapSelection } from "@/components/map/map-context";
import { ErrorState } from "@/components/states";
import type { GraphNode } from "@/lib/map/graph";
import { layoutGraph, type FlowEdgeData, type FlowNodeData } from "@/lib/map/layout";

const nodeTypes = { kube: KubeNode };
const edgeTypes = { kube: KubeEdge };

const FIT = { padding: 0.12, maxZoom: 1.1 };

/** A request to bring one node to the middle of the view. A new `n` asks again for the same node. */
export type Centre = { id: string; n: number };

type Props = {
  graph: GraphNode;
  /** Changes when what is drawn changes (a status, a new pod): nodes update where they are. */
  layoutKey: string;
  /** Changes when the set of things on the map changes (cluster, namespace, a filter): fit the view. */
  fitKey: string;
  centre: Centre | null;
};

type Flow = {
  nodes: Node<FlowNodeData>[];
  edges: Edge<FlowEdgeData>[];
  version: number;
  fitKey: string;
  failed: boolean;
};

function Canvas({ graph, layoutKey, fitKey, centre }: Props) {
  const { select } = useMapSelection();
  const { fitView } = useReactFlow();
  const box = useRef<HTMLDivElement>(null);
  const [flow, setFlow] = useState<Flow>({ nodes: [], edges: [], version: 0, fitKey: "", failed: false });
  // What the view was last fitted to and the last centre request answered. A refresh that only
  // changes statuses matches both, so zoom and pan stay where the user left them.
  const fitted = useRef<string | null>(null);
  const centred = useRef(0);

  // Re-run the (expensive) ELK layout only when the graph's shape or statuses change. The React
  // Flow instance stays mounted: nodes with the same id are updated in place.
  useEffect(() => {
    let cancelled = false;
    const rect = box.current?.getBoundingClientRect();
    const ratio = rect && rect.height > 0 ? rect.width / rect.height : 1.6;
    layoutGraph(graph, ratio)
      .then((result) => {
        if (!cancelled) setFlow((current) => ({ ...result, version: current.version + 1, fitKey, failed: false }));
      })
      .catch(() => {
        if (!cancelled) setFlow((current) => ({ ...current, failed: true }));
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- layoutKey captures graph changes
  }, [layoutKey]);

  useEffect(() => {
    if (flow.version === 0) return;
    const wanted = centre && centred.current !== centre.n && flow.nodes.some((n) => n.id === centre.id) ? centre : null;
    if (wanted) {
      // Asked for one object (a link from Cluster Manager, a row in the details): centre on it.
      const first = fitted.current === null;
      centred.current = wanted.n;
      fitted.current = flow.fitKey;
      void fitView({ nodes: [{ id: wanted.id }], maxZoom: 1, padding: 0.4, duration: first ? 0 : 250 });
    } else if (fitted.current !== flow.fitKey) {
      const first = fitted.current === null;
      fitted.current = flow.fitKey;
      void fitView({ ...FIT, duration: first ? 0 : 200 });
    }
  }, [flow, centre, fitView]);

  return (
    <div ref={box} className="kube-map h-full w-full">
      {flow.failed && flow.version === 0 ? (
        <ErrorState title="The map could not be drawn" className="h-full" />
      ) : (
        <ReactFlow
          nodes={flow.nodes}
          edges={flow.edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          nodesDraggable={false}
          nodesConnectable={false}
          nodesFocusable={false}
          edgesFocusable={false}
          onlyRenderVisibleElements={flow.nodes.length > 200}
          deleteKeyCode={null}
          selectionKeyCode={null}
          multiSelectionKeyCode={null}
          minZoom={0.1}
          maxZoom={2}
          proOptions={{ hideAttribution: true }}
          onPaneClick={() => select(null)}
        >
          <Background variant={BackgroundVariant.Dots} gap={24} size={1.5} color="var(--border)" />
          <Controls showInteractive={false} position="bottom-left" />
        </ReactFlow>
      )}
    </div>
  );
}

export function MapCanvas(props: Props) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}
