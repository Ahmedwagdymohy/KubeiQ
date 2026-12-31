"""KubeiQ commercial features. Licensed under ee/LICENSE, not Apache-2.0.

The core calls ``register`` at startup when this package is present.
"""

from collections.abc import Mapping

from kubeiq.core.extensions import Extensions
from kubeiq_ee import agentaudit, audit, evidence, roles, sso
from kubeiq_ee.licensing.api import build_router
from kubeiq_ee.licensing.keys import TRUSTED_KEYS
from kubeiq_ee.licensing.manager import LicenseManager


def register(extensions: Extensions, trusted: Mapping[str, str] = TRUSTED_KEYS) -> None:
    """``trusted`` is an argument so tests can pass keys they made. The app never passes it, and
    no setting or environment variable reaches it (ADR 0020)."""
    manager = LicenseManager(trusted)
    extensions.plan_source = manager
    extensions.routers.append(build_router(manager))
    sso.register(extensions)
    audit.register(extensions)
    roles.register(extensions)
    evidence.register(extensions)
    agentaudit.register(extensions)
