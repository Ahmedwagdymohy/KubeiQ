"""Which plan has what: the one list (ADR 0080).

Everything that says what Free, Pro or Enterprise includes reads this file: the checks in the
backend (through the license's plan), the messages that name the plan a feature belongs to,
Settings, License, the vendor's license tool and ``docs/plans.md``. Change a plan here and
nowhere else, then run ``python -m kubeiq.auth.plans --write ../docs/plans.md``.

This is a description, not a gate. Core gates nothing: a paid feature lives in ``ee/`` and asks
``plan.has_feature(flag)``; a free one has no flag and no check.
"""

import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from kubeiq.auth.plan import FREE_LIMITS, PRICING_URL, Limits

PlanId = Literal["free", "pro", "enterprise"]
ORDER: tuple[PlanId, ...] = ("free", "pro", "enterprise")


class Plan(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: PlanId
    name: str
    price: str  # as people read it
    billing: str  # what the price is for
    limits: Limits  # what a license for this plan gives unless the deal says otherwise
    summary: str


class Feature(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    plan: PlanId  # the smallest plan that has it; every larger plan has it too
    area: str  # the heading it is listed under
    flag: str | None = None  # what ``plan.has_feature`` is asked; None: nothing checks it
    planned: bool = False  # on the roadmap, not in this version


PLANS: tuple[Plan, ...] = (
    Plan(
        id="free",
        name="Free",
        price="$0",
        billing="Open source, Apache-2.0. Self-hosted",
        limits=FREE_LIMITS,
        summary="Every product, for a team with one project",
    ),
    Plan(
        id="pro",
        name="Pro",
        price="$30 a month",
        billing="One price per install. Not per user, not per node",
        limits=Limits(users=None, projects=None, clusters=25),
        summary="For teams that separate people by project and by role",
    ),
    Plan(
        id="enterprise",
        name="Enterprise",
        price="Contact sales",
        billing="By invoice, with a contract",
        limits=Limits(users=None, projects=None, clusters=None),
        summary="For companies that must keep and prove a record of who did what",
    ),
)

PRODUCTS = "Products"
AI = "AI"
SIGN_IN = "Sign-in and access"
RECORD = "Activity record"
SUPPORT = "Support"

FEATURES: tuple[Feature, ...] = (
    # Free: everything that makes KubeiQ useful. None of these has a flag.
    Feature(id="doctor", name="Cluster Doctor: root cause and fix", plan="free", area=PRODUCTS),
    Feature(id="map", name="Cluster Map", plan="free", area=PRODUCTS),
    Feature(id="manager", name="Cluster Manager, with opt-in changes", plan="free", area=PRODUCTS),
    Feature(id="security", name="Cluster Security and compliance", plan="free", area=PRODUCTS),
    Feature(id="watch", name="Watch, alerts and scheduled scans", plan="free", area=PRODUCTS),
    Feature(id="reports", name="Incident reports and Team Memory", plan="free", area=PRODUCTS),
    Feature(id="agent", name="KubeiQ Agent for private clusters", plan="free", area=PRODUCTS),
    Feature(
        id="byo-ai", name="Any AI model with your own key, never metered", plan="free", area=AI
    ),
    Feature(id="no-ai", name="Rule-based diagnosis without any AI model", plan="free", area=AI),
    Feature(id="mcp", name="MCP server and API tokens", plan="free", area=AI),
    Feature(id="google", name="Sign in with Google", plan="free", area=SIGN_IN),
    Feature(
        id="oidc", name="One OpenID Connect provider, by invitation", plan="free", area=SIGN_IN
    ),
    Feature(id="two-factor", name="Two-factor sign-in", plan="free", area=SIGN_IN),
    Feature(id="project-roles", name="Viewer and editor roles", plan="free", area=SIGN_IN),
    Feature(id="activity", name="Activity log with search", plan="free", area=RECORD),
    Feature(id="community", name="Community help on GitHub", plan="free", area=SUPPORT),
    # Pro: organisation.
    Feature(id="custom-roles", name="Custom roles", plan="pro", area=SIGN_IN, flag="custom-roles"),
    Feature(id="saml-ldap", name="SAML and LDAP sign-in", plan="pro", area=SIGN_IN, flag="sso"),
    Feature(
        id="group-roles",
        name="Groups at your identity provider decide roles",
        plan="pro",
        area=SIGN_IN,
        flag="sso",
    ),
    Feature(id="email-support", name="Support by email", plan="pro", area=SUPPORT),
    # Enterprise: proof and scale.
    Feature(
        id="audit-export",
        name="Activity export (CSV, JSON Lines)",
        plan="enterprise",
        area=RECORD,
        flag="audit-export",
    ),
    Feature(
        id="audit-retention",
        name="Activity retention rules",
        plan="enterprise",
        area=RECORD,
        flag="audit-retention",
    ),
    Feature(
        id="audit-stream",
        name="Live activity stream to your own collector",
        plan="enterprise",
        area=RECORD,
        flag="audit-stream",
    ),
    Feature(
        id="evidence-packs",
        name="Compliance evidence packs for NIS2, DORA and the CRA",
        plan="enterprise",
        area=RECORD,
        flag="evidence-packs",
    ),
    Feature(
        id="agent-audit",
        name="Record of every AI tool call, with who made it",
        plan="enterprise",
        area=RECORD,
        flag="agent-audit",
    ),
    Feature(
        id="team-ai-keys",
        name="AI keys per team",
        plan="enterprise",
        area=AI,
        flag="team-ai-keys",
        planned=True,
    ),
    Feature(
        id="contract",
        name="Contract, invoice and security questionnaire",
        plan="enterprise",
        area=SUPPORT,
    ),
)

_BY_ID = {p.id: p for p in PLANS}


def get(plan_id: PlanId) -> Plan:
    return _BY_ID[plan_id]


def includes(plan_id: PlanId, feature: Feature) -> bool:
    return ORDER.index(feature.plan) <= ORDER.index(plan_id)


def flags(plan_id: PlanId) -> frozenset[str]:
    """What a license for this plan turns on."""
    return frozenset(f.flag for f in FEATURES if f.flag and includes(plan_id, f))


def plan_of(flag: str) -> Plan | None:
    """The smallest plan that has this paid feature."""
    found = [f.plan for f in FEATURES if f.flag == flag]
    return get(min(found, key=ORDER.index)) if found else None


def needs(flag: str, what: str, verb: str = "is") -> str:
    """Says where a paid feature is: "Custom roles are part of the Pro plan"."""
    found = plan_of(flag)
    return f"{what} {verb} part of {f'the {found.name}' if found else 'a paid'} plan"


class PlanView(Plan):
    features: list[Feature]  # what this plan adds to the one before it


class Matrix(BaseModel):
    plans: list[PlanView]
    pricing_url: str = PRICING_URL


def matrix() -> Matrix:
    return Matrix(
        plans=[
            PlanView(**p.model_dump(), features=[f for f in FEATURES if f.plan == p.id])
            for p in PLANS
        ]
    )


# ---------- docs/plans.md ----------

START = "<!-- plans:start (written by `python -m kubeiq.auth.plans`; edit auth/plans.py) -->"
END = "<!-- plans:end -->"


def _most(value: int | None) -> str:
    return "No limit" if value is None else str(value)


def markdown() -> str:
    """The tables of ``docs/plans.md``."""
    names = " | ".join(p.name for p in PLANS)
    lines = [
        f"| | {names} |",
        f"|---|{'---|' * len(PLANS)}",
        f"| Price | {' | '.join(p.price for p in PLANS)} |",
        f"| Billing | {' | '.join(p.billing for p in PLANS)} |",
        f"| Users | {' | '.join(_most(p.limits.users) for p in PLANS)} |",
        f"| Projects | {' | '.join(_most(p.limits.projects) for p in PLANS)} |",
        f"| Clusters | {' | '.join(_most(p.limits.clusters) for p in PLANS)} |",
    ]
    for area in dict.fromkeys(f.area for f in FEATURES):
        lines += ["", f"### {area}", "", f"| | {names} |", f"|---|{'---|' * len(PLANS)}"]
        for feature in (f for f in FEATURES if f.area == area):
            mark = "Planned" if feature.planned else "Yes"
            cells = " | ".join(mark if includes(p.id, feature) else "" for p in PLANS)
            lines.append(f"| {feature.name} | {cells} |")
    return "\n".join(lines)


def written(document: str) -> str:
    """``document`` with the tables between the two markers replaced."""
    before, _, rest = document.partition(START)
    _, _, after = rest.partition(END)
    return f"{before}{START}\n{markdown()}\n{END}{after}"


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--write":
        target = Path(sys.argv[2])
        target.write_text(written(target.read_text()))
    else:
        print(markdown())
