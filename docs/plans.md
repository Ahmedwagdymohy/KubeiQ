# Plans

What Free, Pro and Enterprise include. The tables below are written from one list in the code,
`backend/src/kubeiq/auth/plans.py`, which the backend, **Settings › License**, the license tool and
this page all read ([ADR 0080](adr/0080-plan-matrix.md)). To change a plan, change that file, then
run:

```bash
cd backend && uv run python -m kubeiq.auth.plans --write ../docs/plans.md
```

A test fails while this page and the list differ.

## The Plans

<!-- plans:start (written by `python -m kubeiq.auth.plans`; edit auth/plans.py) -->
| | Free | Pro | Enterprise |
|---|---|---|---|
| Price | $0 | $30 a month | Contact sales |
| Billing | Open source, Apache-2.0. Self-hosted | One price per install. Not per user, not per node | By invoice, with a contract |
| Users | No limit | No limit | No limit |
| Projects | 1 | No limit | No limit |
| Clusters | 5 | 25 | No limit |

### Products

| | Free | Pro | Enterprise |
|---|---|---|---|
| Cluster Doctor: root cause and fix | Yes | Yes | Yes |
| Cluster Map | Yes | Yes | Yes |
| Cluster Manager, with opt-in changes | Yes | Yes | Yes |
| Cluster Security and compliance | Yes | Yes | Yes |
| Watch, alerts and scheduled scans | Yes | Yes | Yes |
| Incident reports and Team Memory | Yes | Yes | Yes |
| KubeiQ Agent for private clusters | Yes | Yes | Yes |

### AI

| | Free | Pro | Enterprise |
|---|---|---|---|
| Any AI model with your own key, never metered | Yes | Yes | Yes |
| Rule-based diagnosis without any AI model | Yes | Yes | Yes |
| MCP server and API tokens | Yes | Yes | Yes |
| AI keys per team |  |  | Planned |

### Sign-in and access

| | Free | Pro | Enterprise |
|---|---|---|---|
| Sign in with Google | Yes | Yes | Yes |
| One OpenID Connect provider, by invitation | Yes | Yes | Yes |
| Two-factor sign-in | Yes | Yes | Yes |
| Viewer and editor roles | Yes | Yes | Yes |
| Custom roles |  | Yes | Yes |
| SAML and LDAP sign-in |  | Yes | Yes |
| Groups at your identity provider decide roles |  | Yes | Yes |

### Activity record

| | Free | Pro | Enterprise |
|---|---|---|---|
| Activity log with search | Yes | Yes | Yes |
| Activity export (CSV, JSON Lines) |  |  | Yes |
| Activity retention rules |  |  | Yes |
| Live activity stream to your own collector |  |  | Yes |
| Compliance evidence packs for NIS2, DORA and the CRA |  |  | Yes |
| Record of every AI tool call, with who made it |  |  | Yes |

### Support

| | Free | Pro | Enterprise |
|---|---|---|---|
| Community help on GitHub | Yes | Yes | Yes |
| Support by email |  | Yes | Yes |
| Contract, invoice and security questionnaire |  |  | Yes |
<!-- plans:end -->

"Planned" is on the roadmap and not in this version. It is listed so nobody buys a plan for
something that is not there yet.

## What the Words Mean

| Word | Meaning |
|------|---------|
| Install | One running KubeiQ with its own database. Pro is one price for one install, however many people use it |
| User | Someone who can sign in. No plan limits users ([ADR 0038](adr/0038-free-plan-limits.md)) |
| Project | A set of clusters and namespaces with its own members and roles |
| Cluster | A distinct cluster that is in at least one project. A cluster in two projects counts once |

## Rules That Hold for Every Plan

- **Paid plans add organisation and scale, never usefulness.** Finding the cause of a failure, the
  fix, the map, the manager, security scans, alerts and the assistant are free and stay free.
- **AI is never metered.** KubeiQ uses your own model and key, in every plan.
- **A limit stops adding and nothing else.** Nobody is signed out, removed or hidden, and no
  cluster stops working ([ADR 0020](adr/0020-license-keys.md)).
- **A license is checked on your server.** KubeiQ never contacts anyone about it, so it works on
  networks with no way out.
- **When a license ends, everything stays on for 14 days.** After that the Free limits apply to
  adding more, and paid features can no longer be changed. What exists keeps working. See
  [When a License Ends](user/users-and-projects.md#when-a-license-ends).
- **A license never gives less than Free**, and a feature that moves into a smaller plan reaches
  every license of that plan without a new key.

## A Deal That Differs

A license key carries its own limits, and can carry features beyond its plan. The numbers above
are what the license tool fills in unless told otherwise ([Selling KubeiQ](selling.md)).
