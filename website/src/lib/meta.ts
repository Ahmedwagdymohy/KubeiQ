import type { Metadata } from "next";

import { SITE_NAME } from "@/lib/site";

/** The picture shared links show: a real Cluster Doctor result (1600 by 1000). */
export const SHARE_IMAGE = {
  url: "/screens/doctor-incident-dark.jpg",
  width: 1600,
  height: 1000,
  alt: "Cluster Doctor showing a failing workload with its root cause and the fix command",
};

/** Metadata for one page: title, description, its address and the preview shared links show. */
export function pageMeta({ title, description, path }: { title: string; description: string; path: string }): Metadata {
  return {
    title,
    description,
    alternates: { canonical: path },
    openGraph: {
      type: "website",
      siteName: SITE_NAME,
      title: `${title} | ${SITE_NAME}`,
      description,
      url: path,
      images: [SHARE_IMAGE],
    },
    twitter: {
      card: "summary_large_image",
      title: `${title} | ${SITE_NAME}`,
      description,
      images: [SHARE_IMAGE.url],
    },
  };
}
