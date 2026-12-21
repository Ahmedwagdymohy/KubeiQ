import type { ReactNode } from "react";

/**
 * A plain table: bold column heads, rows told apart by a quiet fill (no rules). It scrolls sideways
 * inside itself on a phone, so the page never does.
 */
export function DataTable({
  caption,
  head,
  rows,
  minWidth = 640,
  hint,
}: {
  caption: string;
  head: ReactNode[];
  /** Each row: the first cell is the row's name. `key` must be unique. */
  rows: { key: string; cells: ReactNode[] }[];
  minWidth?: number;
  /** Shown on a phone only, where the table is wider than the screen. */
  hint?: string;
}) {
  return (
    <div className="flex flex-col gap-4">
      {hint && <p className="text-base text-muted sm:hidden">{hint}</p>}
      <div className="bleed overflow-x-auto" tabIndex={0} role="region" aria-label={caption}>
      <table className="w-full border-collapse text-left text-lg" style={{ minWidth }}>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {head.map((cell, i) => (
              <th key={i} scope="col" className="px-4 pb-4 align-bottom text-base font-semibold text-muted first:pl-0">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={row.key} className={r % 2 === 0 ? "bg-surface" : ""}>
              {row.cells.map((cell, i) =>
                i === 0 ? (
                  <th key={i} scope="row" className="px-4 py-4 align-top font-bold leading-snug">
                    {cell}
                  </th>
                ) : (
                  <td key={i} className="px-4 py-4 align-top leading-snug">
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}

type MarkTone = "yes" | "planned" | "no";

const MARKS: Record<MarkTone, string> = {
  yes: "bg-accent",
  planned: "border-2 border-accent",
  no: "border-2 border-subtle",
};

/** Yes, Planned or No as a word with a small mark, so it never depends on colour alone. */
export function Mark({ tone, children }: { tone: MarkTone; children?: ReactNode }) {
  const word = tone === "yes" ? "Yes" : tone === "planned" ? "Planned" : "No";
  return (
    <span className="inline-flex items-baseline gap-2.5 whitespace-nowrap font-semibold">
      <span aria-hidden className={`h-2.5 w-2.5 shrink-0 self-center rounded-full ${MARKS[tone]}`} />
      {children ?? word}
    </span>
  );
}
