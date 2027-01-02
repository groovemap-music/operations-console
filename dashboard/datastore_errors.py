"""A datastore's failure in words an operator can act on, whatever the driver said.

The drivers word the same outage many ways ("terminating connection due to administrator command",
"AsyncPostgreSQL: Failed to establish connection after 3 attempts", "Connection unavailable, a
reconnect ...") and name classes and hosts. One classifier, used by the datastore cards and by the
embeddings job, turns an error into a short steady cause by its SQLSTATE first (PostgreSQL's own
code for what went wrong), then by exception type. The driver's text goes to the log only.
"""

from __future__ import annotations

import re
from typing import Final

from dashboard.url_redaction import redact_text


LOGIN_REJECTED: Final = "rejected the login"
REFUSED: Final = "refused the connection"
NO_ANSWER: Final = "did not answer"
NO_ANSWER_IN_TIME: Final = "did not answer in time"
TOO_MANY_CONNECTIONS: Final = "has no free connections"
CANNOT_READ: Final = "cannot be read by the console's role (missing table or no grant)"
ANSWERED_WITH_ERROR: Final = "answered with an error; see the log"
UNEXPECTED: Final = "failed unexpectedly; see the log"

_LOGIN_TEXT: Final = ("authentication failed", "authentication failure", "unauthorized", "not authorized", "invalid credentials", "access denied")
_DOWN_TEXT: Final = (
    "refused",
    "terminating connection",
    "connection unavailable",
    "reconnect",
    "failed to establish connection",
    "connection reset",
    "connection closed",
    "server closed the connection",
    "could not connect",
    "connection failed",
    "unable to retrieve routing information",
    "name or service not known",
    "could not translate host name",
    "no route to host",
    "service unavailable",
)
_SECRET = re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)\s*[=:]\s*\S+")


def _by_sqlstate(sqlstate: str) -> str:
    if sqlstate.startswith("28"):
        return LOGIN_REJECTED
    if sqlstate.startswith("08") or sqlstate in {"57P01", "57P02", "57P03"}:
        return REFUSED  # down, restarting or starting up: not taking connections
    if sqlstate == "53300":
        return TOO_MANY_CONNECTIONS
    if sqlstate in {"42501", "42P01"}:
        return CANNOT_READ
    if sqlstate == "57014":
        return NO_ANSWER_IN_TIME
    return ANSWERED_WITH_ERROR


def classify_datastore_error(error: BaseException) -> str:
    """The steady cause of ``error``, one of this module's constants, read from its SQLSTATE before its type or text."""
    sqlstate = getattr(error, "sqlstate", None)
    if isinstance(sqlstate, str) and sqlstate:
        return _by_sqlstate(sqlstate)
    names = {cls.__name__.lower() for cls in type(error).__mro__}
    text = str(error).lower()
    if any("autherror" in name or "unauthorized" in name for name in names) or any(word in text for word in _LOGIN_TEXT):
        return LOGIN_REJECTED
    if isinstance(error, TimeoutError) or any("timeout" in name for name in names) or "timed out" in text:
        return NO_ANSWER
    if isinstance(error, OSError) or any(name in names for name in ("operationalerror", "serviceunavailable", "sessionexpired")):
        return REFUSED
    if any(word in text for word in _DOWN_TEXT):
        return REFUSED
    return UNEXPECTED


def loggable_detail(error: BaseException) -> str:
    """The driver's text for the log: kept whole, but with secrets and URL credentials masked."""
    return redact_text(_SECRET.sub(r"\1=[redacted]", str(error)))
