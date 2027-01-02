"""Regenerate the PR status documents in the current directory.

Usage (run in the directory that holds the documents and the working copies, which
must not itself be in a git working copy, or pass that directory with -C):
  pr-status            # snapshot, report changes, regenerate the documents
  pr-status --check    # snapshot and report changes, but write no document
  pr-status --no-documents  # like pr-status, but write no document (only the snapshot)
  pr-status --print-document  # print the dependency document's file name, and exit
  pr-status --print-config    # print the config, with its defaults filled in, and exit
  pr-status --print-conflicting-push-chains  # print the chains with conflicts, and exit
  pr-status --print-missing-branches  # print the branches that conflicts need, and exit
  pr-status --print-unblocked-prs  # print the unblocked PRs as JSON, and exit
  pr-status --print-blocked-prs  # print the blocked PRs as JSON, and exit
  pr-status -C DIR     # work in DIR instead of the current directory
  pr-status --highlight avocado-agent#100  # highlight a PR and the PRs it needs to land
  pr-status --highlight bottleneck  # highlight the next PR to work on in each repository
  pr-status --previous-arguments  # regenerate the documents as the previous run did
  pr-status --no-change-report  # like pr-status, but print no change (for scripts)
  pr-status --show-landed  # like pr-status, but also print each PR that landed

Inputs:
  pr-status-config.json    hand-maintained:  repositories, titles, labels, decisions
                           (optional; see default_config for the default, and
                           pr-status-config.md for the format)
  .pr-status-snapshot.json written by the previous run.  It records the facts of the
                           previous run that reported changes, with which this run
                           compares its facts.  It also records the dependency
                           chains with conflicts, which
                           --print-conflicting-push-chains prints, and the branches
                           that resolving the conflicts needs but that have no working
                           copy, which --print-missing-branches prints, the unblocked
                           PRs, which --print-unblocked-prs prints, the blocked PRs,
                           which --print-blocked-prs prints, and the --highlight
                           arguments, which --previous-arguments reuses
Each run:
  * reads the open PRs with gh,
  * runs pr-merge-analysis (cached) on them, for each repository,
  * computes the dependencies:  a PR depends on another if its description says
    so, if its base branch is the other PR's branch, if its branch contains all of the
    other PR's non-merge commits and their changes (a PR's changes are the files that differ
    between its branch and the merge of its merge bases with master and with the PRs that it
    builds on; a branch lacks them if, for each such file, the branch's version is the same
    as at the branch's merge base with master or with a PR that the branch or the PR builds
    on, unless that merge base has some of the PR's own commits, as when the branch merged
    the PR's branch and then reverted them, or when the PR has no changes), or if the config
    says so; a PR whose base branch is another PR's branch, but whose description says to
    land before it (or whose base PR's description says to land after it), is a fix to that
    PR, which lands into that PR's branch first, although its branch is updated from that
    PR's branch; PRs that land together (possibly in different repositories) are one unit,
    whose members depend on each other's prerequisites but not on each other,
  * warns about each cycle of dependencies, and omits from the generated push commands
    the PRs whose branches are updated in a cycle and the PRs whose branches are updated
    from theirs,
  * omits from the dependency chains with conflicts each PR whose head commit is older than
    the repository's "dormant_after_days" (see pr-status-config.md) and on whose branch no
    newer PR builds,
  * updates each modeled PR description's "Land after" and "Land before" lines, but keeps
    the lines about a PR in or after a cycle of dependencies,
  * prints what changed since the previous run that printed what changed (input for the
    summary), other than which PRs landed, unless --no-change-report is given,
  * renames the working copies whose name does not match their branch's PR, and
    re-creates the ones whose origin is not the PR's head repository as working trees
    of a clone of that repository, when doing so loses no information,
  * prints the directories whose name or origin does not match their branch's PR,
  * rewrites the unblocked documents (if the config names any) and the dependency
    document entirely:  pr-status discards any edit to them,
  * sets the dependency document's title, in its YAML front matter and its "# " heading,
    to the current directory's basename followed by "PR status", as in "src PR status".

--highlight PR... highlights, wherever the documents name it, each given PR (such as
REPO#100 or ORG/REPO#100) and, recursively, every PR that it depends on or lands with.
It shows them in bold on a light red background, and as red nodes in the dependency
graph.

--previous-arguments reuses the --highlight arguments of the run that wrote the snapshot,
so that the documents that it regenerates are the ones that the command line of that run
would regenerate.  A script that regenerates the documents should use it, rather than
discard the highlights of a run that a person chose.  It drops, with a warning, each PR
that is no longer open, so the snapshot that it writes does not record that PR.

--no-change-report prints no change, and it keeps in the snapshot the facts with which the
next run compares its facts.  A script that runs pr-status should use it, so that when a
person runs pr-status, it reports every change since that person's previous run, rather
than only the changes since the script's run.

--show-landed also prints, among the changes, a line for each PR that landed.  A run that
prints what changed without --show-landed omits those lines, and no later run prints them.

If pr-status cannot read the default branch or the open PRs of a repository that the
config describes, or cannot analyze those PRs, it warns and skips that repository:  the
documents omit it, it updates none of its PRs' descriptions, and the snapshot keeps the
facts that an earlier run recorded about it.  The exit status is then 1, after pr-status
does the rest of its work.  The exit status is also 1 if GitHub rejects an update of a
PR's description.

pr-status needs Python 3.11 or later, and the programs that pr-merge-analysis needs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import functools
import hashlib
import itertools
import json
import operator
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any, NamedTuple

import ci_build
import pr_status_config
import request_util

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

# The config file's name, which the dependency document mentions.
CONFIG = pr_status_config.CONFIG
# The key of the snapshot's list of the `git-push-to` chains with conflicts.
CONFLICTING_PUSH_CHAINS = "conflicting_push_chains"
# The key of the snapshot's list of the branches that resolving the conflicts needs, but that
# have no working copy.
MISSING_BRANCHES = "missing_branches"
# The key of the snapshot's list of the PRs that depend on no other open PR.
UNBLOCKED_PRS = "unblocked_prs"
# The keys of each element of the snapshot's list of the unblocked PRs.
UNBLOCKED_PR_KEYS = frozenset(
    ("repo", "gh", "number", "url", "author", "assignees", "head", "directories", "ci")
)
# The key of the snapshot's list of the PRs that depend on another open PR.
BLOCKED_PRS = "blocked_prs"
# The key of the snapshot's list of the arguments of --highlight.
HIGHLIGHT = "highlight"
# The key of the snapshot's time of the facts that the next report of changes compares with.
FACTS_TIME = "facts_time"
# The text that each document holds if it highlights PRs, in "As of ..., by `pr-status
# --highlight bottleneck`."
HIGHLIGHTED_BY = "by `pr-status --highlight"
# The most open PRs of a repository that load_repo reads.
PR_LIMIT = 300
ANALYSIS = str(pathlib.Path(__file__).resolve().parent / "pr-merge-analysis")


class ConfigError(Exception):
    """There is no config file, and no default config can be constructed."""


class CommandError(subprocess.CalledProcessError):
    """A failure of a command that run ran, whose message includes the command's standard error.

    The message of a subprocess.CalledProcessError gives only the command and its exit
    status, so a traceback would not say why the command failed.
    """

    def __str__(self) -> str:
        """Return a description of the failure.

        Returns:
            One line:  the command, its standard error, and its exit status.
        """
        return f"{command_failure(self)} (exit status {self.returncode})"


# Matches the standard error of a `gh` command that failed for a reason that might go away
# by itself, such as "HTTP 502: Bad Gateway", "error connecting to api.github.com", "You
# have exceeded a secondary rate limit", or GraphQL's "Something went wrong while executing
# your query.  This may be the result of a timeout".  It also matches "invalid character '<'
# looking for beginning of value", which `gh` writes when GitHub answers with an HTML error
# page instead of JSON, as GitHub does when a GraphQL query takes longer than about 10 seconds.
TRANSIENT_GH_ERROR_RE = re.compile(
    "|".join(
        f"(?:{p})"
        for p in [
            *request_util.TRANSIENT_NETWORK_PATTERNS,
            r"error connecting to",
            r"timed? ?out",
            r"Something went wrong while executing",
            r"unexpected EOF",
            r"invalid character '<' looking for beginning of value",
        ]
    ),
    re.IGNORECASE,
)

# Matches the standard error of a `gh` command that failed because GitHub limits the rate of
# requests, such as "You have exceeded a secondary rate limit" or "HTTP 429: Too Many
# Requests".
GH_RATE_LIMIT_RE = re.compile(r"rate limit|Too Many Requests|HTTP 429", re.IGNORECASE)

# The number of seconds to wait before each retry of a `gh` command that failed for a reason
# that TRANSIENT_GH_ERROR_RE matches.
GH_RETRY_DELAYS = (10, 60)
# The fewest seconds to wait before a retry of a `gh` command that failed for a reason that
# GH_RATE_LIMIT_RE matches.  A secondary rate limit lasts at least a minute, and a request
# made while it is in force can extend it.
GH_RATE_LIMIT_DELAY = 60

# True if a `gh` command failed for a reason that TRANSIENT_GH_ERROR_RE matches, even after
# every retry.  GitHub is then probably unavailable, so run_retrying does not retry later
# `gh` commands:  each of them fails quickly, instead of after a wait.
GH_RETRIES_EXHAUSTED = False


def run_retrying(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the given command, and retry it if it is a `gh` command that failed transiently.

    A `gh` command fails transiently if its standard error matches TRANSIENT_GH_ERROR_RE.
    Such a command is run again after each delay in GH_RETRY_DELAYS (but at least
    GH_RATE_LIMIT_DELAY seconds after a rate limit), with a notice on standard error, unless
    GH_RETRIES_EXHAUSTED is true.

    Args:
        cmd: a command and its arguments, such as ["gh", "pr", "view", "123"].

    Returns:
        The result of the command's last run, with its exit status and its output.
    """
    global GH_RETRIES_EXHAUSTED
    is_gh = cmd[:1] == ["gh"]
    delays = [] if GH_RETRIES_EXHAUSTED else list(GH_RETRY_DELAYS)
    while True:
        result = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if result.returncode == 0 or not is_gh or not TRANSIENT_GH_ERROR_RE.search(result.stderr):
            return result
        if not delays:
            GH_RETRIES_EXHAUSTED = True
            return result
        delay = delays.pop(0)
        if GH_RATE_LIMIT_RE.search(result.stderr):
            delay = max(delay, GH_RATE_LIMIT_DELAY)
        failure = CommandError(result.returncode, cmd, result.stdout, result.stderr)
        print(
            f"pr-status: {command_failure(failure)}; retrying in {delay} seconds", file=sys.stderr
        )
        time.sleep(delay)


def run(cmd: list[str]) -> str:
    """Run a command, which must succeed.

    A `gh` command that fails transiently is retried, as run_retrying does.  If the command
    fails, even after any retries, raises a CommandError.

    Returns:
        The command's standard output.
    """
    result = run_retrying(cmd)
    if result.returncode != 0:
        raise CommandError(result.returncode, cmd, result.stdout, result.stderr)
    return result.stdout


def succeeds(cmd: list[str]) -> bool:
    """Run a command, discarding its output.

    Returns:
        Whether the command succeeded.
    """
    return subprocess.run(cmd, check=False, capture_output=True).returncode == 0


# The most characters of an argument that brief_command shows.
BRIEF_ARGUMENT_LENGTH = 40


def brief_command(cmd: list[str]) -> str:
    """Return cmd as a shell command on one line, with each long argument abbreviated.

    An argument that spans lines or that is longer than BRIEF_ARGUMENT_LENGTH characters,
    such as a GraphQL query or a PR's body, is replaced by the start of its first line,
    followed by "...", as in "gh api graphql -f 'query={ repository(owner: ...'".

    Args:
        cmd: a command and its arguments, such as ["gh", "pr", "view", "123"].

    Returns:
        The command, quoted as a shell would need it.
    """

    def brief(arg: str) -> str:
        if "\n" not in arg and len(arg) <= BRIEF_ARGUMENT_LENGTH:
            return arg
        return arg.split("\n", 1)[0][:BRIEF_ARGUMENT_LENGTH] + "..."

    return shlex.join(brief(arg) for arg in cmd)


def command_failure(error: subprocess.CalledProcessError) -> str:
    """Describe a command that run raised error for.

    Returns:
        One line:  the command, with each long argument abbreviated as brief_command does,
        and its standard error, if any.
    """
    stderr = " ".join((error.stderr or "").split())
    return f"{brief_command(error.cmd)} failed" + (f": {stderr}" if stderr else "")


def and_list(items: Iterable[str]) -> str:
    """Join items as an English list, such as "a, b, and c".

    Returns:
        The items, separated by commas and "and".
    """
    items = list(items)
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def basename(path: str) -> str:
    """Return the last component of a path.

    Returns:
        The part of path after its last "/", ignoring a trailing "/".
    """
    return path.rstrip("/").split("/")[-1]


class Repo:
    """A GitHub repository, its open PRs, and the merge analysis of those PRs."""

    def __init__(self, name: str, cfg: dict[str, Any]) -> None:
        """Create a Repo, with no PRs, from an entry in the config.

        Args:
            name: the entry's key in the config's "repos", such as "daikon".
            cfg: the entry, as a dict parsed from the config file's JSON, with keys such as
                "gh" and "prefix".
        """
        self.name = name
        self.gh = cfg["gh"]
        self.clone = cfg["clone"]
        self.prefix = cfg["prefix"]
        self.label = cfg["label"]
        self.node_prefix = cfg["node_prefix"]
        self.owner = self.gh.split("/")[0]
        self.dir_name = cfg.get("dir_name", self.name)
        self.default_branch = repo_default_branch(cfg)
        self.keywords = cfg.get("dependency_keywords", [])
        self.show_author = cfg.get("show_author", True)
        # The number of days, such as 730:  a PR is dormant if its head commit's committer
        # date is more than this many days ago.  None if no PR is dormant.
        self.dormant_after_days: int | None = cfg.get(
            "dormant_after_days", pr_status_config.DEFAULT_DORMANT_AFTER_DAYS
        )
        # The numbers of the open PRs whose head commit's committer date is more than
        # dormant_after_days days ago.
        self.dormant: set[int] = set()
        self.prs: dict[int, dict[str, Any]] = {}  # number -> gh JSON
        self.master_conflicts: dict[int, list[str]] = {}  # number -> list of files
        # (a, b): a contains all non-merge commits of b, and b's changes
        self.contains: set[tuple[int, int]] = set()
        self.pair_conflicts: dict[tuple[int, int], list[str]] = {}  # (a, b) with a < b -> files
        # number -> "landed" | "closed" | None (not a PR)
        self.closed_state: dict[int, str | None] = {}

    @functools.cached_property
    def reviews_and_ci(self) -> ReviewsAndCi:
        """The unresolved review threads and the CI results of the open PRs.

        They are read from GitHub when first used.
        """
        return load_reviews_and_ci(self)

    def ref(self, n: int | str) -> str:
        """Return how documents refer to PR n.

        Returns:
            The PR's number, with the repository's prefix, such as "fjalar#95".
        """
        return f"{self.prefix}{n}"

    def url(self, n: int) -> str:
        """Return the URL of PR n.

        Returns:
            The URL of PR n on GitHub.
        """
        return f"https://github.com/{self.gh}/pull/{n}"

    def link(self, n: int, short: bool = False) -> str:
        """Return a Markdown link to PR n.

        Args:
            n: a PR number, such as 95.
            short: True if the link's text is "#N", as in "#95", rather than the PR's
                reference, which uses the repository's prefix.

        Returns:
            A link whose text is "#N" if short is true, or else the PR's reference, and whose
            target is the PR on GitHub.
        """
        text = f"#{n}" if short else self.ref(n)
        return highlight(self.gh, n, f"[{text}]({self.url(n)})")

    def failed_link(self, n: int) -> str:
        """Return the mark that shows that PR n's CI failed or must be rerun.

        Args:
            n: the number of a PR, such as 95, whose CI failed or for which the CI service
                skipped a check due to merge conflicts.

        Returns:
            A Markdown link whose text is FAILED_MARK.  If exactly one of the PR's checks
            failed, not counting an Azure Pipelines build whose failed job is also a check
            (see without_builds_of_failed_jobs), and its CI service gives a page for it, the
            link's target is that page, where a reader can rerun the check.  Otherwise, the
            target is the PR's Checks tab on GitHub, such as
            https://github.com/ORG/REPO/pull/95/checks, which lists the PR's checks.  If none
            of the PR's checks failed, the skipped checks determine the target in the same way.
        """
        ci = self.reviews_and_ci
        urls = without_builds_of_failed_jobs(ci.ci_failed.get(n) or ci.ci_skipped.get(n, []))
        url = urls[0] if len(urls) == 1 and urls[0] else f"{self.url(n)}/checks"
        return f"[{FAILED_MARK}]({url.translate(MARKDOWN_LINK_TARGET_ESCAPES)})"

    def failed_mark(self, n: int) -> str:
        """Return the mark that a link to PR n carries if the PR's CI failed.

        Returns:
            A space followed by the PR's failed_link if the PR's CI failed; a space followed
            by "?" if the PR is open and GitHub could not say whether its CI failed; or ""
            otherwise.
        """
        ci = self.reviews_and_ci.ci_state(n)
        if ci == "unknown":
            return " ?" if n in self.prs else ""
        return " " + self.failed_link(n) if ci == "failed" else ""

    def refs(self, ns: Iterable[int]) -> str:
        """Return how documents refer to the PRs ns.

        Returns:
            The PRs' references, in numeric order, as an English list.
        """
        return and_list(self.ref(n) for n in sorted(ns))

    def links(self, ns: Iterable[int], short: bool = False) -> str:
        """Return Markdown links to the PRs ns.

        Args:
            ns: a collection of PR numbers, such as [95, 100].
            short: True if each link's text is "#N", as for Repo.link.

        Returns:
            The PRs' links, in numeric order, as an English list.
        """
        return and_list(self.link(n, short=short) for n in sorted(ns))

    def state_of(self, n: int) -> str | None:
        """Return the state of PR n, which is not open.

        Returns:
            "landed", "closed", or None (for an issue or a nonexistent number, or, after a
            warning on standard error, if GitHub cannot report the state).
        """
        if n not in self.closed_state:
            state = view_pr_state(
                f"{self.gh}#{n}",
                "does not report a description that names it as landed or closed",
            )
            self.closed_state[n] = state if state in ("landed", "closed") else None
        return self.closed_state[n]


def load_repo(repo: Repo, pairwise: bool = True) -> None:
    """Read the open PRs and the merge analysis.

    Without pairwise, repo.pair_conflicts stays empty.  If a command fails, even after any
    retries, raises a CommandError.
    """
    fields = (
        "number,title,headRefName,headRefOid,headRepositoryOwner,baseRefName,"
        "author,assignees,body,updatedAt"
    )
    for pr in json.loads(
        run(
            [
                "gh",
                "pr",
                "list",
                "-R",
                repo.gh,
                "--state",
                "open",
                "--limit",
                str(PR_LIMIT),
                "--json",
                fields,
            ]
        )
    ):
        pr["body"] = pr["body"].replace("\r", "")
        pr["title"] = pr["title"].strip()
        pr["owner"] = (pr.get("headRepositoryOwner") or {}).get("login", "")
        repo.prs[pr["number"]] = pr
    if not repo.prs:
        return
    out = run(
        [
            ANALYSIS,
            *([] if pairwise else ["--no-pairwise"]),
            "--default-branch",
            repo.default_branch,
            # Prune only if repo.prs holds every open PR.  "gh pr list" lists at most
            # PR_LIMIT of them.
            *(["--prune"] if len(repo.prs) < PR_LIMIT else []),
            repo.clone,
            repo.gh,
            *map(str, sorted(repo.prs)),
        ]
    )
    section = None
    for line in out.splitlines():
        if line.startswith("## "):
            section = line.split()[1]
            continue
        if section == "master":
            n, files = line.split(":", 1)
            repo.master_conflicts[int(n)] = files.split()
        elif section == "containment":
            a, _, b = line.split()
            repo.contains.add((int(a), int(b)))
        elif section == "pairwise":
            m = re.match(r"(\d+) vs (\d+):(.*)", line)
            assert m, line
            repo.pair_conflicts[int(m[1]), int(m[2])] = m[3].split()
    repo.dormant = dormant_prs(repo)


def dormant_prs(repo: Repo) -> set[int]:
    """Return the open PRs of the given repository that are dormant.

    A PR is dormant if the committer date of its head commit is more than
    repo.dormant_after_days days ago.  The head commits are those that pr-merge-analysis
    fetched into repo's clone; a PR whose head commit the clone lacks is not dormant.

    Args:
        repo: a Repo, which load_repo has read.

    Returns:
        The numbers, such as 147, of the dormant PRs; the empty set if
        repo.dormant_after_days is None.
    """
    if repo.dormant_after_days is None or not repo.prs:
        return set()
    by_oid = {pr["headRefOid"]: n for n, pr in repo.prs.items()}
    out = run(
        [
            "git",
            "-C",
            repo.clone,
            "log",
            "--no-walk=unsorted",
            "--ignore-missing",
            "--format=%H %ct",
            *sorted(by_oid),
        ]
    )
    cutoff = dt.datetime.now(dt.UTC).timestamp() - repo.dormant_after_days * 86400
    result = set()
    for line in out.splitlines():
        oid, committed = line.split()
        if oid in by_oid and int(committed) < cutoff:
            result.add(by_oid[oid])
    return result


def branches_conflict(repo: Repo, a: int, b: int) -> bool:
    """Return whether merging the branches of PRs a and b would conflict.

    Args:
        repo: a Repo, which load_repo has read with pairwise conflicts.
        a: the number of an open PR of repo, such as 123.
        b: the number of another open PR of repo.

    Returns:
        True if the merge analysis found a textual conflict between the 2 branches.
    """
    return (min(a, b), max(a, b)) in repo.pair_conflicts


REVIEW_THREAD_FIELDS = "isResolved isOutdated"

# The number of PRs in each page of REVIEW_THREADS_QUERY.  GitHub stops a GraphQL query that
# takes longer than about 10 seconds, and a page of 50 PRs of typetools/checker-framework takes
# about that long.
PRS_PER_PAGE = 20

# A GraphQL selection, on a check run or commit status, of the fields that failed_check_urls reads.
CHECK_FIELDS = (
    "... on CheckRun { status conclusion title detailsUrl checkSuite { id conclusion } }"
    " ... on StatusContext { state targetUrl }"
)

REVIEW_THREADS_QUERY = (
    """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: PRS_PER_PAGE, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { FIELDS } }
        commits(last: 1) {
          nodes {
            commit {
              statusCheckRollup {
                state
                contexts(first: 100) { pageInfo { hasNextPage } nodes { CHECKS } }
              }
            }
          }
        }
      }
    }
  }
}
""".replace("PRS_PER_PAGE", str(PRS_PER_PAGE))
    .replace("FIELDS", REVIEW_THREAD_FIELDS)
    .replace("CHECKS", CHECK_FIELDS)
)

PR_REVIEW_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { FIELDS }
      }
    }
  }
}
""".replace("FIELDS", REVIEW_THREAD_FIELDS)

PR_CHECKS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      commits(last: 1) {
        nodes {
          commit {
            statusCheckRollup {
              contexts(first: 100, after: $endCursor) {
                pageInfo { hasNextPage endCursor }
                nodes { CHECKS }
              }
            }
          }
        }
      }
    }
  }
}
""".replace("CHECKS", CHECK_FIELDS)


def paginated_query(repo: Repo, query: str, jq: str, *fields: str) -> list[Any]:
    """Run a paginated GraphQL query about repo, whose variables are $owner, $name, and fields.

    Returns:
        The objects that the jq filter jq yields from each page of the result.
    """
    owner, name = repo.gh.split("/")
    out = run(
        [
            "gh",
            "api",
            "graphql",
            "--paginate",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            *(arg for field in fields for arg in ("-F", field)),
            "-f",
            f"query={query}",
            "--jq",
            jq,
        ]
    )
    return [json.loads(line) for line in out.splitlines()]


# The conclusions of a completed check run, and the states of a commit status, that mean failure.
# A cancelled check run is not in this set; see failed_check_urls.
CHECK_FAILURES = {"ACTION_REQUIRED", "FAILURE", "STARTUP_FAILURE", "TIMED_OUT"}
STATUS_FAILURES = {"ERROR", "FAILURE"}

# The title of the check run that Azure Pipelines creates, with conclusion "ACTION_REQUIRED",
# when it does not build a PR because the PR conflicts with its base branch.
SKIPPED_DUE_TO_CONFLICTS_TITLE = "Skipped due to merge conflicts"


def failed_check_urls(checks: Iterable[dict[str, Any]]) -> list[str | None]:
    """Return the URLs of the given checks that failed.

    A cancelled check run failed if its check suite (for GitHub Actions, its workflow run)
    failed and no other check run of the suite accounts for that failure.  GitHub reports a job
    this way if it could not assign a runner to the job.  Any other cancelled check run did not
    fail:  someone cancelled the whole workflow run, or the failure of another job of the
    workflow run cancelled it.

    A check run that the CI service skipped because the PR has merge conflicts did not fail:
    the CI service tested nothing.

    Args:
        checks: a commit's checks, each a dict parsed from the GitHub GraphQL API's JSON:  a
            check run, with keys "status", "conclusion", "title", "detailsUrl", and
            "checkSuite" (a dict with keys "id" and "conclusion"), or a commit status, with
            keys "state" and "targetUrl".

    Returns:
        The URL of each check that failed, even if other checks are still running, in the
        order of checks.  The URL is the page that the CI service gives for the check, such
        as https://github.com/ORG/REPO/actions/runs/123/job/456 for a GitHub Actions job,
        or None if the CI service does not give one.
    """
    checks = list(checks)
    # The ids of the check suites that have a check run that failed without being cancelled.
    explained_suites = {
        c["checkSuite"]["id"]
        for c in checks
        if c.get("conclusion") in CHECK_FAILURES and c.get("checkSuite")
    }

    def failed(check: dict[str, Any]) -> bool:
        if check.get("conclusion") == "CANCELLED":
            suite = check.get("checkSuite")
            return (
                bool(suite)
                and suite["conclusion"] in CHECK_FAILURES
                and suite["id"] not in explained_suites
            )
        if check.get("title") == SKIPPED_DUE_TO_CONFLICTS_TITLE:
            return False
        return check.get("conclusion") in CHECK_FAILURES or check.get("state") in STATUS_FAILURES

    return [c.get("detailsUrl") or c.get("targetUrl") for c in checks if failed(c)]


def skipped_check_urls(checks: Iterable[dict[str, Any]]) -> list[str | None]:
    """Return the URLs of the given checks that the CI service skipped due to merge conflicts.

    Args:
        checks: a commit's checks, as for failed_check_urls.

    Returns:
        The URL of each check run that the CI service skipped because the PR had merge
        conflicts, in the order of checks, or None for a check run that has no URL.
    """
    return [c.get("detailsUrl") for c in checks if c.get("title") == SKIPPED_DUE_TO_CONFLICTS_TITLE]


# Matches the parameter of the URL of an Azure Pipelines job that names the job, such as
# "&jobId=9a7c86c9-73e3-5d16-bfb4-c8c570f01ef7".  A build's URL has no such parameter.
AZURE_JOB_PARAM_RE = re.compile(r"[?&]jobId=")


def without_builds_of_failed_jobs(urls: list[str | None]) -> list[str | None]:
    """Return the given URLs of failed checks, without Azure Pipelines builds whose jobs failed.

    Azure Pipelines reports a failed job as two failed checks:  one for the build, whose URL
    is the build's, such as "https://dev.azure.com/ORG/PROJECT/_build/results?buildId=123",
    and one for the job, whose URL is the build's with parameters that name the job, such as
    "https://dev.azure.com/ORG/PROJECT/_build/results?buildId=123&view=logs&jobId=9a7c86c9-...".

    Args:
        urls: the URLs of a PR's failed checks, as ReviewsAndCi.ci_failed holds them.

    Returns:
        urls, in order, without the URL of each Azure Pipelines build that is the build of
        the URL of an Azure Pipelines job in urls.
    """

    def build(url: str | None) -> tuple[str | None, ...] | None:
        match = ci_build.AZURE_BUILD_RE.match(url) if url else None
        return match.groups() if match else None

    def is_job(url: str | None) -> bool:
        return bool(url and AZURE_JOB_PARAM_RE.search(url))

    failed_job_builds = {build(url) for url in urls if is_job(url)} - {None}
    return [url for url in urls if is_job(url) or build(url) not in failed_job_builds]


class ReviewsAndCi(NamedTuple):
    """The unresolved review threads and the CI results of a repository's open PRs.

    Attributes:
        thread_counts: a map from the number of each open PR, such as 123, to the number of
            the PR's review threads that are neither resolved nor outdated.
        ci_failed: a map from the number of each PR whose CI failed, such as 123, to the URLs
            of the PR's failed checks, as failed_check_urls returns them.
        ci_passed: the numbers of the PRs whose CI completed and passed.
        ci_absent: the numbers of the PRs whose head commit has no CI checks, as when the
            repository has no CI, or when CI has not yet started on a newly pushed commit.
        ci_skipped: a map from the number of each PR for which the CI service skipped a check
            due to merge conflicts, such as 123, to the URLs of the skipped checks, as
            skipped_check_urls returns them.  The PR can also be in ci_failed.
        known: True if they were read from GitHub; False if GitHub could not be asked, and
            the other attributes are empty.
    """

    thread_counts: dict[int, int]
    ci_failed: dict[int, list[str | None]]
    ci_passed: set[int]
    ci_absent: set[int]
    ci_skipped: dict[int, list[str | None]]
    known: bool = True

    def ci_state(self, n: int) -> str:
        """Return the state of the CI of the given PR.

        Args:
            n: a PR's number, such as 123.

        Returns:
            "unknown" if GitHub could not say; "failed" if the PR's CI failed; "passed" if it
            completed and passed; "none" if the PR's head commit has no CI checks; and
            otherwise "pending" (its CI has not completed, or the CI service skipped a check
            because the PR has merge conflicts).
        """
        if not self.known:
            return "unknown"
        if n in self.ci_failed:
            return "failed"
        if n in self.ci_passed:
            return "passed"
        if n in self.ci_absent:
            return "none"
        return "pending"


def load_reviews_and_ci(repo: Repo) -> ReviewsAndCi:
    """Return the unresolved review threads and the CI results of the open PRs of repo.

    Args:
        repo: a Repo.

    Returns:
        The unresolved review threads and the CI results, read from GitHub; or, after a
        warning on standard error, an empty ReviewsAndCi whose known is False if GitHub
        cannot be asked, even after the retries that run makes.
    """
    try:
        return read_reviews_and_ci(repo)
    except subprocess.CalledProcessError as error:
        print(
            f"pr-status: cannot read the review threads and CI results of {repo.gh}, so the"
            f" documents show them as unknown (?): {' '.join(error.stderr.split())}",
            file=sys.stderr,
        )
        return ReviewsAndCi({}, {}, set(), set(), {}, known=False)


def read_reviews_and_ci(repo: Repo) -> ReviewsAndCi:
    """Return the unresolved review threads and the CI results of the open PRs of repo.

    Args:
        repo: a Repo.

    Returns:
        The unresolved review threads and the CI results, read from GitHub.  If GitHub
        cannot be asked, raises a subprocess.CalledProcessError.
    """
    result = ReviewsAndCi({}, {}, set(), set(), {})
    for pr in paginated_query(repo, REVIEW_THREADS_QUERY, ".data.repository.pullRequests.nodes[]"):
        threads = pr["reviewThreads"]["nodes"]
        if pr["reviewThreads"]["pageInfo"]["hasNextPage"]:
            # Query the PR's threads on their own, because --paginate pages only through PRs.
            threads = paginated_query(
                repo,
                PR_REVIEW_THREADS_QUERY,
                ".data.repository.pullRequest.reviewThreads.nodes[]",
                f"number={pr['number']}",
            )
        result.thread_counts[pr["number"]] = sum(
            not t["isResolved"] and not t["isOutdated"] for t in threads
        )
        commits = pr["commits"]["nodes"]
        rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
        if not rollup:
            result.ci_absent.add(pr["number"])
            continue
        checks = rollup["contexts"]["nodes"]
        if rollup["contexts"]["pageInfo"]["hasNextPage"]:
            # Query the PR's checks on their own, because --paginate pages only through PRs.
            checks = paginated_query(
                repo,
                PR_CHECKS_QUERY,
                ".data.repository.pullRequest.commits.nodes[].commit.statusCheckRollup"
                ".contexts.nodes[]?",
                f"number={pr['number']}",
            )
        if skipped := skipped_check_urls(checks):
            result.ci_skipped[pr["number"]] = skipped
        if failed := failed_check_urls(checks):
            result.ci_failed[pr["number"]] = failed
        # The rollup's state is SUCCESS only if every check has completed and passed.
        elif rollup["state"] == "SUCCESS":
            result.ci_passed.add(pr["number"])
    return result


PR_STATES = {"OPEN": "open", "MERGED": "landed", "CLOSED": "closed"}


# The state of a PR that GitHub cannot report, because its repository is private, requires
# SSO authorization that the token lacks, or does not exist (as when a description
# misspells its name), or because GitHub stays unreachable after the retries.
UNKNOWN_STATE = "unknown"

# Matches the standard error of `gh pr view` for a number that is not a PR of a repository
# that GitHub can read, as in "GraphQL: Could not resolve to a PullRequest with the number
# of 9. (repository.pullRequest)".
NO_SUCH_PR_RE = re.compile(r"Could not resolve to a PullRequest\b")

# Matches the standard error of `gh pr view` for a repository that does not exist or that
# the token cannot read, as in "GraphQL: Could not resolve to a Repository with the name
# 'codespecs/fjlar'. (repository)".
NO_SUCH_REPOSITORY_RE = re.compile(r"Could not resolve to a Repository\b")


def view_pr_state(ref: str, consequence: str) -> str | None:
    """Return the state of PR `ref`, as `gh pr view` reports it.

    If GitHub cannot report the state, prints a warning on standard error.

    Args:
        ref: a PR, such as "owner/repo#5".
        consequence: what the caller does with a PR whose state GitHub cannot report, as a
            clause such as "does not count it as a prerequisite"; used for diagnostics.

    Returns:
        "open", "landed", "closed", None (for an issue or a nonexistent number in a
        repository that GitHub can read), or UNKNOWN_STATE (if GitHub cannot report the
        state).
    """
    gh, n = ref.split("#")
    try:
        output = run(["gh", "pr", "view", n, "-R", gh, "--json", "state"])
    except subprocess.CalledProcessError as e:
        stderr = e.stderr or ""
        if NO_SUCH_PR_RE.search(stderr):
            return None
        reason = str(e)
        if NO_SUCH_REPOSITORY_RE.search(stderr):
            reason += f" (is {gh} misspelled, or is it private?)"
    else:
        try:
            return PR_STATES.get(json.loads(output)["state"])
        except (ValueError, KeyError, TypeError):
            reason = f"`gh pr view` printed no state: {' '.join(output.split()) or 'nothing'}"
    print(
        f"pr-status: warning: cannot read the state of {ref}, so pr-status {consequence}: {reason}",
        file=sys.stderr,
    )
    return UNKNOWN_STATE


# Maps each PR "owner/repo#N" in another repository that external_state has looked up to
# the result of external_state.
EXTERNAL_STATE: dict[str, str | None] = {}


def external_state(ref: str) -> str | None:
    """Return the state of a PR "owner/repo#N" in another repository.

    If GitHub cannot report the state, prints a warning on standard error.

    Returns:
        "open", "landed", "closed", None (for an issue or a nonexistent number in a
        repository that GitHub can read), or UNKNOWN_STATE (if GitHub cannot report the
        state).
    """
    if ref not in EXTERNAL_STATE:
        EXTERNAL_STATE[ref] = view_pr_state(
            ref,
            'keeps each "Land after" line that names it, but does not count it as a prerequisite',
        )
    return EXTERNAL_STATE[ref]


def external_in_state(refs: Iterable[str], state: str) -> list[str]:
    """Return the PRs of `refs` whose state is `state`, as external_state reports it.

    Args:
        refs: PRs in other repositories, such as {"owner/repo#5"}.
        state: a state that external_state returns, such as "open" or UNKNOWN_STATE.

    Returns:
        The PRs, sorted.
    """
    return sorted(ref for ref in set(refs) if external_state(ref) == state)


def external_link(model: Model, ref: str) -> str:
    """Return a Markdown link to the given PR in another repository.

    Args:
        model: a Model.
        ref: the PR, in a repository other than model's, such as "owner/repo#5".

    Returns:
        A link whose target is the PR on GitHub.  If the PR's repository is one of the models
        that unite_partners united with model, and its prefix is not just "#", the link's
        text is the PR's reference, such as "fjalar#5" (see Repo.ref); otherwise it is ref.
    """
    gh, n = ref.split("#")
    other = model.by_gh.get(gh.lower())
    if other and other.repo.prefix != "#":
        return other.repo.link(int(n))
    return highlight(gh, int(n), f"[{ref}](https://github.com/{gh}/pull/{n})")


# The mark that follows a PR whose CI failed.
FAILED_MARK = "❌"

# The mark of a PR that is in, or depends on, a cycle of dependencies:  a red clockwise
# open circle arrow.
CYCLE_MARK = '<span style="color:red">↻</span>'

# Maps each character that can end a Markdown link's target early, such as the space in
# "https://ci.example.com/a b", to its percent-encoding.
MARKDOWN_LINK_TARGET_ESCAPES = str.maketrans({" ": "%20", "(": "%28", ")": "%29"})


# The PRs that the documents highlight, as pairs of a lowercase GitHub slug, such as
# "org/repo", and a PR number.
HIGHLIGHTED: set[tuple[str, int]] = set()

# How the Mermaid graph highlights the node of a PR in HIGHLIGHTED.
HIGHLIGHTED_NODE_STYLE = "fill:#fcc,stroke:#c00,stroke-width:2px"


def highlight(gh: str, n: int, text: str) -> str:
    """Return text, which names PR n of a repository, highlighted if the PR is in HIGHLIGHTED.

    Args:
        gh: the repository's GitHub slug, such as "ORG/REPO".
        n: a PR number.
        text: Markdown that names the PR, such as a link to it.

    Returns:
        text in bold on a light red background, if HIGHLIGHTED contains the PR; otherwise text.
    """
    if (gh.lower(), n) not in HIGHLIGHTED:
        return text
    return f'<span style="background-color:#fcc">**{text}**</span>'


def highlight_words(arguments: Iterable[str]) -> list[str]:
    """Return the words of the given arguments of --highlight.

    Args:
        arguments: strings, each of which holds words separated by commas or whitespace, such
            as ["bottleneck, repo#100", "repo#101"].

    Returns:
        The words, such as ["bottleneck", "repo#100", "repo#101"].
    """
    return [w for arg in arguments for w in re.split(r"[,\s]+", arg) if w]


def highlight_selection(models: list[Model], arguments: Iterable[str]) -> set[tuple[str, int]]:
    """Return the open PRs that the arguments of --highlight select.

    Args:
        models: the model of each repository.
        arguments: a list of strings, each of which holds words separated by commas or
            whitespace.  Each word is a PR's name (see resolve_pr_names), such as
            "REPO#100", or "bottleneck".  The word "bottleneck" selects, in each repository,
            the first PR of each longest path of prerequisites within that repository (see
            Model.deepest_roots).

    Returns:
        The PRs, as pairs of a lowercase GitHub slug, such as "org/repo", and a PR number.
        If a word is neither "bottleneck" nor the name of an open PR, resolve_pr_names
        raises ValueError.
    """
    words = highlight_words(arguments)
    names = [w for w in words if w.lower() != "bottleneck"]
    result = resolve_pr_names(models, names)
    if len(names) < len(words):
        result.update((m.repo.gh.lower(), n) for m in models for n in m.deepest_roots())
    return result


def resolve_pr_names(models: list[Model], names: Iterable[str]) -> set[tuple[str, int]]:
    """Return the open PRs that names name.

    Args:
        models: the model of each repository.
        names: PRs' names.  A PR's name is a repository's GitHub slug, its name, or the
            prefix of its references (which is "" when the documents refer to its PRs as
            "#N"), followed by "#" and a PR number, as in "ORG/REPO#100", "REPO#100", or
            "#100".

    Returns:
        The PRs, as pairs of a lowercase GitHub slug, such as "org/repo", and a PR number.

    Raises:
        ValueError: if a name does not name exactly one repository or does not name an open PR.
    """
    result = set()
    for name in names:
        head, sep, number = name.rpartition("#")
        if not sep or not number.isdigit():
            msg = f"{name} is not of the form REPO#N"
            raise ValueError(msg)
        head = head.lower()
        matches = [
            m for m in models if head in repository_aliases(m.repo.name, m.repo.gh, m.repo.prefix)
        ]
        if len(matches) != 1:
            repos = and_list(m.repo.gh for m in matches) if matches else "no repository"
            msg = f"{name} names {repos} of {and_list(m.repo.gh for m in models)}"
            raise ValueError(msg)
        m, n = matches[0], int(number)
        if n not in m.open:
            msg = f"{name} is not an open PR of {m.repo.gh}"
            raise ValueError(msg)
        result.add((m.repo.gh.lower(), n))
    return result


def repository_aliases(name: str, gh: str, prefix: str) -> set[str]:
    """Return the lowercase strings that precede "#N" in the names of a repository's PRs.

    See resolve_pr_names.

    Args:
        name: a repository's key in a config's "repos", such as "daikon".
        gh: the repository's GitHub slug, such as "ORG/daikon".
        prefix: the prefix of the documents' references to the repository's PRs, such as
            "daikon#", or "" for references of the form "#N".

    Returns:
        gh, the part of gh after "/", name, and prefix without its trailing "#", all in
        lowercase, such as {"org/daikon", "daikon"}.
    """
    return {gh.lower(), gh.split("/")[1].lower(), name.lower(), prefix.removesuffix("#").lower()}


def names_omitted_repository(
    word: str, models: list[Model], cfg: dict[str, Any], omitted: Iterable[str]
) -> bool:
    """Return True if word is the name of a PR of a repository that omitted names.

    Args:
        word: a word of an argument of --highlight, such as "bottleneck" or "daikon#100".
        models: the model of each repository that load_models did not omit.
        cfg: a pr-status config, as load_config returns it.
        omitted: keys in cfg's "repos", such as "daikon", as omitted_repositories returns
            them.

    Returns:
        True if word is a PR's name (see resolve_pr_names) whose part before "#" names a
        repository in omitted.

    Raises:
        ValueError: if word's part before "#" names both a repository in omitted and a
            repository that a model describes.
    """
    head, sep, number = word.rpartition("#")
    if not sep or not number.isdigit():
        return False
    head = head.lower()
    omitted_matches = [
        cfg["repos"][name]["gh"]
        for name in omitted
        if head in repository_aliases(name, cfg["repos"][name]["gh"], cfg["repos"][name]["prefix"])
    ]
    if not omitted_matches:
        return False
    loaded_matches = [
        m.repo.gh
        for m in models
        if head in repository_aliases(m.repo.name, m.repo.gh, m.repo.prefix)
    ]
    if loaded_matches:
        msg = f"{word} names {and_list([*loaded_matches, *omitted_matches])}"
        raise ValueError(msg)
    return True


def selecting_highlight_words(
    models: list[Model], arguments: Iterable[str], cfg: dict[str, Any], omitted: list[str]
) -> list[str]:
    """Return the words of the given arguments of --highlight that still select PRs.

    Print a warning to standard error about each other word.  A word that named an open PR
    when a person gave it stops selecting a PR once that PR lands or closes.  A word that
    names a PR of a repository that load_models omitted is returned, because pr-status
    cannot tell whether that PR is still open, unless it also names a repository that
    load_models did not omit.

    Args:
        models: the model of each repository that load_models did not omit.
        arguments: arguments of --highlight, as highlight_selection describes them, such as
            ["bottleneck, repo#100"].
        cfg: the pr-status config, as load_config returns it, that models come from.
        omitted: the repositories that load_models omitted, as omitted_repositories
            returns them.

    Returns:
        The words, such as ["bottleneck"] if repo#100 has landed.  highlight_selection does
        not raise ValueError for a returned word that names no PR of an omitted repository.
    """
    result = []
    for word in highlight_words(arguments):
        if word.lower() != "bottleneck":
            try:
                if names_omitted_repository(word, models, cfg, omitted):
                    result.append(word)
                    continue
                resolve_pr_names(models, [word])
            except ValueError as error:
                print(
                    f"pr-status: warning: --previous-arguments: {error}, so pr-status no longer"
                    f" highlights {word}",
                    file=sys.stderr,
                )
                continue
        result.append(word)
    return result


def needed_to_land(models: list[Model], prs: Iterable[tuple[str, int]]) -> set[tuple[str, int]]:
    """Return the PRs that must land for the given PRs to land.

    Those are the given PRs and, recursively, every PR that one of them depends on or lands
    with.  The prerequisites and partners of a PR in a repository that
    models does not describe are not known.

    Args:
        models: the model of each repository, whose dependency graph is computed.
        prs: a set of PRs, as pairs of a lowercase GitHub slug, such as "org/repo", and a PR
            number.

    Returns:
        The PRs that must land, in the same form as prs.
    """
    by_gh = {m.repo.gh.lower(): m for m in models}
    result, todo = set(), list(prs)
    while todo:
        gh, n = todo.pop()
        if (gh, n) in result:
            continue
        result.add((gh, n))
        m = by_gh.get(gh)
        if m is None or n not in m.open:
            continue
        todo.extend((gh, d) for d in m.all_deps[n])
        todo.extend(m.cross_repo_unit[n])
        for ref in m.external[n]:
            g, d = ref.split("#")
            todo.append((g.lower(), int(d)))
    return result


def query_pr_states(refs: Iterable[str]) -> dict[str, str | None]:
    """Look up the states of the PRs "owner/repo#N" in refs, with one GraphQL query.

    Returns:
        A map from each ref to "open", "landed", "closed", or None (not a PR); or, after a
        warning on standard error, {} if GitHub cannot be asked, even after the retries
        that run_retrying makes.  The map omits each ref whose repository GitHub does not
        return, such as a private repository.
    """
    refs = sorted(set(refs))
    if not refs:
        return {}
    query = []
    for i, ref in enumerate(refs):
        gh, n = ref.split("#")
        owner, name = gh.split("/")
        query.append(
            f"r{i}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) "
            f"{{ pullRequest(number: {int(n)}) {{ state }} }}"
        )
    # A ref that is not a PR yields an error but no output; the other refs still yield data.
    result = run_retrying(["gh", "api", "graphql", "-f", "query={" + " ".join(query) + "}"])
    try:
        data = json.loads(result.stdout).get("data")
    except json.JSONDecodeError:
        data = None
    if not data:
        print(
            "pr-status: cannot read the states of the PRs that PR descriptions mention with one"
            f" query, so it asks about each one: {' '.join(result.stderr.split())}",
            file=sys.stderr,
        )
        return {}
    states = {}
    for i, ref in enumerate(refs):
        repository = data.get(f"r{i}")
        if repository is None:
            continue
        pr = repository.get("pullRequest")
        states[ref] = PR_STATES.get(pr["state"]) if pr else None
    return states


BASE_KEYWORDS = ["depends on", "depend on", "builds on", "land", "merge"]

# Matches a negation, possibly followed by one word, at the end of the text before a keyword,
# as in "does not depend on", "doesn't actually depend on", or "no longer builds on".
NEGATION_RE = re.compile(r"(\b(not|never|no longer)|n['\u2019]t)\s+(\w+\s+)?$", re.IGNORECASE)

# Matches the start of a landing-order line, such as "Land after #12" or
# "Land with owner/repo#34", which names its PR as "#N", "owner/repo#N", or the PR's URL.
# Group 1 is the word "after", "with", or "before".
LANDING_START_RE = re.compile(
    r"Land (after|with|before)"
    r" (#\d+|[\w.-]+/[\w.-]+#\d+|https://github\.com/[\w.-]+/[\w.-]+/pull/\d+)\b"
)

# Matches the start of a line that looks like a landing-order line, such as "Land after #12."
# or the malformed "Land after #12 and #13.", whether or not it is one.
LANDING_LIKE_START_RE = re.compile(r"Land (after|with|before)\b")


class PrRefs(NamedTuple):
    """The PRs that a text names.

    Attributes:
        numbers: the numbers, such as 123, of the named PRs in a given repository.
        external: the named PRs in other repositories, such as "owner/repo#123".
    """

    numbers: set[int]
    external: set[str]


def pr_refs(text: str, repo_gh: str) -> PrRefs:
    """Return the PRs that the given text names.

    Args:
        text: a part of a PR description, such as "Land after #12 and other/repo#34".
        repo_gh: the GitHub slug, such as "ORG/REPO", of a repository, whose PRs text can
            name by number alone, as in "#12".

    Returns:
        The PRs that text names, as a PrRefs whose numbers are of PRs in the repository.
    """
    numbers = {int(n) for n in re.findall(r"(?<![\w/])#(\d+)\b", text)}
    external = set()
    # GitHub ignores the case of a repository's name.
    for gh, n in re.findall(r"\b([\w.-]+/[\w.-]+)#(\d+)\b", text) + re.findall(
        r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", text
    ):
        if gh.lower() == repo_gh.lower():
            numbers.add(int(n))
        else:
            external.add(f"{gh}#{n}")
    return PrRefs(numbers, external)


class StatedRelations(NamedTuple):
    """The PRs that a PR's description names as related to the PR.

    A land-with partner, as in "Land with #N", lands together with the PR.  It is neither a
    prerequisite nor a dependent.

    Attributes:
        prerequisites: the numbers, such as 123, of the PR's prerequisites in its repository.
        external_prerequisites: the PR's prerequisites in other repositories, such as
            "owner/repo#123".
        dependents: the numbers of the PR's dependents in its repository.
        partners: the numbers of the PR's land-with partners in its repository.
        external_partners: the PR's land-with partners in other repositories, such as
            "owner/repo#123".
    """

    prerequisites: set[int]
    external_prerequisites: set[str]
    dependents: set[int]
    partners: set[int]
    external_partners: set[str]


class ClosedPr(NamedTuple):
    """A PR that is no longer open.

    Attributes:
        number: the PR's number, such as 123.
        state: "landed" or "closed".
    """

    number: int
    state: str


def sentences(body: str) -> list[str]:
    """Return the sentences of body.

    A period or a semicolon followed by whitespace ends a sentence, and so does a blank line
    that no URL follows.  A colon does not end a sentence, so a heading such as "Merge with:"
    and the list that follows it form one sentence.  A line that looks like a landing-order
    line, such as "Land after #12", is a sentence by itself even if it lacks a final period.

    Args:
        body: a PR's description.

    Returns:
        The sentences of body, in order.
    """
    # The text since the last line that looks like a landing-order line, and the texts in
    # which re.split finds the sentences.
    chunk: list[str] = []
    chunks = []
    for line in body.splitlines(keepends=True):
        if LANDING_LIKE_START_RE.match(line):
            chunks += ["".join(chunk), line]
            chunk = []
        else:
            chunk.append(line)
    chunks.append("".join(chunk))
    return [
        sentence
        for text in chunks
        for sentence in re.split(r"(?<=[.;])\s+|\n\s*\n(?!\s*https?://)", text)
        if sentence
    ]


def stated_relations(body: str, repo: Repo) -> StatedRelations:
    """Return the PRs that the given description of a PR in repo names as related to the PR.

    Returns:
        The PRs that body names, as a StatedRelations.
    """
    keywords = BASE_KEYWORDS + repo.keywords
    pattern = re.compile(r"\b(" + "|".join(re.escape(k) for k in keywords) + r")\b", re.IGNORECASE)
    numbers, external, dependents = set(), set(), set()
    partners, external_partners = set(), set()
    # Because a landing-order line is a sentence by itself, if the line "Fixes #13." follows
    # the line "Land after #12", #13 is not a prerequisite; and if the line "Do not merge"
    # precedes the line "Land after #12.", the negation does not apply to "Land after #12.".
    for sentence in sentences(body):
        for m in pattern.finditer(sentence):
            if NEGATION_RE.search(sentence[: m.start()]):
                continue  # "This PR does not depend on #N" names no relationship
            rest = sentence[m.end() :]
            keyword = m[1].lower()
            if keyword not in ("land", "merge"):
                if re.match(r"\s*(this|it)\b", rest, re.IGNORECASE):
                    continue  # "#N depends on this PR":  #N is a dependent
                refs = pr_refs(rest, repo.gh)
                numbers |= refs.numbers
                external |= refs.external
                continue
            if not (
                re.search(r"\b(first|after)\b", rest, re.IGNORECASE)
                or re.match(
                    r"\s*((this|it)\s+)?(together with|with|right before|before)[\s:]",
                    rest,
                    re.IGNORECASE,
                )
            ):
                continue
            # In "Land it after #A, with #B, and before #C", #A is a prerequisite, #B is a
            # land-with partner, and #C is a dependent.
            parts = re.split(r"\b(after|before|with)\b", rest, flags=re.IGNORECASE)
            for i in range(0, len(parts), 2):
                refs = pr_refs(parts[i], repo.gh)
                preposition = parts[i - 1].lower() if i else None
                # In "To land after it:  #A", this PR is the object, so #A is a dependent.
                if preposition in ("after", "before") and re.match(
                    r"\s*(this|it)\b", parts[i], re.IGNORECASE
                ):
                    preposition = "before" if preposition == "after" else "after"
                if preposition == "before":
                    dependents |= refs.numbers
                elif preposition == "with":
                    partners |= refs.numbers
                    external_partners |= refs.external
                else:
                    numbers |= refs.numbers
                    external |= refs.external
    return StatedRelations(numbers, external, dependents, partners, external_partners)


def landing_line(line: str, repo_gh: str) -> tuple[str, str] | None:
    """Parse a landing-order line of a description of a PR.

    A landing-order line has the conventional format, such as "Land after #N.", except
    that it can omit the final period and can continue with text that names no other PR.
    It can name the PR as "owner/repo#N" or by its URL.

    Args:
        line: a line of the description.
        repo_gh: the GitHub slug, such as "ORG/REPO", of the PR's repository.

    Returns:
        The word "after", "with", or "before", and the PR that the line names, as "#N" if
        it is in the repository and as "owner/repo#N" otherwise; or None if line is not a
        landing-order line.
    """
    m = LANDING_START_RE.match(line)
    if not m:
        return None
    refs = pr_refs(line, repo_gh)
    if len(refs.numbers) + len(refs.external) != 1:
        return None
    return m[1], (f"#{refs.numbers.pop()}" if refs.numbers else refs.external.pop())


def malformed_landing_lines(body: str, repo: Repo) -> list[str]:
    """Find the lines of a description that look like landing-order lines but are not.

    Returns:
        The lines that start with the word "Land" followed by the word "after", "with", or
        "before", but are not landing-order lines as defined by landing_line.
    """
    return [
        line
        for line in body.splitlines()
        if LANDING_LIKE_START_RE.match(line) and not landing_line(line, repo.gh)
    ]


def land_after_numbers(body: str, repo_gh: str) -> list[int]:
    """Return the PRs that the given description's "Land after" lines name in its repository.

    Args:
        body: the description of a PR.
        repo_gh: the GitHub slug, such as "ORG/REPO", of the PR's repository.

    Returns:
        The number, such as 123, of the PR that each "Land after" line, as defined by
        landing_line, names in the repository, in the order of the lines.
    """
    return [
        int(ref[1:])
        for line in body.splitlines()
        if (parsed := landing_line(line, repo_gh))
        and parsed[0] == "after"
        and (ref := parsed[1]).startswith("#")
    ]


def updated_pr_description(
    body: str,
    repo: Repo,
    prerequisites: Iterable[int],
    dependents: Iterable[int],
    external_prerequisites: Iterable[str] = (),
) -> str:
    """Update the landing-order lines, as defined by landing_line, in a PR description.

    prerequisites and dependents are PR numbers in repo, and external_prerequisites are
    "owner/repo#N" in other repositories.

    A generated line retains the text of an existing landing-order line that says the same
    thing, and otherwise has the conventional format, such as "Land after #N.".

    Existing ``Land with`` lines are retained between the generated "Land after"
    and "Land before" groups, and existing "Land before" lines that name a PR in another
    repository are retained after the generated "Land before" group.

    The landing-order lines replace the existing ones, where the first of them is, unless
    they end the description; then, as when there are none, the landing-order lines begin
    the description.

    Returns:
        The updated description.
    """
    lines = body.splitlines()
    final_newline = body.endswith("\n")
    landing = [(i, landing_line(line, repo.gh)) for i, line in enumerate(lines)]
    landing = [(i, parsed) for i, parsed in landing if parsed]
    existing: dict[tuple[str, str], str] = {}
    for i, parsed in landing:
        existing.setdefault(parsed, lines[i])
    with_lines = [lines[i] for i, (kind, _) in landing if kind == "with"]
    with_refs = {ref for _, (kind, ref) in landing if kind == "with"}
    with_prs = {int(ref[1:]) for ref in with_refs if ref.startswith("#")}
    external_before_lines = [
        lines[i] for i, (kind, ref) in landing if kind == "before" and not ref.startswith("#")
    ]

    def ref_key(ref: str) -> tuple[str, int]:
        gh, n = ref.split("#")
        return gh.lower(), int(n)

    def generated(kind: str, ref: str) -> str:
        return existing.get((kind, ref), f"Land {kind} {ref}.")

    replacement = [
        *(generated("after", f"#{n}") for n in sorted(set(prerequisites) - with_prs)),
        *(
            generated("after", ref)
            for ref in sorted(set(external_prerequisites) - with_refs, key=ref_key)
        ),
        *with_lines,
        *(generated("before", f"#{n}") for n in sorted(set(dependents) - with_prs)),
        *external_before_lines,
    ]

    landing_indices = {i for i, _ in landing}
    at_end = bool(landing) and all(
        i in landing_indices or not lines[i].strip() for i in range(landing[0][0], len(lines))
    )
    if landing and not at_end:
        insertion = landing[0][0]
        lines = [line for i, line in enumerate(lines) if i not in landing_indices]
        lines[insertion:insertion] = replacement
        if not replacement:
            # Remove one blank line that only separated the landing-order block from the body.
            if insertion == 0 and lines and not lines[0]:
                lines.pop(0)
            elif 0 < insertion < len(lines) and not lines[insertion - 1] and not lines[insertion]:
                lines.pop(insertion)
    elif landing or replacement:
        lines = lines[: landing[0][0]] if landing else lines
        # Remove the blank lines that separated a final landing-order block from the body.
        while lines and not lines[-1].strip():
            lines.pop()
        if replacement:
            lines = replacement + ([""] if lines and lines[0] else []) + lines
    else:
        return body

    return "\n".join(lines) + ("\n" if final_newline else "")


class Model:
    """The dependencies among the open PRs of a repository."""

    def __init__(self, repo: Repo, cfg: dict[str, Any]) -> None:
        """Find the dependencies among the open PRs of repo, which load_repo has read.

        unite_partners must be called before the dependency graph is used.
        """
        self.repo = repo
        rc = cfg["repos"][repo.name]
        self.excluded = set(rc.get("excluded", {}).get("prs", []))
        not_prereq = set(rc.get("not_prerequisites", []))
        open_prs = set(repo.prs) - self.excluded
        self.open = open_prs
        self.stated: dict[int, set[int]] = {}
        self.stated_dependents: dict[int, set[int]] = {}
        self.stated_partners: dict[int, set[int]] = {}
        self.external_partners: dict[int, set[str]] = {}
        self.stated_closed: dict[int, list[ClosedPr]] = {}
        # The open PRs in other repositories that each PR depends on.
        self.external: dict[int, list[str]] = {}
        # The PRs in other repositories whose state GitHub cannot report and that each PR
        # depends on.  A PR is not blocked by them, but its description keeps its "Land after"
        # lines that name them.
        self.unknown_external: dict[int, list[str]] = {}
        # This model and the models that unite_partners unites it with, as a map from each
        # one's lowercase GitHub slug, such as "org/repo", to the model.
        self.by_gh: dict[str, Model] = {repo.gh.lower(): self}
        relations = {n: stated_relations(repo.prs[n]["body"], repo) for n in open_prs}
        # Look up all the states at once.  state_of and external_state look up each state
        # that remains, such as one that query_pr_states omits because GitHub does not return
        # its repository, and they warn about each state that GitHub cannot report.
        external = {e for s in relations.values() for e in s.external_prerequisites} | {
            e for refs in rc.get("extra_external_dependencies", {}).values() for e in refs
        }
        internal = {
            f"{repo.gh}#{m}" for s in relations.values() for m in s.prerequisites - set(repo.prs)
        }
        for ref, state in query_pr_states((external - set(EXTERNAL_STATE)) | internal).items():
            if ref in external:
                EXTERNAL_STATE[ref] = state
            else:
                repo.closed_state[int(ref.split("#")[1])] = state if state != "open" else None
        configured_external = {
            int(n): set(refs) for n, refs in rc.get("extra_external_dependencies", {}).items()
        }
        for n in open_prs:
            s = relations[n]
            names = s.prerequisites - {n}
            self.stated[n] = names & open_prs
            self.stated_dependents[n] = (s.dependents - {n}) & open_prs
            self.stated_partners[n] = (s.partners - {n}) & open_prs
            self.external_partners[n] = s.external_partners
            self.stated_closed[n] = sorted(
                ClosedPr(m, state) for m in names - set(repo.prs) if (state := repo.state_of(m))
            )
            refs = s.external_prerequisites | configured_external.get(n, set())
            self.external[n] = external_in_state(refs, "open")
            self.unknown_external[n] = external_in_state(refs, UNKNOWN_STATE)
        # A stacked PR depends on the PR whose branch is its base branch:  its branch is
        # updated from that PR's branch.
        self.base_pr: dict[int, int] = {}
        by_head = {(pr["owner"].lower(), pr["headRefName"]): m for m, pr in repo.prs.items()}
        for n in open_prs:
            base = repo.prs[n]["baseRefName"]
            if base != repo.default_branch:
                m = by_head.get((repo.owner.lower(), base))
                if m in open_prs:
                    self.base_pr[n] = m
        # The dependencies that the config adds, as a map from a PR's number to the numbers of
        # the PRs that it depends on.
        self.extra: defaultdict[int, set[int]] = defaultdict(set)
        for a, b in rc.get("extra_dependencies", []):
            if a in open_prs and b in open_prs:
                self.extra[a].add(b)

        def said_after(a: int, b: int) -> bool:
            """Return True if a description or the config says that PR a lands after PR b.

            Returns:
                True if PR a's description says to land after PR b, PR b's description says
                to land before PR a, or the config says that PR a depends on PR b.
            """
            return b in self.stated[a] or a in self.stated_dependents[b] or b in self.extra[a]

        # A stacked PR is one of two kinds.  A change that builds on the base PR lands after
        # the base PR.  A fix to the base PR, which fixes a problem in the base PR's branch,
        # lands into that branch before the base PR lands:  its description says
        # "Land before #M", the base PR's description says "Land after #N", or the config
        # says that the base PR depends on it; and nothing says the reverse.  If something
        # does, the statements contradict each other, and the PRs form a cycle of
        # dependencies.
        # `lands_into` maps each fix to its base PR.
        self.lands_into: dict[int, int] = {
            n: m for n, m in self.base_pr.items() if said_after(m, n) and not said_after(n, m)
        }

        def landing_chain(n: int) -> list[int]:
            """Return PR n and the PRs that it lands into, transitively, such as [3, 2, 1].

            In the example, 3 is a fix to 2, which is a fix to 1, which is not a fix.  When 3
            lands into 2's branch and 2 lands into 1's branch, 1's branch receives 3's commits.

            Returns:
                PR n, followed by the base PR of each PR in the list that is a fix.
            """
            chain = [n]
            while (m := self.lands_into.get(chain[-1])) is not None and m not in chain:
                chain.append(m)
            return chain

        # The fixes to each PR, as a map from a base PR's number to the numbers of its fixes.
        fixes: defaultdict[int, set[int]] = defaultdict(set)
        for n, m in self.lands_into.items():
            fixes[m].add(n)
        # Two graphs relate the open PRs.  `deps`, the landing graph, maps each PR to the PRs
        # that must land before it.  `update_deps`, the update graph, maps each PR to the PRs
        # whose branches its branch is updated from.  They differ because of fixes:  a fix
        # lands before its base PR, but its branch is updated from the base PR's branch.
        deps: defaultdict[int, set[int]] = defaultdict(set)
        update_deps: defaultdict[int, set[int]] = defaultdict(set)
        for n in open_prs:
            deps[n] |= self.stated[n] | self.extra[n]
            for m in self.stated_dependents[n]:
                deps[m].add(n)
        # A base PR's branch is not updated from its fixes' branches.
        for n in open_prs:
            update_deps[n] |= deps[n] - fixes[n]
        for n, m in self.base_pr.items():
            if n in self.lands_into:
                deps[m].add(n)
            else:
                deps[n].add(m)
            update_deps[n].add(m)
        for a, b in repo.contains:
            if (
                a in open_prs
                and b in open_prs
                and b not in not_prereq
                and (b, a) not in repo.contains
            ):
                update_deps[a].add(b)
                # A fix does not wait for the commits that its branch contains, because it
                # lands into its base PR's branch.  The PR at the end of its landing chain,
                # which receives those commits, waits for them instead, unless they are the
                # commits of a PR in the chain.
                chain = landing_chain(a)
                if b not in chain:
                    deps[chain[-1]].add(b)
        # A branch that is updated from a fix's branch receives the commits of every PR in
        # the fix's landing chain.  So the PR at the end of the branch's own landing chain
        # waits for the PR at the end of the fix's landing chain, as if the branch contained
        # that PR's commits.
        for a in open_prs:
            chain = landing_chain(a)
            for f in update_deps[a] & self.lands_into.keys():
                last = landing_chain(f)[-1]
                if last not in chain:
                    deps[chain[-1]].add(last)
        self.deps = deps
        self.update_deps = update_deps
        # The members, in this repository, of each PR's land-with unit.
        self.unit = {n: {n} for n in open_prs}
        # The members, in every repository, of each PR's land-with unit, as pairs of a
        # lowercase GitHub slug, such as "org/repo", and a PR number.
        self.cross_repo_unit = {n: {(repo.gh.lower(), n)} for n in open_prs}
        # The external prerequisites that each PR has because of its land-with unit.
        self.inherited_external: dict[int, set[str]] = {}

    def compute_graph(self) -> None:
        """Set the landing and update graphs from the dependencies that unite_partners set."""
        open_prs, contains = self.open, self.repo.contains
        # The unit members whose commits each PR's branch contains, but not vice versa.
        covered = {
            n: {m for m in self.unit[n] - {n} if (n, m) in contains and (m, n) not in contains}
            for n in open_prs
        }
        # `direct` maps each open PR to its direct prerequisites:  the transitive reduction
        # of the landing graph, plus the PR's fixes.
        self.all_deps, self.direct = self.reduce(self.deps, covered)
        # A fix lands into its base PR's branch, so it is a direct prerequisite of its base
        # PR, even when the base PR also depends on it through another fix.  Otherwise, the
        # base PR's description would not say to land after the fix, nor the fix's
        # description to land before the base PR, and the next run would take the fix to
        # build on its base PR.  A land-with partner is never a direct prerequisite.
        for f, m in self.lands_into.items():
            if f in self.all_deps[m] and f not in self.unit[m]:
                self.direct[m].add(f)
        self.cyclic = self.cycle_members(self.deps, self.all_deps)
        self.dependents: defaultdict[int, set[int]] = defaultdict(set)
        for n in open_prs:
            for d in self.direct[n]:
                self.dependents[d].add(n)
        self.all_dependents = {n: {m for m in open_prs if n in self.all_deps[m]} for n in open_prs}
        # The PRs in a cycle, and the PRs that depend on one.  A cycle makes their direct
        # dependencies wrong:  each member of a cycle covers the others, so a dependent of
        # the cycle can have no direct prerequisite at all.
        self.cycle_affected = set(self.cyclic).union(*(self.all_dependents[n] for n in self.cyclic))
        self.update_all_deps, self.update_direct = self.reduce(self.update_deps, covered)
        # The PRs in a cycle of the update graph, and the PRs whose branches are updated,
        # directly or transitively, from the branch of a PR in one.  A cycle of the landing
        # graph need not be one of the update graph, as when a fix and its base PR are in a
        # cycle with a third PR.
        update_cyclic = set(self.cycle_members(self.update_deps, self.update_all_deps))
        self.update_cycle_affected = update_cyclic | {
            n for n in open_prs if self.update_all_deps[n] & update_cyclic
        }

    def cycle_members(self, deps: dict[int, set[int]], all_deps: dict[int, set[int]]) -> list[int]:
        """Return the PRs that depend on their own land-with unit in the given graph.

        Args:
            all_deps: the transitive closure of deps, as reduce returns it.
            deps: a graph, such as the landing graph, as a map from each open PR's number to
                the numbers of the open PRs that it depends on.

        Returns:
            The sorted numbers of the PRs in a cycle of dependencies, such as two PRs whose
            descriptions say to land each after the other.
        """
        return sorted(n for n in self.open if any(self.unit[n] & all_deps[d] for d in deps[n]))

    def reduce(
        self, deps: dict[int, set[int]], covered: dict[int, set[int]]
    ) -> tuple[dict[int, set[int]], dict[int, set[int]]]:
        """Return the transitive closure and the transitive reduction of the given graph.

        Args:
            deps: a graph, such as the landing graph, as a map from each open PR's number to
                the numbers of the open PRs that it depends on.
            covered: a map from each open PR's number to the members of its land-with unit
                whose commits its branch contains.

        Returns:
            A pair of maps from each open PR's number:  to the PRs that it depends on directly
            or transitively, and to the PRs that it depends on directly.  In the transitive
            reduction, a dependency on a PR also covers the PRs that covered gives for it.
        """
        all_deps = {n: self.closure(deps, n) for n in self.open}
        direct: dict[int, set[int]] = {}
        for n in self.open:
            indirect = (
                set().union(*(all_deps[d] | covered[d] for d in all_deps[n]))
                if all_deps[n]
                else set()
            )
            direct[n] = all_deps[n] - indirect
        return all_deps, direct

    @staticmethod
    def closure(deps: dict[int, set[int]], n: int) -> set[int]:
        """Compute the transitive dependencies of n.

        Returns:
            Every PR that n depends on, directly or transitively, according to deps.
        """
        seen, todo = set(), list(deps[n])
        while todo:
            d = todo.pop()
            if d not in seen and d != n:
                seen.add(d)
                todo.extend(deps[d])
        return seen

    def in_graph(self, n: int) -> bool:
        """Return whether PR n depends on, or is depended on by, another open PR.

        Returns:
            True if PR n has a direct prerequisite or a direct dependent.
        """
        return bool(self.direct[n] or self.dependents[n])

    def is_blocked(self, n: int) -> bool:
        """Return True if PR n must wait for another open PR to land.

        Returns:
            True if PR n has a prerequisite, in this or another repository, or is in or after
            a cycle of dependencies.
        """
        return bool(self.direct[n] or self.external[n] or n in self.cycle_affected)

    def unblocked(self) -> list[int]:
        """Return the PRs that depend on no other open PR.

        Returns:
            The sorted numbers of the PRs that are not blocked.
        """
        return sorted(n for n in self.open if not self.is_blocked(n))

    def blocked(self) -> list[int]:
        """Return the PRs that depend on another open PR.

        Returns:
            The sorted numbers of the blocked PRs.
        """
        return sorted(n for n in self.open if self.is_blocked(n))

    def independent(self) -> list[int]:
        """Return the PRs that have no prerequisite and no dependent.

        Returns:
            The sorted numbers of the PRs that are unrelated to every other open PR.
        """
        return sorted(n for n in self.open if not self.in_graph(n) and not self.is_blocked(n))

    def assignees(self, n: int) -> list[str]:
        """Return the assignees of PR n.

        Returns:
            The GitHub logins of the PR's assignees.
        """
        return [a["login"] for a in self.repo.prs[n]["assignees"]]

    def assigned_to(self, n: int) -> str:
        """Return the "Assigned to" cell of PR n.

        Returns:
            The PR's assignees, as an English list.
        """
        return and_list(self.assignees(n))

    def conflicting_prerequisites(self, n: int) -> set[int]:
        """Return the PRs that PR n's branch is updated from and whose branches conflict with it.

        Returns:
            The numbers of the direct prerequisites of PR n in the update graph whose branches
            cannot be merged cleanly into PR n's branch.
        """
        return {d for d in self.update_direct[n] if branches_conflict(self.repo, n, d)}

    def unresolved_threads(self, n: int) -> str:
        """Return the "Unresolved threads" cell of PR n.

        Returns:
            The parts that apply, separated by single spaces:  the number of the PR's
            review threads that are neither resolved nor outdated, if the PR has any;
            a red X that links to the PR's failed check or its Checks tab (see
            Repo.failed_link) if the PR's CI failed, or a green checkmark if its CI completed
            and passed, or a red X that links to the skipped check if the CI service skipped a
            check due to merge conflicts but the PR has no conflict that the shuffle arrows
            would show, so someone must rerun the CI; shuffle arrows (🔀) if merging the
            default branch, or a branch that the PR's branch is updated from, into the PR would
            conflict, in any file; and a red clockwise arrow (CYCLE_MARK) if the PR is in, or
            depends on, a cycle of dependencies.  If GitHub could not say what the review
            threads and the CI results are, a "?" replaces the first two parts.  The result is
            "" if no part applies.
        """
        reviews_and_ci = self.repo.reviews_and_ci
        ci = reviews_and_ci.ci_state(n)
        conflicts = n in self.repo.master_conflicts or bool(self.conflicting_prerequisites(n))
        cell = ["?"] if ci == "unknown" else []
        if thread_count := reviews_and_ci.thread_counts.get(n):
            cell.append(str(thread_count))
        if ci == "failed":
            cell.append(self.repo.failed_link(n))
        elif ci == "passed":
            cell.append("✅")
        elif n in reviews_and_ci.ci_skipped and not conflicts:
            cell.append(self.repo.failed_link(n))
        if conflicts:
            cell.append("🔀")
        if n in self.cycle_affected:
            cell.append(CYCLE_MARK)
        return " ".join(cell)

    def head_status(self, a: int, b: int) -> str:
        """Return whether a's branch has b's current commits.

        Returns:
            "yes", "newest" (a lacks only b's newest commits), or "none".
        """
        g = ["git", "-C", self.repo.clone]
        pa, pb = f"refs/remotes/pr/{a}", f"refs/remotes/pr/{b}"
        if succeeds([*g, "merge-base", "--is-ancestor", pb, pa]):
            return "yes"
        missing = run(
            [*g, "rev-list", "--no-merges", pb, f"^{pa}", "^refs/remotes/csm/master"]
        ).split()
        if not missing:
            return "yes"  # a lacks only merge commits of b
        own = run([*g, "rev-list", "--no-merges", pb, "^refs/remotes/csm/master"]).split()
        return "none" if len(missing) == len(own) else "newest"

    @staticmethod
    def graph_levels(direct: dict[int, set[int]]) -> dict[int, int]:
        """Return each PR's level in the given graph.

        Args:
            direct: a graph of direct prerequisites, such as `direct` or `update_direct`, as
                a map from each open PR's number to the numbers of its direct prerequisites.

        Returns:
            A map from each PR that has a direct prerequisite or a direct dependent in direct
            to 1 plus the largest level of its direct prerequisites, or to 1 if it has none.
        """
        level: dict[int, int] = {}

        def lev(n: int) -> int:
            if n not in level:
                level[n] = 1  # provisional, so that a cycle of dependencies terminates
                level[n] = 1 + max((lev(d) for d in direct[n]), default=0)
            return level[n]

        for n, ds in direct.items():
            if ds:
                lev(n)
        return level

    @functools.cached_property
    def levels(self) -> dict[int, int]:
        """Each PR's level in the landing graph (see graph_levels)."""
        return self.graph_levels(self.direct)

    @functools.cached_property
    def update_levels(self) -> dict[int, int]:
        """Each PR's level in the update graph (see graph_levels)."""
        return self.graph_levels(self.update_direct)

    def chain_candidates(self) -> set[int]:
        """Return the PRs that a `git-push-to` chain can contain.

        Returns:
            The numbers, such as 123, of the open PRs whose head repository exists and that
            are not in or after a cycle of the update graph (see update_cycle_affected).
        """
        return {n for n in self.open - self.update_cycle_affected if self.repo.prs[n]["owner"]}

    @functools.cached_property
    def dormant_omitted(self) -> set[int]:
        """The dormant PRs (see dormant_prs) that the dependency chains with conflicts omit.

        The chains omit each dormant PR that chain_candidates returns and whose branch no
        PR that is not dormant and that chain_candidates returns is updated from, directly
        or transitively.  A PR that is not dormant and that builds on a dormant PR keeps the
        dormant PR's branch in use, so the chains keep both.  Each dormant PR whose branch
        is updated from an omitted PR's branch is also omitted, so no chain pushes from an
        omitted branch.
        """
        candidates = self.chain_candidates()
        dormant = self.repo.dormant & candidates
        active = candidates - dormant
        return {d for d in dormant if not any(d in self.update_all_deps[n] for n in active)}

    @functools.cached_property
    def dormant_conflicting(self) -> list[int]:
        """The PRs of dormant_omitted that the dependency chains with conflicts would contain.

        They are the PRs that the chains would contain if the chains omitted no dormant PR
        and if every branch had a working copy, in order of PR number.
        """
        chains = update_chains(self, self.chain_candidates(), True)
        in_chains = set().union(*(c.prs for c in conflicting_chains(self.repo, chains, True)))
        return sorted(self.dormant_omitted & in_chains)

    def deepest_roots(self) -> set[int]:
        """Return the first PR of each longest path of prerequisites in the dependency graph.

        A path of prerequisites is a list of this repository's PRs, each a direct
        prerequisite of the next, whose first PR has no prerequisite in this repository,
        such as [1, 4, 7] if PR 7 depends directly on PR 4 and PR 4 on PR 1.  Prerequisites
        in other repositories are ignored, so the first PR can have some.  A longest path
        ends at a PR whose level (see levels) is the largest.  Several paths can be longest.

        Returns:
            The numbers, such as 123, of the PRs that start a longest path, or the empty set
            if no PR is in the dependency graph.
        """
        level = self.levels
        deepest = max(level.values(), default=0)
        roots, seen = set(), set()
        todo = [n for n, v in level.items() if v == deepest]
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            # A prerequisite on a longest path is one level below n.
            on_path = [d for d in self.direct[n] if level[d] == level[n] - 1]
            if on_path:
                todo.extend(on_path)
            else:
                roots.add(n)
        return roots

    def components(self) -> list[list[int]]:
        """Compute the connected components of the dependency graph.

        Returns:
            The components, each a sorted list of PR numbers, ordered by their smallest PR.
        """
        nodes = sorted(n for n in self.open if self.in_graph(n))
        seen, comps = set(), []
        for n in nodes:
            if n in seen:
                continue
            comp, todo = set(), [n]
            while todo:
                m = todo.pop()
                if m in comp:
                    continue
                comp.add(m)
                todo.extend(self.direct[m] | self.dependents[m])
            seen |= comp
            comps.append(sorted(comp))
        return comps


def unite_partners(models: list[Model]) -> None:
    """Make each set of land-with partners one unit, and compute each model's graph.

    The partners of a PR are the PRs that its description says to land with it, and the
    PRs whose descriptions say to land with it, in any of the models' repositories.  A unit
    is a set of PRs that are connected by the partner relation.  Each member of a unit
    depends on every prerequisite of every member, and on no member.  In the update graph
    (see Model.update_deps), each member's branch is updated from the branches that its
    description and commits say, and from each branch that another member's branch is
    updated from and that is a prerequisite of the member.  So a fix's branch is updated
    from its base PR's branch, but the branches of the fix's partners are not.
    """
    by_gh = {m.repo.gh.lower(): m for m in models}
    for model in models:
        model.by_gh = by_gh
    neighbors = defaultdict(set)  # (model, PR number) -> partners
    for model in models:
        for n in model.open:
            partners = {(model, m) for m in model.stated_partners[n]}
            for ref in model.external_partners[n]:
                gh, m = ref.split("#")
                other = by_gh.get(gh.lower())
                if other and int(m) in other.open:
                    partners.add((other, int(m)))
            for p in partners:
                neighbors[model, n].add(p)
                neighbors[p].add((model, n))
    seen = set()
    for start in list(neighbors):
        if start in seen:
            continue
        unit, todo = set(), [start]
        while todo:
            member = todo.pop()
            if member not in unit:
                unit.add(member)
                todo.extend(neighbors[member])
        seen |= unit
        # The prerequisites of the unit:  a map from (lowercase repository, PR number) to the
        # PR's reference.
        prereqs = {}
        for model, n in unit:
            gh = model.repo.gh
            prereqs.update({(gh.lower(), d): f"{gh}#{d}" for d in model.deps[n]})
            for ref in model.external[n]:
                g, d = ref.split("#")
                prereqs[g.lower(), int(d)] = ref
        members = {(model.repo.gh.lower(), n) for model, n in unit}
        prereqs = {key: ref for key, ref in prereqs.items() if key not in members}
        # The branches that the unit's members' branches are updated from, in each model.
        updated_from: defaultdict[Model, set[int]] = defaultdict(set)
        for model, n in unit:
            updated_from[model] |= model.update_deps[n]
        for model, n in unit:
            gh = model.repo.gh.lower()
            model.unit[n] = {m for other, m in unit if other is model}
            model.cross_repo_unit[n] = {(other.repo.gh.lower(), m) for other, m in unit}
            model.deps[n] = {d for (g, d) in prereqs if g == gh and d in model.open}
            model.update_deps[n] = (
                model.update_deps[n] | (updated_from[model] & model.deps[n])
            ) - model.unit[n]
            inherited = {ref for (g, _), ref in prereqs.items() if g != gh} - set(model.external[n])
            model.inherited_external[n] = inherited
            model.external[n] = sorted(set(model.external[n]) | inherited)
    for model in models:
        model.compute_graph()


def load_models(cfg: dict[str, Any], pairwise: bool = True) -> list[Model]:
    """Read the open PRs of each repository that cfg describes, and model their dependencies.

    load_models omits a repository that it cannot load:  one whose default branch or open
    PRs it cannot read, or whose open PRs it cannot analyze.  It prints a warning about such
    a repository on standard error, and omitted_repositories names the repository.

    Returns:
        The model of each repository that load_models does not omit, in the order that cfg
        gives.
    """
    models = []
    for name in cfg["order"]:
        try:
            repo = Repo(name, cfg["repos"][name])
            load_repo(repo, pairwise=pairwise)
            model = Model(repo, cfg)
        except CommandError as error:
            rc = cfg["repos"][name]
            print(
                f"pr-status: warning: skipping {rc['gh']} in {rc['clone']}, which pr-status"
                f" cannot load: {brief_command(error.cmd)}"
                f" failed:\n{error.stderr.rstrip()}",
                file=sys.stderr,
            )
            continue
        models.append(model)
    unite_partners(models)
    return models


def omitted_repositories(cfg: dict[str, Any], models: list[Model]) -> list[str]:
    """Return the repositories that cfg describes but models omits, as load_models omits them.

    Args:
        cfg: a pr-status config, as load_config returns it.
        models: the models of some of cfg's repositories, as load_models returns them.

    Returns:
        The key in cfg's "repos", such as "daikon", of each repository in cfg's "order"
        that no model in models is of, in that order.
    """
    loaded = {m.repo.name for m in models}
    return [name for name in cfg["order"] if name not in loaded]


class DescriptionUpdate(NamedTuple):
    """An update of a PR's description.

    Attributes:
        model: the Model of the PR's repository.
        number: the PR's number, such as 123.
        body: the PR's updated description.
    """

    model: Model
    number: int
    body: str


class FailedDescriptionUpdate(NamedTuple):
    """An update of a PR's description that GitHub rejected.

    Attributes:
        model: the Model of the PR's repository.
        number: the PR's number, such as 123.
        error: the error of the `gh` command that tried to update the description.
    """

    model: Model
    number: int
    error: subprocess.CalledProcessError


def description_updates(models: list[Model]) -> list[DescriptionUpdate]:
    """Return the updates of the PR descriptions whose conventional landing-order lines are stale.

    A cycle of dependencies makes the direct dependencies of the PRs in it, and of the PRs
    that depend on it, wrong; and their stated landing order is what must be corrected to
    break the cycle.  So the description of such a PR gains or loses no landing-order line,
    and no other description gains or loses a line that names such a PR, except that a line
    that names a PR that is no longer open is removed.  For example, if PRs 1 and 2 are in a
    cycle, and PR 3's description says "Land before #1.", it keeps that line, even though PR
    1's direct prerequisites do not include PR 3.

    A PR that the config excludes is still open, but the dependency analysis ignores it.  So
    description_updates does not update the excluded PR's description, no description gains
    a line that names the excluded PR, and each description keeps its lines that name the
    excluded PR.  Because the analysis ignores each such line, description_updates prints a
    warning to standard error about it.

    A description keeps each "Land after" line that names a PR in another repository whose
    state GitHub cannot report, such as a PR in a private repository.

    Returns:
        A DescriptionUpdate for each such PR description.
    """
    updates = []
    for model in models:
        for n in sorted(model.open):
            body = model.repo.prs[n]["body"]
            for line in malformed_landing_lines(body, model.repo):
                print(
                    f"pr-status: warning: {model.repo.url(n)}:"
                    f" malformed landing-order line: {line}",
                    file=sys.stderr,
                )
            affected = model.cycle_affected
            # Each landing-order line of the description, and the result of landing_line on it.
            lines = [
                (line, p) for line in body.splitlines() if (p := landing_line(line, model.repo.gh))
            ]
            parsed = [p for _, p in lines]
            for line, (_, ref) in lines:
                if ref.startswith("#") and int(ref[1:]) in model.excluded & set(model.repo.prs):
                    print(
                        f"pr-status: warning: {model.repo.url(n)}: the dependency analysis"
                        f" ignores a landing-order line that names an excluded PR: {line}",
                        file=sys.stderr,
                    )
            # The PRs in this repository that are open, including excluded ones, and that the
            # description's "Land after" lines and its "Land before" lines name.
            said = {
                kind: {int(ref[1:]) for k, ref in parsed if k == kind and ref.startswith("#")}
                & set(model.repo.prs)
                for kind in ("after", "before")
            }
            external = model.external[n] + model.unknown_external[n]
            if n in affected:
                prerequisites, dependents = said["after"], said["before"]
                said_after = {ref for kind, ref in parsed if kind == "after"}
                external = [e for e in external if e in said_after]
            else:
                unit = model.unit[n]
                prerequisites = (model.direct[n] - unit) | (said["after"] & model.excluded)
                dependents = (
                    (model.dependents[n] - affected - unit)
                    | (said["before"] & affected)
                    | (said["before"] & model.excluded)
                )
            updated = updated_pr_description(body, model.repo, prerequisites, dependents, external)
            if updated != body:
                updates.append(DescriptionUpdate(model, n, updated))
    return updates


def refresh_description_facts(model: Model, cfg: dict[str, Any], n: int) -> None:
    """Refresh the facts derived from one locally updated PR description."""
    r = model.repo
    s = stated_relations(r.prs[n]["body"], r)
    names = s.prerequisites - {n}
    model.stated[n] = names & model.open
    model.stated_dependents[n] = (s.dependents - {n}) & model.open
    model.stated_partners[n] = (s.partners - {n}) & model.open
    model.external_partners[n] = s.external_partners
    model.stated_closed[n] = sorted(
        ClosedPr(m, state) for m in names - set(r.prs) if (state := r.state_of(m))
    )
    configured = cfg["repos"][r.name].get("extra_external_dependencies", {}).get(str(n), [])
    refs = s.external_prerequisites | set(configured)
    model.external[n] = sorted(
        set(external_in_state(refs, "open")) | model.inherited_external.get(n, set())
    )
    model.unknown_external[n] = external_in_state(refs, UNKNOWN_STATE)


def apply_description_updates(
    updates: Iterable[DescriptionUpdate], cfg: dict[str, Any]
) -> list[FailedDescriptionUpdate]:
    """Write PR description updates to GitHub and reflect them in the in-memory facts.

    Returns:
        The updates that GitHub rejected.
    """
    failures = []
    for model, n, body in updates:
        r = model.repo
        try:
            run(["gh", "pr", "edit", str(n), "-R", r.gh, "--body", body])
        except subprocess.CalledProcessError as error:
            failures.append(FailedDescriptionUpdate(model, n, error))
            continue
        r.prs[n]["body"] = body
        refresh_description_facts(model, cfg, n)
    return failures


def needed_by(model: Model, n: int, short: bool = False) -> str:
    """Return the "Needed by" cell of PR n.

    Args:
        model: a Model.
        n: the number of an open PR of model's repository, such as 123.
        short: True if the cell names each PR as "#N" rather than with the repository's
            prefix, as for Repo.link.

    Returns:
        The PR's direct dependents, followed by its transitive ones, or "" if it has none.  If
        PR n is a fix, which lands into its base PR's branch, the base PR is followed by
        "(lands into its branch)".
    """
    direct = model.dependents[n]
    if not direct:
        return ""
    r = model.repo
    base = model.lands_into.get(n)
    text = and_list(
        r.link(d, short=short) + (" (lands into its branch)" if d == base else "")
        for d in sorted(direct)
    )
    more = model.all_dependents[n] - direct
    if more:
        text += f" (and transitively {r.links(more, short=short)})"
    return text


def external_failed_mark(model: Model, ref: str) -> str:
    """Return the mark that a link to the PR ref carries if the PR's CI failed.

    Args:
        model: a Model.
        ref: a PR in another repository, such as "owner/repo#5".

    Returns:
        If the PR's repository is one of the models that unite_partners united with model,
        the mark that Repo.failed_mark returns for the PR; or "" otherwise.
    """
    gh, n = ref.split("#")
    other = model.by_gh.get(gh.lower())
    return other.repo.failed_mark(int(n)) if other else ""


def depends_on(model: Model, n: int, mark_failed: bool = False, short: bool = False) -> str:
    """Return the "Depends on" cell of PR n.

    If mark_failed is true, each prerequisite whose CI failed is followed by a red X that
    links to the prerequisite's failed check or its Checks tab (see Repo.failed_link), and
    each open prerequisite whose CI results GitHub could not say is followed by a "?".  If
    short is true, the cell names each PR of model's repository as "#N" rather than with the
    repository's prefix, as for Repo.link.

    Returns:
        The PR's direct prerequisites, followed by its transitive ones.  Shuffle arrows (🔀)
        follow each direct prerequisite whose branch cannot be merged cleanly into the PR's,
        and "(fix)" follows each direct prerequisite that is a fix to the PR, which lands
        into the PR's branch.  If no direct prerequisite conflicts but the PR conflicts with
        the default branch, such as master, the cell ends with "(and `master` 🔀)".
    """
    r = model.repo

    def link(d: int) -> str:
        return r.link(d, short=short) + (r.failed_mark(d) if mark_failed else "")

    def ext_link(e: str) -> str:
        return external_link(model, e) + (external_failed_mark(model, e) if mark_failed else "")

    conflicting = model.conflicting_prerequisites(n) & model.direct[n]
    items = [
        link(d)
        + (" 🔀" if d in conflicting else "")
        + (" (fix)" if model.lands_into.get(d) == n else "")
        for d in sorted(model.direct[n])
    ] + [ext_link(e) for e in model.external[n]]
    more = and_list(link(d) for d in sorted(model.all_deps[n] - model.direct[n]))
    # In a cycle of dependencies, a PR can have no direct prerequisite.
    text = and_list(items) if items else more
    if items and more:
        text += f" (and transitively {more})"
    if not conflicting and n in r.master_conflicts:
        text += f" (and `{r.default_branch}` 🔀)"
    return text


def table_row(cells: Iterable[str]) -> str:
    """Return a Markdown table row containing cells.

    Each cell is stripped of leading and trailing whitespace and then padded with exactly one
    space on each side, as in "| a | b |", and an empty cell is written as "| |".  This is the
    "compact" table style that markdownlint's rule MD060 checks.  Pipe characters within a cell
    are escaped so that they do not create extra columns.

    Returns:
        A Markdown table row.
    """
    escaped = (re.sub(r"(?<!\\)\|", r"\\|", cell.strip()) for cell in cells)
    return "|" + "".join(f" {cell} |" if cell else " |" for cell in escaped)


def author_heading(show_author: bool) -> list[str]:
    """Return the heading of the "Author" column of a table of PRs.

    Args:
        show_author: true if the table has an "Author" column.

    Returns:
        ["Author"] if show_author, else the empty list.
    """
    return ["Author"] if show_author else []


def author_cells(repo: Repo, n: int, show_author: bool) -> list[str]:
    """Return the "Author" cell of the given PR's row in a table of PRs.

    Args:
        repo: a repository.
        n: the number of an open PR in the repository, such as 123.
        show_author: true if the table has an "Author" column.

    Returns:
        A list of the GitHub login of the PR's author, such as ["octocat"], if show_author,
        else the empty list.
    """
    return [repo.prs[n]["author"]["login"]] if show_author else []


def title(model: Model, cfg: dict[str, Any], n: int) -> str:
    """Return the title of PR n.

    Returns:
        The PR's title from the config, or else from GitHub.
    """
    return cfg["repos"][model.repo.name].get("titles", {}).get(str(n), model.repo.prs[n]["title"])


class LinkEntry(NamedTuple):
    """An entry of the directory that holds the working copy directories that is a symbolic link.

    Attributes:
        target: the link's target, such as "daikon-branch-main".
    """

    target: str


class GitEntry(NamedTuple):
    """An entry of the directory that holds the working copy directories that is a git clone.

    Attributes:
        owner: the lowercase owner of the clone's origin on GitHub, such as "plume-lib", or ""
            if the origin is not on GitHub.
        repo_name: the lowercase name of the clone's origin on GitHub, such as "daikon", or the
            origin's URL if it is not on GitHub.
        branch: the clone's current branch, such as "main", or "" if HEAD is detached.
    """

    owner: str
    repo_name: str
    branch: str


class PlainEntry(NamedTuple):
    """A plain directory in the directory that holds the working copy directories.

    A plain directory is neither a symbolic link nor a git clone.
    """


# An entry of the directory that holds the working copy directories.
DirectoryEntry = LinkEntry | GitEntry | PlainEntry

DIRECTORIES: dict[str, DirectoryEntry] | None = None


def scan_directories(base: str) -> dict[str, DirectoryEntry]:
    """Classify each entry of base, once.

    Returns:
        A map from each entry of base to a LinkEntry, a GitEntry, or a PlainEntry.
    """
    global DIRECTORIES
    if DIRECTORIES is None:
        DIRECTORIES = {}
        for path in sorted(pathlib.Path(base).iterdir()):
            d = path.name
            if d.startswith(".") or not (path.is_dir() or path.is_symlink()):
                continue
            if path.is_symlink():
                DIRECTORIES[d] = LinkEntry(str(path.readlink()))
                continue
            try:
                url = run(["git", "-C", str(path), "remote", "get-url", "origin"]).strip()
                branch = run(["git", "-C", str(path), "branch", "--show-current"]).strip()
            except subprocess.CalledProcessError:
                DIRECTORIES[d] = PlainEntry()
                continue
            m = re.search(r"github\.com[:/]+([^/]+)/(.+?)(?:\.git)?/?$", url)
            if m:
                DIRECTORIES[d] = GitEntry(m[1].lower(), m[2].lower(), branch)
            else:
                DIRECTORIES[d] = GitEntry("", url, branch)
    return DIRECTORIES


# The git clones among DIRECTORIES, or None if they have not been computed since
# DIRECTORIES changed.
GIT_ENTRIES: dict[str, GitEntry] | None = None


def git_entries(base: str) -> dict[str, GitEntry]:
    """Return the git clones among the entries of base, once.

    Returns:
        A map from each entry of base that is a git clone to its GitEntry.
    """
    global GIT_ENTRIES
    if GIT_ENTRIES is None:
        GIT_ENTRIES = {
            d: info for d, info in scan_directories(base).items() if isinstance(info, GitEntry)
        }
    return GIT_ENTRIES


def pr_directories(repo: Repo, pr: dict[str, Any], base: str) -> list[str]:
    """Find the working copies of a PR's branch.

    Returns:
        The entries of base whose current branch is the PR's head branch and whose origin is
        the PR's head repository or the upstream repository.
    """
    owner, name = repo.gh.lower().split("/")
    result = []
    for d, info in git_entries(base).items():
        if (
            info.repo_name == name
            and info.branch == pr["headRefName"]
            and (
                info.owner == pr["owner"].lower()
                or (info.owner == owner and info.branch != repo.default_branch)
            )
        ):
            result.append(d)
    return result


def pr_directory(repo: Repo, n: int, base: str) -> str:
    """Return the "Directory" cell of PR n.

    Returns:
        The PR's working copies, or "(none)".
    """
    dirs = pr_directories(repo, repo.prs[n], base)
    return ", ".join(f"`{base}/{d}/`" for d in dirs) if dirs else "(none)"


# (GitHub repository, branch) -> gh JSON of every PR with that head branch
PRS_WITH_HEAD: dict[tuple[str, str], list[dict[str, Any]]] = {}


def prs_with_head(repo: Repo, branch: str) -> list[dict[str, Any]]:
    """Find the PRs, in any state and from any fork, whose head branch is branch.

    Returns:
        The gh JSON of each PR:  its number, state, and head repository's owner.
    """
    key = repo.gh, branch
    if key not in PRS_WITH_HEAD:
        PRS_WITH_HEAD[key] = json.loads(
            run(
                [
                    "gh",
                    "pr",
                    "list",
                    "-R",
                    repo.gh,
                    "--state",
                    "all",
                    "--head",
                    branch,
                    "--json",
                    "number,state,headRepositoryOwner",
                ]
            )
        )
    return PRS_WITH_HEAD[key]


def head_owner(pr: dict[str, Any]) -> str:
    """Return the lowercase owner of a PR's head repository, from gh JSON.

    Returns:
        The owner, or "" if the head repository has been deleted.
    """
    return (pr.get("headRepositoryOwner") or {}).get("login", "").lower()


def pr_state(pr: dict[str, Any]) -> str:
    """Return the state of a PR, from gh JSON.

    Returns:
        "landed", "closed", or "open".
    """
    return {"MERGED": "landed", "CLOSED": "closed"}.get(pr["state"], pr["state"].lower())


def worktree_paths(path: str | pathlib.Path) -> list[str]:
    """Return the working trees of the repository whose working tree is path.

    Returns:
        The paths of the working trees, the main one first.
    """
    out = run(["git", "-C", str(path), "worktree", "list", "--porcelain"])
    return [
        line.removeprefix("worktree ") for line in out.splitlines() if line.startswith("worktree ")
    ]


def is_linked_worktree(path: str | pathlib.Path) -> bool:
    """Return whether path is a linked working tree, which `git worktree add` created.

    Returns:
        True if path/.git is a file rather than a directory.
    """
    return pathlib.Path(path, ".git").is_file()


def fork_clone(base: str, owner: str, name: str) -> str | None:
    """Find a clone of owner's repository name, in which to create a working tree.

    Returns:
        An entry of base whose origin is owner/name, or None.
    """
    clones = [
        d for d, info in git_entries(base).items() if (info.owner, info.repo_name) == (owner, name)
    ]
    return clones[0] if clones else None


def rename_obstacle(models: list[Model], base: str, d: str, new: str, owner: str) -> str | None:
    """Return why fix_directory cannot rename entry d of base to new without losing information.

    If d's origin is not owner's repository, fix_directory re-creates d as a working tree of
    a clone of owner's repository; then d must be a linked working tree with no staged
    changes, and base must contain such a clone.

    Returns:
        The reason, or None if d can be renamed.
    """
    path = pathlib.Path(base, d)
    info = git_entries(base)[d]
    if any(pathlib.Path(m.repo.clone).resolve() == path.resolve() for m in models):
        return "it is the clone that pr-status analyzes"
    if new != d:
        if pathlib.Path(base, new).exists() or pathlib.Path(base, new).is_symlink():
            return f"{new} exists"
        for e, other in scan_directories(base).items():
            if (
                isinstance(other, LinkEntry)
                and pathlib.Path(base, other.target).resolve() == path.resolve()
            ):
                return f"{e} links to it"
    if info.owner != owner:
        origin = f"{info.owner}/{info.repo_name}"
        if not is_linked_worktree(path):
            return f"its origin is {origin}, and it is not a linked working tree"
        if fork_clone(base, owner, info.repo_name) is None:
            return f"its origin is {origin}, and no entry is a clone of {owner}/{info.repo_name}"
        if not succeeds(["git", "-C", str(path), "diff", "--cached", "--quiet"]):
            return f"its origin is {origin}, and it has staged changes"
    return None


def record_directory(base: str, d: str, new: str, info: DirectoryEntry) -> None:
    """Record in the result of scan_directories that entry d of base is now new, with info."""
    global DIRECTORIES, GIT_ENTRIES
    entries = scan_directories(base)
    del entries[d]
    entries[new] = info
    DIRECTORIES = dict(sorted(entries.items()))
    GIT_ENTRIES = None


def fix_directory(base: str, d: str, new: str, owner: str) -> str | None:
    """Rename entry d of base to new, and make its origin owner's repository.

    If d's origin is another repository, re-create d as a working tree of a clone of owner's
    repository, retaining every file in d, including untracked and ignored ones.  Otherwise,
    rename d, which may be a main or a linked working tree.  rename_obstacle must have
    returned None.

    Returns:
        None, or a problem that prevented completing the fix.
    """
    info = git_entries(base)[d]
    path, new_path = pathlib.Path(base, d), pathlib.Path(base, new)
    if info.owner == owner:
        if is_linked_worktree(path):
            run(["git", "-C", str(path), "worktree", "move", str(path), str(new_path)])
        else:
            path.rename(new_path)
            if len(worktree_paths(new_path)) > 1:
                # Each linked working tree refers to the main one by its path.
                run(["git", "-C", str(new_path), "worktree", "repair"])
        record_directory(base, d, new, info)
        return None
    branch = info.branch
    old = ["git", "-C", str(path)]
    clone = fork_clone(base, owner, info.repo_name)
    assert clone is not None, "rename_obstacle checks that there is a clone"
    fork = ["git", "-C", str(pathlib.Path(base, clone))]
    head = run([*old, "rev-parse", "HEAD"])
    status = run([*old, "status", "--porcelain"])
    created = run([*old, "config", "--default", "", f"branch.{branch}.createdforbranchdirectory"])
    # Fetching fails if it would lose commits of the fork's branch, or if the fork's branch is
    # checked out.  Nothing has changed yet.
    run([*fork, "fetch", str(path), f"refs/heads/{branch}:refs/heads/{branch}"])
    if succeeds([*fork, "fetch", "--quiet", "origin", branch]):
        run([*fork, "branch", "--quiet", f"--set-upstream-to=origin/{branch}", branch])
    if created.strip():
        run([*fork, "config", f"branch.{branch}.createdforbranchdirectory", created.strip()])
    main_worktree = worktree_paths(path)[0]
    # A name that starts with "." is not an entry for scan_directories.
    holder = pathlib.Path(base, f".pr-status-{d}")
    run([*old, "worktree", "move", str(path), str(holder)])
    new_git = ["git", "-C", str(new_path)]
    try:
        run([*fork, "worktree", "add", "--quiet", "--no-checkout", str(new_path), branch])
        for entry in holder.iterdir():
            if entry.name != ".git":
                entry.rename(new_path / entry.name)
        run([*new_git, "reset", "--quiet"])
        record_directory(base, d, new, GitEntry(owner, info.repo_name, branch))
        if (
            run([*new_git, "rev-parse", "HEAD"]) != head
            or run([*new_git, "status", "--porcelain"]) != status
        ):
            return f"the git status of {new} differs from that of {d}, which is now {holder}"
    except subprocess.CalledProcessError as error:
        return f"{command_failure(error)}; {d} is now {holder}"
    except OSError as error:
        return f"{error}; {d} is now {holder}"
    run(["git", "-C", main_worktree, "worktree", "remove", "--force", str(holder)])
    return None


def directory_problems(
    models: list[Model], base: str, fix: bool = False
) -> tuple[list[str], list[str]]:
    """Find the directories that do not follow the naming and remote conventions.

    A working copy of a PR's branch from OWNER is named PROJECT-fork-OWNER-branch-BRANCH (or
    PROJECT-fork-OWNER), and its origin is OWNER's repository.  A PR from the upstream
    repository's owner may also be in PROJECT-branch-BRANCH (or PROJECT).  A "/" in BRANCH is
    written as "-".

    If fix is true, rename each misnamed working copy to PROJECT-fork-OWNER-branch-BRANCH, and
    re-create each working copy whose origin is not OWNER's repository as a working tree of a
    clone of OWNER's repository (see fix_directory), unless it is the working copy of more
    than one PR or fixing it might lose information (see rename_obstacle).

    Returns:
        A pair:  one line for each problem, and one line for each fix.
    """
    by_repo = {m.repo.gh.lower().split("/")[1]: m.repo for m in models}
    problems = []
    renames = []

    def fix_or_report(d: str, ref: str, new: str, owner: str, problem: str) -> None:
        """Fix entry d of base, the working copy of ref; report problem if that fails."""
        obstacle = rename_obstacle(models, base, d, new, owner)
        if obstacle is None:
            info = git_entries(base)[d]
            clone = fork_clone(base, owner, info.repo_name) if info.owner != owner else None
            try:
                obstacle = fix_directory(base, d, new, owner)
            except subprocess.CalledProcessError as error:
                obstacle = command_failure(error)
            if obstacle is None:
                fixed = d if new == d else f"{d} -> {new}"
                if clone:
                    fixed += f", now a working tree of {clone}"
                renames.append(f"{fixed} (the working copy of {ref})")
                return
        problems.append(f"{problem}; not fixed: {obstacle}")

    wanted = defaultdict(list)  # directory -> [(PR reference, new name, PR owner)]
    for m in models:
        r = m.repo
        for n in sorted(r.prs):
            pr = r.prs[n]
            owner = pr["owner"].lower()
            branch = pr["headRefName"].replace("/", "-")
            names = {f"{r.dir_name}-fork-{owner}-branch-{branch}", f"{r.dir_name}-fork-{owner}"}
            if owner == r.owner.lower():
                names |= {f"{r.dir_name}-branch-{branch}", r.dir_name}
            names = {name.lower() for name in names}
            for d in pr_directories(r, pr, base):
                if d.lower() not in names:
                    new = f"{r.dir_name}-fork-{pr['owner']}-branch-{branch}"
                    wanted[d].append((r.ref(n), new, owner))
    for d, prs in sorted(wanted.items()):
        if fix and len(prs) == 1:
            ref, new, owner = prs[0]
            fix_or_report(
                d, ref, new, owner, f"{d}: the working copy of {ref} should be named {new}"
            )
            continue
        problems += [f"{d}: the working copy of {ref} should be named {new}" for ref, new, _ in prs]
    for d, info in git_entries(base).items():
        r = by_repo.get(info.repo_name)
        if r is None or info.owner != r.owner.lower() or info.branch in (r.default_branch, ""):
            continue
        prs = prs_with_head(r, info.branch)
        if any(head_owner(p) == info.owner for p in prs):
            continue
        prs = sorted((p for p in prs if head_owner(p)), key=operator.itemgetter("number"))
        lines = [
            f"{d}: its origin is {r.gh}, but the branch {info.branch} of the {pr_state(p)} "
            f"{r.ref(p['number'])} is in {head_owner(p)}/{info.repo_name}"
            for p in prs
        ]
        owners = {head_owner(p) for p in prs}
        # A misnamed directory has already been fixed, or reported, above.
        if fix and len(owners) == 1 and d not in wanted:
            (owner,) = owners
            new = f"{r.dir_name}-fork-{owner}-branch-{info.branch.replace('/', '-')}"
            ref = r.refs(p["number"] for p in prs)
            fix_or_report(d, ref, new, owner, "; ".join(lines))
            continue
        problems += lines
    return problems, renames


# ---------- unblocked documents ----------


def keep(model: Model, n: int, flt: str | dict[str, list[str]]) -> bool:
    """Return whether PR n passes a document's filter.

    Args:
        model: a Model.
        n: the number of an open PR of model's repository, such as 123.
        flt: an unblocked document's filter:  "all", "unassigned", or a dict whose key
            "unassigned_or" maps to GitHub logins, such as {"unassigned_or": ["mernst"]}.

    Returns:
        True if the document should list PR n.
    """
    who = model.assignees(n)
    if isinstance(flt, dict):
        return not who or any(w in flt["unassigned_or"] for w in who)
    if flt == "unassigned":
        return not who
    return True


def unblocked_doc(
    models: list[Model], cfg: dict[str, Any], base: str, doc: dict[str, Any], as_of: str
) -> str:
    """Generate an unblocked document.

    Returns:
        The text of the document that doc describes.
    """
    flt = doc.get("filter", "all")
    show_author = any(m.repo.show_author for m in models)
    lines = [
        f"# {doc['title']}",
        "",
        'An "unblocked" or "nonblocked" pull request is one that depends on no other PR.',
        "",
        f"As of {as_of}.",
        (
            "Generated by `pr-status` from GitHub and `pr-status-config.json`;"
            " do not edit it by hand."
        ),
        f"See `{cfg['documents']['dependencies']}` for how dependencies are determined.",
        "Each of these PRs can land without first landing any other open PR.",
    ]
    if flt == "unassigned":
        lines.append("No one is assigned to any of these PRs.")
    elif flt != "all":
        lines.append(
            f"Each of these PRs is unassigned or assigned to {and_list(flt['unassigned_or'])}."
        )
    lines.append('Some of them are prerequisites of other PRs (see "Needed by").')
    for m in models:
        r = m.repo
        heading = [
            "PR",
            *author_heading(show_author),
            "Assigned to",
            "Unresolved threads",
            "Title",
            "Directory",
            "Needed by",
        ]
        lines += [
            "",
            *([f"## {r.label}", ""] if len(models) > 1 else []),
            table_row(heading),
            "|" + " --- |" * len(heading),
        ]
        for n in m.unblocked():
            if not keep(m, n, flt):
                continue
            cells = [
                r.link(n),
                *author_cells(r, n, show_author),
                m.assigned_to(n),
                m.unresolved_threads(n),
                title(m, cfg, n),
                pr_directory(r, n, base),
                needed_by(m, n, short=True),
            ]
            lines.append(table_row(cells))
    # Each model, its excluded PRs that are open, and the reason for excluding them.
    excluded = [
        (
            m,
            m.excluded & set(m.repo.prs),
            cfg["repos"][m.repo.name].get("excluded", {}).get("reason"),
        )
        for m in models
    ]
    if any(prs for _, prs, _ in excluded):
        lines += ["", "## Excluded by decision", ""]
        for m, prs, reason in excluded:
            if prs:
                lines.append(f"* {m.repo.label}: {reason or m.repo.links(prs) + '.'}")
    lines += ["", "## Excluded because they depend on another PR", ""]
    for m in models:
        items = []
        for n in m.blocked():
            on = [m.repo.link(d) for d in sorted(m.direct[n])] + [
                external_link(m, e) for e in m.external[n]
            ]
            # In a cycle of dependencies, a PR can have no direct prerequisite.
            on_text = ", ".join(on) or depends_on(m, n)
            items.append(f"{m.repo.link(n)} (on {on_text})")
        if items:
            lines.append(f"* {m.repo.label}: {', '.join(items)}.")
    if flt != "all":
        lines += [
            "",
            "## Excluded because they are assigned to someone"
            + ("" if flt == "unassigned" else " else"),
            "",
        ]
        for m in models:
            by = defaultdict(list)
            for n in m.unblocked():
                if not keep(m, n, flt):
                    by[", ".join(m.assignees(n))].append(n)
            if by:
                groups = [f"{m.repo.links(ns)} ({who})" for who, ns in sorted(by.items())]
                lines.append(f"* {m.repo.label}: {'; '.join(groups)}.")
    return "\n".join(lines) + "\n"


# ---------- generated sections of the dependency document ----------


def headed(heading: str, label: str | None, lines: list[str], level: int = 2) -> list[str]:
    """Return the given lines, preceded by the given heading.

    Args:
        heading: a heading, such as "Blocked PRs".
        label: a repository's label, such as "daikon", to follow the heading in parentheses,
            or None to omit it.
        lines: the lines that follow the heading.
        level: the heading's level, such as 2 for a "## " heading.

    Returns:
        The heading and lines, set off by blank lines.
    """
    if label is not None:
        heading += f" ({label})"
    return ["", f"{'#' * level} {heading}", "", *lines, ""]


# The HTML button, in the upper right corner of a code block, that copies the block's text,
# without its final newline, to the clipboard and then briefly shows a check mark.  The
# copied text lacks the final newline so that pasting it into a shell does not run it.  The
# button works in a renderer, such as the Markdown Viewer browser extension, that passes
# HTML through, including its event handlers; a renderer that removes them shows a button
# that does nothing.
COPY_BUTTON = (
    '<button type="button" title="Copy" style="position:absolute;top:0.25em;right:0.25em"'
    " onclick=\"navigator.clipboard.writeText(this.parentElement.querySelector('code')"
    ".textContent.replace(/\\n$/, '')).then(() => { this.textContent = '✓';"
    " setTimeout(() => { this.textContent = '📋'; }, 1000); })\">📋</button>"
)


def copyable_code_block(language: str, lines: list[str]) -> list[str]:
    """Return a fenced code block of the given lines, with a button that copies them.

    Args:
        language: a fenced code block's language, such as "sh".
        lines: the lines of the code block.

    Returns:
        The Markdown lines of the code block, inside an HTML element that also holds
        COPY_BUTTON, between comments that make markdownlint permit the HTML.
    """
    return [
        "<!-- markdownlint-disable no-inline-html -->",
        '<div style="position:relative">',
        COPY_BUTTON,
        "",
        f"```{language}",
        *lines,
        "```",
        "",
        "</div>",
        "<!-- markdownlint-enable no-inline-html -->",
    ]


def gen_status(models: list[Model]) -> list[str]:
    """Generate the "status" section.

    Returns:
        The section's lines:  a "Status" heading; which PRs are in a cycle of dependencies and
        which depend on one, both of which the other sections mark with CYCLE_MARK; which PRs
        conflict with the default branch; which PRs' descriptions name a landed prerequisite;
        which dormant PRs the dependency chains with conflicts omit (see
        Model.dormant_conflicting); and which dependent branches lack their prerequisites'
        current commits.  The section has no lines if there is no such PR or branch.
    """
    lines = []
    for m in models:
        r = m.repo
        if m.cyclic:
            lines.append(
                f"* {r.label} PRs in a cycle of dependencies, marked {CYCLE_MARK}:"
                f" {r.links(m.cyclic)}."
            )
        after_cycle = m.cycle_affected - set(m.cyclic)
        if after_cycle:
            lines.append(
                f"* {r.label} PRs that depend on a cycle of dependencies, also marked"
                f" {CYCLE_MARK}: {r.links(after_cycle)}."
            )
        conflicting = sorted(r.master_conflicts)
        if conflicting:
            lines.append(
                f"* {r.label} PRs that conflict with `{r.default_branch}`: {r.links(conflicting)}."
            )
        # A description can name a landed prerequisite in prose, such as "This builds on #12.",
        # which updating the description's landing-order lines does not change.
        stale = [
            f"{r.link(n)} ({r.links(landed)})"
            for n in sorted(m.open)
            if (landed := [c.number for c in m.stated_closed[n] if c.state == "landed"])
        ]
        if stale:
            lines.append(
                f"* {r.label} PRs whose descriptions name a landed prerequisite: {and_list(stale)}."
            )
        if m.dormant_conflicting:
            lines.append(f"* {dormant_note(m)}.")
    behind = []
    for m in models:
        r = m.repo
        for n in sorted(m.open):
            newest = [d for d in sorted(m.update_direct[n]) if m.head_status(n, d) == "newest"]
            none = [d for d in sorted(m.update_direct[n]) if m.head_status(n, d) == "none"]
            parts = []
            if newest:
                parts.append(
                    f"the newest commits of {r.links(newest)}"
                    if len(newest) > 1
                    else f"{r.link(newest[0])}'s newest commits"
                )
            if none:
                parts.append(f"every commit of {r.links(none)}")
            if parts:
                behind.append(f"  * {r.link(n)} lacks {and_list(parts)}.")
    if behind:
        lines.append("* Dependent branches that lack their prerequisites' current commits:")
        lines += behind
    return headed("Status", None, lines) if lines else []


def gen_clusters(models: list[Model], cfg: dict[str, Any]) -> list[str]:
    """Generate the "clusters" section.

    Returns:
        The section's lines:  a "Dependency clusters" heading and each repository's connected
        components of the dependency graph, or no lines if no repository has a component.
    """
    lines = []
    for m in models:
        names = cfg["repos"][m.repo.name].get("cluster_names", {})
        comps = m.components()
        if not comps:
            continue
        lines.append(f"* {m.repo.label} has these dependency clusters:")
        for comp in comps:
            name = next((names[str(n)] for n in comp if str(n) in names), None)
            members = m.repo.links(comp)
            lines.append(f"  * {name} ({members})" if name else f"  * {members}")
    return headed("Dependency clusters", None, lines) if lines else []


def gen_graph(models: list[Model], cfg: dict[str, Any]) -> list[str]:
    """Generate the "graph" section.

    Returns:
        The section's lines:  a "Dependency graph" heading and a Mermaid graph of the
        dependencies, or no lines if no PR is in the dependency graph.
    """
    if not any(m.components() for m in models):
        return []
    lines = ["```mermaid", "graph BT"]
    for m in models:
        r = m.repo
        labels = cfg["repos"][r.name].get("labels", {})
        names = cfg["repos"][r.name].get("cluster_names", {})
        for comp in m.components():
            name = next((names[str(n)] for n in comp if str(n) in names), None)
            lines.append(f"  %% {r.label}: {name or r.refs(comp)}")
            for n in comp:
                label = labels.get(str(n)) or r.prs[n]["title"][:50]
                label = label.replace('"', "'")
                lines.append(f'  {r.node_prefix}{n}["{r.ref(n)} {label}"]')
            for n in comp:
                lines.extend(
                    f"  {r.node_prefix}{d} --> {r.node_prefix}{n}" for d in sorted(m.direct[n])
                )
            lines.append("")
    if lines[-1] == "":
        lines.pop()
    highlighted = [
        f"{m.repo.node_prefix}{n}"
        for m in models
        for comp in m.components()
        for n in comp
        if (m.repo.gh.lower(), n) in HIGHLIGHTED
    ]
    if highlighted:
        lines.extend(
            [
                f"  classDef highlighted {HIGHLIGHTED_NODE_STYLE}",
                f"  class {','.join(highlighted)} highlighted",
            ]
        )
    lines.append("```")
    return headed("Dependency graph", None, lines)


def dependency_cells(model: Model, n: int, mark_failed: bool = False) -> list[str]:
    """Return the dependency cells of PR n, which has a prerequisite.

    The "Stated in description" cell is "not applicable" if PR n has no direct or external
    prerequisite, as can happen to a PR in or after a cycle of dependencies.  If mark_failed
    is true, each prerequisite in the "Depends on" cell whose CI failed is
    followed by a red X that links to the prerequisite's failed check or its Checks tab (see
    Repo.failed_link).  The cells name each PR of model's repository as "#N".

    Returns:
        The "Depends on", "Stated in description", and
        "Branch contains prerequisites' commits" cells.
    """
    r = model.repo
    direct = sorted(model.direct[n])
    stated = [
        r.link(d, short=True)
        for d in direct
        if d in model.stated[n] or n in model.stated_dependents[d]
    ] + [external_link(model, e) for e in model.external[n]]
    unstated = [
        r.link(d, short=True)
        for d in direct
        if d not in model.stated[n] and n not in model.stated_dependents[d]
    ]
    if not stated and not unstated:
        stated_text = "not applicable"
    elif not unstated:
        stated_text = "yes"
    elif not stated:
        stated_text = "no"
    else:
        stated_text = f"{and_list(stated)}:  yes; {and_list(unstated)}:  no"
    return [depends_on(model, n, mark_failed, short=True), stated_text, branch_contains(model, n)]


def branch_contains(model: Model, n: int) -> str:
    """Return the "Branch contains prerequisites' commits" cell of PR n.

    The cell is about the branches that PR n's branch is updated from (see
    Model.update_direct), such as a fix's base PR's branch.  It is not about a fix to PR n,
    whose commits PR n's branch receives only when the fix lands.  The cell names each PR
    as "#N".

    Returns:
        "not applicable" if PR n's branch is updated from no other PR's branch; "yes" if it
        contains the current commits of every such branch; or "no" followed by the branches
        whose newest commits, or all of whose commits, it lacks.
    """
    r = model.repo
    updated_from = sorted(model.update_direct[n])
    status = {d: model.head_status(n, d) for d in updated_from}
    newest = [d for d in updated_from if status[d] == "newest"]
    none = [d for d in updated_from if status[d] == "none"]
    if not updated_from:
        return "not applicable"
    if not newest and not none:
        return "yes"
    parts = []
    if newest:
        parts.append(
            f"lacks the newest commits of {r.links(newest, short=True)}"
            if len(newest) > 1
            else f"lacks {r.link(newest[0], short=True)}'s newest commits"
        )
    if none:
        parts.append(f"lacks every commit of {r.links(none, short=True)}")
    return f"no ({'; '.join(parts)})"


def gen_details(model: Model, cfg: dict[str, Any], label: str | None) -> list[str]:
    """Generate the "details" section of the given repository.

    Args:
        model: a repository's model.
        cfg: the configuration.
        label: the repository's label, such as "daikon", to follow the section's heading, or
            None to omit it.

    Returns:
        The section's lines:  a "Dependency details" heading and a table of the PRs that have
        a prerequisite or a direct dependent, or no lines if there is no such PR.
    """
    r = model.repo
    # A PR in or after a cycle of dependencies can be blocked with no direct prerequisite or
    # direct dependent.
    shown = [n for n in sorted(model.open) if model.in_graph(n) or model.is_blocked(n)]
    if not shown:
        return []
    heading = [
        "PR",
        *author_heading(r.show_author),
        "Assigned to",
        "Depends on",
        "Stated in description",
        "Branch contains prerequisites' commits",
    ]
    lines = [table_row(heading), "|" + " --- |" * len(heading)]
    for n in shown:
        t = title(model, cfg, n)
        if model.is_blocked(n):
            cells = dependency_cells(model, n)
        else:
            cells = ["none", "not applicable", branch_contains(model, n)]
            # No other cell of the table shows that the PR conflicts with the default branch.
            if n in r.master_conflicts:
                cells[0] += f" (and `{r.default_branch}` 🔀)"
        # The table has no "Unresolved threads" cell, which marks a cycle in other tables.
        if n in model.cycle_affected:
            cells[0] += " " + CYCLE_MARK
        row = [
            r.link(n) + " " + t,
            *author_cells(r, n, r.show_author),
            model.assigned_to(n),
            *cells,
        ]
        lines.append(table_row(row))
    return headed("Dependency details", label, lines)


def gen_prerequisites(model: Model, label: str | None) -> list[str]:
    """Generate the "prerequisites" section of the given repository.

    Args:
        model: a repository's model.
        label: the repository's label, such as "daikon", to follow the section's heading, or
            None to omit it.

    Returns:
        The section's lines:  a "Prerequisites" heading and the prerequisites that have no
        prerequisite of their own, or no lines if there are none.
    """
    r = model.repo
    items = []
    for n in sorted(model.open):
        if model.direct[n] or not model.dependents[n]:
            continue
        extra = [f"needed by {needed_by(model, n)}"]
        who = model.assignees(n)
        if who:
            extra.append("assigned to " + and_list(who))
        items.append(f"{r.link(n)} ({'; '.join(extra)})")
    if not items:
        return []
    lines = [f"Prerequisites with no prerequisite of their own: {and_list(items)}."]
    return headed("Prerequisites", label, lines)


def textual_conflicts(model: Model, cfg: dict[str, Any], n: int) -> str:
    """Return the "Textual conflicts" cell of PR n.

    If PR n conflicts with the default branch or with a neighbor in a chain of dependencies
    (a direct prerequisite or a direct dependent, in the landing graph or the update graph),
    the cell gives only those conflicts.  The cell names each PR as "#N".

    Returns:
        The non-routine files in which PR n conflicts with the default branch and with other
        open PRs, grouped by partner, or "none".  A group of more than 4 files is given as a
        count.  The default branch comes first, both among the groups and within each group's
        partners.  If PR n conflicts with the default branch, such as master, only in
        routine files, a final group says so:  "routine files in `master` 🔀".
    """
    r = model.repo
    routine = set(cfg["repos"][r.name].get("routine_files", []))
    # file -> partners, where None stands for the default branch
    by_file: dict[str, set[int | None]] = defaultdict(set)
    for f in r.master_conflicts.get(n, []):
        if basename(f) not in routine:
            by_file[basename(f)].add(None)
    for (a, b), files in r.pair_conflicts.items():
        if n not in (a, b):
            continue
        other = b if a == n else a
        if other in model.excluded:
            continue
        for f in files:
            if basename(f) not in routine:
                by_file[basename(f)].add(other)
    neighbors = (
        {None}
        | model.direct[n]
        | model.dependents[n]
        | model.update_direct[n]
        | {m for m in model.open if n in model.update_direct[m]}
    )
    if any(partners & neighbors for partners in by_file.values()):
        by_file = {f: partners & neighbors for f, partners in by_file.items()}
        by_file = {f: partners for f, partners in by_file.items() if partners}
    by_partners = defaultdict(list)
    for f, partners in by_file.items():
        by_partners[frozenset(partners)].append(f)

    def partner_list(partners: frozenset[int | None]) -> str:
        prs = [r.link(m, short=True) for m in sorted(m for m in partners if m is not None)]
        return and_list(([f"`{r.default_branch}`"] if None in partners else []) + prs)

    groups = [
        (f"{len(files)}+ files" if len(files) > 4 else and_list(f"`{f}`" for f in sorted(files)))
        + f" with {partner_list(partners)}"
        for partners, files in sorted(
            by_partners.items(), key=lambda kv: (None not in kv[0], sorted(kv[1]))
        )
    ]
    if n in r.master_conflicts and None not in set().union(*by_file.values()):
        groups.append(f"routine files in `{r.default_branch}` 🔀")
    return "; ".join(groups) or "none"


def gen_independent(model: Model, cfg: dict[str, Any], label: str | None) -> list[str]:
    """Generate the "independent" section of the given repository.

    Args:
        model: a repository's model.
        cfg: the configuration.
        label: the repository's label, such as "daikon", to follow the section's heading, or
            None to omit it.

    Returns:
        The section's lines:  an "Independent PRs" heading and a table of the PRs that have no
        prerequisite and no dependent, or no lines if there are none.
    """
    r = model.repo
    independent = model.independent()
    if not independent:
        return []
    heading = [
        "PR",
        *author_heading(r.show_author),
        "Assigned to",
        "Unresolved threads",
        "Title",
        "Textual conflicts",
    ]
    lines = [table_row(heading), "|" + " --- |" * len(heading)]
    for n in independent:
        cells = [
            r.link(n),
            *author_cells(r, n, r.show_author),
            model.assigned_to(n),
            model.unresolved_threads(n),
            title(model, cfg, n),
            textual_conflicts(model, cfg, n),
        ]
        lines.append(table_row(cells))
    return headed("Independent PRs", label, lines)


def pr_table(
    model: Model,
    cfg: dict[str, Any],
    base: str,
    heading: list[str],
    rows: Iterable[tuple[int, list[str]]],
) -> list[str]:
    """Generate a table of PRs.

    The table's first columns are PR, Author (if the repository shows authors), Assigned to,
    Unresolved threads, Title, and Directory; heading names the remaining columns, and rows
    maps each PR to the cells of its remaining columns.

    Returns:
        The table's lines.
    """
    r = model.repo
    heading = [
        "PR",
        *author_heading(r.show_author),
        "Assigned to",
        "Unresolved threads",
        "Title",
        "Directory",
        *heading,
    ]
    lines = [table_row(heading), "|" + " --- |" * len(heading)]
    for n, cells in rows:
        row = [
            r.link(n),
            *author_cells(r, n, r.show_author),
            model.assigned_to(n),
            model.unresolved_threads(n),
            title(model, cfg, n),
            pr_directory(r, n, base),
            *cells,
        ]
        lines.append(table_row(row))
    return lines


def gen_unblocked(model: Model, cfg: dict[str, Any], base: str, label: str | None) -> list[str]:
    """Generate the "unblocked-REPO" section.

    Args:
        model: a repository's model.
        cfg: the configuration.
        base: the directory that holds the working copy directories.
        label: the repository's label, such as "daikon", to follow the section's heading, or
            None to omit it.

    Returns:
        The section's lines:  an "Unblocked PRs" heading and a table of the PRs that depend
        on no other open PR (or "None." if there are none), or no lines if the repository has
        no open PR.
    """
    if not model.open:
        return []
    unblocked = model.unblocked()
    if not unblocked:
        return headed("Unblocked PRs", label, ["None."])
    table = pr_table(
        model,
        cfg,
        base,
        ["Needed by", "Textual conflicts"],
        [
            (
                n,
                [needed_by(model, n, short=True), textual_conflicts(model, cfg, n)],
            )
            for n in unblocked
        ],
    )
    return headed("Unblocked PRs", label, table)


def gen_blocked(model: Model, cfg: dict[str, Any], base: str, label: str | None) -> list[str]:
    """Generate the "blocked-REPO" section.

    Args:
        model: a repository's model.
        cfg: the configuration.
        base: the directory that holds the working copy directories.
        label: the repository's label, such as "daikon", to follow the section's heading, or
            None to omit it.

    Returns:
        The section's lines:  a "Blocked PRs" heading and a table of the PRs that depend on
        another open PR, or no lines if no PR is blocked.
    """
    blocked = model.blocked()
    if not blocked:
        return []
    table = pr_table(
        model,
        cfg,
        base,
        ["Depends on", "Stated in description", "Branch contains prerequisites' commits"],
        [(n, dependency_cells(model, n, mark_failed=True)) for n in blocked],
    )
    return headed("Blocked PRs", label, table)


def gen_directories(models: list[Model], cfg: dict[str, Any], base: str) -> list[str]:
    """Generate the "directories" section.

    Returns:
        The section's lines:  an "Other directories" heading and a table of the entries of
        base that are not a working copy of an open PR's branch, or no lines if every entry
        is such a working copy.
    """
    dirs_info = scan_directories(base)
    working = set()
    for m in models:
        for pr in m.repo.prs.values():
            working.update(pr_directories(m.repo, pr, base))
    rows, covered = [], set()
    for row in cfg["directories"]:
        dirs = [d for d in row["dirs"] if d in dirs_info and d not in working]
        covered |= set(row["dirs"])
        if dirs:
            rows.append((dirs, row["status"], row["relationship"]))
    by_repo = {m.repo.gh.lower().split("/")[1]: m for m in models}
    groups = defaultdict(list)  # (status, relationship) -> directories
    landed = defaultdict(list)  # (repository, state) -> [(directory, ref)]
    for d, info in dirs_info.items():
        if d in working or d in covered:
            continue
        if isinstance(info, LinkEntry):
            groups[f"a symbolic link to `{info.target}`", "none"].append(d)
        elif isinstance(info, PlainEntry):
            groups["not a git repository", "none"].append(d)
        elif info.repo_name not in by_repo:
            where = f"{info.owner}/{info.repo_name}" if info.owner else info.repo_name
            groups[
                f"`{where}`, branch `{info.branch}`" if info.branch else f"`{where}`",
                "another repository",
            ].append(d)
        else:
            m = by_repo[info.repo_name]
            r = m.repo
            if info.branch in (r.default_branch, ""):
                branch = f"`{r.default_branch}`"
                is_upstream = info.owner == r.owner.lower()
                state = f"upstream {branch}" if is_upstream else f"a fork's {branch}"
                groups[state, "none"].append(d)
                continue
            prs = prs_with_head(r, info.branch)
            found = [p for p in prs if head_owner(p) in (info.owner, r.owner.lower())]
            if not found and info.owner == r.owner.lower():
                # A clone of the upstream repository that holds a fork's branch, which
                # directory_problems reports.
                found = [p for p in prs if head_owner(p)]
            if not found:
                groups["a branch with no PR", "unknown"].append(d)
                continue
            p = max(found, key=operator.itemgetter("number"))
            landed[r.name, pr_state(p)].append((d, r.link(p["number"])))
    for (status, rel), dirs in groups.items():
        if status.startswith("a symbolic link"):
            rows += [([d], status, rel) for d in dirs]
        else:
            rows.append((dirs, status, rel))
    for (_, state), pairs in sorted(landed.items()):
        refs = [ref for _, ref in pairs]
        if state == "open":
            status = f"another copy of the branch of the open {and_list(refs)}"
        else:
            status = f"the {state} {and_list(refs)}"
        status += ", respectively" if len(refs) > 1 else ""
        rows.append(([d for d, _ in pairs], status, "none"))
    if not rows:
        return []
    lines = ["| Directory | Status | Relationship to other branches |", "| --- | --- | --- |"]
    for dirs, status, rel in rows:
        lines.append(table_row([", ".join(f"`{d}`" for d in dirs), status, rel]))
    return headed("Other directories", None, lines)


def dependency_document(
    models: list[Model],
    cfg: dict[str, Any],
    base: str,
    as_of: str,
    title: str,
    all_chains: list[PushChains],
    conflicting: list[PushChains],
) -> str:
    """Generate the dependency document.

    Args:
        models: a list of the models of the repositories, one per repository
        cfg: the configuration
        base: the directory that holds the working copy directories
        as_of: the time of the PRs' data, such as "2026-11-05 17:59 PST"
        title: the document's title, such as "src PR status"
        all_chains: the chains of each of models, as push_chains computes them, which the
            "All dependency chains" section lists
        conflicting: the chains with conflicts of each of models, as push_chains computes
            them with conflicts_only, which the "Dependency chains with conflicts" section
            lists

    Returns:
        The text of the dependency document:  YAML front matter and a "# " heading that give
        title, then its sections, including each optional section that cfg names.
    """
    optional = set(cfg["documents"].get("optional_sections", []))
    all_commands = push_commands(models, all_chains, base)
    conflicting_commands = push_commands(models, conflicting, base)
    lines = [
        "---",
        f"title: {yaml_string(title)}",
        "---",
        "",
        f"# {title}",
        "",
        f"As of {as_of}.",
        "Generated by `pr-status`; do not edit it by hand.",
        "",
        "## How dependencies are determined",
        "",
        (
            'A PR depends on another PR if its description says so (for example, "Land after #N"),'
            " if its base branch is the other PR's branch,"
            " if its branch contains all of the other PR's non-merge commits and their changes,"
            f" or if `{CONFIG}` says so."
            " A PR's changes are the files that differ between its branch and the merge of its"
            " merge bases with master and with the PRs that it builds on, so they include the"
            " conflicts that the PR's merges resolve and omit a file that the PR changed and then"
            " changed back."
            " A branch has the PR's change to such a file if the branch's version differs from the"
            " version at each of the branch's merge bases with master and with the PRs that the"
            " branch or the PR builds on, except a merge base that has some of the PR's own"
            " commits (which exclude those of a PR that it builds on), because each of those"
            " versions is one that the branch could have without the PR."
            " A branch lacks the PR's changes if it has none of them, as when it merged the PR's"
            " branch and then reverted them, or when the PR has no changes."
            " Exception: if a PR's base branch is another PR's branch, but either description says"
            ' that the PR lands first (as in "Land before #N"), then the PR is a fix to the other'
            ' PR, marked "(fix)".'
        ),
        "",
        *gen_status(models),
        *gen_clusters(models, cfg),
        *(gen_graph(models, cfg) if "graph" in optional else []),
        *gen_updating_branches(all_commands),
        *gen_push_commands(conflicting_commands, base, conflicts_only=True),
        *gen_push_commands(all_commands, base),
    ]
    # Each repository's label distinguishes its sections' headings in a multi-repository
    # document.
    labeled = len(models) > 1
    for m in models:
        label = m.repo.label if labeled else None
        lines += gen_unblocked(m, cfg, base, label)
        lines += gen_blocked(m, cfg, base, label)
        if "details" in optional:
            lines += gen_details(m, cfg, label)
        if "prerequisites" in optional:
            lines += gen_prerequisites(m, label)
        if "independent" in optional:
            lines += gen_independent(m, cfg, label)
    lines += gen_directories(models, cfg, base)
    # Each section is set off by blank lines, so adjacent sections yield several.
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return text.rstrip("\n") + "\n"


def yaml_string(s: str) -> str:
    """Return a YAML scalar that YAML reads as the given string.

    The scalar is plain (unquoted) if s consists of words, made of letters, digits, "_", and
    ".", separated by spaces and "-", and contains a space, as in "src PR status".  A plain
    scalar without a space, such as "true", "null", or "123", might be read as a boolean, null,
    or number, so the scalar is quoted otherwise.

    Returns:
        s, or s quoted for YAML.
    """
    if " " in s and re.fullmatch(r"[\w.]([\w. -]*[\w.])?", s):
        return s
    # A JSON string is a YAML double-quoted scalar.  Escaping a character outside the Basic
    # Multilingual Plane, as ensure_ascii does, would yield a surrogate pair, which YAML rejects.
    return json.dumps(s, ensure_ascii=False)


# ---------- commands that update dependent branches ----------


def upstream_directories(repo: Repo, base: str) -> list[str]:
    """Return the working copies of the given repository's upstream default branch.

    Args:
        repo: a Repo.
        base: the directory that holds the working copy directories of the repositories.

    Returns:
        The entries of base, such as "daikon", whose origin is the repository and whose
        current branch is its default branch.
    """
    owner, name = repo.gh.lower().split("/")
    wanted = GitEntry(owner, name, repo.default_branch)
    return [d for d, info in git_entries(base).items() if info == wanted]


class UpdateChain(NamedTuple):
    """A chain of PRs, each of whose branches `git-push-to` pushes into the next one's.

    Attributes:
        prs: the numbers of the PRs, such as [12, 34], in the order in which `git-push-to`
            pushes their branches.
        from_upstream: True if the chain starts with upstream, which `git-push-to` pushes
            into the first PR's branch.  If it is false, the chain pushes the first PR's
            branch but does not update it.
    """

    prs: list[int]
    from_upstream: bool

    def targets(self) -> list[int]:
        """Return the PRs whose branches the chain pushes into, in the chain's order.

        Returns:
            The numbers of the PRs whose branches the chain pushes into:  all of them if the
            chain starts with upstream, and all but the first otherwise.
        """
        return self.prs if self.from_upstream else self.prs[1:]


def chain_conflict_prs(repo: Repo, chain: UpdateChain, has_upstream: bool) -> set[int]:
    """Return the PRs of the given chain that its textual conflicts involve.

    A later merge receives every earlier branch in the chain.  Therefore, a conflict
    between any 2 PRs in the chain can affect a merge, not only a conflict between 2
    adjacent PRs, and the PRs between the 2 carry the earlier one's changes to the later
    one.  If upstream is pushed, every PR that the chain pushes into also receives
    upstream:  directly if the chain starts with upstream, and otherwise through the
    chain's first PR, whose branch an earlier chain updated.

    Args:
        repo: a Repo.
        chain: an UpdateChain.
        has_upstream: True if upstream is pushed, by the chain or by an earlier chain.

    Returns:
        The numbers of the PRs that the chain pushes into that conflict with upstream, if
        has_upstream is true, and, for each 2 PRs of the chain whose branches conflict,
        those 2 PRs and the PRs between them.  The set is empty if no merge in the chain
        would conflict.
    """
    prs = chain.prs
    result = {n for n in chain.targets() if n in repo.master_conflicts} if has_upstream else set()
    for i, j in itertools.combinations(range(len(prs)), 2):
        if branches_conflict(repo, prs[i], prs[j]):
            result.update(prs[i : j + 1])
    return result


class MissingBranch(NamedTuple):
    """A branch that has no working copy, but that resolving a conflict needs.

    Attributes:
        directory: an entry of the directory that holds the working copy directories, such
            as "daikon", in which `git-checkout-branch` makes a working copy of the branch,
            as another entry of that directory (see checkout_directory).
        branch: the branch, in the form OWNER:BRANCH that `git-checkout-branch` takes, with
            OWNER in lowercase, such as "mernst:fix-typo" or "codespecs:master".
    """

    directory: str
    branch: str


class PushChains(NamedTuple):
    """The `git-push-to` chains of a repository, as push_chains computes them.

    Attributes:
        chains: the chains, each a list of directories, such as ["daikon", "daikon-branch-a"],
            each of which `git-push-to` pushes into the next.
        missing: the numbers, such as 123, of the PRs that have no working copy.
        has_upstream: True if there is a working copy of the upstream default branch.
        missing_branches: the branches that have no working copy, but without whose working
            copies some conflict cannot be resolved by a chain:  the upstream default branch
            first, if it is one, then the PRs' branches in order of PR number.
        dormant: the numbers, such as 147, of the dormant PRs that the chains omit (see
            Model.dormant_omitted), in order; empty unless the chains are those with
            conflicts.
    """

    chains: list[list[str]]
    missing: list[int]
    has_upstream: bool
    missing_branches: list[MissingBranch]
    dormant: list[int]


def update_chains(model: Model, prs: set[int], has_upstream: bool) -> list[UpdateChain]:
    """Return the chains that update the branches of the given PRs.

    The chains update each PR's branch from the branches that it is updated from (see
    Model.update_deps).  A fix's branch is updated from its base PR's branch, but the base
    PR's branch is not updated from the fix's branch.
    If has_upstream is true, a chain starts with upstream exactly when its first PR's
    branch is not updated from the branch of another PR in prs.  Upstream reaches every
    other PR's branch through that PR's prerequisites.  Pushing upstream into such a
    branch directly as well would let the branch receive a newer upstream commit than its
    prerequisite has, if upstream changes between the chains, and then merging the
    prerequisite into the branch would be a criss-cross merge, which has 2 merge bases.
    A chain may contain a single PR, which has no direct prerequisite or dependent among prs
    in the update graph; such a chain exists only if has_upstream is true, because then
    upstream is pushed into it.
    Before a chain pushes into a PR's branch, the chains that precede it have updated that
    PR's prerequisites.  Before a chain that does not start with upstream pushes from its
    first PR's branch, the chains that precede it have updated that branch.

    Args:
        model: a Model.
        prs: the numbers of the PRs whose branches the chains push, such as {12, 34}.  No
            PR in it is in a cycle of the update graph or has a branch that is updated from
            the branch of a PR in one (see Model.update_cycle_affected).
        has_upstream: True if upstream is pushed into the PRs' branches.

    Returns:
        The chains.
    """
    edges = {(d, n) for n in prs for d in model.update_direct[n] if d in prs}
    in_edge = {n for e in edges for n in e}
    updated = {n for _, n in edges}
    level = model.update_levels
    chains: list[list[int]] = []
    for d, n in sorted(edges, key=lambda e: (level[e[0]], e)):
        if (d, n) not in edges:
            continue
        edges.discard((d, n))
        chain = [d, n]
        # Extend the chain from n only if this chain has made n up to date.
        while len(model.update_direct[chain[-1]]) == 1:
            nxt = min((m for p, m in edges if p == chain[-1]), default=None)
            if nxt is None:
                break
            edges.discard((chain[-1], nxt))
            chain.append(nxt)
        chains.append(chain)
    if has_upstream:
        chains += [[n] for n in sorted(prs) if n not in in_edge]
    # A stable sort, which retains the order of the chains that start at the same level.
    # A PR that is not in the dependency graph has no level; it would be at level 1.
    chains.sort(key=lambda chain: level.get(chain[0], 1))
    return [UpdateChain(chain, has_upstream and chain[0] not in updated) for chain in chains]


def conflicting_chains(
    repo: Repo, chains: list[UpdateChain], has_upstream: bool
) -> list[UpdateChain]:
    """Return the given chains that have conflicts, and the chains that those depend on.

    A chain has conflicts if chain_conflict_prs returns a PR for it.  A chain that does not
    start with upstream depends on each chain that pushes into its first PR's branch,
    because without those chains its first PR's branch would lack upstream's changes and
    those of the PR's prerequisites.

    Args:
        repo: a Repo.
        chains: chains, as update_chains returns them.
        has_upstream: True if upstream is pushed into the PRs' branches.

    Returns:
        The chains of chains that have conflicts or that a returned chain depends on, in the
        order of chains.
    """
    retained = []
    # The PRs whose branches a retained chain pushes from without updating them.
    sources: set[int] = set()
    # A chain that a chain depends on precedes it, so visit the chains in reverse order.
    for chain in reversed(chains):
        if chain_conflict_prs(repo, chain, has_upstream) or sources.intersection(chain.targets()):
            retained.append(chain)
            if not chain.from_upstream:
                sources.add(chain.prs[0])
    retained.reverse()
    return retained


def push_chains(model: Model, base: str, conflicts_only: bool = False) -> PushChains:
    """Compute the `git-push-to` chains that update every PR's branch.

    The chains are those of update_chains, for the PRs that have a working copy.
    A chain that update_chains starts with upstream starts with a working copy of the
    upstream default branch, if there is one.
    If conflicts_only is true, retain a whole chain only if merging it would encounter a
    conflict between 2 of its PRs, or between upstream and one of its PRs, or if a retained
    chain depends on it (see conflicting_chains).
    No chain contains a PR that is in a cycle of the update graph or whose branch is updated
    from the branch of a PR in one (see Model.update_cycle_affected).
    If conflicts_only is true, no chain contains a PR of Model.dormant_omitted.

    The missing branches are those that the chains with conflicts would contain if every
    branch had a working copy, and that the conflicts involve (see chain_conflict_prs), but
    that have no working copy.  They omit the branch of a PR whose head repository has
    been deleted, which no working copy can be made of, and a branch for which base holds
    no directory that checkout_directory returns.

    Args:
        model: a Model.
        base: the directory that holds the working copy directories of the repositories.
        conflicts_only: True to retain only the chains with conflicts.

    Returns:
        The chains, as a PushChains.
    """
    r = model.repo
    upstream = upstream_directories(r, base)[:1]
    dirs = {n: pr_directories(r, r.prs[n], base) for n in model.open}
    missing = sorted(n for n in model.open if not dirs[n])
    acyclic = model.open - model.update_cycle_affected
    dormant = sorted(model.dormant_omitted) if conflicts_only else []
    acyclic -= set(dormant)
    pushable = {n for n in acyclic if dirs[n]}
    updates = update_chains(model, pushable, bool(upstream))
    if conflicts_only:
        updates = conflicting_chains(r, updates, bool(upstream))
    chains = [
        (upstream if chain.from_upstream else []) + [dirs[n][0] for n in chain.prs]
        for chain in updates
    ]
    # The PRs whose branches can have a working copy.
    possible = pushable | {n for n in acyclic if r.prs[n]["owner"]}
    needed = set().union(
        *(chain_conflict_prs(r, chain, True) for chain in update_chains(model, possible, True))
    )
    branches = []
    if not upstream and any(n in r.master_conflicts for n in needed):
        branches.append((r.owner.lower(), r.default_branch))
    branches += [
        (r.prs[n]["owner"].lower(), r.prs[n]["headRefName"]) for n in sorted(needed) if not dirs[n]
    ]
    missing_branches = []
    for owner, branch in branches:
        directory = checkout_directory(r, base, owner)
        if directory is not None:
            missing_branches.append(MissingBranch(directory, f"{owner}:{branch}"))
    return PushChains(chains, missing, bool(upstream), missing_branches, dormant)


def checkout_directory(repo: Repo, base: str, owner: str) -> str | None:
    """Return the entry of base in which to check out a branch of the given owner.

    In the returned entry, `git-checkout-branch OWNER:BRANCH` makes a working copy of the
    branch in base, whose origin pr_directories or upstream_directories recognizes.
    `git-checkout-branch` makes the working copy beside the main working tree of the
    directory that it runs in, and it checks out a branch of the repository's owner from the
    clone of the repository itself.

    Args:
        repo: a Repo.
        base: the directory that holds the working copy directories of the repositories.
        owner: the lowercase owner of the branch's repository on GitHub, such as "mernst".

    Returns:
        An entry of base, such as "daikon", that is a main working tree, not a linked one,
        and whose origin is the repository or, unless owner owns the repository, owner's
        fork of it.  It is the repository's clone in the config if that qualifies.  The
        result is None if base holds no such entry.
    """
    upstream_owner, name = repo.gh.lower().split("/")
    clone = pathlib.Path(base, repo.clone).resolve()
    candidates = [
        d
        for d, info in git_entries(base).items()
        if info.repo_name == name
        and info.owner in {upstream_owner, owner}
        and not is_linked_worktree(pathlib.Path(base, d))
    ]
    # A stable sort, which retains the order of the other entries.
    candidates.sort(key=lambda d: pathlib.Path(base, d).resolve() != clone)
    return candidates[0] if candidates else None


class PushCommands(NamedTuple):
    """The shell commands that update the PRs' branches, as push_commands generates them."""

    lines: list[str]
    """The commands' lines, such as "git-push-to \\"."""
    notes: list[str]
    """Notes about what the commands omit."""
    chain_count: int
    """The number of `git-push-to` chains that the commands run."""

    def is_empty(self) -> bool:
        """Return True if the commands run no chain and have no note.

        Returns:
            True if the commands run no chain and have no note.
        """
        return self.chain_count == 0 and not self.notes


def new_snapshot(
    time: str,
    facts_time: str | None,
    recorded_facts: dict[str, Any],
    conflicting: list[PushChains],
    unblocked: list[dict[str, Any]],
    blocked: list[dict[str, Any]],
    highlight: list[str],
) -> dict[str, Any]:
    """Return the snapshot that records the given facts, chains, PRs, and highlight arguments.

    Args:
        time: a time, such as "2026-11-05T17:59:00-08:00", which the snapshot records as the
            time of the run that wrote it
        facts_time: the time, such as "2026-11-05T17:59:00-08:00", of the run that computed
            recorded_facts, or None if no run did
        recorded_facts: the facts that the next report of changes compares with, as facts
            computes them, or {} if there are none
        conflicting: the chains with conflicts of each repository, as push_chains computes
            them with conflicts_only
        unblocked: the unblocked PRs, as unblocked_prs computes them
        blocked: the blocked PRs, as blocked_prs computes them
        highlight: the arguments of --highlight that chose the documents' highlights, such
            as ["bottleneck", "repo#100"], whether the command line gives them or
            --previous-arguments reuses them; or [] if there are none

    Returns:
        The snapshot, as a dict that .pr-status-snapshot.json holds as JSON, with the keys
        "time", "facts_time", "facts", "conflicting_push_chains", "missing_branches",
        "unblocked_prs", "blocked_prs", and "highlight".  The values of "time", "facts_time",
        "facts", and "highlight" are time, facts_time, recorded_facts, and highlight.  The
        value of "unblocked_prs" is unblocked, which --print-unblocked-prs prints.  The value
        of "blocked_prs" is blocked, which --print-blocked-prs prints.
        The value of "conflicting_push_chains" is a list of chains, in the order of the
        "Dependency chains with conflicts" section of the dependency document; each chain is
        a list of directories, such as ["daikon", "daikon-branch-a"], each of which
        `git-push-to` pushes into the next.  The value of "missing_branches" is a list of the
        missing branches of each repository (see PushChains), each a list of a directory and
        a branch, as MissingBranch describes them, such as ["daikon", "mernst:fix-typo"].
    """
    return {
        "time": time,
        FACTS_TIME: facts_time,
        "facts": recorded_facts,
        CONFLICTING_PUSH_CHAINS: [chain for pc in conflicting for chain in pc.chains],
        MISSING_BRANCHES: [list(b) for pc in conflicting for b in pc.missing_branches],
        UNBLOCKED_PRS: unblocked,
        BLOCKED_PRS: blocked,
        HIGHLIGHT: highlight,
    }


def unblocked_prs(models: list[Model], base: str) -> list[dict[str, Any]]:
    """Return a description of each PR of the given models that depends on no other open PR.

    Args:
        models: a list of models, one per repository.
        base: the directory that holds the working copy directories of the models'
            repositories, such as "/home/me/research/types".

    Returns:
        One dict per PR, in the order of the "Unblocked PRs" sections of the dependency
        document (the config's order of the repositories, and then the PRs' numbers), with
        these keys:
          "repo":  the repository's key in the config's "repos", such as "checker-framework";
          "gh":  the repository's GitHub slug, such as "typetools/checker-framework";
          "number":  the PR's number, an integer such as 6008;
          "url":  the PR's URL, such as "https://github.com/typetools/checker-framework/pull/6008";
          "author":  the GitHub login of the PR's author, such as "octocat";
          "assignees":  the sorted GitHub logins of the PR's assignees, such as ["octocat"],
            or [] if no one is assigned to it;
          "head":  the PR's head commit, a 40-hexadecimal-digit SHA-1 hash;
          "directories":  the PR's working copy directories, which are entries of base, such
            as ["checker-framework-fork-me-branch-foo"], or [] if it has none;
          "ci":  the state of the PR's CI, as ReviewsAndCi.ci_state returns it, such as
            "passed".
    """
    return [
        {
            "repo": m.repo.name,
            "gh": m.repo.gh,
            "number": n,
            "url": m.repo.url(n),
            "author": m.repo.prs[n]["author"]["login"],
            "assignees": sorted(m.assignees(n)),
            "head": m.repo.prs[n]["headRefOid"],
            "directories": pr_directories(m.repo, m.repo.prs[n], base),
            "ci": m.repo.reviews_and_ci.ci_state(n),
        }
        for m in models
        for n in m.unblocked()
    ]


def blocked_prs(models: list[Model]) -> list[dict[str, Any]]:
    """Return a description of each PR of the given models that depends on another open PR.

    Args:
        models: a list of models, one per repository.

    Returns:
        One dict per PR, in the config's order of the repositories and then in the order of
        the PRs' numbers, with these keys:
          "url":  the PR's URL, such as "https://github.com/typetools/checker-framework/pull/6008";
          "author":  the GitHub login of the PR's author, such as "octocat";
          "ci":  the state of the PR's CI, as ReviewsAndCi.ci_state returns it, such as
            "passed";
          "prerequisites":  the URLs of the open PRs that the PR depends on directly, those
            in the PR's own repository first.  If there are none, as for some PRs in a cycle
            of dependencies, they are the URLs of the PRs that the PR depends on transitively.
    """
    return [
        {
            "url": m.repo.url(n),
            "author": m.repo.prs[n]["author"]["login"],
            "ci": m.repo.reviews_and_ci.ci_state(n),
            "prerequisites": (
                [m.repo.url(d) for d in sorted(m.direct[n])]
                + [f"https://github.com/{e.replace('#', '/pull/')}" for e in m.external[n]]
            )
            or [m.repo.url(d) for d in sorted(m.all_deps[n])],
        }
        for m in models
        for n in m.blocked()
    ]


def format_push_chains(snapshot: dict[str, Any]) -> list[str]:
    """Return the `git-push-to` chains with conflicts of the given snapshot, one line per chain.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts", and "conflicting_push_chains"

    Returns:
        One line per `git-push-to` chain with conflicts that snapshot records:  the chain's
        directories, such as "daikon" and "daikon-branch-a", separated by tabs.

    Raises:
        ValueError: if snapshot does not record the chains with conflicts (even an empty list
            of them), or if a directory's name contains a tab or a newline.
    """
    if CONFLICTING_PUSH_CHAINS not in snapshot:
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record the dependency chains with"
            " conflicts, because an older version of pr-status wrote it; run pr-status to"
            " rewrite it"
        )
        raise ValueError(msg)
    lines = []
    for chain in snapshot[CONFLICTING_PUSH_CHAINS]:
        for d in chain:
            if "\t" in d or "\n" in d:
                msg = f"a directory name contains a tab or newline: {d!r}"
                raise ValueError(msg)
        lines.append("\t".join(chain))
    return lines


def format_missing_branches(snapshot: dict[str, Any]) -> list[str]:
    """Return the branches that the given snapshot records as missing, one line per branch.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts", and "missing_branches"

    Returns:
        One line per branch that resolving the conflicts needs but that has no working copy:
        an entry of the directory that holds the working copy directories, such as
        "daikon", and the branch, such as "mernst:fix-typo", separated by a tab.  In that
        entry, `git-checkout-branch` makes a working copy of the branch.

    Raises:
        ValueError: if snapshot does not record the branches (even an empty list of them),
            or if a directory's name contains a tab or a newline.
    """
    if MISSING_BRANCHES not in snapshot:
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record the branches that resolving the"
            " conflicts needs, because an older version of pr-status wrote it; run pr-status"
            " to rewrite it"
        )
        raise ValueError(msg)
    lines = []
    for d, branch in snapshot[MISSING_BRANCHES]:
        if "\t" in d or "\n" in d:
            msg = f"a directory name contains a tab or newline: {d!r}"
            raise ValueError(msg)
        lines.append(f"{d}\t{branch}")
    return lines


def format_unblocked_prs(snapshot: dict[str, Any]) -> list[str]:
    """Return the unblocked PRs of the given snapshot, as JSON.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts", and "unblocked_prs"

    Returns:
        The lines of a JSON array whose elements describe the unblocked PRs that snapshot
        records, as unblocked_prs describes them.

    Raises:
        ValueError: if snapshot does not record the unblocked PRs (even an empty list of
            them), or if it omits a key, such as "assignees", of an unblocked PR.
    """
    if UNBLOCKED_PRS not in snapshot:
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record the unblocked PRs, because an older"
            " version of pr-status wrote it; run pr-status to rewrite it"
        )
        raise ValueError(msg)
    missing = set().union(*(UNBLOCKED_PR_KEYS - pr.keys() for pr in snapshot[UNBLOCKED_PRS]))
    if missing:
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record"
            f" {and_list(json.dumps(key) for key in sorted(missing))} for every unblocked PR,"
            " because an older version of pr-status wrote it; run pr-status to rewrite it"
        )
        raise ValueError(msg)
    return json.dumps(snapshot[UNBLOCKED_PRS], indent=1).splitlines()


def format_blocked_prs(snapshot: dict[str, Any]) -> list[str]:
    """Return the blocked PRs of the given snapshot, as JSON.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts", and "blocked_prs"

    Returns:
        The lines of a JSON array whose elements describe the blocked PRs that snapshot
        records, as blocked_prs describes them.

    Raises:
        ValueError: if snapshot does not record the blocked PRs (even an empty list of them).
    """
    if BLOCKED_PRS not in snapshot:
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record the blocked PRs, because an older"
            " version of pr-status wrote it; run pr-status to rewrite it"
        )
        raise ValueError(msg)
    return json.dumps(snapshot[BLOCKED_PRS], indent=1).splitlines()


def baseline(snapshot: dict[str, Any] | None) -> tuple[str | None, dict[str, Any]]:
    """Return the facts that the given snapshot records, and the time of the run that computed them.

    The report of changes compares the current facts with them.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts_time", and "facts", or None if there is no snapshot

    Returns:
        The time, such as "2026-11-05T17:59:00-08:00", or None if no run computed the facts,
        and the facts, as facts computes them, or {} if there are none.  A snapshot without
        "facts_time", which an older version of pr-status wrote, records the facts of the
        run that wrote it, at its "time".
    """
    if snapshot is None:
        return None, {}
    return snapshot.get(FACTS_TIME, snapshot.get("time")), snapshot.get("facts", {})


def previous_highlight(snapshot: dict[str, Any] | None, document: str | None) -> list[str]:
    """Return the arguments of --highlight of the run that wrote the given snapshot.

    Args:
        snapshot: a snapshot, as a dict parsed from the JSON of .pr-status-snapshot.json, with
            keys such as "time", "facts", and "highlight", or None if there is no snapshot
        document: the text of the dependency document that the run that wrote the snapshot
            wrote, or None if there is no dependency document

    Returns:
        The arguments, such as ["bottleneck", "repo#100"], or [] if that run had none or if
        snapshot is None.  An older version of pr-status wrote a snapshot without the
        arguments; for such a snapshot, the result is [] if the document highlights nothing.

    Raises:
        ValueError: if snapshot does not record the arguments (even an empty list of them)
            and the document highlights PRs, or if snapshot records something other than a
            list of strings.
    """
    if snapshot is None:
        return []
    if HIGHLIGHT not in snapshot:
        if document is None or HIGHLIGHTED_BY not in document:
            return []
        msg = (
            f"{pr_status_config.SNAPSHOT} does not record the arguments of the run that wrote"
            " it, because an older version of pr-status wrote it; run pr-status, with the"
            " arguments that you want, to rewrite it"
        )
        raise ValueError(msg)
    highlight = snapshot[HIGHLIGHT]
    if not isinstance(highlight, list) or not all(isinstance(a, str) for a in highlight):
        msg = (
            f"{pr_status_config.SNAPSHOT} records {json.dumps(highlight)}, not a list of strings,"
            " as the arguments of the run that wrote it; run pr-status, with the arguments"
            " that you want, to rewrite it"
        )
        raise ValueError(msg)
    return highlight


def dormant_note(model: Model) -> str:
    """Return the note that lists the given model's Model.dormant_conflicting PRs.

    Args:
        model: a Model whose dormant_conflicting is not empty.

    Returns:
        The note, without final punctuation, such as "Randoop PRs whose head commit is more
        than 730 days old, which the dependency chains with conflicts omit: #147".
    """
    r = model.repo
    return (
        f"{r.label} PRs whose head commit is more than {r.dormant_after_days} days old,"
        f" which the dependency chains with conflicts omit: {r.links(model.dormant_conflicting)}"
    )


def push_commands(models: list[Model], all_chains: list[PushChains], base: str) -> PushCommands:
    """Return the shell commands that run the given `git-push-to` chains.

    Before the first chain that starts with a directory, such as a working copy of the
    upstream default branch, a command pulls that directory, unless an earlier chain pushed
    into it, and every chain gets the option `--no-pull-first`, so that every chain that
    starts with the directory merges the same commit of it.  The commands stop at the first
    command that fails.

    Args:
        models: a list of the models of the repositories, one per repository
        all_chains: the chains of each of models, as push_chains computes them
        base: the directory that holds the working copy directories of the repositories

    Returns:
        The commands, as a PushCommands.
    """
    lines = [f"cd {base} && \\"]
    notes = []
    chain_count = 0
    # The directories that earlier commands pulled or pushed into, which need no pull.
    updated_dirs = set()
    for m, (chains, missing, has_upstream, _, dormant) in zip(models, all_chains, strict=True):
        r = m.repo
        chain_count += len(chains)
        for chain in chains:
            if chain[0] not in updated_dirs:
                lines.append(f"git-push-to {chain[0]} && \\")
            updated_dirs.update(chain)
            lines += [
                "git-push-to --no-pull-first \\",
                *(f"  {d} \\" for d in chain[:-1]),
                f"  {chain[-1]}",
            ]
            lines[-1] += " && \\"
        shown_missing = [n for n in missing if n not in dormant]
        if shown_missing:
            notes.append(
                f"{r.label} PRs with no working copy, which these commands omit:"
                f" {r.links(shown_missing)}"
            )
        if dormant and m.dormant_conflicting:
            notes.append(dormant_note(m))
        if m.update_cycle_affected:
            notes.append(
                f"{r.label} PRs in or after a cycle of dependencies, which these commands omit:"
                f" {r.links(sorted(m.update_cycle_affected))}"
            )
        if not has_upstream and len(missing) < len(m.open):
            notes.append(
                f"No working copy of upstream {r.label} `{r.default_branch}`,"
                " so these commands do not push it"
            )
    lines.append('echo "success"')
    return PushCommands(lines, notes, chain_count)


def gen_push_commands(commands: PushCommands, base: str, conflicts_only: bool = False) -> list[str]:
    """Return the lines of the dependency-chain section that shows the given commands.

    Args:
        commands: shell commands that update the PRs' branches
        base: the directory that holds the working copy directories of the repositories
        conflicts_only: True if the lines are those of the "Dependency chains with conflicts"
            section, whose chains are the ones with conflicts; False if they are those of the
            "All dependency chains" section

    Returns:
        The section's lines:  a heading; with conflicts_only, an introduction and a suggestion
        to run resolve-conflicts; then the notes of commands; then commands in a fenced code
        block, with a button that copies them, if they run a chain.  Or no lines if commands
        run no chain and either conflicts_only is true or commands have no note.
    """
    if commands.is_empty() or (conflicts_only and commands.chain_count == 0):
        return []
    lines = []
    if conflicts_only:
        lines += [
            (
                "This subset repeats a whole dependency chain if at least one merge in the chain"
                " would result in a textual conflict.  It also repeats each chain that updates"
                " the branch that a repeated chain starts with."
            ),
            "",
            (
                f"Run `cd {base} && resolve-conflicts`, which runs `git-push-to` on these"
                " chains with an AI agent's help, repeating until no chain has conflicts."
            ),
            "Alternatively, run the commands yourself.",
            "",
        ]
    lines += [f"{note}." for note in commands.notes]
    if commands.chain_count > 0:
        lines += [""] if commands.notes else []
        lines += copyable_code_block("sh", commands.lines)
    if conflicts_only:
        return headed("Dependency chains with conflicts", None, lines, level=3)
    return headed("All dependency chains", None, lines, level=3)


def gen_updating_branches(commands: PushCommands) -> list[str]:
    """Generate the heading of the "Updating branches" section.

    Args:
        commands: the shell commands that update the branches of the PRs

    Returns:
        The lines of an "Updating branches" heading, whose subsections are the "Dependency
        chains with conflicts" and "All dependency chains" sections that follow it, or no lines
        if commands run no chain and have no note.
    """
    if commands.is_empty():
        return []
    return headed("Updating branches", None, [])


# ---------- snapshot and changes ----------


def write_json_atomically(path: pathlib.Path, value: Any) -> None:
    """Write the given value as JSON to the given file, which is never left partly written.

    The file holds either its old contents or all of the new ones, even if this process is
    killed or json.dump raises an exception.

    Args:
        value: a value that json.dump accepts, such as a dict
        path: the file to write, such as .pr-status-snapshot.json
    """
    # The process id keeps two concurrent runs from writing the same temporary file.
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w") as f:
            json.dump(value, f, indent=1)
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def facts(models: list[Model]) -> dict[str, Any]:
    """Collect the facts that the snapshot records.

    Returns:
        A map from each repository's name to its PRs, dependencies, conflicts with the default
        branch, and unblocked PRs.
    """
    result = {}
    for m in models:
        r = m.repo
        result[r.name] = {
            "prs": {
                str(n): {
                    "title": pr["title"],
                    "assignees": sorted(m.assignees(n)) if n in m.open else [],
                    "body_sha": hashlib.sha256(pr["body"].encode()).hexdigest(),
                    "stated": sorted(m.stated.get(n, [])),
                }
                for n, pr in r.prs.items()
            },
            "direct": {str(n): sorted(m.direct[n]) for n in m.open},
            "master_conflicts": {str(n): fs for n, fs in r.master_conflicts.items()},
            "unblocked": m.unblocked(),
        }
    return result


def report_changes(
    models: list[Model], old: dict[str, Any], new: dict[str, Any], *, show_landed: bool
) -> list[str]:
    """Return one line for each difference between the recorded facts and the current facts.

    Args:
        models: the models of the repositories.
        old: the facts that the snapshot records, as computed by `facts`.
        new: the current facts, as computed by `facts`.
        show_landed: True if the result includes a line for each PR that landed.

    Returns:
        One line for each difference, other than the PRs that landed if show_landed is False.
    """
    out = []
    for m in models:
        r = m.repo
        o, n = old.get(r.name), new[r.name]
        if not o:
            out.append(f"{r.label}: no previous report of changes")
            continue
        op, np_ = o["prs"], n["prs"]
        out.extend(
            f"opened: {r.ref(k)} {np_[k]['title']}" for k in sorted(set(np_) - set(op), key=int)
        )
        for k in sorted(set(op) - set(np_), key=int):
            state = r.state_of(int(k)) or "gone"
            if state != "landed" or show_landed:
                out.append(f"{state}: {r.ref(k)} {op[k]['title']}")
        for k in sorted(set(op) & set(np_), key=int):
            a, b = op[k], np_[k]
            ref = r.ref(k)
            if a["title"] != b["title"]:
                out.append(f"retitled: {ref}: {b['title']}")
            if a["assignees"] != b["assignees"]:
                out.append(f"assignees: {ref}: {a['assignees']} -> {b['assignees']}")
            if a["body_sha"] != b["body_sha"]:
                out.append(
                    f"description changed: {ref}"
                    + (
                        f" (stated prerequisites {a['stated']} -> {b['stated']})"
                        if a["stated"] != b["stated"]
                        else ""
                    )
                )
        od, nd = o["direct"], n["direct"]
        out.extend(
            f"dependencies: {r.ref(k)}: {od.get(k)} -> {nd[k]}"
            for k in sorted(set(od) | set(nd), key=int)
            if od.get(k) != nd.get(k) and k in nd
        )
        oc: dict[str, list[str]] = o["master_conflicts"]
        nc: dict[str, list[str]] = n["master_conflicts"]
        # Each line gives the numbers of conflicting files, because the lists can be long.
        # A closed or landed pull request is already reported as such.
        out.extend(
            f"master conflicts: {r.ref(k)}: {len(oc.get(k, []))} -> {len(nc.get(k, []))} files"
            for k in sorted(set(oc) | set(nc), key=int)
            if len(oc.get(k, [])) != len(nc.get(k, [])) and int(k) in m.open
        )
        if o["unblocked"] != n["unblocked"]:
            added = sorted(set(n["unblocked"]) - set(o["unblocked"]))
            removed = sorted(set(o["unblocked"]) - set(n["unblocked"]))
            if added:
                out.append(f"newly unblocked: {r.refs(added)}")
            blocked = [k for k in removed if k in m.open]
            # show_landed controls whether a landed PR is reported.
            gone = [k for k in removed if k not in m.open and r.state_of(k) != "landed"]
            if blocked:
                out.append(f"newly blocked: {r.refs(blocked)}")
            if gone:
                out.append(f"no longer unblocked (gone): {r.refs(gone)}")
    return out


# The default branch that GitHub reports for each repository that github_default_branch or
# default_config has read it for, as a map from the repository's GitHub slug, such as
# "ORG/REPO", to the branch, such as "main".
GITHUB_DEFAULT_BRANCHES: dict[str, str] = {}


def github_default_branch(gh: str) -> str:
    """Return the default branch that GitHub reports for the given repository.

    It is read from GitHub at most once per run.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        The default branch, such as "main", even if a config names a different one.
    """
    if gh not in GITHUB_DEFAULT_BRANCHES:
        fields = ["--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"]
        GITHUB_DEFAULT_BRANCHES[gh] = run(["gh", "repo", "view", gh, *fields]).strip()
    return GITHUB_DEFAULT_BRANCHES[gh]


def repo_default_branch(rc: dict[str, Any]) -> str:
    """Return the default branch of the repository that the given config entry describes.

    Args:
        rc: a repository's entry in a config, as a dict parsed from the config file's JSON,
            with keys such as "gh" and "default_branch".

    Returns:
        The branch that rc names, or else the one that GitHub reports, such as "main".
    """
    configured = rc.get("default_branch")
    return configured if configured is not None else github_default_branch(rc["gh"])


def fork_source(owner: str, name: str) -> str | None:
    """Return the repository that the given GitHub repository is a fork of, at its root.

    Args:
        owner: the owner of a GitHub repository, such as "mernst".
        name: the repository's name, such as "daikon".

    Returns:
        The lowercase GitHub slug of the repository that owner/name was ultimately forked
        from, such as "codespecs/daikon"; or None if owner/name is not a fork or gh cannot
        view it.
    """
    try:
        source = run(["gh", "api", f"repos/{owner}/{name}", "--jq", '.source.full_name // ""'])
    except subprocess.CalledProcessError:
        return None
    return source.strip().lower() or None


def find_clone(base: str, owner: str, name: str, default_branch: Callable[[], str]) -> str | None:
    """Return the clone in base of the GitHub repository owner/name, or of a fork of it.

    A fork counts only if it has the same name.  The clone is a clone of owner/name itself
    if there is one, and among several, a clone whose current branch is the default branch,
    which has no branch of its own to disturb.  If there is no clone of owner/name itself,
    GitHub is asked which of the clones' origins are forks of owner/name.

    Args:
        base: the directory that holds the working copy directories.
        owner: the owner of a GitHub repository, such as "codespecs".
        name: the repository's name, such as "daikon".
        default_branch: a function that returns the repository's default branch, such as
            "main"; it is called only if base holds more than one candidate clone.

    Returns:
        The clone's path, or None if base holds no clone of the repository or of a fork.
    """
    entries = git_entries(base)
    owner, name = owner.lower(), name.lower()
    named = sorted(d for d, info in entries.items() if info.owner and info.repo_name == name)
    clones = [d for d in named if entries[d].owner == owner]
    if not clones:
        forks = {
            o
            for o in {entries[d].owner for d in named}
            if fork_source(o, name) == f"{owner}/{name}"
        }
        clones = [d for d in named if entries[d].owner in forks]
    if not clones:
        return None
    if len(clones) > 1:
        branch = default_branch()
        clones.sort(key=lambda d: (entries[d].owner != owner, entries[d].branch != branch, d))
    return str(pathlib.Path(base) / clones[0])


# The GitHub slugs, such as "ORG/REPO", in lowercase, of the repositories that
# default_config reports on only if one of their open PRs is the user's (see has_own_pr).
# Each has hundreds of open PRs, which take pr-merge-analysis a long time, and usually none
# of them is the user's:  git/git takes patches by email, and each PR of gitgitgadget/git,
# a fork of git/git, is a patch series that GitGitGadget emails to git/git.  default_config
# describes a clone of gitgitgadget/git as one of git/git, but a clone of a fork of
# gitgitgadget/git as one of gitgitgadget/git.  A rule based on the number of open PRs,
# such as at least PR_LIMIT, would not cover gitgitgadget/git, which has fewer.
REPORTED_ONLY_FOR_OWN_PRS = frozenset({"git/git", "gitgitgadget/git"})


def open_prs(gh: str, *args: str) -> list[dict[str, Any]] | None:
    """Return the open PRs of the given repository, as `gh pr list` lists them.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        args: more arguments to `gh pr list`, such as "--json" and "number".

    Returns:
        The PRs, as dicts parsed from the JSON of `gh pr list`, with the keys that args
        request, such as "number"; or None, after a warning on standard error, if GitHub
        does not give them.
    """
    cmd = ["gh", "pr", "list", "-R", gh, "--state", "open", *args]
    try:
        return json.loads(run(cmd))
    except subprocess.CalledProcessError as error:
        print(
            f"pr-status: cannot list the open PRs of {gh}: {command_failure(error)}",
            file=sys.stderr,
        )
        return None


def stands_for_parent(
    fork: str, default_branch: str, parent: str, clones: dict[str, GitEntry]
) -> bool:
    """Return True if the given fork stands for its parent, and False if it stands for itself.

    A fork stands for its parent, as a personal fork that holds the head branches of PRs to
    the parent does, if one of clones is a clone of the parent, or if no open PR of the fork
    has the fork's default branch as its base.  A PR whose base is another branch, such as
    a PR that is stacked on another PR of the fork, does not count.  Otherwise the fork is a
    downstream fork that takes PRs of its own, such as typetools/jdk, a fork of
    openjdk/jdk; its parent can have hundreds of open PRs, none of which concerns the
    clones.

    Args:
        fork: a fork's GitHub slug, such as "ORG/REPO".
        default_branch: the name of the fork's default branch, such as "master".
        parent: the GitHub slug of the repository that the fork is a fork of, such as
            "ORG/REPO".
        clones: the git clones in the directory that holds the working copy directories, as
            git_entries returns them.

    Returns:
        True if the fork stands for its parent, and False if it stands for itself.  If
        GitHub does not list the fork's open PRs, the result is False.  Whenever the result
        is False, a message on standard error says why.
    """
    owner, name = parent.lower().split("/")
    if any(info.owner == owner and info.repo_name == name for info in clones.values()):
        return True
    prs = open_prs(fork, "--base", default_branch, "--limit", "1", "--json", "number")
    if prs is None:
        reason = "GitHub does not list its open PRs"
    elif prs:
        reason = f"it has an open PR to {default_branch}, and no clone is of {parent}"
    else:
        return True
    print(
        f"pr-status: {fork} stands for itself, not for its parent {parent}: {reason}",
        file=sys.stderr,
    )
    return False


def has_own_pr(gh: str, clones: dict[str, GitEntry]) -> bool:
    """Return True if the given repository has an open PR that is the user's.

    A PR is the user's if its author is the user that the `gh` CLI is logged in as, or if
    one of clones is a working copy of the PR's head branch:  the clone's current branch is
    the PR's head branch, the clone's owner is the owner of the PR's head repository, and
    the clone's repository name is the name of the given repository.

    Args:
        gh: a repository's GitHub slug, such as "ORG/REPO".
        clones: the git clones in the directory that holds the working copy directories, as
            git_entries returns them.

    Returns:
        True if gh has an open PR that is the user's, and False otherwise.  A list of PRs
        that GitHub does not give is treated as empty, after a warning on standard error.
    """
    if open_prs(gh, "--author", "@me", "--limit", "1", "--json", "number"):
        return True
    name = gh.split("/")[1].lower()
    branches = {(info.owner, info.branch) for info in clones.values() if info.repo_name == name}
    prs = open_prs(gh, "--limit", str(PR_LIMIT), "--json", "headRefName,headRepositoryOwner") or []
    return any(
        ((pr.get("headRepositoryOwner") or {}).get("login", "").lower(), pr["headRefName"])
        in branches
        for pr in prs
    )


def default_config(base: str, repo_name: str | None = None) -> dict[str, Any]:
    """Construct the config to use when there is no config file.

    The config describes each GitHub repository that at least 2 of the git clones in base
    are clones of (or, if there is none, the one that the most clones are clones of), or its
    upstream if that repository is a fork with the same name that stands for its upstream
    (see stands_for_parent).  A repository in
    REPORTED_ONLY_FOR_OWN_PRS is described only if one of its open PRs is the user's (see
    has_own_pr).  Clones are grouped by repository name, so the clones of a repository and
    of its forks are counted together, and the repository of a group is the one that the
    most clones in the group are clones of, or its upstream.
    The config has no decisions, and its only document is pr-status.md.
    (Its "Unblocked PRs" sections serve in place of an unblocked document.)

    Args:
        base: a directory that holds working copy directories, such as "/home/me/src".
        repo_name: a repository name, such as "daikon", or None.  If it is not None, the
            config describes the repository of the clones named repo_name if the config
            without repo_name describes it, and no other repository.  Constructing such
            a config makes no request about the clones of another repository.

    Returns:
        The default config, with each default that pr_status_config.with_defaults sets.

    Raises:
        ConfigError: if base contains no clone of a GitHub repository, or if repo_name
            is None and the config would describe no repository, as when the `gh` CLI
            can view no repository that base contains a clone of.
    """
    # The clones of repositories on GitHub.
    clones = {d: info for d, info in git_entries(base).items() if info.owner}
    if not clones:
        msg = f"no {pr_status_config.CONFIG} and no clone of a GitHub repository in {base}"
        raise ConfigError(msg)
    counts = Counter(info.repo_name for info in clones.values()).most_common()
    names = [name for name, count in counts if count >= 2] or [counts[0][0]]
    if repo_name is not None:
        names = [name for name in names if name == repo_name.lower()]
    fields = ["--json", "nameWithOwner,parent,defaultBranchRef"]
    repos: dict[str, dict[str, Any]] = {}
    for name in names:
        # The owner of the most clones, so that a stray clone of some other fork does not
        # choose the repository.
        owner = Counter(
            info.owner for info in clones.values() if info.repo_name == name
        ).most_common(1)[0][0]
        try:
            j = json.loads(run(["gh", "repo", "view", f"{owner}/{name}", *fields]))
            parent = j["parent"]
            # A renamed fork, such as of a large project, is a project of its own.
            if parent and parent["name"].lower() == name:
                parent_gh = f"{parent['owner']['login']}/{parent['name']}"
                fork_default = j["defaultBranchRef"]["name"]
                if stands_for_parent(j["nameWithOwner"], fork_default, parent_gh, clones):
                    j = json.loads(run(["gh", "repo", "view", parent_gh, *fields]))
        except subprocess.CalledProcessError as error:
            print(
                f"pr-status: skipping {name}: {error.stderr.strip()}",
                file=sys.stderr,
            )
            continue
        gh = j["nameWithOwner"]
        if gh.lower() in REPORTED_ONLY_FOR_OWN_PRS and not has_own_pr(gh, clones):
            print(f"pr-status: skipping {gh}, which has no open PR of yours", file=sys.stderr)
            continue
        if any(r["gh"] == gh for r in repos.values()):
            continue
        default_branch = j["defaultBranchRef"]["name"]
        # Repo reads the default branch from here, so that the config, which --print-config
        # prints, need not name it.
        GITHUB_DEFAULT_BRANCHES[gh] = default_branch
        clone = find_clone(base, gh.split("/")[0], name, lambda b=default_branch: b)
        if clone is None:
            print(
                f"pr-status: skipping {gh}: {base} holds no clone of it or of a fork of it",
                file=sys.stderr,
            )
            continue
        repos[gh.split("/")[1]] = {"gh": gh, "clone": clone}
    if repos:
        print(
            "pr-status: reporting on " + and_list(r["gh"] for r in repos.values()),
            file=sys.stderr,
        )
    elif repo_name is None:
        # A message on standard error says why each repository was skipped.
        msg = f"no {pr_status_config.CONFIG} and no GitHub repository to report on"
        raise ConfigError(msg)
    return pr_status_config.with_defaults({"repos": repos})


def load_config(program: str, repo_name: str | None = None) -> dict[str, Any]:
    """Return the config for the current directory, which holds the working copy directories.

    Exit with an error message if the current directory is in a git working copy, if the
    config file is not a valid config, if the config names no clone of a repository and the
    current directory holds none, or if there is no config file and default_config cannot
    construct a config.

    Args:
        program: the name of the running program; used for diagnostics.
        repo_name: a repository name, such as "daikon", or None, which default_config
            uses as it documents.  A config file is read in full whatever repo_name is.

    Returns:
        The config, as pr_status_config.read_config_file returns it, with a clone for each
        repository; or, if there is no config file, as default_config constructs it.
    """
    base = str(pathlib.Path.cwd())
    # The current directory holds the working copy directories; it is not one of them.
    toplevel = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], check=False, capture_output=True, text=True
    )
    if toplevel.returncode == 0:
        sys.exit(
            f"{program}: {base} is in the git working copy {toplevel.stdout.strip()}; "
            f"run {program} in the directory that holds the working copy directories"
        )
    cfg = pr_status_config.read_config_file(program)
    if cfg is None:
        try:
            return default_config(base, repo_name)
        except ConfigError as error:
            sys.exit(f"{program}: {error}")
    problems = []
    for key, rc in cfg["repos"].items():
        if "clone" in rc:
            continue
        owner, name = rc["gh"].split("/")
        clone = find_clone(
            base,
            owner,
            name,
            lambda rc=rc: repo_default_branch(rc),
        )
        if clone is None:
            problems.append(
                f'{pr_status_config.key_path("repos", key)} has no "clone", and {base} holds'
                f" no clone of {rc['gh']} or of a fork of it"
            )
        rc["clone"] = clone
    if problems:
        sys.exit("\n".join(f"{program}: {pr_status_config.CONFIG}: {p}" for p in problems))
    return cfg


def shell_word(word: str) -> str:
    """Return the given word, quoted if a shell would not otherwise read it as that one word.

    Unlike shlex.quote, this does not quote a word for a "#" that does not start it, such as
    the one in "repo#100", because a shell treats such a "#" as an ordinary character.

    Args:
        word: a command-line argument, such as "repo#100".

    Returns:
        word, or word quoted for a shell.
    """
    unquoted = word.replace("#", "")
    if word.startswith("#") or shlex.quote(unquoted) != unquoted:
        return shlex.quote(word)
    return word


def main() -> None:
    """Report changes and regenerate the documents."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    # At most one of these options, which choose what pr-status does.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="report changes, but change no document, snapshot, PR description, or directory",
    )
    mode.add_argument(
        "--no-documents",
        action="store_true",
        help=(
            "do everything that pr-status does without an option, except write a document:"
            "  update the PR descriptions, the directories, and the snapshot"
        ),
    )
    mode.add_argument(
        "--print-document",
        action="store_true",
        help="print the file name of the dependency document, and do nothing else",
    )
    mode.add_argument(
        "--print-config",
        action="store_true",
        help="print the config as JSON, with its defaults filled in, and do nothing else",
    )
    mode.add_argument(
        "--print-land-after",
        metavar="ORG/REPO",
        help=(
            "read the description of a PR of the repository ORG/REPO on standard input, print"
            ' the number of the PR that each of its "Land after" lines names in that'
            " repository, one per line, and do nothing else"
        ),
    )
    mode.add_argument(
        "--print-conflicting-push-chains",
        action="store_true",
        help=(
            "print the dependency chains with conflicts that the snapshot records, one per line,"
            " with their directories separated by tabs, and do nothing else"
        ),
    )
    mode.add_argument(
        "--print-missing-branches",
        action="store_true",
        help=(
            "print the branches that resolving the conflicts needs, but that have no working"
            " copy, as the snapshot records them, one per line:  a directory, which is an"
            " entry of the directory that holds the working copy directories, and the branch"
            " as OWNER:BRANCH, separated by a tab.  In that directory,"
            " `git-checkout-branch OWNER:BRANCH` makes a working copy of the branch."
            "  Do nothing else"
        ),
    )
    mode.add_argument(
        "--print-unblocked-prs",
        action="store_true",
        help=(
            "print the PRs that depend on no other open PR, as the snapshot records them, as a"
            ' JSON array of objects with the keys "repo", "gh", "number", "url", "author",'
            ' "assignees", "head", "directories", and "ci", and do nothing else'
        ),
    )
    mode.add_argument(
        "--print-blocked-prs",
        action="store_true",
        help=(
            "print the PRs that depend on another open PR, as the snapshot records them, as a"
            ' JSON array of objects with the keys "url", "author", "ci", and "prerequisites"'
            " (the URLs of the open PRs that the PR depends on), and do nothing else"
        ),
    )
    parser.add_argument(
        "-C",
        "--directory",
        metavar="DIR",
        help="change to DIR before doing anything else",
    )
    change_report = parser.add_mutually_exclusive_group()
    change_report.add_argument(
        "--no-change-report",
        action="store_true",
        help=(
            "do not print what changed, and record in the snapshot the same facts as the"
            " previous snapshot, so that the next run without this option reports the changes"
            " since the previous run without it.  A script that runs pr-status should pass this"
            " option, so that a person who runs pr-status sees every change since that"
            " person's previous run"
        ),
    )
    change_report.add_argument(
        "--show-landed",
        action="store_true",
        help="among the changes, also print a line for each PR that landed",
    )
    parser.add_argument(
        "--previous-arguments",
        action="store_true",
        help=(
            "use the arguments of --highlight of the run that wrote the snapshot, so that the"
            " documents are the ones that the command line of that run would produce.  A script"
            " that regenerates the documents should pass this option"
        ),
    )
    parser.add_argument(
        "--highlight",
        action="extend",
        nargs="+",
        default=[],
        metavar="PR|bottleneck",
        help=(
            "in the documents, highlight each PR (such as REPO#N or ORG/REPO#N) and every PR"
            " that must land for it to land:  the PRs that it depends on or lands with,"
            ' recursively.  In place of a PR, it accepts the word "bottleneck", which selects,'
            " in each repository, the PR that starts the longest path of prerequisites within"
            " that repository (each PR that starts one, if several are longest).  That PR is"
            " the next one to work on, because the rest of the path cannot land until it does"
        ),
    )
    args = parser.parse_args()
    # The options that print what the snapshot records, and the functions that format it.
    snapshot_printers = {
        "--print-conflicting-push-chains": format_push_chains,
        "--print-missing-branches": format_missing_branches,
        "--print-unblocked-prs": format_unblocked_prs,
        "--print-blocked-prs": format_blocked_prs,
    }

    def given(option: str) -> bool:
        """Return True if the command line gives the given option.

        Args:
            option: an option of pr-status, such as "--print-config".

        Returns:
            True if the command line gives the option.
        """
        return getattr(args, option.removeprefix("--").replace("-", "_"))

    printing = [
        o
        for o in ["--print-document", "--print-config", "--print-land-after", *snapshot_printers]
        if given(o)
    ]
    if args.highlight and args.previous_arguments:
        parser.error("--highlight is not allowed with --previous-arguments")
    for o in ["--highlight", "--no-change-report", "--previous-arguments", "--show-landed"]:
        if given(o) and printing:
            parser.error(f"{o} is not allowed with {printing[0]}")
    check_only = args.check
    if args.directory is not None:
        try:
            os.chdir(args.directory)
        except OSError as error:
            sys.exit(f"pr-status: cannot change to directory {args.directory}: {error.strerror}")
    if args.print_document:
        print(
            pr_status_config.dependency_document_name(
                pr_status_config.read_config_file("pr-status")
            )
        )
        return
    if args.print_config:
        print(json.dumps(load_config("pr-status"), indent=2))
        return
    if args.print_land_after is not None:
        for number in land_after_numbers(sys.stdin.read(), args.print_land_after):
            print(number)
        return
    for option, formatter in snapshot_printers.items():
        if not given(option):
            continue
        try:
            with pathlib.Path(pr_status_config.SNAPSHOT).open() as f:
                lines = formatter(json.load(f))
        except (OSError, ValueError) as error:
            sys.exit(f"pr-status: {option}: {error}")
        for line in lines:
            print(line)
        return
    base = str(pathlib.Path.cwd())
    old: dict[str, Any] | None = None
    if pathlib.Path(pr_status_config.SNAPSHOT).exists():
        try:
            with pathlib.Path(pr_status_config.SNAPSHOT).open() as f:
                old = json.load(f)
        except (OSError, ValueError) as error:
            sys.exit(f"pr-status: cannot read {pr_status_config.SNAPSHOT}: {error}")
        if not isinstance(old, dict):
            sys.exit(f"pr-status: {pr_status_config.SNAPSHOT} does not hold a JSON object")
    highlight = args.highlight
    if args.previous_arguments:
        previous_document = pathlib.Path(
            pr_status_config.dependency_document_name(
                pr_status_config.read_config_file("pr-status")
            )
        )
        try:
            highlight = previous_highlight(
                old, previous_document.read_text() if previous_document.exists() else None
            )
        except (OSError, ValueError) as error:
            sys.exit(f"pr-status: --previous-arguments: {error}")
    cfg = load_config("pr-status")
    dependencies = pathlib.Path(pr_status_config.dependency_document_name(cfg))
    models = load_models(cfg)
    # The exit status is 1 if load_models omitted a repository, which it warned about.
    omitted = omitted_repositories(cfg, models)
    if args.previous_arguments:
        highlight = selecting_highlight_words(models, highlight, cfg, omitted)
    # The snapshot keeps each word that names a PR of an omitted repository, as it keeps
    # that repository's facts, but no model can select that PR.
    try:
        selecting = [
            w
            for w in highlight_words(highlight)
            if not names_omitted_repository(w, models, cfg, omitted)
        ]
        HIGHLIGHTED.update(needed_to_land(models, highlight_selection(models, selecting)))
    except ValueError as error:
        sys.exit(f"pr-status: --highlight: {error}")
    updates = description_updates(models)
    failed_updates = []
    if not check_only:
        failed_updates = apply_description_updates(updates, cfg)
    now = dt.datetime.now().astimezone()
    # A 24-hour clock, with "am" after a morning time, as in "2026-11-05 09:07am PST"
    # and "2026-11-05 15:07 PST".
    now_iso = now.isoformat(timespec="seconds")
    am = "am" if now.hour < 12 else ""
    as_of = f"{now:%Y-%m-%d %H:%M}{am} {now:%Z}"
    if HIGHLIGHTED:
        command = " ".join(shell_word(w) for w in ["pr-status", "--highlight", *highlight])
        as_of += f", by `{command}`"
    facts_time, recorded_facts = baseline(old)
    if not args.no_change_report:
        new = facts(models)
        # A configured repository that load_models omitted keeps its recorded facts, so that
        # a later run reports its changes since them.
        new.update(
            (name, recorded)
            for name, recorded in recorded_facts.items()
            if name in cfg["order"] and name not in new
        )
        changes = report_changes(models, recorded_facts, new, show_landed=args.show_landed)
        if changes:
            print(f"## Changes since the previous report of changes ({facts_time or 'none'})")
            for line in changes:
                print(line)
        facts_time, recorded_facts = now_iso, new
    for m in models:
        if m.cyclic:
            print(
                f"pr-status: warning: a cycle of dependencies contains {m.repo.refs(m.cyclic)};"
                " pr-status keeps the landing-order lines about the PRs in or after it",
                file=sys.stderr,
            )
    problems, renames = directory_problems(models, base, fix=not check_only)
    if renames:
        print("## Fixed directories, to match their branch's PR")
        for line in renames:
            print(line)
    if problems:
        print("## Directories whose name or origin does not match their branch's PR")
        for line in problems:
            print(line)
    # Print each distinct error once, listing every PR that it affected.
    refs_by_detail: dict[str, list[str]] = {}
    for m, n, error in failed_updates:
        refs_by_detail.setdefault(error.stderr.strip(), []).append(m.repo.ref(n))
    for detail, refs in refs_by_detail.items():
        print(
            f"pr-status: in {base}: could not update the description of {and_list(refs)}"
            + (f": {detail}" if detail else ""),
            file=sys.stderr,
        )
    if failed_updates:
        stale_descriptions = [(m, n) for m in models for n in sorted(m.open) if m.stated_closed[n]]
        if stale_descriptions:
            print("## GitHub PR descriptions that name landed or closed PRs as prerequisites")
            for m, n in stale_descriptions:
                print(
                    f"{m.repo.ref(n)}: "
                    + ", ".join(f"{m.repo.ref(c.number)} ({c.state})" for c in m.stated_closed[n])
                )
    if updates and check_only:
        print("## GitHub PR descriptions need updates")
        for m, n, _ in updates:
            print(m.repo.ref(n))
    if check_only:
        if omitted:
            sys.exit(1)
        return
    # Both lists come from this one place, so the document and the snapshot agree.
    conflicting = [push_chains(m, base, conflicts_only=True) for m in models]
    written = []
    if not args.no_documents:
        unblocked_docs = cfg["documents"].get("unblocked", [])
        for doc in unblocked_docs:
            pathlib.Path(doc["file"]).write_text(unblocked_doc(models, cfg, base, doc, as_of))
        title = f"{pathlib.Path(base).name} PR status"
        all_chains = [push_chains(m, base) for m in models]
        dependencies.write_text(
            dependency_document(models, cfg, base, as_of, title, all_chains, conflicting)
        )
        written += [d["file"] for d in unblocked_docs]
        written.append(str(dependencies))
    snapshot = new_snapshot(
        now_iso,
        facts_time,
        recorded_facts,
        conflicting,
        unblocked_prs(models, base),
        blocked_prs(models),
        highlight,
    )
    write_json_atomically(pathlib.Path(pr_status_config.SNAPSHOT), snapshot)
    written.append(pr_status_config.SNAPSHOT)
    print(f"## Wrote {and_list(written)}")
    if failed_updates or omitted:
        sys.exit(1)


if __name__ == "__main__":
    main()
