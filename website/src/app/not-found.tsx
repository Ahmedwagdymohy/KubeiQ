import type { Metadata } from "next";
import Link from "next/link";

import { HelmWheel } from "@/components/helm-wheel";
import { Action } from "@/components/ui";
import { PAGES, PRODUCTS } from "@/lib/site";

export const metadata: Metadata = {
  title: "Page Not Found",
  description: "This page is not on the chart.",
  robots: { index: false },
};

const link = "underline decoration-transparent decoration-2 underline-offset-4 transition-colors hover:decoration-current";

export default function NotFound() {
  return (
    <section className="relative flex flex-1 flex-col overflow-hidden bg-field text-field-ink">
      <div aria-hidden className="pointer-events-none absolute -right-[40vw] top-[6svh] aspect-square w-[110vw] md:-right-[10vw] md:-top-[24svh] md:w-[min(58vw,960px)]">
        <HelmWheel className="h-full w-full text-field-deep" cubeColor="var(--field)" />
      </div>
      <div className="frame relative flex flex-col items-start gap-8 pb-[clamp(64px,9vw,128px)] pt-[11svh] md:pt-[13svh]">
        <h1 className="shout text-[19vw] md:text-[clamp(80px,12vw,190px)]">
          <span className="block">Off the</span>
          <span className="block">Chart</span>
        </h1>
        <p className="max-w-[40ch] text-[19px] font-medium leading-snug md:text-xl">
          There is no page at this address. It may have moved, or the link was mistyped
        </p>
        <Action href="/" tone="ink" className="w-full sm:w-auto">
          Back to the Home Page
        </Action>
        <nav aria-label="Pages" className="flex flex-wrap gap-x-7 gap-y-3 text-lg font-semibold">
          {PRODUCTS.map((p) => (
            <Link key={p.slug} href={`/products/${p.slug}`} className={link}>
              {p.name}
            </Link>
          ))}
          {PAGES.map((p) => (
            <Link key={p.href} href={p.href} className={link}>
              {p.label}
            </Link>
          ))}
        </nav>
      </div>
    </section>
  );
}
