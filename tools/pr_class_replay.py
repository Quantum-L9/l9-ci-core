#!/usr/bin/env python3
"""Replay a pr-classes change over merged pull requests (CI-CLASS, Shadow opt-in 2).

Every class or opt-in configuration PR carries a replay table: for each
opted-in repository's last merged pull requests, the class counts under the
old ``.l9/pr-classes.json`` and the new one, and the pull requests whose class
changes. This tool computes it with the classifier itself,
``pr_class._class_of_diff``, over each merge commit: base ``<merge>^1``, head
``<merge>``, the repository's real file modes, as ``on`` would see it.

    python3 tools/pr_class_replay.py --repository Quantum-L9/Cursor-Governance \\
        --root <checkout> --old <old pr-classes.json> --new <new pr-classes.json> \\
        --prs <file of "number<TAB>merge-sha" lines>

The pull-request list is an input, so the tool never reaches the network; the
checkout must hold each merge commit and its first parent. A merge it cannot
classify is reported with its reason, never dropped. Output is Markdown.
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pr_class  # noqa: E402

UNCLASSED = "unclassed"
ROOT = Path(__file__).resolve().parent.parent


def confined(path: Path) -> Path:
    """``path`` resolved, refused unless it lies under an allowed directory.

    A CLI path names a configuration or pull-request list to read. It must
    resolve inside Core's checkout, the working directory, the runner's temp
    directory or the system temp directory; a path that escapes them is
    refused, never followed.
    """
    resolved = Path(os.path.realpath(path))
    roots = [ROOT, Path.cwd(), Path(tempfile.gettempdir())]
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp:
        roots.append(Path(runner_temp))
    for root in roots:
        base = Path(os.path.realpath(root))
        if resolved == base or resolved.is_relative_to(base):
            return resolved
    raise pr_class.ClassError(
        f"{path} is outside Core, the working and temp directories"
    )


def policy_for(config_path: Path, repository: str) -> pr_class.Policy:
    """The repository's lists from a configuration, whatever its mode."""

    config = pr_class.load_config(config_path)
    repositories = config["repositories"]
    assert isinstance(repositories, dict)
    lowered = {key.lower(): key for key in repositories}
    key = lowered.get(repository.lower())
    if key is None:
        return pr_class.Policy(mode="off")
    return pr_class._policy(key, repositories[key])


def classify_merge(root: Path, policy: pr_class.Policy, merge: str) -> tuple[str, str]:
    """``(class, reason)`` of one merge commit against its first parent."""

    if policy.mode == "off":
        return "code", "repository not opted in"
    try:
        base = pr_class._git(root, "rev-parse", f"{merge}^1").decode().strip()
        result = pr_class.Result()
        pr_class._class_of_diff(root, policy, base, merge, result)
    except pr_class.ClassError as error:
        return UNCLASSED, str(error)
    return result.pr_class, result.reason


def read_prs(path: Path) -> list[tuple[int, str]]:
    prs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        number, merge = line.split("\t")[:2]
        prs.append((int(number), merge.strip()))
    return prs


def replay(
    root: Path,
    old: pr_class.Policy,
    new: pr_class.Policy,
    prs: Sequence[tuple[int, str]],
) -> list[tuple[int, str, str, str, str, str]]:
    rows = []
    for number, merge in prs:
        before, why_before = classify_merge(root, old, merge)
        after, why_after = classify_merge(root, new, merge)
        rows.append((number, merge, before, after, why_before, why_after))
    return rows


def render(repository: str, rows: Sequence[tuple[int, str, str, str, str, str]]) -> str:
    classes = [*pr_class.CLASSES, UNCLASSED]
    old = collections.Counter(row[2] for row in rows)
    new = collections.Counter(row[3] for row in rows)
    numbers = [row[0] for row in rows]
    lines = [
        f"#### {repository}: {len(rows)} merged pull requests "
        f"(#{min(numbers)}..#{max(numbers)})"
        if rows
        else f"#### {repository}: none",
        "",
        "| Class | Old file | New file |",
        "|---|---:|---:|",
    ]
    for name in classes:
        if old[name] or new[name]:
            lines.append(f"| {name} | {old[name]} | {new[name]} |")
    changed = [row for row in rows if row[2] != row[3]]
    lines += ["", f"Pull requests that change class: {len(changed)}", ""]
    if changed:
        lines += ["| PR | Old | New | New reason |", "|---|---|---|---|"]
        for number, _, before, after, _, why_after in sorted(changed):
            lines.append(f"| #{number} | {before} | {after} | {why_after} |")
    unclassed = [row for row in rows if UNCLASSED in (row[2], row[3])]
    if unclassed:
        lines += ["", "Merges the classifier could not class:", ""]
        for number, merge, _, _, why_before, why_after in unclassed:
            lines.append(f"- #{number} `{merge[:12]}`: {why_before or why_after}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--old", required=True, type=Path)
    parser.add_argument("--new", required=True, type=Path)
    parser.add_argument("--prs", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        old = policy_for(confined(args.old), args.repository)
        new = policy_for(confined(args.new), args.repository)
        prs = read_prs(confined(args.prs))
    except pr_class.ClassError as error:
        print(f"pr-class-replay: {error}", file=sys.stderr)
        return 1
    rows = replay(args.root, old, new, prs)
    sys.stdout.write(render(args.repository, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
