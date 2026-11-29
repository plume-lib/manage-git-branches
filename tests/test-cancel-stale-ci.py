"""Tests for the cancel-stale-ci script.

The tests contact no server:  fakes replace the HTTP requests that the script makes and
the pr-status function that it calls to read GitHub.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import io
import json
import re
import subprocess
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

TOPLEVEL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOPLEVEL))

import cancel_stale_ci  # ruff: ignore[module-import-not-at-top-of-file]
import ci_build  # ruff: ignore[module-import-not-at-top-of-file]
import request_util  # ruff: ignore[module-import-not-at-top-of-file]

CIRCLECI = "https://circleci.com/api/v2"

Check = cancel_stale_ci.Check
BuildState = cancel_stale_ci.BuildState
PrFacts = cancel_stale_ci.PrFacts
PrHead = cancel_stale_ci.PrHead


class CancelStaleCiTest(unittest.TestCase):
    """Tests for cancel-stale-ci."""

    def setUp(self) -> None:
        """Forget the CircleCI responses of other tests."""
        cancel_stale_ci.recent_pipelines.cache_clear()
        cancel_stale_ci.unfinished_workflows.cache_clear()

    def test_options(self) -> None:
        """An unknown option is rejected before anything is examined or cancelled.

        It is rejected even if Python strips docstrings, as with `python -OO`.
        """
        for args, doc in [
            (["--dryrun"], cancel_stale_ci.__doc__),
            (["extra"], cancel_stale_ci.__doc__),
            (["--dryrun"], None),
        ]:
            with (
                self.subTest(args=args, doc=doc is not None),
                mock.patch.object(cancel_stale_ci, "__doc__", doc),
                mock.patch.object(sys, "argv", ["cancel-stale-ci", *args]),
                mock.patch.object(
                    cancel_stale_ci.pr_status, "load_config", side_effect=AssertionError
                ),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as cm,
            ):
                cancel_stale_ci.main()
            self.assertEqual(cm.exception.code, 2)

    def test_azure_projects(self) -> None:
        """Each Azure Pipelines project comes from a build URL, in either form."""
        urls = [
            "https://github.com/org/repo/actions/runs/1",
            "https://dev.azure.com/org/p/_build/results?buildId=7",
            "https://dev.azure.com/org/p/_build/results?buildId=9",
            "https://org2.visualstudio.com/q/_build/results?buildId=8",
        ]
        self.assertEqual(cancel_stale_ci.azure_projects(urls), {("org", "p"), ("org2", "q")})

    def test_check_urls(self) -> None:
        """One GraphQL request finds the URLs, and a commit with over 100 checks uses REST."""
        azure = "https://dev.azure.com/org/p/_build/results?buildId=7"
        circleci = "https://app.circleci.com/pipelines/gh/org/repo/1/workflows/w"

        def contexts(*nodes: dict[str, Any], more: bool = False) -> dict[str, Any]:
            return {
                "statusCheckRollup": {
                    "contexts": {"pageInfo": {"hasNextPage": more}, "nodes": list(nodes)}
                }
            }

        response = {
            "data": {
                "repository": {
                    # A check run and a commit status, and a commit status without a URL.
                    "c0": contexts(
                        {"detailsUrl": azure}, {"targetUrl": circleci}, {"targetUrl": None}
                    ),
                    "c1": contexts({"detailsUrl": azure}, more=True),
                    # A commit that GitHub does not have.
                    "c2": None,
                    # A commit without check runs or commit statuses.
                    "c3": {"statusCheckRollup": None},
                }
            }
        }
        queries = []

        def run(cmd: list[str]) -> str:
            queries.append(cmd)
            return json.dumps(response)

        rest = [Check("completed", "ci", azure), Check("completed", "ci", circleci)]
        with (
            mock.patch.object(request_util, "run", run),
            mock.patch.object(
                cancel_stale_ci, "checks", lambda _gh, sha: rest if sha == "pr1" else []
            ),
        ):
            result = cancel_stale_ci.check_urls("org/repo", ["HEAD", "pr1", "pr2", "pr3"])
        self.assertEqual(len(queries), 1)
        self.assertIn('c0: object(expression: "HEAD")', queries[0][-1])
        self.assertEqual(
            result,
            {"HEAD": [azure, circleci], "pr1": [azure, circleci], "pr2": [], "pr3": []},
        )

    def test_redundant_azure_builds(self) -> None:
        """A build that waits for a check of a stage makes no older build redundant.

        Nor does a build of the same commit.
        """

        def build(n: int) -> dict[str, Any]:
            return {
                "id": n,
                "status": "inProgress",
                "reason": "individualCI",
                "sourceBranch": "refs/heads/main",
                # Builds 0 and 2 test the same commit.
                "sourceVersion": f"commit{n % 2}" if n != 3 else "commit3",
                "definition": {"id": 1, "name": "ci"},
                "_links": {
                    "web": {"href": f"https://dev.azure.com/org/p/_build/results?buildId={n}"}
                },
            }

        def azure_get(url: str) -> Any:
            if "/timeline" not in url:
                return {"value": [build(n) for n in (0, 1, 2, 3)]}
            # Build 3 waits for an approval.
            state = "inProgress" if "/builds/3/" in url else "completed"
            return {"records": [{"type": "Checkpoint.Approval", "state": state}]}

        with mock.patch.object(ci_build, "azure_get", azure_get):
            builds = cancel_stale_ci.unfinished_azure_builds("org/repo", "org", "p")
            result = cancel_stale_ci.redundant_azure_builds("repo", "org", "p", builds)
        self.assertEqual(
            [(build.key, reason) for _, build, reason in result],
            [(("azure", "org", "1"), ", made redundant by build 2")],
        )

    def test_circleci_pagination(self) -> None:
        """Every page of recent pipelines and of their workflows is read, and no older page."""
        now = dt.datetime.now(dt.UTC)
        recent, old = str(now), str(now - 2 * cancel_stale_ci.CIRCLECI_WINDOW)

        def pipeline(n: int, created: str, trigger: str = "webhook") -> dict[str, Any]:
            return {
                "id": f"p{n}",
                "number": n,
                "created_at": created,
                "vcs": {"branch": "main", "revision": f"commit{n}"},
                "trigger": {"type": trigger},
            }

        def workflow(n: int) -> dict[str, Any]:
            return {"id": f"w{n}", "name": "build", "status": "running", "created_at": recent}

        # Each page token contains characters that must be escaped in a URL.
        pages = {
            f"{CIRCLECI}/project/gh/org/repo/pipeline": {
                # A scheduled pipeline is never redundant, so its workflows are not read.
                "items": [pipeline(4, recent, "scheduled_pipeline"), pipeline(3, recent)],
                "next_page_token": "a+b/c=",
            },
            f"{CIRCLECI}/project/gh/org/repo/pipeline?page-token=a%2Bb%2Fc%3D": {
                "items": [pipeline(2, recent), pipeline(1, recent), pipeline(0, old)],
                "next_page_token": "older",
            },
            f"{CIRCLECI}/pipeline/p2/workflow": {"items": [workflow(2)], "next_page_token": None},
            f"{CIRCLECI}/pipeline/p1/workflow": {"items": [], "next_page_token": "x+y"},
            f"{CIRCLECI}/pipeline/p1/workflow?page-token=x%2By": {
                "items": [workflow(1)],
                "next_page_token": None,
            },
        }
        # Pipeline 3 was deleted after it was listed.
        deleted = f"{CIRCLECI}/pipeline/p3/workflow"
        requested = []

        def http(_method: str, url: str, *_: Any, **_kwargs: Any) -> bytes:
            requested.append(url)
            if url not in pages:
                raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO())
            return json.dumps(pages[url]).encode()

        with (
            mock.patch.object(request_util, "http", http),
            mock.patch.object(ci_build, "circleci_token", return_value="token"),
        ):
            projects = cancel_stale_ci.circleci_projects(
                "org/repo", ["https://app.circleci.com/workflow/x"]
            )
            pipelines = [
                p for project in projects for p in cancel_stale_ci.recent_pipelines(project)
            ]
            result = cancel_stale_ci.redundant_circleci_workflows("repo", pipelines)
        self.assertEqual(sorted(requested), sorted([*pages, deleted]))
        self.assertEqual(
            [(build.key, reason) for _, build, reason in result],
            [(("circleci", "w1"), ", made redundant by workflow w2")],
        )

    def test_redundant_runs(self) -> None:
        """Only a run that a push or a pull request started can be redundant.

        A run that waits for a concurrency group, or that tests the same commit, makes no
        older run redundant.
        """

        def run(n: int, event: str, status: str = "queued", sha: str = "") -> dict[str, Any]:
            return {
                "id": n,
                "name": "build",
                "status": status,
                "html_url": f"https://github.com/org/repo/actions/runs/{n}",
                "workflow_id": 7,
                "event": event,
                "head_sha": sha or f"sha{n}",
                "created_at": f"2026-10-31T00:00:0{n}Z",
                "head_branch": "main",
                "head_repository": {"owner": {"login": "org"}},
            }

        runs = {
            ("org", "main"): [
                run(0, "push"),
                run(1, "push"),
                run(2, "schedule"),
                run(3, "schedule"),
                run(4, "push", "pending"),
                # Labeling the PR started run 6, which tests the same commit as run 5.
                run(5, "pull_request", sha="pr"),
                run(6, "pull_request", sha="pr"),
            ]
        }
        result = cancel_stale_ci.redundant_runs("repo", "org/repo", runs)
        self.assertEqual(
            [(build.key, subject, reason) for subject, build, reason in result],
            [(("github", 0), "repo main", ", made redundant by run 1")],
        )

    def test_redundant_runs_in_same_second(self) -> None:
        """Of two runs created in the same second, the one with the greater id is more recent."""
        runs = {
            ("org", "main"): [
                {
                    "id": n,
                    "name": "build",
                    "status": "queued",
                    "html_url": f"https://github.com/org/repo/actions/runs/{n}",
                    "workflow_id": 7,
                    "event": "push",
                    "head_sha": f"sha{n}",
                    "created_at": "2026-10-31T00:00:00Z",
                }
                for n in (8, 9)
            ]
        }
        result = cancel_stale_ci.redundant_runs("repo", "org/repo", runs)
        self.assertEqual(
            [(build.key, reason) for _, build, reason in result],
            [(("github", 8), ", made redundant by run 9")],
        )

    def test_azure_response_not_object(self) -> None:
        """A response that is JSON but not an object is reported, and does not crash."""

        def empty_body(_url: str) -> Any:
            return None

        def timeline_list(url: str) -> Any:
            if "/timeline" in url:
                return [{"type": "Checkpoint.Approval", "state": "inProgress"}]
            build = {
                "id": 1,
                "status": "inProgress",
                "reason": "individualCI",
                "sourceBranch": "refs/heads/main",
                "sourceVersion": "commit1",
                "definition": {"id": 1, "name": "ci"},
                "_links": {"web": {"href": "https://dev.azure.com/org/p/_build"}},
            }
            return {"value": [build, {**build, "id": 2, "sourceVersion": "commit2"}]}

        for azure_get in (empty_body, timeline_list):
            with self.subTest(azure_get.__name__):
                stderr = io.StringIO()
                with (
                    mock.patch.object(cancel_stale_ci, "check_urls", return_value={"HEAD": []}),
                    mock.patch.object(
                        cancel_stale_ci, "azure_projects", return_value={("org", "p")}
                    ),
                    mock.patch.object(ci_build, "azure_get", azure_get),
                    mock.patch.object(
                        cancel_stale_ci, "redundant_circleci_workflows", return_value=[]
                    ),
                    contextlib.redirect_stderr(stderr),
                ):
                    result = cancel_stale_ci.stale_builds("repo", "org/repo", {}, {})
                self.assertEqual(result, [])
                self.assertIn("instead of a JSON object", stderr.getvalue())

    def test_unreadable_azure_project(self) -> None:
        """A response that is not JSON is reported, and the other CI services are examined."""
        stderr = io.StringIO()
        with (
            mock.patch.object(cancel_stale_ci, "check_urls", return_value={"HEAD": []}),
            mock.patch.object(cancel_stale_ci, "azure_projects", return_value={("org", "p")}),
            mock.patch.object(
                ci_build, "azure_get", side_effect=json.JSONDecodeError("not JSON", "<html>", 0)
            ),
            mock.patch.object(
                cancel_stale_ci, "redundant_circleci_workflows", return_value=["workflow"]
            ),
            contextlib.redirect_stderr(stderr),
        ):
            result = cancel_stale_ci.stale_builds("repo", "org/repo", {}, {})
        self.assertEqual(result, ["workflow"])
        self.assertIn("repo: failed to find stale Azure Pipelines builds", stderr.getvalue())

    def test_pr_name(self) -> None:
        """A bare "#N" is preceded by the repository's label, and another reference is not."""
        self.assertEqual(cancel_stale_ci.pr_name("daikon", "#555"), "daikon #555")
        self.assertEqual(cancel_stale_ci.pr_name("daikon", "daikon#555"), "daikon#555")
        # A reference with a prefix names its repository, even if the prefix is not the label.
        self.assertEqual(cancel_stale_ci.pr_name("Daikon", "daikon#555"), "daikon#555")

    def test_branch_subject(self) -> None:
        """A branch that holds a PR is named as pr_name names the PR."""
        for branch in ("refs/pull/123/merge", "pull/123"):
            self.assertEqual(cancel_stale_ci.branch_subject("daikon", branch), "daikon #123")
        for branch in ("main", "refs/heads/main"):
            self.assertEqual(cancel_stale_ci.branch_subject("daikon", branch), "daikon main")

    def test_state_of_empty_response(self) -> None:
        """An empty response for a build's state raises an error in REQUEST_ERRORS."""
        with (
            mock.patch.object(request_util, "http", return_value=b""),
            mock.patch.object(ci_build, "circleci_token", return_value="token"),
            mock.patch.object(ci_build, "azure_headers", return_value={}),
            self.assertRaises(request_util.REQUEST_ERRORS),
        ):
            cancel_stale_ci.circleci_workflow_state("w9")
        with (
            mock.patch.object(request_util, "http", return_value=b""),
            mock.patch.object(ci_build, "azure_headers", return_value={}),
            self.assertRaises(request_util.REQUEST_ERRORS),
        ):
            cancel_stale_ci.azure_build_state("org", "p", 1)

    def test_unfinished_runs(self) -> None:
        """Unfinished runs are grouped by head branch and by head repository owner.

        The owner is in lower case, and it is None if the head repository is gone.
        """
        runs = [
            {"id": 1, "head_branch": "main", "head_repository": {"owner": {"login": "Org"}}},
            {"id": 2, "head_branch": "main", "head_repository": {"owner": {"login": "org"}}},
            {"id": 3, "head_branch": "main", "head_repository": None},
        ]
        with mock.patch.object(request_util, "gh_api", return_value=[{"workflow_runs": runs}]):
            result = cancel_stale_ci.unfinished_runs("org/repo")
        self.assertEqual(
            {key: [r["id"] for r in branch_runs] for key, branch_runs in result.items()},
            {("org", "main"): [1, 2], (None, "main"): [3]},
        )

    def test_cancel(self) -> None:
        """A failure to cancel a build is reported unless the build has finished."""

        def cancelling() -> None:
            raise urllib.error.URLError("refused")

        def state_fails() -> BuildState:
            raise urllib.error.URLError("unreachable")

        for state_function, reported in [
            (lambda: BuildState("main", True), False),
            (lambda: BuildState("main", False), True),
            (state_fails, True),
        ]:
            build = cancel_stale_ci.Build(
                ("github", 1), "queued", "run 1 (ci)", "https://x/1", cancelling, state_function
            )
            with (
                self.subTest(state_function=state_function),
                mock.patch.object(cancel_stale_ci, "failed", new=False),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                build.cancel("repo#5")
                self.assertEqual(cancel_stale_ci.failed, reported)
            self.assertEqual("repo#5: failed to cancel https://x/1" in stderr.getvalue(), reported)

    def test_ref_facts(self) -> None:
        """One GraphQL request reports on several branch names and PRs.

        A lightweight tag and an annotated tag each name a commit, and a missing branch,
        tag, or PR is None or absent.
        """

        def pr(n: int, owner: str | None, state: str) -> dict[str, Any]:
            return {
                "number": n,
                "state": state,
                "headRefOid": f"sha{n}",
                "closedAt": None if state == "OPEN" else "2026-10-31T00:00:00Z",
                "headRepositoryOwner": {"login": owner} if owner else None,
            }

        closed = dt.datetime(2026, 10, 31, tzinfo=dt.UTC)

        response = {
            "data": {
                "repository": {
                    # The branch name "feature".
                    "h0": {"target": {"oid": "head0"}},
                    "t0": None,
                    "p0": {
                        "nodes": [
                            pr(2, "Org", "OPEN"),
                            pr(1, None, "MERGED"),
                        ]
                    },
                    # The branch name "v1", a deleted branch with an annotated tag.
                    "h1": None,
                    "t1": {"target": {"oid": "tagobject", "target": {"oid": "tagged"}}},
                    "p1": {"nodes": []},
                    # PR 7.
                    "n2": pr(7, "fork", "CLOSED"),
                    # PR 8, which GitHub does not report.
                    "n3": None,
                }
            }
        }
        queries = []

        def run(cmd: list[str]) -> str:
            queries.append(cmd[-1])
            return json.dumps(response)

        with mock.patch.object(request_util, "run", run):
            facts = cancel_stale_ci.ref_facts("org/repo", ["v1", "feature", "v1"], [8, 7])
        self.assertEqual(len(queries), 1)
        self.assertIn('h0: ref(qualifiedName: "refs/heads/feature")', queries[0])
        self.assertIn('t1: ref(qualifiedName: "refs/tags/v1")', queries[0])
        self.assertIn("n3: pullRequest(number: 8)", queries[0])
        self.assertEqual(
            facts,
            cancel_stale_ci.RefFacts(
                {
                    "feature": cancel_stale_ci.BranchFacts(
                        "head0",
                        None,
                        [
                            cancel_stale_ci.PrFacts(2, "org", "OPEN", "sha2"),
                            cancel_stale_ci.PrFacts(1, "", "MERGED", "sha1", closed),
                        ],
                    ),
                    "v1": cancel_stale_ci.BranchFacts(None, "tagged", []),
                },
                {7: cancel_stale_ci.PrFacts(7, "fork", "CLOSED", "sha7", closed)},
            ),
        )

    def test_ref_facts_missing_pr(self) -> None:
        """A PR number that names no PR does not hide the other facts, but other errors do."""
        missing = {
            "type": "NOT_FOUND",
            "path": ["repository", "n1"],
            "message": "Could not resolve to a PullRequest with the number of 9.",
        }
        other = {"type": "FORBIDDEN", "path": ["repository", "n1"], "message": "no"}
        for errors, succeeds in [([missing], True), ([missing, other], False), ([], False)]:
            response = {
                "data": {"repository": {"h0": None, "t0": None, "p0": {"nodes": []}, "n1": None}},
                "errors": errors,
            }

            def run(cmd: list[str], response: dict[str, Any] = response) -> str:
                raise subprocess.CalledProcessError(1, cmd, json.dumps(response), "gh: error")

            with self.subTest(errors=errors), mock.patch.object(request_util, "run", run):
                if succeeds:
                    facts = cancel_stale_ci.ref_facts("org/repo", ["feature"], [9])
                    self.assertEqual(
                        facts,
                        cancel_stale_ci.RefFacts(
                            {"feature": cancel_stale_ci.BranchFacts(None, None, [])}, {}
                        ),
                    )
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        cancel_stale_ci.ref_facts("org/repo", ["feature"], [9])

    def test_ref_facts_chunks(self) -> None:
        """Many branch names take more than one request, and none takes no request."""
        queries = []

        def run(cmd: list[str]) -> str:
            queries.append(cmd[-1])
            n = cmd[-1].count("pullRequests(")
            fields = {}
            for i in range(n):
                fields |= {f"h{i}": None, f"t{i}": None, f"p{i}": {"nodes": []}}
            return json.dumps({"data": {"repository": fields}})

        branches = [f"b{i}" for i in range(cancel_stale_ci.REF_FACTS_CHUNK + 1)]
        with mock.patch.object(request_util, "run", run):
            facts = cancel_stale_ci.ref_facts("org/repo", branches, [])
            self.assertEqual(cancel_stale_ci.ref_facts("org/repo", [], []).branches, {})
        self.assertEqual(len(queries), 2)
        self.assertEqual(sorted(facts.branches), sorted(branches))

    def test_outdated_reason(self) -> None:
        """A build is stale if its branch or PR has moved on or is gone, and not otherwise."""
        closed = dt.datetime(2026, 10, 31, tzinfo=dt.UTC)
        facts = cancel_stale_ci.RefFacts(
            {
                "feature": cancel_stale_ci.BranchFacts("head", None, []),
                "gone": cancel_stale_ci.BranchFacts(None, None, []),
                "v1": cancel_stale_ci.BranchFacts(None, "tagged", []),
                # A branch whose name is also the name of a tag.
                "both": cancel_stale_ci.BranchFacts("head", "tagged", []),
                "main": cancel_stale_ci.BranchFacts(
                    "head", None, [PrFacts(9, "org", "MERGED", "head")]
                ),
                "landed": cancel_stale_ci.BranchFacts(
                    "head",
                    None,
                    [
                        PrFacts(3, "fork", "CLOSED", "head"),
                        PrFacts(2, "org", "MERGED", "head"),
                    ],
                ),
                "reopened": cancel_stale_ci.BranchFacts(
                    "head",
                    None,
                    [
                        PrFacts(5, "org", "OPEN", "head"),
                        PrFacts(4, "org", "CLOSED", "head"),
                    ],
                ),
                "fix": cancel_stale_ci.BranchFacts(
                    None,
                    None,
                    [
                        PrFacts(6, "fork", "OPEN", "new"),
                        PrFacts(7, "other", "CLOSED", "old", closed),
                    ],
                ),
                "deleted": cancel_stale_ci.BranchFacts(
                    None, None, [PrFacts(14, "org", "MERGED", "old", closed)]
                ),
                "cleanup": cancel_stale_ci.BranchFacts(
                    None,
                    None,
                    [PrFacts(13, "fork", "MERGED", "old"), PrFacts(8, "fork", "CLOSED", "old")],
                ),
                "abandoned": cancel_stale_ci.BranchFacts(
                    "head", None, [PrFacts(12, "org", "CLOSED", "older")]
                ),
            },
            {
                10: PrFacts(10, "fork", "OPEN", "new"),
                11: PrFacts(11, "fork", "CLOSED", "old"),
            },
        )

        def reason(
            branch: str | None,
            pr: Any,
            sha: str | None,
            tested: set[tuple[str | None, str]] | None = None,
            **fields: Any,
        ) -> str | None:
            candidate = cancel_stale_ci.Candidate("repo x", branch, pr, sha, list, **fields)
            return cancel_stale_ci.outdated_reason(
                candidate, facts, "org", lambda: {"main"}, tested or set()
            )

        for branch, pr, sha, expected in [
            ("feature", None, "head", None),
            ("feature", None, "old", ", whose commit is not the head of feature"),
            # The commit of a push build is unknown.
            ("feature", None, None, None),
            ("gone", None, "old", ", whose branch was deleted"),
            ("gone", None, None, ", whose branch was deleted"),
            # A build of a tag.
            ("v1", None, "tagged", None),
            ("v1", None, "other", None),
            ("both", None, "tagged", None),
            # A shared branch's builds are not for a PR, even one with the same head.
            ("main", None, "head", None),
            # A PR from a fork does not make a push build stale.
            ("landed", None, "head", ", whose PR #2 was landed"),
            ("reopened", None, "head", None),
            (None, PrHead("fork", "fix"), "new", None),
            (None, PrHead("fork", "fix"), "old", ", whose commit is not the head of #6"),
            (None, PrHead("other", "fix"), "old", ", whose PR #7 was closed"),
            # The most recent of the closed PRs from a branch is named.
            (None, PrHead("fork", "cleanup"), "old", ", whose PR #13 was landed"),
            # A push build of a commit that no PR had as its head is not for a closed PR.
            ("abandoned", None, "head", None),
            (None, 10, "new", None),
            (None, 10, None, None),
            (None, 10, "old", ", whose commit is not the head of #10"),
            (None, 11, None, ", whose PR #11 was closed"),
            (None, 12, "old", None),
        ]:
            with self.subTest(branch=branch, pr=pr, sha=sha):
                self.assertEqual(reason(branch, pr, sha), expected)

        # A build of an older commit is not stale if a build of the head commit is unfinished,
        # as one that waits for an approval is.  Only redundancy makes it stale.
        self.assertIsNone(reason("feature", None, "old", {("feature", "head")}))
        self.assertEqual(
            reason("feature", None, "old", {("other", "head"), (None, "head")}),
            ", whose commit is not the head of feature",
        )
        self.assertIsNone(reason(None, 10, "old", {(None, "new")}))
        self.assertIsNone(reason(None, PrHead("fork", "fix"), "old", {(None, "new")}))
        self.assertEqual(
            reason(None, 10, "old", {("branch", "new")}), ", whose commit is not the head of #10"
        )

        # A GitHub Actions push run might be of a tag, so a missing name does not show that a
        # branch was deleted.
        self.assertIsNone(reason("gone", None, "old", might_be_tag=True))
        self.assertIsNone(reason("v1", None, "other", might_be_tag=True))
        self.assertEqual(
            reason("deleted", None, "old", might_be_tag=True), ", whose PR #14 was landed"
        )
        self.assertEqual(reason("deleted", None, "old"), ", whose branch was deleted")

        # An event of the closed PR, such as its closing, started a run created after the PR
        # closed.
        for created, expected in [
            (closed - dt.timedelta(hours=1), ", whose PR #7 was closed"),
            (closed, None),
            (closed + dt.timedelta(hours=1), None),
        ]:
            with self.subTest(created=created):
                self.assertEqual(
                    reason(None, PrHead("other", "fix"), "old", pr_run_created=created), expected
                )

        # If GitHub does not report the shared branches, a push build is not for a PR.
        candidate = cancel_stale_ci.Candidate("repo x", "landed", None, "head", list)
        self.assertIsNone(
            cancel_stale_ci.outdated_reason(candidate, facts, "org", lambda: None, set())
        )

    def test_outdated_builds(self) -> None:
        """A build of an open PR's head commit is not looked up, and failures are reported."""
        prs = {5: {"owner": "Org", "headRefName": "feature", "headRefOid": "head"}}

        def build(n: int) -> cancel_stale_ci.Build:
            return cancel_stale_ci.Build(("github", n), "queued", f"run {n}", "u", list, list)

        def unreachable() -> list[cancel_stale_ci.Build]:
            raise urllib.error.URLError("unreachable")

        current = [
            cancel_stale_ci.Candidate("repo feature", "feature", None, "head", list),
            cancel_stale_ci.Candidate(
                "repo feature",
                None,
                cancel_stale_ci.PrHead("org", "feature"),
                "head",
                list,
            ),
            cancel_stale_ci.Candidate("repo #5", None, 5, "head", list),
        ]
        with mock.patch.object(cancel_stale_ci, "ref_facts", side_effect=AssertionError):
            self.assertEqual(cancel_stale_ci.outdated_builds("repo", "org/repo", prs, current), [])

        gone = cancel_stale_ci.Candidate(
            "repo gone", "gone", None, "old", functools.partial(list, [build(1)])
        )
        failing = cancel_stale_ci.Candidate("repo gone2", "gone", None, "old", unreachable)
        # A build of an older commit of PR 5, which the unfinished build of its head commit
        # does not make stale.
        older = cancel_stale_ci.Candidate(
            "repo #5", None, 5, "old", functools.partial(list, [build(2)])
        )
        facts = cancel_stale_ci.RefFacts(
            {"gone": cancel_stale_ci.BranchFacts(None, None, [])},
            {5: PrFacts(5, "org", "OPEN", "head")},
        )
        with (
            mock.patch.object(cancel_stale_ci, "ref_facts", return_value=facts),
            mock.patch.object(cancel_stale_ci, "failed", new=False),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            result = cancel_stale_ci.outdated_builds(
                "repo", "org/repo", prs, [*current, gone, failing, older]
            )
            self.assertTrue(cancel_stale_ci.failed)
        self.assertEqual(
            result,
            [cancel_stale_ci.StaleBuild("repo gone", build(1), ", whose branch was deleted")],
        )
        self.assertIn("repo gone2: failed to find unfinished builds", stderr.getvalue())

        with (
            mock.patch.object(
                cancel_stale_ci, "ref_facts", side_effect=urllib.error.URLError("unreachable")
            ),
            mock.patch.object(cancel_stale_ci, "failed", new=False),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(cancel_stale_ci.outdated_builds("repo", "org/repo", prs, [gone]), [])
            self.assertTrue(cancel_stale_ci.failed)
        self.assertIn("repo: failed to find the branches and PRs of builds", stderr.getvalue())

    def test_run_candidates(self) -> None:
        """A run that a push or a pull request started is a candidate, unless its fork is gone.

        A push run tests a branch, and a pull request run tests the PR from its branch.
        """

        def run(n: int, event: str) -> dict[str, Any]:
            return {
                "id": n,
                "name": "build",
                "status": "queued",
                "html_url": f"https://github.com/org/repo/actions/runs/{n}",
                "event": event,
                "head_sha": f"sha{n}",
                "created_at": "2026-10-31T00:00:00Z",
                "head_branch": "feature",
            }

        runs = {
            ("org", "feature"): [run(1, "push"), run(2, "pull_request"), run(3, "schedule")],
            ("fork", "feature"): [run(4, "pull_request")],
            (None, "feature"): [run(5, "pull_request")],
        }
        result = cancel_stale_ci.run_candidates("repo", "Org/repo", runs)
        created = dt.datetime(2026, 10, 31, tzinfo=dt.UTC)
        self.assertEqual(
            [(c.subject, c.branch, c.pr, c.sha, c.might_be_tag, c.pr_run_created) for c in result],
            [
                ("repo feature", "feature", None, "sha1", True, None),
                ("repo feature", None, ("org", "feature"), "sha2", False, created),
                ("repo fork:feature", None, ("fork", "feature"), "sha4", False, created),
            ],
        )
        self.assertEqual([b.key for b in result[2].builds()], [("github", 4)])

    def test_azure_candidate(self) -> None:
        """A PR build tests the PR's head commit, and a tag build is not a candidate."""

        def build(source: str, **fields: Any) -> dict[str, Any]:
            return {
                "id": 1,
                "status": "notStarted",
                "sourceBranch": source,
                "sourceVersion": "merge",
                "queueTime": "2026-10-31T00:00:00.1234567Z",
                "definition": {"name": "ci"},
                "_links": {"web": {"href": "https://dev.azure.com/org/p/_build/results?buildId=1"}},
                **fields,
            }

        pr = cancel_stale_ci.azure_candidate(
            "repo", "org", "p", build("refs/pull/5/merge", triggerInfo={"pr.sourceSha": "head"})
        )
        assert pr is not None
        self.assertEqual((pr.subject, pr.branch, pr.pr, pr.sha), ("repo #5", None, 5, "head"))
        self.assertEqual(
            [(b.key, b.status) for b in pr.builds()], [(("azure", "org", "1"), "queued")]
        )
        no_sha = cancel_stale_ci.azure_candidate("repo", "org", "p", build("refs/pull/5/merge"))
        assert no_sha is not None
        self.assertIsNone(no_sha.sha)
        push = cancel_stale_ci.azure_candidate("repo", "org", "p", build("refs/heads/main"))
        assert push is not None
        self.assertEqual(
            (push.subject, push.branch, push.pr, push.sha), ("repo main", "main", None, "merge")
        )
        self.assertIsNone(
            cancel_stale_ci.azure_candidate("repo", "org", "p", build("refs/tags/v1"))
        )

    def test_circleci_candidates(self) -> None:
        """A recent pipeline of a branch or of a PR is a candidate, and one of a tag is not.

        A candidate's workflows are read only when they are needed.
        """
        now = str(dt.datetime.now(dt.UTC))
        pipelines = {
            "items": [
                {
                    "id": f"p{n}",
                    "number": n,
                    "created_at": now,
                    "vcs": {"revision": f"sha{n}", **vcs},
                    "trigger": {"type": "webhook"},
                }
                for n, vcs in enumerate(
                    [
                        {"branch": "main"},
                        {"branch": "pull/5"},
                        {"tag": "v1"},
                        {"tag": "v2", "branch": "main"},
                    ]
                )
            ]
        }
        requested = []

        def http(_method: str, url: str, *_: Any, **_kwargs: Any) -> bytes:
            requested.append(url)
            if url == f"{CIRCLECI}/project/gh/org/repo/pipeline":
                return json.dumps(pipelines).encode()
            workflow = {"id": "w1", "name": "build", "status": "running", "created_at": now}
            return json.dumps({"items": [workflow]}).encode()

        with (
            mock.patch.object(request_util, "http", http),
            mock.patch.object(ci_build, "circleci_token", return_value="token"),
        ):
            pipelines = cancel_stale_ci.recent_pipelines("gh/org/repo")
            result = cancel_stale_ci.circleci_candidates("repo", pipelines)
            self.assertEqual(requested, [f"{CIRCLECI}/project/gh/org/repo/pipeline"])
            self.assertEqual(
                [(c.subject, c.branch, c.pr, c.sha) for c in result],
                [("repo main", "main", None, "sha0"), ("repo #5", None, 5, "sha1")],
            )
            self.assertEqual([b.key for b in result[1].builds()], [("circleci", "w1")])
        self.assertEqual(requested[1:], [f"{CIRCLECI}/pipeline/p1/workflow"])

    def test_cancellations(self) -> None:
        """A build is reported and cancelled once, and a dry run cancels nothing."""
        cancelled = []

        def build(n: int) -> cancel_stale_ci.Build:
            return cancel_stale_ci.Build(
                ("github", n), "queued", f"run {n} (ci)", "u", lambda: cancelled.append(n), list
            )

        for dry_run, action, expected in [
            (True, "would cancel", []),
            (False, "cancelling", [1, 2]),
        ]:
            cancelled.clear()
            with self.subTest(dry_run=dry_run), contextlib.redirect_stdout(io.StringIO()) as out:
                cancellations = cancel_stale_ci.Cancellations(dry_run)
                cancellations.add_stale(
                    [
                        cancel_stale_ci.StaleBuild(
                            "repo main", build(1), ", made redundant by run 3"
                        ),
                        cancel_stale_ci.StaleBuild(
                            "repo main", build(1), ", whose branch was deleted"
                        ),
                    ]
                )
                cancellations.add("repo #5", build(2))
                cancellations.cancel()
                self.assertEqual(sorted(cancelled), expected)
            self.assertEqual(
                out.getvalue(),
                f"repo main: {action} queued run 1 (ci), made redundant by run 3\n"
                f"repo #5: {action} queued run 2 (ci)\n",
            )

    def test_circleci_busy_commits(self) -> None:
        """A commit is busy if a CircleCI check of it is unfinished, or if it might be.

        A commit might be busy if GitHub does not have it, or if it has more than 100 check
        runs and commit statuses.  Many commits take more than one request.
        """
        circleci = "https://app.circleci.com/pipelines/gh/org/repo/1/workflows/w"
        github = "https://github.com/org/repo/actions/runs/1"

        def contexts(*nodes: dict[str, Any], more: bool = False) -> dict[str, Any]:
            return {
                "statusCheckRollup": {
                    "contexts": {"pageInfo": {"hasNextPage": more}, "nodes": list(nodes)}
                }
            }

        commits = {
            "queued": contexts({"status": "QUEUED", "detailsUrl": circleci}),
            "pending": contexts(
                {"state": "SUCCESS", "targetUrl": circleci},
                {"state": "PENDING", "targetUrl": circleci},
            ),
            "done": contexts(
                {"status": "COMPLETED", "detailsUrl": circleci},
                {"state": "FAILURE", "targetUrl": circleci},
                # An unfinished check of another CI service.
                {"status": "IN_PROGRESS", "detailsUrl": github},
                {"state": "PENDING", "targetUrl": None},
            ),
            "many": contexts({"status": "COMPLETED", "detailsUrl": circleci}, more=True),
            "unchecked": {"statusCheckRollup": None},
            "missing": None,
        }
        queries = []

        def run(cmd: list[str]) -> str:
            query = cmd[-1]
            queries.append(query)
            shas = re.findall(r'object\(expression: "(\w+)"\)', query)
            repository = {f"c{i}": commits.get(sha, commits["done"]) for i, sha in enumerate(shas)}
            return json.dumps({"data": {"repository": repository}})

        filler = [f"x{i}" for i in range(cancel_stale_ci.COMMITS_PER_REQUEST)]
        with mock.patch.object(request_util, "run", run):
            result = cancel_stale_ci.circleci_busy_commits("org/repo", [*commits, *filler])
            self.assertEqual(cancel_stale_ci.circleci_busy_commits("org/repo", []), set())
        self.assertEqual(result, {"queued", "pending", "many", "missing"})
        self.assertEqual(len(queries), 2)

    def test_active_circleci_pipelines(self) -> None:
        """Only the pipelines of busy commits are active, unless GitHub does not say which.

        A pipeline of another repository is never active.
        """
        other = {"revision": "busy", "target_repository_url": "https://github.com/org/other"}
        pipelines = [
            cancel_stale_ci.CircleciPipeline("gh/org/repo", "main", {"vcs": vcs})
            for vcs in [
                {"revision": "busy", "target_repository_url": "https://github.com/Org/repo"},
                {"revision": "done"},
                {},
                other,
            ]
        ]
        with (
            mock.patch.object(cancel_stale_ci, "recent_pipelines", return_value=pipelines),
            mock.patch.object(cancel_stale_ci, "circleci_busy_commits", return_value={"busy"}),
        ):
            result = cancel_stale_ci.active_circleci_pipelines("repo", "org/repo", ["gh/org/repo"])
        self.assertEqual(result, [pipelines[0], pipelines[2]])
        with (
            mock.patch.object(cancel_stale_ci, "recent_pipelines", return_value=pipelines),
            mock.patch.object(
                cancel_stale_ci,
                "circleci_busy_commits",
                side_effect=urllib.error.URLError("unreachable"),
            ),
            mock.patch.object(cancel_stale_ci, "failed", new=False),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            result = cancel_stale_ci.active_circleci_pipelines("repo", "org/repo", ["gh/org/repo"])
            self.assertFalse(cancel_stale_ci.failed)
        self.assertEqual(result, pipelines[:3])
        self.assertIn("repo: failed to find the states of CircleCI checks", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
