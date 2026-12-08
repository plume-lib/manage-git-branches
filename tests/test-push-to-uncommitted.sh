#!/bin/sh

# Tests that `git-push-to` changes no directory of a chain, without pulling
# any, when a directory that it pulls has uncommitted changes, as when
# someone is editing it, whether or not the merge is to be built.
#
# Usage:
#   tests/test-push-to-uncommitted.sh
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.

set -e

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMMANDS_DIR="$(CDPATH='' cd -- "${TESTS_DIR}/.." && pwd -P)" || exit 1

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
# The process ids, separated by blanks, of the processes that the test runs
# in a directory, as when someone works there.
WORKERS=''
cleanup() {
  if [ -n "${WORKERS}" ]; then
    # Splitting at blanks yields the process ids.
    # shellcheck disable=SC2086
    kill ${WORKERS} 2> /dev/null || true
  fi
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT
trap 'cleanup; trap - INT; kill -s INT "$$"' INT
trap 'cleanup; trap - TERM; kill -s TERM "$$"' TERM
# The physical path, because git-push-to's diagnostics name physical paths,
# and on macOS the temporary directory is reached through a symbolic link.
WORK_DIR="$(CDPATH='' cd -- "${WORK_DIR}" && pwd -P)" || exit 1

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"
sanitize_git_env "${WORK_DIR}"

# The merge is built:  the test repository contains no build file, so the
# build, by `compile-project`, does nothing and succeeds.
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=''
export MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT
unset ERR_IF_NO_BUILDFILE

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $*" >&2
  exit 1
}

## Usage: commit_to_remote BRANCH FILE LINE
## Appends LINE to FILE on BRANCH of ${REMOTE}, without updating any working
## copy directory, as when another clone pushes.
commit_to_remote() {
  git -C "${WORK_DIR}/seed" checkout -q "$1"
  echo "$3" >> "${WORK_DIR}/seed/$2"
  git -C "${WORK_DIR}/seed" commit -q -a -m "Add $3 to $2"
  git -C "${WORK_DIR}/seed" push -q origin "$1"
}

## Create a remote with "main", "feature", and "dependent", each checked out in
## a directory.
REMOTE="${WORK_DIR}/proj.git"
git init -q --bare -b main "${REMOTE}"
git init -q -b main "${WORK_DIR}/seed"
echo "first line" > "${WORK_DIR}/seed/main.txt"
echo "first line" > "${WORK_DIR}/seed/feature.txt"
echo "first line" > "${WORK_DIR}/seed/edited.txt"
git -C "${WORK_DIR}/seed" add main.txt feature.txt edited.txt
git -C "${WORK_DIR}/seed" commit -q -m "Initial commit"
git -C "${WORK_DIR}/seed" remote add origin "${REMOTE}"
git -C "${WORK_DIR}/seed" push -q --set-upstream origin main
git -C "${WORK_DIR}/seed" push -q --set-upstream origin main:feature
git -C "${WORK_DIR}/seed" push -q --set-upstream origin main:dependent
git -C "${WORK_DIR}/seed" branch -q --set-upstream-to=origin/main main
git -C "${WORK_DIR}/seed" fetch -q
git -C "${WORK_DIR}/seed" branch -q --track feature origin/feature
MAIN="${WORK_DIR}/proj-branch-main"
FEATURE="${WORK_DIR}/proj-branch-feature"
DEPENDENT="${WORK_DIR}/proj-branch-dependent"
for dir in "${MAIN}" "${FEATURE}" "${DEPENDENT}"; do
  git clone -q -b "$(basename -- "${dir}" | sed 's/^proj-branch-//')" "${REMOTE}" "${dir}"
  # `sanitize_git_env` leaves `pull.rebase` unset, and git refuses
  # to pull divergent branches unless something says how to reconcile them.
  git -C "${dir}" config pull.rebase false
done

## Both remote branches advance, so the pull of FEATURE would fast-forward it.
## Meanwhile, someone is editing FEATURE:  it has an uncommitted change to a
## file that the pull would not touch.
commit_to_remote main main.txt "second line"
main_commit="$(git -C "${WORK_DIR}/seed" rev-parse main)"
commit_to_remote feature feature.txt "second line"
feature_commit="$(git -C "${WORK_DIR}/seed" rev-parse feature)"
feature_before="$(git -C "${FEATURE}" rev-parse HEAD)"
echo "an uncommitted line" >> "${FEATURE}/edited.txt"
# The edit is old, as when somebody abandoned it.
touch -t 202001010000 "${FEATURE}/edited.txt"
status_before="$(git -C "${FEATURE}" status --porcelain)"
# True if git-push-to can read the current directories of processes (see
# `processes_in`).
if [ -n "$(find /proc/self/cwd -maxdepth 0 -printf '%l' 2> /dev/null)" ] \
  || command -v lsof > /dev/null 2>&1; then
  reads_cwds=1
else
  reads_cwds=0
fi

if "${COMMANDS_DIR}/git-push-to" --no-llm --summary "${WORK_DIR}/summary" \
  "${MAIN}" "${FEATURE}" 2> "${WORK_DIR}/stderr"; then
  fail "git-push-to merged into a directory with uncommitted changes: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${FEATURE}" rev-parse HEAD)" != "${feature_before}" ]; then
  fail "git-push-to changed the branch of a directory with uncommitted changes"
fi
if [ "$(git -C "${FEATURE}" status --porcelain)" != "${status_before}" ]; then
  fail "git-push-to changed the uncommitted changes: [$(git -C "${FEATURE}" status --porcelain)], expected [${status_before}]"
fi
if ! grep -q "the working tree of ${FEATURE} has uncommitted changes" "${WORK_DIR}/stderr"; then
  fail "wrong diagnostic for uncommitted changes: $(cat "${WORK_DIR}/stderr")"
fi
if ! grep -q "while checking ${FEATURE} for uncommitted changes" "${WORK_DIR}/summary"; then
  fail "wrong summary for uncommitted changes: $(cat "${WORK_DIR}/summary")"
fi
if ! grep -q "^git-push-to:   edited.txt (modified [0-9]* days ago)\$" "${WORK_DIR}/stderr"; then
  fail "diagnostic for uncommitted changes does not say when edited.txt was modified: $(cat "${WORK_DIR}/stderr")"
fi
if [ "${reads_cwds}" -eq 1 ] \
  && ! grep -q -E "no process of this user, other than git-push-to and the processes that started it, has its current directory in ${FEATURE}(\$|, unless one of the processes below does\$)" "${WORK_DIR}/stderr"; then
  fail "diagnostic for uncommitted changes does not say that no process works in ${FEATURE}: $(cat "${WORK_DIR}/stderr")"
fi

## Usage: await_sleep PID
## Returns once `ps` names process PID "sleep", as it does once the subshell
## that the test started has changed directory and run `exec sleep`.  On
## macOS, `ps` names it "/bin/sleep".  Fails the test if `ps` does not name
## it "sleep" within 10 seconds.
await_sleep() {
  as_tries=0
  while :; do
    as_command="$(ps -o comm= -p "$1")" || true
    if [ "${as_command##*/}" = sleep ]; then
      return 0
    fi
    as_tries=$((as_tries + 1))
    if [ "${as_tries}" -gt 10 ]; then
      fail "ps names process $1 \"${as_command}\", not \"sleep\""
    fi
    sleep 1
  done
}

## The diagnostic says that a file is deleted, and names a process that works
## in the directory, but not one that works in another directory.
rm "${FEATURE}/feature.txt"
(cd "${FEATURE}" && exec sleep 300) &
worker_pid=$!
WORKERS="${worker_pid}"
(cd "${MAIN}" && exec sleep 300) &
other_worker_pid=$!
WORKERS="${WORKERS} ${other_worker_pid}"
await_sleep "${worker_pid}"
await_sleep "${other_worker_pid}"
"${COMMANDS_DIR}/git-push-to" --no-llm "${MAIN}" "${FEATURE}" 2> "${WORK_DIR}/stderr" || true
kill "${worker_pid}" "${other_worker_pid}"
WORKERS=''
git -C "${FEATURE}" checkout -q -- feature.txt
if ! grep -q "^git-push-to:   feature.txt (deleted)\$" "${WORK_DIR}/stderr"; then
  fail "diagnostic for uncommitted changes does not say that feature.txt is deleted: $(cat "${WORK_DIR}/stderr")"
fi
if [ "${reads_cwds}" -eq 1 ]; then
  if ! grep -q "processes whose current directory is in ${FEATURE}, .*:  sleep (process ${worker_pid})\$" "${WORK_DIR}/stderr"; then
    fail "diagnostic for uncommitted changes does not name the process in ${FEATURE}: $(cat "${WORK_DIR}/stderr")"
  fi
fi

## With "--nocompile", the merge is not built, but the pull would still change
## the files under whoever is editing them.
if "${COMMANDS_DIR}/git-push-to" --no-llm --nocompile "${MAIN}" "${FEATURE}" \
  2> "${WORK_DIR}/stderr"; then
  fail "git-push-to --nocompile merged into a directory with uncommitted changes: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${FEATURE}" rev-parse HEAD)" != "${feature_before}" ] \
  || [ "$(git -C "${FEATURE}" status --porcelain)" != "${status_before}" ]; then
  fail "git-push-to --nocompile changed a directory with uncommitted changes"
fi

## In a chain, the last directory's uncommitted changes stop the chain before
## it pulls the first directory or pushes the second.
git -C "${FEATURE}" checkout -q -- edited.txt
echo "an uncommitted line" >> "${DEPENDENT}/edited.txt"
main_before="$(git -C "${MAIN}" rev-parse HEAD)"
feature_remote_before="$(git -C "${REMOTE}" rev-parse feature)"
set +e
"${COMMANDS_DIR}/git-push-to" --no-llm "${MAIN}" "${FEATURE}" "${DEPENDENT}" \
  2> "${WORK_DIR}/stderr"
status=$?
set -e
if [ "${status}" -ne 1 ]; then
  fail "git-push-to of a chain exited with status ${status}, expected 1: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${MAIN}" rev-parse HEAD)" != "${main_before}" ]; then
  fail "git-push-to of a chain pulled the first directory"
fi
if [ "$(git -C "${FEATURE}" rev-parse HEAD)" != "${feature_before}" ] \
  || [ "$(git -C "${REMOTE}" rev-parse feature)" != "${feature_remote_before}" ]; then
  fail "git-push-to of a chain changed the second directory or pushed it"
fi
if ! grep -q "the working tree of ${DEPENDENT} has uncommitted changes" "${WORK_DIR}/stderr"; then
  fail "wrong diagnostic for uncommitted changes in a chain: $(cat "${WORK_DIR}/stderr")"
fi

## Once the edit is committed, the chain succeeds.
git -C "${DEPENDENT}" commit -q -a -m "Commit the edit"
if ! "${COMMANDS_DIR}/git-push-to" --no-llm "${MAIN}" "${FEATURE}" "${DEPENDENT}" \
  2> "${WORK_DIR}/stderr"; then
  fail "git-push-to of a clean chain failed: $(cat "${WORK_DIR}/stderr")"
fi
for commit in "${main_commit}" "${feature_commit}"; do
  if ! git -C "${DEPENDENT}" merge-base --is-ancestor "${commit}" HEAD; then
    fail "git-push-to of a clean chain did not merge ${commit}"
  fi
done

## The first directory is checked too, because it is pulled, unless
## "--no-pull-first" is given.
commit_to_remote main main.txt "third line"
main_before="$(git -C "${MAIN}" rev-parse HEAD)"
echo "an uncommitted line" >> "${MAIN}/edited.txt"
set +e
"${COMMANDS_DIR}/git-push-to" --no-llm --summary "${WORK_DIR}/summary-first" \
  "${MAIN}" "${FEATURE}" 2> "${WORK_DIR}/stderr"
status=$?
set -e
if [ "${status}" -ne 1 ]; then
  fail "git-push-to from a first directory with uncommitted changes exited with status ${status}, expected 1: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${MAIN}" rev-parse HEAD)" != "${main_before}" ]; then
  fail "git-push-to pulled a first directory with uncommitted changes"
fi
if ! grep -q "while checking ${MAIN} for uncommitted changes" "${WORK_DIR}/summary-first"; then
  fail "wrong summary for uncommitted changes in the first directory: $(cat "${WORK_DIR}/summary-first")"
fi

## Given only the first directory, git-push-to refuses to pull it too.
if "${COMMANDS_DIR}/git-push-to" --no-llm --summary "${WORK_DIR}/summary-single" \
  "${MAIN}" 2> "${WORK_DIR}/stderr"; then
  fail "git-push-to pulled a single directory with uncommitted changes: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${MAIN}" rev-parse HEAD)" != "${main_before}" ]; then
  fail "git-push-to pulled a single directory with uncommitted changes"
fi
if ! grep -q "failed to pull ${MAIN}, while checking ${MAIN} for uncommitted changes" "${WORK_DIR}/summary-single"; then
  fail "wrong summary for uncommitted changes in a single directory: $(cat "${WORK_DIR}/summary-single")"
fi

if ! "${COMMANDS_DIR}/git-push-to" --no-llm --no-pull-first "${MAIN}" "${FEATURE}" \
  2> "${WORK_DIR}/stderr"; then
  fail "git-push-to --no-pull-first from a first directory with uncommitted changes failed: $(cat "${WORK_DIR}/stderr")"
fi
if [ "$(git -C "${MAIN}" rev-parse HEAD)" != "${main_before}" ]; then
  fail "git-push-to --no-pull-first pulled the first directory"
fi
if ! git -C "${FEATURE}" merge-base --is-ancestor "${main_before}" HEAD; then
  fail "git-push-to --no-pull-first did not merge the first directory"
fi

echo "${SCRIPT_NAME}: OK"
