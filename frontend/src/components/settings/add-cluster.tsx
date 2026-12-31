"use client";

import { useState } from "react";

import { AGENT_UNTRIED, AgentPanel } from "@/components/settings/agent-panel";
import { CLOUD_METHOD, CloudPanel, useClouds } from "@/components/settings/cloud-connect";
import { ConnectPanel } from "@/components/settings/connect-panel";
import { Preview } from "@/components/ui";
import { useMe } from "@/hooks/use-me";

function Choice({
  selected,
  onSelect,
  title,
  text,
  badge,
  untried,
}: {
  selected: boolean;
  onSelect: () => void;
  title: string;
  text: string;
  badge?: string;
  /** What of this way has not run on the real thing yet: see `Preview`. */
  untried?: string;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={`flex flex-col gap-1 rounded-lg border px-4 py-3 text-left transition-colors ${
        selected ? "border-accent bg-accent/5" : "border-border bg-bg hover:border-subtle"
      }`}
    >
      <span className="flex items-center gap-2 text-sm font-medium">
        {title}
        {badge && <span className="rounded-full bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-muted">{badge}</span>}
        {untried && <Preview untried={untried} />}
      </span>
      <span className="text-[13px] text-muted">{text}</span>
    </button>
  );
}

/** The ways to connect a first cluster. `onAdded` gets the name of an added kubeconfig. */
export function AddCluster({
  onAdded,
  title = "Add a Cluster",
}: {
  onAdded: (kubeconfig?: string) => void;
  title?: string;
}) {
  const { available } = useClouds();
  const hosted = useMe().data?.hosted;
  const [method, setMethod] = useState<"kubeconfig" | "cloud" | "agent" | null>(null);
  return (
    <div className="flex flex-col gap-3">
      <h2 className="text-sm font-medium">{title}</h2>
      <div role="radiogroup" aria-label="How to connect" className={`grid gap-3 ${hosted ? "sm:grid-cols-2" : "sm:grid-cols-3"}`}>
        <Choice
          selected={method === "agent"}
          onSelect={() => setMethod("agent")}
          title="Agent"
          text={
            hosted
              ? "Any cluster, private ones too: an agent in the cluster connects out to KubeiQ. Nothing is opened"
              : "For private clusters KubeiQ cannot reach: an agent in the cluster connects out to KubeiQ"
          }
          badge={hosted ? "Recommended" : undefined}
          untried={AGENT_UNTRIED}
        />
        <Choice
          selected={method === "kubeconfig"}
          onSelect={() => setMethod("kubeconfig")}
          title={hosted ? "Command" : "Kubeconfig"}
          text={
            hosted
              ? "For clusters with a public API server. One command gives KubeiQ read-only access"
              : "Any cluster: GKE, EKS, AKS, minikube, kind or your own. One command gives KubeiQ read-only access"
          }
        />
        {!hosted && (
          <Choice
            selected={method === "cloud"}
            onSelect={() => setMethod("cloud")}
            title={CLOUD_METHOD.title}
            text={CLOUD_METHOD.text}
            badge={available ? "Available here" : undefined}
          />
        )}
      </div>
      {method === "kubeconfig" && <ConnectPanel onConnected={onAdded} onClose={() => setMethod(null)} />}
      {method === "cloud" && <CloudPanel />}
      {method === "agent" && <AgentPanel onDone={() => onAdded()} />}
    </div>
  );
}
