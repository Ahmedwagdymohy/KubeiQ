"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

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
  const save = useMutation({
    mutationFn: api.saveChangesSetting,
    onSuccess: (value) => {
      queryClient.setQueryData(["settings", "changes"], value);
      queryClient.invalidateQueries({ queryKey: ["me"] });
      queryClient.invalidateQueries({ queryKey: ["audit"] });
      toast(value.enabled ? "Cluster changes are on" : "Cluster changes are off");
    },
  });
  const enabled = setting.data?.enabled ?? false;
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
          onChange={(value) => save.mutate(value)}
          label={enabled ? "Changes are on" : "Changes are off (read-only)"}
        />
        {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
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
