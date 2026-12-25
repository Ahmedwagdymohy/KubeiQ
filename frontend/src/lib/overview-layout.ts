/**
 * The user's own arrangement of the Overview: an order and widths on a grid of twelve columns.
 * Cards flow one after another in that order, so no arrangement can make two of them overlap.
 */
export const GRID_COLUMNS = 12;

/** A card as this version of KubeiQ knows it: its usual place (the order of the list) and widths. */
export type CardSpec = {
  id: string;
  /** Columns it takes when the user did not choose; `wide` is for very wide screens. */
  span: number;
  wide?: number;
  min: number;
};
/** A card as saved: its place in the list, and its width when the user chose one. */
export type SavedCard = { id: string; w?: number };
export type PlacedCard = CardSpec & { w?: number };

const clampSpan = (w: number, min: number) => Math.round(Math.min(GRID_COLUMNS, Math.max(min, w)));

function readCards(saved: unknown): SavedCard[] {
  if (!Array.isArray(saved)) return [];
  const seen = new Set<string>();
  return saved.filter((c): c is SavedCard => {
    if (typeof c?.id !== "string" || seen.has(c.id)) return false;
    seen.add(c.id);
    return true;
  });
}

/**
 * The cards in the user's order. A card the saved layout does not know (a newer version, a new
 * cluster) appears after the card it usually follows; one that is gone is left out.
 */
export function placeCards(cards: CardSpec[], saved: unknown): PlacedCard[] {
  const known = new Map(cards.map((c) => [c.id, c]));
  const placed: PlacedCard[] = readCards(saved).flatMap(({ id, w }) => {
    const card = known.get(id);
    if (!card) return [];
    return [typeof w === "number" && Number.isFinite(w) ? { ...card, w: clampSpan(w, card.min) } : card];
  });
  if (placed.length === 0) return cards;
  cards.forEach((card, i) => {
    if (placed.some((p) => p.id === card.id)) return;
    const before = i > 0 ? placed.findIndex((p) => p.id === cards[i - 1].id) : -1;
    placed.splice(before + 1, 0, card);
  });
  return placed;
}

const toSaved = ({ id, w }: SavedCard): SavedCard => (w === undefined ? { id } : { id, w });

/** What to save for these cards. Saved cards that are not on the page now keep their place. */
export function savedFrom(placed: PlacedCard[], saved: unknown): SavedCard[] {
  const result = placed.map(toSaved);
  const here = new Set(placed.map((p) => p.id));
  const old = readCards(saved);
  old.forEach((card, i) => {
    if (here.has(card.id)) return;
    const before = i > 0 ? result.findIndex((r) => r.id === old[i - 1].id) : -1;
    result.splice(before + 1, 0, toSaved(card));
  });
  return result;
}

/** The card moved to `to`, counted without the card itself (0 is first). */
export function moveCard<T extends { id: string }>(cards: T[], id: string, to: number): T[] {
  const card = cards.find((c) => c.id === id);
  if (!card) return cards;
  const rest = cards.filter((c) => c.id !== id);
  rest.splice(Math.min(rest.length, Math.max(0, to)), 0, card);
  return rest;
}

/** The card at a chosen width, or back at its usual one with `null`. */
export function resizeCard(cards: PlacedCard[], id: string, w: number | null): PlacedCard[] {
  return cards.map((c) => (c.id === id ? { ...c, w: w === null ? undefined : clampSpan(w, c.min) } : c));
}

/** How many columns a width in pixels is, on a grid this wide. */
export function spanOf(px: number, grid: number, gap: number): number {
  const column = (grid - gap * (GRID_COLUMNS - 1)) / GRID_COLUMNS;
  return Math.round((px + gap) / (column + gap));
}

export type Box = { id: string; left: number; top: number; width: number; height: number };

/**
 * Where a card dropped at this point goes: next to the nearest card, before it in its upper left
 * half and after it in its lower right half. That reads right for cards side by side and stacked.
 */
export function dropTarget(boxes: Box[], x: number, y: number): { id: string; after: boolean } | null {
  let nearest: Box | null = null;
  let best = Infinity;
  for (const box of boxes) {
    const dx = Math.max(box.left - x, 0, x - box.left - box.width);
    const dy = Math.max(box.top - y, 0, y - box.top - box.height);
    const distance = Math.hypot(dx, dy);
    if (distance < best) {
      best = distance;
      nearest = box;
    }
  }
  if (!nearest) return null;
  return { id: nearest.id, after: (x - nearest.left) / nearest.width + (y - nearest.top) / nearest.height > 1 };
}
