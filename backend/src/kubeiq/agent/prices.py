"""What a model call costs, from LiteLLM's price list, or None when nobody can say (ADR 0026).

A price is known only when a model is called by its own name at its provider's own address. Behind
a proxy or another custom endpoint a name is an alias someone chose, and an Azure deployment is
named by its owner: a price found for such a name would be a guess.
"""

import os
from typing import Any

from kubeiq.agent.connection import Connection

_LOCAL = {"ollama", "ollama_chat"}  # runs on your own machines: nobody bills per token


def litellm() -> Any:
    """LiteLLM, imported on first use because it is slow to load. Its prices come from the
    installed version: without this it downloads the list from GitHub when it is imported."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm as module

    module.suppress_debug_info = True
    return module


def _split(model: str) -> tuple[str, str]:
    """(provider, name). A name without its provider ("gpt-4.1") can come from the environment."""
    provider, _, name = model.partition("/")
    if name:
        return provider, name
    try:
        found = litellm().get_llm_provider(model)
        return str(found[1]), str(found[0])
    except Exception:
        return "", model


def _listed(provider: str, name: str) -> bool:
    """Whether the price list has both prices for this model. LiteLLM's own lookup answers 0 for
    some models it does not know, so this looks in the list itself."""
    for key in (f"{provider}/{name}", name):
        entry = litellm().model_cost.get(key) or {}
        prices = [entry.get("input_cost_per_token"), entry.get("output_cost_per_token")]
        if not provider or not str(entry.get("litellm_provider") or "").startswith(provider):
            continue
        if all(isinstance(p, int | float) for p in prices) and (
            any(prices) or name.endswith(":free")
        ):
            return True
    return False


def known(connection: Connection) -> bool:
    provider, name = _split(connection.model)
    if provider in _LOCAL:
        return True
    # The provider's address can also be changed for the whole server, as LiteLLM reads it.
    moved = (f"{provider.upper()}_API_BASE", f"{provider.upper()}_BASE_URL")
    if connection.api_base or provider.startswith("azure") or any(map(os.environ.get, moved)):
        return False
    return _listed(provider, name)


def cost(connection: Connection, prompt: int, completion: int, usage: Any = None) -> float | None:
    """US dollars for these tokens. ``usage`` is the provider's own count, which also says what
    was cached and is billed at another price."""
    if not known(connection):
        return None
    provider, name = _split(connection.model)
    if provider in _LOCAL:
        return 0.0
    try:
        parts = litellm().cost_per_token(
            model=name,
            custom_llm_provider=provider,
            prompt_tokens=prompt,
            completion_tokens=completion,
            usage_object=usage,
        )
    except Exception:
        return None
    return float(sum(parts))
