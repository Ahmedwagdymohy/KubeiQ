"use client";

import { useMutation } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ChevronDownIcon, ChevronIcon } from "@/components/icons";
import { SEVERITIES, SeverityCounts, SeverityPill, targetLabel, toolLabel } from "@/components/security/shared";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { api, type ManifestReport, type SecurityFinding, type SecuritySeverity } from "@/lib/api";

const ACCEPT = ".yaml,.yml,.json,.tf,.tfvars,.zip,.tar,.gz,.tgz";
const MAX_MB = 5;

/** Paste YAML or upload files, and see their problems before they are in a cluster. */
export function ManifestsView() {
  const [yaml, setYaml] = useState("");
  const [over, setOver] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const check = useMutation({
    mutationFn: (source: string | File) => (typeof source === "string" ? api.checkManifest(source) : api.uploadManifest(source)),
  });
  const send = (file: File | undefined) => {
    if (!file) return;
    const large = file.size > MAX_MB * 1024 * 1024;
    setRefused(large ? `${file.name} is larger than ${MAX_MB} MB` : null);
    if (!large) check.mutate(file);
  };
  const source = check.variables instanceof File ? check.variables.name : "The pasted YAML";
  const error = refused ?? check.error?.message;

  return (
    <div className="flex flex-col gap-6">
      <section
        className="flex max-w-4xl flex-col gap-3"
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          send(e.dataTransfer.files[0]);
        }}
      >
        <p className="text-sm leading-relaxed text-muted">
          Check Kubernetes YAML, a Helm chart or Terraform before it reaches a cluster. Paste YAML here, or drop a file or an archive. KubeiQ
          deletes the files after the check and downloads nothing they point to.
        </p>
        <textarea
          value={yaml}
          onChange={(e) => setYaml(e.target.value)}
          spellCheck={false}
          aria-label="YAML to check"
          placeholder={"apiVersion: apps/v1\nkind: Deployment"}
          className={`h-56 w-full resize-y rounded-lg bg-terminal p-4 font-mono text-xs leading-5 text-terminal-fg placeholder:text-terminal-fg/40 ${
            over ? "ring-2 ring-accent" : ""
          }`}
        />
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className={primaryButton}
            disabled={!yaml.trim() || check.isPending}
            onClick={() => {
              setRefused(null);
              check.mutate(yaml);
            }}
          >
            {check.isPending ? "Checking" : "Check YAML"}
          </button>
          <button type="button" className={secondaryButton} disabled={check.isPending} onClick={() => picker.current?.click()}>
            Upload a File
          </button>
          <input
            ref={picker}
            type="file"
            accept={ACCEPT}
            className="hidden"
            aria-label="File to check"
            onChange={(e) => {
              send(e.target.files?.[0]);
              e.target.value = ""; // the same file can be chosen again after a change
            }}
          />
          <span className="text-[13px] text-subtle">YAML, JSON, .tf, .zip, .tar.gz or .tgz, up to {MAX_MB} MB</span>
        </div>
        {error && !check.isPending && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
      </section>
      {check.data && !check.isPending && !refused && <Report key={check.submittedAt} report={check.data} source={source} />}
    </div>
  );
}

function Report({ report, source }: { report: ManifestReport; source: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const counts = Object.fromEntries(SEVERITIES.map((s) => [s, report.findings.filter((f) => f.severity === s).length])) as Record<
    SecuritySeverity,
    number
  >;
  const files = [...new Set(report.findings.map((f) => f.file ?? ""))];
  const failed = report.tools.filter((t) => !t.ok);
  return (
    <section aria-label="Result" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
        <h2 className="font-semibold">
          {report.checked === 0 ? "Nothing Was Checked" : report.findings.length === 0 ? "No Problems Found" : `${report.findings.length} ${report.findings.length === 1 ? "Problem" : "Problems"}`}
        </h2>
        {report.findings.length > 0 && <SeverityCounts counts={counts} />}
        <span className="text-sm text-subtle">
          {source}, {report.checked} {report.checked === 1 ? "file" : "files"} checked by{" "}
          {report.tools
            .filter((t) => t.ok)
            .map((t) => toolLabel(t.tool))
            .join(" and ")}
        </span>
      </div>
      {(report.notes.length > 0 || failed.length > 0) && (
        <ul className="flex flex-col gap-1 rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          {failed.map((t) => (
            <li key={t.tool} className="text-warning">
              {toolLabel(t.tool)} did not run: {t.error}
            </li>
          ))}
          {report.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}
      {files.map((file) => (
        <div key={file} className="overflow-hidden rounded-lg border border-border">
          {(files.length > 1 || report.checked > 1) && <h3 className="break-all border-b border-border bg-surface px-4 py-2 font-mono text-xs text-muted">{file}</h3>}
          <ul>
            {report.findings
              .filter((f) => (f.file ?? "") === file)
              .map((f) => (
                <Row key={f.key} finding={f} open={open === f.key} onToggle={() => setOpen(open === f.key ? null : f.key)} />
              ))}
          </ul>
        </div>
      ))}
      {report.not_checked.length > 0 && (
        <div className="flex flex-col gap-2">
          <h3 className="text-sm font-medium">Not Checked</h3>
          <ul className="flex flex-col gap-1.5 text-sm">
            {report.not_checked.map((n) => (
              <li key={n.file} className="flex flex-wrap gap-x-3">
                <span className="break-all font-mono text-xs leading-5 text-muted">{n.file}</span>
                <span className="text-subtle">{n.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function Row({ finding: f, open, onToggle }: { finding: SecurityFinding; open: boolean; onToggle: () => void }) {
  return (
    <li className="border-t border-border/70 first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="grid w-full grid-cols-[16px_72px_minmax(0,1fr)] items-center gap-x-3 gap-y-1 px-4 py-2.5 text-left text-sm hover:bg-surface md:grid-cols-[16px_72px_minmax(0,1.4fr)_minmax(0,1fr)_64px]"
      >
        {open ? <ChevronDownIcon className="text-subtle" /> : <ChevronIcon className="text-subtle" />}
        <SeverityPill severity={f.severity} />
        <span className="truncate font-medium">{f.title}</span>
        <span className="col-start-3 truncate text-muted md:col-start-auto">
          {f.target.kind === "File" ? "" : `${f.target.kind} ${targetLabel(f.target)}`}
        </span>
        <span className="hidden text-right text-xs tabular-nums text-subtle md:block">{f.line ? `Line ${f.line}` : ""}</span>
      </button>
      {open && (
        <div className="flex max-w-3xl flex-col gap-2 px-4 pb-4 pl-11 text-sm">
          {f.line && <p className="text-subtle md:hidden">Line {f.line}</p>}
          <p className="whitespace-pre-line break-words leading-relaxed text-muted">{f.description}</p>
          {f.remediation && (
            <p className="break-words leading-relaxed">
              <span className="font-medium">Fix </span>
              {f.remediation}
            </p>
          )}
          <p className="text-xs text-subtle">{f.checks.map((c) => `${toolLabel(c.tool)} ${c.id}`).join(", ")}</p>
        </div>
      )}
    </li>
  );
}
