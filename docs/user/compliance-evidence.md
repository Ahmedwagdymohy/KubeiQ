# Compliance Evidence Packs

An evidence pack collects what KubeiQ already records and sorts it by the requirements of NIS2,
DORA and the Cyber Resilience Act, as one file for your auditor. Enterprise license.

**A pack is a practitioner's mapping, not legal advice and not a statement of compliance.** It
shows where evidence exists. Whether a requirement is met is for your compliance function, your
auditor and your regulator to decide. It covers only the clusters connected to KubeiQ.

## Make a Pack

1. Open **Settings**, **Activity**, and find **Compliance evidence**.
2. Choose the framework and the period (30 days, 90 days or a year).
3. Read the list. Each requirement shows which evidence exists and what is not covered.
4. Choose **Download**. Only admins can; each download is in the activity log.

## What Is in the File

| File | Content |
|------|---------|
| `summary.md` | Requirement by requirement: the evidence, where it comes from, what is not covered |
| `evidence.json` | The same, for tools |
| `mapping.csv` | Requirement, evidence, and where to see it in KubeiQ |
| `vulnerabilities.csv`, `incidents.csv`, ... | The rows behind each kind of evidence |
| `MANIFEST.sha256` | The digest of every file, so a changed pack shows |

## What Maps to What

| Evidence in KubeiQ | NIS2 | DORA | CRA |
|--------------------|------|------|-----|
| Vulnerabilities in running images | Art. 21(2)(d), (e) | Art. 8, 9 | Annex I, Art. 14 |
| Configuration findings and framework scores | Art. 21(2)(e), (f) | Art. 8, 9 | Annex I Part I |
| Handling of secrets | Art. 21(2)(i), (j) | Art. 9 | |
| Activity log | Art. 21(2)(b) | Art. 10, 17 | |
| Access to KubeiQ | Art. 21(2)(i), (j) | Art. 9 | |
| Admission policies | Art. 21(2)(f), (i) | Art. 9 | |
| Incidents investigated | Art. 21(2)(b), Art. 23 | Art. 10, 17, 19 | Art. 14 |
| Image signatures, SBOMs, VEX | Art. 21(2)(d), (e) | Art. 28 | Annex I Part II(1) |

## What a Pack Does Not Do

- It does not submit a report to a CSIRT or an authority. NIS2 Art. 23 asks for an early warning
  within 24 hours, a notification within 72 hours and a final report within one month; the pack
  gives you the facts and times for them.
- It does not hold your policies, contracts, risk assessments or supplier register.
- **No evidence yet** means KubeiQ has recorded nothing for it, for example before the first scan.
