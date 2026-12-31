# 0075 — Compliance evidence packs map what KubeiQ records to NIS2, DORA and the CRA; they never say "compliant"

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0001 (open core), ADR 0020 (licenses), ADR 0033 (activity export)

## Context
European teams are asked for evidence under NIS2 (in force), DORA (in force for financial
entities) and the Cyber Resilience Act (reporting since 2026-09-11, the rest from 2027-12-11).
Most of what an auditor asks a platform team for, KubeiQ already records: scan results, the
activity log, investigations, image signatures. Collecting it by hand before each audit is days
of work. Selling "NIS2 compliance" would be a false promise: a tool cannot make that judgement.

## Decision
1. **A pack is a mapping to evidence.** For each requirement it names the evidence KubeiQ holds,
   says where it comes from, and says what the evidence does **not** cover. It uses three words:
   evidence available, some evidence, no evidence yet. It never says a requirement is met.
2. **The disclaimer leads.** Every pack and the page that makes it start with: a practitioner's
   mapping, not legal advice and not a statement of compliance; only the connected clusters and
   only what KubeiQ observed.
3. **The mapping is a reviewed table in code** (`ee/src/kubeiq_ee/evidence/mapping.py`), with
   article numbers, not text a model writes. No AI is involved in a pack.
   - NIS2: Art. 21(2)(b), (d), (e), (f), (i), (j) and Art. 23 (24 hours, 72 hours, one month).
   - DORA: Art. 8, 9, 10, 17, 19, 28.
   - CRA: Annex I Parts I and II, Art. 14.
4. **Evidence comes from KubeiQ's own database**, never from a live cluster call, so a pack can
   be made while a cluster is down and is the same whoever makes it. Sources: vulnerabilities,
   configuration findings and framework scores, secrets handling, the activity log, access to
   KubeiQ, admission policies, investigations, supply chain.
5. **The pack is a ZIP**: `summary.md`, `evidence.json`, `mapping.csv`, one CSV per source and
   `MANIFEST.sha256` with the digest of every file. Secrets are masked; cells are written so a
   spreadsheet does not run them.
6. **Enterprise, in `ee/`.** It is an organisation feature: nobody needs it to run a cluster
   well. The feature is `evidence-packs` in the license; core does not import it, and it plugs
   in through `Extensions.routers`. Admins only. Every export is in the activity log.

## Revised 2026-12-31, after an independent review
The pack no longer carries `"secret_values_read": 0`. It looked like a measurement and was a
constant. It now says, in words, that Secret values are never read by design and that this is
not a measurement; the count beside it (requests the scanner proxy refused) is measured.

## Consequences
- The mapping needs a review by someone qualified before it is sold as more than a starting
  point, and again when a regulator publishes implementing acts.
- Admission policies in a pack are what the newest scan recorded (Gatekeeper). Kyverno and
  Kubernetes policies are read live on the Policies page and are not in the pack yet.
- Incidents in a pack are Cluster Doctor's investigations. When incident coordination ships,
  its incident record should replace them.
- A signed pack (a signature over the manifest) is the natural next step.
