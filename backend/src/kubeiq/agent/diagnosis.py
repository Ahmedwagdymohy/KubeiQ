"""The final, user-facing diagnosis and how confidence is computed."""

from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.agent.evidence import EvidenceItem, resolve
from kubeiq.changes.models import Change
from kubeiq.collectors.models import EvidenceBundle, Gap
from kubeiq.detectors.changes import Change as FixChange
from kubeiq.detectors.commands import arrange, is_fix, verify_commands
from kubeiq.detectors.models import Certainty, Incident, Severity
from kubeiq.gitops.models import Owner
from kubeiq.memory.signature import Signature, signature_of


class AgentAnswer(BaseModel):
    """Schema the LLM must return."""

    root_cause: str
    explanation: str
    fix_steps: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    prevention: str | None = None
    confidence: int = Field(ge=0, le=100)
    evidence: list[str] = Field(default_factory=list)
    agrees_with_rules: bool | None = None
    # Not the model's to set: written by agent._guard after its reply was parsed (ADR 0040).
    commands_left_out: int = 0
    instructed: bool = False  # text in the evidence tried to instruct the model


class ToolStep(BaseModel):
    tool: str
    arguments: dict[str, object]
    ok: bool


class Diagnosis(BaseModel):
    incident_id: str
    title: str
    workload: str
    severity: Severity
    root_cause: str
    explanation: str
    fix_steps: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    verify: list[str] = Field(default_factory=list)  # confirms the fix worked
    prevention: str | None = None
    confidence: int
    confidence_reasons: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    # The evidence spelled out: the log line, the event, the field, each with its object.
    proof: list[EvidenceItem] = Field(default_factory=list)
    affected: list[str] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)
    source: Literal["rules", "ai"]
    agent_steps: list[ToolStep] = Field(default_factory=list)
    note: str | None = None
    model: str | None = None  # which model answered, when one did
    fell_back: bool = False  # in place of the one chosen for investigations
    # What changed before it started, most likely first. None: not looked at.
    changes: list[Change] | None = None
    # The Argo CD or Flux app that delivers the workload, and how it is doing (ADR 0050).
    managed_by: Owner | None = None
    # The first command as a change KubeiQ can make itself (ADR 0023), and the problem it is for.
    change: FixChange | None = None
    problem: str | None = None
    # What makes this the same problem as an earlier one (Team Memory).
    signature: Signature | None = None
    # An image tag in the commands that is only a suggestion (ADR 0030); the fix step says so.
    suggested: str | None = None

    @property
    def short_fix(self) -> str | None:
        """The first command for a place that has no room for the fix step beside it (an alert, a
        list). A suggestion without the words that call it one would read as the answer, so it is
        left for the reader to fill in."""
        if not self.commands:
            return None
        command = self.commands[0]
        return (
            command.replace(f":{self.suggested}", ":<existing-tag>") if self.suggested else command
        )


class DiagnosisReport(BaseModel):
    cluster_id: str
    namespace: str | None
    healthy: bool
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    checked: dict[str, int] = Field(default_factory=dict)  # resources inspected, by kind
    llm_model: str | None = None
    duration_seconds: float


_PREVENTION = {
    "CrashLoopBackOff": "Validate required configuration at startup and in CI before deploying",
    "OOMKilled": "Set memory limits from observed usage and alert when usage nears the limit",
    "ImagePullBackOff": "Pin image tags in CI and verify they exist before rolling out",
    "FailedScheduling": "Right-size resource requests and monitor cluster capacity",
    "ReadinessProbeFailed": "Keep probe ports and paths in sync with the app, and test them in CI",
    "LivenessProbeFailed": "Keep probe ports and paths in sync with the app, and test them in CI",
    "ScaledToZero": "Alert on workloads that stay at zero replicas when they should be running",
    "SelectorMismatch": "Define Service selectors and pod labels in one place (Helm, Kustomize)",
}

_BASE = {Certainty.HIGH: 92, Certainty.MEDIUM: 72, Certainty.LOW: 50, Certainty.NONE: 30}


def score_confidence(
    incident: Incident,
    bundle: EvidenceBundle,
    answer: AgentAnswer | None = None,
    tool_calls: int = 0,
) -> tuple[int, list[str]]:
    root = incident.root
    score = float(_BASE[root.certainty])
    reasons = [
        f"Rule-based detector certainty: {root.certainty.name.lower()}"
        if root.certainty
        else "No rule matched a specific cause"
    ]
    if root.evidence:
        reasons.append(f"{len(root.evidence)} supporting evidence item(s)")
    if root.details.get("occurrences", 1) > 1:
        score += 2
        reasons.append(f"Same cause seen on {root.details['occurrences']} pods")

    log_gap = any(g.collector == "logs" for g in bundle.gaps)
    if log_gap and root.type == "CrashLoopBackOff":
        score -= 15
        reasons.append("Container logs could not be collected")
    elif bundle.gaps:
        score -= 5
        reasons.append(f"Partial evidence: {', '.join(g.collector for g in bundle.gaps)} missing")

    if answer is not None:
        if root.certainty == Certainty.NONE:
            score = answer.confidence * 0.85
            reasons.append(f"AI analysis (self-reported {answer.confidence}%, discounted)")
        else:
            score = 0.6 * score + 0.4 * answer.confidence
            reasons.append(f"AI analysis self-reported {answer.confidence}%")
        # Agreement only means something when the rules actually proposed a cause.
        agrees = answer.agrees_with_rules if root.cause else None
        if agrees is True:
            score += 5
            reasons.append("AI agrees with the rule-based cause")
        elif agrees is False:
            score -= 15
            reasons.append("AI disagrees with the rule-based cause")
        if tool_calls == 0 and root.certainty == Certainty.NONE:
            score -= 10
            reasons.append("AI did not gather additional evidence")

    return max(5, min(97, round(score))), reasons


def _commands(
    incident: Incident, bundle: EvidenceBundle, commands: list[str]
) -> tuple[list[str], list[str]]:
    check = incident.root.verify or verify_commands(incident.workload, bundle)
    return arrange(commands, check)


def _change(incident: Incident, commands: list[str]) -> FixChange | None:
    """The rules' own fix, offered only beside the command it stands for. When a model's
    commands replaced it, there is nothing to offer: a model never decides what is changed."""
    rule = next((c for c in incident.root.commands if is_fix(c)), None)
    return incident.root.change if rule is not None and rule in commands else None


def from_rules(incident: Incident, bundle: EvidenceBundle, note: str | None = None) -> Diagnosis:
    root = incident.root
    confidence, reasons = score_confidence(incident, bundle)
    # Impact is listed separately, so the explanation stays focused on the cause.
    explanation = root.summary + "."
    if root.cause:
        explanation += f" {root.cause}."
    commands, verify = _commands(incident, bundle, root.commands)
    return Diagnosis(
        incident_id=incident.id,
        title=incident.title,
        workload=incident.workload,
        severity=incident.severity,
        root_cause=root.cause or root.summary,
        explanation=explanation,
        fix_steps=[root.fix] if root.fix else [],
        commands=commands,
        verify=verify,
        prevention=_PREVENTION.get(root.type),
        confidence=confidence,
        confidence_reasons=reasons,
        evidence=root.evidence,
        proof=resolve(root, bundle),
        affected=incident.affected,
        related=[f.summary for f in incident.related],
        source="rules",
        note=note,
        change=_change(incident, commands),
        problem=incident.root.type,
        signature=signature_of(incident),
        suggested=incident.root.details.get("suggested"),
    )


INSTRUCTED_CAP = 70


def _guard_note(answer: AgentAnswer) -> str | None:
    notes = []
    if answer.instructed:
        notes.append(
            "A log line, event or alert in the evidence held text written to steer the AI. "
            "It was read as data. Check the cause against the evidence below"
        )
    if answer.commands_left_out:
        count = answer.commands_left_out
        notes.append(
            f"{count} suggested command{'' if count == 1 else 's'} left out: only kubectl "
            "commands that use what the evidence shows are kept"
        )
    return ". ".join(notes) or None


def from_agent(
    incident: Incident,
    bundle: EvidenceBundle,
    answer: AgentAnswer,
    steps: list[ToolStep],
    model: str | None = None,
    fell_back: bool = False,
) -> Diagnosis:
    confidence, reasons = score_confidence(incident, bundle, answer, tool_calls=len(steps))
    commands, verify = _commands(incident, bundle, answer.commands or incident.root.commands)
    if answer.instructed:
        # The model was told not to obey it; its own confidence is still not taken at its word.
        confidence = min(confidence, INSTRUCTED_CAP)
        reasons.append("Text in the evidence tried to instruct the AI; it was read as data")
    return Diagnosis(
        incident_id=incident.id,
        title=incident.title,
        workload=incident.workload,
        severity=incident.severity,
        root_cause=answer.root_cause,
        explanation=answer.explanation,
        fix_steps=answer.fix_steps,
        commands=commands,
        verify=verify,
        prevention=answer.prevention,
        confidence=confidence,
        confidence_reasons=reasons,
        evidence=answer.evidence + incident.root.evidence,
        # What the rules saw; what the model read on top is in agent_steps ("Looked at").
        proof=resolve(incident.root, bundle),
        affected=incident.affected,
        related=[f.summary for f in incident.related],
        source="ai",
        agent_steps=steps,
        note=_guard_note(answer),
        change=_change(incident, commands),
        problem=incident.root.type,
        signature=signature_of(incident),
        suggested=incident.root.details.get("suggested"),
        model=model,
        fell_back=fell_back,
    )
