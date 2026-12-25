# 0026 — Several AI providers, one place that chooses, and a budget that holds

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0004 (LiteLLM), ADR 0005 (hybrid diagnosis)

## Context
KubeiQ had one model: saved in Settings, or set in the environment. One model for everything means
paying a strong model to shorten a log, and no answer at all when its provider is down. The daily
token budget was checked before a call and counted after it, so work running at the same moment
could pass it together, and nobody could see what a day cost.

## Decision

### Connections
1. **A connection is a provider, an endpoint, a model and a key** (`ai_connections`, up to 20). The
   choices between them are one document in `app_settings`. The model from the environment is a
   connection too, "Server environment": it can be tested and chosen, not edited or read. The model
   saved before the upgrade becomes a connection and the default, with its key as it was encrypted.
2. **The first saved connection becomes the default only if there is no other model.** With one in
   the environment, an admin chooses. The default cannot be removed while others are left; removing
   a connection that had work gives that work back to the default.
3. **Keys are write-only.** Answers carry `api_key_set` and the last four characters, and those only
   for a key long enough that they give nothing away. A provider's error is cleaned of the exact key
   as well as of everything that looks like one, a refused form is not repeated in the 422 answer,
   and errors are raised without the original exception, which can hold the request.
4. **A saved key belongs to its provider and endpoint.** Changing either, also when only testing,
   needs the key again. Otherwise anyone who may edit a connection could have the key sent to a
   server of theirs. For the same reason keys in the server's environment (`OPENAI_API_KEY`, ...)
   are not sent to an endpoint typed in Settings, which LiteLLM does by itself.

### Endpoints
5. **An endpoint may be inside your network**, unlike a webhook (`notifications/channels.py`).
   Ollama, vLLM and company gateways live on `localhost` and private addresses; blocking them would
   end local models, and asking for a switch would only add a step everyone clicks through. Only
   admins can set one, and only in person: API tokens cannot (ADR 0018).
6. **What is refused:** anything but http and https, cloud metadata and link-local addresses, multicast,
   and an address with credentials, a query or a fragment. It is checked when saving, when testing
   and before every call, on the addresses the name resolves to.
7. **Redirects are not followed.** LiteLLM's clients follow them, with the key in the header, to
   addresses nobody checked, and put the answer of the target into the error text. Saved connections
   get a client that does not. What an endpoint that is not an AI model answered is not shown.
8. The environment's endpoint is the operator's own configuration and is not checked. As with
   webhooks, a name that resolves differently between the check and the call is not caught.

### Which model does what
9. **`settings/ai.py: Choices.pick` is the only place that decides**, by the kind of task. Features
   say what they do (`Task`) and get a client from `agent/routing.py`. Two choices are enough:
   - *Investigations*: investigations, Watch, chat, the assistant and security fixes. They call tools
     or write a command somebody will run.
   - *Simple work*: log analysis, the security summary and sentences in alerts. They read text that
     was already collected.

   Unset means the default. One choice per feature would be nine selects nobody can judge.
10. **Falling back to the default is optional and off.** It sends the same cluster data to another
    provider, and that is an admin's decision. It happens for failures of the connection (key, model
    name, rate limit, credit, timeout, unreachable, 5xx, question too long), never for a refused
    question or a used-up budget: another try elsewhere does not fix those.
11. **It is never silent.** Every result stores the model that answered and whether it stood in, and
    the app, alerts and usage say so. The chosen model gets no retries when a fallback exists, and
    one piece of work that has fallen back stays with the default instead of waiting again.

### What it costs
12. **Prices come from the list inside the installed LiteLLM**, never downloaded at run time, so
    KubeiQ still makes no outside call of its own. A price is known when a model is called by its own
    name at its provider's own address. Behind a proxy, at a custom endpoint and for an Azure
    deployment the name says nothing about the model, so the price is *not known*, and that is what
    is shown. Ollama is free. LiteLLM's own function answers 0 for some models it does not know;
    KubeiQ looks in the list itself.
13. **Usage is kept per day, connection, model and kind of task**, and per investigation. Days from
    before the upgrade show their tokens with no known price. When an endpoint reports no usage, the
    tokens are estimated from the text, so it cannot run outside the budget.

### The budget
14. **Every call first sets its share aside** (`agent/budget.py`): the size of the question plus room
    for an answer, in the database, under a lock on the day's row. Two investigations cannot both see
    the last free tokens. When the call ends, the real use replaces the share; when it fails, the
    share is given back; when KubeiQ stops in between, it expires. This is inside
    `LiteLLMClient.complete`, the only place that calls a model, so fallbacks, connection tests, alerts
    and Watch are included.
15. **The budget can be in tokens, in US dollars, or both.** Money only counts what has a known price,
    so a money budget alone is refused while a connection in use has none. Should a price become
    unknown later, that connection is stopped rather than left uncounted.

### Sentences in alerts
16. **An option in Notifications, off by default.** Up to five alerts per round get one sentence from
    the simple-work model. All of them share eight seconds; whatever is not there by then is left
    out, and the alert goes out as before. The evidence is masked, the answer is checked against a
    schema, cut to 200 characters and escaped with the rest of the alert. A sentence with a link, a
    command, a mention or markup is dropped: logs can contain instructions for a model, and an alert
    is the last place to pass them on. The sentence is marked "AI:".

## Consequences
- `PUT /settings/ai` now takes choices only. The old body with a provider and key is refused, not
  half applied.
- An install that saved a custom endpoint in Settings but kept its key only in the server's
  environment must enter the key in the connection once.
- A call can pass a budget by the part of its answer that is longer than the room set aside. A call
  that failed or was cut off is not counted, because the provider does not say what it used.
- Costs are estimates from list prices: no discounts, no taxes, and only as new as the installed
  LiteLLM. A gateway that reports its own cost could be read later.
- Every new table has `org_id`, so keys and choices per organization (Enterprise) can follow.
