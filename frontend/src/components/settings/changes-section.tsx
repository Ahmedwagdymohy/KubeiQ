"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { AutofixCard } from "@/components/settings/autofix-card";
import { QueryState, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Terminal } from "@/components/ui";
import { useProducts } from "@/hooks/use-products";
import { api } from "@/lib/api";

const RBAC =
  "kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-changes.yaml";

export function ChangesSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const setting = useQuery({ queryKey: ["settings", "changes"], queryFn: api.changesSetting });
  // Turning changes off while KubeiQ holds something in a cluster is confirmed first: it shows
  // what is held, and that KubeiQ gives it back as part of turning off (ADRs 0063 and 0065).
  const [confirming, setConfirming] = useState(false);
  const save = useMutation({
    mutationFn: api.saveChangesSetting,
    onSuccess: (value) => {
      setConfirming(false);
      queryClient.setQueryData(["settings", "changes"], value);
      queryClient.invalidateQueries({ queryKey: ["me"] });
      queryClient.invalidateQueries({ queryKey: ["audit"] });
      toast(value.enabled ? "Cluster changes are on" : "Cluster changes are off");
    },
  });
  const enabled = setting.data?.enabled ?? false;
  const held = setting.data?.held ?? [];
  const turn = (value: boolean) => {
    if (!value && held.length > 0) setConfirming(true);
    else save.mutate({ enabled: value });
  };
  const { has } = useProducts();
  const what = has("manager")
    ? "scale, restart, cordon and delete resources from Cluster Manager"
    : has("doctor")
      ? "apply the fixes Cluster Doctor finds"
      : "change a cluster. No product that does so is turned on now";

  return (
    <Section
      id="changes"
      title="Cluster Changes"
      description={`KubeiQ is read-only by default. Turn this on to let admins and project editors ${what}. Every change is confirmed and recorded in Activity`}
    >
      <QueryState query={setting} rows={2} title="This setting did not load" />
      <div className={`flex flex-col gap-4 ${setting.data ? "" : "hidden"}`}>
        <Switch
          checked={enabled}
          onChange={turn}
          label={enabled ? "Changes are on" : "Changes are off (read-only)"}
        />
        {confirming && (
          <div role="group" aria-label="Confirm turning cluster changes off" className="flex flex-col gap-3 rounded-lg bg-surface-2 p-4 text-sm">
            <p className="font-medium">KubeiQ gives back what it holds before changes go off</p>
            <p className="text-muted">
              Once changes are off KubeiQ writes nothing to any cluster, so it could not wake a sleeping namespace or take a change back. It does that now, as part of turning off:
            </p>
            <ul className="flex flex-col gap-1">
              {held.map((h) => (
                <li key={`${h.cluster_id}/${h.what}`}>{h.what}</li>
              ))}
            </ul>
            {save.error && (
              <>
                <p role="alert" className="text-danger">
                  {save.error.message}
                </p>
                <p className="text-muted">To restore these by hand, run:</p>
                <Terminal commands={held.flatMap((h) => h.restore)} />
              </>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <button type="button" disabled={save.isPending} onClick={() => save.mutate({ enabled: false })} className="h-9 rounded-lg border border-control px-3.5 text-sm font-medium transition-colors hover:bg-surface disabled:opacity-60">
                {save.error ? "Try Again" : "Restore and Turn Off"}
              </button>
              {save.error && (
                <button type="button" disabled={save.isPending} onClick={() => save.mutate({ enabled: false, force: true })} className="text-sm font-medium text-danger hover:underline">
                  Turn Off Anyway
                </button>
              )}
              <button
                type="button"
                disabled={save.isPending}
                onClick={() => {
                  setConfirming(false);
                  save.reset();
                }}
                className="text-sm font-medium text-muted hover:text-fg"
              >
                Cancel
              </button>
            </div>
          </div>
        )}
        {save.error && !confirming && <p className="text-sm text-danger">{save.error.message}</p>}
        {enabled && (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-muted">
              The cluster credentials KubeiQ uses also need permission to make these changes. For
              a KubeiQ service account, apply:
            </p>
            <Terminal commands={[RBAC]} />
          </div>
        )}
        {enabled && has("doctor") && <AutofixCard />}
      </div>
    </Section>
  );
}
