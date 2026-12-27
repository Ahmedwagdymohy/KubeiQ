"use client";

import { useMutation } from "@tanstack/react-query";

import { SeverityPill } from "@/components/shared/severity";
import { secondaryButton } from "@/components/settings/fields";
import { useProducts } from "@/hooks/use-products";
import { api, type ManifestProblem } from "@/lib/api";

/**
 * Offered beside a change that is not applied yet: the security problems it adds, apart from those
 * that were there. It is advice, so it never blocks the change.
 */
export function EditCheck({ cluster, namespace, yaml, before }: { cluster: string; namespace: string | null; yaml: string; before?: string }) {
  const on = useProducts().has("security");
  const check = useMutation({ mutationFn: () => api.checkEdit({ cluster_id: cluster, namespace, yaml, before }) });
  if (!on) return null; // the check is Cluster Security's
  if (!check.data)
    return (
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={secondaryButton} disabled={check.isPending} onClick={() => check.mutate()}>
          {check.isPending ? "Checking Security" : "Check Security"}
        </button>
        {check.error ? (
          <p role="alert" className="text-[13px] text-danger">
            {check.error.message}
          </p>
        ) : (
          <p className="text-[13px] text-subtle">See which security problems this YAML has before it is in the cluster</p>
        )}
      </div>
    );
  const { added, present, compared } = check.data;
  return (
    <section role="status" className="flex flex-col gap-3 rounded-lg border border-border p-4 text-sm">
      {compared && (
        <p className={added.length ? "font-medium text-warning" : "font-medium text-healthy"}>
          {added.length ? `This change adds ${count(added.length)}` : "This change adds no security problems"}
        </p>
      )}
      {!compared && present.length === 0 && <p className="font-medium text-healthy">No security problems found</p>}
      <Problems list={added} />
      {present.length > 0 &&
        (compared ? (
          <details>
            <summary className="cursor-pointer text-muted hover:text-fg">{count(present.length)} it already had</summary>
            <div className="pt-3">
              <Problems list={present} />
            </div>
          </details>
        ) : (
          <>
            <p className="font-medium">{count(present.length)} in this YAML</p>
            <Problems list={present} />
          </>
        ))}
    </section>
  );
}

const count = (n: number) => `${n} security ${n === 1 ? "problem" : "problems"}`;

function Problems({ list }: { list: ManifestProblem[] }) {
  if (list.length === 0) return null;
  return (
    <ul className="flex flex-col gap-2">
      {list.map((p, i) => (
        <li key={i} className="grid grid-cols-[72px_minmax(0,1fr)] items-start gap-3">
          <SeverityPill severity={p.severity} />
          <span className="flex min-w-0 flex-col">
            <span>{p.title}</span>
            <span className="break-words text-[13px] text-subtle">{p.detail}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
