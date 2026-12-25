"""SAML: a signed answer from a fake provider, and the ways people forge one."""

import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from signxml.signer import XMLSigner

from fake_certs import Certificate
from fake_saml import ENTITY_ID, SSO_URL, FakeSaml, _at, encode
from office import ADDRESS, Office, access, error, me

START = "/api/v1/auth/sso/saml/start"
ACS = "/api/v1/auth/sso/saml/acs"
FINISH = "/api/v1/auth/sso/saml/finish"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"


@pytest.fixture(scope="module")
def idp() -> FakeSaml:
    return FakeSaml()


def settings(idp: FakeSaml, **more: Any) -> dict[str, Any]:
    return {
        "entity_id": ENTITY_ID,
        "sso_url": SSO_URL,
        "certificate": idp.certificate.pem,
    } | more


@pytest.fixture
def on(office: Office, idp: FakeSaml) -> Office:
    office.turn_on("saml", **settings(idp))
    return office


def leave(office: Office, idp: FakeSaml, next: str = "/") -> tuple[TestClient, dict[str, str]]:
    """A browser on its way to the provider, and what KubeiQ asked there."""
    browser = office.browser()
    start = browser.get(START, params={"next": next})
    assert start.status_code == 303, start.text
    return browser, idp.request(start.headers["location"])


def post(office: Office, document: str) -> Any:
    """The provider's page posts the answer. A post from another site carries no cookies."""
    return office.browser().post(ACS, data={"SAMLResponse": encode(document), "RelayState": "x"})


def come_back(office: Office, browser: TestClient, document: str) -> Any:
    answer = post(office, document)
    if answer.headers["location"] != FINISH:
        return answer
    return browser.get(FINISH)


def refused(office: Office, document: str) -> str:
    """The reason in the activity log, after checking that nobody got in."""
    before = len(office.log("auth.login", ok=False))
    assert error(post(office, document)) in ("failed", "expired")
    assert office.names() == ["admin"]
    events = office.log("auth.login", ok=False)
    assert len(events) == before + 1
    return str(events[0]["detail"])


def test_a_signed_answer_signs_the_person_in(on: Office, idp: FakeSaml) -> None:
    browser, asked = leave(on, idp, "/map")
    assert asked["acs"] == f"{ADDRESS}{ACS}"
    done = come_back(on, browser, idp.answer(asked, groups=["kubeiq-editors"]))
    assert done.headers["location"] == "/map"
    assert me(browser)["username"] == "alice@acme.io"
    assert me(browser)["auth_provider"] == "saml"
    assert access(browser) == ("user", {"Shop": "editor"})


def test_the_provider_may_sign_the_response_too(on: Office, idp: FakeSaml) -> None:
    browser, asked = leave(on, idp)
    whole = idp.sign(idp.answer(asked))
    assert whole.count("SignatureValue>") == 4
    assert come_back(on, browser, whole).headers["location"] == "/"
    assert me(browser) is not None


# ---------- Whose answer is it ----------


def test_an_answer_works_once(on: Office, idp: FakeSaml) -> None:
    browser, asked = leave(on, idp)
    document = idp.answer(asked)
    cookies = dict(browser.cookies)
    assert come_back(on, browser, document).headers["location"] == "/"
    assert refused_again(on, document) == "This answer was used already"
    thief = on.browser()  # even with the cookie of the sign-in
    thief.cookies.update(cookies)
    assert error(thief.get(FINISH)) == "expired"
    assert me(thief) is None


def refused_again(office: Office, document: str) -> str:
    assert error(post(office, document)) == "expired"
    return str(office.log("auth.login", ok=False)[0]["detail"])


def test_an_answer_counts_only_in_the_browser_that_asked(on: Office, idp: FakeSaml) -> None:
    victim, _ = leave(on, idp)
    attacker, asked = leave(on, idp)
    assert post(on, idp.answer(asked)).headers["location"] == FINISH
    assert error(victim.get(FINISH)) == "expired"  # login CSRF
    assert error(on.browser().get(FINISH)) == "expired"
    assert me(victim) is None
    assert attacker.get(FINISH).headers["location"] == "/"


def test_sign_ins_start_at_kubeiq(on: Office, idp: FakeSaml) -> None:
    """An answer nobody asked for (IdP-initiated) names no request, or one that no browser has."""
    _, asked = leave(on, idp)
    unasked = idp.sign(idp.assertion(asked, in_response_to=""))
    assert "started at this address" in refused(on, idp.respond(asked, unasked))
    assert post(on, idp.answer(asked | {"id": "_made-up"})).headers["location"] == FINISH
    assert error(on.browser().get(FINISH)) == "expired"


def test_the_response_and_the_assertion_answer_the_same_request(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    document = idp.respond(asked, idp.sign(idp.assertion(asked)), in_response_to="_other")
    assert "different sign-ins" in refused(on, document)


# ---------- What the assertion says ----------


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"audience": "https://another.app"}, "another application"),
        ({"audience": ""}, "which application"),
        ({"recipient": "https://another.app/acs"}, "started at this address"),
        ({"issuer": "https://other-idp.test"}, "another identity provider"),
        ({"ends": _at(-3600)}, "has expired"),
        ({"not_before": _at(3600)}, "not valid yet"),
        ({"confirm_ends": _at(-3600)}, "started at this address"),
        ({"session_ends": _at(-3600)}, "session at the provider has ended"),
        ({"format": "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"}, "changes at every"),
        ({"format": EMAIL_FORMAT, "subject": "alice@acme.io"}, "can pass to someone else"),
        ({"format": "", "subject": "alice@acme.io"}, "can pass to someone else"),
        ({"subject": ""}, "no usable id"),
        ({"ends": "soon"}, "cannot be read"),
    ],
)
def test_a_signed_assertion_that_is_not_for_us_or_not_for_now(
    on: Office, idp: FakeSaml, change: dict[str, Any], why: str
) -> None:
    _, asked = leave(on, idp)
    assert why in refused(on, idp.answer(asked, **change))


def test_the_recipient_does_not_follow_the_host_header(on: Office, idp: FakeSaml) -> None:
    """A site that got an assertion of its own cannot pass it on by claiming its own address."""
    _, asked = leave(on, idp)
    evil = asked | {"acs": f"http://evil.example{ACS}", "audience": "http://evil.example"}
    answer = on.browser().post(
        ACS, data={"SAMLResponse": encode(idp.answer(evil))}, headers={"Host": "evil.example"}
    )
    assert error(answer) == "failed"


def test_the_provider_said_no(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    status = "urn:oasis:names:tc:SAML:2.0:status:Responder"
    document = idp.respond(asked, idp.sign(idp.assertion(asked)), status=status)
    assert "did not sign this person in" in refused(on, document)


# ---------- The signature ----------


def test_an_assertion_must_be_signed_itself(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    plain = idp.respond(asked, idp.assertion(asked))
    assert "is not signed" in refused(on, plain)
    assert "is not signed" in refused(on, idp.sign(plain))  # only the response is


def test_signed_by_someone_else(on: Office, idp: FakeSaml) -> None:
    """The document brings its own certificate along. Only the saved one counts."""
    _, asked = leave(on, idp)
    forged = idp.sign(idp.assertion(asked), by=Certificate("idp.acme.test"))
    assert "does not match the saved certificate" in refused(on, idp.respond(asked, forged))


def test_changed_after_signing(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    document = idp.answer(asked)
    for old, new in (("kubeiq-viewers", "kubeiq-admins"), ("P-1001", "P-0001")):
        assert "does not match" in refused(on, document.replace(old, new))


def test_weak_signatures_are_refused(on: Office, idp: FakeSaml) -> None:
    class Weak(XMLSigner):
        def check_deprecated_methods(self) -> None:
            pass

    _, asked = leave(on, idp)
    strong = idp.sign(idp.assertion(asked))
    for name in ("rsa-sha1", "hmac-sha256"):
        algorithm = f"http://www.w3.org/2000/09/xmldsig#{name}"
        weak = re.sub(r'(SignatureMethod Algorithm=")[^"]+', rf"\1{algorithm}", strong)
        assert weak != strong
        assert "does not match" in refused(on, idp.respond(asked, weak))
    from kubeiq_ee.sso import saml

    allowed = {m.name for m in saml._METHODS} | {d.name for d in saml._DIGESTS}
    assert not [n for n in allowed if "SHA1" in n or "HMAC" in n or "DSA_" in n[:4]]
    assert SignatureMethod.HMAC_SHA256 not in saml._METHODS
    assert DigestAlgorithm.SHA1 not in saml._DIGESTS


# ---------- Signature wrapping: a real signature, and another assertion for the reader ----------


def _evil(idp: FakeSaml, asked: dict[str, str]) -> str:
    return idp.assertion(asked, id="_evil", subject="P-0001", groups=["kubeiq-admins"])


def _evil_first(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    return idp.respond(asked, _evil(idp, asked), signed)


def _evil_last(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    return idp.respond(asked, signed, _evil(idp, asked))


def _signed_in_extensions(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    wrapped = f"<samlp:Extensions>{signed}</samlp:Extensions>"
    return idp.respond(asked, _evil(idp, asked)).replace(
        "<samlp:Status>", f"{wrapped}<samlp:Status>"
    )


def _signature_moved_to_evil(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    """The evil assertion carries the good signature, and the signed one inside its object."""
    found = re.search(r"<ds:Signature.*</ds:Signature>", signed, re.S)
    assert found
    original = signed.replace(found[0], "")
    signature = found[0].replace(
        "</ds:Signature>", f"<ds:Object>{original}</ds:Object></ds:Signature>"
    )
    evil = _evil(idp, asked).replace("</saml:Issuer>", f"</saml:Issuer>{signature}", 1)
    return idp.respond(asked, evil)


def _signed_inside_evil(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    evil = _evil(idp, asked).replace("</saml:Assertion>", f"{signed}</saml:Assertion>")
    return idp.respond(asked, evil)


def _same_id_twice(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    evil = _evil(idp, asked).replace('ID="_evil"', 'ID="_assertion1"')
    return idp.respond(asked, evil, signed)


def _id_on_another_element(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    return idp.respond(asked, signed).replace("<samlp:Status>", '<samlp:Status Id="_assertion1">')


def _signature_beside_it(idp: FakeSaml, asked: dict[str, str], signed: str) -> str:
    found = re.search(r"<ds:Signature.*</ds:Signature>", signed, re.S)
    assert found
    return idp.respond(asked, found[0], signed.replace(found[0], ""))


@pytest.mark.parametrize(
    "wrap",
    [
        _evil_first,
        _evil_last,
        _signed_in_extensions,
        _signature_moved_to_evil,
        _signed_inside_evil,
        _same_id_twice,
        _id_on_another_element,
        _signature_beside_it,
    ],
)
def test_signature_wrapping(
    on: Office, idp: FakeSaml, wrap: Callable[[FakeSaml, dict[str, str], str], str]
) -> None:
    _, asked = leave(on, idp)
    why = refused(on, wrap(idp, asked, idp.sign(idp.assertion(asked))))
    assert "assertion" in why or "same ID" in why


def test_a_signature_over_something_else(on: Office, idp: FakeSaml) -> None:
    """The signature stands in the assertion but covers the status next to it."""
    _, asked = leave(on, idp)
    signed = idp.sign(idp.assertion(asked, id="_other"))
    found = re.search(r"<ds:Signature.*</ds:Signature>", signed, re.S)
    assert found
    evil = _evil(idp, asked).replace("</saml:Issuer>", f"</saml:Issuer>{found[0]}", 1)
    assert "does not match" in refused(on, idp.respond(asked, evil))


# ---------- XML tricks ----------


def test_a_comment_cannot_cut_a_name_short(on: Office, idp: FakeSaml) -> None:
    """Canonical XML drops comments, so the signature still fits after one is added."""
    _, asked = leave(on, idp)
    signed = idp.answer(asked, subject="P-0001.evil", email="ceo@acme.io.evil.example")
    for old, new in (
        ("P-0001.evil", "P-0001<!---->.evil"),
        ("ceo@acme.io.evil", "ceo@acme.io<!-- x -->.evil"),
        ("P-0001.evil", "P-0001<?x y?>.evil"),
    ):
        assert old in signed
        assert "comments" in refused(on, signed.replace(old, new))
    assert "comments" in refused(on, f"{signed}<!-- after -->")


def test_an_element_inside_a_value_does_not_cut_it_short(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    assert "no usable id" in refused(on, idp.answer(asked, subject="P-0001<x/>.evil"))


def test_entities_are_never_read(on: Office, idp: FakeSaml) -> None:
    _, asked = leave(on, idp)
    document = idp.answer(asked)
    laughs = "".join(
        f'<!ENTITY l{i} "{f"&l{i - 1};" * 10}">' if i else '<!ENTITY l0 "lol">' for i in range(9)
    )
    for declared in (laughs, '<!ENTITY l8 SYSTEM "file:///etc/passwd">'):
        bomb = f"<!DOCTYPE r [{declared}]>" + document.replace("P-1001", "&l8;")
        assert refused(on, bomb) in (
            "The response declares a document type",
            "The response is not valid XML",
        )
    assert "document type" in refused(on, f"<!DOCTYPE r>{document}")


def test_junk_is_refused_and_does_not_flood_the_log(on: Office, idp: FakeSaml) -> None:
    browser = on.browser()
    for body in ({}, {"SAMLResponse": "%%%"}, {"SAMLResponse": encode("<a/>")}):
        assert error(browser.post(ACS, data=body)) == "failed"
    big = {"SAMLResponse": "A" * 2_000_000}
    assert error(browser.post(ACS, data=big)) == "failed"
    for _ in range(40):
        browser.post(ACS, data={"SAMLResponse": encode("<a/>")})
    assert len(on.log("auth.login", ok=False)) == 20


# ---------- Settings that change what is read ----------


def test_an_attribute_can_be_the_lasting_id(office: Office, idp: FakeSaml) -> None:
    rules = [office.rule("kubeiq-viewers", "viewer", "Shop")]
    office.turn_on("saml", **settings(idp, subject_attribute="groups", rules=rules))
    browser, asked = leave(office, idp)
    document = idp.answer(asked, format=EMAIL_FORMAT, subject="alice@acme.io")
    assert come_back(office, browser, document).headers["location"] == "/"
    _, asked = leave(office, idp)
    two = idp.answer(asked, groups=["kubeiq-viewers", "b"])
    assert error(post(office, two)) == "failed"


def test_a_new_certificate_can_be_added_before_the_switch(office: Office, idp: FakeSaml) -> None:
    old = Certificate("idp.acme.test")
    office.turn_on("saml", **settings(idp, certificate=old.pem + idp.certificate.pem))
    browser, asked = leave(office, idp)
    assert come_back(office, browser, idp.answer(asked)).headers["location"] == "/"


def test_an_ended_certificate_is_refused(office: Office) -> None:
    idp = FakeSaml()
    idp.certificate = Certificate("idp.acme.test", days=5, ago=10)
    office.turn_on("saml", **settings(idp))
    _, asked = leave(office, idp)
    assert "certificate has ended" in refused(office, idp.answer(asked))


def test_no_assertion_is_logged(
    on: Office, idp: FakeSaml, capfd: pytest.CaptureFixture[str]
) -> None:
    import logging

    assert not logging.getLogger("signxml.processor").isEnabledFor(logging.DEBUG)
    browser, asked = leave(on, idp)
    come_back(on, browser, idp.answer(asked))
    come_back(on, browser, idp.answer(asked, audience="https://another.app"))
    out = "".join(capfd.readouterr()) + json.dumps(on.admin.get("/api/v1/audit").json())
    assert "P-1001" not in out and "saml:Assertion" not in out and asked["id"] not in out
