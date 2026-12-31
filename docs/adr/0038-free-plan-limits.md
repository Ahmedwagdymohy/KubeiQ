# 0038 — The free plan: no user limit, 1 project, 5 clusters

- **Status:** Accepted
- **Date:** 2026-12-31
- **Supersedes:** the free limits in ADR 0008 (3 users) and ADR 0012 (3 users, 1 project, 3 clusters)
- **Builds on:** ADR 0020 (license keys)

## Context
The free plan allowed 3 users, 1 project and 3 clusters. The user limit was the riskiest number in
the product: Headlamp, Freelens, K9s and KubeGlass have no user limit at all, PostHog never charges
for extra users because invited colleagues are how a product spreads, and a project with few users
cannot afford to stop the fourth teammate from signing in. On clusters KubeiQ was already more
generous than most (Devtron's free plan is 1 cluster, Portainer's 3 nodes).

## Decision
1. **The free plan has no limit on users.** Projects stay at 1 and clusters go from 3 to 5, counted
   as distinct clusters across all projects, as before.
2. **Projects and clusters are what a paid plan raises.** A team that needs to separate people by
   project, or runs more than 5 clusters, is the size that pays. Users are never the reason.
3. **Nothing else about limits changes.** They stop adding only (ADR 0020, point 8): nobody is
   signed out, removed or hidden, and no cluster stops working. The limits live in one place,
   `auth/plan.py`.
4. **A license never gives less than Free**, so with no free user limit every license gives
   unlimited users, whatever number it carries. The `users` field stays in the license format and in
   `Limits`: licenses already signed must still read, and a plan source that is not a license key
   (KubeiQ Cloud's plan per organisation) may want it.

## Consequences
- An install that upgrades is never over a new limit, because both numbers went up. An install that
  is over a limit for another reason (a license that ended) behaves as before: everything keeps
  working and only adding more is refused. Tests cover both.
- Limits are easy to raise and painful to lower. These numbers are meant to stay.
- The "limit reached" alert (`plan.limit`) no longer fires for users on the free plan.
- ADR 0008 and ADR 0012 keep everything else they decided.
