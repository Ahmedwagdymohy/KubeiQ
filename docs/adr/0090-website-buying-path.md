# ADR 0090: The Website's Buying Path Is Configured at Build Time

Date: 2026-12-31. Status: accepted.

## Context

The founder set the plans on 2026-12-31: Free (no user limit, 1 project, 5 clusters), Pro at $30 a
month for one installation, Enterprise by agreement, and KubeiQ Cloud as a hosted version with a
waitlist. The marketing site (`website/`) is a static export on Cloudflare Pages. There is no payment
account, no form service and no public contact address yet, and agents must not sign up for any.

## Decision

The site reads three optional values when it is built (`website/.env.example`, `website/src/lib/site.ts`):

| Value | What it does | Without it |
|---|---|---|
| `NEXT_PUBLIC_KUBEIQ_CHECKOUT_URL` | "Buy Pro" leads to this checkout page | The button says "Ask for a License" and opens `/contact?about=pro` |
| `NEXT_PUBLIC_KUBEIQ_FORM_ENDPOINT` | The waitlist (`/cloud`) and contact (`/contact`) forms POST JSON to it | The forms open the visitor's email program, or the GitHub form |
| `NEXT_PUBLIC_KUBEIQ_CONTACT_EMAIL` | Where those emails go | The public GitHub issue form, with a note that it is public |

- Only `https://` addresses are accepted; anything else is treated as unset.
- The forms send: `form`, `email`, `topic`, `clusters`, `message`, `page`. Nothing else, no tracking.
  A hidden field catches simple bots. The endpoint must answer a cross-origin POST with a 2xx status.
- Plan numbers live in one place (`FREE_LIMITS`, `PRO_LIMITS`, `PRO_PRICE` in `lib/site.ts`, kept in step with
  `docs/plans.md`); the plans block, the
  pricing table, the install page and the compare pages read them.
- The site never claims that a purchase is instant unless a checkout address is set: without one the
  pricing page says a person issues each license and that the key arrives by email within one business day.
- Comparison pages (`/compare/<tool>`) use only facts read on the other tool's own pages, dated, with
  the sources listed (`website/src/data/competitors.ts`). Not seeing a feature is never written as
  the tool lacking it.
- The changelog page is generated from the repository's `CHANGELOG.md` at build time, so it cannot
  drift from it.

## Consequences

- Going on sale is a configuration change (a repository variable in the website workflow), not a
  code change. The workflow must pass the three variables to `pnpm build`.
- The site describes the plans of the release it ships with. It must reach `main` together with the
  release that carries the new free limits and accepts license keys, not before.
- `/pricing#waitlist` stays as an anchor, because the app's "limit reached" message links to it.
