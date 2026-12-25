"""Which private producers a consumer's bindings may read, by Core's policy.

A ``library``, ``contract`` or ``deployed`` binding reads its producer's release
with the consumer's own token, which reaches a public producer and no private one.
Core's ``.l9/binding-defaults.yaml`` ``private_producers`` therefore names each
(consumer, producer) pair the read-only producer token may cover. A consumer that
only declares a private producer gets no token and stays blocked: the grant is
Core's, never the consumer file's (AGENTS.md section 91).
"""

from __future__ import annotations

import pathlib
from typing import Any

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = ROOT / ".l9" / "binding-defaults.yaml"
POLICY_KEY = "private_producers"
KEYS = ("consumer", "producer")


class PolicyInvalid(Exception):
    """Core's policy cannot be read; no private producer is admitted."""


def pairs(policy: pathlib.Path = POLICY) -> frozenset[tuple[str, str]]:
    """Every admitted (consumer, producer), lower-cased; raises on a malformed list."""
    try:
        document: Any = yaml.safe_load(policy.read_text(encoding="utf-8"))
        entries = document.get(POLICY_KEY, [])
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError) as error:
        raise PolicyInvalid(f"{policy} is not readable: {error}") from error
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict)
        and set(entry) == set(KEYS)
        and all(
            isinstance(value, str) and value.count("/") == 1 for value in entry.values()
        )
        for entry in entries
    ):
        raise PolicyInvalid(f"{policy} {POLICY_KEY} must be a list of {list(KEYS)}")
    return frozenset(
        (entry["consumer"].lower(), entry["producer"].lower()) for entry in entries
    )


def admitted(
    consumer: str | None, producer: str, policy: pathlib.Path = POLICY
) -> bool:
    """Whether Core lets ``consumer``'s bindings read ``producer`` privately."""
    if consumer is None:
        return False
    return (consumer.lower(), producer.lower()) in pairs(policy)
