#!/bin/sh

# Tests the `git-remove-branch-directory` script.
#
# Usage:
#   tests/test-git-remove-branch-directory.sh
#
# The exit status is 0 if all tests pass, 1 otherwise.
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.  Every removal that it checks is of a directory
# under that temporary directory.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMMANDS_DIR="$(CDPATH='' cd -- "${TESTS_DIR}/.." && pwd -P)" || exit 1
COMMAND="${COMMANDS_DIR}/git-remove-branch-directory"

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"
# shellcheck source=common-test-functions.sh
. "${TESTS_DIR}/common-test-functions.sh"

status=0

fail() {
  echo "${SCRIPT_NAME}: FAIL: $*" >&2
  status=1
}

work="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
trap 'rm -rf "${work}"' EXIT
trap 'rm -rf "${work}"; trap - INT; kill -s INT "$$"' INT
trap 'rm -rf "${work}"; trap - TERM; kill -s TERM "$$"' TERM

work="$(CDPATH='' cd -- "${work}" && pwd -P)"
sanitize_git_env "${work}"
# Some checks match English messages, such as rm's "Permission denied".
LC_ALL=C
export LC_ALL

## Usage: run_command DESCRIPTION EXPECTED-STATUS ARGUMENT...
## Runs the command under test, checks its exit status, and sets ${out} to
## everything that it printed.
run_command() {
  run_command_description="$1"
  run_command_expected="$2"
  shift 2
  out="$("${COMMAND}" "$@" 2>&1)"
  run_command_status="$?"
  if [ "${run_command_status}" -ne "${run_command_expected}" ]; then
    fail "${run_command_description}: exit status ${run_command_status}, expected ${run_command_expected}: ${out}"
  fi
}

## Usage: check_gone DESCRIPTION DIRECTORY
check_gone() {
  if [ -e "$2" ]; then
    fail "$1: $2 was not removed"
  fi
}

## Usage: check_present DESCRIPTION DIRECTORY
check_present() {
  if [ ! -e "$2" ]; then
    fail "$1: $2 was removed"
  fi
}

## Usage: check_message DESCRIPTION TEXT
## Checks that the last command's output contains TEXT.
check_message() {
  if ! printf '%s\n' "${out}" | grep -q -F -- "$2"; then
    fail "$1: the output does not contain [$2]: ${out}"
  fi
}

## Usage: check_no_message DESCRIPTION TEXT
## Checks that the last command's output does not contain TEXT.
check_no_message() {
  if printf '%s\n' "${out}" | grep -q -F -- "$2"; then
    fail "$1: the output contains [$2]: ${out}"
  fi
}

## Usage: check_line DESCRIPTION LINE
## Checks that a line of the last command's output is exactly LINE.
check_line() {
  if ! printf '%s\n' "${out}" | grep -q -x -F -- "$2"; then
    fail "$1: the output has no line [$2]: ${out}"
  fi
}

## Usage: check_last_line DESCRIPTION LINE
## Checks that the last line of the last command's output is exactly LINE.
check_last_line() {
  if [ "$(printf '%s\n' "${out}" | tail -n 1)" != "$2" ]; then
    fail "$1: the last line of the output is not [$2]: ${out}"
  fi
}

## Create a remote with one commit on "main" and a branch for each test to
## clone.
remote="${work}/myrepo.git"
git init -q --bare -b main "${remote}"
# Redirect stderr to suppress the "you appear to have cloned an empty
# repository" warning.
git clone -q "${remote}" "${work}/seed" 2> /dev/null
echo "first line" > "${work}/seed/file.txt"
git -C "${work}/seed" add file.txt
git -C "${work}/seed" commit -q -m "Initial commit"
git -C "${work}/seed" push -q -u origin main
for branch in clean dirty merging applying picking reverting \
  unpushed both several1 several2 host inside \
  stashed detached localtag corrupt stale lockedstale envgitdir indexfile wthost \
  squashed empty landedwaived landedforced savedchange partlysaved deletion \
  chmodded localsaved submodulesaved manytags savedcommit reverted copied \
  overwritten partlysavedcommits stashsaved stashuntracked subignored \
  deletedunlanded deletedsquashed otherdeleted unaskable unaskableclean \
  unaskablesquashed stalelanded manyunpushed; do
  git -C "${work}/seed" push -q origin "main:refs/heads/${branch}"
done

## Usage: make_clone BRANCH
## Clones BRANCH into ${work}/myrepo-branch-BRANCH and prints the directory.
make_clone() {
  git clone -q -b "$1" "${remote}" "${work}/myrepo-branch-$1"
  printf '%s\n' "${work}/myrepo-branch-$1"
}

## Usage: add_unpushed_commit DIRECTORY
## Puts a commit that no remote-tracking ref and no tag holds on a branch that
## DIRECTORY does not have checked out, and leaves the working tree clean.
## That is the case the check exists to catch:  a clone whose unpushed work is
## on a branch nobody has looked at in a long time.
add_unpushed_commit() {
  echo "unpushed work" > "$1/unpushed.txt"
  git -C "$1" add unpushed.txt
  git -C "$1" commit -q -m "An unpushed commit"
  git -C "$1" update-ref refs/heads/side HEAD
  git -C "$1" reset -q --hard HEAD~1
}

## Usage: make_nested_clone DIRECTORY
## Clones the remote's `main` into DIRECTORY/deps/inner, and prints the new
## clone's directory.
make_nested_clone() {
  git clone -q -b main "${remote}" "$1/deps/inner"
  printf '%s\n' "$1/deps/inner"
}

## Usage: squash_merge DIRECTORY
## Squash-merges the HEAD of DIRECTORY into the remote's `main`, as landing a
## pull request does, and fetches the result into DIRECTORY.
squash_merge() {
  git -C "${work}/seed" fetch -q "$1" HEAD
  git -C "${work}/seed" merge -q --squash FETCH_HEAD > /dev/null 2>&1
  git -C "${work}/seed" commit -q -m "Squash-merge of $(basename -- "$1")"
  git -C "${work}/seed" push -q origin main
  git -C "$1" fetch -q origin
}

###########################################################################
## What is removed.
###########################################################################

# A clone that holds nothing at risk.
clean="$(make_clone clean)"
run_command 'a clone with nothing at risk' 0 "${clean}"
check_gone 'a clone with nothing at risk' "${clean}"

# A directory that is no repository at all, which is the `.project`-only
# directory that `git-orphaned-branches` also reports.
project="${work}/myrepo-branch-project"
mkdir -p "${project}"
touch "${project}/.project"
run_command 'a directory that is no repository' 0 "${project}"
check_gone 'a directory that is no repository' "${project}"

# A directory that `rm -rf` cannot remove entirely, because it holds a file in
# a directory that the user cannot write, as when a container running as root
# created a `.venv`.  What remains is moved to a new directory in /tmp if
# rename(2) can move it there, and otherwise beneath ~/tmp/DELETEME.  HOME is
# under ${work}, so the second destination is always on the same file system,
# and the test never writes in the real ~/tmp.  Which destination succeeds is
# hard to predict:  for example, `df` reports two btrfs subvolumes as one file
# system, but rename(2) cannot move between them.  So either is accepted.  The
# superuser can delete any file, so skip this case, and the similar ones for a
# linked worktree, when running as root.
if [ "$(id -u)" -ne 0 ]; then
  undeletable="${work}/myrepo-branch-undeletable"
  mkdir -p "${undeletable}/.venv/bin"
  touch "${undeletable}/.venv/bin/python" "${undeletable}/other"
  chmod 555 "${undeletable}/.venv/bin"
  saved_home="${HOME}"
  HOME="${work}/home"
  export HOME
  run_command 'a directory that rm -rf cannot remove entirely' 0 "${undeletable}"
  HOME="${saved_home}"
  check_gone 'a directory that rm -rf cannot remove entirely' "${undeletable}"
  case "${out}" in
    *"so moved what remains to /tmp/"* | *"so moved what remains to ${work}/home/tmp/DELETEME/"*)
      moved="${out##*so moved what remains to }"
      if [ ! -e "${moved}/myrepo-branch-undeletable/.venv/bin/python" ]; then
        fail "a directory that rm -rf cannot remove entirely: not in ${moved}: ${out}"
      fi
      if [ -e "${moved}/myrepo-branch-undeletable/other" ]; then
        fail "a directory that rm -rf cannot remove entirely: moved a file that rm -rf can remove"
      fi
      case "${out}" in
        *'Permission denied'*)
          fail "a directory that rm -rf cannot remove entirely: printed rm's messages: ${out}"
          ;;
      esac
      chmod -R u+w "${moved}"
      rm -rf -- "${moved}"
      ;;
    *)
      fail "a directory that rm -rf cannot remove entirely: did not say that it moved it to /tmp or ~/tmp/DELETEME: ${out}"
      chmod -R u+w "${undeletable}"
      ;;
  esac
fi

# A directory that is no repository and holds nothing but Python build output,
# which `git-orphaned-branches` also reports.
python_leftover="${work}/myrepo-branch-python"
mkdir -p "${python_leftover}/.venv/bin"
touch "${python_leftover}/.venv/bin/python"
run_command 'a directory of Python build output' 0 "${python_leftover}"
check_gone 'a directory of Python build output' "${python_leftover}"

# Several directories in one invocation, since a caller passes a whole list.
several1="$(make_clone several1)"
several2="$(make_clone several2)"
run_command 'several directories' 0 "${several1}" "${several2}"
check_gone 'several directories' "${several1}"
check_gone 'several directories' "${several2}"

###########################################################################
## Uncommitted changes to tracked files.
###########################################################################

dirty="$(make_clone dirty)"
echo "an uncommitted change" >> "${dirty}/file.txt"
run_command 'uncommitted changes' 1 "${dirty}"
check_present 'uncommitted changes' "${dirty}"
check_message 'uncommitted changes' \
  "refusing to remove ${dirty}: 1 tracked file(s) have uncommitted changes; re-run with --force-uncommitted"

# A merge that stopped with a conflict explains the uncommitted changes, so
# the refusal says that it is in progress.
merging="$(make_clone merging)"
git -C "${merging}" checkout -q -b side
echo "the side's change" >> "${merging}/file.txt"
git -C "${merging}" commit -q -a -m "The side's change"
git -C "${merging}" checkout -q -
echo "a conflicting change" >> "${merging}/file.txt"
git -C "${merging}" commit -q -a -m "A conflicting change"
if git -C "${merging}" merge -q side > /dev/null 2>&1; then
  fail "the merge in ${merging} did not stop with a conflict"
fi
run_command 'a merge in progress' 1 "${merging}"
check_present 'a merge in progress' "${merging}"
check_message 'a merge in progress' \
  "tracked file(s) have uncommitted changes, and a merge is in progress"

# `git am` uses a state directory that a rebase can also use, but it is not a
# rebase.
applying="$(make_clone applying)"
git -C "${applying}" checkout -q -b side
echo "the side's change" >> "${applying}/file.txt"
git -C "${applying}" commit -q -a -m "The side's change"
git -C "${applying}" format-patch -1 --stdout > "${work}/side.patch"
git -C "${applying}" checkout -q -
echo "a conflicting change" >> "${applying}/file.txt"
git -C "${applying}" commit -q -a -m "A conflicting change"
if git -C "${applying}" am -q --3way "${work}/side.patch" > /dev/null 2>&1; then
  fail "the patch application in ${applying} did not stop with a conflict"
fi
run_command 'a patch application in progress' 1 "${applying}"
check_present 'a patch application in progress' "${applying}"
check_message 'a patch application in progress' \
  "tracked file(s) have uncommitted changes, and a patch application (git am) is in progress"

# After a cherry-pick or revert of several commits stops with a conflict and the
# user commits the resolution, only the `sequencer` directory records the
# operation.
for operation in cherry-pick revert; do
  case "${operation}" in
    cherry-pick) sequenced="$(make_clone picking)" ;;
    revert) sequenced="$(make_clone reverting)" ;;
  esac
  git -C "${sequenced}" checkout -q -b side
  for change in first second; do
    echo "the side's ${change} change" >> "${sequenced}/file.txt"
    git -C "${sequenced}" commit -q -a -m "The side's ${change} change"
  done
  git -C "${sequenced}" checkout -q -
  echo "a conflicting change" >> "${sequenced}/file.txt"
  git -C "${sequenced}" commit -q -a -m "A conflicting change"
  if git -C "${sequenced}" "${operation}" side~1 side > /dev/null 2>&1; then
    fail "the ${operation} in ${sequenced} did not stop with a conflict"
  fi
  git -C "${sequenced}" commit -q -a -m "Resolve the first conflict"
  echo "an uncommitted change" >> "${sequenced}/file.txt"
  if [ ! -f "${sequenced}/.git/sequencer/todo" ] \
    || [ -e "${sequenced}/.git/CHERRY_PICK_HEAD" ] \
    || [ -e "${sequenced}/.git/REVERT_HEAD" ]; then
    fail "the ${operation} in ${sequenced} is not recorded only in the sequencer directory"
  fi
  run_command "a ${operation} in progress" 1 "${sequenced}"
  check_present "a ${operation} in progress" "${sequenced}"
  check_message "a ${operation} in progress" \
    "tracked file(s) have uncommitted changes, and a ${operation} is in progress"
done

# An untracked file is not a reason to refuse:  a branch directory is full of
# build output, and refusing on account of it would refuse nearly every
# directory.
touch "${dirty}/untracked-build-output"
run_command 'uncommitted changes, ignoring untracked files' 1 "${dirty}"
check_message 'uncommitted changes, ignoring untracked files' \
  "1 tracked file(s) have uncommitted changes"

# The narrow flag waives this check, and says what it overrode.
run_command 'uncommitted changes waived' 0 --force-uncommitted "${dirty}"
check_gone 'uncommitted changes waived' "${dirty}"
check_message 'uncommitted changes waived' \
  "--force-uncommitted: deleting 1 tracked file(s) with uncommitted changes"

# A directory within a working tree is not a branch directory, but `rm -rf`
# would take its tracked files with it, so the same check applies to it.
inside="$(make_clone inside)"
mkdir -p "${inside}/subdir"
echo "tracked" > "${inside}/subdir/tracked.txt"
git -C "${inside}" add subdir/tracked.txt
git -C "${inside}" commit -q -m "Add a subdirectory"
echo "modified" >> "${inside}/subdir/tracked.txt"
run_command 'a subdirectory with uncommitted changes' 1 "${inside}/subdir"
check_present 'a subdirectory with uncommitted changes' "${inside}/subdir"
run_command 'a subdirectory with uncommitted changes, waived' 0 \
  --force-uncommitted "${inside}/subdir"
check_gone 'a subdirectory with uncommitted changes, waived' "${inside}/subdir"

###########################################################################
## Uncommitted changes that a remote holds.
###########################################################################

## Usage: push_elsewhere BRANCH LINE
## Pushes to the remote's branch "BRANCH-elsewhere" a commit that appends LINE
## to file.txt, as if the change had landed by way of some other branch.
push_elsewhere() {
  git -C "${work}/seed" checkout -q -b "$1-elsewhere" main
  echo "$2" >> "${work}/seed/file.txt"
  git -C "${work}/seed" commit -q -a -m "$2"
  git -C "${work}/seed" push -q origin "$1-elsewhere"
  git -C "${work}/seed" checkout -q main
}

# A file whose uncommitted contents a remote-tracking ref holds is saved.
# That holds for staged contents too.
savedchange="$(make_clone savedchange)"
push_elsewhere savedchange 'a change that is saved'
git -C "${savedchange}" fetch -q origin
echo 'a change that is saved' >> "${savedchange}/file.txt"
git -C "${savedchange}" add file.txt
run_command 'a saved uncommitted change' 0 "${savedchange}"
check_gone 'a saved uncommitted change' "${savedchange}"

# A change is saved among many tags, whose trees' hashes, one per line, are
# longer than a single argument to a command can be.
manytags="$(make_clone manytags)"
push_elsewhere manytags 'a change among many tags'
git -C "${manytags}" fetch -q origin
awk 'BEGIN {
    for (i = 0; i < 2000; i++) {
      printf "commit refs/tags/many-%d\n", i
      printf "committer Tester <tester@example.com> 0 +0000\ndata 0\n"
      printf "M 644 inline tag.txt\ndata <<END\n%d\nEND\n\n", i
    }
  }' | git -C "${manytags}" fast-import --quiet
echo 'a change among many tags' >> "${manytags}/file.txt"
run_command 'a saved uncommitted change among many tags' 0 "${manytags}"
check_gone 'a saved uncommitted change among many tags' "${manytags}"

# Only the files whose changes are saved are discounted.
partlysaved="$(make_clone partlysaved)"
push_elsewhere partlysaved 'another change that is saved'
git -C "${partlysaved}" fetch -q origin
echo 'another change that is saved' >> "${partlysaved}/file.txt"
echo 'a tracked file' > "${partlysaved}/other.txt"
git -C "${partlysaved}" add other.txt
run_command 'a partly saved uncommitted change' 1 "${partlysaved}"
check_present 'a partly saved uncommitted change' "${partlysaved}"
check_message 'a partly saved uncommitted change' \
  "refusing to remove ${partlysaved}: 1 tracked file(s) have uncommitted changes"
# Contents in the index that differ from the working tree's are work too.
git -C "${partlysaved}" rm -q --cached other.txt
echo 'staged contents that are not saved' >> "${partlysaved}/file.txt"
git -C "${partlysaved}" add file.txt
git -C "${partlysaved}" show origin/partlysaved-elsewhere:file.txt \
  > "${partlysaved}/file.txt"
run_command 'unsaved staged contents' 1 "${partlysaved}"
check_present 'unsaved staged contents' "${partlysaved}"

# A deletion is never saved, though every remaining file is unchanged.
deletion="$(make_clone deletion)"
git -C "${deletion}" rm -q file.txt
run_command 'an uncommitted deletion' 1 "${deletion}"
check_present 'an uncommitted deletion' "${deletion}"
check_message 'an uncommitted deletion' \
  "refusing to remove ${deletion}: 1 tracked file(s) have uncommitted changes"

# An uncommitted change of mode alone is not saved by the file's contents.
chmodded="$(make_clone chmodded)"
chmod +x "${chmodded}/file.txt"
run_command 'an uncommitted change of mode' 1 "${chmodded}"
check_present 'an uncommitted change of mode' "${chmodded}"
check_message 'an uncommitted change of mode' \
  "refusing to remove ${chmodded}: 1 tracked file(s) have uncommitted changes"
chmod -x "${chmodded}/file.txt"

# A clone's local branch does not save a change, because the removal deletes
# the branch with the clone.  `--force-unpushed` waives the refusal on
# account of the branch's commit, which leaves only the uncommitted change.
localsaved="$(make_clone localsaved)"
echo 'a change that a local branch holds' >> "${localsaved}/file.txt"
git -C "${localsaved}" commit -q -a -m 'Hold the change'
git -C "${localsaved}" branch localsaved-copy
git -C "${localsaved}" reset -q --soft HEAD~1
run_command 'a change that only a local branch holds' 1 --force-unpushed \
  "${localsaved}"
check_present 'a change that only a local branch holds' "${localsaved}"
check_message 'a change that only a local branch holds' \
  "refusing to remove ${localsaved}: 1 tracked file(s) have uncommitted changes"

# A change to a submodule is never saved, even when a remote-tracking ref
# holds the commit that the submodule has checked out.  Every commit, in the
# clone and in the submodule, is on a remote-tracking ref.
submodulesaved="$(make_clone submodulesaved)"
git -C "${submodulesaved}" -c protocol.file.allow=always submodule add -q \
  "${remote}" sub
git -C "${submodulesaved}" commit -q -m 'Add a submodule'
git -C "${submodulesaved}/sub" checkout -q origin/savedchange-elsewhere
git -C "${submodulesaved}" commit -q -a -m 'Change the submodule'
git -C "${submodulesaved}" push -q origin HEAD:submodulesaved-elsewhere
git -C "${submodulesaved}" reset -q --soft HEAD~1
run_command 'an uncommitted change to a submodule' 1 "${submodulesaved}"
check_present 'an uncommitted change to a submodule' "${submodulesaved}"
check_message 'an uncommitted change to a submodule' \
  "refusing to remove ${submodulesaved}: 1 tracked file(s) have uncommitted changes"
check_no_message 'an uncommitted change to a submodule' 'commit(s)'

# Within a working tree, any ref saves a change, but a ref's history does not,
# and files outside the directory do not count.
mkdir -p "${inside}/saved"
echo 'old contents' > "${inside}/saved/tracked.txt"
git -C "${inside}" add saved/tracked.txt
git -C "${inside}" commit -q -m "Add a file"
echo 'new contents' > "${inside}/saved/tracked.txt"
git -C "${inside}" commit -q -a -m "Change the file"
echo 'old contents' > "${inside}/saved/tracked.txt"
run_command 'a subdirectory with changes that history holds' 1 "${inside}/saved"
check_present 'a subdirectory with changes that history holds' "${inside}/saved"
git -C "${inside}" branch saved-elsewhere HEAD~1
echo 'an unsaved change outside the directory' >> "${inside}/file.txt"
run_command 'a subdirectory with saved changes' 0 "${inside}/saved"
check_gone 'a subdirectory with saved changes' "${inside}/saved"

###########################################################################
## Commits that no remote-tracking ref and no tag holds.
###########################################################################

unpushed="$(make_clone unpushed)"
add_unpushed_commit "${unpushed}"
# The refusal lists each commit that it protects, and a ref that holds it.
unpushed_commit_line="  $(git -C "${unpushed}" log -1 --format='%h %ad %s' --date=short side) (side)"
run_command 'unpushed commits' 1 "${unpushed}"
check_present 'unpushed commits' "${unpushed}"
check_message 'unpushed commits' \
  "refusing to remove ${unpushed}: 1 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"
check_line 'unpushed commits are listed' "${unpushed_commit_line}"

# Each flag waives exactly one check.
run_command 'unpushed commits, with the other flag' 1 \
  --force-uncommitted "${unpushed}"
check_present 'unpushed commits, with the other flag' "${unpushed}"
run_command 'unpushed commits waived' 0 --force-unpushed "${unpushed}"
check_gone 'unpushed commits waived' "${unpushed}"
check_line 'unpushed commits waived' \
  "git-remove-branch-directory: ${unpushed}: --force-unpushed: deleting 1 commit(s) that are on no remote-tracking ref or tag"
check_line 'deleted commits are listed' "${unpushed_commit_line}"

# The refusal lists at most 10 commits, and says how many more there are.
manyunpushed="$(make_clone manyunpushed)"
for n in 1 2 3 4 5 6 7 8 9 10 11 12; do
  echo "${n}" > "${manyunpushed}/many.txt"
  git -C "${manyunpushed}" add many.txt
  git -C "${manyunpushed}" commit -q -m "Unpushed commit ${n}"
done
run_command 'many unpushed commits' 1 "${manyunpushed}"
check_message 'many unpushed commits' \
  "refusing to remove ${manyunpushed}: 12 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"
check_line 'many unpushed commits: the newest is listed' \
  "  $(git -C "${manyunpushed}" log -1 --format='%h %ad %s' --date=short HEAD) (manyunpushed)"
check_no_message 'many unpushed commits: the oldest is not listed' 'Unpushed commit 2'
check_line 'many unpushed commits: the rest are counted' '  ... and 2 more'

# A directory that fails both checks needs both waivers, which is what
# `--force` is.
both="$(make_clone both)"
add_unpushed_commit "${both}"
echo "an uncommitted change" >> "${both}/file.txt"
run_command 'both checks' 1 "${both}"
# One line gives both reasons and both waivers, rather than one line per check.
check_line 'both checks' \
  "git-remove-branch-directory: refusing to remove ${both}: 1 tracked file(s) have uncommitted changes; 1 commit(s) are on no remote-tracking ref or tag; re-run with --force-uncommitted --force-unpushed"
if [ "$(printf '%s\n' "${out}" | grep -c -F -e 'refusing to remove')" -ne 1 ]; then
  fail "both checks: the output does not have exactly one refusal: ${out}"
fi
run_command 'both checks, one waiver' 1 --force-uncommitted "${both}"
check_present 'both checks, one waiver' "${both}"
run_command 'both checks, the other waiver' 1 --force-unpushed "${both}"
check_present 'both checks, the other waiver' "${both}"
run_command 'both checks, --force' 0 --force "${both}"
check_gone 'both checks, --force' "${both}"

# A tab in the directory's name does not garble the refusal.
tabbed="${work}/myrepo-branch-tab$(printf '\t')bed"
git clone -q -b main "${remote}" "${tabbed}"
echo "an uncommitted change" >> "${tabbed}/file.txt"
run_command 'a tab in the directory name' 1 "${tabbed}"
check_last_line 'a tab in the directory name' \
  "git-remove-branch-directory: refusing to remove ${tabbed}: 1 tracked file(s) have uncommitted changes; re-run with --force-uncommitted"

# A squash-merge puts a branch's changes in the remote's default branch, but
# not its commits, which no remote holds.  Removing them loses nothing.
squashed="$(make_clone squashed)"
echo "squashed work" > "${squashed}/squashed.txt"
git -C "${squashed}" add squashed.txt
git -C "${squashed}" commit -q -m "Work to squash-merge"
echo "more squashed work" >> "${squashed}/squashed.txt"
git -C "${squashed}" commit -q -a -m "More work to squash-merge"
squash_merge "${squashed}"
# Work after the squash-merge has not landed, and neither, then, has the
# branch.  None of the branch's three commits is saved, because the branch's
# last commit gives squashed.txt contents that no remote holds.
echo "work after the squash-merge" >> "${squashed}/squashed.txt"
git -C "${squashed}" commit -q -a -m "Work after the squash-merge"
run_command 'work after a squash-merge' 1 "${squashed}"
check_present 'work after a squash-merge' "${squashed}"
check_message 'work after a squash-merge' \
  "refusing to remove ${squashed}: 3 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"
git -C "${squashed}" reset -q --hard HEAD~1
run_command 'a squash-merged branch' 0 "${squashed}"
check_gone 'a squash-merged branch' "${squashed}"

# A remote-tracking ref whose branch was deleted in the remote holds commits
# that the remote no longer has, and `rm -rf` deletes the ref, so it does not
# count as holding them.  That is what a pull request that was closed without
# landing, and whose branch was then deleted, leaves behind, before the clone
# prunes its remote-tracking refs.
deletedunlanded="$(make_clone deletedunlanded)"
echo "work that never landed" > "${deletedunlanded}/unlanded.txt"
git -C "${deletedunlanded}" add unlanded.txt
git -C "${deletedunlanded}" commit -q -m "Work that never landed"
git -C "${deletedunlanded}" push -q origin deletedunlanded
git --git-dir="${remote}" branch -q -D deletedunlanded
run_command 'a stale remote-tracking ref' 1 "${deletedunlanded}"
check_present 'a stale remote-tracking ref' "${deletedunlanded}"
check_message 'a stale remote-tracking ref' \
  "refusing to remove ${deletedunlanded}: 1 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"
# The note about the ref follows the refusal, whose commits it mentions.
check_last_line 'a stale remote-tracking ref' \
  "git-remove-branch-directory: ${deletedunlanded}: remote-tracking ref(s) origin/deletedunlanded hold some of those commits, but no remote that still has their branches was found, and removing the directory deletes the refs"
# The list names a commit by a local branch, not by the stale ref, even though
# the stale ref points at the commit and the branch is 1 commit ahead of it.
stale_commit_line="  $(git -C "${deletedunlanded}" log -1 --format='%h %ad %s' --date=short HEAD) (deletedunlanded~1)"
echo "more work" >> "${deletedunlanded}/unlanded.txt"
git -C "${deletedunlanded}" commit -q -a -m "More work that never landed"
run_command 'a commit at a stale remote-tracking ref' 1 "${deletedunlanded}"
check_line 'a commit at a stale remote-tracking ref' "${stale_commit_line}"
run_command 'a stale remote-tracking ref, waived' 0 --force-unpushed \
  "${deletedunlanded}"
check_gone 'a stale remote-tracking ref, waived' "${deletedunlanded}"

# But a squash-merged branch whose remote branch was then deleted is removed,
# though only a stale remote-tracking ref holds its commits.
deletedsquashed="$(make_clone deletedsquashed)"
echo "work to land" > "${deletedsquashed}/deletedsquashed.txt"
git -C "${deletedsquashed}" add deletedsquashed.txt
git -C "${deletedsquashed}" commit -q -m "Work to squash-merge"
git -C "${deletedsquashed}" push -q origin deletedsquashed
squash_merge "${deletedsquashed}"
git --git-dir="${remote}" branch -q -D deletedsquashed
run_command 'a squash-merged branch with a stale remote-tracking ref' 0 \
  "${deletedsquashed}"
check_gone 'a squash-merged branch with a stale remote-tracking ref' \
  "${deletedsquashed}"

# A stale remote-tracking ref of a branch that the clone does not have holds
# none of the clone's own work, so it does not prevent the removal.
otherdeleted="$(make_clone otherdeleted)"
git -C "${work}/seed" fetch -q origin otherdeleted
git -C "${work}/seed" checkout -q -b otherdeleted FETCH_HEAD
echo "someone else's work" > "${work}/seed/other.txt"
git -C "${work}/seed" add other.txt
git -C "${work}/seed" commit -q -m "Someone else's work"
git -C "${work}/seed" push -q origin otherdeleted
git -C "${work}/seed" checkout -q main
git -C "${work}/seed" branch -q -D otherdeleted
git -C "${otherdeleted}" fetch -q origin
git -C "${otherdeleted}" checkout -q -b local-other origin/main
git -C "${otherdeleted}" branch -q -D otherdeleted
git --git-dir="${remote}" branch -q -D otherdeleted
run_command "a stale remote-tracking ref of another's branch" 0 "${otherdeleted}"
check_gone "a stale remote-tracking ref of another's branch" "${otherdeleted}"

# A remote that cannot be asked might no longer have any of the branches of
# its remote-tracking refs, other than its default branch, so none of them
# holds commits.
unaskable="$(make_clone unaskable)"
echo "pushed work" > "${unaskable}/unaskable.txt"
git -C "${unaskable}" add unaskable.txt
git -C "${unaskable}" commit -q -m "Pushed work"
git -C "${unaskable}" push -q origin unaskable
git -C "${unaskable}" remote set-url origin "${work}/no-such-repository.git"
run_command 'a remote that cannot be asked' 1 "${unaskable}"
check_present 'a remote that cannot be asked' "${unaskable}"
check_message 'a remote that cannot be asked' \
  "git-remove-branch-directory: ${unaskable}: cannot ask remote origin which branches it has, so of its remote-tracking refs only its default branch, origin/main, counts as holding commits: "
check_line 'a remote that cannot be asked' \
  "git-remove-branch-directory: ${unaskable}: remote-tracking ref(s) origin/unaskable hold some of those commits, but no remote that still has their branches was found, and removing the directory deletes the refs"

# A clone whose commits a remote's default branch holds is removed without
# asking the remote anything, so a remote that cannot be asked does not
# matter.
unaskableclean="$(make_clone unaskableclean)"
git -C "${unaskableclean}" remote set-url origin "${work}/no-such-repository.git"
run_command 'a remote that cannot be asked, a clean clone' 0 "${unaskableclean}"
check_gone 'a remote that cannot be asked, a clean clone' "${unaskableclean}"
check_no_message 'a remote that cannot be asked, a clean clone' 'cannot ask remote'

# The default branch of a remote that cannot be asked still holds commits,
# so a branch whose changes landed there is removed.
unaskablesquashed="$(make_clone unaskablesquashed)"
echo "work to land" > "${unaskablesquashed}/unaskablesquashed.txt"
git -C "${unaskablesquashed}" add unaskablesquashed.txt
git -C "${unaskablesquashed}" commit -q -m "Work to squash-merge"
git -C "${unaskablesquashed}" push -q origin unaskablesquashed
squash_merge "${unaskablesquashed}"
git -C "${unaskablesquashed}" remote set-url origin \
  "${work}/no-such-repository.git"
run_command 'a remote that cannot be asked, a squash-merged branch' 0 \
  "${unaskablesquashed}"
check_gone 'a remote that cannot be asked, a squash-merged branch' \
  "${unaskablesquashed}"
check_message 'a remote that cannot be asked, a squash-merged branch' \
  "git-remove-branch-directory: ${unaskablesquashed}: cannot ask remote origin which branches it has, so of its remote-tracking refs only its default branch, origin/main, counts as holding commits: "

# A refusal names only a stale remote-tracking ref that holds some of the
# commits that the removal would lose, not one that holds only the commits
# of a branch whose changes have landed.
stalelanded="$(make_clone stalelanded)"
echo "work to land" > "${stalelanded}/stalelanded.txt"
git -C "${stalelanded}" add stalelanded.txt
git -C "${stalelanded}" commit -q -m "Work to squash-merge"
git -C "${stalelanded}" push -q origin stalelanded
squash_merge "${stalelanded}"
git --git-dir="${remote}" branch -q -D stalelanded
git -C "${stalelanded}" checkout -q -b stalelanded-other origin/main
add_unpushed_commit "${stalelanded}"
run_command 'a stale ref of a landed branch' 1 "${stalelanded}"
check_present 'a stale ref of a landed branch' "${stalelanded}"
check_message 'a stale ref of a landed branch' \
  "refusing to remove ${stalelanded}: 1 commit(s) are on no remote-tracking ref or tag, nor on a branch whose changes have landed, and 1 more on such a branch; re-run with --force-unpushed"
check_no_message 'a stale ref of a landed branch' 'remote-tracking ref(s)'

# A waiver reports every commit that it deletes, including those whose
# changes have landed.
landedwaived="$(make_clone landedwaived)"
add_unpushed_commit "${landedwaived}"
echo "landed work" > "${landedwaived}/landed.txt"
git -C "${landedwaived}" add landed.txt
git -C "${landedwaived}" commit -q -m "Work to squash-merge"
squash_merge "${landedwaived}"
run_command 'a landed branch and an unpushed one' 1 "${landedwaived}"
check_present 'a landed branch and an unpushed one' "${landedwaived}"
check_message 'a landed branch and an unpushed one' \
  "refusing to remove ${landedwaived}: 1 commit(s) are on no remote-tracking ref or tag, nor on a branch whose changes have landed, and 1 more on such a branch; re-run with --force-unpushed"
run_command 'a landed branch and an unpushed one, waived' 0 --force-unpushed \
  "${landedwaived}"
check_gone 'a landed branch and an unpushed one, waived' "${landedwaived}"
check_line 'a landed branch and an unpushed one, waived' \
  "git-remove-branch-directory: ${landedwaived}: --force-unpushed: deleting 1 commit(s) that are on no remote-tracking ref or tag, nor on a branch whose changes have landed, and 1 more on such a branch"

# A waiver that overrides nothing says nothing, though the removal deletes
# commits, because all of them are on a branch whose changes have landed.
landedforced="$(make_clone landedforced)"
echo "landed work" > "${landedforced}/landedforced.txt"
git -C "${landedforced}" add landedforced.txt
git -C "${landedforced}" commit -q -m "Work to squash-merge"
squash_merge "${landedforced}"
run_command 'a landed branch, waived' 0 --force-unpushed "${landedforced}"
check_gone 'a landed branch, waived' "${landedforced}"
check_no_message 'a landed branch, waived' "--force-unpushed"

# A commit whose changes landed by way of another branch, so that merging its
# branch would conflict, is saved.
savedcommit="$(make_clone savedcommit)"
push_elsewhere savedcommit 'a commit that is saved'
git -C "${savedcommit}" fetch -q origin
echo 'a commit that is saved' >> "${savedcommit}/file.txt"
git -C "${savedcommit}" commit -q -a -m 'A commit that is saved'
run_command 'a saved commit' 0 "${savedcommit}"
check_gone 'a saved commit' "${savedcommit}"

# A commit whose changes a later commit replaces is saved if the later
# commit's changes are, as when a branch's final result lands by way of
# another branch.
overwritten="$(make_clone overwritten)"
push_elsewhere overwritten 'a final version'
git -C "${overwritten}" fetch -q origin
echo 'a first draft' >> "${overwritten}/file.txt"
git -C "${overwritten}" commit -q -a -m 'A first draft'
git -C "${overwritten}" show origin/overwritten-elsewhere:file.txt \
  > "${overwritten}/file.txt"
git -C "${overwritten}" commit -q -a -m 'A final version'
run_command 'a saved commit after one that it replaces' 0 "${overwritten}"
check_gone 'a saved commit after one that it replaces' "${overwritten}"

# A waiver reports the saved commits that it deletes, too.
partlysavedcommits="$(make_clone partlysavedcommits)"
push_elsewhere partlysavedcommits 'a commit that is saved'
git -C "${partlysavedcommits}" fetch -q origin
echo 'a commit that is saved' >> "${partlysavedcommits}/file.txt"
git -C "${partlysavedcommits}" commit -q -a -m 'A commit that is saved'
echo 'unsaved' > "${partlysavedcommits}/unsaved.txt"
git -C "${partlysavedcommits}" add unsaved.txt
git -C "${partlysavedcommits}" commit -q -m 'A commit that is not saved'
run_command 'a partly saved branch' 1 "${partlysavedcommits}"
check_message 'a partly saved branch' \
  "refusing to remove ${partlysavedcommits}: 1 commit(s) are on no remote-tracking ref or tag, and 1 more whose changes are saved; re-run with --force-unpushed"
run_command 'a partly saved branch, waived' 0 --force-unpushed \
  "${partlysavedcommits}"
check_message 'a partly saved branch, waived' \
  "--force-unpushed: deleting 1 commit(s) that are on no remote-tracking ref or tag, and 1 more whose changes are saved"

# A stash entry whose changes to tracked files are saved is saved, but the
# untracked files that it holds are not.
stashsaved="$(make_clone stashsaved)"
push_elsewhere stashsaved 'a stashed change'
git -C "${stashsaved}" fetch -q origin
echo 'a stashed change' >> "${stashsaved}/file.txt"
git -C "${stashsaved}" add file.txt
git -C "${stashsaved}" stash push -q
run_command 'a saved stash entry' 0 "${stashsaved}"
check_gone 'a saved stash entry' "${stashsaved}"
stashuntracked="$(make_clone stashuntracked)"
push_elsewhere stashuntracked 'another stashed change'
git -C "${stashuntracked}" fetch -q origin
echo 'another stashed change' >> "${stashuntracked}/file.txt"
git -C "${stashuntracked}" add file.txt
echo 'an untracked file' > "${stashuntracked}/untracked.txt"
git -C "${stashuntracked}" stash push -q --include-untracked
run_command 'a stash entry with untracked files' 1 "${stashuntracked}"
check_present 'a stash entry with untracked files' "${stashuntracked}"
check_message 'a stash entry with untracked files' \
  "refusing to remove ${stashuntracked}: 1 commit(s) are on no remote-tracking ref or tag"

# A commit that moves a submodule is not saved, even where the configuration
# says to ignore the submodule.  The submodule need not be checked out:  its
# empty directory stands for one that is not.
subignored="$(make_clone subignored)"
printf '[submodule "sub"]\n\tpath = sub\n\turl = %s\n\tignore = all\n' \
  "${remote}" > "${subignored}/.gitmodules"
mkdir "${subignored}/sub"
git -C "${subignored}" add .gitmodules
git -C "${subignored}" update-index --add \
  --cacheinfo "160000,$(git -C "${subignored}" rev-parse HEAD),sub"
git -C "${subignored}" commit -q -m 'Add a submodule'
git -C "${subignored}" push -q origin subignored
push_elsewhere subignored 'a change beside a submodule'
git -C "${subignored}" fetch -q origin
echo 'a change beside a submodule' >> "${subignored}/file.txt"
git -C "${subignored}" add file.txt
git -C "${subignored}" update-index \
  --cacheinfo "160000,$(git -C "${subignored}" rev-parse HEAD),sub"
git -C "${subignored}" commit -q -m 'Change a file and move a submodule'
run_command 'a commit that moves an ignored submodule' 1 "${subignored}"
check_present 'a commit that moves an ignored submodule' "${subignored}"
check_message 'a commit that moves an ignored submodule' \
  "refusing to remove ${subignored}: 1 commit(s) are on no remote-tracking ref or tag"

# A commit that restores contents that a remote-tracking ref's history holds,
# but that the commit it names does not, is not saved.
reverted="$(make_clone reverted)"
echo 'a change to revert to' >> "${reverted}/file.txt"
git -C "${reverted}" commit -q -a -m 'A change to revert to'
echo 'a change to revert' >> "${reverted}/file.txt"
git -C "${reverted}" commit -q -a -m 'A change to revert'
git -C "${reverted}" push -q origin reverted
git -C "${reverted}" revert --no-edit HEAD > /dev/null
run_command 'a commit that reverts' 1 "${reverted}"
check_present 'a commit that reverts' "${reverted}"
check_message 'a commit that reverts' \
  "refusing to remove ${reverted}: 1 commit(s) are on no remote-tracking ref or tag"

# A commit that adds a copy of a file is not saved by the original, and a
# commit that changes a file's mode alone is not saved by the file's contents.
copied="$(make_clone copied)"
cp "${copied}/file.txt" "${copied}/copy.txt"
git -C "${copied}" add copy.txt
git -C "${copied}" commit -q -m 'Copy a file'
chmod +x "${copied}/file.txt"
git -C "${copied}" commit -q -a -m 'Make a file executable'
run_command 'a commit that copies and one that changes a mode' 1 "${copied}"
check_present 'a commit that copies and one that changes a mode' "${copied}"
check_message 'a commit that copies and one that changes a mode' \
  "refusing to remove ${copied}: 2 commit(s) are on no remote-tracking ref or tag"

# A branch that changes no file has nothing to land, so merging it into the
# remote's default branch changes nothing, but its commits have not landed.
empty="$(make_clone empty)"
git -C "${empty}" commit -q --allow-empty -m 'Empty commit'
run_command 'an empty commit' 1 "${empty}"
check_present 'an empty commit' "${empty}"
check_message 'an empty commit' \
  "refusing to remove ${empty}: 1 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"
run_command 'an empty commit, waived' 0 --force-unpushed "${empty}"
check_gone 'an empty commit, waived' "${empty}"

###########################################################################
## Work that no branch names.
###########################################################################

# Stashing leaves the working tree clean, so the uncommitted-changes check
# sees nothing, and a stash entry is on no branch, so a check that asked only
# about `refs/heads` would see nothing either:  the clone would be removed and
# the only copy of the work would go with it.
stashed="$(make_clone stashed)"
echo "work in progress" >> "${stashed}/file.txt"
git -C "${stashed}" stash -q
run_command 'a stash entry' 1 "${stashed}"
check_present 'a stash entry' "${stashed}"
check_message 'a stash entry' \
  "are on no remote-tracking ref or tag; re-run with --force-unpushed"
run_command 'a stash entry waived' 0 --force-unpushed "${stashed}"
check_gone 'a stash entry waived' "${stashed}"

# A commit made on a detached HEAD is on no branch either.
detached="$(make_clone detached)"
git -C "${detached}" checkout -q --detach
echo "work on no branch" >> "${detached}/file.txt"
git -C "${detached}" commit -q -a -m "A commit on a detached HEAD"
run_command 'a commit on a detached HEAD' 1 "${detached}"
check_present 'a commit on a detached HEAD' "${detached}"
check_message 'a commit on a detached HEAD' \
  "are on no remote-tracking ref or tag; re-run with --force-unpushed"
run_command 'a commit on a detached HEAD, waived' 0 --force-unpushed \
  "${detached}"
check_gone 'a commit on a detached HEAD, waived' "${detached}"

###########################################################################
## Commits that only a tag names.
###########################################################################

# A tag that the remote holds names a commit that no branch's history
# contains, as an old release tag can.  A clone fetches such a tag into
# `refs/tags`, where git keeps no remote-tracking ref for it, so a check that
# did not count tags would count its commit as unpushed work and refuse a
# clone that holds nothing of the user's at all -- and no push could clear the
# refusal, since the commit is in the remote already.
#
# This needs a remote of its own.  Pushing the tag to ${remote} would put it
# in every later clone, where it names the history of `main` as well and so
# would answer for commits that the tests above and below want asked about.
tagremote="${work}/tagrepo.git"
git init -q --bare -b main "${tagremote}"
git clone -q "${tagremote}" "${work}/tagseed" 2> /dev/null
echo "first line" > "${work}/tagseed/file.txt"
git -C "${work}/tagseed" add file.txt
git -C "${work}/tagseed" commit -q -m "Initial commit"
git -C "${work}/tagseed" push -q -u origin main
git -C "${work}/tagseed" checkout -q --detach
echo "a line that only a tag names" >> "${work}/tagseed/file.txt"
git -C "${work}/tagseed" commit -q -a -m "A commit that only a tag names"
git -C "${work}/tagseed" tag fetched-tag
git -C "${work}/tagseed" push -q origin fetched-tag

tagged="${work}/tagrepo-branch-tagged"
git clone -q -b main "${tagremote}" "${tagged}"
# Guard the premise:  the clone really did fetch the tag, and the commit that
# the tag names really is on no remote-tracking ref of the clone.
if [ "$(git -C "${tagged}" rev-list --count --all --not --remotes)" -eq 0 ]; then
  fail 'a fetched tag: the clone has no commit outside its remote-tracking refs'
fi
run_command 'a fetched tag' 0 "${tagged}"
check_gone 'a fetched tag' "${tagged}"

# The cost of counting a tag:  a commit that a tag made here alone names is
# not caught.  Nothing local tells such a tag from a fetched one -- git
# records no remote for either -- so this is the same case as the one above,
# seen from the other side.  It loses little, because a commit is nearly
# always on a branch, HEAD, or the stash as well, and each of those still
# counts; the commit below is on none of them only because HEAD was moved off
# it deliberately.
localtag="$(make_clone localtag)"
git -C "${localtag}" checkout -q --detach
echo "work that only a local tag names" >> "${localtag}/file.txt"
git -C "${localtag}" commit -q -a -m "A commit that only a local tag names"
git -C "${localtag}" tag a-local-tag HEAD
git -C "${localtag}" checkout -q localtag
run_command 'a tag made locally' 0 "${localtag}"
check_gone 'a tag made locally' "${localtag}"

###########################################################################
## A check that cannot run.
###########################################################################

# `git status` fails on a corrupt index, and its empty output then says
# nothing about the working tree.  Reading that as "no modified files" would
# delete the modified file that it could not report.
corrupt="$(make_clone corrupt)"
echo "an uncommitted change" >> "${corrupt}/file.txt"
echo "not an index" > "${corrupt}/.git/index"
run_command 'a corrupt index' 1 "${corrupt}"
check_present 'a corrupt index' "${corrupt}"
check_message 'a corrupt index' \
  "cannot tell whether it holds uncommitted changes"

# Not even `--force` waives it:  each force flag waives a loss that this
# command has measured and named, and this one it could not measure.
run_command 'a corrupt index, with --force' 1 --force "${corrupt}"
check_present 'a corrupt index, with --force' "${corrupt}"

# When no flag waives one of the reasons, the refusal suggests no flag, not
# even one that waives another of the reasons, because the removal would be
# refused again.
corruptunpushed="${work}/myrepo-branch-corruptunpushed"
git clone -q -b main "${remote}" "${corruptunpushed}"
add_unpushed_commit "${corruptunpushed}"
echo "not an index" > "${corruptunpushed}/.git/index"
run_command 'a corrupt index and an unpushed commit' 1 "${corruptunpushed}"
check_present 'a corrupt index and an unpushed commit' "${corruptunpushed}"
check_message 'a corrupt index and an unpushed commit' \
  "refusing to remove ${corruptunpushed}: cannot tell whether it holds uncommitted changes to tracked files; 1 commit(s) are on no remote-tracking ref or tag"
check_no_message 'a corrupt index and an unpushed commit' "re-run with"

# For a directory within a working tree this is the only check there is, so
# failing open there removed tracked files with nothing asked at all.
mkdir -p "${corrupt}/subdir"
run_command 'a corrupt index, within a working tree' 1 --force \
  "${corrupt}/subdir"
check_present 'a corrupt index, within a working tree' "${corrupt}/subdir"
check_message 'a corrupt index, within a working tree' \
  "cannot tell whether it holds uncommitted changes"

###########################################################################
## The refusals that cannot be waived.
###########################################################################

# The current directory, and an ancestor of it.
mkdir -p "${work}/cwd/below"
if out="$( (CDPATH='' cd -- "${work}/cwd/below" && "${COMMAND}" --force .) 2>&1)"; then
  fail 'the current directory was removed'
fi
check_present 'the current directory' "${work}/cwd/below"
check_message 'the current directory' "current directory or an ancestor"
if out="$( (CDPATH='' cd -- "${work}/cwd/below" \
  && "${COMMAND}" --force "${work}/cwd") 2>&1)"; then
  fail 'an ancestor of the current directory was removed'
fi
check_present 'an ancestor of the current directory' "${work}/cwd"
check_message 'an ancestor of the current directory' \
  "current directory or an ancestor"

# A working tree that hosts a linked worktree, whose repository the worktree
# depends on.
host="$(make_clone host)"
git -C "${host}" worktree add -q "${work}/myrepo-branch-linked" -b linked
run_command 'a working tree that hosts a worktree' 1 --force "${host}"
check_present 'a working tree that hosts a worktree' "${host}"
check_message 'a working tree that hosts a worktree' \
  "holds the repository of 1 linked worktree(s)"

# A registration whose directory is gone is not a linked worktree that
# removing this directory would break:  nothing depends on the repository any
# longer, and `git worktree prune` would drop the registration.  Counting it
# refused a directory that `git-orphaned-branches` lists, with a refusal that
# no flag can waive.
stale="$(make_clone stale)"
git -C "${stale}" worktree add -q "${work}/myrepo-branch-stale-linked" \
  -b stale-linked
rm -rf "${work}/myrepo-branch-stale-linked"
run_command 'a stale worktree registration' 0 "${stale}"
check_gone 'a stale worktree registration' "${stale}"

# A locked registration whose directory is missing, such as one on removable
# media that is not mounted, still depends on the repository.
lockedstale="$(make_clone lockedstale)"
git -C "${lockedstale}" worktree add -q "${work}/myrepo-branch-lockedstale-linked" \
  -b lockedstale-linked
git -C "${lockedstale}" worktree lock --reason 'removable media' \
  "${work}/myrepo-branch-lockedstale-linked"
rm -rf "${work}/myrepo-branch-lockedstale-linked"
run_command 'a locked worktree registration whose directory is missing' 1 \
  --force "${lockedstale}"
check_present 'a locked worktree registration whose directory is missing' \
  "${lockedstale}"
check_message 'a locked worktree registration whose directory is missing' \
  "holds the repository of 1 linked worktree(s)"

# A submodule's working tree, whose `.git` is a file as well, is not a
# linked worktree, and is refused and left intact.
mkdir -p "${work}/submodule"
make_submodule_superproject "${work}/submodule"
submodule_before="$(working_tree_state "${work}/submodule/super-branch-main/sub")"
run_command "a submodule's working tree" 1 --force \
  "${work}/submodule/super-branch-main/sub"
check_present "a submodule's working tree" \
  "${work}/submodule/super-branch-main/sub"
check_message "a submodule's working tree" "it is a submodule's working tree"
if [ "$(working_tree_state "${work}/submodule/super-branch-main/sub")" \
  != "${submodule_before}" ]; then
  fail "a submodule's working tree: its HEAD or index changed"
fi

###########################################################################
## Linked worktrees.
###########################################################################

## Usage: mark_created BRANCH
## Marks BRANCH in ${wthost}'s repository as `add_worktree` marks a branch that
## it creates, so that `git-remove-branch-directory` deletes it.
mark_created() {
  git -C "${wthost}" config "branch.$1.createdForBranchDirectory" true
}

## Usage: check_unregistered DESCRIPTION HOST DIRECTORY BRANCH
## Checks that the repository of the working tree HOST registers no worktree
## at DIRECTORY, keeps no administrative directory for it, and has no branch
## BRANCH and no configuration for it, and that HOST itself is intact.
## DIRECTORY is where the worktree was added.
check_unregistered() {
  if git -C "$2" worktree list --porcelain | grep -q -x -F "worktree $3"; then
    fail "$1: $3 is still registered"
  fi
  # The administrative directory is named after the directory that the
  # worktree was added at.
  if [ -e "$(git -C "$2" rev-parse --path-format=absolute \
    --git-common-dir)/worktrees/$(basename -- "$3")" ]; then
    fail "$1: an administrative directory is left in $2"
  fi
  if git -C "$2" rev-parse --verify --quiet "refs/heads/$4" > /dev/null; then
    fail "$1: the branch $4 is left in $2"
  fi
  # A new branch of the same name would inherit this configuration, such as
  # an upstream that was deleted in its remote.
  if git -C "$2" config --get-regexp "^branch\\.$4\\." > /dev/null; then
    fail "$1: the configuration of the branch $4 is left in $2"
  fi
  if ! git -C "$2" status > /dev/null 2>&1; then
    fail "$1: $2 is no longer a working tree"
  fi
}

# A linked worktree is removed, along with its registration and its branch,
# and the branch name can then be used again.  Its HEAD is where the remote
# has it, so nothing is lost.  It holds modified and untracked build output,
# which `git worktree remove` would refuse without git's own `--force`.
wthost="$(make_clone wthost)"
git -C "${wthost}" worktree add -q -b wtgone "${work}/myrepo-branch-wtgone"
mark_created wtgone
git -C "${wthost}" config branch.wtgone.remote origin
git -C "${wthost}" config branch.wtgone.merge refs/heads/wtgone
echo 'build output' > "${work}/myrepo-branch-wtgone/output.o"
run_command 'a linked worktree' 0 "${work}/myrepo-branch-wtgone"
check_gone 'a linked worktree' "${work}/myrepo-branch-wtgone"
check_unregistered 'a linked worktree' "${wthost}" \
  "${work}/myrepo-branch-wtgone" wtgone
if ! (cd "${wthost}" && "${COMMANDS_DIR}/git-new-branch" wtgone > /dev/null 2>&1); then
  fail "git-new-branch could not reuse the name of a removed worktree's branch"
fi

# The unpushed check of a linked worktree asks about its own branch alone.
# It refuses for an unpushed commit on that branch, and not for one on another
# branch of the repository, which the removal does not touch.
git -C "${wthost}" worktree add -q -b wtmine "${work}/myrepo-branch-wtmine"
mark_created wtmine
echo 'mine' > "${work}/myrepo-branch-wtmine/mine.txt"
git -C "${work}/myrepo-branch-wtmine" add mine.txt
git -C "${work}/myrepo-branch-wtmine" commit -q -m 'An unpushed commit on wtmine'
git -C "${wthost}" worktree add -q -b wtother "${work}/myrepo-branch-wtother"
mark_created wtother
add_unpushed_commit "${wthost}"
run_command 'a linked worktree with an unpushed commit' 1 \
  "${work}/myrepo-branch-wtmine"
check_present 'a linked worktree with an unpushed commit' \
  "${work}/myrepo-branch-wtmine"
check_message 'a linked worktree with an unpushed commit' \
  "1 commit(s) are on no other branch, remote-tracking ref, or tag; re-run with --force-unpushed"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtmine > /dev/null; then
  fail "a linked worktree with an unpushed commit: its branch was deleted"
fi
run_command "another branch's unpushed commit" 0 "${work}/myrepo-branch-wtother"
check_gone "another branch's unpushed commit" "${work}/myrepo-branch-wtother"
run_command 'a linked worktree with an unpushed commit, waived' 0 \
  --force-unpushed "${work}/myrepo-branch-wtmine"
check_gone 'a linked worktree with an unpushed commit, waived' \
  "${work}/myrepo-branch-wtmine"
check_line 'a linked worktree with an unpushed commit, waived' \
  "git-remove-branch-directory: ${work}/myrepo-branch-wtmine: --force-unpushed: deleting 1 commit(s) that are on no other branch, remote-tracking ref, or tag; until \`git gc\` runs, \`git fsck --lost-found\` can recover them"
if git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtmine > /dev/null; then
  fail "a linked worktree with an unpushed commit, waived: its branch is left"
fi

# A linked worktree whose branch was squash-merged holds nothing to lose,
# though no remote holds its commits, even after the remote's default branch
# is merged into it.
git -C "${wthost}" worktree add -q -b wtsquashed "${work}/myrepo-branch-wtsquashed"
mark_created wtsquashed
echo 'squashed' > "${work}/myrepo-branch-wtsquashed/wtsquashed.txt"
git -C "${work}/myrepo-branch-wtsquashed" add wtsquashed.txt
git -C "${work}/myrepo-branch-wtsquashed" commit -q -m 'Work to squash-merge'
squash_merge "${work}/myrepo-branch-wtsquashed"
git -C "${work}/myrepo-branch-wtsquashed" merge -q --no-edit origin/main
run_command 'a linked worktree whose branch was squash-merged' 0 \
  "${work}/myrepo-branch-wtsquashed"
check_no_message 'a linked worktree whose branch was squash-merged' \
  "commit(s)"
check_unregistered 'a linked worktree whose branch was squash-merged' \
  "${wthost}" "${work}/myrepo-branch-wtsquashed" wtsquashed

# Uncommitted changes in a linked worktree are refused, as in a clone.
git -C "${wthost}" worktree add -q -b wtdirty "${work}/myrepo-branch-wtdirty"
mark_created wtdirty
echo 'modified' >> "${work}/myrepo-branch-wtdirty/file.txt"
run_command 'a linked worktree with uncommitted changes' 1 \
  "${work}/myrepo-branch-wtdirty"
check_present 'a linked worktree with uncommitted changes' \
  "${work}/myrepo-branch-wtdirty"
check_message 'a linked worktree with uncommitted changes' "--force-uncommitted"
run_command 'a linked worktree with uncommitted changes, waived' 0 \
  --force-uncommitted "${work}/myrepo-branch-wtdirty"
check_gone 'a linked worktree with uncommitted changes, waived' \
  "${work}/myrepo-branch-wtdirty"

# Uncommitted changes in a linked worktree that another local branch holds,
# though no remote does, are saved.
git -C "${wthost}" worktree add -q -b wtsaved "${work}/myrepo-branch-wtsaved"
mark_created wtsaved
echo 'saved on a branch' >> "${work}/myrepo-branch-wtsaved/file.txt"
git -C "${work}/myrepo-branch-wtsaved" commit -q -a -m 'Saved on a branch'
git -C "${work}/myrepo-branch-wtsaved" branch wtsaved-copy
git -C "${work}/myrepo-branch-wtsaved" reset -q --soft HEAD~1
run_command 'a linked worktree with saved uncommitted changes' 0 \
  "${work}/myrepo-branch-wtsaved"
check_unregistered 'a linked worktree with saved uncommitted changes' \
  "${wthost}" "${work}/myrepo-branch-wtsaved" wtsaved

# A locked linked worktree is refused, even with `--force`, and its lock
# reason is reported.  `git worktree remove --force` refuses it too, and the
# fallback must not then remove it anyway.
git -C "${wthost}" worktree add -q -b wtlocked "${work}/myrepo-branch-wtlocked"
mark_created wtlocked
git -C "${wthost}" worktree lock --reason 'on a USB drive' \
  "${work}/myrepo-branch-wtlocked"
run_command 'a locked linked worktree' 1 --force "${work}/myrepo-branch-wtlocked"
check_present 'a locked linked worktree' "${work}/myrepo-branch-wtlocked"
check_message 'a locked linked worktree' "it is locked (on a USB drive)"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtlocked > /dev/null; then
  fail "a locked linked worktree: its branch was deleted"
fi
git -C "${wthost}" worktree unlock "${work}/myrepo-branch-wtlocked"
run_command 'an unlocked linked worktree' 0 "${work}/myrepo-branch-wtlocked"
check_unregistered 'an unlocked linked worktree' "${wthost}" \
  "${work}/myrepo-branch-wtlocked" wtlocked

# A linked worktree that `git worktree remove` cannot remove entirely, as when
# a container running as root created a `.venv` in it.  Git deletes the
# administrative directory anyway, and what remains is moved, as for a
# directory that is no repository above.
if [ "$(id -u)" -ne 0 ]; then
  wtundeletable="${work}/myrepo-branch-wtundeletable"
  git -C "${wthost}" worktree add -q -b wtundeletable "${wtundeletable}"
  mark_created wtundeletable
  mkdir -p "${wtundeletable}/.venv/bin"
  touch "${wtundeletable}/.venv/bin/python"
  chmod 555 "${wtundeletable}/.venv/bin"
  saved_home="${HOME}"
  HOME="${work}/home"
  export HOME
  run_command 'a linked worktree that git cannot remove entirely' 0 "${wtundeletable}"
  HOME="${saved_home}"
  check_gone 'a linked worktree that git cannot remove entirely' "${wtundeletable}"
  check_unregistered 'a linked worktree that git cannot remove entirely' \
    "${wthost}" "${wtundeletable}" wtundeletable
  case "${out}" in
    *"so moved what remains to /tmp/"* | *"so moved what remains to ${work}/home/tmp/DELETEME/"*)
      moved="${out##*so moved what remains to }"
      if [ ! -e "${moved}/myrepo-branch-wtundeletable/.venv/bin/python" ]; then
        fail "a linked worktree that git cannot remove entirely: not in ${moved}: ${out}"
      fi
      case "${out}" in
        *'Permission denied'*)
          fail "a linked worktree that git cannot remove entirely: printed the messages of git or rm: ${out}"
          ;;
      esac
      chmod -R u+w "${moved}"
      rm -rf -- "${moved}"
      ;;
    *)
      fail "a linked worktree that git cannot remove entirely: did not say that it moved it to /tmp or ~/tmp/DELETEME: ${out}"
      chmod -R u+w "${wtundeletable}"
      ;;
  esac

  # A linked worktree that git unregisters but that neither git nor the
  # fallback can remove or move, because its parent directory is not
  # writable.  What remains is no longer a worktree, so a later run would not
  # know about the branch; it is deleted now.
  wtparent="${work}/read-only-parent"
  wtstuck="${wtparent}/myrepo-branch-wtstuck"
  mkdir -p "${wtparent}"
  git -C "${wthost}" worktree add -q -b wtstuck "${wtstuck}"
  mark_created wtstuck
  chmod 555 "${wtparent}"
  saved_home="${HOME}"
  HOME="${work}/home"
  export HOME
  run_command 'a linked worktree that cannot be removed or moved' 1 "${wtstuck}"
  HOME="${saved_home}"
  chmod 755 "${wtparent}"
  check_present 'a linked worktree that cannot be removed or moved' "${wtstuck}"
  check_unregistered 'a linked worktree that cannot be removed or moved' \
    "${wthost}" "${wtstuck}" wtstuck
  check_message 'a linked worktree that cannot be removed or moved' \
    "git has already unregistered ${wtstuck}, so what remains is an ordinary directory"
  run_command 'what remains of a linked worktree' 0 "${wtstuck}"
  check_gone 'what remains of a linked worktree' "${wtstuck}"
fi

# A linked worktree that was moved with `mv`, and not repaired, is no longer
# where its registration says.  `git worktree remove` cannot remove it, so the
# directory and its own administrative directory are removed instead.
git -C "${wthost}" worktree add -q -b wtmoved "${work}/myrepo-branch-wtmoved"
mark_created wtmoved
mv "${work}/myrepo-branch-wtmoved" "${work}/myrepo-branch-wtmoved-elsewhere"
run_command 'a moved linked worktree' 0 "${work}/myrepo-branch-wtmoved-elsewhere"
check_gone 'a moved linked worktree' "${work}/myrepo-branch-wtmoved-elsewhere"
check_unregistered 'a moved linked worktree' "${wthost}" \
  "${work}/myrepo-branch-wtmoved" wtmoved

# A linked worktree that holds a submodule, whose repository lies in the
# worktree's administrative directory.  Git refuses to remove such a
# worktree, so the removal falls back to `rm -rf`, which takes the
# submodule's repository too; a commit that only the submodule holds is
# therefore refused, and the refusal is waived by --force-unpushed.
wtsub="${work}/myrepo-branch-wtsub"
git -C "${wthost}" worktree add -q -b wtsub "${wtsub}"
mark_created wtsub
git -C "${wtsub}" -c protocol.file.allow=always submodule add -q "${remote}" sub
git -C "${wtsub}" commit -q -m 'Add a submodule'
git -C "${wtsub}" push -q origin wtsub
add_unpushed_commit "${wtsub}/sub"
run_command 'a submodule with an unpushed commit' 1 "${wtsub}"
check_present 'a submodule with an unpushed commit' "${wtsub}"
check_message 'a submodule with an unpushed commit' \
  "1 commit(s) in submodule(s) sub are on no remote-tracking ref or tag"
run_command 'a submodule with an unpushed commit, forced' 0 \
  --force-unpushed "${wtsub}"
check_gone 'a submodule with an unpushed commit, forced' "${wtsub}"
check_unregistered 'a submodule with an unpushed commit, forced' "${wthost}" \
  "${wtsub}" wtsub

# A submodule that holds nothing at risk does not prevent the removal.
wtsubclean="${work}/myrepo-branch-wtsubclean"
git -C "${wthost}" worktree add -q -b wtsubclean "${wtsubclean}"
mark_created wtsubclean
git -C "${wtsubclean}" -c protocol.file.allow=always submodule add -q \
  "${remote}" sub
git -C "${wtsubclean}" commit -q -m 'Add a submodule'
git -C "${wtsubclean}" push -q origin wtsubclean
run_command 'a submodule with nothing at risk' 0 "${wtsubclean}"
check_gone 'a submodule with nothing at risk' "${wtsubclean}"
check_unregistered 'a submodule with nothing at risk' "${wthost}" \
  "${wtsubclean}" wtsubclean

# A copy of a linked worktree, made with `cp -Rp`, has a `.git` that names the
# original's administrative directory.  Removing that administrative
# directory and the branch would break the original, so the copy is refused,
# and the original keeps working.
git -C "${wthost}" worktree add -q -b wtoriginal "${work}/myrepo-branch-wtoriginal"
mark_created wtoriginal
cp -Rp "${work}/myrepo-branch-wtoriginal" "${work}/myrepo-branch-wtcopy"
run_command 'a copy of a linked worktree' 1 --force "${work}/myrepo-branch-wtcopy"
check_present 'a copy of a linked worktree' "${work}/myrepo-branch-wtcopy"
check_message 'a copy of a linked worktree' "is a copy of that worktree"
if [ "$(git -C "${work}/myrepo-branch-wtoriginal" symbolic-ref HEAD 2> /dev/null)" \
  != 'refs/heads/wtoriginal' ]; then
  fail "a copy of a linked worktree: the original no longer works"
fi

# A linked worktree that contains another worktree, as a tool that adds
# worktrees in `.claude/worktrees` makes, is refused, even with --force, so
# that the nested one is not destroyed unchecked.  Once that is removed by
# its own name, the outer one can be removed.
git -C "${wthost}" worktree add -q -b wtouter "${work}/myrepo-branch-wtouter"
mark_created wtouter
git -C "${wthost}" worktree add -q -b wtinner \
  "${work}/myrepo-branch-wtouter/.claude/worktrees/inner"
mark_created wtinner
run_command 'a linked worktree that contains a worktree' 1 --force \
  "${work}/myrepo-branch-wtouter"
check_present 'a linked worktree that contains a worktree' \
  "${work}/myrepo-branch-wtouter/.claude/worktrees/inner"
check_message 'a linked worktree that contains a worktree' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtouter/.claude/worktrees/inner"
run_command 'a nested worktree' 0 \
  "${work}/myrepo-branch-wtouter/.claude/worktrees/inner"
run_command 'a linked worktree whose nested worktree is gone' 0 \
  "${work}/myrepo-branch-wtouter"
check_gone 'a linked worktree whose nested worktree is gone' \
  "${work}/myrepo-branch-wtouter"

# A linked worktree whose directory is missing, whose branch holds an unpushed
# commit, and whose submodule's repository git cannot read gets one refusal.
# No flag waives the reason that concerns the submodule, so the refusal
# suggests none.
wtmissing="${work}/myrepo-branch-wtmissing"
git -C "${wthost}" worktree add -q -b wtmissing "${wtmissing}"
mark_created wtmissing
git -C "${wtmissing}" commit -q --allow-empty -m "An unpushed commit"
wtmissing_module="$(git -C "${wtmissing}" rev-parse --path-format=absolute \
  --git-dir)/modules/sub"
mkdir -p "${wtmissing_module}/objects"
echo "not a HEAD" > "${wtmissing_module}/HEAD"
rm -rf "${wtmissing}"
run_command 'a missing worktree with an unreadable submodule repository' 1 \
  --repository "${wthost}" "${wtmissing}"
check_line 'a missing worktree with an unreadable submodule repository' \
  "git-remove-branch-directory: refusing to remove ${wtmissing}: 1 commit(s) are on no other branch, remote-tracking ref, or tag; cannot tell whether its submodules hold commits that no other ref holds"

# A linked worktree that contains worktrees in an ignored build directory, as
# a build that checks out other commits makes:  each nested worktree with a
# detached HEAD on a commit that a branch holds is removed, and then the outer
# one.  A nested worktree with an untracked file that its working tree does
# not ignore, or with a commit that nothing else holds, is not removed, and
# neither is the outer one.  A refusal removes no build worktree, not even
# one that could go.  A nested worktree on a branch is not build output, even
# in an ignored directory such as `.claude/worktrees`.
git -C "${wthost}" worktree add -q -b wtbuild "${work}/myrepo-branch-wtbuild"
mark_created wtbuild
echo 'build/' > "${work}/myrepo-branch-wtbuild/.gitignore"
git -C "${wthost}" worktree add -q --detach "${work}/myrepo-branch-wtbuild/build/jdk1" wtbuild
git -C "${wthost}" worktree add -q --detach "${work}/myrepo-branch-wtbuild/build/jdk2" wtbuild
echo 'scratch' > "${work}/myrepo-branch-wtbuild/build/jdk2/notes.txt"
run_command 'a build worktree with an untracked file' 1 "${work}/myrepo-branch-wtbuild"
check_present 'a build worktree with an untracked file' "${work}/myrepo-branch-wtbuild/build/jdk2/notes.txt"
check_present 'a build worktree with an untracked file' "${work}/myrepo-branch-wtbuild/build/jdk1"
check_message 'a build worktree with an untracked file' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtbuild/build/jdk2"
rm -f "${work}/myrepo-branch-wtbuild/build/jdk2/notes.txt"
git -C "${work}/myrepo-branch-wtbuild/build/jdk2" commit -q --allow-empty -m 'Unheld commit'
run_command 'a build worktree with an unheld commit' 1 "${work}/myrepo-branch-wtbuild"
check_present 'a build worktree with an unheld commit' "${work}/myrepo-branch-wtbuild/build/jdk2"
run_command 'a build worktree with an unheld commit, with --force' 1 --force \
  "${work}/myrepo-branch-wtbuild"
check_present 'a build worktree with an unheld commit, with --force' \
  "${work}/myrepo-branch-wtbuild/build/jdk2"
check_message 'a build worktree with an unheld commit, with --force' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtbuild/build/jdk2"
git -C "${work}/myrepo-branch-wtbuild/build/jdk2" checkout -q --detach wtbuild
echo 'uncommitted' >> "${work}/myrepo-branch-wtbuild/file.txt"
run_command 'build worktrees in a dirty linked worktree' 1 "${work}/myrepo-branch-wtbuild"
check_present 'build worktrees in a dirty linked worktree' "${work}/myrepo-branch-wtbuild/build/jdk1"
check_present 'build worktrees in a dirty linked worktree' "${work}/myrepo-branch-wtbuild/build/jdk2"
check_message 'build worktrees in a dirty linked worktree' 'have uncommitted changes'
git -C "${work}/myrepo-branch-wtbuild" checkout -q -- file.txt
echo '.claude/' >> "${work}/myrepo-branch-wtbuild/.gitignore"
git -C "${wthost}" worktree add -q -b wtagent \
  "${work}/myrepo-branch-wtbuild/.claude/worktrees/agent" wtbuild
mark_created wtagent
run_command 'an ignored nested worktree on a branch' 1 "${work}/myrepo-branch-wtbuild"
check_present 'an ignored nested worktree on a branch' \
  "${work}/myrepo-branch-wtbuild/.claude/worktrees/agent"
check_present 'an ignored nested worktree on a branch' "${work}/myrepo-branch-wtbuild/build/jdk1"
check_message 'an ignored nested worktree on a branch' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtbuild/.claude/worktrees/agent"
run_command 'an ignored nested worktree on a branch, by name' 0 \
  "${work}/myrepo-branch-wtbuild/.claude/worktrees/agent"
# A `--force` flag waives no check of a build worktree, so a build worktree
# that contains a clone with an unpushed commit is not build output, and a
# refusal removes no other build worktree.
printf 'deps/\n.gitignore\n' > "${work}/myrepo-branch-wtbuild/build/jdk2/.gitignore"
wtbuild_inner="$(make_nested_clone "${work}/myrepo-branch-wtbuild/build/jdk2")"
add_unpushed_commit "${wtbuild_inner}"
run_command 'a build worktree that contains a clone, with --force-unpushed' 1 \
  --force-unpushed "${work}/myrepo-branch-wtbuild"
check_present 'a build worktree that contains a clone, with --force-unpushed' \
  "${work}/myrepo-branch-wtbuild/build/jdk1"
check_present 'a build worktree that contains a clone, with --force-unpushed' \
  "${wtbuild_inner}"
check_message 'a build worktree that contains a clone, with --force-unpushed' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtbuild/build/jdk2"
rm -rf "${work}/myrepo-branch-wtbuild/build/jdk2/deps" \
  "${work}/myrepo-branch-wtbuild/build/jdk2/.gitignore"
# A build worktree in which an operation is in progress, such as a bisection,
# is somebody's work, though its HEAD is detached and its working tree clean.
git -C "${work}/myrepo-branch-wtbuild/build/jdk2" bisect start > /dev/null
run_command 'a build worktree in which a bisection is in progress' 1 \
  "${work}/myrepo-branch-wtbuild"
check_present 'a build worktree in which a bisection is in progress' \
  "${work}/myrepo-branch-wtbuild/build/jdk1"
check_message 'a build worktree in which a bisection is in progress' \
  "it contains the worktree(s) ${work}/myrepo-branch-wtbuild/build/jdk2"
git -C "${work}/myrepo-branch-wtbuild/build/jdk2" bisect reset > /dev/null 2>&1
# A build worktree nested in another build worktree goes with it.
printf 'build/\n.gitignore\n' > "${work}/myrepo-branch-wtbuild/build/jdk1/.gitignore"
git -C "${wthost}" worktree add -q --detach \
  "${work}/myrepo-branch-wtbuild/build/jdk1/build/inner" wtbuild
run_command 'a linked worktree that contains build worktrees' 0 "${work}/myrepo-branch-wtbuild"
check_gone 'a linked worktree that contains build worktrees' "${work}/myrepo-branch-wtbuild"
if git -C "${wthost}" worktree list --porcelain | grep -q -F "${work}/myrepo-branch-wtbuild/build/"; then
  fail "a linked worktree that contains build worktrees: a build worktree is still registered"
fi

# A clone nested in a branch directory, such as one in an ignored directory,
# is an untracked directory to the checks of the outer directory's own
# repository.  Each nested clone is checked as if it were named, so removing
# the outer directory is refused while a nested clone holds a commit that no
# other ref holds, and `--force-unpushed` waives that refusal.

git -C "${work}/seed" push -q origin main:refs/heads/nestedclone
nestedclone="$(make_clone nestedclone)"
nestedclone_inner="$(make_nested_clone "${nestedclone}")"
add_unpushed_commit "${nestedclone_inner}"
run_command 'a clone that contains a clone with an unpushed commit' 1 \
  "${nestedclone}"
check_present 'a clone that contains a clone with an unpushed commit' \
  "${nestedclone_inner}"
check_message 'a clone that contains a clone with an unpushed commit' \
  "refusing to remove ${nestedclone_inner}: 1 commit(s)"
check_message 'a clone that contains a clone with an unpushed commit' \
  "refusing to remove ${nestedclone}: it contains the repository ${nestedclone_inner}, which the check above refuses to remove"
run_command 'a clone that contains a clone, with --force-unpushed' 0 \
  --force-unpushed "${nestedclone}"
check_gone 'a clone that contains a clone, with --force-unpushed' \
  "${nestedclone}"
check_message 'a clone that contains a clone, with --force-unpushed' \
  "${nestedclone_inner}: --force-unpushed"

# The refusal that concerns the outer directory's own repository, whose flags
# do not waive the refusal of the nested clone, comes before the latter.
nestedboth="${work}/myrepo-branch-nestedboth"
git clone -q -b main "${remote}" "${nestedboth}"
nestedboth_inner="$(make_nested_clone "${nestedboth}")"
add_unpushed_commit "${nestedboth_inner}"
echo "an uncommitted change" >> "${nestedboth}/file.txt"
run_command 'a clone with changes that contains a clone' 1 "${nestedboth}"
check_present 'a clone with changes that contains a clone' "${nestedboth_inner}"
check_line 'a clone with changes that contains a clone' \
  "git-remove-branch-directory: refusing to remove ${nestedboth}: 1 tracked file(s) have uncommitted changes; re-run with --force-uncommitted"
check_last_line 'a clone with changes that contains a clone' \
  "git-remove-branch-directory: refusing to remove ${nestedboth}: it contains the repository ${nestedboth_inner}, which the check above refuses to remove"

# A nested clone that holds no work of its own does not stop the removal.
git -C "${work}/seed" push -q origin main:refs/heads/nestedpushed
nestedpushed="$(make_clone nestedpushed)"
make_nested_clone "${nestedpushed}" > /dev/null
run_command 'a clone that contains a clone with no unpushed work' 0 \
  "${nestedpushed}"
check_gone 'a clone that contains a clone with no unpushed work' \
  "${nestedpushed}"

# The same holds for a linked worktree, and for a directory that is no
# repository at all.
git -C "${wthost}" worktree add -q -b wtnestedclone "${work}/myrepo-branch-wtnestedclone"
mark_created wtnestedclone
wtnestedclone_inner="$(make_nested_clone "${work}/myrepo-branch-wtnestedclone")"
add_unpushed_commit "${wtnestedclone_inner}"
run_command 'a linked worktree that contains a clone with an unpushed commit' 1 \
  "${work}/myrepo-branch-wtnestedclone"
check_present 'a linked worktree that contains a clone with an unpushed commit' \
  "${wtnestedclone_inner}"
check_message 'a linked worktree that contains a clone with an unpushed commit' \
  "it contains the repository ${wtnestedclone_inner}"

mkdir "${work}/plain-nestedclone"
plain_inner="$(make_nested_clone "${work}/plain-nestedclone")"
add_unpushed_commit "${plain_inner}"
run_command 'a plain directory that contains a clone with an unpushed commit' 1 \
  "${work}/plain-nestedclone"
check_present 'a plain directory that contains a clone with an unpushed commit' \
  "${plain_inner}"
check_message 'a plain directory that contains a clone with an unpushed commit' \
  "it contains the repository ${plain_inner}"

# A clone nested two levels deep is found too.
mkdir "${work}/plain-deep"
plain_deep_middle="$(make_nested_clone "${work}/plain-deep")"
plain_deep_inner="$(make_nested_clone "${plain_deep_middle}")"
add_unpushed_commit "${plain_deep_inner}"
run_command 'a clone within a clone within a plain directory' 1 \
  "${work}/plain-deep"
check_present 'a clone within a clone within a plain directory' \
  "${plain_deep_inner}"
check_message 'a clone within a clone within a plain directory' \
  "it contains the repository ${plain_deep_inner}"

# A worktree of another repository, nested in a directory, would leave its
# registration and its branch behind, so it must be removed by its own name
# first, even with --force.
mkdir "${work}/plain-nestedworktree"
git clone -q -b main "${remote}" "${work}/otherhost"
git -C "${work}/otherhost" worktree add -q -b otherwt \
  "${work}/plain-nestedworktree/otherwt"
run_command 'a directory that contains a worktree of another repository' 1 \
  --force "${work}/plain-nestedworktree"
check_present 'a directory that contains a worktree of another repository' \
  "${work}/plain-nestedworktree/otherwt"
check_message 'a directory that contains a worktree of another repository' \
  "it contains the worktree ${work}/plain-nestedworktree/otherwt, which must be removed first"

# A submodule's working tree in a directory within its superproject goes
# with the directory, but the submodule's repository, in the superproject's
# `.git/modules`, survives.  So only the submodule's uncommitted changes, which
# the superproject's `git status` reports, stop the removal.
git -C "${work}/seed" push -q origin main:refs/heads/nestedsub
nestedsub="$(make_clone nestedsub)"
git -C "${nestedsub}" -c protocol.file.allow=always submodule add -q \
  "${remote}" vendor/lib
git -C "${nestedsub}" commit -q -m 'Add a submodule'
echo 'uncommitted' >> "${nestedsub}/vendor/lib/file.txt"
run_command 'a directory within a clone that contains a modified submodule' 1 \
  "${nestedsub}/vendor"
check_present 'a directory within a clone that contains a modified submodule' \
  "${nestedsub}/vendor/lib"
check_message 'a directory within a clone that contains a modified submodule' \
  "refusing to remove ${nestedsub}/vendor: 1 tracked file(s) have uncommitted changes"
git -C "${nestedsub}/vendor/lib" checkout -q -- file.txt
run_command 'a directory within a clone that contains a submodule' 0 \
  "${nestedsub}/vendor"
check_gone 'a directory within a clone that contains a submodule' \
  "${nestedsub}/vendor"
check_no_message 'a directory within a clone that contains a submodule' \
  "submodule's working tree"

# A nested repository that has no remote, such as one that a test suite
# creates in build output, is a throwaway and does not stop the removal.
git init -q -b main "${work}/plain-noremote/build/tmp/repo"
git -C "${work}/plain-noremote/build/tmp/repo" commit -q --allow-empty \
  -m 'A commit that a test made'
run_command 'a directory that contains a repository with no remote' 0 \
  "${work}/plain-noremote"
check_gone 'a directory that contains a repository with no remote' \
  "${work}/plain-noremote"

# A directory that cannot be searched for nested repositories, such as one
# that a container created, stops the removal, unless `--force` is given.
# The superuser can read any directory, so skip this case when running as
# root.
if [ "$(id -u)" -ne 0 ]; then
  mkdir -p "${work}/plain-unreadable/data"
  chmod 000 "${work}/plain-unreadable/data"
  run_command 'a directory with an unreadable subdirectory' 1 \
    "${work}/plain-unreadable"
  check_present 'a directory with an unreadable subdirectory' \
    "${work}/plain-unreadable/data"
  check_message 'a directory with an unreadable subdirectory' \
    "refusing to remove ${work}/plain-unreadable: some of its directories cannot be searched for other repositories; re-run with --force"
  run_command 'a directory with an unreadable subdirectory, forced' 0 \
    --force "${work}/plain-unreadable"
  check_gone 'a directory with an unreadable subdirectory, forced' \
    "${work}/plain-unreadable"
  check_message 'a directory with an unreadable subdirectory, forced' \
    "${work}/plain-unreadable: --force: removing it, though some of its directories cannot be searched"
  case "${out}" in
    *"so moved what remains to "*)
      moved="${out##*so moved what remains to }"
      moved="${moved%%"
"*}"
      chmod -R u+rwx "${moved}"
      rm -rf -- "${moved}"
      ;;
  esac
  if [ -e "${work}/plain-unreadable" ]; then
    chmod -R u+rwx "${work}/plain-unreadable"
  fi
fi

# A branch that git-new-branch and git-checkout-branch did not create, such
# as `main` in a worktree that the user added by hand, outlives the worktree,
# with its configuration, and a note says so.
git -C "${wthost}" worktree add -q -b wtunmarked "${work}/myrepo-branch-wtunmarked"
git -C "${wthost}" config branch.wtunmarked.remote origin
run_command 'a branch that this package did not create' 0 \
  "${work}/myrepo-branch-wtunmarked"
check_gone 'a branch that this package did not create' \
  "${work}/myrepo-branch-wtunmarked"
check_message 'a branch that this package did not create' \
  "kept the branch wtunmarked"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtunmarked > /dev/null \
  || [ "$(git -C "${wthost}" config branch.wtunmarked.remote)" != 'origin' ]; then
  fail "a branch that this package did not create: the branch or its configuration is gone"
fi

# A branch that is kept holds its commits, so an unpushed commit on it is not
# lost and does not refuse the removal.  The same holds for a worktree whose
# directory is already gone.
git -C "${wthost}" worktree add -q -b wtkeptcommit "${work}/myrepo-branch-wtkeptcommit"
echo 'kept' > "${work}/myrepo-branch-wtkeptcommit/kept.txt"
git -C "${work}/myrepo-branch-wtkeptcommit" add kept.txt
git -C "${work}/myrepo-branch-wtkeptcommit" commit -q -m 'An unpushed commit on wtkeptcommit'
run_command 'an unpushed commit on a branch that is kept' 0 \
  "${work}/myrepo-branch-wtkeptcommit"
check_gone 'an unpushed commit on a branch that is kept' \
  "${work}/myrepo-branch-wtkeptcommit"
check_message 'an unpushed commit on a branch that is kept' \
  "kept the branch wtkeptcommit"
git -C "${wthost}" worktree add -q -b wtkeptgone "${work}/myrepo-branch-wtkeptgone"
echo 'kept' > "${work}/myrepo-branch-wtkeptgone/kept.txt"
git -C "${work}/myrepo-branch-wtkeptgone" add kept.txt
git -C "${work}/myrepo-branch-wtkeptgone" commit -q -m 'An unpushed commit on wtkeptgone'
rm -rf "${work}/myrepo-branch-wtkeptgone"
run_command 'an unpushed commit on a kept branch of a removed worktree' 0 \
  --repository "${wthost}" "${work}/myrepo-branch-wtkeptgone"
check_message 'an unpushed commit on a kept branch of a removed worktree' \
  "kept the branch wtkeptgone"

# A branch that another worktree also has checked out, which only
# `git worktree add --force` allows, is kept, because deleting it would leave
# that worktree on a branch that does not exist.
git -C "${wthost}" worktree add -q -b wtshared "${work}/myrepo-branch-wtshared1"
mark_created wtshared
git -C "${wthost}" worktree add -q --force "${work}/myrepo-branch-wtshared2" wtshared
run_command 'a branch that another worktree has checked out' 0 \
  "${work}/myrepo-branch-wtshared1"
check_message 'a branch that another worktree has checked out' \
  "kept the branch wtshared, which another worktree has checked out"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtshared > /dev/null; then
  fail "a branch that another worktree has checked out: the branch is gone"
fi

# A worktree with a submodule, removed with `rm -rf`, leaves the submodule's
# repository in its administrative directory, and the cleanup would take it,
# so a commit that only the submodule holds is refused there too.
wtsubgone="${work}/myrepo-branch-wtsubgone"
git -C "${wthost}" worktree add -q -b wtsubgone "${wtsubgone}"
mark_created wtsubgone
git -C "${wtsubgone}" -c protocol.file.allow=always submodule add -q "${remote}" sub
git -C "${wtsubgone}" commit -q -m 'Add a submodule'
git -C "${wtsubgone}" push -q origin wtsubgone
add_unpushed_commit "${wtsubgone}/sub"
rm -rf "${wtsubgone}"
run_command 'a removed worktree whose submodule has an unpushed commit' 1 \
  --repository "${wthost}" "${wtsubgone}"
check_message 'a removed worktree whose submodule has an unpushed commit' \
  "1 commit(s) in submodule(s) sub are on no remote-tracking ref or tag"
run_command 'a removed worktree whose submodule has an unpushed commit, forced' 0 \
  --force-unpushed --repository "${wthost}" "${wtsubgone}"
check_unregistered 'a removed worktree whose submodule has an unpushed commit, forced' \
  "${wthost}" "${wtsubgone}" wtsubgone

# A linked worktree that is already gone, removed with `rm -rf`, leaves its
# registration and its branch, which are cleaned up given the repository.  A
# worktree elsewhere in the repository that was moved with `mv`, and not
# repaired, is left alone, which is what distinguishes this from
# `git worktree prune`.
git -C "${wthost}" worktree add -q -b wtrmrf "${work}/myrepo-branch-wtrmrf"
mark_created wtrmrf
git -C "${wthost}" config branch.wtrmrf.remote origin
git -C "${wthost}" config branch.wtrmrf.merge refs/heads/wtrmrf
rm -rf "${work}/myrepo-branch-wtrmrf"
git -C "${wthost}" worktree add -q -b wtbystander "${work}/myrepo-branch-wtbystander"
mark_created wtbystander
mv "${work}/myrepo-branch-wtbystander" "${work}/myrepo-branch-wtbystander-moved"
run_command 'a removed linked worktree, from the repository' 0 \
  --repository "${wthost}" "${work}/myrepo-branch-wtrmrf"
check_unregistered 'a removed linked worktree' "${wthost}" \
  "${work}/myrepo-branch-wtrmrf" wtrmrf
if git -C "${wthost}" worktree list --porcelain | grep -q -x -F \
  "worktree ${work}/myrepo-branch-wtrmrf"; then
  fail "a removed linked worktree: it is still registered"
fi
if git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtrmrf > /dev/null; then
  fail "a removed linked worktree: its branch is left"
fi
if ! (cd "${wthost}" && "${COMMANDS_DIR}/git-new-branch" wtrmrf > /dev/null 2>&1); then
  fail "git-new-branch could not reuse the name of a removed worktree"
fi
if ! git -C "${wthost}" worktree repair "${work}/myrepo-branch-wtbystander-moved" \
  > /dev/null 2>&1 \
  || ! git -C "${work}/myrepo-branch-wtbystander-moved" status > /dev/null 2>&1; then
  fail "cleaning up after a removed linked worktree disturbed a moved one"
fi

# With `worktree.useRelativePaths`, the administrative directory names its
# worktree with a relative path, which must still be matched to the missing
# directory.  `--relative-paths` needs git 2.48, so skip this test otherwise.
if git -C "${wthost}" worktree add -q --relative-paths -b wtrelative \
  "${work}/myrepo-branch-wtrelative" 2> /dev/null; then
  mark_created wtrelative
  case "$(cat -- "$(git -C "${work}/myrepo-branch-wtrelative" rev-parse \
    --absolute-git-dir)/gitdir")" in
    /*) fail "a removed linked worktree with relative paths: its gitdir file is absolute" ;;
  esac
  rm -rf "${work}/myrepo-branch-wtrelative"
  run_command 'a removed linked worktree with relative paths' 0 \
    --repository "${wthost}" "${work}/myrepo-branch-wtrelative"
  check_unregistered 'a removed linked worktree with relative paths' \
    "${wthost}" "${work}/myrepo-branch-wtrelative" wtrelative
fi

# A removed linked worktree whose path contains a backslash is matched to its
# registration, which awk's `-v` would not do, because it reads a backslash
# as an escape.
git -C "${wthost}" worktree add -q -b wtbackslash "${work}/myrepo-branch-wt\\back"
mark_created wtbackslash
rm -rf "${work}/myrepo-branch-wt\\back"
run_command 'a removed linked worktree with a backslash' 0 \
  --repository "${wthost}" "${work}/myrepo-branch-wt\\back"
check_unregistered 'a removed linked worktree with a backslash' \
  "${wthost}" "${work}/myrepo-branch-wt\\back" wtbackslash

# A removed linked worktree whose branch was deleted has a HEAD of all zeros.
# It holds no commit, so it is cleaned up, mark and all.
git -C "${wthost}" worktree add -q -b wtnobranch "${work}/myrepo-branch-wtnobranch"
mark_created wtnobranch
rm -rf "${work}/myrepo-branch-wtnobranch"
git -C "${wthost}" update-ref -d refs/heads/wtnobranch
run_command 'a removed linked worktree whose branch was deleted' 0 \
  --repository "${wthost}" "${work}/myrepo-branch-wtnobranch"
check_unregistered 'a removed linked worktree whose branch was deleted' \
  "${wthost}" "${work}/myrepo-branch-wtnobranch" wtnobranch
if git -C "${wthost}" config branch.wtnobranch.createdForBranchDirectory > /dev/null; then
  fail "a removed linked worktree whose branch was deleted: its mark is left"
fi

# A worktree whose administrative directory is gone is refused, even with
# --force, because git can no longer say what the directory holds.
git -C "${wthost}" worktree add -q -b wtnoadmin "${work}/myrepo-branch-wtnoadmin"
mark_created wtnoadmin
rm -rf "$(git -C "${work}/myrepo-branch-wtnoadmin" rev-parse --absolute-git-dir)"
run_command 'a worktree without its administrative directory' 1 --force \
  "${work}/myrepo-branch-wtnoadmin"
check_present 'a worktree without its administrative directory' \
  "${work}/myrepo-branch-wtnoadmin"
check_message 'a worktree without its administrative directory' \
  "its repository exists but no longer registers this worktree"
check_message 'a worktree without its administrative directory' \
  "refusing to remove"

# A worktree on a branch that has no commit yet is refused, with a message
# that names the branch.
git -C "${wthost}" worktree add -q -b wtunborn "${work}/myrepo-branch-wtunborn"
mark_created wtunborn
git -C "${work}/myrepo-branch-wtunborn" checkout -q --orphan wtorphan
run_command 'a worktree on an unborn branch' 1 --force \
  "${work}/myrepo-branch-wtunborn"
check_present 'a worktree on an unborn branch' "${work}/myrepo-branch-wtunborn"
check_message 'a worktree on an unborn branch' \
  "its branch wtorphan has no commit yet"

# The repository defaults to the current directory, when that is a working
# tree.
git -C "${wthost}" worktree add -q -b wtrmrf2 "${work}/myrepo-branch-wtrmrf2"
mark_created wtrmrf2
rm -rf "${work}/myrepo-branch-wtrmrf2"
out="$(cd "${wthost}" && "${COMMAND}" "${work}/myrepo-branch-wtrmrf2" 2>&1)" \
  || fail "a removed linked worktree, from the current directory: ${out}"
if git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtrmrf2 > /dev/null; then
  fail "a removed linked worktree, from the current directory: its branch is left"
fi

# A removed linked worktree whose branch holds unpushed work is refused, so
# that the branch survives.
git -C "${wthost}" worktree add -q -b wtrmrfwork "${work}/myrepo-branch-wtrmrfwork"
mark_created wtrmrfwork
git -C "${work}/myrepo-branch-wtrmrfwork" commit -q --allow-empty -m 'Unpushed'
rm -rf "${work}/myrepo-branch-wtrmrfwork"
run_command 'a removed linked worktree with an unpushed commit' 1 \
  --repository "${wthost}" "${work}/myrepo-branch-wtrmrfwork"
check_message 'a removed linked worktree with an unpushed commit' \
  "--force-unpushed"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtrmrfwork > /dev/null; then
  fail "a removed linked worktree with an unpushed commit: its branch was deleted"
fi

# A locked linked worktree whose directory is gone may be on removable media
# that is not mounted, so it is refused, even with `--force`.
git -C "${wthost}" worktree add -q -b wtrmrflocked "${work}/myrepo-branch-wtrmrflocked"
mark_created wtrmrflocked
git -C "${wthost}" worktree lock --reason 'on a USB drive' \
  "${work}/myrepo-branch-wtrmrflocked"
mv "${work}/myrepo-branch-wtrmrflocked" "${work}/myrepo-branch-wtrmrflocked-unmounted"
run_command 'a removed locked linked worktree' 1 --force \
  --repository "${wthost}" "${work}/myrepo-branch-wtrmrflocked"
check_message 'a removed locked linked worktree' "it is locked (on a USB drive)"
if ! git -C "${wthost}" rev-parse --verify --quiet refs/heads/wtrmrflocked > /dev/null; then
  fail "a removed locked linked worktree: its branch was deleted"
fi
mv "${work}/myrepo-branch-wtrmrflocked-unmounted" "${work}/myrepo-branch-wtrmrflocked"
if ! git -C "${work}/myrepo-branch-wtrmrflocked" status > /dev/null 2>&1; then
  fail "a removed locked linked worktree: it is no longer a working tree once remounted"
fi

# A path that does not exist and that no repository registers is an error,
# whether or not a repository is given, so that a mistyped name fails.
run_command 'a path that no worktree is registered at' 1 \
  --repository "${wthost}" "${work}/never-a-worktree"
check_message 'a path that no worktree is registered at' \
  "no worktree registered there"
out="$(cd "${wthost}" && "${COMMAND}" "${work}/never-a-worktree" 2>&1)" \
  && fail "a path that no worktree is registered at, from a working tree: exit status 0: ${out}"

# $GIT_DIR and $GIT_WORK_TREE in the environment (as when running under a git
# hook, or `git rebase --exec`) take precedence over `git -C`, so leaving them
# set would make every check ask about the repository that they name rather
# than about the directory that `rm -rf` is about to take.  A directory with
# uncommitted changes and unpushed commits would be removed with nothing
# asked, because the clean repository named by the environment would answer
# for it.
envtarget="$(make_clone envgitdir)"
add_unpushed_commit "${envtarget}"
echo "a modification" >> "${envtarget}/file.txt"
envother="${work}/env-other"
git clone -q "${remote}" "${envother}"
out="$(GIT_DIR="${envother}/.git" GIT_WORK_TREE="${envother}" \
  "${COMMAND}" "${envtarget}" 2>&1)"
envstatus="$?"
if [ "${envstatus}" -ne 1 ]; then
  fail "a target with GIT_DIR set: exit status ${envstatus}, expected 1: ${out}"
fi
check_present 'a target with GIT_DIR set' "${envtarget}"
check_message 'a target with GIT_DIR set' "uncommitted changes"
check_message 'a target with GIT_DIR set' "on no remote-tracking ref or tag"

# $GIT_INDEX_FILE names the index alone, and the uncommitted-changes check is
# the one that reads an index.  A modified tracked file is caught through a
# foreign index anyway, because it differs from whatever that index holds, but
# work that exists only in the index is not:  a file created and staged and
# never committed is absent from the foreign index, so it is untracked there,
# and `--untracked-files=no` says nothing about it.  The directory would be
# removed, silently and with exit status 0.
indextarget="$(make_clone indexfile)"
echo "work that exists only in the index" > "${indextarget}/staged.txt"
git -C "${indextarget}" add staged.txt
indexother="${work}/index-other"
git clone -q "${remote}" "${indexother}"
out="$(GIT_INDEX_FILE="${indexother}/.git/index" "${COMMAND}" "${indextarget}" 2>&1)"
indexstatus="$?"
if [ "${indexstatus}" -ne 1 ]; then
  fail "a target with GIT_INDEX_FILE set: exit status ${indexstatus}, expected 1: ${out}"
fi
check_present 'a target with GIT_INDEX_FILE set' "${indextarget}"
check_message 'a target with GIT_INDEX_FILE set' "uncommitted changes"

###########################################################################
## Bare repositories.
###########################################################################

# A bare repository holds no working tree, so the uncommitted check has
# nothing to ask about, but its objects are its own and `rm -rf` takes every
# one of them.  Classified with the directories that are no repository at
# all, which are checked for nothing, a bare repository that holds the only
# copy of its commits would be removed and nothing would be said.
bareonly="${work}/myrepo-branch-bareonly.git"
git clone -q --bare "${remote}" "${bareonly}"
run_command 'a bare repository whose commits are nowhere else' 1 "${bareonly}"
check_present 'a bare repository whose commits are nowhere else' "${bareonly}"
check_message 'a bare repository whose commits are nowhere else' \
  "on no remote-tracking ref or tag"

# The same refusal is waived by the same flag as a clone's.
run_command 'a forced bare repository' 0 --force-unpushed "${bareonly}"
check_gone 'a forced bare repository' "${bareonly}"
check_message 'a forced bare repository' "--force-unpushed"

# A bare repository whose every commit is on a remote-tracking ref has
# nothing to lose, so it is removed.
barepushed="${work}/myrepo-branch-barepushed.git"
git init -q --bare -b main "${barepushed}"
git -C "${barepushed}" remote add origin "${remote}"
git -C "${barepushed}" fetch -q origin
run_command 'a bare repository whose commits are on a remote' 0 "${barepushed}"
check_gone 'a bare repository whose commits are on a remote' "${barepushed}"

# A directory inside a bare repository is asked the same question:  removing
# it loses those commits as surely as removing the repository directory does.
bareinside="${work}/myrepo-branch-bareinside.git"
git clone -q --bare "${remote}" "${bareinside}"
run_command 'a directory inside a bare repository' 1 "${bareinside}/objects"
check_present 'a directory inside a bare repository' "${bareinside}/objects"
check_message 'a directory inside a bare repository' "on no remote-tracking ref or tag"

# A bare repository holds the repository of its linked worktrees, which
# removing it would break, however pushed its commits are.  A worktree of it
# whose directory is gone is cleaned up given the bare repository.
barehost="${work}/myrepo-branch-barehost.git"
git init -q --bare -b main "${barehost}"
git -C "${barehost}" remote add origin "${remote}"
git -C "${barehost}" fetch -q origin
git -C "${barehost}" worktree add -q -b barewt "${work}/myrepo-branch-barewt" \
  refs/remotes/origin/main
git -C "${barehost}" config branch.barewt.createdForBranchDirectory true
run_command 'a bare repository with a linked worktree' 1 "${barehost}"
check_present 'a bare repository with a linked worktree' "${barehost}"
check_message 'a bare repository with a linked worktree' \
  "it holds the repository of 1 linked worktree(s)"
rm -rf "${work}/myrepo-branch-barewt"
run_command 'a removed worktree of a bare repository' 0 \
  --repository "${barehost}" "${work}/myrepo-branch-barewt"
if git -C "${barehost}" rev-parse --verify --quiet refs/heads/barewt > /dev/null; then
  fail "a removed worktree of a bare repository: its branch remains"
fi
run_command 'a bare repository whose worktree is gone' 0 "${barehost}"
check_gone 'a bare repository whose worktree is gone' "${barehost}"

###########################################################################
## Arguments.
###########################################################################

run_command 'no argument' 1
check_message 'no argument' "no directory to remove"

# A path that does not exist, with no repository to consult about it.  The
# command runs in ${work}, which is not a working tree.
out="$(cd "${work}" && "${COMMAND}" "${work}/no-such-directory" 2>&1)" \
  && fail "a path that does not exist: exit status 0: ${out}"
check_message 'a path that does not exist' "no such directory"
check_message 'a path that does not exist' "--repository"

touch "${work}/a-file"
run_command 'a path that is not a directory' 1 "${work}/a-file"
check_present 'a path that is not a directory' "${work}/a-file"
check_message 'a path that is not a directory' "not a directory"

run_command 'an unrecognized option' 1 --no-such-option "${work}"
check_message 'an unrecognized option' "unrecognized option"

# A refusal for one directory does not stop the others, and the exit status
# says that not everything was removed.
git -C "${work}/seed" push -q origin main:refs/heads/after-refusal
after="$(make_clone after-refusal)"
run_command 'a refusal among removals' 1 "${work}/a-file" "${after}"
check_gone 'a refusal among removals' "${after}"

if [ "${status}" = 0 ]; then
  echo "${SCRIPT_NAME}: OK"
fi
exit "${status}"
