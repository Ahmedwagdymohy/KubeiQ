"""Metrics from a Prometheus-compatible endpoint, as evidence (ADR 0042).

Platform code: Cluster Doctor reads it for evidence, Cluster Manager for history charts, and a
later Cluster Cost may read it for usage. The whole interface is three names:

- ``service.source_for(session, registry, cluster_id)`` gives the cluster's ``MetricsSource``,
  or None when the cluster has none. Nothing else needs to know how it is reached.
- ``MetricsSource.instant(query, at=None)`` and ``MetricsSource.range(query, start, end, step)``
  run one PromQL query each and return a bounded ``QueryResult``.
- ``models.QueryResult`` / ``Series``: labels (redacted) and ``(unix seconds, value)`` points.

Every query is read-only (the HTTP API's ``query`` and ``query_range`` only), has a time limit,
and is cut to a fixed number of series and points. Callers decide what a user may ask for: a
query is not limited to a namespace by this package.
"""
