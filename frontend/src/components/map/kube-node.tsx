/*
 * Copyright 2025 The Kubernetes Authors
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * Modified by the KubeiQ Authors: adapted from Headlamp's resourceMap/nodes/KubeObjectNode.tsx
 * and GroupNode.tsx. Rewritten with Tailwind and KubeiQ tokens; status comes from KubeiQ's
 * detectors; no hover glance or activity drawer. Groups by namespace, node and app label have their own card. With the Network layer on, the second line says what protects the traffic. The badge uses the accent-ink token and nodes
 * show the app's focus ring. Folded cards show their pods as a strip of dots.
 */
"use client";

import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { memo } from "react";

import { KubeIcon, kindLabel } from "@/components/map/kube-icon";
import { useMapSelection } from "@/components/map/map-context";
import { CoverageLabel } from "@/components/shared/coverage";
import type { MapNode, MapStatus } from "@/lib/api";
import { coverageLine } from "@/lib/network";
import { countsOf, forEachNode, getMainNode, podsLabel, statusOf, type GraphNode, type PodStrip } from "@/lib/map/graph";
import type { FlowNodeData } from "@/lib/map/layout";

const TONE: Record<MapStatus, string> = {
  healthy: "text-healthy",
  warning: "text-warning",
  error: "text-danger",
};

const hidden = { opacity: 0, pointerEvents: "none" as const };

function Badge({ status, count }: { status: MapStatus; count?: number }) {
  if (status === "healthy") return null;
  return (
    <span
      className={`absolute -right-2 -top-2 flex h-5 min-w-5 items-center justify-center rounded-full border-2 border-bg px-1 text-[11px] font-bold leading-none text-accent-ink ${
        status === "error" ? "bg-danger" : "bg-warning"
      }`}
    >
      {count ?? "!"}
    </span>
  );
}

/** As in `Dot`: a diamond is broken, a square needs attention, a circle is healthy. */
const POD: Record<MapStatus, string> = {
  healthy: "rounded-full bg-healthy",
  warning: "rounded-[2px] bg-warning",
  error: "rotate-45 rounded-[1px] bg-danger",
};

/** One dot per pod, the ones with problems first, and how many did not fit. */
function Pods({ strip }: { strip: PodStrip }) {
  const label = podsLabel(strip);
  return (
    <span role="img" aria-label={label} title={label} className="mt-1 flex h-2.5 items-center gap-1">
      {strip.dots.map((status, i) => (
        <span key={i} className={`h-2 w-2 shrink-0 ${POD[status]}`} />
      ))}
      {strip.more > 0 && <span className="ml-0.5 whitespace-nowrap text-[11px] leading-none tabular-nums text-subtle">+{strip.more.toLocaleString()}</span>}
    </span>
  );
}

/** The icon kind and the name of a card: its resource, its main resource, or what its group stands for. */
function titleOf(node: GraphNode): { kind: string; name: string } | null {
  const main = node.resource ?? getMainNode(node.nodes ?? [])?.resource ?? getMainNode(node.nodes?.[0]?.nodes ?? [])?.resource;
  if (!node.group) return main ? { kind: main.kind, name: main.name } : null;
  const kind = { namespace: "Namespace", node: "Node", instance: main?.kind ?? "Deployment" }[node.group.by];
  return { kind, name: node.group.label };
}

function resourcesOf(graph: GraphNode): MapNode[] {
  const found: MapNode[] = [];
  forEachNode(graph, (n) => {
    if (n.resource) found.push(n.resource);
  });
  return found;
}

/** The line under the name: the kind, and how much a group holds. */
function subtitleOf(node: GraphNode, kind: string | undefined, objects: number): string {
  if (node.group?.by === "node") return `${objects} ${objects === 1 ? "pod" : "pods"}`;
  if (node.group) return `${objects} objects${node.group.namespace ? ` in ${node.group.namespace}` : ""}`;
  return `${kind ? kindLabel(kind) : ""}${objects > 1 ? ` and ${objects - 1} more` : ""}`;
}

export const KubeNode = memo(function KubeNode({ id, data }: NodeProps<Node<FlowNodeData>>) {
  const { selectedId, select, coverage } = useMapSelection();
  const node = data.node;
  const selected = selectedId === id;

  // Expanded group: a frame around its children, labelled with its main resource.
  if (node.nodes && !node.collapsed) {
    const title = titleOf(node);
    if (node.id === "root") return null;
    return (
      <div className="h-full w-full rounded-xl border border-border bg-surface/50">
        <button
          type="button"
          onClick={() => select(id)}
          className="flex items-center gap-2 px-3 py-2.5 text-sm font-medium text-muted hover:text-fg"
        >
          {title && <KubeIcon kind={title.kind} size={18} className={TONE[statusOf(node)]} />}
          {title?.name}
          {node.group?.namespace && <span className="font-normal text-subtle">in {node.group.namespace}</span>}
        </button>
      </div>
    );
  }

  const title = titleOf(node);
  const status = statusOf(node);
  const { objects: size, problems } = countsOf(node);
  const network = coverage && coverageLine(resourcesOf(node), coverage);
  // An app's icon has its main object's colour; a namespace or a node has no state of its own.
  const tone = node.group ? status : (node.resource ?? getMainNode(node.nodes ?? [])?.resource)?.status;

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => select(id)}
      aria-pressed={selected}
      onKeyDown={(e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        select(id);
      }}
      className="group relative h-full w-full cursor-pointer rounded-[10px]"
    >
      {/* Stacked cards behind a collapsed group, as in Headlamp. */}
      {size > 2 && <span className="absolute inset-0 translate-x-[9px] translate-y-[9px] rounded-[10px] border border-border bg-bg" />}
      {size > 1 && <span className="absolute inset-0 translate-x-[5px] translate-y-[5px] rounded-[10px] border border-border bg-bg" />}
      <div
        className={`relative flex h-full w-full items-center gap-3 rounded-[10px] border bg-bg px-3 transition-colors ${
          selected
            ? "border-accent"
            : status === "error"
              ? "border-danger/50 group-hover:border-danger"
              : "border-border group-hover:border-fg/30"
        }`}
      >
        <Handle type="target" position={Position.Left} style={hidden} isConnectable={false} />
        {title && <KubeIcon kind={title.kind} size={34} className={TONE[tone ?? "healthy"]} />}
        <span className="flex min-w-0 flex-col">
          <span className="-mb-0.5 line-clamp-2 break-all pb-0.5 text-sm font-medium leading-tight text-fg" title={title?.name}>
            {title?.name}
          </span>
          {network ? (
            <CoverageLabel {...network} className="text-xs" />
          ) : (
            <span className="truncate text-xs text-subtle">{subtitleOf(node, title?.kind, size)}</span>
          )}
          {data.pods && <Pods strip={data.pods} />}
        </span>
        <Handle type="source" position={Position.Right} style={hidden} isConnectable={false} />
      </div>
      <Badge status={status} count={node.nodes && problems > 0 ? problems : undefined} />
    </div>
  );
});
