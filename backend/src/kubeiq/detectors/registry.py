"""Detector registry. A detector is a pure function: EvidenceBundle -> list[Finding]."""

from collections.abc import Callable

from loguru import logger

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.fallback import unexplained_pods
from kubeiq.detectors.models import Finding

Detector = Callable[[EvidenceBundle], list[Finding]]

_DETECTORS: dict[str, Detector] = {}


def detector(name: str) -> Callable[[Detector], Detector]:
    def register(fn: Detector) -> Detector:
        _DETECTORS[name] = fn
        return fn

    return register


def run_detectors(bundle: EvidenceBundle) -> list[Finding]:
    # Import modules for their registration side effect.
    from kubeiq.detectors import (  # noqa: F401
        admission,
        autoscaling,
        containers,
        dns,
        evictions,
        ingress,
        jobs,
        metrics,
        network,
        nodes,
        probes,
        scheduling,
        storage,
        workloads,
    )

    findings: list[Finding] = []
    for name, fn in _DETECTORS.items():
        try:
            findings.extend(fn(bundle))
        except Exception:
            # A buggy detector must never break an investigation.
            logger.exception("Detector {} failed", name)
    # Rules from the admin's detector packs (ADR 0058), after the built-in ones.
    try:
        from kubeiq.detectors import packs

        if loaded := packs.active().packs:
            findings.extend(packs.findings(bundle, loaded))
    except Exception:
        logger.exception("Detector packs failed")
    metrics.annotate(findings, bundle)
    # Safety net: every unhealthy pod must end up in at least one finding.
    return findings + unexplained_pods(bundle, findings)
