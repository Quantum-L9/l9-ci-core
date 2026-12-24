"""Every checkout of a Core commit names the Core repository.

Under ``workflow_call`` the ``github`` context belongs to the CALLER, and
``actions/checkout`` defaults ``repository`` to ``${{ github.repository }}``
(action.yml input ``repository``, default ``${{ github.repository }}``). A step
that checks out ``inputs.core-ref`` without ``repository:`` therefore asks the
caller repository for a Core sha. That is the defect that failed every
scheduled ``l9-repo-template`` binding run (run 48247568368, job 148109734609:
``fatal: remote error: upload-pack: not our ref ae793cbf...`` while syncing
``repository: Quantum-L9/l9-repo-template``), see
docs/campaigns/ccvc/C0-BINDING-CHECKOUT.md.

A checkout is a Core checkout when its ``ref`` reads a Core ref input
(``inputs.core-ref`` / ``inputs.core_ref``), when its ``path`` is ``core``, or
when its step name says it checks out Core. Each one must name
``repository: Quantum-L9/l9-ci-core`` literally.
"""

from __future__ import annotations

import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CORE_REPOSITORY = "Quantum-L9/l9-ci-core"
# Core's own trusted-checkout counts too: binding-converge.yml fetches Core with
# it, and the repository it names must be stated there just the same.
CHECKOUT = (
    "actions/checkout@",
    "Quantum-L9/l9-ci-core/.github/actions/trusted-checkout@",
)
CORE_REF_INPUT = re.compile(r"\binputs\.core[-_]ref\b")
CORE_STEP_NAME = re.compile(r"\bcheck\s*out\s+core\b", re.IGNORECASE)

# Every Core checkout known when this guard was written. The scan must find at
# least these, so the guard can never pass by discovering nothing.
KNOWN_CORE_CHECKOUTS = {
    (".github/workflows/binding-converge.yml", "plan", 0),
    (".github/workflows/binding-converge.yml", "converge", 1),
    (".github/workflows/release-runner.yml", "discover", 0),
    (".github/workflows/release-runner.yml", "release", 0),
    (".github/workflows/settings-runner.yml", "settings", 0),
}


def _steps(document: dict) -> list[tuple[str, list[dict]]]:
    if isinstance(document.get("jobs"), dict):
        return [
            (str(name), list(job.get("steps") or []))
            for name, job in document["jobs"].items()
            if isinstance(job, dict)
        ]
    runs = document.get("runs")
    if isinstance(runs, dict) and isinstance(runs.get("steps"), list):
        return [("<composite>", list(runs["steps"]))]
    return []


def core_checkouts(document: dict) -> list[tuple[str, int, dict]]:
    """(job, index among that job's checkouts, step) for each Core checkout."""
    found = []
    for job, steps in _steps(document):
        index = 0
        for step in steps:
            if not isinstance(step, dict):
                continue
            if not str(step.get("uses", "")).startswith(CHECKOUT):
                continue
            with_ = step.get("with") or {}
            ref = str(with_.get("ref", ""))
            path = str(with_.get("path", "")).strip().strip("/")
            name = str(step.get("name", ""))
            if (
                CORE_REF_INPUT.search(ref)
                or path == "core"
                or CORE_STEP_NAME.search(name)
            ):
                found.append((job, index, step))
            index += 1
    return found


def violations(document: dict) -> list[str]:
    return [
        f"{job}[checkout {index}] repository={(step.get('with') or {}).get('repository')!r}"
        for job, index, step in core_checkouts(document)
        if (step.get("with") or {}).get("repository") != CORE_REPOSITORY
    ]


def tracked_documents() -> dict[str, dict]:
    files = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    files += sorted((ROOT / ".github" / "actions").glob("*/action.y*ml"))
    return {
        path.relative_to(ROOT).as_posix(): yaml.safe_load(
            path.read_text(encoding="utf-8")
        )
        or {}
        for path in files
    }


PRE_FIX_BINDING_CONVERGE = """
on:
  workflow_call:
    inputs:
      core-ref: {required: true, type: string}
jobs:
  plan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4
        with:
          ref: ${{ inputs.core-ref }}
          persist-credentials: false
  converge:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4
        with:
          repository: ${{ matrix.consumer }}
          path: consumer
      - name: Check out Core at the requested commit
        uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4
        with:
          ref: ${{ inputs.core-ref }}
          persist-credentials: false
          path: core
"""


class DetectorTests(unittest.TestCase):
    def test_pre_fix_shape_is_caught(self) -> None:
        document = yaml.safe_load(PRE_FIX_BINDING_CONVERGE)
        self.assertEqual(
            [
                "plan[checkout 0] repository=None",
                "converge[checkout 1] repository=None",
            ],
            violations(document),
        )

    def test_consumer_checkout_is_not_a_core_checkout(self) -> None:
        document = yaml.safe_load(PRE_FIX_BINDING_CONVERGE)
        jobs = {(job, index) for job, index, _ in core_checkouts(document)}
        self.assertNotIn(("converge", 0), jobs)

    def test_caller_expression_is_not_accepted_as_core(self) -> None:
        document = yaml.safe_load(PRE_FIX_BINDING_CONVERGE)
        for step in document["jobs"]["plan"]["steps"]:
            step["with"]["repository"] = "${{ github.repository }}"
        self.assertEqual(
            ["plan[checkout 0] repository='${{ github.repository }}'"],
            violations(document)[:1],
        )

    def test_fixed_shape_passes(self) -> None:
        document = yaml.safe_load(PRE_FIX_BINDING_CONVERGE)
        document["jobs"]["plan"]["steps"][0]["with"]["repository"] = CORE_REPOSITORY
        document["jobs"]["converge"]["steps"][1]["with"]["repository"] = CORE_REPOSITORY
        self.assertEqual([], violations(document))


class CoreCheckoutRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.documents = tracked_documents()

    def test_scan_finds_every_known_core_checkout(self) -> None:
        found = {
            (path, job, index)
            for path, document in self.documents.items()
            for job, index, _ in core_checkouts(document)
        }
        self.assertLessEqual(KNOWN_CORE_CHECKOUTS, found)

    def test_every_core_checkout_names_the_core_repository(self) -> None:
        failures = {
            path: problems
            for path, document in self.documents.items()
            if (problems := violations(document))
        }
        self.assertEqual({}, failures)


if __name__ == "__main__":
    unittest.main()
