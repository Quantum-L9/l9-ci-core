"""Qualification harness for deployed-readiness bindings (CIA-DEPLOYED-READINESS-QUALIFICATION).

Runs the real engine (``tools.l9_bindings``) against real inputs and prints what it
decides. It changes nothing outside the directories it is given: it opens no pull
request (``converge._pr`` and ``converge._auto_merge`` are replaced by recorders) and
pushes only to a local bare ``origin`` it creates itself.

Transport. The readiness read is the one thing the harness may replace, and only with
``--transport curl``: the engine's HTTPS read verifies the *connected* address, and a
sandbox that reaches the internet only through a local HTTPS proxy connects to that
proxy (127.0.0.1), which the engine refuses (see the report, finding F3). The curl
transport keeps the engine's own pre-connect address check (``readiness.check_host``,
real DNS), its 200-only rule, its deadline and its body cap, and moves the bytes with
curl through the sandbox proxy. Every other step (version parsing, release lookup by
``git ls-remote``, release identity over the GitHub REST API, drift, refresh, lock
read-back, field rewrite, branch, commit, push) is the engine's own code.

Usage (from the Core checkout root):

  python3 tests/bindings/qualification/qualify.py \
      [--transport engine|curl] plan <consumer> [--event <file>]
  python3 tests/bindings/qualification/qualify.py \
      [--transport engine|curl] converge <consumer>
  python3 tests/bindings/qualification/qualify.py \
      readiness <url> [--deadline S]
  python3 tests/bindings/qualification/qualify.py \
      redirect <from-url> <to-url>
"""

from __future__ import annotations

import argparse
import io
import json
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.l9_bindings import converge, readiness  # noqa: E402


def curl_fetch(url: str, deadline: float = readiness.TIMEOUT_SECONDS) -> bytes:
    """The engine's read, with curl moving the bytes through the sandbox proxy."""
    if not url.startswith("https://"):
        raise readiness.ReadinessError(f"{url} is not an https:// URL")
    readiness.check_host(url)
    with tempfile.NamedTemporaryFile() as body:
        result = subprocess.run(
            [
                "curl",
                "-sS",
                "--proto",
                "=https",
                "--max-time",
                f"{deadline:g}",
                "--max-filesize",
                str(readiness.MAX_BYTES),
                "-o",
                body.name,
                "-w",
                "%{http_code}",
                "-H",
                "Accept: application/json",
                url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise readiness.ReadinessError(
                f"GET {url} failed: curl exit {result.returncode}"
            )
        status = result.stdout.strip()
        if status != "200":
            raise readiness.ReadinessError(
                f"GET {url} ended with HTTP {status}, not 200"
            )
        return pathlib.Path(body.name).read_bytes()


def _git(cwd: pathlib.Path, *arguments: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=qualify",
            "-c",
            "user.email=qualify@invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _run_main(argv: list[str], stdin_text: str) -> int:
    with mock.patch.object(sys, "stdin", io.StringIO(stdin_text)):
        return converge.main(argv)


def plan(consumer: pathlib.Path, event: pathlib.Path | None) -> int:
    argv = ["--workspace", str(consumer), "--token", "placeholder", "plan", "--json"]
    stdin_text = ""
    if event is not None:
        argv.append("--event")
        stdin_text = event.read_text(encoding="utf-8")
    code = _run_main(argv, stdin_text)
    print(f"exit={code}")
    return code


def converge_fixture(consumer: pathlib.Path) -> int:
    """Converge a consumer for real against a local bare origin; no PR is opened."""
    origin = consumer.parent / f"{consumer.name}-origin.git"
    _git(
        consumer.parent,
        "init",
        "--quiet",
        "--bare",
        "--initial-branch=main",
        str(origin),
    )
    _git(consumer, "remote", "remove", "origin")
    _git(consumer, "remote", "add", "origin", str(origin))
    _git(consumer, "push", "--quiet", "origin", "HEAD:refs/heads/main")
    pulls: list[dict[str, object]] = []

    def record_pr(repository, token, branch, base, title, body):  # type: ignore[no-untyped-def]
        pulls.append(
            {
                "repository": repository,
                "branch": branch,
                "base": base,
                "title": title,
                "body": body,
            }
        )
        return {"number": 0, "node_id": "RECORDED-NOT-OPENED"}

    merges: list[str] = []
    with (
        mock.patch.object(converge, "_pr", record_pr),
        mock.patch.object(converge, "_auto_merge", lambda *a: merges.append("called")),
    ):
        code = _run_main(
            [
                "--workspace",
                str(consumer),
                "--token",
                "placeholder",
                "converge",
                "--json",
            ],
            "",
        )
    print(f"exit={code}")
    print(
        f"pull_requests_recorded={len(pulls)} (none opened) auto_merge_calls={len(merges)}"
    )
    for pull in pulls:
        print(json.dumps({k: v for k, v in pull.items() if k != "body"}))
        print("--- PR body ---")
        print(pull["body"])
    branches = _git(origin, "for-each-ref", "--format=%(refname)").split()
    print(f"origin refs: {branches}")
    for ref in branches:
        if ref.startswith("refs/heads/l9/binding/"):
            name = ref.removeprefix("refs/heads/")
            print(f"--- diff main..{name} (stat) ---")
            print(_git(consumer, "diff", "--stat", f"main..{name}"))
            print(f"--- diff main..{name} (pins) ---")
            print(
                _git(
                    consumer,
                    "diff",
                    "-U0",
                    f"main..{name}",
                    "--",
                    "ops/config/memory-binding.json",
                    "pyproject.toml",
                )
            )
            lock = _git(consumer, "diff", "-U2", f"main..{name}", "--", "uv.lock")
            print("--- uv.lock hunk for l9-graphite-memory ---")
            keep = False
            for line in lock.splitlines():
                if 'name = "l9-graphite-memory"' in line:
                    keep = True
                if keep:
                    print(line)
                    if line.startswith(("+wheels", " wheels", "+sdist", " sdist")):
                        keep = False
    return code


def read(url: str, deadline: float) -> int:
    try:
        body = readiness.fetch(url, deadline=deadline)
    except readiness.ReadinessError as error:
        print(f"REFUSED: {error}")
        return 2
    print(f"OK: {len(body)} bytes")
    return 0


def redirect(source: str, target: str) -> int:
    handler = readiness._HttpsOnlyRedirect()
    try:
        handler.redirect_request(
            readiness.urllib.request.Request(source), None, 302, "Found", {}, target
        )
    except readiness.ReadinessError as error:
        print(f"REFUSED: {error}")
        return 2
    print("FOLLOWED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("engine", "curl"), default="engine")
    stages = parser.add_subparsers(dest="stage", required=True)
    p = stages.add_parser("plan")
    p.add_argument("consumer", type=pathlib.Path)
    p.add_argument("--event", type=pathlib.Path, default=None)
    c = stages.add_parser("converge")
    c.add_argument("consumer", type=pathlib.Path)
    r = stages.add_parser("readiness")
    r.add_argument("url")
    r.add_argument("--deadline", type=float, default=readiness.TIMEOUT_SECONDS)
    d = stages.add_parser("redirect")
    d.add_argument("source")
    d.add_argument("target")
    arguments = parser.parse_args()
    patch = (
        mock.patch.object(readiness, "fetch", curl_fetch)
        if arguments.transport == "curl"
        else mock.patch.object(readiness, "fetch", readiness.fetch)
    )
    with patch:
        if arguments.stage == "plan":
            return plan(arguments.consumer, arguments.event)
        if arguments.stage == "converge":
            return converge_fixture(arguments.consumer)
        if arguments.stage == "readiness":
            return read(arguments.url, arguments.deadline)
        return redirect(arguments.source, arguments.target)


if __name__ == "__main__":
    sys.exit(main())
