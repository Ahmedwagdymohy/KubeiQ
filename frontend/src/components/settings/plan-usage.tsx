/** Use of a plan limit, as a bar at the true ratio with both ends labelled. */
export function PlanUsage({
  used,
  max,
  plan,
  noun,
}: {
  used: number;
  max: number;
  plan: string;
  noun: [singular: string, plural: string];
}) {
  return (
    <div className="flex flex-col gap-2">
      <span className="text-fg">
        {used} of {max} {max === 1 ? noun[0] : noun[1]} on the {plan} plan
      </span>
      <span className="block h-1.5 w-full overflow-hidden rounded-full bg-surface-2">
        <span
          className={`block h-full rounded-full ${used > max ? "bg-warning" : "bg-fg"}`}
          style={{ width: `${Math.min(100, (used / Math.max(1, max)) * 100)}%` }}
        />
      </span>
      <span className="flex justify-between text-xs tabular-nums text-subtle">
        <span>0</span>
        <span>{max}</span>
      </span>
    </div>
  );
}

/** Paid plans are not on sale yet: the way to more seats, projects or clusters is the waitlist. */
export function Waitlist({ url, emphasis = false }: { url: string; emphasis?: boolean }) {
  if (!url) return null;
  return (
    <p className={`text-sm ${emphasis ? "rounded-lg border border-warning/40 bg-warning-soft px-3 py-2.5 text-fg" : "text-muted"}`}>
      Need more users, projects or clusters?{" "}
      <a href={url} target="_blank" rel="noreferrer" className="font-medium text-accent hover:underline">
        Join the Waitlist
      </a>
    </p>
  );
}
