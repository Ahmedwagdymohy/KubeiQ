# KubeiQ Enterprise (`ee/`)

Commercial features for KubeiQ Pro and Enterprise, licensed under [ee/LICENSE](LICENSE).

Core code must never import from this directory. Everything here registers through the core's
extension point ([ADR 0020](../docs/adr/0020-license-keys.md)), and the core works without it.

| Path | What it is |
|------|------------|
| `src/kubeiq_ee/__init__.py` | `register(extensions)`, called by the core at startup |
| `src/kubeiq_ee/licensing/` | License keys: format, trusted public keys, the plan they give, the API |
| `src/kubeiq_ee/sso/` | Company sign-in beyond the free core: SAML, LDAP, groups to roles for all kinds, connecting an account ([ADR 0031](../docs/adr/0031-company-sign-in.md), [ADR 0039](../docs/adr/0039-sign-in-tiers.md)). OpenID Connect itself is core: `backend/src/kubeiq/auth/oidc/` |
| `src/kubeiq_ee/roles.py` | Making, changing and deleting custom roles. What a role gives is decided in core ([ADR 0036](../docs/adr/0036-permissions-and-custom-roles.md)) |
| `src/kubeiq_ee/audit/` | Activity export, retention and the live stream ([ADR 0033](../docs/adr/0033-activity-outside-kubeiq.md)) |
| `tools/license_tool.py` | For the vendor: make the signing key pair, sign and read license keys |
| `tests/` | Run with the backend's environment |

Planned: per-team AI keys.

## Checks

```bash
make check-ee     # part of `make check`
```

`ee/` is not installed on its own. The backend loads `ee/src` when the folder is there. Packages only
`ee/` uses are the `ee` dependency group in `backend/pyproject.toml`: `signxml` with `lxml`
(Apache-2.0, BSD) for SAML and `ldap3` (LGPL-3.0, unchanged) for LDAP. The group is installed by
default; `uv sync --no-group ee` leaves it out, for a core without this folder. The tests use providers that run inside the test.

## Before the First License Is Sold

No license key works yet, because `TRUSTED_KEYS` is empty. Once, on a machine you trust:

1. Make the key pair. The file is protected with a passphrase, and must stay out of any repository.

   ```bash
   cd backend
   uv run python ../ee/tools/license_tool.py keygen --key-id 2027-a --out ~/kubeiq-license-2027-a.pem
   ```

2. Paste the line it prints into `TRUSTED_KEYS` in `src/kubeiq_ee/licensing/keys.py` and release.
   It is the public key, so it is safe to commit.
3. Store the private key file and its passphrase offline, in two places. Without them no new license
   can be signed; anyone who has them can sign licenses.

## Sign a License

```bash
cd backend
uv run python ../ee/tools/license_tool.py sign --key-id 2027-a \
  --private-key ~/kubeiq-license-2027-a.pem \
  --customer "Acme GmbH" --plan pro \
  --users 25 --projects 10 --clusters unlimited --days 365
```

The key is printed on standard output and its content on standard error. `show <key>` reads one
back. To renew, sign a new one; the customer adds it over the old one.
