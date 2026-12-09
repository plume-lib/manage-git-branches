"""Tests for the cancel-blocked-ci script.

The tests contact no server:  fakes replace the HTTP requests that the script makes and
the pr-status function that it calls to read GitHub.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

TOPLEVEL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOPLEVEL))

import cancel_blocked_ci  # ruff: ignore[module-import-not-at-top-of-file]
import cancel_stale_ci  # ruff: ignore[module-import-not-at-top-of-file]
import ci_build  # ruff: ignore[module-import-not-at-top-of-file]
import request_util  # ruff: ignore[module-import-not-at-top-of-file]

CIRCLECI = "https://circleci.com/api/v2"

Check = cancel_stale_ci.Check
BuildState = cancel_stale_ci.BuildState


class CancelBlockedCiTest(unittest.TestCase):
    """Tests for cancel-blocked-ci."""

    def setUp(self) -> None:
        """Forget the CircleCI responses of other tests."""
        cancel_stale_ci.recent_pipelines.cache_clear()
        cancel_stale_ci.unfinished_workflows.cache_clear()

    def test_options(self) -> None:
        """An unknown option is rejected before anything is examined or cancelled.

        It is rejected even if Python strips docstrings, as with `python -OO`.
        """
        for args, doc in [
            (["--dryrun"], cancel_blocked_ci.__doc__),
            (["extra"], cancel_blocked_ci.__doc__),
            (["--dryrun"], None),
        ]:
            with (
                self.subTest(args=args, doc=doc is not None),
                mock.patch.object(cancel_blocked_ci, "__doc__", doc),
                mock.patch.object(sys, "argv", ["cancel-blocked-ci", *args]),
                mock.patch.object(cancel_blocked_ci, "blocked_prs", side_effect=AssertionError),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as cm,
            ):
                cancel_blocked_ci.main()
            self.assertEqual(cm.exception.code, 2)

    def test_blocked_prs(self) -> None:
        """Open PRs make shared branches:  every base branch, and unblocked PRs' head branches.

        The head branch of a blocked PR, or of a PR from a fork, is not made shared.
        """
        prs = {
            n: {"owner": owner, "headRefName": head, "baseRefName": base, "headRefOid": f"sha{n}"}
            for n, owner, head, base in [
                (1, "org", "feature", "main"),
                (2, "org", "feature", "develop"),
                (3, "org", "blocked-only", "main"),
                (4, "fork", "fix", "main"),
            ]
        }
        model = mock.Mock()
        model.repo.name = "repo"
        model.repo.label = "repo"
        model.repo.gh = "Org/repo"
        model.repo.prs = prs
        model.repo.ref.side_effect = lambda n: f"#{n}"
        model.blocked.return_value = [2, 3]
        cfg = {"order": ["repo"], "repos": {"repo": {"label": "repo", "gh": "Org/repo"}}}
        with mock.patch.object(cancel_blocked_ci.pr_status, "load_models", return_value=[model]):
            [repo] = cancel_blocked_ci.blocked_prs(cfg)
        self.assertEqual(
            repo.prs,
            [
                cancel_blocked_ci.BlockedPr("repo #2", prs[2]),
                cancel_blocked_ci.BlockedPr("repo #3", prs[3]),
            ],
        )
        self.assertEqual(repo.pr_shared_branches, {"main", "develop", "feature"})
        self.assertEqual(repo.open_prs, prs)

    def test_blocked_prs_of_unloadable_repository(self) -> None:
        """A repository that pr-status cannot load has no blocked PR, and is a failure.

        Its stale builds are still cancelled, if its open PRs can be read; otherwise the
        result omits it.  The other repositories are unaffected.
        """
        loaded = mock.Mock()
        loaded.repo.name = "b"
        loaded.repo.label = "b"
        loaded.repo.gh = "Org/b"
        loaded.repo.prs = {}
        loaded.blocked.return_value = []
        cfg = {
            "order": ["a", "b"],
            "repos": {name: {"label": name, "gh": f"Org/{name}"} for name in ["a", "b"]},
        }
        open_pr = {"owner": "org", "headRefName": "fix", "baseRefName": "main"}
        for open_prs, expected_labels in [({7: open_pr}, ["a", "b"]), (None, ["b"])]:
            with (
                self.subTest(open_prs=open_prs),
                mock.patch.object(
                    cancel_blocked_ci.pr_status, "load_models", return_value=[loaded]
                ),
                mock.patch.object(
                    cancel_stale_ci, "open_prs_or_report", return_value=open_prs
                ) as open_prs_or_report,
                mock.patch.object(cancel_stale_ci, "failed", False),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                repos = cancel_blocked_ci.blocked_prs(cfg)
                failed = cancel_stale_ci.failed
            self.assertEqual([repo.label for repo in repos], expected_labels)
            self.assertTrue(failed)
            self.assertIn(
                "a: failed to find the blocked PRs, so cancelling only stale builds",
                stderr.getvalue(),
            )
            open_prs_or_report.assert_called_once_with("a", "Org/a")
            if open_prs is not None:
                self.assertEqual(
                    repos[0], cancel_blocked_ci.RepoBlockedPrs("a", "Org/a", [], set(), open_prs)
                )

    def test_circleci_pipeline_workflows(self) -> None:
        """The workflows come from the recent pipelines of the commit on the branches.

        If listing one pipeline's workflows fails, the other pipelines' workflows are still
        in the result.
        """
        now = str(dt.datetime.now(dt.UTC))

        def pipeline(number: int, sha: str, branch: str) -> dict[str, Any]:
            return {
                "id": f"p{number}",
                "number": number,
                "created_at": now,
                "vcs": {"branch": branch, "revision": sha},
                "trigger": {"type": "webhook"},
            }

        def workflow(number: int) -> dict[str, Any]:
            return {"id": f"w{number}", "name": "build", "status": "running", "created_at": now}

        pages = {
            f"{CIRCLECI}/project/gh/org/repo/pipeline": {
                "items": [
                    pipeline(1, "abc", "feature"),
                    pipeline(2, "abc", "feature"),
                    pipeline(3, "abc", "other"),
                ]
            },
            f"{CIRCLECI}/pipeline/p1/workflow": {"items": [workflow(1)]},
            # Listing the workflows of pipeline 2 fails.
            f"{CIRCLECI}/pipeline/p3/workflow": {"items": [workflow(3)]},
        }

        def http(_method: str, url: str, *_: Any, **_kwargs: Any) -> bytes:
            if url not in pages:
                raise urllib.error.HTTPError(url, 500, "Server Error", Message(), io.BytesIO())
            return json.dumps(pages[url]).encode()

        for sha, branch, expected, warning in [
            ("abc", "feature", ["w1"], "repo#5: failed to list the workflows of pipeline 2"),
            ("abc", "other", ["w3"], ""),
            ("def", "feature", [], ""),
        ]:
            with (
                self.subTest(sha=sha, branch=branch),
                mock.patch.object(request_util, "http", http),
                mock.patch.object(ci_build, "circleci_token", return_value="token"),
                mock.patch.object(cancel_stale_ci, "failed", new=False),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                result = cancel_blocked_ci.circleci_pipeline_workflows(
                    "repo#5", "gh/org/repo", sha, {branch}
                )
                self.assertFalse(cancel_stale_ci.failed)
            self.assertEqual([w["id"] for w in result], expected)
            self.assertIn(warning, stderr.getvalue())

    def test_circleci_workflows_of_jobs(self) -> None:
        """A job is looked up only if its workflow is neither known nor already found.

        Once a job's workflow is looked up, the workflow's other jobs are not looked up.
        """
        jobs = [
            Check("pending", f"job{n}", f"https://circleci.com/gh/org/repo/{n}")
            for n in (1, 2, 3, 4)
        ]
        pages = {
            f"{CIRCLECI}/project/gh/org/repo/job/1": {"latest_workflow": {"id": "w9"}},
            f"{CIRCLECI}/project/gh/org/repo/job/2": {"latest_workflow": {"id": "w9"}},
            f"{CIRCLECI}/project/gh/org/repo/job/3": {"latest_workflow": {"id": "w8"}},
            f"{CIRCLECI}/project/gh/org/repo/job/4": {"latest_workflow": {"id": "w7"}},
            f"{CIRCLECI}/workflow/w9/job": {"items": [{"job_number": 1}, {"job_number": 2}]},
            f"{CIRCLECI}/workflow/w8/job": {"items": [{"job_number": 3}, {"name": "approval"}]},
            f"{CIRCLECI}/workflow/w7/job": {"items": [{"job_number": 4}]},
        }

        def build(workflow: str, job: int) -> tuple[Any, ...]:
            return (("circleci", workflow), "pending", f"CircleCI workflow {workflow} (job{job})")

        for known, expected, requested_urls in [
            (
                [],
                [build("w9", 1), build("w8", 3), build("w7", 4)],
                # Job 2 is not looked up, because it is in job 1's workflow.
                [url for url in pages if not url.endswith("/job/2")],
            ),
            (
                # The jobs of known workflow w8 are not looked up.
                ["w8"],
                [build("w9", 1), build("w7", 4)],
                [url for url in pages if not url.endswith(("/job/2", "/job/3"))],
            ),
        ]:
            requested = []

            def http(
                _method: str,
                url: str,
                *_: Any,
                requested: list[str] = requested,
                **_kwargs: Any,
            ) -> bytes:
                requested.append(url)
                return json.dumps(pages[url]).encode()

            with (
                self.subTest(known=known),
                mock.patch.object(request_util, "http", http),
                mock.patch.object(ci_build, "circleci_token", return_value="token"),
                mock.patch.object(cancel_stale_ci, "failed", new=False),
            ):
                result = cancel_blocked_ci.circleci_workflows_of_jobs("repo#5", jobs, known)
                self.assertFalse(cancel_stale_ci.failed)
            self.assertEqual([(b.key, b.status, b.description) for b in result], expected)
            self.assertEqual(sorted(requested), sorted(requested_urls))

    def test_unfinished_other_builds(self) -> None:
        """Only the unfinished builds of the given branches are a commit's builds.

        A build whose branch cannot be found, or that has no branch, is reported, and the
        exit status becomes 1.
        """
        workflow = "0123456789abcdef0123456789abcdef0123"
        other_workflow = "fedcba9876543210fedcba9876543210fedc"
        tag_workflow = "abcdefabcdefabcdefabcdefabcdefabcdef"
        checks = [
            Check("in_progress", "ci", "https://dev.azure.com/org/p/_build/results?buildId=1"),
            Check("in_progress", "ci", "https://dev.azure.com/org/p/_build/results?buildId=2"),
            Check("in_progress", "ci", "https://dev.azure.com/org/p/_build/results?buildId=3"),
            Check("completed", "ci", "https://dev.azure.com/org/p/_build/results?buildId=4"),
            # Finding the branch of build 5 fails.
            Check("in_progress", "ci", "https://dev.azure.com/org/p/_build/results?buildId=5"),
            # GitHub shows build 6 as unfinished, but it has finished.
            Check("in_progress", "ci", "https://dev.azure.com/org/p/_build/results?buildId=6"),
            Check("pending", "build", f"https://app.circleci.com/workflow/{workflow}"),
            Check("pending", "build", f"https://app.circleci.com/workflow/{other_workflow}"),
            Check("pending", "build", f"https://app.circleci.com/workflow/{tag_workflow}"),
        ]
        azure_states = {
            1: BuildState("refs/pull/5/merge", False),
            2: BuildState("refs/heads/feature", False),
            3: BuildState("refs/heads/other", False),
            6: BuildState("refs/pull/5/merge", True),
        }

        def azure_build_state(_org: str, _project: str, build: int) -> BuildState:
            if build not in azure_states:
                raise urllib.error.URLError("unreachable")
            return azure_states[build]

        circleci_states = {
            workflow: BuildState("feature", False),
            other_workflow: BuildState("other", False),
            tag_workflow: BuildState(None, False),
        }
        for branches, expected in [
            (
                {"pull/5", "feature"},
                [("azure", "org", "1"), ("azure", "org", "2"), ("circleci", workflow)],
            ),
            ({"pull/5"}, [("azure", "org", "1")]),
        ]:
            with (
                self.subTest(branches=branches),
                mock.patch.object(cancel_stale_ci, "checks", return_value=checks),
                mock.patch.object(cancel_stale_ci, "azure_build_state", azure_build_state),
                mock.patch.object(cancel_stale_ci, "circleci_workflow_state", circleci_states.get),
                mock.patch.object(cancel_stale_ci, "failed", new=False),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                result = cancel_blocked_ci.unfinished_other_builds(
                    "repo#5", "org/repo", "abc", branches
                )
                self.assertTrue(cancel_stale_ci.failed)
            self.assertEqual([build.key for build in result], expected)
            self.assertIn("repo#5: failed to find the branch of", stderr.getvalue())
            self.assertIn("buildId=5", stderr.getvalue())
            self.assertIn(
                f"repo#5: not cancelling https://app.circleci.com/workflow/{tag_workflow}",
                stderr.getvalue(),
            )

    def test_blocked_pr_runs(self) -> None:
        """A blocked PR's runs are those that it or a push started on its head branch.

        If the head branch is a shared branch, they are only those that the PR started.
        The PR's owner can differ in letter case from the owner in runs.
        """
        runs = {
            ("org", "main"): [
                {"id": n, "event": event}
                for n, event in enumerate(["pull_request", "push", "schedule", "workflow_dispatch"])
            ]
        }
        pr = {"owner": "Org", "headRefName": "main", "number": 5}
        for on_shared_branch, expected in [(False, [0, 1]), (True, [0])]:
            with self.subTest(on_shared_branch=on_shared_branch):
                self.assertEqual(
                    [
                        r["id"]
                        for r in cancel_blocked_ci.blocked_pr_runs(pr, runs, on_shared_branch)
                    ],
                    expected,
                )
        is_on_shared_branch = cancel_blocked_ci.is_on_shared_branch
        self.assertTrue(is_on_shared_branch("Org/repo", {"master", "main"}, pr))
        self.assertFalse(is_on_shared_branch("org/repo", {"master", "develop"}, pr))
        self.assertFalse(is_on_shared_branch("fork/repo", {"main"}, pr | {"owner": "other"}))
        pr_branches = cancel_blocked_ci.pr_branches
        self.assertEqual(pr_branches("org/repo", {"master"}, pr), {"pull/5", "main"})
        self.assertEqual(pr_branches("org/repo", {"master", "main"}, pr), {"pull/5"})
        self.assertEqual(pr_branches("upstream/repo", {"master"}, pr), {"pull/5"})


if __name__ == "__main__":
    unittest.main()
