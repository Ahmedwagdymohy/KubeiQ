# 0056 — Log sources: history from Loki, Elasticsearch and OpenSearch

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0005 (hybrid diagnosis), ADR 0026 (private endpoints), ADR 0036 (permissions)

## Context
KubeiQ reads logs from the kubelet. The kubelet keeps the current run of a container and one run
before it, and nothing of a pod that is gone. The line that explains a crash is often older than that:
the node rotated the file, the pod was replaced, or a Job's pods were removed when it gave up. Most
teams already keep those lines in Loki, Elasticsearch or OpenSearch.

Reading them means calling a server an admin named, with credentials, and writing a query for it.
Loki and Grafana are AGPL-3.0, and Elasticsearch has its own licences.

## Decision

### What a source is
1. **An admin adds a log source in Settings › Log Sources** (`log_sources`, up to 20): kind, address,
   how to sign in (none, username and password, or a token), the Loki tenant, an index pattern for
   documents, the clusters it covers, and how pods are named there. It is platform code in
   `logsources/`, not part of a product: Cluster Doctor and Cluster Manager both use it.
2. **Names are configurable, with the usual ones filled in.** Loki: the labels `namespace`, `pod`,
   `container`. Elasticsearch and OpenSearch: `kubernetes.namespace_name`, `kubernetes.pod_name`,
   `kubernetes.container_name`, the time in `@timestamp`, the line in `message` (or `log`), in the
   index `logstash-*`. Every install differs, so each can be changed.
3. **A source covers the clusters it names, or every cluster when it names none.** One that names a
   cluster wins over one for all. A store that holds several clusters gets one source per cluster,
   with the label that tells them apart and its value.
4. **Test asks the store something small and says what is wrong**: not reachable, not HTTPS, a
   certificate that is not trusted, credentials refused, a Loki that wants a tenant, no API at this
   path, an answer that is not this kind of store, or labels and fields that the logs do not carry
   (with the ones they do carry).

### Nothing embedded
5. **Only the stores' public HTTP APIs, asked over the network**: `GET /loki/api/v1/query_range`,
   `GET /loki/api/v1/labels` and `POST /<index>/_search`. No client library of a vendor, no code
   copied from Loki, Grafana or Elasticsearch, nothing of theirs shipped or run by KubeiQ. The HTTP
   client is the standard library's, as in `core/public_https.py`.

### The query
6. **KubeiQ writes the query from values it checked.** A read is a namespace, a pod, a container, a
   time range and a limit (`logsources/models.HistoryQuery`), each checked as the Kubernetes name it
   is. No route, tool or model can pass LogQL or query DSL.
7. **Loki's query is text, so every value is written as an escaped LogQL string** and label names
   must be plain labels, checked when saving and again when the query is written. A document query is
   JSON built as data. The index pattern goes into a path and is limited to index characters.
8. **Names are matched whole, and checked again in the answer.** Stores that index text twice keep
   the whole value under `.keyword`; KubeiQ asks both and then drops every document whose namespace,
   pod or container is not exactly the one asked for.

### Where the request goes (`logsources/http.py`)
9. **A log store may be inside your network**, like an AI endpoint (ADR 0026): private addresses and
   this machine are allowed. Only admins can add one, and only in person: API tokens cannot.
10. **Refused:** anything but http and https, cloud metadata and link-local addresses, multicast, the
    unspecified address, and an address with credentials, a query or a fragment. One such address
    among several refuses the name. Checked when saving, when testing and before every request.
11. **The connection goes to the address that was checked**, and with HTTPS the certificate must be
    for the name. An optional CA certificate per source covers private certificate authorities;
    there is no switch to skip the check.
12. **Redirects are never followed.** The store's answer is an error that says to use the final
    address. The credentials reach only the host they were saved for.
13. **The secret is encrypted (`settings/crypto.py`) and write-only.** Changing the scheme, host or
    port, or the way to sign in, needs it again, also when only testing. Otherwise anyone who may
    edit a source could have it sent to a server of theirs.
14. **Limits:** 10 seconds for a request, all of it; 8 MB for an answer; 2,000 lines for the log
    view and 200 for a diagnosis; 4,000 characters a line; 31 days for a range.

### Who may read
15. **The `logs` permission on the namespace, checked before the store is asked** (ADR 0036). The
    store's own account usually reads everything, so KubeiQ's check is the one that counts, and the
    namespace is always part of the query.
16. **What the store said about an error stays with admins.** Others see that it failed and why in
    KubeiQ's words. Whether a cluster has a source is visible to those who see the cluster; its
    address and account are not.

### In a diagnosis
17. **An evidence step before the rules** (`logsources/evidence.py`), like the registry lookup
    (ADR 0030): detectors stay free of network calls. It reads only what the node can no longer
    give: the run before the last restart when the kubelet has lost it (one hour before the restart),
    and the pods of a failed Job that are gone (six hours before the scan, the newest pod).
18. **The same redaction and caps as live logs** (`collectors.logs.condense`), before the rules and
    before any model. The excerpt takes the place of the previous run and names its origin, so the
    proof under a root cause reads "before the last restart, from Loki 'prod'".
19. **At most 6 reads and 12 seconds per scan. A store that fails changes nothing**: the diagnosis
    is the one without it, and the scan's progress says what went wrong.
20. **It works with no AI model.** The rules read the earlier lines like any others. A failed Job
    whose pods are gone becomes a cause with the line it died on, where it was a symptom with none.

### In the log view
21. **The pod log view gets a range** (the last hour, 6 hours, 24 hours, 7 days) when a source covers
    the cluster. Lines for people are shown as the store has them, like live logs.

### Lines with none missing between them
22. **An answer from Loki over the limit is not trusted to be the newest lines.** On Loki 3.3 a
    range that crossed its query split came back with every warning of the hour and only the last
    half hour of the lines between them: each stream had its newest lines, but the streams were not
    cut at the same moment (Loki answers per set of labels, and per detected level). An answer
    under the limit is everything in its window. So an answer over the limit is only used to find
    a shorter window, which is asked for again, at most 4 requests for one read. The result can be
    fewer lines than the limit. Holes in a log are worse than a shorter log, for a person and for
    a model. Documents come back as one sorted list and need none of this.

## Amended 2026-12-31: one cluster per read

A security review found that a source for several clusters (or for every cluster, the default)
answered a read about one cluster with the lines of all of them: the query held the namespace and
the pod, and at most one fixed cluster value per source. Decision 3 is replaced by:

3a. **A source that covers more than one cluster, or every cluster, must have the cluster's label**
    (`cluster_field`). It is refused on saving and testing without it. Only a source that names
    exactly one cluster may have none: the admin then says the store holds that cluster alone.
3b. **Each cluster has its own value of that label** (`log_sources.cluster_values`, cluster ID to
    value). A named cluster with no value entered gets its cluster ID, written into the row. A
    source for every cluster keeps only the values entered and uses the ID for the rest. Two
    clusters cannot share a value.
3c. **Every read names its cluster** (`service.history(row, query, cluster_id)`), in the log view
    and in a diagnosis. `service.label_value` gives the value or refuses; `covering()` skips a
    source that refuses, so it returns nothing for a cluster that has no value. A query from a
    source with a label and no value cannot be written (`queries.Source.cluster`).
3d. **The answer is checked as well as the query.** A Loki stream whose label is not the value, and
    a document whose field is not exactly the value, is dropped: analysed text matches loosely
    ("prod" finds "prod-eu"). So the cluster field must be part of the stored document.
3e. **Rows from before are not guessed at.** `cluster_values` is NULL for them (migration
    `p2f2_log_source_clusters` only adds the column). A row with exactly one cluster works as it
    did, with its one `cluster_value`. A row for several clusters with no label, or with one value
    for all of them, answers for none; Settings shows why and what to fill in, and Test says the
    same without asking the store.
3f. **Test warns** (it still passes) when a source without the label points at a store whose logs
    carry a usual cluster label with more than one value, and when a value entered is not among
    the label's values of the last 24 hours. At most 21 values are asked for
    (`/loki/api/v1/label/<name>/values`, a `terms` aggregation). Best effort: a store that uses
    another name for its clusters is not noticed.

Decision 21 stands and is now tested: `/logs/history` behaves like the live log route
(`GET /manager/logs`). The `logs` permission on the namespace is checked first, personal API tokens
may call it (a GET), lines are returned as written (redaction is for evidence and models), at most
2,000 lines, and no audit record: Activity lists changes and sign-ins, not what was read.

The aggregated tail (Cluster Manager, `products/manager/tail.py`) asks every 30 seconds whether its reader
may still read the namespace's logs, with the session or token looked up again, and closes with a
"denied" event when not. One person may have 2 views open (was 4) of the 16 for everyone.

## Consequences
- The store's account sees which pods KubeiQ asks about, and its operators can see the queries.
- A store that only the cluster can reach (a Service address) cannot be asked by a KubeiQ outside
  it. Reaching it through the KubeiQ Agent is not built.
- In hosted mode private addresses must be refused. `logsources/http.check` is the one place to add it.
  **Amended 2026-12-31 (security review):** that place is now `core.addresses.check_source_address`,
  which `http.check` asks and MCP sources ask too. `KUBEIQ_ALLOW_PRIVATE_SOURCES=false` (default
  true) makes it refuse private, loopback and link-local addresses, and `http.call` then drops the
  body of an answer that is not 200, so Test repeats nothing the target said.
- A name that resolves differently between two requests is checked each time, and each connection
  goes to the address checked for it.
- Promtail and Fluent Bit can be set up with other labels than the defaults. Test says so, with the
  labels that exist.
- The history of a whole workload at once (every pod, also the ones that are gone) is not in the view
  of several pods yet: a Deployment's pods cannot be told from another's by name alone.
- A read from Loki that is over the limit costs two to four requests where one would do if Loki
  cut cleanly.
- Tried against Loki 3.3 (single binary, Promtail) in a kind cluster.
- Not tried against a real Elasticsearch or OpenSearch. Their API is exercised by a stand-in server.

## Amended 2026-12-31 (third review round)
- **A Loki answer is filtered like a document answer.** `queries.loki_streams` keeps a stream
  only when its labels carry the namespace, the pod (or the prefix) and, when one was asked for,
  the container of the query. A stream without those labels is dropped.
- **A single-cluster source with no cluster label is trusted, and the form says so.** KubeiQ
  cannot tell clusters apart without the label; Settings tells the admin to leave it empty only
  when the store holds that cluster alone. A known limit, also in the user guide.
- **One refusal with public addresses only.** With `KUBEIQ_ALLOW_PRIVATE_SOURCES=false`,
  `core.addresses.check_source_address` answers a name that cannot be found, a private address
  and a metadata address with the same message, so the form cannot be used to learn which names
  exist inside the network. The time a lookup takes is not hidden.
- **Manager's live lists follow the same rule as a followed log.** The watch behind a list
  (`products/manager/watch.changes`) asks every 30 seconds whether its reader may still read
  the kind and ends with a `denied` event when not; 12 may be open per person and 96 for
  everyone, a `busy` event says when there is no place. The page closes the stream on either
  event and goes on polling, so it does not ask again in a loop.
