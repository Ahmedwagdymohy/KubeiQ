"""Sign in with the company's identity provider: OpenID Connect, SAML 2.0 and LDAP (ADR 0031)."""

import logging

from kubeiq.core.extensions import Extensions
from kubeiq_ee.sso import admin_api, public_api
from kubeiq_ee.sso.source import Source


def register(extensions: Extensions) -> None:
    # At debug level it prints what it verifies: the whole assertion.
    logging.getLogger("signxml").setLevel(logging.WARNING)
    extensions.sign_in = Source()
    extensions.public_routers.append(public_api.router)
    extensions.routers.append(admin_api.router)
    extensions.routers.append(public_api.connect_router)
