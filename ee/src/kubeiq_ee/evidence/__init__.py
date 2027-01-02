"""Compliance evidence packs: NIS2, DORA and CRA mapped to what KubeiQ records (ADR 0075)."""

from kubeiq.core.extensions import Extensions
from kubeiq_ee.evidence.api import build_router


def register(extensions: Extensions) -> None:
    extensions.routers.append(build_router())
