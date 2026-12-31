"""LDAP and Active Directory: find the person with a service account, then check their password by
signing in to the directory as them.

The connection is always encrypted and the server's certificate always checked, before any password
is sent. Python's own TLS checks the name; ldap3's is replaced because it compares names itself.
"""

import ssl
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ldap3 import BASE, DEREF_NEVER, NONE, SIMPLE, SUBTREE, SYNC, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.auth.oidc.person import Person
from kubeiq_ee.sso.config import Ldap, tls_context

TIMEOUT = 8
# LDAP result codes (RFC 4511, appendix A)
OK, NO_SUCH_OBJECT = 0, 32
# Constraint violation, wrong kind of sign-in, invalid credentials, refused: the directory said no
# to this person. Anything else means it could not say.
REFUSED = (19, 48, 49, 53)
# "Is a member, also through groups in groups" (Active Directory's matching rule in chain)
IN_CHAIN = "1.2.840.113556.1.4.1941"
# The directory's own id of an entry, which outlives renames and moves.
IDS = {"ad": ("objectGUID",), "ldap": ("entryUUID", "ipaUniqueID", "nsUniqueId", "GUID")}


class WrongPasswordError(Exception):
    """Unknown name or wrong password. Which of the two is not said. ``subject`` is known when
    the name was."""

    def __init__(self, subject: str | None = None) -> None:
        super().__init__("Wrong username or password")
        self.subject = subject


class TooManyError(Exception):
    """This person has used up their attempts, whatever way their name was typed."""


@dataclass(frozen=True)
class Entry:
    dn: str
    subject: str
    names: tuple[str, ...]
    member_of: tuple[str, ...]


class _CheckedTls(Tls):  # type: ignore[misc]
    def __init__(self, context: ssl.SSLContext, host: str) -> None:
        super().__init__(validate=ssl.CERT_REQUIRED)
        self._context, self._host = context, host

    def wrap_socket(self, connection: Any, do_handshake: bool = False) -> None:
        connection.socket = self._context.wrap_socket(connection.socket, server_hostname=self._host)


def _unavailable(exc: Exception) -> SignInError:
    text = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in text:
        why = "its certificate is not trusted, or is for another name"
    elif "timed out" in text:
        why = "it did not answer in time"
    else:
        why = type(exc).__name__
    return SignInError("unavailable", f"Could not use the directory: {why}")


@contextmanager
def _connected(config: Ldap, dn: str, password: str) -> Iterator[Connection]:
    """A connection that is encrypted and checked, not signed in yet."""
    if not password.strip("\0 "):  # RFC 4513, 5.1.2: a name without a password "succeeds"
        raise WrongPasswordError
    tls = _CheckedTls(tls_context(config.ca_certificate), config.host)
    server = Server(
        config.host,
        port=config.port,
        use_ssl=config.security == "ldaps",
        tls=tls,
        get_info=NONE,
        connect_timeout=TIMEOUT,
    )
    connection = Connection(
        server,
        user=dn,
        password=password,
        authentication=SIMPLE,
        client_strategy=SYNC,
        auto_referrals=False,  # a referral would take the password to another server
        receive_timeout=TIMEOUT,
        read_only=True,
    )
    try:
        connection.open()
        if config.security == "starttls" and not connection.start_tls():
            raise SignInError("unavailable", "The directory does not offer StartTLS")
        yield connection
    except (LDAPException, OSError) as exc:
        raise _unavailable(exc) from None
    finally:
        try:
            connection.unbind()
        except (LDAPException, OSError):
            pass


def _code(connection: Connection) -> int:
    return int((connection.result or {}).get("result", -1))


@contextmanager
def _service(config: Ldap) -> Iterator[Connection]:
    outbound.check_host(config.url)
    try:
        with _connected(config, config.bind_dn, config.secret()) as connection:
            connection.bind()
            if _code(connection) != OK:
                raise SignInError("unavailable", "The directory refused the service account")
            yield connection
    except WrongPasswordError:
        if config.secret():
            raise
        raise SignInError("unavailable", "The service account has no password") from None


def _search(
    connection: Connection, base: str, where: str, scope: str, attributes: list[str]
) -> list[dict[str, Any]]:
    """The entries found. Trouble is an error, never "nothing found": that would take people's
    access away because the directory was slow."""
    connection.search(
        base,
        where,
        search_scope=scope,
        dereference_aliases=DEREF_NEVER,
        attributes=attributes,
        size_limit=2,
        time_limit=TIMEOUT,
    )
    code = _code(connection)
    if code == NO_SUCH_OBJECT:
        return []
    entries = [e for e in connection.response or [] if e.get("type") == "searchResEntry"]
    if code != OK and len(entries) < 2:
        raise SignInError("unavailable", f"The directory could not answer a search (code {code})")
    return entries


def _raw(entry: dict[str, Any], name: str) -> list[bytes]:
    """An attribute's values. The directory may write the name in other letters."""
    return next(
        (list(v) for k, v in entry["raw_attributes"].items() if k.lower() == name.lower()), []
    )


def _by_name(config: Ldap, username: str) -> str:
    return f"({config.login_attribute}={escape_filter_chars(username)})"


def _by_subject(subject: str) -> str:
    name, _, value = subject.partition(":")
    if name == "objectguid":
        try:
            value = "".join(f"\\{byte:02x}" for byte in uuid.UUID(value).bytes_le)
        except ValueError:
            value = escape_filter_chars(value)
    else:
        value = escape_filter_chars(value)
    return f"({name}={value})"


def _find(config: Ldap, connection: Connection, who: str) -> Entry | None:
    ids = IDS[config.directory]
    where = f"(&(objectClass=person){who})"
    wanted = [*ids, config.login_attribute, "mail", "memberOf"]
    found = _search(connection, config.base_dn, where, SUBTREE, wanted)
    if not found:
        return None
    if len(found) > 1:
        raise SignInError("failed", "Two people in the directory have this name")
    entry = found[0]
    subject = ""
    for name in ids:
        if values := _raw(entry, name):
            raw = values[0]
            guid = config.directory == "ad" and len(raw) == 16
            text = str(uuid.UUID(bytes_le=raw)) if guid else raw.decode("utf-8", "replace")
            subject = f"{name.lower()}:{text.lower()}"
            break
    if not subject or not entry.get("dn"):
        raise SignInError("failed", f"The directory shows no {ids[0]} for this person")

    def words(name: str) -> list[str]:
        return [v.decode("utf-8", "replace") for v in _raw(entry, name)]

    return Entry(
        dn=str(entry["dn"]),
        subject=subject,
        names=(*words("mail")[:1], *words(config.login_attribute)[:1]),
        member_of=tuple(words("memberOf")[:20]),
    )


def _groups(config: Ldap, connection: Connection, entry: Entry) -> frozenset[str]:
    """Which of the listed groups the person is in. The directory is asked about each one, so it
    decides what counts as the same name, and a long list of groups cannot be cut off."""
    dn = escape_filter_chars(entry.dn)
    where = (
        f"(member:{IN_CHAIN}:={dn})"
        if config.directory == "ad"
        else f"(|(member={dn})(uniqueMember={dn}))"
    )
    listed = dict.fromkeys(rule.group for rule in config.rules)
    return frozenset(g for g in listed if _search(connection, g, where, BASE, ["1.1"]))


def issuer(config: Ldap) -> str:
    return f"ldap:{config.base_dn.lower()}"


def _person(config: Ldap, connection: Connection, entry: Entry) -> Person:
    return Person(
        kind="ldap",
        issuer=issuer(config),
        subject=entry.subject,
        names=entry.names,
        groups=_groups(config, connection, entry),
    )


def sign_in(config: Ldap, username: str, password: str, may_try: Callable[[str], bool]) -> Person:
    """The person with this name and password (blocking). ``may_try`` is asked with their lasting
    id before the password is: names have many spellings, people do not."""
    if not username or not password or "\0" in password:
        raise WrongPasswordError
    with _service(config) as service:
        entry = _find(config, service, _by_name(config, username))
        if entry is None:
            raise WrongPasswordError
        if not may_try(entry.subject):
            raise TooManyError
        _check_password(config, entry, password)
        return _person(config, service, entry)


def is_password(config: Ldap, subject: str, password: str) -> bool:
    """Whether this is the password of the person with this lasting id (blocking)."""
    if not password or "\0" in password:
        return False
    with _service(config) as service:
        entry = _find(config, service, _by_subject(subject))
        if entry is None or entry.subject != subject:
            return False
        _check_password(config, entry, password)
        return True


def _check_password(config: Ldap, entry: Entry, password: str) -> None:
    try:
        with _connected(config, entry.dn, password) as person:
            person.bind()
            code = _code(person)
    except WrongPasswordError:
        raise WrongPasswordError(entry.subject) from None
    if code in REFUSED:
        raise WrongPasswordError(entry.subject)
    if code != OK:
        raise SignInError("unavailable", f"The directory could not check the password ({code})")


def test(config: Ldap, username: str | None) -> tuple[str, Person | None, tuple[str, ...]]:
    """(message, the person looked up, the groups their entry names) (blocking)."""
    with _service(config) as service:
        _search(service, config.base_dn, "(objectClass=*)", BASE, ["1.1"])
        if service.result["result"] == NO_SUCH_OBJECT:
            raise SignInError("failed", "The search base does not exist in the directory")
        ready = "The connection is encrypted and the service account can sign in"
        if not username:
            return f"{ready}. Enter a user name to see which groups KubeiQ finds", None, ()
        entry = _find(config, service, _by_name(config, username))
        if entry is None:
            raise SignInError("failed", f"{ready}, but nobody named {username} was found")
        return ready, _person(config, service, entry), entry.member_of
