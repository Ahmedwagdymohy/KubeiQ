"""Every embedded engine is pinned by digest and names its signer (ADR 0072)."""

from pathlib import Path

import pytest

from kubeiq.products.security import nodes, pins, tools
from kubeiq.products.security.tools import Asset

PLATFORMS = {"linux-amd64", "linux-arm64", "darwin-amd64", "darwin-arm64"}
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", sorted(tools.REGISTRY))
def test_every_program_is_pinned_for_every_platform(name: str) -> None:
    tool = tools.REGISTRY[name]  # type: ignore[index]
    assert set(tool.assets) == PLATFORMS
    assert pins.structure(tool) == []
    assert len({a.sha256 for a in tool.assets.values()}) == len(PLATFORMS)
    assert tool.version in tool.signed.identity.replace("\\", "") or "@" in tool.signed.identity


def test_a_weak_pin_is_refused() -> None:
    good = tools.REGISTRY["cosign"]
    from dataclasses import replace

    early = replace(good, pinned=good.released)
    assert any("14 days" in w for w in pins.structure(early))
    loose = replace(good, signed=replace(good.signed, identity="github.com/sigstore"))
    assert any("pattern" in w for w in pins.structure(loose))
    moved = replace(
        good, assets={"linux-amd64": Asset("https://example.com/v3.1.7/cosign", "0" * 64)}
    )
    assert any("github.com" in w for w in pins.structure(moved))
    unsigned = replace(good, signed=replace(good.signed, bundle=None))
    assert any("exactly one" in w for w in pins.structure(unsigned))


def test_the_install_refuses_other_bytes() -> None:
    import hashlib

    data = b"#!/bin/sh\necho cosign\n"
    assert tools.extract("cosign", data, hashlib.sha256(data).hexdigest()) == data
    with pytest.raises(tools.ToolError, match="checksum"):
        tools.extract("cosign", data + b" ", hashlib.sha256(data).hexdigest())


def test_a_signed_list_of_checksums_must_hold_the_pin() -> None:
    asset = Asset("https://github.com/x/y/releases/download/v1/tool_linux_amd64.tar.gz", "ab" * 32)
    assert pins.listed(f"{'ab' * 32}  tool_linux_amd64.tar.gz\n", asset)
    assert not pins.listed(f"{'cd' * 32}  tool_linux_amd64.tar.gz\n", asset)
    assert not pins.listed(f"{'ab' * 32}  other.tar.gz\n", asset)


def test_cosign_is_told_who_must_have_signed() -> None:
    tool = tools.REGISTRY["trivy"]
    command = pins.cosign_arguments(tool, Path("/f"), {"bundle": Path("/b")})
    assert command[:3] == ["verify-blob", "--bundle", "/b"]
    assert tool.signed.identity in command and tools.GITHUB_ACTIONS in command
    assert "aquasecurity/trivy" in tool.signed.identity and "v0\\.75\\.0$" in tool.signed.identity


def test_no_manifest_names_an_image_by_tag() -> None:
    """Images KubeiQ's own manifests name for someone else's engine carry a digest, or a
    placeholder KubeiQ fills with one."""
    assert not nodes.valid_image("aquasec/kube-bench:latest")
    assert nodes.valid_image("docker.io/aquasec/kube-bench@sha256:" + "a" * 64)
    text = (ROOT / "deploy" / "kube-bench.yaml").read_text()
    images = [line.split("image:", 1)[1].strip() for line in text.splitlines() if "image:" in line]
    assert images == ["KUBE_BENCH_IMAGE"]
