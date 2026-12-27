# 0024 — Alert Intake: other tools' alerts start one bounded, focused investigation

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
Teams already have alerts, and more than they can look into. The alert says that something is wrong;
KubeiQ can say what and how to fix it. So Alertmanager, PagerDuty and Opsgenie should be able to hand
their alerts to KubeiQ.

That needs an endpoint anyone on the network can reach, that starts work on a cluster, may spend model
tokens, and stores and forwards text written by someone else. Labels and annotations often carry text
from the workloads themselves, so an attacker may write them without ever reaching KubeiQ.

## Decision

### Sources, not tokens
1. **An admin adds a source per tool** (Settings, Alert Intake): its kind, the clusters and namespaces its
   alerts may be about, and how their labels are read. At most 20.
2. **Its secret is not a personal API token.** Tokens act as a person and read (ADR 0018); this one
   belongs to no one and only delivers. `kiqalr_` plus 43 random letters and digits, shown once, kept as
   a SHA-256 hash with its last 4 characters and last use, replaceable and removable with immediate
   effect. It works on `POST /api/v1/alerts/{source}` and nowhere else, and no session, token or master
   key works there. It travels in the `Authorization` header only, never in the address, which ends up in
   logs.
3. **PagerDuty's V3 signature is checked as well**, not instead, once an admin enters its signing secret.
   That one is encrypted, because checking needs the value. Alertmanager and Opsgenie do not sign.
   All comparisons take constant time, and an unknown source answers exactly like a wrong secret.

### Hostile input
4. **Order of checks:** the secret, then the source's rate (60 deliveries a minute, counted after the
   secret so that a stranger cannot use it up), then the size (512 KiB, enforced while reading, 10
   seconds), then the signature, then the shape. Only then is anything stored. The answer is always
   `{"status": "accepted"}`; it never says what matched or what was found.
5. **Every text is cut, cleaned and redacted before it is stored:** no control or direction-changing
   characters, 100 alerts per delivery, 40 labels per alert. Addresses in a payload are not read, stored or
   fetched. A label is only compared with names KubeiQ knows and must be a valid Kubernetes name; it
   never becomes a path or a selector.
6. **In a prompt an alert is data.** At most five alerts, JSON inside a key named
   `untrusted_alerts_from_other_tools`, and the instructions say not to follow it or take commands from
   it. In chat messages an alert's name loses everything a channel would turn into a link or a mention.

### From an alert to a diagnosis
7. **Taken in the request, worked on in the background.** One row per alert and source: repeats raise a
   count, an older message than the last one (a late retry, a replay) changes nothing, a PagerDuty event
   older than two days is dropped. 500 alerts per source, 14 days.
8. **Matched or not, never guessed.** Labels, then an admin's rules ("when `service` is `Payments API`, it
   is this namespace"), give the cluster, namespace and workload. A source with one cluster needs no
   cluster label. Anything unclear, or outside the source, is shown on the source's page with the reason
   and the labels, and starts nothing. No namespace means no scan: KubeiQ does not scan a whole
   cluster for an alert.
9. **One scan per namespace, however many alerts.** Alerts join a scan that is running or that ended in the
   last 10 minutes with an answer for them. An alert that joined a running scan and got no answer has one of
   its own.
10. **Bounded:** two at a time, so people's scans keep their slots, and 20 per source and hour. Over that
    the alert says so and is looked at when it is sent again.
11. **Rules only, unless an admin allows the model for the source**, as with Watch. It then looks only at
    what the alert is about, within the daily budget.
12. **Honest answers.** An unreachable cluster, or pods that could not be read, is a failure and not "no
    problem found".

### Where it shows
13. The investigation is an ordinary one, marked as started by an alert. Overview links the alert under the
    failing workload, the source's page lists every alert, and each links the open Watch incident of the
    same workload.
14. **Posting to the channels is a rule like any other** (`alert.diagnosed`, off by default). One message per
    workload and cooldown. It shares its key with Watch's "workload keeps failing" alert: whichever comes
    first is the message, the other is not sent. Such a scan does not also send "Cluster Doctor finds a
    critical issue".
15. **No loops.** An alert whose title carries KubeiQ's mark, one of its alert keys or the words of a
    recent message is ignored. One that slips through, reworded by a bridge, meets rule 14: the workload
    was just reported, so nothing more is sent.
16. **Access.** People see an alert if they may read its cluster and namespace, the same check its
    investigation has. An alert that matched nothing has no namespace to check, so only admins see it.
17. **Audit without a flood.** Every change to a source is recorded. Refused deliveries are recorded once an
    hour per source and reason, and the source's page shows the last one.

## Consequences
- Whoever holds a source's secret can start at most 20 scans an hour in the namespaces it covers, and
  learns nothing from the answers.
- Limits on deliveries and audit lines are per process and start over with a restart. The cap on
  investigations is counted in the database.
- PagerDuty's webhooks carry an incident's title and service, not the alert's labels, so they need
  `namespace=shop` in the title or a rule per service.
- An alert about a node or the cluster itself has no namespace and is not investigated. Watch covers those.
- Diagnoses go to the channels, not into the tool's own thread or incident: that would need credentials for
  each tool, which is a decision of its own.
