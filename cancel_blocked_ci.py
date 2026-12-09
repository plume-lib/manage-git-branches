"""Cancel the unfinished CI builds of blocked PRs, and stale CI builds.

Usage (run in the directory that holds the working copy directories):
  cancel-blocked-ci             # cancel the builds
  cancel-blocked-ci --dry-run   # report the builds that would be cancelled (alias: -n)

A blocked PR is one that depends on another open PR.

The builds of a blocked PR are those of its head branch that the PR or a push
started.  If the head branch is a shared branch, they are only the builds that
the PR started.  A shared branch is the repository's default branch (as for a PR
that merges the default branch into a release branch), a protected branch, the
base branch of an open PR, or the head branch of an open PR that is not blocked.
A base branch is shared because it can be a long-lived branch, such as
"develop", whose push builds are its own CI.  So in a stack of PRs that target
each other, the push builds of a blocked PR whose head branch is the base of
another open PR are not cancelled.

The script also cancels the builds that cancel-stale-ci cancels, in every
repository that the config describes.  See `cancel_stale_ci.py`.  In a repository
whose open PRs pr-status cannot read or analyze, the script cancels only the stale
builds, and it reports the failure.

The supported CI systems are Azure Pipelines, CircleCI, and GitHub Actions.  For
Azure Pipelines and CircleCI, only the builds of each blocked PR's head commit
are cancelled.

Cancelling a build requires credentials, as described in `ci_build.py`.

The exit status is 1 if finding or cancelling any build failed, and 0 otherwise.

"""

from __future__ import annotations

import contextlib
import functools
import pathlib
import sys
from typing import TYPE_CHECKING, Any, NamedTuple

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

import cancel_stale_ci

if TYPE_CHECKING:
    from collections.abc import Iterable

PROGRAM = cancel_stale_ci.PROGRAM


class BlockedPr(NamedTuple):
    """A blocked PR.

    Attributes:
        name: how output names the PR, as cancel_stale_ci.pr_name makes it, such as "daikon #555".
        pr: a PR, as a dict that pr-status makes from the JSON of `gh pr list`, with
            keys such as "number", "headRefName", "headRefOid", and "owner".
    """

    name: str
    pr: dict


class RepoBlockedPrs(NamedTuple):
    """The blocked PRs of a repository.

    Attributes:
        label: the name of the repository in output, such as "daikon".
        gh: a repository's GitHub slug, such as "ORG/REPO".
        prs: the BlockedPr of each of the repository's blocked PRs.
        pr_shared_branches: the branches of the repository that its open PRs make
            shared:  the base branch of each open PR, such as "main", and the head branch
            of each open PR that is not blocked and whose head branch is in the
            repository.
        open_prs: the repository's open PRs, as cancel_stale_ci.stale_builds takes them.
    """

    label: str
    gh: str
    prs: list[BlockedPr]
    pr_shared_branches: set[str]
    open_prs: dict[int, dict[str, Any]]


def blocked_prs(cfg: dict[str, Any]) -> list[RepoBlockedPrs]:
    """Return the blocked PRs, as pr-status computes them from its config cfg.

    Args:
        cfg: a pr-status config, as pr_status.load_config returns it.

    Returns:
        A list of the RepoBlockedPrs of each repository, in the order that cfg gives.  For a
        repository whose open PRs pr-status cannot read or analyze, this function reports
        the failure, which makes the exit status 1, and the RepoBlockedPrs names no blocked
        PR.  If cancel_stale_ci cannot read that repository's open PRs either, the list
        omits the repository.
    """
    models = pr_status.load_models(cfg, pairwise=False)
    omitted = pr_status.omitted_repositories(cfg, models)
    models_by_name = {m.repo.name: m for m in models}
    result = []
    for name in cfg["order"]:
        if name in omitted:
            label, gh = cfg["repos"][name]["label"], cfg["repos"][name]["gh"]
            cancel_stale_ci.report_failure(
                f"{label}: failed to find the blocked PRs, so cancelling only stale builds"
            )
            open_prs = cancel_stale_ci.open_prs_or_report(label, gh)
            if open_prs is not None:
                result.append(RepoBlockedPrs(label, gh, [], set(), open_prs))
            continue
        m = models_by_name[name]
        repo = m.repo
        blocked = list(m.blocked())
        result.append(
            RepoBlockedPrs(
                repo.label,
                repo.gh,
                [
                    BlockedPr(cancel_stale_ci.pr_name(repo.label, repo.ref(n)), repo.prs[n])
                    for n in blocked
                ],
                {pr["baseRefName"] for pr in repo.prs.values()}
                | {
                    pr["headRefName"]
                    for n, pr in repo.prs.items()
                    if n not in blocked and cancel_stale_ci.is_from_repo(repo.gh, pr)
                },
                repo.prs,
            )
        )
    return result


def is_on_shared_branch(gh: str, shared_branches: set[str], pr: dict[str, Any]) -> bool:
    """Return True if the given PR's head branch is a shared branch of its repository.

    Args:
        gh: the GitHub slug of the PR's repository, such as "ORG/REPO".
        shared_branches: the repository's shared branches, such as "main", whose builds
            serve more than one PR.
        pr: a PR, as a dict that pr-status makes from the JSON of `gh pr list`, with
            keys such as "number", "headRefName", and "owner".

    Returns:
        True if the PR's head branch is one of the shared branches.
    """
    return cancel_stale_ci.is_from_repo(gh, pr) and pr["headRefName"] in shared_branches


def pr_branches(gh: str, shared_branches: set[str], pr: dict[str, Any]) -> set[str]:
    """Return the branches whose builds are for the given PR.

    Args:
        gh: the GitHub slug of the PR's repository, such as "ORG/REPO".
        shared_branches: the repository's shared branches, such as "main", whose builds
            serve more than one PR.
        pr: a PR, as a dict that pr-status makes from the JSON of `gh pr list`, with
            keys such as "number", "headRefName", and "owner".

    Returns:
        A set of the branches, named as cancel_stale_ci.branch_name names them.
    """
    result = {f"pull/{pr['number']}"}
    if cancel_stale_ci.is_from_repo(gh, pr) and pr["headRefName"] not in shared_branches:
        result.add(pr["headRefName"])
    return result


def circleci_pipeline_workflows(
    subject: str, project: str, sha: str, branches: set[str]
) -> list[dict[str, Any]]:
    """Return the unfinished workflows of the given CircleCI project's pipelines of commit sha.

    Only the pipelines that cancel_stale_ci.recent_pipelines returns count:  those from
    the past day that a push or a pull request started.  Of those, only the ones on the
    branches count.  If listing the project's pipelines, or a pipeline's workflows, fails,
    this prints a warning and omits the workflows that it could not list.

    Args:
        subject: what the commit's builds test, such as a PR; used for diagnostics.
        project: a CircleCI project slug, such as "gh/ORG/REPO".
        sha: the SHA of a commit in the project's repository, 40 hexadecimal digits such
            as "441626b0c1d5e8f2a3b4c5d6e7f8091a2b3c4d5e".
        branches: branches, named as cancel_stale_ci.branch_name names them.

    Returns:
        The unfinished workflows, each as a dict parsed from the CircleCI API's JSON, with
        keys such as "id", "name", and "status".
    """
    try:
        pipelines = [
            p
            for p in cancel_stale_ci.recent_pipelines(project)
            if p.api_pipeline["vcs"].get("revision") == sha
            and cancel_stale_ci.branch_name(p.branch) in branches
        ]
    except request_util.REQUEST_ERRORS as e:
        print(
            f"{subject}: failed to list the pipelines of {project}: {request_util.failure(e)}",
            file=sys.stderr,
        )
        return []

    def workflows(p: cancel_stale_ci.CircleciPipeline) -> list[dict[str, Any]]:
        """Return the unfinished workflows of the given pipeline.

        Args:
            p: a CircleciPipeline.

        Returns:
            The unfinished workflows, or the empty list if listing them fails.
        """
        try:
            return cancel_stale_ci.unfinished_workflows(p.api_pipeline["id"])
        except request_util.REQUEST_ERRORS as e:
            print(
                f"{subject}: failed to list the workflows of pipeline"
                f" {p.api_pipeline['number']} of {project}: {request_util.failure(e)}",
                file=sys.stderr,
            )
            return []

    return [w for p in pipelines for w in workflows(p)]


def circleci_workflows_of_jobs(
    subject: str, jobs: Iterable[cancel_stale_ci.Check], known: Iterable[str]
) -> list[cancel_stale_ci.Build]:
    """Return the CircleCI workflows that contain the given jobs, except the known workflows.

    A job's URL, such as "https://circleci.com/gh/ORG/REPO/123", gives the job's project
    and number but not the id of the workflow that contains the job.  Looking up one job's
    workflow and then listing the workflow's jobs takes two requests per workflow, rather
    than one request per job.  A job of a known workflow is not looked up, which costs one
    request per known workflow.

    Args:
        subject: what the jobs test, such as a PR; used for diagnostics.
        jobs: Checks of CircleCI jobs of one project, whose URLs do not contain their
            workflows' ids.
        known: the ids of workflows of the jobs' project, UUIDs such as
            "5034460f-c7c4-4c43-9457-de07e2029e7b", that the result omits.

    Returns:
        The Build of each workflow that contains one of the jobs and is not known.
    """
    known = set(known)
    found = set()  # the number of each job whose workflow is known or in the result

    def add_jobs(workflow: str) -> None:
        """Add the numbers of the jobs of the given workflow to found.

        If listing the workflow's jobs fails, this adds nothing, so the workflow's jobs are
        looked up one by one.

        Args:
            workflow: a workflow's id, a UUID such as
                "5034460f-c7c4-4c43-9457-de07e2029e7b".
        """
        with contextlib.suppress(*request_util.REQUEST_ERRORS):
            found.update(
                j["job_number"]
                for j in ci_build.circleci_items(f"/v2/workflow/{workflow}/job")
                if "job_number" in j
            )

    for workflow in known:
        add_jobs(workflow)
    result = []
    failures = []
    for status, name, url in jobs:
        parsed = ci_build.CircleciUrlParts.from_url(url)
        if parsed is None or parsed.job in found:
            continue
        try:
            workflow = parsed.lookup_workflow()
        except request_util.REQUEST_ERRORS as e:
            failures.append(e)
            continue
        if workflow is None:
            cancel_stale_ci.report_failure(f"{subject}: no CircleCI workflow found for {url}")
            continue
        if workflow in known:
            continue
        known.add(workflow)
        result.append(cancel_stale_ci.Build.from_circleci_workflow(status, workflow, name))
        add_jobs(workflow)
    if failures:
        cancel_stale_ci.report_failure(
            f"{subject}: failed to look up {len(failures)} CircleCI job(s):"
            f" {request_util.failure(failures[0])}"
        )
    return result


def blocked_pr_runs(
    pr: dict[str, Any], runs: cancel_stale_ci.RunsByBranch, on_shared_branch: bool
) -> list[dict[str, Any]]:
    """Return the unfinished GitHub Actions runs of the given blocked PR.

    The runs of the PR are the runs of its head branch that the PR or a push started.
    If the head branch is a shared branch, they are only the runs that the PR started.
    A run that another open PR with the same head branch started is indistinguishable
    from a run that this PR started.

    Args:
        pr: a PR, as a dict that pr-status makes from the JSON of `gh pr list`, with
            keys such as "number", "headRefName", and "owner".
        runs: the unfinished runs of the PR's repository, as
            cancel_stale_ci.unfinished_runs returns them.
        on_shared_branch: True if the PR's head branch is a shared branch, as
            is_on_shared_branch determines.

    Returns:
        A list of the runs.
    """
    events = {"pull_request"} if on_shared_branch else {"pull_request", "push"}
    branch_runs = runs.get(cancel_stale_ci.RunBranch(pr["owner"].lower(), pr["headRefName"]), [])
    return [r for r in branch_runs if r["event"] in events]


def unfinished_other_builds(
    subject: str, gh: str, sha: str, branches: set[str]
) -> list[cancel_stale_ci.Build]:
    """Return the unfinished Azure Pipelines and CircleCI builds of sha on the given branches.

    This function finds the builds through the check runs and commit statuses of commit
    sha, which are GitHub's only record of a repository's Azure Pipelines and CircleCI
    builds.  It omits GitHub Actions runs, because GitHub's API lists a repository's
    unfinished runs directly (see cancel_stale_ci.unfinished_runs), including those of
    earlier commits of a branch.

    Args:
        subject: what the builds test, such as a PR; used for diagnostics.
        gh: a repository's GitHub slug, such as "ORG/REPO".
        sha: the SHA of a commit in that repository.
        branches: branches, named as cancel_stale_ci.branch_name names them.

    Returns:
        The unfinished Builds.
    """
    builds: dict[tuple, cancel_stale_ci.Build] = {}  # the key attribute of each Build -> the Build

    def add(build: cancel_stale_ci.Build) -> None:
        """Add the given Build to builds, unless builds has a Build with the same key.

        Several checks can show the same build, such as two jobs of one CircleCI workflow.

        Args:
            build: a Build.
        """
        builds.setdefault(build.key, build)

    # project slug -> the Check of each job whose URL does not contain its workflow's id
    jobs = {}
    for check in cancel_stale_ci.checks(gh, sha):
        status, name, url = check
        if status == "completed":
            continue
        if parsed := ci_build.AzureBuildUrlParts.from_url(url):
            org, project, build = parsed
            add(
                cancel_stale_ci.Build.from_azure_pipelines_build(
                    status, org, project, build, name, url
                )
            )
        elif (parsed := ci_build.CircleciUrlParts.from_url(url)) is not None:
            cancel_stale_ci.warn_if_no_circleci_token()
            workflow, project, job = parsed
            if workflow is not None:
                add(cancel_stale_ci.Build.from_circleci_workflow(status, workflow, name))
            elif project is not None and job is not None:
                jobs.setdefault(project, []).append(check)
            else:
                cancel_stale_ci.report_failure(f"{subject}: no CircleCI workflow found for {url}")
    for project, project_jobs in jobs.items():
        # The pipelines' workflows can include workflows that GitHub does not show as
        # unfinished.
        pipeline_workflows = circleci_pipeline_workflows(subject, project, sha, branches)
        for w in pipeline_workflows:
            add(cancel_stale_ci.Build.from_circleci_workflow(w["status"], w["id"], w["name"]))
        known = [w["id"] for w in pipeline_workflows]
        for build in circleci_workflows_of_jobs(subject, project_jobs, known):
            add(build)
    # The Build of each build that GitHub shows as unfinished, before its state is checked.
    candidates: list[cancel_stale_ci.Build] = list(builds.values())
    result = []
    for build, state in zip(
        candidates,
        cancel_stale_ci.concurrently(functools.partial(build_state, subject), candidates),
        strict=True,
    ):
        if state is None:  # build_state reported the failure.
            continue
        # GitHub can show a build as unfinished after it finishes.
        if state.finished:
            continue
        if state.branch is None:
            cancel_stale_ci.report_failure(
                f"{subject}: not cancelling {build.url}, whose branch is unknown"
            )
        # Other branches can be at commit sha too.
        elif cancel_stale_ci.branch_name(state.branch) in branches:
            result.append(build)
    return result


def build_state(subject: str, build: cancel_stale_ci.Build) -> cancel_stale_ci.BuildState | None:
    """Return the state of the given build.

    Args:
        subject: what the build tests, such as a PR; used for diagnostics.
        build: a Build.

    Returns:
        The build's BuildState, or None if the CI service does not provide it, in which
        case this function reports the failure.
    """
    try:
        return build.state_function()
    except request_util.REQUEST_ERRORS as e:
        cancel_stale_ci.report_failure(
            f"{subject}: failed to find the branch of {build.url}: {request_util.failure(e)}"
        )
        return None


def blocked_pr_builds(
    gh: str, shared_branches: set[str], runs: cancel_stale_ci.RunsByBranch, blocked: BlockedPr
) -> list[cancel_stale_ci.Build]:
    """Return the unfinished builds of the given blocked PR.

    Args:
        gh: the GitHub slug of the PR's repository, such as "ORG/REPO".
        shared_branches: the repository's shared branches, such as "main", whose builds
            serve more than one PR.
        runs: the repository's unfinished GitHub Actions runs, as
            cancel_stale_ci.unfinished_runs returns them.
        blocked: a BlockedPr.

    Returns:
        The unfinished Builds.
    """
    subject, pr = blocked.name, blocked.pr
    try:
        builds = unfinished_other_builds(
            subject, gh, pr["headRefOid"], pr_branches(gh, shared_branches, pr)
        )
    except request_util.REQUEST_ERRORS as e:
        cancel_stale_ci.report_failure(
            f"{subject}: failed to find Azure Pipelines and CircleCI builds:"
            f" {request_util.failure(e)}"
        )
        builds = []
    on_shared_branch = is_on_shared_branch(gh, shared_branches, pr)
    builds += (
        cancel_stale_ci.Build.from_github_actions_run(gh, r)
        for r in blocked_pr_runs(pr, runs, on_shared_branch)
    )
    return builds


def main() -> None:
    """Cancel the builds of blocked PRs and stale builds.

    With --dry-run, report them instead.
    """
    cancellations = cancel_stale_ci.Cancellations(cancel_stale_ci.dry_run_option(__doc__))
    try:
        repos = blocked_prs(pr_status.load_config(PROGRAM))
    except request_util.REQUEST_ERRORS as e:
        sys.exit(f"{PROGRAM}: failed to find the blocked PRs: {request_util.failure(e)}")
    for repo in repos:
        gh, prs = repo.gh, repo.prs
        try:
            shared_branches = (
                {
                    # GitHub's default branch, even if the config overrides it.
                    pr_status.github_default_branch(gh),
                    *cancel_stale_ci.github_protected_branches(gh),
                    *repo.pr_shared_branches,
                }
                if prs
                else set()
            )
        except request_util.REQUEST_ERRORS as e:
            cancel_stale_ci.report_failure(
                f"{repo.label}: failed to find the default and protected branches:"
                f" {request_util.failure(e)}"
            )
            shared_branches, prs = set(), []
        runs = cancel_stale_ci.unfinished_runs_or_report(repo.label, gh)
        cancellations.add_stale(cancel_stale_ci.stale_builds(repo.label, gh, repo.open_prs, runs))
        for blocked, builds in zip(
            prs,
            cancel_stale_ci.concurrently(
                functools.partial(blocked_pr_builds, gh, shared_branches, runs), prs
            ),
            strict=True,
        ):
            for build in builds:
                cancellations.add(blocked.name, build)
    cancellations.cancel()
    if cancel_stale_ci.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
