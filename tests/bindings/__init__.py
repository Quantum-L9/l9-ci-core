"""The binding tests never reach GitHub.

The engine closes and merges pull requests, the fixtures carry the names of real
repositories, and a proxy can add real credentials to a test's request. The engine
sends those through ``urlopen``: a call that no stand-in answers fails its test here,
instead of being sent.

A read that fails is asked again after a pause (``remote.send``). No test waits
for it: the pause is stood in for here too, and ``test_read_retry.py`` measures it.
"""

from __future__ import annotations

import pathlib
import sys
import urllib.request

TOOLS = str(pathlib.Path(__file__).resolve().parents[2] / "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

from l9_bindings import remote  # noqa: E402


def _refuse(request: object, *_: object, **__: object) -> None:
    raise AssertionError(
        "a binding test sent a request that no stand-in answers: "
        f"{getattr(request, 'full_url', request)}"
    )


urllib.request.urlopen = _refuse  # type: ignore[assignment]
remote._sleep = lambda seconds: None  # type: ignore[assignment]
