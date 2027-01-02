"""Activity events as OpenTelemetry log records (OTLP/JSON), for collectors and SIEMs that
speak it.

One event is one ``LogRecord``. A tool call an agent made (``tool.<agent>.<tool>``, see
``kubeiq_ee.agentaudit``) also carries the GenAI semantic-convention attributes, so it lands
next to the traces of other agents: ``gen_ai.operation.name=execute_tool``, ``gen_ai.tool.name``,
``gen_ai.agent.name``.
"""

from typing import Any

from kubeiq import __version__
from kubeiq_ee.audit.events import Event

SCOPE = "kubeiq.audit"
TOOL = "tool."
# severity numbers of the OpenTelemetry log data model
_INFO, _WARN = 9, 13


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}  # 64-bit integers travel as strings in OTLP/JSON
    return {"stringValue": str(value)}


def _attributes(pairs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _value(v)} for k, v in pairs.items() if v is not None]


def pairs(detail: str | None) -> dict[str, str]:
    """``agent=doctor session=abc ms=12`` as a dict: how a tool call's identity is written."""
    found = {}
    for part in (detail or "").split():
        key, sep, value = part.partition("=")
        if sep and key.isidentifier():
            found[key] = value
    return found


def record(event: Event) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "event.name": event.action,
        "kubeiq.audit.id": event.id,
        "user.name": event.user,
        "kubeiq.outcome": "success" if event.ok else "failure",
        "kubeiq.target": event.target,
        "k8s.cluster.name": event.cluster_id,
        "k8s.namespace.name": event.namespace,
    }
    if event.action.startswith(TOOL):
        _, agent, tool = [*event.action.split(".", 2), "", ""][:3]
        said = pairs(event.detail)
        attributes |= {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool,
            "gen_ai.agent.name": f"kubeiq-{agent}" if agent != "mcp" else "mcp-client",
            "session.id": said.get("session"),
            "kubeiq.token.name": said.get("token"),
            "kubeiq.duration_ms": int(said["ms"]) if said.get("ms", "").isdigit() else None,
        }
    nanos = int(event.time.timestamp() * 1_000_000_000)
    return {
        "timeUnixNano": str(nanos),
        "observedTimeUnixNano": str(nanos),
        "severityNumber": _INFO if event.ok else _WARN,
        "severityText": "INFO" if event.ok else "WARN",
        "body": {"stringValue": event.detail or event.action},
        "attributes": _attributes(attributes),
    }


def envelope(records: list[dict[str, Any]]) -> dict[str, Any]:
    """An ``ExportLogsServiceRequest``: what a collector's ``/v1/logs`` takes as JSON."""
    resource = {"service.name": "kubeiq", "service.version": __version__}
    return {
        "resourceLogs": [
            {
                "resource": {"attributes": _attributes(resource)},
                "scopeLogs": [{"scope": {"name": SCOPE}, "logRecords": records}],
            }
        ]
    }
