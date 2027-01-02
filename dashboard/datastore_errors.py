"""A datastore's failure in words an operator can act on, whatever the driver said.

The drivers word the same outage many ways ("terminating connection due to administrator command",
"AsyncPostgreSQL: Failed to establish connection after 3 attempts", "Connection unavailable, a
reconnect ...") and name classes and hosts. The card shows one of three plain states; the driver's
text goes to the log only.
"""

from __future__ import annotations

import re
from typing import Final

from dashboard.url_redaction import redact_text


REFUSED: Final = "refused the connection"
NO_ANSWER: Final = "did not answer"
LOGIN_REJECTED: Final = "rejected the login"

_LOGIN_WORDS: Final = ("authentication failed", "authentication failure", "unauthorized", "not authorized", "invalid credentials", "access denied")
_SECRET = re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key)\s*[=:]\s*\S+")


def plain_datastore_error(error: BaseException) -> str:
    """One of three states for ``error``: the login was rejected, nothing answered in time, or the connection was refused."""
    names = {cls.__name__.lower() for cls in type(error).__mro__}
    text = str(error).lower()
    if any("autherror" in name or "unauthorized" in name for name in names) or any(word in text for word in _LOGIN_WORDS):
        return LOGIN_REJECTED
    if isinstance(error, TimeoutError) or any("timeout" in name for name in names) or "timed out" in text:
        return NO_ANSWER
    return REFUSED


def loggable_detail(error: BaseException) -> str:
    """The driver's text for the log: kept whole, but with secrets and URL credentials masked."""
    return redact_text(_SECRET.sub(r"\1=[redacted]", str(error)))
