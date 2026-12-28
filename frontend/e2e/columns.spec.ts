import { expect, test } from "@playwright/test";

import { MAX_COLUMN, MIN_COLUMN, resizeColumn, savedWidths, withChoices } from "@/lib/columns";

/** Column widths of the resource tables. Needs no browser and no running KubeiQ. */

test("resizing keeps the columns before it where they are and leaves the ones after it flexible", () => {
  const measured = [
    { id: "Name", px: 312.4 },
    { id: "Status", px: 120 },
  ];
  expect(resizeColumn({ Age: 80 }, measured, 200.6)).toEqual({ Name: 313, Status: 201, Age: 80 });
});

test("a width stays between the smallest and the largest", () => {
  expect(resizeColumn({}, [{ id: "Age", px: 80 }], 3)).toEqual({ Age: MIN_COLUMN });
  expect(resizeColumn({}, [{ id: "Age", px: 80 }], 99_999)).toEqual({ Age: MAX_COLUMN });
});

test("saved widths that make no sense are ignored", () => {
  const widths = { Name: 240, Age: "wide", Node: null, IP: Number.NaN, CPU: -5 } as unknown as Record<string, number>;
  expect(savedWidths({ widths })).toEqual({ Name: 240, CPU: MIN_COLUMN });
  expect(savedWidths(undefined)).toEqual({});
});

test("widths and the other choices of a kind do not undo each other", () => {
  let prefs = withChoices({ "core/nodes": { hidden: [] } }, "core/pods", { widths: { Name: 200 } });
  prefs = withChoices(prefs, "core/pods", { hidden: ["IP"], order: ["Age", "Status"] });
  expect(prefs["core/pods"]).toEqual({ widths: { Name: 200 }, hidden: ["IP"], order: ["Age", "Status"] });
  prefs = withChoices(prefs, "core/pods", { widths: {} });
  expect(prefs["core/pods"]).toEqual({ hidden: ["IP"], order: ["Age", "Status"] });
  // Reset: nothing is left of this kind, and "nothing hidden" of another one still counts.
  prefs = withChoices(prefs, "core/pods", { hidden: null, order: null, widths: null });
  expect(prefs).toEqual({ "core/nodes": { hidden: [] } });
});

test("choosing only a width does not decide which columns are hidden", () => {
  expect(withChoices({}, "core/pods", { widths: { Name: 200 } })["core/pods"].hidden).toBeUndefined();
});
