# 0046 — Alert storms are one investigation; five more intakes

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0024 (Alert Intake)

## Context
Two things about alerts changed around us. Opsgenie stops on 5 April 2027, and its users are moving to
Jira Service Management, incident.io, Rootly, PagerDuty and Better Stack. And tools that bill per
investigation made "one per incident, not one per duplicate alert" a selling point, which matters
just as much to someone paying for their own model.

We checked first what Alert Intake already groups:

- the same alert sent again is one row with a count;
- alerts about one namespace waiting at the same time start one investigation;
- an alert that arrives while a scan of its namespace runs, or within 10 minutes of one, takes that
  scan's answer;
- two sources reporting one problem share the investigation.

What was missing is time. A broken Deployment keeps producing new alerts (another pod, another rule,
another tool) for as long as it is broken. Past the 10 minutes each of them started a scan, up to
20 an hour per source.

## Decision
1. **A new alert joins a known problem.** An alert that KubeiQ has not looked at, and that names a
   workload, takes the diagnosis of an alert about the same workload when that one is still firing
   and was investigated within the last hour (`engine.SAME_PROBLEM`). Same investigation, same root
   cause, no scan, no second message. "Same workload" is `match.about`, so the pods and Jobs of a
   workload count as the workload.
2. **Grouping is derived, not stored.** A group is the alerts that share an investigation. No new
   table and no grouping key to keep right.
3. **Three things are never grouped.** An alert that resolved and came back (something changed), an
   alert about a whole namespace (not known to be the same problem), and anything older than the hour
   (an old answer is not repeated). The joined alert takes the first one's investigation time, so the
   hour does not start again with every alert.
3a. **A second or worse failure is news.** An alert joins only when that workload was already told
   an alert of the same name, at least as severe. What another workload of the same scan was told
   does not count. Severity words are compared across vocabularies ("P1 - Critical", "sev-2",
   "crit"); a word KubeiQ does not know ranks above them all, so such an alert is looked at
   instead of being joined as "no worse".
4. **Five more senders:** Grafana Alerting, incident.io, Rootly, Jira Service Management and Better
   Stack. Each is a parser in `intake/senders.py` to the same `Incoming`, so cleaning, redaction,
   matching, limits and access are the ones every sender already has. Jira Service Management took
   over Opsgenie's webhook and is read with Opsgenie's parser.
5. **Parsers for incident tools are lenient.** Only the id and the envelope are required. A field of
   an unexpected shape costs a label, not the alert: these formats were written from documentation.
6. **A signature may stand in for our secret, for two tools.** Rootly sends its signature and no header
   of ours, and incident.io delivers through Svix (Standard Webhooks). For `rootly` and `incidentio`
   only, and only when their signing secret is saved, a delivery without our Bearer secret is accepted
   when its signature is right and its signed time is within 5 minutes. Every other tool still needs
   the Bearer secret, and a saved signing secret is then checked in addition (PagerDuty, Grafana).
   The body is read before the signature can be checked, with the size and time limits every
   delivery has; a source's rate limit is counted only after the proof, so a stranger cannot use it up.

## Consequences
- A storm of any length about one workload costs one investigation an hour.
- A second, different fault on the same workload within the hour is shown under the first diagnosis
  until the hour ends or the first alert resolves. That is the price of grouping; the hour and the
  "still firing" condition keep it short.
- Alerts that name no workload are not grouped across time. PagerDuty and Better Stack incidents
  usually need a rule to name one.

## Limits, stated plainly
None of the five senders was tried against a live account. The formats come from each vendor's
published webhook documentation (Grafana's and incident.io's schemas, Rootly's event payload page,
Better Stack's API page, Atlassian's integration page) and from sample deliveries written from them.
Rootly's signature scheme (HMAC-SHA256 over the time and the body) is from a third-party guide and
Rootly's header description. Better Stack's default body is not published in full.
