import { expect, test } from "@playwright/test";

/**
 * Screenshots of every screen in both themes and at the narrowest supported width, for review
 * by eye. Runs only when KUBEIQ_SHOTS names a folder, after the smoke test has set KubeiQ up.
 */
const KEY = process.env.KUBEIQ_MASTER_KEY ?? "";
const SHOTS = process.env.KUBEIQ_SHOTS;
const PAGES: [string, string][] = [
  ["overview", "/"],
  ["doctor", "/doctor"],
  ["map", "/map?namespace=kubeiq-demo"],
  ["map-network", "/map?namespace=kubeiq-demo&layer=network"],
  ["manager", "/manager"],
  ["helm", "/manager?kind=helm"],
  ["security", "/security"],
  ["security-findings", "/security#findings"],
  ["security-vulnerabilities", "/security#vulnerabilities"],
  ["security-compliance", "/security#compliance"],
  ["security-network", "/security#network"],
  ["security-new", "/security#new"],
  ["security-runtime", "/security#runtime"],
  ["security-manifests", "/security#manifests"],
  ["timeline", "/timeline"],
  ["distribution", "/distribution"],
  ["settings-ai", "/settings#ai"],
  ["settings-clusters", "/settings#clusters"],
  ["settings-tokens", "/settings#tokens"],
  ["settings-license", "/settings#license"],
  ["settings-alerts", "/settings#alerts"],
  ["settings-memory", "/settings#memory"],
  ["settings-sharing", "/settings#sharing"],
  ["settings-registries", "/settings#registries"],
  ["shared-dead-link", "/shared#nothing"],
  ["settings-activity", "/settings#activity"],
];

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1440, 500]) {
    test(`tour ${scheme} ${width}`, async ({ browser }) => {
      test.skip(!KEY || !SHOTS, "Set KUBEIQ_MASTER_KEY and KUBEIQ_SHOTS");
      const context = await browser.newContext({
        colorScheme: scheme,
        viewport: { width, height: 900 },
      });
      const page = await context.newPage();
      const errors: string[] = [];
      let at = "/login";
      page.on("pageerror", (error) => errors.push(`${at}: ${error.message.split("\n")[0]}`));
      page.on("console", (message) => {
        if (message.type() === "error" && /hydrat/i.test(message.text()))
          errors.push(`${at}: ${message.text().split("\n")[0]}`);
      });
      await page.goto("/login");
      await page.getByLabel("Password").fill(KEY);
      await page.getByRole("button", { name: "Sign In" }).click();
      await expect(page).not.toHaveURL(/\/login/);
      for (const [name, path] of PAGES) {
        at = path;
        await page.goto(path);
        await page.waitForLoadState("networkidle").catch(() => undefined);
        await page.waitForTimeout(1500);
        await page.screenshot({ path: `${SHOTS}/${name}-${scheme}-${width}.png` });
      }
      expect(errors, "no uncaught or hydration errors").toEqual([]);
    });
  }
}
