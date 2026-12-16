#!/usr/bin/env python3
"""Render every mirror of Core's default SDK revision from one hand-written place.

Operator decision M13 PIN-1: ``.l9/sdk-compatibility.yaml`` ``default.revision``
is the only hand-written copy of the default l9-ci-sdk revision. Every other
place that has to carry it as a literal (an action input default, a script
constant, a workflow fallback, a contract file, a test constant) is a *mirror*
that this tool rewrites:

    python3 tools/render_sdk_pins.py            # rewrite every mirror
    python3 tools/render_sdk_pins.py --check    # verify, never write

An advance is therefore one manifest edit plus one render. ``--check`` exits
``1`` and names each drifted ``path:line`` when a mirror differs from the
manifest, so a hand edit of a mirror cannot pass self-CI.

Two mirrors are generated workflows, not single lines:

- ``nightly-sink.yml`` is re-rendered by ``tools/nightly_sink.py`` from
  ``central-semgrep.yml``, so its fallback and its steps digest follow.
- ``promotion-canary.yml``'s head side is re-rendered by
  ``tools/promotion_canary.py`` from the committed workflow's own embedded
  blocks (no git history needed). Its base leg, between the ``# --- base pins
  leg`` markers, is the base side of the comparison, rendered from
  ``origin/main``: it is not a mirror, and this tool never writes inside it.

Exit codes: ``0`` rendered or current, ``1`` ``--check`` found drift, ``2`` an
anchor is missing or ambiguous, or the manifest is unreadable.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import nightly_sink  # noqa: E402
import promotion_canary  # noqa: E402

MANIFEST = Path(".l9/sdk-compatibility.yaml")
SCAN = Path(".github/workflows/central-semgrep.yml")
ORG_CI = Path(".github/workflows/org-ci.yml")
SINK = Path(".github/workflows/nightly-sink.yml")
CANARY = Path(".github/workflows/promotion-canary.yml")
PROVISION_ACTION = Path(".github/actions/provision-sdk/action.yml")

SHA = r"[0-9a-f]{40}"
# The default block, exactly as the manifest writes it (one default, git source).
DEFAULT = re.compile(
    r"^default:\n"
    r"  source: git\n"
    r"  repository: https://github\.com/Quantum-L9/l9-ci-sdk\.git\n"
    rf"  revision: ({SHA})\n",
    re.MULTILINE,
)
# The scan's SDK fallback: `... outputs['sdk-revision'] || '<sha>' }}`.
FALLBACK = re.compile(
    rf"^(\s+sdk-revision: .*\['sdk-revision'\] \|\| ')({SHA})(' \}}\}})$"
)


class RenderError(Exception):
    """An anchor is missing or ambiguous, or the manifest is unreadable."""


class Mirror(NamedTuple):
    """One line in one file that carries the default revision as a literal.

    A NamedTuple, not a dataclass: the module must load through
    ``importlib.util.module_from_spec`` without a ``sys.modules`` entry.
    """

    path: Path
    pattern: re.Pattern[str]  # groups: (prefix, sha, suffix)


def _line(prefix: str, suffix: str = "") -> re.Pattern[str]:
    return re.compile(rf"^({prefix})({SHA})({suffix})$")


#: Single-line mirrors, each anchored to exactly one line of its file.
MIRRORS: tuple[Mirror, ...] = (
    Mirror(PROVISION_ACTION, _line(r"    default: ")),
    Mirror(
        Path(".github/actions/provision-sdk/provision.py"),
        _line(r'EXPECTED_REVISION = "', r'"'),
    ),
    Mirror(
        Path(".github/actions/provision-sdk/lock_runtime.py"),
        _line(r"      --revision "),
    ),
    Mirror(Path(".l9/artifact-protocol.yaml"), _line(r"  revision: ")),
    Mirror(Path(".l9/architecture.yaml"), _line(r"  revision: ")),
    Mirror(
        Path(".github/workflows/sdk-contract-check.yml"),
        _line(r"          sdk-revision: "),
    ),
    Mirror(
        Path(".github/workflows/sdk-contract-check.yml"),
        _line(r'          test "\$\{SDK_REVISION\}" =\s+"', r'"'),
    ),
    Mirror(SCAN, FALLBACK),
    # The reusable release scan's fallback (callers such as a consumer's
    # l9-release.yml pass no sdk-revision): CIA-CORE-SDK-PIN-2.1.1.
    Mirror(
        Path(".github/workflows/analyze-semgrep.yml"),
        _line(
            r"          sdk-revision: \$\{\{ inputs\.sdk-revision \|\| '",
            r"' \}\}",
        ),
    ),
    Mirror(
        Path("tests/provisioning/test_compatibility_manifest.py"),
        _line(r'EXPECTED_SHA = "', r'"'),
    ),
    Mirror(
        Path("tests/provisioning/test_required_cli_probing.py"),
        _line(r'SDK_V1 = "', r'"'),
    ),
    Mirror(
        Path("tests/provisioning/test_sdk_runtime_lock.py"),
        _line(r'SDK_REVISION = "', r'"'),
    ),
    Mirror(
        Path("tests/workflows/test_central_semgrep_required_instances.py"),
        _line(r'            "', r'",'),
    ),
)


def default_revision(root: Path) -> str:
    """``default.revision`` from the manifest: the one hand-written copy."""
    try:
        text = (root / MANIFEST).read_text(encoding="utf-8")
    except OSError as error:
        raise RenderError(f"{MANIFEST} unreadable: {error}") from error
    found = DEFAULT.findall(text)
    if len(found) != 1:
        raise RenderError(f"{MANIFEST} must declare exactly one git default revision")
    return found[0]


def _read(root: Path, path: Path) -> str:
    try:
        return (root / path).read_text(encoding="utf-8")
    except OSError as error:
        raise RenderError(f"{path} unreadable: {error}") from error


def _anchor(text: str, mirror: Mirror) -> int:
    """The 0-based index of the one line ``mirror`` names in ``text``."""
    hits = [i for i, line in enumerate(text.split("\n")) if mirror.pattern.match(line)]
    if len(hits) != 1:
        raise RenderError(
            f"{mirror.path}: expected one line matching {mirror.pattern.pattern!r}, "
            f"found {len(hits)}"
        )
    return hits[0]


def _rewrite(text: str, mirror: Mirror, revision: str) -> str:
    lines = text.split("\n")
    index = _anchor(text, mirror)
    lines[index] = mirror.pattern.sub(rf"\g<1>{revision}\g<3>", lines[index])
    return "\n".join(lines)


def _base_span(canary: str) -> range:
    """0-based line indexes of the canary's embedded base leg (not a mirror)."""
    begin = canary.find(promotion_canary.BASE_BEGIN)
    end = canary.find(promotion_canary.BASE_END, begin)
    if begin < 0 or end < 0:
        raise RenderError(f"{CANARY} carries no embedded base leg")
    first = canary.count("\n", 0, begin)
    last = canary.count("\n", 0, end + len(promotion_canary.BASE_END) - 1)
    return range(first, last + 1)


def expected(root: Path) -> dict[Path, str]:
    """Every mirrored file as the manifest's default renders it."""
    revision = default_revision(root)
    files: dict[Path, str] = {}
    for mirror in MIRRORS:
        text = files.get(mirror.path)
        if text is None:
            text = _read(root, mirror.path)
        files[mirror.path] = _rewrite(text, mirror, revision)
    scan = files[SCAN]
    org_ci = _read(root, ORG_CI)
    # The shadow pins are the target workspace's own (its nightly-full-suite.yml,
    # moved by its workflow-env bindings), never the pins of this tool's checkout.
    pins = nightly_sink.read_shadow_pins(root)
    files[SINK] = nightly_sink.render_workflow(scan, org_ci, pins)
    current = _read(root, CANARY)
    head_part = current.split(promotion_canary.BASE_BEGIN, 1)[0]
    try:
        files[CANARY] = promotion_canary.render(
            org_ci,
            promotion_canary.embedded_base(current),
            promotion_canary.embedded_provider(head_part),
            files[PROVISION_ACTION],
            scan,
        )
    except promotion_canary.CanaryError as error:
        raise RenderError(str(error)) from error
    return files


def rendered_locations(root: Path) -> list[tuple[str, int]]:
    """Every mirror line as ``(repository-relative path, 1-based line)``."""
    locations = [
        (mirror.path.as_posix(), _anchor(_read(root, mirror.path), mirror) + 1)
        for mirror in MIRRORS
    ]
    sink = _read(root, SINK)
    locations += [
        (SINK.as_posix(), i + 1)
        for i, line in enumerate(sink.split("\n"))
        if FALLBACK.match(line)
    ]
    canary = _read(root, CANARY)
    base = _base_span(canary)
    locations += [
        (CANARY.as_posix(), i + 1)
        for i, line in enumerate(canary.split("\n"))
        if FALLBACK.match(line) and i not in base
    ]
    return sorted(set(locations))


def drift(current: str, wanted: str) -> list[int]:
    """1-based line numbers of ``current`` that differ from ``wanted``."""
    have = current.split("\n")
    want = wanted.split("\n")
    if len(have) != len(want):
        import difflib  # noqa: PLC0415

        lines: list[int] = []
        matcher = difflib.SequenceMatcher(a=have, b=want, autojunk=False)
        for tag, a0, a1, _b0, _b1 in matcher.get_opcodes():
            if tag != "equal":
                lines.extend(range(a0 + 1, max(a1, a0 + 1) + 1))
        return sorted(set(lines))
    return [i + 1 for i, (a, b) in enumerate(zip(have, want, strict=True)) if a != b]


def _report(lines: Iterable[str], stream: Callable[[str], object]) -> None:
    for line in lines:
        stream(line)


def run(root: Path, check: bool) -> int:
    files = expected(root)
    revision = default_revision(root)
    if check:
        problems = []
        for path, wanted in sorted(files.items()):
            current = _read(root, path)
            for number in drift(current, wanted):
                problems.append(
                    f"::error file={path.as_posix()},line={number}::"
                    f"{path.as_posix()}:{number} does not render {MANIFEST} "
                    f"default {revision}; run python3 tools/render_sdk_pins.py"
                )
        if problems:
            _report(problems, print)
            return 1
        print(f"every SDK revision mirror renders {MANIFEST} default {revision}")
        return 0
    for path, wanted in sorted(files.items()):
        if _read(root, path) != wanted:
            (root / path).write_text(wanted, encoding="utf-8")
            print(f"wrote {path.as_posix()}")
    print(f"rendered {MANIFEST} default {revision}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="render_sdk_pins",
        description=f"Render every mirror of the default SDK revision from {MANIFEST}.",
    )
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--check", action="store_true", help="verify, never write")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return run(args.root.resolve(), args.check)
    except RenderError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
