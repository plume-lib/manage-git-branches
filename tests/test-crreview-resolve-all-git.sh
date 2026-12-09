#!/bin/sh

# Tests that `crreview-resolve-all-git` runs a git command in a listed
# working tree, and that it rejects a command that could read or write a
# file outside the listed working trees.
#
# Usage:
#   tests/test-crreview-resolve-all-git.sh
#
# The status code is 0 if all the tests pass, and nonzero otherwise.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
CRREVIEW_RESOLVE_ALL_GIT="${TESTS_DIR}/../crreview-resolve-all-git"

. "${TESTS_DIR}/lib-git-test-env.sh"

status=0

fail() {
  echo "${SCRIPT_NAME}: FAILED: $*" >&2
  status=1
}

if ! work="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")" || [ -z "${work}" ]; then
  echo "${SCRIPT_NAME}: cannot create a temporary directory" >&2
  exit 1
fi
trap 'rm -rf "${work}"' EXIT
trap 'rm -rf "${work}"; trap - INT; kill -s INT "$$"' INT
trap 'rm -rf "${work}"; trap - TERM; kill -s TERM "$$"' TERM
work="$(CDPATH='' cd -- "${work}" && pwd -P)"

sanitize_git_env "${work}"

# Two listed working trees, one of whose names contains a space, a working
# tree that is not listed, and a secret file outside all of them.
tree="${work}/proj"
spaced="${work}/proj with space"
other="${work}/other"
for dir in "${tree}" "${spaced}" "${other}"; do
  git init -q -b main "${dir}"
  echo "Text" > "${dir}/file.txt"
  git -C "${dir}" add file.txt
  git -C "${dir}" commit -q -m "First commit"
done
printf '%s\n' "${tree}" "${spaced}" > "${work}/dirs"
echo "Secret" > "${work}/secret.txt"
ln -s ../secret.txt "${tree}/link.txt"

# Usage: run [ARGUMENT...]
# Runs `crreview-resolve-all-git` in ${tree} with the listed working trees
# and the ARGUMENTs, and sets ${output} to its standard output and standard
# error and ${run_status} to its exit status.
run() {
  output="$(CDPATH='' cd -- "${tree}" && "${CRREVIEW_RESOLVE_ALL_GIT}" "${work}/dirs" "$@" 2>&1)"
  run_status="$?"
}

# Usage: rejects DESCRIPTION [ARGUMENT...]
# Checks that `crreview-resolve-all-git` rejects the ARGUMENTs, without
# showing the secret file.
rejects() {
  rejects_description="$1"
  shift
  run "$@"
  if [ "${run_status}" -ne 2 ]; then
    fail "${rejects_description}: the exit status is ${run_status}, not 2: ${output}"
  fi
  case "${output}" in
    *Secret*) fail "${rejects_description}: the output shows the secret: ${output}" ;;
  esac
}

# Usage: accepts DESCRIPTION [ARGUMENT...]
# Checks that `crreview-resolve-all-git` runs git with the ARGUMENTs and
# that git succeeds.
accepts() {
  accepts_description="$1"
  shift
  run "$@"
  if [ "${run_status}" -ne 0 ]; then
    fail "${accepts_description}: the exit status is ${run_status}, not 0: ${output}"
  fi
}

accepts "status" status --short
accepts "log" log --oneline -1
accepts "diff of commits" diff HEAD HEAD -- file.txt
accepts "show" show HEAD:file.txt
echo "More text" >> "${tree}/file.txt"
accepts "add" add file.txt
accepts "commit" commit -q -m "Second commit"
if [ "$(git -C "${tree}" log -1 --format=%s)" != "Second commit" ]; then
  fail "the commit did not happen"
fi
echo "Spaced text" >> "${spaced}/file.txt"
accepts "add in a directory whose name contains a space" -C "${spaced}" add -- file.txt
accepts "commit in a directory whose name contains a space" -C "${spaced}" commit -q -am "Spaced commit"
if [ "$(git -C "${spaced}" log -1 --format=%s)" != "Spaced commit" ]; then
  fail "the commit in a directory whose name contains a space did not happen"
fi

rejects "a directory that is not listed" -C "${other}" status
rejects "a subcommand that pushes" push
rejects "a subcommand that rewrites" reset --hard HEAD~
rejects "a message from a file" commit -F ../secret.txt
rejects "a message from a file in a group of options" commit -aF ../secret.txt
rejects "a template file" commit -t ../secret.txt
rejects "an amended commit" commit --amend -m "Amended"
rejects "a forced add" add -f file.txt
rejects "an add of names from a file" add --pathspec-from-file=../secret.txt
rejects "an add of a file outside" add ../secret.txt
rejects "an implicit --no-index" diff ../secret.txt /dev/null
rejects "an implicit --no-index with an absolute name" diff "${work}/secret.txt" /dev/null
rejects "a file outside after --" diff -- ../secret.txt /dev/null
rejects "a symbolic link" diff link.txt /dev/null
rejects "--no-index" diff --no-index file.txt /dev/null
rejects "an abbreviation of --no-index" diff --no-inde file.txt /dev/null
rejects "--output" log --output=../log.txt
rejects "--ext-diff" diff --ext-diff
if [ -e "${work}/log.txt" ]; then
  fail "--output wrote a file"
fi
if [ "$(git -C "${tree}" log -1 --format=%B)" != "Second commit" ]; then
  fail "a rejected command changed the commits: $(git -C "${tree}" log -1 --format=%B)"
fi

# Git runs no program that the configuration names and that the session
# could edit, because it is in the working tree:  a hook in a directory
# that `core.hooksPath` names, a file system monitor, an external diff
# program, or a textconv filter.  Each program appends its name to
# ${work}/programs.log, outside the working tree.
mkdir "${tree}/.githooks"
for program in .githooks/pre-commit .githooks/prepare-commit-msg .githooks/commit-msg \
  .githooks/post-commit .githooks/post-index-change .githooks/reference-transaction \
  fsmonitor ext-diff textconv; do
  printf '#!/bin/sh\necho %s >> "%s"\n' "${program}" "${work}/programs.log" \
    > "${tree}/${program}"
  chmod +x "${tree}/${program}"
done
git -C "${tree}" config core.hooksPath .githooks
git -C "${tree}" config core.fsmonitor "${tree}/fsmonitor"
git -C "${tree}" config diff.external "${tree}/ext-diff"
git -C "${tree}" config diff.conv.textconv "${tree}/textconv"
echo "*.txt diff=conv" > "${tree}/.gitattributes"
echo "Text for the hooks" >> "${tree}/file.txt"
accepts "status with programs in the working tree" status
accepts "status -s with programs in the working tree" status -s
accepts "diff with programs in the working tree" diff
accepts "add with programs in the working tree" add file.txt
accepts "commit with programs in the working tree" commit -q -m "Third commit"
accepts "log with programs in the working tree" log -p -1
accepts "show with programs in the working tree" show HEAD
if [ "$(git -C "${tree}" log -1 --format=%B)" != "Third commit" ]; then
  fail "the commit with programs in the working tree did not happen"
fi
if [ -e "${work}/programs.log" ]; then
  fail "git ran programs in the working tree: $(cat "${work}/programs.log")"
fi
rejects "--textconv" show --textconv HEAD
rejects "an abbreviation of --textconv" log -p --textc -1
# `git status -v` prints a diff, which runs textconv filters.
echo "More text for the hooks" >> "${tree}/file.txt"
accepts "add with programs in the working tree, for status -v" add file.txt
rejects "status -v" status -v
rejects "status -vv" status -vv
rejects "status -sv" status -sv
rejects "status --verbose" status --verbose
rejects "an abbreviation of --verbose for status" status --verb
if [ -e "${work}/programs.log" ]; then
  fail "status -v ran programs in the working tree: $(cat "${work}/programs.log")"
fi

# Git does not let core.hooksPath turn off a hook that the configuration
# defines, so this command rejects every command when the configuration
# defines one.  A release of git that does not support such hooks ignores
# the keys.
git -C "${tree}" config hook.logger.event pre-commit
git -C "${tree}" config hook.logger.command "echo configured-hook >> '${work}/programs.log'"
rejects "a hook that the configuration defines" commit -q -m "Fourth commit"
rejects "status with a hook that the configuration defines" status
if [ -e "${work}/programs.log" ]; then
  fail "git ran a hook that the configuration defines: $(cat "${work}/programs.log")"
fi
git -C "${tree}" config --unset hook.logger.event
git -C "${tree}" config --unset hook.logger.command

exit "${status}"
