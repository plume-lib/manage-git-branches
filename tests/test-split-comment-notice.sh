#!/bin/sh

# Tests that `git-push-to` says where a formatter split a line of a comment's
# paragraph, whether `compile-project --format` or a hook ran the formatter,
# and that find-split-comments.awk finds each split.
# test-push-to-llm-hooks.sh tests the case in which an AI agent fixes what
# the hook rejected.
#
# Usage:
#   tests/test-split-comment-notice.sh
#
# The formatter, like google-java-format, splits each "//" comment line that
# is too long and does not refill the rest of the paragraph.  The project's
# Makefile runs the formatter in its "reformat" rule, which
# `compile-project --format` runs.
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMMANDS_DIR="$(CDPATH='' cd -- "${TESTS_DIR}/.." && pwd -P)" || exit 1

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
trap 'rm -rf "${WORK_DIR}"' EXIT
trap 'rm -rf "${WORK_DIR}"; trap - INT; kill -s INT "$$"' INT
trap 'rm -rf "${WORK_DIR}"; trap - TERM; kill -s TERM "$$"' TERM
# The physical path, because git-push-to's diagnostics name physical paths,
# and on macOS the temporary directory is reached through a symbolic link.
WORK_DIR="$(CDPATH='' cd -- "${WORK_DIR}" && pwd -P)" || exit 1

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"
sanitize_git_env "${WORK_DIR}"
# shellcheck source=common-test-functions.sh
. "${TESTS_DIR}/common-test-functions.sh"

unset MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT
unset MANAGE_GIT_BRANCHES_SKIP_FORMAT_PROJECT
unset MAKE_FLAGS
unset MAKELEVEL
unset MAKEFLAGS
unset MFLAGS

failures=0

fail() {
  echo "${SCRIPT_NAME}: FAIL: $*" >&2
  failures=$((failures + 1))
}

## The notice that follows the pathname and line number of a split.
NOTICE="the formatter split a comment line here; refill the comment's paragraph"

## Create a remote with "main" and "feature", and a clone of each.
REMOTE="${WORK_DIR}/myrepo.git"
git init -q --bare -b main "${REMOTE}"
MAIN_DIR="${WORK_DIR}/myrepo-branch-main"
FEATURE_DIR="${WORK_DIR}/myrepo-branch-feature"
git init -q -b main "${MAIN_DIR}"
# The formatter:  splits each "//" comment line of its argument, a file, that
# is longer than 40 characters, at the last space that fits.
cat > "${MAIN_DIR}/format.sh" << 'END'
awk '
  /^\/\// {
    while (length($0) > 40) {
      i = match(substr($0, 1, 41), / [^ ]*$/)
      print substr($0, 1, i - 1)
      $0 = "//" substr($0, i)
    }
  }
  { print }' "$1" > "$1.tmp" && mv "$1.tmp" "$1"
END
# shellcheck disable=SC2016 # Make, not this shell, expands the variables.
printf 'all:\n\t@true\nreformat:\n\t@for f in *.java; do sh format.sh "$$f"; done\n' > "${MAIN_DIR}/Makefile"
echo '*.tmp' > "${MAIN_DIR}/.gitignore"
echo 'class A {}' > "${MAIN_DIR}/A.java"
git -C "${MAIN_DIR}" add .
git -C "${MAIN_DIR}" commit -q -m "Initial commit"
git -C "${MAIN_DIR}" remote add origin "${REMOTE}"
git -C "${MAIN_DIR}" push -q --set-upstream origin main
git -C "${MAIN_DIR}" push -q origin main:refs/heads/feature
git clone -q -b feature "${REMOTE}" "${FEATURE_DIR}"
git -C "${FEATURE_DIR}" config pull.rebase false

## Usage: push_file FILE
## Commits, to feature, FILE, whose contents are a paragraph that the
## formatter splits in the middle, another that it splits at two adjacent
## lines, and two comments of one line each, which it splits harmlessly; and
## commits a change to main.  Then runs `git-push-to` from main to feature,
## with its diagnostics in ${WORK_DIR}/errors and its summary in
## ${WORK_DIR}/summary.  Passes each other argument to `git-push-to`.
push_file() {
  cat > "${FEATURE_DIR}/$1" << 'END'
// A constructor call retains what is known, unless the
// constructor might invalidate it.
class B {}

// A second paragraph has a line that is too long
// and then a second one that is too long as well
// and then a short one.
class C {}

// This one-line comment is too long to fit.
class D {}
// This one-line comment ends the file, and is too long.
END
  git -C "${FEATURE_DIR}" add -- "$1"
  # `--no-verify` because a hook might reject the unformatted file.
  git -C "${FEATURE_DIR}" commit -q --no-verify -m "Add $1"
  echo "// $1" >> "${MAIN_DIR}/A.java"
  git -C "${MAIN_DIR}" commit -q -a -m "Change A.java"
  git -C "${MAIN_DIR}" push -q
  shift
  : > "${WORK_DIR}/summary"
  if ! "${COMMANDS_DIR}/git-push-to" --no-llm --summary "${WORK_DIR}/summary" "$@" \
    "${MAIN_DIR}" "${FEATURE_DIR}" > /dev/null 2> "${WORK_DIR}/errors"; then
    fail "git-push-to failed: $(cat "${WORK_DIR}/errors")"
  fi
}

## Usage: check_notices DESCRIPTION FILE
## Checks that the summary has a notice for each of the 3 harmful splits that
## the formatter made to FILE, which `push_file` created, and no other notice.
check_notices() {
  check_expected="$(for check_line in 2 7 9; do
    echo "in ${FEATURE_DIR}: $2:${check_line}: ${NOTICE}"
  done)"
  check_actual="$(grep -F "the formatter split" "${WORK_DIR}/summary")"
  if [ "${check_actual}" != "${check_expected}" ]; then
    fail "$1: wrong notices: ${check_actual}; summary: $(cat "${WORK_DIR}/summary"); errors: $(cat "${WORK_DIR}/errors")"
  fi
}

## `compile-project --format` ran the formatter.
push_file B.java
if [ "$(git -C "${FEATURE_DIR}" log -1 --format=%s)" != "Reformat" ]; then
  fail "compile-project: the last commit is not \"Reformat\": $(git -C "${FEATURE_DIR}" log --oneline -3)"
fi
check_notices "compile-project" B.java

## A pre-commit hook rejected the "Reformat" commit after it split another
## comment.  Each split, by `compile-project --format` or by the hook, yields
## one notice.
printf '%s\n' '// Is known, unless the' '// constructor might not.' > "${FEATURE_DIR}/E.java"
git -C "${FEATURE_DIR}" add E.java
git -C "${FEATURE_DIR}" commit -q -m "Add E.java"
install_git_hook "${FEATURE_DIR}" pre-commit \
  "printf '%s\\n' '// Is known, unless' '// the' '// constructor might not.' > E.java" 'git diff --quiet'
push_file F.java
if [ "$(git -C "${FEATURE_DIR}" log -1 --format=%s)" != "Reformat" ]; then
  fail "hook and compile-project: the last commit is not \"Reformat\": $(git -C "${FEATURE_DIR}" log --oneline -3)"
fi
reformat_expected="$(for reformat_place in E.java:2 F.java:2 F.java:7 F.java:9; do
  echo "in ${FEATURE_DIR}: ${reformat_place}: ${NOTICE}"
done)"
reformat_actual="$(grep -F "the formatter split" "${WORK_DIR}/summary" | sort)"
if [ "${reformat_actual}" != "${reformat_expected}" ]; then
  fail "hook and compile-project: wrong notices: ${reformat_actual}; errors: $(cat "${WORK_DIR}/errors")"
fi

## A hook ran the formatter, and rejected the commit of the merge.
# shellcheck disable=SC2016 # The hook expands ${f}.
install_git_hook "${FEATURE_DIR}" pre-merge-commit \
  'for f in *.java; do sh format.sh "$f"; done' 'git diff --quiet'
push_file C.java --noformat
check_notices "hook" C.java

## A formatter that splits no comment yields no notice.
git -C "${FEATURE_DIR}" config core.hooksPath /dev/null
printf '%s\n' '// Short.' '// Short too.' > "${FEATURE_DIR}/D.java"
git -C "${FEATURE_DIR}" add D.java
git -C "${FEATURE_DIR}" commit -q -m "Add D.java"
: > "${WORK_DIR}/summary"
if ! "${COMMANDS_DIR}/git-push-to" --no-llm --summary "${WORK_DIR}/summary" \
  "${MAIN_DIR}" "${FEATURE_DIR}" > /dev/null 2> "${WORK_DIR}/errors"; then
  fail "no split: git-push-to failed: $(cat "${WORK_DIR}/errors")"
elif [ -s "${WORK_DIR}/summary" ]; then
  fail "no split: a notice: $(cat "${WORK_DIR}/summary")"
fi

## Usage: check_splits DESCRIPTION EXPECTED [GIT-OPTION...]
## Checks that find-split-comments.awk prints EXPECTED, the line numbers of
## splits, separated by blanks, for the differences between
## ${WORK_DIR}/old and ${WORK_DIR}/new, which `git GIT-OPTION... diff` writes.
check_splits() {
  splits_description="$1"
  splits_expected="$2"
  shift 2
  splits_actual="$(git "$@" diff -U1 --no-index --no-color --no-prefix "${WORK_DIR}/old" "${WORK_DIR}/new" \
    | awk -f "${COMMANDS_DIR}/find-split-comments.awk" 2>&1 \
    | sed -e 's/.*://' | paste -s -d ' ' -)"
  if [ "${splits_actual}" != "${splits_expected}" ]; then
    fail "${splits_description}: expected splits at lines \"${splits_expected}\", but got \"${splits_actual}\""
  fi
}

## A split at two blanks, as after a period, and a line that contains two
## blanks but is split elsewhere.
printf '%s\n' '// A call retains what is known.  The' '// constructor might not.' \
  '// One.  Two is too long to' '// fit.' > "${WORK_DIR}/old"
printf '%s\n' '// A call retains what is known.' '// The' '// constructor might not.' \
  '// One.  Two is too long' '// to' '// fit.' > "${WORK_DIR}/new"
check_splits "two blanks" "2 5"

## The formatter also reindented the line of code before the comment.
printf '%s\n' '  foo();' '  // A call retains what is known, unless the' '  // constructor might not.' \
  > "${WORK_DIR}/old"
printf '%s\n' '    foo();' '    // A call retains what is known, unless' '    // the' '    // constructor might not.' \
  > "${WORK_DIR}/new"
check_splits "reindented code" "3"

## The formatter also inserted a blank after "//".
printf '%s\n' '//Short.' '//A call retains what is known, unless the' '//constructor might not.' \
  > "${WORK_DIR}/old"
printf '%s\n' '// Short.' '// A call retains what is known, unless' '// the' '// constructor might not.' \
  > "${WORK_DIR}/new"
check_splits "no blank after the slashes" "3"

## A pathname begins the short line, or the line after it.
printf '%s\n' '// The configuration file is /etc/foo' '// unless overridden.' \
  '' '// The files are the' '// /etc/foo file and others.' > "${WORK_DIR}/old"
printf '%s\n' '// The configuration file is' '// /etc/foo' '// unless overridden.' \
  '' '// The files are' '// the' '// /etc/foo file and others.' > "${WORK_DIR}/new"
check_splits "pathname" "2 6"

## A row of slashes is not the next line of a paragraph.
printf '%s\n' '// A heading that is too long' '////////////////' > "${WORK_DIR}/old"
printf '%s\n' '// A heading that is too' '// long' '////////////////' > "${WORK_DIR}/new"
check_splits "row of slashes" ""

## Git writes a blank line of context as an empty line.
printf '%s\n' '' '// A call retains what is known, unless the' '// constructor might not.' \
  '' 'class A {}' 'class B {}' '' '// A second call is known, unless the' '// constructor might not.' \
  > "${WORK_DIR}/old"
printf '%s\n' '' '// A call retains what is known, unless' '// the' '// constructor might not.' \
  '' 'class A {}' 'class B {}' '' '// A second call is known, unless' '// the' '// constructor might not.' \
  > "${WORK_DIR}/new"
check_splits "blank context" "3 10"
check_splits "suppressed blank context" "3 10" -c diff.suppressBlankEmpty=true

## An awk that conforms strictly to POSIX, as gawk does if POSIXLY_CORRECT is
## set, accepts the script.
POSIXLY_CORRECT=1
export POSIXLY_CORRECT
check_splits "strict POSIX awk" "3 10"
unset POSIXLY_CORRECT

if [ "${failures}" -ne 0 ]; then
  echo "${SCRIPT_NAME}: ${failures} failure(s)" >&2
  exit 1
fi
echo "${SCRIPT_NAME}: OK"
