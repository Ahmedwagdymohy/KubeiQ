# 0064 — Cost budgets, anomalies and a weekly digest, through the existing notifications

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0060 (Cluster Cost), ADR 0037 (product flags)

## Context
Nobody opens a cost page every day. Teams find out about a cost problem from the invoice, weeks
late. The tools that do alert on cost keep budgets and alerts for paid plans, and need their own
channel setup. KubeiQ already has channels, quiet hours and per-cluster routing.

## Decision
1. **A budget is a monthly amount for a cluster, or for one namespace of it.** A namespace is how
   most teams are separated, and it is what Cluster Cost already records per day. Budgets are free
   core, created by admins, listed for everyone who can see that scope.
2. **Spent is what KubeiQ saw.** It adds up the days of this month it recorded (ADR 0060). Hours
   it did not see are never added to "spent". The **forecast** is spent plus what the rest of the
   month costs at the present rate, and unseen hours are estimated at that rate in the forecast
   only. The page says how many days were seen.
3. **Three states speak up, each once a month per budget:** 80% spent, on course to go over, and
   over.
4. **An anomaly is a clear rise over the scope's own last week:** what its last full day cost
   against the average of the full days before it (at least 3, at most 7), for the cluster and
   for each namespace. A day is compared with days: what the scope costs at the minute of the
   look is not used, because a batch job running at that minute is a peak that a day's average
   always loses to. **Money is never converted or mixed:** a budget set in another currency than
   the price sheet's present one is shown as "cannot be compared" and sends nothing, a day's
   total restarts when the sheet changes currency, and trends, budgets and anomalies read only
   days recorded in the present currency. Both a percentage (default 30%) and an amount a day (default 5) must be exceeded, so
   a namespace that went from 1 to 2 does not page anyone. One message a day per cluster names
   what rose, the cluster first.
5. **A weekly digest per cluster:** last week's cost against the week before, idle cost, the three
   biggest namespaces, what Savings found, and budgets that are not fine. Default Monday 08:00 UTC,
   and still sent later that week if KubeiQ was off.
6. **Three notification rules** (`cost.budget`, `cost.anomaly`, `cost.digest`) join the existing
   list. Admins turn them on and route them per cluster in Settings, like every other rule. They
   are offered only while Cluster Cost is on. Messages leave through the outbox, so quiet hours
   hold and a restart loses nothing. They are off until an admin turns them on: existing installs
   keep their saved list, and a tool should not start sending money messages by surprise.
7. **Every message says it is an estimate** from KubeiQ's prices and not the cloud bill.

## Consequences
- Checks run in the sampling loop (every five minutes by default), so there is no second
  scheduler. With sampling off (`KUBEIQ_COST_SAMPLE_SECONDS=0`) there are no cost messages.
- Budgets by label, and a digest routed per team to its own channel, are not here. Notifications
  route by cluster today; per-team routing is a notifications change, not a cost one.
- Scheduled chargeback reports (CSV or PDF per team, on a schedule) are the paid part planned on
  top of this.
