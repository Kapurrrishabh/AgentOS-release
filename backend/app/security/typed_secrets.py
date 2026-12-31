"""Take keys and passwords out of what a person types, before any of it is saved."""

from __future__ import annotations

import re

from app.security.redaction import REDACTED_MARKER, SecretRedactor

LEFT_OUT = (
    "There was a key or a password in what you typed. AgentOS left it out: it is not saved, and "
    "no agent gets it. If the work needs it, put it into a file such as .env yourself. If it was "
    "none, say that part in other words."
)
# "the password is Winter2026!" has no sign that a program would look for.
_SAID = re.compile(
    r"""(?P<before>\b(?P<name>pass(?:word|wort|phrase|code|wd)|kennwort|pwd|pw|\w+_(?:pass|pwd|pw)|
        (?:api|access|secret)[ ]?key|key|token|secret)\b
        (?P<link>(?:[ ](?:for|of|für)(?:[ ][\w.@-]+){1,3}?)?
        [ ]+(?:is|to|was|ist|lautet)\b(?:[ ](?:now|jetzt)\b)?[ ]*:?\s*|[ ]*[:=]\s*|[ ]+)
        [\"'`“(]?)
        (?P<value>[^\s\"'`”,;]{6,})""",
    re.I | re.X,
)
# "the password with sha256" names a method, and "the token in auth2/token.py" a file.
_NO_SECRET = re.compile(
    r"(?:sha|md|bcrypt|scrypt|argon|pbkdf|base|utf|aes|rsa|hmac|[hre]s|oauth|v)[-_]?\d[\w-]{0,8}|"
    r"[\w.-]*/[\w./-]*|[\w-]+\.[a-z]{1,4}|[\w.]+\(.*",
    re.I,
)

# "the password test_login2 fails" and "the password PasswordResetViewV2" are about code.
_NAME_IN_CODE = re.compile(r"[A-Za-z]+\d{0,2}(?:_[A-Za-z]+\d{0,2})+|(?:[A-Z][a-z]+){3,}V?\d{0,2}")


def without_typed_secrets(text: str) -> tuple[str, bool]:
    """``text`` with a mark in place of each key and password, and whether there was one."""
    clean = _SAID.sub(_hide, SecretRedactor().redact_text(text))
    return clean, clean.count(REDACTED_MARKER) > text.count(REDACTED_MARKER)


def _hide(found: re.Match[str]) -> str:
    value = found["value"].rstrip(".:!?)")
    if REDACTED_MARKER in found["value"] or not _is_one(found, value):
        return found[0]
    return found["before"] + REDACTED_MARKER + found["value"][len(value) :]


def _is_one(found: re.Match[str], value: str) -> bool:
    letters, digits = re.search(r"[A-Za-z]", value), re.search(r"\d", value)
    if not letters or not digits or _NO_SECRET.fullmatch(value):
        return False
    mixed = bool(re.search(r"[a-z]", value) and re.search(r"[A-Z]", value))
    odd = bool(re.search(r"[^\w-]", value))
    name = found["name"].lower()
    if name.endswith(("pw", "_pass", "_pwd")):
        # So short a name says little: "pw: Winter2026", but not "first_pass = run_tests2".
        return bool(found["link"].strip()) and not _NAME_IN_CODE.fullmatch(value)
    if not name.startswith(("pass", "pwd", "kennwort")):
        # Keys and tokens are long, and change between letters and digits again and again.
        return len(value) >= 16 and len(re.findall(r"[A-Za-z]\d|\d[A-Za-z]", value)) >= 3
    # Behind "is" or a colon stands a value. Without one, only what looks like nothing else.
    if found["link"].strip():
        return True
    return not _NAME_IN_CODE.fullmatch(value) and (mixed or odd or len(value) >= 10)
