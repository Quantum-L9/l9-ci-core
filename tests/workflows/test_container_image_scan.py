"""Container image vulnerability scan in container-release (MC-A346).

The scan runs on the built image before any push, attestation or dispatch,
with a scanner pinned by digest and no network, and the shipped image must be
the scanned one. These tests pin those properties and the threshold logic.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION_DIR = ROOT / ".github/actions/container-release"
ACTION = ACTION_DIR / "action.yml"
spec = importlib.util.spec_from_file_location(
    "image_scan", ACTION_DIR / "image_scan.py"
)
assert spec
assert spec.loader
scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan)

TODAY = date(2026, 12, 16)
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
CONFIG = "sha256:" + "c" * 64
OTHER = "sha256:" + "d" * 64
GRYPE_DIGEST = "sha256:661583704a253c0448ed63998b5ea2cd9d5a76ee71eedc4aed439b8ce3e93a1c"


def _action() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))


def _steps() -> list[dict]:  # type: ignore[type-arg]
    return _action()["runs"]["steps"]


def _index(name: str) -> int:
    return next(
        i
        for i, s in enumerate(_steps())
        if s.get("name") == name or s.get("id") == name
    )


def _step(name: str) -> dict:  # type: ignore[type-arg]
    return _steps()[_index(name)]


def _match(
    severity: str, fixed: bool, vid: str = "CVE-2026-0001", pkg: str = "libc6"
) -> dict:  # type: ignore[type-arg]
    return {
        "vulnerability": {
            "id": vid,
            "severity": severity,
            "fix": {
                "state": "fixed" if fixed else "not-fixed",
                "versions": ["2.0"] if fixed else [],
            },
        },
        "artifact": {"name": pkg, "version": "1.0"},
    }


def _report(*matches: dict, ignored: int = 0) -> dict:  # type: ignore[type-arg]
    return {
        "matches": list(matches),
        "ignoredMatches": [{}] * ignored,
        "source": {"type": "image"},
    }


def _ignore_file(
    directory: Path, entries: list, schema: str = scan.IGNORE_SCHEMA
) -> Path:  # type: ignore[type-arg]
    path = directory / "ignore.json"
    path.write_text(
        json.dumps({"schema": schema, "ignores": entries}), encoding="utf-8"
    )
    return path


def _entry(**overrides: str) -> dict[str, str]:
    entry = {
        "id": "CVE-2026-5450",
        "package": "libc6",
        "reason": "no fixed glibc in the Debian 12 base; tracked in Gate#1",
        "expires": "2027-01-31",
    }
    entry.update(overrides)
    return entry


class GrypeLockTests(unittest.TestCase):
    """grype's version is Core's toolchain lock; its digest and provenance are
    locks/grype-<version>.json (AGENTS.md §26, §74)."""

    LOCK_DIR = ACTION_DIR / "locks"

    def _write_locks(self, root: Path, version: str, entry: dict) -> tuple[Path, Path]:  # type: ignore[type-arg]
        lock = root / "toolchain-lock.json"
        lock.write_text(json.dumps({"grype": version}), encoding="utf-8")
        action = root / "action"
        (action / "locks").mkdir(parents=True)
        (action / "locks" / f"grype-{version}.json").write_text(
            json.dumps(entry), encoding="utf-8"
        )
        return lock, action

    def _entry(self, version: str = "0.122.1", **overrides: str) -> dict[str, str]:
        entry = {
            "schema": scan.GRYPE_LOCK_SCHEMA,
            "version": version,
            "image": "anchore/grype",
            "tag": f"v{version}",
            "digest": GRYPE_DIGEST,
            "release": f"https://github.com/anchore/grype/releases/tag/v{version}",
        }
        entry.update(overrides)
        return entry

    def test_core_lock_selects_the_shipped_image(self) -> None:
        self.assertEqual(f"anchore/grype:v0.122.1@{GRYPE_DIGEST}", scan.grype_image())
        self.assertEqual(0, scan.main(["grype-image"]))

    def test_every_lock_file_matches_its_name_and_one_is_selected(self) -> None:
        lock = json.loads(scan.TOOLCHAIN_LOCK.read_text(encoding="utf-8"))
        files = sorted(self.LOCK_DIR.glob("grype-*.json"))
        names = [path.name for path in files]
        self.assertIn(f"grype-{lock['grype']}.json", names)
        for path in files:
            with self.subTest(lock=path.name):
                entry = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(f"grype-{entry['version']}.json", path.name)
                self.assertEqual(scan.GRYPE_LOCK_SCHEMA, entry["schema"])
                self.assertRegex(entry["digest"], r"^sha256:[a-f0-9]{64}$")

    def test_drift_between_lock_and_digest_file_fails_closed(self) -> None:
        cases = {
            "no digest lock": (
                "0.200.0",
                self._entry("0.122.1"),
                "no digest lock",
            ),
            "tag drift": ("0.122.1", self._entry(tag="v0.122.2"), "tag"),
            "image drift": ("0.122.1", self._entry(image="evil/grype"), "image"),
            "bad digest": ("0.122.1", self._entry(digest="sha256:short"), "digest"),
            "release drift": (
                "0.122.1",
                self._entry(release="https://example.com/x"),
                "release",
            ),
            "extra key": ("0.122.1", {**self._entry(), "platform": "x"}, "exactly"),
            "not x.y.z": ("latest", self._entry("latest"), "x.y.z"),
        }
        for label, (version, entry, message) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as d:
                if label == "no digest lock":
                    lock, action = self._write_locks(Path(d), "0.122.1", entry)
                    lock.write_text(json.dumps({"grype": version}), encoding="utf-8")
                else:
                    lock, action = self._write_locks(Path(d), version, entry)
                with self.assertRaisesRegex(scan.ScanError, message):
                    scan.grype_image(lock, action)

    def test_missing_lock_key_or_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            lock, action = self._write_locks(Path(d), "0.122.1", self._entry())
            lock.write_text(json.dumps({"ruff": "0.16.1"}), encoding="utf-8")
            with self.assertRaisesRegex(scan.ScanError, "x.y.z"):
                scan.grype_image(lock, action)
            missing = Path(d) / "absent.json"
            with self.assertRaisesRegex(scan.ScanError, "missing"):
                scan.grype_image(missing, action)


class IgnoreFileTests(unittest.TestCase):
    def test_missing_file_means_no_ignores(self) -> None:
        self.assertEqual([], scan.load_ignores(Path("/nonexistent/ignore.json"), TODAY))

    def test_valid_entries_render_as_grype_ignore_rules(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ghsa = _entry(id="GHSA-6q48-6c7w-9gw2", package="certifi")
            ignores = scan.load_ignores(_ignore_file(Path(d), [_entry(), ghsa]), TODAY)
        self.assertEqual(
            {
                "ignore": [
                    {"vulnerability": "CVE-2026-5450", "package": {"name": "libc6"}},
                    {
                        "vulnerability": "GHSA-6q48-6c7w-9gw2",
                        "package": {"name": "certifi"},
                    },
                ]
            },
            scan.grype_config(ignores),
        )

    def test_expiry_is_bounded_both_ways(self) -> None:
        cases = {
            "expired": (_entry(expires="2026-12-15"), "expired"),
            "past 90 days": (_entry(expires="2027-03-17"), "90-day"),
            "not a date": (_entry(expires="soon"), "YYYY-MM-DD"),
        }
        for label, (entry, message) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as d:
                path = _ignore_file(Path(d), [entry])
                with self.assertRaisesRegex(scan.ScanError, message):
                    scan.load_ignores(path, TODAY)
        with tempfile.TemporaryDirectory() as d:
            edge = [
                _entry(expires="2026-12-16"),
                _entry(package="libc-bin", expires="2027-03-16"),
            ]
            self.assertEqual(
                2, len(scan.load_ignores(_ignore_file(Path(d), edge), TODAY))
            )

    def test_yaml_file_with_unquoted_date(self) -> None:
        text = (
            "schema: l9.image-scan-ignore/v1\n"
            "ignores:\n"
            "  - id: CVE-2026-5450\n"
            "    package: libc6\n"
            "    reason: no fixed glibc in the Debian 12 base yet\n"
            "    expires: {expires}\n"
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "image-scan-ignore.yaml"
            path.write_text(text.format(expires="2027-01-31"), encoding="utf-8")
            ignores = scan.load_ignores(path, TODAY)
            self.assertEqual("2027-01-31", ignores[0]["expires"])
            for expires, message in (
                ("2026-12-01", "expired"),
                ("2027-01-31T00:00:00Z", "non-empty string"),
            ):
                with self.subTest(expires=expires):
                    path.write_text(text.format(expires=expires), encoding="utf-8")
                    with self.assertRaisesRegex(scan.ScanError, message):
                        scan.load_ignores(path, TODAY)
            path.write_text("ignores: [unclosed\n", encoding="utf-8")
            with self.assertRaisesRegex(scan.ScanError, "unreadable YAML"):
                scan.load_ignores(path, TODAY)

    def test_action_reads_yaml_with_cores_pyyaml_pin(self) -> None:
        run = _step("scan")["run"]
        self.assertIn("^PyYAML==", run)
        self.assertIn("requirements-ci.txt", run)
        self.assertIn('python3 -m venv "$SCAN_DIR/venv"', run)
        pins = (ROOT / "requirements-ci.txt").read_text(encoding="utf-8")
        self.assertRegex(pins, r"(?m)^PyYAML==[0-9][0-9A-Za-z.]*$")

    def test_malformed_files_fail_closed(self) -> None:
        bad_entry = {k: v for k, v in _entry().items() if k != "reason"}
        cases = {
            "wrong schema": ([_entry()], "other/v1", "schema"),
            "missing reason": ([bad_entry], scan.IGNORE_SCHEMA, "exactly"),
            "extra key": (
                [{**_entry(), "severity": "High"}],
                scan.IGNORE_SCHEMA,
                "exactly",
            ),
            "blank reason": ([_entry(reason=" ")], scan.IGNORE_SCHEMA, "non-empty"),
            "not an id": ([_entry(id="libc6-bug")], scan.IGNORE_SCHEMA, "CVE or GHSA"),
            "duplicate": ([_entry(), _entry()], scan.IGNORE_SCHEMA, "duplicate"),
        }
        for label, (entries, schema, message) in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as d:
                path = _ignore_file(Path(d), entries, schema)
                with self.assertRaisesRegex(scan.ScanError, message):
                    scan.load_ignores(path, TODAY)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ignore.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(scan.ScanError, "unreadable"):
                scan.load_ignores(path, TODAY)


class ThresholdTests(unittest.TestCase):
    def test_none_reports_and_never_fails(self) -> None:
        verdict = scan.evaluate(
            _report(_match("Critical", True), _match("High", True)), "none"
        )
        self.assertEqual("pass", verdict["status"])
        self.assertEqual([], verdict["blocking"])
        self.assertEqual(1, verdict["all"]["Critical"])
        self.assertEqual(1, verdict["fixable"]["High"])

    def test_critical_fails_on_a_fixable_critical(self) -> None:
        verdict = scan.evaluate(
            _report(_match("Critical", True, pkg="perl-base"), _match("High", True)),
            "critical",
        )
        self.assertEqual("fail", verdict["status"])
        self.assertEqual(
            [
                {
                    "id": "CVE-2026-0001",
                    "package": "perl-base",
                    "version": "1.0",
                    "fixed_in": "2.0",
                }
            ],
            verdict["blocking"],
        )

    def test_critical_passes_unfixable_criticals_and_fixable_highs(self) -> None:
        verdict = scan.evaluate(
            _report(_match("Critical", False), _match("High", True), ignored=3),
            "critical",
        )
        self.assertEqual("pass", verdict["status"])
        self.assertEqual(1, verdict["all"]["Critical"])
        self.assertEqual(0, verdict["fixable"]["Critical"])
        self.assertEqual(3, verdict["ignored"])

    def test_unknown_threshold_or_report_shape_fails_closed(self) -> None:
        empty = _report()
        for fail_on in ("high", "Critical", ""):
            with self.subTest(fail_on=fail_on), self.assertRaises(scan.ScanError):
                scan.evaluate(empty, fail_on)
        for report in ({}, {"matches": []}, {"matches": {}, "source": {}}, []):
            with self.subTest(report=report), self.assertRaises(scan.ScanError):
                scan.evaluate(report, "none")

    def test_cli_exit_codes_and_summary(self) -> None:
        cases = (
            ("none", _match("Critical", True), 0),
            ("critical", _match("Critical", True), 1),
            ("critical", _match("Critical", False), 0),
        )
        for fail_on, match, code in cases:
            with (
                self.subTest(fail_on=fail_on, code=code),
                tempfile.TemporaryDirectory() as d,
            ):
                summary = Path(d) / "summary.md"
                env = {
                    "RUNNER_TEMP": d,
                    "L9_SCAN_DIR": d,
                    "GITHUB_STEP_SUMMARY": str(summary),
                }
                (Path(d) / "evidence").mkdir()
                (Path(d) / scan.REPORT).write_text(
                    json.dumps(_report(match)), encoding="utf-8"
                )
                argv = [
                    "evaluate",
                    "--fail-on",
                    fail_on,
                    "--image",
                    "ghcr.io/quantum-l9/x:abc",
                    "--db-built",
                    "2026-12-16T06:19:50+00:00",
                ]
                with (
                    mock.patch.dict(os.environ, env),
                    contextlib.redirect_stderr(io.StringIO()) as log,
                ):
                    self.assertEqual(code, scan.main(argv))
                # An earlier run may have published and deployed this image, so the
                # message speaks for this run only.
                self.assertEqual(
                    bool(code),
                    "this run publishes and deploys nothing" in log.getvalue(),
                )
                text = summary.read_text(encoding="utf-8")
                self.assertIn("| Critical | 1 |", text)
                self.assertIn(
                    "report only" if fail_on == "none" else "fixable only", text
                )
                verdict = json.loads(
                    (Path(d) / scan.VERDICT).read_text(encoding="utf-8")
                )
                self.assertEqual("fail" if code else "pass", verdict["status"])


class DatabaseTests(unittest.TestCase):
    LISTING = {
        "status": "active",
        "schemaVersion": "v6.1.10",
        "built": "2026-12-16T06:19:50Z",
        "path": "vulnerability-db_v6.1.10_2026-12-16T00:22:14Z_1797401990.tar.zst",
        "checksum": "sha256:" + "b" * 64,
    }

    def test_fresh_listing_is_accepted(self) -> None:
        result = scan.check_db_listing(self.LISTING, NOW)
        self.assertEqual(self.LISTING["path"], result["path"])
        self.assertEqual(self.LISTING["checksum"], result["checksum"])

    def test_stale_future_or_malformed_listing_fails(self) -> None:
        cases = {
            "stale": {"built": (NOW - timedelta(days=6)).isoformat()},
            "future": {"built": (NOW + timedelta(days=1)).isoformat()},
            "no timezone": {"built": "2026-12-16T06:19:50"},
            "inactive": {"status": "deprecated"},
            "bad checksum": {"checksum": "md5:abc"},
            "path traversal": {"path": "../../etc/passwd"},
        }
        for label, override in cases.items():
            with self.subTest(label), self.assertRaises(scan.ScanError):
                scan.check_db_listing({**self.LISTING, **override}, NOW)


def _archive(directory: Path, config: str) -> Path:
    path = directory / "image.tar"
    body = json.dumps([{"Config": config, "RepoTags": [], "Layers": []}]).encode()
    with tarfile.open(path, "w") as tar:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    return path


class SameImageTests(unittest.TestCase):
    def test_archive_config_digest_reads_both_layouts(self) -> None:
        for config in ("blobs/sha256/" + "c" * 64, "c" * 64 + ".json"):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as d:
                self.assertEqual(
                    CONFIG, scan.archive_config_digest(_archive(Path(d), config))
                )
        with tempfile.TemporaryDirectory() as d:
            short = _archive(Path(d), "blobs/sha256/short")
            with self.assertRaises(scan.ScanError):
                scan.archive_config_digest(short)

    def test_cli_paths_are_confined_to_workspace_and_runner_temp(self) -> None:
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as other:
            inside = Path(d) / "x.json"
            outside = Path(other) / "x.json"
            env = {"RUNNER_TEMP": d, "GITHUB_WORKSPACE": d}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(inside.resolve(), scan.confined(str(inside)))
                with self.assertRaisesRegex(scan.ScanError, "outside"):
                    scan.confined(str(outside))
                traversal = f"{d}/../{Path(other).name}/x.json"
                with self.assertRaisesRegex(scan.ScanError, "outside"):
                    scan.confined(traversal)
                argv = ["archive-config", "--image", "scanned"]
                with mock.patch.dict(os.environ, {"L9_SCAN_DIR": other}):
                    self.assertEqual(2, scan.main(argv))
                with mock.patch.dict(os.environ, {"L9_SCAN_DIR": ""}):
                    self.assertEqual(2, scan.main(argv))
                with self.assertRaises(SystemExit):
                    scan.main(["archive-config", "--image", "../../etc/passwd"])
                prefix = Path(d).name
                sibling = Path(d).parent / f"{prefix}-sibling" / "x.json"
                with self.assertRaisesRegex(scan.ScanError, "outside"):
                    scan.confined(str(sibling))

    def test_platform_manifest_skips_attestations(self) -> None:
        index = {
            "manifests": [
                {
                    "digest": "sha256:" + "1" * 64,
                    "platform": {"architecture": "amd64", "os": "linux"},
                },
                {
                    "digest": "sha256:" + "2" * 64,
                    "platform": {"architecture": "unknown", "os": "unknown"},
                },
            ]
        }
        self.assertEqual("sha256:" + "1" * 64, scan.select_platform_manifest(index))
        self.assertIsNone(scan.select_platform_manifest({"config": {"digest": CONFIG}}))
        for manifests in ([], index["manifests"][:1] * 2):
            with self.subTest(count=len(manifests)), self.assertRaises(scan.ScanError):
                scan.select_platform_manifest({"manifests": manifests})

    def test_compare_requires_the_identical_config(self) -> None:
        scan.compare(CONFIG, CONFIG)
        self.assertEqual(
            CONFIG, scan.manifest_config_digest({"config": {"digest": CONFIG}})
        )
        with self.assertRaisesRegex(scan.ScanError, "not the scanned image"):
            scan.compare(CONFIG, OTHER)
        with self.assertRaises(scan.ScanError):
            scan.compare(CONFIG, "")


class ActionWiringTests(unittest.TestCase):
    def test_scan_precedes_every_publishing_step(self) -> None:
        scanned = max(
            _index(n) for n in ("scan-build", "scan", "Enforce vulnerability threshold")
        )
        for name in (
            "build",
            "Attest build provenance",
            "Bind SDK gate evidence to immutable image",
            "Dispatch bounded deployment request",
        ):
            with self.subTest(step=name):
                self.assertLess(scanned, _index(name))
        verify = _index("Verify the shipped image is the scanned image")
        self.assertLess(_index("build"), verify)
        self.assertLess(verify, _index("Attest build provenance"))

    def test_scan_runs_in_both_modes(self) -> None:
        for name in (
            "scan-build",
            "scan-db",
            "scan",
            "Enforce vulnerability threshold",
            "Verify the shipped image is the scanned image",
        ):
            with self.subTest(step=name):
                self.assertNotIn("if", _step(name))

    def test_scanner_is_pinned_and_offline(self) -> None:
        run = _step("scan")
        # The image comes from Core's lock, never a literal in the action.
        self.assertNotIn("L9_GRYPE_IMAGE", run.get("env", {}))
        self.assertNotIn(GRYPE_DIGEST, ACTION.read_text(encoding="utf-8"))
        self.assertIn('image_scan.py" grype-image)"', run["run"])
        self.assertIn('"$grype_image"', run["run"])
        self.assertIn("--network none", run["run"])
        self.assertIn("GRYPE_DB_AUTO_UPDATE=false", run["run"])
        self.assertIn("-o sarif=/work/evidence/grype.sarif", run["run"])
        db = _step("scan-db")["run"]
        self.assertIn("https://grype.anchore.io/databases/v6", db)
        self.assertIn('[[ "$actual" == "$expected" ]]', db)

    def test_default_threshold_is_critical_and_optional(self) -> None:
        # L-SCAN-FLIP: the default moved from report-only to `critical` once
        # every consumer's base image carried no fixable Critical finding.
        inputs = _action()["inputs"]
        self.assertEqual("critical", inputs["vulnerability-fail-on"]["default"])
        self.assertFalse(inputs["vulnerability-fail-on"]["required"])
        self.assertEqual(
            ".l9/image-scan-ignore.yaml", inputs["vulnerability-ignore-file"]["default"]
        )

    def _enforce(self, fail_on: str, match: dict) -> int:  # type: ignore[type-arg]
        """Run the action's own enforcement step against one finding."""
        enforce = _step("Enforce vulnerability threshold")
        self.assertEqual(
            "${{ inputs.vulnerability-fail-on }}", enforce["env"]["L9_VULN_FAIL_ON"]
        )
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "evidence").mkdir()
            (Path(d) / scan.REPORT).write_text(
                json.dumps(_report(match)), encoding="utf-8"
            )
            env = {
                **os.environ,
                "SCAN_DIR": d,
                "RUNNER_TEMP": d,
                "GITHUB_ACTION_PATH": str(ACTION_DIR),
                "GITHUB_STEP_SUMMARY": str(Path(d) / "summary.md"),
                "GITHUB_SHA": "a" * 40,
                "IMAGE_REPOSITORY": "ghcr.io/quantum-l9/example",
                "L9_DB_BUILT": "2026-12-16T06:19:50+00:00",
                "L9_VULN_FAIL_ON": fail_on,
            }
            result = subprocess.run(
                ["bash", "-c", enforce["run"]],
                cwd=d,
                env=env,
                check=False,
                capture_output=True,
                timeout=30,
            )
        return result.returncode

    def test_a_fixable_critical_fails_the_release_by_default(self) -> None:
        default = _action()["inputs"]["vulnerability-fail-on"]["default"]
        self.assertEqual(1, self._enforce(default, _match("Critical", True)))
        # Unfixable Criticals and fixable Highs stay report-only by default.
        self.assertEqual(0, self._enforce(default, _match("Critical", False)))
        self.assertEqual(0, self._enforce(default, _match("High", True)))

    def test_an_explicit_none_still_opts_out(self) -> None:
        self.assertEqual(0, self._enforce("none", _match("Critical", True)))

    def test_threshold_guard_accepts_only_two_values(self) -> None:
        guard = _step("Validate vulnerability threshold")
        for value, ok in (
            ("none", True),
            ("critical", True),
            ("high", False),
            ("", False),
            ("Critical", False),
        ):
            with self.subTest(value=value):
                result = subprocess.run(
                    ["bash", "-c", guard["run"]],
                    env={**os.environ, "L9_VULN_FAIL_ON": value},
                    check=False,
                    timeout=10,
                )
                self.assertEqual(0 if ok else 1, result.returncode)

    def test_evidence_uploads_even_when_the_threshold_fails(self) -> None:
        upload = _step("Upload vulnerability scan evidence")
        self.assertEqual("always() && steps.scan.outcome == 'success'", upload["if"])
        self.assertGreater(
            _index("Upload vulnerability scan evidence"),
            _index("Enforce vulnerability threshold"),
        )
        self.assertLess(_index("Upload vulnerability scan evidence"), _index("build"))

    def test_no_new_step_sets_a_docker_reserved_variable(self) -> None:
        for name in (
            "scan-build",
            "scan-db",
            "scan",
            "Enforce vulnerability threshold",
            "Verify the shipped image is the scanned image",
        ):
            with self.subTest(step=name):
                reserved = [
                    k
                    for k in _step(name).get("env", {})
                    if k.startswith(("DOCKER_", "BUILDX_", "BUILDKIT_"))
                ]
                self.assertEqual([], reserved)

    def _scan_build(self, *, published: str) -> tuple[list[str], str]:
        """Run the scan build with a docker stand-in; return its calls and outputs."""
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            bin_dir = workspace / "bin"
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                'if [ "$1" = save ]; then\n'
                '  out="${@: -1}"; d=$(mktemp -d)\n'
                '  printf \'[{"Config":"blobs/sha256/%s"}]\' "$L9_TEST_HEX" > "$d/manifest.json"\n'
                '  tar -cf "$out" -C "$d" manifest.json; exit 0\n'
                "fi\n"
                'printf "%s\\n" "$@" >> "$L9_TEST_ARGV"\n',
                encoding="utf-8",
            )
            docker.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "L9_TEST_ARGV": str(workspace / "argv"),
                "L9_TEST_HEX": "c" * 64,
                "GITHUB_ACTION_PATH": str(ACTION_DIR),
                "GITHUB_OUTPUT": str(workspace / "output"),
                "RUNNER_TEMP": str(workspace / "tmp"),
                "GITHUB_SHA": "a" * 40,
                "GITHUB_REPOSITORY": "Quantum-L9/l9-state",
                "IMAGE_REPOSITORY": "ghcr.io/quantum-l9/l9-state",
                "L9_BUILD_CONTEXT": ".",
                "DOCKERFILE": "Dockerfile",
                "SOURCE_REVISION_ARG": "",
                "L9_PUBLISHED_DIGEST": published,
            }
            subprocess.run(
                ["bash", "-c", _step("scan-build")["run"]],
                cwd=workspace,
                env=env,
                check=True,
                timeout=30,
            )
            return (
                (workspace / "argv").read_text(encoding="utf-8").splitlines(),
                (workspace / "output").read_text(encoding="utf-8"),
            )

    def test_scan_build_loads_locally_and_never_pushes(self) -> None:
        argv, output = self._scan_build(published="")
        self.assertIn("--load", argv)
        self.assertIn(f"ghcr.io/quantum-l9/l9-state:{'a' * 40}-scan", argv)
        for publishing in ("--push", "--provenance=mode=max", "--sbom=true"):
            self.assertNotIn(publishing, argv)
        self.assertIn(f"config-digest={CONFIG}\n", output)

    def test_a_kept_image_is_pulled_and_scanned_instead_of_built(self) -> None:
        kept = "sha256:" + "d" * 64
        argv, output = self._scan_build(published=kept)
        image = "ghcr.io/quantum-l9/l9-state"
        self.assertEqual(
            ["pull", "--platform", "linux/amd64", f"{image}@{kept}"]
            + ["tag", f"{image}@{kept}", f"{image}:{'a' * 40}-scan"],
            argv,
        )
        self.assertIn(f"config-digest={CONFIG}\n", output)


if __name__ == "__main__":
    unittest.main()
