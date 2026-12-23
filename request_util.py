"""Run commands and make HTTP requests, such as of the APIs of web services.

GitHub requests go through the `gh` command, which handles authentication.
"""

from __future__ import annotations

import contextlib
import email.utils
import gzip
import json
import math
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.client import HTTPException
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

# How long, in seconds, a command can run before run stops it.
COMMAND_TIMEOUT = 300
# How long, in seconds, http waits for the server to connect or to send data.
HTTP_TIMEOUT = 60
# How many times http retries a request that the server refuses with status 429 (Too Many
# Requests), as CircleCI does when a client makes more than 50 requests in a second.
HTTP_RATE_LIMIT_RETRIES = 5
# The most seconds that http waits before it retries a request.  If the server asks for a
# longer wait, http does not retry the request, because a request made too soon can extend
# the server's rate limit.
HTTP_MAX_RETRY_WAIT = 60.0

# The errors that a command or an HTTP request can raise.
REQUEST_ERRORS = (
    # A failed connection, such as a urllib.error.URLError, a TimeoutError, or a
    # ConnectionResetError.
    OSError,
    # A failed connection, such as an http.client.IncompleteRead.
    HTTPException,
    # A command that exited with a nonzero status.
    subprocess.CalledProcessError,
    # A command that ran longer than COMMAND_TIMEOUT seconds.
    subprocess.TimeoutExpired,
    # A response that is not JSON, or that is JSON of an unexpected form.
    ValueError,
    # A response that lacks an expected field.
    KeyError,
)

# Matches a URL of GitHub, such as "https://api.github.com/repos/ORG/REPO",
# "https://raw.githubusercontent.com/ORG/REPO/main/build.gradle", or one with a user name,
# such as "https://x-access-token@github.com/ORG/REPO.git", but not a URL of GitHub
# Packages, such as "https://maven.pkg.github.com/ORG/REPO".
GITHUB_URL_RE = r"https?://([^/@\s]+@)?([a-z]+\.)?github(usercontent)?\.com\b"

# Matches git's report that GitHub refused a request with status 403, as in "fatal: unable
# to access 'https://github.com/ORG/REPO.git/': The requested URL returned error: 403".
# The URL of GitHub is the one that git could not access, not another URL on the line.
GIT_GITHUB_403_RE = (
    rf"unable to access '{GITHUB_URL_RE}[^']*': The requested URL returned error: 403([^0-9]|$)"
)

# Regular expressions, each of which matches a message that shows that a network request
# failed for a reason that might go away by itself, such as "HTTP 502: Bad Gateway",
# "Connection refused", or "Could not resolve host: github.com".  They are meant to be
# matched without regard to case.  A 403 status is transient in a message that names a
# URL of GitHub, because GitHub responds with 403 to a client that exceeds its rate
# limit.  Such a message is one such as "Received status code 403", or one with which a
# Git client reports a 403 status:  git's "The requested URL returned error: 403" or
# JGit's "git-upload-pack not permitted on 'https://github.com/ORG/REPO.git/'".  A 403
# status from another server, such as a private Maven repository, is not transient,
# because the usual cause is missing or wrong credentials.  GitHub also responds with 403
# for a reason that recurs, such as a push that the credentials do not permit or a token
# that is not authorized for an organization's SAML single sign-on, and these patterns
# match such a refusal too, because a pattern that tests one line cannot tell it from a
# rate limit.  Git, but not JGit, prints GitHub's explanation of such a refusal on an
# earlier line, such as "remote: Permission to ORG/REPO.git denied to USER.".
TRANSIENT_NETWORK_PATTERNS = [
    rf"{GITHUB_URL_RE}.*(status|response) code:? 403([^0-9]|$)",
    rf"(status|response) code:? 403([^0-9].*)?{GITHUB_URL_RE}",
    GIT_GITHUB_403_RE,
    rf"git-upload-pack not permitted on '?{GITHUB_URL_RE}",
    r"(status|response) code:? (408|429|5[0-9][0-9])([^0-9]|$)",
    r"HTTP[/0-9.]*( error| status)?:? (408|429|500|502|503|504)([^0-9]|$)",
    r"The requested URL returned error: (408|429|5[0-9][0-9])([^0-9]|$)",
    r"Too Many Requests",
    r"toomanyrequests",
    r"rate limit (exceeded|reached)",
    r"exceeded (a |the )?(secondary )?rate limit",
    r"Service Unavailable",
    r"Bad Gateway",
    r"Gateway Time-?out",
    r"Connect(ion)? timed out",
    r"Connection (reset|refused)",
    r"Read timed out",
    r"SocketTimeoutException",
    r"Network is unreachable",
    # curl's report that it could not connect, as in "Failed to connect to github.com port
    # 443 after 56 ms: Could not connect to server".  The pattern requires curl's "Failed to
    # connect to HOST port N", so that it does not match a PostgreSQL client's "could not
    # connect to server: No such file or directory", which usually means that the job
    # never started its database server.
    r"Failed to connect to \S+ port \d+.*: Could(n't| not) connect to server",
    r"UnknownHostException",
    r"Temporary failure in name resolution",
    r"Could not resolve host",
    r"Premature end of Content-Length",
    r"Remote host terminated the handshake",
    r"TLS handshake timeout",
    r"i/o timeout",
    r"early EOF",
    # A failure of git's HTTP request, such as "error: RPC failed; curl 56 GnuTLS recv
    # error (-9)".  One with a 4xx status, such as "error: RPC failed; HTTP 403 curl 22 The
    # requested URL returned error: 403", is not matched, because it names no server;
    # statuses 408 and 429 match another pattern.
    r"RPC failed(?!; HTTP 4)",
    r"remote end hung up unexpectedly",
    # An SSH connection that the server closed, as in "Connection to github.com closed by
    # remote host.", "Connection closed by remote host", or "Connection closed by
    # 140.82.112.3 port 22".
    r"Connection (to \S+ )?closed by (remote host|\S+ port \d+)",
    r"gnutls_handshake\(\) failed",
    r"SSL_ERROR_SYSCALL",
]


def run(cmd: list[str]) -> str:
    """Run the given command, and return its standard output.

    If the command fails, this raises subprocess.CalledProcessError, whose stdout and stderr
    are strings.  If the command runs longer than COMMAND_TIMEOUT seconds, this stops it and
    raises subprocess.TimeoutExpired.

    Args:
        cmd: a command and its arguments, such as ["gh", "api", "repos/ORG/REPO"].

    Returns:
        The command's standard output, in which any byte that is not part of a UTF-8
        character is replaced.  The output retains each carriage return, as in the
        progress messages of a CI job's log.
    """
    # Given an encoding, subprocess.run would convert each "\r" and "\r\n" to "\n".
    result = subprocess.run(cmd, check=False, capture_output=True, timeout=COMMAND_TIMEOUT)
    stdout = result.stdout.decode("utf-8", errors="replace")
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace")
        raise subprocess.CalledProcessError(result.returncode, cmd, stdout, stderr)
    return stdout


def gh_api(path: str, *, paginate: bool = False) -> Any:
    """Make the given GitHub API request with `gh api`, and return the response.

    Args:
        path: a request, such as "repos/ORG/REPO/actions/runs/123".
        paginate: True if every page of the response should be read.

    Returns:
        The response, parsed as JSON; with paginate, a list of the pages.
    """
    if paginate:
        return json.loads(run(["gh", "api", "--paginate", "--slurp", path]))
    return json.loads(run(["gh", "api", path]))


def http(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    *,
    refusals: Mapping[int, str] | None = None,
) -> bytes:
    """Make the given HTTP request, and return the response body.

    If the server refuses the request with status 429 (Too Many Requests), this waits as
    retry_wait says and retries the request, up to HTTP_RATE_LIMIT_RETRIES times, with a
    notice on standard error.  It does not retry if the wait would exceed
    HTTP_MAX_RETRY_WAIT.

    Args:
        method: an HTTP method, such as "GET".
        url: a URL.
        headers: HTTP headers.
        body: a request body, which is sent as JSON, or None for no body.
        refusals: a map from each successful status with which the server refuses the
            request, such as one that a sign-in page has, to a description of it.

    Returns:
        The response body, decompressed if the server compressed it.

    Raises:
        urllib.error.HTTPError: if the server refuses the request, with an error status
            or with a status in refusals.
    """
    headers = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    retries = 0
    while True:
        try:
            return http_once(req, refusals)
        except urllib.error.HTTPError as e:
            if e.code != HTTPStatus.TOO_MANY_REQUESTS or retries >= HTTP_RATE_LIMIT_RETRIES:
                raise
            wait = retry_wait(e, retries)
            if wait > HTTP_MAX_RETRY_WAIT:
                raise
            e.close()
        print(
            f"{url}: the server refused the request with status 429 (Too Many Requests);"
            f" retrying in {wait:g} seconds",
            file=sys.stderr,
        )
        time.sleep(wait)
        retries += 1


def http_once(req: urllib.request.Request, refusals: Mapping[int, str] | None) -> bytes:
    """Make the given HTTP request once, and return the response body.

    Args:
        req: an HTTP request.
        refusals: a map from each successful status with which the server refuses the
            request, such as one that a sign-in page has, to a description of it.

    Returns:
        The response body, decompressed if the server compressed it.

    Raises:
        urllib.error.HTTPError: if the server refuses the request, with an error status
            or with a status in refusals.
    """
    url = req.full_url
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as response:
        if refusals and response.status in refusals:
            msg = refusals[response.status]
            raise urllib.error.HTTPError(url, response.status, msg, response.headers, None)
        content = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            content = gzip.decompress(content)
    return content


def retry_wait(error: urllib.error.HTTPError, retries: int) -> float:
    """Return how many seconds to wait before retrying the request that the server refused.

    Args:
        error: the server's refusal of a request, whose "Retry-After" header, if any,
            gives a number of seconds, such as "1", or a time, such as
            "Sun, 29 Nov 2026 22:56:30 GMT".
        retries: how many times the request has been retried, such as 0.

    Returns:
        The wait that the "Retry-After" header requests, but at least 0; or, if the header
        is absent or is neither a number nor a time, 2 ** retries seconds, but at most
        HTTP_MAX_RETRY_WAIT.
    """
    wait = min(2.0**retries, HTTP_MAX_RETRY_WAIT)
    if value := (error.headers.get("Retry-After") if error.headers else None):
        requested = math.nan
        try:
            requested = float(value)
        except ValueError:
            # Python 3.9 raises a TypeError for a value that is not a time.
            with contextlib.suppress(TypeError, ValueError):
                retry_at = email.utils.parsedate_to_datetime(value)
                # A time without a time zone, such as one in "-0000", is ambiguous.
                if retry_at.tzinfo is not None:
                    requested = retry_at.timestamp() - time.time()
        if not math.isnan(requested):
            wait = requested
    return max(wait, 0.0)


class _HeadPreservingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """A redirect handler that makes a HEAD request after a redirect of a HEAD request.

    In older versions of Python, such as 3.9, urllib.request.HTTPRedirectHandler makes a
    GET request after any redirect, so a HEAD request that is redirected would transfer
    the response body.  A redirect of a request with another method is handled as
    urllib.request.HTTPRedirectHandler handles it.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Return the request to make after a redirect, which is HEAD if the given one is.

        Returns:
            The request, or None if the redirect should not be followed.
        """
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and req.get_method() == "HEAD":
            new.method = "HEAD"
        return new


def head(url: str) -> None:
    """Make an HTTP HEAD request of the given URL, following redirects with HEAD requests.

    Unlike http, this reads no response body, so it transfers no file.

    Args:
        url: a URL.

    Raises:
        urllib.error.HTTPError: if the server responds with an error status.
    """  # ruff: ignore[docstring-extraneous-exception]  -- opener.open raises it
    opener = urllib.request.build_opener(_HeadPreservingRedirectHandler)
    req = urllib.request.Request(url, method="HEAD")
    with opener.open(req, timeout=HTTP_TIMEOUT):
        pass


def request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    *,
    refusals: Mapping[int, str] | None = None,
) -> Any:
    """Make the given HTTP request, whose response is JSON, and return the parsed response.

    Args:
        method: an HTTP method, such as "GET".
        url: a URL.
        headers: HTTP headers.
        body: a request body, which is sent as JSON, or None for no body.
        refusals: a map from each successful status with which the server refuses the
            request to a description of it, as for http.

    Returns:
        The response body, parsed as JSON, or None if it is empty.
    """
    content = http(method, url, headers, body, refusals=refusals)
    return json.loads(content) if content else None


def json_object(response: Any, url: str) -> dict[str, Any]:
    """Return the given response if it is a JSON object, or raise ValueError if it is not.

    Args:
        response: a response body parsed as JSON, as request returns it, such as a dict or
            (for an empty body) None.
        url: the URL that response came from; used for diagnostics.

    Returns:
        response, if it is a dict.

    Raises:
        ValueError: if response is not a dict.
    """
    if not isinstance(response, dict):
        msg = f"{url} returned {response!r} instead of a JSON object"
        raise ValueError(msg)  # ruff: ignore[type-check-without-type-error]
    return response


def request_object(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    *,
    refusals: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """Return the given HTTP request's response, or raise ValueError if it is not a JSON object.

    Args:
        method: the HTTP method, such as "GET".
        url: a URL.
        headers: the HTTP headers.
        body: the request body, which is sent as JSON, or None for no body.
        refusals: a map from each successful status with which the server refuses the
            request to a description of it, as for http.

    Returns:
        The response body, parsed as JSON.
    """
    return json_object(request(method, url, headers, body, refusals=refusals), url)


def failure(e: Exception) -> str:
    """Return a description of the given failed command or HTTP request.

    Args:
        e: an exception that a command or an HTTP request raised.

    Returns:
        A description of e, including any error output or error response.
    """
    if isinstance(e, subprocess.CalledProcessError):
        return (e.stderr or "").strip() or str(e)
    if isinstance(e, urllib.error.HTTPError):
        body = e.read().decode(errors="replace") if e.fp else ""
        return f"{e} {error_message(body)}".strip()
    if isinstance(e, KeyError):
        # str(e) is only the name of the field, in quotation marks.
        return f"the response lacks an expected field: {e}"
    return str(e)


def error_message(text: str) -> str:
    """Return the explanation in the given body of an HTTP error response.

    The body can be a long HTML page.

    Args:
        text: a body of an HTTP error response.

    Returns:
        One line:  the "message" of a JSON body, the title of an HTML body, or else the
        start of the body.
    """
    try:
        body = json.loads(text)
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            text = body["message"]
    except ValueError:
        if match := re.search(r"<title>(.*?)</title>", text, re.DOTALL | re.IGNORECASE):
            text = match[1]
    text = " ".join(text.split())
    return text if len(text) <= 200 else text[:200] + "..."
