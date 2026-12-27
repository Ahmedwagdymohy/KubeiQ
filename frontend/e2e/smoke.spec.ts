import { expect, test, type Page } from "@playwright/test";

/**
 * The path a new user takes, end to end: sign in, create the project, add the cluster, run an
 * investigation, open an issue, open the object behind it.
 *
 * Needs a fresh KubeiQ with one cluster whose `kubeiq-demo` namespace holds
 * examples/broken-workloads, and no AI model (the rules must be enough).
 */
const KEY = process.env.KUBEIQ_MASTER_KEY ?? "";
const SHOTS = process.env.KUBEIQ_SHOTS; // a folder: also save a screenshot of every step

async function shot(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

test("sign in, welcome, scan, open an issue, open the object", async ({ page }) => {
  test.skip(!KEY, "Set KUBEIQ_MASTER_KEY to the master key of the KubeiQ under test");
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  // Signed-out visitors land on the sign-in page.
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign In" })).toBeVisible();
  await shot(page, "01-sign-in");
  await page.getByLabel("Password").fill(KEY);
  await page.getByRole("button", { name: "Sign In" }).click();

  // First sign-in: Welcome. One click creates the project, then the cluster joins it.
  await expect(page).toHaveURL(/\/welcome/);
  await shot(page, "02-welcome");
  await page.getByRole("button", { name: "Create Project" }).click();
  await expect(page.getByRole("heading", { name: /Add Clusters to/ })).toBeVisible();
  const cluster = page.getByRole("checkbox").first();
  await cluster.click(); // saved on the server, then shown as checked
  await expect(page.getByRole("button", { name: "Open KubeiQ" })).toBeVisible();
  await shot(page, "03-welcome-clusters");
  await page.getByRole("button", { name: "Open KubeiQ" }).click();

  // Overview says what is failing, and the status bar agrees with it.
  await expect(page.getByRole("heading", { name: "Needs Attention" })).toBeVisible();
  // Between two restarts the crashing pod runs for a moment: then it is degraded, not failing.
  await expect(page.getByText(/\d+ (failing|degraded)/).first()).toBeVisible();
  await shot(page, "04-overview");

  // Cluster Doctor: scan the demo namespace with no model.
  await page.goto("/doctor");
  await page.getByRole("button", { name: /kubeiq-demo/ }).first().click();
  const issue = page.getByRole("button", { name: /payment/ }).first();
  await expect(issue).toBeVisible({ timeout: 120_000 });
  await shot(page, "05-doctor-results");

  // Open an issue: the root cause and a complete fix command.
  await issue.click();
  await expect(page.getByText("Environment variable DATABASE_URL is missing").first()).toBeVisible();
  await expect(page.getByText(/kubectl set env deployment\/payment DATABASE_URL=/).first()).toBeVisible();
  await shot(page, "06-doctor-issue");

  // Share it: the message is ready to copy, and on paper there is the report without the app.
  await page.getByRole("button", { name: "Share this issue" }).click();
  await expect(page.getByRole("menuitem", { name: "Copy for Slack" })).toBeVisible();
  await page.keyboard.press("Escape");
  const report = page.locator(".print-report");
  await expect(report).toBeHidden();
  await page.emulateMedia({ media: "print" });
  await expect(report.getByRole("heading", { name: /Incident Report/ })).toBeVisible();
  await expect(page.getByRole("navigation").first()).toBeHidden();
  await page.emulateMedia({ media: "screen" });

  // Open the object behind it in Cluster Manager.
  await page.getByRole("link", { name: /Open .*payment.* in Cluster Manager/ }).first().click();
  await expect(page).toHaveURL(/\/manager\?.*name=payment/);
  await expect(page.getByRole("tab", { name: "Overview" })).toBeVisible();
  await shot(page, "07-manager-object");

  expect(errors, "no uncaught errors in the page").toEqual([]);
});

const PAGES = ["/", "/doctor", "/map", "/manager", "/security", "/timeline", "/distribution", "/settings"];
const LATE_MS = 4000;

/**
 * A slow connection must not break a page: the app shell comes to life first and its requests
 * are answered before the page's own code arrives. The page then has data on its first render,
 * which must not clash with the HTML the server sent. Runs after the test above,
 * which sets KubeiQ up.
 */
test("pages survive their code arriving late", async ({ page, context }) => {
  test.skip(!KEY, "Set KUBEIQ_MASTER_KEY to the master key of the KubeiQ under test");
  await page.goto("/login");
  await page.getByLabel("Password").fill(KEY);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  // A script every page loads belongs to the shell; the rest is a page's own code.
  const scripts = await Promise.all(
    PAGES.map(async (path) => {
      const html = await (await context.request.get(path)).text();
      return new Set(html.match(/[\w%.~-]+\.js(?=["\\?])/g) ?? []);
    }),
  );
  const own = new Set(scripts.flatMap((s) => [...s]).filter((name) => !scripts.every((s) => s.has(name))));

  const errors: string[] = [];
  const delayed = new Set<string>();
  await Promise.all(
    PAGES.map(async (path) => {
      const tab = await context.newPage();
      tab.on("pageerror", (error) => errors.push(`${path}: ${error.message.split("\n")[0]}`));
      await tab.route("**/*.js*", async (route) => {
        if (own.has(new URL(route.request().url()).pathname.split("/").pop() ?? "")) {
          delayed.add(path);
          await new Promise((resolve) => setTimeout(resolve, LATE_MS));
        }
        await route.continue().catch(() => undefined); // the page may be gone already
      });
      await tab.goto(path, { waitUntil: "load" });
      await tab.waitForTimeout(LATE_MS);
      await expect(tab.getByRole("status", { name: "Signing you in" })).toHaveCount(0);
      await tab.close();
    }),
  );
  expect([...delayed].sort(), "every page's own code was delayed").toEqual([...PAGES].sort());
  expect(errors, "no hydration or uncaught errors").toEqual([]);
});
