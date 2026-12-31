# Product UI Review, 2027

An audit of the app (not the website) against `docs/design.md`, with the fixes that came out of it
and a checklist for new pages. Done on 0.6.0 with one kind cluster and the 18 broken example
workloads, in light and dark, at 1440, 1280, 1024, 768, 500 and 390px.

Screenshots are not in the repo. "Before" and "after" names below are files in `app-before/` and
`app-after/` of the review's screenshot folder, with the same name in both
(`<screen>-<theme>-<width>.png`).

## What Was Checked

Overview (Cards, Ledger), Cluster Doctor (empty, a finished investigation, the expanded `payment`
issue), Cluster Map, Cluster Manager (Pods, Deployments, an object, Logs, YAML), Cluster Security
(before a first scan), Timeline, Pod Distribution, all 19 Settings areas, sign-in, welcome, the
command palette, Add a Cluster, a confirmation, a toast, the phone menu, and keyboard focus on
links, buttons, tabs, inputs and selects. Contrast was measured on the rendered pages (every text
node against its real background), not only from the token values.

The app holds up well. No page scrolls sideways at any width, every pane has loading, empty and
error states, dialogs trap focus, colours come from tokens (the only literals are the Google mark
and the QR code), and the dark theme passes 4.5:1 everywhere. What was wrong sat in the shared
layer, so the fixes are few and reach every page.

## Findings

| # | Severity | Where | Finding | Before shot |
|---|----------|-------|---------|-------------|
| 1 | High | Light theme, everywhere | Status colours used as text fall under 4.5:1. Measured: "Running" pill 3.38, healthy words ("Ready", "Yes") 3.81, links on a settings panel 4.39, activity pills 4.09, links in the amber notice 4.25, "Pending" pill 4.46 | `manager-pods-dark-1440` (same pills), `settings-activity-light-1440`, `settings-license-light-1440` |
| 2 | High | Every control | The focus rule set its own `border-radius`, so a focused control changed shape: buttons went from 8px to 4px corners and inputs turned square | `login-light-500`, `focus-settings-input-light-1440`, `focus-doctor-button-light-1440` |
| 2b | Medium | Every control with `transition-colors` | The ring faded in from the text colour over 150ms, so a focused control flashed a near-black ring first | `focus-settings-input-light-1440`, `focus-doctor-select-light-1440` |
| 3 | High | Cluster Manager with an object open, 1280 to 1440px | "Filter by name" ran under the details panel | `manager-logs-light-1440`, `manager-logs-dark-1280` |
| 4 | Medium | Doctor, Map, Pod Distribution, Logs, Settings (40 selects) | Native selects showed the system arrow tight against the edge, next to the app's own chevron on the namespace picker | `doctor-result-light-1440`, `settings-ai-light-1440` |
| 5 | Medium | Cluster Security filters | Six filter fields removed the focus ring (`outline-none`) | code: `security/findings.tsx`, `vulnerabilities.tsx`, `runtime.tsx` |
| 6 | Medium | Command palette | Focus drew a square 2px box inside the card | `palette-light-1440` |
| 7 | Medium | Cluster status bar | Version, nodes and pods appeared late with nothing holding their place, while health beside them had a skeleton | `map-light-1440` (first pass) |
| 8 | Medium | Manager tables | Namespace values sat 6px right of their header | `manager-pods-light-1440` |
| 9 | Medium | Doctor, expanded issue | "How to Fix" and everything under it sat 4px right of the root cause above | `doctor-result-light-1440` |
| 10 | Low | Everywhere | Parts the browser draws were unstyled: text selection, caret, scrollbars, native checkboxes, the `<summary>` triangle | `manager-pods-light-1440` (triangle) |
| 11 | Low | Tables | Tabular figures were added by hand in 56 places and missed elsewhere | code |
| 12 | Low | Motion | `prefers-reduced-motion` did not cover pulses and sliding transitions | code: `globals.css` |
| 13 | Low | Confirmation, error state | Their buttons had no hover transition, unlike all others | `confirm-light-1440` |
| 14 | Low | Cluster Security | "Scan cluster" and "Scan again" were the only sentence-case buttons | `security-light-1440` |
| 15 | Low | Timeline | Uneven space around the dot before "since" | `timeline-light-1440` |

## What Was Fixed

| # | File | Change | Check in |
|---|------|--------|----------|
| 1 | `frontend/src/app/globals.css` | Text-only tokens `--accent-text`, `--healthy-text`, `--warning-text`, mapped to `text-accent`, `text-healthy`, `text-warning`. Fills, borders and dots keep the brand hues. No call site changed. Lowest measured ratio in light is now 4.61 | `manager-pods-light-1440`, `settings-activity-light-1440` |
| 1b | `globals.css` | Command blocks are dark in both themes, so `text-accent` and `text-warning` inside `.bg-terminal` use the dark values (the `$` prompt, the copied tick) | `doctor-result-light-1440` |
| 2 | `globals.css` | The focus ring no longer sets a radius; on fields it sits on the border. Its colour is set at rest, so it appears in the accent at once | `login-light-500`, `focus-*` |
| 3 | `manager/resource-table.tsx` | The toolbar and the filter shrink inside a narrow list | `manager-logs-light-1440`, `manager-logs-dark-1280` |
| 4 | `globals.css` | Every plain `<select>` gets the app's chevron and room beside it | `doctor-result-*`, `settings-ai-*`, `distribution-*` |
| 5 | `security/*.tsx` | `outline-none` removed from the six fields | keyboard |
| 6 | `globals.css`, `shell/command-palette.tsx` | `.focus-line`: the search row shows focus as an accent line under it | `palette-*` |
| 7 | `shell/status-bar.tsx` | A skeleton holds the place of the details while they load | `doctor-result-light-1440` |
| 8 | `manager/columns.tsx` | The namespace button's padding no longer shifts its text | `manager-pods-*` |
| 9 | `doctor/incident-list.tsx` | The expanded body starts on the root cause's edge | `doctor-result-*` |
| 10 | `globals.css` | `::selection`, `accent-color`, `caret-color`, `scrollbar-color`, quiet `summary::marker` | `manager-pods-*` |
| 11 | `globals.css` | `table { font-variant-numeric: tabular-nums }` | all tables |
| 12 | `globals.css` | With reduced motion nothing pulses or slides; colour and opacity changes stay | code |
| 13 | `dialog.tsx`, `states.tsx` | Confirm and Try Again buttons match `secondaryButton` on hover | `confirm-*` |
| 14 | `security/cluster-security.tsx` | "Scan Cluster", "Scan Again" | `security-*` |
| 15 | `insights/timeline.tsx` | Even gap in the meta line | `timeline-*` |
| new | `components/ui.tsx` | `PageHeader` and `Pill`, for new pages. Nothing existing was changed to use them | none |

## Left As It Is

- **The security finding panel writes its own `role="dialog"`** (`security/finding-panel.tsx`). It is
  a side panel that leaves the list usable; moving it onto `Dialog` would trap focus and change how
  it behaves. Worth a decision, not a polish fix.
- **Logs toolbar at 768px** wraps so that Analyze sits alone on a row (`manager-logs-light-768`).
  It needs a small rearrangement of the toolbar, which is more than a class change.
- **Ask KubeiQ button at 500px** can cover the copy button of a command until the page is scrolled
  (`doctor-result-light-500`).
- **Top bar path at 500px** shortens to "/ payment" with a leading slash (`manager-detail-light-500`).
- **Cluster Security before the first scan** is an icon over a heading in a half-width card
  (`security-light-1440`). It reads as a template next to the rest of the app.
- **13px** is used 178 times beside the Tailwind scale. It is the app's dense size (status bar,
  hints, table meta); it is listed in the checklist instead of being replaced.
- **Control heights** vary a little outside the shared constants (five outlined buttons use
  `rounded-md`, a few primaries are 32 or 44px). New code should use the constants; old call sites
  were not churned while other pages are being built.
- **Plan limits in Settings** still read "1 of 3 users" and "1 of 3 clusters". That is data from
  the server, not a UI issue.
- **Next.js prints "Could not validate that a segment has instant navigation"** in the dev console
  on every route. Not visible to users; not a design matter.
- **Cluster Security while the first scan runs** shows an empty Overview tab under the progress
  line (`security-light-1440` in the after set). It should say what is being checked there.
- **Not seen with data**: Cluster Security after a scan (the first scan took over 20 minutes and finished after the screenshots were taken), an AI answer in Ask KubeiQ, and the
  welcome flow after the first project exists. They were reviewed in code and in earlier shots only.

## What a New Page Must Do to Match

**Frame and title**
- The page root is `flex flex-col gap-6 p-4 sm:p-6` on the sheet. Do not add a second background.
- Start with `PageHeader` from `components/ui.tsx`: a noun title, one plain line that states the
  finding, actions on the right. One filled primary button per screen, never two.
- A new product is added to `lib/products.ts` so it gets its sidebar row, palette entry and the
  cluster status bar. Do not build your own cluster picker; read the cluster in scope (`lib/scope.ts`).

**Building blocks (do not restyle by hand)**
- Buttons and fields: `primaryButton`, `secondaryButton`, `input` (40px, forms), `control` (32px,
  filter rows), `textAction`, `dangerAction`, `Field`, `Switch`, `Choice` from
  `components/settings/fields.tsx`.
- A plain `<select className={control}>` is enough; the chevron comes from `globals.css`.
- States: `Skeleton`, `SkeletonRows`, `EmptyState`, `ErrorState` (`components/states.tsx`), or
  `QueryState` for a query. No blank pane, no lone "Loading", no spinner in the middle of a page.
- Overlays: `Modal`, `Sheet`, `Dialog`, `useConfirm()` (`components/dialog.tsx`); `useToast()` for
  "Saved" and "Copied". Never `window.confirm`, never your own `role="dialog"`.
- Status: `Dot` (shape and label, not colour alone), `Pill` for a state word, `SeverityPill` for
  severity, `TimeAgo` for times, `Terminal` for commands, `CodeBlock` for YAML and logs, `Tabs`
  for 2px underline tabs.

**Type**
- Page title `text-2xl font-semibold tracking-tight`. Card and section titles `font-semibold` at
  16px. Body and controls `text-sm`. Dense meta `text-[13px]`. Captions `text-xs`. Pills may use
  `text-[11px]`. Nothing smaller, no other sizes.
- Labels are `text-sm font-medium text-muted`, normal case. No uppercase, no letter-spacing.
- Mono only for what people copy or match: commands, resource names, IDs.

**Colour**
- Tokens only: `bg-bg`, `bg-surface`, `bg-surface-2`, `border-border`, `border-control`,
  `text-fg`, `text-muted`, `text-subtle`, `text-accent`, status `text-danger` / `text-warning` /
  `text-healthy`. No hex, no `bg-white`, no `text-gray-*`, no opacity to fake a lighter grey.
- Colour means status or the one primary action. Tinted fills: `bg-danger-soft`,
  `bg-warning-soft`, `bg-healthy/10`, `bg-accent/10`. No gradients, glows, blur or shadows on
  cards; `shadow-overlay` only on what floats.

**Layout and tables**
- Spacing steps: 4, 8, 12, 16, 24, 32px (`gap-1` to `gap-8`). 24px between blocks, 16px inside a
  card. Cards are `rounded-lg border border-border`; settings panels `rounded-2xl bg-surface`.
- Tables: header `text-xs font-medium text-subtle`, sentence case, no fill. Rows divided by
  `border-border`, no zebra. Numbers right-aligned with their header. A missing value is a grey
  dash, a real zero is printed. The name column gets the width and truncates with a `title`.
- Row actions are text actions at the end of the row, not icon buttons without a label.

**Keyboard and motion**
- Everything works by keyboard. Do not write `outline-none`. Controls shown on hover also show on
  focus (`group-focus-within:opacity-100`). Icon-only buttons need `aria-label` and `title`.
- Motion is `transition-colors` or `transition-opacity` at the default 150ms. No entrances.

**Before you call it done**
- Screenshots in light and dark at 1440, 768 and 500px, and a 390px phone. No sideways scroll,
  nothing clipped, long names truncate.
- Tab through the page once. Check a loading, an empty and a failed state by hand.
- `corepack pnpm lint && corepack pnpm build` in `frontend/`.

## Second Pass: Cluster Security With Results (2026-12-31)

The first pass saw Cluster Security only before and during its first scan. This pass reviewed it
after a finished scan of the demo cluster (478 findings, 1,017 vulnerabilities in 11 images), on the
Overview and Findings tabs and an open finding, in both themes at 1280, 1024 and 768.

| Finding | Fix |
|---|---|
| Card titles and section labels were small tracked capitals ("SCORE", "WHY IT RANKS HERE"), which `docs/design.md` rules out. The same style was in Evidence, What Changed and Seen Before | All eleven use the label style (`text-sm font-medium text-muted`) |
| "Highest risk", "Quick wins", "All findings" and the finding panel's headings were sentence case next to Title Case headings | Title Case |
| The reason under every finding was in the warning colour, so a full list read as one long warning | Muted text; the severity badge carries the status |

Left as it is:
- The explanation in an open finding is the scanner's own text ("Container 'engine' of Deployment
  'analytics' should set ..."). It is accurate, but it is not in KubeiQ's voice.
- On the Overview tab, "Highest Risk" repeats the same three checks for each workload. Grouping by
  check would show more variety in the first screen. That changes what the list means, so it needs
  a product decision.
- The Vulnerabilities and Compliance tabs were opened and screenshotted, not reviewed line by line.

After-shots now exist at 1024 and 768 for Overview, Cluster Doctor, Cluster Map, Cluster Manager
(list and object), Cluster Security, Timeline, Pod Distribution and Settings. No sideways scroll at
either width.
