#!/bin/sh

# Tests that `git-pull-upstream` warns about a block of text that a merge
# duplicated although the merge had no conflicts, as when the current branch
# contains a pull request's commits and the upstream repository contains the
# squash commit that landed them; that it and `git-push-to` warn about such a
# merge that a pull made; and that they do not warn about other merges.
#
# Usage:
#   tests/test-duplicated-blocks.sh
#
# The status code is 0 if all tests pass and 1 otherwise.
#
# The tests use local "remote" repositories, so they do not access the network.

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
COMMANDS_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)" || exit 1

. "${SCRIPT_DIR}/lib-git-test-env.sh"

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

sanitize_git_env "${testdir}"

# The test repositories contain no build file, so skip compilation.
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
export MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT

# Usage: block NAME COUNT
# Prints COUNT distinct lines, such as "NAME 1", with a blank line after the
# third one.
block() {
  awk -v name="$1" -v count="$2" \
    'BEGIN { for (i = 1; i <= count; i++) { print name " " i; if (i == 3) { print "" } } }'
}

# Usage: merge_sides NAME BASE OURS THEIRS
# Creates a clone ${testdir}/NAME whose branch "feature" has the contents of
# file OURS in text.txt, and whose remote's branch "main" has the contents of
# THEIRS there, where the merge base has the contents of BASE.  Runs
# `git-pull-upstream` in the clone, and writes its standard error to
# ${testdir}/errors.  Fails unless the merge succeeds.
merge_sides() {
  git init -q --bare -b main "${testdir}/$1.git"
  git clone -q "${testdir}/$1.git" "${testdir}/$1" 2> /dev/null
  ms_dir="${testdir}/$1"
  git -C "${ms_dir}" switch -q -c main 2> /dev/null
  cp "$2" "${ms_dir}/text.txt"
  git -C "${ms_dir}" add text.txt
  git -C "${ms_dir}" commit -q -m 'Base'
  git -C "${ms_dir}" push -q -u origin main
  git -C "${ms_dir}" remote set-head origin main
  git -C "${ms_dir}" switch -q -c feature
  cp "$3" "${ms_dir}/text.txt"
  git -C "${ms_dir}" commit -q -a -m 'Ours'
  git -C "${ms_dir}" push -q -u origin feature
  git -C "${ms_dir}" switch -q main
  cp "$4" "${ms_dir}/text.txt"
  git -C "${ms_dir}" commit -q -a -m 'Theirs'
  git -C "${ms_dir}" push -q origin main
  git -C "${ms_dir}" switch -q feature
  if ! (cd "${ms_dir}" && "${COMMANDS_DIR}/git-pull-upstream" --no-llm) \
    > /dev/null 2> "${testdir}/errors"; then
    fail "$1: git-pull-upstream failed: $(cat "${testdir}/errors")"
  elif ! git -C "${ms_dir}" rev-parse --verify --quiet 'HEAD^2' > /dev/null; then
    fail "$1: git-pull-upstream made no merge"
  fi
}

block first 5 > "${testdir}/first"
block middle 5 > "${testdir}/middle"
block last 5 > "${testdir}/last"
block added 12 > "${testdir}/added"
block short 8 > "${testdir}/short"
block other 12 > "${testdir}/other"
cd "${testdir}" || exit 1
cat first middle last > base

# Each side adds the same block at a different place.  Git keeps both copies,
# without a conflict.
cat first added middle last > ours
cat first middle added last > theirs
merge_sides duplicated base ours theirs
if [ "$(grep -c -x 'added 7' duplicated/text.txt)" != 2 ]; then
  fail "duplicated: the test's merge does not duplicate the block"
fi
if ! grep -q -F 'file text.txt than either of its parents has (lines 7-19, lines 26-38)' errors; then
  fail "duplicated: no warning, or the wrong line numbers: $(cat errors)"
fi
if [ "$(git -C duplicated rev-parse HEAD)" != "$(git -C duplicated rev-parse '@{upstream}')" ]; then
  fail "duplicated: git-pull-upstream did not push"
fi

# Usage: expect_no_warning NAME
# Fails if the last run of `git-pull-upstream`, for test NAME, warned.
expect_no_warning() {
  if grep -q 'more copies' errors; then
    fail "$1: unexpected warning: $(cat errors)"
  fi
}

# The sides add different blocks.
cat first added middle last > ours
cat first middle other last > theirs
merge_sides different base ours theirs
expect_no_warning different

# One side adds a second copy of a block, so its author intended the copy.
cat first added middle last > base2
cat first added middle added last > ours
{
  cat base2
  echo 'end'
} > theirs
merge_sides intended base2 ours theirs
expect_no_warning intended

# The block that both sides add is short.
cat first short middle last > ours
cat first middle short last > theirs
merge_sides short-block base ours theirs
expect_no_warning short-block

# The remaining tests use these versions of text.txt.
cat first added middle last > ours
cat first middle added last > theirs
cat first added middle added last > both

# Usage: commit_file DIRECTORY CONTENTS PATHNAME
# Commits, in DIRECTORY, a copy of the file CONTENTS at PATHNAME.
commit_file() {
  mkdir -p "$(dirname -- "$1/$3")"
  cp "$2" "$1/$3"
  git -C "$1" add "$3"
  git -C "$1" commit -q -m "Change $3"
}

# Usage: make_clones NAME
# Creates a remote whose branches "main" and "feature" have the contents of
# file "base" in text.txt, and two clones of it, ${testdir}/NAME and
# ${testdir}/NAME-other, in which "feature" is checked out.
make_clones() {
  git init -q --bare -b main "${testdir}/$1.git"
  git clone -q "${testdir}/$1.git" "${testdir}/$1" 2> /dev/null
  git -C "${testdir}/$1" switch -q -c main 2> /dev/null
  commit_file "${testdir}/$1" base text.txt
  git -C "${testdir}/$1" push -q -u origin main
  git -C "${testdir}/$1" remote set-head origin main
  git -C "${testdir}/$1" switch -q -c feature
  git -C "${testdir}/$1" push -q -u origin feature
  git clone -q -b feature "${testdir}/$1.git" "${testdir}/$1-other"
}

# Usage: advance_main NAME
# Pushes, from ${testdir}/NAME-other, a commit to "main" that does not change
# text.txt.
advance_main() {
  git -C "${testdir}/$1-other" switch -q main
  commit_file "${testdir}/$1-other" first unrelated.txt
  git -C "${testdir}/$1-other" push -q origin main
}

# Usage: run_command NAME DIRECTORY COMMAND [ARGUMENT ...]
# Runs COMMAND, a command of this package, in DIRECTORY, for test NAME, and
# writes its standard error to ${testdir}/errors.  Fails unless it succeeds.
run_command() {
  rc_name="$1"
  rc_dir="$2"
  rc_command="$3"
  shift 3
  if ! (cd "${rc_dir}" && "${COMMANDS_DIR}/${rc_command}" --no-llm "$@") \
    > /dev/null 2> "${testdir}/errors"; then
    fail "${rc_name}: ${rc_command} failed: $(cat "${testdir}/errors")"
  fi
}

# Usage: expect_one_warning NAME
# Fails unless the last command, for test NAME, warned exactly once.
expect_one_warning() {
  if [ "$(grep -c 'more copies' errors)" != 1 ]; then
    fail "$1: expected one warning: $(cat errors)"
  fi
}

# The pull of the current branch, rather than the merge of the upstream
# repository's branch, duplicates the block.
make_clones pulled
commit_file pulled-other theirs text.txt
git -C pulled-other push -q
advance_main pulled
commit_file pulled ours text.txt
run_command pulled pulled git-pull-upstream
cmp -s both pulled/text.txt || fail "pulled: the pull does not duplicate the block"
expect_one_warning pulled

# A merge that was not pushed duplicated the block.
make_clones unpushed
commit_file unpushed-other theirs text.txt
git -C unpushed-other push -q
advance_main unpushed
commit_file unpushed ours text.txt
git -C unpushed pull -q --no-rebase --no-edit
run_command unpushed unpushed git-pull-upstream
expect_one_warning unpushed

# A later commit deleted the extra copy, before the merge was pushed.
make_clones deleted
commit_file deleted-other theirs text.txt
git -C deleted-other push -q
advance_main deleted
commit_file deleted ours text.txt
git -C deleted pull -q --no-rebase --no-edit
commit_file deleted ours text.txt
run_command deleted deleted git-pull-upstream
expect_no_warning deleted

# The current branch is fast-forwarded to a branch that contains a merge that
# duplicated the block, and a later commit that deleted the extra copy.
make_clones fast-forward
git -C fast-forward-other switch -q -c topic
commit_file fast-forward-other theirs text.txt
git -C fast-forward-other switch -q main
commit_file fast-forward-other ours text.txt
git -C fast-forward-other merge -q --no-edit topic
cmp -s both fast-forward-other/text.txt \
  || fail "fast-forward: the merge does not duplicate the block"
commit_file fast-forward-other ours text.txt
git -C fast-forward-other push -q origin main
run_command fast-forward fast-forward git-pull-upstream
expect_no_warning fast-forward

# `diff.relative` does not hide a file outside the current directory.
make_clones relative
git -C relative-other switch -q main
commit_file relative-other theirs text.txt
git -C relative-other push -q origin main
commit_file relative ours text.txt
commit_file relative first subdirectory/file.txt
git -C relative config diff.relative true
run_command relative relative/subdirectory git-pull-upstream
expect_one_warning relative

# The pull of the first directory of a chain duplicates the block.
make_clones chain
git -C chain-other switch -q main
commit_file chain-other theirs text.txt
git -C chain-other push -q origin main
git clone -q chain.git chain-main
git -C chain-main reset -q --hard HEAD^
commit_file chain-main ours text.txt
git -C chain-main config pull.rebase false
run_command chain "${testdir}" git-push-to "${testdir}/chain-main" "${testdir}/chain"
cmp -s both chain-main/text.txt || fail "chain: the pull does not duplicate the block"
if ! grep -q 'in .*/chain-main, .*more copies' errors; then
  fail "chain: no warning about the first directory: $(cat errors)"
fi

# Given one directory, `git-push-to` only pulls it.
run_command pull-only "${testdir}" git-push-to "${testdir}/chain-main"
expect_one_warning pull-only

if [ "${failures}" -ne 0 ]; then
  echo "${SCRIPT_NAME}: ${failures} failure(s)" >&2
  exit 1
fi
