#!/bin/sh

# Tests for the `git-checkout-branch` script.
#
# Usage:
#   tests/test-git-checkout-branch.sh
#
# The exit status is 0 if all tests pass, 1 otherwise.
#
# These tests exercise only cases that require no network access.

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
GIT_CHECKOUT_BRANCH="${SCRIPT_DIR}/../git-checkout-branch"

. "${SCRIPT_DIR}/lib-git-test-env.sh"

status=0

fail() {
  echo "FAIL: $*" >&2
  status=1
}

tmpdir="$(mktemp -d)"
trap 'rm -rf "${tmpdir}"' EXIT INT TERM

sanitize_git_env "${tmpdir}"

# Create a repository that has no remote, with a branch "localonly" in
# addition to the initial branch.
repo="${tmpdir}/myrepo-branch-main"
mkdir -p "${repo}"
(
  cd "${repo}" || exit 1
  git init -q -b main .
  echo "hello" > file.txt
  git add file.txt
  git commit -q -m "Initial commit"
  git branch localonly
) || exit 1

# A branch that exists only locally can be checked out.
if ! out="$(cd "${repo}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for the local branch localonly: ${out}"
fi
localdir="${tmpdir}/myrepo-branch-localonly"
if [ ! -d "${localdir}" ]; then
  fail "directory was not created: ${localdir}"
else
  checkedout="$(git -C "${localdir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "localonly" ]; then
    fail "checked out ${checkedout} rather than localonly in ${localdir}"
  fi
fi

# A branch that does not exist is an error, and the message says so.
if out="$(cd "${repo}" && "${GIT_CHECKOUT_BRANCH}" nosuchbranch 2>&1)"; then
  fail "zero exit status for the nonexistent branch nosuchbranch"
fi
case "${out}" in
  *"does not exist"*) ;;
  *) fail "unexpected message for the nonexistent branch nosuchbranch: ${out}" ;;
esac
if [ -e "${tmpdir}/myrepo-branch-nosuchbranch" ]; then
  fail "directory was created for the nonexistent branch nosuchbranch"
fi

# A branch that exists only as a remote-tracking branch can be checked out.
clone="${tmpdir}/myclone-branch-main"
git clone -q "${repo}" "${clone}"
if ! out="$(cd "${clone}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for the remote-tracking branch localonly: ${out}"
fi
clonedir="${tmpdir}/myclone-branch-localonly"
if [ ! -d "${clonedir}" ]; then
  fail "directory was not created: ${clonedir}"
else
  checkedout="$(git -C "${clonedir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "localonly" ]; then
    fail "checked out ${checkedout} rather than localonly in ${clonedir}"
  fi
fi

# A clone whose sole remote is not named "origin" is asked about the branch.
othername="${tmpdir}/othername-branch-main"
git clone -q "${repo}" "${othername}"
git -C "${othername}" remote rename origin elsewhere
if ! out="$(cd "${othername}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for a branch of a remote not named origin: ${out}"
fi
otherdir="${tmpdir}/othername-branch-localonly"
if [ ! -d "${otherdir}" ]; then
  fail "directory was not created: ${otherdir}"
else
  checkedout="$(git -C "${otherdir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "localonly" ]; then
    fail "checked out ${checkedout} rather than localonly in ${otherdir}"
  fi
fi

# The diagnostic for a nonexistent branch names the remote that was asked,
# rather than "origin", which such a clone does not have.
if out="$(cd "${othername}" && "${GIT_CHECKOUT_BRANCH}" nosuchbranch 2>&1)"; then
  fail "zero exit status for the nonexistent branch nosuchbranch"
fi
case "${out}" in
  *"does not exist, locally or on remote elsewhere"*) ;;
  *) fail "the message does not name the remote that was asked: ${out}" ;;
esac

# A clone that pushes to a fork checks out a branch of the remote that it
# fetches from.  The push remote is the wrong one to ask about a branch:  a
# fork does not have the project's branches, so asking it would report that a
# branch that plainly exists does not exist.
forkclone="${tmpdir}/forkclone-branch-main"
git clone -q "${repo}" "${forkclone}"
git init -q --bare -b main "${tmpdir}/fork.git"
git -C "${forkclone}" remote add fork "${tmpdir}/fork.git"
git -C "${forkclone}" config branch.main.pushRemote fork
if ! out="$(cd "${forkclone}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for a branch of the fetch remote: ${out}"
fi
forkdir="${tmpdir}/forkclone-branch-localonly"
if [ ! -d "${forkdir}" ]; then
  fail "directory was not created: ${forkdir}"
else
  checkedout="$(git -C "${forkdir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "localonly" ]; then
    fail "checked out ${checkedout} rather than localonly in ${forkdir}"
  fi
fi

# The diagnostic for a nonexistent branch names the remote that was asked,
# which is the one the clone fetches from rather than the one it pushes to.
if out="$(cd "${forkclone}" && "${GIT_CHECKOUT_BRANCH}" nosuchbranch 2>&1)"; then
  fail "zero exit status for the nonexistent branch nosuchbranch"
fi
case "${out}" in
  *"does not exist, locally or on remote origin"*) ;;
  *) fail "the message does not name the remote that was asked: ${out}" ;;
esac

# A branch that only a remote other than the fetch remote has can be checked
# out, because `git checkout` creates the local branch from the
# remote-tracking branch of any remote.
git -C "${forkclone}" push -q fork "refs/remotes/origin/localonly:refs/heads/onlyfork"
git -C "${forkclone}" fetch -q fork
if ! out="$(cd "${forkclone}" && "${GIT_CHECKOUT_BRANCH}" onlyfork 2>&1)"; then
  fail "nonzero exit status for a branch of a remote other than the fetch remote: ${out}"
fi
onlyforkdir="${tmpdir}/forkclone-branch-onlyfork"
if [ ! -d "${onlyforkdir}" ]; then
  fail "directory was not created: ${onlyforkdir}"
else
  checkedout="$(git -C "${onlyforkdir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "onlyfork" ]; then
    fail "checked out ${checkedout} rather than onlyfork in ${onlyforkdir}"
  fi
fi

# When several remotes have a branch of that name and the fetch remote is not
# one of them, which one to check out is ambiguous.  Saying so costs the user
# nothing, whereas letting the checkout choose fails only after the working
# tree has been copied:  `git checkout BRANCH` reports "matched multiple
# remote tracking branches" and nothing is checked out.
ambiguous="${tmpdir}/ambiguous-branch-main"
git clone -q "${repo}" "${ambiguous}"
git init -q --bare -b main "${tmpdir}/fork1.git"
git init -q --bare -b main "${tmpdir}/fork2.git"
git -C "${ambiguous}" remote add fork1 "${tmpdir}/fork1.git"
git -C "${ambiguous}" remote add fork2 "${tmpdir}/fork2.git"
git -C "${ambiguous}" push -q fork1 "refs/remotes/origin/localonly:refs/heads/shared"
git -C "${ambiguous}" push -q fork2 "refs/remotes/origin/localonly:refs/heads/shared"
git -C "${ambiguous}" fetch -q fork1
git -C "${ambiguous}" fetch -q fork2
if out="$(cd "${ambiguous}" && "${GIT_CHECKOUT_BRANCH}" shared 2>&1)"; then
  fail "zero exit status for a branch that several remotes have"
fi
case "${out}" in
  *"ERROR: branch shared exists on several remotes"*) ;;
  *) fail "git-checkout-branch did not report the ambiguity: ${out}" ;;
esac
case "${out}" in
  *fork1*fork2* | *fork2*fork1*) ;;
  *) fail "git-checkout-branch did not list the remotes that have the branch: ${out}" ;;
esac
for leftover in "${tmpdir}/ambiguous-branch-shared" "${tmpdir}/ambiguous-branch-shared-TMP"; do
  if [ -e "${leftover}" ]; then
    fail "directory was created for the ambiguous branch shared: ${leftover}"
  fi
done

# `checkout.defaultRemote` resolves the ambiguity, as it does for git's own
# search for a remote-tracking branch.
git -C "${ambiguous}" config checkout.defaultRemote fork2
if ! out="$(cd "${ambiguous}" && "${GIT_CHECKOUT_BRANCH}" shared 2>&1)"; then
  fail "nonzero exit status for a branch that checkout.defaultRemote chooses: ${out}"
fi
ambiguousdir="${tmpdir}/ambiguous-branch-shared"
if [ ! -d "${ambiguousdir}" ]; then
  fail "directory was not created: ${ambiguousdir}"
else
  upstream="$(git -C "${ambiguousdir}" rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2> /dev/null)"
  if [ "${upstream}" != "fork2/shared" ]; then
    fail "the upstream is ${upstream} rather than the fork2/shared that checkout.defaultRemote chose"
  fi
fi

# The fetch remote is used when it is one of the remotes that have the branch,
# without any configuration:  it is the remote that this clone's branches come
# from, and the branch of any other remote is a different branch.
git init -q --bare -b main "${tmpdir}/origin2.git"
git -C "${ambiguous}" push -q "${tmpdir}/origin2.git" "refs/remotes/origin/main:refs/heads/main"
git -C "${ambiguous}" push -q "${tmpdir}/origin2.git" "refs/remotes/origin/localonly:refs/heads/shared"
preferred="${tmpdir}/preferred-branch-main"
git clone -q "${tmpdir}/origin2.git" "${preferred}"
git -C "${preferred}" remote add fork1 "${tmpdir}/fork1.git"
git -C "${preferred}" fetch -q fork1
if ! out="$(cd "${preferred}" && "${GIT_CHECKOUT_BRANCH}" shared 2>&1)"; then
  fail "nonzero exit status for a branch that the fetch remote also has: ${out}"
fi
preferreddir="${tmpdir}/preferred-branch-shared"
if [ ! -d "${preferreddir}" ]; then
  fail "directory was not created: ${preferreddir}"
else
  upstream="$(git -C "${preferreddir}" rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2> /dev/null)"
  if [ "${upstream}" != "origin/shared" ]; then
    fail "the upstream is ${upstream} rather than the origin/shared of the fetch remote"
  fi
fi

# A clone whose fetch refspec does not cover the branch has no ref for it, so
# the branch is fetched rather than only queried.  A successful query does not
# make the checkout succeed:  `git checkout BRANCH` needs a ref in the clone,
# and reports "pathspec 'BRANCH' did not match" without one.  The new working
# tree still gets an upstream, which `git-push-to` and `git-pull-from` require.
narrow="${tmpdir}/narrow-branch-main"
git clone -q --single-branch -b main "${repo}" "${narrow}"
if ! out="$(cd "${narrow}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for a branch outside this clone's fetch refspec: ${out}"
fi
narrowdir="${tmpdir}/narrow-branch-localonly"
if [ ! -d "${narrowdir}" ]; then
  fail "directory was not created: ${narrowdir}"
else
  checkedout="$(git -C "${narrowdir}" rev-parse --abbrev-ref HEAD)"
  if [ "${checkedout}" != "localonly" ]; then
    fail "checked out ${checkedout} rather than localonly in ${narrowdir}"
  fi
  if [ "$(git -C "${narrowdir}" rev-parse HEAD)" \
    != "$(git -C "${repo}" rev-parse refs/heads/localonly)" ]; then
    fail "the branch in ${narrowdir} is not the localonly of the remote"
  fi
  upstream_remote="$(git -C "${narrowdir}" config --get branch.localonly.remote)"
  upstream_merge="$(git -C "${narrowdir}" config --get branch.localonly.merge)"
  if [ "${upstream_remote}" != "origin" ] \
    || [ "${upstream_merge}" != "refs/heads/localonly" ]; then
    fail "the upstream in ${narrowdir} is [${upstream_remote}] [${upstream_merge}]"
  fi
fi

# A pathname, which git accepts wherever it accepts a remote's name, has no
# remote-tracking namespace, so the fetch records the branch only in
# FETCH_HEAD.  The new branch's upstream is then that pathname, which is what
# `git push --set-upstream ../other.git BRANCH` would record.
pathname="${tmpdir}/pathname-branch-main"
git clone -q "${repo}" "${pathname}"
# Removing the remote deletes its remote-tracking branches, leaving the
# pathname in `branch.main.remote` as the only remote there is.
git -C "${pathname}" remote remove origin
git -C "${pathname}" config branch.main.remote "${repo}"
git -C "${pathname}" config branch.main.merge refs/heads/main
if ! out="$(cd "${pathname}" && "${GIT_CHECKOUT_BRANCH}" localonly 2>&1)"; then
  fail "nonzero exit status for a branch of a remote named by a pathname: ${out}"
fi
pathnamedir="${tmpdir}/pathname-branch-localonly"
if [ ! -d "${pathnamedir}" ]; then
  fail "directory was not created: ${pathnamedir}"
else
  if [ "$(git -C "${pathnamedir}" rev-parse HEAD)" \
    != "$(git -C "${repo}" rev-parse refs/heads/localonly)" ]; then
    fail "the branch in ${pathnamedir} is not the localonly of the remote"
  fi
  upstream_remote="$(git -C "${pathnamedir}" config --get branch.localonly.remote)"
  if [ "${upstream_remote}" != "${repo}" ]; then
    fail "the upstream remote in ${pathnamedir} is [${upstream_remote}], not ${repo}"
  fi
fi

# `HEAD` is not a branch name, even though a clone has a symbolic ref
# `refs/remotes/origin/HEAD`.
if out="$(cd "${clone}" && "${GIT_CHECKOUT_BRANCH}" HEAD 2>&1)"; then
  fail "zero exit status for HEAD"
fi
case "${out}" in
  *"does not exist"*) ;;
  *) fail "unexpected message for HEAD: ${out}" ;;
esac
if [ -e "${tmpdir}/myclone-branch-HEAD" ]; then
  fail "directory was created for HEAD"
fi

# The query to `origin` disables SSH's own interactive prompts, as the README
# promises.  Without that, a prompt for an unknown host key or for the
# passphrase of a key blocks forever when this script runs from another script
# or from a CI job, where nobody sees the prompt and nobody can answer it.
# The fake `ssh` records the arguments of each invocation and then fails, so
# the query fails and the branch is reported as nonexistent; what this checks
# is the option that the query passed.  `sanitize_git_env` has already unset
# the variables that would otherwise select some other SSH command.
# shellcheck source=common-test-functions.sh
. "${SCRIPT_DIR}/common-test-functions.sh"
sshclone="${tmpdir}/sshclone-branch-main"
git clone -q "${repo}" "${sshclone}"
use_fake_ssh "${sshclone}" "${tmpdir}/ssh-arguments"
# A name that no local test can answer, so that the remote is asked:  the
# clone has no branch and no remote-tracking branch of that name.
if (cd "${sshclone}" && "${GIT_CHECKOUT_BRANCH}" onlyremote > /dev/null 2>&1); then
  fail "zero exit status for a branch that only an unreachable remote could have"
fi
if [ ! -s "${tmpdir}/ssh-arguments" ]; then
  fail "git-checkout-branch did not ask origin about the branch"
elif ! grep -q -- '-o BatchMode=yes' "${tmpdir}/ssh-arguments"; then
  fail "the query to origin did not disable SSH's prompts: $(cat "${tmpdir}/ssh-arguments")"
fi

# A working tree that does not hold its own `.git` directory is refused
# before anything else happens.  Copying such a working tree produces a
# directory that names the *same* git directory, so the two share one HEAD and
# one index, and the `git checkout` that follows moves the source's HEAD and
# rewrites the source's index -- data loss in a working tree that the user did
# not name.  The cases have different remedies, so each message names the
# right one.  A linked worktree is the exception:  `git worktree add` copies
# nothing, so it is accepted, except for a branch with submodules.

submodule_parent="${tmpdir}/submodule"
mkdir -p "${submodule_parent}" || exit 1
# Canonicalize the pathname, because the messages below name the directory as
# the command resolves it.  On macOS, `mktemp -d` returns a pathname under a
# symbolic link.
submodule_parent="$(CDPATH='' cd -- "${submodule_parent}" && pwd -P)" || exit 1
make_submodule_superproject "${submodule_parent}" || exit 1
superproject="${submodule_parent}/super-branch-main"
submodule="${superproject}/sub"
submodule_before="$(working_tree_state "${submodule}")"
if out="$(cd "${submodule}" && "${GIT_CHECKOUT_BRANCH}" extra 2>&1)"; then
  fail "zero exit status in the working tree of a submodule"
fi
case "${out}" in
  *"is the working tree of a submodule"*"superproject ${superproject}"*) ;;
  *) fail "unexpected message in the working tree of a submodule: ${out}" ;;
esac
for leftover in "${superproject}/sub-branch-extra" \
  "${superproject}/sub-branch-extra-TMP"; do
  if [ -e "${leftover}" ]; then
    fail "directory was created in the working tree of a submodule: ${leftover}"
  fi
done
if [ "$(working_tree_state "${submodule}")" != "${submodule_before}" ]; then
  fail "the submodule's HEAD or index changed"
fi

worktree_parent="${tmpdir}/worktree"
mkdir -p "${worktree_parent}" || exit 1
worktree_parent="$(CDPATH='' cd -- "${worktree_parent}" && pwd -P)" || exit 1
make_linked_worktree "${worktree_parent}" || exit 1
worktree_main="${worktree_parent}/worktree-branch-main"
linked="${worktree_parent}/worktree-branch-linked"
linked_before="$(working_tree_state "${linked}")"

# `git worktree add` copies nothing, so a linked worktree is accepted, and the
# new worktree is a sibling registered in the main repository.
if ! out="$(cd "${linked}" && "${GIT_CHECKOUT_BRANCH}" extra 2>&1)"; then
  fail "nonzero exit status in a linked worktree: ${out}"
fi
if ! git -C "${worktree_main}" worktree list --porcelain \
  | grep -q -x -F "worktree ${worktree_parent}/worktree-branch-extra"; then
  fail "the worktree checked out from a linked worktree is not registered in the main repository"
fi
if [ "$(working_tree_state "${linked}")" != "${linked_before}" ]; then
  fail "the linked worktree's HEAD or index changed"
fi

# A branch can be checked out in only one worktree at a time.  Git refuses,
# and its message, which names the directory that holds the branch, reaches
# the user.
if out="$(cd "${worktree_main}" && "${GIT_CHECKOUT_BRANCH}" linked 2>&1)"; then
  fail "zero exit status for a branch that another worktree has checked out"
fi
case "${out}" in
  *"${linked}"*) ;;
  *) fail "unexpected message for a branch that another worktree has checked out: ${out}" ;;
esac
if git -C "${worktree_main}" worktree list --porcelain | grep -q 'prunable'; then
  fail "a refused checkout left a registration behind"
fi

# A working tree whose git directory lies outside it is a main working tree,
# not a linked worktree:  the diagnostic must not send the user to another
# working tree, nor name the git directory as one.
separate_parent="${tmpdir}/separate"
mkdir -p "${separate_parent}" || exit 1
separate_parent="$(CDPATH='' cd -- "${separate_parent}" && pwd -P)" || exit 1
make_separate_git_dir_worktree "${separate_parent}" || exit 1
separate="${separate_parent}/separate-branch-main"
separate_before="$(working_tree_state "${separate}")"
if out="$(cd "${separate}" && "${GIT_CHECKOUT_BRANCH}" extra 2>&1)"; then
  fail "zero exit status in a working tree whose git directory lies outside it"
fi
case "${out}" in
  *"is a linked worktree"* | *"main working tree"*)
    fail "a working tree whose git directory lies outside it was called a linked worktree: ${out}" ;;
  *"names the git directory ${separate_parent}/separate-git-dir"*) ;;
  *) fail "unexpected message in a working tree whose git directory lies outside it: ${out}" ;;
esac
for leftover in "${separate_parent}/separate-branch-extra" \
  "${separate_parent}/separate-branch-extra-TMP"; do
  if [ -e "${leftover}" ]; then
    fail "directory was created in a working tree whose git directory lies outside it: ${leftover}"
  fi
done
if [ "$(working_tree_state "${separate}")" != "${separate_before}" ]; then
  fail "the HEAD or index changed in a working tree whose git directory lies outside it"
fi

# A working tree whose `.git` is a symbolic link to a directory is refused as
# well.  `test -d` follows the link, but `cp -Rp` copies the link itself, so
# the copy's `.git` names the same git directory that this one's does.
symlink_parent="${tmpdir}/symlink"
mkdir -p "${symlink_parent}" || exit 1
symlink_parent="$(CDPATH='' cd -- "${symlink_parent}" && pwd -P)" || exit 1
make_symlinked_git_dir_worktree "${symlink_parent}" || exit 1
symlinked="${symlink_parent}/symlink-branch-main"
symlinked_before="$(working_tree_state "${symlinked}")"
if out="$(cd "${symlinked}" && "${GIT_CHECKOUT_BRANCH}" extra 2>&1)"; then
  fail "zero exit status in a working tree whose .git is a symbolic link"
fi
case "${out}" in
  *"is a symbolic link that names ../symlink-git-dir"*) ;;
  *) fail "unexpected message in a working tree whose .git is a symbolic link: ${out}" ;;
esac
for leftover in "${symlink_parent}/symlink-branch-extra" \
  "${symlink_parent}/symlink-branch-extra-TMP"; do
  if [ -e "${leftover}" ]; then
    fail "directory was created in a working tree whose .git is a symbolic link: ${leftover}"
  fi
done
if [ "$(working_tree_state "${symlinked}")" != "${symlinked_before}" ]; then
  fail "the HEAD or index changed in a working tree whose .git is a symbolic link"
fi

# A working tree that holds no `.git` at all, because GIT_DIR and
# GIT_WORK_TREE in the environment name its repository, is refused too:  the
# command unsets the two variables, which a hook would otherwise pass to the
# git commands that it runs in the new directory, so it finds no repository.
# `env` sets the two variables for the command under test alone, rather than
# for this test, whose other cases must not see them.
envdir_parent="${tmpdir}/envgitdir"
mkdir -p "${envdir_parent}" || exit 1
envdir_parent="$(CDPATH='' cd -- "${envdir_parent}" && pwd -P)" || exit 1
make_env_git_dir_worktree "${envdir_parent}" || exit 1
envtree="${envdir_parent}/env-branch-main"
envgitdir="${envdir_parent}/env-git-dir"
envtree_before="$(working_tree_state "${envtree}" "${envgitdir}")"
if out="$(cd "${envtree}" \
  && env GIT_DIR="${envgitdir}" GIT_WORK_TREE="${envtree}" \
    "${GIT_CHECKOUT_BRANCH}" extra 2>&1)"; then
  fail "zero exit status in a working tree that has no .git"
fi
case "${out}" in
  *"Cannot determine top-level directory"*) ;;
  *) fail "unexpected message in a working tree that has no .git: ${out}" ;;
esac
for leftover in "${envdir_parent}/env-branch-extra" \
  "${envdir_parent}/env-branch-extra-TMP"; do
  if [ -e "${leftover}" ]; then
    fail "directory was created in a working tree that has no .git: ${leftover}"
  fi
done
envtree_after="$(working_tree_state "${envtree}" "${envgitdir}")"
if [ "${envtree_after}" != "${envtree_before}" ]; then
  fail "the HEAD or index changed in a working tree that has no .git"
fi

# The new directory is a fresh checkout of the branch.  None of the source's
# local changes are carried into it -- not an uncommitted modification, an
# untracked file, or an ignored file -- and the source is unchanged.  A
# modification that conflicts with the branch, which a `git checkout` in a
# copy of the source would refuse to overwrite, does not get in the way.
fresh_parent="${tmpdir}/fresh"
mkdir -p "${fresh_parent}" || exit 1
fresh_parent="$(CDPATH='' cd -- "${fresh_parent}" && pwd -P)" || exit 1
fresh="${fresh_parent}/fresh-branch-main"
git init -q -b main "${fresh}"
echo 'ignored.txt' > "${fresh}/.gitignore"
echo 'original' > "${fresh}/file.txt"
git -C "${fresh}" add .gitignore file.txt
git -C "${fresh}" commit -q -m 'Initial commit'
git -C "${fresh}" checkout -q -b other
echo 'changed on other' > "${fresh}/file.txt"
git -C "${fresh}" commit -q -a -m 'Change on other'
git -C "${fresh}" checkout -q main
echo 'uncommitted' > "${fresh}/file.txt"
echo 'untracked' > "${fresh}/untracked.txt"
echo 'ignored' > "${fresh}/ignored.txt"
fresh_status="$(git -C "${fresh}" status --porcelain --ignored)"
fresh_state="$(working_tree_state "${fresh}")"
if ! out="$(cd "${fresh}" && "${GIT_CHECKOUT_BRANCH}" other 2>&1)"; then
  fail "nonzero exit status from a source with a conflicting modification: ${out}"
fi
fresh_other="${fresh_parent}/fresh-branch-other"
if [ -n "$(git -C "${fresh_other}" status --porcelain --ignored)" ]; then
  fail "the checkout is not clean: $(git -C "${fresh_other}" status --porcelain --ignored)"
fi
if [ "$(cat "${fresh_other}/file.txt")" != 'changed on other' ]; then
  fail "the checkout does not hold the branch's contents"
fi
if [ ! -f "${fresh_other}/.git" ]; then
  fail "the checkout is not a worktree"
fi
if [ "$(git -C "${fresh}" status --porcelain --ignored)" != "${fresh_status}" ] \
  || [ "$(working_tree_state "${fresh}")" != "${fresh_state}" ]; then
  fail "the source's status, HEAD, or index changed"
fi

# A branch with submodules gets a copy of the whole directory, which is an
# independent clone, rather than a worktree.
git -C "${superproject}" branch extra-super
if ! out="$(cd "${superproject}" && "${GIT_CHECKOUT_BRANCH}" extra-super 2>&1)"; then
  fail "nonzero exit status in a repository with submodules: ${out}"
fi
super_extra="${submodule_parent}/super-branch-extra-super"
if [ ! -d "${super_extra}/.git" ]; then
  fail "the checkout in a repository with submodules is not an independent clone"
fi
if [ "$(git -C "${super_extra}" rev-parse --abbrev-ref HEAD)" != 'extra-super' ]; then
  fail "the checkout in a repository with submodules is not on extra-super"
fi
if ! git -C "${super_extra}/sub" status > /dev/null 2>&1; then
  fail "the submodule of the checkout in a repository with submodules is not usable"
fi

# The copy refuses a branch that a worktree of the repository has checked out,
# just as `git worktree add` refuses for a branch without submodules.  The
# copy's `.git` omits `.git/worktrees`, so without the command's own test, the
# `git checkout` in the copy would succeed.  The worktree that has the branch
# checked out is the directory that the command runs in or a linked worktree.
# A linked worktree counts even if its directory no longer exists, and a
# worktree that is rebasing or bisecting the branch counts although its HEAD
# is detached.
checked_parent="${tmpdir}/checked-out"
mkdir -p "${checked_parent}" || exit 1
checked_parent="$(CDPATH='' cd -- "${checked_parent}" && pwd -P)" || exit 1
make_submodule_superproject "${checked_parent}" || exit 1
checked_source="${checked_parent}/super-branch-main"
(
  cd "${checked_source}" || exit 1
  git checkout -q -b in-source
  for checked_branch in in-linked in-pruned in-rebase in-bisect; do
    git branch "${checked_branch}"
    git worktree add -q "${checked_parent}/${checked_branch}-elsewhere" "${checked_branch}"
  done
  # Moved without `git worktree prune`, so it stays registered.
  mv "${checked_parent}/in-pruned-elsewhere" "${checked_parent}/in-pruned-moved"
  # The only command in the to-do list is `break`, so the rebase stops at once,
  # with HEAD detached.
  cd "${checked_parent}/in-rebase-elsewhere" || exit 1
  GIT_SEQUENCE_EDITOR="printf 'break\n' >" git rebase -q -i HEAD > /dev/null 2>&1
  [ -d "$(git rev-parse --git-dir)/rebase-merge" ] || exit 1
  cd "${checked_parent}/in-bisect-elsewhere" || exit 1
  git bisect start > /dev/null
  git checkout -q --detach
) || exit 1

## Usage: expect_checked_out BRANCH DIRECTORY
## Runs the command in ${checked_source} for BRANCH, and fails the test unless
## the command refuses, saying that DIRECTORY has BRANCH checked out, and
## creates no directory.
expect_checked_out() {
  if out="$(cd "${checked_source}" && "${GIT_CHECKOUT_BRANCH}" "$1" 2>&1)"; then
    fail "zero exit status for $1, which $2 has checked out"
  fi
  case "${out}" in
    *"branch $1 is already checked out at $2"*) ;;
    *) fail "unexpected message for $1, which $2 has checked out: ${out}" ;;
  esac
  for leftover in "${checked_parent}/super-branch-$1" \
    "${checked_parent}/super-branch-$1-TMP"; do
    if [ -e "${leftover}" ]; then
      fail "directory was created for $1, which $2 has checked out: ${leftover}"
    fi
  done
}

expect_checked_out in-source "${checked_source}"
for checked_branch in in-linked in-pruned in-rebase in-bisect; do
  expect_checked_out "${checked_branch}" "${checked_parent}/${checked_branch}-elsewhere"
done
# Run in a linked worktree that has the branch checked out, the command first
# says that it cannot copy a linked worktree, so that a user who fixes the
# reported problem does not then meet the other.
if out="$(cd "${checked_parent}/in-linked-elsewhere" && "${GIT_CHECKOUT_BRANCH}" in-linked 2>&1)"; then
  fail "zero exit status in a linked worktree for its own branch in-linked"
fi
case "${out}" in
  *"already checked out"*)
    fail "in a linked worktree, the refusal of a checked-out branch came first: ${out}" ;;
  *"is a linked worktree"*) ;;
  *) fail "unexpected message in a linked worktree for its own branch in-linked: ${out}" ;;
esac
# The directory that the command runs in is rebasing the branch.
(
  cd "${checked_source}" || exit 1
  git checkout -q -b in-source-rebase
  GIT_SEQUENCE_EDITOR="printf 'break\n' >" git rebase -q -i HEAD > /dev/null 2>&1
  [ -d "$(git rev-parse --git-dir)/rebase-merge" ] || exit 1
) || exit 1
expect_checked_out in-source-rebase "${checked_source}"

# Whether a branch has submodules is decided by the branch, not by the
# working tree that the command runs in:  a branch of a repository with
# submodules that itself has none gets a worktree.
git -C "${superproject}" branch nosub-super HEAD~1
if ! out="$(cd "${superproject}" && "${GIT_CHECKOUT_BRANCH}" nosub-super 2>&1)"; then
  fail "nonzero exit status for a branch without submodules: ${out}"
fi
if [ ! -f "${submodule_parent}/super-branch-nosub-super/.git" ]; then
  fail "the checkout of a branch without submodules is not a worktree"
fi

# A slug ORG:BRANCH checks out the branch from the clone of ORG's fork,
# proj-fork-me, into proj-fork-me-branch-BRANCH, whichever of the project's
# directories it is run in.  The branch "feature" exists only on the fork's
# remote, me.git, so it is found by asking that remote, which the upstream
# clone proj does not have.
slugs="${tmpdir}/slugs"
mkdir "${slugs}"
slugs="$(cd "${slugs}" && pwd -P)"
git init -q --bare -b main "${slugs}/up.git"
(
  cd "${slugs}" || exit 1
  git clone -q up.git proj 2> /dev/null
  cd proj || exit 1
  echo "hello" > file.txt
  git add file.txt
  git commit -q -m "Initial commit"
  git push -q origin main
  git branch upbranch
) || exit 1
git clone -q --bare "${slugs}/up.git" "${slugs}/me.git"
git clone -q "${slugs}/me.git" "${slugs}/proj-fork-me"
git -C "${slugs}/proj-fork-me" remote add upstream ../up.git
(
  cd "${slugs}" || exit 1
  git clone -q me.git pusher
  cd pusher || exit 1
  git checkout -q -b feature
  echo "feature" > file.txt
  git commit -q -a -m "Feature"
  git push -q origin feature
) || exit 1
feature_commit="$(git -C "${slugs}/pusher" rev-parse HEAD)"

# Usage: expect_note_first BRANCH OUTPUT
# Reports a failure unless the first line of OUTPUT, the output of a checkout
# of the slug me:BRANCH, says which clone the checkout used, and no other line
# does.
expect_note_first() {
  note="git-checkout-branch: checking out branch $1 from ${slugs}/proj-fork-me"
  if [ "$(printf '%s\n' "$2" | sed -n 1p)" != "${note}" ] \
    || [ "$(printf '%s\n' "$2" | grep -c -x -F -- "${note}")" -ne 1 ]; then
    fail "the slug me:$1 did not say, once and first, which clone it used: $2"
  fi
}

mkdir "${slugs}/proj/subdir"
fork_head="$(git -C "${slugs}/proj-fork-me" rev-parse HEAD)"
if ! out="$(cd "${slugs}/proj/subdir" && "${GIT_CHECKOUT_BRANCH}" me:feature 2>&1)"; then
  fail "nonzero exit status for the slug me:feature: ${out}"
fi
slug_dir="${slugs}/proj-fork-me-branch-feature"
# The success message names the new directory, and so the clone, so nothing
# else does.
if [ "${out}" != "Success: checked out to ${slug_dir}" ]; then
  fail "the slug me:feature printed more than the success message: ${out}"
fi
if [ ! -d "${slug_dir}" ]; then
  fail "the slug me:feature did not create ${slug_dir}: ${out}"
else
  if [ "$(git -C "${slug_dir}" symbolic-ref HEAD)" != 'refs/heads/feature' ]; then
    fail "the slug me:feature did not check out feature in ${slug_dir}"
  fi
  if [ "$(git -C "${slug_dir}" rev-parse HEAD)" != "${feature_commit}" ]; then
    fail "the slug me:feature did not check out the commit of the fork's branch"
  fi
  if [ "$(git -C "${slug_dir}" rev-parse --abbrev-ref '@{upstream}')" != 'origin/feature' ]; then
    fail "the slug me:feature did not give the branch the fork's remote as upstream"
  fi
fi
if git -C "${slugs}/proj" rev-parse --verify --quiet refs/heads/feature > /dev/null; then
  fail "the slug me:feature made a branch in the clone that it was run in"
fi
if [ -e "${slugs}/proj-branch-feature" ]; then
  fail "the slug me:feature created a directory for the clone that it was run in"
fi
if [ "$(git -C "${slugs}/proj-fork-me" rev-parse HEAD)" != "${fork_head}" ]; then
  fail "the slug me:feature changed the commit of the fork's clone"
fi

# The slug names the same directory from a branch directory of another clone,
# so a second checkout of the same branch is refused.
git -C "${slugs}/proj" worktree add -q "${slugs}/proj-branch-upbranch" upbranch
if out="$(cd "${slugs}/proj-branch-upbranch" && "${GIT_CHECKOUT_BRANCH}" me:feature 2>&1)"; then
  fail "zero exit status for a slug whose directory exists"
fi
case "${out}" in
  *"directory exists: ${slug_dir}"*) ;;
  *) fail "unexpected message for a slug whose directory exists: ${out}" ;;
esac
expect_note_first feature "${out}"

# An error message for a slug follows the message that says which clone the
# command used, whether this package or git prints the error message.
if out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:nosuchbranch 2>&1)"; then
  fail "zero exit status for a slug whose branch does not exist"
fi
expect_note_first nosuchbranch "${out}"
git -C "${slugs}/proj-fork-me" worktree add -q -b elsewhere "${slugs}/elsewhere"
if out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:elsewhere 2>&1)"; then
  fail "zero exit status for a slug whose branch another worktree has checked out"
fi
case "${out}" in
  *"fatal: "*"${slugs}/elsewhere"*"ERROR: cannot create the worktree"*) ;;
  *) fail "unexpected message for a slug whose branch another worktree has checked out: ${out}" ;;
esac
expect_note_first elsewhere "${out}"

# So does the output of a hook during a checkout that succeeds.
git -C "${slugs}/proj-fork-me" branch hooked
hook="${slugs}/proj-fork-me/.git/hooks/post-checkout"
mkdir -p "$(dirname -- "${hook}")"
printf '#!/bin/sh\necho "hook output"\n' > "${hook}"
chmod +x "${hook}"
if ! out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:hooked 2>&1)"; then
  fail "nonzero exit status for a slug whose clone has a post-checkout hook: ${out}"
fi
case "${out}" in
  *"hook output"*"Success: checked out to ${slugs}/proj-fork-me-branch-hooked") ;;
  *) fail "unexpected output for a slug whose clone has a post-checkout hook: ${out}" ;;
esac
expect_note_first hooked "${out}"

# The checkout does not wait for a background process that a hook started and
# that holds the hook's standard output open.  The process runs until the test
# creates the file "release", and creates the file "timed-out" if that takes
# too long.  The output goes to a file, because a command substitution would
# itself wait for the process.
git -C "${slugs}/proj-fork-me" branch background
cat > "${hook}" << EOF
#!/bin/sh
(
  tries=0
  while [ ! -e "${slugs}/release" ]; do
    if [ "\${tries}" -ge 10 ]; then
      : > "${slugs}/timed-out"
      exit
    fi
    tries=\$((tries + 1))
    sleep 1
  done
) &
EOF
if ! (cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:background > "${slugs}/background.txt" 2>&1); then
  fail "nonzero exit status for a slug whose clone has a hook that starts a background process: $(cat "${slugs}/background.txt")"
fi
if [ -e "${slugs}/timed-out" ]; then
  fail "the slug me:background waited for a background process that a hook started"
fi
: > "${slugs}/release"
expect_note_first background "$(cat "${slugs}/background.txt")"
rm -f "${hook}"

# ORG "-" stands for the clone PROJECT itself.
git -C "${slugs}/proj" branch upother
if ! out="$(cd "${slugs}/proj-fork-me" && "${GIT_CHECKOUT_BRANCH}" -:upother 2>&1)"; then
  fail "nonzero exit status for the slug -:upother: ${out}"
fi
if [ "$(git -C "${slugs}/proj-branch-upother" symbolic-ref HEAD 2> /dev/null)" != 'refs/heads/upother' ]; then
  fail "the slug -:upother did not check out upother in ${slugs}/proj-branch-upother: ${out}"
fi

# In the fork's clone, a pull that can fast-forward does.
git -C "${slugs}/pusher" checkout -q main
echo "fast-forward" > "${slugs}/pusher/file.txt"
git -C "${slugs}/pusher" commit -q -a -m "Fast-forward"
git -C "${slugs}/pusher" push -q origin main
git -C "${slugs}/pusher" push -q origin main:ffbranch
ff_commit="$(git -C "${slugs}/pusher" rev-parse HEAD)"
if ! out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:ffbranch 2>&1)"; then
  fail "nonzero exit status for a slug whose fork's clone can fast-forward: ${out}"
fi
if [ "$(git -C "${slugs}/proj-fork-me" rev-parse HEAD)" != "${ff_commit}" ]; then
  fail "the pull in a fork's clone that can fast-forward did not fast-forward it: ${out}"
fi

# The slug names ORG's branch, so it is looked for on ORG's fork, the remote
# that the fork's clone pushes to, even when the fork's clone's current branch
# is fetched from "upstream".
git -C "${slugs}/proj-fork-me" fetch -q upstream
git -C "${slugs}/proj-fork-me" branch -q -u upstream/main main
(
  cd "${slugs}/pusher" || exit 1
  git checkout -q -b forkonly
  echo "fork only" > file.txt
  git commit -q -a -m "Fork only"
  git push -q origin forkonly
) || exit 1
forkonly_commit="$(git -C "${slugs}/pusher" rev-parse HEAD)"
if ! out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:forkonly 2>&1)"; then
  fail "nonzero exit status for a slug whose branch is only on the fork, when the fork's clone tracks upstream: ${out}"
elif [ "$(git -C "${slugs}/proj-fork-me-branch-forkonly" rev-parse HEAD)" != "${forkonly_commit}" ]; then
  fail "the slug me:forkonly did not check out the commit of the fork's branch"
fi

# When both the fork and upstream have a branch of that name, the slug checks
# out the fork's.
(
  cd "${slugs}/proj" || exit 1
  git checkout -q -b both
  echo "upstream both" > file.txt
  git commit -q -a -m "Upstream both"
  git push -q origin both
  git checkout -q main
) || exit 1
(
  cd "${slugs}/pusher" || exit 1
  git checkout -q -b both main
  echo "fork both" > file.txt
  git commit -q -a -m "Fork both"
  git push -q origin both
) || exit 1
both_commit="$(git -C "${slugs}/pusher" rev-parse HEAD)"
git -C "${slugs}/proj-fork-me" fetch -q upstream
git -C "${slugs}/proj-fork-me" fetch -q origin
if ! out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:both 2>&1)"; then
  fail "nonzero exit status for a slug whose branch is on both the fork and upstream: ${out}"
else
  if [ "$(git -C "${slugs}/proj-fork-me-branch-both" rev-parse HEAD)" != "${both_commit}" ]; then
    fail "the slug me:both did not check out the commit of the fork's branch"
  fi
  if [ "$(git -C "${slugs}/proj-fork-me-branch-both" rev-parse --abbrev-ref '@{upstream}')" != 'origin/both' ]; then
    fail "the slug me:both did not give the branch the fork's remote as upstream"
  fi
fi
git -C "${slugs}/proj-fork-me" branch -q -u origin/main main

# In the fork's clone, the pull only fast-forwards, so a branch that has
# diverged from its upstream is left as it is, with no merge commit, and the
# failed pull is reported.
git -C "${slugs}/pusher" checkout -q main
echo "on the remote" > "${slugs}/pusher/file.txt"
git -C "${slugs}/pusher" commit -q -a -m "On the remote"
git -C "${slugs}/pusher" push -q origin main
echo "local" > "${slugs}/proj-fork-me/file.txt"
git -C "${slugs}/proj-fork-me" commit -q -a -m "Local"
git -C "${slugs}/proj-fork-me" branch localfeature
fork_head="$(git -C "${slugs}/proj-fork-me" rev-parse HEAD)"
if ! out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:localfeature 2>&1)"; then
  fail "nonzero exit status for a slug whose fork's clone has diverged: ${out}"
fi
case "${out}" in
  *"warning: \`git pull\` failed in ${slugs}/proj-fork-me"*) ;;
  *) fail "the failed pull in a fork's clone that has diverged was not reported: ${out}" ;;
esac
expect_note_first localfeature "${out}"
if [ "$(git -C "${slugs}/proj-fork-me" rev-parse HEAD)" != "${fork_head}" ]; then
  fail "the pull in a fork's clone that has diverged did not leave it as it was"
fi
if [ -n "$(git -C "${slugs}/proj-fork-me" ls-files --unmerged)" ]; then
  fail "the pull in a fork's clone that has diverged left conflicts"
fi

# A slug whose fork has no clone, and that names no fork that can be cloned,
# is an error that names the directory that was not made.
if out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" nosuchorg:feature 2>&1)"; then
  fail "zero exit status for a slug whose fork has no clone and does not exist"
fi
case "${out}" in
  *"so ${slugs}/proj-fork-nosuchorg was not made"*) ;;
  *) fail "unexpected message for a slug whose fork has no clone and does not exist: ${out}" ;;
esac
if [ -e "${slugs}/proj-fork-nosuchorg" ]; then
  fail "a slug whose fork does not exist made ${slugs}/proj-fork-nosuchorg"
fi

# A slug whose fork has no clone clones the fork into PROJECT-fork-ORG, and
# then checks out the branch there.  The fork's URL is that of the clone
# PROJECT's remote with the owner replaced.  The remotes' URLs are GitHub's,
# which `url.<base>.insteadOf` rewrites to local repositories, so that the
# clone's `remote.origin.gh-resolved` is set to the upstream repository.  The
# rewritten URLs use the "file" protocol rather than pathnames, so that a
# clone fetches its objects as it does from GitHub, rather than copying them,
# and so that a partial clone can be made.
hub="${tmpdir}/hub"
mkdir -p "${hub}/up" "${hub}/me" "${tmpdir}/forks"
hub="$(cd "${hub}" && pwd -P)"
forks="$(cd "${tmpdir}/forks" && pwd -P)"
git config --global "url.file://${hub}/.insteadOf" 'git@github.com:'
git init -q --bare -b main "${hub}/up/proj.git"
git -C "${hub}/up/proj.git" config uploadpack.allowFilter true
git clone -q git@github.com:up/proj.git "${forks}/proj" 2> /dev/null
(
  cd "${forks}/proj" || exit 1
  echo "hello" > file.txt
  git add file.txt
  git commit -q -m "Initial commit"
  git push -q origin main
) || exit 1
git clone -q --bare "${hub}/up/proj.git" "${hub}/me/proj.git"
(
  cd "${tmpdir}" || exit 1
  git clone -q "${hub}/me/proj.git" forkpusher
  cd forkpusher || exit 1
  git checkout -q -b pr
  echo "pr" > file.txt
  git commit -q -a -m "PR"
  git push -q origin pr
) || exit 1
pr_commit="$(git -C "${tmpdir}/forkpusher" rev-parse HEAD)"
if ! out="$(cd "${forks}/proj" && "${GIT_CHECKOUT_BRANCH}" me:pr 2>&1)"; then
  fail "nonzero exit status for a slug whose fork has no clone: ${out}"
fi
case "${out}" in
  *"cloning git@github.com:me/proj.git into ${forks}/proj-fork-me"*) ;;
  *) fail "a slug whose fork has no clone did not say that it cloned the fork: ${out}" ;;
esac
new_clone="${forks}/proj-fork-me"
if [ ! -d "${new_clone}" ]; then
  fail "a slug whose fork has no clone did not make ${new_clone}: ${out}"
else
  if [ "$(git -C "${new_clone}" remote | tr '\n' ' ')" != 'origin upstream ' ]; then
    fail "the new clone ${new_clone} has remotes other than origin and upstream: $(git -C "${new_clone}" remote)"
  fi
  if [ "$(git -C "${new_clone}" config --get remote.upstream.url)" != 'git@github.com:up/proj.git' ]; then
    fail "the new clone's upstream is not the upstream repository: $(git -C "${new_clone}" config --get remote.upstream.url)"
  fi
  if [ "$(git -C "${new_clone}" config --get remote.origin.url)" != 'git@github.com:me/proj.git' ]; then
    fail "the new clone's origin is not the fork: $(git -C "${new_clone}" config --get remote.origin.url)"
  fi
  if [ "$(git -C "${new_clone}" config --get remote.origin.gh-resolved)" != 'up/proj' ]; then
    fail "the new clone's remote.origin.gh-resolved is not up/proj: $(git -C "${new_clone}" config --get remote.origin.gh-resolved)"
  fi
  if [ -s "${new_clone}/.git/objects/info/alternates" ]; then
    fail "the new clone depends on another repository's objects: $(cat "${new_clone}/.git/objects/info/alternates")"
  fi
fi
new_branch_dir="${forks}/proj-fork-me-branch-pr"
if [ "$(git -C "${new_branch_dir}" symbolic-ref HEAD 2> /dev/null)" != 'refs/heads/pr' ]; then
  fail "a slug whose fork has no clone did not check out pr in ${new_branch_dir}: ${out}"
elif [ "$(git -C "${new_branch_dir}" rev-parse HEAD)" != "${pr_commit}" ]; then
  fail "a slug whose fork has no clone did not check out the commit of the fork's branch"
fi

# A slug whose fork exists but lacks the branch clones nothing.
git clone -q --bare "${hub}/up/proj.git" "${hub}/other/proj.git"
if out="$(cd "${forks}/proj" && "${GIT_CHECKOUT_BRANCH}" other:nosuchbranch 2>&1)"; then
  fail "zero exit status for a slug whose fork lacks the branch"
fi
case "${out}" in
  *"fork git@github.com:other/proj.git has no branch nosuchbranch"*) ;;
  *) fail "unexpected message for a slug whose fork lacks the branch: ${out}" ;;
esac
if [ -e "${forks}/proj-fork-other" ]; then
  fail "a slug whose fork lacks the branch made ${forks}/proj-fork-other"
fi

# A slug whose clone has the branch checked out names that clone, whether
# the clone already existed or was just made with its fork's default branch
# checked out.
for org in me other; do
  if ! out="$(cd "${forks}/proj" && "${GIT_CHECKOUT_BRANCH}" "${org}:main" 2>&1)"; then
    fail "nonzero exit status for the slug ${org}:main, whose clone has main checked out: ${out}"
  fi
  case "${out}" in
    *"Success: ${forks}/proj-fork-${org} has branch main checked out"*) ;;
    *) fail "unexpected message for the slug ${org}:main, whose clone has main checked out: ${out}" ;;
  esac
  if [ -e "${forks}/proj-fork-${org}-branch-main" ]; then
    fail "the slug ${org}:main made ${forks}/proj-fork-${org}-branch-main"
  fi
done

# A slug whose ORG owns the upstream repository names the clone PROJECT, as
# ORG "-" does, rather than making a second clone of the upstream repository.
git -C "${forks}/proj" push -q origin HEAD:refs/heads/upbranch
if ! out="$(cd "${forks}/proj" && "${GIT_CHECKOUT_BRANCH}" up:upbranch 2>&1)"; then
  fail "nonzero exit status for the slug up:upbranch: ${out}"
fi
if [ "$(git -C "${forks}/proj-branch-upbranch" symbolic-ref HEAD 2> /dev/null)" != 'refs/heads/upbranch' ]; then
  fail "the slug up:upbranch did not check out upbranch in ${forks}/proj-branch-upbranch: ${out}"
fi
if [ -e "${forks}/proj-fork-up" ]; then
  fail "the slug up:upbranch made ${forks}/proj-fork-up: ${out}"
fi

# A clone PROJECT that is shallow, or partial, cannot lend its objects to the
# new clone, which then downloads them all.  The partial clone checks out
# nothing, so that it lacks every blob, as a partial clone of a real project
# lacks those of older commits; a checkout would download the only commit's
# blobs.
for kind in shallow partial; do
  case "${kind}" in
    shallow) set -- --depth 1 ;;
    partial) set -- --filter=blob:none --no-checkout ;;
  esac
  git clone -q "$@" git@github.com:up/proj.git "${tmpdir}/${kind}/proj"
  if ! out="$(cd "${tmpdir}/${kind}/proj" && "${GIT_CHECKOUT_BRANCH}" me:pr 2>&1)"; then
    fail "nonzero exit status for a slug whose fork has no clone, in a ${kind} clone PROJECT: ${out}"
  elif [ "$(git -C "${tmpdir}/${kind}/proj-fork-me-branch-pr" rev-parse HEAD 2> /dev/null)" != "${pr_commit}" ]; then
    fail "a slug in a ${kind} clone PROJECT did not check out the commit of the fork's branch: ${out}"
  fi
done

# Without a clone PROJECT, the fork's URL comes from the current clone.  A
# directory PROJECT that is not a clone does not count, even within another
# repository.  The upstream repository is the current clone's remote
# "upstream", whichever remote its branch is fetched from.  Without that
# remote, the upstream repository is the one that `remote.origin.gh-resolved`
# names, and it is unknown if that is unset, because "origin" is the current
# clone's own fork; then the new clone has no remote "upstream".
git init -q "${tmpdir}/encl"
encl="$(cd "${tmpdir}/encl" && pwd -P)"
mkdir "${encl}/proj"
git clone -q git@github.com:me/proj.git "${encl}/proj-fork-me"
git -C "${encl}/proj-fork-me" remote add upstream git@github.com:up/proj.git
git -C "${encl}/proj-fork-me" fetch -q upstream
for org in third fourth; do
  git clone -q --bare "${hub}/up/proj.git" "${hub}/${org}/proj.git"
done
for org in other third fourth; do
  case "${org}" in
    other)
      expected_resolved='up/proj'
      expected_upstream='git@github.com:up/proj.git'
      ;;
    third)
      git -C "${encl}/proj-fork-me" remote remove upstream
      expected_resolved=''
      expected_upstream=''
      ;;
    fourth)
      git -C "${encl}/proj-fork-me" config remote.origin.gh-resolved up/proj
      expected_resolved='up/proj'
      expected_upstream='git@github.com:up/proj.git'
      ;;
  esac
  if ! out="$(cd "${encl}/proj-fork-me" && "${GIT_CHECKOUT_BRANCH}" "${org}:main" 2>&1)"; then
    fail "nonzero exit status for the slug ${org}:main without a clone PROJECT: ${out}"
  fi
  if [ "$(git -C "${encl}/proj-fork-${org}" config --get remote.origin.url)" != "git@github.com:${org}/proj.git" ]; then
    fail "the slug ${org}:main without a clone PROJECT did not clone ${org}'s fork: ${out}"
  fi
  actual_resolved="$(git -C "${encl}/proj-fork-${org}" config --get remote.origin.gh-resolved)"
  if [ "${actual_resolved}" != "${expected_resolved}" ]; then
    fail "the slug ${org}:main without a clone PROJECT set remote.origin.gh-resolved to [${actual_resolved}], not [${expected_resolved}]"
  fi
  actual_upstream="$(git -C "${encl}/proj-fork-${org}" config --get remote.upstream.url)"
  if [ "${actual_upstream}" != "${expected_upstream}" ]; then
    fail "the slug ${org}:main without a clone PROJECT set the remote upstream to [${actual_upstream}], not [${expected_upstream}]"
  fi
done

# Without a clone PROJECT, a slug whose ORG owns the upstream repository names
# PROJECT, which is not a clone, rather than making a second clone of the
# upstream repository.
if out="$(cd "${encl}/proj-fork-me" && "${GIT_CHECKOUT_BRANCH}" up:main 2>&1)"; then
  fail "zero exit status for the slug up:main without a clone PROJECT"
fi
case "${out}" in
  *"names the clone ${encl}/proj"*"not the top level of a git working tree: ${encl}/proj"*) ;;
  *) fail "unexpected message for the slug up:main without a clone PROJECT: ${out}" ;;
esac
if [ -e "${encl}/proj-fork-up" ]; then
  fail "the slug up:main without a clone PROJECT made ${encl}/proj-fork-up"
fi
# A directory PROJECT that is a linked worktree whose repository is gone is
# reported as such, rather than merely as not the top level of a working tree.
printf 'gitdir: %s\n' "${encl}/gone/.git/worktrees/proj" > "${encl}/proj/.git"
if out="$(cd "${encl}/proj-fork-me" && "${GIT_CHECKOUT_BRANCH}" up:main 2>&1)"; then
  fail "zero exit status for the slug up:main with a broken clone PROJECT"
fi
case "${out}" in
  *"ERROR: broken git working tree: ${encl}/proj"*"its repository does not exist; it was moved or deleted: ${encl}/gone/.git"*) ;;
  *) fail "unexpected message for the slug up:main with a broken clone PROJECT: ${out}" ;;
esac
rm "${encl}/proj/.git"

# A slug whose ORG owns the upstream repository looks for the branch on the
# upstream remote, even if the clone PROJECT pushes to some other remote.
git -C "${forks}/proj" push -q origin HEAD:refs/heads/upbranch2
git -C "${forks}/proj" remote add mine git@github.com:me/proj.git
git -C "${forks}/proj" config remote.pushDefault mine
if ! out="$(cd "${forks}/proj" && "${GIT_CHECKOUT_BRANCH}" up:upbranch2 2>&1)"; then
  fail "nonzero exit status for the slug up:upbranch2 in a clone PROJECT that pushes to a fork: ${out}"
elif [ "$(git -C "${forks}/proj-branch-upbranch2" config --get branch.upbranch2.remote)" != 'origin' ]; then
  fail "the slug up:upbranch2 did not check out the upstream remote's branch: ${out}"
fi
git -C "${forks}/proj" config --unset remote.pushDefault
git -C "${forks}/proj" remote remove mine

# A slug whose branch is not a valid branch name is an error, with the usage
# message.
if out="$(cd "${slugs}/proj" && "${GIT_CHECKOUT_BRANCH}" me:a:b 2>&1)"; then
  fail "zero exit status for a slug whose branch is not a valid name"
fi
case "${out}" in
  *"not a valid branch name: a:b"*"Usage:"*) ;;
  *) fail "unexpected message for a slug whose branch is not a valid name: ${out}" ;;
esac

# A slug given outside any working tree is an error.
if out="$(cd "${slugs}" && "${GIT_CHECKOUT_BRANCH}" me:feature 2>&1)"; then
  fail "zero exit status for a slug given outside a working tree"
fi
case "${out}" in
  *"a slug must be given in a working tree"*) ;;
  *) fail "unexpected message for a slug given outside a working tree: ${out}" ;;
esac

# The wrong number of arguments is an error.
if (cd "${repo}" && "${GIT_CHECKOUT_BRANCH}" > /dev/null 2>&1); then
  fail "zero exit status when given no argument"
fi
if (cd "${repo}" && "${GIT_CHECKOUT_BRANCH}" a b > /dev/null 2>&1); then
  fail "zero exit status when given two arguments"
fi

if [ "${status}" = 0 ]; then
  echo "test-git-checkout-branch.sh: all tests passed"
fi
exit "${status}"
