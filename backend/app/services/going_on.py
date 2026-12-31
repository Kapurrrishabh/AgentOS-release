"""Whether a senior that is asked again about the same step goes on in its session.

It then knows the request, the rules and the files, and gets only what is new. That is cheaper as
long as the provider still has the session in its cache. Later the whole of it is paid for again,
and a new session with one good message costs less. So it is worked out each time.

Measured with Codex on 25 and 26 December: in 97 of 97 follow-ups the history came from the cache,
after pauses of up to 15 minutes, and also after 4 minutes in another program.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import ContextDelivery, Provider, ProviderTurn, Task
from app.database.models import Session as SessionRow
from app.memory.ledger import Ledger

TOKENS_PER_BYTE = 0.3
OWN_TOKENS = 2_500  # What the provider puts before every session.
OWN_PRICE = 600  # Units. Most of these are the same for all sessions, so they are in the cache.
NEWS = 2_000  # Tokens, a usual message with only what is new.
# The share of its price that a session costs when it is read again, by the pause before that.
_PRICE = ((timedelta(minutes=10), 0.1), (timedelta(minutes=30), 0.5))


class GoesOn(NamedTuple):
    session_id: str
    thread: str
    seen: dict[str, str]  # The files as it knows them.


def price_of(pause: timedelta) -> float:
    return next((share for limit, share in _PRICE if pause <= limit), 1.0)


def can_go_on(db: Session, task: Task, agent: str, now: str | None = None) -> GoesOn | None:
    """The last session of ``agent`` on ``task``, if going on there is the cheaper way.

    ``now`` is the session row of the run that asks. It has begun already.
    """
    if not get_settings().continue_sessions:
        return None
    row = (
        db.query(SessionRow, ProviderTurn.completed_at, ProviderTurn.status)
        .join(ProviderTurn, ProviderTurn.session_id == SessionRow.id)
        .join(Provider, Provider.id == SessionRow.provider_id)
        .filter(SessionRow.task_id == task.id, SessionRow.id != (now or ""))
        .order_by(ProviderTurn.started_at.desc())
        .first()
    )
    if row is None:
        return None
    session, ended, how = row
    provider = db.get(Provider, session.provider_id)
    if provider is None or provider.provider_type != agent or how != "completed" or not ended:
        return None  # Somebody else was the last one, or it did not come to its end.
    thread = session.provider_session_id
    if not thread:
        return None
    ledger = Ledger(db, task.project_id)
    if ledger.shortened_at(thread):
        return None  # It may have lost the request itself.
    seen = ledger.known_to(thread)
    messages = [
        size
        for (size,) in db.query(ContextDelivery.bytes)
        .filter_by(project_id=task.project_id, thread=thread, kind="message")
        .order_by(ContextDelivery.id)
    ]
    if not seen or not messages:
        return None
    pause = datetime.now(UTC) - (ended if ended.tzinfo else ended.replace(tzinfo=UTC))
    anew = messages[0] * TOKENS_PER_BYTE + OWN_PRICE
    history = sum(messages) * TOKENS_PER_BYTE + OWN_TOKENS + _answered(db, session.id)
    if history * price_of(pause) + NEWS >= anew:
        return None
    return GoesOn(session.id, thread, seen)


def _answered(db: Session, session_id: str) -> int:
    """The tokens of its own answers, which it reads again as well."""
    turns = db.query(ProviderTurn.usage_json).filter_by(session_id=session_id)
    tokens = [((usage or {}).get("tokens") or {}).get("output_tokens") for (usage,) in turns]
    return sum(int(count) for count in tokens if count)
