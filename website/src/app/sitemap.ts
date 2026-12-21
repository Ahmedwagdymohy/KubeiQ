import type { MetadataRoute } from "next";

import { ROUTES, SITE_URL } from "@/lib/site";

// Written once at build time: the site is a static export.
export const dynamic = "force-static";

export default function sitemap(): MetadataRoute.Sitemap {
  return ROUTES.map((route) => ({
    url: `${SITE_URL}${route === "/" ? "" : route}`,
    changeFrequency: "weekly",
    priority: route === "/" ? 1 : route === "/install" ? 0.9 : 0.7,
  }));
}
