"use client";

import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { GripIcon } from "@/components/icons";
import { useMediaQuery } from "@/components/shared/use-media-query";
import { dropTarget, GRID_COLUMNS, spanOf, type PlacedCard } from "@/lib/overview-layout";

/** From this width the cards sit on the grid and can be arranged; below it they are a plain list. */
export const ARRANGE_FROM = "(min-width: 1280px)";
const VERY_WIDE = "(min-width: 1536px)";
const GAP = 16;
/** Height of a row of the stacked grid; a card spans as many as it needs. */
const ROW = 4;
/** Closer than this to the edge of the page, a dragged card scrolls it. */
const EDGE = 60;

export type GridCard = PlacedCard & {
  label: string;
  node: ReactNode;
  /** While arranging, what is inside keeps working (it holds cards of its own). */
  live?: boolean;
};

type Drag = { id: string; target: { id: string; after: boolean } | null };

/**
 * Cards on a grid of twelve columns, in the user's order. While `editing`, a card moves by its
 * bar and gets wider or narrower by its right edge, with the pointer or the arrow keys.
 * `stacked`: a card is as tall as its content and the next one goes right under it.
 */
export function CardGrid({
  cards,
  editing,
  stacked = false,
  className,
  onMove,
  onResize,
}: {
  cards: GridCard[];
  editing: boolean;
  stacked?: boolean;
  /** The columns below 1280 px, where the grid does not apply. */
  className: string;
  /** `to` is the place among the other cards. */
  onMove: (id: string, to: number) => void;
  /** `null`: back to the usual width. */
  onResize: (id: string, w: number | null) => void;
}) {
  const grid = useRef<HTMLDivElement>(null);
  const cells = useRef(new Map<string, HTMLElement>());
  const [drag, setDrag] = useState<Drag | null>(null);
  const [draft, setDraft] = useState<{ id: string; w: number } | null>(null);
  const [said, setSaid] = useState("");
  const veryWide = useMediaQuery(VERY_WIDE);

  const move = (card: GridCard, to: number) => {
    const from = cards.indexOf(card);
    const place = Math.min(cards.length - 1, Math.max(0, to));
    if (place === from) return;
    onMove(card.id, place);
    setSaid(`${card.label} is now ${place + 1} of ${cards.length}`);
    // Keep the moved card in view, wherever it went.
    requestAnimationFrame(() => cells.current.get(card.id)?.scrollIntoView({ block: "nearest" }));
  };

  /** Where a card dropped at this point goes; nowhere when that is its own place. */
  const targetAt = (id: string, x: number, y: number): Drag["target"] => {
    const boxes = cards.map((c) => {
      const { left, top, width, height } = cells.current.get(c.id)!.getBoundingClientRect();
      return { id: c.id, left, top, width, height };
    });
    const target = dropTarget(boxes, x, y);
    return target && target.id !== id ? target : null;
  };

  const drop = (card: GridCard, target: Drag["target"]) => {
    if (!target) return;
    const others = cards.filter((c) => c.id !== card.id);
    move(card, others.findIndex((c) => c.id === target.id) + (target.after ? 1 : 0));
  };

  return (
    <>
      <div
        ref={grid}
        className={`grid grid-cols-1 gap-4 xl:grid-cols-12 ${stacked ? "xl:auto-rows-[4px] xl:gap-y-0" : ""} ${className}`}
      >
        {cards.map((card, i) => {
          const chosen = draft?.id === card.id ? draft.w : card.w;
          const usual = veryWide ? (card.wide ?? card.span) : card.span;
          const target = drag?.target?.id === card.id ? drag.target : null;
          return (
            <Cell
              key={card.id}
              stacked={stacked}
              dragged={drag?.id === card.id}
              register={(el) => {
                if (el) cells.current.set(card.id, el);
                else cells.current.delete(card.id);
              }}
              style={{ "--w": chosen ?? card.span, "--wide": chosen ?? card.wide ?? card.span } as CSSProperties}
              frame={editing ? `rounded-xl border border-dashed border-control bg-surface p-1.5 ${card.min < GRID_COLUMNS ? "pr-4" : ""}` : ""}
            >
              {editing && (
                <>
                  <MoveBar
                    label={card.label}
                    onStep={(by) => move(card, by === "first" ? 0 : by === "last" ? cards.length : i + by)}
                    onDrag={(x, y) => {
                      const next = targetAt(card.id, x, y);
                      setDrag((d) =>
                        d?.id === card.id && d.target?.id === next?.id && d.target?.after === next?.after ? d : { id: card.id, target: next },
                      );
                    }}
                    onDrop={(x, y) => {
                      setDrag(null);
                      drop(card, targetAt(card.id, x, y));
                    }}
                    onCancel={() => setDrag(null)}
                  />
                  {card.min < GRID_COLUMNS && (
                    <WidthHandle
                      label={card.label}
                      w={chosen ?? usual}
                      min={card.min}
                      spanAt={(px) => Math.min(GRID_COLUMNS, Math.max(card.min, spanOf(px, grid.current!.clientWidth, GAP)))}
                      onDraft={(w) => setDraft(w === null ? null : { id: card.id, w })}
                      onChange={(w) => {
                        // The draft stays until the saved width is on screen, so the card does not jump back.
                        setDraft(w === null ? null : { id: card.id, w });
                        onResize(card.id, w);
                        setTimeout(() => setDraft(null));
                      }}
                    />
                  )}
                </>
              )}
              <div inert={editing && !card.live} className="flex min-w-0 flex-1 flex-col">
                {card.node}
              </div>
              {target && <DropLine after={target.after} flat={stacked || (chosen ?? usual) === GRID_COLUMNS} />}
            </Cell>
          );
        })}
      </div>
      {editing && (
        <p role="status" className="sr-only">
          {said}
        </p>
      )}
    </>
  );
}

function Cell({
  stacked,
  dragged,
  frame,
  register,
  style,
  children,
}: {
  stacked: boolean;
  dragged: boolean;
  /** How the card is framed while arranging. */
  frame: string;
  register: (el: HTMLElement | null) => void;
  style: CSSProperties;
  children: ReactNode;
}) {
  const cell = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  // A stacked card spans the rows its content needs, measured before the first paint and after
  // every change (a row that opens, a list that grows).
  useEffect(() => {
    if (!stacked || !content.current) return;
    const watch = new ResizeObserver(([entry]) => {
      const height = entry.borderBoxSize[0].blockSize;
      cell.current?.style.setProperty("--rows", String(Math.ceil((height + GAP) / ROW)));
    });
    watch.observe(content.current);
    return () => watch.disconnect();
  }, [stacked]);
  return (
    <div
      ref={(el) => {
        cell.current = el;
        register(el);
        return () => {
          cell.current = null;
          register(null);
        };
      }}
      style={style}
      className={`relative flex min-w-0 flex-col xl:[grid-column:span_var(--w)] 2xl:[grid-column:span_var(--wide)] ${
        stacked ? "xl:self-start xl:[grid-row:span_var(--rows,120)]" : ""
      } ${dragged ? "opacity-40" : ""}`}
    >
      <div
        ref={content}
        className={`relative flex min-w-0 flex-col ${stacked ? "" : "flex-1"} ${frame}`}
      >
        {children}
      </div>
    </div>
  );
}

/** Where the dragged card would go: a line at the edge of the card beside it. */
function DropLine({ after, flat }: { after: boolean; flat: boolean }) {
  const side = flat
    ? `inset-x-0 h-[3px] ${after ? "-bottom-2.5" : "-top-2.5"}`
    : `inset-y-0 w-[3px] ${after ? "-right-2.5" : "-left-2.5"}`;
  return <span aria-hidden="true" className={`absolute rounded-full bg-accent ${side}`} />;
}

/**
 * The bar above a card: drag it, or focus it and use the arrow keys. The card stays where it is
 * while its name follows the pointer, because a card can be larger than the screen.
 */
function MoveBar({
  label,
  onStep,
  onDrag,
  onDrop,
  onCancel,
}: {
  label: string;
  onStep: (by: number | "first" | "last") => void;
  onDrag: (x: number, y: number) => void;
  onDrop: (x: number, y: number) => void;
  onCancel: () => void;
}) {
  const press = useRef<{ x: number; y: number; startX: number; startY: number; frame: number } | null>(null);
  const tag = useRef<HTMLSpanElement>(null);
  const [moving, setMoving] = useState(false);

  // Runs every frame while the card moves, so the page also scrolls under a pointer that rests at its edge.
  const follow = () => {
    const p = press.current;
    if (!p) return;
    const page = document.getElementById("sheet");
    if (page) {
      const { top, bottom } = page.getBoundingClientRect();
      if (p.y < top + EDGE) page.scrollBy(0, -12);
      else if (p.y > bottom - EDGE) page.scrollBy(0, 12);
    }
    if (tag.current) tag.current.style.transform = `translate(${p.x + 12}px, ${p.y + 12}px)`;
    onDrag(p.x, p.y);
    p.frame = requestAnimationFrame(follow);
  };
  /** Stop, and say where the pointer was if the card was moving. */
  const end = () => {
    const p = press.current;
    press.current = null;
    setMoving(false);
    if (!p?.frame) return null;
    cancelAnimationFrame(p.frame);
    return p;
  };
  useEffect(
    () => () => {
      if (press.current) cancelAnimationFrame(press.current.frame);
      press.current = null;
    },
    [],
  );

  return (
    <>
      <button
        type="button"
        aria-label={`Move ${label}`}
        title="Drag to move"
        onKeyDown={(e) => {
          if (e.key === "Escape" && press.current) {
            e.stopPropagation();
            end();
            return onCancel();
          }
          const by = (
            { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1, Home: "first", End: "last" } as Record<string, number | "first" | "last">
          )[e.key];
          if (by === undefined) return;
          e.preventDefault();
          onStep(by);
        }}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          press.current = { x: e.clientX, y: e.clientY, startX: e.clientX, startY: e.clientY, frame: 0 };
        }}
        onPointerMove={(e) => {
          const p = press.current;
          if (!p) return;
          p.x = e.clientX;
          p.y = e.clientY;
          // A click with a shaking hand is not a drag.
          if (p.frame || Math.hypot(p.x - p.startX, p.y - p.startY) < 5) return;
          setMoving(true);
          follow();
        }}
        onPointerUp={() => {
          const p = end();
          if (p) onDrop(p.x, p.y);
        }}
        onPointerCancel={() => {
          end();
          onCancel();
        }}
        className="mb-1.5 flex h-8 w-full shrink-0 cursor-grab touch-none select-none items-center gap-2 rounded-lg px-2 text-left text-sm font-medium text-muted transition-colors hover:bg-surface-2 hover:text-fg active:cursor-grabbing"
      >
        <GripIcon className="shrink-0" />
        <span className="truncate">{label}</span>
      </button>
      {moving &&
        createPortal(
          <span
            ref={tag}
            aria-hidden="true"
            className="pointer-events-none fixed left-0 top-0 z-50 flex h-9 max-w-72 items-center gap-2 rounded-lg border border-accent bg-bg px-3 text-sm font-medium text-fg shadow-overlay"
            style={{ transform: "translate(-999px, 0)" }}
          >
            <GripIcon className="shrink-0" />
            <span className="truncate">{label}</span>
          </span>,
          document.body,
        )}
    </>
  );
}

/** The right edge of a card: drag it, or focus it and use the arrow keys. */
function WidthHandle({
  label,
  w,
  min,
  spanAt,
  onDraft,
  onChange,
}: {
  label: string;
  w: number;
  min: number;
  spanAt: (px: number) => number;
  onDraft: (w: number | null) => void;
  onChange: (w: number | null) => void;
}) {
  const press = useRef<{ x: number; px: number; from: number; w: number } | null>(null);
  return (
    <div
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label={`Width of ${label}`}
      aria-valuemin={min}
      aria-valuemax={GRID_COLUMNS}
      aria-valuenow={w}
      aria-valuetext={`${w} of ${GRID_COLUMNS} columns`}
      title="Drag to change the width, double-click for the usual one"
      onKeyDown={(e) => {
        if (e.key === "Escape" && press.current) {
          e.stopPropagation();
          press.current = null;
          return onDraft(null);
        }
        if (e.key === "Enter") {
          e.preventDefault();
          return onChange(null);
        }
        const next = { ArrowLeft: w - 1, ArrowRight: w + 1, Home: min, End: GRID_COLUMNS }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        if (next !== w && next >= min && next <= GRID_COLUMNS) onChange(next);
      }}
      onDoubleClick={() => onChange(null)}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        press.current = { x: e.clientX, px: e.currentTarget.parentElement!.getBoundingClientRect().width, from: w, w };
      }}
      onPointerMove={(e) => {
        const p = press.current;
        if (!p) return;
        const next = spanAt(p.px + e.clientX - p.x);
        if (next === p.w) return;
        p.w = next;
        onDraft(next);
      }}
      onPointerUp={() => {
        const p = press.current;
        press.current = null;
        if (p && p.w !== p.from) onChange(p.w);
        else onDraft(null);
      }}
      onPointerCancel={() => {
        press.current = null;
        onDraft(null);
      }}
      className="group/edge absolute inset-y-0 right-0 z-10 flex w-4 cursor-ew-resize touch-none select-none items-center justify-center"
    >
      <span className="h-10 w-1 rounded-full bg-control transition-colors group-hover/edge:bg-accent" />
    </div>
  );
}
