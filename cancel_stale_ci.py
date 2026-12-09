"""Cancel stale CI builds.

Usage (run in the directory that holds the working copy directories):
  cancel-stale-ci             # cancel the builds
  cancel-stale-ci --dry-run   # report the builds that would be cancelled (alias: -n)

A build is stale if it is unfinished, a push or a pull request started it, and one of
these holds:
 * A more recent build makes it redundant.
 * Its PR is no longer open:  the PR was landed or closed.
 * Its branch has been deleted.
 * Its commit is no longer the head of its branch or of its PR, and no unfinished build
   tests the head commit, as when a more recent push started no build (for example,
   because of "[skip ci]" or a path filter).
A manual or scheduled build is never stale, nor is a build of a tag.  A GitHub Actions run
that an event of a closed PR started, such as a run of a workflow that runs on
`pull_request: types: [closed]`, is not stale because its PR is closed.  Because a GitHub
Actions push run does not say whether it is of a branch or of a tag, such a run whose
branch (or tag) is gone is stale only if its PR is no longer open.

A build is redundant if a more recent build of the same workflow (for Azure Pipelines, of
the same pipeline), for the same event, is on the same branch, tests a different commit,
and is running or queued to run -- for example, when several pushes to the main branch
each started a build.  A build is not redundant because of a more recent build of the
same commit.  Nor is a build redundant because of a more recent one that waits for an
approval or for a concurrency group (for Azure Pipelines, for a check of a stage, such as
an approval or an exclusive lock), because the more recent one might never run.

The push builds of a branch are for a PR that is no longer open if the branch's head
commit is the head commit of a PR from that branch, no open PR is from that branch, and
the branch is not a shared branch.  A shared branch is the repository's default branch,
a protected branch, or the base branch of an open PR.

The script cancels stale builds in every repository that the pr-status config describes.

The supported CI systems are Azure Pipelines, CircleCI, and GitHub Actions.  The Azure
Pipelines projects of a repository are those that built the head commit of its default
branch or of any of its 5 most recently created open PRs.  The CircleCI projects of a
repository are those that built the head commit of its default branch, and only their
pipelines from the past day can be stale.  Of those, only the pipelines of commits that
GitHub shows with an unfinished CircleCI check are examined.

Cancelling a build requires credentials, as described in `ci_build.py`.

The exit status is 1 if finding or cancelling any build failed, and 0 otherwise.

"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import dataclasses
import datetime as dt
import functools
import json
import operator
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import ci_build
import request_util

try:
    import pr_status
except ModuleNotFoundError as error:
    if error.name != "pr_status":
        raise
    sys.exit(
        f"{pathlib.Path(sys.argv[0]).name}: cannot find pr_status.py"
        f" in {pathlib.Path(__file__).resolve().parent}"
    )

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterable

PROGRAM = pathlib.Path(sys.argv[0]).name

# True if finding or cancelling any build failed.
failed = False


def report_failure(message: str) -> None:
    """Report the given failure to find or cancel a build, and make the exit status 1.

    Args:
        message: a description of the failure.
    """
    global failed
    failed = True
    print(message, file=sys.stderr)


# The statuses of Azure Pipelines builds that have finished or are being cancelled.
AZURE_FINISHED_STATUSES = {"completed", "cancelling"}
# The statuses of unfinished Azure Pipelines builds, and the corresponding GitHub statuses.
AZURE_UNFINISHED_STATUSES = {"inProgress": "in_progress", "notStarted": "queued"}
# The statuses of unfinished CircleCI workflows.
CIRCLECI_UNFINISHED_STATUSES = {"running", "on_hold", "failing"}
# The statuses of unfinished GitHub Actions runs.
GITHUB_UNFINISHED_STATUSES = ["queued", "in_progress", "waiting", "requested", "pending"]

# The reasons, trigger types, and events of the Azure Pipelines builds, CircleCI
# pipelines, and GitHub Actions runs that can be stale:  those that a push or a pull
# request started.
AZURE_PUSH_OR_PR_REASONS = {"individualCI", "batchedCI", "pullRequest"}
CIRCLECI_PUSH_OR_PR_TRIGGERS = {"webhook"}
GITHUB_PUSH_OR_PR_EVENTS = {"push", "pull_request"}
# The statuses of the CircleCI workflows and GitHub Actions runs that can make an
# older build redundant:  those that are running or queued to run, and not those that
# wait for an approval or for a concurrency group.
CIRCLECI_SUPERSEDING = {"running", "failing"}
GITHUB_SUPERSEDING = {"requested", "queued", "in_progress"}

# How long ago a CircleCI pipeline can have been created and still have an unfinished workflow.
CIRCLECI_WINDOW = dt.timedelta(days=1)

# Matches a branch that holds a PR, such as "refs/pull/123/merge" or "pull/123".
PULL_BRANCH_RE = re.compile(r"(?:refs/)?pull/(\d+)(?:/merge|/head)?")


class RunBranch(NamedTuple):
    """The branch that a GitHub Actions run tests.

    Attributes:
        owner: the lowercase owner of the branch's repository, such as "plume-lib", or None
            if the repository is gone.
        branch: the branch, such as "main".
    """

    owner: str | None
    branch: str


# GitHub Actions runs, as a map from each RunBranch to its runs, each as a dict parsed from
# the GitHub API's JSON, with keys such as "id", "status", and "event".
RunsByBranch = dict[RunBranch, list[dict[str, Any]]]

T = TypeVar("T")
R = TypeVar("R")
B = TypeVar("B")


def pr_name(label: str, ref: str) -> str:
    """Return the name, for output, of the given PR.

    Args:
        label: the name in output of the PR's repository (by default, the repository's
            name, such as "daikon").
        ref: a reference to a PR, such as "#555" or "daikon#555".

    Returns:
        ref, preceded by the repository's label if ref is a bare "#N".
    """
    return f"{label} {ref}" if ref.startswith("#") else ref


def concurrently(f: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """Call f on each of the items, concurrently, and return the results.

    Args:
        f: a function of one argument.
        items: the arguments for f.

    Returns:
        A list of the results, in the order of the items.

    Raises:
        Exception: if a call raises an exception; the first such exception, in the order
            of the items.  It is raised after the calls that have started have finished.
            The calls that have not started are cancelled.
    """  # ruff: ignore[docstring-extraneous-exception]  -- executor.map re-raises f's exceptions
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        return list(executor.map(f, items))


def superseded(
    builds: Iterable[B],
    key: Callable[[B], Hashable],
    order: Callable[[B], Any],
    commit: Callable[[B], object],
    can_supersede: Callable[[B], bool],
) -> list[tuple[B, B]]:
    """Return those of the given builds that a more recent build with the same key makes redundant.

    A build is redundant if the most recent build with its key that can make older
    builds redundant is more recent than it and tests a different commit.

    Args:
        builds: a list of builds.
        key: a function from a build to what it must share with the builds that make
            it redundant.
        order: a function from a build to a value that is greater for more recent builds.
        commit: a function from a build to the commit that it tests.
        can_supersede: a function from a build to True if the build can make older builds
            redundant, and False otherwise.

    Returns:
        A list of pairs of a redundant build and the most recent build with its key that
        can make it redundant.
    """
    groups: dict[Hashable, list[B]] = {}
    for b in builds:
        groups.setdefault(key(b), []).append(b)
    result = []
    for group in groups.values():
        if len(group) < 2:  # Avoid calling can_supersede, which can be costly.
            continue
        group.sort(key=order, reverse=True)
        latest = next((i for i, b in enumerate(group) if can_supersede(b)), len(group))
        result.extend(
            (b, group[latest]) for b in group[latest + 1 :] if commit(b) != commit(group[latest])
        )
    return result


def branch_name(branch: str) -> str:
    """Return the given branch's name, in a form that is the same for every CI service.

    Args:
        branch: a branch, such as "main", "refs/heads/main", "pull/123", or
            "refs/pull/123/merge".

    Returns:
        "pull/N" if branch holds PR N, and otherwise branch without "refs/heads/".
    """
    if match := PULL_BRANCH_RE.fullmatch(branch):
        return f"pull/{match[1]}"
    return branch.removeprefix("refs/heads/")


def branch_subject(label: str, branch: str) -> str:
    """Return the name of the given branch of the given repository.  Used for diagnostics.

    Args:
        label: a repository's label, its name in output, such as "daikon".
        branch: the name of a branch of that repository, such as "main",
            "refs/heads/main", or "refs/pull/123/merge".

    Returns:
        A reference to the PR if branch holds a PR, and otherwise label and branch.
    """
    if match := PULL_BRANCH_RE.fullmatch(branch):
        return pr_name(label, f"#{match[1]}")
    return f"{label} {branch.removeprefix('refs/heads/')}"


class BuildState(NamedTuple):
    """The state of a CI build.

    Attributes:
        branch: the build's branch, such as "main", "refs/heads/main", or
            "refs/pull/123/merge", or None if the build has none.
        finished: True if the build has finished.
    """

    branch: str | None
    finished: bool


@dataclasses.dataclass(frozen=True)
class Build:
    """A CI build:  an Azure Pipelines build, a CircleCI workflow, or a GitHub Actions run.

    Attributes:
        key: a tuple that distinguishes the build from every other build, such as
            ("azure", ORG, BUILD-ID), ("circleci", WORKFLOW-ID), or ("github", RUN-ID).
        status: the build's status, such as "queued", "in_progress", or "running".
        description: how output names the build, such as "run 123 (ci)".
        url: the URL of the build's web page.
        cancelling: a function of no arguments that cancels the build.
        state_function: a function of no arguments that returns the build's BuildState.
            If the CI service does not provide it, the function raises an exception in
            request_util.REQUEST_ERRORS.
    """

    key: tuple
    status: str
    description: str
    url: str
    cancelling: Callable[[], object]
    state_function: Callable[[], BuildState]

    @classmethod
    def from_azure_pipelines_build(
        cls, status: str, org: str, project: str, build: int, name: str, url: str
    ) -> Build:
        """Create a new Build for the given Azure Pipelines build.

        Args:
            status: the build's status, as GitHub names it, such as "queued" or "in_progress".
            org: the build's Azure DevOps organization.
            project: the build's Azure DevOps project.
            build: a build's id, an integer such as 123 in ".../_build/results?buildId=123".
            name: a name for the build, such as its pipeline's name.
            url: the URL of the build's web page.

        Returns:
            The Build of the Azure Pipelines build.
        """
        api = f"{ci_build.azure_api(org, project, build)}?api-version=7.1"
        return cls(
            ("azure", org, str(build)),
            status,
            f"Azure Pipelines build {build} ({name})",
            url,
            lambda: ci_build.azure_request(
                "PATCH", api, ci_build.azure_headers(), {"status": "cancelling"}
            ),
            functools.partial(azure_build_state, org, project, build),
        )

    @classmethod
    def from_circleci_workflow(cls, status: str, workflow: str, name: str) -> Build:
        """Create a new Build for the given CircleCI workflow.

        Args:
            status: the workflow's status, such as "running" or "pending".
            workflow: a workflow's id, a UUID such as the one after "/workflows/" in its URL.
            name: a name for the workflow, such as its name or the name of one of its jobs.

        Returns:
            The Build of the workflow.
        """
        api = f"{ci_build.CIRCLECI_API}/v2/workflow/{workflow}/cancel"

        return cls(
            ("circleci", workflow),
            status,
            f"CircleCI workflow {workflow} ({name})",
            f"https://app.circleci.com/workflow/{workflow}",
            lambda: request_util.request("POST", api, ci_build.circleci_headers()),
            functools.partial(circleci_workflow_state, workflow),
        )

    @classmethod
    def from_github_actions_run(cls, gh: str, r: dict[str, Any]) -> Build:
        """Create a new Build for the GitHub Actions run r in the GitHub repository gh.

        Args:
            gh: the GitHub slug of the run's repository, such as "ORG/REPO".
            r: a run, as a dict parsed from the GitHub API's JSON, with keys such as "id",
                "status", and "html_url".

        Returns:
            The Build of r.
        """
        api = f"repos/{gh}/actions/runs/{r['id']}"
        return cls(
            ("github", r["id"]),
            r["status"],
            f"run {r['id']} ({r['name']})",
            r["html_url"],
            lambda: request_util.run(["gh", "run", "cancel", "-R", gh, str(r["id"])]),
            lambda: BuildState(r["head_branch"], request_util.gh_api(api)["status"] == "completed"),
        )

    def cancel(self, subject: str) -> None:
        """Cancel the build, reporting any failure.

        Args:
            subject: what the build tests, such as a PR; used for diagnostics.
        """
        try:
            self.cancelling()
        except request_util.REQUEST_ERRORS as e:
            # A build can finish after it is found and before it is cancelled.  Failing to
            # cancel a build that has finished is not a failure.
            try:
                finished = self.state_function().finished
            except request_util.REQUEST_ERRORS:
                finished = False
            if not finished:
                report_failure(f"{subject}: failed to cancel {self.url}: {request_util.failure(e)}")


class StaleBuild(NamedTuple):
    """A stale build.

    Attributes:
        subject: what the build tests, such as "daikon #555" or "daikon main"; used in
            output.
        build: the Build.
        reason: why the build is stale, as a suffix for output, such as
            ", made redundant by build 123".
    """

    subject: str
    build: Build
    reason: str


class PrHead(NamedTuple):
    """The head branch of a PR.

    Attributes:
        owner: the lowercase owner of the PR's head repository, such as "plume-lib".
        branch: the PR's head branch, such as "feature".
    """

    owner: str
    branch: str


@dataclasses.dataclass(frozen=True)
class Candidate:
    """Unfinished builds of one commit, which are stale if their branch or PR has moved on.

    Exactly one of branch and pr is not None.

    Attributes:
        subject: what the builds test, such as "daikon #555" or "daikon main"; used in
            output.
        branch: for push builds, the branch of the repository that they test, such as
            "main"; otherwise None.
        pr: for PR builds, the PrHead of the PR, or the PR's number, such as 555;
            otherwise None.
        sha: the SHA of the commit that the builds test (for PR builds, the PR's head
            commit, not a commit that merges it into its base branch), or None if the CI
            service does not report it.
        builds: a function of no arguments that returns the unfinished Builds.  If the CI
            service does not provide them, the function raises an exception in
            request_util.REQUEST_ERRORS.
        might_be_tag: True if branch might be the name of a tag instead, as for a GitHub
            Actions push run, whose JSON does not say whether a push of a branch or of a
            tag started it.
        pr_run_created: for a GitHub Actions run that a pull_request event started, when
            the run was created; otherwise None.  An event of a closed PR, such as its
            closing, starts such a run that is created after the PR closed.
    """

    subject: str
    branch: str | None
    pr: PrHead | int | None
    sha: str | None
    builds: Callable[[], list[Build]]
    might_be_tag: bool = False
    pr_run_created: dt.datetime | None = None

    def facts_branch(self) -> str | None:
        """Return the branch name that ref_facts must report on to decide on this candidate.

        Returns:
            The candidate's branch or the head branch of its PR, or None if only its PR's
            number is known.
        """
        return self.pr.branch if isinstance(self.pr, PrHead) else self.branch


class PrFacts(NamedTuple):
    """What GitHub reports about a PR.

    Attributes:
        number: the PR's number, such as 555.
        owner: the lowercase owner of the PR's head repository, such as "plume-lib", or ""
            if the repository is gone.
        state: the PR's state:  "OPEN", "CLOSED", or "MERGED".
        head_sha: the SHA of the PR's head commit.
        closed_at: when the PR was landed or closed, or None if it is open.
    """

    number: int
    owner: str
    state: str
    head_sha: str
    closed_at: dt.datetime | None = None


class BranchFacts(NamedTuple):
    """What GitHub reports about a branch name, such as "main", in a repository.

    Attributes:
        head: the SHA of the head commit of the repository's branch with that name, or None
            if the repository has no such branch.
        tag: the SHA of the commit that the repository's tag with that name names, or None
            if the repository has no such tag.
        prs: the PrFacts of the repository's PRs whose head branch has that name, in any
            repository (such as a fork); the PRS_PER_BRANCH most recently created ones, most
            recent first.
    """

    head: str | None
    tag: str | None
    prs: list[PrFacts]


class RefFacts(NamedTuple):
    """What GitHub reports about some branch names and PRs of a repository.

    Attributes:
        branches: a map from each branch name, such as "main", to its BranchFacts.
        prs: a map from each PR number, such as 555, to the PR's PrFacts.
    """

    branches: dict[str, BranchFacts]
    prs: dict[int, PrFacts]


class Check(NamedTuple):
    """A check run or commit status of a commit, as GitHub reports a CI build or job.

    Attributes:
        status: the status, such as "queued", "in_progress", or "completed".
        name: the name of the check run or the context of the commit status.
        url: the URL of the check's details, such as the web page of a CI build or job.
    """

    status: str
    name: str
    url: str


@functools.cache
def checks(gh: str, sha: str) -> list[Check]:
    """Return the check runs and commit statuses of the given commit.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        sha: the SHA of a commit in that repository, or "HEAD" for the head commit of its
            default branch.

    Returns:
        Checks for the commit, omitting each check run and commit status that has no URL.
    """
    result = []
    for page in request_util.gh_api(
        f"repos/{gh}/commits/{sha}/check-runs?per_page=100", paginate=True
    ):
        result.extend(
            Check(c["status"], c["name"], c["details_url"])
            for c in page["check_runs"]
            if c["details_url"]
        )
    for page in request_util.gh_api(f"repos/{gh}/commits/{sha}/status?per_page=100", paginate=True):
        result.extend(
            Check(
                "pending" if s["state"] == "pending" else "completed", s["context"], s["target_url"]
            )
            for s in page["statuses"]
            if s["target_url"]
        )
    return result


# A GraphQL selection, on a git object, of the URLs of the first 100 check runs and commit
# statuses of a commit.
CHECK_URLS_SELECTION = (
    "... on Commit { statusCheckRollup { contexts(first: 100) { pageInfo { hasNextPage }"
    " nodes { ... on CheckRun { detailsUrl } ... on StatusContext { targetUrl } } } } }"
)


def check_urls(gh: str, shas: list[str]) -> dict[str, list[str]]:
    """Return the URLs of the check runs and commit statuses of the given commits.

    This function makes one GraphQL request for all the commits, plus, for each commit
    that has more than 100 check runs and commit statuses, the requests that checks makes.
    checks makes at least two requests per commit.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        shas: the SHAs of some commits in that repository, any of which can instead be
            "HEAD" for the head commit of its default branch.

    Returns:
        A map from each of shas to the URLs of that commit's commit statuses and check
        runs, omitting each that has no URL.  For a check that ran more than once on the
        commit, the URLs include only its most recent check run if the commit has at most
        100 check runs and commit statuses, and all of its check runs otherwise.  The list
        of a commit that GitHub does not have is empty.
    """
    owner, name = gh.split("/")
    aliases = "".join(
        f" c{i}: object(expression: {json.dumps(sha)}) {{ {CHECK_URLS_SELECTION} }}"
        for i, sha in enumerate(shas)
    )
    query = f"{{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{{aliases} }} }}"
    repository = request_util.json_object(
        json.loads(request_util.run(["gh", "api", "graphql", "-f", f"query={query}"])), query
    )["data"]["repository"]
    result = {}
    truncated = []  # the shas whose check runs and commit statuses fill more than one page
    for i, sha in enumerate(shas):
        rollup = (repository[f"c{i}"] or {}).get("statusCheckRollup")
        contexts: dict[str, Any] = rollup["contexts"] if rollup else {"pageInfo": {}, "nodes": []}
        if contexts["pageInfo"].get("hasNextPage"):
            truncated.append(sha)
        result[sha] = [
            url for c in contexts["nodes"] if (url := c.get("detailsUrl") or c.get("targetUrl"))
        ]
    for sha, sha_checks in zip(
        truncated, concurrently(lambda sha: checks(gh, sha), truncated), strict=True
    ):
        result[sha] = [c.url for c in sha_checks]
    return result


def github_protected_branches(gh: str) -> set[str]:
    """Return the protected branches of the GitHub repository gh.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        A set of the protected branches, such as "main".
    """
    return {
        b["name"]
        for page in request_util.gh_api(
            f"repos/{gh}/branches?protected=true&per_page=100", paginate=True
        )
        for b in page
    }


def is_from_repo(gh: str, pr: dict[str, Any]) -> bool:
    """Return True if the given PR's head branch is in the repository gh, not in a fork.

    Args:
        gh: the GitHub slug of the PR's repository, such as "ORG/REPO".
        pr: a PR, as a dict that pr-status makes from the JSON of `gh pr list`, with
            keys such as "number", "headRefName", and "owner".

    Returns:
        True if the owner of the PR's head repository is gh's owner.
    """
    return pr["owner"].lower() == gh.split("/", maxsplit=1)[0].lower()


def azure_build_state(org: str, project: str, build: int) -> BuildState:
    """Return the BuildState of the given Azure Pipelines build.

    Args:
        org: the build's Azure DevOps organization.
        project: the build's Azure DevOps project.
        build: a build's id, an integer such as 123 in ".../_build/results?buildId=123".

    Returns:
        The BuildState of the build, whose branch is the build's source branch, such as
        "refs/heads/main" or "refs/pull/123/merge".  A build that is being cancelled
        counts as finished.
    """
    api = f"{ci_build.azure_api(org, project, build)}?api-version=7.1"
    record = request_util.json_object(ci_build.azure_get(api), api)
    return BuildState(record["sourceBranch"], record["status"] in AZURE_FINISHED_STATUSES)


def azure_projects(urls: Iterable[str]) -> set[tuple[str, str]]:
    """Return the Azure Pipelines projects of the given builds.

    Args:
        urls: some URLs, such as those of a commit's check runs and commit statuses.

    Returns:
        A set of pairs (org, project), such as ("checkerframework", "checker-framework"),
        one for each Azure Pipelines project of a build among urls.
    """
    return {parsed[:2] for url in urls if (parsed := ci_build.AzureBuildUrlParts.from_url(url))}


def azure_build_waits(org: str, project: str, build: int) -> bool:
    """Return True if the given Azure Pipelines build waits for a check of a stage.

    A check is, for example, an approval or an exclusive lock.

    Args:
        org: the build's Azure DevOps organization.
        project: the build's Azure DevOps project.
        build: a build's id, an integer such as 123 in ".../_build/results?buildId=123".

    Returns:
        True if some check of a stage of the build is in progress.
    """
    api = f"{ci_build.azure_api(org, project, build)}/timeline?api-version=7.1"
    timeline = request_util.json_object(ci_build.azure_get(api) or {}, api)
    return any(
        (r.get("type") or "").startswith("Checkpoint") and r.get("state") == "inProgress"
        for r in timeline.get("records") or []
    )


def unfinished_azure_builds(gh: str, org: str, project: str) -> list[dict[str, Any]]:
    """Return the unfinished builds of the GitHub repository gh that a push or a PR started.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        org: an Azure DevOps organization.
        project: an Azure DevOps project of that organization.

    Returns:
        The project's unfinished builds of gh that a push or a pull request started, each as
        a dict parsed from the Azure DevOps API's JSON, with keys such as "id", "status",
        and "sourceBranch".
    """
    api = (
        f"{ci_build.azure_api(org, project)}?statusFilter={','.join(AZURE_UNFINISHED_STATUSES)}"
        f"&repositoryId={urllib.parse.quote(gh, safe='')}&repositoryType=GitHub"
        "&api-version=7.1"
    )
    builds = request_util.json_object(ci_build.azure_get(api), api)["value"]
    return [b for b in builds if b["reason"] in AZURE_PUSH_OR_PR_REASONS]


def azure_build(org: str, project: str, b: dict[str, Any]) -> Build:
    """Return the Build of the given unfinished Azure Pipelines build.

    Args:
        org: the build's Azure DevOps organization.
        project: the build's Azure DevOps project.
        b: a build, as unfinished_azure_builds returns it.

    Returns:
        The Build of b.
    """
    return Build.from_azure_pipelines_build(
        AZURE_UNFINISHED_STATUSES.get(b["status"], b["status"]),
        org,
        project,
        b["id"],
        b["definition"]["name"],
        b["_links"]["web"]["href"],
    )


def redundant_azure_builds(
    label: str, org: str, project: str, builds: list[dict[str, Any]]
) -> list[StaleBuild]:
    """Return the redundant builds among the given unfinished Azure Pipelines builds.

    Args:
        label: the label of the builds' repository.
        org: the builds' Azure DevOps organization.
        project: the builds' Azure DevOps project.
        builds: the unfinished builds of a repository in the project, as
            unfinished_azure_builds returns them.

    Returns:
        The StaleBuild of each redundant build.
    """
    return [
        StaleBuild(
            branch_subject(label, b["sourceBranch"]),
            azure_build(org, project, b),
            f", made redundant by build {latest['id']}",
        )
        for b, latest in superseded(
            builds,
            lambda b: (b["definition"]["id"], b["reason"], b["sourceBranch"]),
            operator.itemgetter("id"),
            operator.itemgetter("sourceVersion"),
            lambda b: not azure_build_waits(org, project, b["id"]),
        )
    ]


def azure_builds_or_report(
    label: str, gh: str, org: str, project: str
) -> tuple[list[StaleBuild], list[Candidate]]:
    """Return the redundant builds and the Candidates of gh in the given project.

    Args:
        label: the repository's label.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        org: an Azure DevOps organization.
        project: an Azure DevOps project of that organization.

    Returns:
        The StaleBuild of each redundant build of gh in the project, and the Candidate of
        each of gh's unfinished builds in the project; or two empty lists if Azure
        Pipelines does not provide them, in which case this function reports the failure.
    """
    try:
        builds = unfinished_azure_builds(gh, org, project)
        return (
            redundant_azure_builds(label, org, project, builds),
            [c for b in builds if (c := azure_candidate(label, org, project, b))],
        )
    except request_util.REQUEST_ERRORS as e:
        report_failure(
            f"{label}: failed to find stale Azure Pipelines builds in {org}/{project}:"
            f" {request_util.failure(e)}"
        )
        return [], []


def azure_candidate(label: str, org: str, project: str, b: dict[str, Any]) -> Candidate | None:
    """Return the Candidate of the given unfinished Azure Pipelines build.

    Args:
        label: the label of the build's repository.
        org: the build's Azure DevOps organization.
        project: the build's Azure DevOps project.
        b: a build, as unfinished_azure_builds returns it.

    Returns:
        The Candidate of b, or None if b is a build of a tag.
    """
    source = b["sourceBranch"]
    if match := PULL_BRANCH_RE.fullmatch(source):
        branch, pr = None, int(match[1])
        # sourceVersion is the commit that merges the PR into its base branch.
        sha = (b.get("triggerInfo") or {}).get("pr.sourceSha")
    elif source.startswith("refs/heads/"):
        branch, pr, sha = source.removeprefix("refs/heads/"), None, b["sourceVersion"]
    else:
        return None
    return Candidate(
        branch_subject(label, source),
        branch,
        pr,
        sha,
        functools.partial(list, [azure_build(org, project, b)]),
    )


@functools.cache
def warn_if_no_circleci_token() -> None:
    """If there is no CircleCI token, warn (only once) that CircleCI will refuse requests."""
    if not ci_build.circleci_token():
        print(
            f"{PROGRAM}: no CircleCI token found in $CIRCLECI_CLI_TOKEN or in "
            + " or ".join(ci_build.CIRCLECI_CONFIGS)
            + ", so CircleCI will refuse to cancel workflows and to describe those of a"
            " private project;"
            " create a personal API token and run `circleci setup`",
            file=sys.stderr,
        )


def circleci_workflow_state(workflow: str) -> BuildState:
    """Return the state of the given CircleCI workflow.

    Args:
        workflow: a workflow's id, a UUID such as the one after "/workflows/" in its URL.

    Returns:
        The BuildState of the workflow, whose branch is that of the workflow's pipeline,
        as circleci_pipeline_branch returns it.
    """
    w = request_util.request_object(
        "GET", f"{ci_build.CIRCLECI_API}/v2/workflow/{workflow}", ci_build.circleci_headers()
    )
    finished = w["status"] not in CIRCLECI_UNFINISHED_STATUSES
    return BuildState(circleci_pipeline_branch(w["pipeline_id"]), finished)


@functools.cache
def circleci_pipeline_branch(pipeline: str) -> str | None:
    """Return the branch of the given CircleCI pipeline.

    Args:
        pipeline: a pipeline's id, a UUID such as "5034460f-c7c4-4c43-9457-de07e2029e7b"
            (not its number, such as 7 in a pipeline's URL).

    Returns:
        The pipeline's branch, as circleci_pipeline_dict_branch returns it.
    """
    return circleci_pipeline_dict_branch(
        request_util.request_object(
            "GET", f"{ci_build.CIRCLECI_API}/v2/pipeline/{pipeline}", ci_build.circleci_headers()
        )
    )


def circleci_pipeline_dict_branch(p: dict[str, Any]) -> str | None:
    """Return the branch of the CircleCI pipeline p.

    Args:
        p: a pipeline, as a dict parsed from the CircleCI API's JSON, with keys such as
            "id" and "vcs".

    Returns:
        The pipeline's branch, such as "main" or "pull/123", or else its tag, or else None.
    """
    vcs = p.get("vcs") or {}
    return vcs.get("branch") or vcs.get("tag")


class CircleciPipeline(NamedTuple):
    """A CircleCI pipeline that a push or a pull request started.

    Attributes:
        project: the pipeline's CircleCI project slug, such as "gh/ORG/REPO".
        branch: the pipeline's branch, as circleci_pipeline_dict_branch returns it, such as
            "main" or "pull/123".
        api_pipeline: the pipeline, as a dict parsed from the CircleCI API's JSON, with keys
            such as "id", "number", and "vcs".
    """

    project: str
    branch: str
    api_pipeline: dict


class CircleciWorkflow(NamedTuple):
    """A workflow of a CircleCI pipeline that a push or a pull request started.

    Attributes:
        pipeline: the CircleciPipeline of the workflow's pipeline.
        api_workflow: the workflow, as a dict parsed from the CircleCI API's JSON, with
            keys such as "id", "name", "status", and "created_at".
    """

    pipeline: CircleciPipeline
    api_workflow: dict


@functools.cache
def recent_pipelines(project: str) -> list[CircleciPipeline]:
    """Return the recent pipelines of the given CircleCI project that a push or a PR started.

    Args:
        project: a CircleCI project slug, such as "gh/ORG/REPO".

    Returns:
        The CircleciPipeline of each pipeline from the past day that a push or a pull
        request started, most recent first.
    """
    cutoff = dt.datetime.now(dt.UTC) - CIRCLECI_WINDOW
    result = []
    # The pipelines are listed most recent first.
    for p in ci_build.circleci_items(f"/v2/project/{project}/pipeline"):
        if dt.datetime.fromisoformat(p["created_at"]) < cutoff:
            break
        branch = circleci_pipeline_dict_branch(p)
        if branch and p["trigger"]["type"] in CIRCLECI_PUSH_OR_PR_TRIGGERS:
            result.append(CircleciPipeline(project, branch, p))
    return result


@functools.cache
def unfinished_workflows(pipeline: str) -> list[dict[str, Any]]:
    """Return the unfinished workflows of the CircleCI pipeline with the given id.

    Args:
        pipeline: a pipeline's id, a UUID such as "5034460f-c7c4-4c43-9457-de07e2029e7b"
            (not its number, such as 7 in a pipeline's URL).

    Returns:
        A list of the unfinished workflows, or the empty list if the pipeline no longer
        exists.
    """
    try:
        return [
            w
            for w in ci_build.circleci_items(f"/v2/pipeline/{pipeline}/workflow")
            if w["status"] in CIRCLECI_UNFINISHED_STATUSES
        ]
    except urllib.error.HTTPError as e:
        if e.code == 404:  # The pipeline was deleted after it was listed.
            e.close()
            return []
        raise


def circleci_projects(gh: str, head_urls: Iterable[str]) -> list[str]:
    """Return the CircleCI projects that build the GitHub repository gh.

    If there are any and there is no CircleCI token, this warns that CircleCI will refuse
    requests.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        head_urls: the URLs of the check runs and commit statuses of the head commit of
            gh's default branch, which show which CircleCI projects build gh.

    Returns:
        The CircleCI project slugs, such as "gh/ORG/REPO", in sorted order.
    """
    projects = {
        # A URL without a project slug is of the project that GitHub's OAuth app connects.
        ci_build.circleci_project_of_url(url) or f"gh/{gh}"
        for url in head_urls
        if ci_build.CircleciUrlParts.from_url(url) is not None
    }
    if projects:
        warn_if_no_circleci_token()
    return sorted(projects)


# A GraphQL selection, on a git object, of the states and URLs of the first 100 check runs
# and commit statuses of a commit.
CHECK_STATES_SELECTION = (
    "... on Commit { statusCheckRollup { contexts(first: 100) { pageInfo { hasNextPage }"
    " nodes { ... on CheckRun { status detailsUrl } ... on StatusContext { state targetUrl } }"
    " } } }"
)
# The most commits that one GraphQL request of circleci_busy_commits asks about.
COMMITS_PER_REQUEST = 50
# The statuses of a check run, and the states of a commit status, that GitHub's GraphQL API
# reports for a finished CI job.
FINISHED_CHECK_STATES = {"COMPLETED", "SUCCESS", "FAILURE", "ERROR"}


def circleci_busy_commits(gh: str, shas: Iterable[str]) -> set[str]:
    """Return those of the given commits that might have an unfinished CircleCI build.

    This function makes one GraphQL request per COMMITS_PER_REQUEST commits.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        shas: the SHAs of some commits in that repository.

    Returns:
        The commits among shas that GitHub does not have, that have more than 100 check
        runs and commit statuses, or that have an unfinished check run or commit status
        whose URL is of CircleCI.
    """
    owner, name = gh.split("/")
    shas = sorted(set(shas))
    chunks = [shas[i : i + COMMITS_PER_REQUEST] for i in range(0, len(shas), COMMITS_PER_REQUEST)]

    def busy(chunk: list[str]) -> set[str]:
        """Return those of the given commits that might have an unfinished CircleCI build.

        Args:
            chunk: the SHAs of some commits in gh.

        Returns:
            The commits among chunk that circleci_busy_commits returns.
        """
        aliases = "".join(
            f" c{i}: object(expression: {json.dumps(sha)}) {{ {CHECK_STATES_SELECTION} }}"
            for i, sha in enumerate(chunk)
        )
        query = (
            f"{{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{{aliases} }} }}"
        )
        response = json.loads(request_util.run(["gh", "api", "graphql", "-f", f"query={query}"]))
        repository = request_util.json_object(response, query)["data"]["repository"]
        result = set()
        for i, sha in enumerate(chunk):
            commit = repository[f"c{i}"]
            if commit is None:
                result.add(sha)
                continue
            rollup = commit.get("statusCheckRollup")
            if rollup is None:
                continue
            contexts = rollup["contexts"]
            if contexts["pageInfo"]["hasNextPage"] or any(
                (c.get("status") or c.get("state")) not in FINISHED_CHECK_STATES
                and ci_build.CircleciUrlParts.from_url(
                    c.get("detailsUrl") or c.get("targetUrl") or ""
                )
                is not None
                for c in contexts["nodes"]
            ):
                result.add(sha)
        return result

    return set().union(*concurrently(busy, chunks))


def active_circleci_pipelines(
    label: str, gh: str, projects: Iterable[str]
) -> list[CircleciPipeline]:
    """Return the recent pipelines of gh in the given CircleCI projects that might be unfinished.

    Args:
        label: the repository's label; used for diagnostics.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        projects: the CircleCI project slugs of gh, such as "gh/ORG/REPO".

    Returns:
        The CircleciPipeline of each pipeline that recent_pipelines returns, except those
        of another repository and those whose commit circleci_busy_commits does not
        return.  If GitHub does not report the states of the commits' checks, this warns
        and returns every recent pipeline of gh.
    """
    repo_url = f"https://github.com/{gh}".lower()
    pipelines = [
        p
        for project in projects
        for p in recent_pipelines(project)
        # A project that posts statuses on gh's commits can build another repository.
        if (url := p.api_pipeline["vcs"].get("target_repository_url")) is None
        or url.lower().removesuffix(".git") == repo_url
    ]
    shas = {sha for p in pipelines if (sha := p.api_pipeline["vcs"].get("revision"))}
    try:
        busy = circleci_busy_commits(gh, shas)
    except request_util.REQUEST_ERRORS as e:
        print(
            f"{label}: failed to find the states of CircleCI checks, so examining every recent"
            f" CircleCI pipeline: {request_util.failure(e)}",
            file=sys.stderr,
        )
        return pipelines
    return [
        p
        for p in pipelines
        if (sha := p.api_pipeline["vcs"].get("revision")) is None or sha in busy
    ]


def redundant_circleci_workflows(
    label: str, pipelines: Iterable[CircleciPipeline]
) -> list[StaleBuild]:
    """Return the redundant unfinished workflows of the given CircleCI pipelines.

    Args:
        label: the label of the pipelines' repository.
        pipelines: the CircleciPipelines of a repository, such as those that
            active_circleci_pipelines returns.

    Returns:
        The StaleBuild of each redundant workflow.
    """
    # A pipeline's workflows can be redundant only if its branch has another pipeline.
    pipelines = list(pipelines)
    counts = collections.Counter((p.project, p.branch) for p in pipelines)
    pipelines = [p for p in pipelines if counts[p.project, p.branch] > 1]
    # the CircleciWorkflow of each unfinished workflow
    workflows = [
        CircleciWorkflow(p, w)
        for p, pipeline_workflows in zip(
            pipelines,
            concurrently(lambda p: unfinished_workflows(p.api_pipeline["id"]), pipelines),
            strict=True,
        )
        for w in pipeline_workflows
    ]
    return [
        StaleBuild(
            branch_subject(label, w.pipeline.branch),
            Build.from_circleci_workflow(
                w.api_workflow["status"], w.api_workflow["id"], w.api_workflow["name"]
            ),
            f", made redundant by workflow {latest.api_workflow['id']}",
        )
        for w, latest in superseded(
            workflows,
            lambda w: (w.pipeline.project, w.pipeline.branch, w.api_workflow["name"]),
            lambda w: (w.pipeline.api_pipeline["number"], w.api_workflow["created_at"]),
            lambda w: w.pipeline.api_pipeline["vcs"].get("revision"),
            lambda w: w.api_workflow["status"] in CIRCLECI_SUPERSEDING,
        )
    ]


def circleci_pipeline_builds(pipeline: str) -> list[Build]:
    """Return the Builds of the unfinished workflows of the given CircleCI pipeline.

    Args:
        pipeline: a pipeline's id, a UUID such as "5034460f-c7c4-4c43-9457-de07e2029e7b"
            (not its number, such as 7 in a pipeline's URL).

    Returns:
        The Build of each unfinished workflow of the pipeline.
    """
    return [
        Build.from_circleci_workflow(w["status"], w["id"], w["name"])
        for w in unfinished_workflows(pipeline)
    ]


def circleci_candidates(label: str, pipelines: Iterable[CircleciPipeline]) -> list[Candidate]:
    """Return the Candidates of the given CircleCI pipelines.

    Args:
        label: the label of the pipelines' repository.
        pipelines: the CircleciPipelines of a repository, such as those that
            active_circleci_pipelines returns.

    Returns:
        The Candidate of each pipeline among pipelines, except a pipeline of a tag.
    """
    result = []
    for p in pipelines:
        vcs = p.api_pipeline["vcs"]
        branch = vcs.get("branch")
        if vcs.get("tag") or not branch:
            continue
        match = PULL_BRANCH_RE.fullmatch(branch)
        result.append(
            Candidate(
                branch_subject(label, branch),
                None if match else branch,
                int(match[1]) if match else None,
                vcs.get("revision"),
                functools.partial(circleci_pipeline_builds, p.api_pipeline["id"]),
            )
        )
    return result


def unfinished_runs(gh: str) -> RunsByBranch:
    """Return the runs in the GitHub repository gh that have not completed.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        The unfinished runs, as a RunsByBranch.
    """
    # GitHub's API takes one status per query.  A run whose status changes between the
    # queries can appear in the results of two of them, so the runs are keyed by run id.
    # A run id is an integer, such as 123 in "https://github.com/ORG/REPO/actions/runs/123".
    runs = {}  # run id -> run
    for pages in concurrently(
        lambda status: request_util.gh_api(
            f"repos/{gh}/actions/runs?status={status}&per_page=100", paginate=True
        ),
        GITHUB_UNFINISHED_STATUSES,
    ):
        for page in pages:
            for r in page["workflow_runs"]:
                runs[r["id"]] = r
    result: RunsByBranch = {}
    for r in runs.values():
        owner = run_owner(r)
        # GitHub logins are case-insensitive.
        key = RunBranch(owner and owner.lower(), r["head_branch"])
        result.setdefault(key, []).append(r)
    return result


def run_owner(r: dict[str, Any]) -> str | None:
    """Return the owner of the repository that is tested by run r.

    Args:
        r: a run, as a dict parsed from the GitHub API's JSON, with keys such as "id",
            "status", and "html_url".

    Returns:
        The owner's login, or None if the repository is gone.
    """
    return (r["head_repository"] or {}).get("owner", {}).get("login")


def redundant_runs(label: str, gh: str, runs: RunsByBranch) -> list[StaleBuild]:
    """Return the redundant unfinished GitHub Actions runs in the GitHub repository gh.

    Args:
        label: the repository's label.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        runs: the repository's unfinished runs, as unfinished_runs returns them.

    Returns:
        The StaleBuild of each redundant run.
    """
    result = []
    for key, branch_runs in runs.items():
        if not key[0]:  # Runs of different deleted forks are indistinguishable.
            continue
        for r, latest in superseded(
            [r for r in branch_runs if r["event"] in GITHUB_PUSH_OR_PR_EVENTS],
            operator.itemgetter("workflow_id", "event"),
            # created_at is in whole seconds, so the id orders runs created in the same second.
            operator.itemgetter("created_at", "id"),
            operator.itemgetter("head_sha"),
            lambda r: r["status"] in GITHUB_SUPERSEDING,
        ):
            result.append(
                StaleBuild(
                    run_branch_subject(label, gh, key),
                    Build.from_github_actions_run(gh, r),
                    f", made redundant by run {latest['id']}",
                )
            )
    return result


def run_branch_subject(label: str, gh: str, key: RunBranch) -> str:
    """Return the name of the given branch of a GitHub Actions run.  Used for diagnostics.

    Args:
        label: the label of the run's repository.
        gh: the GitHub slug of the run's repository, such as "ORG/REPO".
        key: a RunBranch, whose owner is not None.

    Returns:
        The label and the branch, such as "daikon main", with the branch preceded by its
        owner, as in "daikon fork:main", if the branch is in a fork.
    """
    owner, branch = key
    name = branch if owner == repo_owner(gh) else f"{owner}:{branch}"
    return f"{label} {name}"


def repo_owner(gh: str) -> str:
    """Return the owner of the given GitHub repository, in lower case.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        The lowercase ORG of gh, such as "plume-lib".
    """
    return gh.split("/", maxsplit=1)[0].lower()


def run_candidates(label: str, gh: str, runs: RunsByBranch) -> list[Candidate]:
    """Return the Candidates of the unfinished GitHub Actions runs in the GitHub repository gh.

    Args:
        label: the repository's label.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        runs: the repository's unfinished runs, as unfinished_runs returns them.

    Returns:
        The Candidate of each run that a push or a pull request started, except a run of a
        deleted fork.
    """
    result = []
    for key, branch_runs in runs.items():
        owner, run_branch = key
        if not owner:  # A run of a deleted fork names no PR.
            continue
        for r in branch_runs:
            if r["event"] == "push" and owner == repo_owner(gh):
                branch, pr, created = run_branch, None, None
            elif r["event"] == "pull_request":
                branch, pr = None, PrHead(owner, run_branch)
                created = dt.datetime.fromisoformat(r["created_at"])
            else:
                continue
            result.append(
                Candidate(
                    run_branch_subject(label, gh, key),
                    branch,
                    pr,
                    r["head_sha"],
                    functools.partial(list, [Build.from_github_actions_run(gh, r)]),
                    might_be_tag=branch is not None,
                    pr_run_created=created,
                )
            )
    return result


# A GraphQL selection, on a pull request, of the fields that pr_facts reads.
PR_FACTS_SELECTION = "number state headRefOid closedAt headRepositoryOwner { login }"
# A GraphQL selection, on a git ref, of the commit that the ref names; for an annotated
# tag, of both the tag object and the commit that the tag names.
REF_COMMIT_SELECTION = "target { oid ... on Tag { target { oid } } }"
# The most PRs whose head branch has a given name that ref_facts reads.
PRS_PER_BRANCH = 50
# The most branches and PRs that one GraphQL request of ref_facts asks about.
REF_FACTS_CHUNK = 20


def pr_facts(node: dict[str, Any]) -> PrFacts:
    """Return the PrFacts of the given pull request.

    Args:
        node: a pull request, as a dict parsed from the JSON of a GitHub GraphQL response,
            with the fields of PR_FACTS_SELECTION, such as "number" and "state".

    Returns:
        The PrFacts of the pull request.
    """
    closed_at = node["closedAt"]
    return PrFacts(
        node["number"],
        ((node["headRepositoryOwner"] or {}).get("login") or "").lower(),
        node["state"],
        node["headRefOid"],
        dt.datetime.fromisoformat(closed_at) if closed_at else None,
    )


def ref_commit(ref: dict[str, Any] | None) -> str | None:
    """Return the SHA of the commit that the given git ref names.

    Args:
        ref: a git ref, as a dict parsed from the JSON of a GitHub GraphQL response, with
            the fields of REF_COMMIT_SELECTION; or None if there is no such ref.

    Returns:
        The SHA of the commit that ref names, or None if ref is None.
    """
    if ref is None:
        return None
    target = ref["target"]
    return (target.get("target") or target)["oid"]


def reports_only_missing_prs(output: str | None, aliases: set[str]) -> bool:
    """Return True if the given GitHub GraphQL response has data and reports only missing PRs.

    Args:
        output: the standard output of a `gh api graphql` command that failed, such as
            '{"data": {"repository": {"n0": null}}, "errors": [...]}'.
        aliases: the aliases, such as "n0", of the query's pullRequest fields, each of
            which is a field of the query's repository field.

    Returns:
        True if output is a JSON object with data, and with errors each of which has type
        NOT_FOUND and is about one of aliases.
    """
    try:
        response = json.loads(output or "")
    except json.JSONDecodeError:
        return False
    if not isinstance(response, dict) or not response.get("data"):
        return False
    paths = [["repository", alias] for alias in aliases]
    errors = response.get("errors") or []
    return bool(errors) and all(
        isinstance(error, dict) and error.get("type") == "NOT_FOUND" and error.get("path") in paths
        for error in errors
    )


def ref_facts(gh: str, branches: Iterable[str], numbers: Iterable[int]) -> RefFacts:
    """Return what GitHub reports about the given branch names and PRs of gh.

    This function makes one GraphQL request per REF_FACTS_CHUNK branch names and PRs.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        branches: branch names, such as "main".
        numbers: the numbers of PRs of gh, such as 555.

    Returns:
        A RefFacts, whose branches has an entry for each of branches, and whose prs has an
        entry for each of numbers that is the number of a PR.
    """
    owner, name = gh.split("/")
    items: list[str | int] = [*sorted(set(branches)), *sorted(set(numbers))]
    chunks = [items[i : i + REF_FACTS_CHUNK] for i in range(0, len(items), REF_FACTS_CHUNK)]

    def query(chunk: list[str | int]) -> dict[str, Any]:
        """Return GitHub's report about the given branch names and PRs.

        Args:
            chunk: some branch names and PR numbers.

        Returns:
            The "repository" of the response, as a dict parsed from the JSON of a GitHub
            GraphQL response, which maps "hI", "tI", and "pI" to the branch, the tag, and
            the PRs of the branch name chunk[I], and "nI" to the PR whose number is chunk[I].
        """
        fields = []
        for i, item in enumerate(chunk):
            if isinstance(item, int):
                fields.append(f" n{i}: pullRequest(number: {item}) {{ {PR_FACTS_SELECTION} }}")
                continue
            heads, tags = (json.dumps(f"refs/{kind}/{item}") for kind in ("heads", "tags"))
            fields.append(
                f" h{i}: ref(qualifiedName: {heads}) {{ {REF_COMMIT_SELECTION} }}"
                f" t{i}: ref(qualifiedName: {tags}) {{ {REF_COMMIT_SELECTION} }}"
                f" p{i}: pullRequests(headRefName: {json.dumps(item)}, first: {PRS_PER_BRANCH},"
                " orderBy: {field: CREATED_AT, direction: DESC})"
                f" {{ nodes {{ {PR_FACTS_SELECTION} }} }}"
            )
        q = (
            f"{{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)})"
            f" {{{''.join(fields)} }} }}"
        )
        try:
            output = request_util.run(["gh", "api", "graphql", "-f", f"query={q}"])
        except subprocess.CalledProcessError as e:
            # A PR number that names no PR, such as one that another repository's CircleCI
            # project reports, makes `gh` fail, though GitHub reports the other fields.
            pr_aliases = {f"n{i}" for i, item in enumerate(chunk) if isinstance(item, int)}
            if not reports_only_missing_prs(e.stdout, pr_aliases):
                raise
            output = e.stdout
        return request_util.json_object(json.loads(output), q)["data"]["repository"]

    result = RefFacts({}, {})
    for chunk, repository in zip(chunks, concurrently(query, chunks), strict=True):
        for i, item in enumerate(chunk):
            if isinstance(item, int):
                if repository[f"n{i}"] is not None:
                    result.prs[item] = pr_facts(repository[f"n{i}"])
            else:
                result.branches[item] = BranchFacts(
                    ref_commit(repository[f"h{i}"]),
                    ref_commit(repository[f"t{i}"]),
                    [pr_facts(node) for node in repository[f"p{i}"]["nodes"]],
                )
    return result


def closed_pr_reason(prs: list[PrFacts]) -> str | None:
    """Return why builds are stale because the given PRs that they test are closed.

    Args:
        prs: a list of the PRs that some builds test, none of which is open, most recently
            created first.

    Returns:
        A reason, as a suffix for output, such as ", whose PR #555 was landed", or None if
        prs is empty.
    """
    if not prs:
        return None
    pr = prs[0]
    return f", whose PR #{pr.number} was {'landed' if pr.state == 'MERGED' else 'closed'}"


def outdated_reason(
    candidate: Candidate,
    facts: RefFacts,
    owner: str,
    shared_branches: Callable[[], set[str] | None],
    tested: set[tuple[str | None, str]],
) -> str | None:
    """Return why the given candidate's builds are stale, ignoring whether they are redundant.

    Args:
        candidate: a Candidate.
        facts: what GitHub reports about the candidate's branch or PR, as ref_facts returns
            it.
        owner: the lowercase owner of the candidate's repository, such as "plume-lib".
        shared_branches: a function of no arguments that returns the repository's shared
            branches (its default branch, its protected branches, and the base branch of
            each of its open PRs), or None if GitHub does not report them.
        tested: the commits that the repository's unfinished builds test, as a set that
            holds a pair (branch, SHA) for each push build, such as ("main", "1a2b3c..."),
            and a pair (None, SHA) for each PR build.

    Returns:
        A reason, as a suffix for output, such as ", whose branch was deleted", or None if
        the candidate's builds are not stale for the reasons that this function checks.
    """
    sha = candidate.sha
    if candidate.branch is not None:
        branch = facts.branches[candidate.branch]
        if sha is not None and sha == branch.tag:  # A build of a tag.
            return None
        if branch.head is None:
            if branch.tag is not None:
                # A build of a tag of a commit that the tag no longer names is not stale.
                return None
            if not candidate.might_be_tag:
                return ", whose branch was deleted"
            # The build might be of a deleted tag, so only a closed PR makes it stale.
        elif sha is None:  # Nothing shows that the branch has moved on.
            return None
        elif sha != branch.head:
            # If an unfinished build tests the head commit, only redundancy can make this
            # build stale, and a build of the head that waits, as for an approval, does not.
            if (candidate.branch, branch.head) in tested:
                return None
            return f", whose commit is not the head of {candidate.branch}"
        shared = shared_branches()
        if shared is None or candidate.branch in shared:
            return None
        prs = [pr for pr in branch.prs if pr.owner == owner]
        if any(pr.state == "OPEN" for pr in prs):
            return None
        return closed_pr_reason([pr for pr in prs if pr.head_sha == sha])
    if isinstance(candidate.pr, PrHead):
        pr_owner, pr_branch = candidate.pr
        prs = [pr for pr in facts.branches[pr_branch].prs if pr.owner == pr_owner]
    else:
        prs = [facts.prs[candidate.pr]] if candidate.pr in facts.prs else []
    open_prs = [pr for pr in prs if pr.state == "OPEN"]
    if not open_prs:
        created = candidate.pr_run_created
        if created is not None:
            # Only an event of a closed PR, such as its closing, started a run after the PR closed.
            prs = [pr for pr in prs if pr.closed_at is None or pr.closed_at > created]
        return closed_pr_reason(prs)
    if sha is None or any(pr.head_sha == sha for pr in open_prs):
        return None
    if any((None, pr.head_sha) in tested for pr in open_prs):  # As for a push build.
        return None
    return f", whose commit is not the head of #{open_prs[0].number}"


def outdated_builds(
    label: str, gh: str, prs: dict[int, dict[str, Any]], candidates: list[Candidate]
) -> list[StaleBuild]:
    """Return the builds of the given candidates that are stale, ignoring redundancy.

    A candidate that tests the head commit of an open PR among prs is not stale, so GitHub
    is not asked about it.

    Args:
        label: the label of the candidates' repository; used for diagnostics.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        prs: gh's open PRs, as stale_builds takes them.
        candidates: the Candidates of gh's unfinished builds.

    Returns:
        The StaleBuild of each stale build, whose reason is not that the build is
        redundant.
    """
    owner = repo_owner(gh)
    # the commits that the builds test, as outdated_reason takes them
    tested = {(c.branch, c.sha) for c in candidates if c.sha is not None}
    # the lowercase owner, head branch, and head commit of each open PR
    open_heads = {(pr["owner"].lower(), pr["headRefName"], pr["headRefOid"]) for pr in prs.values()}
    # the number and head commit of each open PR
    open_numbers = {(n, pr["headRefOid"]) for n, pr in prs.items()}

    def tests_open_pr_head(c: Candidate) -> bool:
        """Return True if the given candidate tests the head commit of one of the open PRs.

        Args:
            c: a Candidate.

        Returns:
            True if c's commit is the head commit of an open PR among prs that c tests:  for
            a push build, an open PR whose head branch is c's branch.
        """
        if c.branch is not None:
            return (owner, c.branch, c.sha) in open_heads
        if isinstance(c.pr, PrHead):
            return (*c.pr, c.sha) in open_heads
        return (c.pr, c.sha) in open_numbers

    candidates = [c for c in candidates if not tests_open_pr_head(c)]
    if not candidates:
        return []
    try:
        facts = ref_facts(
            gh,
            [branch for c in candidates if (branch := c.facts_branch()) is not None],
            [c.pr for c in candidates if isinstance(c.pr, int)],
        )
    except request_util.REQUEST_ERRORS as e:
        report_failure(
            f"{label}: failed to find the branches and PRs of builds: {request_util.failure(e)}"
        )
        return []

    @functools.cache
    def shared_branches() -> set[str] | None:
        """Return gh's shared branches, or None if GitHub does not report them.

        Returns:
            gh's default branch, its protected branches, and the base branch of each open PR
            among prs; or None if GitHub does not report them, in which case this function
            reports the failure.
        """
        try:
            return {
                # GitHub's default branch, even if the config overrides it.
                pr_status.github_default_branch(gh),
                *github_protected_branches(gh),
                *(pr["baseRefName"] for pr in prs.values()),
            }
        except request_util.REQUEST_ERRORS as e:
            report_failure(
                f"{label}: failed to find the default and protected branches:"
                f" {request_util.failure(e)}"
            )
            return None

    outdated = [
        (c, reason)
        for c in candidates
        if (reason := outdated_reason(c, facts, owner, shared_branches, tested)) is not None
    ]

    def stale(item: tuple[Candidate, str]) -> list[StaleBuild]:
        """Return the StaleBuilds of the given outdated candidate.

        Args:
            item: a Candidate and why its builds are stale.

        Returns:
            The StaleBuild of each of the candidate's unfinished builds, or the empty list
            if the CI service does not provide them, in which case this function reports the
            failure.
        """
        c, reason = item
        try:
            return [StaleBuild(c.subject, build, reason) for build in c.builds()]
        except request_util.REQUEST_ERRORS as e:
            report_failure(
                f"{c.subject}: failed to find unfinished builds: {request_util.failure(e)}"
            )
            return []

    return [build for builds in concurrently(stale, outdated) for build in builds]


def stale_builds(
    label: str, gh: str, prs: dict[int, dict[str, Any]], runs: RunsByBranch
) -> list[StaleBuild]:
    """Return the stale builds of the GitHub repository gh.

    Args:
        label: the repository's label.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        prs: gh's open PRs, as a map from each PR's number, such as 555, to the PR, as a
            dict made from the JSON of `gh pr list`, with keys "headRefName", "headRefOid",
            "baseRefName", and "owner" (the login of the owner of the PR's head
            repository).  The head commits of the 5 most recently created ones show which
            Azure Pipelines projects build gh.
        runs: the repository's unfinished GitHub Actions runs, as unfinished_runs returns
            them.

    Returns:
        The StaleBuild of each stale build.  A build that is stale for more than one reason
        can appear more than once.
    """
    redundant: list[StaleBuild] = []
    candidates: list[Candidate] = []
    try:
        urls = check_urls(gh, ["HEAD", *(prs[n]["headRefOid"] for n in sorted(prs)[-5:])])
    except request_util.REQUEST_ERRORS as e:
        report_failure(
            f"{label}: failed to find the Azure Pipelines and CircleCI projects:"
            f" {request_util.failure(e)}"
        )
        urls = {"HEAD": []}
    for org, project in sorted(azure_projects(url for u in urls.values() for url in u)):
        project_redundant, project_candidates = azure_builds_or_report(label, gh, org, project)
        redundant += project_redundant
        candidates += project_candidates
    try:
        pipelines = active_circleci_pipelines(label, gh, circleci_projects(gh, urls["HEAD"]))
        redundant += redundant_circleci_workflows(label, pipelines)
        candidates += circleci_candidates(label, pipelines)
    except request_util.REQUEST_ERRORS as e:
        report_failure(
            f"{label}: failed to find stale CircleCI workflows: {request_util.failure(e)}"
        )
    redundant += redundant_runs(label, gh, runs)
    candidates += run_candidates(label, gh, runs)
    return redundant + outdated_builds(label, gh, prs, candidates)


def open_prs(gh: str) -> dict[int, dict[str, Any]]:
    """Return the open PRs of the GitHub repository gh.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        gh's open PRs (at most pr_status.PR_LIMIT of them), as stale_builds takes them.
    """
    fields = "number,headRefName,headRefOid,headRepositoryOwner,baseRefName"
    cmd = ["gh", "pr", "list", "-R", gh, "--state", "open", "--limit", str(pr_status.PR_LIMIT)]
    result = {}
    for pr in json.loads(request_util.run([*cmd, "--json", fields])):
        pr["owner"] = (pr.get("headRepositoryOwner") or {}).get("login", "")
        result[pr["number"]] = pr
    return result


def open_prs_or_report(label: str, gh: str) -> dict[int, dict[str, Any]] | None:
    """Return the open PRs of the GitHub repository gh, reporting any failure.

    Args:
        label: the repository's label; used for diagnostics.
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        gh's open PRs, as open_prs returns them, or None if GitHub does not provide them, in
        which case this function reports the failure.
    """
    try:
        return open_prs(gh)
    except request_util.REQUEST_ERRORS as e:
        report_failure(f"{label}: failed to find the open PRs: {request_util.failure(e)}")
        return None


def unfinished_runs_or_report(label: str, gh: str) -> RunsByBranch:
    """Return the runs in the GitHub repository gh that have not completed, reporting any failure.

    Args:
        label: the repository's label; used for diagnostics.
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        The unfinished runs, as unfinished_runs returns them, or an empty RunsByBranch if
        GitHub does not provide them, in which case this function reports the failure.
    """
    try:
        return unfinished_runs(gh)
    except request_util.REQUEST_ERRORS as e:
        report_failure(
            f"{label}: failed to find unfinished GitHub Actions runs: {request_util.failure(e)}"
        )
        return {}


class Cancellations:
    """The builds to cancel, each of which is reported when it is added."""

    def __init__(self, dry_run: bool) -> None:
        """Create a Cancellations with no builds.

        Args:
            dry_run: True if the builds should be reported but not cancelled.
        """
        self.dry_run = dry_run
        # the key attribute of each Build -> what the build tests, and the Build
        self.builds: dict[tuple, tuple[str, Build]] = {}

    def add(self, subject: str, build: Build, reason: str = "") -> None:
        """Report and add the given build, unless a build with the same key was added.

        Args:
            subject: what the build tests, such as a PR or a branch; used in output.
            build: a Build.
            reason: why the build is cancelled, as a suffix for output, such as
                ", made redundant by run 123".
        """
        if build.key in self.builds:
            return
        action = "would cancel" if self.dry_run else "cancelling"
        print(f"{subject}: {action} {build.status} {build.description}{reason}")
        self.builds[build.key] = (subject, build)

    def add_stale(self, builds: Iterable[StaleBuild]) -> None:
        """Report and add the given stale builds, except those already added.

        Args:
            builds: StaleBuilds.
        """
        for b in builds:
            self.add(b.subject, b.build, b.reason)

    def cancel(self) -> None:
        """Cancel the builds, reporting any failure, unless this is a dry run."""
        if not self.dry_run:
            concurrently(lambda item: item[1].cancel(item[0]), list(self.builds.values()))


def dry_run_option(doc: str | None) -> bool:
    """Return True if the command line gives --dry-run, the only option that it can give.

    If the command line is not valid, this prints a usage message and exits.

    Args:
        doc: a program's docstring, whose first line describes the program in its help
            message, or None if Python strips docstrings, as with `python -OO`.

    Returns:
        True if the command line gives --dry-run (or -n).
    """
    description = doc.splitlines()[0] if doc else None
    parser = argparse.ArgumentParser(prog=PROGRAM, description=description)
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="report the builds but do not cancel them"
    )
    return parser.parse_args().dry_run


def main() -> None:
    """Cancel the stale builds.

    With --dry-run, report them instead.
    """
    cancellations = Cancellations(dry_run_option(__doc__))
    try:
        cfg = pr_status.load_config(PROGRAM)
    except request_util.REQUEST_ERRORS as e:
        sys.exit(f"{PROGRAM}: failed to read the pr-status config: {request_util.failure(e)}")
    for name in cfg["order"]:
        label, gh = cfg["repos"][name]["label"], cfg["repos"][name]["gh"]
        prs = open_prs_or_report(label, gh)
        if prs is not None:
            runs = unfinished_runs_or_report(label, gh)
            cancellations.add_stale(stale_builds(label, gh, prs, runs))
    cancellations.cancel()
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
