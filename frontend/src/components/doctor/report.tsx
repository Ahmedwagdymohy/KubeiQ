"use client";

import { useQuery } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal, flushSync } from "react-dom";

import { PublicLinkDialog } from "@/components/doctor/public-link";
import { ReportSheet } from "@/components/doctor/report-sheet";
import { ChevronDownIcon, CopyIcon, DownloadIcon, LinkIcon, PrintIcon, ShareIcon } from "@/components/icons";
import { secondaryButton } from "@/components/settings/fields";
import { useShares } from "@/components/shared/share-links";
import { useToast } from "@/components/toast";
import { api, type IncidentReport } from "@/lib/api";

const useReport = (investigationId: string | null, incidentId: string | null = null) =>
  useQuery({
    queryKey: ["report", investigationId, incidentId],
    queryFn: () => api.report(investigationId!, incidentId),
    enabled: investigationId !== null,
  });

const PrintContext = createContext<(report: IncidentReport) => void>(() => undefined);

/**
 * Keeps the printable report of a finished investigation in the page, unseen, so the browser's
 * own Print gives the report and not the app around it. Sharing one issue prints that issue.
 * No id: there is no result to print yet.
 */
export function PrintableReport({ investigationId, children }: { investigationId: string | null; children: ReactNode }) {
  const whole = useReport(investigationId).data;
  const [one, setOne] = useState<IncidentReport | null>(null);
  const report = one ?? whole;
  const name = report?.filename;

  useEffect(() => {
    if (!name) return;
    // Browsers name the PDF after the page.
    let title: string | null = null;
    const before = () => {
      title ??= document.title;
      document.title = name;
    };
    const after = () => {
      if (title !== null) document.title = title;
      title = null;
      setOne(null);
    };
    window.addEventListener("beforeprint", before);
    window.addEventListener("afterprint", after);
    return () => {
      if (title !== null) document.title = title;
      window.removeEventListener("beforeprint", before);
      window.removeEventListener("afterprint", after);
    };
  }, [name]);

  const print = useCallback((chosen: IncidentReport) => {
    flushSync(() => setOne(chosen));
    window.print();
  }, []);

  return (
    <PrintContext.Provider value={print}>
      {children}
      {report && createPortal(<ReportSheet report={report} />, document.body)}
    </PrintContext.Provider>
  );
}

/** The Share menu of an investigation, or of one issue in it. */
export function ShareReport({ investigationId, incidentId = null }: { investigationId: string; incidentId?: string | null }) {
  const report = useReport(investigationId, incidentId);
  const print = useContext(PrintContext);
  const toast = useToast();
  const shares = useShares();
  const [open, setOpen] = useState(false);
  const [linking, setLinking] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
        const close = (event: MouseEvent) => !root.current?.contains(event.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  // Focus goes to the first item, also when the report arrives after the menu opened.
  const ready = open && Boolean(report.data);
  useEffect(() => {
    if (ready) menu.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
  }, [ready]);

  const hide = () => {
    setOpen(false);
    button.current?.focus();
  };
  const move = (step: number) => {
    const items = [...(menu.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [])];
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + step + items.length) % items.length]?.focus();
  };
  const copy = async (text: string, done: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(done);
    } catch {
      toast.error("Copying needs HTTPS or localhost. Download the report instead");
    }
  };
  const download = (data: IncidentReport) => {
    const url = URL.createObjectURL(new Blob([data.markdown], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${data.filename}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const data = report.data;
  const whole = incidentId === null;

  return (
    <div
      ref={root}
      className="relative"
      onKeyDown={(event) => {
        if (!open) return;
        if (event.key === "Escape") {
          event.stopPropagation();
          hide();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          move(event.key === "ArrowDown" ? 1 : -1);
        } else if (event.key === "Tab") setOpen(false);
      }}
    >
      <button
        ref={button}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => {
          setOpen(!open);
          if (!open) void report.refetch(); // Watch may have seen it resolved since
        }}
        className={
          whole
            ? secondaryButton
            : "inline-flex items-center gap-2 text-sm font-medium text-accent hover:underline"
        }
      >
        <ShareIcon width={15} height={15} />
        {whole ? "Share" : "Share this issue"}
        {whole && <ChevronDownIcon width={14} height={14} className="text-subtle" />}
      </button>
      {open && (
        <div
          ref={menu}
          role="menu"
          aria-label={whole ? "Share this investigation" : "Share this issue"}
          className={`absolute z-30 flex w-60 flex-col rounded-lg border border-border bg-bg p-1 text-sm shadow-overlay ${
            whole ? "right-0 top-full mt-1" : "bottom-full left-0 mb-1"
          }`}
        >
          {data ? (
            <>
              <Item icon={CopyIcon} onSelect={() => copy(data.slack, "Copied for Slack")} onDone={hide}>
                Copy for Slack
              </Item>
              <Item icon={CopyIcon} onSelect={() => copy(data.markdown, "Copied as Markdown")} onDone={hide}>
                Copy as Markdown
              </Item>
              <Item icon={DownloadIcon} onSelect={() => download(data)} onDone={hide}>
                Download Markdown
              </Item>
              <Item icon={PrintIcon} onSelect={() => print(data)} onDone={hide}>
                Print or Save as PDF
              </Item>
              {shares.data?.enabled && (
                <Item icon={LinkIcon} onSelect={() => setLinking(true)} onDone={hide}>
                  Create Public Link
                </Item>
              )}
            </>
          ) : (
            <p role="status" className={`px-2.5 py-2 ${report.error && !report.isFetching ? "text-danger" : "text-muted"}`}>
              {report.error && !report.isFetching ? report.error.message : "Preparing the report"}
            </p>
          )}
        </div>
      )}
      {linking && <PublicLinkDialog investigationId={investigationId} incidentId={incidentId} onClose={() => setLinking(false)} />}
    </div>
  );
}

function Item({
  icon: ItemIcon,
  onSelect,
  onDone,
  children,
}: {
  icon: typeof CopyIcon;
  onSelect: () => void;
  onDone: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      tabIndex={-1}
      onClick={() => {
        onDone();
        onSelect();
      }}
      className="flex items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-fg transition-colors hover:bg-surface-2 focus:bg-surface-2"
    >
      <ItemIcon width={15} height={15} className="shrink-0 text-subtle" />
      {children}
    </button>
  );
}
