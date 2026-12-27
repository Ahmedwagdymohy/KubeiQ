"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Dot, Spinner } from "@/components/ui";
import { api, type ImpactEffect, type ObjectRef } from "@/lib/api";

const TONE = { danger: "critical", warning: "warning", info: "info" } as const;
const LABEL = { danger: "Breaks something", warning: "Take care", info: "Good to know" } as const;

/** The value once it has stayed the same for a moment, so typing "10" does not also ask about 1. */
function useSettled<T>(value: T, ms = 300): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

function Effect({ effect }: { effect: ImpactEffect }) {
  const rest = [
    effect.more ? `and ${effect.more} more` : "",
    effect.hidden ? `${effect.hidden} in namespaces you cannot see` : "",
  ].filter(Boolean);
  return (
    <li className="flex gap-2.5">
      <span className="flex h-5 items-center">
        <Dot tone={TONE[effect.tone]} label={LABEL[effect.tone]} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <p className="text-fg">{effect.text}</p>
        {effect.objects.map((o) => (
          <p key={`${o.kind}/${o.namespace}/${o.name}`} className="break-words text-muted">
            {o.kind} <span className="break-all font-mono text-[13px] text-fg">{o.name}</span>
            {o.detail && <span className="text-subtle"> · {o.detail}</span>}
          </p>
        ))}
        {rest.length > 0 && <p className="text-subtle">{rest.join(", ")}</p>}
      </div>
    </li>
  );
}

/**
 * What the change would affect, inside its confirmation: the Services and routes that send traffic
 * here, the disruption budget that holds it back, the pods that stop or move. It informs only: the
 * button beside it works while this loads and when it fails.
 */
export function ChangeImpact({
  cluster,
  objectRef,
  kind,
  action,
  replicas,
}: {
  cluster: string;
  objectRef: ObjectRef;
  kind: string;
  action: "delete" | "drain" | "scale" | "restart";
  /** For a scale. */
  replicas?: number;
}) {
  const wanted = useSettled(replicas);
  const impact = useQuery({
    queryKey: ["impact", cluster, objectRef, action, wanted ?? null],
    queryFn: ({ signal }) => api.impact(cluster, objectRef, action, wanted, signal),
    // Asked again each time a confirmation opens: the answer is about right now.
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const data = wanted === replicas ? impact.data : undefined;
  const failed = impact.error?.message ?? (data && !data.checked ? data.error : null);

  let body;
  if (impact.error || (data && !data.checked)) {
    body = (
      <p className="text-muted">
        KubeiQ could not check what depends on it{failed ? `: ${failed}` : ""}. You can still continue
      </p>
    );
  } else if (!data) {
    body = (
      <p className="flex items-center gap-2 text-subtle">
        <Spinner /> Checking what depends on it
      </p>
    );
  } else if (!data.known) {
    body = <p className="text-muted">KubeiQ does not know what depends on a {kind}. Check before you {action} it</p>;
  } else {
    body = (
      <>
        {data.effects.length === 0 && <p className="text-muted">{data.unchecked.length ? "Nothing found that depends on it" : "Nothing in the cluster depends on it, as far as KubeiQ can see"}</p>}
        {data.effects.length > 0 && (
          <ul className="flex flex-col gap-2.5">
            {data.effects.map((effect) => (
              <Effect key={effect.text} effect={effect} />
            ))}
          </ul>
        )}
        {data.unchecked.length > 0 && <p className="text-warning">Could not check {data.unchecked.join(", ")}</p>}
      </>
    );
  }
  return (
    <section aria-label="What this affects" aria-live="polite" className="flex max-h-[42vh] flex-col gap-2.5 overflow-y-auto rounded-lg border border-border bg-surface p-3 text-sm leading-5">
      {body}
    </section>
  );
}
