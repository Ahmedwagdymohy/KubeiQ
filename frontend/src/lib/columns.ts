/** What a user chose for the columns of one kind. Everything not chosen follows the defaults. */
export type ColumnChoices = {
  hidden?: string[];
  order?: string[];
  /** Pixels per column id. A column without one is as wide as what it holds. */
  widths?: Record<string, number>;
};
/** The choices per kind, as saved for the user. */
export type ColumnPrefs = Record<string, ColumnChoices>;

export const MIN_COLUMN = 56;
export const MAX_COLUMN = 2000;

export const clampColumn = (px: number) => Math.round(Math.min(MAX_COLUMN, Math.max(MIN_COLUMN, px)));

/** The saved widths that can be used: a value from another version must not break the table. */
export function savedWidths(choices: ColumnChoices | undefined): Record<string, number> {
  const widths: Record<string, number> = {};
  for (const [id, px] of Object.entries(choices?.widths ?? {})) {
    if (typeof px === "number" && Number.isFinite(px)) widths[id] = clampColumn(px);
  }
  return widths;
}

/**
 * The widths after resizing the last of `measured` to `px`. The columns before it are kept at the
 * width they have on screen: columns without a width share the spare room of the table, so the
 * edge would otherwise move away from the pointer. They are rounded up, so nothing that fitted is
 * cut. The columns after it stay flexible.
 */
export function resizeColumn(
  widths: Record<string, number>,
  measured: { id: string; px: number }[],
  px: number,
): Record<string, number> {
  const next = { ...widths };
  measured.forEach((column, i) => {
    next[column.id] = clampColumn(i === measured.length - 1 ? px : Math.ceil(column.px));
  });
  return next;
}

/** Save some choices of a kind and keep its others. `null` forgets one; a kind with none is dropped. */
export function withChoices(
  prefs: ColumnPrefs,
  kind: string,
  patch: { [K in keyof ColumnChoices]?: ColumnChoices[K] | null },
): ColumnPrefs {
  const merged = { ...prefs[kind], ...patch };
  const kept = Object.fromEntries(
    Object.entries(merged).filter(([key, value]) => value && (key !== "widths" || Object.keys(value).length > 0)),
  ) as ColumnChoices;
  const next = { ...prefs };
  if (Object.keys(kept).length > 0) next[kind] = kept;
  else delete next[kind];
  return next;
}
