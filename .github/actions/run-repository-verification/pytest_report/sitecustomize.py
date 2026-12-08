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


def _chain() -> None:
    """Run the ``sitecustomize`` this one shadows, if there is one."""

    here = os.path.dirname(os.path.abspath(__file__))
    rest = [p for p in sys.path if os.path.abspath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None or spec.origin == os.path.abspath(__file__):
        return
    module = importlib.util.module_from_spec(spec)
    sys.modules["sitecustomize"] = module
    spec.loader.exec_module(module)


_install_hook()
_chain()
