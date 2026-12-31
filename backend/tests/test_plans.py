"""The plan list (auth/plans.py) and everything that must agree with it."""

from pathlib import Path

from fastapi.testclient import TestClient

from kubeiq.auth import plan, plans, roles

DOC = Path(__file__).resolve().parents[2] / "docs" / "plans.md"


def test_the_free_plan_in_the_list_is_the_one_enforced() -> None:
    assert plans.get("free").limits == plan.FREE_LIMITS
    assert plans.flags("free") == frozenset()


def test_a_larger_plan_has_everything_a_smaller_one_has() -> None:
    assert plans.flags("pro") == {"custom-roles", "sso"}
    assert plans.flags("pro") < plans.flags("enterprise")
    for smaller, larger in zip(plans.PLANS, plans.PLANS[1:], strict=False):
        for what in ("users", "projects", "clusters"):
            small, large = getattr(smaller.limits, what), getattr(larger.limits, what)
            assert large is None or (small is not None and large >= small)


def test_features_are_named_once_and_free_ones_are_never_checked() -> None:
    ids = [f.id for f in plans.FEATURES]
    assert len(ids) == len(set(ids))
    assert not [f.id for f in plans.FEATURES if f.plan == "free" and f.flag]
    assert roles.FEATURE in plans.flags("pro")


def test_a_refusal_names_the_plan() -> None:
    assert plans.needs("custom-roles", "Custom roles", "are") == (
        "Custom roles are part of the Pro plan"
    )
    assert plans.needs("audit-export", "Exporting activity") == (
        "Exporting activity is part of the Enterprise plan"
    )
    assert plans.needs("unknown", "This") == "This is part of a paid plan"


def test_the_app_reads_the_same_list(client: TestClient) -> None:
    matrix = client.get("/api/v1/plans").json()
    assert [p["name"] for p in matrix["plans"]] == ["Free", "Pro", "Enterprise"]
    free, pro, _ = matrix["plans"]
    assert free["limits"] == {"users": None, "projects": 1, "clusters": 5}
    assert pro["price"] == "$30 a month"
    assert "custom-roles" in [f["flag"] for f in pro["features"]]
    assert matrix["pricing_url"] == plan.PRICING_URL
    assert TestClient(client.app).get("/api/v1/plans").status_code == 401


def test_the_document_has_the_same_tables() -> None:
    """After changing auth/plans.py: python -m kubeiq.auth.plans --write ../docs/plans.md"""
    text = DOC.read_text()
    assert plans.written(text) == text
    assert plans.markdown() in text
