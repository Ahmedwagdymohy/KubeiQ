"""Provider-agnostic LLM access through LiteLLM (ADR 0004).

The agent depends on the small ``LLMClient`` protocol, so tests can use a scripted fake.
Messages and tools use the OpenAI chat format; LiteLLM translates for each provider.
``agent/routing.py`` picks the connection a client uses.
"""

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

from loguru import logger

from kubeiq.agent import budget, prices
from kubeiq.agent.connection import Connection, Task
from kubeiq.core import addresses, public_https
from kubeiq.core.config import Settings, get_settings
from kubeiq.security.redaction import MASK, redact, redact_messages


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str | None = None  # which model answered
    fell_back: bool = False  # it answered because the chosen one did not

    def as_message(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                }
                for call in self.tool_calls
            ]
        return message


@dataclass
class Usage:
    """Tokens one client has used (one investigation, one chat answer)."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    known_cost: float = 0.0
    unpriced_calls: int = 0

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cost(self) -> float | None:
        """US dollars, or None when the price of any call is not known."""
        return None if self.unpriced_calls else self.known_cost

    def add(self, spend: budget.Spend) -> None:
        self.calls += 1
        self.prompt_tokens += spend.prompt
        self.completion_tokens += spend.completion
        self.known_cost += spend.cost or 0.0
        self.unpriced_calls += spend.cost is None


class LLMError(RuntimeError):
    """``elsewhere``: another connection may well answer (this one is down, busy or refuses the
    key). False when asking again elsewhere cannot help, such as a used-up budget."""

    def __init__(self, message: str, elsewhere: bool = False) -> None:
        super().__init__(message)
        self.elsewhere = elsewhere


class LLMClient(Protocol):
    model: str

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LLMReply: ...


class AnsweredBy:
    """An ``LLMClient`` for one answer that remembers which model gave it, so the result can say
    so. A shared client (several incidents of one scan) cannot tell them apart."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self.model = llm.model
        self.fell_back = False

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LLMReply:
        reply = await self._llm.complete(messages, tools)
        self.model = reply.model or self.model
        self.fell_back = self.fell_back or reply.fell_back
        return reply


# What an answer may use on top of its question, set aside while a call runs.
ANSWER_TOKENS = 1000


class LiteLLMClient:
    """Calls one connection for one piece of work, and ``fallback`` when that connection fails
    in a way another one may not. After that it stays with the fallback: the rest of the work
    does not wait for the broken one again."""

    def __init__(
        self,
        settings: Settings,
        connection: Connection,
        task: Task,
        fallback: Connection | None = None,
    ) -> None:
        self._settings = settings
        self._task = task
        self._connection = connection
        self._fallback = fallback
        self.model = connection.model
        self.usage = Usage()

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LLMReply:
        connection, fallback = self._connection, self._fallback
        try:
            return await self._call(connection, messages, tools)
        except LLMError as exc:
            if fallback is None or connection is fallback or not exc.elsewhere:
                raise
            first = exc
        logger.warning("Model connection {} failed, asking the default", connection.name)
        self._connection = fallback
        try:
            return await self._call(fallback, messages, tools)
        except LLMError as exc:
            raise LLMError(f"{first}. The default model failed too: {exc}") from None

    async def _call(
        self,
        connection: Connection,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMReply:
        if connection.problem:
            raise LLMError(connection.problem, elsewhere=True)
        await asyncio.to_thread(prices.litellm)  # slow the first time; keep the server answering
        # The one place every prompt passes: redact again, whatever built the message.
        clean = redact_messages(messages)
        size = _tokens(clean, tools)
        fell_back = connection is self._fallback
        # With somewhere else to go, one try is enough here.
        more = self._fallback is None or fell_back
        retries = self._settings.llm_max_retries if more else 0
        try:
            held = await budget.hold(
                self._settings,
                size + ANSWER_TOKENS,
                prices.cost(connection, size, ANSWER_TOKENS),
                lasts=self._settings.llm_timeout * (retries + 1) + 60,
            )
        except budget.BudgetError as exc:
            raise LLMError(str(exc)) from None
        try:
            response = await self._send(connection, clean, tools, retries)
        except BaseException:  # cancelled too: nobody is left to give the tokens back later
            await asyncio.shield(budget.release(held))
            raise
        spend = self._spend(connection, response, size, fell_back)
        self.usage.add(spend)
        try:
            await asyncio.shield(budget.settle(held, spend))
        except Exception:  # counting must never cost the answer
            logger.exception("Could not record model usage")
        return _reply(response, connection.model, fell_back)

    async def _send(
        self,
        connection: Connection,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        retries: int,
    ) -> Any:
        s = self._settings
        kwargs: dict[str, Any] = {
            "model": resolve_model(connection.model, connection.api_base),
            "messages": messages,
            "timeout": s.llm_timeout,
            "num_retries": retries,
            "temperature": s.llm_temperature,
            "drop_params": True,  # ignore params a provider does not support
        }
        if tools:
            kwargs["tools"] = tools
        if connection.api_base:
            kwargs["api_base"] = connection.api_base
        if connection.api_version:
            kwargs["api_version"] = connection.api_version
        key = _key(connection)
        if key:
            kwargs["api_key"] = key
        direct = None
        if connection.saved and connection.api_base:
            await check_endpoint(connection.api_base)
            if not _own_azure(connection):
                direct = _no_redirects()
                kwargs["client"] = _client(direct, connection, key, kwargs["model"])
        # The error is built here and raised below, outside the handler: the provider's own
        # exception may carry the key, and a traceback would print it.
        try:
            return await prices.litellm().acompletion(**kwargs)
        except Exception as exc:
            logger.warning("LLM call to {} failed: {}", connection.model, type(exc).__name__)
            failure = LLMError(_describe(exc, key), elsewhere=_elsewhere(exc))
        finally:
            if direct is not None:
                await asyncio.shield(direct.close())
        raise failure

    def _spend(
        self, connection: Connection, response: Any, size: int, fell_back: bool
    ) -> budget.Spend:
        used = getattr(response, "usage", None)
        prompt = int(getattr(used, "prompt_tokens", 0) or 0)
        completion = int(getattr(used, "completion_tokens", 0) or 0)
        if prompt or completion:
            cost = prices.cost(connection, prompt, completion, used)
        else:  # the endpoint did not count: our own estimate keeps the cap, its price is unknown
            answer = response.choices[0].message.content or ""
            prompt, completion, cost = size, len(answer) // 3, None
        return budget.Spend(connection, self._task, prompt, completion, cost, fell_back)


def _tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> int:
    """How many tokens a prompt is, roughly and rather too many than too few: logs and JSON are
    about three characters a token."""
    return (len(json.dumps(messages)) + len(json.dumps(tools or []))) // 3


def _reply(response: Any, model: str, fell_back: bool) -> LLMReply:
    message = response.choices[0].message
    calls = []
    for call in message.tool_calls or []:
        try:
            arguments = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
        calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
    return LLMReply(content=message.content, tool_calls=calls, model=model, fell_back=fell_back)


# ---------- Endpoints and keys (ADR 0026) ----------


async def check_endpoint(url: str) -> None:
    """Refuse an address no AI model can be at. This machine and private networks are allowed,
    because Ollama and gateways run there; cloud metadata services never are."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LLMError("The endpoint must start with https:// or http://")
    if get_settings().hosted and parts.scheme != "https":
        # The prompt and the key would cross the internet in the open.
        raise LLMError("On KubeiQ Cloud the endpoint must start with https://")
    try:
        found = await asyncio.to_thread(addresses.resolve, url)
    except (OSError, ValueError):
        raise LLMError(f"Could not find {parts.hostname}", elsewhere=True) from None
    if any(addresses.is_metadata(a) or a.is_multicast for a in found):
        raise LLMError(f"{parts.hostname} is not an address an AI model can be at")
    if get_settings().hosted and not all(public_https.is_public(a) for a in found):
        raise LLMError(
            f"{parts.hostname} is not on the public internet, so KubeiQ Cloud cannot reach it. "
            "Use a model with a public endpoint"
        )


def _no_redirects() -> Any:
    """LiteLLM's HTTP client, without following redirects: one would send the prompt and the key
    to an address nobody checked, and its answer would come back in the error."""
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

    return AsyncHTTPHandler(follow_redirects=False)


def _client(direct: Any, connection: Connection, key: str | None, model: str) -> Any:
    """The client LiteLLM expects for this provider, on top of ``direct``."""
    import openai

    provider = model.partition("/")[0]
    # Azure's newer API is the plain OpenAI one.
    base = str(connection.api_base)
    if provider == "azure" and connection.api_version in _AZURE_V1:
        base = base.removesuffix("/openai/v1").removesuffix("/openai") + "/openai/v1"
        provider = "openai"
    if provider == "openai":
        return openai.AsyncOpenAI(
            api_key=key, base_url=base, http_client=direct.client, max_retries=0
        )
    if provider == "azure":
        return openai.AsyncAzureOpenAI(
            api_key=key,
            azure_endpoint=base,
            api_version=connection.api_version,
            http_client=direct.client,
            max_retries=0,
        )
    return direct


_AZURE = (".openai.azure.com", ".cognitiveservices.azure.com", ".services.ai.azure.com")
_AZURE_V1 = {"v1", "latest", "preview"}


def _own_azure(connection: Connection) -> bool:
    """Azure always needs an endpoint; this one is Azure's own, not a gateway in front of it."""
    host = urlsplit(connection.api_base or "").hostname or ""
    return connection.model.startswith("azure/") and host.endswith(_AZURE)


def _key(connection: Connection) -> str | None:
    """The key to send. Without one LiteLLM uses the server's (``OPENAI_API_KEY``, ...), which
    must not go to an endpoint typed in Settings: say there is none instead."""
    if connection.api_key:
        return connection.api_key.get_secret_value()
    if get_settings().hosted:
        # KubeiQ Cloud: whatever provider key the server's environment may hold is ours. A
        # connection without a key of its own never borrows it, endpoint or not.
        return "none"
    if not connection.saved or not connection.api_base:
        return None
    if connection.model.startswith("bedrock/") or _own_azure(connection):
        return None  # signed requests, or the provider's own address
    return "none"


def resolve_model(model: str, api_base: str | None) -> str:
    """Make provider-less model names work against a custom endpoint.

    LiteLLM needs a provider prefix (``openai/``, ``anthropic/``, ...). A bare alias such as
    ``my-claude`` with an API base set is almost always a LiteLLM proxy or another
    OpenAI-compatible gateway (vLLM, LM Studio, ...), so route it through the generic
    OpenAI-compatible client. (``litellm_proxy/`` needs optional extras we do not install.)
    """
    try:
        prices.litellm().get_llm_provider(model)
        return model
    except Exception:
        if api_base:
            logger.info("Model '{}' has no provider prefix; using openai/{}", model, model)
            return f"openai/{model}"
        return model


_DOWN = "The AI provider is not available right now"
_HINTS = {
    "AuthenticationError": "The AI provider did not accept the key",
    "PermissionDeniedError": "The key is not allowed to use this model",
    "NotFoundError": "The AI provider does not know this model",
    "RateLimitError": "The AI provider's rate limit is reached. Try again shortly",
    "Timeout": "The AI model did not answer in time",
    "APIConnectionError": "Cannot reach the AI endpoint",
    "BadRequestError": "The AI provider rejected the request",
    "InternalServerError": _DOWN,
    "ServiceUnavailableError": _DOWN,
    "BadGatewayError": _DOWN,
    "PaymentRequiredError": "The account at the AI provider has no credit left",
    "ContextWindowExceededError": "The question is too long for this model",
}
# Failures of this connection, not of the question. A rejected request is not here: the same
# question would be rejected elsewhere too, except when it is only too long for this model.
_ELSEWHERE = {
    "AuthenticationError",
    "PermissionDeniedError",
    "NotFoundError",
    "RateLimitError",
    "Timeout",
    "APIConnectionError",
    "APIError",
    "InternalServerError",
    "ServiceUnavailableError",
    "BadGatewayError",
    "PaymentRequiredError",
    "ContextWindowExceededError",
}


def _elsewhere(exc: Exception) -> bool:
    return type(exc).__name__ in _ELSEWHERE


# "litellm.ServiceUnavailableError: ServiceUnavailableError: OpenAIException - overloaded"
_NAMES = re.compile(r"^(?:(?:litellm\.)?\w*(?:Error|Exception|Timeout)\s*[:-]\s*)+")
# LiteLLM appends what a broken endpoint answered, or a traceback. Neither helps, and the answer
# may come from something that is not an AI endpoint at all.
_RAW = re.compile(
    r"\s*(Traceback \(most|Original Response:|Received: |Unexpected response).*", re.S
)


def _describe(exc: Exception, key: str | None = None) -> str:
    name = type(exc).__name__
    hint = _HINTS.get(name, f"The AI call failed ({name})")
    text = _NAMES.sub("", _RAW.sub("", str(exc)))
    # Providers repeat the key they refused, and some put it in the address. Our masking knows
    # keys by their form; this one is known exactly.
    for form in {key, quote(key, safe="")} if key and len(key) > 4 else ():
        text = text.replace(form, MASK)
    # Provider messages are often the most useful part; keep them short and scrubbed.
    detail = redact(" ".join(text.split()))[:240]
    return f"{hint}: {detail}" if detail else hint
