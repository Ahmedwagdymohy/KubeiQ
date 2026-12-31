import pytest

from kubeiq.core.config import Settings


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://localhost:3000", ["http://localhost:3000"]),
        ("http://a:3000, http://b:3002", ["http://a:3000", "http://b:3002"]),
        ('["http://localhost:3000"]', ["http://localhost:3000"]),
    ],
)
def test_cors_origins_accepts_plain_list_and_json(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: list[str]
) -> None:
    monkeypatch.setenv("KUBEIQ_CORS_ORIGINS", value)
    assert Settings(_env_file=None).cors_origins == expected


@pytest.mark.parametrize("name", ["kubeiq", "kubeiq-autofix", "KubeiQ "])
def test_the_admin_cannot_have_the_name_kubeiq_records_itself_under(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The activity log says "kubeiq" for what KubeiQ did by itself. Refused at startup, with a
    sentence that says which setting to change."""
    monkeypatch.setenv("KUBEIQ_ADMIN_USERNAME", name)
    with pytest.raises(ValueError, match="KUBEIQ_ADMIN_USERNAME cannot be"):
        Settings(_env_file=None)
    monkeypatch.setenv("KUBEIQ_ADMIN_USERNAME", "root")
    assert Settings(_env_file=None).admin_username == "root"
