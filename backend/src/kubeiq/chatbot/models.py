"""The bot's settings, who is talking to it, and what it is asked."""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Platform = Literal["slack", "teams"]

_CHANNEL = re.compile(r"^[CG][A-Z0-9]{8,23}$")  # public and private channels


class ChannelLink(BaseModel):
    """A Slack channel that may see one project. People in the channel see what a viewer of the
    project sees, and nothing else."""

    channel_id: str = Field(min_length=9, max_length=24)
    project_id: str = Field(min_length=1, max_length=36)

    @field_validator("channel_id")
    @classmethod
    def _an_id(cls, value: str) -> str:
        value = value.strip()
        if not _CHANNEL.fullmatch(value):
            raise ValueError("Use the channel's ID, such as C0123ABCDEF, not its name")
        return value


class SlackIn(BaseModel):
    enabled: bool = True
    # Write-only. None keeps the saved one, "" removes it.
    signing_secret: str | None = Field(default=None, max_length=256)
    bot_token: str | None = Field(default=None, max_length=512)
    channels: list[ChannelLink] = Field(default_factory=list, max_length=50)

    @field_validator("channels")
    @classmethod
    def _once(cls, value: list[ChannelLink]) -> list[ChannelLink]:
        ids = [c.channel_id for c in value]
        if len(set(ids)) != len(ids):
            raise ValueError("Each channel can be listed once")
        return value


class TeamsIn(BaseModel):
    enabled: bool = True
    security_token: str | None = Field(default=None, max_length=256)  # write-only, as above
    project_id: str | None = Field(default=None, max_length=36)


class BotIn(BaseModel):
    slack: SlackIn = Field(default_factory=SlackIn)
    teams: TeamsIn = Field(default_factory=TeamsIn)


class SlackOut(BaseModel):
    enabled: bool
    signing_secret_set: bool
    bot_token_set: bool
    channels: list[ChannelLink]


class TeamsOut(BaseModel):
    enabled: bool
    security_token_set: bool
    project_id: str | None


class BotOut(BaseModel):
    slack: SlackOut
    teams: TeamsOut
    # Where the chat tools send to, for the setup steps. None until KUBEIQ_APP_URL is set.
    address: str | None


class ChatActor(BaseModel):
    """Who pressed or typed. ``username`` is the KubeiQ user they linked, when they did."""

    platform: Platform
    team_id: str
    user_id: str
    name: str = ""
    username: str | None = None


class Command(BaseModel):
    """What ``/kubeiq ...`` asked for."""

    verb: Literal["diagnose", "help", "link", "result"]
    cluster: str | None = None
    namespace: str | None = None
    workload: str | None = None  # "deploy/api" or "api"
    code: str | None = None
    problem: str | None = None  # why it cannot be done, said to the person


class LinkCode(BaseModel):
    code: str
    command: str
    expires_in_seconds: int
