#!/bin/sh

# Tests that `git-remove-branch-directory` removes a clone whose only commits
# that no remote-tracking ref or tag holds are on local copies of GitHub pull
# requests' last commits, such as `refs/pr/123`, when GitHub holds those
# commits, and refuses otherwise.
#
# Usage:
#   tests/test-git-remove-branch-directory-pull-refs.sh
#
# The exit status is 0 if all tests pass, 1 otherwise.
#
# A fake `gh` stands in for GitHub, and `url.BASE.insteadOf` maps the GitHub
# URLs to local repositories, so the test needs no network.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMMAND="${TESTS_DIR}/../git-remove-branch-directory"

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"

status=0

fail() {
  echo "${SCRIPT_NAME}: FAIL: $*" >&2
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

# The repository that stands in for GitHub's someone/proj, which holds the
# pull requests, and the one that stands in for me/proj, a fork of it that
# the clones' `origin` names.  The fork has no pull requests.
github="${work}/github.git"
fork="${work}/fork.git"

# The fake `gh`.  `gh repo view` prints the upstream repository of every
# repository, someone/proj, and its default branch, main.  `gh api` for the
# pull requests of someone/proj prints ${FAKE_GH_PULLS}, the lines that the
# real `gh` would print after applying the `--jq` filter, and for those of
# any other repository prints nothing.  `gh api` for a comparison of two
# commits prints the comparison's status, which it computes in ${github},
# and fails if ${github} lacks either commit, as GitHub does.  All fail if
# ${FAKE_GH_FAIL} is non-empty.  Each call's arguments are appended to
# ${work}/gh.log.
mkdir -p "${work}/bin"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
if [ -n "\${FAKE_GH_FAIL}" ]; then exit 1; fi
case "\$1 \$2" in
  'repo view') echo 'someone/proj main' ;;
  'api -X')
    case "\$4" in
      repos/someone/proj/pulls) if [ -n "\${FAKE_GH_PULLS}" ]; then printf '%s\n' "\${FAKE_GH_PULLS}"; fi ;;
      */pulls) ;;
      */compare/*)
        basehead="\${4##*/compare/}"
        base="\${basehead%...*}"
        head="\${basehead#*...}"
        git --git-dir="${github}" cat-file -e "\${base}^{commit}" 2> /dev/null \\
          && git --git-dir="${github}" cat-file -e "\${head}^{commit}" 2> /dev/null \\
          || exit 1
        if [ "\${base}" = "\${head}" ]; then
          echo identical
        elif git --git-dir="${github}" merge-base --is-ancestor "\${base}" "\${head}"; then
          echo ahead
        elif git --git-dir="${github}" merge-base --is-ancestor "\${head}" "\${base}"; then
          echo behind
        else
          echo diverged
        fi
        ;;
      *) exit 1 ;;
    esac
    ;;
  *) exit 1 ;;
esac
EOF
chmod +x "${work}/bin/gh"
PATH="${work}/bin:${PATH}"
export PATH

git init -q --bare -b main "${github}"
git config --global "url.${github}.insteadOf" 'https://github.com/someone/proj'
git clone -q "${github}" "${work}/seed" 2> /dev/null
echo "hello" > "${work}/seed/file.txt"
git -C "${work}/seed" add file.txt
git -C "${work}/seed" commit -q -m "Initial commit"
git -C "${work}/seed" push -q origin main
git clone -q --bare "${github}" "${fork}"
git config --global "url.${fork}.insteadOf" 'https://github.com/me/proj'

## Usage: make_pull NUMBER
## Makes pull request NUMBER in ${github}:  commits a new file on a new
## branch from `main` and keeps the commit in `refs/pull/NUMBER/head`, as
## GitHub does.  The branch itself is not pushed, as after the pull request's
## branch is deleted.  Prints the pull request's last commit.
make_pull() {
  git -C "${work}/seed" checkout -q -b "pull-$1" main
  echo "pull $1" > "${work}/seed/pull-$1.txt"
  git -C "${work}/seed" add "pull-$1.txt"
  git -C "${work}/seed" commit -q -m "Pull request $1"
  git -C "${work}/seed" push -q origin "HEAD:refs/pull/$1/head"
  git -C "${work}/seed" checkout -q main
  git -C "${work}/seed" rev-parse "pull-$1"
}

## Usage: extend_pull NUMBER
## Adds a commit to pull request NUMBER, as a later push to its branch does.
## Prints the pull request's new last commit.
extend_pull() {
  git -C "${work}/seed" checkout -q "pull-$1"
  echo "more" >> "${work}/seed/pull-$1.txt"
  git -C "${work}/seed" commit -q -a -m "More for pull request $1"
  git -C "${work}/seed" push -q origin "HEAD:refs/pull/$1/head"
  git -C "${work}/seed" checkout -q main
  git -C "${work}/seed" rev-parse "pull-$1"
}

## Usage: make_clone NAME
## Clones the fork me/proj into ${work}/NAME, whose `origin` is the fork's
## GitHub URL.
make_clone() {
  git clone -q 'https://github.com/me/proj' "${work}/$1"
}

## Usage: fetch_pull NAME NUMBER REF
## Fetches the last commit of pull request NUMBER of someone/proj into the
## ref REF of the clone ${work}/NAME, as a reviewer does.
fetch_pull() {
  git -C "${work}/$1" fetch -q 'https://github.com/someone/proj' "+refs/pull/$2/head:$3"
}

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

## Usage: check_removed DESCRIPTION NAME
## Checks that the clone ${work}/NAME is gone.
check_removed() {
  if [ -e "${work}/$2" ]; then
    fail "$1: ${work}/$2 was not removed"
  fi
}

## Usage: check_kept DESCRIPTION NAME COUNT
## Checks that the clone ${work}/NAME still exists and that the last command
## refused to remove it for COUNT commits that no ref holds.
check_kept() {
  if [ ! -d "${work}/$2" ]; then
    fail "$1: ${work}/$2 was removed"
  fi
  if ! printf '%s\n' "${out}" \
    | grep -q -F -e "$3 commit(s) are on no remote-tracking ref or tag; re-run with --force-unpushed"; then
    fail "$1: the output does not report $3 commit(s): ${out}"
  fi
}

pull1="$(make_pull 1)"
pull2="$(make_pull 2)"
pull3="$(make_pull 3)"
pull4="$(make_pull 4)"
FAKE_GH_PULLS="1 ${pull1}
2 ${pull2}
3 ${pull3}
4 ${pull4}"
export FAKE_GH_PULLS

# The pull requests of the fork's parent, which no remote names, hold the
# commits of refs named in several ways.
make_clone same
fetch_pull same 1 refs/pr/1
fetch_pull same 2 refs/prs/2
fetch_pull same 3 refs/pull/origin/3
fetch_pull same 4 refs/pull/4/head
if [ "$(git -C "${work}/same" rev-list --count --all --not --remotes --tags)" -ne 4 ]; then
  fail "the setup: the clone same does not hold 4 commits that no remote-tracking ref holds"
fi
: > "${work}/gh.log"
run_command "copies of pull requests' last commits" 0 "${work}/same"
check_removed "copies of pull requests' last commits" same
if ! grep -q -F 'repos/someone/proj/pulls' "${work}/gh.log"; then
  fail "copies of pull requests' last commits: gh was not asked about the pull requests of the fork's parent"
fi
if grep -q -F '/compare/' "${work}/gh.log"; then
  fail "copies of pull requests' last commits: gh was asked to compare commits that are identical"
fi

# A pull request that gained commits after the fetch still holds the
# fetched commit.  GitHub decides when the clone lacks the later commit.
make_clone stale
fetch_pull stale 1 refs/pr/1
pull1="$(extend_pull 1)"
FAKE_GH_PULLS="1 ${pull1}
2 ${pull2}
3 ${pull3}
4 ${pull4}"
: > "${work}/gh.log"
run_command 'a pull request with later commits' 0 "${work}/stale"
check_removed 'a pull request with later commits' stale
if ! grep -q -F '/compare/' "${work}/gh.log"; then
  fail "a pull request with later commits: gh was not asked to compare the commits"
fi

# The same, when the clone has the later commit too:  git decides.
make_clone stalelocal
fetch_pull stalelocal 1 refs/pull/1/head
git -C "${work}/stalelocal" update-ref refs/pr/1 'refs/pull/1/head~1'
: > "${work}/gh.log"
run_command 'a pull request with later commits that the clone has' 0 "${work}/stalelocal"
check_removed 'a pull request with later commits that the clone has' stalelocal
if grep -q -F '/compare/' "${work}/gh.log"; then
  fail "a pull request with later commits that the clone has: gh was asked to compare the commits"
fi

# A commit on top of a pull request's last commit is not on GitHub.
make_clone ontop
fetch_pull ontop 2 refs/pr/2
git -C "${work}/ontop" update-ref refs/pr/2 \
  "$(git -C "${work}/ontop" commit-tree -p refs/pr/2 -m 'Local work' 'refs/pr/2^{tree}')"
run_command 'a local commit on a copy of a pull request' 1 "${work}/ontop"
check_kept 'a local commit on a copy of a pull request' ontop 1

# A pull request whose branch was force-pushed after the fetch no longer
# holds the fetched commit.
make_clone forced
fetch_pull forced 3 refs/pr/3
git -C "${work}/seed" checkout -q -B pull-3 main
echo "replaced" > "${work}/seed/pull-3.txt"
git -C "${work}/seed" add pull-3.txt
git -C "${work}/seed" commit -q -m "Replaced pull request 3"
git -C "${work}/seed" push -q -f origin "HEAD:refs/pull/3/head"
git -C "${work}/seed" checkout -q main
FAKE_GH_PULLS="1 ${pull1}
2 ${pull2}
3 $(git -C "${work}/seed" rev-parse pull-3)
4 ${pull4}"
run_command 'a force-pushed pull request' 1 "${work}/forced"
check_kept 'a force-pushed pull request' forced 1

# A ref whose number names no pull request holds nothing.
make_clone nopull
fetch_pull nopull 4 refs/pr/99
run_command 'a ref whose number names no pull request' 1 "${work}/nopull"
check_kept 'a ref whose number names no pull request' nopull 1

# When GitHub cannot be asked, nothing is known, so the commits count.
make_clone failing
fetch_pull failing 4 refs/pr/4
FAKE_GH_FAIL=1
export FAKE_GH_FAIL
run_command 'a failing gh' 1 "${work}/failing"
check_kept 'a failing gh' failing 1
unset FAKE_GH_FAIL

if [ "${status}" -eq 0 ]; then
  echo "${SCRIPT_NAME}: all tests passed"
fi
exit "${status}"
