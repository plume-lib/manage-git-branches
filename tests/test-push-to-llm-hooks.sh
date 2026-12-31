#!/bin/sh

# Tests that `git-push-to` asks an AI agent to fix the files that a hook
# rejected when it committed a merge, and commits the merge once the hook
# accepts it; that it rejects an agent's change to a file that the hook's
# output does not name or that configures the hooks; and that, when the
# agent does not fix the files, or no agent runs, it leaves the merge in
# progress and notes it in AGENTS-TODO.md.
#
# `lib-push-to-llm.sh` describes the stub agents that stand in for `claude`
# and `codex`.
#
# Usage:
#   tests/test-push-to-llm-hooks.sh

TESTS_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
# shellcheck source=lib-push-to-llm.sh
. "${TESTS_DIR}/lib-push-to-llm.sh"

## The lines of a hook that rejects a commit in which lint.txt has a line
## that contains "BAD".  Its output names lint.txt and prek.toml.
lint_hook='if grep -n BAD lint.txt; then
  echo "lint.txt: a line contains BAD (configured in prek.toml)"
  exit 1
fi'

## Usage: setup_hook_case NAME [clean]
## As `setup_case`, but main also adds lint.txt, which contains a line that
## the hook `lint_hook` rejects, and other.txt and prek.toml, and feature has
## that hook as its pre-commit and pre-merge-commit hooks.  With "clean",
## feature changes feature.txt rather than file.txt, so that the merge of
## main into feature has no conflicts, and only the pre-merge-commit hook
## rejects it.
setup_hook_case() {
  setup_case "$1"
  printf '%s\n' fine BAD fine > "${main_dir}/lint.txt"
  printf '%s\n' other > "${main_dir}/other.txt"
  printf '%s\n' '# configuration' > "${main_dir}/prek.toml"
  git -C "${main_dir}" add lint.txt other.txt prek.toml
  git -C "${main_dir}" commit -q -m "Add lint.txt"
  git -C "${main_dir}" push -q
  if [ "${2:-}" = clean ]; then
    git -C "${feature_dir}" reset -q --hard HEAD~1
    printf '%s\n' feature > "${feature_dir}/feature.txt"
    git -C "${feature_dir}" add feature.txt
    git -C "${feature_dir}" commit -q -m "Add feature.txt"
    git -C "${feature_dir}" push -q --force
    feature_head="$(git -C "${feature_dir}" rev-parse HEAD)"
  fi
  install_git_hook "${feature_dir}" pre-commit "${lint_hook}"
  install_git_hook "${feature_dir}" pre-merge-commit "${lint_hook}"
}

## Usage: check_fixed DESCRIPTION AGENT-RUNS
## Checks that git-push-to succeeded and pushed the merge of main into
## feature, whose lint.txt lacks the line that the hook rejects, that the
## stub agent ran AGENT-RUNS times, that the agent's instructions name
## lint.txt, and that AGENTS-TODO.md does not exist.
check_fixed() {
  if [ "${push_status}" -ne 0 ]; then
    fail "$1: git-push-to failed: ${push_output}"
  fi
  remote_head="$(git -C "${remote}" rev-parse refs/heads/feature)"
  if [ "${remote_head}" != "$(git -C "${feature_dir}" rev-parse HEAD)" ]; then
    fail "$1: the merge was not pushed"
  fi
  if [ "$(git -C "${remote}" rev-parse "${remote_head}^1")" != "${feature_head}" ] \
    || [ "$(git -C "${remote}" rev-parse "${remote_head}^2")" != "$(git -C "${main_dir}" rev-parse HEAD)" ]; then
    fail "$1: the pushed commit is not the merge of main into feature"
  fi
  if [ "$(git -C "${remote}" show "${remote_head}:lint.txt")" != "$(printf '%s\n' fine fine)" ]; then
    fail "$1: wrong lint.txt: $(git -C "${remote}" show "${remote_head}:lint.txt")"
  fi
  if [ "$(grep -c . "${STUB_LOG}")" -ne "$2" ]; then
    fail "$1: expected $2 runs of the agent, but ran: $(cat "${STUB_LOG}")"
  fi
  if ! grep -q 'lint.txt: a line contains BAD' "${STUB_PROMPT}"; then
    fail "$1: the instructions lack the hook's output: $(cat "${STUB_PROMPT}")"
  fi
  if [ -e "${feature_dir}/AGENTS-TODO.md" ]; then
    fail "$1: AGENTS-TODO.md exists: $(cat "${feature_dir}/AGENTS-TODO.md")"
  fi
  case "${push_output}" in
    *"claude fixed what the "*" hook rejected, in commit "*) ;;
    *) fail "$1: no notice about the agent's commit: ${push_output}" ;;
  esac
}

## Usage: check_hook_not_fixed DESCRIPTION DIAGNOSTIC
## Checks that git-push-to failed, pushed nothing, left the merge in
## progress, printed DIAGNOSTIC, and noted the merge in AGENTS-TODO.md, with
## the end of the hook's output, indented.
check_hook_not_fixed() {
  check_not_pushed "$1"
  if ! git -C "${feature_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    fail "$1: the merge is not in progress"
  fi
  case "${push_output}" in
    *"$2"*) ;;
    *) fail "$1: wrong diagnostic: ${push_output}" ;;
  esac
  if ! grep -q -F 'did not fix what the hooks reported' "${feature_dir}/AGENTS-TODO.md" 2> /dev/null \
    || ! grep -q -x -F '    lint.txt: a line contains BAD (configured in prek.toml)' "${feature_dir}/AGENTS-TODO.md"; then
    fail "$1: wrong entry in AGENTS-TODO.md: $(cat "${feature_dir}/AGENTS-TODO.md" 2>&1)"
  fi
}

## A pre-commit hook that rejects the commit of a merge whose conflicts the
## agent resolved, without changing a file, does not stop git-push-to, which
## asks the agent to fix what the hook rejected.
setup_hook_case conflict-fix
push_to STUB_HOOK=fix good --llm
check_fixed "agent fixes what the pre-commit hook rejected" 2
if [ "$(git -C "${remote}" show refs/heads/feature:file.txt)" != "$(printf '%s\n' ONE two three four five six SEVEN-feature SEVEN-main eight nine)" ]; then
  fail "agent fixes what the pre-commit hook rejected: wrong file.txt"
fi
if ! grep -q 'the pre-commit hook rejected the commit' "${STUB_PROMPT}"; then
  fail "agent fixes what the pre-commit hook rejected: the instructions do not name the hook: $(cat "${STUB_PROMPT}")"
fi

## A pre-merge-commit hook that rejects the commit of a merge without
## conflicts does not stop git-push-to either.
setup_hook_case clean-fix clean
push_to STUB_HOOK=fix good --llm
check_fixed "agent fixes what the pre-merge-commit hook rejected" 1
if ! grep -q 'the pre-merge-commit hook rejected the commit' "${STUB_PROMPT}"; then
  fail "agent fixes what the pre-merge-commit hook rejected: the instructions do not name the hook: $(cat "${STUB_PROMPT}")"
fi

## If a hook's formatter splits a line of a comment's paragraph, and the agent
## fixes what the hook still rejects, git-push-to says where the split is.
setup_hook_case clean-split clean
printf '%s\n' '// A call retains what is known, unless the' '// constructor might not.' > "${main_dir}/A.java"
git -C "${main_dir}" add A.java
git -C "${main_dir}" commit -q -m "Add A.java"
git -C "${main_dir}" push -q
install_git_hook "${feature_dir}" pre-merge-commit \
  "printf '%s\\n' '// A call retains what is known, unless' '// the' '// constructor might not.' > A.java" \
  "${lint_hook}" 'git diff --quiet'
push_to STUB_HOOK=fix good --llm
check_fixed "agent fixes what a formatting hook rejected" 1
case "${push_output}" in
  *"A.java:2: the formatter split a comment line here"*) ;;
  *) fail "agent fixes what a formatting hook rejected: no notice about the split comment: ${push_output}" ;;
esac

## An agent that changes nothing leaves the merge in progress, and the entry
## in AGENTS-TODO.md gives the hook's output and the command that continues
## the agent's session.
setup_hook_case conflict-none
push_to STUB_HOOK=none good --llm
check_hook_not_fixed "agent that does not fix what the hook rejected" \
  "claude did not fix what the pre-commit hook rejected"
if ! grep -q 'claude --resume' "${feature_dir}/AGENTS-TODO.md"; then
  fail "agent that does not fix what the hook rejected: no command to continue the session: $(cat "${feature_dir}/AGENTS-TODO.md")"
fi

## An agent that changes a file that the hook's output does not name is
## rejected.
setup_hook_case clean-other clean
push_to STUB_HOOK=fix-other good --llm
check_hook_not_fixed "agent that changes another file" \
  "claude changed other.txt, which the output of the hooks does not name"

## An agent that changes the configuration of the hooks is rejected, even
## though the hook's output names it.
setup_hook_case clean-config clean
push_to STUB_HOOK=config good --llm
check_hook_not_fixed "agent that changes the configuration of the hooks" \
  "claude changed prek.toml, which configures the hooks"

## An output that names no tracked file, as when `git commit` cannot sign the
## commit, leaves the merge in progress without asking the agent, which
## could not fix it.
setup_hook_case clean-unnamed clean
unnamed_hook='echo "the commit is rejected"
exit 1'
install_git_hook "${feature_dir}" pre-commit "${unnamed_hook}"
install_git_hook "${feature_dir}" pre-merge-commit "${unnamed_hook}"
push_to STUB_HOOK=fix good --llm
check_not_pushed "output that names no file"
if ! git -C "${feature_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
  fail "output that names no file: the merge is not in progress"
fi
if [ -s "${STUB_LOG}" ]; then
  fail "output that names no file: an agent ran: $(cat "${STUB_LOG}")"
fi
case "${push_output}" in
  *"names no file that git tracks, so claude is not asked to fix it"*) ;;
  *) fail "output that names no file: wrong diagnostic: ${push_output}" ;;
esac
if ! grep -q -F 'because the output of the failed commit names no file that git tracks' "${feature_dir}/AGENTS-TODO.md" 2> /dev/null \
  || ! grep -q -x -F '    the commit is rejected' "${feature_dir}/AGENTS-TODO.md"; then
  fail "output that names no file: wrong entry in AGENTS-TODO.md: $(cat "${feature_dir}/AGENTS-TODO.md" 2>&1)"
fi

## Without an agent, git-push-to stops as before, without running the hook
## again.
setup_hook_case clean-no-llm clean
push_to STUB_HOOK=fix good --no-llm
check_not_pushed "no agent"
if ! git -C "${feature_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
  fail "no agent: the merge is not in progress"
fi
if [ -s "${STUB_LOG}" ]; then
  fail "no agent: an agent ran: $(cat "${STUB_LOG}")"
fi
# The backquotes are Markdown, not a command substitution.
# shellcheck disable=SC2016
if ! grep -q -F '`git-push-to` could not commit it.' "${feature_dir}/AGENTS-TODO.md" 2> /dev/null \
  || grep -q 'lint.txt: a line contains BAD' "${feature_dir}/AGENTS-TODO.md"; then
  fail "no agent: wrong entry in AGENTS-TODO.md: $(cat "${feature_dir}/AGENTS-TODO.md" 2>&1)"
fi

echo "${SCRIPT_NAME}: all tests passed"
