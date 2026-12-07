#!/bin/sh

# Tests `working-tree-lock`:
#  * "lock" locks working trees for a script, which other scripts then
#    refuse, and which a process that the script runs can lock again, as
#    `git-pull-upstream` can when `fix-ci` runs it, unless the script is
#    `git-push-to` or `git-pull-upstream`.
#  * "lock" refuses a working tree whose lock another running script holds,
#    and then releases the locks that it took.
#  * "unlock" releases only the script's own locks.
#  * "lock" refuses an owner that is not running.
#
# Usage:
#   tests/test-working-tree-lock-command.sh
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.

set -e

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
REPO_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)"

. "${SCRIPT_DIR}/lib-git-test-env.sh"

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $1" >&2
  if [ -f "${workdir}/errors" ]; then
    sed -e 's/^/  /' "${workdir}/errors" >&2
  fi
  exit 1
}

# The processes that stand in for scripts that hold locks.
holder_pids=''
cleanup() {
  for pid in ${holder_pids}; do
    kill "${pid}" 2> /dev/null || true
  done
  rm -rf "${workdir}"
}

workdir="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

sanitize_git_env "${workdir}"

for repo in one two; do
  git init -q -b main "${workdir}/${repo}"
done

# The place where the scripts run, as `process_place` in common-functions.sh
# prints it.
namespace="$(readlink /proc/self/ns/pid 2> /dev/null)" || namespace=''
namespace="${namespace#'pid:['}"
namespace="${namespace%']'}"
place="$(uname -n)${namespace:+/${namespace}}"

## Usage: lock_of REPO
## Prints the target of the lock of ${workdir}/REPO, or nothing if it has
## none.
lock_of() {
  readlink "$(git -C "${workdir}/$1" rev-parse --absolute-git-dir)/manage-git-branches-lock" || true
}

## Usage: start_holder NAME
## Starts a process whose command line names the script NAME and that runs
## until it is killed, and sets ${holder_pid} to its process id.
start_holder() {
  mkdir -p "${workdir}/holder-bin"
  printf '#!/bin/sh\nwhile :; do sleep 1; done\n' > "${workdir}/holder-bin/$1"
  sh "${workdir}/holder-bin/$1" &
  holder_pid=$!
  holder_pids="${holder_pids} ${holder_pid}"
}

# The stand-in for `fix-ci` locks both working trees.
start_holder fix-ci
fix_ci_pid="${holder_pid}"
if ! "${REPO_DIR}/working-tree-lock" lock "${fix_ci_pid}" fix-ci \
  "${workdir}/one" "${workdir}/two" 2> "${workdir}/errors"; then
  fail "lock failed"
fi
for repo in one two; do
  if [ "$(lock_of "${repo}")" != "${fix_ci_pid} fix-ci ${place}" ]; then
    fail "lock did not lock ${repo}: $(lock_of "${repo}")"
  fi
done
# Locking again succeeds.
if ! "${REPO_DIR}/working-tree-lock" lock "${fix_ci_pid}" fix-ci \
  "${workdir}/one" 2> "${workdir}/errors"; then
  fail "lock failed for a working tree that the script already locked"
fi

# Another script cannot lock them, and the diagnostic speaks for it.
start_holder crreview-resolve
other_pid="${holder_pid}"
if "${REPO_DIR}/working-tree-lock" lock "${other_pid}" crreview-resolve \
  "${workdir}/one" 2> "${workdir}/errors"; then
  fail "lock succeeded for a working tree whose lock another script holds"
fi
if ! grep -q "^crreview-resolve: fix-ci (process ${fix_ci_pid}) is working in ${workdir}/one; run \`crreview-resolve\` again after it finishes$" "${workdir}/errors"; then
  fail "lock did not name the script that holds the lock"
fi

# A process that a script runs can lock the script's working trees again,
# as `git-pull-upstream` can when `fix-ci` runs it, and leaves the script's
# lock in place.  The stand-in script fix-ci-parent locks two, and runs
# fix-ci-child, which locks two too.
"${REPO_DIR}/working-tree-lock" unlock "${fix_ci_pid}" fix-ci "${workdir}/two"
if [ -n "$(lock_of two)" ]; then
  fail "unlock did not unlock two"
fi
cat > "${workdir}/holder-bin/fix-ci-child" << EOF
#!/bin/sh
"${REPO_DIR}/working-tree-lock" lock "\$\$" fix-ci-child "${workdir}/two" 2> "${workdir}/errors" || exit 1
readlink "\$(git -C "${workdir}/two" rev-parse --absolute-git-dir)/manage-git-branches-lock" > "${workdir}/lock-in-child"
"${REPO_DIR}/working-tree-lock" unlock "\$\$" fix-ci-child "${workdir}/two"
EOF
cat > "${workdir}/holder-bin/fix-ci-parent" << EOF
#!/bin/sh
"${REPO_DIR}/working-tree-lock" lock "\$\$" fix-ci-parent "${workdir}/two" || exit 3
echo "\$\$" > "${workdir}/parent-pid"
sh "${workdir}/holder-bin/fix-ci-child"
status=\$?
"${REPO_DIR}/working-tree-lock" unlock "\$\$" fix-ci-parent "${workdir}/two"
exit "\${status}"
EOF
if ! sh "${workdir}/holder-bin/fix-ci-parent"; then
  fail "a process that a script runs could not lock the script's working tree"
fi
if [ "$(cat "${workdir}/lock-in-child")" != "$(cat "${workdir}/parent-pid") fix-ci-parent ${place}" ]; then
  fail "the child replaced or removed the parent's lock: $(cat "${workdir}/lock-in-child")"
fi
if [ -n "$(lock_of two)" ]; then
  fail "the parent's unlock did not unlock two: $(lock_of two)"
fi

# A process that `git-push-to` runs, such as a command of the AI agent that
# resolves a merge's conflicts, cannot lock `git-push-to`'s working trees.
# The stand-in script git-push-to locks two, and runs fix-ci-child, which
# tries to lock two too.
cat > "${workdir}/holder-bin/git-push-to" << EOF
#!/bin/sh
"${REPO_DIR}/working-tree-lock" lock "\$\$" git-push-to "${workdir}/two" || exit 3
echo "\$\$" > "${workdir}/parent-pid"
sh "${workdir}/holder-bin/fix-ci-child"
status=\$?
"${REPO_DIR}/working-tree-lock" unlock "\$\$" git-push-to "${workdir}/two"
exit "\${status}"
EOF
if sh "${workdir}/holder-bin/git-push-to"; then
  status=0
else
  status=$?
fi
if [ "${status}" -ne 1 ]; then
  fail "a process that git-push-to runs got status ${status}, not 1, when it locked git-push-to's working tree"
fi
if ! grep -q "^fix-ci-child: git-push-to (process $(cat "${workdir}/parent-pid")) is working in ${workdir}/two; run \`fix-ci-child\` again after it finishes$" "${workdir}/errors"; then
  fail "a process that git-push-to runs did not name git-push-to when it could not lock git-push-to's working tree"
fi
if [ -n "$(lock_of two)" ]; then
  fail "the stand-in git-push-to did not unlock two: $(lock_of two)"
fi

# A failed lock releases the locks that it took:  two is free, one is not.
if "${REPO_DIR}/working-tree-lock" lock "${other_pid}" crreview-resolve \
  "${workdir}/two" "${workdir}/one" 2> "${workdir}/errors"; then
  fail "lock succeeded for a list that includes a working tree whose lock another script holds"
fi
if [ -n "$(lock_of two)" ]; then
  fail "a failed lock did not release the lock that it took: $(lock_of two)"
fi

# unlock releases only the script's own locks.
"${REPO_DIR}/working-tree-lock" unlock "${other_pid}" crreview-resolve "${workdir}/one"
if [ "$(lock_of one)" != "${fix_ci_pid} fix-ci ${place}" ]; then
  fail "unlock removed another script's lock"
fi
"${REPO_DIR}/working-tree-lock" unlock "${fix_ci_pid}" fix-ci "${workdir}/one"
if [ -n "$(lock_of one)" ]; then
  fail "unlock did not unlock one"
fi

# An owner that is not running is refused, with status 2.
set +e
"${REPO_DIR}/working-tree-lock" lock "${other_pid}" fix-ci "${workdir}/one" 2> "${workdir}/errors"
lock_status=$?
set -e
if [ "${lock_status}" -ne 2 ] || [ -n "$(lock_of one)" ]; then
  fail "lock accepted an owner whose process does not run it (status ${lock_status})"
fi

echo "${SCRIPT_NAME}: all tests passed"
