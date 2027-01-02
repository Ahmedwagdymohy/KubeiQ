"""Follow-up questions on a diagnosed incident ("Explain"): the diagnosis is the context and
the read-only tools let the model check the live cluster."""

from collections.abc import Awaitable, Callable
from typing import Any

from kubeiq.agent.agent import (
    MAX_CALLS_PER_REPLY,
    TOO_MANY_CALLS,
    AgentFailedError,
    Outside,
    Tools,
    describe_call,
    own_names,
    with_outside,
)
from kubeiq.agent.answers import vet_answer
from kubeiq.agent.diagnosis import Diagnosis
from kubeiq.agent.llm import LLMClient
from kubeiq.agent.prompts import CHAT_SYSTEM_PROMPT, build_chat_context
from kubeiq.agent.tools import TOOL_SPECS
from kubeiq.agent.untrusted import Fence, strip_links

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
    # The diagnosis quotes logs, events and what a model wrote about them: all of it is data.
    return await converse(
        with_outside(CHAT_SYSTEM_PROMPT, outside),
        "The incident and its diagnosis follow.",
        history,
        question,
        llm,
        tools,
        TOOL_SPECS + outside.specs if outside else TOOL_SPECS,
        max_steps,
        on_step,
        outside,
        data=build_chat_context(diagnosis, cluster_id, earlier),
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
    *,
    data: str | None = None,
) -> str:
    """The tool-calling chat loop shared by incident follow-ups, log questions and the cluster
    assistant: the model picks the read-only tools it needs, each call is reported by
    ``on_step``, and after ``max_steps`` it must answer with what it has.

    ``context`` is KubeiQ's own framing. ``data`` is what came from the cluster (a diagnosis, a
    log analysis): it and every tool result are fenced as untrusted text (ADR 0040), and an
    address in the answer must have been in one of them, the question or the history."""
    fence = Fence()
    shown = [context, data or "", question, *(turn["content"] for turn in history[-MAX_HISTORY:])]
    if data:
        context = f"{context}\n\n{fence.wrap('context', data)}"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system + fence.rule},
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
            return _checked(reply.content, shown, question, fence)
        messages.append(reply.as_message())
        for position, call in enumerate(reply.tool_calls):
            if position >= MAX_CALLS_PER_REPLY:  # answered, not run: as in an investigation
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": TOO_MANY_CALLS}
                )
                continue
            if outside and outside.has(call.name):
                if on_step:
                    await on_step(outside.describe(call.name))
                result = await outside.run(call.name, call.arguments)
                shown.append(result)
                # Another system's answer is outside text like the cluster's: fenced too.
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": fence.wrap(f"result of {call.name}", result),
                    }
                )
                continue
            if on_step and call.name in known:
                await on_step(describe_call(call.name, call.arguments))
            result = await tools.run(call.name, call.arguments)
            shown.append(result)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": fence.wrap(f"result of {call.name}", result),
                }
            )

    messages.append({"role": "user", "content": WRAP_UP_PROMPT})
    return _checked((await llm.complete(messages)).content, shown, question, fence)


def _checked(content: str | None, shown: list[str], question: str, fence: Fence) -> str:
    """The answer without addresses that nothing showed and commands that do not pass the grammar
    (ADR 0040). When text tried to steer the model, only the asker's own addresses are kept, and no
    command: that text may be where the others came from."""
    known = question if fence.injections else "\n".join(shown)
    return strip_links(vet_answer(_clean(content), known, fence.injections > 0), known)


def _clean(content: str | None) -> str:
    text = (content or "").strip()
    if not text:
        raise AgentFailedError("The AI returned an empty answer")
    return text[:MAX_ANSWER_CHARS]
