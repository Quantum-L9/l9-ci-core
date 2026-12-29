"""``tests/pr-modules.mk`` names every test module once, and stays rendered."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import render_test_modules as tool  # noqa: E402


class CommittedManifestTests(unittest.TestCase):
    def test_every_test_module_is_in_exactly_one_lane(self) -> None:
        """A new tests/**/test_*.py file fails here until the tool is run.

        There is no third bucket: every module stays on a pull request, and the
        nightly ``test-deep`` reruns the full tree.
        """
        lanes = tool.parse((ROOT / tool.MANIFEST).read_text(encoding="utf-8"))
        classified = lanes[tool.REPO] + lanes[tool.UNIT]
        self.assertEqual(tool.discover(ROOT), sorted(classified))
        self.assertEqual(len(classified), len(set(classified)))

    def test_the_committed_manifest_is_current(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, tool.main(["--check"]))


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("a", "b"):
            self.add(f"tests/x/test_{name}.py")
        self.manifest = self.root / tool.MANIFEST
        self.manifest.write_text(
            tool.render({tool.REPO: ["tests/x/test_a.py"], tool.UNIT: ["tests/x/test_b.py"]}),
            encoding="utf-8",
        )  # fmt: skip

    def add(self, path: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    def run_tool(self, *arguments: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = tool.main(list(arguments), root=self.root)
        return code, out.getvalue()

    def lanes(self) -> dict[str, list[str]]:
        return tool.parse(self.manifest.read_text(encoding="utf-8"))

    def test_a_new_module_is_stale_then_joins_the_unit_lane(self) -> None:
        self.assertEqual(0, self.run_tool("--check")[0])
        self.add("tests/x/test_c.py")
        code, message = self.run_tool("--check")
        self.assertEqual(1, code)
        self.assertIn("tools/render_test_modules.py", message)
        self.assertEqual(0, self.run_tool()[0])
        self.assertEqual(["tests/x/test_a.py"], self.lanes()[tool.REPO])
        self.assertEqual(
            ["tests/x/test_b.py", "tests/x/test_c.py"], self.lanes()[tool.UNIT]
        )
        self.assertEqual(0, self.run_tool("--check")[0])

    def test_a_deleted_module_is_stale_then_leaves(self) -> None:
        (self.root / "tests/x/test_a.py").unlink()
        self.assertEqual(1, self.run_tool("--check")[0])
        self.assertEqual(0, self.run_tool()[0])
        self.assertEqual([], self.lanes()[tool.REPO])

    def test_a_module_in_both_lanes_is_refused(self) -> None:
        both = {
            tool.REPO: ["tests/x/test_a.py", "tests/x/test_b.py"],
            tool.UNIT: ["tests/x/test_b.py"],
        }
        self.manifest.write_text(tool.render(both), encoding="utf-8")
        code, message = self.run_tool("--check")
        self.assertEqual(2, code)
        self.assertIn("is in both variables", message)

    def test_a_manifest_without_a_lane_is_refused(self) -> None:
        self.manifest.write_text("REPO_TEST_MODULES := a\n", encoding="utf-8")
        self.assertEqual(2, self.run_tool()[0])

    def assert_refused_unchanged(self, damaged: str, line: str) -> None:
        self.manifest.write_text(damaged, encoding="utf-8")
        for arguments in ((), ("--check",)):
            with self.subTest(arguments=arguments):
                code, message = self.run_tool(*arguments)
                self.assertEqual(2, code, message)
                self.assertIn(line, message)
                self.assertEqual(damaged, self.manifest.read_text(encoding="utf-8"))

    def repo_lane_of_three(self) -> str:
        for name in ("c", "d"):
            self.add(f"tests/x/test_{name}.py")
        lanes = {
            tool.REPO: [f"tests/x/test_{name}.py" for name in ("a", "c", "d")],
            tool.UNIT: ["tests/x/test_b.py"],
        }
        return tool.render(lanes)

    def test_conflict_markers_are_refused_and_the_file_is_left(self) -> None:
        line = "\ttests/x/test_c.py \\\n"
        text = self.repo_lane_of_three()
        self.assertIn(line, text)
        for marker in ("<<<<<<< HEAD", "=======", ">>>>>>> theirs"):
            with self.subTest(marker=marker):
                self.assert_refused_unchanged(
                    text.replace(line, f"{marker}\n{line}"), repr(marker)
                )

    def test_a_lost_continuation_is_refused_and_the_file_is_left(self) -> None:
        line = "\ttests/x/test_c.py \\\n"
        text = self.repo_lane_of_three()
        self.assert_refused_unchanged(
            text.replace(line, "\ttests/x/test_c.py\n"), "test_d.py"
        )

    def test_an_extra_continuation_or_other_text_is_refused(self) -> None:
        text = self.repo_lane_of_three()
        for damaged, line in (
            (text.replace("test_d.py\n\n", "test_d.py \\\n"), "UNIT_TEST_MODULES"),
            (text.replace("test_c.py", "helper.py"), "helper.py"),
            (text + "include other.mk\n", "include other.mk"),
        ):
            with self.subTest(line=line):
                self.assertNotEqual(text, damaged)
                self.assert_refused_unchanged(damaged, line)


class SelectionTests(unittest.TestCase):
    """``--select``: a pull request runs what its change can affect
    (CI-SELECTIVE-ACTIVATION-01); every doubt runs the whole lane."""

    UNIT = [f"tests/x/test_{name}.py" for name in ("app", "guard", "other")]
    REPO = ["tests/x/test_fast.py", "tests/x/test_lib.py"]

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("pr_test_scope.py", "expected_tests.py", "pr_class.py"):
            self.write(f"tools/{name}", (ROOT / "tools" / name).read_text("utf-8"))
        self.write("Repo.mk", "REPO_TEST_FAST_PATHS := \\\n\ttests/x/test_fast.py\n")
        self.policy()
        self.write("app.py", "VALUE = 1\n")
        self.write("lib.py", "VALUE = 1\n")
        self.write("docs/note.md", "one\n")
        for module in self.UNIT + self.REPO:
            name = module.split("test_")[1].removesuffix(".py")
            text = f"import {name}\n" if name in ("app", "lib") else ""
            self.write(module, text + "import unittest\n")
        self.write(
            tool.MANIFEST, tool.render({tool.REPO: self.REPO, tool.UNIT: self.UNIT})
        )
        self.git("init", "-q", "-b", "main")
        self.commit("base")
        always = unittest.mock.patch.object(tool, "ALWAYS", ("tests/x/test_guard.py",))
        always.start()
        self.addCleanup(always.stop)

    def policy(self, mode: str = "on", *, kill: bool = False) -> None:
        entry = {tool.CORE: {"mode": mode}}
        text = json.dumps({"kill_switch": kill, "repositories": entry})
        self.write(tool.POLICY, text)

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def git(self, *arguments: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        subprocess.run(
            ["git", "-C", str(self.root), *identity, *arguments],
            check=True, capture_output=True,
        )  # fmt: skip

    def commit(self, message: str) -> None:
        self.git("add", "--all")
        self.git("commit", "-q", "-m", message)

    def pull_request(self, path: str, text: str) -> None:
        """HEAD becomes GitHub's merge commit of a change to ``path``."""

        self.git("checkout", "-q", "-b", "change")
        self.write(path, text)
        self.commit("change")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "change")

    def selected(self, lane: str, event: str = "pull_request") -> list[str]:
        return tool.select(self.root, lane, event)[0]

    def test_a_narrow_change_runs_its_tests_and_the_always_run_ones(self) -> None:
        self.pull_request("app.py", "VALUE = 2\n")
        self.assertEqual(
            ["tests/x/test_app.py", "tests/x/test_guard.py"], self.selected(tool.UNIT)
        )
        self.assertEqual(["tests/x/test_fast.py"], self.selected(tool.REPO))

    def test_a_documentation_change_runs_only_the_always_run_ones(self) -> None:
        self.pull_request("docs/note.md", "two\n")
        self.assertEqual(["tests/x/test_guard.py"], self.selected(tool.UNIT))

    def test_a_module_that_lists_files_always_runs(self) -> None:
        # It may judge a file it never names.
        scan = "import unittest\nFILES = list(ROOT.rglob('*'))\n"
        self.write("tests/x/test_other.py", scan)
        self.commit("a tree scanner")
        self.pull_request("docs/note.md", "two\n")
        self.assertIn("tests/x/test_other.py", self.selected(tool.UNIT))

    def test_a_changed_test_is_selected(self) -> None:
        self.pull_request("tests/x/test_other.py", "import unittest  # changed\n")
        self.assertIn("tests/x/test_other.py", self.selected(tool.UNIT))

    def test_shared_configuration_and_the_machinery_run_the_whole_lane(self) -> None:
        for path in ("requirements-ci.txt", "tools/pr_test_scope.py"):
            with self.subTest(path=path):
                old = self.root / path
                text = old.read_text("utf-8") if old.exists() else ""
                self.pull_request(path, text + "# changed\n")
                self.assertEqual(self.UNIT, self.selected(tool.UNIT))
                self.git("branch", "-q", "-D", "change")

    def test_every_other_event_runs_the_whole_lane(self) -> None:
        self.pull_request("app.py", "VALUE = 2\n")
        for event in ("merge_group", "push", "workflow_dispatch", ""):
            with self.subTest(event=event):
                self.assertEqual(self.UNIT, self.selected(tool.UNIT, event))

    def test_the_policy_and_its_kill_switch_turn_it_off(self) -> None:
        self.pull_request("app.py", "VALUE = 2\n")
        for mode, kill in (("shadow", False), ("off", False), ("on", True)):
            with self.subTest(mode=mode, kill=kill):
                self.policy(mode, kill=kill)
                self.assertEqual(self.UNIT, self.selected(tool.UNIT))
        (self.root / tool.POLICY).unlink()
        self.assertEqual(self.UNIT, self.selected(tool.UNIT))

    def test_core_ships_it_on(self) -> None:
        self.assertTrue(tool.scoping_on(ROOT))

    def test_doubt_runs_the_whole_lane(self) -> None:
        self.assertEqual(self.UNIT, self.selected(tool.UNIT))  # no merge commit
        self.pull_request("app.py", "VALUE = 2\n")
        for answer in (
            "not json",
            '{"mode": "scoped", "reason": "", "selected": ["tests/z/test_z.py"]}',
        ):
            with self.subTest(answer=answer):
                self.write("tools/pr_test_scope.py", f"print({answer!r})\n")
                self.assertEqual(self.UNIT, self.selected(tool.UNIT))
        (self.root / "tools/pr_test_scope.py").unlink()
        self.assertEqual(self.UNIT, self.selected(tool.UNIT))

    def test_a_lane_nothing_selects_is_whole_never_empty(self) -> None:
        self.write("Repo.mk", "REPO_TEST_FAST_PATHS := \\\n\ttests/x/test_guard.py\n")
        self.commit("fast paths elsewhere")
        self.pull_request("app.py", "VALUE = 2\n")
        self.assertEqual(self.REPO, self.selected(tool.REPO))

    def test_the_command_prints_one_output_line(self) -> None:
        self.pull_request("app.py", "VALUE = 2\n")
        out, summary = io.StringIO(), self.root / "summary.md"
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_STEP_SUMMARY": str(summary)}
        with (
            unittest.mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(0, tool.main(["--select", tool.UNIT], root=self.root))
        self.assertEqual(
            "modules=tests/x/test_app.py tests/x/test_guard.py\n", out.getvalue()
        )
        self.assertIn("2 of 3 modules", summary.read_text("utf-8"))

    def recorded(self, lane: str, event: str = "pull_request") -> dict[str, object]:
        target = self.root / "out" / f"{lane}.json"
        env = {"GITHUB_EVENT_NAME": event, tool.SELECTION_RECORD_ENV: str(target)}
        with (
            unittest.mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(0, tool.main(["--select", lane], root=self.root))
        loaded: dict[str, object] = json.loads(target.read_text("utf-8"))
        return loaded

    def tree(self) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD^{tree}"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    def test_the_selection_is_also_recorded_as_data(self) -> None:
        case = (
            "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): ...\n"
        )
        self.write("tests/x/test_other.py", case + "    def test_b(self): ...\n")
        self.write("tests/x/test_guard.py", case)
        self.commit("tests to count")
        self.pull_request("app.py", "VALUE = 2\n")
        record = self.recorded(tool.UNIT)
        self.assertEqual(
            {
                "schema": tool.SELECTION_SCHEMA,
                "lane": tool.UNIT,
                "event": "pull_request",
                "tree": self.tree(),
                "selected": 2,
                "total": 3,
                "full": False,
                "reason": record["reason"],
                "not_selected": ["tests/x/test_other.py"],
                "tests_defined": {"selected": 1, "total": 3},
            },
            record,
        )
        self.assertIn("1 changed path", str(record["reason"]))

    def test_a_whole_lane_is_recorded_full(self) -> None:
        self.pull_request("app.py", "VALUE = 2\n")
        record = self.recorded(tool.UNIT, "push")
        self.assertEqual(
            (3, 3, True), (record["selected"], record["total"], record["full"])
        )
        self.assertEqual([], record["not_selected"])
        self.assertEqual("push", record["event"])

    def test_an_uncountable_module_or_unwritable_record_never_fails_the_lane(
        self,
    ) -> None:
        self.write("tests/x/test_other.py", "def broken(:\n")
        self.commit("a module no parser reads")
        self.pull_request("app.py", "VALUE = 2\n")
        self.assertIsNone(self.recorded(tool.UNIT)["tests_defined"])
        blocked = self.root / "blocked"
        blocked.write_text("a file, not a folder", "utf-8")
        env = {
            "GITHUB_EVENT_NAME": "pull_request",
            tool.SELECTION_RECORD_ENV: str(blocked / "x.json"),
        }
        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(0, tool.main(["--select", tool.UNIT], root=self.root))
        self.assertTrue(out.getvalue().startswith("modules=tests/x/test_app.py"))
        self.assertIn("selection not recorded", err.getvalue())

    def test_the_always_run_modules_are_cores_own(self) -> None:
        lanes = tool.parse((ROOT / tool.MANIFEST).read_text(encoding="utf-8"))
        known = set(lanes[tool.REPO]) | set(lanes[tool.UNIT])
        self.assertLessEqual(set(self.always_shipped()), known)
        fast = tool.fast_paths(ROOT)
        self.assertLessEqual(fast, known)
        self.assertGreater(len(fast), 5)
        for lane in tool.LANES:
            self.assertTrue(set(lanes[lane]) & (set(self.always_shipped()) | fast))

    @staticmethod
    def always_shipped() -> tuple[str, ...]:
        text = (ROOT / "tools" / "render_test_modules.py").read_text(encoding="utf-8")
        return tuple(tool.MODULE.findall(text.split("ALWAYS = (")[1].split(")")[0]))


if __name__ == "__main__":
    unittest.main()
