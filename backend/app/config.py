from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import resolve_database_url


def _default_database_url() -> str:
    url, _path = resolve_database_url()
    return url


class Settings(BaseSettings):
    # No env_file: a .env in the folder where AgentOS is started belongs to that project and
    # must not be able to redirect AgentOS to another database.
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", extra="ignore")

    # The comment above a setting is its text in docs/USER_GUIDE.md. After a change: `make docs`.

    # Not used: AgentOS opens no network port.
    host: str = "127.0.0.1"
    # Not used: AgentOS opens no network port.
    port: int = 8000
    # Another SQLite database, as sqlite:////full/path/to/file.db. `--database` goes before it.
    database_url: str = Field(default_factory=_default_database_url)
    # Not used: AgentOS opens no network port.
    local_token: str = ""
    # Steps that the scheduler starts side by side when it gives work to agents by itself.
    max_global_concurrency: int = 2
    # How often the scheduler tries a step again that failed, before it gives up.
    max_retries: int = 3
    # How long one turn of a coding agent may take. On a real task it often takes several minutes.
    execution_timeout_seconds: int = 900
    # On the ladder: a strong free model has to show within so many seconds that it is at work. Else
    # the next one that you have allowed gets the task. One that has begun may take ten minutes.
    # Without a number of yours, AgentOS learns it for each model from five answers on. Of 56
    # answers of strong free models 54 began within a minute, the others after 62 and 69 seconds.
    first_sign_seconds: int = Field(default=60, ge=15, le=600)
    # Rules for free models, learned from what seniors corrected in the same project.
    lessons: bool = True
    # Coding agents at work at the same time, each in a window of its own. If the Mac is short of
    # memory, only one works, whatever is set here.
    coding_agents: int = Field(default=1, ge=1, le=3)
    # Memory that a model of Ollama may take on this Mac, in GB: its weights and the text it holds
    # in mind. The default suits 8 GB. More needs other apps to be closed.
    local_model_gb: float = Field(default=1.5, ge=0.5, le=6.0)
    # Jobs that Ollama does at the same time. They share one loaded model. The Ollama server has to
    # allow as many: OLLAMA_NUM_PARALLEL.
    local_sessions: int = Field(default=1, ge=1, le=4)
    # The model of Ollama that gets small jobs before any other free model, as `ollama list` names
    # it. No limit per minute or day counts them. It stays loaded for a quarter of an hour.
    local_model: str = ""
    # Ask about a finished plan before anybody works with it. Off: it is shown, and work goes on.
    plan_question: bool = True
    # Where edits are allowed without asking, work begins by itself after this many seconds.
    plan_countdown_seconds: int = Field(default=10, ge=0, le=60)
    # Who does the work: ``auto`` (AgentOS chooses for each request), ``tree``, ``hybrid`` or
    # ``senior``. A project or a single request can have its own.
    strategy: Literal["auto", "tree", "hybrid", "senior", "ladder"] = "auto"
    # With ``strategy`` on ``auto``: in projects marked PUBLIC, a strong free model that you have
    # allowed for whole tasks begins with programs, and a senior only comes after your yes. Without
    # private words in the request, and only if the model has requests left today. A trial.
    free_first: bool = False
    # Seniors plan and judge, free models carry out. A senior names what is wrong, and writes only
    # what no free model could. Off: it dictates corrections.
    seniors_only_review: bool = True
    # A second senior reads every change that a senior had to write itself. Off: strong free models
    # read it. A second senior still comes for access and secrets, for what they doubt, and if none
    # of them is there.
    second_senior: bool = False
    # A session of a senior gets of a file only what it does not have yet, and of an edit that did
    # not fit only the places in question. Off: whole files again, as before version 0.2.0.
    send_only_new: bool = True
    # Ask before Codex, Copilot or Antigravity works on a request, and say what that would cost. One
    # yes counts for the whole request. To name one is a yes. Off: they begin by themselves.
    ask_before_senior: bool = True
    # On the ladder: if all strong free models are busy and one is free again within so many
    # seconds, AgentOS waits for it once for each step, before it asks you what to do. 0: never.
    wait_for_free_seconds: int = Field(default=120, ge=0, le=1800)
    # Findings and failed attempts are kept with the versions of their files, and given to whoever
    # works on these versions next.
    working_memory: bool = True
    # Finished parts of a step that was interrupted are not asked for a second time.
    reuse_results: bool = True
    # A senior that is asked again about the same step goes on in its session, if that is cheaper.
    continue_sessions: bool = True
    # Ask seniors to leave sentences alone that were traced back to a fact. An experiment (E-15):
    # off until real runs show that it saves quota and that no text gets worse.
    keep_right_sentences: bool = False
    # E-20: several texts in one request become one part each, without a plan of a senior.
    several_results: bool = False
    # E-17: ask whether a shortened or translated text still says all that the old one said.
    find_lost_rules: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
