import type { ReactNode } from "react";

import { HelmWheel } from "@/components/helm-wheel";
import { rise } from "@/components/ui";

/**
 * The poster hero for a page with no picture: the cyan field, the helm wheel turning behind, the
 * shout and one sentence, then whatever the page puts under it (a form, links). Everything is on
 * the field, so text and controls use the field's ink.
 */
export function PlainHero({
  lines,
  sentence,
  size = "title",
  children,
}: {
  lines: string[];
  sentence: ReactNode;
  size?: "shout" | "title";
  children?: ReactNode;
}) {
  return (
    <section data-reveal="now" className="relative overflow-hidden bg-field text-field-ink">
      <div
        aria-hidden
        className="pointer-events-none absolute -right-[40vw] top-[10svh] aspect-square w-[110vw] md:-right-[10vw] md:-top-[30svh] md:w-[min(58vw,960px)]"
      >
        <div data-turn="70" className="h-full w-full will-change-transform">
          <HelmWheel className="h-full w-full text-field-deep" cubeColor="var(--field)" />
        </div>
      </div>
      <div className="frame relative flex flex-col items-start gap-8 pb-[clamp(56px,8vw,120px)] pt-[9svh] md:pt-[11svh]">
        <h1
          className={`shout ${
            size === "shout" ? "text-[19vw] md:text-[clamp(80px,12vw,190px)]" : "text-[15vw] md:text-[clamp(64px,9vw,150px)]"
          }`}
        >
          {lines.map((line, i) => (
            <span key={line} data-rise style={rise(i)} className="block">
              {line}
            </span>
          ))}
        </h1>
        <p data-rise style={rise(2)} className="max-w-[44ch] text-[19px] font-medium leading-snug md:text-xl">
          {sentence}
        </p>
        {children && (
          <div data-rise style={rise(3)} className="flex w-full flex-col items-start gap-6">
            {children}
          </div>
        )}
      </div>
    </section>
  );
}
