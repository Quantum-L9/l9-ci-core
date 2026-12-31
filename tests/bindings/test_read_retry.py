"""CORE-READ-RETRY: one short GitHub failure on a read does not fail the run.

A daily run ended in discovery because GitHub closed one connection without an
answer: ``converge._optional`` asked once. Every GitHub GET of the engine now goes
through ``remote.send``, which asks again a bounded number of times. A write is
sent once, whatever happens to it: a lost answer does not prove it did nothing.
"""

from __future__ import annotations

import email.message
import http.client
import io
import json
import pathlib
import sys
import unittest
import unittest.mock as mock
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from l9_bindings import apply as writer  # noqa: E402
from l9_bindings import converge, dispatch, remote  # noqa: E402

URL = "https://api.test/x"
NOW = 1_800_000_000.0
#: The most a read may wait between its tries, in seconds, all pauses together.
TOTAL_WAIT = 120.0

#: Every GitHub GET of the engine: its error class and the call.
READS = {
    "converge._request": (
        writer.ApplyError,
        lambda: converge._request("GET", URL, "t"),
    ),
    "converge._optional": (writer.ApplyError, lambda: converge._optional(URL, "t")),
    "remote._request": (remote.RemoteError, lambda: remote._request(URL, "t")),
}
#: Every method the engine writes with, and DELETE.
WRITES = {
    **{
        method: (
            writer.ApplyError,
            lambda method=method: converge._request(method, URL, "t", {"a": 1}),
        )
        for method in ("POST", "PATCH", "PUT", "DELETE")
    },
    "dispatch POST": (dispatch.DispatchError, lambda: dispatch._post(URL, "t", {})),
}


def answer(status: int = 200, body: bytes = b'{"ok": true}') -> io.BytesIO:
    response = io.BytesIO(body)
    response.status = status  # type: ignore[attr-defined]
    return response


def cut_short() -> io.BytesIO:
    """An answer whose connection is lost while its body is read."""
    response = answer()
    response.read = mock.Mock(  # type: ignore[method-assign]
        side_effect=http.client.IncompleteRead(b"{", 9)
    )
    return response


def refused(
    status: int, headers: dict[str, str] | None = None, body: bytes = b""
) -> urllib.error.HTTPError:
    message = email.message.Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError(URL, status, "refused", message, io.BytesIO(body))


#: Failures that pass: what the first try raises or returns.
SHORT = {
    "connection closed": lambda: http.client.RemoteDisconnected("closed"),
    "connection reset": lambda: ConnectionResetError("reset by peer"),
    "not sent": lambda: urllib.error.URLError("no route"),
    "timeout": lambda: TimeoutError("timed out"),
    "answer cut short": cut_short,
    "500": lambda: refused(500),
    "502": lambda: refused(502),
    "503": lambda: refused(503),
    "504": lambda: refused(504),
    "429": lambda: refused(429, {"Retry-After": "7"}),
    "403 retry-after": lambda: refused(403, {"Retry-After": "7"}),
    "403 none remaining": lambda: refused(
        403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(NOW) + 7)}
    ),
    "403 secondary limit": lambda: refused(
        403, body=b'{"message": "You have exceeded a secondary rate limit."}'
    ),
}
#: Answers that no repeat changes.
FINAL = {
    "400": lambda: refused(400),
    "401": lambda: refused(401),
    "403": lambda: refused(403, body=b'{"message": "Resource not accessible"}'),
    "403 quota left": lambda: refused(403, {"X-RateLimit-Remaining": "4999"}),
    "422": lambda: refused(422),
}


class ReadRetry(unittest.TestCase):
    def setUp(self) -> None:
        self.pauses: list[float] = []
        for name, stand_in in (
            ("_sleep", self.pauses.append),
            ("_now", lambda: NOW),
        ):
            # ``create``: on a tree without the repeat these are absent, and the
            # tests below must fail there for the missing repeat, not for a name.
            patch = mock.patch.object(remote, name, stand_in, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    def urlopen(self, *results: object):  # noqa: ANN201 - a mock patcher
        """The transport, answering each try with the next of ``results``."""
        self.sent = mock.Mock(side_effect=list(results))
        return mock.patch.object(urllib.request, "urlopen", self.sent)


class RepeatedTests(ReadRetry):
    def test_a_read_that_fails_once_succeeds_on_the_repeat(self) -> None:
        for failure, make in SHORT.items():
            for name, (_, read) in READS.items():
                with (
                    self.subTest(failure=failure, read=name),
                    self.urlopen(make(), answer()),
                ):
                    self.pauses.clear()
                    status, body = read()
                    self.assertEqual(200, status)
                    self.assertEqual(
                        {"ok": True},
                        json.loads(body) if isinstance(body, bytes) else body,
                    )
                    self.assertEqual(2, self.sent.call_count)
                    self.assertEqual(1, len(self.pauses))
                    self.assertGreater(self.pauses[0], 0)

    def test_a_rate_limit_waits_as_long_as_github_says(self) -> None:
        # GitHub: retry-after, else x-ratelimit-reset, else at least one minute.
        for failure, least in (
            ("429", 7),
            ("403 retry-after", 7),
            ("403 none remaining", 7),
            ("403 secondary limit", 60),
        ):
            with (
                self.subTest(failure=failure),
                self.urlopen(SHORT[failure](), answer()),
            ):
                self.pauses.clear()
                converge._optional(URL, "t")
                self.assertGreaterEqual(self.pauses[0], least)
                self.assertLessEqual(self.pauses[0], least + 1)

    def test_every_try_failing_ends_with_the_same_error_and_a_bounded_wait(
        self,
    ) -> None:
        for failure, make in SHORT.items():
            for name, (error, read) in READS.items():
                tries = [make() for _ in range(10)]
                with (
                    self.subTest(failure=failure, read=name),
                    self.urlopen(*tries),
                ):
                    self.pauses.clear()
                    with self.assertRaises(error):
                        read()
                    self.assertEqual(3, self.sent.call_count)
                    self.assertEqual(2, len(self.pauses))
                    self.assertLessEqual(sum(self.pauses), TOTAL_WAIT)

    def test_a_limit_that_outlasts_the_longest_pause_is_not_waited_for(self) -> None:
        # Asking earlier than GitHub allows would only extend the limit.
        for limit in (
            refused(429, {"Retry-After": "3600"}),
            refused(
                403,
                {
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(int(NOW) + 3600),
                },
            ),
        ):
            with self.subTest(status=limit.code), self.urlopen(limit, answer()):
                with self.assertRaisesRegex(writer.ApplyError, str(limit.code)):
                    converge._optional(URL, "t")
                self.assertEqual(1, self.sent.call_count)
                self.assertEqual([], self.pauses)

    def test_a_limits_text_is_still_reported(self) -> None:
        # The text is read to recognize the limit, and the caller reports it.
        limit = SHORT["403 secondary limit"]
        with self.urlopen(limit(), limit(), limit()):
            with self.assertRaisesRegex(writer.ApplyError, "403.*secondary rate limit"):
                converge._request("GET", URL, "t")


class NotRepeatedTests(ReadRetry):
    def test_a_write_is_sent_once_in_every_failure(self) -> None:
        for failure, make in {**SHORT, **FINAL}.items():
            for name, (error, write) in WRITES.items():
                if failure == "answer cut short" and name == "dispatch POST":
                    continue  # it reads no body, so there is nothing to lose
                with (
                    self.subTest(failure=failure, write=name),
                    self.urlopen(make(), answer()),
                ):
                    with self.assertRaises(error):
                        write()
                    self.assertEqual(1, self.sent.call_count)
        self.assertEqual([], self.pauses)

    def test_a_final_answer_is_not_asked_for_again(self) -> None:
        for failure, make in FINAL.items():
            for name, (error, read) in READS.items():
                with (
                    self.subTest(failure=failure, read=name),
                    self.urlopen(make(), answer()),
                ):
                    with self.assertRaises(error):
                        read()
                    self.assertEqual(1, self.sent.call_count)
        self.assertEqual([], self.pauses)

    def test_a_404_is_an_answer_where_it_was_one(self) -> None:
        for read, expected in (
            (READS["converge._optional"][1], (404, {})),
            (READS["remote._request"][1], (404, b"")),
        ):
            with self.urlopen(refused(404), answer()):
                self.assertEqual(expected, read())
                self.assertEqual(1, self.sent.call_count)
        with self.urlopen(refused(404), answer()):
            with self.assertRaises(writer.ApplyError):
                converge._request("GET", URL, "t")
            self.assertEqual(1, self.sent.call_count)
        self.assertEqual([], self.pauses)


class DiscoveryTests(ReadRetry):
    """The run this comes from: one lost connection in discovery."""

    NAMES = ("Quantum-L9/first", "Quantum-L9/second")

    def discover(self, failing: str, times: int) -> list[str]:
        """``discover`` where every repository declares bindings and the URL that
        ends in ``failing`` loses its first ``times`` connections."""
        left = [times]

        def urlopen(request, timeout=None):  # noqa: ANN001, ANN202 - the transport
            url = request.full_url
            if url.endswith(failing) and left[0]:
                left[0] -= 1
                raise http.client.RemoteDisconnected("closed without response")
            if "/orgs/" in url:
                return answer(
                    body=json.dumps([{"full_name": n} for n in self.NAMES]).encode()
                )
            return answer()

        with mock.patch.object(urllib.request, "urlopen", urlopen):
            return converge.discover("Quantum-L9", "t")

    def test_one_lost_connection_changes_nothing(self) -> None:
        for failing in ("page=1", "second/contents/.l9/bindings.yaml"):
            with self.subTest(failing=failing):
                self.assertEqual(list(self.NAMES), self.discover(failing, 1))

    def test_a_read_that_never_answers_reports_no_shorter_list(self) -> None:
        for failing in ("page=1", "second/contents/.l9/bindings.yaml"):
            with (
                self.subTest(failing=failing),
                self.assertRaisesRegex(writer.ApplyError, "RemoteDisconnected"),
            ):
                self.discover(failing, 99)


if __name__ == "__main__":
    unittest.main()
