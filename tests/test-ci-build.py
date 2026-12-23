"""Tests for the ci_build and request_util modules.

The tests contact no server:  fakes replace the HTTP requests that the modules make.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import time
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

TOPLEVEL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOPLEVEL))

import ci_build  # ruff: ignore[module-import-not-at-top-of-file]
import request_util  # ruff: ignore[module-import-not-at-top-of-file]


class CiBuildTest(unittest.TestCase):
    """Tests for ci_build and request_util."""

    def test_azure_build_url_from_url(self) -> None:
        """The organization, project, and build are found in an Azure Pipelines URL."""
        for url in [
            "https://dev.azure.com/org/proj/_build/results?buildId=500&view=logs&jobId=a",
            "https://org.visualstudio.com/proj/_build/results?buildId=500",
        ]:
            with self.subTest(url=url):
                parsed = ci_build.AzureBuildUrlParts.from_url(url)
                self.assertEqual(parsed, ci_build.AzureBuildUrlParts("org", "proj", 500))
                assert parsed is not None
                self.assertEqual((parsed.org, parsed.project, parsed.build), ("org", "proj", 500))
        self.assertIsNone(ci_build.AzureBuildUrlParts.from_url("https://example.com/build/1"))

    def test_circleci_project_of_url(self) -> None:
        """The project slug is found in each kind of CircleCI URL that contains it."""
        workflow = "ecc46ce8-0000-0000-0000-000000000000"
        for url, expected in [
            (
                f"https://app.circleci.com/pipelines/github/org/repo/7/workflows/{workflow}",
                "gh/org/repo",
            ),
            (
                f"https://app.circleci.com/pipelines/circleci/AbC/dEf/7/workflows/{workflow}/jobs/9",
                "circleci/AbC/dEf",
            ),
            ("https://circleci.com/gh/org/repo/230602?utm_campaign=x", "gh/org/repo"),
            ("https://circleci.com/gh/org/repo/230602/", "gh/org/repo"),
            ("http://circleci.com/bitbucket/org/repo/230602", "bb/org/repo"),
            ("https://app.circleci.com/jobs/github/org/repo/123", "gh/org/repo"),
            (f"https://app.circleci.com/workflow/{workflow}", None),
        ]:
            with self.subTest(url=url):
                self.assertEqual(ci_build.circleci_project_of_url(url), expected)

    def test_circleci_url_parts_from_url(self) -> None:
        """The workflow, project, and job are found in each kind of CircleCI URL."""
        workflow = "ecc46ce8-0000-0000-0000-000000000000"
        for url, expected in [
            (f"https://app.circleci.com/workflow/{workflow}", (workflow, None, None)),
            (
                f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{workflow}/jobs/9",
                (workflow, "gh/org/repo", 9),
            ),
            ("https://app.circleci.com/pipelines/github/org/repo/7", (None, "gh/org/repo", None)),
            (
                "https://circleci.com/gh/org/repo/230602?utm_campaign=x",
                (None, "gh/org/repo", 230602),
            ),
            ("https://circleci.com/docs/", (None, None, None)),
            ("https://example.com/build/1", None),
        ]:
            with self.subTest(url=url):
                parsed = ci_build.CircleciUrlParts.from_url(url)
                self.assertEqual(parsed, expected)
                if parsed is not None:
                    self.assertEqual((parsed.workflow, parsed.project, parsed.job), expected)
        self.assertEqual(ci_build.CircleciUrlParts(workflow, None, 9).lookup_workflow(), workflow)

    def test_azure_sign_in_page(self) -> None:
        """A response that is not JSON marks the project private, and credentials are used."""
        url = "https://dev.azure.com/org/project/_apis/build/builds"
        calls = []

        def http(
            _method: str, _url: str, headers: dict[str, str] | None, *_: Any, **_kwargs: Any
        ) -> bytes:
            calls.append(bool(headers))
            return b"{}" if headers else b"<html>Sign in</html>"

        with (
            mock.patch.object(request_util, "http", http),
            mock.patch.object(ci_build, "azure_headers", return_value={"Authorization": "x"}),
            mock.patch.object(ci_build, "_azure_private_projects", set()),
        ):
            self.assertEqual(ci_build.azure_get(url), {})
            self.assertEqual(ci_build.azure_get(url), {})
        self.assertEqual(calls, [False, True, True])

    def test_azure_not_found(self) -> None:
        """A 404 that credentials do not fix does not mark the project private."""
        url = "https://dev.azure.com/org/project/_apis/build/builds/1"
        calls = []

        def http(
            _method: str, url: str, headers: dict[str, str] | None, *_: Any, **_kwargs: Any
        ) -> bytes:
            calls.append(bool(headers))
            status = 401 if headers else 404
            raise urllib.error.HTTPError(url, status, "Refused", Message(), io.BytesIO())

        with (
            mock.patch.object(request_util, "http", http),
            mock.patch.object(ci_build, "azure_headers", return_value={"Authorization": "x"}),
            mock.patch.object(ci_build, "_azure_private_projects", set()),
        ):
            for _ in range(2):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    ci_build.azure_get(url)
                raised.exception.close()
        self.assertEqual(calls, [False, True, False, True])

    def test_azure_token_expiration(self) -> None:
        """A token from `az` is replaced before it expires, and a failed `az` is retried."""
        now = time.time()
        soon = now + ci_build.AZURE_TOKEN_MARGIN - 1  # too soon to use the token
        later = now + ci_build.AZURE_TOKEN_MARGIN + 3600
        outputs: list[Any] = [
            json.dumps({"accessToken": "t1", "expires_on": soon}),
            json.dumps({"accessToken": "t2", "expires_on": later}),
            subprocess.CalledProcessError(1, "az"),
            subprocess.CalledProcessError(1, "az"),
            json.dumps({"accessToken": "t3", "expires_on": later}),
        ]

        def run(_cmd: list[str]) -> str:
            output = outputs.pop(0)
            if isinstance(output, Exception):
                raise output
            return output

        with (
            mock.patch.dict(ci_build.os.environ, {"AZURE_DEVOPS_EXT_PAT": ""}),
            mock.patch.object(request_util, "run", run),
            mock.patch.object(ci_build, "_azure_token_headers", None),
        ):
            self.assertEqual(ci_build.azure_headers(), {"Authorization": "Bearer t1"})
            self.assertEqual(ci_build.azure_headers(), {"Authorization": "Bearer t2"})
            self.assertEqual(ci_build.azure_headers(), {"Authorization": "Bearer t2"})
            self.assertEqual(len(outputs), 3)
            # Force the token to be replaced, and retry each failed `az` at once.
            ci_build._azure_token_headers = None  # ruff: ignore[private-member-access]
            with mock.patch.object(ci_build, "AZURE_TOKEN_RETRY", 0):
                self.assertEqual(ci_build.azure_headers(), {})
                self.assertEqual(ci_build.azure_headers(), {})
                self.assertEqual(ci_build.azure_headers(), {"Authorization": "Bearer t3"})
        self.assertEqual(outputs, [])

    def test_circleci_items_empty_response(self) -> None:
        """An empty response for a page of items raises an error in REQUEST_ERRORS."""
        with (
            mock.patch.object(request_util, "http", return_value=b""),
            self.assertRaises(request_util.REQUEST_ERRORS),
        ):
            list(ci_build.circleci_items("/v2/workflow/ID/job"))

    def test_request_object(self) -> None:
        """A JSON object is returned; an empty body or other JSON raises ValueError."""
        url = "https://example.com/"
        with mock.patch.object(request_util, "http", return_value=b'{"a": 1}'):
            self.assertEqual(request_util.request_object("GET", url), {"a": 1})
        for content in [b"", b"[]", b'[{"a": 1}]', b'"a"', b"null", b"1"]:
            with (
                self.subTest(content=content),
                mock.patch.object(request_util, "http", return_value=content),
                self.assertRaises(ValueError),
            ):
                request_util.request_object("GET", url)

    def test_circleci_lookup_workflow_not_object(self) -> None:
        """A job lookup whose response is not a JSON object raises an error in REQUEST_ERRORS."""
        parts = ci_build.CircleciUrlParts(None, "gh/org/repo", 123)
        for content in [b"", b"[]"]:
            with (
                self.subTest(content=content),
                mock.patch.object(request_util, "http", return_value=content),
                self.assertRaises(request_util.REQUEST_ERRORS),
            ):
                parts.lookup_workflow()

    def test_circleci_lookup_workflow(self) -> None:
        """A job's workflow is looked up when its URL does not name the workflow."""
        parts = ci_build.CircleciUrlParts(None, "gh/org/repo", 123)
        response = b'{"latest_workflow": {"id": "W"}}'
        with mock.patch.object(request_util, "http", return_value=response):
            self.assertEqual(parts.lookup_workflow(), "W")

    def test_azure_request_refusals(self) -> None:
        """A request of Azure DevOps treats a sign-in page as a refusal; another does not."""
        refusals = []

        def http(*_: Any, **kwargs: Any) -> bytes:
            refusals.append(kwargs.get("refusals"))
            return b"{}"

        with mock.patch.object(request_util, "http", http):
            ci_build.azure_request("GET", "https://dev.azure.com/org/p/_apis/build/builds", {})
            request_util.request("GET", "https://example.com/")
        self.assertEqual(refusals, [ci_build.AZURE_SIGN_IN, None])

    def test_command_timeout(self) -> None:
        """A command that runs too long is stopped, with an error in REQUEST_ERRORS."""
        with (
            mock.patch.object(request_util, "COMMAND_TIMEOUT", 0.1),
            self.assertRaises(request_util.REQUEST_ERRORS) as cm,
        ):
            request_util.run(["sleep", "10"])
        self.assertIsInstance(cm.exception, subprocess.TimeoutExpired)

    def test_command_output(self) -> None:
        """A command's output keeps its carriage returns, and invalid UTF-8 is replaced."""
        output = request_util.run(["printf", r"50%%\r100%%\r\nd\303\251j\303\240 \377\n"])
        self.assertEqual(output, "50%\r100%\r\nd\u00e9j\u00e0 \ufffd\n")

    def test_command_failure(self) -> None:
        """The error for a command that fails holds the command's output, as strings."""
        with self.assertRaises(subprocess.CalledProcessError) as cm:
            request_util.run(["sh", "-c", r"printf 'a\rb\n'; printf 'bad \377\n' >&2; exit 3"])
        self.assertEqual(cm.exception.returncode, 3)
        self.assertEqual(cm.exception.stdout, "a\rb\n")
        self.assertEqual(cm.exception.stderr, "bad \ufffd\n")
        self.assertEqual(request_util.failure(cm.exception), "bad \ufffd")

    def test_missing_field(self) -> None:
        """The description of a response that lacks a field says so, and names the field."""
        response = json.loads('{"id": 151}')
        with self.assertRaises(request_util.REQUEST_ERRORS) as cm:
            response["conclusion"]
        self.assertEqual(
            request_util.failure(cm.exception),
            "the response lacks an expected field: 'conclusion'",
        )

    def test_azure_temporary_failure(self) -> None:
        """A temporary failure of an anonymous request does not mark the project private."""
        url = "https://dev.azure.com/org/project/_apis/build/builds"
        calls = []

        def http(
            _method: str, url: str, headers: dict[str, str] | None, *_: Any, **_kwargs: Any
        ) -> bytes:
            calls.append(bool(headers))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    url, 503, "Service Unavailable", Message(), io.BytesIO()
                )
            return b"{}"

        with (
            mock.patch.object(request_util, "http", http),
            mock.patch.object(ci_build, "azure_headers", return_value={"Authorization": "x"}),
            mock.patch.object(ci_build, "_azure_private_projects", set()),
        ):
            with self.assertRaises(urllib.error.HTTPError) as raised:
                ci_build.azure_get(url)
            raised.exception.close()
            self.assertEqual(ci_build.azure_get(url), {})
        self.assertEqual(calls, [False, False])

    def test_http_retries_rate_limited_request(self) -> None:
        """A request that the server refuses with status 429 is retried after a wait.

        A request is retried at most HTTP_RATE_LIMIT_RETRIES times, with a notice on standard
        error.  A refusal with another status, or one that asks for a wait longer than
        HTTP_MAX_RETRY_WAIT, is not retried.
        """

        def refusal(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
            headers = Message()
            if retry_after is not None:
                headers["Retry-After"] = retry_after
            return urllib.error.HTTPError("https://x/", code, "refused", headers, io.BytesIO())

        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.headers = Message()
        response.read.return_value = b"body"
        limit = request_util.HTTP_RATE_LIMIT_RETRIES
        for outcomes, expected, waits in [
            ([refusal(429, "1"), refusal(429), response], b"body", [1.0, 2.0]),
            ([refusal(500), response], 500, []),
            ([refusal(429, "0")] * (limit + 1) + [response], 429, [0.0] * limit),
            ([refusal(429, "100000"), response], 429, []),
        ]:
            sleeps: list[float] = []
            stderr = io.StringIO()
            with (
                self.subTest(expected=expected, waits=waits),
                contextlib.redirect_stderr(stderr),
                mock.patch.object(request_util.urllib.request, "urlopen", side_effect=outcomes),
                mock.patch.object(request_util, "time") as fake_time,
            ):
                fake_time.sleep.side_effect = sleeps.append
                if isinstance(expected, bytes):
                    self.assertEqual(request_util.http("GET", "https://x/"), expected)
                else:
                    with self.assertRaises(urllib.error.HTTPError) as cm:
                        request_util.http("GET", "https://x/")
                    self.assertEqual(cm.exception.code, expected)
                    cm.exception.close()
            self.assertEqual(sleeps, waits)
            self.assertEqual(stderr.getvalue().count("retrying in"), len(waits))

    def test_retry_wait(self) -> None:
        """The wait is what "Retry-After" requests, or else doubles with each retry.

        The wait is at least 0, and a wait that doubles is at most HTTP_MAX_RETRY_WAIT.
        """

        def wait(retry_after: str | None, retries: int = 0) -> float:
            headers = Message()
            if retry_after is not None:
                headers["Retry-After"] = retry_after
            with urllib.error.HTTPError("https://x/", 429, "refused", headers, None) as error:
                return request_util.retry_wait(error, retries)

        self.assertEqual(wait("3"), 3.0)
        self.assertEqual(wait("0.5"), 0.5)
        self.assertEqual(wait("-1"), 0.0)
        self.assertEqual(wait("100000"), 100000.0)
        self.assertEqual(wait(None), 1.0)
        self.assertEqual(wait(None, 2), 4.0)
        self.assertEqual(wait(None, 20), request_util.HTTP_MAX_RETRY_WAIT)
        self.assertEqual(wait("soon", 1), 2.0)
        self.assertEqual(wait("nan", 1), 2.0)
        self.assertEqual(wait("Sun, 29 Nov 2026 22:56:30 -0000", 1), 2.0)
        self.assertEqual(wait("Sun, 29 Nov 1998 22:56:30 GMT"), 0.0)
        future = time.time() + 30
        self.assertAlmostEqual(
            wait(time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(future))), 30, delta=2
        )


if __name__ == "__main__":
    unittest.main()
