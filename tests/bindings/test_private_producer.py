"""A private producer is read with Core's grant or not at all (AGENTS.md section 91)."""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import (  # noqa: E402
    converge,
    model,
    private_producer,
    remote,
    workflow_ref,
)

GOVERNANCE = "Quantum-L9/Cursor-Governance"
STATE = {
    "id": "state-client",
    "producer": "Quantum-L9/l9-state",
    "channel": "v0",
    "class": "contract",
    "file": "ops/config/state-binding.json",
    "fields": {
        "version": "state.expected_package_version",
        "revision": "state.ref",
    },
    "proof": ".github/workflows/state-client-install.yml",
}
PUBLIC = {
    **STATE,
    "id": "memory",
    "producer": "Quantum-L9/l9-graphiti-memory",
    "channel": "v3",
}


def parse(*bindings: dict, consumer: str = GOVERNANCE) -> model.Bindings:
    return model.parse(
        {"schema": model.SCHEMA, "consumer": consumer, "bindings": list(bindings)}
    )


class PrivateProducerTests(unittest.TestCase):
    def tokens(self, binding: dict, consumer: str = GOVERNANCE) -> list[str | None]:
        """Every token the producer was asked with; the read itself is refused."""
        seen: list[str | None] = []

        def refused(repository: str, channel: str, token: str | None = None) -> None:
            seen.append(token)
            raise remote.RemoteError(f"{repository} {channel} is not read here")

        with mock.patch.object(converge, "channel_head", side_effect=refused):
            verdict = converge.evaluate(
                parse(binding, consumer=consumer).bindings[0],
                pathlib.Path("."),
                "consumer-token",
                consumer=consumer,
                producer_token="producer-token",
            )
        self.assertEqual(converge.BLOCKED, verdict.state)
        return seen

    def test_only_the_admitted_pair_gets_the_producer_token(self) -> None:
        self.assertEqual(["producer-token"], self.tokens(STATE))
        self.assertEqual(["consumer-token"], self.tokens(PUBLIC))
        self.assertEqual(["consumer-token"], self.tokens(STATE, "Quantum-L9/SEO-Bot"))

    def test_the_token_covers_the_admitted_producer_and_no_other(self) -> None:
        self.assertEqual(
            ["Quantum-L9/l9-state"], workflow_ref.producers(parse(STATE, PUBLIC))
        )
        other = parse(STATE, PUBLIC, consumer="Quantum-L9/SEO-Bot")
        self.assertEqual([], workflow_ref.producers(other))

    def test_a_malformed_list_admits_nothing(self) -> None:
        for body in (
            "private_producers: Quantum-L9/l9-state",
            "private_producers: [{consumer: a/b}]",
            "private_producers: [{consumer: a/b, producer: c}]",
            "private_producers: [{consumer: a/b, producer: c/d, why: x}]",
            "[",
        ):
            with self.subTest(body), tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder) / "policy.yaml"
                path.write_text(body, encoding="utf-8")
                with self.assertRaises(private_producer.PolicyInvalid):
                    private_producer.pairs(path)

    def test_a_policy_that_cannot_be_read_blocks_the_binding(self) -> None:
        with mock.patch.object(
            private_producer,
            "admitted",
            side_effect=private_producer.PolicyInvalid("unreadable"),
        ):
            verdict = converge.evaluate(
                parse(STATE).bindings[0], pathlib.Path("."), "t", consumer=GOVERNANCE
            )
        self.assertEqual(
            (converge.BLOCKED, "unreadable"), (verdict.state, verdict.detail)
        )

    def test_no_refresh_command_inherits_the_token(self) -> None:
        with (
            mock.patch.dict(os.environ, {converge.PRODUCER_TOKEN_VARIABLE: "secret"}),
            tempfile.TemporaryDirectory() as folder,
        ):
            converge.main(["--workspace", folder, "--consumer", GOVERNANCE, "plan"])
            self.assertNotIn(converge.PRODUCER_TOKEN_VARIABLE, os.environ)


if __name__ == "__main__":
    unittest.main()
