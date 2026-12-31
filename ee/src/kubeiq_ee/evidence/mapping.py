"""Which evidence KubeiQ already holds speaks to which requirement of NIS2, DORA and the CRA.

A practitioner's mapping, not legal advice: it says where to look, not that a requirement is
met. Article numbers: Directive (EU) 2022/2555 (NIS2), Regulation (EU) 2022/2554 (DORA),
Regulation (EU) 2024/2847 (CRA). Change it only with the text of the article open.
"""

from typing import Literal

from pydantic import BaseModel

Framework = Literal["nis2", "dora", "cra"]
Source = Literal[
    "vulnerabilities",
    "hardening",
    "secrets",
    "activity",
    "access",
    "policies",
    "incidents",
    "supply-chain",
]

DISCLAIMER = (
    "This pack is a practitioner's mapping of technical evidence to regulatory requirements. "
    "It is not legal advice and not a statement of compliance. Whether a requirement is met is "
    "for your compliance function, your auditor and your regulator to decide. The evidence "
    "covers only the clusters connected to KubeiQ and only what KubeiQ observed."
)

FRAMEWORKS: dict[Framework, str] = {
    "nis2": "NIS2 Directive (EU) 2022/2555",
    "dora": "Digital Operational Resilience Act, Regulation (EU) 2022/2554",
    "cra": "Cyber Resilience Act, Regulation (EU) 2024/2847",
}


class Requirement(BaseModel):
    framework: Framework
    article: str
    title: str
    sources: list[Source]
    note: str = ""  # what KubeiQ's evidence does not cover


REQUIREMENTS: list[Requirement] = [
    # --- NIS2, Article 21(2): cybersecurity risk-management measures --------------------------
    Requirement(
        framework="nis2",
        article="Art. 21(2)(b)",
        title="Incident handling",
        sources=["incidents", "activity"],
        note="Shows that incidents were detected, investigated and recorded. Your incident "
        "response plan and roles are documents KubeiQ does not hold.",
    ),
    Requirement(
        framework="nis2",
        article="Art. 21(2)(d)",
        title="Supply chain security",
        sources=["supply-chain", "vulnerabilities"],
        note="Covers the container images you run. Contracts and assessments of suppliers are "
        "outside KubeiQ.",
    ),
    Requirement(
        framework="nis2",
        article="Art. 21(2)(e)",
        title="Security in acquisition, development and maintenance, including vulnerability "
        "handling and disclosure",
        sources=["vulnerabilities", "hardening", "supply-chain"],
    ),
    Requirement(
        framework="nis2",
        article="Art. 21(2)(f)",
        title="Policies and procedures to assess the effectiveness of risk-management measures",
        sources=["policies", "hardening"],
        note="Admission policies and scan trends show whether technical measures hold. "
        "The assessment procedure itself is yours to document.",
    ),
    Requirement(
        framework="nis2",
        article="Art. 21(2)(i)",
        title="Human resources security, access control policies and asset management",
        sources=["access", "secrets", "policies"],
        note="Covers access to KubeiQ and what KubeiQ sees of cluster access. Human resources "
        "security is outside KubeiQ.",
    ),
    Requirement(
        framework="nis2",
        article="Art. 21(2)(j)",
        title="Multi-factor authentication and secured communications",
        sources=["access", "secrets"],
        note="KubeiQ records how people sign in. Multi-factor authentication is enforced by "
        "your identity provider; confirm it there.",
    ),
    Requirement(
        framework="nis2",
        article="Art. 23",
        title="Reporting obligations: early warning within 24 hours, notification within "
        "72 hours, final report within one month",
        sources=["incidents"],
        note="Gives the facts and times of each incident for the reports. KubeiQ does not "
        "submit a report to a CSIRT or authority.",
    ),
    # --- DORA ----------------------------------------------------------------------------------
    Requirement(
        framework="dora",
        article="Art. 8",
        title="Identification of ICT assets, their configuration and the risks to them",
        sources=["vulnerabilities", "hardening"],
    ),
    Requirement(
        framework="dora",
        article="Art. 9",
        title="Protection and prevention",
        sources=["vulnerabilities", "hardening", "secrets", "policies", "access"],
    ),
    Requirement(
        framework="dora",
        article="Art. 10",
        title="Detection of anomalous activities",
        sources=["activity", "incidents"],
    ),
    Requirement(
        framework="dora",
        article="Art. 17",
        title="ICT-related incident management process",
        sources=["incidents", "activity"],
    ),
    Requirement(
        framework="dora",
        article="Art. 19",
        title="Reporting of major ICT-related incidents",
        sources=["incidents"],
        note="Gives the facts and times for the report. Classifying an incident as major and "
        "submitting the report are yours.",
    ),
    Requirement(
        framework="dora",
        article="Art. 28",
        title="General principles of ICT third-party risk",
        sources=["supply-chain"],
        note="Covers third-party software in your images. The register of ICT third-party "
        "providers and their contracts are outside KubeiQ.",
    ),
    # --- CRA -----------------------------------------------------------------------------------
    Requirement(
        framework="cra",
        article="Annex I, Part I",
        title="Products are delivered without known exploitable vulnerabilities and with a "
        "secure configuration",
        sources=["vulnerabilities", "hardening"],
        note="Applies to products you place on the market. The evidence is about the images "
        "you run, which is where such a product would show up.",
    ),
    Requirement(
        framework="cra",
        article="Annex I, Part II(1)",
        title="Identify and document components and vulnerabilities, including a software "
        "bill of materials",
        sources=["supply-chain"],
        note="KubeiQ produces an SBOM per image on request (CycloneDX or SPDX). The full "
        "obligation applies from 11 December 2027.",
    ),
    Requirement(
        framework="cra",
        article="Annex I, Part II(2)",
        title="Address and remediate vulnerabilities without delay",
        sources=["vulnerabilities"],
    ),
    Requirement(
        framework="cra",
        article="Art. 14",
        title="Reporting of actively exploited vulnerabilities and severe incidents",
        sources=["incidents", "vulnerabilities"],
        note="In force since 11 September 2026. KubeiQ gives the facts; the notification to "
        "the CSIRT and ENISA is yours.",
    ),
]


def for_framework(framework: Framework) -> list[Requirement]:
    return [r for r in REQUIREMENTS if r.framework == framework]
