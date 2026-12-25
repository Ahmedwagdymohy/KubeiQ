"use client";

import { useRef, useState } from "react";

import { clampColumn, MAX_COLUMN, MIN_COLUMN, resizeColumn } from "@/lib/columns";

const STEP = 10;
const BIG_STEP = 50;

/** The width of the column at `index` lives in this variable on the table; without it the browser decides. */
const variable = (index: number) => `--col-${index}`;

/** The table's style: one variable per column that has a width. */
export function widthVariables(ids: string[], widths: Record<string, number>): React.CSSProperties {
  return Object.fromEntries(ids.flatMap((id, i) => (widths[id] ? [[variable(i), `${widths[id]}px`]] : [])));
}

/** A cell's style. `max` is where a column without a width starts to cut its text. */
export function cellWidth(index: number, max?: number): React.CSSProperties {
  const width = `var(${variable(index)})`;
  return { width, minWidth: width, maxWidth: `var(${variable(index)}, ${max ? `${max}px` : "none"})` };
}

/**
 * The edge of a header: drag it, or focus it and use the arrow keys; double-click or Enter gives
 * the column its own width back. While it moves only the table's variables change, so a long live
 * list is not rendered again for every pixel; the result is saved once, at the end.
 */
export function ColumnResizer({
  index,
  ids,
  label,
  widths,
  onChange,
}: {
  index: number;
  /** The columns on screen, in order. */
  ids: string[];
  label: string;
  widths: Record<string, number>;
  onChange: (widths: Record<string, number>) => void;
}) {
  const [now, setNow] = useState<number | null>(null);
  /** The change in progress: the table, what its columns measured at the start, the latest width. */
  const change = useRef<{ table: HTMLTableElement; measured: { id: string; px: number }[]; px: number; startX: number } | null>(null);
  const id = ids[index];

  const draw = (table: HTMLTableElement, next: Record<string, number>) => {
    ids.forEach((column, i) => {
      if (next[column]) table.style.setProperty(variable(i), `${next[column]}px`);
      else table.style.removeProperty(variable(i));
    });
  };
  const measure = (handle: HTMLElement) => handle.closest("th")!.getBoundingClientRect().width;

  const begin = (handle: HTMLElement, startX = 0) => {
    const table = handle.closest("table")!;
    const headers = [...table.querySelectorAll<HTMLElement>("thead th")].slice(0, index + 1);
    const measured = headers.map((th, i) => ({ id: ids[i], px: th.getBoundingClientRect().width }));
    change.current = { table, measured, px: clampColumn(measured[index].px), startX };
    return change.current;
  };
  const to = (px: number) => {
    const c = change.current;
    if (!c) return;
    c.px = clampColumn(px);
    draw(c.table, resizeColumn(widths, c.measured, c.px));
  };
  const save = () => {
    const c = change.current;
    change.current = null;
    if (!c || c.px === clampColumn(c.measured[index].px)) return;
    setNow(c.px);
    onChange(resizeColumn(widths, c.measured, c.px));
  };
  const cancel = () => {
    if (change.current) draw(change.current.table, widths);
    change.current = null;
  };
  const reset = () => {
    cancel();
    if (!widths[id]) return;
    const next = { ...widths };
    delete next[id];
    setNow(null);
    onChange(next);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      if (change.current) e.stopPropagation();
      return cancel();
    }
    if (e.key === "Enter") {
      e.preventDefault();
      return reset();
    }
    const step = e.shiftKey ? BIG_STEP : STEP;
    const by = e.key === "ArrowRight" ? step : e.key === "ArrowLeft" ? -step : null;
    if (by === null) return;
    e.preventDefault();
    const c = change.current ?? begin(e.currentTarget);
    to(c.px + by);
    setNow(c.px);
  };

  return (
    <div
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label={`Width of ${label}`}
      aria-valuemin={MIN_COLUMN}
      aria-valuemax={MAX_COLUMN}
      aria-valuenow={now ?? widths[id] ?? MIN_COLUMN}
      aria-valuetext={now || widths[id] ? `${now ?? widths[id]} pixels` : "Fits its content"}
      title="Drag to resize, double-click to fit"
      onFocus={(e) => setNow(clampColumn(measure(e.currentTarget)))}
      onBlur={() => {
        save();
        setNow(null);
      }}
      onKeyDown={onKeyDown}
      onKeyUp={(e) => (e.key === "ArrowLeft" || e.key === "ArrowRight") && save()}
      onDoubleClick={reset}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        begin(e.currentTarget, e.clientX);
      }}
      onPointerMove={(e) => {
        const c = change.current;
        if (c && e.currentTarget.hasPointerCapture(e.pointerId)) to(c.measured[index].px + e.clientX - c.startX);
      }}
      onPointerUp={save}
      onPointerCancel={cancel}
      className="absolute inset-y-0 right-0 z-10 flex w-2.5 cursor-col-resize touch-none select-none justify-end focus-visible:[outline-offset:-2px] pointer-coarse:w-5"
    >
      <span className="my-2 w-px bg-control opacity-0 transition-opacity group-hover/head:opacity-100 pointer-coarse:opacity-100" />
    </div>
  );
}
