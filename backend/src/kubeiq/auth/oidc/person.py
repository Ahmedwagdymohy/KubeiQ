"""Someone an identity provider vouched for."""

from dataclasses import dataclass
from datetime import datetime

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc.config import Kind

MAX_SUBJECT = 256


@dataclass(frozen=True)
class Person:
    kind: Kind
    issuer: str  # who vouches, with the kind in front: "oidc:https://login.example.com"
    subject: str  # the provider's own id for them, which never passes to someone else
    names: tuple[str, ...]  # what to call them, best first. Only ever a label
    groups: frozenset[str]
    until: datetime | None = None  # when the provider ends their session
    # Addresses the provider says are theirs, lower case. Used once and for one thing: to find the
    # invitation an admin made for them (auth/oidc/accounts.py). After that only ``subject`` counts.
    emails: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        usable = self.subject and self.subject.isprintable() and len(self.subject) <= MAX_SUBJECT
        if not usable or len(self.issuer) > 512:
            raise SignInError("failed", "The provider sent no usable id for this person")
