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
#: The two readings of "clear": the selector's relaxed selection, and the same with a
#: changed workflow followed to the tests that read it instead of the whole suite.
RULES: dict[str, tuple[str, ...]] = {
    "relaxed": ("--relaxed",),
    "relaxed_workflows": ("--relaxed", "--follow-workflows"),
}
RUN, NONE, NIGHTLY, ERROR = "run", "none", "nightly", "error"
MAX_MERGES = 80
REPLAY_SECONDS = 240
WORKERS = 4
WORKFLOWS = ".github/workflows/"
SELECTOR_SECONDS = 60
TEST_PHASES = ("test", "test-fast")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=SELECTOR_SECONDS,
    ).stdout


def merges(history: Path, revision: str) -> list[tuple[str, str]]:
    """``(commit, first parent)`` on the branch, newest first. The oldest fetched commit
    has no parent in a shallow history, and is left to the night before."""

    lines = _git(
        history,
        "log",
        "--first-parent",
        f"--max-count={MAX_MERGES + 1}",
        "--format=%H %P",
        revision,
    ).splitlines()
    found = [line.split() for line in lines]
    return [(shas[0], shas[1]) for shas in found if len(shas) > 1]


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
    history: Path, revision: str, seconds: float | None, limit: float = REPLAY_SECONDS
) -> dict[str, Any]:
    """Every merge in ``history`` under each rule, a few at a time, newest first."""

    found = merges(history, revision)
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
        "status": "known",
        "reason": None,
        "merges": rows,
        "not_replayed": len(found) - len(rows),
    }


def night(
    history: Path, workspace: Path, revision: str, since: int, seconds: float | None
) -> dict[str, Any]:
    """:func:`replay`, or why there is nothing to replay. ``since`` is the start of the
    fetched window: a head older than it had no merge, and the fetch rightly held none."""

    empty: dict[str, Any] = {"merges": [], "not_replayed": 0}
    try:
        if _holds(history, revision):
            return replay(history, revision, seconds)
        committed = int(_git(workspace, "show", "-s", "--format=%ct", revision))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"status": "unknown", "reason": type(error).__name__, **empty}
    if committed < since:
        return {"status": "known", "reason": "no merge in the window", **empty}
    return {"status": "unknown", "reason": "the history was not fetched", **empty}


def failing_files(receipt: Path, workspace: Path) -> list[str] | None:
    """The test files with a failed or errored test this night, repository-relative;
    ``None`` when the leg recorded no outcomes."""

    failing: set[str] = set()
    known = False
    for path in sorted(receipt.glob("pytest-sessions-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            session = json.loads(line)
            outcomes = session.get("outcomes")
            if session.get("role") != "session" or not isinstance(outcomes, dict):
                continue
            known = True
            root = Path(str(session.get("rootdir") or workspace))
            prefix = (
                root.relative_to(workspace)
                if root.is_relative_to(workspace)
                else Path()
            )
            for node in [*outcomes.get("failed", ()), *outcomes.get("errored", ())]:
                failing.add(
                    PurePosixPath(prefix, str(node).split("::", 1)[0]).as_posix()
                )
    return sorted(failing) if known else None


def test_seconds(durations: Path) -> float | None:
    """The night's test phase, the scale of every prediction."""

    try:
        phases = json.loads(durations.read_text(encoding="utf-8"))["phases"]
        found = [float(p["seconds"]) for p in phases if p["phase"] in TEST_PHASES]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return found[-1] if found else None


def record(arguments: argparse.Namespace) -> int:
    seconds = test_seconds(Path(arguments.durations))
    try:
        failing = failing_files(Path(arguments.receipt), Path(arguments.workspace))
    except (OSError, ValueError, AttributeError):
        failing = None
    document = {
        "schema": SCHEMA,
        "repository": arguments.repository,
        "revision": arguments.revision,
        "run_id": arguments.run_id,
        "run_attempt": arguments.attempt,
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
        f"{counts[RUN]} would run tests, {counts[NONE]} need none, "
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


def judge_failure(path: str, rows: Iterable[dict[str, Any]], rule: str) -> str:
    """How the night's merges would have treated a test file that began to fail:
    ``run`` by one of them, else ``nightly`` when one left its tests to the nightly,
    else ``missed``; ``no_merge`` when none was replayed."""

    decisions = [row["rules"][rule] for row in rows]
    if not decisions:
        return "no_merge"
    if any(d["decision"] == RUN and path in d["selected"] for d in decisions):
        return RUN
    if any(d["decision"] in (NIGHTLY, ERROR) for d in decisions):
        return NIGHTLY
    return "missed"


def summarize(records: Sequence[dict[str, Any]], rule: str) -> dict[str, Any]:
    """One repository under one rule. Nights overlap, so a merge counts once, on the
    first night that saw it."""

    seen: set[str] = set()
    decisions: Counter[str] = Counter()
    causes: Counter[str] = Counter()
    failures: dict[str, list[str]] = defaultdict(list)
    predicted: list[float] = []
    before: list[str] | None = None
    # The merges since the last night whose outcomes are known.
    since: list[dict[str, Any]] = []
    for night in records:
        fresh = [row for row in night["merges"] if row["revision"] not in seen]
        seen.update(row["revision"] for row in fresh)
        since += fresh
        for row in fresh:
            decision = row["rules"][rule]
            decisions[decision["decision"]] += 1
            if decision["decision"] == NIGHTLY:
                causes[decision["cause"]] += 1
            if (
                decision["decision"] == RUN
                and decision["predicted_seconds"] is not None
            ):
                predicted.append(decision["predicted_seconds"])
        failing = night["failing_files"]
        if failing is None:
            continue
        if before is not None:
            for path in sorted(set(failing) - set(before)):
                failures[judge_failure(path, since, rule)].append(path)
        before, since = failing, []
    return {
        "nights": len(records),
        "decisions": dict(decisions),
        "causes": dict(causes),
        "median_seconds": round(statistics.median(predicted), 1) if predicted else None,
        "longest_seconds": max(predicted, default=None),
        "total_minutes": round(sum(predicted) / 60, 1),
        "new_failures": dict(failures),
        "not_replayed": sum(night["not_replayed"] for night in records),
        "nights_without_history": sum(night["status"] != "known" for night in records),
        "nights_without_outcomes": sum(
            night["failing_files"] is None for night in records
        ),
    }


def markdown(report: dict[str, dict[str, Any]]) -> str:
    lines = []
    for rule, repositories in report.items():
        lines += [
            f"## Rule `{rule}`",
            "",
            "| Repository | Nights | Run | None needed | Nightly: unclear | "
            "Nightly: over budget | Median s | Longest s | Total min | "
            "New failing files: run / left to the nightly / missed / no merge |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name, row in sorted(repositories.items()):
            found, failed = row["decisions"], row["new_failures"]
            counts = [
                len(failed.get(k, ())) for k in (RUN, NIGHTLY, "missed", "no_merge")
            ]
            cells = [
                name, row["nights"], found.get(RUN, 0), found.get(NONE, 0),
                row["causes"].get("unclear", 0), row["causes"].get("over_budget", 0),
                row["median_seconds"], row["longest_seconds"], row["total_minutes"],
                " / ".join(map(str, counts)),
            ]  # fmt: skip
            lines.append(
                "| " + " | ".join("–" if c is None else str(c) for c in cells) + " |"
            )
        gaps = [
            f"- {name}: {row['not_replayed']} merge(s) not replayed, "
            f"{found} unreadable, {row['nights_without_history']} night(s) without "
            f"history, {row['nights_without_outcomes']} without test outcomes"
            for name, row in sorted(repositories.items())
            if (found := row["decisions"].get(ERROR, 0))
            or row["not_replayed"]
            or row["nights_without_history"]
            or row["nights_without_outcomes"]
        ]
        lines += ["", "Not measured:", *(gaps or ["- nothing"]), ""]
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
                 "revision", "run-id", "attempt", "output"):  # fmt: skip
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
