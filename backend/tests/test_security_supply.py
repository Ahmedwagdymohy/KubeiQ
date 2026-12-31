"""Supply chain: running images, signatures, SBOMs and VEX (ADR 0073)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.db.models import SupplySigner
from kubeiq.products.security import announce, groups, runner, supply, tools
from kubeiq.products.security.models import ScanResult, Target, Vulnerability
from tests.fake_api import FakeApi
from tests.test_security import CLUSTER, KUBECONFIG, _store, _viewer

DIGEST = "sha256:" + "a" * 64
KEY = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQY=\n-----END PUBLIC KEY-----"


def pod(namespace: str, name: str, image: str, digest: str | None = DIGEST) -> dict[str, Any]:
    return {
        "metadata": {"namespace": namespace, "name": name},
        "spec": {"containers": [{"name": "app", "image": image}]},
        "status": {
            "containerStatuses": [
                {"name": "app", "imageID": f"docker-pullable://{image.split(':')[0]}@{digest}"}
            ]
            if digest
            else []
        },
    }


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(supply, "get_json", api.get_json)
    api.serve(
        "/api/v1/pods",
        [
            pod("shop", "web-1", "ghcr.io/acme/web:1.4"),
            pod("shop", "web-2", "ghcr.io/acme/web:1.4"),
            pod("payments", "pay-1", f"registry.example.com/pay@{DIGEST}"),
            pod("kube-system", "dns", "nginx:1.27", None),
        ],
    )
    return api


def signer(**values: Any) -> SupplySigner:
    base: dict[str, Any] = {"id": "s1", "name": "Acme", "images": "ghcr.io/acme/"}
    return SupplySigner(**{**base, "public_key": KEY, "transparency_log": True, **values})


def test_repository_names() -> None:
    assert supply.repository("nginx:1.27") == "docker.io/library/nginx"
    assert supply.repository("bitnami/redis") == "docker.io/bitnami/redis"
    assert supply.repository(f"ghcr.io/acme/web@{DIGEST}") == "ghcr.io/acme/web"
    assert supply.repository("localhost:5000/web:dev") == "localhost:5000/web"


def test_running_images_carry_the_digest_that_was_pulled(cluster: FakeApi) -> None:
    images = {i.image: i for i in supply.running(cluster)}  # type: ignore[arg-type]
    web = images["ghcr.io/acme/web:1.4"]
    assert (web.pods, web.digest, web.pinned) == (2, DIGEST, False)
    assert web.reference == f"ghcr.io/acme/web@{DIGEST}"
    assert images[f"registry.example.com/pay@{DIGEST}"].pinned
    assert images["nginx:1.27"].reference == "nginx:1.27"  # no digest yet: by its tag
    only = supply.running(cluster, {"shop"})  # type: ignore[arg-type]
    assert [i.image for i in only] == ["ghcr.io/acme/web:1.4"]


def test_a_signer_covers_its_repositories_only() -> None:
    acme = signer()
    assert supply.signers_for("ghcr.io/acme/web:1.4", [acme]) == [acme]
    assert supply.signers_for("ghcr.io/acme-evil/web:1.4", [acme]) == []
    one = signer(images="nginx")
    assert supply.signers_for("docker.io/library/nginx:1.27", [one]) == [one]
    assert supply.signers_for("docker.io/library/nginx-unprivileged", [one]) == []


def test_signers_are_checked() -> None:
    ok = supply.SignerIn(name="Acme", images="ghcr.io/acme/", public_key=KEY).checked()
    assert ok.public_key == KEY + "\n"
    with pytest.raises(supply.SupplyError, match="not both"):
        supply.SignerIn(name="a", images="b", public_key=KEY, identity="x").checked()
    with pytest.raises(supply.SupplyError, match="issuer"):
        supply.SignerIn(name="a", images="b", identity="me@example.com").checked()
    with pytest.raises(supply.SupplyError, match="public key"):
        private = "-----BEGIN PRIVATE KEY-----\nxx\n-----END PRIVATE KEY-----"
        supply.SignerIn(name="a", images="b", public_key=private).checked()
    with pytest.raises(ValueError, match="dash"):
        supply.SignerIn(name="a", images="b", identity="--key=/etc/passwd", issuer="https://x")


def test_verify_command_cannot_be_given_options_by_an_image() -> None:
    command = supply.verify_command(Path("/c"), signer(), "ghcr.io/acme/web@x", Path("/k.pub"))
    assert command[-2:] == ["--", "ghcr.io/acme/web@x"]
    assert command[:5] == ["/c", "verify", "--output", "json", "--key"]
    keyless = signer(public_key=None, identity="ci@acme.dev", issuer="https://accounts.google.com")
    command = supply.verify_command(Path("/c"), keyless, "x", Path("/k"))
    assert "--certificate-identity" in command and "--key" not in command
    assert "--insecure-ignore-tlog=true" not in command


def test_a_signed_tag_does_not_make_another_digest_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An image loaded onto a node (kind) or a moved tag: the registry's signature is for other
    bytes than the ones that run. Seen on a real cluster with the Kubernetes release images."""
    seen: list[str] = []

    async def process(command: list[str], env: dict[str, str], seconds: float) -> tuple[int, str]:
        seen.append(command[-1])
        return (1, "Error: no signatures found") if "@" in command[-1] else (0, "")

    monkeypatch.setattr(runner, "run_process", process)
    monkeypatch.setattr(tools, "resolve", lambda name: tmp_path / name)
    images = [
        supply.RunningImage(image="ghcr.io/acme/web:1.4", digest=DIGEST),
        supply.RunningImage(image=f"ghcr.io/acme/web@{DIGEST}", digest=DIGEST),
    ]
    first, second = asyncio.run(supply.verify(images, [signer()]))
    assert (first.state, first.signer) == ("other_digest", "Acme")
    assert "different digest" in (first.detail or "")
    assert second.state == "unsigned"  # named by digest: there is no tag to ask about
    assert seen.count("ghcr.io/acme/web:1.4") == 1


def test_verify_reads_cosigns_answers(
    cluster: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {
        "ghcr.io/acme/web": (0, ""),
        "ghcr.io/acme/old": (1, "Error: no signatures found"),
        "ghcr.io/acme/other": (1, "Error: no matching signatures: invalid signature"),
        "ghcr.io/acme/gone": (1, "GET https://ghcr.io/v2/: UNAUTHORIZED"),
    }
    seen: list[list[str]] = []

    async def process(command: list[str], env: dict[str, str], seconds: float) -> tuple[int, str]:
        seen.append(command)
        assert set(env) >= {"HOME", "PATH"} and "KUBECONFIG" not in env
        assert command[-2] == "--"  # whatever an image is called, it is never an option
        name = command[-1].split("@")[0].split(":")[0]
        return answers.get(name, (1, "Error: no signatures found"))

    monkeypatch.setattr(runner, "run_process", process)
    monkeypatch.setattr(tools, "resolve", lambda name: tmp_path / name)
    images = [
        supply.RunningImage(image="ghcr.io/acme/web:1.4", digest=DIGEST),
        supply.RunningImage(image="ghcr.io/acme/old:1"),
        supply.RunningImage(image="ghcr.io/acme/other:1"),
        supply.RunningImage(image="ghcr.io/acme/gone:1"),
        supply.RunningImage(image="nginx:1.27"),
        supply.RunningImage(image="ghcr.io/acme/--help"),
    ]
    checks = asyncio.run(supply.verify(images, [signer()]))
    assert [c.state for c in checks] == [
        "verified",
        "unsigned",
        "untrusted",
        "unreadable",
        "no_signer",
        "unsigned",
    ]
    assert checks[0].signer == "Acme"
    assert seen[0][-1] == f"ghcr.io/acme/web@{DIGEST}"  # the bytes that run, not the tag
    assert len(seen) == 5  # nothing was run for the image nobody signs for
    with pytest.raises(supply.SupplyError, match="signer"):
        asyncio.run(supply.verify(images, []))


def test_sbom_command() -> None:
    command = supply.sbom_command(Path("/t"), "nginx:1.27", "cyclonedx", Path("/o"))
    assert command[:4] == ["/t", "image", "--format", "cyclonedx"]
    assert command[-2:] == ["--", "nginx:1.27"]
    assert "remote" in command
    with pytest.raises(supply.SupplyError):
        asyncio.run(supply.sbom("--config=/etc/passwd", "cyclonedx"))


VEX = {
    "@context": "https://openvex.dev/ns/v0.2.0",
    "@id": "https://acme.dev/vex/2026-1",
    "author": "Acme Security",
    "statements": [
        {
            "vulnerability": {"name": "CVE-2026-0001"},
            "products": [{"@id": "pkg:oci/nginx?repository_url=index.docker.io/library/nginx"}],
            "status": "not_affected",
            "justification": "vulnerable_code_not_in_execute_path",
        },
        {
            "vulnerability": {"name": "CVE-2026-0002"},
            "products": [{"@id": "pkg:oci/other"}],
            "status": "not_affected",
        },
        {"vulnerability": {"name": "CVE-2026-0003"}, "status": "wrong"},
    ],
}


def test_vex_documents_are_parsed_and_refused() -> None:
    name, author, statements = supply.parse_vex(json.dumps(VEX).encode())
    assert (name, author, len(statements)) == ("https://acme.dev/vex/2026-1", "Acme Security", 2)
    for bad in (b"{", b"[]", b'{"@context": "https://example.com"}', b'{"@context": "openvex"}'):
        with pytest.raises(supply.SupplyError):
            supply.parse_vex(bad)


def test_a_statement_covers_its_product_only() -> None:
    # A last name alone does not say whose nginx: only the image with that very digest.
    assert not supply.covers("pkg:oci/nginx", "nginx:1.27")
    assert not supply.covers("pkg:oci/nginx", "evil.example/x/nginx:1")
    assert not supply.covers(f"pkg:oci/nginx@{DIGEST}", "evil.example/x/nginx:1")
    assert supply.covers(f"pkg:oci/nginx@{DIGEST}", f"ghcr.io/acme/nginx@{DIGEST}")
    assert supply.covers(
        f"pkg:oci/nginx@{DIGEST.replace(':', '%3A')}", f"ghcr.io/acme/nginx:1@{DIGEST}"
    )
    assert supply.covers("pkg:oci/nginx?repository_url=index.docker.io/library/nginx", "nginx")
    assert not supply.covers("pkg:oci/nginx?repository_url=ghcr.io/acme/nginx", "nginx:1.27")
    assert not supply.covers(f"pkg:oci/nginx@{DIGEST}", "nginx@sha256:" + "b" * 64)
    assert supply.covers("ghcr.io/acme/web", "ghcr.io/acme/web:1.4")
    assert not supply.covers("pkg:golang/stdlib@1.22", "nginx")
    assert not supply.covers("", "anything")  # no product is no image, never every image


def test_supply_chain_over_the_api(client: TestClient, cluster: FakeApi) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    params = {"cluster_id": CLUSTER}
    out = client.get("/api/v1/security/supply", params=params).json()
    assert out["images"][0]["image"] == "ghcr.io/acme/web:1.4"
    assert (out["signers"], out["can_verify"], out["cosign"]) == (0, True, "3.1.7")

    # Without a signer nothing is verified, and nothing is called signed.
    assert client.post("/api/v1/security/supply/verify", params=params).status_code == 422
    added = client.post(
        "/api/v1/security/supply/signers",
        json={"name": "Acme", "images": "ghcr.io/acme/", "public_key": KEY},
    )
    assert added.status_code == 201
    assert client.get("/api/v1/security/supply/signers").json()[0]["name"] == "Acme"

    # A VEX document moves what it settles to the end of the list, and marks it.
    _store(CLUSTER)
    before = client.get("/api/v1/security/vulnerabilities", params=params).json()
    target = before[0]
    document = {
        **VEX,
        "statements": [
            {
                "vulnerability": {"name": target["id"]},
                "products": [{"@id": target["image"]}],
                "status": "not_affected",
                "impact_statement": "The module is not built in",
            }
        ],
    }
    uploaded = client.post("/api/v1/security/supply/vex", content=json.dumps(document))
    assert uploaded.status_code == 201, uploaded.text
    after = client.get("/api/v1/security/vulnerabilities", params=params).json()
    assert len(after) == len(before)
    assert after[-1]["id"] == target["id"]
    assert (after[-1]["vex"], after[-1]["vex_note"]) == (
        "not_affected",
        "The module is not built in",
    )
    listed = client.get("/api/v1/security/supply/vex").json()
    assert (listed[0]["statements"], listed[0]["settled"]) == (1, 1)
    assert client.delete(f"/api/v1/security/supply/vex/{listed[0]['document']}").status_code == 204
    again = client.get("/api/v1/security/vulnerabilities", params=params).json()
    assert all(v["vex"] is None for v in again)
    assert client.post("/api/v1/security/supply/vex", content=b"{}").status_code == 422

    actions = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert {"security.signer.add", "security.vex.add", "security.vex.remove"} <= set(actions)


def test_viewers_see_their_namespaces_and_change_nothing(
    client: TestClient, cluster: FakeApi
) -> None:
    viewer = _viewer(client, ["shop"])
    params = {"cluster_id": CLUSTER}
    out = viewer.get("/api/v1/security/supply", params=params).json()
    assert [i["image"] for i in out["images"]] == ["ghcr.io/acme/web:1.4"]
    assert out["can_verify"] is False
    assert viewer.post("/api/v1/security/supply/verify", params=params).status_code == 403
    body = {"name": "Mine", "images": "ghcr.io/", "public_key": KEY}
    assert viewer.post("/api/v1/security/supply/signers", json=body).status_code == 403
    assert viewer.post("/api/v1/security/supply/vex", content=json.dumps(VEX)).status_code == 403
    # An SBOM only of an image their namespaces run: never a fetch of the caller's choosing.
    other = {**params, "image": "registry.example.com/private:1"}
    url = "/api/v1/security/supply/sbom"
    theirs = {"image": "registry.example.com/private:1"}
    assert viewer.post(url, params=params, json=theirs).status_code == 404
    assert viewer.get(url, params=other).status_code == 405  # asked for, never linked to


def test_an_sbom_is_one_at_a_time_and_not_for_tokens(
    client: TestClient, cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kubeiq.products.security import supply_api
    from tests.test_api_tokens import new_token, with_token

    made: list[str] = []
    busy: set[str] = set()

    async def sbom(reference: str, form: str, logins: Any = ()) -> bytes:
        made.append(reference)
        busy.update(supply_api._sbom_users)  # who is marked while theirs is being made
        return b"{}"

    monkeypatch.setattr(supply, "sbom", sbom)
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    url, params = "/api/v1/security/supply/sbom", {"cluster_id": CLUSTER}
    body = {"image": "ghcr.io/acme/web:1.4", "format": "spdx-json"}
    done = client.post(url, params=params, json=body)
    assert done.status_code == 200 and "web.spdx.json" in done.headers["content-disposition"]
    assert len(made) == 1 and not supply_api._sbom_users

    assert len(busy) == 1
    supply_api._sbom_users.update(busy)
    try:
        assert client.post(url, params=params, json=body).status_code == 429
    finally:
        supply_api._sbom_users.clear()
    program = with_token(client, new_token(client)["token"])
    assert program.post(url, params=params, json=body).status_code == 403
    assert len(made) == 1


def test_signer_scopes_do_what_they_say() -> None:
    """From the review: ``*`` matched only docker.io/library, a bare registry matched nothing."""
    images = ("nginx:1", "ghcr.io/acme-evil/x:1", "ghcr.io/acme/x:1", "docker.io/evil/x")
    expect = {
        "*": list(images),
        "ghcr.io/acme": ["ghcr.io/acme/x:1"],
        "ghcr.io/acme/": ["ghcr.io/acme/x:1"],
        "ghcr.io/acme/*": ["ghcr.io/acme/x:1"],
        "ghcr.io/acme/x": ["ghcr.io/acme/x:1"],
        "ghcr.io": ["ghcr.io/acme-evil/x:1", "ghcr.io/acme/x:1"],
        "docker.io": ["nginx:1", "docker.io/evil/x"],
        "nginx": ["nginx:1"],
        "/": [],
        "": [],
    }
    for scope, wanted in expect.items():
        assert [i for i in images if supply.in_scope(scope, i)] == wanted, scope


def test_a_vex_product_kubeiq_cannot_match_never_means_every_image() -> None:
    """M5, from the reviewer's probe: a product with only a CPE was stored as "" and covered
    every image in every cluster."""

    def document(*statements: Any) -> bytes:
        return json.dumps(
            {"@context": "https://openvex.dev/ns/v0.2.0", "statements": statements}
        ).encode()

    cpe = {"identifiers": {"cpe23": "cpe:2.3:a:acme:tool:1.0"}}
    base = {"vulnerability": {"name": "CVE-2026-0001"}, "status": "not_affected"}
    with pytest.raises(supply.SupplyError, match="no statement KubeiQ can use"):
        supply.parse_vex(document({**base, "products": [cpe]}))
    with pytest.raises(supply.SupplyError, match="names no product"):
        supply.parse_vex(document(base))
    _, _, kept = supply.parse_vex(document({**base, "products": [cpe, "ghcr.io/acme/web:1.4"]}))
    assert [s.product for s in kept] == ["ghcr.io/acme/web:1.4"]
    assert not supply.covers("", "ghcr.io/other/app:1")  # an old row can never mean "all"

    # Malformed input is a refusal with a sentence, never a crash.
    for bad in (
        {"vulnerability": ["CVE-1"], "status": "fixed", "products": ["nginx"]},
        {"vulnerability": "CVE-1", "status": "fixed", "products": 5},
        {"vulnerability": {"name": 7}, "status": "fixed", "products": ["nginx"]},
        "a statement",
    ):
        with pytest.raises(supply.SupplyError, match="not a valid OpenVEX"):
            supply.parse_vex(document(bad))
    deep = b'{"@context":"openvex","statements":' + b"[" * 100000 + b"]" * 100000 + b"}"
    with pytest.raises(supply.SupplyError, match="nested too deeply"):
        supply.parse_vex(deep)


def test_vex_marks_without_removing() -> None:
    rows = [
        Vulnerability(
            image="nginx:1.27", id="CVE-2026-0001", package="a", installed="1", severity="critical"
        ),
        Vulnerability(
            image="nginx:1.27", id="CVE-2026-0009", package="b", installed="1", severity="low"
        ),
    ]
    _, _, parsed = supply.parse_vex(json.dumps(VEX).encode())
    from kubeiq.db.models import VexStatement

    known = [
        VexStatement(document="d", document_name="n", author="a", uploaded_by="u", **s.model_dump())
        for s in parsed
    ]
    marked = supply.apply_vex(rows, known)
    assert [v.id for v in marked] == ["CVE-2026-0009", "CVE-2026-0001"]
    assert marked[1].vex == "not_affected"
    assert marked[1].vex_note == "vulnerable_code_not_in_execute_path"


@pytest.mark.parametrize("hosted", [True, False])
async def test_in_kubeiq_cloud_the_programs_go_out_through_the_gate(
    monkeypatch: pytest.MonkeyPatch, hosted: bool
) -> None:
    """An image is named by whoever runs a pod, and may name an address of the hosting network."""
    seen: list[dict[str, str]] = []

    async def program(command: list[str], env: dict[str, str], seconds: float) -> tuple[int, str]:
        seen.append(env)
        return 1, "no signatures found"

    settings = supply.get_settings().model_copy(update={"hosted": hosted})
    monkeypatch.setattr(supply, "get_settings", lambda: settings)
    monkeypatch.setattr(supply.runner, "run_process", program)
    monkeypatch.setattr(supply.tools, "resolve", lambda name: Path("/bin/false"))
    image = supply.RunningImage(image="10.0.0.5:5000/internal/x:1", digest=DIGEST)
    await supply.verify([image], [signer(images="10.0.0.5:5000/internal/")])
    checked = len(seen)
    with pytest.raises(supply.SupplyError):
        await supply.sbom(image.reference, "cyclonedx")
    assert 0 < checked < len(seen)
    for env in seen:
        assert (
            "HTTPS_PROXY" in env and env["HTTP_PROXY"].startswith("http://127.0.0.1:")
        ) == hosted


async def test_what_the_maker_settled_is_not_a_fix_to_make() -> None:
    def cve(vex: str | None) -> Vulnerability:
        return Vulnerability(
            image="ghcr.io/acme/web:1.4",
            id="CVE-2026-1",
            package="openssl",
            installed="1",
            fixed="2",
            severity="critical",
            workloads=[Target(kind="Deployment", name="web", namespace="shop")],
            new=True,
            vex=vex,
        )

    for status in ("not_affected", "fixed"):
        assert groups.build([], [cve(status)]) == []
        result = ScanResult(vulnerabilities=[cve(status)])
        assert announce.message("s", "c", "prod", result) is None
    for open_ in (None, "affected", "under_investigation"):
        assert len(groups.build([], [cve(open_)])) == 1
        assert announce.message("s", "c", "prod", ScanResult(vulnerabilities=[cve(open_)]))


def test_a_registry_on_this_machine_is_known_by_any_of_its_names() -> None:
    """Programs use no proxy for those, so the gate of KubeiQ Cloud would not see them."""
    for name in (
        "localhost:5000/x",
        "a.localhost/x",
        "127.0.0.1:5000/x:1",
        "127.9.9.9/x",
        "0.0.0.0/x",
    ):
        assert supply.here(name), name
    for name in ("nginx:1.27", "10.0.0.5:5000/x", "ghcr.io/acme/web:1.4", "localhosted.dev/x"):
        assert not supply.here(name), name


async def test_kubeiq_cloud_does_not_ask_a_registry_on_its_own_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def program(*_: Any) -> tuple[int, str]:
        raise AssertionError("no program may start")

    settings = supply.get_settings().model_copy(update={"hosted": True})
    monkeypatch.setattr(supply, "get_settings", lambda: settings)
    monkeypatch.setattr(supply.runner, "run_process", program)
    monkeypatch.setattr(supply.tools, "resolve", lambda name: Path("/bin/false"))
    image = supply.RunningImage(image="localhost:5000/x:1", digest=DIGEST)
    (check,) = await supply.verify([image], [signer(images="*")])
    assert check.state == "unreadable"
    with pytest.raises(supply.SupplyError):
        await supply.sbom("localhost:5000/x:1", "cyclonedx")
