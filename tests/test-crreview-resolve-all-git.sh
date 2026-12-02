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

exit "${status}"
