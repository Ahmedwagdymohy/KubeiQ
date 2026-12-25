"""The question a confirmation asks, and the answer it shows."""

from typing import Literal

from pydantic import BaseModel, Field

Tone = Literal["danger", "warning", "info"]


class ImpactQuery(BaseModel):
    cluster_id: str = Field(min_length=1)
    action: Literal["delete", "drain", "scale", "restart"]
    group: str = ""
    version: str
    resource: str
    namespace: str | None = None
    name: str
    replicas: int | None = Field(default=None, ge=0, le=1000)

    @property
    def key(self) -> tuple[str, str]:
        return self.group, self.resource


class ImpactObject(BaseModel):
    kind: str
    name: str
    namespace: str | None = None
    detail: str | None = None


class Effect(BaseModel):
    tone: Tone
    text: str
    objects: list[ImpactObject] = Field(default_factory=list)
    more: int = 0  # further objects, not listed
    hidden: int = 0  # objects in namespaces this user may not read: counted, never named


class Impact(BaseModel):
    checked: bool = True
    error: str | None = None  # why the check failed, when it did
    known: bool = True  # False: KubeiQ has no rules for what depends on this kind
    effects: list[Effect] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)  # what could not be read
