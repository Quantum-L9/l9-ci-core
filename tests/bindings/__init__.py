"""The binding tests never reach GitHub.

The engine closes and merges pull requests, the fixtures carry the names of real
repositories, and a proxy can add real credentials to a test's request. The engine
sends those through ``urlopen``: a call that no stand-in answers fails its test here,
instead of being sent.
"""

from __future__ import annotations

import urllib.request


def _refuse(request: object, *_: object, **__: object) -> None:
    raise AssertionError(
        "a binding test sent a request that no stand-in answers: "
        f"{getattr(request, 'full_url', request)}"
    )


urllib.request.urlopen = _refuse  # type: ignore[assignment]
