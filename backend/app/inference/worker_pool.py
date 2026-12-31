"""Bounded inference worker pool coordinating router, semaphores, retries, and fallback."""

from __future__ import annotations

import asyncio
import json
import random
import re
from collections.abc import Iterable
from contextlib import suppress

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.photo_notes import has_photo_notes, top_of
from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.core.switched_off import is_off
from app.database.models import RoutingDecision, Task, TaskStatus
from app.here import as_said_here
from app.inference.base import InferenceError, InferenceProvider, RunsWhere
from app.inference.budget_manager import BudgetManager
from app.inference.capacity import PLACES
from app.inference.config import InferenceConfig
from app.inference.context_manager import ContextManager
from app.inference.failures import (
    KEY_REFUSED,
    ODD_ANSWER,
    TIMEOUT,
    UNREACHABLE,
    concerns_one_model,
    odd_answer,
    transport_failure,
)
from app.inference.free_models import may_see, senior_models, withdraw_approvals
from app.inference.limit_times import day_is_over_in, until_the_next_day
from app.inference.patience import LONG_ANSWER, worth_waiting
from app.inference.provider_health import note_answer, note_failure
from app.inference.queue import InferenceQueue
from app.inference.rate_limiter import (
    LONGEST_PAUSE,
    NOT_REACHED,
    NOT_REACHED_SECONDS,
    NOT_THERE,
    NOT_THERE_SECONDS,
    ODD,
    ODD_SECONDS,
    UPSTREAM,
    RateLimiter,
)
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, RoutePlan
from app.inference.schemas.capability import CostClassification
from app.inference.schemas.model import ModelProfileInfo, WorkerStatus
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceErrorInfo, InferenceResponse
from app.inference.usage_tracker import UsageTracker
from app.observability.logger import log_event
from app.security.data_policy import (
    DataClass,
    Decision,
    Trust,
    class_of_project,
    is_stricter,
    may_get,
    may_get_words,
    note_refusal,
    trust_of_model,
)
from app.security.private_work import (
    drawing_may_go,
    may_have_files,
    photos_may_go,
    stays_here,
    was_named,
)
from app.security.project_settings import is_local_only, project_policy_with_status
from app.security.redaction import SecretRedactor
from app.security.reports import WHY_REPORT, repeats_a_report, who_may_not_hear

_FREE = frozenset({CostClassification.FREE_LOCAL, CostClassification.FREE_TIER_VERIFIED})
RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})
# The account or key is the problem, so every model of that provider would fail the same way.
PROVIDER_WIDE_STATUS_CODES = frozenset({401, 402, 403})
PROVIDER_WIDE_ERROR_CODES = frozenset(
    {
        "authentication_failed",
        "billing_required",
        "invalid_api_key",
        "invalid_credentials",
        "invalid_key",
        "missing_api_key",
        "quota_exhausted",
        "sdk_missing",
    }
)
PERMANENT_ERROR_CODES = PROVIDER_WIDE_ERROR_CODES | {
    "insufficient_memory",
    "model_not_found",
    "policy_denied",
    "prompt_too_large",
}


def is_provider_wide_failure(info: InferenceErrorInfo) -> bool:
    return (
        info.quota_exhausted
        or info.status_code in PROVIDER_WIDE_STATUS_CODES
        or info.code.lower() in PROVIDER_WIDE_ERROR_CODES
    )


def is_refused(info: InferenceErrorInfo) -> bool:
    """The key or the account is not accepted. Google says so with HTTP 400."""
    return info.status_code in PROVIDER_WIDE_STATUS_CODES or info.code == KEY_REFUSED


MAX_RETRY_AFTER_SECONDS = 2.0
# After the time of a request, for a package that ends it by itself with a better message.
GRACE_SECONDS = 5.0


def is_overloaded(info: InferenceErrorInfo) -> bool:
    """The provider has too much to do or is not there, which is common and soon over."""
    return not info.rate_limited and (
        info.code in {TIMEOUT, UNREACHABLE} or (info.status_code or 0) >= 500
    )


def is_in_trouble(info: InferenceErrorInfo) -> bool:
    """Overloaded, not there, or what it sent is no answer. A later try can be fine."""
    return is_overloaded(info) or info.code == ODD_ANSWER


OVERLOADED = frozenset({503, 529})  # Too much to do, which lasts for minutes and not for seconds.


def is_retryable(info: InferenceErrorInfo) -> bool:
    """Retry only failures that can pass by themselves; a permanent signal always wins."""
    if is_provider_wide_failure(info) or info.code.lower() in PERMANENT_ERROR_CODES:
        return False
    if info.status_code is not None and info.status_code not in RETRYABLE_STATUS_CODES:
        return False
    return info.retryable or info.rate_limited


# A limit of the day is not over in half a minute.
# OpenRouter passes a model on to others. If one of them is full, the account is not.
_FULL_THERE = re.compile(r"temporarily rate-limited upstream", re.I)
_FOR_TODAY = re.compile(r"\bdaily\b|\bper[ _-]?day\b|PerDay", re.I)
# Cloudflare counts one allocation for all models of an account, OpenRouter one for all free ones.
_FOR_ALL_MODELS = re.compile(r"daily free allocation|free-models-per-day", re.I)
MOST_REFUSALS = 8  # Requests in all, also those that were refused at once.
LOCAL_TIME = 150.0  # Seconds, for one job among up to four at the same time.
MEMORY_PAUSE = 300.0  # Seconds. An agent that took the memory works for minutes.
TROUBLE_OF_ALL = 2  # So many models of one provider that hang or are overloaded: ask others first.


# Tokens of one answer where a free plan has no tight limit per minute. All others are held to what
# Groq allows, and a page with its script, or ten tests, was cut off there again and again. A senior
# wrote them then.
ROOMY = {"gemini": 12_000}


def _room_for(requirement: RoutingRequirement, model: ModelProfileInfo | None) -> int:
    wanted = requirement.max_output_tokens
    if model is None:
        return wanted
    if requirement.whole_files and model.provider_type in ROOMY:
        if model.cost_classification == CostClassification.FREE_TIER_VERIFIED:
            wanted = max(wanted, ROOMY[model.provider_type])
    return min(wanted, model.max_output or wanted)


def _time_for(requirement: RoutingRequirement, model_id: str) -> float:
    """The local model that the person has named reads 4,000 tokens in 40 seconds, not in one."""
    if model_id == get_settings().local_model:
        return max(requirement.timeout_seconds, LOCAL_TIME)
    return requirement.timeout_seconds


def _since(begun: float | None, now: float) -> float | None:
    return None if begun is None else now - begun


def _all_of(messages: list[ChatMessage]) -> str:
    return "\n".join(message.content for message in messages)


NOT_WANTED = "You did not want {} to get files of this project."


class NoEligibleModelError(RuntimeError):
    """Raised when no inference model satisfies task requirements and policies."""

    def __init__(
        self,
        message: str,
        route_plan: RoutePlan | None = None,
        *,
        escalate_to_coding_agent: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.route_plan = route_plan
        self.escalate_to_coding_agent = (
            escalate_to_coding_agent
            if escalate_to_coding_agent is not None
            else bool(route_plan and route_plan.escalate_to_coding_agent)
        )


def _cleaned(text: str) -> str:
    """In JSON a line break is a backslash and an n, and a key behind it was not found."""
    clean = SecretRedactor()
    if text[:1] in {"{", "["}:
        with suppress(ValueError, RecursionError):
            held = json.loads(text)
            tidy = clean.redact_value(held)
            if tidy != held:
                return json.dumps(tidy, ensure_ascii=False)
    return clean.redact_text(text)


def _without_secrets(request: InferenceRequest) -> InferenceRequest:
    """The last look before a text leaves, whoever has written it and whatever its role is.

    Every caller cleans its own texts. One that forgets it is found out here, and not by a stranger.
    """
    messages = [
        message if (text := _cleaned(message.content)) == message.content
        else message.model_copy(update={"content": text})
        for message in request.messages
    ]  # fmt: skip
    if messages == request.messages:
        return request
    log_event("secret_left_out", component="inference", fields={"request": request.request_id})
    return request.model_copy(update={"messages": messages})


class InferenceWorkerPool:
    project_id = "default"  # Whose switches hold for a request that names no project.

    def __init__(
        self,
        db: Session,
        adapters: dict[str, InferenceProvider],
        *,
        config: InferenceConfig | None = None,
        rate_limiter: RateLimiter | None = None,
        budget_manager: BudgetManager | None = None,
        registry: InferenceModelRegistry | None = None,
        resources: AdaptiveResourceManager | None = None,
        project_id: str = "default",
        tokens_per_byte: float | None = None,
    ) -> None:
        self.db = db
        # ``None`` counts with the cautious estimate that all smaller work uses.
        self.tokens_per_byte = tokens_per_byte
        # Shared with everything else that runs in the same terminal.
        self.resources = resources or AdaptiveResourceManager()
        self.project_id = project_id
        self.adapters = adapters
        # Who may not get the present request, because of what it is about.
        self._kept_from: set[tuple[str, str]] = set()
        self.config = config or InferenceConfig()
        self.registry = registry or InferenceModelRegistry(db)
        self.rate_limiter = rate_limiter or RateLimiter(db)
        self.budget_manager = budget_manager or BudgetManager(db, self.config.paid_api_usage)
        self.usage_tracker = UsageTracker(db)
        self.router = InferenceRouter(
            db,
            config=self.config,
            registry=self.registry,
            rate_limiter=self.rate_limiter,
            budget_manager=self.budget_manager,
        )
        self.queue = InferenceQueue()
        self._global_sem = asyncio.Semaphore(self.config.max_total_workers)
        self._provider_sems: dict[str, asyncio.Semaphore] = {
            "ollama": asyncio.Semaphore(self.config.ollama.max_concurrency),
            "groq": asyncio.Semaphore(self.config.groq.max_concurrency),
            "gemini": asyncio.Semaphore(self.config.gemini.max_concurrency),
        }
        self._active_counts: dict[str, int] = {}
        # Why models on the internet did not get the last request, for whoever tells the person.
        self.refusals: dict[tuple[str, str], Decision] = {}

    def for_session(self, db: Session) -> InferenceWorkerPool:
        """A pool on another database session that shares the adapters, limits and leases."""
        return InferenceWorkerPool(
            db,
            self.adapters,
            config=self.config,
            resources=self.resources,
            project_id=self.project_id,
        )

    def _provider_semaphore(self, provider_type: str) -> asyncio.Semaphore:
        sem = self._provider_sems.get(provider_type)
        if sem is None:
            sem = asyncio.Semaphore(1)
            self._provider_sems[provider_type] = sem
        return sem

    def status(self) -> list[WorkerStatus]:
        statuses: list[WorkerStatus] = []
        for ptype in self.adapters:
            limit = {
                "ollama": self.config.ollama.max_concurrency,
                "groq": self.config.groq.max_concurrency,
                "gemini": self.config.gemini.max_concurrency,
            }.get(ptype, 1)
            until = self.rate_limiter.cooldown_until(ptype)
            statuses.append(
                WorkerStatus(
                    provider_type=ptype,
                    max_concurrency=limit,
                    active_requests=self._active_counts.get(ptype, 0),
                    queued_requests=sum(
                        1 for item in self.queue.snapshot() if item["provider_type"] == ptype
                    ),
                    in_cooldown=until is not None,
                    cooldown_until=until,
                    healthy=until is None,
                )
            )
        return statuses

    def _route(
        self,
        requirement: RoutingRequirement,
        models: list[ModelProfileInfo] | None,
        request_id: str | None,
        exclude: set[tuple[str, str]],
    ) -> RoutePlan:
        return self.router.route(
            requirement, models=models, request_id=request_id, persist=True, exclude_pairs=exclude,
            kept_from=self._kept_from,
        )  # fmt: skip

    def _would_take(
        self,
        requirement: RoutingRequirement,
        models: list[ModelProfileInfo] | None,
        without: set[tuple[str, str]],
        now: tuple[str, str],
        soon: tuple[str, str],
    ) -> bool:
        """Whether the model that rests would get the job before the one that is there now."""
        plan = self.router.route(
            requirement, models=models, persist=False, exclude_pairs=without, back_again={soon}
        )
        chosen = plan.selected
        return chosen is not None and (chosen.provider_type, chosen.model_id) == soon != now

    def _where_it_runs(self, model: ModelProfileInfo) -> ModelProfileInfo:
        """What was noted about a model can be old: Ollama can be on another computer by now."""
        adapter = self.adapters.get(model.provider_type)
        if model.execution_location != "local" or not isinstance(adapter, RunsWhere):
            return model
        if adapter.runs_here(model.model_id):
            return model
        return model.model_copy(update={"execution_location": "hosted", "privacy_tier": "hosted"})

    def _may_not_get_it(
        self, requirement: RoutingRequirement, messages: list[ChatMessage],
        models: list[ModelProfileInfo],
    ) -> set[tuple[str, str]]:  # fmt: skip
        """The models on the internet that may not get this, because of what it is about."""
        return set(self._refused(requirement, messages, models))

    def _refused(
        self, requirement: RoutingRequirement, messages: list[ChatMessage],
        models: list[ModelProfileInfo],
    ) -> dict[tuple[str, str], Decision]:  # fmt: skip
        """Which models on the internet may not get this now, and why.

        The one complete look: the switches of the project, its class, what the person has answered,
        which models may not have its files, and who may see their photos or hear of them. It is
        asked when a model is chosen, and once more right before each request is sent. Whoever adds
        a rule adds it here, for both.
        """
        hosted = [m for m in models if trust_of_model(m.execution_location) is Trust.FREE]
        sent_for = [(requirement.task_id, False), (requirement.texts_of, True)]
        if not hosted:
            return {}
        every = [(m.provider_type, m.model_id) for m in hosted]
        about = next((task for name, _s in sent_for if (task := self._task(name))), None)
        project_id = about.project_id if about is not None else requirement.project_id
        pictures = any(item.pictures for item in messages)
        if why := self.stays_on_this_mac(project_id, pictures, requirement.begun_in):
            switched = Decision(False, class_of_project(project_id), why)
            task_id = about.id if about is not None else None
            note_refusal(self.db, task_id, "free models on the internet", switched,
                         project_id=project_id)  # fmt: skip
            return dict.fromkeys(every, switched)
        # For every kind of work: whoever says no to its files does not think of small jobs apart.
        files = may_have_files(self.db, project_id)
        unwanted = {
            pair: Decision(False, class_of_project(project_id), NOT_WANTED.format(":".join(pair)))
            for pair in every if files.get(":".join(pair).lower()) is False
        }  # fmt: skip
        if not any(name for name, _senior in sent_for):
            words = "\n".join(message.content for message in messages if message.role == "user")
            said = may_get_words(requirement.project_id, words, Trust.FREE)
            then = requirement.said_yes_in  # How the project was marked when they said it.
            stricter = is_stricter(class_of_project(project_id), then)
            if requirement.person_said_yes and said.may_ask and not stricter:
                return {}
            if said.allowed and not requirement.person_said_yes and project_id is not None:
                if repeats_a_report(self.db, project_id, _all_of(messages)):
                    said = Decision(False, DataClass.CONFIDENTIAL, WHY_REPORT)
            if said.allowed:  # Whoever has typed it for this very model has named it.
                return {} if requirement.person_said_yes else unwanted
            note_refusal(self.db, None, "free models on the internet", said,
                         project_id=requirement.project_id)  # fmt: skip
            return dict.fromkeys(every, said)
        found: dict[tuple[str, str], Decision] = {}
        for task_id, senior in sent_for:
            if not task_id:
                continue
            raised, refused = stays_here(self.db, task_id, senior=senior), None
            for m in hosted:
                name = f"{m.provider_type}:{m.model_id}"
                decision = may_get(
                    self.db, task_id, Trust.FREE, name, senior=senior, raised=raised
                )
                asked = requirement.person_said_yes and decision.may_ask  # The yes: next line.
                if why := self._not_for_photos(task_id, m, messages, requirement.person_said_yes):
                    # If they had said it, what they have said since then is the reason.
                    since = not decision.allowed and was_named(
                        self.db, top_of(self.db, self._task(task_id)), m.provider_type
                    )  # fmt: skip
                    why = decision.why if since else why
                    decision, asked = Decision(False, decision.data_class, why), False
                if (decision.allowed or asked) and (m.provider_type, m.model_id) in unwanted:
                    decision, asked = unwanted[(m.provider_type, m.model_id)], False
                if not decision.allowed and not asked:
                    found[(m.provider_type, m.model_id)] = refused = decision
            open_to = {f"{m.provider_type}:{m.model_id}": (m.provider_type, m.model_id)
                       for m in hosted if (m.provider_type, m.model_id) not in found}  # fmt: skip
            if deaf := self._may_not_hear(task_id, messages, open_to, senior=senior):
                refused = Decision(False, DataClass.CONFIDENTIAL, WHY_REPORT)
                found |= dict.fromkeys([open_to[name] for name in deaf], refused)
            if refused is not None:
                everybody = len(found) == len(hosted)
                who = "free models on the internet" if everybody else ", ".join(
                    sorted(":".join(pair) for pair in found)
                )
                note_refusal(self.db, task_id, who, refused)
        return found

    def _task(self, task_id: str | None) -> Task | None:
        return self.db.get(Task, task_id) if task_id else None

    def _taken_back(self, provider: str, model: str, sent_for: RoutingRequirement) -> str:
        """Why this model does not work any more, or this step is not to be done. Or nothing.

        When a model is chosen the router looks at the model, with words of its own for each reason.
        """
        name = f"{provider}:{model}"
        if is_off(self.db, name):
            return f"{name} was switched off."
        info = self.registry.get_model(model, provider_type=provider)
        if info is not None and info.cost_classification not in _FREE:
            return f"{name} is not allowed any more, so it gets nothing."
        alone = bool(sent_for.texts_of) and not sent_for.task_id  # It does the step itself.
        if alone and (provider, model) not in senior_models(self.db):
            return f"{name} may not do a whole step any more, so it gets nothing."
        return self.stopped(sent_for.task_id) or self.stopped(sent_for.texts_of)

    def stopped(self, task_id: str | None) -> str:
        """Whether the person has cancelled or paused this step, or the request above it."""
        of_a_step, first = self.db.query(Task.status, Task.parent_task_id), task_id
        while task_id and (row := of_a_step.filter(Task.id == task_id).first()) is not None:
            what = "This" if task_id == first else "The request"
            status, task_id = row
            if status in {TaskStatus.CANCELLED.value, TaskStatus.PAUSED.value}:
                over = what != "This" and status == TaskStatus.CANCELLED.value
                again = " To have it done after all: /plan --new and your request." if over else ""
                return f"{what} was {status.lower()}, so nothing more goes out for it.{again}"
        return ""

    def stays_on_this_mac(
        self, project_id: str | None, pictures: bool = False, begun_in: str | None = None
    ) -> str:
        """Why nothing of this project, or no picture, goes to the internet now. Or nothing.

        The person can have switched that while this is at work, so it is read anew each time.
        ``begun_in``: the permission mode when the work on their photos began.
        """
        project_id = project_id or self.project_id
        policy, damaged = project_policy_with_status(project_id)
        if damaged:
            return as_said_here(
                "The settings cannot be read (agentos policy show), so nothing leaves this Mac."
            )
        if is_local_only(project_id):
            return "This is set to LOCAL_ONLY, so no model on the internet gets anything of it."
        if pictures and not policy.show_pictures:
            return "Pictures are switched off (agentos policy set --show-pictures)."
        mode = policy.permission_mode
        if pictures and begun_in not in {None, mode} and mode in {"READ_ONLY", "PLAN"}:
            return f"In {mode} mode no picture is shown."
        return ""

    def _not_for_photos(
        self, task_id: str, model: ModelProfileInfo, messages: list[ChatMessage], photo: bool
    ) -> str:
        """Why this model gets no photo, no picture and no word about a photo. Or nothing.

        In every class of project: a yes was for the providers that the question named. ``photo``:
        whoever sends it says that it is one of the person. Whether they said yes is looked up here.
        """
        provider, task = model.provider_type, self._task(task_id)
        if task is None:
            return "Its task is not known."
        notes, shown = has_photo_notes(self.db, task_id), any(one.pictures for one in messages)
        if (notes or shown or photo) and not may_see(provider, model.model_id):
            return f"{provider} may not see pictures or hear of photos."
        top = top_of(self.db, task)
        if photo and photos_may_go(self.db, top, [provider]) is not True:
            return f"You have not said that {provider} may see your photos."
        if shown and not photo and not drawing_may_go(self.db, task, provider):
            return f"You have not said that {provider} may see these pictures."
        if notes and not project_policy_with_status(task.project_id)[0].show_pictures:
            return "Pictures are switched off, so no free model hears what is in your photos."
        if notes and photos_may_go(self.db, top, [provider], heard=True) is not True:
            return f"You have not said that {provider} may hear what is in your photos."
        return ""

    def _may_not_hear(
        self, task_id: str, messages: list[ChatMessage], models: Iterable[str], *, senior: bool
    ) -> set[str]:
        """The finished message counts, from wherever its words come: a plan, a file, a note."""
        task = self.db.get(Task, task_id)
        if task is None or not models:
            return set()
        return who_may_not_hear(
            self.db, task.project_id, _all_of(messages), models, task=task, senior=senior
        )

    async def execute_routed(
        self,
        *,
        requirement: RoutingRequirement,
        messages: list[ChatMessage],
        models: list[ModelProfileInfo] | None = None,
        response_format: dict[str, object] | str | None = None,
        tools: list | None = None,
        request_id: str | None = None,
        max_fallbacks: int = 3,
        exclude: set[tuple[str, str]] | None = None,
    ) -> tuple[InferenceResponse, RoutePlan]:
        """Route, dispatch under concurrency guards, track usage, and fall back safely on error."""
        tried: set[tuple[str, str]] = set(exclude or ())
        last_error: InferenceError | None = None
        busy_error: InferenceError | None = None
        last_plan: RoutePlan | None = None
        known_models = [self._where_it_runs(m) for m in models or self.registry.list_models()]
        # Budget the real request. A caller's estimate may raise this number, never lower it.
        measured = ContextManager(tokens_per_byte=self.tokens_per_byte).estimate_request_tokens(
            messages, tools=tools or [], response_format=response_format
        )
        given = max(measured, requirement.input_tokens_estimate)
        answer = requirement.max_output_tokens
        if requirement.least_output_tokens is not None:
            # The answer was promised all the room there is, before the tools and what they found
            # came on top. Then every model refused the request as too large.
            room = self.config.paid_api_usage.per_request_max_tokens - given
            answer = min(answer, max(room, requirement.least_output_tokens))
        requirement = requirement.model_copy(
            update={"input_tokens_estimate": given, "max_output_tokens": answer}
        )

        if requirement.begun_in is None and any(message.pictures for message in messages):
            about = self._task(requirement.task_id or requirement.texts_of)
            project_id = about.project_id if about is not None else requirement.project_id
            mode = project_policy_with_status(project_id or self.project_id)[0].permission_mode
            requirement = requirement.model_copy(update={"begun_in": mode})
        # Access, secrets, personal data, photos and what was seen in them. Here as well, so that
        # no caller can forget it.
        self.refusals = self._refused(requirement, messages, known_models)
        self._kept_from = set(self.refusals)
        tried |= self._kept_from
        if any(message.pictures for message in messages):
            # Here, so that no caller can forget it.
            tried |= {
                (model.provider_type, model.model_id)
                for model in known_models
                if not may_see(model.provider_type, model.model_id)
            }
            needed = [*requirement.required_capabilities, "vision"]
            requirement = requirement.model_copy(
                update={"required_capabilities": list(dict.fromkeys(needed))}
            )

        # Who refuses at once, because of a limit or of the memory, has cost nothing. It counted as
        # one of three tries, and a part was given up while a free account had not been asked.
        asked, attempt_idx, waited = 0, -1, False
        once_more: tuple[InferenceProvider, InferenceRequest, RoutePlan] | None = None
        trouble: dict[str, int] = {}
        while asked < max_fallbacks and attempt_idx + 1 < MOST_REFUSALS:
            attempt_idx += 1
            # Anew for each try: an allowance can end while one waits.
            known_models = [
                self._where_it_runs(m) for m in models or self.registry.list_models()
            ]
            # An account that is busy already comes last, not first again. So does a provider of
            # which several models have just failed.
            busy = {
                (model.provider_type, model.model_id)
                for model in known_models
                if trouble.get(model.provider_type, 0) >= TROUBLE_OF_ALL
                or PLACES.is_full(self.db, model.provider_type)
            }
            # Not ``models`` as they were noted, but where each of them really runs.
            plan = self._route(requirement, known_models, request_id, tried | busy)
            if plan.selected is None and busy:
                plan = self._route(requirement, known_models, request_id, tried)
            last_plan = plan
            if plan.selected is None:
                break

            candidate = plan.selected
            if (candidate.provider_type, candidate.model_id) in tried:
                break  # Nobody else is left.
            if not waited and requirement.max_output_tokens >= LONG_ANSWER:
                pair = (candidate.provider_type, candidate.model_id)
                pause = worth_waiting(self.db, pair, plan.excluded)
                if pause is not None and self._would_take(
                    requirement, known_models, tried | busy, pair, pause[1]
                ):
                    waited = True  # Once. Else it could go on like that for ever.
                    self.router.take_back(plan.decision_id)  # It was not the choice after all.
                    self.db.commit()  # Nothing stays open meanwhile.
                    await asyncio.sleep(pause[0])
                    attempt_idx -= 1
                    continue
            tried.add((candidate.provider_type, candidate.model_id))
            if is_off(self.db, candidate.provider_type):
                continue  # Switched off since the models were listed.
            adapter = self.adapters.get(candidate.provider_type)
            if adapter is None:
                continue
            candidate_model = next(
                (
                    model
                    for model in known_models
                    if model.provider_type == candidate.provider_type
                    and model.model_id == candidate.model_id
                ),
                None,
            )
            verified_tool_calling = (
                candidate_model is not None
                and candidate_model.capabilities.tool_calling is True
            )

            # A schema is only enforced by models known to support it. Others still see the
            # contract in the prompt, and the validator checks the reply either way.
            schema_supported = (
                candidate_model is not None
                and candidate_model.capabilities.structured_output is True
            )

            req = InferenceRequest(
                request_id=f"{request_id}-{attempt_idx}"
                if (request_id and attempt_idx > 0)
                else (
                    request_id
                    or InferenceRequest(model_id=candidate.model_id, messages=messages).request_id
                ),
                model_id=candidate.model_id,
                messages=messages,
                task_id=requirement.task_id or requirement.texts_of,
                max_output_tokens=_room_for(requirement, candidate_model),
                think_little=requirement.think_little,
                first_sign_seconds=requirement.first_sign_seconds,
                timeout_seconds=_time_for(requirement, candidate.model_id),
                response_format=response_format if schema_supported else None,  # type: ignore[arg-type]
                tool_calling_verified=verified_tool_calling,
                # Tool schemas are only sent when this exact model has a verified
                # tool_calling=True capability. UNKNOWN and False fail closed.
                tools=list(tools or []) if verified_tool_calling else [],
            )

            try:
                with PLACES.chosen(candidate.provider_type):
                    response = await self._execute_single(
                        adapter=adapter,
                        request=req,
                        sent_for=requirement,
                        routing_mode=plan.mode.value,
                        others=any(
                            (item.provider_type, item.model_id) not in tried
                            for item in plan.ranked_candidates
                        ),
                    )
                self.note_outcome(
                    plan.decision_id,
                    status="answered",
                    tokens=response.usage.total_tokens,
                    seconds=response.duration_seconds,
                    failed_before=req.metadata.get("failed_before"),
                )
                return response, plan
            except InferenceError as exc:
                about_all = exc.info.code == UNREACHABLE or (
                    is_provider_wide_failure(exc.info) and not concerns_one_model(exc.info)
                )
                # Nor does a provider that is not there or refuses the key: no other model of it
                # is asked, so each of them can happen only once.
                refused = exc.info.rate_limited or exc.info.code == "insufficient_memory"
                # Nor does one that has too much to do, while others wait: three such refusals used
                # up all tries, and the two that were free were never asked.
                overloaded = exc.info.status_code in OVERLOADED
                if overloaded and once_more is None:
                    once_more = (adapter, req, plan)
                asked += not (refused or about_all or overloaded)
                note_failure(self.db, candidate.provider_type, exc.info)
                if is_in_trouble(exc.info):
                    trouble[candidate.provider_type] = trouble.get(candidate.provider_type, 0) + 1
                # Whoever has to wait is told so. "Too little memory" hid that another account
                # would have been free again within the minute.
                today = exc.info.rate_limited and (
                    _FOR_TODAY.search(exc.info.message) is not None
                    or day_is_over_in(exc.info.rate_limit, LONGEST_PAUSE) is not None
                )
                if exc.info.rate_limited and not today:
                    busy_error = exc
                last_error = exc
                self.note_outcome(plan.decision_id, status="failed", error=exc.info.code)
                if exc.info.code == "insufficient_memory":
                    # Else it takes one of the few tries of each request, and fails again. No larger
                    # model of this Mac fits then either: 45 of 337 requests went that way.
                    size = {m.model_id: m.size_bytes or 0 for m in known_models
                            if m.provider_type == candidate.provider_type}  # fmt: skip
                    too_large = [
                        name for name, bytes_ in size.items()
                        if bytes_ and bytes_ >= (size.get(candidate.model_id) or bytes_ + 1)
                    ]  # fmt: skip
                    for name in dict.fromkeys([candidate.model_id, *sorted(too_large)]):
                        self.rate_limiter.record_rate_limit(
                            provider_type=candidate.provider_type,
                            model_id=name,
                            limit_type="memory",
                            response_code=None,
                            retry_after_seconds=MEMORY_PAUSE,
                        )
                elif exc.info.rate_limited:
                    # A limit of the day belongs to one model. As a "429" it would count as a sign
                    # that the whole account has to rest.
                    same = {candidate.model_id}
                    if today and _FOR_ALL_MODELS.search(exc.info.message):
                        same |= {
                            model.model_id
                            for model in known_models
                            if model.provider_type == candidate.provider_type
                        }
                        tried.update((candidate.provider_type, name) for name in same)
                    for name in sorted(same):
                        self.rate_limiter.record_rate_limit(
                            provider_type=candidate.provider_type,
                            model_id=name,
                            limit_type="today"
                            if today
                            else UPSTREAM
                            if _FULL_THERE.search(exc.info.message)
                            else "429",
                            response_code=exc.info.status_code,
                            retry_after_seconds=exc.info.retry_after_seconds
                            or (until_the_next_day(candidate.provider_type) if today else None),
                            snapshot=exc.info.rate_limit,
                        )
                elif exc.info.code == UNREACHABLE:
                    # Asking on this Mac takes no time, and Ollama can be started at any moment.
                    if candidate.provider_type != "ollama":
                        self.rate_limiter.record_rate_limit(
                            provider_type=candidate.provider_type,
                            model_id=None,
                            limit_type=NOT_REACHED,
                            response_code=None,
                            retry_after_seconds=NOT_REACHED_SECONDS,
                        )
                elif is_overloaded(exc.info) and candidate.provider_type != "ollama":
                    # Otherwise every step would wait for it again.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type="overloaded",
                        response_code=exc.info.status_code,
                        # Who got only a few seconds may just be slow today.
                        retry_after_seconds=(
                            30.0
                            if exc.info.code != "timeout"
                            else 300.0
                            if requirement.timeout_seconds >= 60
                            else 60.0
                        ),
                    )
                elif exc.info.code == ODD_ANSWER:
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type=ODD,
                        response_code=None,
                        retry_after_seconds=ODD_SECONDS,
                    )
                elif is_refused(exc.info):
                    # The account is refused, for example without a payment method. Asking again
                    # at every step helps nobody. A new key starts afresh.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id if concerns_one_model(exc.info) else None,
                        limit_type="refused",
                        response_code=exc.info.status_code,
                        retry_after_seconds=900.0,
                    )
                    if exc.info.status_code == 402:
                        # It wants money, so it is not what the person allowed as free.
                        withdraw_approvals(
                            self.db, candidate.provider_type, reason="asks for payment"
                        )
                elif exc.info.code == "model_not_found" or exc.info.status_code == 404:
                    # It was taken off the list. Asking for it at every step finds nothing.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type=NOT_THERE,
                        response_code=exc.info.status_code,
                        retry_after_seconds=NOT_THERE_SECONDS,
                    )
                if about_all:
                    tried.update(
                        (m.provider_type, m.model_id)
                        for m in known_models
                        if m.provider_type == candidate.provider_type
                    )
                continue

        if once_more is not None and last_error is not None:
            # The others could not do it for good, such as with a refused key. The first one had
            # only too much to do for a moment. If all of them have, asking again changes nothing.
            if last_error.info.status_code not in OVERLOADED:
                adapter, req, plan = once_more
                again = req.model_copy(update={"request_id": f"{req.request_id}-again"})
                try:
                    response = await self._execute_single(
                        adapter=adapter, request=again, sent_for=requirement,
                        routing_mode=plan.mode.value,
                    )  # fmt: skip
                except InferenceError as exc:
                    note_failure(self.db, adapter.provider_type, exc.info)
                else:
                    self.note_outcome(
                        plan.decision_id, status="answered", tokens=response.usage.total_tokens,
                        seconds=response.duration_seconds, failed_before=["overloaded"],
                    )  # fmt: skip
                    return response, plan
        if last_error is not None:
            raise busy_error or last_error
        raise NoEligibleModelError(
            last_plan.reason if last_plan else "No eligible inference model found",
            route_plan=last_plan,
        )

    def note_outcome(self, decision_id: str | None, **facts: object) -> None:
        """Add to a routing decision how it went."""
        row = self.db.get(RoutingDecision, decision_id) if decision_id else None
        if row is None:
            return
        known = {key: value for key, value in facts.items() if value is not None}
        row.outcome_json = {**(row.outcome_json or {}), **known}
        self.db.commit()

    def _not_if_it_costs(
        self, request: InferenceRequest, provider_type: str, cost: float | None
    ) -> bool:
        """Allowed as free, and yet it cost something: never ask it again."""
        costs = (cost or 0.0) > 0.0
        if costs:
            withdraw_approvals(self.db, provider_type, request.model_id, reason="reported a cost")
        return costs

    def _still_allowed(
        self, adapter: InferenceProvider, request: InferenceRequest, sent_for: RoutingRequirement
    ) -> None:
        """Right before it is sent, after it may have waited for minutes for its place.

        The complete last look: whether the person has taken back that this model works, or this
        step, and then the same as when it was chosen, once more. Rows that this session has read
        before are kept in it, so whatever is asked here has to be read anew: single columns, or
        with ``populate_existing``. Not the step as a whole: whoever moves it on has to know where
        this window saw it last.
        """
        if isinstance(adapter, RunsWhere) and adapter.runs_here(request.model_id):
            return
        self.db.commit()  # Else an older view of the database stays open. Nothing waits here.
        if why := self._taken_back(adapter.provider_type, request.model_id, sent_for):
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=adapter.provider_type, code="data_policy", message=why
                )
            )
        model = ModelProfileInfo(
            provider_type=adapter.provider_type, model_id=request.model_id,
            display_name=request.model_id, execution_location="hosted",
        )  # fmt: skip
        for decision in self._refused(sent_for, request.messages, [model]).values():
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=adapter.provider_type, code="data_policy", message=decision.why
                )
            )

    async def _execute_single(
        self,
        *,
        adapter: InferenceProvider,
        request: InferenceRequest,
        routing_mode: str,
        others: bool = False,
        sent_for: RoutingRequirement | None = None,
    ) -> InferenceResponse:
        """``others``: somebody else could do it right now, so nobody busy is asked again."""
        provider_type = adapter.provider_type
        request = _without_secrets(request)
        provider_sem = self._provider_semaphore(provider_type)
        max_attempts = self.config.retries.max_attempts
        retry_started = asyncio.get_running_loop().time()

        local = provider_type == "ollama"
        clock = asyncio.get_running_loop().time
        for attempt in range(max_attempts):
            asked_at: float | None = None
            decision, lease = await self.resources.lease_when_free(
                ExecutionCategory.LOCAL_OLLAMA if local else ExecutionCategory.HOSTED_INFERENCE,
                provider_type=provider_type,
                model_id=request.model_id,
                project_id=self.project_id,
            )
            if lease is None:
                raise InferenceError(
                    InferenceErrorInfo(
                        provider_type=provider_type,
                        code="insufficient_memory" if local else "no_free_slot",
                        message=decision.reason,
                    )
                )
            try:
                run = self.usage_tracker.start_run(
                    request_id=request.request_id,
                    provider_type=provider_type,
                    model_id=request.model_id,
                    routing_mode=routing_mode,
                    task_id=request.task_id,
                    retry_count=attempt,
                )
            except BaseException:
                lease.release()
                raise
            try:
                async with PLACES.turn(self.db, provider_type), self._global_sem:
                    async with provider_sem:
                        self._active_counts[provider_type] = (
                            self._active_counts.get(provider_type, 0) + 1
                        )
                        try:
                            if is_off(self.db, provider_type):
                                # It may have waited minutes for its place.
                                raise InferenceError(
                                    InferenceErrorInfo(
                                        provider_type=provider_type,
                                        code="switched_off",
                                        message=f"{provider_type} was switched off.",
                                    )
                                )
                            self._still_allowed(
                                adapter, request,
                                sent_for or RoutingRequirement(task_id=request.task_id),
                            )  # fmt: skip
                            # Not every provider's own package has a time limit.
                            asked_at = clock()
                            response = await asyncio.wait_for(
                                adapter.generate(request), request.timeout_seconds + GRACE_SECONDS
                            )
                        finally:
                            lease.release()  # Never held while waiting for the next attempt.
                            self._active_counts[provider_type] = max(
                                0, self._active_counts.get(provider_type, 1) - 1
                            )
                self.rate_limiter.record_snapshot(
                    provider_type, response.rate_limit, model_id=request.model_id
                )
                self.usage_tracker.complete_run(run, response)
                note_answer(self.db, provider_type)
                self._not_if_it_costs(request, provider_type, response.usage.actual_cost_usd)
                return response
            except asyncio.CancelledError:
                lease.release()
                self.usage_tracker.cancel_run(run, seconds=_since(asked_at, clock()))
                raise
            except InferenceError as exc:
                self.usage_tracker.fail_run(run, exc.info, seconds=_since(asked_at, clock()))
                if self._not_if_it_costs(request, provider_type, exc.info.actual_cost_usd):
                    raise
                if not is_retryable(exc.info) or attempt + 1 >= max_attempts:
                    raise
                if exc.info.rate_limited and not (
                    exc.info.retry_after_seconds is not None
                    and exc.info.retry_after_seconds <= MAX_RETRY_AFTER_SECONDS
                ):
                    raise  # It would be refused again, and that may count against the quota.
                if (
                    exc.info.status_code in OVERLOADED and not local and (others or attempt > 0)
                ):  # fmt: skip
                    raise  # Refused requests count, too: three for each small job, of 20 a day.
                # The run itself only keeps how it ended. This goes to the routing decision.
                before = request.metadata.get("failed_before")
                request.metadata["failed_before"] = [
                    *(before if isinstance(before, list) else []), exc.info.code,
                ]  # fmt: skip
                ceiling = min(2.0, self.config.retries.base_delay_seconds * (
                    (2**attempt) if self.config.retries.exponential_backoff else 1
                ))
                delay = random.uniform(0.0, ceiling)
                if exc.info.retry_after_seconds is not None:
                    delay = min(2.0, max(0.0, exc.info.retry_after_seconds))
                remaining = 5.0 - (asyncio.get_running_loop().time() - retry_started)
                if remaining <= 0:
                    raise
                delay = min(delay, remaining)
                if delay > 0:
                    # Both concurrency leases have been released before sleeping.
                    await asyncio.sleep(delay)
            except Exception as exc:
                lease.release()  # Also if it failed before its turn came, such as at the database.
                # A malformed reply must not leave the run recorded as still running.
                info = transport_failure(provider_type, exc, request.timeout_seconds)
                if info is None and isinstance(exc, json.JSONDecodeError):
                    info = odd_answer(provider_type, exc.doc)
                info = info or InferenceErrorInfo(
                    provider_type=provider_type,
                    code="adapter_error",
                    message=f"{type(exc).__name__}: {exc}"[:500],
                )
                self.usage_tracker.fail_run(run, info, seconds=_since(asked_at, clock()))
                raise InferenceError(info) from exc
        raise RuntimeError("Unreachable inference retry exit")
