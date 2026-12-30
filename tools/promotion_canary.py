#!/usr/bin/env python3
"""Core's promotion canary: judge a Core pull request by what it changes in
the organization's required check (``.l9/org-runtime-contract.yaml``
``entrypoint.required_check``) for declared repositories, before it merges.

A Core pull request that changes what the required job runs (``org-ci.yml``,
the SDK pin or compatibility manifest, an action ``org-ci.yml`` calls) runs the
job against the current main head of every repository declared in
``.l9/promotion-canary.json`` and is judged differentially (AGENTS.md §40): it
fails only when it makes a repository worse than the base pins do. A
repository already red for its own reasons does not block the Core change, so
the pin advance that fixes it is never deadlocked.

``org-ci.yml`` targets ``github.repository`` at ``github.sha`` and no caller can
redirect it, so the canary never calls it. ``render`` writes
``.github/workflows/promotion-canary.yml`` with two legs, each the ``analyze``
job's steps verbatim apart from the target identity:

* the **head** leg, rendered from this tree's ``org-ci.yml``: a pull request
  runs its own workflow files, so this is always the pull request's steps;
* the **base** leg, rendered from ``origin/main``'s ``org-ci.yml`` when
  ``render`` ran.

Each leg runs everything ``org-ci.yml`` runs, not only ``analyze``: a job that
calls a Core reusable workflow (``uses: Quantum-L9/l9-ci-core/.github/workflows/
<file>@<sha>``, today ``security``) is inlined into the leg ahead of the
``analyze`` steps from that workflow at that pin. Its target identity is
retargeted the same way, and its event-scoped values describe a push of the
evaluated head (one commit), since a main head has no pull request range. Each
inlined step continues on error and their outcomes become the job result that
``analyze`` reads as ``needs.<job>.result``. The inlined bytes are embedded and,
like the base leg, re-rendered and compared by the plan, which has the history
the pins need; a stale render fails the verdict with the instruction to
re-render.

A third leg, **admitted**, closes the gap the first of the two promotion
steps leaves (AGENTS.md §43): a pull request that changes the SDK revision
``.l9/sdk-compatibility.yaml`` admits by default without moving ``org-ci.yml``
would otherwise run the current SDK on both legs and pass without ever running
the revision it admits. When the tree's default differs from ``org-ci.yml``'s
``sdk-revision`` fallback, the plan names it ``admitted`` and uploads the pull
request's ``provision-sdk`` action with that manifest; the admitted leg is the
head leg with its ``provision-sdk`` step run from that upload (the pinned
action refuses a revision its own manifest does not admit) at the admitted
revision, and is judged against the pull request's pins.

Both run inline in the pull request's own run: no write permission, no
``pull_request_target``, no floating reference and no composite action
(AGENTS.md §8, ``tests/workflows/test_workflow_permissions.py``).

The plan compares the ``analyze`` steps at the base tip (``HEAD^1`` of the
merge commit) and at the pull request. Equal: the base pins would run the same
steps against the same heads, so the base result *is* the pull request's and
the base leg does not run. Different: the plan re-renders the base tip's steps
and requires them to be byte-identical to the embedded base leg; only then does
the base leg run. A stale embedded base (main's ``org-ci.yml`` moved since the
pull request rendered) fails the verdict with the instruction to re-render. A
pull request that leaves the steps alone never runs the base leg, so a stale
embedded base never blocks it.

Two plans run no leg at all (AGENTS.md §40, 2026-12-27). ``unexercised``: only
Core actions or the SDK compatibility list changed, and the pins did not, so
every leg would run the old action; the verdict passes and says the change was
not exercised. ``refused``: the render is stale, so the verdict fails whatever a
leg would find.

The committed file is compact (AGENTS.md §62). ``render`` builds the workflow
in full, then writes every step that repeats an earlier step byte for byte as a
YAML alias (``- *c<digest>``) of that first occurrence, which carries the
anchor. A YAML alias is the same node, so GitHub and every YAML reader see
exactly the expanded workflow; ``expand`` restores its text exactly, and the
embedded base and inlined blocks are always read from the expanded text.

Subcommands (stdlib only; run with ``python3 -I``):

``render [--check]``
    Write the workflow, taking the base leg from ``origin/main``; or verify the
    committed workflow against this tree's ``org-ci.yml`` and its own embedded
    base leg.

``plan [--force]``
    Decide whether the checked-out change touches a canary path, whether it
    changes the ``analyze`` steps, and whether the embedded base leg is the
    base tip's; resolve each declared repository's main head with
    ``git ls-remote`` (see ``resolve``).

``verdict``
    Judge every repository before and after, and print the table.

Exit codes: 0 pass, 1 fail, 2 invalid input.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import target_visibility  # noqa: E402

ORG_CI = Path(".github/workflows/org-ci.yml")
# The Semgrep chain, off the pull-request path since the operator decision of
# 2026-11-21 (docs/semgrep-runs-nightly.md). The nightly sink runs it;
# the canary's nightly-scan legs prove a change to it before promotion.
SCAN = Path(".github/workflows/central-semgrep.yml")
CANARY = Path(".github/workflows/promotion-canary.yml")
DECLARATION = Path(".l9/promotion-canary.json")
SCHEMA = "l9.promotion-canary/v1"
REPOSITORY = re.compile(r"^Quantum-L9/[A-Za-z0-9_.-]+$")
BRANCH = re.compile(r"^[A-Za-z0-9._/-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
CORE_ACTION = re.compile(
    r"uses:\s*Quantum-L9/l9-ci-core/\.github/actions/([A-Za-z0-9._-]+)@"
)
NO_VERDICT = ("incomplete", "cancelled", "error")
BASE_BEGIN = (
    "  # --- base pins leg: begin (rendered from origin/main's org-ci.yml) ---\n"
)
# The leg families: org-ci.yml's required check, and the nightly Semgrep scan
# (central-semgrep.yml). Each has a pull-request side and a base-pins side;
# the admitted-SDK leg runs the scan, the only family that provisions the SDK.
SCAN_SIDE = "scan"
SCAN_BASE_SIDE = "scanbase"
# The scan legs run as the nightly sink runs them: a `nightly` event, so the
# nightly profile (whole tree, no baseline, advisory findings). Each side of
# the comparison is then the same kind of run, and a finding is judged by
# whether the pull request adds it, never by the mode's verdict.
EVENT_LINE = "          INPUT_EVENT: ${{ inputs.event || '' }}\n"
NIGHTLY_EVENT_LINE = "          INPUT_EVENT: nightly\n"
BASE_END = "  # --- base pins leg: end ---\n"
REUSABLE = re.compile(
    r"^Quantum-L9/l9-ci-core/(\.github/workflows/[A-Za-z0-9._-]+\.ya?ml)@([0-9a-f]{40})$"
)
JOB_NAME = re.compile(r"^ {2}([a-z][a-z0-9_-]*):\n$")
INLINE_BEGIN = "      # --- inlined org-ci job {key}: begin ---\n"
INLINE_END = "      # --- inlined org-ci job {key}: end ---\n"
#: A leg runs org-ci.yml's analyze steps, so it gets that job's limit
#: (tests/workflows/test_promotion_canary.py holds the two equal). At 30 the
#: Cursor-Governance legs ran 29m32s to 29m44s on three consecutive pull
#: requests and the fourth was cancelled at 30m01s, which failed the canary of
#: a change that touched nothing the leg runs (#704, run 50670295610). The
#: analyze job itself was raised from 30 to 45 for the same suite.
LEG_TIMEOUT = 45
SIBLING_TIMEOUT = 30
PROVISION_ACTION = Path(".github/actions/provision-sdk/action.yml")
SDK_COMPATIBILITY = Path(".l9/sdk-compatibility.yaml")
ADMISSION_ARTIFACT = "canary-admitted-core"
ADMITTED_CORE = "${{ runner.temp }}/canary-admitted-core"
SDK_STEP = re.compile(r"^ {6}- id: sdk\n(?:(?! {6}- )[^\n]*\n)*", re.MULTILINE)
SDK_FALLBACK = re.compile(
    r"steps\.runtime\.outputs\['sdk-revision'\] \|\| '([0-9a-f]{40})'"
)
DEFAULT_REVISION = re.compile(
    r"^default:\n(?: {2}(?!revision:)[^\n]*\n)* {2}revision: ([0-9a-f]{40})$",
    re.MULTILINE,
)

# Paths whose change alters what the required check (org-ci.yml) runs, or the
# canary itself. Core actions are added from org-ci.yml's own `uses:` lines.
STATIC_PATHS = (
    str(ORG_CI),
    str(SCAN),
    ".l9/sdk-compatibility.yaml",
    str(DECLARATION),
    str(CANARY),
    "tools/promotion_canary.py",
    "tools/target_visibility.py",
)

# The Core files a leg reads from the pull request's own commit
# (`github.workflow_sha`), and what those files load; everything else a leg runs
# is at org-ci.yml's pins. `tests/workflows/test_promotion_canary.py`
# (`LegSourcesTests`) fails when a leg reads a file that is not here.
LEG_SOURCES = (
    "tools/pr_expense_guard.py",
    "tools/generated_site.py",
    "tools/pr_class.py",
    "tools/analyze_receipt.py",
    "tools/receipt_reuse.py",
    "tools/expected_tests.py",
    ".l9/pr-classes.json",
    ".l9/pr-test-scope.json",
)

# The plan's `applies` output. A leg job runs only on APPLIES; the verdict passes
# UNEXERCISED as "not exercised" and fails REFUSED (AGENTS.md §40).
APPLIES = "true"
NOT_APPLICABLE = "false"
UNEXERCISED = "unexercised"
REFUSED = "refused"

# Target identity in the analyze job, and what a leg uses instead. Each must
# occur at least once; anything target-shaped that is left is refused. The
# matrix id names the leg's artifact set, so every leg has its own.
MATRIX_REVISION = "${{ matrix.revision }}"
REPLACEMENTS = (
    ("${{ github.repository }}", "${{ matrix.repository }}"),
    ("${{ github.sha }}", MATRIX_REVISION),
    ("${{ github.ref }}", "refs/heads/${{ matrix.branch }}"),
    (
        "INPUT_MATRIX_ID: ${{ inputs.matrix-id || 'org-semgrep' }}",
        "INPUT_MATRIX_ID: canary-@@SIDE@@-${{ matrix.slug }}",
    ),
    (
        "TOKEN: ${{ github.token }}",
        "TOKEN: ${{ matrix.private && secrets.L9_GITHUB_READ_TOKEN || github.token }}",
    ),
)
# Applied where org-ci.yml carries them. A base leg renders an older org-ci.yml
# that may predate them; the current org-ci.yml must carry every one
# (tests/workflows/test_promotion_canary.py), so a head leg never lacks them.
OPTIONAL_REPLACEMENTS = (
    # The artifact handoff names the workflow head; only a source that hands
    # off artifacts (the scan) carries it.
    (
        "${{ github.event.pull_request.head.sha || github.sha }}",
        MATRIX_REVISION,
    ),
    # Row 27: a leg checks out a consumer's main head inside a Core
    # pull_request run, so the consumer's make runs as a push of that head,
    # never under the Core PR's event (AGENTS.md §45).
    ("event-name: ''", "event-name: push"),
    ("event-ref: ''", "event-ref: refs/heads/${{ matrix.branch }}"),
    # A leg is never a merge group; its baseline is the first parent.
    ("${{ github.event.merge_group.base_sha }}", "''"),
    # The expense judge reads the push predecessor. A leg is not that push;
    # an empty predecessor keeps the expression from naming the Core event.
    ("${{ github.event.before || '' }}", "''"),
    # A leg checks out a consumer. The judge would read that checkout as the
    # Core pull request and fail the leg. The consumer's own pull requests
    # run the judge through org-ci.yml. The condition names an event that
    # never happens, so the step is skipped. A literal `if: false` is an
    # actionlint finding.
    (
        "      - name: Judge pull-request test expense\n"
        "        if: >-\n"
        "          github.event_name == 'pull_request'\n"
        "          || github.event_name == 'merge_group'\n"
        "          || github.event_name == 'push'\n"
        "          || steps.runtime.outputs.event-class == 'pull_request'\n"
        "          || steps.runtime.outputs.event-class == 'merge'\n"
        "          || steps.runtime.outputs.event-class == 'push'\n",
        "      - name: Judge pull-request test expense\n"
        "        if: github.event_name == 'canary-does-not-judge'\n",
    ),
    # RECEIPT-REUSE (AGENTS.md §76): a leg verifies a consumer's main head
    # inside a Core pull_request run; it has no pull request of its own to
    # reuse, so the reuse step never runs there and the leg always verifies.
    # The canary declares no inputs, so the `inputs.event` conjunct goes too.
    (
        "          && inputs.event == ''\n"
        "          && (github.event_name == 'pull_request'"
        " || github.event_name == 'merge_group')\n",
        "          && github.event_name == 'canary-does-not-reuse'\n",
    ),
    # RECEIPT-REUSE push (AGENTS.md §78): Core's own push caller's branch of
    # the same condition; a leg never reuses, so it goes the same way.
    (
        "          && inputs.event == 'push' && github.event_name == 'push'\n",
        "          && github.event_name == 'canary-does-not-reuse'\n",
    ),
)
TARGET_SHAPED = re.compile(
    r"github\.(repository|sha|ref|head_ref|base_ref|event\.(?!_)[a-z_.]+)\b"
)

HEADER = """\
# GENERATED by tools/promotion_canary.py render from org-ci.yml and
# central-semgrep.yml. Do not edit: change either (or the tool) and run `python3 tools/promotion_canary.py
# render` with origin/main fetched. Core's unit tests
# (tests/workflows/test_promotion_canary.py, in self-ci) fail while this file
# and org-ci.yml disagree.
#
# Core's promotion canary (AGENTS.md §40). On a Core pull request that changes
# what the required check (org-ci.yml's `analyze` job) or the nightly Semgrep
# scan (central-semgrep.yml, docs/semgrep-runs-nightly.md) runs, every
# repository declared in .l9/promotion-canary.json is checked out at its
# current main head and judged at the pull request's pins (the `head` and
# `scan` jobs) and, when the pull request changes those steps, at the base's
# pins (the `base` and `scanbase` jobs). Each is its workflow's steps verbatim
# apart from the target identity; the scan legs are the nightly sink's scan
# without its publication, so a Semgrep change is proven before promotion.
# `Promotion canary (Core)` fails only when the pull request makes a repository
# worse. Head steps digest: @@HEAD_DIGEST@@
name: Promotion canary (Core)
# One verdict per pushed head (row 22). `make pr` pushes and then edits the
# pull request's body; that `edited` run used to cancel the push run, whose
# verdict then posted a failing check for the same head. An edit that changes
# only the title or body is now a text edit: its own concurrency group (it
# never cancels the push run), no plan or legs, and a verdict job under
# another name that judges nothing, so it never posts a `Promotion canary
# (Core)` check, failing or skipped. Every other `edited` event, a base
# retarget included, is judged in full: the merge commit, and with it the
# plan, changed.
# merge_group (P0 C.2): a merge to Core main is production, so the queue's
# merged result is what is qualified. The plan diffs a merge group from its
# base_sha (every queued change together), never from the group head's parent.
on:
  pull_request:
    types: [opened, synchronize, reopened, edited]
  merge_group:
  workflow_dispatch:
permissions:
  contents: read
concurrency:
  group: core-promotion-canary-${{ github.event.pull_request.number || github.ref }}${{ (@@TEXT_EDIT@@) && '-text-edit' || '' }}
  cancel-in-progress: true
jobs:
  plan:
    name: Plan promotion canary
    if: ${{ !(@@TEXT_EDIT@@) }}
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
    outputs:
      applies: ${{ steps.plan.outputs.applies }}
      differential: ${{ steps.plan.outputs.differential }}
      base-current: ${{ steps.plan.outputs['base-current'] }}
      head-current: ${{ steps.plan.outputs['head-current'] }}
      head-digest: ${{ steps.plan.outputs['head-digest'] }}
      base-digest: ${{ steps.plan.outputs['base-digest'] }}
      matrix: ${{ steps.plan.outputs.matrix }}
      admitted: ${{ steps.plan.outputs.admitted }}
      scan: ${{ steps.plan.outputs.scan }}
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: plan
        name: Plan the canary legs
        env:
          FORCE: ${{ github.event_name == 'workflow_dispatch' && '--force' || '' }}
          L9_CANARY_BASE_SHA: ${{ github.event.merge_group.base_sha || '' }}
          L9_CANARY_TOKEN: ${{ github.token }}
          L9_CANARY_PRIVATE_TOKEN: ${{ secrets.L9_GITHUB_READ_TOKEN }}
        run: |
          set -euo pipefail
          # shellcheck disable=SC2086
          python3 -I tools/promotion_canary.py plan ${FORCE}
      - name: Upload the pull request's SDK provisioner for the admitted leg
        if: steps.plan.outputs.admitted != ''
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: @@ADMISSION_ARTIFACT@@
          path: |
            .github/actions/provision-sdk/
            .l9/sdk-compatibility.yaml
          include-hidden-files: true
          if-no-files-found: error
          retention-days: 1

"""

LEG = """\
  @@SIDE@@:
    name: Canary ${{ matrix.repository }}@@TITLE@@
    needs: @@NEEDS@@
    if: @@IF@@
    runs-on: ubuntu-24.04
    timeout-minutes: @@TIMEOUT@@
    permissions:
      contents: read
    strategy:
      fail-fast: false
      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}
    steps:
@@REFUSE@@
@@STEPS@@
      # --- canary record (not part of org-ci.yml) ---
      - name: Record the canary leg
        if: always()
        env:
          SIDE: @@SIDE@@
          DIGEST: @@DIGEST@@
          JOB_STATUS: ${{ job.status }}
          AGGREGATE_STATUS: ${{ steps.aggregate.outputs.status }}
          REPOSITORY_VERIFY: ${{ steps.repository_verify.outputs.status }}
          # org-ci.yml's own checks beside analyze (Biome): job=result pairs.
          INDEPENDENT: "@@INDEPENDENT@@"
          MATRIX_ID: canary-@@SIDE@@-${{ matrix.slug }}
          SLUG: ${{ matrix.slug }}
          REPOSITORY: ${{ matrix.repository }}
          REVISION: ${{ matrix.revision }}
        run: |
          set -euo pipefail
          mkdir -p "${RUNNER_TEMP}/promotion-canary"
          python3 -I - <<'PY'
          import json
          import os
          from pathlib import Path

          env = os.environ
          blocking = set()
          runtime = Path(".l9/runtime", env["MATRIX_ID"])
          for path in sorted(runtime.rglob("gate-result.json")):
              try:
                  result = json.loads(path.read_text(encoding="utf-8"))
                  blocking.update(result["blocking_finding_ids"])
              except (OSError, ValueError, KeyError, TypeError):
                  pass
          verify = env.get("REPOSITORY_VERIFY", "")
          aggregate = env.get("AGGREGATE_STATUS", "")
          if env["JOB_STATUS"] == "cancelled":
              # Superseded by a newer run, or over the leg's time limit.
              status = "cancelled"
          elif aggregate == "incomplete":
              # Before the job status: an advisory (nightly) scan that could
              # not conclude ends its job green.
              status = "incomplete"
          elif env["JOB_STATUS"] == "success" and aggregate == "fail":
              # An advisory run whose findings did not fail the job.
              status = "findings"
          elif env["JOB_STATUS"] == "success":
              status = "pass"
          elif verify not in ("", "pass", "not_applicable"):
              status = "verification"
          elif aggregate == "fail":
              status = "findings"
          elif aggregate == "pass" and verify in ("pass", "not_applicable"):
              # Verified and analysed, then a later gate step failed.
              status = "enforcement"
          else:
              # The job failed before any verdict: infrastructure, not the
              # repository.
              status = "error"
          independent = dict(
              item.split("=", 1) for item in env.get("INDEPENDENT", "").split(",") if "=" in item
          )
          if any(result == "cancelled" for result in independent.values()):
              status = "cancelled"
          elif status == "pass" and any(r != "success" for r in independent.values()):
              # A check of its own (Biome) failed while analyze passed.
              status = "checks"
          record = {
              "schema": "l9.promotion-canary-leg/v2",
              "side": env["SIDE"],
              "digest": env["DIGEST"],
              "repository": env["REPOSITORY"],
              "revision": env["REVISION"],
              # Not judged: what the leg's reuse key needs (canary_reuse.py).
              "core_revision": env.get("GITHUB_SHA", ""),
              "runner_image": "/".join(
                  env.get(name, "") for name in ("ImageOS", "ImageVersion")
              ).strip("/"),
              "status": status,
              "job_status": env["JOB_STATUS"],
              "aggregate": aggregate,
              "repository_verification": verify,
              "independent_checks": independent,
              "blocking_finding_ids": sorted(blocking),
          }
          name = env["SIDE"] + "-" + env["SLUG"] + ".json"
          path = Path(env["RUNNER_TEMP"], "promotion-canary", name)
          path.write_text(json.dumps(record, indent=2) + "\\n", encoding="utf-8")
          print(json.dumps(record))
          PY

      - name: Upload the canary leg record
        if: always()
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: promotion-canary-@@SIDE@@-${{ matrix.slug }}
          path: ${{ runner.temp }}/promotion-canary/@@SIDE@@-${{ matrix.slug }}.json
          # A leg that cannot write its record fails its job, and the verdict
          # then finds no record and blocks.
          if-no-files-found: error
          retention-days: 14

"""

ADMITTED_IF = (
    "needs.plan.outputs.applies == 'true' && needs.plan.outputs['head-current'] "
    "== 'true' && needs.plan.outputs.admitted != ''"
)
HEAD_IF = (
    "needs.plan.outputs.applies == 'true' && needs.plan.outputs['head-current'] "
    "== 'true'"
)
BASE_IF = (
    "needs.plan.outputs.applies == 'true' && needs.plan.outputs.differential == "
    "'true' && needs.plan.outputs['base-current'] == 'true'"
)

# A reusable job org-ci.yml runs ahead of `analyze` is a sibling job of each
# leg, as it is a sibling of `analyze` in org-ci.yml: its own steps fail its own
# job, never the leg's, and nothing in the canary sets continue-on-error. A
# matrix job's `needs.<job>.result` folds every repository's leg into one, so
# each sibling hands its own leg its result as an artifact named by side, job
# and slug. The leg reads it as `steps.<job>__result.outputs.result`, which
# stands for org-ci.yml's `needs.<job>.result`; a missing result reads as
# failure, never as success.
SIBLING = """\
  @@JOB@@:
    name: Canary ${{ matrix.repository }} @@NAME@@ job@@TITLE@@
    needs: plan
    if: @@IF@@
    runs-on: ubuntu-24.04
    timeout-minutes: @@TIMEOUT@@
    permissions:
      contents: read
    strategy:
      fail-fast: false
      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}
    steps:
@@REFUSE@@
@@STEPS@@
      - name: Record the @@NAME@@ job result
        if: always()
        env:
          JOB_STATUS: ${{ job.status }}
        run: |
          set -euo pipefail
          mkdir -p "${RUNNER_TEMP}/canary-job"
          printf '%s\\n' "${JOB_STATUS}" > "${RUNNER_TEMP}/canary-job/@@NAME@@.result"
      - name: Upload the @@NAME@@ job result
        if: always()
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: canary-job-@@SIDE@@-@@NAME@@-${{ matrix.slug }}
          path: ${{ runner.temp }}/canary-job/@@NAME@@.result
          if-no-files-found: error
          retention-days: 1

"""

SIBLING_RESULT = """\
      # --- the @@NAME@@ job's result for this repository (not part of org-ci.yml) ---
      - name: Download the @@NAME@@ job result
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          # A pattern, not a name: a missing result downloads nothing (a name
          # would fail the step), and the next step reads nothing as failure.
          pattern: canary-job-@@SIDE@@-@@NAME@@-${{ matrix.slug }}
          path: ${{ runner.temp }}/canary-job
          merge-multiple: true
      - name: Result of the @@NAME@@ job
        id: @@NAME@@__result
        run: |
          set -euo pipefail
          file="${RUNNER_TEMP}/canary-job/@@NAME@@.result"
          result=""
          if [ -f "${file}" ]; then
            result="$(tr -d '[:space:]' < "${file}")"
          fi
          case "${result}" in
            success|failure|cancelled) ;;
            *) result=failure ;;
          esac
          echo "@@NAME@@ job: ${result}"
          echo "result=${result}" >> "$GITHUB_OUTPUT"
"""

VERDICT = """\
  verdict:
    name: ${{ (@@TEXT_EDIT@@) && 'Promotion canary (text edit, no verdict)' || 'Promotion canary (Core)' }}
    needs: [plan, head, scan, admitted, base, scanbase]
    # Runs whatever the plan and legs concluded, a cancelled run included (a
    # job skipped by `if:` reports success on a required check, so the verdict
    # decides itself). It is the only gate: a leg is red exactly when its own
    # org-ci run is red, and the verdict judges that against the base pins. A
    # leg job that was cancelled or did not run when planned is incomplete
    # and blocks. One exception (CICV-M128): on a pull request whose head has
    # since moved, legs cancelled by the newer push's concurrency group are
    # superseded, not failed; the newer run's verdict is the check that counts.
    # The head is read over git (refs/pull/<n>/head), never guessed.
    if: ${{ always() }}
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.2.0
        with:
          persist-credentials: false
      - name: Download the canary leg records
        if: needs.plan.outputs.applies == 'true'
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          pattern: promotion-canary-*
          path: ${{ runner.temp }}/promotion-canary
          merge-multiple: true
      - name: Judge the canary
        env:
          L9_CANARY_PLAN_RESULT: ${{ needs.plan.result }}
          L9_CANARY_TEXT_EDIT: ${{ @@TEXT_EDIT@@ }}
          L9_CANARY_APPLIES: ${{ needs.plan.outputs.applies }}
          L9_CANARY_DIFFERENTIAL: ${{ needs.plan.outputs.differential }}
          L9_CANARY_BASE_CURRENT: ${{ needs.plan.outputs['base-current'] }}
          L9_CANARY_HEAD_CURRENT: ${{ needs.plan.outputs['head-current'] }}
          L9_CANARY_HEAD_DIGEST: ${{ needs.plan.outputs['head-digest'] }}
          L9_CANARY_BASE_DIGEST: ${{ needs.plan.outputs['base-digest'] }}
          L9_CANARY_MATRIX: ${{ needs.plan.outputs.matrix }}
          L9_CANARY_ADMITTED: ${{ needs.plan.outputs.admitted }}
          L9_CANARY_SCAN: ${{ needs.plan.outputs.scan }}
          L9_CANARY_RECORDS: ${{ runner.temp }}/promotion-canary
          L9_CANARY_HEAD_RESULT: ${{ needs.head.result }}
          L9_CANARY_BASE_RESULT: ${{ needs.base.result }}
          L9_CANARY_SCAN_RESULT: ${{ needs.scan.result }}
          L9_CANARY_SCANBASE_RESULT: ${{ needs.scanbase.result }}
          L9_CANARY_ADMITTED_RESULT: ${{ needs.admitted.result }}
          L9_CANARY_EVENT: ${{ github.event_name }}
          L9_CANARY_REPOSITORY: ${{ github.repository }}
          L9_CANARY_PULL: ${{ github.event.pull_request.number }}
          L9_CANARY_RUN_HEAD_SHA: ${{ github.event.pull_request.head.sha }}
          L9_CANARY_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          python3 -I tools/promotion_canary.py verdict
"""


# An `edited` event that changed only the title or body. Identified by what
# it changed, not by the absence of a base change alone, so an edit GitHub
# describes in any other shape is judged in full.
TEXT_EDIT = (
    "github.event.action == 'edited' && github.event.changes.base == null"
    " && (github.event.changes.title != null || github.event.changes.body != null)"
)


class CanaryError(Exception):
    """Invalid input, declaration or org-ci.yml shape (exit 2)."""


# --- compact form (AGENTS.md §62) -------------------------------------------
# GitHub refuses a workflow file over 512,000 bytes. The legs repeat most of
# their steps: each side's sibling jobs share the CI-CLASS step, and the head
# and base sides share every step a pull request does not change. A repeated
# step is written once with an anchor and aliased after that; the alias is the
# same YAML node, so nothing a runner executes changes.
STEPS_KEY = "    steps:\n"
STEP_START = "      - "
STEP_NAME = re.compile(r"c[0-9a-f]{12}")
ANCHOR_LINE = re.compile(r"^ {6}- &(c[0-9a-f]{12})\n$")
ALIAS_LINE = re.compile(r"^ {6}- \*(c[0-9a-f]{12})\n$")
#: A shorter repeat is left as it is: its alias would save almost nothing.
MIN_ALIASED_STEP = 64
#: A step carrying the SDK revision fallback holds a mirror that
#: tools/render_sdk_pins.py rewrites by line; it stays literal, so an advance
#: never moves a mirror line or rewrites another leg's step through an anchor.
LITERAL_STEP = "['sdk-revision'] || '"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _step_end(lines: list[str], body: int) -> int:
    """The end of a step whose continuation starts at ``body``: before the next
    line indented six spaces or less, trailing blank lines left out."""
    end = body
    while end < len(lines) and not (lines[end].strip() and _indent(lines[end]) <= 6):
        end += 1
    while end > body and not lines[end - 1].strip():
        end -= 1
    return end


def _step_spans(lines: list[str]) -> list[tuple[int, int]]:
    """``(first, end)`` line ranges of every step in a job's ``steps:`` list.

    A step runs from its ``      - `` line to the last non-blank line before
    the next line indented six spaces or less; blank lines and comments
    between steps belong to no step."""
    spans: list[tuple[int, int]] = []
    index = 0
    in_steps = False
    while index < len(lines):
        line = lines[index]
        if line == STEPS_KEY:
            in_steps = True
        elif line.strip() and _indent(line) <= 4:
            in_steps = False
        if in_steps and line.startswith(STEP_START):
            end = _step_end(lines, index + 1)
            spans.append((index, end))
            index = end
        else:
            index += 1
    return spans


def _step_digest(block: str) -> str:
    return "c" + hashlib.sha256(block.encode("utf-8")).hexdigest()[:12]


def _aliasable(block: str, count: int) -> bool:
    first = block.split("\n", 1)[0][len(STEP_START) :]
    return (
        count > 1
        and len(block) >= MIN_ALIASED_STEP
        and LITERAL_STEP not in block
        and bool(first)
        and not first.startswith(("#", "&", "*", "-"))
    )


def _alias_names(blocks: list[str]) -> dict[str, str]:
    """Each repeated step's alias, named by its digest."""
    counts: dict[str, int] = {}
    for block in blocks:
        counts[block] = counts.get(block, 0) + 1
    names: dict[str, str] = {}
    for block, count in counts.items():
        if not _aliasable(block, count):
            continue
        name = _step_digest(block)
        if name in names.values():
            raise CanaryError(f"two different steps share the alias {name}")
        names[block] = name
    return names


def _write_step(block: str, alias: str | None, seen: set[str]) -> str:
    if alias is None:
        return block
    if alias in seen:
        return f"{STEP_START}*{alias}\n"
    seen.add(alias)
    return f"{STEP_START}&{alias}\n        " + block[len(STEP_START) :]


def compact(text: str) -> str:
    """The committed form of an expanded workflow: every step that repeats an
    earlier one byte for byte becomes an alias of it. ``expand`` inverts it."""
    if ANCHOR_LINE.search(text) or "\n      - *" in text:
        raise CanaryError("compact() takes an expanded workflow")
    lines = text.splitlines(keepends=True)
    spans = _step_spans(lines)
    blocks = ["".join(lines[a:b]) for a, b in spans]
    names = _alias_names(blocks)
    out: list[str] = []
    seen: set[str] = set()
    cursor = 0
    for (a, b), block in zip(spans, blocks, strict=True):
        out.extend(lines[cursor:a])
        out.append(_write_step(block, names.get(block), seen))
        cursor = b
    out.extend(lines[cursor:])
    result = "".join(out)
    if expand(result) != text:
        raise CanaryError("the compact canary does not expand to its render")
    return result


def _anchored_step(lines: list[str], index: int, name: str) -> tuple[str, int]:
    """The step an anchor line at ``index`` carries, and the line after it."""
    if index + 1 >= len(lines):
        raise CanaryError(f"{CANARY}: anchor {name} carries no step")
    first = lines[index + 1]
    if not first.startswith("        ") or first[8:9] in ("", " ", "\n"):
        raise CanaryError(f"{CANARY}: anchor {name} carries no step")
    end = _step_end(lines, index + 2)
    # A hand-edited anchor expands to what it now says; the re-render names it
    # by its digest, so `render --check` reports the line.
    return STEP_START + first[8:] + "".join(lines[index + 2 : end]), end


def expand(text: str) -> str:
    """The expanded workflow a compact one stands for, byte for byte. An
    expanded workflow is returned unchanged."""
    lines = text.splitlines(keepends=True)
    anchors: dict[str, str] = {}
    out: list[str] = []
    index = 0
    while index < len(lines):
        anchor = ANCHOR_LINE.match(lines[index])
        alias = ALIAS_LINE.match(lines[index])
        if anchor:
            name = anchor.group(1)
            if name in anchors:
                raise CanaryError(f"{CANARY}: anchor {name} is defined twice")
            anchors[name], index = _anchored_step(lines, index, name)
            out.append(anchors[name])
        elif alias:
            if alias.group(1) not in anchors:
                raise CanaryError(
                    f"{CANARY}: alias {alias.group(1)} has no earlier anchor"
                )
            out.append(anchors[alias.group(1)])
            index += 1
        else:
            out.append(lines[index])
            index += 1
    return "".join(out)


def _fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace(f"@@{key}@@", value)
    if "@@" in template:
        raise CanaryError("internal: an unfilled template placeholder remains")
    return template


# --- render ---------------------------------------------------------------


def analyze_steps(text: str) -> str:
    """The ``analyze`` job's ``steps:`` block of org-ci.yml, verbatim."""
    lines = text.splitlines(keepends=True)
    try:
        start = lines.index("  analyze:\n")
    except ValueError as error:
        raise CanaryError("org-ci.yml has no top-level `analyze` job") from error
    try:
        steps = next(i for i in range(start, len(lines)) if lines[i] == STEPS_KEY)
    except StopIteration as error:
        raise CanaryError("the analyze job has no `steps:` block") from error
    end = next(
        (i for i in range(steps + 1, len(lines)) if re.match(r"^ {2}\S", lines[i])),
        len(lines),
    )
    body = "".join(lines[steps + 1 : end]).rstrip("\n") + "\n"
    if not body.strip():
        raise CanaryError("the analyze job's steps are empty")
    return body


def jobs_section(org_ci: str) -> str:
    """org-ci.yml from its ``jobs:`` line on: everything the run executes."""
    index = org_ci.find("\njobs:\n")
    if index < 0:
        raise CanaryError("org-ci.yml has no top-level `jobs:`")
    return org_ci[index + 1 :]


def steps_digest(org_ci: str, scan: str = "") -> str:
    """sha256 of org-ci.yml's jobs and, when given, the scan's: what the legs run."""
    text = jobs_section(org_ci) + (jobs_section(scan) if scan else "")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def job_blocks(org_ci: str) -> dict[str, str]:
    """Each top-level job of org-ci.yml, by name, as its verbatim text."""
    lines = jobs_section(org_ci).splitlines(keepends=True)[1:]
    blocks: dict[str, list[str]] = {}
    current = ""
    for line in lines:
        match = JOB_NAME.match(line)
        if match:
            current = match.group(1)
            blocks[current] = []
        elif current:
            blocks[current].append(line)
        elif line.strip() and not line.lstrip().startswith("#"):
            raise CanaryError(f"org-ci.yml jobs: unexpected line {line.strip()!r}")
    return {name: "".join(body) for name, body in blocks.items()}


def _job_key(name: str, stripped: str) -> tuple[str, str]:
    """(key, value) of a job-level line; only uses, if and with are supported."""
    key, _, value = stripped.partition(":")
    if key not in ("uses", "if", "with"):
        raise CanaryError(
            f"org-ci.yml job {name!r}: {key!r} is not supported by the canary"
        )
    return key, value.strip()


def _reusable_call(name: str, body: str) -> tuple[str, dict[str, str]]:
    """(uses, with-values) of one non-analyze org-ci job; anything else refused."""
    uses = ""
    values: dict[str, str] = {}
    section = ""
    lines = [line for line in body.splitlines() if line.strip()]
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if line.startswith("    ") and not line.startswith("     "):
            section, value = _job_key(name, stripped)
            uses = value if section == "uses" else uses
        elif section == "with" and line.startswith("      "):
            key, _, value = stripped.partition(":")
            values[key.strip()] = value.strip().strip("'\"")
        elif section != "if":
            raise CanaryError(f"org-ci.yml job {name!r}: unexpected {stripped!r}")
    return uses, values


def reusable_jobs(org_ci: str) -> list[tuple[str, str, str, dict[str, str]]]:
    """(job, workflow path, pinned sha, with-values) for every non-analyze job.

    A job other than ``analyze`` must call a Core reusable workflow at a full
    sha, optionally with ``with:`` values and an ``if:``; anything else (steps,
    needs, secrets, a matrix) is refused rather than left out of the canary.
    """
    out = []
    for name, body in job_blocks(org_ci).items():
        if name == "analyze" or _is_step_job(body):
            continue
        uses, values = _reusable_call(name, body)
        match = REUSABLE.match(uses)
        if not match:
            raise CanaryError(
                f"org-ci.yml job {name!r} must call a Core reusable workflow at a "
                f"full sha (got {uses!r})"
            )
        out.append((name, match.group(1), match.group(2), values))
    return out


def _is_step_job(body: str) -> bool:
    """A job with its own block of steps (not a reusable-workflow call)."""
    return bool(re.search(r"(?m)^ {4}steps:\n {6}- ", body))


def step_jobs(org_ci: str) -> list[tuple[str, str]]:
    """(job, body) for every non-analyze job that runs its own steps.

    Such a job (`Biome`, its own required check) is a sibling of analyze in
    org-ci.yml that analyze does not enforce: each leg runs it as a sibling job
    and folds its result into the leg record, so a check that turns red at the
    pull request's pins is a regression like any other.
    """
    return [
        (name, body)
        for name, body in job_blocks(org_ci).items()
        if name != "analyze" and _is_step_job(body)
    ]


def _inputs(workflow: str) -> dict[str, str]:
    """``workflow_call`` input defaults of a reusable workflow (strings)."""
    lines = workflow.splitlines()
    try:
        start = lines.index("  workflow_call:")
        start = lines.index("    inputs:", start)
    except ValueError:
        return {}
    defaults: dict[str, str] = {}
    name = ""
    for line in lines[start + 1 :]:
        if line and not line.startswith("      "):
            break
        if (
            line.startswith("      ")
            and not line.startswith("       ")
            and line.endswith(":")
        ):
            name = line.strip()[:-1]
            defaults[name] = ""
        elif name and line.strip().startswith("default:"):
            defaults[name] = line.strip()[len("default:") :].strip().strip("'\"")
    return defaults


def _single_job(workflow: str, what: str) -> tuple[str, str, int]:
    """(steps block, default working directory, timeout) of a one-job workflow."""
    blocks = job_blocks(workflow)
    if len(blocks) != 1:
        raise CanaryError(f"{what}: the canary inlines one-job workflows only")
    (body,) = blocks.values()
    for key in ("strategy:", "services:", "container:", "needs:", "outputs:"):
        if re.search(rf"(?m)^ {{4}}{key}", body):
            raise CanaryError(f"{what}: job-level {key[:-1]} is not supported")
    lines = body.splitlines(keepends=True)
    try:
        steps = lines.index(STEPS_KEY)
    except ValueError as error:
        raise CanaryError(f"{what}: the job has no steps") from error
    directory = re.search(r"(?m)^ {8}working-directory: (.+)$", "".join(lines[:steps]))
    timeout = re.search(r"(?m)^ {4}timeout-minutes: (\d+)$", body)
    return (
        "".join(lines[steps + 1 :]).rstrip("\n") + "\n",
        directory.group(1).strip() if directory else ".",
        int(timeout.group(1)) if timeout else 360,
    )


def _expression_value(value: str) -> str:
    if value in ("true", "false") or re.fullmatch(r"-?\d+", value):
        return value
    return "'" + value.replace("'", "''") + "'"


CHECKOUT_IDENTITY = (
    "          repository: ${{ matrix.repository }}\n"
    "          ref: ${{ matrix.revision }}\n"
    "          token: ${{ matrix.private && secrets.L9_GITHUB_READ_TOKEN"
    " || github.token }}\n"
)
INPUT_EXPRESSION = re.compile(r"\$\{\{\s*inputs\.([a-z0-9-]+)\s*\}\}")
INPUT_BARE = re.compile(r"\binputs\.([a-z0-9-]+)\b")
NOT_RETARGETED = re.compile(r"\b(inputs|needs)\.|\bsecrets\.(?!L9_GITHUB_READ_TOKEN\b)")


# `${{ inputs.NAME || DEFAULT }}` where DEFAULT is a quoted string or a number.
INPUT_DEFAULT = re.compile(
    r"\$\{\{\s*inputs\.([a-z0-9-]+)\s*\|\|\s*('(?:[^']|'')*'|-?\d+(?:\.\d+)?)\s*\}\}"
)


def undeclared_defaults(text: str, declared: frozenset[str] = frozenset()) -> str:
    """Write each undeclared ``inputs.NAME || DEFAULT`` as DEFAULT.

    A step inlined into a workflow that does not declare the input it reads
    always gets the default at run time; written out, the rendered workflow
    reads no undefined property (actionlint's expression check). The value
    is a quoted YAML string, so an empty default stays an empty string.
    """

    def value(match: re.Match[str]) -> str:
        if match.group(1) in declared:
            return match.group(0)
        literal = match.group(2)
        if literal.startswith("'"):
            literal = literal[1:-1].replace("''", "'")
        return json.dumps(literal)

    return INPUT_DEFAULT.sub(value, text)


RECORD_STEP = "      - name: Record the canary leg\n"


def _step_ids(steps: str) -> set[str]:
    return set(re.findall(r"(?m)^ {6,8}(?:- )?id: ([A-Za-z0-9_-]+)$", steps))


def _substitute(text: str, inputs: dict[str, str], what: str) -> str:
    """Resolve ``inputs.*`` and the event identity for a push of the head."""

    def value(match: re.Match[str], expression: bool) -> str:
        key = match.group(1)
        if key not in inputs:
            raise CanaryError(f"{what}: input {key!r} has no value")
        return _expression_value(inputs[key]) if expression else inputs[key] or "''"

    text = INPUT_EXPRESSION.sub(lambda m: value(m, False), text)
    text = INPUT_BARE.sub(lambda m: value(m, True), text)
    # A main head has no pull request range: describe a push of that commit.
    text = text.replace("${{ github.event_name }}", "push")
    text = re.sub(r"\$\{\{\s*github\.event\.[a-z_.]+\s*\}\}", "''", text)
    text = text.replace("${{ github.sha }}", MATRIX_REVISION)
    # A job that checks out by hand reads the repository with the leg's token.
    text = text.replace(
        "TOKEN: ${{ github.token }}",
        "TOKEN: ${{ matrix.private && secrets.L9_GITHUB_READ_TOKEN || github.token }}",
    )
    return text.replace("${{ github.repository }}", "${{ matrix.repository }}")


def _isolate_step(item: str, name: str, number: int, directory: str) -> tuple[str, str]:
    """(step text, step id): prefixed id, working directory, and a checkout
    retargeted to the evaluated repository. No continue-on-error: the step runs
    in the job's own sibling job, so a failure fails that job only."""
    # The id is either on its own line or the step's first key (`- id: x`).
    own = re.search(r"(?m)^( {6}- | {8})id: ([A-Za-z0-9_-]+)$", item)
    step_id = f"{name}__{own.group(2) if own else f's{number}'}"
    if own:
        item = item.replace(own.group(0), f"{own.group(1)}id: {step_id}", 1)
    first, _, rest = item.partition("\n")
    extra = "" if own else f"        id: {step_id}\n"
    runs_here = re.search(r"(?m)^ {8}run:", item) and not re.search(
        r"(?m)^ {8}working-directory:", item
    )
    if runs_here and directory != ".":
        extra += f"        working-directory: {directory}\n"
    item = first + "\n" + extra + rest
    if re.search(
        r"(?m)^ {6}- uses: actions/checkout@|^ {8}uses: actions/checkout@", item
    ):
        if re.search(r"(?m)^ {8}with:$", item):
            item = re.sub(
                r"(?m)^( {8}with:\n)",
                lambda m: m.group(1) + CHECKOUT_IDENTITY,
                item,
                count=1,
            )
        else:
            item = item.rstrip("\n") + "\n        with:\n" + CHECKOUT_IDENTITY
    return (item if item.endswith("\n") else item + "\n"), step_id


def inline_job(name: str, workflow: str, values: dict[str, str], what: str) -> str:
    """A reusable workflow's job as the steps of its canary sibling job,
    retargeted and isolated."""
    steps, directory, _ = _single_job(workflow, what)
    inputs = {**_inputs(workflow), **values}
    directory = _substitute(directory, inputs, what)
    steps = _substitute(steps, inputs, what)
    items = [item for item in re.split(r"(?m)^(?= {6}- )", steps) if item.strip()]
    isolated = [
        _isolate_step(item, name, number, directory)
        for number, item in enumerate(items)
    ]
    ids = [step_id for _, step_id in isolated]
    body = "".join(text for text, _ in isolated)
    for step in ids:
        bare_id = step.split("__", 1)[1]
        body = re.sub(rf"\bsteps\.{re.escape(bare_id)}\.", f"steps.{step}.", body)
    left = [
        line.strip()
        for line in body.splitlines()
        if not line.lstrip().startswith("#")
        and (TARGET_SHAPED.search(line) or NOT_RETARGETED.search(line))
    ]
    if left:
        raise CanaryError(f"{what}: references the canary cannot retarget: {left}")
    return body


Provider = Any  # Callable[[str, str, str, dict[str, str]], str]


def git_provider(root: Path) -> Provider:
    """Inline a reusable job from the workflow at its pinned sha (needs history)."""

    def provide(name: str, path: str, sha: str, values: dict[str, str]) -> str:
        if not SHA.match(sha) or not re.fullmatch(
            r"\.github/workflows/[A-Za-z0-9._-]+\.ya?ml", path
        ):
            raise CanaryError(f"invalid reusable workflow reference {path}@{sha}")
        workflow = _git(root, "show", f"{sha}:{path}")
        return inline_job(name, workflow, values, f"{path}@{sha}")

    return provide


def embedded_provider(workflow: str) -> Provider:
    """Inline a reusable job from the blocks a committed workflow carries."""
    workflow = expand(workflow)

    def provide(name: str, path: str, sha: str, values: dict[str, str]) -> str:
        key = f"{name} {path}@{sha}"
        begin = INLINE_BEGIN.format(key=key)
        start = workflow.find(begin)
        end = workflow.find(INLINE_END.format(key=key), start)
        if start < 0 or end < 0:
            raise CanaryError(f"{CANARY} carries no inlined {key}; run render")
        return workflow[start + len(begin) : end]

    return provide


def retarget(steps: str, side: str = "head") -> str:
    """Replace the target identity; refuse anything target-shaped that is left."""
    for old, new in REPLACEMENTS:
        if old not in steps:
            raise CanaryError(f"org-ci.yml no longer contains {old!r}; update the tool")
        steps = steps.replace(old, new.replace("@@SIDE@@", side))
    for old, new in OPTIONAL_REPLACEMENTS:
        steps = steps.replace(old, new)
    left = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(steps.splitlines(), 1)
        if not line.lstrip().startswith("#") and TARGET_SHAPED.search(line)
    ]
    if left:
        raise CanaryError(
            "target-shaped references the canary cannot retarget: " + "; ".join(left)
        )
    return steps


def _action_inputs(action: str) -> dict[str, str]:
    """The provision-sdk action's inputs and their defaults ("" when none)."""
    section = re.search(r"^inputs:\n((?:(?: {2}[^\n]*)?\n)*)", action, re.M)
    if not section:
        raise CanaryError(f"{PROVISION_ACTION} declares no inputs")
    inputs: dict[str, str] = {}
    name = ""
    for line in section.group(1).splitlines():
        if match := re.fullmatch(r" {2}([a-z][a-z0-9-]*):", line):
            name = match.group(1)
            inputs[name] = ""
        elif name and (match := re.fullmatch(r" {4}default: (.*)", line)):
            inputs[name] = match.group(1).strip().strip('"')
    return inputs


def _composite_steps(action: str) -> list[str]:
    """The provision-sdk action's composite steps, each as its own text."""
    if not re.search(r"^runs:\n {2}using: composite\n {2}steps:\n", action, re.M):
        raise CanaryError(f"{PROVISION_ACTION} is not a composite action")
    body = action.split("  steps:\n", 1)[1]
    steps = re.split(r"^(?= {4}- )", body, flags=re.M)
    return [step for step in steps if step.strip()]


def _sdk_step(analyze: str) -> tuple[str, str, dict[str, str]]:
    """org-ci.yml's provision-sdk step: its text, its `if:` and its `with:`."""
    found = SDK_STEP.findall(analyze)
    if len(found) != 1:
        raise CanaryError("org-ci.yml analyze must hold exactly one `id: sdk` step")
    step = found[0]
    if "/.github/actions/provision-sdk@" not in step:
        raise CanaryError("org-ci.yml's `id: sdk` step no longer runs provision-sdk")
    condition = re.search(r"^ {8}if: (.+)$", step, re.M)
    values = re.findall(
        r"^ {10}([a-z][a-z0-9-]*): (.+)$", step.split("with:\n", 1)[1], re.M
    )
    return step, condition.group(1) if condition else "", dict(values)


def _check_outputs(action: str) -> None:
    """Refuse a provision-sdk whose outputs are not its `provision` step's."""
    section = re.search(r"^outputs:\n((?: {2}[^\n]*\n)*)", action, re.M)
    outputs = re.findall(
        r"^ {2}([a-z][a-z0-9-]*):\n(?: {4}(?!value:)[^\n]*\n)* {4}value: (.+)$",
        section.group(1) if section else "",
        re.M,
    )
    if not outputs or any(
        value != f"${{{{ steps.provision.outputs.{name} }}}}" for name, value in outputs
    ):
        raise CanaryError(
            "provision-sdk's outputs must map one-to-one onto its `provision` step"
        )


def _inline_composite(item: str, inputs: dict[str, str], guard: str) -> str:
    """One composite step as a job step of the admitted leg."""
    text = item.replace(
        "${{ github.action_path }}", f"{ADMITTED_CORE}/.github/actions/provision-sdk"
    )
    for name, value in inputs.items():
        text = text.replace(f"${{{{ inputs.{name} }}}}", value)
    if re.search(r"\binputs\.", text):
        raise CanaryError("provision-sdk reads an input the canary cannot map")
    text = re.sub(r"^ {4}- id: provision$", "    - id: sdk", text, flags=re.M)
    lines = ["  " + line if line else line for line in text.splitlines()]
    if guard:
        lines.insert(1, guard)
    return "\n".join(lines).rstrip("\n") + "\n"


def admit(analyze: str, action: str) -> str:
    """The analyze steps with the provision-sdk step run from the pull request.

    The pinned provision-sdk refuses a revision its own compatibility manifest
    does not admit, so the admitted leg runs the pull request's provision-sdk:
    the plan uploads it with that manifest, this leg downloads it outside the
    workspace and runs its composite steps inline, with `sdk-revision` set to
    the revision the pull request admits. Everything else is the head leg.
    """
    step, condition, values = _sdk_step(analyze)
    inputs = _action_inputs(action)
    unknown = sorted(set(values) - set(inputs))
    if unknown:
        raise CanaryError(f"provision-sdk has no input(s) {unknown}")
    inputs.update(values)
    inputs["sdk-revision"] = "${{ needs.plan.outputs.admitted }}"
    _check_outputs(action)
    guard = f"        if: {condition}" if condition else ""
    replaced = (
        "      # --- admitted SDK revision: provision-sdk from the pull request ---\n"
        "      - name: Download the pull request's SDK provisioner\n"
        + (guard + "\n" if guard else "")
        + "        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0\n"
        "        with:\n"
        f"          name: {ADMISSION_ARTIFACT}\n"
        f"          path: {ADMITTED_CORE}\n"
    )
    for item in _composite_steps(action):
        replaced += _inline_composite(item, inputs, guard)
    if "      - id: sdk\n" not in replaced:
        raise CanaryError("provision-sdk has no `provision` step")
    return analyze.replace(step, replaced + "\n")


def leg_job(
    side: str,
    org_ci: str,
    provider: Provider,
    admission: str = "",
    digest: str = "",
    nightly: bool = False,
) -> str:
    """One leg: a sibling job per reusable job of the source workflow (org-ci.yml
    or the scan), then its ``analyze`` (which reads each sibling's result for its
    repository), plus the record. Each job refuses a target that is not proven
    public before anything else (tools/target_visibility.py). ``digest`` is what the leg records as the steps
    it ran: both families' digest, so one plan judges them together."""
    titles = {
        "base": " (base pins)",
        "admitted": " (admitted SDK, nightly scan)",
        SCAN_SIDE: " (nightly scan)",
        SCAN_BASE_SIDE: " (nightly scan, base pins)",
    }
    conditions = {"base": BASE_IF, SCAN_BASE_SIDE: BASE_IF, "admitted": ADMITTED_IF}
    title = titles.get(side, "")
    condition = conditions.get(side, HEAD_IF)
    siblings = ""
    results = ""
    needs = ["plan"]
    analyze = retarget(analyze_steps(org_ci), side)
    if nightly:
        if analyze.count(EVENT_LINE) != 1:
            raise CanaryError(
                f"the scan's steps no longer contain {EVENT_LINE.strip()!r} once"
            )
        analyze = analyze.replace(EVENT_LINE, NIGHTLY_EVENT_LINE)
    for name, path, sha, values in reusable_jobs(org_ci):
        key = f"{name} {path}@{sha}"
        block = provider(name, path, sha, values)
        job = f"{side}__{name}"
        needs.append(job)
        siblings += _fill(
            SIBLING,
            JOB=job,
            NAME=name,
            SIDE=side,
            TITLE=title,
            IF=condition,
            TIMEOUT=str(SIBLING_TIMEOUT),
            REFUSE=target_visibility.LEG_STEP.rstrip("\n"),
            STEPS=(
                INLINE_BEGIN.format(key=key) + block + INLINE_END.format(key=key)
            ).rstrip("\n"),
        )
        results += _fill(SIBLING_RESULT, NAME=name, SIDE=side)
        pattern = rf"\$\{{\{{\s*needs\.{re.escape(name)}\.result\s*\}}\}}"
        analyze = re.sub(
            pattern, f"${{{{ steps.{name}__result.outputs.result }}}}", analyze
        )
    independent = []
    for name, body in step_jobs(org_ci):
        key = f"{name} org-ci.yml"
        workflow = "on:\n  workflow_call:\njobs:\n  " + name + ":\n" + body
        block = inline_job(name, workflow, {}, f"org-ci.yml job {name!r}")
        job = f"{side}__{name}"
        needs.append(job)
        siblings += _fill(
            SIBLING,
            JOB=job,
            NAME=name,
            SIDE=side,
            TITLE=title,
            IF=condition,
            TIMEOUT=str(SIBLING_TIMEOUT),
            REFUSE=target_visibility.LEG_STEP.rstrip("\n"),
            STEPS=(
                INLINE_BEGIN.format(key=key) + block + INLINE_END.format(key=key)
            ).rstrip("\n"),
        )
        results += _fill(SIBLING_RESULT, NAME=name, SIDE=side)
        independent.append(f"{name}=${{{{ steps.{name}__result.outputs.result }}}}")
    if re.search(r"\bneeds\.", analyze):
        raise CanaryError(
            "org-ci.yml analyze reads a `needs.` value the canary cannot map"
        )
    if side == "admitted":
        analyze = admit(analyze, admission)
    # The canary declares no inputs: an inlined step reads each one's default.
    analyze = undeclared_defaults(analyze)
    if len(needs) > 1:
        # org-ci.yml runs analyze whatever its sibling jobs concluded, then
        # enforces their results; a skipped leg would read as passing.
        needs_text = "[" + ", ".join(needs) + "]"
        condition = f"${{{{ !cancelled() && ({condition}) }}}}"
    else:
        needs_text = "plan"
    leg = _fill(
        LEG,
        SIDE=side,
        TITLE=title,
        NEEDS=needs_text,
        IF=condition,
        TIMEOUT=str(LEG_TIMEOUT),
        REFUSE=target_visibility.LEG_STEP.rstrip("\n"),
        STEPS=(results + analyze).rstrip("\n"),
        DIGEST=digest or steps_digest(org_ci),
        INDEPENDENT=",".join(independent),
    )
    # The record reads the scan's aggregate and org-ci's repository
    # verification; a leg has one or the other, and an absent one is "".
    ids = _step_ids(analyze)
    head, marker, record = leg.partition(RECORD_STEP)
    if not marker:
        raise CanaryError("the leg template has no record step")
    for step, line in (
        (
            "aggregate",
            "          AGGREGATE_STATUS: ${{ steps.aggregate.outputs.status }}\n",
        ),
        (
            "repository_verify",
            "          REPOSITORY_VERIFY: ${{ steps.repository_verify.outputs.status }}\n",
        ),
    ):
        if record.count(line) != 1:
            raise CanaryError(f"the leg record no longer reads {step} once")
        if step not in ids:
            record = record.replace(line, line.split(":", 1)[0] + ': ""\n')
    return target_visibility.gate(siblings + head + marker + record)


def base_block(base_org_ci: str, provider: Provider, base_scan: str = "") -> str:
    """The embedded base legs, between their markers: org-ci.yml's and, when
    given, the scan's at the base pins. Until the scan has its own workflow at
    the base, the base's org-ci.yml is that scan (it ran Semgrep itself)."""
    digest = steps_digest(base_org_ci, base_scan)
    scan = (
        leg_job(SCAN_BASE_SIDE, base_scan, provider, digest=digest, nightly=True)
        if base_scan
        else ""
    )
    return (
        BASE_BEGIN
        + leg_job("base", base_org_ci, provider, digest=digest)
        + scan
        + BASE_END
    )


def embedded_base(workflow: str) -> str:
    """The base leg block a committed workflow carries, expanded."""
    workflow = expand(workflow)
    start = workflow.find(BASE_BEGIN)
    end = workflow.find(BASE_END)
    if start < 0 or end < start:
        raise CanaryError(f"{CANARY} carries no embedded base leg")
    return workflow[start : end + len(BASE_END)]


def render(
    org_ci: str, base: str, provider: Provider, admission: str, scan: str = ""
) -> str:
    """The workflow for this ``org-ci.yml`` and scan, the provision-sdk action
    (``admission``) and an embedded base leg block. Without a scan (an older
    tree), the admitted leg runs org-ci.yml, which then provisioned the SDK."""
    digest = steps_digest(org_ci, scan)
    legs = leg_job("head", org_ci, provider, digest=digest)
    if scan:
        legs += leg_job(SCAN_SIDE, scan, provider, digest=digest, nightly=True)
    legs += leg_job(
        "admitted",
        scan or org_ci,
        provider,
        admission,
        digest=digest,
        nightly=bool(scan),
    )
    return compact(
        _fill(
            HEADER,
            HEAD_DIGEST=digest,
            ADMISSION_ARTIFACT=ADMISSION_ARTIFACT,
            TEXT_EDIT=TEXT_EDIT,
        )
        + legs
        + expand(base)
        + "\n"
        + _fill(VERDICT, TEXT_EDIT=TEXT_EDIT)
    )


def scan_source(read: Any) -> str:
    """The scan workflow from ``read(path)``, or the org-ci.yml that still ran
    Semgrep itself (a base before the scan had its own workflow)."""
    try:
        return read(SCAN)
    except CanaryError:
        return read(ORG_CI)


def core_action_paths(org_ci: str) -> list[str]:
    names = sorted(set(CORE_ACTION.findall(org_ci)))
    return [f".github/actions/{name}/" for name in names]


def _cmd_render(args: argparse.Namespace) -> int:
    org_ci = (args.root / ORG_CI).read_text(encoding="utf-8")
    scan = (args.root / SCAN).read_text(encoding="utf-8")
    admission = read_admission(args.root)
    target = args.root / CANARY
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        head_part = current.split(BASE_BEGIN, 1)[0]
        expected = render(
            org_ci,
            embedded_base(current),
            embedded_provider(head_part),
            admission,
            scan,
        )
        if current != expected:
            print(
                f"::error::{CANARY} is stale against {ORG_CI}; run "
                "python3 tools/promotion_canary.py render",
                file=sys.stderr,
            )
            return 1
        print(f"{CANARY} matches {ORG_CI}")
        return 0
    # The base leg is the pull request's base tip: origin/main, or the parent
    # branch of a stacked pull request (``--base origin/<parent>``), which is
    # what the verdict compares it with (HEAD^1 of the merge commit).
    ref = args.base
    commit = resolve_base(args.root, ref)
    main_org_ci = _git(args.root, "show", f"{commit}:.github/workflows/org-ci.yml")
    main_scan = scan_source(lambda path: _git(args.root, "show", f"{commit}:{path}"))
    provider = git_provider(args.root)
    base = base_block(main_org_ci, provider, main_scan)
    target.write_text(render(org_ci, base, provider, admission, scan), encoding="utf-8")
    print(f"wrote {CANARY} (base leg from {ref})")
    return 0


def read_admission(root: Path) -> str:
    try:
        return (root / PROVISION_ACTION).read_text(encoding="utf-8")
    except OSError as error:
        raise CanaryError(f"{PROVISION_ACTION} unreadable: {error}") from error


def admitted_revision(source: str, compatibility: str) -> str:
    """The SDK revision this tree admits by default but the scan does not run.

    ``source`` is the workflow that provisions the SDK: the scan
    (central-semgrep.yml), or an older org-ci.yml that still did. ``""`` when
    its fallback already is the admitted default. An
    admission-only pull request (the first of the two promotion steps) changes
    the default without org-ci.yml, so its head and base legs both run the
    current pin; this is the revision the admitted leg runs instead.
    """
    default = DEFAULT_REVISION.findall(compatibility)
    fallback = SDK_FALLBACK.findall(source)
    if len(default) != 1:
        raise CanaryError(f"{SDK_COMPATIBILITY} must declare one default revision")
    if len(set(fallback)) != 1:
        raise CanaryError(
            "the scan (central-semgrep.yml) must carry one sdk-revision fallback"
        )
    return "" if default[0] == fallback[0] else default[0]


# --- plan -----------------------------------------------------------------


def load_declaration(root: Path, path: Path = DECLARATION) -> list[dict[str, Any]]:
    """The declared repositories. ``path`` is another repository's own list when
    it calls Core's nightly workflows (``target_visibility.declaration``)."""
    try:
        data = json.loads((root / path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CanaryError(f"{path} unreadable: {error}") from error
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise CanaryError(f"{path} must declare schema {SCHEMA}")
    entries = data.get("repositories")
    if not isinstance(entries, list) or not entries:
        raise CanaryError(f"{path} must list repositories")
    seen: set[str] = set()
    out = []
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not {"repository", "branch", "private"} <= set(entry)
            or not set(entry)
            <= {"repository", "branch", "private", "nightly", "canary"}
            or not isinstance(entry["repository"], str)
            or not REPOSITORY.match(entry["repository"])
            or not isinstance(entry["branch"], str)
            or not BRANCH.match(entry["branch"])
            or ".." in entry["branch"]
            or not isinstance(entry["private"], bool)
            or not isinstance(entry.get("nightly", True), bool)
            or not isinstance(entry.get("canary", True), bool)
        ):
            raise CanaryError(f"{path} has an invalid entry: {entry!r}")
        key = entry["repository"].lower()
        if key in seen:
            raise CanaryError(f"{path} lists {entry['repository']} twice")
        seen.add(key)
        # ``nightly`` (default true): whether tools/nightly_sink.py also scans
        # the repository each night. ``canary`` (default true): whether the
        # promotion canary judges it on a Core pull request; ``false`` makes
        # it nightly-only. An entry with neither would run nowhere.
        nightly = entry.get("nightly", True)
        canary = entry.get("canary", True)
        if not nightly and not canary:
            raise CanaryError(
                f"{path}: {entry['repository']} declares canary: false and "
                "nightly: false, so nothing would run it; remove the entry instead"
            )
        out.append({**entry, "nightly": nightly, "canary": canary})
    return out


def canary_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The declared entries the promotion canary judges (``canary`` true)."""
    return [entry for entry in entries if entry["canary"]]


BASE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
COMMIT = re.compile(r"[0-9a-f]{40}")


def resolve_base(root: Path, ref: str) -> str:
    """The commit a ``--base`` ref names; only a plain branch-like name.

    The ref comes from the command line, so it is never handed to git as it
    is: it must look like a ref (no leading ``-``, no revision syntax such as
    ``^``, ``~``, ``:`` or ``@{``), it is resolved with ``rev-parse --verify``
    after ``--end-of-options``, and only the resulting commit SHA is used.
    """
    if not BASE_REF.fullmatch(ref) or ".." in ref:
        raise CanaryError(f"--base {ref!r} is not a branch name such as origin/main")
    commit = _git(
        root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{ref}^{{commit}}",
    ).strip()
    if not COMMIT.fullmatch(commit):
        raise CanaryError(f"--base {ref!r} does not name a commit")
    return commit


def _git(root: Path, *args: str) -> str:
    """Run git with a constant, Core-authored argument list."""
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise CanaryError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


#: The merge group's base, from the event payload (P0 C.2); empty otherwise.
BASE_SHA_ENV = "L9_CANARY_BASE_SHA"
FIRST_PARENT = "HEAD^1"


def plan_base(environ: dict[str, str]) -> str:
    """The revision the plan diffs and renders the base from.

    A pull request is checked out as GitHub's merge commit, whose first parent
    (``HEAD^1``) is the base tip. A merge group is checked out at the group's
    head, whose first parent can be an earlier queued change, so its base is
    the payload's ``merge_group.base_sha``: the target branch tip the group
    was built on. Only a full commit SHA is accepted from the environment.
    """
    value = environ.get(BASE_SHA_ENV, "").strip()
    if not value:
        return FIRST_PARENT
    if not COMMIT.fullmatch(value):
        raise CanaryError(f"{BASE_SHA_ENV} is not a full commit SHA: {value!r}")
    return value


def changed_paths(root: Path, base: str = FIRST_PARENT) -> list[str]:
    """Paths the checked-out change touches: ``HEAD`` against ``base``.

    For a pull request ``base`` is the merge commit's first parent, so this is
    exactly what merging would change; for a merge group it is the group's
    base, so it is every queued change together (:func:`plan_base`).
    """
    out = _git(root, "diff", "--name-only", base, "HEAD", "--")
    return [line for line in out.splitlines() if line]


def base_org_ci(root: Path, base: str = FIRST_PARENT) -> str:
    """org-ci.yml as the base tip (:func:`plan_base`) has it."""
    return _git(root, "show", f"{base}:.github/workflows/org-ci.yml")


def base_scan(root: Path, base: str = FIRST_PARENT) -> str:
    """The scan as the base tip (:func:`plan_base`) has it (see ``scan_source``)."""
    return scan_source(lambda path: _git(root, "show", f"{base}:{path}"))


def touched(paths: Sequence[str], watched: Sequence[str]) -> list[str]:
    return sorted(
        p
        for p in paths
        if any(p == w or (w.endswith("/") and p.startswith(w)) for w in watched)
    )


def applies(
    changed: Sequence[str],
    reasons: Sequence[str],
    actions: Sequence[str],
    *,
    differential: bool,
    renders_current: bool,
    admitted: str,
    force: bool,
) -> str:
    """Whether the legs run, and why not (the plan's ``applies`` output).

    ``reasons`` are the changed canary paths and ``actions`` the Core actions
    the legs call. A leg calls an action at org-ci.yml's pin and reads the SDK
    compatibility list inside that action, so a change to either is
    ``unexercised`` while the pins stand. Anything a leg does take from the pull
    request keeps the legs: another canary path, a changed step, an admitted SDK
    revision or a ``LEG_SOURCES`` file.
    """
    if not reasons:
        return NOT_APPLICABLE
    if not renders_current:
        return REFUSED
    if force or differential or admitted:
        return APPLIES
    pinned = touched(reasons, [*actions, str(SDK_COMPATIBILITY)])
    if len(pinned) != len(reasons) or touched(changed, LEG_SOURCES):
        return APPLIES
    return UNEXERCISED


#: A declared branch is a plain ref name: no option, no revision syntax.
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def git_auth_env(token: str, base: dict[str, str]) -> dict[str, str]:
    """``base`` plus a per-process git header carrying ``token``.

    The token reaches git only as ``http.https://github.com/.extraheader``
    through ``GIT_CONFIG_*`` (checkout-external's pattern): never as an
    argument or a remote URL, so it is in no process listing and no error
    message git prints.
    """
    env = {
        key: value
        for key, value in base.items()
        if key not in {"L9_CANARY_TOKEN", "L9_CANARY_PRIVATE_TOKEN"}
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    index = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    env[f"GIT_CONFIG_KEY_{index}"] = "http.https://github.com/.extraheader"
    env[f"GIT_CONFIG_VALUE_{index}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    return env


def _redact(text: str, token: str) -> str:
    if not token:
        return text
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return text.replace(basic, "***").replace(token, "***")


def ls_remote(repository: str, branch: str, token: str, env: dict[str, str]) -> str:
    """The commit ``refs/heads/<branch>`` of ``repository`` names, over git.

    Git's smart HTTP, not the REST API. ``L9_GITHUB_READ_TOKEN`` is a
    fine-grained personal token every org workflow shares, and the REST
    primary rate limit is per user: once it is spent, ``GET
    /repos/{o}/{r}/commits/{branch}`` answers 403 until the hourly reset
    (docs/campaigns/ci-fr01/CANARY-403.md). Git transport reads the same
    ref with the same token and the same ``contents: read`` permission
    without drawing on that budget.
    """
    return _ls_remote_ref(
        repository, f"refs/heads/{branch}", f"{repository}@{branch}", token, env
    )


def pull_head(repository: str, number: str, token: str, env: dict[str, str]) -> str:
    """The commit a pull request's head names now (``refs/pull/<n>/head``), over git."""
    if not number.isdigit():
        raise CanaryError(f"{repository}: invalid pull request number {number!r}")
    return _ls_remote_ref(
        repository, f"refs/pull/{number}/head", f"{repository}#{number}", token, env
    )


def _ls_remote_ref(
    repository: str, ref: str, label: str, token: str, env: dict[str, str]
) -> str:
    """The commit ``ref`` of ``repository`` names, read with ``git ls-remote``."""
    try:
        result = subprocess.run(
            [
                "git",
                "ls-remote",
                "--exit-code",
                f"https://github.com/{repository}.git",
                ref,
            ],
            env=git_auth_env(token, env),
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CanaryError(f"cannot resolve {label}: {error}") from error
    if result.returncode != 0:
        detail = _redact((result.stderr or "").strip(), token) or "no such ref"
        raise CanaryError(
            f"cannot resolve {label}: git ls-remote exited "
            f"{result.returncode}: {detail}"
        )
    for line in result.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name == ref:
            return sha
    raise CanaryError(f"cannot resolve {label}: {ref} is not listed")


def resolve(entry: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    """A declared repository's branch head, read with its declared token.

    A private repository is read with ``L9_CANARY_PRIVATE_TOKEN``, any other
    with ``L9_CANARY_TOKEN`` (the job's own ``github.token``).
    """
    token = env.get(
        "L9_CANARY_PRIVATE_TOKEN" if entry["private"] else "L9_CANARY_TOKEN", ""
    )
    if not BRANCH.match(str(entry["branch"])) or ".." in str(entry["branch"]):
        raise CanaryError(f"{entry['repository']}: invalid branch {entry['branch']!r}")
    revision = ls_remote(entry["repository"], entry["branch"], token, env)
    if not SHA.match(str(revision)):
        raise CanaryError(f"{entry['repository']} head is not a full revision")
    slug = re.sub(r"[^a-z0-9]+", "-", entry["repository"].lower()).strip("-")
    return {
        "repository": entry["repository"],
        "branch": entry["branch"],
        "private": entry["private"],
        "revision": revision,
        "slug": slug,
    }


def _write_output(values: dict[str, str]) -> None:
    target = os.environ.get("GITHUB_OUTPUT", "")
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(lines)
    else:
        sys.stdout.write(lines)


def _cmd_plan(args: argparse.Namespace) -> None:
    entries = load_declaration(args.root)
    org_ci = (args.root / ORG_CI).read_text(encoding="utf-8")
    scan = (args.root / SCAN).read_text(encoding="utf-8")
    revision = plan_base(dict(os.environ))
    base = base_org_ci(args.root, revision)
    base_scan_text = base_scan(args.root, revision)
    head_digest = steps_digest(org_ci, scan)
    base_digest = steps_digest(base, base_scan_text)
    differential = head_digest != base_digest
    workflow = (args.root / CANARY).read_text(encoding="utf-8")
    provider = git_provider(args.root)
    embedded = embedded_base(workflow)
    head_current = workflow == render(
        org_ci, embedded, provider, read_admission(args.root), scan
    )
    try:
        compatibility = (args.root / SDK_COMPATIBILITY).read_text(encoding="utf-8")
    except OSError as error:
        raise CanaryError(f"{SDK_COMPATIBILITY} unreadable: {error}") from error
    admitted = admitted_revision(scan, compatibility)
    base_current = differential and embedded == base_block(
        base, provider, base_scan_text
    )
    actions = core_action_paths(org_ci + scan)
    changed = [] if args.force else changed_paths(args.root, revision)
    reasons = (
        ["dispatch"] if args.force else touched(changed, [*STATIC_PATHS, *actions])
    )
    decision = applies(
        changed,
        reasons,
        actions,
        differential=differential,
        renders_current=head_current and (base_current or not differential),
        admitted=admitted,
        force=args.force,
    )
    outputs = {
        "applies": decision,
        "differential": "true" if differential else "false",
        "base-current": "true" if base_current else "false",
        "head-current": "true" if head_current else "false",
        "head-digest": head_digest,
        "base-digest": base_digest,
        "matrix": json.dumps({"include": []}),
        "admitted": "",
        "scan": "true",
    }
    if not reasons:
        print("No canary path changed; the canary does not apply.")
        _write_output(outputs)
        return
    print("Canary paths changed: " + ", ".join(reasons[:20]))
    if not head_current:
        print(
            "::error::The canary's inlined org-ci jobs are not what org-ci.yml pins: "
            "run python3 tools/promotion_canary.py render"
        )
    if not differential:
        print("The analyze steps are unchanged: the base result is the pull request's.")
    elif base_current:
        print("The analyze steps change: the embedded base leg is the base tip's.")
    else:
        print(
            "::error::The analyze steps change, but the embedded base leg is not "
            "the base tip's: fetch the pull request's base and run "
            "python3 tools/promotion_canary.py render --base origin/<base>"
        )
    if decision == REFUSED:
        print("No leg runs: the verdict fails on this plan.")
        _write_output(outputs)
        return
    if decision == UNEXERCISED:
        print("No leg runs: at these pins none would run the change.")
        _write_output(outputs)
        return
    if admitted:
        print(
            f"The tree admits SDK {admitted}, which org-ci.yml does not run yet: "
            "the admitted leg runs it."
        )
    # A nightly-only entry ("canary": false) is scanned by the nightly sink
    # but not judged here.
    # Core is public: only a target proven public runs, and one that is declared
    # public but cannot be proven so refuses the plan, so the verdict fails
    # rather than pass without judging it (AGENTS.md §111).
    chosen = target_visibility.select(
        canary_entries(entries),
        target_visibility.from_env(os.environ, "L9_CANARY_TOKEN"),
    )
    if chosen.omitted:
        print(f"canary plan: {chosen.notice()}")
    if chosen.unproven:
        raise CanaryError(chosen.problem())
    include = [resolve(entry, dict(os.environ)) for entry in chosen.kept]
    for leg in include:
        print(f"{leg['repository']}@{leg['revision']}")
    outputs["admitted"] = admitted
    outputs["matrix"] = json.dumps({"include": include}, separators=(",", ":"))
    _write_output(outputs)


# --- verdict --------------------------------------------------------------


def read_record(records: Path, side: str, leg: dict[str, Any]) -> dict[str, Any]:
    """A leg record, or a synthetic ``missing`` one saying why."""
    try:
        record = json.loads((records / f"{side}-{leg['slug']}.json").read_text("utf-8"))
        if not isinstance(record, dict) or record.get("revision") != leg["revision"]:
            raise ValueError("revision mismatch")
        record["status"] = str(record["status"])
        record["blocking_finding_ids"] = list(record.get("blocking_finding_ids", []))
        return record
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"status": "missing", "detail": str(error), "blocking_finding_ids": []}


def compare(
    base: dict[str, Any], head: dict[str, Any], digests: tuple[str, str]
) -> tuple[bool, str]:
    """(passed, reason) for one repository at the base pins and the PR's."""
    base_digest, head_digest = digests
    after = head["status"]
    if after == "missing":
        return False, f"no pull-request leg record ({head.get('detail', '')})"
    if head.get("digest") != head_digest:
        return False, "the pull-request leg ran other steps than the plan"
    if after in NO_VERDICT:
        return False, f"{after} at the pull request's pins"
    before = base["status"]
    if before == "missing":
        return False, f"no base-pins leg record ({base.get('detail', '')})"
    if base.get("digest") != base_digest:
        return False, "the base-pins leg did not run the base's steps"
    if before in NO_VERDICT:
        return False, f"no baseline: {before} at the base pins"
    if after == "pass":
        return True, "improved" if before != "pass" else "kept green"
    if before == "pass":
        return False, f"regression: pass -> {after}"
    if after in ("verification", "enforcement") and before != after:
        return False, f"regression: {after} now fails ({before} at the base pins)"
    new = sorted(set(head["blocking_finding_ids"]) - set(base["blocking_finding_ids"]))
    if new:
        return False, f"{len(new)} new blocking finding(s): {', '.join(new[:5])}"
    return True, "kept: already red at the base pins, nothing new"


def _plan_problem(env: dict[str, str]) -> str:
    """Why the plan cannot be judged, or "" when it can."""
    head_digest = env.get("L9_CANARY_HEAD_DIGEST", "")
    base_digest = env.get("L9_CANARY_BASE_DIGEST", "")
    differential = env.get("L9_CANARY_DIFFERENTIAL") == "true"
    if not DIGEST.match(head_digest) or not DIGEST.match(base_digest):
        return "the canary applies but its plan is incomplete"
    if differential == (head_digest == base_digest):
        return "the plan's differential flag contradicts its digests"
    admitted = env.get("L9_CANARY_ADMITTED", "")
    if admitted and not SHA.match(admitted):
        return "the plan's admitted SDK revision is not a full revision"
    if env.get("L9_CANARY_HEAD_CURRENT") != "true":
        return (
            "the canary's inlined org-ci jobs are not what org-ci.yml pins: run "
            "`python3 tools/promotion_canary.py render`, and push"
        )
    if differential and env.get("L9_CANARY_BASE_CURRENT") != "true":
        return (
            "the pull request changes the analyze steps, but its embedded base leg "
            "is not the base tip's: fetch the pull request's base, run "
            "`python3 tools/promotion_canary.py render --base origin/<base>` "
            "(origin/main unless the pull request is stacked), and push"
        )
    return ""


def _planned_legs(env: dict[str, str]) -> tuple[list[dict[str, Any]], str]:
    """The planned legs, or why the verdict cannot judge them ("" when it can)."""
    try:
        legs = json.loads(env.get("L9_CANARY_MATRIX", ""))["include"]
    except (ValueError, KeyError, TypeError) as error:
        return [], f"the canary plan is unreadable: {error}"
    problem = _plan_problem(env) if legs else "the canary applies but planned no leg"
    return legs, problem


def _judge_pins(
    legs: list[dict[str, Any]],
    records: Path,
    env: dict[str, str],
    sides: tuple[str, str] = ("head", "base"),
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    """Each repository at the base pins and the pull request's: rows and heads."""
    head_side, base_side = sides
    head_digest = env["L9_CANARY_HEAD_DIGEST"]
    base_digest = env["L9_CANARY_BASE_DIGEST"]
    differential = env.get("L9_CANARY_DIFFERENTIAL") == "true"
    passed = True
    rows = [
        "| Repository | Head | Base pins | Pull request pins | Verdict |",
        "|---|---|---|---|---|",
    ]
    heads = []
    for leg in legs:
        head = read_record(records, head_side, leg)
        if differential:
            base = read_record(records, base_side, leg)
        else:
            base = {**head, "digest": base_digest}
        ok, reason = compare(base, head, (base_digest, head_digest))
        passed = passed and ok
        heads.append(head)
        rows.append(
            f"| {leg['repository']} | `{leg['revision'][:12]}` | {base['status']} "
            f"| {head['status']} | {'pass' if ok else 'FAIL'}: {reason} |"
        )
    return passed, rows, heads


def _judge_admitted(
    legs: list[dict[str, Any]],
    heads: list[dict[str, Any]],
    records: Path,
    env: dict[str, str],
) -> tuple[bool, list[str]]:
    """Each repository at the admitted SDK, against the pull request's pins."""
    admitted = env["L9_CANARY_ADMITTED"]
    head_digest = env["L9_CANARY_HEAD_DIGEST"]
    passed = True
    rows = [
        "",
        f"The pull request admits SDK `{admitted[:12]}` that the scan does not "
        "run yet: judged against the pull request's pins.",
        "",
        "| Repository | Pull request pins | Admitted SDK | Verdict |",
        "|---|---|---|---|",
    ]
    for leg, head in zip(legs, heads, strict=True):
        after = read_record(records, "admitted", leg)
        ok, reason = compare(head, after, (head_digest, head_digest))
        passed = passed and ok
        rows.append(
            f"| {leg['repository']} | {head['status']} | {after['status']} "
            f"| {'pass' if ok else 'FAIL'}: {reason} |"
        )
    return passed, rows


# A leg job concludes success when its repository's org-ci run is green and
# failure when it is red; either is judged from the leg records. Any other
# result (cancelled, skipped, unknown) means planned legs did not finish.
LEG_JOB_RESULTS = ("success", "failure")


def _unfinished_sides(env: dict[str, str]) -> list[tuple[str, str]]:
    """(side, result) of every planned leg job that did not conclude judgeably."""
    scan = env.get("L9_CANARY_SCAN") == "true"
    sides = ["head", SCAN_SIDE] if scan else ["head"]
    if env.get("L9_CANARY_DIFFERENTIAL") == "true":
        sides += ["base", SCAN_BASE_SIDE] if scan else ["base"]
    if env.get("L9_CANARY_ADMITTED", ""):
        sides.append("admitted")
    results = (
        (side, env.get(f"L9_CANARY_{side.upper()}_RESULT", "")) for side in sides
    )
    return [(side, result) for side, result in results if result not in LEG_JOB_RESULTS]


def _leg_jobs_problem(env: dict[str, str]) -> str:
    """Why the planned leg jobs cannot be judged, or "" when they can."""
    unfinished = _unfinished_sides(env)
    if not unfinished:
        return ""
    side, result = unfinished[0]
    return (
        f"incomplete: the {side} legs concluded {result or 'nothing'}, not a judged run"
    )


def superseded_candidate(env: dict[str, str]) -> bool:
    """Whether this run could have been superseded: a pull request run whose
    unfinished leg jobs all concluded ``cancelled``, the result a newer push's
    concurrency group gives them. Only then is the pull request's head read."""
    unfinished = _unfinished_sides(env)
    return (
        env.get("L9_CANARY_EVENT") == "pull_request"
        and bool(unfinished)
        and all(result == "cancelled" for _, result in unfinished)
    )


def _superseded(env: dict[str, str]) -> str:
    """Why this run's cancelled legs were superseded (CICV-M128), or "".

    Evidence, not a guess: the run's own pull request head
    (``L9_CANARY_RUN_HEAD_SHA``) differs from the head the pull request names
    now (``L9_CANARY_CURRENT_HEAD_SHA``, read over git). A leg cancelled by
    timeout or by hand on the current head, any other unfinished result, or an
    unreadable current head is not superseded and still fails.
    """
    if not superseded_candidate(env):
        return ""
    run_head = env.get("L9_CANARY_RUN_HEAD_SHA", "")
    current = env.get("L9_CANARY_CURRENT_HEAD_SHA", "")
    if not (SHA.match(run_head) and SHA.match(current)) or run_head == current:
        return ""
    sides = ", ".join(side for side, _ in _unfinished_sides(env))
    return (
        f"superseded: the {sides} legs were cancelled because the pull request's "
        f"head moved from {run_head} to {current}; the run for {current} gives "
        "the verdict"
    )


def judge(env: dict[str, str]) -> tuple[bool, list[str]]:
    """(passed, report lines) from the verdict job's environment."""
    if env.get("L9_CANARY_TEXT_EDIT") == "true":
        # Reported under another check name: the push run judges this head.
        return True, [
            "A title or body edit: no verdict; the push run judges this head."
        ]
    plan_result = env.get("L9_CANARY_PLAN_RESULT", "")
    if plan_result != "success":
        return False, [f"FAIL the canary plan did not succeed ({plan_result or '?'})"]
    decision = env.get("L9_CANARY_APPLIES", "")
    if decision in ("", NOT_APPLICABLE):
        return True, ["No canary path changed: not applicable."]
    if decision == UNEXERCISED:
        return True, [
            "Not exercised: this pull request changes only Core actions or the "
            "SDK compatibility list, and org-ci.yml's pins stand, so every leg "
            "would run the old ones. This pass is no evidence for the change; "
            "the canary judges it when the pins advance (AGENTS.md §40)."
        ]
    if decision != APPLIES:
        detail = (
            _plan_problem(env)
            if decision == REFUSED
            else f"the plan's applies value is unknown: {decision}"
        )
        return False, [f"FAIL {detail or 'the plan refused to run its legs'}"]
    legs, problem = _planned_legs(env)
    if problem:
        return False, [f"FAIL {problem}"]
    problem = _leg_jobs_problem(env)
    if problem:
        superseded = _superseded(env)
        if superseded:
            return True, [f"CANCELLED {superseded}. No verdict for this head."]
        unread = env.get("L9_CANARY_CURRENT_HEAD_ERROR", "")
        detail = (
            f" (the pull request's current head is unknown: {unread})" if unread else ""
        )
        return False, [f"FAIL {problem}{detail}"]
    records = Path(env.get("L9_CANARY_RECORDS", ""))
    passed, rows, heads = _judge_pins(legs, records, env)
    mode = (
        "The pull request changes the analyze steps: judged against the base pins."
        if env.get("L9_CANARY_DIFFERENTIAL") == "true"
        else "The analyze steps are unchanged: the base result is the pull request's."
    )
    report = [mode, "", "Required check (org-ci.yml):", "", *rows]
    if env.get("L9_CANARY_SCAN") == "true":
        scan_passed, scan_rows, heads = _judge_pins(
            legs, records, env, (SCAN_SIDE, SCAN_BASE_SIDE)
        )
        passed = passed and scan_passed
        report += ["", "Nightly Semgrep scan (central-semgrep.yml):", "", *scan_rows]
    if env.get("L9_CANARY_ADMITTED", ""):
        admitted_passed, admitted_rows = _judge_admitted(legs, heads, records, env)
        passed = passed and admitted_passed
        report += admitted_rows
    return passed, report


def current_head_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` plus the pull request's current head, read only for a run whose
    cancelled legs could have been superseded (``superseded_candidate``)."""
    if not superseded_candidate(env):
        return env
    try:
        head = pull_head(
            env.get("L9_CANARY_REPOSITORY", ""),
            env.get("L9_CANARY_PULL", ""),
            env.get("L9_CANARY_TOKEN", ""),
            env,
        )
    except CanaryError as error:
        return {**env, "L9_CANARY_CURRENT_HEAD_ERROR": str(error)}
    return {**env, "L9_CANARY_CURRENT_HEAD_SHA": head}


def _cmd_verdict(_args: argparse.Namespace) -> int:
    passed, report = judge(current_head_env(dict(os.environ)))
    text = "\n".join(report)
    print(text)
    for line in report:
        if "FAIL" in line:
            print("::error::" + line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("### Promotion canary (Core)\n\n" + text + "\n")
            stream.write(f"\nVerdict: {'pass' if passed else 'fail'}\n")
    return 0 if passed else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="promotion_canary")
    parser.add_argument("--root", type=Path, default=Path("."))
    sub = parser.add_subparsers(dest="command", required=True)
    render_parser = sub.add_parser("render")
    render_parser.add_argument("--check", action="store_true")
    render_parser.add_argument(
        "--base",
        default="origin/main",
        help="the pull request's base (origin/<parent> for a stacked pull request)",
    )
    plan_parser = sub.add_parser("plan")
    plan_parser.add_argument("--force", action="store_true")
    sub.add_parser("verdict")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "plan":
            _cmd_plan(args)
            return 0
        if args.command == "render":
            return _cmd_render(args)
        return _cmd_verdict(args)
    except CanaryError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
