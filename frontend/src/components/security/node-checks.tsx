"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Field, input, secondaryButton } from "@/components/settings/fields";
import { CodeBlock, Dot, Terminal, TimeAgo } from "@/components/ui";
import { api, type NodeCheck, type NodeChecks as Checks } from "@/lib/api";

const STATE: Record<NodeCheck["state"], { label: string; tone: string }> = {
  ok: { label: "Checked", tone: "healthy" },
  old: { label: "Too old to count", tone: "warning" },
  unreadable: { label: "Not readable", tone: "warning" },
  waiting: { label: "Waiting", tone: "unknown" },
  missing: { label: "No result", tone: "unknown" },
};

/** One sentence on where things stand: what is installed now, against what the last scan read. */
function standing({ scan, now, problem, namespace }: Checks): { text: string; tone: string } {
  if (now && !now.installed) return { text: "kube-bench is not installed, so nothing is known about the nodes' own settings", tone: "text-muted" };
  if (now?.waiting) return { text: `kube-bench is installed in ${namespace}, but its pod does not start: ${now.waiting}`, tone: "text-warning" };
  if (now && now.reported === 0) return { text: `kube-bench is installed in ${namespace} and has not finished a run yet`, tone: "text-muted" };
  if (scan?.state === "old") return { text: "The last results are more than 3 days old, so they do not count. Check that the CronJob still runs", tone: "text-warning" };
  if (scan?.state === "unreadable") return { text: `The results cannot be read. ${scan.note ?? ""}`, tone: "text-warning" };
  if (scan?.state === "unknown" && !now) return { text: scan.note ?? "KubeiQ could not look", tone: "text-warning" };
  if (now && (!scan || scan.state !== "ok")) return { text: "kube-bench has results. Scan the cluster again to read them", tone: "text-muted" };
  if (now?.suspended) return { text: "The CronJob is suspended: these results get no newer", tone: "text-warning" };
  if (now && now.reported < now.nodes) {
    return { text: `${now.reported} of ${now.nodes} nodes have a result. After adding nodes, run the install command again`, tone: "text-warning" };
  }
  return problem ? { text: `KubeiQ cannot look at the cluster now: ${problem}`, tone: "text-warning" } : { text: "", tone: "" };
}

/** What kube-bench said about each node. An admin installs it: KubeiQ starts nothing on a node. */
export function NodeChecks({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-nodes", cluster], queryFn: () => api.securityNodes(cluster), retry: false });
  const [open, setOpen] = useState(false);
  if (!data.data) return null; // no access to the whole cluster, or not read yet
  const { scan, now } = data.data;
  const { text, tone } = standing(data.data);
  const missing = Boolean(now && !now.installed);
  const nodes = scan?.nodes ?? [];
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex flex-col gap-0.5">
          <h2 className="font-semibold">Node Checks</h2>
          <p className="text-sm text-muted">
            kube-bench compares files and settings on the nodes with the CIS Benchmark. Its checks are above, as CIS Nodes
          </p>
        </div>
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className={secondaryButton}>
          {open ? "Close" : missing ? "Install" : "Install Command"}
        </button>
      </div>
      {text && <p className={`text-sm ${tone}`}>{text}</p>}
      {scan?.managed && nodes.length > 0 && (
        <p className="text-sm text-subtle">The cloud provider runs this cluster&apos;s control plane, so its checks do not apply and are not counted</p>
      )}
      {nodes.length > 0 && !missing && (
        <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
          {nodes.map((n) => (
            <li key={n.name} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border/70 px-4 py-2.5 text-sm first:border-t-0">
              <span className="flex min-w-0 flex-1 basis-60 items-center gap-2.5">
                <Dot tone={n.state === "ok" && n.failed ? "warning" : STATE[n.state].tone} label={STATE[n.state].label} />
                <span className="truncate font-mono text-xs">{n.name}</span>
              </span>
              {n.state === "ok" ? (
                <span className="text-xs tabular-nums text-muted">
                  <span className={n.failed ? "text-warning" : ""}>{n.failed} failed</span>, {n.passed} passed, {n.manual} to judge yourself
                </span>
              ) : (
                <span className="text-xs text-muted">{n.note ?? STATE[n.state].label}</span>
              )}
              {n.finished_at && (
                <span className="w-24 text-right text-xs text-subtle">
                  <TimeAgo value={n.finished_at} />
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {open && <Install cluster={cluster} />}
    </section>
  );
}

function Install({ cluster }: { cluster: string }) {
  const [image, setImage] = useState("");
  const make = useMutation({ mutationFn: () => api.nodeChecksInstall(cluster, image.trim() || undefined) });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    make.mutate();
  };
  return (
    <div className="flex flex-col gap-4 rounded-lg border border-border p-4 text-sm text-muted">
      <p>
        KubeiQ only reads clusters and starts nothing on a node, so you install kube-bench yourself. It runs once a day on every node, and KubeiQ reads what it
        prints at the next scan. It needs no new permission for KubeiQ.
      </p>
      <div className="flex flex-col gap-1.5">
        <h3 className="font-medium text-fg">What it may see</h3>
        <ul className="ml-4 list-disc space-y-1">
          <li>The processes of the node, with their options</li>
          <li>Read-only: the folders of Kubernetes, the kubelet, systemd, the network plugin and the node&apos;s programs. The node&apos;s keys are in there, and the Secrets mounted into its pods</li>
          <li>Not etcd&apos;s data, no network, no Kubernetes token, and nothing it could write to</li>
        </ul>
      </div>
      <form onSubmit={submit} className="flex flex-col gap-4">
        <Field label="Image, with its digest" hint="KubeiQ does not know the right digest, so look it up and check it before you trust an image with your nodes">
          <input
            className={`${input} font-mono text-[13px]`}
            value={image}
            onChange={(e) => setImage(e.target.value)}
            placeholder="docker.io/aquasec/kube-bench@sha256:"
            spellCheck={false}
            autoComplete="off"
          />
        </Field>
        <Terminal commands={["docker buildx imagetools inspect docker.io/aquasec/kube-bench:<version>"]} />
        <div>
          <button type="submit" className={secondaryButton} disabled={make.isPending}>
            {make.isPending ? "Writing" : "Show Command"}
          </button>
        </div>
      </form>
      {make.error && <p className="text-danger">{make.error.message}</p>}
      {make.data && (
        <div className="flex flex-col gap-2">
          <p className={make.data.complete ? "" : "text-warning"}>
            {make.data.complete ? "Run it with kubectl pointed at this cluster." : "Put the image in place of kube-bench-image and digest first. Kubernetes refuses it until then."}
          </p>
          <CodeBlock text={make.data.command} className="max-h-80" />
          <p>The first run is at 01:17 in the cluster&apos;s time zone. To start one now:</p>
          <Terminal commands={["kubectl create job kube-bench-first --from=cronjob/kube-bench -n " + (/^ {2}namespace: (\S+)$/m.exec(make.data.command)?.[1] ?? "kubeiq-node-checks")]} />
        </div>
      )}
    </div>
  );
}
