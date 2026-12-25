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
# the clones' `origin` names.  The fork has no pull requests, except as
# the tests near the end add.
github="${work}/github.git"
fork="${work}/fork.git"

# The fake `gh`.  `gh repo view` prints the upstream repository of every
# repository, someone/proj, and its default branch, main.  Every other use
# fails, as does `gh repo view` if ${FAKE_GH_FAIL} is non-empty.  Each
# call's arguments are appended to ${work}/gh.log.  The pull requests
# themselves are listed and fetched with git, from the refs
# `refs/pull/NUMBER/head` of the local repositories that stand in for
# GitHub's.
mkdir -p "${work}/bin"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
if [ -n "\${FAKE_GH_FAIL}" ]; then exit 1; fi
case "\$1 \$2" in
  'repo view') echo 'someone/proj main' ;;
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

make_pull 1 > /dev/null
make_pull 2 > /dev/null
make_pull 3 > /dev/null
make_pull 4 > /dev/null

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
if ! grep -q -F 'repo view github.com/me/proj' "${work}/gh.log"; then
  fail "copies of pull requests' last commits: gh was not asked about the fork's parent"
fi

# A pull request that gained commits after the fetch still holds the
# fetched commit.  The clone lacks the later commit, which is fetched.
make_clone stale
fetch_pull stale 1 refs/pr/1
extend_pull 1 > /dev/null
run_command 'a pull request with later commits' 0 "${work}/stale"
check_removed 'a pull request with later commits' stale

# The same, in a partial clone.  The command fetches the later commit from
# GitHub, within a time limit, rather than letting git fetch it from the
# promisor remote, which could prompt or hang.
make_pull 8 > /dev/null
make_clone partial
fetch_pull partial 8 refs/pr/8
extend_pull 8 > /dev/null
add_promisor_remote "${work}/partial" "${work}/promisor.log"
run_command 'a pull request with later commits, in a partial clone' 0 "${work}/partial"
check_removed 'a pull request with later commits, in a partial clone' partial
if [ -e "${work}/promisor.log" ]; then
  fail "a pull request with later commits, in a partial clone: git contacted the promisor remote"
fi

# The same, with a git that ignores `GIT_NO_LAZY_FETCH`.
make_pull 18 > /dev/null
make_clone partialold
fetch_pull partialold 18 refs/pr/18
extend_pull 18 > /dev/null
make_lazy_fetching_git "${work}/lazygit"
add_promisor_remote "${work}/partialold" "${work}/promisor-old.log"
saved_path="${PATH}"
PATH="${work}/lazygit:${PATH}"
run_command 'a pull request with later commits, in a partial clone, old git' 0 \
  "${work}/partialold"
PATH="${saved_path}"
check_removed 'a pull request with later commits, in a partial clone, old git' partialold
if [ -e "${work}/promisor-old.log" ]; then
  fail "a pull request with later commits, in a partial clone, old git: git contacted the promisor remote"
fi

# The same, when the clone has the later commit too.
make_clone stalelocal
fetch_pull stalelocal 1 refs/pull/1/head
git -C "${work}/stalelocal" update-ref refs/pr/1 'refs/pull/1/head~1'
run_command 'a pull request with later commits that the clone has' 0 "${work}/stalelocal"
check_removed 'a pull request with later commits that the clone has' stalelocal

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
run_command 'a force-pushed pull request' 1 "${work}/forced"
check_kept 'a force-pushed pull request' forced 1

# A ref whose number names no pull request holds nothing.
make_clone nopull
fetch_pull nopull 4 refs/pr/99
run_command 'a ref whose number names no pull request' 1 "${work}/nopull"
check_kept 'a ref whose number names no pull request' nopull 1

# Removing several clones of one project in one run asks GitHub about each
# repository once.
make_clone severala
fetch_pull severala 1 refs/pr/1
make_clone severalb
fetch_pull severalb 2 refs/pr/2
: > "${work}/gh.log"
run_command 'several clones' 0 "${work}/severala" "${work}/severalb"
check_removed 'several clones' severala
check_removed 'several clones' severalb
if [ "$(grep -c -F 'repo view github.com/me/proj' "${work}/gh.log")" -ne 1 ]; then
  fail "several clones: gh was not asked about the fork exactly once: $(cat -- "${work}/gh.log")"
fi

## Usage: make_fork_pull NUMBER [BRANCH]
## Makes pull request NUMBER in ${fork}, whose last commit is unrelated to
## that of pull request NUMBER of someone/proj.  If BRANCH is given, the
## commit is also pushed to the fork's branch BRANCH, so that a later clone
## has it.
make_fork_pull() {
  git -C "${work}/seed" checkout -q -b "fork-pull-$1" main
  echo "fork pull $1" > "${work}/seed/fork-pull-$1.txt"
  git -C "${work}/seed" add "fork-pull-$1.txt"
  git -C "${work}/seed" commit -q -m "Fork's pull request $1"
  git -C "${work}/seed" push -q "${fork}" "HEAD:refs/pull/$1/head"
  if [ -n "${2:-}" ]; then
    git -C "${work}/seed" push -q "${fork}" "HEAD:refs/heads/$2"
  fi
  git -C "${work}/seed" checkout -q main
}

# The fork, which is asked first, has a pull request with the same number
# but an unrelated last commit, which the clone lacks.  The parent's pull
# request still holds the copy.
make_pull 5 > /dev/null
make_fork_pull 5
make_clone samenumber
fetch_pull samenumber 5 refs/pr/5
run_command 'a pull request number in both repositories' 0 "${work}/samenumber"
check_removed 'a pull request number in both repositories' samenumber

# The same, when the clone has the fork's unrelated commit.
make_pull 6 > /dev/null
make_fork_pull 6 fork-6
make_clone samenumberlocal
fetch_pull samenumberlocal 6 refs/pr/6
run_command 'a pull request number in both repositories, with both commits' 0 "${work}/samenumberlocal"
check_removed 'a pull request number in both repositories, with both commits' samenumberlocal

# A pull request's last commit that cannot be fetched holds nothing, and the
# failure is reported.  A failing `git pack-objects` breaks the fetch but
# not the listing.
make_clone nofetch
fetch_pull nofetch 2 refs/pr/2
extend_pull 2 > /dev/null
git config --global uploadpack.packObjectsHook false
run_command 'a failing fetch' 1 "${work}/nofetch"
git config --global --unset uploadpack.packObjectsHook
check_kept 'a failing fetch' nofetch 1
if ! printf '%s\n' "${out}" | grep -q -F 'cannot fetch the last commits of pull requests of someone/proj'; then
  fail "a failing fetch: the output does not report the failure: ${out}"
fi

# When GitHub cannot be reached, nothing is known, so the commits count,
# and the failure is reported.
make_clone unreachable
fetch_pull unreachable 4 refs/pr/4
mv -- "${github}" "${github}.away"
run_command 'an unreachable GitHub' 1 "${work}/unreachable"
mv -- "${github}.away" "${github}"
check_kept 'an unreachable GitHub' unreachable 1
if ! printf '%s\n' "${out}" | grep -q -F 'cannot list the pull requests of someone/proj'; then
  fail "an unreachable GitHub: the output does not report the failure: ${out}"
fi

# Without gh's answer, the fork's parent is unknown, and the fork has no
# pull request 4, so the commits count.
make_clone failing
fetch_pull failing 4 refs/pr/4
FAKE_GH_FAIL=1
export FAKE_GH_FAIL
run_command 'a failing gh' 1 "${work}/failing"
check_kept 'a failing gh' failing 1
unset FAKE_GH_FAIL

# A repository with thousands of pull requests, and a clone with thousands of
# copies of them, as a clone of a large project that fetched every pull
# request has.  Either list is too large for an environment variable, which
# Linux limits to 128 KiB.  Every copy is of the last commit of pull
# request 7.
pull_7="$(make_pull 7)"
make_clone many
fetch_pull many 7 refs/pr/7
seq 1000 4999 | awk -v commit="${pull_7}" '{ print "create refs/pull/" $1 "/head", commit }' \
  | git -C "${github}" update-ref --stdin
seq 1000 4999 | awk -v commit="${pull_7}" '{ print "create refs/pr/" $1, commit }' \
  | git -C "${work}/many" update-ref --stdin
run_command 'thousands of pull requests' 0 "${work}/many"
check_removed 'thousands of pull requests' many

if [ "${status}" -eq 0 ]; then
  echo "${SCRIPT_NAME}: all tests passed"
fi
exit "${status}"
