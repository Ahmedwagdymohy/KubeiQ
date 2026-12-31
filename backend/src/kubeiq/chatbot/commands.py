"""What the bot can be asked, the same for every chat tool: reading the command, running the
scan within what the channel may see, and saying the result in a few lines."""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent import chat
from kubeiq.agent.agent import AgentFailedError
from kubeiq.agent.connection import Task
from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.agent.llm import AnsweredBy, LLMError
from kubeiq.agent.routing import get_llm
from kubeiq.auth.access import Access
from kubeiq.chatbot import service
from kubeiq.chatbot.models import Command
from kubeiq.core.config import get_settings
from kubeiq.db.models import Investigation, InvestigationStatus
from kubeiq.db.session import get_sessionmaker
from kubeiq.intake.match import about
from kubeiq.intake.models import Target, is_name, is_namespace
from kubeiq.investigations import repository
from kubeiq.investigations.runner import get_runner
from kubeiq.security.text import clean
from kubeiq.settings.ai import effective_settings

logger = logging.getLogger(__name__)

WAIT_SECONDS = 300
MAX_SHOWN = 3  # diagnoses in one message; the rest is behind the link
QUESTION = 600

HELP = (
    "*/kubeiq diagnose* finds what is broken in this channel's project.\n"
    "• `/kubeiq diagnose -n shop` scans one namespace\n"
    "• `/kubeiq diagnose deploy/api -n shop` looks at one workload\n"
    "• `/kubeiq diagnose prod -n shop` picks the cluster, when the project has several\n"
    "• `/kubeiq link <code>` ties your chat account to your KubeiQ user\n"
    "Ask a question in the thread of a result and KubeiQ answers from that investigation."
)

_KINDS = {
    "deploy": "Deployment",
    "deployment": "Deployment",
    "deployments": "Deployment",
    "sts": "StatefulSet",
    "statefulset": "StatefulSet",
    "ds": "DaemonSet",
    "daemonset": "DaemonSet",
    "cronjob": "CronJob",
    "cj": "CronJob",
    "job": "Job",
    "pod": "Pod",
    "po": "Pod",
}


def parse(text: str) -> Command:
    """``diagnose [cluster] [kind/name] [-n namespace]``, ``link <code>`` or ``help``."""
    words = clean(text, 300).split()[:12]
    if not words or words[0].lower() in ("help", "?"):
        return Command(verb="help")
    verb, rest = words[0].lower(), words[1:]
    if verb == "result":
        return Command(verb="result")
    if verb == "link":
        code = rest[0].lower() if rest else ""
        if not code.isalnum() or len(code) > 32:
            return Command(verb="link", problem="Use the code KubeiQ showed: `/kubeiq link <code>`")
        return Command(verb="link", code=code)
    if verb != "diagnose":
        return Command(verb="help", problem=f"KubeiQ does not know `{echo(verb)}`.")
    command = Command(verb="diagnose")
    bare: list[str] = []
    index = 0
    while index < len(rest):
        word = rest[index]
        name, _, value = word.partition("=")
        if name in ("-n", "--namespace", "-c", "--cluster"):
            if not value:
                index += 1
                value = rest[index] if index < len(rest) else ""
            if name in ("-n", "--namespace"):
                command.namespace = value.lower()
            else:
                command.cluster = value
        elif word.startswith("-"):
            command.problem = f"KubeiQ does not know the option `{echo(word)}`."
        else:
            bare.append(word)
        index += 1
    for word in bare[:2]:
        if "/" in word or command.cluster or len(bare) == 1:
            command.workload = word.lower()
        else:
            command.cluster = word
    if command.namespace is not None and not is_namespace(command.namespace):
        command.problem = "That is not a namespace name."
    if command.workload:
        kind, _, name = command.workload.rpartition("/")
        if (kind and kind not in _KINDS) or not is_name(name):
            command.problem = "Name the workload as `deploy/api`, `sts/db` or just `api`."
    return command


def echo(text: str, most: int = 20) -> str:
    """Something the person typed, said back to them: only what a name or an option is made
    of, so that it cannot be a link or a mention in the channel."""
    return re.sub(r"[^A-Za-z0-9._:/=-]", "", text)[:most] or "that"


def short(cluster_id: str) -> str:
    """How a cluster is called in a sentence: the last part of its id."""
    return cluster_id.partition(":")[2].rsplit("/", 1)[-1] or cluster_id


def pick_cluster(access: Access, wanted: str | None) -> tuple[str | None, str]:
    """(the cluster, or None and why not)."""
    clusters = sorted(access.clusters("investigate") or [])
    if not clusters:
        return None, "This channel's project has no clusters."
    if wanted is None:
        if len(clusters) == 1:
            return clusters[0], ""
        names = ", ".join(f"`{short(c)}`" for c in clusters[:10])
        return None, f"This project has several clusters. Name one: {names}."
    asked = wanted.lower()
    found = [
        c for c in clusters if asked in (c.lower(), c.partition(":")[2].lower(), short(c).lower())
    ]
    if len(found) == 1:
        return found[0], ""
    return None, f"`{echo(wanted, 60)}` is not a cluster of this channel's project."


@dataclass
class Started:
    investigation_id: str
    cluster_id: str
    namespace: str | None
    workload: str | None
    said: str  # what to answer right away


async def start(
    session: AsyncSession, command: Command, access: Access, channel: str
) -> Started | str:
    """Start the scan a command asks for, or say why not. Nothing outside the channel's project
    is scanned, and the answer never says whether something outside it exists."""
    if command.problem:
        return command.problem
    if command.cluster is None and command.workload and "/" not in command.workload:
        # One bare word: the cluster when the project has one of that name, else the workload.
        if pick_cluster(access, command.workload)[0]:
            command = command.model_copy(update={"cluster": command.workload, "workload": None})
    if command.workload and not command.namespace:
        return "Say which namespace the workload is in: `-n <namespace>`."
    cluster_id, why = pick_cluster(access, command.cluster)
    if cluster_id is None:
        return why
    if not access.can("investigate", cluster_id, command.namespace):
        if command.namespace is None:
            return "This channel's project covers some namespaces only. Name one: `-n <namespace>`."
        return f"Namespace `{command.namespace}` is not in this channel's project."
    used_up = await service.allow(session, "scan", channel, service.scan_limits())
    if used_up:
        return f"This channel has used its scans for {used_up}. Try again later, or scan in KubeiQ."
    investigation = await repository.create(session, cluster_id, command.namespace)
    get_runner().start(investigation)
    where = f"namespace `{command.namespace}` on" if command.namespace else "all of"
    what = f"`{command.workload}` in " if command.workload else ""
    return Started(
        investigation_id=investigation.id,
        cluster_id=cluster_id,
        namespace=command.namespace,
        workload=command.workload,
        said=f"Looking into {what}{where} `{short(cluster_id)}`.",
    )


async def wait(investigation_id: str, seconds: float = WAIT_SECONDS) -> Investigation | None:
    """The investigation once it ended, or None when it takes too long."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        async with get_sessionmaker()() as session:
            row = await repository.get(session, investigation_id)
        if row is None:
            return None
        if InvestigationStatus(row.status).finished:
            return row
        await asyncio.sleep(1.5)
    return None


# --- Saying it ---------------------------------------------------------------------------------


@dataclass
class Part:
    """One diagnosis, or one answer: a heading, lines, and commands to copy."""

    heading: str
    lines: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)


@dataclass
class Result:
    summary: str
    parts: list[Part] = field(default_factory=list)
    link: str | None = None


def link_to(investigation_id: str) -> str | None:
    base = (get_settings().app_url or "").rstrip("/")
    return f"{base}/doctor?id={investigation_id}" if base else None


def _focus(report: DiagnosisReport, namespace: str | None, workload: str | None) -> list[Diagnosis]:
    if not workload or not namespace:
        return list(report.diagnoses)
    kind, _, name = workload.rpartition("/")
    target = Target(
        cluster_id=report.cluster_id, namespace=namespace, kind=_KINDS.get(kind), name=name
    )
    return [d for d in report.diagnoses if about(target, d.workload, d.affected)]


def _evidence(diagnosis: Diagnosis, most: int) -> list[str]:
    """The evidence in words (the log line, the event), with a plain reference as the fallback."""
    if diagnosis.proof:
        return [
            f"Evidence ({clean(item.title, 80)}): {clean(item.text, 300)}"
            for item in diagnosis.proof[:most]
        ]
    return [f"Evidence: {item}" for item in diagnosis.evidence[:most]]


def part_of(diagnosis: Diagnosis) -> Part:
    who = "rules, no AI model" if diagnosis.source == "rules" else "AI model"
    lines = [f"Root cause: {diagnosis.root_cause}"]
    lines += _evidence(diagnosis, 3)
    lines += [f"Fix: {step}" for step in diagnosis.fix_steps[:3]]
    lines.append(f"Confidence {diagnosis.confidence}% ({who})")
    return Part(heading=diagnosis.workload, lines=lines, commands=diagnosis.commands[:3])


def result_of(started: Started, row: Investigation | None) -> Result:
    link = link_to(started.investigation_id)
    where = f"namespace {started.namespace} on " if started.namespace else ""
    place = f"{where}{short(started.cluster_id)}"
    if row is None:
        return Result(f"The scan of {place} is taking long. It goes on in KubeiQ.", link=link)
    if row.status == InvestigationStatus.FAILED or not row.report:
        why = clean(row.error or "The cluster could not be read", 300)
        return Result(f"KubeiQ could not scan {place}: {why}", link=link)
    report = DiagnosisReport.model_validate(row.report)
    found = _focus(report, started.namespace, started.workload)
    if not found:
        about_it = f"{started.workload} in {place}" if started.workload else place
        others = len(report.diagnoses)
        more = f" The scan found {others} other in the namespace." if others else ""
        return Result(f"Nothing is wrong with {about_it}.{more}", link=link)
    count = "1 problem" if len(found) == 1 else f"{len(found)} problems"
    result = Result(f"{count} found in {place}", [part_of(d) for d in found[:MAX_SHOWN]], link)
    if len(found) > MAX_SHOWN:
        result.summary += f" (the first {MAX_SHOWN} are below)"
    return result


# --- Questions in the thread ---------------------------------------------------------------------

_ASKS = (
    (("fix", "how", "solve", "repair", "command", "resolve"), "fix"),
    (("why", "cause", "evidence", "proof", "log", "show"), "why"),
    (("check", "verify", "confirm", "worked"), "verify"),
    (("prevent", "again", "avoid"), "prevent"),
)


def _pick(report: DiagnosisReport, question: str) -> Diagnosis | None:
    words = question.lower()
    named = [d for d in report.diagnoses if d.workload.rsplit("/", 1)[-1].lower() in words]
    found = named or report.diagnoses
    return found[0] if found else None


def from_the_report(diagnosis: Diagnosis, question: str) -> Part:
    """An answer with no model: the part of the diagnosis the question is about."""
    words = set(clean(question, QUESTION).lower().replace("?", " ").split())
    topic = next((t for keys, t in _ASKS if words & set(keys)), "all")
    if topic == "fix" and (diagnosis.fix_steps or diagnosis.commands):
        return Part("How to fix it", diagnosis.fix_steps[:5], diagnosis.commands[:4])
    if topic == "why":
        lines = [diagnosis.explanation, *_evidence(diagnosis, 5)]
        return Part("Why", [line for line in lines if line])
    if topic == "verify" and diagnosis.verify:
        return Part("How to check that it worked", [], diagnosis.verify[:4])
    if topic == "prevent" and diagnosis.prevention:
        return Part("So it does not happen again", [diagnosis.prevention])
    part = part_of(diagnosis)
    part.lines.append("Ask about the fix, the evidence, or how to check it.")
    return part


async def answer(investigation_id: str, question: str) -> Part | None:
    """Answer a question in a result's thread from that investigation, and from nothing else:
    with the model when one is connected, else with the matching part of the diagnosis."""
    question = clean(question, QUESTION)
    async with get_sessionmaker()() as session:
        row = await repository.get(session, investigation_id)
        if row is None or not row.report:
            return None
        report = DiagnosisReport.model_validate(row.report)
        diagnosis = _pick(report, question)
        if diagnosis is None:
            return Part("Nothing was wrong in that scan, so there is nothing to explain.")
        base = get_settings()
        llm = await get_llm(session, base, Task.CHAT)
        steps = (await effective_settings(session, base)).agent_max_steps
    if llm is None or not question:
        return from_the_report(diagnosis, question)
    try:
        # No tools: the bot answers from the incident's evidence, and a channel is not a person
        # whose access a live look at the cluster could be checked against.
        text = await chat.answer(
            diagnosis, report.cluster_id, [], question, AnsweredBy(llm), None, steps
        )
    except (LLMError, AgentFailedError):
        logger.info("The model could not answer in chat; answering from the report")
        return from_the_report(diagnosis, question)
    return Part("Answer (AI model)", [clean(text, 2500, lines=True)])
