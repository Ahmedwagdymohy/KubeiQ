"""A stand-in for the model providers: no test ever calls a real one."""

import asyncio
from collections.abc import Callable
from typing import Any

import litellm
import pytest


def response(text: str = "OK", prompt: int = 100, completion: int = 20) -> Any:
    usage = litellm.Usage(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )
    message = {"role": "assistant", "content": text}
    return litellm.ModelResponse(choices=[{"index": 0, "message": message}], usage=usage)


class FakeModels:
    """Answers ``litellm.acompletion`` per model name: a text, a response, an exception to raise,
    or a function of the call. Everything else gets "OK"."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.calls: list[dict[str, Any]] = []
        self.delay: dict[str, float] = {}

    @property
    def models(self) -> list[str]:
        return [str(call["model"]) for call in self.calls]

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        await asyncio.sleep(self.delay.get(kwargs["model"], 0))
        answer = self.answers.get(kwargs["model"], "OK")
        if isinstance(answer, Callable):  # type: ignore[arg-type]
            answer = answer(kwargs)
        if isinstance(answer, Exception):
            raise answer
        return response(answer) if isinstance(answer, str) else answer


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> FakeModels:
    fake = FakeModels()
    monkeypatch.setattr(litellm, "acompletion", fake)
    return fake


def error(kind: str, message: str = "it failed", model: str = "m") -> Exception:
    made: Exception = getattr(litellm.exceptions, kind)(
        message=message, llm_provider="openai", model=model
    )
    return made
