"""Roles whose result is text. They read, and never get write access or a branch to merge."""

REVIEWER_ROLES = frozenset({"code_reviewer", "security_reviewer"})
READ_ONLY_ROLES = frozenset(
    {
        "code_analysis_worker",
        "code_reviewer",
        "general_inference_worker",
        "research_analyst",
        "security_reviewer",
        "senior_architect",
    }
)
# What a step of AgentOS can be, and the request above it. A job that somebody hands out is neither:
# with such a name it would count as asked for by the person, or as the review of a change.
OF_AGENTOS = REVIEWER_ROLES | READ_ONLY_ROLES | {
    "objective", "backend_developer", "database_engineer", "devops_engineer",
    "documentation_writer", "frontend_developer", "maker", "test_engineer",
}  # fmt: skip
# Agents that AgentOS lets only read. They can lead a change all the same: they answer with exact
# edits, and AgentOS checks and applies them like those of a free model.
WORKS_BY_PATCH = frozenset({"codex"})


def is_preferred(wanted: str | None, provider: str, model: str = "") -> bool:
    """Whether ``wanted`` means this one: "codex", "gemini", or a model, also without its place."""
    if not wanted:
        return False
    whole = (f"{provider}:{model}" if model else provider).casefold()
    place, _, name = whole.partition(":")
    return wanted.casefold() in {whole, place, name, name.rpartition("/")[2]} - {""}
