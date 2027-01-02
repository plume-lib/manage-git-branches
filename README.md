# manage-git-branches

This package provides scripts to support managing multiple branches of a
git repository.

The scripts support a work style in which you have a separate working tree
for each branch that you work on.  You never switch branches within a
working tree.  I find that this reduces branch confusion.
This work style replaces mechanisms such as `git stash`.

The key principles of this work style are:

1. Do not run git commands in the main branch, except `git pull`.  (Or,
   use [`mvc pull`](https://github.com/plume-lib/multi-version-control).)
2. Do not change branches in any working tree.
   That is, never run `git switch`, `git checkout`, or `git stash`.
3. To create a new branch, run the command `gnb` or `git-new-branch`.  It
   creates a new directory holding a new branch that starts as a copy of
   the branch from which you ran `gnb`.
4. To check out an existing branch, run `gcb` or `git-checkout-branch`.
   It creates a new directory and checks out the branch there.

## Commands

The commands are:

* [`git-checkout-branch`](git-checkout-branch) `[--no-pull] BRANCHNAME`:
  Checks out the given branch of the repository in a new working tree
  directory.  Run this command from within a working tree; the new directory
  is a sibling of the working tree.

  Instead of BRANCHNAME, the argument can be a slug of the form
  `ORG:BRANCHNAME`, such as `git-checkout-branch mernst:feature`, which is
  how GitHub shows a pull request's branch.  It does what
  `git-checkout-branch BRANCHNAME` does in the sibling clone
  `PROJECT-fork-ORG`.  ORG `-` stands for the clone `PROJECT` itself, and so
  does an ORG that owns the project's upstream repository, as `typetools`
  owns `typetools/checker-framework`, if there is no clone
  `PROJECT-fork-ORG`.  Otherwise, if there is no clone `PROJECT-fork-ORG`,
  the command first makes one, if ORG's fork has the branch.  The new
  clone's remote `origin` is ORG's fork, and its remote `upstream` is the
  upstream repository.

  Below is a definition for an alias `gcb`.
* [`git-new-branch`](git-new-branch)
  `[--clean | --copy] [--verbose] [--allow-upstream] BRANCHNAME`:
  Creates the given branch of the repository in a new directory that is a
  sibling of the current working tree.  This command does not push the
  new branch.

  The new branch starts at the current commit, after a `git pull`.  But on
  a fork's default branch that lags behind the upstream repository's, it
  starts at the upstream repository's default branch, to which the current
  branch is fast-forwarded.  In a clone of a fork that has no `upstream`
  remote, the upstream repository is the fork's parent, as for
  `git-diff-upstream`.

  By default, the new directory is a worktree (see [below](#worktrees)) whose
  contents are the same as the current directory's, including uncommitted
  changes and untracked files; `--clean` and
  `--copy` make other kinds of directory.

  Instead of BRANCHNAME, the argument can be a slug of the form
  `ORG:BRANCHNAME`, such as `git-new-branch mernst:feature`.  It does what
  `git-new-branch --clean BRANCHNAME` does in the sibling clone
  `PROJECT-fork-ORG`.  ORG `-` stands for the clone `PROJECT` itself, and so
  does an ORG that owns the project's upstream repository, if there is no
  clone `PROJECT-fork-ORG`.  Otherwise, if there is no clone
  `PROJECT-fork-ORG`, the command first makes one, as `git-checkout-branch`
  does, if ORG's fork exists.

  In a clone of an upstream repository whose fork is in a sibling directory
  `PROJECT-fork-ORG`, the command refuses, because a branch for a pull
  request belongs in the fork; `--allow-upstream` overrides the refusal.
  If git's configuration sets `github.user`, only a fork whose ORG is that
  user counts.

  `git-new-branch --help` (or `-h`) prints a synopsis, which describes the
  modes.  The comments in [`git-new-branch`](git-new-branch) give more details.

  Below is a definition for an alias `gnb`.
* [`git-push-to`](git-push-to)
  `[--nocompile] [--noformat] [--no-pull-first] [--rebase | --squash]
  [--llm | --no-llm] [--claude | --codex] [--summary FILE] FROM_DIR TO_DIR ...`:

  Pulls from FROM_DIR into TO_DIR, compiles TO_DIR, then pushes TO_DIR to
  its remote if compilation succeeds.  Each directory must be the top level
  of a working tree and must have an upstream branch.  You can also pass a
  list of directories: each is pushed into the subsequent one.
  The push sends only TO_DIR's branch, to the branch that `git push` would
  push it to, even when `git push` would push other branches too, as when
  `push.default` is "matching".

  Before pushing, it reformats the files that TO_DIR's branch changes, with
  `compile-project --format`, which runs the formatter that the buildfile
  configures, such as `./gradlew spotlessApply`, and the formatter hooks of
  prek, such as `ruff-format`.  The files that the branch
  changes are those that differ from the merge base of the branch and the
  default branch of the upstream repository, chosen as for
  `git-diff-upstream`.  The formatter's changes to other files are discarded,
  so code that came from the upstream repository, as on a downstream fork,
  keeps its formatting.  If the reformatting changes any file, `git-push-to`
  compiles TO_DIR again, unless the compilation step is skipped, and commits
  the changes with the message "Reformat".  If that compilation fails, it
  restores the files that the reformatting changed and does not push.  If the
  buildfile's formatter fails, as when a tool that it needs is not installed,
  it restores those files, notes the failure in the summary, and pushes without
  reformatting.  If a formatter hook of prek fails, it prints a notice and
  keeps the changes of the other formatters.  `--noformat` skips the reformatting.

  Instead of directories, you can pass slugs of the form `ORG:BRANCH`, such
  as `git-push-to upstream:main myname:feature`.  Each slug names the
  directory `PROJECT-fork-ORG-branch-BRANCH` in the current directory.  As
  for `git-checkout-branch`, ORG `-` stands for the clone `PROJECT` itself,
  and so does an ORG that owns the project's upstream repository, if there
  is no clone `PROJECT-fork-ORG`.  Unlike `git-checkout-branch`, this
  command never makes a clone.  A slug can
  also be just `BRANCH`, as in `git-push-to main feature`.  It matches
  every ORG.  It also matches `PROJECT-branch-BRANCH`, as created by
  `git-new-branch` from a clone `PROJECT`, and it matches the clone
  `PROJECT` itself if that has BRANCH checked out and no
  `PROJECT-branch-BRANCH` exists; those directories form one more chain per
  PROJECT.

  With `--rebase` or `--squash`, it then does what `git-rebase-to` does.

  With `--no-pull-first`, it does not pull the first directory, so the chain
  merges the commit that the first directory already has.  Given a single
  directory, it only pulls that directory.  A run of several chains that
  start with the same directory, such as a working copy of the upstream
  default branch, pulls it only once, so that every chain merges the same
  commit of it, even if its remote changes during the run, unless a person or
  another script changes the directory during the run.  If two chains merged
  different commits of it, a branch could get a newer upstream commit than a
  branch that it builds on, and merging the latter into the former would later
  be a criss-cross merge, which has several merge bases.  `git-push-to` itself,
  `resolve-conflicts`, and the commands that `pr-status` prints pull each
  first directory before the first chain that starts with it, and run every
  chain with `--no-pull-first`.  None of them pulls a directory that an
  earlier chain pushed into.

  Suppose that a branch merged an earlier version of a pull request, whose
  branch then changed again before the pull request was squash-merged.
  Then the squash commit and the branch contain different versions of the
  same changes, and merging the squash commit into the branch conflicts
  wherever they differ, even in binary files.  When a merge would have
  conflicts, `git-push-to` first merges the pull request's final version,
  from the upstream repository's ref `refs/pull/N/head`, and then the squash
  commit, if that leaves fewer conflicts.

  Even a merge that has no conflicts can duplicate a block of text, when each
  side added the block at a different place, as when one side contains a
  pull request's commits and the other side contains the squash commit that
  landed them.  `git-push-to` warns about each block of 10 or more lines that
  a merge duplicated, and pushes the merge if it builds.

  When a merge or a pull has conflicts, it uses the resolutions that
  `git rerere` recorded, and it asks an AI agent, Claude (or, with
  `--codex`, Codex), to resolve the conflicts that remain.  The agent
  examines every change of both sides of the merge and combines them; it
  can edit any part of any file, and it can delete files but not create
  them.  The script checks every resolution and lists, for your review, the
  changes that the agent made outside the conflict regions, and each
  resolution by the agent that is one side's version of the file, unless
  that side already contains the other side's changes to the file, as when
  the other side squash-merged a pull request whose branch the first side
  merged.  The agent's instructions start with the file
  `merge-conflict-instructions.md`, which also suits a merge that you
  resolve yourself.  If the build fails, and TO_DIR's branch has a merge
  that neither its remote branches nor those of FROM_DIR's branch contain,
  such as the one that it just made, it asks the agent to fix the build, up
  to 3 times, and commits the fix.  If a hook, such as a prek hook that
  runs a linter, rejects the commit of a merge, and no formatter in the hook
  fixes what it rejected, it gives the hooks' output to the agent, which can
  change only the files that the output names, other than the hooks'
  configuration; it asks the agent up to 3 times, and then commits the
  merge.  `--no-llm` turns off the agent;
  `--llm`, `--claude` (the default), and `--codex` turn it on.  Running the
  agent requires `sha256sum` or `shasum`, with which the script checks that
  the agent did not change git's attributes or hooks.

  If the agent fails without changing anything, as when its service is
  briefly unavailable, `git-push-to` runs it again, up to 2 more times (see
  `MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE` and `MANAGE_GIT_BRANCHES_LLM_TIMEOUT`).
  Before it first runs the agent, `git-push-to` checks that the agent is
  ready to run, as it is not when it is not logged in.  If a check fails in
  a way that might not last, as when the agent's service is briefly
  unavailable, `git-push-to` makes the check again, up to 2 more times, each
  after the same pause.  After all those checks fail, `git-push-to` checks
  only once for each later directory that needs the agent.

  If the agent fails, or if `git-push-to` rejects its work, `git-push-to`
  prints a command that continues
  the agent's session interactively, unless the agent failed each time
  without changing anything and was then not ready to run.  In that case,
  the session did nothing worth continuing, and running `git-push-to` again,
  once the agent can run, asks the agent to do its task again.

  It locks each directory while it works there:  from when the chain reaches
  the directory until it has fetched the directory's branch into the next
  directory, before it pulls, merges, or builds there, or, with `--rebase`,
  until it has rebased the next directory's branch onto it, or, for the last
  directory, until the chain ends.  Before it pushes anything, it checks the
  lock of each directory that it pulls (every directory, except the first
  with `--no-pull-first`), so that the chain fails at once if another script
  holds one.  `git-pull-upstream` locks its directory until it exits,
  `crreview-resolve-all` locks the directories of each run until the run
  ends, and a script outside this package can lock a directory with
  `working-tree-lock`.  While another script holds a directory's lock, as
  when that script's AI agent is resolving a merge's conflicts there,
  `git-push-to` refuses the directory, and the chain fails, with a
  diagnostic that names the other script's process.  A process that the
  holder runs, directly or indirectly, can work in the directory, as
  `git-pull-upstream` can when `fix-ci` runs it, unless the holder is
  `git-push-to` or `git-pull-upstream`, whose AI agent must not run a script
  that works on the merge that the agent resolves.  `git-push-to` changes
  nothing in a refused directory, not even AGENTS-TODO.md.  The next run that
  finds a lock whose process is no longer running removes the lock.  A run
  on another host, or in another PID namespace such as a container's, cannot
  tell whether the process is running, so it refuses the directory and
  names the lock, which a person can remove.

  With `--summary FILE`, it appends to FILE each change by the agent to
  review, each commit that a hook rejected and that it did not make again,
  with the reason, each file that changed after it staged a hook's changes,
  each place where a formatter split a line of a `//` comment without
  refilling the rest of the comment's paragraph,
  each merge that it left in progress, each agent session that can be
  continued, and, if a pull, push, or rebase fails, the step that failed.

* [`git-rebase-to`](git-rebase-to)
  `[--nocompile] [--noformat] [--no-pull-first] [--squash] [--llm | --no-llm]
  [--claude | --codex] [--summary FILE] FROM_DIR TO_DIR ...`:
  Runs `git-push-to` on the arguments, then rebases each branch onto the
  previous branch, to eliminate merge commits, and force-pushes each
  branch.  A force-push fails, rather than discarding commits, if the remote
  branch has commits that the branch lacks.  This is useful for maintaining
  a stack of GitHub pull requests, each of whose base is the previous one.
  With `--squash`, each branch becomes a single commit on top of the
  previous branch.
  The arguments may be slugs, as for `git-push-to`.
* [`git-pull-from`](git-pull-from)
  `[--nocompile] [--noformat] [--llm | --no-llm] [--claude | --codex]
  OTHER-REPO-DIR`:
  Pulls from OTHER-REPO-DIR into the current directory, just as
  `git-push-to` does.
* [`git-pull-upstream`](git-pull-upstream)
  `[--nocompile] [--noformat] [--allow-dependent] [--llm | --no-llm]
  [--claude | --codex]`:
  Merges the default branch of the remote `upstream` (or `origin`, if there
  is no `upstream`, or the only remote, if there is neither) into the current
  branch, compiles, reformats as `git-push-to` does, then pushes the current
  branch if compilation succeeds.
  It chooses the upstream repository as `git-diff-upstream` does, so in a
  GitHub fork that a user owns, it can merge from the fork's parent.

  It does not push a branch whose push destination is the default branch of
  the upstream repository, nor, in a fork, a branch of the upstream
  repository other than the branch that the current branch pulls from.  So it
  does push the branch of a pull request whose branch is in the upstream
  repository, when the current branch tracks that branch.  It pushes only the
  current branch, as `git-push-to` does.

  It does not merge into a branch whose open pull request builds on another
  pull request:  one whose base branch is the branch of another open pull
  request, or whose description says "Land after #N" for an open pull
  request N.  Such a branch receives the default branch through the branch
  that it builds on, and receiving it directly as well would make a later
  merge of that branch a criss-cross merge, which has several merge bases.
  Update such a branch with `git-push-to`, as the chains that `pr-status`
  prints do, or pass `--allow-dependent` to merge anyway.  It asks GitHub
  with `gh`, and it skips this check if `gh` cannot be used.  It reads the
  "Land after" lines with `pr-status --print-land-after`, which needs
  Python 3.11 or later; if `python3` is older, it runs `pr-status` with
  `uv`, if `uv` is installed (see [Python version](#python-version)), and
  otherwise it ignores those lines.

  Unlike `git-pull-from`, it needs no working tree for the default branch.
  It handles conflicts and a failed build as `git-push-to` does, and it
  locks the working tree as `git-push-to` does.
* [`pr-status`](pr-status)
  `[--check | --no-documents | --print-document | --print-config |`
  `--print-land-after ORG/REPO |`
  `--print-conflicting-push-chains | --print-missing-branches |`
  `--print-unblocked-prs | --print-blocked-prs] [-C DIR]`
  `[--highlight PR|bottleneck... | --previous-arguments]`
  `[--no-change-report | --show-landed]`:
  Computes the dependencies among the open pull requests, updates the "Land
  after" and "Land before" lines of their descriptions, and regenerates
  `pr-status.md`,
  which lists the dependencies and the `git-push-to` commands that update
  each dependency chain.  In a Markdown renderer that keeps HTML event
  handlers, each block of commands has a button (📋) that copies the
  commands.

  A "Land after" line can name a pull request in another repository, as in
  "Land after codespecs/fjalar#95."  If GitHub cannot report the state of
  that pull request, as when its repository is private or does not exist
  (such as a misspelled name), then `pr-status` warns about it.  The
  description keeps the line, but the pull request that the line names
  does not block the described pull request, so `cancel-blocked-ci` does
  not cancel the described pull request's builds.

  Run it in a directory that holds the working copy directories, or pass
  that directory with `-C`.

  If `pr-status` cannot load a repository that its config describes (it
  cannot read the repository's default branch or open pull requests, or
  cannot analyze those pull requests), it warns, leaves that repository
  out of its documents, and exits with status 1 after doing the rest of
  its work.  The exit status is also 1 if GitHub rejects an update of a
  pull request's description.

  It prints what changed since its previous run that printed what changed.
  It omits the pull requests that landed, unless `--show-landed` is given.
  With `--no-change-report`, it prints no change, so that its next run
  without `--no-change-report` prints the changes.  A script that runs
  `pr-status` should pass `--no-change-report`, so that when a person runs
  `pr-status`, it reports every change since that person's previous run.
  With `--check`, it writes no document, and it changes no snapshot, pull
  request description, or directory.  With `--no-documents`, it does
  everything except write a document:  it updates the pull request
  descriptions, the directories, and the snapshot.  With `--print-document`, it
  prints the file name of the document that it regenerates and does nothing
  else.  With `--print-config`, it prints its config, with the defaults
  filled in, and does nothing else.
  With `--print-land-after ORG/REPO`, it reads the description of a pull
  request of `ORG/REPO` on standard input, prints the number of the pull
  request that each of its "Land after" lines names in `ORG/REPO`, one per
  line, and does nothing else.
  With `--print-missing-branches`, it prints the branches that resolving the
  conflicts needs, but that have no working copy (as of its last run that
  wrote the snapshot), and does nothing else:  one line per branch, holding
  a directory and the branch as `OWNER:BRANCH`, separated by a tab.  The
  directory is an entry of the directory that holds the working copy
  directories (`DIR`, with `-C`).  In that directory, `git-checkout-branch
  OWNER:BRANCH` makes a working copy of the branch, as another entry of the
  directory that holds the working copy directories, after which
  `git-push-to` can merge it.
  With `--print-unblocked-prs`, it prints the pull requests that depend on
  no other open pull request (as of its last run that wrote the snapshot),
  and does nothing else.  It prints them as a JSON array with one object per
  pull request, whose keys are "repo" (the repository's key in the config,
  such as "checker-framework"), "gh" (the repository's GitHub slug, such as
  "typetools/checker-framework"), "number" (an integer such as 6008), "url",
  "author" (the GitHub login of the pull request's author, such as
  "octocat"), "assignees" (a sorted list of the GitHub logins of the pull
  request's assignees, which is empty if no one is assigned to it), "head"
  (the pull request's head commit, a 40-hexadecimal-digit SHA-1 hash),
  "directories" (a list of the pull request's working copy directories,
  which are entries of the directory that holds the working copy
  directories, such as "checker-framework-fork-me-branch-foo"), and "ci"
  ("failed", "none" if the pull request's head commit has no CI checks,
  "passed", "pending", or "unknown").  It is "pending", not "failed", if the
  only checks that did not pass are ones that Azure Pipelines skipped because
  the pull request has merge conflicts.
  With `--print-blocked-prs`, it prints the pull requests that depend on
  another open pull request (as of its last run that wrote the snapshot),
  and does nothing else.  It prints them as a JSON array with one object per
  pull request, whose keys are "url", "author", "ci" (each as for
  `--print-unblocked-prs`), and "prerequisites" (a list of the URLs of the
  open pull requests that the pull request depends on).
  `--highlight PR...` highlights, wherever the documents that it regenerates
  name it, each given PR (such as `REPO#100` or `ORG/REPO#100`) and every
  PR that must land for it to land.
  `--previous-arguments` reuses the `--highlight` arguments of its last run
  that wrote the snapshot, so that the documents are the ones that the
  command line of that run would produce.  A script that regenerates the
  documents should pass it, rather than discard the highlights that a
  person chose.  It drops, with a warning, each highlighted PR that is no
  longer open.
* [`pr-merge-analysis`](pr-merge-analysis)
  `[--no-pairwise] [--default-branch BRANCH] [--prune] [--jobs N] REPO_DIR
  OWNER/REPO [PR_NUMBER...]`:
  For the given open pull requests of the GitHub repository OWNER/REPO (by
  default, all of them), reports which ones conflict with the default
  branch, which ones contain every non-merge commit of another and the
  other's changes, and (unless `--no-pairwise`) which pairs conflict with
  each other.  A pull request conflicts with the default branch if GitHub
  cannot merge them, even if a merge driver in your git configuration can.
  It fetches the pull requests into `REPO_DIR`, a clone of the repository,
  and caches its results in the current directory.  When the run covers
  every open pull request (no PR number is given, or `--prune` says that
  the given ones are all of them), it removes the cached results for
  commits that are no longer the head of an open pull request, and it
  deletes from `REPO_DIR` the refs of the pull requests that are not open.
  `--default-branch BRANCH` compares against BRANCH rather than the
  repository's default branch.  `--jobs N` runs at most N merges at once
  (default: the number of processors that it can use, but at most 8,
  because each merge can use much memory in a large repository).
  `pr-status` runs it.
* [`resolve-conflicts`](resolve-conflicts)
  `[--nocompile] [--noformat] [--claude | --codex] [-C DIR]`:
  Runs `pr-status --previous-arguments --no-change-report`, which
  regenerates the dependency document `pr-status.md` with the highlights of
  the previous run of `pr-status`, then runs `git-push-to` on each chain of
  its section "Dependency chains with conflicts",
  with `--claude` (or `--codex`), which asks an AI agent for help, and with
  `--no-pull-first`.  Before the first chain that starts with a directory,
  it pulls that directory, with `git-push-to` given that single directory,
  unless an earlier chain pushed into it.  It stops a chain just before a
  busy directory:  one whose lock another running script holds (see
  `git-push-to`), or one in which an AI agent is working on a merge in
  progress.  It also stops a chain just before a directory whose build
  failed in an earlier chain although no merge broke it.  It ends with a
  summary of the chains and pulls that were skipped or stopped early, that
  failed, or that have changes by the agent or by a hook to review, each
  with what `git-push-to --summary` wrote for it, which names the step that
  failed.  The ones that failed come last, just above a list of the number
  of chains that succeeded, that failed, that stopped early for each
  reason, and that were skipped for each reason.
* [`crreview-resolve-all`](crreview-resolve-all)
  `[--dry-run] [--agent claude|codex] [-C DIR]`:
  Runs
  [`crreview-resolve`](https://github.com/mernst/mdedots/blob/main/share/crreview-resolve),
  which addresses the unresolved CodeRabbit review comments on the current
  branch's pull request, in each working copy directory that holds an open
  pull request that you opened:  one whose head is the branch that
  `git push` in the directory pushes to.
  A pull request's prerequisites are the pull requests that it lands after,
  as lines such as "Land after #123." in its description say, and its
  dependents are the pull requests that land after it.  The run for a pull
  request can also fix the code of its prerequisites and their
  prerequisites, and of its dependents and their dependents, that are open
  pull requests of the same repository in other directories where this
  command runs `crreview-resolve`.  It makes each fix in the directory of the
  pull request where the fix belongs, and it merges the fixes into the
  branches of the pull requests that land after that one.

  Where `crreview-resolve` refuses to run an agent, because the pull request
  lands after an open pull request that is in none of those directories,
  this command runs the
  [crreview-resolve skill](https://github.com/mernst/mdedots/blob/main/dots/.agents/skills/crreview-resolve/SKILL.md)
  in a non-interactive, restricted Claude Code session instead, which can
  edit and commit in the same directories, but not push.  The session runs
  git only through [`crreview-resolve-all-git`](crreview-resolve-all-git),
  which rejects arguments that read or write files outside those
  directories.  Git runs no hooks for the session, nor for this command's
  git commands after the first session, including those for other pull
  requests, because a hook, such as one of prek, can run a program that the
  session wrote in the working tree.  So git does not run your hooks, such
  as a pre-commit hook that checks formatting, for the session's commits.
  The setting that turns off hooks, `core.hooksPath`,
  does not turn off a hook that your git configuration defines through
  `hook.<name>.command`, so no session runs where your configuration
  defines one, and after a session, this command pushes nothing and runs
  `crreview-resolve` for no pull request where your configuration defines
  one.
  After the session, this command checks the session's commits.  The
  session cannot build the project or run its tests or hooks, and its
  prompt tells it not to report that as an error.  Instead, this command
  builds each directory where the session made commits, with
  `compile-project`, and runs prek's pre-commit hooks on the files that the
  commits changed.  It runs both through `build-slot`, if that command is
  on the PATH, and in a sandbox that [bubblewrap](https://github.com/containers/bubblewrap)
  (`bwrap`) makes, because they run code that the session could have
  written:  the sandbox has no network, hides your home directory except
  the directories of the `PATH`, `JAVA_HOME`, and the caches of Gradle,
  Maven, and other tools, hides `/run`, which holds the sockets of programs
  such as systemd and Docker, and discards every file that it writes.  If the
  build or the hooks fail, this command continues the session with their
  output, up to 2 times, and if they still fail, it pushes nothing and
  appends to the directory's `AGENTS-TODO.md` a command that continues the
  session.  Without bubblewrap, it neither builds nor runs the hooks, and
  the pull request's CI checks the commits.  Then this command pushes the
  commits, merges each fix into the branch of the pull request and into
  the branches of its dependents, and resolves the review threads.
  If an earlier run of `crreview-resolve` left commits in the directory
  that it did not push, which makes `crreview-resolve --print-comments`
  refuse to run, this command first checks those commits as
  `crreview-resolve` would, builds them and runs the hooks on them in the
  sandbox, and pushes them; if they fail, it runs no session and says why
  in `AGENTS-TODO.md`.
  A session that writes a question or an error to a file `AGENTS-todo.md`
  counts as failed.  Where the session or the steps after it
  fail, this command prints a command that runs the skill in an interactive
  Claude Code session.  With `--agent codex`, it prints a command that runs
  the skill in an interactive Codex session instead of running the skill.

  While a run works in a directory and in its related pull requests'
  directories, it holds their locks, as `git-push-to` does, so that no run
  of `git-push-to` or `git-pull-upstream` merges into them meanwhile.  It
  skips a pull request if it cannot take one of those locks, as when another
  script holds it, and lists the skipped directories at the end.  It also
  skips a pull request, and lists it at the end, if an AI agent is working
  in one of those directories (see `is-agent-working`).

  With `--dry-run`, it prints the directories, the pull requests, and the
  related pull requests' directories, but runs nothing.  `--agent` is passed
  to `crreview-resolve`.  Run it in a directory that holds the working copy
  directories, or pass that directory with `-C`.
* [`working-tree-lock`](working-tree-lock)
  `lock|unlock PID NAME DIRECTORY...`:
  Locks or unlocks the working trees of the DIRECTORYs, as `git-push-to`
  does, for a script outside this package, such as `fix-ci` or
  `crreview-resolve`, whose process id is PID and whose name is NAME.
  While the script holds the locks, `git-push-to`, `git-pull-upstream`, and
  `crreview-resolve-all` refuse those working trees, and `lock` fails, with
  a diagnostic, if another script holds one of them.  A script typically
  runs `working-tree-lock lock "$$" NAME .` when it starts, and
  `working-tree-lock unlock "$$" NAME .` in an EXIT trap.
* [`is-agent-working`](is-agent-working) `[--recent MINUTES] [DIRECTORY]`:
  Tests whether an AI agent, such as a Claude Code or Codex session, is
  working in the working tree of DIRECTORY (by default, the current
  directory), without starting an agent:  whether a process named `claude`
  or `codex` has its current directory there.  It ignores the agent that
  runs it.  It prints the process id and command name of each agent that it
  finds, as in `4242 claude`.  Its exit status is 0 if an agent is working
  there, 1 if none is, 2 if an agent whose current directory it cannot read
  might be, 3 if DIRECTORY is not in a working tree, and 4 if it cannot
  tell at all; it is 64 if it was invoked incorrectly.  A script runs it
  before it starts an agent in a directory, as in
  `is-agent-working > /dev/null; if [ "$?" -eq 1 ]; then claude ...; fi`,
  which starts an agent only if it is sure that none is working there.

  An agent can edit DIRECTORY from a current directory elsewhere.  To detect
  that, `--recent` also searches the transcript of each running Claude Code
  session for a tool call, within the past MINUTES minutes, that contains the
  absolute pathname of the working tree or of a file in it, or that the
  session made while its shell's current directory was in the working tree.
  If it finds one, the exit status is 5:  the session might be working there,
  or might only have read a file there.  If it cannot search the transcripts
  of some running session, the exit status is 2.  It does not search Codex
  sessions, nor what a session did before the user ran `/clear` in it.
  `--recent` requires Python 3.9 or later.
* [`fix-ci-all`](fix-ci-all)
  `[--dry-run] [--no-pr-status] [-C DIR] [-- CLAUDE-OPTION...]`:
  Runs `pr-status --previous-arguments --no-change-report`, then runs
  [`fix-ci`](https://github.com/mernst/mdedots/blob/main/share/fix-ci),
  which makes the CI of the current branch's pull request pass, for each
  unblocked pull request whose CI failed, that you opened, and that has a
  working copy directory where `gh pr view` shows it.  An unblocked pull
  request is one that depends on no other open pull request.  `fix-ci`
  reruns the CI jobs that failed for a transient reason, or else runs Claude
  Code to fix the failure, commit, and push; each CLAUDE-OPTION is passed to
  `claude`.  It skips a pull request, and lists it at the end, if an AI
  agent is working in any of its working copy directories (see
  `is-agent-working`).  For each blocked pull request that you opened and
  whose CI failed, it prints the pull requests that block it, and runs no
  `fix-ci`.  It prints nothing about a pull request that someone else opened.

  With `--dry-run`, it prints the directories and pull requests but runs no
  `fix-ci`.  It still runs `pr-status`, with `--no-documents`, which updates
  pull request descriptions and directories but writes no document.  With
  `--no-pr-status`, it uses what the last run of `pr-status` recorded.  Run
  it in a directory that holds the working copy directories, or pass that
  directory with `-C`.
* [`fix-renovate-prs`](fix-renovate-prs) `[--dry-run] [-C DIR]`:
  For each open pull request that Renovate opened and whose CI fails, in a
  repository that a working copy directory is a clone of, runs
  `rerun-failed-ci` and then, unless that reran a job, runs
  Claude Code (with every permission) in the directory of the pull
  request's branch, which it makes with `git-checkout-branch --no-pull` if no
  working copy directory has that branch.  Claude either commits a fix, which this
  command pushes to the pull request's branch, or explains why the CI
  cannot pass, which this command posts as a comment on the pull request.
  Claude does not upgrade the JDK that the project uses; if the only fix is
  to upgrade it, Claude explains that the CI cannot pass.
  A pull request whose CI is running or waits for a human to approve a
  check is skipped, as is one for which such a comment was posted at its
  current head commit, and one whose directory has an AI agent working in
  it (see `is-agent-working`).  But if some check failed and others are still
  running, Claude runs if `rerun-failed-ci` reports that some job did not
  fail transiently.  A pull request whose CI failed because of a service
  outage, and that needs no fix, is skipped and reported; after the outage
  ends, run `rerun-failed-ci --after-outage` on it.  The last thing that this
  command prints is a report, which a human should review.  It gives the
  URL and the directory of each pull request that this command acted on,
  and the URL of each pull request that it could not handle, with an
  explanation.  With
  `--dry-run`, it prints the failing pull requests and the directories but
  changes nothing.  Run it in a directory that holds the working copy
  directories, or pass that directory with `-C`.  This command needs `gh`,
  `claude`, and Python 3.9 or later.
* [`is-deleted-branch`](is-deleted-branch) `DIRECTORY`:
  Tests whether the given directory is the top level of a deleted branch.
  It asks the repository that `git push` of the branch updates and the one
  that the branch's remote fetches from, which differ if
  `remote.NAME.pushurl` names another.
  It is also true of a directory that holds nothing but leftovers, which a
  branch directory can leave behind when its working tree is gone:  Eclipse
  `.project` files, Python `.venv` directories, and `*.egg-info`
  directories.  A `.venv` or `*.egg-info` directory is a leftover only if
  it holds no version-control checkout, and a directory of leftovers counts
  only if no git working tree tracks a file in it.
* [`git-orphaned-branches`](git-orphaned-branches) `[--print0] [--remove]`:
  Lists directories named `*-branch-*`, below the current directory, that are
  working trees for branches that were deleted in the remote repository, or
  that hold nothing but leftovers, as for `is-deleted-branch`.
  Also lists a directory whose branch was never pushed from its clone, if a
  GitHub pull request from a branch of the same name landed with exactly the
  directory's HEAD, as either the pull request's last commit or its merge
  commit, and the directory has no uncommitted change and no untracked file
  that git does not ignore.  Checking out a branch, or the commit that landed
  it, after its pull request has landed leaves such a directory.  A directory
  at the merge commit is not listed while the merge commit is the tip of the
  default branch, because a new branch that reuses the name starts there.
  With `--remove`, removes each of them instead of printing them, and then
  prunes, as `git-prune-landed-branches` does, the repository of the current
  directory and the repository of each main working tree below the current
  directory.

  Typical usage is `git-orphaned-branches --remove` or `rmgob` (see
  alias below).

  A directory named `.cache` or `.claude`, such as `~/.cache` or a
  repository's `.claude`, is not examined, nor is anything below it.
  Neither is the `projects` directory of a Claude Code configuration
  directory that has some other name, such as the directory that
  `CLAUDE_CONFIG_DIR` names:  it holds a directory, named for a path such as
  `-home-me-repo-branch-feature`, for each directory that Claude Code has run
  in.
  Nor is a directory checked whose name matches `*-branch-*` only because it
  embeds an absolute path, with each `/` written as `-`, such as the Gradle
  test report `[-home-me-repo-branch-feature-tests-all]` in
  `/home/me/repo-branch-feature/build/reports/`, or
  `[-home-me-repo-branch-other-tests-all]` in a build directory copied from
  the sibling working tree `/home/me/repo-branch-other`; the directories
  below it are still examined.

  A directory whose branch still exists in the remote, but whose GitHub pull
  requests are all closed or merged, is handled according to who wrote the
  pull requests.
  If someone else wrote each of them, the remote branch keeps that person's
  work, so the directory is listed (or removed) if it has no uncommitted
  changes to tracked files, no untracked files that git does not ignore, and
  its HEAD is the commit that the remote branch names; the remote branch is
  never deleted.
  If the user wrote each of them, and the branch landed -- one of the pull
  requests has the commit that the remote branch names as its last commit,
  and was merged, or was closed and a merged pull request supersedes it
  (directly or through pull requests that were closed too); or the branch's
  changes landed anyway, as `git-outgoing --omitted` decides -- and the
  directory has no uncommitted changes to tracked files, and its HEAD is the
  commit that the remote branch names, a warning gives the commands that
  delete the remote branch and then remove the directory; `--remove` runs
  them instead, and pushes the branch back if `git-remove-branch-directory`
  refuses to remove the directory.
  If the user wrote each of them, and the branch did not land, one line of a
  warning names the directory and its pull requests.
  But if one of the pull requests was merged, or was closed and superseded by
  a merged one, with some other last commit than the one that the remote
  branch names, one line of another warning names the directory and that
  pull request, unless the directory holds untracked files; then a warning
  describes the directory instead.
  Otherwise, a warning describes the directory, and if the branch landed, the
  warning gives the commands but `--remove` does not run them.
  The script neither deletes, nor gives the commands that delete, a branch
  that is the base of an open pull request, because GitHub would then close
  that pull request; if the script cannot ask GitHub, or if the directory
  holds untracked files that git does not ignore, the warning gives the
  commands but `--remove` does not run them.
  Pull request #N supersedes a pull request if a line
  of the pull request's description, or of one of its last 100 comments
  whose author is the pull request's author or an owner, a member, or a
  collaborator of the repository, starts with "Superseded by #N",
  "Replaced by #N", or "Closing in favor of #N" (or one of those phrases and
  a link to #N).
  A line of a pull request that was closed too, through which a merged pull
  request supersedes the first one, counts only if the first pull request's
  author, or an owner, a member, or a collaborator of the repository, wrote
  it.
  `git-remove-branch-directory` accepts such a directory's commits, as it
  accepts those of a landed pull request, once the remote branch is deleted.

  Likewise, a warning is printed about a directory named `*-branch-*` that
  is in no git working tree and either holds more than leftovers, such as
  one whose removal failed on files that another user owns, or holds no
  leftover at all, such as an empty directory; about one that is in a git
  working tree that tracks none of its files, unless the working tree
  ignores it and it holds nothing that a failed removal leaves behind, such
  as a file that another user owns or a directory that you cannot write
  (an ignored directory that holds none of these is usually build output,
  such as a copy of a test's input files); and about one that is in a
  working tree that git cannot use, such as a linked worktree whose main
  working tree was moved.

* [`git-remove-branch-directory`](git-remove-branch-directory)
  `[--force] [--force-uncommitted] [--force-unpushed] [--repository DIR]
  DIRECTORY...`:
  Removes a branch directory (a directory that holds a branch's working
  tree, or one that holds nothing of value, such as a directory that
  `git-orphaned-branches` reports), unless the removal would lose work.
  It also checks each repository nested in the directory, such as a clone
  in an ignored directory, because the removal would take that repository
  too.  It does not check a nested repository that has no remote, such as
  one that a test suite creates in build output.
  Removing a clone loses no commit that a tag or a remote-tracking ref holds,
  or whose changes have landed.  A remote-tracking ref counts only if its
  branch still exists in its remote:  `rm -rf` deletes the ref along with the
  clone, so a ref whose branch was deleted holds nothing that survives.
  When the command cannot ask a remote, as when the computer is offline, only
  the remote's default branch counts.
  When the removal would lose commits, the command lists the first 10 of
  them, each with a local ref that holds it, such as `side` or `stash`, so
  that you can decide whether to keep them; with `--force-unpushed`, it
  lists the commits that it deletes.

  If it cannot remove all files, as when a container running as root
  created files in the directory, it moves what remains to a new directory in
  `/tmp`, whose cleanup runs as root, provided that `/tmp` is on the same
  file system, or else to a new directory beneath `~/tmp/DELETEME`, under the
  same condition.

* [`git-prune-landed-branches`](git-prune-landed-branches)
  `[DIRECTORY...]`:
  Deletes each local branch, in the repository of each DIRECTORY (by
  default, the current directory), whose remote branch was deleted, that no
  working tree has checked out, and whose commits are all on some other ref
  or whose changes have landed in a remote's default branch, as
  `git-outgoing --omitted` decides.  A ref under `refs/remotes/` that belongs
  to no remote, such as `refs/remotes/pr/123`, does not count.  Before that,
  it runs `git-remove-branch-directory` on each linked worktree whose
  directory is gone and whose branch was deleted from its remote, to remove
  the worktree's registration.  Run `git fetch --prune` first.

* [`git-outgoing`](git-outgoing)
  `[--only-branch BRANCH]... [--ignore-ref REF]... [--omitted | GIT-LOG-ARGS]`:
  Shows the commits on local branches that have not been pushed.
  Unlike `git log --branches --not --remotes`, it omits a branch whose
  changes are already in a remote's default branch, as after a squash-merge.
* [`git-diff-upstream`](git-diff-upstream) `[--no-fetch] [GIT-DIFF-ARGS]`:
  Fetches the remote `upstream` (or `origin`, if there is no `upstream`, or
  the only remote, if there is neither), then shows the differences between
  its default branch and the working tree, ignoring changes in the amount of
  whitespace and using the histogram diff algorithm.
  If there is no `upstream`, it uses instead the repository that `gh` uses
  by default, if `gh repo set-default` has named one, or else, if the remote
  is a GitHub fork that a user (not an organization) owns, the fork's parent,
  without adding a remote.
  Like a GitHub pull request, it diffs from the merge base, so upstream
  changes that have not been merged into the current branch do not appear.
* [`cancel-blocked-ci`](cancel-blocked-ci) `[--dry-run]`:  Cancels certain
  CI builds: for blocked pull requests (ones that depend on another open
  pull request), and the stale ones that `cancel-stale-ci` cancels.  Run it
  in a directory that holds the working copy directories.  Works for Azure
  Pipelines, CircleCI, and GitHub Actions.  In a repository that `pr-status`
  cannot load, it cancels only the stale builds, and its exit status is 1.
  This command needs Python 3.11 or later, `gh`, and `pr_status.py`.
* [`cancel-stale-ci`](cancel-stale-ci) `[--dry-run]`:  Cancels stale CI
  builds:  those that a push or a pull request started, and that are
  redundant because of a more recent build of the same branch, or whose pull
  request was landed or closed, or whose branch was deleted, or whose commit
  is no longer the head of its branch or pull request.  Run it in a
  directory that holds the working copy directories; it examines the
  repositories that `pr-status` reports on.  Works for Azure Pipelines,
  CircleCI, and GitHub Actions.
  This command needs Python 3.11 or later, `gh`, and `pr_status.py`.
* [`rerun-failed-ci`](rerun-failed-ci)
  `[--dry-run] [-v | --verbose] [--max-attempts N] [--only-if-all-transient]
  [--stop-if-not-transient] [--exit-3-if-reran] [--exit-4-if-not-transient]
  [--exit-5-if-blocked] [--exit-6-if-no-pr] [--exit-7-if-outage]
  [--exit-8-if-default-branch-fails] [--exit-9-if-only-runners-failed]
  [--after-outage] [--failed-steps-file FILE] [PR | BRANCH | URL]...`:
  For each transient failure of a CI job, and each cancelled CI job, reruns
  it.  Works on the given GitHub pull request (by default, the one for the
  current branch).  In a clone of a fork, the pull request for a branch can
  be one in the fork's parent.  If it finds no pull request for the current
  branch, it says whether the branch is on the remote that `git push` pushes
  the branch to.  A URL names an Azure Pipelines, CircleCI, or
  GitHub Actions job or workflow.
  It names the commit that each build tested.  When it works on the pull
  request for the current branch, and the current directory's HEAD has moved
  on from that commit, it lists the newest few commits since then, which
  might already fix the build's failures.
  A job whose last two runs failed transiently in the same way, such as with
  the same kind of network error, did not fail transiently, because such a
  failure probably recurs on every run.
  One exception is a job whose runs failed because of a server's rate limit,
  as with HTTP status 429 (Too Many Requests), which lasts only for a while.
  The other exception is a job whose runs failed because Gradle did not find
  a snapshot that Maven Central's snapshot repository holds now.
  It does not rerun a job that has already been run N times (default 3), not
  counting a run whose runner failed, as when no runner picked up the job,
  nor a job that has been run 2N times.
  Only the limit of 2N applies to a GitHub Actions job that failed only
  because other jobs failed or were cancelled, such as `all_green`.
  If a job failed because of a service outage, as when Adoptium's API is
  offline, it reruns no job of the same build, because a rerun would fail
  too until the outage ends.  After the outage ends, use `--after-outage`,
  which reruns such a job.
  A job whose log shows that a formatting check failed or that a compiler
  reported an error did not fail transiently, even if its log also shows a
  transient failure, because a rerun would fail the same way; fixing the
  code and pushing the fix starts a new CI run.
  Its line for such a job shows the compiler's first error.  If the current
  directory is in a clone that holds the commit that the job built, the
  line also names the commit that last changed the line of the error, as in
  "; commit d3cf9464bf (Rename foo to bar) last changed line 12", so that a
  reader can tell whether the pull request's own commits caused the error.
  If that commit added the line, rather than changing it, the line says
  "added line" instead, as in "; commit 4f1c2a7e90 (Add a test) added line
  12".
  If the error does not name the file by its path relative to the
  repository's top-level directory, the line gives that path too, as in
  "last changed line 12 of src/A.java" for the error "A.java:12: error: ...".
  If that commit is one of the pull request's own commits and its author
  did not write the pull request's first commit, the line names the author
  too, as in "; commit 2273347509 (Add a test), by Jane Doe rather than by
  the pull request's author, last changed line 20".  Such a commit is often
  a reviewer's, such as a new test that the pull request does not satisfy.
  For a GitHub Actions run of a `pull_request` event, which builds a merge
  of the pull request's head into its base, it names that commit only if the
  job's log names the base, the clone holds the head and the base, the clone
  is not shallow, the head and the base have exactly one merge base, and the
  merge that `git merge-tree --write-tree` (git 2.38 or later) makes of the
  head into the base has the same file as the head has.  It omits that
  commit for a GitHub Actions run of an event other than `pull_request`,
  `push`, `workflow_dispatch`, `schedule`, and `merge_group`.  It also omits that
  commit for an Azure Pipelines build of a pull request, which builds a merge
  commit, unless the clone holds that commit.
  If the error names its file without a directory, as the Checker
  Framework's tests of diagnostics do, then the file is the one file of
  that name, in any directory of the commit that the job built.
  It omits that commit, too, if the error is in a submodule or in another
  repository that the job cloned, if the error names its file without a
  directory and more than one file has that name, or if the clone is
  shallow and its history ends before the commit that last changed the
  line.
  If the pull request's base branch holds the commit that last changed the
  line, then the line says so, and says that the pull request does not
  change that line.  If `ci-lint-diff` reported the error (it reports each
  diagnostic on a changed line or near one), the line also says that
  `ci-lint-diff` reported it because the pull request changes a nearby line.
  If `ci-lint-diff` reported other errors or warnings too, the line gives
  their numbers, because the job fails until a change fixes each of them,
  including each warning.
  If a test of the Checker Framework's test harness issued an unexpected
  diagnostic at a line where it did not find an expected one, the line for
  the test's failure gives both, as in "at A.java:22, expected error
  [type.argument] but got error [type.arguments.not.inferred]".
  If a test of the Checker Framework's test harness found few of its
  expected diagnostics and javac itself, rather than a checker, reported
  an unexpected error, a line says that the error can have kept the checker
  from checking the test's files, so that fixing it can reveal more failures.
  A job whose log shows that the Checker Framework or a type system that it
  runs crashed did not fail transiently either, unless a line after the
  crash report shows a transient failure.  Its line shows the key lines of
  the crash report:  the compilation unit, the last visited tree and its
  line of source code, the exception, and the first stack frame in the
  Checker Framework.
  If the log shows no compiler's error, the line also names the commit that
  last changed or added that line of source code, in the same form as for
  the line of a compiler's error.
  If a job failed because Gradle did not find a snapshot, such as
  org.plumelib:plume-util:2.1.0-SNAPSHOT, and Maven Central's snapshot
  repository, which deletes old snapshots, still does not hold it, a line
  says so and tells the reader to publish it.  After somebody publishes the
  snapshot, `rerun-failed-ci` reruns the job, unless Gradle also reported
  another failure or the job has already been run the maximum number of
  times (see `--max-attempts`).
  If a job that did not fail transiently has the same name as a job that it
  already reported, of another build for the same commit (as when a
  repository runs the same jobs on GitHub Actions and on CircleCI), then
  the job's line ends with "; same failure as JOB in BUILD" if the two
  jobs' lines show the same error (ignoring the hash codes of Java objects,
  such as "@3c918156"), so that a reader needs to read only one of the
  logs.  If neither line shows an error, the job's line ends with
  "; JOB in BUILD also failed, possibly in the same way".
  If the first compiler's errors of jobs of different names have the same
  message, whatever their files, a line at the end of the output names the
  jobs, as in "These jobs report the same error message, possibly for the
  same reason: daikon_part2_jdk25, plume_lib_jdk25; error:
  [value:assignment] incompatible types in assignment.", because one mistake
  can make several jobs fail.
  For a GitHub Actions job that did not fail transiently, it also names the
  latest earlier commit of the branch at which a job of the same name
  succeeded, ignoring the runs that skipped or cancelled the job, as in
  "last succeeded at commit 2b7f55687 (5 tested commits earlier; skipped or
  cancelled at the 4 tested commits since)", so that a reader looks at the
  right changes:  the commit before the failed one might have skipped the
  job because another job failed.  It counts only the commits that runs of
  the workflow tested, and it searches at most the 20 latest earlier runs of
  the workflow for the branch.  If no run tested the pull request's commit
  that changed the line of the job's error, the line says so, as in "...;
  commit 52cd104ef8, which added line 281, is not among the tested
  commits, and the job last succeeded without it, so that commit of the
  pull request, rather than a merged commit, likely caused the error".
  If the error is that a method overrides another method incorrectly, as the
  Checker Framework reports with the key "override.param", the line also
  names each merged commit that changed the overridden method after the last
  success and no later than the next failure, as in "merged commit b0033de4f5
  (Tolerate a missing tree) changed the overridden method
  CFAbstractTransfer.processPostconditions after that success, so it might
  have contributed to the error".
  If the commit that a failed GitHub Actions run tested is a merge, another
  line gives the job's outcome at each parent of the merge, as in "    the
  tested commit 8a51f5a23 is a merge; the job has no result at its first
  parent 5045bb8e4 and succeeded at its merged parent 4a27e3efb", so that a
  reader can tell that the merged changes interact, unless the job succeeded
  at no parent.
  If a GitHub Actions job failed the same way before the latest merge into
  the branch, and has not succeeded on the branch since then, a line says so,
  as in "    the job failed the same way at commit a502fb4dd, before merge
  commit 2eee482c8, so that merge likely did not cause the failure".  If the
  earlier job tested a merge of its commit into a base commit that the branch
  did not yet contain, the line absolves only the later commits, as in
  "    the job failed the same way at commit a502fb4dd, tested merged into
  daa011ad8, before merge commit 2eee482c8, so the commits after daa011ad8
  that the merge brought in likely did not cause the failure".
  If a GitHub Actions run for a "pull_request" event tested a merge of the
  pull request's head into a base commit that the head does not contain, a
  line names both commits, as in "    the job tested a merge of 6e832058b
  into 44657ecb1, a base commit that 6e832058b does not contain", because a
  change to the base branch can then cause the failure, and because a job
  that tests the head itself, as on CircleCI, can fail differently.
  If a job failed because Gradle did not find an artifact, then the job's
  line names the artifact, as in "; Gradle did not find
  org.plumelib:plume-util:2.1.0-SNAPSHOT".
  If a job failed because Gradle rejected a dependency that requires a newer
  version of Java than the build targets, then the job's line names the
  dependency and both versions, as in "; Gradle rejected org.example:a:1.0
  (requires Java 21, but the build targets Java 17)".  Such a job did not fail
  transiently, unless a line after Gradle's report of the failure shows a
  transient failure; a transient failure before the report is ignored, even if
  it is what failed the job.  If Gradle rejected a dependency in at least 2
  jobs, then a line at the end of the output says so, as in "In 18 jobs, Gradle
  rejected org.example:a:1.0, which requires Java 21".
  For a job that did not fail transiently and whose name contains a JDK
  version, a line names each job of the same build that succeeded and whose
  name differs only in that version, as in "    jobs for other JDKs that
  succeeded: nonSystemTest_jdk11, nonSystemTest_jdk25", because a failure on
  only some JDKs usually comes from a difference between JDK versions.
  For a job that did not fail transiently, a line gives the result of the
  latest job of the same name on the repository's default branch and compares
  the failures, as in "    on master, the latest systemTest_jdk25 failed the
  same way (commit 6acf662bd, 2026-12-19)".  If the job has succeeded there
  since such a failure, the line gives both results.  The search passes over a
  run that was cancelled before the job finished, so that a line appears even
  after a burst of commits to the default branch cancels many consecutive runs.
  Another line gives the
  job's result at the newest commit of the default branch that the tested
  commit contains, as in "    on master, systemTest_jdk25 failed the same way
  at commit 6acf662bd (2026-12-19), the newest commit of master that the
  tested commit contains", so that a reader can tell whether the pull request
  started from a broken commit.
  For a CircleCI workflow, it also names each job that did not run because a
  job that it requires failed, and if the latest job of the same name on the
  default branch failed, a line says so, as in "    on master, the latest
  plume_lib_jdk25 failed (commit a9d4aec2b, 2026-12-23)", because such a job
  can fail even after a correct fix of the failed jobs.
  Likewise, if the latest result of such a job in the earlier pipelines of the
  tested branch is a failure, a line says so, as in "    plume_lib_jdk25 failed
  in an earlier pipeline (commit f123fec00, 2026-12-22); error:
  src/A.java:12: error: cannot find symbol", because a fix of the failed jobs
  would reveal that failure.  If that latest result is a success, a line names
  the commit, as in "    succeeded in an earlier pipeline (commit 84328a565,
  2026-12-25): systemTest-jdk11, systemTest-jdk17", so that a reader can tell
  which later commits those jobs might not have tested.
  If one of a pull request's own commits that change the file of the job's
  error undid an earlier such commit's change, a line says so, as in
  "    commit b432cc3ef3 (Widen a parameter) undid the change of commit
  1738469743 (Fix Signature Checker errors) to src/A.java":  a fix of a
  type-checker's error can be on a line other than the error's own.
  If the log of a job that did not fail transiently shows that the job
  cloned other repositories (as `git-clone-related` does), then a line
  names the commit of each, as in "    cloned: plume-lib/plume-util at
  31627429c, typetools/jdk at f5258d178", so that a reader can tell whether
  a change in a cloned repository made the job fail.  If the log names the
  upstream repository of a clone (as `git-clone-related` does), and the
  clone lacks commits of that repository's default branch, then a line says
  so, as in "    mernst/jdk at 6ddee177d lacks 2 commits of typetools/jdk's
  default branch, master".  If the file that the
  job's error names is in one of those clones, as an absolute file name such
  as "/tmp/plume-util/src/A.java" is in a clone into "/tmp/plume-util", then
  a line says so, as in "    error is in a file of plume-lib/plume-util at
  31627429c, which the job cloned".
  With `--only-if-all-transient`, it reruns nothing for a PR, BRANCH, or
  URL if some failed job of it did not fail transiently, has already been
  run the maximum number of times, or could not be examined, or if some
  build of it is still in progress.  A cancelled job that a newer run
  replaces does not prevent the other reruns, nor does a check that
  requires action, such as approval.
  With `--stop-if-not-transient` (which requires `--only-if-all-transient`),
  it examines no job of a PR, BRANCH, or URL after one that did not fail
  transiently.
  It reruns no job of a build that is still in progress, but it examines
  the build's completed failed and cancelled jobs.
  For a PR or BRANCH, it does so for a CircleCI workflow even while GitHub
  shows the workflow's check as pending, if some job of the workflow failed.
  With `--verbose`, for each failed or cancelled job that it would rerun if
  nothing prevented a rerun, it prints the evidence for rerunning the job,
  such as the line of the job's log that shows a transient failure.  It
  prints the evidence even if it does not rerun the job, as when the job
  has already been run the maximum number of times.
  It reruns no job of a blocked pull request, one that depends on another
  open pull request as `pr-status` determines it, because
  `cancel-blocked-ci` cancels such a pull request's jobs; but it examines
  the failed and cancelled jobs.  For a blocked pull request, it prints one
  line that counts the jobs of each build that were cancelled or that
  failed because they started after a cancellation (such as `all_green`),
  rather than one line for each such job, so that the jobs that need a fix
  stand out.
  With `--exit-3-if-reran`, the exit status is 3 if it reran some job.
  With `--exit-4-if-not-transient`, the exit status is 4 (unless it is 3)
  if some job that it examined did not fail transiently, even a job of a
  build that is still in progress.
  With `--exit-5-if-blocked`, the exit status is 5 (unless it is 3 or 4) if
  it did not rerun some failed or cancelled job because its pull request is
  blocked, and it examined every failed or cancelled check; it cannot examine
  a check from an unsupported CI service, a job whose log it cannot read, or a
  build that failed though no job of it failed, as when the build's
  configuration is invalid.
  With `--only-if-all-transient`, any reason to rerun no job, such as a job
  that did not fail transiently, prevents status 5.
  With `--exit-6-if-no-pr`, the exit status is 6 (unless it is 3, 4, or 5)
  if it found no pull request for some branch.
  With `--exit-7-if-outage`, the exit status is 7 (unless it is 3, 4, 5, or
  6) if it did not rerun some job because of a service outage, and it
  examined every failed or cancelled check.
  With `--exit-8-if-default-branch-fails`, the exit status is 8 (unless it
  is 3), rather than 4, if some job did not fail transiently, each such job
  failed the same way on the default branch and is not known to have
  succeeded at the newest commit of the default branch that the tested commit
  contains, and it examined every failed or cancelled check.  Like status 4,
  status 8 is about only the jobs that have finished, even if a build is still
  in progress.
  With `--exit-9-if-only-runners-failed`, the exit status is 9 (unless it
  is 3, 4, 5, 6, 7, or 8) if some job's runner failed, as when no runner
  picked up the job, no job failed for another reason, and it examined
  every failed or cancelled check.  Status 9 too is about only the jobs that
  have finished.  The exit status can be 9 even if a request to rerun a job
  failed.
  With `--failed-steps-file FILE`, it writes to FILE, as JSON, the failed
  steps of each job that did not fail transiently, the URL of each such
  job, and the script that each step ran, if the job's log or the CI service
  shows it, so that a caller can run the scripts again, as on a newer
  commit.  It removes FILE when it starts, so FILE does not exist if an
  error stops it early.  With `--stop-if-not-transient`, FILE holds, for each
  pull request, only the failed steps of the job that stopped its
  examination.
  `rerun-failed-ci --classify LOG-FILE...` prints the line of each log that
  shows a transient failure.  For each log that shows no transient failure
  but shows that a formatting check failed, that a pre-commit or prek hook
  failed, that a compiler reported an error, or that the Checker Framework
  crashed, it prints "not transient"
  and what failed, as in
  "not transient; error: src/A.java:12: error: cannot find symbol" or
  "not transient; failed hooks: ruff, shellcheck".
  This command needs Python 3.9 or later and `gh`; to tell whether a pull
  request is blocked, it needs Python 3.11 or later.
* [`rerun-failed-ci-all`](rerun-failed-ci-all)
  `[-n | --dry-run] [-v | --verbose] [--max-attempts N] [-C DIR]`:
  Runs `rerun-failed-ci` for each open pull request that a working copy
  directory holds:  one whose head is the branch that `git push` in the
  directory pushes to.  It runs once per pull request, even if several
  directories hold it, and it includes pull requests that someone else
  opened.  `rerun-failed-ci-all` passes `--dry-run`, `--verbose`, and
  `--max-attempts` to `rerun-failed-ci`.
  Run it in a directory that holds the working copy directories, or pass
  that directory with `-C`.
* [`normalize-log`](normalize-log) `[FILE]...`:
  Prints the file (by default, standard input) without formatting that
  affects a terminal:  terminal escape sequences, a leading byte order
  mark, a leading timestamp, and carriage returns.  It also deletes
  progress messages that a terminal would overwrite or erase:  the text
  before a carriage return that is not at the end of a line, and the text
  before an escape sequence that erases the whole line.
* [`compile-project`](compile-project) `[--clean | --format] [DIRECTORY]`:
  Runs a Gradle, Maven, or Make command to compile the project that contains
  the given directory, which defaults to the current directory.
  For Gradle and Maven, it also compiles the project's tests.
  With `--format`, it instead reformats the project with the formatter that
  the buildfile configures:  Spotless's `spotlessApply` for Gradle or
  `spotless:apply` for Maven, or the target `reformat` or `format` of a
  Makefile.  Then, if `prek` is on the `PATH`, it runs those of the hooks
  `ruff-format`, `shfmt`, and `yamlfmt` that the project's configuration of
  prek contains, on every file that git tracks.  If one of these hooks fails,
  it prints a notice, but the exit status is still success.  It does nothing
  if the project configures none of these formatters.
  The command-line arguments for the compilation can be customized, using the
  environment variables described below.
  It prints nothing unless the build fails or writes to standard error, or no
  buildfile is found and `ERR_IF_NO_BUILDFILE` is set, as if it were run under
  [`cronic`](https://github.com/plume-lib/plume-scripts#cronic).
  Then it prints, to standard error, the build's standard output and standard
  error together, in approximately the order in which the build wrote them.
  It omits the warnings about missing documentation that javadoc prints,
  such as "warning: no @param for x", unless the build failed because of
  warnings, as with `-Werror` or with maven-javadoc-plugin's
  `<failOnWarnings>`.  (JDK 8's `javadoc -Xwerror` does not say that it
  failed because of warnings, so its warnings are omitted.)
* [`relative-path`](relative-path) `BASE TARGET`:
  Prints the pathname of TARGET, relative to BASE.  This is a portable
  replacement for GNU `realpath --relative-to=BASE TARGET`.

More documentation of each script appears at the top of the script.
Click the command names above to see that documentation.

## Environment variables

These environment variables customize the behavior of the commands.  Each one
takes effect when it is set to a non-empty value.

* `GRADLE_ASSEMBLE_FLAGS`: `compile-project` passes this to `gradlew assemble`
  or `gradle assemble`.  For example, `-x testClasses` keeps Gradle from
  compiling the tests.  Gradle rejects that flag if no project in the build
  has a task `testClasses`.
* `MVN_COMPILE_FLAGS`: `compile-project` passes this to `mvnw test-compile` or
  `mvn test-compile`.  For example, `-Dmaven.test.skip=true` keeps Maven from
  compiling the tests.
* `MAKE_FLAGS`: `compile-project` passes this to `make`.
* `SLOW_TYPECHECKING_WAIT_SECONDS`: if a Gradle build fails only because of the
  Checker Framework's `slow.typechecking` warnings, `compile-project` waits at
  most this many seconds for the machine to become less busy, and then builds
  once more.  The default is 1800.
* `ERR_IF_NO_BUILDFILE`: `compile-project` fails if it finds no buildfile.
  Otherwise, `compile-project` succeeds when it finds no buildfile.
* `CLAUDE_CONFIG_DIR`: `is-agent-working --recent` searches the Claude Code
  sessions of this configuration directory, in addition to those of `~/.claude`
  and of each directory `~/.claude-*`.
* `MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT`: `git-push-to`,
  `git-pull-from`, `git-pull-upstream`, and `git-rebase-to` skip the
  compilation step, and push whenever the merge succeeds.
* `MANAGE_GIT_BRANCHES_SKIP_FORMAT_PROJECT`: `git-push-to`,
  `git-pull-from`, `git-pull-upstream`, and `git-rebase-to` skip the
  reformatting step.
* `MANAGE_GIT_BRANCHES_LLM_TIMEOUT`: the number of seconds that `git-push-to`,
  `git-pull-from`, `git-pull-upstream`, and `git-rebase-to` let an AI agent
  run when it resolves merge conflicts or fixes a build.  The time covers the
  agent's attempts after it failed without changing anything, and the pauses
  before them (see `MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE`).  An agent that runs
  longer is stopped and is not run again; if it was resolving merge
  conflicts, the merge is left in progress.  The default is 1800
  (30 minutes); 0 means no limit.
* `MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE`: the number of seconds that
  `git-push-to`, `git-pull-from`, `git-pull-upstream`, and `git-rebase-to`
  wait before running an AI agent again after it failed without changing any
  file, as when its service was briefly unavailable, and before checking
  again whether an AI agent is ready to run; `fix-renovate-prs` waits as
  long before checking again whether Claude Code is ready to run.  The
  default is 60.
* `MANAGE_GIT_BRANCHES_RENOVATE_TIMEOUT`: the number of seconds that
  `fix-renovate-prs` lets Claude Code run on one pull request.  A session
  that runs longer is stopped, and nothing is pushed.  The default is 7200
  (2 hours); 0 means no limit.
* `PR_MERGE_ANALYSIS_CACHE`: the file in which `pr-merge-analysis` caches its
  results.  The default is `.pr-merge-analysis-cache.tsv` in the current
  directory.  Several repositories can share the cache file.
* `DEBUG`: `git-orphaned-branches` prints a message about each directory that
  it examines.
* `AZURE_DEVOPS_EXT_PAT`: the commands that use the Azure DevOps API use this
  Azure DevOps personal access token, which must have the
  "Build (Read & execute)" scope.  If it is not set, they use the account
  that `az login` logged in.
* `CIRCLECI_CLI_TOKEN`: the commands that use the CircleCI API use this
  CircleCI API token.  If it is not set, they use the `token` in
  `~/.circleci/cli.yml` or (for the snap package)
  `~/snap/circleci/current/.circleci/cli.yml`, which `circleci setup` writes.
* `GIT_SSH_COMMAND` and `GIT_SSH`: `is-deleted-branch`,
  `git-orphaned-branches`, `git-new-branch`, `git-checkout-branch`, and
  `git-push-to` use these standard Git variables to select the SSH command
  when they query a remote repository.
* `GIT_SSH_VARIANT`: `is-deleted-branch`, `git-orphaned-branches`,
  `git-new-branch`, `git-checkout-branch`, and `git-push-to` use this standard
  Git variable to determine whether the selected SSH command accepts OpenSSH
  options.
* `GRADLE_USER_HOME`: the Gradle user home, which holds Gradle's caches and
  its `gradle.properties`.  The sandbox in which `crreview-resolve-all`
  builds exposes this directory through an overlay whose writes vanish, with
  only the `org.gradle.*` properties of its `gradle.properties`.  The
  default is `~/.gradle`, as for Gradle itself.
* `JAVA_HOME`: `crreview-resolve-all` lets the sandbox in which it builds
  read this directory, if it is in the home directory.
* `XDG_CACHE_HOME`: `rerun-failed-ci` uses this standard variable, as `gh`
  does, to find the directory in which `gh` caches the logs of GitHub Actions
  runs:  `$XDG_CACHE_HOME/gh`, or `~/.cache/gh` if the variable is not set.
  When a `gh` command that downloads the logs of a run runs too long, or when
  `gh` reports that the file of a run's logs is not a valid zip file,
  `rerun-failed-ci` removes the file from that directory, so that a later `gh`
  command does not read a partial log.

## Installation

Clone this repository:

```sh
git clone https://github.com/mernst/manage-git-branches.git
```

For convenience, add the following commands to your shell startup file,
such as `~/.profile`.

```sh
export PATH="/path/to/manage-git-branches:${PATH}"
alias gcb=git-checkout-branch
alias gnb=git-new-branch
alias rmgob='git-orphaned-branches --remove'
```

### Python version

If your Python version is too old to run one of the scripts, you have two
options, both of which require
[uv](https://docs.astral.sh/uv/).

1. Install a newer Python.

   1. Run this command:

      ```sh
      uv python install 3.15 --default
      ```

   2. Ensure that `~/.local/bin` appears early on your `PATH` (before any
      other directory that contains a `python` or `python3` executable).

2. Run the command with a newer Python:

   ```sh
   uv run --no-project --python 3.15 pr-status
   ```

   You can define an alias, such as:

   ```sh
   alias pr-status='uv run --no-project --python 3.15 pr-status'
   ```

   `git-pull-upstream`, which runs `pr-status`, does this itself if `uv` is
   installed.

## Testing

To run the tests, run `tests/run-tests.sh`.  Each test creates its
repositories under a temporary directory and removes them afterward.  The tests
run in parallel, one per processor; `tests/run-tests.sh -j JOBS` runs at most
JOBS at a time.

## One branch per directory

If you use `git-checkout-branch` and `git-new-branch`, then you will never
switch the branch for a working tree.  That is, you will never run `git checkout
BRANCHNAME`.  Instead, you will have a separate working directory for each
branch that you work on.  The directory's name will be
`REPONAME-branch-BRANCHNAME`.

This convention enables you to easily work on multiple branches at a time:

* No confusion about which fork or branch you are on:  this information is
  evident in the directory name.
* No need to switch branches with `git checkout`.  Just use file system
  operations such as `cd` and `ln`.
* No need to commit or stash changes before switching branches, which would
  otherwise be necessary to avoid accidentally mixing work between
  branches.  Never run `git stash` again!
* Faster builds, because each branch has its own version of built executables,
  avoiding the need for your build system to recompile everything when
  switching branches.
* Easier non-git operations:  comparing branches using your favorite tool,
  searching multiple branches, reconciling branches, copying text between
  them, etc.
* A disadvantage is greater disk usage than if you have a single clone and
  you switch branches within that clone.  The branch directories share one
  repository, but each has its own working tree and build output, which is
  usually most of a directory's size:  sharing the repository saves 10-30%
  of each branch directory.  (`git-new-branch --clean` saves more, because
  the new directory holds no build output.)  Usually, disk space is
  plentiful and the foregoing advantages are worthwhile.  If you have very
  large repositories and limited disk space, however, this approach may be
  undesirable.

If other programs need a specific name for your repository, then you may wish to
make the directory `REPONAME` be a symbolic link to whichever branch you are
working on at the time, such as `REPONAME-branch-main` when you want to use the
main branch.

## Worktrees

`git-new-branch` and `git-checkout-branch` make each branch directory a
linked worktree of the repository that you ran them in, made by
`git worktree add`.  There is one exception:  if that repository is a branch
directory's own clone, `REPONAME-branch-OTHER`, and a sibling `REPONAME` is a
clone that would push a new branch to the same repositories, the new worktree
belongs to `REPONAME` instead, so that `REPONAME-branch-OTHER` can still be
removed once OTHER is done.  A clone of your fork and a clone of its upstream
repository push to different repositories, so neither hosts the other's
worktrees.  (The commands fall back to the repository that you ran them in
when `REPONAME` cannot host the worktree without a difference, such as when
either repository is a sparse checkout.)  All the branch directories of one
repository share one object store, so the repository is
not copied.  This has some consequences:

* A branch directory's `.git` is a file, not a directory.  A tool that tests
  for a `.git` directory to recognize a working tree does not recognize a
  branch directory; such a tool should ask git, with
  `git rev-parse --show-toplevel`.
* The branch directories share their configuration, hooks, and branches:
  `git config` in one affects all of them.
* A branch that has submodules is an exception.  Git does not support a
  submodule in more than one worktree, so `git-new-branch` and
  `git-checkout-branch` make a full copy instead, which is an independent
  clone.  The copy includes `.git`, so it can be made only from a directory
  whose `.git` is a directory, such as a clone:  run in a linked worktree,
  whose `.git` is a file, the commands refuse, and say to run them in the
  main working tree instead.  `git-checkout-branch` still refuses a branch
  that a worktree of the repository has checked out, as it does when it
  makes a worktree.

Do not remove or move a worktree with file-system commands:

* Do not `rm -rf` it.  That leaves its branch, so the branch name stays
  taken, and a stale registration in the repository.  Use
  `git-remove-branch-directory` instead.
* Do not `mv` it.  It keeps working, so nothing looks wrong, but its
  registration still names the old path, and the `git worktree prune` that
  `git gc` eventually runs then deletes the registration, after which the
  directory is no longer a working tree.  Use `git worktree move` instead,
  or run `git worktree repair` in a directory that was already moved.
* Do not remove or move the main working tree -- the clone that the
  worktrees were made from -- while worktrees depend on it.  Removing it
  removes the repository that all of them use, and moving it breaks them
  until you run `git worktree repair` in it.

None of this applies to a directory made by `git-new-branch --copy`, or to
the copy that `git-new-branch` or `git-checkout-branch` makes for a working
tree or branch that has submodules:  each of those is an independent clone,
which you can remove or move like any other directory.

`git-new-branch`, `git-checkout-branch`, `git-remove-branch-directory`, and
`git-orphaned-branches` require git 2.31 or later.  The default mode of
`git-new-branch` requires git 2.36 or later in a sparse checkout or with
per-worktree configuration.

## Programs for managing multiple git clones

The
[multi-version-control](https://github.com/plume-lib/multi-version-control)
program manages multiple clones, much as the scripts in this repository
manage multiple branches.

## License

This package is distributed under the [MIT License](LICENSE).
