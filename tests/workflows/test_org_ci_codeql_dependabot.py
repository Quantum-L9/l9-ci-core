"""CodeQL runs and gates a Dependabot pull request exactly as any other ([M-112]).

Witness: Quantum-L9/l9-meta-injector Dependabot PRs #172 and #173 failed "Analyze with
CodeQL (security-extended)" on 2026-12-03 (#172: run 47056081079, job 144079673924). The job
log shows the cause:

    Query evaluation ran out of Java heap (Java heap (and arrays) maximum: 673 MiB).
    CodeQL is out of memory. Try running CodeQL on a larger runner ...
    ##[error]Process completed with exit code 99.

It was not token permissions or secret availability: those runs used Core cf4c06c3, from
before #431 (CORE-CODEQL-OOM) sized CodeQL's memory to the runner. Since then Meta runs
report "CodeQL memory: --ram=6396 MB of 7932 MB" and analyse JavaScript green, and the
Dependabot run 47827858098 ("Secret source: Dependabot") passed.

These tests pin what keeps the Dependabot event path working without weakening the check:
no condition on the actor skips CodeQL; the job needs no secret that a
Dependabot-triggered run withholds, because such a run gets only Dependabot secrets and a
read-only GITHUB_TOKEN; and the scope step treats a pull request opened by dependabot[bot]
exactly like anyone else's.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

from tests.workflows.test_org_ci_codeql_job import commit, git, job, run_step

#: Context paths that name who triggered the run. A condition on any of them could skip
#: CodeQL for dependabot[bot].
_ACTOR_CONTEXT = re.compile(
    r"github\.(actor|triggering_actor)|github\.event\.(sender|pull_request\.user)"
    r"|dependabot",
    re.IGNORECASE,
)
_SECRET = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")


def _conditions(node: Any) -> list[str]:
    """Every `if:` expression in the job, the job's own first."""
    found: list[str] = []
    if isinstance(node, dict):
        if "if" in node:
            found.append(str(node["if"]))
        for key, value in node.items():
            if key != "if":
                found.extend(_conditions(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_conditions(value))
    return found


class DependabotEventPathTests(unittest.TestCase):
    def test_no_condition_on_the_actor_skips_codeql(self) -> None:
        conditions = _conditions(job())
        self.assertTrue(conditions, "the job carries its event condition")
        for condition in conditions:
            self.assertIsNone(_ACTOR_CONTEXT.search(condition), condition)
        # A pull_request event satisfies the job's own condition whoever opened it.
        self.assertTrue(conditions[0].strip().startswith("github.event_name != 'push'"))

    def test_the_job_needs_no_secret_a_dependabot_run_withholds(self) -> None:
        """A Dependabot-triggered run receives Dependabot secrets only, never the
        repository's or organization's Actions secrets; GITHUB_TOKEN is always present."""
        body = yaml.safe_dump(job())
        self.assertEqual(
            set(),
            {name for name in _SECRET.findall(body) if name != "GITHUB_TOKEN"},
        )

    def test_its_token_needs_read_access_only(self) -> None:
        """Dependabot's GITHUB_TOKEN is read-only on pull_request: the job asks no more."""
        self.assertEqual({"contents": "read"}, job()["permissions"])
        for step in job()["steps"]:
            self.assertNotIn("permissions", step)

    def test_a_dependabot_pull_request_is_scoped_like_any_other(self) -> None:
        def scope(actor: str) -> dict[str, str]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp, "repo")
                root.mkdir()
                git(root, "init", "-q", "-b", "main")
                base = commit(root, {"README.md": "x\n", "package.json": "{}\n"})
                commit(
                    root,
                    {
                        "package.json": '{"devDependencies": {"cross-spawn": "7.1.2"}}\n',
                        "package-lock.json": "{}\n",
                        "src/cli.ts": "export const x = 1;\n",
                    },
                )
                event = Path(tmp, "event.json")
                event.write_text(
                    json.dumps(
                        {
                            "sender": {"login": actor, "type": "Bot"},
                            "pull_request": {"user": {"login": actor}},
                        }
                    ),
                    encoding="utf-8",
                )
                completed, values, _ = run_step(
                    "codeql_scope",
                    root,
                    Path(tmp),
                    {
                        "EVENT_NAME": "pull_request",
                        "PR_BASE": base,
                        "GITHUB_ACTOR": actor,
                        "GITHUB_TRIGGERING_ACTOR": actor,
                        "GITHUB_EVENT_PATH": str(event),
                    },
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                values.pop("lines", None)
                values.pop("base", None)
                return values

        dependabot = scope("dependabot[bot]")
        self.assertIn("javascript", dependabot["languages"].split())
        self.assertEqual(scope("a-human"), dependabot)


if __name__ == "__main__":
    unittest.main()
