#!/bin/sh

# Tests that `git-orphaned-branches` lists, and with --remove removes, a
# directory whose branch was never pushed from its clone, when a GitHub pull
# request from a branch of the same name landed with exactly the directory's
# HEAD; and that it lists no other directory whose branch was never pushed.
#
# Usage:
#   tests/test-git-orphaned-branches-landed-unpushed.sh
#
# The status code is 0 if all the tests pass, and nonzero otherwise.
#
# A fake `gh` stands in for GitHub, and `url.BASE.insteadOf` maps the
# remote's GitHub URL to a local repository, so the test needs no network.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
GIT_ORPHANED_BRANCHES="${TESTS_DIR}/../git-orphaned-branches"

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

# The fake `gh`.  `gh repo view` prints the base repository, "someone/proj",
# and its default branch, "main"; `gh api graphql` prints the lines that the
# real `gh` would print after applying the `--jq` filter:  "tip TIP", where
# TIP is ${FAKE_GH_TIP}, the tip of the default branch, or a commit that
# appears nowhere else if it is empty, followed by ${FAKE_GH_PRS}.  Both fail
# if ${FAKE_GH_FAIL} is non-empty; only `gh api graphql` fails if
# ${FAKE_GH_GRAPHQL_FAIL} is non-empty.
mkdir -p "${work}/bin"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
if [ -n "\${FAKE_GH_FAIL}" ]; then exit 1; fi
case "\$1 \$2" in
  'repo view') printf '%s\n' 'someone/proj main' ;;
  'api graphql')
    if [ -n "\${FAKE_GH_GRAPHQL_FAIL}" ]; then exit 1; fi
    printf 'tip %s\n' "\${FAKE_GH_TIP:-ffffffffffffffffffffffffffffffffffffffff}"
    if [ -n "\${FAKE_GH_PRS}" ]; then printf '%s\n' "\${FAKE_GH_PRS}"; fi
    ;;
  *) exit 1 ;;
esac
EOF
chmod +x "${work}/bin/gh"
PATH="${work}/bin:${PATH}"
export PATH

# The remote's `main` ends with ${merge}, the commit that squash-merging the
# pull request from branch `feature` created.  ${last}, the pull request's last
# commit, is the remote's `refs/pull/7/head`, as on GitHub.  The remote has no
# branch `feature`.
git init -q --bare -b main "${work}/remote.git"
git config --global "url.${work}/remote.git.insteadOf" 'https://github.com/someone/proj'
git clone -q "${work}/remote.git" "${work}/seed" 2> /dev/null
echo "hello" > "${work}/seed/file.txt"
git -C "${work}/seed" add file.txt
git -C "${work}/seed" commit -q -m "Initial commit"
echo "feature" >> "${work}/seed/file.txt"
git -C "${work}/seed" commit -q -a -m "Feature"
last="$(git -C "${work}/seed" rev-parse HEAD)"
git -C "${work}/seed" commit -q --amend -m "Feature (#7)"
merge="$(git -C "${work}/seed" rev-parse HEAD)"
git -C "${work}/seed" push -q origin main "${last}:refs/pull/7/head"

mkdir -p "${work}/scan"
dir="${work}/scan/proj-branch-feature"

# Usage: make_dir COMMIT
# Makes ${dir} a clone whose branch `feature`, which has no upstream
# configuration, is at COMMIT.
make_dir() {
  rm -rf "${dir}"
  git clone -q 'https://github.com/someone/proj' "${dir}"
  git -C "${dir}" fetch -q origin refs/pull/7/head
  git -C "${dir}" checkout -q -b feature "$1"
  printf '%s\n' '/build/' > "${dir}/.git/info/exclude"
  if [ -n "$(git -C "${dir}" config --get branch.feature.remote)" ]; then
    fail "the branch has upstream configuration"
  fi
}

# Usage: scan [FAKE_GH_NAME=VALUE]... [ARGUMENT]...
# Runs git-orphaned-branches in ${work}/scan with the ARGUMENTs and with the
# environment variables FAKE_GH_NAME set, putting its standard output in
# ${out}, its standard error in ${err}, and its status in ${scan_status}.
scan() {
  out="$(scan_run "$@")"
  scan_status=$?
  err="$(cat "${work}/err")"
}

# Usage: scan_run [FAKE_GH_NAME=VALUE]... [ARGUMENT]...
# A helper for `scan`, which runs it in a subshell, so that the variables that
# it exports do not outlive the scan.
scan_run() {
  cd "${work}/scan" || return 1
  while [ "$#" -gt 0 ]; do
    case "$1" in
      FAKE_GH_*=*)
        # shellcheck disable=SC2163 # $1 is NAME=VALUE, not a name.
        export "$1"
        shift
        ;;
      *) break ;;
    esac
  done
  "${GIT_ORPHANED_BRANCHES}" "$@" 2> "${work}/err"
}

# Usage: expect_listed DESCRIPTION [FAKE_GH_NAME=VALUE]...
expect_listed() {
  expect_description="$1"
  shift
  scan "$@"
  [ "${scan_status}" -eq 0 ] || fail "status ${scan_status} ${expect_description}: [${err}]"
  [ "${out}" = "${dir}" ] || fail "listed [${out}] rather than ${dir} ${expect_description}: [${err}]"
}

# Usage: expect_not_listed DESCRIPTION [FAKE_GH_NAME=VALUE]...
expect_not_listed() {
  expect_description="$1"
  shift
  scan "$@"
  [ "${scan_status}" -eq 0 ] || fail "status ${scan_status} ${expect_description}: [${err}]"
  [ -z "${out}" ] || fail "listed [${out}] ${expect_description}"
}

pr_merge="b0 someone/proj ${last} ${merge}"
other="0123456789012345678901234567890123456789"

make_dir "${merge}"
expect_listed "at the merge commit of a merged pull request" FAKE_GH_PRS="${pr_merge}"
expect_listed "at the merge commit, with an older merged pull request" \
  FAKE_GH_PRS="b0 someone/proj ${other} ${other}
${pr_merge}"
expect_listed "at the merge commit, with a repository name in another case" \
  FAKE_GH_PRS="b0 Someone/Proj ${last} ${merge}"
mkdir -p "${dir}/build"
echo "output" > "${dir}/build/out.txt"
expect_listed "with an ignored file" FAKE_GH_PRS="${pr_merge}"
expect_not_listed "with no merged pull request" FAKE_GH_PRS=''
expect_not_listed "when the pull request's commits differ" \
  FAKE_GH_PRS="b0 someone/proj ${other} ${other}"
expect_not_listed "when the pull request is from another repository" \
  FAKE_GH_PRS="b0 other/proj ${last} ${merge}"
expect_not_listed "when the pull request's head repository is gone" \
  FAKE_GH_PRS="b0 - ${last} ${merge}"
expect_not_listed "when GitHub cannot be asked" FAKE_GH_PRS="${pr_merge}" FAKE_GH_FAIL=1
expect_not_listed "when the GraphQL query fails" FAKE_GH_PRS="${pr_merge}" \
  FAKE_GH_GRAPHQL_FAIL=1
expect_not_listed "at the merge commit, while it is the tip of the default branch" \
  FAKE_GH_PRS="${pr_merge}" FAKE_GH_TIP="${merge}"

echo "new" > "${dir}/new.txt"
expect_not_listed "with an untracked file" FAKE_GH_PRS="${pr_merge}"
rm -f "${dir}/new.txt"
echo "changed" >> "${dir}/file.txt"
expect_not_listed "with an uncommitted change" FAKE_GH_PRS="${pr_merge}"
git -C "${dir}" checkout -q -- file.txt

git -C "${work}/seed" push -q origin "main:refs/heads/feature"
expect_not_listed "when the remote has the branch" FAKE_GH_PRS="${pr_merge}"
git -C "${work}/seed" push -q origin ":refs/heads/feature"

# `remote.origin.pushurl` names another repository, which has the branch,
# although the repository that the remote fetches from does not.  `git push`
# updates that other repository, so the branch might be someone else's work in
# progress.  The remote's URL still names the head repository on GitHub.
git init -q --bare -b main "${work}/push.git"
git -C "${work}/seed" push -q "${work}/push.git" "main:refs/heads/feature"
git -C "${dir}" config remote.origin.pushurl "${work}/push.git"
expect_not_listed "when the repository at the push URL has the branch" \
  FAKE_GH_PRS="${pr_merge}"
git -C "${dir}" config --unset remote.origin.pushurl

make_dir "${last}"
expect_listed "at the last commit of a merged pull request" FAKE_GH_PRS="${pr_merge}"
expect_listed "at the last commit, while the merge commit is the tip of the default branch" \
  FAKE_GH_PRS="${pr_merge}" FAKE_GH_TIP="${merge}"

# With --remove, a directory at the last commit is removed.
scan FAKE_GH_PRS="${pr_merge}" --remove
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} with --remove at the last commit: [${err}]"
[ ! -e "${dir}" ] || fail "did not remove ${dir} at the last commit: [${err}]"

make_dir "${merge}"
echo "more" >> "${dir}/file.txt"
git -C "${dir}" commit -q -a -m "More"
expect_not_listed "with a commit after the merge commit" FAKE_GH_PRS="${pr_merge}"

# With --remove, the directory is removed.
make_dir "${merge}"
scan FAKE_GH_PRS="${pr_merge}" --remove
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} with --remove: [${err}]"
[ -z "${out}" ] || fail "printed [${out}] with --remove"
[ ! -e "${dir}" ] || fail "did not remove ${dir}: [${err}]"

# With --remove, a directory that holds another reported directory is
# removed after the one that it holds.  The outer directory's branch was
# deleted in the remote; the inner one is the directory of a landed pull
# request.
outer="${work}/scan/proj-branch-outer"
git -C "${work}/seed" push -q origin "main:refs/heads/outer"
git clone -q -b outer 'https://github.com/someone/proj' "${outer}"
git -C "${work}/seed" push -q origin ":refs/heads/outer"
printf '%s\n' '/proj-branch-feature/' > "${outer}/.git/info/exclude"
dir="${outer}/proj-branch-feature"
make_dir "${merge}"
scan FAKE_GH_PRS="${pr_merge}"
expected="${outer}
${dir}"
[ "${out}" = "${expected}" ] || fail "listed [${out}] rather than [${expected}]: [${err}]"
scan FAKE_GH_PRS="${pr_merge}" --remove
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} with nested directories: [${err}]"
[ ! -e "${outer}" ] || fail "did not remove ${outer}: [${err}]"

exit "${status}"
