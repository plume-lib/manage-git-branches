#!/bin/sh

# Tests that `crreview-resolve-all` runs `crreview-resolve` once for each open
# pull request that is checked out in a working copy directory, and in no
# other directory.
#
# Usage:
#   tests/test-crreview-resolve-all.sh
#
# The status code is 0 if all the tests pass, and nonzero otherwise.
#
# A fake `gh` and a fake `crreview-resolve` stand in for GitHub and for the
# AI agent, so the test needs no network.

SCRIPT_NAME="$(basename -- "$0")"
TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
CRREVIEW_RESOLVE_ALL="${TESTS_DIR}/../crreview-resolve-all"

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

# The fake `gh api user` prints the user's login, "me".  The fake `gh repo
# view` reports that someone/outer is a repository and that someone/proj is a
# repository whose forks are me/proj and someone/proj-alt; the default branch
# of each is "main".  For any other repository, it fails.  The fake
# `gh api -X GET repos/BASE/pulls -f head=OWNER:BRANCH ... --jq FILTER`
# applies FILTER to the open pull requests of ${work}/prs/BRANCH whose head
# repository OWNER owns.  Each line of ${work}/prs/BRANCH is
# "HEAD AUTHOR OID URL", which describes an open pull request to BASE whose
# head branch is BRANCH of the repository HEAD, such as "someone/proj"; its
# description is the contents of ${work}/prs/BRANCH.body, or empty if that
# file does not exist.  For BRANCH "warns", the fake also prints a warning on
# standard error.  It fails, printing the contents of
# ${work}/prs/BRANCH.error, if that file exists, and it fails unless it is
# told the host github.com, without which ${GH_HOST} could choose the host,
# and to return every page of the answer.  Each call's arguments are
# appended to ${work}/gh.log.
# The fake `crreview-resolve` appends the name of its directory and its
# arguments other than `--prerequisite-dir DIR` to ${work}/runs.log, and it
# writes each such DIR, relative to ${scan} if it is in ${scan}, to
# ${work}/prerequisite-dirs/NAME, where NAME is the name of its directory.
# If the directory's name ends in "-fails", it prints a message on standard
# error and fails.  If the directory's name ends
# in "-refuses", it prints a message on standard error and exits with status
# 3, as `crreview-resolve` does when it refuses to run an agent.  In
# proj-branch-feature, it prints a message on standard output.  Elsewhere, it
# prints nothing, as `crreview-resolve --quiet` does when there are no
# comments to address; in proj-branch-lands, it also removes that
# directory, as a user might after its pull request lands.
# The directory that holds the working copy directories.
scan="${work}/scan"
mkdir -p "${work}/bin" "${work}/prs" "${work}/prerequisite-dirs"
cat > "${work}/bin/gh" << EOF
#!/bin/sh
printf '%s\n' "\$*" >> "${work}/gh.log"
case "\$1 \$2" in
  'api user') echo me ;;
  'repo view')
    case "\$3" in
      github.com/someone/outer) echo "someone/outer main" ;;
      github.com/someone/proj | github.com/someone/proj-alt | github.com/me/proj) echo "someone/proj main" ;;
      *)
        echo "HTTP 502: Bad Gateway" >&2
        exit 1
        ;;
    esac
    ;;
  'api -X')
    case " \$* " in
      *' --hostname github.com '*'--paginate '*) ;;
      *)
        echo "unexpected arguments: \$*" >&2
        exit 1
        ;;
    esac
    case "\$3 \$4 \$5 \$6" in
      'GET repos/'*'/pulls -f head='*) ;;
      *)
        echo "unexpected arguments: \$*" >&2
        exit 1
        ;;
    esac
    head="\${6#head=}"
    owner="\${head%%:*}"
    branch="\${head#*:}"
    if [ "\${branch}" = warns ]; then
      echo "A new release of gh is available" >&2
    fi
    if [ -f "${work}/prs/\${branch}.error" ]; then
      cat "${work}/prs/\${branch}.error" >&2
      exit 1
    fi
    filter=""
    previous=""
    for arg in "\$@"; do
      if [ "\${previous}" = --jq ]; then
        filter="\${arg}"
      fi
      previous="\${arg}"
    done
    base="\${4#repos/}"
    base="\${base%/pulls}"
    if [ -f "${work}/prs/\${branch}" ]; then
      awk -v owner="\${owner}" 'index(tolower(\$1), tolower(owner) "/") == 1' "${work}/prs/\${branch}" \
        | while read -r head author oid url; do
          jq -n --arg head "\${head}" --arg author "\${author}" --arg oid "\${oid}" --arg url "\${url}" \
            --arg base "\${base}" --arg body "\$(cat "${work}/prs/\${branch}.body" 2> /dev/null)" \
            '{user: {login: \$author}, head: {sha: \$oid, repo: {full_name: \$head}},
              html_url: \$url, base: {repo: {full_name: \$base}}, body: \$body}'
        done \
        | jq -s . | jq -r "\${filter}"
    fi
    ;;
  *) exit 1 ;;
esac
EOF
cat > "${work}/bin/crreview-resolve" << EOF
#!/bin/sh
dir="\$(basename -- "\$(pwd)")"
args=""
: > "${work}/prerequisite-dirs/\${dir}"
while [ "\$#" -ne 0 ]; do
  case "\$1" in
    --prerequisite-dir)
      printf '%s\n' "\${2#"${scan}/"}" >> "${work}/prerequisite-dirs/\${dir}"
      shift 2
      ;;
    *)
      args="\${args} \$1"
      shift
      ;;
  esac
done
echo "\${dir}\${args}" >> "${work}/runs.log"
case "\${dir}" in
  *-fails)
    echo "crreview-resolve: failing in \${dir}" >&2
    exit 1
    ;;
  *-refuses)
    echo "crreview-resolve: refusing in \${dir}" >&2
    exit 3
    ;;
  proj-branch-feature) echo "crreview-resolve: addressing comments in \${dir}" ;;
  proj-branch-lands) rm -rf "${scan}/proj-branch-lands" ;;
esac
exit 0
EOF
chmod +x "${work}/bin/gh" "${work}/bin/crreview-resolve"
PATH="${work}/bin:${PATH}"
export PATH

# The directory that holds the working copy directories is itself a clone,
# whose branch has an open pull request, so that an ordinary directory in it
# is inside a working tree with a pull request.
git init -q -b outer "${scan}"
git -C "${scan}" remote add origin https://github.com/someone/outer
git -C "${scan}" commit -q --allow-empty -m "Outer commit"

# Usage: make_clone NAME BRANCH [ORG]
# Creates a clone ${scan}/NAME, whose remote is ORG's repository proj on
# GitHub (by default, someone's), and whose current branch is BRANCH.  Each
# clone's commit differs from every other's.
make_clone() {
  git init -q -b "$2" "${scan}/$1"
  git -C "${scan}/$1" remote add origin "https://github.com/${3:-someone}/proj"
  git -C "${scan}/$1" commit -q --allow-empty -m "Commit of $1"
}

make_clone proj main
make_clone proj-branch-feature feature
make_clone proj-branch-landed landed
make_clone proj-branch-lands lands
make_clone proj-branch-feature-copy feature
make_clone proj-branch-other-fails other
make_clone proj-branch-dependent-refuses dependent
make_clone proj-branch-detached detached
git -C "${scan}/proj-branch-detached" checkout -q --detach
make_clone proj-branch-theirs theirs
make_clone proj-branch-warns warns
make_clone proj-branch-broken broken
make_clone proj-local local
git -C "${scan}/proj-local" remote remove origin
# A clone of the upstream repository on a branch of the same name as a pull
# request's head branch in the fork.
make_clone proj-branch-forked forked
make_clone proj-fork-me-branch-forked forked me
# Two directories hold the same pull request; the second one, in the C
# locale's order, is at its head commit.
make_clone Proj-stale current
make_clone proj-branch-current current
# Two directories hold the same pull request, and neither is at its head
# commit.  "Zed-dup" precedes "alpha-dup" in the C locale's order, but not in
# the order of a locale such as en_US.UTF-8.
make_clone Zed-dup dup
make_clone alpha-dup dup
git -C "${scan}/proj" worktree add -q -b wt "${scan}/proj-branch-wt"
ln -s proj-branch-feature "${scan}/link-to-feature"
# A clone of another repository.
git init -q -b side "${scan}/outer-branch-side"
git -C "${scan}/outer-branch-side" remote add origin https://github.com/someone/outer
git -C "${scan}/outer-branch-side" commit -q --allow-empty -m "Commit of outer-branch-side"
mkdir "${scan}/plain"
make_clone .hidden hidden

# Usage: open_pr BRANCH HEAD AUTHOR NUMBER [OID]
# Records the open pull request NUMBER, which AUTHOR opened, from the branch
# BRANCH of the repository HEAD, such as "someone/proj", whose head commit is
# OID (by default, one that no directory has).
open_pr() {
  echo "$2 $3 ${5:-0000000000000000000000000000000000000000} https://github.com/someone/proj/pull/$4" \
    >> "${work}/prs/$1"
}
open_pr feature someone/proj me 1
open_pr other someone/proj me 3
open_pr dependent someone/proj me 16
open_pr wt someone/proj me 4
open_pr detached someone/proj me 5
# A detached HEAD would be mistaken for a branch named "HEAD".
open_pr HEAD someone/proj me 15
open_pr hidden someone/proj me 6
echo "someone/outer me 0000000000000000000000000000000000000000 https://github.com/someone/outer/pull/7" \
  > "${work}/prs/outer"
echo "someone/outer me 0000000000000000000000000000000000000000 https://github.com/someone/outer/pull/17" \
  > "${work}/prs/side"
open_pr theirs someone/proj alice 8
open_pr warns someone/proj me 9
open_pr local someone/proj me 10
open_pr forked me/proj me 11
open_pr current someone/proj me 12 "$(git -C "${scan}/proj-branch-current" rev-parse HEAD)"
open_pr main someone/proj me 13
open_pr dup someone/proj me 14
open_pr lands someone/proj me 18
# The prerequisites of #1 are #4, of its repository, and someone/outer#17,
# of another repository, both of which are in directories where a run is,
# and #8, whose directory is skipped.  The prerequisites of #4 are #12 and
# #18, whose directory its run removes.  #12 lands after #1, which makes a
# cycle.  The other pull requests have no prerequisites.
printf '%s\n' "Land after #4." "land after someone/outer#17 and #8." > "${work}/prs/feature.body"
printf '%s\n' "Land after https://github.com/someone/proj/pull/12." "Land after #18." > "${work}/prs/wt.body"
printf '%s\n' "Some text." "Land after #1." > "${work}/prs/current.body"
echo "HTTP 502: Bad Gateway" > "${work}/prs/broken.error"

# A locale whose order differs from the C locale's, if one is installed.
locale="$(locale -a 2> /dev/null | grep -i -x -m 1 'en_US\.utf-*8')"

# A run in each directory that holds an open pull request, once per pull
# request, despite failures.
: > "${work}/runs.log"
output="$(CDPATH='' cd -- "${scan}" \
  && LC_ALL="${locale}" GH_REPO=someone/outer "${CRREVIEW_RESOLVE_ALL}" --agent codex < /dev/null 2>&1)"
run_status="$?"
if [ "${run_status}" -ne 1 ]; then
  fail "the exit status is ${run_status}, not 1, although a crreview-resolve run failed and another refused"
fi
expected="Zed-dup --quiet --agent codex
outer-branch-side --quiet --agent codex
proj-branch-current --quiet --agent codex
proj-branch-dependent-refuses --quiet --agent codex
proj-branch-feature --quiet --agent codex
proj-branch-lands --quiet --agent codex
proj-branch-other-fails --quiet --agent codex
proj-branch-warns --quiet --agent codex
proj-branch-wt --quiet --agent codex
proj-fork-me-branch-forked --quiet --agent codex"
if [ "$(cat "${work}/runs.log")" != "${expected}" ]; then
  fail "the runs are:
$(cat "${work}/runs.log")
not:
${expected}"
fi
# Each run gets the directories of the runs for its prerequisites of the
# same repository and for theirs, but not its own directory, the directories
# that are skipped, or a directory that an earlier run removed.
# Usage: check_prerequisite_dirs NAME EXPECTED
# Checks that the run in the directory NAME got the prerequisite directories
# EXPECTED, one per line.
check_prerequisite_dirs() {
  if [ "$(cat "${work}/prerequisite-dirs/$1")" != "$2" ]; then
    fail "the prerequisite directories of $1 are:
$(cat "${work}/prerequisite-dirs/$1")
not:
$2"
  fi
}
check_prerequisite_dirs proj-branch-feature "proj-branch-current
proj-branch-lands
proj-branch-wt"
check_prerequisite_dirs proj-branch-wt "proj-branch-current
proj-branch-feature"
check_prerequisite_dirs proj-branch-current "proj-branch-feature
proj-branch-lands
proj-branch-wt"
check_prerequisite_dirs proj-branch-warns ""
check_prerequisite_dirs outer-branch-side ""
case "${output}" in
  *"skipping proj-branch-feature-copy, whose pull request https://github.com/someone/proj/pull/1 is also in proj-branch-feature"*) ;;
  *) fail "the output does not report the duplicate pull request: ${output}" ;;
esac
case "${output}" in
  *"skipping Proj-stale, whose pull request https://github.com/someone/proj/pull/12 is also in proj-branch-current"*) ;;
  *) fail "the output does not report the stale duplicate: ${output}" ;;
esac
case "${output}" in
  *"skipping alpha-dup, whose pull request https://github.com/someone/proj/pull/14 is also in Zed-dup"*) ;;
  *) fail "the output does not report the duplicate in locale order: ${output}" ;;
esac
case "${output}" in
  *"skipping proj-branch-theirs, whose pull request https://github.com/someone/proj/pull/8 is by alice"*) ;;
  *) fail "the output does not report the pull request by someone else: ${output}" ;;
esac
case "${output}" in
  *"cannot list the pull requests from someone/proj:broken:
HTTP 502: Bad Gateway
"*"cannot find the pull request of proj-branch-broken"*) ;;
  *) fail "the output does not report the failure of gh: ${output}" ;;
esac
case "${output}" in
  *"cannot find the pull request of proj-local"*) fail "a clone without a GitHub remote is reported: ${output}" ;;
esac
# The list of failures extends to the refusals, if any, or else to the end.
failures=$(printf '%s\n' "${output}" \
  | sed -n '/^crreview-resolve-all: crreview-resolve failed in:$/,/^crreview-resolve-all: crreview-resolve refused/p')
case "${failures}" in
  *"proj-branch-dependent-refuses"*) fail "a refusal is reported as a failure: ${output}" ;;
esac
case "${output}" in
  *"crreview-resolve failed in:
proj-branch-other-fails
crreview-resolve-all: crreview-resolve refused"*) ;;
  *) fail "the output does not report the failed run: ${output}" ;;
esac
# The refusal comes last, with a command that addresses the comments in an
# interactive session of the agent.
case "${output}" in
  *"crreview-resolve refused to run an agent in"*"by running each of these commands:
cd ${scan}/proj-branch-dependent-refuses && codex '\$crreview-resolve'") ;;
  *) fail "the output does not end with the refusal and its command: ${output}" ;;
esac
# A header precedes the output of each run that prints something, and only
# such a run.
case "${output}" in
  *"===== proj-branch-feature: https://github.com/someone/proj/pull/1
crreview-resolve: addressing comments in proj-branch-feature"*) ;;
  *) fail "the output of a run is not preceded by its header: ${output}" ;;
esac
case "${output}" in
  *"===== proj-branch-other-fails: https://github.com/someone/proj/pull/3
crreview-resolve: failing in proj-branch-other-fails"*) ;;
  *) fail "the error output of a run is not preceded by its header: ${output}" ;;
esac
case "${output}" in
  *"===== proj-branch-wt:"*) fail "a run that printed nothing has a header: ${output}" ;;
esac
if grep -q -- 'head=[^ ]*:main ' "${work}/gh.log"; then
  fail "the pull requests of the default branch were queried"
fi

# -C, and no --agent.  A refusal, without a failure, makes the exit status 3.
# The list of refusals is on the standard error.
rm -rf "${scan}/proj-branch-other-fails" "${work}/prs/broken.error"
: > "${work}/runs.log"
errors="$("${CRREVIEW_RESOLVE_ALL}" -C "${scan}" 2>&1 > /dev/null)"
run_status="$?"
if [ "${run_status}" -ne 3 ]; then
  fail "the exit status is ${run_status}, not 3, although every run succeeded or refused: ${errors}"
fi
case "${errors}" in
  *"crreview-resolve refused to run an agent in"*"by running each of these commands:
cd ${scan}/proj-branch-dependent-refuses && claude /crreview-resolve") ;;
  *) fail "the standard error does not end with the refusal and its command: ${errors}" ;;
esac
expected="Zed-dup --quiet
outer-branch-side --quiet
proj-branch-current --quiet
proj-branch-dependent-refuses --quiet
proj-branch-feature --quiet
proj-branch-warns --quiet
proj-branch-wt --quiet
proj-fork-me-branch-forked --quiet"
if [ "$(cat "${work}/runs.log")" != "${expected}" ]; then
  fail "with -C, the runs are:
$(cat "${work}/runs.log")
not:
${expected}"
fi

# --dry-run runs nothing.
: > "${work}/runs.log"
if ! output="$("${CRREVIEW_RESOLVE_ALL}" --dry-run -C "${scan}" 2>&1)"; then
  fail "--dry-run fails: ${output}"
fi
if [ -s "${work}/runs.log" ]; then
  fail "--dry-run ran crreview-resolve: $(cat "${work}/runs.log")"
fi
case "${output}" in
  *"
Would run crreview-resolve in proj-branch-feature for https://github.com/someone/proj/pull/1, which could also push to proj-branch-current, proj-branch-wt
"*) ;;
  *) fail "--dry-run does not report a run and its prerequisite directories: ${output}" ;;
esac
case "${output}" in
  *"
Would run crreview-resolve in proj-branch-warns for https://github.com/someone/proj/pull/9
"*) ;;
  *) fail "--dry-run does not report a run without prerequisite directories: ${output}" ;;
esac

# Usage errors.
"${CRREVIEW_RESOLVE_ALL}" --agent gemini -C "${scan}" > /dev/null 2>&1
if [ "$?" -ne 2 ]; then
  fail "the exit status for an unknown agent is not 2"
fi
"${CRREVIEW_RESOLVE_ALL}" --agent= -C "${scan}" > /dev/null 2>&1
if [ "$?" -ne 2 ]; then
  fail "the exit status for an empty agent is not 2"
fi
output="$("${CRREVIEW_RESOLVE_ALL}" -C "${work}/no-such-dir" 2>&1)"
if [ "$?" -ne 2 ]; then
  fail "the exit status for a nonexistent directory is not 2"
fi
case "${output}" in
  *"cannot change to directory ${work}/no-such-dir"*) ;;
  *) fail "the message for a nonexistent directory does not name it: ${output}" ;;
esac

exit "${status}"
