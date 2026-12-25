"""What a change would affect, for the confirmation: what sends traffic here, what a disruption
budget holds back, which pods stop or move, which autoscaler will undo it (ADR 0021).

It reads a bounded amount with short timeouts and never raises: a failed check says so and the
change stays possible. It informs, it does not authorize (ADR 0009 does).
"""

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.clusters.errors import describe_error
from kubeiq.products.manager.impact.models import Impact, ImpactQuery
from kubeiq.products.manager.impact.reading import Readable, Seen
from kubeiq.products.manager.impact.rules import rule_for

__all__ = ["CLUSTER_WIDE", "Impact", "ImpactQuery", "analyse"]

CLUSTER_WIDE = {("", "nodes"), ("", "namespaces")}
_ORDER = {"danger": 0, "warning": 1, "info": 2}


def analyse(api: ApiClient, query: ImpactQuery, readable: Readable) -> Impact:
    rule = rule_for(query)
    if rule is None:
        return Impact(known=False)
    seen = Seen(api, query, readable)
    try:
        rule(seen)
    except ApiException as exc:
        text = "It is not in the cluster any more" if exc.status == 404 else describe_error(exc)
        return Impact(checked=False, error=text)
    except Exception as exc:
        logger.warning("Impact check failed for {}/{}: {}", query.resource, query.name, exc)
        return Impact(checked=False, error=describe_error(exc))
    return Impact(
        effects=sorted(seen.effects, key=lambda e: _ORDER[e.tone]),
        unchecked=list(dict.fromkeys(seen.unchecked)),
    )
