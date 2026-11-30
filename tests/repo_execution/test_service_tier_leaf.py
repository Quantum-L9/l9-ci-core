"""The optional repo-test-services leaf (AGENTS.md §54).

Admission is unchanged: the leaf is not a required leaf of any facade, so a
consumer without it stays admitted byte-for-byte. The dormant service tier
proves the leaf with the same ``implemented_leaves`` admission uses before it
would run ``make repo-test-services``.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from v2_fixtures import logging_repo_mk, write_consumer  # noqa: E402

from l9_repo.contract import (  # noqa: E402
    ContractError,
    RepositoryExecution,
    required_leaves,
    validate_repo_mk_text,
)

ROOT = pathlib.Path(__file__).resolve().parents[2]
RESOLVE = ROOT / ".github" / "actions" / "resolve-service-tier" / "service_tier.py"
spec = importlib.util.spec_from_file_location("resolve_service_tier_leaf", RESOLVE)
assert spec is not None and spec.loader is not None
tier = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tier
spec.loader.exec_module(tier)

LEAF = "repo-test-services"
WITH_LEAF = (
    ".PHONY: repo-test-services\n"
    "repo-test-services:\n"
    '\tCEG_REQUIRE_INTEGRATION=1 python -m pytest -m "integration or performance" '
    "tests/integration tests/performance -p no:xdist --timeout=300\n"
)


class ServiceTierLeafTests(unittest.TestCase):
    def test_the_leaf_is_not_required_by_any_facade(self) -> None:
        for facade in ("make-v1", "make-v2"):
            self.assertNotIn(LEAF, required_leaves(facade))

    def test_a_consumer_without_the_leaf_is_admitted_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            write_consumer(root)
            RepositoryExecution(root).validate()
            with self.assertRaisesRegex(
                ContractError, "missing the service-tier target"
            ):
                tier.check_leaf((root / "Repo.mk").read_text(encoding="utf-8"))

    def test_a_consumer_with_the_leaf_is_admitted_and_the_leaf_checks(self) -> None:
        text = logging_repo_mk(extra="\n" + WITH_LEAF)
        validate_repo_mk_text(text)
        tier.check_leaf(text)

    def test_a_leaf_that_does_nothing_is_a_contract_failure(self) -> None:
        cases = {
            "must be declared .PHONY": WITH_LEAF.replace(
                ".PHONY: repo-test-services\n", ""
            ),
            "no unconditional recipe": ".PHONY: repo-test-services\nrepo-test-services:\n",
            "missing the service-tier target": (
                ".PHONY: repo-test-services\nifdef NEVER\nrepo-test-services:\n\t@pytest\nendif\n"
            ),
        }
        for reason, text in cases.items():
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(ContractError, reason),
            ):
                tier.check_leaf(text)

    def test_check_leaf_mode_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            saved = os.environ.get("L9_REPOSITORY_WORKSPACE")
            os.environ["L9_REPOSITORY_WORKSPACE"] = str(root)
            try:
                self.assertEqual(1, tier.main(["--check-leaf"]))
                (root / "Repo.mk").write_text(WITH_LEAF, encoding="utf-8")
                self.assertEqual(0, tier.main(["--check-leaf"]))
            finally:
                if saved is None:
                    os.environ.pop("L9_REPOSITORY_WORKSPACE", None)
                else:
                    os.environ["L9_REPOSITORY_WORKSPACE"] = saved


if __name__ == "__main__":
    unittest.main()
