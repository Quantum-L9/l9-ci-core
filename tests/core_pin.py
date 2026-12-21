"""The Core revision Core's own workflows pin, read from ``org-ci.yml``.

Core's self-pins advance through the binding engine (core-self binding,
AGENTS.md section 84): one engine-authored pull request rewrites every
workflow pin and re-renders the generated workflows, and nothing else. A test
that spelled the SHA would make that pull request change tests too, so tests
that check a pin read it from here. ``org-ci.yml`` pins exactly one revision
(``tools/advance_core_action_pins.py --check`` and ``core_ref.self_candidate``
both refuse anything else), and that revision is the qualified one.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TOOL = ROOT / "tools" / "advance_core_action_pins.py"
_ORG_CI = ROOT / ".github" / "workflows" / "org-ci.yml"


def _qualified() -> str:
    spec = importlib.util.spec_from_file_location("advance_core_action_pins", _TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    revisions = {sha for _, sha in module.pins(_ORG_CI.read_text(encoding="utf-8"))}
    if len(revisions) != 1:
        raise AssertionError(f"org-ci.yml pins Core at {sorted(revisions)}, not one")
    (revision,) = revisions
    if not module.FULL_SHA.fullmatch(revision):
        raise AssertionError(f"org-ci.yml pins Core at {revision!r}, not a full SHA")
    return revision


#: The one full SHA every Core self-pin in org-ci.yml names.
CORE_PIN = _qualified()
