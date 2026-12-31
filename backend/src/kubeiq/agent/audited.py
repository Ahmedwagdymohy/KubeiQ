"""Every tool call a model makes, on record in Activity (ADR 0040).

The tools only read. The record is still worth having: it answers "what did the AI look at, and
for whom" after the fact, and a run of odd calls is how steered model output shows up.
"""

import json
from typing import Any

from loguru import logger

from kubeiq.agent.agent import Tools
from kubeiq.auth import repository as audit
from kubeiq.db.session import get_sessionmaker

ACTION = "ai.tool"
AI = "AI model"  # the name on record when no person asked (a scan, Watch, an alert)
_MAX_TARGET = 300


class AuditedTools:
    """Runs each call through ``tools`` and writes it down. ``actor`` is who asked; ``about`` says
    for what, such as "investigation 3f2a…"."""

    def __init__(self, tools: Tools, cluster_id: str, actor: str = AI, about: str = "") -> None:
        self.tools = tools
        self.cluster_id = cluster_id
        self.actor = actor
        self.about = about

    async def run(self, name: str, arguments: dict[str, Any]) -> str:
        result = await self.tools.run(name, arguments)
        try:
            async with get_sessionmaker()() as session:
                await audit.record(
                    session,
                    self.actor,
                    ACTION,
                    target=_target(name, arguments),
                    cluster_id=self.cluster_id,
                    namespace=_text(arguments.get("namespace"), 255),
                    detail=self.about or None,
                    ok=not result.startswith("error"),
                )
        except Exception:  # reading went fine; a full disk must not end the investigation
            logger.exception("Could not record a tool call")
        return result


def _text(value: object, limit: int) -> str | None:
    return str(value)[:limit] if isinstance(value, str | int | bool) and value != "" else None


def _target(name: str, arguments: dict[str, Any]) -> str:
    """The call as one line: a model picks the names, so they are cut and never trusted."""
    rest = {k: v for k, v in arguments.items() if k != "namespace"}
    text = f"{name[:64]} {json.dumps(rest, default=str, sort_keys=True)}" if rest else name[:64]
    return text if len(text) <= _MAX_TARGET else text[: _MAX_TARGET - 1] + "…"
