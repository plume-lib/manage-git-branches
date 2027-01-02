#!/bin/sh

# Tests that `resolve-conflicts` runs the dependency chains with conflicts
# that `pr-status --print-conflicting-push-chains` prints, with an AI agent
# resolving the conflicts.
#
# Usage:
#   tests/test-resolve-conflicts.sh
#
# The test runs a copy of the commands in which a stub replaces `pr-status`,
# and a stub `claude` stands in for the agent.
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits, and it kills the stand-in process that it runs in
# the background, if any.

set -e

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMMANDS_DIR="$(CDPATH='' cd -- "${TESTS_DIR}/.." && pwd -P)" || exit 1

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
# The process id of the stand-in process that runs in the background, such
# as a stand-in AI agent, or empty if none runs.
background_pid=''
## Kills the process ${background_pid}, if any, and removes ${WORK_DIR}.
clean_up() {
  if [ -n "${background_pid}" ]; then
    kill "${background_pid}" 2> /dev/null || true
  fi
  rm -rf "${WORK_DIR}"
}
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
trap clean_up EXIT
trap 'clean_up; trap - INT; kill -s INT "$$"' INT
trap 'clean_up; trap - TERM; kill -s TERM "$$"' TERM

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"
sanitize_git_env "${WORK_DIR}"

# The test repository contains no build file, so skip compilation.
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
export MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $*" >&2
  exit 1
}

mkdir "${WORK_DIR}/test-bin"
STUB_LOG="${WORK_DIR}/stub-log"
export STUB_LOG

## The stub agent removes the conflict marker lines of file.txt and the merge
## base's text, keeping both sides.  If ${STUB_ADVANCE} names a clone, the
## stub's first run also pushes a new commit of that clone's branch, as when
## upstream changes during a run.  Each check of whether the stub is ready to
## run appends "ready" to ${STUB_LOG}; if ${STUB_UNREADY} is not empty, the
## check prints it and fails.
STUB_UNREADY=''
export STUB_UNREADY
cat > "${WORK_DIR}/test-bin/claude" << 'EOF'
#!/bin/sh
# `agent_ready` checks that the agent can run.
case "$*" in
  *--no-session-persistence*)
    echo ready >> "${STUB_LOG}"
    if [ -n "${STUB_UNREADY}" ]; then
      printf '%s\n' "${STUB_UNREADY}"
      exit 1
    fi
    echo OK
    exit 0
    ;;
esac
echo claude >> "${STUB_LOG}"
cat > /dev/null
if [ -n "${STUB_ADVANCE}" ] && ! grep -q -x advanced "${STUB_LOG}"; then
  echo advanced >> "${STUB_LOG}"
  git -C "${STUB_ADVANCE}" pull -q --no-rebase
  echo "advanced line" >> "${STUB_ADVANCE}/other.txt"
  git -C "${STUB_ADVANCE}" add other.txt
  git -C "${STUB_ADVANCE}" commit -q -m "Advance"
  git -C "${STUB_ADVANCE}" push -q
fi
sed -e '/^<<<<<<< /d' -e '/^||||||| /,/^=======$/d' -e '/^=======$/d' -e '/^>>>>>>> /d' \
  file.txt > file.txt.new
mv file.txt.new file.txt
EOF

## A copy of the commands, in which the stub pr-status replaces the real one.
mkdir "${WORK_DIR}/commands"
for command_file in "${COMMANDS_DIR}"/*; do
  if [ -f "${command_file}" ]; then cp -p "${command_file}" "${WORK_DIR}/commands/"; fi
done

## The stub pr-status records the chains with conflicts in the file chains.
## On its first run, they are the chains in ${STUB_CHAINS}, one per line, with
## their directories separated by tabs; afterward, there are none.  With
## "--print-conflicting-push-chains", it prints the chains that it recorded.
## Otherwise, it fails unless it is given "--previous-arguments", without
## which it would discard the highlights of the previous run, and
## "--no-change-report", without which a person's next run of pr-status would
## not report the changes before this run.  After it records the chains, it
## writes a snapshot that differs from the previous one.  If
## ${STUB_PR_STATUS_FAIL} is "before-snapshot" or "after-snapshot", it exits
## with status 1 before it records anything or after it writes the snapshot.
STUB_PR_STATUS_FAIL=''
export STUB_PR_STATUS_FAIL
cat > "${WORK_DIR}/commands/pr-status" << 'EOF'
#!/bin/sh
if [ "$1" = --print-conflicting-push-chains ]; then
  cat chains
  exit 0
fi
if [ "$*" != "--previous-arguments --no-change-report" ]; then
  echo "stub pr-status: expected only --previous-arguments --no-change-report, got: $*" >&2
  exit 2
fi
echo pr-status >> "${STUB_LOG}"
if [ "${STUB_PR_STATUS_FAIL}" = before-snapshot ]; then exit 1; fi
if grep -q -x pr-status-ran "${STUB_LOG}"; then
  : > chains
else
  echo pr-status-ran >> "${STUB_LOG}"
  if [ -n "${STUB_CHAINS}" ]; then printf '%s\n' "${STUB_CHAINS}"; fi > chains
fi
echo "run $(grep -c -x pr-status "${STUB_LOG}")" > .pr-status-snapshot.json
if [ "${STUB_PR_STATUS_FAIL}" = after-snapshot ]; then exit 1; fi
EOF
chmod +x "${WORK_DIR}/test-bin/claude" "${WORK_DIR}/commands/pr-status"

## Usage: setup_case NAME
## Creates ${WORK_DIR}/NAME, the directory that holds the working copy
## directories, with a remote whose branches "main" and "feature" conflict, and
## a clone of each, myrepo-branch-main and myrepo-branch-feature.
## Sets ${case_dir}.
setup_case() {
  case_dir="${WORK_DIR}/$1"
  mkdir "${case_dir}"
  remote="${case_dir}/myrepo.git"
  git init -q --bare -b main "${remote}"
  git init -q -b main "${case_dir}/seed"
  printf '%s\n' one two three > "${case_dir}/seed/file.txt"
  git -C "${case_dir}/seed" add file.txt
  git -C "${case_dir}/seed" commit -q -m "Initial commit"
  git -C "${case_dir}/seed" remote add origin "${remote}"
  git -C "${case_dir}/seed" push -q --set-upstream origin main
  git -C "${case_dir}/seed" push -q origin main:refs/heads/feature
  for branch in main feature; do
    git clone -q -b "${branch}" "${remote}" "${case_dir}/myrepo-branch-${branch}"
    git -C "${case_dir}/myrepo-branch-${branch}" config pull.rebase false
    printf '%s\n' one "two-${branch}" three > "${case_dir}/myrepo-branch-${branch}/file.txt"
    git -C "${case_dir}/myrepo-branch-${branch}" commit -q -a -m "Change ${branch}"
    git -C "${case_dir}/myrepo-branch-${branch}" push -q
  done
  : > "${STUB_LOG}"
}

## Usage: resolve_conflicts
## Runs `resolve-conflicts` in ${case_dir}, and sets ${resolve_status} and
## ${resolve_output}.
resolve_conflicts() {
  if resolve_output="$(cd "${case_dir}" && PATH="${WORK_DIR}/test-bin:${PATH}" \
    "${WORK_DIR}/commands/resolve-conflicts" 2>&1)"; then
    resolve_status=0
  else
    resolve_status=$?
  fi
}

## A chain with conflicts is pushed, and pr-status runs again.
setup_case chain
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature')"
export STUB_CHAINS
resolve_conflicts
if [ "${resolve_status}" -ne 0 ]; then
  fail "chain: resolve-conflicts failed: ${resolve_output}"
fi
if [ "$(grep -c -x pr-status "${STUB_LOG}")" -ne 2 ] || [ "$(grep -c -x claude "${STUB_LOG}")" -ne 1 ]; then
  fail "chain: expected pr-status twice and claude once, but ran: $(cat "${STUB_LOG}")"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "chain: the resolved merge was not pushed"
fi

## No chain with conflicts:  nothing to do.
setup_case none
STUB_CHAINS=''
resolve_conflicts
if [ "${resolve_status}" -ne 0 ]; then
  fail "no chain: resolve-conflicts failed: ${resolve_output}"
fi
case "${resolve_output}" in
  *"no dependency chain has conflicts"*) ;;
  *) fail "no chain: wrong output: ${resolve_output}" ;;
esac

## If pr-status fails after it records the chains, as when it cannot load one
## of the repositories, the chains still run, but resolve-conflicts fails.
setup_case pr-status-recorded
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature')"
STUB_PR_STATUS_FAIL=after-snapshot
resolve_conflicts
STUB_PR_STATUS_FAIL=''
if [ "${resolve_status}" -eq 0 ]; then
  fail "pr-status-recorded: resolve-conflicts succeeded: ${resolve_output}"
fi
if [ "$(grep -c -x pr-status "${STUB_LOG}")" -ne 2 ] || [ "$(grep -c -x claude "${STUB_LOG}")" -ne 1 ]; then
  fail "pr-status-recorded: expected pr-status twice and claude once, but ran: $(cat "${STUB_LOG}")"
fi
case "${resolve_output}" in
  *"but it recorded the chains with conflicts; continuing"*"no dependency chain has conflicts, but "*"pr-status failed; see its warnings above") ;;
  *) fail "pr-status-recorded: wrong output: ${resolve_output}" ;;
esac
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "pr-status-recorded: the resolved merge was not pushed"
fi

## If pr-status fails before it records the chains, resolve-conflicts runs
## no chain.
setup_case pr-status-failed
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature')"
STUB_PR_STATUS_FAIL=before-snapshot
resolve_conflicts
STUB_PR_STATUS_FAIL=''
if [ "${resolve_status}" -eq 0 ]; then
  fail "pr-status-failed: resolve-conflicts succeeded: ${resolve_output}"
fi
if grep -q -x claude "${STUB_LOG}"; then
  fail "pr-status-failed: a chain ran: $(cat "${STUB_LOG}")"
fi
# resolve-conflicts names the directory as `pwd` does, which differs from
# ${case_dir} if ${TMPDIR} ends with "/", as on macOS.
pwd_case_dir="$(cd "${case_dir}" && pwd)"
case "${resolve_output}" in
  *"No such file"*) fail "pr-status-failed: diagnostic about a missing file: ${resolve_output}" ;;
  *"--previous-arguments --no-change-report failed in ${pwd_case_dir}") ;;
  *) fail "pr-status-failed: wrong output: ${resolve_output}" ;;
esac

## Of several chains, each runs, even after one fails; a directory whose name
## contains a space is one argument; a chain that fails makes
## resolve-conflicts fail; and their first directory is pulled once, before
## the chains, which run with --no-pull-first.
setup_case several
STUB_CHAINS="$(printf 'myrepo-branch-main\tno such dir\nmyrepo-branch-main\tmyrepo-branch-feature')"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "several: resolve-conflicts succeeded: ${resolve_output}"
fi
case "${resolve_output}" in
  *"no such directory: no such dir"*"the chain failed: myrepo-branch-main no such dir"*) ;;
  *) fail "several: wrong output for the failed chain: ${resolve_output}" ;;
esac
if [ "$(printf '%s\n' "${resolve_output}" | grep -c 'git-push-to --claude myrepo-branch-main$')" -ne 1 ] \
  || [ "$(printf '%s\n' "${resolve_output}" | grep -c 'git-push-to --claude --no-pull-first ')" -ne 2 ]; then
  fail "several: the first directory was not pulled exactly once, before the chains: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review:' \
  '* myrepo-branch-main no such dir (failed)' \
  '    failed to push myrepo-branch-main into no such dir, while checking the directories' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 1 succeeded' \
  '* 1 failed: push myrepo-branch-main into no such dir, while checking the directories')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 6)" != "${expected}" ]; then
  fail "several: wrong summary: ${resolve_output}"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "several: the chain after the failed one was not pushed"
fi

## The chains whose first directory cannot be pulled are skipped, and the
## pull is tried only once.  The summary lists the failed pull after the
## skipped chains.
setup_case unpulled
STUB_CHAINS="$(printf 'no such first\tmyrepo-branch-feature\nno such first\tmyrepo-branch-main')"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "unpulled: resolve-conflicts succeeded: ${resolve_output}"
fi
if [ "$(printf '%s\n' "${resolve_output}" | grep -c 'no such directory: no such first')" -ne 1 ]; then
  fail "unpulled: the pull was not tried exactly once: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review:' \
  '* no such first myrepo-branch-feature (skipped)' \
  '    its first directory could not be pulled' \
  '* no such first myrepo-branch-main (skipped)' \
  '    its first directory could not be pulled' \
  '* no such first (failed)' \
  '    failed to pull no such first, while checking no such first' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 2 skipped because the first directory could not be pulled' \
  'resolve-conflicts: first directories that could not be pulled: 1')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 11)" != "${expected}" ]; then
  fail "unpulled: wrong summary: ${resolve_output}"
fi

## When chains are skipped for different reasons, the summary ends with the
## count for each reason.  The first 2 chains start with a directory that
## cannot be pulled, and the third starts with a directory that the first
## chain would have pushed into.
setup_case skip-reasons
STUB_CHAINS="$(printf '%s\n' \
  "$(printf 'no such first\tmyrepo-branch-feature')" \
  "$(printf 'no such first\tother dir')" \
  "$(printf 'myrepo-branch-feature\tmyrepo-branch-main')")"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "skip-reasons: resolve-conflicts succeeded: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 1 skipped because an earlier chain did not update the first directory' \
  '* 2 skipped because the first directory could not be pulled' \
  'resolve-conflicts: first directories that could not be pulled: 1')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 5)" != "${expected}" ]; then
  fail "skip-reasons: wrong counts: ${resolve_output}"
fi

## The counts say on one line what each failed chain failed to do, even if
## `git-push-to` named no step in its summary, as when a signal kills it.  A
## stub `git-push-to` pulls successfully, and fails on every chain.
setup_case no-step
mv "${WORK_DIR}/commands/git-push-to" "${WORK_DIR}/git-push-to-real"
cat > "${WORK_DIR}/commands/git-push-to" << 'EOF'
#!/bin/sh
case " $* " in
  *' --no-pull-first '*) exit 3 ;;
esac
EOF
chmod +x "${WORK_DIR}/commands/git-push-to"
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\nmyrepo-branch-main\tother dir')"
resolve_conflicts
mv "${WORK_DIR}/git-push-to-real" "${WORK_DIR}/commands/git-push-to"
if [ "${resolve_status}" -eq 0 ]; then
  fail "no-step: resolve-conflicts succeeded: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 2 failed: push through myrepo-branch-main myrepo-branch-feature (exit status 3); push through myrepo-branch-main other dir (exit status 3)')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 3)" != "${expected}" ]; then
  fail "no-step: wrong counts: ${resolve_output}"
fi

## A chain is skipped if a chain that failed or was skipped would have pushed
## into its first directory, but not if that directory is only the first
## directory of a failed chain.  The summary lists the failed chain after the
## skipped ones.
setup_case skipped
STUB_CHAINS="$(printf '%s\n' \
  "$(printf 'myrepo-branch-main\tno such dir')" \
  "$(printf 'no such dir\tother dir')" \
  "$(printf 'other dir\tmyrepo-branch-feature')" \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-feature')")"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "skipped: resolve-conflicts succeeded: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review:' \
  '* no such dir other dir (skipped)' \
  '    its first directory, no such dir, was not updated (an earlier chain failed to push myrepo-branch-main into no such dir, while checking the directories)' \
  '* other dir myrepo-branch-feature (skipped)' \
  '    its first directory, other dir, was not updated (an earlier chain failed to push myrepo-branch-main into no such dir, while checking the directories)' \
  '* myrepo-branch-main no such dir (failed)' \
  '    failed to push myrepo-branch-main into no such dir, while checking the directories' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 1 succeeded' \
  '* 1 failed: push myrepo-branch-main into no such dir, while checking the directories' \
  '* 2 skipped because an earlier chain did not update the first directory')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 11)" != "${expected}" ]; then
  fail "skipped: wrong summary: ${resolve_output}"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "skipped: the chain that starts with a failed chain's first directory was not pushed"
fi

## A chain is skipped if it would push into a directory of a failed chain
## whose build failed although no merge broke it.  Feature has already merged
## main, and it has pushed a commit that breaks its build, so the first
## chain's merge changes nothing and its build fails.  The second chain would
## push into feature too.
setup_case broken
git -C "${case_dir}/seed" push -q origin main:refs/heads/other
git clone -q -b other "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-other"
git -C "${case_dir}/myrepo-branch-other" config pull.rebase false
feature_dir="${case_dir}/myrepo-branch-feature"
git -C "${feature_dir}" fetch -q
git -C "${feature_dir}" merge -q -s ours --no-edit origin/main
printf 'all:\n\t@if grep BROKEN other.txt; then exit 1; fi\n' > "${feature_dir}/Makefile"
echo BROKEN > "${feature_dir}/other.txt"
git -C "${feature_dir}" add Makefile other.txt
git -C "${feature_dir}" commit -q -m "Break the build"
git -C "${feature_dir}" push -q
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\nmyrepo-branch-other\tmyrepo-branch-feature')"
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=''
resolve_conflicts
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
if [ "${resolve_status}" -eq 0 ]; then
  fail "broken: resolve-conflicts succeeded: ${resolve_output}"
fi
case "${resolve_output}" in
  *"skipped the chain, because the build of myrepo-branch-feature already failed at its current commit, although no merge broke it: myrepo-branch-other myrepo-branch-feature"*) ;;
  *) fail "broken: the second chain was not skipped: ${resolve_output}" ;;
esac
# The summary lists the failed chain after the skipped one.  Its line that
# starts with "in" names a temporary directory and a commit, so the comparison
# omits that line.
expected="$(printf '%s\n' \
  '* myrepo-branch-other myrepo-branch-feature (skipped)' \
  '    the build of myrepo-branch-feature already failed at its current commit, although no merge broke it' \
  '* myrepo-branch-main myrepo-branch-feature (failed)' \
  '    failed to push myrepo-branch-main into myrepo-branch-feature, while building' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 1 failed: push myrepo-branch-main into myrepo-branch-feature, while building' \
  '* 1 skipped because it would push into a branch whose build is already broken')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 9 | grep -v '^    in ')" != "${expected}" ]; then
  fail "broken: wrong summary: ${resolve_output}"
fi

## A chain stops before a directory of a failed chain whose build failed
## although no merge broke it, if that directory comes after the chain's
## second one.  Extra has already merged main, feature has already merged
## extra, and feature has pushed a commit that breaks its build, so the first
## chain's merges change nothing and the build of feature fails.  The
## second chain runs only from other into mid.  The third chain runs nothing,
## because the first chain already pushed main into extra.  The fourth chain
## runs, because the second chain updated its first directory, mid.
setup_case broken-later
git -C "${case_dir}/seed" fetch -q
git -C "${case_dir}/seed" checkout -q --no-track -b other origin/main
printf 'all:\n\t@true\n' > "${case_dir}/seed/Makefile"
git -C "${case_dir}/seed" add Makefile
git -C "${case_dir}/seed" commit -q -m "Add a build file"
git -C "${case_dir}/seed" push -q origin other other:refs/heads/extra other:refs/heads/mid other:refs/heads/last
echo "other line" > "${case_dir}/seed/from-other.txt"
git -C "${case_dir}/seed" add from-other.txt
git -C "${case_dir}/seed" commit -q -m "Change other"
git -C "${case_dir}/seed" push -q origin other
for branch in other extra mid last; do
  git clone -q -b "${branch}" "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-${branch}"
  git -C "${case_dir}/myrepo-branch-${branch}" config pull.rebase false
done
feature_dir="${case_dir}/myrepo-branch-feature"
git -C "${feature_dir}" fetch -q
git -C "${feature_dir}" merge -q -s ours --no-edit origin/extra
printf 'all:\n\t@if grep BROKEN other.txt; then exit 1; fi\n' > "${feature_dir}/Makefile"
echo BROKEN > "${feature_dir}/other.txt"
git -C "${feature_dir}" add Makefile other.txt
git -C "${feature_dir}" commit -q -m "Break the build"
git -C "${feature_dir}" push -q
feature_head="$(git -C "${feature_dir}" rev-parse HEAD)"
STUB_CHAINS="$(printf '%s\n' \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-extra\tmyrepo-branch-feature')" \
  "$(printf 'myrepo-branch-other\tmyrepo-branch-mid\tmyrepo-branch-feature')" \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-extra\tmyrepo-branch-feature\tmyrepo-branch-last')" \
  "$(printf 'myrepo-branch-mid\tmyrepo-branch-last')")"
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=''
resolve_conflicts
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
if [ "${resolve_status}" -eq 0 ]; then
  fail "broken-later: resolve-conflicts succeeded: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'myrepo-branch-main myrepo-branch-extra myrepo-branch-feature' \
  'myrepo-branch-other myrepo-branch-mid' \
  'myrepo-branch-mid myrepo-branch-last')"
if [ "$(printf '%s\n' "${resolve_output}" | sed -n -e 's/^resolve-conflicts: .*git-push-to --claude --no-pull-first //p')" != "${expected}" ]; then
  fail "broken-later: wrong chains ran: ${resolve_output}"
fi
for branch in mid last; do
  if [ "$(git -C "${case_dir}/myrepo.git" show "refs/heads/${branch}:from-other.txt")" != "other line" ]; then
    fail "broken-later: the change to other was not pushed into ${branch}: ${resolve_output}"
  fi
done
if [ "$(git -C "${case_dir}/myrepo.git" rev-parse refs/heads/feature)" != "${feature_head}" ]; then
  fail "broken-later: feature changed: ${resolve_output}"
fi
# The comparison omits the line that starts with "in", as above.
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review:' \
  '* myrepo-branch-other myrepo-branch-mid myrepo-branch-feature (stopped before myrepo-branch-feature)' \
  '    the build of myrepo-branch-feature already failed at its current commit, although no merge broke it' \
  '* myrepo-branch-main myrepo-branch-extra myrepo-branch-feature myrepo-branch-last (stopped before myrepo-branch-feature)' \
  '    the build of myrepo-branch-feature already failed at its current commit, although no merge broke it' \
  '* myrepo-branch-main myrepo-branch-extra myrepo-branch-feature (failed)' \
  '    failed to push myrepo-branch-extra into myrepo-branch-feature, while building' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 1 succeeded' \
  '* 1 failed: push myrepo-branch-extra into myrepo-branch-feature, while building' \
  '* 2 stopped before a branch whose build is already broken')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 12 | grep -v '^    in ')" != "${expected}" ]; then
  fail "broken-later: wrong summary: ${resolve_output}"
fi

## A chain's directory is passed literally, not expanded as a pattern, and a
## chain that fails makes resolve-conflicts fail.
setup_case literal
STUB_CHAINS="$(printf 'myrepo-branch-main\t*')"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "literal: resolve-conflicts succeeded: ${resolve_output}"
fi
case "${resolve_output}" in
  *"the chain failed: myrepo-branch-main *"*) ;;
  *) fail "literal: wrong output: ${resolve_output}" ;;
esac

## Chains that start with the same directory merge the same commit of it, even
## if its remote changes during the run:  the stub agent, which resolves the
## first chain's conflict, pushes a new commit of main, which the second chain,
## run with --no-pull-first, does not merge.
setup_case pinned
git -C "${case_dir}/seed" push -q origin main:refs/heads/other
git clone -q -b other "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-other"
git -C "${case_dir}/myrepo-branch-other" config pull.rebase false
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\nmyrepo-branch-main\tmyrepo-branch-other')"
STUB_ADVANCE="${case_dir}/seed"
export STUB_ADVANCE
resolve_conflicts
STUB_ADVANCE=''
if [ "${resolve_status}" -ne 0 ]; then
  fail "pinned: resolve-conflicts failed: ${resolve_output}"
fi
if ! grep -q -x advanced "${STUB_LOG}"; then
  fail "pinned: the stub agent did not advance main"
fi
case "${resolve_output}" in
  *"git-push-to --claude --no-pull-first myrepo-branch-main myrepo-branch-other"*) ;;
  *) fail "pinned: the second chain did not get --no-pull-first: ${resolve_output}" ;;
esac
main_head="$(git -C "${case_dir}/myrepo-branch-main" rev-parse HEAD)"
advance_head="$(git -C "${case_dir}/seed" rev-parse HEAD)"
if ! git -C "${case_dir}/myrepo.git" merge-base --is-ancestor "${main_head}" refs/heads/other; then
  fail "pinned: the second chain did not merge main"
fi
if git -C "${case_dir}/myrepo.git" merge-base --is-ancestor "${advance_head}" refs/heads/other; then
  fail "pinned: the second chain merged a commit of main that the first chain did not"
fi

## Once a run of git-push-to finds that the agent has reached a usage limit,
## the chains after it are skipped, so the agent is asked only once whether it
## is ready to run.  Both chains have conflicts.
setup_case unready
git -C "${case_dir}/seed" push -q origin main:refs/heads/other
git clone -q -b other "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-other"
git -C "${case_dir}/myrepo-branch-other" config pull.rebase false
printf '%s\n' one two-other three > "${case_dir}/myrepo-branch-other/file.txt"
git -C "${case_dir}/myrepo-branch-other" commit -q -a -m "Change other"
git -C "${case_dir}/myrepo-branch-other" push -q
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\nmyrepo-branch-main\tmyrepo-branch-other')"
STUB_UNREADY="You've hit your 5-hour limit · resets 4:20pm (America/Los_Angeles)"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "unready: resolve-conflicts succeeded: ${resolve_output}"
fi
if [ "$(grep -c -x ready "${STUB_LOG}")" -ne 1 ] || grep -q -x claude "${STUB_LOG}"; then
  fail "unready: expected one check of whether claude is ready, and no run of claude, but ran: $(cat "${STUB_LOG}")"
fi
case "${resolve_output}" in
  *"git-push-to --claude --no-pull-first myrepo-branch-main myrepo-branch-other"*)
    fail "unready: the second chain ran: ${resolve_output}"
    ;;
esac
unready_line="claude, an AI agent, is not ready to run, and a request made soon would fail too:  it exited with status 1 and said \"${STUB_UNREADY}\""
# The summary of the failed chain also says that the merge is in progress;
# that line names a temporary directory, so the comparison omits it.
expected="$(printf '%s\n' \
  '* myrepo-branch-main myrepo-branch-other (skipped)' \
  '    an earlier run of git-push-to found that claude is not ready to run, and that a request made soon would fail too' \
  '* myrepo-branch-main myrepo-branch-feature (failed)' \
  "    ${unready_line}" \
  '    failed to push myrepo-branch-main into myrepo-branch-feature, while merging' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 1 failed: push myrepo-branch-main into myrepo-branch-feature, while merging' \
  '* 1 skipped because the AI agent is not ready to run' \
  "resolve-conflicts: ${unready_line}")"
if [ "$(printf '%s\n' "${resolve_output}" | sed -n -e '/^\* myrepo-branch-main myrepo-branch-other (skipped)$/,$p' \
  | grep -v -e '^    The merge of ')" != "${expected}" ]; then
  fail "unready: wrong summary: ${resolve_output}"
fi
STUB_UNREADY=''

## A chain whose first directory an earlier chain pushed into does not pull
## that directory first.
setup_case pushed
git -C "${case_dir}/seed" push -q origin main:refs/heads/other
git clone -q -b other "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-other"
git -C "${case_dir}/myrepo-branch-other" config pull.rebase false
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\nmyrepo-branch-feature\tmyrepo-branch-other')"
resolve_conflicts
if [ "${resolve_status}" -ne 0 ]; then
  fail "pushed: resolve-conflicts failed: ${resolve_output}"
fi
if printf '%s\n' "${resolve_output}" | grep -q 'git-push-to --claude myrepo-branch-feature$'; then
  fail "pushed: the directory that the first chain pushed into was pulled: ${resolve_output}"
fi
case "${resolve_output}" in
  *"git-push-to --claude --no-pull-first myrepo-branch-feature myrepo-branch-other"*) ;;
  *) fail "pushed: the second chain did not run with --no-pull-first: ${resolve_output}" ;;
esac
feature_head="$(git -C "${case_dir}/myrepo-branch-feature" rev-parse HEAD)"
if ! git -C "${case_dir}/myrepo.git" merge-base --is-ancestor "${feature_head}" refs/heads/other; then
  fail "pushed: the second chain did not merge what the first chain pushed"
fi

## A chain stops just before a directory in which an AI agent is working on a
## merge in progress, and resolve-conflicts fails.  The stand-in agent is a
## copy of `sleep` named `claude`, or, where such a copy cannot run, the
## script `claude` below, which runs until it is killed; either way, its
## command name is "claude" (see test-push-to-llm-reruns.sh).  The merge in
## other has a conflict in file.txt.  The first chain pushes main into feature
## and stops before other; the second chain is skipped, because its first
## directory is other; the third is skipped, because its first directory comes
## after other in the first chain, so it was not updated.
mkdir "${WORK_DIR}/agent-bin"
agent_command="${WORK_DIR}/agent-bin/claude"
if ! cp -- "$(command -v sleep)" "${agent_command}" 2> /dev/null \
  || ! "${agent_command}" 0 > /dev/null 2>&1; then
  printf '%s\n' '#!/bin/sh' 'while :; do sleep 1; done' > "${agent_command}"
  chmod +x "${agent_command}"
fi
## Usage: wait_until_named_claude PID
## Returns 0 as soon as `ps` names process PID "claude", or 1 if it does not
## within about 10 seconds.  Until the subshell that starts the stand-in agent
## runs `exec`, `ps` names it after the shell.
wait_until_named_claude() {
  named_tries=0
  while [ "$(basename -- "$(ps -o comm= -p "$1")")" != claude ]; do
    named_tries=$((named_tries + 1))
    if [ "${named_tries}" -gt 10 ]; then
      return 1
    fi
    sleep 1
  done
}
(cd -- "${WORK_DIR}" && exec "${agent_command}" 100000) &
agent_pid=$!
background_pid="${agent_pid}"
agent_named=1
wait_until_named_claude "${agent_pid}" || agent_named=0
kill "${agent_pid}" 2> /dev/null || true
wait "${agent_pid}" 2> /dev/null || true
background_pid=''
if [ "${agent_named}" -eq 0 ]; then
  echo "${SCRIPT_NAME}: skipping the test of an AI agent working on a merge, because ps does not name the stand-in agent claude"
else
  setup_case agent
  for branch in other part; do
    git -C "${case_dir}/seed" push -q origin "main:refs/heads/${branch}"
    git clone -q -b "${branch}" "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-${branch}"
    git -C "${case_dir}/myrepo-branch-${branch}" config pull.rebase false
  done
  other_dir="${case_dir}/myrepo-branch-other"
  printf '%s\n' one two-other three > "${other_dir}/file.txt"
  git -C "${other_dir}" commit -q -a -m "Change other"
  git -C "${other_dir}" push -q
  git -C "${other_dir}" fetch -q
  if git -C "${other_dir}" merge -q --no-edit origin/main > /dev/null 2>&1; then
    fail "agent: the merge into other did not conflict"
  fi
  (cd -- "${other_dir}" && exec "${agent_command}" 100000) &
  agent_pid=$!
  background_pid="${agent_pid}"
  if ! wait_until_named_claude "${agent_pid}"; then
    kill "${agent_pid}" 2> /dev/null || true
    fail "agent: ps does not name the stand-in agent claude"
  fi
  # The stand-in agent has the test's terminal, if the test has one.
  agent_tty="$(ps -o tty= -p "${agent_pid}" | tr -d ' ')"
  case "${agent_tty}" in
    '' | '?' | '??') agent_where='' ;;
    *) agent_where=", in terminal ${agent_tty}" ;;
  esac
  STUB_CHAINS="$(printf '%s\n' \
    "$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-other\tmyrepo-branch-part')" \
    "$(printf 'myrepo-branch-other\tmyrepo-branch-feature')" \
    "$(printf 'myrepo-branch-part\tmyrepo-branch-feature')")"
  resolve_conflicts
  kill "${agent_pid}" 2> /dev/null || true
  wait "${agent_pid}" 2> /dev/null || true
  background_pid=''
  if [ "${resolve_status}" -eq 0 ]; then
    fail "agent: resolve-conflicts succeeded: ${resolve_output}"
  fi
  if [ "$(grep -c -x pr-status "${STUB_LOG}")" -ne 1 ]; then
    fail "agent: expected pr-status once, but ran: $(cat "${STUB_LOG}")"
  fi
  if ! printf '%s\n' "${resolve_output}" \
    | grep -q 'git-push-to --claude --no-pull-first myrepo-branch-main myrepo-branch-feature$'; then
    fail "agent: the first chain did not run up to feature: ${resolve_output}"
  fi
  if printf '%s\n' "${resolve_output}" | grep -q 'git-push-to .*myrepo-branch-other'; then
    fail "agent: git-push-to ran on other: ${resolve_output}"
  fi
  if [ "$(printf '%s\n' "${resolve_output}" | grep -c 'an AI agent is working on the merge in progress in myrepo-branch-other, so no chain pushes into it')" -ne 1 ]; then
    fail "agent: the agent's merge was not reported exactly once: ${resolve_output}"
  fi
  merge_head="$(git -C "${other_dir}" rev-parse --short MERGE_HEAD)"
  expected="$(printf '%s\n' \
    'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review, and the directories that other scripts or AI agents are working in:' \
    '* myrepo-branch-part myrepo-branch-feature (skipped)' \
    '    its first directory, myrepo-branch-part, was not updated (an AI agent is working on the merge in progress in myrepo-branch-other)' \
    '* myrepo-branch-other (an AI agent is working on its merge in progress)' \
    "    The merge of commit ${merge_head} (Merge remote-tracking branch 'origin/main' into other) is in progress, with conflicts in file.txt.  claude (process ${agent_pid}${agent_where}) is working there." \
    '    These chains stopped there:' \
    '      myrepo-branch-main myrepo-branch-feature myrepo-branch-other myrepo-branch-part' \
    '      myrepo-branch-other myrepo-branch-feature' \
    'resolve-conflicts: counts of dependency chains:' \
    '* 0 succeeded' \
    '* 2 stopped at a directory that another script or an AI agent is working in' \
    '* 1 skipped because an earlier chain did not update the first directory')"
  if [ "$(printf '%s\n' "${resolve_output}" | tail -n 12)" != "${expected}" ]; then
    fail "agent: wrong summary: ${resolve_output}"
  fi
  expected="$(printf '%s\n' one two-feature two-main three)"
  if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
    fail "agent: the chain was not pushed up to the directory before other"
  fi
fi

## A chain stops just before a directory whose lock another running script
## holds (see "Other scripts in the same directory" in `git-push-to`), even
## with no merge in progress there, and resolve-conflicts fails without
## running git-push-to on that directory.  The stand-in for the other script
## is a process whose command line names git-pull-upstream.  The first chain
## pushes main into feature and stops before fix; the second chain starts
## with fix, so it does not run at all.
setup_case locked
git -C "${case_dir}/seed" push -q origin main:refs/heads/fix
git clone -q -b fix "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-fix"
git -C "${case_dir}/myrepo-branch-fix" config pull.rebase false
mkdir "${WORK_DIR}/holder-bin"
printf '%s\n' '#!/bin/sh' 'while :; do sleep 1; done' > "${WORK_DIR}/holder-bin/git-pull-upstream"
sh "${WORK_DIR}/holder-bin/git-pull-upstream" &
holder_pid=$!
background_pid="${holder_pid}"
holder_lock="$(git -C "${case_dir}/myrepo-branch-fix" rev-parse --absolute-git-dir)/manage-git-branches-lock"
# The place where the scripts run, as `process_place` in common-functions.sh
# prints it.
namespace="$(readlink /proc/self/ns/pid 2> /dev/null)" || namespace=''
namespace="${namespace#'pid:['}"
namespace="${namespace%']'}"
place="$(uname -n)${namespace:+/${namespace}}"
ln -s "${holder_pid} git-pull-upstream ${place}" "${holder_lock}"
holder_tty="$(ps -o tty= -p "${holder_pid}" | tr -d ' ')"
case "${holder_tty}" in
  '' | '?' | '??') holder_where='' ;;
  *) holder_where=", in terminal ${holder_tty}" ;;
esac
STUB_CHAINS="$(printf '%s\n' \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-fix')" \
  "$(printf 'myrepo-branch-fix\tmyrepo-branch-feature')")"
resolve_conflicts
kill "${holder_pid}" 2> /dev/null || true
wait "${holder_pid}" 2> /dev/null || true
background_pid=''
if [ "${resolve_status}" -eq 0 ]; then
  fail "locked: resolve-conflicts succeeded: ${resolve_output}"
fi
if ! printf '%s\n' "${resolve_output}" \
  | grep -q 'git-push-to --claude --no-pull-first myrepo-branch-main myrepo-branch-feature$'; then
  fail "locked: the first chain did not run up to feature: ${resolve_output}"
fi
if printf '%s\n' "${resolve_output}" | grep -q 'git-push-to .*myrepo-branch-fix'; then
  fail "locked: git-push-to ran on fix: ${resolve_output}"
fi
if [ "$(printf '%s\n' "${resolve_output}" | grep -c "git-pull-upstream (process ${holder_pid}) is working in myrepo-branch-fix, so no chain pushes into it")" -ne 1 ]; then
  fail "locked: the locked directory was not reported exactly once: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review, and the directories that other scripts or AI agents are working in:' \
  '* myrepo-branch-fix (another script holds its lock)' \
  "    git-pull-upstream (process ${holder_pid}${holder_where}) holds the lock of the directory." \
  '    These chains stopped there:' \
  '      myrepo-branch-main myrepo-branch-feature myrepo-branch-fix' \
  '      myrepo-branch-fix myrepo-branch-feature' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 2 stopped at a directory that another script or an AI agent is working in')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 9)" != "${expected}" ]; then
  fail "locked: wrong summary: ${resolve_output}"
fi
if [ "$(readlink "${holder_lock}")" != "${holder_pid} git-pull-upstream ${place}" ]; then
  fail "locked: the lock of fix changed"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "locked: the chain was not pushed up to the directory before fix"
fi

## A lock that a process left when it stopped without removing the lock, as
## when it was killed with SIGKILL, does not stop a chain:  the chain runs
## through that directory.
setup_case stale-lock
git -C "${case_dir}/seed" push -q origin main:refs/heads/fix
git clone -q -b fix "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-fix"
git -C "${case_dir}/myrepo-branch-fix" config pull.rebase false
sh -c 'exit 0' &
dead_pid=$!
wait "${dead_pid}" || true
holder_lock="$(git -C "${case_dir}/myrepo-branch-fix" rev-parse --absolute-git-dir)/manage-git-branches-lock"
ln -s "${dead_pid} git-pull-upstream ${place}" "${holder_lock}"
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-fix')"
resolve_conflicts
if [ "${resolve_status}" -ne 0 ]; then
  fail "stale-lock: resolve-conflicts failed: ${resolve_output}"
fi
if ! printf '%s\n' "${resolve_output}" \
  | grep -q 'git-push-to --claude --no-pull-first myrepo-branch-main myrepo-branch-feature myrepo-branch-fix$'; then
  fail "stale-lock: the chain did not run through fix: ${resolve_output}"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/fix:file.txt)" != "${expected}" ]; then
  fail "stale-lock: the chain was not pushed into fix"
fi

## A chain stops just before a directory whose lock a script on another host
## holds, because resolve-conflicts cannot tell whether that script is
## running.
setup_case locked-elsewhere
git -C "${case_dir}/seed" push -q origin main:refs/heads/fix
git clone -q -b fix "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-fix"
git -C "${case_dir}/myrepo-branch-fix" config pull.rebase false
holder_lock="$(git -C "${case_dir}/myrepo-branch-fix" rev-parse --absolute-git-dir)/manage-git-branches-lock"
ln -s "4242 git-pull-upstream another-host" "${holder_lock}"
STUB_CHAINS="$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-fix')"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "locked-elsewhere: resolve-conflicts succeeded: ${resolve_output}"
fi
if printf '%s\n' "${resolve_output}" | grep -q 'git-push-to .*myrepo-branch-fix'; then
  fail "locked-elsewhere: git-push-to ran on fix: ${resolve_output}"
fi
if ! printf '%s\n' "${resolve_output}" \
  | grep -q "git-pull-upstream (process 4242 on another-host) holds the lock of myrepo-branch-fix, so no chain pushes into it:  .*remove the lock ${holder_lock}\\.$"; then
  fail "locked-elsewhere: the lock on another host was not reported: ${resolve_output}"
fi
expected="$(printf '%s\n' \
  'resolve-conflicts: the dependency chains and pulls that were skipped or stopped early, that failed, or that have changes to review, and the directories that other scripts or AI agents are working in:' \
  '* myrepo-branch-fix (another script holds its lock)' \
  "    git-pull-upstream (process 4242 on another-host) holds the lock of the directory.  This script cannot tell whether that process is running, because it runs on another host or in another PID namespace.  If it is no longer running, remove the lock ${holder_lock}." \
  '    These chains stopped there:' \
  '      myrepo-branch-main myrepo-branch-feature myrepo-branch-fix' \
  'resolve-conflicts: counts of dependency chains:' \
  '* 0 succeeded' \
  '* 1 stopped at a directory that another script or an AI agent is working in')"
if [ "$(printf '%s\n' "${resolve_output}" | tail -n 8)" != "${expected}" ]; then
  fail "locked-elsewhere: wrong summary: ${resolve_output}"
fi
if [ "$(readlink "${holder_lock}")" != "4242 git-pull-upstream another-host" ]; then
  fail "locked-elsewhere: the lock of fix changed"
fi

## A chain that stopped runs up to its stopping directory even if an earlier
## chain that started with the same directories failed before it pushed
## anything.  The first chain fails because wip has uncommitted changes, which
## `git-push-to` checks for before the first push.  The second chain stops
## before fix, whose lock another script holds, so it runs from main into
## feature.
setup_case stopped-after-early-failure
for branch in wip fix; do
  git -C "${case_dir}/seed" push -q origin "main:refs/heads/${branch}"
  git clone -q -b "${branch}" "${case_dir}/myrepo.git" "${case_dir}/myrepo-branch-${branch}"
  git -C "${case_dir}/myrepo-branch-${branch}" config pull.rebase false
done
echo "uncommitted line" >> "${case_dir}/myrepo-branch-wip/file.txt"
holder_lock="$(git -C "${case_dir}/myrepo-branch-fix" rev-parse --absolute-git-dir)/manage-git-branches-lock"
ln -s "4242 git-pull-upstream another-host" "${holder_lock}"
STUB_CHAINS="$(printf '%s\n' \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-wip')" \
  "$(printf 'myrepo-branch-main\tmyrepo-branch-feature\tmyrepo-branch-fix')")"
resolve_conflicts
if [ "${resolve_status}" -eq 0 ]; then
  fail "stopped-after-early-failure: resolve-conflicts succeeded: ${resolve_output}"
fi
case "${resolve_output}" in
  *"failed to push myrepo-branch-feature into myrepo-branch-wip, while checking myrepo-branch-wip for uncommitted changes"*) ;;
  *) fail "stopped-after-early-failure: the first chain did not fail at wip: ${resolve_output}" ;;
esac
expected="$(printf '%s\n' \
  'myrepo-branch-main myrepo-branch-feature myrepo-branch-wip' \
  'myrepo-branch-main myrepo-branch-feature')"
if [ "$(printf '%s\n' "${resolve_output}" | sed -n -e 's/^resolve-conflicts: .*git-push-to --claude --no-pull-first //p')" != "${expected}" ]; then
  fail "stopped-after-early-failure: wrong chains ran: ${resolve_output}"
fi
expected="$(printf '%s\n' one two-feature two-main three)"
if [ "$(git -C "${case_dir}/myrepo.git" show refs/heads/feature:file.txt)" != "${expected}" ]; then
  fail "stopped-after-early-failure: the second chain was not pushed up to the directory before fix"
fi

echo "${SCRIPT_NAME}: all tests passed"
