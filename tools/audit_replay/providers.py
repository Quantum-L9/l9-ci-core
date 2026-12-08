"""Provider-neutral audit adapters: deterministic fixtures, or an opt-in live call.

No qualified provider-neutral inference or budget mechanism exists in the
campaign repositories that Core can import. Cursor-Governance's
``environment/program-execution/peer_execution/inference_route.py`` routes a
Program Execution worker's backend, binds ``DEEPSEEK_API_KEY`` in-process, and
lives in an eviction target (CANONICAL_LAW ``PUBLISH_ASSURANCE_DECOUPLING_V1``
item 5), so this module is the minimal adapter the C2 brief allows instead.

The live adapter is reached only through ``--live``. It reads the credential
from the environment variable the provider configuration names, never from a
file or an argument, and never writes it anywhere. Without it the run is
BLOCKED, not silently downgraded to fixtures.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .corpus import confined

PROVIDERS_SCHEMA = "l9.audit-replay-providers.v1"
FIXTURES_SCHEMA = "l9.audit-replay-fixtures.v1"

SYSTEM_PROMPT = (
    "You audit one pull request diff for correctness defects against its "
    "stated objective. Report only concrete, falsifiable defects. Answer with "
    'one JSON object: {"findings": [{"subject": "<repository-relative path>", '
    '"claim": "<one sentence>"}]}. An empty list means you found nothing.'
)


class ProviderError(RuntimeError):
    """A provider could not produce a usable response."""


class ProviderBlocked(ProviderError):
    """A live run lacks what it needs (credential, endpoint, checkout)."""


@dataclass(frozen=True)
class ModelFinding:
    subject: str
    claim: str


@dataclass(frozen=True)
class ReviewRequest:
    case_id: str
    repository: str
    pr: int
    base_sha: str
    head_sha: str
    diff: str


@dataclass(frozen=True)
class ReviewResponse:
    findings: tuple[ModelFinding, ...]
    prompt_tokens: int
    completion_tokens: int
    latency_seconds: float


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    endpoint: str
    model: str
    credential_env: str
    input_usd_per_million: float
    output_usd_per_million: float
    max_diff_chars: int

    def cost_usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.input_usd_per_million
            + completion_tokens * self.output_usd_per_million
        ) / 1_000_000


class Provider(Protocol):
    config: ProviderConfig

    def review(self, request: ReviewRequest) -> ReviewResponse: ...


def load_configs(path: Path) -> dict[str, ProviderConfig]:
    document = json.loads(confined(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema") != PROVIDERS_SCHEMA:
        raise ProviderError(f"{path}: schema must be {PROVIDERS_SCHEMA}")
    configs = {}
    for name, raw in document["providers"].items():
        price = raw["usd_per_million_tokens"]
        configs[name] = ProviderConfig(
            name=name,
            endpoint=str(raw["endpoint"]),
            model=str(raw["model"]),
            credential_env=str(raw["credential_env"]),
            input_usd_per_million=float(price["input"]),
            output_usd_per_million=float(price["output"]),
            max_diff_chars=int(raw["max_diff_chars"]),
        )
    return configs


def _findings(raw: object, where: str) -> tuple[ModelFinding, ...]:
    if not isinstance(raw, dict) or not isinstance(raw.get("findings"), list):
        raise ProviderError(f"{where}: response has no findings list")
    found = []
    for item in raw["findings"]:
        if not (
            isinstance(item, dict)
            and isinstance(item.get("subject"), str)
            and isinstance(item.get("claim"), str)
        ):
            raise ProviderError(f"{where}: finding needs subject and claim")
        found.append(ModelFinding(subject=item["subject"], claim=item["claim"]))
    return tuple(found)


class FixtureProvider:
    """Replays recorded responses; no network, fully deterministic."""

    def __init__(self, config: ProviderConfig, fixtures: dict[str, object]) -> None:
        self.config = config
        self._responses = fixtures

    def review(self, request: ReviewRequest) -> ReviewResponse:
        raw = self._responses.get(request.case_id)
        if not isinstance(raw, dict):
            raise ProviderError(
                f"{self.config.name}: no fixture for case {request.case_id}"
            )
        return ReviewResponse(
            findings=_findings(raw, f"{self.config.name}/{request.case_id}"),
            prompt_tokens=int(raw["prompt_tokens"]),
            completion_tokens=int(raw["completion_tokens"]),
            latency_seconds=float(raw["latency_seconds"]),
        )


def load_fixtures(
    path: Path, configs: dict[str, ProviderConfig]
) -> dict[str, Provider]:
    document = json.loads(confined(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema") != FIXTURES_SCHEMA:
        raise ProviderError(f"{path}: schema must be {FIXTURES_SCHEMA}")
    responses = document["responses"]
    providers: dict[str, Provider] = {}
    for name, config in configs.items():
        providers[name] = FixtureProvider(config, dict(responses.get(name, {})))
    return providers


class LiveChatProvider:
    """One chat-completions call per case (OpenAI-format request and response).

    Request and response field names follow the providers' published API
    references (DeepSeek ``/chat/completions``; Mistral ``/v1/chat/completions``):
    ``model``, ``messages``, ``temperature``, ``response_format``;
    ``choices[0].message.content`` and ``usage.prompt_tokens`` /
    ``usage.completion_tokens``. No live call has been made from this lane.
    """

    def __init__(self, config: ProviderConfig, timeout_seconds: float = 300.0) -> None:
        self.config = config
        self._timeout = timeout_seconds
        if not os.environ.get(config.credential_env):
            raise ProviderBlocked(
                f"{config.name}: credential {config.credential_env} is not bound "
                f"for {config.endpoint}"
            )

    def review(self, request: ReviewRequest) -> ReviewResponse:
        diff = request.diff[: self.config.max_diff_chars]
        body = {
            "model": self.config.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Repository {request.repository}, pull request "
                        f"#{request.pr}, base {request.base_sha}, head "
                        f"{request.head_sha}. Diff:\n{diff}"
                    ),
                },
            ],
        }
        token = os.environ.get(self.config.credential_env, "")
        http = urllib.request.Request(
            self.config.endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        started = time.monotonic()
        with urllib.request.urlopen(http, timeout=self._timeout) as reply:
            payload = json.loads(reply.read().decode("utf-8"))
        latency = time.monotonic() - started
        where = f"{self.config.name}/{request.case_id}"
        try:
            content = json.loads(payload["choices"][0]["message"]["content"])
            usage = payload["usage"]
            return ReviewResponse(
                findings=_findings(content, where),
                prompt_tokens=int(usage["prompt_tokens"]),
                completion_tokens=int(usage["completion_tokens"]),
                latency_seconds=latency,
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ProviderError(f"{where}: unusable response ({error})") from error
