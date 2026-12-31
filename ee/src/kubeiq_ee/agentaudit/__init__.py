"""Agent audit and identity (ADR 0077): every tool call an agent makes is an activity record
that says who made it.

The core offers each call (``kubeiq.core.toolcalls``). With the ``agent-audit`` feature this
writes it to the activity log as ``tool.<agent>.<tool>``: the person or API token, the agent
(KubeiQ's own investigation or chat, or an outside MCP client), the session, the object and the
outcome. From there the export, the retention and the live stream of ADR 0033 carry it, in
KubeiQ's own JSON or as OpenTelemetry logs.
"""

import re

from kubeiq.auth import plan
from kubeiq.core import toolcalls
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import AuditEvent
from kubeiq.db.session import get_sessionmaker

FEATURE = "agent-audit"


def _word(value: object) -> str:
    """One word: a token's name is typed by a person, and a space, a tab or a line break in it
    would otherwise read as another ``key=value`` when the detail is taken apart again."""
    return re.sub(r"[\s\x00-\x1f\x7f=]+", "_", str(value))[:200]


def describe(call: toolcalls.ToolCall) -> str:
    """The identity of a call, as ``key=value`` words: read by people in Activity and taken
    apart again for OpenTelemetry (audit/otlp.py). Values never hold a space."""
    said = {"agent": call.agent, "session": call.session, "token": call.token, "ms": call.ms}
    words = [f"{k}={_word(v)}" for k, v in said.items() if v is not None]
    if call.refused:
        words.append("refused=access")
    return " ".join(words)


async def record(call: toolcalls.ToolCall) -> None:
    if not plan.has_feature(FEATURE):
        return
    async with get_sessionmaker()() as session:
        session.add(
            AuditEvent(
                username=call.actor[:254],
                action=f"tool.{call.agent}.{call.tool}"[:64],
                target=call.target,
                cluster_id=call.cluster_id,
                namespace=call.namespace,
                detail=describe(call),
                ok=call.ok,
            )
        )
        await session.commit()


def register(extensions: Extensions) -> None:
    toolcalls.use(record)
