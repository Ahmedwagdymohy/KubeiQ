"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { CheckAndAdd, IdentityStep, ScopeCard, useSaveCloud } from "@/components/settings/cloud-parts";
import { Step } from "@/components/settings/cluster-parts";
import { Field, input } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Terminal } from "@/components/ui";
import { api, type Cluster, type EksScope, type EksSettings } from "@/lib/api";

/** Suggestions only: any region AWS has works. */
const REGIONS = [
  "us-east-1", "us-east-2", "us-west-1", "us-west-2", "ca-central-1", "sa-east-1",
  "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1", "eu-north-1", "eu-south-1",
  "me-south-1", "me-central-1", "af-south-1", "il-central-1",
  "ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1", "ap-northeast-2", "ap-east-1",
];

const scopesOf = (settings: EksSettings | undefined): EksScope[] =>
  (settings?.scopes ?? []).map(({ region, role_arn }) => ({ region, role_arn }));
const same = (a: EksScope, b: EksScope) => a.region === b.region && a.role_arn === b.role_arn;

/** An AWS region under "Where clusters come from". */
export function EksRegionCard({
  scope,
  settings,
  clusters,
}: {
  scope: EksSettings["scopes"][number];
  settings: EksSettings;
  clusters: Cluster[];
}) {
  const save = useSaveCloud("eks", api.putEks);
  const { region, role_arn } = scope;
  const check = useMutation({ mutationFn: () => api.checkEks({ region, role_arn }) });
  return (
    <ScopeCard
      title={region}
      kind={role_arn ? `AWS region, as ${role_arn}` : "AWS region"}
      what="Region"
      tool="aws"
      cloud="AWS"
      error={scope.error}
      clusters={clusters}
      skipped={scope.skipped}
      check={check}
      removing={save.isPending}
      onRemove={(callbacks) => save.mutate(scopesOf(settings).filter((s) => !same(s, scope)), callbacks)}
    />
  );
}

/** Add EKS clusters with the IAM role of the server KubeiQ runs on: no key stored. */
export function EksPanel() {
  const eks = useQuery({ queryKey: ["settings", "eks"], queryFn: api.eks });
  const save = useSaveCloud("eks", api.putEks);
  const check = useMutation({ mutationFn: api.checkEks });
  const toast = useToast();
  const identity = eks.data?.identity;
  const [typed, setTyped] = useState<string | null>(null);
  const [other, setOther] = useState(false);
  const [role, setRole] = useState("");
  const region = (typed ?? identity?.region ?? "").trim();
  const body: EksScope = { region, role_arn: (other && role.trim()) || null };
  const ready = Boolean(identity?.role_arn && !identity.error);

  return (
    <form
      className="flex flex-col gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate([...scopesOf(eks.data).filter((s) => !same(s, body)), body], {
          onSuccess: () => {
            setTyped("");
            toast(`Added ${region}`);
          },
        });
      }}
    >
      <Step n={1} title="Your Region">
        <Field label="Region" hint="The AWS region with your EKS clusters. KubeiQ finds every cluster in it, and new ones as they appear">
          <input
            className={input}
            list="aws-regions"
            value={typed ?? identity?.region ?? ""}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="us-east-1"
            spellCheck={false}
            autoCapitalize="off"
          />
        </Field>
        <datalist id="aws-regions">
          {REGIONS.map((r) => (
            <option key={r} value={r} />
          ))}
        </datalist>
        <label className="flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={other} onChange={(e) => setOther(e.target.checked)} />
          The clusters are in another AWS account
        </label>
        {other && (
          <Field label="Role to Use There" hint="An IAM role in that account that KubeiQ's own role may assume. Check shows the commands for it">
            <input
              className={`${input} font-mono placeholder:font-sans`}
              value={role}
              onChange={(e) => setRole(e.target.value)}
              placeholder="arn:aws:iam::111122223333:role/kubeiq"
              spellCheck={false}
              autoCapitalize="off"
            />
          </Field>
        )}
      </Step>

      <IdentityStep
        title="IAM Role"
        query={eks}
        ready={ready}
        who={identity?.role_arn ?? null}
        error={identity?.error ?? null}
      >
        {ready ? (
          <p className="text-[13px] text-muted">Nothing to do here: KubeiQ uses this role</p>
        ) : (
          (identity?.commands.length ?? 0) > 0 && (
            <>
              <Terminal commands={identity?.commands ?? []} />
              <p className="text-[13px] text-subtle">
                Run {identity?.commands.length === 1 ? "this" : "these"} where the aws command line is signed in as an
                administrator, then open this page again. The instance keeps running
              </p>
            </>
          )
        )}
      </IdentityStep>

      <CheckAndAdd
        what="Region"
        tool="aws"
        ready={Boolean(region) && (!other || Boolean(role.trim()))}
        check={check}
        result={check.variables && same(check.variables, body) ? check.data : undefined}
        onCheck={() => check.mutate(body)}
        save={save}
      />
    </form>
  );
}
