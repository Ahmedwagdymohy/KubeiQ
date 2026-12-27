import type { ReactNode } from "react";

import { Dot, hasPlaceholder, RichText } from "@/components/ui";
import type { IncidentReport, IssueReport } from "@/lib/api";

/**
 * The report on paper: light in both themes, without the app around it (`.print-report` in
 * globals.css hides it on screen). It shows the same facts as the Markdown file.
 */
export function ReportSheet({ report }: { report: IncidentReport }) {
  return (
    <article className="print-report px-px text-[10pt] leading-relaxed">
      <header className="flex items-center justify-between border-b border-border pb-3">
        <span className="flex items-center gap-2 text-[1.2em] font-semibold tracking-tight">
          {/* A plain image: next/image may not have loaded it when the page prints. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/logo.png" alt="" width={24} height={24} />
          KubeiQ
        </span>
        <span className="text-[0.9em] text-subtle">{report.made}</span>
      </header>
      <ReportBody report={report} />
    </article>
  );
}

/** The report itself, on paper and on the page behind a public link. Sizes follow the parent's. */
export function ReportBody({ report }: { report: IncidentReport }) {
  return (
    <>
      <h1 className="mt-6 text-[1.9em] font-bold leading-tight tracking-tight [overflow-wrap:anywhere]">{report.title}</h1>
      <dl className="mt-4 grid grid-cols-[max-content_1fr] gap-x-6 gap-y-1">
        {report.facts.map((fact) => (
          <div key={fact.label} className="contents">
            <dt className="text-subtle">{fact.label}</dt>
            <dd className="[overflow-wrap:anywhere]">{fact.value}</dd>
          </div>
        ))}
        {report.link && (
          <div className="contents">
            <dt className="text-subtle">In KubeiQ</dt>
            <dd>
              <a href={report.link} className="text-accent [overflow-wrap:anywhere]">
                {report.link}
              </a>
            </dd>
          </div>
        )}
      </dl>

      <Heading>Summary</Heading>
      <p className="[overflow-wrap:anywhere]">
        <RichText text={report.summary} />
      </p>

      <Heading>Timeline</Heading>
      <ol className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-1">
        {report.timeline.map((entry) => (
          <li key={`${entry.when}:${entry.label}`} className="contents">
            <span className="tabular-nums text-muted">{entry.when}</span>
            <span className="[overflow-wrap:anywhere]">
              <span className="font-semibold">{entry.label}</span>: {entry.text}
            </span>
          </li>
        ))}
      </ol>
      {report.timeline_note && <p className="mt-2 text-subtle">{report.timeline_note}</p>}

      {report.issues.length > 0 && <Heading>{report.single ? "Root Cause" : "Root Causes"}</Heading>}
      {report.issues.map((issue, i) => (
        <Issue key={issue.incident_id} issue={issue} number={report.single ? null : i + 1} />
      ))}
    </>
  );
}

function Issue({ issue, number }: { issue: IssueReport; number: number | null }) {
  const facts = [
    `${issue.confidence}% confidence`,
    issue.since && `since ${issue.since}`,
    issue.recurrence?.toLowerCase(),
  ].filter(Boolean);
  return (
    <section className="mb-7 border-t border-border pt-4 first-of-type:border-t-0 first-of-type:pt-0">
      <div className="break-inside-avoid">
        <h3 className="text-[1.25em] font-semibold leading-snug [overflow-wrap:anywhere]">
          {number && `${number}. `}
          {issue.title}
        </h3>
        <p className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[0.9em] text-muted">
          <Dot tone={issue.severity} />
          <span className="font-semibold capitalize">{issue.severity}</span>
          <span>{facts.join(", ")}</span>
        </p>
        <p className="font-mono text-[0.85em] text-subtle [overflow-wrap:anywhere]">{issue.workload}</p>
        {issue.state && <p className="text-[0.9em] text-muted">{issue.state}</p>}
        <p className="mt-2.5 text-[1.1em] font-medium [overflow-wrap:anywhere]">
          <RichText text={issue.root_cause} />
        </p>
      </div>
      {issue.explanation && (
        <p className="mt-1.5 text-muted [overflow-wrap:anywhere]">
          <RichText text={issue.explanation} />
        </p>
      )}

      {(issue.history || issue.note) && (
        <Part title="Seen Before">
          {issue.history && <p className="[overflow-wrap:anywhere]">{issue.history}</p>}
          {/* Typed by a person: plain text, no markup. */}
          {issue.note && (
            <p className="text-muted [overflow-wrap:anywhere]">
              Note from {issue.note_by ?? "the team"}: {issue.note}
            </p>
          )}
        </Part>
      )}

      <Part title="Evidence">
        {issue.evidence.map((item, i) => (
          <div key={`${item.ref}:${i}`} className="mb-2 break-inside-avoid">
            <p className="mb-1 text-[0.9em] text-muted [overflow-wrap:anywhere]">
              {item.title}, <span className="font-mono text-[0.95em]">{item.ref}</span>
            </p>
            <Code>{item.text}</Code>
          </div>
        ))}
        {issue.evidence.length === 0 && (
          <p className="text-muted">Nothing was recorded that proves this cause. Check it before acting on it</p>
        )}
      </Part>

      {(issue.fix_steps.length > 0 || issue.commands.length > 0) && (
        <Part title={issue.fixes || issue.fix_steps.length > 0 ? "Fix" : "Look Next"}>
          {issue.fix_steps.length > 0 && (
            <ol className="mb-2 flex list-decimal flex-col gap-1 pl-5">
              {issue.fix_steps.map((step, i) => (
                <li key={i} className="[overflow-wrap:anywhere]">
                  <RichText text={step} />
                </li>
              ))}
            </ol>
          )}
          <Commands commands={issue.commands} />
          {issue.commands.some(hasPlaceholder) && (
            <p className="mt-1 text-[0.9em] text-muted">Replace the values in angle brackets before running</p>
          )}
        </Part>
      )}
      {issue.verify.length > 0 && (
        <Part title="Check That It Worked">
          <Commands commands={issue.verify} />
        </Part>
      )}
      {issue.prevention && (
        <Part title="Prevent It Next Time">
          <p className="[overflow-wrap:anywhere]">
            <RichText text={issue.prevention} />
          </p>
        </Part>
      )}
      {issue.impact.length > 0 && (
        <Part title="Impact">
          <ul className="flex flex-col gap-0.5">
            {issue.impact.map((item, i) => (
              <li key={i} className="[overflow-wrap:anywhere]">
                {item}
              </li>
            ))}
          </ul>
        </Part>
      )}
      {issue.affected.length > 0 && (
        <Part title="Affected Resources">
          <ul className="flex flex-col gap-0.5 font-mono text-[0.85em]">
            {issue.affected.map((ref) => (
              <li key={ref} className="[overflow-wrap:anywhere]">
                {ref}
              </li>
            ))}
          </ul>
        </Part>
      )}
    </section>
  );
}

function Heading({ children }: { children: ReactNode }) {
  return <h2 className="mb-2 mt-7 break-after-avoid text-[1.4em] font-semibold tracking-tight">{children}</h2>;
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mt-4">
      <h4 className="mb-1 break-after-avoid font-semibold">{title}</h4>
      {children}
    </div>
  );
}

function Commands({ commands }: { commands: string[] }) {
  return (
    <div className="flex flex-col gap-1.5">
      {commands.map((command) => (
        <Code key={command}>{command}</Code>
      ))}
    </div>
  );
}

/** Paper cannot scroll: long lines wrap anywhere, and a block stays on one page when it fits. */
function Code({ children }: { children: string }) {
  return (
    <pre className="break-inside-avoid whitespace-pre-wrap rounded-md border border-border bg-surface px-3 py-2 font-mono text-[0.85em] leading-relaxed [font-variant-ligatures:none] [overflow-wrap:anywhere]">
      {children}
    </pre>
  );
}
