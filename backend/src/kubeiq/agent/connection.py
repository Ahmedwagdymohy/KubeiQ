"""A model connection ready to call, and the kinds of work a model does."""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import SecretStr


class Task(StrEnum):
    """What a model is asked for. ``agent/routing.py`` picks the connection by it, and usage is
    counted by it."""

    INVESTIGATION = "investigation"
    WATCH = "watch"  # an investigation nobody asked for: Watch found a new incident
    CHAT = "chat"  # follow-up questions and the cluster assistant
    SECURITY_FIX = "security_fix"
    LOGS = "logs"
    SECURITY_SUMMARY = "security_summary"
    ALERT = "alert"
    RUNTIME_ALERT = "runtime_alert"  # what a Falco alert means
    TEST = "test"


@dataclass(frozen=True)
class Connection:
    id: str
    name: str
    model: str  # LiteLLM name: "openai/gpt-4.1"
    api_base: str | None = None
    api_version: str | None = None
    api_key: SecretStr | None = None
    # Saved in Settings: its address was typed in the app, so it is checked before every call.
    # The environment's belongs to whoever runs the server.
    saved: bool = True
    problem: str | None = None  # why it cannot be called, e.g. its key cannot be decrypted
