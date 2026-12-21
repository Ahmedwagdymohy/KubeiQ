import { defineConfig } from "@playwright/test";

// The smoke test drives a running KubeiQ (app and API) that has one cluster with the broken
// example workloads applied. See e2e/README.md for how to start one.
export default defineConfig({
  testDir: "./e2e",
  timeout: 180_000,
  expect: { timeout: 20_000 },
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.KUBEIQ_URL ?? "http://localhost:3000",
    // Set PW_CHANNEL=chrome to use the Chrome already on the machine.
    channel: process.env.PW_CHANNEL || undefined,
    viewport: { width: 1440, height: 900 },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
});
