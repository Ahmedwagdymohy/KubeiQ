import { InstallBand } from "@/components/install-band";
import { PlainHero } from "@/components/plain-hero";
import { TextLink } from "@/components/ui";
import { longDate, releases, type Block, type Span } from "@/lib/changelog";
import { pageMeta } from "@/lib/meta";
import { GITHUB_URL } from "@/lib/site";

export const metadata = pageMeta({
  title: "Changelog",
  description: "Every KubeiQ release with its date: what was added, changed and fixed, and what was not tested yet.",
  path: "/changelog",
  share: "changelog",
});

function Spans({ spans }: { spans: Span[] }) {
  return (
    <>
      {spans.map((span, i) =>
        span.kind === "bold" ? (
          <strong key={i} className="font-bold text-fg">
            {span.text}
          </strong>
        ) : span.kind === "code" ? (
          <code key={i} className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-[0.88em] [overflow-wrap:anywhere]">
            {span.text}
          </code>
        ) : span.kind === "link" ? (
          <a key={i} href={span.href} className="font-semibold underline decoration-2 underline-offset-4 hover:text-accent">
            {span.text}
          </a>
        ) : (
          span.text
        ),
      )}
    </>
  );
}

function BlockView({ block }: { block: Block }) {
  if (block.kind === "heading") {
    return <h3 className="pt-6 text-2xl font-extrabold tracking-[-0.02em] first:pt-0">{block.text}</h3>;
  }
  if (block.kind === "paragraph") {
    return (
      <p className="max-w-[70ch] text-lg leading-relaxed">
        <Spans spans={block.spans} />
      </p>
    );
  }
  return (
    <ul className="flex max-w-[70ch] list-disc flex-col gap-3 pl-5 text-lg leading-relaxed marker:text-subtle">
      {block.items.map((item, i) => (
        <li key={i}>
          <Spans spans={item} />
        </li>
      ))}
    </ul>
  );
}

export default function ChangelogPage() {
  const all = releases();
  return (
    <>
      <PlainHero
        lines={["What", "Changed"]}
        sentence="Every release with its date, in the words of the changelog in the repository. Each one says what was not tested yet"
      >
        <nav aria-label="Releases" className="flex flex-wrap gap-x-6 gap-y-2 text-lg font-bold">
          {all.map((r) => (
            <TextLink key={r.version} href={`#v${r.version}`}>
              {r.version}
            </TextLink>
          ))}
        </nav>
      </PlainHero>

      <div className="frame flex flex-col">
        {all.map((release, i) => (
          <article
            key={release.version}
            id={`v${release.version}`}
            className={`bleed grid scroll-mt-8 gap-6 py-[clamp(48px,6vw,96px)] md:grid-cols-12 ${i % 2 === 1 ? "bg-surface" : ""}`}
          >
            <header className="flex flex-col gap-2 md:col-span-4">
              <h2 className="text-[clamp(48px,6vw,96px)] font-extrabold leading-[0.9] tracking-[-0.04em]">{release.version}</h2>
              <p className="text-lg font-semibold text-muted">
                <time dateTime={release.date}>{longDate(release.date)}</time>
              </p>
            </header>
            <div className="flex min-w-0 flex-col gap-4 text-muted md:col-span-8">
              {release.blocks.map((block, b) => (
                <BlockView key={b} block={block} />
              ))}
            </div>
          </article>
        ))}
      </div>

      <section className="frame flex flex-col items-start gap-4 pt-[clamp(48px,6vw,96px)]">
        <p className="max-w-[52ch] text-lg leading-relaxed">
          The changelog lives in the repository, next to the code it describes. Releases are tagged there too
        </p>
        <TextLink href={`${GITHUB_URL}/releases`} className="text-lg font-bold decoration-current/40">
          See the Releases on GitHub
        </TextLink>
      </section>

      <InstallBand />
    </>
  );
}
