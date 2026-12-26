"""Every download a Core workflow or action makes is retried.

On 2026-12-26 one HTTP 503 from a release download failed the required check of a
pull request before any scanner ran (Organization CI run 51912209679). curl retries a
timeout and the transient answers (408, 429, 500, 502, 503, 504) only when it is told
to; anything else, a 404 or a wrong checksum included, still fails at once.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Rendered from org-ci.yml. Its base legs hold the default branch's steps verbatim,
#: so they follow one merge later (tools/promotion_canary.py).
RENDERED = {Path(".github/workflows/promotion-canary.yml")}
COMMAND = re.compile(r"(?:^|[\s;&|({`])(?:curl|wget)\s+-")
RETRY = re.compile(r"\s--retry[ =][1-9]")


def unretried(text: str) -> list[str]:
    """The curl or wget commands in ``text`` that name no retry."""
    joined = re.sub(r"\\\n\s*", " ", text)
    return [
        line.strip()
        for line in joined.splitlines()
        if not line.lstrip().startswith("#")
        and COMMAND.search(line)
        and not RETRY.search(line)
    ]


class DownloadsRetryTests(unittest.TestCase):
    def test_every_download_is_retried(self) -> None:
        files = [
            path
            for path in sorted((ROOT / ".github").rglob("*"))
            if path.suffix in {".yml", ".yaml", ".sh"}
            and path.relative_to(ROOT) not in RENDERED
        ]
        commands = 0
        for path in files:
            text = path.read_text(encoding="utf-8")
            commands += len(RETRY.findall(text))
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertEqual([], unretried(text))
        # The files were found and read: org-ci.yml alone makes four downloads.
        self.assertGreaterEqual(commands, 4)

    def test_the_guard_sees_each_way_a_download_is_written(self) -> None:
        for script in (
            "curl -sSfL -o x https://example.invalid/x",
            "  curl --proto '=https' \\\n    -o x https://example.invalid/x",
            "if ! curl -fsSL https://example.invalid/x; then",
            'body="$(curl -s https://example.invalid/x)"',
            "wget -q https://example.invalid/x",
            "curl --retry 0 -o x https://example.invalid/x",
        ):
            with self.subTest(script=script):
                self.assertEqual(1, len(unretried(script)))
        for script in (
            "curl -sSfL --retry 3 -o x https://example.invalid/x",
            "curl -sSfL \\\n  --retry 3 -o x https://example.invalid/x",
            "# curl -sSfL -o x https://example.invalid/x",
        ):
            with self.subTest(script=script):
                self.assertEqual([], unretried(script))


if __name__ == "__main__":
    unittest.main()
