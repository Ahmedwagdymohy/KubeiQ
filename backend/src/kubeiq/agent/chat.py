"""Follow-up questions on a diagnosed incident ("Explain"): the diagnosis is the context and
the read-only tools let the model check the live cluster."""

from collections.abc import Awaitable, Callable
from typing import Any

from kubeiq.agent.agent import (
    AgentFailedError,
    Outside,
    Tools,
    describe_call,
    own_names,
    with_outside,
)
from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.agent.llm import LLMClient
from kubeiq.agent.prompts import CHAT_SYSTEM_PROMPT, build_chat_context
from kubeiq.agent.tools import TOOL_SPECS

MAX_HISTORY = 20  # earlier messages of the thread sent with each question
MAX_ANSWER_CHARS = 8000

StepCallback = Callable[[str], Awaitable[None]]

WRAP_UP_PROMPT = "Stop using tools. Answer the question now with what you have."


async def answer(
    diagnosis: Diagnosis,
    cluster_id: str,
    history: list[dict[str, str]],
    question: str,
    llm: LLMClient,
    tools: Tools | None,
    max_steps: int,
    on_step: StepCallback | None = None,
    earlier: dict[str, Any] | None = None,
    outside: Outside | None = None,
) -> str:
    """Answer one question. ``history`` holds earlier ``{"role", "content"}`` turns, oldest first.
    Without ``tools`` (cluster unreachable) the model answers from the diagnosis alone.
    ``outside``: read-only tools of other systems an admin allowed (ADR 0055)."""
    outside = outside if tools is not None else None
    if outside:
        outside.know(own_names(cluster_id, [diagnosis.workload, *diagnosis.affected]))
    return await converse(
        with_outside(CHAT_SYSTEM_PROMPT, outside),
        build_chat_context(diagnosis, cluster_id, earlier),
        history,
        question,
        llm,
        tools,
        TOOL_SPECS + outside.specs if outside else TOOL_SPECS,
        max_steps,
        on_step,
        outside,
    )


async def converse(
    system: str,
    context: str,
    history: list[dict[str, str]],
    question: str,
    llm: LLMClient,
    tools: Tools | None,
    specs_available: list[dict[str, Any]],
    max_steps: int,
    on_step: StepCallback | None = None,
    outside: Outside | None = None,
) -> str:
    """The tool-calling chat loop shared by incident follow-ups, log questions and the cluster
    assistant: the model picks the read-only tools it needs, each call is reported by
    ``on_step``, and after ``max_steps`` it must answer with what it has."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": context},
        {"role": "assistant", "content": "Understood. What would you like to know?"},
        *history[-MAX_HISTORY:],
        {"role": "user", "content": question},
    ]
    specs = specs_available if tools is not None else None
    known = {spec["function"]["name"] for spec in specs_available}

    for _ in range(max_steps):
        reply = await llm.complete(messages, specs)
        if not reply.tool_calls or tools is None:
            return _clean(reply.content)
        messages.append(reply.as_message())
        for call in reply.tool_calls:
            if outside and outside.has(call.name):
                if on_step:
                    await on_step(outside.describe(call.name))
                result = await outside.run(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
                continue
            if on_step and call.name in known:
                await on_step(describe_call(call.name, call.arguments))
            result = await tools.run(call.name, call.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})

    messages.append({"role": "user", "content": WRAP_UP_PROMPT})
    return _clean((await llm.complete(messages)).content)


def _clean(content: str | None) -> str:
    text = (content or "").strip()
    if not text:
        raise AgentFailedError("The AI returned an empty answer")
    return text[:MAX_ANSWER_CHARS]
