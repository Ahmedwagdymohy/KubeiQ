import type { Metadata } from "next";

import { SITE_NAME } from "@/lib/site";

/** The picture shared links show: the headline over a real Cluster Doctor result. */
export const SHARE_IMAGE = {
  url: "/link-preview.png",
  width: 1200,
  height: 630,
  alt: "Know why it broke: KubeiQ showing a failing workload with its root cause and the fix command",
};

/**
 * Metadata for one page: title, description, its address and the preview shared links show.
 * `share` names the page's own picture in public/og (its poster hero, 1200 by 630); without it the
 * site's picture is used.
 */
export function pageMeta({
  title,
  description,
  path,
  share,
}: {
  title: string;
  description: string;
  path: string;
  share?: string;
}): Metadata {
  const image = share ? { url: `/og/${share}.jpg`, width: 1200, height: 630, alt: `${title} | ${SITE_NAME}` } : SHARE_IMAGE;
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
      images: [image],
    },
    twitter: {
      card: "summary_large_image",
      title: `${title} | ${SITE_NAME}`,
      description,
      images: [image.url],
    },
  };
}
