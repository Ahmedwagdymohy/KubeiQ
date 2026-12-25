"""A SAML identity provider: signs assertions like a real one, and badly on request."""

import base64
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

from lxml import etree
from signxml.signer import XMLSigner

from fake_certs import Certificate

ENTITY_ID = "https://idp.acme.test/saml"
SSO_URL = "https://idp.acme.test/sso"
PERSISTENT = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"
A = "{urn:oasis:names:tc:SAML:2.0:assertion}"


def _at(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeSaml:
    def __init__(self) -> None:
        self.certificate = Certificate("idp.acme.test")

    def request(self, url: str) -> dict[str, str]:
        """What KubeiQ asked for, read from the address it sent the browser to."""
        assert url.startswith(f"{SSO_URL}?")
        packed = parse_qs(urlsplit(url).query)["SAMLRequest"][0]
        root = etree.fromstring(zlib.decompress(base64.b64decode(packed), -15))
        issuer = root.findtext(f"{A}Issuer")
        return {
            "id": root.get("ID"),
            "acs": root.get("AssertionConsumerServiceURL"),
            "audience": issuer,
        }

    def assertion(self, asked: dict[str, str], **change: Any) -> str:
        v = {
            "id": "_assertion1",
            "issuer": ENTITY_ID,
            "subject": "P-1001",
            "format": PERSISTENT,
            "recipient": asked["acs"],
            "in_response_to": asked["id"],
            "audience": asked["audience"],
            "not_before": _at(-30),
            "ends": _at(300),
            "confirm_ends": _at(300),
            "session_ends": _at(36000),
            "email": "alice@acme.io",
            "groups": ["kubeiq-viewers"],
        } | change
        groups = "".join(f"<saml:AttributeValue>{g}</saml:AttributeValue>" for g in v["groups"])
        answers = f'InResponseTo="{v["in_response_to"]}"' if v["in_response_to"] else ""
        audience = (
            f"<saml:AudienceRestriction><saml:Audience>{v['audience']}</saml:Audience>"
            "</saml:AudienceRestriction>"
            if v["audience"]
            else ""
        )
        return (
            f'<saml:Assertion xmlns:saml="{A[1:-1]}" ID="{v["id"]}" Version="2.0"'
            f' IssueInstant="{_at(0)}"><saml:Issuer>{v["issuer"]}</saml:Issuer>'
            f'<saml:Subject><saml:NameID Format="{v["format"]}">{v["subject"]}</saml:NameID>'
            '<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
            f'<saml:SubjectConfirmationData {answers} Recipient="{v["recipient"]}"'
            f' NotOnOrAfter="{v["confirm_ends"]}"/></saml:SubjectConfirmation></saml:Subject>'
            f'<saml:Conditions NotBefore="{v["not_before"]}" NotOnOrAfter="{v["ends"]}">'
            f"{audience}</saml:Conditions>"
            f'<saml:AuthnStatement AuthnInstant="{_at(0)}"'
            f' SessionNotOnOrAfter="{v["session_ends"]}"><saml:AuthnContext>'
            "<saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:unspecified"
            "</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>"
            '<saml:AttributeStatement><saml:Attribute Name="email"><saml:AttributeValue>'
            f'{v["email"]}</saml:AttributeValue></saml:Attribute><saml:Attribute Name="groups">'
            f"{groups}</saml:Attribute></saml:AttributeStatement></saml:Assertion>"
        )

    def sign(self, assertion: str, by: Certificate | None = None, **how: Any) -> str:
        by = by or self.certificate
        root = etree.fromstring(assertion)
        # The place the schema wants the signature: right after the issuer.
        place = etree.Element(
            "{http://www.w3.org/2000/09/xmldsig#}Signature",
            Id="placeholder",
            nsmap={"ds": "http://www.w3.org/2000/09/xmldsig#"},
        )
        root.insert(1, place)
        signer = XMLSigner(c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#", **how)
        signed = signer.sign(root, key=by.key, cert=[by.certificate], reference_uri=root.get("ID"))
        return etree.tostring(signed).decode()

    def respond(self, asked: dict[str, str], *assertions: str, **change: str) -> str:
        """The whole document, before it is encoded."""
        code = change.get("status", "urn:oasis:names:tc:SAML:2.0:status:Success")
        return (
            '<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="_response1"'
            f' Version="2.0" Destination="{change.get("destination", asked["acs"])}"'
            f' InResponseTo="{change.get("in_response_to", asked["id"])}">'
            f'<samlp:Status><samlp:StatusCode Value="{code}"/></samlp:Status>'
            f"{''.join(assertions)}</samlp:Response>"
        )

    def answer(self, asked: dict[str, str], **change: Any) -> str:
        return self.respond(asked, self.sign(self.assertion(asked, **change)))


def encode(document: str) -> str:
    return base64.b64encode(document.encode()).decode()
