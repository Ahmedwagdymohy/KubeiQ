import { expect, test } from "@playwright/test";

/**
 * An install that runs only Cluster Manager (ADR 0037). The server's answer about its products is
 * changed on the way, so this runs against any KubeiQ that the smoke test has set up.
 */
const KEY = process.env.KUBEIQ_MASTER_KEY ?? "";
const OFF = /^\/(doctor|map|security)([/?#]|$)/;

test("a product that is off leaves no way to it, and its page says so", async ({ page }) => {
  test.skip(!KEY, "Set KUBEIQ_MASTER_KEY to the master key of the KubeiQ under test");
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    if (!response.ok()) return route.fulfill({ response });
    await route.fulfill({ response, json: { ...(await response.json()), products: ["manager"] } });
  });
  await page.goto("/login");
  await page.getByLabel("Password").fill(KEY);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  const nav = page.getByRole("navigation", { name: "Main" });
  for (const path of ["/", "/manager", "/timeline", "/distribution", "/settings#alerts"]) {
    await page.goto(path);
    await expect(nav.getByRole("link", { name: "Cluster Manager" })).toBeVisible();
    await page.waitForLoadState("networkidle", { timeout: 5_000 }).catch(() => undefined);
    const links = await page.locator("a[href]").evaluateAll((all) => all.map((a) => a.getAttribute("href") ?? ""));
    expect(links.filter((href) => OFF.test(href)), path).toEqual([]);
  }
  for (const [path, name] of [["/doctor", "Cluster Doctor"], ["/map", "Cluster Map"], ["/security", "Cluster Security"]]) {
    await page.goto(path);
    await expect(page.getByText(`${name} Is Not Turned On`)).toBeVisible();
  }
  expect(errors).toEqual([]);
});
