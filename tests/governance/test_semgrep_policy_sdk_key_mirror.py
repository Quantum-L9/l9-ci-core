"""Old and new SDK pins classify every L9-owned SDK rule the same way (M-124).

An SDK Semgrep finding is classified by its ``provider_rule_id``, looked up
exactly in ``rules`` (l9-ci-sdk ``l9_ci/policy/model.py``); a miss takes the
blocking default. Through l9-ci-sdk 342f80b that id is Semgrep's ``check_id``,
which prefixes the rule's own id with the dotted path of its rules directory as
checked out under ``.l9/runtime/sdk/source``:

    l9.runtime.sdk.source.l9_ci.rulesets.semgrep.python.<rule id>

SDK-156R makes it location-independent, relative to the ruleset root:

    l9_ci.rulesets.semgrep.python.<rule id>

Until the SDK pin advances, Core must classify both. Every runtime-form key
therefore carries exactly one normalized mirror with the identical
``policy_key`` and ``mode``; nothing else changes, and an id the policy does
not name still blocks. The runtime-form keys are dropped in a later lane.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / ".github" / "actions" / "resolve-governance" / "semgrep-policy.yaml"
RUNTIME_PREFIX = "l9.runtime.sdk.source."
NORMALIZED_PREFIX = "l9_ci.rulesets.semgrep."
# The exact ids both sides pin (SDK-156R pins the same normalized string).
BROAD_EXCEPT_RUNTIME = "l9.runtime.sdk.source.l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except"
BROAD_EXCEPT_NORMALIZED = (
    "l9_ci.rulesets.semgrep.python.l9.baseline.python.broad-except"
)


def _normalized(runtime_key: str) -> str:
    """The suffix from the ruleset-root marker, as the SDK normalizes provider_rule_id."""
    return runtime_key[runtime_key.index(NORMALIZED_PREFIX) :]


def _classify(policy: dict, provider_rule_id: str) -> tuple[str | None, str]:
    """The SDK's lookup: exact provider_rule_id match, else the default mode."""
    entry = policy["rules"].get(provider_rule_id)
    if entry is None:
        return None, policy["defaults"]["mode"]
    return entry["policy_key"], entry["mode"]


class SdkKeyMirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = json.loads(POLICY.read_text(encoding="utf-8"))
        self.rules = self.policy["rules"]
        self.runtime_keys = sorted(
            k for k in self.rules if k.startswith(RUNTIME_PREFIX)
        )
        self.normalized_keys = sorted(
            k for k in self.rules if k.startswith(NORMALIZED_PREFIX)
        )

    def test_the_policy_classifies_sdk_rules(self) -> None:
        self.assertTrue(
            self.runtime_keys, "no runtime-form SDK key: the mirror check is vacuous"
        )

    def test_every_runtime_key_has_exactly_one_mirror(self) -> None:
        self.assertEqual(
            self.normalized_keys,
            sorted(_normalized(k) for k in self.runtime_keys),
        )
        for key in self.runtime_keys:
            with self.subTest(rule=key):
                self.assertTrue(_normalized(key).startswith(NORMALIZED_PREFIX))

    def test_both_forms_resolve_to_one_policy_key_and_mode(self) -> None:
        for key in self.runtime_keys:
            with self.subTest(rule=key):
                old = _classify(self.policy, key)
                new = _classify(self.policy, _normalized(key))
                self.assertIsNotNone(old[0])
                self.assertEqual(old, new)
                self.assertEqual(self.rules[key], self.rules[_normalized(key)])

    def test_the_broad_except_hygiene_rule_stays_advisory_in_both_forms(self) -> None:
        self.assertEqual(_normalized(BROAD_EXCEPT_RUNTIME), BROAD_EXCEPT_NORMALIZED)
        for rule_id in (BROAD_EXCEPT_RUNTIME, BROAD_EXCEPT_NORMALIZED):
            with self.subTest(rule=rule_id):
                self.assertEqual(
                    _classify(self.policy, rule_id),
                    ("hygiene.python.broad-except", "advisory"),
                )

    def test_an_unclassified_id_still_blocks(self) -> None:
        for rule_id in (
            NORMALIZED_PREFIX + "python.l9.baseline.python.not-a-classified-rule",
            RUNTIME_PREFIX + "l9_ci.rulesets.semgrep.python.l9.not-a-classified-rule",
            "l9.baseline.python.broad-except",
        ):
            with self.subTest(rule=rule_id):
                self.assertEqual(_classify(self.policy, rule_id), (None, "blocking"))

    def test_mirrors_add_no_other_classification(self) -> None:
        others = sorted(
            k
            for k in self.rules
            if not k.startswith(RUNTIME_PREFIX) and not k.startswith(NORMALIZED_PREFIX)
        )
        self.assertEqual(
            others,
            sorted(
                [
                    "python.lang.security.audit.dangerous-subprocess-use-tainted-env-args."
                    "dangerous-subprocess-use-tainted-env-args",
                    "python.lang.security.audit.logging.logger-credential-leak."
                    "python-logger-credential-disclosure",
                    "python.lang.security.audit.insecure-file-permissions."
                    "insecure-file-permissions",
                ]
            ),
        )
        self.assertEqual("blocking", self.policy["defaults"]["mode"])
        self.assertEqual("4", self.policy["metadata"]["version"])


if __name__ == "__main__":
    unittest.main()
