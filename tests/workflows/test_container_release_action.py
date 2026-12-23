from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / ".github/actions/container-release/release.py"
spec = importlib.util.spec_from_file_location("container_release", MODULE_PATH)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

COMMIT = "a" * 40
IMAGE_DIGEST = "sha256:" + "b" * 64
IMAGE_REPOSITORY = "ghcr.io/quantum-l9/l9-cognitive-runtime"
IMAGE_REF = f"{IMAGE_REPOSITORY}@{IMAGE_DIGEST}"


def sha256_file(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


class ContainerReleaseTests(unittest.TestCase):
    def _fixture(self, workspace: Path, *, gate_status: str = "pass") -> Path:
        analysis = workspace / "analysis/l9/release-semgrep"
        analysis.mkdir(parents=True)
        (analysis / "finding-bundle.json").write_text(
            json.dumps(
                {
                    "schema": "l9.finding-bundle/v1",
                    "schema_version": "1.0.0",
                    "SDK_version": "2.0.0",
                    "snapshot": {"revision": COMMIT, "repository_root": "."},
                }
            ),
            encoding="utf-8",
        )
        (analysis / "gate-result.json").write_text(
            json.dumps(
                {
                    "schema": "l9.gate-result/v1",
                    "schema_version": "1.0.0",
                    "status": gate_status,
                }
            ),
            encoding="utf-8",
        )
        profile = workspace / ".l9/deployment.yaml"
        profile.parent.mkdir(parents=True)
        profile.write_text("schema: l9.deployment-profile/v1\n", encoding="utf-8")
        return workspace / "analysis"

    def _build(
        self,
        workspace: Path,
        *,
        gate_status: str = "pass",
        deployment_profile: str = ".l9/deployment.yaml",
        run_attempt: int = 1,
    ) -> dict[str, str]:
        analysis_root = self._fixture(workspace, gate_status=gate_status)
        return module.build_release_documents(
            workspace=workspace,
            analysis_root=analysis_root,
            analysis_artifact="l9-semgrep-release-42-1",
            matrix_id="release-semgrep",
            deployment_profile=deployment_profile,
            image_repository=IMAGE_REPOSITORY,
            image_digest=IMAGE_DIGEST,
            image_ref=IMAGE_REF,
            environment="staging",
            repository="Quantum-L9/l9-cognitive-runtime",
            commit_sha=COMMIT,
            ref="refs/heads/main",
            run_id=42,
            run_attempt=run_attempt,
            workflow_ref="Quantum-L9/l9-cognitive-runtime/.github/workflows/release.yml@refs/heads/main",
            actor="release-bot",
            now=datetime(2026, 8, 21, 13, 0, tzinfo=UTC),
        )

    def test_release_evidence_binds_sdk_verdict_and_final_artifact_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            result = self._build(workspace)
            evidence = workspace / ".l9/release/evidence"
            gate = json.loads((evidence / "ci-gate-binding.json").read_text())
            request = json.loads(
                (workspace / ".l9/release/deployment-request.json").read_text()
            )
            self.assertEqual("l9-release-evidence-42-1", result["artifact_name"])
            self.assertEqual("PASS", gate["status"])
            self.assertEqual(result["artifact_name"], gate["workflow"]["artifact_name"])
            self.assertEqual(
                result["artifact_name"], request["evidence"]["artifact_name"]
            )
            self.assertEqual(
                "l9-semgrep-release-42-1",
                gate["workflow"]["analysis_artifact_name"],
            )

    def test_each_attempt_of_a_run_names_its_own_evidence(self) -> None:
        # Attempts share a run id and keep their artifacts. l9-deploy downloads by
        # name, so one shared name could give it the evidence of another attempt.
        with tempfile.TemporaryDirectory() as directory:
            again = self._build(Path(directory), run_attempt=2)
        self.assertEqual("l9-release-evidence-42-2", again["artifact_name"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "run_attempt must be positive"):
                self._build(Path(directory), run_attempt=0)

    def test_the_runner_supplies_the_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self._fixture(workspace)
            output = workspace / "output"
            env = {
                "GITHUB_WORKSPACE": directory,
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REPOSITORY": "Quantum-L9/l9-cognitive-runtime",
                "GITHUB_SHA": COMMIT,
                "GITHUB_REF": "refs/tags/v1.2.3",
                "GITHUB_RUN_ID": "42",
                "GITHUB_RUN_ATTEMPT": "3",
                "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/w.yml@refs/tags/v1.2.3",
                "GITHUB_ACTOR": "release-bot",
                "L9_ANALYSIS_ROOT": "analysis",
                "L9_ANALYSIS_ARTIFACT": "l9-semgrep-release-42-1",
                "L9_MATRIX_ID": "release-semgrep",
                "L9_DEPLOYMENT_PROFILE": ".l9/deployment.yaml",
                "L9_IMAGE_REPOSITORY": IMAGE_REPOSITORY,
                "L9_IMAGE_DIGEST": IMAGE_DIGEST,
                "L9_IMAGE_REF": IMAGE_REF,
                "L9_ENVIRONMENT": "production",
            }
            with mock.patch.dict(os.environ, env):
                self.assertEqual(0, module.main())
            self.assertIn(
                "artifact-name=l9-release-evidence-42-3\n",
                output.read_text(encoding="utf-8"),
            )

    def test_request_matches_l9_deploy_v2_contract(self) -> None:
        # Key sets mirror Quantum-L9/l9-deploy
        # schemas/v2/deployment-request.schema.json (additionalProperties: false).
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            result = self._build(workspace)
            request = json.loads(
                (workspace / ".l9/release/deployment-request.json").read_text()
            )
            self.assertEqual("l9.deployment-request/v2", request["schema"])
            self.assertEqual(
                {
                    "schema",
                    "request_id",
                    "idempotency_key",
                    "source",
                    "artifact",
                    "profile",
                    "evidence",
                    "target",
                    "requested_by",
                    "requested_at",
                },
                set(request),
            )
            self.assertEqual(
                {"repository", "commit_sha", "ref", "run_id"}, set(request["source"])
            )
            self.assertEqual(
                {"image", "digest", "image_ref", "architecture"},
                set(request["artifact"]),
            )
            self.assertEqual({"path", "digest"}, set(request["profile"]))
            self.assertEqual({"environment"}, set(request["target"]))
            self.assertEqual(
                "l9.release-evidence-reference/v1", request["evidence"]["schema"]
            )
            self.assertEqual(
                request["source"]["run_id"], request["evidence"]["workflow_run_id"]
            )
            self.assertEqual(result["deployment_request_id"], request["request_id"])
            self.assertEqual(".l9/deployment.yaml", request["profile"]["path"])
            self.assertEqual(
                sha256_file(workspace / ".l9/deployment.yaml"),
                request["profile"]["digest"],
            )
            self.assertEqual("Quantum-L9/l9-deploy", module._DEPLOYMENT_REPOSITORY)

    def test_profile_outside_v2_contract_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "must be .l9/deployment.yaml"):
                self._build(Path(directory), deployment_profile="deploy/profile.yaml")

    def test_artifact_binding_digest_matches_l9_deploy_canonicalization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self._build(workspace)
            path = workspace / ".l9/release/evidence/release-artifact-binding.json"
            binding = json.loads(path.read_text())
            supplied = binding.pop("binding_digest")
            self.assertEqual(module._document_digest(binding), supplied)

    def test_non_pass_sdk_gate_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "SDK gate result is not pass"):
                self._build(Path(directory), gate_status="fail")

    def test_action_targets_canonical_deployment_repo_and_supports_source_arg(
        self,
    ) -> None:
        text = (ROOT / ".github/actions/container-release/action.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("repos/Quantum-L9/l9-deploy/dispatches", text)
        self.assertIn("source-revision-build-arg-name", text)
        self.assertNotIn("l9-deployment-platform/dispatches", text)

    def test_action_dispatches_the_event_l9_deploy_listens_for(self) -> None:
        # l9-deploy deploy-dispatch.yml: repository_dispatch types
        # [l9.release.requested.v2]; its parser rejects any other action.
        document = yaml.safe_load(
            (ROOT / ".github/actions/container-release/action.yml").read_text(
                encoding="utf-8"
            )
        )
        dispatch = next(
            s
            for s in document["runs"]["steps"]
            if s.get("name") == "Dispatch bounded deployment request"
        )
        self.assertIn("--arg event_type 'l9.release.requested.v2'", dispatch["run"])
        self.assertNotIn("requested.v1", dispatch["run"])
        self.assertNotIn("registered-profile-path", document["inputs"])

    def test_build_step_sets_no_docker_cli_reserved_variable(self) -> None:
        # The Docker CLI reads DOCKER_* / BUILDX_* from the environment as its
        # own configuration: DOCKER_CONTEXT=. aborted the release build with
        # `no builder "." found` (release-staging run 39899542355).
        document = yaml.safe_load(
            (ROOT / ".github/actions/container-release/action.yml").read_text(
                encoding="utf-8"
            )
        )
        build = next(s for s in document["runs"]["steps"] if s.get("id") == "build")
        reserved = [
            name
            for name in build["env"]
            if name.startswith(("DOCKER_", "BUILDX_", "BUILDKIT_"))
        ]
        self.assertEqual([], reserved)
        self.assertEqual(
            "${{ inputs.docker-context }}", build["env"]["L9_BUILD_CONTEXT"]
        )
        self.assertIn('args+=("$L9_BUILD_CONTEXT")', build["run"])


ACTION = ROOT / ".github/actions/container-release/action.yml"
SKIPPED_WHEN_BUILD_ONLY = "inputs.build-only != 'true'"
# Every step that reads release inputs or writes outside the runner: the
# analysis download, the attestation, release evidence and its upload, and the
# l9-deploy dispatch. build-only must reach none of them.
# Each publishing step with its whole condition: a looser one could skip the
# deployment of a kept image, or let build-only request one.
PUBLISHING_STEPS = {
    "Download SDK-gated analysis artifact": SKIPPED_WHEN_BUILD_ONLY,
    "Attest build provenance": (
        f"{SKIPPED_WHEN_BUILD_ONLY} && steps.published.outputs.image-digest == ''"
    ),
    "Bind SDK gate evidence to immutable image": SKIPPED_WHEN_BUILD_ONLY,
    "Upload immutable release evidence": SKIPPED_WHEN_BUILD_ONLY,
    "Dispatch bounded deployment request": SKIPPED_WHEN_BUILD_ONLY,
}
RELEASE_TAG = f"ghcr.io/quantum-l9/l9-state:{COMMIT}-0123456789ab"
# The publishing build command: as it was before build-only existed, plus the
# release's own tag.
RELEASE_BUILD = [
    "buildx",
    "build",
    "--file",
    "Dockerfile",
    "--platform",
    "linux/amd64",
    "--label",
    f"org.opencontainers.image.revision={COMMIT}",
    "--label",
    "org.opencontainers.image.source=https://github.com/Quantum-L9/l9-state",
    "--provenance=mode=max",
    "--sbom=true",
    "--metadata-file",
    ".l9/release/build-metadata.json",
    "--tag",
    f"ghcr.io/quantum-l9/l9-state:{COMMIT}",
    "--tag",
    RELEASE_TAG,
    "--push",
    ".",
]


def _action() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))


def _step(name: str) -> dict:  # type: ignore[type-arg]
    return next(
        s
        for s in _action()["runs"]["steps"]
        if s.get("name") == name or s.get("id") == name
    )


def _run_build(
    workspace: Path, *, build_only: str, published: str = ""
) -> tuple[list[str], str, str]:
    """Run the build step's own script with a docker stand-in; return its argv."""
    bin_dir = workspace / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$@" > "$L9_TEST_ARGV"\n'
        "mkdir -p .l9/release\n"
        f'printf \'{{"containerimage.digest": "{IMAGE_DIGEST}"}}\' '
        "> .l9/release/build-metadata.json\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    build = _step("build")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "L9_TEST_ARGV": str(workspace / "argv"),
        "GITHUB_OUTPUT": str(workspace / "output"),
        "GITHUB_STEP_SUMMARY": str(workspace / "summary"),
        "GITHUB_SHA": COMMIT,
        "GITHUB_REPOSITORY": "Quantum-L9/l9-state",
        "IMAGE_REPOSITORY": "ghcr.io/quantum-l9/l9-state",
        "L9_BUILD_CONTEXT": ".",
        "DOCKERFILE": "Dockerfile",
        "SOURCE_REVISION_ARG": "",
        "L9_BUILD_ONLY": build_only,
        "L9_PUBLISHED_DIGEST": published,
        # The lookup is skipped in build-only, so nothing names a tag there.
        "L9_RELEASE_TAG": "" if build_only == "true" else RELEASE_TAG,
    }
    subprocess.run(
        ["bash", "-c", build["run"]], cwd=workspace, env=env, check=True, timeout=30
    )
    argv_path = workspace / "argv"
    argv = (
        argv_path.read_text(encoding="utf-8").splitlines() if argv_path.exists() else []
    )
    summary_path = workspace / "summary"
    summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    return argv, (workspace / "output").read_text(encoding="utf-8"), summary


class BuildOnlyTests(unittest.TestCase):
    def test_build_only_defaults_to_the_publishing_path(self) -> None:
        inputs = _action()["inputs"]
        self.assertEqual("false", inputs["build-only"]["default"])
        self.assertFalse(inputs["build-only"]["required"])
        self.assertEqual("", inputs["smoke-module"]["default"])

    def test_build_only_never_reaches_a_push_tag_attestation_or_dispatch(self) -> None:
        for name, condition in PUBLISHING_STEPS.items():
            with self.subTest(step=name):
                self.assertEqual(condition, _step(name)["if"])
        with tempfile.TemporaryDirectory() as directory:
            argv, output, summary = _run_build(Path(directory), build_only="true")
        self.assertIn("--load", argv)
        for publishing in ("--push", "--provenance=mode=max", "--sbom=true"):
            self.assertNotIn(publishing, argv)
        self.assertFalse(any(arg.startswith("--output") for arg in argv))
        self.assertEqual(f"image-digest={IMAGE_DIGEST}\n", output)
        self.assertIn(IMAGE_DIGEST, summary)
        self.assertIn("nothing published", summary)

    def test_build_only_false_runs_todays_publishing_build_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            argv, output, summary = _run_build(Path(directory), build_only="false")
        self.assertEqual(RELEASE_BUILD, argv)
        self.assertEqual(
            f"image-digest={IMAGE_DIGEST}\n"
            f"image-ref=ghcr.io/quantum-l9/l9-state@{IMAGE_DIGEST}\n",
            output,
        )
        self.assertEqual("", summary)

    def test_a_misspelled_mode_fails_instead_of_publishing(self) -> None:
        guard = _step("Validate build-only mode")
        self.assertEqual(guard, _action()["runs"]["steps"][0])
        for value, ok in (("true", True), ("false", False), ("True", None), ("", None)):
            with self.subTest(value=value):
                result = subprocess.run(
                    ["bash", "-c", guard["run"]],
                    env={**os.environ, "L9_BUILD_ONLY": value},
                    check=False,
                    timeout=10,
                )
                self.assertEqual(0 if ok is not None else 1, result.returncode)

    def test_build_only_logs_in_only_with_a_token_and_smoke_imports(self) -> None:
        login = _step("Authenticate to GHCR")
        self.assertEqual(
            "inputs.build-only != 'true' || inputs.github-token != ''", login["if"]
        )
        smoke = _step("Smoke-import the built image")
        self.assertEqual(
            "inputs.build-only == 'true' && inputs.smoke-module != ''", smoke["if"]
        )
        self.assertIn("--network none", smoke["run"])
        self.assertIn('-c "import ${L9_SMOKE_MODULE}"', smoke["run"])


REPOSITORY = "ghcr.io/quantum-l9/l9-state"
RELEASE_WORKFLOW = (
    "Quantum-L9/l9-state/.github/workflows/l9-release.yml@refs/tags/v1.2.3"
)


def _own_tag(
    workflow_ref: str = RELEASE_WORKFLOW,
    context: str = ".",
    dockerfile: str = "Dockerfile",
    build_arg: str = "",
) -> str:
    inputs = "".join(
        f"{value}\n" for value in (workflow_ref, context, dockerfile, build_arg)
    )
    release = hashlib.sha256(inputs.encode()).hexdigest()[:12]
    return f"{REPOSITORY}:{COMMIT}-{release}"


# How the real tools word their answers (Buildx 0.39.1, gh 2.106.1; asked about
# ghcr.io/quantum-l9/cursor-governance on 2026-12-23, and a registry and a login
# service that fail over HTTP/1.1 and HTTP/2).
NO_IMAGE = "ERROR: {tag}: not found"
UNKNOWN_REFUSAL = (
    "ERROR: failed to authorize: failed to fetch anonymous token: unexpected status"
    " from GET request to https://ghcr.io/token?scope=x: 403 Forbidden",
    # The tag is there, but the registry does not find what it names.
    "ERROR: httpReadSeeker: failed open: content at"
    " https://ghcr.io/v2/x/manifests/sha256:y: not found",
    "ERROR: words nobody has seen before",
)
NO_ATTESTATION = (
    "Error: HTTP 404: Not Found (https://api.github.com/repos/o/r/attestations/x)",
    'Error: verifying with issuer "sigstore.dev"',
    "Error: expected SourceRepositoryDigest to be aaaa, got bbbb",
)
NO_ANSWER = (
    "ERROR: unexpected status from HEAD request to https://ghcr.io/v2/x/manifests/y:"
    " 503 Service Unavailable",
    "ERROR: unexpected status from HEAD request to https://ghcr.io/v2/x/manifests/y:"
    " 429 Too Many Requests",
    'ERROR: failed to do request: Head "https://ghcr.io/v2/x/manifests/y": dial tcp:'
    " lookup ghcr.io: no such host",
    'ERROR: failed to do request: Head "https://ghcr.io/v2/x/manifests/y":'
    " remote error: tls: internal error",
    'ERROR: failed to do request: Head "https://ghcr.io/v2/x/manifests/y":'
    " http: server closed idle connection",
    # An answer that broke off after its headers.
    "ERROR: read tcp 10.1.0.4:43022->140.82.112.33:443: read: connection reset by peer",
    "ERROR: local error: tls: bad record MAC",
    "ERROR: stream error: stream ID 1; INTERNAL_ERROR; received from peer",
    "ERROR: http2: server sent GOAWAY and closed the connection; LastStreamID=1,"
    ' ErrCode=NO_ERROR, debug=""',
    "ERROR: short read: expected 1107 bytes but got 0: unexpected EOF",
    "ERROR: context deadline exceeded",
    # An answer that is not the registry's: a proxy's page, half a document.
    "ERROR: invalid character '<' looking for beginning of value",
    "ERROR: unexpected end of JSON input",
    "ERROR: failed to authorize: failed to fetch oauth token: unable to decode token"
    " response: json: cannot unmarshal array into Go value of type"
    " auth.OAuthTokenResponse",
    "ERROR: failed to authorize: failed to fetch oauth token: authorization server did"
    " not include a token in the response",
    "ERROR: httpReadSeeker: read past expected size 77: failed precondition",
    'ERROR: failed commit on ref "": unexpected digest: sha256:a1 != sha256:b2',
    "ERROR: failed to authorize: failed to fetch anonymous token: Get"
    ' "https://ghcr.io/token?service=ghcr.io": http: server gave HTTP response to'
    " HTTPS client",
    "ERROR: failed to authorize: failed to fetch oauth token: unexpected status from"
    " POST request to https://ghcr.io/token: 408 Request Timeout",
    "ERROR: failed to authorize: failed to fetch oauth token: unexpected status from"
    " POST request to https://ghcr.io/token: 502 Bad Gateway",
    *(
        "ERROR: failed to authorize: failed to fetch oauth token: Post"
        f' "https://ghcr.io/token": {lost}'
        for lost in (
            "net/http: TLS handshake timeout",
            "remote error: tls: internal error",
            "dial tcp: lookup ghcr.io: i/o timeout",
            "write tcp 10.1.0.4:43022->140.82.112.33:443: write: broken pipe",
            "EOF",
        )
    ),
)


class KeptImageTests(unittest.TestCase):
    """One version is one image: a repeated release ships the one it published."""

    def _find(
        self, *, docker: str, gh: str = "exit 0", **changed: str
    ) -> tuple[int, str, list[str], str]:
        """Run the lookup with stand-ins; return exit code, outputs, calls, log."""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            bin_dir = workspace / "bin"
            bin_dir.mkdir()
            for name, body in (("docker", docker), ("gh", gh), ("sleep", "")):
                tool = bin_dir / name
                tool.write_text(
                    "#!/usr/bin/env bash\n"
                    f'echo "{name} $*" >> "$L9_TEST_CALLS"\n{body}\n',
                    encoding="utf-8",
                )
                tool.chmod(0o755)
            output, calls = workspace / "output", workspace / "calls"
            output.touch()
            result = subprocess.run(
                ["bash", "-c", _step("published")["run"]],
                cwd=workspace,
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "L9_TEST_CALLS": str(calls),
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(workspace / "summary"),
                    "GITHUB_SHA": COMMIT,
                    "GITHUB_REPOSITORY": "Quantum-L9/l9-state",
                    "GITHUB_WORKFLOW_REF": RELEASE_WORKFLOW,
                    "IMAGE_REPOSITORY": REPOSITORY,
                    "L9_BUILD_CONTEXT": ".",
                    "DOCKERFILE": "Dockerfile",
                    "SOURCE_REVISION_ARG": "",
                    **changed,
                },
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=30,
            )
            return (
                result.returncode,
                output.read_text(encoding="utf-8"),
                calls.read_text(encoding="utf-8").splitlines(),
                result.stdout,
            )

    def _refuse(self, words: str) -> str:
        return f"printf '%s\\n' {shlex.quote(words)} >&2; exit 1"

    def test_the_image_this_release_attested_is_kept(self) -> None:
        code, output, calls, _ = self._find(docker=f"echo {IMAGE_DIGEST}")
        self.assertEqual(
            (0, f"release-tag={_own_tag()}\nimage-digest={IMAGE_DIGEST}\n"),
            (code, output),
        )
        self.assertEqual(
            [
                "docker buildx imagetools inspect --format {{.Manifest.Digest}} "
                f"{_own_tag()}",
                f"gh attestation verify oci://{REPOSITORY}@{IMAGE_DIGEST} "
                f"--repo Quantum-L9/l9-state --source-digest {COMMIT} "
                f"--cert-identity https://github.com/{RELEASE_WORKFLOW}",
            ],
            calls,
        )

    def test_only_the_same_release_with_the_same_inputs_finds_its_image(self) -> None:
        # Another ref of this commit has its own image, and so has another program
        # built from it: neither may stand in for this release's.
        main = RELEASE_WORKFLOW.replace("refs/tags/v1.2.3", "refs/heads/main")
        cases = {
            "another ref": ({"GITHUB_WORKFLOW_REF": main}, _own_tag(main)),
            "another context": ({"L9_BUILD_CONTEXT": "api"}, _own_tag(context="api")),
            "another Dockerfile": (
                {"DOCKERFILE": "Dockerfile.worker"},
                _own_tag(dockerfile="Dockerfile.worker"),
            ),
            "another build argument": (
                {"SOURCE_REVISION_ARG": "GIT_SHA"},
                _own_tag(build_arg="GIT_SHA"),
            ),
        }
        self.assertEqual(4, len({tag for _, tag in cases.values()} - {_own_tag()}))
        for name, (changed, tag) in cases.items():
            with self.subTest(name):
                _, output, calls, _ = self._find(
                    docker=self._refuse(NO_IMAGE.format(tag=tag)), **changed
                )
                self.assertEqual(f"release-tag={tag}\n", output)
                self.assertTrue(calls[0].endswith(f" {tag}"), calls[0])

    def test_a_first_release_builds_its_image_at_once(self) -> None:
        # A product's name says nothing about the registry.
        for name in (REPOSITORY, "ghcr.io/quantum-l9/geofence-connection-timeout"):
            with self.subTest(name):
                tag = _own_tag().replace(REPOSITORY, name)
                code, output, calls, _ = self._find(
                    docker=self._refuse(NO_IMAGE.format(tag=tag)), IMAGE_REPOSITORY=name
                )
                self.assertEqual((0, f"release-tag={tag}\n"), (code, output))
                self.assertEqual(["docker"], [call.split()[0] for call in calls])

    def test_a_first_release_does_not_hang_on_an_unknown_refusal(self) -> None:
        for words in UNKNOWN_REFUSAL:
            with self.subTest(words):
                code, output, calls, _ = self._find(docker=self._refuse(words))
                self.assertEqual((0, f"release-tag={_own_tag()}\n"), (code, output))
                self.assertEqual(3, sum(c.startswith("docker ") for c in calls))

    def test_an_image_this_release_did_not_attest_is_not_kept(self) -> None:
        # A run that stopped between its push and its attestation, or an image
        # somebody else put under this tag.
        for words in NO_ATTESTATION:
            with self.subTest(words):
                code, output, calls, _ = self._find(
                    docker=f"echo {IMAGE_DIGEST}", gh=self._refuse(words)
                )
                self.assertEqual((0, f"release-tag={_own_tag()}\n"), (code, output))
                self.assertEqual(["docker", "gh"], [c.split()[0] for c in calls])

    def test_one_broken_answer_never_costs_a_release_its_image(self) -> None:
        # Whatever it says: only "not found" is believed the first time.
        for words in (*NO_ANSWER, *UNKNOWN_REFUSAL):
            with self.subTest(words):
                again = '[ "$(grep -c "^docker " "$L9_TEST_CALLS")" -ge 2 ]'
                code, output, _, _ = self._find(
                    docker=f"{again} || {{ {self._refuse(words)}; }}; echo {IMAGE_DIGEST}"
                )
                self.assertEqual(0, code)
                self.assertIn(f"image-digest={IMAGE_DIGEST}\n", output)

    def test_a_lost_answer_is_asked_again(self) -> None:
        # A release is mostly repeated because something just failed.
        lost = self._refuse(NO_ANSWER[0])
        third = '[ "$(grep -c "^{} " "$L9_TEST_CALLS")" -ge 3 ] || {{ {}; }}'
        code, output, calls, _ = self._find(
            docker=f"{third.format('docker', lost)}; echo {IMAGE_DIGEST}",
            gh=third.format("gh", lost),
        )
        self.assertEqual(0, code)
        self.assertIn(f"image-digest={IMAGE_DIGEST}\n", output)
        self.assertEqual(
            ["docker", "sleep", "docker", "sleep", "docker"]
            + ["gh", "sleep", "gh", "sleep", "gh"],
            [call.split()[0] for call in calls],
        )

    def test_without_an_answer_the_release_stops_instead_of_building(self) -> None:
        # "Not published" would put a second image under this version, and "not
        # attested" would move the release's tag away from the image it shipped.
        for words in NO_ANSWER:
            with self.subTest(registry=words):
                code, output, calls, log = self._find(docker=self._refuse(words))
                self.assertEqual((1, f"release-tag={_own_tag()}\n"), (code, output))
                self.assertEqual(3, sum(c.startswith("docker ") for c in calls))
                self.assertRegex(log, "(?m)^::error::.*run the release again")
        for words in (*NO_ANSWER, *UNKNOWN_REFUSAL):
            with self.subTest(attestation=words):
                code, output, calls, log = self._find(
                    docker=f"echo {IMAGE_DIGEST}", gh=self._refuse(words)
                )
                self.assertEqual((1, f"release-tag={_own_tag()}\n"), (code, output))
                self.assertEqual(3, sum(c.startswith("gh ") for c in calls))
                self.assertRegex(log, "(?m)^::error::.*run the release again")

    def test_an_unreadable_digest_stops_the_release(self) -> None:
        code, output, _, _ = self._find(docker="echo latest")
        self.assertEqual((1, f"release-tag={_own_tag()}\n"), (code, output))

    def test_a_kept_image_ships_without_a_build_or_a_new_attestation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            argv, output, _ = _run_build(
                Path(directory), build_only="false", published=IMAGE_DIGEST
            )
        self.assertEqual([], argv)
        self.assertEqual(
            f"image-digest={IMAGE_DIGEST}\nimage-ref={REPOSITORY}@{IMAGE_DIGEST}\n",
            output,
        )
        for name in ("image-digest", "image-ref"):
            self.assertEqual(
                f"${{{{ steps.build.outputs.{name} }}}}",
                _action()["outputs"][name]["value"],
            )

    def test_the_lookup_asks_as_this_release_about_its_own_image(self) -> None:
        # Without the token every question goes unanswered, and an input left out
        # would let one program stand in for another.
        self.assertEqual(
            {
                "GH_TOKEN": "${{ inputs.github-token }}",
                "IMAGE_REPOSITORY": "${{ inputs.image-repository }}",
                "L9_BUILD_CONTEXT": "${{ inputs.docker-context }}",
                "DOCKERFILE": "${{ inputs.dockerfile }}",
                "SOURCE_REVISION_ARG": "${{ inputs.source-revision-build-arg-name }}",
            },
            _step("published")["env"],
        )
        self.assertEqual(
            "${{ steps.published.outputs.release-tag }}",
            _step("build")["env"]["L9_RELEASE_TAG"],
        )

    def test_a_kept_image_is_pulled_by_digest_and_scanned(self) -> None:
        script = _step("scan-build")["run"]
        self.assertIn(
            "docker pull --platform linux/amd64"
            ' "${IMAGE_REPOSITORY}@${L9_PUBLISHED_DIGEST}"\n',
            script,
        )
        self.assertIn(
            'docker tag "${IMAGE_REPOSITORY}@${L9_PUBLISHED_DIGEST}"'
            ' "${IMAGE_REPOSITORY}:${GITHUB_SHA}-scan"\n',
            script,
        )
        for name in (
            "scan-build",
            "scan-db",
            "scan",
            "Enforce vulnerability threshold",
            "build",
            "Verify the shipped image is the scanned image",
        ):
            with self.subTest(step=name):
                self.assertNotIn("if", _step(name))

    def test_the_lookup_runs_only_when_publishing_and_before_any_build(self) -> None:
        names = [s.get("id") or s.get("name") for s in _action()["runs"]["steps"]]
        self.assertLess(names.index("Authenticate to GHCR"), names.index("published"))
        self.assertLess(names.index("published"), names.index("scan-build"))
        self.assertEqual(SKIPPED_WHEN_BUILD_ONLY, _step("published")["if"])
        for name in ("scan-build", "build"):
            with self.subTest(step=name):
                self.assertEqual(
                    "${{ steps.published.outputs.image-digest }}",
                    _step(name)["env"]["L9_PUBLISHED_DIGEST"],
                )


if __name__ == "__main__":
    unittest.main()
