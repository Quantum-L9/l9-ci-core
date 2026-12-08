#!/usr/bin/env python3
"""Replay confirmed audit findings against CI alone, CI + DeepSeek, CI + Mistral.

    python3 tools/audit_replay/replay.py --corpus <manifest.json> [--dry-run]
    python3 tools/audit_replay/replay.py --corpus <manifest.json> --live \\
        --checkout Quantum-L9/Cursor-Governance=<checkout>

``--dry-run`` (the default) answers every provider from recorded fixtures and
opens no socket; its numbers describe the fixtures, not the providers. ``--live``
calls each provider once per case and needs the credentials the provider
configuration names, plus a checkout holding each case's base and head.
Output is Markdown, or JSON with ``--format json``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "audit_replay"

from .corpus import FULL_SHA, Case, Corpus, CorpusError, confined, load  # noqa: E402
from .providers import (  # noqa: E402
    LiveChatProvider,
    Provider,
    ProviderError,
    ReviewRequest,
    load_configs,
    load_fixtures,
)
from .scoring import score  # noqa: E402

HERE = Path(__file__).resolve().parent
DEFAULT_PROVIDERS = HERE / "providers.v1.json"
DEFAULT_FIXTURES = HERE / "fixtures" / "dry_run.v1.json"
ARMS = ("ci", "ci+deepseek", "ci+mistral")


@dataclass
class ArmMetrics:
    arm: str
    witnessed: int = 0
    matched: int = 0
    unique: int = 0
    missed: int = 0
    false_positives: int = 0
    unwitnessed_matches: int = 0
    duplicates: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    wall_seconds: float = 0.0
    wall_unknown_cases: int = 0
    avoided_repair: list[str] = field(default_factory=list)
    matched_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "arm": self.arm,
            "witnessed_findings": self.witnessed,
            "matched": self.matched,
            "unique_reproducible": self.unique,
            "missed": self.missed,
            "false_positives": self.false_positives,
            "unwitnessed_matches": self.unwitnessed_matches,
            "duplicates": self.duplicates,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "wall_seconds": round(self.wall_seconds, 3),
            "wall_unknown_cases": self.wall_unknown_cases,
            "avoided_downstream_repair": list(self.avoided_repair),
            "matched_ids": list(self.matched_ids),
        }


def _ci_arm(corpus: Corpus) -> ArmMetrics:
    metrics = ArmMetrics(arm="ci")
    for case in corpus.cases:
        if case.ci_wall_seconds is None:
            metrics.wall_unknown_cases += 1
        else:
            metrics.wall_seconds += case.ci_wall_seconds
        for finding in case.findings:
            if not finding.scorable:
                continue
            metrics.witnessed += 1
            if finding.ci_detected:
                metrics.matched += 1
                metrics.matched_ids.append(f"{case.id}/{finding.id}")
            else:
                metrics.missed += 1
    return metrics


def _diff(case: Case, checkouts: Mapping[str, Path]) -> str:
    root = checkouts.get(case.repository)
    if root is None:
        return ""
    for sha in (case.base_sha, case.audited_head):
        if not FULL_SHA.fullmatch(sha):
            raise CorpusError(f"{case.id}: {sha!r} is not a full commit sha")
    revision_range = f"{case.base_sha}...{case.audited_head}"
    return subprocess.run(
        ["git", "-C", str(confined(root)), "diff", "--end-of-options", revision_range],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _model_arm(
    corpus: Corpus,
    arm: str,
    provider: Provider,
    checkouts: Mapping[str, Path],
) -> ArmMetrics:
    metrics = _ci_arm(corpus)
    metrics.arm = arm
    for case in corpus.cases:
        response = provider.review(
            ReviewRequest(
                case_id=case.id,
                repository=case.repository,
                pr=case.pr,
                base_sha=case.base_sha,
                head_sha=case.audited_head,
                diff=_diff(case, checkouts),
            )
        )
        metrics.prompt_tokens += response.prompt_tokens
        metrics.completion_tokens += response.completion_tokens
        metrics.cost_usd += provider.config.cost_usd(
            response.prompt_tokens, response.completion_tokens
        )
        metrics.wall_seconds += response.latency_seconds
        result = score(case, response.findings)
        metrics.false_positives += len(result.false_positives)
        metrics.unwitnessed_matches += len(result.unwitnessed)
        metrics.duplicates += result.duplicates
        by_id = {f.id: f for f in case.findings}
        for fid in result.matched:
            finding = by_id[fid]
            if finding.ci_detected:
                continue
            metrics.matched += 1
            metrics.missed -= 1
            metrics.unique += 1
            metrics.matched_ids.append(f"{case.id}/{fid}")
            if finding.downstream_repair:
                metrics.avoided_repair.append(f"{case.id}/{fid}")
    return metrics


def replay(
    corpus: Corpus,
    providers: Mapping[str, Provider],
    checkouts: Mapping[str, Path] | None = None,
) -> list[ArmMetrics]:
    checkouts = checkouts or {}
    rows = [_ci_arm(corpus)]
    for arm in ARMS[1:]:
        name = arm.split("+", 1)[1]
        rows.append(_model_arm(corpus, arm, providers[name], checkouts))
    return rows


def render(corpus: Corpus, rows: Sequence[ArmMetrics], mode: str) -> str:
    lines = [
        f"#### Audit replay: corpus {corpus.version}, {len(corpus.cases)} cases, "
        f"mode {mode}",
        "",
    ]
    if mode == "dry-run":
        lines += [
            "DRY RUN: provider rows replay recorded fixture responses. They test "
            "the harness and are not measurements of any provider.",
            "",
        ]
    lines += [
        "| Arm | Witnessed | Matched | Unique | Missed | False positives "
        "| Unwitnessed | Cost (USD) | Wall (s) | Avoided repair |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        wall = f"{row.wall_seconds:.1f}"
        if row.wall_unknown_cases:
            wall += f" (+{row.wall_unknown_cases} unknown)"
        fp = "n/a" if row.arm == "ci" else str(row.false_positives)
        avoided = ", ".join(row.avoided_repair) or "not recorded"
        lines.append(
            f"| {row.arm} | {row.witnessed} | {row.matched} | {row.unique} "
            f"| {row.missed} | {fp} | {row.unwitnessed_matches} "
            f"| {row.cost_usd:.6f} | {wall} | {avoided} |"
        )
    return "\n".join(lines) + "\n"


def _checkouts(values: Sequence[str]) -> dict[str, Path]:
    result = {}
    for value in values:
        repository, _, path = value.partition("=")
        if not path:
            raise ProviderError(f"--checkout {value!r} is not REPOSITORY=PATH")
        result[repository] = confined(Path(path))
    return result


def main(argv: list[str] | None = None) -> int:
    doc = __doc__ or "audit replay"
    parser = argparse.ArgumentParser(description=doc.splitlines()[0])
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--providers", type=Path, default=DEFAULT_PROVIDERS)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True)
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--checkout", action="append", default=[])
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    try:
        corpus = load(args.corpus)
        configs = load_configs(args.providers)
        providers: dict[str, Provider]
        if args.live:
            checkouts = _checkouts(args.checkout)
            missing = sorted({c.repository for c in corpus.cases} - set(checkouts))
            if missing:
                raise ProviderError(f"--live needs --checkout for {missing}")
            providers = {name: LiveChatProvider(cfg) for name, cfg in configs.items()}
        else:
            checkouts = {}
            providers = load_fixtures(args.fixtures, configs)
        rows = replay(corpus, providers, checkouts)
    except (ProviderError, OSError, KeyError, ValueError) as error:
        print(f"audit-replay: {error}", file=sys.stderr)
        return 2
    mode_name = "live" if args.live else "dry-run"
    if args.format == "json":
        payload = {
            "schema": "l9.audit-replay-result.v1",
            "corpus_version": corpus.version,
            "mode": mode_name,
            "arms": [row.as_dict() for row in rows],
        }
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render(corpus, rows, mode_name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
