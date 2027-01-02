"""Someone an identity provider vouched for."""

import re
from dataclasses import dataclass
from datetime import datetime

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc.config import Kind

MAX_SUBJECT = 256
# Plain letters only. Other alphabets have characters that look like these or turn into them in
# lower case (the Kelvin sign becomes "k"), and one address must never pass for another.
_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def address(text: object) -> str | None:
    """An email address in the one form invitations are stored and matched in, or None when it is
    not a plain one."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if len(text) > 254 or not text.isascii() or not _ADDRESS.fullmatch(text):
        return None
    return text.lower()


@dataclass(frozen=True)
class Person:
    kind: Kind
    issuer: str  # who vouches, with the kind in front: "oidc:https://login.example.com"
    subject: str  # the provider's own id for them, which never passes to someone else
    names: tuple[str, ...]  # what to call them, best first. Only ever a label
    groups: frozenset[str]
    until: datetime | None = None  # when the provider ends their session
    # Addresses the provider vouches are theirs (``address`` form). Used once and for one thing:
    # to find the invitation an admin made for them (auth/oidc/accounts.py). After that only
    # ``subject`` counts.
    emails: tuple[str, ...] = ()
    # For each of ``emails``: "verified" by the provider, or let in by a switch an admin turned
    # on, "unstated" (no word on whether it was verified) or "username" (the sign-in name).
    email_ways: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        usable = self.subject and self.subject.isprintable() and len(self.subject) <= MAX_SUBJECT
        if not usable or len(self.issuer) > 512:
            raise SignInError("failed", "The provider sent no usable id for this person")
