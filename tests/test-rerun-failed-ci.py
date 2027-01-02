"""Tests for the rerun-failed-ci script.

The tests contact no server other than one that a test starts on this machine:  a fake
replaces the HTTP requests and the `gh` commands that the script makes, serving canned
responses and recording the reruns.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import http.server
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest import mock

TOPLEVEL = Path(__file__).resolve().parent.parent
RERUN = TOPLEVEL / "rerun-failed-ci"
sys.path.insert(0, str(TOPLEVEL))

import ci_build  # ruff: ignore[module-import-not-at-top-of-file]
import request_util  # ruff: ignore[module-import-not-at-top-of-file]
import rerun_failed_ci  # ruff: ignore[module-import-not-at-top-of-file]

if TYPE_CHECKING:
    from collections.abc import Mapping

# The name by which rerun-failed-ci calls itself in its output.
PROGRAM = rerun_failed_ci.PROGRAM
# The git_output that the tests replace by FakeServer.git_output.
REAL_GIT_OUTPUT = rerun_failed_ci.git_output


GRADLE_429 = (
    "   > Could not GET 'https://repo.maven.apache.org/x.pom'. Received status code 429"
    " from server: Too Many Requests"
)

# The line, of the web page that Adoptium's API serves while it is offline, that shows a
# service outage.
OUTAGE = "<title>Adoptium API temporarily offline</title>"
# The log of `actions/setup-java` when Adoptium's API is offline.
OUTAGE_LOG = (
    "##[error]HTTP 403: Permission denied or access restricted.\n"
    '##[error]<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n'
    f"{OUTAGE}\n<main>\n  <h1>API temporarily offline</h1>\n</main>\n</html>"
)

# Maven's warning that Maven Central refused to serve metadata.
MAVEN_CENTRAL_METADATA_403 = (
    "[WARNING] Could not transfer metadata /.meta/prefixes.txt from/to central"
    " (https://repo.maven.apache.org/maven2): HTTP Status: 403"
)
# Maven's error that Maven Central refused to serve an artifact that it holds.
MAVEN_CENTRAL_ARTIFACT_403 = (
    "[ERROR] Plugin org.apache.felix:maven-bundle-plugin:5.1.8 or one of its dependencies"
    " could not be resolved: Could not transfer artifact"
    " org.apache.felix:maven-bundle-plugin:pom:5.1.8 from/to central"
    " (https://repo.maven.apache.org/maven2): HTTP Status: 403"
)

# A location in Maven Central of an artifact that Gradle did not find.
OPTIONS_POM = "https://repo.maven.apache.org/maven2/org/plumelib/options/3.0.0/options-3.0.0.pom"
# Gradle's report that it did not resolve the dependencies of a compilation, which
# precedes its reports of the artifacts that it did not find.
RESOLUTION_FAILED = (
    "* What went wrong:\n"
    "Execution failed for task ':compileJava'.\n"
    "> Could not resolve all files for configuration ':compileClasspath'."
)


def rejected_dependency_log(
    dependency: str, *, required: int = 21, target: int = 17, task: str = ":compileJava"
) -> str:
    """Return the output of a build in which Gradle rejected a dependency.

    Args:
        dependency: a dependency, such as "org.example:a:1.0".
        required: the Java version that the dependency requires.
        target: the Java version that the build targets.
        task: the task that failed.

    Returns:
        The output.
    """
    return (
        "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
        f"Execution failed for task '{task}'.\n"
        "> Could not resolve all files for configuration ':compileClasspath'.\n"
        "   > Could not resolve org.example:a.\n"
        "     Required by:\n"
        "         project ':'\n"
        "      > Dependency resolution is looking for a library compatible with JVM runtime"
        f" version {target}, but '{dependency}' is only compatible with JVM runtime version"
        f" {required} or newer.\n\n"
        "* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
    )


# Gradle's report that it did not find the artifact at OPTIONS_POM.
OPTIONS_NOT_FOUND = (
    f"{RESOLUTION_FAILED}\n"
    "   > Could not find org.plumelib:options:3.0.0.\n"
    "     Searched in the following locations:\n"
    f"       - {OPTIONS_POM}\n"
    "     Required by:\n"
    "         project :"
)
# Gradle's report that it did not find a misspelled artifact.
GUAVA_NOT_FOUND = (
    "   > Could not find com.google.guava:guava:33.9-jr.\n"
    "     Searched in the following locations:\n"
    "       - https://repo.maven.apache.org/maven2/com/google/guava/guava/33.9-jr/"
    "guava-33.9-jr.pom\n"
    "     Required by:\n"
    "         project :"
)
# The metadata of a snapshot in Maven Central's snapshot repository, which exists while the
# repository holds the snapshot.
PLUME_UTIL_METADATA = (
    "https://central.sonatype.com/repository/maven-snapshots/org/plumelib/plume-util/"
    "2.1.0-SNAPSHOT/maven-metadata.xml"
)
# Gradle's report that it did not find the snapshot at PLUME_UTIL_METADATA, as in a log of a
# Checker Framework CI job.
PLUME_UTIL_NOT_FOUND = (
    f"{RESOLUTION_FAILED}\n"
    "   > Could not find org.plumelib:plume-util:2.1.0-SNAPSHOT.\n"
    "     Searched in the following locations:\n"
    "       - file:/root/.m2/repository/org/plumelib/plume-util/2.1.0-SNAPSHOT/maven-metadata.xml\n"
    f"       - {PLUME_UTIL_METADATA}\n"
    "       - https://central.sonatype.com/repository/maven-snapshots/org/plumelib/plume-util/"
    "2.1.0-SNAPSHOT/plume-util-2.1.0-SNAPSHOT.pom\n"
    "     Required by:\n"
    "         root project 'merging'\n"
    "\n"
    "* Try:"
)
# The line that says that Maven Central's snapshot repository lacks that snapshot.
PLUME_UTIL_MISSING = (
    "    Maven Central's snapshot repository, which deletes old snapshots, does not hold"
    " org.plumelib:plume-util:2.1.0-SNAPSHOT; publish it, then rerun the job"
)
# The location in Maven Central of a Maven plugin that Maven did not find.
CLEAN_PLUGIN_JAR = (
    "https://repo.maven.apache.org/maven2/org/apache/maven/plugins/maven-clean-plugin/3.4.0/"
    "maven-clean-plugin-3.4.0.jar"
)
# The lines with which Maven starts its report of a failed run.
MAVEN_BUILD_FAILURE = (
    "[INFO] ------------------------------------------------------------------------\n"
    "[INFO] BUILD FAILURE\n"
    "[INFO] ------------------------------------------------------------------------\n"
    "[INFO] Total time:  0.170 s"
)
# Maven's description of its failure to find the plugin at CLEAN_PLUGIN_JAR, because an
# earlier request for the plugin failed, as in a log of a Checker Framework CI job.
CLEAN_PLUGIN_ERRORS = (
    "[ERROR] Plugin org.apache.maven.plugins:maven-clean-plugin:3.4.0 or one of its"
    " dependencies could not be resolved:\n"
    "[ERROR] \torg.apache.maven.plugins:maven-clean-plugin:jar:3.4.0 was not found in"
    " https://repo.maven.apache.org/maven2 during a previous attempt. This failure was cached"
    " in the local repository and resolution is not reattempted until the update interval of"
    " central has elapsed or updates are forced: The following artifacts could not be"
    " resolved: org.apache.maven.plugins:maven-clean-plugin:jar:3.4.0 (absent):"
    " org.apache.maven.plugins:maven-clean-plugin:jar:3.4.0 was not found in"
    " https://repo.maven.apache.org/maven2 during a previous attempt.\n"
    "[ERROR] -> [Help 1]\n"
    "[ERROR] \n"
    "[ERROR] To see the full stack trace of the errors, re-run Maven with the '-e' switch\n"
    "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/PluginResolutionException"
)
# Maven's report of a failed run, in which it did not find the plugin at CLEAN_PLUGIN_JAR.
CLEAN_PLUGIN_NOT_FOUND = f"{MAVEN_BUILD_FAILURE}\n{CLEAN_PLUGIN_ERRORS}"
# The location in Maven Central of a Maven build extension that Maven did not find.
BUNDLE_PLUGIN_JAR = (
    "https://repo.maven.apache.org/maven2/org/apache/felix/maven-bundle-plugin/5.1.8/"
    "maven-bundle-plugin-5.1.8.jar"
)
# Maven's description of one problem with the build extension at BUNDLE_PLUGIN_JAR, as in
# a log of a Checker Framework CI job.  Maven gives each problem twice.
BUNDLE_PLUGIN_PROBLEM = (
    "[ERROR]     Unresolvable build extension: Plugin org.apache.felix:maven-bundle-plugin:5.1.8"
    " or one of its dependencies could not be resolved:\n"
    "[ERROR]     \tCould not find artifact org.apache.felix:maven-bundle-plugin:jar:5.1.8 in"
    " central (https://repo.maven.apache.org/maven2): The following artifacts could not be"
    " resolved: org.apache.felix:maven-bundle-plugin:jar:5.1.8 (absent): Could not find"
    " artifact org.apache.felix:maven-bundle-plugin:jar:5.1.8 in central"
    " (https://repo.maven.apache.org/maven2)\n"
    "[ERROR]     -> [Help 2]\n"
    "[ERROR]     Unknown packaging: bundle @ line 12, column 3\n"
)
# Maven's report of a failed run, in which it could not read a POM because it did not find
# the build extension at BUNDLE_PLUGIN_JAR.  Maven first lists the problems with each
# POM, and then describes the failure.
BUNDLE_PLUGIN_NOT_FOUND = (
    "[INFO] Scanning for projects...\n"
    "[WARNING] The POM for org.apache.felix:maven-bundle-plugin:jar:5.1.8 is missing, no"
    " dependency information available\n"
    "[ERROR] 8 problems were encountered while processing the POMs (4 errors):\n"
    "\n"
    "[com.google.guava:guava:33.1.0.2-jre]\n"
    "  [ERROR] Unresolvable build extension: Plugin org.apache.felix:maven-bundle-plugin:5.1.8"
    " or one of its dependencies could not be resolved:\n"
    "\tCould not find artifact org.apache.felix:maven-bundle-plugin:jar:5.1.8 in central"
    " (https://repo.maven.apache.org/maven2) @ /a/guava/pom.xml\n"
    "  [ERROR] Unknown packaging: bundle @ file:///a/guava/pom.xml, line 12, column 3\n"
    "\n"
    "[ERROR] The build could not read 1 project -> [Help 1]\n"
    "[ERROR]   \n"
    "[ERROR]   The project com.google.guava:guava:33.1.0.2-jre (/a/guava/pom.xml) has 4 errors\n"
    f"{BUNDLE_PLUGIN_PROBLEM}"
    f"{BUNDLE_PLUGIN_PROBLEM}"
    "[ERROR] \n"
    "[ERROR] To see the full stack trace of the errors, re-run Maven with the '-e' switch\n"
    "[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/ProjectBuildingException\n"
    "[ERROR] [Help 2] http://cwiki.apache.org/confluence/display/MAVEN/PluginManagerException"
)
# The report of `gradlew-retry` that OPTIONS_POM is on a mirror of Maven Central.
OPTIONS_EXISTS = f"gradlew-retry: {OPTIONS_POM} exists on a mirror of Maven Central."
# The line that `gradlew-retry` prints before it runs Gradle again.
GRADLEW_RETRYING = "gradlew-retry: Gradle could not resolve a dependency; retrying in 60 seconds."
# Matches the part of the output of `rerun-failed-ci --classify` that says why Gradle reports
# that the build failed, as in "; Gradle task :compileJava failed: /src/A.java:3: error:
# cannot find symbol".
GRADLE_PART_RE = re.compile(r"; Gradle (?:task \S+|build) failed.*")
# The warning of `set-ci-org-and-branch` that names the HTTP status of a failed GitHub API
# request.
SET_CI_STATUS = (
    "set-ci-org-and-branch warning: HTTP 429 (throttled or forbidden) for"
    " https://api.github.com/repos/a/b/pulls/5"
)
# The warning of `set-ci-org-and-branch` that a GitHub API request got no response.
SET_CI_NO_RESPONSE = (
    "set-ci-org-and-branch warning: no response for https://api.github.com/repos/a/b/pulls/5"
)
# The warning of `set-ci-org-and-branch` that a GitHub API response yields no answer.
SET_CI_WARNING = (
    "set-ci-org-and-branch warning: bad output for https://api.github.com/repos/a/b/pulls/5"
)
# The Checker Framework's warning that type-checking a method took too long.
SLOW_TYPECHECKING = (
    "/home/runner/work/a/b/BaseTypeVisitor.java:201: warning:"
    " [compilermessages:slow.typechecking] typechecking took 48 seconds;"
    " consider making inferred type variables explicit"
)

# The annotation of a GitHub Actions job whose run its concurrency group cancelled.
CONCURRENCY_CANCEL = "Canceling since a higher priority waiting request for CI-5 exists"
# The request for the runs of GitHub Actions run 100's branch that are no older than it.
NEWER_RUNS = (
    "repos/org/repo/actions/runs?branch=feature&created=%3E%3D2026-11-24T22%3A40%3A03Z&per_page=100"
)
# The request for the latest completed runs of GitHub Actions run 100's workflow on main.
COMPLETED_MAIN_RUNS = (
    "repos/org/repo/actions/workflows/7/runs?branch=main&status=completed&per_page=100"
)
# The request for the first page of the latest runs of GitHub Actions run 100's workflow and
# branch that are older than it.
EARLIER_RUNS = (
    "repos/org/repo/actions/workflows/7/runs?branch=feature&created=%3C2026-11-24T22%3A40%3A03Z"
    "&per_page=100&page=1"
)

# The annotation of a GitHub Actions job that ran longer than its time limit.
GHA_TIMEOUT = (
    "The job running on runner GitHub Actions 2 has exceeded the maximum execution time of"
    " 360 minutes."
)

CIRCLECI = "https://circleci.com/api"
AZURE = "https://dev.azure.com/org/proj/_apis/build/builds"


def uuid(n: int) -> str:
    """Return the CircleCI workflow id that ends with the given number.

    Args:
        n: a workflow's number, such as 2.

    Returns:
        A UUID that ends with n, such as "00000000-0000-0000-0000-000000000002".
    """
    return f"00000000-0000-0000-0000-{n:012d}"


class FakeServer:
    """Serves canned responses to HTTP requests and `gh` commands, and records reruns.

    Attributes:
        urls: a map from a URL, without its query string except for a CircleCI page
            token, to the response body (which is converted to JSON unless it is a
            string).
        gh: a map from the path of a `gh api` request to its response (which is
            converted to JSON unless it is a string, such as a job's whole log).
        gh_logs: a map from a GitHub Actions job id to the `--log-failed` output.
        pr_checks: a map from a pull request to its checks, or to None if it has no
            checks.  The key "" is the pull request that `gh` finds for the current
            branch; if it is absent, `gh` finds none.
        branch: the current branch.
        push_remote: the remote that the current branch is pushed to, such as "origin",
            or "" if git reports none.
        push: the remote-tracking branch that the current branch is pushed to, such as
            "refs/remotes/origin/fix-timeout", or "" if it is unknown.
        remote_heads: the refs, such as "refs/heads/feature", of the branches of every
            remote, as `git ls-remote --heads` reports them.
        repo: the GitHub repository of the current clone, as a dict parsed from the JSON
            of `gh repo view`, with keys "owner" and "parent".
        pr_urls: a map from a pull request, as for pr_checks, to its URL, which
            `gh pr view` reports, or None if `gh pr view` reports no URL.
        pr_bases: a map from a pull request, as for pr_checks, to the full hash of the
            head commit of its base branch, which `gh pr view` reports as "baseRefOid".
            If a pull request is absent, `gh pr view` fails for it.
        pr_base_requests: the pull requests, as for pr_checks, for which `gh pr view`
            was asked for "baseRefOid", in order.
        blocked: the lowercase URLs of the blocked pull requests, such as
            "https://github.com/org/repo/pull/5".
        reruns: the rerun requests, as strings.
        http_requests: the GET and HEAD requests, in order, each as its method and URL
            joined by a space, such as "GET https://circleci.com/api/v1.1/project/...".
        gh_requests: the paths of the `gh api` requests, in order.
        gh_log_requests: the `gh run view` commands, in order, each as its arguments
            joined by spaces, such as "gh run view --repo org/repo --job 1 --log-failed".
        azure_reruns_cancelled: True if a request to rerun an Azure Pipelines build's
            failed jobs, or to retry one of its stages, reruns its cancelled jobs too.
            Such a request reruns each failed job of the build, by increasing its
            attempt number in the build's timeline.
    """

    def __init__(self) -> None:
        """Create a FakeServer that serves nothing."""
        self.urls: dict[str, Any] = {}
        self.gh: dict[str, Any] = {}
        self.gh_logs: dict[int, str] = {}
        self.pr_checks: dict[str, list[dict[str, str]] | None] = {}
        self.branch = "feature"
        self.push_remote = ""
        self.push = ""
        self.remote_heads: set[str] = set()
        self.repo: dict[str, Any] = {"owner": {"login": "org"}, "parent": None}
        self.pr_urls: dict[str, str | None] = {}
        self.pr_bases: dict[str, str] = {}
        self.pr_base_requests: list[str] = []
        self.blocked: set[str] = set()
        self.reruns: list[str] = []
        self.http_requests: list[str] = []
        self.gh_requests: list[str] = []
        self.gh_log_requests: list[str] = []
        self.azure_reruns_cancelled = True

    def http(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: Any = None,
        *,
        refusals: Mapping[int, str] | None = None,  # ruff: ignore[unused-method-argument]
    ) -> bytes:
        """Serve the given HTTP request, as request_util.http does.

        A request other than a GET or a HEAD, which reruns jobs, requires credentials.

        Returns:
            The response body, which is empty for a HEAD request.
        """
        if method not in ("GET", "HEAD"):
            if not headers:
                raise urllib.error.HTTPError(url, 401, "Unauthorized", Message(), None)
            self.reruns.append(f"{method} {url} {json.dumps(body)}")
            if url.startswith(f"{AZURE}/"):
                build = url.removeprefix(f"{AZURE}/").partition("?")[0].partition("/")[0]
                rerun_results = {"failed", "abandoned"}
                if self.azure_reruns_cancelled:
                    rerun_results.add("canceled")
                for record in self.urls[f"{AZURE}/{build}/timeline"]["records"]:
                    if record["type"] == "Job" and record["result"] in rerun_results:
                        record["attempt"] += 1
            return b'{"workflow_id": "new-workflow"}' if "circleci" in url else b"{}"
        self.http_requests.append(f"{method} {url}")
        path, _, query = url.partition("?")
        if "page-token=" in query:
            path += "#" + query.split("page-token=")[1].split("&")[0]
        if path not in self.urls:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        if method == "HEAD":
            return b""
        response = self.urls[path]
        return (response if isinstance(response, str) else json.dumps(response)).encode()

    def head(self, url: str) -> None:
        """Serve the given HTTP HEAD request, as request_util.head does."""
        self.http("HEAD", url)

    def git_output(
        self, args: list[str], stdin: str = "", *, keep_carriage_returns: bool = False
    ) -> str | None:
        """Run git with arguments `args`, as rerun_failed_ci.git_output does.

        This serves `git ls-remote --heads` from remote_heads, and runs every other git
        command for real.

        Returns:
            The standard output of git, or None if git fails.
        """
        if args[:2] == ["ls-remote", "--heads"]:
            return f"0123456789abcdef\t{args[-1]}\n" if args[-1] in self.remote_heads else ""
        return REAL_GIT_OUTPUT(args, stdin, keep_carriage_returns=keep_carriage_returns)

    def run(self, cmd: list[str]) -> str:
        """Run the given `gh` command, as request_util.run does.

        Returns:
            The command's output.
        """
        if cmd[:2] == ["gh", "api"]:
            path = cmd[-1]
            self.gh_requests.append(path)
            if path not in self.gh:
                raise subprocess.CalledProcessError(1, cmd, "", "gh: Not Found (HTTP 404)")
            response = self.gh[path]
            if (
                isinstance(response, str)
                and "\x1b" in response
                and "--allow-escape-sequences" not in cmd
            ):
                # Like `gh`, this refuses to print terminal escape sequences.
                stderr = (
                    "the response contains terminal escape sequences; pass"
                    " --allow-escape-sequences to output it anyway"
                )
                raise subprocess.CalledProcessError(1, cmd, "", stderr)
            return response if isinstance(response, str) else json.dumps(response)
        if cmd[:3] == ["gh", "run", "view"]:
            self.gh_log_requests.append(" ".join(cmd))
            # Like `gh`, this prints no log of a job of run 100 while the run is in
            # progress, even for a job that has finished.
            run = self.gh.get("repos/org/repo/actions/runs/100")
            if run is not None and run["status"] != "completed":
                stderr = "run 100 is still in progress; logs will be available when it is complete"
                raise subprocess.CalledProcessError(1, cmd, "", stderr)
            job = int(cmd[cmd.index("--job") + 1])
            if job not in self.gh_logs:
                raise subprocess.CalledProcessError(1, cmd, "", "log not found")
            return self.gh_logs[job]
        if cmd[:3] == ["gh", "run", "rerun"]:
            self.reruns.append(" ".join(cmd))
            return ""
        if cmd[:3] == ["gh", "pr", "checks"]:
            pr = "" if cmd[3].startswith("--") else cmd[3]
            if pr not in self.pr_checks:
                stderr = f'no pull requests found for branch "{pr or self.branch}"'
                raise subprocess.CalledProcessError(1, cmd, "", stderr)
            checks = self.pr_checks[pr]
            if checks is None:
                stderr = f"no checks reported on the '{self.branch}' branch"
                raise subprocess.CalledProcessError(1, cmd, "", stderr)
            return json.dumps(checks)
        if cmd[:3] == ["gh", "pr", "view"]:
            pr = "" if cmd[3].startswith("--") else cmd[3]
            if cmd[-2:] == ["--json", "baseRefOid"]:
                self.pr_base_requests.append(pr)
                if pr not in self.pr_bases:
                    raise subprocess.CalledProcessError(1, cmd, "", "no pull request")
                return json.dumps({"baseRefOid": self.pr_bases[pr]})
            return json.dumps({"url": self.pr_urls[pr]})
        if cmd == ["git", "branch", "--show-current"]:
            return self.branch + "\n"
        if cmd[:2] == ["git", "for-each-ref"] and cmd[-1] == f"refs/heads/{self.branch}":
            return f"{self.push_remote}\t{self.push}\n"
        if cmd[:3] == ["gh", "repo", "view"]:
            return json.dumps(self.repo)
        msg = f"unsupported command: {cmd}"
        raise AssertionError(msg)

    ###########################################################################
    ### Azure Pipelines
    ###

    def azure_build(self, build: int, status: str, result: str | None) -> None:
        """Serve the given Azure Pipelines build.

        Args:
            build: the id of a build.
            status: the build's status, such as "completed".
            result: the build's result, such as "failed", or None if it has none.
        """
        self.urls[f"{AZURE}/{build}"] = {
            "definition": {"name": "pipeline"},
            "status": status,
            "result": result,
        }

    def azure_timeline(
        self,
        build: int,
        *jobs: tuple[str, int, str, str | None, str | None],
        issue: dict[str, str] | None = None,
    ) -> None:
        """Serve the timeline of the given Azure Pipelines build.

        Args:
            build: the id of a build.
            jobs: for each job, its stage, the stage's attempts, the job's name, the
                job's result (None for a job that has not completed), and the log of its
                only task (None for an unreadable log).
                A job's id is its name.
            issue: an issue that each job's task reports, in addition to an error.
        """
        self.urls = {
            url: response
            for url, response in self.urls.items()
            if not url.startswith(f"{AZURE}/{build}/logs/")
        }
        records: list[dict[str, Any]] = [
            {"id": "other", "parentId": None, "type": "Checkpoint", "result": "failed"}
        ]
        for n, (stage, attempt, job, result, log) in enumerate(jobs, start=1):
            records += [
                {
                    "id": f"stage-{stage}",
                    "parentId": None,
                    "type": "Stage",
                    "identifier": stage,
                    "attempt": attempt,
                    "result": result,
                },
                {
                    "id": f"phase-{job}",
                    "parentId": f"stage-{stage}",
                    "type": "Phase",
                    "attempt": attempt,
                    "result": result,
                },
                {
                    "id": job,
                    "parentId": f"phase-{job}",
                    "type": "Job",
                    "identifier": f"{stage}.{job}",
                    "name": job,
                    "attempt": attempt,
                    "result": result,
                    "log": {"id": 99},
                },
                {
                    "id": f"task-{job}",
                    "parentId": job,
                    "type": "Task",
                    "result": result,
                    "log": {"id": n},
                    "issues": [
                        {"type": "error", "message": "Bash exited with code '1'."},
                        *([issue] if issue else []),
                    ],
                },
            ]
            if log is not None:
                self.urls[f"{AZURE}/{build}/logs/{n}"] = f"﻿2026-10-31T13:39:57.3265176Z {log}\r\n"
        self.urls[f"{AZURE}/{build}/timeline"] = {"records": records}

    ###########################################################################
    ### CircleCI
    ###

    def circleci_workflow(
        self, n: int, status: str, workflows: list[tuple[int, str]] | None = None
    ) -> None:
        """Serve the given CircleCI workflow, which is named "build".

        Args:
            n: a workflow's number, from which uuid makes its id.
            status: the workflow's status.
            workflows: the number and creation date of each workflow of the pipeline;
                by default, only this workflow.
        """
        self.urls[f"{CIRCLECI}/v2/workflow/{uuid(n)}"] = {
            "name": "build",
            "status": status,
            "project_slug": "gh/org/repo",
            "pipeline_id": f"pipe-{n}",
            "pipeline_number": 7,
        }
        self.urls[f"{CIRCLECI}/v2/pipeline/pipe-{n}/workflow"] = {
            "items": [
                {"id": uuid(w), "name": "build", "created_at": created}
                for w, created in (workflows or [(n, "2026-01-01")])
            ]
            + [{"id": uuid(999), "name": "other", "created_at": "2026-01-09"}],
        }

    def circleci_jobs(
        self, n: int, *pages: list[tuple[int, str] | tuple[int, str, list[int]]]
    ) -> None:
        """Serve the jobs of the given CircleCI workflow.

        Args:
            n: a workflow's number, from which uuid makes its id.
            pages: the pages of jobs; each job is a job number, a status, and optionally
                the numbers of the jobs that it requires.
        """
        path = f"{CIRCLECI}/v2/workflow/{uuid(n)}/job"
        for i, jobs in enumerate(pages):
            self.urls[path + (f"#page{i}" if i else "")] = {
                "items": [
                    {
                        "job_number": job[0],
                        "id": f"id{job[0]}",
                        "status": job[1],
                        "name": f"job{job[0]}",
                        "dependencies": [f"id{d}" for d in job[2]] if len(job) > 2 else [],
                    }
                    for job in jobs
                ],
                "next_page_token": f"page{i + 1}" if i + 1 < len(pages) else None,
            }

    def circleci_job(self, job: int, log: str) -> None:
        """Serve the given CircleCI job, whose failed step printed log.

        Args:
            job: a job's number.
            log: the output of the job's failed step.
        """
        self.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/{job}"] = {
            "steps": [
                {"actions": [{"status": "success", "output_url": f"https://logs/ok-{job}"}]},
                {"actions": [{"status": "failed", "output_url": f"https://logs/out-{job}"}]},
            ]
        }
        self.urls[f"https://logs/out-{job}"] = [{"message": log}]
        self.urls[f"https://logs/ok-{job}"] = [{"message": "Connection reset, but it succeeded"}]

    ###########################################################################
    ### GitHub Actions
    ###

    def gha_run(
        self, status: str, conclusion: str | None, jobs: list[tuple[int, str, str | None]]
    ) -> None:
        """Serve GitHub Actions run 100, whose latest attempt has the given jobs.

        This also serves the repository, whose default branch is main, its successful runs
        and its completed runs of the run's workflow on main, of which there are none, and
        the runs of the workflow for branch feature that were created before run 100, of
        which there are none.

        Args:
            status: the run's status.
            conclusion: the run's conclusion.
            jobs: the id, name, and conclusion of each job of the latest attempt (None
                for a job that has not completed).
        """
        self.gh["repos/org/repo/actions/runs/100"] = {
            "id": 100,
            "name": "CI",
            "status": status,
            "conclusion": conclusion,
            "run_attempt": 1,
            "run_number": 50,
            "workflow_id": 7,
            "event": "pull_request",
            "head_branch": "feature",
            "head_repository": {"full_name": "me/repo"},
            "head_sha": "abc",
            "created_at": "2026-11-24T22:40:03Z",
            "run_started_at": "2026-11-24T22:40:03Z",
        }
        page = [
            {
                "jobs": [
                    {
                        "id": i,
                        "name": n,
                        "status": "completed" if c is not None else "queued",
                        "conclusion": c,
                    }
                    for i, n, c in jobs
                ]
            }
        ]
        self.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = page
        self.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = page
        self.gh["repos/org/repo"] = {"default_branch": "main"}
        self.gh["repos/org/repo/actions/workflows/7/runs?branch=main&status=success&per_page=5"] = {
            "workflow_runs": []
        }
        self.gh[COMPLETED_MAIN_RUNS] = {"workflow_runs": []}
        self.gh[EARLIER_RUNS] = {"workflow_runs": []}

    def gha_job(
        self, job: int, log: str | None, annotation: str = "Exit code 1.", level: str = "failure"
    ) -> None:
        """Serve the log and the annotation of the given GitHub Actions job.

        Args:
            job: a job's id.
            log: the log of the job's failed steps, or None for none.
            annotation: the message of the job's annotation.
            level: the level of the annotation, such as "failure" or "warning".
        """
        if log is not None:
            self.gh_logs[job] = "".join(
                f"job\tstep\t﻿2026-10-31T13:39:57.3265176Z {line}\n" for line in log.splitlines()
            )
        self.gh[f"repos/org/repo/check-runs/{job}/annotations?per_page=100"] = [
            [{"message": annotation, "annotation_level": level}]
        ]

    def gha_api_log(
        self, job: int, steps: list[tuple[str, str, list[str]]], conclusion: str = "failure"
    ) -> None:
        """Serve the steps and the whole log of GitHub Actions job `job`, as the API does.

        Step i, counting from 0, starts and completes in second i of 13:36 on 2026-12-03,
        and it writes each of its lines in that second.

        Args:
            job: a job's id.
            steps: for each step of the job, its name, its conclusion, such as "success",
                and the lines that it writes, without timestamps.
            conclusion: the conclusion of the job, such as "cancelled".
        """
        self.gh[f"repos/org/repo/actions/jobs/{job}"] = {
            "id": job,
            "conclusion": conclusion,
            "steps": [
                {
                    "number": i + 1,
                    "name": name,
                    "conclusion": conclusion,
                    "started_at": f"2026-12-03T13:36:{i:02}Z",
                    "completed_at": f"2026-12-03T13:36:{i:02}Z",
                }
                for i, (name, conclusion, _) in enumerate(steps)
            ],
        }
        self.gh[f"repos/org/repo/actions/jobs/{job}/logs"] = "\ufeff" + "".join(
            f"2026-12-03T13:36:{i:02}.4940402Z {line}\r\n"
            for i, (_, _, lines) in enumerate(steps)
            for line in lines
        )


def clear_caches() -> None:
    """Empty the cache of each function of rerun_failed_ci that functools.cache decorates."""
    for value in vars(rerun_failed_ci).values():
        cache_clear = getattr(value, "cache_clear", None)
        if cache_clear is not None:
            cache_clear()


class RerunTestCase(unittest.TestCase):
    """A test of rerun-failed-ci against a FakeServer."""

    def setUp(self) -> None:
        """Create the FakeServer and install it in place of the real servers."""
        self.server = FakeServer()
        # A test can call a cached function directly, without calling rerun, so a cache must
        # not hold a result from another test's FakeServer.
        clear_caches()
        # The directory in which `gh` caches logs, so that no test removes a file from the
        # real one.
        cache_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache_dir)
        for patcher in [
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache_dir}),
            mock.patch.object(request_util, "http", self.server.http),
            mock.patch.object(request_util, "head", self.server.head),
            mock.patch.object(request_util, "run", self.server.run),
            mock.patch.object(rerun_failed_ci, "git_output", self.server.git_output),
            mock.patch.object(ci_build, "circleci_token", return_value="token"),
            mock.patch.object(
                ci_build, "azure_headers", return_value={"Authorization": "Basic token"}
            ),
            mock.patch.object(rerun_failed_ci.shutil, "which", return_value="/usr/bin/gh"),
            mock.patch.object(rerun_failed_ci, "AZURE_RERUN_CHECK_INTERVAL", 0),
            mock.patch.object(rerun_failed_ci, "GHA_LOG_RETRY_WAIT", 0),
            mock.patch.object(
                rerun_failed_ci,
                "blocked_pr_numbers",
                side_effect=lambda gh: frozenset(
                    int(url.rsplit("/", 1)[1])
                    for url in self.server.blocked
                    if url.lower().startswith(f"https://github.com/{gh}/pull/")
                ),
            ),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def rerun(self, *args: str, status: int = 0, verbose: bool = True) -> str:
        """Run rerun-failed-ci with the given arguments.

        Args:
            args: the command-line arguments.
            status: the expected exit status.
            verbose: True if rerun-failed-ci also gets the --verbose argument, so that the
                output gives the reason for each transient failure.

        Returns:
            The output (standard output and standard error).
        """
        self.server.reruns.clear()
        # Each run of the program starts with empty caches, as a new process does.
        clear_caches()
        output = io.StringIO()
        with (
            mock.patch.object(
                sys, "argv", ["rerun-failed-ci", *(["--verbose"] if verbose else []), *args]
            ),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            actual_status = rerun_failed_ci.main()
        self.assertEqual(actual_status, status, output.getvalue())
        return output.getvalue()

    def assert_reruns(
        self, expected: list[str], *args: str, status: int = 0, verbose: bool = True
    ) -> str:
        """Check that rerun-failed-ci with the given arguments makes the expected reruns.

        Args:
            expected: the reruns, as FakeServer.reruns records them.
            args: the command-line arguments.
            status: the expected exit status.
            verbose: as for rerun.

        Returns:
            The output.
        """
        output = self.rerun(*args, status=status, verbose=verbose)
        self.assertEqual(self.server.reruns, expected, output)
        return output


def failed_steps(test: RerunTestCase, expected_reruns: list[str], *args: str) -> Any:
    """Run rerun-failed-ci with --failed-steps-file and `args`, and return what it wrote.

    Args:
        test: a test, which runs rerun-failed-ci.
        expected_reruns: the reruns that rerun-failed-ci is expected to make.
        args: the command-line arguments other than --failed-steps-file.

    Returns:
        The failed steps that rerun-failed-ci wrote, as a list parsed from the JSON.
    """
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "failed-steps.json"
        test.assert_reruns(expected_reruns, "--failed-steps-file", str(file), *args)
        return json.loads(file.read_text())


###########################################################################
### request_util.head
###


class CircleciJobOutputTest(RerunTestCase):
    """Tests for circleci_job_output."""

    def setUp(self) -> None:
        """Serve job 5, whose failed step's output CircleCI truncated."""
        super().setUp()
        self.server.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/5"] = {
            "steps": [
                {
                    "actions": [
                        {
                            "status": "failed",
                            "output_url": "https://logs/out-5",
                            "index": 0,
                            "step": 104,
                        }
                    ]
                }
            ]
        }
        self.server.urls["https://logs/out-5"] = [
            {"type": "out", "message": "x\r\nexit 1\r\n", "truncated": True},
            {"type": "error", "message": "Exited with code exit status 1", "truncated": False},
        ]
        self.raw = f"{CIRCLECI}/private/output/raw/gh/org/repo/5/output/0/104"

    def job_log(self) -> tuple[str, str]:
        """Return the log of job 5, and what reading it printed to standard error.

        Returns:
            The log, and the text that circleci_job_output printed to standard error.
        """
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            log = rerun_failed_ci.circleci_job_output("gh/org/repo", 5).log
        return log, stderr.getvalue()

    def test_whole_output(self) -> None:
        """The log holds the whole output of a step whose output CircleCI truncated."""
        whole = "error: a.java:3: bad\r\n" + "x\r\n" * 20 + "exit 1\r\n"
        self.server.urls[self.raw] = whole
        self.assertEqual(self.job_log(), (whole + "\nExited with code exit status 1", ""))

    def test_whole_output_unreadable(self) -> None:
        """If the whole output cannot be read, the log holds the truncated output."""
        log, stderr = self.job_log()
        self.assertEqual(log, "x\r\nexit 1\r\n\nExited with code exit status 1")
        self.assertIn("examining only the last 11 characters", stderr)
        self.assertIn("the whole output cannot be read", stderr)

    def test_whole_output_mismatched(self) -> None:
        """If the whole output does not end with the truncated output, the log holds the latter."""
        self.server.urls[self.raw] = ""
        log, stderr = self.job_log()
        self.assertEqual(log, "x\r\nexit 1\r\n\nExited with code exit status 1")
        self.assertIn(f"{self.raw} does not end with them", stderr)

    def test_untruncated_output(self) -> None:
        """For an output that CircleCI did not truncate, this does not read the whole output."""
        self.server.urls["https://logs/out-5"][0]["truncated"] = False
        self.assertEqual(self.job_log()[1], "")
        self.assertNotIn(f"GET {self.raw}", self.server.http_requests)


class HeadTest(unittest.TestCase):
    """Tests for request_util.head, against a server that the test starts on this machine."""

    def test_redirect(self) -> None:
        """A redirect of a HEAD request is followed with a HEAD request."""
        # The requests that the server received, such as "HEAD /old".
        requests: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            """Redirects /old to /new, serves every other path, and records each request."""

            def do_HEAD(self) -> None:
                """Respond to a HEAD request."""
                requests.append(f"HEAD {self.path}")
                if self.path == "/old":
                    self.send_response(302)
                    self.send_header("Location", "/new")
                else:
                    self.send_response(200)
                self.end_headers()

            def do_GET(self) -> None:
                """Respond to a GET request."""
                requests.append(f"GET {self.path}")
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # ruff: ignore[builtin-argument-shadowing]
                """Log nothing."""

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        # The cleanups run in the reverse order.
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        with mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}):
            request_util.head(f"http://127.0.0.1:{server.server_port}/old")
        self.assertEqual(requests, ["HEAD /old", "HEAD /new"])


###########################################################################
### Prefetcher
###


class PrefetcherTest(unittest.TestCase):
    """Tests for Prefetcher."""

    def setUp(self) -> None:
        """Create a Prefetcher, and a function that records its calls."""
        self.prefetcher = rerun_failed_ci.Prefetcher()
        self.addCleanup(self.prefetcher.close)
        self.calls: list[int] = []

    def double(self, n: int) -> int:
        """Record a call, and return twice n, or raise ValueError if n is negative.

        Returns:
            Twice n.
        """
        self.calls.append(n)
        if n < 0:
            raise ValueError(n)
        return 2 * n

    def test_prefetch(self) -> None:
        """A prefetched result serves the first call, and only the first."""
        p = self.prefetcher
        p.prefetch(self.double, 1)
        p.prefetch(self.double, 1)
        self.assertEqual(p.call(self.double, 1), 2)
        self.assertEqual(self.calls, [1])
        self.assertEqual(p.call(self.double, 1), 2)
        self.assertEqual(self.calls, [1, 1])
        # A call that was not prefetched calls the function.
        self.assertEqual(p.call(self.double, 3), 6)
        self.assertEqual(self.calls, [1, 1, 3])

    def test_exception(self) -> None:
        """A prefetched call that raises an exception makes call raise it."""
        self.prefetcher.prefetch(self.double, -1)
        with self.assertRaises(ValueError):
            self.prefetcher.call(self.double, -1)
        self.assertEqual(self.calls, [-1])

    def test_concurrent(self) -> None:
        """Prefetched calls run at the same time."""
        # Each call waits until every call has started.
        barrier = threading.Barrier(3, timeout=10)

        def wait(n: int) -> int:
            barrier.wait()
            return n

        for n in range(3):
            self.prefetcher.prefetch(wait, n)
        self.assertEqual([self.prefetcher.call(wait, n) for n in range(3)], [0, 1, 2])


class GhaLogFailedTest(unittest.TestCase):
    """Tests for gha_log_failed's use of the log cache of `gh`."""

    class SignalingLock:
        """A lock that tells a test when a thread starts to wait for it."""

        def __init__(self, test: GhaLogFailedTest) -> None:
            """Create a lock that calls test.arrive() when a thread starts to wait for it."""
            self.lock = threading.Lock()
            self.test = test

        def __enter__(self) -> None:
            """Acquire the lock, and call test.arrive() first if another thread holds it."""
            if not self.lock.acquire(blocking=False):
                self.test.arrive()
                self.lock.acquire()

        def __exit__(self, *args: object) -> None:
            """Release the lock."""
            self.lock.release()

    class SignalingLocks:
        """A stand-in for GHA_LOG_DOWNLOAD_LOCKS, in which each lock is a SignalingLock."""

        def __init__(self, test: GhaLogFailedTest) -> None:
            """Create a SignalingLocks that holds no lock, whose locks call test.arrive()."""
            self.locks: dict[Any, GhaLogFailedTest.SignalingLock] = {}
            self.test = test

        def setdefault(self, key: Any, default: Any) -> GhaLogFailedTest.SignalingLock:  # ruff: ignore[unused-method-argument]
            """Return the lock for `key`, storing a fresh SignalingLock if there is none.

            Returns:
                The lock for `key`; never `default`.
            """
            return self.locks.setdefault(key, GhaLogFailedTest.SignalingLock(self.test))

    def setUp(self) -> None:
        """Replace `gh` by a fake that caches the logs of one run as `gh` does."""
        self.lock = threading.Lock()
        # "writing" while the fake `gh` writes the run's logs into its cache, "cached"
        # after it has written them, and None before it starts writing them.
        self.cache_state: str | None = None
        # Each call of the fake `gh` that reads the cached logs waits at the barrier, if it
        # is not None.
        self.barrier: threading.Barrier | None = None
        # The fake `gh` writes the cache until this many other calls of gha_log_failed have
        # arrived, by reading the cache or by starting to wait for the lock.
        self.callers_to_await = 0
        self.arrivals = 0
        self.arrived = threading.Condition()
        for patcher in (
            mock.patch.object(request_util, "run", self.gh),
            mock.patch.object(rerun_failed_ci, "GHA_CACHED_LOGS", set()),
            mock.patch.object(rerun_failed_ci, "GHA_LOG_RETRY_WAIT", 0),
            mock.patch.object(rerun_failed_ci, "GHA_LOG_DOWNLOAD_LOCKS", self.SignalingLocks(self)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def arrive(self) -> None:
        """Record that a call of gha_log_failed has read the cache or waits for the lock."""
        with self.arrived:
            self.arrivals += 1
            self.arrived.notify_all()

    @staticmethod
    def log(job: int | str) -> str:
        """Return the log that the fake `gh` prints for job `job`.

        Returns:
            Two lines of a log.
        """
        return f"job {job}\tbuild\tline 1\njob {job}\tbuild\tline 2\n"

    def gh(self, cmd: list[str]) -> str:
        """Run `cmd`, a `gh run view` command, as `gh` does, but with a fake log.

        Like `gh`, the fake writes the run's logs into its cache in place, so a command
        that reads them while another command writes them reads only part of them.

        Returns:
            The log of the job that `cmd` names, or only its first line if the fake reads
            a partial cache entry.
        """
        log = self.log(cmd[cmd.index("--job") + 1])
        with self.lock:
            state = self.cache_state
            if state is None:
                self.cache_state = "writing"
        if state is None:
            with self.arrived:
                self.assertTrue(
                    self.arrived.wait_for(
                        lambda: self.arrivals >= self.callers_to_await, timeout=10
                    )
                )
            with self.lock:
                self.cache_state = "cached"
            return log
        if state == "writing":
            self.arrive()
            return log.splitlines(keepends=True)[0]
        if self.barrier is not None:
            self.barrier.wait()
        return log

    def logs(self, jobs: list[int]) -> list[str]:
        """Return the output of gha_log_failed for each of `jobs`, called concurrently.

        If no call has cached the logs, the call that caches them writes them until every
        other call reads them or waits to read them.

        Returns:
            The outputs, in the order of `jobs`.
        """
        self.callers_to_await = len(jobs) - 1
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            return list(
                pool.map(lambda job: rerun_failed_ci.gha_log_failed("org/repo", 7, job).text, jobs)
            )

    def test_concurrent_download(self) -> None:
        """Commands that start before `gh` caches the logs read every line of them."""
        self.assertEqual(self.logs([1, 2, 3]), [self.log(job) for job in [1, 2, 3]])

    def test_concurrent_after_wait(self) -> None:
        """Commands that wait while `gh` caches the logs then run at the same time."""
        # Each call that reads the cached logs waits until the other two have started.
        self.barrier = threading.Barrier(3, timeout=10)
        self.assertEqual(self.logs([1, 2, 3, 4]), [self.log(job) for job in [1, 2, 3, 4]])

    def test_concurrent_after_download(self) -> None:
        """Commands that read logs that `gh` has already cached run at the same time."""
        rerun_failed_ci.gha_log_failed("org/repo", 7, 1)
        # Each call of the fake `gh` waits until every call has started.
        self.barrier = threading.Barrier(3, timeout=10)
        self.assertEqual(self.logs([1, 2, 3]), [self.log(job) for job in [1, 2, 3]])

    def cache_file(self) -> Path:
        """Return the file in which a fake cache directory of `gh` holds the logs of run 7.

        The file does not exist.  Run 7's attempt 2 started at 1796521873 seconds since the
        epoch.  While the test runs, XDG_CACHE_HOME names the fake cache directory.

        Returns:
            The file.
        """
        cache_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, cache_dir)
        patcher = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache_dir)})
        patcher.start()
        self.addCleanup(patcher.stop)
        cache_file = cache_dir / "gh" / "run-log-7-1796521873.zip"
        cache_file.parent.mkdir()
        return cache_file

    def gh_api(self, path: str) -> dict[str, Any]:
        """Serve `path`, a GitHub API request for attempt 2 of run 7 or for job 1.

        Job 1 failed.  It has one step, which failed.

        Returns:
            The attempt, as a dict with keys "run_started_at" and "created_at", or the job,
            as a dict with keys "conclusion" and "steps".
        """
        if path == "repos/org/repo/actions/jobs/1":
            second = "2026-12-06T01:51:20Z"
            step = {"name": "build", "conclusion": "failure"}
            return {
                "conclusion": "failure",
                "steps": [{**step, "started_at": second, "completed_at": second}],
            }
        self.assertEqual(path, "repos/org/repo/actions/runs/7/attempts/2")
        return {"run_started_at": "2026-12-06T01:51:13Z", "created_at": None}

    def test_failed_download(self) -> None:
        """A command that stops while `gh` writes the logs leaves no partial cache file."""
        cache_file = self.cache_file()
        # The number of times that the fake `gh` has started to download the logs.
        downloads = []
        # The whole log of job 1, as the GitHub API serves it.
        log_lines = ["2026-12-06T01:51:20.1Z line 1", "2026-12-06T01:51:20.2Z line 2"]

        def gh(cmd: list[str]) -> str:
            """Run `cmd`, a `gh` command, as `gh` does, but with a fake log.

            The first download of the logs writes part of the cache file and stops, as
            request_util.run stops a command that runs too long.

            Returns:
                The log of the job that `cmd` names.

            Raises:
                subprocess.TimeoutExpired: if this writes part of the cache file and stops.
                subprocess.CalledProcessError: if the cache file is partial.
            """
            if cmd[:2] == ["gh", "api"]:
                self.assertEqual(cmd[-1], "repos/org/repo/actions/jobs/1/logs")
                return "".join(f"{line}\n" for line in log_lines)
            if not cache_file.exists():
                downloads.append(cmd)
                cache_file.write_text("partial")
                if len(downloads) == 1:
                    raise subprocess.TimeoutExpired(cmd, 300)
                cache_file.write_text("complete")
            if cache_file.read_text() == "partial":
                stderr = "failed to get run log: zip: not a valid zip file"
                raise subprocess.CalledProcessError(1, cmd, "", stderr)
            return self.log(cmd[cmd.index("--job") + 1])

        with (
            mock.patch.object(request_util, "run", gh),
            mock.patch.object(request_util, "gh_api", self.gh_api),
        ):
            # The GitHub API serves the log of the job's failed step.
            self.assertEqual(
                rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text,
                "".join(f"1\tbuild\t{line}\n" for line in log_lines),
            )
            self.assertFalse(cache_file.exists())
            self.assertEqual(rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text, self.log(1))

    def test_partial_cache_file(self) -> None:
        """A command that reads a partial cache file removes it."""
        cache_file = self.cache_file()
        cache_file.write_text("partial")
        stderr = "failed to get run log: zip: not a valid zip file"
        error = subprocess.CalledProcessError(1, ["gh"], "", stderr)
        with (
            mock.patch.object(request_util, "run", side_effect=error),
            mock.patch.object(request_util, "gh_api", self.gh_api),
        ):
            self.assertEqual(rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text, "")
        self.assertFalse(cache_file.exists())

    def test_failure_keeps_cache_file(self) -> None:
        """A command that fails for another reason does not remove the cache file."""
        cache_file = self.cache_file()
        cache_file.write_text("complete")
        error = subprocess.CalledProcessError(1, ["gh"], "", "log not found")
        with (
            mock.patch.object(request_util, "run", side_effect=error),
            mock.patch.object(request_util, "gh_api", self.gh_api),
        ):
            self.assertEqual(rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text, "")
        self.assertTrue(cache_file.exists())

    def test_empty_output(self) -> None:
        """If `gh run view` succeeds but prints nothing, the GitHub API serves the log."""
        log_line = "2026-12-06T01:51:20.1Z line 1"

        def gh(cmd: list[str]) -> str:
            """Run `cmd`, a `gh` command, but `gh run view` prints only `view_output`.

            Returns:
                The output of `cmd`.
            """
            return f"{log_line}\n" if cmd[:2] == ["gh", "api"] else view_output

        for view_output in ("", "\n"):
            with (
                self.subTest(view_output=view_output),
                mock.patch.object(request_util, "run", gh),
                mock.patch.object(request_util, "gh_api", self.gh_api),
            ):
                self.assertEqual(
                    rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text,
                    f"1\tbuild\t{log_line}\n",
                )

    def test_no_failed_step(self) -> None:
        """The whole log of a job that has no failed step is not requested."""
        step = {
            "name": "build",
            "conclusion": "cancelled",
            "started_at": "2026-12-06T01:51:20Z",
            "completed_at": "2026-12-06T01:51:20Z",
        }
        with (
            mock.patch.object(request_util, "run", return_value="") as run,
            mock.patch.object(
                request_util, "gh_api", return_value={"conclusion": "failure", "steps": [step]}
            ),
        ):
            self.assertEqual(rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text, "")
        self.assertEqual([call.args[0][:3] for call in run.mock_calls], [["gh", "run", "view"]])

    def test_null_step_times(self) -> None:
        """A failed step whose start or completion time is null does not cause a crash."""
        first, second = "2026-12-06T01:51:20", "2026-12-06T01:51:21"
        log_lines = [f"{first}.1Z line 1", f"{second}.1Z line 2"]
        for started, completed, expected_lines in (
            # A step that has not completed extends to the end of the log.
            (f"{second}Z", None, log_lines[1:]),
            # A step that never started wrote nothing.
            (None, f"{second}Z", []),
            (None, None, []),
        ):
            step = {
                "name": "build",
                "conclusion": "failure",
                "started_at": started,
                "completed_at": completed,
            }
            job = {"conclusion": "failure", "steps": [step]}
            with (
                self.subTest(started=started, completed=completed),
                mock.patch.object(
                    request_util, "run", return_value="".join(f"{line}\n" for line in log_lines)
                ),
                mock.patch.object(request_util, "gh_api", return_value=job),
            ):
                self.assertEqual(
                    rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2, completed=False).text,
                    "".join(f"1\tbuild\t{line}\n" for line in expected_lines),
                )

    def unserved_log(self, api_errors: list[str | Exception]) -> tuple[Any, list[float]]:
        """Return the output of gha_log_failed for job 1, whose log `gh run view` cannot read.

        Args:
            api_errors: the failure of each of the first requests to the GitHub API for the
                job's log:  the error output of `gh`, or an exception that request_util.run
                raises.  Each later request serves the log.

        Returns:
            The output, and the number of seconds of each wait.
        """
        errors = iter(api_errors)

        def gh(cmd: list[str]) -> str:
            """Run `cmd`, a `gh` command, with a fake log.

            If `api_errors` gives an exception for the request, this raises the exception.

            Returns:
                The log.

            Raises:
                subprocess.CalledProcessError: if the log is not served.
            """
            error = "log not found" if cmd[:3] == ["gh", "run", "view"] else next(errors, None)
            if isinstance(error, Exception):
                raise error
            if error is not None:
                raise subprocess.CalledProcessError(1, cmd, "", error)
            return "2026-12-06T01:51:20.1Z line 1\n"

        with (
            mock.patch.object(request_util, "run", gh),
            mock.patch.object(request_util, "gh_api", self.gh_api),
            mock.patch.object(rerun_failed_ci.time, "sleep") as sleep,
        ):
            log = rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2)
        return log, [call.args[0] for call in sleep.mock_calls]

    def test_retry(self) -> None:
        """A request to the GitHub API that fails is retried once, after a wait."""
        for error in (
            "gh: Bad Gateway (HTTP 502)",
            # The report of `gh` that it could not resolve the host name.
            "error connecting to api.github.com\ncheck your internet connection",
        ):
            with self.subTest(error=error):
                log, waits = self.unserved_log([error])
                self.assertEqual(log.text, "1\tbuild\t2026-12-06T01:51:20.1Z line 1\n")
                self.assertIsNone(log.unread_reason)
                self.assertEqual(waits, [rerun_failed_ci.GHA_LOG_RETRY_WAIT])

    def test_retry_fails(self) -> None:
        """If the retry fails too, the reason gives the error of each command."""
        log, waits = self.unserved_log(["gh: Bad Gateway (HTTP 502)", "connection\nreset"])
        self.assertEqual(log.text, "")
        self.assertEqual(
            log.unread_reason, "gh run view: log not found; GitHub API: connection reset"
        )
        self.assertEqual(waits, [rerun_failed_ci.GHA_LOG_RETRY_WAIT])

    def test_gh_lacks_option(self) -> None:
        """If `gh` rejects --allow-escape-sequences, it is run without that option, at once."""
        # What `gh` 2.96.0 prints begins with these lines.
        error = "unknown flag: --allow-escape-sequences\n\nUsage:  gh api <endpoint> [flags]\n"
        log, waits = self.unserved_log([error])
        self.assertEqual(log.text, "1\tbuild\t2026-12-06T01:51:20.1Z line 1\n")
        self.assertIsNone(log.unread_reason)
        self.assertEqual(waits, [])

    def test_no_retry(self) -> None:
        """A request is not retried if its error would recur or if it timed out."""
        for error in (
            "gh: Not Found (HTTP 404)",
            "gh: Server Error (HTTP 410)",
            "gh: HTTP 404",
            "gh: Bad credentials (HTTP 401)",
            "gh: Resource not accessible by integration (HTTP 403)",
            subprocess.TimeoutExpired(["gh", "api"], 300),
            ValueError("Expecting value: line 1 column 1 (char 0)"),
        ):
            with self.subTest(error=error):
                log, waits = self.unserved_log([error])
                self.assertEqual(
                    log.unread_reason, f"gh run view: log not found; GitHub API: {error}"
                )
                self.assertEqual(waits, [])

    def test_empty_reason(self) -> None:
        """If no command fails but none serves a log, the reason says so."""
        with (
            mock.patch.object(request_util, "run", return_value=""),
            mock.patch.object(
                request_util, "gh_api", return_value={"conclusion": "failure", "steps": []}
            ),
        ):
            log = rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2)
        self.assertEqual(
            log,
            ("", "gh run view: no output; GitHub API: no output of a failed step"),
        )

    def test_step_without_times(self) -> None:
        """A failed step that lacks a start time is omitted, as is a null list of steps."""
        log_line = "2026-12-06T01:51:20.1Z line 1"
        second = "2026-12-06T01:51:20Z"
        build = {
            "name": "build",
            "conclusion": "failure",
            "started_at": second,
            "completed_at": second,
        }
        build_log = f"1\tbuild\t{log_line}\n"

        def gh(cmd: list[str]) -> str:
            """Run `cmd`, a `gh` command, but `gh run view` prints nothing.

            Returns:
                The output of `cmd`.
            """
            return f"{log_line}\n" if cmd[:2] == ["gh", "api"] else ""

        for steps, expected in [
            (None, ""),
            ([{**build, "started_at": None}], ""),
            ([{**build, "completed_at": None}], build_log),
            ([{**build, "name": "lost", "started_at": None}, build], build_log),
        ]:
            job = {"conclusion": "failure", "steps": steps}
            with (
                self.subTest(steps=steps),
                mock.patch.object(request_util, "run", gh),
                mock.patch.object(request_util, "gh_api", return_value=job),
            ):
                self.assertEqual(rerun_failed_ci.gha_log_failed("org/repo", 7, 1, 2).text, expected)


###########################################################################
### --classify
###


class ClassifyTest(unittest.TestCase):
    """Tests for --classify.

    Most of the tests call main() with a fake server; test_standard_input and test_errors
    run the script.
    """

    def classify(self, log: str, existing: tuple[str, ...] = ()) -> tuple[int, str]:
        """Run rerun-failed-ci --classify on a log containing the given text.

        Args:
            log: the text of a log.
            existing: the URLs that serve a file; no other URL serves one.

        Returns:
            The exit status, and the output after the file name.
        """
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(log + "\n")
        self.addCleanup(Path(f.name).unlink)
        server = FakeServer()
        server.urls = dict.fromkeys(existing, "")
        rerun_failed_ci.head_status.cache_clear()
        output = io.StringIO()
        with (
            mock.patch.object(request_util, "head", server.head),
            mock.patch.object(sys, "argv", ["rerun-failed-ci", "--classify", f.name]),
            contextlib.redirect_stdout(output),
        ):
            status = rerun_failed_ci.main()
        return status, output.getvalue().removeprefix(f"{f.name}: ").rstrip("\n")

    def classify_transience(self, log: str, existing: tuple[str, ...] = ()) -> tuple[int, str]:
        """Run rerun-failed-ci --classify as classify does, but omit what Gradle reports.

        A test of whether a failure is transient uses this procedure, so that the test does
        not depend on the part of the output that says which Gradle task failed.

        Args:
            log: the text of a log.
            existing: the URLs that serve a file; no other URL serves one.

        Returns:
            The exit status, and the output after the file name without the part that
            GRADLE_PART_RE matches, or the empty string if that leaves only "not
            transient".
        """
        status, output = self.classify(log, existing)
        output = GRADLE_PART_RE.sub("", output)
        return status, "" if output == "not transient" else output

    def test_first_test_failure(self) -> None:
        """A log of a failed Gradle test yields the first test that failed, on its own line."""
        log = (
            "ATest > t() FAILED\n    java.lang.AssertionError: expected 1\n"
            "        at ATest.t(ATest.java:3)\n"
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        self.assertEqual(
            self.classify(log),
            (
                1,
                (
                    "not transient; Gradle task :test failed: There were failing tests.;"
                    " failed tests: ATest.t\n"
                    "    first test failure: ATest > t(): java.lang.AssertionError: expected 1"
                ),
            ),
        )

    def test_first_failure_of_another_test_class(self) -> None:
        """A log of failed Gradle tests of two classes yields the first failure of each class."""
        log = (
            "ATest > t() FAILED\n    a1\nATest > u() FAILED\n    a2\n"
            "BTest > t() FAILED\n    b1\n"
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        self.assertEqual(
            self.classify(log),
            (
                1,
                (
                    "not transient; Gradle task :test failed: There were failing tests.;"
                    " failed tests: ATest.t, ATest.u, BTest.t\n"
                    "    first test failure: ATest > t(): a1\n"
                    "    first failure of another test class: BTest > t(): b1"
                ),
            ),
        )

    def test_gradle_failure(self) -> None:
        """A log of a failed Gradle build yields the task that failed and the first error."""
        log = (
            "* What went wrong:\nExecution failed for task ':compileJava'.\n"
            "> Compilation failed; see the compiler error output for details.\n"
            "  /src/A.java:3: error: cannot find symbol\n* Try:"
        )
        self.assertEqual(
            self.classify(log),
            (
                1,
                (
                    "not transient; error: /src/A.java:3: error: cannot find symbol; Gradle task"
                    " :compileJava failed: /src/A.java:3: error: cannot find symbol"
                ),
            ),
        )
        self.assertEqual(
            self.classify(f"The following files had format violations:\n{log}"),
            (
                1,
                (
                    "not transient; formatting check failed: The following files had format"
                    " violations; error: /src/A.java:3: error: cannot find symbol; Gradle task"
                    " :compileJava failed: /src/A.java:3: error: cannot find symbol"
                ),
            ),
        )
        # The Gradle part does not repeat the line that shows that a formatting check failed.
        self.assertEqual(
            self.classify(
                "* What went wrong:\nExecution failed for task ':spotlessJavaCheck'.\n"
                "> The following files had format violations:\n      src/A.java\n* Try:"
            ),
            (
                1,
                (
                    "not transient; formatting check failed: > The following files had format"
                    " violations; Gradle task :spotlessJavaCheck failed"
                ),
            ),
        )
        # A script that runs Gradle again after a formatting task fails, and fails at its
        # end, still yields the formatting task, even though its last build succeeded.
        self.assertEqual(
            self.classify(
                "* What went wrong:\nExecution failed for task ':spotlessKotlinGradleCheck'.\n"
                "> The following files had format violations:\n      build.gradle.kts\n"
                "* Try:\nBUILD FAILED in 21s\nBUILD SUCCESSFUL in 3m\n"
                "Here are the test failures: spotlessCheck"
            ),
            (
                1,
                (
                    "not transient; formatting check failed: > The following files had format"
                    " violations; Gradle task :spotlessKotlinGradleCheck failed"
                ),
            ),
        )
        # A task that does not check formatting is not named if a later build succeeded.
        self.assertEqual(
            self.classify(
                "The following files had format violations:\n* What went wrong:\n"
                "Execution failed for task ':compileJava'.\n* Try:\nBUILD FAILED in 21s\n"
                "BUILD SUCCESSFUL in 3m"
            ),
            (
                1,
                (
                    "not transient; formatting check failed: The following files had format"
                    " violations:"
                ),
            ),
        )

        # A task whose name contains "format" only inside a longer word, such as
        # "Information", does not check formatting.
        self.assertEqual(
            self.classify(
                "The following files had format violations:\n* What went wrong:\n"
                "Execution failed for task ':compileInformationJava'.\n* Try:\n"
                "BUILD FAILED in 21s\nBUILD SUCCESSFUL in 3m"
            ),
            (
                1,
                (
                    "not transient; formatting check failed: The following files had format"
                    " violations:"
                ),
            ),
        )
        # A line that is not the start of Gradle's description of a failure, such as
        # the output of a test that expects a build to fail, does not name a task.
        self.assertEqual(
            self.classify(
                "The following files had format violations:\n"
                "    expected: Execution failed for task ':spotlessCheck'.\n"
                "BUILD SUCCESSFUL in 3m"
            ),
            (
                1,
                (
                    "not transient; formatting check failed: The following files had format"
                    " violations:"
                ),
            ),
        )

    def test_transient(self) -> None:
        """A log that shows a transient failure yields the line that shows it."""
        for log, reason in [
            (f"BUILD FAILED\n{GRADLE_429}", GRADLE_429.lstrip()),
            (OUTAGE_LOG, OUTAGE),
            # An outage takes precedence over an earlier transient failure.
            (f"Connection reset by peer\n{OUTAGE_LOG}", OUTAGE),
            # The web page is one long line.
            (f"<!doctype html>{'<meta>' * 50}{OUTAGE}<main>", OUTAGE),
            (
                (
                    "2026-10-31T13:39:57.3265176Z fatal: unable to access"
                    " 'https://github.com/a/b/': Could not resolve host: github.com"
                ),
                (
                    "fatal: unable to access 'https://github.com/a/b/': Could not resolve host:"
                    " github.com"
                ),
            ),
            # curl could not connect to GitHub, as in a GitHub Actions job of
            # typetools/checker-framework.
            (
                (
                    "2026-12-18T19:58:03.6522777Z fatal: unable to access"
                    " 'https://github.com/a/b.git/': Failed to connect to github.com port 443"
                    " after 56 ms: Could not connect to server"
                ),
                (
                    "fatal: unable to access 'https://github.com/a/b.git/': Failed to connect"
                    " to github.com port 443 after 56 ms: Could not connect to server"
                ),
            ),
            # GitHub closed git's SSH connection, as in a CircleCI job of
            # typetools/checker-framework.
            (
                (
                    "git-clone-related: destination ../jdk does not exist; will create it.\n"
                    "Connection to github.com closed by remote host.\n"
                    "fatal: Could not read from remote repository."
                ),
                "Connection to github.com closed by remote host.",
            ),
            # GitHub closed git's SSH connection, and OpenSSH named the server's address.
            (
                (
                    "Connection closed by 140.82.112.3 port 22\n"
                    "fatal: Could not read from remote repository."
                ),
                "Connection closed by 140.82.112.3 port 22",
            ),
            (
                "\033[31mCaused by: java.net.SocketTimeoutException: Read timed out\033[0m\r",
                "Caused by: java.net.SocketTimeoutException: Read timed out",
            ),
            # An exception that has no message, whose stack trace follows its class name.
            (
                (
                    "java.net.SocketTimeoutException\n"
                    "\tat java.base/java.net.Socket.connect(Socket.java:633)"
                ),
                "java.net.SocketTimeoutException",
            ),
            # An exception that has no message, in a stack trace whose module has a version.
            (
                "java.net.SocketTimeoutException\n\tat com.foo@1.0/com.foo.Bar.baz(Bar.java:10)",
                "java.net.SocketTimeoutException",
            ),
            # An exception that has no message, in a stack trace of a Kotlin method.
            (
                "java.net.SocketTimeoutException\n\tat Foo.`connects to server`(Foo.kt:5)",
                "java.net.SocketTimeoutException",
            ),
            # An exception that has no message, which Gradle reports without a stack trace.
            (
                (
                    "    FooTest > bar FAILED\n"
                    "        java.net.UnknownHostException\n"
                    "\n"
                    "BUILD FAILED in 7m 52s"
                ),
                "java.net.UnknownHostException",
            ),
            ("We stopped hearing from agent Azure Pipelines 3.", None),
            ("The runner has received a shutdown signal.", None),
            # An HTTP error that a Python program did not handle, unlike one that only made
            # Python warn when it cleaned up the error.
            (
                (
                    "Traceback (most recent call last):\n"
                    '  File "/src/fetch.py", line 9, in <module>\n'
                    "urllib.error.HTTPError: HTTP Error 503: Service Unavailable"
                ),
                None,
            ),
            # A CircleCI step that ran longer than its time limit while `wget` waited on a
            # stalled connection, as in a CircleCI job of typetools/checker-framework.
            (
                (
                    "CI_INFO=/root/project/checker/bin-devel/.git-scripts/.plume-scripts/"
                    "set-ci-org-and-branch\n\nSIGHUP received.\n"
                    "Redirecting output to \u2018wget-log\u2019.\n\n"
                    "Too long with no output (exceeded 10m0s): context deadline exceeded"
                ),
                "Redirecting output to \u2018wget-log\u2019.",
            ),
            # Likewise, in the ASCII quotes of the C locale, to a file that is not the first,
            # in a GitHub Actions step that ran longer than its time limit.
            (
                (
                    "SIGHUP received.\nRedirecting output to 'wget-log.1'.\n"
                    "##[error]The action 'Run tests' has timed out after 30 minutes."
                ),
                "Redirecting output to 'wget-log.1'.",
            ),
            # A JVM crash, in a test's output that Gradle indents.
            (
                (
                    "    # A fatal error has been detected by the Java Runtime Environment:\n"
                    "    #\n"
                    "    #  SIGSEGV (0xb) at pc=0x000074a6b3df9d00, pid=10859,"
                    " tid=0x000074a68e3fe6c0\n"
                    "    #\n"
                    "    # JRE version: OpenJDK Runtime Environment (8.0_482-b08)"
                ),
                "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00, pid=10859, tid=0x000074a68e3fe6c0",
            ),
            # A JVM crash, in an older JVM's wording, with another task's output inside the
            # report.
            (
                (
                    "# An unexpected error has been detected by Java Runtime Environment:\n"
                    "#\n"
                    "> Task :other:compileJava\n"
                    "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00, pid=10859, tid=1234\n"
                    "#\n"
                    "# Java VM: Java HotSpot(TM) Server VM (1.6.0-b105 mixed mode)"
                ),
                "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00, pid=10859, tid=1234",
            ),
            # The diagnostics of a failed test, in the TAP output of Bats.
            (
                (
                    "ok 1 compiles\n"
                    "not ok 2 downloads the file\n"
                    "# (in test file test/download.bats, line 3)\n"
                    "#   `curl -fsSL https://example.com/x' failed\n"
                    "# curl: (56) Recv failure: Connection reset by peer"
                ),
                "# curl: (56) Recv failure: Connection reset by peer",
            ),
            # Maven Central refused to serve an artifact that it holds.  The result is
            # truncated to 200 characters.
            (
                f"{MAVEN_CENTRAL_METADATA_403}\n{MAVEN_CENTRAL_ARTIFACT_403}",
                MAVEN_CENTRAL_ARTIFACT_403[:200],
            ),
            # Maven Central refused to serve an artifact, in another wording of Maven.
            (
                (
                    "Could not transfer artifact com.example:x:pom:1.0 from/to central"
                    " (https://repo.maven.apache.org/maven2): status code: 403, reason"
                    " phrase: Forbidden (403)"
                ),
                None,
            ),
            # GitHub refused a request, as it does for a client that exceeds its rate limit.
            (
                (
                    "> Could not GET 'https://raw.githubusercontent.com/a/b/main/x.gradle'."
                    " Received status code 403 from server: Forbidden"
                ),
                None,
            ),
            (
                (
                    "java.io.IOException: Server returned HTTP response code: 403 for URL:"
                    " https://api.github.com/repos/a/b/releases"
                ),
                None,
            ),
            # GitHub refused a request of git, or of JGit (as in Gradle).
            (
                (
                    "fatal: unable to access 'https://github.com/a/b.git/': The requested URL"
                    " returned error: 403"
                ),
                None,
            ),
            (
                (
                    "> Error cloning repository https://github.com/a/b.git:"
                    " https://github.com/a/b.git: git-upload-pack not permitted on"
                    " 'https://github.com/a/b.git/'"
                ),
                None,
            ),
            # The URL has a user name.
            (
                (
                    "> Error cloning repository https://x-access-token@github.com/a/b.git:"
                    " git-upload-pack not permitted on"
                    " 'https://x-access-token@github.com/a/b.git/'"
                ),
                None,
            ),
            # A request of git that a server, such as GitHub, refused with status 429.
            ("error: RPC failed; HTTP 429 curl 22 The requested URL returned error: 429", None),
            # GitHub refused a push for a reason that recurs, but a later failure is
            # transient.
            (
                (
                    "remote: Permission to a/b.git denied to x.\n"
                    "fatal: unable to access 'https://github.com/a/b/': The requested URL"
                    " returned error: 403\n"
                    "curl: (7) Failed to connect to example.com port 443: Connection refused"
                ),
                None,
            ),
            # Likewise, for a failure that slow_typechecking_reason recognizes.
            (
                (
                    "remote: Permission to a/b.git denied to x.\n"
                    "fatal: unable to access 'https://github.com/a/b/': The requested URL"
                    " returned error: 403\n"
                    f"{SLOW_TYPECHECKING}\nerror: warnings found and -Werror specified"
                ),
                SLOW_TYPECHECKING,
            ),
            # The connection of git ended, but not right after a server refused a request.
            (
                (
                    "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403\n"
                    "Everything up-to-date\n"
                    "fatal: the remote end hung up unexpectedly"
                ),
                None,
            ),
            (
                (
                    "##[error]The job was abandoned because agent did not renew the lock."
                    "  Ensure agent is running, not sleeping, and has not lost communication"
                    " with the service."
                ),
                None,
            ),
            (
                "The job was not acquired by Runner of type hosted even after multiple attempts",
                None,
            ),
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find org.slf4j:slf4j-api:1.7.36.\n"
                    "     Searched in the following locations:\n"
                    "       - https://plugins.gradle.org/m2/org/slf4j/slf4j-api/1.7.36/"
                    "slf4j-api-1.7.36.pom"
                ),
                "> Could not find org.slf4j:slf4j-api:1.7.36.",
            ),
            # Maven Central did not serve, in either run of Gradle, an artifact that
            # `gradlew-retry` found on a mirror.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n{OPTIONS_EXISTS}\n{GRADLEW_RETRYING}\n"
                    f"{OPTIONS_NOT_FOUND}\nBUILD FAILED in 3s"
                ),
                OPTIONS_EXISTS,
            ),
            # The log ends before `gradlew-retry` runs Gradle again.
            (f"{OPTIONS_NOT_FOUND}\n{OPTIONS_EXISTS}", OPTIONS_EXISTS),
            # `gradlew-retry` found the artifact at the location where Gradle searched.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\ngradlew-retry: {OPTIONS_POM} exists.\n"
                    f"{GRADLEW_RETRYING}\n{OPTIONS_NOT_FOUND}"
                ),
                f"gradlew-retry: {OPTIONS_POM} exists.",
            ),
            # The last run of Gradle failed for a network problem.
            (
                f"error: cannot find symbol\n{GRADLEW_RETRYING}\n{GRADLE_429}",
                GRADLE_429.lstrip(),
            ),
            # The Checker Framework took long to type-check a method, on a busy CI machine.
            (
                f"{SLOW_TYPECHECKING}\nerror: warnings found and -Werror specified",
                SLOW_TYPECHECKING,
            ),
            # Likewise, under `-Anomsgtext`, which omits the message text.
            (
                (
                    "Issue301.java:9: warning: [slow.typechecking]\n1 error\n1 warning\n"
                    "error: warnings found and -Werror specified\nBUILD FAILED in 3m"
                ),
                "Issue301.java:9: warning: [slow.typechecking]",
            ),
            # Likewise, as Maven reports it, with a prefix that lists several checkers.
            (
                (
                    "[WARNING] /a/b/Foo.java:[201,13] [[nullness, allcheckers]:slow.typechecking]"
                    " typechecking took 48 seconds; consider making inferred type variables"
                    " explicit\n[ERROR] warnings found and -Werror specified\n"
                    "[ERROR] COMPILATION ERROR"
                ),
                (
                    "[WARNING] /a/b/Foo.java:[201,13] [[nullness, allcheckers]:slow.typechecking]"
                    " typechecking took 48 seconds; consider making inferred type variables"
                    " explicit"
                ),
            ),
            # A script of plume-lib/plume-scripts exited because of a GitHub API response.
            (
                (
                    "ci-info error: bad output for https://api.github.com/repos/a/b/pulls/5\n"
                    "---- start of curl output ----\n"
                    '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                    "---- end of curl output ----"
                ),
                '{"message":"API rate limit exceeded for 203.0.113.7."}',
            ),
            # A script of plume-lib/plume-scripts warned about a GitHub API response, then
            # failed because it found the branch nowhere else.
            (
                (
                    f"{SET_CI_WARNING}\n---- start of curl output ----\n"
                    '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                    "---- end of curl output ----\n"
                    "set-ci-org-and-branch: cannot determine the branch of"
                    " https://api.github.com/repos/a/b/pulls/5\n"
                    "set-ci-org-and-branch: the request may succeed if it is made again later."
                ),
                '{"message":"API rate limit exceeded for 203.0.113.7."}',
            ),
            # Likewise, after a line that names the HTTP status, which is the first line that
            # shows the transient failure.
            (
                (
                    f"{SET_CI_STATUS}\n{SET_CI_WARNING}\n---- start of curl output ----\n"
                    '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                    "---- end of curl output ----\n"
                    "set-ci-org-and-branch: cannot determine the branch of"
                    " https://api.github.com/repos/a/b/pulls/5"
                ),
                SET_CI_STATUS,
            ),
            # Likewise, after no response, when the script says that the request can succeed
            # later.
            (
                (
                    f"{SET_CI_NO_RESPONSE}\n{SET_CI_WARNING}\n---- start of curl output ----\n\n"
                    "---- end of curl output ----\n"
                    "set-ci-org-and-branch: cannot determine the branch of"
                    " https://api.github.com/repos/a/b/pulls/5\n"
                    "set-ci-org-and-branch: the request may succeed if it is made again later."
                ),
                None,
            ),
            # A script of plume-lib/plume-scripts warned about a GitHub API response, then
            # used an organization that can be wrong.
            (
                (
                    f"{SET_CI_WARNING}\n---- start of curl output ----\n"
                    '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                    "---- end of curl output ----\n"
                    "set-ci-org-and-branch: using the organization of this clone's origin"
                    " instead,\n"
                    "which is the base repository if this is a pull request from a fork.\n"
                    "fatal: Remote branch feature not found in upstream origin"
                ),
                '{"message":"API rate limit exceeded for 203.0.113.7."}',
            ),
            # A transient line follows a line that names the HTTP status, and a warning about
            # the response follows it.
            (
                (
                    f"{SET_CI_STATUS}\ncurl: (56) Recv failure: Connection reset by peer\n"
                    f"{SET_CI_WARNING}\n---- start of curl output ----\n{{}}\n"
                    "---- end of curl output ----\nBUILD FAILED in 7s"
                ),
                "curl: (56) Recv failure: Connection reset by peer",
            ),
            # Likewise, for `ci-info` under `set -o verbose`, which echoes each command that
            # `ci-info` writes for `eval`.
            (
                (
                    "echo 'ci-info warning: bad output for"
                    " https://api.github.com/repos/a/b/pulls/5';\n"
                    "ci-info warning: bad output for https://api.github.com/repos/a/b/pulls/5\n"
                    "echo '---- start of curl output ----';\n---- start of curl output ----\n"
                    """echo '{"message":"API rate limit exceeded for 203.0.113.7."}';\n"""
                    '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                    "echo '---- end of curl output ----';\n---- end of curl output ----\n"
                    "echo 'ci-info: cannot determine the branch of"
                    " https://api.github.com/repos/a/b/pulls/5';\n"
                    "ci-info: cannot determine the branch of"
                    " https://api.github.com/repos/a/b/pulls/5\n"
                    "exit 2"
                ),
                '{"message":"API rate limit exceeded for 203.0.113.7."}',
            ),
            # A transient line follows a GitHub API response that a warning precedes.
            (
                (
                    f"{SET_CI_WARNING}\n---- start of curl output ----\n{{}}\n"
                    "---- end of curl output ----\nConnection reset"
                ),
                None,
            ),
            # Likewise, in a log that ends before the end of the response.
            (f"{SET_CI_WARNING}\n---- start of curl output ----\n{{}}\nConnection reset", None),
            # The transient line follows a script that GitHub Actions echoed.
            ("##[group]Run ./gradlew build\n  shell: bash\n##[endgroup]\nConnection reset", None),
        ]:
            with self.subTest(log=log):
                self.assertEqual(self.classify(log), (0, reason or log.splitlines()[-1]))

    def test_not_transient(self) -> None:
        """A log that does not show a transient failure yields no transient failure."""
        for log in [
            "Execution failed for task ':spotlessJavaCheck'.\nBUILD FAILED in 28s",
            # A test's listing of the classes of the JDK names exceptions that no code threw.
            (
                "    Contents of remainingJdkStubFiles:\n"
                "      java.net.SocketPermission\n"
                "      java.net.SocketTimeoutException\n"
                "      java.net.UnknownHostException\n"
                "      java.net.URI\n"
                "BUILD FAILED in 7m 52s"
            ),
            # A test of the handling of an HTTP error made Python warn when it cleaned up the
            # error, after unittest's progress dots, but no test failed.
            (
                "........../usr/lib/python3.14/tempfile.py:484: ResourceWarning: Implicitly"
                " cleaning up <HTTPError 503: 'Service Unavailable'>\n"
                "  _warnings.warn(self.warn_message, ResourceWarning)\n"
                "FAILED: test-env-vars-documented.sh"
            ),
            # Python warned at shutdown, when it cleaned up an HTTP error, so the warning
            # names no Python source file.
            (
                "sys:1: ResourceWarning: Implicitly cleaning up"
                " <HTTPError 503: 'Service Unavailable'>\n"
                "FAILED: test-env-vars-documented.sh"
            ),
            # Python warned in a frozen module, whose name is not a file name.
            (
                "<frozen importlib._bootstrap>:488: DeprecationWarning: Service Unavailable\n"
                "FAILED: test-env-vars-documented.sh"
            ),
            # `-W error` turned the warning into an exception, which fails every run.
            (
                "Traceback (most recent call last):\n"
                '  File "/usr/lib/python3.14/tempfile.py", line 484, in _cleanup\n'
                "ResourceWarning: Implicitly cleaning up <HTTPError 503: 'Service Unavailable'>"
            ),
            # pytest's `filterwarnings = error` turned the warning into a test failure.
            (
                "E   pytest.PytestUnraisableExceptionWarning: Exception ignored in: <function>\n"
                "E   ResourceWarning: Implicitly cleaning up"
                " <HTTPError 503: 'Service Unavailable'>\n"
                "FAILED tests/test_fetch.py::test_503 - pytest.PytestUnraisableExceptionWarning"
            ),
            # Maven Central refused to serve metadata, which Maven reports only as a warning.
            f"{MAVEN_CENTRAL_METADATA_403}\n[ERROR] COMPILATION ERROR",
            # A PostgreSQL client could not connect, because the job never started its
            # database server.
            (
                "psql: could not connect to server: No such file or directory\n"
                "\tIs the server running locally and accepting connections on Unix domain"
                ' socket "/var/run/postgresql/.s.PGSQL.5432"?'
            ),
            # A repository other than Maven Central refused to serve an artifact.
            (
                "Could not transfer artifact com.example:x:pom:1.0 from/to private"
                " (https://maven.example.com/releases): HTTP Status: 403"
            ),
            (
                "Could not transfer artifact com.example:x:pom:1.0 from/to private"
                " (https://maven.example.com/releases): status code: 403, reason phrase:"
                " Forbidden (403)"
            ),
            (
                "   > Could not GET 'https://maven.example.com/x.pom'. Received status code"
                " 403 from server: Forbidden"
            ),
            # GitHub Packages refused a request; the usual cause is missing credentials.
            (
                "   > Could not GET 'https://maven.pkg.github.com/a/b/x.pom'. Received status"
                " code 403 from server: Forbidden"
            ),
            # A Git server other than GitHub refused a request of git, or of JGit.
            (
                "fatal: unable to access 'https://git.example.com/a/b.git/': The requested"
                " URL returned error: 403"
            ),
            (
                "Error cloning repository https://git.example.com/a/b.git:"
                " https://git.example.com/a/b.git: git-upload-pack not permitted on"
                " 'https://git.example.com/a/b.git/'"
            ),
            # GitHub refused a push or a fetch of git for a reason that recurs.
            (
                "remote: Permission to a/b.git denied to github-actions[bot].\n"
                "fatal: unable to access 'https://github.com/a/b/': The requested URL returned"
                " error: 403"
            ),
            (
                "remote: Write access to repository not granted.\n"
                "fatal: unable to access 'https://github.com/a/b/': The requested URL returned"
                " error: 403"
            ),
            (
                "remote: The 'a' organization has enabled or enforced SAML SSO. To access\n"
                "remote: this repository, you must re-authorize the OAuth Application.\n"
                "fatal: unable to access 'https://github.com/a/b.git/': The requested URL"
                " returned error: 403"
            ),
            (
                "remote: This repository was archived so it is read-only.\n"
                "fatal: unable to access 'https://github.com/a/b/': The requested URL returned"
                " error: 403"
            ),
            # A server other than GitHub refused a request, although a URL of GitHub is on
            # the line.
            (
                "fatal: unable to access 'https://git.example.com/?u=https://github.com':"
                " The requested URL returned error: 403"
            ),
            # A server that git does not name refused a request.
            "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403",
            # Likewise, with the lines that follow it when git pushes or fetches.
            (
                "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403\n"
                "send-pack: unexpected disconnect while reading sideband packet\n"
                "fatal: the remote end hung up unexpectedly\n"
                "Everything up-to-date"
            ),
            (
                "error: RPC failed; HTTP 401 curl 22 The requested URL returned error: 401\n"
                "fatal: early EOF\n"
                "fatal: fetch-pack: invalid index-pack output"
            ),
            # A status that is not an HTTP status.
            (
                "fatal: unable to access 'https://git.example.com/a/b.git/': The requested"
                " URL returned error: 5000"
            ),
            (
                "Could not GET 'https://repo.maven.apache.org/x.pom'. Received status code 404"
                " from server: Not Found"
            ),
            # Gradle searched only the Gradle Plugin Portal for an artifact, but with
            # `--continue`, it also reported a test failure.
            (
                f"{RESOLUTION_FAILED}\n"
                "   > Could not find org.slf4j:slf4j-api:1.7.36.\n"
                "     Searched in the following locations:\n"
                "       - https://plugins.gradle.org/m2/org/slf4j/slf4j-api/1.7.36/"
                "slf4j-api-1.7.36.pom\n"
                "* What went wrong:\n"
                "Execution failed for task ':other:test'.\n"
                "> There were failing tests. See the report at: file:///a/index.html"
            ),
            # Gradle searched only the Gradle Plugin Portal for an artifact, but it also did
            # not find a misspelled artifact in Maven Central.
            (
                f"{RESOLUTION_FAILED}\n"
                "   > Could not find org.slf4j:slf4j-api:1.7.36.\n"
                "     Searched in the following locations:\n"
                "       - https://plugins.gradle.org/m2/org/slf4j/slf4j-api/1.7.36/"
                f"slf4j-api-1.7.36.pom\n{GUAVA_NOT_FOUND}"
            ),
            # Gradle searched a repository other than the Gradle Plugin Portal, too.
            (
                "   > Could not find com.google.guava:guava:33.9-jre.\n"
                "     Searched in the following locations:\n"
                "       - https://repo.maven.apache.org/maven2/com/google/guava/guava/33.9-jre/"
                "guava-33.9-jre.pom\n"
                "       - https://plugins.gradle.org/m2/com/google/guava/guava/33.9-jre/"
                "guava-33.9-jre.pom\n"
                "     Required by:"
            ),
            # An artifact that `gradlew-retry` found nowhere, as for a misspelled version.
            (
                f"{GUAVA_NOT_FOUND}\n"
                "gradlew-retry: Not retrying, because no missing artifact exists at a URL that"
                " Gradle\n  reported, on the Gradle Plugin Portal, or on a mirror of Maven Central."
            ),
            # A report of `gradlew-retry` without a failure of Gradle to find an artifact.
            OPTIONS_EXISTS,
            # The last run of Gradle found the artifact that `gradlew-retry` reported, but
            # the build failed for another reason.
            (
                f"{OPTIONS_NOT_FOUND}\n{OPTIONS_EXISTS}\n{GRADLEW_RETRYING}\n"
                "error: cannot find symbol\nBUILD FAILED in 3s"
            ),
            # Likewise, after a network problem in an earlier run of Gradle.
            f"{GRADLE_429}\n{GRADLEW_RETRYING}\nerror: cannot find symbol",
            # The Checker Framework took long to type-check a method, and another warning
            # also fails a build under -Werror.
            (
                f"{SLOW_TYPECHECKING}\nwarning: [options] source value 8 is obsolete\n"
                "error: warnings found and -Werror specified"
            ),
            # The Checker Framework took long to type-check a method, without -Werror, and
            # a test failed.
            f"{SLOW_TYPECHECKING}\nFooTest > testBar() FAILED\nBUILD FAILED in 3m",
            # The last run of Gradle also did not find a misspelled artifact, which
            # `gradlew-retry` did not report.
            (
                f"{OPTIONS_NOT_FOUND}\n{GUAVA_NOT_FOUND}\n{OPTIONS_EXISTS}\n{GRADLEW_RETRYING}\n"
                f"{OPTIONS_NOT_FOUND}\n{GUAVA_NOT_FOUND}"
            ),
            # `gradlew-retry` reported a URL that Gradle did not search, for a plugin that
            # Gradle did not find in the repositories that the build names.
            (
                "   > Plugin [id: 'org.example.x', version: '1.0'] was not found in any of the"
                " following sources:\n"
                "gradlew-retry: https://plugins.gradle.org/m2/org/example/x/org.example.x.gradle"
                ".plugin/1.0/org.example.x.gradle.plugin-1.0.pom exists.\n"
                f"{GRADLEW_RETRYING}\n"
                "   > Plugin [id: 'org.example.x', version: '1.0'] was not found in any of the"
                " following sources:"
            ),
            # A job that no runner matches, as for a misspelled `runs-on` label.
            "The job has exceeded the maximum execution time while awaiting a runner for 24h0m0s",
            # A shell trace line, as from a script that looks for network errors itself.
            (
                "+ grep -q -E 'Connection (reset|refused)|Read timed out' /tmp/log\n"
                "2026-10-31T13:41:49.6228534Z ++ echo 'Connection reset'"
            ),
            # A shell comment, as `set -o verbose` prints it when a shell reads a script.
            (
                "# If environment variable GITHUB_PAT or GH_TOKEN is set when this script is\n"
                '# calls.  This can avoid "403 rate limit exceeded" failures.\n'
                '  # Retry if the log contains "Connection reset".\n'
                "#\n"
                "warning: [nullness:argument] incompatible argument\n"
                "##[error]Bash exited with code '1'."
            ),
            # A command that mentions wget's redirection, which a shell echoes under `set -o
            # verbose`.
            "echo \"Redirecting output to 'wget-log'.\" >&2\nerror: cannot find symbol",
            # A `wget` in the background that received SIGHUP when a step failed for another
            # reason and CircleCI ended the step's session.
            (
                "error: cannot find symbol\n"
                "SIGHUP received.\nRedirecting output to \u2018wget-log\u2019.\n"
                "Exited with code exit status 1"
            ),
            # A shell comment that mentions a JVM crash, outside a fatal error report.
            "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00\nerror: cannot find symbol",
            # A JVM crash that is not transient, followed by a shell comment.
            (
                "# A fatal error has been detected by the Java Runtime Environment:\n"
                "#\n"
                "#  SIGBUS (0x7) at pc=0x000074a6b3df9d00, pid=10859, tid=0x000074a68e3fe6c0\n"
                "#\n"
                "# JRE version: OpenJDK Runtime Environment (8.0_482-b08)\n"
                "#\n"
                '# Retry if the log contains "Connection reset".'
            ),
            # A shell comment that follows a TAP test, but not as the test's diagnostics.
            '1..1\nok 1 compiles\n# Retry if the log contains "Connection reset".',
            (
                "not ok 1 downloads the file\n"
                "# (in test file test/download.bats, line 3)\n"
                "make: *** [Makefile:12: test] Error 1\n"
                '# Retry if the log contains "Connection reset".'
            ),
            # A GitHub API response that a script of plume-lib/plume-scripts warned about,
            # before the failure.
            (
                f"{SET_CI_WARNING}\nauth_token is set.\n---- start of wget output ----\n"
                '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                "---- end of wget output ----\n"
                "> Task :buildSrc:compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # Likewise, after a line that names the HTTP status, and the advice that follows
            # it.
            (
                f"{SET_CI_STATUS}\n  The request was unauthenticated; setting GITHUB_PAT or"
                " GH_TOKEN raises the rate limit.\n"
                f"{SET_CI_WARNING}\n---- start of curl output ----\n"
                '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                "---- end of curl output ----\nset-ci-org-and-branch: using organization x.\n"
                "> Task :buildSrc:compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # Likewise, after a line that reports no response, and the message of `wget`.
            (
                f"{SET_CI_NO_RESPONSE}\n"
                "wget: can't connect to remote host (140.82.112.6): Connection refused\n"
                f"{SET_CI_WARNING}\n---- start of wget output ----\n\n"
                "---- end of wget output ----\n"
                "> Task :buildSrc:compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # A line that names the HTTP status, and the advice that follows it, with no
            # warning about the response, as for the branch of a CircleCI job.
            (
                f"{SET_CI_STATUS}\n  The request was unauthenticated; setting GITHUB_PAT or"
                " GH_TOKEN raises the rate limit.\n"
                "> Task :compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # The text of `set-ci-org-and-branch`, which a shell echoes under `set -o verbose`.
            (
                '            echo "${SCRIPT_NAME}: the request may succeed if it is made again'
                ' later." >&2\n> Task :compileJava FAILED\nBUILD FAILED in 7s'
            ),
            # Likewise, under `set -x`, which traces the commands that print the response.
            (
                f"++ echo '{SET_CI_WARNING}'\n{SET_CI_WARNING}\n++ '[' -n x ']'\n"
                "++ echo 'auth_token is set.'\nauth_token is set.\n"
                "++ echo '---- start of curl output ----'\n---- start of curl output ----\n"
                """++ printf '%s\\n' '{"message":"API rate limit exceeded for 203.0.113.7."}'\n"""
                '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                "++ echo '---- end of curl output ----'\n---- end of curl output ----\n"
                "> Task :buildSrc:compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # Likewise, for `ci-info` under `set -o verbose`, which echoes each command that
            # `ci-info` writes for `eval`.
            (
                "echo 'ci-info warning: bad output for https://api.github.com/repos/a/b/pulls/5';\n"
                "ci-info warning: bad output for https://api.github.com/repos/a/b/pulls/5\n"
                "echo 'auth_token is set.';\nauth_token is set.\n"
                "echo '---- start of curl output ----';\n---- start of curl output ----\n"
                """echo '{"message":"API rate limit exceeded for 203.0.113.7."}';\n"""
                '{"message":"API rate limit exceeded for 203.0.113.7."}\n'
                "echo '---- end of curl output ----';\n---- end of curl output ----\n"
                "> Task :buildSrc:compileJava FAILED\nBUILD FAILED in 7s"
            ),
            # A script that Azure Pipelines echoes before running it.
            (
                "Generating script.\nScript contents:\ngrep -q 'Connection reset' build.log\n"
                "========================== Starting Command Output ===========================\n"
                "error: cannot find symbol"
            ),
            # A script that GitHub Actions echoes before running it.
            (
                "##[group]Run ./gradlew build || grep -q 'Connection reset' build.log\n"
                "  shell: /usr/bin/bash -e {0}\n##[endgroup]\nerror: cannot find symbol"
            ),
        ]:
            with self.subTest(log=log):
                self.assertEqual(self.classify_transience(log), (1, ""))

    def test_missing_artifact_exists(self) -> None:
        """A log in which Gradle did not find artifacts that exist now is transient."""
        spotless_pom = "com/diffplug/spotless/spotless-lib/4.12.0/spotless-lib-4.12.0.pom"
        spotless_not_found = (
            "   > Could not find com.diffplug.spotless:spotless-lib:4.12.0.\n"
            "     Searched in the following locations:\n"
            f"       - https://plugins.gradle.org/m2/{spotless_pom}\n"
            f"       - https://repo.maven.apache.org/maven2/{spotless_pom}\n"
            "     Required by:"
        )
        foo_jar = "https://repo.maven.apache.org/maven2/com/example/foo/1.0/foo-1.0.jar"
        for log, existing, expected in [
            # Maven Central serves an artifact now that it did not serve to Gradle.
            (
                f"{RESOLUTION_FAILED}\n{spotless_not_found}",
                (f"https://repo.maven.apache.org/maven2/{spotless_pom}",),
                (0, f"https://repo.maven.apache.org/maven2/{spotless_pom} exists now."),
            ),
            # Likewise, for each of two artifacts.
            (
                f"{OPTIONS_NOT_FOUND}\n{spotless_not_found}\nBUILD FAILED in 7s",
                (OPTIONS_POM, f"https://plugins.gradle.org/m2/{spotless_pom}"),
                (0, f"{OPTIONS_POM} exists now."),
            ),
            # `gradlew-retry` reported one artifact, and Maven Central serves the other now.
            (
                f"{OPTIONS_NOT_FOUND}\n{spotless_not_found}\n{OPTIONS_EXISTS}",
                (f"https://repo.maven.apache.org/maven2/{spotless_pom}",),
                (0, OPTIONS_EXISTS),
            ),
            # Gradle searched only the Gradle Plugin Portal for one artifact, and Maven
            # Central serves the other now.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find org.slf4j:slf4j-api:1.7.36.\n"
                    "     Searched in the following locations:\n"
                    "       - https://plugins.gradle.org/m2/org/slf4j/slf4j-api/1.7.36/"
                    f"slf4j-api-1.7.36.pom\n{OPTIONS_NOT_FOUND}"
                ),
                (OPTIONS_POM,),
                (0, "> Could not find org.slf4j:slf4j-api:1.7.36."),
            ),
            # No location serves an artifact that Gradle did not find.
            (f"{RESOLUTION_FAILED}\n{spotless_not_found}", (), (1, "")),
            # Gradle reported no failure, as for `./gradlew dependencies`, so some other
            # command failed.
            (
                f"{spotless_not_found}\nBUILD SUCCESSFUL in 2s\nlint: 3 problems",
                (f"https://repo.maven.apache.org/maven2/{spotless_pom}",),
                (1, ""),
            ),
            # No location serves one of two artifacts that Gradle did not find, such as a
            # misspelled one.
            (f"{OPTIONS_NOT_FOUND}\n{GUAVA_NOT_FOUND}", (OPTIONS_POM,), (1, "")),
            # Gradle did not find a plugin, so the log does not show where it searched.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "   > Plugin [id: 'org.example.x', version: '1.0'] was not found in any of"
                    " the following sources:"
                ),
                (OPTIONS_POM,),
                (1, ""),
            ),
            # Gradle's description of the failure ends before "* Try:".
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "* Try:\n"
                    "> Run with --stacktrace option to get the stack trace."
                ),
                (OPTIONS_POM,),
                (0, f"{OPTIONS_POM} exists now."),
            ),
            # Gradle says that it omits a failure with an identical cause.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "> There is 1 more failure with an identical cause.\n"
                    "* Try:\n"
                    "> Run with --stacktrace option to get the stack trace."
                ),
                (OPTIONS_POM,),
                (0, f"{OPTIONS_POM} exists now."),
            ),
            # Gradle says that it omits failures with identical causes.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "> There are 2 more failures with identical causes.\n"
                    "* Try:\n"
                    "> Run with --stacktrace option to get the stack trace."
                ),
                (OPTIONS_POM,),
                (0, f"{OPTIONS_POM} exists now."),
            ),
            # Gradle lists the locations of a file of an artifact without "- ".
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find foo-1.0.jar (com.example:foo:1.0).\n"
                    "     Searched in the following locations:\n"
                    f"         {foo_jar}\n"
                    "* Try:"
                ),
                (foo_jar,),
                (0, f"{foo_jar} exists now."),
            ),
            # Likewise, but no location serves the file.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find foo-1.0.jar (com.example:foo:1.0).\n"
                    "     Searched in the following locations:\n"
                    f"         {foo_jar}"
                ),
                (),
                (1, ""),
            ),
            # Gradle did not list where it searched for one of two artifacts.
            (
                f"{RESOLUTION_FAILED}\n   > Could not find com.example:bar:1.0.\n"
                + OPTIONS_NOT_FOUND.removeprefix(f"{RESOLUTION_FAILED}\n"),
                (OPTIONS_POM,),
                (1, ""),
            ),
            # Gradle reports the failure to find an artifact under another cause.
            (
                (
                    "* What went wrong:\n"
                    "Execution failed for task ':app:compileKotlin'.\n"
                    "> Error while evaluating property 'filteredArgumentsMap' of task"
                    " ':app:compileKotlin'.\n"
                    "   > Could not resolve all files for configuration ':app:compileClasspath'.\n"
                    "      > Could not find org.plumelib:options:3.0.0.\n"
                    "        Searched in the following locations:\n"
                    f"          - {OPTIONS_POM}"
                ),
                (OPTIONS_POM,),
                (0, f"{OPTIONS_POM} exists now."),
            ),
            # Gradle did not find an artifact that exists now, and with `--continue`, it also
            # reported a test failure.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "* What went wrong:\n"
                    "Execution failed for task ':other:test'.\n"
                    "> There were failing tests. See the report at: file:///a/index.html"
                ),
                (OPTIONS_POM,),
                (1, ""),
            ),
            # Gradle also reported a cause other than an artifact that it did not find.
            (
                (
                    f"{OPTIONS_NOT_FOUND}\n"
                    "   > Could not resolve com.example:private:1.0.\n"
                    "      > Could not GET 'https://repo.example.com/com/example/private/1.0/"
                    "private-1.0.pom'. Received status code 401 from server: Unauthorized\n"
                    "* Try:\n"
                    "> Run with --stacktrace option to get the stack trace."
                ),
                (OPTIONS_POM,),
                (1, ""),
            ),
            # A location in a repository that is not public is not requested.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find com.example:foo:1.0.\n"
                    "     Searched in the following locations:\n"
                    "       - http://192.168.1.1/com/example/foo/1.0/foo-1.0.pom"
                ),
                ("http://192.168.1.1/com/example/foo/1.0/foo-1.0.pom",),
                (1, ""),
            ),
            # No version satisfies a dynamic version, although a version that a rule
            # rejected exists.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find any version that matches com.example:foo:2.+.\n"
                    "     Searched in the following locations:\n"
                    "       - https://repo.maven.apache.org/maven2/com/example/foo/"
                    "maven-metadata.xml\n"
                    "       - https://repo.maven.apache.org/maven2/com/example/foo/2.1/foo-2.1.pom"
                ),
                ("https://repo.maven.apache.org/maven2/com/example/foo/2.1/foo-2.1.pom",),
                (1, ""),
            ),
            # No version satisfies a dynamic version, although the artifact's list of
            # versions exists.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find any version that matches com.example:foo:2.+.\n"
                    "     Versions that do not match:\n"
                    "       - 1.0\n"
                    "     Searched in the following locations:\n"
                    "       - https://repo.maven.apache.org/maven2/com/example/foo/"
                    "maven-metadata.xml"
                ),
                ("https://repo.maven.apache.org/maven2/com/example/foo/maven-metadata.xml",),
                (1, ""),
            ),
            # Maven Central's snapshot repository serves a snapshot now.
            (
                PLUME_UTIL_NOT_FOUND,
                (PLUME_UTIL_METADATA,),
                (0, f"{PLUME_UTIL_METADATA} exists now."),
            ),
            # Likewise, and a line that Gradle wrote to standard output interrupts the list
            # of locations, which Gradle wrote to standard error.
            (
                PLUME_UTIL_NOT_FOUND.replace(
                    f"       - {PLUME_UTIL_METADATA}\n",
                    "\nDeprecated Gradle features were used in this build.\n"
                    f"       - {PLUME_UTIL_METADATA}\n",
                ),
                (PLUME_UTIL_METADATA,),
                (0, f"{PLUME_UTIL_METADATA} exists now."),
            ),
            # A location that is not an http or https URL is not requested.
            (
                (
                    f"{RESOLUTION_FAILED}\n"
                    "   > Could not find com.example:foo:1.0.\n"
                    "     Searched in the following locations:\n"
                    "       - file:/home/runner/.m2/repository/com/example/foo/1.0/foo-1.0.pom"
                ),
                ("file:/home/runner/.m2/repository/com/example/foo/1.0/foo-1.0.pom",),
                (1, ""),
            ),
            # An earlier run of Gradle did not find an artifact, and the last run failed for
            # another reason.
            (
                f"{OPTIONS_NOT_FOUND}\n{GRADLEW_RETRYING}\nerror: cannot find symbol",
                (OPTIONS_POM,),
                (1, ""),
            ),
        ]:
            with self.subTest(log=log, existing=existing):
                self.assertEqual(self.classify_transience(log, existing), expected)

    def test_missing_snapshot(self) -> None:
        """A log yields each snapshot that Maven Central's snapshot repository lacks."""
        interrupted = PLUME_UTIL_NOT_FOUND.replace(
            f"       - {PLUME_UTIL_METADATA}\n",
            "\nDeprecated Gradle features were used in this build.\n"
            f"       - {PLUME_UTIL_METADATA}\n",
        )
        for log, missing in [
            (PLUME_UTIL_NOT_FOUND, True),
            (interrupted, True),
            # Each of two builds did not find the snapshot.
            (f"{PLUME_UTIL_NOT_FOUND}\n{PLUME_UTIL_NOT_FOUND}", True),
            # A later build, of another project, succeeded.
            (f"{PLUME_UTIL_NOT_FOUND}\nBUILD FAILED in 6s\nBUILD SUCCESSFUL in 43s", True),
            # A release, rather than a snapshot, is missing.
            (OPTIONS_NOT_FOUND, False),
            # Gradle searched for the snapshot only in repositories that are not requested.
            (
                PLUME_UTIL_NOT_FOUND.replace(
                    "https://central.sonatype.com/", "https://repo.example.com/"
                ),
                False,
            ),
        ]:
            with self.subTest(log=log):
                status, output = self.classify(log)
                self.assertEqual(status, 1)
                self.assertEqual(output.count(PLUME_UTIL_MISSING), 1 if missing else 0, output)

    def test_missing_snapshot_unknown(self) -> None:
        """No line says that a snapshot is missing if the server's answer does not show that."""
        lines = PLUME_UTIL_NOT_FOUND.splitlines()
        for error, expected in [
            (404, ("org.plumelib:plume-util:2.1.0-SNAPSHOT",)),
            (429, ()),
            (503, ()),
            (None, ()),
        ]:
            with self.subTest(error=error):
                rerun_failed_ci.head_status.cache_clear()
                response = (
                    TimeoutError("timed out")
                    if error is None
                    else urllib.error.HTTPError(PLUME_UTIL_METADATA, error, "", Message(), None)
                )
                with mock.patch.object(request_util, "head", side_effect=response):
                    self.assertEqual(rerun_failed_ci.missing_snapshots(lines), expected)

    def test_missing_snapshot_unreachable(self) -> None:
        """A server that cannot be reached is asked once about a snapshot, not once per failure."""
        lines = "\n".join([PLUME_UTIL_NOT_FOUND] * 3).splitlines()
        rerun_failed_ci.head_status.cache_clear()
        requested: list[str] = []

        def head(url: str) -> None:
            requested.append(url)
            message = "timed out"
            raise TimeoutError(message)

        with mock.patch.object(request_util, "head", head):
            self.assertEqual(rerun_failed_ci.missing_snapshots(lines), ())
        self.assertEqual(requested, [PLUME_UTIL_METADATA])

    def test_missing_plugin_exists(self) -> None:
        """A log in which Gradle did not find a plugin that exists now is transient."""
        plugin_pom = (
            "https://plugins.gradle.org/m2/org/example/x/org.example.x.gradle.plugin/1.0/"
            "org.example.x.gradle.plugin-1.0.pom"
        )
        # Gradle's report that it did not find the plugin at plugin_pom, as in a log of a
        # Checker Framework CI job, without the repository list that ends it.
        plugin_not_found_start = (
            "* Where:\n"
            "Settings file '/tmp/x/settings.gradle.kts' line: 23\n"
            "\n"
            "* What went wrong:\n"
            "Plugin [id: 'org.example.x', version: '1.0'] was not found in any of the"
            " following sources:\n"
            "\n"
            "- Gradle Core Plugins (plugin is not in 'org.gradle' namespace)\n"
            "- Included Builds (No included builds contain this plugin)\n"
            "- Plugin Repositories (could not resolve plugin artifact"
            " 'org.example.x:org.example.x.gradle.plugin:1.0')\n"
            "  Searched in the following repositories:\n"
            "    MavenRepo\n"
        )
        # The end of a report of a failed run of Gradle.
        gradle_end = (
            "\n* Try:\n> Run with --stacktrace option to get the stack trace.\n\nBUILD FAILED in 6s"
        )
        plugin_not_found = (
            f"{plugin_not_found_start}    Gradle Central Plugin Repository\n{gradle_end}"
        )
        for log, existing, expected in [
            # The Gradle Plugin Portal serves a plugin now that it did not serve to Gradle.
            (plugin_not_found, (plugin_pom,), (0, f"{plugin_pom} exists now.")),
            # Likewise, in each of several runs of Gradle, as for several projects.
            (
                f"{plugin_not_found}\n+ sleep 60\n{plugin_not_found}",
                (plugin_pom,),
                (0, f"{plugin_pom} exists now."),
            ),
            # Likewise, with the stack trace that Gradle prints under --stacktrace, which
            # repeats the report that Gradle did not find the plugin.
            (
                plugin_not_found.replace(
                    "BUILD FAILED",
                    "* Exception is:\n"
                    "org.gradle.api.plugins.UnknownPluginException: Plugin [id:"
                    " 'org.example.x', version: '1.0'] was not found in any of the"
                    " following sources:\n"
                    "\tat org.gradle.plugin.use.internal.DefaultPluginRequestApplicator"
                    ".resolvePluginRequest(DefaultPluginRequestApplicator.java:222)\n"
                    "\nBUILD FAILED",
                ),
                (plugin_pom,),
                (0, f"{plugin_pom} exists now."),
            ),
            # `gradlew-retry` reported that the Gradle Plugin Portal serves the plugin,
            # which the portal no longer does.
            (
                (
                    f"{plugin_not_found}\ngradlew-retry: {plugin_pom} exists.\n"
                    f"{GRADLEW_RETRYING}\n{plugin_not_found}"
                ),
                (),
                (0, f"gradlew-retry: {plugin_pom} exists."),
            ),
            # The Gradle Plugin Portal serves a plugin, and Maven Central serves an artifact.
            (
                f"{plugin_not_found}\n{OPTIONS_NOT_FOUND}",
                (plugin_pom, OPTIONS_POM),
                (0, f"{plugin_pom} exists now."),
            ),
            # The Gradle Plugin Portal does not serve the plugin, as for a misspelled one.
            (plugin_not_found, (), (1, "")),
            # The Gradle Plugin Portal serves the plugin, but no location serves an
            # artifact.
            (f"{plugin_not_found}\n{OPTIONS_NOT_FOUND}", (plugin_pom,), (1, "")),
            # Gradle did not search the Gradle Plugin Portal for the plugin.
            (f"{plugin_not_found_start}{gradle_end}", (plugin_pom,), (1, "")),
            # Gradle reported another cause of the failure.
            (
                plugin_not_found.replace(
                    "    Gradle Central Plugin Repository\n",
                    "    Gradle Central Plugin Repository\n> Some other problem.\n",
                ),
                (plugin_pom,),
                (1, ""),
            ),
            # Gradle reported another plugin under another cause, without its repositories.
            (
                (
                    f"{plugin_not_found}\n"
                    "* What went wrong:\n"
                    "An exception occurred applying plugin request [id: 'org.example.y']\n"
                    "   > Plugin [id: 'org.example.y', version: '1.0'] was not found in any"
                    " of the following sources:"
                ),
                (plugin_pom,),
                (1, ""),
            ),
            # Gradle reported a plugin, without its repositories, in its report of an
            # artifact that Maven Central serves.
            (
                (
                    f"{plugin_not_found}\n{OPTIONS_NOT_FOUND}\n"
                    "     Plugin [id: 'org.example.y', version: '1.0'] was not found in any"
                    " of the following sources:"
                ),
                (plugin_pom, OPTIONS_POM),
                (1, ""),
            ),
        ]:
            with self.subTest(log=log, existing=existing):
                self.assertEqual(self.classify_transience(log, existing), expected)

    def test_maven_missing_artifact_exists(self) -> None:
        """A log in which Maven did not find artifacts that exist now is transient."""
        foo_jar = "https://repo.maven.apache.org/maven2/com/example/foo/1.0/foo-1.0.jar"
        bar_jar = "https://repo.maven.apache.org/maven2/com/example/bar/1.0/bar-1.0.jar"
        foo_sources_jar = (
            "https://repo.maven.apache.org/maven2/com/example/foo/1.0/foo-1.0-sources.jar"
        )
        foo_not_found = (
            f"{MAVEN_BUILD_FAILURE}\n"
            "[ERROR] Failed to execute goal on project app: Could not resolve dependencies for"
            " project com.example:app:jar:1.0: The following artifacts could not be resolved:"
            " com.example:foo:jar:1.0 (absent): Could not find artifact com.example:foo:jar:1.0"
            " in central (https://repo.maven.apache.org/maven2) -> [Help 1]\n"
            "[ERROR] \n"
            "[ERROR] Re-run Maven using the '-X' switch to enable verbose output"
        )
        # Maven gives the reason for only the first artifact that it lists.
        foo_bar_not_found = foo_not_found.replace(
            "com.example:foo:jar:1.0 (absent):",
            "com.example:foo:jar:1.0 (absent), com.example:bar:jar:1.0 (absent):",
        )
        # Maven 3.9.7 and later name each dependency that they did not resolve, and give
        # its cause on the next line.
        dependencies_not_found = (
            f"{MAVEN_BUILD_FAILURE}\n"
            "[ERROR] Failed to execute goal on project app: Could not resolve dependencies for"
            " project com.example:app:jar:1.0\n"
            "[ERROR] dependency: com.example:foo:jar:1.0 (compile)\n"
            "[ERROR] \tCould not find artifact com.example:foo:jar:1.0 in central"
            " (https://repo.maven.apache.org/maven2)\n"
            "[ERROR] dependency: com.example:bar:jar:1.0 (test)\n"
            "[ERROR] \tCould not find artifact com.example:bar:jar:1.0 in central"
            " (https://repo.maven.apache.org/maven2)\n"
            "[ERROR] -> [Help 1]\n"
            "[ERROR] \n"
            "[ERROR] To see the full stack trace of the errors, re-run Maven with the -e switch."
        )
        # The cause of the first dependency in dependencies_not_found.
        foo_cause = (
            "[ERROR] \tCould not find artifact com.example:foo:jar:1.0 in central"
            " (https://repo.maven.apache.org/maven2)\n"
        )
        # Gradle's report of a failure of a run after the run of Maven.
        gradle_failure = (
            "* What went wrong:\n"
            "Execution failed for task ':compileJava'.\n"
            "> Compilation failed; see the compiler error output for details.\n"
            "\n"
            "BUILD FAILED in 3s"
        )
        # Gradle's report of a failure of a process that a task ran, as when a task runs
        # `make`, which runs Maven, as in a log of a Checker Framework CI job.
        gradle_process_failure = (
            "make: *** [Makefile:23: compile] Error 2\n"
            "\n"
            "> Task :checker:exampleTests FAILED\n"
            "\n"
            "FAILURE: Build failed with an exception.\n"
            "\n"
            "* What went wrong:\n"
            "Execution failed for task ':checker:exampleTests' (registered in build file"
            " 'checker/build.gradle').\n"
            "> Process 'command 'make'' finished with non-zero exit value 2\n"
            "\n"
            "* Try:\n"
            "> Run with --stacktrace option to get the stack trace.\n"
            "\n"
            "BUILD FAILED in 1m 27s"
        )
        # A failure that is not about a missing artifact.
        compilation_failure = (
            "[ERROR] Failed to execute goal"
            " org.apache.maven.plugins:maven-compiler-plugin:3.13.0:compile (default-compile)"
            " on project b: Compilation failure -> [Help 2]"
        )
        for log, existing, expected in [
            # Maven Central serves a plugin now that Maven did not find.
            (CLEAN_PLUGIN_NOT_FOUND, (CLEAN_PLUGIN_JAR,), (0, f"{CLEAN_PLUGIN_JAR} exists now.")),
            # Maven ran again later, and it still did not find the plugin.
            (
                f"{CLEAN_PLUGIN_NOT_FOUND}\nTrying again:\n{CLEAN_PLUGIN_NOT_FOUND}",
                (CLEAN_PLUGIN_JAR,),
                (0, f"{CLEAN_PLUGIN_JAR} exists now."),
            ),
            # Maven Central does not serve the plugin.
            (CLEAN_PLUGIN_NOT_FOUND, (), (1, "")),
            # Maven Central serves a dependency now that Maven did not find.
            (foo_not_found, (foo_jar,), (0, f"{foo_jar} exists now.")),
            # Maven Central serves an artifact with a classifier now.
            (
                foo_not_found.replace("foo:jar:1.0", "foo:jar:sources:1.0"),
                (foo_sources_jar,),
                (0, f"{foo_sources_jar} exists now."),
            ),
            # Maven Central serves both artifacts that Maven did not find.
            (foo_bar_not_found, (foo_jar, bar_jar), (0, f"{foo_jar} exists now.")),
            # Maven Central serves only the first of two artifacts that Maven did not find.
            (foo_bar_not_found, (foo_jar,), (1, "")),
            # Maven Central serves only the second of two artifacts that Maven did not find.
            (foo_bar_not_found, (bar_jar,), (1, "")),
            # Maven listed artifacts that it did not find, without a reason that names a
            # repository.
            (
                foo_not_found.replace(
                    "Could not find artifact com.example:foo:jar:1.0 in central",
                    "Failure to find com.example:foo:jar:1.0 in",
                ),
                (foo_jar,),
                (1, ""),
            ),
            # A run with the "-fae" option also failed to compile another module.
            (
                foo_not_found.replace("[ERROR] \n", f"{compilation_failure}\n[ERROR] \n", 1),
                (foo_jar,),
                (1, ""),
            ),
            # A later run of Maven, with the "-q" option, failed tests.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[ERROR] Failed to execute goal"
                    " org.apache.maven.plugins:maven-surefire-plugin:3.2.5:test (default-test)"
                    " on project app: There are test failures."
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # A later run of Maven was killed before it reported a result.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[INFO] Scanning for projects...\n"
                    "[INFO] Building app 1.0\n"
                    "Error: The operation was canceled."
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # A later run of Maven succeeded, so some other command failed.
            (
                f"{CLEAN_PLUGIN_NOT_FOUND}\n[INFO] BUILD SUCCESS\nlint: 3 problems",
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # Maven also reported a compilation error.
            (
                (
                    f"{MAVEN_BUILD_FAILURE}\n"
                    "[ERROR] COMPILATION ERROR : \n"
                    "[ERROR] /a/App.java:[5,13] cannot find symbol\n"
                    f"{CLEAN_PLUGIN_ERRORS}"
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, "not transient; error: [ERROR] /a/App.java:[5,13] cannot find symbol"),
            ),
            # Maven also failed to transfer an artifact from a private repository.
            (
                foo_not_found.replace(
                    " -> [Help 1]",
                    ", Could not transfer artifact com.example:bar:jar:1.0 from/to private"
                    " (https://repo.example.com/maven2): status code: 401, reason phrase:"
                    " Unauthorized (401) -> [Help 1]",
                ),
                (foo_jar,),
                (1, ""),
            ),
            # A location in a repository that is not public is not requested.
            (
                foo_not_found.replace(
                    "central (https://repo.maven.apache.org/maven2)",
                    "private (https://repo.example.com/maven2)",
                ),
                ("https://repo.example.com/maven2/com/example/foo/1.0/foo-1.0.jar",),
                (1, ""),
            ),
            # Maven did not find an artifact whose coordinates are not of a known form.
            (
                foo_not_found.replace("com.example:foo:jar:1.0", "com.example:foo:1.0"),
                (foo_jar,),
                (1, ""),
            ),
            # A later run of Maven, with the "-q" option, did not resolve a plugin, but its
            # description ends before the cause.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[ERROR] Plugin org.example:x-plugin:1.0 or one of its dependencies could"
                    " not be resolved:\n"
                    "[ERROR] -> [Help 1]"
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # Likewise, and the log ends there.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[ERROR] Plugin org.example:x-plugin:1.0 or one of its dependencies could"
                    " not be resolved:"
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # The lines after the help reference give general advice, not failures.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[ERROR] After correcting the problems, you can resume the build with the"
                    " command\n"
                    "[ERROR]   mvn <args> -rf :app"
                ),
                (CLEAN_PLUGIN_JAR,),
                (0, f"{CLEAN_PLUGIN_JAR} exists now."),
            ),
            # Maven Central serves both dependencies that Maven 3.9.7 or later did not find.
            (dependencies_not_found, (foo_jar, bar_jar), (0, f"{foo_jar} exists now.")),
            # Maven Central serves only the first of the two dependencies.
            (dependencies_not_found, (foo_jar,), (1, "")),
            # Maven Central serves only the second of the two dependencies.
            (dependencies_not_found, (bar_jar,), (1, "")),
            # Maven did not give the cause of a dependency.
            (dependencies_not_found.replace(foo_cause, ""), (foo_jar, bar_jar), (1, "")),
            # A dependency follows a description that is not about a missing artifact.
            (
                dependencies_not_found.replace(foo_cause, f"{compilation_failure}\n"),
                (foo_jar, bar_jar),
                (1, ""),
            ),
            # A later run of Gradle failed.
            (f"{foo_not_found}\n{gradle_failure}", (foo_jar,), (1, "")),
            # A later run of Gradle failed, and the log shows only the last line of its report.
            (f"{foo_not_found}\nBUILD FAILED in 3s", (foo_jar,), (1, "")),
            # Gradle failed only because the process that ran Maven failed.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\nTrying again:\n{CLEAN_PLUGIN_NOT_FOUND}\n"
                    f"{gradle_process_failure}"
                ),
                (CLEAN_PLUGIN_JAR,),
                (0, f"{CLEAN_PLUGIN_JAR} exists now."),
            ),
            # Likewise, but Maven Central does not serve the plugin.
            (f"{CLEAN_PLUGIN_NOT_FOUND}\n{gradle_process_failure}", (), (1, "")),
            # The process that Gradle ran failed because of another failure, which a later
            # recipe of `make` printed after `make` ignored the failure of Maven.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "make: [Makefile:23: compile] Error 1 (ignored)\n"
                    "./run-example-tests\n"
                    "3 of 40 examples gave unexpected output\n"
                    f"{gradle_process_failure}"
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # Maven's output and the status of `make` precede Gradle's report.
            (
                (
                    f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                    "[INFO] Total time:  2.345 s\n"
                    "make[1]: *** [Makefile:12: install] Error 1\n"
                    "make[1]: Leaving directory '/src/checker'\n"
                    f"{gradle_process_failure}"
                ),
                (CLEAN_PLUGIN_JAR,),
                (0, f"{CLEAN_PLUGIN_JAR} exists now."),
            ),
            # Gradle also reported another failure, with `--continue`.
            (
                f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                + gradle_process_failure.replace(
                    "\n* Try:",
                    "\n* What went wrong:\n"
                    "Execution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler error output for details.\n"
                    "\n* Try:",
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
            # Gradle reported a failed process together with another cause.
            (
                f"{CLEAN_PLUGIN_NOT_FOUND}\n"
                + gradle_process_failure.replace(
                    "exit value 2\n", "exit value 2\n> Compilation failed.\n"
                ),
                (CLEAN_PLUGIN_JAR,),
                (1, ""),
            ),
        ]:
            with self.subTest(log=log, existing=existing):
                self.assertEqual(self.classify_transience(log, existing), expected)

    def test_maven_unreadable_project(self) -> None:
        """A log in which Maven could not read a POM because of a missing artifact."""
        for log, existing, expected in [
            # Maven Central serves a build extension now that Maven did not find.
            (
                BUNDLE_PLUGIN_NOT_FOUND,
                (BUNDLE_PLUGIN_JAR,),
                (0, f"{BUNDLE_PLUGIN_JAR} exists now."),
            ),
            # Maven ran again later, and it still did not find the build extension.
            (
                f"{BUNDLE_PLUGIN_NOT_FOUND}\n+ sleep 1m\n{BUNDLE_PLUGIN_NOT_FOUND}",
                (BUNDLE_PLUGIN_JAR,),
                (0, f"{BUNDLE_PLUGIN_JAR} exists now."),
            ),
            # Maven Central does not serve the build extension.
            (BUNDLE_PLUGIN_NOT_FOUND, (), (1, "")),
            # A packaging is unknown, and no description names an unresolvable build
            # extension.
            (
                BUNDLE_PLUGIN_NOT_FOUND.replace("Unresolvable build extension: ", ""),
                (BUNDLE_PLUGIN_JAR,),
                (1, ""),
            ),
            # The project has no id.
            (
                BUNDLE_PLUGIN_NOT_FOUND.replace(
                    "The project com.google.guava:guava:33.1.0.2-jre (", "The project ("
                ),
                (BUNDLE_PLUGIN_JAR,),
                (0, f"{BUNDLE_PLUGIN_JAR} exists now."),
            ),
            # Another project's packaging is unknown, and no build extension that Maven did
            # not resolve for that project can define it.
            (
                BUNDLE_PLUGIN_NOT_FOUND.replace(
                    "[ERROR] \n[ERROR] To see",
                    "[ERROR]   The project com.example:app:1.0 (/a/app/pom.xml) has 1 error\n"
                    "[ERROR]     Unknown packaging: jarr @ line 7, column 14\n"
                    "[ERROR] \n[ERROR] To see",
                ),
                (BUNDLE_PLUGIN_JAR,),
                (1, ""),
            ),
            # A POM has another problem.
            (
                BUNDLE_PLUGIN_NOT_FOUND.replace(
                    "[ERROR]     Unknown packaging: bundle @ line 12, column 3",
                    "[ERROR]     'dependencies.dependency.version' for com.example:foo:jar is"
                    " missing. @ line 40, column 17",
                    1,
                ),
                (BUNDLE_PLUGIN_JAR,),
                (1, ""),
            ),
            # A later run of Maven succeeded, so some other command failed.
            (
                f"{BUNDLE_PLUGIN_NOT_FOUND}\n[INFO] BUILD SUCCESS\nlint: 3 problems",
                (BUNDLE_PLUGIN_JAR,),
                (1, ""),
            ),
        ]:
            with self.subTest(log=log, existing=existing):
                self.assertEqual(self.classify(log, existing), expected)

    def test_serves_file_unreachable(self) -> None:
        """A server that could not be reached is asked again the next time."""
        rerun_failed_ci.head_status.cache_clear()
        responses: list[Any] = [TimeoutError("timed out"), b""]

        def head(*_args: Any, **_kwargs: Any) -> None:
            response = responses.pop(0)
            if isinstance(response, Exception):
                raise response

        with mock.patch.object(request_util, "head", head):
            self.assertFalse(rerun_failed_ci.serves_file(OPTIONS_POM))
            self.assertTrue(rerun_failed_ci.serves_file(OPTIONS_POM))
            self.assertTrue(rerun_failed_ci.serves_file(OPTIONS_POM))
        self.assertEqual(responses, [])

    def test_formatting(self) -> None:
        """A log of a failed formatting check is not transient, and the output says why."""
        violations = "The following files had format violations:"
        self.assertEqual(
            self.classify(f"Connection reset by peer\n{violations}"),
            (1, f"not transient; formatting check failed: {violations}"),
        )

    def test_compiler_error(self) -> None:
        """A log of a compiler's error is not transient, and the output shows the error."""
        error = "src/A.java:12: error: cannot find symbol"
        violations = "The following files had format violations:"
        for log, expected in [
            (f"/home/runner/work/repo/repo/{error}", (1, f"not transient; error: {error}")),
            (
                f"{violations}\n{error}",
                (1, f"not transient; formatting check failed: {violations}; error: {error}"),
            ),
            # The error hides a transient failure, because a rerun fails the same way.
            (f"{error}\nConnection reset by peer", (1, f"not transient; error: {error}")),
            # The Checker Framework took long to type-check a method, but javac also
            # reported an error.
            (
                (
                    f"{SLOW_TYPECHECKING}\nBar.java:5: error: cannot find symbol\n1 error\n"
                    "1 warning\nerror: warnings found and -Werror specified"
                ),
                (1, "not transient; error: Bar.java:5: error: cannot find symbol"),
            ),
        ]:
            with self.subTest(log=log):
                self.assertEqual(self.classify(log), expected)

    def test_standard_input(self) -> None:
        """--classify reads standard input when no file is given."""
        result = subprocess.run(
            [RERUN, "--classify"],
            input="Connection reset\n",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "(standard input): Connection reset\n")

    def test_errors(self) -> None:
        """Bad files and bad options are rejected."""
        for args in [
            ["--classify", "/no/such/file"],
            ["--max-attempts", "0"],
            ["--no-such-option"],
        ]:
            with self.subTest(args=args):
                result = subprocess.run([RERUN, *args], capture_output=True, check=False)
                self.assertNotEqual(result.returncode, 0)

    def test_error_removes_failed_steps_file(self) -> None:
        """A bad option does not leave the --failed-steps-file of an earlier invocation."""
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "failed-steps.json"
            for args in [
                ["--stop-if-not-transient", "1"],
                ["--max-attempts", "0", "1"],
                ["--no-such-option", "1"],
            ]:
                with self.subTest(args=args):
                    file.write_text("[]\n")
                    result = subprocess.run(
                        [RERUN, "--failed-steps-file", str(file), *args],
                        capture_output=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(file.exists())


class RerunLabelTest(unittest.TestCase):
    """Tests for rerun_label."""

    def test_rerun_label(self) -> None:
        """A transient failure whose log line is "cancelled" is not taken for a cancellation."""
        self.assertEqual(rerun_failed_ci.rerun_label(rerun_failed_ci.CANCELLED), "cancelled")
        self.assertEqual(rerun_failed_ci.rerun_label("cancelled"), "transient: cancelled")


class GhaUnfinishedJobsTextTest(unittest.TestCase):
    """Tests for gha_unfinished_jobs_text."""

    def test_gha_unfinished_jobs_text(self) -> None:
        """The text names at most MAX_UNFINISHED_JOBS of the jobs that have not finished."""

        def jobs(*statuses: str) -> list[dict[str, Any]]:
            return [{"name": f"j{i}", "status": s} for i, s in enumerate(statuses, 1)]

        text = rerun_failed_ci.gha_unfinished_jobs_text
        self.assertIsNone(text([]))
        self.assertIsNone(text(jobs("completed", "completed")))
        self.assertEqual(text(jobs("completed", "in_progress")), "job j2 is in progress")
        self.assertEqual(
            text(jobs("queued", "completed", "queued")), 'jobs "j1" and "j3" have not finished'
        )
        self.assertEqual(
            text(jobs("queued", "queued", "in_progress")),
            'jobs "j1", "j2", and "j3" have not finished',
        )
        self.assertEqual(
            text(jobs("queued", "queued", "queued", "queued", "completed", "queued")),
            'jobs "j1", "j2", and 3 more have not finished',
        )
        # A name that contains ", ", as a matrix job's name does, is unambiguous.
        matrix = [
            {"name": "build (ubuntu, 17)", "status": "queued"},
            {"name": "build (macos, 21)", "status": "in_progress"},
        ]
        self.assertEqual(
            text(matrix), 'jobs "build (ubuntu, 17)" and "build (macos, 21)" have not finished'
        )


def gha_log(*lines: str) -> str:
    """Return the whole log of a GitHub Actions job that has the given lines.

    Args:
        lines: the lines of the log, without timestamps.

    Returns:
        The log, in which each line starts with a timestamp, as GitHub Actions writes it.
    """
    return "".join(f"2026-12-03T13:36:28.4940402Z {line}\n" for line in lines)


def timed_log(*durations: str) -> str:
    """Return the whole log of a GitHub Actions job whose builds took the given durations.

    Args:
        durations: for each build, the line that reports how long it took, such as
            "BUILD SUCCESSFUL in 1m 23s" (Gradle) or "[INFO] Total time:  32.037 s"
            (Maven).

    Returns:
        The log, in which each line starts with a timestamp, as GitHub Actions writes it.
    """
    return gha_log(
        *(line for duration in durations for line in ("+ ./gradlew build", "Compiling", duration))
    )


# The log of a successful GitHub Actions job that ran Gradle and then Maven three times.
REFERENCE_LOG = timed_log(
    "BUILD SUCCESSFUL in 1m 23s",
    "[INFO] Total time:  2.179 s",
    "[INFO] Total time:  03:35 min",
    "[INFO] Total time:  0.170 s",
)


class SlowRunnerTest(unittest.TestCase):
    """Tests for timed_command and slow_runner_reason."""

    def test_timed_command(self) -> None:
        """The durations that Gradle and Maven report are parsed."""
        for line, tool, seconds in [
            ("BUILD SUCCESSFUL in 1m 23s", "Gradle", 83),
            ("BUILD FAILED in 1h 2m 3s", "Gradle", 3723),
            ("BUILD SUCCESSFUL in 950ms", "Gradle", 0.95),
            ("  BUILD SUCCESSFUL in 40s  ", "Gradle", 40),
            ("[INFO] Total time:  32.037 s", "Maven", 32.037),
            ("[INFO] Total time:  19:18 min", "Maven", 1158),
            ("[INFO] Total time:  01:02 h", "Maven", 3720),
        ]:
            with self.subTest(line=line):
                command = rerun_failed_ci.timed_command(line)
                assert command is not None
                self.assertEqual(command.tool, tool)
                self.assertAlmostEqual(command.seconds, seconds)
                self.assertEqual(command.line, line.strip())
        for line in [
            "BUILD SUCCESSFUL",
            "echo BUILD SUCCESSFUL in 1m 23s",
            "Total time:  32.037 s",
            "[INFO] Total time:  32.037 s, which is long",
        ]:
            with self.subTest(line=line):
                self.assertIsNone(rerun_failed_ci.timed_command(line))

    def test_slow(self) -> None:
        """A runner is slow if each completed build took much longer than in the reference."""
        log = timed_log("BUILD SUCCESSFUL in 8m 45s", "[INFO] Total time:  9.636 s")
        self.assertEqual(
            rerun_failed_ci.slow_runner_reason(log, REFERENCE_LOG, "URL"),
            "BUILD SUCCESSFUL in 8m 45s (versus BUILD SUCCESSFUL in 1m 23s in URL); each of"
            " 2 builds took at least 4.4 times as long",
        )
        # A build that took less than a second in the reference job is not compared.
        log += timed_log("[INFO] Total time:  19:18 min", "[INFO] Total time:  0.180 s")
        self.assertEqual(
            rerun_failed_ci.slow_runner_reason(log, REFERENCE_LOG, "URL"),
            "BUILD SUCCESSFUL in 8m 45s (versus BUILD SUCCESSFUL in 1m 23s in URL); each of"
            " 3 builds took at least 4.4 times as long",
        )

    def test_not_slow(self) -> None:
        """A runner is not slow if some build took about as long as in the reference."""
        for log in [
            # The first build took about as long; only the second, which the change under
            # test can slow, took longer.
            timed_log("BUILD SUCCESSFUL in 1m 30s", "[INFO] Total time:  9.636 s"),
            timed_log(
                "BUILD SUCCESSFUL in 8m 45s",
                "[INFO] Total time:  9.636 s",
                "[INFO] Total time:  05:00 min",
            ),
            # Only one build completed.
            timed_log("BUILD SUCCESSFUL in 8m 45s"),
            # The jobs ran different tools, so they ran different commands.
            timed_log("[INFO] Total time:  08:45 min", "[INFO] Total time:  9.636 s"),
            # The job completed no build.
            "",
        ]:
            with self.subTest(log=log):
                self.assertIsNone(rerun_failed_ci.slow_runner_reason(log, REFERENCE_LOG, "URL"))
        self.assertIsNone(rerun_failed_ci.slow_runner_reason(REFERENCE_LOG, REFERENCE_LOG, "URL"))
        # A build that took less than a second in the reference job is not compared, so
        # only one build is.
        self.assertIsNone(
            rerun_failed_ci.slow_runner_reason(
                timed_log("BUILD SUCCESSFUL in 8m 45s", "[INFO] Total time:  9.636 s"),
                timed_log("BUILD SUCCESSFUL in 1m 23s", "[INFO] Total time:  0.170 s"),
                "URL",
            )
        )

    def test_failed_build(self) -> None:
        """A failed build, such as one that gradlew-retry retries, is not compared."""
        maven_log = gha_log(
            "+ mvn verify",
            "[INFO] BUILD SUCCESS",
            "[INFO] Total time:  01:25 min",
            "+ mvn verify",
            "[INFO] BUILD SUCCESS",
            "[INFO] Total time:  03:40 min",
        )
        for log, reference_log in [
            (
                timed_log("BUILD SUCCESSFUL in 1m 25s", "BUILD SUCCESSFUL in 3m 40s"),
                timed_log(
                    "BUILD FAILED in 3s", "BUILD SUCCESSFUL in 1m 23s", "BUILD SUCCESSFUL in 3m 35s"
                ),
            ),
            (
                maven_log,
                gha_log(
                    "+ mvn verify",
                    "[INFO] BUILD FAILURE",
                    "[INFO] Total time:  3.000 s",
                    "+ mvn verify",
                    "[INFO] BUILD SUCCESS",
                    "[INFO] Total time:  01:23 min",
                    "+ mvn verify",
                    "[INFO] BUILD SUCCESS",
                    "[INFO] Total time:  03:35 min",
                ),
            ),
        ]:
            with self.subTest(reference_log=reference_log):
                self.assertIsNone(rerun_failed_ci.slow_runner_reason(log, reference_log, "URL"))
                # A failed build of the timed-out job is not compared either.
                self.assertIsNone(rerun_failed_ci.slow_runner_reason(reference_log, log, "URL"))

    def test_same_command(self) -> None:
        """A build is compared with the build of the same step and command."""
        reference_log = gha_log(
            "##[group]Run ./gradlew assemble",
            "./gradlew assemble",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "BUILD SUCCESSFUL in 40s",
            "##[group]Run ./checks.sh",
            "./checks.sh",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "+ ./gradlew javadoc",
            "BUILD SUCCESSFUL in 30s",
            "+ ./gradlew test",
            "BUILD SUCCESSFUL in 1m 40s",
        )
        # The change under test adds a step and a command, each of which runs a build that
        # the reference job does not run, and the change slows neither of the other builds.
        log = gha_log(
            "##[group]Run ./gradlew spotlessCheck",
            "./gradlew spotlessCheck",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "BUILD SUCCESSFUL in 5m",
            "##[group]Run ./gradlew assemble",
            "./gradlew assemble",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "BUILD SUCCESSFUL in 41s",
            "##[group]Run ./checks.sh",
            "./checks.sh",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "+ ./gradlew checkstyle",
            "BUILD SUCCESSFUL in 1m 40s",
            "+ ./gradlew javadoc",
            "BUILD SUCCESSFUL in 31s",
            "+ ./gradlew test",
        )
        self.assertIsNone(rerun_failed_ci.slow_runner_reason(log, reference_log, "URL"))
        # On a slow runner, each build that both jobs ran was slow.
        log = log.replace("in 41s", "in 2m").replace("in 31s", "in 1m 30s")
        self.assertEqual(
            rerun_failed_ci.slow_runner_reason(log, reference_log, "URL"),
            "BUILD SUCCESSFUL in 2m (versus BUILD SUCCESSFUL in 40s in URL); each of 2"
            " builds took at least 3.0 times as long",
        )

    def test_script_group_named_run(self) -> None:
        """A build in a group that a step's script opens is timed, even a group named "Run ..."."""
        log = gha_log(
            "##[group]Run ./ci.sh",
            "./ci.sh",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run unit tests",
            "BUILD SUCCESSFUL in 40s",
            "##[endgroup]",
        )
        self.assertEqual(
            list(rerun_failed_ci.timed_commands(log)),
            [rerun_failed_ci.CommandKey("##[group]Run ./ci.sh", None, "Gradle", 0)],
        )


class RecurrenceDiagnosisTest(unittest.TestCase):
    """Tests for recurrence_diagnosis."""

    def test_same_way(self) -> None:
        """Runs whose transient lines are the same failed in the same way."""
        runs = [
            rerun_failed_ci.JobRun.transiently_failed("Connection reset by peer"),
            rerun_failed_ci.JobRun.unexamined("log cannot be read"),
            rerun_failed_ci.JobRun.transiently_failed("Connection reset by peer"),
        ]
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True),
            [
                "  Runs of build:",
                "    run 1: transient: Connection reset by peer",
                "    run 2: log cannot be read",
                "    run 3: transient: Connection reset by peer",
                (
                    "  Each of the 2 counted runs of build failed in the same way, which the"
                    ' pattern "Connection (reset|refused)" matches, so the failure probably'
                    " recurs on every run and is not transient."
                ),
                (
                    "  An AI agent that reads this should suggest to the user a change to"
                    " rerun-failed-ci that recognizes this failure as not transient, so that"
                    " rerun-failed-ci reports such a failure at once instead of rerunning the"
                    " job."
                ),
            ],
        )

    def test_same_way_rate_limit(self) -> None:
        """Runs that a rate limit failed in the same way failed transiently."""
        line = (
            "> Could not GET 'https://repo.maven.apache.org/maven2/a/a.pom'."
            " Received status code 429 from server: Too Many Requests"
        )
        runs = [
            rerun_failed_ci.JobRun.transiently_failed(line),
            rerun_failed_ci.JobRun.transiently_failed(line),
        ]
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True)[-1],
            "  Each of the 2 counted runs of build failed in the same way, but the failure"
            " shows a server's rate limit, which lasts only for a while, so the failure is"
            " probably transient.",
        )

    def test_same_way_snapshot(self) -> None:
        """Runs that failed for lack of a snapshot that exists now failed transiently."""
        run = rerun_failed_ci.JobRun.transiently_failed(f"{PLUME_UTIL_METADATA} exists now.")
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", [run, run], first=1, suggest=True)[-1],
            "  Each of the 2 counted runs of build failed in the same way, but the failure"
            " shows a missing snapshot, which Maven Central's snapshot repository holds now,"
            " so the failure is probably transient.",
        )

    def test_same_way_outage(self) -> None:
        """Runs that a service outage failed in the same way failed transiently."""
        runs = [rerun_failed_ci.JobRun.transiently_failed(OUTAGE)] * 2
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True)[-1],
            "  Each of the 2 counted runs of build failed in the same way, but the failure"
            " shows a service outage, which lasts only for a while, so the failure is"
            " probably transient.",
        )

    def test_same_way_except_digits(self) -> None:
        """Lines that differ only in their digits show the same failure."""
        for line1, line2 in [
            ("artifact a:1.2 exists", "artifact a:1.3 exists"),
            ("Read timed out after 30000 ms", "Read timed out after 30001 ms"),
        ]:
            runs = [
                rerun_failed_ci.JobRun.transiently_failed(line1),
                rerun_failed_ci.JobRun.transiently_failed(line2),
            ]
            self.assertIn(
                "failed in the same way",
                rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True)[-2],
            )

    def test_same_pattern_different_lines(self) -> None:
        """Lines that one pattern matches, but that differ, show different failures."""
        runs = [
            rerun_failed_ci.JobRun.transiently_failed("connect: Connection refused"),
            rerun_failed_ci.JobRun.transiently_failed("Connection reset by peer"),
        ]
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True)[-1],
            "  The runs of build did not all fail in the same way, so build is probably flaky.",
        )

    def test_runner_failure(self) -> None:
        """A run whose runner failed is not counted, even if its runner failed again."""
        lost = rerun_failed_ci.RunnerFailure("We stopped hearing from agent Azure Pipelines 3.")
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis(
                "build",
                [
                    rerun_failed_ci.JobRun.transiently_failed(lost),
                    rerun_failed_ci.JobRun.transiently_failed(lost),
                ],
                first=1,
                suggest=True,
            ),
            [
                "  Runs of build:",
                f"    run 1: transient: {lost} (not counted, because the runner failed)",
                f"    run 2: transient: {lost} (not counted, because the runner failed)",
                "  This command counted too few runs of build to tell whether its failure recurs.",
            ],
        )
        lines = rerun_failed_ci.recurrence_diagnosis(
            "build",
            [
                rerun_failed_ci.JobRun.transiently_failed("Read timed out"),
                rerun_failed_ci.JobRun.transiently_failed(
                    rerun_failed_ci.CIRCLECI_INFRASTRUCTURE_FAILURE
                ),
                rerun_failed_ci.JobRun.transiently_failed("Read timed out"),
            ],
            first=1,
            suggest=True,
        )
        self.assertIn("  Each of the 2 counted runs of build failed in the same way", lines[-2])

    def test_different_ways(self) -> None:
        """Runs that failed in different ways show that the job is flaky."""
        for earlier in [
            rerun_failed_ci.JobRun.transiently_failed("Read timed out"),
            rerun_failed_ci.JobRun("not transient", None, examined=True),
            rerun_failed_ci.JobRun("succeeded", None, examined=True),
        ]:
            lines = rerun_failed_ci.recurrence_diagnosis(
                "build",
                [earlier, rerun_failed_ci.JobRun.transiently_failed("Connection reset")],
                first=1,
                suggest=True,
            )
            self.assertEqual(
                lines[-1],
                "  The runs of build did not all fail in the same way, so build is probably flaky.",
            )

    def test_not_transient(self) -> None:
        """If each counted run failed non-transiently, the conclusion depends on the failures."""
        error = "not transient; error: Foo.java:3: error: cannot find symbol"
        test_a = "not transient; failed tests: ATest.testFoo"
        test_b = "not transient; failed tests: BTest.testBar"
        lost = rerun_failed_ci.JobRun.transiently_failed(
            rerun_failed_ci.CIRCLECI_INFRASTRUCTURE_FAILURE
        )
        needs_fix = ", so build probably needs a fix."
        different = (
            ", but the runs do not show the same failure, so build might be flaky or might need"
            " a fix."
        )
        unknown = (
            ", but the logs do not show whether the runs failed in the same way, so build might"
            " be flaky or might need a fix."
        )
        for outcomes, expected in [
            ([error, error], needs_fix),
            (["not transient; error: took 31 ms", "not transient; error: took 4 ms"], needs_fix),
            ([test_a, test_b], different),
            (["not transient", test_a, test_b], different),
            (["not transient", error], unknown),
            (["not transient", "not transient"], unknown),
        ]:
            with self.subTest(outcomes=outcomes):
                runs = [rerun_failed_ci.JobRun(o, None, examined=True) for o in outcomes]
                lines = rerun_failed_ci.recurrence_diagnosis(
                    "build", [*runs, lost], first=1, suggest=True
                )
                self.assertEqual(
                    lines[-1],
                    f"  Each of the {len(outcomes)} counted runs of build failed for a reason that"
                    f" is not transient{expected}",
                )

    def test_success_and_not_transient(self) -> None:
        """A job that succeeded once and failed non-transiently once is called flaky."""
        runs = [
            rerun_failed_ci.JobRun("succeeded", None, examined=True),
            rerun_failed_ci.JobRun("not transient; error: oops", None, examined=True),
            rerun_failed_ci.JobRun.transiently_failed(
                rerun_failed_ci.CIRCLECI_INFRASTRUCTURE_FAILURE
            ),
        ]
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=1, suggest=True)[-1],
            "  The runs of build did not all fail in the same way, so build is probably flaky.",
        )

    def test_too_few(self) -> None:
        """Fewer than two counted runs do not show whether a failure recurs."""
        lines = rerun_failed_ci.recurrence_diagnosis(
            "build",
            [
                rerun_failed_ci.JobRun.unexamined("log cannot be read"),
                rerun_failed_ci.JobRun.transiently_failed("Connection reset"),
            ],
            first=1,
            suggest=True,
        )
        self.assertEqual(
            lines[-1],
            "  This command counted too few runs of build to tell whether its failure recurs.",
        )

    def test_no_suggestion(self) -> None:
        """Without suggest, the lines do not ask for a change; they number runs from first."""
        runs = [
            rerun_failed_ci.JobRun.transiently_failed("Connection reset by peer"),
            rerun_failed_ci.JobRun.transiently_failed("Connection reset by peer"),
        ]
        self.assertEqual(
            rerun_failed_ci.recurrence_diagnosis("build", runs, first=2, suggest=False),
            [
                "  Runs of build:",
                "    run 2: transient: Connection reset by peer",
                "    run 3: transient: Connection reset by peer",
                (
                    "  Each of the 2 counted runs of build failed in the same way, which the"
                    ' pattern "Connection (reset|refused)" matches, so the failure probably'
                    " recurs on every run and is not transient."
                ),
            ],
        )


###########################################################################
### Azure Pipelines
###


class AzureTest(RerunTestCase):
    """Tests for Azure Pipelines builds."""

    BUILD = "https://dev.azure.com/org/proj/_build/results?buildId=500"
    RETRY = f"PATCH {AZURE}/500?retry=true&api-version=7.1 {{}}"

    def stage_retry(self, stage: str, host: str = AZURE) -> str:
        """Describe the request that retries the given stage of build 500.

        Args:
            stage: a stage's identifier, such as "s1".
            host: the URL of the builds of the build's project in the Azure DevOps API.

        Returns:
            The description.
        """
        body = '{"state": "retry", "forceRetryAllJobs": false}'
        return f"PATCH {host}/500/stages/{stage}?api-version=7.1 {body}"

    def setUp(self) -> None:
        """Serve build 500, whose failed jobs all failed transiently."""
        super().setUp()
        self.server.azure_build(500, "completed", "failed")
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", GRADLE_429),
            ("s1", 1, "b", "succeeded", ""),
            ("s2", 1, "c", "failed", "We stopped hearing from agent Azure Pipelines 3."),
        )

    def test_all_transient(self) -> None:
        """If every failed job failed transiently, the build's failed jobs are rerun."""
        output = self.assert_reruns([self.RETRY], f"{self.BUILD}&view=logs&jobId=a")
        self.assertIn("Reran the failed jobs.", output)
        output = self.assert_reruns([], "--dry-run", self.BUILD)
        self.assertIn("Would rerun the failed jobs", output)

    def test_not_verbose(self) -> None:
        """Without --verbose, the line about a job that failed transiently omits why."""
        output = self.assert_reruns([self.RETRY], self.BUILD, verbose=False)
        self.assertIn("  a: transient\n", output)
        self.assertIn("  c: transient\n", output)
        output = self.assert_reruns([self.RETRY], self.BUILD)
        self.assertIn("  a: transient: ", output)

    def test_some_transient(self) -> None:
        """A stage whose failed jobs all failed transiently is rerun."""
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", "Connection reset"),
            ("s1", 1, "b", "failed", "Test failed"),
            ("s2", 3, "c", "failed", "Read timed out"),
            ("s3", 1, "d", "failed", "Could not resolve host: github.com"),
            ("s4", 1, "e", "failed", "Could not resolve host: github.com"),
            ("s5", 1, "f", "failed", "Test failed"),
        )
        output = self.assert_reruns([self.stage_retry("s3")], self.BUILD)
        for message in [
            "Not rerunning stage s1:  it has a failed job that did not fail transiently",
            "Not rerunning stage s2:  it has already been run 3 times.",
            "rerun the other stages",
        ]:
            self.assertIn(message, output)

    def test_failed_steps_file(self) -> None:
        """--failed-steps-file records the failed steps of the jobs that need a fix."""
        log = (
            "##[section]Starting: Bash\nScript contents:\n./gradlew test\n"
            "========================== Starting Command Output ===========================\n"
            "/usr/bin/bash /home/vsts/work/_temp/0b6f.sh\nTest failed"
        )
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", GRADLE_429), ("s1", 1, "b", "failed", log)
        )
        self.assertEqual(
            failed_steps(self, [], self.BUILD),
            [
                {
                    "job": "b",
                    "url": f"{self.BUILD}&view=logs&j=b",
                    "step": "Bash",
                    "shell": "/usr/bin/bash {0}",
                    "script": "./gradlew test",
                    "timed_out": False,
                    "last_lines": None,
                }
            ],
        )

    def azure_two_attempts(
        self, earlier_log: str, latest_log: str = "Connection reset by peer"
    ) -> None:
        """Serve build 500, whose job a failed in its second attempt and in its first.

        Args:
            earlier_log: the log of the only task of job a in its first attempt.
            latest_log: the log of the only task of job a in its second attempt.
        """
        self.server.azure_timeline(500, ("s1", 2, "a", "failed", latest_log))
        job = next(
            r for r in self.server.urls[f"{AZURE}/500/timeline"]["records"] if r["id"] == "a"
        )
        job["previousAttempts"] = [{"attempt": 1, "timelineId": "t1", "recordId": "a1"}]
        self.server.urls[f"{AZURE}/500/timeline/t1"] = {
            "records": [
                {"id": "a1", "type": "Job", "name": "a", "result": "failed"},
                {
                    "id": "task-a1",
                    "parentId": "a1",
                    "type": "Task",
                    "result": "failed",
                    "log": {"id": 51},
                },
            ]
        }
        self.server.urls[f"{AZURE}/500/logs/51"] = earlier_log

    def test_recurring(self) -> None:
        """A job whose last two attempts failed in the same way did not fail transiently."""
        self.azure_two_attempts("Connection reset by peer")
        output = self.assert_reruns([], "--exit-4-if-not-transient", self.BUILD, status=4)
        self.assertIn(
            "  a: not transient; its last two runs failed in the same way\n"
            "  Runs of a:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: transient: Connection reset by peer\n",
            output,
        )
        self.assertNotIn("AI agent", output)

    def test_rate_limit_recurring(self) -> None:
        """A job whose last two attempts failed because of the same rate limit is rerun."""
        line = "Received status code 429 from server: Too Many Requests"
        self.azure_two_attempts(line, line)
        self.assert_reruns([self.RETRY], self.BUILD)

    def test_snapshot_recurring(self) -> None:
        """A job whose last two attempts lacked the same snapshot is rerun once it exists."""
        self.azure_two_attempts(PLUME_UTIL_NOT_FOUND, PLUME_UTIL_NOT_FOUND)
        self.assertIn(f"\n{PLUME_UTIL_MISSING}\n", self.assert_reruns([], self.BUILD))
        self.server.urls[PLUME_UTIL_METADATA] = ""
        self.assert_reruns([self.RETRY], self.BUILD)

    def test_outage(self) -> None:
        """No job of a build is rerun if a service outage made some job fail."""
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", OUTAGE_LOG), ("s2", 1, "b", "failed", GRADLE_429)
        )
        output = self.assert_reruns([], "--exit-7-if-outage", self.BUILD, status=7)
        self.assertIn(f"  a: transient, service outage: {OUTAGE}\n  b: transient", output)
        self.assertIn("  Not rerunning any job:  a service outage", output)
        self.assert_reruns([self.RETRY], "--after-outage", self.BUILD)

    def test_outage_unreadable_task(self) -> None:
        """An outage does not yield status 7 if another failed task's log cannot be read."""
        self.server.azure_timeline(500, ("s1", 1, "a", "failed", OUTAGE_LOG))
        self.server.urls[f"{AZURE}/500/timeline"]["records"].append(
            {
                "id": "task-a2",
                "parentId": "a",
                "type": "Task",
                "result": "failed",
                "log": {"id": 98},
            }
        )
        output = self.assert_reruns([], "--exit-7-if-outage", self.BUILD, status=1)
        self.assertIn(f"  a: transient, service outage: {OUTAGE}\n", output)
        self.assertIn("cannot read the whole log of Azure Pipelines job a (a)", output)

    def test_outage_recurring(self) -> None:
        """With --after-outage, a job is rerun even if outages failed its last two attempts."""
        self.azure_two_attempts(OUTAGE_LOG, OUTAGE_LOG)
        self.assert_reruns([self.RETRY], "--after-outage", self.BUILD)

    def test_not_recurring(self) -> None:
        """A job whose last two attempts failed in different ways is rerun."""
        for earlier_log in [
            "Read timed out",
            "connect: Connection refused",
            "We stopped hearing from agent Azure Pipelines 3.",
        ]:
            with self.subTest(earlier_log=earlier_log):
                self.azure_two_attempts(earlier_log)
                self.assert_reruns([self.RETRY], self.BUILD)

    def test_runner_failures_at_limit(self) -> None:
        """An attempt whose runner failed counts only toward the limit on all attempts."""
        message = "We stopped hearing from agent Azure Pipelines 3."
        # The log of an attempt, and the error that Azure Pipelines reports for it.
        lost = ("", message)
        lost_later = ("Connection reset, but a retry succeeded", message)
        quoted = (f"AssertionError: '{message}' != ''", "Bash exited with code '1'.")
        timed_out = ("Read timed out", "Bash exited with code '1'.")
        reset = ("Connection reset", "Bash exited with code '1'.")
        for attempts, reruns in [
            ([lost] * 3, True),
            ([lost, timed_out, lost], True),
            ([lost] * 5, True),
            ([lost] * 6, False),
            ([timed_out, lost, reset, lost, timed_out], False),
            # The log shows another transient failure before the runner failed.
            ([lost_later] * 3, True),
            # The job's own output contains the message of a runner failure.
            ([quoted] * 3, False),
        ]:
            with self.subTest(attempts=attempts):
                n = len(attempts)
                log, error = attempts[-1]
                self.server.azure_timeline(
                    500,
                    ("s1", n, "a", "failed", log),
                    issue={"type": "error", "message": error},
                )
                timeline = self.server.urls[f"{AZURE}/500/timeline"]
                job = next(r for r in timeline["records"] if r["id"] == "a")
                job["previousAttempts"] = [
                    {"attempt": i, "timelineId": f"t{i}", "recordId": f"a{i}"} for i in range(1, n)
                ]
                for i, (log, error) in enumerate(attempts[:-1], start=1):
                    self.server.urls[f"{AZURE}/500/timeline/t{i}"] = {
                        "records": [
                            {"id": f"a{i}", "type": "Job", "name": "a", "result": "failed"},
                            {
                                "id": f"task-a{i}",
                                "parentId": f"a{i}",
                                "type": "Task",
                                "result": "failed",
                                "log": {"id": 50 + i},
                                "issues": [{"type": "error", "message": error}],
                            },
                        ]
                    }
                    self.server.urls[f"{AZURE}/500/logs/{50 + i}"] = log
                with mock.patch.object(
                    rerun_failed_ci, "azure_job_log", wraps=rerun_failed_ci.azure_job_log
                ) as read:
                    output = self.assert_reruns([self.RETRY] if reruns else [], self.BUILD)
                self.assertEqual(f"has already been run {n} times" in output, not reruns, output)
                # The log of each run is read only once.
                self.assertEqual(
                    sorted(c.args[1]["id"] for c in read.call_args_list),
                    ["a", *(f"a{i}" for i in range(1, n))],
                )

    def test_runner_failures_at_limit_cancelled(self) -> None:
        """A cancelled attempt that has a failed task is classified by the task's error."""
        lost = {"type": "error", "message": "We stopped hearing from agent Azure Pipelines 3."}
        # The result of job a in its first two attempts, the result of its task in them,
        # and the result of job a in its third attempt, in which its task failed.
        for earlier, earlier_task, latest, reruns in [
            ("canceled", "failed", "failed", True),
            ("failed", "failed", "canceled", True),
            ("canceled", "failed", "canceled", True),
            # An ordinary cancellation counts toward the limit.
            ("canceled", "canceled", "failed", False),
        ]:
            with self.subTest(earlier=earlier, earlier_task=earlier_task, latest=latest):
                self.server.azure_timeline(500, ("s1", 3, "a", latest, GRADLE_429))
                records = self.server.urls[f"{AZURE}/500/timeline"]["records"]
                next(r for r in records if r["type"] == "Task")["result"] = "failed"
                next(r for r in records if r["id"] == "a")["previousAttempts"] = [
                    {"attempt": i, "timelineId": f"t{i}", "recordId": f"a{i}"} for i in (1, 2)
                ]
                for i in (1, 2):
                    self.server.urls[f"{AZURE}/500/timeline/t{i}"] = {
                        "records": [
                            {"id": f"a{i}", "type": "Job", "name": "a", "result": earlier},
                            {
                                "id": f"task-a{i}",
                                "parentId": f"a{i}",
                                "type": "Task",
                                "result": earlier_task,
                                "log": {"id": 50 + i},
                                "issues": [lost],
                            },
                        ]
                    }
                    self.server.urls[f"{AZURE}/500/logs/{50 + i}"] = ""
                output = self.assert_reruns([], "--dry-run", self.BUILD)
                self.assertEqual("Would rerun" in output, reruns, output)
                self.assertEqual("has already been run 3 times" in output, not reruns, output)

    def test_earlier_run_succeeded(self) -> None:
        """An earlier attempt that succeeded, even with warnings, is a run that succeeded."""
        for result in ["succeeded", "succeededWithIssues"]:
            with self.subTest(result=result):
                self.server.urls[f"{AZURE}/500/timeline/{result}"] = {
                    "records": [{"id": "a1", "type": "Job", "name": "a", "result": result}]
                }
                self.assertEqual(
                    rerun_failed_ci.azure_earlier_run(f"{AZURE}/500", result, "a1"),
                    rerun_failed_ci.JobRun("succeeded", None, examined=True),
                )

    def test_recurring_at_limit(self) -> None:
        """A job at the limit is reported with its earlier attempts, if they failed the same way."""
        self.server.azure_timeline(500, ("s1", 3, "a", "failed", "Connection reset by peer"))
        timeline = self.server.urls[f"{AZURE}/500/timeline"]
        job = next(r for r in timeline["records"] if r["id"] == "a")
        job["previousAttempts"] = [
            {"attempt": 2, "timelineId": "t2", "recordId": "a2"},
            {"attempt": 1, "timelineId": "t1", "recordId": "a1"},
        ]
        for attempt, log in [(1, "Connection reset by peer"), (2, None)]:
            self.server.urls[f"{AZURE}/500/timeline/t{attempt}"] = {
                "records": [
                    {"id": f"a{attempt}", "type": "Job", "name": "a", "result": "failed"},
                    {
                        "id": f"task-a{attempt}",
                        "parentId": f"a{attempt}",
                        "type": "Task",
                        "result": "failed",
                        "log": {"id": 50 + attempt},
                    },
                ]
            }
            if log is not None:
                self.server.urls[f"{AZURE}/500/logs/{50 + attempt}"] = log
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("  Not rerunning:  the build has already been run 3 times.\n", output)
        # rerun-failed-ci prints the diagnosis with one call, so no warning, such as a
        # ResourceWarning about the HTTPError for the unreadable log, lands within it.
        self.assertIn(
            "  Runs of a:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: log cannot be read\n"
            "    run 3: transient: Connection reset by peer\n"
            "  Each of the 2 counted runs of a failed in the same way, which the pattern"
            ' "Connection (reset|refused)" matches,',
            output,
        )

    def test_recurring_at_limit_malformed(self) -> None:
        """An earlier attempt that names no timeline, or an empty one, is not examined."""
        self.server.azure_timeline(
            500,
            ("s1", 3, "a", "failed", "Connection reset by peer"),
            ("s2", 3, "b", "failed", "Connection reset by peer"),
        )
        timeline = self.server.urls[f"{AZURE}/500/timeline"]
        job = next(r for r in timeline["records"] if r["id"] == "a")
        job["previousAttempts"] = [
            {"attempt": 1, "recordId": "a1"},
            {"attempt": 2, "timelineId": "t2", "recordId": "a2"},
        ]
        self.server.urls[f"{AZURE}/500/timeline/t2"] = None
        output = self.assert_reruns([], self.BUILD)
        self.assertIn(
            "  Runs of a:\n"
            "    run 1: timeline not named\n"
            "    run 2: timeline has no records\n"
            "    run 3: transient: Connection reset by peer\n",
            output,
        )
        # Job b has no earlier run, so nothing shows whether its failure recurs.
        self.assertNotIn("Runs of b:", output)

    def test_unreadable_log(self) -> None:
        """A stage that has a job whose log cannot be read is not rerun."""
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", "Connection reset"),
            ("s1", 1, "b", "failed", None),
            ("s2", 1, "c", "failed", "Read timed out"),
        )
        output = self.assert_reruns([self.stage_retry("s2")], self.BUILD, status=1)
        self.assertIn("Not rerunning stage s1:  it has a failed job whose log could not", output)

    def test_abandoned_job(self) -> None:
        """An abandoned job is examined like a failed one."""
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "abandoned", ""),
            issue={
                "type": "error",
                "message": (
                    "The job was abandoned because agent did not renew the lock.  Ensure agent"
                    " is running, not sleeping, and has not lost communication with the service."
                ),
            },
        )
        output = self.assert_reruns([self.RETRY], self.BUILD)
        self.assertIn("a: transient: The job was abandoned", output)

    def test_cancelled(self) -> None:
        """A cancelled build's cancelled jobs are rerun, even if their logs cannot be read."""
        self.server.azure_build(500, "completed", "canceled")
        self.server.azure_timeline(
            500, ("s1", 1, "a", "succeeded", ""), ("s2", 1, "b", "canceled", None)
        )
        output = self.assert_reruns([self.RETRY], self.BUILD)
        self.assertIn("b: cancelled", output)
        self.assertIn("Reran the failed or cancelled jobs.", output)
        self.assertNotIn("has not yet rerun", output)
        # Azure Pipelines does not document whether it reruns a cancelled job.
        self.server.azure_reruns_cancelled = False
        output = self.assert_reruns([self.RETRY], self.BUILD, status=1)
        self.assertIn(
            f"Azure Pipelines has not yet rerun the cancelled jobs of build {self.BUILD}: b;"
            " if it does not, rerun them by hand",
            output,
        )
        self.assert_reruns([], "--dry-run", self.BUILD)
        # Only the cancelled jobs of a retried stage are checked.
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", None),
            ("s2", 1, "b", "canceled", None),
            ("s3", 1, "c", "canceled", None),
        )
        output = self.assert_reruns([self.stage_retry("s2")], self.BUILD, status=1)
        self.assertIn("Reran the failed or cancelled jobs of stage s2", output)
        self.assertIn(f"cancelled jobs of build {self.BUILD}: b;", output)
        # A rerun job of another stage that has the same name is not the cancelled job.
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", "Read timed out"), ("s2", 1, "b", "canceled", None)
        )
        for record in self.server.urls[f"{AZURE}/500/timeline"]["records"]:
            if record["type"] == "Job":
                record["name"] = "Job"
        output = self.assert_reruns([self.RETRY], self.BUILD, status=1)
        self.assertIn(f"cancelled jobs of build {self.BUILD}: Job;", output)
        # Nor is a rerun job of the same stage that has the same name.
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", "Read timed out"), ("s1", 1, "b", "canceled", None)
        )
        for record in self.server.urls[f"{AZURE}/500/timeline"]["records"]:
            if record["type"] == "Job":
                record["name"] = "Job"
        output = self.assert_reruns([self.RETRY], self.BUILD, status=1)
        self.assertIn(f"cancelled jobs of build {self.BUILD}: Job;", output)
        self.server.azure_reruns_cancelled = True
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", "Read timed out"), ("s1", 1, "b", "canceled", None)
        )
        self.assert_reruns([self.RETRY], self.BUILD)
        # A cancelled job is not rerun if some job did not fail transiently.
        self.server.azure_build(500, "completed", "failed")
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", "Test failed"),
            ("s2", 1, "b", "canceled", None),
            ("s3", 1, "c", "failed", "Read timed out"),
            ("s4", 1, "d", "failed", "Read timed out"),
            ("s4", 1, "e", "canceled", None),
        )
        output = self.assert_reruns([self.stage_retry("s3")], self.BUILD)
        for message in [
            "Not rerunning the cancelled jobs:  some job did not fail transiently.",
            "Not rerunning stage s4:  it has a cancelled job",
        ]:
            self.assertIn(message, output)
        self.assertNotIn("stage s2", output)

    def test_cancelled_failed_task(self) -> None:
        """A cancelled job that has a failed task is examined like a failed job."""
        s = self.server
        s.azure_build(500, "completed", "canceled")
        for log, reruns, message in [
            ("Test failed", [], "b: not transient"),
            ("Connection reset", [self.RETRY], "b: transient: Connection reset"),
        ]:
            with self.subTest(log=log):
                s.azure_timeline(
                    500,
                    ("s1", 1, "a", "succeeded", ""),
                    ("s2", 1, "b", "canceled", log),
                    ("s3", 1, "c", "canceled", None),
                )
                records = s.urls[f"{AZURE}/500/timeline"]["records"]
                next(r for r in records if r["id"] == "task-b")["result"] = "failed"
                output = self.assert_reruns(reruns, self.BUILD)
                self.assertIn(message, output)
                self.assertIn("c: cancelled", output)
        self.assertIn("Reran the failed or cancelled jobs.", output)

    def test_cancelled_without_jobs(self) -> None:
        """A cancelled build that has no failed or cancelled job is reported as such."""
        self.server.azure_build(500, "completed", "canceled")
        self.server.azure_timeline(500, ("s1", 1, "a", "succeeded", ""))
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("It has no failed or cancelled job.", output)

    def test_timed_out(self) -> None:
        """A job that ran longer than its time limit is examined like a failed job."""
        s = self.server
        s.azure_timeline(
            500,
            ("s1", 1, "a", "succeeded", ""),
            ("s2", 1, "b", "canceled", None),
            ("s3", 1, "c", "canceled", None),
        )
        job_b = next(r for r in s.urls[f"{AZURE}/500/timeline"]["records"] if r["id"] == "b")
        job_b["issues"] = [
            {
                "type": "error",
                "message": "The job running on agent Azure Pipelines 3 ran longer than the"
                " maximum time of 60 minutes. For more information, see"
                " https://go.microsoft.com/fwlink/?linkid=2077134",
            }
        ]
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("b: timed out, not transient", output)
        self.assertIn("c: cancelled", output)
        self.assertIn(
            "Not rerunning the cancelled jobs:  some job did not fail transiently.", output
        )
        # The last lines are those of the task that was stopped, not of the task that failed.
        records = s.urls[f"{AZURE}/500/timeline"]["records"]
        records += [
            {"id": "t1", "parentId": "b", "type": "Task", "order": 1, "result": "failed"}
            | {"log": {"id": 71}},
            {"id": "t3", "parentId": "b", "type": "Task", "order": 3, "result": "canceled"}
            | {"log": None},
            {"id": "t2", "parentId": "b", "type": "Task", "order": 2, "result": "canceled"}
            | {"log": {"id": 72}},
        ]
        # The fake server's own canceled task of job b has no log.
        next(r for r in records if r["id"] == "task-b")["log"] = None
        s.urls[f"{AZURE}/500/logs/71"] = "##[section]Starting: Test\nTest failed\n"
        s.urls[f"{AZURE}/500/logs/72"] = (
            "2026-10-31T13:39:57.3265176Z ##[section]Starting: Clean up\n"
            "2026-10-31T13:39:58.3265176Z Cleaning\n"
            "2026-10-31T14:39:57.3265176Z ##[error]The operation was canceled.\n"
            "2026-10-31T14:39:57.3265176Z ##[section]Finishing: Clean up\n"
        )
        (step,) = failed_steps(self, [], self.BUILD)
        self.assertTrue(step["timed_out"])
        self.assertEqual(step["last_lines"], ["##[section]Starting: Clean up", "Cleaning"])
        # If the log of the stopped task cannot be read, its last lines are unknown.
        del s.urls[f"{AZURE}/500/logs/72"]
        (step,) = failed_steps(self, [], self.BUILD)
        self.assertTrue(step["timed_out"])
        self.assertIsNone(step["last_lines"])

    def test_warning_issue(self) -> None:
        """A warning that a task reports does not make a job transient."""
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", "Test failed"),
            issue={"type": "warning", "message": "Retrying after 503 Service Unavailable"},
        )
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("a: not transient", output)

    def test_visualstudio_url(self) -> None:
        """A URL whose host is ORGANIZATION.visualstudio.com is supported."""
        self.server.urls = {
            url.replace("dev.azure.com/org/", "dev.azure.com/myorg/"): response
            for url, response in self.server.urls.items()
        }
        self.assert_reruns(
            [self.RETRY.replace("dev.azure.com/org/", "dev.azure.com/myorg/")],
            "https://myorg.visualstudio.com/proj/_build/results?buildId=500",
        )

    def test_not_rerun(self) -> None:
        """A build that is in progress or that has reached the limit is not rerun."""
        self.server.azure_build(500, "inProgress", None)
        self.assert_reruns([], self.BUILD)
        self.server.azure_build(500, "completed", "failed")
        self.server.azure_timeline(500, ("s1", 3, "a", "failed", "Connection reset"))
        self.assert_reruns([], self.BUILD)

    def test_in_progress_not_transient(self) -> None:
        """The completed jobs of a build that is in progress are examined, but not rerun."""
        self.server.azure_build(500, "inProgress", None)
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", "Test failed"), ("s2", 1, "c", None, None)
        )
        output = self.assert_reruns([], "--exit-4-if-not-transient", self.BUILD, status=4)
        self.assertIn(
            f"  It has not finished (its status is inProgress), so {PROGRAM} reruns none"
            f" of its jobs now.  Run {PROGRAM} again after it finishes, to rerun its jobs"
            " that fail transiently.\n",
            output,
        )
        self.assertIn("a: not transient", output)
        self.assertNotIn("c:", output)

    def test_in_progress_unreadable_log(self) -> None:
        """An unreadable log of a build that is in progress does not make the status 1."""
        self.server.azure_build(500, "inProgress", None)
        self.server.azure_timeline(500, ("s1", 1, "a", "failed", None), ("s2", 1, "c", None, None))
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("cannot read the log of Azure Pipelines job a", output)

    def test_not_started(self) -> None:
        """A build that has not started, and whose timeline is empty, has no failed job."""
        self.server.azure_build(500, "notStarted", None)
        self.server.urls[f"{AZURE}/500/timeline"] = ""
        output = self.assert_reruns([], self.BUILD)
        self.assertIn("It has not finished (its status is notStarted)", output)
        self.assertIn("It has no failed or cancelled job.", output)

    def test_no_credentials(self) -> None:
        """Rerunning requires credentials."""
        with mock.patch.object(ci_build, "azure_headers", dict):
            output = self.assert_reruns([], self.BUILD, status=1)
        self.assertIn("AZURE_DEVOPS_EXT_PAT is not set", output)

    def test_refused_credentials(self) -> None:
        """The hint depends on why Azure Pipelines refuses the credentials."""
        scope_hint = "do the credentials have the Build (Read & execute) scope?"
        renew_hint = "renew the personal access token in AZURE_DEVOPS_EXT_PAT"
        for title, expected, unexpected in [
            (
                "Access Denied: The Personal Access Token used has expired.",
                renew_hint,
                scope_hint,
            ),
            ("Access Denied: the token lacks a scope.", scope_hint, renew_hint),
        ]:
            page = f"<html><head><title>{title}</title></head></html>".encode()

            def http(method: str, url: str, *args: Any, page: bytes = page, **kwargs: Any) -> bytes:
                """Refuse each request other than a GET; otherwise, act as FakeServer.http.

                Returns:
                    The response body.
                """
                if method != "GET":
                    raise urllib.error.HTTPError(
                        url, 401, "Unauthorized", Message(), io.BytesIO(page)
                    )
                return self.server.http(method, url, *args, **kwargs)

            with self.subTest(title=title), mock.patch.object(request_util, "http", http):
                output = self.assert_reruns([], self.BUILD, status=1)
                self.assertIn(title, output)
                self.assertIn(expected, output)
                self.assertNotIn(unexpected, output)


###########################################################################
### CircleCI
###


class CircleciTest(RerunTestCase):
    """Tests for CircleCI workflows."""

    def setUp(self) -> None:
        """Serve workflow 1, whose failed jobs all failed transiently, and workflow 2."""
        super().setUp()
        s = self.server
        s.circleci_workflow(1, "failed")
        s.circleci_jobs(1, [(11, "failed"), (12, "success"), (13, "infrastructure_fail")])
        s.circleci_job(11, GRADLE_429)
        s.circleci_workflow(2, "failed")
        s.circleci_jobs(2, [(21, "failed"), (22, "failed"), (23, "failed")])
        s.circleci_job(21, "Connection reset")
        s.circleci_job(22, "Test failed")
        s.circleci_job(23, "Could not resolve host: github.com")

    def test_all_transient(self) -> None:
        """If every failed job failed transiently, the failed jobs are rerun."""
        rerun = f'POST {CIRCLECI}/v2/workflow/{uuid(1)}/rerun {{"from_failed": true}}'
        url = f"https://app.circleci.com/workflow/{uuid(1)}?utm_source=github-checks-link"
        output = self.assert_reruns([rerun], url)
        self.assertIn(
            "Reran the failed jobs: https://app.circleci.com/pipelines/gh/org/repo/7/workflows/new-workflow",
            output,
        )
        output = self.assert_reruns([], "--dry-run", url)
        self.assertIn("Would rerun the failed jobs", output)

    def test_not_verbose(self) -> None:
        """Without --verbose, the line about a job that failed transiently omits why."""
        rerun = f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21", "id23"]}}'
        url = f"https://app.circleci.com/workflow/{uuid(2)}"
        output = self.assert_reruns([rerun], url, verbose=False)
        self.assertIn("  job21: transient\n", output)
        self.assertIn("  job23: transient\n", output)
        output = self.assert_reruns([rerun], url)
        self.assertIn("  job21: transient: Connection reset", output)

    def test_some_transient(self) -> None:
        """If only some failed jobs failed transiently, only they are rerun."""
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21", "id23"]}}'],
            f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(2)}",
        )

    def test_timed_out_last_lines(self) -> None:
        """A step that timed out has its own last lines, not those of a later failed step."""
        s = self.server
        url = f"{CIRCLECI}/v1.1/project/github/org/repo/22"
        s.urls[url]["steps"] = [
            {
                "name": "Run tests",
                # The first container's output is not available.
                "actions": [
                    {"status": "timedout", "index": 0},
                    {"status": "timedout", "index": 1, "output_url": "https://logs/hung"},
                ],
            },
            {
                "name": "Upload results",
                "actions": [{"status": "failed", "output_url": "https://logs/upload"}],
            },
        ]
        s.urls["https://logs/hung"] = [
            {"message": "Running test 7\n"},
            {"message": "Too long with no output (exceeded 10m0s): context deadline exceeded"},
        ]
        s.urls["https://logs/upload"] = [{"message": "No results to upload"}]
        rerun = f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21", "id23"]}}'
        steps = failed_steps(self, [rerun], f"https://app.circleci.com/workflow/{uuid(2)}")
        self.assertEqual(
            [(step["step"], step["timed_out"], step["last_lines"]) for step in steps],
            [("Run tests", True, ["Running test 7"]), ("Upload results", False, None)],
        )

    def test_failed_steps_file(self) -> None:
        """--failed-steps-file records the failed steps of the jobs that need a fix."""
        url = f"https://app.circleci.com/workflow/{uuid(2)}"
        rerun = f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21", "id23"]}}'
        steps = self.server.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/22"]["steps"]
        steps[1]["name"] = "Run tests"
        steps[1]["actions"][0]["bash_command"] = "#!/bin/bash -eo pipefail\nmake test"
        # A step that failed in 2 containers, as with "parallelism: 2", is recorded once.
        steps[1]["actions"].append(dict(steps[1]["actions"][0], index=1))
        self.assertEqual(
            failed_steps(self, [rerun], url),
            [
                {
                    "job": "job22",
                    "url": f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(2)}"
                    "/jobs/22",
                    "step": "Run tests",
                    "shell": "/bin/bash -eo pipefail {0}",
                    "script": "make test",
                    "timed_out": False,
                    "last_lines": None,
                }
            ],
        )
        # The details of the job, read for its log, give its failed steps too.
        self.assertEqual(
            self.server.http_requests.count(f"GET {CIRCLECI}/v1.1/project/github/org/repo/22"), 1
        )

    def test_job_url(self) -> None:
        """A URL that names one job reruns only that job, if it failed transiently."""
        details = f"https://app.circleci.com/pipelines/gh/org/repo/7/details?workflowId={uuid(2)}"
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id23"]}}'],
            f"{details}&job=id23&buildNumber=23&jobType=build#step-107-",
        )
        self.assert_reruns([], f"{details}&buildNumber=22")
        output = self.assert_reruns([], f"{details}&buildNumber=12")
        self.assertIn("Job 12 is not a failed job of the workflow.", output)

    def test_commit_status_url(self) -> None:
        """A job URL from a GitHub commit status names the job's workflow."""
        s = self.server
        s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/job/21"] = {"latest_workflow": {"id": uuid(2)}}
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21"]}}'],
            "https://circleci.com/gh/org/repo/21?utm_campaign=vcs-integration-link",
        )

    def test_cancelled(self) -> None:
        """A cancelled workflow's cancelled jobs are rerun."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        s.circleci_workflow(3, "canceled")
        s.circleci_jobs(3, [(31, "success"), (32, "canceled"), (33, "not_run")])
        output = self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(3)}/rerun {{"from_failed": true}}'], url
        )
        self.assertIn("job32: cancelled", output)
        self.assertIn("Reran the failed or cancelled jobs", output)
        # A cancelled job is not rerun if another job did not fail transiently.
        s.circleci_jobs(3, [(31, "failed"), (32, "canceled"), (33, "failed")])
        s.circleci_job(31, "Test failed")
        s.circleci_job(33, "Connection reset")
        output = self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(3)}/rerun {{"jobs": ["id33"]}}'], url
        )
        self.assertIn("Not rerunning the cancelled jobs:  job31 did not fail transiently.", output)
        s.circleci_jobs(3, [(31, "failed"), (32, "canceled")])
        self.assert_reruns([], url)
        # A cancelled workflow that has no failed or cancelled job is reported as such.
        s.circleci_jobs(3, [(31, "success"), (33, "not_run")])
        output = self.assert_reruns([], url)
        self.assertIn("It has no failed or cancelled job.", output)

    def test_outage(self) -> None:
        """No job of a workflow is rerun if a service outage made some job fail."""
        s = self.server
        s.circleci_jobs(1, [(11, "failed"), (12, "canceled")])
        s.circleci_job(11, OUTAGE_LOG)
        url = f"https://app.circleci.com/workflow/{uuid(1)}"
        output = self.assert_reruns([], "--exit-7-if-outage", url, status=7)
        self.assertIn(f"  job11: transient, service outage: {OUTAGE}\n", output)
        self.assertIn("  Not rerunning any job:  a service outage", output)
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(1)}/rerun {{"from_failed": true}}'],
            "--after-outage",
            url,
        )

    def test_outage_job_urls(self) -> None:
        """An outage prevents reruns for a later URL, even if only one URL's commit is read."""
        self.server.circleci_job(11, OUTAGE_LOG)
        url = f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(1)}/jobs"
        for commits in (["0123456789abcdef", None], [None, "0123456789abcdef"]):
            with (
                self.subTest(commits=commits),
                mock.patch.object(rerun_failed_ci, "circleci_pipeline_commit", side_effect=commits),
            ):
                output = self.assert_reruns([], f"{url}/11", f"{url}/13")
                self.assertEqual(output.count(" (commit 012345678)\n"), 1)
                self.assertEqual(output.count("  Not rerunning any job:  a service outage"), 2)

    def circleci_two_workflows(self, earlier_log: str) -> None:
        """Serve workflow 2, whose job test failed, and workflow 1, which it reran.

        Args:
            earlier_log: the log of job test in workflow 1.
        """
        s = self.server
        s.circleci_workflow(2, "failed", [(1, "2026-01-01"), (2, "2026-01-02")])
        for workflow, job, log in [(1, 11, earlier_log), (2, 21, "Connection reset by peer")]:
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(workflow)}/job"] = {
                "items": [
                    {"job_number": job, "id": f"id{job}", "status": "failed", "name": "test"}
                ],
                "next_page_token": None,
            }
            s.circleci_job(job, log)

    def test_recurring(self) -> None:
        """A job whose last two runs failed in the same way did not fail transiently."""
        self.circleci_two_workflows("Connection reset by peer")
        url = f"https://app.circleci.com/workflow/{uuid(2)}"
        output = self.assert_reruns([], "--exit-4-if-not-transient", url, status=4)
        self.assertIn(
            "  test: not transient; its last two runs failed in the same way\n"
            "  Runs of test:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: transient: Connection reset by peer\n",
            output,
        )

    def test_not_recurring(self) -> None:
        """A job whose last two runs failed in different ways is rerun."""
        self.circleci_two_workflows("Test failed")
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"from_failed": true}}'],
            f"https://app.circleci.com/workflow/{uuid(2)}",
        )

    def test_recurring_at_limit(self) -> None:
        """A job at the limit is reported with its earlier runs, if they failed the same way."""
        reset = "Connection reset by peer"
        self.circleci_runs([reset, None, reset, reset])
        with mock.patch.object(
            rerun_failed_ci, "circleci_job_output", wraps=rerun_failed_ci.circleci_job_output
        ) as read:
            output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}")
        # The log of each run is read only once.
        self.assertEqual(sorted(c.args[1] for c in read.call_args_list), [11, 31, 41])
        self.assertIn("  Not rerunning:  the workflow has already been run 4 times.\n", output)
        self.assertIn(
            "  Runs of test:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: transient: CircleCI infrastructure failure (not counted, because the"
            " runner failed)\n"
            "    run 3: transient: Connection reset by peer\n"
            "    run 4: transient: Connection reset by peer\n"
            "  Each of the 3 counted runs of test failed in the same way,",
            output,
        )

    def circleci_runs(self, logs: list[str | None]) -> None:
        """Serve workflows 1, 2, ..., each of which reran the failed job test of the previous one.

        Args:
            logs: for each workflow, the log of its job test, or None if the job failed
                because of CircleCI's infrastructure.
        """
        s = self.server
        n = len(logs)
        s.circleci_workflow(n, "failed", [(i, f"2026-01-0{i}") for i in range(1, n + 1)])
        for workflow, log in enumerate(logs, start=1):
            job = 10 * workflow + 1
            status = "infrastructure_fail" if log is None else "failed"
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(workflow)}/job"] = {
                "items": [{"job_number": job, "id": f"id{job}", "status": status, "name": "test"}],
                "next_page_token": None,
            }
            if log is not None:
                s.circleci_job(job, log)

    def test_runner_failures_at_limit(self) -> None:
        """A run whose runner failed counts only toward the limit on all runs."""
        logs: list[str | None]
        for logs, reruns in [
            ([None] * 3, True),
            (["Connection reset by peer", None, "Read timed out"], True),
            ([None] * 5, True),
            ([None] * 6, False),
            # The job's own output contains the message of a runner failure.
            (
                ["AssertionError: 'CircleCI infrastructure failure: Read timed out' != ''"] * 3,
                False,
            ),
        ]:
            with self.subTest(logs=logs):
                self.circleci_runs(logs)
                n = len(logs)
                output = self.assert_reruns(
                    [f'POST {CIRCLECI}/v2/workflow/{uuid(n)}/rerun {{"from_failed": true}}']
                    if reruns
                    else [],
                    f"https://app.circleci.com/workflow/{uuid(n)}",
                )
                self.assertEqual(f"has already been run {n} times" in output, not reruns, output)

    def test_recurring_at_limit_copied_job(self) -> None:
        """A job that a workflow lists with the number of an earlier job is not another run."""
        s = self.server
        s.circleci_workflow(3, "failed", [(1, "2026-01-01"), (2, "2026-01-02"), (3, "2026-01-03")])
        # Workflow 3 lists job 21 of workflow 2, because the rerun that created workflow 3
        # did not rerun it.
        for workflow, job, status in [(1, 11, "not_run"), (2, 21, "failed"), (3, 21, "failed")]:
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(workflow)}/job"] = {
                "items": [{"job_number": job, "id": f"id{job}", "status": status, "name": "test"}],
                "next_page_token": None,
            }
        s.circleci_job(21, "Connection reset by peer")
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(3)}")
        self.assertIn(
            "  Runs of test:\n"
            "    run 1: status not_run\n"
            "    run 2: transient: Connection reset by peer\n"
            "  This command counted too few runs of test to tell whether its failure recurs.",
            output,
        )

    def test_paginated_jobs(self) -> None:
        """The jobs on every page are examined."""
        self.server.circleci_jobs(1, [(11, "failed")], [(22, "failed")])
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(1)}/rerun {{"jobs": ["id11"]}}'],
            f"https://app.circleci.com/workflow/{uuid(1)}",
        )

    def test_not_rerun(self) -> None:
        """A workflow that is running, has been rerun, or has reached the limit is not rerun."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        s.circleci_workflow(3, "failing")
        s.circleci_jobs(3, [(31, "failed")])
        s.circleci_job(31, "Connection reset")
        self.assert_reruns([], url)
        s.circleci_workflow(3, "failed", [(4, "2026-01-02"), (3, "2026-01-01")])
        self.assertIn("It has been rerun", self.assert_reruns([], url))
        s.circleci_workflow(3, "failed", [(3, "2026-01-03"), (5, "2026-01-01")])
        self.assert_reruns([], "--max-attempts", "2", url)
        self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(3)}/rerun {{"from_failed": true}}'], url
        )

    def test_not_run(self) -> None:
        """rerun-failed-ci names each job that did not run because a job that it requires failed."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        s.circleci_workflow(3, "failed")
        s.circleci_jobs(
            3,
            [
                (31, "failed"),
                (32, "success"),
                (33, "not_run", [31, 32]),
                (34, "canceled"),
                (35, "not_run", [33, 34]),
                (36, "not_run", [31]),
                (37, "not_run", [32]),
            ],
        )
        s.circleci_job(31, "Test failed")
        output = self.assert_reruns([], url)
        self.assertIn(
            "  Not run, because job31 did not succeed: job33, job36\n"
            "  Not run, because job31, job34 did not succeed: job35\n"
            "  Not run: job37\n",
            output,
        )
        # A URL of a job names no job that did not run.
        output = self.assert_reruns([], f"{url}/jobs/31")
        self.assertIn("job31: not transient", output)
        self.assertNotIn("Not run", output)
        # Rerunning the workflow from its failed jobs also runs the jobs that did not run,
        # so rerun-failed-ci names none of them.
        s.circleci_job(31, "Connection reset")
        output = self.assert_reruns(
            [f'POST {CIRCLECI}/v2/workflow/{uuid(3)}/rerun {{"from_failed": true}}'], url
        )
        self.assertIn("job31: transient: Connection reset", output)
        self.assertNotIn("Not run", output)

    def serve_earlier_pipelines(self, *pipelines: list[tuple[str, str, str]]) -> None:
        """Serve workflow 3, two of whose jobs did not run, and earlier pipelines of its branch.

        Jobs "needed_a" and "needed_b" of workflow 3 did not run, because job "first" failed.
        The branch is "pull/5".  The earlier pipelines are of commits 101010..., 111111...,
        and so on, created on 2025-12-20, 2025-12-19, and so on.

        Args:
            pipelines: for each earlier pipeline, latest first, the name, the status, and the
                log of each job of its workflow "build".
        """
        s = self.server
        s.circleci_workflow(3, "failed")
        s.urls[f"{CIRCLECI}/v2/pipeline/pipe-3"] = {
            "vcs": {"revision": "e" * 40, "branch": "pull/5"}
        }
        jobs = [
            ("first", "failed", []),
            ("needed_a", "not_run", [31]),
            ("needed_b", "not_run", [31]),
        ]
        s.urls[f"{CIRCLECI}/v2/workflow/{uuid(3)}/job"] = {
            "items": [
                {
                    "job_number": 31 + i,
                    "id": f"id{31 + i}",
                    "status": status,
                    "name": name,
                    "dependencies": [f"id{d}" for d in required],
                }
                for i, (name, status, required) in enumerate(jobs)
            ],
            "next_page_token": None,
        }
        s.circleci_job(31, "Test failed")
        # Pipeline 8 is newer than workflow 3's pipeline, whose number is 7.
        listed: list[dict[str, Any]] = [
            {"id": "pipe-8", "number": 8},
            {"id": "pipe-3", "number": 7},
        ]
        for i, results in enumerate(pipelines):
            n = 10 + i
            s.circleci_workflow(n, "failed")
            listed.append(
                {
                    "id": f"pipe-{n}",
                    "number": 6 - i,
                    "vcs": {"revision": str(n) * 20},
                    "created_at": f"2025-12-{20 - i}T10:00:00Z",
                }
            )
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(n)}/job"] = {
                "items": [
                    {
                        "job_number": 10 * n + k,
                        "id": f"id{10 * n + k}",
                        "status": status,
                        "name": name,
                    }
                    for k, (name, status, _) in enumerate(results)
                ],
                "next_page_token": None,
            }
            for k, (_, _, log) in enumerate(results):
                s.circleci_job(10 * n + k, log)
        s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"] = {"items": listed}

    def test_not_run_last_failed(self) -> None:
        """A job that did not run, but that failed in an earlier pipeline, is named."""
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        error = "src/A.java:12: error: cannot find symbol"
        # The latest earlier pipeline did not run the jobs, and the next one cancelled one of
        # them and could not start the other.
        self.serve_earlier_pipelines(
            [("needed_a", "not_run", ""), ("needed_b", "not_run", "")],
            [("needed_a", "canceled", ""), ("needed_b", "infrastructure_fail", "")],
            [("needed_a", "failed", error), ("needed_b", "success", "")],
            [("needed_a", "success", ""), ("needed_b", "failed", "src/B.java:1: error: old")],
        )
        output = self.assert_reruns([], url)
        self.assertIn(
            "  Not run, because first did not succeed: needed_a, needed_b\n"
            "    needed_a failed in an earlier pipeline (commit 121212121, 2025-12-18); error:"
            f" {error}\n"
            "    succeeded in an earlier pipeline (commit 121212121, 2025-12-18): needed_b\n",
            output,
        )
        # The latest result of job needed_b is a success.
        self.assertNotIn("needed_b failed", output)
        # The results of both jobs are known, so earlier pipelines are not read.
        self.assertNotIn(f"GET {CIRCLECI}/v2/pipeline/pipe-13/workflow", self.server.http_requests)

    def test_not_run_last_succeeded(self) -> None:
        """Jobs that did not run, but that succeeded at the same earlier commit, share a line."""
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        header = "  Not run, because first did not succeed: needed_a, needed_b\n"
        self.serve_earlier_pipelines(
            [("needed_a", "not_run", ""), ("needed_b", "not_run", "")],
            [("needed_a", "success", ""), ("needed_b", "success", "")],
        )
        self.assertIn(
            f"{header}    succeeded in an earlier pipeline (commit 111111111, 2025-12-19):"
            " needed_a, needed_b\n",
            self.assert_reruns([], url),
        )
        # The latest successes of the jobs are at different commits.
        self.serve_earlier_pipelines(
            [("needed_a", "not_run", ""), ("needed_b", "success", "")],
            [("needed_a", "success", ""), ("needed_b", "success", "")],
        )
        self.assertIn(
            f"{header}"
            "    succeeded in an earlier pipeline (commit 111111111, 2025-12-19): needed_a\n"
            "    succeeded in an earlier pipeline (commit 101010101, 2025-12-20): needed_b\n",
            self.assert_reruns([], url),
        )

    def test_not_run_last_failed_transiently(self) -> None:
        """A transient failure of a job that did not run is ignored, but a timeout is not."""
        self.serve_earlier_pipelines(
            [("needed_a", "failed", "Connection reset"), ("needed_b", "timedout", "")],
            [("needed_a", "success", "")],
        )
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(3)}")
        self.assertNotIn("needed_a failed", output)
        self.assertIn(
            "    needed_b timed out in an earlier pipeline (commit 101010101, 2025-12-20)\n", output
        )

    def test_not_run_last_failed_unreadable(self) -> None:
        """What cannot be read about the jobs that did not run is reported, not fatal."""
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        self.serve_earlier_pipelines([("needed_a", "failed", "Test failed")])
        del self.server.urls["https://logs/out-100"]
        output = self.assert_reruns([], url)
        self.assertIn(
            "    needed_a failed in an earlier pipeline (commit 101010101, 2025-12-20)\n",
            output,
        )
        del self.server.urls[f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"]
        output = self.assert_reruns([], url)
        self.assertIn(
            "  Not run, because first did not succeed: needed_a, needed_b\n"
            "    cannot read the earlier results of the jobs that did not run: ",
            output,
        )
        # A pipeline that was triggered by a tag has no branch.
        self.server.urls[f"{CIRCLECI}/v2/pipeline/pipe-3"] = {"vcs": {"revision": "e" * 40}}
        output = self.assert_reruns([], url)
        self.assertNotIn("cannot read the earlier results", output)
        # The result of job needed_b requires a pipeline that cannot be read.
        self.serve_earlier_pipelines(
            [("needed_a", "success", ""), ("needed_b", "not_run", "")],
            [("needed_a", "success", ""), ("needed_b", "success", "")],
        )
        del self.server.urls[f"{CIRCLECI}/v2/workflow/{uuid(11)}/job"]
        output = self.assert_reruns([], url)
        self.assertIn(
            "    succeeded in an earlier pipeline (commit 101010101, 2025-12-20): needed_a\n"
            "    cannot read the earlier results of the jobs that did not run: ",
            output,
        )

    def test_in_progress_not_transient(self) -> None:
        """The completed jobs of a workflow that is in progress are examined, but not rerun."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(3)}"
        s.circleci_workflow(3, "failing")
        s.circleci_jobs(3, [(31, "failed"), (32, "failed"), (33, "running")])
        s.circleci_job(31, "Connection reset")
        s.circleci_job(32, "Test failed")
        output = self.assert_reruns([], "--exit-4-if-not-transient", url, status=4)
        self.assertIn("It has not finished (its status is failing)", output)
        self.assertIn("job31: transient: Connection reset", output)
        self.assertIn("job32: not transient", output)
        # A workflow that is in progress and that has no failed job is not an error.
        s.circleci_workflow(3, "running")
        s.circleci_jobs(3, [(33, "running")])
        output = self.assert_reruns([], "--exit-4-if-not-transient", url)
        self.assertIn("It has no failed or cancelled job.", output)

    def test_formatting(self) -> None:
        """A job whose formatting check failed is reported as such."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(4)}"
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed"), (42, "failed")])
        s.circleci_job(
            41, "> Task :spotlessJavaCheck FAILED\n  The following files had format violations:"
        )
        s.circleci_job(42, "Test failed")
        output = self.assert_reruns([], url)
        self.assertIn(
            "job41: not transient; formatting check failed: The following files had format"
            " violations:",
            output,
        )
        self.assertIn("job42: not transient\n", output)

    def test_first_test_failure(self) -> None:
        """rerun-failed-ci reports the failure message of a job's first failed Gradle test."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(4)}"
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed")])
        s.circleci_job(
            41,
            "ATest > t() FAILED\n    java.lang.AssertionError: expected 1\n"
            "        at ATest.t(ATest.java:3)\n"
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:",
        )
        output = self.assert_reruns([], url)
        self.assertIn(
            "job41: not transient; Gradle task :test failed: There were failing tests.;"
            " failed tests: ATest.t\n"
            "    first test failure: ATest > t(): java.lang.AssertionError: expected 1\n",
            output,
        )

    def test_compiler_error(self) -> None:
        """A job whose log shows a compiler's error is reported with the error."""
        s = self.server
        url = f"https://app.circleci.com/workflow/{uuid(4)}"
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed"), (42, "failed")])
        s.circleci_job(
            41,
            "> Task :compileJava FAILED\n"
            "/home/circleci/project/src/A.java:12: error: cannot find symbol\n"
            "/home/circleci/project/src/B.java:3: error: ';' expected",
        )
        s.circleci_job(
            42,
            "  The following files had format violations:\n"
            "/home/circleci/project/src/A.java:12: error: cannot find symbol",
        )
        output = self.assert_reruns([], url)
        self.assertIn(
            "job41: not transient; error: src/A.java:12: error: cannot find symbol\n", output
        )
        self.assertIn(
            "job42: not transient; formatting check failed: The following files had format"
            " violations:; error: src/A.java:12: error: cannot find symbol\n",
            output,
        )


class FailedStepsTest(unittest.TestCase):
    """Tests for gha_failed_steps, azure_failed_steps, and circleci_failed_step."""

    # The log of a GitHub Actions job whose action step succeeded and whose script step
    # failed, as `gh run view --log-failed` prints it when it cannot find the log of each
    # step:  it prints the whole log, and it prints the escape character as "^[".
    GHA_LOG = gha_log(
        "##[group]Run actions/checkout@v4",
        "with:",
        "  fetch-depth: 1",
        "##[endgroup]",
        "Syncing repository: org/repo",
        "##[group]Run echo start",
        "^[[36;1mecho start^[[0m",
        "^[[36;1m  ./gradlew build^[[0m",
        "shell: /usr/bin/bash -e {0}",
        "env:",
        "  JAVA_HOME: /opt/hostedtoolcache/jdk",
        "##[endgroup]",
        "start",
        "error: cannot find symbol",
        "##[error]Process completed with exit code 1.",
    )

    def test_gha(self) -> None:
        """A failed step's script and shell are found, and a step that succeeded is not."""
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(self.GHA_LOG),
            [
                rerun_failed_ci.FailedStep(
                    "Run echo start", "/usr/bin/bash -e {0}", "echo start\n  ./gradlew build"
                )
            ],
        )

    def test_gha_labeled(self) -> None:
        """Each step that `gh` labels failed, and its label is its name."""
        log = "".join(
            f"build\t{step}\t{line}"
            for step, line in [
                ("Check out", "##[group]Run actions/checkout@v4\n"),
                ("Check out", "##[endgroup]\n"),
                ("Check out", "##[error]cannot fetch\n"),
                ("Build", "##[group]Run ./gradlew build\n"),
                ("Build", "^[[36;1m./gradlew build^[[0m\n"),
                ("Build", "shell: /usr/bin/bash -e {0}\n"),
                ("Build", "##[endgroup]\n"),
                ("Build", "Test failed\n"),
            ]
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep("Check out", None, None),
                rerun_failed_ci.FailedStep("Build", "/usr/bin/bash -e {0}", "./gradlew build"),
            ],
        )

    def test_gha_script_group(self) -> None:
        """A group that a script opens, as with "::group::Run unit tests", is not a step."""
        log = gha_log(
            "##[group]Run ./ci.sh",
            "^[[36;1m./ci.sh^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run unit tests",
            "> Task :test FAILED",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
        )
        expected = [rerun_failed_ci.FailedStep("Run ./ci.sh", "/usr/bin/bash -e {0}", "./ci.sh")]
        self.assertEqual(rerun_failed_ci.gha_failed_steps(log), expected)
        labeled = "".join(f"build\tRun ./ci.sh\t{line}\n" for line in log.splitlines())
        self.assertEqual(rerun_failed_ci.gha_failed_steps(labeled), expected)

    def test_gha_empty_script_group(self) -> None:
        """An empty group that a script opens, as with "::group::Run lint", is not a step."""
        log = gha_log(
            "##[group]Run ./ci.sh",
            "^[[36;1m./ci.sh^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run lint",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Run ./ci.sh", "/usr/bin/bash -e {0}", "./ci.sh")],
        )
        # The empty header of a step that runs an action that has no inputs is a step.
        action = gha_log(
            "##[group]Run org/checker@v1", "##[endgroup]", "##[error]checker found 2 problems"
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(action),
            [rerun_failed_ci.FailedStep("Run org/checker@v1", None, None)],
        )

    def test_gha_labeled_earlier_step(self) -> None:
        """Lines of the step before, labeled with a failed step's name, do not name its script."""
        log = "".join(
            f"build\tBuild\t{line}\n"
            for line in [
                "##[group]Run chmod +x gradlew",
                "^[[36;1mchmod +x gradlew^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[group]Run ./gradlew build",
                "^[[36;1m./gradlew build^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[error]Process completed with exit code 1.",
                "##[group]Run actions/upload-artifact@v4",
                "with:",
                "  path: build/reports",
                "##[endgroup]",
            ]
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Build", "/usr/bin/bash -e {0}", "./gradlew build")],
        )

    def test_gha_multiline_input(self) -> None:
        """A step whose action has a multi-line input, which is not indented, is a step."""
        lines = [
            "##[group]Run ./gradlew assemble",
            "^[[36;1m./gradlew assemble^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run actions/github-script@v7",
            "with:",
            "  script: const x = 1;",
            "console.log(x);",
            "",
            "  github-token: ***",
            "##[endgroup]",
            "##[error]Unhandled error",
        ]
        expected = rerun_failed_ci.FailedStep("Script", None, None)
        labeled = "".join(f"build\tScript\t{line}\n" for line in lines)
        self.assertEqual(rerun_failed_ci.gha_failed_steps(labeled), [expected])
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(gha_log(*lines)),
            [expected._replace(step="Run actions/github-script@v7")],
        )

    def test_gha_labeled_earlier_annotation(self) -> None:
        """An "::error::" of the step before does not name a failed step's script."""
        log = "".join(
            f"build\tTest\t{line}\n"
            for line in [
                "##[group]Run ./lint",
                "^[[36;1m./lint^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[error]style problem",
                "##[group]Run ./gradlew test",
                "^[[36;1m./gradlew test^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[error]Process completed with exit code 1.",
            ]
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Test", "/usr/bin/bash -e {0}", "./gradlew test")],
        )

    def test_gha_cleanup(self) -> None:
        """An error in the steps that clean up after a job's steps fails no step."""
        log = gha_log(
            "##[group]Run ./gradlew build",
            "^[[36;1m./gradlew build^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
            "##[group]Run actions/upload-artifact@v4",
            "with:",
            "  path: build/reports",
            "##[endgroup]",
            "Artifact uploaded",
            "Post job cleanup.",
            "##[error]cannot remove the cache",
            "Cleaning up orphan processes",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Run ./gradlew build", "/usr/bin/bash -e {0}", "./gradlew build"
                )
            ],
        )

    def test_gha_caret_in_script(self) -> None:
        """A script's text that looks like a color code in caret notation is kept."""
        log = gha_log(
            "##[group]Run grep -q '^[[:space:]]*$' f",
            "^[[36;1mgrep -q '^[[:space:]]*$' f^[[0m",
            "^[[36;1m[[ $x =~ ^[[:digit:]]+$ ]]^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Run grep -q '^[[:space:]]*$' f",
                    "/usr/bin/bash -e {0}",
                    "grep -q '^[[:space:]]*$' f\n[[ $x =~ ^[[:digit:]]+$ ]]",
                )
            ],
        )

    def test_gha_empty_local_action_group(self) -> None:
        """An empty group that a script opens with the name of a local action is not a step."""
        log = gha_log(
            "##[group]Run ./ci.sh",
            "^[[36;1m./ci.sh^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run ./scripts/lint.sh",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
        )
        expected = rerun_failed_ci.FailedStep("Run ./ci.sh", "/usr/bin/bash -e {0}", "./ci.sh")
        self.assertEqual(rerun_failed_ci.gha_failed_steps(log), [expected])
        # In lines that `gh` labels with a step's name, such a group might be the header
        # of the failed step, which runs a local action, so the script is not known.
        labeled = "".join(f"build\tCI\t{line}\n" for line in log.splitlines())
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(labeled),
            [rerun_failed_ci.FailedStep("CI", None, None)],
        )

    def test_gha_labeled_earlier_step_local_action(self) -> None:
        """A failed step that runs a local action without inputs does not get a script."""
        log = "".join(
            f"build\tBuild\t{line}\n"
            for line in [
                "##[group]Run chmod +x gradlew",
                "^[[36;1mchmod +x gradlew^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[group]Run ./.github/actions/build",
                "##[endgroup]",
                "##[error]build failed",
            ]
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log), [rerun_failed_ci.FailedStep("Build", None, None)]
        )

    def test_gha_unclosed_script_group(self) -> None:
        """A group that a failed script opens and does not close does not end at a later step."""
        log = gha_log(
            "##[group]Run ./ci.sh",
            "^[[36;1m./ci.sh^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[group]Run unit tests",
            "> Task :test FAILED",
            "##[error]Process completed with exit code 1.",
            "##[group]Run cat report",
            "^[[36;1mcat report^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Run ./ci.sh", "/usr/bin/bash -e {0}", "./ci.sh")],
        )

    def test_gha_windows_crash(self) -> None:
        """A script that crashes on Windows, with a negative exit code, failed."""
        log = gha_log(
            "##[group]Run ./test.exe",
            "^[[36;1m./test.exe^[[0m",
            "shell: C:\\Program Files\\PowerShell\\7\\pwsh.EXE -command \". '{0}'\"",
            "##[endgroup]",
            "##[error]Process completed with exit code -1073741819.",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Run ./test.exe",
                    "C:\\Program Files\\PowerShell\\7\\pwsh.EXE -command \". '{0}'\"",
                    "./test.exe",
                )
            ],
        )

    def test_gha_labeled_same_name(self) -> None:
        """Consecutive failed steps that have the same name are each recorded."""
        log = "".join(
            f"build\tLint\t{line}\n"
            for script in ["./a.sh", "./b.sh"]
            for line in [
                f"##[group]Run {script}",
                f"^[[36;1m{script}^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "##[error]Process completed with exit code 1.",
            ]
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep("Lint", "/usr/bin/bash -e {0}", "./a.sh"),
                rerun_failed_ci.FailedStep("Lint", "/usr/bin/bash -e {0}", "./b.sh"),
            ],
        )

    def test_gha_action_error_annotation(self) -> None:
        """An action step that reports an error, followed by a step that failed, did not fail."""
        log = gha_log(
            "##[group]Run org/lint@v1",
            "with:",
            "  strict: true",
            "##[endgroup]",
            "##[error]style problem",
            "##[group]Run ./gradlew build",
            "^[[36;1m./gradlew build^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[error]Process completed with exit code 1.",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Run ./gradlew build", "/usr/bin/bash -e {0}", "./gradlew build"
                )
            ],
        )

    def test_gha_labeled_timed_out_without_header(self) -> None:
        """A labeled step with no header that ran longer than its time limit timed out."""
        log = (
            "build\tTest\tTesting\n"
            "build\tTest\t##[error]The action 'Test' has timed out after 30 minutes.\n"
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Test", None, None, timed_out=True, last_lines=("Testing",)
                )
            ],
        )

    def test_gha_labeled_carriage_return(self) -> None:
        """A carriage return in a step's output does not hide the label of the step."""
        log = (
            "build\tBuild\t##[group]Run ./gradlew build\n"
            "build\tBuild\tshell: /usr/bin/bash -e {0}\n"
            "build\tBuild\t##[endgroup]\n"
            "build\tBuild\tDownloading 50%\rDone\n"
            "build\tBuild\t##[error]Process completed with exit code 1.\n"
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Build", "/usr/bin/bash -e {0}", "")],
        )

    def test_gha_step_timed_out(self) -> None:
        """A step that ran longer than its own time limit has no script, and it timed out."""
        lines = [
            "##[group]Run ./gradlew test",
            "^[[36;1m./gradlew test^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[error]The action 'Test' has timed out after 30 minutes.",
        ]
        expected = rerun_failed_ci.FailedStep("Test", None, None, timed_out=True)
        labeled = "".join(f"build\tTest\t{line}\n" for line in lines)
        self.assertEqual(rerun_failed_ci.gha_failed_steps(labeled), [expected])
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(gha_log(*lines)),
            [expected._replace(step="Run ./gradlew test")],
        )

    def test_gha_error_annotation(self) -> None:
        """A script step that reports an error but exits with status 0 did not fail."""
        log = gha_log(
            "##[group]Run ./lint",
            "^[[36;1m./lint^[[0m",
            "shell: /usr/bin/bash -e {0}",
            "##[endgroup]",
            "##[error]style problem",
        )
        self.assertEqual(rerun_failed_ci.gha_failed_steps(log), [])

    def test_gha_action(self) -> None:
        """A failed step that runs an action has no script."""
        log = gha_log(
            "##[group]Run org/checker@v1",
            "with:",
            "  strict: true",
            "##[endgroup]",
            "##[error]checker found 2 problems",
        )
        self.assertEqual(
            rerun_failed_ci.gha_failed_steps(log),
            [rerun_failed_ci.FailedStep("Run org/checker@v1", None, None)],
        )

    def test_azure(self) -> None:
        """A failed task's script is found, and bash runs it."""
        log = (
            "2026-12-03T13:36:28.4940402Z ##[section]Starting: Run tests\n"
            "2026-12-03T13:36:28.4940402Z Generating script.\n"
            "2026-12-03T13:36:28.4940402Z Script contents:\n"
            "2026-12-03T13:36:28.4940402Z ./gradlew test\n"
            "2026-12-03T13:36:28.4940402Z ========================== Starting Command Output"
            " ===========================\n"
            "2026-12-03T13:36:28.4940402Z [command]/usr/bin/bash --noprofile --norc"
            " /home/vsts/work/_temp/0b6f.sh\n"
            "2026-12-03T13:36:28.4940402Z error: cannot find symbol\n"
        )
        self.assertEqual(
            rerun_failed_ci.azure_failed_steps(log),
            [
                rerun_failed_ci.FailedStep(
                    "Run tests", "/usr/bin/bash --noprofile --norc {0}", "./gradlew test"
                )
            ],
        )
        # A script that bash does not run has no shell.
        windows = log.replace(
            "[command]/usr/bin/bash --noprofile --norc /home/vsts/work/_temp/0b6f.sh",
            "D:\\a\\_temp\\0b6f.cmd",
        )
        self.assertEqual(
            rerun_failed_ci.azure_failed_steps(windows),
            [rerun_failed_ci.FailedStep("Run tests", None, None)],
        )
        # A task that is not a script has no script, even if another task has one.
        gradle = "2026-12-03T13:36:28.4940402Z ##[section]Starting: Gradle\nBUILD FAILED\n"
        self.assertEqual(
            rerun_failed_ci.azure_failed_steps(gradle + log),
            [
                rerun_failed_ci.FailedStep("Gradle", None, None),
                rerun_failed_ci.FailedStep(
                    "Run tests", "/usr/bin/bash --noprofile --norc {0}", "./gradlew test"
                ),
            ],
        )
        # A task that ran longer than its time limit has no script, and it timed out.
        self.assertEqual(
            rerun_failed_ci.azure_failed_steps(
                log + "2026-12-03T13:36:28.4940402Z ##[error]The task has timed out.\n"
            ),
            [
                rerun_failed_ci.FailedStep(
                    "Run tests",
                    None,
                    None,
                    timed_out=True,
                    last_lines=("error: cannot find symbol",),
                )
            ],
        )
        # A log that shows no task has no failed step.
        self.assertEqual(rerun_failed_ci.azure_failed_steps("error: cannot find symbol"), [])
        # A job that ran longer than its time limit has a timed-out step.
        self.assertEqual(
            rerun_failed_ci.azure_failed_steps(
                log + "The job running on agent Azure Pipelines 3 ran longer than the maximum"
                " time of 60 minutes."
            ),
            [rerun_failed_ci.TIMED_OUT_STEP],
        )

    def test_circleci(self) -> None:
        """A failed step's "#!" line gives its shell."""
        step = rerun_failed_ci.circleci_failed_step
        self.assertEqual(
            step("test", {"status": "failed", "bash_command": "#!/bin/bash -eo pipefail\nmake"}),
            rerun_failed_ci.FailedStep("test", "/bin/bash -eo pipefail {0}", "make"),
        )
        self.assertEqual(
            step("test", {"status": "failed", "bash_command": "make"}),
            rerun_failed_ci.FailedStep("test", rerun_failed_ci.CIRCLECI_DEFAULT_SHELL, "make"),
        )
        # A step that ran no script has no script.
        self.assertEqual(
            step("checkout", {"status": "failed"}),
            rerun_failed_ci.FailedStep("checkout", None, None),
        )
        # A step that ran longer than its time limit has no script, and it timed out.
        self.assertEqual(
            step("test", {"status": "timedout", "bash_command": "make"}),
            rerun_failed_ci.FailedStep("test", None, None, timed_out=True),
        )
        # A step that has no name has None as its name.
        self.assertEqual(
            rerun_failed_ci.circleci_failed_steps(
                "gh/org/repo",
                1,
                {"steps": [{"actions": [{"status": "failed", "bash_command": "make"}]}]},
            ),
            [rerun_failed_ci.FailedStep(None, rerun_failed_ci.CIRCLECI_DEFAULT_SHELL, "make")],
        )


class LastLinesTest(unittest.TestCase):
    """Tests of last_lines, and of the last lines of the steps of a job's log."""

    def test_last_lines(self) -> None:
        """The last 5 nonblank lines of a step's output are its last lines."""
        self.assertEqual(
            rerun_failed_ci.last_lines(
                ["a", "b", "c", "CI_INFO=/x/y", "", " SIGHUP received.", "Redirecting output", ""]
            ),
            ("b", "c", "CI_INFO=/x/y", "SIGHUP received.", "Redirecting output"),
        )
        self.assertIsNone(rerun_failed_ci.last_lines(["", "##[error]The operation was canceled."]))

    def test_stopped(self) -> None:
        """The lines after the CI service stopped the step are not among the last lines."""
        for report in [
            "##[error]The operation was canceled.",
            "##[error]The action 'Test' has timed out after 30 minutes.",
            "##[error]The task has timed out.",
            "Too long with no output (exceeded 10m0s): context deadline exceeded",
        ]:
            with self.subTest(report=report):
                self.assertEqual(
                    rerun_failed_ci.last_lines(["Running test 7", report, "Cleaning up"]),
                    ("Running test 7",),
                )

    def test_output_mentions_timeout(self) -> None:
        """A step's own output that looks like a report of a timeout does not end the output."""
        output = (
            "The job ran longer than the maximum time of 5 minutes.",
            "echo '##[error]The operation was canceled.'",
            "##[error]The operation was canceled.",
            "Running test 7",
        )
        self.assertEqual(
            rerun_failed_ci.last_lines([*output, "##[error]The operation was canceled."]), output
        )

    def test_gha_each_step(self) -> None:
        """Each GitHub Actions step that timed out has the last lines of its own output."""
        log = "".join(
            f"build\t{name}\t{line}\n"
            for name in ("A", "B")
            for line in [
                f"##[group]Run ./{name}",
                f"./{name}",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                f"output of {name}",
                f"##[error]The action '{name}' has timed out after 30 minutes.",
            ]
        )
        self.assertEqual(
            [step.last_lines for step in rerun_failed_ci.gha_failed_steps(log)],
            [("output of A",), ("output of B",)],
        )

    def test_azure_each_task(self) -> None:
        """Each Azure Pipelines task that timed out has the last lines of its own output."""
        log = "".join(
            f"##[section]Starting: {name}\n1\n2\n3\n4\noutput of {name}\n"
            "##[error]The task has timed out.\n"
            for name in ("A", "B")
        )
        self.assertEqual(
            [step.last_lines for step in rerun_failed_ci.azure_failed_steps(log)],
            [("1", "2", "3", "4", "output of A"), ("1", "2", "3", "4", "output of B")],
        )


class GhaJobLogTest(unittest.TestCase):
    """Tests for gha_job_log."""

    def test_carriage_return(self) -> None:
        """The text before a carriage return is a line of the log, which can be examined."""
        log = "build\tTest\tCould not resolve host: github.com\rRetrying...\n"
        self.assertEqual(
            rerun_failed_ci.gha_job_log(log, None).text,
            "Could not resolve host: github.com\nRetrying...",
        )


class JobLogTextTest(unittest.TestCase):
    """Tests for job_log_text, and for how its result affects the examination of a job."""

    RESET = "curl: (56) Recv failure: Connection reset by peer"
    LOST = "The runner has received a shutdown signal."
    CRASH = (
        "  ; The Checker Framework crashed.  Please report the crash.\n"
        "  Compilation unit: /src/A.java\n"
        "  Exception: java.lang.ClassCastException: x\n"
    )

    def test_errors(self) -> None:
        """An error is appended unless the log shows it or it reports a runner failure."""
        time = "2026-10-31T13:39:57.3265176Z "
        for log, error, appended in [
            ("output", self.RESET, True),
            ("", self.RESET, True),
            (f"##[error]{self.RESET}\noutput", self.RESET, False),
            (f"{time}##[error]{self.RESET}\r\n{time}output", self.RESET, False),
            # The job printed the message, but the log does not show the error.
            (f"{self.RESET}\noutput", self.RESET, True),
            # The log shows a different error.
            (f"##[error]{self.RESET} again", self.RESET, True),
            ("##[error]a\nb\noutput", "a\nb", False),
            (f"{time}##[error]a\n{time}b\n{time}output", "a\nb", False),
            ("##[error]a\nc\noutput", "a\nb", True),
            (f"##[error]{self.LOST}\noutput", self.LOST, True),
        ]:
            with self.subTest(log=log, error=error):
                self.assertEqual(
                    rerun_failed_ci.job_log_text(log, [error]),
                    f"{log}\n{error}".lstrip() if appended else log,
                )

    def test_early_error(self) -> None:
        """An error that the log shows before a crash does not make the job transient."""
        early = f"##[error]{self.RESET}\n{self.CRASH}"
        for log, error, expected in [
            (early, self.RESET, None),
            # Only the CI service reports the error, so it can have followed the crash.
            (self.CRASH, self.RESET, self.RESET),
            (f"##[error]{self.LOST}\n{self.CRASH}", self.LOST, self.LOST),
        ]:
            job = {"id": "j", "type": "Job", "result": "failed"}
            task = {
                "id": "t",
                "parentId": "j",
                "type": "Task",
                "result": "failed",
                "log": {"id": 1},
                "issues": [{"type": "error", "message": error}],
            }
            with mock.patch.object(ci_build, "azure_get", return_value=log):
                azure = rerun_failed_ci.azure_job_log("https://example.com", job, [job, task])
            gha = rerun_failed_ci.gha_job_log(
                "".join(f"build\tTest\t{line}\n" for line in log.splitlines()), [error]
            )
            for service, job_log in [("Azure Pipelines", azure), ("GitHub Actions", gha)]:
                with self.subTest(service=service, log=log):
                    self.assertEqual(job_log.errors, (error,))
                    self.assertEqual(rerun_failed_ci.examine_job_log(job_log).transient, expected)


class ExamineJobLogTest(unittest.TestCase):
    """Tests for examine_job_log."""

    LOST = "We stopped hearing from agent Azure Pipelines 3."

    def transient(self, log: str, *errors: str) -> str | None:
        """Return what examine_job_log returns as the transient failure of a job.

        Args:
            log: the log of the job.
            errors: the errors that the CI service reports for the job.

        Returns:
            The line that shows the transient failure, or None.
        """
        job_log = rerun_failed_ci.JobLog("\n".join([log, *errors]), read=True, errors=errors)
        return rerun_failed_ci.examine_job_log(job_log).transient

    def test_runner_failure(self) -> None:
        """A runner failure that the CI service reports takes precedence over the log."""
        for log in ["", "Connection reset"]:
            with self.subTest(log=log):
                reason = self.transient(log, "Bash exited with code '1'.", self.LOST)
                self.assertEqual(reason, self.LOST)
                self.assertIsInstance(reason, rerun_failed_ci.RunnerFailure)

    def test_message_in_log(self) -> None:
        """A message of a runner failure in the log shows only that the failure is transient."""
        reason = self.transient(self.LOST, "Bash exited with code '1'.")
        self.assertEqual(reason, self.LOST)
        self.assertNotIsInstance(reason, rerun_failed_ci.RunnerFailure)

    def test_runner_failure_messages(self) -> None:
        """Each message by which a CI service reports a runner failure is recognized."""
        for message in [
            "We stopped hearing from agent Azure Pipelines 3. Verify the agent machine is running.",
            "The job was abandoned because agent did not renew the lock. Ensure agent is running.",
            "The runner has received a shutdown signal. This can happen when the runner stops.",
            "The hosted runner: GitHub Actions 18 lost communication with the server.",
            "The self-hosted runner: my-runner lost communication with the server.",
            "The hosted runner lost communication with the server.",
            "The job was not acquired by Runner of type hosted even after multiple attempts",
        ]:
            with self.subTest(message=message):
                self.assertIsInstance(self.transient("", message), rerun_failed_ci.RunnerFailure)

    def test_message_quoted_in_error(self) -> None:
        """An error that contains a runner failure's message, but not at its start, is no evidence.

        A step of a job can create such an error, as with an "::error::" command.
        """
        for error in [
            f"AssertionError: '{self.LOST}' != ''",
            f"Test failed; its output is:\n{self.LOST}",
        ]:
            for log in ["", "Connection reset"]:
                with self.subTest(error=error, log=log):
                    reason = self.transient(log, error)
                    self.assertIsNotNone(reason)
                    self.assertNotIsInstance(reason, rerun_failed_ci.RunnerFailure)

    def test_other_failure(self) -> None:
        """A compiler's error or a service outage takes precedence over a runner failure."""
        self.assertIsNone(self.transient("Foo.java:3: error: cannot find symbol", self.LOST))
        reason = self.transient(OUTAGE_LOG, self.LOST)
        self.assertRegex(reason or "", rerun_failed_ci.SERVICE_OUTAGE_RE)
        self.assertNotIsInstance(reason, rerun_failed_ci.RunnerFailure)


class ExamineLogTest(unittest.TestCase):
    """Tests for examine_log."""

    def test_formatting_failure(self) -> None:
        """A formatter's message is found, but not in an echoed script or other output."""
        for log, expected in [
            (
                "  The following files had format violations:\n      src/A.java",
                "The following files had format violations:",
            ),
            ("Would reformat: src/a.py\n1 file would be reformatted", "Would reformat: src/a.py"),
            (
                "3 files would be reformatted, 2 files already formatted",
                "3 files would be reformatted, 2 files already formatted",
            ),
            (
                "[warn] Code style issues found in 2 files. Run Prettier with --write to fix.",
                "[warn] Code style issues found in 2 files. Run Prettier with --write to fix.",
            ),
            (
                "a.c:3:5: error: code should be clang-formatted [-Wclang-format-violations]",
                "a.c:3:5: error: code should be clang-formatted [-Wclang-format-violations]",
            ),
            (
                (
                    "ruff format.......Failed\n- hook id: ruff-format\n"
                    "- files were modified by this hook\n\n1 file reformatted"
                ),
                "hook ruff-format modified files",
            ),
            # Spotless, run by Gradle from a local hook, as in typetools/checker-framework.
            (
                (
                    "spotless formatting.......Failed\n\x1b[2m- hook id: gradle-spotless\x1b[0m\n"
                    "\x1b[2m- files were modified by this hook\x1b[0m\n"
                ),
                "hook gradle-spotless modified files",
            ),
            # The same, as `gh run view` prints it, with the escape character in caret
            # notation.
            (
                (
                    "spotless formatting^[[32m.......^[[39m^[[31;7mFailed^[[0m\n"
                    "^[[2m- hook id: gradle-spotless^[[0m\n"
                    "^[[2m- files were modified by this hook^[[0m\n"
                ),
                "hook gradle-spotless modified files",
            ),
            # A hook that is not a formatter.
            (
                (
                    "ruff..............Failed\n- hook id: ruff\n- exit code: 1\n"
                    "- files were modified by this hook\nFound 1 error (1 fixed)."
                ),
                None,
            ),
            ("- files were modified by this hook", None),
            ("Test failed", None),
            (
                (
                    "##[group]Run ./gradlew spotlessCheck || echo 'had format violations'\n"
                    "shell: /usr/bin/bash -e {0}\n##[endgroup]\nTest failed"
                ),
                None,
            ),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).formatting, expected)

    def test_failed_hooks(self) -> None:
        """Each pre-commit or prek hook that failed is named once."""
        for log, expected in [
            (
                (
                    "ruff..............Passed\n"
                    "ruff format.......Failed\n- hook id: ruff-format\n"
                    "- files were modified by this hook\n\n1 file reformatted\n"
                    "shellcheck........Failed\n- hook id: shellcheck\n- exit code: 1\n"
                ),
                "failed hooks: ruff-format, shellcheck",
            ),
            # As `gh run view` prints it, with the escape character in caret notation.
            (
                (
                    "spotless formatting^[[32m.......^[[39m^[[31;7mFailed^[[0m\n"
                    "^[[2m- hook id: gradle-spotless^[[0m\n"
                    "^[[2m- files were modified by this hook^[[0m\n"
                ),
                "failed hooks: gradle-spotless",
            ),
            # A hook that failed in two runs of prek is named once.
            (
                (
                    "ruff..............Failed\n- hook id: ruff\n- exit code: 1\n"
                    "ruff..............Failed\n- hook id: ruff\n- exit code: 1\n"
                ),
                "failed hooks: ruff",
            ),
            # The text names only the hooks that fit in 200 characters, each id whole.
            (
                "".join(f"hook {i}.....Failed\n- hook id: hook-{i:02}\n" for i in range(1, 26)),
                "failed hooks: " + ", ".join(f"hook-{i:02}" for i in range(1, 20)) + ", and 6 more",
            ),
            # With `--verbose`, prek names a hook that passed, too.
            ("ruff..............Passed\n- hook id: ruff\n- duration: 0.1s\n", None),
            ("Test failed\n- hook id: ruff\n", None),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).hooks, expected)

    def test_failed_hooks_suffix(self) -> None:
        """The failed hooks follow the formatting check's failure in the suffix."""
        log = (
            "spotless formatting.......Failed\n- hook id: gradle-spotless\n"
            "- files were modified by this hook\n"
        )
        self.assertEqual(
            rerun_failed_ci.examine_log(log).not_transient_suffix(),
            "; formatting check failed: hook gradle-spotless modified files"
            "; failed hooks: gradle-spotless",
        )

    def test_script_group_named_run(self) -> None:
        """A group that a step's script opens is examined, even a group named "Run ..."."""
        header = "##[group]Run ./ci.sh\n./ci.sh\nshell: /usr/bin/bash -e {0}\n##[endgroup]\n"
        exit_status = "##[error]Process completed with exit code 1.\n"
        for group in ["##[group]Unit tests", "##[group]Run unit tests"]:
            with self.subTest(group=group):
                log = (
                    f"{header}{group}\nCould not resolve host: repo.maven.apache.org\n{exit_status}"
                )
                self.assertEqual(
                    rerun_failed_ci.examine_log(log).transient,
                    "Could not resolve host: repo.maven.apache.org",
                )
                log = f"{header}{group}\nsrc/A.java:3: error: cannot find symbol\n{exit_status}"
                self.assertEqual(
                    rerun_failed_ci.examine_log(log).error,
                    "src/A.java:3: error: cannot find symbol",
                )
                log = f"{header}{group}\nFooTest > testBar() FAILED\nBUILD FAILED\n{exit_status}"
                self.assertFalse(rerun_failed_ci.gha_only_exit_status(log))
        # The step's header itself is not examined.
        self.assertTrue(rerun_failed_ci.gha_only_exit_status(header + exit_status))

    def test_empty_group_named_run(self) -> None:
        """An empty group named "Run ...", as for a local action without inputs, is not examined."""
        log = (
            "##[group]Run ./.github/actions/check\n##[endgroup]\n"
            "##[error]Process completed with exit code 1.\n"
        )
        self.assertEqual(
            rerun_failed_ci.examined_lines(log), ["##[error]Process completed with exit code 1."]
        )
        self.assertTrue(rerun_failed_ci.gha_only_exit_status(log))

    def test_missing_artifacts(self) -> None:
        """The artifacts that Gradle did not find are named, unless a retry might find them."""
        success = "BUILD SUCCESSFUL in 27s\n"

        def failed_build(*artifacts: str) -> str:
            """Return the output of a build that failed because Gradle did not find artifacts.

            Args:
                artifacts: the coordinates of each artifact, such as "org.example:a:1.0".

            Returns:
                The output.
            """
            return (
                "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                "Execution failed for task ':compileJava'.\n"
                "> Could not resolve all files for configuration ':compileClasspath'.\n"
                + "".join(
                    f"   > Could not find {artifact}.\n"
                    "     Searched in the following locations:\n"
                    f"       - https://repo.example.org/{artifact}.pom\n"
                    for artifact in artifacts
                )
                + "\n* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
            )

        a = "org.example:a:1.0-SNAPSHOT"
        b = "org.example:b:2.0"
        compiler_error = (
            "src/A.java:12: error: cannot find symbol\n\n"
            "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
            "Execution failed for task ':compileJava'.\n"
            "> Compilation failed; see the compiler error output for details.\n\n"
            "* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
        )
        for log, expected in [
            (failed_build(a), a),
            (failed_build(a, b), f"{a}, {b}"),
            (success + failed_build(a), a),
            # A script built several projects.  Two attempts to build one of them failed, and
            # then the build of another one succeeded.
            (failed_build(a) + failed_build(a) + success, a),
            (failed_build(a) + failed_build(a) + success + failed_build(b), f"{a}, {b}"),
            # The successful build might be a retry of the failed one.
            (failed_build(a) + success, None),
            (failed_build(a) + failed_build(b) + success, None),
            # The last build might be a retry that found the artifact and then failed for
            # another reason.
            (failed_build(a) + compiler_error, None),
            (failed_build(a) + failed_build(b), b),
            (failed_build(a) + failed_build(a) + compiler_error, a),
            # One build can report the same artifact for several tasks.
            (failed_build(a, a) + success, None),
            # What Gradle did not find is not an artifact.
            (
                (
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "A problem occurred evaluating root project 'x'.\n"
                    "> Could not find method foo().\n* Try:"
                ),
                None,
            ),
            # A program other than Gradle printed the line.
            (f"> Could not find {a}.\nexit status 1", None),
        ]:
            with self.subTest(log=log):
                self.assertEqual(
                    rerun_failed_ci.examine_log(log).missing_artifacts,
                    expected and f"Gradle did not find {expected}",
                )

    def test_rejected_dependencies(self) -> None:
        """examine_log names each dependency that requires a newer Java than the build targets."""
        a = rejected_dependency_log("org.example:a:1.0-SNAPSHOT:20261229.201611-2")
        a_rejected = rerun_failed_ci.RejectedDependency(
            "org.example:a:1.0-SNAPSHOT:20261229.201611-2", required="21", target="17"
        )
        b = rejected_dependency_log("org.example:b:2.0", required=25, target=21)
        b_rejected = rerun_failed_ci.RejectedDependency(
            "org.example:b:2.0", required="25", target="21"
        )
        success = "BUILD SUCCESSFUL in 27s\n"
        for log, expected in [
            (a, (a_rejected,)),
            (a + b, (a_rejected, b_rejected)),
            # Several tasks use the same dependency.
            (a + a, (a_rejected,)),
            # A script ran Gradle again after the build failed, as to build another project.
            (a + success, (a_rejected,)),
            # A program other than Gradle printed the line.
            (next(line for line in a.splitlines() if "is only compatible" in line), ()),
            (success, ()),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).rejected_dependencies, expected)
        self.assertIn(
            "; Gradle rejected org.example:a:1.0-SNAPSHOT:20261229.201611-2 (requires Java 21, but"
            " the build targets Java 17), org.example:b:2.0 (requires Java 25, but the build"
            " targets Java 21)",
            rerun_failed_ci.examine_log(a + b).not_transient_suffix(),
        )

    def test_rejected_dependency_and_transient(self) -> None:
        """Only a transient failure after Gradle's report of a rejection makes a job transient."""
        rejection = rejected_dependency_log("org.example:a:1.0")
        transient = "curl: (56) Recv failure: Connection reset by peer"
        # Gradle reports another failure after the rejection, as it does with `--continue`.
        both = rejection.replace(
            "BUILD FAILED",
            f"* What went wrong:\n> {transient}\n\n* Try:\n> Run it.\n\nBUILD FAILED",
        )
        # The log ends before Gradle's report does.
        unfinished = rejection.partition("* Try:")[0]
        # A script prints the line that reports the rejection, outside Gradle's report.
        line = next(s for s in rejection.splitlines() if "is only compatible with" in s)
        for log, expected in [
            (f"{transient}\n{rejection}", None),
            (both, None),
            (f"{transient}\n{unfinished}", None),
            (f"{rejection}{transient}\n", transient),
            (f"{rejection}BUILD SUCCESSFUL in 27s\n{transient}\n", transient),
            (f"{rejection}{transient}\n{rejection}", None),
            (f"{rejection}{line}\n{transient}\n", transient),
            (f"{rejection}{transient}\n{line}\n", transient),
            (f"{transient}\n{rejection}{line}\n", None),
            (f"{transient}\n", transient),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).transient, expected)

    def test_rejected_dependency_and_missing_artifact(self) -> None:
        """A missing artifact that exists now is transient only after a rejection's report."""
        rejection = rejected_dependency_log("org.example:a:1.0")
        gradle = (
            "FAILURE: Build failed with an exception.\n\n"
            f"{OPTIONS_NOT_FOUND}\n\n* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
        )
        maven = f"{CLEAN_PLUGIN_NOT_FOUND}\n"
        with mock.patch.object(rerun_failed_ci, "serves_file", return_value=True):
            for missing in (gradle, maven):
                with self.subTest(missing=missing):
                    expected = rerun_failed_ci.examine_log(missing).transient
                    self.assertIsNotNone(expected)
                    self.assertEqual(
                        rerun_failed_ci.examine_log(rejection + missing).transient, expected
                    )
                    self.assertIsNone(rerun_failed_ci.examine_log(missing + rejection).transient)

    def test_rejected_dependency_and_slow_typechecking(self) -> None:
        """A slow.typechecking warning is transient only after a rejection's report."""
        rejection = rejected_dependency_log("org.example:a:1.0")
        slow = (
            "src/A.java:1: warning: [slow.typechecking] Type-checking took too long\n"
            "error: warnings found and -Werror specified\n"
        )
        expected = rerun_failed_ci.examine_log(slow).transient
        self.assertIsNotNone(expected)
        self.assertEqual(rerun_failed_ci.examine_log(rejection + slow).transient, expected)
        self.assertIsNone(rerun_failed_ci.examine_log(slow + rejection).transient)

    def test_gradle_failure(self) -> None:
        """Gradle's report of why the last run of Gradle failed is summarized."""
        compiler_error = (
            "/src/CFAbstractStore.java:1220: error: [interning:not.interned] attempting to use"
            " a non-@Interned comparison operand"
        )
        werror_warning = (
            "/src/A.java:12: warning: [ReferenceEquality] Comparison using reference equality"
            " instead of value equality"
        )
        for log, expected in [
            # The compiler error, not the warning or the "> " line, is the detail.
            (
                (
                    "/src/A.java:3: warning: [deprecation] f() is deprecated\n"
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':framework:checkInterning' (registered in build"
                    " file 'build.gradle').\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /src/A.java:3: warning: [deprecation] f() is deprecated\n"
                    f"  {compiler_error}\n  2 errors\n\n* Try:\n> Run with --scan."
                ),
                (
                    f"Gradle task :framework:checkInterning failed: {compiler_error}; the"
                    " compiler reported 2 errors"
                ),
            ),
            # Under -Werror, the report quotes an error but not a warning that -Werror made
            # an error; the compiler's counts show the warning, as in a GitHub Actions job
            # of typetools/checker-framework.
            (
                (
                    "/src/B.java:2222: warning: [interning:unnecessary.equals] use of .equals"
                    " can be safely replaced by ==/!=\n"
                    "error: warnings found and -Werror specified\n\n"
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':framework:checkInterning'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    f"  {compiler_error}\n        return previous == right;\n"
                    "               ^\n  2 errors\n  1 warning\n\n* Try:"
                ),
                (
                    f"Gradle task :framework:checkInterning failed: {compiler_error}; the"
                    " compiler reported 2 errors, 1 warning"
                ),
            ),
            # The detail is truncated, but not the compiler's counts.
            (
                (
                    "* What went wrong:\nExecution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    f"  /src/A.java:1: error: {'x' * 400}\n  3 errors\n\n* Try:"
                ),
                (
                    f"{'Gradle task :compileJava failed: /src/A.java:1: error: ' + 'x' * 400}"[
                        : 300 - len("; the compiler reported 3 errors")
                    ]
                    + "; the compiler reported 3 errors"
                ),
            ),
            # A warning that -Werror made an error is the detail, as in a CircleCI job of
            # randoop/randoop.
            (
                (
                    f"{werror_warning}\n  if (a == b) {{\n"
                    "error: warnings found and -Werror specified\n1 error\n1 warning\n\n"
                    "> Task :compileJava FAILED\n\n"
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':compileJava' (registered by plugin class"
                    " 'org.gradle.api.plugins.JavaBasePlugin').\n"
                    "> Compilation failed; see the compiler output below.\n"
                    f"  {werror_warning}\n      if (a == b) {{\n"
                    "      (see https://errorprone.info/bugpattern/ReferenceEquality)\n"
                    "  1 error\n  1 warning\n\n* Try:\n> Run with --scan."
                ),
                f"Gradle task :compileJava failed: {werror_warning}",
            ),
            # A slow.typechecking warning, which only shows how busy the CI machine was, is
            # not the detail when another warning made the build fail under -Werror, and it
            # does not count as a hidden diagnostic.
            (
                (
                    "/src/B.java:201: warning: [compilermessages:slow.typechecking]"
                    " typechecking took 48 seconds\n"
                    f"{werror_warning}\n"
                    "error: warnings found and -Werror specified\n1 error\n2 warnings\n\n"
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /src/B.java:201: warning: [compilermessages:slow.typechecking]"
                    " typechecking took 48 seconds\n"
                    f"  {werror_warning}\n  1 error\n  2 warnings\n\n* Try:"
                ),
                f"Gradle task :compileJava failed: {werror_warning}",
            ),
            # Beside a slow.typechecking warning, a second real warning is a hidden
            # diagnostic.
            (
                (
                    "error: warnings found and -Werror specified\n1 error\n3 warnings\n\n"
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /src/B.java:201: warning: [compilermessages:slow.typechecking]"
                    " typechecking took 48 seconds\n"
                    f"  {werror_warning}\n"
                    "  /src/C.java:7: warning: [ReferenceEquality] Comparison using"
                    " reference equality instead of value equality\n"
                    "  1 error\n  3 warnings\n\n* Try:"
                ),
                (
                    f"Gradle task :compileJava failed: {werror_warning}; the compiler reported"
                    " 1 error, 3 warnings"
                ),
            ),
            # Without -Werror, a warning is not the detail.
            (
                (
                    "* What went wrong:\nExecution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    f"  {werror_warning}\n  1 warning\n\n* Try:"
                ),
                (
                    "Gradle task :compileJava failed: Compilation failed; see the compiler output"
                    " below."
                ),
            ),
            # Without a compiler error, the first "> " line is the detail.
            (
                (
                    "* What went wrong:\nExecution failed for task ':checker:test'.\n"
                    "> There were failing tests. See the report at: file:///r/index.html\n"
                    "* Try:"
                ),
                (
                    "Gradle task :checker:test failed: There were failing tests. See the report"
                    " at: file:///r/index.html"
                ),
            ),
            # The name of a file in the workspace is relative to the workspace.
            (
                (
                    "* What went wrong:\nExecution failed for task ':checker:test'.\n"
                    "> There were failing tests. See the report at:"
                    " file:///home/runner/work/repo/repo/checker/build/reports/index.html\n"
                    "* Try:"
                ),
                (
                    "Gradle task :checker:test failed: There were failing tests. See the report"
                    " at: checker/build/reports/index.html"
                ),
            ),
            (
                (
                    "* What went wrong:\nExecution failed for task ':compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /__w/1/s/src/A.java:3: error: cannot find symbol\n  1 error\n\n* Try:"
                ),
                "Gradle task :compileJava failed: src/A.java:3: error: cannot find symbol",
            ),
            (
                (
                    "* What went wrong:\n"
                    "Could not compile build file '/root/project/checker/build.gradle'.\n"
                    "> startup failed:\n"
                    "  build file '/root/project/checker/build.gradle': 3: unexpected token\n\n"
                    "* Try:"
                ),
                (
                    "Gradle build failed: Could not compile build file 'checker/build.gradle':"
                    " startup failed:"
                ),
            ),
            # The name of a file outside the workspace is unchanged.
            (
                (
                    "* What went wrong:\n"
                    "Could not read '/home/runner/work/repo/other/x' or"
                    " https://example.com/root/project/y.\n\n* Try:"
                ),
                (
                    "Gradle build failed: Could not read '/home/runner/work/repo/other/x' or"
                    " https://example.com/root/project/y."
                ),
            ),
            # A report that names no task.
            (
                (
                    "* What went wrong:\nA problem occurred evaluating root project 'x'.\n"
                    "> Could not find method foo().\n* Try:"
                ),
                (
                    "Gradle build failed: A problem occurred evaluating root project 'x': Could not"
                    " find method foo()."
                ),
            ),
            # A period or colon at the end of the first line is omitted before the detail.
            (
                (
                    "* What went wrong:\nPlugin [id: 'x'] was not found in any of the following"
                    " sources:\n\n- Gradle Core Plugins\n> Some other problem."
                ),
                (
                    "Gradle build failed: Plugin [id: 'x'] was not found in any of the following"
                    " sources: Some other problem."
                ),
            ),
            # A report with no details.
            ("* What went wrong:\nExecution failed for task ':jar'.", "Gradle task :jar failed"),
            # A line of a Javadoc comment that the compiler echoes does not end the block.
            (
                (
                    "* What went wrong:\nExecution failed for task ':framework:compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /src/A.java:5: warning: no @param for x\n"
                    "       * Returns the thing.\n"
                    f"  {compiler_error}\n* Try:"
                ),
                f"Gradle task :framework:compileJava failed: {compiler_error}",
            ),
            # Nor does one that starts with the name of a section.
            (
                (
                    "* What went wrong:\nExecution failed for task ':framework:compileJava'.\n"
                    "> Compilation failed; see the compiler output below.\n"
                    "  /src/A.java:5: warning: no @param for x\n"
                    "       * Try to reconnect.\n"
                    f"  {compiler_error}\n* Try:"
                ),
                f"Gradle task :framework:compileJava failed: {compiler_error}",
            ),
            # A report that a later run of Gradle superseded by succeeding.
            (
                (
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':compileJava'.\n> Could not resolve x.\n"
                    "* Try:\nBUILD FAILED in 3s\nBUILD SUCCESSFUL in 5s\nerror: oops"
                ),
                None,
            ),
            # Only the last report of a run is summarized, as when a script runs Gradle again.
            (
                (
                    "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':compileJava'.\n> Could not resolve x.\n"
                    "* Try:\nFAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                    "Execution failed for task ':checker:test'.\n> There were failing tests.\n"
                    "* Try:"
                ),
                "Gradle task :checker:test failed: There were failing tests.",
            ),
            # Only the first failure is summarized.
            (
                (
                    "* What went wrong:\nExecution failed for task ':a'.\n* Try:\n"
                    "* What went wrong:\nExecution failed for task ':b'.\n* Try:"
                ),
                "Gradle task :a failed",
            ),
            # Only the last run of Gradle by gradlew-retry is examined.
            (
                (
                    "* What went wrong:\nExecution failed for task ':compileJava'.\n"
                    "> Could not resolve all files for configuration ':compileClasspath'.\n"
                    f"{GRADLEW_RETRYING}\nerror: cannot find symbol"
                ),
                None,
            ),
            ("* What went wrong:\n\n* Try:", None),
            ("BUILD FAILED in 3s", None),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).gradle, expected)

    def test_failed_tests(self) -> None:
        """examine_log names the tests that failed in a failed Gradle build."""
        report = (
            "> Task :framework:test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':framework:test'.\n"
            "> There were failing tests. See the report at: file:///r/index.html\n\n* Try:"
        )
        failure = (
            "Gradle task :framework:test failed: There were failing tests. See the report at:"
            " file:///r/index.html"
        )
        for log, expected in [
            # examine_log names each test once, in the order of its first failure, by its
            # class and method if a Gradle test filter can select its method, and by its
            # class alone otherwise.
            (
                (
                    "ValueTest > [/src/tests/value] > run[/src/tests/value] FAILED\n"
                    "    java.lang.AssertionError: 438 out of 439 expected diagnostics were"
                    " found.\n"
                    "org.example.FooTest > testBar() FAILED\n"
                    "RandoopSystemTest > runJDKTest FAILED\n"
                    "org.example.FooTest > testBar() FAILED\n"
                    "ValueTest > testOther() FAILED\n"
                    "SumTest > adds two numbers FAILED\n"
                    "SumTest > testSum(int) > [1] 3 FAILED\n"
                    f"{report}"
                ),
                (
                    "failed tests: ValueTest, org.example.FooTest.testBar,"
                    " RandoopSystemTest.runJDKTest, SumTest"
                ),
            ),
            # examine_log names a class alone, at its first failure, if a Gradle test
            # filter cannot select some failed test of it by its method.
            (
                f"ATest > t() FAILED\nBTest > t() FAILED\nATest > run[1] FAILED\n{report}",
                "failed tests: ATest, BTest.t",
            ),
            # examine_log names a class alone if Gradle reports a failure of the class
            # rather than of one of its methods.
            (
                (
                    "ATest > classMethod FAILED\nBTest > initializationError FAILED\n"
                    f"CTest > t FAILED\n{report}"
                ),
                "failed tests: ATest, BTest, CTest.t",
            ),
            # examine_log names a class alone if Gradle names a failed test of it by a
            # display name that is an identifier, in a class of JUnit 5, but not in a class
            # of JUnit 4.
            (
                (
                    "ATest > Addition FAILED\nATest > testOther() PASSED\n"
                    f"BTest > Addition FAILED\n{report}"
                ),
                "failed tests: ATest, BTest.Addition",
            ),
            # examine_log names at most MAX_FAILED_TESTS tests.
            (
                "".join(f"T{i}Test > t() FAILED\n" for i in range(12)) + report,
                (
                    "failed tests: T0Test.t, T1Test.t, T2Test.t, T3Test.t, T4Test.t, T5Test.t,"
                    " T6Test.t, T7Test.t, T8Test.t, T9Test.t, and 2 more"
                ),
            ),
            # examine_log names only as many tests as fit in 300 characters.
            (
                "".join(f"{'x' * 70}{i}Test > t() FAILED\n" for i in range(6)) + report,
                (
                    "failed tests: "
                    + ", ".join(f"{'x' * 70}{i}Test.t" for i in range(3))
                    + ", and 3 more"
                ),
            ),
            # examine_log omits a test that passed when the build retried it.
            (
                "ATest > t() FAILED\nBTest > t() FAILED\nATest > t() PASSED\n" + report,
                "failed tests: BTest.t",
            ),
            # examine_log names a test that failed in one task, even if a test of the same
            # name passed later in another task, as of another subproject, and it names a
            # test once if it failed in several tasks.
            (
                (
                    "> Task :a:test\nATest > t() FAILED\n> Task :b:test\nATest > t() PASSED\n"
                    f"BTest > t() FAILED\n> Task :c:test\nBTest > t() FAILED\n{report}"
                ),
                "failed tests: ATest.t, BTest.t",
            ),
            # examine_log omits a test that failed in an earlier run of Gradle by
            # gradlew-retry.
            (f"ATest > t() FAILED\n{GRADLEW_RETRYING}\n{report}", None),
            # examine_log omits a test that failed in an earlier build that reported its
            # failure, such as a build that the step's script ran before running Gradle
            # again, as in "./gradlew test || ./gradlew test".
            (
                f"ATest > t() FAILED\n{report}\nBTest > t() FAILED\n{report}",
                "failed tests: BTest.t",
            ),
            # examine_log omits a test that failed in an earlier build that succeeded.
            (f"ATest > t() FAILED\nBUILD SUCCESSFUL in 3s\n{report}", None),
            # examine_log omits a failed test if Gradle reports no failure.
            ("ATest > t() FAILED\nBUILD SUCCESSFUL in 3s", None),
        ]:
            with self.subTest(log=log):
                examination = rerun_failed_ci.examine_log(log)
                self.assertEqual(examination.tests, expected)
                if expected:
                    self.assertEqual(examination.gradle, failure)
                    self.assertEqual(examination.not_transient_suffix(), f"; {failure}; {expected}")

    def test_first_test_failure(self) -> None:
        """examine_log names the first test that failed, and its failure message."""
        report = (
            "> Task :systemTest FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':systemTest'.\n"
            "> There were failing tests. See the results at: file:///r/\n\n* Try:"
        )
        assertion = (
            "    java.lang.AssertionError: Expected methods not covered (given lines adjust"
            " goals in\n"
            "    src/JDKTest.covgoals):\n"
            "      java7.util7.TreeMap.valEquals(java.lang.Object, java.lang.Object) exclude25\n"
            "        at org.junit.Assert.fail(Assert.java:89)\n"
            "        at randoop.main.CoverageChecker.checkCoverage(CoverageChecker.java:491)\n"
        )
        message = (
            "java.lang.AssertionError: Expected methods not covered (given lines adjust goals"
            " in src/JDKTest.covgoals): java7.util7.TreeMap.valEquals(java.lang.Object,"
            " java.lang.Object) exclude25"
        )
        illegal_access = (
            "java.lang.IllegalAccessError: failed to access class"
            " randoop.types.GenericClassTypeTest$NumberOuter from class"
            " randoop.types.ClassOrInterfaceTypeTest"
            " (randoop.types.GenericClassTypeTest$NumberOuter is in unnamed module of loader"
            " 'app'; randoop.types.ClassOrInterfaceTypeTest is in unnamed module of loader"
            " randoop.types.ClassOrInterfaceTypeTest$MissingArgLoader @3c918156)"
        )
        for log, expected in [
            # examine_log reports the message up to the stack trace.
            (
                (
                    f"ATest > t() PASSED\nRandoopSystemTest > runJDKTest FAILED\n{assertion}"
                    f"BTest > t() FAILED\n    java.lang.AssertionError\n{report}"
                ),
                f"RandoopSystemTest > runJDKTest: {message}",
            ),
            # examine_log reports the message after the last report of the first test
            # that failed, skipping a test that passed when the build retried it.
            (
                (
                    "ATest > t() FAILED\n    old\nBTest > t() FAILED\n    first\n"
                    "ATest > t() PASSED\nBTest > t() FAILED\n    second\n\n    later\n"
                    f"{report}"
                ),
                "BTest > t(): second",
            ),
            # examine_log reports at most MAX_TEST_FAILURE_LINES lines of the message,
            # and stops at a line that is not indented.
            (
                "ATest > t() FAILED\n" + "".join(f"    {i}\n" for i in range(9)) + report,
                "ATest > t(): 0 1 2 3 4",
            ),
            # examine_log reports the end of a long line, such as one that ends by naming
            # the class loaders of two classes.
            (
                f"ATest > t() FAILED\n    {illegal_access}\n{report}",
                f"ATest > t(): {illegal_access}",
            ),
            # examine_log truncates the name and the message to 1000 characters in all.
            (
                f"ATest > t() FAILED\n    {'x' * 2000}\n{report}",
                f"ATest > t(): {'x' * 2000}"[:1000],
            ),
            ("ATest > t() FAILED\nnot indented\n" + report, "ATest > t()"),
            # examine_log reports a line of the message that starts with "at" or "#", and
            # stops at a line of a stack trace of any form.
            (
                (
                    "ATest > t() FAILED\n    java.lang.AssertionError: expected\n"
                    "    at least 3 items\n    # of items: 2\n"
                    "        at java.base/java.lang.Thread.run(Thread.java:1583)\n"
                    f"{report}"
                ),
                "ATest > t(): java.lang.AssertionError: expected at least 3 items # of items: 2",
            ),
            (
                "ATest > t() FAILED\n    java.lang.Error: x\n        ... 3 more\n" + report,
                "ATest > t(): java.lang.Error: x",
            ),
            # examine_log stops at a line that is indented less than the message's first
            # line, and at an indented line that reports a test's result.
            (
                "ATest > t() FAILED\n    java.lang.Error: x\n  other output\n" + report,
                "ATest > t(): java.lang.Error: x",
            ),
            (
                "ATest > t() FAILED\n    java.lang.Error: x\n    BTest > t() PASSED\n" + report,
                "ATest > t(): java.lang.Error: x",
            ),
            # examine_log stops at a line of a stack trace whose frame names a module's
            # version, or a Kotlin method whose name has spaces.
            (
                (
                    "ATest > t() FAILED\n    java.lang.AssertionError: x\n"
                    "        at org.junit.jupiter.api@5.10.0/org.junit.Assert.fail"
                    f"(Assert.java:89)\n{report}"
                ),
                "ATest > t(): java.lang.AssertionError: x",
            ),
            (
                (
                    "ATest > adds two numbers() FAILED\n    java.lang.AssertionError: x\n"
                    f"        at ATest.adds two numbers(ATest.kt:3)\n{report}"
                ),
                "ATest > adds two numbers(): java.lang.AssertionError: x",
            ),
            # examine_log gives the location of the first frame in the test's class when
            # the message is only the name of an exception's class.
            (
                (
                    "CheckRepMemberClassTest > testTypesMatch FAILED\n"
                    "    java.lang.AssertionError\n"
                    "        at org.junit.Assert.fail(Assert.java:87)\n"
                    "        at app//randoop.test.CheckRepMemberClassTest.testTypesMatch"
                    f"(CheckRepMemberClassTest.java:177)\n{report}"
                ),
                (
                    "CheckRepMemberClassTest > testTypesMatch: java.lang.AssertionError at"
                    " CheckRepMemberClassTest.java:177"
                ),
            ),
            # It matches a frame of a nested class of the test's class, and a test's class
            # that Gradle names by its fully qualified name.
            (
                (
                    "org.example.ATest > t() FAILED\n    java.lang.AssertionError\n"
                    f"        at org.example.ATest$Inner.check(ATest.java:12)\n{report}"
                ),
                "org.example.ATest > t(): java.lang.AssertionError at ATest.java:12",
            ),
            # It skips a frame of a class in another package that has the same simple name
            # as the test's class, when Gradle names the test's class by its fully
            # qualified name.
            (
                (
                    "org.example.ATest > t() FAILED\n    java.lang.AssertionError\n"
                    "        at app//helpers.ATest.check(ATest.java:9)\n"
                    f"        at app//org.example.ATest.t(ATest.java:40)\n{report}"
                ),
                "org.example.ATest > t(): java.lang.AssertionError at ATest.java:40",
            ),
            # It gives no location if the message has more than the exception's class, or
            # if no frame of the stack trace is in the test's class, or if the frame gives
            # no line number.
            (
                (
                    "ATest > t() FAILED\n    java.lang.AssertionError: x\n"
                    f"        at ATest.t(ATest.java:3)\n{report}"
                ),
                "ATest > t(): java.lang.AssertionError: x",
            ),
            (
                (
                    "ATest > t() FAILED\n    java.lang.AssertionError\n"
                    f"        at BTest.t(BTest.java:3)\n{report}"
                ),
                "ATest > t(): java.lang.AssertionError",
            ),
            (
                (
                    "ATest > t() FAILED\n    java.lang.AssertionError\n"
                    f"        at ATest.t(Unknown Source)\n{report}"
                ),
                "ATest > t(): java.lang.AssertionError",
            ),
            # examine_log names the test whose first failure comes first, even if an
            # earlier line reports that another failed test passed.
            (
                "ATest > t() PASSED\nBTest > t() FAILED\n    b\nATest > t() FAILED\n    a\n"
                + report,
                "BTest > t(): b",
            ),
            # examine_log names a test that failed in one task, even if a test of the same
            # name passed later in another task.
            (
                (
                    "> Task :a:test\nATest > t() FAILED\n    boom\n"
                    f"> Task :b:test\nATest > t() PASSED\n{report}"
                ),
                "ATest > t(): boom",
            ),
            # examine_log finds the build by the lines that are not comments, so a comment
            # that resembles Gradle's report, as `set -o verbose` echoes it, does not hide
            # the build's failed tests.
            (
                f"ATest > t() FAILED\n    a\n{report}\n# FAILURE: Build failed in an echoed script",
                "ATest > t(): a",
            ),
            # examine_log reports no test if Gradle reports no failure.
            ("ATest > t() FAILED\n    message\nBUILD SUCCESSFUL in 3s", None),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).test_failure, expected)

    def test_other_class_failures(self) -> None:
        """examine_log names the first failed test of each other class, up to a limit."""
        report = (
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        for log, expected_first, expected_others in [
            # A single failed class yields no other class.
            (
                "ATest > t() FAILED\n    a\nATest > u() FAILED\n    b\n" + report,
                "ATest > t(): a",
                (),
            ),
            # The classes are in the order of their first failures, and a class appears
            # once, with its first failed test.
            (
                (
                    "BTest > t() FAILED\n    b1\nATest > t() FAILED\n    a1\n"
                    "BTest > u() FAILED\n    b2\nCTest > t() FAILED\n    c1\n" + report
                ),
                "BTest > t(): b1",
                ("ATest > t(): a1", "CTest > t(): c1"),
            ),
            # examine_log names at most MAX_OTHER_CLASS_FAILURES other classes.
            (
                "".join(f"T{i}Test > t() FAILED\n    m{i}\n" for i in range(6)) + report,
                "T0Test > t(): m0",
                tuple(
                    f"T{i}Test > t(): m{i}"
                    for i in range(1, 1 + rerun_failed_ci.MAX_OTHER_CLASS_FAILURES)
                ),
            ),
            # examine_log names no class if Gradle reports no failure.
            ("ATest > t() FAILED\n    a\nBTest > t() FAILED\n    b\nBUILD SUCCESSFUL", None, ()),
        ]:
            with self.subTest(log=log):
                examination = rerun_failed_ci.examine_log(log)
                self.assertEqual(examination.test_failure, expected_first)
                self.assertEqual(examination.other_class_failures, expected_others)

    def test_print_test_failures_added(self) -> None:
        """A line that names the commit that added a test follows the line of each failure."""
        examination = rerun_failed_ci.LogExamination(
            None,
            None,
            None,
            None,
            test_failure="ATest > testA: java.lang.AssertionError",
            other_class_failures=(
                "BTest > testB: java.lang.AssertionError",
                "CTest > testC: java.lang.AssertionError",
            ),
        )
        added = {
            "ATest > testA: java.lang.AssertionError": "ATest.testA was added",
            "CTest > testC: java.lang.AssertionError": "CTest.testC was added",
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            examination.print_test_failures(added.get)
        self.assertEqual(
            output.getvalue(),
            "    first test failure: ATest > testA: java.lang.AssertionError\n"
            "    ATest.testA was added\n"
            "    first failure of another test class: BTest > testB: java.lang.AssertionError\n"
            "    first failure of another test class: CTest > testC: java.lang.AssertionError\n"
            "    CTest.testC was added\n",
        )

    def test_diagnostic_list_summary(self) -> None:
        """examine_log summarizes a list of diagnostics that names several files."""
        report = (
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        unexpected = "".join(
            f"      A.java:{i}: error: [dereference.of.nullable] {'x' * 80}\n" for i in range(7)
        )
        log = (
            "NullnessTest > run[tests/nullness] FAILED\n"
            "    java.lang.AssertionError: 9 out of 9 expected diagnostics were found.\n"
            "    8 unexpected diagnostics were found:\n"
            f"{unexpected}"
            "      B.java:258: error: [array.initializer] incompatible types\n"
            "        at org.junit.Assert.fail(Assert.java:89)\n"
            "      C.java:3: error: [assignment] after the stack trace\n" + report
        )
        failure = rerun_failed_ci.examine_log(log).test_failure
        assert failure is not None
        self.assertTrue(
            failure.endswith("; unexpected diagnostics in A.java (7), B.java (1)"), failure
        )
        # The truncated message omits B.java.
        self.assertNotIn("B.java:", failure)

    def test_diagnostic_list_summaries(self) -> None:
        """diagnostic_list_summaries summarizes each list that names several files."""
        for lines, expected in [
            # A list that names one file yields no summary.
            (["1 unexpected diagnostic was found:", "  A.java:1: error: x"], []),
            (
                [
                    "2 unexpected diagnostics were found:",
                    "  A.java:1: error: x",
                    "  A.java:2: error: y",
                ],
                [],
            ),
            # Each list yields its own summary, in the order of the lists.
            (
                [
                    "2 expected diagnostics were not found:",
                    "  A.java:1: error: (x)",
                    "  B.java:2: warning: (y)",
                    "3 unexpected diagnostics were found:",
                    "  C.java:1: error: x",
                    "  D.java:1: error: x",
                    "  C.java:9: error: x",
                ],
                [
                    "expected diagnostics not found in A.java (1), B.java (1)",
                    "unexpected diagnostics in C.java (2), D.java (1)",
                ],
            ),
            # A list ends at a line that is not indented more than the list's first line.
            (
                [
                    "  2 unexpected diagnostics were found:",
                    "    A.java:1: error: x",
                    "  B.java:1: error: x",
                ],
                [],
            ),
            # A list ends at a stack trace.
            (
                [
                    "2 unexpected diagnostics were found:",
                    "  A.java:1: error: x",
                    "        at org.junit.Assert.fail(Assert.java:89)",
                    "  B.java:1: error: x",
                ],
                [],
            ),
            # A line of a list that is not an item continues the item before it.
            (
                [
                    "3 unexpected diagnostics were found:",
                    "  A.java:1: error: (x) found: int",
                    "    required: String",
                    "  B.java:1: error: x",
                    "  C.java:1: error: x",
                ],
                ["unexpected diagnostics in A.java (1), B.java (1), C.java (1)"],
            ),
            # The lines end at a line that reports another test.
            (
                [
                    "    java.lang.AssertionError at ATest.java:3",
                    "",
                    "BTest > run FAILED",
                    "    2 unexpected diagnostics were found:",
                    "      A.java:1: error: x",
                    "      B.java:1: error: x",
                ],
                [],
            ),
            # A summary names at most MAX_DIAGNOSTIC_LIST_FILES files.
            (
                ["9 unexpected diagnostics were found:"]
                + [
                    f"  F{i}.java:1: error: x"
                    for i in range(rerun_failed_ci.MAX_DIAGNOSTIC_LIST_FILES + 2)
                ],
                [
                    "unexpected diagnostics in "
                    + ", ".join(
                        f"F{i}.java (1)" for i in range(rerun_failed_ci.MAX_DIAGNOSTIC_LIST_FILES)
                    )
                    + ", and 2 more files"
                ],
            ),
        ]:
            with self.subTest(lines=lines):
                lists = rerun_failed_ci.diagnostic_lists(lines)
                self.assertEqual(rerun_failed_ci.diagnostic_list_summaries(lists), expected)

    def test_replaced_diagnostic(self) -> None:
        """examine_log says which diagnostic a checker issued in place of an expected one."""
        log = (
            "TaintingTest > run[tests/tainting] FAILED\n"
            "    java.lang.AssertionError: 284 out of 285 expected diagnostics were found.\n"
            "    1 unexpected diagnostic was found:\n"
            "      A.java:22: error: [type.arguments.not.inferred] Could not infer"
            f" {'x' * rerun_failed_ci.MAX_TEST_FAILURE_CHARACTERS}\n"
            "    1 expected diagnostic was not found:\n"
            "      A.java:22: error: [type.argument]\n"
            "        at org.junit.Assert.fail(Assert.java:89)\n"
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        failure = rerun_failed_ci.examine_log(log).test_failure
        assert failure is not None
        self.assertTrue(
            failure.endswith(
                "; at A.java:22, expected error [type.argument] but got error"
                " [type.arguments.not.inferred]"
            ),
            failure,
        )

    def test_replaced_diagnostics_summary(self) -> None:
        """replaced_diagnostics_summary pairs the diagnostics of each source line."""
        max_lines = rerun_failed_ci.MAX_REPLACED_DIAGNOSTIC_LINES
        for unexpected, missing, expected in [
            (["A.java:1: error: [x] message"], [], None),
            # The diagnostics are at different lines, or in different files.
            (["A.java:1: error: [x] m"], ["A.java:2: error: [y]", "B.java:1: error: [y]"], None),
            # An expected diagnostic can be in parentheses, and the kinds can differ.
            (
                ["A.java:1: warning: [x] m"],
                ["A.java:1: error: (x)"],
                "at A.java:1, expected error [x] but got warning [x]",
            ),
            # A source line can have several diagnostics.
            (
                ["A.java:1: error: [x] m", "B.java:3: error: [x] m", "A.java:1: error: [y] m"],
                ["B.java:3: error: [w]", "A.java:1: error: [z]"],
                (
                    "at A.java:1, expected error [z] but got error [x] and error [y];"
                    " at B.java:3, expected error [w] but got error [x]"
                ),
            ),
            # The diagnostics differ only in their messages.
            (["A.java:1: error: [x] m"], ["A.java:1: error: [x] n"], None),
            # An error of javac itself has no message key.
            (["A.java:1: error: [cannot find symbol]"], ["A.java:1: error: [x]"], None),
            *(
                (
                    [f"A.java:{i}: error: [x] m" for i in range(max_lines + omitted)],
                    [f"A.java:{i}: error: [y]" for i in range(max_lines + omitted)],
                    "; ".join(
                        f"at A.java:{i}, expected error [y] but got error [x]"
                        for i in range(max_lines)
                    )
                    + suffix,
                )
                for omitted, suffix in [
                    (0, ""),
                    (1, "; and likewise at 1 more line"),
                    (2, "; and likewise at 2 more lines"),
                ]
            ),
        ]:
            lines = [
                f"{len(unexpected)} unexpected diagnostics were found:",
                *(f"  {item}" for item in unexpected),
                f"{len(missing)} expected diagnostics were not found:",
                *(f"  {item}" for item in missing),
            ]
            with self.subTest(lines=lines):
                lists = rerun_failed_ci.diagnostic_lists(lines)
                self.assertEqual(rerun_failed_ci.replaced_diagnostics_summary(lists), expected)

    def test_formatting_not_transient(self) -> None:
        """A log of a failed formatting check shows no transient failure."""
        examination = rerun_failed_ci.examine_log(
            "Connection reset by peer\nThe following files had format violations:"
        )
        self.assertEqual(
            examination,
            rerun_failed_ci.LogExamination(
                None, "The following files had format violations:", None, None
            ),
        )

    def test_compiler_error(self) -> None:
        """A compiler's error is found, but not a warning or an error in a shell command."""
        nullness = (
            "framework/src/main/java/org/checkerframework/framework/flow/CFAbstractTransfer.java"
            ":1442: error: [nullness:argument] incompatible argument for parameter value2 of"
            " CFAbstractTransfer.moreSpecificValue."
        )
        for log, expected in [
            # javac, in a container of GitHub Actions, followed by the error's context.
            (
                (
                    f"/__w/checker-framework/checker-framework/{nullness}\n"
                    "          moreSpecificValue(selectorValue);\n"
                    "                            ^\n"
                    "  found   : V extends @Initialized @Nullable CFAbstractValue<V>"
                ),
                nullness,
            ),
            # The first error is the one that is reported.
            (
                (
                    "/home/runner/work/repo/repo/src/A.java:12: warning: [deprecation] f()\n"
                    "/home/runner/work/repo/repo/src/A.java:13: error: cannot find symbol\n"
                    "/home/runner/work/repo/repo/src/B.java:3: error: ';' expected"
                ),
                "src/A.java:13: error: cannot find symbol",
            ),
            # A file of another repository keeps its directory.
            (
                "/__w/checker-framework/jdk/src/A.java:3: error: ';' expected",
                "/__w/checker-framework/jdk/src/A.java:3: error: ';' expected",
            ),
            ("  src/A.java:3: error: ';' expected", "src/A.java:3: error: ';' expected"),
            (
                "/home/vsts/work/1/s/a.c:3:5: error: unknown type name 'foo'",
                "a.c:3:5: error: unknown type name 'foo'",
            ),
            (
                "/Users/runner/work/1/s/a.c:3:5: error: unknown type name 'foo'",
                "a.c:3:5: error: unknown type name 'foo'",
            ),
            # Azure Pipelines, in a container.
            (
                "/__w/1/s/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            # A file of another repository that an Azure Pipelines job cloned.
            (
                "/__w/1/jdk/src/A.java:12: error: cannot find symbol",
                "/__w/1/jdk/src/A.java:12: error: cannot find symbol",
            ),
            # A ".." component that leads out of the workspace is resolved, so that the
            # name keeps its directory.
            (
                "/__w/1/s/../jdk/src/A.java:12: error: cannot find symbol",
                "/__w/1/jdk/src/A.java:12: error: cannot find symbol",
            ),
            (
                "/home/runner/work/repo/repo/mod/../../jdk/src/A.java:12: error: x",
                "/home/runner/work/repo/jdk/src/A.java:12: error: x",
            ),
            (
                "e: file:///home/runner/work/repo/repo/../jdk/src/A.kt:3:5 Unresolved reference: f",
                "e: file:///home/runner/work/repo/jdk/src/A.kt:3:5 Unresolved reference: f",
            ),
            (
                "D:\\a\\repo\\repo\\..\\jdk\\src\\A.java:12: error: x",
                "D:/a/repo/jdk/src/A.java:12: error: x",
            ),
            # A ".." component that does not lead out of the workspace.
            (
                "/__w/1/s/mod/../src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            (
                "/__w/1/s/../s/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            # A ".." component that leads from another directory into the workspace.
            (
                "/home/vsts/work/1/jdk/../s/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            (
                "e: file:///__w/repo/jdk/../repo/src/A.kt:3:5 Unresolved reference: f",
                "e: src/A.kt:3:5 Unresolved reference: f",
            ),
            (
                "D:\\a\\repo\\jdk\\..\\repo\\src\\A.java:12: error: x",
                "src/A.java:12: error: x",
            ),
            # A ".." component in a relative name is not resolved.
            (
                "mod/../src/A.java:12: error: cannot find symbol",
                "mod/../src/A.java:12: error: cannot find symbol",
            ),
            # CircleCI, in its own image, in Docker images whose users are root and gradle,
            # on macOS, and on Windows.
            (
                "/home/circleci/project/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            (
                f"/root/project/{nullness}",
                nullness,
            ),
            (
                "/home/gradle/project/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            (
                "/Users/distiller/project/src/A.java:12: error: cannot find symbol",
                "src/A.java:12: error: cannot find symbol",
            ),
            (
                "C:\\Users\\circleci\\project\\src\\A.java:12: error: cannot find symbol",
                "src\\A.java:12: error: cannot find symbol",
            ),
            # A directory whose name merely starts with "project" keeps its prefix.
            (
                "/root/projects/x/A.java:3: error: ';' expected",
                "/root/projects/x/A.java:3: error: ';' expected",
            ),
            (
                "/home/circleci/project-other/A.java:3: error: ';' expected",
                "/home/circleci/project-other/A.java:3: error: ';' expected",
            ),
            (
                "a.c:1:10: fatal error: a.h: No such file or directory",
                "a.c:1:10: fatal error: a.h: No such file or directory",
            ),
            (
                "D:\\a\\repo\\repo\\src\\A.java:12: error: cannot find symbol",
                "src\\A.java:12: error: cannot find symbol",
            ),
            (
                "D:\\a\\1\\s\\a.c:3:5: error: unknown type name 'foo'",
                "a.c:3:5: error: unknown type name 'foo'",
            ),
            (
                "e: file:///home/runner/work/repo/repo/src/A.kt:3:5 Unresolved reference: foo",
                "e: src/A.kt:3:5 Unresolved reference: foo",
            ),
            (
                "e: /home/runner/work/repo/repo/build.gradle.kts:12:5: Unresolved reference: f",
                "e: build.gradle.kts:12:5: Unresolved reference: f",
            ),
            (
                "e: src/A.kt: (3, 5): Unresolved reference: foo",
                "e: src/A.kt: (3, 5): Unresolved reference: foo",
            ),
            (
                "[ERROR] /home/runner/work/repo/repo/src/A.java:[12,5] cannot find symbol",
                "[ERROR] src/A.java:[12,5] cannot find symbol",
            ),
            # GitHub Actions' annotation prefix is omitted.
            ("##[error]src/A.java:12: error: x", "src/A.java:12: error: x"),
            (
                "##[error]/home/runner/work/repo/repo/src/A.java:12: error: x",
                "src/A.java:12: error: x",
            ),
            # The Kotlin compiler on Windows.
            (
                "e: file:///D:/a/repo/repo/src/A.kt:3:5 Unresolved reference: foo",
                "e: src/A.kt:3:5 Unresolved reference: foo",
            ),
            # Self-hosted GitHub Actions runners.
            (
                "/home/u/actions-runner/_work/repo/repo/src/A.java:12: error: x",
                "src/A.java:12: error: x",
            ),
            (
                "C:\\actions-runner\\_work\\repo\\repo\\src\\A.java:12: error: x",
                "src\\A.java:12: error: x",
            ),
            # An autoconf probe's error, which config.log records, is not reported.
            ("conftest.c:12:10: fatal error: foo.h: No such file or directory", None),
            # A test compiles a resource of the tests and expects an error.
            (
                (
                    "/__w/1/s/build/resources/test/minimizer/TestInputMinimized.java:6: error: "
                    "class TestInput is public, should be declared in a file named TestInput.java"
                ),
                None,
            ),
            ("D:\\a\\1\\s\\build\\resources\\test\\A.java:6: error: x", None),
            ("build/resources/test/A.java:6: error: x", None),
            # The source directory of the resources is not excluded.
            ("src/test/resources/A.java:6: error: x", "src/test/resources/A.java:6: error: x"),
            # mypy checks a file of pytest that has a similar name.
            (
                "conftest.py:3: error: Name 'x' is not defined",
                "conftest.py:3: error: Name 'x' is not defined",
            ),
            # A test harness lists diagnostics that the compiler did not issue.
            ("1 expected diagnostic was not found:\n  MyTest.java:16: error: (assignment)", None),
            (
                (
                    "    2 expected diagnostics were not found:\n"
                    "      MyTest.java:16: error: (assignment)\n"
                    "      MyTest.java:20: warning: (cast.unsafe)\n"
                    "src/A.java:3: error: ';' expected"
                ),
                "src/A.java:3: error: ';' expected",
            ),
            # A test harness lists diagnostics that the compiler issued unexpectedly.
            (
                "1 unexpected diagnostic was found:\n  MyTest.java:16: error: (assignment)",
                "MyTest.java:16: error: (assignment)",
            ),
            # The line is truncated.
            (f"src/A.java:12: error: {'x' * 300}", f"src/A.java:12: error: {'x' * 300}"[:200]),
            # Warnings, notes, and messages that do not start with a file's name.
            ("src/A.java:12: warning: [deprecation] f() in A has been deprecated", None),
            ("Note: src/A.java uses unchecked or unsafe operations.", None),
            ("error: warnings found and -Werror specified", None),
            ("make: *** [Makefile:12: all] Error 2", None),
            ("[ERROR] Failed to execute goal on project foo", None),
            ("e: Daemon compilation failed", None),
            # clang-format's message is a formatting failure.
            ("a.c:3:5: error: code should be clang-formatted [-Wclang-format-violations]", None),
            # A shell trace line, and an echoed script.
            ("+ echo 'src/A.java:12: error: x'", None),
            (
                (
                    "##[group]Run echo 'src/A.java:12: error: x'\n"
                    "shell: /usr/bin/bash -e {0}\n##[endgroup]\nTest failed"
                ),
                None,
            ),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).error, expected)

    def test_compiler_error_transient(self) -> None:
        """A compiler's error makes a failure not transient."""
        self.assertEqual(
            rerun_failed_ci.examine_log(
                "src/A.java:12: error: cannot find symbol\nConnection reset by peer"
            ),
            rerun_failed_ci.LogExamination(
                None,
                None,
                "src/A.java:12: error: cannot find symbol",
                None,
                error_message="cannot find symbol",
            ),
        )

    def test_test_resource_error_transient(self) -> None:
        """An error in a resource of the tests does not make a failure not transient."""
        examination = rerun_failed_ci.examine_log(
            "/__w/1/s/build/resources/test/A.java:6: error: x\nConnection reset by peer"
        )
        self.assertEqual(examination.transient, "Connection reset by peer")
        self.assertIsNone(examination.error)

    def test_test_resource_error_failed_test(self) -> None:
        """An error in a resource of the tests and a failed test are not transient."""
        examination = rerun_failed_ci.examine_log(
            "/__w/1/s/build/resources/test/A.java:6: error: x\n"
            "Connection reset by peer\n"
            "MinimizerTest > testMinimize() FAILED\n"
            "> Task :test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        self.assertEqual(examination.tests, "failed tests: MinimizerTest.testMinimize")
        self.assertIsNone(examination.transient)
        self.assertIsNone(examination.error)

    def test_lint_diff(self) -> None:
        """A compiler's error that follows a trace of ci-lint-diff names its file."""
        lint_diff = (
            "+ ./gradlew checkNullness -PnullnessAll --continue\n"
            "+ true\n"
            "+ /__w/repo/repo/.plume-scripts/ci-lint-diff /tmp/warnings-checkNullness.txt\n"
            "+ /__w/repo/repo/.plume-scripts/lint-diff.py --guess-strip /tmp/d.txt"
            " /tmp/warnings-checkNullness.txt\n"
        )
        error = "/__w/repo/repo/src/A.java:12: error: [nullness:argument] x\n"
        for log, expected in [
            (lint_diff + error, "/tmp/warnings-checkNullness.txt"),
            # `--debug` precedes the file.
            ("+ ci-lint-diff --debug /tmp/w.txt\n" + error, "/tmp/w.txt"),
            # The trace follows the error, so ci-lint-diff did not report the error.
            (error + lint_diff, None),
            # No trace shows ci-lint-diff.
            ("+ ./gradlew build\n" + error, None),
            # Another command ran after ci-lint-diff and printed the error.
            ("+ ci-lint-diff /tmp/w.txt\n+ ./gradlew compileJava\n" + error, None),
            # ci-lint-diff ran inner commands, whose traces precede its run of lint-diff.py.
            (
                "+ ci-lint-diff /tmp/w.txt\n++ dirname -- ci-lint-diff\n"
                "+ git --no-pager diff --exit-code main...HEAD\n"
                "+ lint-diff.py --guess-strip /tmp/d.txt /tmp/w.txt\n" + error,
                "/tmp/w.txt",
            ),
            # lint-diff.py read a different file than ci-lint-diff did.
            (
                "+ ci-lint-diff /tmp/w.txt\n+ ./gradlew compileJava\n"
                "+ lint-diff.py --guess-strip /tmp/d.txt /tmp/other.txt\n" + error,
                None,
            ),
            # A script that GitHub Actions echoes before running it is not a trace.
            (
                "##[group]Run ci-lint-diff /tmp/w.txt\n+ ci-lint-diff /tmp/w.txt\n"
                "shell: /usr/bin/bash -e {0}\n##[endgroup]\n" + error,
                None,
            ),
        ]:
            with self.subTest(log=log):
                self.assertEqual(rerun_failed_ci.examine_log(log).lint_diff, expected)
        self.assertEqual(
            rerun_failed_ci.examine_log(lint_diff + error).not_transient_suffix(),
            "; error: src/A.java:12: error: [nullness:argument] x; ci-lint-diff reported it,"
            " from the diagnostics in /tmp/warnings-checkNullness.txt",
        )

    def test_lint_diff_warning(self) -> None:
        """A compiler's warning that ci-lint-diff printed shows a failure that is not transient."""
        warning = "/__w/repo/repo/src/A.java:12: warning: [nullness:argument] x\n"
        examination = rerun_failed_ci.examine_log(
            "+ ./gradlew checkNullness\n" + warning + "Connection reset\n"
            "+ ci-lint-diff /tmp/w.txt\n" + warning
        )
        self.assertIsNone(examination.transient)
        self.assertEqual(
            examination.not_transient_suffix(),
            "; error: src/A.java:12: warning: [nullness:argument] x; ci-lint-diff reported it,"
            " from the diagnostics in /tmp/w.txt",
        )
        # A warning that ci-lint-diff did not print is not an error.
        examination = rerun_failed_ci.examine_log("+ ./gradlew checkNullness\n" + warning)
        self.assertIsNone(examination.error)
        self.assertIsNone(examination.lint_diff)
        # A compiler's error takes precedence over a warning that ci-lint-diff printed.
        error = "/__w/repo/repo/src/B.java:3: error: cannot find symbol\n"
        examination = rerun_failed_ci.examine_log(
            "+ ci-lint-diff /tmp/w.txt\n" + warning + "+ ./gradlew compileJava\n" + error
        )
        self.assertEqual(examination.error, "src/B.java:3: error: cannot find symbol")
        self.assertIsNone(examination.lint_diff)

    def test_lint_diff_others(self) -> None:
        """The report counts and names the other diagnostics that ci-lint-diff printed."""
        lint_diff = "+ ci-lint-diff /tmp/w.txt\n"
        error = "/__w/repo/repo/src/A.java:12: error: [nullness:argument] x\n"
        warning = "/__w/repo/repo/src/A.java:20: warning: [nullness:redundant.anno] y\n"
        other_error = "/__w/repo/repo/src/A.java:30: error: [nullness:argument] z\n"
        other_warning = "/__w/repo/repo/src/A.java:40: warning: [nullness:redundant.anno] w\n"
        resource_error = (
            "/__w/repo/repo/build/resources/test/T.java:5: error: [nullness:argument] r\n"
        )
        short_warning = "src/A.java:20: warning: [nullness:redundant.anno] y"
        short_other_error = "src/A.java:30: error: [nullness:argument] z"
        short_other_warning = "src/A.java:40: warning: [nullness:redundant.anno] w"
        for log, expected, expected_others in [
            # ci-lint-diff printed only the error.
            (lint_diff + error, "", ()),
            # A warning precedes the error, and another error and an indented detail line
            # follow it.
            (
                lint_diff + warning + error + "  found   : @Nullable Tree\n" + other_error,
                " and 2 other diagnostics (1 error, 1 warning)",
                (short_warning, short_other_error),
            ),
            # ci-lint-diff printed only warnings, the first of which is the error.
            (
                lint_diff + warning + other_warning,
                " and 1 other diagnostic (0 errors, 1 warning)",
                (short_other_warning,),
            ),
            # ci-lint-diff ran twice, so the log shows each diagnostic twice.
            (
                (lint_diff + error + other_error + warning) * 2,
                " and 2 other diagnostics (1 error, 1 warning)",
                (short_other_error, short_warning),
            ),
            # A diagnostic in a test resource does not count.
            (lint_diff + error + resource_error, "", ()),
            # Another command printed the warning, so ci-lint-diff did not.
            (warning + lint_diff + error, "", ()),
        ]:
            with self.subTest(log=log):
                examination = rerun_failed_ci.examine_log(log)
                self.assertEqual(examination.lint_diff_others_text(), expected)
                self.assertIn(
                    f"; ci-lint-diff reported it{expected}, from the diagnostics in /tmp/w.txt",
                    examination.not_transient_suffix(),
                )
                self.assertEqual(examination.lint_diff_others, expected_others)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    examination.print_lint_diff_others()
                self.assertEqual(
                    output.getvalue(),
                    "".join(
                        f"    other diagnostic that ci-lint-diff reported: {d}\n"
                        for d in expected_others
                    ),
                )
        # Without ci-lint-diff, the other diagnostics are not counted.
        examination = rerun_failed_ci.examine_log(error + other_error)
        self.assertEqual(examination.lint_diff_others_text(), "")
        self.assertEqual(examination.lint_diff_others, ())
        # The report counts every other diagnostic but names at most MAX_LINT_DIFF_OTHERS.
        many = rerun_failed_ci.MAX_LINT_DIFF_OTHERS + 2
        examination = rerun_failed_ci.examine_log(
            lint_diff
            + error
            + "".join(
                f"/__w/repo/repo/src/A.java:{100 + n}: warning: [nullness:argument] v\n"
                for n in range(many)
            )
        )
        self.assertEqual(
            examination.lint_diff_others_text(),
            f" and {many} other diagnostics (0 errors, {many} warnings)",
        )
        self.assertEqual(
            examination.lint_diff_others,
            tuple(
                f"src/A.java:{100 + n}: warning: [nullness:argument] v"
                for n in range(rerun_failed_ci.MAX_LINT_DIFF_OTHERS)
            ),
        )

    def test_javac_error_hiding_diagnostics(self) -> None:
        """A javac error in a test of diagnostics can hide the test's other failures."""
        javac_error = "      A.java:38: error: [annotation value not of an allowable type]\n"
        checker_error = "      A.java:40: error: [creates.mustcall.for.invalid.target] Cannot\n"
        missing = "    1 expected diagnostic was not found:\n      B.java:48: error: [x]\n"
        report = (
            "> Task :checker:test FAILED\n\nFAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':checker:test'.\n"
            "> There were failing tests.\n\n* Try:"
        )
        hidden = (
            "javac error A.java:38: error: [annotation value not of an allowable type] is"
            " not a checker's diagnostic, and only 65 of 384 expected diagnostics were found;"
            " such an error can keep the checker from checking the test's files, so fixing"
            " it can reveal more failures"
        )
        multiline_hidden = (
            "javac error A.java:39: error: [cannot find symbol is not a checker's diagnostic,"
            " and only 65 of 384 expected diagnostics were found; such an error can keep the"
            " checker from checking the test's files, so fixing it can reveal more failures"
        )
        for found, items, expected in [
            ("65 out of 384", javac_error + checker_error, hidden),
            # The javac error follows a checker's diagnostic whose message continues on
            # more-indented lines.
            (
                "65 out of 384",
                checker_error
                + "        found   : @Nullable String\n        required: String]\n"
                + javac_error,
                hidden,
            ),
            # javac's message spans several lines.
            (
                "65 out of 384",
                checker_error
                + "      A.java:39: error: [cannot find symbol\n"
                + "        symbol:   class Foo\n        location: class A]\n",
                multiline_hidden,
            ),
            # The javac error follows a checker's diagnostic in the list.
            ("65 out of 384", checker_error + javac_error, hidden),
            # The test found every expected diagnostic.
            ("384 out of 384", javac_error, None),
            # Every unexpected diagnostic is a checker's.
            ("65 out of 384", checker_error, None),
        ]:
            log = (
                "ResourceLeakTest > run[/r] FAILED\n"
                f"    java.lang.AssertionError: {found} expected diagnostics were found.\n"
                "    2 unexpected diagnostics were found:\n"
                f"{items}{missing}{report}"
            )
            with self.subTest(found=found, items=items):
                self.assertEqual(rerun_failed_ci.examine_log(log).hidden_failures, expected)
        # A list of missing diagnostics is not a list of unexpected ones.
        self.assertIsNone(
            rerun_failed_ci.javac_error_hiding_diagnostics(
                [
                    "    java.lang.AssertionError: 65 out of 384 expected diagnostics were found.",
                    "    1 expected diagnostic was not found:",
                    javac_error.rstrip("\n"),
                ]
            )
        )

    # The start of a report of the Checker Framework's crash, in the form of a GitHub
    # Actions log of a plume_lib_jdk25 job of typetools/checker-framework, without the
    # line prefixes and timestamps.
    CRASH_START = (
        "> Task :compileJava\n"
        "error: class com.sun.tools.javac.code.Symbol$MethodSymbol cannot be cast to class"
        " javax.lang.model.element.VariableElement\n"
        "  ; The Checker Framework crashed.  Please report the crash.  Version: Checker"
        " Framework 4.5.1-SNAPSHOT, branch b, 2026-12-11, commit 43971ba. \n"
    )
    # The rest of the report, after CRASH_START.
    CRASH_DETAILS = (
        "  Compilation unit: /tmp/plume-util/src/main/java/org/plumelib/util/SIList.java\n"
        "  Last visited tree at line 584 column 11:\n"
        "            lists.toArray((SIList<E>[]) new SIList[numLists]);\n"
        "  Exception: java.lang.ClassCastException: class A cannot be cast to class B;"
        " java.lang.ClassCastException: class A cannot be cast to class B\n"
        "  \tat jdk.compiler/com.sun.tools.javac.code.Symbol.f(Symbol.java:3)\n"
        "  \tat org.checkerframework.dataflow.expression.JavaExpression.fromTree"
        "(JavaExpression.java:766)\n"
        "  \tat org.checkerframework.common.accumulation.AccumulationTransfer.accumulate"
        "(AccumulationTransfer.java:102)\n"
        "1 error\n"
    )
    # What checker_framework_crash returns for CRASH_START + CRASH_DETAILS.
    CRASH_SUMMARY = (
        "Checker Framework crashed: Compilation unit:"
        " /tmp/plume-util/src/main/java/org/plumelib/util/SIList.java; Last visited tree at"
        " line 584 column 11: lists.toArray((SIList<E>[]) new SIList[numLists]);;"
        " java.lang.ClassCastException: class A cannot be cast to class B; at"
        " org.checkerframework.dataflow.expression.JavaExpression.fromTree"
        "(JavaExpression.java:766)"
    )

    def test_checker_framework_crash(self) -> None:
        """A crash of the Checker Framework is not transient, and its key lines are reported."""
        examination = rerun_failed_ci.examine_log(
            "Connection reset by peer\n" + self.CRASH_START + self.CRASH_DETAILS
        )
        self.assertIsNone(examination.transient)
        self.assertIsNone(examination.error)
        self.assertEqual(examination.crash, self.CRASH_SUMMARY)
        self.assertEqual(examination.not_transient_suffix(), f"; {self.CRASH_SUMMARY}")
        # Gradle repeats the report; the suffix shows the first report only once.
        gradle = (
            "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
            "Execution failed for task ':compileJava'.\n"
            "> Compilation failed; see the compiler output below.\n"
            + "".join(
                f"  {line}\n" for line in (self.CRASH_START + self.CRASH_DETAILS).splitlines()
            )
            + "\n* Try:\n> Check your code\n\nBUILD FAILED in 3m 2s\n"
        )
        self.assertEqual(
            rerun_failed_ci.examine_log(
                self.CRASH_START + self.CRASH_DETAILS + gradle
            ).not_transient_suffix(),
            f"; {self.CRASH_SUMMARY}; Gradle task :compileJava failed: Compilation failed; see"
            " the compiler output below.",
        )

    def test_type_system_crash(self) -> None:
        """A crash of a type system is not transient, and its key lines are reported."""
        start = self.CRASH_START.replace(
            "The Checker Framework crashed.  Please report the crash.",
            "A type system implementation is buggy.  Please report the crash to the maintainer.",
        )
        examination = rerun_failed_ci.examine_log(
            "Connection reset by peer\n" + start + self.CRASH_DETAILS
        )
        self.assertIsNone(examination.transient)
        self.assertEqual(examination.crash, self.CRASH_SUMMARY)

    def test_checker_framework_crash_location(self) -> None:
        """The location of a crash is complete even if the report's summary is truncated."""
        unit = "  Compilation unit: {}\n"
        tree = "  Last visited tree at line 584 column 11:\n  f(x);\n"
        long_name = f"/checkout/{'long-directory-name/' * 20}src/A.java"
        for details, expected in [
            (unit.format("/src/A.java") + tree, ("/src/A.java", 584)),
            (unit.format("/src/a; b.java") + tree, ("/src/a; b.java", 584)),
            (unit.format(long_name) + tree, (long_name, 584)),
            (unit.format("/src/A.java"), None),
            (tree, None),
            ("", None),
            # A line that is not indented ends the report.
            (unit.format("/src/A.java") + "1 error\n" + tree, None),
        ]:
            with self.subTest(details=details):
                examination = rerun_failed_ci.examine_log(self.CRASH_START + details)
                self.assertEqual(examination.crash_location, expected)
                self.assertEqual(examination.failure_location(), expected)
                # The location of a compiler's error takes precedence.
                examination = rerun_failed_ci.examine_log(
                    f"src/B.java:3: error: x\n{self.CRASH_START}{details}"
                )
                self.assertEqual(examination.failure_location(), ("src/B.java", 3))
        self.assertIsNone(rerun_failed_ci.examine_log("FAILED\n").failure_location())

    def test_checker_framework_crash_then_transient(self) -> None:
        """A transient failure after the report of a crash makes the job transient."""
        # The form of a log of the Checker Framework's wpi.sh, which prints the log of a
        # project whose checking crashed, and then continues.
        examination = rerun_failed_ci.examine_log(
            self.CRASH_START + self.CRASH_DETAILS + "curl: (6) Could not resolve host: github.com\n"
        )
        self.assertEqual(examination.transient, "curl: (6) Could not resolve host: github.com")
        self.assertEqual(examination.crash, self.CRASH_SUMMARY)

    def test_checker_framework_crash_details(self) -> None:
        """The report of a crash ends at a line that is not indented, and can lack details."""
        for details, expected in [
            # -AnoPrintErrorStack omits the details.
            (
                (
                    "   To see the full stack trace, don't invoke the compiler with"
                    " -AnoPrintErrorStack\n"
                ),
                "Checker Framework crashed",
            ),
            # A line that is not indented ends the report.
            (
                "1 error\n  Compilation unit: /src/A.java\n",
                "Checker Framework crashed",
            ),
            # An exception whose description has several lines is not repeated on its line.
            (
                (
                    "  Exception: java.lang.Error: first line\n  second line;"
                    " java.lang.Error: first line\n  second line\n"
                    "  \tat org.checkerframework.A.f(A.java:3)\n"
                ),
                (
                    "Checker Framework crashed: java.lang.Error: first line;"
                    " at org.checkerframework.A.f(A.java:3)"
                ),
            ),
            # The stack trace has no frame in the Checker Framework.
            (
                "  Exception: java.lang.Error; java.lang.Error\n  \tat java.A.f(A.java:3)\n",
                "Checker Framework crashed: java.lang.Error",
            ),
        ]:
            with self.subTest(details=details):
                examination = rerun_failed_ci.examine_log(self.CRASH_START + details)
                self.assertIsNone(examination.transient)
                self.assertEqual(examination.crash, expected)
        # A log without a crash report.
        self.assertIsNone(rerun_failed_ci.examine_log(self.CRASH_DETAILS).crash)


class BlameRepository:
    """A temporary git repository whose history shows which commit last changed each line.

    The repository's commits, oldest first, are:
      * root: "Add A", which adds src/A.java, with lines "a1", "a2", and "a3", and Top.java,
        with line "t1";
      * change: "Change a2", which changes line 2 of src/A.java to "a2 changed";
      * built: "Add B", which adds src/B.java, and which a CI job built;
      * later: "Change a2 again", which changes line 2 of src/A.java again.

    Attributes:
        directory: the repository's working tree.
        root: the hash of the commit "Add A".
        change: the hash of the commit "Change a2".
        built: the hash of the commit "Add B".
        later: the hash of the commit "Change a2 again".
    """

    def __init__(self, test: unittest.TestCase) -> None:
        """Create a repository, and make its working tree the current directory.

        Args:
            test: a test, which removes the repository and restores the current directory
                when it finishes.
        """
        base = tempfile.TemporaryDirectory()
        test.addCleanup(base.cleanup)
        self.directory = Path(base.name).resolve() / "repo"
        self.git("init", "-q", str(self.directory))
        (self.directory / "src").mkdir()
        (self.directory / "src" / "A.java").write_text("a1\na2\na3\n")
        (self.directory / "Top.java").write_text("t1\n")
        self.root = self.commit("Add A")
        (self.directory / "src" / "A.java").write_text("a1\na2 changed\na3\n")
        self.change = self.commit("Change a2")
        (self.directory / "src" / "B.java").write_text("b1\n")
        self.built = self.commit("Add B")
        (self.directory / "src" / "A.java").write_text("a1\na2 changed again\na3\n")
        self.later = self.commit("Change a2 again")
        cwd = Path.cwd()
        test.addCleanup(os.chdir, cwd)
        os.chdir(self.directory)

    def git(self, *args: str) -> str:
        """Run git with arguments `args`, without the user's configuration.

        Args:
            args: arguments of git, such as ["add", "-A"].

        Returns:
            The standard output of git.
        """
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        ).stdout

    def commit(self, message: str) -> str:
        """Commit every change of the working tree with `message`, and return the commit.

        Args:
            message: a commit message.

        Returns:
            The hash of the new commit.
        """
        self.git("-C", str(self.directory), "add", "-A")
        self.git("-C", str(self.directory), "commit", "-q", "-m", message)
        return self.git("-C", str(self.directory), "rev-parse", "HEAD").strip()

    def commit_on_root(self, path: str, text: str, message: str) -> str:
        """Return a new commit whose parent is the commit "Add A", and that writes `path`.

        The new commit is on no branch, and this leaves the working tree as it was.

        Args:
            path: the name of a file, relative to the working tree, such as "Top.java".
            text: the new contents of the file.
            message: a commit message.

        Returns:
            The hash of the new commit.
        """
        return self.commit_on(self.root, path, text, message)

    def commit_on(self, parent: str, path: str, text: str, message: str) -> str:
        """Return a new commit whose parent is `parent`, and that writes `path`.

        The new commit is on no branch, and this leaves the working tree as it was.

        Args:
            parent: the hash of a commit of the repository.
            path: the name of a file, relative to the working tree, such as "Top.java".
            text: the new contents of the file.
            message: a commit message.

        Returns:
            The hash of the new commit.
        """
        directory = str(self.directory)
        self.git("-C", directory, "checkout", "-q", "--detach", parent)
        (self.directory / path).parent.mkdir(parents=True, exist_ok=True)
        (self.directory / path).write_text(text)
        commit = self.commit(message)
        self.git("-C", directory, "checkout", "-q", "-")
        return commit

    def rename_on_root(self, source: str, target: str, message: str) -> str:
        """Return a new commit whose parent is the commit "Add A", and that renames `source`.

        The new commit is on no branch, and this leaves the working tree as it was.

        Args:
            source: the name of a file, relative to the working tree, such as "Top.java".
            target: the new name of the file, such as "src/T.java".
            message: a commit message.

        Returns:
            The hash of the new commit.
        """
        directory = str(self.directory)
        self.git("-C", directory, "checkout", "-q", "--detach", self.root)
        self.git("-C", directory, "mv", source, target)
        commit = self.commit(message)
        self.git("-C", directory, "checkout", "-q", "-")
        return commit


class TestAddedLineTest(unittest.TestCase):
    """Tests for test_added_line."""

    def setUp(self) -> None:
        """Create a BlameRepository with a base commit and two commits of a pull request.

        The base commit declares the test method testOld in src/ValueTest.java.  The
        pull request's first commit adds testNew, and its second commit changes another
        file.
        """
        self.repo = BlameRepository(self)
        self.base = self.repo.commit_on_root(
            "src/ValueTest.java", "void testOld() {}\n", "Add testOld"
        )
        self.added = self.repo.commit_on(
            self.base,
            "src/ValueTest.java",
            "void testOld() {}\nvoid testNew() {}\n",
            "Add testNew",
        )
        self.head = self.repo.commit_on(self.added, "src/B.java", "b2\n", "Change B")

    def added_line(self, test_failure: str, base: str | None = None) -> str | None:
        """Return what test_added_line returns for `test_failure` at the head commit.

        Args:
            test_failure: a failed test and its failure message, as an element of the
                list that first_test_failures returns.
            base: the base commit; by default, the commit "Add testOld".

        Returns:
            The line, or None.
        """
        base = base or self.base
        return rerun_failed_ci.test_added_line(test_failure, self.head, None, lambda: base)

    def test_added_by_pull_request(self) -> None:
        """The line names the pull request's commit that added the failed test."""
        expected = (
            f"ValueTest.testNew was added by commit {self.added[:9]} (Add testNew), which"
            " the base branch does not hold"
        )
        for test_failure in [
            "ValueTest > testNew: java.lang.AssertionError: compilation failed",
            "org.example.ValueTest > testNew(): java.lang.AssertionError",
            "ValueTest > testNew",
        ]:
            with self.subTest(test_failure=test_failure):
                self.assertEqual(self.added_line(test_failure), expected)

    def test_added_by_tested_commit(self) -> None:
        """The line says so when the commit that the job tested added the failed test."""
        self.assertEqual(
            rerun_failed_ci.test_added_line(
                "ValueTest > testNew: java.lang.AssertionError",
                self.added,
                None,
                lambda: self.base,
            ),
            f"ValueTest.testNew was added by commit {self.added[:9]} (Add testNew), which"
            " the base branch does not hold; the job tested that commit, so no CI run of"
            " an earlier commit ran the test",
        )

    def test_in_base(self) -> None:
        """There is no line for a failed test that the base commit declares."""
        self.assertIsNone(self.added_line("ValueTest > testOld: java.lang.AssertionError"))

    def test_undeclared(self) -> None:
        """There is no line for a test that no file named for its class declares."""
        self.assertIsNone(self.added_line("OtherTest > testNew: java.lang.AssertionError"))
        self.assertIsNone(self.added_line("ValueTest > [1] x: java.lang.AssertionError"))

    def test_no_base(self) -> None:
        """There is no line if the base commit is unknown or absent from the repository."""
        failure = "ValueTest > testNew: java.lang.AssertionError"
        self.assertIsNone(rerun_failed_ci.test_added_line(failure, self.head, None, None))
        self.assertIsNone(rerun_failed_ci.test_added_line(failure, self.head, None, lambda: None))
        self.assertIsNone(self.added_line(failure, "0" * 40))

    def test_shallow_clone(self) -> None:
        """There is no line in a shallow clone, whose boundary commit seems to add every file."""
        # The head commit "Change B" is the boundary of the shallow clone, so its diff
        # seems to add src/ValueTest.java.
        (self.repo.directory / ".git" / "shallow").write_text(f"{self.head}\n")
        get_merged_base = mock.Mock(return_value=self.base)
        failure = "ValueTest > testNew: java.lang.AssertionError"
        self.assertIsNone(self.added_line(failure))
        self.assertIsNone(
            rerun_failed_ci.test_added_line(failure, self.head, get_merged_base, None)
        )
        get_merged_base.assert_not_called()

    def test_unreadable_base(self) -> None:
        """There is no line if git cannot read the base commit's file.

        The base branch, after the pull request branched from it, changed
        src/ValueTest.java, and the repository lacks the base's version of the file, as a
        partial clone can.  The pull request's commit "Overload testOld" changes the
        number of declarations of testOld, which the base declares.
        """
        overload = self.repo.commit_on(
            self.head,
            "src/ValueTest.java",
            "void testOld() {}\nvoid testOld(int i) {}\nvoid testNew() {}\n",
            "Overload testOld",
        )
        base = self.repo.commit_on(
            self.base, "src/ValueTest.java", "void testOld() { }\n", "Reformat testOld"
        )
        blob = self.repo.git("rev-parse", f"{base}:src/ValueTest.java").strip()
        (self.repo.directory / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
        self.assertIsNone(
            rerun_failed_ci.test_added_line(
                "ValueTest > testOld: java.lang.AssertionError", overload, None, lambda: base
            )
        )

    def test_added_by_merge(self) -> None:
        """There is no line for a test that a merge of another branch brought in."""
        other = self.repo.commit_on(
            self.base,
            "src/ValueTest.java",
            "void testUp() {}\nvoid testOld() {}\n",
            "Add testUp",
        )
        directory = str(self.repo.directory)
        self.repo.git("-C", directory, "checkout", "-q", "--detach", self.head)
        self.repo.git("-C", directory, "merge", "-q", "--no-edit", other)
        merge = self.repo.git("-C", directory, "rev-parse", "HEAD").strip()
        self.repo.git("-C", directory, "checkout", "-q", "-")
        self.assertIsNone(
            rerun_failed_ci.test_added_line(
                "ValueTest > testUp: java.lang.AssertionError", merge, None, lambda: self.base
            )
        )

    def test_merged_base(self) -> None:
        """The merged base, which the job tested, decides, not the base branch's head."""
        failure = "ValueTest > testNew: java.lang.AssertionError"
        expected = (
            f"ValueTest.testNew was added by commit {self.added[:9]} (Add testNew), which"
            " the base branch does not hold"
        )
        # The base branch's head declares the test, but the merged base does not.
        self.assertEqual(
            rerun_failed_ci.test_added_line(
                failure, self.head, lambda: self.base, lambda: self.head
            ),
            expected,
        )
        # The merged base declares the test, but the base branch's head does not.
        self.assertIsNone(
            rerun_failed_ci.test_added_line(
                failure, self.head, lambda: self.head, lambda: self.base
            )
        )


class InputFileAddedLineTest(unittest.TestCase):
    """Tests for input_file_added_line."""

    PATH = "checker/tests/nullness/New.java"
    """The path of the input file that the pull request adds."""

    def setUp(self) -> None:
        """Create a BlameRepository with a base commit and two commits of a pull request.

        The base commit holds the input file Old.java.  The pull request's first commit
        adds New.java beside Old.java, and its second commit changes New.java.
        """
        self.repo = BlameRepository(self)
        self.base = self.repo.commit_on_root(
            "checker/tests/nullness/Old.java", "class Old {}\n", "Add Old"
        )
        self.added = self.repo.commit_on(self.base, self.PATH, "class New {}\n", "Add New")
        self.head = self.repo.commit_on(self.added, self.PATH, "class New { }\n", "Reformat New")

    def failure(self, file: str) -> str:
        """Return a failed test and its failure message, which names `file`.

        Args:
            file: the name of an input file, such as "/checkout/checker/tests/New.java".

        Returns:
            The text, as an element of the list that first_test_failures returns.
        """
        return (
            "NullnessTest > [/checkout/checker/tests/nullness] > run[...]:"
            " java.lang.RuntimeException: org.checkerframework.javacutil.BugInCF: Sanity check"
            f" failed. File: SimpleFileObject[{file}] Node class: ClassOrInterfaceType"
        )

    def added_line(
        self, file: str, commit: str | None = None, base: str | None = None
    ) -> str | None:
        """Return what input_file_added_line returns for a failure whose message names `file`.

        Args:
            file: the name of an input file, such as "/checkout/checker/tests/New.java".
            commit: the commit that the job tested; by default, the commit "Reformat New".
            base: the base commit; by default, the commit "Add Old".

        Returns:
            The line, or None.
        """
        return rerun_failed_ci.input_file_added_line(
            self.failure(file), commit or self.head, None, lambda: base or self.base
        )

    def test_added_by_pull_request(self) -> None:
        """The line names the commit that added the file, not one that later changed it."""
        self.assertEqual(
            self.added_line(f"/checkout/{self.PATH}"),
            f"{self.PATH} was added by commit {self.added[:9]} (Add New), which the base"
            " branch does not hold",
        )

    def test_added_by_tested_commit(self) -> None:
        """The line says so when the commit that the job tested added the file."""
        self.assertEqual(
            self.added_line(f"/checkout/{self.PATH}", commit=self.added),
            f"{self.PATH} was added by commit {self.added[:9]} (Add New), which the base"
            " branch does not hold; the job tested that commit, so no CI run of an earlier"
            " commit used the file",
        )

    def test_log_follow(self) -> None:
        """The line does not depend on the user's setting of git's log.follow.

        If log.follow is true, then `git log` of one file reports a new file that resembles
        an existing one as a copy or a rename, not as an addition.
        """
        old = "checker/tests/nullness/Old.java"
        copy = "checker/tests/nullness/Copy.java"
        text = "".join(f"line {i}\n" for i in range(20))
        base = self.repo.commit_on(self.base, old, text, "Lengthen Old")
        added = self.repo.commit_on(base, copy, text + "last line\n", "Add Copy")
        for follow in ["false", "true"]:
            with self.subTest(follow=follow):
                self.repo.git("config", "log.follow", follow)
                self.assertEqual(
                    self.added_line(f"/checkout/{copy}", commit=added, base=base),
                    f"{copy} was added by commit {added[:9]} (Add Copy), which the base"
                    " branch does not hold; the job tested that commit, so no CI run of an"
                    " earlier commit used the file",
                )

    def test_no_line(self) -> None:
        """There is no line for a file that the base holds or that the tested commit lacks."""
        self.assertIsNone(self.added_line("/checkout/checker/tests/nullness/Old.java"))
        self.assertIsNone(self.added_line("/checkout/checker/tests/nullness/Absent.java"))
        self.assertIsNone(self.added_line(f"/checkout/{self.PATH}", base=self.added))
        self.assertIsNone(self.added_line(f"/checkout/{self.PATH}", base="0" * 40))

    def test_no_file_in_message(self) -> None:
        """There is no line if the message names no file, or if its name is truncated."""
        for failure in [
            "NullnessTest > run: java.lang.AssertionError",
            f"NullnessTest > run: BugInCF File: SimpleFileObject[/checkout/{self.PATH}",
        ]:
            with self.subTest(failure=failure):
                self.assertIsNone(
                    rerun_failed_ci.input_file_added_line(
                        failure, self.head, None, lambda: self.base
                    )
                )

    def test_added_by_merge(self) -> None:
        """There is no line for a file that a merge of another branch brought in."""
        path = "checker/tests/nullness/Up.java"
        other = self.repo.commit_on(self.base, path, "class Up {}\n", "Add Up")
        directory = str(self.repo.directory)
        self.repo.git("-C", directory, "checkout", "-q", "--detach", self.head)
        self.repo.git("-C", directory, "merge", "-q", "--no-edit", other)
        merge = self.repo.git("-C", directory, "rev-parse", "HEAD").strip()
        self.repo.git("-C", directory, "checkout", "-q", "-")
        self.assertIsNone(self.added_line(f"/checkout/{path}", commit=merge))


UNTESTED_SUFFIX = (
    ", and the job last succeeded without it, so that commit of the pull request, rather"
    " than a merged commit, likely caused the error"
)
"""The end of each nonempty result of untested_change_text."""


class UntestedChangeTextTest(unittest.TestCase):
    """Tests for untested_change_text."""

    def setUp(self) -> None:
        """Create a BlameRepository with a succeeded commit and two later commits.

        The job succeeded at the commit "Add A".  The commit "Add a test" follows it, and
        the commit "Change B", which the failed run tested, follows that.
        """
        self.repo = BlameRepository(self)
        self.success = self.repo.commit_on_root("src/A.java", "a\n", "Add A")
        self.added = self.repo.commit_on(self.success, "src/T.java", "t\n", "Add a test")
        self.head = self.repo.commit_on(self.added, "src/B.java", "b\n", "Change B")

    def change(self, commit: str, **kwargs: Any) -> rerun_failed_ci.LineLastChange:
        """Return a LineLastChange for line 281, which `commit` added.

        Args:
            commit: a commit's hash.
            **kwargs: other fields of the result, such as in_base, which is False unless
                kwargs gives it.

        Returns:
            The LineLastChange.
        """
        kwargs.setdefault("in_base", False)
        return rerun_failed_ci.LineLastChange(commit, "subject", 281, added=True, **kwargs)

    def test_untested(self) -> None:
        """The text names a commit after the success that no run tested."""
        self.assertEqual(
            rerun_failed_ci.untested_change_text(
                self.change(self.added), {self.head, self.success}, self.success, None
            ),
            f"; commit {self.added[:10]}, which added line 281, is not among the tested commits"
            + UNTESTED_SUFFIX,
        )
        changed = rerun_failed_ci.LineLastChange(self.added, "subject", 281, in_base=False)
        self.assertEqual(
            rerun_failed_ci.untested_change_text(changed, {self.head}, self.success, None),
            f"; commit {self.added[:10]}, which last changed line 281, is not among the"
            " tested commits" + UNTESTED_SUFFIX,
        )
        # The job first failed at a commit that descends from the commit.
        self.assertEqual(
            rerun_failed_ci.untested_change_text(
                self.change(self.added), {self.head}, self.success, self.head
            ),
            f"; commit {self.added[:10]}, which added line 281, is not among the tested commits"
            + UNTESTED_SUFFIX,
        )

    def test_no_text(self) -> None:
        """There is no text for a tested commit, an older one, or one in the base branch."""
        for change, tested, success in [
            # A run tested the commit.
            (self.change(self.added), {self.head, self.added}, self.success),
            # The job succeeded with the commit's change.
            (self.change(self.success), {self.head}, self.success),
            (self.change(self.added), {self.head}, self.head),
            # The base branch holds the commit.
            (self.change(self.added, in_base=True), {self.head}, self.success),
            # It is unknown whether the base branch holds the commit, as when the job
            # tested no pull request and the commit came in through a merge.
            (self.change(self.added, in_base=None), {self.head}, self.success),
            # The repository does not hold the succeeded commit.
            (self.change(self.added), {self.head}, "1" * 40),
        ]:
            with self.subTest(change=change, tested=tested, success=success):
                self.assertEqual(
                    rerun_failed_ci.untested_change_text(change, tested, success, None), ""
                )

    def test_merged_change(self) -> None:
        """The text does not absolve merged commits if one changed the overridden method."""
        self.assertEqual(
            rerun_failed_ci.untested_change_text(
                self.change(self.added), {self.head}, self.success, None, merged_change=True
            ),
            f"; commit {self.added[:10]}, which added line 281, is not among the tested commits,"
            " and the job last succeeded without it, so that commit of the pull request likely"
            " contributed to the error",
        )

    def test_failing_before_change(self) -> None:
        """There is no text for a commit after the job's first failure since the success."""
        # The job first failed at a commit that does not descend from the commit "Add a
        # test", so the job was failing before that commit.
        failure = self.repo.commit_on(self.success, "src/F.java", "f\n", "Change F")
        for first_failure in [failure, "1" * 40]:
            with self.subTest(first_failure=first_failure):
                self.assertEqual(
                    rerun_failed_ci.untested_change_text(
                        self.change(self.added), {self.head}, self.success, first_failure
                    ),
                    "",
                )

    def test_shallow_clone(self) -> None:
        """There is no text in a shallow clone, whose history might omit an ancestry."""
        # The commit "Add a test" is the boundary of the shallow clone, so git sees no
        # parent of it, and the commit "Add A" seems not to be its ancestor.
        (self.repo.directory / ".git" / "shallow").write_text(f"{self.added}\n")
        self.assertIsNone(rerun_failed_ci.git_is_ancestor(self.success, self.head))
        self.assertTrue(rerun_failed_ci.git_is_ancestor(self.added, self.head))
        self.assertEqual(
            rerun_failed_ci.untested_change_text(
                self.change(self.head), {self.added}, self.success, None
            ),
            "",
        )


OVERRIDE_ERROR = """\
src/B.java:3: error: [nullness:override.param] Incompatible parameter type for tree.
      Tree tree) {
           ^
  found   : @Initialized @NonNull Tree
  required: @Initialized @Nullable Tree
  Consequence: method in @Initialized @NonNull B
    @NonNull void process(@Initialized @NonNull B this, @Initialized @NonNull Tree p0)
  cannot override method in @Initialized @NonNull A<@Initialized @NonNull Store>
    @NonNull void process(@Initialized @NonNull A<@NonNull Store> this, @Nullable Tree p0)
"""
"""A diagnostic of the Checker Framework about a method that overrides A.process."""


class OverriddenMethodTest(unittest.TestCase):
    """Tests for overridden_method."""

    def overridden(self, log: str) -> rerun_failed_ci.OverriddenMethod | None:
        """Return the overridden method that examine_log finds in `log`.

        Args:
            log: a log of the failed steps of a CI job.

        Returns:
            The overridden_method of the result of examine_log.
        """
        return rerun_failed_ci.examine_log(log).overridden_method

    def test_override(self) -> None:
        """The result is the overridden method, not the overriding one."""
        expected = rerun_failed_ci.OverriddenMethod("A", "process")
        self.assertEqual(self.overridden(OVERRIDE_ERROR), expected)
        # An annotation can have arguments, and a class can have a qualified name.
        self.assertEqual(
            self.overridden(
                "src/B.java:3: error: [index:override.return] Incompatible return type.\n"
                '  cannot override method in @Foo({"a(", "b"}) org.example.A\n'
                '    @LTLengthOf("#1") int process(A this, String p0)\n'
            ),
            expected,
        )

    def test_no_override(self) -> None:
        """There is no method if the first error is not about an override."""
        other = "src/C.java:1: error: cannot find symbol\n  symbol: class D\n"
        self.assertIsNone(self.overridden(other))
        # The override error is not the error that the report shows.
        self.assertIsNone(self.overridden(other + OVERRIDE_ERROR))
        # The log ends before the line of the overridden method.
        lines = OVERRIDE_ERROR.splitlines(keepends=True)
        self.assertIsNone(self.overridden("".join(lines[:-1])))


class MethodDeclarationsTest(unittest.TestCase):
    """Tests for method_declarations."""

    def ranges(self, text: str) -> list[tuple[int, int]]:
        """Return the lines of each declaration of the method "process" in `text`.

        Args:
            text: Java source code.

        Returns:
            For each declaration, the number of its first line and of its last line.
        """
        return [(d.start, d.end) for d in rerun_failed_ci.method_declarations(text, "process")]

    def test_declarations(self) -> None:
        """Each overload's range holds its annotations and its whole signature."""
        self.assertEqual(
            self.ranges(
                "abstract class A<S> {\n"
                "  @Pure\n"
                "  @Nullable\n"
                "  protected List<? extends S> process(\n"
                "      S store,\n"
                "      @Nullable Tree tree) {\n"
                "    return null;\n"
                "  }\n"
                '  @SuppressWarnings("x") abstract void process(int i);\n'
                "}\n"
            ),
            [(2, 6), (9, 9)],
        )

    def test_one_letter_return_type(self) -> None:
        """A return type can be a single letter, with or without an annotation."""
        self.assertEqual(
            self.ranges("  T process(Tree tree);\n  @Nullable T process(int i);\n"),
            [(1, 1), (2, 2)],
        )

    def test_annotation_arguments(self) -> None:
        """A brace or semicolon in an annotation's arguments does not end the signature."""
        for annotation in ['@A({"x"})', '@A(";")', '@A({@B("x"), @B("y")})', '@A({\n"x"})']:
            with self.subTest(annotation=annotation):
                text = f"  void process(\n    {annotation} Object o,\n    @C Object p) {{\n  }}\n"
                self.assertEqual(self.ranges(text), [(1, 3 + annotation.count("\n"))])

    def test_lines_before_declaration(self) -> None:
        """The range holds each line of the annotations, and the comments among them."""
        for before in [
            '  @A(\n      value = "x",\n      offset = "1")\n',
            "  @A\n  // Why.\n",
            "  @A // Why.\n  @B\n",
            "  // Why.\n  @A\n",
            '  @A("http://x/\\"y")\n',
        ]:
            for previous in ["  }\n", "\n", "   */\n", "  @A int f;\n"]:
                with self.subTest(before=before, previous=previous):
                    self.assertEqual(
                        self.ranges(f"{previous}{before}  void process(int i) {{\n"),
                        [(2, 2 + before.count("\n"))],
                    )

    def test_text(self) -> None:
        """The text holds annotations, but not the method's body."""
        for before, body in [
            ("  void process(int i) {", " process(i - 1); }\n"),
            ("  void process(int i) {", " return process(i - 1); }\n"),
            ("  @Pure\n  int process(@A({1}) int i) {", " return 1; }\n"),
            ("class A { int process() {", " return 1; } }\n"),
            ("  void process(\n      int i);", " // Comment\n"),
        ]:
            with self.subTest(before=before):
                declarations = rerun_failed_ci.method_declarations(before + body, "process")
                self.assertEqual([d.text for d in declarations], [before])

    def test_text_without_comment_lines(self) -> None:
        """The text omits each line that holds only a comment."""
        declarations = rerun_failed_ci.method_declarations(
            "  @A\n  // Why.\n  void process(\n      // First.\n      int i) {\n", "process"
        )
        self.assertEqual([d.text for d in declarations], ["  @A\n  void process(\n      int i) {"])

    def test_uses(self) -> None:
        """A call of the method, a mention in a comment, or another method does not count."""
        self.assertEqual(
            self.ranges(
                "    process(n, store);\n"
                "    return process(n);\n"
                "    x = process(n);\n"
                "    this.process(n);\n"
                "   * Calls process(n).\n"
                "    // Calls process(n).\n"
                "    if (x) return process(n);\n"
                "    list.forEach(x -> process(x));\n"
                "    if (a > process(n)) {\n"
                "    int a, // Calls process(n).\n"
                "  void preprocess(int i) {\n"
                "  void processAll(int i) {\n"
            ),
            [],
        )


class MergedOverrideTextTest(unittest.TestCase):
    """Tests for merged_override_text."""

    METHOD = rerun_failed_ci.OverriddenMethod("Sup", "process")
    """The overridden method, which src/Sup.java declares."""

    def setUp(self) -> None:
        """Create a BlameRepository whose branch overrides a method that the base changes.

        The commit "Add Sup", at which the job succeeded, adds the method.  The branch then
        adds a class that overrides the method, and the commit "Permit null", on the base
        branch, changes the method's parameter.
        """
        self.repo = BlameRepository(self)
        self.success = self.repo.commit_on_root("src/Sup.java", self.source("Tree"), "Add Sup")
        self.own = self.repo.commit_on(self.success, "src/Sub.java", "class Sub {}\n", "Add Sub")
        self.upstream = self.repo.commit_on(
            self.success, "src/Sup.java", self.source("@Nullable Tree"), "Permit null"
        )

    def source(self, parameter_type: str, body: str = "") -> str:
        """Return the text of src/Sup.java.

        Args:
            parameter_type: the type of the parameter of the method process.
            body: the method's body.

        Returns:
            The text.
        """
        return (
            "class Sup {\n  void caller() {\n    process(null);\n  }\n\n"
            f"  void process(\n      {parameter_type} tree) {{\n    {body}\n  }}\n}}\n"
        )

    def merge(self, commit: str, other: str) -> str:
        """Return a merge of `other` into `commit`.

        Args:
            commit: the hash of the merge's first parent.
            other: the hash of its second parent.

        Returns:
            The hash of the merge.
        """
        directory = str(self.repo.directory)
        self.repo.git("-C", directory, "checkout", "-q", "--detach", commit)
        self.repo.git("-C", directory, "merge", "-q", "--no-edit", other)
        merge = self.repo.git("-C", directory, "rev-parse", "HEAD").strip()
        self.repo.git("-C", directory, "checkout", "-q", "-")
        return merge

    def text(self, head: str, method: rerun_failed_ci.OverriddenMethod | None = METHOD) -> str:
        """Return what merged_override_text returns for a job that first failed at `head`.

        Args:
            head: the hash of the commit at which the job first failed.
            method: the overridden method.

        Returns:
            The text.
        """
        return rerun_failed_ci.merged_override_text(method, self.success, head)

    def test_merged_change(self) -> None:
        """The text names the merged commit that changed the overridden method."""
        self.assertEqual(
            self.text(self.merge(self.own, self.upstream)),
            f"; merged commit {self.upstream[:10]} (Permit null) changed the overridden method"
            " Sup.process after that success, so it might have contributed to the error",
        )

    def test_two_merged_changes(self) -> None:
        """The text names each merged commit, latest first."""
        second = self.repo.commit_on(
            self.upstream, "src/Sup.java", self.source("@Nullable Object"), "Widen"
        )
        self.assertEqual(
            self.text(self.merge(self.own, second)),
            f"; merged commits {second[:10]} (Widen) and {self.upstream[:10]} (Permit null)"
            " changed the overridden method Sup.process after that success, so they might have"
            " contributed to the error",
        )

    def test_body_on_declaration_line(self) -> None:
        """A change to a body that is on the declaration's line is not a declaration change."""
        source = "class Sup {{\n  {} process() {{ return {}; }}\n}}\n"
        self.success = self.repo.commit_on_root(
            "src/Sup.java", source.format("Object", 1), "Add Sup"
        )
        own = self.repo.commit_on(self.success, "src/Sub.java", "class Sub {}\n", "Add Sub")
        body = self.repo.commit_on(
            self.success, "src/Sup.java", source.format("Object", 2), "Change the body"
        )
        self.assertEqual(self.text(self.merge(own, body)), "")
        declaration = self.repo.commit_on(
            body, "src/Sup.java", source.format("@Nullable Object", 2), "Permit null"
        )
        self.assertEqual(
            self.text(self.merge(own, declaration)),
            f"; merged commit {declaration[:10]} (Permit null) changed the overridden method"
            " Sup.process after that success, so it might have contributed to the error",
        )

    def test_annotation_changes(self) -> None:
        """A change to, or a deletion of, an annotation before the method counts."""
        bound = '  @A(\n      value = "{}",\n      offset = "1")\n'
        for before, after in [
            ("  @Pure\n", ""),
            ("  @Pure\n  // Why.\n", "  // Why.\n"),
            ("  @Pure\n  @Nullable\n", "  @Nullable\n"),
            ("  @Nullable\n  // Why.\n", "  @NonNull\n  // Why.\n"),
            (bound.format("a"), bound.format("b")),
        ]:
            with self.subTest(before=before, after=after):
                source = "class Sup {{\n  int x;\n\n{}  Object process(Tree t) {{\n  }}\n}}\n"
                self.success = self.repo.commit_on_root(
                    "src/Sup.java", source.format(before), "Add Sup"
                )
                own = self.repo.commit_on(self.success, "src/Sub.java", "class Sub {}\n", "Sub")
                change = self.repo.commit_on(
                    self.success, "src/Sup.java", source.format(after), "Change"
                )
                self.assertIn(
                    f"; merged commit {change[:10]} (Change) changed the overridden method",
                    self.text(self.merge(own, change)),
                )

    def test_changes_near_declaration(self) -> None:
        """A change to a comment, or to the line before the declaration, does not count."""
        source = "class Sup {{\n  int x;{}\n  @Pure\n{}  Object process(Tree t) {{\n  }}\n}}\n"
        self.success = self.repo.commit_on_root("src/Sup.java", source.format("", ""), "Add Sup")
        own = self.repo.commit_on(self.success, "src/Sub.java", "class Sub {}\n", "Add Sub")
        for previous, comment in [(" int y;", ""), ("", "  // Why.\n")]:
            with self.subTest(previous=previous, comment=comment):
                change = self.repo.commit_on(
                    self.success, "src/Sup.java", source.format(previous, comment), "Change"
                )
                self.assertEqual(self.text(self.merge(own, change)), "")

    def test_no_text(self) -> None:
        """There is no text unless a merged commit changed the method's declaration."""
        head = self.merge(self.own, self.upstream)
        body = self.repo.commit_on(
            self.success, "src/Sup.java", self.source("Tree", "return;"), "Change the body"
        )
        # The branch itself, not a merged commit, changed the method.
        own_change = self.repo.commit_on(
            self.own, "src/Sup.java", self.source("@Nullable Tree"), "Permit null here"
        )
        for commit, method in [
            (head, None),
            (self.own, self.METHOD),
            (self.merge(self.own, body), self.METHOD),
            (own_change, self.METHOD),
            # The repository declares no such class or no such method.
            (head, rerun_failed_ci.OverriddenMethod("Library", "process")),
            (head, rerun_failed_ci.OverriddenMethod("Sup", "absent")),
            # The repository does not hold the commit.
            (sha(1), self.METHOD),
        ]:
            with self.subTest(commit=commit, method=method):
                self.assertEqual(self.text(commit, method), "")


class TestedMergeLineTest(unittest.TestCase):
    """Tests for tested_merge_line."""

    def setUp(self) -> None:
        """Create a BlameRepository, and a base commit that its later commit lacks."""
        self.repo = BlameRepository(self)
        self.base = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change Top")

    def test_base_not_contained(self) -> None:
        """The line names the head and a base commit that the head lacks."""
        head = self.repo.later[:9]
        self.assertEqual(
            rerun_failed_ci.tested_merge_line(self.repo.later, self.base),
            f"the job tested a merge of {head} into {self.base[:9]}, a base commit that"
            f" {head} does not contain",
        )

    def test_unknown_commit(self) -> None:
        """If the clone lacks the base commit, the line does not say whether the head has it."""
        self.assertEqual(
            rerun_failed_ci.tested_merge_line(self.repo.later, sha(1)),
            f"the job tested a merge of {self.repo.later[:9]} into {sha(1)[:9]}",
        )

    def test_no_line(self) -> None:
        """There is no line if the base is unknown or if the head contains it."""
        self.assertIsNone(rerun_failed_ci.tested_merge_line(self.repo.later, None))
        self.assertIsNone(rerun_failed_ci.tested_merge_line(self.repo.later, self.repo.root))


class GhaFailedBeforeMergeLineTest(unittest.TestCase):
    """Tests for gha_failed_before_merge_line."""

    ERROR = "src/A.java:12: error: cannot find symbol"

    def setUp(self) -> None:
        """Create a BlameRepository that has a merge and a commit after the merge."""
        self.repo = BlameRepository(self)
        self.base = self.repo.commit_on_root("Base.java", "b1\n", "Add Base")
        self.other = self.repo.commit_on(self.base, "Top.java", "t1 changed\n", "Change Top")
        self.repo.git("-C", str(self.repo.directory), "merge", "-q", "--no-edit", self.other)
        self.merge = self.repo.git("-C", str(self.repo.directory), "rev-parse", "HEAD").strip()
        (self.repo.directory / "src" / "C.java").write_text("c1\n")
        self.after = self.repo.commit("Add C")

    def line(
        self,
        commit: str,
        runs: list[tuple[str, str, str]],
        event: str = "pull_request",
        statuses: dict[int, str] | None = None,
        bases: dict[int, str | None] | None = None,
    ) -> str | None:
        """Return what gha_failed_before_merge_line returns for a run of `commit`.

        Args:
            commit: the head commit of the run, whose job build failed with ERROR.
            runs: for each earlier run of the branch, latest first, its commit, the
                conclusion of its job build, and the log of that job.
            event: the event of the run.
            statuses: for the index in `runs` of each run that had not completed when it was
                cached, its current status.
            bases: for the index in `runs` of each run for a "pull_request" event, the base
                commit that its job build merged, or None if it is unknown.  Every other
                run is for a "push" event.

        Returns:
            The line, or None.
        """
        statuses = statuses or {}
        bases = bases or {}

        def jobs(_repo: str, run: int, _which: str = "latest") -> list[dict[str, object]]:
            """Return the jobs of an earlier run.

            Args:
                run: the index of the run in `runs`.

            Returns:
                The jobs, each a dict with keys "id", "name", and "conclusion".
            """
            return [
                {"id": 50, "name": "lint", "conclusion": "success"},
                {"id": run, "name": "build", "conclusion": runs[run][1]},
            ]

        run_json = {
            "id": 100,
            "head_sha": commit,
            "head_branch": "feature",
            "head_repository": {"full_name": "me/repo"},
            "workflow_id": 7,
            "created_at": "2026-12-31T00:00:00Z",
            "event": event,
        }
        failure = rerun_failed_ci.ReportedFailure.from_examination(
            "", False, rerun_failed_ci.examine_log(self.ERROR)
        )
        with (
            mock.patch.object(
                rerun_failed_ci,
                "gha_earlier_branch_runs",
                return_value=tuple(
                    {
                        "id": i,
                        "status": "in_progress" if i in statuses else "completed",
                        "head_sha": c,
                        "event": "pull_request" if i in bases else "push",
                    }
                    for i, (c, _, _) in enumerate(runs)
                ),
            ),
            mock.patch.object(
                rerun_failed_ci, "gha_run", side_effect=lambda _repo, r: {"status": statuses[r]}
            ),
            mock.patch.object(rerun_failed_ci, "gha_finished_run_jobs", side_effect=jobs),
            mock.patch.object(rerun_failed_ci, "gha_jobs", side_effect=jobs),
            mock.patch.object(
                rerun_failed_ci, "gha_merged_base", side_effect=lambda _repo, j, _head: bases[j]
            ),
            mock.patch.object(rerun_failed_ci, "gha_failure_annotations", return_value=[]),
            mock.patch.object(
                rerun_failed_ci,
                "gha_log_failed",
                side_effect=lambda _repo, r, _job: rerun_failed_ci.GhaLog(runs[r][2], None),
            ),
        ):
            return rerun_failed_ci.gha_failed_before_merge_line(
                "org/repo", run_json, "build", failure
            )

    def expected(self, commit: str) -> str:
        """Return the line that says that the job failed the same way at `commit`.

        Args:
            commit: a commit from before the merge.

        Returns:
            The line.
        """
        return (
            f"the job failed the same way at commit {commit[:9]}, before merge commit"
            f" {self.merge[:9]}, so that merge likely did not cause the failure"
        )

    def test_failed_the_same_way(self) -> None:
        """The line names the failed commit and the merge, whatever the event of the run."""
        # The line number of the error differs.
        log = self.ERROR.replace("12", "10")
        for event in ("pull_request", "push"):
            with self.subTest(event=event):
                self.assertEqual(
                    self.line(self.merge, [(self.repo.later, "failure", log)], event),
                    self.expected(self.repo.later),
                )

    def test_after_merge(self) -> None:
        """A failure at the merge itself, or after it, does not end the search."""
        self.assertEqual(
            self.line(
                self.after,
                [(self.merge, "failure", self.ERROR), (self.repo.built, "failure", self.ERROR)],
            ),
            self.expected(self.repo.built),
        )
        self.assertIsNone(self.line(self.after, [(self.merge, "failure", self.ERROR)]))

    def test_tested_merge(self) -> None:
        """The line absolves only the commits that the earlier job did not test."""
        later = self.repo.later
        runs = [(later, "failure", self.ERROR)]
        # The branch already contained the base commit that the earlier job merged.
        self.assertEqual(
            self.line(self.merge, runs, bases={0: self.repo.root}), self.expected(later)
        )
        # The merge brought in the base commit and a later commit.
        merged = f"the job failed the same way at commit {later[:9]}, tested merged into"
        before = f"before merge commit {self.merge[:9]}"
        self.assertEqual(
            self.line(self.merge, runs, bases={0: self.base}),
            f"{merged} {self.base[:9]}, {before}, so the commits after {self.base[:9]} that the"
            " merge brought in likely did not cause the failure",
        )
        # The earlier job tested every commit that the merge brought in.
        self.assertEqual(
            self.line(self.merge, runs, bases={0: self.other}),
            f"{merged} {self.other[:9]}, {before}",
        )
        # The base commit is unknown.
        self.assertEqual(
            self.line(self.merge, runs, bases={0: None}),
            f"the job failed the same way at commit {later[:9]}, {before}",
        )

    def test_success_in_unfinished_run(self) -> None:
        """A success in a run that has not completed ends the search."""
        runs = [(self.merge, "success", ""), (self.repo.later, "failure", self.ERROR)]
        self.assertIsNone(self.line(self.after, runs, statuses={0: "in_progress"}))

    def test_success_in_other_run_of_commit(self) -> None:
        """There is no line if the job also succeeded at the commit at which it failed."""
        later = self.repo.later
        built = self.repo.built
        failed = (later, "failure", self.ERROR)
        self.assertIsNone(self.line(self.merge, [failed, (later, "success", "")]))
        self.assertIsNone(
            self.line(self.merge, [failed, (later, "success", "")], statuses={1: "in_progress"})
        )
        # A success at an earlier commit is irrelevant.
        self.assertEqual(
            self.line(self.merge, [failed, (built, "success", "")]), self.expected(later)
        )

    def test_duplicate_job_names(self) -> None:
        """There is no line if a job of the same name succeeded in the run that failed."""
        with (
            mock.patch.object(
                rerun_failed_ci,
                "gha_earlier_branch_runs",
                return_value=(
                    {"id": 0, "status": "completed", "head_sha": self.repo.later, "event": "push"},
                ),
            ),
            mock.patch.object(
                rerun_failed_ci,
                "gha_finished_run_jobs",
                return_value=[
                    {"id": 1, "name": "build", "conclusion": "failure"},
                    {"id": 2, "name": "build", "conclusion": "success"},
                ],
            ),
            mock.patch.object(
                rerun_failed_ci,
                "gha_compared_outcome",
                return_value=rerun_failed_ci.FAILED_THE_SAME_WAY,
            ),
        ):
            self.assertIsNone(
                rerun_failed_ci.gha_failed_before_merge_line(
                    "org/repo",
                    {
                        "head_sha": self.merge,
                        "head_branch": "feature",
                        "head_repository": {"full_name": "me/repo"},
                        "workflow_id": 7,
                        "created_at": "2026-12-31T00:00:00Z",
                    },
                    "build",
                    rerun_failed_ci.ReportedFailure.from_examination(
                        "", False, rerun_failed_ci.examine_log(self.ERROR)
                    ),
                )
            )

    def test_show_signature(self) -> None:
        """The user's setting of log.showSignature does not affect the line."""
        # Git runs this program, which fails, to verify the signature of the merge.
        directory = str(self.repo.directory)
        raw = self.repo.git("-C", directory, "cat-file", "commit", self.merge)
        headers, message = raw.split("\n\n", 1)
        signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abcd\n -----END PGP SIGNATURE-----"
        file = self.repo.directory / ".git" / "signed-commit"
        file.write_text(f"{headers}\n{signature}\n\n{message}")
        self.merge = self.repo.git(
            "-C", directory, "hash-object", "-t", "commit", "-w", str(file)
        ).strip()
        program = self.repo.directory / ".git" / "fake-gpg"
        program.write_text("#!/bin/sh\necho 'gpg: Signature made Thu' >&2\nexit 1\n")
        program.chmod(0o755)
        self.repo.git("-C", directory, "config", "gpg.program", str(program))
        self.repo.git("-C", directory, "config", "log.showSignature", "true")
        self.assertIn(
            "gpg: Signature made",
            self.repo.git("-C", directory, "log", "-1", "--format=%H", self.merge),
        )
        self.assertEqual(
            self.line(self.merge, [(self.repo.later, "failure", self.ERROR)]),
            self.expected(self.repo.later),
        )

    def test_merged_commit(self) -> None:
        """A failure at a commit that the merge brought in does not absolve the merge."""
        self.assertIsNone(self.line(self.merge, [(self.other, "failure", self.ERROR)]))

    def test_inconclusive_runs(self) -> None:
        """The search passes over a run that says nothing about the job's code."""
        failed = (self.repo.built, "failure", self.ERROR)
        later = self.repo.later
        for conclusion in ("skipped", "cancelled"):
            with self.subTest(conclusion=conclusion):
                self.assertEqual(
                    self.line(self.merge, [(later, conclusion, ""), failed]),
                    self.expected(self.repo.built),
                )
        # A run that has not completed, and one that completed after it was cached.
        runs = [(later, "failure", self.ERROR), failed]
        self.assertEqual(
            self.line(self.merge, runs, statuses={0: "in_progress"}),
            self.expected(self.repo.built),
        )
        self.assertEqual(
            self.line(self.merge, runs, statuses={0: "completed"}), self.expected(later)
        )

    def test_no_line(self) -> None:
        """There is no line unless the latest result from before the merge is the same failure."""
        later = self.repo.later
        failed = (self.repo.built, "failure", self.ERROR)
        self.assertIsNone(self.line(self.merge, []))
        # The job succeeded since it failed.
        self.assertIsNone(self.line(self.merge, [(later, "success", ""), failed]))
        # The job succeeded at the merge, so a later commit caused the failure.
        self.assertIsNone(self.line(self.after, [(self.merge, "success", ""), failed]))
        # The job failed in a different way.
        other = "src/A.java:12: error: ';' expected"
        self.assertIsNone(self.line(self.merge, [(later, "failure", other), failed]))
        # The log shows no specific cause.
        self.assertIsNone(self.line(self.merge, [(later, "failure", "")]))
        # The history has no merge.
        self.assertIsNone(self.line(later, [failed]))
        # A commit that the clone does not hold.
        self.assertIsNone(self.line("1" * 40, [failed]))


class GhaMergeParentsLineTest(unittest.TestCase):
    """Tests for gha_merge_parents_line, gha_commit_job_outcome, and gha_commit_runs."""

    def setUp(self) -> None:
        """Create a BlameRepository whose commit "Merge" merges a commit "Change Top"."""
        self.repo = BlameRepository(self)
        self.other = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change Top")
        self.repo.git("-C", str(self.repo.directory), "merge", "-q", "--no-edit", self.other)
        self.merge = self.repo.git("-C", str(self.repo.directory), "rev-parse", "HEAD").strip()

    def line(self, commit: str, outcomes: dict[str, str], event: str = "push") -> str | None:
        """Return what gha_merge_parents_line returns for job build of a run of `commit`.

        Args:
            commit: the commit that the run tested.
            outcomes: for each commit, the outcome of job build there; "absent" for a commit
                that this does not map.
            event: the event of the run.

        Returns:
            The line, or None.
        """
        run_json = {"head_sha": commit, "workflow_id": 7, "event": event}
        with mock.patch.object(
            rerun_failed_ci,
            "gha_commit_job_outcome",
            side_effect=lambda _repo, _workflow, c, _job: outcomes.get(c, "absent"),
        ):
            return rerun_failed_ci.gha_merge_parents_line("org/repo", run_json, "build")

    def test_merge(self) -> None:
        """The line gives the job's outcome at each parent of a merge."""
        first = self.repo.later
        self.assertEqual(
            self.line(self.merge, {self.other: "success"}),
            f"the tested commit {self.merge[:9]} is a merge; the job has no result at its first"
            f" parent {first[:9]} and succeeded at its merged parent {self.other[:9]}",
        )
        self.assertEqual(
            self.line(self.merge, {first: "success", self.other: "success"}),
            f"the tested commit {self.merge[:9]} is a merge; the job succeeded at its first"
            f" parent {first[:9]} and succeeded at its merged parent {self.other[:9]}, so the"
            " merge, rather than either parent's changes alone, likely caused the failure",
        )

    def test_succeeded_at_merge(self) -> None:
        """The line does not blame a merge at which the job succeeded in another run."""
        first = self.repo.later
        self.assertEqual(
            self.line(self.merge, {first: "success", self.other: "success", self.merge: "success"}),
            f"the tested commit {self.merge[:9]} is a merge; the job succeeded at its first"
            f" parent {first[:9]} and succeeded at its merged parent {self.other[:9]}",
        )

    def test_no_line(self) -> None:
        """There is no line for a commit that is not a merge, or if no parent succeeded."""
        self.assertIsNone(self.line(self.repo.later, {self.repo.change: "success"}))
        self.assertIsNone(self.line(self.merge, {self.repo.later: "failure"}))
        # A commit that the clone does not hold.
        self.assertIsNone(self.line(sha(1), {}))
        # A run for "pull_request" tested a merge of its head, not its head.
        self.assertIsNone(self.line(self.merge, {self.other: "success"}, "pull_request"))

    def test_shallow_boundary(self) -> None:
        """The line names the parents of a merge at the boundary of a shallow clone."""
        (self.repo.directory / ".git" / "shallow").write_text(f"{self.merge}\n")
        self.assertEqual(
            self.line(self.merge, {self.other: "success"}),
            f"the tested commit {self.merge[:9]} is a merge; the job has no result at its first"
            f" parent {self.repo.later[:9]} and succeeded at its merged parent"
            f" {self.other[:9]}",
        )

    def test_outcome(self) -> None:
        """The outcome at a commit is the most informative among the runs that tested it."""
        path = f"repos/org/repo/actions/workflows/7/runs?head_sha={sha(1)}&per_page=100"
        jobs = {
            1: [{"name": "build", "conclusion": "failure"}],
            2: [{"name": "build", "conclusion": "success"}, {"name": "lint", "conclusion": None}],
            3: [{"name": "build", "conclusion": None}],
            4: [{"name": "build", "conclusion": "skipped"}],
            5: [{"name": "lint", "conclusion": "success"}],
            # A run for "pull_request", which built a merge rather than the commit.
            6: [{"name": "build", "conclusion": "success"}],
            # A run that has not completed, for which GitHub does not yet list job build.
            7: [{"name": "setup", "conclusion": None}],
            # A run that completed after gha_commit_runs read it.
            8: [{"name": "build", "conclusion": "skipped"}],
        }
        # The status of each run that had not completed when gha_commit_runs read it.
        statuses = {3: "in_progress", 7: "in_progress", 8: "completed"}
        for runs, expected in [
            ([1, 2], "success"),
            ([1, 3], "failure"),
            ([3, 4], "running"),
            ([4, 5], "skipped"),
            ([5], "absent"),
            ([], "absent"),
            ([1, 6], "failure"),
            ([6], "absent"),
            ([7], "running"),
            ([4, 7], "running"),
            ([1, 7], "failure"),
            ([8], "skipped"),
        ]:
            rerun_failed_ci.gha_commit_runs.cache_clear()
            rerun_failed_ci.gha_finished_run_jobs.cache_clear()
            # Each run is on a page of its own, so that the outcome depends on every page.
            pages = [
                {
                    "workflow_runs": [
                        {
                            "id": r,
                            "event": "pull_request" if r == 6 else "push",
                            "status": "in_progress" if r in statuses else "completed",
                        }
                    ]
                }
                for r in runs
            ]
            with (
                self.subTest(runs=runs),
                mock.patch.object(
                    request_util,
                    "gh_api",
                    side_effect=lambda p, *, paginate, pages=pages: (
                        pages if p == path and paginate else None
                    ),
                ),
                mock.patch.object(
                    rerun_failed_ci, "gha_run", side_effect=lambda _repo, r: {"status": statuses[r]}
                ),
                mock.patch.object(
                    rerun_failed_ci, "gha_jobs", side_effect=lambda _repo, r, _which: jobs[r]
                ),
            ):
                self.assertEqual(
                    rerun_failed_ci.gha_commit_job_outcome("org/repo", 7, sha(1), "build"),
                    expected,
                )

    def test_outcome_requests(self) -> None:
        """The outcomes of several jobs at a commit cost one request for each list."""
        rerun_failed_ci.gha_commit_runs.cache_clear()
        rerun_failed_ci.gha_finished_run_jobs.cache_clear()
        pages = [{"workflow_runs": [{"id": 1, "event": "push", "status": "completed"}]}]
        jobs = [
            {"name": "build", "conclusion": "success"},
            {"name": "lint", "conclusion": "failure"},
        ]
        with (
            mock.patch.object(request_util, "gh_api", return_value=pages) as gh_api,
            mock.patch.object(rerun_failed_ci, "gha_jobs", return_value=jobs) as gha_jobs,
        ):
            for job, expected in [("build", "success"), ("lint", "failure")]:
                self.assertEqual(
                    rerun_failed_ci.gha_commit_job_outcome("org/repo", 7, sha(1), job), expected
                )
        gh_api.assert_called_once()
        gha_jobs.assert_called_once()


class UndoneChangeLineTest(unittest.TestCase):
    """Tests for undone_change_line."""

    def setUp(self) -> None:
        """Create a BlameRepository, and a commit "Revert" that undoes "Change a2 again"."""
        self.repo = BlameRepository(self)
        (self.repo.directory / "src" / "A.java").write_text("a1\na2 changed\na3\n")
        self.revert = self.repo.commit("Revert")

    def undone(self, commit: str, base: str | None) -> str | None:
        """Return what undone_change_line returns for an error in src/A.java.

        Args:
            commit: the commit that the job built.
            base: the base commit, or None for none.

        Returns:
            The line, or None.
        """
        return rerun_failed_ci.undone_change_line(
            "src/A.java:3: error: cannot find symbol", commit, lambda: base
        )

    def test_undone(self) -> None:
        """A commit that removes the lines that an earlier one added, and vice versa, undid it."""
        self.assertEqual(
            self.undone(self.revert, self.repo.root),
            f"commit {self.revert[:10]} (Revert) undid the change of commit"
            f" {self.repo.later[:10]} (Change a2 again) to src/A.java",
        )
        # The error's line need not be a line that either commit changes.
        self.assertEqual(
            rerun_failed_ci.undone_change_line(
                "src/A.java:1: error: x", self.revert, lambda: self.repo.root
            ),
            self.undone(self.revert, self.repo.root),
        )

    def test_not_undone(self) -> None:
        """There is no line if no commit of the pull request undid another's change."""
        # "Change a2 again" changes the line that "Change a2" added, but it does not undo it.
        self.assertIsNone(self.undone(self.repo.later, self.repo.root))
        # The base holds the commit whose change "Revert" undid, so the pull request's
        # only commit is "Revert".
        self.assertIsNone(self.undone(self.revert, self.repo.later))
        # Another file.
        self.assertIsNone(
            rerun_failed_ci.undone_change_line(
                "src/B.java:1: error: x", self.revert, lambda: self.repo.root
            )
        )

    def commit_versions(self, path: str, *versions: str) -> list[str]:
        """Commit each of `versions` as the contents of `path`, and return the commits.

        Args:
            path: the name of a file, relative to the working tree, such as "src/C.java".
            versions: the successive contents of the file.

        Returns:
            The hash of each new commit, whose subject is "Version N", counting from 0.
        """
        file = self.repo.directory / path
        file.parent.mkdir(parents=True, exist_ok=True)
        commits = []
        for i, version in enumerate(versions):
            file.write_bytes(version.encode())
            commits.append(self.repo.commit(f"Version {i}"))
        return commits

    def undone_in(self, path: str, commit: str, base: str) -> str | None:
        """Return what undone_change_line returns for an error in `path`.

        Args:
            path: the name of a file, relative to the working tree, such as "src/C.java".
            commit: the commit that the job built.
            base: the base commit.

        Returns:
            The line, or None.
        """
        return rerun_failed_ci.undone_change_line(f"{path}:1: error: x", commit, lambda: base)

    def assert_undone(self, path: str, commits: list[str], later: int, earlier: int) -> None:
        """Assert that one of `commits` is reported to have undone another's change to `path`.

        Args:
            path: the name of a file, relative to the working tree, such as "src/C.java".
            commits: the result of commit_versions.  The first one is the base, and the
                last one is the commit that the job built.
            later: the index in `commits` of the commit that undid a change.
            earlier: the index in `commits` of the commit whose change was undone.
        """
        self.assertEqual(
            self.undone_in(path, commits[-1], commits[0]),
            f"commit {commits[later][:10]} (Version {later}) undid the change of commit"
            f" {commits[earlier][:10]} (Version {earlier}) to {path}",
        )

    def test_coincidence(self) -> None:
        """Changes of the same text in different places, or of only punctuation, do not match."""
        for versions in (
            # Add a blank line, then remove a different one.
            ("a\n\nb\nc\n", "a\n\nb\n\nc\n", "a\nb\n\nc\n"),
            # Add a statement, then remove an equal one elsewhere.
            ("a\nreturn;\nb\nc\n", "a\nreturn;\nb\nreturn;\nc\n", "a\nb\nreturn;\nc\n"),
            # Move a line twice.
            ("x\na\nb\nc\nd\n", "a\nb\nx\nc\nd\n", "a\nb\nc\nd\nx\n"),
            # Add and remove the same brace.
            ("a\nb\n", "a\n}\nb\n", "a\nb\n"),
        ):
            with self.subTest(versions=versions):
                commits = self.commit_versions("src/C.java", *versions)
                self.assertIsNone(self.undone_in("src/C.java", commits[-1], commits[0]))

    def test_shifted(self) -> None:
        """A commit can undo a change whose line numbers another commit shifted."""
        commits = self.commit_versions(
            "src/C.java", "a\nb\nc\nd\n", "a\nb\nC\nd\n", "0\na\nb\nC\nd\n", "0\na\nb\nc\nd\n"
        )
        self.assert_undone("src/C.java", commits, 3, 1)

    def test_like_diff_header(self) -> None:
        """A changed line can start with "-- " or "++ "."""
        for text in ("-- x", "++ x"):
            with self.subTest(text=text):
                commits = self.commit_versions(
                    "src/C.sql", f"a\n{text}\nb\n", "a\nb\n", f"a\n{text}\nb\n"
                )
                self.assert_undone("src/C.sql", commits, 2, 1)

    def test_restored(self) -> None:
        """There is no line if a later commit restored the change, and changed another line."""
        commits = self.commit_versions(
            "src/C.java", "a\nb\nc\nd\n", "A\nb\nc\nd\n", "a\nb\nc\nd\n", "A\nb\nc\nD\n"
        )
        self.assertIsNone(self.undone_in("src/C.java", commits[-1], commits[0]))
        # Without the restoration, the change of another line does not matter.
        commits = self.commit_versions(
            "src/C.java", "a\nb\nc\nd\n", "A\nb\nc\nd\n", "a\nb\nc\nd\n", "a\nb\nc\nD\n"
        )
        self.assert_undone("src/C.java", commits, 2, 1)

    def test_line_separators(self) -> None:
        """A character such as a form feed within a line does not end the line."""
        for separator in ("\f", "\v", "\r", "\u2028"):
            with self.subTest(separator=separator):
                commits = self.commit_versions(
                    "src/C.java",
                    f"a\nq{separator}int y;\nb\n",
                    f"a\nq{separator}int x;\nb\n",
                    f"a\nq{separator}int z;\nb\n",
                )
                self.assertIsNone(self.undone_in("src/C.java", commits[-1], commits[0]))

    def test_merged_branch(self) -> None:
        """A commit that a merge brings in is not the pull request's own."""
        base = self.revert
        self.repo.git("checkout", "-q", "-b", "other")
        self.commit_versions(
            "src/A.java", "a1\nfix\na3\n", "a1\na2 changed\na3\n", "a1\nmore\na3\n"
        )
        self.repo.git("checkout", "-q", "-b", "pull-request", base)
        (self.repo.directory / "src" / "B.java").write_text("b2\n")
        self.repo.commit("Change B")
        self.repo.git("merge", "-q", "--no-ff", "-m", "Merge", "other")
        commit = self.repo.git("rev-parse", "HEAD").strip()
        self.assertIsNone(self.undone(commit, base))

    def test_glob_characters(self) -> None:
        """A file name that contains glob characters matches only the file itself."""
        base = self.commit_versions("src/[id]/A.java", "a\n")[0]
        commit = self.commit_versions("src/i/A.java", "a\n", "b\n", "a\n")[-1]
        self.assertIsNone(self.undone_in("src/[id]/A.java", commit, base))
        commits = self.commit_versions("src/[id]/A.java", "a\nz\n", "b\nz\n", "a\nz\n")
        self.assert_undone("src/[id]/A.java", commits, 2, 1)

    def test_unknown_base(self) -> None:
        """There is no line if the base is unknown."""
        self.assertIsNone(self.undone(self.revert, None))
        self.assertIsNone(
            rerun_failed_ci.undone_change_line("src/A.java:3: error: x", self.revert, None)
        )


def error_line_last_change(
    error: str, *args: object, **kwargs: object
) -> rerun_failed_ci.LineLastChange | None:
    """Return what rerun_failed_ci.error_line_last_change returns for the line of `error`.

    Args:
        error: a compiler's diagnostic, as compiler_error returns it.
        args: the arguments of rerun_failed_ci.error_line_last_change after the first.
        kwargs: the keyword arguments of rerun_failed_ci.error_line_last_change.

    Returns:
        The commit that last changed the line, or None if `error` names no line or if
        rerun_failed_ci.error_line_last_change returns None.
    """
    location = rerun_failed_ci.SourceLocation.from_diagnostic(error)
    return rerun_failed_ci.error_line_last_change(location, *args, **kwargs) if location else None


class ErrorLineLastChangeTest(unittest.TestCase):
    """Tests for error_line_last_change."""

    def setUp(self) -> None:
        """Create a BlameRepository."""
        self.repo = BlameRepository(self)

    def last_change(self, error: str, commit: str | None = None) -> str | None:
        """Return the description of what error_line_last_change returns for `error` at `commit`.

        Args:
            error: a compiler's diagnostic, as compiler_error returns it.
            commit: a commit's hash; by default, the commit "Add B".

        Returns:
            The description of the commit that last changed the error's line, or None.
        """
        change = error_line_last_change(error, commit or self.repo.built)
        return change.description() if change else None

    def test_last_change(self) -> None:
        """The description names the commit that last changed the line, as of the built commit."""
        expected = f"commit {self.repo.change[:10]} (Change a2) last changed line 2"
        for error in [
            "src/A.java:2: error: cannot find symbol",
            "src/A.java:2:5: error: expected ';'",
            "src/A.java:2: warning: [nullness:argument] x",
            "e: src/A.java:2:5 Unresolved reference: foo",
            "e: src/A.java: (2, 5): Unresolved reference: foo",
            "[ERROR] src/A.java:[2,5] cannot find symbol",
        ]:
            with self.subTest(error=error):
                self.assertEqual(self.last_change(error), expected)
        # If the error names the file by another name, the description gives its path.
        for error in [
            "./src/A.java:2: error: cannot find symbol",
            "src\\A.java:2: error: cannot find symbol",
            # An absolute name whose prefix CI_WORKSPACE_RE does not match.
            "/checkout/src/A.java:2: error: cannot find symbol",
            "e: file:///checkout/src/A.java:2:5 Unresolved reference: foo",
            "D:\\checkout\\src\\A.java:2: error: cannot find symbol",
            "[ERROR] /D:/checkout/src/A.java:[2,5] cannot find symbol",
            # A name relative to a subdirectory, which git rejects as outside the
            # repository.
            "../src/A.java:2: error: cannot find symbol",
            "../../build/../src/A.java:2: error: cannot find symbol",
            "/checkout/build/../src/A.java:2: error: cannot find symbol",
            # A name with a ".." component that follows a directory.
            "src/sub/../A.java:2: error: cannot find symbol",
            "/checkout/src/sub/../A.java:2: error: cannot find symbol",
        ]:
            with self.subTest(error=error):
                self.assertEqual(self.last_change(error), f"{expected} of src/A.java")
        # A ".." component resolves to the file in "mod", not to the file of the same name
        # outside "mod".
        (self.repo.directory / "mod" / "src").mkdir(parents=True)
        (self.repo.directory / "mod" / "src" / "A.java").write_text("m1\nm2\n")
        with_mod = self.repo.commit("Add mod")
        for error in [
            "mod/build/../src/A.java:2: error: x",
            "/checkout/mod/build/../src/A.java:2: error: x",
        ]:
            with self.subTest(error=error):
                self.assertEqual(
                    self.last_change(error, with_mod),
                    f"commit {with_mod[:10]} (Add mod) added line 2 of mod/src/A.java",
                )
        # A later commit changed the line, but the job built an earlier commit.
        self.assertEqual(
            self.last_change("src/A.java:2: error: x", self.repo.later),
            f"commit {self.repo.later[:10]} (Change a2 again) last changed line 2",
        )
        # A root commit, in a clone that holds the whole history, added the line.
        self.assertEqual(
            self.last_change("src/A.java:3: error: x"),
            f"commit {self.repo.root[:10]} (Add A) added line 3",
        )

    def file_last_change(self, file: str) -> str | None:
        """Return the description of what error_line_last_change returns for line 1 of `file`.

        Args:
            file: the name of a source file, as the report of a crash gives it.

        Returns:
            The description of the commit that last changed the line, or None.
        """
        change = rerun_failed_ci.error_line_last_change(
            rerun_failed_ci.SourceLocation(file, 1), self.repo.built
        )
        return change.description() if change else None

    def test_crash_in_workspace(self) -> None:
        """A crash report can name a file by its absolute name in the CI service's workspace."""
        expected = f"commit {self.repo.root[:10]} (Add A) added line 1"
        for workspace in [
            "/home/runner/work/repo/repo/",
            "/Users/runner/work/repo/repo/",
            "D:\\a\\repo\\repo\\",
            "/__w/repo/repo/",
            "/home/vsts/work/1/s/",
            "/Users/runner/work/1/s/",
            "D:\\a\\1\\s\\",
            "/home/circleci/project/",
        ]:
            separator = "\\" if "\\" in workspace else "/"
            with self.subTest(workspace=workspace):
                self.assertEqual(
                    self.file_last_change(f"{workspace}src{separator}A.java"),
                    f"{expected} of src/A.java",
                )
                self.assertEqual(
                    self.file_last_change(f"{workspace}Top.java"),
                    f"{expected} of Top.java",
                )
                # The top-level directory has no A.java.  The crash is not in src/A.java.
                self.assertIsNone(self.file_last_change(f"{workspace}A.java"))
                # This repository contains src/A.java, but the crash is in a file that the
                # commit lacks:  a file of a clone within the workspace, or a generated file.
                for directory in ["jdk", f"build{separator}generated"]:
                    self.assertIsNone(
                        self.file_last_change(
                            f"{workspace}{directory}{separator}src{separator}A.java"
                        )
                    )

    def test_crash_beside_workspace(self) -> None:
        """A crash in a file that a ".." component puts outside the workspace has no commit."""
        expected = f"commit {self.repo.root[:10]} (Add A) added line 1 of src/A.java"
        for workspace in [
            "/home/runner/work/repo/repo/",
            "file:///home/runner/work/repo/repo/",
            "D:\\a\\repo\\repo\\",
            "/__w/repo/repo/",
            "/home/vsts/work/1/s/",
            "/__w/1/s/",
            "D:\\a\\1\\s\\",
        ]:
            separator = "\\" if "\\" in workspace else "/"
            for name, description in [
                # This repository contains src/A.java, but the crash is in another repository.
                ("../jdk/src/A.java", None),
                ("mod/../../jdk/src/A.java", None),
                # These ".." components do not lead out of the workspace.
                ("mod/../src/A.java", expected),
                ("mod/../A.java", None),
            ]:
                file = workspace + name.replace("/", separator)
                with self.subTest(file=file):
                    self.assertEqual(self.file_last_change(file), description)

    def test_added_line(self) -> None:
        """The description says "added" for a line that a commit inserted into a file."""
        (self.repo.directory / "src" / "A.java").write_text("a1\na2 changed again\nnew\na3\n")
        inserted = self.repo.commit("Insert a line")
        self.assertEqual(
            self.last_change("src/A.java:3: error: x", inserted),
            f"commit {inserted[:10]} (Insert a line) added line 3",
        )
        # The line after the inserted line moved, but the commit did not change it.
        self.assertEqual(
            self.last_change("src/A.java:4: error: x", inserted),
            f"commit {self.repo.root[:10]} (Add A) added line 4",
        )
        # A commit that replaces a line changes it rather than adding it.
        self.assertEqual(
            self.last_change("src/A.java:2: error: x", inserted),
            f"commit {self.repo.later[:10]} (Change a2 again) last changed line 2",
        )

    def test_added_line_with_color(self) -> None:
        """The description says "added" even if the configuration forces colored output."""
        (self.repo.directory / "src" / "A.java").write_text("a1\na2 changed again\nnew\na3\n")
        inserted = self.repo.commit("Insert a line")
        self.repo.git("-C", str(self.repo.directory), "config", "color.ui", "always")
        self.assertEqual(
            self.last_change("src/A.java:3: error: x", inserted),
            f"commit {inserted[:10]} (Insert a line) added line 3",
        )

    def test_unknown(self) -> None:
        """The description is None if git cannot name the commit that last changed the line."""
        for error, commit in [
            # The file has only 3 lines.
            ("src/A.java:4: error: x", self.repo.built),
            # The built commit has no such file.
            ("src/C.java:1: error: x", self.repo.built),
            ("src/B.java:1: error: x", self.repo.change),
            # A file name with one component matches no file unless it is relative.
            ("/checkout/Top.java:1: error: x", self.repo.built),
            ("../Top.java:1: error: x", self.repo.built),
            # The repository does not hold the commit.
            ("src/A.java:2: error: x", "1" * 40),
            # The commit is not a full hash.
            ("src/A.java:2: error: x", self.repo.built[:10]),
            ("src/A.java:2: error: x", "HEAD"),
            # The diagnostic names no line.
            ("src/A.java: error: x", self.repo.built),
        ]:
            with self.subTest(error=error, commit=commit):
                self.assertIsNone(self.last_change(error, commit))
        self.assertEqual(
            self.last_change("Top.java:1: error: x"),
            f"commit {self.repo.root[:10]} (Add A) added line 1",
        )

    def commit_by(self, name: str, email: str, path: str, text: str, message: str) -> str:
        """Write `path` and commit it, with an author other than the default, on the branch.

        Args:
            name: the name of the commit's author, such as "Jane Doe".
            email: the email address of the commit's author, such as "jane@example.com".
            path: the name of a file, relative to the working tree, such as "Top.java".
            text: the new contents of the file.
            message: a commit message.

        Returns:
            The hash of the new commit.
        """
        directory = str(self.repo.directory)
        (self.repo.directory / path).write_text(text)
        self.repo.git("-C", directory, "add", "-A")
        self.repo.git(
            *("-c", f"user.name={name}", "-c", f"user.email={email}"),
            *("-C", directory, "commit", "-q", "-m", message),
        )
        return self.repo.git("-C", directory, "rev-parse", "HEAD").strip()

    def test_other_author(self) -> None:
        """The description names a pull request's change's author who is not the PR's author."""
        error = "src/A.java:2: error: x"

        def description(commit: str, base: str | None) -> str | None:
            """Return the description of the last change of the error's line at `commit`.

            Args:
                commit: the hash of the commit that the job built.
                base: the hash of the pull request's base commit, or None if it is unknown.

            Returns:
                The description, or None if error_line_last_change returns None.
            """
            change = error_line_last_change(error, commit, get_base=lambda: base)
            return change.description() if change else None

        # The pull request's commits are those after the commit "Add A", and the
        # pull request's first commit, "Change a2", has the default author.
        root = self.repo.root
        by_other = self.commit_by(
            "Other Person", "other@example.com", "src/A.java", "a1\na2 by other\na3\n",
            "Change a2 as a reviewer",
        )  # fmt: skip
        (self.repo.directory / "Top.java").write_text("t1 changed\n")
        last = self.repo.commit("Change t1")
        by_other_text = (
            f"commit {by_other[:10]} (Change a2 as a reviewer), by Other Person rather than"
            " by the pull request's author, last changed line 2"
        )
        plain = f"commit {by_other[:10]} (Change a2 as a reviewer) last changed line 2"
        self.assertEqual(description(last, root), by_other_text)
        # The reviewer wrote the commit that the job built.
        self.assertEqual(description(by_other, root), by_other_text)
        # The base is unknown, as for a push build, or holds the commit that the job
        # built, as after the pull request landed.
        for base in [None, last]:
            with self.subTest(base=base):
                self.assertEqual(description(last, base), plain)
        # The base branch holds the reviewer's commit.
        self.assertEqual(
            description(last, by_other),
            f"commit {by_other[:10]} (Change a2 as a reviewer), which the pull request's"
            " base branch holds, last changed line 2, so the pull request does not change"
            " that line",
        )
        # The pull request's author changed the line, with an email address that differs
        # only in case, and then a reviewer wrote the commit that the job built.
        by_author = self.commit_by(
            "Test", "TEST@Example.com", "src/A.java", "a1\na2 by author\na3\n",
            "Change a2 as the author",
        )  # fmt: skip
        reviewed = self.commit_by(
            "Other Person", "other@example.com", "Top.java", "t1 by other\n", "Change t1"
        )
        self.assertEqual(
            description(reviewed, root),
            f"commit {by_author[:10]} (Change a2 as the author) last changed line 2",
        )

    def test_bare_file_name(self) -> None:
        """A bare file name names the one file of the tree, in any directory, of that name."""
        # The Checker Framework's tests of diagnostics name a file by its bare name.
        self.assertEqual(
            self.last_change("A.java:2: error: [assignment] x"),
            f"commit {self.repo.change[:10]} (Change a2) last changed line 2 of src/A.java",
        )
        self.assertEqual(
            self.last_change("B.java:1: error: x"),
            f"commit {self.repo.built[:10]} (Add B) added line 1 of src/B.java",
        )
        for error in [
            # No file of the tree has the name.
            "C.java:1: error: x",
            # Only a relative bare name names a file in any directory.
            "/checkout/A.java:2: error: x",
            "../A.java:2: error: x",
        ]:
            with self.subTest(error=error):
                self.assertIsNone(self.last_change(error))
        # Two files of the tree have the name.
        (self.repo.directory / "mod").mkdir()
        (self.repo.directory / "mod" / "A.java").write_text("m1\nm2\n")
        with_mod = self.repo.commit("Add mod")
        self.assertIsNone(self.last_change("A.java:2: error: x", with_mod))

    def test_control_characters_in_path(self) -> None:
        """A report escapes the control characters of a path, which git uses unescaped."""
        directory = self.repo.directory / "\x1b[2J\u00e9 \u009b"
        directory.mkdir()
        file = directory / "C.java"
        file.write_text("c1\nc2\n")
        self.repo.commit("Add C")
        file.write_text("c1\nc2 changed\n")
        change = self.repo.commit("Change c2")
        error = "C.java:2: error: x"
        escaped = "\\x1b[2J\u00e9 \\x9b/C.java"
        self.assertEqual(
            self.last_change(error, change),
            f"commit {change[:10]} (Change c2) last changed line 2 of {escaped}",
        )
        file.write_text("c1\nc2\n")
        undo = self.repo.commit("Undo c2")
        self.assertEqual(
            rerun_failed_ci.undone_change_line(error, undo, lambda: self.repo.root),
            f"commit {undo[:10]} (Undo c2) undid the change of commit {change[:10]}"
            f" (Change c2) to {escaped}",
        )

    def test_description_with_path(self) -> None:
        """The path follows the line number, whatever else the description says."""
        change = rerun_failed_ci.LineLastChange("0" * 40, "S", 2, path="src/A.java")
        for replacements, expected in [
            ({}, "commit 0000000000 (S) last changed line 2 of src/A.java"),
            ({"added": True}, "commit 0000000000 (S) added line 2 of src/A.java"),
            (
                {"in_base": False, "other_author": "Jane Doe"},
                (
                    "commit 0000000000 (S), by Jane Doe rather than by the pull request's author,"
                    " last changed line 2 of src/A.java"
                ),
            ),
            (
                {"in_base": True},
                (
                    "commit 0000000000 (S), which the pull request's base branch holds, last"
                    " changed line 2 of src/A.java, so the pull request does not change that line"
                ),
            ),
        ]:
            with self.subTest(replacements=replacements):
                self.assertEqual(change._replace(**replacements).description(), expected)

    def test_merged_base(self) -> None:
        """For a merge, the description names the commit only if the merge kept the file."""
        error = "src/A.java:2: error: x"
        expected = f"commit {self.repo.change[:10]} (Change a2) last changed line 2"
        kept = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change t1")
        moved = self.repo.commit_on_root("src/A.java", "a0\na1\na2\na3\n", "Insert a0")
        change = error_line_last_change(error, self.repo.built, lambda: kept)
        self.assertIsNotNone(change)
        assert change
        self.assertEqual(change.description(), expected)
        for merged_base in [
            # The base changed the file, so the merge's line 2 can differ from the head's.
            moved,
            # The base changed the file since the merge base, which is the head.
            self.repo.later,
            # The repository does not hold the base.
            "1" * 40,
            # The base is not a full hash.
            kept[:10],
            # The base is unknown.
            None,
        ]:
            with self.subTest(merged_base=merged_base):
                self.assertIsNone(
                    error_line_last_change(
                        error, self.repo.built, lambda merged_base=merged_base: merged_base
                    )
                )

    def test_merged_base_rename(self) -> None:
        """For a merge, the description is None if the base changed a file the head renamed."""
        renamed = self.repo.rename_on_root("Top.java", "src/T.java", "Rename Top.java")
        inserted = self.repo.commit_on_root("Top.java", "t0\nt1\n", "Insert t0")
        # The merge's src/T.java has the base's line t0 as its line 1.
        self.assertIsNone(
            error_line_last_change("src/T.java:1: error: x", renamed, lambda: inserted)
        )

    def test_merged_base_other_file(self) -> None:
        """For a merge, the description is None if the merge resolves the file differently."""
        error = "/checkout/lib/src/A.java:2: error: x"
        # The head resolves the name to src/A.java, but the merge resolves it to the base's
        # lib/src/A.java.
        added = self.repo.commit_on_root("lib/src/A.java", "l1\nl2\n", "Add lib/src/A.java")
        self.assertIsNone(error_line_last_change(error, self.repo.built, lambda: added))

    def test_merged_base_not_needed(self) -> None:
        """For a merge, the description does not ask for the base if it cannot use it."""
        get_merged_base = mock.Mock(return_value=self.repo.root)
        # The built commit has no such file.
        self.assertIsNone(
            error_line_last_change("src/C.java:1: error: x", self.repo.built, get_merged_base)
        )
        shallow = self.repo.directory.parent / "shallow"
        self.repo.git("clone", "-q", "--depth", "2", f"file://{self.repo.directory}", str(shallow))
        os.chdir(shallow)
        self.assertIsNone(
            error_line_last_change("src/A.java:2: error: x", self.repo.later, get_merged_base)
        )
        get_merged_base.assert_not_called()

    def test_merged_base_is_base(self) -> None:
        """For a merge, the change is in the base if the merged base holds its commit."""
        error = "src/A.java:2: error: x"
        holds = self.repo.commit_on(self.repo.change, "Top.java", "t1 changed\n", "Change t1")
        lacks = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change t1")
        for merged_base, pr_base, in_base in [
            # The merged base, which the job tested, decides, not the base branch's head.
            (holds, lacks, True),
            (lacks, holds, False),
        ]:
            with self.subTest(merged_base=merged_base):
                get_base = mock.Mock(return_value=pr_base)
                change = error_line_last_change(
                    error, self.repo.built, lambda merged_base=merged_base: merged_base, get_base
                )
                self.assertIsNotNone(change)
                assert change
                self.assertEqual(change.commit, self.repo.change)
                self.assertEqual(change.in_base, in_base)
                get_base.assert_not_called()
        # Without a merge, the base branch's head decides.
        change = error_line_last_change(error, self.repo.built, None, lambda: holds)
        self.assertIsNotNone(change)
        assert change
        self.assertTrue(change.in_base)

    def test_not_in_repository(self) -> None:
        """The description is None if the current directory is not in a git repository."""
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": tmp}):
                self.assertIsNone(self.last_change("src/A.java:2: error: x"))

    def test_shallow_clone(self) -> None:
        """The description is None if a shallow clone's history ends before the change."""
        shallow = self.repo.directory.parent / "shallow"
        self.repo.git("clone", "-q", "--depth", "2", f"file://{self.repo.directory}", str(shallow))
        os.chdir(shallow)
        # The clone holds the commits "Add B" and "Change a2 again".
        self.assertIsNone(self.last_change("src/A.java:3: error: x"))
        self.assertEqual(
            self.last_change("src/A.java:2: error: x", self.repo.later),
            f"commit {self.repo.later[:10]} (Change a2 again) last changed line 2",
        )

    def test_subdirectory(self) -> None:
        """The description names the commit if the current directory is a subdirectory."""
        os.chdir(self.repo.directory / "src")
        self.assertEqual(
            self.last_change("src/A.java:2: error: x"),
            f"commit {self.repo.change[:10]} (Change a2) last changed line 2",
        )

    def test_ignore_revs_file(self) -> None:
        """The description names a commit that the configuration blame.ignoreRevsFile lists."""
        expected = f"commit {self.repo.change[:10]} (Change a2) last changed line 2"
        directory = str(self.repo.directory)
        # A file that does not exist.
        self.repo.git("-C", directory, "config", "blame.ignoreRevsFile", "missing-revs")
        self.assertEqual(self.last_change("src/A.java:2: error: x"), expected)
        # A file that lists the commit that last changed the line.
        (self.repo.directory / "ignored-revs").write_text(f"{self.repo.change}\n")
        self.repo.git("-C", directory, "config", "blame.ignoreRevsFile", "ignored-revs")
        self.assertEqual(self.last_change("src/A.java:2: error: x"), expected)

    def test_other_repository(self) -> None:
        """The description is None if the error is in a submodule or another repository."""
        expected = f"commit {self.repo.change[:10]} (Change a2) last changed line 2 of src/A.java"
        for error in [
            "/__w/repo/other/src/A.java:2: error: x",
            "/home/runner/work/repo/other/src/A.java:2: error: x",
            "D:\\a\\repo\\other\\src\\A.java:2: error: x",
            "/__w/repo/repo/../other/src/A.java:2: error: x",
        ]:
            with self.subTest(error=error):
                self.assertIsNone(self.last_change(error))
        # The job's own repository, if compiler_error has not removed its directory.
        for error in [
            "/__w/repo/repo/src/A.java:2: error: x",
            "/__w/repo/other/../repo/src/A.java:2: error: x",
            "/home/vsts/work/1/other/../s/src/A.java:2: error: x",
            "D:\\a\\repo\\other\\..\\repo\\src\\A.java:2: error: x",
        ]:
            with self.subTest(error=error):
                self.assertEqual(self.last_change(error), expected)
        # A commit whose tree has a submodule "lib", whose commit the repository holds,
        # and a submodule "absent", whose commit the repository does not hold.
        directory = str(self.repo.directory)
        for submodule, commit in [("lib", self.repo.root), ("absent", "1" * 40)]:
            self.repo.git(
                *("-C", directory, "update-index", "--add"),
                *("--cacheinfo", f"160000,{commit},{submodule}"),
            )
        self.repo.git("-C", directory, "commit", "-q", "-m", "Add submodules")
        with_lib = self.repo.git("-C", directory, "rev-parse", "HEAD").strip()
        for error in [
            "lib/src/A.java:2: error: x",
            "/checkout/lib/src/A.java:2: error: x",
            "absent/src/A.java:2: error: x",
            "../absent/src/A.java:2: error: x",
        ]:
            with self.subTest(error=error):
                self.assertIsNone(self.last_change(error, with_lib))
        self.assertEqual(
            self.last_change("src/A.java:2: error: x", with_lib),
            f"commit {self.repo.later[:10]} (Change a2 again) last changed line 2",
        )
        # A bare file name could name a file in a submodule, whose files ls-tree does not
        # list, so the one file of that name outside the submodules does not count.
        self.assertIsNone(self.last_change("A.java:2: error: x", with_lib))

    def test_base(self) -> None:
        """The change is in the base if the base branch holds the commit that changed the line."""
        error = "src/A.java:2: error: x"
        commit = f"commit {self.repo.change[:10]} (Change a2)"
        other = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change t1")
        sibling = self.repo.commit_on(self.repo.change, "Top.java", "t1 changed\n", "Change t1")
        for base, in_base in [
            # The base is the commit that last changed the line, or descends from it but not
            # from the built commit.
            (self.repo.change, True),
            (sibling, True),
            # The base descends from the built commit, as after the pull request landed, so
            # it holds the pull request's own commits too.
            (self.repo.built, False),
            (self.repo.later, False),
            # The base does not descend from the commit that last changed the line.
            (self.repo.root, False),
            (other, False),
            # The repository does not hold the base.
            ("1" * 40, None),
            # The base is not a full hash.
            (self.repo.later[:10], None),
            # The base is unknown.
            (None, None),
        ]:
            with self.subTest(base=base):
                change = error_line_last_change(
                    error, self.repo.built, get_base=lambda base=base: base
                )
                self.assertIsNotNone(change)
                assert change
                self.assertEqual(change.in_base, in_base)
                self.assertEqual(
                    change.description(),
                    (
                        f"{commit}, which the pull request's base branch holds, last changed"
                        " line 2, so the pull request does not change that line"
                        if in_base
                        else f"{commit} last changed line 2"
                    ),
                )
        # The base is not asked for if git cannot name the commit that last changed the line.
        get_base = mock.Mock(return_value=self.repo.later)
        self.assertIsNone(
            error_line_last_change("src/C.java:1: error: x", self.repo.built, get_base=get_base)
        )
        get_base.assert_not_called()

    def test_suffix(self) -> None:
        """The description follows the error, and `fix-ci` still finds the file of diagnostics."""
        error = "src/A.java:2: error: [nullness:argument] x"
        examination = rerun_failed_ci.examine_log(
            f"+ ci-lint-diff /tmp/w.txt\n/__w/repo/repo/{error}\n"
            "* What went wrong:\nExecution failed for task ':compileJava'.\n"
        )
        last_change = error_line_last_change(error, self.repo.built)
        assert last_change
        in_base = last_change._replace(in_base=True)
        nearby = (
            ", and ci-lint-diff reported the error because the pull request changes a nearby line"
        )
        # The sed command with which `fix-ci` (in mernst/mdedots) extracts the file.
        fix_ci = re.compile(
            r"^ +.*: (timed out, )?not transient;.*; ci-lint-diff reported it, from the"
            r" diagnostics in ([^ ;]+).*"
        )
        for change, explanation in [(last_change, ""), (in_base, nearby)]:
            with self.subTest(in_base=change.in_base):
                suffix = examination._replace(last_change=change).not_transient_suffix()
                self.assertEqual(
                    suffix,
                    f"; error: {error}; ci-lint-diff reported it, from the diagnostics in"
                    f" /tmp/w.txt; {change.description()}{explanation}; Gradle task"
                    " :compileJava failed",
                )
                match = fix_ci.match(f"  build: not transient{suffix}")
                self.assertIsNotNone(match)
                assert match
                self.assertEqual(match[2], "/tmp/w.txt")
        # If ci-lint-diff did not report the error, the suffix does not say that it did.
        suffix = examination._replace(lint_diff=None, last_change=in_base).not_transient_suffix()
        self.assertEqual(
            suffix, f"; error: {error}; {in_base.description()}; Gradle task :compileJava failed"
        )


class LastChangeRerunTest(RerunTestCase):
    """Tests that rerun-failed-ci reports the commit that last changed an error's line."""

    ERROR = "src/A.java:2: error: cannot find symbol"

    def setUp(self) -> None:
        """Create a BlameRepository."""
        super().setUp()
        self.repo = BlameRepository(self)
        self.expected = (
            f"not transient; error: {self.ERROR}; commit {self.repo.change[:10]} (Change a2)"
            " last changed line 2\n"
        )

    def test_circleci(self) -> None:
        """A CircleCI job's line names the commit that last changed the error's line."""
        s = self.server
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed")])
        s.circleci_job(41, f"/home/circleci/project/{self.ERROR}")
        s.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/41"]["vcs_revision"] = self.repo.built
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}")
        self.assertIn(f"  job41: {self.expected}", output)

    def test_github_actions(self) -> None:
        """A GitHub Actions job's line names the commit, unless the run built a merge."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        run = s.gh["repos/org/repo/actions/runs/100"]
        run["head_sha"] = self.repo.built
        s.gha_job(101, f"/home/runner/work/repo/repo/{self.ERROR}")
        url = "https://github.com/org/repo/actions/runs/100"
        unknown = f"  a: not transient; error: {self.ERROR}\n"
        # A run for a pull_request event built a merge commit, not the head commit, and
        # the GitHub API serves no log that names the merge's base.
        output = self.assert_reruns([], url)
        self.assertIn(unknown, output)

        def checkout_log(head: str, base: str, last: str = "Done") -> None:
            """Serve a whole log of job 101 that shows a checkout of a merge of `head`.

            Args:
                head: the full hash of the merged head commit.
                base: the full hash of the commit into which the job merged `head`.
                last: the text of the log's last line.
            """
            s.gh["repos/org/repo/actions/jobs/101/logs"] = (
                "\ufeff2026-12-03T13:36:00.4940402Z HEAD is now at 1234567"
                f" Merge {head} into {base}\r\n2026-12-03T13:36:01.4940402Z {last}\r\n"
            )

        # The base did not change src/A.java, so the merge's line 2 is the head's.
        kept = self.repo.commit_on_root("Top.java", "t1 changed\n", "Change t1")
        checkout_log(self.repo.built, kept)
        output = self.assert_reruns([], url)
        self.assertIn(f"  a: {self.expected}", output)
        # The log holds a color code, as Gradle writes, which `gh api` prints only with
        # --allow-escape-sequences.
        checkout_log(self.repo.built, kept, "\x1b[31mFAILURE\x1b[0m")
        output = self.assert_reruns([], url)
        self.assertIn(f"  a: {self.expected}", output)
        # The base changed src/A.java.
        moved = self.repo.commit_on_root("src/A.java", "a0\na1\na2\na3\n", "Insert a0")
        checkout_log(self.repo.built, moved)
        output = self.assert_reruns([], url)
        self.assertIn(unknown, output)
        # The log shows a merge of a commit other than the run's head.
        checkout_log(self.repo.change, kept)
        output = self.assert_reruns([], url)
        self.assertIn(unknown, output)
        run["event"] = "push"
        output = self.assert_reruns([], url)
        self.assertIn(f"  a: {self.expected}", output)

    def test_pr_base(self) -> None:
        """A job's line says whether the pull request changes the line of an error."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        run = s.gh["repos/org/repo/actions/runs/100"]
        run["head_sha"] = self.repo.built
        run["event"] = "push"
        s.pr_checks["6"] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        s.pr_bases["6"] = self.repo.commit_on(
            self.repo.change, "Top.java", "t1 changed\n", "Change t1"
        )
        error = f"/home/runner/work/repo/repo/{self.ERROR}"
        commit = f"commit {self.repo.change[:10]} (Change a2)"
        last_change = f"{commit} last changed line 2"
        in_base = (
            f"{commit}, which the pull request's base branch holds, last changed line 2, so"
            " the pull request does not change that line"
        )
        # The base branch holds the commit that last changed the line of a compiler's
        # error that ci-lint-diff did not report.
        s.gha_job(101, error)
        output = self.assert_reruns([], "6")
        self.assertIn(f"  a: not transient; error: {self.ERROR}; {in_base}\n", output)
        self.assertEqual(s.pr_base_requests, ["6"])
        s.pr_base_requests.clear()
        # The base branch holds the commit that last changed the line of a compiler's
        # error that ci-lint-diff reported.
        s.gha_job(101, f"+ ci-lint-diff /tmp/w.txt\n{error}")
        output = self.assert_reruns([], "6")
        self.assertIn(
            f"  a: not transient; error: {self.ERROR}; ci-lint-diff reported it, from the"
            f" diagnostics in /tmp/w.txt; {in_base}, and ci-lint-diff reported the error"
            " because the pull request changes a nearby line\n",
            output,
        )
        self.assertEqual(s.pr_base_requests, ["6"])
        # The base branch does not hold that commit, or `gh` cannot name the base.
        for base in [self.repo.root, None]:
            with self.subTest(base=base):
                if base is None:
                    del s.pr_bases["6"]
                else:
                    s.pr_bases["6"] = base
                output = self.assert_reruns([], "6")
                self.assertIn(
                    f"  a: not transient; error: {self.ERROR}; ci-lint-diff reported it, from"
                    f" the diagnostics in /tmp/w.txt; {last_change}\n",
                    output,
                )
        # A URL names no pull request, so no base.
        s.pr_base_requests.clear()
        output = self.assert_reruns([], "https://github.com/org/repo/actions/runs/100")
        self.assertIn(f"; {last_change}\n", output)
        self.assertEqual(s.pr_base_requests, [])

    def test_azure(self) -> None:
        """An Azure Pipelines job's line names the commit that last changed the error's line."""
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.urls[f"{AZURE}/500"]["sourceVersion"] = self.repo.built
        # The second directory is that of a job that runs in a container.
        for workspace in ["/home/vsts/work/1/s/", "/__w/1/s/"]:
            with self.subTest(workspace=workspace):
                s.azure_timeline(500, ("s1", 1, "a", "failed", f"{workspace}{self.ERROR}"))
                output = self.assert_reruns(
                    [], "https://dev.azure.com/org/proj/_build/results?buildId=500"
                )
                self.assertIn(f"  a: {self.expected}", output)

    def test_crash(self) -> None:
        """A job's line names the commit that last changed the line of a crash.

        The commit follows the crash's key lines and precedes the failed Gradle task.
        """
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        run = s.gh["repos/org/repo/actions/runs/100"]
        run["head_sha"] = self.repo.built
        run["event"] = "push"
        url = "https://github.com/org/repo/actions/runs/100"
        crash = (
            "  ; The Checker Framework crashed.  Please report the crash.\n"
            "  Compilation unit: {}/src/A.java\n"
            "  Last visited tree at line 2 column 1:\n"
            "  a2 changed\n"
            "  Exception: java.lang.NullPointerException; java.lang.NullPointerException\n"
            "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
            "Execution failed for task ':test'.\n> There were failing tests.\n\n* Try:\n"
        )
        summary = (
            "  a: not transient; Checker Framework crashed: Compilation unit: {}/src/A.java;"
            " Last visited tree at line 2 column 1: a2 changed; java.lang.NullPointerException"
        )
        gradle = "; Gradle task :test failed: There were failing tests."
        commit = f"; commit {self.repo.change[:10]} (Change a2) last changed line 2 of src/A.java"
        s.gha_job(101, crash.format("/checkout"))
        output = self.assert_reruns([], url)
        self.assertIn(f"{summary.format('/checkout')}{commit}{gradle}", output)
        # If the log also shows a compiler's error, the commit is the one that last changed
        # the error's line.
        s.gha_job(101, f"src/A.java:3: error: x\n{crash.format('/checkout')}")
        output = self.assert_reruns([], url)
        self.assertIn(
            f"error: src/A.java:3: error: x; commit {self.repo.root[:10]} (Add A) added line 3;"
            " Checker Framework crashed: ",
            output,
        )
        self.assertNotIn(commit, output)
        # The job's line truncates the file's name, but the commit is still the right one.
        root = f"/checkout/{'long-directory-name/' * 20}"
        s.gha_job(101, crash.format(root.rstrip("/")))
        output = self.assert_reruns([], url)
        self.assertNotIn(f"{root}src/A.java", output)
        self.assertIn(commit, output)
        # The crash is in a file of a repository that the job cloned.
        for clone, root in [
            ("/tmp/plume-util", "/tmp/plume-util"),
            ("D:/tmp/plume-util", "D:/tmp/plume-util"),
            ("D:\\tmp\\plume-util", "D:/tmp/plume-util"),
            ("D:/tmp/plume-util", "D:\\tmp\\plume-util"),
        ]:
            with self.subTest(clone=clone, root=root):
                s.gh["repos/org/repo/actions/jobs/101/logs"] = "\n".join(CLONE_LINES).replace(
                    "/tmp/plume-util", clone
                )
                s.gha_job(101, crash.format(root))
                output = self.assert_reruns([], url)
                self.assertIn(f"{summary.format(root)}{gradle}", output)
                self.assertIn("    error is in a file of plume-lib/plume-util at 31627429c", output)

    def test_error_in_clone(self) -> None:
        """A job's report names no commit or path of this repository for an error in a clone."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        run = s.gh["repos/org/repo/actions/runs/100"]
        (self.repo.directory / "src" / "A.java").write_text("a1\na2 changed\na3\n")
        run["head_sha"] = self.repo.commit("Revert")
        run["event"] = "push"
        s.pr_checks["6"] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        s.pr_bases["6"] = self.repo.root
        s.gh["repos/org/repo/actions/jobs/101/logs"] = "\n".join(CLONE_LINES)
        # This repository contains src/A.java, and the job did not clone a repository into
        # /checkout.
        s.gha_job(101, "/checkout/src/A.java:2: error: cannot find symbol")
        output = self.assert_reruns([], "6")
        self.assertIn(" line 2 of src/A.java\n", output)
        self.assertIn(" undid the change of commit ", output)
        self.assertNotIn("error is in a file of", output)
        for error in [
            "/tmp/plume-util/src/A.java:2: error: cannot find symbol",
            "e: file:///tmp/plume-util/src/A.java:2:5 Unresolved reference: foo",
        ]:
            with self.subTest(error=error):
                s.gha_job(101, error)
                output = self.assert_reruns([], "6")
                self.assertIn(f"  a: not transient; error: {error}\n", output)
                self.assertNotIn(" undid the change of commit ", output)
                self.assertIn(
                    "    error is in a file of plume-lib/plume-util at 31627429c, which the job"
                    " cloned\n",
                    output,
                )

    def test_error_in_clone_near_workspace(self) -> None:
        """An error in a clone within or beside the workspace names no commit."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        run = s.gh["repos/org/repo/actions/runs/100"]
        run["head_sha"] = self.repo.built
        run["event"] = "push"
        for workspace in [
            "/__w/1/s",
            "/home/vsts/work/1/s",
            "/__w/repo/repo",
            "/home/runner/work/repo/repo",
        ]:
            # The log of the second clone does not show the clone's absolute directory.
            for directory, clone_directory in [
                (f"{workspace}/jdk", f"{workspace}/jdk"),
                (f"{workspace}/../jdk", "../jdk"),
                (f"{workspace}/../jdk", f"{workspace}/../jdk"),
            ]:
                with self.subTest(directory=directory, clone_directory=clone_directory):
                    s.gh["repos/org/repo/actions/jobs/101/logs"] = (
                        f"+ git clone https://github.com/typetools/jdk.git {clone_directory}"
                    )
                    # This repository contains src/A.java.
                    s.gha_job(101, f"{directory}/src/A.java:2: error: cannot find symbol")
                    output = self.assert_reruns([], "https://github.com/org/repo/actions/runs/100")
                    self.assertIn("src/A.java:2: error: cannot find symbol\n", output)
                    self.assertNotIn(" line 2", output)
                    message = "error is in a file of typetools/jdk, which the job cloned"
                    if clone_directory.startswith("/"):
                        self.assertIn(message, output)
                    else:
                        self.assertNotIn(message, output)


###########################################################################
### GitHub Actions
###


class GithubActionsTest(RerunTestCase):
    """Tests for GitHub Actions workflow runs."""

    RUN = "https://github.com/org/repo/actions/runs/100"

    def setUp(self) -> None:
        """Serve run 100, whose failed jobs all failed transiently."""
        super().setUp()
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "success")])
        s.gha_run(
            "completed",
            "failure",
            [(101, "a", "failure"), (102, "b", "success"), (103, "c", "failure")],
        )
        s.gha_job(101, GRADLE_429)
        s.gha_job(103, "Connection reset")

    def test_all_transient(self) -> None:
        """If every failed job failed transiently, the failed jobs are rerun."""
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("Reran the failed jobs.", output)

    def test_outage(self) -> None:
        """No job of a run is rerun if a service outage made some job fail."""
        s = self.server
        # `gh` labels each line with the names of the job and the step.
        s.gh_logs[101] = "".join(f"a\tSet up JDK\t{line}\n" for line in OUTAGE_LOG.splitlines())
        # Even without --verbose, the output gives the line that shows the outage.
        output = self.assert_reruns([], self.RUN, verbose=False)
        self.assertIn(f"  a: transient, service outage: {OUTAGE}\n  c: transient\n", output)
        self.assertIn(
            "  Not rerunning any job:  a service outage made some job fail.  After the outage"
            f" ends, use `{PROGRAM} --after-outage`.\n",
            output,
        )
        self.assert_reruns([], "--exit-7-if-outage", self.RUN, status=7)
        # A URL that names a job that the outage did not affect reruns that job.
        self.assert_reruns(["gh run rerun --repo org/repo --job 103"], f"{self.RUN}/job/103")
        self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"],
            "--after-outage",
            "--exit-7-if-outage",
            self.RUN,
        )

    def test_outage_job_urls(self) -> None:
        """An outage that one job URL shows prevents reruns for a later URL of the same run."""
        self.server.gha_job(101, OUTAGE_LOG)
        output = self.assert_reruns([], f"{self.RUN}/job/101", f"{self.RUN}/job/103")
        self.assertEqual(output.count("  Not rerunning any job:  a service outage"), 2)
        # A job of another build is rerun.
        self.server.azure_build(500, "completed", "failed")
        self.server.azure_timeline(500, ("s1", 1, "a", "failed", "Connection reset"))
        self.assert_reruns([AzureTest.RETRY], f"{self.RUN}/job/101", AzureTest.BUILD)

    def test_outage_after_other_failure(self) -> None:
        """An outage is detected even if the log first shows another transient failure."""
        self.server.gha_job(101, f"Connection reset by peer\n{OUTAGE_LOG}")
        self.assert_reruns([], "--exit-7-if-outage", self.RUN, status=7)

    def test_outage_unreadable_log(self) -> None:
        """An outage that only an annotation shows does not yield status 7."""
        s = self.server
        s.gha_run("completed", "failure", [(104, "d", "failure")])
        s.gha_job(104, None, OUTAGE)
        output = self.assert_reruns([], "--exit-7-if-outage", self.RUN, status=1)
        self.assertIn(f"  d: transient, service outage: {OUTAGE}\n", output)

    def test_outage_cancelled(self) -> None:
        """A job that was cancelled because an outage made another job fail is not rerun."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "cancelled")])
        s.gha_job(101, OUTAGE_LOG)
        s.gha_job(103, None, "The operation was canceled.")
        self.assert_reruns([], self.RUN)

    def test_outage_exit_status(self) -> None:
        """A job that needs a fix, or that cannot be examined, prevents status 7."""
        s = self.server
        s.gha_job(101, OUTAGE_LOG)
        s.gha_job(103, "Test failed")
        self.assert_reruns(
            [], "--exit-4-if-not-transient", "--exit-7-if-outage", self.RUN, status=4
        )
        s.gha_run("completed", "failure", [(101, "a", "failure"), (104, "d", "failure")])
        self.assert_reruns([], "--exit-7-if-outage", self.RUN, status=1)

    def test_some_transient(self) -> None:
        """If only some failed jobs failed transiently, one of them is rerun."""
        s = self.server
        s.gha_run(
            "completed",
            "failure",
            [(101, "a", "failure"), (103, "c", "failure"), (104, "d", "failure")],
        )
        s.gha_job(103, "Test failed")
        s.gha_job(104, "Read timed out")
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("rerun the other", output)
        # A URL that names one job reruns only that job, if it failed transiently.
        self.assert_reruns(["gh run rerun --repo org/repo --job 104"], f"{self.RUN}/job/104")
        self.assert_reruns([], f"{self.RUN}/job/103")
        # A job that the latest attempt does not include has been rerun.
        self.assert_reruns([], f"{self.RUN}/job/999")

    def test_failed_steps_file(self) -> None:
        """--failed-steps-file records the failed steps of the jobs that need a fix."""
        s = self.server
        s.gha_job(103, "")
        # `gh` labels each line with the name of its step.
        s.gh_logs[103] = "".join(
            f"c\tBuild\t2026-10-31T13:39:57.3265176Z {line}\n"
            for line in [
                "##[group]Run ./gradlew build",
                "^[[36;1m./gradlew build^[[0m",
                "shell: /usr/bin/bash -e {0}",
                "##[endgroup]",
                "error: cannot find symbol",
                "##[error]Process completed with exit code 1.",
            ]
        )
        job = {"job": "c", "url": f"{self.RUN}/job/103"}
        self.assertEqual(
            failed_steps(self, [], "--only-if-all-transient", self.RUN),
            [
                {
                    **job,
                    "step": "Build",
                    "shell": "/usr/bin/bash -e {0}",
                    "script": "./gradlew build",
                    "timed_out": False,
                    "last_lines": None,
                }
            ],
        )
        # A job whose log shows no failed step has one whose step and script are unknown.
        s.gh_logs[103] = "c\tUNKNOWN STEP\t2026-10-31T13:39:57.3265176Z Test failed\n"
        unknown = {
            **job,
            "step": None,
            "shell": None,
            "script": None,
            "timed_out": False,
            "last_lines": None,
        }
        self.assertEqual(
            failed_steps(self, ["gh run rerun --repo org/repo --job 101"], self.RUN), [unknown]
        )
        # A run whose failed jobs all failed transiently has no failed step to record.
        s.gha_job(103, "Connection reset")
        self.assertEqual(
            failed_steps(self, ["gh run rerun --repo org/repo --failed 100"], self.RUN), []
        )

    def test_exit_3_if_reran(self) -> None:
        """With --exit-3-if-reran, the exit status is 3 if and only if a job was rerun."""
        self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], "--exit-3-if-reran", self.RUN, status=3
        )
        self.assert_reruns([], "--exit-3-if-reran", "--dry-run", self.RUN)

    def test_lost_runner(self) -> None:
        """A job whose log cannot be read failed transiently if an annotation says so."""
        self.server.gh_logs.pop(103)
        self.server.gha_job(103, None, "The runner has received a shutdown signal.")
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        # Without such an annotation, the log is reported as unreadable, as is an empty log.
        for log in [None, ""]:
            with self.subTest(log=log):
                self.server.gha_job(103, log)
                output = self.assert_reruns(
                    ["gh run rerun --repo org/repo --job 101"], self.RUN, status=1
                )
                self.assertIn(
                    "cannot read the log of the failed steps of GitHub Actions job c (103):"
                    f" gh run view: {'log not found' if log is None else 'no output'};"
                    " GitHub API: ",
                    output,
                )

    def test_cancelled(self) -> None:
        """A cancelled job is rerun, whether or not it failed transiently."""
        s = self.server
        s.gha_run("completed", "cancelled", [(101, "a", "failure"), (103, "c", "cancelled")])
        s.gh_logs.pop(103)
        s.gha_job(103, None, "The runner has received a shutdown signal.")
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assert_reruns(["gh run rerun --repo org/repo --job 103"], f"{self.RUN}/job/103")
        # A job that a user or the failure of another job cancelled.
        s.gha_job(103, None, "The operation was canceled.")
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("c: cancelled", output)
        self.assertIn("Reran the failed or cancelled jobs.", output)
        self.assert_reruns(["gh run rerun --repo org/repo --job 103"], f"{self.RUN}/job/103")
        s.gha_run("completed", "cancelled", [(103, "c", "cancelled")])
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        # A cancelled job is not rerun if another job did not fail transiently, as when
        # the failure of that job cancelled it.
        s.gha_job(101, "Test failed")
        s.gha_job(104, "Read timed out")
        s.gha_run(
            "completed",
            "failure",
            [(101, "a", "failure"), (103, "c", "cancelled"), (104, "d", "failure")],
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 104"], self.RUN)
        self.assertIn("a: not transient", output)
        self.assertIn("Not rerunning the cancelled jobs:  a did not fail transiently.", output)
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "cancelled")])
        self.assert_reruns([], self.RUN)
        # A URL that names the cancelled job examines only that job.
        self.assert_reruns(["gh run rerun --repo org/repo --job 103"], f"{self.RUN}/job/103")

    def test_cancelled_after_failed_step(self) -> None:
        """A step that failed before its job was cancelled does not affect the job."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "cancelled")])
        s.gha_job(101, "Test failed")
        # `gh run view --log-failed` prints nothing for a cancelled job.
        s.gha_job(103, "", "The operation was canceled.")
        for line in ("Connection reset", GHA_TIMEOUT):
            with self.subTest(line=line):
                s.gha_api_log(103, [("Install", "failure", [line])], conclusion="cancelled")
                output = self.assert_reruns([], self.RUN)
                self.assertIn("  c: cancelled", output)
                self.assertIn(
                    "Not rerunning the cancelled jobs:  a did not fail transiently.", output
                )

    def test_cancelled_without_jobs(self) -> None:
        """A cancelled run that has no failed or cancelled job is reported as such."""
        self.server.gha_run("completed", "cancelled", [])
        output = self.assert_reruns([], self.RUN)
        self.assertIn("It has no failed or cancelled job.", output)

    def test_fail_fast(self) -> None:
        """A job that failed because fail-fast cancelled a job that it needs is rerun."""
        s = self.server
        # Job a failed transiently, and fail-fast cancelled job b.  Job all_green, which
        # runs even if the jobs that it needs do not succeed, started after that.
        s.gha_run("completed", "failure", [])
        jobs = [
            {
                "id": 101,
                "name": "a",
                "conclusion": "failure",
                "started_at": "2026-11-26T21:00:00Z",
                "completed_at": "2026-11-26T21:10:00Z",
            },
            {
                "id": 102,
                "name": "b",
                "conclusion": "cancelled",
                "started_at": "2026-11-26T21:00:00Z",
                "completed_at": "2026-11-26T21:10:01Z",
            },
            {
                "id": 103,
                "name": "all_green",
                "conclusion": "failure",
                "started_at": "2026-11-26T21:10:02Z",
                "completed_at": "2026-11-26T21:10:05Z",
            },
        ]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [{"jobs": jobs}]
        s.gha_job(101, "Connection reset")
        s.gha_job(102, None, "The strategy configuration was canceled because a.x failed")
        s.gha_job(
            103,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        for message in [
            "a: transient: Connection reset",
            "b: cancelled",
            "all_green: transient: started after a job was cancelled",
            "Reran the failed or cancelled jobs.",
        ]:
            self.assertIn(message, output)
        # Without --verbose, the line for a job that started after a cancellation says so.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], self.RUN, verbose=False
        )
        for message in [
            "  a: transient\n",
            "  b: cancelled\n",
            "  all_green: transient: started after a job was cancelled\n",
        ]:
            self.assertIn(message, output)
        # A URL that names job all_green reruns every failed job, which it examines.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], f"{self.RUN}/job/103"
        )
        self.assertIn("a: transient: Connection reset", output)
        # If job a did not fail transiently, no job is rerun, even for that URL.
        s.gha_job(101, "Test failed")
        for url in [self.RUN, f"{self.RUN}/job/103"]:
            with self.subTest(url=url):
                output = self.assert_reruns([], url)
                self.assertIn(
                    "Not rerunning the cancelled jobs:  a did not fail transiently.", output
                )
        # A URL that names job all_green does not rerun another job that failed
        # transiently.
        s.gha_job(104, "Read timed out")
        jobs.append({**jobs[0], "id": 104, "name": "d"})
        self.assert_reruns([], f"{self.RUN}/job/103")
        jobs.pop()

        # A job that started after the cancellation but whose log shows its own failure,
        # as for a job that waited for a runner, did not fail because of the
        # cancellation.
        s.gha_job(101, "Connection reset")
        s.gha_job(
            103,
            "src/Main.java:3: error: lint failure\n##[error]Process completed with exit code 1.",
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("all_green: not transient", output)
        self.assertIn(
            "Not rerunning the cancelled jobs:  all_green did not fail transiently.", output
        )

    def test_needs_failed(self) -> None:
        """A job that failed only because the jobs that it needs failed is rerun with them."""
        s = self.server
        # Job a failed transiently.  Job all_green, which runs even if the jobs that it
        # needs do not succeed, started after that and failed because job a failed.
        s.gha_run("completed", "failure", [])
        jobs = [
            {
                "id": 101,
                "name": "a",
                "conclusion": "failure",
                "started_at": "2026-11-26T21:00:00Z",
                "completed_at": "2026-11-26T21:10:00Z",
            },
            {
                "id": 103,
                "name": "all_green",
                "conclusion": "failure",
                "started_at": "2026-11-26T21:10:02Z",
                "completed_at": "2026-11-26T21:10:05Z",
            },
        ]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [{"jobs": jobs}]
        s.gha_job(101, "Connection reset")
        s.gha_job(
            103,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        for args in [[], ["--only-if-all-transient"]]:
            with self.subTest(args=args):
                output = self.assert_reruns(
                    ["gh run rerun --repo org/repo --failed 100"], *args, self.RUN
                )
                for message in [
                    "a: transient: Connection reset",
                    "all_green: failed only because other jobs failed",
                    "Reran the failed jobs.",
                ]:
                    self.assertIn(message, output)
                self.assertNotIn("not transient", output)
        # A URL that names job all_green reruns every failed job, which it examines.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], f"{self.RUN}/job/103"
        )
        self.assertIn("a: transient: Connection reset", output)
        # If job a did not fail transiently, no job is rerun, even for that URL.
        s.gha_job(101, "Test failed")
        for url in [self.RUN, f"{self.RUN}/job/103"]:
            with self.subTest(url=url):
                output = self.assert_reruns([], url)
                self.assertIn("a: not transient", output)
                self.assertNotIn("all_green: not transient", output)
        # Another job that failed transiently is rerun alone, which reruns all_green too.
        s.gha_job(104, "Read timed out")
        jobs.insert(1, {**jobs[0], "id": 104, "name": "d"})
        for url in [self.RUN, f"{self.RUN}/job/103"]:
            with self.subTest(url=url):
                self.assert_reruns(["gh run rerun --repo org/repo --job 104"], url)
        jobs.pop(1)
        s.gha_job(101, "Connection reset")

        # Only the limit on all runs, which is 2 * 2, applies to all_green.  Earlier attempts
        # ran all_green too.
        all_pages = s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"]
        max_2 = ["--max-attempts", "2"]
        for i in (2, 3):
            started = f"2026-11-26T20:00:0{i}Z"
            all_pages.append({"jobs": [{**jobs[1], "id": i, "started_at": started}]})
        for args in [max_2, ["--only-if-all-transient", *max_2]]:
            with self.subTest(args=args):
                self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], *args, self.RUN)
        # Rerunning every failed job would rerun all_green, which has now been run 4 times,
        # so only job a is rerun.
        all_pages.append({"jobs": [{**jobs[1], "id": 4, "started_at": "2026-11-26T20:00:04Z"}]})
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], *max_2, self.RUN)
        self.assertIn("Not rerunning all_green:  it has already been run 4 times.", output)
        self.assert_reruns([], "--only-if-all-transient", *max_2, self.RUN)
        del all_pages[1:]

        # Two such jobs that run at the same time do not prevent each other's recognition.
        s.gha_job(
            104,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        jobs.append(
            {
                **jobs[1],
                "id": 104,
                "name": "all_green_2",
                "started_at": "2026-11-26T21:10:03Z",
                "completed_at": "2026-11-26T21:10:06Z",
            }
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        for name in ["all_green", "all_green_2"]:
            self.assertIn(f"{name}: failed only because other jobs failed", output)
        jobs.pop()

        # A job that started before another job failed did not fail because of it.
        jobs[1]["started_at"] = "2026-11-26T21:09:00Z"
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("all_green: not transient", output)
        jobs[1]["started_at"] = "2026-11-26T21:10:02Z"
        # A job whose log shows its own failure did not fail only because of job a.
        s.gha_job(
            103,
            "src/Main.java:3: error: lint failure\n##[error]Process completed with exit code 1.",
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("all_green: not transient", output)
        # A job that failed when no other job failed is not transient.
        s.gha_job(
            103,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        jobs.pop(0)
        output = self.assert_reruns([], self.RUN)
        self.assertIn("all_green: not transient", output)

    def test_needs_failed_whole_job_log(self) -> None:
        """A job's log can include the lines that the runner writes to set up and complete it.

        `gh run view --log-failed` prints the whole log of a job, labeling each line
        "UNKNOWN STEP", when it cannot find the log of each step.  The lines of the "Set
        up job" and "Complete job" steps do not show a failure.
        """
        s = self.server
        s.gha_run("completed", "failure", [])
        jobs = [
            {
                "id": 101,
                "name": "a",
                "conclusion": "failure",
                "started_at": "2026-12-01T09:22:36Z",
                "completed_at": "2026-12-01T09:29:25Z",
            },
            {
                "id": 103,
                "name": "all_green",
                "conclusion": "failure",
                "started_at": "2026-12-01T11:54:22Z",
                "completed_at": "2026-12-01T11:54:26Z",
            },
        ]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [{"jobs": jobs}]
        s.gha_job(101, "Connection reset")
        log = """\
﻿Current runner version: '2.338.2'
##[group]Runner Image Provisioner
Hosted Compute Agent
Version: 20261111.635
Commit: b8a594ea514ff44cadb5342986c68b1eac6e22ed
Build Date: 2026-11-11T01:49:01Z
Worker ID: {36a3f996-2612-43ed-85a0-f93f46f20f3e}
Region: westus2
Cloud: Azure
##[endgroup]
##[group]Operating System
Ubuntu
26.04.1
LTS
##[endgroup]
##[group]Runner Image
Image: ubuntu-26.04
Version: 20261122.9.1
Included Software: https://github.com/actions/runner-images/blob/ubuntu26/20261122.9/images/ubuntu/Ubuntu2604-Readme.md
Image Release: https://github.com/actions/runner-images/releases/tag/ubuntu26%2F20261122.9
##[endgroup]
##[group]GITHUB_TOKEN Permissions
Contents: read
Metadata: read
##[endgroup]
Secret source: None
Cache mode: write
Prepare workflow directory
Prepare all required actions
Complete job name: all_green
##[group]Run exit 1
\x1b[36;1mexit 1\x1b[0m
shell: /usr/bin/bash -e {0}
env:
  GIT_CONFIG_COUNT: 1
##[endgroup]
##[error]Process completed with exit code 1.
Cleaning up orphan processes
"""
        s.gha_job(103, None, "Process completed with exit code 1.")
        s.gh_logs[103] = "".join(
            f"all_green\tUNKNOWN STEP\t2026-12-01T11:54:23.8693955Z {line}\n"
            for line in log.splitlines()
        )
        whole_job_log = s.gh_logs[103]
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("all_green: failed only because other jobs failed", output)
        self.assertNotIn("not transient", output)
        # The "Complete job" step of a job that declares outputs starts by setting them.
        s.gh_logs[103] = whole_job_log.replace(
            "Cleaning up orphan processes",
            "Evaluate and set job outputs\n"
            "all_green\tUNKNOWN STEP\t2026-12-01T11:54:23.8693955Z Set output 'ok'\n"
            "all_green\tUNKNOWN STEP\t2026-12-01T11:54:23.8693955Z Cleanup job output\n"
            "all_green\tUNKNOWN STEP\t2026-12-01T11:54:23.8693955Z"
            " Cleaning up orphan processes",
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("all_green: failed only because other jobs failed", output)
        self.assertNotIn("not transient", output)
        # rerun-failed-ci reads a log of only the lines of the "Set up job" and "Complete
        # job" steps.
        lines = whole_job_log.splitlines(keepends=True)
        set_up_end = next(i for i, line in enumerate(lines) if "Complete job name:" in line)
        s.gh_logs[103] = "".join(lines[: set_up_end + 1] + lines[-1:])
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("all_green: failed only because other jobs failed", output)
        self.assertNotIn("cannot read the log", output)
        # rerun-failed-ci examines the lines of the "Set up job" step if the runner did not
        # complete setting up the job.
        s.gh_logs[103] = "".join(
            line + "\n"
            for line in whole_job_log.splitlines()
            if not line.endswith("Complete job name: all_green")
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("all_green: not transient", output)

    def test_step_log_like_runner_log(self) -> None:
        """rerun-failed-ci examines every line of a step's log, even lines like the runner's.

        A step can print such lines, as when it prints a downloaded job log.
        """
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(
            101,
            "Connection reset\n"
            "Complete job name: other\n"
            "##[error]Process completed with exit code 1.",
        )
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        s.gha_job(
            101,
            "##[error]Process completed with exit code 1.\n"
            "Cleaning up orphan processes\n"
            "Connection reset",
        )
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)

    def test_replaced_run(self) -> None:
        """No job of a run that a newer run replaces is rerun, even one that failed transiently.

        That is so even if no cancelled job of the run is examined, because their
        annotations cannot be read.
        """
        s = self.server
        s.gha_run("completed", "cancelled", [(101, "a", "cancelled"), (104, "d", "failure")])
        s.gh_logs.pop(101)
        del s.gh["repos/org/repo/check-runs/101/annotations?per_page=100"]
        s.gha_job(104, "Connection reset")
        s.gh[NEWER_RUNS] = [{"workflow_runs": [self.newer_run(100), self.newer_run(103)]}]
        output = self.assert_reruns([], self.RUN, status=1)
        self.assertIn("cannot read the annotations of cancelled GitHub Actions job a", output)
        self.assertIn("d: transient: Connection reset", output)
        self.assertIn("Not rerunning any job:  a newer run replaces the run", output)

    def test_user_cancelled(self) -> None:
        """A run that a user cancelled is rerun, including the jobs that started after it."""
        s = self.server

        def job(
            job_id: int, name: str, conclusion: str, started: str, completed: str = ""
        ) -> dict[str, Any]:
            return {
                "id": job_id,
                "name": name,
                "conclusion": conclusion,
                "started_at": started,
                "completed_at": completed,
            }

        # Job canary never got a runner.  Job all_green started after the cancellation,
        # and failed because the jobs that it needs were cancelled.
        s.gha_run("completed", "cancelled", [])
        jobs = [
            job(101, "canary", "cancelled", "2026-11-26T21:16:24Z", "2026-11-26T22:52:49Z"),
            job(102, "all_green", "failure", "2026-11-26T22:52:50Z", "2026-11-26T22:52:53Z"),
        ]
        page = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = page
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = page
        s.gh_logs.pop(101)
        s.gh["repos/org/repo/check-runs/101/annotations?per_page=100"] = [
            [{"message": "The run was canceled by @someone.", "annotation_level": "failure"}]
        ]
        s.gha_job(
            102,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        s.gh_requests.clear()
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("canary: cancelled", output)
        self.assertIn("all_green: transient: started after the run was cancelled\n", output)
        # A run that its concurrency group did not cancel does not read the newer runs.
        self.assertNotIn(NEWER_RUNS, s.gh_requests)
        # The attempt limit applies to a cancelled job.
        self.assert_reruns([], "--max-attempts", "1", self.RUN)

    def user_cancelled_run(self, *extra_jobs: dict[str, Any]) -> None:
        """Serve run 100, which a user cancelled, as in test_user_cancelled.

        Job canary (101) was cancelled, and job all_green (102) started after the
        cancellation.  The newer runs for the run's branch include only the run itself.

        Args:
            extra_jobs: other jobs of the run, each a dict with keys such as "id" and
                "conclusion".
        """
        s = self.server
        s.gha_run("completed", "cancelled", [])
        jobs = [
            {
                "id": 101,
                "name": "canary",
                "conclusion": "cancelled",
                "started_at": "2026-11-26T21:16:24Z",
                "completed_at": "2026-11-26T22:52:49Z",
            },
            {
                "id": 102,
                "name": "all_green",
                "conclusion": "failure",
                "started_at": "2026-11-26T22:52:50Z",
                "completed_at": "2026-11-26T22:52:53Z",
            },
            *extra_jobs,
        ]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [{"jobs": jobs}]
        s.gh_logs.pop(101, None)
        s.gha_job(101, None, "The run was canceled by @someone.")
        s.gha_job(
            102,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        s.gh[NEWER_RUNS] = [{"workflow_runs": [self.newer_run(100)]}]

    @staticmethod
    def newer_run(run_id: int) -> dict[str, Any]:
        """Return the run, no older than run 100, with the given id of run 100's workflow.

        Args:
            run_id: a run's id.

        Returns:
            The run, as a dict parsed from the GitHub API's JSON, with keys such as "id",
            "workflow_id", and "created_at".
        """
        return {
            "id": run_id,
            "workflow_id": 7,
            "event": "pull_request",
            "head_sha": "abc" if run_id == 100 else "def",
            "created_at": f"2026-11-24T22:40:{run_id - 97:02}Z",
            "head_branch": "feature",
            "head_repository": {"full_name": "me/repo"},
            "html_url": f"https://github.com/org/repo/actions/runs/{run_id}",
        }

    def test_user_cancelled_unreadable_annotations(self) -> None:
        """A cancelled job whose annotations cannot be read is not rerun.

        Its annotations would show whether it ran longer than its time limit, and
        whether its run's concurrency group cancelled the run.
        """
        s = self.server
        self.user_cancelled_run()
        del s.gh["repos/org/repo/check-runs/101/annotations?per_page=100"]
        output = self.assert_reruns([], self.RUN, status=1)
        for message in [
            "cannot read the annotations of cancelled GitHub Actions job canary (101)",
            "all_green: transient: started after the run was cancelled",
            (
                "Not rerunning job all_green:  only rerunning every failed job would rerun the"
                " cancelled jobs that it needs, and the annotations of canary cannot be read."
            ),
        ]:
            self.assertIn(message, output)
        # The concurrency group might have cancelled the run in favor of a newer run.
        s.gh[NEWER_RUNS][0]["workflow_runs"].append(self.newer_run(103))
        output = self.assert_reruns([], self.RUN, status=1)
        self.assertIn(
            "Its concurrency group might have cancelled it in favor of a newer run, because the"
            " annotations of a cancelled job cannot be read:"
            " https://github.com/org/repo/actions/runs/103",
            output,
        )
        self.assertIn("all_green: started after the run was cancelled, not rerun", output)
        del s.gh[NEWER_RUNS]
        output = self.assert_reruns([], self.RUN, status=1)
        self.assertIn("cannot read the newer runs", output)

    def test_user_cancelled_at_limit(self) -> None:
        """A job that started after a cancellation is not rerun if a failed job is at the limit.

        Rerunning such a job reruns every failed job, including the one at the limit.
        """
        s = self.server
        flaky = {
            "id": 104,
            "name": "flaky",
            "conclusion": "failure",
            "started_at": "2026-11-26T21:16:24Z",
            "completed_at": "2026-11-26T21:20:00Z",
        }
        self.user_cancelled_run(flaky)
        s.gha_job(104, "Connection reset")
        # An earlier attempt ran job flaky too.
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"].append(
            {"jobs": [{**flaky, "id": 4, "started_at": "2026-11-26T20:00:00Z"}]}
        )
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --job 101"], "--max-attempts", "2", self.RUN
        )
        for message in [
            "Not rerunning flaky:  it has already been run 2 times.",
            (
                "Not rerunning job all_green:  only rerunning every failed job would rerun the"
                " cancelled jobs that it needs, and flaky has already been run the maximum"
                " number of times."
            ),
        ]:
            self.assertIn(message, output)

    def test_user_cancelled_timed_out(self) -> None:
        """A job that started after the cancellation and then timed out is a failed job."""
        s = self.server
        slow = {
            "id": 104,
            "name": "slow",
            "conclusion": "cancelled",
            "started_at": "2026-11-26T22:52:50Z",
            "completed_at": "2026-11-27T04:52:50Z",
        }
        self.user_cancelled_run(slow)
        s.gha_job(104, None, GHA_TIMEOUT)
        output = self.assert_reruns([], self.RUN)
        self.assertIn("slow: timed out, not transient", output)
        self.assertIn("Not rerunning the cancelled jobs:  slow did not fail transiently.", output)

    def test_user_cancelled_after_timeout(self) -> None:
        """A job that started after a job timed out, but before the cancellation, failed."""
        s = self.server
        slow = {
            "id": 104,
            "name": "slow",
            "conclusion": "cancelled",
            "started_at": "2026-11-26T20:00:00Z",
            "completed_at": "2026-11-26T21:00:00Z",
        }
        late = {
            "id": 105,
            "name": "late",
            "conclusion": "failure",
            "started_at": "2026-11-26T21:05:00Z",
            "completed_at": "2026-11-26T21:15:00Z",
        }
        self.user_cancelled_run(slow, late)
        s.gha_job(104, None, GHA_TIMEOUT)
        s.gha_job(105, "Test failed")
        output = self.assert_reruns([], f"{self.RUN}/job/105")
        self.assertIn("late: not transient", output)

    def test_user_cancelled_unexamined_at_limit(self) -> None:
        """The attempt limit applies to a failed job that is not rerun for another reason.

        Rerunning every failed job would rerun it too.
        """
        s = self.server
        stuck = {
            "id": 104,
            "name": "stuck",
            "conclusion": "failure",
            "started_at": "2026-11-26T21:16:24Z",
            "completed_at": "2026-11-26T21:20:00Z",
        }
        self.user_cancelled_run(stuck)
        # Job stuck's log cannot be read, and an earlier attempt ran it too.
        s.gha_job(104, None)
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"].append(
            {"jobs": [{**stuck, "id": 4, "started_at": "2026-11-26T20:00:00Z"}]}
        )
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --job 101"], "--max-attempts", "2", self.RUN, status=1
        )
        self.assertIn("cannot read the log of the failed steps of GitHub Actions job stuck", output)
        self.assertIn(
            "Not rerunning job all_green:  only rerunning every failed job would rerun the"
            " cancelled jobs that it needs, and stuck has already been run the maximum number"
            " of times.",
            output,
        )

    def test_timed_out(self) -> None:
        """A job that ran longer than its time limit is examined like a failed job."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "cancelled")])
        s.gh_logs.pop(103)
        s.gha_job(103, None, GHA_TIMEOUT)
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("c: timed out, not transient", output)
        # It is not a cancellation, so it keeps another cancelled job from being rerun.
        s.gha_run(
            "completed",
            "failure",
            [(102, "b", "cancelled"), (103, "c", "cancelled")],
        )
        s.gha_job(102, None, "The operation was canceled.")
        output = self.assert_reruns([], self.RUN)
        self.assertIn("Not rerunning the cancelled jobs:  c did not fail transiently.", output)

    def test_timed_out_last_lines(self) -> None:
        """A job that reached its time limit has the last lines of the step that was stopped."""
        s = self.server
        s.gha_run("completed", "cancelled", [(103, "c", "cancelled")])
        # `gh run view --log-failed` prints only the step that failed.
        s.gha_job(103, "Test failed\n##[error]Process completed with exit code 1.", GHA_TIMEOUT)

        def header(script: str) -> list[str]:
            return [f"##[group]Run {script}", script, "shell: /usr/bin/bash -e {0}", "##[endgroup]"]

        def last_lines(output: list[str]) -> Any:
            """Return the "last_lines" of job 103 if its stopped step wrote `output`.

            Args:
                output: the lines that the stopped step wrote.

            Returns:
                The value in the file that --failed-steps-file names.
            """
            rerun_failed_ci.gha_whole_job_log.cache_clear()
            s.gha_api_log(
                103,
                [
                    (
                        "Test",
                        "failure",
                        [
                            *header("make"),
                            "Test failed",
                            "##[error]Process completed with exit code 1.",
                        ],
                    ),
                    (
                        "Clean up",
                        "cancelled",
                        # The preceding step wrote its last line in the same second.
                        [
                            "Last line of Test",
                            *header("./clean"),
                            *output,
                            "##[error]The operation was canceled.",
                        ],
                    ),
                    ("Skipped", "skipped", []),
                    ("Post Checkout", "success", ["Post job cleanup."]),
                ],
            )
            (job,) = next(
                pages[0]["jobs"]
                for path, pages in s.gh.items()
                if path.startswith("repos/org/repo/actions/runs/100/jobs?filter=latest")
            )
            job["steps"] = s.gh["repos/org/repo/actions/jobs/103"]["steps"]
            (step,) = failed_steps(self, [], self.RUN)
            self.assertTrue(step["timed_out"])
            return step["last_lines"]

        self.addCleanup(rerun_failed_ci.gha_whole_job_log.cache_clear)
        self.assertEqual(last_lines(["Cleaning", "", "Waiting"]), ["Cleaning", "Waiting"])
        self.assertIsNone(last_lines([]))

    def test_timed_out_slow_runner(self) -> None:
        """A job that ran longer than its time limit on a slow runner failed transiently."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "cancelled")])
        s.gh_logs.pop(103)
        s.gha_job(103, None, GHA_TIMEOUT)
        runs = "repos/org/repo/actions/workflows/7/runs?branch=main&status=success&per_page=5"
        s.gh[runs] = {"workflow_runs": [{"id": 90}, {"id": 80}]}
        # The latest successful run has no successful job c, so the reference job is the
        # one of the run before it.
        s.gh["repos/org/repo/actions/runs/90/jobs?filter=latest&per_page=100"] = [
            {"jobs": [{"id": 91, "name": "a", "conclusion": "success"}]},
            {"jobs": [{"id": 93, "name": "c", "conclusion": "skipped"}]},
        ]
        s.gh["repos/org/repo/actions/runs/80/jobs?filter=latest&per_page=100"] = [
            {"jobs": [{"id": 83, "name": "c", "conclusion": "success"}]}
        ]
        s.gh["repos/org/repo/actions/jobs/83/logs"] = REFERENCE_LOG
        s.gh["repos/org/repo/actions/jobs/103/logs"] = timed_log(
            "BUILD SUCCESSFUL in 8m 45s", "[INFO] Total time:  9.636 s"
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn(
            "c: transient: slow runner: BUILD SUCCESSFUL in 8m 45s (versus BUILD SUCCESSFUL in"
            " 1m 23s in https://github.com/org/repo/actions/runs/80/job/83); each of 2 builds"
            " took at least 4.4 times as long",
            output,
        )
        # Without --verbose, the line says that the runner was slow, but not why.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], self.RUN, verbose=False
        )
        self.assertIn("  c: transient: slow runner\n", output)
        # A runner that ran the first build about as fast as the reference job's runner
        # was not slow.
        s.gh["repos/org/repo/actions/jobs/103/logs"] = timed_log(
            "BUILD SUCCESSFUL in 1m 30s", "[INFO] Total time:  9.636 s"
        )
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("c: timed out, not transient", output)
        # Without a reference job, the runner is not known to be slow.
        s.gh["repos/org/repo/actions/jobs/103/logs"] = timed_log(
            "BUILD SUCCESSFUL in 8m 45s", "[INFO] Total time:  9.636 s"
        )
        s.gh[runs] = {"workflow_runs": [{"id": 90}]}
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("c: timed out, not transient", output)
        # If a log cannot be read, whether the job failed transiently is unknown.
        s.gh[runs] = {"workflow_runs": [{"id": 80}]}
        del s.gh["repos/org/repo/actions/jobs/103/logs"]
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN, status=1)
        self.assertIn(
            "cannot determine whether the runner of timed-out GitHub Actions job c (103) was"
            " slow: gh: Not Found (HTTP 404)",
            output,
        )
        self.assertNotIn("not transient", output)

    def test_timed_out_slow_runners(self) -> None:
        """The reference jobs of several timed-out jobs are found with one set of requests."""
        s = self.server
        s.gha_run(
            "completed",
            "failure",
            [(101, "a", "failure"), (103, "c", "cancelled"), (104, "d", "cancelled")],
        )
        slow_log = timed_log("BUILD SUCCESSFUL in 8m 45s", "[INFO] Total time:  9.636 s")
        for job in [103, 104]:
            s.gh_logs.pop(job, None)
            s.gha_job(job, None, GHA_TIMEOUT)
            s.gh[f"repos/org/repo/actions/jobs/{job}/logs"] = slow_log
        runs = "repos/org/repo/actions/workflows/7/runs?branch=main&status=success&per_page=5"
        s.gh[runs] = {"workflow_runs": [{"id": 80}]}
        jobs = "repos/org/repo/actions/runs/80/jobs?filter=latest&per_page=100"
        s.gh[jobs] = [
            {
                "jobs": [
                    {"id": 83, "name": "c", "conclusion": "success"},
                    {"id": 84, "name": "d", "conclusion": "success"},
                ]
            }
        ]
        for job in [83, 84]:
            s.gh[f"repos/org/repo/actions/jobs/{job}/logs"] = REFERENCE_LOG
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn("c: transient: slow runner", output)
        self.assertIn("d: transient: slow runner", output)
        for path in ["repos/org/repo", runs, jobs]:
            with self.subTest(path=path):
                self.assertEqual(s.gh_requests.count(path), 1)

    def test_concurrency_cancelled(self) -> None:
        """A run that its concurrency group cancelled is rerun, unless a newer run exists."""
        s = self.server

        def job(
            job_id: int, name: str, conclusion: str, started: str, completed: str = ""
        ) -> dict[str, Any]:
            return {
                "id": job_id,
                "name": name,
                "conclusion": conclusion,
                "started_at": started,
                "completed_at": completed,
            }

        def serve(*jobs: dict[str, Any]) -> None:
            page = [{"jobs": list(jobs)}]
            s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = page
            s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = page

        # Job a was running when the run was cancelled, and took a while to stop.  Job b
        # never started, so it has no annotation.  Job all_green started after the
        # cancellation, and failed because the jobs that it needs were cancelled.
        s.gha_run("completed", "cancelled", [])
        cancelled = [
            job(101, "a", "cancelled", "2026-11-24T22:40:04Z", "2026-11-24T23:38:00Z"),
            job(102, "b", "cancelled", "2026-11-24T23:36:11Z", "2026-11-24T23:36:11Z"),
            job(103, "all_green", "failure", "2026-11-24T23:36:15Z"),
        ]
        serve(*cancelled)
        s.gh_logs.pop(101)
        s.gha_job(101, None, CONCURRENCY_CANCEL)
        s.gh["repos/org/repo/check-runs/102/annotations?per_page=100"] = [[]]
        s.gha_job(
            103,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )

        def run(
            run_id: int,
            head_repo: str = "me/repo",
            workflow: int = 7,
            sha: str = "def",
            event: str = "push",
        ) -> dict[str, Any]:
            return {
                "id": run_id,
                "workflow_id": workflow,
                "event": event,
                "head_sha": sha,
                "created_at": f"2026-11-24T22:40:{run_id - 97:02}Z",
                "head_branch": "feature",
                "head_repository": {"full_name": head_repo},
                "html_url": f"https://github.com/org/repo/actions/runs/{run_id}",
            }

        # The run itself, a newer run for a branch of the same name in another fork, and
        # a run of another workflow that the same event started.
        s.gh[NEWER_RUNS] = [
            {
                "workflow_runs": [
                    run(101, head_repo="other/repo"),
                    run(102, workflow=8, sha="abc", event="pull_request"),
                    run(100, sha="abc", event="pull_request"),
                ]
            }
        ]
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertIn(f"a: cancelled: {CONCURRENCY_CANCEL}", output)
        self.assertIn(
            f"all_green: transient: started after the run was cancelled: {CONCURRENCY_CANCEL}",
            output,
        )
        # Each job's annotations are read once.
        annotation_requests = [r for r in s.gh_requests if "/annotations" in r]
        self.assertEqual(len(annotation_requests), len(set(annotation_requests)))
        # Without --verbose, the lines omit the annotation.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], self.RUN, verbose=False
        )
        self.assertIn("  a: cancelled\n", output)
        self.assertIn("  all_green: transient: started after the run was cancelled\n", output)
        # A URL that names the job that failed because of the cancellation reruns the
        # jobs that it needs too.
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], f"{self.RUN}/job/103"
        )
        self.assertIn("would not rerun the cancelled jobs that it needs", output)
        # A URL that names a cancelled job reads the annotations of no more cancelled
        # jobs than it needs:  only of job a, whose annotation shows why the run was
        # cancelled.
        serve(
            *cancelled, job(104, "e", "cancelled", "2026-11-24T22:40:04Z", "2026-11-24T23:39:00Z")
        )
        s.gha_job(104, None, CONCURRENCY_CANCEL)
        s.gh_requests.clear()
        self.assert_reruns(["gh run rerun --repo org/repo --job 101"], f"{self.RUN}/job/101")
        annotation_requests = [r for r in s.gh_requests if "/annotations" in r]
        self.assertEqual(
            annotation_requests, ["repos/org/repo/check-runs/101/annotations?per_page=100"]
        )
        serve(*cancelled)

        # A job that failed before the cancellation did not fail transiently, so the
        # cancelled jobs are not rerun.
        serve(*cancelled, job(104, "d", "failure", "2026-11-24T22:40:04Z"))
        s.gha_job(104, "Test failed")
        output = self.assert_reruns([], self.RUN)
        self.assertIn("d: not transient", output)
        self.assertIn("Not rerunning the cancelled jobs:  d did not fail transiently.", output)
        # A URL that names it does not read the newer runs.
        s.gh_requests.clear()
        self.assert_reruns([], f"{self.RUN}/job/104")
        self.assertNotIn(NEWER_RUNS, s.gh_requests)

        # Without the completion times of the cancelled jobs, no job is known to have
        # started after the cancellation, so job all_green did not fail transiently, and
        # the cancelled jobs are not rerun.
        serve(*[{**j, "completed_at": None} for j in cancelled])
        output = self.assert_reruns([], self.RUN)
        self.assertIn("all_green: not transient", output)

        # A newer run for the same branch, of another workflow and for another event,
        # superseded the run.
        serve(*cancelled)
        s.gh[NEWER_RUNS][0]["workflow_runs"].append(run(103, workflow=8))
        output = self.assert_reruns([], self.RUN)
        self.assertIn(
            "Its concurrency group cancelled it in favor of a newer run:"
            " https://github.com/org/repo/actions/runs/103",
            output,
        )
        self.assertIn("a: cancelled, not rerun", output)
        self.assertIn("b: cancelled, not rerun", output)
        self.assertIn("all_green: started after the run was cancelled, not rerun", output)
        # No job of a run that a newer run replaces is rerun, even one that failed
        # transiently.
        serve(*cancelled, job(104, "d", "failure", "2026-11-24T22:40:04Z"))
        s.gha_job(104, "Connection reset")
        output = self.assert_reruns([], self.RUN)
        self.assertIn("d: transient: Connection reset", output)
        self.assertIn("Not rerunning any job:  a newer run replaces the run", output)
        serve(*cancelled)

        # The newer runs cannot be read.  Job all_green did not fail because of the code.
        del s.gh[NEWER_RUNS]
        output = self.assert_reruns([], self.RUN, status=1)
        self.assertIn("cannot read the newer runs", output)
        self.assertIn("all_green: started after the run was cancelled, not rerun", output)

        # A run that failed, rather than being cancelled, does not read the newer runs.
        s.gha_run("completed", "failure", [])
        serve(*cancelled)
        s.gh_requests.clear()
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)
        self.assertNotIn(NEWER_RUNS, s.gh_requests)
        self.assertIn("all_green: transient: started after a job was cancelled", output)

    def test_normalize_log_failure(self) -> None:
        """If normalize-log cannot be run, the command reports it and exits."""
        with (
            mock.patch.object(rerun_failed_ci, "NORMALIZE_LOG", TOPLEVEL / "no-such-command"),
            self.assertRaises(SystemExit) as cm,
        ):
            self.rerun(self.RUN)
        self.assertIn("cannot run", str(cm.exception.code))

    def test_warning_annotation(self) -> None:
        """A warning annotation does not make a job transient."""
        self.server.gha_job(
            103, "Test failed", "Failed to save: 503 Service Unavailable", "warning"
        )
        self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)

    def test_unreadable_annotations(self) -> None:
        """A job whose log can be read is classified even if its annotations cannot be read."""
        self.server.gha_job(103, "Test failed")
        del self.server.gh["repos/org/repo/check-runs/103/annotations?per_page=100"]
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)
        self.assertIn("c: not transient", output)

    def test_echoed_script(self) -> None:
        """A message in the script that GitHub Actions echoes does not make a job transient."""
        self.server.gha_job(
            103,
            "##[group]Run ./gradlew build || grep -q 'Connection reset' build.log\n"
            "shell: /usr/bin/bash -e {0}\n##[endgroup]\nerror: cannot find symbol",
        )
        self.assert_reruns(["gh run rerun --repo org/repo --job 101"], self.RUN)

    def test_not_rerun(self) -> None:
        """A run that is in progress is not rerun."""
        self.server.gha_run("in_progress", None, [(101, "a", "")])
        self.assert_reruns([], self.RUN)
        output = self.assert_reruns([], f"{self.RUN}/job/101")
        # Every job has finished, so the line gives the run's status.
        self.assertIn("It has not finished (its status is in_progress)", output)

    def test_in_progress_not_transient(self) -> None:
        """The completed jobs of a run that is in progress are examined, but not rerun."""
        s = self.server
        s.gha_run(
            "in_progress",
            None,
            [(101, "a", "failure"), (102, "b", None), (103, "c", "timed_out")],
        )
        s.gha_job(103, "Tests hung", "The job has exceeded the maximum execution time of 1m0s")
        s.gha_api_log(101, [("Run ./gradlew build", "failure", [GRADLE_429])])
        # A run that is in progress has a job that failed transiently.
        output = self.assert_reruns(
            [], "--exit-4-if-not-transient", "--exit-3-if-reran", f"{self.RUN}/job/101"
        )
        self.assertIn("It has not finished (job b is queued)", output)
        self.assertIn("a: transient", output)
        # A job of it did not fail transiently.
        output = self.assert_reruns([], "--exit-4-if-not-transient", self.RUN, status=4)
        self.assertIn("a: transient", output)
        self.assertIn("c: timed out, not transient", output)
        self.assertNotIn("b:", output)
        # Without the option, the exit status does not show it.
        self.assert_reruns([], self.RUN)
        # The failed steps that the job ran too long in are not recorded, but the timeout is.
        self.assertEqual(
            failed_steps(self, [], self.RUN),
            [
                {
                    "job": "c",
                    "url": f"{self.RUN}/job/103",
                    "step": None,
                    "shell": None,
                    "script": None,
                    "timed_out": True,
                    # GitHub does not say which step it stopped.
                    "last_lines": None,
                }
            ],
        )

    def test_in_progress_transient(self) -> None:
        """A run that is in progress names its unfinished jobs, and no reason without -v."""
        s = self.server
        s.gha_run("queued", None, [(101, "a", "failure"), (102, "all_green", None)])
        s.gha_api_log(101, [("Run ./gradlew build", "failure", [GRADLE_429])])
        output = self.assert_reruns([], self.RUN, verbose=False)
        self.assertEqual(
            output,
            "GitHub Actions workflow run CI: https://github.com/org/repo/actions/runs/100"
            " (commit abc)\n"
            f"  It has not finished (job all_green is queued), so {PROGRAM} reruns none of"
            f" its jobs now.  Run {PROGRAM} again after it finishes, to rerun its jobs"
            " that fail transiently.\n"
            "  a: transient\n",
        )
        output = self.assert_reruns([], self.RUN)
        self.assertIn("  a: transient: ", output)

    def test_in_progress_failed_steps_log(self) -> None:
        """A finished job of a run that is in progress is examined by its failed steps.

        `gh run view` prints no log of a run that is in progress, but the GitHub API serves
        the whole log of each job that has finished, and the times of its steps.
        """
        s = self.server
        s.gha_run("in_progress", None, [(104, "d", "failure"), (102, "b", None)])
        s.gha_job(104, None)
        for lines, status, classification in [
            (("Test failed",), 4, "d: not transient"),
            (("Connection reset",), 0, "d: transient: Connection reset"),
            # The text after a carriage return belongs to the line that holds it.
            (("\x1b[31mDownloading\rConnection reset\x1b[0m",), 0, "d: transient: "),
        ]:
            with self.subTest(lines=lines):
                s.gha_api_log(
                    104,
                    [
                        ("Set up job", "success", ["Current runner version: '2.330.0'"]),
                        # A step that succeeded after a transient failure.
                        ("Install", "success", ["Connection reset", "Retrying", "Installed"]),
                        (
                            "Build",
                            "failure",
                            [
                                "##[group]Run ./gradlew build",
                                "shell: /usr/bin/bash -e {0}",
                                "##[endgroup]",
                                *lines,
                                "##[error]Process completed with exit code 1.",
                            ],
                        ),
                        ("Complete job", "success", ["Cleaning up orphan processes"]),
                    ],
                )
                output = self.assert_reruns(
                    [], "--exit-4-if-not-transient", self.RUN, status=status
                )
                self.assertIn("It has not finished (", output)
                self.assertIn(classification, output)
                self.assertNotIn("cannot read the log", output)
        # No `gh run view` command ran, because `gh` prints no log of a run that is in
        # progress.
        self.assertEqual(s.gh_log_requests, [])

    def test_in_progress_unreadable_log(self) -> None:
        """An unreadable log of a run that is in progress does not make the status 1."""
        self.server.gha_run("in_progress", None, [(104, "d", "failure"), (102, "b", None)])
        output = self.assert_reruns([], self.RUN)
        self.assertIn("cannot read the log of the failed steps of GitHub Actions job d", output)

    def test_attempts_of_each_job(self) -> None:
        """The attempt limit counts each job's runs, not the run's attempts or job ids."""

        def job(job_id: int, name: str, started: str) -> dict[str, Any]:
            return {"id": job_id, "name": name, "conclusion": "failure", "started_at": started}

        # Each of three attempts reran only job a.  Each attempt lists job c too, with a
        # new id but with the start time of its only run.
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": [job(1, "a", "T1"), job(3, "c", "T1")]},
            {"jobs": [job(2, "a", "T2"), job(4, "c", "T1")]},
            {"jobs": [job(101, "a", "T3"), job(103, "c", "T1")]},
        ]
        output = self.assert_reruns(["gh run rerun --repo org/repo --job 103"], self.RUN)
        self.assertIn("Not rerunning a:  it has already been run 3 times.", output)

    def test_runner_failures_at_limit(self) -> None:
        """A run whose runner failed counts only toward the limit on all runs."""
        not_acquired = (
            "The job was not acquired by Runner of type hosted even after multiple attempts"
        )
        failed = "gh run rerun --repo org/repo --failed 100"
        # Each element of `failures` is the failure annotation of one run of job a.
        for failures, args, expected in [
            ([not_acquired] * 3, [], [failed]),
            ([not_acquired] * 3, ["--only-if-all-transient"], [failed]),
            ([not_acquired] * 5, [], [failed]),
            ([not_acquired] * 6, [], []),
            ([not_acquired] * 2, ["--max-attempts", "1"], []),
            (["Connection reset", not_acquired, "Read timed out"], [], [failed]),
            (["Connection reset", "Read timed out", not_acquired, "Connection reset"], [], []),
            (["Test failed", not_acquired, not_acquired, "Read timed out"], [], [failed]),
            # The last two runs failed in the same way, though the limit is not reached.
            ([not_acquired, not_acquired, "Read timed out", "Read timed out"], [], []),
        ]:
            with self.subTest(failures=failures, args=args):
                n = len(failures)
                jobs = [
                    {
                        "id": 100 + i,
                        "name": "a",
                        "conclusion": "cancelled" if a == not_acquired else "failure",
                        "started_at": f"T{i}",
                        "run_attempt": i,
                    }
                    for i, a in enumerate(failures, start=1)
                ]
                conclusion = jobs[-1]["conclusion"]
                self.server.gha_run("completed", conclusion, [(100 + n, "a", conclusion)])
                self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
                    {"jobs": jobs}
                ]
                for i, annotation in enumerate(failures, start=1):
                    log = "" if annotation == not_acquired else annotation
                    self.server.gha_job(100 + i, log, annotation)
                output = self.assert_reruns(expected, *args, self.RUN)
                if failures[-2:] != ["Read timed out"] * 2:
                    self.assertEqual(
                        f"it has already been run {n} times" in output, not expected, output
                    )

    def test_runner_failures_at_limit_summary_job(self) -> None:
        """A job that failed because another job's runner failed does not prevent a rerun."""
        lost = "The job was not acquired by Runner of type hosted even after multiple attempts"
        exit_1 = "Process completed with exit code 1."
        # Job build failed in each attempt.  Then job all_green, which needs job build,
        # failed.
        for conclusion, n, reruns in [
            ("failure", 3, True),
            ("cancelled", 3, True),
            ("failure", 6, False),
            ("cancelled", 6, False),
        ]:
            jobs = []
            for i in range(1, n + 1):
                build = {
                    "id": 100 + i,
                    "name": "build",
                    "conclusion": conclusion,
                    "started_at": f"2026-11-2{i}T21:00:00Z",
                    "completed_at": f"2026-11-2{i}T21:10:00Z",
                    "run_attempt": i,
                }
                all_green = {
                    "id": 200 + i,
                    "name": "all_green",
                    "conclusion": "failure",
                    "started_at": f"2026-11-2{i}T21:10:02Z",
                    "completed_at": f"2026-11-2{i}T21:10:05Z",
                    "run_attempt": i,
                }
                jobs += [build, all_green]
                self.server.gha_job(100 + i, "", lost)
                self.server.gha_job(200 + i, exit_1, exit_1)
            self.server.gha_run("completed", "failure", [])
            for which, served in [("latest", jobs[-2:]), ("all", jobs)]:
                self.server.gh[
                    f"repos/org/repo/actions/runs/100/jobs?filter={which}&per_page=100"
                ] = [{"jobs": served}]
            expected = ["gh run rerun --repo org/repo --failed 100"] if reruns else []
            for args in [
                [self.RUN],
                ["--only-if-all-transient", self.RUN],
                [f"{self.RUN}/job/{200 + n}"],
            ]:
                with self.subTest(conclusion=conclusion, n=n, args=args):
                    output = self.assert_reruns(expected, *args)
                    self.assertEqual("has already been run" in output, not reruns, output)

    def test_earlier_logs_read_once(self) -> None:
        """The log of each earlier run is read only once, even at the attempt limit."""
        for logs in [
            ["Connection reset", "Read timed out", "Connection reset"],
            ["Connection reset", "The runner has received a shutdown signal", "Read timed out"],
        ]:
            with self.subTest(logs=logs):
                jobs = [
                    {
                        "id": 100 + i,
                        "name": "a",
                        "conclusion": "failure",
                        "started_at": f"T{i}",
                        "run_attempt": i,
                    }
                    for i in (1, 2, 3)
                ]
                self.server.gha_run("completed", "failure", [])
                for which, served in [("latest", jobs[-1:]), ("all", jobs)]:
                    self.server.gh[
                        f"repos/org/repo/actions/runs/100/jobs?filter={which}&per_page=100"
                    ] = [{"jobs": served}]
                for i, log in enumerate(logs, start=1):
                    self.server.gha_job(100 + i, log, log)
                with mock.patch.object(
                    rerun_failed_ci, "gha_log_failed", wraps=rerun_failed_ci.gha_log_failed
                ) as read:
                    self.rerun(self.RUN)
                self.assertEqual(sorted(c.args[2] for c in read.call_args_list), [101, 102, 103])

    def test_runner_failure_evidence_at_limit(self) -> None:
        """A run is not counted if an annotation, not just its log, shows that its runner failed."""
        jobs = [
            {
                "id": 100 + i,
                "name": "a",
                "conclusion": "failure",
                "started_at": f"T{i}",
                "run_attempt": i,
            }
            for i in (1, 2, 3)
        ]
        self.server.gha_run("completed", "failure", [(103, "a", "failure")])
        # The start time distinguishes the latest run from the earlier ones.
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [
            {"jobs": jobs[-1:]}
        ]
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": jobs}
        ]
        shutdown = "The runner has received a shutdown signal."
        exit_1 = "Process completed with exit code 1."
        reset = ("Connection reset", exit_1)
        timed_out = ("Read timed out", exit_1)
        # The log shows another transient failure before the runner failed.
        lost_later = ("Connection reset, but a retry succeeded", shutdown)
        # The job's own output contains the message of a runner failure.
        quoted = (f"AssertionError: '{shutdown}' != ''", exit_1)
        # Each element of `runs` is the log and the failure annotation of one run of job a.
        for runs, reruns in [
            ([reset, timed_out, lost_later], True),
            ([lost_later, reset, timed_out], True),
            ([reset, timed_out, quoted], False),
            ([quoted, reset, timed_out], False),
        ]:
            with self.subTest(runs=runs):
                for i, (log, annotation) in enumerate(runs, start=1):
                    self.server.gha_job(100 + i, log, annotation)
                self.assert_reruns(
                    ["gh run rerun --repo org/repo --failed 100"] if reruns else [], self.RUN
                )

    def gha_two_runs(self, earlier_log: str) -> None:
        """Serve run 100, whose job a failed in its second attempt and in its first.

        Args:
            earlier_log: the log of job a in the first attempt.
        """

        def job(job_id: int, started: str, attempt: int) -> dict[str, Any]:
            return {
                "id": job_id,
                "name": "a",
                "conclusion": "failure",
                "started_at": started,
                "run_attempt": attempt,
            }

        self.server.gha_run("completed", "failure", [(101, "a", "failure")])
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": [job(1, "T1", 1), job(101, "T2", 2)]},
        ]
        self.server.gha_job(1, earlier_log)
        self.server.gha_job(101, "Connection reset by peer")

    def test_recurring(self) -> None:
        """A job whose last two runs failed in the same way did not fail transiently."""
        self.gha_two_runs("Connection reset by peer")
        output = self.assert_reruns([], "--exit-4-if-not-transient", self.RUN, status=4)
        self.assertIn(
            "  a: not transient; its last two runs failed in the same way\n"
            "  Runs of a:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: transient: Connection reset by peer\n",
            output,
        )

    def test_recurring_unreadable_annotations(self) -> None:
        """A job is rerun if the runner of one of its last two runs might have failed."""
        for job in (1, 101):
            with self.subTest(job=job):
                self.gha_two_runs("Connection reset by peer")
                del self.server.gh[f"repos/org/repo/check-runs/{job}/annotations?per_page=100"]
                self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)

    def test_unreadable_annotations_at_limit(self) -> None:
        """A run whose runner might have failed is not counted when diagnosing a failure."""
        unknown = "; its annotations, which would show whether its runner failed, cannot be read"
        for job, suffix1, suffix2 in [(1, unknown, ""), (101, "", unknown)]:
            with self.subTest(job=job):
                self.gha_two_runs("Connection reset by peer")
                del self.server.gh[f"repos/org/repo/check-runs/{job}/annotations?per_page=100"]
                output = self.assert_reruns([], "--max-attempts", "2", self.RUN, status=1)
                self.assertIn(
                    "  Not rerunning a:  it has already been run 2 times.\n"
                    "  Runs of a:\n"
                    f"    run 1: transient: Connection reset by peer{suffix1}\n"
                    f"    run 2: transient: Connection reset by peer{suffix2}\n"
                    "  This command counted too few runs of a to tell whether its failure recurs.",
                    output,
                )
                self.assertIn(
                    "cannot read the annotations of some run of GitHub Actions job a (101)", output
                )

    def test_not_recurring(self) -> None:
        """A job whose last two runs failed in different ways is rerun."""
        self.gha_two_runs("Test failed")
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.RUN)

    def test_recurring_at_limit(self) -> None:
        """A job at the limit is reported with its earlier runs, if they failed the same way."""

        def job(job_id: int, name: str, started: str, attempt: int) -> dict[str, Any]:
            return {
                "id": job_id,
                "name": name,
                "conclusion": "failure",
                "started_at": started,
                "run_attempt": attempt,
            }

        # Each of three attempts reran job a, and the third attempt lists job a of the
        # second attempt again, with a new id but with the same start time.
        self.server.gha_run("completed", "failure", [(101, "a", "failure")])
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": [job(1, "a", "T1", 1)]},
            {"jobs": [job(2, "a", "T2", 2), job(3, "a", "T2", 3)]},
            {"jobs": [job(101, "a", "T3", 3)]},
        ]
        self.server.gha_job(1, "Connection reset by peer")
        self.server.gha_job(2, "Connection reset by peer")
        self.server.gha_job(101, "Connection reset by peer")
        output = self.assert_reruns([], self.RUN)
        self.assertIn(
            "  Not rerunning a:  it has already been run 3 times.\n"
            "  Runs of a:\n"
            "    run 1: transient: Connection reset by peer\n"
            "    run 2: transient: Connection reset by peer\n"
            "    run 3: transient: Connection reset by peer\n"
            "  Each of the 3 counted runs of a failed in the same way, which the pattern"
            ' "Connection (reset|refused)" matches,',
            output,
        )
        self.assertIn("An AI agent that reads this should suggest", output)
        # `gh run view` is told the attempt of an earlier run's job.
        self.assertIn(
            "gh run view --repo org/repo --job 1 --attempt 1 --log-failed",
            self.server.gh_log_requests,
        )

    def test_recurring_at_limit_cancelled(self) -> None:
        """An earlier run that was cancelled does not make a recurring failure look flaky."""
        self.server.gha_run("completed", "failure", [(101, "a", "failure")])
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": [{"id": i, "name": "a", "started_at": f"T{n}", "run_attempt": n} | c]}
            for n, i, c in [
                (1, 1, {"conclusion": "cancelled"}),
                (2, 2, {"conclusion": "failure"}),
                (3, 101, {"conclusion": "failure"}),
            ]
        ]
        self.server.gha_job(1, "Terminate orphan process", "The operation was canceled.")
        self.server.gha_job(2, "Connection reset")
        self.server.gha_job(101, "Connection reset")
        output = self.assert_reruns([], self.RUN)
        self.assertIn(
            "  Runs of a:\n"
            "    run 1: cancelled\n"
            "    run 2: transient: Connection reset\n"
            "    run 3: transient: Connection reset\n"
            "  Each of the 2 counted runs of a failed in the same way,",
            output,
        )

    def test_recurring_at_limit_timed_out(self) -> None:
        """A run that ran longer than its time limit is not counted; the other runs are."""
        self.server.gha_run("completed", "failure", [(101, "a", "failure")])
        self.server.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [
            {"jobs": [{"id": i, "name": "a", "started_at": f"T{n}", "run_attempt": n} | c]}
            for n, i, c in [
                (1, 1, {"conclusion": "cancelled"}),
                (2, 2, {"conclusion": "failure"}),
                (3, 101, {"conclusion": "failure"}),
            ]
        ]
        self.server.gha_job(
            1,
            "Running tests",
            "The job running on runner GitHub Actions 2 has exceeded the maximum execution"
            " time of 360 minutes.",
        )
        self.server.gha_job(2, "connect: Connection refused")
        self.server.gha_job(101, "Connection reset")
        output = self.assert_reruns([], self.RUN)
        self.assertIn(
            "  Runs of a:\n"
            "    run 1: ran longer than its time limit\n"
            "    run 2: transient: connect: Connection refused\n"
            "    run 3: transient: Connection reset\n"
            "  The runs of a did not all fail in the same way, so a is probably flaky.",
            output,
        )

    def serve_lost_runner_at_limit(self, attempts: list[list[dict[str, Any]]]) -> None:
        """Serve run 100, whose job a failed in 3 attempts and then lost its runner in a fourth.

        Job a is job 200+N of attempt N.  It starts at 21:10:02.

        Args:
            attempts: for each of the first 3 attempts, the jobs of the attempt.  Each job
                is a dict with the keys that the GitHub API provides, except for
                "run_attempt".
        """
        lost = "The job was not acquired by Runner of type hosted even after multiple attempts"
        self.server.gha_run("completed", "failure", [])
        latest = [self.summary_job(4, "cancelled")]
        self.server.gha_job(204, "", lost)
        jobs = [
            job | {"run_attempt": i}
            for i, attempt in enumerate([*attempts, latest], start=1)
            for job in attempt
        ]
        for which, served in [("latest", latest), ("all", jobs)]:
            self.server.gh[f"repos/org/repo/actions/runs/100/jobs?filter={which}&per_page=100"] = [
                {"jobs": served}
            ]

    @staticmethod
    def summary_job(attempt: int, conclusion: str) -> dict[str, Any]:
        """Return job a of the given attempt of the run that serve_lost_runner_at_limit serves.

        Args:
            attempt: the number of an attempt, starting from 1.
            conclusion: the conclusion of the job, such as "failure".

        Returns:
            The job, as a dict with keys such as "id" and "name".
        """
        return {
            "id": 200 + attempt,
            "name": "a",
            "conclusion": conclusion,
            "started_at": f"2026-11-2{attempt}T21:10:02Z",
            "completed_at": f"2026-11-2{attempt}T21:10:05Z",
        }

    def test_needs_failed_at_limit(self) -> None:
        """A run that failed only because the jobs that it needs did not succeed is not counted."""
        exit_1 = "##[error]Process completed with exit code 1."
        error = "src/B.java:7: error: ';' expected"
        too_few = "This command counted too few runs of a to tell whether its failure recurs."
        # Job a needs job build.
        for build_conclusion, build_completed, log, outcome, conclusion in [
            ("failure", "21:10:00", exit_1, "failed only because", too_few),
            ("timed_out", "21:10:00", exit_1, "failed only because", too_few),
            ("cancelled", "21:10:00", exit_1, "failed only because", too_few),
            # Job build did not make job a fail.
            ("success", "21:10:00", exit_1, "not transient", "a might be flaky or might need"),
            ("failure", "21:10:04", exit_1, "not transient", "a might be flaky or might need"),
            # The log of job a shows a failure of its own.
            ("failure", "21:10:00", error, "not transient; error", "a probably needs"),
        ]:
            with self.subTest(build=build_conclusion, completed=build_completed, log=log):
                attempts = []
                for i in (1, 2, 3):
                    build = {
                        "id": 100 + i,
                        "name": "build",
                        "conclusion": build_conclusion,
                        "started_at": f"2026-11-2{i}T21:00:00Z",
                        "completed_at": f"2026-11-2{i}T{build_completed}Z",
                    }
                    attempts.append([build, self.summary_job(i, "failure")])
                    self.server.gha_job(200 + i, log, "Process completed with exit code 1.")
                self.serve_lost_runner_at_limit(attempts)
                output = self.assert_reruns([], self.RUN)
                for i in (1, 2, 3):
                    self.assertIn(f"    run {i}: {outcome}", output)
                self.assertIn(conclusion, output)

    def test_timed_out_at_limit(self) -> None:
        """Runs that ran longer than their time limit do not show that a job needs a fix."""
        for conclusion in ["timed_out", "cancelled"]:
            with self.subTest(conclusion=conclusion):
                for i in (1, 2, 3):
                    self.server.gha_job(200 + i, "Running tests", GHA_TIMEOUT)
                self.serve_lost_runner_at_limit(
                    [[self.summary_job(i, conclusion)] for i in (1, 2, 3)]
                )
                output = self.assert_reruns([], self.RUN)
                self.assertIn("    run 3: ran longer than its time limit\n", output)
                self.assertIn("This command counted too few runs of a to tell", output)


###########################################################################
### Pull requests
###


class PullRequestTest(RerunTestCase):
    """Tests for the failed checks of a pull request."""

    def test_checks(self) -> None:
        """Each build, workflow, or run is examined once, and its failed jobs rerun together."""
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.azure_timeline(500, ("s1", 1, "p", "failed", "Connection reset"))
        azure = "https://dev.azure.com/org/proj/_build/results?buildId=500&view=logs&jobId="
        s.circleci_workflow(2, "failed")
        s.circleci_jobs(2, [(21, "failed"), (22, "failed"), (23, "failed")])
        s.circleci_job(21, "Connection reset")
        s.circleci_job(22, "Test failed")
        s.circleci_job(23, "Could not resolve host: github.com")
        for job in (21, 22, 23):
            s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/job/{job}"] = {
                "latest_workflow": {"id": uuid(2)}
            }
        s.gha_run("completed", "failure", [(101, "a", "failure"), (104, "d", "failure")])
        s.gha_job(101, GRADLE_429)
        s.gha_job(104, "Read timed out")
        s.pr_checks["5"] = [
            {"name": "p1", "bucket": "fail", "link": f"{azure}p"},
            {"name": "p2", "bucket": "fail", "link": f"{azure}q"},
            # CircleCI commit statuses, which name jobs of one workflow.
            {"name": "c21", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/21"},
            {"name": "c22", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/22"},
            {"name": "c23", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/23"},
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
            {"name": "d", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/104"},
            {"name": "e", "bucket": "pass", "link": "https://github.com/org/repo/actions/runs/200/job/201"},
            {"name": "other", "bucket": "fail", "link": "https://example.com/build/1"},
            {"name": "approve", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://github.com/org/repo/pull/5"},
        ]  # fmt: skip
        output = self.assert_reruns(
            [
                f"PATCH {AZURE}/500?retry=true&api-version=7.1 {{}}",
                f'POST {CIRCLECI}/v2/workflow/{uuid(2)}/rerun {{"jobs": ["id21", "id23"]}}',
                "gh run rerun --repo org/repo --failed 100",
            ],
            "5",
        )
        self.assertIn("other: skipping a check from an unsupported CI service", output)
        self.assertIn("approve: skipping a check that requires action, such as approval", output)

    def test_pending_circleci_check(self) -> None:
        """A pending check of a CircleCI workflow is examined if the workflow has a failed job."""
        s = self.server
        s.circleci_workflow(3, "failing")
        s.circleci_jobs(3, [(31, "failed"), (32, "running")])
        s.circleci_job(31, "Test failed")
        s.pr_checks["6"] = [
            {"name": "build", "bucket": "pending", "link": f"https://app.circleci.com/workflow/{uuid(3)}"},
            {"name": "other", "bucket": "pending", "link": "https://example.com/build/1"},
        ]  # fmt: skip
        output = self.assert_reruns([], "--exit-4-if-not-transient", "6", status=4)
        self.assertIn("It has not finished (its status is failing)", output)
        self.assertIn("job31: not transient", output)
        self.assertNotIn("other", output)
        # A job that failed transiently is not rerun while the workflow is in progress.
        s.circleci_job(31, "Connection reset")
        output = self.assert_reruns([], "--exit-4-if-not-transient", "6")
        self.assertIn("job31: transient", output)
        # A workflow that has no failed job is not examined, nor is one whose jobs cannot be read.
        s.circleci_workflow(3, "running")
        s.circleci_jobs(3, [(31, "success"), (32, "running")])
        output = self.assert_reruns([], "6")
        self.assertIn("No failed checks for pull request 6.", output)
        del s.urls[f"{CIRCLECI}/v2/workflow/{uuid(3)}/job"]
        output = self.assert_reruns([], "6")
        self.assertIn("No failed checks for pull request 6.", output)

    def test_cancelled_check(self) -> None:
        """A cancelled check is examined, because its runner might have shut down."""
        s = self.server
        s.gha_run("completed", "cancelled", [(101, "a", "cancelled")])
        s.gha_job(101, None, "The runner has received a shutdown signal.")
        s.pr_checks["6"] = [
            {"name": "a", "bucket": "cancel", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], "6")

    def test_fork_parent_pr(self) -> None:
        """In a clone of a fork, the pull request for the current branch is in the parent."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Read timed out")
        s.repo = {"owner": {"login": "me"}, "parent": {"owner": {"login": "org"}, "name": "repo"}}
        url = "https://github.com/org/repo/pull/7"
        s.gh["repos/org/repo/pulls?head=me%3Afeature&state=open"] = [{"html_url": url}]
        s.pr_checks[url] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"])
        self.assertIn(f"Pull request for the current branch: {url}", output)

    def test_fork_parent_pr_pushed_branch(self) -> None:
        """In a clone of a fork, the head of the pull request is the branch pushed to."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Read timed out")
        s.repo = {"owner": {"login": "me"}, "parent": {"owner": {"login": "org"}, "name": "repo"}}
        s.push_remote = "origin"
        s.push = "refs/remotes/origin/fix-timeout"
        url = "https://github.com/org/repo/pull/7"
        s.gh["repos/org/repo/pulls?head=me%3Afix-timeout&state=open"] = [{"html_url": url}]
        s.pr_checks[url] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"])
        self.assertIn(f"Pull request for the current branch: {url}", output)

    def test_fork_parent_pr_branch_argument(self) -> None:
        """In a clone of a fork, the pull request for a given branch is in the parent."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Read timed out")
        s.repo = {"owner": {"login": "me"}, "parent": {"owner": {"login": "org"}, "name": "repo"}}
        url = "https://github.com/org/repo/pull/7"
        s.gh["repos/org/repo/pulls?head=me%3Aother&state=open"] = [{"html_url": url}]
        s.pr_checks[url] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], "other")
        self.assertIn(f"Pull request for branch other: {url}", output)

    def test_no_checks(self) -> None:
        """A pull request that has no checks, such as one whose CI has not started."""
        self.server.pr_checks[""] = None
        output = self.assert_reruns([])
        self.assertIn("No checks for pull request for the current branch.", output)

    def test_no_checks_named_pr(self) -> None:
        """A pull request, named on the command line, that has no checks."""
        self.server.pr_checks["123"] = None
        output = self.assert_reruns([], "123")
        self.assertIn("No checks for pull request 123.", output)

    def test_no_pr(self) -> None:
        """A clone that is not of a fork, and whose current branch has no pull request."""
        output = self.assert_reruns([], status=1)
        self.assertIn(
            'no pull requests found for branch "feature"; branch feature is not on remote origin',
            output,
        )

    def test_no_pr_pushed_branch(self) -> None:
        """The current branch is on the remote it is pushed to, but has no pull request."""
        s = self.server
        s.push_remote = "origin"
        s.push = "refs/remotes/origin/fix-timeout"
        s.remote_heads.add("refs/heads/fix-timeout")
        output = self.assert_reruns([], status=1)
        self.assertIn(
            'no pull requests found for branch "feature"; branch fix-timeout is on remote origin',
            output,
        )

    def test_no_pr_push_remote_without_tracking_branch(self) -> None:
        """The current branch has a push remote but no remote-tracking branch.

        That happens when the fetch refspec of the remote does not map the branch.
        """
        s = self.server
        s.push_remote = "fork"
        output = self.assert_reruns([], status=1)
        self.assertIn(
            'no pull requests found for branch "feature"; branch feature is not on remote fork',
            output,
        )

    def test_no_pr_exit_6(self) -> None:
        """With --exit-6-if-no-pr, a branch that has no pull request makes the status 6."""
        self.assert_reruns([], "--exit-6-if-no-pr", status=6)
        output = self.assert_reruns([], "--exit-6-if-no-pr", "other", status=6)
        self.assertIn('no pull requests found for branch "other"', output)
        self.assertNotIn("on remote", output)

    def test_no_checks_exit_6(self) -> None:
        """With --exit-6-if-no-pr, a pull request that has no checks does not make status 6."""
        self.server.pr_checks[""] = None
        self.assert_reruns([], "--exit-6-if-no-pr")


class TruncateTest(unittest.TestCase):
    """Tests for truncate."""

    def test_truncate(self) -> None:
        """Truncate counts each identity hash code at its greatest length."""
        truncate = rerun_failed_ci.truncate
        self.assertEqual(truncate("abcdef", 4), "abcd")
        self.assertEqual(truncate("abc", 4), "abc")
        self.assertEqual(truncate("a@5e9199f bcd", 12), "a@5e9199f b")
        self.assertEqual(truncate("a@3c918156 bcd", 12), "a@3c918156 b")
        # The prefix omits a hash code that it cannot hold whole.
        self.assertEqual(truncate("ab@5e9199f", 9), "ab")
        # "@4" is not a hash code.
        self.assertEqual(truncate("ab@4 cdef", 6), "ab@4 c")


class SameFailureTest(RerunTestCase):
    """Tests for the note about a job of the same name, of another build, that failed too."""

    # The commit that both builds tested.
    COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def serve(self, gha_log: str, circleci_log: str, circleci_commit: str = COMMIT) -> None:
        """Serve GitHub Actions run 100 and CircleCI workflow 2, each with a failed job job21.

        Both builds are checks of pull request 5.

        Args:
            gha_log: the log of the GitHub Actions job.
            circleci_log: the log of the CircleCI job.
            circleci_commit: the commit that the CircleCI workflow tested.
        """
        s = self.server
        s.gha_run("completed", "failure", [(101, "job21", "failure")])
        s.gh["repos/org/repo/actions/runs/100"]["head_sha"] = self.COMMIT
        s.gha_job(101, gha_log)
        s.circleci_workflow(2, "failed")
        s.circleci_jobs(2, [(21, "failed")])
        s.circleci_job(21, circleci_log)
        s.urls[f"{CIRCLECI}/v2/pipeline/pipe-2"] = {"vcs": {"revision": circleci_commit}}
        s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/job/21"] = {"latest_workflow": {"id": uuid(2)}}
        s.pr_checks["5"] = [
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
            {"name": "c21", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/21"},
        ]  # fmt: skip

    def test_same_gradle_failure_in_different_workspaces(self) -> None:
        """A job fails the same way as the earlier job even if their workspaces differ."""

        def log(workspace: str) -> str:
            """Return the log of a job in which a Gradle task that runs tests failed.

            Args:
                workspace: the directory that holds the working tree, such as
                    "/root/project".

            Returns:
                The log.
            """
            return (
                "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                "Execution failed for task ':checker:test'.\n"
                "> There were failing tests. See the report at:"
                f" file://{workspace}/checker/build/reports/index.html\n\n"
                "* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
            )

        self.serve(log("/home/runner/work/repo/repo"), log("/root/project"))
        output = self.assert_reruns([], "5")
        self.assertIn("; same failure as job21 in GitHub Actions workflow run CI\n", output)

    def test_same_error(self) -> None:
        """A job whose line shows the same error as the earlier job's says so."""
        error = "src/A.java:12: error: cannot find symbol"
        self.serve(error, error)
        output = self.assert_reruns([], "5")
        self.assertIn(f"  job21: not transient; error: {error}\nCircleCI workflow", output)
        self.assertIn(
            f"  job21: not transient; error: {error}; same failure as job21 in GitHub Actions"
            " workflow run CI\n",
            output,
        )

    def test_same_rejected_dependency(self) -> None:
        """Jobs for which Gradle rejected the same dependency failed the same way.

        Gradle reports the failure of a different task in each job.
        """
        rejected = (
            "Gradle rejected org.example:a:1.0 (requires Java 21, but the build targets Java 17)"
        )
        shared = "In 2 jobs, Gradle rejected org.example:a:1.0, which requires Java 21\n"
        self.serve(
            rejected_dependency_log("org.example:a:1.0", task=":x:compileJava"),
            rejected_dependency_log("org.example:a:1.0", task=":y:compileJava"),
        )
        output = self.assert_reruns([], "5")
        self.assertIn(
            f"  job21: not transient; {rejected}; Gradle task :y:compileJava failed: Could not"
            " resolve all files for configuration ':compileClasspath'.; same failure as job21"
            " in GitHub Actions workflow run CI\n",
            output,
        )
        self.assertTrue(output.endswith(shared), output)
        self.serve(
            rejected_dependency_log("org.example:a:1.0"),
            rejected_dependency_log("org.example:b:1.0"),
        )
        output = self.assert_reruns([], "5")
        self.assertNotIn("same failure", output)
        self.assertNotIn("In 2 jobs", output)

    def test_same_rejected_dependencies_except_order_and_timestamp(self) -> None:
        """The order of rejected dependencies and a snapshot's timestamp do not matter."""
        a = "org.example:a:1.0-SNAPSHOT"
        b = "org.example:b:1.0"
        self.serve(
            rejected_dependency_log(f"{a}:20261229.201611-2", task=":x:compileJava")
            + rejected_dependency_log(b, task=":y:compileJava"),
            rejected_dependency_log(b, task=":y:compileJava")
            + rejected_dependency_log(f"{a}:20261230.201611-3", task=":x:compileJava"),
        )
        output = self.assert_reruns([], "5")
        self.assertIn("; same failure as job21 in GitHub Actions workflow run CI\n", output)
        self.assertTrue(
            output.endswith(
                f"In 2 jobs, Gradle rejected {a}, which requires Java 21\n"
                f"In 2 jobs, Gradle rejected {b}, which requires Java 21\n"
            ),
            output,
        )

    def test_rejected_dependency_not_rerun(self) -> None:
        """A job is not rerun if its log shows a transient failure before a rejection."""
        log = "curl: (56) Recv failure: Connection reset by peer\n" + rejected_dependency_log(
            "org.example:a:1.0"
        )
        self.serve(log, log)
        output = self.assert_reruns([], "5")
        self.assertIn("  job21: not transient; Gradle rejected org.example:a:1.0 ", output)
        self.assertIn("In 2 jobs, Gradle rejected org.example:a:1.0, which", output)

    def test_rejected_dependencies_beyond_truncation(self) -> None:
        """Jobs whose rejected dependencies differ only after the truncation differ."""
        logs = [rejected_dependency_log(f"org.example.group:artifact{i}:1.0") for i in range(6)]
        self.serve("".join(logs), "".join(logs[:5]))
        output = self.assert_reruns([], "5")
        self.assertNotIn("same failure", output)
        self.assertIn("In 2 jobs, Gradle rejected org.example.group:artifact4:1.0, which", output)
        self.assertNotIn("artifact5", output)

    def test_shared_rejected_dependency_other_target(self) -> None:
        """A dependency is shared by jobs whose builds target different Java versions."""
        self.serve(
            # Two projects of one build target different Java versions.
            rejected_dependency_log("org.example:a:1.0", target=11)
            + rejected_dependency_log("org.example:a:1.0", target=17),
            rejected_dependency_log("org.example:a:1.0", target=17),
        )
        output = self.assert_reruns([], "5")
        self.assertNotIn("same failure", output)
        self.assertTrue(
            output.endswith(
                "In 2 jobs, Gradle rejected org.example:a:1.0, which requires Java 21\n"
            ),
            output,
        )

    def test_compared_outcome_snapshot_timestamp(self) -> None:
        """Jobs that rejected different builds of one snapshot failed the same way."""
        first, second = (
            rejected_dependency_log(f"org.example:a:1.0-SNAPSHOT:{timestamp}")
            for timestamp in ("20261229.201611-2", "20261230.201611-3")
        )
        failure = rerun_failed_ci.ReportedFailure.from_examination(
            "", False, rerun_failed_ci.examine_log(first)
        )
        self.assertEqual(failure.compared_outcome(second), rerun_failed_ci.FAILED_THE_SAME_WAY)

    def test_rejected_dependency_and_other_failure(self) -> None:
        """Jobs that share a rejection differ if Gradle's last report gives another cause."""

        def cause(status: str) -> str:
            """Return the lines in which Gradle reports that a download failed.

            Args:
                status: the HTTP status of the download, such as "401".

            Returns:
                The lines.
            """
            return (
                "   > Could not resolve org.example:b:1.0.\n"
                "      > Could not GET 'https://example.org/b.pom'. Received status code"
                f" {status} from server\n"
            )

        rejection = rejected_dependency_log("org.example:a:1.0")
        x, y = (
            rejected_dependency_log("org.example:a:1.0", task=f":{project}:compileJava")
            for project in ("x", "y")
        )
        # Each replaces the cause, or adds a cause, in the report of a failure.
        end = "\n* Try:"
        unauthorized, forbidden = (
            rejection + log.partition("   > ")[0] + cause(status) + end + log.partition(end)[2]
            for log, status in ((x, "401"), (y, "403"))
        )
        mixed_x, mixed_y = (log.replace(f"\n{end}", f"\n{cause('401')}{end}") for log in (x, y))
        identical_x, identical_y = (
            log.replace(
                f"\n{end}", f"\n   > There is 1 more failure with an identical cause.\n{end}"
            )
            for log in (x, y)
        )
        same = rerun_failed_ci.FAILED_THE_SAME_WAY
        possibly_same = "failed, possibly in the same way"
        different = "failed in a different way"
        for first, second, expected in [
            (x, y, same),
            (identical_x, identical_y, same),
            (unauthorized, unauthorized, possibly_same),
            (unauthorized, forbidden, different),
            (mixed_x, mixed_y, different),
        ]:
            with self.subTest(first=first, second=second):
                failure = rerun_failed_ci.ReportedFailure.from_examination(
                    "", False, rerun_failed_ci.examine_log(first)
                )
                self.assertEqual(failure.compared_outcome(second), expected)

    def test_rejected_dependency_and_hidden_failure(self) -> None:
        """Jobs that share a rejection differ if one has a failure that its line does not name."""
        typecheck_failure = (
            "* What went wrong:\nExecution failed for task ':typecheck'.\n"
            "> Process 'command 'make'' finished with non-zero exit value 2\n\n"
            "* Try:\n> Run with --scan.\n"
        )
        x, y = (
            rejected_dependency_log("org.example:a:1.0", task=f":{project}:compileJava")
            for project in ("x", "y")
        )
        end = "\nBUILD FAILED in 5s\n"
        # With `--continue`, one report describes several failures.
        several = y.replace(end, f"\n{typecheck_failure}{end}")
        # A script ran Gradle again after a build failed.
        earlier = f"FAILURE: Build failed with an exception.\n\n{typecheck_failure}{end}{y}"
        several_rejections = y.replace(end, f"\n{x.partition('exception.')[2]}")
        for second, expected in [
            (several, "failed in a different way"),
            (earlier, "failed in a different way"),
            (several_rejections, rerun_failed_ci.FAILED_THE_SAME_WAY),
        ]:
            with self.subTest(second=second):
                failure = rerun_failed_ci.ReportedFailure.from_examination(
                    "", False, rerun_failed_ci.examine_log(x)
                )
                self.assertEqual(failure.compared_outcome(second), expected)

    def test_unresolved_dependency_and_other_failures(self) -> None:
        """Jobs in which Gradle did not resolve a dependency differ if their other failures do."""

        def process_failure(task: str, status: int = 2) -> str:
            """Return Gradle's description of the failure of a task that runs a program.

            Args:
                task: a task, such as ":typecheck".
                status: the exit status of the program.

            Returns:
                The description.
            """
            return (
                f"* What went wrong:\nExecution failed for task '{task}'.\n"
                f"> Process 'command 'make'' finished with non-zero exit value {status}\n\n"
                "* Try:\n> Run with --scan.\n"
            )

        def missing(task: str, artifact: str = "org.example:a:1.0") -> str:
            """Return Gradle's description of the failure of a task that needs an artifact.

            Args:
                task: a task, such as ":x:compileJava".
                artifact: the artifact that Gradle did not find.

            Returns:
                The description.
            """
            return (
                f"* What went wrong:\nExecution failed for task '{task}'.\n"
                "> Could not resolve all files for configuration ':compileClasspath'.\n"
                f"   > Could not find {artifact}.\n"
                "     Required by:\n         project ':'\n\n"
                "* Try:\n> Run with --scan.\n"
            )

        def missing_for_configuration(configuration: str) -> str:
            """Return Gradle's description of a failure to resolve a configuration.

            Unlike in the result of `missing`, no task failed, so the first line of the
            description names the configuration.

            Args:
                configuration: a configuration that needs the artifact org.example:a:1.0,
                    such as ":x:compileClasspath".

            Returns:
                The description.
            """
            return (
                "* What went wrong:\n"
                f"Could not resolve all files for configuration '{configuration}'.\n"
                "> Could not find org.example:a:1.0.\n"
                "  Required by:\n      project ':'\n\n"
                "* Try:\n> Run with --scan.\n"
            )

        def rejected(task: str) -> str:
            """Return Gradle's description of the failure of a task whose dependency it rejected.

            Args:
                task: a task, such as ":x:compileJava".

            Returns:
                The description.
            """
            log = rejected_dependency_log("org.example:a:1.0", task=task)
            return log[log.index("* What went wrong:") : log.index("\nBUILD FAILED")]

        def build(*failures: str) -> str:
            """Return the output of a build that failed.

            Args:
                *failures: Gradle's description of each failure.

            Returns:
                The output.
            """
            return (
                f"FAILURE: Build completed with {len(failures)} failures.\n\n"
                + "\n".join(failures)
                + "\nBUILD FAILED in 5s\n"
            )

        typecheck = process_failure(":typecheck")
        other = process_failure(":other")
        same = rerun_failed_ci.FAILED_THE_SAME_WAY
        possibly_same = "failed, possibly in the same way"
        different = "failed in a different way"
        # A missing artifact is a specific cause even if Gradle also reports another failure, but
        # a rejected dependency is not.
        for unresolved, same_others in ((missing, same), (rejected, possibly_same)):
            x, y = unresolved(":x:compileJava"), unresolved(":y:compileJava")
            for first, second, expected in [
                (build(x), build(x, typecheck), different),
                (build(x), build(typecheck) + build(x), different),
                (build(x, typecheck), build(x, typecheck, other), different),
                (build(x, typecheck), build(x, process_failure(":typecheck", 3)), different),
                # Gradle reports the same failures, in any order and for any of the tasks that
                # use the dependency.
                (build(x), build(y), same),
                (build(x), build(x, y), same),
                (build(x, typecheck), build(typecheck, y), same_others),
            ]:
                with self.subTest(first=first, second=second):
                    failure = rerun_failed_ci.ReportedFailure.from_examination(
                        "", False, rerun_failed_ci.examine_log(first)
                    )
                    self.assertEqual(failure.compared_outcome(second), expected)
        x, rejection = missing(":x:compileJava"), rejected(":x:compileJava")
        b = missing(":x:compileJava", "org.example:b:1.0")
        c = missing(":x:compileJava", "org.example:c:1.0")
        x_configuration = missing_for_configuration(":x:compileClasspath")
        y_configuration = missing_for_configuration(":y:compileClasspath")
        for first, second, expected in [
            # Only an earlier build did not find b, so the job's line does not name b.
            (build(rejection), build(b) + build(rejection), different),
            (build(x), build(b) + build(x), different),
            (build(b) + build(x), build(c) + build(x), different),
            (build(b, c) + build(x), build(c, b) + build(x), same),
            (build(b) + build(rejection), build(b) + build(rejection), possibly_same),
            # Gradle's description of the failure names a configuration rather than a task.
            (build(x), build(x, x_configuration), same),
            (build(x_configuration), build(y_configuration), same),
            (build(x_configuration), build(x_configuration, typecheck), different),
        ]:
            with self.subTest(first=first, second=second):
                failure = rerun_failed_ci.ReportedFailure.from_examination(
                    "", False, rerun_failed_ci.examine_log(first)
                )
                self.assertEqual(failure.compared_outcome(second), expected)

    def test_werror_in_earlier_build(self) -> None:
        """An earlier build's -Werror message does not affect a later build's description."""

        def log(earlier: str, status: int) -> str:
            """Return the log of two builds, of which the later one did not find an artifact.

            Args:
                earlier: the log of the earlier build.
                status: the exit status of a program that the later build ran.

            Returns:
                The log.
            """
            return (
                f"{earlier}"
                "> Task :typecheck FAILED\n"
                "FAILURE: Build completed with 2 failures.\n\n"
                "1: Task failed with an exception.\n-----------\n"
                "* What went wrong:\nExecution failed for task ':typecheck'.\n"
                f"> Process 'command 'make'' finished with non-zero exit value {status}\n"
                "  /src/A.java:3: warning: [cast] redundant cast to String\n\n"
                "* Try:\n> Run with --scan.\n\n"
                "2: Task failed with an exception.\n-----------\n"
                "* What went wrong:\nExecution failed for task ':compileJava'.\n"
                "> Could not resolve all files for configuration ':compileClasspath'.\n"
                "   > Could not find org.example:a:1.0.\n"
                "     Required by:\n         project ':'\n\n"
                "* Try:\n> Run with --scan.\n\n"
                "BUILD FAILED in 5s\n"
            )

        werror = "error: warnings found and -Werror specified\n"
        report = (
            "FAILURE: Build failed with an exception.\n\n"
            "* What went wrong:\nExecution failed for task ':compileTestJava'.\n"
            "> Compilation failed; see the compiler output below.\n"
        )
        end = "\n* Try:\n> Run with --scan.\n\nBUILD FAILED in 5s\n"
        description = (
            "Gradle task :typecheck failed: "
            "Process 'command 'make'' finished with non-zero exit value 2"
        )
        for name, earlier in [
            ("output of a build that failed", f"{werror}{report}{end}"),
            ("report of a build that failed", f"{report}  {werror}{end}"),
            ("output of a build that succeeded", f"{werror}BUILD SUCCESSFUL in 5s\n"),
        ]:
            with self.subTest(name):
                examination = rerun_failed_ci.examine_log(log(earlier, 2))
                self.assertEqual(examination.gradle, description)
                self.assertIn(description, examination.other_gradle_failures)
                failure = rerun_failed_ci.ReportedFailure.from_examination("", False, examination)
                self.assertNotEqual(
                    failure.compared_outcome(log(earlier, 2)), "failed in a different way"
                )
                self.assertEqual(
                    failure.compared_outcome(log(earlier, 3)), "failed in a different way"
                )

    def test_rejected_dependency_and_indistinguishable_failures(self) -> None:
        """A rejection is not a specific cause if Gradle also reports another failure.

        The other failures of the two jobs differ, but the jobs' lines do not show that.  The
        jobs failed in different ways if Gradle's descriptions of those failures differ.
        """

        def other_failure(task: str, cause: str) -> str:
            """Return Gradle's description of a failure that is not a rejection.

            Args:
                task: the task that failed, such as ":typecheck".
                cause: the cause that Gradle gives for the failure.

            Returns:
                The description.
            """
            return (
                f"* What went wrong:\nExecution failed for task '{task}'.\n> {cause}\n\n"
                "* Try:\n> Run with --scan.\n"
            )

        rejection = rejected_dependency_log("org.example:a:1.0")
        end = "\nBUILD FAILED in 5s\n"
        make_failed = "Process 'command 'make'' finished with non-zero exit value 2"
        # With `--continue`, one report describes several failures, and the job's line names
        # only the first one.
        continued = [
            rejection.replace(end, f"\n{other_failure(task, cause)}{end}")
            for task, cause in [
                (":typecheck", make_failed),
                (":deploy", "Deployment key is invalid"),
            ]
        ]
        # A script ran Gradle again after a build failed, and Gradle does not say why `make`
        # failed.
        later_build = [
            f"{rejection}{message}\nFAILURE: Build failed with an exception.\n\n"
            f"{other_failure(':typecheck', make_failed)}{end}"
            for message in ("foo: first problem", "bar: second problem")
        ]
        for (first, second), expected in [
            (continued, "failed in a different way"),
            (later_build, "failed, possibly in the same way"),
        ]:
            with self.subTest(first=first, second=second):
                failure = rerun_failed_ci.ReportedFailure.from_examination(
                    "", False, rerun_failed_ci.examine_log(first)
                )
                self.assertEqual(failure.compared_outcome(second), expected)

    def test_rejected_dependency_before_success(self) -> None:
        """A rejection is the cause of the failure even if a later build succeeded.

        The job builds two projects.  Gradle rejects a dependency of the first project, then
        the build of the second project succeeds, and then the job's script fails.
        """
        log = (
            f"{rejected_dependency_log('org.example:a:1.0')}"
            "BUILD SUCCESSFUL in 27s\nFailing packages: first\n"
        )
        failure = rerun_failed_ci.ReportedFailure.from_examination(
            "", False, rerun_failed_ci.examine_log(log)
        )
        self.assertEqual(failure.compared_outcome(log), rerun_failed_ci.FAILED_THE_SAME_WAY)
        self.serve(log, log)
        output = self.assert_reruns([], "5")
        self.assertIn("; same failure as job21 in GitHub Actions workflow run CI\n", output)

    def test_rejected_dependency_counts_distinct_jobs(self) -> None:
        """A job that several URLs name counts once, but each job of the same name counts."""
        log = rejected_dependency_log("org.example:a:1.0")
        run = "https://github.com/org/repo/actions/runs/100"
        self.serve(log, log)
        for urls in [[f"{run}/job/101", f"{run}/job/101"], [f"{run}/job/101", run]]:
            with self.subTest(urls=urls):
                output = self.assert_reruns([], *urls)
                self.assertEqual(output.count("  job21: not transient; "), 2, output)
                self.assertNotIn("jobs, Gradle rejected", output)
        self.server.gha_run(
            "completed", "failure", [(101, "job21", "failure"), (102, "job21", "failure")]
        )
        self.server.gha_job(102, log)
        output = self.assert_reruns([], f"{run}/job/101", run)
        self.assertIn("In 2 jobs, Gradle rejected org.example:a:1.0, which", output)

    SHARED = "These jobs report the same error message, possibly for the same reason: "
    """The start of the line that names the jobs whose errors have the same message."""

    def serve_errors(self, *errors: str) -> None:
        """Serve a pull request with a CircleCI workflow, each of whose jobs failed.

        Args:
            errors: the log of each job.  The jobs are job21, job22, and so on.
        """
        s = self.server
        s.circleci_workflow(2, "failed")
        s.circleci_jobs(2, [(21 + i, "failed") for i in range(len(errors))])
        for i, error in enumerate(errors):
            s.circleci_job(21 + i, error)
        s.urls[f"{CIRCLECI}/v2/pipeline/pipe-2"] = {"vcs": {"revision": self.COMMIT}}
        s.pr_checks["5"] = [
            {"name": "c", "bucket": "fail", "link": f"https://app.circleci.com/workflow/{uuid(2)}"}
        ]

    def test_shared_error_message(self) -> None:
        """A line at the end names the jobs whose errors differ only in file and position."""
        self.serve_errors(
            "/tmp/clean/src/Clean.java:212: error: [value:assignment] incompatible types.",
            "src/B.java:5: error: cannot find symbol",
            "[ERROR] /root/guava/Escapers.java:[96,58] error: [[value, allcheckers]:assignment]"
            " incompatible types.",
            "src/C.java:5: error: [index:assignment] incompatible types.",
            "Test failed",
        )
        output = self.assert_reruns([], "5")
        self.assertTrue(
            output.endswith(
                f"\n{self.SHARED}job21, job23; error: [value:assignment] incompatible types.\n"
            ),
            output,
        )
        self.assertEqual(output.count(self.SHARED), 1)

    def test_shared_error_message_of_checker_list(self) -> None:
        """A list of checker names matches each name in it, whichever job is reported first."""
        self.serve_errors(
            "src/A.java:1: error: [[fbc, nullness, allcheckers]:argument] incompatible.",
            "src/B.java:2: error: [nullness:argument] incompatible.",
            "src/C.java:3: error: [calledmethods:argument] incompatible.",
            "src/D.java:4: error: [[calledmethods, object.construction, allcheckers]:argument]"
            " incompatible.",
        )
        output = self.assert_reruns([], "5")
        self.assertTrue(
            output.endswith(
                f"\n{self.SHARED}job21, job22; error: [nullness:argument] incompatible.\n"
                f"{self.SHARED}job23, job24; error: [calledmethods:argument] incompatible.\n"
            ),
            output,
        )

    def test_shared_error_message_of_different_checkers(self) -> None:
        """Two lists of checker names that share only some names do not match."""
        self.serve_errors(
            "src/A.java:1: error: [[index, lowerbound, allcheckers]:argument] incompatible.",
            "src/B.java:2: error: [[index, upperbound, allcheckers]:argument] incompatible.",
        )
        self.assertNotIn(self.SHARED, self.assert_reruns([], "5"))

    def test_shared_long_error_message(self) -> None:
        """The length of a file's name does not affect whether two long messages match."""
        message = "incompatible types: " + "x" * 230
        self.serve_errors(
            f"src/A.java:1: error: {message}",
            f"src/main/java/org/example/B.java:2: error: {message}",
            f"src/C.java:3: error: {message} in a different method",
        )
        self.assertIn(
            f"\n{self.SHARED}job21, job22; error: {message[:200]}\n", self.assert_reruns([], "5")
        )

    def test_shared_error_message_of_one_job_name(self) -> None:
        """No line names a job that failed in two builds, because its own line does."""
        self.serve(
            "src/A.java:12: error: cannot find symbol", "src/B.java:5: error: cannot find symbol"
        )
        self.assertNotIn(self.SHARED, self.assert_reruns([], "5"))

    def test_compiler_error_message(self) -> None:
        """compiler_error_message omits the file and the position."""
        for error, message in [
            ("src/A.java:12: error: cannot find symbol", "cannot find symbol"),
            ("a.c:1:10: fatal error: a.h: No such file", "a.h: No such file"),
            ("[ERROR] /src/A.java:[12,5] cannot find symbol", "cannot find symbol"),
            ("e: file:///src/A.kt:3:5 Unresolved reference: foo", "Unresolved reference: foo"),
            ("e: src/A.kt: (3, 5): Unresolved reference: foo", "Unresolved reference: foo"),
            (
                "A.java:1: error: [[value, allcheckers]:argument] m",
                "[[value, allcheckers]:argument] m",
            ),
            ("A.java:1: error: [[a, b]] m", "[[a, b]] m"),
            ("A.java:1: error:", None),
            ("A.java:1: warning: [deprecation] m", None),
        ]:
            with self.subTest(error=error):
                self.assertEqual(rerun_failed_ci.compiler_error_message(error), message)

    def test_same_test_failure_except_hash_code(self) -> None:
        """Test failures that differ only in the hash codes of objects are the same failure."""

        def log(hash_code: str, loader: str = "ALoader") -> str:
            """Return the log of a job in which a test of each of two classes failed.

            Args:
                hash_code: the hash code of a class loader, such as "3c918156".
                loader: the name of the class of the class loader.

            Returns:
                The log.
            """
            return (
                f"ATest > t() FAILED\n    java.lang.Error: in loader {loader} @{hash_code})\n\n"
                f"BTest > u() FAILED\n    java.lang.Error: {loader}@{hash_code}\n\n"
                "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                "Execution failed for task ':test'.\n> There were failing tests.\n\n* Try:\n"
            )

        note = "; same failure as job21 in GitHub Actions workflow run CI\n"
        self.serve(log("3c918156"), log("5e9199f"))
        output = self.assert_reruns([], "5")
        self.assertIn(note, output)
        # The report shows each hash code as it is in the log.
        self.assertIn("in loader ALoader @3c918156)", output)
        self.assertIn("in loader ALoader @5e9199f)", output)
        self.serve(log("3c918156"), log("3c918156", "BLoader"))
        self.assertNotIn("same failure", self.assert_reruns([], "5"))

    def test_same_long_test_failure_except_hash_code(self) -> None:
        """Long test failures that differ only in hash codes of different lengths are the same."""

        def log(hash_code: str) -> str:
            """Return the log of a job in which a test failed with a long message.

            Args:
                hash_code: the hash code of a class loader, such as "3c918156".

            Returns:
                The log.
            """
            return (
                f"ATest > t() FAILED\n    java.lang.Error: loader @{hash_code} {'x' * 2000}\n\n"
                "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                "Execution failed for task ':test'.\n> There were failing tests.\n\n* Try:\n"
            )

        self.serve(log("3c918156"), log("5e9199f"))
        self.assertIn(
            "; same failure as job21 in GitHub Actions workflow run CI\n",
            self.assert_reruns([], "5"),
        )

    def test_different_version_numbers(self) -> None:
        """Failures that differ in a version number, as in "foo@4", are different failures."""
        error = "src/A.java:12: error: cannot find symbol foo@{}"
        self.serve(error.format(4), error.format(5))
        output = self.assert_reruns([], "5")
        self.assertIn(f"error: {error.format(5)}", output)
        self.assertNotIn("same failure", output)

    def test_no_error(self) -> None:
        """A job whose line, like the earlier job's, shows no error says that both failed."""
        self.serve("Test failed", "Test failed")
        output = self.assert_reruns([], "5")
        self.assertIn(
            "  job21: not transient; job21 in GitHub Actions workflow run CI also failed,"
            " possibly in the same way\n",
            output,
        )

    def test_different_errors(self) -> None:
        """A job whose line shows an error other than the earlier job's has no note."""
        self.serve(
            "src/A.java:12: error: cannot find symbol", "src/B.java:5: error: cannot find symbol"
        )
        output = self.assert_reruns([], "5")
        self.assertIn(
            "  job21: not transient; error: src/B.java:5: error: cannot find symbol\n", output
        )
        self.serve("src/A.java:12: error: cannot find symbol", "Test failed")
        output = self.assert_reruns([], "5")
        self.assertIn("  job21: not transient\n", output)

    def test_same_build_name(self) -> None:
        """A job of another build that has the same name as the job's build has a note."""
        error = "src/A.java:12: error: cannot find symbol"
        s = self.server
        for n in (2, 3):
            s.circleci_workflow(n, "failed")
            s.circleci_jobs(n, [(n * 10 + 1, "failed")])
            # Each workflow's job has the same name.
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(n)}/job"]["items"][0]["name"] = "job21"
            s.circleci_job(n * 10 + 1, error)
            s.urls[f"{CIRCLECI}/v2/pipeline/pipe-{n}"] = {"vcs": {"revision": self.COMMIT}}
            s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/job/{n * 10 + 1}"] = {
                "latest_workflow": {"id": uuid(n)}
            }
        s.pr_checks["5"] = [
            {"name": "c21", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/21"},
            {"name": "c31", "bucket": "fail", "link": "https://circleci.com/gh/org/repo/31"},
        ]  # fmt: skip
        output = self.assert_reruns([], "5")
        self.assertRegex(
            output,
            f"  job21: not transient; error: {re.escape(error)}; same failure as job21 in"
            f" CircleCI workflow build: \\S*/workflows/{uuid(2)}\n",
        )

    def test_different_commits(self) -> None:
        """A job of a build that tested another commit has no note."""
        error = "src/A.java:12: error: cannot find symbol"
        self.serve(error, error, circleci_commit="fedcba9876543210fedcba9876543210fedcba98")
        output = self.assert_reruns([], "5")
        self.assertNotIn("same failure", output)
        self.assertIn(f"  job21: not transient; error: {error}\n", output)


def sha(n: int) -> str:
    """Return the SHA of commit `n` of a branch, for the tests of the last success.

    Args:
        n: a commit's number, from 1 to 9.

    Returns:
        A SHA whose digits are all `n`, such as "1111111111111111111111111111111111111111".
    """
    return str(n) * 40


class LastSuccessTest(RerunTestCase):
    """Tests for the line that says at which earlier commit a failed job last succeeded."""

    URL = "https://github.com/org/repo/actions/runs/100"

    def serve(self, runs: list[tuple[int, str | None]], log: str = "Test failed") -> None:
        """Serve GitHub Actions run 100, whose job build failed, and earlier runs of its branch.

        Args:
            runs: for each earlier run of the branch, latest first, the number of the
                commit that it tested, as for sha, and the conclusion of its job build,
                or None if the run has no job build.  The run's id is 99 for the first,
                98 for the second, and so on.
            log: the log of the failed job of run 100.
        """
        s = self.server
        s.gha_run("completed", "failure", [(101, "build", "failure")])
        s.gha_job(101, log)
        s.gh[EARLIER_RUNS] = {
            "workflow_runs": [
                {
                    "id": 99 - i,
                    "status": "completed",
                    "head_branch": "feature",
                    "head_repository": {"full_name": "me/repo"},
                    "head_sha": sha(commit),
                }
                for i, (commit, _) in enumerate(runs)
            ]
        }
        for r in s.gh[EARLIER_RUNS]["workflow_runs"]:
            # The same dict, so that a change to the run's status in the list changes it here.
            s.gh[f"repos/org/repo/actions/runs/{r['id']}"] = r
        for i, (_, conclusion) in enumerate(runs):
            jobs = [{"id": 1000 + i, "name": "lint", "conclusion": "success"}]
            if conclusion is not None:
                jobs.append({"id": 2000 + i, "name": "build", "conclusion": conclusion})
            s.gh[f"repos/org/repo/actions/runs/{99 - i}/jobs?filter=latest&per_page=100"] = [
                {"jobs": jobs}
            ]

    def test_skipped_since(self) -> None:
        """The line says that the job was skipped or cancelled at the commits since."""
        self.serve([(3, "skipped"), (2, "cancelled"), (1, "success"), (9, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "  build: not transient\n    last succeeded at commit 111111111 (3 tested commits"
            " earlier; skipped or cancelled at the 2 tested commits since)\n",
            output,
        )
        # The search stops at the first success.
        self.assertNotIn(
            "repos/org/repo/actions/runs/96/jobs?filter=latest&per_page=100",
            self.server.gh_requests,
        )

    def test_merge_parents(self) -> None:
        """The line about the parents of a merge follows the line about the last success."""
        self.serve([(1, "success")])
        with mock.patch.object(
            rerun_failed_ci, "gha_merge_parents_line", return_value="merge parents"
        ) as merge_parents:
            output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (1 tested commit earlier)\n    merge parents\n",
            output,
        )
        merge_parents.assert_called_once_with(
            "org/repo", self.server.gh["repos/org/repo/actions/runs/100"], "build"
        )
        with mock.patch.object(
            rerun_failed_ci,
            "gha_merge_parents_line",
            side_effect=subprocess.CalledProcessError(1, ["gh"], "", "gh: boom"),
        ):
            output = self.assert_reruns([], self.URL)
        self.assertIn("    cannot read the runs of the merge's parents: ", output)

    def test_failed_before_merge(self) -> None:
        """The line about a failure before a merge follows the line about the last success."""
        self.serve([(1, "success")])
        with mock.patch.object(
            rerun_failed_ci, "gha_failed_before_merge_line", return_value="failed before"
        ) as failed_before:
            output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (1 tested commit earlier)\n    failed before\n",
            output,
        )
        failed_before.assert_called_once_with(
            "org/repo", self.server.gh["repos/org/repo/actions/runs/100"], "build", mock.ANY
        )
        with mock.patch.object(
            rerun_failed_ci,
            "gha_failed_before_merge_line",
            side_effect=subprocess.CalledProcessError(1, ["gh"], "", "gh: boom"),
        ):
            output = self.assert_reruns([], self.URL)
        self.assertIn("    cannot read the runs from before the merge: ", output)

    def test_previous_commit(self) -> None:
        """The line for a job that succeeded at the previous commit has no list of commits."""
        self.serve([(1, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn("    last succeeded at commit 111111111 (1 tested commit earlier)\n", output)

    def test_failed_since(self) -> None:
        """The line counts the commits since at which the job failed, and names the first."""
        self.serve([(4, "failure"), (3, None), (2, "timed_out"), (1, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (4 tested commits earlier; failed at 2 and"
            " not run at 1 of the 3 tested commits since; first failed after that at"
            " commit 222222222)\n",
            output,
        )
        self.serve([(2, "failure"), (1, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (2 tested commits earlier; failed at the"
            " tested commit since; first failed after that at commit 222222222)\n",
            output,
        )

    def test_first_failure_by_run(self) -> None:
        """The first failure since the success is that of the earliest failed run."""
        # Commit 2 failed in the earliest run since the success, though a later run of
        # commit 3 also failed.
        self.serve([(2, "failure"), (3, "failure"), (2, "failure"), (1, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (3 tested commits earlier; failed at the 2"
            " tested commits since; first failed after that at commit 222222222)\n",
            output,
        )
        # A failure at the commit that succeeded is not a failure since the success.
        self.serve([(2, "failure"), (1, "failure"), (1, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (2 tested commits earlier; failed at the"
            " tested commit since; first failed after that at commit 222222222)\n",
            output,
        )

    def test_unknown_head_repository(self) -> None:
        """A run that does not identify its head repository has no line."""
        self.serve([(1, "success")])
        self.server.gh["repos/org/repo/actions/runs/100"]["head_repository"] = None
        for r in self.server.gh[EARLIER_RUNS]["workflow_runs"]:
            r["head_repository"] = None
        output = self.assert_reruns([], self.URL)
        self.assertTrue(output.endswith("  build: not transient\n"), output)
        self.assertNotIn(EARLIER_RUNS, self.server.gh_requests)

    def test_cached_run_completed(self) -> None:
        """A cached run that has completed since it was read is not still running."""
        self.serve([(2, "skipped"), (1, "success")])
        runs = self.server.gh[EARLIER_RUNS]["workflow_runs"]
        runs[0]["status"] = "in_progress"
        jobs = self.server.gh["repos/org/repo/actions/runs/99/jobs?filter=latest&per_page=100"]
        jobs[0]["jobs"][1]["conclusion"] = None
        run_json = self.server.gh["repos/org/repo/actions/runs/100"]
        self.assertEqual(
            rerun_failed_ci.gha_last_success_line("org/repo", run_json, "build"),
            "last succeeded at commit 111111111 (2 tested commits earlier; still running at"
            " the tested commit since)",
        )
        # The run completes, with the job skipped, but the cached list still has its old
        # status.
        self.server.gh["repos/org/repo/actions/runs/99"] = {**runs[0], "status": "completed"}
        jobs[0]["jobs"][1]["conclusion"] = "skipped"
        self.assertEqual(
            rerun_failed_ci.gha_last_success_line("org/repo", run_json, "build"),
            "last succeeded at commit 111111111 (2 tested commits earlier; skipped or"
            " cancelled at the tested commit since)",
        )

    def test_untested_commits(self) -> None:
        """A commit counts as tested only if the job succeeded or failed at it."""
        self.serve([(5, "cancelled"), (4, None), (3, "failure"), (2, "skipped"), (1, "success")])
        run_json = self.server.gh["repos/org/repo/actions/runs/100"]
        last_change = rerun_failed_ci.LineLastChange(sha(4), "subject", 281, in_base=False)
        with mock.patch.object(
            rerun_failed_ci, "untested_change_text", return_value="; untested"
        ) as untested:
            line = rerun_failed_ci.gha_last_success_line("org/repo", run_json, "build", last_change)
        self.assertIsNotNone(line)
        assert line
        self.assertTrue(line.endswith("; untested"), line)
        untested.assert_called_once_with(
            last_change,
            {run_json["head_sha"], sha(3), sha(1)},
            sha(1),
            sha(3),
            merged_change=False,
        )

    def test_merged_override(self) -> None:
        """The line ends with the text about merged changes to the overridden method."""
        self.serve([(1, "success")])
        run_json = self.server.gh["repos/org/repo/actions/runs/100"]
        last_change = rerun_failed_ci.LineLastChange(sha(4), "subject", 281, in_base=False)
        method = rerun_failed_ci.OverriddenMethod("Sup", "process")
        with (
            mock.patch.object(
                rerun_failed_ci, "untested_change_text", return_value="; untested"
            ) as untested,
            mock.patch.object(
                rerun_failed_ci, "merged_override_text", return_value="; merged"
            ) as merged,
        ):
            line = rerun_failed_ci.gha_last_success_line(
                "org/repo", run_json, "build", last_change, method
            )
        assert line
        self.assertTrue(line.endswith("; untested; merged"), line)
        merged.assert_called_once_with(method, sha(1), run_json["head_sha"])
        self.assertTrue(untested.call_args.kwargs["merged_change"])

    def test_merged_override_without_last_change(self) -> None:
        """The line names merged changes even if the error's last change is unknown."""
        self.serve([(1, "success")])
        run_json = self.server.gh["repos/org/repo/actions/runs/100"]
        method = rerun_failed_ci.OverriddenMethod("Sup", "process")
        with mock.patch.object(rerun_failed_ci, "merged_override_text", return_value="; merged"):
            line = rerun_failed_ci.gha_last_success_line(
                "org/repo", run_json, "build", None, method
            )
        assert line
        self.assertTrue(line.endswith("; merged"), line)

    def test_merged_override_after_failure(self) -> None:
        """Only merged changes through the first failure since the success count."""
        self.serve([(4, "failure"), (3, "failure"), (2, "skipped"), (1, "success")])
        run_json = self.server.gh["repos/org/repo/actions/runs/100"]
        method = rerun_failed_ci.OverriddenMethod("Sup", "process")
        last_change = rerun_failed_ci.LineLastChange(sha(3), "subject", 281, in_base=False)
        with mock.patch.object(rerun_failed_ci, "merged_override_text", return_value="") as merged:
            rerun_failed_ci.gha_last_success_line(
                "org/repo", run_json, "build", last_change, method
            )
        merged.assert_called_once_with(method, sha(1), sha(3))

    def test_no_success(self) -> None:
        """The line says how many runs were searched if the job succeeded in none of them."""
        self.serve([(2, "failure"), (1, "skipped")])
        output = self.assert_reruns([], self.URL)
        self.assertIn("    no success in the 2 most recent earlier runs of the branch\n", output)
        self.serve([])
        output = self.assert_reruns([], self.URL)
        # With no earlier run, there is no line.
        self.assertTrue(output.endswith("  build: not transient\n"), output)

    def test_ignored_runs(self) -> None:
        """A run of the same commit or of another repository's branch does not count."""
        self.serve([(3, "success"), (2, "skipped"), (2, "success"), (1, "success")])
        runs = self.server.gh[EARLIER_RUNS]["workflow_runs"]
        runs[0]["head_repository"] = {"full_name": "other/repo"}
        runs[1]["head_sha"] = "abc"
        output = self.assert_reruns([], self.URL)
        # The skipped run tested the same commit as run 100, and the run of commit 2 that
        # did not skip the job is the one that counts.
        self.assertIn("    last succeeded at commit 222222222 (1 tested commit earlier)\n", output)

    def test_commit_of_several_runs(self) -> None:
        """A commit at which some run succeeded is where the job last succeeded."""
        self.serve([(3, "skipped"), (2, "skipped"), (3, "success")])
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 333333333 (2 tested commits earlier; skipped or"
            " cancelled at the tested commit since)\n",
            output,
        )

    def test_unfinished_run(self) -> None:
        """A commit whose run has not completed the job is still running."""
        self.serve([(2, "success"), (1, "success")])
        self.server.gh[EARLIER_RUNS]["workflow_runs"][0]["status"] = "in_progress"
        # The job build of the run has not finished.
        self.server.gh["repos/org/repo/actions/runs/99/jobs?filter=latest&per_page=100"][0]["jobs"][
            1
        ]["conclusion"] = None
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (2 tested commits earlier; still running"
            " at the tested commit since)\n",
            output,
        )

    def test_unfinished_run_success(self) -> None:
        """A job that succeeded in a run that has not completed is the last success."""
        self.serve([(2, "success"), (1, "success")])
        self.server.gh[EARLIER_RUNS]["workflow_runs"][0]["status"] = "in_progress"
        self.server.gh["repos/org/repo/actions/runs/99/jobs?filter=latest&per_page=100"][0][
            "jobs"
        ].append({"id": 3000, "name": "test", "conclusion": None})
        output = self.assert_reruns([], self.URL)
        self.assertIn("    last succeeded at commit 222222222 (1 tested commit earlier)\n", output)

    def test_several_outcomes(self) -> None:
        """The line counts the commits since that had each outcome, in a fixed order."""
        self.serve([(5, None), (4, "skipped"), (3, "success"), (2, "failure"), (1, "success")])
        runs = self.server.gh[EARLIER_RUNS]["workflow_runs"]
        runs[2]["status"] = "in_progress"
        self.server.gh["repos/org/repo/actions/runs/97/jobs?filter=latest&per_page=100"][0]["jobs"][
            1
        ]["conclusion"] = None
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    last succeeded at commit 111111111 (5 tested commits earlier; failed at 1,"
            " still running at 1, skipped or cancelled at 1, and not run at 1 of the 4 tested"
            " commits since; first failed after that at commit 222222222)\n",
            output,
        )

    def test_other_repository_page(self) -> None:
        """The search reads another page if the runs of the first are of another repository."""
        self.serve([(1, "success")])
        s = self.server
        s.gh[EARLIER_RUNS.replace("&page=1", "&page=2")] = s.gh[EARLIER_RUNS]
        s.gh[EARLIER_RUNS] = {
            "workflow_runs": [
                {
                    "id": 500 + i,
                    "status": "completed",
                    "head_branch": "feature",
                    "head_repository": {"full_name": "other/repo"},
                    "head_sha": sha(8),
                }
                for i in range(100)
            ]
        }
        output = self.assert_reruns([], self.URL)
        self.assertIn("    last succeeded at commit 111111111 (1 tested commit earlier)\n", output)
        # The search does not read the jobs of a run of another repository.
        self.assertNotIn(
            "repos/org/repo/actions/runs/500/jobs?filter=latest&per_page=100",
            self.server.gh_requests,
        )

    def test_unreadable(self) -> None:
        """The line says that the earlier runs cannot be read, without failing."""
        self.serve([(1, "success")])
        del self.server.gh[EARLIER_RUNS]
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "  build: not transient\n    cannot read the earlier runs of the branch: gh: Not"
            " Found (HTTP 404)\n",
            output,
        )

    def test_transient(self) -> None:
        """For a job that failed transiently, the earlier runs are not read."""
        self.serve([(1, "success")], log="Connection reset")
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.URL)
        self.assertNotIn("last succeeded", output)
        self.assertNotIn(EARLIER_RUNS, self.server.gh_requests)


# The lines in which git-clone-related reports two clones, of which only the first shows
# its commit, as a log of a job of typetools/checker-framework shows them.
CLONE_LINES = [
    (
        "git-clone-related: About to run: git clone -q -b master -q --single-branch --depth 1"
        " https://github.com/plume-lib/plume-util.git /tmp/plume-util"
    ),
    "git-clone-related:   in directory /__w/checker-framework/checker-framework",
    "git-clone-related: /tmp/plume-util is at 31627429c774f4c0e13c20c10a5535f8635096d1",
    (
        "git-clone-related: About to run: git clone -q -b master -q --single-branch --depth 1"
        " https://github.com/typetools/jdk.git ../jdk"
    ),
    "git-clone-related:   in directory /__w/checker-framework/checker-framework",
]


class ClonedRepositoriesTest(unittest.TestCase):
    """Tests for cloned_repositories."""

    PLUME_UTIL = rerun_failed_ci.ClonedRepository(
        "plume-lib/plume-util", "master", "31627429c774f4c0e13c20c10a5535f8635096d1"
    )
    JDK = rerun_failed_ci.ClonedRepository("typetools/jdk", "master", None)

    def test_git_clone_related(self) -> None:
        """A clone's line is paired with the later line that names its directory's commit."""
        for log in [
            # As `gh run view` prints it.
            "".join(
                f"job\tstep\t\ufeff2026-12-12T13:39:57.3265176Z {line}\n" for line in CLONE_LINES
            ),
            # As the GitHub API serves it.
            "\ufeff" + "".join(f"2026-12-12T13:39:57.3265176Z {line}\r\n" for line in CLONE_LINES),
            "\n".join(CLONE_LINES),
        ]:
            with self.subTest(log=log):
                self.assertEqual(
                    rerun_failed_ci.cloned_repositories(log), [self.PLUME_UTIL, self.JDK]
                )

    def test_description(self) -> None:
        """A clone's description gives its commit if it is known, and else its branch."""
        self.assertEqual(self.PLUME_UTIL.description(), "plume-lib/plume-util at 31627429c")
        self.assertEqual(self.JDK.description(), "typetools/jdk (branch master)")
        self.assertEqual(self.JDK._replace(branch=None).description(), "typetools/jdk")

    def test_duplicates(self) -> None:
        """A repository that a job cloned twice in the same way is reported once."""
        log = "\n".join(CLONE_LINES + CLONE_LINES)
        self.assertEqual(rerun_failed_ci.cloned_repositories(log), [self.PLUME_UTIL, self.JDK])

    def test_commit_without_clone(self) -> None:
        """A line that names a directory's commit, without a clone into it, shows nothing."""
        log = "\n".join([CLONE_LINES[2], CLONE_LINES[0]])
        self.assertEqual(
            rerun_failed_ci.cloned_repositories(log),
            [self.PLUME_UTIL._replace(commit=None)],
        )

    def test_other_commands(self) -> None:
        """A shell trace of `git clone` is a clone, and other repositories are named by URL."""
        log = (
            "+ git clone --branch=main --depth 1 'git@github.com:ORG/REPO.git'\n"
            "REPO is at 0123456789abcdef0123456789abcdef01234567\n"
            "++ git clone -q https://gitlab.com/ORG/OTHER.git -- other\n"
            "Cloning git clone https://github.com/ORG/NOT-A-CLONE.git\n"
            "About to run: git clone 'unterminated\n"
            "About to run: git clone --depth 1\n"
        )
        self.assertEqual(
            rerun_failed_ci.cloned_repositories(log),
            [
                rerun_failed_ci.ClonedRepository(
                    "ORG/REPO", "main", "0123456789abcdef0123456789abcdef01234567"
                ),
                rerun_failed_ci.ClonedRepository("https://gitlab.com/ORG/OTHER.git", None, None),
            ],
        )

    def test_failed_clone(self) -> None:
        """A later clone into the same directory replaces a clone that failed."""
        fork = (
            "git-clone-related: About to run: git clone -q -b master -q --single-branch"
            " --depth 1 https://github.com/mernst/plume-util.git /tmp/plume-util"
        )
        self.assertEqual(
            rerun_failed_ci.cloned_repositories("\n".join([fork, *CLONE_LINES])),
            [self.PLUME_UTIL, self.JDK],
        )
        # A retry of the same clone.
        self.assertEqual(
            rerun_failed_ci.cloned_repositories("\n".join([CLONE_LINES[0], *CLONE_LINES])),
            [self.PLUME_UTIL, self.JDK],
        )

    def test_upstream(self) -> None:
        """A clone's upstream repository is that of the line that names its directory."""
        url = "https://github.com/typetools/jdk.git"
        for line, expected in [
            (f"git-clone-related: upstream repository of ../jdk is {url}", "typetools/jdk"),
            (f"git-clone-related: upstream repository of ../jdk/ is {url}\r", "typetools/jdk"),
            (f"git-clone-related: upstream repository of ../other is {url}", None),
            ("git-clone-related: upstream repository of ../jdk is https://gitlab.com/a/b", None),
        ]:
            with self.subTest(line=line):
                self.assertEqual(
                    rerun_failed_ci.cloned_repositories("\n".join([*CLONE_LINES, line])),
                    [self.PLUME_UTIL, self.JDK._replace(upstream=expected)],
                )
                # The line precedes the clone's command.
                self.assertEqual(
                    rerun_failed_ci.cloned_repositories("\n".join([line, *CLONE_LINES])),
                    [self.PLUME_UTIL, self.JDK],
                )

    def test_shell_operators(self) -> None:
        """A clone's command ends at the first shell operator."""
        commit = "0123456789abcdef0123456789abcdef01234567"
        for command in [
            "+ git clone https://github.com/ORG/REPO.git || (sleep 60 && git clone URL)",
            "+ git clone https://github.com/ORG/REPO.git 2>&1",
            "+ git clone https://github.com/ORG/REPO.git >/dev/null; echo done",
            "+ git clone https://github.com/ORG/REPO.git | tee log",
        ]:
            with self.subTest(command=command):
                self.assertEqual(
                    rerun_failed_ci.cloned_repositories(f"{command}\nREPO is at {commit}\n"),
                    [rerun_failed_ci.ClonedRepository("ORG/REPO", None, commit)],
                )

    def test_directory_spellings(self) -> None:
        """The clone's command and the commit's line can spell a directory differently."""
        commit = "0123456789abcdef0123456789abcdef01234567"
        for directory, at_directory in [
            ("/tmp/plume-util/", "/tmp/plume-util"),
            ("/tmp/plume-util", "/tmp/plume-util/"),
            ("./plume-util", "plume-util"),
            ("plume-util", "./plume-util"),
            ("D:\\tmp\\plume-util", "D:\\tmp\\plume-util"),
            ("'D:\\tmp\\plume-util'", "D:/tmp/plume-util"),
            ("D:/tmp/plume-util", "d:\\tmp\\plume-util"),
        ]:
            with self.subTest(directory=directory, at_directory=at_directory):
                log = (
                    "About to run: git clone https://github.com/plume-lib/plume-util.git"
                    f" {directory}\n{at_directory} is at {commit}\n"
                )
                self.assertEqual(
                    rerun_failed_ci.cloned_repositories(log),
                    [rerun_failed_ci.ClonedRepository("plume-lib/plume-util", None, commit)],
                )

    def test_no_clone(self) -> None:
        """A log that shows no clone shows no cloned repository."""
        self.assertEqual(rerun_failed_ci.cloned_repositories("HEAD is now at 1234567 Fix\n"), [])

    def test_clone_containing(self) -> None:
        """A file is in the clone into an absolute directory that contains it."""
        log = "\n".join(CLONE_LINES)
        for file, expected in [
            ("/tmp/plume-util/src/A.java", self.PLUME_UTIL),
            ("/tmp/plume-util/../plume-util/src/A.java", self.PLUME_UTIL),
            ("file:///tmp/plume-util/src/A.kt", self.PLUME_UTIL),
            ("/tmp/plume-util-2/src/A.java", None),
            ("/tmp/plume-util", None),
            # The directory of the clone of typetools/jdk, "../jdk", is relative.
            ("../jdk/src/A.java", None),
            ("/__w/checker-framework/jdk/src/A.java", None),
            ("src/A.java", None),
        ]:
            with self.subTest(file=file):
                self.assertEqual(rerun_failed_ci.clone_containing(log, file), expected)
        # The last clone into a directory is the one that holds the file.
        fork = (
            "git-clone-related: About to run: git clone -q -b master -q --single-branch"
            " --depth 1 https://github.com/mernst/plume-util.git /tmp/plume-util"
        )
        self.assertEqual(
            rerun_failed_ci.clone_containing(
                "\n".join([*CLONE_LINES, fork]), "/tmp/plume-util/src/A.java"
            ),
            rerun_failed_ci.ClonedRepository("mernst/plume-util", "master", None),
        )

    def test_clone_containing_windows(self) -> None:
        """A Windows file name can use either separator and either case of drive letter."""
        repository = rerun_failed_ci.ClonedRepository("plume-lib/plume-util", None, None)
        for directory in ["D:/tmp/plume-util", "D:\\tmp\\plume-util", "'d:\\tmp\\plume-util'"]:
            log = f"+ git clone https://github.com/plume-lib/plume-util.git {directory}"
            for file, expected in [
                ("D:/tmp/plume-util/src/A.java", repository),
                ("D:\\tmp\\plume-util\\src\\A.java", repository),
                ("d:\\tmp\\plume-util/src/A.java", repository),
                ("file:///D:/tmp/plume-util/src/A.kt", repository),
                ("D:/tmp/plume-util-2/src/A.java", None),
                ("C:/tmp/plume-util/src/A.java", None),
                ("tmp\\plume-util\\src\\A.java", None),
            ]:
                with self.subTest(directory=directory, file=file):
                    self.assertEqual(rerun_failed_ci.clone_containing(log, file), expected)

    def test_clone_containing_posix_backslash(self) -> None:
        """In an absolute POSIX file name, a backslash does not separate directories."""
        repository = rerun_failed_ci.ClonedRepository("plume-lib/plume-util", None, None)
        for directory, file, expected in [
            ("'/tmp/deps\\old'", "/tmp/deps\\old/src/A.java", repository),
            ("'/tmp/deps\\old'", "file:///tmp/deps\\old/src/A.java", repository),
            ("'/tmp/deps\\old'", "/tmp/deps/old/src/A.java", None),
            ("/tmp/deps", "/tmp/deps\\old/src/A.java", None),
            ("/__w/repo/repo/deps", "/__w/repo/repo/deps\\old/src/A.java", None),
        ]:
            with self.subTest(directory=directory, file=file):
                log = f"+ git clone https://github.com/plume-lib/plume-util.git {directory}"
                self.assertEqual(rerun_failed_ci.clone_containing(log, file), expected)

    def test_clone_containing_workspace(self) -> None:
        """A file is in a clone within the workspace, but not in a clone that is the workspace."""
        jdk = rerun_failed_ci.ClonedRepository("typetools/jdk", None, None)
        for workspace in [
            "/__w/1/s",
            "/home/vsts/work/1/s",
            "/__w/repo/repo",
            "/home/runner/work/repo/repo",
            "/root/project",
            "D:/a/repo/repo",
        ]:
            parent, name = posixpath.split(workspace)
            log = (
                f"+ git clone https://github.com/org/repo.git {workspace}\n"
                f"+ git clone https://github.com/typetools/jdk.git {workspace}/jdk"
            )
            for file, expected in [
                # The names that compiler_error yields, without the workspace.
                ("jdk/src/A.java", jdk),
                ("src/A.java", None),
                ("jdk-2/src/A.java", None),
                ("../jdk/src/A.java", None),
                (f"{workspace}/jdk/src/A.java", jdk),
                (f"{parent}/x/../{name}/jdk/A.java", jdk),
                (f"{workspace}/src/A.java", None),
            ]:
                with self.subTest(workspace=workspace, file=file):
                    self.assertEqual(rerun_failed_ci.clone_containing(log, file), expected)


class ClonedRerunTest(RerunTestCase):
    """Tests for the lines that name the repositories that a failed job cloned."""

    URL = "https://github.com/org/repo/actions/runs/100"

    def serve(self, whole_log: list[str]) -> None:
        """Serve GitHub Actions run 100, whose job 101, named a, did not fail transiently.

        Args:
            whole_log: the lines of the whole log of job 101, without times.
        """
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Test failed")
        s.gh["repos/org/repo/actions/jobs/101/logs"] = "\ufeff" + "".join(
            f"2026-12-12T13:36:00.4940402Z {line}\r\n" for line in whole_log
        )

    def serve_main_runs(self, *runs: tuple[int, str, str, str | None]) -> None:
        """Serve the latest completed runs of workflow 7 on main, each with one job.

        Args:
            runs: for each run, latest first, its id, its event, the name of its job,
                and the job's conclusion.
        """
        s = self.server
        s.gh[COMPLETED_MAIN_RUNS] = {
            "workflow_runs": [
                {
                    "id": run,
                    "event": event,
                    "head_repository": {"full_name": "org/repo"},
                    "head_sha": f"{run:x}" * 40,
                    "created_at": "2026-12-11T10:00:00Z",
                }
                for run, event, _, _ in runs
            ]
        }
        for run, _, job, conclusion in runs:
            if run == 100:
                # Run 100 is the run that is examined, which serve serves.
                continue
            s.gh[f"repos/org/repo/actions/runs/{run}/jobs?filter=latest&per_page=100"] = [
                {
                    "jobs": [
                        {
                            "id": run * 10,
                            "name": job,
                            "status": "completed",
                            "conclusion": conclusion,
                        }
                    ]
                }
            ]

    def test_cloned(self) -> None:
        """A job that cloned other repositories names them, and the job's result on main."""
        self.serve(CLONE_LINES)
        self.serve_main_runs(
            (300, "push", "a", None),
            (200, "push", "other", "failure"),
            (100, "push", "a", "failure"),
            (190, "pull_request", "a", "failure"),
            (180, "push", "a", "success"),
        )
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    on main, the latest a succeeded (commit b4b4b4b4b, 2026-12-11)\n"
            "    cloned: plume-lib/plume-util at 31627429c, typetools/jdk (branch master)\n",
            output,
        )
        self.serve_main_runs((150, "schedule", "a", "timed_out"))
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    on main, the latest a failed in a different way (commit 969696969, 2026-12-11)\n",
            output,
        )

    def test_missing_snapshot(self) -> None:
        """A job that needs a snapshot says that it is missing, and is rerun once it exists."""
        self.serve([])
        self.server.gha_job(101, PLUME_UTIL_NOT_FOUND)
        self.assertIn(f"\n{PLUME_UTIL_MISSING}\n", self.assert_reruns([], self.URL))
        self.server.urls[PLUME_UTIL_METADATA] = ""
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.URL)
        self.assertIn(f"{PLUME_UTIL_METADATA} exists now.", output)
        self.assertNotIn(PLUME_UTIL_MISSING, output)

    def test_cloned_escape_sequences(self) -> None:
        """A clone's description omits the terminal escape sequences in the job's log."""
        self.serve(
            [
                (
                    "\x1b[1mgit-clone-related: About to run: git clone -q -b master"
                    " 'https://github.com/plume-lib/\x1b[2Jplume-util.git' /tmp/plume-util\x1b[0m"
                ),
                "git-clone-related: /tmp/plume-util is at 31627429c774f4c0e13c20c10a5535f8635096d1",
            ]
        )
        output = self.assert_reruns([], self.URL)
        self.assertIn("    cloned: plume-lib/plume-util at 31627429c\n", output)
        self.assertNotIn("\x1b", output)

    def test_error_in_clone(self) -> None:
        """A job whose error is in a file of a cloned repository says so."""
        self.serve(CLONE_LINES)
        self.server.gha_job(
            101, "/tmp/plume-util/src/A.java:69: error: [purity.incorrect] m may side-effect f"
        )
        output = self.assert_reruns([], self.URL)
        self.assertIn(
            "    cloned: plume-lib/plume-util at 31627429c, typetools/jdk (branch master)\n"
            "    error is in a file of plume-lib/plume-util at 31627429c, which the job"
            " cloned\n",
            output,
        )
        self.server.gha_job(101, "src/A.java:69: error: cannot find symbol")
        output = self.assert_reruns([], self.URL)
        self.assertIn("    cloned: ", output)
        self.assertNotIn("error is in a file of", output)

    def test_no_main_result(self) -> None:
        """A job that cloned other repositories but has no result on main says nothing more."""
        self.serve(CLONE_LINES)
        output = self.assert_reruns([], self.URL)
        self.assertTrue(
            output.endswith(
                "    cloned: plume-lib/plume-util at 31627429c, typetools/jdk (branch master)\n"
            ),
            output,
        )
        self.assertNotIn("on main", output)
        self.serve_main_runs((200, "push", "other", "failure"))
        output = self.assert_reruns([], self.URL)
        self.assertNotIn("on main", output)

    def test_not_cloned(self) -> None:
        """A job that cloned no other repository names none."""
        self.serve(["Test failed"])
        output = self.assert_reruns([], self.URL)
        self.assertNotIn("cloned:", output)
        # The whole log cannot be read.
        del self.server.gh["repos/org/repo/actions/jobs/101/logs"]
        output = self.assert_reruns([], self.URL)
        self.assertNotIn("cloned:", output)

    def test_transient(self) -> None:
        """A job that failed transiently is not examined for clones."""
        self.serve(CLONE_LINES)
        self.server.gha_job(101, "Connection reset by peer")
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], self.URL)
        self.assertNotIn("cloned:", output)
        self.assertNotIn("repos/org/repo/actions/jobs/101/logs", self.server.gh_requests)

    def test_circleci(self) -> None:
        """A CircleCI job whose failed step cloned other repositories names them."""
        s = self.server
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed")])
        s.circleci_job(41, "\n".join([*CLONE_LINES, "Test failed"]))
        s.gh["repos/org/repo"] = {"default_branch": "main"}
        s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"] = {"items": []}
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}")
        self.assertIn(
            "  job41: not transient\n"
            "    cloned: plume-lib/plume-util at 31627429c, typetools/jdk (branch master)\n",
            output,
        )


class CloneBehindTest(RerunTestCase):
    """Tests for the line that says how many upstream commits a clone lacks."""

    COMMIT = "6ddee177d64fc8967bef1ecb8ca5809a3d68ecd2"
    CLONE = rerun_failed_ci.ClonedRepository("mernst/jdk", "feature", COMMIT, "typetools/jdk")
    LINE = "mernst/jdk at 6ddee177d lacks 2 commits of typetools/jdk's default branch, master"

    def setUp(self) -> None:
        """Serve an upstream repository."""
        super().setUp()
        self.serve_behind("typetools/jdk", 2)

    def serve_behind(self, upstream: str, behind: int) -> None:
        """Serve an upstream repository and the comparison of COMMIT with its default branch.

        Args:
            upstream: the GitHub slug of the upstream repository, such as "typetools/jdk".
            behind: the number of commits that COMMIT lacks.
        """
        s = self.server
        s.gh[f"repos/{upstream}"] = {"default_branch": "master"}
        s.gh[f"repos/{upstream}/compare/master...{self.COMMIT}?per_page=1"] = {"behind_by": behind}

    def test_behind(self) -> None:
        """The line counts the commits of the upstream repository's default branch."""
        for behind, expected in [
            (2, self.LINE),
            (1, self.LINE.replace("2 commits", "1 commit")),
            (0, None),
        ]:
            with self.subTest(behind=behind):
                clear_caches()
                self.serve_behind("typetools/jdk", behind)
                self.assertEqual(rerun_failed_ci.clone_behind_line(self.CLONE), expected)

    def test_upstream(self) -> None:
        """A clone is compared with the upstream repository that the job's log names."""
        self.serve_behind("eisop/jdk", 2)
        self.serve_behind("plume-lib/plume-util", 2)
        for repository, upstream in [
            # GitHub says that the parent of mernst/jdk is typetools/jdk.
            ("mernst/jdk", "eisop/jdk"),
            # A branch of an upstream repository that is not a fork.
            ("plume-lib/plume-util", "plume-lib/plume-util"),
            # A branch of an upstream repository that is itself a fork, of openjdk/jdk.
            ("typetools/jdk", "typetools/jdk"),
        ]:
            with self.subTest(repository=repository, upstream=upstream):
                clone = self.CLONE._replace(repository=repository, upstream=upstream)
                self.assertEqual(
                    rerun_failed_ci.clone_behind_line(clone),
                    f"{repository} at 6ddee177d lacks 2 commits of {upstream}'s default"
                    " branch, master",
                )

    def test_default_branches(self) -> None:
        """A fork's default branch can be behind, but the upstream repository's cannot."""
        clone = self.CLONE._replace(branch="master")
        self.assertEqual(rerun_failed_ci.clone_behind_line(clone), self.LINE)
        self.assertIsNone(
            rerun_failed_ci.clone_behind_line(clone._replace(repository="typetools/jdk"))
        )

    def test_not_compared(self) -> None:
        """No request is made for a clone whose commit or upstream repository is unknown."""
        for clone in [self.CLONE._replace(commit=None), self.CLONE._replace(upstream=None)]:
            with self.subTest(clone=clone):
                self.assertIsNone(rerun_failed_ci.clone_behind_line(clone))
        self.assertEqual(self.server.gh_requests, [])

    def test_report(self) -> None:
        """The report of a failed job has the line, or says why it lacks the line."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Test failed")
        command = (
            "git-clone-related: About to run: git clone -q -b feature --depth 1"
            " https://github.com/mernst/jdk.git ../jdk\n"
        )
        upstream = (
            "git-clone-related: upstream repository of ../jdk is"
            " https://github.com/typetools/jdk.git\n"
        )
        commit = f"git-clone-related: ../jdk is at {self.COMMIT}\n"
        log = "repos/org/repo/actions/jobs/101/logs"
        cloned = "    cloned: mernst/jdk at 6ddee177d\n"
        url = "https://github.com/org/repo/actions/runs/100"
        # An old version of git-clone-related does not report the upstream repository.
        s.gh[log] = command + commit
        output = self.assert_reruns([], url)
        self.assertIn(cloned, output)
        self.assertNotIn("lacks", output)
        s.gh[log] = command + upstream + commit
        self.assertIn(f"{cloned}    {self.LINE}\n", self.assert_reruns([], url))
        del s.gh["repos/typetools/jdk"]
        self.assertIn(
            f"{cloned}    cannot compare mernst/jdk at 6ddee177d with its upstream repository:",
            self.assert_reruns([], url),
        )


class OtherJdksTest(RerunTestCase):
    """Tests for the line that names the jobs for other JDKs that succeeded."""

    LINE = "    jobs for other JDKs that succeeded: test_jdk11, test_jdk25\n"

    def test_other_jdks_line(self) -> None:
        """other_jdks_line names each job that differs from the failed job only in its JDK."""
        for job, succeeded, expected in [
            # The jobs are in increasing order of their JDK versions.
            ("t_jdk17", ["t_jdk25", "t_jdk8", "t_jdk11"], "t_jdk8, t_jdk11, t_jdk25"),
            # The version need not end the name, and its prefix can be written in other ways.
            ("t_jdk8_part1", ["t_jdk25_part1", "t_jdk25_part2"], "t_jdk25_part1"),
            ("test (Java 8, macos)", ["test (Java 21, macos)"], "test (Java 21, macos)"),
            ("test-java-8", ["test-java-21"], "test-java-21"),
            # Another job for the same JDK, or for another JDK, is a different job.
            ("t_jdk8", ["misc", "u_jdk8", "u_jdk25"], None),
            # A number that is not a JDK's version distinguishes different jobs.
            ("part1", ["part2"], None),
            # A name that contains no JDK version does not tell which JDK the job uses.
            ("t_jdk", ["t_jdk8"], None),
            ("t_jdk8", ["t_jdk", "t_jdk11"], "t_jdk11"),
            ("t_jdk8", [], None),
        ]:
            with self.subTest(job=job, succeeded=succeeded):
                self.assertEqual(
                    rerun_failed_ci.other_jdks_line(job, succeeded),
                    expected and f"jobs for other JDKs that succeeded: {expected}",
                )

    def test_azure(self) -> None:
        """The line follows that of a failed Azure Pipelines job."""
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.azure_timeline(
            500,
            ("s1", 1, "test_jdk25", "succeeded", ""),
            ("s1", 1, "test_jdk8", "failed", "Test failed"),
            ("s1", 1, "test_jdk11", "succeededWithIssues", ""),
            ("s1", 1, "test_jdk17", "skipped", ""),
            ("s1", 1, "misc", "succeeded", ""),
        )
        output = self.assert_reruns([], "https://dev.azure.com/org/proj/_build/results?buildId=500")
        self.assertIn(f"  test_jdk8: not transient\n{self.LINE}", output)

    def test_circleci(self) -> None:
        """The line follows that of a failed CircleCI job."""
        s = self.server
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(
            4, [(41, "success"), (42, "failed"), (43, "success"), (44, "not_run"), (45, "success")]
        )
        names = ["test_jdk25", "test_jdk8", "test_jdk11", "test_jdk17", "misc"]
        for job, name in zip(
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(4)}/job"]["items"], names, strict=True
        ):
            job["name"] = name
        s.circleci_job(42, "Test failed")
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}")
        self.assertIn(f"  test_jdk8: not transient\n{self.LINE}", output)

    def test_github_actions(self) -> None:
        """The line follows that of a failed GitHub Actions job."""
        s = self.server
        s.gha_run(
            "completed",
            "failure",
            [
                (101, "test_jdk25", "success"),
                (102, "test_jdk8", "failure"),
                (103, "test_jdk11", "success"),
                (104, "test_jdk17", "skipped"),
                (105, "misc", "success"),
            ],
        )
        s.gha_job(102, "Test failed")
        output = self.assert_reruns([], ClonedRerunTest.URL)
        self.assertIn(f"  test_jdk8: not transient\n{self.LINE}", output)


class DefaultBranchTest(RerunTestCase):
    """Tests for the line that compares a failure to the job's results on the default branch.

    Each test examines a job of an Azure Pipelines build, a job of a CircleCI workflow, and a
    job of a GitHub Actions workflow run that fail with the same error.
    """

    ERROR = "src/A.java:12: error: cannot find symbol"
    SAME_WAY = "    on main, the latest {job} failed the same way (commit 101010101, 2026-12-20)\n"

    def setUp(self) -> None:
        """Serve build 500, workflow 4, and workflow run 100, in each of which a job failed."""
        super().setUp()
        self.serve_failure(self.ERROR)

    def serve_failure(self, log: str) -> None:
        """Serve build 500, workflow 4, and workflow run 100, each with one job, which failed.

        Args:
            log: the log of each job.
        """
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.urls[f"{AZURE}/500"].update(
            {
                "id": 500,
                "definition": {"id": 3, "name": "pipeline"},
                "repository": {"id": "org/repo", "type": "GitHub"},
            }
        )
        s.azure_timeline(500, ("s1", 1, "a", "failed", log))
        s.circleci_workflow(4, "failed")
        s.circleci_jobs(4, [(41, "failed")])
        s.circleci_job(41, log)
        s.gha_run("completed", "failure", [(101, "g", "failure")])
        s.gha_job(101, log)

    def serve_main(self, *results: tuple[str, str]) -> None:
        """Serve the latest builds, pipelines, and workflow runs of main, each with one job.

        The first is of commit 101010..., created on 2026-12-20, the second is of commit
        111111..., created on 2026-12-19, and so on.  Build 500, the pipeline of workflow
        4, and workflow run 100, which are examined, precede them.

        Args:
            results: for each build, latest first, the result of its job, "failed",
                "succeeded", "canceled", or "timedout", and the job's log.
        """
        s = self.server
        builds: list[dict[str, Any]] = [{"id": 500}]
        pipelines: list[dict[str, Any]] = [{"id": "pipe-4"}]
        runs: list[dict[str, Any]] = [{"id": 100}]
        conclusions = {"succeeded": "success", "canceled": "cancelled", "timedout": "timed_out"}
        for i, (result, log) in enumerate(results):
            n = 10 + i
            commit = str(n) * 20
            created = f"2026-12-{20 - i}T10:00:00Z"
            builds.append(
                {"id": n, "result": result, "sourceVersion": commit, "queueTime": created}
            )
            s.azure_timeline(n, ("s1", 1, "a", result, log))
            pipelines.append(
                {"id": f"pipe-{n}", "vcs": {"revision": commit}, "created_at": created}
            )
            s.circleci_workflow(n, "failed")
            s.circleci_jobs(n, [(n * 10, "success" if result == "succeeded" else result)])
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(n)}/job"]["items"][0]["name"] = "job41"
            s.circleci_job(n * 10, log)
            runs.append(
                {
                    "id": n,
                    "event": "push",
                    "head_repository": {"full_name": "org/repo"},
                    "head_sha": commit,
                    "created_at": created,
                    "conclusion": conclusions.get(result, "failure"),
                }
            )
            s.gh[f"repos/org/repo/actions/runs/{n}/jobs?filter=latest&per_page=100"] = [
                {
                    "jobs": [
                        {
                            "id": n * 100,
                            "name": "g",
                            "status": "completed",
                            "conclusion": conclusions.get(result, "failure"),
                        }
                    ]
                }
            ]
            s.gha_job(n * 100, log)
        s.gh[COMPLETED_MAIN_RUNS] = {"workflow_runs": runs}
        s.urls[AZURE] = {"value": builds}
        s.urls[f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"] = {"items": pipelines}

    def outputs(self) -> dict[str, str]:
        """Examine build 500, workflow 4, and workflow run 100, without rerunning any of them.

        Returns:
            A map from the name of the failed job of each to the output about it.
        """
        return {
            "a": self.assert_reruns(
                [], "https://dev.azure.com/org/proj/_build/results?buildId=500"
            ),
            "job41": self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}"),
            "g": self.assert_reruns([], ClonedRerunTest.URL),
        }

    def assert_line(self, line: str) -> None:
        """Check that the output about each failed job contains a line about main.

        Args:
            line: the line, in which "{job}" stands for the job's name.
        """
        for job, output in self.outputs().items():
            with self.subTest(job=job):
                self.assertIn(line.format(job=job), output)

    def test_same_failure(self) -> None:
        """A job that fails the same way on main says so."""
        self.serve_main(("failed", self.ERROR), ("succeeded", ""))
        self.assert_line(self.SAME_WAY)

    def test_different_failure(self) -> None:
        """A job that fails with another error on main says so."""
        self.serve_main(("failed", "src/B.java:7: error: ';' expected"), ("failed", self.ERROR))
        self.assert_line(
            "    on main, the latest {job} failed in a different way (commit 101010101,"
            " 2026-12-20)\n"
        )

    def test_no_excerpt(self) -> None:
        """If neither log shows an error, the two jobs only possibly failed the same way."""
        self.serve_failure("Test failed")
        self.serve_main(("failed", "Test failed"))
        self.assert_line(
            "    on main, the latest {job} failed, possibly in the same way (commit 101010101,"
            " 2026-12-20)\n"
        )

    def test_succeeded_after_same_failure(self) -> None:
        """If main succeeds now but its latest failure was the same, the line says both."""
        self.serve_main(("succeeded", ""), ("succeeded", ""), ("failed", self.ERROR))
        self.assert_line(
            "    on main, the latest {job} succeeded (commit 101010101, 2026-12-20), but it failed"
            " the same way at commit 121212121 (2026-12-18)\n"
        )

    def test_succeeded(self) -> None:
        """If main succeeds and its latest failure was different, the line mentions only success."""
        self.serve_main(
            ("succeeded", ""),
            ("failed", "src/B.java:7: error: ';' expected"),
            ("failed", self.ERROR),
        )
        self.assert_line("    on main, the latest {job} succeeded (commit 101010101, 2026-12-20)\n")

    def serve_not_run(self) -> None:
        """Serve workflow 4, whose job job40 failed, so that job job41 did not run."""
        self.server.circleci_jobs(4, [(40, "failed"), (41, "not_run", [40])])
        self.server.circleci_job(40, "src/C.java:3: error: ';' expected")

    def not_run_output(self) -> str:
        """Examine workflow 4, without rerunning it, and check that it names job41.

        Returns:
            The output that follows the line that says that job41 did not run.
        """
        output = self.assert_reruns([], f"https://app.circleci.com/workflow/{uuid(4)}")
        before, not_run_line, after = output.partition(
            "  Not run, because job40 did not succeed: job41\n"
        )
        self.assertTrue(not_run_line, output)
        self.assertNotIn("the latest job41", before)
        return after

    def test_not_run_fails_on_main(self) -> None:
        """A job that did not run, and whose latest result on main is a failure, is named."""
        line = "    on main, the latest job41 failed (commit {}, {})" + f"; error: {self.ERROR}\n"
        for results, commit, date in [
            ([("failed", self.ERROR), ("succeeded", "")], "101010101", "2026-12-20"),
            # A job on main that was cancelled, that did not run, or that failed transiently
            # is ignored.
            (
                [
                    ("canceled", ""),
                    ("not_run", ""),
                    ("failed", "Connection reset by peer"),
                    ("failed", self.ERROR),
                ],
                "131313131",
                "2026-12-17",
            ),
        ]:
            with self.subTest(results=results):
                self.serve_main(*results)
                self.serve_not_run()
                self.assertIn(line.format(commit, date), self.not_run_output())

    def test_not_run_times_out_on_main(self) -> None:
        """A job that did not run, and that ran longer than its time limit on main, is named."""
        self.serve_main(("timedout", ""))
        self.serve_not_run()
        self.assertIn(
            "    on main, the latest job41 timed out (commit 101010101, 2026-12-20)\n",
            self.not_run_output(),
        )

    def test_not_run_succeeds_on_main(self) -> None:
        """There is no line for a job that did not run, if its latest result is a success."""
        for results in ([("succeeded", ""), ("failed", self.ERROR)], [("canceled", "")], []):
            with self.subTest(results=results):
                self.serve_main(*results)
                self.serve_not_run()
                self.assertNotIn("the latest job41", self.not_run_output())

    def test_not_run_unreadable_on_main(self) -> None:
        """An unreadable log omits the error, and unreadable pipelines omit the line."""
        self.serve_main(("failed", self.ERROR))
        self.serve_not_run()
        del self.server.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/100"]
        self.assertIn(
            "    on main, the latest job41 failed (commit 101010101, 2026-12-20)\n",
            self.not_run_output(),
        )
        del self.server.urls[f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"]
        self.assertNotIn("the latest job41", self.not_run_output())

    def test_transient_or_cancelled_on_main(self) -> None:
        """A job on main that was cancelled or that failed transiently is ignored."""
        self.serve_main(
            ("canceled", ""), ("failed", "Connection reset by peer"), ("failed", self.ERROR)
        )
        self.assert_line("    on main, the latest {job} failed the same way (commit 121212121,")

    def test_line_numbers(self) -> None:
        """Two failures are the same even if the erroneous line has another line number."""
        for error, main_error in [
            (self.ERROR, "src/A.java:9: error: cannot find symbol"),
            ("a.c:3:5: error: unknown type name 'foo'", "a.c:10:7: error: unknown type name 'foo'"),
            ("e: src/A.kt: (3, 5): Unresolved reference: foo",
             "e: src/A.kt: (10, 7): Unresolved reference: foo"),
            ("[ERROR] /r/src/A.java:[12,5] cannot find symbol",
             "[ERROR] /r/src/A.java:[9,13] cannot find symbol"),
            ("bin/tool:12: error: Incompatible types", "bin/tool:9: error: Incompatible types"),
        ]:  # fmt: skip
            with self.subTest(error=error):
                self.serve_failure(error)
                self.serve_main(("failed", main_error))
                self.assert_line(self.SAME_WAY)

    def test_generic_gradle_message(self) -> None:
        """If the logs show only which Gradle task failed, the failures are possibly the same."""
        gradle = """
> Task :typecheck FAILED

FAILURE: Build failed with an exception.

* What went wrong:
Execution failed for task ':typecheck'.
> Process 'command 'make'' finished with non-zero exit value 2
"""
        self.serve_failure(f"Problem in A{gradle}")
        self.serve_main(("failed", f"Problem in B{gradle}"))
        for output in self.outputs().values():
            self.assertIn("not transient; Gradle task :typecheck failed: Process", output)
        self.assert_line(
            "    on main, the latest {job} failed, possibly in the same way (commit 101010101,"
            " 2026-12-20)\n"
        )

    def test_missing_artifact(self) -> None:
        """If Gradle did not find the same artifact, the failures are the same.

        The job builds two projects, each with one retry.  Gradle does not find a dependency
        of the first project, and then the build of the second project succeeds.
        """

        def log(artifact: str) -> str:
            """Return the log of a job for which Gradle did not find an artifact.

            Args:
                artifact: the artifact's coordinates, such as "org.example:a:1.0".

            Returns:
                The log.
            """
            failed_build = (
                "FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
                "Execution failed for task ':compileJava'.\n"
                "> Could not resolve all files for configuration ':compileClasspath'.\n"
                f"   > Could not find {artifact}.\n"
                "     Searched in the following locations:\n"
                "       - https://repo.example.org/a.pom\n\n* Try:\n> Run with --scan.\n"
            )
            return f"{failed_build}{failed_build}BUILD SUCCESSFUL in 27s\nFailing packages: first"

        self.serve_failure(log("org.example:a:1.0-SNAPSHOT"))
        self.serve_main(("failed", log("org.example:a:1.0-SNAPSHOT")))
        self.assert_line("  {job}: not transient; Gradle did not find org.example:a:1.0-SNAPSHOT\n")
        self.assert_line(self.SAME_WAY)
        self.serve_main(("failed", log("org.example:b:2.0")))
        self.assert_line(
            "    on main, the latest {job} failed in a different way (commit 101010101,"
        )

    def test_cancelled_on_main(self) -> None:
        """A cancelled build of main does not count toward the number of builds to search."""
        cancelled = [("canceled", "")] * 8
        self.serve_main(*cancelled, ("failed", self.ERROR))
        self.assert_line(
            "    on main, the latest {job} failed the same way (commit 181818181, 2026-12-12)\n"
        )
        # A cancelled build that follows a success does not count either.
        self.serve_main(("succeeded", ""), *cancelled, ("failed", self.ERROR))
        self.assert_line(
            "    on main, the latest {job} succeeded (commit 101010101, 2026-12-20), but it failed"
            " the same way at commit 191919191 (2026-12-11)\n"
        )

    def test_uncancelled_limit_on_main(self) -> None:
        """Only DEFAULT_BRANCH_RUNS builds of main that were not cancelled are searched."""
        self.assertEqual(rerun_failed_ci.DEFAULT_BRANCH_RUNS, 5)
        for successes, found in [(4, True), (5, False)]:
            with self.subTest(successes=successes):
                self.serve_main(
                    ("canceled", ""), *[("succeeded", "")] * successes, ("failed", self.ERROR)
                )
                for output in self.outputs().values():
                    self.assertIn("succeeded (commit 111111111, 2026-12-19)", output)
                    self.assertEqual("but it failed the same way" in output, found)

    def test_finished_before_cancellation_on_main(self) -> None:
        """A cancelled build of main counts toward the limit if the job finished in it."""
        self.assertEqual(rerun_failed_ci.DEFAULT_BRANCH_RUNS, 5)
        for successes, found in [(4, True), (5, False)]:
            with self.subTest(successes=successes):
                self.serve_main(*[("succeeded", "")] * successes, ("failed", self.ERROR))
                # The first element is the build or run that is being examined.
                for build in self.server.urls[AZURE]["value"][1 : successes + 1]:
                    build["result"] = "canceled"
                for run in self.server.gh[COMPLETED_MAIN_RUNS]["workflow_runs"][1 : successes + 1]:
                    run["conclusion"] = "cancelled"
                for job, output in self.outputs().items():
                    with self.subTest(job=job):
                        self.assertIn("succeeded (commit 101010101, 2026-12-20)", output)
                        self.assertEqual("but it failed the same way" in output, found)

    def test_circleci_second_page_of_main(self) -> None:
        """A pipeline that is not in the first page of CircleCI's response is found."""
        self.serve_main(("canceled", ""), ("failed", self.ERROR))
        s = self.server
        path = f"{CIRCLECI}/v2/project/gh/org/repo/pipeline"
        items = s.urls[path]["items"]
        s.urls[path] = {"items": items[:-1], "next_page_token": "page1"}
        s.urls[f"{path}#page1"] = {"items": items[-1:], "next_page_token": None}
        self.assertIn(
            "    on main, the latest job41 failed the same way (commit 111111111, 2026-12-19)\n",
            self.outputs()["job41"],
        )
        # The request for each page names the branch.
        pages = [r for r in s.http_requests if "/v2/project/gh/org/repo/pipeline?" in r]
        self.assertEqual(
            [r.partition("?")[2] for r in pages[-2:]],
            [
                "branch=main",
                "branch=main&page-token=page1",
            ],
        )

    def test_circleci_job_absent_on_main(self) -> None:
        """A pipeline of main that has no job of the same name counts toward the limit."""
        self.serve_main(*[("succeeded", "")] * 5, ("failed", self.ERROR))
        for n in range(10, 15):
            items = self.server.urls[f"{CIRCLECI}/v2/workflow/{uuid(n)}/job"]["items"]
            items[0]["name"] = "other"
        self.assertNotIn("on main", self.outputs()["job41"])

    def test_gha_timeout_on_main(self) -> None:
        """A job that ran longer than its time limit failed differently than one that did not."""
        self.serve_failure("Test failed")
        self.serve_main(("timedout", "Test failed"))
        self.assertIn(
            "    on main, the latest g failed in a different way (commit 101010101, 2026-12-20)\n",
            self.outputs()["g"],
        )

    def test_gha_cancelled_timeout_on_main(self) -> None:
        """A job on main that ran longer than its time limit failed, though GitHub cancels it."""
        s = self.server

        def serve_timeout_on_main() -> None:
            """Serve a job on main that timed out, preceded by one that succeeded."""
            self.serve_main(("canceled", ""), ("succeeded", ""))
            s.gha_job(1000, None, GHA_TIMEOUT)

        serve_timeout_on_main()
        self.assertIn(
            "    on main, the latest g failed in a different way (commit 101010101, 2026-12-20)\n",
            self.outputs()["g"],
        )
        # The examined job timed out too.
        s.gha_run("completed", "cancelled", [(101, "g", "cancelled")])
        s.gha_job(101, "", GHA_TIMEOUT)
        # gha_run replaced the runs of main.
        serve_timeout_on_main()
        self.assertIn(
            "    on main, the latest g failed, possibly in the same way (commit 101010101,"
            " 2026-12-20)\n",
            self.outputs()["g"],
        )
        # The annotations of the job on main cannot be read, so it might not have timed out.
        del s.gh["repos/org/repo/check-runs/1000/annotations?per_page=100"]
        self.assertIn(
            "    on main, the latest g succeeded (commit 111111111, 2026-12-19)\n",
            self.outputs()["g"],
        )

    def test_azure_timeout_on_main(self) -> None:
        """A job on main that ran longer than its time limit failed, though Azure cancels it."""

        def serve_timeout(build: int) -> None:
            """Make the job of `build` run longer than its time limit.

            Args:
                build: the id of a build whose timeline is served.
            """
            for r in self.server.urls[f"{AZURE}/{build}/timeline"]["records"]:
                if r["type"] == "Job":
                    r["issues"] = [
                        {
                            "type": "error",
                            "message": "The job running on agent Azure Pipelines 3 ran longer than"
                            " the maximum time of 60 minutes.",
                        }
                    ]

        self.serve_main(("canceled", ""), ("succeeded", ""))
        serve_timeout(10)
        self.assertIn(
            "    on main, the latest a failed in a different way (commit 101010101, 2026-12-20)\n",
            self.outputs()["a"],
        )
        # The examined job has no error that this command extracts, and it did not time out.
        self.serve_failure("Test failed")
        self.assertIn("on main, the latest a failed in a different way", self.outputs()["a"])
        # The examined job timed out too.
        self.server.azure_timeline(500, ("s1", 1, "a", "canceled", ""))
        serve_timeout(500)
        self.assertIn(
            "    on main, the latest a failed, possibly in the same way (commit 101010101,"
            " 2026-12-20)\n",
            self.outputs()["a"],
        )

    def test_circleci_timeout_on_main(self) -> None:
        """A job that ran longer than its time limit failed differently than one that did not."""
        self.serve_failure("Test failed")
        self.serve_main(("timedout", ""))
        self.assertIn(
            "    on main, the latest job41 failed in a different way (commit 101010101,"
            " 2026-12-20)\n",
            self.outputs()["job41"],
        )
        # The examined job timed out too.
        self.server.circleci_jobs(4, [(41, "timedout")])
        self.assertIn(
            "  job41: timed out, not transient\n"
            "    on main, the latest job41 failed, possibly in the same way (commit 101010101,"
            " 2026-12-20)\n",
            self.outputs()["job41"],
        )

    def test_unreadable_log_on_main(self) -> None:
        """A job on main whose log cannot be read failed."""
        self.serve_main(("failed", self.ERROR))
        del self.server.urls[f"{AZURE}/10/logs/1"]
        del self.server.urls["https://logs/out-100"]
        del self.server.gh_logs[1000]
        self.assert_line("    on main, the latest {job} failed (commit 101010101, 2026-12-20)\n")

    def test_azure_transient_with_unreadable_log_on_main(self) -> None:
        """A job on main is ignored if its errors are transient, even if its log is unreadable."""
        self.serve_main(("failed", ""), ("failed", self.ERROR))
        self.server.azure_timeline(
            10,
            ("s1", 1, "a", "failed", None),
            issue={
                "type": "error",
                "message": "We stopped hearing from agent Azure Pipelines 3. Verify the agent"
                " machine is running and has a healthy network connection.",
            },
        )
        self.assertIn(
            "    on main, the latest a failed the same way (commit 111111111,", self.outputs()["a"]
        )

    def test_unreadable_older_build(self) -> None:
        """If an older build of main cannot be read, the line gives the latest result."""
        self.serve_main(("succeeded", ""), ("failed", self.ERROR))
        del self.server.urls[f"{AZURE}/11/timeline"]
        del self.server.urls[f"{CIRCLECI}/v2/workflow/{uuid(11)}/job"]
        del self.server.gh["repos/org/repo/actions/runs/11/jobs?filter=latest&per_page=100"]
        self.assert_line("    on main, the latest {job} succeeded (commit 101010101, 2026-12-20)\n")

    # The commits that build 500 and workflow 4 built, and the head commit of run 100.
    AZURE_COMMIT = "a5" * 20
    CIRCLECI_COMMIT = "c4" * 20
    GHA_COMMIT = "6a" * 20

    def serve_fork_point(self, commit: str) -> None:
        """Serve the newest commit of main that each examined job's tested commit contains.

        Workflow run 100 tested a merge of GHA_COMMIT into that commit.

        Args:
            commit: the full hash of a commit of main.
        """
        s = self.server
        s.urls[f"{AZURE}/500"]["sourceVersion"] = self.AZURE_COMMIT
        s.urls[f"{CIRCLECI}/v1.1/project/github/org/repo/41"]["vcs_revision"] = self.CIRCLECI_COMMIT
        s.gh["repos/org/repo/actions/runs/100"]["head_sha"] = self.GHA_COMMIT
        s.gh["repos/org/repo/actions/jobs/101/logs"] = (
            "\ufeff2026-12-03T13:36:00.4940402Z HEAD is now at 1234567"
            f" Merge {self.GHA_COMMIT} into {commit}\r\n"
        )
        for tested in (self.AZURE_COMMIT, self.CIRCLECI_COMMIT, commit):
            s.gh[f"repos/org/repo/compare/main...{tested}?per_page=1"] = {
                "merge_base_commit": {"sha": commit}
            }

    FORK_POINT_LINE = (
        "    on main, {job} OUTCOME at commit 161616161 (2026-12-14), the newest commit of main"
        " that the tested commit contains\n"
    )

    def test_failure_at_fork_point(self) -> None:
        """A failure on main is reported even if many later builds of main succeeded."""
        self.serve_main(*[("succeeded", "")] * 6, ("failed", self.ERROR))
        self.serve_fork_point("16" * 20)
        self.assert_line(
            "    on main, the latest {job} succeeded (commit 101010101, 2026-12-20)\n"
            + self.FORK_POINT_LINE.replace("OUTCOME", "failed the same way")
        )

    def test_tested_merge(self) -> None:
        """Only the GitHub Actions job of a "pull_request" run has a line about the merge."""
        self.serve_main(("succeeded", ""))
        self.serve_fork_point("16" * 20)
        line = "    the job tested a merge of 6a6a6a6a6 into 161616161\n"
        self.assertEqual(sum(line in output for output in self.outputs().values()), 1)
        self.server.gh["repos/org/repo/actions/runs/100"]["event"] = "push"
        for output in self.outputs().values():
            self.assertNotIn("tested a merge", output)

    def test_success_at_fork_point(self) -> None:
        """A success at the fork point shows that a later commit made the job fail."""
        self.serve_main(*[("failed", self.ERROR)] * 6, ("succeeded", ""))
        self.serve_fork_point("16" * 20)
        self.assert_line(self.FORK_POINT_LINE.replace("OUTCOME", "succeeded"))

    def test_fork_point_already_reported(self) -> None:
        """There is no second line about a commit that the first line names."""
        self.serve_main(("succeeded", ""), ("failed", self.ERROR))
        for commit in ("10" * 20, "11" * 20):
            with self.subTest(commit=commit):
                self.serve_fork_point(commit)
                for output in self.outputs().values():
                    self.assertIn("at commit 111111111 (2026-12-19)\n", output)
                    self.assertNotIn("the newest commit of main", output)

    def test_fork_point_is_tested_commit(self) -> None:
        """There is no line about the fork point if the tested commit is on main."""
        self.serve_main(*[("succeeded", "")] * 6, ("failed", self.ERROR))
        self.serve_fork_point("16" * 20)
        s = self.server
        # A run for a "push" event tests its head commit, not a merge.
        s.gh["repos/org/repo/actions/runs/100"]["event"] = "push"
        for tested in (self.AZURE_COMMIT, self.CIRCLECI_COMMIT, self.GHA_COMMIT):
            s.gh[f"repos/org/repo/compare/main...{tested}?per_page=1"] = {
                "merge_base_commit": {"sha": tested}
            }
        for output in self.outputs().values():
            self.assertIn("on main, the latest", output)
            self.assertNotIn("the newest commit of main", output)

    def test_unknown_fork_point(self) -> None:
        """If GitHub cannot compare the commits, only the latest result is reported."""
        self.serve_main(("succeeded", ""))
        self.serve_fork_point("16" * 20)
        for tested in (self.AZURE_COMMIT, self.CIRCLECI_COMMIT, "16" * 20):
            del self.server.gh[f"repos/org/repo/compare/main...{tested}?per_page=1"]
        self.assert_line("    on main, the latest {job} succeeded (commit 101010101, 2026-12-20)\n")
        for output in self.outputs().values():
            self.assertNotIn("the newest commit of main", output)

    def test_no_result(self) -> None:
        """If main has no build other than the examined one, there is no line."""
        self.serve_main()
        for output in self.outputs().values():
            self.assertIn("not transient; error: src/A.java:12", output)
            self.assertNotIn("on main", output)
            self.assertNotIn("default branch", output)

    def test_unreadable(self) -> None:
        """If the builds of main cannot be read, a line says so."""
        del self.server.gh[COMPLETED_MAIN_RUNS]
        self.assert_line("    cannot read the job's results on the default branch: ")

    AZURE_URL = "https://dev.azure.com/org/proj/_build/results?buildId=500"
    CIRCLECI_URL = f"https://app.circleci.com/workflow/{uuid(4)}"

    def assert_status(self, status: int, *urls: str) -> str:
        """Check the exit status of rerun-failed-ci with the options of statuses 4 and 8.

        Args:
            status: the expected exit status.
            urls: the URLs of the builds to examine.

        Returns:
            The output.
        """
        return self.assert_reruns(
            [],
            "--only-if-all-transient",
            "--exit-4-if-not-transient",
            "--exit-8-if-default-branch-fails",
            *urls,
            status=status,
        )

    def test_status_8(self) -> None:
        """The status is 8 only if each job failed the same way as its latest run on main."""
        both = (self.AZURE_URL, self.CIRCLECI_URL)
        self.serve_main(("failed", self.ERROR))
        self.assert_status(8, *both)
        # Without the option, the status is 4.
        self.assert_reruns([], "--exit-4-if-not-transient", *both, status=4)
        # The option does not depend on --exit-4-if-not-transient.
        self.assert_reruns([], "--exit-8-if-default-branch-fails", *both, status=8)
        # One of the two jobs has another failure.
        self.server.circleci_job(41, "src/B.java:7: error: ';' expected")
        self.assert_status(8, self.AZURE_URL)
        self.assert_status(4, *both)

    def test_status_8_other_results(self) -> None:
        """The status is 4 if main has another failure, or the failure is not known to recur."""
        for results in [
            [],
            [("failed", "src/B.java:7: error: ';' expected")],
            [("succeeded", ""), ("failed", self.ERROR)],
        ]:
            with self.subTest(results=results):
                self.serve_main(*results)
                self.assert_status(4, self.AZURE_URL)
                self.assert_status(4, self.CIRCLECI_URL)
        # The logs show no specific cause.
        self.serve_failure("Test failed")
        self.serve_main(("failed", "Test failed"))
        self.assert_status(4, self.AZURE_URL)

    def test_status_8_transient(self) -> None:
        """The status is not 8 if every job failed transiently."""
        self.serve_failure("Connection reset by peer")
        self.server.azure_timeline(500, ("s1", 3, "a", "failed", "Connection reset by peer"))
        self.assert_status(0, self.AZURE_URL)

    def test_status_8_unexamined(self) -> None:
        """The status is 4 if some build cannot be examined or failed without a failed job."""
        self.serve_main(("failed", self.ERROR))
        self.server.circleci_jobs(4, [])
        for status in ["failed", "unauthorized"]:
            with self.subTest(status=status):
                self.server.circleci_workflow(4, status)
                self.assert_status(4, self.AZURE_URL, self.CIRCLECI_URL)
        self.server.circleci_workflow(4, "failed")
        self.server.circleci_jobs(4, [(41, "failed")])
        del self.server.urls["https://logs/out-41"]
        self.assert_status(4, self.AZURE_URL, self.CIRCLECI_URL)

    def test_status_8_recurring(self) -> None:
        """The status is 4 if a job at the limit failed in the same way in each run."""
        reset = "Connection reset by peer"
        self.serve_main(("failed", self.ERROR))
        for stage in ["s1", "s2"]:
            for earlier_log, status in [(reset, 4), ("Read timed out", 8)]:
                with self.subTest(stage=stage, earlier_log=earlier_log):
                    self.server.azure_timeline(
                        500, ("s1", 3, "a", "failed", self.ERROR), (stage, 3, "b", "failed", reset)
                    )
                    records = self.server.urls[f"{AZURE}/500/timeline"]["records"]
                    job = next(r for r in records if r["id"] == "b")
                    job["previousAttempts"] = [{"attempt": 2, "timelineId": "t2", "recordId": "b2"}]
                    self.server.urls[f"{AZURE}/500/timeline/t2"] = {
                        "records": [
                            {"id": "b2", "type": "Job", "name": "b", "result": "failed"},
                            {
                                "id": "task-b2",
                                "parentId": "b2",
                                "type": "Task",
                                "result": "failed",
                                "log": {"id": 52},
                            },
                        ]
                    }
                    self.server.urls[f"{AZURE}/500/logs/52"] = earlier_log
                    output = self.assert_status(status, self.AZURE_URL)
                    self.assertIn("  Runs of b:\n", output)

    def test_status_8_not_transient_at_limit(self) -> None:
        """The status is 4 if a job at the limit failed non-transiently in each counted run."""
        self.serve_main(("failed", self.ERROR))
        error = "src/B.java:7: error: ';' expected"
        for earlier_logs, status, conclusion in [
            ([error, error, error], 4, "so b probably needs a fix."),
            ([error, error, self.ERROR], 4, "so b might be flaky or might need a fix."),
            ([error, error, "Read timed out"], 8, "so b is probably flaky."),
        ]:
            with self.subTest(earlier_logs=earlier_logs):
                self.server.azure_timeline(
                    500,
                    ("s1", 1, "a", "failed", self.ERROR),
                    ("s2", 4, "b", "failed", ""),
                )
                records = self.server.urls[f"{AZURE}/500/timeline"]["records"]
                job = next(r for r in records if r["id"] == "b")
                job["issues"] = [
                    {"type": "error", "message": "We stopped hearing from agent Azure Pipelines 3."}
                ]
                job["previousAttempts"] = [
                    {"attempt": i, "timelineId": f"t{i}", "recordId": f"b{i}"} for i in (1, 2, 3)
                ]
                for i, log in enumerate(earlier_logs, start=1):
                    self.server.urls[f"{AZURE}/500/timeline/t{i}"] = {
                        "records": [
                            {"id": f"b{i}", "type": "Job", "name": "b", "result": "failed"},
                            {
                                "id": f"task-b{i}",
                                "parentId": f"b{i}",
                                "type": "Task",
                                "result": "failed",
                                "log": {"id": 50 + i},
                            },
                        ]
                    }
                    self.server.urls[f"{AZURE}/500/logs/{50 + i}"] = log
                output = self.assert_status(status, self.AZURE_URL)
                self.assertIn(conclusion, output)

    def serve_recurring(self, *jobs: tuple[str, int, str, str | None, str | None]) -> None:
        """Serve build 500, whose job b failed in the same way in its last two runs.

        Its job a failed as on main.

        Args:
            jobs: the other jobs of the build, as for FakeServer.azure_timeline.
        """
        reset = "Connection reset by peer"
        self.server.azure_timeline(
            500, ("s1", 3, "a", "failed", self.ERROR), ("s2", 3, "b", "failed", reset), *jobs
        )
        records = self.server.urls[f"{AZURE}/500/timeline"]["records"]
        job = next(r for r in records if r["id"] == "b")
        job["previousAttempts"] = [{"attempt": 2, "timelineId": "t2", "recordId": "b2"}]
        self.server.urls[f"{AZURE}/500/timeline/t2"] = {
            "records": [
                {
                    "id": "b2",
                    "type": "Job",
                    "name": "b",
                    "result": "failed",
                    "issues": [{"type": "error", "message": reset}],
                }
            ]
        }

    def test_status_8_recurring_not_rerunnable(self) -> None:
        """The status is 4 even if another reason prevents a rerun of a recurring failure."""
        self.serve_main(("failed", self.ERROR))
        for job in [("s2", 3, "c", "canceled", ""), ("s3", 1, "d", "failed", OUTAGE_LOG)]:
            with self.subTest(job=job):
                self.serve_recurring(job)
                output = self.assert_status(4, self.AZURE_URL)
                self.assertEqual(output.count("  Runs of b:\n"), 1)
        self.serve_recurring()
        self.server.urls[f"{AZURE}/500"].update({"status": "inProgress", "result": None})
        output = self.assert_status(4, self.AZURE_URL)
        self.assertEqual(output.count("  Runs of b:\n"), 1)

    def test_status_8_recurring_circleci(self) -> None:
        """The status is 4 if a job recurs in a workflow that is unfinished or had an outage."""
        s = self.server
        self.serve_main(("failed", self.ERROR))
        logs = {1: self.ERROR, 2: "Connection reset by peer", 3: OUTAGE_LOG}
        for status, last_job in [("failed", 2), ("running", 2), ("failed", 3)]:
            with self.subTest(status=status, last_job=last_job):
                s.circleci_workflow(4, status, [(3, "2026-01-01"), (4, "2026-01-02")])
                for workflow in (3, 4):
                    s.circleci_jobs(
                        workflow, [(workflow * 10 + n, "failed") for n in range(1, last_job + 1)]
                    )
                    items = s.urls[f"{CIRCLECI}/v2/workflow/{uuid(workflow)}/job"]["items"]
                    for n, item in enumerate(items, start=1):
                        item["name"] = f"job4{n}"
                        s.circleci_job(workflow * 10 + n, logs[n])
                output = self.assert_reruns(
                    [],
                    "--max-attempts=2",
                    "--exit-4-if-not-transient",
                    "--exit-8-if-default-branch-fails",
                    self.CIRCLECI_URL,
                    status=4,
                )
                self.assertIn("on main, the latest job41 failed the same way", output)
                self.assertEqual(output.count("  Runs of job42:\n"), 1)

    def test_status_8_unreadable_task(self) -> None:
        """The status is 4 if the log of a failed task of a transiently failed job is unread."""
        self.serve_main(("failed", self.ERROR))
        self.server.azure_timeline(
            500,
            ("s1", 1, "a", "failed", self.ERROR),
            ("s2", 1, "b", "failed", "Connection reset by peer"),
        )
        self.assert_status(8, self.AZURE_URL)
        self.server.urls[f"{AZURE}/500/timeline"]["records"].append(
            {"id": "b2", "parentId": "b", "type": "Task", "result": "failed", "log": {"id": 98}}
        )
        self.assert_status(4, self.AZURE_URL)

    def test_status_8_fork_point(self) -> None:
        """The status is 4 if the job succeeded at the newest commit of main that is tested."""
        for result, status in [
            (("succeeded", ""), 4),
            (("failed", self.ERROR), 8),
            (("failed", "src/B.java:7: error: ';' expected"), 8),
        ]:
            self.serve_main(*[("failed", self.ERROR)] * 6, result)
            self.serve_fork_point("16" * 20)
            for url in (self.AZURE_URL, self.CIRCLECI_URL, ClonedRerunTest.URL):
                with self.subTest(result=result, url=url):
                    output = self.assert_status(status, url)
                    self.assertIn("the newest commit of main", output)

    def test_status_8_in_progress(self) -> None:
        """The status can be 8 while a build is in progress; it covers only finished jobs."""
        self.serve_main(("failed", self.ERROR))
        self.server.azure_timeline(
            500, ("s1", 1, "a", "failed", self.ERROR), ("s2", 1, "b", None, None)
        )
        self.server.urls[f"{AZURE}/500"].update({"status": "inProgress", "result": None})
        self.assert_status(8, self.AZURE_URL)

    def test_status_8_and_stop_if_not_transient(self) -> None:
        """The option is refused with --stop-if-not-transient, which examines only some jobs."""
        with self.assertRaises(SystemExit) as caught:
            self.rerun(
                "--only-if-all-transient",
                "--stop-if-not-transient",
                "--exit-8-if-default-branch-fails",
                self.AZURE_URL,
            )
        self.assertEqual(caught.exception.code, 2)


class OnlyRunnersFailedTest(RerunTestCase):
    """Tests of --exit-9-if-only-runners-failed."""

    AZURE_URL = "https://dev.azure.com/org/proj/_build/results?buildId=500"
    CIRCLECI_URL = f"https://app.circleci.com/workflow/{uuid(1)}"
    GHA_URL = "https://github.com/org/repo/actions/runs/100"

    LOST = "We stopped hearing from agent Azure Pipelines 3."
    """The error that Azure Pipelines reports for a job whose runner failed."""

    NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"
    """The annotation of a GitHub Actions job whose runner failed."""

    RESET = "Connection reset by peer"
    """The log of a job that failed transiently, though its runner did not fail."""

    def setUp(self) -> None:
        """Serve a build of each CI service, in which the runner of the only failed job failed."""
        super().setUp()
        # Make --max-attempts limit all runs of a job, including a run whose runner failed,
        # so that a job reaches the limit in few runs.
        patcher = mock.patch.object(rerun_failed_ci, "RUNNER_FAILURE_LIMIT_MULTIPLE", 1)
        patcher.start()
        self.addCleanup(patcher.stop)
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.azure_timeline(500, ("s1", 1, "a", "failed", ""))
        self.lose_azure_agent()
        s.circleci_workflow(1, "failed")
        s.circleci_jobs(1, [(11, "infrastructure_fail")])
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, None, self.NOT_ACQUIRED)

    def lose_azure_agent(self) -> None:
        """Make the timeline of Azure Pipelines build 500 report that the runner of job a failed."""
        records = self.server.urls[f"{AZURE}/500/timeline"]["records"]
        job = next(r for r in records if r["id"] == "a")
        job["issues"] = [{"type": "error", "message": self.LOST}]

    def assert_status(self, status: int, *args: str) -> str:
        """Check the exit status of rerun-failed-ci when every job is at the limit on runs.

        Args:
            status: the expected exit status.
            args: the command-line arguments, other than --max-attempts,
                --only-if-all-transient, and --exit-9-if-only-runners-failed.

        Returns:
            The output.
        """
        return self.assert_reruns(
            [],
            "--max-attempts",
            "1",
            "--only-if-all-transient",
            "--exit-9-if-only-runners-failed",
            *args,
            status=status,
        )

    def test_only_runners(self) -> None:
        """The status is 9 if the runner of each failed job failed."""
        urls = (self.AZURE_URL, self.CIRCLECI_URL, self.GHA_URL)
        for url in urls:
            with self.subTest(url=url):
                self.assert_status(9, url)
        self.assert_status(9, *urls)
        # Without the option, the status is 0.
        self.assert_reruns([], "--max-attempts", "1", *urls)

    def test_rerun(self) -> None:
        """The status is 3 if --exit-3-if-reran is given and the job is rerun."""
        self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"],
            "--exit-3-if-reran",
            "--exit-9-if-only-runners-failed",
            self.GHA_URL,
            status=3,
        )

    def test_rerun_request_fails(self) -> None:
        """The status is 9 if the runner of each failed job failed and the rerun request fails."""
        refusal = subprocess.CalledProcessError(1, ["gh"], "", "HTTP 403: Resource not accessible")
        gha_rerun = ["gh", "run", "rerun"]

        def run(cmd: list[str]) -> str:
            """Refuse a request to rerun a GitHub Actions run; otherwise, act as FakeServer.run.

            Returns:
                The command's output.
            """
            if cmd[: len(gha_rerun)] == gha_rerun:
                raise refusal
            return self.server.run(cmd)

        with (
            mock.patch.object(ci_build, "azure_headers", return_value={}),
            mock.patch.object(ci_build, "circleci_headers", return_value={}),
            mock.patch.object(request_util, "run", run),
        ):
            for url, build in [
                (self.AZURE_URL, "Azure Pipelines build"),
                (self.CIRCLECI_URL, "CircleCI workflow"),
                (self.GHA_URL, "GitHub Actions workflow run"),
            ]:
                for options in [(), ("--only-if-all-transient",)]:
                    with self.subTest(url=url, options=options):
                        output = self.assert_reruns(
                            [], *options, "--exit-9-if-only-runners-failed", url, status=9
                        )
                        self.assertIn(f"cannot rerun {build}", output)
                        # Without the option, the status is 1.
                        self.assert_reruns([], *options, url, status=1)

    def test_cancelled_job_not_rerun(self) -> None:
        """The status is 9 if Azure Pipelines does not rerun a cancelled job."""
        s = self.server
        s.azure_timeline(500, ("s1", 1, "a", "failed", ""), ("s1", 1, "b", "canceled", None))
        self.lose_azure_agent()
        s.azure_reruns_cancelled = False
        output = self.rerun("--exit-9-if-only-runners-failed", self.AZURE_URL, status=9)
        self.assertIn("Azure Pipelines has not yet rerun the cancelled jobs", output)

    def test_other_transient_failure(self) -> None:
        """The status is 0 if some job failed transiently though its runner did not fail."""
        s = self.server
        s.azure_timeline(500, ("s1", 1, "a", "failed", ""), ("s2", 1, "b", "failed", self.RESET))
        self.lose_azure_agent()
        s.circleci_jobs(1, [(11, "infrastructure_fail"), (12, "failed")])
        s.circleci_job(12, self.RESET)
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "failure")])
        s.gha_job(102, self.RESET)
        for url in (self.AZURE_URL, self.CIRCLECI_URL, self.GHA_URL):
            with self.subTest(url=url):
                self.assert_status(0, url)

    def test_transient_failure_before_runner_failure(self) -> None:
        """The status is 9 even if the log shows another transient failure before the runner's."""
        self.server.azure_timeline(500, ("s1", 1, "a", "failed", self.RESET))
        self.lose_azure_agent()
        self.server.gha_job(101, self.RESET, self.NOT_ACQUIRED)
        for url in (self.AZURE_URL, self.GHA_URL):
            with self.subTest(url=url):
                self.assert_status(9, url)

    def test_message_in_log(self) -> None:
        """The status is 0 if only the job's own output says that a runner failed."""
        s = self.server
        quoted = f"AssertionError: '{self.LOST}' != ''"
        s.azure_timeline(500, ("s1", 1, "a", "failed", quoted))
        s.circleci_jobs(1, [(11, "failed")])
        s.circleci_job(11, quoted)
        s.gha_job(101, quoted, "Process completed with exit code 1.")
        for url in (self.AZURE_URL, self.CIRCLECI_URL, self.GHA_URL):
            with self.subTest(url=url):
                self.assert_status(0, url)

    def test_message_quoted_in_error(self) -> None:
        """The status is 0 if an error that a step created quotes a runner failure's message."""
        s = self.server
        quoted = f"AssertionError: '{self.LOST}' != ''"
        s.azure_timeline(
            500, ("s1", 1, "a", "failed", quoted), issue={"type": "error", "message": quoted}
        )
        s.gha_job(101, quoted, quoted)
        for url in (self.AZURE_URL, self.GHA_URL):
            with self.subTest(url=url):
                self.assert_status(0, url)

    def test_unreadable_annotations(self) -> None:
        """The status is 1 if annotations that might show a runner failure cannot be read."""
        self.server.gha_job(101, "##[error]The runner has received a shutdown signal.")
        del self.server.gh["repos/org/repo/check-runs/101/annotations?per_page=100"]
        output = self.assert_status(1, self.GHA_URL)
        self.assertIn(
            "cannot read the annotations of some run of GitHub Actions job a (101), which would"
            " show whether its runner failed",
            output,
        )

    def test_no_runner_failure(self) -> None:
        """The status is 0 if no job's runner failed."""
        self.server.gha_run("completed", "cancelled", [(101, "a", "cancelled")])
        self.server.gha_job(101, None, "The operation was canceled.")
        self.assert_status(0, self.GHA_URL)

    def test_real_failure(self) -> None:
        """A job that did not fail transiently prevents status 9."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "failure")])
        s.gha_job(102, "Test failed")
        self.assert_status(0, self.GHA_URL)
        self.assert_status(4, "--exit-4-if-not-transient", self.GHA_URL)

    def test_outage(self) -> None:
        """A job that a service outage made fail prevents status 9."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "failure")])
        s.gha_job(102, OUTAGE_LOG)
        self.assert_status(0, self.GHA_URL)

    def test_unexamined(self) -> None:
        """A build that failed though no job of it failed prevents status 9."""
        self.server.circleci_jobs(1, [])
        self.assert_status(0, self.GHA_URL, self.CIRCLECI_URL)

    def test_earlier_runs(self) -> None:
        """If the latest runner failed, only a failure that probably recurs prevents status 9."""
        s = self.server
        s.circleci_workflow(3, "failed", [(4, "2026-01-01"), (2, "2026-01-02"), (3, "2026-01-03")])
        for workflow, job, status in [
            (4, 41, "failed"),
            (2, 21, "failed"),
            (3, 31, "infrastructure_fail"),
        ]:
            s.circleci_jobs(workflow, [(job, status)])
            s.urls[f"{CIRCLECI}/v2/workflow/{uuid(workflow)}/job"]["items"][0]["name"] = "test"
        s.circleci_job(21, self.RESET)
        for earliest_log, status, conclusion in [
            (self.RESET, 0, "so the failure probably recurs on every run"),
            ("Read timed out", 9, "so test is probably flaky"),
        ]:
            with self.subTest(earliest_log=earliest_log):
                s.circleci_job(41, earliest_log)
                output = self.assert_reruns(
                    [],
                    "--exit-9-if-only-runners-failed",
                    f"https://app.circleci.com/workflow/{uuid(3)}",
                    status=status,
                )
                self.assertIn(conclusion, output)

    def test_one_job_at_limit(self) -> None:
        """The status is 9 even if only one of the jobs has been run the maximum number of times."""
        s = self.server
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "failure")])
        s.gha_job(102, None, self.NOT_ACQUIRED)
        s.gha_job(1, None, self.NOT_ACQUIRED)
        jobs_path = "repos/org/repo/actions/runs/100/jobs?filter={}&per_page=100"
        # Only the list of the jobs of every attempt contains the earlier run of job a.
        s.gh[jobs_path.format("all")] = [
            *s.gh[jobs_path.format("latest")],
            {"jobs": [{"id": 1, "name": "a", "conclusion": "failure", "run_attempt": 1}]},
        ]
        output = self.assert_reruns(
            [],
            "--max-attempts",
            "2",
            "--only-if-all-transient",
            "--exit-9-if-only-runners-failed",
            self.GHA_URL,
            status=9,
        )
        self.assertIn("Rerunning no job:  job a has already been run 2 times.", output)

    def test_jobs_that_did_not_fail_on_their_own(self) -> None:
        """A cancelled job and a job that did not run do not prevent status 9."""
        s = self.server
        s.azure_timeline(500, ("s1", 1, "a", "failed", ""), ("s1", 1, "b", "canceled", None))
        self.lose_azure_agent()
        s.circleci_jobs(1, [(11, "infrastructure_fail"), (12, "not_run", [11]), (13, "canceled")])
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "cancelled")])
        s.gha_job(102, None, "The operation was canceled.")
        for url in (self.AZURE_URL, self.CIRCLECI_URL, self.GHA_URL):
            with self.subTest(url=url):
                self.assert_status(9, url)

    def test_summary_job(self) -> None:
        """A job that failed only because other jobs failed does not prevent status 9."""
        s = self.server
        jobs = [
            {
                "id": job,
                "name": name,
                "conclusion": "failure",
                "started_at": f"2026-11-26T21:{minute}:02Z",
                "completed_at": f"2026-11-26T21:{minute}:05Z",
            }
            for job, name, minute in [(101, "a", 10), (103, "all_green", 11)]
        ]
        for which in ["latest", "all"]:
            s.gh[f"repos/org/repo/actions/runs/100/jobs?filter={which}&per_page=100"] = [
                {"jobs": jobs}
            ]
        exit_text = "Process completed with exit code 1."
        s.gha_job(103, f"##[error]{exit_text}", exit_text)
        output = self.assert_status(9, self.GHA_URL)
        self.assertIn("all_green: failed only because other jobs failed", output)


class BlockedTest(RerunTestCase):
    """Tests for a blocked pull request, whose jobs cancel-blocked-ci cancels."""

    URL = "https://github.com/org/repo/pull/6"

    def setUp(self) -> None:
        """Serve pull request 6, whose GitHub Actions job was cancelled."""
        super().setUp()
        s = self.server
        s.gha_run("completed", "cancelled", [(101, "a", "cancelled")])
        s.gha_job(101, None, "The operation was canceled.")
        s.pr_checks["6"] = [
            {"name": "a", "bucket": "cancel", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
        ]  # fmt: skip
        s.pr_urls["6"] = self.URL

    def test_blocked(self) -> None:
        """No job of a blocked pull request is rerun, but its jobs are examined."""
        self.server.blocked = {self.URL}
        output = self.assert_reruns([], "6")
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)
        self.assertIn(
            "Not rerunning the failed or cancelled jobs:  the pull request is blocked.", output
        )
        self.assert_reruns([], "--exit-5-if-blocked", "6", status=5)
        self.assert_reruns([], "--only-if-all-transient", "--exit-5-if-blocked", "6", status=5)

    def blocked_cancelled_run(self, *extra_jobs: dict[str, Any]) -> None:
        """Serve run 100 of blocked pull request 6, whose jobs cancel-blocked-ci cancelled.

        Jobs a (101) and b (103) were cancelled, and job all_green (102) started after
        the cancellation, and failed because the jobs that it needs were cancelled.  Each
        job has a check of the pull request.

        Args:
            extra_jobs: other jobs of the run, each a dict with keys such as "id",
                "name", and "conclusion".
        """
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "cancelled", [])
        jobs = [
            {
                "id": 101,
                "name": "a",
                "conclusion": "cancelled",
                "started_at": "2026-11-26T21:16:24Z",
                "completed_at": "2026-11-26T22:52:49Z",
            },
            {
                "id": 102,
                "name": "all_green",
                "conclusion": "failure",
                "started_at": "2026-11-26T22:52:50Z",
                "completed_at": "2026-11-26T22:52:53Z",
            },
            {
                "id": 103,
                "name": "b",
                "conclusion": "cancelled",
                "started_at": "2026-11-26T21:16:24Z",
                "completed_at": "2026-11-26T22:52:49Z",
            },
            *extra_jobs,
        ]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=latest&per_page=100"] = [{"jobs": jobs}]
        s.gh["repos/org/repo/actions/runs/100/jobs?filter=all&per_page=100"] = [{"jobs": jobs}]
        s.gh_logs.pop(101, None)
        s.gha_job(101, None, "The run was canceled by @someone.")
        s.gha_job(103, None, "The run was canceled by @someone.")
        s.gha_job(
            102,
            "##[error]Process completed with exit code 1.",
            "Process completed with exit code 1.",
        )
        s.pr_checks["6"] = [
            {
                "name": job["name"],
                "bucket": "cancel" if job["conclusion"] == "cancelled" else "fail",
                "link": f"https://github.com/org/repo/actions/runs/100/job/{job['id']}",
            }
            for job in jobs
        ]

    def test_blocked_cancellations_summarized(self) -> None:
        """One line summarizes the jobs of a blocked pull request that were cancelled."""
        self.blocked_cancelled_run()
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-5-if-blocked", "6", status=5
        )
        self.assertIn(
            "GitHub Actions workflow run CI: https://github.com/org/repo/actions/runs/100"
            " (commit abc)\n"
            "  Every failed or cancelled job (3 jobs) was cancelled or started after a"
            " cancellation, as when cancel-blocked-ci cancels the jobs of a blocked pull"
            " request.\n",
            output,
        )
        self.assertNotIn("a: cancelled", output)
        self.assertNotIn("all_green: transient", output)
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)
        # The jobs of a pull request that is not blocked are listed.
        self.server.blocked = set()
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], "6")
        self.assertIn("  a: cancelled\n", output)
        self.assertIn("  all_green: transient: started after the run was cancelled\n", output)
        self.assertNotIn("cancel-blocked-ci", output)

    def test_blocked_cancellations_with_real_failure(self) -> None:
        """A job of a blocked pull request that did not fail transiently is still listed."""
        self.blocked_cancelled_run(
            {
                "id": 104,
                "name": "c",
                "conclusion": "failure",
                "started_at": "2026-11-26T21:16:24Z",
                "completed_at": "2026-11-26T21:20:00Z",
            }
        )
        self.server.gha_job(104, "Test failed")
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-4-if-not-transient", "--exit-5-if-blocked",
            "6", status=4,
        )  # fmt: skip
        self.assertIn(
            "  c: not transient\n"
            "  Each of the 3 other failed or cancelled jobs was cancelled or started after a"
            " cancellation, as when cancel-blocked-ci cancels the jobs of a blocked pull"
            " request.\n",
            output,
        )
        self.assertNotIn("a: cancelled", output)
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)
        # With --stop-if-not-transient, the line summarizes the jobs examined before the stop.
        output = self.assert_reruns([], "--only-if-all-transient", "--stop-if-not-transient", "6")
        self.assertIn(
            "  c: not transient\n"
            "  Each of the 3 other failed or cancelled jobs was cancelled or started after a"
            " cancellation, as when cancel-blocked-ci cancels the jobs of a blocked pull"
            " request.\n"
            "Examining no more jobs:  c did not fail transiently.\n",
            output,
        )

    def test_blocked_cancellation_only(self) -> None:
        """The line for a single cancelled job of a blocked pull request says so."""
        self.server.blocked = {self.URL}
        output = self.assert_reruns([], "6")
        self.assertIn(
            "  The only failed or cancelled job was cancelled, as when cancel-blocked-ci"
            " cancels the jobs of a blocked pull request.\n",
            output,
        )
        self.assertNotIn("a: cancelled", output)

    def test_blocked_listed_cancellation(self) -> None:
        """Output says that a pull request is blocked even if it lists each cancelled job.

        The line of a job that the run's concurrency group cancelled is not omitted, so
        only the check in bucket "cancel" shows that the pull request might be blocked.
        """
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "cancelled", [(101, "a", "cancelled"), (104, "d", "failure")])
        s.gha_job(101, None, CONCURRENCY_CANCEL)
        s.gha_job(104, "Test failed")
        # No newer run replaces the run.
        s.gh[NEWER_RUNS] = [{"workflow_runs": []}]
        output = self.assert_reruns([], "--exit-4-if-not-transient", "6", status=4)
        self.assertIn("  a: cancelled", output)
        self.assertIn("  d: not transient", output)
        self.assertNotIn("as when cancel-blocked-ci cancels", output)
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)

    def test_blocked_cancellations_circleci(self) -> None:
        """One line summarizes the cancelled jobs of a blocked pull request's CircleCI workflow."""
        s = self.server
        s.blocked = {self.URL}
        s.circleci_workflow(3, "canceled")
        s.circleci_jobs(3, [(31, "success"), (32, "canceled"), (33, "canceled")])
        s.pr_checks["6"] = [
            {"name": "c", "bucket": "cancel", "link": f"https://app.circleci.com/workflow/{uuid(3)}"},
        ]  # fmt: skip
        output = self.assert_reruns([], "--exit-5-if-blocked", "6", status=5)
        self.assertIn(
            "  Every failed or cancelled job (2 jobs) was cancelled, as when cancel-blocked-ci"
            " cancels the jobs of a blocked pull request.\n",
            output,
        )
        self.assertNotIn("job32: cancelled", output)

    def test_blocked_cancellations_azure(self) -> None:
        """One line summarizes the cancelled jobs of a blocked pull request's Azure build."""
        s = self.server
        s.blocked = {self.URL}
        s.azure_build(500, "completed", "failed")
        s.azure_timeline(
            500, ("s1", 1, "a", "failed", "Test failed"), ("s2", 1, "b", "canceled", None)
        )
        # The build failed, so its check is in bucket "fail", though one of its jobs was
        # cancelled.
        s.pr_checks["6"] = [
            {"name": "p", "bucket": "fail", "link": "https://dev.azure.com/org/proj/_build/results?buildId=500"},
        ]  # fmt: skip
        output = self.assert_reruns([], "--exit-4-if-not-transient", "6", status=4)
        self.assertIn(
            "  a: not transient\n"
            "  One other failed or cancelled job was cancelled, as when cancel-blocked-ci"
            " cancels the jobs of a blocked pull request.\n",
            output,
        )
        self.assertNotIn("b: cancelled", output)
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)

    def test_blocked_case(self) -> None:
        """The URLs of blocked pull requests are compared without regard to case."""
        self.server.blocked = {self.URL}
        self.server.pr_urls["6"] = "https://github.com/Org/Repo/pull/6"
        self.assert_reruns([], "--exit-5-if-blocked", "6", status=5)

    def test_blocked_not_transient(self) -> None:
        """A job of a blocked pull request that did not fail transiently needs a fix."""
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, "Test failed")
        s.pr_checks["6"][0]["bucket"] = "fail"
        output = self.assert_reruns(
            [], "--exit-4-if-not-transient", "--exit-5-if-blocked", "6", status=4
        )
        self.assertIn("a: not transient", output)

    def test_blocked_not_determined(self) -> None:
        """Whether a pull request is blocked is not determined if no job would be rerun."""
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "failure", [(101, "a", "failure"), (102, "b", "failure")])
        s.gha_job(101, "Test failed")
        s.gha_job(102, "Read timed out")
        s.pr_checks["6"][0]["bucket"] = "fail"
        blocked_pr_numbers = rerun_failed_ci.blocked_pr_numbers
        assert isinstance(blocked_pr_numbers, mock.Mock)
        # With --only-if-all-transient, job b would not be rerun, because job a did not
        # fail transiently.
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-4-if-not-transient", "--exit-5-if-blocked",
            "6", status=4,
        )  # fmt: skip
        self.assertNotIn("blocked", output)
        blocked_pr_numbers.assert_not_called()
        # Without it, job b would be rerun, so the pull request is found to be blocked.
        output = self.assert_reruns([], "--exit-5-if-blocked", "6", status=5)
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)
        self.assertIn("Not rerunning job 102:  the pull request is blocked.", output)
        blocked_pr_numbers.assert_called_once()
        # With --only-if-all-transient, if every job is to be rerun, none is.
        s.gha_job(101, "Read timed out")
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-5-if-blocked", "6", status=5
        )
        self.assertIn(
            "Pull request 6 is blocked by an open prerequisite, so cancel-blocked-ci cancels"
            " its CI jobs; rerunning none of them.\n"
            "GitHub Actions workflow run CI: https://github.com/org/repo/actions/runs/100"
            " (commit abc)\n"
            "  Not rerunning the failed jobs:  the pull request is blocked.\n",
            output,
        )

    def test_blocked_not_transient_cancelled(self) -> None:
        """A blocked pull request with a cancelled job and a job that needs a fix is blocked."""
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "failure", [(101, "a", "cancelled"), (102, "b", "failure")])
        s.gha_job(102, "Test failed")
        s.pr_checks["6"].append(
            {"name": "b", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/102"}
        )  # fmt: skip
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-4-if-not-transient", "--exit-5-if-blocked",
            "6", status=4,
        )  # fmt: skip
        self.assertIn("Pull request 6 is blocked by an open prerequisite", output)
        self.assertIn("b: not transient", output)
        # No job was withheld only because the pull request is blocked.
        self.assert_reruns([], "--only-if-all-transient", "--exit-5-if-blocked", "6")

    def test_blocked_unsupported_service(self) -> None:
        """A blocked pull request with a check from an unsupported CI service is not status 5."""
        s = self.server
        s.blocked = {self.URL}
        s.pr_checks["6"].append(
            {"name": "other", "bucket": "fail", "link": "https://example.com/build/1"}
        )
        output = self.assert_reruns([], "--exit-5-if-blocked", "6")
        self.assertIn("other: skipping a check from an unsupported CI service", output)

    def test_blocked_run_failed_without_job(self) -> None:
        """A blocked pull request with a run that failed without a failed job is not status 5."""
        s = self.server
        s.blocked = {self.URL}
        s.circleci_workflow(1, "failed")
        s.circleci_jobs(1, [])
        link = f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(1)}"
        s.pr_checks["6"].append({"name": "build", "bucket": "fail", "link": link})
        self.assert_reruns([], "--exit-5-if-blocked", "6")

    def test_blocked_unreadable_log(self) -> None:
        """A blocked pull request with a job whose log cannot be read is not status 5."""
        s = self.server
        s.blocked = {self.URL}
        s.gha_run("completed", "failure", [(101, "a", "failure")])
        s.gha_job(101, None)
        s.pr_checks["6"][0]["bucket"] = "fail"
        output = self.assert_reruns(
            [], "--exit-4-if-not-transient", "--exit-5-if-blocked", "6", status=1
        )
        self.assertIn("cannot read the log of the failed steps of GitHub Actions job a", output)

    def test_blocked_url(self) -> None:
        """A pull request's URL names its repository and number without a `gh pr view`."""
        self.server.blocked = {self.URL}
        self.server.pr_checks[self.URL] = self.server.pr_checks["6"]
        self.assert_reruns([], "--exit-5-if-blocked", self.URL, status=5)

    def test_no_url(self) -> None:
        """If `gh pr view` reports no URL, the pull request is not blocked."""
        self.server.blocked = {self.URL}
        self.server.pr_urls["6"] = None
        output = self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], "6")
        self.assertIn("`gh pr view` reported no pull request URL, but None", output)

    def test_blocked_action_required(self) -> None:
        """A blocked pull request whose only failed check requires action is not status 5."""
        s = self.server
        s.blocked = {self.URL}
        s.pr_checks["6"] = [
            {"name": "approve", "bucket": "fail", "state": "ACTION_REQUIRED", "link": self.URL},
        ]  # fmt: skip
        output = self.assert_reruns([], "--exit-5-if-blocked", "6")
        self.assertIn("approve: skipping a check that requires action", output)

    def test_not_blocked(self) -> None:
        """The jobs of a pull request that is not blocked are rerun, though others are blocked."""
        self.server.blocked = {"https://github.com/org/repo/pull/5"}
        output = self.assert_reruns(
            ["gh run rerun --repo org/repo --failed 100"], "--exit-5-if-blocked", "6"
        )
        self.assertNotIn("blocked", output)

    def test_blocked_unknown(self) -> None:
        """If the blocked pull requests cannot be determined, the pull request is not blocked."""
        with mock.patch.object(rerun_failed_ci, "blocked_pr_numbers", return_value=None):
            self.assert_reruns(["gh run rerun --repo org/repo --failed 100"], "6")


def fake_model(gh: str, blocked: list[int]) -> Any:
    """Return a stand-in for a pr_status.Model.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        blocked: the numbers of the repository's blocked pull requests, such as [5].

    Returns:
        An object whose repo.gh is gh and whose blocked() returns blocked.
    """
    return types.SimpleNamespace(repo=types.SimpleNamespace(gh=gh), blocked=lambda: blocked)


@unittest.skipIf(sys.version_info < (3, 11), "pr-status requires Python 3.11")
class BlockedPrNumbersTest(unittest.TestCase):
    """Tests for blocked_pr_numbers."""

    CONFIG: ClassVar[dict[str, Any]] = {
        "order": ["repo", "other"],
        "repos": {"repo": {"gh": "Org/Repo"}, "other": {"gh": "org/other"}},
    }

    def setUp(self) -> None:
        """Clear the cache of blocked_pr_numbers, and run in a fresh base directory."""
        import pr_status  # ruff: ignore[import-outside-top-level]

        self.pr_status = pr_status
        rerun_failed_ci.blocked_pr_numbers.cache_clear()
        self.addCleanup(rerun_failed_ci.blocked_pr_numbers.cache_clear)
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        patcher = mock.patch.object(
            rerun_failed_ci, "working_copies_directory", return_value=Path(base.name)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def blocked(self, gh: str = "org/repo") -> tuple[frozenset[int] | None, str]:
        """Return the result of blocked_pr_numbers and what it printed on standard error.

        Args:
            gh: a repository's GitHub slug, in lowercase, such as "org/repo".

        Returns:
            The result and the standard error.
        """
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = rerun_failed_ci.blocked_pr_numbers(gh)
        return result, stderr.getvalue()

    def test_numbers(self) -> None:
        """The numbers are those of the blocked PRs of the repository, which alone is read."""

        def load_models(cfg: dict[str, Any], pairwise: bool) -> list[Any]:
            self.assertEqual(cfg["order"], ["repo"])
            self.assertFalse(pairwise)
            print("pr-status: a message that is suppressed", file=sys.stderr)
            return [fake_model("Org/Repo", [5, 7])]

        with (
            mock.patch.object(self.pr_status, "load_config", return_value=self.CONFIG),
            mock.patch.object(self.pr_status, "load_models", load_models),
        ):
            self.assertEqual(self.blocked(), (frozenset({5, 7}), ""))

    def test_unconfigured_repository(self) -> None:
        """No PR of a repository that the config does not describe is blocked."""
        with (
            mock.patch.object(self.pr_status, "load_config", return_value=self.CONFIG),
            mock.patch.object(self.pr_status, "load_models") as load_models,
        ):
            self.assertEqual(self.blocked("org/unknown"), (frozenset(), ""))
        load_models.assert_not_called()

    def test_unreadable_repository(self) -> None:
        """If pr-status cannot read the repository's PRs, the blocked PRs are unknown."""

        def load_models(*_args: object, **_kwargs: object) -> list[Any]:
            print("pr-status: warning: cannot read the open PRs of Org/Repo", file=sys.stderr)
            return []

        with (
            mock.patch.object(self.pr_status, "load_config", return_value=self.CONFIG),
            mock.patch.object(self.pr_status, "load_models", load_models),
        ):
            result, stderr = self.blocked()
        self.assertIsNone(result)
        self.assertIn("pr-status: warning: cannot read the open PRs of Org/Repo", stderr)
        self.assertIn("cannot tell which pull requests of org/repo are blocked", stderr)

    def test_exit(self) -> None:
        """If pr-status exits, as for an invalid config, the blocked PRs are unknown, once."""
        program = rerun_failed_ci.PROGRAM
        load_config = mock.Mock(side_effect=SystemExit(f"{program}: pr-status.json: bad config"))
        with mock.patch.object(self.pr_status, "load_config", load_config):
            expected = (
                f"{program}: cannot tell which pull requests of org/repo are blocked:"
                " pr-status.json: bad config; treating them as not blocked\n"
            )
            self.assertEqual(self.blocked(), (None, expected))
            self.assertEqual(self.blocked(), (None, ""))
        load_config.assert_called_once()

    def test_exit_status(self) -> None:
        """If pr-status exits with a status rather than a message, the output says so."""
        with mock.patch.object(self.pr_status, "load_config", side_effect=SystemExit(1)):
            result, stderr = self.blocked()
        self.assertIsNone(result)
        self.assertIn("are blocked: pr-status exited with status 1;", stderr)

    def test_import_error(self) -> None:
        """If pr_status cannot be imported, the blocked PRs are unknown."""
        with mock.patch.dict(sys.modules, {"pr_status": None}):
            result, stderr = self.blocked()
        self.assertIsNone(result)
        self.assertIn("are blocked: cannot import pr_status:", stderr)


class WorkingCopiesDirectoryTest(unittest.TestCase):
    """Tests for working_copies_directory."""

    def setUp(self) -> None:
        """Create a base directory that holds a working copy directory."""
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name).resolve()
        self.clone = self.base / "repo"
        self.init(self.clone)
        cwd = Path.cwd()
        self.addCleanup(os.chdir, cwd)

    @staticmethod
    def init(directory: Path) -> None:
        """Make directory a git working tree.

        Args:
            directory: a directory, which this creates if it does not exist.
        """
        directory.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(directory)], check=True)

    def test_not_in_working_tree(self) -> None:
        """Outside every working tree, the directory is the current directory."""
        os.chdir(self.base)
        self.assertEqual(rerun_failed_ci.working_copies_directory(), self.base)

    def test_subdirectory(self) -> None:
        """In a subdirectory of a working tree, the directory is the tree's parent."""
        (self.clone / "src").mkdir()
        os.chdir(self.clone / "src")
        self.assertEqual(rerun_failed_ci.working_copies_directory(), self.base)

    def test_nested_working_tree(self) -> None:
        """In a working tree nested in another one, the directory is the outer tree's parent."""
        nested = self.clone / ".claude" / "worktrees" / "fix"
        self.init(nested)
        os.chdir(nested)
        self.assertEqual(rerun_failed_ci.working_copies_directory(), self.base)


class OnlyIfAllTransientTest(RerunTestCase):
    """Tests for --only-if-all-transient."""

    AZURE_RETRY = f"PATCH {AZURE}/500?retry=true&api-version=7.1 {{}}"
    GHA_RERUN = "gh run rerun --repo org/repo --failed 100"
    NOT_ALL = "Rerunning no job:  "

    def setUp(self) -> None:
        """Serve pull request 5, whose Azure and GitHub Actions jobs failed transiently."""
        super().setUp()
        s = self.server
        s.azure_build(500, "completed", "failed")
        s.azure_timeline(500, ("s1", 1, "p", "failed", "Connection reset"))
        s.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "failure")])
        s.gha_job(101, GRADLE_429)
        s.gha_job(103, "Read timed out")
        azure = "https://dev.azure.com/org/proj/_build/results?buildId=500&view=logs&jobId="
        s.pr_checks["5"] = [
            {"name": "p", "bucket": "fail", "link": f"{azure}p"},
            {"name": "a", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/101"},
            {"name": "c", "bucket": "fail", "link": "https://github.com/org/repo/actions/runs/100/job/103"},
            {"name": "approve", "bucket": "fail", "state": "ACTION_REQUIRED", "link": "https://github.com/org/repo/pull/5"},
        ]  # fmt: skip

    def test_all_transient(self) -> None:
        """If every failed job is to be rerun, each is rerun, after every build is examined."""
        output = self.assert_reruns(
            [self.AZURE_RETRY, self.GHA_RERUN],
            "--only-if-all-transient",
            "--exit-3-if-reran",
            "5",
            status=3,
        )
        self.assertNotIn(self.NOT_ALL, output)
        # The reruns follow the examination of the last build, each under its build's name.
        self.assertLess(output.index("c: transient"), output.index("Reran"))
        self.assertIn(
            "GitHub Actions workflow run CI: https://github.com/org/repo/actions/runs/100"
            " (commit abc)\n"
            "  Reran the failed jobs.",
            output,
        )
        output = self.assert_reruns([], "--only-if-all-transient", "--dry-run", "5")
        self.assertIn("Would rerun the failed jobs.", output)

    def test_outage(self) -> None:
        """If a service outage made some job fail, no job is rerun, even in another build."""
        self.server.gha_job(103, OUTAGE_LOG)
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-3-if-reran", "--exit-4-if-not-transient",
            "--exit-7-if-outage", "5",
            status=7,
        )  # fmt: skip
        self.assertIn(f"{self.NOT_ALL}a service outage made job c fail.", output)
        self.assert_reruns(
            [self.AZURE_RETRY, self.GHA_RERUN], "--only-if-all-transient", "--after-outage", "5"
        )

    def test_outage_and_build_failed_without_job(self) -> None:
        """A build that failed though no job of it failed might need a fix, so prevents status 7."""
        s = self.server
        # The outage makes the Azure Pipelines job fail.
        s.azure_timeline(500, ("s1", 1, "p", "failed", OUTAGE_LOG))
        for conclusion in ["failure", "startup_failure"]:
            with self.subTest(service="GitHub Actions", conclusion=conclusion):
                s.gha_run("completed", conclusion, [])
                self.assert_outage_without_status_7()
        # The outage makes a GitHub Actions job fail.
        s.gha_run("completed", "failure", [(103, "c", "failure")])
        s.gha_job(103, OUTAGE_LOG)
        s.azure_timeline(500)
        for result in ["failed", "none"]:
            with self.subTest(service="Azure Pipelines", result=result):
                s.azure_build(500, "completed", result)
                self.assert_outage_without_status_7()
        s.azure_build(500, "completed", "succeeded")
        link = f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(1)}"
        s.pr_checks["5"].append({"name": "build", "bucket": "fail", "link": link})
        s.circleci_jobs(1, [])
        for status in ["failed", "unauthorized"]:
            with self.subTest(service="CircleCI", status=status):
                s.circleci_workflow(1, status)
                self.assert_outage_without_status_7()

    def assert_outage_without_status_7(self) -> None:
        """Check that pull request 5 has a service outage, but that the exit status is 0."""
        output = self.assert_reruns([], "--only-if-all-transient", "--exit-7-if-outage", "5")
        self.assertIn("transient, service outage: ", output)

    def test_not_transient(self) -> None:
        """If some job did not fail transiently, no job is rerun, even in another build."""
        self.server.gha_job(103, "Test failed")
        # Without the option, the transiently failed jobs are rerun.
        self.assert_reruns([self.AZURE_RETRY, "gh run rerun --repo org/repo --job 101"], "5")
        for args in [[], ["--dry-run"]]:
            output = self.assert_reruns(
                [], "--only-if-all-transient", "--exit-3-if-reran", *args, "5"
            )
            self.assertIn(f"{self.NOT_ALL}job c did not fail transiently.", output)
            self.assertNotIn("Would rerun", output)
        self.assert_reruns(
            [], "--only-if-all-transient", "--exit-3-if-reran", "--exit-4-if-not-transient", "5",
            status=4,
        )  # fmt: skip
        # Status 3, for a rerun, takes precedence over status 4.
        self.assert_reruns(
            [self.AZURE_RETRY, "gh run rerun --repo org/repo --job 101"],
            "--exit-3-if-reran", "--exit-4-if-not-transient", "5",
            status=3,
        )  # fmt: skip

    def test_in_progress_not_transient(self) -> None:
        """A job that did not fail transiently is reported even if another build is running."""
        self.server.azure_build(500, "inProgress", None)
        self.server.gha_job(103, "Test failed")
        output = self.assert_reruns(
            [], "--only-if-all-transient", "--exit-4-if-not-transient", "5", status=4
        )
        self.assertIn(f"{self.NOT_ALL}Azure Pipelines build pipeline is still in progress.", output)
        self.assertIn("c: not transient", output)

    def test_unreadable_log(self) -> None:
        """If some job's log cannot be read, no job is rerun."""
        self.server.azure_timeline(500, ("s1", 1, "p", "failed", None))
        output = self.assert_reruns([], "--only-if-all-transient", "5", status=1)
        self.assertIn(f"{self.NOT_ALL}some build or job could not be examined.", output)

    def test_in_progress(self) -> None:
        """If some failed build is still in progress, no job is rerun."""
        self.server.azure_build(500, "inProgress", None)
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(f"{self.NOT_ALL}Azure Pipelines build pipeline is still in progress.", output)

    def test_at_limit(self) -> None:
        """If some job that failed transiently has been run the maximum times, no job is rerun."""
        self.server.azure_timeline(500, ("s1", 3, "p", "failed", "Connection reset"))
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(
            f"{self.NOT_ALL}Azure Pipelines build pipeline has already been run 3 times.", output
        )

    def test_stop_if_not_transient(self) -> None:
        """With --stop-if-not-transient, no job is examined after one that is not transient."""
        s = self.server
        args = ["--only-if-all-transient", "--stop-if-not-transient", "--exit-4-if-not-transient"]
        stop = "Examining no more jobs:  "
        # A job that failed transiently does not stop the examination.
        output = self.assert_reruns([self.AZURE_RETRY, self.GHA_RERUN], *args, "5")
        self.assertNotIn(stop, output)
        # The Azure Pipelines job did not fail transiently, so the GitHub Actions workflow
        # run is not examined.
        s.azure_timeline(500, ("s1", 1, "p", "failed", "Test failed"))
        output = self.assert_reruns([], *args, "5", status=4)
        self.assertIn(f"p: not transient\n{stop}p did not fail transiently.\n", output)
        self.assertNotIn("GitHub Actions", output)
        # Job a of the GitHub Actions workflow run did not fail transiently, so job c is
        # not examined, and the Azure Pipelines build is not rerun.
        s.azure_timeline(500, ("s1", 1, "p", "failed", "Connection reset"))
        s.gha_job(101, "Test failed")
        output = self.assert_reruns([], *args, "5", status=4)
        self.assertIn("p: transient", output)
        self.assertIn(f"a: not transient\n{stop}a did not fail transiently.\n", output)
        self.assertNotIn("c: transient", output)
        self.assertIn(f"{self.NOT_ALL}job a did not fail transiently.", output)
        # Without the option, job c is examined.
        output = self.assert_reruns([], *args[::2], "5", status=4)
        self.assertIn("c: transient", output)
        # The examination of the next argument starts again.
        azure = "https://dev.azure.com/org/proj/_build/results?buildId=500"
        output = self.assert_reruns(
            [self.AZURE_RETRY], *args, "https://github.com/org/repo/actions/runs/100", azure,
            status=4,
        )  # fmt: skip
        self.assertIn("p: transient", output)
        # The option requires --only-if-all-transient.
        with self.assertRaises(SystemExit):
            self.rerun("--stop-if-not-transient", "5")

    def test_unsupported_service(self) -> None:
        """If some failed check is from an unsupported CI service, no job is rerun."""
        self.server.pr_checks["5"].append(
            {"name": "other", "bucket": "fail", "link": "https://example.com/build/1"}
        )
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(f"{self.NOT_ALL}check other is from an unsupported CI service.", output)

    def test_run_failed_without_job(self) -> None:
        """If some workflow run failed but no job of it failed, no job is rerun."""
        self.server.gha_run("completed", "startup_failure", [])
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(
            f"{self.NOT_ALL}GitHub Actions workflow run CI has conclusion startup_failure.", output
        )
        self.server.gha_run("completed", "failure", [])
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(
            f"{self.NOT_ALL}GitHub Actions workflow run CI failed but no job of it failed.", output
        )

    def test_build_failed_without_job(self) -> None:
        """If some Azure Pipelines build failed but no job of it failed, no job is rerun."""
        self.server.azure_timeline(500)
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(
            f"{self.NOT_ALL}Azure Pipelines build pipeline failed but no job of it failed.", output
        )

    def test_circleci_failed_without_job(self) -> None:
        """If some CircleCI workflow failed but no job of it failed, no job is rerun."""
        self.server.circleci_workflow(1, "failed")
        self.server.circleci_jobs(1, [])
        link = f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(1)}"
        self.server.pr_checks["5"].append({"name": "build", "bucket": "fail", "link": link})
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(
            f"{self.NOT_ALL}CircleCI workflow build failed but no job of it failed.", output
        )
        self.server.circleci_workflow(1, "unauthorized")
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(f"{self.NOT_ALL}CircleCI workflow build is not authorized to run.", output)

    def test_rerun_request_fails(self) -> None:
        """If a rerun request fails, no further rerun is made."""
        with mock.patch.object(ci_build, "azure_headers", return_value={}):
            output = self.assert_reruns([], "--only-if-all-transient", "5", status=1)
        self.assertIn("cannot rerun Azure Pipelines build", output)
        self.assertIn("Rerunning no other job:  a rerun request failed.", output)

    def test_check_reran_warning(self) -> None:
        """A warning after a rerun request that succeeded does not prevent further reruns."""
        self.server.azure_timeline(
            500,
            ("s1", 1, "p", "failed", "Connection reset"),
            ("s1", 1, "q", "canceled", None),
        )
        self.server.azure_reruns_cancelled = False
        output = self.assert_reruns(
            [self.AZURE_RETRY, self.GHA_RERUN],
            "--only-if-all-transient",
            "--exit-3-if-reran",
            "5",
            status=3,
        )
        self.assertIn("Azure Pipelines has not yet rerun the cancelled jobs", output)
        self.assertNotIn("Rerunning no other job", output)

    def test_each_argument(self) -> None:
        """A job that is not to be rerun prevents only the reruns for its own argument."""
        azure = "https://dev.azure.com/org/proj/_build/results?buildId=500"
        run = "https://github.com/org/repo/actions/runs/100"
        self.server.gha_job(103, "Test failed")
        output = self.assert_reruns([self.AZURE_RETRY], "--only-if-all-transient", run, azure)
        self.assertIn(f"{self.NOT_ALL}job c did not fail transiently.", output)
        # A build that cannot be examined prevents only the reruns for its own argument.
        self.server.gha_job(103, "Read timed out")
        self.server.azure_timeline(500, ("s1", 1, "p", "failed", None))
        output = self.assert_reruns(
            [self.GHA_RERUN], "--only-if-all-transient", azure, run, status=1
        )
        self.assertIn("cannot read the log of Azure Pipelines job p", output)

    def test_action_required(self) -> None:
        """A workflow or workflow run that waits for approval does not prevent reruns."""
        self.server.gha_run("waiting", None, [(101, "a", "failure"), (103, "c", "failure")])
        output = self.assert_reruns([self.AZURE_RETRY], "--only-if-all-transient", "5")
        self.assertIn("Its status is waiting; it requires action, such as approval.", output)
        self.assertNotIn(self.NOT_ALL, output)
        self.server.gha_run("completed", "failure", [(101, "a", "failure"), (103, "c", "failure")])
        self.server.circleci_workflow(1, "on_hold")
        link = f"https://app.circleci.com/pipelines/gh/org/repo/7/workflows/{uuid(1)}"
        self.server.pr_checks["5"].append({"name": "build", "bucket": "fail", "link": link})
        output = self.assert_reruns(
            [self.AZURE_RETRY, self.GHA_RERUN], "--only-if-all-transient", "5"
        )
        self.assertIn("Its status is on_hold; it requires action, such as approval.", output)

    def test_azure_result(self) -> None:
        """An Azure Pipelines build with an unexpected result prevents reruns."""
        self.server.azure_build(500, "completed", "none")
        output = self.assert_reruns([], "--only-if-all-transient", "5")
        self.assertIn(f"{self.NOT_ALL}Azure Pipelines build pipeline has result none.", output)
        self.server.azure_build(500, "completed", "partiallySucceeded")
        output = self.assert_reruns([self.GHA_RERUN], "--only-if-all-transient", "5")
        self.assertNotIn(self.NOT_ALL, output)


###########################################################################
### The commit that a build tested
###


class TestedCommitTest(RerunTestCase):
    """Tests for the commit that names each build, and the commits since then."""

    RUN = "https://github.com/org/repo/actions/runs/100"

    # Matches the name of an environment variable that says which repository a `git`
    # command operates on, or that supplies configuration directly, such as "GIT_DIR" or
    # "GIT_CONFIG_KEY_0".  Git sets some of them for the commands that it runs, so these
    # tests inherit them when they run from a hook or from `git bisect run`, and each
    # `git` command in a test would then read and write the invoking repository.  These
    # are the variables that sanitize_git_env in lib-git-test-env.sh unsets.
    GIT_ENV_RE = re.compile(
        r"GIT_(DIR|WORK_TREE|INDEX_FILE|OBJECT_DIRECTORY|ALTERNATE_OBJECT_DIRECTORIES"
        r"|COMMON_DIR|NAMESPACE|CEILING_DIRECTORIES|DISCOVERY_ACROSS_FILESYSTEM|PREFIX"
        r"|INDEX_VERSION|CONFIG|CONFIG_PARAMETERS|CONFIG_COUNT|CONFIG_KEY_\d+"
        r"|CONFIG_VALUE_\d+)"
    )

    # The line that precedes the commits since the commit that a build tested.
    MOVED_ON = (
        "  HEAD has moved on from that commit; the commits since then on its first-parent"
        " chain, newest first:\n"
    )

    def setUp(self) -> None:
        """Serve run 100, whose failed job did not fail transiently, in a new repository.

        The current directory is a new git repository whose first commit is self.first.
        The environment has no variable that GIT_ENV_RE matches.
        """
        super().setUp()
        self.server.gha_run("completed", "failure", [(101, "a", "failure")])
        self.server.gha_job(101, "Test failed")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(directory.name)
        environment = {
            name: value for name, value in os.environ.items() if not self.GIT_ENV_RE.fullmatch(name)
        }
        environment.update(
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "A",
                "GIT_AUTHOR_EMAIL": "a@example.com",
                "GIT_COMMITTER_NAME": "A",
                "GIT_COMMITTER_EMAIL": "a@example.com",
            }
        )
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.git("init", "-q", "-b", "main")
        self.first = self.commit("Initial")

    @staticmethod
    def git(*args: str) -> str:
        """Run `git` with `args` in the current directory.

        Returns:
            The output, without leading or trailing whitespace.
        """
        return subprocess.run(
            ["git", *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, message: str) -> str:
        """Make an empty commit with `message` on the current branch.

        Returns:
            The commit's SHA.
        """
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def rerun_current_branch(self, link: str) -> str:
        """Run rerun-failed-ci on the current branch's pull request, whose one check is `link`.

        Args:
            link: the URL of a failed check, such as a GitHub Actions job's URL.

        Returns:
            The output.
        """
        self.server.pr_checks[""] = [{"name": "a", "bucket": "fail", "link": link}]
        return self.rerun()

    def run_tested(self, sha: str) -> str:
        """Run rerun-failed-ci on the current branch's pull request, whose check is run 100.

        Args:
            sha: the SHA of the commit that run 100 tested.

        Returns:
            The output.
        """
        self.server.gh["repos/org/repo/actions/runs/100"]["head_sha"] = sha
        return self.rerun_current_branch(f"{self.RUN}/job/101")

    def test_moved_on(self) -> None:
        """If HEAD has moved on from the tested commit, the output lists the commits since."""
        fix = self.commit("Fix the build")
        reformat = self.commit("Reformat")
        output = self.run_tested(self.first)
        self.assertIn(
            f"GitHub Actions workflow run CI: {self.RUN} (commit {self.first[:9]})\n"
            f"{self.MOVED_ON}"
            f"    {reformat[:9]} Reformat\n"
            f"    {fix[:9]} Fix the build\n"
            "  a: not transient",
            output,
        )

    def test_many_commits_and_merge(self) -> None:
        """The list follows the first-parent chain and names at most a few commits."""
        self.git("checkout", "-q", "-b", "side")
        self.commit("Side")
        self.git("checkout", "-q", "main")
        for n in range(6):
            self.commit(f"Change {n}")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        output = self.run_tested(self.first)
        self.assertIn(self.MOVED_ON, output)
        self.assertIn(" Merge side\n", output)
        self.assertIn(" Change 5\n", output)
        self.assertNotIn(" Change 1\n", output)
        self.assertIn("    and 2 more\n", output)
        self.assertNotIn(" Side\n", output)

    def test_second_parent(self) -> None:
        """If HEAD reaches the tested commit only through a merge, the merge is listed last."""
        for n in range(3):
            self.commit(f"Change {n}")
        self.git("checkout", "-q", "-b", "side", self.first)
        side = self.commit("Side")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side", "side")
        merge = self.git("rev-parse", "HEAD")
        later = self.commit("Later")
        output = self.run_tested(side)
        self.assertIn(
            f"{self.MOVED_ON}    {later[:9]} Later\n    {merge[:9]} Merge side\n  a: not transient",
            output,
        )

    def test_other_branch(self) -> None:
        """For another pull request, or a URL, nothing is listed, even if HEAD has moved on."""
        self.commit("Fix the build")
        self.server.gh["repos/org/repo/actions/runs/100"]["head_sha"] = self.first
        self.server.pr_checks["6"] = [
            {"name": "a", "bucket": "fail", "link": f"{self.RUN}/job/101"}
        ]
        for arg in ("6", self.RUN):
            output = self.rerun(arg)
            self.assertIn(f"{self.RUN} (commit {self.first[:9]})\n  a: not transient", output)
            self.assertNotIn(self.MOVED_ON, output)

    def test_not_moved_on(self) -> None:
        """If the tested commit is HEAD, or HEAD does not descend from it, nothing is listed."""
        head = self.commit("Fix the build")
        output = self.run_tested(head)
        self.assertIn(f"{self.RUN} (commit {head[:9]})\n  a: not transient", output)
        # A commit that the repository lacks.
        output = self.run_tested("0123456789abcdef0123456789abcdef01234567")
        self.assertIn(f"{self.RUN} (commit 012345678)\n  a: not transient", output)
        # A commit on another branch.
        self.git("checkout", "-q", "-b", "side", self.first)
        side = self.commit("Side")
        self.git("checkout", "-q", "main")
        output = self.run_tested(side)
        self.assertNotIn(self.MOVED_ON, output)

    def test_not_a_repository(self) -> None:
        """Outside a git repository, nothing is listed."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        os.chdir(directory.name)
        self.assertEqual(rerun_failed_ci.moved_on_lines(self.first), [])

    def test_azure_pull_request(self) -> None:
        """For an Azure Pipelines build of a pull request, the commit is the pull request's head."""
        build = f"{AZURE}/500"
        self.server.azure_build(500, "completed", "failed")
        self.server.azure_timeline(500, ("s1", 1, "a", "failed", "Test failed"))
        url = "https://dev.azure.com/org/proj/_build/results?buildId=500"
        self.server.urls[build]["sourceVersion"] = "fedcba9876543210"
        output = self.rerun_current_branch(url)
        self.assertIn(f"{url} (commit fedcba987)\n", output)
        self.server.urls[build]["triggerInfo"] = {"pr.sourceSha": self.first}
        self.commit("Fix the build")
        output = self.rerun_current_branch(url)
        self.assertIn(f"{url} (commit {self.first[:9]})\n{self.MOVED_ON}", output)

    def test_circleci_pipeline(self) -> None:
        """For a CircleCI workflow, the commit is its pipeline's revision, if CircleCI has it."""
        self.server.circleci_workflow(1, "failed")
        self.server.circleci_jobs(1, [(11, "failed")])
        self.server.circleci_job(11, "Test failed")
        url = f"https://app.circleci.com/workflow/{uuid(1)}"
        output = self.rerun(url)
        self.assertIn(f"/workflows/{uuid(1)}\n", output)
        self.server.urls[f"{CIRCLECI}/v2/pipeline/pipe-1"] = {"vcs": {"revision": self.first}}
        output = self.rerun(url)
        self.assertIn(f"/workflows/{uuid(1)} (commit {self.first[:9]})\n", output)


if __name__ == "__main__":
    unittest.main()
