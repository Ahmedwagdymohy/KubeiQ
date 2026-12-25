"""Which model does what, what happens when it fails, what it costs and where the day's caps
stop it."""

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from kubeiq.agent import budget, log_analysis, prices, service
from kubeiq.agent.budget import Spend
from kubeiq.agent.connection import Connection, Task
from kubeiq.agent.llm import LiteLLMClient, LLMError
from kubeiq.agent.routing import get_llm
from kubeiq.collectors.models import EvidenceBundle
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import ModelHold
from kubeiq.db.session import get_sessionmaker
from kubeiq.settings.ai import SIMPLE, Choices
from tests.fake_models import FakeModels, error, models, response
from tests.test_agent import ANSWER, FakeTools, unclear_bundle
from tests.test_ai_connections import AI, ROWS, add
from tests.test_chat import INCIDENT
from tests.test_investigations import client as doctor
from tests.test_investigations import fake_diagnose, wait_finished

__all__ = ["doctor", "models"]  # the fixtures

STRONG = {"name": "Strong", "provider": "openai", "model": "gpt-4.1", "api_key": "sk-strong-0001"}
CHEAP = {"name": "Cheap", "provider": "openai", "model": "gpt-4.1-mini", "api_key": "sk-cheap-02"}
STRONG_NAME, CHEAP_NAME = "openai/gpt-4.1", "openai/gpt-4.1-mini"
ASK = [{"role": "user", "content": "hi"}]


def choices(**kwargs: Any) -> Choices:
    return Choices(max_incidents=3, max_steps=6, daily_tokens=0, daily_cost=0, **kwargs)


def set_up(client: TestClient, **choice: Any) -> tuple[str, str]:
    """Strong is the default, Cheap does the simple work."""
    strong, cheap = add(client, STRONG)["id"], add(client, CHEAP)["id"]
    body = {"default_id": strong, "simple_id": cheap, **choice}
    saved = client.put(AI, json=body)
    assert saved.status_code == 200, saved.text
    return strong, cheap


def ask(task: Task, times: int = 1) -> list[Any]:
    """Ask the model chosen for ``task``, ``times`` at the same moment, as separate features
    would: each with its own client."""

    async def run() -> list[Any]:
        async with get_sessionmaker()() as session:
            clients = [await get_llm(session, get_settings(), task) for _ in range(times)]
        assert all(clients)
        return await asyncio.gather(
            *(c.complete(ASK) for c in clients if c), return_exceptions=True
        )

    return asyncio.run(run())


def held() -> int:
    async def run() -> int:
        async with get_sessionmaker()() as session:
            return int(await session.scalar(select(func.count()).select_from(ModelHold)) or 0)

    return asyncio.run(run())


# Choosing


def test_the_choice_is_by_kind_of_task() -> None:
    every = {"a", "b", "c", "environment"}
    picked = choices(default_id="a", investigation_id="b", simple_id="c", fallback=True)
    for task in Task:
        expected = "c" if task in SIMPLE else "b"
        assert picked.pick(task, every) == (expected, "a")
    assert SIMPLE == {Task.LOGS, Task.SECURITY_SUMMARY, Task.ALERT}
    # Nothing chosen, or a connection that is gone: the default, which needs no fallback.
    unset = choices(default_id="a", simple_id="gone", fallback=True)
    assert {unset.pick(task, every) for task in Task} == {("a", None)}
    assert choices(default_id="gone").pick(Task.CHAT, every) == ("environment", None)
    assert choices(default_id="gone").pick(Task.CHAT, {"b"}) == (None, None)
    assert choices(enabled=False, default_id="a").pick(Task.CHAT, every) == (None, None)
    alone = choices(default_id="a", simple_id="c")
    assert alone.pick(Task.LOGS, every) == ("c", None)  # the fallback is off until turned on


# Falling back


@pytest.mark.parametrize(
    "kind",
    [
        "Timeout",
        "APIConnectionError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "AuthenticationError",
        "NotFoundError",
        "ContextWindowExceededError",
    ],
)
def test_the_default_answers_when_the_chosen_one_is_down(
    client: TestClient, models: FakeModels, kind: str
) -> None:
    set_up(client, fallback=True)
    models.answers[CHEAP_NAME] = failure(kind)
    [reply] = ask(Task.LOGS)
    assert reply.model == STRONG_NAME and reply.fell_back is True
    assert models.models == [CHEAP_NAME, STRONG_NAME]
    assert models.calls[0]["num_retries"] == 0  # the fallback is the second try
    assert [c["api_key"] for c in models.calls] == ["sk-cheap-02", "sk-strong-0001"]
    report = client.get(f"{AI}/usage").json()
    assert [(c["name"], c["calls"], c["fallbacks"]) for c in report["connections"]] == [
        ("Strong", 1, 1)
    ]


def failure(kind: str) -> Exception:
    return error(kind, "it failed")


@pytest.mark.parametrize("kind", ["BadRequestError", "ContentPolicyViolationError"])
def test_a_refused_question_is_not_asked_again_elsewhere(
    client: TestClient, models: FakeModels, kind: str
) -> None:
    set_up(client, fallback=True)
    models.answers[CHEAP_NAME] = failure(kind)
    [failed] = ask(Task.LOGS)
    assert isinstance(failed, LLMError) and models.models == [CHEAP_NAME]


def test_no_fallback_unless_it_is_turned_on(client: TestClient, models: FakeModels) -> None:
    set_up(client)
    models.answers[CHEAP_NAME] = failure("Timeout")
    [failed] = ask(Task.LOGS)
    assert isinstance(failed, LLMError) and models.models == [CHEAP_NAME]
    assert models.calls[0]["num_retries"] == get_settings().llm_max_retries


def test_when_both_fail_the_error_says_both(client: TestClient, models: FakeModels) -> None:
    set_up(client, fallback=True)
    models.answers |= {CHEAP_NAME: failure("Timeout"), STRONG_NAME: failure("RateLimitError")}
    [failed] = ask(Task.LOGS)
    assert "did not answer in time" in str(failed) and "rate limit" in str(failed)
    assert "litellm" not in str(failed) and "Error" not in str(failed)


async def test_one_broken_model_is_waited_for_once(models: FakeModels) -> None:
    """Several incidents share a client; both must fall back, and the next step goes straight to
    the default."""
    cheap = Connection("c", "Cheap", CHEAP_NAME)
    client = LiteLLMClient(Settings(), cheap, Task.CHAT, Connection("s", "Strong", STRONG_NAME))
    models.answers[CHEAP_NAME] = failure("Timeout")
    models.delay[CHEAP_NAME] = 0.02
    both = await asyncio.gather(client.complete(ASK), client.complete(ASK))
    assert [r.fell_back for r in both] == [True, True]
    await client.complete(ASK)
    assert models.models.count(CHEAP_NAME) == 2 and models.models[-1] == STRONG_NAME


# Prices


def test_prices_are_known_or_said_to_be_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def cost(model: str, **kwargs: Any) -> float | None:
        return prices.cost(Connection("c", "C", model, **kwargs), 100_000, 10_000)

    assert cost("openai/gpt-4.1") == cost("gpt-4.1") == pytest.approx(0.28)
    assert cost("gemini/gemini-2.5-pro") is not None
    assert cost("bedrock/anthropic.claude-sonnet-4-20250514-v1:0") == pytest.approx(0.45)
    assert cost("ollama/anything", api_base="http://127.0.0.1:11434") == 0
    # An alias behind a gateway, an Azure deployment's name, a model nobody listed.
    assert cost("openai/gpt-4.1", api_base="https://proxy.example.com") is None
    assert cost("azure/gpt-4.1", api_base="https://x.openai.azure.com") is None
    assert cost("openai/my-alias") is None
    assert cost("openrouter/nobody/unlisted-model") is None  # LiteLLM itself says 0 here
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example.com")
    assert cost("openai/gpt-4.1") is None


# The caps


def test_two_investigations_cannot_pass_the_cap_together(
    client: TestClient, models: FakeModels
) -> None:
    """Each fits on its own. Checking first and counting afterwards would let all of them in."""
    set_up(client, daily_tokens=1500)
    models.answers[STRONG_NAME] = lambda _: response(prompt=700, completion=300)
    models.delay[STRONG_NAME] = 0.1
    replies = ask(Task.INVESTIGATION, times=5)
    refused = [r for r in replies if isinstance(r, LLMError)]
    assert len(refused) == 4 and "model budget" in str(refused[0])
    assert len(models.calls) == 1
    assert client.get(AI).json()["tokens_today"] == 1000 and held() == 0
    # The next day's worth is not there either, for anything that calls a model.
    for task in Task:
        [failed] = ask(task)
        assert isinstance(failed, LLMError), task
    test = client.post(f"{ROWS}/environment/test").json()
    assert test["ok"] is False and "budget" in test["message"]
    assert len(models.calls) == 1


def test_calls_that_end_together_are_all_counted(client: TestClient, models: FakeModels) -> None:
    set_up(client)
    ask(Task.INVESTIGATION, times=12)
    today = client.get(f"{AI}/usage").json()["today"]
    assert (today["calls"], today["tokens"]) == (12, 12 * 120)
    assert today["cost"] == pytest.approx(12 * (100 * 2e-6 + 20 * 8e-6))


def test_a_failed_call_gives_its_share_back(client: TestClient, models: FakeModels) -> None:
    set_up(client, daily_tokens=1500)
    models.answers[STRONG_NAME] = failure("Timeout")
    for _ in range(3):
        [failed] = ask(Task.INVESTIGATION)
        assert "in time" in str(failed)
    assert held() == 0 and client.get(AI).json()["tokens_today"] == 0

    async def cancelled() -> None:
        async with get_sessionmaker()() as session:
            llm = await get_llm(session, get_settings(), Task.INVESTIGATION)
        assert llm is not None
        models.delay[STRONG_NAME] = 5
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(llm.complete(ASK), 0.5)

    asyncio.run(cancelled())
    assert held() == 0


def test_the_fallback_stays_within_the_cap(client: TestClient, models: FakeModels) -> None:
    set_up(client, fallback=True, daily_tokens=1100)
    models.answers[CHEAP_NAME] = failure("RateLimitError")
    assert ask(Task.LOGS)[0].fell_back is True
    [failed] = ask(Task.LOGS)
    assert "budget" in str(failed)
    # Out of budget is not a reason to ask somewhere else.
    assert models.models == [CHEAP_NAME, STRONG_NAME]


def test_a_call_cut_off_by_a_restart_does_not_hold_the_budget(client: TestClient) -> None:
    async def run() -> None:
        capped = Settings(llm_daily_tokens=1000)
        assert await budget.hold(capped, 900, None, lasts=-1)  # already over
        assert await budget.hold(capped, 900, None, lasts=60)
        with pytest.raises(budget.BudgetError):
            await budget.hold(capped, 900, None, lasts=60)

    asyncio.run(run())


def test_a_cap_in_money(client: TestClient, models: FakeModels) -> None:
    set_up(client, daily_cost=0.02)
    models.answers[STRONG_NAME] = lambda _: response(prompt=1000, completion=1000)  # $0.01
    assert not isinstance(ask(Task.CHAT)[0], Exception)
    ai = client.get(AI).json()
    assert ai["cost_today"] == pytest.approx(0.01) and ai["unpriced_today"] == 0
    # $0.01 is left, and an answer is set aside at $0.008: one of two fits.
    assert sum(isinstance(r, LLMError) for r in ask(Task.CHAT, times=2)) == 1
    [failed] = ask(Task.LOGS)  # cheaper, but the day is used up for everyone
    assert "budget is used up" in str(failed)


def test_money_cannot_cap_what_has_no_price(client: TestClient, models: FakeModels) -> None:
    strong, _ = set_up(client)
    alias = {"name": "Proxy", "provider": "custom", "model": "a", "api_base": "http://127.0.0.1:1"}
    proxy = add(client, alias)["id"]
    body = {"default_id": strong, "simple_id": proxy, "daily_cost": 5}
    refused = client.put(AI, json=body)
    assert refused.status_code == 422 and "price of Proxy is not known" in refused.json()["detail"]
    assert client.put(AI, json={**body, "daily_tokens": 5000}).status_code == 200
    assert not isinstance(ask(Task.LOGS)[0], Exception)
    ai = client.get(AI).json()
    assert ai["unpriced_today"] == 120 and ai["cost_today"] == 0

    # A connection whose price stops being known later is refused, not let through uncounted.
    client.put(AI, json={"default_id": strong, "daily_cost": 5})
    strong_now = {**STRONG, "model": "my-own-tune"}
    assert client.put(f"{ROWS}/{strong}", json=strong_now).status_code == 200
    [failed] = ask(Task.CHAT)
    assert "price of this model is not known" in str(failed)


def test_an_endpoint_that_does_not_count_is_counted_here(
    client: TestClient, models: FakeModels
) -> None:
    set_up(client)
    models.answers[STRONG_NAME] = response("a" * 300, prompt=0, completion=0)
    ask(Task.CHAT)
    today = client.get(f"{AI}/usage").json()["today"]
    assert today["tokens"] > 100 and today["unpriced_tokens"] == today["tokens"]


# What the results and Settings say


def test_usage_is_split_by_day_connection_and_task(client: TestClient, models: FakeModels) -> None:
    set_up(client)
    ask(Task.WATCH)
    ask(Task.LOGS)
    ask(Task.LOGS)

    async def earlier() -> None:  # a connection that no longer exists
        await budget.settle(None, Spend(Connection("x", "Old", "a/b"), Task.CHAT, 10, 5, None))

    asyncio.run(earlier())
    report = client.get(f"{AI}/usage").json()
    assert {t["task"]: t["calls"] for t in report["tasks"]} == {"watch": 1, "logs": 2, "chat": 1}
    by_name = {c["name"]: c for c in report["connections"]}
    assert (by_name["Cheap"]["tokens"], by_name["Old"]["unpriced_tokens"]) == (240, 15)
    assert by_name["Cheap"]["cost"] < by_name["Strong"]["cost"]
    [day] = report["days"]
    assert day["tokens"] == report["today"]["tokens"] == 375
    assert client.get(f"{AI}/usage?days=0").status_code == 422


def _unclear(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_collect(*args: Any, **kwargs: Any) -> EvidenceBundle:
        return unclear_bundle()

    async def nothing(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(service, "collect_evidence", fake_collect)
    monkeypatch.setattr(service, "AgentTools", lambda api: FakeTools())
    monkeypatch.setattr("kubeiq.changes.service.ChangeFinder.find", nothing)


def _investigate(client: TestClient) -> dict[str, Any]:
    body = {"cluster_id": "kubeconfig:up", "namespace": "shop"}
    started = client.post("/api/v1/investigations", json=body).json()
    return wait_finished(client, started["id"])


def test_an_investigation_says_which_model_answered_and_what_it_cost(
    doctor: TestClient, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unclear(monkeypatch)
    strong, cheap = add(doctor, STRONG)["id"], add(doctor, CHEAP)["id"]
    doctor.put(AI, json={"default_id": strong, "investigation_id": cheap, "fallback": True})
    models.answers |= {CHEAP_NAME: json.dumps(ANSWER), STRONG_NAME: json.dumps(ANSWER)}

    done = _investigate(doctor)
    [diagnosis] = done["report"]["diagnoses"]
    assert (diagnosis["model"], diagnosis["fell_back"]) == (CHEAP_NAME, False)
    assert done["llm_model"] == CHEAP_NAME and done["tokens"] == 120

    models.answers[CHEAP_NAME] = failure("ServiceUnavailableError")
    done = _investigate(doctor)
    [diagnosis] = done["report"]["diagnoses"]
    assert diagnosis["source"] == "ai"
    assert (diagnosis["model"], diagnosis["fell_back"]) == (STRONG_NAME, True)
    assert done["llm_model"] == STRONG_NAME

    latest, first = doctor.get(f"{AI}/usage").json()["investigations"]
    assert latest["id"] == done["id"] and latest["model"] == STRONG_NAME
    assert latest["cost"] == pytest.approx(100 * 2e-6 + 20 * 8e-6)
    assert first["cost"] == pytest.approx(100 * 4e-7 + 20 * 1.6e-6)


def test_two_running_investigations_share_the_cap(
    doctor: TestClient, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the second one keeps the rules' result and says why."""
    _unclear(monkeypatch)
    strong = add(doctor, STRONG)["id"]
    # Room for one investigation's question and answer, not for two at once.
    doctor.put(AI, json={"default_id": strong, "daily_tokens": 5000})
    models.answers[STRONG_NAME] = lambda _: response(json.dumps(ANSWER), 3000, 500)
    models.delay[STRONG_NAME] = 0.5
    body = {"cluster_id": "kubeconfig:up", "namespace": "shop"}
    ids = [doctor.post("/api/v1/investigations", json=body).json()["id"] for _ in range(2)]
    found = [wait_finished(doctor, i)["report"]["diagnoses"][0] for i in ids]
    assert sorted(d["source"] for d in found) == ["ai", "rules"]
    assert "model budget" in next(d["note"] for d in found if d["source"] == "rules")
    assert len(models.calls) == 1 and doctor.get(AI).json()["tokens_today"] == 3500


def test_log_analysis_uses_the_simple_model_and_says_when_it_did_not(
    client: TestClient, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_up(client, fallback=True)
    monkeypatch.setattr(log_analysis, "context", lambda *a: ("app", ["ok"], {}))
    monkeypatch.setattr("kubeiq.clusters.registry.ClusterRegistry.api_client", lambda *a, **k: None)
    answer = json.dumps({"summary": "fine", "status": "healthy"})
    models.answers |= {CHEAP_NAME: answer, STRONG_NAME: answer}
    body = {"cluster_id": "c", "namespace": "shop", "pod": "web"}
    result = client.post("/api/v1/ai/logs/analyze", json=body).json()
    assert (result["model"], result["fell_back"]) == (CHEAP_NAME, False)
    models.answers[CHEAP_NAME] = failure("APIConnectionError")
    result = client.post("/api/v1/ai/logs/analyze", json=body).json()
    assert (result["model"], result["fell_back"]) == (STRONG_NAME, True)


def test_a_chat_answer_keeps_which_model_gave_it(
    doctor: TestClient, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kubeiq.investigations.runner.diagnose", fake_diagnose())
    done = _investigate(doctor)
    strong, cheap = add(doctor, STRONG)["id"], add(doctor, CHEAP)["id"]
    doctor.put(AI, json={"default_id": strong, "investigation_id": cheap, "fallback": True})
    models.answers |= {CHEAP_NAME: failure("Timeout"), STRONG_NAME: "Set DATABASE_URL"}
    path = f"/api/v1/investigations/{done['id']}/chat"
    question = {"incident_id": INCIDENT, "message": "why?"}
    assert doctor.post(path, json=question).status_code == 200
    asked, answered = doctor.get(path, params={"incident_id": INCIDENT}).json()["messages"]
    assert (asked["model"], asked["fell_back"]) == (None, False)
    assert (answered["model"], answered["fell_back"]) == (STRONG_NAME, True)
