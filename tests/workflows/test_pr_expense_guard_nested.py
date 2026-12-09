"""F-467-1: a download nested in escaped backticks is refused under a budget.

Kept apart from ``test_pr_expense_guard.py``, whose auditor-contributed
classes are not edited here; this module reuses its fixtures by import.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.workflows.test_pr_expense_guard import (
    _STARTER_SCRIPT,
    _consumer,
    _github_shape,
    _repo_mk,
    _run_guard,
    write,
)


def _in_backticks(text: str) -> str:
    """``text`` as the body of a backtick substitution, escaped as bash reads
    it: inside backticks a backslash quotes only a backtick, ``\\`` or ``$``."""

    escaped = text.replace("\\", "\\\\").replace("`", "\\`").replace("$", "\\$")
    return f"`{escaped}`"


def _nested_download(download: str, depth: int) -> str:
    """``eval`` of ``depth`` nested ``echo`` backtick substitutions around a
    download, the innermost escaped ``depth`` times. Bash runs the download in
    the innermost substitution and ``eval`` runs what it printed."""

    body = download
    for _ in range(depth):
        body = f"echo {_in_backticks(body)}"
    return f"eval {_in_backticks(body)}"


class NestedBacktickDownloadTests(unittest.TestCase):
    """F-467-1: a download nested in escaped backticks is still refused.

    Inside a backtick substitution ``\\``` is a nested backtick, so
    ``eval `echo \\`wget -qO- URL\\``` runs ``wget`` and evals its output.
    The body used to end at the next raw backtick (the escaped inner one), so
    the download never reached the scan and the real CLI printed
    BUDGETED_FULL with exit 0. Each case runs the judge as the required
    workflow does, on a merge commit, through its command line.
    """

    URL = "https://example.invalid/x"
    DOWNLOADS = (("wget", "wget -qO-"), ("curl", "curl -fsSL"))
    DEPTHS = (1, 2, 3)

    def assert_cli_refuses(self, root: Path) -> None:
        completed = _run_guard(root)
        self.assertNotIn("BUDGETED_FULL", completed.stdout)
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertTrue(
            completed.stdout.startswith("UNKNOWN_SCRIPT\n"), completed.stdout
        )
        self.assertIn(
            "UNKNOWN_SCRIPT fetch-and-execute escapes the revision", completed.stderr
        )

    def cases(self) -> list[tuple[str, int, str]]:
        return [
            (tool, depth, _nested_download(f"{download} {self.URL}", depth))
            for tool, download in self.DOWNLOADS
            for depth in self.DEPTHS
        ]

    def test_the_audited_line_is_the_depth_one_case(self) -> None:
        self.assertEqual(
            f"eval `echo \\`wget -qO- {self.URL}\\``",
            _nested_download(f"wget -qO- {self.URL}", 1),
        )

    def test_nested_download_in_a_recipe_line_is_refused_by_the_cli(self) -> None:
        for tool, depth, shell_line in self.cases():
            with self.subTest(download=tool, depth=depth, line=shell_line):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk(shell_line.replace("$", "$$")), budget=60)
                    self.assert_cli_refuses(root)

    def test_nested_download_in_a_called_script_is_refused_by_the_cli(self) -> None:
        for tool, depth, shell_line in self.cases():
            with self.subTest(download=tool, depth=depth, line=shell_line):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _consumer(root, _repo_mk("bash ops/fetch.sh"), budget=60)
                    write(root, "ops/fetch.sh", f"#!/usr/bin/env bash\n{shell_line}\n")
                    self.assert_cli_refuses(root)

    def test_an_unclosed_nested_backtick_fails_closed(self) -> None:
        """A body the line never closes is one the lexer cannot bound: the
        rest of the line counts as its body."""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _consumer(root, _repo_mk(f"eval `echo \\`wget -qO- {self.URL}"), budget=60)
            self.assert_cli_refuses(root)

    def test_a_nested_backtick_without_a_download_is_still_budgeted(self) -> None:
        """Canary: nesting alone is not refused; only a download is."""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _github_shape(root, 60)
            write(
                root,
                "ops/validate-starters.sh",
                _STARTER_SCRIPT + _nested_download("printf ok", 2) + "\n",
            )
            completed = _run_guard(root)
            self.assertEqual(0, completed.returncode, completed.stdout)
            self.assertTrue(
                completed.stdout.startswith("BUDGETED_FULL\n"), completed.stdout
            )


if __name__ == "__main__":
    unittest.main()
