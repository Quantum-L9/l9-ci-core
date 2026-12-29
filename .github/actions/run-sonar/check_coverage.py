"""Admit the coverage reports a Core Sonar scan will import, or fail closed.

The Sonar step reuses the ``coverage.xml`` the consumer's own test run already
wrote (the Core #289 pattern): there is no second test run here, and this module
runs no repository code. It only proves that what Sonar is about to import is
real, because a scan without its report reads as 0% coverage for the code it
measures — a green dashboard that measured nothing (CI_CONFIG_FINDINGS row 6).

A report is admitted only when it is:

* a workspace-relative path made of ``[A-Za-z0-9._/-]`` characters, with no
  ``..`` segment, that resolves inside the workspace (no symlink escape);
* a regular, non-empty file;
* XML whose first element is Cobertura's ``coverage`` root, with no DTD.

The report is untrusted repository output, so it is never handed to an XML
parser here (no entity expansion, no external entities): the head of the file
is read, bounded, and only its root element is identified. Sonar parses the
report itself.

The token is checked for presence only and never printed: a blank token fails
here, with its name, instead of as an opaque scanner error.

    python3 check_coverage.py --reports "coverage.xml,cov/other.xml" [--base-dir DIR] [--workspace DIR]
    python3 check_coverage.py --report-dir .l9-core-coverage [--base-dir DIR] [--workspace DIR]

Report paths are relative to ``--base-dir`` (the scanner's ``projectBaseDir``),
which must itself be a plain path inside ``--workspace`` (default: the current
directory, which is ``GITHUB_WORKSPACE`` in a composite step).

``--report-dir`` (CORE-COV) names, relative to ``--base-dir``, the directory the
action downloaded the Analyze job's ``l9-core-coverage-*`` artifact into: every
``*.xml`` directly inside it is a report, each admitted as above, and a
directory with none fails closed (the Analyze run exported no coverage). When
it is given, ``--reports`` is not read.

``--not-measured`` is passed only when ``coverage_handoff.py`` proved that the
pull request's Analyze run measured no coverage by Core's own decision. No
report is read and none is printed; the token and ``--base-dir`` are still
checked.

On success prints the admitted paths, comma-joined, on stdout and exits ``0``.
Exit ``1`` is a missing, empty or malformed report or a blank token; exit ``2``
is an invalid invocation or a path outside the workspace.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

SAFE_PATH = re.compile(r"^[A-Za-z0-9._/-]+$")
HEAD_BYTES = 65536
TAG = re.compile(r"[A-Za-z_][\w.:-]*")
DTD = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)
TOKEN_ENV = "SONAR_TOKEN"


class Refused(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def split_reports(raw: str) -> list[str]:
    reports = [item.strip() for item in re.split(r"[,\n]", raw) if item.strip()]
    if not reports:
        raise Refused(2, "no coverage report named; pass at least one path")
    if len(set(reports)) != len(reports):
        raise Refused(2, f"a coverage report is named twice: {reports}")
    return reports


def root_element(head: str) -> str | None:
    """The first element name after an optional BOM, XML declaration and comments.

    A linear scan with ``str.find``: no backtracking regex runs over the report,
    which is untrusted repository output.
    """
    position = 1 if head.startswith("\ufeff") else 0
    while True:
        while position < len(head) and head[position].isspace():
            position += 1
        if head.startswith("<?", position):
            opener, closer = "<?", "?>"
        elif head.startswith("<!--", position):
            opener, closer = "<!--", "-->"
        else:
            break
        end = head.find(closer, position + len(opener))
        if end < 0:
            return None
        position = end + len(closer)
    if not head.startswith("<", position):
        return None
    match = TAG.match(head, position + 1)
    return match.group(0) if match else None


def contained(relative: str, root: Path, workspace: Path, what: str) -> Path:
    if not SAFE_PATH.match(relative) or relative.startswith("/"):
        raise Refused(2, f"{what} {relative!r} is not a plain workspace path")
    if ".." in Path(relative).parts:
        raise Refused(2, f"{what} {relative!r} leaves the workspace")
    path = root / relative
    try:
        path.resolve(strict=False).relative_to(workspace.resolve())
    except ValueError as exc:
        raise Refused(2, f"{what} {relative!r} resolves outside the workspace") from exc
    return path


def admit(report: str, base: Path, workspace: Path) -> str:
    path = contained(report, base, workspace, "coverage report path")
    if not path.is_file():
        raise Refused(
            1, f"coverage report {report} is missing: the test run did not hand it over"
        )
    if path.stat().st_size == 0:
        raise Refused(1, f"coverage report {report} is empty")
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES).decode("utf-8", errors="replace")
    if DTD.search(head):
        raise Refused(
            1, f"coverage report {report} declares a DTD; Cobertura reports carry none"
        )
    root = root_element(head)
    if root is None:
        raise Refused(1, f"coverage report {report} is not XML: no root element")
    if root != "coverage":
        raise Refused(
            1,
            f"coverage report {report} is not Cobertura XML (root element <{root}>)",
        )
    return report


def directory_reports(report_dir: str, base: Path, workspace: Path) -> list[str]:
    """The ``*.xml`` reports directly inside ``report_dir``, base-relative and sorted."""

    directory = contained(report_dir, base, workspace, "coverage report directory")
    if not directory.is_dir():
        raise Refused(
            1,
            f"coverage report directory {report_dir} is missing: "
            "the Analyze coverage artifact was not downloaded",
        )
    names = sorted(
        entry.name
        for entry in directory.iterdir()
        if entry.name.endswith(".xml") and entry.is_file()
    )
    if not names:
        raise Refused(
            1,
            f"coverage report directory {report_dir} holds no report: "
            "the Analyze run exported no coverage",
        )
    return [f"{report_dir.rstrip('/')}/{name}" for name in names]


def run(
    reports_arg: str,
    base_dir: str,
    workspace: Path,
    environ: dict[str, str],
    report_dir: str = "",
    measured: bool = True,
) -> str:
    if not environ.get(TOKEN_ENV, "").strip():
        raise Refused(
            1,
            f"{TOKEN_ENV} is blank: the caller must pass the organization token "
            "(a fork pull request has none; skip the step there instead)",
        )
    base = contained(base_dir, workspace, workspace, "project base directory")
    if not base.is_dir():
        raise Refused(2, f"project base directory {base_dir!r} does not exist")
    if not measured:
        return ""
    if report_dir.strip():
        reports = directory_reports(report_dir.strip(), base, workspace)
    else:
        reports = split_reports(reports_arg)
    return ",".join(admit(report, base, workspace) for report in reports)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reports", default="")
    parser.add_argument("--report-dir", default="")
    parser.add_argument("--not-measured", action="store_true")
    parser.add_argument("--base-dir", default=".")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        admitted = run(
            args.reports,
            args.base_dir,
            args.workspace,
            dict(os.environ),
            report_dir=args.report_dir,
            measured=not args.not_measured,
        )
    except Refused as exc:
        print(f"::error title=Core Sonar step::{exc}", file=sys.stderr)
        return exc.code
    print(admitted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
