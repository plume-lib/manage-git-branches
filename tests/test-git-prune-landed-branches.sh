#!/bin/sh

# Tests `git-prune-landed-branches`, and the pruning that
# `git-orphaned-branches --remove` does.
#
# Usage:
#   tests/test-git-prune-landed-branches.sh
#
# The status code is 0 if all tests pass and 1 otherwise.
#
# The tests use local "remote" repositories, so they do not access the network.

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
COMMANDS_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)" || exit 1
GIT_PRUNE_LANDED_BRANCHES="${COMMANDS_DIR}/git-prune-landed-branches"
GIT_ORPHANED_BRANCHES="${COMMANDS_DIR}/git-orphaned-branches"

. "${SCRIPT_DIR}/lib-git-test-env.sh"
# shellcheck source=common-test-functions.sh
. "${SCRIPT_DIR}/common-test-functions.sh"

if [ "$#" -ne 0 ]; then
  echo "Usage: ${SCRIPT_NAME}" >&2
  exit 1
fi

failures=0

# Prints a message and records a test failure.
fail() {
  echo "${SCRIPT_NAME}: FAIL: $1" >&2
  failures=$((failures + 1))
}

testdir="$(mktemp -d)"
trap 'rm -rf "${testdir}"' EXIT
trap 'rm -rf "${testdir}"; trap - INT; kill -s INT "$$"' INT
trap 'rm -rf "${testdir}"; trap - TERM; kill -s TERM "$$"' TERM
if ! testdir="$(CDPATH='' cd -- "${testdir}" && pwd -P)" || [ -z "${testdir}" ]; then
  echo "${SCRIPT_NAME}: cannot resolve the temporary directory" >&2
  exit 1
fi

sanitize_git_env "${testdir}"

# Usage: make_clone NAME
# Creates, below ${testdir}/NAME, a bare remote `remote.git`, a working tree
# `upstream-work` that plays the role of the remote's other users, and a
# clone `repo` of the remote.  Sets ${remote}, ${upstream_work}, and ${clone}.
make_clone() {
  mkdir -p "${testdir}/$1"
  remote="${testdir}/$1/remote.git"
  git init -q --bare -b main "${remote}"
  upstream_work="${testdir}/$1/upstream-work"
  git clone -q "${remote}" "${upstream_work}" 2> /dev/null
  commit_file "${upstream_work}" a.txt 'a' 'Initial commit'
  git -C "${upstream_work}" push -q origin main
  clone="${testdir}/$1/repo"
  git clone -q "${remote}" "${clone}"
}

# Usage: push_branch BRANCH FILE
# Creates BRANCH in ${clone}, from main, with one commit that creates FILE,
# and pushes it to the remote with an upstream.
push_branch() {
  git -C "${clone}" branch -q "$1" main
  git -C "${clone}" worktree add -q "${testdir}/wt-$1" "$1"
  commit_file "${testdir}/wt-$1" "$2" "$1" "Commit on $1"
  git -C "${testdir}/wt-$1" push -q -u origin "$1" 2> /dev/null
  git -C "${clone}" worktree remove "${testdir}/wt-$1"
}

# Usage: squash_merge BRANCH
# Squash-merges BRANCH into main in ${upstream_work}, and deletes it from the
# remote.
squash_merge() {
  git -C "${upstream_work}" pull -q origin main
  git -C "${upstream_work}" fetch -q origin "$1"
  git -C "${upstream_work}" merge -q --squash FETCH_HEAD > /dev/null 2>&1
  git -C "${upstream_work}" commit -q -m "Squash-merged $1"
  git -C "${upstream_work}" push -q origin main
  git -C "${upstream_work}" push -q origin --delete "$1"
}

# Usage: expect_branch DESCRIPTION REPO BRANCH yes|no
# Checks that BRANCH exists in the repository REPO if the last argument is
# "yes", and that it does not if it is "no".
expect_branch() {
  if git -C "$2" rev-parse -q --verify "refs/heads/$3" > /dev/null; then
    eb_exists=yes
  else
    eb_exists=no
  fi
  if [ "${eb_exists}" != "$4" ]; then
    fail "$1: branch $3 exists: ${eb_exists}, expected $4"
  fi
}

###########################################################################
## git-prune-landed-branches
###########################################################################

make_clone direct

# A branch that was squash-merged and deleted from the remote:  its changes
# have landed, though its commit is on no other ref.
push_branch squashed s.txt
squash_merge squashed

# A branch that was merged with a merge commit and deleted from the remote:
# its commit is on main.
push_branch merged m.txt
git -C "${upstream_work}" pull -q origin main
git -C "${upstream_work}" fetch -q origin merged
git -C "${upstream_work}" merge -q --no-ff --no-edit FETCH_HEAD
git -C "${upstream_work}" push -q origin main
git -C "${upstream_work}" push -q origin --delete merged

# A branch that was deleted from the remote without landing.
push_branch abandoned x.txt
git -C "${upstream_work}" push -q origin --delete abandoned

# A branch that was deleted from the remote after landing, but that has a
# later commit that was never pushed.
push_branch extended e.txt
squash_merge extended
git -C "${clone}" worktree add -q "${testdir}/wt-extended" extended
commit_file "${testdir}/wt-extended" e2.txt 'e2' 'Unpushed commit on extended'
git -C "${clone}" worktree remove "${testdir}/wt-extended"

# A branch whose remote branch still exists.
push_branch alive l.txt

# A branch with no upstream, whose commit is on main.
git -C "${clone}" branch -q local main

# A branch that was squash-merged and deleted from the remote, but that a
# worktree whose directory exists has checked out.
push_branch held h.txt
squash_merge held
git -C "${clone}" worktree add -q "${testdir}/direct/repo-branch-held" held

# A branch that was squash-merged and deleted from the remote, in a worktree
# whose directory is gone.
push_branch vanished v.txt
squash_merge vanished
git -C "${clone}" worktree add -q "${testdir}/direct/repo-branch-vanished" vanished
rm -rf "${testdir}/direct/repo-branch-vanished"

# A branch that was deleted from the remote without landing, whose commit
# only a ref that belongs to no remote holds, as `pr-merge-analysis` makes.
push_branch scratch-held p.txt
git -C "${clone}" update-ref refs/remotes/pr/1 refs/heads/scratch-held
git -C "${upstream_work}" push -q origin --delete scratch-held

# A branch that was deleted from the remote without landing, whose commit
# only a stash holds, as the parent of the stash commit.
push_branch stashed st.txt
git -C "${clone}" worktree add -q "${testdir}/wt-stashed" stashed
echo 'changed' > "${testdir}/wt-stashed/st.txt"
git -C "${testdir}/wt-stashed" stash -q
git -C "${clone}" worktree remove "${testdir}/wt-stashed"
git -C "${upstream_work}" push -q origin --delete stashed

# A branch that was deleted from the remote without landing, whose commit
# only a ref of `git bisect` holds.
push_branch bisected b.txt
git -C "${clone}" update-ref refs/bisect/bad refs/heads/bisected
git -C "${upstream_work}" push -q origin --delete bisected

git -C "${clone}" fetch -q --prune origin

# Naming the repository twice, once through a linked worktree, prunes it once.
if ! "${GIT_PRUNE_LANDED_BRANCHES}" "${clone}" "${testdir}/direct/repo-branch-held" \
  > "${testdir}/out" 2> "${testdir}/err"; then
  fail "git-prune-landed-branches: exited with a failure status: $(cat "${testdir}/err")"
fi
if [ -s "${testdir}/out" ]; then
  fail "git-prune-landed-branches: printed to standard output: $(cat "${testdir}/out")"
fi

expect_branch 'squash-merged branch' "${clone}" squashed no
expect_branch 'merged branch' "${clone}" merged no
expect_branch 'unlanded branch' "${clone}" abandoned yes
expect_branch 'landed branch with a later commit' "${clone}" extended yes
expect_branch 'branch on the remote' "${clone}" alive yes
expect_branch 'branch with no upstream' "${clone}" local yes
expect_branch 'branch of a worktree that exists' "${clone}" held yes
expect_branch 'branch of a worktree whose directory is gone' "${clone}" vanished no
expect_branch 'branch held only by a ref of no remote' "${clone}" scratch-held yes
expect_branch 'branch held only by a stash' "${clone}" stashed yes
expect_branch 'branch held only by a ref of git bisect' "${clone}" bisected yes
expect_branch 'current branch' "${clone}" main yes
if git -C "${clone}" worktree list --porcelain | grep -q -x -F "worktree ${testdir}/direct/repo-branch-vanished"; then
  fail 'worktree whose directory is gone: its registration remains'
fi
if ! git -C "${clone}" worktree list --porcelain | grep -q -x -F "worktree ${testdir}/direct/repo-branch-held"; then
  fail 'worktree that exists: its registration is gone'
fi

# A directory that is in no git working tree is an error, but the other
# directories are still pruned.
mkdir "${testdir}/not-a-repo"
git -C "${clone}" branch -q --track squashed2 origin/main 2> /dev/null
git -C "${clone}" config branch.squashed2.merge refs/heads/squashed2
if "${GIT_PRUNE_LANDED_BRANCHES}" "${testdir}/not-a-repo" "${clone}" 2> "${testdir}/err"; then
  fail 'directory in no working tree: expected a failure status'
fi
if ! grep -q 'not in a git working tree' "${testdir}/err"; then
  fail "directory in no working tree: no diagnostic: $(cat "${testdir}/err")"
fi
expect_branch 'branch whose upstream never existed, after an error' "${clone}" squashed2 no

# The default DIRECTORY is the current directory, and an option is an error.
git -C "${clone}" branch -q -D squashed2 2> /dev/null
if (cd "${testdir}/not-a-repo" && "${GIT_PRUNE_LANDED_BRANCHES}") 2> /dev/null; then
  fail 'no DIRECTORY, in no working tree: expected a failure status'
fi
if "${GIT_PRUNE_LANDED_BRANCHES}" --remove 2> /dev/null; then
  fail 'unknown option: expected a failure status'
fi

###########################################################################
## git-orphaned-branches --remove
###########################################################################

# A directory that holds a clone with a landed branch and no branch
# directory, and a clone below another directory.
mkdir -p "${testdir}/scan"
make_clone scan/top
push_branch top-landed t.txt
squash_merge top-landed
git -C "${clone}" fetch -q --prune origin
top_clone="${clone}"
make_clone scan/sub/nested
push_branch nested-landed n.txt
squash_merge nested-landed
git -C "${clone}" fetch -q --prune origin
nested_clone="${clone}"
# A clone below a `.cache` directory, which the scan does not examine.
make_clone scan/.cache/cached
push_branch cached-landed c.txt
squash_merge cached-landed
git -C "${clone}" fetch -q --prune origin
cached_clone="${clone}"
# A `.git` directory that git cannot open, which is no error.
mkdir -p "${testdir}/scan/broken/.git"

# Without --remove, nothing is pruned.
(cd "${testdir}/scan" && "${GIT_ORPHANED_BRANCHES}") > /dev/null 2>&1
expect_branch 'git-orphaned-branches without --remove' "${top_clone}" top-landed yes

if ! (cd "${testdir}/scan" && "${GIT_ORPHANED_BRANCHES}" --remove) 2> "${testdir}/err"; then
  fail "git-orphaned-branches --remove: exited with a failure status: $(cat "${testdir}/err")"
fi
expect_branch 'git-orphaned-branches --remove, clone below' "${top_clone}" top-landed no
expect_branch 'git-orphaned-branches --remove, nested clone' "${nested_clone}" nested-landed no
expect_branch 'git-orphaned-branches --remove, clone below .cache' "${cached_clone}" cached-landed yes

# The repository of the current directory is pruned too.
if ! (cd "${cached_clone}" && "${GIT_ORPHANED_BRANCHES}" --remove) 2> "${testdir}/err"; then
  fail "git-orphaned-branches --remove in a clone: exited with a failure status: $(cat "${testdir}/err")"
fi
expect_branch 'git-orphaned-branches --remove, current clone' "${cached_clone}" cached-landed no

if [ "${failures}" -ne 0 ]; then
  echo "${SCRIPT_NAME}: ${failures} failure(s)" >&2
  exit 1
fi
