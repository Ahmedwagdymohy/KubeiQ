# 0043 — Verified environments come from recorded runs

- **Status:** Accepted
- **Date:** 2026-12-31

## Context
The 0.5.0 and 0.6.0 changelogs each carry a "not tried on the real thing yet" note: the Agent on
private cloud clusters, cloud sign-in, real alert deliveries, real identity providers, Calico,
Cilium, Istio, Gatekeeper, Falco. Buyers ask exactly this, and nobody in the market publishes an
answer. A page that lists environments is only worth something if it cannot drift into wishes.

## Decision
1. **A row needs a record.** `deploy/verify/record.sh` runs against a named kubeconfig and context
   and a KubeiQ that has that cluster connected. It reads what the cluster is (provider, version,
   nodes, network plugin, mesh, policy engine, Falco, the Agent), asks KubeiQ to connect, scan a
   namespace and produce the upgrade report, and writes one JSON file to `docs/verified`.
2. **The page is built from the records.** `deploy/verify/build.py` writes the table between two
   markers in `docs/user/verified-environments.md`. A test fails when the page and the records
   disagree, so a row cannot be typed in.
3. **The rest is listed as not tried**, by hand, with what it would take. Tests against stand-ins
   do not count as verified.
4. **The script cannot describe one cluster and test another.** It never uses the current context,
   and it stops when the Kubernetes version KubeiQ sees differs from the one kubectl sees.
5. **It only reads**, and the token never reaches the record.

## Consequences
- The first table is short at first: one local cluster. That is the honest state.
- Filling it costs cloud accounts and trial accounts, not code.
- "Also running there" says KubeiQ ran next to a component. A check per component (network
  coverage on Cilium, an alert through a real Alertmanager) is the next step for the script.
