"""What scoped tests on pull requests would have run, and what they would have missed.

A shadow (CI-SELECTIVE-REUSE-01 P2, docs/scope-shadow.md): nothing runs, skips or is
judged because of it. Founder decision 2026-12-23: when it is unclear which tests a
change reaches, its tests are left to the nightly.

``record``  one nightly full-suite leg: replays the merges of the last day and a half
            with Core's selector (``tools/pr_test_scope.py``) and writes, for each, whether
            its tests would have run, were not needed, or would have been left to the
            nightly, beside the test files that failed this night.
``report``  the records of several nights together: how often tests would have run, their
            predicted time, and for each test file that started failing, whether a merge of
            that night would have run it.

It reads git and files only: no network, no token and no repository command.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import itertools
import json
import queue
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from l9_repo.contract import PR_TEST_BUDGET_CEILING_SECONDS  # noqa: E402

SCHEMA = "l9.scope-shadow/v1"
RECORD_FILE = "scope-shadow.json"
SELECTOR = Path(__file__).resolve().with_name("pr_test_scope.py")
#: What the selector loads beside itself, and what that loads in turn.
SELECTOR_LOADS = ("expected_tests.py", "pr_class.py")
#: The two readings of "clear": the selector's relaxed selection, and the same with a
#: changed workflow followed to the tests that read it instead of the whole suite. The
#: second is measured only: docs/pr-test-scope.md keeps it for Core's own test jobs,
#: because a consumer's workflow can decide which of its tests run.
RULES: dict[str, tuple[str, ...]] = {
    "relaxed": ("--relaxed",),
    "relaxed_workflows": ("--relaxed", "--follow-workflows"),
}
RULE_NOTES = {"relaxed_workflows": "measured only, not allowed for a consumer today"}
RUN, NONE, NIGHTLY, ERROR = "run", "none", "nightly", "error"
#: The selector named the tests, and nothing says how long they take: no test phase was
#: timed that night, so they may or may not have fitted the budget.
UNTIMED = "untimed"
#: How a test file that began to fail is judged, in the order the report lists it.
MISSED, POSSIBLE, NO_MERGE, UNREAD = "missed", "possible", "no_merge", "unread"
VERDICTS = (RUN, NIGHTLY, POSSIBLE, MISSED, NO_MERGE, UNREAD)
MAX_MERGES = 80
REPLAY_SECONDS = 240
WORKERS = 4
WORKFLOWS = ".github/workflows/"
SELECTOR_SECONDS = 60
TEST_PHASES = ("test", "test-fast")
#: pytest's exit codes of a session that ran to its end: passed, failed, no test.
ENDED = (0, 1, 5)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=SELECTOR_SECONDS,
    ).stdout


def _window(
    history: Path, revision: str, since: int = 0
) -> tuple[list[tuple[str, str]], int]:
    """The merges on the branch since ``since`` as ``(commit, first parent)``, newest
    first, and how many commits of the window have no parent in ``history``.

    A shallow history that ends inside the window leaves one: what it changed is
    unknown, and so is every merge before it. A repository's own first commit changed
    nothing a selector could read, and is not one."""

    lines = _git(
        history, "log", "--first-parent", "--format=%ct %H %P", revision
    ).splitlines()
    rows = itertools.takewhile(
        lambda row: int(row[0]) >= since, (line.split() for line in lines)
    )
    found = [row[1:] for row in rows]
    pairs = [(shas[0], shas[1]) for shas in found if len(shas) > 1]
    boundary = Path(_git(history, "rev-parse", "--absolute-git-dir").strip(), "shallow")
    shallow = boundary.read_text("utf-8").split() if boundary.is_file() else []
    return pairs, sum(shas[0] in shallow for shas in found if len(shas) == 1)


def merges(history: Path, revision: str, since: int = 0) -> list[tuple[str, str]]:
    """``(commit, first parent)`` of each merge since ``since``, newest first."""

    return _window(history, revision, since)[0]


def decide(selection: dict[str, Any], seconds: float | None) -> dict[str, Any]:
    """One selection as the pull request would have used it."""

    selected = sorted(selection.get("selected") or [])
    total = selection.get("total") or 0
    predicted = (
        round(seconds * len(selected) / total, 1)
        if seconds is not None and total
        else None
    )
    decision: dict[str, Any] = {
        "decision": RUN if selected else NONE,
        "reason": selection.get("reason"),
        "selected": selected,
        "total": total,
        "predicted_seconds": predicted,
    }
    if selection.get("mode") == "full":
        decision.update(decision=NIGHTLY, cause="unclear", predicted_seconds=None)
    elif selected and predicted is None:
        decision.update(decision=UNTIMED)
    elif predicted is not None and predicted > PR_TEST_BUDGET_CEILING_SECONDS:
        decision.update(decision=NIGHTLY, cause="over_budget")
    return decision


def _select(tree: Path, base: str, head: str, options: Sequence[str]) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-I", str(SELECTOR), "--workspace", str(tree),
         "--base", base, "--head", head, *options],
        capture_output=True,
        text=True,
        check=False,
        timeout=SELECTOR_SECONDS,
    )  # fmt: skip
    selection = json.loads(done.stdout)
    if not isinstance(selection, dict) or "mode" not in selection:
        raise ValueError("the selector printed no decision")
    return selection


def _replay_one(
    tree: Path, commit: str, parent: str, seconds: float | None
) -> dict[str, Any]:
    """One merge under each rule, in a work tree of its own."""

    rules: dict[str, dict[str, Any]] = {}
    try:
        _git(tree, "checkout", "-q", "--force", "--detach", commit)
        changed = _git(tree, "diff", "--name-only", parent, commit).splitlines()
        for rule, options in RULES.items():
            if rules and not any(path.startswith(WORKFLOWS) for path in changed):
                # The rules differ only in how they read a changed workflow.
                rules[rule] = rules["relaxed"]
                continue
            rules[rule] = decide(_select(tree, parent, commit, options), seconds)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        failed = {"decision": ERROR, "reason": type(error).__name__}
        rules = {rule: rules.get(rule, failed) for rule in RULES}
    return {"revision": commit, "parent": parent, "rules": rules}


def _holds(history: Path, revision: str) -> bool:
    try:
        _git(history, "cat-file", "-e", f"{revision}^{{commit}}")
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def replay(
    history: Path,
    revision: str,
    seconds: float | None,
    limit: float = REPLAY_SECONDS,
    since: int = 0,
) -> dict[str, Any]:
    """Every merge since ``since`` under each rule, a few at a time, newest first."""

    found, cut = _window(history, revision, since)
    chosen, rows = found[:MAX_MERGES], []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="l9-scope-shadow-") as directory:
        trees: queue.SimpleQueue[Path] = queue.SimpleQueue()
        for number in range(min(WORKERS, len(chosen))):
            tree = Path(directory, str(number))
            _git(history, "worktree", "add", "-q", "--detach", str(tree), revision)
            trees.put(tree)

        def one(pair: tuple[str, str]) -> dict[str, Any] | None:
            if time.monotonic() - started > limit:
                return None
            tree = trees.get()
            try:
                return _replay_one(tree, *pair, seconds)
            finally:
                trees.put(tree)

        with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
            rows = [row for row in pool.map(one, chosen) if row is not None]
    return {
        "status": "partial" if cut else "known",
        "reason": "the fetched history ends inside the window" if cut else None,
        "merges": rows,
        "not_replayed": len(found) + cut - len(rows),
    }


def night(
    history: Path, workspace: Path, revision: str, since: int, seconds: float | None
) -> dict[str, Any]:
    """:func:`replay`, or why there is nothing to replay. ``since`` is the start of the
    fetched window: a head older than it had no merge, and the fetch rightly held none."""

    empty: dict[str, Any] = {"merges": [], "not_replayed": 0}
    try:
        if _holds(history, revision):
            return replay(history, revision, seconds, since=since)
        committed = int(_git(workspace, "show", "-s", "--format=%ct", revision))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"status": "unknown", "reason": type(error).__name__, **empty}
    if committed < since:
        return {"status": "known", "reason": "no merge in the window", **empty}
    return {"status": "unknown", "reason": "the history was not fetched", **empty}


def _test_sessions(receipt: Path) -> list[dict[str, Any]]:
    """The night's test-phase sessions. Another phase's never stand in for them."""

    paths = [Path(receipt, f"pytest-sessions-{phase}.jsonl") for phase in TEST_PHASES]
    lines = [
        json.loads(line)
        for path in paths
        if path.is_file()
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    return [line for line in lines if line.get("role") == "session"]


def failing_files(receipt: Path, workspace: Path) -> list[str] | None:
    """The test files with a failed or errored test this night, repository-relative;
    ``None`` when the test phase does not say how every test it collected ended: no
    session, a file that could not be imported, a stop before the end."""

    failing: set[str] = set()
    collected: set[str] = set()
    ran: set[str] = set()
    sessions = _test_sessions(receipt)
    for session in sessions:
        outcomes = session.get("outcomes")
        if (
            not isinstance(outcomes, dict)
            or session.get("collection_errors") != 0
            or session.get("exitstatus") not in ENDED
        ):
            return None
        root = Path(str(session.get("rootdir") or workspace))
        prefix = (
            root.relative_to(workspace) if root.is_relative_to(workspace) else Path()
        )
        items, unreported, bad = (
            {PurePosixPath(prefix, str(node)).as_posix() for node in nodes}
            for nodes in (
                session["items"],
                outcomes["unreported"],
                [*outcomes["failed"], *outcomes["errored"]],
            )
        )
        collected |= items
        ran |= items - unreported
        failing |= {node.split("::", 1)[0] for node in bad}
    # A session that only collected is made whole by the one that ran its tests.
    return sorted(failing) if sessions and collected <= ran else None


def test_seconds(durations: Path) -> float | None:
    """The night's test phase, the scale of every prediction."""

    try:
        phases = json.loads(durations.read_text(encoding="utf-8"))["phases"]
        found = [float(p["seconds"]) for p in phases if p["phase"] in TEST_PHASES]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return found[-1] if found else None


def selector_digest() -> str | None:
    """The code that selected: the selector and every module it loads."""

    digest = hashlib.sha256()
    try:
        for path in (SELECTOR, *map(SELECTOR.with_name, SELECTOR_LOADS)):
            digest.update(path.read_bytes())
    except OSError:
        return None
    return digest.hexdigest()


def record(arguments: argparse.Namespace) -> int:
    seconds = test_seconds(Path(arguments.durations))
    try:
        failing = failing_files(Path(arguments.receipt), Path(arguments.workspace))
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        failing = None
    document = {
        "schema": SCHEMA,
        "repository": arguments.repository,
        "revision": arguments.revision,
        "run_id": arguments.run_id,
        "run_attempt": arguments.attempt,
        "core_revision": arguments.core_revision,
        "selector_sha256": selector_digest(),
        "budget_seconds": PR_TEST_BUDGET_CEILING_SECONDS,
        "test_seconds": seconds,
        "failing_files": failing,
        **night(
            Path(arguments.history),
            Path(arguments.workspace),
            arguments.revision,
            arguments.since,
            seconds,
        ),
    }
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", "utf-8")
    counts = Counter(row["rules"]["relaxed"]["decision"] for row in document["merges"])
    print(
        f"- Scoped tests, shadow: {len(document['merges'])} merge(s): "
        f"{counts[RUN]} would run tests, {counts[UNTIMED]} would if they fit the "
        f"budget (no test phase was timed), {counts[NONE]} need none, "
        f"{counts[NIGHTLY]} left to the nightly, {counts[ERROR]} unreadable"
    )
    return 0


# --- report --------------------------------------------------------------------


def load(directory: Path) -> dict[str, list[dict[str, Any]]]:
    """Each repository's records, oldest night first; the last attempt of a run wins."""

    nights: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for path in sorted(directory.rglob(RECORD_FILE)):
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("schema") != SCHEMA:
            raise ValueError(f"{path} is not {SCHEMA}")
        runs, run = nights[document["repository"]], int(document["run_id"])
        if run not in runs or int(runs[run]["run_attempt"]) < int(
            document["run_attempt"]
        ):
            runs[run] = document
    return {name: [runs[run] for run in sorted(runs)] for name, runs in nights.items()}


def judge_failure(
    path: str, rows: Iterable[dict[str, Any]], rule: str, gap: bool = False
) -> str:
    """How the night's merges would have treated a test file that began to fail.
    ``gap``: some merges of that time were not replayed.

    ``run``       one of them would have run it.
    ``missed``    every merge had a clear selection, and none held the file.
    ``possible``  one merge's clear selection left the file out, and another merge was
                  unclear, untimed or not replayed: either may have broken it.
    ``nightly``   every merge that could have broken it left its tests to the nightly.
    ``no_merge``  there was no merge. ``unread``: nobody could say, for the same reason
                  as ``gap``."""

    decisions = [row["rules"][rule] for row in rows]
    if not decisions:
        return UNREAD if gap else NO_MERGE
    if any(d["decision"] == RUN and path in d["selected"] for d in decisions):
        return RUN
    clear = [d for d in decisions if d["decision"] in (RUN, NONE)]
    if len(clear) == len(decisions) and not gap:
        return MISSED
    untimed = [d for d in decisions if d["decision"] == UNTIMED]
    left_out = clear or any(path not in d["selected"] for d in untimed)
    return POSSIBLE if left_out else NIGHTLY


def _new_failures(
    records: Sequence[dict[str, Any]], fresh: Sequence[list[dict[str, Any]]], rule: str
) -> dict[str, list[str]]:
    """Each test file that failed on a night and not on the last one before it whose
    outcomes are known, by :func:`judge_failure` over the merges in between."""

    failures: dict[str, list[str]] = defaultdict(list)
    before: list[str] | None = None
    since: list[dict[str, Any]] = []
    gap = False
    for night, rows in zip(records, fresh, strict=True):
        since += rows
        gap = gap or night["status"] != "known" or night["not_replayed"] > 0
        failing = night["failing_files"]
        if failing is None:
            continue
        for path in sorted(set(failing) - set(failing if before is None else before)):
            failures[judge_failure(path, since, rule, gap)].append(path)
        before, since, gap = failing, [], False
    return failures


def summarize(records: Sequence[dict[str, Any]], rule: str) -> dict[str, Any]:
    """One repository under one rule. Nights overlap, so a merge counts once, on the
    first night that saw it."""

    seen: set[str] = set()
    fresh: list[list[dict[str, Any]]] = []
    for night in records:
        fresh.append([row for row in night["merges"] if row["revision"] not in seen])
        seen.update(row["revision"] for row in fresh[-1])
    decisions = [row["rules"][rule] for rows in fresh for row in rows]
    predicted = [
        d["predicted_seconds"]
        for d in decisions
        if d["decision"] == RUN and d["predicted_seconds"] is not None
    ]
    status = Counter(night["status"] for night in records)
    return {
        "nights": len(records),
        "decisions": dict(Counter(d["decision"] for d in decisions)),
        "causes": dict(
            Counter(d["cause"] for d in decisions if d["decision"] == NIGHTLY)
        ),
        "median_seconds": round(statistics.median(predicted), 1) if predicted else None,
        "longest_seconds": max(predicted, default=None),
        "total_minutes": round(sum(predicted) / 60, 1),
        "new_failures": dict(_new_failures(records, fresh, rule)),
        "not_replayed": sum(night["not_replayed"] for night in records),
        "nights_without_history": status["unknown"],
        "nights_with_partial_history": status["partial"],
        "nights_without_outcomes": sum(
            night["failing_files"] is None for night in records
        ),
        "selectors": dict(
            Counter(str(night.get("selector_sha256"))[:12] for night in records)
        ),
    }


def _gaps(name: str, row: dict[str, Any]) -> str | None:
    """What the row's numbers leave out, or None."""

    parts = [
        f"{count} {what}"
        for count, what in (
            (row["not_replayed"], "merge(s) not replayed"),
            (row["decisions"].get(ERROR, 0), "unreadable"),
            (row["nights_without_history"], "night(s) without history"),
            (row["nights_with_partial_history"], "with part of their history"),
            (row["nights_without_outcomes"], "without test outcomes"),
        )
        if count
    ]
    return f"- {name}: {', '.join(parts)}" if parts else None


def _mixed(name: str, row: dict[str, Any]) -> str | None:
    """The selectors a row adds together, or None for one."""

    if len(row["selectors"]) < 2:
        return None
    nights = ", ".join(f"{n} night(s) by {s}" for s, n in row["selectors"].items())
    return f"- {name}: {nights}"


def markdown(report: dict[str, dict[str, Any]]) -> str:
    lines = []
    for rule, repositories in report.items():
        note = f" ({RULE_NOTES[rule]})" if rule in RULE_NOTES else ""
        lines += [
            f"## Rule `{rule}`{note}",
            "",
            "| Repository | Nights | Run | None needed | Nightly: unclear | "
            "Nightly: over budget | Untimed | Median s | Longest s | Total min | "
            "New failing files: run / left to the nightly / possibly missed / missed / "
            "no merge / merges not read |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        rows = sorted(repositories.items())
        for name, row in rows:
            found, failed = row["decisions"], row["new_failures"]
            cells = [
                name, row["nights"], found.get(RUN, 0), found.get(NONE, 0),
                row["causes"].get("unclear", 0), row["causes"].get("over_budget", 0),
                found.get(UNTIMED, 0),
                row["median_seconds"], row["longest_seconds"], row["total_minutes"],
                " / ".join(str(len(failed.get(verdict, ()))) for verdict in VERDICTS),
            ]  # fmt: skip
            lines.append(
                "| " + " | ".join("–" if c is None else str(c) for c in cells) + " |"
            )
        gaps = [text for name, row in rows if (text := _gaps(name, row))]
        lines += ["", "Not measured:", *(gaps or ["- nothing"]), ""]
        if mixed := [text for name, row in rows if (text := _mixed(name, row))]:
            lines += ["Rows that add different selectors together:", *mixed, ""]
    return "\n".join(lines)


def report(arguments: argparse.Namespace) -> int:
    nights = load(Path(arguments.directory))
    if not nights:
        print(f"no {RECORD_FILE} under {arguments.directory}", file=sys.stderr)
        return 1
    result = {
        rule: {name: summarize(records, rule) for name, records in nights.items()}
        for rule in RULES
    }
    if arguments.json:
        print(json.dumps(result, indent=1, sort_keys=True))
    else:
        print(markdown(result))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("record", help="one nightly leg")
    for name in ("history", "workspace", "receipt", "durations", "repository",
                 "revision", "run-id", "attempt", "core-revision", "output"):  # fmt: skip
        one.add_argument(f"--{name}", required=True)
    one.add_argument("--since", required=True, type=int, help="epoch seconds")
    one.set_defaults(run=record)
    many = commands.add_parser("report", help="the records of several nights")
    many.add_argument("directory")
    many.add_argument("--json", action="store_true")
    many.set_defaults(run=report)
    arguments = parser.parse_args(argv)
    return int(arguments.run(arguments))


if __name__ == "__main__":
    sys.exit(main())
