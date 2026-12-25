type DiffLine = { kind: "same" | "add" | "del"; text: string };

/** A line diff (longest common subsequence), with unchanged runs folded. */
function diffLines(a: string, b: string): DiffLine[] {
  const x = a.split("\n");
  const y = b.split("\n");
  const n = x.length;
  const m = y.length;
  if (n * m > 9_000_000) return [...x.map((t) => ({ kind: "del" as const, text: t })), ...y.map((t) => ({ kind: "add" as const, text: t }))];
  const table = new Uint32Array((n + 1) * (m + 1));
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      table[i * (m + 1) + j] = x[i] === y[j] ? table[(i + 1) * (m + 1) + j + 1] + 1 : Math.max(table[(i + 1) * (m + 1) + j], table[i * (m + 1) + j + 1]);
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (x[i] === y[j]) {
      out.push({ kind: "same", text: x[i] });
      i++;
      j++;
    } else if (table[(i + 1) * (m + 1) + j] >= table[i * (m + 1) + j + 1]) out.push({ kind: "del", text: x[i++] });
    else out.push({ kind: "add", text: y[j++] });
  }
  while (i < n) out.push({ kind: "del", text: x[i++] });
  while (j < m) out.push({ kind: "add", text: y[j++] });
  return out;
}

/** What changes between two texts (YAML), as added and removed lines with a little context. */
export function Diff({ before, after }: { before: string; after: string }) {
  const lines = diffLines(before, after);
  const changed = lines.some((l) => l.kind !== "same");
  if (!changed) return <p className="text-sm text-muted">Nothing changes</p>;
  // Keep 3 lines of context around changes.
  const near = (i: number) => lines.slice(Math.max(0, i - 3), i + 4).some((l) => l.kind !== "same");
  const hidden = lines.map((l, i) => l.kind === "same" && !near(i));
  return (
    <pre className="max-h-[50vh] overflow-auto rounded-lg bg-terminal py-3 font-mono text-xs leading-5 text-terminal-fg">
      {lines.map((l, i) => {
        if (hidden[i]) {
          // One fold mark per run of unchanged lines.
          return i > 0 && hidden[i - 1] ? null : <div key={i} className="px-4 text-terminal-fg/40">⋯</div>;
        }
        return (
          <div key={i} className={`px-4 ${l.kind === "add" ? "bg-healthy/20" : l.kind === "del" ? "bg-danger/25" : ""}`}>
            <span className="mr-2 select-none text-terminal-fg/50">{l.kind === "add" ? "+" : l.kind === "del" ? "-" : " "}</span>
            {l.text}
          </div>
        );
      })}
    </pre>
  );
}
