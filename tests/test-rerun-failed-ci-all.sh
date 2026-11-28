#!/bin/sh

# Tests that `rerun-failed-ci-all` runs `rerun-failed-ci` once for each open
# pull request that is checked out in a working copy directory, and in no
# other directory.
#
# Usage:
#   tests/test-rerun-failed-ci-all.sh
#
# The status code is 0 if all the tests pass, and nonzero otherwise.
#
# A fake `gh` stands in for GitHub, and a copy of this package whose
# `rerun-failed-ci` is a fake stands in for the CI services, so the test needs
# no network.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"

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

# The fake `gh repo view` reports that someone/outer is a repository and that
# someone/proj is a repository whose fork is me/proj; the default branch of
# each is "main".  The fake `gh pr list -R github.com/BASE --head BRANCH`
# prints, as the real one would after applying the `--jq` filter, the lines
# of ${work}/prs/BRANCH, which describe the open pull requests whose head
# branch, in any repository, is BRANCH.  It fails, printing the contents of
# ${work}/prs/BRANCH.error, if that file exists, and it fails if its
# repository is not named with its host, which would let ${GH_REPO} choose
# the repository.  Each call's arguments are appended to ${work}/gh.log.
mkdir -p "${work}/bin" "${work}/prs"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
case "\$1 \$2" in
  'repo view')
    case "\$3" in
      github.com/someone/outer) echo "someone/outer main" ;;
      github.com/someone/proj | github.com/me/proj) echo "someone/proj main" ;;
      *) exit 1 ;;
    esac
    ;;
  'pr list')
    case "\$3 \$4 \$5" in
      '-R github.com/'*' --head') ;;
      *)
        echo "unexpected arguments: \$*" >&2
        exit 1
        ;;
    esac
    branch="\$6"
    if [ -f "${work}/prs/\${branch}.error" ]; then
      cat "${work}/prs/\${branch}.error" >&2
      exit 1
    fi
    if [ -f "${work}/prs/\${branch}" ]; then
      cat "${work}/prs/\${branch}"
    fi
    ;;
  *) exit 1 ;;
esac
EOF
chmod +x "${work}/bin/gh"
PATH="${work}/bin:${PATH}"
export PATH

# A copy of this package whose `rerun-failed-ci` is a fake.  The fake appends
# the name of its directory and its arguments to ${work}/runs.log, and prints
# a message.  If the directory's name ends in "-fails", it fails.
pkg="${work}/pkg"
mkdir -p "${pkg}"
cp "${TESTS_DIR}"/../*.sh "${TESTS_DIR}/../rerun-failed-ci-all" "${pkg}/"
cat > "${pkg}/rerun-failed-ci" << EOF
#!/bin/sh
dir="\$(basename -- "\$(pwd)")"
echo "\${dir}" "\$@" >> "${work}/runs.log"
echo "rerun-failed-ci: examining in \${dir}"
case "\${dir}" in
  *-fails) exit 1 ;;
esac
exit 0
EOF
chmod +x "${pkg}/rerun-failed-ci"
RERUN_FAILED_CI_ALL="${pkg}/rerun-failed-ci-all"

# The directory that holds the working copy directories is itself a clone,
# whose branch has an open pull request, so that an ordinary directory in it
# is inside a working tree with a pull request.
scan="${work}/scan"
git init -q -b outer "${scan}"
git -C "${scan}" remote add origin https://github.com/someone/outer
git -C "${scan}" commit -q --allow-empty -m "Outer commit"

# Usage: make_clone NAME BRANCH [ORG]
# Creates a clone ${scan}/NAME, whose remote is ORG's repository proj on
# GitHub (by default, someone's), and whose current branch is BRANCH.
make_clone() {
  git init -q -b "$2" "${scan}/$1"
  git -C "${scan}/$1" remote add origin "https://github.com/${3:-someone}/proj"
  git -C "${scan}/$1" commit -q --allow-empty -m "Commit of $1"
}

make_clone proj main
make_clone proj-branch-feature feature
make_clone proj-branch-landed landed
make_clone proj-branch-feature-copy feature
make_clone proj-branch-other-fails other
make_clone proj-branch-detached detached
git -C "${scan}/proj-branch-detached" checkout -q --detach
make_clone proj-branch-theirs theirs
make_clone proj-branch-broken broken
make_clone proj-local local
git -C "${scan}/proj-local" remote remove origin
# A clone of the upstream repository on a branch of the same name as a pull
# request's head branch in the fork.
make_clone proj-branch-forked forked
make_clone proj-fork-me-branch-forked forked me
# Two directories hold the same pull request.  "Zed-dup" precedes
# "alpha-dup" in the C locale's order, but not in the order of a locale such
# as en_US.UTF-8.
make_clone Zed-dup dup
make_clone alpha-dup dup
git -C "${scan}/proj" worktree add -q -b wt "${scan}/proj-branch-wt"
ln -s proj-branch-feature "${scan}/link-to-feature"
mkdir "${scan}/plain"
make_clone .hidden hidden

# Usage: open_pr BRANCH OWNER AUTHOR NUMBER
# Records the open pull request NUMBER, which AUTHOR opened, from OWNER's
# branch BRANCH.
open_pr() {
  echo "$2 $3 0000000000000000000000000000000000000000 https://github.com/someone/proj/pull/$4" \
    >> "${work}/prs/$1"
}
open_pr feature someone me 1
open_pr other someone me 3
open_pr wt someone me 4
open_pr detached someone me 5
# A detached HEAD would be mistaken for a branch named "HEAD".
open_pr HEAD someone me 15
open_pr hidden someone me 6
echo "someone me 0000000000000000000000000000000000000000 https://github.com/someone/outer/pull/7" \
  > "${work}/prs/outer"
open_pr theirs someone alice 8
open_pr local someone me 10
open_pr forked me me 11
open_pr main someone me 13
open_pr dup someone me 14
echo "HTTP 502: Bad Gateway" > "${work}/prs/broken.error"

# A locale whose order differs from the C locale's, if one is installed.
locale="$(locale -a 2> /dev/null | grep -i -x -m 1 'en_US\.utf-*8')"

# A run in each directory that holds an open pull request, once per pull
# request, despite failures, including a pull request that someone else
# opened.
: > "${work}/runs.log"
if output="$(CDPATH='' cd -- "${scan}" \
  && LC_ALL="${locale}" GH_REPO=someone/outer "${RERUN_FAILED_CI_ALL}" < /dev/null 2>&1)"; then
  fail "the exit status is 0 although a rerun-failed-ci run failed"
fi
expected="Zed-dup https://github.com/someone/proj/pull/14
proj-branch-feature https://github.com/someone/proj/pull/1
proj-branch-other-fails https://github.com/someone/proj/pull/3
proj-branch-theirs https://github.com/someone/proj/pull/8
proj-branch-wt https://github.com/someone/proj/pull/4
proj-fork-me-branch-forked https://github.com/someone/proj/pull/11"
if [ "$(cat "${work}/runs.log")" != "${expected}" ]; then
  fail "the runs are:
$(cat "${work}/runs.log")
not:
${expected}"
fi
case "${output}" in
  *"skipping proj-branch-feature-copy, whose pull request https://github.com/someone/proj/pull/1 is also in proj-branch-feature"*) ;;
  *) fail "the output does not report the duplicate pull request: ${output}" ;;
esac
case "${output}" in
  *"skipping alpha-dup, whose pull request https://github.com/someone/proj/pull/14 is also in Zed-dup"*) ;;
  *) fail "the output does not report the duplicate in locale order: ${output}" ;;
esac
case "${output}" in
  *"cannot find the pull request of proj-branch-broken:
HTTP 502: Bad Gateway"*) ;;
  *) fail "the output does not report the failure of gh: ${output}" ;;
esac
case "${output}" in
  *"cannot find the pull request of proj-local"*) fail "a clone without a GitHub remote is reported: ${output}" ;;
esac
case "${output}" in
  *"rerun-failed-ci failed in:
proj-branch-other-fails"*) ;;
  *) fail "the output does not report the failed run: ${output}" ;;
esac
case "${output}" in
  *"===== proj-branch-feature: https://github.com/someone/proj/pull/1
rerun-failed-ci: examining in proj-branch-feature"*) ;;
  *) fail "the output of a run is not preceded by its header: ${output}" ;;
esac
if grep -q -- '--head main' "${work}/gh.log"; then
  fail "the pull requests of the default branch were queried"
fi

# -C, --dry-run, and --max-attempts, which are passed to rerun-failed-ci.
rm -rf "${scan}/proj-branch-other-fails" "${work}/prs/broken.error"
: > "${work}/runs.log"
if ! output="$("${RERUN_FAILED_CI_ALL}" --dry-run --max-attempts=5 -C "${scan}" 2>&1)"; then
  fail "the exit status is nonzero although every run succeeded: ${output}"
fi
expected="Zed-dup --dry-run --max-attempts 5 https://github.com/someone/proj/pull/14
proj-branch-feature --dry-run --max-attempts 5 https://github.com/someone/proj/pull/1
proj-branch-theirs --dry-run --max-attempts 5 https://github.com/someone/proj/pull/8
proj-branch-wt --dry-run --max-attempts 5 https://github.com/someone/proj/pull/4
proj-fork-me-branch-forked --dry-run --max-attempts 5 https://github.com/someone/proj/pull/11"
if [ "$(cat "${work}/runs.log")" != "${expected}" ]; then
  fail "with -C and options, the runs are:
$(cat "${work}/runs.log")
not:
${expected}"
fi

# Usage errors.
for args in "--max-attempts 0" "--max-attempts x" "--max-attempts=" "--bogus" "-C"; do
  # shellcheck disable=SC2086 # split the arguments
  "${RERUN_FAILED_CI_ALL}" ${args} > /dev/null 2>&1
  if [ "$?" -ne 2 ]; then
    fail "the exit status for the arguments \"${args}\" is not 2"
  fi
done
output="$("${RERUN_FAILED_CI_ALL}" -C "${work}/no-such-dir" 2>&1)"
if [ "$?" -ne 2 ]; then
  fail "the exit status for a nonexistent directory is not 2"
fi
case "${output}" in
  *"cannot change to directory ${work}/no-such-dir"*) ;;
  *) fail "the message for a nonexistent directory does not name it: ${output}" ;;
esac

exit "${status}"
