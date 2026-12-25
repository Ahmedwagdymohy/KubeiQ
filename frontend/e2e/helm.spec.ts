import { expect, test } from "@playwright/test";

import type { HelmObject, HelmRelease, WorkloadHealth } from "@/lib/api";
import { chartText, objectHealth, objectHref, releaseHref, releaseStatus } from "@/lib/helm";

/** How a Helm release and its objects are described. Needs no browser and no running KubeiQ. */

const release = (over: Partial<HelmRelease>) => ({ status: "deployed", advice: null, charts: [], ...over }) as HelmRelease;
const advice = (tone: "critical" | "info") => ({ tone, title: "", text: "", commands: [] });
const object = (kind: string, namespace: string | null = "shop"): HelmObject => ({ group: "", version: "v1", resource: "x", kind, namespace, name: "web" });
const health = (over: object = {}) => ({ unhealthy: [], gaps: [], ...over }) as unknown as WorkloadHealth;

test("a change that was cut off is stuck, one that is going on is not", () => {
  expect(releaseStatus(release({ status: "pending-upgrade", advice: advice("critical") })).label).toBe("Stuck");
  expect(releaseStatus(release({ status: "pending-upgrade", advice: advice("info") })).label).toBe("Upgrading");
  expect(releaseStatus(release({ status: "failed", advice: advice("critical") }))).toEqual({ label: "Failed", tone: "bad" });
  expect(releaseStatus(release({ status: null })).label).toBe("Unknown");
});

test("health comes from the shared answer and is never guessed", () => {
  const sick = { ref: "Deployment/shop/web", status: "failing", reason: "Image not found", broken: "Service/shop/web" };
  expect(objectHealth(object("Deployment"), health({ unhealthy: [sick] }))).toEqual({ state: "failing", reason: "Image not found" });
  expect(objectHealth(object("Service"), health({ unhealthy: [sick] }))?.state).toBe("failing");
  expect(objectHealth(object("Deployment", "other"), health({ unhealthy: [sick] }))?.state).toBe("healthy");
  expect(objectHealth(object("Deployment"), undefined)?.state).toBe("unknown");
  expect(objectHealth(object("Deployment"), health({ gaps: [{}] }))?.state).toBe("unknown");
  expect(objectHealth(object("ConfigMap"), health())).toBeNull();
});

test("charts and links", () => {
  const charts = [{ label: "", name: "postgresql", version: "15.5.0" }, { label: "", name: "web", version: null }];
  expect(chartText(release({ charts }))).toBe("postgresql 15.5.0, web");
  expect(releaseHref("a/b", "shop", "web")).toBe("/manager?cluster=a%2Fb&namespace=shop&kind=helm&name=web&in=shop");
  expect(objectHref("c", object("ClusterRole", null))).toBe("/manager?cluster=c&namespace=&kind=core%2Fv1%2Fx&name=web");
});
