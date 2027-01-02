"""Rerun each failed CI job whose failure appears to be transient, and each cancelled one.

A transient failure is one such as a network error or a rate limit, rather than a
problem with the code.

Usage:
  rerun-failed-ci [--dry-run] [-v | --verbose] [--max-attempts N]
                  [--only-if-all-transient] [--stop-if-not-transient]
                  [--exit-3-if-reran] [--exit-4-if-not-transient] [--exit-5-if-blocked]
                  [--exit-6-if-no-pr] [--exit-7-if-outage]
                  [--exit-8-if-default-branch-fails]
                  [--exit-9-if-only-runners-failed] [--after-outage]
                  [--failed-steps-file FILE] [PR | BRANCH | URL]...
  rerun-failed-ci --classify [LOG-FILE]...

With no PR, BRANCH, or URL, this command examines the GitHub pull request for the
current branch.  A PR (a number or URL) or BRANCH names a pull request, as for
`gh pr checks`.  If `gh` finds no pull request for a branch (the given BRANCH or the
current branch), and the clone's GitHub repository (as `gh` resolves it) is a fork, then
this command examines the open pull request of the fork's parent whose head is that
branch of the fork.  For the current branch, that branch of the fork is the one that
`git push` updates, whose name can differ.  For example, in a clone whose only remote
is ME/REPO, a fork of ORG/REPO, it examines the pull request in ORG/REPO whose head is
ME:BRANCH.  If this command finds no pull request for the current branch, then its
warning says whether the branch is on the remote that `git push` pushes the branch to
("origin" if git does not record one), as in 'cannot read the checks of pull request
for the current branch: no pull requests found for branch "feature"; branch feature is
not on remote origin'.  For each failed check of that pull request, this command examines every
failed job of the check's build, workflow, or workflow run, so that the jobs of
one workflow are rerun together.  CircleCI reports one check for a whole workflow, and
GitHub shows the check as pending until every job of the workflow finishes.  So this
command also examines a pending check of a CircleCI workflow that has a failed job.
A URL of an Azure Pipelines build or of one of its jobs names every failed job of the
build.  A URL of a CircleCI job or workflow, or of a GitHub Actions job or workflow run,
names the failed jobs to examine:  the given job, or every failed job of the given
workflow or run.

The supported CI services are Azure Pipelines, CircleCI, and GitHub Actions.  A failed
check from any other service is reported and skipped.

The line that names each build, workflow, or workflow run that this command examines
ends with the commit that the build tested, if the CI service reports it, as in
"GitHub Actions workflow run CI: https://github.com/ORG/REPO/actions/runs/123 (commit
02722dbcd)".  For a build of a pull request, that commit is the pull request's head,
not the merge commit that Azure Pipelines and GitHub Actions build.  When no PR, BRANCH,
or URL is given, so that the builds are those of the current branch's pull request, and
the current directory's HEAD has moved on from that commit, because the commit is a
proper ancestor of HEAD, then the next line says so, and the lines after it list the
newest few commits since then on HEAD's first-parent chain, as in "    99113c713
Reformat", because those commits might already fix the build's failures.  For another
pull request or a URL, HEAD is not on the build's branch, so this lists no commits.

A job's failure is transient if the log of its failed steps contains a message that
TRANSIENT_PATTERNS below lists, such as a message about a network problem, an overloaded
or rate-limited server, or a lost CI runner.  A job's failure is also transient if
Gradle failed only because it did not find some plugins and artifacts and, for each
plugin, Gradle searched for it in the Gradle Plugin Portal and the portal serves it and,
for each artifact, some location where Gradle searched for it serves it or the Gradle
Plugin Portal is the only location that Gradle searched for it, or if javac
failed only because of -Werror and a Checker Framework warning that type-checking was
too slow.  A location serves an artifact if the `gradlew-retry` script of
plume-lib/plume-scripts reported that it does, or if it is in a public repository, such
as Maven Central, and serves the artifact when this command requests it.  Maven
Central's snapshot repository serves a snapshot (an artifact such as
org.plumelib:plume-util:2.1.0-SNAPSHOT) if it serves the snapshot's maven-metadata.xml
file.  A job's failure is also transient if the last run of Maven failed only because it
did not find some artifacts, and each one is in a public repository where Maven did not
find it, and that repository serves it when this command requests it, even if Gradle
then failed only because the process that ran Maven failed, as when a Gradle task runs
`make`, which runs Maven.  If the log shows that
`gradlew-retry` ran Gradle again, then only the output of the last run of Gradle is
examined, except for the reports of `gradlew-retry` about locations that serve
artifacts.  The log of an Azure Pipelines or GitHub Actions job also contains the errors
that the CI service reports for the job, which describe failures, such as a lost runner
or a job that no runner picked up, that leave no log.  The log of a CircleCI job holds
the whole output of each failed step, even an output longer than the 400,000 characters
of it that the CircleCI API gives, if CircleCI serves the whole output when this
command requests it.  Shell trace lines, which start with `+ `, and the scripts that
Azure Pipelines and GitHub Actions echo before running a step, are ignored, because a
script that itself looks for such messages, in order to retry a command, contains them.
Shell comment lines, which a shell echoes under `set -o verbose`, are ignored too,
because a comment can mention such a message, as in `This can avoid "403 rate limit
exceeded" failures.`  A line is taken to be a shell comment
if it starts with `#` followed by whitespace or by the end of the line, so a comment
such as `#Retry on Connection reset` is examined, as are the commands that a shell
echoes under `set -o verbose`.  Two kinds of tool output also start with `#` and are
examined:  the diagnostics that follow a failed test (`not ok`) in TAP output, as from
Bats or Perl's `prove`, and the first lines of a Java virtual machine's fatal error
report, which name the signal that crashed the JVM.  This command ignores a line that
holds only a Java class name, such as `java.net.SocketTimeoutException` in a test's
listing of the classes of the JDK, if the line before it or the line after it also holds
only a Java class name.  Java prints only the class name of a thrown exception that has
no message, but the lines around it, such as the name of the failed test and the
exception's stack trace, are not class names.  This command ignores a line that holds a
Python warning, such as "tempfile.py:484: ResourceWarning: Implicitly cleaning up
<HTTPError 503: 'Service Unavailable'>", which a test of the handling of an HTTP error
can cause.  A warning that Python only prints does not make a program fail, and a
warning that `-W error` or pytest's `filterwarnings = error` turns into an exception
makes every run fail.  A GitHub API response that a script of plume-lib/plume-scripts,
such as `set-ci-org-and-branch`, prints after a warning that the response yields no
answer is ignored.  So are the line before the warning that names the HTTP status, such
as "HTTP 429 (throttled or forbidden)", and the lines that the script prints after that
line, such as advice to authenticate and the messages of `wget`; those lines are ignored
even if no warning about the response follows them.
After such a warning, the script usually finds the answer elsewhere and continues, so a
message in the response, such as "API rate limit exceeded", did not cause a failure.
The ignored lines are examined if the script then reports that it cannot determine the
branch or that it uses the organization of the clone's origin instead, because then the
response can have caused the failure.  An Azure Pipelines job that was abandoned, such
as one whose agent stopped responding, is examined like a failed one.  A CircleCI job
whose status is `infrastructure_fail` is transient.  A GitHub Actions job that ran
longer than its time limit failed transiently if its runner was slow:  if each Gradle
or Maven build that the job completed took at least 2.5 times as long as the same build
in the same job of a recent successful run of the workflow on the repository's default
branch.  The same build is the one that the same step and the same shell command (as
`set -x` prints it) ran; a build that failed, as one that `gradlew-retry` retries, is
not compared.  At least two builds that took a second or more in the successful job must
be compared.  A change that slows one build, as by slowing a tool that the build runs,
does not slow the other builds, such as the build of the tool itself, so it does not
make the runner seem slow.  A change that slows every build does make the runner seem
slow, so this command reruns a hang in such a change.  Examples are a change that
misses a build cache that the successful job hit and a change to the options of the
Java virtual machine of every build, such as `org.gradle.jvmargs`.  A change that slows
every build by a factor of 2.5 is rare and is usually a problem in its own right.

A cancelled job is rerun like a job that failed transiently, whoever cancelled it:  a
user, the CI service (as when a GitHub Actions runner shuts down), or the failure of
another job.  So is a GitHub Actions job that started after another job of its workflow
run was cancelled for a reason other than its time limit (as when a user cancels the run
or a matrix's fail-fast cancels the job), such as a job that runs `if: always()` and
fails because the jobs that it needs were cancelled.  In a workflow run that failed
rather than being cancelled, a job can start after a cancellation for an unrelated
reason, such as waiting for a runner, so such a job is rerun only if its log shows no
failure other than a step's exit status.  There are three exceptions.
First, a job that Azure Pipelines or GitHub Actions cancelled because it ran longer than
its time limit is examined like a failed job, because the hang is usually a problem with
the code, unless it is a GitHub Actions job whose runner was slow, as described above;
so is a cancelled Azure Pipelines job that has a failed task.  Second, the jobs above
are not rerun if another examined job of their build, workflow, or workflow run did not
fail transiently, because the code needs a change anyway.  (A job whose log cannot be
read is not known to have failed transiently or not, nor is a GitHub Actions job that
ran longer than its time limit if this command cannot read the logs and runs that show
whether its runner was slow.)  Third, a GitHub Actions workflow run that its concurrency
group cancelled in favor of a waiting request, as an annotation of a job such as
"Canceling since a higher priority waiting request for CI-8598 exists" shows, is rerun
only if the repository has no newer workflow run for the same branch, so that the
waiting request never became a run and the branch was left with no CI result.  (A run of
another workflow for the same commit is not considered newer.)  The same holds for a
cancelled workflow run if the annotations of one of its cancelled jobs cannot be read,
because its concurrency group might have cancelled it.  A GitHub Actions job whose
annotations cannot be read is not rerun itself, because they would show whether it ran
longer than its time limit.

A failed GitHub Actions job that failed only because other jobs of its workflow run
failed, such as a job that runs `if: always()` and fails if a job that it needs did not
succeed, is not rerun on its own account.  It is rerun when every failed job of its run
is rerun, or when a job that it needs is rerun, because GitHub then reruns the jobs that
need that job.  Unless it has already been run the maximum number of times, it does not
prevent rerunning every failed job.  Such a job is recognized by its log, which shows no
failure other than a step's exit status, and by its start time:  each other failed job
of its run either completed no later than it started, or (as another such job does)
started no earlier than the last of those jobs completed.

For each build (Azure Pipelines), workflow (CircleCI), or workflow run (GitHub
Actions) that has a job to rerun (one that failed transiently or was cancelled), this
command reruns:
 * every failed or cancelled job, if every such job is one to rerun, or
 * otherwise, only the jobs to rerun.  Azure Pipelines reruns only all the failed jobs
   of a stage together, and this command treats a stage's cancelled jobs the same way,
   so it reruns a stage only if every failed or cancelled job of the stage is one to
   rerun, and it reruns only one stage at a time.
   GitHub Actions does not permit a job to be rerun while its workflow run is in
   progress, so this command reruns only one of them; run this command again after
   the workflow run completes.
Rerunning a job also reruns the jobs that depend on it.  A GitHub Actions job that
failed transiently because it started after another job was cancelled failed because the
jobs that it needs were cancelled, and rerunning a job does not rerun the jobs that it
needs, so for such a job this command reruns every failed job of its run, even for a
URL that names only that job; then it examines every failed job, as for the run.  For
a URL that names only a job that failed only because other jobs of its run failed,
this command likewise examines every failed job of the run, and it reruns the jobs
that it would rerun for the run.  If some
failed job of the run has already been run the maximum number of times (see
`--max-attempts`), then this command does not rerun such a job, because rerunning every
failed job would rerun that one too.

Azure Pipelines does not document whether rerunning the failed jobs of a build, or
retrying a stage, reruns its cancelled jobs.  So after it reruns a build or stage that
has a cancelled job, this command reads the build's timeline again, for up to 15
seconds, and reports each cancelled job that Azure Pipelines has not rerun by then.

This command reruns no job of a pull request that is blocked, because `cancel-blocked-ci`
deliberately cancels the CI jobs of a blocked pull request, and it would cancel the
reruns too.  A pull request is blocked if it depends on another open pull request, as
`pr-status` determines it from its config in the directory that holds the working copy
directories:  the current directory if it is not in a git working tree, and otherwise
its closest ancestor that is not in a git working tree.  For example, a pull request
whose description says "Land after #N", where #N is open, is blocked.  To save time,
this command reads only the open pull requests of the pull request's own repository, so
it does not find that a pull request is blocked because it lands with a pull request of
another repository that has an open prerequisite.  This command
still examines and reports the failed and cancelled jobs of a blocked pull request, so
that a caller can learn that some job did not fail transiently and needs a fix (see
`--exit-4-if-not-transient`).  But this command lists no job of a blocked pull request
that was cancelled, nor one that failed because it started after a cancellation, as a
job that checks the results of the jobs that it needs does, because `cancel-blocked-ci`
cancels such jobs and listing them would hide the jobs that need a fix.  Instead, after
the other jobs of the build, workflow, or workflow run, it prints one line that counts
them, such as "  Every failed or cancelled job (25 jobs) was cancelled or started after
a cancellation, as when cancel-blocked-ci cancels the jobs of a blocked pull request."
or "  Each of the 3 other failed or cancelled jobs was cancelled, as when ...".  It
still lists a job that a run's concurrency group cancelled, which `cancel-blocked-ci`
does not do, and a GitHub Actions job that it does not rerun because the job has already
been run the maximum number of times.  This command determines whether a pull request is
blocked only when it would otherwise rerun some job of it, which includes examining a
cancelled job, or when some job of it is not to be rerun for another reason, such as a
job that did not fail transiently, and some check of it, or some job of it that this
command examined, was cancelled, because determining that can take many seconds.  In the
latter case, a caller that fixes the failed jobs can learn from the output that the pull
request is blocked, so that it does not try to fix or rerun the cancelled jobs.  If
`pr-status` cannot determine the blocked pull
requests, as when the running Python is older than 3.11 or the config is invalid, this
command says so and treats the pull request as not blocked.  A URL of a build, workflow,
or job names no pull request, so this command does not ask whether one is blocked.

This command reruns no job of a build, workflow, or workflow run that is still in
progress, because its jobs that have not completed might fail too.  It does examine and
report the failed and cancelled jobs of such a build, workflow, or workflow run that
have completed, so that a caller can learn that some job did not fail transiently
without waiting for the other jobs (see `--exit-4-if-not-transient`).  For such a
build, this command prints a line such as "  It has not finished (its status is
inProgress), so rerun-failed-ci reruns none of its jobs now.", followed by advice to run
this command again after the build finishes.  For a GitHub Actions workflow run, the
parenthetical names the jobs that have not finished, as in "(job all_green is queued)",
because GitHub gives a run the status "queued" while some job of it is queued, even if
every other job of it has finished.  This command
does nothing to a build, workflow, or workflow run that has been rerun since the
failure.  It also does not rerun an Azure Pipelines stage, a CircleCI workflow, or a
GitHub Actions job that has already been run N times, where N is given by
`--max-attempts` (default 3).  The limit keeps this command, when it is run repeatedly,
from rerunning a job forever whose failure resembles a transient one but is not.  A run
whose runner failed, as when no runner picked up the job, does not count toward N,
because such a run says nothing about the job's code.  This command concludes that a
runner failed only if the CI service reports an error that starts with a message such as
"The runner has received a shutdown signal", not if the job's log or some other part of
an error contains the message.  The reason is that a job can print the message, or can
create an error that quotes it (as with an "::error::" command of GitHub Actions), as
when a test fails whose expected output contains it.  If the failure annotations of a
run of a GitHub Actions job cannot be read, then this command does not know whether the
run's runner failed.  Then the run counts toward N, but if this command does not rerun
the job because of the limit, it prints a warning.  Nor does the limit of N apply to a
GitHub Actions job that failed only because other jobs of its workflow run failed or were
cancelled, such as a job that checks the results of the jobs that it needs.  But this
command does not rerun a job, stage, or workflow that has been run 2N times, whatever
made its runs fail, because a job that exhausts its runner's memory can make the runner
fail on every run.  "The maximum number of times" below means whichever limit applies.

When a job that failed transiently has already been run the maximum number of times,
this command does not rerun it, and it also examines the logs of the job's earlier runs,
and it prints why each run of the job failed.  Then it prints one of five conclusions:
 * If this command counts at least two runs and each of them failed transiently in the
   same way, then the failure probably recurs on every run and is not transient.  This
   command counts each run whose outcome it learned, except a run whose runner failed
   (as when the runner was lost or CircleCI reports an infrastructure failure), because
   such a run says nothing about the job's code, and except a run that failed
   transiently but whose failure annotations, which would show whether its runner
   failed, cannot be read.  The runs fail in the same way if the lines that show their
   transient failures are the same except for their digits.  This command then asks an
   AI agent that reads its output to suggest a change to this command that recognizes
   the failure as not transient, so that this command reports such a failure at once
   instead of rerunning the job.  If the failure shows a server's rate limit, as in
   "Received status code 429 from server: Too Many Requests", then the failure is
   probably transient anyway, because a rate limit lasts only for a while.  So is a
   failure to find a snapshot that Maven Central's snapshot repository holds now,
   because somebody might have published the snapshot after the runs.
 * If this command counts at least two runs and each of them failed for a reason that is
   not transient, then the job probably needs a fix if the logs show the same failure,
   except for its digits, in each of those runs.  (The runner of the job's latest run
   failed, so this command does not count that run.)
 * If each of those runs failed for a reason that is not transient, but the logs show
   different failures or do not show why some run failed, then the job might be flaky or
   might need a fix.
 * Otherwise, if this command counts at least two runs, then they did not all fail in the
   same way, so the job is probably flaky.
 * Otherwise, this command counts too few runs to tell.

This command also does not rerun a job that failed transiently, and that has been run
at least twice but not the maximum number of times, if the job's previous run
failed transiently in the same way, because such a failure probably recurs on every run.
This command reports such a job as one that did not fail transiently (see
`--exit-4-if-not-transient`), with a line such as "  build: not transient; its last two
runs failed in the same way", followed by why each of the two runs failed.  The
exceptions, for which this command reruns the job, are a failure that shows a server's
rate limit and a failure to find a snapshot that Maven Central's snapshot repository
holds now.

A failure is due to a service outage if it is transient and SERVICE_OUTAGE_PATTERNS below
lists the message that shows it, such as the web page that Adoptium's API serves while
it is offline.  A rerun would fail the same way until the outage ends, and the service
might ask its clients not to retry.  So if some job that this command examines failed
because of a service outage, this command reruns no job of the same build, workflow, or
workflow run, because the job's siblings probably need the same service.  For such a
job, this command prints a line such as "  build: transient, service outage:
<title>Adoptium API temporarily offline</title>", even without `--verbose`.  The job's
log does not show whether the outage has ended.  After it ends, use `--after-outage`,
with which this command treats a failure that is due to a service outage like any other
transient failure, except that, as for a rate limit, it reruns the job even if the
job's previous run failed in the same way.

With `--dry-run`, this command reports what it would rerun but does not rerun anything.

For each failed or cancelled job that it would rerun if nothing prevented a rerun, this
command prints a line such as "  build: transient" or "  build: cancelled", even if it
does not rerun the job, as when the job has already been run the maximum number of times
or the job's build has not finished.  (For a blocked pull request, one line summarizes
the cancelled jobs, as described above.)  The line for a GitHub Actions job also
says when the job timed out on a slow runner, as in "  build: transient: slow runner",
or failed because it started after a cancellation, as in
"  all_green: transient: started after a job was cancelled".  With `--verbose`, the line
also gives the evidence for the reason, if there is any, such as the line of the job's
log that shows the failure, as in "  build: transient: Connection reset by peer", or the
failure annotation of a job that the run's concurrency group cancelled, as in
"  build: cancelled: Canceling since a higher priority waiting request for CI-8598
exists".

With `--only-if-all-transient`, for each PR, BRANCH, or URL, this command reruns
nothing unless it would rerun every failed or cancelled job that it examines for that
argument.  It first examines every build, workflow, and workflow run of the argument,
and then it makes the reruns, each under the build's name.  It reruns nothing for the
argument, and it prints "Rerunning no job:" and the reason, if one of the following
holds:
 * some job did not fail transiently, including one that ran longer than its time limit
   on a runner that was not slow,
 * some build, workflow, or workflow run failed but no job of it failed, as when its
   configuration is invalid or it is not authorized to run,
 * some build, workflow, or workflow run has an unexpected result, such as an Azure
   Pipelines build whose result is "none",
 * some job, build, workflow, or workflow run could not be examined, as when its log
   cannot be read,
 * some build, workflow, or workflow run that it examines is still in progress,
 * some job that failed transiently has already been run the maximum number of times
   (see `--max-attempts`),
 * some job failed because of a service outage, unless `--after-outage` is given, or
 * some failed check of a pull request is from an unsupported CI service.
A job that is not rerun because a newer run replaces its run, or because its build has
been rerun since the failure, does not prevent the other reruns, nor does a check,
workflow, or workflow run that requires action, such as approval.  If a rerun request
fails, this command makes no further reruns for the argument, but the reruns that it
made before the failure stand.  A caller can use
this option when it will push a fix if any job needs one, because the push starts a new
CI run, which makes a rerun of the other jobs a waste.

With `--stop-if-not-transient`, which requires `--only-if-all-transient`, for each PR,
BRANCH, or URL, this command examines no job after one that did not fail transiently,
and it prints "Examining no more jobs:" and the name of that job.  The jobs that it does
not examine would not be rerun anyway.  A caller that needs to know only whether some
job needs a fix can use this option to get the answer sooner.

This command reads the logs of the failed jobs of a build, workflow, or workflow run in
parallel, and the GitHub Actions workflow runs of a pull request's failed checks too,
making at most MAX_CONCURRENT_REQUESTS requests at once.

The exit status is 1 if some build could not be examined or rerun, and 0 otherwise.  A
build, workflow, or workflow run that is still in progress and could not be fully
examined does not make the exit status 1, because a later invocation examines it again.
With `--exit-3-if-reran`, the exit status is instead 3 if this command reran some job,
even if some other build could not be examined or rerun.  A caller can use it to tell
that some check of a pull request is about to run again, which GitHub might not show
until some time after the rerun.

With `--exit-4-if-not-transient`, the exit status is instead 4 if some job that this
command examined did not fail transiently, including one that ran longer than its time
limit on a runner that was not slow and one of a build, workflow, or workflow run that
is still in progress, even if some other build could not be examined or rerun.  Such a
job is one for which this command prints a line such as "  build: not transient".  If
`--exit-3-if-reran` is also given and this command reran some job, the exit status is 3.
A caller can use this option to tell that some job needs a fix, even if other checks of
the pull request are still running.

If the log of a failed job contains a line that shows that a formatting check failed,
such as Spotless's "The following files had format violations:", then the job did not
fail transiently, even if another line of its log shows a transient failure, because a
rerun would fail the same way.  The job's line includes "; formatting check failed: "
and the first line of the log that shows it, as in "  build: not transient; formatting
check failed: The following files had format violations:".  FORMATTING_RE below matches
such a line.  If instead a pre-commit or prek hook that formats code changed files, the
job's line includes "; formatting check failed: hook HOOK-ID modified files", as in
"hook ruff-format modified files".  A caller can use the suffix to tell that some
failure of the job is a formatting violation, which reformatting the code fixes; the job
can also have failed for other reasons.

Maven Central's snapshot repository deletes a snapshot some time after its publication
(after 90 days, in 2026).  Then each job that needs the snapshot fails, whatever change
it tests, until somebody publishes the snapshot again.  So if the log of a job that did
not fail transiently shows that Gradle did not find a snapshot there, and the repository
still lacks the snapshot (it responds with HTTP status 404) when this command requests
it, then a line after the job's line says so, as in "    Maven Central's snapshot
repository, which deletes old snapshots, does not hold
org.plumelib:plume-util:2.1.0-SNAPSHOT; publish it, then rerun the job".  After somebody
publishes the snapshot, the job's failure is transient, as described above, if Gradle
reported no other failure.  Then this command reruns the job, unless the job has already
been run the maximum number of times.

If the log of a job that did not fail transiently shows that a pre-commit or prek hook
failed, in lines such as "ruff..............Failed" followed by "- hook id: ruff", then
the job's line includes "; failed hooks: " and the id of each hook that failed, each
id once, as in "  prek: not transient; formatting check failed: hook gradle-spotless
modified files; failed hooks: gradle-spotless, shellcheck".  If naming every hook would
exceed 200 characters, the suffix names only as many of the first hooks as fit, followed
by ", and N more".  This suffix follows any "; formatting check failed: " suffix and
precedes the suffixes that are described below.  `gh run view`, from which this command
reads the log of a GitHub Actions job, prints the escape character of a color code in
caret notation, as in "^[[2m- hook id: ruff^[[0m"; this command ignores such color
codes in the lines that show that a hook failed or changed files.

If the log of a failed job contains a line in which a compiler reports an error in a
source file, such as javac's "src/A.java:12: error: cannot find symbol", then the job
did not fail transiently, even if another line of its log shows a transient failure,
because a rerun would fail the same way.  Fixing the code, rather than rerunning the
job, fixes such a failure, and pushing the fix starts a new CI run.  The job's line
includes "; error: " and the first such line of the log, as in "  build: not transient;
error: src/A.java:12: error: cannot find symbol", so that a reader learns what failed
without reading the log.  If the job's line also reports that a formatting check
failed, then "; error: " follows that report.  The suffix omits the directory that holds
the repository's working tree on the CI service's runner, such as
"/home/runner/work/REPO/REPO/" on GitHub Actions, so that the file's name is relative
to the repository.  COMPILER_ERROR_PATTERNS below lists the forms of diagnostic that
this command recognizes, which include those of javac (and of a checker that runs in
javac), gcc, clang, the Kotlin compiler, and Maven's compiler plugin.  A compiler's
warning, such as "src/A.java:12: warning: [deprecation] ...", is not an error.  Nor is
an item of a list in which the Checker Framework's test harness reports an expected
diagnostic that a test did not find, as in "1 expected diagnostic was not found:", nor an
error in a file that autoconf's configure script compiles to probe the compiler, such as
"conftest.c", nor an error in a file in the directory into which Gradle copies the
resources of a project's tests, such as "build/resources/test/minimizer/TestInput.java",
because a test can compile such a file and expect an error.

`ci-lint-diff` (from https://github.com/plume-lib/plume-scripts ) reads a file of
diagnostics, prints only the diagnostics that are on lines that the pull request
changes, and fails if it prints any.  The file, and the output of the command that wrote
the file, can hold diagnostics on unchanged lines, which did not cause the failure.  If
the shell trace (as `set -x` prints it) shows that `ci-lint-diff` printed the line that
follows "; error: ", then the line is followed by "; ci-lint-diff reported it, from the
diagnostics in " and the file that the trace names, as in "  typecheck: not transient;
error: src/A.java:12: error: [nullness:argument] ...; ci-lint-diff reported it, from the
diagnostics in /tmp/warnings-checkNullness.txt".  `ci-lint-diff` printed a line if the
last shell trace line before it shows a run of `ci-lint-diff`, or a run of
`lint-diff.py`, which `ci-lint-diff` runs last, on the same file.  If the log shows no
compiler's error, then a compiler's warning that `ci-lint-diff` printed, such as
"src/A.java:12: warning: [nullness:argument] ...", likewise shows that the job did not
fail transiently, and the warning follows "; error: ".  If `ci-lint-diff` printed other
compiler's errors or warnings from the same file, then " and ", their number, " other
diagnostics", and the numbers of errors and of warnings among them follow "reported it",
as in "; ci-lint-diff reported it and 6 other diagnostics (2 errors, 4 warnings), from
the diagnostics in /tmp/warnings-checkNullness.txt", because a fix of the job must fix
each of them, including each warning.  For each of those other diagnostics, up to 10 of
them, in the order of the log, a line follows that starts with "    other diagnostic
that ci-lint-diff reported: " and names the diagnostic in the same form, as in "    other
diagnostic that ci-lint-diff reported: src/A.java:20: warning: [nullness:argument] ...".
A log can be too long to read whole, as when CircleCI serves only the end of a long
step's output, so these lines save the work of finding the diagnostics in the log.

If the current directory is in a git repository that holds the commit that the job
built, then after the "; error: " suffix (and its "; ci-lint-diff reported it, from the
diagnostics in " suffix, if any) this command writes "; commit ", the first 10
hexadecimal digits of the hash of the commit that last changed the line that the error
names, that commit's subject in parentheses, " last changed line ", and the line number,
as in "  build: not transient; error: src/A.java:12: error: cannot find symbol; commit
d3cf9464bf (Rename foo to bar) last changed line 12".  If that commit added the line,
rather than changing a line that an earlier commit added, then " added line " replaces "
last changed line ", as in "; commit 4f1c2a7e90 (Add a test) added line 12".  If the
error does not name the file by its path relative to the repository's top-level
directory, then " of " and that path follow the line number, as in "; error: A.java:12:
error: [assignment] ...; commit d3cf9464bf (Rename foo to bar) last changed line 12 of
src/A.java".  This command runs `git log -L` on the commit that the job built to learn
which commit last changed the line, and whether it added the line.  The suffix tells a
reader whether the
pull request's own commits caused the error, or another commit did, such as one that
the pull request's branch merged from another branch.  If the error names its file by a
relative name, without a ".." component, of a file in the built commit's tree, that is
the file.  If a crash names its file by an absolute name in the directory into which the
CI service checks out the repository, such as "/home/runner/work/REPO/REPO/src/A.java",
then the file is "src/A.java", and if the tree holds no such file, then the job's line
names no commit.  Otherwise, the file is the one in the tree whose
name is the longest suffix of the error's name that starts after a "/", after the last
".." component if any, and that has at least two components (a directory and a file),
as "src/A.java" for "/checkout/src/A.java", a name that CI_WORKSPACE_RE does not
shorten, or for "../src/A.java".  If the error names its file by a bare name, as in
"A.java:12: error: [assignment] ..." from the Checker Framework's tests of diagnostics,
and the top-level directory of the tree holds no file of that name, then the file is the
one file in the tree, in any directory, that has that name.  The commit that the job
built is the commit that an Azure Pipelines build names ("sourceVersion"), the commit
that a CircleCI job names ("vcs_revision"), or the head commit of a GitHub Actions
workflow run for an event that GITHUB_EVENTS_BUILDING_HEAD lists, such as "push".  A run
for a "pull_request" event builds a merge of the pull request's head into its base,
which a clone rarely holds.  The log of the job's checkout step names the base, and this
command reads the job's whole log to learn it, if the clone holds the head commit.  If
the base has the same file as the merge base of the head and the base has, then the
merge has the same file as the head has, and this command names the commit that last
changed the line of that number in the head commit.  Otherwise, a change to the base can
have moved the line within the file, so that the line of that number in the head commit
differs from the line that the error names, and this command omits the suffix.  It also
omits the suffix if the log names no base, or if the clone does not hold the base or is
shallow.  This command likewise omits the suffix for an Azure Pipelines build of a pull
request, which also builds a merge commit, unless the clone holds that commit.  This
command also omits the suffix if no file of the built commit's tree has the name; if the
error names its file by a bare name that more than one file of the tree has; if the
error names a file in a submodule, or in another repository that a GitHub Actions or
Azure Pipelines job cloned beside its own, as in "/__w/REPO/OTHER-REPO/src/A.java"; if
the job's log shows that the job cloned another repository into an absolute directory
that contains the file, as "/tmp/plume-util" contains "/tmp/plume-util/src/A.java" and
as "/__w/REPO/REPO/jdk" contains "jdk/src/A.java"; if the file has fewer
lines than the line number; or if the clone is shallow and its history ends before the
commit that last changed the line, so that git cannot name that commit.

If this command is examining the checks of a pull request, then it determines whether
the base commit descends from the commit that last changed the line but not from the
commit that the job tested, so that the pull request's own commits do not change the
line.  If it does, then ", which the pull request's base branch holds," follows the
commit's subject, and ", so the pull request does not change that line" follows the line
number, as in "commit 94173a4b03 (Reformat), which the pull request's base branch holds,
last changed line 2499, so the pull request does not change that line".  The base
commit is the commit into which the job merged the pull request, if the job built such a
merge, or else the head commit of the pull request's base branch, as `gh pr view` names
it.  The clone must hold the base commit.

`ci-lint-diff` treats as changed each line near a line that the pull request changes
(within 2 lines, by default), so it can print a diagnostic on a line that the pull
request does not change.  If `ci-lint-diff` printed the error and the base branch holds
the commit that last changed the line, then ", and ci-lint-diff reported the error
because the pull request changes a nearby line" follows, as in "commit 94173a4b03
(Reformat), which the pull request's base branch holds, last changed line 2499, so the
pull request does not change that line, and ci-lint-diff reported the error because the
pull request changes a nearby line".  The base branch might have the same diagnostic, or
a change of the pull request elsewhere might cause it.

If the commit that last changed the line is one of the pull request's own commits, and
its author is not the pull request's author, then ", by ", its author's name, and "
rather than by the pull request's author," follow the subject, as in "commit 2273347509
(Add a test), by Jane Doe rather than by the pull request's author, last changed line
20".  Such a commit is often a reviewer's, such as a new test that the pull request's
changes do not satisfy, so the fix might be a change to the pull request's design rather
than a correction of a mistake.  The pull request's own commits are those that the job's
commit (for a merge that the job built, the head commit) descends from through first
parents and that the base commit does not hold, so they omit the commits that a merge of
the base branch into the pull request's branch brings in.  The pull request's author is
the author of its oldest such commit.  Two authors are the same if their email
addresses, as .mailmap maps them, are equal regardless of case.

A fix of a type-checker's error can be on a line other than the error's own, as when a
commit changes the type of a formal parameter to fix an error at a use of the parameter,
and a later commit can undo the fix.  So, if this command is examining the checks of a
pull request, and the job's error names a file, then after the job's line and any
"    first test failure: " line it prints a line if one of the pull request's own commits
that change the file undid the change of an earlier such commit:  the later commit
removes exactly the lines that the earlier one adds to the file, and adds exactly the
lines that the earlier one removes, next to the same unchanged lines, regardless of line
numbers.  This command disregards a change that contains no letter or digit, such as a
change to a blank line, and a later commit whose change the job's commit does not fully
contain, as when a third commit restored the fix.  The line is
"    commit LATER (SUBJECT) undid the change of commit EARLIER (SUBJECT) to FILE", as in
"    commit b432cc3ef3 (Widen a parameter) undid the change of commit 1738469743 (Fix
Signature Checker errors) to src/A.java".  The pull request's own commits that change
the file are those that the job's commit (for a merge that the job built, the head
commit) descends from through first parents, that the base commit does not hold, and that
are not merges, as `git log --first-parent --no-merges BASE..COMMIT -- FILE` lists them,
in the repository of the current directory.
This command examines the latest UNDONE_CHANGE_COMMITS of them, and names the latest
later commit that undid a change.

If the log of a failed job shows that the Checker Framework crashed, in a line such as
"; The Checker Framework crashed.  Please report the crash." or "; A type system
implementation is buggy.  Please report the crash to the maintainer.", then the job did
not fail transiently, even if a line of its log before the report of the crash shows a
transient failure, because a rerun would crash the same way.  A transient failure after
the report makes the job transient, because that failure can be what failed the job, as
when the Checker Framework's `wpi.sh` prints the log of a project whose checking crashed
and then continues.  The job's line includes "; Checker Framework crashed: " and
the key lines of the first report of a crash in the log, separated by "; ", so that a
reader can usually diagnose the crash without reading the log:  the "Compilation unit:"
line, which names the source file; the "Last visited tree" line, which gives the line
and column of the tree that the Checker Framework visited last, followed by that line of
the source file; the exception; and the first frame of the stack trace in a method of
the Checker Framework.  An example is "  plume_lib_jdk25: not transient; Checker
Framework crashed: Compilation unit: /tmp/plume-util/src/main/java/A.java; Last visited
tree at line 584 column 11: x = f(y); java.lang.ClassCastException: class A cannot be
cast to class B; at
org.checkerframework.dataflow.expression.JavaExpression.fromTree(JavaExpression.java:766)".
This suffix follows any "; error: " suffix and the suffixes that follow it, which are
described above.  If there is no "; error: " suffix, then this suffix is followed by the
"; commit " suffix that is described above, for the line of the last visited tree, as in
"; commit 5e5b1f6314 (Test a nested call) added line 40 of tests/A.java".  A crash on a
line that the pull request added, such as a line of a new test, often comes from the
pull request's own commits, and the commit's message can say that the test fails.

If the log of a job that did not fail transiently shows Gradle's report of why the build
failed, which starts with "* What went wrong:", then the job's line includes "; Gradle
task TASK failed" and the first compiler error message in the report, or if there is
none, the first of the report's details, as in "  typecheck: not transient; Gradle task
:framework:checkInterning failed: /src/CFAbstractStore.java:1220: error:
[interning:not.interned] attempting to use a non-@Interned comparison operand".  If the
report shows no compiler error, but the build's output shows that javac failed because
it issued a warning and the -Werror command-line option was given (as in "error:
warnings found and -Werror specified"), then the first compiler warning in the report
replaces the first of the report's details, as in "  build: not transient; Gradle task
:compileJava failed: /src/A.java:12: warning: [ReferenceEquality] Comparison using
reference equality instead of value equality".  Gradle's report can omit some of the
compiler's diagnostics, such as a warning, so if the compiler's counts of errors and
warnings in the report, such as "2 errors" and "1 warning", exceed the diagnostics that
the line shows, then "; the compiler reported " and the counts follow, as in "; the
compiler reported 2 errors, 1 warning".  Such a count shows a diagnostic that the line
does not, such as a warning that -Werror made an error.  If the report names no task, the suffix
is "; Gradle build failed: " and the report's first line.  This suffix follows
any "; formatting check failed: ", "; error: ", and "; Checker Framework crashed: "
suffixes.
If the log shows that a build failed because Gradle did not find some artifacts, then the
job's line includes, before the suffix about the Gradle task, "; Gradle did not find " and
the artifacts, as in "; Gradle did not find org.plumelib:plume-util:2.1.0-SNAPSHOT".  This
suffix appears even if a later build succeeded, as when a script builds several projects
and fails at its end if some build failed.  However, a later build might be a retry that
found the artifact, whether that build then succeeded or failed for another reason.  So
this command names an artifact that the last build did not report only if at least 2 builds
did not find it.
If the log shows that Gradle rejected a dependency that requires a newer version of Java
than the build targets, then the job's line includes, before the suffix about the Gradle
task, "; Gradle rejected " and the dependency, as in "; Gradle rejected
org.plumelib:plume-util:2.1.0-SNAPSHOT:20261229.201611-2 (requires Java 21, but the build
targets Java 17)".  Such a failure recurs until the dependency or the build changes, so
the job did not fail transiently, even if a line of its log before the end of Gradle's
report of the failure shows a transient failure, as when a download failed and a retry of
the download succeeded.  A transient failure after the report makes the job transient,
because that failure can be what failed the job, as when a script ignores the failure of
the build and then continues.  The log does not show whether a script ignored the failure
of the build, so a job that failed because of a transient failure before the report is
not rerun.
If the log also shows that tests failed, in lines such as "ValueTest > testFoo()
FAILED", then the job's line ends with "; failed tests: " and the distinct failed tests,
at most 10 of them, as in "; failed tests: ValueTest.testFoo,
ValueUncheckedDefaultsTest".  The line names each test as a Gradle test filter (the
argument of `--tests`) names it:  by its class and its method, as in
"ValueTest.testFoo", or by its class alone, as in "ValueUncheckedDefaultsTest", if
Gradle names some failed test of the class by something other than a method name, as for
a parameterized test or for a failure of the class's setup, so that the class alone
selects every test that failed.  A caller can use these suffixes to learn which task
(and which tests) to run to reproduce the failure, and which error to fix first.  If
some test failed, then after the job's line this command prints a line that starts with
"    first test failure: " and names the first test that failed, followed by the first
lines of its failure message, up to its stack trace, as in "    first test failure:
RandoopSystemTest > runJDKTest: java.lang.AssertionError: Expected methods not covered
(given lines adjust goals in src/JDKTest.covgoals):
java7.util7.TreeMap.valEquals(java.lang.Object, java.lang.Object) exclude25".  If the
message is only the name of an exception's class, as for an assertion that has no
message, then the line also gives the location of the first frame of the stack trace in
the test's class, as in "    first test failure: CheckRepMemberClassTest > testTypesMatch:
java.lang.AssertionError at CheckRepMemberClassTest.java:177".  If the message lists
diagnostics, as the Checker Framework's test harness does in "8 unexpected diagnostics
were found:" and "2 expected diagnostics were not found:", and a list names more than one
file, then the line ends with "; " and a summary of the list that names each file (up
to 5 of them) and the number of the list's diagnostics in it, as in "; unexpected
diagnostics in ComparisonCallEffects.java (7), SideEffectsOnlyWholeObjectAlias.java (1)",
because the truncated message can omit every diagnostic in a file other than the first.
If, for some line of a file, one list gives an unexpected diagnostic and another list
gives an expected diagnostic that was not found, then the line also ends with "; " and
both diagnostics, as in "; at A.java:22, expected error [type.argument] but got error
[type.arguments.not.inferred]", for up to 5 such lines of files, because the checker
probably issued the one diagnostic in place of the other, rather than issuing a
diagnostic for correct code.
The Checker Framework's
test harness compiles all the files of a test at once, so an error that javac itself
reports, rather than a checker, can stop the compilation before the checker checks any
file, and then fixing the error can reveal other failures of the test.  So, if the log
shows that the harness found fewer expected diagnostics than the test expects, as in "65
out of 384 expected diagnostics were found.", and that one of the unexpected diagnostics
is an error of javac, whose message the harness puts in brackets, as in "A.java:38:
error: [annotation value not of an allowable type]", rather than a checker's message key,
which contains no space, as in "[assignment]", then a line follows that starts with "
javac error ", as in "    javac error A.java:38: error: [annotation value not of an
allowable type] is not a checker's diagnostic, and only 65 of 384 expected diagnostics
were found; such an error can keep the checker from checking the test's files, so fixing
it can reveal more failures".  A failure of each test
class can have its own cause, so for each other class of which some test failed, up to
3 of them, a line follows that starts with "    first failure of another test class: "
and names the first test of that class that failed, in the same form, as in "    first
failure of another test class: SideEffectsOnlyTest > run[...]: java.lang.AssertionError:
146 out of 146 expected diagnostics were found. 1 unexpected diagnostic was found:
UnrepresentableArgument.java:41: error: [assignment] ...".

A CI configuration can run the same job on several JDKs, and then a failure on only some
of them usually comes from a difference between JDK versions.  So, for a job that did not
fail transiently, if the job's name contains a JDK version, as in "nonSystemTest_jdk8", and
some job of the same build, workflow, or workflow run whose name differs only in that
version succeeded, then this command prints a line that names each such job, as in
"    jobs for other JDKs that succeeded: nonSystemTest_jdk11, nonSystemTest_jdk25".  The
line depends only on the jobs' names and results.  In particular, it does not show that
each of those jobs ran a test that failed, because a log need not name the tests that
passed.

A job can clone other repositories, such as downstream projects or dependencies, and a
new commit in one of them, rather than the change under test, can make the job fail.  So,
if the log of a job that did not fail transiently shows that the job cloned other
repositories, then this command prints a line that starts with "    cloned: " and names
each repository and the commit that the job used, as in "    cloned:
plume-lib/plume-util at 31627429c, typetools/jdk at f5258d178".  It recognizes a clone
by the line in which `git-clone-related` (from https://github.com/plume-lib/git-scripts
) reports that it is about to run `git clone`, or by a shell trace line of `git clone`,
and it learns the commit from the later line in which `git-clone-related` reports the
commit that the clone's directory is at.  If the log shows no such later line, then the
line names the repository's branch instead of its commit, as in "typetools/jdk (branch
master)".  `git-clone-related` clones the branch that has the same name as the pull
request's branch, if there is one, and such a branch can lag behind the upstream
repository's default branch.  If a clone lacks commits of that default branch, then a
line says so, as in "    mernst/jdk at 6ddee177d lacks 2 commits of typetools/jdk's
default branch, master".  This command learns the upstream repository from the line in
which `git-clone-related` reports it; if the log shows no such line, as when the job used
an old version of `git-clone-related`, then this command does not compare the clone.  If
the file that the job's error names, or the compilation unit of a crash if there is no
error, is in the directory of one of those clones, as an absolute file name such as
"/tmp/plume-util/src/A.java" is in a clone into "/tmp/plume-util", then a line says so, as
in "    error is in a file of plume-lib/plume-util at 31627429c, which the job cloned".
For a GitHub Actions job,
this command reads the job's whole log; for an Azure Pipelines or CircleCI job, it reads
only the log of the job's failed steps.

The code on the default branch can be broken, and then a job fails for every pull
request.  So, for a job that did not fail transiently and that built a GitHub
repository, a line gives the result of the latest job of the same name on the
repository's default branch, among the latest DEFAULT_BRANCH_RUNS completed builds of
the same pipeline (for Azure Pipelines), the latest DEFAULT_BRANCH_RUNS pipelines (for
CircleCI), or the latest DEFAULT_BRANCH_RUNS completed runs of the same workflow (for
GitHub Actions) there.  A build or run that was cancelled before the job finished does not
count toward that number, nor does a CircleCI pipeline in which the job did not finish for
any reason, such as the failure of a job that it requires.  The reason is that a burst of
commits to the default branch can cancel many consecutive builds, pipelines, or runs.  But
this command searches at most the latest DEFAULT_BRANCH_SEARCHED_RUNS, including those that
do not count.  The line ignores a job that failed transiently.  If the job
succeeded there, the line is like "    on master, the latest systemTest_jdk25 succeeded
(commit 6acf662bd, 2026-12-19)".  If the job failed there, this command compares the two
failures, as for the note "; same failure as JOB in BUILD" below, but ignoring line
numbers, because the two jobs built different commits.  The line says "failed the same
way", "failed in a different way", or, if the two failures look the same but this
command extracted no specific cause (such as a compiler's error, a failed test, or an
artifact that Gradle did not find) from the logs, "failed, possibly in the same way", as
in "    on master, the latest systemTest_jdk25 failed the same way (commit 6acf662bd,
2026-12-19)".  The line says just "failed" if the log of the job there cannot be read.
A job that failed the same way on the default branch does not show that the change under
test is correct:  the comparison covers only what this command extracts from each log,
such as the first compiler's error, so the change can cause another failure of the job;
and if the change has landed, then the build of the default branch can contain it.  The
default branch might have been fixed after CI tested the change.  So if the job
succeeded there, but the latest failure among those builds, pipelines, or runs was the
same, the line ends with that failure, as in "    on master, the latest systemTest_jdk25
succeeded (commit 6b49d9dd6, 2026-12-22), but it failed the same way at commit 6acf662bd
(2026-12-19)".

A pull request can lack recent commits of the default branch, so the latest results there
do not tell whether the pull request started from a broken commit.  So, for the same
jobs, another line gives the result of the job of the same name at the newest commit of
the default branch that the tested commit contains, as in "    on master, systemTest_jdk25
failed the same way at commit 6acf662bd (2026-12-19), the newest commit of master that
the tested commit contains".  If that job failed the same way but the latest one
succeeded, then merging the default branch into the pull request probably fixes the
failure.  If that job succeeded, then the pull request's own changes probably cause the
failure.  This command prints no such line if the line about the latest job names that
commit, if the tested commit is itself on the default branch, or if the job did not
succeed or fail at that commit in any of the latest DEFAULT_BRANCH_SEARCHED_RUNS builds,
pipelines, or runs of the default branch.  A GitHub Actions run for a "pull_request"
event tests a merge of the pull request's head into its base, so that commit is the base
that the job's log names; this command prints no such line if the log names no base or if
the base is not on the default branch.

A job of a finished CircleCI workflow does not run if a job that it requires failed or
was cancelled, so the job does not test a fix of the failed jobs.  For each set of
failed or cancelled jobs that such jobs require, directly or through other jobs that did
not run, this command prints a line "  Not run, because JOBS did not succeed: " followed
by the names of the jobs that did not run, as in "  Not run, because systemTest-jdk25
did not succeed: systemTest-jdk11, systemTest-jdk17", or "  Not run: " and their names
if they require no failed or cancelled job.  It prints no such line for a URL of a
CircleCI job, nor when it reruns the workflow from its failed jobs, which also runs the
jobs that did not run.  A job that did not run can already fail on the default branch,
and then it can fail even after a correct fix of the failed jobs.  So, if the project's
repository is on GitHub, then after those lines, a line follows for each job that did not
run and whose latest result on the default branch is a failure, among the latest
DEFAULT_BRANCH_RUNS pipelines there, as in "    on master, the latest plume_lib_jdk25
failed (commit a9d4aec2b, 2026-12-23); error: src/A.java:12: error: cannot find symbol".
As above, a pipeline in which the job did not finish does not count, and this ignores a job
that failed transiently.

Likewise, a job that did not run can already fail on the tested branch, and then a fix of
the failed jobs reveals its failure.  So, a line also follows for each job that did not run
but whose latest result in the earlier pipelines of the same branch, among the latest
TESTED_BRANCH_SEARCHED_PIPELINES pipelines there, is a failure, as in "    plume_lib_jdk25 failed
in an earlier pipeline (commit f123fec00, 2026-12-22); error: src/A.java:512: error: cannot
find symbol".  A later commit might have fixed the failure.  This too ignores a job that
failed transiently.  If the latest result is instead a success, then the job is named in a
line such as "    succeeded in an earlier pipeline (commit 84328a565, 2025-12-18):
systemTest-jdk11, systemTest-jdk17", which names every such job whose latest result is for
the same commit.  Those jobs might not have tested any later commit, so a later commit can
make them fail.  If a workflow of a pipeline was rerun, this reads only the latest
workflow of an earlier pipeline, and no earlier workflow of the pipeline being examined.

A repository can run the same jobs on several CI services, such as GitHub Actions and
CircleCI, and a change that breaks the code makes the job of the same name fail on each.
So, if a job that did not fail transiently has the same name as a job of another build,
workflow, or workflow run for the same commit, and this command already reported that
the other job did not fail transiently, then the job's line ends with a note about the
other job.  The note is "; same failure as JOB in BUILD", as in
"  plume_lib_jdk25: not transient; error: src/A.java:12: error: cannot find symbol;
same failure as plume_lib_jdk25 in GitHub Actions workflow run CI", if the two jobs
failed the same way:  each job's line, apart from the "; commit " suffix and the note,
is the same, as are the lines that name the first test failures and that follow each
job's line, if any.  As an exception, if Gradle rejected a dependency in each job (see
"; Gradle rejected " above), then the two lines can differ in the order of the rejected
dependencies, in the timestamp of a snapshot, such as ":20261229.201611-2", and in a
"; Gradle task " suffix that says that Gradle could not resolve a task's dependencies:
when several projects use a dependency, Gradle can name any of their tasks first.  A
reader then needs to read the log of only one of the jobs.
If each job's line is just "  JOB: not transient" (or "  JOB: timed out, not
transient"), then this command extracted no error from either log, so it cannot tell
whether the jobs failed the same way, and the note is "; JOB in BUILD also failed,
possibly in the same way".  If the two lines differ otherwise, then the job's line has
no note.  BUILD is the line that names the other build, workflow, or workflow run,
without its URL, as in "GitHub Actions workflow run CI", or with its URL if the job's
own build has the same name, as when a GitHub Actions workflow runs on both push and
pull_request.  The note names only the first
such job that this command reported.  It does not affect which jobs this command reruns.

One rejected dependency can make every job that compiles the code fail.  So, for each
dependency that Gradle rejected in at least 2 jobs of any names that did not fail
transiently, the last lines of the output include a line such as "In 18 jobs, Gradle
rejected org.plumelib:plume-util:2.1.0-SNAPSHOT, which requires Java 21".  The line omits
the timestamp of a snapshot and the Java version that the build targets, because each can
differ among the jobs.  The line does not say that the dependency is the only reason that
each job failed.

One mistake can make jobs of different names fail in different files, as when a change to a
type-checker makes it issue the same false positive warning in several projects.  So, if jobs
of two or more names that tested the same commit did not fail transiently, and the first
compiler's errors in their logs have the same message, then a line at the end of the output
names the jobs, as in "These jobs report the same error message, possibly for the same
reason: daikon_part2_jdk25, guava_part1_jdk25, plume_lib_jdk25; error:
[value:assignment] incompatible types in assignment."  The comparison ignores the file and
the position of each error.  For an error that the Checker Framework reports, a list of
checker names, as in "[[fbc, nullness, allcheckers]:argument]", matches any one of the names,
as in "[nullness:argument]".  Two unrelated errors can have the same message, such as
"cannot find symbol".

If the first failed test of a job, or the first failed test of another test class, is a
test that the pull request added, then a line follows the "    first test failure: " or
"    first failure of another test class: " line that names the commit of the pull
request that added the test, as in "    ValueTest.testFoo was added by commit 28a43d2b9
(Test a misnamed class), which the base branch does not hold".  The test then fails
because of the pull request's own commits, not because of a commit that a merge brought
in from the base branch.  If that commit is the one that the job built, then the line
ends with "; the job tested that commit, so no CI run of an earlier commit ran the
test":  the test might never have passed.  This command finds the commit with git, in
the repository of the current directory, only for a test whose method it can find
declared in a Java file named for the test's class.
If the pull request did not add the test, but the failure message names an input file that
the pull request added, as in "File: SimpleFileObject[/checkout/checker/tests/nullness/A.java]"
from a crash of the Checker Framework, then the line names the commit that added the file,
as in "    checker/tests/nullness/A.java was added by commit 28a43d2b9 (Test a crash), which
the base branch does not hold".  If that commit is the one that the job built, then the line
ends with "; the job tested that commit, so no CI run of an earlier commit used the file".

A job can fail at a commit after it was skipped or cancelled at several earlier commits,
as when another job that it needs failed there, so the commit before the failed one is
not necessarily where the job last succeeded.  So, for a GitHub Actions job that did
not fail transiently, this command prints, after the job's line and any "    first test
failure: " line, a line that names the latest earlier commit of the same branch at which
a job of the same name succeeded, as in "    last succeeded at commit 2b7f55687 (5
tested commits earlier; skipped or cancelled at the 4 tested commits since)".  A reader
can then look at the changes since that commit.  The tested commits that this line
counts are the commits that runs of the same workflow tested, not every commit of the
branch:  a push of several commits starts one run, of its last commit.  After a
force-push, a tested commit need not be an ancestor of the failed one.  The branch is
the run's head branch in the run's head repository.  This command searches only the
LAST_SUCCESS_RUNS latest runs of the workflow for the branch that were created before
the run and that tested another commit, among the runs of the workflow for a branch of
that name in any repository that the first LAST_SUCCESS_PAGES requests return, and it
reads the jobs of each run until it finds the success.  If the job did not have the same
outcome at each commit since, then the line says at how many commits it had each, as in
"    last succeeded at commit 2b7f55687 (5 tested commits earlier; failed at 2, still
running at 1, and skipped or cancelled at 1 of the 4 tested commits since; first failed
after that at commit 8d0c2e1a4)".  The outcome at a commit is "failed" if the job failed
and did not succeed in some run of the commit; otherwise "still running" if some run of
the commit has not completed; otherwise "skipped or cancelled" if some run skipped or
cancelled the job; and otherwise "not run", if no run of the commit has a job of that
name.  A job that succeeded or failed counts even if its run has not completed.  If the
job succeeded in none of those runs, the line is "    no success in the N most recent
earlier runs of the branch", where N is the number of runs searched.  If the workflow
has no such run, or if the run has no head branch or does not identify its head
repository, there is no line.  If the pull request's own commit that last changed the
line of the job's error or crash (see " last changed line " above) is newer than the
commit at which the job last succeeded, and no run of the workflow for the branch tested
that commit, then "; commit HASH, which added line N, is not among the tested commits, and
the job last succeeded without it, so that commit of the pull request, rather than a
merged commit, likely caused the error" follows, as in "    last succeeded at commit
b966192f4 (5 tested commits earlier; skipped or cancelled at 2 and not run at 2 of the 4
tested commits since); commit 52cd104ef8, which added line 281, is not among the tested
commits, and the job last succeeded without it, so that commit of the pull request,
rather than a merged commit, likely caused the error".  If the error is a Checker
Framework diagnostic about a method that overrides another method incorrectly, such as
"override.param", and commits that merges brought in after the last success, and no
later than the first failure after it, changed the declaration of the overridden method,
then the text, if any, instead ends with "so that commit of the pull request likely
contributed to the error", and text that names those commits follows, as in "; merged
commit b0033de4f5 (Tolerate a missing tree) changed the overridden method
CFAbstractTransfer.processPostconditions after that success, so it might have
contributed to the error".  This command finds the overridden method only if it is in
the repository of the current directory.  This command does not print such a line for an
Azure Pipelines or CircleCI job.

A job can fail at a merge commit, as after a pull request's branch merges another
pull request's branch, even though it succeeded at each branch's head:  the merged
changes can interact.  So, for a GitHub Actions job that did not fail transiently, if
the commit that the run tested is a merge, as git finds in the repository of the current
directory, this command prints a line after the "    last succeeded" line, if any, that
gives the job's outcome at each parent of the merge, as in "    the tested commit
8a51f5a23 is a merge; the job has no result at its first parent 5045bb8e4 and succeeded
at its merged parent 4a27e3efb".  The outcome at a parent comes from the runs of the
same workflow that tested the parent, in the repository of the run, as for the line
above:  "succeeded", "failed", "is still running", "was skipped or cancelled", or "has
no result".  The last includes a job that ran only for an event such as "pull_request",
whose run can test a commit other than the parent.  If the job succeeded at each parent,
and it did not succeed at the tested commit in another run of the workflow, then ", so
the merge, rather than either parent's changes alone, likely caused the failure" follows.
There is no such line if the job succeeded at no parent.  This command does not print
such a line for an Azure Pipelines or CircleCI job.

When a job fails after a branch merges another branch, such as the default branch, a reader
might suspect the merge, even if the job already failed before the merge.  So, for a GitHub
Actions job that did not fail transiently, this command prints a line such as "    the job
failed the same way at commit a502fb4dd, before merge commit 2eee482c8, so that merge likely
did not cause the failure" if the job's latest result from before the merge is a failure
with the same specific cause, ignoring line numbers, and the job has not succeeded on the
branch since then.  The merge is the latest one that git, in the repository of the current
directory, finds by following first parents from the run's head commit.  The earlier results
are those of the runs that the "    last succeeded" line searches.  If the earlier job's run
was for a "pull_request" event, the job tested a merge of the head into a base commit, which
can contain commits that the later merge also brought in, and one of those commits might
have caused both failures.  So, if the branch did not contain that base commit before the
later merge, the line is instead such as "    the job failed the same way at commit
a502fb4dd, tested merged into daa011ad8, before merge commit 2eee482c8, so the commits after
daa011ad8 that the merge brought in likely did not cause the failure".  The line omits the
text that starts at ", so" if the merge brought in no commit after the base commit, or if
the base commit is unknown, as when the earlier job's log does not name it.  This command
does not print such a line for an Azure Pipelines or CircleCI job.

A GitHub Actions run for a "pull_request" event tests a merge of the pull request's head
into its base branch, but the line that names the run names only the head.  So the merge
can contain a commit of the base branch that the head lacks, such as one that changes a
diagnostic that a test of the pull request expects, and then a job of the same name that
tests the head itself, as on CircleCI, can fail differently or succeed.  So, for each job
of such a run that did not fail transiently, this command prints a line that names both
commits, as in "    the job tested a merge of 6e832058b into 44657ecb1, a base commit that
6e832058b does not contain".  The line omits ", a base commit that 6e832058b does not
contain" if git, in the repository of the current directory, cannot tell.  There is no
such line if the head contains the base commit, because then the merge has the same files
as the head, or if the job's log does not name the base commit.  This command does not
print such a line for an Azure Pipelines build, which also tests a merge, or for a
CircleCI job.

With `--exit-5-if-blocked`, the exit status is instead 5 if this command did not rerun
some failed or cancelled job because its pull request is blocked, unless the exit status
is 3 or 4 because of the options above, or unless this command could not examine some
failed or cancelled check, as when the check is from an unsupported CI service, the log
of one of its jobs cannot be read, or its build, workflow, or workflow run failed but no
job of it failed (for example, because its configuration is invalid) or has an
unexpected result.  A rerun request that failed does not prevent status 5, because this
command had already examined the job.  With `--only-if-all-transient`, this command
withholds a job because its pull request is blocked only if it would otherwise rerun
every failed or cancelled job that it examines for the pull request, so any reason that
that option lists for rerunning no job, such as a job that did not fail transiently,
prevents status 5, even without `--exit-4-if-not-transient`.  A caller can use it to
tell that the pull request's failed and cancelled jobs are not to be fixed or rerun
until its prerequisites land.

With `--exit-6-if-no-pr`, the exit status is instead 6 if this command found no pull
request for some BRANCH, or for the current branch when no PR, BRANCH, or URL is given,
not even one in the parent of a fork, unless the exit status is 3, 4, or 5 because of
the options above.  A caller can use it to tell that there is no CI to examine, as for a
branch that has not been pushed.

With `--exit-7-if-outage`, the exit status is instead 7 if this command did not rerun
some job because of a service outage, unless the exit status is 3, 4, 5, or 6 because of
the options above, or unless this command could not examine some failed or cancelled
check, as for `--exit-5-if-blocked`.  A caller can use it to tell that the job needs no
fix, and that a rerun must wait until the outage ends.

With `--exit-8-if-default-branch-fails`, the exit status is instead 8, even with
`--exit-4-if-not-transient`, if some job did not fail transiently, and for each such
job, the latest job of the same name on the repository's default branch "failed the same
way", as described above, rather than "failed, possibly in the same way", and this
command does not say that the job of the same name succeeded at the newest commit of the
default branch that the tested commit contains.  A job that has already been run the
maximum number of times counts as one that did not fail transiently, and that did not
fail the same way on the default branch, if this command concludes that its failure
"probably recurs on every run and is not transient" or that each counted run of the job
"failed for a reason that is not transient".  The exit status is not 8 if it is 3
because of the option above, or if this command could not examine some failed or
cancelled check, as for `--exit-5-if-blocked`.  A caller can use it to tell that the
change under test probably causes none of the failures so far.
Like status 4, status 8 is about only the jobs that have finished:  if a build,
workflow, or workflow run is still in progress, then another job of it can fail later
because of the change under test.  This option cannot be used with
`--stop-if-not-transient`, with which this command does not examine every job.

With `--exit-9-if-only-runners-failed`, the exit status is instead 9 if the runner of
the latest run of some job failed, as when no runner picked up the job, and no job
failed for another reason, unless the exit status is 3, 4, 5, 6, 7, or 8 because of the
options above, or unless this command could not examine some failed or cancelled check,
as for `--exit-5-if-blocked`.  A job that was cancelled, that did not run, or that
failed only because other jobs of its workflow run failed or were cancelled does not
prevent status 9.  A job that a service outage made fail does, and so does a job that
has already been run the maximum number of times if this command concludes that its
failure "probably recurs on every run and is not transient" or that each counted run of
the job "failed for a reason that is not transient".  A caller can use this
option to tell that the latest run of each job that has finished shows no problem to
fix, even though this command did not rerun the jobs, as when some job has already been
run the maximum number of times or the CI service refused a rerun request.  The exit
status can be 9 even if an earlier run of a job failed for a reason that is not
transient, unless this command concludes that each counted run did.
Like status 4, status 9 is about only the jobs that have finished.

With `--failed-steps-file FILE`, this command writes to FILE, as JSON, the failed steps
of each job that did not fail transiently (each job that `--exit-4-if-not-transient`
counts), and the script that each step ran, so that a caller can run the scripts on
another commit to learn whether the failures recur.  FILE holds a list with one object
for each failed step, such as {"job": "build", "url":
"https://github.com/ORG/REPO/actions/runs/123/job/456", "step": "Run ./gradlew build",
"shell": "/usr/bin/bash -e {0}", "script": "./gradlew build", "timed_out": false,
"last_lines": null}.  "url" is the URL of the job's web page, which distinguishes jobs
of the same name in different builds.  "shell" is the command that runs the script, in
which "{0}" stands for a file that holds the script.  "shell" and "script" are null if
the step ran no script, as a GitHub Actions step that runs an action does; if the log
does not show the script, as for an Azure Pipelines task that is not a script or a
script on Windows; or if "timed_out" is true.  "timed_out" is true if the step, or its
job, ran longer than its time limit, because the script would probably hang again; then
"step" is null unless the CI service says which step ran too long, as CircleCI does.  A
job whose log shows no failed step has one object, whose "step", "shell", and "script"
are null and whose "timed_out" is false.  "last_lines" is null unless "timed_out" is
true and some output of the step that the CI service stopped is known; then it is a list
of the last nonblank lines of that step's output, at most 5 of them, such as
["SIGHUP received.", "Redirecting output to 'wget-log'."], which show what the step was
doing when it hung.  This command finds the scripts that GitHub Actions and Azure
Pipelines echo in the job's log before running a step, and it asks CircleCI for the
scripts of the failed steps.  A script can depend on the CI service's environment, such
as an environment variable or a file that an earlier step made, so it can fail on
another machine even where the job's failure does not recur.  This command removes FILE
when it starts, and it writes FILE only after it examines every PR, BRANCH, or URL, so
FILE does not exist if this command stops early because of an error.
`--stop-if-not-transient` stops the examination of the jobs of a PR, BRANCH, or URL at
the first job that did not fail transiently, so then FILE holds, for each PR, BRANCH, or
URL, only the failed steps of that job.  If FILE cannot be removed or written, this
command exits with status 1.

With `--classify`, this command reruns nothing and contacts no server other than the
public repositories, such as Maven Central, where Gradle or Maven searched for an
artifact that it did not find.  It reads each LOG-FILE (or standard input), and for each
one that shows a transient failure, it prints the line that shows it.  For each one that
shows no transient failure but shows that a formatting check failed, that a pre-commit
or prek hook failed, that a compiler reported an error, that `ci-lint-diff` printed a
compiler's warning, that the Checker Framework crashed, that a Gradle build failed, or
that Maven Central's snapshot repository lacks a snapshot, it prints "not transient" and
the suffixes "; formatting check failed: ", "; failed hooks: ", "; error: ",
"; ci-lint-diff reported it, from the diagnostics in ", "; Checker Framework crashed: ",
"; Gradle task " (or "; Gradle build failed: "), and "; failed tests: " that are described
above, as in "not transient; error: src/A.java:12: error: cannot find symbol", followed
by the lines that name the missing snapshots and the first test failures, which are
described above.  It does not recognize a run that its concurrency group cancelled,
because that requires asking GitHub about newer runs.  It omits the "; commit " suffix,
because a log file does not show which commit its job built.  The exit status is 0 if
every LOG-FILE shows a transient failure, and 1 otherwise.

This command requires `gh` 2.97.0 or later, authenticated to GitHub.  Rerunning an
Azure Pipelines build or a CircleCI job requires credentials, as described in
`ci_build.py`.  The Azure DevOps token needs the "Build (Read & execute)" scope.
Reading the logs of a public project's jobs does not require credentials.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import datetime as dt
import enum
import functools
import io
import itertools
import json
import operator
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import ci_build
import request_util

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Hashable, Iterable, Iterator

PROGRAM = Path(sys.argv[0]).name
# The most unfinished jobs that the line about a GitHub Actions workflow run that is still
# in progress names.
MAX_UNFINISHED_JOBS = 3

# The most requests, such as `gh` commands, that this program makes at once.  GitHub's
# secondary rate limit allows at most 100 concurrent requests.
MAX_CONCURRENT_REQUESTS = 8

# The `normalize-log` command, which is in the same directory as this script.
NORMALIZE_LOG = Path(__file__).resolve().parent / "normalize-log"

# The number of hexadecimal digits to which output abbreviates a commit's SHA, as in
# "02722dbcd".
SHORT_SHA_LENGTH = 9

# The most commits that the lines about a HEAD that has moved on from a build's commit
# list.
MAX_COMMITS_SINCE = 5

# Matches a commit's full or abbreviated SHA, such as "02722dbcd".
SHA_RE = re.compile(r"[0-9a-f]{7,64}")

# Regular expressions, each of which matches the start of an error by which a CI service
# reports that a job's runner failed:  the runner was lost, stopped responding, or never
# picked up the job.  Such a failure is transient, and it says nothing about the job's
# code, even if it recurs.  They are matched without regard to case.  Each starts with the
# first word of the error, so that RUNNER_FAILURE_RE.match does not match an error that
# quotes the message, such as "AssertionError: 'The runner has received a shutdown
# signal.' != ''".
RUNNER_FAILURE_PATTERNS = [
    # A runner that was lost or stopped responding.
    r"We stopped hearing from agent",
    r"The job was abandoned because (the )?agent did not renew the lock",
    r"The runner has received a shutdown signal",
    # An example is "The hosted runner: GitHub Actions 18 lost communication with the server."
    r"The (self-)?hosted runner(: .+)? lost communication with the server",
    # A GitHub-hosted runner that never picked up the job.  A job that waited for a runner
    # until it timed out ("while awaiting a runner") is not transient, because the usual
    # cause is a `runs-on` label that matches no runner or a self-hosted runner that is
    # offline.
    r"The job was not acquired by Runner of type hosted",
]

# Regular expressions, each of which matches a line of a log that shows that a service
# that the job needs is out of service for an extended time, so that a rerun would fail
# too until the outage ends.  They are matched without regard to case.
SERVICE_OUTAGE_PATTERNS = [
    # The title of the web page that Adoptium's API, from which `actions/setup-java`
    # learns the URL of a Temurin JDK, serves with status 403 while it is offline.  The
    # page asks its clients to pause automatic retries.  `actions/setup-java` also prints
    # "HTTP 403: Permission denied or access restricted.", but that line does not show an
    # outage, because status 403 has other causes, such as wrong credentials.
    r"<title>Adoptium API temporarily offline</title>",
]
# Matches a line of a log that shows a service outage.
SERVICE_OUTAGE_RE = re.compile("|".join(f"(?:{p})" for p in SERVICE_OUTAGE_PATTERNS), re.IGNORECASE)

# Regular expressions, each of which matches a line of a log that shows a transient
# failure.  They are matched without regard to case.
TRANSIENT_PATTERNS = [
    *request_util.TRANSIENT_NETWORK_PATTERNS,
    *RUNNER_FAILURE_PATTERNS,
    *SERVICE_OUTAGE_PATTERNS,
    # A Java virtual machine that crashed with a segmentation fault, as the JVM reports it
    # in a line such as "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00, pid=10859, tid=...".
    # A rerun often avoids such a crash.  The pattern does not check where the crash
    # happened, so it also matches a crash that recurs on every run, such as one in the
    # project's own native (JNI) code or one from a JIT-compiler bug that the same code
    # always triggers.  Only `--max-attempts` limits the reruns of such a crash.
    r"#\s+SIGSEGV \(0xb\) at pc=",
    # An artifact that Maven Central refused to serve, as Maven reports it in a line such
    # as "Could not transfer artifact org.apache.felix:maven-bundle-plugin:pom:5.1.8
    # from/to central (https://repo.maven.apache.org/maven2): HTTP Status: 403" or, in
    # some versions of Maven, "...: status code: 403, reason phrase: Forbidden (403)".
    # Maven Central sometimes responds with status 403 (Forbidden) to a request for a file
    # that it holds; for a file that it does not hold, it responds with status 404.  Maven
    # Central also responds with status 403 to a client that it blocks, such as one from a
    # blocked IP address; that failure recurs on every run, and only `--max-attempts`
    # limits its reruns.  Status 403 from another repository is not transient (neither
    # this pattern nor any other matches it), because the usual cause is missing or wrong
    # credentials.  A failure to transfer metadata, such as "Could not transfer metadata
    # /.meta/prefixes.txt", is not matched, because Maven reports it only as a warning.
    (
        r"Could not transfer artifact .* \(https://repo1?\.maven(\.apache)?\.org/maven2/?\):"
        r" (HTTP Status|status code): 403\b"
    ),
    # The line in which `set-ci-org-and-branch` of plume-lib/plume-scripts reports that a
    # GitHub API request that it needed failed transiently, as in "set-ci-org-and-branch:
    # the request may succeed if it is made again later."  It follows the line in which
    # the script reports that it cannot determine the branch.  The pattern is anchored,
    # so that it does not match the script's own text, which a shell echoes under `set -o
    # verbose`, as in `echo "${SCRIPT_NAME}: the request may succeed ..." >&2`.
    r"^\s*[\w.-]+: the request may succeed if it is made again later\.$",
]
# Matches a line of a log that shows a transient failure.
TRANSIENT_RE = re.compile("|".join(f"(?:{p})" for p in TRANSIENT_PATTERNS), re.IGNORECASE)

# Regular expressions, each of which matches a line of a log that shows that a server
# refused a request because the client exceeded the server's rate limit, as in "Could not
# GET 'https://repo.maven.apache.org/maven2/...pom'. Received status code 429 from server:
# Too Many Requests".  Such a failure often recurs on the next run, because a rate limit
# lasts for minutes, but it is transient.  They are matched without regard to case.
RATE_LIMIT_PATTERNS = [
    r"(status|response) code:? 429([^0-9]|$)",
    r"HTTP[/0-9.]*( error| status)?:? 429([^0-9]|$)",
    r"The requested URL returned error: 429([^0-9]|$)",
    r"Too Many Requests",
    r"toomanyrequests",
    r"rate limit (exceeded|reached)",
    r"exceeded (a |the )?(secondary )?rate limit",
]
# Matches a line of a log that shows that a server refused a request because of its rate
# limit.
RATE_LIMIT_RE = re.compile("|".join(f"(?:{p})" for p in RATE_LIMIT_PATTERNS), re.IGNORECASE)

# Each matches a message that a formatter prints when a CI job that checks the formatting
# of the code finds code that the formatter would change.
FORMATTING_PATTERNS = [
    # Spotless, under Gradle or Maven, as in "The following files had format violations:".
    r"\bhad format violations\b",
    # Ruff and Black, as in "Would reformat: src/a.py" and "would reformat src/a.py".
    r"\bwould reformat\b",
    r"\b\d+ files? would be reformatted\b",
    # Prettier, as in "[warn] Code style issues found in 2 files. Run Prettier with
    # --write to fix."
    r"\bCode style issues found\b",
    # clang-format with `--dry-run -Werror`, as in "a.c:3:5: error: code should be
    # clang-formatted [-Wclang-format-violations]".
    r"\[-Wclang-format-violations\]",
]
FORMATTING_RE = re.compile("|".join(f"(?:{p})" for p in FORMATTING_PATTERNS), re.IGNORECASE)

# Matches the line in which pre-commit or prek reports that a hook changed files:
# "- files were modified by this hook".  A hook that is not a formatter, such as
# `ruff --fix` or `end-of-file-fixer`, can change files too.
HOOK_MODIFIED_FILES_RE = re.compile(r"\s*- files were modified by this hook\s*$")
# Matches the line in which pre-commit or prek names a hook that formats code, such as
# "- hook id: ruff-format", "- hook id: gofmt", "- hook id: gradle-spotless", or
# "- hook id: black".  Group 1 is the hook's id.  pre-commit prints that line before
# HOOK_MODIFIED_FILES_RE's line.
FORMATTER_HOOK_RE = re.compile(
    r"\s*- hook id: (\S*(?:format|fmt|spotless)\S*|autopep8|black|isort|prettier|yapf)\s*$"
)
# Matches the line in which pre-commit or prek names a hook, as in "- hook id: ruff".
# Group 1 is the hook's id, as in "ruff".
HOOK_ID_RE = re.compile(r"\s*- hook id: (\S+)")
# Matches the line in which pre-commit or prek reports that a hook failed, as in
# "ruff..............Failed".  The line that HOOK_ID_RE matches follows it.
HOOK_FAILED_RE = re.compile(r"\.Failed\s*$")
# Matches a color code (an SGR control sequence) in caret notation, as `gh run view`
# prints it, such as "^[[2m" or "^[[31;7m".  `gh` prints the escape character as "^["
# (a caret and a bracket), and `normalize-log` removes only the escape sequences that
# start with the escape character itself, so pre-commit and prek lines such as
# "^[[2m- hook id: ruff^[[0m" keep their color codes.  This does not match text such as
# "^[[:space:]]".
CARET_COLOR_RE = re.compile(r"\^\[\[[0-9;]*m")

# Matches the line in which Gradle names the task that failed, as in "Execution failed
# for task ':framework:checkInterning' (registered in build file 'build.gradle').".
# Group 1 is the task's path, as in ":framework:checkInterning".
GRADLE_FAILED_TASK_RE = re.compile(r"Execution failed for task '([^']+)'")

# Matches the path of a Gradle task that checks formatting:  one whose name, the last
# component of the path, contains "spotless" or "Spotless", starts with "format", or
# contains "Format", as in ":framework:spotlessJavaCheck", ":formatCheck", or
# ":checkFormat".  In a camelCase name, "format" in lowercase that does not start the name
# is part of a longer word, as in ":compileInformationJava", which does not check
# formatting.
GRADLE_FORMATTING_TASK_RE = re.compile(r"(?:.*:)?(?:[^:]*[Ss]potless|format|[^:]*Format)[^:]*")
# Matches the line in which Gradle reports that a test failed or passed, as in "FooTest >
# testBar() FAILED" or "ValueTest > [/src/tests/value] > run[/src/tests/value] PASSED", but
# not "> Task :framework:test FAILED".  Group 1 is the test's class, by its simple name, as
# in "ValueTest", or by its fully qualified name, as in "org.example.FooTest".  Group 2 is
# the rest of the test's name, as in "testBar()".  Group 3 is "FAILED" or "PASSED".
GRADLE_TEST_RESULT_RE = re.compile(r"([A-Za-z_$][\w$.]*) > (.*) (FAILED|PASSED)\s*$")
# Matches the rest of a test's name, after its class, in a line that
# GRADLE_TEST_RESULT_RE matches, if it is a method's name that a Gradle test filter can
# select, as in "testBar()" from JUnit 5 or "testBar" from JUnit 4, but not
# "run[/src/tests/value]" or "testBar(String) > [1] x" from a parameterized test, nor a
# display name such as "adds two numbers".  Group 1 is the method's name, as in "testBar".
# Group 2 is "()" for a method of JUnit 5, and absent for a method of JUnit 4.
GRADLE_TEST_METHOD_RE = re.compile(r"([A-Za-z_$][\w$]*)(\(\))?")
# The names by which Gradle reports a failure of a JUnit test class rather than of one of
# its methods, as in "FooTest > classMethod FAILED" for a failed @BeforeClass or
# @AfterClass method, or "FooTest > initializationError FAILED" for a class that JUnit
# cannot run.  A Gradle test filter that names such a name, as in
# "FooTest.classMethod", selects no test.
GRADLE_CLASS_FAILURE_NAMES = frozenset({"classMethod", "initializationError"})
# The most tests that failed_tests names.
MAX_FAILED_TESTS = 10
# Matches the line in which Gradle starts the output of a task, as in "> Task :checker:test"
# or "> Task :checker:test FAILED".  Group 1 is the task's path, as in ":checker:test".
GRADLE_TASK_RE = re.compile(r"\s*> Task (:\S*)")
# Matches a line of a stack trace, as in "        at org.junit.Assert.fail(Assert.java:89)",
# "        at java.base/java.lang.Thread.run(Thread.java:1583)",
# "        at org.junit.jupiter.api@5.10.0/org.junit.Assert.fail(Assert.java:89)",
# "        at ATest.adds two numbers(ATest.kt:3)" (a Kotlin method whose name has spaces),
# "        at jdk.proxy2/jdk.proxy2.$Proxy5.run(Unknown Source)", or "        ... 3 more",
# but not a line of a failure message that starts with "at", as in "    at least 3 items".
# In a line of a stack trace, "at" is followed by the qualified name of the method's
# class, which can follow names of a class loader and a module, each followed by "/", as
# in "app//" or "java.base/"; then "." and the method's name, which does not start with a
# space; then the frame's location in parentheses:  a file name and a line number, as in
# "(Assert.java:89)", a file name alone, as in "(Assert.java)", "(Unknown Source)", or
# "(Native Method)".
STACK_TRACE_LINE_RE = re.compile(
    r"\s+(?:at (?:[^\s/()]*/)*[\w$]+(?:\.[\w$]+)*\.(?:<\w+>|[^\s.()/;\[\]<>:\\][^.()/;\[\]<>:\\]*)"
    r"\((?:[^()]*:\d+|[^()]*\.\w+|Unknown Source|Native Method)\)\s*$"
    r"|\.\.\. \d+ more\s*$)"
)
# Matches a line of a stack trace that STACK_TRACE_LINE_RE matches and that gives a line
# number, as in "        at app//org.example.ValueTest.testFoo(ValueTest.java:42)".  The
# group "method" is the method, qualified by its class and preceded by any class loader
# and module, as in "app//org.example.ValueTest.testFoo"; the group "location" is the file
# name and the line number, as in "ValueTest.java:42".
STACK_TRACE_FRAME_RE = re.compile(r"\s+at (?P<method>[^()]+)\((?P<location>[^()]*:\d+)\)\s*$")
# Matches a failure message that is only the name of an exception's class, as in
# "java.lang.AssertionError" or "org.example.Outer$Failure".
EXCEPTION_CLASS_RE = re.compile(r"[\w$]+(?:\.[\w$]+)*")
# The most lines of a failure message that first_test_failures reports.
MAX_TEST_FAILURE_LINES = 5
# The most characters of the description of a failed test, which is its name and its
# failure message, that first_test_failures reports.  A single line of a message can be
# long and can end with its most useful part:  the message of an IllegalAccessError names
# two classes, each twice, and then the class loader of each, in about 400 characters.
MAX_TEST_FAILURE_CHARACTERS = 1000
# The most diagnostics, other than LogExamination.error, that `ci-lint-diff` printed and
# that a report names, each on its own line.
MAX_LINT_DIFF_OTHERS = 10
# Matches the identity hash code of a Java object, as in "@3c918156" of
# "ATest$MissingArgLoader @3c918156" or "java.lang.Object@3c918156".  The hash code of
# an object usually differs on each run of a program.  The regex requires at least 5
# hexadecimal digits, so that it does not match a version number, as in "lodash@4", or a
# word, as in "x@cafe.com".  It misses the 1 in 4096 hash codes that have fewer digits.
IDENTITY_HASH_CODE_RE = re.compile(r"@[0-9a-f]{5,8}\b")
# Matches a position in a source file:  its line number and, if any, its column number, and
# the text just before them, which is group "prefix".  The position is in one of the forms
# "A.java:12", "a.c:3:5", "A.java:[12,5]" (from Maven), "A.kt: (3, 5)" (from older versions
# of the Kotlin compiler), or "line 12 column 5" (from a report of the Checker Framework's
# crash).  If the file name has no extension, the regex requires a colon after the position,
# as in "bin/tool:12: error: ...", so that it does not match a value, as in "expected:5".
SOURCE_POSITION_RE = re.compile(
    r"(?P<prefix>\.\w+:|[^\s:]:(?=\d+(?::\d+)?:)|\bline )"
    r"(?:\d+(?::\d+| column \d+)?\b|\[\d+,\d+\]| \(\d+, \d+\))"
)
# The greatest length of an identity hash code, as in "@3c918156".
MAX_IDENTITY_HASH_CODE_LENGTH = 9
# The most test classes other than the class of the first test that failed, of which
# examine_log reports the first test that failed.
MAX_OTHER_CLASS_FAILURES = 3
# Matches a compiler's error message, as in "/src/A.java:12: error: cannot find symbol"
# from javac or "src/a.c:3:5: error: expected ';'" from a C compiler, but not a warning.
COMPILER_ERROR_RE = re.compile(r":\d+(?::\d+)?: error: ")

# Matches the name of a source file in a compiler's diagnostic, such as "src/A.java",
# "/home/runner/work/REPO/REPO/src/A.java", "D:\a\REPO\REPO\src\A.java", or, after the
# "file://" of a URI, "/D:/a/REPO/REPO/src/A.kt".  The name contains no whitespace and,
# except for a Windows drive letter, no colon.
_SOURCE_FILE = r"(?:/?[A-Za-z]:)?[^\s:]+"
# Each matches the start of a line in which a compiler reports an error in a source file,
# after the line's leading whitespace and after the "##[error]" with which GitHub Actions
# shows an error annotation.  The group "file" is the name of the source file.  An item of
# a list of expected diagnostics that a test did not find also matches; compiler_error
# skips such an item.
COMPILER_ERROR_PATTERNS = [
    # javac, a checker that runs in javac (such as a checker of the Checker Framework or
    # Error Prone), or javadoc, which give a line number, as in "src/A.java:12: error:
    # cannot find symbol"; or gcc, clang, or another compiler that also gives a column
    # number, as in "a.c:3:5: error: unknown type name 'foo'" or "a.c:1:10: fatal error:
    # a.h: No such file or directory".  A warning, as in "src/A.java:12: warning:
    # [deprecation] ...", does not match.
    rf"(?P<file>{_SOURCE_FILE}):\d+:(?:\d+:)? (?:fatal )?error:",
    # The Kotlin compiler, as in "e: file:///home/runner/work/REPO/REPO/src/A.kt:3:5
    # Unresolved reference: foo", "e: /home/runner/work/REPO/REPO/build.gradle.kts:12:5:
    # Unresolved reference: foo", or, from older versions, "e: src/A.kt: (3, 5):
    # Unresolved reference: foo".
    rf"e: (?P<file>(?:file://)?{_SOURCE_FILE})(?::\d+:\d+\b|: \(\d+, \d+\): )",
    # Maven's compiler plugin, as in "[ERROR] /home/runner/work/REPO/REPO/src/A.java:[12,5]
    # cannot find symbol".
    rf"\[ERROR\] (?P<file>{_SOURCE_FILE}):\[\d+,\d+\] ",
]
# The group "diagnostic" starts after the leading whitespace and the "##[error]".
COMPILER_ERROR_RES = [
    re.compile(rf"\s*(?:##\[error\])?(?P<diagnostic>{p})") for p in COMPILER_ERROR_PATTERNS
]
# Matches the start of a compiler's error message that begins with a list of the checker names
# that the Checker Framework accepts in a warning suppression, as in "[[fbc, nullness,
# allcheckers]:argument] incompatible argument ...", up to the colon.  The group "checkers"
# is the names, as in "fbc, nullness, allcheckers".  Depending on its command-line options,
# the Checker Framework prints the list, in alphabetical order except that "allcheckers" is
# last, or prints one of the names, which need not be the first, as in "[nullness:argument]
# ...".
CHECKER_LIST_RE = re.compile(r"\[\[(?P<checkers>[^\]]+)\]:")
# Matches the start of a line in which javac (or a checker that runs in javac), gcc, or
# clang reports a warning in a source file, as in "src/A.java:12: warning:
# [nullness:argument] ..." or "a.c:3:5: warning: unused variable 'x'", after the line's
# leading whitespace and after the "##[warning]" with which GitHub Actions shows a warning
# annotation.  The groups "diagnostic" and "file" are as in COMPILER_ERROR_RES.
COMPILER_WARNING_RE = re.compile(
    rf"\s*(?:##\[warning\])?(?P<diagnostic>(?P<file>{_SOURCE_FILE}):\d+:(?:\d+:)? warning:)"
)
# Matches the name of a file that autoconf's configure script compiles to probe the
# compiler, such as "conftest.c".  A probe's error, which config.log records, shows that
# the system lacks a feature, not that the code is wrong.
AUTOCONF_PROBE_RE = re.compile(r"conftest\.(?:c|cc|cpp|cxx|m|mm|f|F)")
# Matches the name of a file in the directory into which Gradle copies the resources of a
# project's tests, such as "/__w/1/s/build/resources/test/minimizer/TestInput.java" or
# "build\\resources\\test\\A.java".  A test can compile such a file and expect an
# error, as Randoop's tests of its minimizer do, so an error in such a file shows what a
# test did, not that the code is wrong.  A test can also fail because of such an error;
# then the failed test shows that the job did not fail transiently, as examine_log
# reports.
TEST_RESOURCE_RE = re.compile(r"(?:.*[/\\])?build[/\\]resources[/\\]test[/\\].+")
# Matches the line with which the Checker Framework's test harness starts a list of
# expected diagnostics that a test did not find, as in "1 expected diagnostic was not
# found:" or "2 expected diagnostics were not found:".  Each item of the list is a line
# that DIAGNOSTIC_LIST_ITEM_RE matches and that is indented more than this line, such as
# "  MyTest.java:16: error: (assignment)".
MISSING_DIAGNOSTICS_RE = re.compile(r"\bexpected diagnostics? (?:was|were) not found:\s*$")
# Matches the line with which the Checker Framework's test harness starts a list of
# diagnostics, either of expected diagnostics that a test did not find, as in "2 expected
# diagnostics were not found:", or of diagnostics that the compiler issued unexpectedly,
# as in "8 unexpected diagnostics were found:".  The group "unexpected" matches only in
# a line that starts a list of the latter kind.  Each item of the list is a line that
# DIAGNOSTIC_LIST_ITEM_RE matches and that is indented more than this line.
DIAGNOSTIC_LIST_RE = re.compile(
    r"\b(?:(?P<unexpected>unexpected) diagnostics? (?:was|were) found"
    r"|expected diagnostics? (?:was|were) not found):\s*$"
)
# The most source files that a summary of a list of diagnostics names, as
# diagnostic_list_summaries makes it.
MAX_DIAGNOSTIC_LIST_FILES = 5
# The most lines of source files for which replaced_diagnostics_summary gives the expected
# and the unexpected diagnostics.
MAX_REPLACED_DIAGNOSTIC_LINES = 5
# Matches an item of a list of diagnostics that the Checker Framework's test harness
# prints, as in "  MyTest.java:16: error: (assignment)" or "  MyTest.java:20: warning:
# [cast.unsafe] ...".  The groups "file", "line", and "kind" are, for example,
# "MyTest.java", "16", and "error".  The group "key" is a checker's message key, such as
# "assignment"; it does not match if the item gives no message key, as when javac itself
# reports the diagnostic, as in "  A.java:38: error: [cannot find symbol]".
DIAGNOSTIC_LIST_ITEM_RE = re.compile(
    rf"\s*(?P<file>{_SOURCE_FILE}):(?P<line>\d+): (?P<kind>[\w-]+):"
    r"(?: [(\[](?P<key>[^\s()\[\]]+)[)\]])?"
)
# Matches the line in which the Checker Framework's test harness reports how many of a
# test's expected diagnostics it found, as in "java.lang.AssertionError: 65 out of 384
# expected diagnostics were found.".  The groups "found" and "expected" are the two
# numbers, such as "65" and "384".
FOUND_DIAGNOSTICS_RE = re.compile(
    r"\b(?P<found>\d+) out of (?P<expected>\d+) expected diagnostics? (?:was|were) found\b"
)
# Matches the line with which the Checker Framework's test harness starts a list of
# diagnostics that the compiler issued and that the test did not expect, as in "2
# unexpected diagnostics were found:".  Each item of the list is a line that
# DIAGNOSTIC_LIST_ITEM_RE matches and that is indented more than this line.
UNEXPECTED_DIAGNOSTICS_RE = re.compile(r"\bunexpected diagnostics? (?:was|were) found:\s*$")
# Matches an item of a list of diagnostics that the Checker Framework's test harness
# prints, in which javac itself, rather than a checker, reports an error, as in "
# A.java:38: error: [annotation value not of an allowable type]".  The harness puts
# javac's message in the brackets in which it puts a checker's message key, such as
# "[assignment]", and a message key contains no space.  A javac message can span several
# lines, as in "  A.java:38: error: [cannot find symbol" followed by "    symbol: ..." and
# "    location: ...]", so the closing bracket can be on a later line.  The group
# "diagnostic" starts after the leading whitespace.
JAVAC_ERROR_ITEM_RE = re.compile(
    rf"\s*(?P<diagnostic>{_SOURCE_FILE}:\d+: error: \[[^\]\s]*\s[^\]]*\]?)"
)
# Matches the start of the name of a file in the working tree of a CI job's repository:
# a "file://" prefix, if any, and the directory that holds the working tree on the CI
# service's runner, such as "/home/runner/work/REPO/REPO/" (GitHub Actions on Linux),
# "/Users/runner/work/REPO/REPO/" (GitHub Actions on macOS), "D:\a\REPO\REPO\" (GitHub
# Actions on Windows, which a "file:///" URI writes as "/D:/a/REPO/REPO/"),
# "/__w/REPO/REPO/" (a GitHub Actions job that runs in a container),
# "/home/USER/actions-runner/_work/REPO/REPO/" or "C:\actions-runner\_work\REPO\REPO\" (a
# self-hosted GitHub Actions runner), "/home/vsts/work/1/s/" (Azure Pipelines on Linux; on
# macOS and Windows, Azure Pipelines uses "/Users/runner/work/1/s/" and "D:\a\1\s\"),
# "/__w/1/s/" (an Azure Pipelines job that runs in a container), or
# the directory "project" in the home directory of any user (CircleCI's default directory
# "~/project"), such as "/home/circleci/project/" (CircleCI's own images and its Linux
# machine executor), "/root/project/" (a Docker image whose user is root),
# "/Users/distiller/project/" (CircleCI on macOS), or "C:\Users\circleci\project\"
# (CircleCI on Windows).  It does not match the directory of another repository that a job
# clones beside its own, such as "/__w/REPO/OTHER-REPO/", nor a directory whose name merely
# starts with "project", such as "/root/projects/".
CI_WORKSPACE_RE = re.compile(
    r"(?:file://)?(?:"
    r"(?:/home/runner/work|/Users/runner/work|/__w|/(?:[^\s:]*/)?_work)"
    r"/(?P<repo>[^/]+)/(?P=repo)/"
    r"|/?[A-Za-z]:[\\/](?:a|(?:[^\s:]*[\\/])?_work)"
    r"[\\/](?P<windows_repo>[^\\/]+)[\\/](?P=windows_repo)[\\/]"
    r"|(?:/home/vsts/work|/Users/runner/work|/__w)/\d+/s/"
    r"|/?[A-Za-z]:[\\/]a[\\/]\d+[\\/]s[\\/]"
    r"|/(?:home/[^/\s:]+|Users/[^/\s:]+|root)/project/"
    r"|/?[A-Za-z]:[\\/]Users[\\/][^\\/\s:]+[\\/]project[\\/]"
    r")"
)
# Matches the absolute name of a file, or a "file://" URI, in a text, such as
# "/root/project/build.gradle" in "Could not compile build file
# '/root/project/build.gradle'." or "file:///root/project/index.html" in "See the report
# at: file:///root/project/index.html".  The match can include punctuation that follows the
# name.  It does not match part of another URL, such as "https://example.com/a".
ABSOLUTE_FILE_RE = re.compile(r"(?<![^\s'\"(\[])(?:file://)?(?:/|[A-Za-z]:[\\/])[^\s'\"]*")
# Matches the start of the name of a file in another repository that a GitHub Actions or
# Azure Pipelines job cloned beside its own, in a name in which "/" separates directories,
# such as "/__w/REPO/OTHER-REPO/", "D:/a/REPO/OTHER-REPO/", or
# "/home/vsts/work/1/OTHER-REPO/".  CI_WORKSPACE_RE matches the directory of the job's own
# repository, such as "/__w/REPO/REPO/" or "/home/vsts/work/1/s/".
SIBLING_CLONE_RE = re.compile(
    r"(?:/home/runner/work|/Users/runner/work|/__w|/(?:[^\s:]*/)?_work"
    r"|/?[A-Za-z]:/(?:a|(?:[^\s:]*/)?_work))"
    r"/(?P<repo>[^/]+)/(?!(?P=repo)/)[^/]+/"
    r"|/home/vsts/work/\d+/(?!s/)[^/]+/"
)
# Matches the start of the line number that follows the name of the source file in a
# compiler's diagnostic, as in ":12" of "src/A.java:12: error: ...", ":3" of "e:
# src/A.kt:3:5 ...", ": (3" of "e: src/A.kt: (3, 5): ...", or ":[12" of "[ERROR]
# src/A.java:[12,5] ...".  The group "line" is the line number.
LINE_NUMBER_RE = re.compile(r":\s?[(\[]?(?P<line>\d+)")
# Matches a full commit hash (SHA-1 or SHA-256), as in "d3cf9464bf...", which a CI
# service reports for the commit that a job built.
COMMIT_HASH_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Matches the header of a hunk of a diff that removes no line of the old file, as
# "@@ -1006,0 +1023,1 @@" does, at the start of a line.
ADDED_LINE_HUNK_RE = re.compile(r"^@@ -\d+,0 \+", re.MULTILINE)
# Matches a Java annotation and the whitespace after it, such as "@NonNull " or
# "@LTLengthOf(\"#1\") ".  The arguments of the annotation can contain annotations that have
# arguments, as in "@A({@B(\"x\")}) ", but no deeper nesting.
JAVA_ANNOTATION_RE = re.compile(
    r"""@[\w.]+(?:\((?:[^()"]|"(?:[^"\\]|\\.)*"|\((?:[^()"]|"(?:[^"\\]|\\.)*")*\))*\))?\s*"""
)
# Matches, in the text on a line before a method's name and "(", evidence that the line calls
# the method or mentions it in a comment, rather than declaring it:  a keyword that precedes an
# expression or a statement, as in "if (x) return "; "->"; "//"; or a greater-than or shift
# operator at the end, as in "a > " but not in "List<T> ".
JAVA_NON_DECLARATION_RE = re.compile(
    r"\b(?:return|throw|else|do|yield|assert|case|new)\b|->|//|\s>+\s*$"
)
# Matches the line of a Checker Framework diagnostic that names the class of an overridden
# method, without its annotations, as in "  cannot override method in A<Store>".  The
# group "class" is the class's simple name.
OVERRIDDEN_CLASS_RE = re.compile(
    r"\s*cannot override method in (?:[\w$]+\.)*(?P<class>[\w$]+)(?![\w$.])"
)
# Matches the start of a method signature, without its annotations, as the Checker Framework
# prints it, as in "    void process(A<Store> this, Tree p0)".  The group "method" is the
# method's name.
METHOD_SIGNATURE_RE = re.compile(r"\s*[^()]*?(?P<method>[\w$]+)\(")
# Matches the drive letter at the start of a Windows file name in which "/" separates
# directories, as "D:" in "D:/a/x.c" or "/D:" in the "/D:/a/x.c" of a "file:///" URI.
WINDOWS_DRIVE_RE = re.compile(r"/?[A-Za-z]:(?=/)")
# Matches an unquoted word of a command that is an absolute Windows file name in which a
# backslash follows the drive letter, such as "D:\tmp\plume-util".
WINDOWS_BACKSLASH_WORD_RE = re.compile(r"(?<!\S)[A-Za-z]:\\\S*")
# Matches the line in which actions/checkout reports that it checked out the merge commit
# that GitHub made of a pull request's head and its base, as in "HEAD is now at a21711c
# Merge 15e992bb40b68824cf9dce75fb168ac3c839a7ed into
# 95251ff41f90739d7dfbf29d8423cbe28af6ead9" (after the log line's time).  Group "head" is
# the full hash of the pull request's head commit, and group "base" is the full hash of
# the base commit into which GitHub merged it.
GHA_CHECKOUT_MERGE_RE = re.compile(
    r"HEAD is now at [0-9a-f]+ Merge (?P<head>[0-9a-f]{40}) into (?P<base>[0-9a-f]{40})\r?$",
    re.MULTILINE,
)
# Matches a line in which a script reports that it is about to clone a repository, as
# `git-clone-related` (from https://github.com/plume-lib/git-scripts ) does in
# "git-clone-related: About to run: git clone -q -b master -q --single-branch --depth 1
# https://github.com/plume-lib/plume-util.git /tmp/plume-util", or a shell trace line of
# such a command, as `set -x` prints it, as in "+ git clone -b main
# https://github.com/ORG/REPO.git".  The line can follow a log line's time or the prefix
# that `gh run view` adds.  Group "args" is the command's arguments, as in "-q -b master
# -q --single-branch --depth 1 https://github.com/plume-lib/plume-util.git
# /tmp/plume-util".
CLONE_COMMAND_RE = re.compile(r"(?:About to run: |(?:^|\s)\++ )git clone (?P<args>.*?)\s*$")
# Matches a line in which `git-clone-related` reports the commit that a clone holds, as in
# "git-clone-related: /tmp/plume-util is at 31627429c774f4c0e13c20c10a5535f8635096d1".  The
# line can follow a log line's time or the prefix that `gh run view` adds.  Group
# "directory" is the clone's directory, as the clone's command names it, such as
# "/tmp/plume-util", and group "commit" is the full hash of the commit, such as
# "31627429c774f4c0e13c20c10a5535f8635096d1".
CLONE_COMMIT_RE = re.compile(r"(?:^|\s)(?P<directory>\S+) is at (?P<commit>[0-9a-f]{40})\s*$")
# Matches a line in which `git-clone-related` reports the upstream repository of the
# repository that it is about to clone, which can be a fork, as in "git-clone-related:
# upstream repository of ../jdk is https://github.com/typetools/jdk.git".  The line can
# follow a log line's time or the prefix that `gh run view` adds.  Group "directory" is the
# clone's directory, as the clone's command names it, such as "../jdk", and group "url" is
# the upstream repository's URL, such as "https://github.com/typetools/jdk.git".
CLONE_UPSTREAM_RE = re.compile(
    r"(?:^|\s)upstream repository of (?P<directory>\S+) is (?P<url>\S+)\s*$"
)
# The options of `git clone` that take a value as the next argument, such as "master" in
# "-b master".
GIT_CLONE_VALUE_OPTIONS = frozenset(
    {
        "-b",
        "--branch",
        "-c",
        "--config",
        "--depth",
        "-j",
        "--jobs",
        "-o",
        "--origin",
        "--reference",
        "--reference-if-able",
        "--separate-git-dir",
        "--server-option",
        "--shallow-exclude",
        "--shallow-since",
        "--template",
        "-u",
        "--upload-pack",
    }
)
# Matches the URL of a GitHub repository, as in "https://github.com/plume-lib/plume-util.git"
# or "git@github.com:plume-lib/plume-util".  Group "slug" is the repository's GitHub slug,
# such as "plume-lib/plume-util".
GITHUB_REPOSITORY_URL_RE = re.compile(
    r"(?:https?://|ssh://git@|git@)github\.com[/:](?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?/?"
)
# In how many of the latest completed workflow runs, Azure Pipelines builds, or CircleCI
# pipelines on the default branch gha_branch_job_results, azure_branch_job_results, and
# circleci_branch_job_results search for the latest job of the same name as a failed job.
# circleci_latest_failure_line searches the same CircleCI pipelines for the latest job of the
# same name as a job that did not run.  This number does not count a run that was cancelled
# before the job finished, because many consecutive runs can be cancelled, as when several
# pull requests land at about the same time.  Nor does it count a CircleCI pipeline in which
# the job did not finish for another reason:  in a cancelled pipeline, the status of a job
# that had not started is "not_run", as it is when a job that it requires failed.
DEFAULT_BRANCH_RUNS = 5
# The most of the latest completed workflow runs, Azure Pipelines builds, or CircleCI
# pipelines on the default branch, including those that do not count, that the procedures
# named above search for the latest job of the same name as a failed job or for one of a
# particular commit.  GitHub Actions and Azure Pipelines return this many in one response;
# CircleCI returns 20 pipelines in one response.
DEFAULT_BRANCH_SEARCHED_RUNS = 100
# In how many of the latest CircleCI pipelines of the tested branch
# circleci_earlier_result_lines searches for the latest result of each job that did not run.
# This is the number of pipelines in one response of CircleCI.
TESTED_BRANCH_SEARCHED_PIPELINES = 20
# The outcome of a job on the default branch that failed in the same way as the job of the
# same name that is being examined.
FAILED_THE_SAME_WAY = "failed the same way"
# The longest time, in seconds, that this command waits for a git command that tells which
# commit last changed the line of a compiler's error.
GIT_TIMEOUT = 30

# Matches a line in which git shows a message from the server, such as the server's
# explanation of why it refused a request:  "remote: Permission to ORG/REPO.git denied to
# github-actions[bot].", "remote: Write access to repository not granted.", or "remote:
# This repository was archived so it is read-only.".  GitHub explains a refusal that
# recurs on every run, but GitHub also responds with status 403 to a client that exceeds
# its rate limit, and git reports both in the same way.  An explanation of a rate limit,
# such as "remote: API rate limit exceeded", matches TRANSIENT_RE itself.
GIT_REMOTE_MESSAGE_RE = re.compile(r"\bremote: ")
# Matches git's report that a server refused its request with a 4xx status other than 408
# (Request Timeout) or 429 (Too Many Requests), as in "error: RPC failed; HTTP 403 curl 22
# The requested URL returned error: 403".
GIT_CLIENT_ERROR_RE = re.compile(r"RPC failed; HTTP 4(?!08|29)[0-9][0-9]\b")
# Matches git's report that its connection to the server ended, as in "fatal: the remote
# end hung up unexpectedly" or "fatal: early EOF".
GIT_DISCONNECT_RE = re.compile(r"remote end hung up unexpectedly|early EOF", re.IGNORECASE)
# Matches one of git's error messages, as in "fatal: early EOF" or "send-pack: unexpected
# disconnect while reading sideband packet".
GIT_ERROR_MESSAGE_RE = re.compile(r"^\s*(error|fatal|send-pack|fetch-pack): ")

# Matches a line that holds only a fully qualified Java class name, such as
# "java.net.SocketTimeoutException", and whitespace.
JAVA_CLASS_NAME_LINE_RE = re.compile(r"\s*[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)+\s*")

# Matches a line that contains a Python warning category, such as "ResourceWarning" or
# "urllib3.exceptions.InsecureRequestWarning", followed by ": ", at the start of the line
# or after whitespace.  The line can be a warning that Python's `warnings` module prints,
# in the form "FILE:LINE: CATEGORY: MESSAGE", as in "/usr/lib/python3.14/tempfile.py:484:
# ResourceWarning: Implicitly cleaning up <HTTPError 503: 'Service Unavailable'>", where
# FILE can also be a name such as "sys" or "<frozen importlib._bootstrap>" and a test
# runner's progress output, such as unittest's dots, can precede FILE.  The line can
# also be the last line of a traceback of a warning that `-W error` turns into an
# exception, as in "ResourceWarning: Implicitly cleaning up <HTTPError 503: 'Service
# Unavailable'>", possibly after a prefix such as pytest's "E   ".
PYTHON_WARNING_RE = re.compile(r"(?:^|\s)(?:\w+\.)*[A-Z]\w*Warning: ")

# Matches a line that contains the Checker Framework's warning that type-checking one
# method or class took too long, as in "Foo.java:201: warning:
# [compilermessages:slow.typechecking] typechecking took 48 seconds; consider making
# inferred type variables explicit".  The key "slow.typechecking" is in square brackets,
# with a prefix such as "compilermessages:" or "[nullness, allcheckers]:" if the
# Checker Framework shows one.  The rest of the line differs among the Checker
# Framework's message formats:  under `-Anomsgtext`, nothing follows the key, and under
# `-Adetailedmsgtext`, fields separated by " $$ " follow it.
SLOW_TYPECHECKING_RE = re.compile(r"[\[:]slow\.typechecking\]")
# Matches the line with which Gradle reports how long a build took, such as "BUILD
# SUCCESSFUL in 1m 23s", "BUILD FAILED in 1h 2m 3s", or "BUILD SUCCESSFUL in 950ms".  The
# group is the duration.
GRADLE_DURATION_RE = re.compile(r"^BUILD (?:SUCCESSFUL|FAILED) in ((?:\d+(?:ms|h|m|s) ?)+)$")
# Matches one component of a duration that GRADLE_DURATION_RE matches, such as "1m".  The
# groups are the number and the unit.
GRADLE_DURATION_PART_RE = re.compile(r"(\d+)(ms|h|m|s)")
# Matches the line with which Maven reports how long a build took, such as "[INFO] Total
# time:  32.037 s", "[INFO] Total time:  19:18 min" (minutes and seconds), or "[INFO]
# Total time:  01:02 h" (hours and minutes).  The groups are the number of seconds or the
# number before the colon; the number after the colon, if any; and the unit.
MAVEN_DURATION_RE = re.compile(r"^\[INFO\] Total time:\s+(\d+(?:\.\d+)?)(?::(\d+))? (s|min|h)$")
# Matches the line with which Maven reports whether a build succeeded, "[INFO] BUILD
# SUCCESS" or "[INFO] BUILD FAILURE", a few lines before the line that MAVEN_DURATION_RE
# matches.  The group is "SUCCESS" or "FAILURE".
MAVEN_RESULT_RE = re.compile(r"^\[INFO\] BUILD (SUCCESS|FAILURE)$")
# A timed-out GitHub Actions job failed transiently if its runner was slow, as shown by
# each command that both it and a reference job (the same job, in an earlier successful
# workflow run on the default branch) completed taking at least this many times as long
# as in the reference job.  Two runners of the same kind seldom differ by half as much,
# and a change seldom slows every command so much.
SLOW_RUNNER_FACTOR = 2.5
# The fewest commands that a timed-out job must share with the reference job for
# slow_runner_reason to find its runner slow.  A single command can be slow because of the
# change under test.
SLOW_RUNNER_MIN_COMMANDS = 2
# A command that took less than this many seconds in the reference job is not compared,
# because the time of so short a command varies too much from one run to the next.
SLOW_RUNNER_MIN_SECONDS = 1.0
# How many of the latest successful workflow runs on the default branch
# gha_slow_runner_reason searches for a reference job.
SLOW_RUNNER_REFERENCE_RUNS = 5
# How many of the latest earlier workflow runs of a branch gha_last_success_line searches
# for a run in which a job of the same name as a failed job succeeded.  Each run that it
# searches costs a request.
LAST_SUCCESS_RUNS = 20
# How many runs of a workflow for a branch name gha_earlier_branch_runs requests at once, and
# at most how many such requests it makes.  Runs of a branch of the same name in another
# repository also match each request.
LAST_SUCCESS_PAGE_SIZE = 100
LAST_SUCCESS_PAGES = 3
# Matches the line in which javac reports that it failed because it issued a warning and
# the -Werror command-line option was given, as in "error: warnings found and -Werror
# specified" or, from Maven, "[ERROR] warnings found and -Werror specified".
WERROR_RE = re.compile(r"warnings found and -Werror specified")
# Matches a line in which javac reports how many errors or how many warnings it issued,
# as in "2 errors" or "1 warning".  Group 1 is the number, and group 2 is "error" or
# "warning".
COMPILER_COUNT_RE = re.compile(r"(\d+) (error|warning)s?")
# Matches a line that contains a javac warning or error, such as "Foo.java:5: error:
# cannot find symbol", "[WARNING] /a/b/Foo.java:[5,13] [deprecation] ...", as Maven
# reports a diagnostic, or "warning: [options] source value 8 is obsolete", which names
# no source file.
COMPILER_DIAGNOSTIC_RE = re.compile(
    r"\.java:(?:\d+: (?:error|warning):|\[\d+,\d+\] )|^\s*(?:\[\w+\] )?warning: \["
)

# Matches the line in which Gradle reports an artifact that it did not find, such as
# "> Could not find org.slf4j:slf4j-api:1.7.36." or "> Could not find any version that
# matches com.example:foo:2.+.".
COULD_NOT_FIND_RE = re.compile(r"Could not find ")
# Matches the line in which Gradle reports that it rejected a dependency because the
# dependency requires a newer version of Java than the build targets, such as "> Dependency
# resolution is looking for a library compatible with JVM runtime version 17, but
# 'org.example:a:1.0' is only compatible with JVM runtime version 21 or newer.".  Group
# "target" is the version that the build targets, such as "17"; group "dependency" is the
# dependency, such as "org.example:a:1.0"; and group "required" is the version that the
# dependency requires, such as "21".
REJECTED_DEPENDENCY_RE = re.compile(
    r"\s*> Dependency resolution is looking for a library compatible with JVM runtime version"
    r" (?P<target>\d+), but '(?P<dependency>[^']+)' is only compatible with JVM runtime version"
    r" (?P<required>\d+) or newer\b"
)
# Matches the timestamp and build number at the end of a dependency that is a snapshot, such
# as ":20261229.201611-2" in "org.example:a:1.0-SNAPSHOT:20261229.201611-2".  They differ
# each time that somebody publishes the snapshot.
SNAPSHOT_TIMESTAMP_RE = re.compile(r"(?<=-SNAPSHOT):\d{8}\.\d{6}-\d+$")
# Matches the line in which Gradle reports that no version satisfies a dynamic version
# such as "2.+", as in "> Could not find any version that matches com.example:foo:2.+."
# or "> Could not find any matches for com.example:foo:2.+ as no versions of
# com.example:foo are available.".
DYNAMIC_VERSION_NOT_FOUND_RE = re.compile(
    r"Could not find any (?:version that matches|matches for) "
)
# Matches the line that starts Gradle's list of the locations where it searched for an
# artifact that it did not find.  The line follows one that names the artifact, such as
# "> Could not find org.slf4j:slf4j-api:1.7.36.", or, for a dynamic version such as
# "2.+", the list of the versions that do not match it.
SEARCHED_LOCATIONS_RE = re.compile(r"\s*Searched in the following locations:")
# Matches an item of that list.  Group 1 is the location, a URL such as
# "https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.pom".
# Gradle starts each item with "- " for a module that it did not find, as in "> Could not
# find org.slf4j:slf4j-api:1.7.36.", but not for a file of a module that it found, as in
# "> Could not find slf4j-api-1.7.36.jar (org.slf4j:slf4j-api:1.7.36).".  An item without
# "- " must be a URL alone on its line, so that a later line such as "Required by:" is
# not an item.
SEARCHED_LOCATION_RE = re.compile(r"\s*(?:- (\S+)|([a-zA-Z][a-zA-Z0-9+.-]*:\S+)\s*$)")
# The prefix of every location in the Gradle Plugin Portal.  The portal serves the Maven
# Central artifacts that plugins depend on, such as slf4j-api, and it sometimes fails to
# find them.  A Gradle failure to find an artifact is transient only if the portal is
# the only location searched, because Gradle lists every repository that it searched,
# and an artifact that no repository has, such as a misspelled one, is not transient.
PLUGIN_PORTAL_URL = "https://plugins.gradle.org/m2/"
# Matches the line in which Gradle reports a plugin that it did not find, such as
# "Plugin [id: 'org.example.x', version: '1.0'] was not found in any of the following
# sources:".  Gradle does not list the URLs where it searched for the plugin, but it can
# list the names of the repositories where it searched, after a line that matches
# PLUGIN_ARTIFACT_RE.
PLUGIN_NOT_FOUND_RE = re.compile(r"Plugin \[id: .*\] was not found")
# Matches the item of Gradle's list of plugin sources in which Gradle reports the
# artifact of a plugin that it did not find in the plugin repositories, such as "- Plugin
# Repositories (could not resolve plugin artifact
# 'org.example.x:org.example.x.gradle.plugin:1.0')".  Groups "group", "name", and
# "version" are the parts of the artifact's coordinates, such as "org.example.x",
# "org.example.x.gradle.plugin", and "1.0".  They contain no "/", so the location that
# is built from them is a file of the Gradle Plugin Portal.
PLUGIN_ARTIFACT_RE = re.compile(
    r"\s*- Plugin Repositories \(could not resolve plugin artifact"
    r" '(?P<group>[\w.-]+):(?P<name>[\w.-]+):(?P<version>[\w.+-]+)'\)\s*"
)
# Matches the line that starts Gradle's list of the names of the repositories where it
# searched for the artifact of a plugin, which follows a line that matches
# PLUGIN_ARTIFACT_RE.  Group 1 is the line's indentation.  Each later line that is
# indented more is a repository name, such as "MavenRepo".
SEARCHED_REPOSITORIES_RE = re.compile(r"(\s*)Searched in the following repositories:")
# The name that Gradle gives the Gradle Plugin Portal in a list of repositories that
# follows a line that matches SEARCHED_REPOSITORIES_RE.
PLUGIN_PORTAL_NAME = "Gradle Central Plugin Repository"
# Matches a location that this command requests:  one that holds one file of an artifact
# in a public repository (Maven Central, the Gradle Plugin Portal, or Google's Maven
# repository), such as
# "https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.pom".
# It does not match a location in another repository, because the build of a pull
# request can make Gradle list any URL, such as one of a host in the private network of
# whoever runs this command.  Nor does it match a location of another scheme, such as
# "file:/home/runner/.m2/...", which mavenLocal() yields, or a location that lists an
# artifact's versions, such as ".../org/slf4j/slf4j-api/maven-metadata.xml", which exists
# whenever some version exists, including when no version satisfies a dynamic version
# such as "2.+".
PROBED_LOCATION_RE = re.compile(
    r"https://(?:dl\.google\.com|plugins\.gradle\.org|repo\.maven\.apache\.org|repo1\.maven\.org)"
    r"/\S+\.(?:jar|module|pom)"
)
# Matches the location of the metadata of a snapshot in Maven Central's snapshot
# repository, such as
# "https://central.sonatype.com/repository/maven-snapshots/org/example/x/1.0-SNAPSHOT/maven-metadata.xml".
# The location exists if and only if the repository holds that snapshot.  This command
# requests such a location, too.  The location "x-1.0-SNAPSHOT.pom" that Gradle also lists
# does not exist even then, because the names of a snapshot's files in the repository
# contain a timestamp.
SNAPSHOT_METADATA_RE = re.compile(
    r"https://central\.sonatype\.com/repository/maven-snapshots"
    r"/[\w.+/-]+-SNAPSHOT/maven-metadata\.xml"
)
# Matches the line in which Gradle reports a snapshot that it did not find, such as "> Could
# not find org.example:x:1.0-SNAPSHOT.".  Group 1 is the snapshot, such as
# "org.example:x:1.0-SNAPSHOT".
SNAPSHOT_NOT_FOUND_RE = re.compile(r"\s*> Could not find ([\w.-]+:[\w.-]+:[\w.+-]+-SNAPSHOT)\.\s*")
# Matches the line that starts Gradle's list of what requires an artifact that it did not
# find.  The list follows the list of the locations where Gradle searched for the artifact.
REQUIRED_BY_RE = re.compile(r"\s*Required by:\s*")
# Matches the line that starts Gradle's report of the failures of a run, as in "FAILURE:
# Build failed with an exception." or "FAILURE: Build completed with 2 failures.".
GRADLE_REPORT_RE = re.compile(r"FAILURE: Build (?:failed|completed)\b")
# Matches the line that starts Gradle's description of a failure, "* What went wrong:".
# With `--continue`, Gradle describes each failure this way.
WHAT_WENT_WRONG_RE = re.compile(r"\* What went wrong:")
# Matches a line that starts a section of Gradle's report of a failure, such as "* What
# went wrong:", "* Try:", or "* Get more help at https://help.gradle.org.".  It does not
# match a line of a Javadoc comment, such as " * Returns the thing." or " * Try to
# reconnect.", which a compiler echoes in its messages.
GRADLE_SECTION_RE = re.compile(
    r"\s*\* (?:(?:What went wrong|Where|Try|Exception is):|Get more help\b)"
)
# Matches the line with which Gradle reports that a run succeeded, such as "BUILD
# SUCCESSFUL in 1m 23s".
GRADLE_SUCCESS_RE = re.compile(r"\s*BUILD SUCCESSFUL\b")
# Matches a line in which Gradle gives a cause of a failure, such as "> Could not find
# org.slf4j:slf4j-api:1.7.36." or "   > Could not GET '...'. Received status code 401
# from server: Unauthorized".
CAUSE_LINE_RE = re.compile(r"\s*> ")
# Matches a line in which Gradle says that it omits failures like one that it reported,
# such as "> There is 1 more failure with an identical cause." or "> There are 2 more
# failures with identical causes.".  It reports no other cause.
IDENTICAL_FAILURES_RE = re.compile(
    r"There (?:is|are) \d+ more failures? with (?:an )?identical cause"
)
# Matches the line in which Gradle reports that it did not find some dependencies, such
# as "Could not resolve all files for configuration ':compileClasspath'." or "> Could not
# resolve all artifacts for configuration ':classpath'.".  It can follow lines that
# describe what failed because of it, such as "Execution failed for task
# ':compileJava'." and "> Error while evaluating property 'filteredArgumentsMap' of task
# ':compileKotlin'.".
COULD_NOT_RESOLVE_RE = re.compile(r"Could not resolve all ")
# Matches the line in which Gradle (or Ant) reports that a run failed, such as "BUILD
# FAILED in 3s".
BUILD_FAILED_RE = re.compile(r"\bBUILD FAILED\b")
# Matches the line in which Gradle reports that a process that a task ran, such as a
# task of type Exec, exited with a nonzero status, such as "> Process 'command 'make''
# finished with non-zero exit value 2".
GRADLE_PROCESS_FAILED_RE = re.compile(
    r"\s*> Process '.*' finished with non-zero exit value \d+\s*$"
)
# Matches a line that Maven writes, such as "[INFO] Total time:  2.345 s" or "[ERROR] ->
# [Help 1]".
MAVEN_LOG_LINE_RE = re.compile(r"\s*\[(?:INFO|WARNING|ERROR)\]")
# Matches a line in which `make` reports that a recipe failed, such as "make: ***
# [Makefile:23: compile] Error 2", or that it leaves a directory, such as "make[1]:
# Leaving directory '/src/checker'".
MAKE_STATUS_RE = re.compile(r"\s*make(?:\[\d+\])?: (?:\*\*\* .* Error \d+|Leaving directory\b)")

# Matches the line in which Maven reports that a run failed, "[INFO] BUILD FAILURE".
MAVEN_BUILD_FAILURE_RE = re.compile(r"\s*\[INFO\] BUILD FAILURE\s*$")
# Matches the line in which Maven reports that a run failed because Maven could not read
# the POMs of some projects, such as "[ERROR] The build could not read 1 project -> [Help
# 1]".  Maven prints it instead of the line that MAVEN_BUILD_FAILURE_RE matches.
MAVEN_UNREADABLE_PROJECTS_RE = re.compile(r"\s*\[ERROR\] The build could not read \d+ projects?\b")
# Matches the description, without the "[ERROR]" prefix and leading whitespace, with which
# Maven starts its list of the problems in the POM of a project that it could not read,
# such as "The project com.example:app:1.0 (/a/app/pom.xml) has 4 errors".  If the
# project has no id, Maven omits it, as in "The project (/a/app/pom.xml) has 4 errors".
MAVEN_PROJECT_ERRORS_RE = re.compile(r"The project (?:\S+ )?\(.*\) has \d+ errors?")
# Matches the description, without the "[ERROR]" prefix and leading whitespace, of a
# build extension that Maven could not resolve, such as "Unresolvable build extension:
# Plugin org.apache.felix:maven-bundle-plugin:5.1.8 or one of its dependencies could not
# be resolved:".  MAVEN_UNRESOLVED_RE also matches that example, but not every such
# description, such as "Unresolvable build extension: Error resolving version for plugin
# ...".
MAVEN_UNRESOLVED_EXTENSION_RE = re.compile(r"Unresolvable build extension: ")
# Matches the description, without the "[ERROR]" prefix and leading whitespace, of a
# packaging that no plugin or build extension that Maven resolved defines, such as
# "Unknown packaging: bundle @ line 12, column 3".  A build extension that Maven could not
# resolve, as MAVEN_UNRESOLVED_EXTENSION_RE matches, can define the packaging.
MAVEN_UNKNOWN_PACKAGING_RE = re.compile(r"Unknown packaging: ")
# Matches the line in which Maven reports that a run succeeded, "[INFO] BUILD SUCCESS".
MAVEN_BUILD_SUCCESS_RE = re.compile(r"\s*\[INFO\] BUILD SUCCESS\s*$")
# Matches the line with which Maven starts a run, "[INFO] Scanning for projects...".
# Maven does not print it if it is run with the "-q" option.
MAVEN_RUN_START_RE = re.compile(r"\s*\[INFO\] Scanning for projects\.\.\.\s*$")
# Matches a line in which Maven describes a failure, such as "[ERROR] Plugin
# org.apache.maven.plugins:maven-clean-plugin:3.4.0 or one of its dependencies could not
# be resolved:".  Group 1 is the description, which can be empty, as in "[ERROR] ".
MAVEN_ERROR_RE = re.compile(r"\s*\[ERROR\](.*)")
# Matches the reference to the help that ends Maven's description of a failure, as in
# "[ERROR] -> [Help 1]" or "[ERROR] ... in central (https://repo.maven.apache.org/maven2)
# -> [Help 1]".  Maven describes each failure of a run, such as each failure of a run with
# the "-fae" option, and ends each description with its own reference.
MAVEN_HELP_RE = re.compile(r"\s*-> \[Help \d+\]")
# Matches the general advice that Maven gives after it describes the failures of a run,
# without the "[ERROR]" prefix and leading whitespace, such as "To see the full stack trace
# of the errors, re-run Maven with the '-e' switch", "[Help 1]
# http://cwiki.apache.org/confluence/display/MAVEN/PluginResolutionException", or
# "mvn <args> -rf :app".
MAVEN_ADVICE_RE = re.compile(
    r"To see the full stack trace of the errors, re-run Maven with "
    r"|Re-run Maven using the "
    r"|For more information about the errors and possible solutions, "
    r"|\[Help \d+\] https?://"
    r"|After correcting the problems, you can resume the build with the command"
    r"|mvn .* -rf :"
)
# Matches Maven's description of a failure to find some artifacts, such as "Plugin
# org.apache.maven.plugins:maven-clean-plugin:3.4.0 or one of its dependencies could not
# be resolved:" or "Failed to execute goal on project app: Could not resolve dependencies
# for project com.example:app:jar:1.0: ...".
MAVEN_UNRESOLVED_RE = re.compile(
    r"Plugin \S+ or one of its dependencies could not be resolved"
    r"|Could not resolve dependencies for project "
)
# Matches the description, without the "[ERROR]" prefix and leading whitespace, in which
# Maven 3.9.7 and later names a dependency that it could not resolve, such as
# "dependency: com.example:foo:jar:1.0 (compile)".  It follows a description that
# MAVEN_UNRESOLVED_RE matches, or the cause of the dependency before it, and the cause
# of the dependency follows it, as in "\tCould not find artifact com.example:foo:jar:1.0
# in central (https://repo.maven.apache.org/maven2)".
MAVEN_DEPENDENCY_RE = re.compile(r"dependency: \S+ \([^)]*\)")
# Matches Maven's list of the artifacts that one request did not resolve, such as "The
# following artifacts could not be resolved: com.example:foo:jar:1.0 (absent),
# com.example:bar:jar:1.0 (absent)".  Group "artifacts" is the list, such as
# "com.example:foo:jar:1.0 (absent), com.example:bar:jar:1.0 (absent)".  Maven follows the
# list with the reason for only the first artifact in it, such as ": Could not find
# artifact com.example:foo:jar:1.0 in central (https://repo.maven.apache.org/maven2)".
MAVEN_UNRESOLVED_LIST_RE = re.compile(
    r"The following artifacts could not be resolved: "
    r"(?P<artifacts>\S+?(?: \([^)]*\))?(?:, \S+?(?: \([^)]*\))?)*)(?=: |:?$)"
)
# Matches an element of a list that MAVEN_UNRESOLVED_LIST_RE matches, such as
# "com.example:foo:jar:1.0 (absent)" or "com.example:foo:jar:1.0".  Group "artifact" is the
# artifact's coordinates, such as "com.example:foo:jar:1.0".
MAVEN_LISTED_ARTIFACT_RE = re.compile(r"(?P<artifact>[^\s,]+?)(?: \([^)]*\))?(?:, |$)")
# Matches Maven's report of a request for an artifact that failed for a reason other than
# that the repository does not hold it, such as "Could not transfer artifact
# com.example:foo:jar:1.0 from/to private (https://repo.example.com/maven2): status code:
# 401, reason phrase: Unauthorized (401)".  A transfer failure that is transient, such as
# one with status 503, matches TRANSIENT_RE.
MAVEN_TRANSFER_FAILED_RE = re.compile(r"Could not transfer artifact ")
# Regular expressions, each of which matches Maven's report of an artifact that a
# repository did not serve.  Group "artifact" is the artifact's coordinates, of the form
# GROUP:ARTIFACT:EXTENSION:VERSION or GROUP:ARTIFACT:EXTENSION:CLASSIFIER:VERSION, such
# as "com.example:foo:jar:1.0" or "com.example:foo:jar:sources:1.0".  Group "repository"
# is the URL of the repository, such as "https://repo.maven.apache.org/maven2".
MAVEN_NOT_FOUND_RES = [
    # Matches a report such as "Could not find artifact com.example:foo:jar:1.0 in central
    # (https://repo.maven.apache.org/maven2)".
    re.compile(r"Could not find artifact (?P<artifact>\S+) in \S+ \((?P<repository>[^)\s]+)\)"),
    # Matches a report such as "org.apache.maven.plugins:maven-clean-plugin:jar:3.4.0 was
    # not found in https://repo.maven.apache.org/maven2 during a previous attempt.".  Maven
    # did not request the artifact again, because its local repository records that an
    # earlier request failed.
    re.compile(r"(?P<artifact>\S+) was not found in (?P<repository>\S+) during a previous attempt"),
]

# The `gradlew-retry` script of plume-lib/plume-scripts runs Gradle, and if Gradle fails
# in a way that a retry might fix, then it prints a line about the failure, prints a line
# that matches GRADLEW_RETRY_RETRYING_RE, and runs Gradle again.  These expressions match
# the messages of `gradlew-retry`, so a change to their wording requires a change here.
#
# Matches the line that `gradlew-retry` prints just before it runs Gradle again, such as
# "gradlew-retry: Gradle could not resolve a dependency; retrying in 60 seconds.".
GRADLEW_RETRY_RETRYING_RE = re.compile(r"gradlew-retry: .*; retrying in ")
# Matches the line in which `gradlew-retry` reports that a URL serves a file, such as
# "gradlew-retry: https://repo.maven.apache.org/maven2/org/example/x/1.0/x-1.0.pom
# exists." or "gradlew-retry: https://repo.maven.apache.org/maven2/.../x-1.0.pom exists
# on a mirror of Maven Central.".  Group 1 is the URL.  The URL is either one that Gradle
# listed as a location where it did not find an artifact, or one that `gradlew-retry`
# constructed for a plugin that Gradle did not find.  `gradlew-retry` considers a URL to
# serve a file if the URL yields a 2xx status code, so the line is wrong for a server
# that yields one for a file that it does not hold.
GRADLEW_RETRY_EXISTS_RE = re.compile(
    r"gradlew-retry: (\S+) exists(?: on a mirror of Maven Central)?\.$"
)

# Matches a shell trace line, as `set -x` prints it.
TRACE_LINE_RE = re.compile(r"\++ ")
# Matches a shell trace line that shows a run of `ci-lint-diff` (from
# https://github.com/plume-lib/plume-scripts ), as in "+
# /__w/REPO/REPO/.plume-scripts/ci-lint-diff /tmp/warnings-checkNullness.txt".  Group
# "file" is the file of diagnostics that `ci-lint-diff` reads, as in
# "/tmp/warnings-checkNullness.txt".
CI_LINT_DIFF_TRACE_RE = re.compile(r"\++ (?:\S*/)?ci-lint-diff(?: --debug)? (?P<file>\S+)\s*$")
# Matches a shell trace line that shows a run of `lint-diff.py` (from
# https://github.com/plume-lib/plume-scripts ), which `ci-lint-diff` runs last, as in "+
# /__w/REPO/REPO/.plume-scripts/lint-diff.py --guess-strip /tmp/ci-lint-diff-AbC123.txt
# /tmp/warnings-checkNullness.txt".  Group "file" is the file of diagnostics that
# `lint-diff.py` reads, which is its last argument.
LINT_DIFF_PY_TRACE_RE = re.compile(r"\++ (?:\S*/)?lint-diff\.py(?: \S+)* (?P<file>\S+)\s*$")
# Matches a line that starts with "#" followed by whitespace or by the end of the line.
# Such a line is a shell comment, as `set -o verbose` prints it when a shell reads a
# script, such as `# calls.  This can avoid "403 rate limit exceeded" failures.`, or a
# line of a tool's output, such as a TAP diagnostic or a line of a Java virtual machine's
# fatal error report.  It does not match a comment with no whitespace after "#", such as
# "#Retry on Connection reset", an Azure Pipelines logging command, such as
# "##[error]Bash exited with code '1'.", or a line of Docker BuildKit's output, such as
# "#12 0.345 curl: (56) Recv failure: Connection reset by peer".
COMMENT_LINE_RE = re.compile(r"\s*#+(\s|$)")
# Matches a TAP line that reports a failed test, such as "not ok 1 downloads the file".
# The diagnostics that follow it start with "#", as in "# curl: (56) Recv failure:
# Connection reset by peer".
TAP_NOT_OK_RE = re.compile(r"\s*not ok\b")
# Matches the line that starts a Java virtual machine's fatal error report, such as
# "# A fatal error has been detected by the Java Runtime Environment:" or, from older
# JVMs, "# An unexpected error has been detected by Java Runtime Environment:".  The
# lines of the report all start with "#".  The line that names the signal that crashed
# the JVM, such as "#  SIGSEGV (0xb) at pc=0x000074a6b3df9d00", comes soon after it.
JVM_FATAL_ERROR_RE = re.compile(
    r"\s*#\s*An? (fatal|unexpected) error has been detected by (the )?Java Runtime Environment"
)
# Matches the line of a Java virtual machine's fatal error report that follows the line
# that names the signal, such as "# JRE version: OpenJDK Runtime Environment (8.0_482-b08)"
# or, from older JVMs, "# Java VM: Java HotSpot(TM) Server VM (1.6.0-b105 mixed mode)".
JVM_FATAL_ERROR_VERSION_RE = re.compile(r"\s*#\s*(JRE version|Java VM):")
# Matches the line with which the Checker Framework starts its report of its own crash,
# such as "  ; The Checker Framework crashed.  Please report the crash.  Version: Checker
# Framework 4.5.1, branch master, 2026-12-11, commit 43971ba.", or of the crash of a type
# system that it runs, such as "  ; A type system implementation is buggy.  Please report
# the crash to the maintainer.".  javac indents the later
# lines of the report, such as "  Compilation unit: /src/A.java", "  Last visited tree at
# line 584 column 11:" (followed by that line of the source file), "  Exception:
# java.lang.ClassCastException: ...", and the stack trace's frames, such as "  \tat
# org.checkerframework.dataflow.expression.JavaExpression.fromTree(JavaExpression.java:766)".
CF_CRASH_RE = re.compile(
    r"\s*; (The Checker Framework crashed|A type system implementation is buggy)\."
)
# Matches the line of a report of the Checker Framework's crash that names the source file
# that the Checker Framework was checking, such as "  Compilation unit: /src/A.java".  Group
# "file" is the name of the source file, such as "/src/A.java".
CF_CRASH_COMPILATION_UNIT_RE = re.compile(r"\s*Compilation unit: (?P<file>.*\S)")
# Matches the line of a report of the Checker Framework's crash that gives the position of
# the tree that the Checker Framework visited last, such as "  Last visited tree at line
# 584 column 11:".  The next line of the report is that line of the source file.  Group
# "line" is the line number, such as "584".
CF_CRASH_LAST_TREE_RE = re.compile(r"\s*Last visited tree at line (?P<line>\d+)")
# Matches the line of a report of the Checker Framework's crash that names the exception
# that caused the crash, such as "  Exception: java.lang.ClassCastException: class A
# cannot be cast to class B; java.lang.ClassCastException: class A cannot be cast to
# class B".  Group "exception" is the text after "Exception: ", which repeats the
# exception's description after "; " if the description has one line.
CF_CRASH_EXCEPTION_RE = re.compile(r"\s*Exception: (?P<exception>.*)")
# Matches a frame of a stack trace in a method of the Checker Framework, such as "  \tat
# org.checkerframework.dataflow.expression.JavaExpression.fromTree(JavaExpression.java:766)".
# Group "frame" is the text from "at ", as in "at org.checkerframework.dataflow...".
CF_STACK_FRAME_RE = re.compile(r"\s*(?P<frame>at org\.checkerframework\.\S+)")
# Matches the line with which GitHub Actions starts a step and the script that it echoes
# before running the step, such as "##[group]Run ./gradlew build", which gives the first
# line of the step's script, or "##[group]Run actions/checkout@v4".
GHA_STEP_START_RE = re.compile(r"##\[group\]Run ")
# Matches the line with which GitHub Actions starts a group, such as the header of a step,
# as in "##[group]Run ./gradlew build", or a group that a step's script opens, as with
# "::group::Run unit tests".  GitHub Actions does not nest groups.
GHA_GROUP_START_RE = re.compile(r"##\[group\]")
# Matches the line with which GitHub Actions starts a step that runs an action of a
# repository or a Docker image, such as "##[group]Run actions/checkout@v4" or
# "##[group]Run docker://alpine:3".  It does not match the start of a step that runs a
# local action, such as "##[group]Run ./.github/actions/setup", because a group that a
# script opens can have such a name, as with "::group::Run ./scripts/lint.sh".
GHA_ACTION_STEP_START_RE = re.compile(r"##\[group\]Run (?:[\w.-]+/[\w./-]+@\S+|docker://\S+)\s*$")
# Matches the line with which GitHub Actions ends the script that it echoes before running
# a step.
GHA_SCRIPT_END_RE = re.compile(r"##\[endgroup\]")
# Matches the line with which GitHub Actions follows the script of a step that runs a
# script, such as "shell: /usr/bin/bash -e {0}".  A step that runs an action, such as
# "actions/checkout@v4", has no such line.  The group is the command that runs the script,
# in which "{0}" stands for the file that holds the script.
GHA_SHELL_RE = re.compile(r"\s*shell: (.*\{0\}.*)")
# Matches a line of the script that GitHub Actions echoes before running a step, colored
# as `gh run view` prints it, such as "^[[36;1m./gradlew build^[[0m".  `gh` prints the
# escape character in caret notation, "^[" (a caret and a bracket), and `normalize-log`
# removes only the escape sequences that start with the escape character itself.  The
# group is the line of the script, such as "./gradlew build".  A script can hold text
# that looks like an escape sequence in caret notation, such as "^[[:space:]]", so only
# the color codes at the start and the end of the line are removed.
GHA_COLORED_SCRIPT_LINE_RE = re.compile(r"\^\[\[[0-9;]*m(.*)\^\[\[0m")
# Matches a line with which GitHub Actions reports an error, such as "##[error]Process
# completed with exit code 1." or "##[error]checker found 2 problems".  A step that
# succeeded can report an error too, as with an "::error::" annotation.
GHA_ERROR_RE = re.compile(r"##\[error\]")
# Matches the line with which GitHub Actions reports that a step that runs a script
# failed, such as "##[error]Process completed with exit code 1." or, for a process that
# crashed on Windows, "##[error]Process completed with exit code -1073741819.".
GHA_SCRIPT_FAILED_RE = re.compile(r"##\[error\]Process completed with exit code -?[1-9]")
# Matches the line with which GitHub Actions starts the inputs or the environment of a
# step that runs an action, which it echoes before running the step:  "with:" or
# "env:".  Each line that follows such a line is indented, as in "  fetch-depth: 1".
GHA_ACTION_INPUTS_RE = re.compile(r"(?:with|env):\s*$")
# The step name with which `gh run view --log-failed` labels each line of a job's log
# when it cannot find the log of each step.
GHA_UNKNOWN_STEP_LABEL = "UNKNOWN STEP"
# Matches the line with which Azure Pipelines starts the script that it echoes before
# running a step.
AZURE_SCRIPT_START_RE = re.compile(r"Script contents:")
# Matches the line with which Azure Pipelines ends the script that it echoes before
# running a step, such as
# "========================== Starting Command Output ===========================".
AZURE_SCRIPT_END_RE = re.compile(r".*Starting Command Output")
# Matches the line with which Azure Pipelines starts a task, such as
# "##[section]Starting: Bash".  The group is the task's name.
AZURE_TASK_START_RE = re.compile(r"##\[section\]Starting: (.*)")
# Matches the line with which Azure Pipelines runs the file that holds a step's script
# with bash, such as "/usr/bin/bash /home/vsts/work/_temp/0b6f.sh" or
# "[command]/usr/bin/bash --noprofile --norc /home/vsts/work/_temp/0b6f.sh".  The group is
# the command without the file, such as "/usr/bin/bash --noprofile --norc".
AZURE_BASH_RE = re.compile(r"(?:\[command\])?(\S*\bbash\b.*?)\s+\S+\.sh")
# The command that runs a script of a CircleCI step whose script has no "#!" line, in
# which "{0}" stands for the file that holds the script.
CIRCLECI_DEFAULT_SHELL = "/bin/bash -eo pipefail {0}"

# The scripts of plume-lib/plume-scripts, such as `set-ci-org-and-branch` and `ci-info`,
# print a GitHub API response that yields no answer, as in:
#   set-ci-org-and-branch warning: bad output for https://api.github.com/repos/ORG/REPO/pulls/5
#   ---- start of curl output ----
#   {"message":"API rate limit exceeded for 203.0.113.7. ..."}
#   ---- end of curl output ----
# A line "auth_token is set." can come between the first two lines.  The response is one
# line, because the scripts delete its control characters.  When a request fails,
# `set-ci-org-and-branch` prints a line that names the HTTP status, such as
# "set-ci-org-and-branch warning: HTTP 429 (throttled or forbidden) for URL", which a
# line of advice or the messages of BusyBox `wget` can follow.  A warning about the
# response usually follows those lines, but not when the script needs no answer from the
# response, as for the branch of a CircleCI job, which falls back to $CIRCLE_BRANCH.
# Under `set -x`, the shell also traces each command that prints one of those lines.
# Under `set -o verbose`, a client that runs `eval` on the output of `ci-info` also
# echoes each command that `ci-info` writes, as in "echo 'auth_token is set.';".
# (`set-ci-org-and-branch` is sourced, so under `set -o verbose` the shell echoes its
# text once, when the shell reads it.)  After a warning, the script usually finds the
# answer elsewhere and continues, so the response did not cause a failure.  If the
# script finds no branch elsewhere, it prints a line such as "set-ci-org-and-branch:
# cannot determine the branch of URL" and fails, so the response can show a transient
# failure.  If it finds no organization elsewhere, it prints a line such as
# "set-ci-org-and-branch: using the organization of this clone's origin instead," and
# continues, but that organization can be wrong, so the response can show a transient
# failure too.  So does a response after an error, as in "ci-info error: bad output for
# URL", after which the script exits.  These expressions match the messages of those
# scripts, so a change to their wording requires a change here.
#
# Matches the line in which `set-ci-org-and-branch` reports the HTTP status of a failed
# request, such as "set-ci-org-and-branch warning: HTTP 429 (throttled or forbidden) for
# https://api.github.com/repos/ORG/REPO/pulls/5" or "set-ci-org-and-branch warning: no
# response for https://api.github.com/repos/ORG/REPO/pulls/5".  Group 1 is the script's
# name, and group 2 is the URL.
HTTP_STATUS_WARNING_RE = re.compile(r"\s*(\S+) warning: (?:HTTP \d+.*|no response) for (\S+)$")
# Matches the line of advice that `set-ci-org-and-branch` can print after a line that
# HTTP_STATUS_WARNING_RE matches, such as "  The request was unauthenticated; setting
# GITHUB_PAT or GH_TOKEN raises the rate limit."
STATUS_ADVICE_RE = re.compile(r"\s+The request was unauthenticated;")
# Matches a message of BusyBox `wget`, which `set-ci-org-and-branch` can print after a
# line that HTTP_STATUS_WARNING_RE matches, such as "wget: can't connect to remote host
# (140.82.112.6): Connection refused".  (GNU `wget -q` prints no such message.)
WGET_MESSAGE_RE = re.compile(r"wget: ")
# Matches the line in which such a script warns that a response yields no answer, such
# as "set-ci-org-and-branch warning: bad output for https://api.github.com/repos/ORG/REPO".
# Group 1 is the script's name, and group 2 is the URL.
BAD_OUTPUT_WARNING_RE = re.compile(r"\s*(\S+) warning: bad output for (\S+)$")
# Matches the line that such a script can print between that warning and the response.
AUTH_TOKEN_SET_RE = re.compile(r"\s*auth_token is set\.$")
# Matches the line that starts the response, such as "---- start of curl output ----".
RESPONSE_START_RE = re.compile(r"\s*---- start of \S+ output ----$")
# Matches the line that ends the response, such as "---- end of curl output ----".
RESPONSE_END_RE = re.compile(r"\s*---- end of \S+ output ----$")
# Matches a command that `ci-info` writes for its client to `eval`, as a shell echoes it
# under `set -o verbose` before running it, such as "echo 'auth_token is set.';".
EMITTED_ECHO_RE = re.compile(r"\s*echo '.*';$")
# The line in which such a script reports that, after such a warning, it failed because
# it found no branch elsewhere, such as "set-ci-org-and-branch: cannot determine the
# branch of https://api.github.com/repos/ORG/REPO/pulls/5".  The fields are the script's
# name and the URL.
BAD_OUTPUT_FAILURE = "{}: cannot determine the branch of {}"
# The line in which such a script reports that, after such a warning, it found no
# organization elsewhere and uses one that can be wrong, such as "set-ci-org-and-branch:
# using the organization of this clone's origin instead,".  The field is the script's
# name.
BAD_OUTPUT_FALLBACK = "{}: using the organization of this clone's origin instead,"

# The results of a failed Azure Pipelines job or task.  Azure Pipelines abandons a job
# whose agent stops responding.
AZURE_FAILED = ("failed", "abandoned")
# The results of a successful Azure Pipelines job.
AZURE_SUCCEEDED = ("succeeded", "succeededWithIssues")
# The result of a cancelled Azure Pipelines job.
AZURE_CANCELLED = "canceled"
# The results of an Azure Pipelines build that did not fail.
AZURE_BUILD_NOT_FAILED = ("succeeded", "partiallySucceeded")
# The statuses of a failed CircleCI job.
CIRCLECI_FAILED = ("failed", "infrastructure_fail", "timedout")
# How many times, and how many seconds apart, this command reads the timeline of an Azure
# Pipelines build after rerunning it, to see whether Azure Pipelines reran its cancelled
# jobs.
AZURE_RERUN_CHECKS = 4
AZURE_RERUN_CHECK_INTERVAL = 5
# The text in the response of Azure DevOps to a request whose personal access token has expired.
AZURE_EXPIRED_TOKEN = "Personal Access Token used has expired"
# How long, in seconds, gha_log_failed waits before it retries a request for a log.
GHA_LOG_RETRY_WAIT = 5
# The status of a cancelled CircleCI job or workflow.
CIRCLECI_CANCELLED = "canceled"


class RunnerFailure(str):  # ruff: ignore[subclass-builtin]  -- a UserString is not a str
    """The reason to rerun a job whose runner failed, as the job's CI service reports it.

    An example is "We stopped hearing from agent Azure Pipelines 3.".  This type
    distinguishes the reason from an equal line that is only in the job's log, which does
    not show that the runner failed, because the job itself can print it.
    """

    __slots__ = ()


# The reason to rerun a CircleCI job whose status is "infrastructure_fail".
CIRCLECI_INFRASTRUCTURE_FAILURE = RunnerFailure("CircleCI infrastructure failure")
# Matches the start of an error by which a CI service reports that a job's runner failed.
RUNNER_FAILURE_RE = re.compile("|".join(f"(?:{p})" for p in RUNNER_FAILURE_PATTERNS), re.IGNORECASE)
# The most runs of a job, counting a run whose runner failed, is this multiple of
# `--max-attempts`, which does not count such a run.
RUNNER_FAILURE_LIMIT_MULTIPLE = 2
# The status of a CircleCI workflow that waits for approval.
CIRCLECI_ON_HOLD = "on_hold"
# The conclusions of a failed GitHub Actions job.
GITHUB_FAILED = ("failure", "timed_out")
# The conclusion of a cancelled GitHub Actions job, such as one whose runner shut down.
GITHUB_CANCELLED = "cancelled"
# The conclusions of a GitHub Actions workflow run that did not fail or that requires action,
# such as approval.
GITHUB_RUN_NOT_FAILED = ("success", "neutral", "skipped", "stale", "action_required")
# The statuses of a GitHub Actions workflow run that requires action, such as approval of a
# deployment to an environment.
GITHUB_RUN_ACTION_REQUIRED = ("waiting", "action_required")
# The events for which a GitHub Actions workflow run builds, by default, the run's head
# commit (its "head_sha").  A run for another event can build some other commit:  for
# example, a run for "pull_request" builds a merge of the pull request's head into its
# base, as "refs/pull/N/merge" names it (see gha_merged_base), and a run for
# "pull_request_target" or "workflow_run" builds the last commit of a branch.
GITHUB_EVENTS_BUILDING_HEAD = ("push", "workflow_dispatch", "schedule", "merge_group")


class Cancelled(enum.Enum):
    """The type of CANCELLED, which is distinct from str so that no log line equals it."""

    CANCELLED = "cancelled"


# The reason to rerun a cancelled job that did not fail transiently.
CANCELLED = Cancelled.CANCELLED
# The `gh pr checks` buckets of a check that failed or was cancelled.
PR_CHECK_FAILED = ("fail", "cancel")
# Matches the failure annotation of a GitHub Actions job whose workflow run its
# concurrency group cancelled in favor of a waiting request, such as "Canceling since a
# higher priority waiting request for CI-8598 exists", in which "CI-8598" is the group.
GHA_CONCURRENCY_CANCEL_RE = re.compile(
    r"Canceling since a higher priority waiting request for .* exists"
)
# Matches the error that GitHub Actions reports for a step that exited with a nonzero
# status, such as "##[error]Process completed with exit code 1." in a job's log or
# "Process completed with exit code 1." in a failure annotation.
GHA_EXIT_STATUS_RE = re.compile(r"(?:##\[error\])?Process completed with exit code \d+\.")
# Matches the last line that the GitHub Actions runner writes in the "Set up job" step of
# a job that it set up, such as "2026-12-01T11:54:23.9236248Z Complete job name:
# all_green" (with the timestamp that `gh run view --log-failed` prints).
GHA_SET_UP_END_RE = re.compile(r"(?:\S+Z )?Complete job name: ")
# Matches the first line that the GitHub Actions runner writes in the "Complete job" step
# of a job, such as "2026-12-01T11:54:24.2181346Z Cleaning up orphan processes" or, for a
# job that declares outputs, "2026-12-01T11:54:24.1093812Z Evaluate and set job outputs".
GHA_COMPLETE_JOB_START_RE = re.compile(
    r"(?:\S+Z )?(?:Cleaning up orphan processes|Evaluate and set job outputs)$"
)
# Matches the first line of a step that GitHub Actions runs after a job's steps to clean
# up after an action, such as the step "Post Run actions/checkout@v4", with the timestamp
# that `gh run view --log-failed` prints or without it:  "Post job cleanup.".
GHA_POST_STEP_START_RE = re.compile(r"(?:\S+Z )?Post job cleanup\.$")
# Matches the error that `gh` reports when the file in which it caches the logs of a GitHub
# Actions run is not a valid zip file, such as "failed to get run log: zip: not a valid
# zip file".
GHA_INVALID_ZIP_RE = re.compile(r"zip: not a valid zip file")
# Matches an error of `gh api` that would recur if the command were retried a few seconds
# later.  One such error is a 4xx status, such as "gh: Not Found (HTTP 404)" for a job that
# has no log, "gh: Server Error (HTTP 410)" for a log that GitHub has deleted because it is
# old, or a 403 status for a request that exceeds a rate limit or that the credentials do
# not permit.  If the body of the response is not JSON, `gh api` reports only the status, as
# in "gh: HTTP 404".
GHA_RECURRING_ERROR_RE = re.compile(r"\bHTTP 4\d\d\b")
# Matches the error that Azure Pipelines or GitHub Actions reports for a job that ran
# longer than its time limit, which the CI service reports as cancelled, such as "The
# job running on agent Azure Pipelines 3 ran longer than the maximum time of 60 minutes."
# (Azure Pipelines) or "The job running on runner GitHub Actions 2 has exceeded the
# maximum execution time of 360 minutes." (GitHub Actions).
JOB_TIMEOUT_RE = re.compile(
    r"ran longer than the maximum time of|has exceeded the maximum execution time of"
)
# Matches the line with which GitHub Actions or Azure Pipelines reports that a step ran
# longer than its own time limit, such as "##[error]The action 'Run tests' has timed out
# after 30 minutes." (GitHub Actions, for a step's "timeout-minutes") or "##[error]The
# task has timed out." (Azure Pipelines, for a task's "timeoutInMinutes").
STEP_TIMEOUT_RE = re.compile(
    r"##\[error\](?:The action '.*' has timed out after \d+ minutes|The task has timed out)"
)
# Matches the line with which CircleCI reports that a step ran longer than its time limit,
# such as "Too long with no output (exceeded 10m0s): context deadline exceeded".
CIRCLECI_STEP_TIMEOUT_RE = re.compile(r"context deadline exceeded$")
# Matches the line in which `wget` reports that it received SIGHUP and writes the rest of
# its output to a file, as in "Redirecting output to 'wget-log'." (whose quotes are curly
# in a UTF-8 locale) or, if that file exists, "Redirecting output to 'wget-log.1'.".  The
# regular expression is anchored, so that it does not match a command that a shell echoes
# under `set -o verbose`.
WGET_SIGHUP_RE = re.compile(r"^\s*Redirecting output to ['\u2018`]wget-log(\.\d+)?['\u2019]\.$")
# Matches the line with which a CI service reports, in the output of a step, that it stopped
# the step, as when the step or its job ran longer than its time limit:  a line that
# STEP_TIMEOUT_RE matches, "##[error]The operation was canceled." (GitHub Actions or Azure
# Pipelines), or "Too long with no output (exceeded 10m0s): context deadline exceeded"
# (CircleCI).
STOPPED_RE = re.compile(
    rf"{STEP_TIMEOUT_RE.pattern}|##\[error\]The operation was canceled\."
    r"|Too long with no output \(exceeded "
)
# The most lines of a timed-out step's output that FailedStep.last_lines holds.
LAST_LINES_COUNT = 5


def stopped_line(lines: list[str]) -> int:
    """Return the index of the line that reports that the CI service stopped a step.

    The step's own output can hold such a line, as when the step prints a downloaded log,
    so the result is the last such line.

    Args:
        lines: the lines of the output of a step, as normalize_log returns them.

    Returns:
        The index of the last line that STOPPED_RE matches, or the number of lines if it
        matches none.
    """
    return next((i for i in reversed(range(len(lines))) if STOPPED_RE.match(lines[i])), len(lines))


def last_lines(lines: list[str]) -> tuple[str, ...] | None:
    """Return the last nonblank lines of `lines` before the CI service stopped the step.

    Args:
        lines: the lines of the output of one step that ran longer than its time limit,
            or whose job did, as normalize_log returns them.

    Returns:
        The lines that precede the one whose index stopped_line returns, in order, without
        leading or trailing whitespace.  There are at most LAST_LINES_COUNT of them.  The
        result is None if there are none.
    """
    nonblank = [line.strip() for line in lines[: stopped_line(lines)] if line.strip()]
    return tuple(nonblank[-LAST_LINES_COUNT:]) or None


###########################################################################
### Classifying logs
###


def normalize_log(log: str) -> str:
    """Return the given log without the formatting that a CI service or a terminal adds.

    If `normalize-log` cannot be run or fails, this exits the program, because then it
    would fail for every log.

    Args:
        log: a log of a CI job.

    Returns:
        The log, as `normalize-log` prints it.
    """
    try:
        return subprocess.run(
            [NORMALIZE_LOG],
            input=log,
            capture_output=True,
            check=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        sys.exit(f"{PROGRAM}: cannot run {NORMALIZE_LOG}: {request_util.failure(e)}")


def is_shell_echo(line: str) -> bool:
    """Return True if the given line is a command that a shell printed before running it.

    Args:
        line: a line of a log.

    Returns:
        True if the line is a shell trace line, as `set -x` prints it, or a command that
        `ci-info` writes for its client to `eval`, as `set -o verbose` echoes it.
    """
    return bool(TRACE_LINE_RE.match(line) or EMITTED_ECHO_RE.match(line))


class WarnedResponse(NamedTuple):
    """A GitHub API response that a script of plume-lib/plume-scripts warned about.

    Attributes:
        end: the index of the line that follows the response, in a list of the lines of
            a log.
        failures: the lines that report that the response can have caused a failure,
            that is, the line that BAD_OUTPUT_FAILURE gives for the response, such as
            "set-ci-org-and-branch: cannot determine the branch of URL", and the line that
            BAD_OUTPUT_FALLBACK gives for the script.
        lines: the lines that the script printed about the response, from the line that
            HTTP_STATUS_WARNING_RE or BAD_OUTPUT_WARNING_RE matches through the line before
            end, without the commands that a shell echoes among them.
    """

    end: int
    failures: tuple[str, str]
    lines: list[str]


def response_end(lines: list[str], start: int) -> int | None:
    """Return the index of the line that follows the response that starts at the given line.

    The response follows a line that BAD_OUTPUT_WARNING_RE matches.  It consists of an
    optional line that AUTH_TOKEN_SET_RE matches, a line that RESPONSE_START_RE matches,
    the response itself, which is one line, and a line that RESPONSE_END_RE matches.
    Commands that a shell echoes, as `is_shell_echo` determines, can come among those
    lines.  If the line that follows the response itself does not match RESPONSE_END_RE,
    then the response ends with the response itself.

    Args:
        lines: the lines of a log.
        start: the index of a line in lines.

    Returns:
        The index of the line that follows the response, or None if the lines from the
        given one on are not a response of that form.
    """
    i = start
    while i < len(lines) and (is_shell_echo(lines[i]) or AUTH_TOKEN_SET_RE.match(lines[i])):
        i += 1
    if i == len(lines) or not RESPONSE_START_RE.match(lines[i]):
        return None
    i += 1
    while i < len(lines) and is_shell_echo(lines[i]):
        i += 1
    end = min(i + 1, len(lines))
    i = end
    while i < len(lines) and is_shell_echo(lines[i]):
        i += 1
    if i < len(lines) and RESPONSE_END_RE.match(lines[i]):
        end = i + 1
    return end


def warned_response(lines: list[str], start: int) -> WarnedResponse | None:
    """Return the warned GitHub API response that starts at the given line.

    A warned response starts with a line that HTTP_STATUS_WARNING_RE or
    BAD_OUTPUT_WARNING_RE matches.  After a line that HTTP_STATUS_WARNING_RE matches come
    the lines that STATUS_ADVICE_RE or WGET_MESSAGE_RE matches, and then, if the next line
    is a warning that BAD_OUTPUT_WARNING_RE matches about the same URL, that warning.
    After a line that BAD_OUTPUT_WARNING_RE matches comes the response, as `response_end`
    describes.  Commands that a shell echoes, as `is_shell_echo` determines, can come
    among those lines.  If no such warning and response follow a line that
    HTTP_STATUS_WARNING_RE matches, the warned response ends before the first line after
    it that is none of those.

    Args:
        lines: the lines of a log.
        start: the index of a line in lines.

    Returns:
        The warned response, or None if no warned response starts at the line.
    """
    status = HTTP_STATUS_WARNING_RE.match(lines[start])
    i = start
    if status:
        i += 1
        while i < len(lines) and (
            is_shell_echo(lines[i])
            or STATUS_ADVICE_RE.match(lines[i])
            or WGET_MESSAGE_RE.match(lines[i])
        ):
            i += 1
    warning = BAD_OUTPUT_WARNING_RE.match(lines[i]) if i < len(lines) else None
    end = None
    if warning and not (status and status.groups() != warning.groups()):
        end = response_end(lines, i + 1)
    if end is None:
        warning = None
        end = i
    match = status or warning
    if not match:
        return None
    script, url = match.groups()
    return WarnedResponse(
        end,
        (BAD_OUTPUT_FAILURE.format(script, url), BAD_OUTPUT_FALLBACK.format(script)),
        [line for line in lines[start:end] if not is_shell_echo(line)],
    )


def omit_warned_responses(lines: list[str]) -> list[str]:
    """Return the given lines without the GitHub API responses that scripts warned about.

    A warned response, as `warned_response` determines it, is omitted, because after
    such a warning, a script of plume-lib/plume-scripts usually finds the answer
    elsewhere and continues, so the response did not cause a failure.  If the script
    later reports that the response can have caused a failure, in one of the lines that
    BAD_OUTPUT_FAILURE and BAD_OUTPUT_FALLBACK give, then the lines of the warned response
    appear just before that line.

    Args:
        lines: the lines of a log.

    Returns:
        The lines, without the warned responses that did not cause a failure.
    """
    result = []
    # Maps each line that reports that a warned response can have caused a failure to the
    # latest warned response that the line would report.
    reported: dict[str, WarnedResponse] = {}
    i = 0
    while i < len(lines):
        response = warned_response(lines, i)
        if response:
            reported.update(dict.fromkeys(response.failures, response))
            i = response.end
            continue
        cause = reported.get(lines[i].strip())
        if cause:
            result.extend(cause.lines)
            for failure in cause.failures:
                if reported.get(failure) is cause:
                    del reported[failure]
        result.append(lines[i])
        i += 1
    return result


class ExaminedLine(NamedTuple):
    """A line of a log that examined_log_lines returns."""

    text: str
    """The line, as `normalize-log` prints it."""
    comment: bool
    """True if COMMENT_LINE_RE matches the line and the line is not the output of a tool
    that examined_log_lines recognizes."""


def examined_log_lines(log: str) -> list[ExaminedLine]:
    """Return the lines of the given log that are examined for a transient failure, and comments.

    The result omits the scripts that Azure Pipelines (between "Script contents:" and
    "Starting Command Output") and GitHub Actions (in a step's header, as
    gha_step_header_end describes it) echo before running a step.  It includes a group
    that a step's script opens, even one whose name starts with "Run ", as with
    "::group::Run unit tests", because that group holds the script's output.  It omits
    an empty group whose name starts with "Run ", such as the header of a step that runs
    a local action that has no inputs, as in "##[group]Run ./.github/actions/check".  It
    includes the log's shell trace lines, as `set -x` prints them.  This procedure marks
    as a comment each line that COMMENT_LINE_RE matches, such as a shell comment, except
    for two kinds of tool output:  the diagnostics that immediately follow a TAP line
    that reports a failed test ("not ok"), up to the next line that COMMENT_LINE_RE does
    not match, and a Java virtual machine's fatal error report up to the line that gives
    the JVM's version, which follows the line that names the signal that crashed the JVM.
    Other lines, such as another process's output, can come between the lines of the
    report.  The result omits the GitHub API responses that scripts of
    plume-lib/plume-scripts warn about, as `omit_warned_responses` describes.

    Args:
        log: a log of the failed steps of a CI job.

    Returns:
        The examined lines.
    """
    result = []
    lines = omit_warned_responses(normalize_log(log).splitlines())
    # True while the line is in a script that Azure Pipelines echoes.
    in_azure_script = False
    # The index of the "##[endgroup]" line of the GitHub Actions step header that the line
    # is in or that the previous one ended, or -1 if no step header has started.
    gha_header_end = -1
    # True if the line follows a TAP line that reports a failed test, and every line since
    # that one matches COMMENT_LINE_RE.
    in_tap_diagnostics = False
    # True if the line follows the start of a Java virtual machine's fatal error report
    # but does not follow the line that gives the JVM's version.
    in_jvm_report = False
    for i, line in enumerate(lines):
        if in_azure_script:
            in_azure_script = not AZURE_SCRIPT_END_RE.match(line)
            continue
        if i <= gha_header_end:
            continue
        in_azure_script = bool(AZURE_SCRIPT_START_RE.match(line))
        header_end = gha_step_header_end(lines, i)
        if (
            header_end is None
            and GHA_STEP_START_RE.match(line)
            and i + 1 < len(lines)
            and GHA_SCRIPT_END_RE.match(lines[i + 1])
        ):
            # An empty group holds no output, whether or not it is a step's header.
            header_end = i + 1
        if header_end is not None:
            gha_header_end = header_end
        is_comment = bool(COMMENT_LINE_RE.match(line))
        in_tap_diagnostics = is_comment and in_tap_diagnostics
        if JVM_FATAL_ERROR_RE.match(line):
            in_jvm_report = True
        is_output = in_tap_diagnostics or in_jvm_report
        if JVM_FATAL_ERROR_VERSION_RE.match(line):
            in_jvm_report = False
        if TAP_NOT_OK_RE.match(line):
            in_tap_diagnostics = True
        if not in_azure_script and header_end is None:
            result.append(ExaminedLine(line, is_comment and not is_output))
    return result


def examined_lines(log: str, traces: bool = False) -> list[str]:
    """Return the lines of the given log that are examined for a transient failure.

    The result is the lines that examined_log_lines returns, without the lines that it
    marks as comments, and without shell trace lines unless `traces` is true.

    Args:
        log: a log of the failed steps of a CI job.
        traces: True if the result includes the log's shell trace lines, as `set -x`
            prints them, except those in an omitted script.

    Returns:
        The examined lines, as `normalize-log` prints them.
    """
    return [
        line.text
        for line in examined_log_lines(log)
        if not line.comment and (traces or not TRACE_LINE_RE.match(line.text))
    ]


def searched_locations(lines: list[str]) -> list[str]:
    """Return the locations in the list that the given lines start with.

    Gradle writes the list to standard error, so a line that Gradle writes to standard
    output, such as "Deprecated Gradle features were used in this build, ...", can
    interrupt the list in a log that holds both.

    Args:
        lines: the lines of a log that follow a "Searched in the following locations:"
            line.

    Returns:
        The locations, each a URL.  If a line that matches REQUIRED_BY_RE ends the list,
        that is, if it precedes every line that matches CAUSE_LINE_RE or
        GRADLE_SECTION_RE, then they are all the locations before that line.  Otherwise,
        they are the locations before the first line that is not a location.
    """
    for i, line in enumerate(lines):
        if REQUIRED_BY_RE.fullmatch(line):
            matches = [SEARCHED_LOCATION_RE.match(earlier) for earlier in lines[:i]]
            return [match[1] or match[2] for match in matches if match]
        if CAUSE_LINE_RE.match(line) or GRADLE_SECTION_RE.match(line):
            break
    locations = []
    for line in lines:
        match = SEARCHED_LOCATION_RE.match(line)
        if not match:
            break
        locations.append(match[1] or match[2])
    return locations


def serves_file(url: str) -> bool:
    """Return True if the given URL serves a file now.

    The server's answer for the URL is requested at most once per process, because Gradle
    often reports the same location for several configurations and projects.  A server
    that cannot be reached is asked again the next time.

    Args:
        url: a URL, such as
            "https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.pom".

    Returns:
        True if the server responds to a HEAD request of the URL with a successful status,
        after following redirects; False if it responds with an error status or cannot
        be reached.
    """
    try:
        return head_status(url) < 400
    except request_util.REQUEST_ERRORS:
        return False


@functools.cache
def head_status(url: str) -> int:
    """Return the HTTP status with which the server responds to a HEAD request of `url`.

    The result for each URL is computed once per process.  If the server cannot be
    reached, as for a timeout, the exception in request_util.REQUEST_ERRORS that
    request_util.head raises propagates, so the failure is not remembered.  The request
    transfers no file, even after a redirect.

    Args:
        url: a URL, such as
            "https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.pom".

    Returns:
        The error status, such as 404, if the server responds with one after redirects are
        followed; otherwise 200.
    """
    try:
        request_util.head(url)
    except urllib.error.HTTPError as e:
        e.close()
        return e.code
    return 200


def missing_snapshots(lines: list[str]) -> tuple[str, ...]:
    """Return the snapshots that Gradle needed but Maven Central's snapshot repository lacks.

    A snapshot is an artifact whose version ends with "-SNAPSHOT".  The repository deletes a
    snapshot some time after its publication (after 90 days, in 2026).  Then each job that
    needs the snapshot fails, whatever change it tests, until somebody publishes the
    snapshot again.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The snapshots, each once and in the order of the log, such as
        ("org.plumelib:plume-util:2.1.0-SNAPSHOT",).  Each is a snapshot that a failure in
        the last run of Gradle, as last_gradle_run returns it, reports that Gradle did not
        find after it searched Maven Central's snapshot repository, and for which that
        repository now responds with status 404.  The result omits a snapshot if the
        repository cannot be reached or responds with another status, such as 429.
    """
    # Maps the location of each snapshot's metadata to the snapshot, so that this requests
    # each location once even if many failures report it and the server cannot be reached.
    snapshots: dict[str, str] = {}
    for block in failure_blocks(last_gradle_run(lines)):
        for i, line in enumerate(block[:-1]):
            snapshot = SNAPSHOT_NOT_FOUND_RE.fullmatch(line)
            if snapshot is None or not SEARCHED_LOCATIONS_RE.match(block[i + 1]):
                continue
            for location in searched_locations(block[i + 2 :]):
                if SNAPSHOT_METADATA_RE.fullmatch(location):
                    snapshots[location] = snapshot[1]
    result = []
    for location, name in snapshots.items():
        with contextlib.suppress(*request_util.REQUEST_ERRORS):
            if head_status(location) == 404:
                result.append(name)
    return tuple(result)


def failure_block_ranges(lines: list[str]) -> list[range]:
    """Return the positions of the descriptions of the failures that Gradle reported in `lines`.

    Gradle describes each failure in a block that follows a line that matches
    WHAT_WENT_WRONG_RE and ends before the next line that matches GRADLE_SECTION_RE, such
    as "* Try:".

    Args:
        lines: lines of a log.

    Returns:
        For each block, in the order of the log, the range of the indices in `lines` of the
        block's lines.
    """
    ranges = []
    for i, line in enumerate(lines):
        if not WHAT_WENT_WRONG_RE.search(line):
            continue
        end = next(
            (j for j in range(i + 1, len(lines)) if GRADLE_SECTION_RE.match(lines[j])),
            len(lines),
        )
        ranges.append(range(i + 1, end))
    return ranges


def failure_blocks(last_run: list[str]) -> list[list[str]]:
    """Return the descriptions of the failures that Gradle reported in the given run.

    Args:
        last_run: a run of Gradle, as the lines of its log.

    Returns:
        The blocks whose positions failure_block_ranges returns, each a list of the lines of
        the log that follow a line that matches WHAT_WENT_WRONG_RE, such as ["Execution
        failed for task ':compileJava'.", "> Could not resolve all files for configuration
        ':compileClasspath'.", ...].
    """
    return [last_run[block.start : block.stop] for block in failure_block_ranges(last_run)]


def plugin_portal_location(block: list[str]) -> str | None:
    """Return the location in the Gradle Plugin Portal of the plugin that Gradle did not find.

    The given block describes only a failure to find a plugin if its first line, and no
    other line of it, matches PLUGIN_NOT_FOUND_RE, and no line of it matches
    CAUSE_LINE_RE.  A line that matches CAUSE_LINE_RE, such as "> Could not resolve ...",
    describes another failure.  Gradle searched the Gradle Plugin Portal for the plugin's
    artifact if some line of the block matches PLUGIN_ARTIFACT_RE, the next line matches
    SEARCHED_REPOSITORIES_RE, and PLUGIN_PORTAL_NAME is one of the names of the
    repositories that Gradle lists after that line.  Gradle gives that name to the
    repository that `gradlePluginPortal()` declares even if the build changes the
    repository's URL, as with the system property
    `org.gradle.internal.plugins.portal.url.override`.  For such a build, the result is a
    location where Gradle did not search, and only `--max-attempts` limits the reruns of
    a job whose plugin that location serves.

    Args:
        block: a description of a failure of Gradle, as an element of the result of
            failure_blocks, such as ["Plugin [id: 'org.example.x', version: '1.0'] was not
            found in any of the following sources:", ...].

    Returns:
        The URL of the .pom file of the plugin's artifact in the Gradle Plugin Portal,
        such as
        "https://plugins.gradle.org/m2/org/example/x/org.example.x.gradle.plugin/1.0/org.example.x.gradle.plugin-1.0.pom",
        or None if the block does not describe only a failure to find a plugin for which
        Gradle searched the Gradle Plugin Portal.
    """
    if (
        not block
        or not PLUGIN_NOT_FOUND_RE.match(block[0])
        or any(PLUGIN_NOT_FOUND_RE.search(line) for line in block[1:])
        or any(CAUSE_LINE_RE.match(line) for line in block)
    ):
        return None
    for i, line in enumerate(block[:-1]):
        artifact = PLUGIN_ARTIFACT_RE.fullmatch(line)
        searched = SEARCHED_REPOSITORIES_RE.match(block[i + 1])
        if artifact is None or searched is None:
            continue
        indentation = len(searched[1])
        repositories = []
        for repository in block[i + 2 :]:
            if not repository.strip() or len(repository) - len(repository.lstrip()) <= indentation:
                break
            repositories.append(repository.strip())
        if PLUGIN_PORTAL_NAME not in repositories:
            return None
        group, name, version = artifact.group("group", "name", "version")
        return f"{PLUGIN_PORTAL_URL}{group.replace('.', '/')}/{name}/{version}/{name}-{version}.pom"
    return None


def only_missing_artifacts(last_run: list[str]) -> bool:
    """Return True if Gradle reported failures in the given run, all for missing artifacts.

    Gradle describes each failure in a block, an element of the result of failure_blocks.
    The block describes only a failure to find a plugin if plugin_portal_location returns
    a location for it.  Otherwise, the block describes only a failure to find artifacts
    if no line of it matches PLUGIN_NOT_FOUND_RE, some line of it matches
    COULD_NOT_RESOLVE_RE, and each later line of it that matches
    CAUSE_LINE_RE also matches COULD_NOT_RESOLVE_RE, COULD_NOT_FIND_RE, or
    IDENTICAL_FAILURES_RE.  The lines before the first line that matches
    COULD_NOT_RESOLVE_RE describe what failed because of it.  A later cause, such as ">
    Could not resolve com.example:x:1.0." followed by a 401 status, "> No matching variant
    of ...", or "> Conflict found for ...", is another failure.  A compiler warning is not
    a separate failure, because it is a failure only under -Werror, which Gradle reports
    as a failure of the compilation task.

    Args:
        last_run: a run of Gradle, as the lines of its log.

    Returns:
        True if Gradle reported at least one failure, and each one is a failure to find
        a plugin in the Gradle Plugin Portal or a failure to find artifacts.  The result
        is False for a run in which Gradle reported
        that it did not find an artifact but reported no failure, as `./gradlew
        dependencies` does.
    """
    found = False
    for block in failure_blocks(last_run):
        if plugin_portal_location(block) is not None:
            found = True
            continue
        if any(PLUGIN_NOT_FOUND_RE.search(block_line) for block_line in block):
            return False
        resolution = next(
            (j for j, block_line in enumerate(block) if COULD_NOT_RESOLVE_RE.search(block_line)),
            None,
        )
        if resolution is None or any(
            CAUSE_LINE_RE.match(block_line)
            and not COULD_NOT_RESOLVE_RE.search(block_line)
            and not COULD_NOT_FIND_RE.search(block_line)
            and not IDENTICAL_FAILURES_RE.search(block_line)
            for block_line in block[resolution + 1 :]
        ):
            return False
        found = True
    return found


def missing_artifacts_reason(lines: list[str], last_run: list[str]) -> str | None:
    """Return the line that shows that the plugins and artifacts that Gradle did not find exist.

    The result shows a transient failure only if the last run of Gradle failed only
    because it did not find plugins and artifacts, and for each such plugin, the location
    that plugin_portal_location returns for it serves it, and for each such artifact,
    some location where Gradle searched for it serves it, or the Gradle Plugin Portal is
    the only location that Gradle searched for it.  A location serves a plugin or an
    artifact if `gradlew-retry` reported that it does, in a line that matches
    GRADLEW_RETRY_EXISTS_RE, or if serves_file returns True for it.  A repository such as
    Maven Central sometimes fails, for a minute or more, to serve an artifact that it
    holds.  A plugin or an artifact that no location serves, such as a misspelled one,
    prevents a transient failure.  So does a run for which only_missing_artifacts returns
    False, such as one in which Gradle did not report that it searched the Gradle Plugin
    Portal for a plugin, or one in which Gradle also reported another failure.  Gradle
    does not report the URLs where it searched for a plugin, only the names of the
    repositories.  A failure outside Gradle, such as a
    failure of a later step of the CI job, is not detected.  An artifact also prevents a
    transient failure if the line that reports it, which matches CAUSE_LINE_RE and
    COULD_NOT_FIND_RE, is not followed by a line that matches SEARCHED_LOCATIONS_RE, or if
    it matches DYNAMIC_VERSION_NOT_FOUND_RE.  No version satisfies such a dynamic version,
    such as "2.+", even if a location that Gradle lists for it, such as maven-metadata.xml
    or the .pom of a version that a rule rejected, exists.  The locations are requested
    only for an artifact for which `gradlew-retry` reported no location, and only those
    that PROBED_LOCATION_RE or SNAPSHOT_METADATA_RE matches.  So an artifact that Gradle
    searched for only in a repository that is not public prevents a transient failure.

    Args:
        lines: the lines of a log of the failed steps of a CI job.
        last_run: the lines of the log from the last run of Gradle, a suffix of lines.

    Returns:
        For the first plugin that the last run did not find, the line in which
        `gradlew-retry` reported that its location in the Gradle Plugin Portal serves it
        or, if there is none, a line that names that location, such as
        "https://plugins.gradle.org/m2/org/example/x/org.example.x.gradle.plugin/1.0/org.example.x.gradle.plugin-1.0.pom
        exists now.".  If the last run found every plugin, then for the first artifact
        that the last run did not find, the line in which
        `gradlew-retry` reported a location that serves it or, if there is none and
        Gradle searched only the Gradle Plugin Portal, the line that reports the artifact,
        such as "> Could not find org.slf4j:slf4j-api:1.7.36." or, otherwise, a line
        that names the first location that serves it now, such as
        "https://repo.maven.apache.org/maven2/org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.pom
        exists now.".  The line is without leading whitespace and truncated to 200
        characters.  The result is None if the log does not show such a transient
        failure.
    """
    if not only_missing_artifacts(last_run):
        return None
    # Maps each URL that `gradlew-retry` reported to serve a file, to the first line that
    # reported it.
    existing: dict[str, str] = {}
    for line in lines:
        match = GRADLEW_RETRY_EXISTS_RE.search(line)
        if match:
            existing.setdefault(match[1], line.lstrip()[:200])
    result = None
    for block in failure_blocks(last_run):
        location = plugin_portal_location(block)
        if location is None:
            continue
        reason = existing.get(location)
        if reason is None:
            if not serves_file(location):
                return None
            reason = f"{location} exists now."[:200]
        result = result or reason
    for i, line in enumerate(last_run):
        if CAUSE_LINE_RE.match(line) and COULD_NOT_FIND_RE.search(line):
            if (
                DYNAMIC_VERSION_NOT_FOUND_RE.search(line)
                or i + 1 == len(last_run)
                or not SEARCHED_LOCATIONS_RE.match(last_run[i + 1])
            ):
                return None
            locations = searched_locations(last_run[i + 2 :])
            reason = next((existing[loc] for loc in locations if loc in existing), None)
            if (
                reason is None
                and locations
                and all(loc.startswith(PLUGIN_PORTAL_URL) for loc in locations)
            ):
                reason = line.lstrip()[:200]
            if reason is None:
                served = next(
                    (
                        loc
                        for loc in locations
                        if (
                            PROBED_LOCATION_RE.fullmatch(loc) or SNAPSHOT_METADATA_RE.fullmatch(loc)
                        )
                        and serves_file(loc)
                    ),
                    None,
                )
                if served is None:
                    return None
                reason = f"{served} exists now."[:200]
            result = result or reason
    return result


def slow_typechecking_reason(lines: list[str]) -> str | None:
    """Return the line of the given log that shows that type-checking was too slow.

    The result is a line that matches SLOW_TYPECHECKING_RE.  It shows a transient failure
    only if javac failed because the Checker Framework warned that type-checking was too
    slow and the -Werror command-line option was given, and javac reported no other
    warning or error.  The time that type-checking takes depends on how busy the CI
    machine is, so a rerun often avoids the warning.  Code that is slow to type-check on
    every run also yields the warning; only `--max-attempts` limits the reruns of such a
    failure.  A failure other than javac's, such as a test failure in another project of
    a Gradle build that runs with `--continue`, is not detected.

    Args:
        lines: the lines of a log of the failed steps of a CI job.

    Returns:
        The first line that shows that type-checking was too slow, without leading
        whitespace and truncated to 200 characters, or None if the log does not show such
        a transient failure.
    """
    result = None
    found_werror = False
    for line in lines:
        if SLOW_TYPECHECKING_RE.search(line):
            result = result or line.lstrip()[:200]
        elif COMPILER_DIAGNOSTIC_RE.search(line):
            return None
        found_werror = found_werror or bool(WERROR_RE.search(line))
    return result if found_werror else None


class TimedCommand(NamedTuple):
    """A Gradle or Maven build whose duration a log reports.

    Attributes:
        tool: "Gradle" or "Maven".
        seconds: how long the build took.
        line: the line of the log that reports the duration, such as "BUILD SUCCESSFUL in
            1m 23s", without leading or trailing whitespace.
    """

    tool: str
    seconds: float
    line: str


def timed_command(line: str) -> TimedCommand | None:
    """Return the Gradle or Maven build whose duration the given line reports.

    Args:
        line: a line of a log, as `normalize-log` prints it.

    Returns:
        The build, or None if the line matches neither GRADLE_DURATION_RE nor
        MAVEN_DURATION_RE.
    """
    line = line.strip()
    gradle = GRADLE_DURATION_RE.match(line)
    if gradle:
        unit_seconds = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}
        seconds = sum(
            int(n) * unit_seconds[unit] for n, unit in GRADLE_DURATION_PART_RE.findall(gradle[1])
        )
        return TimedCommand("Gradle", seconds, line)
    maven = MAVEN_DURATION_RE.match(line)
    if maven:
        first, second, unit = maven.groups()
        if unit == "s":
            seconds = float(first)
        elif unit == "min":
            seconds = int(first) * 60 + int(second or 0)
        else:
            seconds = int(first) * 3600 + int(second or 0) * 60
        return TimedCommand("Maven", seconds, line)
    return None


class CommandKey(NamedTuple):
    """The identity of a Gradle or Maven build in a log of a GitHub Actions job.

    The same build in another log of the same job, such as the log of an earlier run, has
    the same key.

    Attributes:
        step: the line that starts the step that ran the build, such as "##[group]Run
            ./gradlew build", or None if no such line precedes the build.
        command: the last shell trace line, as `set -x` prints it, of the step before the
            build, such as "+ ./gradlew build", or None if the step has none.
        tool: "Gradle" or "Maven".
        occurrence: how many earlier successful builds in the log have the same step,
            command, and tool, such as 0 for the first one.
    """

    step: str | None
    command: str | None
    tool: str
    occurrence: int


def timed_commands(log: str) -> dict[CommandKey, TimedCommand]:
    """Return the successful Gradle and Maven builds that `log` reports the durations of.

    A failed build, such as one that `gradlew-retry` retries, is omitted.

    Args:
        log: the whole log of a GitHub Actions job.

    Returns:
        A map from the key of each build to the build, as timed_command returns it, in the
        order of the log.
    """
    result: dict[CommandKey, TimedCommand] = {}
    occurrences: collections.Counter[tuple[str | None, str | None, str]] = collections.Counter()
    step = None
    command = None
    # The index of the "##[endgroup]" line of the last step header, as gha_step_header_end
    # returns it, or -1 if no step header has started.
    header_end = -1
    maven_failed = False
    lines = normalize_log(log).splitlines()
    for i, line in enumerate(lines):
        if i <= header_end:
            continue
        if (end := gha_step_header_end(lines, i)) is not None:
            step, command, header_end = line.strip(), None, end
            continue
        if TRACE_LINE_RE.match(line):
            command = line.strip()
            continue
        if maven_result := MAVEN_RESULT_RE.match(line.strip()):
            maven_failed = maven_result[1] == "FAILURE"
            continue
        build = timed_command(line)
        if build is None:
            continue
        failed = maven_failed if build.tool == "Maven" else build.line.startswith("BUILD FAILED")
        if failed:
            continue
        identity = (step, command, build.tool)
        result[CommandKey(*identity, occurrences[identity])] = build
        occurrences[identity] += 1
    return result


def slow_runner_reason(log: str, reference_log: str, reference_url: str) -> str | None:
    """Return why `log`, the log of a timed-out job, shows that the job's runner was slow.

    The runner was slow if the job's commands took much longer than the same commands in
    `reference_log`, the log of a successful run of the same job.  A command is a
    successful Gradle or Maven build that reports how long it took, and the same command
    in the other log is the one with the same key, as timed_commands determines them.  The
    timed-out job's last command never completed, so it reports no duration.  The runner
    was slow if at least SLOW_RUNNER_MIN_COMMANDS commands of the timed-out job have the
    same command in the reference job that took at least SLOW_RUNNER_MIN_SECONDS there,
    and each of those commands took at least SLOW_RUNNER_FACTOR times as long in the
    timed-out job.  A change that makes one command slow, such as a change that slows the
    type-checking of one project, does not slow the other commands, such as the build of
    the tool itself, so it does not make the runner seem slow.  A change that slows every
    command, such as a change that misses a build cache that the reference job hit, does.

    Args:
        log: the whole log of a job that ran longer than its time limit.
        reference_log: the whole log of a successful run of the same job.
        reference_url: the URL of the successful job; used for diagnostics.

    Returns:
        The first compared command of each log and the least factor by which the compared
        commands slowed, such as "BUILD SUCCESSFUL in 8m 45s (versus BUILD SUCCESSFUL in
        1m 23s in URL); each of 9 builds took at least 3.3 times as long", or None if the
        log does not show that the runner was slow.
    """
    reference = timed_commands(reference_log)
    pairs = [
        (command, reference[key])
        for key, command in timed_commands(log).items()
        if key in reference and reference[key].seconds >= SLOW_RUNNER_MIN_SECONDS
    ]
    if len(pairs) < SLOW_RUNNER_MIN_COMMANDS:
        return None
    factor = min(command.seconds / ref.seconds for command, ref in pairs)
    if factor < SLOW_RUNNER_FACTOR:
        return None
    command, ref = pairs[0]
    return (
        f"{command.line} (versus {ref.line} in {reference_url});"
        f" each of {len(pairs)} builds took at least {factor:.1f} times as long"
    )


def maven_artifact_url(artifact: str, repository: str) -> str | None:
    """Return the URL of the given artifact's file in the given Maven repository.

    Args:
        artifact: an artifact's coordinates, of the form GROUP:ARTIFACT:EXTENSION:VERSION
            or GROUP:ARTIFACT:EXTENSION:CLASSIFIER:VERSION, such as
            "org.apache.maven.plugins:maven-clean-plugin:jar:3.4.0".
        repository: the URL of a Maven repository, such as
            "https://repo.maven.apache.org/maven2".

    Returns:
        The URL, such as "https://repo.maven.apache.org/maven2/org/apache/maven/plugins/
        maven-clean-plugin/3.4.0/maven-clean-plugin-3.4.0.jar", or None if the
        coordinates are not of either form.
    """
    parts = artifact.split(":")
    if len(parts) == 4:
        group, name, extension, version = parts
        suffix = ""
    elif len(parts) == 5:
        group, name, extension, classifier, version = parts
        suffix = f"-{classifier}"
    else:
        return None
    path = f"{group.replace('.', '/')}/{name}/{version}/{name}-{version}{suffix}.{extension}"
    return f"{repository.rstrip('/')}/{path}"


def is_maven_process_failure(lines: list[str]) -> bool:
    """Return True if `lines` show that Gradle failed only because a process that ran Maven failed.

    That is the case if Gradle described one failure, as failure_blocks returns it, and
    that description has two nonblank lines:  one that GRADLE_FAILED_TASK_RE matches, such
    as "Execution failed for task ':checker:exampleTests'.", and then one that
    GRADLE_PROCESS_FAILED_RE matches, such as "> Process 'command 'make'' finished with
    non-zero exit value 2".  Such a failure comes from a task that runs a process, such as
    a task of type Exec.  In addition, each line before Gradle's description of the
    failure must be blank or match MAVEN_LOG_LINE_RE, MAKE_STATUS_RE, GRADLE_TASK_RE, or
    GRADLE_REPORT_RE, so that no output of another program shows another failure, such as
    a failure of a later recipe of `make`.  A failure that prints only lines of those
    kinds, such as a command that fails silently after a command that runs Maven and
    whose failure `make` ignores, is not detected.

    Args:
        lines: the lines of a log of the failed steps of a CI job that follow Maven's
            report of a failed run, such as "[INFO] BUILD FAILURE".

    Returns:
        True if Gradle reported exactly one failure in `lines`, that failure is the
        failure of a process that a task ran, and no other line of `lines` before
        Gradle's report shows another failure.
    """
    blocks = failure_blocks(lines)
    if len(blocks) != 1:
        return False
    nonblank = [line for line in blocks[0] if line.strip()]
    if not (
        len(nonblank) == 2
        and GRADLE_FAILED_TASK_RE.match(nonblank[0])
        and GRADLE_PROCESS_FAILED_RE.fullmatch(nonblank[1])
    ):
        return False
    report_start = next(i for i, line in enumerate(lines) if WHAT_WENT_WRONG_RE.search(line))
    return all(
        not line.strip()
        or MAVEN_LOG_LINE_RE.match(line)
        or MAKE_STATUS_RE.match(line)
        or GRADLE_TASK_RE.match(line)
        or GRADLE_REPORT_RE.match(line)
        for line in lines[:report_start]
    )


def maven_missing_artifacts_reason(lines: list[str]) -> str | None:
    """Return the line that shows that the artifacts that Maven did not find exist.

    The result shows a transient failure only if the last run of Maven in the given lines
    failed, and Maven described only failures to find artifacts, and for each such
    artifact, the repository where Maven did not find it serves it now.  A repository
    such as Maven Central sometimes fails, for a minute or more, to serve an artifact that
    it holds.  Maven records such a failure in its local repository, and until the
    record expires, a later run of Maven reports that the artifact "was not found ...
    during a previous attempt" without requesting it again.  The record need not come
    from a run of Maven that the log shows:  it can come from a container image or from
    a restored cache of the local repository.  If the rerun of the CI job gets the same
    record, then the rerun fails in the same way until the record expires (after a day,
    by default); only `--max-attempts` limits the reruns of such a failure.

    The last run of Maven failed if a line that matches MAVEN_BUILD_FAILURE_RE or
    MAVEN_UNREADABLE_PROJECTS_RE is followed by no line that matches
    MAVEN_BUILD_SUCCESS_RE or MAVEN_RUN_START_RE.  Maven describes the failures in the
    lines that follow it and that match MAVEN_ERROR_RE, other than those that
    MAVEN_ADVICE_RE or MAVEN_PROJECT_ERRORS_RE matches.  A description that
    MAVEN_PROJECT_ERRORS_RE matches starts the list of the problems of one project.  A
    description that MAVEN_UNKNOWN_PACKAGING_RE matches is also skipped if a description
    in the same list matches MAVEN_UNRESOLVED_EXTENSION_RE, because the build extension
    that Maven did not resolve can define the packaging.  Each other nonempty description
    must match
    MAVEN_UNRESOLVED_RE or one of MAVEN_NOT_FOUND_RES, and at least one must match one of
    MAVEN_NOT_FOUND_RES.  A description that matches MAVEN_UNRESOLVED_RE but none of
    MAVEN_NOT_FOUND_RES, such as "Plugin ... or one of its dependencies could not be
    resolved:", must be followed immediately by a description of its cause that matches
    one of MAVEN_NOT_FOUND_RES, so the cause of a failure of a later run of Maven with the
    "-q" option is not taken from an earlier run.  Between the two, Maven 3.9.7 and later
    names the dependency that it could not resolve, in a description that matches
    MAVEN_DEPENDENCY_RE; the cause of that dependency can be followed by another such
    description and its cause.  A description that matches MAVEN_TRANSFER_FAILED_RE
    prevents a transient failure, even if it also matches MAVEN_UNRESOLVED_RE.  A
    description that lists artifacts (MAVEN_UNRESOLVED_LIST_RE) must also match one of
    MAVEN_NOT_FOUND_RES, and each listed artifact must be served now by the repository
    that that match names, because Maven gives the reason for only the first listed
    artifact but searched the same repositories for each.  So another failure, such as a
    compilation error, a 401 (Unauthorized) status from a repository, or a failure of a
    later run of Maven with the "-q" option, prevents a transient failure.  So does a
    failure of a later run of Gradle, which is shown by a line that matches
    WHAT_WENT_WRONG_RE or BUILD_FAILED_RE.  Another failure that prints no line that
    MAVEN_ERROR_RE matches, such as a failure of a later step of the CI job, is not
    detected.  But a failure of Gradle does not prevent a transient failure if
    is_maven_process_failure returns True for the lines after the last run of Maven,
    because then Gradle failed only because a process that Gradle ran failed, and that
    process ran Maven, as when a task of type Exec runs `make`, which runs Maven.  Only a
    file that PROBED_LOCATION_RE matches is requested, so an artifact in a repository
    that is not public prevents a transient failure.

    Args:
        lines: the lines of a log of the failed steps of a CI job.

    Returns:
        A line that names the file of the first artifact that Maven did not find, such as
        "https://repo.maven.apache.org/maven2/com/example/foo/1.0/foo-1.0.jar exists
        now.", truncated to 200 characters, or None if the log does not show such a
        transient failure.
    """
    last_failure = max(
        (
            i
            for i, line in enumerate(lines)
            if MAVEN_BUILD_FAILURE_RE.match(line) or MAVEN_UNREADABLE_PROJECTS_RE.match(line)
        ),
        default=None,
    )
    if last_failure is None:
        return None
    after_failure = lines[last_failure + 1 :]
    if any(
        MAVEN_BUILD_SUCCESS_RE.match(line) or MAVEN_RUN_START_RE.match(line)
        for line in after_failure
    ):
        return None
    if any(
        WHAT_WENT_WRONG_RE.search(line) or BUILD_FAILED_RE.search(line) for line in after_failure
    ) and not is_maven_process_failure(after_failure):
        return None
    # Pairs of the text after the "[ERROR]" prefix of a line that MAVEN_ERROR_RE matches,
    # and the description in that text, without leading and trailing whitespace and
    # without the reference to help that MAVEN_HELP_RE matches.
    errors = [
        (error[1], MAVEN_HELP_RE.sub("", error[1]).strip())
        for line in after_failure
        if (error := MAVEN_ERROR_RE.match(line))
    ]
    # The number of the current project's list of problems:  the number of the
    # descriptions so far that MAVEN_PROJECT_ERRORS_RE matches.
    project = 0
    # The numbers of the lists of problems that name a build extension that Maven did not
    # resolve, which can define a packaging.
    unresolved_extension_projects: set[int] = set()
    for _, description in errors:
        if MAVEN_PROJECT_ERRORS_RE.fullmatch(description):
            project += 1
        elif MAVEN_UNRESOLVED_EXTENSION_RE.match(description):
            unresolved_extension_projects.add(project)
    project = 0
    urls: list[str] = []
    # True if the last description matched MAVEN_UNRESOLVED_RE or MAVEN_DEPENDENCY_RE but
    # named no missing artifact, so the next description must give its cause.
    awaiting_cause = False
    # True if the next description can match MAVEN_DEPENDENCY_RE, because the last one
    # matched MAVEN_UNRESOLVED_RE or named a missing artifact.
    dependency_allowed = False
    for error_text, description in errors:
        starts_project = bool(MAVEN_PROJECT_ERRORS_RE.fullmatch(description))
        if starts_project:
            project += 1
        if (
            not description
            or MAVEN_ADVICE_RE.match(description)
            or starts_project
            or (
                project in unresolved_extension_projects
                and MAVEN_UNKNOWN_PACKAGING_RE.match(description)
            )
        ):
            if awaiting_cause:
                return None
            dependency_allowed = False
            continue
        if MAVEN_DEPENDENCY_RE.fullmatch(description):
            if not dependency_allowed or MAVEN_HELP_RE.search(error_text):
                return None
            awaiting_cause = True
            dependency_allowed = False
            continue
        # Pairs of an artifact's coordinates and the URL of a repository that did not serve it.
        missing = [
            (match["artifact"], match["repository"])
            for regex in MAVEN_NOT_FOUND_RES
            for match in regex.finditer(description)
        ]
        listed = [
            match["artifact"]
            for artifacts in MAVEN_UNRESOLVED_LIST_RE.finditer(description)
            for match in MAVEN_LISTED_ARTIFACT_RE.finditer(artifacts["artifacts"])
        ]
        if (
            MAVEN_TRANSFER_FAILED_RE.search(description)
            or (listed and not missing)
            or (not missing and (awaiting_cause or not MAVEN_UNRESOLVED_RE.search(description)))
        ):
            return None
        awaiting_cause = not missing
        dependency_allowed = True
        if awaiting_cause and MAVEN_HELP_RE.search(error_text):
            # The description ends without its cause.
            return None
        missing += [(artifact, missing[0][1]) for artifact in listed]
        for artifact, repository in missing:
            url = maven_artifact_url(artifact, repository)
            if url is None or not PROBED_LOCATION_RE.fullmatch(url):
                return None
            if url not in urls:
                urls.append(url)
    if awaiting_cause or not urls or not all(serves_file(url) for url in urls):
        return None
    return f"{urls[0]} exists now."[:200]


def is_recurring_git_refusal(lines: list[str], i: int) -> bool:
    """Return True if lines[i] reports a refusal of git's request that recurs.

    That is the case for a line in which git reports that GitHub refused its request with
    status 403, if it immediately follows a line that GIT_REMOTE_MESSAGE_RE matches, in
    which GitHub explains the refusal.  It is also the case for a line that
    GIT_DISCONNECT_RE matches, if it follows a line that GIT_CLIENT_ERROR_RE matches and
    every line between them is one of git's error messages.  Git prints such lines after
    a server refused its request:

        error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403
        send-pack: unexpected disconnect while reading sideband packet
        fatal: the remote end hung up unexpectedly

    Args:
        lines: a list of lines of a log, as examined_lines returns them.
        i: the index of a line in lines.

    Returns:
        True if the line reports a refusal of git's request that recurs on every run.
    """
    line = lines[i]
    if re.search(request_util.GIT_GITHUB_403_RE, line, re.IGNORECASE):
        return i > 0 and bool(GIT_REMOTE_MESSAGE_RE.search(lines[i - 1]))
    if GIT_DISCONNECT_RE.search(line):
        for previous in reversed(lines[:i]):
            if GIT_CLIENT_ERROR_RE.search(previous):
                return True
            if not GIT_ERROR_MESSAGE_RE.match(previous):
                break
    return False


def is_wget_hangup_at_timeout(lines: list[str], i: int) -> bool:
    """Return True if lines[i] shows that a step timed out while `wget` waited on the network.

    That is the case if WGET_SIGHUP_RE matches lines[i] and CIRCLECI_STEP_TIMEOUT_RE,
    STEP_TIMEOUT_RE, or JOB_TIMEOUT_RE matches a later line.  A CI service sends SIGHUP to
    a step that it stops because the step ran longer than its time limit, and then `wget`
    prints the line that WGET_SIGHUP_RE matches.  Without the later line, the line does
    not show a transient failure:  `wget` also prints it if it runs in the background
    (`wget URL &`) when the step fails for another reason and the CI service ends the
    step's session.

    Args:
        lines: a list of lines of a log, as examined_lines returns them.
        i: the index of a line in lines.

    Returns:
        True if `wget` received SIGHUP when the step or its job ran longer than its time
        limit.
    """
    return bool(WGET_SIGHUP_RE.match(lines[i])) and any(
        CIRCLECI_STEP_TIMEOUT_RE.search(line)
        or STEP_TIMEOUT_RE.match(line)
        or JOB_TIMEOUT_RE.search(line)
        for line in lines[i + 1 :]
    )


def is_class_name_listing(lines: list[str], i: int) -> bool:
    """Return True if lines[i] names a Java class in a listing of classes.

    That is the case if JAVA_CLASS_NAME_LINE_RE matches lines[i] and the line before it or
    the line after it, as for a line that holds only "java.net.SocketTimeoutException" in
    a test's listing of the classes of the JDK.  Java prints only the class name of a
    thrown exception that has no message, but on a line that no other class name abuts:
    the line before it names the failed test or the thread, and the line after it is a
    line of the exception's stack trace, a blank line, or a message of the build tool.

    Args:
        lines: a list of lines of a log, as examined_lines returns them.
        i: the index of a line in lines.

    Returns:
        True if lines[i] and an adjacent line each hold only a Java class name.
    """

    def is_class_name_line(j: int) -> bool:
        return 0 <= j < len(lines) and bool(JAVA_CLASS_NAME_LINE_RE.fullmatch(lines[j]))

    return is_class_name_line(i) and (is_class_name_line(i - 1) or is_class_name_line(i + 1))


def last_gradle_run(lines: list[str]) -> list[str]:
    """Return the suffix of `lines` that is the log of the last run of Gradle by `gradlew-retry`.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The lines after the last line in which `gradlew-retry` says that it will run Gradle
        again, as in "gradlew-retry: Gradle could not resolve a dependency; retrying in 60
        seconds.", or all of `lines` if there is no such line.
    """
    last_retry = max(
        (i for i, line in enumerate(lines) if GRADLEW_RETRY_RETRYING_RE.search(line)), default=-1
    )
    return lines[last_retry + 1 :]


def transient_reason(lines: list[str]) -> str | None:
    """Return the line that shows that the failure in a log is transient.

    Only the lines from the last run of Gradle by `gradlew-retry` are examined, if the log
    shows that `gradlew-retry` ran Gradle again.  An earlier run's failure did not cause
    the job's failure, even if it was transient, because `gradlew-retry` ran Gradle again.
    Of those lines, one shows a transient failure if is_wget_hangup_at_timeout returns
    True for it, or if it matches TRANSIENT_RE, PYTHON_WARNING_RE does not match it, and
    is_recurring_git_refusal and is_class_name_listing return False for it.  A line that
    shows a service outage takes precedence over an earlier line that shows another
    transient failure, because a rerun fails until the outage ends.  If no line
    shows a transient failure, the result is as for slow_typechecking_reason or, if that
    is None, as for missing_artifacts_reason or, if that is None, as for
    maven_missing_artifacts_reason.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The text that SERVICE_OUTAGE_RE matches in the first of the lines that shows a
        service outage; or if there is none, the first of the lines that shows a
        transient failure, or the line that missing_artifacts_reason or
        maven_missing_artifacts_reason constructs, without leading whitespace and
        truncated to 200 characters; or None if the log shows no transient failure.
    """
    last_run = last_gradle_run(lines)
    # The first line that shows a transient failure other than a service outage.
    first: str | None = None
    for i, line in enumerate(last_run):
        if is_wget_hangup_at_timeout(last_run, i) or (
            TRANSIENT_RE.search(line)
            and not PYTHON_WARNING_RE.search(line)
            and not is_recurring_git_refusal(last_run, i)
            and not is_class_name_listing(last_run, i)
        ):
            # Truncating the line, which can be a whole web page, could remove the match.
            if outage := SERVICE_OUTAGE_RE.search(line):
                return outage[0]
            if first is None:
                first = line.lstrip()[:200]
    return (
        first
        or slow_typechecking_reason(last_run)
        or missing_artifacts_reason(lines, last_run)
        or maven_missing_artifacts_reason(last_run)
    )


def formatting_failure(lines: list[str]) -> str | None:
    """Return the line that shows that a formatting check failed, in a log.

    A line shows it if FORMATTING_RE matches the line.  A line also shows it if
    HOOK_MODIFIED_FILES_RE matches the line and FORMATTER_HOOK_RE matches the nearest
    earlier line that HOOK_ID_RE matches, which names the pre-commit or prek hook that
    changed files.  This ignores the color codes that CARET_COLOR_RE matches.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.  They omit a script that the CI service echoes before running
            it, so a message in such a script is ignored.

    Returns:
        The first of the lines that FORMATTING_RE matches, without leading whitespace
        and color codes and truncated to 200 characters, or for a formatter hook that
        changed files, "hook HOOK-ID modified files", as in "hook ruff-format modified
        files"; or None if no line shows that a formatting check failed.
    """
    # The id of the pre-commit or prek hook that the log names last, if that hook formats
    # code, or None if it does not or if the log names no hook.
    formatter_hook = None
    for colored_line in lines:
        line = CARET_COLOR_RE.sub("", colored_line)
        if FORMATTING_RE.search(line):
            return line.lstrip()[:200]
        if HOOK_ID_RE.match(line):
            match = FORMATTER_HOOK_RE.match(line)
            formatter_hook = match[1] if match else None
        elif formatter_hook and HOOK_MODIFIED_FILES_RE.match(line):
            return f"hook {formatter_hook} modified files"[:200]
    return None


def failed_hooks(lines: list[str]) -> str | None:
    """Return the ids of the pre-commit or prek hooks that failed, in `lines`.

    A hook failed if HOOK_FAILED_RE matches a line and HOOK_ID_RE matches the line that
    immediately follows it, which names the hook.  This ignores the color codes that
    CARET_COLOR_RE matches.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        "failed hooks: " and the id of each hook that failed, each id once and in the
        order in which `lines` names the hooks, separated by ", ", as in "failed hooks:
        gradle-spotless, shellcheck"; or None if no hook failed.  If naming every hook
        would exceed 200 characters, the text names only as many of the first hooks as
        fit, followed by ", and N more", as in "failed hooks: ruff, ..., shellcheck, and
        2 more".  The text names at least one hook, and it is truncated to 200
        characters.
    """
    uncolored = [CARET_COLOR_RE.sub("", line) for line in lines]
    hooks = list(
        dict.fromkeys(
            match[1]
            for previous, line in zip(uncolored, uncolored[1:])
            if HOOK_FAILED_RE.search(previous) and (match := HOOK_ID_RE.match(line))
        )
    )
    if not hooks:
        return None

    def text(count: int) -> str:
        """Return the text that names the first `count` hooks of `hooks`.

        Args:
            count: the number of hooks to name, at least 1.

        Returns:
            "failed hooks: " and the hooks, followed by ", and N more" if `count` is less
            than the number of hooks.
        """
        more = len(hooks) - count
        return f"failed hooks: {', '.join(hooks[:count])}" + (
            f", and {more} more" if more > 0 else ""
        )

    count = len(hooks)
    while count > 1 and len(text(count)) > 200:
        count -= 1
    return text(count)[:200]


class GradleBuild(NamedTuple):
    """The log of a build by Gradle that reported failures."""

    output: list[str]
    """The lines that the build printed before its report of failures, such as the lines
    in which Gradle reports that tests failed."""
    start: int
    """The index of output's first line in the lines that the procedure that returns this
    examines, or if output is empty, the index of report's first line."""
    report: list[str]
    """The lines from the line that GRADLE_REPORT_RE matches to the next such line, or if
    there is none, to the end of the last run of Gradle by `gradlew-retry`."""


def failed_gradle_builds(last_run: list[str]) -> list[GradleBuild]:
    """Return the log of each build by Gradle that reported failures in `last_run`.

    A build starts after the end of the previous build, which is the last earlier line
    that GRADLE_SUCCESS_RE matches or the end of the last earlier report of failures.  A
    report starts at a line that GRADLE_REPORT_RE matches and ends at the next line that
    BUILD_FAILED_RE matches, or if no such line precedes the next report, at its first line.

    Args:
        last_run: the last run of Gradle by `gradlew-retry`, as last_gradle_run returns it.

    Returns:
        The logs of the builds, in order.  If no line reports failures, the only element
        has an empty output, and its report is all of `last_run`.
    """
    starts = [i for i, line in enumerate(last_run) if GRADLE_REPORT_RE.search(line)] or [0]
    builds = []
    # The index after the end of the previous report.
    previous_end = 0
    for start, end in zip(starts, [*starts[1:], len(last_run)]):
        build_start = max(
            (i + 1 for i in range(previous_end, start) if GRADLE_SUCCESS_RE.match(last_run[i])),
            default=previous_end,
        )
        builds.append(GradleBuild(last_run[build_start:start], build_start, last_run[start:end]))
        previous_end = next(
            (i + 1 for i in range(start, end) if BUILD_FAILED_RE.search(last_run[i])), start + 1
        )
    return builds


def last_gradle_build(lines: list[str]) -> GradleBuild:
    """Return the log of the build by Gradle that made the last report of failures in `lines`.

    This procedure examines only the last run of Gradle by `gradlew-retry`, as
    last_gradle_run returns it, and returns the last build that failed_gradle_builds
    returns.  An earlier build did not cause the failure of the step, because Gradle ran
    again after it, whether `gradlew-retry` or the step's script ran Gradle again, or
    whether the log joins the logs of several failed steps.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The log of the build.  If no line reports failures, its output is empty and its
        report is all of the last run of Gradle.
    """
    last_run = last_gradle_run(lines)
    build = failed_gradle_builds(last_run)[-1]
    # Make `start` an index in `lines` rather than in last_run.
    return build._replace(start=len(lines) - len(last_run) + build.start)


def truncate(text: str, limit: int) -> str:
    """Return the longest prefix of `text` that fits in `limit` characters.

    The length of the prefix counts each identity hash code, which IDENTITY_HASH_CODE_RE
    matches, as MAX_IDENTITY_HASH_CODE_LENGTH characters, whatever its actual length.
    Two texts that differ only in their identity hash codes, such as "@3c918156" and
    "@5e9199f", therefore yield prefixes that differ only in their identity hash codes.
    The prefix omits an identity hash code that it cannot hold whole.

    Args:
        text: a text that describes a failure.
        limit: the most characters of the result.

    Returns:
        the longest prefix of `text` whose length, counted as described above, is at
        most `limit`.
    """
    # The index in `text` after the last identity hash code that the prefix holds.
    end = 0
    remaining = limit
    for match in IDENTITY_HASH_CODE_RE.finditer(text):
        gap = match.start() - end
        if gap >= remaining:
            break
        remaining -= gap
        if remaining < MAX_IDENTITY_HASH_CODE_LENGTH:
            return text[: match.start()]
        remaining -= MAX_IDENTITY_HASH_CODE_LENGTH
        end = match.end()
    return text[: end + remaining]


def gradle_formatting_task_failure(lines: list[str]) -> str | None:
    """Return the last Gradle formatting task that `lines` show failed.

    A task failed if GRADLE_FAILED_TASK_RE matches the first nonblank line of a block that
    failure_blocks returns, and the task checks formatting if GRADLE_FORMATTING_TASK_RE
    matches its path.  A line elsewhere that GRADLE_FAILED_TASK_RE matches, such as one in
    the output of a test that expects a build to fail, does not show that a task of the
    job's build failed.  Unlike gradle_failure, this examines every build in `lines`, not
    only the last, because a script, such as one that collects the names of the checks
    that fail and fails at its end, can run Gradle again after a formatting task fails,
    and the later build can succeed.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        "Gradle task TASK failed", as in "Gradle task :spotlessKotlinGradleCheck failed",
        or None if no line shows that a Gradle formatting task failed.
    """
    for block in reversed(failure_blocks(lines)):
        first = next((line.strip() for line in block if line.strip()), "")
        match = GRADLE_FAILED_TASK_RE.match(first)
        if match and GRADLE_FORMATTING_TASK_RE.fullmatch(match[1]):
            return f"Gradle task {match[1]} failed"
    return None


def underlying_causes(block: list[str]) -> list[list[str]]:
    """Return the underlying causes that `block` gives for a failure.

    Gradle indents the cause of a failure more than the failure.  A line that CAUSE_LINE_RE
    matches gives an underlying cause if the next such line is not indented more than it.

    Args:
        block: a description of a failure of Gradle, as an element of the result of
            failure_blocks.

    Returns:
        For each underlying cause, the lines that lead to it, outermost first, of which the
        last is the underlying cause, such as ["> Could not resolve all files for
        configuration ':compileClasspath'.", "   > Could not resolve org.example:a:1.0.",
        "      > Could not GET '...'."].
    """

    def indentation(line: str) -> int:
        """Return the number of whitespace characters at the start of `line`.

        Args:
            line: a line of `block`.

        Returns:
            the number of whitespace characters at the start of `line`.
        """
        return len(line) - len(line.lstrip())

    causes: list[list[str]] = []
    for line in block:
        if not CAUSE_LINE_RE.match(line):
            continue
        previous = causes[-1] if causes else []
        outer = [c for c in previous if indentation(c) < indentation(line)]
        if previous and outer == previous:
            # `line` is the cause of the previous line, which is thus not an underlying cause.
            causes.pop()
        causes.append([*outer, line])
    return causes


def gradle_failure_description(block: list[str], output: list[str]) -> str | None:
    """Return why a build by Gradle failed, as `block` describes it.

    The block's first line usually names the task that failed, as in "Execution failed for
    task ':framework:checkInterning'".  The block's later lines give details, such as the
    compiler's error messages, which Gradle repeats there after the compiler's other
    output, such as its warnings.  A later line that FORMATTING_RE matches is not a
    detail, because formatting_failure reports it.

    Args:
        block: a description of a failure of Gradle, as an element of the result of
            failure_blocks.
        output: the output of the build that reported the failure, as in a GradleBuild.
            It contains no output of any other build.

    Returns:
        "Gradle task TASK failed", as in "Gradle task :framework:checkInterning failed",
        or if the block names no task, "Gradle build failed: " and the block's first
        line, as in "Gradle build failed: Could not determine the dependencies of task
        ':test'."; then, without any period or colon at the end of the text so far, ": " and the
        block's first detail line that COMPILER_ERROR_RE matches,
        or if none does and a line of `output` matches WERROR_RE, the block's
        first detail line that COMPILER_WARNING_RE matches and SLOW_TYPECHECKING_RE does
        not, which reports a warning that -Werror made an error,
        or if none does, the block's first detail line that starts with "> ", without the "> ",
        as in "Gradle task :checker:test failed: There were failing tests."; with the
        name of each file in the workspace relative to the workspace, by without_workspaces,
        because each CI service uses a different workspace; truncated
        to 300 characters by truncate.  If the detail is a compiler error or warning, and the
        block's lines in which the compiler reports how many errors and warnings it
        issued, such as "2 errors" and "1 warning", count more diagnostics than the
        detail accounts for (one error, or under -Werror, one warning and the error that
        reports that -Werror made the build fail), then the text ends with "; the
        compiler reported " and those counts, as in "; the compiler reported 2 errors, 1
        warning", which the truncation preserves.  Gradle's report can omit some of the
        compiler's diagnostics, so such a count shows that the compiler issued a
        diagnostic, such as a warning that -Werror made an error, that the text does not
        show.  None if the block has only blank lines.
    """
    block = [line.strip() for line in block if line.strip()]
    if not block:
        return None
    task = GRADLE_FAILED_TASK_RE.match(block[0])
    summary = f"Gradle task {task[1]} failed" if task else f"Gradle build failed: {block[0]}"
    details = [line for line in block[1:] if not FORMATTING_RE.search(line)]
    werror = any(WERROR_RE.search(line) for line in output)
    error = next((line for line in details if COMPILER_ERROR_RE.search(line)), None)
    warning = (
        next(
            (
                line
                for line in details
                if COMPILER_WARNING_RE.match(line) and not SLOW_TYPECHECKING_RE.search(line)
            ),
            None,
        )
        if werror and not error
        else None
    )
    detail = (
        error
        or warning
        or next((line.removeprefix(">").strip() for line in details if line.startswith(">")), None)
    )
    if not detail:
        return truncate(without_workspaces(summary), 300)
    # The number of errors and of warnings that the compiler reports, if the report
    # gives them.
    counts = {
        match[2]: int(match[1]) for line in details if (match := COMPILER_COUNT_RE.fullmatch(line))
    }
    # The numbers that the detail accounts for:  one error, or under -Werror, one warning
    # and the error that reports that -Werror made the build fail.
    shown = {"error": 1} if error else {"error": 1, "warning": 1} if warning else None
    # A slow.typechecking warning only shows how busy the CI machine was, so it does not
    # count as a diagnostic that the detail hides.
    slow = sum(
        1
        for line in details
        if COMPILER_WARNING_RE.match(line) and SLOW_TYPECHECKING_RE.search(line)
    )
    suffix = ""
    if shown and counts and sum(counts.values()) - slow > sum(shown.values()):
        suffix = "; the compiler reported " + ", ".join(
            f"{number} {kind}{'' if number == 1 else 's'}" for kind, number in counts.items()
        )
    text = without_workspaces(f"{summary.rstrip('.:')}: {detail}")
    return truncate(text, 300 - len(suffix)) + suffix


def gradle_failure(lines: list[str]) -> str | None:
    """Return why Gradle reports that the build in `lines` failed.

    This procedure examines only the first block that failure_blocks returns for the
    report of the build that last_gradle_build returns.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The description of the block, as gradle_failure_description returns it.  None if
        there is no such block, if the block has only blank lines, or if a later run of
        Gradle succeeded, as shown by a line after the report that GRADLE_SUCCESS_RE matches.
    """
    build = last_gradle_build(lines)
    if any(GRADLE_SUCCESS_RE.match(line) for line in build.report):
        return None
    blocks = failure_blocks(build.report)
    return gradle_failure_description(blocks[0], build.output) if blocks else None


def is_unresolved_dependency(block: list[str], cause: list[str]) -> bool:
    """Return True if `cause` is that Gradle did not find, or rejected, a dependency.

    Args:
        block: a description of a failure of Gradle, as an element of the result of
            failure_blocks.
        cause: the lines that lead to an underlying cause of the failure, as an element of
            the result of underlying_causes for `block`.

    Returns:
        True if the last line of `cause` says that Gradle did not find an artifact, and
        COULD_NOT_RESOLVE_RE matches an earlier line of `cause` or the first line of `block`,
        as in "Could not resolve all files for configuration ':compileClasspath'."; says that
        Gradle rejected a dependency because it requires a newer Java version, as
        rejected_dependencies determines; or matches IDENTICAL_FAILURES_RE, which stands for
        another cause of the same failure.
    """
    *outer, last = cause
    return bool(
        IDENTICAL_FAILURES_RE.search(last)
        or REJECTED_DEPENDENCY_RE.match(last)
        or (
            COULD_NOT_FIND_RE.search(last)
            and any(COULD_NOT_RESOLVE_RE.search(line) for line in [block[0], *outer])
        )
    )


def other_gradle_failures(lines: list[str]) -> frozenset[str]:
    """Return the failures that missing_artifacts and rejected_dependencies do not show.

    Like missing_artifacts and rejected_dependencies, and unlike gradle_failure, this
    examines every build of the last run of Gradle by `gradlew-retry`, as last_gradle_run
    returns it, and every failure of each build.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        the description, as gradle_failure_description returns it, of each block that
        failure_blocks returns, except a block that gives an underlying cause and for each
        of whose underlying causes is_unresolved_dependency returns True.  Also "Gradle did
        not find " and the artifact, as in "Gradle did not find org.example:a:1.0", for each
        artifact that a block says that Gradle did not find but that missing_artifacts
        omits, because otherwise no attribute of a LogExamination would show that failure.
    """
    last_run = last_gradle_run(lines)
    named_artifacts = last_missing_artifacts(last_run)
    descriptions = set()
    for block, output in [
        (block, build.output)
        for build in failed_gradle_builds(last_run)
        for block in failure_blocks(build.report)
    ]:
        descriptions.update(
            f"Gradle did not find {artifact}"
            for artifact in artifacts_not_found(block)
            if artifact not in named_artifacts
        )
        causes = underlying_causes(block)
        if causes and all(is_unresolved_dependency(block, cause) for cause in causes):
            continue
        if description := gradle_failure_description(block, output):
            descriptions.add(description)
    return frozenset(descriptions)


def artifacts_not_found(block: list[str]) -> list[str]:
    """Return the artifacts that, according to `block`, Gradle did not find.

    Args:
        block: a description of a failure of Gradle, as an element of the result of
            failure_blocks.

    Returns:
        The artifact, such as "org.plumelib:plume-util:2.1.0-SNAPSHOT", that is named by each
        line of `block` that COULD_NOT_FIND_RE matches and that follows a line that
        COULD_NOT_RESOLVE_RE matches, in the order of the lines.
    """
    resolution = next(
        (i for i, line in enumerate(block) if COULD_NOT_RESOLVE_RE.search(line)), len(block)
    )
    return [
        line[match.end() :].strip().removesuffix(".")
        for line in block[resolution + 1 :]
        if CAUSE_LINE_RE.match(line) and (match := COULD_NOT_FIND_RE.search(line))
    ]


def last_missing_artifacts(last_run: list[str]) -> list[str]:
    """Return the artifacts that Gradle did not find, if that made a build in `last_run` fail.

    Unlike gradle_failure, this examines every build in `last_run`, not only the last build,
    because a script, such as one that builds several projects and fails at its end if some
    build failed, can run Gradle again after a build fails, and the later build can succeed.
    But the later build can also be a retry that found the artifact, whether that build then
    succeeded or failed for another reason.  So the result omits an artifact that only one
    build did not find, unless that build is the last one.

    Args:
        last_run: the last run of Gradle by `gradlew-retry`, as last_gradle_run returns it.

    Returns:
        The artifacts, as artifacts_not_found returns them for each block that failure_blocks
        returns, each once and in the order of the log.
    """
    # The indices in last_run of the lines that start the reports of the builds that failed.
    starts = [i for i, line in enumerate(last_run) if GRADLE_REPORT_RE.search(line)]
    # The index in last_run of the line that reports the result of the last build.
    last_build = max(
        [*starts, *(i for i, line in enumerate(last_run) if GRADLE_SUCCESS_RE.match(line))],
        default=-1,
    )
    # Maps each artifact to the starts of the reports that say that Gradle did not find it.
    # The keys are in the order of the log.
    reports: dict[str, set[int]] = {}
    for start, end in zip(starts, [*starts[1:], len(last_run)]):
        for block in failure_blocks(last_run[start:end]):
            for artifact in artifacts_not_found(block):
                reports.setdefault(artifact, set()).add(start)
    return [a for a, found in reports.items() if len(found) > 1 or last_build in found]


def missing_artifacts(lines: list[str]) -> str | None:
    """Return a description of the artifacts that Gradle did not find, in `lines`.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        "Gradle did not find " and the artifacts that last_missing_artifacts returns for the
        last run of Gradle by `gradlew-retry`, separated by ", ", as in "Gradle did not find
        org.plumelib:plume-util:2.1.0-SNAPSHOT"; truncated to 300 characters by truncate;
        or None if there is no such artifact.
    """
    artifacts = last_missing_artifacts(last_gradle_run(lines))
    return truncate(f"Gradle did not find {', '.join(artifacts)}", 300) if artifacts else None


class RejectedDependency(NamedTuple):
    """A dependency that Gradle rejected because it requires a newer Java version."""

    dependency: str
    """The dependency, as Gradle names it, such as "org.example:a:1.0" or
    "org.example:a:1.0-SNAPSHOT:20261229.201611-2"."""
    required: str
    """The Java version that the dependency requires, such as "21"."""
    target: str
    """The Java version that the build targets, such as "17"."""

    def without_timestamp(self) -> RejectedDependency:
        """Return this without the timestamp of a snapshot.

        Returns:
            a copy of this whose dependency lacks the text that SNAPSHOT_TIMESTAMP_RE
            matches, if any, as in "org.example:a:1.0-SNAPSHOT".
        """
        return self._replace(dependency=SNAPSHOT_TIMESTAMP_RE.sub("", self.dependency))


def rejected_dependencies(lines: list[str]) -> tuple[RejectedDependency, ...]:
    """Return the dependencies that Gradle rejected because they require a newer Java version.

    Gradle rejected a dependency if a line of a block that failure_blocks returns matches
    REJECTED_DEPENDENCY_RE.  Like missing_artifacts, this examines every build of the last
    run of Gradle by `gradlew-retry`, as last_gradle_run returns it, because a script can
    run Gradle again after a build fails, and the later build can succeed.  Unlike a missing
    artifact, a dependency that one build rejected is in the result even if a later build
    succeeded, because a retry of the build rejects the dependency again.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        the dependencies, each once and in the order of the log.
    """
    # A dict whose values are None, which keeps the dependencies in the order of the log.
    dependencies: dict[RejectedDependency, None] = {}
    for block in failure_blocks(last_gradle_run(lines)):
        for line in block:
            if match := REJECTED_DEPENDENCY_RE.match(line):
                dependencies[RejectedDependency(**match.groupdict())] = None
    return tuple(dependencies)


def rejection_report_end(lines: list[str]) -> int:
    """Return the index in `lines` of the line after the last report of a rejected dependency.

    The report is that of a build in which Gradle rejected a dependency, and it ends with the
    line that BUILD_FAILED_RE matches.  A line that matches REJECTED_DEPENDENCY_RE outside
    the blocks that failure_block_ranges returns, as when a script prints the line again
    after the report, is not part of a report.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The index of the line after the report; len(lines) if the log ends before the report
        does; or 0 if rejected_dependencies returns no dependency for `lines`.
    """
    if not rejected_dependencies(lines):
        return 0
    last_block_start = max(
        block.start
        for block in failure_block_ranges(lines)
        # The argument is Gradle's description of only this failure.
        if rejected_dependencies(["* What went wrong:", *lines[block.start : block.stop]])
    )
    return next(
        (i + 1 for i in range(last_block_start, len(lines)) if BUILD_FAILED_RE.search(lines[i])),
        len(lines),
    )


class GradleTest(NamedTuple):
    """A test that a build by Gradle reports in a line that GRADLE_TEST_RESULT_RE matches."""

    task: str | None
    """The task that ran the test, as in ":checker:test", as the last earlier line that
    GRADLE_TASK_RE matches names it, or None if no earlier line names a task."""
    cls: str
    """The test's class, by its simple name, as in "ValueTest", or by its fully
    qualified name, as in "org.example.FooTest"."""
    rest: str
    """The rest of the test's name, after its class, as in "testFoo()"."""


class GradleTestResult(NamedTuple):
    """The result of a test, as the lines in which a build by Gradle reports the test give it."""

    failed: bool
    """True if the last line that reports the test reports "FAILED"."""
    last: int
    """The index of the last line that reports the test, as in the output that
    gradle_test_results examines."""
    first_failure: int | None
    """The index of the first line that reports that the test failed, or None if no line
    does."""


def gradle_test_results(output: list[str]) -> dict[GradleTest, GradleTestResult]:
    """Return the result of each test that `output` reports.

    A test's result is that of the last line that GRADLE_TEST_RESULT_RE matches for the
    test.  A plugin that retries a failed test, such as org.gradle.test-retry, reports
    "PASSED" for the test if a retry passes, but only if the build logs the tests that
    pass.  A test of one task is distinct from a test of the same name of another task,
    as of another subproject, because one of them can fail while the other passes.

    Args:
        output: the output of a build by Gradle, as in the GradleBuild that
            last_gradle_build returns.

    Returns:
        A map from each test to its result, in the order of the first lines that report
        the tests.
    """
    results: dict[GradleTest, GradleTestResult] = {}
    task = None
    for i, line in enumerate(output):
        if match := GRADLE_TASK_RE.match(line):
            task = match[1]
        elif match := GRADLE_TEST_RESULT_RE.match(line):
            test = GradleTest(task, match[1], match[2])
            failed = match[3] == "FAILED"
            earlier = results.get(test)
            first_failure = earlier.first_failure if earlier else None
            if failed and first_failure is None:
                first_failure = i
            results[test] = GradleTestResult(failed, i, first_failure)
    return results


def failed_tests(lines: list[str]) -> str | None:
    """Return the tests that failed in the last failed build by Gradle in `lines`.

    This procedure examines only the output of the build that last_gradle_build returns,
    which is the build that gradle_failure describes.  A test failed if its result, as
    gradle_test_results returns it, says that it failed.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        "failed tests: " and the distinct tests that failed, in the order of the first
        lines that report them, separated by ", ", as in "failed tests:
        ValueTest.testFoo, org.example.FooTest"; or None if no test failed.  The text
        names each test as a Gradle test filter names it:  by its class and its method,
        as in "ValueTest.testFoo", if Gradle names the test by its method; otherwise by
        its class alone, as in "org.example.FooTest", which then also stands for every
        other failed test of the class.  This procedure treats the rest of a test's name
        as the name of a method if GRADLE_TEST_METHOD_RE matches it, the method is not
        in GRADLE_CLASS_FAILURE_NAMES, and either the name is in the form of JUnit 5, as
        in "testFoo()", or Gradle names no test of the class in the form of JUnit 5.  In
        a class of JUnit 5, a name without "()", as in "Addition", is a display name.
        This procedure mistakes a display name that is an identifier for a method of
        JUnit 4 if Gradle names no other test of the class in the form of JUnit 5.  If
        naming every test would exceed MAX_FAILED_TESTS tests or 300 characters, the
        text names only as many of the first tests as fit, followed by ", and N more",
        as in "failed tests: ATest.t, ..., JTest.t, and 2 more".  The text names at
        least one test, and it is truncated to 300 characters.
    """
    results = gradle_test_results(last_gradle_build(lines).output)
    # The classes of which Gradle names some test in the form of JUnit 5, as in "testFoo()".
    junit5_classes = {
        test.cls
        for test in results
        if (match := GRADLE_TEST_METHOD_RE.fullmatch(test.rest)) and match[2]
    }

    def method_filter(cls: str, rest: str) -> str | None:
        """Return the name by which a Gradle test filter selects a test by its method.

        Args:
            cls: a test's class, as in "ValueTest".
            rest: the rest of the test's name, after its class, as in "testFoo()".

        Returns:
            the class and the method, as in "ValueTest.testFoo", or None if Gradle names
            the test by something other than its method.
        """
        match = GRADLE_TEST_METHOD_RE.fullmatch(rest)
        if (
            match is None
            or match[1] in GRADLE_CLASS_FAILURE_NAMES
            or (cls in junit5_classes and not match[2])
        ):
            return None
        return f"{cls}.{match[1]}"

    # Maps each failed test to the name by which a Gradle test filter selects it by its
    # method, as in "ValueTest.testFoo", or to None if a filter cannot select it by its
    # method.
    methods = {
        test: method_filter(test.cls, test.rest)
        for test, result in results.items()
        if result.failed
    }
    # The classes of the failed tests that a filter cannot select by their methods.
    whole_classes = {test.cls for test, method in methods.items() if method is None}
    tests = list(
        dict.fromkeys(
            method if method is not None and test.cls not in whole_classes else test.cls
            for test, method in methods.items()
        )
    )
    if not tests:
        return None

    def text(count: int) -> str:
        """Return the text that names the first `count` tests of `tests`.

        Args:
            count: how many tests to name.

        Returns:
            "failed tests: " and the tests, followed by ", and N more" if `count` is less
            than the number of tests.
        """
        more = len(tests) - count
        return f"failed tests: {', '.join(tests[:count])}" + (
            f", and {more} more" if more > 0 else ""
        )

    count = min(len(tests), MAX_FAILED_TESTS)
    while count > 1 and len(text(count)) > 300:
        count -= 1
    return text(count)[:300]


def first_test_failures(lines: list[ExaminedLine]) -> list[str]:
    """Return the first test of each class that failed in the last failed Gradle build in `lines`.

    This procedure examines the same output, and finds the same failed tests, as
    failed_tests does for the lines of `lines` that are not comments, but the output
    includes the comments between them.  The first test of a class that failed is the
    failed test of the class whose first report of a failure comes first.  A class whose
    tests fail in several Gradle tasks, such as ":test" and ":testJdk21", yields one text,
    for the first of those failures, because such failures usually have the same cause.
    The failure message of a test is the indented lines that follow the last line that
    reports the test, up to the first line that STACK_TRACE_LINE_RE matches, a blank line,
    a line that is indented less than the message's first line, or a line that
    GRADLE_TEST_RESULT_RE matches after its indentation, and at most
    MAX_TEST_FAILURE_LINES of them.  The message includes a line of other output that
    comes between the lines of the message, if the line is indented as much as the
    message's first line, as a test's printing can be.

    If the message is only the name of an exception's class, as in
    "java.lang.AssertionError" from an assertion that has no message, then this procedure
    appends "at " and the location of the first frame of the stack trace that follows the
    message whose class is the test's class, as test_class_frame_location returns it, so
    that the text says which assertion failed.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_log_lines
            returns them, without shell trace lines.  The lines include comments, so that
            the message includes a line that starts with "#", as in "    # of items: 3".

    Returns:
        For each class of which some test failed, in the order of the first reports of
        their failures, the first test of the class that failed, as Gradle names it, as
        in "RandoopSystemTest > runJDKTest", followed by ": " and its failure message,
        with the lines of the message stripped of leading and trailing white space and
        separated by " ", as in "RandoopSystemTest > runJDKTest:
        java.lang.AssertionError: Expected methods not covered" or
        "CheckRepMemberClassTest > testTypesMatch: java.lang.AssertionError at
        CheckRepMemberClassTest.java:177"; or an empty list if no test failed.  A text
        omits ": " if the failure message is empty, and this procedure truncates each
        text to MAX_TEST_FAILURE_CHARACTERS characters by calling truncate.  After the
        truncated text come "; " and each summary that diagnostic_list_summaries and
        replaced_diagnostics_summary return for the lists of diagnostics in the lines
        that follow the last line that reports the test, separated by "; ", as in
        "NullnessTest > run[...]:
        java.lang.AssertionError: ... 8 unexpected diagnostics were found: ...;
        unexpected diagnostics in ComparisonCallEffects.java (7),
        SideEffectsOnlyWholeObjectAlias.java (1)".
    """
    # The index in `lines` of each line that is not a comment.
    uncommented = [i for i, line in enumerate(lines) if not line.comment]
    build = last_gradle_build([lines[i].text for i in uncommented])
    # The output of the build, as indexes in `lines`:  from the line after the last line
    # that is not a comment and precedes the build, to the first line that is not a
    # comment and follows the build's output.
    start = uncommented[build.start - 1] + 1 if build.start else 0
    end = build.start + len(build.output)
    output = [
        line.text
        for line in lines[start : uncommented[end] if end < len(uncommented) else len(lines)]
    ]
    results = gradle_test_results(output)
    # Maps each failed test to the index in `output` of its first report of a failure.
    first_failures = {
        test: result.first_failure
        for test, result in results.items()
        if result.failed and result.first_failure is not None
    }

    def failure_text(test: GradleTest) -> str:
        """Return `test`, as Gradle names it, followed by ": " and its failure message.

        Args:
            test: a failed test of `results`.

        Returns:
            the text for `test`, as described for first_test_failures.
        """
        message: list[str] = []
        # The length of the indentation of the message's first line.
        indentation = 0
        # The lines that follow the last line that reports the test.
        following = output[results[test].last + 1 :]
        # The index in `following` of the line after the message.
        end = len(following)
        for i, line in enumerate(following):
            stripped = line.lstrip()
            if (
                len(message) == MAX_TEST_FAILURE_LINES
                or not stripped
                or stripped == line
                or (message and len(line) - len(stripped) < indentation)
                or STACK_TRACE_LINE_RE.match(line)
                or GRADLE_TEST_RESULT_RE.match(stripped)
            ):
                end = i
                break
            if not message:
                indentation = len(line) - len(stripped)
            message.append(stripped.rstrip())
        if len(message) == 1 and EXCEPTION_CLASS_RE.fullmatch(message[0]):
            location = test_class_frame_location(test.cls, following[end:])
            if location:
                message.append(f"at {location}")
        name = f"{test.cls} > {test.rest}"
        text = f"{name}: {' '.join(message)}" if message else name
        text = truncate(text, MAX_TEST_FAILURE_CHARACTERS)
        lists = diagnostic_lists(following)
        summaries = diagnostic_list_summaries(lists)
        if replaced := replaced_diagnostics_summary(lists):
            summaries.append(replaced)
        return "; ".join([text, *summaries])

    # The first test of each class that failed, in the order of their first failures.
    firsts: dict[str, GradleTest] = {}
    for test in sorted(first_failures, key=first_failures.__getitem__):
        firsts.setdefault(test.cls, test)
    return [failure_text(test) for test in firsts.values()]


class DiagnosticList(NamedTuple):
    """A list of diagnostics that the Checker Framework's test harness prints."""

    unexpected: bool
    """True if the list holds diagnostics that the compiler issued unexpectedly, and false
    if it holds expected diagnostics that a test did not find."""
    items: list[re.Match[str]]
    """The list's items, as matches of DIAGNOSTIC_LIST_ITEM_RE, in order."""


def diagnostic_lists(lines: list[str]) -> list[DiagnosticList]:
    """Return the lists of diagnostics in a test's failure message.

    A list starts with a line that DIAGNOSTIC_LIST_RE matches, and it continues through
    each following line that is indented more than that line.  Its items are those of
    its lines that DIAGNOSTIC_LIST_ITEM_RE matches; each other line of the list, such as
    "    required: String", continues the diagnostic of the item before it.  A failure
    message of a test of the Checker Framework's test harness holds such lists, as in
    "8 unexpected diagnostics were found:" followed by one line per diagnostic, such as
    "  ComparisonCallEffects.java:185: error: [...] ...".

    Args:
        lines: the lines of a log that follow the line that reports a failed test.  This
            procedure examines them up to the first line that STACK_TRACE_LINE_RE
            matches or whose text after its indentation GRADLE_TEST_RESULT_RE matches,
            which reports another test.

    Returns:
        the lists, in order.
    """
    result: list[DiagnosticList] = []
    # The indentation of the line that starts the list that this loop examines, or None if
    # this loop examines no list.
    list_indentation: int | None = None
    for line in lines:
        stripped = line.lstrip()
        if STACK_TRACE_LINE_RE.match(line) or GRADLE_TEST_RESULT_RE.match(stripped):
            break
        indentation = len(line) - len(stripped)
        if list_indentation is not None and indentation > list_indentation:
            if item := DIAGNOSTIC_LIST_ITEM_RE.match(line):
                result[-1].items.append(item)
            continue
        list_indentation = None
        if match := DIAGNOSTIC_LIST_RE.search(line):
            result.append(DiagnosticList(match["unexpected"] is not None, []))
            list_indentation = indentation
    return result


def diagnostic_list_summaries(lists: list[DiagnosticList]) -> list[str]:
    """Return a summary of each list of `lists` whose items name several files.

    first_test_failures truncates a failure message, so it can omit every diagnostic in a
    file other than the first file that a list names.  A summary names each file, so that
    a reader learns about every file whose diagnostics differ from the expected ones.

    Args:
        lists: the lists of diagnostics in a test's failure message.

    Returns:
        For each list whose items name more than one file, in the order of the lists, a
        summary such as "unexpected diagnostics in ComparisonCallEffects.java (7),
        SideEffectsOnlyWholeObjectAlias.java (1)" or "expected diagnostics not found in
        A.java (2), B.java (1)":  the files, in the order in which the list first names
        each of them, each followed by the number of items that name it.  A summary names
        at most MAX_DIAGNOSTIC_LIST_FILES files, and then ", and N more files".  The
        result is empty if no list names more than one file.
    """
    result: list[str] = []
    for diagnostics in lists:
        # Maps each file to the number of items that name it.
        counts: dict[str, int] = {}
        for item in diagnostics.items:
            counts[item["file"]] = counts.get(item["file"], 0) + 1
        if len(counts) <= 1:
            continue
        kind = (
            "unexpected diagnostics" if diagnostics.unexpected else "expected diagnostics not found"
        )
        named = list(counts.items())[:MAX_DIAGNOSTIC_LIST_FILES]
        summary = f"{kind} in {', '.join(f'{file} ({count})' for file, count in named)}"
        if len(counts) > len(named):
            summary += f", and {len(counts) - len(named)} more files"
        result.append(summary)
    return result


def replaced_diagnostics_summary(lists: list[DiagnosticList]) -> str | None:
    """Return a summary of the source lines that have both a missing and an unexpected diagnostic.

    For such a source line, the checker probably issued one diagnostic in place of another,
    as when a change makes the checker detect the same error at an earlier step.  Without
    the summary, a reader of a truncated failure message that shows only the unexpected
    diagnostic can mistake the diagnostic for a false positive.

    Args:
        lists: the lists of diagnostics in a test's failure message.

    Returns:
        A summary such as "at A.java:22, expected error [type.argument] but got error
        [type.arguments.not.inferred]", with the source lines in the order in which
        `lists` first names an unexpected diagnostic for each, separated by "; ".  If a
        source line has several missing or several unexpected diagnostics, then " and "
        separates them.  The summary gives at most MAX_REPLACED_DIAGNOSTIC_LINES source
        lines, and then "; and likewise at N more lines".  The result is None if there is
        no such source line.  This procedure ignores an item that gives no message key, and
        a source line whose missing and unexpected diagnostics have the same kinds and
        message keys, because the summary would not show how they differ.
    """
    # Each maps a source line, such as "A.java:22", to its diagnostics, such as "error
    # [type.argument]".
    missing: dict[str, list[str]] = {}
    unexpected: dict[str, list[str]] = {}
    for diagnostics in lists:
        by_line = unexpected if diagnostics.unexpected else missing
        for item in diagnostics.items:
            if item["key"] is not None:
                by_line.setdefault(f"{item['file']}:{item['line']}", []).append(
                    f"{item['kind']} [{item['key']}]"
                )
    replaced = [
        f"at {line}, expected {' and '.join(missing[line])} but got {' and '.join(got)}"
        for line, got in unexpected.items()
        if line in missing and sorted(missing[line]) != sorted(got)
    ]
    if not replaced:
        return None
    omitted = len(replaced) - MAX_REPLACED_DIAGNOSTIC_LINES
    if omitted > 0:
        replaced[MAX_REPLACED_DIAGNOSTIC_LINES:] = [
            f"and likewise at {omitted} more {'line' if omitted == 1 else 'lines'}"
        ]
    return "; ".join(replaced)


def test_class_frame_location(cls: str, lines: list[str]) -> str | None:
    """Return the location of the first frame in class `cls` of the stack trace that starts `lines`.

    The stack trace is the lines at the start of `lines` that STACK_TRACE_LINE_RE matches.
    A frame is in the class if the frame's class is `cls`, or starts with `cls` and "$", as
    for a nested class or a lambda in the class.  If `cls` is a simple name, as in
    "ValueTest", this procedure compares it with the simple name of the frame's class;
    otherwise, it compares it with the fully qualified name of the frame's class.

    Args:
        cls: a test's class, as GradleTest.cls names it, as in "ValueTest" or
            "org.example.ValueTest".
        lines: lines of a log that follow a test's failure message.

    Returns:
        The frame's file name and line number, as in "ValueTest.java:42", or None if no
        frame of the stack trace is in the class or gives a line number.
    """
    for line in lines:
        if not STACK_TRACE_LINE_RE.match(line):
            break
        match = STACK_TRACE_FRAME_RE.match(line)
        if match is None:
            continue
        # The frame's method, qualified by its class, after any class loader and module.
        method = match["method"].rsplit("/", 1)[-1]
        frame_class = method.rsplit(".", 1)[0]
        if "." not in cls:
            frame_class = frame_class.rsplit(".", 1)[-1]
        if frame_class == cls or frame_class.startswith(f"{cls}$"):
            return match["location"]
    return None


def compiler_error_index(lines: list[str]) -> int | None:
    """Return the index of the first line of `lines` in which a compiler reports an error.

    A line reports it if a regular expression of COMPILER_ERROR_RES matches the line and
    FORMATTING_RE does not.  FORMATTING_RE matches clang-format's "a.c:3:5: error: code
    should be clang-formatted [-Wclang-format-violations]", which formatting_failure
    reports instead.  A line does not report it if the line names a file that
    AUTOCONF_PROBE_RE or TEST_RESOURCE_RE matches, or if the line is an item of a list of
    expected diagnostics that a test did not find:  the line follows a line that
    MISSING_DIAGNOSTICS_RE matches, and the line and every line between them is an item
    that DIAGNOSTIC_LIST_ITEM_RE matches and that is indented more than the line that
    MISSING_DIAGNOSTICS_RE matches.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.  They omit shell trace lines and a script that the CI service
            echoes before running it, so a diagnostic in such a line is ignored.

    Returns:
        The index of the first line that reports an error, or None if no line reports an
        error.
    """
    # The indentation of the line that starts a list of missing diagnostics, while this
    # loop examines the list; otherwise None.
    list_indentation: int | None = None
    for i, line in enumerate(lines):
        indentation = len(line) - len(line.lstrip())
        if (
            list_indentation is not None
            and indentation > list_indentation
            and DIAGNOSTIC_LIST_ITEM_RE.match(line)
        ):
            continue
        list_indentation = indentation if MISSING_DIAGNOSTICS_RE.search(line) else None
        match = compiler_error_match(line)
        if match and not is_ignored_diagnostic(line, match):
            return i
    return None


def is_ignored_diagnostic(line: str, match: re.Match[str]) -> bool:
    """Return true if `line`, in which a compiler reports a diagnostic, does not count.

    The diagnostic does not count if FORMATTING_RE matches `line`, or if AUTOCONF_PROBE_RE
    or TEST_RESOURCE_RE matches the name of the file in which the compiler reports it.

    Args:
        line: a line of a log of the failed steps of a CI job.
        match: the match of a regular expression of COMPILER_ERROR_RES, or of
            COMPILER_WARNING_RE, against the line, with a group "file".

    Returns:
        True if the diagnostic does not count.
    """
    return bool(
        FORMATTING_RE.search(line)
        or AUTOCONF_PROBE_RE.fullmatch(match["file"])
        or TEST_RESOURCE_RE.fullmatch(match["file"])
    )


def compiler_error_match(line: str) -> re.Match[str] | None:
    """Return the match of the first regular expression of COMPILER_ERROR_RES that matches `line`.

    Args:
        line: a line of a log of the failed steps of a CI job.

    Returns:
        The match, whose group "file" is the name of the source file in which a compiler
        reports an error, as in "src/A.java" for "src/A.java:12: error: cannot find
        symbol"; or None if no regular expression of COMPILER_ERROR_RES matches `line`.
    """
    return next((m for regex in COMPILER_ERROR_RES if (m := regex.match(line))), None)


def without_workspace(file: str) -> str:
    r"""Return `file` without the prefix that CI_WORKSPACE_RE matches.

    If `file` is absolute, then this function first resolves each ".." component, because
    one can lead out of the workspace, as "/__w/1/s/../jdk/src/A.java" names a file in the
    directory "/__w/1/jdk", or into it, as "/__w/1/jdk/../s/src/A.java" names a file in the
    workspace "/__w/1/s".

    Args:
        file: the name of a file, such as "/__w/REPO/REPO/src/A.java",
            "file:///__w/REPO/REPO/src/A.kt", or "D:\a\REPO\REPO\src\A.java".

    Returns:
        The name relative to the workspace, such as "src/A.java", if the file is in the
        workspace.  Otherwise, the name with each ".." component resolved and with "/"
        between directories, such as "/__w/1/jdk/src/A.java", if `file` is absolute and has
        a ".." component.  Otherwise, `file` itself.
    """
    # normpath would replace the "//" of "file://" by "/".
    scheme = "file://" if file.startswith("file://") else ""
    name = file.removeprefix(scheme).replace("\\", "/")
    if ".." in name.split("/") and (name.startswith("/") or WINDOWS_DRIVE_RE.match(name)):
        file = scheme + posixpath.normpath(name)
    match = CI_WORKSPACE_RE.match(file)
    return file[match.end() :] if match else file


def without_workspaces(text: str) -> str:
    """Return `text` with each absolute file name in it as without_workspace returns it.

    Args:
        text: a text that describes a failure.

    Returns:
        `text`, in which the name of each file in the workspace is relative to the
        workspace, as in "See the report at: build/reports/index.html" for "See the report
        at: file:///home/runner/work/REPO/REPO/build/reports/index.html".
    """
    return ABSOLUTE_FILE_RE.sub(lambda match: without_workspace(match[0]), text)


def compiler_error(line: str) -> str:
    """Return `line`, in which a compiler reports a diagnostic, in the form that a report shows.

    Args:
        line: a line of a log, for which compiler_error_index returns its index, or which
            COMPILER_WARNING_RE matches.

    Returns:
        The line without leading whitespace, without the "##[error]" or "##[warning]"
        with which GitHub Actions shows an annotation, with the source file's name as
        without_workspace returns it, and truncated to 200 characters, as in
        "src/A.java:12: error: cannot find symbol" for
        "##[error]/home/runner/work/REPO/REPO/src/A.java:12: error: cannot find symbol".
    """
    match = next(
        m for regex in [*COMPILER_ERROR_RES, COMPILER_WARNING_RE] if (m := regex.match(line))
    )
    before = line[match.start("diagnostic") : match.start("file")]
    after = line[match.end("file") :]
    return (before + without_workspace(match["file"]) + after)[:200]


def compiler_error_message(line: str) -> str | None:
    """Return the message of a compiler's error, without the error's file and position.

    Args:
        line: a line of a log, such as "src/A.java:12: error: cannot find symbol".  It
            should not be truncated, because the length of the file's name would then affect
            the result.

    Returns:
        The message, such as "cannot find symbol", which is not truncated; or None if
        `line` does not show a compiler's error, as when it shows a warning, or if the
        error has no message.
    """
    match = compiler_error_match(line)
    if match is None:
        return None
    # Maven's prefix, which is the match, precedes javac's "error: ".
    return line[match.end() :].lstrip(": ").removeprefix("error: ") or None


def one_checker_messages(message: str) -> list[str]:
    """Return the forms of `message` that name one checker rather than a list of checkers.

    Args:
        message: the message of a compiler's error, as compiler_error_message returns it.

    Returns:
        For each checker name in the list with which `message` starts, as CHECKER_LIST_RE
        describes, `message` with the list replaced by that name, as in ["[value:assignment]
        incompatible types.", "[allcheckers:assignment] incompatible types."] for "[[value,
        allcheckers]:assignment] incompatible types."; or [] if `message` does not start
        with such a list.
    """
    match = CHECKER_LIST_RE.match(message)
    if match is None:
        return []
    rest = message[match.end() :]
    return [f"[{checker}:{rest}" for checker in match["checkers"].split(", ")]


def checker_framework_crash_report(lines: list[str]) -> range | None:
    """Return the indices in `lines` of the first report of the Checker Framework's crash.

    The report starts with a line that CF_CRASH_RE matches, and it continues through the
    lines that follow it and that start with whitespace, because javac indents each line
    of a diagnostic after the first.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The indices of the report's lines, as in range(3, 9) for a report that occupies
        lines[3] through lines[8], or None if `lines` holds no such report.
    """
    start = next((i for i, line in enumerate(lines) if CF_CRASH_RE.match(line)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if not lines[i][:1].isspace()), len(lines))
    return range(start, end)


def checker_framework_crash(lines: list[str]) -> str | None:
    """Return the key lines of the first report of the Checker Framework's crash in `lines`.

    checker_framework_crash_report gives the lines of the report.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        "Checker Framework crashed", followed by ": " and the report's key lines,
        separated by "; ":  the line that CF_CRASH_COMPILATION_UNIT_RE matches; the line
        that CF_CRASH_LAST_TREE_RE matches, followed by " " and the next line, which is
        the line of the source file that holds the tree; the exception that
        CF_CRASH_EXCEPTION_RE's group "exception" gives, without its repetition after
        "; "; and the first frame of the stack trace after the exception that
        CF_STACK_FRAME_RE matches, as in "Checker Framework crashed: Compilation unit:
        /src/A.java; Last visited tree at line 584 column 11: x = f(y);
        java.lang.ClassCastException: class A cannot be cast to class B; at
        org.checkerframework.dataflow.expression.JavaExpression.fromTree(JavaExpression.java:766)".
        Each key line is without leading and trailing whitespace and is truncated to 200
        characters, and the text omits each key line that the report lacks, as when the
        compiler ran with -AnoPrintErrorStack.  None if `lines` holds no such report.
    """
    report_indices = checker_framework_crash_report(lines)
    if report_indices is None:
        return None
    report = lines[report_indices.start + 1 : report_indices.stop]
    details = []
    for i, line in enumerate(report):
        if CF_CRASH_COMPILATION_UNIT_RE.match(line):
            details.append(line.strip())
        elif CF_CRASH_LAST_TREE_RE.match(line):
            source = report[i + 1].strip() if i + 1 < len(report) else ""
            details.append(f"{line.strip()} {source}".strip())
        elif match := CF_CRASH_EXCEPTION_RE.match(line):
            exception = match["exception"].strip()
            # The text is "X; X" if the exception's description X has one line.
            half = (len(exception) - 2) // 2
            if exception == f"{exception[:half]}; {exception[:half]}":
                exception = exception[:half]
            details.append(exception)
            frame = next(
                (m["frame"] for later in report[i + 1 :] if (m := CF_STACK_FRAME_RE.match(later))),
                None,
            )
            if frame:
                details.append(frame)
            break
    summary = "Checker Framework crashed"
    return f"{summary}: {'; '.join(detail[:200] for detail in details)}" if details else summary


def checker_framework_crash_location(lines: list[str]) -> SourceLocation | None:
    """Return the location that the first report of the Checker Framework's crash names.

    checker_framework_crash_report gives the lines of the report.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.

    Returns:
        The line of the tree that the Checker Framework visited last, in the source file
        that it was checking, such as line 584 of "/src/A.java".  Unlike the text that
        checker_framework_crash returns, the file's name is not truncated.  None if `lines`
        holds no such report, or if the report does not name both the file and the line.
    """
    report_indices = checker_framework_crash_report(lines)
    if report_indices is None:
        return None
    report = lines[report_indices.start + 1 : report_indices.stop]
    unit = next((m for line in report if (m := CF_CRASH_COMPILATION_UNIT_RE.match(line))), None)
    tree = next((m for line in report if (m := CF_CRASH_LAST_TREE_RE.match(line))), None)
    return SourceLocation(unit["file"], int(tree["line"])) if unit and tree else None


def javac_error_hiding_diagnostics(lines: list[str]) -> str | None:
    """Return a report of an error of javac that can have kept a checker from checking a test.

    The Checker Framework's test harness compiles all the files of a test at once, so an
    error that javac itself reports, rather than a checker, such as "[annotation value not
    of an allowable type]", can stop the compilation before the checker checks any file.
    Then the test finds few of its expected diagnostics, and its other failures stay
    hidden until the error is fixed.

    Args:
        lines: lines of a log of the failed steps of a CI job.

    Returns:
        A report that names the first item of a list of unexpected diagnostics that
        JAVAC_ERROR_ITEM_RE matches and the numbers of the line before the list that
        FOUND_DIAGNOSTICS_RE matches, as in "javac error A.java:38: error: [annotation
        value not of an allowable type] is not a checker's diagnostic, and only 65 of 384
        expected diagnostics were found; such an error can keep the checker from checking
        the test's files, so fixing it can reveal more failures"; or None if the log shows
        no such item that follows such a line in which the first number is less than the
        second.
    """
    # The match of the last line that FOUND_DIAGNOSTICS_RE matches, if the first number in
    # it is less than the second; otherwise None.
    found: re.Match[str] | None = None
    # The indentation of the line that starts a list of unexpected diagnostics, while this
    # loop examines the list; otherwise None.  The list continues through each line that
    # is indented more than that line:  each item, and each continuation line of an
    # item's message, such as "  found   : @Nullable String" or javac's "  symbol: ...".
    list_indentation: int | None = None
    for line in lines:
        indentation = len(line) - len(line.lstrip())
        if list_indentation is not None and indentation > list_indentation:
            if (
                found
                and DIAGNOSTIC_LIST_ITEM_RE.match(line)
                and (item := JAVAC_ERROR_ITEM_RE.match(line))
            ):
                return (
                    f"javac error {item['diagnostic']} is not a checker's diagnostic, and only"
                    f" {found['found']} of {found['expected']} expected diagnostics were"
                    " found; such an error can keep the checker from checking the test's"
                    " files, so fixing it can reveal more failures"
                )
            continue
        list_indentation = indentation if UNEXPECTED_DIAGNOSTICS_RE.search(line) else None
        if match := FOUND_DIAGNOSTICS_RE.search(line):
            found = match if int(match["found"]) < int(match["expected"]) else None
    return None


def lint_diff_files(lines: list[str]) -> list[str | None]:
    """Return, for each line of `lines`, the file from which `ci-lint-diff` printed it.

    `ci-lint-diff` printed a line if the last shell trace line before the line shows a run
    of `ci-lint-diff`, or shows a run of `lint-diff.py` on the file that the last run of
    `ci-lint-diff` before the line reads.  A trace of any other command shows that the
    lines after it, up to the next trace line, are not output of `ci-lint-diff`.

    Args:
        lines: lines of a log, including shell trace lines.

    Returns:
        A list as long as `lines`, whose element for a line that `ci-lint-diff` printed is
        the file of diagnostics that CI_LINT_DIFF_TRACE_RE's group "file" names, as in
        "/tmp/warnings-checkNullness.txt", and whose other elements are None.
    """
    result: list[str | None] = []
    # The file of the last run of ci-lint-diff.
    last_run: str | None = None
    # The file from which ci-lint-diff printed the current line, if it did.
    current: str | None = None
    for line in lines:
        if match := CI_LINT_DIFF_TRACE_RE.match(line):
            current = last_run = match["file"]
        elif match := LINT_DIFF_PY_TRACE_RE.match(line):
            current = last_run if match["file"] == last_run else None
        elif TRACE_LINE_RE.match(line):
            current = None
        result.append(current)
    return result


class OverriddenMethod(NamedTuple):
    """A method that another method overrides.

    Attributes:
        class_name: the simple name of the class that declares the method, such as
            "CFAbstractTransfer".
        method: the method's name, such as "processPostconditions".
    """

    class_name: str
    method: str


def overridden_method(lines: list[str], error_index: int) -> OverriddenMethod | None:
    """Return the overridden method that the diagnostic at `error_index` names.

    The Checker Framework issues such a diagnostic, whose message key is, for example,
    "override.param", when the types in a method's signature are incompatible with those of
    the method that it overrides.

    Args:
        lines: the lines of a log of the failed steps of a CI job, as examined_lines
            returns them.
        error_index: the index in `lines` of the first line of a compiler's diagnostic.

    Returns:
        The method in the signature that follows the line "cannot override method in CLASS"
        of the diagnostic; or None if the diagnostic, which continues through the lines that
        follow its first line and that start with whitespace, has no such line.
    """
    report = itertools.takewhile(
        lambda line: line[:1].isspace(), itertools.islice(lines, error_index + 1, None)
    )
    for line in report:
        if class_match := OVERRIDDEN_CLASS_RE.match(JAVA_ANNOTATION_RE.sub("", line)):
            signature = JAVA_ANNOTATION_RE.sub("", next(report, ""))
            if method_match := METHOD_SIGNATURE_RE.match(signature):
                return OverriddenMethod(class_match["class"], method_match["method"])
            return None
    return None


class LogExamination(NamedTuple):
    """What the log of a failed CI job shows about the job's failure.

    Attributes:
        transient: the line that shows that the job failed transiently, as
            transient_reason returns it, or None if the log shows no transient failure,
            shows that a formatting check failed, shows a compiler's error or a
            compiler's warning that `ci-lint-diff` printed, shows that a test failed and
            that a compiler reported an error in a file that TEST_RESOURCE_RE matches,
            or shows that the Checker Framework crashed and shows no transient failure
            after the report of the crash.
        formatting: the line that shows that a formatting check of the job failed, as
            formatting_failure returns it, or None if the log shows no such failure.
        error: the first line in which a compiler reports an error, or if there is none,
            the first compiler's warning that `ci-lint-diff` printed, as compiler_error
            returns it, or None if the log shows neither.
        gradle: why Gradle reports that the job's build failed, as gradle_failure returns
            it; or if that is None and formatting is not None, the Gradle formatting task
            that failed, as gradle_formatting_task_failure returns it; or None if the log
            shows neither.
        lint_diff: the file of diagnostics, as lint_diff_files returns it, from which
            `ci-lint-diff` printed error, or None if error is None or if the log does
            not show that `ci-lint-diff` printed error.
        tests: the tests that failed, as failed_tests returns them,
            or None if gradle is None or if the log shows no failed test.
        hooks: the pre-commit or prek hooks that failed, as failed_hooks returns them,
            or None if the log shows no failed hook.
        test_failure: the first test that failed, and its failure message, as the
            first element of the list that first_test_failures returns, or None if tests
            is None.
        other_class_failures: for each other class of which some test failed, the first
            test of the class that failed, and its failure message, as the other elements
            of the list that first_test_failures returns, but at most
            MAX_OTHER_CLASS_FAILURES of them, such as ("SideEffectsOnlyTest > run[...]:
            java.lang.AssertionError: 146 out of 146 expected diagnostics were found.",);
            or () if tests is None.  A failure of each class can have its own cause.
        last_change: the commit that last changed the line of error, or of crash if error
            is None, as error_line_last_change returns it, such as one whose description
            is "commit d3cf9464bf (Fix a bug) last changed line 12", or None if both error
            and crash are None, if the commit that the job built is unknown, or if
            error_line_last_change returns None.
            examine_log always sets it to None, because a log does not show which commit
            its job built.
        crash: the key lines of the first report of the Checker Framework's crash, as
            checker_framework_crash returns them, or None if the log shows no such
            report.
        lint_diff_other_errors: the number of compiler's errors other than error that
            `ci-lint-diff` printed from lint_diff, such as 2; or 0 if lint_diff is None.
        lint_diff_other_warnings: the number of compiler's warnings other than error
            that `ci-lint-diff` printed from lint_diff, such as 4; or 0 if lint_diff is
            None.  `ci-lint-diff` fails because of a warning, too.
        lint_diff_others: the compiler's errors and warnings other than error that
            `ci-lint-diff` printed from lint_diff, as compiler_error returns them, in the
            order of the log, but at most MAX_LINT_DIFF_OTHERS of them, such as
            ("src/A.java:20: warning: [nullness:argument] ...",); or () if lint_diff is
            None.
        missing_artifacts: the artifacts that Gradle did not find, as the function
            missing_artifacts returns them, or None if the log shows no such artifact.
        hidden_failures: a report of an error of javac that can have kept a checker from
            checking the files of a test, as javac_error_hiding_diagnostics returns it,
            or None if test_failure is None or if javac_error_hiding_diagnostics returns
            None.
        missing_snapshots: the snapshots that Maven Central's snapshot repository lacks,
            as the function missing_snapshots returns them, or () if transient is not
            None.
        rejected_dependencies: the dependencies that Gradle rejected because they require a
            newer Java version than the build targets, as the function rejected_dependencies
            returns them.
        other_gradle_failures: the failures that Gradle reports and that neither
            missing_artifacts nor rejected_dependencies shows, as the function
            other_gradle_failures returns them.
        error_message: the message of error, as compiler_error_message returns it, such as
            "cannot find symbol"; or None if error is None, is a warning, or has no
            message.  Unlike error, it is not truncated.
        overridden_method: the method that a method named by error overrides incorrectly,
            as the function overridden_method returns it, or None if error is None or is
            not about such a method.
        crash_location: the line of source code that the report of crash names, as
            checker_framework_crash_location returns it, or None if crash is None or if
            the report names no such line.
    """

    transient: str | None
    formatting: str | None
    error: str | None
    gradle: str | None
    lint_diff: str | None = None
    tests: str | None = None
    hooks: str | None = None
    test_failure: str | None = None
    last_change: LineLastChange | None = None
    other_class_failures: tuple[str, ...] = ()
    crash: str | None = None
    lint_diff_other_errors: int = 0
    lint_diff_other_warnings: int = 0
    hidden_failures: str | None = None
    lint_diff_others: tuple[str, ...] = ()
    missing_artifacts: str | None = None
    missing_snapshots: tuple[str, ...] = ()
    rejected_dependencies: tuple[RejectedDependency, ...] = ()
    other_gradle_failures: frozenset[str] = frozenset()
    error_message: str | None = None
    overridden_method: OverriddenMethod | None = None
    crash_location: SourceLocation | None = None

    def print_missing_snapshots(self) -> None:
        """Print a line for each element of missing_snapshots, which says to publish it."""
        for snapshot in self.missing_snapshots:
            print(
                "    Maven Central's snapshot repository, which deletes old snapshots, does not"
                f" hold {snapshot}; publish it, then rerun the job"
            )

    def print_lint_diff_others(self) -> None:
        """Print each element of lint_diff_others on its own line.

        Each line starts with "    other diagnostic that ci-lint-diff reported: ".
        """
        for diagnostic in self.lint_diff_others:
            print(f"    other diagnostic that ci-lint-diff reported: {diagnostic}")

    def print_test_failures(
        self, added: Callable[[str], str | None] = lambda _failure: None
    ) -> None:
        """Print test_failure, hidden_failures, and other_class_failures, each on its own line.

        The line of test_failure starts with "    first test failure: ", the line of
        hidden_failures starts with "    ", and the line of each element of
        other_class_failures starts with "    first failure of another test class: ".
        This prints nothing if test_failure is None.

        Args:
            added: a function that returns the line that follows the line of a failure,
                after "    ", such as the line that test_added_line or
                input_file_added_line returns, or None for no line.  Its argument is
                test_failure or an element of other_class_failures.
        """
        if self.test_failure:
            print(f"    first test failure: {self.test_failure}")
            line = added(self.test_failure)
            if line:
                print(f"    {line}")
            if self.hidden_failures:
                print(f"    {self.hidden_failures}")
        for failure in self.other_class_failures:
            print(f"    first failure of another test class: {failure}")
            line = added(failure)
            if line:
                print(f"    {line}")

    def lint_diff_others_text(self) -> str:
        """Return the text that names the other diagnostics that `ci-lint-diff` printed.

        Returns:
            " and ", the number of other diagnostics, " other diagnostics (", and the
            numbers of errors and of warnings among them, and ")", as in " and 6 other
            diagnostics (2 errors, 4 warnings)" or " and 1 other diagnostic (0 errors, 1
            warning)"; or "" if lint_diff_other_errors and lint_diff_other_warnings are
            0.
        """
        others = self.lint_diff_other_errors + self.lint_diff_other_warnings
        if not others:
            return ""

        def count(number: int, noun: str) -> str:
            return f"{number} {noun}{'' if number == 1 else 's'}"

        return (
            f" and {count(others, 'other diagnostic')}"
            f" ({count(self.lint_diff_other_errors, 'error')},"
            f" {count(self.lint_diff_other_warnings, 'warning')})"
        )

    def failure_location(self) -> SourceLocation | None:
        """Return the line of source code at which the job failed.

        Returns:
            The location that error names, as SourceLocation.from_diagnostic returns it; or
            crash_location if error is None.
        """
        return SourceLocation.from_diagnostic(self.error) if self.error else self.crash_location

    def not_transient_suffix(self) -> str:
        """Return the text that follows "not transient" in a report of the job's failure.

        Returns:
            "; formatting check failed: " and formatting, if formatting is not None
            (without a colon at its end if gradle is not None), followed by "; " and
            hooks, if hooks is not None, followed by "; error: " and error, if error is
            not None, followed by "; ci-lint-diff reported it", the text that
            lint_diff_others_text returns, ", from the diagnostics in ", and lint_diff,
            if lint_diff is not None, followed by "; " and the description
            of last_change, if last_change is not None (followed by ", and ci-lint-diff
            reported the error because the pull request changes a nearby line", if
            lint_diff is not None and last_change.in_base is True), followed by "; " and
            crash, if crash is not None (followed by "; " and the description of
            last_change here, rather than before crash, if error is None and last_change
            is not None), followed by "; " and missing_artifacts, if
            missing_artifacts is not None, followed by "; Gradle rejected " and
            rejected_dependencies, separated by ", ", if rejected_dependencies is not empty,
            as in "; Gradle rejected org.example:a:1.0 (requires Java 21, but the build
            targets Java 17)", where truncate truncates the text after "; " to 300
            characters, followed by "; " and gradle, if gradle is not None, followed by
            "; " and tests, if tests is not None, as in "; formatting
            check failed: The following files had format violations:; error:
            src/A.java:12: error: cannot find symbol", "; error: src/A.java:12: error:
            cannot find symbol; commit d3cf9464bf (Fix a bug) last changed line 12", ";
            Checker Framework crashed: Compilation unit: /src/A.java; Last visited tree at
            line 12 column 5: x = f(y); java.lang.NullPointerException; at
            org.checkerframework.framework.A.f(A.java:3)", "; Gradle task
            :framework:checkInterning failed: A.java:3: error: not.interned", "; Gradle
            task :framework:test failed: There were failing tests. See the report at:
            file:///r/index.html; failed tests: ValueTest.testFoo", or "; formatting
            check failed: hook gradle-spotless modified files; failed hooks:
            gradle-spotless"; or "" if formatting, hooks, error, crash,
            missing_artifacts, gradle, and tests are None and rejected_dependencies is
            empty.
        """
        if not self.formatting:
            formatting = ""
        elif self.gradle:
            formatting = f"; formatting check failed: {self.formatting.rstrip(':')}"
        else:
            formatting = f"; formatting check failed: {self.formatting}"
        hooks = f"; {self.hooks}" if self.hooks else ""
        error = f"; error: {self.error}" if self.error else ""
        lint_diff = (
            f"; ci-lint-diff reported it{self.lint_diff_others_text()}, from the diagnostics"
            f" in {self.lint_diff}"
            if self.lint_diff
            else ""
        )
        last_change = f"; {self.last_change.description()}" if self.last_change else ""
        if self.lint_diff and self.last_change and self.last_change.in_base:
            last_change += (
                ", and ci-lint-diff reported the error because the pull request changes a"
                " nearby line"
            )
        crash = f"; {self.crash}" if self.crash else ""
        missing = f"; {self.missing_artifacts}" if self.missing_artifacts else ""
        if self.rejected_dependencies:
            dependencies = ", ".join(
                f"{r.dependency} (requires Java {r.required}, but the build targets Java"
                f" {r.target})"
                for r in self.rejected_dependencies
            )
            rejected = f"; {truncate(f'Gradle rejected {dependencies}', 300)}"
        else:
            rejected = ""
        gradle = f"; {self.gradle}" if self.gradle else ""
        tests = f"; {self.tests}" if self.tests else ""
        # last_change follows the text whose line it describes.
        located = (
            error + lint_diff + last_change + crash if error else lint_diff + crash + last_change
        )
        return formatting + hooks + located + missing + rejected + gradle + tests

    def shows_cause(self) -> bool:
        """Return True if this shows a specific cause of the job's failure.

        Two jobs can have the same formatting, hooks, or gradle even if they failed for
        different reasons, as when gradle is "Gradle task :typecheck failed: Process
        'command 'make'' finished with non-zero exit value 2".

        Returns:
            True if this shows a compiler's error or warning, a failed test, a crash of the
            Checker Framework, an artifact that Gradle did not find, or a dependency that
            Gradle rejected.  Such an artifact or dependency counts even if a later build
            succeeded, because a script that builds several projects can fail at its end if
            some build failed.  A rejected dependency does not count if other_gradle_failures
            is not empty, because this might not show the cause of those failures.
        """
        if (
            self.error
            or self.crash
            or self.tests
            or self.test_failure
            or self.missing_artifacts
            or (self.rejected_dependencies and not self.other_gradle_failures)
        ):
            return True
        gradle = self.gradle or ""
        detail = gradle.partition(" failed: ")[2]
        return bool(COMPILER_ERROR_RE.search(gradle) or COMPILER_WARNING_RE.match(detail))


def examine_log(log: str) -> LogExamination:
    """Return what `log` shows about the failure of its job.

    A log that shows that a formatting check failed, that a compiler reported an error,
    or that `ci-lint-diff` printed a compiler's warning shows no transient failure, even
    if some line of it matches TRANSIENT_RE, because the formatting check, the compiler,
    or `ci-lint-diff` fails the same way when the job is rerun.  Nor does a log that shows
    that a test failed and that a compiler reported an error in a file that
    TEST_RESOURCE_RE matches, because the test can have failed because of the error, which
    recurs when the job is rerun.  A log that shows that the Checker Framework crashed
    shows no transient failure before the first report of the crash, because the Checker
    Framework crashes the same way when the job is rerun; a transient failure after the
    report can be what failed the job, as when a script such as the Checker Framework's
    `wpi.sh` prints the log of a project whose checking crashed and then continues.
    Likewise, a log that shows that Gradle rejected a dependency shows no transient failure
    before the end of Gradle's last report of a rejection, as rejection_report_end returns
    it, because Gradle rejects the dependency again when the job is rerun; a transient
    failure after that report can be what failed the job, as when a script ignores the
    failure of the build and then continues.  The lines that `examined_lines` omits are
    ignored, except that shell trace lines show which lines `ci-lint-diff` printed, and a
    comment, as examined_log_lines marks it, can be part of a test's failure message.

    Args:
        log: a log of the failed steps of a CI job.

    Returns:
        What the log shows.
    """
    log_lines = examined_log_lines(log)
    traced_lines = [line.text for line in log_lines if not line.comment]
    # The index in traced_lines of each line that is not a shell trace line.
    untraced = [i for i, line in enumerate(traced_lines) if not TRACE_LINE_RE.match(line)]
    lines = [traced_lines[i] for i in untraced]
    traced_lint_diff_files = lint_diff_files(traced_lines)
    lint_diff_files_of_lines = [traced_lint_diff_files[i] for i in untraced]
    formatting = formatting_failure(lines)
    error_index = compiler_error_index(lines)
    if error_index is None:
        error_index = next(
            (
                i
                for i, line in enumerate(lines)
                if lint_diff_files_of_lines[i] and COMPILER_WARNING_RE.match(line)
            ),
            None,
        )
    # Each other diagnostic that ci-lint-diff printed, in the form that compiler_error
    # returns, so that a diagnostic that the log shows more than once counts once, as when
    # ci-lint-diff runs twice on the same file.  Each is a dict whose values are None,
    # which keeps the diagnostics in the order of the log.
    lint_diff_other_errors: dict[str, None] = {}
    lint_diff_other_warnings: dict[str, None] = {}
    lint_diff_others: dict[str, None] = {}
    if error_index is None:
        error = error_message = lint_diff = None
    else:
        error = compiler_error(lines[error_index])
        error_message = compiler_error_message(lines[error_index])
        lint_diff = lint_diff_files_of_lines[error_index]
        if lint_diff:
            for i, line in enumerate(lines):
                if lint_diff_files_of_lines[i] != lint_diff:
                    continue
                if match := compiler_error_match(line):
                    others = lint_diff_other_errors
                elif match := COMPILER_WARNING_RE.match(line):
                    others = lint_diff_other_warnings
                else:
                    continue
                if not is_ignored_diagnostic(line, match) and compiler_error(line) != error:
                    others[compiler_error(line)] = None
                    lint_diff_others[compiler_error(line)] = None
    crash = checker_framework_crash(lines)
    gradle = gradle_failure(lines)
    tests = failed_tests(lines) if gradle else None
    if gradle is None and formatting:
        gradle = gradle_formatting_task_failure(lines)
    if (
        formatting
        or error
        or (
            tests
            and any(
                (match := compiler_error_match(line)) and TEST_RESOURCE_RE.fullmatch(match["file"])
                for line in lines
            )
        )
    ):
        transient = None
    else:
        crash_report = checker_framework_crash_report(lines)
        crash_end = crash_report.stop if crash_report else 0
        transient = transient_reason(lines[max(crash_end, rejection_report_end(lines)) :])
    hooks = failed_hooks(lines)
    test_failures = (
        first_test_failures([line for line in log_lines if not TRACE_LINE_RE.match(line.text)])
        if tests
        else []
    )
    return LogExamination(
        transient,
        formatting,
        error,
        gradle,
        lint_diff,
        tests,
        hooks,
        test_failures[0] if test_failures else None,
        crash=crash,
        crash_location=checker_framework_crash_location(lines),
        other_class_failures=tuple(test_failures[1 : 1 + MAX_OTHER_CLASS_FAILURES]),
        lint_diff_other_errors=len(lint_diff_other_errors),
        lint_diff_other_warnings=len(lint_diff_other_warnings),
        lint_diff_others=tuple(lint_diff_others)[:MAX_LINT_DIFF_OTHERS],
        hidden_failures=javac_error_hiding_diagnostics(lines) if test_failures else None,
        missing_artifacts=missing_artifacts(lines),
        missing_snapshots=missing_snapshots(lines) if transient is None else (),
        rejected_dependencies=rejected_dependencies(lines),
        other_gradle_failures=other_gradle_failures(lines),
        error_message=error_message,
        overridden_method=(None if error_index is None else overridden_method(lines, error_index)),
    )


class ClonedRepository(NamedTuple):
    """A repository that a CI job cloned, as the job's log shows it.

    Attributes:
        repository: the repository's GitHub slug, such as "plume-lib/plume-util", or for
            a repository that is not on GitHub, its URL, as the clone's command names it.
        branch: the branch that the clone's command names, such as "master", or None if
            the command names none.
        commit: the full hash of the commit that the clone holds, such as
            "31627429c774f4c0e13c20c10a5535f8635096d1", or None if the log does not
            show it.
        upstream: the GitHub slug of the upstream repository, such as "typetools/jdk" for
            a clone of either "typetools/jdk" or its fork "mernst/jdk", or None if the log
            does not show it.
    """

    repository: str
    branch: str | None
    commit: str | None
    upstream: str | None = None

    def description(self) -> str:
        """Return the description of the clone that a report shows.

        Returns:
            repository, followed by " at " and the abbreviated commit if commit is not
            None, as in "plume-lib/plume-util at 31627429c"; or else by " (branch " and
            branch and ")" if branch is not None, as in "typetools/jdk (branch
            master)".
        """
        if self.commit:
            return f"{self.repository} at {self.commit[:SHORT_SHA_LENGTH]}"
        if self.branch:
            return f"{self.repository} (branch {self.branch})"
        return self.repository


@functools.cache
def clone_behind_line(clone: ClonedRepository) -> str | None:
    """Return the line that says how many upstream commits `clone` lacks.

    The line counts the commits that the default branch of clone.upstream holds now, which
    can include commits that landed after the job ran.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        clone: a repository that a CI job cloned.

    Returns:
        The line, such as "mernst/jdk at 6ddee177d lacks 2 commits of typetools/jdk's
        default branch, master"; or None if the clone lacks no commit, if clone.commit or
        clone.upstream is None, or if the clone is of the default branch of
        clone.upstream.
    """
    if clone.commit is None or clone.upstream is None:
        return None
    default_branch = request_util.gh_api(f"repos/{clone.upstream}")["default_branch"]
    if clone.repository == clone.upstream and clone.branch == default_branch:
        return None
    path = (
        f"repos/{clone.upstream}/compare/{urllib.parse.quote(default_branch)}...{clone.commit}"
        "?per_page=1"
    )
    behind = request_util.gh_api(path)["behind_by"]
    if not behind:
        return None
    commits = "1 commit" if behind == 1 else f"{behind} commits"
    return (
        f"{clone.description()} lacks {commits} of {clone.upstream}'s default branch,"
        f" {default_branch}"
    )


def parse_clone_command(args: str) -> tuple[ClonedRepository, str] | None:
    r"""Return the repository that a `git clone` command clones, and the clone's directory.

    Args:
        args: the arguments of a `git clone` command, as group "args" of
            CLONE_COMMAND_RE gives them, such as "-q -b master --depth 1
            https://github.com/plume-lib/plume-util.git /tmp/plume-util".

    The command ends at the first shell operator, such as "||" in "URL || (sleep 60 &&
    git clone URL)" or ">&" in "URL 2>&1".  In an unquoted absolute Windows file name, such
    as "D:\tmp\plume-util", a backslash separates directories rather than quoting the
    next character, and this function replaces it by "/".

    Returns:
        The repository, whose commit and upstream are None, and the directory, as `args`
        names it or, if `args` names none, as `git clone` derives it from the URL, such as
        "/tmp/plume-util"; or None if `args` cannot be split into words as a shell
        does or names no URL.
    """
    args = WINDOWS_BACKSLASH_WORD_RE.sub(lambda m: m[0].replace("\\", "/"), args)
    lexer = shlex.shlex(args, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    words = []
    try:
        for word in lexer:
            if word and all(c in lexer.punctuation_chars for c in word):
                # A redirection's file descriptor, such as "2" in "2>&1", is not an
                # argument of the command.
                if ("<" in word or ">" in word) and words and words[-1].isdigit():
                    words.pop()
                break
            words.append(word)
    except ValueError:
        return None
    branch = None
    positional = []
    i = 0
    while i < len(words):
        word = words[i]
        if word == "--":
            positional.extend(words[i + 1 :])
            break
        if word in GIT_CLONE_VALUE_OPTIONS and i + 1 < len(words):
            if word in {"-b", "--branch"}:
                branch = words[i + 1]
            i += 2
            continue
        if word.startswith("--branch="):
            branch = word.removeprefix("--branch=")
        elif not word.startswith("-"):
            positional.append(word)
        i += 1
    if not positional:
        return None
    url = positional[0]
    directory = (
        positional[1]
        if len(positional) > 1
        else url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    )
    match = GITHUB_REPOSITORY_URL_RE.fullmatch(url)
    repository = match["slug"] if match else url
    return ClonedRepository(repository, branch, None), directory


def normalize_file_name(name: str) -> str:
    r"""Return `name` in a form that is the same for different spellings of a file's name.

    Args:
        name: the name of a file or directory on a CI service's runner, such as
            "/tmp/plume-util/", "../jdk", or "d:\tmp\plume-util".

    Returns:
        The name, normalized by posixpath.normpath.  If `name` is not an absolute POSIX
        name, then "/" replaces each backslash.  In an absolute POSIX name, such as
        "/tmp/deps\old", a backslash is an ordinary character rather than a separator.
        A Windows drive letter is in upper case, without the "/" that precedes it in a
        "file:///" URI, as in "D:/tmp/plume-util" for "/d:/tmp/plume-util".
    """
    with_slashes = name.replace("\\", "/")
    if not name.startswith("/") or WINDOWS_DRIVE_RE.match(with_slashes):
        name = with_slashes
    if drive := WINDOWS_DRIVE_RE.match(name):
        name = drive[0].removeprefix("/").upper() + name[drive.end() :]
    return posixpath.normpath(name)


class Clone(NamedTuple):
    """A clone that a CI job made, as the job's log shows it.

    Attributes:
        directory: the directory into which the job cloned the repository, as the clone's
            command names it, normalized by normalize_file_name, such as
            "/tmp/plume-util", "D:/tmp/plume-util", or "../jdk".
        repository: the repository that the clone holds.
    """

    directory: str
    repository: ClonedRepository


def clones(log: str) -> list[Clone]:
    r"""Return the clones that the log of a CI job shows.

    A line that CLONE_COMMAND_RE matches shows a clone.  The first later line that
    CLONE_COMMIT_RE matches and that names the clone's directory, before another clone
    into that directory, shows the commit that the clone holds.  A line that
    CLONE_UPSTREAM_RE matches, between those two lines, and that names the clone's
    directory shows the clone's upstream repository.  A line that CLONE_COMMIT_RE or
    CLONE_UPSTREAM_RE matches but that follows no clone into its directory shows nothing,
    because the log does not show which repository the directory holds.  A clone into a
    directory whose earlier clone's commit the log has not shown replaces that earlier
    clone, which failed or was retried.  The lines can spell a directory differently,
    as "/tmp/plume-util/" and "/tmp/plume-util", as "./jdk" and "jdk", or as "D:\jdk" and
    "D:/jdk".

    Args:
        log: a log of a CI job, such as its whole log.

    Returns:
        The clones, in their order in the log, possibly with duplicates.
    """
    result: list[Clone] = []
    # For each directory into which a clone's command cloned a repository and whose
    # commit the log has not shown yet, the index of the clone in `result`.  Each key is
    # normalized by normalize_file_name.
    pending: dict[str, int] = {}
    for line in log.splitlines():
        if command := CLONE_COMMAND_RE.search(line):
            parsed = parse_clone_command(command["args"])
            if parsed is not None:
                repository, directory = parsed
                clone = Clone(normalize_file_name(directory), repository)
                if clone.directory in pending:
                    result[pending[clone.directory]] = clone
                else:
                    pending[clone.directory] = len(result)
                    result.append(clone)
        elif (
            (of := CLONE_UPSTREAM_RE.search(line))
            and (index := pending.get(normalize_file_name(of["directory"]))) is not None
            and (url := GITHUB_REPOSITORY_URL_RE.fullmatch(of["url"]))
        ):
            clone = result[index]
            result[index] = clone._replace(
                repository=clone.repository._replace(upstream=url["slug"])
            )
        elif (at := CLONE_COMMIT_RE.search(line)) and (
            index := pending.pop(normalize_file_name(at["directory"]), None)
        ) is not None:
            clone = result[index]
            result[index] = clone._replace(
                repository=clone.repository._replace(commit=at["commit"])
            )
    return result


def cloned_repositories(log: str) -> list[ClonedRepository]:
    """Return the repositories that the log of a CI job shows that the job cloned.

    `clones` describes which lines of the log show a clone and its commit.

    Args:
        log: a log of a CI job, such as its whole log.

    Returns:
        The repositories, in the order of their clones, without duplicates.
    """
    return list(dict.fromkeys(clone.repository for clone in clones(log)))


def clone_containing(log: str, file: str) -> ClonedRepository | None:
    """Return the repository, of those that the job of `log` cloned, that holds `file`.

    Only a clone whose directory is absolute, such as "/tmp/plume-util" or
    "D:/tmp/plume-util", can hold `file`, because the log does not reliably show the
    directory against which a relative directory, such as "../jdk", is resolved.  A clone
    into the job's workspace, such as "/__w/REPO/REPO", does not hold `file`, because that
    clone is the job's own repository.

    Args:
        log: a log of a CI job, such as its whole log.
        file: the name of a file, such as
            "/tmp/plume-util/src/main/java/org/plumelib/util/MostlySingletonSet.java" in
            a compiler's diagnostic.  This function takes a relative name, such as
            "jdk/src/A.java", to be relative to the job's workspace, as the names that
            without_workspace returns are.  This function ignores a leading "file://", and
            it treats a backslash as normalize_file_name does.

    Returns:
        The repository that the last clone into a directory that contains `file` holds,
        as `clones` returns it, or None if no clone's absolute directory, other than the
        workspace, contains `file`.
    """
    # Normalize the name before removing the workspace, as for a clone's directory below,
    # because normalize_file_name treats a backslash in an absolute POSIX name specially.
    name = without_workspace(normalize_file_name(file.removeprefix("file://")))
    result = None
    for clone in clones(log):
        if not (clone.directory.startswith("/") or WINDOWS_DRIVE_RE.match(clone.directory)):
            continue
        # This is "" if the clone is into the workspace.
        directory = without_workspace(clone.directory.rstrip("/") + "/")
        if directory and name.startswith(directory):
            result = clone.repository
    return result


class SourceLocation(NamedTuple):
    """A line of a source file that a compiler's diagnostic or a crash report names.

    Attributes:
        file: the file's name as the diagnostic gives it, such as "src/A.java" or
            "/__w/REPO/OTHER/src/A.java".
        line: the line number, an integer such as 12 in "src/A.java:12: error: ...".
    """

    file: str
    line: int

    @classmethod
    def from_diagnostic(cls, diagnostic: str) -> SourceLocation | None:
        """Return the location that `diagnostic` names.

        Args:
            diagnostic: a compiler's diagnostic, as compiler_error returns it, such as
                "src/A.java:12: error: cannot find symbol".

        Returns:
            The location, or None if a regular expression of COMPILER_ERROR_RES or
            COMPILER_WARNING_RE does not match `diagnostic`, or if no line number
            follows the file's name, as when compiler_error truncated the diagnostic.
        """
        match = next(
            (
                m
                for regex in [*COMPILER_ERROR_RES, COMPILER_WARNING_RE]
                if (m := regex.match(diagnostic))
            ),
            None,
        )
        if not match:
            return None
        line = LINE_NUMBER_RE.match(diagnostic, match.end("file"))
        return cls(match["file"], int(line["line"])) if line else None


def git_output(
    args: list[str], stdin: str = "", *, keep_carriage_returns: bool = False
) -> str | None:
    """Return the standard output of git, run in the current directory with arguments `args`.

    git neither prompts for credentials nor fetches an object that a partial clone lacks.

    Args:
        args: a list of arguments of git, such as ["rev-parse", "HEAD"].
        stdin: the text that git reads from its standard input.
        keep_carriage_returns: True if the result contains each carriage return that git
            writes.  If False, the result contains a newline in place of each pair of
            a carriage return and a newline, and in place of each other carriage return.

    Returns:
        The standard output, or None if git cannot be run, exits with a nonzero status,
        or runs longer than GIT_TIMEOUT seconds.
    """
    try:
        result = subprocess.run(
            ["git", *args],
            input=stdin.encode(),
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    output = result.stdout.decode("utf-8", errors="replace")
    if keep_carriage_returns:
        return output
    return output.replace("\r\n", "\n").replace("\r", "\n")


def git_is_ancestor(ancestor: str, descendant: str) -> bool | None:
    """Return True if commit `ancestor` is an ancestor of commit `descendant`.

    A commit is an ancestor of itself.  git runs in the current directory, as for
    git_output.

    Args:
        ancestor: a commit, such as "d3cf9464bf..." or "HEAD".
        descendant: another commit, such as "95251ff41f...".

    Returns:
        True or False, as `git merge-base --is-ancestor` exits with status 0 or 1; or None
        if git cannot be run, exits with another status (as when the repository does not
        hold a commit), runs longer than GIT_TIMEOUT seconds, or exits with status 1 in a
        shallow clone, whose history might end before the path from `descendant` back to
        `ancestor`.
    """
    try:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 1 and git_output(["rev-parse", "--is-shallow-repository"]) != (
        "false\n"
    ):
        return None
    return {0: True, 1: False}.get(result.returncode)


def tree_path(file: str, commit: str) -> str | None:
    """Return the path, in the tree of `commit`, of the file that a diagnostic names as `file`.

    This function first replaces `file` by the name that without_workspace returns, as
    "/home/runner/work/REPO/REPO/src/A.java" becomes "src/A.java".  Then it resolves
    each ".." component that follows a directory, as "mod/build/../src/A.java" becomes
    "mod/src/A.java".  If `file` is an absolute name in the CI service's workspace, then the
    only candidate is the resolved name, because `file` gives the file's exact location.
    For example, "/home/runner/work/REPO/REPO/jdk/src/A.java", in a clone within the
    workspace, is not "src/A.java".  Otherwise, the candidates are, in order:  the
    resolved name itself, if it is a
    relative name without a leading ".." component; then each suffix of the resolved name
    that starts after a "/", after the leading ".." components if any, and that has at
    least two components (a directory and a file), longest first, as
    "checkout/lib/src/A.java", "lib/src/A.java", and "src/A.java" for
    "/checkout/lib/src/A.java", and "src/A.java" for "../src/A.java".  A compiler can
    name a file by an absolute name whose prefix CI_WORKSPACE_RE does not match, as in a
    container whose working directory is the repository.  If `file` is a bare file name,
    such as "A.java", and the top-level
    directory of the tree holds no file of that name, then the candidate is the one file
    of the tree, in any directory, that has that name, as "src/A.java" is if no other
    file is named "A.java".  A test harness can name a file by its bare name, as the
    Checker Framework's tests of diagnostics do in "A.java:12: error: [assignment] ...".
    This function ignores a leading "file://" and a leading Windows drive letter, and it
    treats a backslash as "/".

    Args:
        file: the name of a source file in a compiler's diagnostic or a crash report,
            such as "src/A.java", "/checkout/src/A.java", or
            "/home/runner/work/REPO/REPO/src/A.java".
        commit: the full hash of a commit, such as "d3cf9464bf...", or of a tree.

    Returns:
        The first candidate that names a file in the tree of `commit`, in the repository
        of the current directory.  None if no candidate does, as when `file` is a bare
        file name that more than one file of the tree has, or that any file of a tree
        with a submodule has; if, before that candidate, a candidate names a file in a
        submodule of the tree, as "lib/src/A.java" does if "lib" is a submodule; if
        `file` names a file in another repository that a GitHub Actions or Azure Pipelines
        job cloned beside its own, as SIBLING_CLONE_RE determines; or if the current
        directory is not in a git repository that holds `commit`.
    """
    workspace_name = without_workspace(file)
    # normpath resolves each ".." that follows a directory, as in "mod/build/../src/A.java",
    # which names "mod/src/A.java".  A ".." remains only at the start of a relative name.
    # SIBLING_CLONE_RE requires a resolved name, because a ".." can lead into or out of
    # another repository, as "/__w/1/jdk/../s/src/A.java" names a file in "/__w/1/s".
    name = posixpath.normpath(workspace_name.removeprefix("file://").replace("\\", "/"))
    if SIBLING_CLONE_RE.match(name):
        return None
    if drive := WINDOWS_DRIVE_RE.match(name):
        name = name[drive.end() :]
    parts = [part for part in name.split("/") if part not in {"", "."}]
    # True if `name` itself is a candidate:  a relative name without a leading ".."
    # component.  A name with a leading ".." component, as "../src/A.java" from a compiler
    # that runs in a subdirectory, names a file relative to an unknown directory, as an
    # absolute name does.  git rejects a path that starts with "..", because the path is
    # outside the repository, so the candidates start after the leading ".." components.
    name_is_candidate = not name.startswith("/") and ".." not in parts
    while parts and parts[0] == "..":
        parts = parts[1:]
    # True if `file` is an absolute name in the workspace.  without_workspace can also change
    # a name that is not in the workspace, by resolving ".."; that name remains absolute.
    in_workspace = name_is_candidate and workspace_name != file
    candidates = ["/".join(parts)] if name_is_candidate and parts else []
    if not in_workspace:
        candidates += [
            "/".join(parts[i:]) for i in range(1 if name_is_candidate else 0, len(parts) - 1)
        ]
    if not candidates:
        return None
    # Each candidate, preceded by each of its directories, as "src" and then "src/A.java".
    queries = list(
        dict.fromkeys(
            "/".join(components[:end])
            for candidate in candidates
            for components in [candidate.split("/")]
            for end in range(1, len(components) + 1)
        )
    )
    output = git_output(
        ["--literal-pathspecs", "ls-tree", "-z", "--full-tree", commit, "--", *queries]
    )
    if output is None:
        return None
    # Each entry is "MODE TYPE HASH", a tab, and the path, where TYPE is "blob" for a file
    # and "commit" for a submodule, whether or not the repository holds the submodule's
    # commit.  ls-tree omits a path that is not in the tree.  `git cat-file --batch-check`
    # would not do:  older versions of git report a submodule whose commit the repository
    # does not hold as "missing", as they report a path that is not in the tree.
    kinds = {
        path: info.split(" ")[1]
        for entry in output.split("\0")
        if entry
        for info, path in [entry.split("\t", 1)]
    }
    for candidate in candidates:
        directories = candidate.split("/")[:-1]
        if any(
            kinds.get("/".join(directories[:end])) == "commit"
            for end in range(1, len(directories) + 1)
        ):
            return None
        if kinds.get(candidate) == "blob":
            return candidate
    if name_is_candidate and len(parts) == 1 and not in_workspace:
        return unique_tree_path(parts[0], commit)
    return None


def unique_tree_path(basename: str, commit: str) -> str | None:
    """Return the path of the one file named `basename` in the tree of `commit`.

    The file can be in any directory of the tree.  This function returns None if the tree
    has a submodule, because `git ls-tree` does not list the files of a submodule, so a
    file named `basename` in a submodule could be the one that `basename` names.

    Args:
        basename: a file name without a directory, such as "A.java".
        commit: the full hash of a commit, such as "d3cf9464bf...", or of a tree.

    Returns:
        The path of the file, such as "src/A.java".  None if the tree of `commit`, in the
        repository of the current directory, holds no file or more than one file named
        `basename`, if the tree has a submodule, or if the current directory is not in a
        git repository that holds `commit`.
    """
    output = git_output(["ls-tree", "-r", "-z", "--full-tree", commit])
    if output is None:
        return None
    # Each entry is "MODE TYPE HASH", a tab, and the path, where TYPE is "blob" for a file
    # and "commit" for a submodule.
    entries = [
        (info.split(" ")[1], path)
        for entry in output.split("\0")
        if entry
        for info, path in [entry.split("\t", 1)]
    ]
    if any(kind == "commit" for kind, _ in entries):
        return None
    paths = [
        path for kind, path in entries if kind == "blob" and posixpath.basename(path) == basename
    ]
    return paths[0] if len(paths) == 1 else None


def printable_path(path: str) -> str:
    r"""Return `path` with each nonprintable character replaced by an escape sequence.

    A pull request's author chooses the names of its files, and a name can contain
    characters that control the terminal.  The result is for display only; git does not
    recognize it as the name of the file.

    Args:
        path: the path of a file, such as "src/A.java".

    Returns:
        `path`, with a Python escape sequence, such as \x1b or \n, in place of each
        character that str.isprintable rejects.
    """
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in path
    )


class LineLastChange(NamedTuple):
    """The commit that last changed the line that a compiler's diagnostic or a crash report names.

    Attributes:
        commit: the full hash of the commit, such as "d3cf9464bf...".
        subject: the subject of the commit's message, such as "Fix a bug".
        line: the number of the line, such as 12.
        in_base: True if the pull request's base branch holds the commit, so that the
            pull request's own commits do not change the line; False if it does not; or
            None if it is unknown, as when the job tested no pull request.
        other_author: the name of the commit's author, such as "Jane Doe", if the commit
            is one of the pull request's own commits and that author is not the
            pull request's author, as when a reviewer pushed a commit to the pull
            request's branch; otherwise None.  The pull request's author is the author
            of its first commit, and two authors are the same if their email addresses,
            as .mailmap maps them, are equal regardless of case.
        added: True if the commit added the line, rather than changing a line that an
            earlier commit added.  A line that a pull request's own commit added, such as
            a line of a new test, often shows that the pull request, not a commit that it
            merged, caused the diagnostic.
        path: the path of the file, relative to the repository's top-level directory,
            such as "src/A.java", if the diagnostic names the file in another way, such
            as "A.java" or "/checkout/src/A.java"; otherwise None.  It is the name that
            git uses, so it can contain control characters.
    """

    commit: str
    subject: str
    line: int
    in_base: bool | None = None
    other_author: str | None = None
    added: bool = False
    path: str | None = None

    def description(self) -> str:
        """Return the description of this change, for a report of a job's failure.

        Returns:
            "commit ", the first 10 hexadecimal digits of the commit's hash, the subject
            in parentheses, " last changed line ", and the line number, as in "commit
            d3cf9464bf (Fix a bug) last changed line 12".  If added is True, then "
            added line " replaces " last changed line ", as in "commit d3cf9464bf (Add a
            test) added line 12".  If in_base is True, then ",
            which the pull request's base branch holds," follows the subject, and ", so
            the pull request does not change that line" follows the line number, as in
            "commit d3cf9464bf (Fix a bug), which the pull request's base branch holds,
            last changed line 12, so the pull request does not change that line".  If
            other_author is not None, then ", by ", other_author, " rather than by the
            pull request's author," follows the subject, as in "commit d3cf9464bf (Fix a
            bug), by Jane Doe rather than by the pull request's author, last changed line
            12".  If path is not None, then " of " and path, as printable_path returns
            it, follow the line number, as in "commit d3cf9464bf (Fix a bug) last changed
            line 12 of src/A.java".
        """
        verb = "added" if self.added else "last changed"
        line = f"line {self.line}"
        if self.path is not None:
            line += f" of {printable_path(self.path)}"
        if self.other_author is not None:
            return (
                f"commit {self.commit[:10]} ({self.subject}), by {self.other_author} rather"
                f" than by the pull request's author, {verb} {line}"
            )
        if not self.in_base:
            return f"commit {self.commit[:10]} ({self.subject}) {verb} {line}"
        return (
            f"commit {self.commit[:10]} ({self.subject}), which the pull request's base"
            f" branch holds, {verb} {line}, so the pull request does not"
            " change that line"
        )


def error_line_last_change(
    location: SourceLocation,
    commit: str,
    get_merged_base: Callable[[], str | None] | None = None,
    get_base: Callable[[], str | None] | None = None,
) -> LineLastChange | None:
    """Return the commit that last changed the line at `location`.

    The line is the one whose number is `location.line`, in the file that tree_path returns
    for `location.file`, as of `commit`.  `git log -L`, run in the top-level directory of
    the repository of the current directory, names the commit that last changed it.  Unlike
    `git blame`, `git log` does not skip the commits that the git configuration variable
    blame.ignoreRevsFile lists.

    If `get_merged_base` is not None, then the CI job built a merge of `commit` into the
    commit that `get_merged_base` returns, and the line at `location` is a line of
    that merge.  That line is the line of the same number in `commit` if the merge has
    the same file as `commit` has, as merge_keeps_file determines.  If it does not, this
    returns None.  A call of `get_merged_base` can be costly, so this calls it only if
    tree_path finds the file and the clone is not shallow.

    If `get_base` is not None, then the result's in_base is True if the commit that last
    changed the line is an ancestor of the base commit and `commit` is not, in the
    repository of the current directory, and False if git finds otherwise.  The base
    commit is the commit that `get_merged_base` returns, if `get_merged_base` is not
    None, and otherwise the commit that `get_base` returns.  This calls `get_base` only
    if `get_merged_base` is None and git names the commit that last changed the line.

    Args:
        location: the location of a job's error or crash, as
            LogExamination.failure_location returns it, such as line 12 of "src/A.java".
        commit: the full hash of the commit that the CI job that failed at `location`
            built, or of the head commit that the job merged into the commit that
            `get_merged_base` returns, such as "d3cf9464bf...".
        get_merged_base: a function of no arguments that returns the full hash of the
            commit into which the CI job merged `commit`, such as "95251ff41f...", or
            None if it cannot tell which commit; or None if the job built `commit`
            itself.
        get_base: a function of no arguments that returns the full hash of the head
            commit of the base branch of the pull request that the CI job tested, such
            as "95251ff41f...", or None if it cannot tell which commit; or None if the
            job tested no pull request.

    Returns:
        The commit that last changed the line.  Its in_base is None if `get_base` is
        None, if the base commit is None, if the repository does not hold the base
        commit, or if git fails.  Its other_author is the name of its author if its
        in_base is False, the base commit does not hold the commit that last changed
        the line, and that commit's author differs from the author of the oldest commit
        that `commit` descends from through first parents and that the base commit does
        not hold (the pull request's first commit), comparing email addresses as
        .mailmap maps them, regardless of case.  Its path is the path that tree_path
        returns, if `location.file` names the file in another way.  None if `commit` is not
        a full commit hash, if tree_path returns None, if the file has fewer lines than
        the line number, if git fails, if the clone is shallow and its
        history ends before the commit that last changed the line, so that git cannot
        name that commit, or if `get_merged_base` is not None and the clone is shallow,
        `get_merged_base` returns None, or merge_keeps_file returns False.
    """
    if not COMMIT_HASH_RE.fullmatch(commit):
        return None
    path = tree_path(location.file, commit)
    if path is None:
        return None
    repository = git_output(["rev-parse", "--show-toplevel", "--is-shallow-repository"])
    if repository is None:
        return None
    top_level, shallow = repository.splitlines()
    merged_base = None
    if get_merged_base is not None:
        if shallow != "false":
            return None
        merged_base = get_merged_base()
        if merged_base is None or not merge_keeps_file(commit, merged_base, location.file, path):
            return None
    line = location.line
    # `git log -L` resolves the file's name from the current directory.
    output = git_output(
        [
            *("-C", top_level, "log", "-1", "--no-show-signature", "--no-color"),
            *("--format=%H%x00%P%x00%aE%x00%an%x00%s", "-L", f"{line},{line}:{path}", commit),
        ]
    )
    if not output:
        return None
    # The first line holds the commit's hash, its parents' hashes, its author's email
    # address (as .mailmap maps it) and name, and its subject; the diff of the line follows.
    header, _, diff = output.partition("\n")
    hash_, parents, email, author, summary = header.split("\0", 4)
    # The commit added the line if the hunk of the line's diff replaces no line of the
    # parent, as "@@ -1006,0 +1023,1 @@" does.
    added = ADDED_LINE_HUNK_RE.search(diff) is not None
    # A commit without parents is a root commit, which did last change the line, or the
    # oldest commit of a shallow clone, which need not have.
    if not parents and shallow != "false":
        return None
    base = None
    if get_base is not None:
        # The commit into which the job merged `commit` is the base that the job tested,
        # and the clone holds it, as merge_keeps_file found.
        base = merged_base if merged_base is not None else get_base()
        if base is not None and not COMMIT_HASH_RE.fullmatch(base):
            base = None
    # If base holds `commit`, as after the pull request landed, then base holds the pull
    # request's own commits too.
    in_base = None
    if base is not None:
        in_base = git_is_ancestor(hash_, base)
        if in_base:
            holds_commit = git_is_ancestor(commit, base)
            in_base = None if holds_commit is None else not holds_commit
    other_author = None
    if in_base is False:
        # The pull request's own commits are those that `commit` descends from through
        # first parents and that base does not hold; `--first-parent` omits the commits
        # that a merge of the base branch into the pull request's branch brings in.  The
        # list is empty if base holds `commit`, as after the pull request landed.
        emails = git_output(
            [
                *("log", "--no-show-signature", "--first-parent", "--no-merges"),
                *("--reverse", "--format=%aE", f"{base}..{commit}"),
            ]
        )
        if emails and emails.split("\n", 1)[0].casefold() != email.casefold():
            other_author = author
    return LineLastChange(
        commit=hash_,
        subject=summary,
        line=line,
        in_base=in_base,
        other_author=other_author,
        added=added,
        path=None if path == location.file else path,
    )


# How many of the pull request's own commits that change the file of a job's error, latest
# first, undone_change_line examines.
UNDONE_CHANGE_COMMITS = 100


class FileChange(NamedTuple):
    """The difference between two versions of a file, as a list of hunks.

    A hunk is a group of nearby changed lines, with one unchanged line of context before
    the group and one after it.

    Attributes:
        before: for each hunk, the lines of the hunk in the old version, including the
            context, as in [["a1", "a2", "a3"]].
        after: for each hunk, the lines of the hunk in the new version, including the
            context, as in [["a1", "a2 changed", "a3"]].
        removed: the lines that only the old version contains, without context, each with
            its number of occurrences, as in Counter({"a2": 1}).
        added: the lines that only the new version contains, without context, each with
            its number of occurrences, as in Counter({"a2 changed": 1}).
    """

    before: list[list[str]]
    after: list[list[str]]
    removed: collections.Counter[str]
    added: collections.Counter[str]

    @staticmethod
    def between(top_level: str, old: str, new: str, path: str) -> FileChange | None:
        """Return the change from commit `old` to commit `new` of file `path`.

        Args:
            top_level: the top-level directory of a repository's working tree, such as
                "/home/me/repo".
            old: a commit, such as "d3cf9464bf..." or "d3cf9464bf...^".
            new: another commit, such as "95251ff41f...".
            path: the name of a file, relative to `top_level`, such as "src/A.java".

        Returns:
            The change, which has no hunks if the versions are the same; or None if git
            fails.
        """
        diff = git_output(
            [
                *("-C", top_level, "--literal-pathspecs", "diff", "--no-color"),
                *("--no-ext-diff", "-U1", old, new, "--", path),
            ],
            keep_carriage_returns=True,
        )
        if diff is None:
            return None
        change = FileChange([], [], collections.Counter(), collections.Counter())
        # str.splitlines would also split at a form feed or a carriage return within a line.
        for line in diff.removesuffix("\n").split("\n"):
            if line.startswith("@@ "):
                change.before.append([])
                change.after.append([])
            elif not change.before or line.startswith("\\"):
                # The line is in the header, such as "--- a/src/A.java", or it is
                # "\ No newline at end of file".
                continue
            elif line.startswith("-"):
                change.before[-1].append(line[1:])
                change.removed[line[1:]] += 1
            elif line.startswith("+"):
                change.after[-1].append(line[1:])
                change.added[line[1:]] += 1
            else:
                change.before[-1].append(line[1:])
                change.after[-1].append(line[1:])
        return change

    def undoes(self, earlier: FileChange) -> bool:
        """Return True if this change is the inverse of `earlier`.

        Args:
            earlier: another change to the same file.

        Returns:
            True if each hunk of this change replaces the text that the corresponding hunk
            of `earlier` produced by the text that the hunk of `earlier` replaced, including
            the context, regardless of line numbers.  False if no changed line contains a
            letter or a digit, because changes to blank lines and punctuation, such as "}",
            can be inverses by coincidence.
        """
        return (
            self.before == earlier.after
            and self.after == earlier.before
            and any(c.isalnum() for line in (*self.removed, *self.added) for c in line)
        )

    def includes(self, other: FileChange) -> bool:
        """Return True if this change removes and adds every line that `other` does.

        Args:
            other: another change to the same file.

        Returns:
            True if this change removes each line at least as many times as `other` removes
            the line, and adds each line at least as many times as `other` adds the line.
        """
        return other.removed <= self.removed and other.added <= self.added


def undone_change_line(
    error: str, commit: str, get_base: Callable[[], str | None] | None
) -> str | None:
    """Return the line that says that a commit of a pull request undid an earlier one's change.

    The commits are the pull request's own commits that change the file of `error`: those
    that `commit` descends from through first parents, that the base commit does not hold,
    and that are not merges, as `git log --first-parent --no-merges BASE..COMMIT -- FILE`
    lists them.  A later commit undid an earlier commit's change if FileChange.undoes
    returns True for the two commits' changes to the file, as when a commit reverts a fix
    of an error that a type-checker reported.  Such a fix can be on a line other than the
    error's own, as when a fix changes the type of a formal parameter to fix an error at a
    use of the parameter, so error_line_last_change does not name it.

    This disregards a later commit if `commit` does not contain all of the later commit's
    change, as when a third commit restored the fix.  This examines the
    UNDONE_CHANGE_COMMITS latest commits, and it names the latest later commit that undid a
    change, and the latest earlier commit whose change that commit undid.

    Args:
        error: a compiler's diagnostic, as compiler_error returns it, such as
            "src/A.java:12: error: cannot find symbol".
        commit: the full hash of the commit that the CI job that reported `error` built,
            or of the head commit that the job merged into its base, such as
            "d3cf9464bf...".
        get_base: a function of no arguments that returns the full hash of the commit
            into which the job merged `commit`, or else of the head commit of the base
            branch of the pull request that the job tested, such as "95251ff41f...", or
            None if it cannot tell which commit; or None if the job tested no pull
            request.  This calls it only if tree_path finds the file.

    Returns:
        "commit LATER (SUBJECT) undid the change of commit EARLIER (SUBJECT) to FILE", where
        LATER and EARLIER are the first 10 hexadecimal digits of the commits' hashes and
        FILE is the file's path, as printable_path returns it, as in
        "commit b432cc3ef3 (Widen a parameter) undid the change of commit 1738469743 (Fix
        Signature Checker errors) to src/A.java"; or None if no commit undid a change, if
        `commit` is not a full commit hash, if `error` names no file, if tree_path returns
        None, if `get_base` is None or returns None, or if git fails.
    """
    location = SourceLocation.from_diagnostic(error)
    if not COMMIT_HASH_RE.fullmatch(commit) or not location or get_base is None:
        return None
    path = tree_path(location.file, commit)
    if path is None:
        return None
    base = get_base()
    if base is None or not COMMIT_HASH_RE.fullmatch(base):
        return None
    top_level = git_output(["rev-parse", "--show-toplevel"])
    if top_level is None:
        return None
    top_level = top_level.strip()
    log = git_output(
        [
            *("-C", top_level, "--literal-pathspecs", "log", "--no-show-signature"),
            *("--first-parent", "--no-merges", "--no-color", f"-n{UNDONE_CHANGE_COMMITS}"),
            *("--format=%H%x00%s", f"{base}..{commit}", "--", path),
        ],
        keep_carriage_returns=True,
    )
    if not log:
        return None
    # The commits, latest first, each with its subject and its change to the file.
    commits: list[tuple[str, str, FileChange]] = []
    for entry in log.removesuffix("\n").split("\n"):
        hash_, _, subject = entry.partition("\0")
        change = FileChange.between(top_level, f"{hash_}^", hash_, path)
        if change is None:
            return None
        commits.append((hash_, subject, change))
    for i, (later, later_subject, later_change) in enumerate(commits):
        for earlier, earlier_subject, earlier_change in commits[i + 1 :]:
            if not later_change.undoes(earlier_change):
                continue
            change_since = FileChange.between(top_level, f"{later}^", commit, path)
            if change_since is None:
                return None
            if not change_since.includes(later_change):
                # A commit after `later` changed the lines again.
                break
            return (
                f"commit {later[:10]} ({later_subject}) undid the change of commit"
                f" {earlier[:10]} ({earlier_subject}) to {printable_path(path)}"
            )
    return None


def git_tree_contains(commit: str, text: str, pathspec: str) -> bool | None:
    """Return True if a file of `commit` that `pathspec` matches contains `text`.

    `git grep`, run in the current directory, searches the files.  Like git_output, this
    does not let git prompt for credentials or fetch an object that a partial clone lacks.

    Args:
        commit: the full hash of a commit, such as "d3cf9464bf...".
        text: the text to search for, such as "void testFoo(".
        pathspec: a git pathspec, such as ":(glob)**/ValueTest.java".

    Returns:
        True if some file contains `text`, False if no file does, or None if git cannot
        be run, runs longer than GIT_TIMEOUT seconds, or cannot read a file that it
        searches.  If git cannot read a file, it still exits with status 1, as when it
        finds no match, but it writes an error message.
    """
    try:
        result = subprocess.run(
            ["git", "grep", "-q", "-F", "-e", text, commit, "--", pathspec],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return True
    return False if result.returncode == 1 and not result.stderr else None


def readable_base(
    commit: str,
    get_merged_base: Callable[[], str | None] | None,
    get_base: Callable[[], str | None] | None,
) -> str | None:
    """Return the base commit of the pull request that a CI job tested, if git can compare it.

    A call of `get_merged_base` can be costly, so this calls it only if the clone is not
    shallow.

    Args:
        commit: the full hash of the commit that the CI job built, or of the head commit
            that the job merged into the commit that `get_merged_base` returns.
        get_merged_base: a function of no arguments that returns the full hash of the
            commit into which the CI job merged `commit`, or None if it cannot tell which
            commit; or None if the job built `commit` itself.
        get_base: a function of no arguments that returns the full hash of the head
            commit of the base branch of the pull request that the CI job tested, or None
            if it cannot tell which commit; or None if the job tested no pull request.

    Returns:
        The commit that `get_merged_base` returns, if `get_merged_base` is not None, and
        otherwise the commit that `get_base` returns.  None if that is not a full commit
        hash, if `commit` is not a full commit hash, if the clone is shallow, or if the
        repository of the current directory does not hold the base commit.
    """
    get_tested_base = get_merged_base if get_merged_base is not None else get_base
    if get_tested_base is None or not COMMIT_HASH_RE.fullmatch(commit):
        return None
    # In a shallow clone, `git log` treats each commit at the clone's boundary as a root
    # commit, whose diff adds every file, so it can name the wrong commit.
    if git_output(["rev-parse", "--is-shallow-repository"]) != "false\n":
        return None
    base = get_tested_base()
    if base is None or not COMMIT_HASH_RE.fullmatch(base):
        return None
    if git_output(["cat-file", "-e", f"{base}^{{commit}}"]) is None:
        return None
    return base


def first_own_commit_line(
    added: str, use: str, commit: str, base: str, log_args: list[str]
) -> str | None:
    """Return the line that says that a commit of a pull request added `added`.

    The commit is the oldest that `git log` lists, given `log_args`, among the pull
    request's own commits:  the commits other than merges that `commit` descends from
    through first parents and that `base` does not hold.

    Args:
        added: what the commit added, such as "ValueTest.testFoo".
        use: what no CI run of an earlier commit did with `added`, such as "ran the test".
        commit: the full hash of the commit that the CI job tested.
        base: the full hash of the pull request's base commit.
        log_args: arguments of `git log` that select the commits that added `added`, such
            as ["-S", "void testFoo("].

    Returns:
        "ADDED was added by commit HASH (SUBJECT), which the base branch does not hold",
        where HASH is the first SHORT_SHA_LENGTH characters of the commit's hash.  If the
        commit is `commit` itself, then "; the job tested that commit, so no CI run of an
        earlier commit USE" follows.  None if git fails or lists no commit.
    """
    # `--first-parent` and `--no-merges` restrict the search to the pull request's own
    # commits, as error_line_last_change does.  If the user's configuration sets log.follow
    # to true, then `git log` of one file treats a new file that resembles an existing one as
    # a copy or a rename, so `--diff-filter=A` would omit the commit that added the file.
    output = git_output(
        [
            *("-c", "log.follow=false", "log", "--no-show-signature"),
            *("--first-parent", "--no-merges", "--reverse"),
            *("--format=%H%x00%s", f"{base}..{commit}", *log_args),
        ]
    )
    if not output:
        return None
    hash_, summary = output.split("\n", 1)[0].split("\0", 1)
    untested = (
        f"; the job tested that commit, so no CI run of an earlier commit {use}"
        if hash_ == commit
        else ""
    )
    return (
        f"{added} was added by commit {hash_[:SHORT_SHA_LENGTH]} ({summary}), which the base"
        f" branch does not hold{untested}"
    )


# Matches the start of the description of a failed test, as first_test_failures returns it,
# such as "org.example.ValueTest > testFoo()" in "org.example.ValueTest > testFoo():
# java.lang.AssertionError", and captures the simple name of the test's class, such as
# "ValueTest", as "cls" and the name of the test's method, such as "testFoo", as "method".
TEST_FAILURE_METHOD_RE = re.compile(
    r"(?:[\w$]+\.)*(?P<cls>[A-Za-z_$][\w$]*) > (?P<method>[A-Za-z_$][\w$]*)(?:\(\))?(?::|$)"
)


# Matches the version of a JDK in the name of a CI job, as in "systemTest_jdk25",
# "test-java-8", or "build (JDK 21)".  Group 1 is the text before the version's number, as in
# "jdk", and group 2 is the number, as in "25".
JOB_JDK_VERSION_RE = re.compile(r"((?:jdk|java)[-_ ]?)(\d+)", re.IGNORECASE)


def other_jdks_line(job: str, succeeded: Iterable[str]) -> str | None:
    """Return the line that names the jobs of `succeeded` that are `job` for another JDK.

    Args:
        job: the name of a failed job, such as "nonSystemTest_jdk8".
        succeeded: the names of the jobs of the same build that succeeded, such as
            ["misc", "nonSystemTest_jdk25", "nonSystemTest_jdk11"].

    Returns:
        "jobs for other JDKs that succeeded: " and each name in `succeeded` that differs
        from `job` only in the numbers that JOB_JDK_VERSION_RE matches, in increasing order
        of those numbers, as in "jobs for other JDKs that succeeded: nonSystemTest_jdk11,
        nonSystemTest_jdk25"; or None if there is no such name.
    """

    def generalize_versions(name: str) -> str:
        """Return `name` with "#" in place of each number that JOB_JDK_VERSION_RE matches.

        The "#" distinguishes a name that contains a version, such as "test_jdk8", from a
        name that does not, such as "test_jdk".

        Args:
            name: the name of a job, such as "nonSystemTest_jdk8".

        Returns:
            The name with "#" in place of each number, as in "nonSystemTest_jdk#".
        """
        return JOB_JDK_VERSION_RE.sub(r"\1#", name)

    general_job = generalize_versions(job)
    others = [s for s in succeeded if s != job and generalize_versions(s) == general_job]
    if not others:
        return None
    others.sort(key=lambda name: [int(m[2]) for m in JOB_JDK_VERSION_RE.finditer(name)])
    return f"jobs for other JDKs that succeeded: {', '.join(others)}"


def test_added_line(
    test_failure: str,
    commit: str,
    get_merged_base: Callable[[], str | None] | None,
    get_base: Callable[[], str | None] | None,
) -> str | None:
    """Return the line that says which commit of a pull request added the test of `test_failure`.

    The test's method is declared, as in "void testFoo(", in a file whose name is the
    simple name of the test's class followed by ".java", as in "ValueTest.java".  The
    base commit is the commit that `get_merged_base` returns, if `get_merged_base` is not
    None, and otherwise the commit that `get_base` returns.  The pull request added the
    test if the base commit has no such declaration and `commit` has one.  The commit
    that added it is the oldest of the pull request's own commits that changes the
    number of such declarations, as `git log -S` finds, in the repository of the current
    directory.  The pull request's own commits are the commits other than merges that
    `commit` descends from through first parents and that the base commit does not
    hold.  A failed test that the pull request added fails because of the pull
    request's own commits, not because of a commit that a merge brought in from the base
    branch or from another branch.  A call of `get_merged_base` can be costly, so this
    calls it only if the clone is not shallow.

    Args:
        test_failure: the first test that failed, and its failure message, as
            LogExamination.test_failure holds them, such as "ValueTest > testFoo:
            java.lang.AssertionError".
        commit: the full hash of the commit that the CI job built, or of the head commit
            that the job merged into the commit that `get_merged_base` returns, such as
            "d3cf9464bf...".
        get_merged_base: a function of no arguments that returns the full hash of the
            commit into which the CI job merged `commit`, such as "95251ff41f...", or
            None if it cannot tell which commit; or None if the job built `commit`
            itself.
        get_base: a function of no arguments that returns the full hash of the head
            commit of the base branch of the pull request that the CI job tested, such
            as "95251ff41f...", or None if it cannot tell which commit; or None if the
            job tested no pull request.

    Returns:
        "CLASS.METHOD was added by commit HASH (SUBJECT), which the base branch does not
        hold", where CLASS is the simple name of the test's class and HASH is the first
        SHORT_SHA_LENGTH characters of the commit's hash, as in "ValueTest.testFoo was
        added by commit 28a43d2b9 (Test a misnamed class), which the base branch does
        not hold".  If the commit is `commit` itself, then "; the job tested that
        commit, so no CI run of an earlier commit ran the test" follows, because the
        test might never have passed.  The result is None if `test_failure` names no
        method, if `commit` or the base commit is not a full commit hash, if the clone
        is shallow, if the repository does not hold the base commit, if the base commit
        declares the method, if `commit` does not, if git fails, or if none of the pull
        request's own commits changes the number of declarations, as when a merge
        brought the test in.
    """
    match = TEST_FAILURE_METHOD_RE.match(test_failure)
    if match is None:
        return None
    base = readable_base(commit, get_merged_base, get_base)
    if base is None:
        return None
    declaration = f"void {match['method']}("
    pathspec = f":(glob)**/{match['cls']}.java"
    if git_tree_contains(base, declaration, pathspec) is not False:
        return None
    if git_tree_contains(commit, declaration, pathspec) is not True:
        return None
    return first_own_commit_line(
        f"{match['cls']}.{match['method']}",
        "ran the test",
        commit,
        base,
        ["-S", declaration, "--", pathspec],
    )


# Matches the way that javac's file objects print a source file, as the Checker Framework
# does in the message of a crash, such as
# "SimpleFileObject[/checkout/checker/tests/nullness/A.java]", and captures the name of the
# file as "file".
FILE_OBJECT_RE = re.compile(r"\bSimpleFileObject\[(?P<file>[^\[\]]+)\]")


def input_file_added_line(
    test_failure: str,
    commit: str,
    get_merged_base: Callable[[], str | None] | None,
    get_base: Callable[[], str | None] | None,
) -> str | None:
    """Return the line that says which commit of a pull request added a test's input file.

    One test method can process many input files, as the Checker Framework's NullnessTest
    compiles every file in checker/tests/nullness/.  So a pull request can add an input
    file that makes the test fail even if the base branch declares the test's method.  The
    input file is the first one that `test_failure` names in the way that FILE_OBJECT_RE
    matches.  The pull request added the file if the base commit, which readable_base
    returns, has no file of that path and `commit` has one.  A file that the pull request
    renamed counts as added.

    Args:
        test_failure: a test that failed, and its failure message, as
            LogExamination.test_failure holds them, such as "NullnessTest > run[...]:
            BugInCF: ... File: SimpleFileObject[/checkout/checker/tests/nullness/A.java]".
        commit: the commit that the CI job tested, as for readable_base.
        get_merged_base: a function that returns the commit into which the CI job merged
            `commit`, or None, as for readable_base.
        get_base: a function that returns the head commit of the base branch, or None, as
            for readable_base.

    Returns:
        The line that first_own_commit_line returns, as in
        "checker/tests/nullness/A.java was added by commit 28a43d2b9 (Test a crash), which
        the base branch does not hold".  None if `test_failure` names no input file, if
        tree_path finds no such file in `commit`, if readable_base returns None, if the
        base commit has the file, if git fails, or if none of the pull request's own
        commits added the file, as when a merge brought the file in.
    """
    match = FILE_OBJECT_RE.search(test_failure)
    if match is None or not COMMIT_HASH_RE.fullmatch(commit):
        return None
    path = tree_path(match["file"], commit)
    if path is None:
        return None
    base = readable_base(commit, get_merged_base, get_base)
    # `git ls-tree` prints nothing, but succeeds, if the tree has no such file.
    if base is None or git_output(["ls-tree", "--full-tree", base, "--", path]) != "":
        return None
    return first_own_commit_line(
        path, "used the file", commit, base, ["--diff-filter=A", "--", f":(top,literal){path}"]
    )


def merge_keeps_file(head: str, base: str, file: str, path: str) -> bool:
    """Return True if a merge of `head` into `base` has the same file `path` as `head` has.

    The merge is the one that `git merge-tree --write-tree` makes, in the repository of
    the current directory.  Like the merge that GitHub makes for a pull request, it
    detects renames, so it can change `path` even if `base` has no file `path`, as when
    `head` renamed a file to `path` and `base` changed that file under its old name.  If
    `head` and `base` have more than one merge base, as after criss-cross merges, git and
    GitHub can merge them in different ways, so this returns False.  This also returns
    False if tree_path resolves `file` in the merge to a path other than `path`, as it
    does if `base` added a file whose name is a longer suffix of `file`.

    Args:
        head: the full hash of a commit, such as "d3cf9464bf...".
        base: the full hash of the commit into which a merge merged `head`.
        file: the name of a source file in a compiler's diagnostic, such as
            "/checkout/src/A.java".
        path: the name to which tree_path resolves `file` in the tree of `head`, such as
            "src/A.java".

    Returns:
        True if tree_path resolves `file` to `path` in the merge and the merge has the
        same file `path` as `head` has.  False if it might not, if the merge has
        conflicts, if git is older than 2.38, which introduced `git merge-tree
        --write-tree`, or if the repository does not hold `head` or `base`.
    """
    if not COMMIT_HASH_RE.fullmatch(base):
        return False
    merge_bases = git_output(["merge-base", "--all", head, base])
    if merge_bases is None or len(merge_bases.split()) != 1:
        return False
    # `git merge-tree` exits with status 1, so git_output returns None, if the merge has
    # conflicts.  Otherwise it writes only the hash of the merge's tree.
    merged = git_output(["merge-tree", "--write-tree", head, base])
    if merged is None or tree_path(file, merged.strip()) != path:
        return False
    # `git diff --quiet` exits with status 1, so git_output returns None, if the file
    # differs.
    unchanged = git_output(["diff", "--quiet", head, merged.strip(), "--", f":(top,literal){path}"])
    return unchanged is not None


def gha_api_job_log(repo: str, job: int) -> str:
    """Return the whole log of GitHub Actions job `job`, from the GitHub API.

    A log can contain terminal escape sequences, such as the color codes that Gradle
    writes.  `gh api` refuses to print such a log unless it is passed
    --allow-escape-sequences, so this passes that option.  `gh` 2.97.0 introduced that
    option.  An older `gh` rejects the option but prints such a log without it, so if `gh`
    rejects the option, this runs `gh` again without it.  If `gh` fails for any other
    reason, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: the id of a job of a run of the repository, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".

    Returns:
        The log, each of whose lines starts with a time, such as
        "2026-12-06T06:31:06.2239290Z".
    """
    option = "--allow-escape-sequences"
    path = f"repos/{repo}/actions/jobs/{job}/logs"
    try:
        return request_util.run(["gh", "api", option, path])
    except subprocess.CalledProcessError as e:
        if f"unknown flag: {option}" not in e.stderr:
            raise
        return request_util.run(["gh", "api", path])


@functools.cache
def gha_whole_job_log(repo: str, job: int) -> str | None:
    """Return the whole log of GitHub Actions job `job`, from the GitHub API.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: the id of a job of a run of the repository, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".

    Returns:
        The log, each of whose lines starts with a time, such as
        "2026-12-06T06:31:06.2239290Z", or None if the GitHub API does not serve it.
    """
    try:
        return gha_api_job_log(repo, job)
    except request_util.REQUEST_ERRORS:
        return None


def gha_merged_base(repo: str, job: int, head: str) -> str | None:
    """Return the commit into which GitHub Actions job `job` merged commit `head`.

    A workflow run for a "pull_request" event builds the merge commit that GitHub made of
    the pull request's head and its base, which "refs/pull/N/merge" names.  The run names
    only the head commit (its "head_sha"), and the base can have changed since the run.
    actions/checkout names both commits in the log of the job's checkout step, a step
    that usually succeeds, so this reads the job's whole log from the GitHub API.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: the id of a job of a run of the repository, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".
        head: the full hash of the head commit of the job's run, such as "d3cf9464bf...".

    Returns:
        The full hash of the base commit, as in the line that GHA_CHECKOUT_MERGE_RE
        matches, or None if the GitHub API does not serve the job's log or if the log
        shows no checkout of a merge of `head`.
    """
    log = gha_whole_job_log(repo, job)
    if log is None:
        return None
    return next(
        (match["base"] for match in GHA_CHECKOUT_MERGE_RE.finditer(log) if match["head"] == head),
        None,
    )


def tested_merge_line(head: str, base: str | None) -> str | None:
    """Return the line that says that a job tested a merge of `head` into `base`.

    git runs in the repository of the current directory, as for git_is_ancestor.

    Args:
        head: the full hash of the head commit of a pull request, such as "d3cf9464bf...".
        base: the full hash of the commit into which a CI job merged `head`, such as
            "95251ff41f...", as gha_merged_base returns it, or None if it is unknown.

    Returns:
        The line, as in "the job tested a merge of 6e832058b into 44657ecb1, a base commit
        that 6e832058b does not contain", or without the text that starts at the comma if
        git cannot tell whether `head` contains `base`.  None if `base` is None or if
        `head` contains `base`, because then the merge has the same files as `head`.
    """
    if base is None:
        return None
    contained = git_is_ancestor(base, head)
    if contained:
        return None
    short_head = head[:SHORT_SHA_LENGTH]
    line = f"the job tested a merge of {short_head} into {base[:SHORT_SHA_LENGTH]}"
    if contained is None:
        return line
    return f"{line}, a base commit that {short_head} does not contain"


def gha_only_exit_status(log: str) -> bool:
    """Return True if the given log shows no failure other than a step's exit status.

    The lines that `examined_lines` omits, such as the script that GitHub Actions echoes
    before running a step, are ignored.  The log of a job that only checks the results
    of the jobs that it needs, and that exits with a nonzero status if one of them did
    not succeed, is such a log.

    Args:
        log: a log of the failed steps of a GitHub Actions job, as gha_job_log returns
            it.

    Returns:
        True if every examined line of the log is blank or is the error that GitHub
        Actions reports for a step's nonzero exit status, such as
        "##[error]Process completed with exit code 1.".
    """
    return all(
        not line.strip() or GHA_EXIT_STATUS_RE.fullmatch(line.strip())
        for line in examined_lines(log)
    )


def gha_timed_out(conclusion: str | None, log: JobLog) -> bool:
    """Return True if a GitHub Actions job ran longer than its time limit.

    GitHub reports such a job as timed out, or as cancelled with an annotation that says
    that the job reached its time limit.

    Args:
        conclusion: the conclusion of a job, such as "failure".
        log: the job's log, as gha_job_log returns it.

    Returns:
        True if `conclusion` is "timed_out", or if it is GITHUB_CANCELLED and
        JOB_TIMEOUT_RE matches `log`.
    """
    return conclusion == "timed_out" or (
        conclusion == GITHUB_CANCELLED and bool(JOB_TIMEOUT_RE.search(log.text))
    )


def gha_started_after(
    job: dict[str, Any], jobs: list[dict[str, Any]], conclusions: Collection[str]
) -> bool:
    """Return True if `job` started after the other jobs that have one of `conclusions`.

    A job of a workflow run starts after the jobs that it needs complete.  Another job
    that needs the same jobs can start at about the same time, so a job that started no
    earlier than those jobs completed is not required to have completed.

    Args:
        job: a job of an attempt of a workflow run, as for gha_jobs.
        jobs: the jobs of the attempt.
        conclusions: some conclusions of a job that did not succeed, such as
            GITHUB_FAILED.

    Returns:
        True if some other job of `jobs` has one of `conclusions` and completed no later
        than `job` started, and every other job that has one of `conclusions` either did
        so too or started no earlier than the last such job completed.
    """
    started = job.get("started_at")
    if not started:
        return False
    others = [j for j in jobs if j["id"] != job["id"] and j.get("conclusion") in conclusions]

    def completed_before(j: dict[str, Any]) -> bool:
        return bool(j.get("completed_at")) and j["completed_at"] <= started

    # The time at which the last job of `others` that completed before `job` started
    # completed, a timestamp such as "2026-11-24T23:36:11Z".
    ready = max((j["completed_at"] for j in others if completed_before(j)), default=None)
    return ready is not None and all(
        completed_before(j) or (j.get("started_at") or "") >= ready for j in others
    )


class FailedStep(NamedTuple):
    """A failed step of a CI job, and the script that the step ran.

    Attributes:
        step: the step's name, such as "Run ./gradlew build" or "Bash", or None if the
            log of the job shows no failed step, or if the job ran longer than its time
            limit and the CI service does not say which step did.
        shell: the command that runs the script, in which "{0}" stands for the file that
            holds the script, such as "/usr/bin/bash -e {0}"; or None if the step ran no
            script, as a GitHub Actions step that runs an action does, if the log does
            not show the script or how the CI service ran it, or if timed_out is True.
        script: the script, such as "./gradlew build", or None if shell is None.
        timed_out: True if the step, or its job, ran longer than its time limit.  Then
            shell and script are None, because the script would probably hang again.
        last_lines: if timed_out is True, the last nonblank lines of output, at most
            LAST_LINES_COUNT of them, of the step that the CI service stopped, such as
            ("SIGHUP received.", "Redirecting output to 'wget-log'."); they show what the
            step was doing when it hung.  None if timed_out is False or if no output of
            that step is known.
    """

    step: str | None
    shell: str | None
    script: str | None
    timed_out: bool = False
    last_lines: tuple[str, ...] | None = None


# The FailedStep of a job whose failed step, or whose script, is unknown.
UNKNOWN_STEP = FailedStep(None, None, None)
# The FailedStep of a job that ran longer than its time limit, if the CI service does not
# say which step did.
TIMED_OUT_STEP = FailedStep(None, None, None, timed_out=True)


class JobStep(NamedTuple):
    """A failed step of a CI job that did not fail transiently.

    Attributes:
        job: the job's name, such as "build".
        url: the URL of the job's web page, such as
            "https://github.com/ORG/REPO/actions/runs/123/job/456" (GitHub Actions),
            "https://dev.azure.com/ORG/PROJECT/_build/results?buildId=24267&view=logs&j=JOB"
            (Azure Pipelines, where JOB is the job's id, a UUID), or
            "https://app.circleci.com/pipelines/gh/ORG/REPO/7/workflows/WORKFLOW/jobs/230602"
            (CircleCI, where WORKFLOW is the workflow's id, a UUID).
        failed: the step.
    """

    job: str
    url: str
    failed: FailedStep


def gha_step_header_end(lines: list[str], start: int) -> int | None:
    """Return the end of the header of the GitHub Actions step that starts at `start`.

    GitHub Actions starts each step with a header:  a line such as "##[group]Run
    ./gradlew build", then the step's script, then a line such as "shell: /usr/bin/bash -e
    {0}", then the step's environment, then "##[endgroup]".  The header of a step that
    runs an action, such as "##[group]Run actions/checkout@v4", holds the action's
    inputs and environment, such as "with:" and "  fetch-depth: 1", instead of a script
    and a shell, and it is empty if the action has neither.  The continuation lines of a
    multi-line input, such as the "script" of actions/github-script, are not indented.
    A group that a step's script opens, as with "::group::Run unit tests", also starts
    with "##[group]Run ", but it holds the script's output, so it is not a header.  Such
    a group can be empty, so an empty group is a header only if its first line names an
    action, as GHA_ACTION_STEP_START_RE describes.  A group that a script opens and does
    not close, as when the script fails, ends at no "##[endgroup]":  the next one ends a
    later group, because GitHub Actions does not nest groups.

    Args:
        lines: the lines of a GitHub Actions job's log, as normalize_log returns it.
        start: the index of a line of `lines`.

    Returns:
        The index of the header's "##[endgroup]" line, or None if no step's header starts
        at line `start`.
    """
    if not GHA_STEP_START_RE.match(lines[start]):
        return None
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if GHA_SCRIPT_END_RE.match(lines[i]) or GHA_GROUP_START_RE.match(lines[i])
        ),
        None,
    )
    if end is None or not GHA_SCRIPT_END_RE.match(lines[end]):
        return None
    body = lines[start + 1 : end]
    if any(GHA_SHELL_RE.match(line) for line in body):
        return end
    if not body:
        return end if GHA_ACTION_STEP_START_RE.match(lines[start]) else None
    return end if GHA_ACTION_INPUTS_RE.match(body[0]) else None


class GhaStepSection(NamedTuple):
    """The lines of a GitHub Actions job's log that a step wrote, from its header on.

    Attributes:
        start: the index of the first line of the step's header, such as "##[group]Run
            ./gradlew build".
        header_end: the index of the header's "##[endgroup]" line, as gha_step_header_end
            returns it.
        stop: the index of the line after the section, which is the first line of the
            next step's header or the number of lines of the log.
    """

    start: int
    header_end: int
    stop: int


def gha_step_sections(lines: list[str]) -> list[GhaStepSection]:
    """Return the sections of the GitHub Actions steps whose headers are in `lines`, in order.

    Args:
        lines: the lines of a GitHub Actions job's log, as normalize_log returns it.

    Returns:
        The sections, one for each header that gha_step_header_end recognizes.
    """
    headers = [
        (start, end)
        for start in range(len(lines))
        if (end := gha_step_header_end(lines, start)) is not None
    ]
    return [
        GhaStepSection(start, end, headers[k + 1][0] if k + 1 < len(headers) else len(lines))
        for k, (start, end) in enumerate(headers)
    ]


def gha_failure_line(
    lines: list[str], section: GhaStepSection, failed_re: re.Pattern[str]
) -> int | None:
    """Return the index of the first line after the header of `section` that reports a failure.

    Args:
        lines: the lines of a GitHub Actions job's log, as normalize_log returns it.
        section: the section of a step in `lines`.
        failed_re: a regular expression that matches a line that reports that the step
            failed, such as GHA_SCRIPT_FAILED_RE.  A line that reports that the step ran
            longer than its time limit also reports a failure.

    Returns:
        The index in `lines`, or None if no line of the section reports a failure.
    """
    return next(
        (
            i
            for i in range(section.header_end, section.stop)
            if failed_re.match(lines[i]) or STEP_TIMEOUT_RE.match(lines[i])
        ),
        None,
    )


def gha_failed_step(lines: list[str], header_end: int, name: str | None) -> FailedStep:
    """Return the GitHub Actions step whose header is the start of `lines`.

    Args:
        lines: the lines of a step's log, as normalize_log returns them, starting with
            the step's header.
        header_end: the index of the header's "##[endgroup]" line, as gha_step_header_end
            returns it.
        name: the step's name, such as "Build", or None to use the header's first line
            without "##[group]", such as "Run ./gradlew build".

    Returns:
        The step, with its script if it ran one.  If a line of `lines` after the header
        reports that the step ran longer than its time limit, the step has no script and
        it timed out.
    """
    step = name or lines[0].strip().removeprefix("##[group]")
    if any(STEP_TIMEOUT_RE.match(line) for line in lines[header_end:]):
        return FailedStep(
            step, None, None, timed_out=True, last_lines=last_lines(lines[header_end + 1 :])
        )
    shell_line = next(
        (i for i in range(1, min(header_end, len(lines))) if GHA_SHELL_RE.match(lines[i])), None
    )
    if shell_line is None:
        return FailedStep(step, None, None)
    shell = GHA_SHELL_RE.match(lines[shell_line])
    assert shell is not None
    script = "\n".join(
        colored[1] if (colored := GHA_COLORED_SCRIPT_LINE_RE.fullmatch(line)) else line
        for line in lines[1:shell_line]
    )
    return FailedStep(step, shell[1].strip(), script)


def gha_failed_steps(log: str) -> list[FailedStep]:
    """Return the failed steps of the GitHub Actions job whose log is `log`, and their scripts.

    Each step's script is in its header, as gha_step_header_end describes it.  This
    procedure divides the log at the headers of the steps:  the section of a step is its
    header and the lines that follow it, up to the next header.  A line reports that a
    step failed if it is "##[error]Process completed with exit code N." or if it reports
    that the step ran longer than its time limit.

    `gh` labels each line of the log with the name of its step, and each step that `log`
    labels failed.  The lines that `log` labels with a step's name can start with the
    last lines of the step before, and end with the first lines of the step after, as
    gha_api_log_failed describes.  For each name, the failed steps are those whose
    sections hold a line that reports that a step failed.  Several steps can have the
    same name, such as a step whose failure does not fail the job, as with
    "continue-on-error: true", and a later step.  If no section holds such a line, as for
    a step that runs an action, the failed step is the one whose section holds the first
    line that starts with "##[error]".  A step that succeeded can report an error too, as
    with an "::error::" annotation.  If, between a failed step's header and the line that
    reports its failure, an empty group starts with "##[group]Run ", as
    "##[group]Run ./.github/actions/build" does, then that group might be the header of
    the failed step, a step that runs a local action without inputs, and the header
    before it the header of the step before.  Then the failed step has no script.

    If `gh` cannot find the log of each step, it prints the whole log of the job and
    labels each line "UNKNOWN STEP".  Then this procedure omits the lines of the steps
    that clean up after the job's steps, which start with "Post job cleanup." or with the
    first line of the "Complete job" step.  A step that runs a script failed if its
    section holds a line that reports that a step failed.  A step that runs an action
    failed if its section holds a line that reports that it ran longer than its time
    limit, or if its section holds a line that starts with "##[error]" and no later step
    failed.  A job runs no step after one that failed, except for a step that runs even
    then, as with "if: always()".

    Args:
        log: the log of the failed steps of a GitHub Actions job, as in the `text` of the
            GhaLog that gha_log_failed returns, in which each line starts with the job's
            name or id and the step's name, each followed by a tab.

    Returns:
        The failed steps, in the order of the log.  Each one's step is the name with which
        `gh` labels its lines, or for an "UNKNOWN STEP" its header's first line without
        "##[group]", such as "Run ./gradlew build".
    """
    # Only "\n" ends a line of `gh`'s output; a step's output can hold "\r".
    fields = [line.split("\t", 2) for line in log.split("\n") if line]
    if (
        fields
        and all(len(f) == 3 for f in fields)
        and any(f[1] != GHA_UNKNOWN_STEP_LABEL for f in fields)
    ):
        result = []
        for name, step_fields in itertools.groupby(fields, key=operator.itemgetter(1)):
            lines = normalize_log("\n".join(f[2] for f in step_fields)).splitlines()
            sections = gha_step_sections(lines)
            if not sections:
                timed_out = any(STEP_TIMEOUT_RE.match(line) for line in lines)
                result.append(
                    FailedStep(
                        name,
                        None,
                        None,
                        timed_out=timed_out,
                        last_lines=last_lines(lines) if timed_out else None,
                    )
                )
                continue
            # Each failed step's section, and the index of the line that reports its failure.
            failed = [
                (section, failure)
                for section in sections
                if (failure := gha_failure_line(lines, section, GHA_SCRIPT_FAILED_RE)) is not None
            ]
            if not failed:
                error = next(
                    (
                        i
                        for i in range(sections[0].header_end, len(lines))
                        if GHA_ERROR_RE.match(lines[i])
                    ),
                    len(lines),
                )
                failed = [(next(s for s in reversed(sections) if s.start < error), error)]
            for section, failure in failed:
                step = gha_failed_step(
                    lines[section.start : section.stop], section.header_end - section.start, name
                )
                if step.shell is not None and any(
                    GHA_STEP_START_RE.match(lines[i]) and GHA_SCRIPT_END_RE.match(lines[i + 1])
                    for i in range(section.header_end + 1, failure - 1)
                ):
                    step = FailedStep(name, None, None)
                result.append(step)
        return result
    lines = normalize_log("\n".join(f[-1] for f in fields)).splitlines()
    cleanup = next(
        (
            i
            for i, line in enumerate(lines)
            if GHA_POST_STEP_START_RE.match(line) or GHA_COMPLETE_JOB_START_RE.match(line)
        ),
        len(lines),
    )
    lines = lines[:cleanup]
    # Each step whose section reports that it failed, and True if only a line that starts
    # with "##[error]" reports it, as for a step that runs an action.
    found: list[tuple[FailedStep, bool]] = []
    for section in gha_step_sections(lines):
        step = gha_failed_step(
            lines[section.start : section.stop], section.header_end - section.start, None
        )
        if step.timed_out or (
            step.shell is not None
            and gha_failure_line(lines, section, GHA_SCRIPT_FAILED_RE) is not None
        ):
            found.append((step, False))
        elif step.shell is None and gha_failure_line(lines, section, GHA_ERROR_RE) is not None:
            found.append((step, True))
    last_failure = max((k for k, (_, errored) in enumerate(found) if not errored), default=-1)
    return [step for k, (step, errored) in enumerate(found) if not errored or k > last_failure]


def gha_timed_out_step(repo: str, job: dict[str, Any]) -> FailedStep:
    """Return TIMED_OUT_STEP, with the last lines of the step that GitHub Actions stopped.

    When a job reaches its time limit, GitHub Actions stops the step that is running, and
    the step's conclusion is "cancelled".  `gh run view --log-failed` omits such a step, so
    this reads the job's whole log from the GitHub API.  The log does not name the steps,
    so this uses the seconds in which the step started and completed.  The preceding step
    can also have written lines in the first of those seconds, so this omits the lines up
    to the last step header before the line that reports that the step was stopped.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: a job of the repository that ran longer than its time limit, as a dict parsed
            from the GitHub API's JSON, with keys such as "id" and "steps".

    Returns:
        The step.  Its last_lines is None if GitHub reports no stopped step or does not
        serve the job's log, or if the stopped step wrote no output.
    """
    stopped = next(
        (
            step
            for step in job.get("steps") or []
            if step["conclusion"] in {GITHUB_CANCELLED, "timed_out"}
            and step.get("started_at")
            and step.get("completed_at")
        ),
        None,
    )
    log = None if stopped is None else gha_whole_job_log(repo, job["id"])
    if stopped is None or log is None:
        return TIMED_OUT_STEP
    # Times such as "2026-12-06T06:31:06" sort in the order of the strings.  The first line
    # of the log starts with a byte order mark.
    start, end = stopped["started_at"][:19], stopped["completed_at"][:19]
    lines = normalize_log(
        "\n".join(line for line in log.split("\n") if start <= line.lstrip("\ufeff")[:19] <= end)
    ).splitlines()
    lines = lines[: stopped_line(lines)]
    sections = gha_step_sections(lines)
    if sections:
        lines = lines[sections[-1].header_end + 1 :]
    return TIMED_OUT_STEP._replace(last_lines=last_lines(lines))


def azure_last_lines(lines: list[str]) -> tuple[str, ...] | None:
    """Return the last lines of output of the Azure Pipelines task whose log is `lines`.

    Args:
        lines: the lines of the log of a task that ran longer than its time limit, or whose
            job did, as normalize_log returns them.

    Returns:
        The lines, as last_lines returns them.  They do not include the task's script, which
        Azure Pipelines echoes, or the command that runs the script.
    """
    script_end = next((i for i, line in enumerate(lines) if AZURE_SCRIPT_END_RE.match(line)), None)
    return last_lines(lines if script_end is None else lines[script_end + 2 :])


def azure_failed_steps(log: str) -> list[FailedStep]:
    """Return the failed tasks of the Azure Pipelines job whose log is `log`, and their scripts.

    Azure Pipelines starts the log of each task with a line such as "##[section]Starting:
    Bash".  It echoes a task's script between "Script contents:" and a line that ends with
    "Starting Command Output", and then it prints the command that runs the file that
    holds the script, such as "/usr/bin/bash /home/vsts/work/_temp/0b6f.sh".  A task that
    is not a script, or whose script bash does not run, as on Windows, has no shell in
    the result.  A task whose log reports that it ran longer than its time limit has no
    shell in the result, and it timed out.

    Args:
        log: the logs of the failed tasks of an Azure Pipelines job, as azure_job_log
            returns them.

    Returns:
        The failed tasks, in the order of the log.  Each one's step is the name of the
        task, such as "Bash", or None for a script that follows no "##[section]Starting:"
        line.  If the log shows that the job ran longer than its time limit, the result
        is [TIMED_OUT_STEP].
    """
    if JOB_TIMEOUT_RE.search(log):
        return [TIMED_OUT_STEP]
    # The name of each task, or None for the lines before the first task, and its lines.
    tasks: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in normalize_log(log).splitlines():
        if task_start := AZURE_TASK_START_RE.match(line):
            tasks.append((task_start[1].strip(), []))
        tasks[-1][1].append(line)
    result = []
    for task, lines in tasks:
        if any(STEP_TIMEOUT_RE.match(line) for line in lines):
            result.append(
                FailedStep(task, None, None, timed_out=True, last_lines=azure_last_lines(lines))
            )
            continue
        # The number of FailedSteps in the result before this task's.
        before = len(result)
        i = 0
        while i < len(lines):
            if not AZURE_SCRIPT_START_RE.match(lines[i]):
                i += 1
                continue
            end = next(
                (j for j in range(i + 1, len(lines)) if AZURE_SCRIPT_END_RE.match(lines[j])),
                len(lines),
            )
            bash = AZURE_BASH_RE.match(lines[end + 1].strip()) if end + 1 < len(lines) else None
            if bash is None:
                result.append(FailedStep(task, None, None))
            else:
                script = "\n".join(lines[i + 1 : end])
                result.append(FailedStep(task, f"{bash[1]} {{0}}", script))
            i = end + 1
        if task is not None and len(result) == before:
            result.append(FailedStep(task, None, None))
    return result


def circleci_failed_step(name: str | None, action: dict[str, Any]) -> FailedStep:
    r"""Return the CircleCI step named `name` that ran `action`, and its script.

    Args:
        name: the step's name, such as "Run tests", or None if the step has no name.
        action: an action of a step of a CircleCI job, as a dict parsed from the CircleCI
            API's JSON, with keys such as "status" and "bash_command", whose value is the
            step's script, such as "#!/bin/bash -eo pipefail\n./gradlew build".

    Returns:
        The step.  Its shell is the script's "#!" line, without "#!", followed by " {0}",
        or else CIRCLECI_DEFAULT_SHELL.  It has no script if the step ran none, as a
        "checkout" step does, or if it ran longer than its time limit.
    """
    if action.get("status") == "timedout":
        return FailedStep(name, None, None, timed_out=True)
    command = action.get("bash_command")
    if not command or action.get("status") != "failed":
        return FailedStep(name, None, None)
    first, _, rest = command.partition("\n")
    if first.startswith("#!"):
        return FailedStep(name, f"{first[2:].strip()} {{0}}", rest)
    return FailedStep(name, CIRCLECI_DEFAULT_SHELL, command)


def unfinished_text(why: str) -> str:
    """Return the line that reports that the build that `why` describes is still in progress.

    The line also gives the advice to run this command again after the build finishes.
    Even if some completed job of the build did not fail transiently, running again can
    rerun the build's other jobs.

    Args:
        why: what shows that a build has not finished, such as "its status is
            inProgress" or "job all_green is queued".

    Returns:
        The line, such as "  It has not finished (its status is inProgress), so
        rerun-failed-ci reruns none of its jobs now.  Run rerun-failed-ci again after it
        finishes, to rerun its jobs that fail transiently."
    """
    return (
        f"  It has not finished ({why}), so {PROGRAM} reruns none of its jobs now."
        f"  Run {PROGRAM} again after it finishes, to rerun its jobs that fail transiently."
    )


def gha_unfinished_jobs_text(jobs: list[dict[str, Any]]) -> str | None:
    """Return the text that names the jobs of `jobs` that have not finished.

    Args:
        jobs: the jobs of a GitHub Actions workflow run, as for gha_jobs.

    Returns:
        The text, such as "job all_green is queued" for one job, or 'jobs "a", "b", and 2
        more have not finished' for several, naming at most MAX_UNFINISHED_JOBS jobs; or
        None if every job of `jobs` has finished.  A list of several jobs quotes each
        name, because a name can contain ", ", as a matrix job's name such as
        "build (ubuntu, 17)" does.
    """
    unfinished = [j for j in jobs if j["status"] != "completed"]
    if not unfinished:
        return None
    if len(unfinished) == 1:
        job = unfinished[0]
        return f"job {job['name']} is {job['status'].replace('_', ' ')}"
    names = [f'"{j["name"]}"' for j in unfinished]
    if len(names) > MAX_UNFINISHED_JOBS:
        named = names[: MAX_UNFINISHED_JOBS - 1]
        names = [*named, f"{len(unfinished) - len(named)} more"]
    serial_comma = "," if len(names) > 2 else ""
    return f"jobs {', '.join(names[:-1])}{serial_comma} and {names[-1]} have not finished"


def rerun_label(reason: str | Cancelled, kind: str | None = None, verbose: bool = True) -> str:
    """Return the text that describes `reason`, a reason to rerun a job.

    The text is printed after the job's name and a colon.  It is `kind`, followed by a
    colon and `reason` if `verbose` is True and `reason` is not CANCELLED.

    Args:
        reason: a reason to rerun a job:  CANCELLED, or a description of why, such as
            the line of the job's log that shows a transient failure, or the failure
            annotation of a job that its run's concurrency group cancelled.
        kind: the text that describes the kind of `reason`, such as "cancelled" or
            "transient: slow runner"; or None for "cancelled" if `reason` is CANCELLED
            and "transient" otherwise.
        verbose: True if the text gives `reason` when `reason` is not CANCELLED.

    Returns:
        The text, such as "cancelled", "transient", or "transient: Connection reset".
    """
    if kind is None:
        kind = "cancelled" if reason is CANCELLED else "transient"
    return f"{kind}: {reason}" if verbose and reason is not CANCELLED else kind


def failed_or_cancelled(cancelled: bool) -> str:
    """Return the adjective that describes the jobs that a rerun reruns.

    Args:
        cancelled: True if the rerun reruns a cancelled job.

    Returns:
        "failed or cancelled" if cancelled is True, or "failed" if it is False.
    """
    return "failed or cancelled" if cancelled else "failed"


class JobRun(NamedTuple):
    """What one run of a CI job shows about why the job failed.

    Attributes:
        outcome: a description of the run's outcome, such as "transient: Connection
            reset", "not transient", "succeeded", or "log cannot be read".
        transient: the line that shows that the run failed transiently, which is a
            RunnerFailure if the CI service reports that the run's runner failed, or None
            if the run did not fail transiently or its log cannot be read.
        examined: True if the run shows whether the job fails transiently:  the run did
            not fail, this command read its log, or its failure needs no log to be
            transient, as for a CircleCI job whose status is "infrastructure_fail".
            False if the outcome is unknown, or if it says nothing about the job's code,
            as when a GitHub Actions job failed only because a job that it needs failed.
            Also False if the run failed transiently but the errors that the CI service
            reports for it cannot be read, so it is unknown whether its runner failed.
    """

    outcome: str
    transient: str | None
    examined: bool

    @classmethod
    def transiently_failed(cls, reason: str, errors_read: bool = True) -> JobRun:
        """Return the run of a job that failed transiently for `reason`.

        Args:
            reason: the line that shows that the run failed transiently, as
                transient_reason returns it.
            errors_read: False if the failure annotations of the run, which is a run of a
                GitHub Actions job, cannot be read.

        Returns:
            The run.  Its `examined` attribute is `errors_read`.
        """
        outcome = rerun_label(reason)
        if not errors_read:
            outcome += (
                "; its annotations, which would show whether its runner failed, cannot be read"
            )
        return cls(outcome, reason, examined=errors_read)

    @classmethod
    def from_log(cls, log: JobLog) -> JobRun:
        """Return the run of a failed job whose log is `log`.

        Args:
            log: the log of the failed steps of a run of a CI job.

        Returns:
            The run.
        """
        examination = examine_job_log(log)
        if examination.transient is not None:
            return cls.transiently_failed(examination.transient, errors_read=log.errors is not None)
        if log.read:
            return cls(f"not transient{examination.not_transient_suffix()}", None, examined=True)
        return cls.unexamined("log cannot be read")

    @classmethod
    def unexamined(cls, outcome: str) -> JobRun:
        """Return the run that does not show whether its job fails transiently.

        Args:
            outcome: why the run does not show it, such as "log cannot be read".

        Returns:
            The run.
        """
        return cls(outcome, None, examined=False)


def recurrence_key(line: str) -> str:
    """Return the text that identifies the transient failure that `line` shows.

    Runs of a job failed in the same way if the lines that show their transient failures
    have the same key.  The key does not depend on which pattern of TRANSIENT_PATTERNS
    matches the line, because many patterns match failures that differ, such as a
    connection that a server refused and a connection that another server reset.

    Args:
        line: a line that shows a transient failure, as transient_reason returns it,
            such as "Connection to github.com closed by remote host.".  transient_reason
            truncates the line to 200 characters, so lines that differ only past them
            have the same key.

    Returns:
        `line` with each run of digits replaced by "N", such as "Connection to github.com
        closed by remote host." for that line, or "Read timed out after N ms" for "Read
        timed out after 30000 ms".
    """
    return re.sub(r"\d+", "N", line)


def runner_failed(run: JobRun) -> bool:
    """Return True if the runner of `run` failed.

    Args:
        run: a run of a job.

    Returns:
        True if the CI service reported that the runner of `run` failed, as with "We
        stopped hearing from agent Azure Pipelines 3.", so that the reason that `run`
        failed transiently is a RunnerFailure.
    """
    return isinstance(run.transient, RunnerFailure)


def counted_runs(runs: list[JobRun]) -> list[JobRun]:
    """Return the runs of `runs` that show whether the failure of their job recurs.

    They are the runs whose `examined` attribute is True, except a run whose runner failed
    (as runner_failed determines it), because such a run says nothing about the job's code.

    Args:
        runs: some runs of a job.

    Returns:
        The runs, in the order of `runs`.
    """
    return [run for run in runs if run.examined and not runner_failed(run)]


def same_failure(runs: list[JobRun]) -> str | None:
    """Return the kind of transient failure of every counted run of `runs`, if they share it.

    Args:
        runs: some runs of a job.

    Returns:
        The recurrence_key of the line that shows the transient failure of each run that
        counted_runs returns, if it returns at least two runs and each of them failed
        transiently with the same key; otherwise None.
    """
    counted = counted_runs(runs)
    keys = {run.transient and recurrence_key(run.transient) for run in counted}
    if len(counted) < 2 or len(keys) != 1:
        return None
    return next(iter(keys))


def temporary_cause(line: str) -> str | None:
    """Return the cause of the transient failure that `line` shows, if the cause is temporary.

    A temporary cause can make several consecutive runs of a job fail in the same way, but
    it does not make every later run fail.

    Args:
        line: a line that shows a transient failure, as transient_reason returns it.

    Returns:
        A description of a server's rate limit if RATE_LIMIT_RE matches `line`; a
        description of a service outage if SERVICE_OUTAGE_RE matches `line`; a
        description of a missing snapshot if `line` says that Maven Central's snapshot
        repository holds a snapshot now, as in
        "https://central.sonatype.com/.../1.0-SNAPSHOT/maven-metadata.xml exists now.";
        otherwise None.  The latter line does not show that the repository held the
        snapshot when the job ran, because missing_artifacts_reason requests the location
        when this command examines the log.
    """
    if RATE_LIMIT_RE.search(line):
        return "a server's rate limit, which lasts only for a while"
    if SERVICE_OUTAGE_RE.search(line):
        return "a service outage, which lasts only for a while"
    if SNAPSHOT_METADATA_RE.match(line):
        return "a missing snapshot, which Maven Central's snapshot repository holds now"
    return None


def probably_recurs(runs: list[JobRun]) -> bool:
    """Return True if the transient failure of `runs` probably recurs on every run.

    Args:
        runs: some consecutive runs of a job, oldest first, of which the last is the
            latest.

    Returns:
        True if recurrence_diagnosis concludes that the failure probably recurs on every
        run and is not transient:  if same_failure returns a kind of failure, and
        temporary_cause returns None for the line that shows the failure of the latest run
        that counted_runs returns.
    """
    if same_failure(runs) is None:
        return False
    return temporary_cause(counted_runs(runs)[-1].transient or "") is None


def never_transient(runs: list[JobRun]) -> bool:
    """Return True if each counted run of `runs` failed for a reason that is not transient.

    Args:
        runs: some runs of a job.

    Returns:
        True if counted_runs returns at least two runs and the outcome of each of them
        starts with "not transient".
    """
    counted = counted_runs(runs)
    return len(counted) >= 2 and all(run.outcome.startswith("not transient") for run in counted)


def not_transient_conclusion(job: str, runs: list[JobRun]) -> str:
    """Return the conclusion about `job`, each of whose runs failed non-transiently.

    Different failures of the same code suggest that the job is flaky, but they can also be
    different symptoms of one defect.

    Args:
        job: the name of a job, such as "build"; used for diagnostics.
        runs: at least two runs of the job, the outcome of each of which starts with "not
            transient".

    Returns:
        The end of a sentence:  "so build probably needs a fix." if the outcomes of `runs`
        give a cause, such as "not transient; failed tests: ATest.testFoo", and have the
        same recurrence_key; otherwise text that says that the job might be flaky or might
        need a fix, because the outcomes give different causes or because the outcome of
        some run is only "not transient".
    """
    causes = {recurrence_key(run.outcome) for run in runs if run.outcome != "not transient"}
    if len(causes) > 1:
        reason = "the runs do not show the same failure"
    elif any(run.outcome == "not transient" for run in runs):
        reason = "the logs do not show whether the runs failed in the same way"
    else:
        return f"so {job} probably needs a fix."
    return f"but {reason}, so {job} might be flaky or might need a fix."


def recurrence_diagnosis(job: str, runs: list[JobRun], first: int, suggest: bool) -> list[str]:
    """Return the lines that say whether the failure of `job` recurs on every run.

    The lines give the outcome of each run, and then a conclusion.  The conclusion
    counts the runs that counted_runs returns.  If this procedure counts at least two
    runs and each of them failed transiently in the same way (as same_failure determines
    it), then the conclusion is that the failure probably recurs on every run and is not
    transient, unless temporary_cause returns a cause for the line that shows the failure,
    in which case the conclusion is that the failure is probably transient.  If this
    procedure counts at least two runs and each of them failed for a reason that is not
    transient, then the conclusion is the one that not_transient_conclusion returns.
    Otherwise, if this procedure counts at least two runs, then the conclusion is that the
    job is probably flaky.  Otherwise, the conclusion is that too few runs count to tell.

    Args:
        runs: some consecutive runs of a job, oldest first, of which the last is the
            latest.
        first: the number of the first run of `runs` among all the runs of the job, an
            integer such as 1 for the job's first run.
        suggest: True if, when the failure recurs, the last line should ask an AI agent
            that reads the lines to suggest a change to this command that recognizes the
            failure as not transient.
        job: the name of the job, such as "build"; used for diagnostics.

    Returns:
        The lines, each indented by two spaces or more, such as "  Runs of build:".
    """
    lines = [f"  Runs of {job}:"]
    for i, run in enumerate(runs, start=first):
        suffix = " (not counted, because the runner failed)" if runner_failed(run) else ""
        lines.append(f"    run {i}: {run.outcome}{suffix}")
    counted = counted_runs(runs)
    if same_failure(runs) is None:
        if len(counted) < 2:
            conclusion = (
                f"This command counted too few runs of {job} to tell whether its failure recurs."
            )
        elif never_transient(runs):
            conclusion = (
                f"Each of the {len(counted)} counted runs of {job} failed for a reason that is"
                f" not transient, {not_transient_conclusion(job, counted)}"
            )
        else:
            conclusion = (
                f"The runs of {job} did not all fail in the same way, so {job} is probably flaky."
            )
        lines.append(f"  {conclusion}")
        return lines
    line = counted[-1].transient or ""
    cause = temporary_cause(line)
    if cause:
        lines.append(
            f"  Each of the {len(counted)} counted runs of {job} failed in the same way, but"
            f" the failure shows {cause}, so the failure is probably transient."
        )
        return lines
    pattern = next((p for p in TRANSIENT_PATTERNS if re.search(p, line, re.IGNORECASE)), None)
    matched = f', which the pattern "{pattern}" matches' if pattern else ""
    lines.append(
        f"  Each of the {len(counted)} counted runs of {job} failed in the same"
        f" way{matched}, so the failure probably recurs on every run and is not transient."
    )
    if suggest:
        lines.append(
            "  An AI agent that reads this should suggest to the user a change to"
            " rerun-failed-ci that recognizes this failure as not transient, so that"
            " rerun-failed-ci reports such a failure at once instead of rerunning the job."
        )
    return lines


def classify(files: list[str]) -> int:
    """Print what each log file shows about the failure of its job.

    For a log that shows a transient failure, the printed line is "FILE: " and the line
    that shows it.  For a log that shows no transient failure but shows a failed
    formatting check, a failed pre-commit or prek hook, a compiler's error, a crash of the
    Checker Framework, or a failed Gradle build, the printed line is "FILE: not
    transient" followed by the suffix that LogExamination.not_transient_suffix returns,
    as in "FILE: not transient; formatting check failed: The following files had format
    violations:" or "FILE: not transient; error: src/A.java:12: error: cannot find
    symbol".  So is the line, with no suffix, for a log that shows only that Maven
    Central's snapshot repository lacks a snapshot.  Then this prints the lines of
    LogExamination.print_missing_snapshots, of LogExamination.print_lint_diff_others, and
    of LogExamination.print_test_failures, if any.
    For any other log, this prints nothing.

    Args:
        files: a list of the names of log files, in which "-" means standard input; an
            empty list means standard input.

    Returns:
        The exit status:  0 if every log shows a transient failure, and 1 otherwise.
    """
    status = 0
    for file in files or ["-"]:
        if file == "-":
            name, log = "(standard input)", sys.stdin.buffer.read()
        else:
            name = file
            try:
                log = Path(file).read_bytes()
            except OSError as e:
                sys.exit(f"{PROGRAM}: cannot read {file}: {e.strerror}")
        examination = examine_log(log.decode(errors="replace"))
        if examination.transient is not None:
            print(f"{name}: {examination.transient}")
            continue
        status = 1
        suffix = examination.not_transient_suffix()
        if suffix or examination.missing_snapshots:
            print(f"{name}: not transient{suffix}")
        examination.print_missing_snapshots()
        examination.print_lint_diff_others()
        examination.print_test_failures()
    return status


###########################################################################
### Rerunning
###


class DeferredRerun(NamedTuple):
    """A rerun that `--only-if-all-transient` makes only after every build is examined.

    Attributes:
        header: the line that names the rerun jobs' build, workflow, or workflow run,
            such as "GitHub Actions workflow run CI: https://github.com/ORG/REPO/actions/runs/123".
        what: a description of the rerun jobs, such as "the failed jobs".
        rerun: a function of no arguments that makes the rerun and prints that it did,
            or with --dry-run prints that it would, and that returns False if the rerun
            request failed (after reporting the failure) and True otherwise.
    """

    header: str
    what: str
    rerun: Callable[[], bool]


class ReportedFailure(NamedTuple):
    """A job that report_real_failure reported as not transient, and how its line read.

    Two jobs failed the same way if their attributes other than header are equal,
    ignoring the identity hash codes of Java objects.

    Attributes:
        header: the line that names the job's build, workflow, or workflow run, as
            Rerunner.header, such as "GitHub Actions workflow run CI:
            https://github.com/ORG/REPO/actions/runs/123 (commit 02722dbcd)".  Two
            builds can have the same name, as when a GitHub Actions workflow runs on
            both push and pull_request, but each build's header differs from each other
            build's, because the header includes the build's URL.
        timed_out: True if the job ran longer than its time limit.
        suffix: the text that follows "not transient" in the job's line, as
            LogExamination.not_transient_suffix returns it, but without the
            "; Gradle rejected " suffix, which rejected_dependencies represents, and
            without the "; commit " suffix, which can differ for two jobs that built the
            same commit, as when one built a merge commit; such as "; error:
            src/A.java:12: error: cannot find symbol", or "" if the job's log shows no
            other error that this command extracts.  If Gradle did not find, or rejected, a
            dependency, then suffix also lacks the text of LogExamination.gradle, which
            other_gradle_failures represents, because Gradle can name a different task in
            each job in which it does not resolve the same dependency.
        rejected_dependencies: the dependencies that Gradle rejected, as
            LogExamination.rejected_dependencies, but without the timestamp of any
            snapshot.  This is a set because Gradle can report the dependencies in a
            different order in each job.
        other_gradle_failures: the other failures that Gradle reports, as
            LogExamination.other_gradle_failures, if Gradle did not find, or rejected, a
            dependency; otherwise an empty set, because suffix describes Gradle's failure.
        test_failure: the first test that failed, as LogExamination.test_failure, or
            None if no test failed.
        other_class_failures: the first failed test of each other class, as
            LogExamination.other_class_failures.
        shows_cause: True if the job's log shows a specific cause of the failure, as
            LogExamination.shows_cause determines.
    """

    header: str
    timed_out: bool
    suffix: str
    rejected_dependencies: frozenset[RejectedDependency]
    other_gradle_failures: frozenset[str]
    test_failure: str | None
    other_class_failures: tuple[str, ...]
    shows_cause: bool

    @classmethod
    def from_examination(
        cls, header: str, timed_out: bool, examination: LogExamination
    ) -> ReportedFailure:
        """Return the failure of a job whose log `examination` describes.

        Args:
            header: the line that names the job's build, as for the attribute header.
            timed_out: True if the job ran longer than its time limit.
            examination: what the job's log shows, as examine_log returns it.

        Returns:
            The failure.
        """
        compared = examination._replace(last_change=None, rejected_dependencies=())
        unresolved = bool(examination.missing_artifacts or examination.rejected_dependencies)
        if unresolved:
            compared = compared._replace(gradle=None)
        return cls(
            header,
            timed_out,
            compared.not_transient_suffix(),
            frozenset(r.without_timestamp() for r in examination.rejected_dependencies),
            examination.other_gradle_failures if unresolved else frozenset(),
            examination.test_failure,
            examination.other_class_failures,
            examination.shows_cause(),
        )

    def build(self) -> str:
        """Return the name of the job's build: header without its URL and commit.

        Returns:
            the name of the job's build, such as "GitHub Actions workflow run CI".
        """
        return self.header.rsplit(": ", 1)[0]

    def same_failure(self, other: ReportedFailure) -> bool:
        """Return True if this and `other` failed the same way, whatever their builds.

        Args:
            other: a ReportedFailure.

        Returns:
            True if the attributes of this and `other` other than header are equal, when
            each identity hash code of a Java object, such as "@3c918156", is replaced by
            the same text.
        """
        return self.comparison_key() == other.comparison_key()

    def compared_outcome(self, log: str, *, timed_out: bool = False) -> str | None:
        """Return how another failed job, which built another commit, ended, compared to this.

        The comparison ignores line numbers, because a line of code can have a different
        line number in each commit.

        Args:
            log: the log of the failed steps of a failed job.
            timed_out: True if that job ran longer than its time limit.

        Returns:
            FAILED_THE_SAME_WAY if the two jobs failed the same way and their logs show
            a specific cause; "failed, possibly in the same way" if the two failures look
            the same but the logs show no specific cause; "failed in a different way" if
            the jobs failed differently; or None if `log` shows a transient failure.
        """
        examination = examine_log(log)
        if examination.transient is not None:
            return None
        other = ReportedFailure.from_examination("", timed_out, examination)
        if self.comparison_key(ignore_line_numbers=True) != other.comparison_key(
            ignore_line_numbers=True
        ):
            return "failed in a different way"
        return FAILED_THE_SAME_WAY if self.shows_cause else "failed, possibly in the same way"

    def comparison_key(self, *, ignore_line_numbers: bool = False) -> ReportedFailure:
        """Return this without the parts that differ between jobs that failed the same way.

        Args:
            ignore_line_numbers: True if the line numbers of two jobs that failed the same
                way can differ, as when the two jobs built different commits.

        Returns:
            a copy of this whose header is "" and in whose other attributes "@N" replaces
            each match of IDENTITY_HASH_CODE_RE and, if `ignore_line_numbers` is True, "N"
            replaces the numbers of each match of SOURCE_POSITION_RE.
        """

        def normalize(text: str) -> str:
            """Return `text` without the parts that this comparison ignores.

            Args:
                text: a text that describes a failure.

            Returns:
                `text`, with the replacements that comparison_key describes.
            """
            text = IDENTITY_HASH_CODE_RE.sub("@N", text)
            if ignore_line_numbers:
                text = SOURCE_POSITION_RE.sub(r"\g<prefix>N", text)
            return text

        return self._replace(
            header="",
            suffix=normalize(self.suffix),
            other_gradle_failures=frozenset(normalize(f) for f in self.other_gradle_failures),
            test_failure=None if self.test_failure is None else normalize(self.test_failure),
            other_class_failures=tuple(normalize(f) for f in self.other_class_failures),
        )

    def has_excerpt(self) -> bool:
        """Return True if the job's line shows more than that the job did not fail transiently.

        Returns:
            True if suffix is not "", rejected_dependencies is not empty, or test_failure is
            not None.
        """
        return bool(self.suffix or self.rejected_dependencies or self.test_failure)


# The result of a function that a Prefetcher calls.
T = TypeVar("T")


class Prefetcher:
    """Calls functions in background threads, before their results are needed.

    Each function is one that makes requests, such as gha_jobs, so that its threads spend
    their time waiting for servers.  A prefetched result serves only the first call of
    the same function with the same arguments, so that a later call makes its requests
    again and sees any change, as after a rerun.

    Attributes:
        pool: the threads, or None before the first call of submit.
        futures: a map from a function and its arguments to the future result of the
            prefetch of that call, for each prefetch that no call of call has used.
    """

    def __init__(self) -> None:
        """Create a Prefetcher that has started no thread."""
        self.pool: concurrent.futures.ThreadPoolExecutor | None = None
        self.futures: dict[
            tuple[Callable[..., Any], tuple[Hashable, ...]], concurrent.futures.Future[Any]
        ] = {}

    def submit(self, function: Callable[..., T], *args: Any) -> concurrent.futures.Future[T]:
        """Start calling the given function on args in a background thread.

        Args:
            function: a function, such as gha_jobs.
            args: the arguments of function.

        Returns:
            The future result of the call.
        """
        if self.pool is None:
            self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_REQUESTS)
        return self.pool.submit(function, *args)

    def prefetch(self, function: Callable[..., Any], *args: Hashable) -> None:
        """Start calling the given function on args, unless a prefetch of the call is unused.

        Args:
            function: a function, such as gha_jobs.
            args: the arguments of function.
        """
        key = (function, args)
        if key not in self.futures:
            self.futures[key] = self.submit(function, *args)

    def call(self, function: Callable[..., T], *args: Hashable) -> T:
        """Return the result of the given function on args.

        The result is that of an unused prefetch of the call, if there is one; otherwise,
        this calls function.  Either way, if function raises an exception, so does this.

        Args:
            function: a function, such as gha_jobs.
            args: the arguments of function.

        Returns:
            The result of function.
        """
        future = self.futures.pop((function, args), None)
        return function(*args) if future is None else future.result()

    def close(self) -> None:
        """Discard the unused prefetches, and wait until no thread is calling a function."""
        self.futures.clear()
        if self.pool is not None:
            self.pool.shutdown(cancel_futures=True)
            self.pool = None


class Rerunner:
    """Reruns the transiently failed or cancelled jobs of CI builds.

    A Rerunner represents one invocation of this command:  the command-line options,
    the builds that the invocation has examined so far, and the exit status so far.

    Attributes:
        dry_run: True if the reruns should be printed rather than made.
        max_attempts: the most times that a job can have been run before this reruns it,
            not counting a run whose runner failed (see at_attempt_limit).
        only_if_all_transient: True if, for each pull request or URL, this should rerun
            nothing unless it would rerun every failed or cancelled job that it examines
            for it.
        stop_if_not_transient: True if, for each pull request or URL, this should
            examine no job after one that did not fail transiently.  It is True only if
            only_if_all_transient is, so that the jobs that this does not examine would
            not be rerun anyway.
        status: the exit status so far:  1 if some build that is not in progress could
            not be examined or rerun, and 0 otherwise.
        reran: True if some job has been rerun.
        real_failure: True if some job that has been examined did not fail
            transiently, including one that ran longer than its time limit on a runner
            that was not slow.
        other_real_failure: True if some job that has been examined did not fail
            transiently and, as shows_same_failure determines, is not known to fail
            because of the default branch.  Unlike for real_failure, such a job can be
            one that has been run the maximum number of times and whose failure probably
            recurs on every run, or each of whose counted runs failed for a reason that is
            not transient.
        runner_failure: True if the runner of the latest run of some job that has been
            examined failed.
        other_transient_failure: True if some job that has been examined failed
            transiently though the runner of its latest run did not fail.  It does not
            reflect a job that a service outage made fail; see outage.
        examined: the keys, as for record_if_unexamined, of the builds that have been
            examined, so that a build that a pull request has several failed checks for
            is examined only once.
        header: the line that names the build, workflow, or workflow run that is being
            examined, or "" before the first one.
        build_key: `header` without its commit.  It identifies the build even if the
            commit can be read for only some of the URLs that name the build.
        commit: the SHA of the commit that the build that is being examined tested, as
            for begin, or None if the CI service does not report it or before the first
            build.
        reported_failures: for each SHA of a commit and name of a job, as in ("02722dbcd...",
            "build"), each job of that name, of a build that tested that commit, that
            report_real_failure reported, in the order in which it reported them.
        rejections: for each dependency that Gradle rejected in a job that
            report_real_failure reported, the set of such jobs, each as the build_key of
            its build and its id.  It is a set because report_real_failure can report a job
            more than once, as when one URL names the job and another names its build.
            Each key is the dependency, without the timestamp of a snapshot, and the Java
            version that it requires, as in "org.example:a:1.0, which requires Java 21".
        error_messages: for each SHA of a commit and message of a compiler's error, as
            compiler_error_message returns it, as in ("02722dbcd...", "cannot find
            symbol"), the name of each job, of a build that tested that commit, that
            report_real_failure reported and whose first error has that message.  The names
            are the keys of a dict whose values are None, in the order in which
            report_real_failure reported them.
        deferred: the reruns that only_if_all_transient defers until every build of the
            current pull request or URL is examined.
        not_all_transient: why some job, build, or check that was examined since the
            previous call to rerun_deferred is not to be rerun, such as "job a did not
            fail transiently", or None if every failed or cancelled job is to be rerun.
        pr_blocked: a function of no arguments that returns True if the pull request
            whose checks are being examined is blocked, so that its jobs are not to be
            rerun, and that prints so the first time; or None if no pull request's checks
            are being examined.  It is called only when some job would otherwise be
            rerun, or when some job is not to be rerun for another reason and some check
            or job of the pull request was cancelled, because determining whether a pull
            request is blocked can take many seconds.  The function caches its result.
        pr_blocked_quietly: a function like pr_blocked that does not print that the pull
            request is blocked, or None if pr_blocked is None.  It is called also when a
            job of the pull request was cancelled, so that omit_blocked_cancellation can
            omit the job's line.  The function caches its result, which pr_blocked uses.
        pr_base: a function of no arguments that returns the full hash of the head commit
            of the base branch of the pull request whose checks are being examined, as
            pr_base_commit returns it, or None if no pull request's checks are being
            examined.  It is called only for a compiler's diagnostic that `ci-lint-diff`
            printed, because it costs a request.  The function caches its result.
        omitted_cancelled: the number of cancelled jobs of the build that is being
            examined whose lines omit_blocked_cancellation omitted.
        omitted_started_after: the number of jobs of the build that is being examined,
            each of which failed because it started after a cancellation, whose lines
            omit_blocked_cancellation omitted.
        withheld: True if this did not rerun some job because its pull request is
            blocked.
        unexamined: True if some failed or cancelled check, build, or job could not be
            examined, as when the check is from an unsupported CI service, the log of a
            job (or of some failed task of an Azure Pipelines job) cannot be read, or a
            build failed but no job of it failed.  A job that was examined but could not
            be rerun does not make it True.
        stopped: True if stop_if_not_transient is True and some job that was examined
            since the previous call to rerun_deferred did not fail transiently, so that
            this examines no more jobs until the next call to rerun_deferred.
        prefetcher: the Prefetcher that reads the jobs and logs of builds before this
            examines them.
        failed_steps: each failed step of each job that did not fail transiently, in the
            order in which this examined the jobs; or None if this does not record
            failed steps.
        verbose: True if the line about a job to rerun gives the evidence for its
            reason, if there is any, such as the line of the job's log that shows a
            transient failure, or the failure annotation of a job that its run's
            concurrency group cancelled.
        after_outage: True if a job that failed because of a service outage should be
            rerun like any other job that failed transiently, because the outage ended.
        outage: True if some job was not rerun because of a service outage.
        outage_builds: the build_key of each build of which a service outage made some job
            fail, so that no job of the build is to be rerun, not even one that a later
            URL names.  It is always empty if after_outage is True.
        lists_commits_since: True while this examines the checks of the current
            branch's pull request, so that begin lists the commits since the commit that
            each build tested.  The current directory's HEAD is not on the branch of
            another pull request or of a build that a URL names.
    """

    def __init__(
        self,
        dry_run: bool,
        max_attempts: int,
        only_if_all_transient: bool,
        stop_if_not_transient: bool = False,
        records_failed_steps: bool = False,
        verbose: bool = False,
        after_outage: bool = False,
    ) -> None:
        """Create a Rerunner.

        Args:
            dry_run: as the attribute.
            max_attempts: as the attribute.
            only_if_all_transient: as the attribute.
            stop_if_not_transient: as the attribute, but it has effect only if
                only_if_all_transient is True.
            records_failed_steps: True if this should record failed_steps.
            verbose: as the attribute.
            after_outage: as the attribute.
        """
        self.dry_run = dry_run
        self.max_attempts = max_attempts
        self.only_if_all_transient = only_if_all_transient
        self.stop_if_not_transient = stop_if_not_transient and only_if_all_transient
        self.status = 0
        self.reran = False
        self.real_failure = False
        self.other_real_failure = False
        self.runner_failure = False
        self.other_transient_failure = False
        self.examined: set[tuple[Any, ...]] = set()
        self.header = ""
        self.build_key = ""
        self.commit: str | None = None
        self.reported_failures: dict[tuple[str, str], list[ReportedFailure]] = {}
        self.rejections: dict[str, set[tuple[str, str | int]]] = {}
        self.error_messages: dict[tuple[str, str], dict[str, None]] = {}
        self.deferred: list[DeferredRerun] = []
        self.not_all_transient: str | None = None
        self.pr_blocked: Callable[[], bool] | None = None
        self.pr_blocked_quietly: Callable[[], bool] | None = None
        self.pr_base: Callable[[], str | None] | None = None
        self.omitted_cancelled = 0
        self.omitted_started_after = 0
        self.withheld = False
        self.unexamined = False
        self.no_pr = False
        self.stopped = False
        self.prefetcher = Prefetcher()
        self.failed_steps: list[JobStep] | None = [] if records_failed_steps else None
        self.verbose = verbose
        self.after_outage = after_outage
        self.outage = False
        self.outage_builds: set[str] = set()
        self.lists_commits_since = False

    def report_rerun_reason(
        self, job: str, reason: str | Cancelled, label: str | None = None
    ) -> None:
        """Print the line that reports that job `job` is to be rerun for `reason`.

        The line is "  JOB: TEXT", where TEXT is as rerun_label returns it, as in
        "  build: transient", or, if verbose is True, "  build: transient: Connection
        reset".  If the job failed rather than being cancelled, this also sets
        runner_failure or other_transient_failure.

        Args:
            job: the name of a job, such as "build".
            reason: why the job is to be rerun, as for rerun_label.
            label: the kind of `reason`, as rerun_label's `kind`.
        """
        print(f"  {job}: {rerun_label(reason, label, self.verbose)}")
        if reason is CANCELLED or GHA_CONCURRENCY_CANCEL_RE.search(reason):
            return
        if isinstance(reason, RunnerFailure):
            self.runner_failure = True
        else:
            self.other_transient_failure = True

    def omit_blocked_cancellation(
        self, reason: str | Cancelled, started_after: bool = False
    ) -> bool:
        """Return True if this omits the line of a cancelled job of a blocked pull request.

        cancel-blocked-ci cancels the jobs of a blocked pull request, so listing each
        cancelled job of such a pull request would hide the jobs that need a fix.  This
        omits the line of every such job, including one that, say, a person or a matrix's
        fail-fast cancelled.  If this returns True, it increments omitted_cancelled or
        omitted_started_after, so that print_omitted_cancellations counts the job.  This
        omits the job's line only if `reason` is CANCELLED, not an annotation that shows
        that the run's concurrency group cancelled the job:  the job's line, which
        includes that annotation, explains the cancellation, whereas the line of
        print_omitted_cancellations attributes it to cancel-blocked-ci.

        Args:
            reason: why a job of the build that is being examined is to be rerun, as for
                rerun_label.
            started_after: True if the job failed because it started after a
                cancellation, and False if the job was cancelled.

        Returns:
            True if `reason` is CANCELLED and pr_blocked_quietly says that the pull
            request is blocked.
        """
        if (
            reason is not CANCELLED
            or self.pr_blocked_quietly is None
            or not self.pr_blocked_quietly()
        ):
            return False
        if started_after:
            self.omitted_started_after += 1
        else:
            self.omitted_cancelled += 1
        return True

    def print_omitted_cancellations(self, examined: int | None = None) -> None:
        """Print the line that summarizes the jobs whose lines omit_blocked_cancellation omitted.

        The line is, for example, "  Every failed or cancelled job (25 jobs) was cancelled
        or started after a cancellation, as when cancel-blocked-ci cancels the jobs of a
        blocked pull request.", or, if some other job was examined, "  Each of the 3 other
        failed or cancelled jobs was cancelled, as when ...".  This prints nothing if no
        line was omitted.  It sets omitted_cancelled and omitted_started_after to 0.

        Args:
            examined: the number of failed or cancelled jobs of the build that this
                examined, or None if this stopped examining the build's jobs.
        """
        cancelled, self.omitted_cancelled = self.omitted_cancelled, 0
        started_after, self.omitted_started_after = self.omitted_started_after, 0
        omitted = cancelled + started_after
        if omitted == 0:
            return
        if cancelled and started_after:
            what = "was cancelled or started after a cancellation"
        elif cancelled:
            what = "was cancelled"
        else:
            what = "started after a cancellation"
        if omitted == examined:
            jobs = (
                "The only failed or cancelled job"
                if omitted == 1
                else f"Every failed or cancelled job ({omitted} jobs)"
            )
        else:
            jobs = (
                "One other failed or cancelled job"
                if omitted == 1
                else f"Each of the {omitted} other failed or cancelled jobs"
            )
        print(
            f"  {jobs} {what}, as when cancel-blocked-ci cancels the jobs of a blocked"
            " pull request."
        )

    def begin(self, header: str, commit: str | None = None) -> None:
        """Print `header`, which names the build that is examined next, and its commit.

        If `commit` is not None, the printed line ends with the abbreviated commit, as
        in "... (commit 02722dbcd)", and if lists_commits_since is True and HEAD has
        moved on from the commit, this then prints the lines that moved_on_lines returns.

        Args:
            header: a line that names a build, workflow, or workflow run, such as
                "GitHub Actions workflow run CI: https://github.com/ORG/REPO/actions/runs/123".
            commit: the SHA of the commit that the build tested, such as
                "02722dbcdf060eabed8ae179ffdf0b1be62073c3", or None if the CI service
                does not report it.
        """
        self.build_key = header
        if commit:
            header += f" (commit {commit[:SHORT_SHA_LENGTH]})"
        print(header)
        self.header = header
        self.commit = commit
        self.omitted_cancelled = 0
        self.omitted_started_after = 0
        if commit and self.lists_commits_since:
            for line in moved_on_lines(commit):
                print(line)

    def not_rerun(self, reason: str) -> None:
        """Record that some job, build, or check is not to be rerun, for the given reason.

        Args:
            reason: an explanation of why, such as "job a did not fail transiently".
        """
        if self.not_all_transient is None:
            self.not_all_transient = reason

    def cannot_examine(self, reason: str) -> None:
        """Record that this cannot tell why some check, build, or job failed.

        This calls not_rerun and sets unexamined, because the failure might need a fix.

        Args:
            reason: an explanation of why, such as "GitHub Actions workflow run CI failed
                but no job of it failed".
        """
        self.unexamined = True
        self.not_rerun(reason)

    def report_real_failure(
        self,
        job: str,
        job_id: str | int,
        examination: LogExamination,
        timed_out: bool = False,
        commit: str | None = None,
        get_merged_base: Callable[[], str | None] | None = None,
        last_success: (
            Callable[[LineLastChange | None, OverriddenMethod | None], str | None] | None
        ) = None,
        clone_log: str | Callable[[], str | None] | None = None,
        merge_parents: Callable[[], str | None] | None = None,
        compare_default_branch: Callable[[ReportedFailure], list[str]] | None = None,
        succeeded: Iterable[str] = (),
        failed_before_merge: Callable[[ReportedFailure], str | None] | None = None,
    ) -> None:
        """Print that the given job did not fail transiently, and record it.

        The printed line is "  JOB: not transient", or "  JOB: timed out, not transient" if
        timed_out, followed by the suffix that examination.not_transient_suffix returns, as
        in "  build: not transient; formatting check failed: The following files had format
        violations:" or "  build: not transient; error: src/A.java:12: error: cannot find
        symbol".  If `commit` is not None, the suffix includes the commit that last changed
        the line that examination.failure_location returns, as error_line_last_change
        returns it for `commit`, `get_merged_base`, and pr_base.
        The line ends with the note that same_failure_note returns, if any.  The lines of
        LogExamination.print_missing_snapshots, of LogExamination.print_lint_diff_others,
        and of LogExamination.print_test_failures follow, if any; if `commit` is not None and
        test_added_line, or else input_file_added_line, returns a line for a test failure,
        `commit`, `get_merged_base`, and pr_base, that line follows the line of the test
        failure, after "    ".  If other_jdks_line returns a line for `job` and `succeeded`,
        it follows, after "    ", as in "    jobs for other JDKs that succeeded:
        nonSystemTest_jdk11, nonSystemTest_jdk25".  If `last_success` returns a line, it
        follows on another line, after "    ", as in "    last
        succeeded at commit 2b7f55687 (2 tested commits earlier; skipped or cancelled at
        the tested commit since)".  If `last_success` raises one of request_util.REQUEST_ERRORS,
        the line is instead "    cannot read the earlier runs of the branch: " and the
        failure.  If `merge_parents` returns a line, it follows, after "    ", as in "    the
        tested commit 8a51f5a23 is a merge; the job has no result at its first parent
        5045bb8e4 and succeeded at its merged parent 4a27e3efb".  If `merge_parents`
        raises one of request_util.REQUEST_ERRORS, the line is instead "    cannot read the
        runs of the merge's parents: " and the failure.  If `failed_before_merge` returns a
        line, it follows, after "    ", as in "    the job failed the same way at commit
        a502fb4dd, before merge commit 2eee482c8, so that merge likely did not cause the
        failure".  If `failed_before_merge` raises one of request_util.REQUEST_ERRORS, the
        line is instead "    cannot read the runs from before the merge: " and the failure.
        Each line that `compare_default_branch` returns follows, after "    ", as in "    on
        master, the latest systemTest_jdk25 failed the same way (commit 6acf662bd,
        2026-12-19)".  If
        `compare_default_branch` raises one of request_util.REQUEST_ERRORS, the line is
        instead "    cannot read the job's results on the default branch: " and the failure.

        If `commit` is not None and undone_change_line returns a line for
        examination.error, `commit`, and the base commit (the commit that
        `get_merged_base` returns, if `get_merged_base` is not None, and otherwise the
        commit that pr_base returns), then that line follows the lines of the test
        failures, after "    ", as in "    commit b432cc3ef3 (Widen a parameter) undid the
        change of commit 1738469743 (Fix Signature Checker errors) to src/A.java".

        If `commit` and `get_merged_base` are not None and tested_merge_line returns a line
        for `commit` and the commit that `get_merged_base` returns, then that line follows,
        after "    ", before the line that `last_success` returns.

        If `clone_log`, as normalize_log normalizes it, shows that the job cloned other
        repositories, as cloned_repositories returns them, then a line follows that
        starts with "    cloned: " and gives each repository's description, as
        ClonedRepository.description returns it, separated by ", ", as in "    cloned:
        plume-lib/plume-util at 31627429c, typetools/jdk at f5258d178".  A reader can
        then tell whether a change in a cloned repository, rather than in the code that
        the job built, made the job fail.  The line that clone_behind_line returns for
        each of those clones follows, after "    ", if there is one.  If the file of the
        location that examination.failure_location returns is in the directory of one of
        those clones, as clone_containing determines, then a line follows that starts with
        "    error is in a file of " and gives that repository's description, followed by
        ", which the job cloned", as in "    error is in a file of plume-lib/plume-util at
        31627429c, which the job cloned".  In that case, this prints neither the commit
        that last changed the error's line nor the line of undone_change_line, because the
        file is not in the repository that the job built.

        With stop_if_not_transient, this also prints the line of
        print_omitted_cancellations, if there is one, and "Examining no more jobs:  JOB did
        not fail transiently.", and it sets stopped.

        Args:
            job: the name of a job, such as "build".
            job_id: the id that the CI service gives the job, which differs from that of
                each other job of the same build, even one that has the same name.
            examination: what the job's log shows, as examine_log returns it.
            timed_out: True if the job ran longer than its time limit.
            commit: the full hash of the commit that the job built, or of the head commit
                that the job merged into the commit that `get_merged_base` returns, such as
                "d3cf9464bf...", or None if it is unknown.
            get_merged_base: a function of no arguments that returns the full hash of the
                commit into which the job merged `commit`, or None if it cannot tell
                which commit; or None if the job built `commit` itself.
            last_success: a function that returns the line that says at which earlier
                commit of the branch a job of the same name last succeeded, as
                gha_last_success_line returns it for its arguments, the commit that last
                changed the line of the error or crash (or None if it is unknown) and
                examination.overridden_method, or None for no line; or None if the CI
                service of the job is not supported.
            clone_log: a log of the job that shows the commands that it ran before it
                failed, such as its whole log or the log of its failed steps; or a
                function of no arguments that returns such a log, or None if the log
                cannot be read; or None if no such log exists.  This calls such a
                function only here, because it can read a log.
            merge_parents: a function of no arguments that returns the line that says
                how a job of the same name ended at each parent of the commit that the
                job built, if that commit is a merge, as gha_merge_parents_line returns
                it, or None for no line; or None if the CI service is not supported.
            compare_default_branch: a function that returns the lines that say how jobs
                of the same name on the repository's default branch ended, and whether
                they failed in the same way as its argument, the failure of the given
                job, as azure_default_branch_job_results returns them; or None if the CI
                service is not supported.
            succeeded: the names of the jobs of the given job's build, workflow, or workflow
                run that succeeded, such as ["misc", "nonSystemTest_jdk25"].
            failed_before_merge: a function that returns the line that says that a job of
                the same name failed in the same way as its argument, the failure of the
                given job, before the branch's latest merge, as
                gha_failed_before_merge_line returns it, or None for no line; or None if
                the CI service is not supported.
        """
        if get_merged_base is not None:
            # This procedure and several procedures that it calls can call it.
            get_merged_base = functools.cache(get_merged_base)
        log = clone_log if clone_log is None or isinstance(clone_log, str) else clone_log()
        # Normalizing the log removes its terminal escape sequences, which could otherwise
        # reach the terminal through a clone's description.
        log = normalize_log(log) if log else log
        location = examination.failure_location()
        error_clone = clone_containing(log, location.file) if log and location else None
        # An error in a clone is not in this repository, even if this repository has a file
        # to which tree_path would resolve the error's file name.
        if commit and location and not error_clone:
            examination = examination._replace(
                last_change=error_line_last_change(
                    location,
                    commit,
                    get_merged_base,
                    self.pr_base,
                )
            )
        message = examination.error_message
        if self.commit is not None and message is not None:
            self.error_messages.setdefault((self.commit, message), {})[job] = None
        suffix = examination.not_transient_suffix()
        note = self.same_failure_note(job, timed_out, examination)
        print(f"  {job}: {'timed out, ' if timed_out else ''}not transient{suffix}{note}")
        # Count the job only once for a dependency that several of its projects use, even if the
        # projects target different Java versions.  A dict, unlike a set, keeps the order of the
        # log.
        for rejection in dict.fromkeys(
            f"{r.without_timestamp().dependency}, which requires Java {r.required}"
            for r in examination.rejected_dependencies
        ):
            self.rejections.setdefault(rejection, set()).add((self.build_key, job_id))
        examination.print_missing_snapshots()
        examination.print_lint_diff_others()
        examination.print_test_failures(
            lambda failure: (
                test_added_line(failure, commit, get_merged_base, self.pr_base)
                or input_file_added_line(failure, commit, get_merged_base, self.pr_base)
                if commit
                else None
            )
        )
        other_jdks = other_jdks_line(job, succeeded)
        if other_jdks is not None:
            print(f"    {other_jdks}")
        if commit and examination.error and not error_clone:
            undone = undone_change_line(
                examination.error,
                commit,
                get_merged_base if get_merged_base is not None else self.pr_base,
            )
            if undone is not None:
                print(f"    {undone}")
        if commit and get_merged_base is not None:
            tested_merge = tested_merge_line(commit, get_merged_base())
            if tested_merge is not None:
                print(f"    {tested_merge}")
        if last_success is not None:
            try:
                line = last_success(examination.last_change, examination.overridden_method)
            except request_util.REQUEST_ERRORS as e:
                line = f"cannot read the earlier runs of the branch: {request_util.failure(e)}"
            if line is not None:
                print(f"    {line}")
        if merge_parents is not None:
            try:
                line = merge_parents()
            except request_util.REQUEST_ERRORS as e:
                line = f"cannot read the runs of the merge's parents: {request_util.failure(e)}"
            if line is not None:
                print(f"    {line}")
        failure = ReportedFailure.from_examination(self.header, timed_out, examination)
        if failed_before_merge is not None:
            try:
                line = failed_before_merge(failure)
            except request_util.REQUEST_ERRORS as e:
                line = f"cannot read the runs from before the merge: {request_util.failure(e)}"
            if line is not None:
                print(f"    {line}")
        fails_on_default_branch = False
        if compare_default_branch is not None:
            try:
                lines = compare_default_branch(failure)
            except request_util.REQUEST_ERRORS as e:
                error = request_util.failure(e)
                lines = [f"cannot read the job's results on the default branch: {error}"]
            for line in lines:
                print(f"    {line}")
            fails_on_default_branch = shows_same_failure(lines, job)
        if not fails_on_default_branch:
            self.other_real_failure = True
        cloned = cloned_repositories(log) if log else []
        if cloned:
            print(f"    cloned: {', '.join(clone.description() for clone in cloned)}")
            for clone in cloned:
                try:
                    line = clone_behind_line(clone)
                except request_util.REQUEST_ERRORS as e:
                    line = (
                        f"cannot compare {clone.description()} with its upstream repository:"
                        f" {request_util.failure(e)}"
                    )
                if line is not None:
                    print(f"    {line}")
            if error_clone:
                print(
                    f"    error is in a file of {error_clone.description()}, which the job cloned"
                )
        self.not_rerun(f"job {job} {'timed out' if timed_out else 'did not fail transiently'}")
        self.real_failure = True
        if self.stop_if_not_transient:
            self.print_omitted_cancellations()
            print(f"Examining no more jobs:  {job} did not fail transiently.")
            self.stopped = True

    def same_failure_note(self, job: str, timed_out: bool, examination: LogExamination) -> str:
        """Return the note about an earlier job like `job`, and record `job` in reported_failures.

        The earlier job is the first job in reported_failures that has the same name as
        `job`, that is of another build that tested the same commit as `job`'s build,
        and that failed the same way, as ReportedFailure.same_failure determines.

        Args:
            job: the name of a job of the build that is being examined, such as
                "build", which did not fail transiently.
            timed_out: True if the job ran longer than its time limit.
            examination: what the job's log shows, as examine_log returns it.

        Returns:
            "; same failure as JOB in BUILD", as in "; same failure as build in GitHub
            Actions workflow run CI", if the earlier job's line shows more than that it
            did not fail transiently; otherwise "; JOB in BUILD also failed, possibly in
            the same way"; or "" if there is no such earlier job, or if commit is None.
            BUILD is the name of the earlier job's build, as ReportedFailure.build
            returns it, followed by ": " and the build's URL if `job`'s build has the
            same name.
        """
        if self.commit is None:
            return ""
        failure = ReportedFailure.from_examination(self.header, timed_out, examination)
        earlier = self.reported_failures.setdefault((self.commit, job), [])
        same = next(
            (e for e in earlier if e.header != failure.header and e.same_failure(failure)),
            None,
        )
        earlier.append(failure)
        if same is None:
            return ""
        build = same.build()
        if build == failure.build():
            # The header without its commit.
            build = same.header.rsplit(" (commit ", 1)[0]
        if same.has_excerpt():
            return f"; same failure as {job} in {build}"
        return f"; {job} in {build} also failed, possibly in the same way"

    def print_shared_error_messages(self) -> None:
        """Print a line for each message of error_messages that two or more jobs reported.

        The line names the jobs, as in "These jobs report the same error message, possibly for
        the same reason: daikon_part2_jdk25, plume_lib_jdk25; error: [value:assignment]
        incompatible types in assignment."  It truncates the message to 200 characters.  A
        message that starts with a list of checker names counts as the first of its
        one_checker_messages that is also in error_messages for the same commit, if any.
        """
        # Like error_messages, but without each message that counts as another one.
        shared: dict[tuple[str, str], dict[str, None]] = {}
        for (commit, message), jobs in self.error_messages.items():
            one_checker_keys = ((commit, m) for m in one_checker_messages(message))
            key = next((k for k in one_checker_keys if k in self.error_messages), (commit, message))
            shared.setdefault(key, {}).update(jobs)
        for (_, message), jobs in shared.items():
            if len(jobs) > 1:
                print(
                    "These jobs report the same error message, possibly for the same reason:"
                    f" {', '.join(jobs)}; error: {message[:200]}"
                )

    def record_failed_steps(
        self, job: str, url: str, steps: Callable[[], list[FailedStep]]
    ) -> None:
        """Record the failed steps of job `job`, which did not fail transiently.

        This does nothing if failed_steps is None.  If `steps` returns no step, or if it
        raises one of request_util.REQUEST_ERRORS, this records UNKNOWN_STEP.

        Args:
            job: the name of a job, such as "build".
            url: the URL of the job's web page, as for JobStep.
            steps: a function of no arguments that returns the job's failed steps.  This
                calls it only if failed_steps is not None, because it can read a log or
                ask the CI service.
        """
        if self.failed_steps is None:
            return
        try:
            found = steps()
        except request_util.REQUEST_ERRORS:
            found = []
        self.failed_steps.extend(JobStep(job, url, step) for step in found or [UNKNOWN_STEP])

    def report_outage(self, job: str, reason: str | Cancelled) -> bool:
        """Report `job` as not to be rerun if a service outage made it fail.

        If SERVICE_OUTAGE_RE matches `reason` and after_outage is False, then this prints
        "  JOB: transient, service outage: MESSAGE", where MESSAGE is the text that
        SERVICE_OUTAGE_RE matches, calls not_rerun, sets outage, and adds the build that is
        being examined to outage_builds.
        Otherwise, this does nothing.

        Args:
            job: the name of a job, such as "build".
            reason: why the job would otherwise be rerun, as for rerun_label.

        Returns:
            True if this reported the job.
        """
        if self.after_outage or not isinstance(reason, str):
            return False
        match = SERVICE_OUTAGE_RE.search(reason)
        if match is None:
            return False
        print(f"  {job}: transient, service outage: {match[0]}")
        self.not_rerun(f"a service outage made job {job} fail")
        self.outage = True
        self.outage_builds.add(self.build_key)
        return True

    def withhold_for_outage(self) -> bool:
        """Return True if no job of the examined build is to be rerun because of an outage.

        If outage_builds contains the build, this prints that no job of the build is rerun,
        and how to rerun the jobs after the outage ends.

        Returns:
            True if outage_builds contains the build that is being examined.
        """
        if self.build_key not in self.outage_builds:
            return False
        print(
            "  Not rerunning any job:  a service outage made some job fail.  After the"
            f" outage ends, use `{PROGRAM} --after-outage`."
        )
        return True

    def at_attempt_limit(self, attempts: int, runs: Callable[[], list[list[JobRun]]]) -> bool:
        """Return True if a job, stage, or workflow has been run the maximum number of times.

        It has if, for some job of `runs`, max_attempts of the runs had a runner that did
        not fail (as runner_failed determines it), or if it has been run
        RUNNER_FAILURE_LIMIT_MULTIPLE times max_attempts times.

        Args:
            attempts: how many times a job, stage, or workflow has been run.
            runs: a function that returns, for each failed or cancelled job among them,
                the job's runs, or an empty list if no run of the job is known to have a
                runner that failed.  This calls the function only if the result depends
                on it, because the function can read the log of each run.

        Returns:
            True if the job, stage, or workflow is not to be run again.
        """
        if attempts < self.max_attempts:
            return False
        if attempts >= RUNNER_FAILURE_LIMIT_MULTIPLE * self.max_attempts:
            return True
        return any(
            attempts - sum(runner_failed(run) for run in job_runs) >= self.max_attempts
            for job_runs in runs()
        )

    def report_recurrence(self, job: str, runs: list[JobRun]) -> None:
        """Print whether the failure of job `job`, run the maximum number of times, recurs.

        If the failure probably recurs on every run, or if each counted run failed for a
        reason that is not transient (as never_transient determines it), this also sets
        other_real_failure, because nothing compares those failures with the job's results
        on the default branch.

        Args:
            job: the name of a job, such as "build".
            runs: every run of the job, oldest first, of which the last is the latest.
        """
        print("\n".join(recurrence_diagnosis(job, runs, first=1, suggest=True)))
        if probably_recurs(runs) or never_transient(runs):
            self.other_real_failure = True

    def recurs(self, job: str, earlier: list[JobRun], reason: str, attempts: int) -> bool:
        """Report `job` as not transient if its previous run failed as its latest run did.

        If the previous run and the latest run of the job failed transiently in the same
        way, as same_failure determines it, and temporary_cause returns None for `reason`,
        then this prints "  JOB: not transient; its last two runs failed in the same way"
        and the lines of recurrence_diagnosis for the two runs, and it records the job as
        one that did not fail transiently, as report_real_failure does.

        Args:
            job: the name of a job, such as "build".
            earlier: the earlier runs of the job, oldest first.  Only the last of them is
                examined.
            reason: the line that shows that the latest run of the job failed
                transiently, as transient_reason returns it.
            attempts: how many times the job has been run, including its latest run.

        Returns:
            True if the previous run failed in the same way as the latest run, and
            temporary_cause returns None for `reason`.
        """
        runs = [*earlier[-1:], JobRun.transiently_failed(reason)]
        if not probably_recurs(runs):
            return False
        print(f"  {job}: not transient; its last two runs failed in the same way")
        first = attempts - len(runs) + 1
        print("\n".join(recurrence_diagnosis(job, runs, first=first, suggest=False)))
        self.not_rerun(f"job {job} failed in the same way in its last two runs")
        self.real_failure = True
        self.other_real_failure = True
        if self.stop_if_not_transient:
            self.print_omitted_cancellations()
            print(f"Examining no more jobs:  {job} did not fail transiently.")
            self.stopped = True
        return True

    def warn(self, message: str, in_progress: bool = False) -> None:
        """Print the given warning and, unless in_progress, make the exit status a failure.

        This also calls cannot_examine, because the warning means that some build or job
        could not be examined.  For a warning that some job was not rerun, call
        warn_not_rerun instead.

        Args:
            message: a warning, without the name of this program.
            in_progress: True if the warning is about a build that is still in progress.
                Such a warning is not a failure, because nothing of the build can be
                rerun until it finishes, and a later invocation examines it again.
        """
        print(f"{PROGRAM}: {message}", file=sys.stderr)
        if not in_progress:
            self.status = 1
        self.cannot_examine("some build or job could not be examined")

    def warn_not_rerun(self, message: str) -> None:
        """Print the given warning that some job was not rerun, and set status to 1.

        Unlike warn, this does not set unexamined, because a caller calls this only after
        it examines the job.  So, for example, the exit status can be 9 even if the CI
        service refuses a request to rerun a job whose runner failed.

        Args:
            message: a warning, without the name of this program.
        """
        print(f"{PROGRAM}: {message}", file=sys.stderr)
        self.status = 1

    def record_if_unexamined(self, key: tuple[Any, ...]) -> bool:
        """Record that the build with the given key is examined, unless it already was.

        Args:
            key: a build's key, a tuple of the CI service and the build's ids, such as
                ("gha", "ORG/REPO", 123).

        Returns:
            True if the build had not been examined, so that this recorded it.
        """
        if key in self.examined:
            return False
        self.examined.add(key)
        return True

    def rerun(
        self,
        what: str,
        rerunning: Callable[[], str | None],
        failed: Callable[[Exception], None],
        then: Callable[[], None] | None = None,
    ) -> None:
        """Rerun the given jobs and print that it did, or with --dry-run print that it would.

        If pr_blocked says that the pull request is blocked, this reruns nothing and prints
        that it does not.  With --only-if-all-transient, this instead defers the rerun, or
        the printing, until rerun_deferred is called, which does the same.  If rerunning
        raises a request error (one of request_util.REQUEST_ERRORS), this passes it to
        failed; if rerunning raises any other exception, this, or rerun_deferred, raises it
        too.

        Args:
            what: a description of some jobs, such as "the failed jobs".
            rerunning: a function of no arguments that reruns the jobs, and that returns
                the URL of the rerun jobs, or None if it does not know it.
            failed: a function that reports a request error that rerunning raised.
            then: a function of no arguments that is called after rerunning succeeds,
                or None.
        """

        def act() -> bool:
            if self.dry_run:
                print(f"  Would rerun {what}.")
                return True
            try:
                url = rerunning()
            except request_util.REQUEST_ERRORS as e:
                failed(e)
                return False
            self.reran = True
            print(f"  Reran {what}: {url}" if url else f"  Reran {what}.")
            if then is not None:
                then()
            return True

        if self.only_if_all_transient:
            self.deferred.append(DeferredRerun(self.header, what, act))
        elif not self.withhold(what):
            act()

    def withhold(self, what: str) -> bool:
        """Return True if `what` is not to be rerun because the pull request is blocked.

        If the pull request is blocked, this prints that it does not rerun `what`, and it
        sets withheld.

        Args:
            what: a description of some jobs, such as "the failed jobs".

        Returns:
            True if pr_blocked says that the pull request is blocked.
        """
        if self.pr_blocked is None or not self.pr_blocked():
            return False
        print(f"  Not rerunning {what}:  the pull request is blocked.")
        self.withheld = True
        return True

    def print_shared_rejections(self) -> None:
        """Print a line for each dependency that Gradle rejected in at least 2 jobs.

        An example of a line is "In 18 jobs, Gradle rejected org.example:a:1.0, which requires
        Java 21".
        """
        for rejection, jobs in self.rejections.items():
            if len(jobs) > 1:
                print(f"In {len(jobs)} jobs, Gradle rejected {rejection}")

    def rerun_deferred(self) -> None:
        """Make the reruns that rerun deferred, unless some job is not to be rerun.

        A job is not to be rerun if not_rerun or warn was called since the previous
        call to this.  If a rerun request fails, this makes no further reruns.  This
        discards the deferred reruns and the reason that a job is not to be rerun, and it
        sets stopped to False and pr_blocked, pr_blocked_quietly, and pr_base to None, so
        that the next call considers only the builds that are examined after this one.  If
        pr_blocked says that the pull request is blocked, this makes no rerun, and prints
        so for each deferred rerun.
        """
        deferred, self.deferred = self.deferred, []
        reason, self.not_all_transient = self.not_all_transient, None
        self.stopped = False
        pr_blocked, self.pr_blocked = self.pr_blocked, None
        self.pr_blocked_quietly = None
        self.pr_base = None
        if not deferred:
            return
        if reason is not None:
            print(f"Rerunning no job:  {reason}.")
            return
        if pr_blocked is not None and pr_blocked():
            for deferred_rerun in deferred:
                print(deferred_rerun.header)
                print(f"  Not rerunning {deferred_rerun.what}:  the pull request is blocked.")
            self.withheld = True
            return
        for deferred_rerun in deferred:
            print(deferred_rerun.header)
            if not deferred_rerun.rerun():
                print("Rerunning no other job:  a rerun request failed.")
                break

    ###########################################################################
    ### Azure Pipelines
    ###

    def azure_rerun_failed(self, org: str, project: str, build: int) -> None:
        """Rerun the transiently failed or cancelled jobs of the given Azure Pipelines build.

        Args:
            org: an Azure DevOps organization.
            project: a project of the organization.
            build: the id of a build of the project, an integer such as 24267 in
                ".../_build/results?buildId=24267" (not its build number, such as
                "20261031.1").
        """
        build_url = f"https://dev.azure.com/{org}/{project}/_build/results?buildId={build}"
        api = ci_build.azure_api(org, project, build)
        try:
            build_json = ci_build.azure_get(f"{api}?api-version=7.1")
        except request_util.REQUEST_ERRORS as e:
            self.warn(f"cannot read Azure Pipelines build {build_url}: {request_util.failure(e)}")
            return
        build_name = build_json["definition"]["name"]
        # For a pull request, sourceVersion is the merge commit that the build tested,
        # which is not on the pull request's branch.
        commit = (build_json.get("triggerInfo") or {}).get("pr.sourceSha") or build_json.get(
            "sourceVersion"
        )
        self.begin(f"Azure Pipelines build {build_name}: {build_url}", commit)
        # A build that is in progress is not rerun, because its jobs that have not
        # completed might fail too, but its completed jobs are examined.
        in_progress = build_json["status"] != "completed"
        if in_progress:
            print(unfinished_text(f"its status is {build_json['status']}"))
            self.not_rerun(f"Azure Pipelines build {build_name} is still in progress")
        elif build_json["result"] not in {"failed", AZURE_CANCELLED}:
            print(f"  Its result is {build_json['result']}.")
            if build_json["result"] not in AZURE_BUILD_NOT_FAILED:
                self.cannot_examine(
                    f"Azure Pipelines build {build_name} has result {build_json['result']}"
                )
            return

        try:
            # The timeline of a build that has not started is empty.
            timeline = ci_build.azure_get(f"{api}/timeline?api-version=7.1") or {}
            records = timeline.get("records") or []
        except request_util.REQUEST_ERRORS as e:
            self.warn(
                f"cannot read the timeline of Azure Pipelines build {build_url}:"
                f" {request_util.failure(e)}",
                in_progress=in_progress,
            )
            return

        # For each stage that has a failed or cancelled job:  whether each of its failed
        # jobs failed transiently, could not be read, or did not fail transiently, and
        # whether it has a cancelled job.
        stage_results: dict[str, set[str]] = {}
        stage_attempts: dict[str, int] = {}
        # The stage and the record of each cancelled job to rerun.
        cancelled_jobs: list[tuple[str, dict[str, Any]]] = []
        # For each stage, the record of each job of it that failed transiently, and the
        # line that shows it.
        transient_jobs: dict[str, list[tuple[dict[str, Any], str]]] = {}

        def all_runs(job: dict[str, Any], reason: str) -> list[JobRun]:
            """Return every run of `job`, oldest first.

            Args:
                job: the record of a job of the build that failed transiently.
                reason: the line that shows that it did, as transient_reason returns it.

            Returns:
                The runs, of which the last is the latest.
            """
            earlier = azure_earlier_runs(api, job, latest_only=False)
            return [*earlier, JobRun.transiently_failed(reason)]

        def stage_at_limit(name: str) -> bool:
            """Return True if stage `name` has been run the maximum number of times.

            Args:
                name: the identifier of a stage of the build that has a failed or
                    cancelled job, every one of which has been examined.

            Returns:
                True if stage `name` is not to be run again.
            """
            return self.at_attempt_limit(
                stage_attempts[name],
                lambda: [
                    *itertools.starmap(all_runs, transient_jobs.get(name, [])),
                    # A cancelled job that has a failed task can be in transient_jobs too.
                    *(
                        []
                        for stage, job in cancelled_jobs
                        if stage == name
                        and all(job["id"] != j["id"] for j, _ in transient_jobs.get(name, []))
                    ),
                ],
            )

        by_id = {r["id"]: r for r in records}
        failed_jobs = [
            r
            for r in records
            if r["type"] == "Job" and r["result"] in {*AZURE_FAILED, AZURE_CANCELLED}
        ]
        # The future log of each job, read in parallel with the other jobs' logs.
        logs = {
            job["id"]: self.prefetcher.submit(azure_job_log, api, job, records)
            for job in failed_jobs
        }
        for job in failed_jobs:
            stage = azure_stage(job, by_id)
            name = stage.get("identifier") or ""
            attempts = stage.get("attempt") or job.get("attempt") or 1
            stage_attempts[name] = max(stage_attempts.get(name, 0), attempts)
            log = logs[job["id"]].result()
            reason: str | Cancelled | None
            # What the job's log shows, or an empty examination if this does not examine
            # the log.
            examination = LogExamination(None, None, None, None)
            if not azure_job_failed(job, records, log):
                # A cancelled job's log need not be readable.
                reason = CANCELLED
            else:
                # A job that ran longer than its time limit, or that has a failed task, is
                # examined like a failed one, because the hang or the task's failure is
                # usually a problem with the code.
                examination = examine_job_log(log)
                reason = examination.transient
            if reason is not None and self.report_outage(job["name"], reason):
                if not log.read:
                    # The log of another failed task might show a failure that needs a fix.
                    self.warn(
                        f"cannot read the whole log of Azure Pipelines job {job['name']}"
                        f" ({job['id']})",
                        in_progress=in_progress,
                    )
                result = "outage"
            elif (
                isinstance(reason, str)
                and attempts >= 2
                and not self.at_attempt_limit(
                    attempts, functools.partial(lambda j, r: [all_runs(j, r)], job, reason)
                )
                and self.recurs(
                    job["name"],
                    azure_earlier_runs(api, job, latest_only=True),
                    reason,
                    attempts,
                )
            ):
                self.record_failed_steps(
                    job["name"],
                    f"{build_url}&view=logs&j={job['id']}",
                    functools.partial(azure_job_failed_steps, api, job, records, log.text),
                )
                if self.stopped:
                    return
                result = "not transient"
            elif reason is not None:
                if not self.omit_blocked_cancellation(reason):
                    self.report_rerun_reason(job["name"], reason)
                result = "cancelled" if reason is CANCELLED else "transient"
                if job["result"] == AZURE_CANCELLED:
                    cancelled_jobs.append((name, job))
                if isinstance(reason, str):
                    transient_jobs.setdefault(name, []).append((job, reason))
                    if not log.read:
                        # The log of another failed task might show a failure that needs a
                        # fix.
                        self.unexamined = True
            elif log.read:
                # The commit that the build built, which for a build of a pull request is a
                # merge of the pull request's head into its base.
                commit = build_json.get("sourceVersion")
                self.report_real_failure(
                    job["name"],
                    job["id"],
                    examination,
                    timed_out=azure_timed_out(job, log),
                    commit=commit,
                    clone_log=log.text,
                    compare_default_branch=functools.partial(
                        azure_default_branch_job_results,
                        ci_build.azure_api(org, project),
                        build_json,
                        job["name"],
                    ),
                    succeeded=[
                        r["name"]
                        for r in records
                        if r["type"] == "Job" and r["result"] in AZURE_SUCCEEDED
                    ],
                )
                self.record_failed_steps(
                    job["name"],
                    f"{build_url}&view=logs&j={job['id']}",
                    functools.partial(azure_job_failed_steps, api, job, records, log.text),
                )
                if self.stopped:
                    return
                result = "not transient"
            else:
                self.warn(
                    f"cannot read the log of Azure Pipelines job {job['name']} ({job['id']})",
                    in_progress=in_progress,
                )
                result = "unreadable"
            stage_results.setdefault(name, set()).add(result)
        self.print_omitted_cancellations(len(failed_jobs))
        # This precedes the returns below, because a failure that recurs affects the exit
        # status even if another reason prevents a rerun.
        for name, stage_jobs in transient_jobs.items():
            if stage_at_limit(name):
                for job, reason in stage_jobs:
                    runs = all_runs(job, reason)
                    # If the job has no earlier run, nothing shows whether its failure recurs.
                    if len(runs) > 1:
                        self.report_recurrence(job["name"], runs)
        if not stage_results:
            print("  It has no failed or cancelled job.")
            if not in_progress and build_json["result"] == "failed":
                self.cannot_examine(
                    f"Azure Pipelines build {build_name} failed but no job of it failed"
                )
            return
        if in_progress or self.withhold_for_outage():
            return

        # The results of the failed or cancelled jobs whose stage can be rerun.
        rerunnable = {"transient", "cancelled"}
        if any("not transient" in results for results in stage_results.values()):
            rerunnable = {"transient"}
            if any("cancelled" in results for results in stage_results.values()):
                print("  Not rerunning the cancelled jobs:  some job did not fail transiently.")
        if not any(results & rerunnable for results in stage_results.values()):
            return
        if all(results <= rerunnable for results in stage_results.values()):
            if any(stage_at_limit(name) for name in stage_results):
                attempts = max(stage_attempts.values())
                print(f"  Not rerunning:  the build has already been run {attempts} times.")
                self.not_rerun(
                    f"Azure Pipelines build {build_name} has already been run {attempts} times"
                )
                return
            url, body = f"{api}?retry=true&api-version=7.1", {}
            rerun_cancelled = cancelled_jobs
            what = f"the {failed_or_cancelled(bool(rerun_cancelled))} jobs"
        else:
            stages = []
            for name, results in sorted(stage_results.items()):
                if not results & rerunnable:
                    continue
                if "not transient" in results:
                    print(
                        f"  Not rerunning stage {name or 'of the build'}:  it has a failed job"
                        " that did not fail transiently, and Azure Pipelines reruns all the"
                        " failed jobs of a stage."
                    )
                elif "unreadable" in results:
                    print(
                        f"  Not rerunning stage {name or 'of the build'}:  it has a failed job"
                        " whose log could not be read, and Azure Pipelines reruns all the"
                        " failed jobs of a stage."
                    )
                elif not results <= rerunnable:
                    print(
                        f"  Not rerunning stage {name or 'of the build'}:  it has a cancelled"
                        " job, and Azure Pipelines reruns all the failed jobs of a stage."
                    )
                elif stage_at_limit(name):
                    print(
                        f"  Not rerunning stage {name}:  it has already been run"
                        f" {stage_attempts[name]} times."
                    )
                    self.not_rerun(
                        f"stage {name} of Azure Pipelines build {build_name} has already been"
                        f" run {stage_attempts[name]} times"
                    )
                else:
                    stages.append(name)
            if not stages:
                return
            url = f"{api}/stages/{stages[0]}?api-version=7.1"
            body = {"state": "retry", "forceRetryAllJobs": False}
            rerun_cancelled = [(name, job) for name, job in cancelled_jobs if name == stages[0]]
            what = f"the {failed_or_cancelled(bool(rerun_cancelled))} jobs of stage {stages[0]}"
            if len(stages) > 1:
                what += " (rerun the other stages after the build finishes)"

        def rerunning() -> None:
            ci_build.azure_request("PATCH", url, ci_build.azure_headers(), body)

        def failed(e: Exception) -> None:
            failure = request_util.failure(e)
            if not ci_build.azure_headers():
                hint = "AZURE_DEVOPS_EXT_PAT is not set and `az login` has not been run"
            elif AZURE_EXPIRED_TOKEN in failure:
                hint = "renew the personal access token in AZURE_DEVOPS_EXT_PAT"
            else:
                hint = "do the credentials have the Build (Read & execute) scope?"
            self.warn_not_rerun(
                f"cannot rerun Azure Pipelines build {build_url}: {failure}; {hint}"
            )

        def then() -> None:
            if rerun_cancelled:
                self.azure_check_reran(api, build_url, rerun_cancelled)

        self.rerun(what, rerunning, failed, then)

    def azure_check_reran(
        self, api: str, build_url: str, jobs: list[tuple[str, dict[str, Any]]]
    ) -> None:
        """Warn about each of the given cancelled jobs that Azure Pipelines did not rerun.

        Azure Pipelines does not document whether rerunning the failed jobs of a build,
        or retrying a stage, reruns its cancelled jobs.  A job has been rerun if the
        build's timeline has a job with a higher attempt number and either the same id,
        or the same value of the record's "identifier" key, which, unlike the name, is
        unique within the build.  If a job's record has no identifier, the same name in
        the same stage is used instead.  (Jobs in different stages, or in the same stage,
        can have the same name, such as "Job".)  The timeline is read several times,
        because Azure Pipelines might start a rerun some time after the request.

        Args:
            api: the URL of a build in the Azure DevOps API.
            build_url: the URL of the build on the web; used for diagnostics.
            jobs: the cancelled jobs whose rerun was requested:  for each, the identifier
                of its stage, such as "s1" (or "" if it has none), and its record in the
                build's timeline before the rerun was requested, as for azure_stage.
        """

        def keys(stage: str, record: dict[str, Any]) -> list[tuple[str, ...]]:
            """Return the keys that identify the given job record across attempts.

            Args:
                stage: the identifier of the job's stage, such as "s1".
                record: a job's record in the build's timeline, as for azure_stage.

            Returns:
                The keys, each a tuple whose first element says what kind of key it is.
            """
            identifier = record.get("identifier")
            return [
                ("id", record["id"]),
                ("identifier", identifier)
                if identifier
                else ("name", stage, record.get("name") or ""),
            ]

        for i in range(AZURE_RERUN_CHECKS):
            if i:
                time.sleep(AZURE_RERUN_CHECK_INTERVAL)
            try:
                records = ci_build.azure_get(f"{api}/timeline?api-version=7.1")["records"]
            except request_util.REQUEST_ERRORS as e:
                self.warn_not_rerun(
                    "cannot tell whether Azure Pipelines reran the cancelled jobs of build"
                    f" {build_url}: {request_util.failure(e)}"
                )
                return
            by_id = {r["id"]: r for r in records}
            # The highest attempt number of each job, by each of its keys.
            attempts: dict[tuple[str, ...], int] = {}
            for r in records:
                if r["type"] == "Job":
                    stage = azure_stage(r, by_id).get("identifier") or ""
                    for key in keys(stage, r):
                        attempts[key] = max(attempts.get(key, 0), r.get("attempt") or 1)
            jobs = [
                (stage, j)
                for stage, j in jobs
                if max(attempts.get(key, 0) for key in keys(stage, j)) <= (j.get("attempt") or 1)
            ]
            if not jobs:
                return
        self.warn_not_rerun(
            f"Azure Pipelines has not yet rerun the cancelled jobs of build {build_url}:"
            f" {', '.join(j['name'] for _, j in jobs)}; if it does not, rerun them by hand"
        )

    def azure_rerun_failed_url(self, url: str) -> None:
        """Rerun the transiently failed or cancelled jobs of the Azure build that url names.

        Args:
            url: a URL of an Azure Pipelines build, or of one of its jobs.
        """
        parsed = ci_build.AzureBuildUrlParts.from_url(url)
        if parsed is None:
            self.warn(f"cannot find an Azure Pipelines build in {url}")
            return
        if self.record_if_unexamined(("azure", parsed.org, parsed.project, parsed.build)):
            self.azure_rerun_failed(parsed.org, parsed.project, parsed.build)

    ###########################################################################
    ### CircleCI
    ###

    def circleci_rerun_failed(self, workflow: str, only_job: int | None = None) -> None:
        """Rerun the given CircleCI workflow's transiently failed or cancelled jobs, or only one.

        Args:
            workflow: a workflow's id, a UUID such as "ecc46ce8-..." in
                "https://app.circleci.com/workflow/ecc46ce8-...".
            only_job: the number of a job of the workflow to examine, an integer such as
                230602 in ".../workflows/ecc46ce8-.../jobs/230602", or None to examine
                every job.
        """
        api = f"{ci_build.CIRCLECI_API}/v2"
        try:
            wf = request_util.request_object(
                "GET", f"{api}/workflow/{workflow}", ci_build.circleci_headers()
            )
        except request_util.REQUEST_ERRORS as e:
            self.warn(f"cannot read CircleCI workflow {workflow}: {request_util.failure(e)}")
            return
        pipeline = (
            f"https://app.circleci.com/pipelines/{wf['project_slug']}/{wf['pipeline_number']}"
        )
        self.begin(
            f"CircleCI workflow {wf['name']}: {pipeline}/workflows/{workflow}",
            circleci_pipeline_commit(wf["pipeline_id"]),
        )

        # The workflows of the pipeline that have the same name, oldest first.
        # Rerunning a workflow creates another one in the same pipeline.
        try:
            same_name = sorted(
                (
                    w
                    for w in ci_build.circleci_items(f"/v2/pipeline/{wf['pipeline_id']}/workflow")
                    if w["name"] == wf["name"]
                ),
                key=operator.itemgetter("created_at"),
            )
        except request_util.REQUEST_ERRORS as e:
            self.warn(
                f"cannot read the workflows of CircleCI pipeline {wf['pipeline_id']}:"
                f" {request_util.failure(e)}"
            )
            return
        if same_name and same_name[-1]["id"] != workflow:
            print(f"  It has been rerun, as {pipeline}/workflows/{same_name[-1]['id']}")
            return
        attempts = len(same_name)

        if wf["status"] in {"success", "unauthorized", "not_run"}:
            print(f"  Its status is {wf['status']}.")
            if wf["status"] == "unauthorized":
                self.cannot_examine(f"CircleCI workflow {wf['name']} is not authorized to run")
            return
        if wf["status"] == CIRCLECI_ON_HOLD:
            print(f"  Its status is {wf['status']}; it requires action, such as approval.")
            return
        # A workflow that is in progress is not rerun, because its jobs that have not
        # completed might fail too, but its completed jobs are examined.
        in_progress = wf["status"] not in {"failed", "error", CIRCLECI_CANCELLED}
        if in_progress:
            print(unfinished_text(f"its status is {wf['status']}"))
            self.not_rerun(f"CircleCI workflow {wf['name']} is still in progress")

        try:
            jobs = list(ci_build.circleci_items(f"/v2/workflow/{workflow}/job"))
        except request_util.REQUEST_ERRORS as e:
            self.warn(
                f"cannot read the jobs of CircleCI workflow {workflow}: {request_util.failure(e)}",
                in_progress=in_progress,
            )
            return
        failed_jobs = [j for j in jobs if j["status"] in {*CIRCLECI_FAILED, CIRCLECI_CANCELLED}]
        if only_job is not None:
            failed_jobs = [j for j in failed_jobs if j.get("job_number") == only_job]
            if not failed_jobs:
                print(f"  Job {only_job} is not a failed job of the workflow.")
                return
        if not failed_jobs:
            print("  It has no failed or cancelled job.")
            if not in_progress and wf["status"] != CIRCLECI_CANCELLED:
                self.cannot_examine(
                    f"CircleCI workflow {wf['name']} failed but no job of it failed"
                )
            return

        rerun_ids = []
        all_transient = True
        # The ids of the cancelled jobs to rerun.
        cancelled_ids = set()
        # The name of the first job that did not fail transiently, or None if there is none.
        real_failure = None
        # Each job that failed transiently, and the line that shows it.
        transient_jobs: list[tuple[dict[str, Any], str]] = []
        # The jobs of the earlier workflows, as for circleci_earlier_runs.  They are read
        # only if some job needs them.
        earlier_jobs = functools.cache(lambda: [circleci_jobs_by_name(w) for w in same_name[:-1]])

        def all_runs(job: dict[str, Any], reason: str) -> list[JobRun]:
            """Return every run of `job`, oldest first.

            Args:
                job: a job of the workflow that failed transiently.
                reason: the line that shows that it did.

            Returns:
                The runs, of which the last is the latest.
            """
            earlier = circleci_earlier_runs(wf["project_slug"], earlier_jobs(), job)
            return [*earlier, JobRun.transiently_failed(reason)]

        # Returns True if the workflow has been run the maximum number of times.  It is
        # called only after every job of failed_jobs has been examined.
        at_limit = functools.cache(
            lambda: self.at_attempt_limit(
                attempts,
                lambda: [
                    *itertools.starmap(all_runs, transient_jobs),
                    *([] for _ in cancelled_ids),
                ],
            )
        )
        # Read the logs in parallel.
        for job in failed_jobs:
            if job["status"] not in {CIRCLECI_CANCELLED, "infrastructure_fail"}:
                self.prefetcher.prefetch(circleci_job_output, wf["project_slug"], job["job_number"])
        for job in failed_jobs:
            # The job's details, or None if this has not read them.
            details: dict[str, Any] | None = None
            if job["status"] == CIRCLECI_CANCELLED:
                cancelled_ids.add(job["id"])
                reason = CANCELLED
            elif job["status"] == "infrastructure_fail":
                reason = CIRCLECI_INFRASTRUCTURE_FAILURE
            else:
                try:
                    details, log = self.prefetcher.call(
                        circleci_job_output, wf["project_slug"], job["job_number"]
                    )
                except request_util.REQUEST_ERRORS as e:
                    self.warn(
                        f"cannot read the log of CircleCI job {job['name']}"
                        f" ({job['job_number']}): {request_util.failure(e)}",
                        in_progress=in_progress,
                    )
                    all_transient = False
                    continue
                examination = examine_log(log)
                reason = examination.transient
                if reason is None:
                    self.report_real_failure(
                        job["name"],
                        job["id"],
                        examination,
                        timed_out=job["status"] == "timedout",
                        commit=details.get("vcs_revision"),
                        clone_log=log,
                        compare_default_branch=functools.partial(
                            circleci_default_branch_job_results,
                            wf,
                            job["name"],
                            details.get("vcs_revision"),
                        ),
                        succeeded=[j["name"] for j in jobs if j["status"] == "success"],
                    )
                    self.record_failed_steps(
                        job["name"],
                        f"{pipeline}/workflows/{workflow}/jobs/{job['job_number']}",
                        functools.partial(
                            circleci_failed_steps, wf["project_slug"], job["job_number"], details
                        ),
                    )
                    if self.stopped:
                        return
                    all_transient = False
                    real_failure = real_failure or job["name"]
                    continue
            if self.report_outage(job["name"], reason):
                all_transient = False
                continue
            if (
                isinstance(reason, str)
                and attempts >= 2
                and not self.at_attempt_limit(
                    attempts, functools.partial(lambda j, r: [all_runs(j, r)], job, reason)
                )
                and self.recurs(
                    job["name"],
                    circleci_earlier_runs(wf["project_slug"], earlier_jobs()[-1:], job),
                    reason,
                    attempts,
                )
            ):
                self.record_failed_steps(
                    job["name"],
                    f"{pipeline}/workflows/{workflow}/jobs/{job['job_number']}",
                    functools.partial(
                        circleci_failed_steps, wf["project_slug"], job["job_number"], details
                    ),
                )
                if self.stopped:
                    return
                all_transient = False
                real_failure = real_failure or job["name"]
                continue
            if not self.omit_blocked_cancellation(reason):
                self.report_rerun_reason(job["name"], reason)
            rerun_ids.append(job["id"])
            if isinstance(reason, str):
                transient_jobs.append((job, reason))

        self.print_omitted_cancellations(len(failed_jobs))
        # This precedes the returns below, because a failure that recurs affects the exit
        # status even if another reason prevents a rerun.
        if transient_jobs and at_limit():
            for job, reason in transient_jobs:
                self.report_recurrence(job["name"], all_runs(job, reason))
        if in_progress:
            return
        # Rerunning the workflow from its failed jobs, as this does below if every failed
        # job failed transiently, also runs the jobs that did not run.
        if only_job is None and (not all_transient or at_limit()):
            for line in circleci_not_run_lines(jobs):
                print(line)
            for line in circleci_not_run_failure_lines(wf, jobs):
                print(f"    {line}")
            not_run = [j["name"] for j in jobs if j["status"] == "not_run"]
            if not_run:
                try:
                    for line in circleci_earlier_result_lines(wf, not_run):
                        print(f"    {line}")
                except request_util.REQUEST_ERRORS as e:
                    print(
                        "    cannot read the earlier results of the jobs that did not run:"
                        f" {request_util.failure(e)}"
                    )
        if self.withhold_for_outage():
            return
        if real_failure is not None and cancelled_ids:
            print(f"  Not rerunning the cancelled jobs:  {real_failure} did not fail transiently.")
            rerun_ids = [i for i in rerun_ids if i not in cancelled_ids]
        if not rerun_ids:
            return
        if at_limit():
            print(f"  Not rerunning:  the workflow has already been run {attempts} times.")
            self.not_rerun(f"CircleCI workflow {wf['name']} has already been run {attempts} times")
            return
        if all_transient and only_job is None:
            # Rerunning a workflow from its failed jobs also reruns its cancelled jobs and
            # the jobs that did not run because of them, although CircleCI does not
            # document that.
            body = {"from_failed": True}
            what = f"the {failed_or_cancelled(bool(cancelled_ids))} jobs"
        else:
            body, what = {"jobs": rerun_ids}, "the transiently failed or cancelled jobs"

        def rerunning() -> str | None:
            result = request_util.request_object(
                "POST", f"{api}/workflow/{workflow}/rerun", ci_build.circleci_headers(), body
            )
            new_workflow = result.get("workflow_id")
            return f"{pipeline}/workflows/{new_workflow}" if new_workflow else None

        def failed(e: Exception) -> None:
            hint = "" if ci_build.circleci_token() else "; there is no CircleCI token"
            self.warn_not_rerun(
                f"cannot rerun CircleCI workflow {workflow}: {request_util.failure(e)}{hint}"
            )

        self.rerun(what, rerunning, failed)

    def circleci_rerun_failed_url(self, url: str, whole_workflow: bool = False) -> None:
        """Rerun the transiently failed or cancelled jobs that the given CircleCI URL names.

        Args:
            url: a URL of a CircleCI workflow, or of a job.
            whole_workflow: True if a URL that names a job names the jobs of its workflow.
        """
        parsed = ci_build.CircleciUrlParts.from_url(url)
        try:
            workflow = parsed.lookup_workflow() if parsed else None
        except request_util.REQUEST_ERRORS as e:
            self.warn(f"cannot read CircleCI job {url}: {request_util.failure(e)}")
            return
        if parsed is None or workflow is None:
            self.warn(f"cannot find a CircleCI workflow in {url}")
            return
        job = None if whole_workflow else parsed.job
        if job is not None:
            self.circleci_rerun_failed(workflow, job)
        elif self.record_if_unexamined(("circleci", workflow)):
            self.circleci_rerun_failed(workflow)

    ###########################################################################
    ### GitHub Actions
    ###

    def gha_rerun_failed(self, repo: str, run: int, only_job: int | None = None) -> None:
        """Rerun the given GitHub Actions run's transiently failed or cancelled jobs, or only one.

        Args:
            repo: a repository's GitHub slug, such as "ORG/REPO".
            run: the id of a workflow run of the repository, an integer such as 123 in
                "https://github.com/ORG/REPO/actions/runs/123".
            only_job: the id of a job of the run to examine, an integer such as 456 in
                ".../actions/runs/123/job/456", or None to examine every job.
        """
        try:
            run_json = self.prefetcher.call(gha_run, repo, run)
        except request_util.REQUEST_ERRORS as e:
            self.warn(f"cannot read GitHub Actions workflow run {run}: {request_util.failure(e)}")
            return
        self.begin(
            f"GitHub Actions workflow run {run_json['name']}:"
            f" https://github.com/{repo}/actions/runs/{run}",
            run_json.get("head_sha"),
        )
        if run_json["status"] in GITHUB_RUN_ACTION_REQUIRED:
            print(f"  Its status is {run_json['status']}; it requires action, such as approval.")
            return
        # A run that is in progress is not rerun, because its jobs that have not completed
        # might fail too, but its completed jobs are examined.
        in_progress = run_json["status"] != "completed"
        if in_progress:
            self.not_rerun(f"GitHub Actions workflow run {run_json['name']} is still in progress")
        elif run_json["conclusion"] not in {"failure", GITHUB_CANCELLED}:
            print(f"  Its conclusion is {run_json['conclusion']}.")
            if run_json["conclusion"] not in GITHUB_RUN_NOT_FAILED:
                self.cannot_examine(
                    f"GitHub Actions workflow run {run_json['name']} has conclusion"
                    f" {run_json['conclusion']}"
                )
            return

        # The jobs of the latest attempt of the run, and the jobs of every attempt.
        try:
            latest_jobs = self.prefetcher.call(gha_jobs, repo, run, "latest")
            all_jobs = self.prefetcher.call(gha_jobs, repo, run, "all")
        except request_util.REQUEST_ERRORS as e:
            if in_progress:
                print(unfinished_text(f"its status is {run_json['status']}"))
            self.warn(
                f"cannot read the jobs of GitHub Actions workflow run {run}:"
                f" {request_util.failure(e)}",
                in_progress=in_progress,
            )
            return
        if in_progress:
            # GitHub gives a run the status "queued" while some job of it is queued, even if
            # every other job of it has finished.
            print(
                unfinished_text(
                    gha_unfinished_jobs_text(latest_jobs) or f"its status is {run_json['status']}"
                )
            )
        # The failure annotations of each job whose annotations have been read, or None
        # for a job whose annotations cannot be read.
        annotations: dict[int, list[str] | None] = {}

        def job_annotations(job_id: int) -> list[str] | None:
            if job_id not in annotations:
                try:
                    annotations[job_id] = self.prefetcher.call(
                        gha_failure_annotations, repo, job_id
                    )
                except request_util.REQUEST_ERRORS:
                    annotations[job_id] = None
            return annotations[job_id]

        # The log of each job of the latest attempt, which is read at most once.
        job_log_failed = functools.cache(
            lambda job_id: self.prefetcher.call(
                gha_log_failed, repo, run, job_id, None, not in_progress
            )
        )

        # Why the cancelled jobs of the run are to be rerun, as for gha_cancellation.  It
        # is computed only if some job needs it, because it can read the newer runs.
        cancellation = functools.cache(
            lambda: self.gha_cancellation(repo, run_json, latest_jobs, job_annotations)
        )
        run_failed_jobs = [
            j for j in latest_jobs if j["conclusion"] in {*GITHUB_FAILED, GITHUB_CANCELLED}
        ]
        # The jobs to examine.
        failed_jobs = run_failed_jobs
        if only_job is not None:
            failed_jobs = [j for j in run_failed_jobs if j["id"] == only_job]
            if not failed_jobs:
                print(f"  Job {only_job} is not a failed job of the latest attempt.")
                return
        # Read the annotations and logs of the jobs to examine in parallel.  The loop below
        # reads them for each job that it examines.
        for job in failed_jobs:
            self.prefetcher.prefetch(gha_failure_annotations, repo, job["id"])
            self.prefetcher.prefetch(gha_log_failed, repo, run, job["id"], None, not in_progress)
        if not failed_jobs:
            print("  It has no failed or cancelled job.")
            if run_json["conclusion"] == "failure":
                self.cannot_examine(
                    f"GitHub Actions workflow run {run_json['name']} failed but no job of it failed"
                )
            return

        # How many times each job has been run.  Rerunning one job starts a new attempt
        # of the whole run, so the run's attempt count is not the job's.  Each attempt
        # lists every job of the run, with a new id even for a job that the attempt did
        # not rerun; such a job keeps the start time of the run that it repeats.  So a
        # job's runs are its distinct start times, not its ids.
        runs_of_job: dict[str, set[str]] = {}
        for j in all_jobs:
            runs_of_job.setdefault(j["name"], set()).add(j.get("started_at") or str(j["id"]))

        # The ids of the examined jobs that failed only because other jobs of the run failed
        # or were cancelled.
        dependent_ids: set[int] = set()

        def job_at_limit(job: dict[str, Any]) -> bool:
            """Return True if `job` has been run the maximum number of times.

            Only the limit on all runs applies to a job in dependent_ids, because its
            failure says nothing about its code.  So this must not be called for a job
            that the loop below has yet to examine.

            Args:
                job: a failed or cancelled job of the latest attempt of the run, as for
                    gha_jobs.

            Returns:
                True if `job` is not to be run again.
            """

            def runs() -> list[list[JobRun]]:
                if job["id"] in dependent_ids:
                    return []
                # A job's failure annotations can show that its runner failed.
                latest = JobRun.from_log(
                    gha_job_log(job_log_failed(job["id"]).text, job_annotations(job["id"]))
                )
                return [[*gha_earlier_runs(repo, run, job, all_jobs, latest_only=False), latest]]

            return self.at_attempt_limit(len(runs_of_job.get(job["name"], ())), runs)

        @functools.cache
        def cancel_time() -> str | None:
            """Return when the first job of the run was cancelled.

            A job that ran longer than its time limit is not counted, because GitHub
            cancels it for a reason that is unrelated to the run's other jobs.  A job
            whose annotations cannot be read is counted.  A job that was running when it
            was cancelled can complete much later.

            Returns:
                The earliest time at which such a job completed, a timestamp such as
                "2026-11-24T23:36:11Z", or None if no job was cancelled or GitHub
                provides no such time.
            """
            cancelled = sorted(
                (
                    j
                    for j in latest_jobs
                    if j["conclusion"] == GITHUB_CANCELLED and j.get("completed_at")
                ),
                key=operator.itemgetter("completed_at"),
            )
            return next(
                (
                    j["completed_at"]
                    for j in cancelled
                    if not any(JOB_TIMEOUT_RE.search(a) for a in job_annotations(j["id"]) or [])
                ),
                None,
            )

        # The text that says why a job that started after a cancellation failed.
        started_after_text = (
            "started after the run was cancelled"
            if run_json["conclusion"] == GITHUB_CANCELLED
            else "started after a job was cancelled"
        )

        rerun_ids = []
        all_transient = True
        # The ids of the jobs to rerun because they were cancelled, or because they
        # started after a job was cancelled.
        cancelled_ids = set()
        # The name of the first job that did not fail transiently, or None if there is none.
        real_failure = None
        # The first job to rerun that failed because the jobs that it needs were cancelled.
        needs_cancelled = None
        # The ids of the jobs to rerun that failed because the jobs that they need were
        # cancelled.
        started_after_ids = set()
        # The name of the first job that failed only because other jobs of the run failed,
        # or None if there is none.
        needs_failed = None
        # The name of the first cancelled job whose annotations cannot be read, or None if
        # there is none.  Rerunning every failed job would rerun it, although it might
        # have run longer than its time limit.
        unknown_timeout = None
        # True if a cancelled job is not rerun because a newer run might replace the run.
        superseded = False
        # The jobs that remain to be examined.  If only_job is not None, the loop adds the
        # run's other failed or cancelled jobs if it decides to rerun every failed job.
        to_examine = collections.deque(failed_jobs)
        # The number of jobs that the loop has examined.
        examined = 0
        while to_examine:
            job = to_examine.popleft()
            examined += 1
            log_failed = job_log_failed(job["id"])
            log = gha_job_log(log_failed.text, job_annotations(job["id"]))
            examination = examine_job_log(log)
            reason: str | Cancelled | None = examination.transient
            # The label of `reason`, as for report_rerun_reason.
            label: str | None = None
            started_after = False
            # A job that ran longer than its time limit is examined like a failed one,
            # because the hang is usually a problem with the code.  It failed transiently,
            # though, if its runner was slow.
            timed_out = gha_timed_out(job["conclusion"], log)
            # Records the job's failed steps.  It is called if the job did not fail transiently.
            record_job_failed_steps = functools.partial(
                self.record_failed_steps,
                job["name"],
                f"https://github.com/{repo}/actions/runs/{run}/job/{job['id']}",
                (lambda job=job: [gha_timed_out_step(repo, job)])
                if timed_out
                else functools.partial(gha_failed_steps, log_failed.text),
            )
            if job["conclusion"] == GITHUB_CANCELLED and job_annotations(job["id"]) is None:
                # Its annotations would show whether it ran longer than its time limit, even
                # if its log shows a transient failure.
                self.warn(
                    f"cannot read the annotations of cancelled GitHub Actions job"
                    f" {job['name']} ({job['id']})",
                    in_progress=in_progress,
                )
                all_transient = False
                unknown_timeout = unknown_timeout or job["name"]
                continue
            if reason is None and timed_out:
                try:
                    reason = gha_slow_runner_reason(repo, run_json, job)
                    label = "transient: slow runner"
                except request_util.REQUEST_ERRORS as e:
                    # Whether the job failed transiently depends on what could not be read.
                    self.warn(
                        f"cannot determine whether the runner of timed-out GitHub Actions"
                        f" job {job['name']} ({job['id']}) was slow: {request_util.failure(e)}",
                        in_progress=in_progress,
                    )
                    all_transient = False
                    continue
            if reason is None and job["conclusion"] == GITHUB_CANCELLED and not timed_out:
                reason = cancellation()
                label = "cancelled"
                cancelled_ids.add(job["id"])
            elif (
                reason is None
                and not timed_out
                and (cancelled_at := cancel_time()) is not None
                and (job.get("started_at") or "") >= cancelled_at
                and (
                    run_json["conclusion"] == GITHUB_CANCELLED
                    or (log.read and gha_only_exit_status(log.text))
                )
            ):
                # It is probably a job that runs even if the jobs that it needs do not
                # succeed, and it failed because one of them was cancelled, not because of
                # a problem with the code.  In a run that failed rather than being
                # cancelled, a job is cancelled because another job failed, as with a
                # matrix's fail-fast, or because it ran longer than its time limit.  In
                # such a run, a job can also start after a cancellation for an unrelated
                # reason, such as waiting for a runner, so a job is assumed to have
                # failed because of the cancellation only if its log shows nothing but a
                # step's exit status, as for a job that checks the results of the jobs
                # that it needs.
                dependent_ids.add(job["id"])
                why = cancellation()
                if why is None:
                    # It failed because of a cancellation that is not rerun, not because
                    # of a problem with the code.
                    print(f"  {job['name']}: {started_after_text}, not rerun")
                    superseded = True
                    continue
                reason = why
                label = f"transient: {started_after_text}"
                started_after = True
                cancelled_ids.add(job["id"])
            elif (
                reason is None
                and not timed_out
                and job["conclusion"] in GITHUB_FAILED
                and log.read
                and gha_only_exit_status(log.text)
                and gha_started_after(job, latest_jobs, GITHUB_FAILED)
            ):
                # It is probably a job that checks the results of the jobs that it needs,
                # and it failed because one of them failed.  Rerunning every failed job
                # reruns it, and so does rerunning a job that it needs, so it is rerun if
                # the other failed jobs are, and it is not rerun on its own account.
                print(f"  {job['name']}: failed only because other jobs failed")
                dependent_ids.add(job["id"])
                attempts = len(runs_of_job.get(job["name"], ()))
                if job_at_limit(job):
                    # Rerunning every failed job would rerun it.
                    print(
                        f"  Not rerunning {job['name']}:  it has already been run {attempts} times."
                    )
                    self.not_rerun(f"job {job['name']} has already been run {attempts} times")
                    all_transient = False
                    continue
                if needs_failed is None and needs_cancelled is None and only_job is not None:
                    # Whether it is rerun depends on the other failed jobs, so they must
                    # be examined too.
                    to_examine.extend(j for j in run_failed_jobs if j["id"] != only_job)
                needs_failed = needs_failed or job["name"]
                continue
            if reason is None:
                if job["conclusion"] == GITHUB_CANCELLED and not timed_out:
                    # gha_log_failed reads no log for a cancelled job, so the only part of
                    # its log is its failure annotations, and an empty log is not a problem.
                    print(f"  {job['name']}: cancelled, not rerun")
                    superseded = True
                    continue
                # The annotation that shows that a job timed out is a readable log.
                if log.read or timed_out:
                    commit = run_json.get("head_sha")
                    get_merged_base = None
                    if run_json.get("event") == "pull_request":
                        if commit:
                            # gha_merged_base reads the job's whole log, which
                            # report_real_failure also reads, to find the repositories that
                            # the job cloned; gha_whole_job_log caches the log.
                            get_merged_base = functools.partial(
                                gha_merged_base, repo, job["id"], commit
                            )
                    elif run_json.get("event") not in GITHUB_EVENTS_BUILDING_HEAD:
                        commit = None
                    self.report_real_failure(
                        job["name"],
                        job["id"],
                        examination,
                        timed_out,
                        commit,
                        get_merged_base,
                        functools.partial(gha_last_success_line, repo, run_json, job["name"]),
                        functools.partial(gha_whole_job_log, repo, job["id"]),
                        functools.partial(gha_merge_parents_line, repo, run_json, job["name"]),
                        functools.partial(
                            gha_default_branch_job_results,
                            repo,
                            run_json,
                            job["name"],
                            commit,
                            get_merged_base,
                        ),
                        [j["name"] for j in latest_jobs if j["conclusion"] == "success"],
                        functools.partial(
                            gha_failed_before_merge_line, repo, run_json, job["name"]
                        ),
                    )
                    record_job_failed_steps()
                    if self.stopped:
                        return
                    real_failure = real_failure or job["name"]
                else:
                    self.warn(
                        f"cannot read the log of the failed steps of GitHub Actions job"
                        f" {job['name']} ({job['id']}): {log_failed.unread_reason}",
                        in_progress=in_progress,
                    )
                all_transient = False
                continue
            attempts = len(runs_of_job.get(job["name"], ()))
            # The line that shows that the job failed transiently, if its log shows it.
            transient = examination.transient if reason == examination.transient else None
            if self.report_outage(job["name"], reason):
                if not log.read:
                    # Only an annotation shows the outage.  The log might show a failure that
                    # needs a fix.
                    self.warn(
                        f"cannot read the log of the failed steps of GitHub Actions job"
                        f" {job['name']} ({job['id']}): {log_failed.unread_reason}",
                        in_progress=in_progress,
                    )
                all_transient = False
                continue
            at_job_limit = job_at_limit(job)
            if (
                transient is not None
                # If the errors cannot be read, the runner might have failed.
                and log.errors is not None
                and attempts >= 2
                and not at_job_limit
                and self.recurs(
                    job["name"],
                    gha_earlier_runs(repo, run, job, all_jobs, latest_only=True),
                    transient,
                    attempts,
                )
            ):
                record_job_failed_steps()
                if self.stopped:
                    return
                real_failure = real_failure or job["name"]
                all_transient = False
                continue
            if at_job_limit or not self.omit_blocked_cancellation(reason, started_after):
                self.report_rerun_reason(job["name"], reason, label)
            if at_job_limit:
                print(f"  Not rerunning {job['name']}:  it has already been run {attempts} times.")
                self.not_rerun(f"job {job['name']} has already been run {attempts} times")
                if transient is not None:
                    runs_to_report = [
                        *gha_earlier_runs(repo, run, job, all_jobs, latest_only=False),
                        JobRun.transiently_failed(transient, errors_read=log.errors is not None),
                    ]
                    self.report_recurrence(job["name"], runs_to_report)
                    if any(r.transient is not None and not r.examined for r in runs_to_report):
                        # If the runner of such a run failed, the job might not be at the
                        # limit.
                        self.warn(
                            f"cannot read the annotations of some run of GitHub Actions job"
                            f" {job['name']} ({job['id']}), which would show whether its"
                            " runner failed",
                            in_progress=in_progress,
                        )
                all_transient = False
                continue
            rerun_ids.append(job["id"])
            if started_after:
                started_after_ids.add(job["id"])
                if needs_cancelled is None and needs_failed is None and only_job is not None:
                    # Rerunning it alone would not rerun the cancelled jobs that it needs,
                    # so every failed job is rerun, and they must be examined too.
                    to_examine.extend(j for j in run_failed_jobs if j["id"] != only_job)
                needs_cancelled = needs_cancelled or job["name"]

        self.print_omitted_cancellations(examined)
        if in_progress or self.withhold_for_outage():
            return
        if rerun_ids and (
            superseded or (run_json["conclusion"] == GITHUB_CANCELLED and cancellation() is None)
        ):
            # Rerunning every failed job would rerun the cancelled jobs, and rerunning
            # another job of the run is pointless, because a newer run replaces it.  The
            # loop does not determine whether one does if it examines no cancelled job
            # (as for a URL that names one job) or if every cancelled job that it examines
            # failed transiently or has unreadable annotations.
            print(
                "  Not rerunning any job:  a newer run replaces the run, or the newer runs"
                " cannot be read."
            )
            return
        if real_failure is not None and cancelled_ids & set(rerun_ids):
            print(f"  Not rerunning the cancelled jobs:  {real_failure} did not fail transiently.")
            rerun_ids = [i for i in rerun_ids if i not in cancelled_ids]
            needs_cancelled = None
        # The name of the first failed or cancelled job of the run that has already been
        # run the maximum number of times, or None if there is none.  Rerunning every
        # failed job would rerun it.  If needs_cancelled is not None, then the loop has
        # examined every such job.
        at_limit = (
            next((j["name"] for j in run_failed_jobs if job_at_limit(j)), None)
            if needs_cancelled is not None
            else None
        )
        if needs_cancelled is not None and (at_limit or unknown_timeout) is not None:
            why = (
                f"{at_limit} has already been run the maximum number of times"
                if at_limit is not None
                else f"the annotations of {unknown_timeout} cannot be read"
            )
            print(
                f"  Not rerunning job {needs_cancelled}:  only rerunning every failed job would"
                f" rerun the cancelled jobs that it needs, and {why}."
            )
            rerun_ids = [i for i in rerun_ids if i not in started_after_ids]
            needs_cancelled = None
        if only_job is not None and needs_cancelled is None and needs_failed is None:
            # The loop might have examined the other jobs, but only the selected job is to
            # be rerun.
            rerun_ids = [i for i in rerun_ids if i == only_job]
        if not rerun_ids:
            return
        # The jobs that `gh run rerun --failed` reruns:  every failed or cancelled job.
        failed_jobs_text = failed_or_cancelled(
            any(j["conclusion"] == GITHUB_CANCELLED for j in latest_jobs)
        )
        if all_transient and (only_job is None or needs_failed is not None):
            args, what = ["--failed", str(run)], f"the {failed_jobs_text} jobs"
        elif needs_cancelled is not None:
            args = ["--failed", str(run)]
            what = (
                f"the {failed_jobs_text} jobs (rerunning job {needs_cancelled} alone would"
                " not rerun the cancelled jobs that it needs)"
            )
        else:
            args, what = ["--job", str(rerun_ids[0])], f"job {rerun_ids[0]}"
            if len(rerun_ids) > 1:
                what += (
                    " (rerun the other transiently failed or cancelled jobs after the workflow"
                    " run finishes)"
                )

        def rerunning() -> None:
            request_util.run(["gh", "run", "rerun", "--repo", repo, *args])

        def failed(e: Exception) -> None:
            self.warn_not_rerun(
                f"cannot rerun GitHub Actions workflow run {run}: {request_util.failure(e)}"
            )

        self.rerun(what, rerunning, failed)

    def gha_cancellation(
        self,
        repo: str,
        run_json: dict[str, Any],
        jobs: list[dict[str, Any]],
        annotations_of: Callable[[int], list[str] | None],
    ) -> str | Cancelled | None:
        """Return why the cancelled jobs of the given run are to be rerun.

        They are not rerun if the run's concurrency group cancelled the run in favor of a
        waiting request and gha_newer_run finds a newer run, so that the waiting request
        became that run.  If the annotations of some cancelled job cannot be read, then
        the concurrency group might have cancelled the run, so they are not rerun if
        gha_newer_run finds a newer run.

        Args:
            repo: a repository's GitHub slug, such as "ORG/REPO".
            run_json: a workflow run of the repository, as a dict parsed from the GitHub
                API's JSON, with keys such as "id", "workflow_id", and "head_branch".
            jobs: the jobs of the latest attempt of the run, as for gha_jobs.
            annotations_of: a function that returns the failure annotations of a job,
                given its id, as gha_failure_annotations does, or None if they cannot be
                read.

        Returns:
            The failure annotation of a cancelled job of the run that shows that the
            run's concurrency group cancelled it, such as "Canceling since a higher
            priority waiting request for CI-8598 exists", if gha_newer_run finds no
            newer run; CANCELLED if no such annotation exists and gha_newer_run is not
            needed or finds no newer run; or None if gha_newer_run is needed and finds a
            newer run, or the newer runs cannot be read.
        """
        if run_json["conclusion"] != GITHUB_CANCELLED:
            return CANCELLED
        reason: str | None = None
        # True if the annotations of some cancelled job that was examined cannot be read.
        unreadable = False
        # The annotations are read lazily, because one concurrency annotation suffices.
        for job in jobs:
            if job["conclusion"] != GITHUB_CANCELLED:
                continue
            annotations = annotations_of(job["id"])
            if annotations is None:
                unreadable = True
                continue
            reason = next((a for a in annotations if GHA_CONCURRENCY_CANCEL_RE.search(a)), None)
            if reason is not None:
                break
        if reason is None and not unreadable:
            return CANCELLED
        try:
            newer = gha_newer_run(repo, run_json)
        except request_util.REQUEST_ERRORS as e:
            self.warn(
                f"cannot read the newer runs for the branch of GitHub Actions workflow run"
                f" {run_json['id']}: {request_util.failure(e)}",
                in_progress=run_json["status"] != "completed",
            )
            return None
        if newer is not None:
            if reason is None:
                print(
                    "  Its concurrency group might have cancelled it in favor of a newer run,"
                    f" because the annotations of a cancelled job cannot be read: {newer}"
                )
            else:
                print(f"  Its concurrency group cancelled it in favor of a newer run: {newer}")
            return None
        return reason or CANCELLED

    def gha_rerun_failed_url(self, url: str, whole_run: bool = False) -> None:
        """Rerun the transiently failed or cancelled jobs that the given GitHub Actions URL names.

        Args:
            url: a URL of a GitHub Actions workflow run, or of a job.
            whole_run: True if a URL that names a job names the jobs of its run.
        """
        parsed = ci_build.GithubActionsRunUrlParts.from_url(url)
        if parsed is None:
            self.warn(f"cannot find a GitHub Actions workflow run in {url}")
            return
        job = None if whole_run else parsed.job
        if job is not None:
            self.gha_rerun_failed(parsed.repo, parsed.run, job)
        elif self.record_if_unexamined(("gha", parsed.repo, parsed.run)):
            self.gha_rerun_failed(parsed.repo, parsed.run)

    ###########################################################################
    ### Dispatching
    ###

    def url_rerun_failed(self, url: str, whole_workflow: bool = False) -> bool:
        """Rerun the transiently failed or cancelled jobs that the given CI URL names.

        Args:
            url: a URL of a build, workflow, workflow run, or job.
            whole_workflow: True if a URL that names a job names the jobs of its
                build, workflow, or workflow run.

        Returns:
            True if url is the URL of a supported CI service.
        """
        if ci_build.AzureBuildUrlParts.from_url(url) is not None:
            self.azure_rerun_failed_url(url)
        elif ci_build.CircleciUrlParts.from_url(url) is not None:
            self.circleci_rerun_failed_url(url, whole_workflow)
        elif ci_build.GithubActionsRunUrlParts.from_url(url) is not None:
            self.gha_rerun_failed_url(url, whole_workflow)
        else:
            return False
        return True

    def pr_rerun_failed(self, pr: str | None = None) -> None:
        """Rerun the transiently failed or cancelled jobs of the given pull request's checks.

        For the pull request of the current branch, this sets lists_commits_since while
        it examines the checks.

        Args:
            pr: a pull request (a number, URL, or branch), or None for the pull request
                of the current branch.
        """
        self.lists_commits_since = pr is None
        try:
            self.pr_checks_rerun_failed(pr)
        finally:
            self.lists_commits_since = False

    def pr_checks_rerun_failed(self, pr: str | None) -> None:
        """Rerun the transiently failed or cancelled jobs of the given pull request's checks.

        Unlike pr_rerun_failed, this does not set lists_commits_since.

        Args:
            pr: a pull request (a number, URL, or branch), or None for the pull request
                of the current branch.
        """
        description = pr or "for the current branch"
        try:
            checks = request_util.run(
                ["gh", "pr", "checks", *([pr] if pr else []), "--json", "name,bucket,state,link"]
            )
            all_checks = json.loads(checks)
        except request_util.REQUEST_ERRORS as e:
            if is_no_checks_error(e):
                print(f"No checks for pull request {description}.")
                return
            if is_no_pr_error(e):
                try:
                    parent_pr = fork_parent_pr(pr)
                except request_util.REQUEST_ERRORS as parent_error:
                    self.warn(
                        f"cannot read the checks of pull request {description}:"
                        f" {request_util.failure(e)}; cannot look for one in the parent"
                        f" repository: {request_util.failure(parent_error)}"
                    )
                    return
                if parent_pr is not None:
                    branch_description = f"branch {pr}" if pr else "the current branch"
                    print(f"Pull request for {branch_description}: {parent_pr}")
                    self.pr_checks_rerun_failed(parent_pr)
                    return
                self.no_pr = True
                if pr is None:
                    self.warn(
                        f"cannot read the checks of pull request {description}:"
                        f" {request_util.failure(e)}{current_branch_remote_clause()}"
                    )
                    return
            self.warn(
                f"cannot read the checks of pull request {description}: {request_util.failure(e)}"
            )
            return
        failed = [
            c
            for c in all_checks
            if c["bucket"] in PR_CHECK_FAILED
            or (c["bucket"] == "pending" and circleci_workflow_has_failed_job(c["link"]))
        ]
        if not failed:
            print(f"No failed checks for pull request {description}.")
            return
        self.prefetch_checks(failed)

        pr_blocked_quietly = functools.cache(lambda: self.is_blocked(pr, description))

        @functools.cache
        def pr_blocked() -> bool:
            if not pr_blocked_quietly():
                return False
            print(
                f"Pull request {description} is blocked by an open prerequisite, so"
                " cancel-blocked-ci cancels its CI jobs; rerunning none of them."
            )
            return True

        self.pr_blocked = pr_blocked
        self.pr_blocked_quietly = pr_blocked_quietly
        self.pr_base = functools.cache(lambda: pr_base_commit(pr))
        self.examine_checks(failed)
        # A caller that fixes the failed jobs needs to know whether the pull request is
        # blocked, so that it does not try to fix or rerun a cancelled job.  If
        # pr_blocked_quietly has already found that the pull request is blocked, then
        # omit_blocked_cancellation omitted some job's line or pr_blocked printed the
        # line, so calling pr_blocked costs nothing.  `gh pr checks` reports a build that
        # has both a failed job and a cancelled job as a check in bucket "fail", so a
        # check in bucket "cancel" is not the only sign of a cancelled job.
        if (pr_blocked_quietly.cache_info().currsize and pr_blocked_quietly()) or (
            self.not_all_transient is not None
            and any(check["bucket"] == "cancel" for check in failed)
        ):
            pr_blocked()

    def prefetch_checks(self, failed: list[dict[str, Any]]) -> None:
        """Start reading the GitHub Actions workflow runs of the given checks, and their jobs.

        This reads each run that examine_checks would examine, in background threads, so
        that examine_checks need not wait for the runs one at a time.

        Args:
            failed: the failed or cancelled checks of a pull request, as for examine_checks.
        """
        for check in failed:
            if check.get("state") == "ACTION_REQUIRED":
                continue
            parsed = ci_build.GithubActionsRunUrlParts.from_url(check["link"])
            if parsed is None or ("gha", parsed.repo, parsed.run) in self.examined:
                continue
            self.prefetcher.prefetch(gha_run, parsed.repo, parsed.run)
            for which in ["latest", "all"]:
                self.prefetcher.prefetch(gha_jobs, parsed.repo, parsed.run, which)

    def examine_checks(self, failed: list[dict[str, Any]]) -> None:
        """Rerun the transiently failed or cancelled jobs of the given checks of a pull request.

        With stop_if_not_transient, this examines no more checks once stopped is True.

        Args:
            failed: the failed or cancelled checks of a pull request, and its pending
                checks of a CircleCI workflow that has a failed job, each as a dict parsed
                from the JSON of `gh pr checks`, with keys such as "name" and "link".
        """
        for check in failed:
            if self.stopped:
                return
            if check.get("state") == "ACTION_REQUIRED":
                print(
                    f"{check['name']}: skipping a check that requires action, such as approval:"
                    f" {check['link']}"
                )
                continue
            # A check's link can name one job.  Examine the whole build, workflow, or
            # workflow run, so that its failed jobs are rerun together:  rerunning one job
            # of a CircleCI workflow creates a new workflow, so a later job of the old
            # workflow would appear to have been rerun already.
            if not self.url_rerun_failed(check["link"], whole_workflow=True):
                print(
                    f"{check['name']}: skipping a check from an unsupported CI service:"
                    f" {check['link']}"
                )
                self.cannot_examine(f"check {check['name']} is from an unsupported CI service")

    def is_blocked(self, pr: str | None, description: str) -> bool:
        """Return True if the given pull request is blocked, as cancel-blocked-ci determines it.

        If this cannot determine whether the pull request is blocked, it prints why on
        standard error and returns False.

        Args:
            pr: a pull request (a number, URL, or branch), or None for the pull request
                of the current branch.
            description: how output names the pull request, such as "123" or "for the
                current branch"; used for diagnostics.

        Returns:
            True if the pull request depends on another open pull request.
        """
        match = PR_URL_RE.fullmatch(pr) if pr else None
        if match is None:
            try:
                view = request_util.run(
                    ["gh", "pr", "view", *([pr] if pr else []), "--json", "url"]
                )
            except request_util.REQUEST_ERRORS as e:
                print(
                    f"{PROGRAM}: cannot tell whether pull request {description} is blocked:"
                    f" {request_util.failure(e)}; treating it as not blocked",
                    file=sys.stderr,
                )
                return False
            url = json.loads(view).get("url")
            match = PR_URL_RE.fullmatch(url) if isinstance(url, str) else None
            if match is None:
                print(
                    f"{PROGRAM}: cannot tell whether pull request {description} is blocked:"
                    f" `gh pr view` reported no pull request URL, but {url!r};"
                    " treating it as not blocked",
                    file=sys.stderr,
                )
                return False
        blocked = blocked_pr_numbers(match["gh"].lower())
        return blocked is not None and int(match["number"]) in blocked


def pr_base_commit(pr: str | None) -> str | None:
    """Return the head commit of the base branch of pull request `pr`.

    Args:
        pr: a pull request (a number, URL, or branch), or None for the pull request of
            the current branch.

    Returns:
        The full hash of the commit, such as "95251ff41f...", as `gh pr view` reports it,
        or None if `gh pr view` fails or reports no commit.
    """
    try:
        view = request_util.run(["gh", "pr", "view", *([pr] if pr else []), "--json", "baseRefOid"])
    except request_util.REQUEST_ERRORS:
        return None
    base = json.loads(view).get("baseRefOid")
    return base if isinstance(base, str) else None


# Matches the URL of a GitHub pull request, such as "https://github.com/ORG/REPO/pull/123",
# and captures its repository's GitHub slug, such as "ORG/REPO", as "gh" and its number,
# such as "123", as "number".
PR_URL_RE = re.compile(r"https://github\.com/(?P<gh>[^/]+/[^/]+)/pull/(?P<number>\d+)")


def moved_on_lines(commit: str) -> list[str]:
    """Return the lines that say that HEAD has moved on from `commit`, or [] if it has not.

    HEAD has moved on from `commit` if, in the repository of the current directory,
    `commit` is a proper ancestor of HEAD.  The first line is "  HEAD has moved on from
    that commit; the commits since then on its first-parent chain, newest first:", and
    each later line names one of those commits, as in "    99113c713 Reformat", up to
    MAX_COMMITS_SINCE of them and a line such as "    and 3 more" for the rest.  The list
    follows the first-parent chain so that a merge of the upstream repository's default
    branch appears as its merge commit, not as each commit that the merge brings in.  The
    list includes only the commits that descend from `commit`, so if HEAD reaches `commit`
    only through a merge's second parent, the oldest listed commit is the merge that
    brought `commit` in, not a commit on the first-parent chain before that merge.

    This returns [] if the current directory is not in a git repository, if the
    repository does not have `commit`, or if `git` fails.

    Args:
        commit: the SHA of a commit, such as "02722dbcdf060eabed8ae179ffdf0b1be62073c3".

    Returns:
        The lines, without line terminators.
    """
    if not SHA_RE.fullmatch(commit):
        return []
    try:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, "HEAD"],
            capture_output=True,
            check=True,
            stdin=subprocess.DEVNULL,
        )
        log = subprocess.run(
            [
                "git",
                "log",
                "--first-parent",
                "--ancestry-path",
                f"--abbrev={SHORT_SHA_LENGTH}",
                "--format=%h %s",
                f"{commit}..HEAD",
            ],
            capture_output=True,
            text=True,
            check=True,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    commits = log.stdout.splitlines()
    if not commits:
        return []
    return [
        (
            "  HEAD has moved on from that commit; the commits since then on its"
            " first-parent chain, newest first:"
        ),
        *(f"    {c}" for c in commits[:MAX_COMMITS_SINCE]),
        *(
            [f"    and {len(commits) - MAX_COMMITS_SINCE} more"]
            if len(commits) > MAX_COMMITS_SINCE
            else []
        ),
    ]


def working_copies_directory() -> Path:
    """Return the directory that holds the working copy directories.

    Returns:
        The current directory, if it is not in a git working tree; otherwise its closest
        ancestor that is not in a git working tree.  For example, it is
        "/home/me/research/types" for the current directory
        "/home/me/research/types/daikon/src", and also for
        "/home/me/research/types/daikon/.claude/worktrees/fix", a working tree that is
        nested in the working tree "/home/me/research/types/daikon".
    """
    directory = Path.cwd()
    while True:
        toplevel = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
            check=False,
            capture_output=True,
            text=True,
        )
        if toplevel.returncode != 0:
            return directory
        parent = Path(toplevel.stdout.strip()).parent
        if parent == directory:  # The working tree is the file system's root.
            return directory
        directory = parent


def exit_reason(error: SystemExit) -> str:
    """Return why pr-status exited, without the name of this program.

    Args:
        error: the SystemExit that pr-status raised, whose code is a message such as
            "rerun-failed-ci: pr-status.json: bad config", or an exit status.

    Returns:
        The message, with each line's leading "rerun-failed-ci: " removed and the lines
        joined by "; ", such as "pr-status.json: bad config"; or, if the code is not a
        message, a sentence such as "pr-status exited with status 1".
    """
    if not isinstance(error.code, str):
        return f"pr-status exited with status {error.code or 0}"
    return "; ".join(line.removeprefix(f"{PROGRAM}: ") for line in error.code.splitlines())


@functools.cache
def blocked_pr_numbers(gh: str) -> frozenset[int] | None:
    """Return the numbers of the blocked pull requests of repository gh.

    A pull request is blocked if it depends on another open pull request, as pr-status
    determines it from its config in the directory that working_copies_directory returns,
    and as cancel-blocked-ci determines it.  Determining that reads the open pull requests
    of repository gh and analyzes their branches; this reads no other repository, so it
    does not find that a pull request is blocked because it lands with a pull request of
    another repository that has an open prerequisite.  If the config does not describe
    repository gh, no pull request of it is blocked, because cancel-blocked-ci cancels no
    job of it.

    This suppresses the messages that pr-status prints on standard error, unless it cannot
    determine the blocked pull requests, as when the running Python is older than 3.11,
    which pr-status requires; when pr_status.py cannot be imported; when the config is
    invalid; or when pr-status cannot load the repository (see pr_status.load_models).
    Then it prints those messages and why, and returns None.  The result is cached, so
    these messages appear at most once for each repository.

    Args:
        gh: a repository's GitHub slug, in lowercase, such as "org/repo".

    Returns:
        The numbers of the blocked pull requests, such as {5, 7}, or None if they cannot be
        determined.
    """
    messages = io.StringIO()

    def unknown(reason: str) -> None:
        """Print pr-status's messages and the given reason, which this program cannot overcome.

        Args:
            reason: why the blocked pull requests cannot be determined, such as
                "pr-status.json: bad config".
        """
        sys.stderr.write(messages.getvalue())
        print(
            f"{PROGRAM}: cannot tell which pull requests of {gh} are blocked: {reason};"
            " treating them as not blocked",
            file=sys.stderr,
        )

    if sys.version_info < (3, 11):
        unknown("pr-status requires Python 3.11 or later")
        return None
    try:
        with contextlib.redirect_stderr(messages):
            # pr-status requires a newer Python than this command, so import it only here.
            # Import it before changing the directory, which can change what a relative
            # directory in sys.path names.
            import pr_status  # ruff: ignore[import-outside-top-level]

        with contextlib.chdir(working_copies_directory()), contextlib.redirect_stderr(messages):
            # Only the configuration of repository gh matters, so pr-status need not
            # read the other repositories, which can take many seconds.
            cfg = pr_status.load_config(PROGRAM, gh.split("/")[1])
            names = [name for name in cfg["order"] if cfg["repos"][name]["gh"].lower() == gh]
            if not names:
                return frozenset()
            models = pr_status.load_models({**cfg, "order": names}, pairwise=False)
    except ImportError as e:
        unknown(f"cannot import pr_status: {e}")
        return None
    except SystemExit as e:
        unknown(exit_reason(e))
        return None
    except (OSError, subprocess.CalledProcessError) as e:
        unknown(request_util.failure(e))
        return None
    if not models:  # load_models printed why.
        unknown("pr-status cannot load the repository")
        return None
    return frozenset(n for model in models for n in model.blocked())


def is_no_checks_error(error: BaseException) -> bool:
    """Return True if `error` shows that `gh` found a pull request that has no checks.

    `gh pr checks` fails when a pull request has no checks, as when the pull request's CI
    has not started yet or its repository has no CI.

    Args:
        error: an error that a `gh pr checks` command raised.

    Returns:
        True if error is the failure of a `gh` command that reported, as in
        "no checks reported on the 'BRANCH' branch", that the pull request has no checks.
    """
    return isinstance(error, subprocess.CalledProcessError) and "no checks reported" in (
        error.stderr or ""
    )


def is_no_pr_error(error: BaseException) -> bool:
    """Return True if the given error shows that `gh` found no pull request for a branch.

    Args:
        error: an error that a `gh pr` command raised.

    Returns:
        True if error is the failure of a `gh` command that reported, as in
        'no pull requests found for branch "BRANCH"', that the branch has no pull request.
    """
    return isinstance(error, subprocess.CalledProcessError) and "no pull requests found" in (
        error.stderr or ""
    )


class PushDestination(NamedTuple):
    """The remote branch that `git push` updates from the current branch.

    Attributes:
        remote: the name of the remote, such as "origin", or "" if git reports no remote
            that the current branch is pushed to.
        branch: the name of the branch in the remote, such as "fix-timeout".
    """

    remote: str
    branch: str


def push_destination() -> PushDestination | None:
    """Return the remote branch that `git push` updates from the current branch.

    For example, for a local branch "wip" whose push destination is the remote-tracking
    branch "origin/fix-timeout", this is the branch "fix-timeout" of the remote "origin".

    If a command fails, this raises one of request_util.REQUEST_ERRORS.

    Returns:
        The remote branch; or None if no branch is checked out.  If git does not know
        which remote-tracking branch the current branch is pushed to, then the remote is
        the one that git reports, or "" if git reports none, and the branch is the name of
        the current branch.  That happens, for example, when the remote's fetch refspec
        does not map the branch to a remote-tracking branch.
    """
    branch = request_util.run(["git", "branch", "--show-current"]).strip()
    if not branch:
        return None
    # A remote's name cannot contain a tab.
    remote, _, push = (
        request_util.run(
            ["git", "for-each-ref", "--format=%(push:remotename)%09%(push)", f"refs/heads/{branch}"]
        )
        .rstrip("\n")
        .partition("\t")
    )
    prefix = f"refs/remotes/{remote}/"
    if remote and push.startswith(prefix):
        return PushDestination(remote, push[len(prefix) :])
    return PushDestination(remote, branch)


def pushed_branch() -> str:
    """Return the name of the remote branch that `git push` updates from the current branch.

    For example, for a local branch "wip" whose push destination is the remote-tracking
    branch "origin/fix-timeout", this is "fix-timeout".  It is the name that `gh` uses to
    find the pull request of the current branch.

    If a command fails, this raises one of request_util.REQUEST_ERRORS.

    Returns:
        The name of the remote branch, such as "fix-timeout"; the name of the current
        branch if git does not know where the current branch is pushed; or "" if no branch
        is checked out.
    """
    destination = push_destination()
    return destination.branch if destination else ""


def current_branch_remote_clause() -> str:
    """Return a clause that says whether the current branch is on the remote it is pushed to.

    The remote is the one that `git push` pushes the current branch to, or "origin" if git
    does not record one, because `git push` pushes a new branch there by default.

    This runs `git ls-remote` with git_output, so git does not prompt for credentials.

    Returns:
        A clause that begins with a semicolon, such as "; branch fix-timeout is not on
        remote origin" or "; branch fix-timeout is on remote origin", or "" if no branch is
        checked out or git cannot read the remote within GIT_TIMEOUT seconds.
    """
    try:
        destination = push_destination()
    except request_util.REQUEST_ERRORS:
        return ""
    if destination is None:
        return ""
    remote = destination.remote or "origin"
    heads = git_output(["ls-remote", "--heads", remote, f"refs/heads/{destination.branch}"])
    if heads is None:
        return ""
    negation = "" if heads.strip() else " not"
    return f"; branch {destination.branch} is{negation} on remote {remote}"


def fork_parent_pr(branch: str | None = None) -> str | None:
    """Return the URL of the open pull request in the parent repository for the given branch.

    The parent repository is the one that the current clone's GitHub repository, as `gh`
    resolves it, is a fork of.  For example, in a clone whose only remote is the fork
    ME/REPO of ORG/REPO, the pull request is one in ORG/REPO whose head is the branch of
    ME/REPO.

    If a command fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        branch: a branch of the current clone's GitHub repository, such as "feature", or
            None for the branch that the current branch is pushed to.

    Returns:
        The URL of the pull request, such as "https://github.com/ORG/REPO/pull/123", or
        None if the current clone's GitHub repository is not a fork, if branch is None
        and no branch is checked out, or if the parent repository has no such open pull
        request.
    """
    if branch is None:
        branch = pushed_branch()
    if not branch:
        return None
    repo = json.loads(request_util.run(["gh", "repo", "view", "--json", "owner,parent"]))
    parent = repo.get("parent")
    if not parent:
        return None
    parent_slug = f"{parent['owner']['login']}/{parent['name']}"
    # The head filter "OWNER:BRANCH" selects only this fork's pull requests, so pull
    # requests from other forks' branches of the same name cannot crowd this one out of
    # the first page of results.
    head = urllib.parse.quote(f"{repo['owner']['login']}:{branch}", safe="")
    prs = request_util.gh_api(f"repos/{parent_slug}/pulls?head={head}&state=open")
    return prs[0]["html_url"] if prs else None


###########################################################################
### Reading logs
###


class JobLog(NamedTuple):
    """The log of the failed steps of a CI job, and the errors that the CI service reports.

    Attributes:
        text: the log, followed by the errors that the CI service reports for the job,
            except those that the log already shows, as job_log_text returns it.
            The errors describe failures, such as a lost runner or a job that no runner
            picked up, that leave no log.
        read: True if the log could be read.  If it could not, text contains only the
            errors.
        errors: the errors that the CI service reports for the job, or () if the service
            reports none, as CircleCI does not, or None if they cannot be read.  A step of
            the job can create an error too, as with an "::error::" command.
    """

    text: str
    read: bool
    errors: tuple[str, ...] | None = ()


def job_log_text(log: str, errors: Iterable[str]) -> str:
    """Return `log`, followed by each of `errors` that `log` does not already show.

    The position of a transient failure in the text matters:  examine_log ignores a
    transient failure that precedes a failure that recurs, such as a crash of the Checker
    Framework.  Repeating an early error at the end of the text would make the error look
    like a later failure.  An error by which the CI service reports that the job's runner
    failed is always repeated, because nothing that the log shows after it makes the job's
    failure recur.

    Args:
        log: the log of the failed steps of a CI job, whose lines can start with timestamps.
        errors: the errors that the CI service reports for the job, such as "Process
            completed with exit code 1.".  A log shows an error in a line that starts
            with "##[error]", such as "##[error]Process completed with exit code 1.".

    Returns:
        The log, if it is not empty, and the errors, separated by newlines.
    """
    timestamp = r"(?:\d{4}-\d\d-\d\dT[\d:.]*Z )?"

    def is_shown(error: str) -> bool:
        """Return True if `log` shows `error`.

        Args:
            error: an error that the CI service reports, which can have several lines.

        Returns:
            True if `log` shows `error`.
        """
        text = rf"[ \t\r]*\n{timestamp}".join(
            re.escape(line.rstrip()) for line in error.splitlines()
        )
        return bool(re.search(rf"^{timestamp}##\[error\]{text}[ \t\r]*$", log, re.MULTILINE))

    unshown = [e for e in errors if RUNNER_FAILURE_RE.match(e) or not is_shown(e)]
    return "\n".join([log, *unshown] if log else unshown)


def examine_job_log(log: JobLog) -> LogExamination:
    """Return what `log` shows about the failure of its job.

    The result is as examine_log returns it for the text of `log`, except that if it shows
    that the job failed transiently, and an error that the CI service reports starts with a
    message that RUNNER_FAILURE_RE matches, then the runner's failure takes precedence over
    a transient failure that the log shows earlier, such as that of a download that a retry
    completed.  A service outage takes precedence over the runner's failure, because a
    rerun fails until the outage ends.

    Args:
        log: the log of a failed CI job.

    Returns:
        What the log shows.  Its `transient` is a RunnerFailure if the runner's failure
        takes precedence.
    """
    examination = examine_log(log.text)
    if examination.transient is None or SERVICE_OUTAGE_RE.search(examination.transient):
        return examination
    for error in log.errors or ():
        if RUNNER_FAILURE_RE.match(error):
            return examination._replace(transient=RunnerFailure(error.splitlines()[0][:200]))
    return examination


def azure_stage(record: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Return the stage that contains the given record of an Azure Pipelines timeline.

    A record's parent is a stage, a phase, or a job.

    Args:
        record: a record of a timeline, as a dict parsed from the Azure DevOps API's
            JSON, with keys such as "id", "type" (such as "Stage" or "Job"), and
            "parentId".
        by_id: the map from the id of each record of the timeline to the record.

    Returns:
        The stage's record, or an empty dict if there is none.
    """
    while record.get("type") != "Stage":
        record = by_id.get(record.get("parentId"), {})
        if not record:
            return {}
    return record


def azure_failed_tasks(job: dict[str, Any], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the records of the failed tasks of the given Azure Pipelines job.

    Args:
        job: a job's record in the timeline, as for azure_stage.
        records: the timeline of the job's build, a list of records.

    Returns:
        The records of the job's tasks whose result is failed or abandoned.
    """
    return [r for r in records if r.get("parentId") == job["id"] and r["result"] in AZURE_FAILED]


def azure_job_log(api: str, job: dict[str, Any], records: list[dict[str, Any]]) -> JobLog:
    """Return the logs of the failed tasks of the given Azure Pipelines job, and its errors.

    The errors in the result are the ones that the job and its tasks report.  Warnings
    are omitted, because a task that succeeded can report them.  The result's log is
    unreadable if the log of some failed task cannot be read.

    Args:
        api: the URL of the job's build in the Azure DevOps API.
        job: a job's record in the timeline, as for azure_stage.
        records: the timeline of the job's build, a list of records.

    Returns:
        The logs and the errors, as job_log_text combines them.
    """
    failed_tasks = azure_failed_tasks(job, records)
    parts = []
    read = True
    for task in failed_tasks:
        if (task.get("log") or {}).get("id") is None:
            continue
        try:
            parts.append(
                ci_build.azure_get(f"{api}/logs/{task['log']['id']}?api-version=7.1", text=True)
            )
        except request_util.REQUEST_ERRORS:
            read = False
    errors = tuple(
        issue["message"]
        for r in [job, *failed_tasks]
        for issue in r.get("issues") or []
        if issue.get("type") == "error" and issue.get("message")
    )
    return JobLog(job_log_text("\n".join(parts), errors), read, errors)


def azure_timed_out(job: dict[str, Any], log: JobLog) -> bool:
    """Return True if the given Azure Pipelines job ran longer than its time limit.

    Args:
        job: a job's record in the timeline, as for azure_stage.
        log: the job's log, as azure_job_log returns it.

    Returns:
        True if the job's result is AZURE_CANCELLED, which is the result that Azure
        Pipelines gives such a job, and JOB_TIMEOUT_RE matches the log.
    """
    return job["result"] == AZURE_CANCELLED and bool(JOB_TIMEOUT_RE.search(log.text))


def azure_job_failed(job: dict[str, Any], records: list[dict[str, Any]], log: JobLog) -> bool:
    """Return True if the given Azure Pipelines job failed, rather than just being cancelled.

    Args:
        job: the record in the timeline, as for azure_stage, of a job that did not
            succeed.
        records: the timeline of the job's build, a list of records.
        log: the job's log, as azure_job_log returns it.

    Returns:
        True if the job's result is in AZURE_FAILED, if the job ran longer than its time
        limit, or if a task of the job failed.
    """
    return (
        job["result"] in AZURE_FAILED
        or azure_timed_out(job, log)
        or bool(azure_failed_tasks(job, records))
    )


def azure_job_failed_steps(
    api: str, job: dict[str, Any], records: list[dict[str, Any]], log: str
) -> list[FailedStep]:
    """Return the failed tasks of the Azure Pipelines job `job`, and their scripts.

    When a job reaches its time limit, Azure Pipelines stops the task that is running, and
    the task's result is "canceled".  azure_job_log omits such a task, so this reads the
    task's log.

    Args:
        api: the URL of the job's build in the Azure DevOps API.
        job: a job's record in the timeline, as for azure_stage.
        records: the timeline of the job's build, a list of records.
        log: the logs of the job's failed tasks and the job's errors, as azure_job_log
            returns them.

    Returns:
        The failed tasks, as azure_failed_steps returns them.  If the job ran longer than
        its time limit, the result is TIMED_OUT_STEP, with the last lines of the task that
        Azure Pipelines stopped, if its log can be read.
    """
    steps = azure_failed_steps(log)
    if steps != [TIMED_OUT_STEP]:
        return steps
    stopped = min(
        (
            r
            for r in records
            if r.get("parentId") == job["id"]
            and r["result"] == AZURE_CANCELLED
            and (r.get("log") or {}).get("id") is not None
        ),
        key=lambda r: r.get("order") or 0,
        default=None,
    )
    if stopped is None:
        return steps
    try:
        task_log = ci_build.azure_get(
            f"{api}/logs/{stopped['log']['id']}?api-version=7.1", text=True
        )
    except request_util.REQUEST_ERRORS:
        return steps
    lines = normalize_log(task_log).splitlines()
    return [TIMED_OUT_STEP._replace(last_lines=azure_last_lines(lines))]


@functools.cache
def azure_branch_builds(builds: str, definition: int, branch: str) -> tuple[dict[str, Any], ...]:
    """Return the latest completed builds of a branch by an Azure Pipelines pipeline.

    If Azure Pipelines cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        builds: the URL of a project's builds in the Azure DevOps API, as
            ci_build.azure_api returns it for no build.
        definition: the id of a pipeline of the project, an integer such as 4.
        branch: a branch of the repository that the pipeline builds, such as "master".

    Returns:
        At most DEFAULT_BRANCH_SEARCHED_RUNS builds, latest first, each as a dict parsed from the
        Azure DevOps API's JSON, with keys such as "id", "sourceVersion", and "queueTime".
        A build of a pull request is not a build of the pull request's base branch.
    """
    query = urllib.parse.urlencode(
        {
            "definitions": definition,
            "branchName": f"refs/heads/{branch}",
            "statusFilter": "completed",
            "queryOrder": "queueTimeDescending",
            "$top": DEFAULT_BRANCH_SEARCHED_RUNS,
            "api-version": "7.1",
        }
    )
    return tuple(ci_build.azure_get(f"{builds}?{query}")["value"])


@functools.cache
def azure_build_records(api: str) -> list[dict[str, Any]]:
    """Return the records of the timeline of an Azure Pipelines build that has completed.

    If Azure Pipelines cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        api: the URL of a build in the Azure DevOps API.

    Returns:
        The records, each as for azure_stage.  The list is empty if the build has no
        timeline, as when its configuration file was invalid.
    """
    timeline = ci_build.azure_get(f"{api}/timeline?api-version=7.1") or {}
    return timeline.get("records") or []


def azure_default_branch_job_results(
    builds: str, build_json: dict[str, Any], job: str, failure: ReportedFailure
) -> list[str]:
    """Return the lines that compare `failure` to the results of `job` on the default branch.

    The results are those of azure_branch_job_results for the default branch of the
    repository of `build_json`.

    If GitHub or Azure Pipelines cannot be read, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        builds: the URL of the builds of the project of `build_json`, as for
            azure_branch_builds.
        build_json: a build, as a dict parsed from the Azure DevOps API's JSON, with keys
            such as "id", "definition", and "repository".
        job: the name of a job of the build, such as "systemTest_jdk25".
        failure: how the job failed in the build.

    Returns:
        The lines, as compared_results_lines returns them; or an empty list if the
        build's repository is not on GitHub.
    """
    repository = build_json.get("repository") or {}
    definition = build_json["definition"].get("id")
    if repository.get("type") != "GitHub" or definition is None:
        return []
    branch = gha_default_branch(repository["id"])
    return compared_results_lines(
        repository["id"],
        branch,
        job,
        build_json.get("sourceVersion"),
        functools.partial(azure_branch_job_results, builds, build_json, branch, job, failure),
    )


def azure_branch_job_results(
    builds: str,
    build_json: dict[str, Any],
    branch: str,
    job: str,
    failure: ReportedFailure,
    commit: str | None = None,
) -> Iterator[BranchJobResult]:
    """Yield the results of the jobs named `job` in builds of `branch`.

    The builds are those that azure_branch_builds returns for the pipeline of
    `build_json`, other than `build_json` itself:  the ones of `commit`, or if `commit` is
    None, the latest ones, until DEFAULT_BRANCH_RUNS of them count.  A build counts unless it
    was cancelled and this yields no result for it.  This omits a job that failed transiently
    or that neither succeeded nor failed, as azure_job_failed determines.
    This reads a build only when the caller reaches it.

    If Azure Pipelines cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        builds: the URL of the builds of the project of `build_json`, as for
            azure_branch_builds.
        build_json: a build, as for azure_default_branch_job_results.
        branch: a branch of the repository of `build_json`, such as "master".
        job: the name of a job of the build, such as "systemTest_jdk25".
        failure: how the job failed in the build.
        commit: the full hash of a commit of `branch`, or None.

    Yields:
        The results, latest first.  The outcome is "failed" if the log of the job on
        `branch` cannot be read and the errors that the job reports are not transient.
    """
    # The number of builds read so far that count toward DEFAULT_BRANCH_RUNS.
    counted = 0
    for build in azure_branch_builds(builds, build_json["definition"]["id"], branch):
        if commit is None and counted == DEFAULT_BRANCH_RUNS:
            return
        if build["id"] == build_json["id"] or commit not in {None, build.get("sourceVersion")}:
            continue
        cancelled = build.get("result") == AZURE_CANCELLED
        if not cancelled:
            counted += 1
        api = f"{builds}/{build['id']}"
        records = azure_build_records(api)
        record = next((r for r in records if r["type"] == "Job" and r["name"] == job), None)
        if record is None:
            continue
        outcome = None
        if record["result"] in AZURE_SUCCEEDED:
            outcome = "succeeded"
        elif record["result"] in {*AZURE_FAILED, AZURE_CANCELLED}:
            log = azure_job_log(api, record, records)
            if azure_job_failed(record, records, log):
                outcome = failure.compared_outcome(log.text, timed_out=azure_timed_out(record, log))
                if outcome is not None and not log.read:
                    outcome = "failed"
        if outcome is not None:
            # A job of a cancelled build can have finished before the cancellation.
            if cancelled:
                counted += 1
            yield BranchJobResult(
                outcome, build.get("sourceVersion") or "", build.get("queueTime") or ""
            )


@functools.cache
def azure_earlier_timeline(api: str, timeline_id: str) -> list[dict[str, Any]] | None:
    """Return the records of the timeline `timeline_id` of the build `api`.

    The timeline of an earlier attempt does not change.  If Azure Pipelines cannot be
    read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        api: the URL of a build in the Azure DevOps API.
        timeline_id: the id of a timeline of the build, a UUID such as
            "0c8b8a2e-4f6e-4b8e-9d3a-6f1e2a3b4c5d", which the "timelineId" key of an
            entry of a record's "previousAttempts" gives.

    Returns:
        The records, each a dict parsed from the Azure DevOps API's JSON, with keys such
        as "id", "name", and "result", or None if the timeline has none.
    """
    timeline = ci_build.azure_get(f"{api}/timeline/{timeline_id}?api-version=7.1") or {}
    return timeline.get("records") or None


def azure_earlier_runs(api: str, job: dict[str, Any], latest_only: bool) -> list[JobRun]:
    """Return the earlier runs of `job`, oldest first.

    The earlier runs of a job are the attempts that the "previousAttempts" key of its
    record in the build's timeline names.  Each attempt names a timeline of the build
    and the job's record in that timeline.  This procedure does not learn the outcome of
    a cancelled attempt that did not fail, as azure_job_failed determines it.

    Args:
        api: the URL of a build in the Azure DevOps API.
        job: the record of a job of the build, as for azure_stage.
        latest_only: True if only the latest of the earlier runs is to be returned.

    Returns:
        The earlier runs.
    """
    attempts = sorted(job.get("previousAttempts") or [], key=lambda a: a.get("attempt") or 0)
    return [
        azure_earlier_run(api, a.get("timelineId"), a.get("recordId"))
        for a in (attempts[-1:] if latest_only else attempts)
    ]


@functools.cache
def azure_earlier_run(api: str, timeline_id: str | None, record_id: str | None) -> JobRun:
    """Return what an earlier attempt of an Azure Pipelines job shows.

    Args:
        api: the URL of a build in the Azure DevOps API.
        timeline_id: the id of the timeline of the build that holds the attempt, as for
            azure_earlier_timeline, or None if Azure Pipelines does not provide it.
        record_id: the id of the job's record in the timeline, a UUID such as
            "12f1170f-54f2-53f3-20dd-22fc7dff55f9", or None if Azure Pipelines does not
            provide it.

    Returns:
        The run of the job.  Its outcome is unknown if the attempt was cancelled and did
        not fail, as azure_job_failed determines it.
    """
    if not timeline_id:
        return JobRun.unexamined("timeline not named")
    try:
        records = azure_earlier_timeline(api, timeline_id)
    except request_util.REQUEST_ERRORS:
        return JobRun.unexamined("timeline cannot be read")
    if records is None:
        return JobRun.unexamined("timeline has no records")
    record = next((r for r in records if r.get("id") == record_id), None)
    if record is None:
        return JobRun.unexamined("record not found in its timeline")
    if record.get("result") in {*AZURE_FAILED, AZURE_CANCELLED}:
        log = azure_job_log(api, record, records)
        if azure_job_failed(record, records, log):
            return JobRun.from_log(log)
    if record.get("result") in AZURE_SUCCEEDED:
        return JobRun("succeeded", None, examined=True)
    return JobRun.unexamined(f"result {record.get('result')}")


def circleci_workflow_has_failed_job(url: str) -> bool:
    """Return True if `url` names a CircleCI workflow that has a failed job.

    Args:
        url: the link of a pull request's check, such as
            "https://app.circleci.com/workflow/ecc46ce8-...".

    Returns:
        True if `url` is the URL of a CircleCI workflow, or of a job of one, and some job
        of the workflow failed.  False if the workflow or its jobs cannot be read.
    """
    parsed = ci_build.CircleciUrlParts.from_url(url)
    if parsed is None:
        return False
    try:
        workflow = parsed.lookup_workflow()
        return workflow is not None and any(
            job["status"] in CIRCLECI_FAILED
            for job in ci_build.circleci_items(f"/v2/workflow/{workflow}/job")
        )
    except request_util.REQUEST_ERRORS:
        return False


def circleci_pipeline_commit(pipeline: str) -> str | None:
    """Return the SHA of the commit that CircleCI pipeline `pipeline` tested.

    Args:
        pipeline: a pipeline's id, a UUID such as "5034460f-...".

    Returns:
        The commit's SHA, such as "02722dbcdf060eabed8ae179ffdf0b1be62073c3", or None
        if CircleCI does not report it or cannot be read.
    """
    try:
        pipeline_json = request_util.request_object(
            "GET", f"{ci_build.CIRCLECI_API}/v2/pipeline/{pipeline}", ci_build.circleci_headers()
        )
    except request_util.REQUEST_ERRORS:
        return None
    revision = (pipeline_json.get("vcs") or {}).get("revision")
    return revision if isinstance(revision, str) else None


def circleci_job_details(slug: str, job: int) -> dict[str, Any]:
    """Return the details of the given CircleCI job, from version 1.1 of the CircleCI API.

    Args:
        slug: the job's project slug, such as "gh/ORG/REPO".
        job: a job's number, an integer such as 230602 in ".../jobs/230602".

    Returns:
        The details, as a dict parsed from the CircleCI API's JSON, with keys such as
        "steps", each of which has a "name" and "actions".
    """
    vcs, _, project = slug.partition("/")
    v1_vcs = ci_build.CIRCLECI_VCS_NAMES.get(vcs)
    if v1_vcs is None:
        msg = f"cannot read the log of a job of CircleCI project {slug}"
        raise ValueError(msg)
    return request_util.request_object(
        "GET",
        f"{ci_build.CIRCLECI_API}/v1.1/project/{v1_vcs}/{project}/{job}",
        ci_build.circleci_headers(),
    )


def circleci_failed_steps(slug: str, job: int, details: dict[str, Any] | None) -> list[FailedStep]:
    """Return the failed steps of CircleCI job `job`, and their scripts.

    A step of a job that runs in several containers, as with "parallelism: 4", has one
    action in each container.  The result holds each step once, even if it failed in
    several containers.  A step that timed out in several containers has the last lines of
    the first of them whose output is known.

    Args:
        slug: the job's project slug, such as "gh/ORG/REPO".
        job: a job's number, an integer such as 230602 in ".../jobs/230602".
        details: the job's details, as circleci_job_details returns them, or None to read
            them.

    Returns:
        The failed steps, in order, as circleci_failed_step returns each one, but with the
        last lines of each step that timed out.
    """
    if details is None:
        details = circleci_job_details(slug, job)
    # Each failed step, without its last lines and with them.
    result: dict[FailedStep, FailedStep] = {}
    for step in details["steps"]:
        for action in step["actions"]:
            if action.get("status") not in {"failed", "timedout"}:
                continue
            failed = circleci_failed_step(step.get("name"), action)
            found = result.setdefault(failed, failed)
            if failed.timed_out and found.last_lines is None:
                result[failed] = failed._replace(last_lines=circleci_last_lines(slug, job, action))
    return list(result.values())


def circleci_last_lines(slug: str, job: int, action: dict[str, Any]) -> tuple[str, ...] | None:
    """Return the last lines of output of `action`, which ran longer than its time limit.

    Args:
        slug: the job's project slug, such as "gh/ORG/REPO".
        job: a job's number, an integer such as 230602 in ".../jobs/230602".
        action: an action of a step of the job, as for circleci_action_output.

    Returns:
        The lines, as last_lines returns them, or None if CircleCI does not serve the
        output.
    """
    if not action.get("output_url"):
        return None
    try:
        output = circleci_action_output(slug, job, action)
    except request_util.REQUEST_ERRORS:
        return None
    return last_lines(normalize_log("\n".join(output)).splitlines())


class CircleciJobOutput(NamedTuple):
    """The details of a CircleCI job, and the output of its failed steps.

    Attributes:
        details: the details, as circleci_job_details returns them.
        log: the output of the job's failed steps.
    """

    details: dict[str, Any]
    log: str


def circleci_job_output(slug: str, job: int) -> CircleciJobOutput:
    """Return the details of the given CircleCI job, and the output of its failed steps.

    Args:
        slug: the job's project slug, such as "gh/ORG/REPO".
        job: a job's number, an integer such as 230602 in ".../jobs/230602".

    Returns:
        The details and the output.
    """
    details = circleci_job_details(slug, job)
    output = []
    for step in details["steps"]:
        for action in step["actions"]:
            if action.get("status") in {"failed", "timedout"} and action.get("output_url"):
                output.extend(circleci_action_output(slug, job, action))
    return CircleciJobOutput(details, "\n".join(output))


def circleci_action_output(slug: str, job: int, action: dict[str, Any]) -> list[str]:
    """Return the messages that CircleCI recorded for `action`, with each message whole.

    The "output_url" of an action gives at most 400,000 characters of each message:  it
    keeps only the end of a longer one, and it marks the message as "truncated".  The
    beginning of a long output can hold the error, as when a script reports its failures
    only at its end, after other commands print much more.  So for a truncated output
    message (of type "out"), this reads the whole output from the URL that the CircleCI
    web app's link "Download the full output" uses.  If that URL cannot be read, or if
    what it serves does not end with the truncated message, this keeps the truncated
    message and prints a notice to standard error.

    Args:
        slug: the job's project slug, such as "gh/ORG/REPO".
        job: a job's number, an integer such as 230602 in ".../jobs/230602".
        action: an action of a step of the job, as a dict parsed from the CircleCI API's
            JSON, with keys such as "output_url", "step", and "index".

    Returns:
        The text of each message, in order, such as the output of the action's script and
        then CircleCI's message "Exited with code exit status 1".
    """
    result = []
    for message in request_util.request("GET", action["output_url"]):
        text = message["message"]
        if message.get("type") == "out" and message.get("truncated"):
            url = (
                f"{ci_build.CIRCLECI_API}/private/output/raw/{slug}/{job}/output"
                f"/{action['index']}/{action['step']}"
            )
            try:
                whole = request_util.http("GET", url, ci_build.circleci_headers()).decode(
                    errors="replace"
                )
            except request_util.REQUEST_ERRORS as e:
                problem = f"the whole output cannot be read: {request_util.failure(e)}"
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
            else:
                problem = None if whole.endswith(text) else f"{url} does not end with them"
            if problem is None:
                text = whole
            else:
                print(
                    f"{PROGRAM}: examining only the last {len(text):,} characters of the"
                    f" output of step {action['step']} of CircleCI job {job} of {slug},"
                    f" because {problem}",
                    file=sys.stderr,
                )
        result.append(text)
    return result


def circleci_not_run_lines(jobs: list[dict[str, Any]]) -> list[str]:
    """Return lines that name the jobs of `jobs` that did not run.

    A job of a finished workflow does not run if a job that it requires, directly or
    through other jobs, did not succeed.  Such a job tests nothing, so a fix of the jobs
    that failed can fail in it.

    Args:
        jobs: the jobs of a CircleCI workflow that has finished, each as a dict parsed
            from the CircleCI API's JSON, with keys such as "id", "name", "status", and
            "dependencies" (the ids of the jobs that the job requires).

    Returns:
        For each set of failed or cancelled jobs that the jobs that did not run require,
        a line "  Not run, because JOBS did not succeed: " followed by the names of the
        jobs that did not run because of them, in the order of `jobs`, as in "  Not run,
        because systemTest-jdk25 did not succeed: systemTest-jdk11, systemTest-jdk17".
        JOBS is the names of the failed or cancelled jobs, separated by ", ", in the order
        of `jobs`.  A job that did not run, but that requires no failed or cancelled job,
        is named in a line "  Not run: " followed by the names of such jobs.  The lines
        are in the order of the first job that each names.
    """
    by_id = {job["id"]: job for job in jobs}
    position = {job["id"]: i for i, job in enumerate(jobs)}

    @functools.cache
    def blockers(job_id: str) -> frozenset[str]:
        """Return the ids of the failed or cancelled jobs that the job `job_id` requires.

        Args:
            job_id: the id of a job of `jobs`.

        Returns:
            The ids of the failed or cancelled jobs that the job requires, directly or
            through jobs that did not run.
        """
        result: set[str] = set()
        for dependency in by_id[job_id].get("dependencies") or []:
            status = by_id.get(dependency, {}).get("status")
            if status in {*CIRCLECI_FAILED, CIRCLECI_CANCELLED}:
                result.add(dependency)
            elif status == "not_run":
                result |= blockers(dependency)
        return frozenset(result)

    # Maps each set of failed or cancelled jobs to the names of the jobs that did not run
    # because of them.
    groups: dict[frozenset[str], list[str]] = {}
    for job in jobs:
        if job["status"] == "not_run":
            groups.setdefault(blockers(job["id"]), []).append(job["name"])
    lines = []
    for blocking, names in groups.items():
        if blocking:
            blocking_names = ", ".join(
                by_id[i]["name"] for i in sorted(blocking, key=position.__getitem__)
            )
            lines.append(f"  Not run, because {blocking_names} did not succeed: {', '.join(names)}")
        else:
            lines.append(f"  Not run: {', '.join(names)}")
    return lines


def circleci_jobs_by_name(workflow: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    """Return the jobs of `workflow`, by name.

    Args:
        workflow: a workflow, as a dict parsed from the CircleCI API's JSON, with keys
            such as "id" and "name".

    Returns:
        A map from the name of each job of the workflow to the job, as a dict parsed from
        the CircleCI API's JSON, with keys such as "name", "status", and "job_number"; or
        None if the jobs cannot be read.
    """
    try:
        return {j["name"]: j for j in ci_build.circleci_items(f"/v2/workflow/{workflow['id']}/job")}
    except request_util.REQUEST_ERRORS:
        return None


@functools.cache
def circleci_branch_pipelines(
    slug: str, branch: str, limit: int = DEFAULT_BRANCH_SEARCHED_RUNS
) -> tuple[dict[str, Any], ...]:
    """Return the latest CircleCI pipelines of a branch.

    If CircleCI cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        slug: a project slug, such as "gh/ORG/REPO".
        branch: a branch of the project's repository, such as "master".
        limit: the most pipelines to return, such as 20.

    Returns:
        At most `limit` pipelines, latest first, each as a dict parsed from the CircleCI
        API's JSON, with keys such as "id", "number", "vcs", and "created_at".  A
        pipeline of a pull request from a fork is not a pipeline of the pull request's
        base branch, nor of the branch of the fork, because CircleCI calls its branch
        "pull/N".
    """
    query = urllib.parse.urlencode({"branch": branch})
    pipelines = ci_build.circleci_items(f"/v2/project/{slug}/pipeline", query)
    return tuple(itertools.islice(pipelines, limit))


@functools.cache
def circleci_pipeline_jobs(pipeline: str, workflow_name: str) -> list[dict[str, Any]]:
    """Return the jobs of the latest workflow named `workflow_name` of a CircleCI pipeline.

    If CircleCI cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        pipeline: a pipeline's id, a UUID such as "5034460f-...".
        workflow_name: the name of a workflow, such as "build".

    Returns:
        The jobs, each as a dict parsed from the CircleCI API's JSON, with keys such as
        "name", "status", and "job_number"; or an empty list if the pipeline has no such
        workflow.
    """
    # Rerunning a workflow creates another one, of the same name, in the same pipeline.
    workflow = max(
        (
            w
            for w in ci_build.circleci_items(f"/v2/pipeline/{pipeline}/workflow")
            if w["name"] == workflow_name
        ),
        key=operator.itemgetter("created_at"),
        default=None,
    )
    if workflow is None:
        return []
    return list(ci_build.circleci_items(f"/v2/workflow/{workflow['id']}/job"))


def circleci_finished_jobs(
    workflow_name: str, pipelines: Iterable[dict[str, Any]], job: str, limit: int | None
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Yield each job named `job` of `pipelines` that succeeded or failed, and its pipeline.

    This omits a job whose infrastructure failed.  This reads a pipeline only when the caller
    reaches it.

    If the jobs of a pipeline cannot be read, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        workflow_name: the name of a workflow, such as "build".  This searches only the
            latest workflow of that name in each pipeline.
        pipelines: pipelines of a project, latest first, each as in the result of
            circleci_branch_pipelines.
        job: the name of a job of the workflow, such as "systemTest-jdk25".
        limit: the number of pipelines to search, such as 5, or None to search them all.  A
            pipeline counts toward the limit unless it has a job named `job` and no such job
            succeeded or failed, as when the job was cancelled or has not finished.

    Yields:
        Pairs of an element of `pipelines` and a job, as in the result of
        circleci_pipeline_jobs, in the order of `pipelines`.
    """
    counted = 0
    for pipeline in pipelines:
        if counted == limit:
            return
        jobs = [
            j for j in circleci_pipeline_jobs(pipeline["id"], workflow_name) if j["name"] == job
        ]
        finished = [
            j
            for j in jobs
            if j["status"] in {"success", *CIRCLECI_FAILED} - {"infrastructure_fail"}
        ]
        if finished or not jobs:
            counted += 1
        for j in finished:
            yield pipeline, j


def circleci_default_branch_job_results(
    workflow_json: dict[str, Any], job: str, tested: str | None, failure: ReportedFailure
) -> list[str]:
    """Return the lines that compare `failure` to the results of `job` on the default branch.

    The results are those of circleci_branch_job_results for the default branch of the
    repository of `workflow_json`.

    If GitHub or CircleCI cannot be read, this raises one of request_util.REQUEST_ERRORS.

    Args:
        workflow_json: a workflow, as a dict parsed from the CircleCI API's JSON, with
            keys such as "name", "project_slug", and "pipeline_id".
        job: the name of a job of the workflow, such as "systemTest-jdk25".
        tested: the full hash of the commit that the workflow tested, or None if it is
            unknown.
        failure: how the job failed in the workflow.

    Returns:
        The lines, as compared_results_lines returns them; or an empty list if the
        workflow's repository is not on GitHub.
    """
    vcs, _, repo = workflow_json["project_slug"].partition("/")
    if ci_build.CIRCLECI_VCS_NAMES.get(vcs) != "github":
        return []
    branch = gha_default_branch(repo)
    return compared_results_lines(
        repo,
        branch,
        job,
        tested,
        functools.partial(circleci_branch_job_results, workflow_json, branch, job, failure),
    )


def circleci_branch_job_results(
    workflow_json: dict[str, Any],
    branch: str,
    job: str,
    failure: ReportedFailure,
    commit: str | None = None,
) -> Iterator[BranchJobResult]:
    """Yield the results of the jobs named `job` in pipelines of `branch`.

    The pipelines are those that circleci_branch_pipelines returns for the project of
    `workflow_json`, other than the pipeline of `workflow_json` itself:  the ones of
    `commit`, or if `commit` is None, the latest ones, until DEFAULT_BRANCH_RUNS of them
    count, as circleci_finished_jobs counts them.  This omits a job that failed transiently or
    that neither succeeded nor failed.  This reads a pipeline only when the caller reaches it.

    If the pipelines or their jobs cannot be read, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        workflow_json: a workflow, as for circleci_default_branch_job_results.
        branch: a branch of the repository of `workflow_json`, such as "master".
        job: the name of a job of the workflow, such as "systemTest-jdk25".
        failure: how the job failed in the workflow.
        commit: the full hash of a commit of `branch`, or None.

    Yields:
        The results, latest first.  The outcome is "failed" if the log of the job on
        `branch` cannot be read.
    """
    slug = workflow_json["project_slug"]
    pipelines = [
        pipeline
        for pipeline in circleci_branch_pipelines(slug, branch)
        if pipeline["id"] != workflow_json["pipeline_id"]
        and commit in {None, (pipeline.get("vcs") or {}).get("revision")}
    ]
    limit = DEFAULT_BRANCH_RUNS if commit is None else None
    for pipeline, j in circleci_finished_jobs(workflow_json["name"], pipelines, job, limit):
        outcome: str | None
        if j["status"] == "success":
            outcome = "succeeded"
        else:
            try:
                log = circleci_job_output(slug, j["job_number"]).log
            except request_util.REQUEST_ERRORS:
                outcome = "failed"
            else:
                outcome = failure.compared_outcome(log, timed_out=j["status"] == "timedout")
        if outcome is not None:
            revision = (pipeline.get("vcs") or {}).get("revision") or ""
            yield BranchJobResult(outcome, revision, pipeline.get("created_at") or "")


def circleci_not_run_failure_lines(
    workflow_json: dict[str, Any], jobs: list[dict[str, Any]]
) -> list[str]:
    """Return lines that name the jobs that did not run and that fail on the default branch.

    Args:
        workflow_json: a workflow, as for circleci_default_branch_job_results.
        jobs: the jobs of the workflow, as for circleci_not_run_lines.

    Returns:
        For each job of `jobs` that did not run, in the order of `jobs`, the line that
        circleci_latest_failure_line returns for the default branch, if any.  Omits each
        line that needs a request to GitHub or CircleCI that fails.  An empty list if the
        workflow's repository is not on GitHub.
    """
    names = [job["name"] for job in jobs if job["status"] == "not_run"]
    vcs, _, repo = workflow_json["project_slug"].partition("/")
    if not names or ci_build.CIRCLECI_VCS_NAMES.get(vcs) != "github":
        return []
    lines = []
    for name in names:
        try:
            line = circleci_latest_failure_line(workflow_json, gha_default_branch(repo), name)
        except request_util.REQUEST_ERRORS:
            continue
        if line is not None:
            lines.append(line)
    return lines


def circleci_latest_failure_line(
    workflow_json: dict[str, Any], branch: str, job: str
) -> str | None:
    """Return the line that says that the latest result of `job` on `branch` is a failure.

    The latest result is that of the latest job named `job` that succeeded, or that failed
    for a reason that is not transient, in the latest pipelines that
    circleci_branch_pipelines returns for the project of `workflow_json`, until
    DEFAULT_BRANCH_RUNS of them count, as circleci_finished_jobs counts them.

    If GitHub or CircleCI cannot be read, this raises one of request_util.REQUEST_ERRORS,
    except that if only the log of the failed job cannot be read, the line omits the
    error.

    Args:
        workflow_json: a workflow, as for circleci_default_branch_job_results.
        branch: a branch of the repository of `workflow_json`, such as "master".
        job: the name of a job of the workflow, such as "plume_lib_jdk25".

    Returns:
        The line, as BranchJobResult.latest_line returns it, followed by the error that the
        job's log shows, if any, as in "on master, the latest plume_lib_jdk25 failed
        (commit a9d4aec2b, 2026-12-23); error: src/A.java:12: error: cannot find symbol";
        or None if the latest result is a success or if there is no result.
    """
    pipelines = circleci_branch_pipelines(workflow_json["project_slug"], branch)
    latest = circleci_latest_result(workflow_json, pipelines, job, DEFAULT_BRANCH_RUNS)
    if latest is None or latest.succeeded:
        return None
    return latest.result.latest_line(branch, job) + latest.error


def circleci_latest_result(
    workflow_json: dict[str, Any],
    pipelines: Iterable[dict[str, Any]],
    job: str,
    limit: int | None = None,
) -> LatestResult | None:
    """Return the latest result of `job` in `pipelines`.

    The latest result is that of the latest job named `job` that succeeded, or that failed
    for a reason that is not transient.  This reads no pipeline that is earlier than that
    one.

    If the jobs of a pipeline cannot be read, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        workflow_json: a workflow, as for circleci_default_branch_job_results.
        pipelines: pipelines of the project of `workflow_json`, latest first, each as in the
            result of circleci_branch_pipelines.
        job: the name of a job of the workflow, such as "plume_lib_jdk25".
        limit: the number of pipelines to search, as for circleci_finished_jobs.

    Returns:
        The result, or None if there is none.
    """
    for pipeline, j in circleci_finished_jobs(workflow_json["name"], pipelines, job, limit):
        commit = (pipeline.get("vcs") or {}).get("revision") or ""
        created = pipeline.get("created_at") or ""
        if j["status"] == "success":
            return LatestResult(BranchJobResult("succeeded", commit, created), "")
        error = ""
        try:
            output = circleci_job_output(workflow_json["project_slug"], j["job_number"])
            examination = examine_log(output.log)
        except request_util.REQUEST_ERRORS:
            pass
        else:
            if examination.transient is not None:
                continue
            error = examination.not_transient_suffix()
        outcome = "timed out" if j["status"] == "timedout" else "failed"
        return LatestResult(BranchJobResult(outcome, commit, created), error)
    return None


def circleci_earlier_result_lines(workflow_json: dict[str, Any], jobs: list[str]) -> Iterator[str]:
    """Yield lines that give the latest result of each job of `jobs` in earlier pipelines.

    The earlier pipelines are those, among the latest TESTED_BRANCH_SEARCHED_PIPELINES of the
    branch of `workflow_json`, that precede the pipeline of `workflow_json`.  The latest result
    is as circleci_latest_result defines it.  It is not necessarily the job's most recent result,
    because this does not read a workflow that was later rerun in the same pipeline.

    If CircleCI cannot be read, this raises one of request_util.REQUEST_ERRORS, after
    yielding the lines about the jobs of `jobs` that precede the first job whose latest result
    cannot be read.  As an exception, if only the log of a failed job cannot be read, the line
    omits the error.

    Args:
        workflow_json: a workflow, as for circleci_default_branch_job_results, but also
            with the key "pipeline_number".
        jobs: the names of jobs of the workflow, such as ["systemTest-jdk11"].

    Yields:
        For each job whose latest result is a failure, "JOB failed in an earlier pipeline"
        (or "JOB timed out in an earlier pipeline"), followed by the commit, the date, and
        the error that the job's log shows, if any, as in "systemTest-jdk11 failed in an
        earlier pipeline (commit f123fec00, 2026-12-22); error: src/A.java:12: error: cannot
        find symbol".  Then, for each pipeline that has the latest result of some job, if
        that result is a success, "succeeded in an earlier pipeline", followed by the
        commit, the date, and the names of all such jobs, as in "succeeded in an earlier
        pipeline (commit 84328a565, 2026-12-25): systemTest-jdk11, systemTest-jdk17".  The
        lines, and the names in each line, are in the order of `jobs`.  This yields nothing
        for a job that has no result, and nothing at all if the workflow's pipeline has no
        branch, as when a tag triggered it.
    """
    pipeline_json = request_util.request_object(
        "GET",
        f"{ci_build.CIRCLECI_API}/v2/pipeline/{workflow_json['pipeline_id']}",
        ci_build.circleci_headers(),
    )
    branch = (pipeline_json.get("vcs") or {}).get("branch")
    if not branch:
        return
    pipelines = circleci_branch_pipelines(
        workflow_json["project_slug"], branch, TESTED_BRANCH_SEARCHED_PIPELINES
    )
    earlier = [
        pipeline for pipeline in pipelines if pipeline["number"] < workflow_json["pipeline_number"]
    ]
    # Maps each result that is a success to the names of the jobs that have it.
    succeeded: dict[BranchJobResult, list[str]] = {}
    error: Exception | None = None
    for job in jobs:
        try:
            latest = circleci_latest_result(workflow_json, earlier, job)
        except request_util.REQUEST_ERRORS as e:
            # Raise the exception only after yielding the successes that are already known.
            error = e
            break
        if latest is None:
            continue
        result = latest.result
        if latest.succeeded:
            succeeded.setdefault(result, []).append(job)
        else:
            yield f"{job} {result.outcome} in an earlier pipeline{result.details()}{latest.error}"
    for result, names in succeeded.items():
        yield f"succeeded in an earlier pipeline{result.details()}: {', '.join(names)}"
    if error is not None:
        raise error


def circleci_earlier_runs(
    slug: str, earlier_jobs: list[dict[str, dict[str, Any]] | None], job: dict[str, Any]
) -> list[JobRun]:
    """Return the earlier runs of `job`, oldest first.

    The earlier runs of a job are the jobs with the same name in the earlier workflows,
    except a job whose job number is that of the job or of a job in an earlier workflow.

    Args:
        slug: a project slug, such as "gh/ORG/REPO".
        earlier_jobs: the jobs of each workflow of a pipeline of the project that
            precedes the job's workflow and has its name, oldest first, as
            circleci_jobs_by_name returns them.
        job: a job of a workflow of the project, as a dict parsed from the CircleCI
            API's JSON, with keys such as "name" and "job_number".

    Returns:
        The earlier runs.
    """
    # The job numbers of the runs of the job.  A workflow lists a job that its rerun did
    # not rerun, with the job number of its run in an earlier workflow.
    seen = {job.get("job_number")}
    runs = []
    for by_name in earlier_jobs:
        if by_name is None:
            runs.append(JobRun.unexamined("jobs of its workflow cannot be read"))
            continue
        earlier = by_name.get(job["name"])
        number = earlier.get("job_number") if earlier is not None else None
        if number is not None and number in seen:
            continue
        seen.add(number)
        runs.append(
            circleci_earlier_run(slug, number, earlier.get("status"))
            if earlier is not None
            else JobRun.unexamined("not found")
        )
    return runs


@functools.cache
def circleci_earlier_run(slug: str, job: int | None, status: str | None) -> JobRun:
    """Return what CircleCI job `job`, of an earlier workflow, shows.

    Args:
        slug: a project slug, such as "gh/ORG/REPO".
        job: the number of a job of the project, an integer such as 230602 in
            ".../jobs/230602", or None if the job has none.
        status: the status of the job, such as "failed".

    Returns:
        The run of the job.
    """
    if status == "infrastructure_fail":
        return JobRun.transiently_failed(CIRCLECI_INFRASTRUCTURE_FAILURE)
    if status in CIRCLECI_FAILED and job is not None:
        try:
            log = circleci_job_output(slug, job).log
        except (*request_util.REQUEST_ERRORS, ValueError):
            return JobRun.unexamined("log cannot be read")
        return JobRun.from_log(JobLog(log, read=True))
    if status == "success":
        return JobRun("succeeded", None, examined=True)
    return JobRun.unexamined(f"status {status}")


def gha_run(repo: str, run: int) -> dict[str, Any]:
    """Return the given GitHub Actions workflow run.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".

    Returns:
        The run, as a dict parsed from the GitHub API's JSON, with keys such as "name",
        "status", and "conclusion".
    """
    return request_util.gh_api(f"repos/{repo}/actions/runs/{run}")


def gha_jobs(repo: str, run: int, which: str) -> list[dict[str, Any]]:
    """Return the jobs of the given GitHub Actions workflow run.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".
        which: "latest" for the jobs of the latest attempt, or "all" for the jobs of
            every attempt.

    Returns:
        The jobs, each a dict parsed from the GitHub API's JSON, with keys such as "id",
        "name", and "conclusion".
    """
    pages = request_util.gh_api(
        f"repos/{repo}/actions/runs/{run}/jobs?filter={which}&per_page=100", paginate=True
    )
    return [job for page in pages for job in page["jobs"]]


# For each attempt of a GitHub Actions workflow run, a lock that guards each `gh run view
# --log-failed` command for the attempt until `gh` has cached the attempt's logs.  Each key
# is a repository's GitHub slug, a run's id, and an attempt number or None for the latest
# attempt.  `gh` downloads the logs of every job of an attempt, as one zip file, into its
# cache, and a later `gh run view` command for the attempt reads that file.  `gh` writes
# the file in place, so a command that starts while another command is writing the file
# reads a partial file:  `gh` fails ("zip: not a valid zip file") or, with exit status 0,
# prints only part of the job's log.
GHA_LOG_DOWNLOAD_LOCKS: dict[tuple[str, int, int | None], threading.Lock] = {}
# The attempts whose logs `gh` has cached, with keys as in GHA_LOG_DOWNLOAD_LOCKS.
GHA_CACHED_LOGS: set[tuple[str, int, int | None]] = set()


class GhaLog(NamedTuple):
    """The log of the failed steps of a GitHub Actions job.

    Attributes:
        text: the log, in the form of the output of `gh run view --log-failed`, or "" if the
            job did not fail (for example, if it was cancelled) or if the log could not be
            read.
        unread_reason: the reason that `text` is empty, on one line, such as "gh run view:
            log not found; GitHub API: gh: Not Found (HTTP 404)", or None if the log was
            read; used for diagnostics.
    """

    text: str
    unread_reason: str | None


def gha_log_failed(
    repo: str, run: int, job: int, attempt: int | None = None, completed: bool = True
) -> GhaLog:
    """Return the log of the failed steps of GitHub Actions job `job`, as `gh` prints it.

    If `completed` is true, the log is the output of `gh run view --log-failed`.  If
    `completed` is false, or if that command fails or prints nothing, the log is instead
    the one that gha_api_log_failed returns.  The GitHub API serves the log of each job that
    has finished, but `gh run view` prints no log of a run that is still in progress, and it
    can exit with status 0 without printing the log of a job of a run that has finished.

    If a `gh` command that gha_api_log_failed runs exits with a nonzero status, this calls
    gha_api_log_failed once more, after GHA_LOG_RETRY_WAIT seconds, unless the command's
    error matches GHA_RECURRING_ERROR_RE.  This does not retry after any other failure, such
    as a command that ran longer than request_util.COMMAND_TIMEOUT seconds.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".
        job: the id of a job of the run, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".
        attempt: the attempt of the run that the job belongs to, an integer such as 2, or
            None for the latest attempt.
        completed: True if the attempt has completed, and False if it is still in
            progress.

    Returns:
        The log, or the reason that neither `gh run view` nor the GitHub API serves it.  The
        text of the log is "" if the job did not fail (for example, if it was cancelled).
    """
    reasons = []
    if completed:
        try:
            log = gha_view_log_failed(repo, run, job, attempt)
            if log.strip():
                return GhaLog(log, None)
            reasons.append("gh run view: no output")
        except request_util.REQUEST_ERRORS as e:
            reasons.append(f"gh run view: {request_util.failure(e)}")
    try:
        try:
            log = gha_api_log_failed(repo, job)
        except subprocess.CalledProcessError as e:
            if GHA_RECURRING_ERROR_RE.search(request_util.failure(e)):
                raise
            time.sleep(GHA_LOG_RETRY_WAIT)
            log = gha_api_log_failed(repo, job)
        if log.strip():
            return GhaLog(log, None)
        reasons.append("GitHub API: no output of a failed step")
    except request_util.REQUEST_ERRORS as e:
        reasons.append(f"GitHub API: {request_util.failure(e)}")
    # An error message can consist of several lines.
    return GhaLog("", " ".join("; ".join(reasons).split()))


def gha_view_log_failed(repo: str, run: int, job: int, attempt: int | None) -> str:
    """Return the output of `gh run view --log-failed` for GitHub Actions job `job`.

    If the command fails, this raises one of request_util.REQUEST_ERRORS.

    Until a `gh run view` command for the attempt succeeds, this runs each such command
    while it holds the attempt's lock in GHA_LOG_DOWNLOAD_LOCKS, so that no other command
    reads the attempt's logs while `gh` writes them into its cache.  If such a command
    fails in a way that shows that the file in which `gh` caches the attempt's logs can be
    partial, this removes the file, and the next command for the attempt downloads the
    logs again.  The command shows that if it ran too long, so that request_util.run
    stopped it while `gh` might have been writing the file, or if `gh` reported that the
    file is not a valid zip file, as it does when it reads a file that an interrupted
    download wrote.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".
        job: the id of a job of the run, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".
        attempt: the attempt of the run that the job belongs to, an integer such as 2, or
            None for the latest attempt.  Given the id of a job of an earlier attempt,
            `gh run view` prints the log of the job with the same name in the latest
            attempt unless it is told the earlier attempt.

    Returns:
        The output, each of whose lines starts with the job's name and the name of a step,
        each followed by a tab.
    """
    attempt_args = [] if attempt is None else ["--attempt", str(attempt)]
    cmd = [
        "gh",
        "run",
        "view",
        "--repo",
        repo,
        "--job",
        str(job),
        *attempt_args,
        "--log-failed",
    ]
    attempt_key = (repo, run, attempt)
    if attempt_key not in GHA_CACHED_LOGS:
        with GHA_LOG_DOWNLOAD_LOCKS.setdefault(attempt_key, threading.Lock()):
            # Another thread might have cached the logs while this one waited.
            if attempt_key not in GHA_CACHED_LOGS:
                try:
                    log = request_util.run(cmd)
                except request_util.REQUEST_ERRORS as e:
                    if isinstance(e, subprocess.TimeoutExpired) or (
                        isinstance(e, subprocess.CalledProcessError)
                        and GHA_INVALID_ZIP_RE.search(e.stderr or "")
                    ):
                        gha_remove_cached_logs(repo, run, attempt)
                    raise
                GHA_CACHED_LOGS.add(attempt_key)
                return log
    return request_util.run(cmd)


def gha_api_log_failed(repo: str, job: int) -> str:
    """Return the log of the failed steps of GitHub Actions job `job`, from the GitHub API.

    The result has the form of the output of `gh run view --log-failed`:  each line starts
    with the job's id and the name of a step, each followed by a tab.  The GitHub API
    serves the whole log of each job that has finished, even while its run is in progress,
    but it does not divide the log into steps.  Each line of the log starts with a time,
    such as "2026-12-06T06:31:06.2239290Z", and the API gives the second in which each step
    started and the second in which it completed, such as "2026-12-06T06:31:06Z".  The
    result holds each line whose time lies within those seconds of a failed step.  It can
    therefore hold some lines of the step that precedes or follows a failed step, from the
    second in which the failed step started or completed.  If the API gives no completion
    time for a failed step, the step extends to the end of the log.  If the API gives no
    start time for a failed step, the result holds no line for the step.

    Like `gh run view --log-failed`, this returns "" for a job that did not fail, such as a
    cancelled job, even if one of the job's steps failed.

    If the GitHub API does not serve the job or its log, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: the id of a job of the repository, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".

    Returns:
        The lines of the log that the job's failed steps wrote.
    """
    job_json = request_util.gh_api(f"repos/{repo}/actions/jobs/{job}")
    if job_json["conclusion"] not in GITHUB_FAILED:
        return ""
    # Each failed step's name, and the seconds in which it started and completed, such as
    # "2026-12-06T06:31:06".  Times in that form sort in the order of the strings, and "9999"
    # sorts after each of them.
    failed = [
        (step["name"], step["started_at"][:19], (step.get("completed_at") or "9999")[:19])
        for step in job_json["steps"] or []
        if step["conclusion"] in GITHUB_FAILED and step.get("started_at")
    ]
    if not failed:
        return ""
    log = gha_api_job_log(repo, job)
    result = []
    # Only "\n" ends a line of the log, which the GitHub API ends with "\r\n"; a step's
    # output can hold "\r", and the text after it belongs to the line, whose time precedes
    # the "\r".  Like `gh`, this omits the "\r" that ends a line.
    for line in log.split("\n"):
        line = line.removesuffix("\r")
        # The first line of the log starts with a byte order mark.
        second = line.lstrip("﻿")[:19]
        name = next((name for name, start, end in failed if start <= second <= end), None)
        if name is not None:
            result.append(f"{job}\t{name}\t{line}\n")
    return "".join(result)


def gha_remove_cached_logs(repo: str, run: int, attempt: int | None) -> None:
    """Remove the file in which `gh` caches the logs of attempt `attempt` of run `run`, if any.

    `gh` names the file, such as "~/.cache/gh/run-log-123-1795122089.zip", for the run's id
    and for the time, in seconds since the epoch, at which the attempt started.  If `gh`
    fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a GitHub Actions workflow run of the repository, an integer such as
            123 in "https://github.com/ORG/REPO/actions/runs/123".
        attempt: an attempt of the run, an integer such as 2, or None for the latest
            attempt.
    """
    attempt_path = "" if attempt is None else f"/attempts/{attempt}"
    run_json = request_util.gh_api(f"repos/{repo}/actions/runs/{run}{attempt_path}")
    # A time such as "2026-11-28T17:54:49Z".  Before Python 3.11, fromisoformat rejects "Z".
    started = (run_json["run_started_at"] or run_json["created_at"]).replace("Z", "+00:00")
    epoch = int(dt.datetime.fromisoformat(started).timestamp())
    cache_dir = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "gh"
    (cache_dir / f"run-log-{run}-{epoch}.zip").unlink(missing_ok=True)


def gha_job_log(log: str, annotations: list[str] | None) -> JobLog:
    """Return the log of a GitHub Actions job's failed steps, and the given annotations.

    The errors in the result are the job's failure annotations.  Warning and notice
    annotations are omitted, because a step that succeeded can produce them.  If `log` is
    the whole log of the job, as when `gh` cannot find the log of each step, the log in
    the result is the whole log without the lines of the job's "Complete job" step and,
    if the runner set up the job, its "Set up job" step.  The log is unreadable if `log`
    is empty, as it is for a job that has no failed step or whose log neither `gh` nor
    the GitHub API serves.  The log is readable if `log` holds only the lines of the "Set
    up job" and "Complete job" steps, though the log in the result is then empty.

    Args:
        log: the log of a job's failed steps, as in the `text` of the GhaLog that
            gha_log_failed returns.
        annotations: the job's failure annotations, as gha_failure_annotations returns
            them, or None if they cannot be read.

    Returns:
        The log and the failure annotations, as job_log_text combines them.  Its `errors`
        attribute is None if `annotations` is None.
    """
    # Each line starts with the job name and the step name, each followed by a tab.
    fields = [line.split("\t", 2) for line in log.splitlines()]
    parts = [line_fields[-1] for line_fields in fields]
    read = any(part.strip() for part in parts)
    # When `gh` cannot find the log of each step, it prints the whole log of the job,
    # labeling each line "UNKNOWN STEP".  That log includes the lines of the "Set up job"
    # and "Complete job" steps, which show no failure if the runner set up the job.  This
    # function does not trim the log of a step, because a step can print lines that look
    # like the runner's, as when it prints a downloaded job log.
    if fields and all(len(f) == 3 and f[1] == GHA_UNKNOWN_STEP_LABEL for f in fields):
        set_up_end = next((i for i, part in enumerate(parts) if GHA_SET_UP_END_RE.match(part)), -1)
        parts = parts[set_up_end + 1 :]
        complete_start = next(
            (i for i, part in enumerate(parts) if GHA_COMPLETE_JOB_START_RE.match(part)),
            len(parts),
        )
        parts = parts[:complete_start]
    return JobLog(
        job_log_text("\n".join(parts), annotations or []),
        read,
        None if annotations is None else tuple(annotations),
    )


def gha_earlier_runs(
    repo: str, run: int, job: dict[str, Any], all_jobs: list[dict[str, Any]], latest_only: bool
) -> list[JobRun]:
    """Return the earlier runs of `job`, oldest first.

    This procedure distinguishes the runs of a job by their start times, as
    gha_rerun_failed does.  For each earlier run, it examines the job of the earliest
    attempt that has the run's start time.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".
        job: a job of the latest attempt of the run, as a dict parsed from the GitHub
            API's JSON, with keys such as "id", "name", and "started_at".
        all_jobs: the jobs of every attempt of the run, as gha_jobs returns them.
        latest_only: True if only the latest of the earlier runs is to be returned.

    Returns:
        The earlier runs.
    """

    def run_key(j: dict[str, Any]) -> str:
        return j.get("started_at") or str(j["id"])

    # For each earlier run of the job, the job of the earliest attempt that has its start
    # time.
    earlier: dict[str, dict[str, Any]] = {}
    for j in all_jobs:
        key = run_key(j)
        if j["name"] != job["name"] or j["id"] == job["id"] or key == run_key(job):
            continue
        if key not in earlier or (j.get("run_attempt") or 1) < (
            earlier[key].get("run_attempt") or 1
        ):
            earlier[key] = j

    ordered = sorted(earlier.values(), key=lambda j: ((j.get("run_attempt") or 1), run_key(j)))

    def started_after_unsuccessful(j: dict[str, Any]) -> bool:
        attempt_jobs = [
            other
            for other in all_jobs
            if (other.get("run_attempt") or 1) == (j.get("run_attempt") or 1)
        ]
        return gha_started_after(j, attempt_jobs, {*GITHUB_FAILED, GITHUB_CANCELLED})

    return [
        gha_earlier_run(
            repo,
            run,
            j["id"],
            j.get("run_attempt"),
            j.get("conclusion"),
            started_after_unsuccessful(j),
        )
        for j in (ordered[-1:] if latest_only else ordered)
    ]


@functools.cache
def gha_earlier_run(
    repo: str,
    run: int,
    job: int,
    attempt: int | None,
    conclusion: str | None,
    started_after_unsuccessful: bool,
) -> JobRun:
    """Return what GitHub Actions job `job`, of an earlier attempt of `run`, shows.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, an integer such as 123 in
            "https://github.com/ORG/REPO/actions/runs/123".
        job: the id of a job of the run, an integer such as 456 in
            "https://github.com/ORG/REPO/actions/runs/123/job/456".
        attempt: the attempt of the run that the job belongs to, an integer such as 2, or
            None if GitHub does not provide it.
        conclusion: the conclusion of the job, such as "failure".
        started_after_unsuccessful: True if the job started after the other jobs of the
            attempt that failed or were cancelled, as gha_started_after determines it.

    Returns:
        The run of the job.  If its log shows no transient failure, then its `examined`
        attribute is False in each of these cases:
         * The job ran longer than its time limit.  Its runner might have been slow, which
           this procedure does not determine, because gha_slow_runner_reason makes several
           requests.
         * The job was cancelled, as by a newer push.
         * The job failed only because the jobs that it needs did not succeed:
           `started_after_unsuccessful` is True and the log shows only a step's exit
           status.
    """
    if conclusion == "success":
        return JobRun("succeeded", None, examined=True)
    if conclusion not in {*GITHUB_FAILED, GITHUB_CANCELLED}:
        return JobRun.unexamined(f"conclusion {conclusion}")
    try:
        annotations: list[str] | None = gha_failure_annotations(repo, job)
    except request_util.REQUEST_ERRORS:
        annotations = None
    log = gha_job_log(gha_log_failed(repo, run, job, attempt).text, annotations)
    job_run = JobRun.from_log(log)
    if job_run.transient is not None:
        return job_run
    if gha_timed_out(conclusion, log):
        return JobRun.unexamined("ran longer than its time limit")
    if conclusion == GITHUB_CANCELLED:
        return JobRun.unexamined("cancelled")
    if started_after_unsuccessful and log.read and gha_only_exit_status(log.text):
        return JobRun.unexamined("failed only because other jobs did not succeed")
    return job_run


def gha_failure_annotations(repo: str, job: int) -> list[str]:
    """Return the messages of the failure annotations of the given GitHub Actions job.

    Warning and notice annotations are omitted.  If `gh` fails, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        job: the id of a job of the repository, as for gha_log_failed.

    Returns:
        The messages, such as "The runner has received a shutdown signal.".
    """
    pages = request_util.gh_api(
        f"repos/{repo}/check-runs/{job}/annotations?per_page=100", paginate=True
    )
    return [a["message"] for page in pages for a in page if a.get("annotation_level") == "failure"]


@functools.cache
def gha_default_branch(repo: str) -> str:
    """Return the default branch of `repo`.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".

    Returns:
        The default branch, such as "main".
    """
    return request_util.gh_api(f"repos/{repo}")["default_branch"]


@functools.cache
def gha_reference_runs(repo: str, workflow: int) -> tuple[int, ...]:
    """Return the ids of the latest successful runs of `workflow` on the default branch.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        workflow: the id of a workflow of the repository, an integer such as 7, as the
            "workflow_id" of a workflow run gives it.

    Returns:
        The ids of at most SLOW_RUNNER_REFERENCE_RUNS runs, latest first, each an integer
        such as 123 in "https://github.com/ORG/REPO/actions/runs/123".
    """
    query = urllib.parse.urlencode(
        {
            "branch": gha_default_branch(repo),
            "status": "success",
            "per_page": SLOW_RUNNER_REFERENCE_RUNS,
        }
    )
    runs = request_util.gh_api(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")
    return tuple(r["id"] for r in runs["workflow_runs"])


@functools.cache
def gha_default_branch_runs(repo: str, workflow: int) -> tuple[dict[str, Any], ...]:
    """Return the latest completed runs of `workflow` on the default branch of `repo`.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        workflow: the id of a workflow of the repository, as for gha_reference_runs.

    Returns:
        At most DEFAULT_BRANCH_SEARCHED_RUNS runs, latest first, each as a dict parsed from
        the GitHub API's JSON, with keys such as "id", "event", "head_sha", and
        "created_at".  A run can be of a pull request whose head branch, in a fork, has
        the name of the default branch.
    """
    query = urllib.parse.urlencode(
        {
            "branch": gha_default_branch(repo),
            "status": "completed",
            "per_page": DEFAULT_BRANCH_SEARCHED_RUNS,
        }
    )
    runs = request_util.gh_api(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")
    return tuple(runs["workflow_runs"])


class BranchJobResult(NamedTuple):
    """How a job ended in a CI build of a branch.

    Attributes:
        outcome: how the job ended, such as "succeeded", "failed", or
            FAILED_THE_SAME_WAY.
        commit: the full hash of the commit that the job built, or "" if it is unknown.
        created: when the build was created, such as "2026-12-12T10:00:00Z", or "" if it
            is unknown.
    """

    outcome: str
    commit: str
    created: str

    def latest_line(self, branch: str, job: str) -> str:
        """Return the line that says that this is the latest result of `job` on `branch`.

        Args:
            branch: a branch of a repository, such as "master".
            job: the name of a job, such as "plume_lib_jdk25".

        Returns:
            "on BRANCH, the latest JOB OUTCOME (commit SHA, DATE)", as in "on master, the
            latest plume_lib_jdk25 succeeded (commit 57e7305c6, 2026-12-12)", where SHA is
            the abbreviated commit and DATE is the day on which the build was created.
        """
        return f"on {branch}, the latest {job} {self.outcome}{self.details()}"

    def details(self) -> str:
        """Return the text that gives the commit and the date of this result.

        Returns:
            " (commit SHA, DATE)", as in " (commit 57e7305c6, 2026-12-12)", where SHA is the
            abbreviated commit and DATE is the day on which the build was created.  Omits
            each part that is unknown, and is "" if both are.
        """
        commit = f"commit {self.commit[:SHORT_SHA_LENGTH]}" if self.commit else ""
        details = ", ".join(d for d in [commit, self.created[:10]] if d)
        return f" ({details})" if details else ""


class LatestResult(NamedTuple):
    """The latest result of a job in some builds of a branch.

    Attributes:
        result: the result, whose outcome is "succeeded", "failed", or "timed out".
        error: the suffix that LogExamination.not_transient_suffix returns for the job's
            log, as in "; error: src/A.java:12: error: cannot find symbol", or "" if the job
            succeeded or the log cannot be read.
    """

    result: BranchJobResult
    error: str

    @property
    def succeeded(self) -> bool:
        """True if the job succeeded."""
        return self.result.outcome == "succeeded"


def compared_results_line(branch: str, job: str, results: Iterator[BranchJobResult]) -> str | None:
    """Return the line that says whether a failure of `job` also occurs on `branch`.

    Args:
        branch: the default branch of a repository, such as "master".
        job: the name of a job that failed in a build of another commit, such as
            "systemTest_jdk25".
        results: the results of the jobs named `job` on `branch`, latest first.  The
            outcome of each one that failed the same way as the given job is
            FAILED_THE_SAME_WAY.  Advancing the iterator can raise one of
            request_util.REQUEST_ERRORS.  This propagates the exception only if it
            occurs before the latest result.

    Returns:
        The line of the latest result, as BranchJobResult.latest_line returns it.  If
        that job succeeded, but the latest one that did not succeed failed the same way,
        then ", but it failed the same way at commit SHA (DATE)" follows.  The text does
        not say that a later commit fixed the failure, because the job might be flaky.
        None if `results` is empty.
    """
    latest = next(results, None)
    if latest is None:
        return None
    line = latest.latest_line(branch, job)
    if latest.outcome == "succeeded":
        try:
            failed = next((r for r in results if r.outcome != "succeeded"), None)
        except request_util.REQUEST_ERRORS:
            # The latest result is still known.
            failed = None
        if failed is not None and failed.outcome == FAILED_THE_SAME_WAY:
            return (
                f"{line}, but it {FAILED_THE_SAME_WAY} at commit"
                f" {failed.commit[:SHORT_SHA_LENGTH]} ({failed.created[:10]})"
            )
    return line


def shows_same_failure(lines: list[str], job: str) -> bool:
    """Return True if `lines` show that a branch, not the tested commit, makes `job` fail.

    Args:
        lines: the lines that compared_results_lines returned for `job`, or a line that
            says that the results on the branch cannot be read.
        job: the name of a job, such as "systemTest_jdk25".

    Returns:
        True if the outcome of the latest result is FAILED_THE_SAME_WAY and no line says
        that the job succeeded at the newest commit of the branch that the tested commit
        contains.  Such a success suggests that the changes since that commit cause the
        failure.  The result is False if the latest job succeeded but an earlier one
        failed the same way.
    """
    return any(f", the latest {job} {FAILED_THE_SAME_WAY}" in line for line in lines) and not any(
        f", {job} succeeded at commit " in line for line in lines
    )


@functools.cache
def newest_contained_commit(repo: str, branch: str, commit: str) -> str:
    """Return the newest commit of `branch` that `commit` contains.

    If `gh` fails, as when `commit` and `branch` have no common commit, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        branch: a branch of the repository, such as "master".
        commit: the full hash of a commit of the repository or of a fork of it.  It can be
            the merge commit that GitHub makes for a pull request.

    Returns:
        The full hash of the commit, which is the merge base of `branch` and `commit`.
    """
    # The response also lists the commits of `commit` that `branch` lacks, one per page.
    path = f"repos/{repo}/compare/{urllib.parse.quote(branch)}...{commit}?per_page=1"
    return request_util.gh_api(path)["merge_base_commit"]["sha"]


def compared_results_lines(
    repo: str,
    branch: str,
    job: str,
    tested: str | None,
    get_results: Callable[[str | None], Iterator[BranchJobResult]],
    get_merged_base: Callable[[], str | None] | None = None,
) -> list[str]:
    """Return the lines that say whether a failure of `job` also occurs on `branch`.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        branch: the default branch of the repository, such as "master".
        job: the name of a job that failed in a build of another commit, such as
            "systemTest_jdk25".
        tested: the full hash of the commit that the failed job tested, or of the head
            commit that the job merged into the commit that `get_merged_base` returns, or
            None if it is unknown.
        get_results: a function that returns the results of the jobs named `job` on
            `branch`, latest first, as for compared_results_line.  If its argument is a
            commit, they are the results at that commit; if it is None, they are the
            latest results.
        get_merged_base: a function of no arguments that returns the full hash of the
            commit into which the job merged `tested`, or None if it cannot tell which
            commit; or None if the job tested `tested` itself.

    Returns:
        The line that compared_results_line returns for the latest results, if any.  Then,
        if `job` succeeded or failed at the newest commit of `branch` that the tested
        commit contains, and the first line does not name that commit, and that commit is
        not the tested commit, a line that gives the latest such result, as in "on master,
        systemTest_jdk25 failed the same way at commit 6acf662bd (2026-12-19), the newest
        commit of master that the tested commit contains".  This omits the latter line if
        it cannot read that commit or its results, or if the job merged `tested` into a
        commit that is unknown or that is not on `branch`.
    """
    latest_line = compared_results_line(branch, job, get_results(None))
    lines = [] if latest_line is None else [latest_line]
    if tested is None:
        return lines
    merged_base = None
    if get_merged_base is not None:
        merged_base = get_merged_base()
        if merged_base is None:
            return lines
    try:
        commit = newest_contained_commit(repo, branch, merged_base or tested)
        # If the job merged `tested` into a commit of `branch`, then that commit is the
        # newest one of `branch` that the merge contains.  If it merged `tested` into a
        # commit of another branch, then `tested` might contain a newer commit of `branch`.
        eligible = commit != tested if merged_base is None else commit == merged_base
        short_commit = commit[:SHORT_SHA_LENGTH]
        if eligible and not any(f"commit {short_commit}" in line for line in lines):
            result = next(get_results(commit), None)
            if result is not None:
                lines.append(
                    f"on {branch}, {job} {result.outcome} at commit {short_commit}"
                    f" ({result.created[:10]}), the newest commit of {branch} that the tested"
                    " commit contains"
                )
    except request_util.REQUEST_ERRORS:
        # The latest result is still known.
        pass
    return lines


def gha_default_branch_job_results(
    repo: str,
    run_json: dict[str, Any],
    job: str,
    tested: str | None,
    get_merged_base: Callable[[], str | None] | None,
    failure: ReportedFailure,
) -> list[str]:
    """Return the lines that compare `failure` to the results of `job` on the default branch.

    The results are those of gha_branch_job_results.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for Rerunner.gha_cancellation.
        job: the name of a job of the run, such as "plume_lib_jdk25".
        tested: the full hash of the commit that the run tested, or of the head commit
            that the run merged into the commit that `get_merged_base` returns, or None if
            it is unknown.
        get_merged_base: a function that returns the commit into which the run merged
            `tested`, or None, as for compared_results_lines.
        failure: how the job failed in the run.

    Returns:
        The lines, as compared_results_lines returns them.
    """
    return compared_results_lines(
        repo,
        gha_default_branch(repo),
        job,
        tested,
        functools.partial(gha_branch_job_results, repo, run_json, job, failure),
        get_merged_base,
    )


def gha_branch_job_results(
    repo: str,
    run_json: dict[str, Any],
    job: str,
    failure: ReportedFailure,
    commit: str | None = None,
) -> Iterator[BranchJobResult]:
    """Yield the results of the jobs named `job` in runs of the default branch.

    The runs are those that gha_default_branch_runs returns for the workflow of
    `run_json`:  the ones of `commit`, or if `commit` is None, the latest ones, until
    DEFAULT_BRANCH_RUNS of them count.  A run that this does not omit counts unless it was
    cancelled and this yields no result for it.  This omits `run_json` itself and each run
    that did not test a commit of the default branch of `repo` itself:  a run that did is for
    an event of GITHUB_EVENTS_BUILDING_HEAD, and its head repository is `repo`.  This also
    omits a job that failed transiently or that neither succeeded nor failed.  A job that GitHub
    cancelled because it ran longer than its time limit failed; this omits every other
    cancelled job, including one whose annotations cannot be read.  This reads a run only
    when the caller reaches it.

    If `gh` cannot read the runs or their jobs, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for gha_default_branch_job_results.
        job: the name of a job of the run, such as "plume_lib_jdk25".
        failure: how the job failed in the run.
        commit: the full hash of a commit of the default branch, or None.

    Yields:
        The results, latest first.  The outcome is "failed" if the log of the job on the
        default branch cannot be read and the job did not run longer than its time limit.
    """
    # The number of runs read so far that count toward DEFAULT_BRANCH_RUNS.
    counted = 0
    for run in gha_default_branch_runs(repo, run_json["workflow_id"]):
        if commit is None and counted == DEFAULT_BRANCH_RUNS:
            return
        if (
            run["id"] == run_json["id"]
            or commit not in {None, run.get("head_sha")}
            or run.get("event") not in GITHUB_EVENTS_BUILDING_HEAD
            or (run.get("head_repository") or {}).get("full_name") != repo
        ):
            continue
        # A job of a cancelled run can have finished before the cancellation.
        counts = run.get("conclusion") != GITHUB_CANCELLED
        for j in gha_finished_run_jobs(repo, run["id"]):
            if j["name"] != job:
                continue
            outcome = gha_compared_outcome(repo, run["id"], j, failure)
            if outcome is not None:
                counts = True
                yield BranchJobResult(outcome, run.get("head_sha", ""), run.get("created_at", ""))
        if counts:
            counted += 1


def gha_compared_outcome(
    repo: str, run: int, job: dict[str, Any], failure: ReportedFailure
) -> str | None:
    """Return how `job` ended, compared to `failure`, the failure of a job of another run.

    If `gh` cannot read the log of `job`, this does not raise an exception.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, as for gha_jobs.
        job: a job of the run, as a dict parsed from the GitHub API's JSON, with keys such
            as "id" and "conclusion".
        failure: how a job of another run failed.

    Returns:
        "succeeded"; or "failed" if the log of `job` cannot be read and the job did not run
        longer than its time limit; or the text that ReportedFailure.compared_outcome
        returns, such as FAILED_THE_SAME_WAY; or None if `job` failed transiently or neither
        succeeded nor failed.  A job that GitHub cancelled because it ran longer than its
        time limit failed; every other cancelled job, including one whose annotations cannot
        be read, neither succeeded nor failed.
    """
    conclusion = job.get("conclusion")
    if conclusion == "success":
        return "succeeded"
    if conclusion not in {*GITHUB_FAILED, GITHUB_CANCELLED}:
        return None
    try:
        annotations = gha_failure_annotations(repo, job["id"])
    except request_util.REQUEST_ERRORS:
        annotations = None
    # As in gha_rerun_failed, GitHub reports a job that ran longer than its time limit as
    # timed out, or as cancelled with an annotation that says so.
    timed_out = conclusion == "timed_out" or (
        conclusion == GITHUB_CANCELLED and any(JOB_TIMEOUT_RE.search(a) for a in annotations or [])
    )
    if conclusion == GITHUB_CANCELLED and not timed_out:
        return None
    log = gha_job_log(gha_log_failed(repo, run, job["id"]).text, annotations)
    outcome = failure.compared_outcome(log.text, timed_out=timed_out)
    if outcome is not None and not (log.read or timed_out):
        return "failed"
    return outcome


@functools.cache
def gha_finished_run_jobs(repo: str, run: int) -> list[dict[str, Any]]:
    """Return the jobs of the latest attempt of `run`, a workflow run that has finished.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run: the id of a workflow run of the repository, as for gha_jobs.

    Returns:
        The jobs, as for gha_jobs.  The caller must not modify the list, because this
        returns the same list each time for the same arguments.
    """
    return gha_jobs(repo, run, "latest")


def gha_slow_runner_reason(repo: str, run_json: dict[str, Any], job: dict[str, Any]) -> str | None:
    """Return why `job`, a timed-out GitHub Actions job, shows that its runner was slow.

    The result is as for slow_runner_reason, which compares the whole log of `job` with
    the whole log of a reference job:  the job of the same name that succeeded in the
    latest of the SLOW_RUNNER_REFERENCE_RUNS latest successful runs of the same workflow
    on the repository's default branch that has such a job.  If `gh` fails, this raises
    one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for Rerunner.gha_cancellation.
        job: a job of the run that ran longer than its time limit, as for gha_jobs.

    Returns:
        The reason, or None if the logs do not show that the runner was slow or if no
        reference job exists.
    """
    reference = next(
        (
            (run, j)
            for run in gha_reference_runs(repo, run_json["workflow_id"])
            for j in gha_finished_run_jobs(repo, run)
            if j["name"] == job["name"] and j["conclusion"] == "success"
        ),
        None,
    )
    if reference is None:
        return None
    reference_run, reference_job = reference
    log = gha_api_job_log(repo, job["id"])
    reference_log = gha_api_job_log(repo, reference_job["id"])
    reference_url = (
        f"https://github.com/{repo}/actions/runs/{reference_run}/job/{reference_job['id']}"
    )
    return slow_runner_reason(log, reference_log, reference_url)


def gha_newer_run(repo: str, run_json: dict[str, Any]) -> str | None:
    """Return the URL of a newer workflow run of the given run's repository, for the same branch.

    The newer run can be of any workflow and for any event, because a concurrency group
    can span workflows and events, except that a run of another workflow for the same
    commit is not considered newer:  the event that started the given run usually started
    it too.  The branch is the run's head branch in the run's head repository, which for
    a pull request from a fork is the fork.  If `gh` fails, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for
            Rerunner.gha_cancellation.

    Returns:
        The URL of the newer run, such as "https://github.com/ORG/REPO/actions/runs/124",
        or None if the repository has no newer run for the branch.
    """
    head_repo = (run_json.get("head_repository") or {}).get("full_name")
    query = {
        **({"branch": run_json["head_branch"]} if run_json.get("head_branch") else {}),
        "created": f">={run_json['created_at']}",
        "per_page": 100,
    }
    pages = request_util.gh_api(
        f"repos/{repo}/actions/runs?{urllib.parse.urlencode(query)}", paginate=True
    )
    return next(
        (
            r["html_url"]
            for page in pages
            for r in page["workflow_runs"]
            if (r["created_at"], r["id"]) > (run_json["created_at"], run_json["id"])
            and r.get("head_branch") == run_json.get("head_branch")
            and (r.get("head_repository") or {}).get("full_name") == head_repo
            and (
                r["workflow_id"] == run_json["workflow_id"]
                or r.get("head_sha") != run_json.get("head_sha")
            )
        ),
        None,
    )


# The outcomes of a job at a commit, as gha_last_success_line computes them, from the most
# to the least informative, each with the words that last_success_text uses for it.  When
# runs of one commit give different outcomes, the commit's outcome is the first of them in
# this order.
LAST_SUCCESS_OUTCOMES = {
    "success": "succeeded",
    "failure": "failed",
    "running": "still running",
    "skipped": "skipped or cancelled",
    "absent": "not run",
}


def last_success_text(
    outcomes: list[tuple[str, str]], runs: int, first_failure: str | None
) -> str | None:
    """Return the line that says at which earlier commit of a branch a job last succeeded.

    Args:
        outcomes: for each commit that some earlier run of the branch tested, latest
            first, ending with the first commit at which the job succeeded if there is
            one:  the commit's SHA, such as "2b7f55687d...", and the job's outcome at
            the commit, a key of LAST_SUCCESS_OUTCOMES:  "success" if the job succeeded
            in some run of the commit, "failure" if it failed in some run and succeeded
            in none, "running" if some run of the commit has not completed, "skipped" if
            some run skipped or cancelled the job, and "absent" if no run of the commit
            has a job of that name.
        runs: the number of earlier runs whose jobs were searched; used for diagnostics.
        first_failure: the SHA of the commit of the earliest run since the success in
            which the job failed, other than a run of the commit at which it succeeded,
            or None if there is none.  This need not be the earliest of the commits in
            `outcomes` that failed, because a commit can be tested by several runs.

    Returns:
        "last succeeded at commit COMMIT (N tested commits earlier)", where N counts the
        commits in `outcomes`, followed before the ")" by "; OUTCOME at the M tested
        commits since" if the job had the same outcome at each of the M commits since
        COMMIT, or by "; OUTCOME1 at N1, OUTCOME2 at N2, and ... of the M tested commits
        since" otherwise, where each OUTCOME is a value of LAST_SUCCESS_OUTCOMES; and
        then by "; first failed after that at commit FIRST" if `first_failure` is not
        None, where FIRST is `first_failure`.  An example is "last succeeded at commit
        2b7f55687 (5 tested commits earlier; skipped or cancelled at the 4 tested commits
        since)".  If the job succeeded at no commit, the result is "no success in the R
        most recent earlier runs of the branch", where R is `runs`; or None if `runs` is
        0.
    """
    if runs == 0:
        return None
    if not outcomes or outcomes[-1][1] != "success":
        if runs == 1:
            return "no success in the most recent earlier run of the branch"
        return f"no success in the {runs} most recent earlier runs of the branch"
    commit = outcomes[-1][0][:SHORT_SHA_LENGTH]
    commits = len(outcomes)
    plural = "s" if commits > 1 else ""
    text = f"last succeeded at commit {commit} ({commits} tested commit{plural} earlier"
    # The commits since, oldest first, and the job's outcome at each.
    since = outcomes[-2::-1]
    if not since:
        return text + ")"
    the_commits = "the tested commit" if len(since) == 1 else f"the {len(since)} tested commits"
    counts = collections.Counter(o for _, o in since)
    if len(counts) == 1:
        text += f"; {LAST_SUCCESS_OUTCOMES[since[0][1]]} at {the_commits} since"
    else:
        parts = [
            f"{words} at {counts[outcome]}"
            for outcome, words in LAST_SUCCESS_OUTCOMES.items()
            if counts[outcome]
        ]
        listed = ", ".join(parts[:-1]) + ("," if len(parts) > 2 else "") + " and " + parts[-1]
        text += f"; {listed} of {the_commits} since"
    if first_failure is not None:
        text += f"; first failed after that at commit {first_failure[:SHORT_SHA_LENGTH]}"
    return text + ")"


@functools.cache
def gha_earlier_branch_runs(
    repo: str, workflow: int, branch: str, head_repo: str, created: str, head_sha: str
) -> tuple[dict[str, Any], ...]:
    """Return the latest runs of `workflow` for `branch` of `head_repo` before `created`.

    The runs are those that were created before `created` and that tested a commit other
    than `head_sha`.  This reads at most LAST_SUCCESS_PAGES pages of
    LAST_SUCCESS_PAGE_SIZE runs of the workflow for a branch named `branch`, because a
    run of a branch of that name in another repository, such as a fork's "main", also
    matches the request.  If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        workflow: the id of a workflow of the repository, an integer such as 7, as the
            "workflow_id" of a workflow run gives it.
        branch: a branch name, such as "feature", as the "head_branch" of a workflow run
            gives it.
        head_repo: the GitHub slug of the repository that holds the branch, such as
            "ME/REPO", as the "full_name" of the "head_repository" of a workflow run
            gives it.
        created: a timestamp such as "2026-11-24T22:40:03Z", as the "created_at" of a
            workflow run gives it.
        head_sha: the SHA of a commit, such as "2b7f55687d...", as the "head_sha" of a
            workflow run gives it.

    Returns:
        At most LAST_SUCCESS_RUNS runs, latest first, each a dict parsed from the GitHub
        API's JSON, with keys such as "id", "status", "head_sha", and "head_repository".
    """
    result: list[dict[str, Any]] = []
    for page in range(1, LAST_SUCCESS_PAGES + 1):
        query = urllib.parse.urlencode(
            {
                "branch": branch,
                "created": f"<{created}",
                "per_page": LAST_SUCCESS_PAGE_SIZE,
                "page": page,
            }
        )
        runs = request_util.gh_api(f"repos/{repo}/actions/workflows/{workflow}/runs?{query}")[
            "workflow_runs"
        ]
        result += [
            r
            for r in runs
            if r.get("head_branch") == branch
            and (r.get("head_repository") or {}).get("full_name") == head_repo
            and r.get("head_sha") != head_sha
        ]
        if len(result) >= LAST_SUCCESS_RUNS or len(runs) < LAST_SUCCESS_PAGE_SIZE:
            break
    return tuple(result[:LAST_SUCCESS_RUNS])


def gha_last_success_line(
    repo: str,
    run_json: dict[str, Any],
    job: str,
    last_change: LineLastChange | None = None,
    overridden: OverriddenMethod | None = None,
) -> str | None:
    """Return the line that says at which earlier commit of a branch job `job` last succeeded.

    The branch is the head branch of `run_json` in its head repository, as for
    gha_newer_run.  This searches the runs that gha_earlier_branch_runs returns for the
    workflow of `run_json` and that branch, latest first, until a job named `job` of
    one of them succeeded.  The job's outcome at a run is its conclusion in the latest
    attempt of the run, even if the run has not completed; it is "running" for a run that
    has not completed if no job named `job` of the run has succeeded or failed.  Because
    gha_earlier_branch_runs caches the runs, this reads again the status of a run that
    had not completed when it was cached.  If `gh` fails, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for Rerunner.gha_cancellation.
        job: the name of a job of the run, such as "build".
        last_change: the commit that last changed the line of the job's error, as
            error_line_last_change returns it, or None if it is unknown.
        overridden: the overridden method that the job's error names, as the function
            overridden_method returns it, or None if the error names none.

    Returns:
        The line, as last_success_text returns it, followed, if `last_change` is not None,
        by the text that untested_change_text returns for `last_change`, if any, and then,
        whether or not `last_change` is None, by the text that merged_override_text returns
        for `overridden`, if any; or None if the run has no
        head branch, does not identify its head repository (as for a deleted fork, whose
        runs could not be told from those of another deleted fork), or has no earlier
        run.
    """
    branch = run_json.get("head_branch")
    head_repo = (run_json.get("head_repository") or {}).get("full_name")
    if not branch or not head_repo:
        return None
    runs = gha_earlier_branch_runs(
        repo,
        run_json["workflow_id"],
        branch,
        head_repo,
        run_json["created_at"],
        run_json["head_sha"],
    )
    ranks = list(LAST_SUCCESS_OUTCOMES)
    # For each commit, latest first, the job's outcome there, as for last_success_text.
    outcomes: dict[str, str] = {}
    # The commits of the runs in which the job failed, latest first.
    failures: list[str] = []
    for r in runs:
        # The cached run might have completed since gha_earlier_branch_runs read it.
        finished = r["status"] == "completed" or gha_run(repo, r["id"])["status"] == "completed"
        # gha_finished_run_jobs caches the jobs, so it is only for a run that has finished.
        jobs = (
            gha_finished_run_jobs(repo, r["id"]) if finished else gha_jobs(repo, r["id"], "latest")
        )
        # The conclusions of the jobs named `job` that have finished.
        conclusions = {j["conclusion"] for j in jobs if j["name"] == job and j.get("conclusion")}
        if "success" in conclusions:
            outcome = "success"
        elif conclusions & set(GITHUB_FAILED):
            outcome = "failure"
        elif not finished:
            outcome = "running"
        elif conclusions:
            outcome = "skipped"
        else:
            outcome = "absent"
        commit = r["head_sha"]
        if outcome == "success":
            # The commit might have appeared in a later run, so this moves it to the end.
            outcomes.pop(commit, None)
            outcomes[commit] = outcome
            break
        if outcome == "failure":
            failures.append(commit)
        if commit not in outcomes or ranks.index(outcome) < ranks.index(outcomes[commit]):
            outcomes[commit] = outcome
    # The earliest failure since the success, other than at the commit that succeeded.
    success = next(reversed(outcomes), None)
    first_failure = next((c for c in reversed(failures) if c != success), None)
    line = last_success_text(list(outcomes.items()), len(runs), first_failure)
    if line is not None and success is not None and outcomes[success] == "success":
        # A commit that a merge brought in after the first failure did not start the failure.
        merged_override = merged_override_text(
            overridden, success, first_failure or run_json["head_sha"]
        )
        if last_change is not None:
            # A run whose job was skipped, cancelled, absent, or still running did not
            # test its commit.
            tested = {run_json["head_sha"]} | {
                c for c, outcome in outcomes.items() if outcome in ("success", "failure")
            }
            line += untested_change_text(
                last_change,
                tested,
                success,
                first_failure,
                merged_change=merged_override != "",
            )
        line += merged_override
    return line


class MethodDeclaration(NamedTuple):
    """A declaration of a method in a Java source file, excluding the method's body.

    Attributes:
        start: the number of the declaration's first line, where the first line of the file
            is number 1.  It is the first of the consecutive lines, just before the line that
            holds the method's name, each of which holds only annotations, part of an
            annotation, or a comment that starts with "//".
        end: the number of the line that holds the "{" or ";" that ends the signature.
        text: the text from the start of line `start` through that "{" or ";", without each
            line that holds only a comment that starts with "//", such as
            "  void process(Tree tree) {".
    """

    start: int
    end: int
    text: str


def method_declarations(text: str, method: str) -> list[MethodDeclaration]:
    """Return each declaration of a method named `method` in `text`.

    This is a heuristic, not a parser.  It does not find a declaration whose return type is
    not on the same line as the method's name.  It returns every overload of the method.

    Args:
        text: the text of a Java source file.
        method: a method's name, such as "processPostconditions".

    Returns:
        The declarations, in the order in which they appear in `text`.
    """
    # A declaration has a return type before the method's name.  A line of a Javadoc comment
    # starts with "*" or "/".  The group "prefix" ends at the first use of the method's name,
    # because the method's body can be on the same line and can call the method.
    declaration_re = re.compile(
        r"\s*(?P<prefix>(?:[\w<][^=;\"]*?[\w>\]]|\w)\s+)" + re.escape(method) + r"\s*\("
    )
    lines = text.split("\n")
    # The lines with each annotation replaced by spaces, because an annotation's arguments
    # can contain "{", ";", "=", or a quotation mark.  Each column is the same as in `lines`.
    masked_lines = JAVA_ANNOTATION_RE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text).split("\n")
    result = []
    for i, masked_line in enumerate(masked_lines):
        name_match = declaration_re.match(masked_line)
        if not name_match or JAVA_NON_DECLARATION_RE.search(name_match["prefix"]):
            continue
        start = i
        # The preceding line is not blank, but it is blank without its annotations and comment.
        while (
            start > 0
            and lines[start - 1].strip()
            and not masked_lines[start - 1].partition("//")[0].strip()
        ):
            start -= 1
        end, column = i, len(lines[i])
        for j in range(i, len(lines)):
            # Text before the method's name, such as "class A {", does not end the signature.
            terminator = re.compile(r"[{;]").search(
                masked_lines[j], name_match.end() if j == i else 0
            )
            if terminator:
                end, column = j, terminator.end()
                break
        declaration = "\n".join(
            line
            for line in [*lines[start:end], lines[end][:column]]
            if not line.lstrip().startswith("//")
        )
        result.append(MethodDeclaration(start + 1, end + 1, declaration))
    return result


def might_change_declaration(commit: str, path: str, method: str) -> bool:
    """Return True unless `commit` leaves each declaration of a method as it was.

    Args:
        commit: the hash of a commit that has at most one parent, such as "b0033de4f5...".
        path: the name of a Java source file, relative to the repository's top-level
            directory, such as "src/A.java".
        method: a method's name, such as "processPostconditions".

    Returns:
        False if the file declares the method both in `commit` and in the parent of
        `commit`, and the text of the declarations is the same in both, as when `commit`
        changes only the body of a method whose body starts on the last line of the
        signature.  Otherwise True, as when the parent does not hold the file because
        `commit` renamed the file.
    """
    declarations = []
    for revision in (commit, f"{commit}^"):
        text = git_output(["cat-file", "blob", f"{revision}:{path}"])
        declarations.append([d.text for d in method_declarations(text or "", method)])
    after, before = declarations
    return not after or after != before


def merged_override_text(overridden: OverriddenMethod | None, success: str, failure: str) -> str:
    """Return the text that says which merged commits changed the declaration of `overridden`.

    A method that overrides `overridden` can become incorrect because a merge brought in a
    change to `overridden`, even if a commit of the branch itself wrote the line of the
    error.  A commit is a merged commit if `failure` does not descend from it through first
    parents.

    Args:
        overridden: the overridden method that a job's error names, as the function
            overridden_method returns it, or None if the error names none.
        success: the SHA of a commit at which the job succeeded, such as "2b7f55687d...".
        failure: the SHA of the earliest later commit at which the job failed, such as
            "95251ff41f...".

    Returns:
        "; merged commit HASH (SUBJECT) changed the overridden method CLASS.METHOD after that
        success, so it might have contributed to the error", where HASH is the first 10
        hexadecimal digits of the commit's hash, as in "; merged commit b0033de4f5 (Tolerate a
        missing tree) changed the overridden method CFAbstractTransfer.processPostconditions
        after that success, so it might have contributed to the error".  If there are several
        such commits, the text names each, latest first.  The result is the empty string if
        there is no such commit; if `overridden` is None; if the tree of `failure`, in the
        repository of the current directory, does not hold exactly one file named for the
        class, or if method_declarations finds no declaration of the method there, as for a
        method of a library; if git fails; or if the clone is shallow.
    """
    if overridden is None or git_output(["rev-parse", "--is-shallow-repository"]) != "false\n":
        return ""
    path = unique_tree_path(f"{overridden.class_name}.java", failure)
    top_level = git_output(["rev-parse", "--show-toplevel"])
    text = None if path is None else git_output(["cat-file", "blob", f"{failure}:{path}"])
    own = git_output(["rev-list", "--first-parent", f"{success}..{failure}"])
    if path is None or top_level is None or text is None or own is None:
        return ""
    declarations = method_declarations(text, overridden.method)
    if not declarations:
        return ""
    # `git log -L` resolves the file's name from the current directory.  The output also
    # holds diffs, so each line that describes a commit starts with a control character.
    output = git_output(
        [
            *("-C", top_level.rstrip("\n"), "log", "--no-merges", "--no-show-signature"),
            *("--no-color", "--format=%x01%H%x00%s"),
            # git does not report a commit that only deletes lines just before the range, such
            # as the declaration's first annotation, so each range starts one line early.
            *(f"-L{max(1, d.start - 1)},{d.end}:{path}" for d in declarations),
            f"{success}..{failure}",
        ]
    )
    own_commits = set(own.split())
    commits = [
        f"{hash_[:10]} ({subject})"
        for line in (output or "").split("\n")
        if line.startswith("\x01")
        for hash_, subject in [line[1:].split("\0", 1)]
        # A range also holds the line before the declaration, and its last line can hold part
        # of the method's body.
        if hash_ not in own_commits and might_change_declaration(hash_, path, overridden.method)
    ]
    if not commits:
        return ""
    noun, pronoun = ("commit", "it") if len(commits) == 1 else ("commits", "they")
    return (
        f"; merged {noun} {' and '.join(commits)} changed the overridden method"
        f" {overridden.class_name}.{overridden.method} after that success, so {pronoun} might"
        " have contributed to the error"
    )


def untested_change_text(
    last_change: LineLastChange,
    tested: set[str],
    success: str,
    first_failure: str | None,
    *,
    merged_change: bool = False,
) -> str:
    """Return the text that says that CI did not test the commit of `last_change` by itself.

    A push of several commits starts one run, of its last commit, so CI might never have
    tested by itself the pull request's commit that changed the line of an error.  Then
    that commit, rather than a later one such as a merge, likely caused the error.

    Args:
        last_change: the commit that last changed the line of a job's error, as
            error_line_last_change returns it.
        tested: the SHAs of the commits at which the job succeeded or failed in runs of
            its workflow for the branch, such as "2b7f55687d...", including the failed
            run's own commit.
        success: the SHA of the latest commit before the failed run's commit at which
            the job succeeded, such as "2b7f55687d...".
        first_failure: the SHA of the commit of the earliest run after `success` in which
            the job failed, such as "2b7f55687d...", or None if the job failed in no
            such run.
        merged_change: True if a commit that a merge brought in after `success` might have
            contributed to the error, as merged_override_text determines.

    Returns:
        "; commit HASH, which added line N, is not among the tested commits, and the job
        last succeeded without it, so that commit of the pull request, rather than a
        merged commit, likely caused the error", where HASH is the first 10 hexadecimal
        digits of the commit's hash and N is the line, as in "; commit 52cd104ef8, which
        added line 281, is not among the tested commits, and the job last succeeded
        without it, so that commit of the pull request, rather than a merged commit,
        likely caused the error"; " last changed " replaces " added " if the commit did
        not add the line.  If `merged_change`, the text instead ends with "so that commit
        of the pull request likely contributed to the error".  The result is the empty
        string if the in_base of
        `last_change` is True or None (None when no pull request's base branch is known,
        so that the commit might be one that a merge of another branch brought in), if
        `tested` holds the commit, or unless git, run in the current directory, finds
        that the commit is not an ancestor of commit `success` and, if `first_failure`
        is not None, that the commit is an ancestor of commit `first_failure`.  When the
        commit is an ancestor of `success`, the job succeeded with the commit's change,
        and the runs that `tested` comes from need not reach back to the commit.  When
        the commit is not an ancestor of `first_failure`, the job was failing before the
        commit, so the commit did not start the failure.
    """
    commit = last_change.commit
    if last_change.in_base is not False or commit in tested:
        return ""
    if git_is_ancestor(commit, success) is not False:
        return ""
    if first_failure is not None and git_is_ancestor(commit, first_failure) is not True:
        return ""
    verb = "added" if last_change.added else "last changed"
    conclusion = (
        " likely contributed to the error"
        if merged_change
        else ", rather than a merged commit, likely caused the error"
    )
    return (
        f"; commit {commit[:10]}, which {verb} line {last_change.line}, is not among the"
        " tested commits, and the job last succeeded without it, so that commit of the"
        f" pull request{conclusion}"
    )


@functools.cache
def gha_commit_runs(repo: str, workflow: int, commit: str) -> tuple[dict[str, Any], ...]:
    """Return the runs of `workflow` that tested `commit`.

    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        workflow: the id of a workflow of the repository, an integer such as 7, as the
            "workflow_id" of a workflow run gives it.
        commit: the full hash of a commit, such as "2b7f55687d...".

    Returns:
        The runs, each a dict parsed from the GitHub API's JSON, with keys such as "id",
        "status", and "event".  Each run is for an event that GITHUB_EVENTS_BUILDING_HEAD
        lists, because a run for another event, such as "pull_request", can build some
        commit other than `commit`.
    """
    query = urllib.parse.urlencode({"head_sha": commit, "per_page": 100})
    pages = request_util.gh_api(
        f"repos/{repo}/actions/workflows/{workflow}/runs?{query}", paginate=True
    )
    return tuple(
        run
        for page in pages
        for run in page["workflow_runs"]
        if run.get("event") in GITHUB_EVENTS_BUILDING_HEAD
    )


def gha_commit_job_outcome(repo: str, workflow: int, commit: str, job: str) -> str:
    """Return the outcome of the jobs named `job` in the runs of `workflow` that tested `commit`.

    The runs are those that gha_commit_runs returns.  Because gha_commit_runs caches the
    runs, this reads again the status of a run that had not completed when it was cached.
    If `gh` fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        workflow: the id of a workflow of the repository, an integer such as 7, as the
            "workflow_id" of a workflow run gives it.
        commit: the full hash of a commit, such as "2b7f55687d...".
        job: the name of a job of the workflow, such as "build".

    Returns:
        A key of LAST_SUCCESS_OUTCOMES:  "success" if such a job succeeded in the latest
        attempt of some run; otherwise "failure" if one failed; otherwise "running" if a
        run has not completed, even if GitHub does not list such a job in the run, because
        GitHub might not yet list a job that waits for another job; otherwise "skipped" if
        such a job was skipped or cancelled; otherwise "absent", as when no run of the
        workflow tested `commit`.
    """
    conclusions: set[str] = set()
    running = False
    for r in gha_commit_runs(repo, workflow, commit):
        # The cached run might have completed since gha_commit_runs read it.
        finished = r["status"] == "completed" or gha_run(repo, r["id"])["status"] == "completed"
        # gha_finished_run_jobs caches the jobs, so it is only for a run that has finished.
        jobs = (
            gha_finished_run_jobs(repo, r["id"]) if finished else gha_jobs(repo, r["id"], "latest")
        )
        conclusions |= {j["conclusion"] for j in jobs if j["name"] == job and j.get("conclusion")}
        running = running or not finished
    if "success" in conclusions:
        return "success"
    if conclusions & set(GITHUB_FAILED):
        return "failure"
    if running:
        return "running"
    return "skipped" if conclusions else "absent"


# For each outcome of a job at a commit, as gha_commit_job_outcome returns it, the words that
# gha_merge_parents_line uses for it.
MERGE_PARENT_OUTCOMES = {
    "success": "succeeded",
    "failure": "failed",
    "running": "is still running",
    "skipped": "was skipped or cancelled",
    # The job might have run for an event that GITHUB_EVENTS_BUILDING_HEAD does not list.
    "absent": "has no result",
}


def gha_merge_parents_line(repo: str, run_json: dict[str, Any], job: str) -> str | None:
    """Return the line that says how job `job` ended at each parent of a tested merge commit.

    A failure at a merge commit, when the job succeeded at a parent that the merge brought
    in, such as the head of another pull request's branch, often comes from an interaction
    between the merged changes, rather than from either branch's changes alone.  This finds
    the parents of the commit that `run_json` tested with git, in the repository of the
    current directory, and it asks GitHub for the runs of the workflow of `run_json` that
    tested each parent, as gha_commit_job_outcome does.  If `gh` fails, this raises one of
    request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for Rerunner.gha_cancellation.
        job: the name of a job of the run, such as "build".

    Returns:
        "the tested commit COMMIT is a merge; the job OUTCOME at its first parent PARENT
        and OUTCOME at its merged parent PARENT", with one " and OUTCOME at its merged parent
        PARENT" for each parent after the first, where each COMMIT and PARENT is the first
        SHORT_SHA_LENGTH hexadecimal digits of a hash and each OUTCOME is a value of
        MERGE_PARENT_OUTCOMES, as in "the tested commit 8a51f5a23 is a merge; the job has
        no result at its first parent 5045bb8e4 and succeeded at its merged parent
        4a27e3efb".  If the job succeeded at every parent, and it did not succeed at the
        tested commit in another run of the workflow, then ", so the merge, rather than
        either parent's changes alone, likely caused the failure" follows.  None if
        the run is for an event that GITHUB_EVENTS_BUILDING_HEAD does not list (so the
        run's head might not be the commit that it tested, as for "pull_request"), if the
        run names no commit, if git cannot find the commit, if the commit is not a merge,
        or if the job succeeded at no parent.
    """
    if run_json.get("event") not in GITHUB_EVENTS_BUILDING_HEAD:
        return None
    commit = run_json.get("head_sha")
    if not commit or not COMMIT_HASH_RE.fullmatch(commit):
        return None
    # Read the commit's parent headers, rather than run `git rev-list --parents`, which
    # omits the parents of a commit at the boundary of a shallow clone.
    output = git_output(["cat-file", "commit", commit])
    if output is None:
        return None
    parents = [
        fields[1]
        for fields in (line.split() for line in output.split("\n\n", 1)[0].splitlines())
        if len(fields) == 2 and fields[0] == "parent"
    ]
    if len(parents) < 2:
        return None
    outcomes = [
        gha_commit_job_outcome(repo, run_json["workflow_id"], parent, job) for parent in parents
    ]
    if "success" not in outcomes:
        return None
    parts = [
        f"{MERGE_PARENT_OUTCOMES[outcome]} at its {'first' if i == 0 else 'merged'} parent"
        f" {parent[:SHORT_SHA_LENGTH]}"
        for i, (parent, outcome) in enumerate(zip(parents, outcomes))
    ]
    line = (
        f"the tested commit {commit[:SHORT_SHA_LENGTH]} is a merge; the job {' and '.join(parts)}"
    )
    # If the job succeeded at the merge in another run, such as a "push" run when this run is
    # for "schedule", then the merge did not cause the failure.
    if (
        all(outcome == "success" for outcome in outcomes)
        and gha_commit_job_outcome(repo, run_json["workflow_id"], commit, job) != "success"
    ):
        line += (
            ", so the merge, rather than either parent's changes alone, likely caused the failure"
        )
    return line


def gha_failed_before_merge_line(
    repo: str, run_json: dict[str, Any], job: str, failure: ReportedFailure
) -> str | None:
    """Return the line that says that `job` failed the same way before the branch's latest merge.

    The merge is the latest one that git, in the repository of the current directory, finds
    by following first parents from the head commit of `run_json`.  This searches the runs
    that gha_earlier_branch_runs returns for the workflow and the head branch of `run_json`,
    latest first, until a job named `job` succeeded, or until one that did not fail
    transiently failed at a commit from before the merge (an ancestor of the merge's first
    parent).  In the latter case, this also searches the earlier runs of that commit, such as
    a "push" run when the failed job's run is for "pull_request", for a job named `job` that
    succeeded.  In a run that has not completed, this searches only for a success.  If `gh`
    fails, this raises one of request_util.REQUEST_ERRORS.

    Args:
        repo: a repository's GitHub slug, such as "ORG/REPO".
        run_json: a workflow run of the repository, as for Rerunner.gha_cancellation.
        job: the name of a job of the run, such as "build".
        failure: how the job failed in the run.

    Returns:
        "the job failed the same way at commit COMMIT, before merge commit MERGE", followed
        by the text that merge_absolved_text returns, where COMMIT and MERGE are each the
        first SHORT_SHA_LENGTH hexadecimal digits of a hash, if the search found no success
        and ended at a job whose outcome, as gha_compared_outcome returns it, is
        FAILED_THE_SAME_WAY.  If that job tested a merge of COMMIT into a base commit BASE
        that the merge's first parent does not contain, then ", tested merged into BASE,"
        follows COMMIT.  None if the search ended otherwise, if the run has no head branch or
        does not identify its head commit or its head repository, or if git finds no merge.
    """
    commit = run_json.get("head_sha")
    branch = run_json.get("head_branch")
    head_repo = (run_json.get("head_repository") or {}).get("full_name")
    if not branch or not head_repo or not commit or not COMMIT_HASH_RE.fullmatch(commit):
        return None
    hashes = git_output(
        [
            *("log", "-1", "--no-show-signature", "--first-parent", "--merges"),
            *("--format=%H %P", commit),
        ]
    )
    if not hashes:
        return None
    merge, first_parent, *merged_parents = hashes.split()
    # The latest run from before the merge in which the job failed the same way, and the id
    # of its job.
    failed: tuple[dict[str, Any], int] | None = None
    for r in gha_earlier_branch_runs(
        repo, run_json["workflow_id"], branch, head_repo, run_json["created_at"], commit
    ):
        if failed is not None and r["head_sha"] != failed[0]["head_sha"]:
            continue
        # The cached run might have completed since gha_earlier_branch_runs read it.
        finished = r["status"] == "completed" or gha_run(repo, r["id"])["status"] == "completed"
        # gha_finished_run_jobs caches the jobs, so it is only for a run that has finished.
        run_jobs = (
            gha_finished_run_jobs(repo, r["id"]) if finished else gha_jobs(repo, r["id"], "latest")
        )
        jobs = [j for j in run_jobs if j["name"] == job]
        if any(j.get("conclusion") == "success" for j in jobs):
            return None
        # Test the ancestor first, because gha_compared_outcome reads the job's log.
        if (
            failed is not None
            or not finished
            or git_is_ancestor(r["head_sha"], first_parent) is not True
        ):
            continue
        for j in jobs:
            outcome = gha_compared_outcome(repo, r["id"], j, failure)
            if outcome == FAILED_THE_SAME_WAY:
                failed = (r, j["id"])
                break
            if outcome is not None:
                return None
    if failed is None:
        return None
    failed_run, failed_job = failed
    failed_commit = failed_run["head_sha"]
    tested = f"commit {failed_commit[:SHORT_SHA_LENGTH]}"
    if failed_run.get("event") in GITHUB_EVENTS_BUILDING_HEAD:
        # The job tested nothing that the merge brought in.
        base = first_parent
    else:
        base = gha_merged_base(repo, failed_job, failed_commit)
        if base is not None and git_is_ancestor(base, first_parent) is not True:
            tested += f", tested merged into {base[:SHORT_SHA_LENGTH]}"
    return (
        f"the job {FAILED_THE_SAME_WAY} at {tested}, before merge commit"
        f" {merge[:SHORT_SHA_LENGTH]}{merge_absolved_text(base, first_parent, merged_parents)}"
    )


def merge_absolved_text(base: str | None, first_parent: str, merged_parents: list[str]) -> str:
    """Return the text that says which commits of a merge likely did not cause a failure.

    The failure also occurred before the merge, in a job that tested a merge of some
    ancestor of `first_parent` into `base`.  If `base` contains a commit that the later
    merge brought in, then that commit might have caused both failures.  git runs in the
    repository of the current directory, as for git_is_ancestor.

    Args:
        base: the full hash of a commit, such as "95251ff41f...", or None if it is unknown.
        first_parent: the full hash of the first parent of the later merge.
        merged_parents: the full hash of each other parent of the later merge.

    Returns:
        ", so that merge likely did not cause the failure" if `first_parent` contains
        `base`.  Otherwise, ", so the commits after BASE that the merge brought in likely did
        not cause the failure", where BASE is the first SHORT_SHA_LENGTH hexadecimal digits
        of `base`, if a commit in `merged_parents` is a descendant of `base` other than
        `base` itself.  Otherwise, including when `base` is None or git cannot tell, the
        empty string.
    """
    if base is None:
        return ""
    if git_is_ancestor(base, first_parent):
        return ", so that merge likely did not cause the failure"
    if any(parent != base and git_is_ancestor(base, parent) for parent in merged_parents):
        return (
            f", so the commits after {base[:SHORT_SHA_LENGTH]} that the merge brought in likely"
            " did not cause the failure"
        )
    return ""


###########################################################################
### Main routine
###


def positive_integer(text: str) -> int:
    """Return the positive integer that the given text denotes, for argparse.

    If text does not denote a positive integer, this raises argparse.ArgumentTypeError.

    Args:
        text: a command-line argument, such as "3".

    Returns:
        The integer.
    """
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        msg = f"requires a positive number: {text}"
        raise argparse.ArgumentTypeError(msg)
    return value


def write_failed_steps(file: str, failed_steps: list[JobStep]) -> None:
    """Write `failed_steps` to `file`, as JSON.

    The JSON is a list with one object for each failed step, with keys "job", "url",
    "step", "shell", "script", "timed_out", and "last_lines", as in {"job": "build", "url":
    "https://github.com/ORG/REPO/actions/runs/123/job/456", "step": "Run ./gradlew build",
    "shell": "/usr/bin/bash -e {0}", "script": "./gradlew build", "timed_out": false,
    "last_lines": null}.
    The value of each key is as for the attribute of JobStep or of FailedStep, with null
    for None.  If the file cannot be written, this exits the program.

    Args:
        file: the name of a file.
        failed_steps: failed steps, as Rerunner.failed_steps holds them.
    """
    try:
        Path(file).write_text(
            json.dumps(
                [{"job": s.job, "url": s.url, **s.failed._asdict()} for s in failed_steps],
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError as e:
        sys.exit(f"{PROGRAM}: cannot write {file}: {e}")


def main() -> int:
    """Rerun, or with --classify classify, according to the command line.

    Returns:
        The exit status.
    """
    # A caller that finds no --failed-steps-file knows that this command stopped before
    # writing it, and it does not read the failed steps of an earlier invocation.  This
    # removes the file before any other check, even of the other arguments, can stop this
    # command.
    failed_steps_parser = argparse.ArgumentParser(prog=PROGRAM, add_help=False)
    failed_steps_parser.add_argument("--failed-steps-file")
    failed_steps_file = failed_steps_parser.parse_known_args()[0].failed_steps_file
    if failed_steps_file is not None:
        try:
            Path(failed_steps_file).unlink(missing_ok=True)
        except OSError as e:
            sys.exit(f"{PROGRAM}: cannot remove {failed_steps_file}: {e}")

    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description=__doc__.splitlines()[0] if __doc__ else None,
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="report but do not rerun")
    parser.add_argument(
        "--max-attempts",
        type=positive_integer,
        default=3,
        help="the most runs of a job, not counting a run whose runner failed",
    )
    parser.add_argument(
        "--only-if-all-transient",
        action="store_true",
        help="for each argument, rerun nothing unless every failed or cancelled job is to be rerun",
    )
    parser.add_argument(
        "--stop-if-not-transient",
        action="store_true",
        help="with --only-if-all-transient, for each argument, examine no job after one that"
        " did not fail transiently",
    )
    parser.add_argument(
        "--exit-3-if-reran", action="store_true", help="exit with status 3 if a job was rerun"
    )
    parser.add_argument(
        "--exit-4-if-not-transient",
        action="store_true",
        help="exit with status 4 if some job did not fail transiently",
    )
    parser.add_argument(
        "--exit-5-if-blocked",
        action="store_true",
        help="exit with status 5 if a job was not rerun because its pull request is blocked",
    )
    parser.add_argument(
        "--exit-6-if-no-pr",
        action="store_true",
        help="exit with status 6 if a branch has no pull request",
    )
    parser.add_argument(
        "--exit-7-if-outage",
        action="store_true",
        help="exit with status 7 if a job was not rerun because of a service outage",
    )
    parser.add_argument(
        "--exit-8-if-default-branch-fails",
        action="store_true",
        help="exit with status 8 if some job did not fail transiently and each such job"
        " failed the same way on the default branch",
    )
    parser.add_argument(
        "--exit-9-if-only-runners-failed",
        action="store_true",
        help="exit with status 9 if some job's runner failed and no job failed for another reason",
    )
    parser.add_argument(
        "--after-outage",
        action="store_true",
        help="rerun even a job that failed because of a service outage; use this after the"
        " outage ends",
    )
    parser.add_argument(
        "--failed-steps-file",
        metavar="FILE",
        help="write to FILE, as JSON, the failed steps of each job that did not fail"
        " transiently, and the scripts that they ran",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="for each failed or cancelled job to rerun, print the evidence for rerunning"
        " it, such as a line of its log",
    )
    parser.add_argument(
        "--classify", action="store_true", help="classify log files; contact no CI server"
    )
    parser.add_argument("args", nargs="*", metavar="PR | BRANCH | URL | LOG-FILE")
    args = parser.parse_args()
    if args.stop_if_not_transient and not args.only_if_all_transient:
        parser.error("--stop-if-not-transient requires --only-if-all-transient")
    if args.stop_if_not_transient and args.exit_8_if_default_branch_fails:
        parser.error("--exit-8-if-default-branch-fails cannot be used with --stop-if-not-transient")
    if args.classify and args.failed_steps_file is not None:
        parser.error("--failed-steps-file cannot be used with --classify")

    if args.classify:
        return classify(args.args)

    if shutil.which("gh") is None:
        sys.exit(f"{PROGRAM}: requires the gh command")
    rerunner = Rerunner(
        args.dry_run,
        args.max_attempts,
        args.only_if_all_transient,
        args.stop_if_not_transient,
        records_failed_steps=args.failed_steps_file is not None,
        verbose=args.verbose,
        after_outage=args.after_outage,
    )
    try:
        if not args.args:
            rerunner.pr_rerun_failed()
            rerunner.rerun_deferred()
        for arg in args.args:
            if not rerunner.url_rerun_failed(arg):
                rerunner.pr_rerun_failed(arg)
            rerunner.rerun_deferred()
        rerunner.print_shared_rejections()
        rerunner.print_shared_error_messages()
    finally:
        rerunner.prefetcher.close()
    if args.failed_steps_file is not None:
        write_failed_steps(args.failed_steps_file, rerunner.failed_steps or [])
    if args.exit_3_if_reran and rerunner.reran:
        return 3
    if (
        args.exit_8_if_default_branch_fails
        and rerunner.real_failure
        and not rerunner.other_real_failure
        and not rerunner.unexamined
    ):
        return 8
    if args.exit_4_if_not_transient and rerunner.real_failure:
        return 4
    if args.exit_5_if_blocked and rerunner.withheld and not rerunner.unexamined:
        return 5
    if args.exit_6_if_no_pr and rerunner.no_pr:
        return 6
    if args.exit_7_if_outage and rerunner.outage and not rerunner.unexamined:
        return 7
    if (
        args.exit_9_if_only_runners_failed
        and rerunner.runner_failure
        and not rerunner.other_transient_failure
        and not rerunner.real_failure
        and not rerunner.other_real_failure
        and not rerunner.outage
        and not rerunner.unexamined
    ):
        return 9
    return rerunner.status


if __name__ == "__main__":
    sys.exit(main())
