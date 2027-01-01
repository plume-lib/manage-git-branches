#!/bin/sh

# Tests that `git-pull-upstream` warns about a block of text that a merge
# duplicated although the merge had no conflicts, as when the current branch
# contains a pull request's commits and the upstream repository contains the
# squash commit that landed them; and that it does not warn about other merges.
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

if [ "${failures}" -ne 0 ]; then
  echo "${SCRIPT_NAME}: ${failures} failure(s)" >&2
  exit 1
fi
