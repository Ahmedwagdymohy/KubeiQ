"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { CheckAndAdd, IdentityStep, ScopeCard, useSaveCloud } from "@/components/settings/cloud-parts";
import { Step } from "@/components/settings/cluster-parts";
import { Field, input } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Terminal } from "@/components/ui";
import { api, type AksScope, type AksSettings, type Cluster } from "@/lib/api";

const scopesOf = (settings: AksSettings | undefined): AksScope[] =>
  (settings?.scopes ?? []).map(({ subscription_id, client_id }) => ({ subscription_id, client_id }));

/** An Azure subscription under "Where clusters come from". */
export function AksSubscriptionCard({
  scope,
  settings,
  clusters,
}: {
  scope: AksSettings["scopes"][number];
  settings: AksSettings;
  clusters: Cluster[];
}) {
  const save = useSaveCloud("aks", api.putAks);
  const { subscription_id, client_id } = scope;
  const check = useMutation({ mutationFn: () => api.checkAks({ subscription_id, client_id }) });
  return (
    <ScopeCard
      title={subscription_id}
      kind={client_id ? `Azure subscription, with identity ${client_id}` : "Azure subscription"}
      what="Subscription"
      tool="az"
      cloud="Azure"
      error={scope.error}
      clusters={clusters}
      skipped={scope.skipped}
      check={check}
      removing={save.isPending}
      onRemove={(callbacks) =>
        save.mutate(scopesOf(settings).filter((s) => s.subscription_id !== subscription_id), callbacks)
      }
    />
  );
}

/** Add AKS clusters with the managed identity of the server KubeiQ runs on: no key stored. */
export function AksPanel() {
  const aks = useQuery({ queryKey: ["settings", "aks"], queryFn: api.aks });
  const save = useSaveCloud("aks", api.putAks);
  const check = useMutation({ mutationFn: api.checkAks });
  const toast = useToast();
  const identity = aks.data?.identity;
  // The VM's subscription is usually the clusters' subscription too: start from it.
  const [typed, setTyped] = useState<string | null>(null);
  const [client, setClient] = useState("");
  const subscription = (typed ?? identity?.subscription_id ?? "").trim().toLowerCase();
  const several = Boolean(identity?.error?.includes("several managed identities"));
  const body: AksScope = { subscription_id: subscription, client_id: client.trim().toLowerCase() || null };
  const ready = Boolean(identity?.principal_id && !identity.error);
  const checked = check.variables;

  return (
    <form
      className="flex flex-col gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate([...scopesOf(aks.data).filter((s) => s.subscription_id !== subscription), body], {
          onSuccess: () => {
            setTyped("");
            toast(`Added ${subscription}`);
          },
        });
      }}
    >
      <Step n={1} title="Your Subscription">
        <Field label="Subscription ID" hint="The Azure subscription with your AKS clusters. KubeiQ finds every cluster in it, and new ones as they appear">
          <input
            className={input}
            value={typed ?? identity?.subscription_id ?? ""}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="00000000-0000-0000-0000-000000000000"
            spellCheck={false}
            autoCapitalize="off"
          />
        </Field>
      </Step>

      <IdentityStep
        title="Managed Identity"
        query={aks}
        ready={ready || (several && Boolean(client.trim()))}
        who={identity?.name ?? identity?.principal_id ?? null}
        error={identity?.error ?? null}
      >
        {ready && <p className="text-[13px] text-muted">Nothing to do here: KubeiQ uses this identity</p>}
        {several && (
          <Field label="Client ID" hint="Azure shows it on the managed identity's page">
            <input
              className={input}
              value={client}
              onChange={(e) => setClient(e.target.value)}
              placeholder="00000000-0000-0000-0000-000000000000"
              spellCheck={false}
              autoCapitalize="off"
            />
          </Field>
        )}
        {(identity?.commands.length ?? 0) > 0 && (
          <>
            <Terminal commands={identity?.commands ?? []} />
            <p className="text-[13px] text-subtle">
              Run this in Cloud Shell or where the az command line is signed in, then open this page again. The VM
              keeps running
            </p>
          </>
        )}
      </IdentityStep>

      <CheckAndAdd
        what="Subscription"
        tool="az"
        ready={Boolean(subscription) && (!several || Boolean(client.trim()))}
        check={check}
        result={
          checked?.subscription_id === body.subscription_id && checked.client_id === body.client_id
            ? check.data
            : undefined
        }
        onCheck={() => check.mutate(body)}
        save={save}
      />
    </form>
  );
}
