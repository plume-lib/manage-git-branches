#!/bin/sh

# Tests that `fix-renovate-prs` runs Claude for each failing Renovate pull
# request, pushes Claude's fixes, comments when Claude reports that the CI
# cannot pass, skips the pull requests that it should skip, and lists, last,
# the pull requests that it acted on.  It also tests how `fix-renovate-prs`
# brings an existing directory to a pull request's head commit, and that it
# does not pull in the clone where it makes a new directory.
#
# Usage:
#   tests/test-fix-renovate-prs.sh
#
# The status code is 0 if all the tests pass, and nonzero otherwise.
#
# A fake `gh` and a fake `claude` stand in for GitHub and for the AI agent, so
# the test needs no network.  The fake `gh` applies each `--jq` filter with
# `jq`, so that the script's filters are tested too; the test is skipped if
# `jq` is not installed.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
FIX_RENOVATE_PRS="${TESTS_DIR}/../fix-renovate-prs"

. "${TESTS_DIR}/lib-git-test-env.sh"
# shellcheck source=common-test-functions.sh
. "${TESTS_DIR}/common-test-functions.sh"

if ! command -v jq > /dev/null 2>&1; then
  echo "${SCRIPT_NAME}: skipping, because jq is not installed"
  exit 0
fi

status=0

fail() {
  echo "${SCRIPT_NAME}: FAILED: $*" >&2
  status=1
}

if ! work="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")" || [ -z "${work}" ]; then
  echo "${SCRIPT_NAME}: cannot create a temporary directory" >&2
  exit 1
fi
# The process id of the stand-in AI agent while it runs.
agent_pid=''
# shellcheck disable=SC2329 # Is called from traps.
cleanup() {
  if [ -n "${agent_pid}" ]; then
    kill "${agent_pid}" 2> /dev/null || true
  fi
  rm -rf "${work}"
}
trap cleanup EXIT
trap 'cleanup; trap - INT; kill -s INT "$$"' INT
trap 'cleanup; trap - TERM; kill -s TERM "$$"' TERM
work="$(CDPATH='' cd -- "${work}" && pwd -P)"

sanitize_git_env "${work}"

# The GitHub repository someone/proj is the bare repository
# ${work}/remote/proj.git.  The clones' remote names GitHub, and
# `url.BASE.insteadOf` maps it to the bare repository.
remote="${work}/remote/proj.git"
git init -q --bare -b main "${remote}"
git config --global url."${remote}".insteadOf https://github.com/someone/proj
seed="${work}/seed"
git init -q -b main "${seed}"
git -C "${seed}" remote add origin https://github.com/someone/proj
echo "version 1" > "${seed}/deps"
git -C "${seed}" add deps
git -C "${seed}" commit -q -m "Initial commit"
git -C "${seed}" push -q origin main

# Usage: renovate_branch NAME
# Pushes a branch renovate/NAME, whose commit updates the dependencies, and
# prints its commit.
renovate_branch() {
  git -C "${seed}" checkout -q -b "renovate/$1" main
  echo "version 2 for $1" > "${seed}/deps"
  git -C "${seed}" commit -q -a -m "Update dependencies for $1"
  git -C "${seed}" push -q origin "renovate/$1"
  git -C "${seed}" rev-parse HEAD
}
oid_fixable="$(renovate_branch fixable)"
oid_impossible="$(renovate_branch impossible)"
oid_reported="$(renovate_branch reported)"
oid_running="$(renovate_branch running)"
oid_passing="$(renovate_branch passing)"
oid_rerun="$(renovate_branch rerun)"
oid_diverged="$(renovate_branch diverged)"
oid_nocommit="$(renovate_branch nocommit)"
oid_rewritten="$(renovate_branch rewritten)"
oid_resumed="$(renovate_branch resumed)"
oid_untracked="$(renovate_branch untracked)"
oid_runfix="$(renovate_branch runfix)"

scan="${work}/scan"
mkdir "${scan}"
git clone -q https://github.com/someone/proj "${scan}/proj"
# A branch directory of the same repository, which is not chosen to make new
# branch directories in.
git -C "${scan}/proj" worktree add -q -b feature "${scan}/proj-branch-feature"
# Usage: branch_directory NAME
# Makes the directory for the branch renovate/NAME, at the pull request's
# head commit.
branch_directory() {
  git -C "${scan}/proj" worktree add -q --track -b "renovate/$1" \
    "${scan}/proj-branch-renovate-$1" "origin/renovate/$1"
}
# A directory for the branch renovate/diverged whose HEAD has diverged from
# the pull request, with a commit that the pull request never had.
branch_directory diverged
git -C "${scan}/proj-branch-renovate-diverged" reset -q --hard origin/main
git -C "${scan}/proj-branch-renovate-diverged" commit -q --allow-empty -m "Local commit"
# A directory for the branch renovate/rewritten at a commit that Renovate then
# replaced, so that the directory has no commit that the branch never had.
branch_directory rewritten
git -C "${seed}" checkout -q renovate/rewritten
git -C "${seed}" commit -q --amend -m "Update dependencies for rewritten, again"
git -C "${seed}" push -q -f origin renovate/rewritten
oid_rewritten="$(git -C "${seed}" rev-parse HEAD)"
# A directory for the branch renovate/resumed with a commit, on top of the pull
# request's head, that an earlier run did not push.
branch_directory resumed
git -C "${scan}/proj-branch-renovate-resumed" commit -q --allow-empty -m "Earlier fix"
# A commit on main that the clone proj does not have, which a pull in proj
# would bring in.
git -C "${seed}" checkout -q main
echo "news" > "${seed}/news"
git -C "${seed}" add news
git -C "${seed}" commit -q -m "News"
git -C "${seed}" push -q origin main
proj_head="$(git -C "${scan}/proj" rev-parse HEAD)"

# Usage: check_run CONCLUSION NAME
# Prints a check run named NAME, as the GitHub API's JSON describes it, whose
# conclusion is CONCLUSION, or that has not finished if CONCLUSION is "null".
check_run() {
  if [ "$1" = null ]; then
    status=IN_PROGRESS
    conclusion=null
  else
    status=COMPLETED
    conclusion="\"$1\""
  fi
  echo "{\"__typename\": \"CheckRun\", \"name\": \"$2\", \"detailsUrl\": \"https://example.com/$2\", \"status\": \"${status}\", \"conclusion\": ${conclusion}}"
}
success="$(check_run SUCCESS lint)"
failure="$(check_run FAILURE build)"
startup_failure="$(check_run STARTUP_FAILURE setup)"
approval="$(check_run ACTION_REQUIRED deploy)"
running="$(check_run null build)"
cancelled="$(check_run CANCELLED deploy)"
error_status='{"__typename": "StatusContext", "context": "legacy", "targetUrl": "https://example.com/legacy", "state": "ERROR"}'

# Usage: pr NUMBER NAME OID CHECKS [CROSS]
# Prints a pull request, as the GitHub API's JSON describes it, from the
# branch renovate/NAME, whose head is OID and whose checks are CHECKS, a
# comma-separated list.  CROSS is "true" if the pull request is from a fork.
pr() {
  echo "{\"url\": \"https://github.com/someone/proj/pull/$1\", \"headRefName\": \"renovate/$2\", \"headRefOid\": \"$3\", \"isCrossRepository\": ${5:-false}, \"statusCheckRollup\": [$4]}"
}
mkdir -p "${work}/bin" "${work}/pr" "${work}/posted"
# Usage: pr_list
# Writes the list of pull requests for `gh pr list`.
pr_list() {
  {
    echo "["
    pr 1 fixable "${oid_fixable}" "${success}, ${failure}"
    echo ","
    pr 2 impossible "${oid_impossible}" "${error_status}, ${cancelled}"
    echo ","
    pr 3 reported "${oid_reported}" "${failure}"
    echo ","
    pr 4 running "${oid_running}" "${failure}, ${running}"
    echo ","
    pr 5 passing "${oid_passing}" "${success}, ${cancelled}"
    echo ","
    pr 6 rerun "${oid_rerun}" "${failure}"
    echo ","
    pr 7 diverged "${oid_diverged}" "${failure}"
    echo ","
    pr 8 nocommit "${oid_nocommit}" "${failure}"
    echo ","
    pr 9 forked 0000000000000000000000000000000000000000 "${failure}" true
    echo ","
    pr 10 rewritten "${oid_rewritten}" "${failure}"
    echo ","
    pr 11 resumed "${oid_resumed}" "${failure}"
    echo ","
    pr 12 approval 0000000000000000000000000000000000000000 "${failure}, ${approval}"
    echo ","
    pr 13 untracked "${oid_untracked}" "${failure}"
    echo ","
    pr 15 runfix "${oid_runfix}" "${failure}, ${running}"
    echo "]"
  } > "${work}/pr-list.json"
}
pr_list
# Usage: pr_view NUMBER CHECKS [COMMENT]
# Records what `gh pr view` says about pull request NUMBER:  that it is open,
# that its checks are CHECKS, and that its only comment, if any, is COMMENT.
pr_view() {
  if [ -n "${3:-}" ]; then
    comments="[{\"body\": $(printf '%s' "$3" | jq -R -s .)}]"
  else
    comments="[]"
  fi
  # `printf` rather than `echo`, which in some shells, such as dash, would
  # interpret the backslashes in ${comments}.
  printf '{"state": "OPEN", "statusCheckRollup": [%s], "comments": %s}\n' "$2" "${comments}" \
    > "${work}/pr/$1.json"
}
pr_view 1 "${success}, ${failure}, ${startup_failure}"
pr_view 2 "${error_status}" "An unrelated comment"
pr_view 4 "${failure}, ${running}"
pr_view 3 "${failure}" "Explanation
<!-- fix-renovate-prs: CI cannot pass at ${oid_reported} -->"
# GitHub does not yet show the rerun of pull request 6's failed check.
pr_view 6 "${failure}"
pr_view 7 "${failure}"
pr_view 8 "${failure}"
pr_view 10 "${failure}"
pr_view 11 "${failure}"
pr_view 13 "${failure}"
pr_view 15 "${failure}, ${running}"

# The fake `gh` appends its arguments to ${work}/gh.log.  `gh pr list` prints
# ${work}/pr-list.json and `gh pr view URL` prints ${work}/pr/NUMBER.json,
# each filtered by the `--jq` filter, if any.  `gh repo view` fails, because
# `fix-renovate-prs` finds the directory that pushes to a pull request's branch
# from the clones' configuration, without asking GitHub.
# `gh pr comment URL --body-file FILE` copies FILE to ${work}/posted/NUMBER.
#
# The rest serves `rerun-failed-ci`.  `gh pr checks URL` prints no checks,
# except for pull request 6, whose failed check is GitHub Actions workflow
# run 60, pull request 15, whose failed check is run 150, and pull request
# 16, whose failed check is run 160.  Run 60's one job, 61, failed
# transiently.  Run 150 is in progress, and its job 151 did not fail
# transiently.  Run 160's one job, 161, failed because of a service outage.
# Like `gh`, `gh run view` prints no log of a job of
# run 150, because the run is in progress; the GitHub API serves the steps
# and the whole log of job 151.  `gh run rerun` appends its arguments to
# ${work}/reruns.
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
case "\$1" in
  api)
    for arg; do path="\${arg}"; done
    case "\${path}" in
      */actions/runs/60) echo '{"name": "ci", "status": "completed", "conclusion": "failure"}' ;;
      */actions/runs/60/jobs*) echo '[{"jobs": [{"id": 61, "name": "build", "status": "completed", "conclusion": "failure", "started_at": "2026-01-01T00:00:00Z"}]}]' ;;
      */actions/runs/160) echo '{"name": "ci", "status": "completed", "conclusion": "failure"}' ;;
      */actions/runs/160/jobs*) echo '[{"jobs": [{"id": 161, "name": "build", "status": "completed", "conclusion": "failure", "started_at": "2026-01-01T00:00:00Z"}]}]' ;;
      */check-runs/61/annotations* | */check-runs/151/annotations* | */check-runs/161/annotations*) echo '[[]]' ;;
      */actions/runs/150) echo '{"name": "ci", "status": "in_progress", "conclusion": null}' ;;
      */actions/runs/150/jobs*) echo '[{"jobs": [{"id": 151, "name": "build", "status": "completed", "conclusion": "failure", "started_at": "2026-01-01T00:00:00Z"}, {"id": 152, "name": "test", "status": "in_progress", "conclusion": null}]}]' ;;
      */actions/jobs/151) echo '{"id": 151, "status": "completed", "conclusion": "failure", "steps": [{"name": "compile", "conclusion": "failure", "started_at": "2026-01-01T00:00:01Z", "completed_at": "2026-01-01T00:00:01Z"}]}' ;;
      */actions/jobs/151/logs) echo '2026-01-01T00:00:01.0000000Z error: cannot find symbol' ;;
      *) echo "unexpected gh api request: \${path}" >&2; exit 1 ;;
    esac
    exit 0
    ;;
  run)
    case "\$2" in
      view)
        case "\$*" in
          *"--job 151"*)
            echo "run 150 is still in progress; logs will be available when it is complete" >&2
            exit 1
            ;;
          *160* | *161*) printf 'build\tstep\t<title>Adoptium API temporarily offline</title>\n' ;;
          *) printf 'build\tstep\tConnection reset by peer\n' ;;
        esac
        ;;
      rerun) printf '%s\n' "\$*" >> "${work}/reruns" ;;
      *) echo "unexpected gh command: \$*" >&2; exit 1 ;;
    esac
    exit 0
    ;;
esac
cmd="\$1 \$2"
shift 2
filter=""
url=""
body=""
while [ "\$#" -ne 0 ]; do
  case "\$1" in
    --jq) filter="\$2"; shift 2 ;;
    --body-file) body="\$2"; shift 2 ;;
    -R | --app | --state | --limit | --json) shift 2 ;;
    https://*) url="\$1"; shift ;;
    *) shift ;;
  esac
done
number="\${url##*/}"
case "\${cmd}" in
  'pr list') json="\$(cat "${work}/pr-list.json")" ;;
  'pr view') json="\$(cat "${work}/pr/\${number}.json")" || exit 1 ;;
  'pr checks')
    if [ "\${number}" = 6 ]; then
      json='[{"name": "build", "bucket": "fail", "state": "FAILURE", "link": "https://github.com/someone/proj/actions/runs/60/job/61"}]'
    elif [ "\${number}" = 15 ]; then
      json='[{"name": "build", "bucket": "fail", "state": "FAILURE", "link": "https://github.com/someone/proj/actions/runs/150/job/151"}]'
    elif [ "\${number}" = 16 ]; then
      json='[{"name": "build", "bucket": "fail", "state": "FAILURE", "link": "https://github.com/someone/proj/actions/runs/160/job/161"}]'
    else
      json='[]'
    fi
    ;;
  'pr comment') cp "\${body}" "${work}/posted/\${number}"; exit 0 ;;
  *) echo "unexpected gh command: \${cmd}" >&2; exit 1 ;;
esac
if [ -n "\${filter}" ]; then
  printf '%s\n' "\${json}" | jq -r "\${filter}"
else
  printf '%s\n' "\${json}"
fi
EOF
# The fake `claude` appends the name of its directory and its arguments to
# ${work}/claude.log, and copies its instructions to
# ${work}/prompt.BRANCHDIR.  What it does depends on its directory's branch,
# renovate/NAME:  for "fixable", "rewritten", and "runfix", it commits a fix and reports
# FIXED; for "impossible", it commits a partial fix and reports IMPOSSIBLE;
# for "nocommit" and "resumed", it reports FIXED without committing; for
# "untracked", it commits a fix but not the new file that the fix needs, and
# reports FIXED.  It reports with Markdown
# emphasis, blank lines, and a carriage return, as Claude might.  It answers
# the check of `agent_ready` that it can run, which it logs in
# ${work}/claude-ready.log instead.
cat > "${work}/bin/claude" << EOF
#!/bin/sh
case "\$*" in
  *--no-session-persistence*)
    echo ready >> "${work}/claude-ready.log"
    echo OK
    exit 0
    ;;
esac
dir="\$(basename -- "\$(pwd)")"
echo "\${dir} \$*" >> "${work}/claude.log"
cat > "${work}/prompt.\${dir}"
outcome="\$(sed -n -e 's/^\* Finally, write the file \(.*\)\.  Its first line.*/\1/p' "${work}/prompt.\${dir}")"
case "\$(git symbolic-ref --short HEAD)" in
  renovate/fixable | renovate/rewritten | renovate/runfix)
    echo "fixed" >> deps
    git commit -q -a -m "Fix the build"
    printf '\n**FIXED** \r\nThe build needed a fix.\n' > "\${outcome}"
    ;;
  renovate/impossible)
    echo "partly fixed" >> deps
    git commit -q -a -m "Partial fix"
    printf '\n# IMPOSSIBLE\nThe new version has a bug.\n' > "\${outcome}"
    ;;
  renovate/untracked)
    echo "fixed" >> deps
    echo "needed" > needed
    git commit -q -a -m "Fix the build"
    printf 'FIXED\nThe build needed a new file.\n' > "\${outcome}"
    ;;
  renovate/nocommit | renovate/resumed)
    printf 'FIXED\nNothing to do.\n' > "\${outcome}"
    ;;
esac
EOF
chmod +x "${work}/bin/gh" "${work}/bin/claude"
PATH="${work}/bin:${PATH}"
export PATH

if output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"; then
  fail "the exit status is 0 although some pull requests could not be handled: ${output}"
fi

# Claude runs once each for the pull requests that it should handle, in the
# order of the pull requests, with every permission.
expected="proj-branch-renovate-fixable -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-impossible -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-nocommit -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-rewritten -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-resumed -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-untracked -p --permission-mode bypassPermissions --session-id
proj-branch-renovate-runfix -p --permission-mode bypassPermissions --session-id"
actual="$(sed -e 's/ [0-9a-f-]*$//' "${work}/claude.log")"
if [ "${actual}" != "${expected}" ]; then
  fail "claude ran:
${actual}
not:
${expected}"
fi
# Whether claude is ready to run is checked once, for all of them.
if [ "$(cat "${work}/claude-ready.log")" != ready ]; then
  fail "expected one check that claude is ready to run, but got: $(cat "${work}/claude-ready.log" 2> /dev/null)"
fi
case "$(cat "${work}/prompt.proj-branch-renovate-fixable")" in
  *"https://github.com/someone/proj/pull/1"*"  build: https://example.com/build
  setup: https://example.com/setup
"*) ;;
  *) fail "the instructions do not name the pull request and its failed checks: $(cat "${work}/prompt.proj-branch-renovate-fixable")" ;;
esac
case "$(cat "${work}/prompt.proj-branch-renovate-fixable")" in
  *"lint"* | *"earlier attempt"* | *"had not finished"*) fail "the instructions name a check that passed, earlier commits, or running checks" ;;
esac
# For a pull request with a check that is still running, Claude runs because
# a job did not fail transiently, and it is told about the running checks.
case "$(cat "${work}/prompt.proj-branch-renovate-runfix")" in
  *"  build: https://example.com/build
"*"Some other checks had not finished when you started."*) ;;
  *) fail "the instructions do not mention the running checks: $(cat "${work}/prompt.proj-branch-renovate-runfix")" ;;
esac
# Claude is told which jobs did not fail transiently, because the check of such
# a job might still be running and thus not be among the failed checks.
case "$(cat "${work}/prompt.proj-branch-renovate-runfix")" in
  *"These CI jobs need a fix"*"
  build: https://github.com/someone/proj/actions/runs/150/job/151
"*) ;;
  *) fail "the instructions do not name the job that needs a fix: $(cat "${work}/prompt.proj-branch-renovate-runfix")" ;;
esac
case "$(cat "${work}/prompt.proj-branch-renovate-fixable")" in
  *"These CI jobs need a fix"*) fail "the instructions mention jobs that need a fix, but rerun-failed-ci reported none" ;;
esac
case "$(cat "${work}/prompt.proj-branch-renovate-resumed")" in
  *"earlier attempt"*"git log ${oid_resumed}..HEAD"*) ;;
  *) fail "the instructions do not mention the earlier commits: $(cat "${work}/prompt.proj-branch-renovate-resumed")" ;;
esac

# The transient failure is rerun, and the pull request is then skipped,
# although GitHub still shows the failure.
if [ "$(cat "${work}/reruns" 2> /dev/null)" != "run rerun --repo someone/proj --failed 60" ]; then
  fail "the reruns are: $(cat "${work}/reruns" 2> /dev/null)"
fi

# The new directory was made without pulling in proj.
if [ "$(git -C "${scan}/proj" rev-parse HEAD)" != "${proj_head}" ]; then
  fail "proj was pulled"
fi

# The fixes are pushed, on top of the pull requests' head commits; nothing
# else is.
for name in fixable rewritten runfix; do
  oid="$(eval "printf '%s' \"\${oid_${name}}\"")"
  if [ "$(git -C "${remote}" log -1 --format='%s %P' "renovate/${name}")" != "Fix the build ${oid}" ]; then
    fail "the fix of renovate/${name} was not pushed on top of ${oid}"
  fi
done
if [ "$(git -C "${remote}" log -1 --format='%s %P' renovate/resumed)" != "Earlier fix ${oid_resumed}" ]; then
  fail "the earlier fix of renovate/resumed was not pushed"
fi
for name in impossible nocommit diverged untracked; do
  oid="$(eval "printf '%s' \"\${oid_${name}}\"")"
  if [ "$(git -C "${remote}" rev-parse "renovate/${name}")" != "${oid}" ]; then
    fail "renovate/${name} was pushed"
  fi
done

# Claude's explanation is posted, with the marker, for the impossible one only.
if [ "$(ls "${work}/posted")" != 2 ]; then
  fail "comments were posted on: $(ls "${work}/posted")"
fi
case "$(cat "${work}/posted/2" 2> /dev/null)" in
  *"The new version has a bug."*"<!-- fix-renovate-prs: CI cannot pass at ${oid_impossible} -->") ;;
  *) fail "the comment is: $(cat "${work}/posted/2" 2> /dev/null)" ;;
esac

case "${output}" in
  *"skipping https://github.com/someone/proj/pull/3, whose CI was reported impossible to fix at ${oid_reported}"*) ;;
  *) fail "the output does not report the pull request that was reported impossible: ${output}" ;;
esac
case "${output}" in
  *"skipping https://github.com/someone/proj/pull/4, whose CI is running"*) ;;
  *) fail "the output does not report the running pull request: ${output}" ;;
esac
case "${output}" in
  *"skipping https://github.com/someone/proj/pull/12, whose CI waits for a human to act"*) ;;
  *) fail "the output does not report the pull request that waits for approval: ${output}" ;;
esac
case "${output}" in
  *"pull/5"* | *"pull/9"*) fail "the output mentions a passing pull request or one from a fork: ${output}" ;;
esac

# The report is last, and lists each pull request in its group.
expected="Reran transiently failed or cancelled CI jobs; run fix-renovate-prs again after CI finishes:
https://github.com/someone/proj/pull/6  ${scan}/proj-branch-renovate-rerun (not made yet)
Could not handle; a human must look:
https://github.com/someone/proj/pull/7  ${scan}/proj-branch-renovate-diverged has diverged from the pull request's head commit ${oid_diverged}, and it has commits that the pull request's branch never had; move them onto ${oid_diverged}, or remove ${scan}/proj-branch-renovate-diverged with git-remove-branch-directory
https://github.com/someone/proj/pull/8  claude reported a fix but committed nothing in ${scan}/proj-branch-renovate-nocommit
https://github.com/someone/proj/pull/13  claude reported a fix but left new files uncommitted in ${scan}/proj-branch-renovate-untracked:
needed
Commented that CI cannot pass; review the comments:
https://github.com/someone/proj/pull/2  ${scan}/proj-branch-renovate-impossible (1 unpushed commits)
Pushed fixes; review them:
https://github.com/someone/proj/pull/1  ${scan}/proj-branch-renovate-fixable
https://github.com/someone/proj/pull/10  ${scan}/proj-branch-renovate-rewritten
https://github.com/someone/proj/pull/11  ${scan}/proj-branch-renovate-resumed
https://github.com/someone/proj/pull/15  ${scan}/proj-branch-renovate-runfix"
if [ "$(printf '%s\n' "${output}" | tail -n 14)" != "${expected}" ]; then
  fail "the report is:
$(printf '%s\n' "${output}" | tail -n 14)
not:
${expected}"
fi

# The ref refs/fix-renovate-prs/BRANCH keeps the commits that were not pushed,
# and no others.
if [ "$(git -C "${scan}/proj" rev-parse --verify --quiet refs/fix-renovate-prs/renovate/impossible)" \
  != "$(git -C "${scan}/proj-branch-renovate-impossible" rev-parse HEAD)" ]; then
  fail "refs/fix-renovate-prs/renovate/impossible does not keep the partial fix"
fi
for name in fixable rewritten resumed runfix; do
  if git -C "${scan}/proj" rev-parse --verify --quiet "refs/fix-renovate-prs/renovate/${name}" > /dev/null; then
    fail "refs/fix-renovate-prs/renovate/${name} remains after the push"
  fi
done

# The command to continue a failed session is written in the directory that
# holds the working copy directories, not in the branch directory.
case "$(cat "${scan}/AGENTS-TODO.md" 2> /dev/null)" in
  *"cd ${scan}/proj-branch-renovate-nocommit && claude --resume "*) ;;
  *) fail "${scan}/AGENTS-TODO.md does not have the command: $(cat "${scan}/AGENTS-TODO.md" 2> /dev/null)" ;;
esac
if [ -e "${scan}/proj-branch-renovate-nocommit/AGENTS-TODO.md" ]; then
  fail "AGENTS-TODO.md was written in the branch directory"
fi

# --dry-run runs nothing.
: > "${work}/claude.log"
rm -f "${work}/posted"/*
pushed_before="$(git -C "${remote}" for-each-ref)"
if ! output="$("${FIX_RENOVATE_PRS}" --dry-run -C "${scan}" < /dev/null 2>&1)"; then
  fail "--dry-run fails: ${output}"
fi
if [ -s "${work}/claude.log" ] || [ -n "$(ls "${work}/posted")" ] \
  || [ "$(git -C "${remote}" for-each-ref)" != "${pushed_before}" ]; then
  fail "--dry-run acted"
fi
case "${output}" in
  *"Would run claude in proj-branch-renovate-fixable for https://github.com/someone/proj/pull/1"*) ;;
  *) fail "--dry-run does not report the existing directory: ${output}" ;;
esac
case "${output}" in
  *"for https://github.com/someone/proj/pull/15
  Some checks are still running, so claude would run only if"*) ;;
  *) fail "--dry-run does not report the running checks: ${output}" ;;
esac
git -C "${scan}/proj" worktree remove --force "${scan}/proj-branch-renovate-fixable"
if ! output="$("${FIX_RENOVATE_PRS}" --dry-run -C "${scan}" < /dev/null 2>&1)"; then
  fail "--dry-run fails: ${output}"
fi
case "${output}" in
  *"Would run claude in a new directory proj-branch-renovate-fixable, made in proj, for https://github.com/someone/proj/pull/1"*) ;;
  *) fail "--dry-run does not report the new directory: ${output}" ;;
esac

# After Renovate rewrites a branch, the directory that holds a partial fix that
# was not pushed is reset to the new head commit, and Claude is told about the
# partial fix.
git -C "${seed}" checkout -q renovate/impossible
git -C "${seed}" commit -q --amend -m "Update dependencies for impossible, again"
git -C "${seed}" push -q -f origin renovate/impossible
oid_impossible="$(git -C "${seed}" rev-parse HEAD)"
partial="$(git -C "${scan}/proj-branch-renovate-impossible" rev-parse HEAD)"
{
  echo "["
  pr 2 impossible "${oid_impossible}" "${failure}"
  echo "]"
} > "${work}/pr-list.json"
pr_view 2 "${failure}"
if ! output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"; then
  fail "the run after the rewrite fails: ${output}"
fi
case "$(cat "${work}/prompt.proj-branch-renovate-impossible")" in
  *"An earlier attempt"*"  ${partial} Partial fix"*) ;;
  *) fail "the instructions do not mention the partial fix: $(cat "${work}/prompt.proj-branch-renovate-impossible")" ;;
esac
if [ "$(git -C "${scan}/proj-branch-renovate-impossible" rev-parse HEAD~1)" != "${oid_impossible}" ]; then
  fail "the directory was not reset to the new head commit: ${output}"
fi

# Claude does not run in a directory where an AI agent is working, and the
# report says why.
mkdir "${work}/agent-bin"
make_stand_in_agent "${work}/agent-bin"
if ! start_stand_in_agent "${scan}/proj-branch-renovate-impossible"; then
  echo "${SCRIPT_NAME}: skipping the tests of an AI agent, because ps does not name the stand-in agent claude"
else
  : > "${work}/claude.log"
  agent_head="$(git -C "${scan}/proj-branch-renovate-impossible" rev-parse HEAD)"
  if output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"; then
    fail "the exit status is 0 although an AI agent is working in a directory: ${output}"
  fi
  dry_output="$("${FIX_RENOVATE_PRS}" --dry-run -C "${scan}" < /dev/null 2>&1)"
  stop_stand_in_agent
  agent_pid=''
  if [ -s "${work}/claude.log" ]; then
    fail "claude ran where an AI agent is working: $(cat "${work}/claude.log")"
  fi
  if [ "$(git -C "${scan}/proj-branch-renovate-impossible" rev-parse HEAD)" != "${agent_head}" ]; then
    fail "the directory where an AI agent is working was changed: ${output}"
  fi
  expected="Could not handle; a human must look:
https://github.com/someone/proj/pull/2  an AI agent is working in ${scan}/proj-branch-renovate-impossible, so claude did not run there"
  if [ "$(printf '%s\n' "${output}" | tail -n 2)" != "${expected}" ]; then
    fail "with an AI agent working, the report is:
$(printf '%s\n' "${output}" | tail -n 2)
not:
${expected}"
  fi
  case "${dry_output}" in
    *"Would not run claude for https://github.com/someone/proj/pull/2, because an AI agent is working in proj-branch-renovate-impossible"*) ;;
    *) fail "--dry-run does not report the AI agent: ${dry_output}" ;;
  esac
fi

# For a pull request whose CI jobs were rerun, the report names the directory
# that `git push` in it pushes to the pull request's branch, with no note.  A
# pull request whose comments cannot be read is reported with its directory.
oid_unreadable="$(renovate_branch unreadable)"
git -C "${scan}/proj" fetch -q origin
branch_directory rerun
branch_directory unreadable
{
  echo "["
  pr 6 rerun "${oid_rerun}" "${failure}"
  echo ","
  pr 14 unreadable "${oid_unreadable}" "${failure}"
  echo "]"
} > "${work}/pr-list.json"
output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"
expected="Reran transiently failed or cancelled CI jobs; run fix-renovate-prs again after CI finishes:
https://github.com/someone/proj/pull/6  ${scan}/proj-branch-renovate-rerun
Could not handle; a human must look:
https://github.com/someone/proj/pull/14  cannot read its comments, so claude did not run in ${scan}/proj-branch-renovate-unreadable"
if [ "$(printf '%s\n' "${output}" | tail -n 4)" != "${expected}" ]; then
  fail "the report is:
$(printf '%s\n' "${output}" | tail -n 4)
not:
${expected}"
fi

# For a pull request whose CI jobs were rerun, the report notes that something
# that is not a working copy directory for the pull request's branch is in
# the way of the directory that a later run would make.
git -C "${scan}/proj" worktree remove --force "${scan}/proj-branch-renovate-rerun"
mkdir "${scan}/proj-branch-renovate-rerun"
{
  echo "["
  pr 6 rerun "${oid_rerun}" "${failure}"
  echo "]"
} > "${work}/pr-list.json"
output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"
expected="Reran transiently failed or cancelled CI jobs; run fix-renovate-prs again after CI finishes:
https://github.com/someone/proj/pull/6  ${scan}/proj-branch-renovate-rerun (exists, but does not push to the pull request's branch)"
if [ "$(printf '%s\n' "${output}" | tail -n 2)" != "${expected}" ]; then
  fail "the report is:
$(printf '%s\n' "${output}" | tail -n 2)
not:
${expected}"
fi
if ! output="$("${FIX_RENOVATE_PRS}" --dry-run -C "${scan}" < /dev/null 2>&1)"; then
  fail "--dry-run fails: ${output}"
fi
case "${output}" in
  *"Would not run claude for https://github.com/someone/proj/pull/6, because proj-branch-renovate-rerun exists but does not push to the pull request's branch"*) ;;
  *) fail "--dry-run does not report the directory in the way: ${output}" ;;
esac

# For a pull request whose CI failed because of a service outage, Claude does
# not run and no job is rerun, and the report says how to rerun the jobs.
oid_outage="$(renovate_branch outage)"
{
  echo "["
  pr 16 outage "${oid_outage}" "${failure}"
  echo "]"
} > "${work}/pr-list.json"
pr_view 16 "${failure}"
: > "${work}/claude.log"
: > "${work}/reruns"
if ! output="$("${FIX_RENOVATE_PRS}" -C "${scan}" < /dev/null 2>&1)"; then
  fail "the exit status for a service outage is not 0: ${output}"
fi
if [ -s "${work}/claude.log" ]; then
  fail "claude ran for a service outage: $(cat "${work}/claude.log")"
fi
if [ -s "${work}/reruns" ]; then
  fail "jobs were rerun during a service outage: $(cat "${work}/reruns")"
fi
expected="CI failed because of a service outage; after the outage ends, run \`rerun-failed-ci --after-outage URL\` for each:
https://github.com/someone/proj/pull/16"
if [ "$(printf '%s\n' "${output}" | tail -n 2)" != "${expected}" ]; then
  fail "for a service outage, the report is:
$(printf '%s\n' "${output}" | tail -n 2)
not:
${expected}"
fi

# Usage errors.
"${FIX_RENOVATE_PRS}" --bogus -C "${scan}" > /dev/null 2>&1
if [ "$?" -ne 2 ]; then
  fail "the exit status for an unknown option is not 2"
fi
output="$("${FIX_RENOVATE_PRS}" -C "${work}/no-such-dir" 2>&1)"
if [ "$?" -ne 2 ]; then
  fail "the exit status for a nonexistent directory is not 2"
fi
case "${output}" in
  *"cannot change to directory ${work}/no-such-dir"*) ;;
  *) fail "the message for a nonexistent directory does not name it: ${output}" ;;
esac
output="$(MANAGE_GIT_BRANCHES_RENOVATE_TIMEOUT=soon "${FIX_RENOVATE_PRS}" -C "${scan}" 2>&1)"
if [ "$?" -ne 2 ]; then
  fail "the exit status for a bad time limit is not 2: ${output}"
fi

exit "${status}"
