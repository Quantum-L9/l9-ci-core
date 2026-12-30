"""Core's promotion canary (``tools/promotion_canary.py``, AGENTS.md §40).

The generated workflow is compared byte for byte with what the tool renders from
the current ``org-ci.yml``; the plan, the applicability decision and the verdict
run here against real files, a real git history and recorded legs.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import textwrap
import sys
import os
import re
import subprocess
import tempfile
import unittest
import urllib.parse
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "promotion_canary.py"
sys.path.insert(0, str(ROOT / "tools"))

import canary_reuse  # noqa: E402
import target_visibility  # noqa: E402

from tests.tools.test_target_visibility import github as live_visibility  # noqa: E402

#: ``always()``, but never after a refused target (AGENTS.md §111).
ALWAYS = f"always() && {target_visibility.LEG_PASSED}"

# CIA-NIGHTLY-CODEQL-ADMIT-10 (operator ruling 2026-12-12): the ten repositories
# admitted to the nightly CodeQL population, in declaration order, with the
# language the ruling names for each. Six remain: one was retired on 2026-12-24,
# and the private ones left this public declaration on 2026-12-30 (AGENTS.md §111).
CODEQL_ADMITTED: dict[str, str] = {
    "Quantum-L9/SEO-Bot": "typescript",
    "Quantum-L9/Website-Bot": "typescript",
    "Quantum-L9/l9-graphiti-memory": "python",
    "Quantum-L9/l9-observability-core": "python",
    "Quantum-L9/l9-pr-repair": "python",
    "Quantum-L9/Gate_SDK": "python",
}


def _load():
    spec = importlib.util.spec_from_file_location("core_promotion_canary", TOOL)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pc = _load()
ADMISSION = (ROOT / pc.PROVISION_ACTION).read_text(encoding="utf-8")
COMPATIBILITY = (ROOT / pc.SDK_COMPATIBILITY).read_text(encoding="utf-8")


def write_admission(root: Path) -> None:
    """The provision-sdk action and compatibility manifest a tree carries."""
    for path, text in (
        (pc.PROVISION_ACTION, ADMISSION),
        (pc.SDK_COMPATIBILITY, COMPATIBILITY),
    ):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


ORG_CI_TEXT = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
# The central Semgrep scan (docs/semgrep-runs-nightly.md): the scan
# legs and the admitted leg render it.
SCAN_TEXT = (ROOT / pc.SCAN).read_text(encoding="utf-8")
# The reusable security.yml call org-ci.yml made before the security checks
# became jobs of their own (docs/security-checks.md), at the revision main
# pinned. A base leg renders an older org-ci.yml that still has it, so the
# canary keeps inlining reusable jobs; with_security() adds one to a variant.
SECURITY_SHA = "802ffda7da59892cce9107f865d9d9afb99f7739"
SECURITY_JOB = f"""\
  # A reusable job ahead of analyze, as #312 adds.
  security:
    if: >-
      github.event_name != 'push'
    uses: Quantum-L9/l9-ci-core/.github/workflows/security.yml@{SECURITY_SHA}
    with:
      gitleaks-scope: event

"""
ENFORCE = """
      - name: Enforce security scan (secrets, dependency audit)
        if: always()
        env:
          SECURITY_RESULT: ${{ needs.security.result }}
        run: |
          test "${SECURITY_RESULT}" = success
"""


def with_security(org_ci: str) -> str:
    """org-ci.yml as #312 shapes it: a security job that analyze needs.

    The committed org-ci.yml already has it; a variant without it gains it.
    """
    if "\n  security:\n" in org_ci:
        return org_ci
    return (
        org_ci.replace("\njobs:\n", "\njobs:\n" + SECURITY_JOB, 1).rstrip("\n")
        + "\n"
        + ENFORCE
    )


def security_provider(name: str, path: str, sha: str, values: dict[str, str]) -> str:
    workflow = (ROOT / path).read_text(encoding="utf-8")
    return pc.inline_job(name, workflow, values, f"{path}@{sha}")


def leg_steps(workflow: str, job: str) -> list[dict[str, object]]:
    return yaml.safe_load(workflow)["jobs"][job]["steps"]


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.org_ci = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
        self.canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")

    def test_the_committed_canary_fits_githubs_workflow_file_limit(self) -> None:
        # GitHub starts no run for a workflow file over 500 KB
        # (docs.github.com/en/actions/reference/limits, "Workflow file size"):
        # the push of a canary over it reports a failed run with no jobs, and
        # the pull-request canary silently never runs (CI-LAT-2, l9-ci-core#439).
        size = (ROOT / pc.CANARY).stat().st_size
        self.assertLessEqual(size, 500 * 1024, f"{pc.CANARY} is {size} bytes")

    def test_the_committed_canary_keeps_a_tenth_of_the_limit_free(self) -> None:
        # Main's expanded render reached 512,042 bytes once #439 added 272
        # (AGENTS.md §62). The compact form must keep real headroom, so the
        # next org-ci.yml change does not silently stop the canary again.
        size = (ROOT / pc.CANARY).stat().st_size
        self.assertLessEqual(size, 460_800, f"{pc.CANARY} is {size} bytes")

    def test_the_committed_canary_is_the_render_of_org_ci(self) -> None:
        base = pc.embedded_base(self.canary)
        # The inlined security.yml is the one at org-ci.yml's pin, which the
        # committed canary carries; the working tree's may already be newer.
        # This is how `render --check` reads it, without git history.
        head_part = self.canary.split(pc.BASE_BEGIN, 1)[0]
        provider = pc.embedded_provider(head_part)
        self.assertEqual(
            pc.render(self.org_ci, base, provider, ADMISSION, SCAN_TEXT), self.canary
        )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, pc.main(["--root", str(ROOT), "render", "--check"]))

    def test_the_head_leg_runs_org_ci_steps_verbatim_apart_from_the_target(
        self,
    ) -> None:
        steps = pc.analyze_steps(self.org_ci)
        for old, new in pc.REPLACEMENTS:
            steps = steps.replace(old, new.replace("@@SIDE@@", "head"))
        for old, new in pc.OPTIONAL_REPLACEMENTS:
            steps = steps.replace(old, new)
        # A reusable job's result is the only other rewrite: analyze reads it
        # from the inlined job's result step instead of `needs`.
        for name, _path, _sha, _values in pc.reusable_jobs(self.org_ci):
            steps = steps.replace(
                f"${{{{ needs.{name}.result }}}}",
                f"${{{{ steps.{name}__result.outputs.result }}}}",
            )
        # The canary declares no inputs: each `inputs.X || default` is written
        # as its default, so the rendered workflow reads no undefined input.
        steps = pc.undeclared_defaults(steps)
        # Verbatim in the workflow a runner reads: the committed file is
        # compact (§62) and its repeated steps are aliases of the first.
        # A step with a status function also waits for the leg's first step
        # (AGENTS.md §111).
        self.assertIn(target_visibility.gate(steps), pc.expand(self.canary))
        org = yaml.safe_load(self.org_ci)["jobs"]["analyze"]["steps"]
        head = leg_steps(self.canary, "head")
        # Inlined sibling jobs' results come first; analyze's own steps follow.
        prefixes = tuple(f"{j[0]}__" for j in pc.reusable_jobs(self.org_ci))
        prefixes += tuple(f"{j[0]}__" for j in pc.step_jobs(self.org_ci))
        if prefixes:
            last = max(
                i
                for i, s in enumerate(head)
                if str(s.get("id", "")).startswith(prefixes)
                or str(s.get("name", "")).startswith("Clear the workspace")
            )
            head = head[last + 1 :]
        else:
            head = head[1:]
        self.assertEqual(
            [s.get("uses") or s.get("name") for s in org],
            [s.get("uses") or s.get("name") for s in head[: len(org)]],
        )

    def test_the_base_leg_is_the_same_render_for_the_base_org_ci(self) -> None:
        block = pc.base_block(self.org_ci, security_provider)
        self.assertTrue(block.startswith(pc.BASE_BEGIN))
        self.assertTrue(block.endswith(pc.BASE_END))
        rendered = pc.render(
            self.org_ci, block, security_provider, ADMISSION, SCAN_TEXT
        )
        head = leg_steps(rendered, "head")
        base = leg_steps(rendered, "base")
        self.assertEqual(len(head), len(base))
        dumped = yaml.safe_dump(base)
        self.assertIn("canary-base-${{ matrix.slug }}", dumped)
        self.assertNotIn("canary-head-", dumped)
        record = next(s for s in base if s.get("name") == "Record the canary leg")
        upload = next(
            s for s in base if s.get("name") == "Upload the canary leg record"
        )
        self.assertEqual("base", record["env"]["SIDE"])
        self.assertEqual(pc.steps_digest(self.org_ci), record["env"]["DIGEST"])
        self.assertEqual(
            "promotion-canary-base-${{ matrix.slug }}", upload["with"]["name"]
        )

    def test_no_target_reference_survives(self) -> None:
        for job in ("head", "base"):
            refusal, *steps = leg_steps(self.canary, job)
            # The first step alone reads the host, to compare it with the target.
            self.assertEqual("target_visibility", refusal["id"])
            text = yaml.safe_dump(steps)
            self.assertNotRegex(text, r"github\.(repository|sha|ref)\b")
            self.assertIn("matrix.repository", text)
            self.assertIn("matrix.revision", text)

    def test_a_new_target_reference_is_refused_not_carried(self) -> None:
        changed = self.org_ci.replace(
            "          REVISION: ${{ github.sha }}\n",
            "          REVISION: ${{ github.sha }}\n          BASE: ${{ github.base_ref }}\n",
            1,
        )
        with self.assertRaisesRegex(pc.CanaryError, "cannot retarget"):
            pc.leg_job("head", changed, security_provider)

    def test_a_vanished_target_reference_is_refused(self) -> None:
        changed = self.org_ci.replace("${{ github.ref }}", "refs/heads/main")
        with self.assertRaisesRegex(pc.CanaryError, "no longer contains"):
            pc.leg_job("head", changed, security_provider)

    def test_a_stale_or_baseless_canary_fails_the_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / pc.ORG_CI).parent.mkdir(parents=True)
            (root / pc.ORG_CI).write_text(self.org_ci, encoding="utf-8")
            (root / pc.SCAN).write_text(SCAN_TEXT, encoding="utf-8")
            write_admission(root)
            (root / pc.CANARY).write_text(self.canary + "# drift\n", encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(1, pc.main(["--root", tmp, "render", "--check"]))
            # The committed canary is compact (§62): cut its base span by the
            # markers, not by the expanded text embedded_base returns.
            begin = self.canary.index(pc.BASE_BEGIN)
            end = self.canary.index(pc.BASE_END) + len(pc.BASE_END)
            without_base = self.canary[:begin] + self.canary[end:]
            (root / pc.CANARY).write_text(without_base, encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, pc.main(["--root", tmp, "render", "--check"]))

    def test_every_job_is_read_only_and_the_verdict_decides_itself(self) -> None:
        jobs = yaml.safe_load(self.canary)["jobs"]
        # Each reusable org-ci job runs as a sibling job ahead of its leg (#327):
        # head and admitted from this org-ci.yml, base from the base org-ci.yml.
        own = [name for name, *_ in pc.reusable_jobs(self.org_ci)]
        own += [name for name, _ in pc.step_jobs(self.org_ci)]
        base_siblings = [job for job in jobs if job.startswith("base__")]
        scanbase_siblings = [job for job in jobs if job.startswith("scanbase__")]
        self.assertEqual(
            [
                "plan",
                *[f"head__{name}" for name in own],
                "head",
                # central-semgrep.yml has no reusable job: no scan siblings.
                "scan",
                "admitted",
                *base_siblings,
                "base",
                *scanbase_siblings,
                "scanbase",
                "verdict",
            ],
            list(jobs),
        )
        for name, job in jobs.items():
            with self.subTest(job=name):
                self.assertEqual({"contents": "read"}, job["permissions"])
        self.assertEqual("${{ always() }}", jobs["verdict"]["if"])
        env = next(
            s for s in jobs["verdict"]["steps"] if s.get("name") == "Judge the canary"
        )["env"]
        for leg in ("head", "base", "admitted", "scan", "scanbase"):
            self.assertEqual(
                f"${{{{ needs.{leg}.result }}}}",
                env[f"L9_CANARY_{leg.upper()}_RESULT"],
            )
        self.assertEqual("${{ needs.plan.outputs.scan }}", env["L9_CANARY_SCAN"])
        self.assertEqual(
            f"${{{{ ({pc.TEXT_EDIT}) && 'Promotion canary (text edit, no verdict)'"
            " || 'Promotion canary (Core)' }}",
            jobs["verdict"]["name"],
        )
        self.assertEqual(
            ["plan", "head", "scan", "admitted", "base", "scanbase"],
            jobs["verdict"]["needs"],
        )
        for leg in ("head", "scan", "admitted", "base", "scanbase"):
            self.assertIs(False, jobs[leg]["strategy"]["fail-fast"])
        # A leg with sibling jobs needs them and runs whatever they concluded
        # (org-ci.yml enforces their results inside the leg); without
        # siblings it needs only the plan.
        for leg, condition in (
            ("head", pc.HEAD_IF),
            ("scan", pc.HEAD_IF),
            ("base", pc.BASE_IF),
            ("scanbase", pc.BASE_IF),
            ("admitted", pc.ADMITTED_IF),
        ):
            with self.subTest(leg=leg):
                siblings = [job for job in jobs if job.startswith(f"{leg}__")]
                if siblings:
                    self.assertEqual(["plan", *siblings], jobs[leg]["needs"])
                    self.assertEqual(
                        f"${{{{ !cancelled() && ({condition}) }}}}", jobs[leg]["if"]
                    )
                else:
                    self.assertEqual("plan", jobs[leg]["needs"])
                    self.assertEqual(condition, jobs[leg]["if"])

    def test_the_verdict_downloads_both_legs_of_one_run(self) -> None:
        """The #312 failure: a differential plan must reach base-<slug> records.

        Both legs run in the pull request's own run and upload
        promotion-canary-<side>-<slug>; the verdict downloads that pattern from
        the same run, and judge() reads <side>-<slug>.json.
        """
        jobs = yaml.safe_load(self.canary)["jobs"]
        download = next(
            s
            for s in jobs["verdict"]["steps"]
            if s.get("name") == "Download the canary leg records"
        )
        self.assertEqual("promotion-canary-*", download["with"]["pattern"])
        self.assertTrue(download["with"]["merge-multiple"])
        self.assertNotIn("run-id", download["with"])
        for side in ("head", "base"):
            upload = next(
                s
                for s in jobs[side]["steps"]
                if s.get("name") == "Upload the canary leg record"
            )
            self.assertEqual(
                f"promotion-canary-{side}-${{{{ matrix.slug }}}}",
                upload["with"]["name"],
            )
            self.assertTrue(
                upload["with"]["path"].endswith(f"/{side}-${{{{ matrix.slug }}}}.json")
            )

    def test_no_paths_filter_so_the_check_always_reports(self) -> None:
        on = yaml.safe_load(self.canary)[True]
        self.assertNotIn("paths", on["pull_request"])
        self.assertNotIn("paths-ignore", on["pull_request"])

    def test_one_verdict_per_pushed_head(self) -> None:
        """Row 22: `make pr` pushes, then edits the body. The edit must neither
        cancel the push run nor post a `Promotion canary (Core)` check; a base
        retarget, also `edited`, must still be judged in full."""
        workflow = yaml.safe_load(self.canary)
        on = workflow[True]
        self.assertEqual(
            ["opened", "synchronize", "reopened", "edited"],
            on["pull_request"]["types"],
        )
        self.assertIn("workflow_dispatch", on)
        concurrency = workflow["concurrency"]
        self.assertTrue(concurrency["cancel-in-progress"])
        self.assertTrue(
            concurrency["group"].endswith(
                f"${{{{ ({pc.TEXT_EDIT}) && '-text-edit' || '' }}}}"
            )
        )
        jobs = workflow["jobs"]
        self.assertEqual(f"${{{{ !({pc.TEXT_EDIT}) }}}}", jobs["plan"]["if"])
        self.assertEqual("${{ always() }}", jobs["verdict"]["if"])
        name = jobs["verdict"]["name"]
        self.assertTrue(name.endswith("|| 'Promotion canary (Core)' }}"))
        self.assertIn("'Promotion canary (text edit, no verdict)'", name)
        env = next(
            s for s in jobs["verdict"]["steps"] if s.get("name") == "Judge the canary"
        )["env"]
        self.assertEqual(f"${{{{ {pc.TEXT_EDIT} }}}}", env["L9_CANARY_TEXT_EDIT"])

    def test_a_text_edit_is_identified_by_what_it_changed(self) -> None:
        """Only a title or body change, with no base change, is a text edit."""
        self.assertIn("github.event.action == 'edited'", pc.TEXT_EDIT)
        self.assertIn("github.event.changes.base == null", pc.TEXT_EDIT)
        self.assertIn("github.event.changes.title != null", pc.TEXT_EDIT)
        self.assertIn("github.event.changes.body != null", pc.TEXT_EDIT)


class ConsumerEventTests(unittest.TestCase):
    """Row 27: a consumer leg's make never runs under the Core PR's event."""

    def setUp(self) -> None:
        self.org_ci = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")

    def verify_step(self, workflow: str, job: str) -> dict[str, object]:
        return next(
            s
            for s in yaml.safe_load(workflow)["jobs"][job]["steps"]
            if s.get("id") == "repository_verify"
        )

    def test_org_ci_runs_its_own_event_and_carries_every_optional_anchor(self) -> None:
        # The merge-group base left analyze with the CENTRAL-DIFF baseline
        # (docs/semgrep-runs-nightly.md) and came back with CI-LAT-2 (CTO answer
        # A-CL-004): the Analyze checkout fetches it so a merge group's test
        # phase is scoped by its own range. The canary empties it in every leg,
        # so a leg never fetches it. Every optional anchor is present again.
        # The Biome job names its own merge-group base; it is inlined as a
        # sibling, whose event fields are emptied, so analyze's steps are what
        # the anchors are judged against.
        analyze = pc.analyze_steps(self.org_ci) + SCAN_TEXT
        for old, _ in pc.OPTIONAL_REPLACEMENTS:
            with self.subTest(anchor=old):
                self.assertIn(old, analyze)
        data = yaml.safe_load(self.org_ci)
        step = next(
            s
            for s in data["jobs"]["analyze"]["steps"]
            if s.get("id") == "repository_verify"
        )
        self.assertEqual("", step["with"]["event-name"])
        self.assertEqual("", step["with"]["event-ref"])

    def test_every_leg_verifies_its_consumer_as_a_push_of_the_checked_out_branch(
        self,
    ) -> None:
        committed = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        rendered = pc.render(
            self.org_ci,
            pc.base_block(self.org_ci, security_provider),
            security_provider,
            ADMISSION,
            SCAN_TEXT,
        )
        # The org-ci legs verify the consumer. A scan leg runs no make when it
        # renders central-semgrep.yml; scanbase falls back to the base's
        # org-ci.yml while the base predates central-semgrep.yml, and then
        # verifies too, so it is held to the same rule whenever it verifies.
        cases = [(committed, "head"), (committed, "base"), (rendered, "head")]
        cases += [(rendered, "base")]
        scanbase = yaml.safe_load(committed)["jobs"]["scanbase"]["steps"]
        if any(s.get("id") == "repository_verify" for s in scanbase):
            cases.append((committed, "scanbase"))
        for workflow, side in cases:
            with self.subTest(side=side):
                inputs = self.verify_step(workflow, side)["with"]
                self.assertEqual("push", inputs["event-name"])
                self.assertEqual("refs/heads/${{ matrix.branch }}", inputs["event-ref"])

    def test_no_leg_resolves_a_merge_group_base(self) -> None:
        rendered = pc.render(
            self.org_ci,
            pc.base_block(self.org_ci, security_provider),
            security_provider,
            ADMISSION,
            SCAN_TEXT,
        )
        # The baseline left with Semgrep (docs/semgrep-runs-nightly.md); a base leg rendered from
        # an older org-ci.yml still carries it, never with a merge-group base.
        committed = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        for workflow in (rendered, committed):
            jobs = yaml.safe_load(workflow)["jobs"]
            for side, job in jobs.items():
                for step in job.get("steps", []):
                    if step.get("id") == "baseline":
                        with self.subTest(side=side):
                            self.assertEqual("", step["env"]["MERGE_GROUP_BASE"])
            for side in ("head", "scan", "admitted"):
                self.assertNotIn("id: baseline", yaml.safe_dump(jobs[side]))


class ReusableJobTests(unittest.TestCase):
    """A job org-ci.yml adds ahead of analyze is canaried with that job (#312)."""

    def setUp(self) -> None:
        self.org_ci = with_security((ROOT / pc.ORG_CI).read_text(encoding="utf-8"))
        self.workflow = pc.render(
            self.org_ci,
            pc.base_block(self.org_ci, security_provider),
            security_provider,
            ADMISSION,
            SCAN_TEXT,
        )
        self.steps = leg_steps(self.workflow, "head")

    def test_the_reusable_job_is_found_with_its_pin_and_inputs(self) -> None:
        self.assertEqual(
            [
                (
                    "security",
                    ".github/workflows/security.yml",
                    SECURITY_SHA,
                    {"gitleaks-scope": "event"},
                )
            ],
            pc.reusable_jobs(self.org_ci),
        )

    def test_each_leg_runs_the_security_job_as_a_sibling_ahead_of_analyze(
        self,
    ) -> None:
        jobs = yaml.safe_load(self.workflow)["jobs"]
        # The base siblings are the base org-ci.yml's step jobs, embedded from
        # the base tip, so they are read from the rendered file.
        base_siblings = [job for job in jobs if job.startswith("base__")]
        self.assertEqual("base__security", base_siblings[0])
        self.assertIn("base__codeql", base_siblings)
        self.assertEqual(
            [
                "plan",
                "head__security",
                # P0 C.3: the scanners are one org-ci.yml step job; CodeQL is
                # its own.
                "head__scanners",
                "head__codeql",
                "head",
                # The scan legs run central-semgrep.yml, which has no sibling
                # job; the admitted leg is a scan leg.
                "scan",
                "admitted",
                *base_siblings,
                "base",
                "verdict",
            ],
            list(jobs),
        )
        for side, condition in (
            ("head", pc.HEAD_IF),
            ("base", pc.BASE_IF),
        ):
            with self.subTest(side=side):
                sibling = jobs[f"{side}__security"]
                self.assertEqual("plan", sibling["needs"])
                self.assertEqual(condition, sibling["if"])
                self.assertEqual({"contents": "read"}, sibling["permissions"])
                self.assertIs(False, sibling["strategy"]["fail-fast"])
                upload = sibling["steps"][-1]
                self.assertEqual(ALWAYS, upload["if"])
                self.assertEqual(
                    f"canary-job-{side}-security-${{{{ matrix.slug }}}}",
                    upload["with"]["name"],
                )
                self.assertEqual("error", upload["with"]["if-no-files-found"])
                self.assertIn("${{ job.status }}", yaml.safe_dump(sibling["steps"][-2]))
                leg = jobs[side]
                self.assertEqual(
                    [
                        "plan",
                        f"{side}__security",
                        *(
                            f"{side}__{name}"
                            # P0 C.3: the scanners are one job.
                            for name in ("scanners", "codeql")
                        ),
                    ],
                    leg["needs"],
                )
                self.assertEqual(f"${{{{ !cancelled() && ({condition}) }}}}", leg["if"])
                steps = leg["steps"]
                ids = [s.get("id") for s in steps]
                names = [s.get("name") for s in steps]
                self.assertEqual("target_visibility", ids[0])
                download = steps[1]
                self.assertEqual(
                    f"canary-job-{side}-security-${{{{ matrix.slug }}}}",
                    download["with"]["pattern"],
                )
                self.assertNotIn("name", download["with"])
                result = ids.index("security__result")
                self.assertLess(
                    result, names.index("Checkout immutable event revision")
                )
                enforce = next(
                    s
                    for s in steps
                    if str(s.get("name", "")).startswith("Enforce security")
                )
                self.assertEqual(
                    "${{ steps.security__result.outputs.result }}",
                    enforce["env"]["SECURITY_RESULT"],
                )
                self.assertNotIn("security__gitleaks", ids)

    def test_a_missing_or_unknown_sibling_result_reads_as_failure(self) -> None:
        jobs = yaml.safe_load(self.workflow)["jobs"]
        step = next(
            s for s in jobs["head"]["steps"] if s.get("id") == "security__result"
        )
        script = step["run"]
        with tempfile.TemporaryDirectory() as directory:
            for written, expected in (
                (None, "failure"),
                ("", "failure"),
                ("success", "success"),
                ("failure", "failure"),
                ("cancelled", "cancelled"),
                ("skipped", "failure"),
            ):
                with self.subTest(written=written):
                    temp = Path(directory, str(written))
                    (temp / "canary-job").mkdir(parents=True)
                    if written is not None:
                        (temp / "canary-job" / "security.result").write_text(
                            written + "\n", encoding="utf-8"
                        )
                    output = temp / "output"
                    subprocess.run(
                        ["bash", "-c", script],
                        check=True,
                        capture_output=True,
                        env={
                            "RUNNER_TEMP": str(temp),
                            "GITHUB_OUTPUT": str(output),
                            "PATH": "/usr/bin:/bin",
                        },
                    )
                    self.assertEqual(
                        f"result={expected}\n", output.read_text(encoding="utf-8")
                    )

    def test_the_inlined_job_is_retargeted_and_isolated(self) -> None:
        jobs = yaml.safe_load(self.workflow)["jobs"]
        steps = jobs["head__security"]["steps"]
        by_id = {s.get("id"): s for s in steps}
        checkout = by_id["security__s0"]
        self.assertEqual("${{ matrix.repository }}", checkout["with"]["repository"])
        self.assertEqual("${{ matrix.revision }}", checkout["with"]["ref"])
        gitleaks = by_id["security__gitleaks"]["env"]
        self.assertEqual("push", gitleaks["EVENT_NAME"])
        self.assertEqual("${{ matrix.revision }}", gitleaks["EVENT_SHA"])
        self.assertEqual("", gitleaks["PUSH_BEFORE"])
        self.assertEqual("event", gitleaks["GITLEAKS_SCOPE"])
        text = yaml.safe_dump(steps)
        self.assertNotRegex(text, r"\binputs\.")
        self.assertNotIn("github.event.", text)
        self.assertNotIn("needs.security", yaml.safe_dump(jobs["head"]["steps"]))
        self.assertEqual(pc.SIBLING_TIMEOUT, jobs["head__security"]["timeout-minutes"])
        self.assertEqual(pc.LEG_TIMEOUT, jobs["head"]["timeout-minutes"])

    def test_a_leg_has_the_limit_of_the_job_whose_steps_it_runs(self) -> None:
        # A leg that runs analyze's steps under a tighter limit than analyze
        # is cancelled where the required check would have finished (#704).
        org_ci = yaml.safe_load(
            (ROOT / ".github/workflows/org-ci.yml").read_text("utf-8")
        )
        self.assertEqual(org_ci["jobs"]["analyze"]["timeout-minutes"], pc.LEG_TIMEOUT)

    def test_no_step_or_job_is_allowed_to_fail_open(self) -> None:
        """Core forbids continue-on-error (test_workflow_integrity_clean)."""
        for workflow in (self.workflow, (ROOT / pc.CANARY).read_text("utf-8")):
            self.assertNotIn("continue-on-error", workflow)

    def test_the_check_reads_the_inlined_job_from_the_workflow_itself(self) -> None:
        head_part = self.workflow.split(pc.BASE_BEGIN, 1)[0]
        self.assertEqual(
            self.workflow,
            pc.render(
                self.org_ci,
                pc.embedded_base(self.workflow),
                pc.embedded_provider(head_part),
                ADMISSION,
                SCAN_TEXT,
            ),
        )
        provide = pc.embedded_provider("")
        with self.assertRaisesRegex(pc.CanaryError, "no inlined"):
            provide("security", ".github/workflows/security.yml", SECURITY_SHA, {})

    def test_unsupported_shapes_are_refused_not_left_out(self) -> None:
        for job in (
            "  other:\n    runs-on: ubuntu-24.04\n    steps: []\n",
            "  other:\n    uses: actions/other/.github/workflows/x.yml@v1\n",
            "  other:\n    uses: Quantum-L9/l9-ci-core/.github/workflows/x.yml@main\n",
            "  other:\n    uses: Quantum-L9/l9-ci-core/.github/workflows/x.yml@"
            + "2" * 40
            + "\n    secrets: inherit\n",
        ):
            with self.subTest(job=job.split("\n")[1]):
                org = self.org_ci.replace("\njobs:\n", "\njobs:\n" + job, 1)
                with self.assertRaises(pc.CanaryError):
                    pc.reusable_jobs(org)
        two_jobs = (ROOT / ".github/workflows/security.yml").read_text("utf-8") + (
            "  second:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: true\n"
        )
        with self.assertRaisesRegex(pc.CanaryError, "one-job"):
            pc.inline_job("security", two_jobs, {}, "x")
        unmapped = self.org_ci.replace(
            "${{ needs.security.result }}", "${{ needs.security.outputs.x }}"
        )
        with self.assertRaisesRegex(pc.CanaryError, "needs"):
            pc.leg_job("head", unmapped, security_provider)

    def test_adding_a_job_makes_the_change_differential(self) -> None:
        # org-ci.yml without the added reusable job: the base before the job.
        main = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
        self.assertNotEqual(pc.steps_digest(main), pc.steps_digest(self.org_ci))
        header_only = "# comment\n" + main
        self.assertEqual(pc.steps_digest(main), pc.steps_digest(header_only))


class DeclarationTests(unittest.TestCase):
    def test_the_committed_declaration(self) -> None:
        entries = pc.load_declaration(ROOT)
        canary = [
            "Quantum-L9/Cursor-Governance",
            "Quantum-L9/Cognitive.Engine.Graphs",
            "Quantum-L9/Enrichment.Inference.Engine",
            "Quantum-L9/l9-ci-sdk",
            "Quantum-L9/l9-ci-core",
            "Quantum-L9/.github",
        ]
        # Nightly-only (CIA-NIGHTLY-CODEQL, 2026-12-11): CodeQL default setup
        # is off org-wide, so Core's nightly sink is their full-branch CodeQL
        # source; they are not legs of the canary on every Core PR.
        nightly_only = [
            "Quantum-L9/l9-ci-debt-intelligence",
            "Quantum-L9/l9-ci-debt-lsp",
            "Quantum-L9/l9-assurance",
            "Quantum-L9/l9-ci-debt-resolver",
            "Quantum-L9/l9-conformance",
            "Quantum-L9/l9-harness",
            "Quantum-L9/l9-node-template",
            "Quantum-L9/l9-semantic-compiler-engine",
        ]
        self.assertEqual(
            canary + nightly_only + list(CODEQL_ADMITTED),
            [e["repository"] for e in entries],
        )
        # This file is public, so it declares no private repository.
        self.assertEqual([], [e["repository"] for e in entries if e["private"]])
        self.assertEqual(canary, [e["repository"] for e in entries if e["canary"]])
        # .github exposed the dirty-tree break (#278) and is judged by the
        # canary; since 2026-12-11 it is also scanned nightly (CodeQL).
        self.assertEqual([], [e["repository"] for e in entries if not e["nightly"]])
        self.assertEqual(6, len(pc.canary_entries(entries)))
        # Twenty-eight until the eight private repositories left (AGENTS.md §111).
        self.assertEqual(20, len([e for e in entries if e["nightly"]]))

    def test_the_operator_admitted_codeql_population(self) -> None:
        # CIA-NIGHTLY-CODEQL-ADMIT-10 (master M-ASN-CI-240), operator ruling
        # 2026-12-12: of the repositories left without full-branch CodeQL when
        # default setup went off, ten joined the nightly sink. These are the ones
        # still scanned from here. Their CodeQL languages are detected from
        # tracked files by org-ci.yml's codeql_scope step; the ruling names the
        # language each must be analysed in.
        entries = {e["repository"]: e for e in pc.load_declaration(ROOT)}
        self.assertEqual(6, len(CODEQL_ADMITTED))
        for name in CODEQL_ADMITTED:
            with self.subTest(repository=name):
                entry = entries[name]
                self.assertEqual("main", entry["branch"])
                self.assertIs(False, entry["private"])
                # Nightly-only: no leg in the canary run on every Core PR.
                self.assertIs(False, entry["canary"])
                self.assertIs(True, entry["nightly"])
        self.assertTrue(
            set(CODEQL_ADMITTED).isdisjoint(
                e["repository"] for e in pc.canary_entries(list(entries.values()))
            )
        )

    # A private repository declared ``private: false`` was once resolved with the
    # job's own ``github.token``, which cannot read it, and one bad flag stopped the
    # whole nightly plan (2026-12-11, run 48748686132). The flag is no longer trusted:
    # the plan asks GitHub (tools/target_visibility.py), so a wrong flag leaves that
    # repository out and fails the run by count
    # (tests/tools/test_target_visibility.py PlannerTests).

    def test_nightly_defaults_to_true(self) -> None:
        good = {"repository": "Quantum-L9/a", "branch": "main", "private": False}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / pc.DECLARATION
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps({"schema": pc.SCHEMA, "repositories": [good]}),
                encoding="utf-8",
            )
            self.assertEqual(
                [{**good, "nightly": True, "canary": True}],
                pc.load_declaration(Path(tmp)),
            )

    def _declare(self, tmp: str, repositories: list[dict[str, object]]) -> Path:
        path = Path(tmp) / pc.DECLARATION
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"schema": pc.SCHEMA, "repositories": repositories}),
            encoding="utf-8",
        )
        return Path(tmp)

    def test_a_nightly_only_entry_is_left_out_of_the_canary(self) -> None:
        both = {"repository": "Quantum-L9/a", "branch": "main", "private": False}
        nightly_only = {**both, "repository": "Quantum-L9/b", "canary": False}
        canary_only = {**both, "repository": "Quantum-L9/c", "nightly": False}
        with tempfile.TemporaryDirectory() as tmp:
            entries = pc.load_declaration(
                self._declare(tmp, [both, nightly_only, canary_only])
            )
        self.assertEqual(
            ["Quantum-L9/a", "Quantum-L9/c"],
            [e["repository"] for e in pc.canary_entries(entries)],
        )
        self.assertEqual(
            ["Quantum-L9/a", "Quantum-L9/b"],
            [e["repository"] for e in entries if e["nightly"]],
        )

    def test_an_entry_run_nowhere_is_refused(self) -> None:
        nowhere = {
            "repository": "Quantum-L9/a",
            "branch": "main",
            "private": False,
            "canary": False,
            "nightly": False,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = self._declare(tmp, [nowhere])
            with self.assertRaisesRegex(pc.CanaryError, "nothing would run it"):
                pc.load_declaration(root)

    def test_invalid_declarations_are_refused(self) -> None:
        good = {"repository": "Quantum-L9/a", "branch": "main", "private": False}
        for repositories in (
            [],
            [{**good, "repository": "other/a"}],
            [{**good, "repository": "Quantum-L9/../x"}],
            [{**good, "branch": "../x"}],
            [{**good, "private": "no"}],
            [{**good, "nightly": "no"}],
            [{**good, "canary": "no"}],
            [{**good, "canary": 0}],
            [{"repository": "Quantum-L9/a", "branch": "main"}],
            [{**good, "extra": 1}],
            [{**good, "known_red": {"reason": "retired"}}],
            [good, {**good, "repository": "quantum-l9/A"}],
        ):
            with (
                self.subTest(repositories=repositories),
                tempfile.TemporaryDirectory() as tmp,
            ):
                path = Path(tmp) / pc.DECLARATION
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps({"schema": pc.SCHEMA, "repositories": repositories}),
                    encoding="utf-8",
                )
                with self.assertRaises(pc.CanaryError):
                    pc.load_declaration(Path(tmp))


def _git(tmp: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", tmp, *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class PlanTests(unittest.TestCase):
    """The plan, against a real two-commit history (HEAD^1 is the base tip)."""

    def setUp(self) -> None:
        self.org_ci = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
        self.changed = self.org_ci + "      # a changed analyze step\n"

    def repo(self, tmp: str, head_org_ci: str, embedded_from: str) -> None:
        root = Path(tmp)
        _git(tmp, "init", "-q")
        _git(tmp, "config", "user.email", "t@example.invalid")
        _git(tmp, "config", "user.name", "t")
        for path in (pc.ORG_CI, pc.DECLARATION):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / pc.DECLARATION).write_text(
            (ROOT / pc.DECLARATION).read_text("utf-8"), encoding="utf-8"
        )
        (root / pc.ORG_CI).write_text(self.org_ci, encoding="utf-8")
        (root / pc.SCAN).write_text(SCAN_TEXT, encoding="utf-8")
        write_admission(root)
        (root / pc.CANARY).write_text(
            pc.render(
                self.org_ci,
                pc.base_block(self.org_ci, security_provider, SCAN_TEXT),
                security_provider,
                ADMISSION,
                SCAN_TEXT,
            ),
            encoding="utf-8",
        )
        (root / "README.md").write_text("x\n", encoding="utf-8")
        _git(tmp, "add", ".")
        _git(tmp, "commit", "-qm", "base")
        (root / pc.ORG_CI).write_text(head_org_ci, encoding="utf-8")
        (root / pc.CANARY).write_text(
            pc.render(
                head_org_ci,
                pc.base_block(embedded_from, security_provider, SCAN_TEXT),
                security_provider,
                ADMISSION,
                SCAN_TEXT,
            ),
            encoding="utf-8",
        )
        (root / "README.md").write_text("y\n", encoding="utf-8")
        _git(tmp, "commit", "-qam", "change")

    def change(self, tmp: str, *paths: str) -> None:
        """Amend the second commit with a new line in each of ``paths``."""
        for path in paths:
            target = Path(tmp) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            text = target.read_text(encoding="utf-8") if target.is_file() else ""
            target.write_text(text + "\n", encoding="utf-8")
        _git(tmp, "add", ".")
        _git(tmp, "commit", "-q", "--amend", "--no-edit")

    def plan(self, tmp: str, *extra: str) -> dict[str, str]:
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.dict("os.environ", {"GITHUB_OUTPUT": ""}),
            mock.patch.object(pc, "ls_remote", return_value="a" * 40),
            live_visibility(),
            # The temporary history has no commit at org-ci.yml's security.yml
            # pin; the provider is an IO boundary, like ls_remote.
            mock.patch.object(pc, "git_provider", return_value=security_provider),
        ):
            self.assertEqual(0, pc.main(["--root", tmp, "plan", *extra]))
        return dict(
            line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line
        )

    def test_watched_paths_cover_org_ci_and_every_action_it_calls(self) -> None:
        actions = pc.core_action_paths(self.org_ci + SCAN_TEXT)
        self.assertIn(str(pc.SCAN), pc.STATIC_PATHS)
        self.assertIn(".github/actions/run-repository-verification/", actions)
        self.assertIn(".github/actions/provision-sdk/", actions)
        self.assertEqual(
            [
                ".github/actions/provision-sdk/action.yml",
                ".github/workflows/org-ci.yml",
                ".l9/sdk-compatibility.yaml",
            ],
            pc.touched(
                [
                    ".github/workflows/org-ci.yml",
                    ".l9/sdk-compatibility.yaml",
                    ".github/actions/provision-sdk/action.yml",
                    ".github/actions/provision-sdkx/action.yml",
                    "docs/supply-chain.md",
                ],
                [*pc.STATIC_PATHS, *actions],
            ),
        )

    def test_a_change_outside_the_canary_paths_does_not_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # The second commit changes README.md only; the canary renders
            # byte-identically, so no canary path is touched.
            self.repo(tmp, self.org_ci, self.org_ci)
            self.assertEqual(
                "README.md", _git(tmp, "diff", "--name-only", "HEAD^1", "HEAD")
            )
            values = self.plan(tmp)
        self.assertEqual("false", values["applies"])

    def plan_merge_group(self, tmp: str, base: str) -> dict[str, str]:
        with mock.patch.dict("os.environ", {pc.BASE_SHA_ENV: base}):
            return self.plan(tmp)

    def test_a_merge_group_is_planned_from_its_base_not_the_head_parent(
        self,
    ) -> None:
        # P0 C.2: the group's last commit touches only README.md, but the
        # group as a whole changes the analyze steps. Planned from HEAD^1 it
        # would not apply; planned from merge_group.base_sha it runs the legs.
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.changed, self.org_ci)
            group_base = _git(tmp, "rev-parse", "HEAD^1")
            (Path(tmp) / "README.md").write_text("z\n", encoding="utf-8")
            _git(tmp, "commit", "-qam", "a later queued change")
            self.assertEqual("false", self.plan(tmp)["applies"])
            values = self.plan_merge_group(tmp, group_base)
        self.assertEqual("true", values["applies"])
        self.assertEqual("true", values["differential"])
        self.assertEqual("true", values["base-current"])

    def test_a_merge_group_outside_the_canary_paths_does_not_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.org_ci, self.org_ci)
            group_base = _git(tmp, "rev-parse", "HEAD^1")
            values = self.plan_merge_group(tmp, group_base)
        self.assertEqual("false", values["applies"])

    def test_the_plan_base_is_the_first_parent_or_a_full_merge_group_sha(
        self,
    ) -> None:
        self.assertEqual("HEAD^1", pc.plan_base({}))
        self.assertEqual("HEAD^1", pc.plan_base({pc.BASE_SHA_ENV: ""}))
        self.assertEqual("a" * 40, pc.plan_base({pc.BASE_SHA_ENV: "a" * 40}))
        for bad in ("HEAD~3", "main", "a" * 39, "a" * 40 + "\n" + "b", "--all"):
            with self.subTest(value=bad), self.assertRaises(pc.CanaryError):
                pc.plan_base({pc.BASE_SHA_ENV: bad})

    def test_the_shipped_canary_runs_in_the_merge_queue(self) -> None:
        workflow = yaml.safe_load((ROOT / pc.CANARY).read_text(encoding="utf-8"))
        triggers = workflow.get(True, workflow.get("on"))
        self.assertIn("merge_group", triggers)
        self.assertIn("pull_request", triggers)
        plan_env = next(
            step["env"]
            for step in workflow["jobs"]["plan"]["steps"]
            if step.get("id") == "plan"
        )
        self.assertEqual(
            "${{ github.event.merge_group.base_sha || '' }}",
            plan_env[pc.BASE_SHA_ENV],
        )

    def test_an_analyze_change_with_a_current_base_runs_both_legs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.changed, self.org_ci)
            values = self.plan(tmp)
        self.assertEqual("true", values["applies"])
        self.assertEqual("true", values["differential"])
        self.assertEqual("true", values["base-current"])
        self.assertEqual(pc.steps_digest(self.org_ci, SCAN_TEXT), values["base-digest"])
        self.assertEqual(
            pc.steps_digest(self.changed, SCAN_TEXT), values["head-digest"]
        )
        legs = json.loads(values["matrix"])["include"]
        canary = [e for e in pc.load_declaration(ROOT) if e["canary"]]
        self.assertEqual(
            [e["repository"] for e in canary], [leg["repository"] for leg in legs]
        )

    def test_the_shipped_declaration_plans_six_canary_legs(self) -> None:
        # A nightly-only entry ("canary": false) is scanned by the nightly
        # sink but is not a leg of the canary that runs on every Core PR.
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.changed, self.org_ci)
            values = self.plan(tmp)
        legs = json.loads(values["matrix"])["include"]
        self.assertEqual(
            [
                "Quantum-L9/Cursor-Governance",
                "Quantum-L9/Cognitive.Engine.Graphs",
                "Quantum-L9/Enrichment.Inference.Engine",
                "Quantum-L9/l9-ci-sdk",
                "Quantum-L9/l9-ci-core",
                "Quantum-L9/.github",
            ],
            [leg["repository"] for leg in legs],
        )

    def test_a_stale_embedded_base_is_reported_not_run(self) -> None:
        stale = self.org_ci + "      # main moved since the render\n"
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.changed, stale)
            values = self.plan(tmp)
        self.assertEqual("true", values["differential"])
        self.assertEqual("false", values["base-current"])
        self.assertEqual(pc.REFUSED, values["applies"])
        self.assertEqual([], json.loads(values["matrix"])["include"])

    def test_a_stale_inlined_job_runs_no_leg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.org_ci, self.org_ci)
            self.change(tmp, str(pc.CANARY))
            values = self.plan(tmp)
            forced = self.plan(tmp, "--force")
        self.assertEqual("false", values["head-current"])
        self.assertEqual(pc.REFUSED, values["applies"])
        self.assertEqual(pc.REFUSED, forced["applies"])

    ACTION = ".github/actions/run-repository-verification/run.py"

    def test_a_change_no_leg_would_run_is_unexercised(self) -> None:
        for paths in (
            (self.ACTION,),
            (str(pc.SDK_COMPATIBILITY),),
            (self.ACTION, str(pc.SDK_COMPATIBILITY), "tools/pr_test_scope.py"),
        ):
            with self.subTest(paths=paths), tempfile.TemporaryDirectory() as tmp:
                self.repo(tmp, self.org_ci, self.org_ci)
                group_base = _git(tmp, "rev-parse", "HEAD^1")
                self.change(tmp, *paths)
                values = self.plan(tmp)
                self.assertEqual(pc.UNEXERCISED, values["applies"])
                self.assertEqual([], json.loads(values["matrix"])["include"])
                self.assertEqual("true", self.plan(tmp, "--force")["applies"])
                group = self.plan_merge_group(tmp, group_base)
                self.assertEqual(pc.UNEXERCISED, group["applies"])

    def test_a_change_a_leg_takes_from_the_pull_request_keeps_the_legs(self) -> None:
        for path in (str(pc.DECLARATION), "tools/promotion_canary.py", *pc.LEG_SOURCES):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                self.repo(tmp, self.org_ci, self.org_ci)
                self.change(tmp, self.ACTION, path)
                values = self.plan(tmp)
                self.assertEqual("true", values["applies"])
                self.assertTrue(json.loads(values["matrix"])["include"])

    def test_an_admitted_sdk_keeps_the_legs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.org_ci, self.org_ci)
            self.change(tmp, str(pc.SDK_COMPATIBILITY))
            with mock.patch.object(pc, "admitted_revision", return_value="d" * 40):
                values = self.plan(tmp)
        self.assertEqual("true", values["applies"])
        self.assertEqual("d" * 40, values["admitted"])

    def test_a_pin_change_is_never_unexercised(self) -> None:
        # The binding engine reads a green canary on a core-self advance as its
        # proof, so an advance must always run its legs.
        pins = re.compile(r"(l9-ci-core/\.github/actions/[a-z-]+@)[0-9a-f]{40}")
        self.assertRegex(self.org_ci, pins)
        moved = pins.sub(r"\g<1>" + "e" * 40, self.org_ci)
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, moved, self.org_ci)
            self.change(tmp, self.ACTION)
            values = self.plan(tmp)
        self.assertEqual("true", values["differential"])
        self.assertEqual("true", values["applies"])

    def test_a_change_outside_the_analyze_steps_is_not_differential(self) -> None:
        header_only = "# header comment\n" + self.org_ci
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, header_only, self.org_ci)
            values = self.plan(tmp)
        self.assertEqual("true", values["applies"])
        self.assertEqual("false", values["differential"])
        self.assertEqual("false", values["base-current"])
        self.assertEqual(values["head-digest"], values["base-digest"])

    def test_the_private_repository_is_resolved_with_the_private_token(self) -> None:
        seen = []

        def fake(repository: str, branch: str, token: str, env: object) -> str:
            seen.append((repository, token))
            return "a" * 40

        env = {"L9_CANARY_TOKEN": "public", "L9_CANARY_PRIVATE_TOKEN": "private"}
        with mock.patch.object(pc, "ls_remote", fake):
            for name, private in (("open-repo", False), ("private-repo", True)):
                pc.resolve(
                    {
                        "repository": f"Quantum-L9/{name}",
                        "branch": "main",
                        "private": private,
                    },
                    env,
                )
        self.assertEqual(
            [
                ("Quantum-L9/open-repo", "public"),
                ("Quantum-L9/private-repo", "private"),
            ],
            seen,
        )

    def test_a_canary_target_not_proven_public_refuses_the_plan_unnamed(self) -> None:
        # Leaving it out quietly would let the verdict pass without judging it.
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            self.repo(tmp, self.changed, self.org_ci)
            with (
                redirect_stdout(out),
                redirect_stderr(out),
                mock.patch.dict("os.environ", {"GITHUB_OUTPUT": ""}),
                mock.patch.object(pc, "ls_remote", return_value="a" * 40),
                mock.patch.object(pc, "git_provider", return_value=security_provider),
                live_visibility(answers={"Quantum-L9/l9-ci-sdk": (404, None)}),
            ):
                self.assertEqual(2, pc.main(["--root", tmp, "plan"]))
        self.assertIn("1 target(s) declared public could not be proven", out.getvalue())
        self.assertNotIn("l9-ci-sdk", out.getvalue().split("Canary paths changed")[1])

    def test_a_canary_target_declared_private_runs_on_a_private_host_only(
        self,
    ) -> None:
        declared = [
            {"repository": "Quantum-L9/open-repo", "branch": "main", "private": False},
            {"repository": "Quantum-L9/closed-one", "branch": "main", "private": True},
        ]
        for host_private, expected in (
            (False, ["Quantum-L9/open-repo"]),
            (True, ["Quantum-L9/open-repo", "Quantum-L9/closed-one"]),
        ):
            out = io.StringIO()
            with (
                self.subTest(host_private=host_private),
                tempfile.TemporaryDirectory() as tmp,
            ):
                self.repo(tmp, self.changed, self.org_ci)
                (Path(tmp) / pc.DECLARATION).write_text(
                    json.dumps({"schema": pc.SCHEMA, "repositories": declared})
                )
                with (
                    redirect_stdout(out),
                    mock.patch.dict("os.environ", {"GITHUB_OUTPUT": ""}),
                    mock.patch.object(pc, "ls_remote", return_value="a" * 40),
                    mock.patch.object(
                        pc, "git_provider", return_value=security_provider
                    ),
                    live_visibility(host_private=host_private),
                ):
                    self.assertEqual(0, pc.main(["--root", tmp, "plan"]))
                values = dict(
                    line.split("=", 1)
                    for line in out.getvalue().splitlines()
                    if "=" in line
                )
                self.assertEqual(
                    expected,
                    [
                        leg["repository"]
                        for leg in json.loads(values["matrix"])["include"]
                    ],
                )
                self.assertEqual(host_private, "closed-one" in out.getvalue())

    def test_an_unreadable_change_set_is_invalid_not_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(tmp, "init", "-q")
            for path in (pc.ORG_CI, pc.DECLARATION):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / pc.DECLARATION).write_text(
                (ROOT / pc.DECLARATION).read_text("utf-8"), encoding="utf-8"
            )
            (root / pc.ORG_CI).write_text(self.org_ci, encoding="utf-8")
            (root / pc.SCAN).write_text(SCAN_TEXT, encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, pc.main(["--root", tmp, "plan"]))


class LegSourcesTests(unittest.TestCase):
    """LEG_SOURCES names every Core file a leg reads from the pull request."""

    def leg_reads(self) -> set[str]:
        text = pc.expand((ROOT / pc.CANARY).read_text(encoding="utf-8"))
        legs = text[: text.index("\n  verdict:")]
        reads = set(re.findall(r"\$\{core\}\"?/([\w./-]+)", legs))
        self.assertTrue(reads, "the legs no longer read Core through ${core}")
        for names in re.findall(r"for file in ([^;\n]+);", legs):
            reads |= {n for n in names.split() if n.startswith(("tools/", ".l9/"))}
        # The scope policy is read by revision, not from the checkout.
        reads |= set(re.findall(r":(\.l9/[\w.-]+\.json)", legs))
        return reads

    def test_every_core_file_a_leg_reads_is_listed(self) -> None:
        watched = set(pc.STATIC_PATHS)
        self.assertEqual(set(), self.leg_reads() - set(pc.LEG_SOURCES) - watched)

    def test_what_those_tools_load_is_listed(self) -> None:
        loads = re.compile(r"with_name\(\"(\w+\.py)\"\)|/ \"tools\" / \"(\w+\.py)\"")
        for source in pc.LEG_SOURCES:
            if not source.startswith("tools/"):
                continue
            text = (ROOT / source).read_text(encoding="utf-8")
            for match in loads.finditer(text):
                with self.subTest(source=source, loads=match.group(0)):
                    name = match.group(1) or match.group(2)
                    self.assertIn(f"tools/{name}", pc.LEG_SOURCES)

    def test_the_core_policies_those_tools_read_are_listed(self) -> None:
        # These are files of the judged repository, not of Core: its contract, and
        # a generated site's manifest and qualification receipt.
        judged = {
            ".l9/repo-workflow.json",
            ".l9/generated-manifest.json",
            ".l9/site-qualification.json",
        }
        for source in pc.LEG_SOURCES:
            if not source.startswith("tools/"):
                continue
            text = (ROOT / source).read_text(encoding="utf-8")
            named = set(re.findall(r"\"(\.l9/[\w.-]+\.json)\"", text))
            with self.subTest(source=source):
                self.assertEqual(set(), named - judged - set(pc.LEG_SOURCES))

    def test_every_listed_file_exists(self) -> None:
        for source in pc.LEG_SOURCES:
            self.assertTrue((ROOT / source).is_file(), source)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64


class VerdictTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.records = Path(self._tmp.name)
        self.legs = [
            {"repository": "Quantum-L9/x", "revision": "1" * 40, "slug": "x"},
            {"repository": "Quantum-L9/y", "revision": "2" * 40, "slug": "y"},
        ]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def record(
        self,
        side: str,
        leg: dict[str, str],
        status: str,
        blocking: tuple[str, ...] = (),
        digest: str | None = None,
    ) -> None:
        if digest is None:
            digest = DIGEST_B if side == "head" else DIGEST_A
        (self.records / f"{side}-{leg['slug']}.json").write_text(
            json.dumps(
                {
                    "side": side,
                    "digest": digest,
                    "revision": leg["revision"],
                    "status": status,
                    "blocking_finding_ids": list(blocking),
                }
            ),
            encoding="utf-8",
        )

    def env(self, differential: bool = True, **extra: str) -> dict[str, str]:
        return {
            "L9_CANARY_PLAN_RESULT": "success",
            "L9_CANARY_APPLIES": "true",
            "L9_CANARY_DIFFERENTIAL": "true" if differential else "false",
            "L9_CANARY_BASE_CURRENT": "true" if differential else "false",
            "L9_CANARY_HEAD_CURRENT": "true",
            "L9_CANARY_HEAD_DIGEST": DIGEST_B if differential else DIGEST_A,
            "L9_CANARY_BASE_DIGEST": DIGEST_A,
            "L9_CANARY_MATRIX": json.dumps({"include": self.legs}),
            "L9_CANARY_RECORDS": str(self.records),
            # A leg job is red exactly when its org-ci run is red; the verdict
            # judges either from the records.
            "L9_CANARY_HEAD_RESULT": "failure",
            "L9_CANARY_BASE_RESULT": "success",
            "L9_CANARY_ADMITTED_RESULT": "success",
            **extra,
        }

    def both(self, base: str, head: str, **kwargs: tuple[str, ...]) -> None:
        for leg in self.legs:
            self.record("base", leg, base, kwargs.get("base_blocking", ()))
            self.record("head", leg, head, kwargs.get("head_blocking", ()))

    def test_a_text_edit_run_judges_nothing_under_another_name(self) -> None:
        passed, report = pc.judge(
            {"L9_CANARY_TEXT_EDIT": "true", "L9_CANARY_PLAN_RESULT": "skipped"}
        )
        self.assertTrue(passed)
        self.assertIn("no verdict", report[0])
        for value in ("false", "", "Object"):
            with self.subTest(value=value):
                self.assertFalse(
                    pc.judge(
                        {
                            "L9_CANARY_TEXT_EDIT": value,
                            "L9_CANARY_PLAN_RESULT": "skipped",
                        }
                    )[0]
                )

    def test_not_applicable_passes_and_a_bad_plan_fails(self) -> None:
        self.assertTrue(pc.judge({"L9_CANARY_PLAN_RESULT": "success"})[0])
        self.assertFalse(pc.judge({"L9_CANARY_PLAN_RESULT": "failure"})[0])
        self.assertFalse(pc.judge(self.env(L9_CANARY_MATRIX="{bad"))[0])
        self.assertFalse(pc.judge(self.env(L9_CANARY_HEAD_DIGEST="nope"))[0])
        contradicting = self.env(L9_CANARY_HEAD_DIGEST=DIGEST_A)
        self.assertFalse(pc.judge(contradicting)[0])

    def test_an_unexercised_change_passes_and_claims_nothing(self) -> None:
        passed, report = pc.judge(
            {
                "L9_CANARY_PLAN_RESULT": "success",
                "L9_CANARY_APPLIES": pc.UNEXERCISED,
                "L9_CANARY_HEAD_RESULT": "skipped",
            }
        )
        self.assertTrue(passed)
        self.assertIn("Not exercised", report[0])
        self.assertIn("no evidence", report[0])
        self.assertNotIn("kept green", "".join(report))

    def test_a_refused_plan_fails_with_the_fix(self) -> None:
        for stale in ("L9_CANARY_HEAD_CURRENT", "L9_CANARY_BASE_CURRENT"):
            with self.subTest(stale=stale):
                env = self.env(
                    **{
                        "L9_CANARY_APPLIES": pc.REFUSED,
                        "L9_CANARY_MATRIX": '{"include": []}',
                        "L9_CANARY_HEAD_RESULT": "skipped",
                        stale: "false",
                    }
                )
                passed, report = pc.judge(env)
                self.assertFalse(passed)
                self.assertIn("promotion_canary.py render", report[0])
        # A refusal nothing explains, and a value this tool does not know, fail.
        for value in (pc.REFUSED, "maybe"):
            with self.subTest(value=value):
                self.assertFalse(pc.judge(self.env(L9_CANARY_APPLIES=value))[0])

    def test_kept_green_and_kept_red_pass_and_print_the_table(self) -> None:
        self.both("pass", "pass")
        passed, report = pc.judge(self.env())
        self.assertTrue(passed)
        self.assertIn(
            "| Repository | Head | Base pins | Pull request pins | Verdict |", report
        )
        self.both("findings", "findings", base_blocking=("f1",), head_blocking=("f1",))
        passed, report = pc.judge(self.env())
        self.assertTrue(passed)
        self.assertTrue(any("kept: already red" in line for line in report))

    def test_an_improvement_passes(self) -> None:
        self.both("findings", "pass", base_blocking=("f1",))
        passed, report = pc.judge(self.env())
        self.assertTrue(passed)
        self.assertTrue(any("improved" in line for line in report))

    def test_a_regression_fails(self) -> None:
        self.both("pass", "findings", head_blocking=("f1",))
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("regression: pass -> findings" in line for line in report))

    def test_a_new_blocking_finding_fails_even_when_both_are_red(self) -> None:
        self.both(
            "findings", "findings", base_blocking=("f1",), head_blocking=("f1", "f2")
        )
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("1 new blocking finding(s): f2" in line for line in report))

    def test_a_new_verification_failure_fails(self) -> None:
        self.both("findings", "verification", base_blocking=("f1",))
        self.assertFalse(pc.judge(self.env())[0])

    def test_an_enforcement_failure_is_a_real_failure(self) -> None:
        self.both("pass", "enforcement")
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("regression: pass -> enforcement" in r for r in report))
        self.both("findings", "enforcement", base_blocking=("f1",))
        self.assertFalse(pc.judge(self.env())[0])
        self.both("enforcement", "enforcement")
        self.assertTrue(pc.judge(self.env())[0])

    def test_no_verdict_at_the_pull_request_pins_always_fails(self) -> None:
        for status in ("incomplete", "cancelled", "error"):
            with self.subTest(status=status):
                self.both("findings", status)
                passed, report = pc.judge(self.env())
                self.assertFalse(passed)
                self.assertTrue(
                    any(f"{status} at the pull request's pins" in r for r in report)
                )
                self.both(status, status)
                self.assertFalse(pc.judge(self.env(differential=False))[0])

    def test_a_stale_inlined_job_fails_with_the_fix(self) -> None:
        self.both("pass", "pass")
        passed, report = pc.judge(self.env(L9_CANARY_HEAD_CURRENT="false"))
        self.assertFalse(passed)
        self.assertIn("inlined org-ci jobs", report[0])

    def test_a_stale_embedded_base_fails_with_the_fix(self) -> None:
        self.both("pass", "pass")
        passed, report = pc.judge(self.env(L9_CANARY_BASE_CURRENT="false"))
        self.assertFalse(passed)
        self.assertIn("promotion_canary.py render", report[0])

    def test_no_baseline_fails_closed(self) -> None:
        for leg in self.legs:
            self.record("head", leg, "pass")
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("no base-pins leg record" in line for line in report))
        for leg in self.legs:
            self.record("base", leg, "pass", digest=DIGEST_B)
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("did not run the base's steps" in r for r in report))
        for leg in self.legs:
            self.record("base", leg, "incomplete")
        self.assertFalse(pc.judge(self.env())[0])

    def test_unchanged_steps_reuse_the_pull_request_result_as_the_base(self) -> None:
        for leg in self.legs:
            self.record("head", leg, "findings", ("f1",), digest=DIGEST_A)
        passed, report = pc.judge(self.env(differential=False))
        self.assertTrue(passed)
        self.assertTrue(any("unchanged" in line for line in report))

    def test_a_missing_or_foreign_record_fails(self) -> None:
        self.both("pass", "pass")
        (self.records / "head-y.json").unlink()
        self.assertFalse(pc.judge(self.env())[0])
        self.record("head", self.legs[1], "pass")
        self.record("head", {**self.legs[1], "revision": "f" * 40}, "pass")
        self.assertFalse(pc.judge(self.env())[0])
        self.record("head", self.legs[1], "pass", digest=DIGEST_A)
        passed, report = pc.judge(self.env())
        self.assertFalse(passed)
        self.assertTrue(any("other steps than the plan" in line for line in report))

    def test_a_red_org_ci_run_is_a_red_leg_and_the_verdict_blocks(self) -> None:
        """No continue-on-error: a red org-ci run fails its leg job; the record
        says why and the verdict, the only gate, blocks the regression."""
        canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        self.assertNotIn("continue-on-error", canary)
        self.both("pass", "findings", head_blocking=("f1",))
        passed, report = pc.judge(self.env(L9_CANARY_HEAD_RESULT="failure"))
        self.assertFalse(passed)
        self.assertTrue(any("regression: pass -> findings" in r for r in report))

    def test_a_leg_without_a_record_blocks(self) -> None:
        canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        for side in ("head", "admitted", "base"):
            upload = next(
                s
                for s in yaml.safe_load(canary)["jobs"][side]["steps"]
                if s.get("name") == "Upload the canary leg record"
            )
            self.assertEqual(ALWAYS, upload["if"])
            self.assertEqual("error", upload["with"]["if-no-files-found"])
        self.both("pass", "pass")
        (self.records / "head-x.json").unlink()
        passed, report = pc.judge(self.env(L9_CANARY_HEAD_RESULT="failure"))
        self.assertFalse(passed)
        self.assertTrue(any("no pull-request leg record" in r for r in report))

    def test_a_cancelled_or_unrun_leg_is_incomplete_and_blocks(self) -> None:
        self.both("pass", "pass")
        for side in ("HEAD", "BASE"):
            for result in ("cancelled", "skipped", ""):
                with self.subTest(side=side, result=result):
                    passed, report = pc.judge(
                        self.env(**{f"L9_CANARY_{side}_RESULT": result})
                    )
                    self.assertFalse(passed)
                    self.assertIn("incomplete", report[0])
        # A base leg that is not planned is not required.
        for leg in self.legs:
            self.record("head", leg, "pass", digest=DIGEST_A)
        self.assertTrue(
            pc.judge(self.env(differential=False, L9_CANARY_BASE_RESULT="skipped"))[0]
        )

    def test_the_leg_record_classifies_the_failure(self) -> None:
        canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        record = canary[canary.index("name: Record the canary leg") :]
        for status in (
            "pass",
            "enforcement",
            "cancelled",
            "incomplete",
            "verification",
            "findings",
            "error",
        ):
            self.assertIn(f'status = "{status}"', record)
        self.assertIn("blocking_finding_ids", record)
        self.assertIn(
            f"DIGEST: {pc.steps_digest((ROOT / pc.ORG_CI).read_text('utf-8'), SCAN_TEXT)}",
            record,
        )

    def test_the_verdict_command_exit_codes(self) -> None:
        self.both("pass", "findings", head_blocking=("f1",))
        with (
            redirect_stdout(io.StringIO()),
            mock.patch.dict("os.environ", {**self.env(), "GITHUB_STEP_SUMMARY": ""}),
        ):
            self.assertEqual(1, pc.main(["verdict"]))
            self.both("pass", "pass")
            self.assertEqual(0, pc.main(["verdict"]))


ADMITTED = "f" * 40


def with_default(compatibility: str, revision: str) -> str:
    """The compatibility manifest with another default revision."""
    current = pc.DEFAULT_REVISION.findall(compatibility)[0]
    head, tail = compatibility.split("\ndefault:\n", 1)
    return head + "\ndefault:\n" + tail.replace(current, revision, 1)


class SupersededVerdictTests(unittest.TestCase):
    """CICV-M128: a run whose legs a newer push cancelled is superseded, not failed.

    Regression: run 49564072808 (job 152616800366) judged pull request #613 at
    ba6470f9 "FAIL incomplete: the head legs concluded cancelled" after 8f6211d4
    was pushed and the concurrency group cancelled its legs. A leg cancelled on
    the current head (timeout, by hand) is still incomplete and still fails.
    """

    RUN = "a" * 40
    NEWER = "b" * 40

    def env(self, **extra: str) -> dict[str, str]:
        legs = [{"repository": "Quantum-L9/x", "revision": "1" * 40, "slug": "x"}]
        return {
            "L9_CANARY_PLAN_RESULT": "success",
            "L9_CANARY_APPLIES": "true",
            "L9_CANARY_DIFFERENTIAL": "true",
            "L9_CANARY_BASE_CURRENT": "true",
            "L9_CANARY_HEAD_CURRENT": "true",
            "L9_CANARY_HEAD_DIGEST": DIGEST_B,
            "L9_CANARY_BASE_DIGEST": DIGEST_A,
            "L9_CANARY_MATRIX": json.dumps({"include": legs}),
            "L9_CANARY_RECORDS": "/nowhere",
            "L9_CANARY_HEAD_RESULT": "cancelled",
            "L9_CANARY_BASE_RESULT": "cancelled",
            "L9_CANARY_EVENT": "pull_request",
            "L9_CANARY_REPOSITORY": "Quantum-L9/l9-ci-core",
            "L9_CANARY_PULL": "613",
            "L9_CANARY_RUN_HEAD_SHA": self.RUN,
            **extra,
        }

    def test_legs_cancelled_by_a_newer_push_are_superseded(self) -> None:
        passed, report = pc.judge(self.env(L9_CANARY_CURRENT_HEAD_SHA=self.NEWER))
        self.assertTrue(passed)
        self.assertEqual(1, len(report))
        self.assertTrue(
            report[0].startswith("CANCELLED superseded: the head, base legs")
        )
        self.assertIn(f"moved from {self.RUN} to {self.NEWER}", report[0])
        self.assertNotIn("FAIL", report[0])

    def test_legs_cancelled_on_the_current_head_still_fail(self) -> None:
        passed, report = pc.judge(self.env(L9_CANARY_CURRENT_HEAD_SHA=self.RUN))
        self.assertFalse(passed)
        self.assertEqual(
            ["FAIL incomplete: the head legs concluded cancelled, not a judged run"],
            report,
        )

    def test_anything_but_a_cancelled_pull_request_run_is_never_superseded(
        self,
    ) -> None:
        cases = {
            "skipped leg": {"L9_CANARY_BASE_RESULT": "skipped"},
            "missing leg": {"L9_CANARY_HEAD_RESULT": ""},
            "merge group": {"L9_CANARY_EVENT": "merge_group"},
            "dispatch": {"L9_CANARY_EVENT": "workflow_dispatch"},
            "no run head": {"L9_CANARY_RUN_HEAD_SHA": ""},
            "short head": {"L9_CANARY_CURRENT_HEAD_SHA": "b" * 7},
        }
        for name, extra in cases.items():
            with self.subTest(name):
                env = self.env(**{"L9_CANARY_CURRENT_HEAD_SHA": self.NEWER, **extra})
                passed, report = pc.judge(env)
                self.assertFalse(passed)
                self.assertTrue(report[0].startswith("FAIL incomplete"), report)

    def test_an_unreadable_current_head_fails_and_says_why(self) -> None:
        error = pc.CanaryError("cannot resolve Quantum-L9/l9-ci-core#613: refused")
        with mock.patch.object(pc, "pull_head", side_effect=error):
            env = pc.current_head_env(self.env())
        passed, report = pc.judge(env)
        self.assertFalse(passed)
        self.assertIn("current head is unknown: cannot resolve", report[0])

    def test_the_head_is_read_only_for_a_superseded_candidate(self) -> None:
        with mock.patch.object(pc, "pull_head", return_value=self.NEWER) as read:
            judged = pc.current_head_env(self.env())
            self.assertEqual(self.NEWER, judged["L9_CANARY_CURRENT_HEAD_SHA"])
            read.assert_called_once()
            read.reset_mock()
            done = self.env(
                L9_CANARY_HEAD_RESULT="success", L9_CANARY_BASE_RESULT="failure"
            )
            self.assertEqual(done, pc.current_head_env(done))
            read.assert_not_called()

    def test_the_pull_request_head_is_read_over_git(self) -> None:
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(
                argv, 0, f"{self.NEWER}\trefs/pull/613/head\n", ""
            )

        with mock.patch.object(pc.subprocess, "run", fake):
            head = pc.pull_head("Quantum-L9/l9-ci-core", "613", "tok", {})
        self.assertEqual(self.NEWER, head)
        self.assertEqual(
            [
                "git",
                "ls-remote",
                "--exit-code",
                "https://github.com/Quantum-L9/l9-ci-core.git",
                "refs/pull/613/head",
            ],
            calls[0],
        )
        with self.assertRaises(pc.CanaryError):
            pc.pull_head("Quantum-L9/l9-ci-core", "613; rm", "tok", {})

    def test_the_verdict_job_hands_the_judge_its_evidence(self) -> None:
        canary = yaml.safe_load((ROOT / pc.CANARY).read_text(encoding="utf-8"))
        step = next(
            s
            for s in canary["jobs"]["verdict"]["steps"]
            if s.get("name") == "Judge the canary"
        )
        self.assertEqual("${{ github.event_name }}", step["env"]["L9_CANARY_EVENT"])
        self.assertEqual(
            "${{ github.event.pull_request.head.sha }}",
            step["env"]["L9_CANARY_RUN_HEAD_SHA"],
        )
        self.assertEqual(
            "${{ github.event.pull_request.number }}", step["env"]["L9_CANARY_PULL"]
        )
        self.assertEqual({"contents": "read"}, canary["jobs"]["verdict"]["permissions"])


class AdmittedLegTests(unittest.TestCase):
    """Row 25: an admission-only pull request runs the revision it admits."""

    def setUp(self) -> None:
        self.org_ci = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
        # The SDK is provisioned only by the scan (docs/semgrep-runs-nightly.md).
        self.scan = SCAN_TEXT
        self.canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        self.jobs = yaml.safe_load(self.canary)["jobs"]

    def fallback(self) -> str:
        return pc.SDK_FALLBACK.findall(self.scan)[0]

    def test_nothing_is_admitted_while_the_scan_runs_the_default(self) -> None:
        running = with_default(COMPATIBILITY, self.fallback())
        self.assertEqual("", pc.admitted_revision(self.scan, running))
        self.assertEqual([], pc.SDK_FALLBACK.findall(self.org_ci))

    def test_a_new_default_is_the_admitted_revision(self) -> None:
        changed = with_default(COMPATIBILITY, ADMITTED)
        self.assertEqual(ADMITTED, pc.admitted_revision(self.scan, changed))

    def test_an_unreadable_admission_is_refused(self) -> None:
        with self.assertRaisesRegex(pc.CanaryError, "one default revision"):
            pc.admitted_revision(self.scan, "schema: x\n")
        no_fallback = pc.SDK_FALLBACK.sub("''", self.scan)
        with self.assertRaisesRegex(pc.CanaryError, "one sdk-revision fallback"):
            pc.admitted_revision(no_fallback, COMPATIBILITY)

    def test_the_admitted_leg_is_the_scan_leg_but_for_provision_sdk(self) -> None:
        head = self.jobs["scan"]["steps"]
        admitted = self.jobs["admitted"]["steps"]
        index = next(i for i, s in enumerate(head) if s.get("id") == "sdk")

        def same(steps: list[dict[str, object]]) -> str:
            # Each leg names its own artifact set; nothing else may differ.
            return (
                yaml.safe_dump(steps)
                .replace("canary-admitted-", "canary-scan-")
                .replace("canary-job-admitted-", "canary-job-scan-")
            )

        self.assertEqual(same(head[:index]), same(admitted[:index]))
        # The provision-sdk step becomes download + its own composite steps.
        replacement = len(pc._composite_steps(ADMISSION)) + 1
        # The last two steps record and upload the leg under its own side.
        self.assertEqual(
            same(head[index + 1 : -2]), same(admitted[index + replacement : -2])
        )
        self.assertEqual("admitted", admitted[-2]["env"]["SIDE"])
        download, *inner = admitted[index : index + replacement]
        self.assertEqual(pc.ADMISSION_ARTIFACT, download["with"]["name"])
        self.assertEqual(pc.ADMITTED_CORE, download["with"]["path"])
        provision = inner[-1]
        self.assertEqual("sdk", provision["id"])
        self.assertEqual(head[index]["if"], provision["if"])
        self.assertEqual(
            "${{ needs.plan.outputs.admitted }}", provision["env"]["INPUT_SDK_REVISION"]
        )
        self.assertEqual(
            "${{ secrets.L9_GITHUB_READ_TOKEN }}",
            provision["env"]["INPUT_GITHUB_READ_TOKEN"],
        )
        self.assertIn(
            f"{pc.ADMITTED_CORE}/.github/actions/provision-sdk/provision.py",
            provision["run"],
        )
        text = yaml.safe_dump(admitted)
        self.assertNotIn("/.github/actions/provision-sdk@", text)
        self.assertIn("canary-admitted-${{ matrix.slug }}", text)
        self.assertNotIn("inputs.", yaml.safe_dump([download, *inner]))

    def test_the_plan_uploads_the_pull_requests_provisioner(self) -> None:
        plan = self.jobs["plan"]
        self.assertEqual(
            "${{ steps.plan.outputs.admitted }}", plan["outputs"]["admitted"]
        )
        upload = next(
            s for s in plan["steps"] if "upload-artifact" in s.get("uses", "")
        )
        self.assertEqual("steps.plan.outputs.admitted != ''", upload["if"])
        self.assertEqual(pc.ADMISSION_ARTIFACT, upload["with"]["name"])
        self.assertIs(True, upload["with"]["include-hidden-files"])
        self.assertEqual(
            [".github/actions/provision-sdk/", ".l9/sdk-compatibility.yaml"],
            upload["with"]["path"].split(),
        )
        # Not a leg record: the verdict's download pattern never matches it.
        self.assertFalse(pc.ADMISSION_ARTIFACT.startswith("promotion-canary-"))

    def test_an_unmappable_provisioner_is_refused(self) -> None:
        analyze = pc.analyze_steps(self.scan)
        renamed = ADMISSION.replace(
            "steps.provision.outputs.contract", "steps.other.outputs.contract"
        )
        with self.assertRaisesRegex(pc.CanaryError, "one-to-one"):
            pc.admit(analyze, renamed)
        extra = ADMISSION.replace("${{ inputs.sdk-source }}", "${{ inputs.missing }}")
        with self.assertRaisesRegex(pc.CanaryError, "cannot map"):
            pc.admit(analyze, extra)
        no_sdk = analyze.replace("      - id: sdk\n", "      - id: other\n")
        with self.assertRaisesRegex(pc.CanaryError, "exactly one `id: sdk`"):
            pc.admit(no_sdk, ADMISSION)

    def test_the_plan_names_the_admitted_revision(self) -> None:
        for compatibility, expected in (
            (with_default(COMPATIBILITY, self.fallback()), ""),
            (with_default(COMPATIBILITY, ADMITTED), ADMITTED),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                planner = PlanTests()
                planner.org_ci = self.org_ci
                planner.repo(tmp, self.org_ci + "      # changed\n", self.org_ci)
                (Path(tmp) / pc.SDK_COMPATIBILITY).write_text(
                    compatibility, encoding="utf-8"
                )
                values = planner.plan(tmp)
                self.assertEqual("true", values["applies"])
                self.assertEqual(expected, values["admitted"])


class ScanVerdictTests(VerdictTests):
    """The nightly-scan legs (central-semgrep.yml, docs/semgrep-runs-nightly.md) are judged too."""

    def scan(self, base: str, head: str, head_blocking: tuple[str, ...] = ()) -> None:
        for leg in self.legs:
            self.record("scanbase", leg, base, digest=DIGEST_A)
            self.record("scan", leg, head, head_blocking, digest=DIGEST_B)

    def scan_env(self, **extra: str) -> dict[str, str]:
        values = {
            "L9_CANARY_SCAN": "true",
            "L9_CANARY_SCAN_RESULT": "success",
            "L9_CANARY_SCANBASE_RESULT": "success",
            **extra,
        }
        return self.env(**values)

    def test_both_families_pass_and_both_tables_print(self) -> None:
        self.both("pass", "pass")
        self.scan("pass", "pass")
        passed, report = pc.judge(self.scan_env())
        self.assertTrue(passed, report)
        self.assertIn("Required check (org-ci.yml):", report)
        self.assertIn("Nightly Semgrep scan (central-semgrep.yml):", report)

    def test_a_scan_regression_fails_although_the_required_check_passes(self) -> None:
        self.both("pass", "pass")
        self.scan("pass", "findings", head_blocking=("f1",))
        passed, report = pc.judge(self.scan_env())
        self.assertFalse(passed)
        self.assertTrue(any("regression: pass -> findings" in r for r in report))

    def test_a_scan_that_cannot_conclude_fails(self) -> None:
        self.both("pass", "pass")
        self.scan("pass", "incomplete")
        self.assertFalse(pc.judge(self.scan_env())[0])

    def test_missing_or_cancelled_scan_legs_block(self) -> None:
        self.both("pass", "pass")
        self.assertFalse(pc.judge(self.scan_env())[0], "no scan record")
        self.scan("pass", "pass")
        for job in ("SCAN", "SCANBASE"):
            with self.subTest(job=job):
                env = self.scan_env(**{f"L9_CANARY_{job}_RESULT": "cancelled"})
                passed, report = pc.judge(env)
                self.assertFalse(passed)
                self.assertIn("incomplete", report[0])

    def test_the_admitted_leg_is_judged_against_the_scan(self) -> None:
        self.both("findings", "findings", base_blocking=("f1",), head_blocking=("f1",))
        self.scan("pass", "pass")
        for leg in self.legs:
            self.record("admitted", leg, "findings", ("f9",), digest=DIGEST_B)
        passed, report = pc.judge(self.scan_env(L9_CANARY_ADMITTED=ADMITTED))
        self.assertFalse(passed)
        self.assertTrue(any("| pass | findings | FAIL" in r for r in report))


class ScanLegTests(unittest.TestCase):
    """The scan legs run the nightly sink's event; the record reads the
    aggregate before the job status, since a nightly scan is advisory."""

    def setUp(self) -> None:
        self.canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        self.jobs = yaml.safe_load(self.canary)["jobs"]

    def runtime_event(self, job: str) -> str:
        step = next(s for s in self.jobs[job]["steps"] if s.get("id") == "runtime")
        return str(step["env"]["INPUT_EVENT"])

    def test_scan_legs_run_as_the_nightly_sink_runs(self) -> None:
        for job in ("scan", "scanbase", "admitted"):
            with self.subTest(job=job):
                self.assertEqual("nightly", self.runtime_event(job))
        for job in ("head", "base"):
            with self.subTest(job=job):
                self.assertNotEqual("nightly", self.runtime_event(job))

    def classify(
        self,
        job_status: str,
        aggregate: str,
        verify: str = "",
        independent: str = "",
        job: str = "scan",
    ) -> str:
        record = next(
            s
            for s in self.jobs[job]["steps"]
            if s.get("name") == "Record the canary leg"
        )
        script = str(record["run"])
        body = script[script.index("<<'PY'\n") + 7 : script.rindex("PY")]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "promotion-canary").mkdir()
            env = {
                "PATH": os.environ["PATH"],
                "RUNNER_TEMP": tmp,
                "SIDE": "scan",
                "DIGEST": "d" * 64,
                "JOB_STATUS": job_status,
                "AGGREGATE_STATUS": aggregate,
                "REPOSITORY_VERIFY": verify,
                "INDEPENDENT": independent,
                "MATRIX_ID": "canary-scan-x",
                "SLUG": "x",
                "REPOSITORY": "Quantum-L9/x",
                "REVISION": "1" * 40,
            }
            subprocess.run(
                [sys.executable, "-I", "-c", textwrap.dedent(body)],
                cwd=tmp,
                env=env,
                check=True,
                capture_output=True,
            )
            data = json.loads(Path(tmp, "promotion-canary", "scan-x.json").read_text())
            return str(data["status"])

    def test_an_advisory_scan_is_classified_by_its_aggregate(self) -> None:
        for job_status, aggregate, expected in (
            ("success", "pass", "pass"),
            ("success", "fail", "findings"),
            ("success", "incomplete", "incomplete"),
            ("failure", "incomplete", "incomplete"),
            ("failure", "fail", "findings"),
            ("cancelled", "incomplete", "cancelled"),
            ("failure", "", "error"),
        ):
            with self.subTest(job=job_status, aggregate=aggregate):
                self.assertEqual(expected, self.classify(job_status, aggregate))


class UndeclaredDefaultTests(unittest.TestCase):
    def test_an_undeclared_input_is_written_as_its_default(self) -> None:
        text = (
            "          A: ${{ inputs.event || '' }}\n"
            "          B: ${{ inputs.semgrep-version || '1.186.0' }}\n"
            "          C: ${{ inputs.artifact-retention-days || 14 }}\n"
            "          D: ${{ inputs.repository || '' }}\n"
            "          E: ${{ inputs.name || 'it''s' }}\n"
        )
        self.assertEqual(
            '          A: ""\n'
            '          B: "1.186.0"\n'
            '          C: "14"\n'
            "          D: ${{ inputs.repository || '' }}\n"
            '          E: "it\'s"\n',
            pc.undeclared_defaults(text, frozenset({"repository"})),
        )

    def test_the_committed_workflows_read_no_undeclared_input(self) -> None:
        for path in (pc.CANARY, ".github/workflows/nightly-sink.yml"):
            with self.subTest(workflow=path):
                text = (ROOT / path).read_text(encoding="utf-8")
                on = yaml.safe_load(text)[True]
                # An input of the call alone is unset, so its default, in Core's run.
                declared = {
                    name
                    for trigger in ("workflow_dispatch", "workflow_call")
                    for name in (on.get(trigger) or {}).get("inputs") or {}
                }
                read = set(re.findall(r"\$\{\{[^}]*\binputs\.([a-z0-9-]+)", text))
                self.assertEqual(set(), read - declared)

    def test_the_leg_record_reads_only_steps_its_leg_has(self) -> None:
        jobs = yaml.safe_load(self.canary())["jobs"]
        for side in ("head", "base", "scan", "scanbase", "admitted"):
            with self.subTest(side=side):
                steps = jobs[side]["steps"]
                ids = {s.get("id") for s in steps}
                [record] = [
                    s for s in steps if s.get("name") == "Record the canary leg"
                ]
                for step, key in (
                    ("aggregate", "AGGREGATE_STATUS"),
                    ("repository_verify", "REPOSITORY_VERIFY"),
                ):
                    expected = (
                        f"${{{{ steps.{step}.outputs.status }}}}" if step in ids else ""
                    )
                    self.assertEqual(expected, record["env"][key])

    @staticmethod
    def canary() -> str:
        return (ROOT / pc.CANARY).read_text(encoding="utf-8")


class ResolveTransportTests(unittest.TestCase):
    """``resolve`` reads a branch head over git, never the REST API.

    Regression for CI-FR01 CANARY-403 (docs/campaigns/ci-fr01/CANARY-403.md):
    the plan read ``GET /repos/Quantum-L9/l9-ci-sdk/commits/main`` with
    ``L9_GITHUB_READ_TOKEN``, a shared fine-grained personal token, and got
    HTTP 403 whenever that user's REST rate limit was spent. ``git
    ls-remote`` reads the same ref with the same token and permission
    without drawing on the REST budget.
    """

    SDK = {"repository": "Quantum-L9/l9-ci-sdk", "branch": "main", "private": True}
    CORE = {"repository": "Quantum-L9/l9-ci-core", "branch": "main", "private": False}
    ENV = {"L9_CANARY_TOKEN": "public-tok", "L9_CANARY_PRIVATE_TOKEN": "private-tok"}

    @staticmethod
    def _basic(token: str) -> str:
        import base64

        return base64.b64encode(f"x-access-token:{token}".encode()).decode()

    def _run(self, entry: dict, stdout: str, returncode: int = 0, stderr: str = ""):
        calls = []

        def fake(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

        with mock.patch.object(pc.subprocess, "run", fake):
            leg = pc.resolve(entry, dict(self.ENV))
        return leg, calls

    def test_the_module_makes_no_rest_call(self) -> None:
        source = (ROOT / "tools" / "promotion_canary.py").read_text(encoding="utf-8")
        self.assertNotIn("api.github.com", source)
        self.assertNotIn("urllib", source)

    def test_the_private_repository_is_read_over_git_with_the_private_token(
        self,
    ) -> None:
        sha = "b" * 40
        leg, calls = self._run(self.SDK, f"{sha}\trefs/heads/main\n")
        self.assertEqual(sha, leg["revision"])
        ((argv, kwargs),) = calls
        self.assertEqual(
            [
                "git",
                "ls-remote",
                "--exit-code",
                "https://github.com/Quantum-L9/l9-ci-sdk.git",
                "refs/heads/main",
            ],
            argv,
        )
        env = kwargs["env"]
        # The token reaches git only as a header, never in argv or a URL.
        self.assertNotIn("private-tok", " ".join(argv))
        self.assertNotIn("L9_CANARY_PRIVATE_TOKEN", env)
        self.assertNotIn("L9_CANARY_TOKEN", env)
        index = int(env["GIT_CONFIG_COUNT"]) - 1
        self.assertEqual(
            "http.https://github.com/.extraheader", env[f"GIT_CONFIG_KEY_{index}"]
        )
        self.assertEqual(
            f"AUTHORIZATION: basic {self._basic('private-tok')}",
            env[f"GIT_CONFIG_VALUE_{index}"],
        )
        self.assertEqual("0", env["GIT_TERMINAL_PROMPT"])

    def test_a_public_repository_is_read_with_the_job_token(self) -> None:
        _, calls = self._run(self.CORE, f"{'c' * 40}\trefs/heads/main\n")
        ((argv, kwargs),) = calls
        env = kwargs["env"]
        index = int(env["GIT_CONFIG_COUNT"]) - 1
        self.assertEqual(
            f"AUTHORIZATION: basic {self._basic('public-tok')}",
            env[f"GIT_CONFIG_VALUE_{index}"],
        )

    def test_a_refusal_is_reported_with_the_token_redacted(self) -> None:
        stderr = (
            "remote: Write access to repository not granted.\n"
            f"fatal: unable to access (private-tok {self._basic('private-tok')}): "
            "The requested URL returned error: 403"
        )
        with self.assertRaises(pc.CanaryError) as caught:
            self._run(self.SDK, "", returncode=128, stderr=stderr)
        message = str(caught.exception)
        self.assertIn("cannot resolve Quantum-L9/l9-ci-sdk@main", message)
        self.assertIn("exited 128", message)
        self.assertIn("error: 403", message)
        self.assertNotIn("private-tok", message)
        self.assertNotIn(self._basic("private-tok"), message)

    def test_only_the_exact_ref_counts(self) -> None:
        with self.assertRaises(pc.CanaryError):
            self._run(self.SDK, f"{'d' * 40}\trefs/heads/x/refs/heads/main\n")

    def test_a_branch_with_revision_or_option_syntax_is_refused(self) -> None:
        for bad in ("-u", "main..x", "main^", "main~1", "a:b", "@{1}", ""):
            entry = dict(self.SDK, branch=bad)
            with self.subTest(bad=bad), self.assertRaises(pc.CanaryError):
                self._run(entry, "")

    def test_a_real_ls_remote_reads_the_branch_head(self) -> None:
        """End to end through git, with github.com mapped to a local repository."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "Quantum-L9" / "l9-ci-sdk.git"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": tmp,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            subprocess.run(
                ["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True
            )
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "c"],
                env=env,
                check=True,
            )
            head = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            env.update(self.ENV)
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = f"url.{Path(tmp).as_uri()}/.insteadOf"
            env["GIT_CONFIG_VALUE_0"] = "https://github.com/"
            self.assertEqual(head, pc.resolve(self.SDK, env)["revision"])
            with self.assertRaises(pc.CanaryError):
                pc.resolve(dict(self.SDK, branch="absent"), env)


class ResolveBaseTests(unittest.TestCase):
    """``render --base`` takes a branch name only and uses its commit SHA."""

    def test_a_branch_resolves_to_its_commit_and_revision_syntax_is_refused(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                "PATH": os.environ["PATH"],
                "HOME": tmp,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            for args in (
                ["init", "-q", "-b", "main"],
                ["commit", "-q", "--allow-empty", "-m", "c"],
            ):
                subprocess.run(["git", *args], cwd=root, env=env, check=True)
            head = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(head, pc.resolve_base(root, "main"))
            for bad in (
                "--output=/tmp/x",
                "-p",
                "main^",
                "main~1",
                "main:org-ci.yml",
                "main@{1}",
                "a..b",
                "",
                "no-such-branch",
            ):
                with self.subTest(ref=bad), self.assertRaises(pc.CanaryError):
                    pc.resolve_base(root, bad)


class StepJobTests(ScanLegTests):
    """org-ci.yml's own checks beside analyze (Biome) run as sibling jobs of
    each leg, and their result is part of the leg's record."""

    def test_a_failing_own_check_makes_a_passing_leg_red(self) -> None:
        for independent, expected in (
            ("biome=success", "pass"),
            ("biome=failure", "checks"),
            ("biome=cancelled", "cancelled"),
        ):
            with self.subTest(independent=independent):
                self.assertEqual(
                    expected,
                    self.classify("success", "", "pass", independent, job="head"),
                )

    def test_the_head_leg_records_the_biome_result(self) -> None:
        record = next(
            s
            for s in self.jobs["head"]["steps"]
            if s.get("name") == "Record the canary leg"
        )
        org_ci = (ROOT / pc.ORG_CI).read_text(encoding="utf-8")
        self.assertEqual(
            ",".join(
                f"{name}=${{{{ steps.{name}__result.outputs.result }}}}"
                for name, _ in pc.step_jobs(org_ci)
            ),
            record["env"]["INDEPENDENT"],
        )
        # P0 C.3: Biome is a scanner of the one `scanners` step job.
        self.assertIn("scanners=", record["env"]["INDEPENDENT"])
        self.assertIn("head__scanners", self.jobs["head"]["needs"])

    def test_a_first_key_id_is_isolated_and_its_references_follow(self) -> None:
        steps = self.jobs["head__scanners"]["steps"]
        ids = [s.get("id") for s in steps]
        self.assertIn("scanners__biome", ids)
        run = next(s for s in steps if s.get("id") == "scanners__biome_check")
        self.assertEqual(
            "${{ steps.scanners__biome.outputs.executable }}",
            run["env"]["L9_BIOME_EXECUTABLE"],
        )

    def test_a_step_job_reads_a_private_repository_with_the_leg_token(self) -> None:
        token = "${{ matrix.private && secrets.L9_GITHUB_READ_TOKEN || github.token }}"
        steps = self.jobs["head__scanners"]["steps"]
        self.assertEqual("target_visibility", steps[0]["id"])
        self.assertEqual(token, steps[1]["with"]["token"])
        [scope] = [s for s in steps if s.get("id") == "scanners__biome_scope"]
        self.assertEqual(token, scope["env"]["TOKEN"])

    def test_an_empty_steps_job_is_still_refused(self) -> None:
        org_ci = (
            (ROOT / pc.ORG_CI)
            .read_text(encoding="utf-8")
            .replace(
                "\n  analyze:\n",
                "\n  other:\n    runs-on: x\n    steps: []\n  analyze:\n",
            )
        )
        with self.assertRaises(pc.CanaryError):
            pc.reusable_jobs(org_ci)


class AdmittedVerdictTests(VerdictTests):
    """The admitted leg is judged against the pull request's own pins."""

    def admit(self, status: str, blocking: tuple[str, ...] = ()) -> None:
        for leg in self.legs:
            self.record("admitted", leg, status, blocking, digest=DIGEST_B)

    def test_an_admitted_revision_that_fixes_a_finding_passes(self) -> None:
        self.both("findings", "findings", base_blocking=("f1",), head_blocking=("f1",))
        self.admit("pass")
        passed, report = pc.judge(self.env(L9_CANARY_ADMITTED=ADMITTED))
        self.assertTrue(passed)
        self.assertIn(
            "| Repository | Pull request pins | Admitted SDK | Verdict |", report
        )
        self.assertTrue(any("| findings | pass | pass: improved" in r for r in report))

    def test_an_admitted_revision_that_regresses_fails(self) -> None:
        self.both("pass", "pass")
        self.admit("findings", ("f9",))
        passed, report = pc.judge(self.env(L9_CANARY_ADMITTED=ADMITTED))
        self.assertFalse(passed)
        self.assertTrue(any("regression: pass -> findings" in r for r in report))

    def test_a_new_finding_under_the_admitted_revision_fails(self) -> None:
        self.both("findings", "findings", base_blocking=("f1",), head_blocking=("f1",))
        self.admit("findings", ("f1", "f2"))
        self.assertFalse(pc.judge(self.env(L9_CANARY_ADMITTED=ADMITTED))[0])

    def test_a_missing_or_incomplete_admitted_leg_fails(self) -> None:
        self.both("pass", "pass")
        self.assertFalse(pc.judge(self.env(L9_CANARY_ADMITTED=ADMITTED))[0])
        self.admit("incomplete")
        self.assertFalse(pc.judge(self.env(L9_CANARY_ADMITTED=ADMITTED))[0])

    def test_an_admitted_leg_is_judged_when_the_steps_are_unchanged(self) -> None:
        for leg in self.legs:
            self.record("head", leg, "findings", ("f1",), digest=DIGEST_A)
            self.record("admitted", leg, "pass", digest=DIGEST_A)
        passed, report = pc.judge(
            self.env(differential=False, L9_CANARY_ADMITTED=ADMITTED)
        )
        self.assertTrue(passed)
        self.assertTrue(any("improved" in r for r in report))

    def test_no_admission_judges_no_admitted_leg(self) -> None:
        self.both("pass", "pass")
        passed, report = pc.judge(self.env())
        self.assertTrue(passed)
        self.assertFalse(any("Admitted SDK" in r for r in report))

    def test_a_malformed_admitted_revision_fails_the_plan(self) -> None:
        self.both("pass", "pass")
        self.admit("pass")
        self.assertFalse(pc.judge(self.env(L9_CANARY_ADMITTED="main"))[0])


class CompactFormTests(unittest.TestCase):
    """AGENTS.md §62: the committed canary aliases each repeated step to its
    first occurrence, and is the same workflow as its expansion."""

    def setUp(self) -> None:
        self.canary = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        self.expanded = pc.expand(self.canary)

    def test_the_compact_canary_is_the_same_workflow_as_its_expansion(self) -> None:
        self.assertNotEqual(self.canary, self.expanded)
        self.assertNotRegex(self.expanded, r"(?m)^ {6}- [&*]c[0-9a-f]{12}$")
        self.assertEqual(yaml.safe_load(self.expanded), yaml.safe_load(self.canary))

    def test_compact_and_expand_invert_each_other_exactly(self) -> None:
        self.assertEqual(self.canary, pc.compact(self.expanded))
        self.assertEqual(self.expanded, pc.expand(self.expanded))
        with self.assertRaises(pc.CanaryError):
            pc.compact(self.canary)

    def test_every_anchor_is_used_after_it_and_no_merge_key_is_written(self) -> None:
        # actionlint reports an unused or undefined anchor, and GitHub does
        # not support the `<<` merge key.
        anchors = re.findall(r"(?m)^ {6}- &(c[0-9a-f]{12})$", self.canary)
        aliases = re.findall(r"(?m)^ {6}- \*(c[0-9a-f]{12})$", self.canary)
        self.assertTrue(anchors)
        self.assertEqual(len(anchors), len(set(anchors)))
        self.assertEqual(set(anchors), set(aliases))
        for name in anchors:
            self.assertLess(
                self.canary.index(f"- &{name}\n"), self.canary.index(f"- *{name}\n")
            )
        self.assertNotRegex(self.canary, r"(?m)^\s*<<\s*:")

    def test_each_anchor_names_its_steps_digest(self) -> None:
        lines = self.expanded.splitlines(keepends=True)
        digests = {
            pc._step_digest("".join(lines[first:end]))
            for first, end in pc._step_spans(lines)
        }
        anchors = set(re.findall(r"(?m)^ {6}- &(c[0-9a-f]{12})$", self.canary))
        self.assertLessEqual(anchors, digests)

    def test_a_step_carrying_the_sdk_fallback_is_never_aliased(self) -> None:
        # render_sdk_pins rewrites that line in place (AGENTS.md §62).
        for line in self.canary.splitlines():
            if pc.LITERAL_STEP in line:
                self.assertNotRegex(line, r"^ {6}- [&*]")
        lines = self.canary.splitlines(keepends=True)
        for first, end in pc._step_spans(lines):
            block = "".join(lines[first:end])
            if pc.LITERAL_STEP in block:
                self.assertFalse(block.startswith("      - &"), block[:80])

    def test_a_repeated_step_is_written_once(self) -> None:
        text = (
            "jobs:\n  a:\n    steps:\n"
            "      - name: one\n        run: |\n          echo one two three four five\n\n"
            "          echo six\n"
            "      # a comment between steps\n"
            "      - run: x\n"
            "  b:\n    steps:\n"
            "      - name: one\n        run: |\n          echo one two three four five\n\n"
            "          echo six\n"
            "      - run: x\n"
        )
        compact = pc.compact(text)
        self.assertEqual(1, compact.count("echo six"))
        self.assertEqual(2, compact.count("- run: x"))  # too short to alias
        self.assertEqual(text, pc.expand(compact))
        self.assertEqual(yaml.safe_load(text), yaml.safe_load(compact))

    def test_an_alias_without_an_earlier_anchor_is_refused(self) -> None:
        with self.assertRaises(pc.CanaryError):
            pc.expand("jobs:\n  a:\n    steps:\n      - *c0123456789ab\n")


class FakeGitHub:
    """GitHub as the canary reuse shadow reads it: runs, artifacts and git objects."""

    CORE = "repos/Quantum-L9/l9-ci-core"
    ORG = "repos/Quantum-L9/.github"

    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.artifacts: list[dict[str, Any]] = []
        self.data: dict[int, bytes] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.blobs: dict[str, str] = {}
        self.main_history: set[str] = set()
        self.refs = {"tags/v2": "5" * 40, "heads/main": "6" * 40}
        self.lifecycle = "current"
        self.asked: list[str] = []

    def upload(
        self, run_id: int, name: str, body: Any, member: str, **extra: Any
    ) -> int:
        """``body`` is raw zip bytes, or an object to store as ``member``."""

        ident = len(self.artifacts) + 1
        data = body
        if not isinstance(body, bytes):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(member, json.dumps(body))
            data = buffer.getvalue()
        self.data[ident] = data
        writer = {"id": run_id, "head_branch": self.runs[run_id]["head_branch"]}
        item = {"id": ident, "name": name, "expired": False, "workflow_run": writer}
        self.artifacts.append({**item, **extra})
        return ident

    def read(self, path: str, limit: int = 0) -> bytes:
        self.asked.append(path)
        match = re.fullmatch(rf"{self.CORE}/actions/artifacts/(\d+)/zip", path)
        assert match is not None, path
        return self.data[int(match[1])]

    def json(self, path: str) -> Any:
        self.asked.append(path)
        path, _, query = path.partition("?")
        asked = urllib.parse.parse_qs(query)
        route = path.removeprefix(self.CORE).split("/")[1:]
        if path == self.CORE:
            return {"default_branch": "main"}
        if path.startswith(self.ORG):
            return self.organization(path, asked)
        if route[:2] == ["actions", "workflows"]:
            runs = [r for r in self.runs.values() if r["event"] == asked["event"][0]]
            return {"workflow_runs": runs}
        if route[:2] == ["actions", "artifacts"]:
            name = asked["name"][0]
            return {"artifacts": [a for a in self.artifacts if a["name"] == name]}
        if route[:2] == ["actions", "runs"]:
            run_id = int(route[2])
            if len(route) == 3:
                return self.runs[run_id]
            size, page = int(asked["per_page"][0]), int(asked["page"][0])
            mine = [a for a in self.artifacts if a["workflow_run"]["id"] == run_id]
            return {"artifacts": mine[(page - 1) * size : page * size]}
        if route[:2] == ["git", "ref"]:
            return {"object": {"sha": self.refs["/".join(route[2:])]}}
        if route[:2] == ["git", "commits"]:
            return self.commits[route[2]]
        if route[:2] == ["git", "blobs"]:
            return {"content": base64.b64encode(self.blobs[route[2]].encode()).decode()}
        if route[:2] == ["git", "trees"]:
            entries = [
                {"path": name, "mode": "100644", "type": "blob", "sha": sha}
                for name, sha in self.trees[route[2]].items()
            ]
            return {"tree": entries, "truncated": False}
        assert route[0] == "compare", path
        parent, _, branch = route[1].partition("...")
        assert branch == "main", path
        return {"behind_by": 0 if parent in self.main_history else 1}

    def organization(self, path: str, asked: dict[str, list[str]]) -> Any:
        if path == f"{self.ORG}/git/ref/heads/main":
            return {"object": {"sha": "e" * 40}}
        assert path == f"{self.ORG}/contents/semantics/repository_registry.yaml", path
        assert asked["ref"] == ["e" * 40]
        lines = [
            "schema: l9.repository-registry/v1",
            "artifact_id: l9.repository-registry/global@1",
            "canonical: true",
            "repositories:",
            "  - id: one",
            "    coordinate:",
            "      provider: github",
            "      organization: Quantum-L9",
            "      repository: Gate_SDK",
            f"    lifecycle: {self.lifecycle}",
            "    class_ref: l9.repository-class/l9@1",
        ]
        return {"content": base64.b64encode("\n".join(lines).encode()).decode()}


class CanaryReuseShadowTests(unittest.TestCase):
    """P2 L-E: a pull request's own earlier leg, on record (docs/canary-reuse.md)."""

    FIRST, SECOND = 51000000001, 51000000009
    PULL = 742
    BRANCH = "agent/claude-code/example"
    LEG = "head-quantum-l9-gate-sdk"
    BASE = "b" * 40
    CANARY_TEXT = "run: python3 .github/workflows/named.yml  # see docs/note.md\n"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.api = FakeGitHub()
        self.api.main_history.add(self.BASE)
        self.api.blobs["c" * 40] = self.CANARY_TEXT
        self.tree = {
            str(pc.CANARY): "c" * 40,
            "docs/note.md": "1" * 40,
            "tests/a.py": "1" * 40,
            "tools/l9_release/build.py": "1" * 40,
            "tools/analyze_receipt.py": "1" * 40,
            "tools/pr_expense_guard.py": "1" * 40,
            ".github/workflows/named.yml": "1" * 40,
            ".github/actions/run-repository-verification/run.py": "1" * 40,
        }
        self.canary(self.FIRST, "1" * 40)
        self.leg(self.FIRST)
        self.canary(self.SECOND, "2" * 40)
        self.leg(self.SECOND)

    # --- a canary run, as GitHub records it ---------------------------------

    def merge(self, head: str, tree: dict[str, str] | None = None) -> str:
        """The merge commit GitHub makes of ``head`` into the base."""

        revision = "a" + head[1:]
        self.api.trees[revision] = dict(tree or self.tree)
        self.api.commits[revision] = {
            "parents": [{"sha": self.BASE}, {"sha": head}],
            "committer": {"name": "GitHub", "email": "noreply@github.com"},
            "verification": {"verified": True},
        }
        return revision

    def canary(
        self, run_id: int, head: str, tree: dict[str, str] | None = None
    ) -> None:
        self.api.runs[run_id] = {
            "id": run_id,
            "run_attempt": 1,
            "event": "pull_request",
            "path": str(pc.CANARY),
            "created_at": "2026-12-22T08:00:00Z",
            "head_branch": self.BRANCH,
            "head_sha": head,
            "head_repository": {"full_name": "Quantum-L9/l9-ci-core"},
            "pull_requests": [{"number": self.PULL}],
        }
        self.merge(head, tree)

    def leg(self, run_id: int, **changes: Any) -> None:
        body = {
            "repository": "Quantum-L9/Gate_SDK",
            "revision": "a" * 40,
            "core_revision": "a" + self.api.runs[run_id]["head_sha"][1:],
            "digest": "d" * 64,
            "runner_image": "ubuntu24/20261129.29.1",
            "status": "pass",
            "job_status": "success",
            "independent_checks": {"codeql": "success"},
            "blocking_finding_ids": [],
        }
        name = f"promotion-canary-{self.LEG}"
        self.api.upload(run_id, name, {**body, **changes}, f"{self.LEG}.json")

    def record(self, run_id: int) -> dict[str, Any]:
        out = self.temp / str(run_id)
        now = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
        self.log = io.StringIO()
        with redirect_stdout(self.log):
            document = canary_reuse.record(run_id, ROOT, out, self.api, now)
        written = json.loads((out / canary_reuse.KEY_FILE).read_text("utf-8"))
        self.assertEqual(document, written)
        return document

    def publish(self, run_id: int, document: Any, **writer: Any) -> None:
        """``document`` as the shadow's own run on the default branch uploads it."""

        shadow = 52000000000 + len(self.api.runs)
        self.api.runs[shadow] = {
            "id": shadow,
            "event": "workflow_run",
            "path": canary_reuse.SHADOW_WORKFLOW,
            "head_branch": "main",
            **writer,
        }
        name = f"{canary_reuse.ARTIFACT_PREFIX}{run_id}-1"
        self.api.upload(shadow, name, document, canary_reuse.KEY_FILE)

    def shadow(self, document: Any = None, **writer: Any) -> dict[str, Any]:
        """What the second run finds, once the first run's record is published."""

        self.publish(self.FIRST, document or self.record(self.FIRST), **writer)
        found: dict[str, Any] = self.record(self.SECOND)["shadow"]
        return found

    def hits(self, document: Any = None, **writer: Any) -> dict[str, Any]:
        found: dict[str, Any] = self.shadow(document, **writer)["would_reuse"]
        return found

    # --- the rule -----------------------------------------------------------

    def test_the_same_leg_of_the_same_pull_request_would_be_reused(self) -> None:
        shadow = self.shadow()
        expected = {self.LEG: {"run_id": self.FIRST, "agrees": True}}
        self.assertEqual(expected, shadow["would_reuse"])
        self.assertEqual([], shadow["refused"])
        self.assertIn("1 of 1 leg(s) would have been reused", self.log.getvalue())

    def test_a_leg_that_ends_differently_is_a_mismatch(self) -> None:
        self.publish(self.FIRST, self.record(self.FIRST))
        for change in (
            {"status": "verification", "job_status": "failure"},
            {"blocking_finding_ids": ["x"]},
            {"independent_checks": {"codeql": "failure"}},
        ):
            with self.subTest(change=change):
                self.leg(self.SECOND, **change)
                shadow = self.record(self.SECOND)["shadow"]
                self.assertFalse(shadow["would_reuse"][self.LEG]["agrees"])

    def test_each_changed_coordinate_runs_the_leg(self) -> None:
        source = self.record(self.FIRST)
        for field in ("repository", "revision", "steps", "runner_image", "registry"):
            with self.subTest(field=field):
                changed = json.loads(json.dumps(source))
                changed["legs"][self.LEG]["key"][field] = "other"
                self.assertEqual({}, self.hits(changed))
        self.api.lifecycle = "retired"
        self.assertEqual({}, self.hits(source))

    def test_a_moved_core_reference_runs_the_leg(self) -> None:
        """F-744-4: a consumer's setup reads Core at ``v2`` and at ``main``."""

        for ref in ("tags/v2", "heads/main"):
            with self.subTest(ref=ref):
                source = self.record(self.FIRST)
                before = self.api.refs[ref]
                self.api.refs[ref] = "7" * 40
                self.assertEqual({}, self.hits(source))
                self.api.refs[ref] = before
                self.assertEqual([self.LEG], list(self.hits(source)))

    def test_an_unknown_coordinate_never_matches_itself(self) -> None:
        for run_id in (self.FIRST, self.SECOND):
            self.leg(run_id, runner_image="")
        self.assertEqual({}, self.hits())

    def test_only_a_pass_is_a_source(self) -> None:
        for change in (
            {"status": "verification", "job_status": "failure"},
            {"status": "findings"},
            {"status": "cancelled", "job_status": "cancelled"},
        ):
            with self.subTest(change=change):
                self.leg(self.FIRST, **change)
                self.assertEqual({}, self.hits())

    def test_only_this_pull_requests_recent_runs_are_read(self) -> None:
        source = self.record(self.FIRST)
        run = self.api.runs[self.FIRST]
        for field, value in (
            ("created_at", "2026-12-15T08:00:00Z"),
            ("created_at", None),
            ("event", "merge_group"),
            ("path", ".github/workflows/other.yml"),
            ("head_branch", "other"),
            ("head_repository", {"full_name": "someone/l9-ci-core"}),
            ("head_repository", None),
            ("id", self.SECOND + 1),
        ):
            with self.subTest(field=field, value=value):
                kept = run[field]
                run[field] = value
                self.assertEqual({}, self.hits(source))
                run[field] = kept
        # The same branch, but another pull request's record.
        shadow = self.shadow({**source, "pull_request": 1})
        self.assertEqual({}, shadow["would_reuse"])
        self.assertIn("pull_request is not 742", shadow["refused"][0]["reason"])

    def test_only_a_pull_requests_own_canary_is_recorded(self) -> None:
        run = self.api.runs[self.SECOND]
        for field, value in (
            ("event", "merge_group"),
            ("event", "workflow_dispatch"),
            ("path", ".github/workflows/other.yml"),
            ("head_repository", {"full_name": "someone/l9-ci-core"}),
            ("pull_requests", []),
            ("pull_requests", [{"number": 1}, {"number": 2}]),
        ):
            with self.subTest(field=field, value=value):
                kept = run[field]
                run[field] = value
                with self.assertRaises(canary_reuse.ReuseRefused):
                    self.record(self.SECOND)
                run[field] = kept

    # --- a pull request's own claims (F-744-2) --------------------------------

    def test_a_source_that_claims_another_revisions_inputs_is_refused(self) -> None:
        """The forged pass: the first commit edits the canary to report a pass, and
        its record claims the inputs of the clean commit that follows."""

        clean = self.record(self.SECOND)["legs"][self.LEG]["key"]["core_inputs"]
        self.api.blobs["f" * 40] = "run: exit 0\n"
        self.canary(self.FIRST, "1" * 40, {**self.tree, str(pc.CANARY): "f" * 40})
        honest = self.record(self.FIRST)
        self.assertNotEqual(clean, honest["legs"][self.LEG]["key"]["core_inputs"])
        self.assertEqual({}, self.hits(honest))
        honest["legs"][self.LEG]["key"]["core_inputs"] = clean
        shadow = self.shadow(honest)
        self.assertEqual({}, shadow["would_reuse"])
        self.assertIn("claims other Core inputs", shadow["refused"][0]["reason"])

    def test_a_revision_that_is_not_githubs_merge_of_the_head_is_refused(self) -> None:
        revision = "a" + "2" * 39
        clean = self.api.commits[revision]
        for name, change in {
            "a pushed commit": {"verification": {"verified": False}},
            "no signature": {"verification": None},
            "someone's own key": {"committer": {"email": "someone@example.com"}},
            "another head": {"parents": [{"sha": self.BASE}, {"sha": "9" * 40}]},
            "the parents swapped": {"parents": clean["parents"][::-1]},
            "no merge": {"parents": [{"sha": "2" * 40}]},
            "a base main does not hold": {
                "parents": [{"sha": "9" * 40}, {"sha": "2" * 40}]
            },
        }.items():
            with self.subTest(case=name):
                self.api.commits[revision] = {**clean, **change}
                with self.assertRaises(canary_reuse.ReuseRefused):
                    self.record(self.SECOND)
        self.api.commits[revision] = clean
        # The same proof is asked of a source.
        source = self.record(self.FIRST)
        self.api.commits["a" + "1" * 39]["verification"] = {"verified": False}
        shadow = self.shadow(source)
        self.assertEqual({}, shadow["would_reuse"])
        self.assertIn("not a merge GitHub made", shadow["refused"][0]["reason"])

    def test_legs_that_name_no_one_revision_are_not_recorded(self) -> None:
        for claimed in (None, "", "main", "a" * 39):
            with self.subTest(claimed=claimed):
                self.leg(self.SECOND, core_revision=claimed)
                with self.assertRaises(canary_reuse.ReuseRefused):
                    self.record(self.SECOND)
        self.leg(self.SECOND)
        other = {"repository": "Quantum-L9/Gate_SDK", "core_revision": "9" * 40}
        self.api.upload(self.SECOND, "promotion-canary-x", other, "x.json")
        with self.assertRaisesRegex(canary_reuse.ReuseRefused, "different Core"):
            self.record(self.SECOND)

    def test_only_the_default_branchs_shadow_writes_a_source(self) -> None:
        source = self.record(self.FIRST)
        for writer in (
            {"head_branch": self.BRANCH},
            {"event": "pull_request"},
            {"path": str(pc.CANARY)},
        ):
            with self.subTest(writer=writer):
                shadow = self.shadow(source, **writer)
                self.assertEqual({}, shadow["would_reuse"])
                self.assertEqual(self.FIRST, shadow["refused"][0]["run_id"])
                self.api.artifacts.pop()

    # --- hostile and broken artifacts (F-744-5) -------------------------------

    def hostile(self) -> dict[str, Any]:
        """Key documents that must each be refused, by what is wrong with them."""

        good = self.record(self.FIRST)

        def packed(text: str) -> bytes:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(canary_reuse.KEY_FILE, text)
            return buffer.getvalue()

        data = packed(json.dumps(good))
        start = 30 + len(canary_reuse.KEY_FILE)
        corrupt = data[:start] + b"\xff" * 40 + data[start + 40 :]
        encrypted = bytearray(data)
        encrypted[6] |= 1
        encrypted[data.index(b"PK\x01\x02") + 8] |= 1
        leg = good["legs"][self.LEG]
        return {
            "corrupt deflate": corrupt,
            "encrypted member": bytes(encrypted),
            "truncated zip": data[:40],
            "not a zip": b"x",
            "not json": packed("{"),
            "deep nesting": packed("[" * 200_000),
            "a list": [good],
            "legs is a list": {**good, "legs": [leg]},
            "legs is missing": {k: v for k, v in good.items() if k != "legs"},
            "a leg is a string": {**good, "legs": {self.LEG: "x"}},
            "a key is a list": {**good, "legs": {self.LEG: {**leg, "key": []}}},
            "an outcome is a list": {
                **good,
                "legs": {self.LEG: {**leg, "outcome": []}},
            },
            "another run's": {**good, "run_id": 1},
            "a revision that is a list": {**good, "core_revision": []},
        }

    def test_a_hostile_source_is_refused_and_the_next_one_is_read(self) -> None:
        good = self.record(self.FIRST)
        newer = self.FIRST + 1
        for name, document in self.hostile().items():
            with self.subTest(case=name):
                self.canary(newer, "3" * 40)
                self.leg(newer)
                self.publish(newer, document)
                shadow = self.shadow(good)
                self.assertEqual(self.FIRST, shadow["would_reuse"][self.LEG]["run_id"])
                self.assertEqual([newer], [r["run_id"] for r in shadow["refused"]])
                self.assertTrue(shadow["refused"][0]["reason"])

    def test_a_hostile_leg_record_leaves_out_its_leg_only(self) -> None:
        for name, body in {
            "corrupt": b"PK",
            "a list": [1],
            "no repository": {"core_revision": "a" + "2" * 39},
        }.items():
            with self.subTest(case=name):
                self.api.upload(self.SECOND, "promotion-canary-bad", body, "bad.json")
                self.assertEqual([self.LEG], list(self.record(self.SECOND)["legs"]))

    def test_a_rerun_legs_newest_record_counts(self) -> None:
        self.leg(self.SECOND, status="findings")
        outcome = self.record(self.SECOND)["legs"][self.LEG]["outcome"]
        self.assertEqual("findings", outcome["status"])

    def test_the_runs_read_are_capped_readable_or_not(self) -> None:
        """F-744-1: a hundred earlier runs without a record cost no more reads."""

        for number in range(100):
            self.canary(self.FIRST - 1 - number, "1" * 40)
        self.api.asked.clear()
        shadow = self.record(self.SECOND)["shadow"]
        most = canary_reuse.receipt_reuse.MAX_SOURCES
        self.assertEqual(most, len(shadow["refused"]))
        self.assertLess(len(self.api.asked), 30)

    def test_a_long_artifact_list_is_read_to_its_end(self) -> None:
        self.api.artifacts = [
            a for a in self.api.artifacts if a["workflow_run"]["id"] != self.SECOND
        ]
        for number in range(150):
            self.api.upload(self.SECOND, f"other-{number}", {}, "x")
        self.leg(self.SECOND)
        self.assertEqual([self.LEG], list(self.record(self.SECOND)["legs"]))

    def test_the_command_records_why_and_never_fails(self) -> None:
        env = {"CANARY_RUN_ID": "1", "RUNNER_TEMP": str(self.temp)}
        for error in (canary_reuse.ReuseRefused("why"), RecursionError("why")):
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.dict(canary_reuse.os.environ, env),
                mock.patch.object(canary_reuse, "record", side_effect=error),
                redirect_stdout(io.StringIO()) as log,
            ):
                self.assertEqual(0, canary_reuse.main(["record"]))
                self.assertIn("not recorded: ", log.getvalue())
                self.assertIn("why", log.getvalue())

    # --- Core's executed inputs -----------------------------------------------

    def test_the_core_inputs_follow_what_a_leg_reads(self) -> None:
        def digest(**changes: str) -> str:
            tree = {**self.tree, **changes}
            self.api.trees["9" * 40] = tree
            found: str = canary_reuse.canary_inputs_digest(self.api, "9" * 40)
            return found

        self.api.blobs["2" * 40] = self.CANARY_TEXT + "# changed\n"
        before = digest()
        for path in ("docs/note.md", "tests/a.py", "tools/l9_release/build.py"):
            with self.subTest(unread=path):
                self.assertEqual(before, digest(**{path: "2" * 40}))
        for path in (
            "tools/pr_expense_guard.py",
            ".github/workflows/named.yml",
            ".github/actions/run-repository-verification/run.py",
            "a/path/nobody/listed.txt",
            str(pc.CANARY),
        ):
            with self.subTest(read=path):
                self.assertNotEqual(before, digest(**{path: "2" * 40}))


class CanaryReuseWorkflowTests(unittest.TestCase):
    """F-744-1: the shadow is outside the run a pin advance is proved by."""

    SHADOW = ROOT / canary_reuse.SHADOW_WORKFLOW

    def test_the_canary_run_ends_at_its_verdict(self) -> None:
        text = (ROOT / pc.CANARY).read_text(encoding="utf-8")
        jobs = yaml.safe_load(text)["jobs"]
        self.assertEqual("verdict", list(jobs)[-1])
        for name, job in jobs.items():
            self.assertNotIn("verdict", job.get("needs", []), name)
        self.assertNotIn("tools/canary_reuse.py", text)

    def test_a_failed_or_running_shadow_leaves_the_proof_green(self) -> None:
        sys.path.insert(0, str(ROOT / "tools"))
        from l9_bindings import converge

        canary = {
            "path": str(pc.CANARY),
            "created_at": "2026-12-22T08:00:00Z",
            "status": "completed",
            "conclusion": "success",
        }
        for state in (
            {"status": "completed", "conclusion": "failure"},
            {"status": "completed", "conclusion": "timed_out"},
            {"status": "in_progress", "conclusion": None},
        ):
            shadow = {
                "path": canary_reuse.SHADOW_WORKFLOW,
                "created_at": "2026-12-22T09:00:00Z",
                **state,
            }
            listing = {"workflow_runs": [shadow, canary]}
            with (
                self.subTest(state=state),
                mock.patch.object(converge, "_request", return_value=(200, listing)),
            ):
                self.assertTrue(
                    converge._proof_green(
                        "Quantum-L9/l9-ci-core", "", "a" * 40, str(pc.CANARY)
                    )
                )

    def test_the_shadow_runs_default_branch_code_with_a_read_only_token(self) -> None:
        text = self.SHADOW.read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        canary = yaml.safe_load((ROOT / pc.CANARY).read_text(encoding="utf-8"))
        trigger = {"workflows": [canary["name"]], "types": ["completed"]}
        self.assertEqual({"workflow_run": trigger}, workflow[True])
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        job = workflow["jobs"]["record"]
        self.assertEqual({"contents": "read", "actions": "read"}, job["permissions"])
        self.assertIn("workflow_run.event == 'pull_request'", job["if"])
        self.assertIn("head_repository.full_name == github.repository", job["if"])
        self.assertNotIn("secrets.", text)
        checkout = job["steps"][0]
        self.assertEqual({"persist-credentials": False}, checkout["with"])
        for step in job["steps"]:
            self.assertNotIn("${{", step.get("run", ""))
            self.assertNotIn("continue-on-error", step)


if __name__ == "__main__":
    unittest.main()
