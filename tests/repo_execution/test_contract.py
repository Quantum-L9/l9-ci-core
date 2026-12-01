"""The V2 repository-execution contract is exactly three declarative fields."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from v2_fixtures import ROOT, v2_contract  # noqa: E402

from l9_repo.contract import (  # noqa: E402
    FACADE_PHASES,
    FACADE_TEMPLATES,
    PHASES,
    PR_TEST_BUDGET_CEILING_SECONDS,
    ContractError,
    declared_test_budget,
    load_contract,
    validate_v2_contract_data,
)

BRIDGE = ROOT / ".github" / "actions" / "run-repository-verification" / "run.py"


class ContractShapeTests(unittest.TestCase):
    def test_exact_three_field_declaration_is_accepted(self) -> None:
        document = v2_contract()
        self.assertIs(document, validate_v2_contract_data(document))

    def test_additional_fields_fail(self) -> None:
        for extra in ("commands", "schema_version", "$schema", "metadata"):
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(ContractError, "unsupported keys"):
                    validate_v2_contract_data(v2_contract(**{extra: 1}))

    def test_missing_fields_fail(self) -> None:
        for missing in ("schema", "facade", "required_phases"):
            with self.subTest(missing=missing):
                document = v2_contract()
                del document[missing]
                with self.assertRaisesRegex(ContractError, "missing keys"):
                    validate_v2_contract_data(document)

    def test_wrong_schema_fails(self) -> None:
        for schema in ("l9.repo-execution/v1", "l9.repo-execution/v3", "", 2):
            with self.subTest(schema=schema):
                with self.assertRaisesRegex(ContractError, "schema must be"):
                    validate_v2_contract_data(v2_contract(schema=schema))

    def test_wrong_or_unsupported_facade_fails(self) -> None:
        for facade in ("make-v9", "MAKE-V1", "", None, ["make-v1"]):
            with self.subTest(facade=facade):
                with self.assertRaisesRegex(ContractError, "unsupported facade"):
                    validate_v2_contract_data(v2_contract(facade=facade))

    def test_wrong_phase_list_fails(self) -> None:
        cases: dict[str, object] = {
            "missing phase": ["setup", "validate", "check"],
            "extra phase": [*PHASES, "lint"],
            "duplicate phase": [*PHASES, "test"],
            "reordered": ["setup", "check", "validate", "test"],
            "not a list": "setup validate check test",
            "tuple-like object": {"0": "setup"},
        }
        for label, phases in cases.items():
            with self.subTest(case=label):
                with self.assertRaisesRegex(ContractError, "required_phases"):
                    validate_v2_contract_data(v2_contract(required_phases=phases))

    def test_non_object_root_fails(self) -> None:
        for document in ([], "make-v1", None, 3):
            with self.subTest(document=document):
                with self.assertRaises(ContractError):
                    validate_v2_contract_data(document)

    def test_released_facades_are_an_explicit_registry(self) -> None:
        self.assertEqual({"make-v1", "make-v2"}, set(FACADE_TEMPLATES))
        for facade, template in FACADE_TEMPLATES.items():
            with self.subTest(facade=facade):
                self.assertTrue(template.is_file(), template)
                self.assertEqual(f"{facade}.mk", template.name)


class ContractFileTests(unittest.TestCase):
    def test_load_contract_rejects_missing_broken_and_non_object_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            path = root / "repo-workflow.json"
            with self.assertRaisesRegex(ContractError, "missing"):
                load_contract(path)
            for text in ("{", "[]", '"make-v1"'):
                with self.subTest(text=text):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(ContractError):
                        load_contract(path)
            path.write_text(json.dumps(v2_contract()), encoding="utf-8")
            self.assertEqual(v2_contract(), load_contract(path))


class BridgeAgreementTests(unittest.TestCase):
    """The admission bridge and the runtime must accept the same documents."""

    def bridge(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("l9_bridge_for_contract", BRIDGE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_bridge_uses_the_runtime_contract_authority(self) -> None:
        # One V2 authority: the bridge binds the runtime's own objects rather
        # than mirroring constants that could drift.
        bridge = self.bridge()
        self.assertEqual(tuple(PHASES), bridge.V2_REQUIRED_PHASES)
        self.assertIs(ContractError, bridge.ContractError)
        self.assertIs(validate_v2_contract_data, bridge.validate_v2_contract_data)
        self.assertIn("make-v1", FACADE_TEMPLATES)

    def test_bridge_and_runtime_agree_on_rejections(self) -> None:
        bridge = self.bridge()
        rejected: list[dict[str, object]] = [
            v2_contract(commands={}),
            v2_contract(facade="make-v9"),
            v2_contract(required_phases=["setup", "check", "validate", "test"]),
            v2_contract(schema="l9.repo-execution/v3"),
        ]
        for document in rejected:
            with self.subTest(document=document):
                with self.assertRaises(ContractError):
                    validate_v2_contract_data(document)
                with self.assertRaises(bridge.ContractError):
                    bridge.classify_contract(document)
        self.assertEqual("v2", bridge.classify_contract(v2_contract()))


class TestBudgetTests(unittest.TestCase):
    """``pr_test_budget_seconds``: the one optional key of the V2 contract."""

    def test_a_valid_budget_is_accepted_and_the_ceiling_is_120(self) -> None:
        self.assertEqual(120, PR_TEST_BUDGET_CEILING_SECONDS)
        for seconds in (1, 60, PR_TEST_BUDGET_CEILING_SECONDS):
            with self.subTest(seconds=seconds):
                document = v2_contract(pr_test_budget_seconds=seconds)
                self.assertIs(document, validate_v2_contract_data(document))
                self.assertEqual(seconds, declared_test_budget(document))

    def test_a_budget_is_accepted_under_make_v2(self) -> None:
        document = v2_contract(
            facade="make-v2",
            required_phases=list(FACADE_PHASES["make-v2"]),
            pr_test_budget_seconds=30,
        )
        self.assertIs(document, validate_v2_contract_data(document))

    def test_each_invalid_budget_is_rejected_naming_the_value(self) -> None:
        for value in (0, -1, 121, "60", True, False, 60.5, None, [60], {"s": 60}):
            with self.subTest(value=value):
                with self.assertRaises(ContractError) as raised:
                    validate_v2_contract_data(v2_contract(pr_test_budget_seconds=value))
                message = str(raised.exception)
                self.assertIn("pr_test_budget_seconds", message)
                self.assertIn(json.dumps(value), message)
                self.assertIn("1 to 120", message)
                with self.assertRaises(ContractError):
                    declared_test_budget(v2_contract(pr_test_budget_seconds=value))

    def test_an_unknown_extra_key_is_still_rejected_beside_a_budget(self) -> None:
        with self.assertRaisesRegex(ContractError, "unsupported keys: commands"):
            validate_v2_contract_data(
                v2_contract(pr_test_budget_seconds=60, commands={})
            )

    def test_the_budget_is_optional_and_the_three_keys_stay_required(self) -> None:
        self.assertIsNone(declared_test_budget(v2_contract()))
        for missing in ("schema", "facade", "required_phases"):
            with self.subTest(missing=missing):
                document = v2_contract(pr_test_budget_seconds=60)
                del document[missing]
                with self.assertRaisesRegex(ContractError, "missing keys"):
                    validate_v2_contract_data(document)

    def test_the_bridge_admits_a_budgeted_contract(self) -> None:
        bridge = BridgeAgreementTests().bridge()
        self.assertEqual(
            "v2", bridge.classify_contract(v2_contract(pr_test_budget_seconds=60))
        )
        with self.assertRaises(bridge.ContractError):
            bridge.classify_contract(v2_contract(pr_test_budget_seconds=121))


if __name__ == "__main__":
    unittest.main()
