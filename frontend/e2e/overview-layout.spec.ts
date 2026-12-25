import { expect, test } from "@playwright/test";

import { dropTarget, moveCard, placeCards, resizeCard, savedFrom, spanOf, type CardSpec } from "@/lib/overview-layout";

/** The user's arrangement of the Overview. Needs no browser and no running KubeiQ. */

const card = (id: string, span = 4, min = 3): CardSpec => ({ id, span, min });
const CARDS = [card("clusters", 12, 12), card("attention", 8), card("resolved"), card("recent")];
const ids = (cards: { id: string }[]) => cards.map((c) => c.id);

test("without a saved layout the cards are in their usual place", () => {
  for (const saved of [undefined, null, [], {}, "x", [null, 3, { w: 2 }]]) expect(placeCards(CARDS, saved)).toEqual(CARDS);
});

test("a saved layout decides the order and the widths, within what a card allows", () => {
  const placed = placeCards(CARDS, [{ id: "recent", w: 1 }, { id: "clusters", w: 6 }, { id: "attention", w: 99 }, { id: "resolved" }]);
  expect(placed.map((c) => [c.id, c.w])).toEqual([["recent", 3], ["clusters", 12], ["attention", 12], ["resolved", undefined]]);
});

test("a card added in a later version appears in a saved layout, after the one it follows", () => {
  const saved = [{ id: "recent" }, { id: "attention", w: 6 }, { id: "clusters" }, { id: "resolved" }];
  const later = [card("news"), CARDS[0], CARDS[1], card("costs"), card("trends"), CARDS[2], CARDS[3]];
  expect(ids(placeCards(later, saved))).toEqual(["news", "recent", "attention", "costs", "trends", "clusters", "resolved"]);
});

test("a card that is gone or saved twice leaves no hole", () => {
  const saved = [{ id: "old" }, { id: "recent" }, { id: "recent", w: 9 }, { id: "clusters" }, { id: "attention" }, { id: "resolved" }];
  expect(ids(placeCards(CARDS, saved))).toEqual(["recent", "clusters", "attention", "resolved"]);
});

test("a card that is not shown now keeps its place when the others move", () => {
  const saved = [{ id: "resolved", w: 5 }, { id: "clusters" }, { id: "attention" }, { id: "recent" }];
  const shown = placeCards(CARDS.filter((c) => c.id !== "resolved"), saved);
  const next = savedFrom(moveCard(shown, "recent", 0), saved);
  expect(next).toEqual([{ id: "resolved", w: 5 }, { id: "recent" }, { id: "clusters" }, { id: "attention" }]);
});

test("moving counts places without the card itself and stops at the ends", () => {
  expect(ids(moveCard(CARDS, "clusters", 1))).toEqual(["attention", "clusters", "resolved", "recent"]);
  expect(ids(moveCard(CARDS, "attention", 99))).toEqual(["clusters", "resolved", "recent", "attention"]);
  expect(ids(moveCard(CARDS, "recent", -4))).toEqual(["recent", "clusters", "attention", "resolved"]);
  expect(moveCard(CARDS, "nothing", 0)).toEqual(CARDS);
});

test("a width is a number of columns, and can be given back", () => {
  // 1,000 px with gaps of 16: a column is 68.67 px.
  expect(spanOf(1000, 1000, 16)).toBe(12);
  expect(spanOf(322, 1000, 16)).toBe(4);
  expect(resizeCard(CARDS, "recent", 2)[3].w).toBe(3);
  expect(savedFrom(resizeCard(resizeCard(CARDS, "recent", 6), "recent", null), undefined)).toEqual(CARDS.map(({ id }) => ({ id })));
});

test("a card is dropped beside the nearest one, before or after it", () => {
  const boxes = [
    { id: "a", left: 0, top: 0, width: 100, height: 100 },
    { id: "b", left: 120, top: 0, width: 100, height: 100 },
  ];
  expect(dropTarget(boxes, 10, 20)).toEqual({ id: "a", after: false });
  expect(dropTarget(boxes, 90, 80)).toEqual({ id: "a", after: true });
  expect(dropTarget(boxes, 118, 10)).toEqual({ id: "b", after: false });
  expect(dropTarget(boxes, 200, 900)).toEqual({ id: "b", after: true });
  expect(dropTarget([], 0, 0)).toBeNull();
});
