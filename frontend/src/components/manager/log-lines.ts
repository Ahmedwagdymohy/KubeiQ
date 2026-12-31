/** What the pod log view and the view of several pods share. */

const LEVEL: [RegExp, string][] = [
  [/\b(ERROR|ERR|FATAL|CRIT(ICAL)?|PANIC|panic|Exception|Traceback)\b/, "text-terminal-error"],
  [/\b(WARN(ING)?)\b/, "text-terminal-warn"],
  [/\b(DEBUG|TRACE)\b/, "text-terminal-fg/50"],
];

/** The colour of a line by the level it names, or nothing. */
export function levelClass(line: string) {
  return LEVEL.find(([re]) => re.test(line))?.[1] ?? "";
}

export const toolButton = (on: boolean) =>
  `h-8 rounded-lg border px-2.5 text-sm transition-colors ${on ? "border-accent text-fg" : "border-control text-muted hover:text-fg"}`;
