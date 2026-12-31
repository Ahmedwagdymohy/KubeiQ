import Link from "next/link";
import { notFound } from "next/navigation";

import { InstallBand } from "@/components/install-band";
import { JsonLd } from "@/components/json-ld";
import { PlainHero } from "@/components/plain-hero";
import { DataTable } from "@/components/table";
import { rise, TextLink } from "@/components/ui";
import { CHECKED, competitor, COMPETITORS } from "@/data/competitors";
import { pageMeta } from "@/lib/meta";
import { RELEASE_TAG, SITE_NAME, SITE_URL } from "@/lib/site";

export const dynamicParams = false;

export function generateStaticParams() {
  return COMPETITORS.map((c) => ({ slug: c.slug }));
}

export async function generateMetadata({ params }: PageProps<"/compare/[slug]">) {
  const c = competitor((await params).slug);
  if (!c) return {};
  return pageMeta({
    title: `KubeiQ and ${c.name} Compared`,
    description: `KubeiQ next to ${c.name}, point by point: what each does better, who each suits, and the sources. As of ${CHECKED}.`,
    path: `/compare/${c.slug}`,
    share: `compare-${c.slug}`,
  });
}

const h2 = "text-[clamp(34px,4vw,60px)] font-extrabold leading-[0.98] tracking-[-0.035em]";
const h3 = "text-[clamp(26px,2.4vw,38px)] font-extrabold leading-[1.05] tracking-[-0.03em]";

export default async function VersusPage({ params }: PageProps<"/compare/[slug]">) {
  const c = competitor((await params).slug);
  if (!c) notFound();
  const others = COMPETITORS.filter((o) => o.slug !== c.slug);

  const crumbs = {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: [
      { "@type": "ListItem", position: 1, name: SITE_NAME, item: SITE_URL },
      { "@type": "ListItem", position: 2, name: "Compare", item: `${SITE_URL}/compare` },
      { "@type": "ListItem", position: 3, name: c.name, item: `${SITE_URL}/compare/${c.slug}` },
    ],
  };

  return (
    <>
      <JsonLd data={crumbs} />
      <PlainHero lines={["KubeiQ and", c.name]} sentence={c.summary[0]}>
        <p className="max-w-[44ch] text-[19px] font-medium leading-snug md:text-xl">{c.summary[1]}</p>
      </PlainHero>

      <section data-reveal className="frame flex flex-col gap-10 pt-[clamp(72px,9vw,140px)]">
        <div className="grid gap-5 md:grid-cols-12">
          <h2 data-rise className={`${h2} md:col-span-6`}>
            Point by Point
          </h2>
          <p data-rise style={rise(1)} className="max-w-[46ch] text-lg leading-relaxed md:col-span-5 md:col-start-8 md:self-end">
            KubeiQ {RELEASE_TAG.replace(/^v/, "")} next to {c.name}, as its own pages described it in {CHECKED}. Tools
            change: check theirs before you decide
          </p>
        </div>
        {/* A phone has no room for three columns: each point becomes its own short block. */}
        <dl data-rise style={rise(2)} className="flex flex-col sm:hidden">
          {c.rows.map((row, i) => (
            <div key={row.topic} className={`bleed flex flex-col gap-3 py-6 ${i % 2 === 0 ? "bg-surface" : ""}`}>
              <dt className="text-xl font-extrabold tracking-[-0.02em]">{row.topic}</dt>
              <dd className="flex flex-col gap-3 text-lg leading-snug">
                <p>
                  <span className="block text-base font-semibold text-muted">KubeiQ</span>
                  {row.kubeiq}
                </p>
                <p>
                  <span className="block text-base font-semibold text-muted">{c.name}</span>
                  {row.other}
                </p>
              </dd>
            </div>
          ))}
        </dl>
        <div data-rise style={rise(2)} className="hidden sm:block">
          <DataTable
            caption={`KubeiQ and ${c.name}, point by point`}
            minWidth={600}
            head={["", "KubeiQ", c.name]}
            rows={c.rows.map((row) => ({ key: row.topic, cells: [row.topic, row.kubeiq, row.other] }))}
          />
        </div>
      </section>

      <section data-reveal className="frame grid gap-12 pt-[clamp(96px,12vw,200px)] md:grid-cols-2 md:gap-6">
        {[
          { title: `Pick ${c.name} If`, items: c.pickOther },
          { title: "Pick KubeiQ If", items: c.pickKubeiq },
        ].map((side, i) => (
          <div key={side.title} data-rise style={rise(i)} className="flex flex-col gap-6">
            <h2 className={h3}>{side.title}</h2>
            <ul className="flex flex-col">
              {side.items.map((item, n) => (
                <li key={item} className={`px-4 py-4 text-lg leading-snug ${n % 2 === 0 ? "bg-surface" : ""}`}>
                  {item}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>

      <section data-reveal className="mt-[clamp(96px,12vw,200px)] bg-surface">
        <div className="frame grid gap-10 py-[clamp(56px,8vw,120px)] md:grid-cols-12 md:gap-6">
          <h2 data-rise className={`${h2} md:col-span-5`}>
            Where This Comes From
          </h2>
          <div data-rise style={rise(1)} className="flex max-w-[56ch] flex-col gap-5 text-lg leading-relaxed md:col-span-6 md:col-start-7">
            <p>
              What this page says about {c.name} was read on the pages below in {CHECKED}. Where a page did
              not say, this one does not guess. Is something wrong or out of date? Open an issue and it
              gets fixed
            </p>
            <ul className="flex flex-col gap-2">
              {c.sources.map((source) => (
                <li key={source.href}>
                  <a href={source.href} rel="noopener nofollow" className="font-semibold underline decoration-2 underline-offset-4">
                    {source.label}
                  </a>
                </li>
              ))}
            </ul>
            <p>
              What KubeiQ does and does not do is on the{" "}
              <Link href="/compare" className="font-semibold underline decoration-2 underline-offset-4">
                compare page
              </Link>
              , line by line
            </p>
          </div>
        </div>
      </section>

      <nav aria-label="Other comparisons" data-reveal className="frame flex flex-wrap items-baseline gap-x-8 gap-y-3 pt-[clamp(56px,7vw,110px)] text-lg font-bold">
        <span className="font-semibold text-muted">Also compared</span>
        {others.map((o) => (
          <TextLink key={o.slug} href={`/compare/${o.slug}`} className="decoration-current/40">
            {o.name}
          </TextLink>
        ))}
      </nav>

      <InstallBand />
    </>
  );
}
