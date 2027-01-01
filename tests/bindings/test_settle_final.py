"""A settle wait stops at once for a proposal that cannot turn green (2026-12-29).

Over 2026-12-22..29 the scheduled converge run held 51 of 803 jobs for the whole
2700 s wait on proposals whose workflows had already completed red, or that
conflicted with their base: nothing could change on those heads. Such a refusal
is final (``converge._Final``) and gets the deadline's verdict immediately.
These tests hold: red-and-complete and conflicted return without sleeping, with
the verdict the deadline gives; still running, not started, unreadable and
ambiguous keep waiting exactly as before; and no final proposal is ever merged
or closed.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import pathlib
import sys
import unittest
import unittest.mock as mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
if str(ROOT / "tests" / "bindings") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests" / "bindings"))

import test_settle_wait  # noqa: E402
from l9_bindings import converge, impact, report  # noqa: E402
from test_auto_merge import HEAD, LIBRARY, REQUIRED  # noqa: E402
from test_settle import Proposal  # noqa: E402
from test_settle import run as settle_once  # noqa: E402
from test_settle_wait import Timeline, merges, run  # noqa: E402

CI = ".github/workflows/ci.yml"
LINT = ".github/workflows/lint.yml"
WAIT = converge.MAX_SETTLE_WAIT
CONFLICT = "merge conflict between base and head"


def workflow(path: str, status: str, conclusion: str | None = None) -> dict:
    return {
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-29T00:00:00Z",
    }


RED = workflow(CI, "completed", "failure")
GREEN = workflow(LINT, "completed", "success")
RUNNING = workflow(LINT, "in_progress")
QUEUED = workflow(CI, "queued")


class Runs(Timeline):
    """A proposal whose workflow runs can change, fail to read, or not parse."""

    def __init__(
        self,
        states: list[str | None],
        *,
        listings: list[object] | None = None,
        update: str | None = None,
        **shape: object,
    ) -> None:
        super().__init__(states, **shape)
        self.listings = list(listings or [])
        self.update = update

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        if method == "GET" and "/actions/runs?head_sha=" in url and self.listings:
            self.calls.append((method, url, payload))
            listing = (
                self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
            )
            if isinstance(listing, Exception):
                raise listing
            return 200, listing  # type: ignore[return-value]
        if method == "PUT" and url.endswith("/update-branch") and self.update:
            self.calls.append((method, url, payload))
            raise converge.writer.ApplyError(f"PUT {url} failed with {self.update}")
        return super().__call__(method, url, token, payload)


def writes(github: Proposal) -> list[str]:
    """Every write but update-branch: a merge, a close, a comment."""
    return [
        url
        for method, url, _ in github.calls
        if method != "GET" and not url.endswith("/update-branch")
    ]


class FinalRefusalTests(unittest.TestCase):
    def assert_left_at_once(self, github: Proposal, *expected: str) -> None:
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual([], clock.sleeps)
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        detail = verdicts[0].detail
        self.assertIn("#7 not merged after waiting 0s for its CI: ", detail)
        self.assertTrue(detail.endswith("; left for the next run"), detail)
        for text in expected:
            self.assertIn(text, detail)
        self.assertEqual([], writes(github))

    def assert_waited(self, github: Proposal) -> str:
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual(WAIT, sum(clock.sleeps))
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        detail = verdicts[0].detail
        self.assertIn(f"#7 not merged after waiting {WAIT:g}s for its CI: ", detail)
        self.assertTrue(detail.endswith("; left for the next run"), detail)
        self.assertEqual([], writes(github))
        return detail

    # -- final: nothing can change on this head ---------------------------

    def test_red_and_complete_is_left_at_once_where_no_check_is_required(
        self,
    ) -> None:
        github = Runs(["unstable"], required=(), workflow_runs=[RED, GREEN])
        self.assert_left_at_once(
            github, f"#7 at {HEAD[:12]} has workflows not green: {CI}"
        )

    def test_red_and_complete_is_left_at_once_where_checks_are_required(
        self,
    ) -> None:
        for state in ("blocked", "unstable"):
            with self.subTest(state):
                github = Runs([state], workflow_runs=[RED, GREEN])
                self.assert_left_at_once(
                    github, f"is {state}, not clean", f"(required: {REQUIRED})"
                )

    def test_the_verdict_is_the_deadline_verdict_but_for_the_seconds(self) -> None:
        # The same refusal, final (red and complete) and not (its runs are
        # unreadable, so it is waited on): only the seconds differ.
        final = Runs(["blocked"], workflow_runs=[RED])
        verdicts, _ = run(final, LIBRARY, wait=WAIT)
        unread = Runs(["blocked"], listings=[converge.writer.ApplyError("lost")])
        waited = self.assert_waited(unread)
        self.assertEqual(
            waited, verdicts[0].detail.replace("waiting 0s", f"waiting {WAIT:g}s")
        )

    def test_a_cancelled_run_is_red(self) -> None:
        cancelled = workflow(CI, "completed", "cancelled")
        github = Runs(["unstable"], required=(), workflow_runs=[cancelled])
        self.assert_left_at_once(github, "workflows not green")

    def test_a_conflicted_proposal_is_left_at_once(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(["dirty"], required=required, workflow_runs=[GREEN])
                self.assert_left_at_once(github, "it conflicts with its base")

    def test_an_update_branch_merge_conflict_is_left_at_once(self) -> None:
        # Enrichment.Inference.Engine #641: behind, and GitHub cannot merge the
        # base in. It was asked every 30 seconds for 45 minutes.
        github = Runs(["dirty"], behind=3, update=f"HTTP 422: {CONFLICT}")
        self.assert_left_at_once(github, f"HTTP 422: {CONFLICT}")
        updates = [u for _, u, _ in github.calls if u.endswith("/update-branch")]
        self.assertEqual(2, len(updates))  # the run's first look, then one poll

    def test_red_after_running_ends_the_wait_then(self) -> None:
        # The first look and the first poll see it running; the second poll
        # sees it complete and red.
        github = Runs(
            ["unstable"],
            required=(),
            listings=[
                {"workflow_runs": [workflow(CI, "in_progress")]},
                {"workflow_runs": [workflow(CI, "in_progress")]},
                {"workflow_runs": [RED]},
            ],
        )
        verdicts, clock = run(github, LIBRARY, wait=WAIT)
        self.assertEqual([converge.SETTLE_POLL_SECONDS], clock.sleeps)
        self.assertIn("not merged after waiting 30s for its CI", verdicts[0].detail)
        self.assertIn("workflows not green", verdicts[0].detail)
        self.assertEqual([], writes(github))

    # -- not final: waited on exactly as before ---------------------------

    def test_still_running_is_waited_on(self) -> None:
        github = Runs(["unstable"], required=(), workflow_runs=[GREEN, QUEUED])
        self.assertIn("workflows still running", self.assert_waited(github))

    def test_red_with_another_workflow_still_running_is_waited_on(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(
                    ["blocked"], required=required, workflow_runs=[RED, RUNNING]
                )
                self.assert_waited(github)

    def test_checks_that_have_not_started_are_waited_on(self) -> None:
        # Right after a push or an update-branch: no run yet, or only queued.
        for runs in ([], [QUEUED]):
            for required in ((REQUIRED,), ()):
                with self.subTest(runs=runs, required=required):
                    github = Runs(
                        ["blocked"],
                        required=required,
                        listings=[{"workflow_runs": runs}],
                    )
                    self.assert_waited(github)

    def test_unreadable_runs_are_waited_on(self) -> None:
        lost = converge.writer.ApplyError("GET runs failed with HTTP 502")
        for listing in (lost, {"workflow_runs": None}, ["not", "a", "listing"]):
            with self.subTest(listing=repr(listing)):
                self.assert_waited(Runs(["blocked"], listings=[listing]))
        # Where no check is required the runs are the gate's own evidence.
        github = Runs(["clean"], required=(), listings=[{"workflow_runs": None}])
        self.assertIn("are unreadable", self.assert_waited(github))

    def test_ambiguous_states_are_waited_on(self) -> None:
        # All green and complete, yet not clean: another rule, or not computed.
        for state in ("blocked", "unstable", "unknown", "draft", None):
            with self.subTest(repr(state)):
                self.assert_waited(Runs([state], workflow_runs=[GREEN]))
        # A red run does not make a state final that says nothing of checks.
        for state in ("unknown", None):
            with self.subTest(f"red, {state!r}"):
                self.assert_waited(Runs([state], workflow_runs=[RED]))

    def test_an_update_branch_that_fails_otherwise_is_waited_on(self) -> None:
        for failure in (
            "HTTP 422: expected head sha didn't match current head ref",
            "HTTP 502: Bad Gateway",
            f"HTTP 500: {CONFLICT}",
        ):
            with self.subTest(failure):
                github = Runs(["dirty"], behind=1, update=failure)
                self.assertIn(failure, self.assert_waited(github))

    def test_an_updated_branch_is_waited_on(self) -> None:
        # A stale `dirty` on a behind proposal whose update succeeds: the new
        # head's checks have not started.
        github = Runs(["dirty"], behind=1, workflow_runs=[RED])
        self.assert_waited(github)

    # -- the gate itself ---------------------------------------------------

    def test_green_still_merges(self) -> None:
        for required in ((REQUIRED,), ()):
            with self.subTest(required=required):
                github = Runs(
                    ["blocked", "blocked", "blocked", "clean"],
                    required=required,
                    listings=[
                        {"workflow_runs": [RUNNING]},
                        {"workflow_runs": [RUNNING]},
                        {"workflow_runs": [GREEN]},
                    ],
                )
                verdicts, clock = run(github, LIBRARY, wait=WAIT)
                self.assertEqual([converge.MERGED], [v.state for v in verdicts])
                self.assertEqual(1, len(merges(github)))

    def test_settle_reports_final_and_prints_what_it_printed(self) -> None:
        red = settle_once(Proposal(mergeable="blocked", workflow_runs=[RED]), LIBRARY)
        self.assertEqual(converge.PROPOSED, red.state)
        self.assertTrue(red.final)
        self.assertEqual({"state", "detail", "members"}, set(red.as_dict()))
        pending = settle_once(Proposal(mergeable="blocked"), LIBRARY)
        self.assertFalse(pending.final)
        self.assertEqual(red.detail, pending.detail)
        merged = settle_once(Proposal(), LIBRARY)
        self.assertEqual(converge.MERGED, merged.state)
        self.assertFalse(merged.final)


NOW = datetime.datetime(2026, 12, 29, 12, tzinfo=datetime.UTC)
BOUND = converge.NO_RUN_HEAD_AGE


def ago(seconds: float) -> str:
    then = NOW - datetime.timedelta(seconds=seconds)
    return then.strftime("%Y-%m-%dT%H:%M:%SZ")


class Aged(Runs):
    """A proposal that says when it was opened and when its head was committed."""

    def __init__(
        self,
        opened: float = BOUND,
        committed: float | None = BOUND,
        states: tuple[str | None, ...] = ("clean",),
        **shape: object,
    ) -> None:
        shape.setdefault("required", ())
        super().__init__(list(states), **shape)  # type: ignore[arg-type]
        self.opened = opened
        self.committed = committed

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        if method == "GET" and url.endswith(f"/commits/{HEAD}"):
            self.calls.append((method, url, payload))
            if self.committed is None:
                raise converge.writer.ApplyError(f"GET {url} failed with HTTP 502")
            return 200, {"commit": {"committer": {"date": ago(self.committed)}}}
        status, body = super().__call__(method, url, token, payload)
        if method == "GET" and url.endswith("/pulls/7"):
            assert isinstance(body, dict)
            body = {**body, "created_at": ago(self.opened)}
        return status, body


class UnprovenTests(unittest.TestCase):
    """No check is required and no workflow ever ran on the head (2026-12-29).

    Such a proposal held a job for the whole wait in every run. Once the head has
    had the longest wait there is, it is reported ``unproven`` without another.
    """

    def run_aged(
        self, github: Aged, wait: float = WAIT
    ) -> tuple[converge.Verdict, test_settle_wait.Clock]:
        clock = test_settle_wait.Clock()
        with (
            mock.patch.object(test_settle_wait, "Clock", return_value=clock),
            mock.patch.object(converge, "_now", lambda: NOW.timestamp() + clock.now),
        ):
            [reached], _ = run(github, LIBRARY, wait=wait)
        return reached, clock

    def test_an_old_head_without_a_run_is_unproven_at_once(self) -> None:
        for wait in (WAIT, 0):
            for state in ("clean", "unstable", "blocked"):
                with self.subTest(wait=wait, state=state):
                    github = Aged(86400, 90000, (state,))
                    reached, clock = self.run_aged(github, wait)
                    self.assertEqual([], clock.sleeps)
                    self.assertEqual(converge.UNPROVEN, reached.state)
                    self.assertEqual(
                        "unproven: no workflow runs on this head and the default "
                        f"branch requires no check (#7 at {HEAD[:12]}, 24.0 h old). "
                        "Not merged and not waited on: Quantum-L9/Constellation.Gate "
                        "has to require a check on main, or run a workflow on the "
                        "proposal",
                        reached.detail,
                    )
                    self.assertEqual([], writes(github))

    def test_a_fresh_head_without_a_run_is_waited_on(self) -> None:
        for name, github in {
            "just opened": Aged(0, 0),
            "opened now, on a branch from an earlier run": Aged(0, 90000),
            "opened long ago, updated with its base now": Aged(90000, 0),
        }.items():
            with self.subTest(name):
                reached, clock = self.run_aged(github, wait=BOUND - 60)
                self.assertEqual(BOUND - 60, sum(clock.sleeps))
                self.assertEqual(converge.PROPOSED, reached.state)
                self.assertIn("no workflow ran on", reached.detail)
                self.assertEqual([], writes(github))

    def test_the_wait_ends_when_the_head_reaches_the_bound(self) -> None:
        reached, clock = self.run_aged(Aged(BOUND - 60, BOUND - 60))
        self.assertEqual([converge.SETTLE_POLL_SECONDS] * 2, clock.sleeps)
        self.assertEqual(converge.UNPROVEN, reached.state)

    def test_missing_runs_never_become_a_pass(self) -> None:
        """At no age is the proposal merged, and a run that comes late decides it."""
        self.assertLess(BOUND, converge.MAX_SETTLE_WAIT)
        for age in (0, BOUND - 1, BOUND, BOUND + 1, WAIT, 30 * 86400):
            for state in ("clean", "unstable", "blocked"):
                with self.subTest(age=age, state=state):
                    github = Aged(age, age, (state,))
                    reached, _ = self.run_aged(github)
                    self.assertEqual(converge.UNPROVEN, reached.state)
                    self.assertEqual([], writes(github))
        later = BOUND + 60
        for name, shown, state in (
            ("green", [GREEN], converge.MERGED),
            ("red", [RED], converge.PROPOSED),
            ("green and red", [GREEN, RED], converge.PROPOSED),
            ("queued", [QUEUED], converge.PROPOSED),
        ):
            with self.subTest(late=name):
                github = Aged(later, later, workflow_runs=shown)
                reached, _ = self.run_aged(github)
                self.assertEqual(state, reached.state)
                merged = state == converge.MERGED
                self.assertEqual(int(merged), len(merges(github)))

    def test_a_run_that_appears_within_the_wait_still_decides(self) -> None:
        late = [{"workflow_runs": []}] * 5
        github = Aged(0, 0, listings=[*late, {"workflow_runs": [GREEN]}])
        reached, clock = self.run_aged(github)
        self.assertEqual(converge.MERGED, reached.state)
        self.assertLess(sum(clock.sleeps), BOUND)

    def test_an_age_or_mergeability_that_is_not_known_is_waited_on(self) -> None:
        for name, github in {
            "commit unreadable": Aged(90000, None),
            "mergeability unknown": Aged(90000, 90000, ("unknown",)),
            "mergeability absent": Aged(90000, 90000, (None,)),
            "runs unreadable": Aged(90000, 90000, listings=[{"workflow_runs": None}]),
        }.items():
            with self.subTest(name):
                reached, clock = self.run_aged(github)
                self.assertEqual(WAIT, sum(clock.sleeps))
                self.assertEqual(converge.PROPOSED, reached.state)
                self.assertEqual([], writes(github))

    def test_a_conflict_is_named_as_the_conflict(self) -> None:
        # GitHub starts no pull request workflow on one, so no run follows from it.
        reached, clock = self.run_aged(Aged(90000, 90000, ("dirty",)))
        self.assertEqual([], clock.sleeps)
        self.assertEqual(converge.PROPOSED, reached.state)
        self.assertNotIn("unproven", reached.detail)

    def test_an_old_head_with_a_run_is_judged_by_it(self) -> None:
        merged = Aged(90000, 90000, workflow_runs=[GREEN])
        reached, _ = self.run_aged(merged)
        self.assertEqual(converge.MERGED, reached.state)
        self.assertEqual(1, len(merges(merged)))
        running, clock = self.run_aged(Aged(90000, 90000, workflow_runs=[RUNNING]))
        self.assertEqual(converge.PROPOSED, running.state)
        self.assertEqual(WAIT, sum(clock.sleeps))

    def test_a_base_that_requires_a_check_is_judged_as_before(self) -> None:
        github = Aged(90000, 90000, ("blocked",), required=(REQUIRED,))
        reached, clock = self.run_aged(github)
        self.assertEqual(WAIT, sum(clock.sleeps))
        self.assertEqual(converge.PROPOSED, reached.state)
        self.assertIn(f"(required: {REQUIRED})", reached.detail)
        self.assertFalse([u for _, u, _ in github.calls if "/commits/" in u])

    def test_it_is_no_failure_and_counts_as_not_at_its_target(self) -> None:
        github = Aged(90000, 90000)
        with mock.patch.object(converge, "_now", NOW.timestamp):
            alone = settle_once(github, LIBRARY)
        self.assertEqual((converge.UNPROVEN, True), (alone.state, alone.final))
        self.assertIn(converge.UNPROVEN, report.DRIFTING)
        self.assertIn(converge.UNPROVEN, impact.BEHIND)
        bindings = test_settle_wait.model.parse(
            {
                "schema": test_settle_wait.model.SCHEMA,
                "consumer": "Quantum-L9/Constellation.Gate",
                "bindings": [LIBRARY],
            }
        )
        reached, _ = self.run_aged(Aged(90000, 90000))
        for command, code in (
            (["converge"], 0),
            (["settle", "--pr", "7"], 3),
        ):
            with (
                self.subTest(command),
                mock.patch.object(converge.defaults, "resolve", return_value=bindings),
                mock.patch.object(converge, "converge", return_value=[reached]),
                mock.patch.object(converge, "settle", return_value=alone),
                contextlib.redirect_stdout(io.StringIO()) as printed,
            ):
                self.assertEqual(code, converge.main(["--token", "t", *command]))
                self.assertIn(" unproven ", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
