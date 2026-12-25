"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useId, useState, type FormEvent, type ReactNode } from "react";

import { Dialog } from "@/components/dialog";
import { ChangeImpact } from "@/components/manager/change-impact";
import { RESTARTABLE, SCALABLE } from "@/components/manager/kinds";
import { input, primaryButton, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { useAccess } from "@/hooks/use-access";
import { useWorkspace } from "@/hooks/use-workspace";
import { api, type ClusterAction, type KindInfo, type KubeObject, type ObjectRef, type Permission } from "@/lib/api";

const button =
  "rounded-md border border-border px-3 py-1.5 text-sm text-fg transition-colors hover:bg-surface-2";

type Open = "scale" | "restart" | "delete" | "cordon" | "drain" | "trigger" | "suspend" | null;

/** On a cluster labelled production every change needs the cluster's name typed (ADR 0009). */
type Guard = { name: string; typed: string; setTyped: (value: string) => void } | null;
const ProductionGuard = createContext<Guard>(null);

export function ObjectActions({
  cluster,
  kind,
  objectRef,
  object,
  onDeleted,
}: {
  cluster: string;
  kind: KindInfo;
  objectRef: ObjectRef;
  object?: KubeObject["object"];
  onDeleted: () => void;
}) {
  const access = useAccess();
  const can = (permission: Permission) => access.can(permission, cluster, objectRef.namespace);
  const queryClient = useQueryClient();
  const [dialog, setDialog] = useState<Open>(null);
  const toast = useToast();
  const [typed, setTyped] = useState("");
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const info = clusters.data?.find((c) => c.id === cluster);
  const production = info?.labels?.some((l) => l.name === "production") ? info.name : null;
  const key = `${kind.group}/${kind.resource}`;
  const spec = (object?.spec ?? {}) as { replicas?: number; unschedulable?: boolean; suspend?: boolean };

  const run = useMutation({
    mutationFn: (body: Pick<ClusterAction, "action" | "replicas">) =>
      api.runAction({ ...objectRef, cluster_id: cluster, ...body, confirm: production ? typed : undefined }),
    onSuccess: (result, body) => {
      toast(result.message);
      setDialog(null);
      setTyped("");
      queryClient.invalidateQueries({ queryKey: ["manager"] });
      if (body.action === "delete") onDeleted();
    },
  });

  const isNode = key === "/nodes";
  const show = {
    scale: SCALABLE.has(key) && can("scale"),
    restart: RESTARTABLE.has(key) && can("restart"),
    cordon: isNode && can("cordon"),
    drain: isNode && can("drain"),
    trigger: key === "batch/cronjobs" && can("jobs"),
    suspend: (key === "batch/cronjobs" || key === "batch/jobs") && can("jobs"),
    delete: kind.verbs.includes("delete") && !isNode && can("delete"),
  };
  if (!Object.values(show).some(Boolean)) return null;
  const impact = (action: "delete" | "drain" | "scale" | "restart", replicas?: number) => (
    <ChangeImpact cluster={cluster} objectRef={objectRef} kind={kind.kind} action={action} replicas={replicas} />
  );

  return (
    <ProductionGuard.Provider value={production ? { name: production, typed, setTyped } : null}>
      <span className="mx-1 h-5 w-px bg-border" aria-hidden="true" />
      {show.scale && (
        <button type="button" className={button} onClick={() => setDialog("scale")}>
          Scale
        </button>
      )}
      {show.restart && (
        <button type="button" className={button} onClick={() => setDialog("restart")}>
          Restart
        </button>
      )}
      {show.cordon && (
        <button type="button" className={button} onClick={() => setDialog("cordon")}>
          {spec.unschedulable ? "Uncordon" : "Cordon"}
        </button>
      )}
      {show.drain && (
        <button type="button" className={button} onClick={() => setDialog("drain")}>
          Drain
        </button>
      )}
      {show.trigger && (
        <button type="button" className={button} onClick={() => setDialog("trigger")}>
          Run Now
        </button>
      )}
      {show.suspend && (
        <button type="button" className={button} onClick={() => setDialog("suspend")}>
          {spec.suspend ? "Resume" : "Suspend"}
        </button>
      )}
      {show.delete && (
        <button
          type="button"
          className={`${button} text-danger hover:border-danger/60`}
          onClick={() => setDialog("delete")}
        >
          Delete
        </button>
      )}

      {dialog === "scale" && (
        <ScaleDialog
          name={objectRef.name}
          current={spec.replicas ?? 1}
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={(replicas) => run.mutate({ action: "scale", replicas })}
          impact={(replicas) => impact("scale", replicas)}
        />
      )}
      {dialog === "restart" && (
        <Confirm
          title={`Restart ${objectRef.name}?`}
          body="Kubernetes replaces its pods, the same as kubectl rollout restart. This is recorded in the activity log."
          action="Restart"
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: "restart" })}
          impact={impact("restart")}
        />
      )}
      {dialog === "cordon" && (
        <Confirm
          title={`${spec.unschedulable ? "Uncordon" : "Cordon"} ${objectRef.name}?`}
          body={
            spec.unschedulable
              ? "New pods can be scheduled on this node again."
              : "No new pods will be scheduled on this node. Running pods keep running."
          }
          action={spec.unschedulable ? "Uncordon" : "Cordon"}
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: spec.unschedulable ? "uncordon" : "cordon" })}
        />
      )}
      {dialog === "drain" && (
        <Confirm
          title={`Drain ${objectRef.name}?`}
          body="The node is cordoned, then its pods are evicted so they move to other nodes. Disruption budgets are respected; DaemonSet and static pods stay. This is recorded in the activity log."
          action="Drain"
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: "drain" })}
          impact={impact("drain")}
        />
      )}
      {dialog === "trigger" && (
        <Confirm
          title={`Run ${objectRef.name} now?`}
          body="KubeiQ creates a Job from this CronJob's template, like kubectl create job --from. Its schedule does not change."
          action="Run Now"
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: "trigger" })}
        />
      )}
      {dialog === "suspend" && (
        <Confirm
          title={`${spec.suspend ? "Resume" : "Suspend"} ${objectRef.name}?`}
          body={
            spec.suspend
              ? "It runs again: CronJobs on their schedule, Jobs start their pods."
              : key === "batch/cronjobs"
                ? "No new Jobs start on its schedule until it is resumed. Running Jobs continue."
                : "Its running pods stop and no new ones start until it is resumed."
          }
          action={spec.suspend ? "Resume" : "Suspend"}
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: spec.suspend ? "resume" : "suspend" })}
        />
      )}
      {dialog === "delete" && (
        <DeleteDialog
          kind={kind.kind}
          name={objectRef.name}
          pending={run.isPending}
          error={run.error?.message}
          onCancel={() => setDialog(null)}
          onConfirm={() => run.mutate({ action: "delete" })}
          impact={impact("delete")}
        />
      )}
    </ProductionGuard.Provider>
  );
}

/** A change to confirm, on the app's one dialog. It waits while the change is being sent. */
function ActionDialog({
  title,
  pending,
  onCancel,
  onSubmit,
  initialFocus,
  children,
}: {
  /** A question: "Restart checkout?" */
  title: ReactNode;
  pending: boolean;
  onCancel: () => void;
  onSubmit: () => void;
  initialFocus?: string;
  children: ReactNode;
}) {
  const id = useId();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    onSubmit();
  };
  return (
    <Dialog
      labelledBy={id}
      onClose={onCancel}
      dismissable={!pending}
      initialFocus={initialFocus ?? "[data-cancel]"}
      className="m-auto w-[calc(100%-2rem)] max-w-lg max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-xl border border-border bg-bg p-5 shadow-overlay sm:mt-[6vh] sm:max-h-[86vh]"
    >
      <form onSubmit={submit} className="flex flex-col gap-4">
        <h2 id={id} className="break-words text-base font-semibold">
          {title}
        </h2>
        {children}
      </form>
    </Dialog>
  );
}

function Footer({
  action,
  danger = false,
  pending,
  disabled = false,
  error,
  onCancel,
}: {
  action: string;
  danger?: boolean;
  pending: boolean;
  disabled?: boolean;
  error?: string;
  onCancel: () => void;
}) {
  const guard = useContext(ProductionGuard);
  const blocked = Boolean(guard && guard.typed.trim() !== guard.name);
  return (
    <>
      {guard && (
        <label className="flex flex-col gap-1.5 rounded-lg bg-danger-soft p-3 text-sm">
          <span className="text-fg">
            This is a production cluster. Type <span className="font-mono">{guard.name}</span> to continue
          </span>
          <input
            className={input}
            value={guard.typed}
            onChange={(e) => guard.setTyped(e.target.value)}
            spellCheck={false}
            autoCapitalize="none"
            aria-label="Cluster name"
          />
        </label>
      )}
      {error && <p className="text-sm text-danger">{error}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" data-cancel className={secondaryButton} onClick={onCancel} disabled={pending}>
          Cancel
        </button>
        <button
          type="submit"
          disabled={pending || disabled || blocked}
          className={
            danger
              ? "inline-flex h-9 items-center justify-center rounded-lg bg-danger px-4 text-sm font-semibold text-accent-ink transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
              : primaryButton
          }
        >
          {pending ? "Working" : action}
        </button>
      </div>
    </>
  );
}

function Confirm({
  title,
  body,
  action,
  pending,
  error,
  onCancel,
  onConfirm,
  impact,
}: {
  title: string;
  body: string;
  action: string;
  pending: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: () => void;
  /** What the change affects, for the changes that stop or move pods. */
  impact?: ReactNode;
}) {
  return (
    <ActionDialog title={title} pending={pending} onCancel={onCancel} onSubmit={onConfirm}>
      <p className="text-sm text-muted">{body}</p>
      {impact}
      <Footer action={action} pending={pending} error={error} onCancel={onCancel} />
    </ActionDialog>
  );
}

function ScaleDialog({
  name,
  current,
  pending,
  error,
  onCancel,
  onConfirm,
  impact,
}: {
  name: string;
  current: number;
  pending: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: (replicas: number) => void;
  impact: (replicas: number) => ReactNode;
}) {
  const [replicas, setReplicas] = useState(String(current));
  const value = Number(replicas);
  const valid = replicas.trim() !== "" && Number.isInteger(value) && value >= 0 && value <= 1000;
  return (
    <ActionDialog title={`Scale ${name}?`} pending={pending} onCancel={onCancel} onSubmit={() => valid && onConfirm(value)} initialFocus="input">
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="text-muted">Replicas (now {current})</span>
        <input className={input} type="number" min={0} max={1000} value={replicas} onChange={(e) => setReplicas(e.target.value)} />
      </label>
      {valid && value !== current && impact(value)}
      <Footer action="Scale" pending={pending} disabled={!valid || value === current} error={error} onCancel={onCancel} />
    </ActionDialog>
  );
}

function DeleteDialog({
  kind,
  name,
  pending,
  error,
  onCancel,
  onConfirm,
  impact,
}: {
  kind: string;
  name: string;
  pending: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: () => void;
  impact: ReactNode;
}) {
  const [typed, setTyped] = useState("");
  // Settings › General can turn off typing the name; production clusters still ask (the guard).
  const mustType = useWorkspace().confirm_delete;
  const ok = !mustType || typed === name;
  return (
    <ActionDialog title={`Delete ${kind} ${name}?`} pending={pending} onCancel={onCancel} onSubmit={() => ok && onConfirm()} initialFocus={mustType ? "input" : undefined}>
      <p className="text-sm text-muted">This cannot be undone. If a controller owns it, Kubernetes may create it again.</p>
      {impact}
      {mustType && (
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="text-muted">
            Type <span className="font-mono text-fg">{name}</span> to confirm
          </span>
          <input className={input} value={typed} onChange={(e) => setTyped(e.target.value)} spellCheck={false} autoCapitalize="none" autoComplete="off" />
        </label>
      )}
      <Footer action="Delete" danger pending={pending} disabled={!ok} error={error} onCancel={onCancel} />
    </ActionDialog>
  );
}
