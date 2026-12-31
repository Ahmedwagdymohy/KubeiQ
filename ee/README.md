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

## Selling

Making the signing key, issuing a license key in under a minute, renewals, and what a customer
sees when a license ends: [docs/selling.md](../docs/selling.md). What each plan includes:
[docs/plans.md](../docs/plans.md).

No license key works yet, because `TRUSTED_KEYS` in `src/kubeiq_ee/licensing/keys.py` is empty.
The vendor makes the production key pair himself, offline; it is never generated into or stored in
this repository.

```bash
ee/tools/issue-license.sh pro "Acme GmbH" | pbcopy     # 12 months, the plan's limits and features
```

## License: What Is Still Open

[`ee/LICENSE`](LICENSE) is a **draft** that says what is intended. A lawyer must finish it before a
license is sold. The choices it leaves open:

| In the draft | The choice | What it changes |
|--------------|------------|-----------------|
| `[LICENSOR]` | The seller's legal name: the founder in person, or a company | Who customers contract with, and who can enforce the license |
| Section 2 | Whether running the published image, which contains `ee/`, without a key needs any wording beyond this | The image ships to every Free user (ADR 0020), so this must be clearly allowed |
| Choice A | Whether paid features may be used unpaid for development and testing | Friendlier to evaluators; harder to tell from unpaid production use. With offline keys there is no trial key yet, so today a trial means issuing a short key |
| Choice B | Whether customers may change the code in `ee/` for their own use | Some buyers ask for it; it makes support harder |
| Choice C | Contributions to `ee/`: a contributor agreement, or no outside contributions | Without one, a contributor keeps rights in commercial code |
| Section 6c | Whether a customer may host KubeiQ for its own customers (agencies, managed service providers) | A second price list, or a flat no |
| Section 8 | The days to fix a breach | |
| Sections 9, 10 | Warranty and the liability cap, and whether a paid plan promises anything about support or uptime | "Support by email" is in the Pro plan; nothing says how fast |
| Section 11 | Governing law and courts | Usually where the seller is |
| Not in the draft | A separate order form or master agreement for Enterprise; a data processing agreement; export rules | Enterprise buyers send their own paper |
| Not in the draft | Whether the Apache-2.0 core needs a trademark policy for the name KubeiQ | Forks can use the code; the name is the only thing that separates them |

