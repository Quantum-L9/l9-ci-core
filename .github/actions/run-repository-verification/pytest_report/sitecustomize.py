"""Load the unittest report hook (CORE-UNITTEST-HOOK, ``l9_analyze_unittest``).

This directory is first on ``PYTHONPATH`` only while ``run-repository-
verification`` runs a reported phase, so this file shadows any
``sitecustomize`` the consumer's interpreter has. It therefore runs that one
too, after its own hook: the consumer's start-up is unchanged. Every error
here is swallowed; the report never fails a phase.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys


def _install_hook() -> None:
    try:
        import l9_analyze_unittest

        l9_analyze_unittest.install()
    except Exception:  # noqa: BLE001 — the report never fails a phase
        pass


def _is_hook_dir(directory: str) -> bool:
    return os.path.isfile(os.path.join(directory, "l9_analyze_unittest.py"))


def _chain() -> None:
    """Run the ``sitecustomize`` this one shadows, if there is one."""

    # Skip every directory holding a copy of this hook (the repository's own
    # and a pinned action's can both be on the path): chaining to another
    # copy would install again and chain back, without end.
    rest = [p for p in sys.path if not _is_hook_dir(os.path.abspath(p or os.curdir))]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    sys.modules["sitecustomize"] = module
    spec.loader.exec_module(module)


_install_hook()
_chain()
