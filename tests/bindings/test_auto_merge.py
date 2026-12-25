"""MC-A545: org-wide auto-merge of binding bumps behind a mechanical gate.

Founder ruling 2026-12-16, verbatim: "Repo specific: false / Org wide: true /
Reduce friction: true / Close autonomous dependency updating loop: true".

What these tests hold:

* ``auto_merge`` defaults to true for every class that opens a pull request
  (library, core-ref, workflow-env), an explicit ``false`` opts out, and a
  contract binding never auto-merges;
* the engine merges its own open proposal only when every required check is
  green on the LIVE head and the pull request is current with its base (and a
  required proof is green); red, pending, behind or unchecked never merges;
* a consumer's core-ref pins move together to one revision; split or unequal
  pins are refused;
* Quantum-L9/Cursor-Governance and Quantum-L9/.github are never merged;
* the transport is only the engine's own ``PUT /pulls/{n}/merge`` at the head
  it read: never GitHub auto-merge, never an admin merge.
"""

from __future__ import annotations

import pathlib
import sys
import unittest
import unittest.mock as mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import converge, model  # noqa: E402
from l9_bindings.remote import ChannelHead, ReleaseIdentity  # noqa: E402

CONSUMER = "Quantum-L9/Constellation.Gate"
HEAD = "c" * 40
OTHER = "d" * 40
# The organization's required check, read from its one declaration.
REQUIRED = yaml.safe_load(
    (ROOT / ".l9" / "org-runtime-contract.yaml").read_text(encoding="utf-8")
)["entrypoint"]["required_check"]["name"]
WORKFLOW = ".github/workflows/l9-release.yml"
SCAN = ".github/workflows/release-scan-proof.yml"

LIBRARY = {
    "id": "sdk",
    "producer": "Quantum-L9/l9-ci-sdk",
    "channel": "v2",
    "class": "library",
    "lock": "uv.lock",
    "package": "l9-ci-sdk",
    "refresh": "uv lock --upgrade-package {package}",
}
CORE_REF = {
    "id": "core",
    "producer": model.CORE_REPOSITORY,
    "channel": "v2",
    "class": "core-ref",
    "file": WORKFLOW,
    "version_source": {"kind": "core-qualified"},
}
WORKFLOW_ENV = {
    "id": "assurance",
    "producer": "Quantum-L9/l9-assurance",
    "channel": "v2",
    "class": "workflow-env",
    "form": "commit",
    "env": [{"file": ".github/workflows/nightly.yml", "key": "PIN"}],
}
CONTRACT = {
    "id": "memory",
    "producer": "Quantum-L9/l9-graphiti-memory",
    "channel": "v3",
    "class": "contract",
    "file": "ops/config/memory-binding.json",
    "fields": {"version": "version", "revision": "revision"},
    "proof": ".github/workflows/proof.yml",
}


def parse(*bindings: dict, consumer: str = CONSUMER) -> model.Bindings:
    return model.parse(
        {"schema": model.SCHEMA, "consumer": consumer, "bindings": list(bindings)}
    )


def one(binding: dict) -> model.Binding:
    return parse(binding).bindings[0]


class GitHub:
    """A fake of the REST reads and writes the gate makes, recorded."""

    def __init__(
        self,
        *,
        behind: int | None = 0,
        required: tuple[str, ...] = (REQUIRED,),
        mergeable: str | None = "clean",
        workflow_runs: list[dict] | None = None,
        state: str = "open",
    ) -> None:
        self.behind = behind
        self.required = required
        self.mergeable = mergeable
        self.workflow_runs = workflow_runs or []
        self.state = state
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(
        self, method: str, url: str, token: str, payload: dict | None = None
    ) -> tuple[int, object]:
        if "/pulls?state=open&base=main" in url:
            return 200, []  # what every run asks: is a proposal out of date?
        self.calls.append((method, url, payload))
        path = url.split("api.github.com", 1)[-1]
        if "/check-runs" in path or path.endswith("/status"):
            # MC-A557: the repo-birth App holds no checks or statuses grant.
            raise converge.writer.ApplyError(
                f"{method} {url} failed with HTTP 403: Resource not accessible "
                "by integration"
            )
        if method == "GET" and path.endswith("/pulls/7"):
            return 200, {
                "state": self.state,
                "draft": False,
                "mergeable_state": self.mergeable,
                "head": {"sha": HEAD},
                "base": {"ref": "main"},
            }
        if method == "GET" and "/compare/" in path:
            return 200, {"behind_by": self.behind}
        if method == "GET" and "/rules/branches/" in path:
            return 200, [
                {
                    "type": "required_status_checks",
                    "parameters": {
                        "required_status_checks": [
                            {"context": c} for c in self.required
                        ]
                    },
                }
            ]
        if method == "GET" and "/actions/runs?head_sha=" in path:
            return 200, {"workflow_runs": self.workflow_runs}
        if method == "PUT":
            return 200, {"merged": True}
        raise AssertionError(f"unexpected {method} {url}")

    def writes(self) -> list[tuple[str, dict | None]]:
        return [
            (url, payload) for method, url, payload in self.calls if method == "PUT"
        ]


class ModelTests(unittest.TestCase):
    def test_every_class_that_opens_a_pr_auto_merges_by_default(self) -> None:
        for binding in (LIBRARY, CORE_REF, WORKFLOW_ENV):
            with self.subTest(binding["class"]):
                self.assertTrue(one(binding).policy.auto_merge)

    def test_an_explicit_opt_out_is_honoured(self) -> None:
        for binding in (LIBRARY, CORE_REF, WORKFLOW_ENV):
            with self.subTest(binding["class"]):
                declared = {**binding, "policy": {"auto_merge": False}}
                self.assertFalse(one(declared).policy.auto_merge)

    def test_a_contract_auto_merges_only_when_it_says_so_and_is_proven(self) -> None:
        # Founder decision 2026-12-24 (AGENTS.md section 91).
        self.assertFalse(one(CONTRACT).policy.auto_merge)
        declared = one({**CONTRACT, "policy": {"auto_merge": True}}).policy
        self.assertTrue(declared.auto_merge)
        self.assertTrue(declared.requires_proof)
        with self.assertRaisesRegex(model.BindingsInvalid, "always requires its proof"):
            one({**CONTRACT, "policy": {"auto_merge": True, "requires_proof": False}})

    def test_no_per_repository_allowlist(self) -> None:
        # Any consumer: the same default, no release-plane list consulted.
        for consumer in ("Quantum-L9/l9-state", "Quantum-L9/Website-Bot"):
            with self.subTest(consumer):
                parsed = parse(CORE_REF, consumer=consumer)
                self.assertTrue(parsed.bindings[0].policy.auto_merge)


class GateTests(unittest.TestCase):
    def settle(
        self, github: GitHub, members: list[model.Binding], repository: str = CONSUMER
    ) -> tuple[bool, str]:
        with mock.patch.object(converge, "_request", github):
            return converge._settle(repository, "token", 7, members)

    def test_a_green_current_proposal_is_merged_at_its_live_head(self) -> None:
        github = GitHub()
        merged, detail = self.settle(github, [one(CORE_REF)])
        self.assertTrue(merged, detail)
        self.assertEqual(
            [
                (
                    f"{converge.API}/repos/{CONSUMER}/pulls/7/merge",
                    {"sha": HEAD, "merge_method": "squash"},
                )
            ],
            github.writes(),
        )

    def test_only_a_clean_merge_state_merges(self) -> None:
        # MC-A557: GitHub's verdict decides. A red or pending required check
        # reads `blocked`; every state but `clean`, and none at all, refuses.
        for state in ("blocked", "behind", "unstable", "dirty", "draft", "unknown"):
            with self.subTest(state):
                github = GitHub(mergeable=state)
                merged, detail = self.settle(github, [one(LIBRARY)])
                self.assertFalse(merged)
                self.assertIn(f"is {state}, not clean", detail)
                self.assertIn(REQUIRED, detail)
                self.assertEqual([], github.writes())
        for state in (None, "has_hooks", "CLEAN", ""):
            with self.subTest(repr(state)):
                github = GitHub(mergeable=state)
                merged, detail = self.settle(github, [one(LIBRARY)])
                self.assertFalse(merged)
                self.assertIn("not clean", detail)
                self.assertEqual([], github.writes())

    def test_the_gate_never_reads_check_runs_or_statuses(self) -> None:
        # The App holds no checks or statuses grant (run 49890715009, HTTP
        # 403); the gate must reach a verdict without either endpoint.
        github = GitHub()
        merged, detail = self.settle(github, [one(LIBRARY)])
        self.assertTrue(merged, detail)
        urls = [url for _, url, _ in github.calls]
        self.assertFalse(
            [u for u in urls if "/check-runs" in u or u.endswith("/status")]
        )

    def test_a_refused_read_never_merges_and_says_why(self) -> None:
        for refused in ("/pulls/7", "/compare/", "/rules/branches/", "/actions/runs"):
            with self.subTest(refused):
                github = GitHub(
                    workflow_runs=[
                        {
                            "path": ".github/workflows/sdk-proof.yml",
                            "status": "completed",
                            "conclusion": "success",
                            "created_at": "1",
                        }
                    ]
                )
                inner = github.__call__

                def deny(method, url, token, payload=None, _inner=inner, _r=refused):
                    if method == "GET" and _r in url:
                        raise converge.writer.ApplyError(
                            f"GET {url} failed with HTTP 403: Resource not "
                            "accessible by integration"
                        )
                    return _inner(method, url, token, payload)

                proven = one(
                    {
                        **LIBRARY,
                        "proof": ".github/workflows/sdk-proof.yml",
                        "policy": {"requires_proof": True},
                    }
                )
                with mock.patch.object(converge, "_request", deny):
                    merged, detail = converge._settle(CONSUMER, "token", 7, [proven])
                self.assertFalse(merged)
                self.assertIn("not merged", detail)
                self.assertIn("HTTP 403", detail)
                self.assertEqual([], github.writes())

    def test_a_behind_proposal_is_updated_never_merged(self) -> None:
        github = GitHub(behind=2)
        merged, detail = self.settle(github, [one(LIBRARY)])
        self.assertFalse(merged)
        self.assertIn("behind", detail)
        self.assertEqual(
            [
                (
                    f"{converge.API}/repos/{CONSUMER}/pulls/7/update-branch",
                    {"expected_head_sha": HEAD},
                )
            ],
            github.writes(),
        )

    def test_an_unknown_position_against_the_base_never_merges_or_updates(
        self,
    ) -> None:
        github = GitHub(behind=None)
        merged, detail = self.settle(github, [one(LIBRARY)])
        self.assertFalse(merged)
        self.assertIn("unknown", detail)
        self.assertEqual([], github.writes())

    def test_a_base_without_a_required_check_never_merges(self) -> None:
        github = GitHub(required=())
        merged, detail = self.settle(github, [one(LIBRARY)])
        self.assertFalse(merged)
        self.assertIn("requires no status check", detail)
        self.assertEqual([], github.writes())

    def test_a_closed_proposal_never_merges(self) -> None:
        github = GitHub(state="closed")
        merged, _ = self.settle(github, [one(LIBRARY)])
        self.assertFalse(merged)
        self.assertEqual([], github.writes())

    def test_an_opted_out_or_contract_member_never_merges(self) -> None:
        for name, member in {
            "opt-out": one({**LIBRARY, "policy": {"auto_merge": False}}),
            "contract": one(CONTRACT),
        }.items():
            with self.subTest(name):
                github = GitHub()
                merged, detail = self.settle(github, [member])
                self.assertFalse(merged)
                self.assertIn("does not auto-merge", detail)
                self.assertEqual([], github.calls)

    def test_cursor_governance_merges_through_the_same_gate(self) -> None:
        # Founder decision 2026-12-24 (AGENTS.md section 91): no longer held.
        repository = "Quantum-L9/Cursor-Governance"
        proven = one({**CONTRACT, "policy": {"auto_merge": True}})
        for name, member, runs, expected in (
            ("a library", one(LIBRARY), [], True),
            ("a contract without its proof", proven, [], False),
            (
                "a proven contract",
                proven,
                [run(".github/workflows/proof.yml", "success")],
                True,
            ),
        ):
            with self.subTest(name):
                github = GitHub(workflow_runs=runs)
                merged, detail = self.settle(github, [member], repository)
                self.assertEqual(expected, merged, detail)

    def test_dot_github_is_held(self) -> None:
        for repository in ("Quantum-L9/.github", "quantum-l9/.github"):
            with self.subTest(repository):
                github = GitHub()
                merged, detail = self.settle(github, [one(LIBRARY)], repository)
                self.assertFalse(merged)
                self.assertIn("reserved to the Founder", detail)
                # Not even a read: the merge step itself refuses.
                self.assertEqual([], github.calls)

    def test_a_required_proof_must_be_green(self) -> None:
        proven = one(
            {
                **LIBRARY,
                "proof": ".github/workflows/sdk-proof.yml",
                "policy": {"requires_proof": True},
            }
        )
        for name, runs, expected in (
            ("absent", [], False),
            (
                "red",
                [
                    {
                        "path": ".github/workflows/sdk-proof.yml",
                        "status": "completed",
                        "conclusion": "failure",
                        "created_at": "1",
                    }
                ],
                False,
            ),
            (
                "green",
                [
                    {
                        "path": ".github/workflows/sdk-proof.yml",
                        "status": "completed",
                        "conclusion": "success",
                        "created_at": "1",
                    }
                ],
                True,
            ),
        ):
            with self.subTest(name):
                github = GitHub(workflow_runs=runs)
                merged, _ = self.settle(github, [proven])
                self.assertIs(expected, merged)

    def test_the_engine_never_enables_github_auto_merge(self) -> None:
        self.assertFalse(hasattr(converge, "_auto_merge"))
        github = GitHub()
        self.settle(github, [one(LIBRARY)])
        for _, url, payload in github.calls:
            self.assertNotIn("graphql", url)
            self.assertNotIn("admin", str(payload or {}))


def verdict(binding: model.Binding, state: str, commit: str | None) -> converge.Verdict:
    identity = (
        ReleaseIdentity(
            repository=binding.producer,
            channel=binding.channel,
            tag="t",
            version=commit,
            commit=commit,
            files={},
            source=model.CORE_QUALIFIED,
            release_url=None,
        )
        if commit
        else None
    )
    head = (
        ChannelHead(
            channel=binding.channel,
            tag="t",
            version=commit,
            commit=commit,
            object_sha=None,
        )
        if commit
        else None
    )
    return converge.Verdict(binding, state, "", head=head, identity=identity)


class CoreRefConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.core = one(CORE_REF)
        self.scan = one({**CORE_REF, "id": "core-release-scan", "file": SCAN})

    def test_grouped_equal_targets_are_unchanged(self) -> None:
        verdicts = [
            verdict(self.core, converge.DRIFTED, HEAD),
            verdict(self.scan, converge.DRIFTED, HEAD),
        ]
        self.assertEqual(verdicts, converge._core_ref_consistency(verdicts))
        self.assertEqual({0: [1]}, converge._core_ref_groups(verdicts))

    def test_unequal_targets_are_refused(self) -> None:
        verdicts = [
            verdict(self.core, converge.DRIFTED, HEAD),
            verdict(self.scan, converge.DRIFTED, OTHER),
        ]
        out = converge._core_ref_consistency(verdicts)
        self.assertEqual([converge.BLOCKED] * 2, [v.state for v in out])
        self.assertIn("unequal", out[0].detail)

    def test_a_blocked_sibling_refuses_a_split_move(self) -> None:
        verdicts = [
            verdict(self.core, converge.DRIFTED, HEAD),
            verdict(self.scan, converge.BLOCKED, None),
        ]
        out = converge._core_ref_consistency(verdicts)
        self.assertEqual(converge.BLOCKED, out[0].state)
        self.assertIn("split", out[0].detail)

    def test_a_sibling_that_opens_no_proposal_refuses_a_split_move(self) -> None:
        held = one(
            {
                **CORE_REF,
                "id": "core-release-scan",
                "file": SCAN,
                "policy": {"auto_pr": False},
            }
        )
        verdicts = [
            verdict(self.core, converge.DRIFTED, HEAD),
            verdict(held, converge.DRIFTED, HEAD),
        ]
        out = converge._core_ref_consistency(verdicts)
        self.assertEqual([converge.BLOCKED] * 2, [v.state for v in out])

    def test_a_catch_up_to_the_converged_sibling_is_allowed(self) -> None:
        verdicts = [
            verdict(self.core, converge.DRIFTED, HEAD),
            verdict(self.scan, converge.CONVERGED, HEAD),
        ]
        self.assertEqual(verdicts, converge._core_ref_consistency(verdicts))

    def test_a_pin_left_unequal_on_the_proposal_tree_is_refused(self) -> None:
        with (
            mock.patch.object(
                converge.core_ref,
                "pins",
                side_effect=[[(3, "analyze", HEAD)], [(3, "analyze", OTHER)]],
            ),
            self.assertRaisesRegex(converge.writer.ApplyError, "unequal"),
        ):
            converge._core_ref_proof(pathlib.Path("."), [self.core, self.scan], HEAD)

    def test_the_proof_lists_every_pin(self) -> None:
        with mock.patch.object(
            converge.core_ref,
            "pins",
            side_effect=[
                [(62, "analyze", HEAD), (93, "container", HEAD)],
                [(7, "analyze", HEAD)],
            ],
        ):
            proof = converge._core_ref_proof(
                pathlib.Path("."), [self.core, self.scan], HEAD
            )
        self.assertEqual(
            f"Consistency proof: every Core pin equals `{HEAD}`.", proof[0]
        )
        self.assertEqual(4, len(proof))
        self.assertIn(f"`{SCAN}:7` analyze `{HEAD}`", proof[3])


class ReplayMergeTests(unittest.TestCase):
    """The loop closes: a later run merges the engine's own green proposal."""

    def run_replay(
        self, github: GitHub, bindings: model.Bindings
    ) -> list[converge.Verdict]:
        def drifted(
            binding: model.Binding, *_: object, **__: object
        ) -> converge.Verdict:
            return verdict(binding, converge.DRIFTED, HEAD)

        with (
            mock.patch.object(converge, "evaluate", side_effect=drifted),
            mock.patch.object(converge, "_live_main_converged", return_value=None),
            mock.patch.object(converge, "_remote_branch", return_value="e" * 40),
            mock.patch.object(converge, "_open_pull", return_value={"number": 7}),
            mock.patch.object(converge, "_request", github),
        ):
            return converge.converge(
                bindings, pathlib.Path("."), "token", dry_run=False
            )

    def test_a_green_current_group_is_merged_once(self) -> None:
        github = GitHub()
        bindings = parse(
            CORE_REF, {**CORE_REF, "id": "core-release-scan", "file": SCAN}
        )
        verdicts = self.run_replay(github, bindings)
        self.assertEqual([converge.MERGED] * 2, [v.state for v in verdicts])
        self.assertIn(f"merged #7 at {HEAD[:12]}", verdicts[0].detail)
        self.assertEqual(1, len(github.writes()))

    def test_a_red_proposal_stays_proposed(self) -> None:
        github = GitHub(mergeable="blocked")
        verdicts = self.run_replay(github, parse(CORE_REF))
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("is blocked, not clean", verdicts[0].detail)
        self.assertEqual([], github.writes())

    def test_an_opted_out_group_member_holds_the_whole_proposal(self) -> None:
        github = GitHub()
        bindings = parse(
            CORE_REF,
            {
                **CORE_REF,
                "id": "core-release-scan",
                "file": SCAN,
                "policy": {"auto_merge": False},
            },
        )
        verdicts = self.run_replay(github, bindings)
        self.assertEqual([converge.PROPOSED] * 2, [v.state for v in verdicts])
        self.assertEqual([], github.calls)

    def test_a_held_repository_stays_proposed_at_green(self) -> None:
        github = GitHub()
        bindings = parse(LIBRARY, consumer="Quantum-L9/.github")
        verdicts = self.run_replay(github, bindings)
        self.assertEqual([converge.PROPOSED], [v.state for v in verdicts])
        self.assertIn("reserved to the Founder", verdicts[0].detail)
        self.assertEqual([], github.writes())


def run(
    path: str, conclusion: str | None, created: str = "2", status: str = "completed"
) -> dict:
    return {
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "created_at": created,
    }


class NoRequiredCheckGateTests(unittest.TestCase):
    """CC-11 (founder decision FO-11): the organization's required check is
    retired, so a base may require none. A binding proposal there merges only
    on its own repository's proof: every GitHub Actions run on exactly its
    head, newest per workflow, completed, at least one succeeded and none
    failed; and GitHub reports it clean. No run is never proof."""

    CI = ".github/workflows/l9-lint-test.yml"
    SCAN = ".github/workflows/codeql.yml"

    def settle(self, github: GitHub) -> tuple[bool, str]:
        with mock.patch.object(converge, "_request", github):
            return converge._settle(CONSUMER, "token", 7, [one(LIBRARY)])

    def test_every_run_green_and_clean_merges(self) -> None:
        github = GitHub(required=(), workflow_runs=[run(self.CI, "success"),
                                                    run(self.SCAN, "skipped")])  # fmt: skip
        merged, detail = self.settle(github)
        self.assertTrue(merged, detail)
        self.assertEqual(
            f"{converge.API}/repos/{CONSUMER}/pulls/7/merge", github.writes()[0][0]
        )

    def test_the_newest_run_of_a_workflow_decides(self) -> None:
        github = GitHub(required=(), workflow_runs=[run(self.CI, "failure", "1"),
                                                    run(self.CI, "success", "2")])  # fmt: skip
        self.assertTrue(self.settle(github)[0])
        github = GitHub(required=(), workflow_runs=[run(self.CI, "success", "1"),
                                                    run(self.CI, "failure", "2")])  # fmt: skip
        merged, detail = self.settle(github)
        self.assertFalse(merged)
        self.assertIn("not green", detail)

    def test_refusals(self) -> None:
        for label, runs, state, words in (
            ("no run", [], "clean", "no workflow ran"),
            ("only skipped", [run(self.CI, "skipped")], "clean", "every workflow"),
            ("failing", [run(self.CI, "success"), run(self.SCAN, "failure")], "clean",
             "not green: .github/workflows/codeql.yml"),
            ("cancelled", [run(self.CI, "cancelled")], "clean", "not green"),
            ("pending", [run(self.CI, None, status="in_progress")], "clean", "still running"),
            ("not clean", [run(self.CI, "success")], "unstable", "not clean"),
            ("conflict", [run(self.CI, "success")], "dirty", "conflicts"),
        ):  # fmt: skip
            with self.subTest(label):
                github = GitHub(required=(), mergeable=state, workflow_runs=runs)
                merged, detail = self.settle(github)
                self.assertFalse(merged)
                self.assertIn(words, detail)
                self.assertEqual([], github.writes())

    def test_a_base_that_requires_checks_is_judged_as_before(self) -> None:
        # Runs never stand in for a required check the base names.
        github = GitHub(mergeable="blocked", workflow_runs=[run(self.CI, "success")])
        merged, detail = self.settle(github)
        self.assertFalse(merged)
        self.assertIn(REQUIRED, detail)

    def test_a_required_proof_still_applies(self) -> None:
        proven = one({**LIBRARY, "proof": ".github/workflows/sdk-proof.yml",
                      "policy": {"requires_proof": True}})  # fmt: skip
        github = GitHub(required=(), workflow_runs=[run(self.CI, "success")])
        with mock.patch.object(converge, "_request", github):
            merged, detail = converge._settle(CONSUMER, "token", 7, [proven])
        self.assertFalse(merged)
        self.assertIn("proof", detail)


if __name__ == "__main__":
    unittest.main()
