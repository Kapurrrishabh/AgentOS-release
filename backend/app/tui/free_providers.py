"""Show how the free providers are doing: what they used, who is paused, why and until when."""

from __future__ import annotations

from rich.console import Console
from rich.text import Text
from sqlalchemy.orm import Session

from app.inference.provider_health import free_providers, limits_of_the_day, pauses
from app.tui.render import PlainTable, visible


def print_free_providers(console: Console, db: Session) -> None:
    found = free_providers(db)
    if not found:
        console.print("No free provider is connected yet. To connect one: agentos connect groq")
        return
    table = PlainTable(title="Free models, last 24 hours", title_justify="left")
    for index, column in enumerate(("Provider", "State", "Requests", "Tokens", "Failed")):
        table.add_column(column, no_wrap=index == 0, overflow="fold")
    for item in found:
        table.add_row(item.provider_type, item.state, item.requests, item.tokens, str(item.failed))
    console.print(table)
    lines = [pause.text() for pause in pauses(db)] + limits_of_the_day(db)
    for line in lines:
        console.print(Text(visible(line)), soft_wrap=True)
    console.print(
        Text(
            "The limits are those of AgentOS for small jobs. To change one: "
            "agentos policy set --free-daily-tokens groq=400000",
            style="dim",
        ),
        soft_wrap=True,
    )
