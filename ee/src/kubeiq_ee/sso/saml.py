"""SAML 2.0 for sign-ins that start at KubeiQ (Web Browser SSO profile).

signxml checks the signature, with the certificates saved in Settings and nothing the document
brings along. From then on only the element it hands back is read: exactly the bytes that were
signed, parsed again. What stands elsewhere in the document cannot matter, which is the answer to
signature wrapping. The document is refused before that when it holds a document type, an entity
or a comment, or more than one assertion.
"""

import base64
import binascii
import secrets
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

from lxml import etree
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from signxml.exceptions import InvalidCertificate, SignXMLException
from signxml.verifier import SignatureConfiguration, XMLVerifier

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.auth.oidc.person import Person
from kubeiq_ee.sso.config import Saml, certificates

MAX_BYTES = 512 * 1024
SKEW = timedelta(seconds=60)

ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"
PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"
SIGNATURE = "http://www.w3.org/2000/09/xmldsig#"
POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
TRANSIENT_FORMAT = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"

# No SHA-1, no DSA and no HMAC: with HMAC the "key" would be the public certificate.
_METHODS = frozenset(
    {
        SignatureMethod.RSA_SHA256,
        SignatureMethod.RSA_SHA384,
        SignatureMethod.RSA_SHA512,
        SignatureMethod.SHA256_RSA_MGF1,
        SignatureMethod.SHA384_RSA_MGF1,
        SignatureMethod.SHA512_RSA_MGF1,
        SignatureMethod.ECDSA_SHA256,
        SignatureMethod.ECDSA_SHA384,
        SignatureMethod.ECDSA_SHA512,
    }
)
_DIGESTS = frozenset({DigestAlgorithm.SHA256, DigestAlgorithm.SHA384, DigestAlgorithm.SHA512})
_SIGNED_ASSERTION = SignatureConfiguration(
    require_x509=True,
    location=f"./{{{ASSERTION}}}Assertion/",
    expect_references=1,
    signature_methods=_METHODS,
    digest_algorithms=_DIGESTS,
)


@dataclass(frozen=True)
class Answer:
    """A checked assertion. It counts only for the browser that started ``request_id``."""

    request_id: str
    person: Person


def _refuse(reason: str) -> SignInError:
    return SignInError("failed", reason)


def new_request_id() -> str:
    return f"_{secrets.token_hex(20)}"  # an XML ID cannot start with a digit


def start(config: Saml, request_id: str) -> str:
    """Where to send the browser: the sign-in request in the address (HTTP-Redirect binding)."""
    root = etree.Element(
        f"{{{PROTOCOL}}}AuthnRequest",
        {
            "ID": request_id,
            "Version": "2.0",
            "IssueInstant": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Destination": config.sso_url,
            "ProtocolBinding": POST,
            "AssertionConsumerServiceURL": config.acs_url,
        },
        nsmap={"samlp": PROTOCOL, "saml": ASSERTION},
    )
    etree.SubElement(root, f"{{{ASSERTION}}}Issuer").text = config.audience
    raw = zlib.compress(etree.tostring(root))[2:-4]  # plain DEFLATE, as the binding wants it
    query = urlencode({"SAMLRequest": base64.b64encode(raw).decode()})
    return f"{config.sso_url}{'&' if urlsplit(config.sso_url).query else '?'}{query}"


def check(config: Saml, encoded: str, now: datetime | None = None) -> Answer:
    """The person a response vouches for. Raises ``SignInError`` for anything not in order."""
    now = now or datetime.now(UTC)
    root = _parse(encoded)
    _check_envelope(root, config)
    assertion = _signed_assertion(root, config)
    _check_conditions(assertion, config, now)
    request_id = _check_confirmation(assertion, config, now)
    if root.get("InResponseTo", request_id) != request_id:
        raise _refuse("The response and its assertion answer different sign-ins")
    ends = _session_end(assertion, now)
    return Answer(request_id, _person(config, assertion, ends))


# ---------- The document ----------


def _parse(encoded: str) -> etree._Element:
    if len(encoded) > MAX_BYTES * 4 // 3 + 4:
        raise _refuse("The response is too large")
    try:
        raw = base64.b64decode("".join(encoded.split()), validate=True)
    except (binascii.Error, ValueError):
        raise _refuse("The response is not valid base64") from None
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )
    try:
        root = etree.fromstring(raw, parser)
    except (etree.XMLSyntaxError, ValueError):
        raise _refuse("The response is not valid XML") from None
    info = root.getroottree().docinfo
    if info.doctype or info.internalDTD is not None or info.externalDTD is not None:
        raise _refuse("The response declares a document type")
    # Text around a comment reads as two pieces: "admin@acme.io<!---->.evil.com". No identity
    # provider writes any of these.
    outside = [*root.itersiblings(), *root.itersiblings(preceding=True)]
    if outside or any(not isinstance(e.tag, str) for e in root.iter()):
        raise _refuse("The response holds comments, instructions or entities")
    return root


def _check_envelope(root: etree._Element, config: Saml) -> None:
    """The response around the assertion. Usually not signed, so nothing here is trusted: these
    checks only refuse."""
    if root.tag != f"{{{PROTOCOL}}}Response":
        raise _refuse("This is not a SAML response")
    status = root.find(f"{{{PROTOCOL}}}Status/{{{PROTOCOL}}}StatusCode")
    if status is None or status.get("Value") != SUCCESS:
        raise _refuse("The provider did not sign this person in")
    if root.get("Destination", config.acs_url) != config.acs_url:
        raise _refuse("The response was sent to another address than the one saved")
    if next(root.iter(f"{{{ASSERTION}}}EncryptedAssertion"), None) is not None:
        raise _refuse("The assertion is encrypted. Turn assertion encryption off")
    everywhere = list(root.iter(f"{{{ASSERTION}}}Assertion"))
    if len(everywhere) != 1 or everywhere[0].getparent() is not root:
        raise _refuse("The response must hold exactly one assertion")
    ids = [v for e in root.iter() for k, v in e.attrib.items() if _local(k).lower() == "id"]
    if len(ids) != len(set(ids)):
        raise _refuse("Two elements of the response have the same ID")


def _local(name: object) -> str:
    return str(name).rpartition("}")[2]


def _signed_assertion(root: etree._Element, config: Saml) -> etree._Element:
    """The assertion as it was signed, and nothing else."""
    original = root.find(f"{{{ASSERTION}}}Assertion")
    if original is None or not original.get("ID"):
        raise _refuse("The assertion has no ID")
    signatures = original.findall(f"{{{SIGNATURE}}}Signature")
    if not signatures:
        raise _refuse("The assertion is not signed. Let the provider sign assertions")
    # One, and directly in the assertion: which one was checked is never a question.
    if len(signatures) != 1 or len(list(original.iter(f"{{{SIGNATURE}}}Signature"))) != 1:
        raise _refuse("The assertion holds more than one signature")
    document = etree.tostring(root)
    reason = "The signature does not match the saved certificate"
    for certificate in certificates(config.certificate):
        try:
            result = XMLVerifier().verify(
                document,
                x509_cert=certificate,
                id_attribute="ID",
                expect_config=_SIGNED_ASSERTION,
            )
        except InvalidCertificate:
            reason = "The saved signing certificate has ended or is not valid yet"
            continue
        except (SignXMLException, etree.LxmlError, ValueError, TypeError, AttributeError):
            continue  # another certificate may fit; its message could repeat the document
        except Exception as exc:  # cryptography's InvalidSignature, or a malformed signature
            reason = f"The signature cannot be checked: {type(exc).__name__}"
            continue
        signed = None if isinstance(result, list) else result.signed_xml
        if (
            signed is None
            or signed.tag != f"{{{ASSERTION}}}Assertion"
            or signed.get("ID") != original.get("ID")
        ):
            raise _refuse("The signature covers something else than the assertion")
        return signed
    raise _refuse(reason)


# ---------- What the signed assertion says ----------


def _time(element: etree._Element, name: str) -> datetime | None:
    value = element.get(name)
    if value is None:
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        raise _refuse("The assertion holds a time that cannot be read") from None
    if found.tzinfo is None:  # SAML times are in UTC
        found = found.replace(tzinfo=UTC)
    return found


def _text(element: etree._Element | None) -> str:
    if element is None or len(element):  # an element inside would cut the text short
        return ""
    return (element.text or "").strip()


def _check_conditions(assertion: etree._Element, config: Saml, now: datetime) -> None:
    if _text(assertion.find(f"{{{ASSERTION}}}Issuer")) != config.entity_id:
        raise _refuse("The assertion comes from another identity provider than the one saved")
    found = assertion.findall(f"{{{ASSERTION}}}Conditions")
    if len(found) != 1:
        raise _refuse("The assertion has no conditions")
    before, after = _time(found[0], "NotBefore"), _time(found[0], "NotOnOrAfter")
    if before is not None and now + SKEW < before:
        raise _refuse("The assertion is not valid yet. Check the clocks of both servers")
    if after is None or now - SKEW >= after:
        raise _refuse("The assertion has expired. Check the clocks of both servers")
    limits = found[0].findall(f"{{{ASSERTION}}}AudienceRestriction")
    for limit in limits:  # every restriction has to allow us
        if config.audience not in [_text(a) for a in limit.findall(f"{{{ASSERTION}}}Audience")]:
            raise _refuse("The assertion is meant for another application")
    if not limits:
        raise _refuse("The assertion does not say which application it is for")


def _check_confirmation(assertion: etree._Element, config: Saml, now: datetime) -> str:
    """The request this assertion answers. It has to name KubeiQ's address and a request, so one
    that starts at the provider, or was made for another site, is refused."""
    for confirmation in assertion.findall(
        f"{{{ASSERTION}}}Subject/{{{ASSERTION}}}SubjectConfirmation"
    ):
        data = confirmation.find(f"{{{ASSERTION}}}SubjectConfirmationData")
        if confirmation.get("Method") != BEARER or data is None:
            continue
        ends = _time(data, "NotOnOrAfter")
        if (
            data.get("Recipient") == config.acs_url
            and data.get("InResponseTo")
            and data.get("NotBefore") is None
            and ends is not None
            and now - SKEW < ends
        ):
            return str(data.get("InResponseTo"))
    raise _refuse("The assertion is not a current answer to a sign-in started at this address")


def _session_end(assertion: etree._Element, now: datetime) -> datetime | None:
    statements = assertion.findall(f"{{{ASSERTION}}}AuthnStatement")
    if not statements:
        raise _refuse("The assertion does not say that the person signed in")
    ends = [t for s in statements if (t := _time(s, "SessionNotOnOrAfter"))]
    if ends and min(ends) <= now:
        raise _refuse("The person's session at the provider has ended")
    return min(ends, default=None)


def _attributes(assertion: etree._Element) -> Iterator[tuple[tuple[str, ...], list[str]]]:
    for attribute in assertion.iterfind(
        f"{{{ASSERTION}}}AttributeStatement/{{{ASSERTION}}}Attribute"
    ):
        values = [_text(v) for v in attribute.findall(f"{{{ASSERTION}}}AttributeValue")]
        names = tuple(n for n in (attribute.get("Name"), attribute.get("FriendlyName")) if n)
        yield names, [v for v in values if v]


def _values(assertion: etree._Element, wanted: str) -> list[str]:
    return [v for names, values in _attributes(assertion) if wanted in names for v in values]


def _person(config: Saml, assertion: etree._Element, ends: datetime | None) -> Person:
    name_id = assertion.find(f"{{{ASSERTION}}}Subject/{{{ASSERTION}}}NameID")
    subject, form = _text(name_id), "" if name_id is None else name_id.get("Format", "")
    if config.subject_attribute:
        found = _values(assertion, config.subject_attribute)
        if len(found) != 1:
            raise _refuse("The attribute chosen as the lasting ID is missing or not unique")
        subject = found[0]
    elif form == TRANSIENT_FORMAT:
        raise _refuse("The NameID changes at every sign-in. Use the persistent format")
    elif form == EMAIL_FORMAT or ("@" in subject and "persistent" not in form):
        raise _refuse(
            "The NameID is an email address, which can pass to someone else. Use the persistent "
            "format, or choose an attribute that never changes as the lasting ID"
        )
    return Person(
        kind="saml",
        issuer=f"saml:{config.entity_id}",
        subject=subject,
        names=(*_values(assertion, config.name_attribute)[:1], _text(name_id)),
        groups=frozenset(_values(assertion, config.groups_attribute)),
        until=ends,
    )


def test(config: Saml, now: datetime | None = None) -> str:
    """What can be checked without a person signing in (blocking)."""
    now = now or datetime.now(UTC)
    current = [c for c in certificates(config.certificate) if c.not_valid_after_utc > now]
    if not current:
        raise SignInError("failed", "The signing certificate has ended")
    last = max(c.not_valid_after_utc for c in current)
    note = f"The signing certificate is valid until {last.day} {last:%B %Y}. "
    try:
        outbound.request(config.sso_url)
        note += "The sign-on address answers. "
    except SignInError as exc:
        # The browser goes there, not this server, which may have no way to it.
        note += f"This server cannot open the sign-on address ({exc.reason}); browsers must. "
    return note + "Only a real sign-in checks the signature, the ID and the groups"
