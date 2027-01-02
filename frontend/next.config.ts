import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  // Keep the dev badge out of screenshots; compile and runtime errors still show.
  devIndicators: false,
  cacheComponents: true,
  // The only image is our own small logo. Without resizing, the server needs no native library, so
  // one build runs on every processor (Dockerfile).
  images: { unoptimized: true },
  partialPrefetching: true,
  // The page behind a public link (ADR 0029). Its token is after the #, so it is not in here.
  headers: async () => [
    // Where a signed-in person allows an AI tool (ADR 0054): never in a frame, never cached, and
    // its address (the tool's request) is not sent on as a referrer.
    {
      source: "/oauth/authorize",
      headers: [
        { key: "X-Frame-Options", value: "DENY" },
        { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "Cache-Control", value: "no-store" },
        { key: "X-Robots-Tag", value: "noindex, nofollow" },
      ],
    },
    {
      source: "/shared",
      headers: [
        { key: "X-Robots-Tag", value: "noindex, nofollow, noarchive" },
        { key: "Referrer-Policy", value: "no-referrer" },
        { key: "Cache-Control", value: "no-store" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "X-Content-Type-Options", value: "nosniff" },
      ],
    },
  ],
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
