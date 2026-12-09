#!/bin/sh

# Tests `is-deleted-branch` and the way `git-orphaned-branches` uses it.
#
# Usage:
#   tests/test-is-deleted-branch.sh
#
# The status code is 0 if all tests pass and 1 otherwise.
#
# The tests use a local "remote" repository, so they do not access the network.

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
COMMANDS_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)" || exit 1
IS_DELETED_BRANCH="${COMMANDS_DIR}/is-deleted-branch"
GIT_ORPHANED_BRANCHES="${COMMANDS_DIR}/git-orphaned-branches"

. "${SCRIPT_DIR}/lib-git-test-env.sh"

failures=0

# Prints a message and records a test failure.
fail() {
  echo "${SCRIPT_NAME}: FAIL: $1" >&2
  failures=$((failures + 1))
}

# Usage: expect_status EXPECTED DIRECTORY DESCRIPTION
# Runs `is-deleted-branch DIRECTORY` and checks its status code.
expect_status() {
  expected="$1"
  dir="$2"
  description="$3"
  "${IS_DELETED_BRANCH}" "${dir}" > /dev/null 2>&1
  actual="$?"
  if [ "${actual}" -ne "${expected}" ]; then
    fail "${description}: expected status ${expected}, got ${actual}"
  fi
}

# Usage: expect_status_from CWD EXPECTED DIRECTORY DESCRIPTION
# Runs `is-deleted-branch DIRECTORY` with CWD as the current directory, and
# checks its status code.  The current directory matters when DIRECTORY is the
# empty string, because `git -C ''` operates on the current directory.
expect_status_from() {
  cwd="$1"
  expected="$2"
  dir="$3"
  description="$4"
  (CDPATH='' cd -- "${cwd}" && "${IS_DELETED_BRANCH}" "${dir}") > /dev/null 2>&1
  actual="$?"
  if [ "${actual}" -ne "${expected}" ]; then
    fail "${description}: expected status ${expected}, got ${actual}"
  fi
}

# Usage: expect_usage_error DESCRIPTION ARGUMENT...
# Runs `is-deleted-branch` with the given arguments and checks that it reports
# a usage error, which is status 64 rather than any of the statuses that answer
# the question.
expect_usage_error() {
  description="$1"
  shift
  "${IS_DELETED_BRANCH}" "$@" > /dev/null 2>&1
  actual="$?"
  if [ "${actual}" -ne 64 ]; then
    fail "${description}: expected status 64, got ${actual}"
  fi
}

# Usage: expect_failure_message COMMAND DIRECTORY DESCRIPTION
# Runs `COMMAND DIRECTORY`, and checks that it exits with status 3, meaning
# that the question could not be answered, and complains on standard error
# that it cannot list the remote's branches.
expect_failure_message() {
  cmd="$1"
  dir="$2"
  description="$3"
  stderr_file="${testdir}/stderr"
  "${cmd}" "${dir}" > /dev/null 2> "${stderr_file}"
  actual="$?"
  if [ "${actual}" -ne 3 ]; then
    fail "${description}: expected status 3, got ${actual}"
  fi
  if ! grep -q 'cannot list branches of remote' "${stderr_file}"; then
    fail "${description}: expected \"cannot list branches of remote\" on standard error, got [$(cat "${stderr_file}")]"
  fi
}

# Usage: expect_batch_option DESCRIPTION
# Checks that the SSH invocations recorded since the argument file was last
# emptied used Plink's and Putty's `-batch` rather than OpenSSH's
# `-o BatchMode=yes`.
expect_batch_option() {
  if [ ! -s "${ssh_arguments}" ]; then
    fail "$1: the SSH command was not invoked"
  elif grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
    fail "$1: invocation included \"-o BatchMode=yes\""
  elif ! grep -q -- '-batch' "${ssh_arguments}"; then
    fail "$1: invocation did not include \"-batch\", got [$(cat "${ssh_arguments}")]"
  fi
}

# Usage: repo_state DIRECTORY
# Prints a summary of everything that `is-deleted-branch` must not change:
# the commits that are reachable from any ref, and the working tree status.
repo_state() {
  git -C "$1" log --all --format='%H %d' 2>&1
  git -C "$1" status --porcelain 2>&1
}

testdir="$(mktemp -d)"
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
# `chmod` restores the permissions of the deliberately unwritable directory
# created below, so that `rm -rf` can remove it.
trap 'chmod -R u+w "${testdir}" 2> /dev/null; rm -rf "${testdir}"' EXIT
trap 'chmod -R u+w "${testdir}" 2> /dev/null; rm -rf "${testdir}"; trap - INT; kill -s INT "$$"' INT
trap 'chmod -R u+w "${testdir}" 2> /dev/null; rm -rf "${testdir}"; trap - TERM; kill -s TERM "$$"' TERM

sanitize_git_env "${testdir}"

## Create a remote repository with branches "main", "live", and "dead".
remote="${testdir}/myrepo-remote.git"
git init -q --bare -b main "${remote}"
git clone -q "${remote}" "${testdir}/setup" 2> /dev/null
(
  cd "${testdir}/setup" || exit 1
  echo 'first' > file.txt
  git add file.txt
  git commit -q -m 'First commit'
  git push -q -u origin main
  for branch in live dead; do
    git checkout -q -b "${branch}" main
    echo "${branch}" > "${branch}.txt"
    git add "${branch}.txt"
    git commit -q -m "Commit on ${branch}"
    git push -q -u origin "${branch}"
  done
) || exit 1

## Create a working tree for each branch.
for branch in live dead; do
  git clone -q -b "${branch}" "${remote}" "${testdir}/myrepo-branch-${branch}"
  # Exercise branch-name lookup when a tag makes the short ref ambiguous.
  git -C "${testdir}/myrepo-branch-${branch}" tag "${branch}"
done

## Create a working tree for each branch that has no upstream configuration.
## Neither `git checkout -b BRANCH` (which `git-new-branch` runs) nor
## `git push REMOTE BRANCH` sets one, so such a working tree is common.
for branch in live dead; do
  dir="${testdir}/myrepo-branch-notracking-${branch}"
  git clone -q -b "${branch}" "${remote}" "${dir}"
  git -C "${dir}" config --unset "branch.${branch}.remote"
  git -C "${dir}" config --unset-all "branch.${branch}.merge"
done

## A working tree with no upstream configuration whose only remote is not
## named "origin".
git clone -q -b live "${remote}" "${testdir}/myrepo-branch-otherremote"
git -C "${testdir}/myrepo-branch-otherremote" remote rename origin upstream
git -C "${testdir}/myrepo-branch-otherremote" config --unset branch.live.remote
git -C "${testdir}/myrepo-branch-otherremote" config --unset-all branch.live.merge

## A working tree whose branch was never pushed, but which has a stale
## remote-tracking ref for a branch of the same name that someone else pushed
## and deleted, and that this working tree never pruned.  Such a ref is no
## sign that this branch was pushed.
staleref="${testdir}/myrepo-branch-staleref"
git clone -q "${remote}" "${staleref}"
## `git checkout -b` sets no upstream configuration, so there is none to unset.
git -C "${staleref}" checkout -q -b dead
echo 'unpushed' > "${staleref}/unpushed.txt"
git -C "${staleref}" add unpushed.txt
git -C "${staleref}" commit -q -m 'Unpushed commit on a never-pushed branch'

## A working tree with no upstream configuration whose remote-tracking refs are
## pruned.  Pruning deletes the only sign that the branch was pushed.
pruned="${testdir}/myrepo-branch-pruned"
git clone -q -b dead "${remote}" "${pruned}"
git -C "${pruned}" config --unset branch.dead.remote
git -C "${pruned}" config --unset-all branch.dead.merge

## A working tree with no upstream configuration whose remote-tracking refs are
## in a location of their own, because the remote has a fetch refspec other
## than the default one.
customrefspec="${testdir}/myrepo-branch-customrefspec"
git clone -q -b dead "${remote}" "${customrefspec}"
git -C "${customrefspec}" config --unset branch.dead.remote
git -C "${customrefspec}" config --unset-all branch.dead.merge
git -C "${customrefspec}" config remote.origin.fetch \
  '+refs/heads/*:refs/custom/origin/*'
git -C "${customrefspec}" update-ref refs/custom/origin/dead \
  refs/remotes/origin/dead
git -C "${customrefspec}" update-ref -d refs/remotes/origin/dead

## A working tree whose `branch.BRANCH.merge` names a ref that no longer
## exists in the remote, but whose `branch.BRANCH.remote` is unset.  Git
## ignores `branch.BRANCH.merge` in that case, so this branch's upstream is
## the branch of the same name.
mergeonly="${testdir}/myrepo-branch-mergeonly"
git clone -q -b live "${remote}" "${mergeonly}"
git -C "${mergeonly}" config --unset branch.live.remote
git -C "${mergeonly}" config branch.live.merge refs/heads/dead

## A working tree in which `branch.BRANCH.pushRemote`, `remote.pushDefault`,
## and `branch.BRANCH.remote` all name different remotes.  The branch exists
## in the latter two and was deleted in the first, which is the one that
## `git push` uses.  The working tree has a commit that it never pushed, so
## the push that its reflog records is the only sign that it pushed at all.
pushremote="${testdir}/myrepo-branch-pushremote"
git init -q --bare -b main "${testdir}/myrepo-pushremote.git"
git init -q --bare -b main "${testdir}/myrepo-pushdefault.git"
git clone -q -b live "${remote}" "${pushremote}"
git -C "${pushremote}" remote add pushremote "${testdir}/myrepo-pushremote.git"
git -C "${pushremote}" remote add pushdefault "${testdir}/myrepo-pushdefault.git"
git -C "${pushremote}" push -q pushremote live
git -C "${pushremote}" push -q pushdefault live
git -C "${pushremote}" config branch.live.pushRemote pushremote
git -C "${pushremote}" config remote.pushDefault pushdefault
echo 'unpushed' > "${pushremote}/unpushed.txt"
git -C "${pushremote}" add unpushed.txt
git -C "${pushremote}" commit -q -m 'Commit made after pushing'
## Delete the branch in the remote itself rather than with
## `git push --delete`, which would also delete the remote-tracking ref.
git -C "${testdir}/myrepo-pushremote.git" update-ref -d refs/heads/live

## A working tree whose branch was never pushed, and whose remote's fetch
## refspec maps every ref to itself, as `git remote add --mirror=fetch` sets
## it.  That refspec maps the branch to the branch, and the branch is
## trivially at its own commit, which is no sign that it was pushed.
mirrorrefspec="${testdir}/myrepo-branch-mirrorrefspec"
git clone -q "${remote}" "${mirrorrefspec}"
git -C "${mirrorrefspec}" checkout -q -b mirrorrefspec
git -C "${mirrorrefspec}" config remote.origin.fetch '+refs/*:refs/*'
echo 'unpushed' > "${mirrorrefspec}/unpushed.txt"
git -C "${mirrorrefspec}" add unpushed.txt
git -C "${mirrorrefspec}" commit -q -m 'Unpushed commit on a never-pushed branch'

## A working tree with upstream configuration whose `remote.pushDefault` names
## a remote that this clone does not have, as a `~/.gitconfig` that names a
## fork does in every clone of a repository that the user has not forked.
## The branch's own upstream configuration answers the question.
pushdefaultabsent="${testdir}/myrepo-branch-pushdefaultabsent"
git clone -q -b dead "${remote}" "${pushdefaultabsent}"
git -C "${pushdefaultabsent}" config remote.pushDefault absent-fork

## Working trees whose remote fetches from one repository and pushes to
## another, as a clone that fetches from an upstream repository and pushes to
## a fork does by setting `remote.<name>.pushurl`.
## * The branch of "pushurl-live" exists only in the repository that it
##   pushes to.
## * The branch of "pushurl-upstream" exists only in the repository that it
##   fetches from, as an upstream branch that `git clone -b` set up does; it
##   is "live", which this test never deletes from that repository.
## * The branch of "pushurl-gone" was pushed and then deleted from the
##   repository that it pushes to, and the repository that it fetches from
##   never had it.
## * "pushurl-two" has two push URLs; the first names no repository, and the
##   second names the one that has the branch.
## * The push URL of "pushurl-secret" holds a password and names no
##   repository, and the repository that it fetches from lacks its branch.
## * The push URL of "pushurl-insteadof" is rewritten by `url.<base>.insteadOf`
##   to the URL of a repository that has the branch, which another
##   `url.<base>.insteadOf` would rewrite to name no repository.  `git push`
##   rewrites a URL only once.
pushurlfork="${testdir}/myrepo-pushurl-fork.git"
git init -q --bare -b main "${pushurlfork}"
pushurllive="${testdir}/myrepo-branch-pushurl-live"
git clone -q "${remote}" "${pushurllive}"
git -C "${pushurllive}" config remote.origin.pushurl "${pushurlfork}"
git -C "${pushurllive}" checkout -q -b pushurl-live
git -C "${pushurllive}" push -q -u origin pushurl-live
pushurlupstream="${testdir}/myrepo-branch-pushurl-upstream"
git clone -q -b live "${remote}" "${pushurlupstream}"
git -C "${pushurlupstream}" config remote.origin.pushurl "${pushurlfork}"
pushurlgone="${testdir}/myrepo-branch-pushurl-gone"
git clone -q "${remote}" "${pushurlgone}"
git -C "${pushurlgone}" config remote.origin.pushurl "${pushurlfork}"
git -C "${pushurlgone}" checkout -q -b pushurl-gone
git -C "${pushurlgone}" push -q -u origin pushurl-gone
git -C "${pushurlgone}" push -q origin :pushurl-gone
pushurltwo="${testdir}/myrepo-branch-pushurl-two"
git clone -q "${remote}" "${pushurltwo}"
git -C "${pushurltwo}" config remote.origin.pushurl "${pushurlfork}"
git -C "${pushurltwo}" checkout -q -b pushurl-two
git -C "${pushurltwo}" push -q -u origin pushurl-two
git -C "${pushurltwo}" config --unset-all remote.origin.pushurl
git -C "${pushurltwo}" config --add remote.origin.pushurl \
  "${testdir}/myrepo-no-such-fork.git"
git -C "${pushurltwo}" config --add remote.origin.pushurl "${pushurlfork}"
pushurlsecret="${testdir}/myrepo-branch-pushurl-secret"
git clone -q "${remote}" "${pushurlsecret}"
git -C "${pushurlsecret}" config remote.origin.pushurl \
  "file://user:s3cret@${testdir}/myrepo-no-such-fork.git"
git -C "${pushurlsecret}" checkout -q -b pushurl-secret
git -C "${pushurlsecret}" config branch.pushurl-secret.remote origin
git -C "${pushurlsecret}" config branch.pushurl-secret.merge \
  refs/heads/pushurl-secret
pushurlinsteadof="${testdir}/myrepo-branch-pushurl-insteadof"
git clone -q "${remote}" "${pushurlinsteadof}"
git -C "${pushurlinsteadof}" config remote.origin.pushurl \
  "${testdir}/myrepo-alias-a/fork.git"
git -C "${pushurlinsteadof}" config \
  "url.${testdir}/myrepo-alias-b/.insteadOf" "${testdir}/myrepo-alias-a/"
git -C "${pushurlinsteadof}" config \
  "url.${testdir}/myrepo-alias-c/.insteadOf" "${testdir}/myrepo-alias-b/"
git init -q --bare -b main "${testdir}/myrepo-alias-b/fork.git"
git -C "${pushurlinsteadof}" checkout -q -b pushurl-insteadof
git -C "${pushurlinsteadof}" push -q -u origin pushurl-insteadof

## A working tree whose branch was never pushed and was started from another
## remote branch, the one that is deleted below.  `git checkout -b BRANCH
## origin/OTHER` sets `branch.BRANCH.merge` to OTHER, someone else's branch,
## whose deletion says nothing about this one.  The working tree holds a file
## that is not yet added, which removing the directory would lose.
otherbranch="${testdir}/myrepo-branch-otherbranch"
git clone -q "${remote}" "${otherbranch}"
git -C "${otherbranch}" checkout -q -b otherbranch origin/dead
echo 'new' > "${otherbranch}/new.txt"

## Working trees whose branches were pushed under another name, with
## `git push -u origin BRANCH:OTHER`.  The first remote branch is deleted
## below, and the second one is not.
for renamed in renamed-dead renamed-live; do
  git clone -q "${remote}" "${testdir}/myrepo-branch-${renamed}"
  git -C "${testdir}/myrepo-branch-${renamed}" checkout -q -b "${renamed}"
  git -C "${testdir}/myrepo-branch-${renamed}" push -q -u origin \
    "${renamed}:${renamed}-remote"
done

## A working tree in a clone that `git clone --single-branch` made, whose
## branch was pushed under another name.  No fetch refspec maps the remote
## branch to a remote-tracking ref, so nothing in the clone shows the
## upstream configuration to be someone else's.
singlebranch="${testdir}/myrepo-branch-singlebranch"
git clone -q --single-branch -b live "${remote}" "${singlebranch}"
git -C "${singlebranch}" checkout -q -b singlebranch
git -C "${singlebranch}" push -q -u origin singlebranch:singlebranch-remote

## A working tree whose branch was started from a remote branch that the
## same clone pushed earlier, from a local branch of that name.  The push that
## the remote-tracking ref's reflog records is not a push of this branch,
## which holds a file that it never pushed.  The remote branch is deleted
## below.  The push gets a time in the past, because reflog times have a
## resolution of one second.
pushedother="${testdir}/myrepo-branch-pushedother"
git clone -q "${remote}" "${pushedother}"
git -C "${pushedother}" checkout -q -b pushed-dead
echo 'pushed' > "${pushedother}/pushed.txt"
git -C "${pushedother}" add pushed.txt
git -C "${pushedother}" commit -q -m 'Commit on a branch that is pushed'
GIT_COMMITTER_DATE='@1600000000 +0000' git -C "${pushedother}" push -q origin \
  pushed-dead
git -C "${pushedother}" checkout -q -b pushedother origin/pushed-dead
echo 'unpushed' > "${pushedother}/unpushed.txt"
git -C "${pushedother}" add unpushed.txt
git -C "${pushedother}" commit -q -m 'Unpushed commit'

## Make the remote's "live" branch have a commit that the working tree lacks.
## A `git pull` in the working tree would fetch this commit.
(
  cd "${testdir}/setup" || exit 1
  git checkout -q live
  echo 'more' >> live.txt
  git commit -q -a -m 'Another commit on live'
  git push -q origin live
) || exit 1

## A linked worktree, and a submodule's working tree.  Each is a working
## tree whose `.git` is a file rather than a directory, and the question
## applies to each of them:  status 2 says "not the top level of a working
## tree", which neither of these is.
##
## Neither pathname contains "-branch-", so `git-orphaned-branches` does not
## consider them in the scan at the end of this file.
linkedworktree="${testdir}/myrepo-linked-worktree"
git clone -q -b live "${remote}" "${testdir}/myrepo-worktree-host"
git -C "${testdir}/myrepo-worktree-host" worktree add -q "${linkedworktree}" dead

superproject="${testdir}/myrepo-superproject"
git init -q -b main "${superproject}"
echo 'superproject' > "${superproject}/super.txt"
git -C "${superproject}" add super.txt
git -C "${superproject}" commit -q -m 'Commit in the superproject'
# git 2.38.1 and later refuse the "file" transport for a submodule unless
# `protocol.file.allow` permits it.
git -C "${superproject}" -c protocol.file.allow=always submodule add -q \
  -b dead "${remote}" sub
git -C "${superproject}" commit -q -m 'Add the submodule'
submodule="${superproject}/sub"

## Delete the "dead" branch in the remote, the remote branch that
## "renamed-dead" was pushed to, and the one that "pushedother" started from.
git -C "${testdir}/setup" push -q origin --delete dead renamed-dead-remote \
  pushed-dead

## Pruning the working tree above deletes its remote-tracking ref for the
## deleted branch, and the ref's reflog along with it.
git -C "${pruned}" fetch -q --prune origin

## A working tree whose branch was never pushed.
git clone -q "${remote}" "${testdir}/myrepo-branch-brandnew"
git -C "${testdir}/myrepo-branch-brandnew" checkout -q -b brandnew

## A working tree with a detached HEAD, which is on no branch at all.
git clone -q "${remote}" "${testdir}/myrepo-branch-detached"
git -C "${testdir}/myrepo-branch-detached" checkout -q --detach HEAD

## A working tree whose branch tracks a non-head ref in the remote.
git -C "${testdir}/setup" tag upstream-tag
git -C "${testdir}/setup" push -q origin upstream-tag
git clone -q -b live "${remote}" "${testdir}/myrepo-branch-tag-upstream"
git -C "${testdir}/myrepo-branch-tag-upstream" config branch.live.merge \
  refs/tags/upstream-tag

## A working tree with multiple configured upstream refs, one deleted and one
## live.  The branch is active if any configured upstream ref exists.
git clone -q -b live "${remote}" "${testdir}/myrepo-branch-multiple-upstreams"
git -C "${testdir}/myrepo-branch-multiple-upstreams" config --unset-all branch.live.merge
git -C "${testdir}/myrepo-branch-multiple-upstreams" config --add branch.live.merge \
  refs/heads/dead
git -C "${testdir}/myrepo-branch-multiple-upstreams" config --add branch.live.merge \
  refs/heads/live

## A working tree whose remote repository cannot be reached.
git clone -q -b live "${remote}" "${testdir}/myrepo-branch-unreachable"
ssh_arguments="${testdir}/ssh-arguments"
fake_ssh="${testdir}/fake-ssh"
cat > "${fake_ssh}" << 'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "${SSH_ARGUMENTS_FILE}"
echo 'fake-ssh: connection refused' >&2
exit 1
EOF
chmod +x "${fake_ssh}"
SSH_ARGUMENTS_FILE="${ssh_arguments}"
export SSH_ARGUMENTS_FILE
git -C "${testdir}/myrepo-branch-unreachable" config core.sshCommand "${fake_ssh}"
git -C "${testdir}/myrepo-branch-unreachable" config ssh.variant ssh
git -C "${testdir}/myrepo-branch-unreachable" remote set-url origin \
  'ssh://example.invalid/no-such-repo.git'

## A working tree whose remote repository cannot be reached and whose upstream
## ref is outside refs/heads/, so that `is_deleted_branch` asks the remote
## about that ref rather than listing the remote's branches.
unreachabletag="${testdir}/myrepo-branch-unreachable-tag"
git clone -q -b live "${remote}" "${unreachabletag}"
git -C "${unreachabletag}" config branch.live.merge refs/tags/upstream-tag
git -C "${unreachabletag}" config core.sshCommand "${fake_ssh}"
git -C "${unreachabletag}" config ssh.variant ssh
git -C "${unreachabletag}" remote set-url origin \
  'ssh://example.invalid/no-such-repo.git'

## A working tree whose branch was never pushed and whose remote cannot be
## reached.  Answering must not require the network.
neverpushed="${testdir}/myrepo-branch-neverpushed"
git clone -q "${remote}" "${neverpushed}"
git -C "${neverpushed}" checkout -q -b neverpushed
git -C "${neverpushed}" config core.sshCommand "${fake_ssh}"
git -C "${neverpushed}" config ssh.variant ssh
git -C "${neverpushed}" remote set-url origin \
  'ssh://example.invalid/no-such-repo.git'

## A working tree of an empty repository.  Its branch has no commit, and yet
## `git clone` gives that branch upstream configuration.
git init -q --bare -b main "${testdir}/myrepo-empty.git"
git clone -q "${testdir}/myrepo-empty.git" "${testdir}/myrepo-branch-unborn" \
  2> /dev/null

## A directory that is not a clone.
mkdir "${testdir}/myrepo-branch-notaclone"

## Directories that hold nothing but Eclipse `.project` files, which is what a
## branch directory leaves behind when its working tree is gone, and
## directories that hold something else besides.  None of these names contains
## "-branch-", so `git-orphaned-branches` does not consider them in the scan at
## the end of this file; `tests/test-git-orphaned-branches.sh` tests the scan.

## The shape that Eclipse leaves:  a `.project` file at the top level, one in
## each project directory below it, and an empty `bin` beside each of those.
leftover="${testdir}/dotproject-leftover"
mkdir -p "${leftover}/covered-class/bin" "${leftover}/replacecall/bin"
: > "${leftover}/.project"
: > "${leftover}/covered-class/.project"
: > "${leftover}/replacecall/.project"

## Nothing but the `.project` file itself.
mkdir "${testdir}/dotproject-only"
: > "${testdir}/dotproject-only/.project"

## A `.project` file beside a file that is not one.
mkdir "${testdir}/dotproject-plus-file"
: > "${testdir}/dotproject-plus-file/.project"
: > "${testdir}/dotproject-plus-file/other"

## A `.project` file, and a file that is not one further down.  The criterion
## covers the whole tree, not just the top level.
mkdir -p "${testdir}/dotproject-deep-file/sub/deeper"
: > "${testdir}/dotproject-deep-file/.project"
: > "${testdir}/dotproject-deep-file/sub/.project"
: > "${testdir}/dotproject-deep-file/sub/deeper/other"

## A `.project` file beside a symbolic link with no target.  A link is content
## even when it names nothing.
mkdir "${testdir}/dotproject-plus-symlink"
: > "${testdir}/dotproject-plus-symlink/.project"
ln -s no-such-file "${testdir}/dotproject-plus-symlink/dangling"

## An empty directory, which holds no `.project` file and is the leftover of
## nothing.
mkdir "${testdir}/dotproject-empty"

## A `.project` file below the directory but not in it, which is what a
## branch whose Eclipse projects were all below its top level leaves behind.
mkdir -p "${testdir}/dotproject-nested-only/sub"
: > "${testdir}/dotproject-nested-only/sub/.project"

## A tree of nothing but empty directories, which holds no `.project` file
## anywhere and is the leftover of nothing.
mkdir -p "${testdir}/dotproject-empty-tree/sub/deeper"

## Python build output:  a `.venv` directory and a `*.egg-info` directory.
## Their contents are not examined, so the file inside each would otherwise be
## content.
mkdir -p "${testdir}/python-leftover/.venv/bin" \
  "${testdir}/python-leftover/myproject.egg-info"
: > "${testdir}/python-leftover/.venv/bin/python"
: > "${testdir}/python-leftover/myproject.egg-info/PKG-INFO"

## A `*.egg-info` directory below the directory, beside a `.project` file, as
## in a `src` layout.
mkdir -p "${testdir}/python-nested-egg-info/src/myproject.egg-info"
: > "${testdir}/python-nested-egg-info/.project"

## A `.venv` directory beside a file that is not a leftover.
mkdir -p "${testdir}/python-plus-file/.venv"
: > "${testdir}/python-plus-file/other"

## A regular file named `.venv`, which is not a virtual environment.
mkdir "${testdir}/python-venv-file"
: > "${testdir}/python-venv-file/.venv"

## A symbolic link named `.venv` to a directory, which is content like any
## other link.
mkdir -p "${testdir}/python-venv-symlink" "${testdir}/venv-target"
ln -s ../venv-target "${testdir}/python-venv-symlink/.venv"

## A `.venv` directory that holds a git clone, as
## `pip install -e git+URL#egg=NAME` makes in `.venv/src/`.  The clone can hold
## unpushed work, so the `.venv` is not a leftover.
mkdir -p "${testdir}/python-venv-checkout/.venv/src/mylib/.git"
: > "${testdir}/python-venv-checkout/.venv/src/mylib/setup.py"

## A `.venv` directory that holds a directory that the user cannot write, as
## when a container running as root created it.  This is what remains when
## `rm -rf` of a branch directory cannot remove such files, and it is a
## leftover.  The superuser can write any directory, so skip this case when
## running as root.
unwritable=0
if [ "$(id -u)" -ne 0 ]; then
  unwritable=1
  mkdir -p "${testdir}/python-venv-unwritable/.venv/lib"
  : > "${testdir}/python-venv-unwritable/.venv/lib/module.py"
  chmod 555 "${testdir}/python-venv-unwritable/.venv/lib"
fi

## Directories of leftovers in a working tree.  One holds a `*.egg-info`
## directory whose file the working tree tracks, as a test fixture can, so it
## is part of the working tree.  The other holds a `.venv` directory that the
## working tree does not track, as in a home directory that is a repository
## of configuration files, so it is a leftover.
git init -q -b main "${testdir}/python-in-repo"
mkdir -p "${testdir}/python-in-repo/pkg-tracked/pkg.egg-info" \
  "${testdir}/python-in-repo/pkg-untracked/.venv"
: > "${testdir}/python-in-repo/pkg-tracked/pkg.egg-info/PKG-INFO"
git -C "${testdir}/python-in-repo" add pkg-tracked
git -C "${testdir}/python-in-repo" commit -q -m 'Track a fixture'

## A working tree that holds a `.project` file, as an Eclipse project's clone
## does.  Its branch still exists in the remote, and the `.git` directory
## beside the `.project` file is what keeps the criterion above from applying.
git clone -q -b live "${remote}" "${testdir}/myrepo-live-project"
: > "${testdir}/myrepo-live-project/.project"

## A path that does not exist, and a path that exists but is not a directory.
## Neither name contains "-branch-", so `git-orphaned-branches` does not scan
## them.
nonexistent="${testdir}/nonexistent"
plainfile="${testdir}/plainfile"
: > "${plainfile}"

## A subdirectory of a clone whose branch was deleted.  It is not itself a
## clone, even though git commands run in it operate on the clone.
mkdir "${testdir}/myrepo-branch-dead/subdirectory"

## The tests.

# `is-deleted-branch` must not modify the directory that it inspects.  This is
# the test that fails when `is-deleted-branch` is implemented using `git pull`.
for branch in live dead brandnew; do
  dir="${testdir}/myrepo-branch-${branch}"
  before="$(repo_state "${dir}")"
  "${IS_DELETED_BRANCH}" "${dir}" > /dev/null 2>&1
  after="$(repo_state "${dir}")"
  if [ "${before}" != "${after}" ]; then
    fail "is-deleted-branch modified ${dir}"
    echo "before:" >&2
    echo "${before}" >&2
    echo "after:" >&2
    echo "${after}" >&2
  fi
done

expect_status 1 "${testdir}/myrepo-branch-live" 'branch that exists in the remote'
expect_status 0 "${testdir}/myrepo-branch-dead" 'branch that was deleted in the remote'
expect_status 3 "${testdir}/myrepo-branch-brandnew" 'branch that was never pushed'
expect_status 1 "${testdir}/myrepo-branch-notracking-live" \
  'branch with no upstream configuration that exists in the remote'
expect_status 0 "${testdir}/myrepo-branch-notracking-dead" \
  'branch with no upstream configuration that was deleted in the remote'
expect_status 1 "${testdir}/myrepo-branch-otherremote" \
  'branch with no upstream configuration whose remote is not named "origin"'
expect_status 3 "${staleref}" \
  'never-pushed branch with a stale remote-tracking ref of the same name'
expect_status 3 "${pruned}" \
  'branch with no upstream configuration whose remote-tracking refs are pruned'
expect_status 0 "${customrefspec}" \
  'branch with no upstream configuration and a non-default fetch refspec'
expect_status 1 "${mergeonly}" \
  'branch whose branch.BRANCH.merge is set but whose branch.BRANCH.remote is not'
expect_status 0 "${pushremote}" \
  'branch that was deleted in the remote that branch.BRANCH.pushRemote names'
expect_status 3 "${mirrorrefspec}" \
  'never-pushed branch whose fetch refspec maps the branch to itself'
expect_status 0 "${pushdefaultabsent}" \
  'branch whose remote.pushDefault names a remote that the clone lacks'
expect_status 1 "${pushurllive}" \
  'branch that exists only at the push URL that remote.NAME.pushurl sets'
expect_status 1 "${pushurlupstream}" \
  'branch that exists at the fetch URL but not at the push URL'
expect_status 0 "${pushurlgone}" \
  'branch that was deleted at the push URL and never existed at the fetch URL'
expect_status 1 "${pushurlinsteadof}" \
  'branch at a push URL that url.BASE.insteadOf rewrites'
pushurl_stderr="${testdir}/pushurl-stderr"
"${IS_DELETED_BRANCH}" "${pushurltwo}" > /dev/null 2> "${pushurl_stderr}"
actual="$?"
if [ "${actual}" -ne 1 ]; then
  fail "branch at the second of two push URLs: expected status 1, got ${actual}"
fi
if [ -s "${pushurl_stderr}" ]; then
  fail "branch at the second of two push URLs: expected no warning, got [$(cat "${pushurl_stderr}")]"
fi
expect_failure_message "${IS_DELETED_BRANCH}" "${pushurlsecret}" \
  'branch whose push URL holds a password and names no repository'
"${IS_DELETED_BRANCH}" "${pushurlsecret}" > /dev/null 2> "${pushurl_stderr}"
if grep -q 's3cret' "${pushurl_stderr}"; then
  fail "branch whose push URL holds a password: the warning shows the password: [$(cat "${pushurl_stderr}")]"
fi
expect_status 3 "${otherbranch}" \
  'never-pushed branch started from another remote branch that was deleted'
expect_status 0 "${testdir}/myrepo-branch-renamed-dead" \
  'branch that was pushed under another name, which was deleted in the remote'
expect_status 1 "${testdir}/myrepo-branch-renamed-live" \
  'branch that was pushed under another name, which exists in the remote'
expect_status 1 "${singlebranch}" \
  'branch of a single-branch clone that was pushed under another name'
expect_status 3 "${pushedother}" \
  'unpushed branch started from a remote branch that the clone pushed earlier'
expect_status 3 "${testdir}/myrepo-branch-detached" 'working tree with a detached HEAD'
expect_status 3 "${testdir}/myrepo-branch-unborn" 'working tree whose branch has no commit'
expect_status 1 "${testdir}/myrepo-branch-tag-upstream" \
  'branch whose upstream is an existing non-head ref'
expect_status 1 "${testdir}/myrepo-branch-multiple-upstreams" \
  'branch with deleted and existing configured upstream refs'
expect_status 2 "${testdir}/myrepo-branch-notaclone" 'directory that is not a clone'
expect_status 0 "${leftover}" \
  'directory that holds nothing but .project files and the directories of them'
expect_status 0 "${testdir}/dotproject-only" \
  'directory that holds nothing but a .project file'
expect_status 2 "${testdir}/dotproject-plus-file" \
  'directory that holds a .project file and a file that is not one'
expect_status 2 "${testdir}/dotproject-deep-file" \
  'directory that holds a file that is not a .project file, below its top level'
expect_status 2 "${testdir}/dotproject-plus-symlink" \
  'directory that holds a .project file and a symbolic link'
expect_status 2 "${testdir}/dotproject-empty" 'directory that holds nothing'
expect_status 0 "${testdir}/dotproject-nested-only" \
  'directory with no .project file of its own, below which there is one'
expect_status 2 "${testdir}/dotproject-empty-tree" \
  'directory that holds nothing but empty directories'
expect_status 0 "${testdir}/python-leftover" \
  'directory that holds nothing but a .venv directory and a *.egg-info directory'
expect_status 0 "${testdir}/python-nested-egg-info" \
  'directory that holds a .project file and, below its top level, a *.egg-info directory'
expect_status 2 "${testdir}/python-plus-file" \
  'directory that holds a .venv directory and a file that is not a leftover'
expect_status 2 "${testdir}/python-venv-file" \
  'directory that holds a regular file named .venv'
expect_status 2 "${testdir}/python-venv-symlink" \
  'directory that holds a symbolic link named .venv'
expect_status 2 "${testdir}/python-venv-checkout" \
  'directory that holds a .venv directory that holds a git clone'
if [ "${unwritable}" -eq 1 ]; then
  expect_status 0 "${testdir}/python-venv-unwritable" \
    'directory that holds a .venv directory that rm -rf cannot remove'
fi
expect_status 2 "${testdir}/python-in-repo/pkg-tracked" \
  'directory that holds a *.egg-info directory whose file a working tree tracks'
expect_status 0 "${testdir}/python-in-repo/pkg-untracked" \
  'directory that holds a .venv directory that a working tree does not track'
expect_status 1 "${testdir}/myrepo-live-project" \
  'working tree that holds a .project file and whose branch exists in the remote'
expect_status 2 "${nonexistent}" 'path that does not exist'
expect_status 2 "${plainfile}" 'path that is not a directory'
# Run from within a clone, so that a script that passed the empty string to
# `git -C` would answer about that clone instead of rejecting the argument.
expect_status_from "${testdir}/myrepo-branch-dead" 2 '' \
  'empty DIRECTORY argument, from within a clone whose branch was deleted'
expect_usage_error 'no argument'
expect_usage_error 'two arguments' "${testdir}/myrepo-branch-live" \
  "${testdir}/myrepo-branch-dead"
expect_status 2 "${testdir}/myrepo-branch-dead/subdirectory" \
  'subdirectory of a clone whose branch was deleted'
expect_status 0 "${linkedworktree}" \
  'linked worktree whose branch was deleted in the remote'
expect_status 0 "${submodule}" \
  "submodule working tree whose branch was deleted in the submodule's remote"
expect_status 1 "${testdir}/myrepo-worktree-host" \
  'main working tree that hosts a linked worktree'

expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch on a working tree whose remote cannot be reached'
# The warning includes the reason that SSH gave.
if ! grep -q '^  fake-ssh: connection refused$' "${testdir}/stderr"; then
  fail "is-deleted-branch on a working tree whose remote cannot be reached: expected SSH's error on standard error, got [$(cat "${testdir}/stderr")]"
fi
expect_failure_message "${IS_DELETED_BRANCH}" "${unreachabletag}" \
  'is-deleted-branch on a working tree whose remote cannot be reached and whose upstream ref is a tag'
if ! grep -q '^  fake-ssh: connection refused$' "${testdir}/stderr"; then
  fail "is-deleted-branch on a working tree whose remote cannot be reached and whose upstream ref is a tag: expected SSH's error on standard error, got [$(cat "${testdir}/stderr")]"
fi
if ! grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'SSH invocation did not include "-o BatchMode=yes"'
fi

# A branch that was never pushed is answered for without contacting the
# remote, and so without an error message about an unreachable remote.
: > "${ssh_arguments}"
neverpushed_stderr="${testdir}/neverpushed-stderr"
"${IS_DELETED_BRANCH}" "${neverpushed}" > /dev/null 2> "${neverpushed_stderr}"
neverpushed_status="$?"
if [ "${neverpushed_status}" -ne 3 ]; then
  fail "never-pushed branch with an unreachable remote: expected status 3, got ${neverpushed_status}"
fi
if [ -s "${ssh_arguments}" ]; then
  fail "never-pushed branch with an unreachable remote: contacted the remote, with [$(cat "${ssh_arguments}")]"
fi
if [ -s "${neverpushed_stderr}" ]; then
  fail "never-pushed branch with an unreachable remote: printed [$(cat "${neverpushed_stderr}")] on standard error"
fi

# GIT_SSH is an executable path, so a path containing spaces must remain a
# single executable name when is-deleted-branch adds BatchMode.
: > "${ssh_arguments}"
git -C "${testdir}/myrepo-branch-unreachable" config --unset core.sshCommand
git -C "${testdir}/myrepo-branch-unreachable" config --unset ssh.variant
git_ssh_with_spaces="${testdir}/fake ssh"
cp "${fake_ssh}" "${git_ssh_with_spaces}"
GIT_SSH="${git_ssh_with_spaces}"
GIT_SSH_VARIANT=ssh
# A nonexistent TMPDIR verifies that is-deleted-branch uses the committed
# wrapper rather than creating a temporary wrapper.
TMPDIR="${testdir}/nonexistent-tmpdir"
export GIT_SSH GIT_SSH_VARIANT TMPDIR
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with a spaced executable path selected by GIT_SSH'
unset GIT_SSH GIT_SSH_VARIANT TMPDIR
# Without a temporary file, git's error output cannot be kept, and the warning
# says so.
if ! grep -q "^  (git's error output is unavailable, because no temporary file could be created" "${testdir}/stderr"; then
  fail "is-deleted-branch with a nonexistent TMPDIR: expected an explanation of the missing error output, got [$(cat "${testdir}/stderr")]"
fi
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by GIT_SSH was not invoked'
elif ! grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'GIT_SSH invocation did not include "-o BatchMode=yes"'
fi

# Git guesses the SSH variant from the basename of GIT_SSH, so the wrapper must
# also announce the variant.  Otherwise Git guesses the "simple" variant, which
# cannot pass a port to SSH, and a remote URL with a port fails to connect.
: > "${ssh_arguments}"
git -C "${testdir}/myrepo-branch-unreachable" remote set-url origin \
  'ssh://example.invalid:2222/no-such-repo.git'
# The basename is "ssh", which is how is-deleted-branch recognizes OpenSSH when
# no variant is configured.
mkdir -p "${testdir}/openssh-bin"
cp "${fake_ssh}" "${testdir}/openssh-bin/ssh"
GIT_SSH="${testdir}/openssh-bin/ssh"
export GIT_SSH
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with GIT_SSH and a remote URL with a port'
unset GIT_SSH
git -C "${testdir}/myrepo-branch-unreachable" remote set-url origin \
  'ssh://example.invalid/no-such-repo.git'
# Git runs the SSH command with `-G` to guess its variant, and that invocation
# also carries the port.  Require the invocation that requests the branch list,
# which is the one that the "simple" variant never reaches.
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by GIT_SSH was not invoked for a remote URL with a port'
elif ! grep -q -- '-p 2222 .*git-upload-pack' "${ssh_arguments}"; then
  fail "GIT_SSH invocation did not request git-upload-pack with \"-p 2222\", got [$(cat "${ssh_arguments}")]"
elif ! grep -q -- '-o BatchMode=yes.*git-upload-pack' "${ssh_arguments}"; then
  fail 'GIT_SSH invocation with a port did not include "-o BatchMode=yes"'
fi

# An empty GIT_SSH_COMMAND does not override a nonempty GIT_SSH.
: > "${ssh_arguments}"
GIT_SSH="${git_ssh_with_spaces}"
GIT_SSH_COMMAND=''
GIT_SSH_VARIANT=ssh
export GIT_SSH GIT_SSH_COMMAND GIT_SSH_VARIANT
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with empty GIT_SSH_COMMAND and nonempty GIT_SSH'
unset GIT_SSH GIT_SSH_COMMAND GIT_SSH_VARIANT
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by GIT_SSH was not invoked when GIT_SSH_COMMAND was empty'
elif ! grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'GIT_SSH invocation did not include "-o BatchMode=yes" when GIT_SSH_COMMAND was empty'
fi

# Plink and Putty do not accept OpenSSH's `-o` option.  They use `-batch` to
# disable interactive prompts.
: > "${ssh_arguments}"
git -C "${testdir}/myrepo-branch-unreachable" config core.sshCommand "${fake_ssh}"
git -C "${testdir}/myrepo-branch-unreachable" config ssh.variant plink
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with a Plink-style core.sshCommand'
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by core.sshCommand was not invoked'
elif grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'Plink-style core.sshCommand invocation included "-o BatchMode=yes"'
elif ! grep -q -- '-batch' "${ssh_arguments}"; then
  fail 'Plink-style core.sshCommand invocation did not include "-batch"'
fi

# GIT_SSH_COMMAND takes precedence over core.sshCommand and observes the same
# variant restriction.
: > "${ssh_arguments}"
GIT_SSH_COMMAND="${fake_ssh}"
GIT_SSH_VARIANT=plink
export GIT_SSH_COMMAND GIT_SSH_VARIANT
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with a Plink-style GIT_SSH_COMMAND'
unset GIT_SSH_COMMAND GIT_SSH_VARIANT
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by GIT_SSH_COMMAND was not invoked'
elif grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'Plink-style GIT_SSH_COMMAND invocation included "-o BatchMode=yes"'
elif ! grep -q -- '-batch' "${ssh_arguments}"; then
  fail 'Plink-style GIT_SSH_COMMAND invocation did not include "-batch"'
fi

# A Putty-style GIT_SSH executable path uses the wrapper to preserve the path
# as one executable name while adding `-batch`.
: > "${ssh_arguments}"
GIT_SSH="${git_ssh_with_spaces}"
GIT_SSH_VARIANT=putty
export GIT_SSH GIT_SSH_VARIANT
expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
  'is-deleted-branch with a Putty-style GIT_SSH executable path'
unset GIT_SSH GIT_SSH_VARIANT
if [ ! -s "${ssh_arguments}" ]; then
  fail 'SSH wrapper selected by Putty-style GIT_SSH was not invoked'
elif grep -q -- '-o BatchMode=yes' "${ssh_arguments}"; then
  fail 'Putty-style GIT_SSH invocation included "-o BatchMode=yes"'
elif ! grep -q -- '-batch' "${ssh_arguments}"; then
  fail 'Putty-style GIT_SSH invocation did not include "-batch"'
fi

# With no configured variant, Plink and Putty are recognized by command name,
# in an SSH command and in an executable path alike.
git -C "${testdir}/myrepo-branch-unreachable" config --unset core.sshCommand
git -C "${testdir}/myrepo-branch-unreachable" config --unset ssh.variant
mkdir -p "${testdir}/plink-bin" "${testdir}/putty-bin"
cp "${fake_ssh}" "${testdir}/plink-bin/plink"
cp "${fake_ssh}" "${testdir}/putty-bin/putty"
for variant in plink putty; do
  program="${testdir}/${variant}-bin/${variant}"

  : > "${ssh_arguments}"
  git -C "${testdir}/myrepo-branch-unreachable" config core.sshCommand "${program}"
  expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
    "is-deleted-branch with an automatically detected ${variant} core.sshCommand"
  git -C "${testdir}/myrepo-branch-unreachable" config --unset core.sshCommand
  expect_batch_option "automatically detected ${variant} core.sshCommand"

  : > "${ssh_arguments}"
  GIT_SSH_COMMAND="${program}"
  export GIT_SSH_COMMAND
  expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
    "is-deleted-branch with an automatically detected ${variant} GIT_SSH_COMMAND"
  unset GIT_SSH_COMMAND
  expect_batch_option "automatically detected ${variant} GIT_SSH_COMMAND"

  # GIT_SSH is an executable path, so the wrapper adds the option and announces
  # the variant that Git would otherwise have to guess.
  : > "${ssh_arguments}"
  GIT_SSH="${program}"
  export GIT_SSH
  expect_failure_message "${IS_DELETED_BRANCH}" "${testdir}/myrepo-branch-unreachable" \
    "is-deleted-branch with an automatically detected ${variant} GIT_SSH"
  unset GIT_SSH
  expect_batch_option "automatically detected ${variant} GIT_SSH"
done
# Restore the configuration that the remaining tests inherit.
git -C "${testdir}/myrepo-branch-unreachable" config core.sshCommand "${fake_ssh}"
git -C "${testdir}/myrepo-branch-unreachable" config ssh.variant plink

# `git-orphaned-branches` must list exactly the deleted branch, and must not
# modify any of the directories that it inspects.
scanned_clones='live dead brandnew detached unreachable notracking-live
notracking-dead otherremote staleref pruned customrefspec mergeonly pushremote
mirrorrefspec pushdefaultabsent neverpushed unborn unreachable-tag'
for branch in ${scanned_clones}; do
  repo_state "${testdir}/myrepo-branch-${branch}" > "${testdir}/before-${branch}"
done
orphans_stderr="${testdir}/orphans-stderr"
orphans="$(cd "${testdir}" && "${GIT_ORPHANED_BRANCHES}" 2> "${orphans_stderr}")"
for branch in ${scanned_clones}; do
  repo_state "${testdir}/myrepo-branch-${branch}" > "${testdir}/after-${branch}"
  if ! cmp -s "${testdir}/before-${branch}" "${testdir}/after-${branch}"; then
    fail "git-orphaned-branches modified ${testdir}/myrepo-branch-${branch}"
    echo "before:" >&2
    cat "${testdir}/before-${branch}" >&2
    echo "after:" >&2
    cat "${testdir}/after-${branch}" >&2
  fi
done
if ! grep -q 'cannot list branches of remote' "${orphans_stderr}"; then
  fail "git-orphaned-branches: expected \"cannot list branches of remote\" on standard error, got [$(cat "${orphans_stderr}")]"
fi
# Two directories fail for the same reason, which is printed only once.
ssh_error_count="$(grep -c '^  fake-ssh: connection refused$' "${orphans_stderr}")"
if [ "${ssh_error_count}" -ne 1 ]; then
  fail "git-orphaned-branches: expected SSH's error once on standard error, got it ${ssh_error_count} times in [$(cat "${orphans_stderr}")]"
fi
same_reason_count="$(grep -c 'for the same reason as for .*myrepo-branch-unreachable' "${orphans_stderr}")"
if [ "${same_reason_count}" -ne 1 ]; then
  fail "git-orphaned-branches: expected one warning that refers to an earlier one, got ${same_reason_count} in [$(cat "${orphans_stderr}")]"
fi
# `find` does not specify the order in which it visits directories, so compare
# the sorted lists.  `git-orphaned-branches` prints each directory as `cd` and
# `pwd -P` resolve it, because POSIX added `realpath` only in 2024 and some
# systems still lack it.
sorted_orphans="$(printf '%s\n' "${orphans}" | sort)"
expected_orphans="$(
  for orphan in myrepo-branch-dead myrepo-branch-notracking-dead \
    myrepo-branch-customrefspec myrepo-branch-pushremote \
    myrepo-branch-pushdefaultabsent myrepo-branch-pushurl-gone \
    myrepo-branch-renamed-dead; do
    # `cd` prints its own diagnostic on failure.
    (CDPATH='' cd -- "${testdir}/${orphan}" && pwd -P)
  done | sort
)"
if [ "${sorted_orphans}" != "${expected_orphans}" ]; then
  fail "git-orphaned-branches printed [${orphans}], expected [${expected_orphans}]"
fi

if [ "${failures}" -ne 0 ]; then
  echo "${SCRIPT_NAME}: ${failures} test(s) failed" >&2
  exit 1
fi

echo "${SCRIPT_NAME}: OK"
