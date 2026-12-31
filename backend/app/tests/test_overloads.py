"""An overloaded model is not asked three times, and a job is not lost for that either."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy.orm import Session

from app.evaluation.simulate import Act, ScriptedProvider
from app.inference.base import InferenceError
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import BudgetPolicy
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool

BUSY, WELL = Act.OVERLOADED, Act.ANSWER
FIVE = ("groq", "gemini", "cloudflare", "nvidia_nim", "sambanova")


def ask(db: Session, acts: dict[str, list[Act]]) -> tuple[str, dict[str, int]]:
    """Who answered, and how often each one was asked."""
    registry = InferenceModelRegistry(db)
    providers = {
        name: ScriptedProvider(name, [f"{name}-70b"], acts=does) for name, does in acts.items()
    }
    for name, provider in providers.items():
        registry.upsert_model(provider.profile(f"{name}-70b"))
    known = [registry.get_model(f"{name}-70b", provider_type=name) for name in acts]
    approve_models(db, known, terms_url="https://example.com")
    said, _plan = asyncio.run(InferenceWorkerPool(db, providers).execute_routed(
        requirement=RoutingRequirement(
            task_type="general_reasoning", budget_policy=BudgetPolicy.FREE_ONLY
        ),
        messages=[ChatMessage(role="user", content="hello")],
    ))  # fmt: skip
    return said.provider_type, {name: len(item.got) for name, item in providers.items()}


@pytest.mark.parametrize("well", FIVE)
def test_the_one_that_is_free_is_found_whoever_it_is(well: str, production_db: Session) -> None:
    """Three refusals used up all tries, and the two healthy ones were never asked."""
    acts = {name: [WELL if name == well else BUSY] for name in FIVE}
    who, asked = ask(production_db, acts)
    assert who == well and all(count <= 1 for count in asked.values()), asked


@pytest.mark.parametrize("other", [Act.LIMIT_DAY, Act.LIMIT_MINUTE, Act.KEY_REFUSED])
def test_a_short_overload_does_not_lose_the_job(other: Act, production_db: Session) -> None:
    who, asked = ask(production_db, {"gemini": [BUSY, WELL], "groq": [other]})
    assert who == "gemini" and asked["gemini"] == 2, asked


def test_alone_it_is_asked_once_more(production_db: Session) -> None:
    assert ask(production_db, {"gemini": [BUSY, WELL]}) == ("gemini", {"gemini": 2})


def test_if_all_are_overloaded_nobody_is_asked_again_and_again(production_db: Session) -> None:
    with pytest.raises(InferenceError, match="overloaded"):
        ask(production_db, dict.fromkeys(FIVE, [BUSY]))
