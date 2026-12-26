#!/bin/sh

# Tests that `git-orphaned-branches` warns about, and does not list or remove,
# a directory whose branch still exists in the remote but whose GitHub pull
# requests are all closed or merged.
#
# Usage:
#   tests/test-git-orphaned-branches-closed-prs.sh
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

# The fake `gh`.  `gh repo view` prints the base repository, which is
# ${FAKE_GH_PARENT} or, if that is empty, the repository itself, and the
# default branch, ${FAKE_GH_DEFAULT} or "main"; `gh api graphql` runs
# fake-gh-superseded for a query of pull requests' comments or of the states
# of issues and pull requests, prints ${FAKE_GH_DEPENDENTS} for a query of the
# open pull requests whose base is a branch (and fails if it is "fail"), and
# prints ${FAKE_GH_PRS} for any other query; and
# any other `gh api` prints ${FAKE_GH_REST}, the lines that the real `gh`
# would print after applying the `--jq` filter.  In a line of
# ${FAKE_GH_PRS} or ${FAKE_GH_REST}, the field "@" says that the pull
# request's last commit is the commit that the remote branch names now, and
# the fake `gh` replaces it with that commit.  The branch is the one that the
# line's alias, such as "b0", names in the arguments, as in "b0=feature", or,
# for a line of the REST API, whose alias is "-", the one that the argument
# "head=OWNER:BRANCH" names.  All fail if ${FAKE_GH_FAIL} is non-empty.  Each call's arguments are appended to ${work}/gh.log.  The
# test of an option among the arguments is literal, but enough for the calls
# that git-orphaned-branches makes.
mkdir -p "${work}/bin"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
resolve_last() {
  while IFS= read -r line; do
    case "\${line}" in
      *' @ '*)
        alias="\${line%% *}"
        branch=''
        for arg in "\$@"; do
          case "\${alias} \${arg}" in
            "\${alias} \${alias}="*) branch="\${arg#*=}" ;;
            '- head='*:*) branch="\${arg#*:}" ;;
          esac
        done
        last="\$(git -C "${work}/remote.git" rev-parse --verify --quiet "refs/heads/\${branch}")" \
          || last=0000000000000000000000000000000000000000
        line="\${line% @ *} \${last} \${line##* @ }"
        ;;
    esac
    printf '%s\n' "\${line}"
  done
}
if [ -n "\${FAKE_GH_FAIL}" ]; then exit 1; fi
case "\$1 \$2" in
  'repo view') printf '%s %s\n' "\${FAKE_GH_PARENT:-someone/proj}" "\${FAKE_GH_DEFAULT:-main}" ;;
  'api graphql')
    case "\$*" in
      *'comments('* | *issueOrPullRequest*) exec "${TESTS_DIR}/fake-gh-superseded" "\$@" ;;
      *baseRefName*)
        if [ "\${FAKE_GH_DEPENDENTS}" = fail ]; then exit 1; fi
        printf '%s\n' "\${FAKE_GH_DEPENDENTS}"
        exit 0
        ;;
    esac
    if [ -n "\${FAKE_GH_PRS}" ]; then printf '%s\n' "\${FAKE_GH_PRS}" | resolve_last "\$@"; fi
    ;;
  'api -X') if [ -n "\${FAKE_GH_REST}" ]; then printf '%s\n' "\${FAKE_GH_REST}" | resolve_last "\$@"; fi ;;
  *) exit 1 ;;
esac
EOF
chmod +x "${work}/bin/gh"
PATH="${work}/bin:${PATH}"
export PATH

git init -q --bare -b main "${work}/remote.git"
git config --global "url.${work}/remote.git.insteadOf" 'https://github.com/someone/proj'
git clone -q "${work}/remote.git" "${work}/seed" 2> /dev/null
echo "hello" > "${work}/seed/file.txt"
git -C "${work}/seed" add file.txt
git -C "${work}/seed" commit -q -m "Initial commit"
git -C "${work}/seed" push -q origin main main:refs/heads/feature main:refs/heads/feature2

mkdir -p "${work}/scan"
dir="${work}/scan/proj-branch-feature"
git clone -q -b feature 'https://github.com/someone/proj' "${dir}"
if [ "$(git -C "${dir}" config --get remote.origin.url)" != 'https://github.com/someone/proj' ]; then
  fail "the clone's configured URL is not the GitHub URL"
fi

# Prints the lines of ${FAKE_GH_PRS} for the branch whose GraphQL alias is
# $1:  "viewer me", which says that the user's GitHub login is "me"; then one
# "ALIAS MORE STATE NUMBER AUTHOR LAST HEAD" for each
# "STATE NUMBER HEAD [AUTHOR [LAST]]" argument after $2, where AUTHOR
# defaults to "me" and LAST, the pull request's last commit, defaults to "@",
# which the fake `gh` replaces with the commit that the remote branch names;
# and then "ALIAS MORE END", where MORE is $2.
prs() {
  prs_alias="$1"
  prs_more="$2"
  shift 2
  echo 'viewer me'
  for prs_pr in "$@"; do
    # shellcheck disable=SC2086 # Split the argument into its fields.
    set -- ${prs_pr}
    printf '%s %s %s %s %s %s %s\n' "${prs_alias}" "${prs_more}" "$1" "$2" "${4:-me}" "${5:-@}" "$3"
  done
  printf '%s %s END\n' "${prs_alias}" "${prs_more}"
}

# Usage: scan [FAKE_GH_NAME=VALUE]... [ARGUMENT]...
# Runs git-orphaned-branches in ${work}/scan with the ARGUMENTs and with the
# environment variables FAKE_GH_NAME set, putting its standard output in
# ${out} and its standard error in ${err}.  The variables are arguments,
# not assignments that precede the call, because some shells, such as bash in
# POSIX mode, which is /bin/sh on macOS, keep such assignments after a
# function returns.
scan() {
  out="$(scan_run "$@")"
  scan_status=$?
  err="$(cat "${work}/err")"
}

# Usage: scan_run [FAKE_GH_NAME=VALUE]... [ARGUMENT]...
# A helper for `scan`, which runs it in a subshell, so that the variables that
# it exports do not outlive the scan:  does the work of `scan`, except that it
# prints the standard output, and writes the standard error to ${work}/err.
# This is a function, rather than code in the command substitution of `scan`,
# because bash 3.2, which is /bin/sh on macOS, ends a command substitution at
# the ")" of a `case` pattern within it.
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

# Every pull request is the user's and was closed without landing:  a
# one-line entry in a warning, and nothing listed.
closed_header="git-orphaned-branches: warning: not listing these directories, whose branches still exist in their remotes, although every pull request from each was closed without landing:"
scan FAKE_GH_PARENT='upstream/proj' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'MERGED 9 upstream/proj')"
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} with closed pull requests"
[ -z "${out}" ] || fail "listed [${out}] with closed pull requests"
[ "${err}" = "${closed_header}
  ${dir}  (upstream/proj #7)" ] || fail "unexpected warning with closed pull requests: [${err}]"
if ! grep -q -F -- 'owner=upstream -f name=proj -f b0=feature' "${work}/gh.log"; then
  fail "gh api graphql did not ask the parent repository: $(cat "${work}/gh.log")"
fi
# Every query names github.com, whatever ${GH_HOST} says.
if ! grep -q -F -- 'repo view github.com/someone/proj ' "${work}/gh.log" \
  || ! grep '^api graphql' "${work}/gh.log" | grep -q -F -- '--hostname github.com'; then
  fail "gh was not told the host github.com: $(cat "${work}/gh.log")"
fi

# No pull request was merged, so the warning gives no commands, though the
# directory matches the remote branch:  `git-remove-branch-directory` would
# refuse to remove a directory that held the only copy of the work.
case "${err}" in
  *"to delete the remote branch"*) fail "removal commands for a pull request closed without landing: [${err}]" ;;
esac

# A pull request was merged, and the directory matches the remote branch, so
# the warning gives the commands that delete both.  The deletion holds a lease
# on the directory's HEAD.
head="$(git -C "${dir}" rev-parse HEAD)"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'MERGED 8 someone/proj')"
case "${err}" in
  *"; to delete the remote branch and then the directory, run the following (the second command refuses if the directory would then hold the only copy of some work):
  git -C ${dir} push --force-with-lease=refs/heads/feature:${head} origin --delete refs/heads/feature
  git-remove-branch-directory ${dir}") ;;
  *) fail "no removal commands for a directory that matches the remote branch: [${err}]" ;;
esac

# Usage: pull_json NUMBER AUTHOR BODY [COMMENT-AUTHOR ASSOCIATION COMMENT-BODY]...
# Prints a JSON object for ${FAKE_GH_PULLS_JSON}, as fake-gh-superseded does.
pull_json() {
  "${TESTS_DIR}/fake-gh-superseded" --pull-json "$@"
}

# The texts of a description or a comment that say that #9 supersedes the
# pull request, one per line.
superseding_texts='Superseded by #9, which makes the same change based on main.
superseded by #0009
**Superseded by PR #9**
Superseded by: pull request https://github.com/someone/proj/pull/9
Superseded by [#9](https://github.com/someone/proj/pull/9).
Superseded by <http://www.github.com/someone/proj/pull/9/files>
  Superseded by https://github.com/SomeOne/Proj/issues/9
Superseded by SomeOne/Proj#9
Replaced by #9, which makes the same change on top of #4 alone.
Closing in favor of #9, which fixes the same problem.
Closed in favour of #9
I am closing this pull request in favor of #9, which fixes the bug everywhere.
I'"'"'m closing this in favor of #9.
**Closing this PR in favor of #9.**'

# The texts that do not say that #9 supersedes the pull request.
other_texts='This is not superseded by #9; #9 only fixes the documentation.
#5 was superseded by #9.
> Superseded by #9
Superseded by other/proj#9
Superseded by https://github.com/other/proj/pull/9
Superseded by [this pull request](https://github.com/someone/proj/pull/9)
Superseded by #99999999999
#5 was replaced by #9.
We are closing in favor of #9.
Closing because #9 replaced this pull request.
replaced by #9 in the parser.
closed in favor of #9 last year.'

if ! command -v jq > /dev/null 2>&1; then
  echo "${SCRIPT_NAME}: skipping the tests of superseded pull requests, because jq is not installed"
else
  # A pull request was closed, and a comment by its author says that a merged
  # pull request supersedes it:  the warning says so and gives the commands.
  : > "${work}/gh.log"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Fix the bug.' me NONE 'Superseded by #9, which makes the same change based on main.')" \
    FAKE_GH_STATES='9 MERGED'
  case "${err}" in
    *"(someone/proj #7 (closed)), but the branch still exists in the remote; #9, which supersedes #7, was merged; to delete the remote branch and then the directory, run the following (the second command refuses if the directory would then hold the only copy of some work):
  git -C ${dir} push --force-with-lease=refs/heads/feature:${head} origin --delete refs/heads/feature
  git-remove-branch-directory ${dir}") ;;
    *) fail "no removal commands for a superseded pull request: [${err}]" ;;
  esac
  if ! grep -q -F -- 'p7: pullRequest(number: 7)' "${work}/gh.log" \
    || ! grep -q -F -- 'p9: issueOrPullRequest(number: 9)' "${work}/gh.log"; then
    fail "did not ask about #7's comments and #9's state: $(cat "${work}/gh.log")"
  fi

  # The same, when the branch also has a closed pull request by someone else.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'CLOSED 8 someone/proj stranger')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Fix the bug.' me NONE 'Superseded by #9.'
      pull_json 8 stranger 'Fix it too.') | jq -s add)" \
    FAKE_GH_STATES='9 MERGED'
  case "${err}" in
    *"(someone/proj #7 (closed) #8 (closed)), but the branch still exists in the remote; #9, which supersedes #7, was merged; to delete the remote branch and then the directory, run the following"*"
  git-remove-branch-directory ${dir}") ;;
    *) fail "no removal commands for a superseded pull request beside someone else's: [${err}]" ;;
  esac

  # Each form of reference counts, in the description and in a comment by a
  # member of the repository, but not in a comment by someone else.
  while IFS= read -r text; do
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
      FAKE_GH_PULLS_JSON="$(pull_json 7 me "Fix the bug.
${text}")" FAKE_GH_STATES='9 MERGED'
    case "${err}" in
      *"; #9, which supersedes #7, was merged; to delete the remote branch"*) ;;
      *) fail "no removal commands for a description that says [${text}]: [${err}]" ;;
    esac
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
      FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Fix the bug.' maintainer MEMBER "${text}")" \
      FAKE_GH_STATES='9 MERGED'
    case "${err}" in
      *"; #9, which supersedes #7, was merged; to delete the remote branch"*) ;;
      *) fail "no removal commands for a member's comment that says [${text}]: [${err}]" ;;
    esac
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
      FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Fix the bug.' stranger NONE "${text}")" \
      FAKE_GH_STATES='9 MERGED'
    case "${err}" in
      *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a stranger's comment that says [${text}]: [${err}]" ;;
    esac
  done << EOF
${superseding_texts}
EOF

  # Other texts do not count, and a reference to another repository's pull
  # request, or to a number that no pull request can have, is not asked about.
  while IFS= read -r text; do
    : > "${work}/gh.log"
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
      FAKE_GH_PULLS_JSON="$(pull_json 7 me "Fix the bug.
${text}" me NONE "${text}")" FAKE_GH_STATES='9 MERGED
99999999999 MERGED'
    case "${err}" in
      *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a pull request whose description says [${text}]: [${err}]" ;;
    esac
    case "${text}" in
      *other/proj* | *99999999999*)
        if grep -q -F -- 'issueOrPullRequest' "${work}/gh.log"; then
          fail "asked about the state of the pull request in [${text}]: $(cat "${work}/gh.log")"
        fi
        ;;
    esac
  done << EOF
${other_texts}
EOF

  # The superseding pull request has not been merged:  no commands.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Superseded by #9')" FAKE_GH_STATES='9 CLOSED'
  case "${err}" in
    *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a pull request superseded by an unmerged one: [${err}]" ;;
  esac

  # A merged pull request supersedes a pull request through pull requests
  # that were closed without being merged:  the warning names each of them.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #9'; pull_json 9 me 'Replaced by #10') | jq -s -c add)" \
    FAKE_GH_STATES='9 CLOSED
10 MERGED'
  case "${err}" in
    *"(someone/proj #7 (closed)), but the branch still exists in the remote; #9 supersedes #7, and #10, which supersedes #9, was merged; to delete the remote branch and then the directory, run the following (the second command refuses if the directory would then hold the only copy of some work):
  git -C ${dir} push --force-with-lease=refs/heads/feature:${head} origin --delete refs/heads/feature
  git-remove-branch-directory ${dir}") ;;
    *) fail "no removal commands for a pull request superseded through a closed one: [${err}]" ;;
  esac
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #9'; pull_json 9 me 'Superseded by #10'
      pull_json 10 me 'Closing in favor of #11') | jq -s -c add)" \
    FAKE_GH_STATES='9 CLOSED
10 CLOSED
11 MERGED'
  case "${err}" in
    *"; #9 supersedes #7, #10 supersedes #9, and #11, which supersedes #10, was merged; to delete the remote branch"*) ;;
    *) fail "no removal commands for a pull request superseded through two closed ones: [${err}]" ;;
  esac

  # The warning names a shortest chain:  #9 supersedes #7 directly, too.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #8
Superseded by #9'; pull_json 8 me 'Superseded by #9') | jq -s -c add)" \
    FAKE_GH_STATES='8 CLOSED
9 MERGED'
  case "${err}" in
    *"; #9, which supersedes #7, was merged; to delete the remote branch"*) ;;
    *) fail "not the shortest chain from #7 to #9: [${err}]" ;;
  esac

  # Once a chain from #7 ends at a merged pull request, no longer chain from #7
  # is sought, so #8's texts are not asked about, and the warning names #12,
  # not #9.
  : > "${work}/gh.log"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #8
Superseded by #12'; pull_json 8 me 'Superseded by #9') | jq -s -c add)" \
    FAKE_GH_STATES='8 CLOSED
9 MERGED
12 MERGED'
  case "${err}" in
    *"; #12, which supersedes #7, was merged; to delete the remote branch"*) ;;
    *) fail "not the direct chain from #7 to #12: [${err}]" ;;
  esac
  if [ "$(grep -c -F 'comments(' "${work}/gh.log")" -ne 1 ]; then
    fail "asked about texts after #7 was found superseded: $(cat "${work}/gh.log")"
  fi

  # A text of a later pull request of the chain counts only if #7's author or
  # a member of the repository wrote it.
  # Usage: expect_chain_through_8 DESCRIPTION PULL-JSON-ARGUMENT...
  # Scans, with #7 superseded by #8 and #8 described by the PULL-JSON-ARGUMENTs
  # as `pull_json` takes them, and fails unless the warning says that #9
  # supersedes #7 through #8; DESCRIPTION describes #8; used for diagnostics.
  expect_chain_through_8() {
    ectt8_description="$1"
    shift
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
      FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Fix the bug.' me NONE 'Superseded by #8'
        pull_json 8 "$@") | jq -s -c add)" \
      FAKE_GH_STATES='8 CLOSED
9 MERGED'
    case "${err}" in
      *"; #8 supersedes #7, and #9, which supersedes #8, was merged; to delete the remote branch"*) ;;
      *) fail "no removal commands for ${ectt8_description}: [${err}]" ;;
    esac
  }
  expect_chain_through_8 "#7's author's #8 replaced by #9" me 'Replaced by #9'
  expect_chain_through_8 "a member's #8 replaced by #9" maintainer:MEMBER 'Replaced by #9'
  expect_chain_through_8 "a stranger's #8 that #7's author says #9 supersedes" \
    stranger 'Fix it.' me NONE 'Superseded by #9'
  expect_chain_through_8 "a stranger's #8 that a member says #9 supersedes" \
    stranger 'Fix it.' maintainer COLLABORATOR 'Superseded by #9'
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Fix the bug.' me NONE 'Superseded by #8'
      pull_json 8 stranger 'Replaced by #9' stranger NONE 'Superseded by #9') | jq -s -c add)" \
    FAKE_GH_STATES='8 CLOSED
9 MERGED'
  case "${err}" in
    *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a stranger's #8 that the stranger says #9 supersedes: [${err}]" ;;
  esac

  # GitHub does not answer about the texts of #20, so the query about #8 and
  # #20 fails, but the chain through #8 still counts.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #8
Superseded by #20'; pull_json 8 me 'Superseded by #9') | jq -s -c add)" \
    FAKE_GH_STATES='8 CLOSED
9 MERGED
20 CLOSED'
  case "${err}" in
    *"; #8 supersedes #7, and #9, which supersedes #8, was merged; to delete the remote branch"*) ;;
    *) fail "no removal commands when GitHub does not answer about #20: [${err}]" ;;
  esac

  # A chain that ends at an open pull request, or that returns to a pull
  # request on it, gives no commands.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #9'; pull_json 9 me 'Superseded by #10') | jq -s -c add)" \
    FAKE_GH_STATES='9 CLOSED
10 OPEN'
  case "${err}" in
    *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a pull request superseded through a closed one by an open one: [${err}]" ;;
  esac
  : > "${work}/gh.log"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #9'; pull_json 9 me 'Superseded by #7') | jq -s -c add)" \
    FAKE_GH_STATES='7 CLOSED
9 CLOSED'
  case "${err}" in
    *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for pull requests that supersede each other: [${err}]" ;;
  esac
  if [ "$(grep -c -F 'comments(' "${work}/gh.log")" -ne 2 ]; then
    fail "did not ask about the texts of #7 and then of #9 alone: $(cat "${work}/gh.log")"
  fi

  # Neither does an issue supersede a pull request.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Superseded by #9')" FAKE_GH_STATES='9 ISSUE'
  case "${err}" in
    *"supersedes"* | *"to delete the remote branch"*) fail "removal commands for a pull request superseded by an issue: [${err}]" ;;
  esac

  # A reference to a number that is neither an issue nor a pull request, such
  # as a discussion's, makes the query of all the states fail, but the other
  # references still count.
  : > "${work}/gh.log"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')" \
    FAKE_GH_PULLS_JSON="$(pull_json 7 me 'Superseded by #4' me NONE 'Superseded by #9')" \
    FAKE_GH_STATES='9 MERGED'
  case "${err}" in
    *"; #9, which supersedes #7, was merged; to delete the remote branch"*) ;;
    *) fail "no removal commands for a pull request superseded by #9 and by a discussion: [${err}]" ;;
  esac
  if [ "$(grep -c -F -- 'issueOrPullRequest' "${work}/gh.log")" -ne 3 ]; then
    fail "did not ask about #4 and #9 together and then separately: $(cat "${work}/gh.log")"
  fi
fi

# Usage: expect_no_commands DESCRIPTION
# Scans, with a merged pull request, and fails if the warning gives removal
# commands; DESCRIPTION describes the directory; used for diagnostics.
expect_no_commands() {
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 7 someone/proj')"
  case "${err}" in
    *"warning: not listing ${dir}:  every pull request for branch feature of someone/proj is closed or merged (someone/proj #7 (merged)), but the branch still exists in the remote") ;;
    *) fail "unexpected warning for $1: [${err}]" ;;
  esac
}

# An untracked file does not prevent the commands.
echo "scratch" > "${dir}/untracked.txt"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 7 someone/proj')"
case "${err}" in
  *"git-remove-branch-directory ${dir}") ;;
  *) fail "no removal commands for a directory with an untracked file: [${err}]" ;;
esac
rm -f "${dir}/untracked.txt"

# An uncommitted change to a tracked file, staged or not, prevents them.
echo "changed" >> "${dir}/file.txt"
expect_no_commands "a directory with an uncommitted change"
git -C "${dir}" add file.txt
expect_no_commands "a directory with a staged change"
git -C "${dir}" reset -q --hard

# So does a commit that the remote branch lacks.
echo "local" >> "${dir}/file.txt"
git -C "${dir}" commit -q -a -m "Unpushed commit"
expect_no_commands "a directory with an unpushed commit"
git -C "${dir}" reset -q --hard origin/feature

# So does a commit of the remote branch that the directory lacks, which
# deleting the remote branch would lose.
echo "remote" >> "${work}/seed/file.txt"
git -C "${work}/seed" commit -q -a -m "Commit that only the remote has"
git -C "${work}/seed" push -q origin HEAD:refs/heads/feature
expect_no_commands "a directory that lacks a commit of the remote branch"
git -C "${work}/seed" reset -q --hard HEAD^
git -C "${work}/seed" push -q -f origin HEAD:refs/heads/feature

# So does a linked worktree that the directory hosts, because
# `git-remove-branch-directory` refuses, whatever its flags, to remove the
# repository that the worktree depends on.
git -C "${dir}" worktree add -q --detach "${work}/hosted" 2> /dev/null
expect_no_commands "a directory that hosts a linked worktree"
git -C "${dir}" worktree remove "${work}/hosted"

# A pull request from a branch of the same name in the base repository is
# someone else's, so it does not count.
scan FAKE_GH_PARENT='upstream/proj' FAKE_GH_PRS="$(prs b0 false 'MERGED 9 upstream/proj')"
[ -z "${err}" ] || fail "warned about a pull request from the base repository: [${err}]"

# Someone else also wrote a pull request from the branch:  the warning gives
# the commands, but --remove does not run them.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 9 someone/proj' 'CLOSED 8 someone/proj stranger')" --remove
[ -d "${dir}" ] || fail "--remove removed ${dir}, whose pull requests are partly someone else's"
git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/feature > /dev/null \
  || fail "--remove deleted the branch feature, whose pull requests are partly someone else's"
case "${err}" in
  *"warning: not listing ${dir}:"*"git-remove-branch-directory ${dir}") ;;
  *) fail "--remove did not warn about pull requests that are partly someone else's: [${err}]" ;;
esac

# An open pull request:  no warning.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'OPEN 8 someone/proj')"
[ -z "${err}" ] || fail "warned with an open pull request: [${err}]"

# An open pull request from a branch of the same name in another owner's
# repository does not count.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'OPEN 8 other/proj' 'OPEN 10 -')"
case "${err}" in
  *"  ${dir}  (someone/proj #7)") ;;
  *) fail "unexpected warning with another owner's open pull request: [${err}]" ;;
esac

# GitHub's spelling of the repository may differ in case from the remote
# URL's.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 SomeOne/Proj')"
case "${err}" in
  *"  ${dir}  (someone/proj #7)") ;;
  *) fail "unexpected warning with the repository in another case: [${err}]" ;;
esac
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'OPEN 8 SomeOne/Proj')"
[ -z "${err}" ] || fail "warned though the repository in another case has an open pull request: [${err}]"

# A pull request from a branch of the same name in another repository of the
# same owner, such as the base repository of a fork in one organization, does
# not count.
scan FAKE_GH_PARENT='someone/upstream' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj' 'OPEN 8 someone/upstream')"
case "${err}" in
  *"  ${dir}  (someone/upstream #7)") ;;
  *) fail "unexpected warning with the same owner's open pull request: [${err}]" ;;
esac
scan FAKE_GH_PARENT='someone/upstream' FAKE_GH_PRS="$(prs b0 false 'CLOSED 8 someone/upstream')"
[ -z "${err}" ] || fail "warned about a pull request from the same owner's base repository: [${err}]"

# More pull requests than one GraphQL answer holds:  the REST API, which
# filters by owner, is asked instead, and it finds an open one.
: > "${work}/gh.log"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 true 'CLOSED 7 someone/proj')" FAKE_GH_REST='- - OPEN 12 me @ someone/proj'
[ -z "${err}" ] || fail "warned though the REST API found an open pull request: [${err}]"
if ! grep -q -F -- 'api -X GET repos/someone/proj/pulls -f head=someone:feature' "${work}/gh.log"; then
  fail "the REST API was not asked about someone:feature: $(cat "${work}/gh.log")"
fi
if ! grep '^api -X GET' "${work}/gh.log" | grep -q -F -- '--hostname github.com'; then
  fail "the REST API was not told the host github.com: $(cat "${work}/gh.log")"
fi
# The REST API's answer, too, is filtered by head repository.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 true 'OPEN 8 other/proj')" \
  FAKE_GH_REST="$(printf '%s\n' '- - MERGED 9 me @ someone/proj' '- - OPEN 12 me @ someone/other' '- - OPEN 13 me @ -')"
case "${err}" in
  *"warning: not listing ${dir}:  every pull request for branch feature of someone/proj is closed or merged (someone/proj #9 (merged))"*) ;;
  *) fail "unexpected warning from the REST API's answer: [${err}]" ;;
esac

# The default branch of the repository is not asked about.
: > "${work}/gh.log"
scan FAKE_GH_PARENT='' FAKE_GH_DEFAULT='feature' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')"
[ -z "${err}" ] || fail "warned about the default branch: [${err}]"
if grep -q '^api graphql' "${work}/gh.log"; then
  fail "asked about the pull requests of the default branch: $(cat "${work}/gh.log")"
fi

# No pull request:  no warning.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false)"
[ -z "${err}" ] || fail "warned with no pull request: [${err}]"

# A branch that was pushed under another name, with
# `git push -u origin feature:renamed`:  the pull requests asked about are
# those of the remote branch that it was pushed to.
git -C "${dir}" push -q -u origin feature:renamed
: > "${work}/gh.log"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')"
if ! grep -q -F -- '-f b0=renamed' "${work}/gh.log"; then
  fail "gh api graphql did not ask about the upstream renamed: $(cat "${work}/gh.log")"
fi
case "${err}" in
  *"  ${dir}  (someone/proj #7)") ;;
  *) fail "unexpected warning for a branch pushed under another name: [${err}]" ;;
esac
git -C "${dir}" push -q origin --delete renamed

# A branch whose upstream is another branch that it never pushed to, as
# `git checkout -b feature origin/feature2` leaves:  that upstream is someone
# else's branch, so the pull requests asked about are those of the branch's
# own name.
git -C "${dir}" config branch.feature.merge refs/heads/feature2
: > "${work}/gh.log"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')"
if ! grep -q -F -- '-f b0=feature ' "${work}/gh.log"; then
  fail "gh api graphql did not ask about the branch feature: $(cat "${work}/gh.log")"
fi
case "${err}" in
  *"  ${dir}  (someone/proj #7)") ;;
  *) fail "unexpected warning for an upstream that is another branch: [${err}]" ;;
esac
git -C "${dir}" config branch.feature.merge refs/heads/feature

# Two directories of one project:  one query asks about both.
dir2="${work}/scan/proj-branch-feature2"
git clone -q -b feature2 'https://github.com/someone/proj' "${dir2}"
: > "${work}/gh.log"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj'; prs b1 false 'MERGED 9 someone/proj')"
if [ "$(grep '^api graphql' "${work}/gh.log" | grep -c -F 'headRefName')" -ne 1 ]; then
  fail "not one GraphQL query for two directories: $(cat "${work}/gh.log")"
fi
case "${err}" in
  *"not listing ${dir2}:  every pull request for branch feature2 of"*"${closed_header}
  ${dir}  (someone/proj #7)") ;;
  *) fail "did not warn about both directories: [${err}]" ;;
esac
# Two queries ask whether merged pull requests supersede the closed pull
# requests of both directories.
if command -v jq > /dev/null 2>&1; then
  : > "${work}/gh.log"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj'; prs b1 false 'CLOSED 8 someone/proj')" \
    FAKE_GH_PULLS_JSON="$( (pull_json 7 me 'Superseded by #9'; pull_json 8 me 'Superseded by #10') | jq -s -c add)" \
    FAKE_GH_STATES='9 MERGED
10 MERGED'
  if [ "$(grep -c -F 'comments(' "${work}/gh.log")" -ne 1 ] \
    || [ "$(grep -c -F 'issueOrPullRequest' "${work}/gh.log")" -ne 1 ]; then
    fail "not two GraphQL queries about superseding pull requests for two directories: $(cat "${work}/gh.log")"
  fi
  if ! grep -q -F 'p7: pullRequest(number: 7)' "${work}/gh.log" \
    || ! grep -q -F 'p8: pullRequest(number: 8)' "${work}/gh.log"; then
    fail "did not ask about #7 and #8 together: $(cat "${work}/gh.log")"
  fi
  case "${err}" in
    *"not listing ${dir}:"*"; #9, which supersedes #7, was merged; to delete"*"not listing ${dir2}:"*"; #10, which supersedes #8, was merged; to delete"*) ;;
    *) fail "did not give removal commands for both superseded directories: [${err}]" ;;
  esac
fi
rm -rf "${dir2}"

# gh fails:  no warning.
: > "${work}/gh.log"
scan FAKE_GH_FAIL=1 FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')"
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} when gh fails"
[ -z "${err}" ] || fail "warned when gh fails: [${err}]"
[ -s "${work}/gh.log" ] || fail "did not ask gh, so its failure was not tested"

# A remote that is not on GitHub:  gh is not asked.
: > "${work}/gh.log"
git -C "${dir}" config remote.origin.url "${work}/remote.git"
scan FAKE_GH_PRS="$(prs b0 false 'CLOSED 7 someone/proj')"
[ -z "${err}" ] || fail "warned for a remote that is not on GitHub: [${err}]"
[ ! -s "${work}/gh.log" ] || fail "asked gh about a remote that is not on GitHub: $(cat "${work}/gh.log")"

# Usage: run_commands COMMANDS
# Runs COMMANDS, lines of shell syntax such as a warning gives, with this
# package's commands on the path, and returns the status of the last one.
run_commands() {
  (PATH="${TESTS_DIR}/..:${PATH}" && eval "$1")
}

# The removal commands work, even for a directory whose name the shell must
# quote.
git -C "${dir}" config remote.origin.url 'https://github.com/someone/proj'
quoted_dir="${work}/scan/proj-branch-it's here"
mv "${dir}" "${quoted_dir}"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 7 someone/proj')"
commands="$(printf '%s\n' "${err}" | sed -n -e 's/^  //p')"
case "${commands}" in
  "git -C '${work}/scan/proj-branch-it'\\''s here' push --force-with-lease=refs/heads/feature:${head} origin --delete refs/heads/feature
git-remove-branch-directory '${work}/scan/proj-branch-it'\\''s here'") ;;
  *) fail "unexpected removal commands for a directory whose name needs quotes: [${err}]" ;;
esac

# The lease makes the deletion refuse if the remote branch has moved since the
# scan.
echo "later" >> "${work}/seed/file.txt"
git -C "${work}/seed" commit -q -a -m "Commit pushed after the scan"
git -C "${work}/seed" push -q origin HEAD:refs/heads/feature
push_command="$(printf '%s\n' "${commands}" | head -n 1)"
if (eval "${push_command}") > /dev/null 2>&1; then
  fail "the deletion succeeded although the remote branch moved: [${push_command}]"
fi
if [ "$(git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/feature)" \
  != "$(git -C "${work}/seed" rev-parse HEAD)" ]; then
  fail "the refused deletion changed the remote branch feature"
fi
git -C "${work}/seed" reset -q --hard HEAD^
git -C "${work}/seed" push -q -f origin HEAD:refs/heads/feature
# A tag with the name of the branch does not confuse the deletion.
git -C "${work}/seed" push -q origin HEAD:refs/tags/feature
run_commands "${commands}" > /dev/null 2>&1 \
  || fail "the removal commands failed: [${commands}]"
[ ! -e "${quoted_dir}" ] || fail "the removal commands left ${quoted_dir}"
if git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/feature > /dev/null; then
  fail "the removal commands left the remote branch feature"
fi

# A branch with a commit that nothing else holds:  the first command deletes
# the remote branch, and then `git-remove-branch-directory` refuses, because
# the directory holds the only copy of that commit.  The fake `gh` reports a
# landed pull request whose last commit is that commit to
# `git-orphaned-branches`, but no pull request to the REST API, which
# `git-remove-branch-directory` asks.
echo "after landing" >> "${work}/seed/file.txt"
git -C "${work}/seed" commit -q -a -m "Commit pushed after the pull request landed"
git -C "${work}/seed" push -q origin HEAD:refs/heads/feature3
dir3="${work}/scan/proj-branch-feature3"
git clone -q -b feature3 'https://github.com/someone/proj' "${dir3}"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 11 someone/proj')"
commands="$(printf '%s\n' "${err}" | sed -n -e 's/^  //p')"
[ -n "${commands}" ] || fail "no removal commands for ${dir3}: [${err}]"
run_commands "${commands}" > /dev/null 2>&1 \
  && fail "the removal commands succeeded for a directory that holds the only copy of a commit"
if git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/feature3 > /dev/null; then
  fail "the removal commands left the remote branch feature3"
fi
[ -e "${dir3}/file.txt" ] || fail "the removal commands removed ${dir3}, which holds the only copy of a commit"

rm -rf "${dir3}"

# Usage: branch_dir BRANCH
# Pushes the branch BRANCH, with a commit that changes BRANCH.txt, from
# origin/main of ${work}/seed, clones it into ${work}/scan/proj-branch-BRANCH,
# and sets ${bdir} to that directory.
branch_dir() {
  git -C "${work}/seed" fetch -q origin
  git -C "${work}/seed" checkout -q -B "$1" origin/main
  echo "$1" > "${work}/seed/$1.txt"
  git -C "${work}/seed" add "$1.txt"
  git -C "${work}/seed" commit -q -m "Work on $1"
  git -C "${work}/seed" push -q origin "$1"
  bdir="${work}/scan/proj-branch-$1"
  git clone -q -b "$1" 'https://github.com/someone/proj' "${bdir}"
}

# Usage: remote_has BRANCH
# Returns 0 (true) if the remote has the branch BRANCH.
remote_has() {
  git -C "${work}/remote.git" rev-parse --verify --quiet "refs/heads/$1" > /dev/null
}

# --remove deletes the user's remote branch whose pull request landed, and
# then the directory.  Landing it put its commit on main.
branch_dir mine
git -C "${work}/seed" push -q origin mine:main
git -C "${bdir}" fetch -q origin
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 21 someone/proj')" --remove
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} for --remove of a landed branch: [${err}]"
[ ! -e "${bdir}" ] || fail "--remove left ${bdir}, whose pull request landed: [${err}]"
remote_has mine && fail "--remove left the branch mine, whose pull request landed"
case "${err}" in
  *"deleted the branch mine of someone/proj, whose pull requests landed"*) ;;
  *) fail "--remove did not say that it deleted the branch mine: [${err}]" ;;
esac

# --remove pushes the branch back if `git-remove-branch-directory` refuses
# to remove the directory, which holds the only copy of a commit.  The fake
# `gh` reports a landed pull request whose last commit is that commit to
# `git-orphaned-branches`, but no pull request to the REST API, which
# `git-remove-branch-directory` asks.
branch_dir later
later_head="$(git -C "${bdir}" rev-parse HEAD)"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 22 someone/proj')" --remove
[ "${scan_status}" -eq 1 ] || fail "status ${scan_status} for --remove of a directory that holds the only copy of a commit"
[ -e "${bdir}/later.txt" ] || fail "--remove removed ${bdir}, which holds the only copy of a commit"
[ "$(git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/later)" = "${later_head}" ] \
  || fail "--remove did not restore the branch later: [${err}]"
case "${err}" in
  *"restored the branch later of someone/proj"*) ;;
  *) fail "--remove did not say that it restored the branch later: [${err}]" ;;
esac
rm -rf "${bdir}"

# A branch that names a commit other than the last commit of its merged pull
# request, as when a commit was pushed to it after the pull request landed:
# the warning says so and gives no commands, and --remove deletes neither the
# branch nor the directory.
branch_dir advanced
landed_last="$(git -C "${bdir}" rev-parse HEAD)"
echo "after landing" >> "${bdir}/advanced.txt"
git -C "${bdir}" commit -q -a -m "Commit pushed after the pull request landed"
git -C "${bdir}" push -q origin advanced
advanced_head="$(git -C "${bdir}" rev-parse HEAD)"

# A branch that holds commits after the last commit of its landed pull
# request gets a one-line entry in a warning, as a branch whose pull requests
# were all closed without landing does, rather than a warning of its own.
advanced_header="git-orphaned-branches: warning: not listing these directories, whose branches still exist in their remotes and hold commits, whose changes have not landed, after the last commit of a pull request that landed or that a landed pull request supersedes:"

# Usage: expect_advanced_kept [ARGUMENT]...
# Runs git-orphaned-branches with the ARGUMENTs, when the remote branch
# advanced names ${advanced_head} and its merged pull request #30 has the last
# commit ${landed_last}, and fails if the scan lists, deletes, or removes
# anything or does not warn.
expect_advanced_kept() {
  eak_scan="git-orphaned-branches${1:+ $*}"
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false "MERGED 30 someone/proj me ${landed_last}")" "$@"
  [ "${scan_status}" -eq 0 ] || fail "status ${scan_status} for ${eak_scan} of a branch that changed after its pull request landed: [${err}]"
  [ -z "${out}" ] || fail "${eak_scan} listed [${out}], whose branch changed after its pull request landed"
  [ -e "${bdir}/advanced.txt" ] || fail "${eak_scan} removed ${bdir}, whose branch changed after its pull request landed"
  [ "$(git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/advanced)" = "${advanced_head}" ] \
    || fail "${eak_scan} deleted or changed the branch advanced, which changed after its pull request landed: [${err}]"
  [ "${err}" = "${advanced_header}
  ${bdir}  (someone/proj #30 (merged))" ] \
    || fail "unexpected warning for ${eak_scan} of a branch that changed after its pull request landed: [${err}]"
}
expect_advanced_kept
expect_advanced_kept --remove
# The entry also names a pull request that was closed without landing, such as
# one that proposed the commits after the last commit of the landed one.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false "MERGED 30 someone/proj me ${landed_last}" 'CLOSED 40 someone/proj')"
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} for a branch with a landed pull request and a later closed one: [${err}]"
[ -z "${out}" ] || fail "listed [${out}], whose branch has a landed pull request and a later closed one"
[ "${err}" = "${advanced_header}
  ${bdir}  (someone/proj #30 (merged) #40 (closed))" ] \
  || fail "unexpected warning for a branch with a landed pull request and a later closed one: [${err}]"
# Another merged pull request whose last commit is the one that the remote
# branch names makes the branch landed.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false "MERGED 30 someone/proj me ${landed_last}" 'MERGED 31 someone/proj')"
case "${err}" in
  *"(someone/proj #30 (merged) #31 (merged)), but the branch still exists in the remote; to delete the remote branch and then the directory, run the following"*"
  git -C ${bdir} push --force-with-lease=refs/heads/advanced:${advanced_head} origin --delete refs/heads/advanced
  git-remove-branch-directory ${bdir}") ;;
  *) fail "no removal commands for a branch whose second pull request landed with its commit: [${err}]" ;;
esac

# The same, for a closed pull request that a merged pull request supersedes:
# `git-remove-branch-directory` would refuse to remove the directory once the
# remote branch was gone, because #32 does not hold the branch's last commit.
if command -v jq > /dev/null 2>&1; then
  superseded_pulls_json="$( (pull_json 32 me 'Superseded by #9'; pull_json 33 me 'Superseded by #9') | jq -s -c add)"
  for remove_option in '' --remove; do
    superseded_scan="git-orphaned-branches${remove_option:+ ${remove_option}}"
    scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false "CLOSED 32 someone/proj me ${landed_last}")" \
      FAKE_GH_PULLS_JSON="${superseded_pulls_json}" FAKE_GH_STATES='9 MERGED' ${remove_option:+"${remove_option}"}
    [ "${scan_status}" -eq 0 ] || fail "status ${scan_status} for ${superseded_scan} of a branch that changed after its superseded pull request: [${err}]"
    [ -z "${out}" ] || fail "${superseded_scan} listed [${out}], whose branch changed after its superseded pull request"
    [ -e "${bdir}/advanced.txt" ] || fail "${superseded_scan} removed ${bdir}, whose branch changed after its superseded pull request"
    [ "$(git -C "${work}/remote.git" rev-parse --verify --quiet refs/heads/advanced)" = "${advanced_head}" ] \
      || fail "${superseded_scan} deleted or changed the branch advanced, which changed after its superseded pull request: [${err}]"
    [ "${err}" = "${advanced_header}
  ${bdir}  (someone/proj #32 (closed); #9, which supersedes #32, was merged)" ] \
      || fail "unexpected warning for ${superseded_scan} of a branch that changed after its superseded pull request: [${err}]"
  done
  # Another superseded pull request whose last commit is the one that the
  # remote branch names makes the branch landed.
  scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false "CLOSED 32 someone/proj me ${landed_last}" 'CLOSED 33 someone/proj')" \
    FAKE_GH_PULLS_JSON="${superseded_pulls_json}" FAKE_GH_STATES='9 MERGED'
  case "${err}" in
    *"; #9, which supersedes #33, was merged; to delete the remote branch and then the directory, run the following"*"
  git-remove-branch-directory ${bdir}") ;;
    *) fail "no removal commands for a branch whose second superseded pull request has its last commit: [${err}]" ;;
  esac
fi
rm -rf "${bdir}"

# Deleting a branch would make GitHub close each open pull request whose base
# is that branch, so neither --remove nor the warning deletes the branch
# stacked, and the warning names the open pull request.
branch_dir stacked
git -C "${work}/seed" push -q origin stacked:main
git -C "${bdir}" fetch -q origin
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 26 someone/proj')" FAKE_GH_DEPENDENTS='#27' --remove
[ -e "${bdir}" ] || fail "--remove removed ${bdir}, whose branch is the base of an open pull request"
remote_has stacked || fail "--remove deleted the branch stacked, the base of an open pull request"
case "${err}" in
  *"(someone/proj #26 (merged)), but the branch still exists in the remote; not deleting the branch, because GitHub would then close the open pull requests whose base it is (someone/proj #27)") ;;
  *) fail "unexpected warning for a branch that is the base of an open pull request: [${err}]" ;;
esac
# If GitHub cannot say, --remove deletes nothing, and the warning gives the
# commands.
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 26 someone/proj')" FAKE_GH_DEPENDENTS=fail --remove
[ -e "${bdir}" ] || fail "--remove removed ${bdir}, although GitHub did not say what pull requests its branch is the base of"
remote_has stacked || fail "--remove deleted the branch stacked, although GitHub did not say what pull requests it is the base of"
case "${err}" in
  *"asking GitHub whether an open pull request has the branch as its base failed"*"
  git-remove-branch-directory ${bdir}") ;;
  *) fail "no removal commands when GitHub did not say what pull requests a branch is the base of: [${err}]" ;;
esac
rm -rf "${bdir}"

# --remove neither deletes the user's landed branch nor removes its
# directory, which holds an untracked file; the warning gives the commands.
branch_dir scratch
git -C "${work}/seed" push -q origin scratch:main
git -C "${bdir}" fetch -q origin
echo "notes" > "${bdir}/notes.txt"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 29 someone/proj')" --remove
[ -e "${bdir}/notes.txt" ] || fail "--remove removed ${bdir}, which holds an untracked file"
remote_has scratch || fail "--remove deleted the branch scratch, whose directory holds an untracked file"
case "${err}" in
  *"; the directory holds untracked files, which \`git-remove-branch-directory\` would delete; to delete the remote branch and then the directory, run the following"*"
  git-remove-branch-directory ${bdir}") ;;
  *) fail "no removal commands for a landed branch whose directory holds an untracked file: [${err}]" ;;
esac
rm -rf "${bdir}"

# Two directories hold the same landed branch:  --remove deletes the branch
# once and removes both directories.
branch_dir twin
git -C "${work}/seed" push -q origin twin:main
git -C "${bdir}" fetch -q origin
git clone -q -b twin 'https://github.com/someone/proj' "${bdir}-copy"
git -C "${bdir}-copy" fetch -q origin
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$( (prs b0 false 'MERGED 28 someone/proj'
  prs b1 false 'MERGED 28 someone/proj') | sort -u)" --remove
[ "${scan_status}" -eq 0 ] || fail "status ${scan_status} for --remove of two directories of one landed branch: [${err}]"
[ ! -e "${bdir}" ] || fail "--remove left ${bdir}, whose pull request landed: [${err}]"
[ ! -e "${bdir}-copy" ] || fail "--remove left ${bdir}-copy, whose pull request landed: [${err}]"
remote_has twin && fail "--remove left the branch twin, whose pull request landed"

# Someone else's branch whose pull request landed or was closed:  the
# directory is listed, with no warning, and --remove removes it but leaves the
# remote branch.
branch_dir theirs
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 23 someone/proj stranger')"
[ "${out}" = "${bdir}" ] || fail "did not list ${bdir}, someone else's landed branch: [${out}]"
[ -z "${err}" ] || fail "warned about someone else's landed branch: [${err}]"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 24 someone/proj stranger')"
[ "${out}" = "${bdir}" ] || fail "did not list ${bdir}, someone else's closed branch: [${out}]"
[ -z "${err}" ] || fail "warned about someone else's closed branch: [${err}]"
# With an uncommitted change, the directory is not listed, and the warning
# gives no commands.
echo "changed" >> "${bdir}/theirs.txt"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 23 someone/proj stranger')"
[ -z "${out}" ] || fail "listed ${bdir}, someone else's branch with an uncommitted change"
case "${err}" in
  *"warning: not listing ${bdir}:  every pull request for branch theirs of someone/proj is closed or merged (someone/proj #23 (merged)), but the branch still exists in the remote") ;;
  *) fail "unexpected warning for someone else's branch with an uncommitted change: [${err}]" ;;
esac
git -C "${bdir}" checkout -q -- theirs.txt
# With an untracked file, the directory is neither listed nor removed, and
# the warning says why.
echo "notes" > "${bdir}/notes.txt"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 23 someone/proj stranger')" --remove
[ -e "${bdir}/notes.txt" ] || fail "--remove removed ${bdir}, someone else's branch with an untracked file"
[ -z "${out}" ] || fail "listed ${bdir}, someone else's branch with an untracked file"
case "${err}" in
  *"warning: not listing ${bdir}:"*"; the directory holds untracked files, which \`git-remove-branch-directory\` would delete") ;;
  *) fail "unexpected warning for someone else's branch with an untracked file: [${err}]" ;;
esac
rm "${bdir}/notes.txt"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'MERGED 23 someone/proj stranger')" --remove
[ ! -e "${bdir}" ] || fail "--remove left ${bdir}, someone else's landed branch: [${err}]"
remote_has theirs || fail "--remove deleted the branch theirs, which is someone else's"

# The user's closed pull request whose changes landed anyway, in a commit of
# main that makes the same change:  the warning says so and gives the
# commands.
branch_dir redone
git -C "${work}/seed" checkout -q -B redo origin/main
echo redone > "${work}/seed/redone.txt"
git -C "${work}/seed" add redone.txt
git -C "${work}/seed" commit -q -m "Redo the work of the branch redone"
git -C "${work}/seed" push -q origin redo:main
git -C "${bdir}" fetch -q origin
redone_head="$(git -C "${bdir}" rev-parse HEAD)"
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 25 someone/proj')"
case "${err}" in
  *"(someone/proj #25 (closed)), but the branch still exists in the remote; the branch's changes have landed; to delete the remote branch and then the directory, run the following"*"
  git -C ${bdir} push --force-with-lease=refs/heads/redone:${redone_head} origin --delete refs/heads/redone
  git-remove-branch-directory ${bdir}") ;;
  *) fail "no removal commands for a closed branch whose changes landed: [${err}]" ;;
esac
scan FAKE_GH_PARENT='' FAKE_GH_PRS="$(prs b0 false 'CLOSED 25 someone/proj')" --remove
[ ! -e "${bdir}" ] || fail "--remove left ${bdir}, whose changes landed: [${err}]"
remote_has redone && fail "--remove left the branch redone, whose changes landed"

if [ "${status}" = 0 ]; then
  echo "${SCRIPT_NAME}: OK"
fi
exit "${status}"
