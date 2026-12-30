#!/bin/sh

# Tests the locks of working trees (see "Other scripts in the same directory"
# in `git-push-to`):
#  * While another running script holds the lock of a working tree in which
#    a merge is in progress, `git-pull-upstream` and `git-push-to` refuse the
#    working tree, name the other script's process, leave the merge in
#    progress, and write no AGENTS-TODO.md.
#  * A run refuses a working tree whose lock names a process on another
#    host, and names the lock.
#  * A run removes a lock whose process is no longer running, and proceeds.
#  * Outside a git repository, `git-pull-upstream` says so.
#  * `git-push-to` holds the lock of the directory that it pushes, as a
#    pre-push hook sees, and releases every lock when it exits.
#  * In a chain, `git-push-to` releases the lock of a directory once it has
#    fetched the directory's branch into the next directory, and with
#    --rebase once it has rebased the next directory onto it.
#  * A chain refuses its first directory if another script changes the
#    directory after the check of every directory, before any pull, and
#    before the chain reaches the directory.
#  * Under bash, SIGINT releases the locks of a script that calls
#    `make_temp_dir` before `init_working_tree_locks`.
#
# Usage:
#   tests/test-working-tree-lock.sh
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.

set -e

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
REPO_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)"

. "${SCRIPT_DIR}/lib-git-test-env.sh"
# shellcheck source=common-test-functions.sh
. "${SCRIPT_DIR}/common-test-functions.sh"

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $1" >&2
  if [ -f "${workdir}/errors" ]; then
    sed -e 's/^/  /' "${workdir}/errors" >&2
  fi
  exit 1
}

# The process that stands in for another script that holds a lock.
holder_pid=''
cleanup() {
  if [ -n "${holder_pid}" ]; then
    kill "${holder_pid}" 2> /dev/null || true
  fi
  rm -rf "${workdir}"
}

workdir="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
# The scripts name a directory by its physical path, which differs from the
# one that `mktemp` prints on macOS, where /var is a symbolic link to
# /private/var and ${TMPDIR} ends in "/".
workdir="$(CDPATH='' cd -- "${workdir}" && pwd -P)"

sanitize_git_env "${workdir}"
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
export MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT
# The scripts under test create their record of locks here, so that the test
# can check that they remove it.
mkdir "${workdir}/tmp"

remote="${workdir}/remote.git"
git init -q --bare -b main "${remote}"

# Branch main changes file.txt, and branch feature changes other.txt, so that
# merging main into feature has no conflicts.
git clone -q "${remote}" "${workdir}/seed" 2> /dev/null
echo base > "${workdir}/seed/file.txt"
git -C "${workdir}/seed" add file.txt
git -C "${workdir}/seed" commit -q -m "initial commit"
git -C "${workdir}/seed" push -q -u origin main
git -C "${workdir}/seed" checkout -q -b feature
echo feature > "${workdir}/seed/other.txt"
git -C "${workdir}/seed" add other.txt
git -C "${workdir}/seed" commit -q -m "a change on feature"
git -C "${workdir}/seed" push -q -u origin feature
git -C "${workdir}/seed" checkout -q main
echo main > "${workdir}/seed/file.txt"
git -C "${workdir}/seed" commit -q -a -m "a change on main"
git -C "${workdir}/seed" push -q

git clone -q -b main "${remote}" "${workdir}/from"
git -C "${workdir}/from" config pull.rebase false
git clone -q -b feature "${remote}" "${workdir}/to"
git -C "${workdir}/to" config pull.rebase false

# A merge in progress in "to", which conflicts in file.txt.  Its upstream
# branch, feature, does not contain main, so the merge is not redundant, and
# without the lock `git-pull-upstream` would note it in AGENTS-TODO.md.
echo local > "${workdir}/to/file.txt"
git -C "${workdir}/to" commit -q -a -m "a local change"
if git -C "${workdir}/to" merge -q origin/main > /dev/null 2>&1; then
  fail "the merge of origin/main into feature did not conflict"
fi

# Outside a git repository, `git-pull-upstream` says so.
mkdir "${workdir}/not-a-repository"
if (cd "${workdir}/not-a-repository" && TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-pull-upstream" \
  --no-llm --nocompile --noformat) > /dev/null 2> "${workdir}/errors"; then
  fail "git-pull-upstream succeeded outside a git repository"
fi
if ! grep -q "${workdir}/not-a-repository is not in a git repository" "${workdir}/errors"; then
  fail "git-pull-upstream did not say that the directory is not in a git repository"
fi

# The place where the scripts run, as `process_place` in common-functions.sh
# prints it.
namespace="$(readlink /proc/self/ns/pid 2> /dev/null)" || namespace=''
namespace="${namespace#'pid:['}"
namespace="${namespace%']'}"
place="$(uname -n)${namespace:+/${namespace}}"

# A lock that a script on another host holds:  its process id is that of a
# running process here, which is not the holder.
lock="$(git -C "${workdir}/to" rev-parse --absolute-git-dir)/manage-git-branches-lock"
ln -s "$$ git-push-to another-host" "${lock}"
if (cd "${workdir}/to" && TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-pull-upstream" \
  --no-llm --nocompile --noformat --allow-dependent) > /dev/null 2> "${workdir}/errors"; then
  fail "git-pull-upstream succeeded in a working tree whose lock a script on another host holds"
fi
if ! grep -q "git-push-to (process $$ on another-host) holds the lock of ${workdir}/to\..*remove the lock ${lock}" "${workdir}/errors"; then
  fail "git-pull-upstream did not name the lock that a script on another host holds"
fi
if [ "$(readlink "${lock}")" != "$$ git-push-to another-host" ]; then
  fail "git-pull-upstream changed the lock that a script on another host holds"
fi
rm -f "${lock}"

# Another script that holds the lock of "to":  a process whose command line
# names `git-push-to`, as that of a running `git-push-to` does.
mkdir "${workdir}/holder"
printf '#!/bin/sh\nwhile :; do sleep 1; done\n' > "${workdir}/holder/git-push-to"
sh "${workdir}/holder/git-push-to" &
holder_pid=$!
ln -s "${holder_pid} git-push-to ${place}" "${lock}"

if (cd "${workdir}/to" && TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-pull-upstream" \
  --no-llm --nocompile --noformat --allow-dependent) > /dev/null 2> "${workdir}/errors"; then
  fail "git-pull-upstream succeeded in a working tree whose lock another script holds"
fi
if ! grep -q "git-push-to (process ${holder_pid}) is working in ${workdir}/to" "${workdir}/errors"; then
  fail "git-pull-upstream did not name the script that holds the lock"
fi
if [ -e "${workdir}/to/AGENTS-TODO.md" ]; then
  fail "git-pull-upstream wrote AGENTS-TODO.md in a working tree whose lock another script holds"
fi
if ! git -C "${workdir}/to" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
  fail "git-pull-upstream ended the merge in progress in a working tree whose lock another script holds"
fi
if [ "$(readlink "${lock}")" != "${holder_pid} git-push-to ${place}" ]; then
  fail "git-pull-upstream changed the lock that another script holds"
fi

if TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-push-to" --no-llm --nocompile --noformat \
  "${workdir}/from" "${workdir}/to" > /dev/null 2> "${workdir}/errors"; then
  fail "git-push-to succeeded into a working tree whose lock another script holds"
fi
if ! grep -q "git-push-to (process ${holder_pid}) is working in ${workdir}/to" "${workdir}/errors"; then
  fail "git-push-to did not name the script that holds the lock"
fi
if ! grep -q "failed to push ${workdir}/from into ${workdir}/to, while locking ${workdir}/to" "${workdir}/errors"; then
  fail "git-push-to did not say that it failed while locking the directory"
fi
if [ -e "${workdir}/to/AGENTS-TODO.md" ]; then
  fail "git-push-to wrote AGENTS-TODO.md in a working tree whose lock another script holds"
fi
if [ "$(readlink "${lock}")" != "${holder_pid} git-push-to ${place}" ]; then
  fail "git-push-to changed the lock that another script holds"
fi
if [ -n "$(ls "${workdir}/tmp")" ]; then
  fail "a refused run left files in its temporary directory: $(ls "${workdir}/tmp")"
fi

# The holder exits, leaving its lock.  Without the merge in progress and the
# local change, the push of "from" into "to" has no conflicts.
kill "${holder_pid}"
wait "${holder_pid}" 2> /dev/null || true
holder_pid=''
git -C "${workdir}/to" merge --abort
git -C "${workdir}/to" reset -q --hard origin/feature

# The pre-push hook of "to" records the target of the lock of "to".
install_git_hook "${workdir}/to" pre-push \
  "readlink \"\$(git rev-parse --absolute-git-dir)/manage-git-branches-lock\" > '${workdir}/lock-during-push' || echo none > '${workdir}/lock-during-push'"

if ! TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-push-to" --no-llm --nocompile --noformat \
  "${workdir}/from" "${workdir}/to" > /dev/null 2> "${workdir}/errors"; then
  fail "git-push-to failed after the script that held the lock exited"
fi
if ! grep -q "removing the lock of ${workdir}/to that git-push-to (process [0-9]*) left, because that process is no longer running" "${workdir}/errors"; then
  fail "git-push-to did not report the removal of the stale lock"
fi
if [ "$(git -C "${remote}" rev-parse feature)" != "$(git -C "${workdir}/to" rev-parse HEAD)" ]; then
  fail "git-push-to did not push after removing the stale lock"
fi
case "$(cat "${workdir}/lock-during-push")" in
  [0-9]*" git-push-to ${place}") ;;
  *) fail "git-push-to did not hold the lock of the directory that it pushed; the pre-push hook saw: $(cat "${workdir}/lock-during-push")" ;;
esac
for dir in from to; do
  if [ -L "$(git -C "${workdir}/${dir}" rev-parse --absolute-git-dir)/manage-git-branches-lock" ]; then
    fail "git-push-to did not release the lock of ${dir}"
  fi
done
if [ -n "$(ls "${workdir}/tmp")" ]; then
  fail "git-push-to left files in its temporary directory: $(ls "${workdir}/tmp")"
fi

# In a chain of three directories, `git-push-to` holds the lock of a
# directory only until it has fetched the directory's branch into the next
# directory, which it does before it pulls the next directory.  Branch third
# adds third.txt to feature, so that merging feature into third has no
# conflicts.
git -C "${workdir}/seed" fetch -q
git -C "${workdir}/seed" checkout -q -b third origin/feature
echo third > "${workdir}/seed/third.txt"
git -C "${workdir}/seed" add third.txt
git -C "${workdir}/seed" commit -q -m "a change on third"
git -C "${workdir}/seed" push -q -u origin third
git -C "${workdir}/seed" checkout -q main
git -C "${workdir}/seed" pull -q
git clone -q -b main "${remote}" "${workdir}/chain-main"
git clone -q -b feature "${remote}" "${workdir}/chain-feature"
git clone -q -b third "${remote}" "${workdir}/chain-third"
# The pre-push hook of chain-feature and of chain-third appends to a log a
# line that says which of the chain's directories are locked, as in
# "main=locked feature=locked third=unlocked".  So does the post-merge hook,
# which runs after a pull or a merge, to another log.
hook_body=''
for dir in main feature third; do
  git -C "${workdir}/chain-${dir}" config pull.rebase false
  chain_lock="$(git -C "${workdir}/chain-${dir}" rev-parse --absolute-git-dir)/manage-git-branches-lock"
  hook_body="${hook_body}if [ -L '${chain_lock}' ]; then printf '${dir}=locked '; else printf '${dir}=unlocked '; fi; "
done
for dir in feature third; do
  install_git_hook "${workdir}/chain-${dir}" pre-push \
    "{ ${hook_body}echo; } | sed -e 's/ \$//' >> '${workdir}/locks-${dir}'"
  install_git_hook "${workdir}/chain-${dir}" post-merge \
    "{ ${hook_body}echo; } | sed -e 's/ \$//' >> '${workdir}/locks-${dir}-merge'"
done
# Prints line $2 of the log of the pre-push hook of chain-$1, or of the
# post-merge hook if $1 ends with "-merge", or "none".
hook_log_line() {
  sed -n -e "$2p" "${workdir}/locks-$1" 2> /dev/null | grep . || echo none
}
# Adds a commit to main, so that each step of the chain pushes.
change_main() {
  echo "$1" > "${workdir}/seed/file.txt"
  git -C "${workdir}/seed" commit -q -a -m "$1"
  git -C "${workdir}/seed" push -q
}

change_main "a change on main for the chain"
# Add a commit to feature and to third, so that the chain's pull of each of
# chain-feature and chain-third runs the post-merge hook.
for branch in feature third; do
  git -C "${workdir}/seed" checkout -q "${branch}"
  git -C "${workdir}/seed" pull -q
  echo "${branch}" > "${workdir}/seed/pulled-${branch}.txt"
  git -C "${workdir}/seed" add "pulled-${branch}.txt"
  git -C "${workdir}/seed" commit -q -m "a change on ${branch} to pull"
  git -C "${workdir}/seed" push -q
done
git -C "${workdir}/seed" checkout -q main
if ! TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-push-to" --no-llm --nocompile --noformat \
  "${workdir}/chain-main" "${workdir}/chain-feature" "${workdir}/chain-third" \
  > /dev/null 2> "${workdir}/errors"; then
  fail "git-push-to failed in a chain of three directories"
fi
# When the chain pulls a directory, it is done with the previous directory.
if [ "$(hook_log_line feature-merge 1)" != "main=unlocked feature=locked third=unlocked" ]; then
  fail "when git-push-to pulled chain-feature, the locks were: $(hook_log_line feature-merge 1)"
fi
if [ "$(hook_log_line third-merge 1)" != "main=unlocked feature=unlocked third=locked" ]; then
  fail "when git-push-to pulled chain-third, the locks were: $(hook_log_line third-merge 1)"
fi
# While the chain pushes chain-feature, it is done with chain-main and has
# not reached chain-third.
if [ "$(hook_log_line feature 1)" != "main=unlocked feature=locked third=unlocked" ]; then
  fail "while git-push-to pushed chain-feature, the locks were: $(hook_log_line feature 1)"
fi
# While the chain pushes chain-third, it is done with the other directories.
if [ "$(hook_log_line third 1)" != "main=unlocked feature=unlocked third=locked" ]; then
  fail "while git-push-to pushed chain-third, the locks were: $(hook_log_line third 1)"
fi

# With --rebase, the rebases change every directory but the first again, so
# the chain holds the lock of a directory until it has rebased the next one
# onto it.
: > "${workdir}/locks-feature"
: > "${workdir}/locks-third"
change_main "a change on main for the rebased chain"
if ! TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-push-to" --rebase --no-llm --nocompile --noformat \
  "${workdir}/chain-main" "${workdir}/chain-feature" "${workdir}/chain-third" \
  > /dev/null 2> "${workdir}/errors"; then
  fail "git-push-to --rebase failed in a chain of three directories"
fi
# The merge into chain-third, before any rebase.
if [ "$(hook_log_line third 1)" != "main=locked feature=locked third=locked" ]; then
  fail "while git-push-to --rebase merged into chain-third, the locks were: $(hook_log_line third 1)"
fi
# The rebase of chain-third, after the rebase of chain-feature onto chain-main.
if [ "$(hook_log_line third 2)" != "main=unlocked feature=locked third=locked" ]; then
  fail "while git-push-to --rebase rebased chain-third, the locks were: $(hook_log_line third 2)"
fi
for dir in main feature third; do
  if [ -L "$(git -C "${workdir}/chain-${dir}" rev-parse --absolute-git-dir)/manage-git-branches-lock" ]; then
    fail "git-push-to did not release the lock of chain-${dir}"
  fi
done
if [ -n "$(ls "${workdir}/tmp")" ]; then
  fail "git-push-to left files in its temporary directory: $(ls "${workdir}/tmp")"
fi

# Before any pull, a chain checks each directory for uncommitted changes and
# releases the directory's lock, so another script can change the chain's
# first directory before the chain reaches it.  The fsmonitor hook of
# chain-feature, which `git status` runs when the chain checks chain-feature,
# stands in for that script:  once, it edits a tracked file of chain-main,
# which the chain has just checked.  It then fails, so that `git status`
# examines the working tree itself.
cat > "${workdir}/fsmonitor-hook" << EOF
#!/bin/sh
if [ ! -e '${workdir}/fsmonitor-edited' ]; then
  : > '${workdir}/fsmonitor-edited'
  echo 'an edit after the check' > '${workdir}/chain-main/file.txt'
fi
exit 1
EOF
chmod +x "${workdir}/fsmonitor-hook"
git -C "${workdir}/chain-feature" config core.fsmonitor "${workdir}/fsmonitor-hook"
main_head="$(git -C "${workdir}/chain-main" rev-parse HEAD)"
feature_head="$(git -C "${remote}" rev-parse feature)"
change_main "a change on main for the chain that another script edits"
if TMPDIR="${workdir}/tmp" "${REPO_DIR}/git-push-to" --no-llm --nocompile --noformat \
  "${workdir}/chain-main" "${workdir}/chain-feature" > /dev/null 2> "${workdir}/errors"; then
  fail "git-push-to succeeded from a directory that another script changed after the check"
fi
if [ ! -e "${workdir}/fsmonitor-edited" ]; then
  fail "the fsmonitor hook of chain-feature did not edit chain-main"
fi
if ! grep -q "failed to push ${workdir}/chain-main into ${workdir}/chain-feature, while checking ${workdir}/chain-main for uncommitted changes" "${workdir}/errors"; then
  fail "git-push-to did not say that it found uncommitted changes in chain-main"
fi
if [ "$(git -C "${workdir}/chain-main" rev-parse HEAD)" != "${main_head}" ]; then
  fail "git-push-to pulled chain-main, which another script changed after the check"
fi
if [ "$(git -C "${remote}" rev-parse feature)" != "${feature_head}" ]; then
  fail "git-push-to pushed from chain-main, which another script changed after the check"
fi
git -C "${workdir}/chain-feature" config --unset core.fsmonitor
git -C "${workdir}/chain-main" checkout -q -- file.txt

# Under bash, the /bin/sh of macOS, a script that calls `make_temp_dir`
# before `init_working_tree_locks`, as `crreview-resolve-all` does, releases
# its locks and removes its temporary directory when SIGINT ends it.  The
# script sends SIGINT to itself, because a shell ignores SIGINT in a
# command that it runs in the background.  `with_default_sigint` makes the
# script start with SIGINT at its default disposition even when this test
# itself runs in the background.  Otherwise the script would start with
# SIGINT ignored, and `make_temp_dir` could not install its SIGINT trap; then
# a script whose `init_working_tree_locks` failed to remove that trap would
# still pass the checks below.
if command -v bash > /dev/null; then
  git init -q "${workdir}/interrupted"
  cat > "${workdir}/interrupted.sh" << 'EOF'
SCRIPT_DIR="$1"
SCRIPT_NAME=interrupted
. "${SCRIPT_DIR}/common-functions.sh"
make_temp_dir
echo "${temp_dir}" > "$2/interrupted-temp-dir"
init_working_tree_locks 'rm -rf -- "${temp_dir}"' || exit 1
lock_working_tree "$2/interrupted" || exit 1
kill -s INT "$$"
EOF
  interrupted_status=0
  with_default_sigint env TMPDIR="${workdir}/tmp" bash "${workdir}/interrupted.sh" "${REPO_DIR}" \
    "${workdir}" 2> "${workdir}/errors" || interrupted_status="$?"
  # A shell reports a command killed by a signal with an exit status greater than 128.
  if [ "${interrupted_status}" -le 128 ]; then
    fail "under bash, the interrupted script exited with status ${interrupted_status}, not greater than 128 (killed by a signal)"
  fi
  if [ -L "$(git -C "${workdir}/interrupted" rev-parse --absolute-git-dir)/manage-git-branches-lock" ]; then
    fail "under bash, SIGINT left the lock of a script that called make_temp_dir first"
  fi
  if [ -e "$(cat "${workdir}/interrupted-temp-dir")" ]; then
    fail "under bash, SIGINT left the temporary directory of a script that called make_temp_dir first"
  fi
  if [ -n "$(ls "${workdir}/tmp")" ]; then
    fail "under bash, SIGINT left files in the temporary directory: $(ls "${workdir}/tmp")"
  fi
fi

echo "${SCRIPT_NAME}: all tests passed"
