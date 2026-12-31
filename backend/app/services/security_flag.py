"""Let the senior agent that reads the code say when a change turns out to concern security.

Rules on the wording of a request cannot recognise every security problem. The agent that does the
work has read the code anyway, so asking it costs nothing. It can only add a check, never remove
one: a request that is already treated as security work stays that way.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.core.roles import READ_ONLY_ROLES
from app.database.models import Task, TaskDependency, TaskStatus
from app.memory.issues import FINDING_FORMAT
from app.orchestration.intent import names_security, security_signals
from app.services.earlier import is_a_job

QUESTION = (
    "End your answer with exactly one line about security. Write SECURITY: none if this work does "
    "not affect who may see or do something, signing in, secrets, personal data, or input from "
    "outside. If it only takes in data from outside, such as arguments, files or pages, write "
    "SECURITY: INPUT and the reason in a few words. For anything else write SECURITY: ACCESS and "
    "the reason."
)
REVIEW_QUESTION = (
    "End your answer with exactly one line about security. Write SECURITY: none if you found no "
    "security problem. Otherwise write SECURITY: followed by the most serious one."
)
CHECKLIST = (
    f"{FINDING_FORMAT} "
    "Look for security problems too: who may do this, secrets in code or logs, input from outside "
    "that reaches a shell, a query, a file path or a page. Put the most serious finding first."
)
# Agents format this line in many ways: bold, as a heading, in a list, with a dash.
_NAME = r"security(?: (?:note|impact|relevance|considerations?|implications?|concerns?))?"
_FLAG = re.compile(
    rf"^[\s*_`#>.)\d-]*{_NAME}[*_`]*"
    r"(?: ?\([^)\n]{1,30}\))?[*_`]*\s*(?::|-|\u2013|\u2014)[*_`\s]*(?P<why>\S.*)$",
    re.M | re.I,
)
_TELLS_MORE = re.compile(
    r"\b(?:check|admin|login|password|token|permission|key|secret|user|input|access|limit)\w*\b.*"
    r"\b(?:remov|disabl|skip|bypass|expos|dropp|loosen|relax|public|logged|printed)\w*",
    re.I,
)
_HEADING = re.compile(
    rf"^\s*(?:#+\s*|\*\*){_NAME}\s*:?\s*(?:\*\*)?:?\s*\n+\s*"
    r"(?P<why>\S.*)$",
    re.M | re.I,
)
# The whole reason has to say so. "No check stops visitors" is a warning.
_NOTHING = re.compile(
    r"^\W*(?:(?:none|no|n/?a|nothing|not applicable|not relevant|not affected|unaffected)"
    r"(?:\s*[.,;:(\u2013\u2014-](?!.*\b(?:but|except|however|although)\b).*)?|"
    r"(?:no|not any|nothing) (?:(?:security|new|known|relevant|direct|further) ){0,2}"
    r"(?:impact|effects?|relevance|relevant|implications?|concerns?|issues?|risks?)"
    r"(?: (?:on|for|to|about) security)?"
    r"(?:\s*[.,;:(\u2013\u2014-](?!.*\b(?:but|except|however|although)\b).*)?|"
    r"(?:this|the|my|it)?\s*(?:change|work|step|fix|plan|answer)?\s*(?:does not|doesn['\u2019]t|"
    r"has no) (?:affect|touch|concern|change|impact|effect on|impact on)\W*"
    r"(?:\w+\W+){0,2}security\b(?!.*\b(?:but|except|however)\b).*|"
    r"(?:none|nothing|no (?:security )?(?:problems?|issues?|findings?)) "
    r"(?:(?:was|were) )?(?:found|seen|identified|detected)"
    # Only a place may follow. "None found apart from ...", "... that stops visitors" are warnings.
    r"(?: (?:in|by|with|during) (?!.*\b(?:that|which|because|since|where|when|only|unless|apart|"
    r"aside|but|except|however|although|besides|other)\b)(?:[\w-]+ ){0,3}[\w-]+)?|"
    r"<?(?:why|reason)>?)\W*$",
    re.I,
)


def _reasons(output: str) -> list[str]:
    output = re.sub(r"^([ \t]*)(```|~~~).*?^\1\2", "", output, flags=re.M | re.S)  # quoted code
    found = [*_HEADING.finditer(output), *_FLAG.finditer(output)]
    return [match.group("why").strip() for match in sorted(found, key=lambda m: m.start())]


def answered(output: str) -> bool:
    """Whether the agent said anything about security in the way it was asked to."""
    return bool(_reasons(output))


def without_all_clear(output: str) -> str:
    """Leave out a closing "SECURITY: none". It answers AgentOS, not the person."""
    lines = output.rstrip().split("\n")
    last = _FLAG.match(lines[-1])
    # Only a bare "none". Whatever else the line says is for the person to read.
    bare = last is not None and re.fullmatch(r"\W*(?:none|no|n/?a)\W*", last.group("why"), re.I)
    if not bare or len(lines) == 1:
        return output
    return "\n".join(lines[:-1]).rstrip()


def _said_beyond(reason: str) -> tuple[str, str]:
    """What stands behind an all-clear: after its first sentence, and after "found"."""
    after = re.split(r"\b(?:found|seen|identified|detected)\b", reason, maxsplit=1, flags=re.I)
    return reason.partition(".")[2], after[1] if len(after) > 1 else ""


def _real_reasons(output: str) -> list[str]:
    return [
        reason
        for reason in _reasons(output)
        # "None. The admin check was removed" is no all-clear.
        if not _NOTHING.match(reason) or any(
            _TELLS_MORE.search(rest) or security_signals(rest) for rest in _said_beyond(reason)
        )
    ]


def flagged(output: str) -> str | None:
    """Return the reason if the agent says that its work affects security."""
    real = _real_reasons(output)
    if not real:
        return None
    # The more serious one, if there are several.
    why = next((reason for reason in reversed(real) if not _is_input(reason)), real[-1])
    return " ".join(why.split())[:300]


# What a reason that calls itself INPUT must not be about.
_ACCESS = re.compile(
    r"\b(?:who (?:may|can)|access|permissions?|roles?|admin|"
    r"sign(?:s|ing|ed)?[- ]?in|log(?:s|ging)?[- ]?in|"
    r"auth\w*|sessions?|passwords?|passwd|tokens?|secrets?|credentials?|keys?|personal|private|"
    r"privacy|encrypt\w*|decrypt\w*|shell|execut\w*|bypass\w*|disabl\w*|"
    r"pickle\w*|deseriali[sz]\w*|eval|exec)\b",
    re.I,
)


def _is_input(why: str) -> bool:
    # "Untrusted" and "validated" only say again that it is input. A named attack is more.
    return (
        re.match(r"^\W*input\b", why, re.I) is not None
        and _ACCESS.search(why) is None
        and not names_security(why)
    )


def leaves_access_alone(output: str) -> bool:
    """Whether a senior was asked about security and named nothing, or only input from outside."""
    return answered(output) and (flagged(output) is None or only_input(output))


def only_input(output: str) -> bool:
    """Whether the agent named nothing but input from outside. Then a review is enough.

    Every program that reads a file does that. What decides about access, sign-in, secrets or
    personal data is different: only a senior writes it. A reason without a kind counts as that.
    """
    return all(_is_input(why) for why in _real_reasons(output))


def keep_for_seniors(db: Session, task: Task) -> None:
    """After a senior named a matter of access, no free model writes in this objective any more."""
    from app.orchestration.contract import contract_of, store_contract
    from app.orchestration.roles import allocate_plane

    steps = [task]
    if task.parent_task_id is not None:
        steps += db.query(Task).filter(
            Task.parent_task_id == task.parent_task_id, Task.id != task.id
        ).all()
    for step in steps:
        # Also a finished step: it is worked on again if its change is sent back.
        if step.role_required in READ_ONLY_ROLES or step.status == TaskStatus.CANCELLED.value:
            continue
        higher = {"risk": "high", "senior_oversight": True, "draft_allowed": False}
        store_contract(db, step, allocate_plane(contract_of(step).model_copy(update=higher)))
    db.commit()


# Data from outside that goes further than into a calculation. "It reads arguments and a file" is
# true of every program. A name that somebody else chose, in a path, a query or a command, is not.
_GOES_FURTHER = {
    "a server or a page": (
        r"\b(?:server|https?|browsers?|web ?(?:pages?|sites?|apps?)|websockets?|endpoints?|routes?|"
        r"html|uploads?|uploaded|cookies?)\b",
        r"\bhttp\.server\b|\b(?:BaseHTTP|SimpleHTTP|Threading\w*HTTP)\w*|\bsocketserver\b|"
        r"\b(?:from|import) (?:flask|fastapi|django|aiohttp|bottle|starlette|tornado)\b|"
        r"\bcreateServer\(|\bexpress\(|\.innerHTML\b|\bdocument\.write\(|\|\s*safe\b|"
        # A page that is put together: f"<li>{name}</li>", "<li>" + name.
        # Also over several lines, and in an attribute: <a href="{url}">.
        r"<(?:a|img|li|p|div|span|t[dhr]|h[1-6]|ul|table|body|option|input)\b[^\n]*\{\w|"
        r"\bf['\"]{1,3}[^'\"\n]*<[a-z]\w*[^'\"\n]*\{|<[a-z]\w*[^'\"\n]*>['\"]\s*(?:\+|%|\.format\()",
    ),
    "a database query": (
        r"\b(?:sql|(?:database )?quer(?:y|ies))\b",
        # A constant or a plain text is fine, what is put together is not.
        r"\.execute(?:many|script)?\(\s*(?:\w+\(\s*)?(?:f['\"]|"
        r"(?![A-Z][A-Z0-9_]*\s*[,)])[A-Za-z_][\w.]*\s*[,)%+.]|"
        r"['\"][^'\"\n]*['\"]\s*(?:\+|%|\.format\())|"
        r"\bf['\"]{1,3}\s*(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE)\b|"
        r"\b(?:SELECT|INSERT|UPDATE|DELETE)\b[^\n]*['\"]\s*(?:%|\+|\.format\()",
    ),
    "another program": (
        r"\b(?:subprocess|commands? (?:is|are|gets?) (?:run|started)|(?:runs?|starts?|calls?|"
        r"launch\w*) (?:an?(?:other)? |the )?(?:program|command|process|ffmpeg|git|binary)\w*)\b",
        r"subprocess|\bos\.(?:system|popen|exec\w*|spawn\w*)\(|\bshell\s*=\s*True|\bPopen\(|"
        r"\bchild_process\b|(?<![\w.])(?:eval|exec|system|passthru|shell_exec|popen)\(|"
        r"\bexec\.Command\(|\bpickle\b|\byaml\.load\(|\bimport_module\(|\b__import__\(",
    ),
    "an address on the network": (
        r"\b(?:urls?|fetch\w*|downloads?|network|web addresses?)\b",
        r"\burlopen\(|\b(?:requests|httpx|aiohttp)\.\w+\(|\bimport (?:requests|httpx)\b|"
        r"\burllib\.request\b|\bsocket\.\w+\(|\bfetch\(",
    ),
    "names of files that somebody else chooses": (
        r"\b(?:archives?|zip|tar|(?:file ?)?names? (?:of|from|that|given|sent|in) (?:the )?"
        r"(?:requests?|users?|browsers?|clients?|uploads?|archives?|messages?))\b",
        r"\b(?:zipfile|tarfile)\b|\.extractall\(|\bshutil\.unpack_archive\(|"
        # A field of a row as the name of a file: open(os.path.join(out, row["title"]), "w").
        # Not ", ".join(row["names"]), and not total / row["count"].
        r"\b(?:open|os\.path\.join|Path)\([^\n]*\w\[['\"]\w+['\"]\]|"
        r"/\s*\w+\[['\"]\w+['\"]\]\s*\)\s*\.\s*(?:write|open|mkdir|touch|unlink|rename|replace)",
    ),
}


def goes_further(why: str, code: str) -> str | None:
    """Where the data from outside ends up, if that needs a second pair of eyes."""
    for where, (said, written) in _GOES_FURTHER.items():
        if re.search(said, why, re.I) or re.search(written, code):
            return where
    return None


def asked_for_by_input_only(review: Task) -> bool:
    """Whether a security review was added only because the work takes in data from outside."""
    _before, _mark, rest = review.description.partition("The agent that did the work said: ")
    return bool(rest) and _is_input(rest.partition("\nObjective: ")[0])


def require_security_review(db: Session, task: Task, why: str) -> Task | None:
    """Make sure an independent security review follows ``task``. Returns the step, if new.

    A code review that has not started becomes the security review, so this costs no extra turn.
    """
    if task.parent_task_id is None:
        return None
    beside = db.query(Task).filter(Task.parent_task_id == task.parent_task_id).all()
    # Version 0.3.2 put jobs beside the steps. One that was called a security review is none.
    steps = [step for step in beside if step.id == task.id or not is_a_job(db, step)]
    if any(step.role_required == "security_reviewer" for step in steps):
        return None
    if all(step.role_required in READ_ONLY_ROLES for step in steps):
        return None  # Nothing changes, so there is nothing to review.
    waiting = {TaskStatus.PLANNED.value, TaskStatus.READY.value}
    objective = top_of(db, task).description  # Also below a job, whose words are not the person's.
    review = next(
        (s for s in steps if s.role_required == "code_reviewer" and s.status in waiting), None
    )
    if review is None:
        review = Task(
            project_id=task.project_id,
            parent_task_id=task.parent_task_id,
            status=TaskStatus.PLANNED.value,
            acceptance_criteria=[],
            name="",
            description="",
            role_required="",
        )
        db.add(review)
        db.flush()
        changing = [s for s in steps if s.role_required not in READ_ONLY_ROLES and s.id != task.id]
        follows = [task] if task.role_required not in READ_ONLY_ROLES else changing or [task]
        for step in follows:
            db.add(
                TaskDependency(
                    task_id=review.id, depends_on_task_id=step.id, dependency_type="workflow_step"
                )
            )
    prefix = re.match(r"\[([^:\]]+)", task.name)
    review.name = f"[{prefix.group(1) if prefix else 'work'}:security] Independent Security Review"
    review.role_required = "security_reviewer"
    review.description = (
        f"Review the whole change, and above all its security. The agent that did the work said: "
        f"{why}\nObjective: {objective}"
    )
    db.commit()
    return review

