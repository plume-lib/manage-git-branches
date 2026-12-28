#!/bin/sh

# Tests that `git-push-to` and `git-pull-upstream` commit a merge whose
# conflicts `git rerere` resolved, after checking the resolution, and that
# they stop, with the merge in progress, when they cannot accept the
# resolution:  at conflicts that rerere did not resolve, at a resolution that
# changed text outside the conflict regions, at a conflict other than a
# content conflict, at a file whose sides contain lines that look like
# conflict markers, and at a working tree with other changes.
#
# Usage:
#   tests/test-push-to-rerere.sh
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.

set -e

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
# The summary names each working tree by its path without symbolic links,
# such as /var, which is a symbolic link on macOS.
WORK_DIR="$(CDPATH='' cd -- "${WORK_DIR}" && pwd -P)"

# shellcheck source=lib-git-test-env.sh
. "${TESTS_DIR}/lib-git-test-env.sh"
sanitize_git_env "${WORK_DIR}"

# The test repository contains no build file, so skip compilation.
MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT=1
export MANAGE_GIT_BRANCHES_SKIP_COMPILE_PROJECT

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $*" >&2
  exit 1
}

## Usage: setup_case NAME [FILE]
## Creates a remote under ${WORK_DIR}/NAME with branches "main" and
## "feature", whose changes to FILE (default "file.txt") conflict, and a clone
## of each.  Both sides add the same lines around the lines that conflict, so
## the conflict region differs between the "merge" and "diff3" conflict
## styles.  The repository also contains sub/keep.txt and other.txt.  Sets
## ${cfile} to FILE, ${main_dir} and ${feature_dir} to the clones, ${remote}
## to the remote, and ${feature_head} to the head of "feature".
setup_case() {
  case_dir="${WORK_DIR}/$1"
  cfile="${2:-file.txt}"
  mkdir "${case_dir}"
  remote="${case_dir}/myrepo.git"
  git init -q --bare -b main "${remote}"
  git init -q -b main "${case_dir}/seed"
  printf '%s\n' one two three four five six seven eight nine > "${case_dir}/seed/${cfile}"
  mkdir "${case_dir}/seed/sub"
  printf '%s\n' keep > "${case_dir}/seed/sub/keep.txt"
  printf '%s\n' other > "${case_dir}/seed/other.txt"
  git -C "${case_dir}/seed" add -A
  git -C "${case_dir}/seed" commit -q -m "Initial commit"
  git -C "${case_dir}/seed" remote add origin "${remote}"
  git -C "${case_dir}/seed" push -q --set-upstream origin main
  git -C "${case_dir}/seed" push -q origin main:refs/heads/feature

  main_dir="${case_dir}/myrepo-branch-main"
  feature_dir="${case_dir}/myrepo-branch-feature"
  git clone -q -b main "${remote}" "${main_dir}"
  git clone -q -b feature "${remote}" "${feature_dir}"
  git -C "${main_dir}" config pull.rebase false
  git -C "${feature_dir}" config pull.rebase false

  printf '%s\n' ONE two three four five six SAME SEVEN-main SAME2 eight nine > "${main_dir}/${cfile}"
  git -C "${main_dir}" commit -q -a -m "Change main"
  git -C "${main_dir}" push -q
  printf '%s\n' one two three four five six SAME SEVEN-feature SAME2 eight nine > "${feature_dir}/${cfile}"
  git -C "${feature_dir}" commit -q -a -m "Change feature"
  git -C "${feature_dir}" push -q
  feature_head="$(git -C "${feature_dir}" rev-parse HEAD)"
}

## Usage: commit_feature MESSAGE
## Commits every change in ${feature_dir}, pushes it, and updates
## ${feature_head}.
commit_feature() {
  git -C "${feature_dir}" commit -q -a -m "$1"
  git -C "${feature_dir}" push -q
  feature_head="$(git -C "${feature_dir}" rev-parse HEAD)"
}

## The resolution that `record_resolution` records by default:  it keeps
## both sides.
default_resolution='ONE two three four five six SAME SEVEN-feature SEVEN-main SAME2 eight nine'

## Usage: record_resolution AUTO-UPDATE [LINE...]
## Turns on `git rerere` in ${feature_dir}, with `rerere.autoUpdate` set to
## AUTO-UPDATE, and records a resolution of the merge of main whose ${cfile}
## consists of the LINEs, or else of ${default_resolution}.  Then undoes the
## merge.
record_resolution() {
  git -C "${feature_dir}" config rerere.enabled true
  git -C "${feature_dir}" config rerere.autoUpdate "$1"
  shift
  if [ $# -eq 0 ]; then
    # shellcheck disable=SC2086 # Split the lines at spaces.
    set -- ${default_resolution}
  fi
  git -C "${feature_dir}" fetch -q
  if git -C "${feature_dir}" merge -q --no-edit origin/main > /dev/null 2>&1; then
    fail "the merge has no conflicts"
  fi
  printf '%s\n' "$@" > "${feature_dir}/${cfile}"
  git -C "${feature_dir}" add -- "${cfile}"
  git -C "${feature_dir}" commit -q --no-edit 2> /dev/null
  git -C "${feature_dir}" reset -q --hard "${feature_head}"
}

## Usage: push_to [OPTION...]
## Runs `git-push-to --no-llm OPTION... ${main_dir} ${feature_dir}`.  Sets
## ${push_status} to its exit status and ${push_output} to its output.
push_to() {
  if push_output="$("${COMMANDS_DIR}/git-push-to" --no-llm "$@" "${main_dir}" "${feature_dir}" 2>&1)"; then
    push_status=0
  else
    push_status=$?
  fi
}

## Usage: check_resolved DESCRIPTION MERGE-MESSAGE [LINE...]
## Checks that the command succeeded without reporting a problem merging, and
## pushed the merge of main into feature, with MERGE-MESSAGE as its message,
## and with ${cfile} consisting of the LINEs, or else of ${default_resolution}.
## If ${hook_commit} is not empty, it is the name of a hook, such as
## "pre-commit"; then checks instead that the pushed commit is a child of the
## merge, that its message says that it contains that hook's changes and has
## the trailer that marks such a commit, and that
## ${cfile} has those contents in the pushed commit.
check_resolved() {
  check_description="$1"
  check_message="$2"
  shift 2
  if [ $# -eq 0 ]; then
    # shellcheck disable=SC2086 # Split the lines at spaces.
    set -- ${default_resolution}
  fi
  if [ "${push_status}" -ne 0 ]; then
    fail "${check_description}: the command failed: ${push_output}"
  fi
  case "${push_output}" in
    *"problem merging"*) fail "${check_description}: reported a problem: ${push_output}" ;;
  esac
  remote_head="$(git -C "${remote}" rev-parse refs/heads/feature)"
  if [ "${remote_head}" != "$(git -C "${feature_dir}" rev-parse HEAD)" ]; then
    fail "${check_description}: the merge was not pushed"
  fi
  check_final="${remote_head}"
  if [ -n "${hook_commit:-}" ]; then
    message="$(git -C "${remote}" log -1 --format=%B "${remote_head}")"
    if [ "${message}" != "$(printf '%s\n\n%s' "Apply the changes of the ${hook_commit} hook" "Merge-hook-changes: ${hook_commit}")" ]; then
      fail "${check_description}: the hook's changes are not in a commit of their own: ${message}"
    fi
    if git -C "${remote}" rev-parse --verify --quiet "${remote_head}^2" > /dev/null; then
      fail "${check_description}: the commit of the hook's changes is a merge"
    fi
    remote_head="$(git -C "${remote}" rev-parse "${remote_head}^")"
  fi
  if [ "$(git -C "${remote}" rev-parse "${remote_head}^1")" != "${feature_head}" ] \
    || [ "$(git -C "${remote}" rev-parse "${remote_head}^2")" != "$(git -C "${main_dir}" rev-parse HEAD)" ]; then
    fail "${check_description}: the pushed commit is not the merge of main into feature"
  fi
  if [ "$(git -C "${remote}" show "${check_final}:${cfile}")" != "$(printf '%s\n' "$@")" ]; then
    fail "${check_description}: wrong merge result: $(git -C "${remote}" show "${check_final}:${cfile}")"
  fi
  message="$(git -C "${remote}" log -1 --format=%B "${remote_head}")"
  if [ "${message}" != "${check_message}" ]; then
    fail "${check_description}: wrong merge message: ${message}"
  fi
}

## Usage: check_not_resolved DESCRIPTION DIAGNOSTIC
## Checks that git-push-to failed, pushed nothing, committed nothing, left
## the merge in progress, and printed DIAGNOSTIC.
check_not_resolved() {
  if [ "${push_status}" -eq 0 ]; then
    fail "$1: git-push-to succeeded"
  fi
  if [ "$(git -C "${remote}" rev-parse refs/heads/feature)" != "${feature_head}" ]; then
    fail "$1: pushed to feature"
  fi
  if [ "$(git -C "${feature_dir}" rev-parse HEAD)" != "${feature_head}" ]; then
    fail "$1: HEAD changed"
  fi
  if ! git -C "${feature_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    fail "$1: the merge is not in progress"
  fi
  case "${push_output}" in
    *"$2"*) ;;
    *) fail "$1: wrong diagnostic: ${push_output}" ;;
  esac
}

## A conflict that rerere did not resolve stops git-push-to.
setup_case unresolved
push_to
check_not_resolved "unresolved conflict" "conflicted: file.txt"

## A resolution that rerere recorded is checked and committed, whether or not
## rerere stages the files that it resolves, and in the conflict style that
## the repository's configuration gives, under which rerere recorded the
## resolution.
for style in merge diff3; do
  for auto_update in false true; do
    setup_case "rerere-${style}-${auto_update}"
    git -C "${feature_dir}" config merge.conflictStyle "${style}"
    record_resolution "${auto_update}"
    push_to
    check_resolved "rerere (${style}, autoUpdate ${auto_update})" "Merge branch 'main' into feature"
  done
done

## A conflicted file whose name git would quote is handled.
setup_case unusual-name 'odd "name" \ here.txt'
record_resolution false
push_to
check_resolved "unusual file name" "Merge branch 'main' into feature"

## `git-pull-upstream` handles a resolution that rerere recorded, even when it
## runs in a subdirectory.
setup_case pull-upstream
record_resolution false
if push_output="$(cd "${feature_dir}/sub" && "${COMMANDS_DIR}/git-pull-upstream" 2>&1)"; then
  push_status=0
else
  push_status=$?
fi
check_resolved "git-pull-upstream in a subdirectory" "Merge remote-tracking branch 'origin/main' into feature"

## A recorded resolution that also changed a line that merged cleanly is
## refused.
setup_case rerere-clean
# shellcheck disable=SC2046 # Split the lines at spaces.
record_resolution false $(printf '%s\n' "${default_resolution}" | sed -e 's/three/THREE/')
push_to
check_not_resolved "resolution that changed a clean line" \
  "file.txt: the text before the first conflict region changed"

## A conflict other than a content conflict is refused, even beside a file
## whose conflicts rerere resolved.
setup_case modify-delete
record_resolution false
git -C "${main_dir}" rm -q other.txt
git -C "${main_dir}" commit -q -m "Delete other.txt"
git -C "${main_dir}" push -q
printf '%s\n' changed > "${feature_dir}/other.txt"
commit_feature "Change other.txt"
push_to
check_not_resolved "modify/delete conflict" \
  "other.txt has a conflict other than a content conflict"

## Git runs no merge driver for a modify/delete conflict, so the diagnostic
## does not blame the driver of a file that has one.
setup_case modify-delete-driver
record_resolution false
git -C "${main_dir}" rm -q other.txt
git -C "${main_dir}" commit -q -m "Delete other.txt"
git -C "${main_dir}" push -q
printf '%s\n' changed > "${feature_dir}/other.txt"
commit_feature "Change other.txt"
printf '%s\n' 'other.txt merge=missing' > "${feature_dir}/.git/info/attributes"
git -C "${feature_dir}" config merge.missing.driver "no-such-merge-driver %O %A %B"
push_to
check_not_resolved "modify/delete conflict with a merge driver" \
  "other.txt has a conflict other than a content conflict"

## Git runs no merge driver for a conflict between symbolic links, so the
## diagnostic does not blame the driver of one.
setup_case symlink-driver
record_resolution false
ln -s target-main "${main_dir}/link"
git -C "${main_dir}" add link
git -C "${main_dir}" commit -q -m "Add link"
git -C "${main_dir}" push -q
ln -s target-feature "${feature_dir}/link"
git -C "${feature_dir}" add link
commit_feature "Add link"
printf '%s\n' 'link merge=mydriver' > "${feature_dir}/.git/info/attributes"
git -C "${feature_dir}" config merge.mydriver.driver "false %O %A %B"
push_to
check_not_resolved "symbolic-link conflict with a merge driver" \
  "link has a conflict other than a content conflict"

## Usage: check_merge_driver CASE COMMAND DIAGNOSTIC [ATTRIBUTES-FILE]
## Checks that a conflicted file whose merge driver, which runs COMMAND,
## fails or cannot run is refused, with DIAGNOSTIC, even beside a file whose
## conflicts rerere resolved.  CASE names the test case.  Without the driver,
## the two sides' changes to other.txt would merge cleanly.  The driver is
## selected in ATTRIBUTES-FILE, relative to ${feature_dir} (default
## .git/info/attributes).
check_merge_driver() {
  setup_case "$1"
  record_resolution false
  printf '%s\n' other-main 2 3 4 5 > "${main_dir}/other.txt"
  git -C "${main_dir}" commit -q -a -m "Change the first line of other.txt"
  git -C "${main_dir}" push -q
  printf '%s\n' other 2 3 4 5-feature > "${feature_dir}/other.txt"
  commit_feature "Change the last line of other.txt"
  printf '%s\n' 'other.txt merge=mydriver' > "${feature_dir}/${4:-.git/info/attributes}"
  git -C "${feature_dir}" config merge.mydriver.driver "$2"
  push_to
  check_not_resolved "$1" "the merge driver \"mydriver\" of other.txt $3"
}

check_merge_driver missing-merge-driver "no-such-merge-driver %O %A %B" \
  "could not run, because its program no-such-merge-driver is not on the PATH"
check_merge_driver indented-missing-merge-driver "  no-such-merge-driver %O %A %B" \
  "could not run, because its program no-such-merge-driver is not on the PATH"
check_merge_driver failing-merge-driver "false %O %A %B" "failed,"
# shellcheck disable=SC2088 # The tilde is for the shell that git runs.
check_merge_driver tilde-merge-driver "~/no-such-merge-driver-dir/driver %O %A %B" \
  "could not run, because its program ${HOME}/no-such-merge-driver-dir/driver does not exist or is not executable"
check_merge_driver assignment-merge-driver "LC_ALL=C no-such-merge-driver %O %A %B" \
  "failed or could not run,"
check_merge_driver shell-operator-merge-driver "false;exit 1" \
  "failed or could not run,"
# A driver that writes partial output does not leave HEAD's version.
check_merge_driver partial-output-merge-driver "printf partial > %A; exit 1" \
  "failed, so git left other.txt without conflict markers"
# Git applies the attributes of an untracked .gitattributes file.
check_merge_driver untracked-attributes-merge-driver "no-such-merge-driver %O %A %B" \
  "could not run, because its program no-such-merge-driver is not on the PATH" \
  .gitattributes

## A file whose sides contain a line that looks like a conflict marker is
## refused, even if rerere resolved its conflicts.
setup_case marker-like
printf '%s\n' one two three four five six SAME SEVEN-feature SAME2 eight '>>>>>>> nine' \
  > "${feature_dir}/file.txt"
commit_feature "Add a line that looks like a conflict marker"
record_resolution false ONE two three four five six SAME SEVEN-feature SEVEN-main SAME2 eight '>>>>>>> nine'
push_to
check_not_resolved "a line that looks like a conflict marker" \
  "file.txt contains lines that look like conflict markers"

## The same holds when one side renamed the file, so that the other side
## has it under its old name.
setup_case marker-like-renamed
git -C "${main_dir}" mv file.txt moved.txt
git -C "${main_dir}" commit -q -m "Rename file.txt"
git -C "${main_dir}" push -q
printf '%s\n' one two three four five six SAME SEVEN-feature SAME2 eight '>>>>>>> nine' \
  > "${feature_dir}/file.txt"
commit_feature "Add a line that looks like a conflict marker"
cfile=moved.txt
record_resolution false ONE two three four five six SAME SEVEN-feature SEVEN-main SAME2 eight '>>>>>>> nine'
push_to
check_not_resolved "a line that looks like a conflict marker, in a renamed file" \
  "moved.txt contains lines that look like conflict markers"

## A line "=======" in the resolution is accepted if a side contains one,
## such as a Markdown heading's underline.  rerere cannot parse a conflict
## region that contains such a line unless the conflict markers are longer,
## as the attribute `conflict-marker-size` makes them.
setup_case separator
printf '%s\n' 'file.txt conflict-marker-size=10' > "${feature_dir}/.gitattributes"
git -C "${feature_dir}" add .gitattributes
printf '%s\n' one two three four five six SAME SEVEN-feature '=======' SAME2 eight nine \
  > "${feature_dir}/file.txt"
commit_feature "Underline a heading"
record_resolution false ONE two three four five six SAME SEVEN-feature '=======' SEVEN-main SAME2 eight nine
push_to
check_resolved "a line that looks like a separator" "Merge branch 'main' into feature" \
  ONE two three four five six SAME SEVEN-feature '=======' SEVEN-main SAME2 eight nine

## A change in the working tree is refused before the merge starts.
setup_case other-change
record_resolution false
printf '%s\n' changed > "${feature_dir}/sub/keep.txt"
push_to
if [ "${push_status}" -eq 0 ]; then
  fail "another change in the working tree: git-push-to succeeded"
fi
if [ "$(git -C "${feature_dir}" rev-parse HEAD)" != "${feature_head}" ] \
  || git -C "${feature_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
  fail "another change in the working tree: git-push-to started the merge"
fi
case "${push_output}" in
  *"the working tree of ${feature_dir} has uncommitted changes"*) ;;
  *) fail "another change in the working tree: wrong diagnostic: ${push_output}" ;;
esac

## A change in the working tree other than a merge in progress is refused
## when the merge is finished.
setup_case other-change-in-merge
record_resolution false
git -C "${feature_dir}" fetch -q
# Without rerere, the merge leaves the conflicted file as git wrote it, so
# that `git-push-to` does not take rerere's resolution for someone's edit.
if git -C "${feature_dir}" -c rerere.enabled=false merge -q --no-edit origin/main > /dev/null 2>&1; then
  fail "the merge has no conflicts"
fi
printf '%s\n' changed > "${feature_dir}/sub/keep.txt"
push_to
check_not_resolved "another change in the working tree during a merge" \
  "changed, but not conflicted: sub/keep.txt"

## The lines of a hook that, like a formatter's, rejects a commit after
## lowercasing file.txt, and accepts a commit whose file.txt is lowercase.
lowercase_hook="tr 'A-Z' 'a-z' < file.txt > hook.tmp
if cmp -s file.txt hook.tmp; then rm hook.tmp; exit 0; fi
mv hook.tmp file.txt
exit 1"

## Usage: check_no_retry DESCRIPTION
## Checks that git-push-to did not commit again after a hook rejected a
## commit.
check_no_retry() {
  case "${push_output}" in
    *": committing again"*) fail "$1: committed again: ${push_output}" ;;
  esac
}

## Usage: hook_runs
## Prints the number of times that a hook that begins with ${count_hook_run}
## ran in ${feature_dir}.
# shellcheck disable=SC2016 # The hook expands the command substitution.
count_hook_run='echo ran >> "$(git rev-parse --git-path hook-runs)"'
hook_runs() {
  hook_runs_file="$(git -C "${feature_dir}" rev-parse --path-format=absolute --git-path hook-runs)"
  if [ -e "${hook_runs_file}" ]; then
    wc -l < "${hook_runs_file}" | tr -d ' '
  else
    echo 0
  fi
}

## Usage: check_merge_content DESCRIPTION FILE LINE...
## Checks that FILE consists of the LINEs in the merge whose child, the pushed
## commit, contains a hook's changes, so that the merge has none of them.
check_merge_content() {
  cmc_description="$1"
  cmc_file="$2"
  shift 2
  cmc_content="$(git -C "${remote}" show "refs/heads/feature^:${cmc_file}")"
  if [ "${cmc_content}" != "$(printf '%s\n' "$@")" ]; then
    fail "${cmc_description}: the merge has the hook's changes to ${cmc_file}: ${cmc_content}"
  fi
}

## A pre-commit hook that rejects the merge commit after reformatting the
## merged file does not stop git-push-to, which commits the merge and then, in
## a commit of its own, the hook's changes.
setup_case hook-reformats
record_resolution false
install_git_hook "${feature_dir}" pre-commit "${lowercase_hook}"
push_to
hook_commit=pre-commit
check_resolved "a hook that reformats the merged file" "Merge branch 'main' into feature" \
  one two three four five six same seven-feature seven-main same2 eight nine
hook_commit=''
# shellcheck disable=SC2086 # Split the lines at spaces.
check_merge_content "a hook that reformats the merged file" file.txt ${default_resolution}
case "${push_output}" in
  *"the pre-commit hook changed file.txt"*) ;;
  *) fail "a hook that reformats the merged file: no diagnostic about the hook: ${push_output}" ;;
esac

## Usage: check_no_hook_notice DESCRIPTION
## Checks that the summary file ${summary} has no line that asks for a review
## of a hook's changes to a file, which need no review.
## DESCRIPTION names the test case; used for diagnostics.
check_no_hook_notice() {
  # `grep` returns 1 if no line matches, and 2 if it cannot read the summary.
  if grep -q -F -- "hook changed" "${summary}"; then
    fail "$1: a summary line about the hook's changes: $(cat "${summary}")"
  elif [ $? -ne 1 ]; then
    fail "$1: cannot read the summary ${summary}"
  fi
}

## Usage: check_failure_summary DESCRIPTION REASON
## Checks that the summary file ${summary} says that the pre-commit hook
## rejected the commit in ${feature_dir}, and then REASON, such as "not
## committing again, because ...", and that the merge is in progress there,
## as it does after a hook failure stops git-push-to.
## DESCRIPTION names the test case; used for diagnostics.
check_failure_summary() {
  if ! grep -q -x -F -- "in ${feature_dir}: the pre-commit hook rejected the commit; $2" "${summary}"; then
    fail "$1: the summary does not report the hook failure: $(cat "${summary}")"
  fi
  if ! grep -q -F -- "is in progress in ${feature_dir}." "${summary}"; then
    fail "$1: the summary does not report the merge in progress: $(cat "${summary}")"
  fi
}

## Usage: check_unstaged_notice DESCRIPTION RESULT
## Checks that the summary file ${summary} has a line that says that
## other.txt changed after the pre-commit hook's changes were staged and asks
## for a review of its changes, which RESULT, such as "are not staged".
## DESCRIPTION names the test case; used for diagnostics.
check_unstaged_notice() {
  if ! grep -q -x -F -- "in ${feature_dir}: other.txt changed after the pre-commit hook's changes were staged; review its changes, which $2" "${summary}"; then
    fail "$1: no summary line about the later change to other.txt: $(cat "${summary}")"
  fi
}

## A hook that, like one that formats the whole project, rejects the commit
## after reformatting a file that the merge does not change, does not stop
## git-push-to, which commits that file too, as the hook left it, and does
## not list it for review.  The hook runs only twice.
setup_case hook-changes-other
record_resolution false
install_git_hook "${feature_dir}" pre-commit "${count_hook_run}
tr 'a-z' 'A-Z' < other.txt > hook.tmp
if cmp -s other.txt hook.tmp; then rm hook.tmp; exit 0; fi
mv hook.tmp other.txt
exit 1"
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
hook_commit=pre-commit
check_resolved "a hook that reformats another file" "Merge branch 'main' into feature"
hook_commit=''
check_merge_content "a hook that reformats another file" other.txt other
if [ "$(git -C "${remote}" show refs/heads/feature:other.txt)" != OTHER ]; then
  fail "a hook that reformats another file: the merge lacks the hook's change: $(git -C "${remote}" show refs/heads/feature:other.txt)"
fi
check_no_hook_notice "a hook that reformats another file"
if [ "$(hook_runs)" -ne 2 ]; then
  fail "a hook that reformats another file: the hook ran $(hook_runs) times"
fi

## A hook that rejects every commit, changing a file that the merge does not
## change each time, stops git-push-to, with its first change to that file
## staged and its second not staged, and lists the second change for review.
setup_case hook-changes-other-fails
record_resolution false
install_git_hook "${feature_dir}" pre-commit 'echo hooked >> other.txt' 'exit 1'
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
check_not_resolved "a hook that always fails after changing another file" "cannot commit the merge"
if [ "$(git -C "${feature_dir}" show :other.txt)" != "$(printf '%s\n' other hooked)" ]; then
  fail "a hook that always fails after changing another file: the hook's change is not staged: $(git -C "${feature_dir}" show :other.txt)"
fi
case "${push_output}" in
  *"because the commit failed; the changes that the pre-commit hook made when it rejected the commit are staged; the working tree has later changes, which are not staged"*) ;;
  *) fail "a hook that always fails after changing another file: no diagnostic about the staged changes: ${push_output}" ;;
esac
check_no_hook_notice "a hook that always fails after changing another file"
check_failure_summary "a hook that always fails after changing another file" \
  "not committed again, because the commit failed; the changes that the pre-commit hook made when it rejected the commit are staged; the working tree has later changes, which are not staged"
check_unstaged_notice "a hook that always fails after changing another file" "are not staged"

## A hook that rejects the commit after reformatting a file that the merge
## does not change and creating a file stops git-push-to.
setup_case hook-changes-other-creates-file
record_resolution false
install_git_hook "${feature_dir}" pre-commit 'echo generated > generated.txt' 'echo hooked >> other.txt' 'exit 1'
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
check_not_resolved "a hook that changes another file and creates a file" \
  "the pre-commit hook created or deleted an untracked file"
check_no_retry "a hook that changes another file and creates a file"
check_no_hook_notice "a hook that changes another file and creates a file"
check_failure_summary "a hook that changes another file and creates a file" \
  "not committing again, because the pre-commit hook created or deleted an untracked file; the pre-commit hook's changes to other.txt are not staged"

## A hook that rejects the commit after creating a file, without changing a
## tracked file, stops git-push-to, which reports why it does not commit
## again.
setup_case hook-only-creates-file
record_resolution false
install_git_hook "${feature_dir}" pre-commit 'echo generated > generated.txt' 'exit 1'
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
check_not_resolved "a hook that only creates a file" \
  "the pre-commit hook created or deleted an untracked file"
check_no_retry "a hook that only creates a file"
check_failure_summary "a hook that only creates a file" \
  "not committing again, because the pre-commit hook created or deleted an untracked file"

## A hook that rejects the commit after changing a file that the merge does
## not change, and that changes it again when the second commit runs it,
## although it then accepts the commit, does not stop git-push-to, which
## lists the hook's second change to that file for review:  the commit
## includes the hook's first change to it, but not its second.
setup_case hook-changes-other-again
record_resolution false
# shellcheck disable=SC2016 # The hook expands ${marker}.
install_git_hook "${feature_dir}" pre-commit 'echo hooked >> other.txt' \
  'marker="$(git rev-parse --git-path hook-ran)"' \
  'if [ -e "${marker}" ]; then exit 0; fi' \
  ': > "${marker}"' \
  'exit 1'
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
hook_commit=pre-commit
check_resolved "a hook that changes another file again" "Merge branch 'main' into feature"
hook_commit=''
check_merge_content "a hook that changes another file again" other.txt other
if [ "$(git -C "${remote}" show refs/heads/feature:other.txt)" != "$(printf '%s\n' other hooked)" ]; then
  fail "a hook that changes another file again: the merge lacks the hook's first change: $(git -C "${remote}" show refs/heads/feature:other.txt)"
fi
check_no_hook_notice "a hook that changes another file again"
check_unstaged_notice "a hook that changes another file again" "are not committed"

## A hook that rejects the commit after reformatting the merged file and
## creating a file stops git-push-to.
setup_case hook-creates-file
record_resolution false
install_git_hook "${feature_dir}" pre-commit 'echo generated > generated.txt' "${lowercase_hook}"
push_to
check_not_resolved "a hook that creates a file" "cannot commit the merge"
check_no_retry "a hook that creates a file"

## A hook that rejects every commit, changing the merged file each time, stops
## git-push-to after one more commit.
setup_case hook-always-fails
record_resolution false
install_git_hook "${feature_dir}" pre-commit 'echo hooked >> file.txt' 'exit 1'
push_to
check_not_resolved "a hook that always fails" "cannot commit the merge"
if [ "$(grep -c -x hooked "${feature_dir}/file.txt")" -ne 2 ]; then
  fail "a hook that always fails: the hook did not run exactly twice"
fi

## Usage: setup_clean_case NAME
## As `setup_case`, but feature changes other.txt rather than file.txt, so
## that the merge of main into feature has no conflicts.
setup_clean_case() {
  setup_case "$1"
  git -C "${feature_dir}" reset -q --hard HEAD~1
  printf '%s\n' other-feature > "${feature_dir}/other.txt"
  git -C "${feature_dir}" commit -q -a -m "Change other.txt on feature"
  git -C "${feature_dir}" push -q --force
  feature_head="$(git -C "${feature_dir}" rev-parse HEAD)"
}

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after reformatting the merged file does not stop git-push-to,
## which runs the hook again and commits the file as the hook left it.
setup_clean_case pre-merge-commit-reformats
install_git_hook "${feature_dir}" pre-merge-commit "${lowercase_hook}"
install_git_hook "${feature_dir}" pre-commit "${lowercase_hook}"
push_to
hook_commit=pre-merge-commit
check_resolved "a pre-merge-commit hook that reformats the merged file" \
  "Merge branch 'main' into feature" \
  one two three four five six same seven-main same2 eight nine
hook_commit=''
check_merge_content "a pre-merge-commit hook that reformats the merged file" file.txt \
  ONE two three four five six SAME SEVEN-main SAME2 eight nine
case "${push_output}" in
  *"the pre-merge-commit hook changed file.txt"*) ;;
  *) fail "a pre-merge-commit hook that reformats the merged file: no diagnostic about the hook: ${push_output}" ;;
esac

## If `commit.gpgSign` is true, then both the merge and the commit of the
## hook's changes are signed.
setup_clean_case pre-merge-commit-reformats-signed
install_git_hook "${feature_dir}" pre-merge-commit "${lowercase_hook}"
# Signs nothing, but writes what git expects of `gpg`.
cat > "${case_dir}/fake-gpg" << 'END'
#!/bin/sh
cat > /dev/null
echo '[GNUPG:] SIG_CREATED ' >&2
printf '%s\n' '-----BEGIN PGP SIGNATURE-----' '' 'fake' '-----END PGP SIGNATURE-----'
END
chmod +x "${case_dir}/fake-gpg"
git -C "${feature_dir}" config gpg.program "${case_dir}/fake-gpg"
git -C "${feature_dir}" config commit.gpgSign true
push_to
hook_commit=pre-merge-commit
check_resolved "a hook that reformats a signed merge" "Merge branch 'main' into feature" \
  one two three four five six same seven-main same2 eight nine
hook_commit=''
for signed_commit in HEAD HEAD^; do
  if ! git -C "${feature_dir}" cat-file commit "${signed_commit}" | grep -q '^gpgsig'; then
    fail "a hook that reformats a signed merge: ${signed_commit} is not signed"
  fi
done

## If git-push-to cannot read the parents or the message of the merge, it
## keeps the merge, which then contains the hook's changes.
real_git="$(command -v git)"
for unreadable in parents message; do
  setup_clean_case "pre-merge-commit-reformats-no-${unreadable}"
  install_git_hook "${feature_dir}" pre-merge-commit "${lowercase_hook}"
  # Each value is a `case` pattern that matches the arguments of the `git`
  # command that fails.
  case "${unreadable}" in
    parents) failing_arguments='"rev-parse "*"^@"' ;;
    message) failing_arguments='"cat-file commit "*' ;;
  esac
  mkdir "${case_dir}/bin"
  cat > "${case_dir}/bin/git" << END
#!/bin/sh
case "\$*" in
  ${failing_arguments}) exit 127 ;;
esac
exec "${real_git}" "\$@"
END
  chmod +x "${case_dir}/bin/git"
  original_path="${PATH}"
  PATH="${case_dir}/bin:${PATH}"
  push_to
  PATH="${original_path}"
  check_resolved "a merge whose ${unreadable} cannot be read" "Merge branch 'main' into feature" \
    one two three four five six same seven-main same2 eight nine
  case "${push_output}" in
    *"cannot commit the pre-merge-commit hook's changes separately"*) ;;
    *) fail "a merge whose ${unreadable} cannot be read: no diagnostic: ${push_output}" ;;
  esac
done

## A pre-merge-commit hook that rejects the files as it left them stops
## git-push-to.
setup_clean_case pre-merge-commit-always-fails
install_git_hook "${feature_dir}" pre-merge-commit 'echo hooked >> file.txt' 'exit 1'
push_to
check_not_resolved "a pre-merge-commit hook that always fails" "cannot commit the merge"
case "${push_output}" in
  *"the pre-merge-commit hook, run again, failed"*) ;;
  *) fail "a pre-merge-commit hook that always fails: the hook did not run again: ${push_output}" ;;
esac

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after reformatting the merged file, and that, like lint-staged,
## changes and stages another file when it runs again, although it then
## accepts the commit, stops git-push-to.
setup_clean_case pre-merge-commit-stages-again
# shellcheck disable=SC2016 # The hook expands ${marker}.
install_git_hook "${feature_dir}" pre-merge-commit \
  'marker="$(git rev-parse --git-path hook-ran)"' \
  'if [ -e "${marker}" ]; then echo hooked >> sub/keep.txt; git add sub/keep.txt; exit 0; fi' \
  ': > "${marker}"' \
  "${lowercase_hook}"
push_to
check_not_resolved "a pre-merge-commit hook that stages a change when run again" \
  "the pre-merge-commit hook, run again, staged a change; the changes that the pre-merge-commit hook made when it rejected the commit are staged; later changes are staged too"

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after reformatting the merged file, and that changes another
## file when it runs again, although it then accepts the commit, stops
## git-push-to.
setup_clean_case pre-merge-commit-changes-again
# shellcheck disable=SC2016 # The hook expands ${marker}.
install_git_hook "${feature_dir}" pre-merge-commit \
  'marker="$(git rev-parse --git-path hook-ran)"' \
  'if [ -e "${marker}" ]; then echo hooked >> sub/keep.txt; exit 0; fi' \
  ': > "${marker}"' \
  "${lowercase_hook}"
push_to
check_not_resolved "a pre-merge-commit hook that changes a file when run again" \
  "the pre-merge-commit hook, run again, changed a file; the changes that the pre-merge-commit hook made when it rejected the commit are staged; the working tree has later changes, which are not staged"

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after reformatting the merged file, and that creates a file when
## it runs again, although it then accepts the commit, stops git-push-to.
setup_clean_case pre-merge-commit-creates-again
# shellcheck disable=SC2016 # The hook expands ${marker}.
install_git_hook "${feature_dir}" pre-merge-commit \
  'marker="$(git rev-parse --git-path hook-ran)"' \
  'if [ -e "${marker}" ]; then echo generated > generated.txt; exit 0; fi' \
  ': > "${marker}"' \
  "${lowercase_hook}"
push_to
check_not_resolved "a pre-merge-commit hook that creates a file when run again" \
  "the pre-merge-commit hook, run again, created or deleted an untracked file; the changes that the pre-merge-commit hook made when it rejected the commit are staged; the working tree has later changes, which are not staged"

## A pre-merge-commit hook that, like one that formats the whole project,
## rejects the commit of a merge without conflicts after reformatting a file
## that the merge does not change, does not stop git-push-to, which commits
## that file too, as the hook left it, and does not list it for review.
setup_clean_case pre-merge-commit-changes-other
install_git_hook "${feature_dir}" pre-merge-commit \
  "tr 'a-z' 'A-Z' < sub/keep.txt > hook.tmp
if cmp -s sub/keep.txt hook.tmp; then rm hook.tmp; exit 0; fi
mv hook.tmp sub/keep.txt
exit 1"
summary="${case_dir}/summary.txt"
push_to --summary "${summary}"
hook_commit=pre-merge-commit
check_resolved "a pre-merge-commit hook that reformats another file" \
  "Merge branch 'main' into feature" \
  ONE two three four five six SAME SEVEN-main SAME2 eight nine
hook_commit=''
check_merge_content "a pre-merge-commit hook that reformats another file" sub/keep.txt keep
if [ "$(git -C "${remote}" show refs/heads/feature:sub/keep.txt)" != KEEP ]; then
  fail "a pre-merge-commit hook that reformats another file: the merge lacks the hook's change: $(git -C "${remote}" show refs/heads/feature:sub/keep.txt)"
fi
check_no_hook_notice "a pre-merge-commit hook that reformats another file"

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after changing and staging a file stops git-push-to, which does
## not commit again.
setup_clean_case pre-merge-commit-stages
install_git_hook "${feature_dir}" pre-merge-commit 'echo hooked >> sub/keep.txt' 'git add sub/keep.txt' 'exit 1'
push_to
check_not_resolved "a pre-merge-commit hook that stages a change" \
  "the pre-merge-commit hook rejected the commit; not committing again, because the pre-merge-commit hook staged a change"
check_no_retry "a pre-merge-commit hook that stages a change"

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts after deleting a file stops git-push-to, which does not commit
## again.
setup_clean_case pre-merge-commit-deletes
install_git_hook "${feature_dir}" pre-merge-commit 'rm sub/keep.txt' 'exit 1'
push_to
check_not_resolved "a pre-merge-commit hook that deletes a file" \
  "the pre-merge-commit hook rejected the commit; not committing again, because the pre-merge-commit hook did more than modify files"
check_no_retry "a pre-merge-commit hook that deletes a file"

## A pre-merge-commit hook that rejects the commit of the merge that a pull
## makes, after reformatting the merged file, does not stop the pull, which
## commits the hook's changes after the merge.  Feature has a commit that is not
## pushed, and the remote's feature changes file.txt.  The later merge of
## main then has conflicts, which stop git-push-to.
setup_case pre-merge-commit-pull
remote_feature="$(git -C "${feature_dir}" rev-parse HEAD)"
git -C "${feature_dir}" reset -q --hard HEAD~1
printf '%s\n' other-feature > "${feature_dir}/other.txt"
git -C "${feature_dir}" commit -q -a -m "Change other.txt on feature"
local_feature="$(git -C "${feature_dir}" rev-parse HEAD)"
install_git_hook "${feature_dir}" pre-merge-commit "${lowercase_hook}"
push_to
if [ "$(git -C "${feature_dir}" rev-parse HEAD^^1)" != "${local_feature}" ] \
  || [ "$(git -C "${feature_dir}" rev-parse HEAD^^2)" != "${remote_feature}" ]; then
  fail "a pre-merge-commit hook in a pull: the merge of the pull was not committed: ${push_output}"
fi
message="$(git -C "${feature_dir}" log -1 --format=%B HEAD^)"
if [ "${message}" != "Merge remote-tracking branch 'origin/feature' into feature" ]; then
  fail "a pre-merge-commit hook in a pull: wrong message for the merge of the pull: ${message}"
fi
if [ "$(git -C "${feature_dir}" show HEAD:file.txt)" != "$(printf '%s\n' one two three four five six same seven-feature same2 eight nine)" ]; then
  fail "a pre-merge-commit hook in a pull: wrong file.txt: $(git -C "${feature_dir}" show HEAD:file.txt)"
fi

echo "${SCRIPT_NAME}: all tests passed"
