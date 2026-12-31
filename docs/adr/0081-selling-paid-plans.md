# 0081 — Selling paid plans: own keys, a merchant of record, issued by hand at first

- **Status:** Accepted for what is built (keys, the tool, what the app says). **Proposed** for the
  checkout provider and the billing periods: those are the founder's to confirm, see "Open"
- **Date:** 2026-12-31
- **Builds on:** ADR 0020 (license keys), ADR 0080 (plans)

## Context
The plans have prices (ADR 0080) and license keys are built (ADR 0020), but nothing can be bought:
there is no signing key, no checkout and no way to hand a key to a buyer quickly. KubeiQ is run by
one person, so every step that needs him must be short, and every step that touches tax law must be
someone else's job.

What the market research found (December 2026; details and sources in
`research_notes/KubeiQ 2027 competitive roadmap/pricing_packaging_go_to_market.md`):

| Option | What it is | Cost as found | Notes |
|--------|------------|---------------|-------|
| Polar | Merchant of record for software | 5% + 50 cents on the free plan; +1.5% for cards from outside the US; $15 a dispute | Built for developers; has its own license keys, checked online; pays out through Stripe |
| Paddle | Merchant of record | **Not checked** | Aptakube sells its Kubernetes app through it |
| Stripe Managed Payments | Stripe as merchant of record | Reported as 3.5% on top of Stripe's fees (secondary source) | No license keys, storefront or affiliates |
| Stripe Billing, direct | Payment processor only | Lower fees | You are the seller: you register for and file VAT and sales tax yourself |
| Lemon Squeezy | Merchant of record | — | Closed to new sellers; stops processing on 31 March 2027 |
| Keygen | License management service | Free up to 100 active licensed users; paid prices not seen | Solves issuing and checking keys, which KubeiQ already does itself |

A merchant of record is the legal seller to the buyer. It charges the card, adds and pays VAT and
sales tax in every country, handles chargebacks, and pays the vendor what is left.

## Decision

### Keys
1. **Keep KubeiQ's own offline keys.** Not Keygen and not the merchant's keys: both are checked
   online, and "nothing leaves your network" is a promise the product makes. A key is issued with
   `ee/tools/issue-license.sh <plan> "<customer>" [months]`, which takes the limits and features
   from the plan and the key id from the key file. A test runs the script for real and fails if
   it takes a minute.
2. **The signing key is made and held by the founder only**, offline (`docs/selling.md`). The
   tools refuse to write it, or the list of customers, inside a repository. No key is generated in
   CI, in an image or by an assistant.
3. **A key is never valid for longer than was paid for**, because it cannot be taken back.
4. **A license that ends takes nothing away** (ADR 0020, point 8; the table in `docs/selling.md`).
   New: admins see the end date from 14 days before it, on licenses longer than 60 days.

### What the app says
5. **Once, where the thing would be.** A paid feature's place shows one line: what it is, which plan
   has it, a link to the prices. A limit says the limit and the same link. Settings › License lists
   what each larger plan adds, from the plan list. No dialogs, no badges in the navigation, no
   countdowns, no reminder on a timer. An install that is always at a limit (every free install has
   its one project) is not told so in a warning colour.
6. **The app links to the pricing page and nowhere else.** Checkout links, the waitlist and how to
   reach sales live on the website and can change without a release.
7. **A build that cannot take keys says so** in Settings › License, so nobody buys a key for a
   version that has no public key in it.

### Checkout (proposed)
8. **Sell through a merchant of record.** One person cannot register for VAT in the EU and sales
   tax in US states. That rules out Stripe Billing direct.
9. **Polar first, if it can pay out to the founder's country and bank.** That is the first thing to
   check and it was not checked here: Polar pays out through Stripe, which does not serve every
   country. **Paddle otherwise**, after reading its fees and terms, which the research did not.
   Stripe Managed Payments is the third choice: it has no extras KubeiQ needs and no advantage
   found.
10. **Fulfil by hand at first.** The merchant emails each order; the founder runs the script and
    replies with the key. The pricing page says "your key arrives by email within one business
    day". At $30 this is honest and takes a minute. Automate when orders pass about ten a month:
    a small service that the merchant's webhook calls, signing with **its own key id**, so that
    key can be dropped from `TRUSTED_KEYS` if the service is ever broken into, without touching
    keys signed offline. Not built.
11. **Enterprise is sold by invoice and bank transfer**, by the year, with a contract. No checkout.

## Open: for the founder
- **The billing periods.** A key cannot be revoked, so a monthly plan needs a new key for each paid
  period, and customers would paste a key every month. Proposed: sell **$300 a year** as the
  default (two months free) with a 12-month key, and **$30 a month** with a 3-month key that is
  re-sent while the subscription runs. Someone who cancels a monthly plan then keeps Pro for up to
  three months they did not pay for. The alternative, a 12-month key on the first monthly payment,
  is simpler and trusts people more.
- **Refunds.** Proposed: 14 days, no questions (Aptakube does this). A refunded key keeps working
  until it ends.
- **Who the seller is**: the founder in person or a company. It decides the merchant onboarding,
  the tax forms and the name in `ee/LICENSE`.

## What only the founder can do
1. Decide the seller (above) and get a mailbox for orders and support.
2. Check that the merchant pays out to your bank, open the account, pass its identity check, fill
   in its tax form, set the payout method.
3. Publish terms of sale, a privacy policy and a refund policy. Merchants ask for them before they
   approve an account.
4. Create the product: KubeiQ Pro, $30 a month (and $300 a year if you take the proposal), and
   put its checkout link on the pricing page.
5. Make the signing key and release its public half (`docs/selling.md`).
6. Have `ee/LICENSE` finished (the draft lists the choices).
7. Buy it once with a real card on a fresh install, then refund it.
8. Ask an accountant how payouts from a merchant of record are taxed where you live.

## Consequences
- Until steps 1 to 7 are done nothing can be sold, and the app says so.
- On a $30 sale Polar's free plan keeps $2.00, or $2.45 for a card from outside the US.
- Selling by hand does not survive success. The automation in point 10 is the next piece of work
  once there are customers.
- Limits are counted on the customer's server and reported to nobody. Someone who edits the code
  can remove them. That is the honour system every self-hosted vendor in the research uses.
- A hosted KubeiQ Cloud needs a plan per organisation, not a key per install: see the hosted
  service's own decisions.
