"""One window of a load test, as a process of its own: python load_window.py <plan as JSON>.

It works on the database that all windows share. The models are pretend ones, no request leaves.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from app.database.models import Task
from app.database.session import create_agentos_engine, create_session_factory
from app.evaluation.simulate import Act, ScriptedProvider
from app.inference.base import InferenceError
from app.inference.config import InferenceConfig
from app.inference.schemas.capability import BudgetPolicy
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceResponse
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.security import data_policy
from app.security.data_policy import DataClass

FLAKY = [Act.ANSWER, Act.OVERLOADED, Act.ANSWER, Act.BREAKS_OFF, Act.MALFORMED, Act.ANSWER]


class Echo(ScriptedProvider):
    """Says back what it was asked, so that an answer in the wrong window is seen."""

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.answer = f"echo {request.messages[-1].content}"
        await asyncio.sleep(0.005)
        return await super().generate(request)


def main(plan: dict[str, object]) -> dict[str, object]:
    data_policy.UNCLASSIFIED = DataClass.PUBLIC  # As in all tests that are not about this rule.
    engine = create_agentos_engine(cli_database=Path(str(plan["database"])))
    acts = [Act(name) for name in plan.get("acts", FLAKY)]
    providers = {
        "groq": Echo("groq", ["a-70b"], acts=acts),
        "gemini": Echo("gemini", ["b-70b"], acts=[Act(plan.get("second", "answer"))]),
    }
    done: list[str] = []
    failed: list[str] = []
    wrong: list[str] = []
    with create_session_factory(engine)() as db:
        config = InferenceConfig()  # Its own limits for a day are not what is tested here.
        paid = config.paid_api_usage.model_copy(update={"daily_request_limit": 100_000})
        config = config.model_copy(update={"paid_api_usage": paid})
        pool = InferenceWorkerPool(db, providers, config=config)
        for number in range(int(str(plan["jobs"]))):
            words = f"{plan['name']} job {number}"
            task = Task(
                project_id=str(plan["project"]), name=words, description=words,
                role_required="general_inference_worker", status="READY",
            )  # fmt: skip
            db.add(task)
            db.commit()
            need = RoutingRequirement(
                task_id=task.id, project_id=str(plan["project"]),
                task_type="general_reasoning", budget_policy=BudgetPolicy.FREE_ONLY,
            )  # fmt: skip
            try:
                said, _plan = asyncio.run(pool.execute_routed(
                    requirement=need, messages=[ChatMessage(role="user", content=words)]
                ))  # fmt: skip
            except (InferenceError, NoEligibleModelError) as exc:
                failed.append(f"{type(exc).__name__}: {exc}")
                continue
            (done if said.content == f"echo {words}" else wrong).append(said.content)
            print("x", file=sys.stderr, flush=True)  # So that a test can stop it in the middle.
    engine.dispose()
    asked = {name: len(item.got) for name, item in providers.items()}
    return {"done": len(done), "failed": failed, "wrong": wrong, "asked": asked}


if __name__ == "__main__":
    print(json.dumps(main(json.loads(sys.argv[1]))))
