"""What a runbook is, and the limits on it."""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from kubeiq.core.times import UtcDatetime

MatchKind = Literal["problem", "label"]

MAX_TITLE = 120
MAX_BODY = 20_000  # characters of Markdown
MAX_RUNBOOKS = 200
# The kind of problem as the rules name it: "CrashLoopBackOff", "FailedScheduling".
_PROBLEM = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,63}$")
# An alert label and its value: "alertname=HighLatency", "team=payments".
_LABEL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-/]{0,62}=[^\s=][^\n\r]{0,199}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class RunbookIn(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    match_kind: MatchKind
    match_value: str = Field(min_length=1, max_length=264)
    body: str = Field(min_length=1, max_length=MAX_BODY)

    @field_validator("title", "match_value")
    @classmethod
    def _one_line(cls, value: str) -> str:
        value = value.strip()
        if not value or _CONTROL.search(value) or "\n" in value:
            raise ValueError("Use one line of plain text")
        return value

    @field_validator("body")
    @classmethod
    def _text(cls, value: str) -> str:
        value = _CONTROL.sub("", value.replace("\r\n", "\n")).strip()
        if not value:
            raise ValueError("Write the steps")
        return value

    @model_validator(mode="after")
    def _matches(self) -> "RunbookIn":
        if self.match_kind == "problem" and not _PROBLEM.match(self.match_value):
            raise ValueError(
                "Name the kind of problem as reports show it, such as CrashLoopBackOff"
            )
        if self.match_kind == "label" and not _LABEL.match(self.match_value):
            raise ValueError("Write the alert label as name=value, such as alertname=HighLatency")
        return self


class RunbookOut(BaseModel):
    id: str
    title: str
    match_kind: MatchKind
    match_value: str
    body: str
    updated_by: str
    updated_at: UtcDatetime


class RunbookShown(BaseModel):
    """A runbook beside a diagnosis: what it says and why it is shown there."""

    id: str
    title: str
    body: str
    matched: str  # "CrashLoopBackOff", or "alertname=HighLatency"
    updated_by: str
    updated_at: UtcDatetime
