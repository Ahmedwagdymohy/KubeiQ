# 0021 — Relations between objects are platform code

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
The Cluster Map knows what depends on what: which Service reaches which pods, what an autoscaler
scales, what mounts a claim (ADR 0007). Cluster Manager needs the same answer at the moment of risk,
before a delete, a drain or a scale to zero. A product must not import another product (ADR 0006), and
a second copy of the rules would drift: the map and the warning would disagree about the same cluster.

## Decision
1. **`kubeiq/relations/` holds the relations.** `models.py` (an object reduced to what its relations
   need, and the edge), `resources.py` (Kubernetes objects to that model) and `edges.py` (the rules,
   ported from Headlamp; the file keeps its copyright header and the "Modified by" note). It depends
   on the collectors' models and on no product.
2. **The map keeps what is about drawing**: which kinds it collects, health on nodes, the API. Cluster
   Manager keeps what is about changing: which relations matter for which action, and the wording.
3. **Health is not part of it.** The verdict stays in `kubeiq/health` and the detectors.
4. **Lookups are indexed** by namespace and label instead of comparing every pair, so 5,000 objects
   take a fraction of a second wherever the relations are used.
5. **The impact check informs, it does not decide.** It reads a bounded amount with short timeouts,
   says what it could not read, and never blocks the change. It is not an authorization check: ADR 0009
   stays as it is. Dependants in namespaces the user may not read are counted, never named.

## Consequences
- A new relation or kind (a Gateway API route, a network policy) is added once and shows on the map
  and in confirmations.
- Other parts of the platform (MCP, reports) can use the relations without going through a product.
- When Headlamp changes its relations, `relations/edges.py` is the one file to compare.
