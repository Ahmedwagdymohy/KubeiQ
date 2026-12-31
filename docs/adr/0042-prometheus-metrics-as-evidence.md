# 0042 — Prometheus-compatible metrics are evidence, read through one small source

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0005 (rules first), 0015 (real samples only), 0003 (cluster access), 0036 (permissions)

## Context
KubeiQ diagnosed from state, events and logs. Three common causes leave no trace there: a CPU limit
that throttles an app (slow answers, failed probes, no error), memory that climbs for an hour before
an OOM kill (a leak reads the same as a limit that is too small), and a version that starts fine and
then answers with errors. All three are in the metrics most clusters already keep.

The only history KubeiQ had was its own sampler: cluster-level CPU and memory from metrics-server,
kept 7 days.

## Decision
1. **One source per cluster, optional.** `metrics/` holds a `MetricsSource` with two calls,
   `instant(query, at)` and `range(query, start, end, step)`. It speaks the Prometheus HTTP API
   (`/api/v1/query`, `/api/v1/query_range`), so Prometheus, Thanos, Mimir, VictoriaMetrics and
   Grafana Cloud work with the same code. No vendor SDK. Nothing else in KubeiQ talks to a metrics
   endpoint; other modules (cost, later) call `metrics.service.source_for(session, registry, cluster_id)`
   and get a source or `None`.
2. **Two ways to reach it.** *A Service in the cluster*, read through the API server's service proxy
   with the cluster's own connection: it works through the Agent, a kubeconfig or in-cluster, and
   exposes nothing new. *An address*, for a hosted or shared endpoint, with an optional token or
   user and password (encrypted like every other secret, write-only) and up to five extra headers
   (tenant ids). Redirects are never followed and cloud metadata addresses are refused.
3. **Bounded.** A result is cut to 50 series and 240 points per series; a long range gets a wider
   step, not more points. 15 seconds per request, 8 MiB per answer, 2000 characters per query.
   Label values pass through redaction. Read endpoints only: KubeiQ never writes, never calls the
   admin API.
4. **Facts first, as with every other evidence.** A scan asks a few fixed queries
   (`metrics/evidence.py`) and the rules read the answers (`detectors/metrics.py`):
   - `CPUThrottled`: a container with a CPU limit throttled in a quarter or more of its periods
     over 10 minutes. Certain, with a complete command that doubles the limit.
   - **Memory before an OOM kill**: added to the existing `OOMKilled` finding as evidence and advice
     (a steady climb says leak; a jump at start says the limit is below what the app needs). The
     finding's cause is unchanged, so its Team Memory signature does not move.
   - `ErrorsAfterRollout`: the share of 5xx answers now against one minute before the newest
     ReplicaSet became available, from Istio or ingress-nginx request counters. A lead, not a
     verdict: medium certainty, and the model looks further.
   All of it is skipped in 25 seconds at most. A broken endpoint never ends a scan.
5. **A tool for the model, inside the scan's scope.** `workload_metrics(namespace, pod_prefix, what,
   minutes)` builds the query on the server from a short list of measures, and refuses a namespace
   the scan does not cover. `query_metrics(promql)` exists only when the scan covers the whole
   cluster, because PromQL can name any namespace. Results are thinned to a dozen points per series.
   Both are in the Activity log like every other tool call (ADR 0040).
6. **Charts never send PromQL.** `GET /api/v1/metrics/history` takes a namespace, a pod name or
   prefix, and a measure; the server builds the query and checks `read` on that namespace first.
   Only admins see or change where the metrics come from.
7. **Without Prometheus there is still a month.** The built-in sampler keeps its 10-minute averages
   for 30 days instead of 7, and long ranges are thinned on the server.

## Consequences
- Clusters without a metrics source behave exactly as before; every rule and the model work
  without one.
- The service proxy needs `get` on `services/proxy` for that one Service. The read-only account from
  `connect.sh` does not have it, on purpose; `docs/user/metrics.md` gives the one rule to add. The
  Agent and the Helm chart's in-cluster account need the same rule.
- An address is reached from where KubeiQ runs, not from the cluster. A Prometheus that is only
  reachable inside the cluster must use the Service way.
- Error-rate checks cover Istio and ingress-nginx counters only. Apps' own request metrics have no
  common name; the model can still query them on a whole-cluster scan.
- A user limited to some namespaces gets no free PromQL anywhere, by design.

## Limits, stated plainly
- The suggested Services are 50 at most, usual namespaces first and unmarked. Enough look-alikes
  can keep the real one off the list; it can always be typed.
- With `KUBEIQ_ALLOW_PRIVATE_SOURCES` off only addresses of the public internet are called: no
  loopback, private, carrier-NAT (100.64/10), benchmark or 6to4-relay range, and no Teredo or
  local NAT64 prefix. NAT64 and 6to4 around an IPv4 address are judged as that address (one
  list for every caller, `core/public_https.py`). One read has one deadline for the
  whole answer. A token whose saved address cannot be read is sent nowhere until typed again.
- Checked against a real Prometheus in kind only. Thanos, Mimir, VictoriaMetrics and Grafana Cloud
  follow the same API and are covered by tests with recorded shapes, not by a run against the real
  service.
- Throttling needs cAdvisor's CFS counters, which some managed offerings drop by default.
