"""Where a fix goes when KubeiQ must not patch the object: its source in Git.

An object that Helm, Argo CD or Flux manages is never changed by an automatic fix (ADR 0070,
point 9). The right place for that change is a pull request. KubeiQ's Git integration registers
itself here; until it does, the refusal tells people to make the change in Git themselves.

The seam is one call. It gets the run and the diagnosis whose typed change
(``diagnosis.change``, ADR 0023) should be proposed, and answers with one sentence for the
record ("Opened pull request #12 in acme/shop") or None when it did nothing.
"""

from collections.abc import Awaitable, Callable

from loguru import logger

from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.db.models import AutofixRun

Proposer = Callable[[AutofixRun, Diagnosis], Awaitable[str | None]]
_proposer: Proposer | None = None


def use(proposer: Proposer | None) -> None:
    """Called once at startup by whatever can open pull requests."""
    global _proposer
    _proposer = proposer


async def propose(run: AutofixRun, diagnosis: Diagnosis) -> str | None:
    if _proposer is None:
        return None
    try:
        return await _proposer(run, diagnosis)
    except Exception as exc:  # a broken integration never changes what the run does
        logger.warning("Automatic fixes: the change was not proposed in Git: {}", exc)
        return None
