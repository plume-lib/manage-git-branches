# shellcheck shell=sh

# Functions that pull and resolve the resulting conflicts; that prepare, or
# refuse to continue, a merge in progress; and that commit staged changes and
# merges.
#
# `common-functions.sh` sources this file.  A script uses these functions by
# sourcing that file, which says what the script must set first.

## The file, in the git directory of a working tree, in which
## `record_built_head` records a commit for `recorded_built_head`.
built_head_record=manage-git-branches-built-head

## Usage: pull_resolving RESOLVER DIRECTORY [--no-rebase]
## Runs `git -C DIRECTORY pull -q [--no-rebase]`, which pulls the branch
## checked out in DIRECTORY from its upstream branch, but names the source of
## a merge that the pull makes without its URL where it can, with the message
## that `pull_merge_message` composes:  for example, "Merge remote-tracking
## branch 'origin/feature' into feature" rather than "Merge branch 'feature'
## of /home/me/repos/proj into feature".  If the pull merges and the merge
## has conflicts, resolves them with `resolve_merge_conflicts`, asking
## RESOLVER, if it is not empty, about any that `git rerere` did not resolve,
## and commits the merge with that message.  (A pull that rebases, as
## `pull.rebase` can make it do unless `--no-rebase` is given, cannot be
## resolved this way.)
## Sets ${pull_fetched} to the head of the upstream branch that the pull
## fetched, which it merged, fast-forwarded to, rebased onto, or found already
## in the branch, as a full hash such as
## "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b".  That commit's history was
## built where it was pushed, even if no remote-tracking branch records it,
## as when `branch.BRANCH.remote` is a URL.  Sets ${pull_fetched} to the empty
## string instead if the branches of the upstream branch's repository need
## not have been built (see `is_built_remote`), or if the pull did not record
## the head in FETCH_HEAD.  Records ${pull_fetched} with
## `record_built_head`.
## Before it pulls, runs `refuse_merge_in_progress`, which aborts a merge
## already in progress in DIRECTORY if it is redundant and nobody has worked
## on it, and which refuses any other.
## Returns 1, after printing a diagnostic, if `refuse_merge_in_progress`
## refuses, as when another merge is already in progress in DIRECTORY, if
## the pull fails without a merge in progress, as when the
## fetch fails or a rebase has conflicts, if the merge's message cannot be
## composed, or if the merge's conflicts are not resolved or the merge cannot
## be committed.  A merge without conflicts whose commit a pre-merge-commit
## hook rejected is committed as `commit_rejected_merge` describes.
pull_resolving() {
  pull_resolver="$1"
  pull_dir="$2"
  shift 2
  pull_fetched=''
  # Otherwise, `git pull` would refuse to run, and the merge in progress would
  # seem to be the pull's.
  if ! refuse_merge_in_progress "${pull_dir}" "It was in progress when \`${SCRIPT_NAME}\` tried to pull."; then
    return 1
  fi
  # `git pull` decides, as usual, whether to rebase, to fast-forward, or to
  # merge.  `--edit` makes it run the editor on the message of a merge
  # commit that it makes, and `GIT_EDITOR` names a command that replaces
  # that message with the one that `pull_merge_message` composes from
  # FETCH_HEAD.  The command runs in another shell, so it sources this file
  # and reads ${SCRIPT_DIR} and ${SCRIPT_NAME} from its environment.  A pull
  # that fast-forwards, rebases, or stops at conflicts runs no editor.
  # `rerere.autoUpdate` false and the configured conflict style are as for
  # the merge in `merge_build_push`.
  # The state of the working tree before the pull, for
  # `commit_rejected_merge`.
  commit_staged_clean=0
  if pull_top="$(git -C "${pull_dir}" rev-parse --show-toplevel)"; then
    commit_staged_before "${pull_top}"
  fi
  # shellcheck disable=SC2016 # the editor's shell expands the variables
  if SCRIPT_DIR="${SCRIPT_DIR}" SCRIPT_NAME="${SCRIPT_NAME}" \
    GIT_EDITOR='sh -c ". \"\${SCRIPT_DIR}/common-functions.sh\" && pull_merge_message > \"\$1\"" pull-merge-message' \
    git -C "${pull_dir}" -c rerere.autoUpdate=false pull -q --edit "$@"; then
    pull_merging=0
  else
    echo "${SCRIPT_NAME}: problem pulling in ${pull_dir}" >&2
    if ! git -C "${pull_dir}" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
      return 1
    fi
    pull_merging=1
    # A pull that stops at conflicts runs no editor, and neither does one
    # whose pre-merge-commit hook rejects the commit of a merge without
    # conflicts, so the message is composed here.  (A merge without conflicts
    # is also in progress if the editor failed; `commit_rejected_merge` then
    # finds no change by a hook, and does not commit.)  The message is
    # composed at the top level of the working tree, where git runs the
    # editor and against which git resolves a remote's relative URL.
    if ! pull_top="$(git -C "${pull_dir}" rev-parse --show-toplevel)" \
      || ! pull_message="$(cd -- "${pull_top}" && pull_merge_message)"; then
      echo "${SCRIPT_NAME}: cannot compose a message for the merge that the pull made in ${pull_dir}; the merge is in progress; finish it with \`git commit\`, or abort it with \`git merge --abort\`" >&2
      report_merge_in_progress_in "${pull_dir}" "\`${SCRIPT_NAME}\` could not compose its message."
      return 1
    fi
  fi
  # FETCH_HEAD is read now, before `resolve_merge_conflicts` runs an agent,
  # which might fetch and so overwrite it.  FETCH_HEAD names first the commit
  # that the pull merges, fast-forwards to, or rebases onto.
  if pull_branch="$(current_branch "${pull_dir}")" \
    && pull_remote="$(git -C "${pull_dir}" config --get "branch.${pull_branch}.remote")" \
    && is_built_remote "${pull_dir}" "${pull_remote}"; then
    pull_fetched="$(git -C "${pull_dir}" rev-parse --verify --quiet 'FETCH_HEAD^{commit}')" || true
  fi
  record_built_head "${pull_dir}" "${pull_fetched}"
  if [ "${pull_merging}" -eq 0 ]; then
    return 0
  fi
  # Git names the conflicted files relative to the top level of the working
  # tree, so `commit_resolved_merge` runs there, in a subshell that leaves
  # the current directory unchanged.
  (
    if ! pull_top="$(git -C "${pull_dir}" rev-parse --show-toplevel)" \
      || ! cd "${pull_top}"; then
      echo "${SCRIPT_NAME}: cannot cd to the top level of ${pull_dir}" >&2
      exit 1
    fi
    commit_resolved_merge "${pull_resolver}" MERGE_HEAD "$(upstream_description)" "${pull_message}"
  )
}

## Usage: agent_processes_in DIRECTORY
## Prints, one per line, the process id and command name, such as
## "4242 claude", of each process of the current user that runs an AI agent
## and whose current directory is in the working tree whose top level is
## DIRECTORY, an absolute pathname with symbolic links resolved (see
## `processes_in`).  A process runs an AI agent if its command name is
## "claude" or "codex", as for Claude Code and Codex installed as native
## executables.  Returns 1, after printing a diagnostic, if `processes_in`
## cannot read the current directories of processes at all.  Returns 2,
## after printing a diagnostic for each, if the current directory of some
## running AI agent cannot be read, so that whether it works in DIRECTORY is
## unknown; it still prints the processes that it found in DIRECTORY.
## It runs git in the current directories of other processes, so the script
## must first run `unset_git_location_variables`.
agent_processes_in() {
  if ! agent_processes_found="$(processes_in "$1" claude codex)"; then
    echo "${SCRIPT_NAME}: cannot tell whether an AI agent is working in $1, because this system has neither /proc with a \`find\` that supports \"-printf\" nor lsof" >&2
    return 1
  fi
  printf '%s\n' "${agent_processes_found}" | sed -n -e 's/^in //p'
  agent_processes_unreadable="$(printf '%s\n' "${agent_processes_found}" | sed -n -e 's/^unreadable //p')"
  if [ -n "${agent_processes_unreadable}" ]; then
    printf '%s\n' "${agent_processes_unreadable}" \
      | sed -e "s/^\([0-9]*\) \(.*\)/${SCRIPT_NAME}: cannot read the current directory of \2 (process \1)/" >&2
    return 2
  fi
  return 0
}

## Usage: agent_working_in DIRECTORY
## Returns 0 if an AI agent is working in the working tree of DIRECTORY, a
## directory in a working tree (see `agent_processes_in`), after printing a
## diagnostic for each such agent, such as
## "fix-ci-all: claude (process 4242) is working in /home/me/myrepo".  Also
## returns 0 if the current directory of some running AI agent cannot be
## read, so that it might be working there, after printing a diagnostic.
## Returns 1 otherwise.  If this function cannot tell at all whether an AI
## agent is working there, as when DIRECTORY is not in a working tree, it
## returns 1, after printing a diagnostic that says that it proceeds as if
## none is.  A script calls it before it starts an AI agent in DIRECTORY, or
## before it changes DIRECTORY, so that it does not disturb an agent that is
## working there.  It runs git in the current directories of other
## processes, so the script must first run `unset_git_location_variables`.
agent_working_in() {
  if ! awi_top="$(git -C "$1" rev-parse --show-toplevel 2> /dev/null)" \
    || [ -z "${awi_top}" ] || ! awi_top="$(physical_path "${awi_top}")"; then
    echo "${SCRIPT_NAME}: cannot find the working tree of $1; proceeding as if no AI agent is working there" >&2
    return 1
  fi
  awi_found="$(agent_processes_in "${awi_top}")"
  awi_status=$?
  if [ -n "${awi_found}" ]; then
    printf '%s\n' "${awi_found}" | while read -r awi_pid awi_command; do
      echo "${SCRIPT_NAME}: ${awi_command} (process ${awi_pid}) is working in ${awi_top}" >&2
    done
    return 0
  fi
  case "${awi_status}" in
    0) return 1 ;;
    2) return 0 ;;
    *)
      echo "${SCRIPT_NAME}: proceeding as if no AI agent is working in ${awi_top}" >&2
      return 1
      ;;
  esac
}

## Usage: processes_in DIRECTORY [COMMAND...]
## Prints, one line per process in increasing order of process id, each
## process of the current user whose current directory is in the working
## tree whose top level is DIRECTORY, an absolute pathname with symbolic
## links resolved, and each running process of the current user whose current
## directory it cannot read, so that the process might be working in
## DIRECTORY.  A process whose current directory cannot be read is one that
## forbids reading it, such as `ssh-agent`.  Each line is "in" or
## "unreadable", a blank, the process id, a blank, and the command name, as
## in "in 4242 bash" or "unreadable 977 ssh-agent".  With COMMANDs, such as
## "claude", it considers only the processes whose command name is one of
## them.  It does not print a process whose current directory is in another
## working tree nested in DIRECTORY, such as DIRECTORY/.claude/worktrees/NAME,
## nor this shell, its ancestors, or its descendants, such as the subshells
## that run this function.  Returns 1, printing nothing, if the system offers
## no way to read the current directories of processes:  neither /proc with a
## `find` that supports "-printf", such as GNU `find`, as on Linux, nor
## `lsof`, as on macOS.
## It reads every current directory with a single command, because a command
## per process takes seconds on a busy machine.  It runs git in the current
## directory of every process whose current directory is in DIRECTORY, so the
## script must first run `unset_git_location_variables`.
processes_in() {
  pi_uid="$(id -u)"
  # `find` supports "-printf" if it prints the current directory of itself.
  if [ -n "$(find /proc/self/cwd -maxdepth 0 -printf '%l' 2> /dev/null)" ]; then
    pi_via='find'
  elif command -v lsof > /dev/null 2>&1; then
    pi_via='lsof'
  else
    return 1
  fi
  pi_directory="$1"
  shift
  # Each line of pi_ps is a process's id, its user id, its parent's id, and
  # its command name.  On macOS, `ps` prints a command name as the
  # executable's full pathname, which can contain blanks.  `ps` runs before
  # the command that reads the current directories, so that every process
  # that it lists either is running when that command runs or has exited.
  pi_ps="$(ps -A -o pid= -o uid= -o ppid= -o comm=)"
  if [ -z "${pi_ps}" ]; then
    return 1
  fi
  # Each line of pi_cwds is a process id, a blank, and the process's current
  # directory, or nothing after the blank if it cannot be read.  `find`
  # prints "/proc/PID CWD"; the awk program below strips "/proc/".  `find`
  # omits a process that forbids reading its current directory, because
  # /proc/PID/cwd of such a process belongs to root.  "set +f" expands the
  # pattern even in a script that runs "set -f", such as resolve-conflicts;
  # the command substitution runs it in a subshell, which leaves the
  # script's setting unchanged.
  if [ "${pi_via}" = find ]; then
    pi_cwds="$(
      set +f
      find /proc/[0-9]*/cwd -maxdepth 0 -user "${pi_uid}" -printf '%h %l\n' 2> /dev/null
    )"
  else
    # `lsof -F` prints a line "pPID" for each process, followed by a line
    # "nCWD", among others, for its current directory.
    pi_cwds="$(lsof -a -u "${pi_uid}" -d cwd -Fpn 2> /dev/null \
      | awk '/^p/ { pid = substr($0, 2) } /^n/ { print pid " " substr($0, 2) }')"
    if [ -z "${pi_cwds}" ]; then
      return 1
    fi
  fi
  # The awk program reads pi_ps, then a line "#", then pi_cwds.  For each
  # process that it keeps, it prints "in" or "unreadable", the process id,
  # the command name, and the current directory, separated by tabs.
  {
    printf '%s\n#\n' "${pi_ps}"
    printf '%s\n' "${pi_cwds}"
  } | PI_DIRECTORY="${pi_directory}" PI_SELF="$$" PI_UID="${pi_uid}" PI_COMMANDS="$*" awk '
    reading_cwds == 0 && $0 == "#" { reading_cwds = 1; next }
    reading_cwds == 0 {
      uid[$1] = $2
      parent[$1] = $3
      command = $0
      sub(/^[ \t]*[0-9]+[ \t]+[0-9]+[ \t]+[0-9]+[ \t]+/, "", command)
      sub(/.*\//, "", command)
      name[$1] = command
      next
    }
    {
      pid = $1
      sub(/^\/proc\//, "", pid)
      cwd = substr($0, length($1) + 2)
      if (cwd != "") {
        cwds[pid] = cwd
      }
    }
    END {
      self = ENVIRON["PI_SELF"]
      dir = ENVIRON["PI_DIRECTORY"]
      commands = ENVIRON["PI_COMMANDS"]
      # This shell and its ancestors.
      for (p = self; (p in parent) && !(p in related); p = parent[p]) {
        related[p] = 1
      }
      for (pid in uid) {
        if (uid[pid] != ENVIRON["PI_UID"] || (pid in related)) {
          continue
        }
        if (commands != "" && index(" " commands " ", " " name[pid] " ") == 0) {
          continue
        }
        # Walks up from the process, to find whether this shell is an
        # ancestor of it.  The bound on steps guards against a cycle, which
        # the reuse of a process id while `ps` runs can create.
        p = pid
        steps = 0
        while ((p in parent) && p != self && steps < 1000) {
          p = parent[p]
          steps++
        }
        if (p == self) {
          continue
        }
        if (!(pid in cwds)) {
          print "unreadable\t" pid "\t" name[pid] "\t"
        } else if (cwds[pid] == dir || substr(cwds[pid], 1, length(dir) + 1) == dir "/") {
          print "in\t" pid "\t" name[pid] "\t" cwds[pid]
        }
      }
    }' | sort -t '	' -k 2,2n | while IFS='	' read -r pi_kind pi_pid pi_command pi_cwd; do
    if [ "${pi_kind}" = unreadable ]; then
      # A process that has exited since `ps` listed it, or a zombie, has no
      # current directory and works nowhere.
      case "$(ps -o stat= -p "${pi_pid}" 2> /dev/null | tr -d ' ')" in
        '' | Z*) ;;
        *) printf 'unreadable %s %s\n' "${pi_pid}" "${pi_command}" ;;
      esac
    # The test in the awk program is cheap; this one excludes a nested
    # working tree.
    elif pi_top="$(git -C "${pi_cwd}" rev-parse --show-toplevel 2> /dev/null)" \
      && [ "$(physical_path "${pi_top}" 2> /dev/null)" = "${pi_directory}" ]; then
      printf 'in %s %s\n' "${pi_pid}" "${pi_command}"
    fi
  done
}

## Usage: merge_sides_in COMMIT MERGE-HEADS
## Returns 0 if COMMIT, a commit or a ref such as "refs/heads/feature",
## contains both sides of the merge in progress in the current directory:
## HEAD, and each of MERGE-HEADS, the full hashes, one per line, that
## MERGE_HEAD holds.  Returns 1 otherwise, as when COMMIT does not exist.
merge_sides_in() {
  # Each line of MERGE-HEADS is a full hash, which field splitting does not
  # change.
  # shellcheck disable=SC2086
  for sides_commit in HEAD $2; do
    if ! git merge-base --is-ancestor "${sides_commit}" "$1" 2> /dev/null; then
      return 1
    fi
  done
  return 0
}

## Usage: redundant_merge_upstream
## Prints the name of the upstream branch of the branch checked out in the
## current directory, the top level of a working tree, such as
## "origin/feature", if that upstream branch contains both sides of the merge
## in progress:  HEAD, and each commit in MERGE_HEAD, which holds several for
## an octopus merge.  That happens when another clone made the same merge and
## pushed it.  The test first uses the upstream branch itself, if it is a
## local branch, or else its remote-tracking branch, if it has one, which
## records its head as of the last fetch.  If that does not contain both
## sides, and the upstream branch is not a local branch, this function then
## fetches the upstream branch, and only it, and tests the head that the
## fetch recorded in FETCH_HEAD.  So the result does not depend on a
## remote-tracking branch, which the fetch does not update if the remote's
## fetch refspec does not cover the upstream branch; then the name is like
## "branch 'feature' of origin".  The fetch can prompt, as for a
## passphrase, as a pull can.  Returns 1, printing nothing, if the upstream
## branch does not contain both sides of the merge, or if the branch has no
## upstream branch.  Returns 2, after printing a diagnostic, if the fetch
## fails, so that whether the merge is redundant is unknown.
redundant_merge_upstream() {
  if ! redundant_branch="$(current_branch)" \
    || ! redundant_remote="$(git config --get "branch.${redundant_branch}.remote")" \
    || ! redundant_merge="$(git config --get "branch.${redundant_branch}.merge")" \
    || ! redundant_merge_heads="$(cat -- "$(git rev-parse --git-path MERGE_HEAD)")"; then
    return 1
  fi
  if ! redundant_name="$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2> /dev/null)" \
    || [ -z "${redundant_name}" ]; then
    redundant_name="branch '${redundant_merge#refs/heads/}' of ${redundant_remote}"
  fi
  if merge_sides_in '@{upstream}' "${redundant_merge_heads}"; then
    printf '%s\n' "${redundant_name}"
    return 0
  fi
  if [ "${redundant_remote}" = . ]; then
    return 1
  fi
  if ! git fetch --quiet "${redundant_remote}" "${redundant_merge}" \
    || ! redundant_head="$(git rev-parse --verify --quiet 'FETCH_HEAD^{commit}')"; then
    echo "${SCRIPT_NAME}: cannot fetch ${redundant_name}, so whether the merge in progress in $(pwd) is redundant is unknown" >&2
    return 2
  fi
  if ! merge_sides_in "${redundant_head}" "${redundant_merge_heads}"; then
    return 1
  fi
  printf '%s\n' "${redundant_name}"
}

## Usage: merge_work
## Prints a sentence that says how somebody has worked on the merge in
## progress in the current directory, the top level of a working tree, since
## git, `git rerere`, and this package's scripts left it, such as "No
## conflicted file remains." or "Its conflicted files changed after the merge
## stopped:  file.txt."  Somebody has worked on it if no conflicted file
## remains (see `conflicted_files`), as when the conflicts were resolved and
## staged; if a conflicted file changed after then (see
## `changed_conflicted_files`); or if another file differs from AUTO_MERGE,
## git's automatic merge, in the working tree or in the index (see
## `resolve_other_changes`).  Without AUTO_MERGE, whether somebody has worked
## on it is unknown, which the sentence says, as it is if the conflicted
## files cannot be listed.  Prints nothing if nobody has
## worked on it; then `git merge --abort` discards nothing but git's
## automatic merge and the resolutions that `git rerere` applied, which it
## can apply again.
merge_work() {
  if ! work_files="$(conflicted_files)"; then
    echo "Its conflicted files could not be listed."
    return 0
  fi
  if [ -z "${work_files}" ]; then
    echo "No conflicted file remains."
    return 0
  fi
  if ! git rev-parse --verify --quiet AUTO_MERGE > /dev/null; then
    echo "Git recorded no AUTO_MERGE for it, so whether anybody has worked on it is unknown."
    return 0
  fi
  if ! work_changed="$(changed_conflicted_files)"; then
    echo "Its conflicted files could not be listed."
    return 0
  fi
  if [ -n "${work_changed}" ] && conflicts_recorded; then
    echo "Its conflicted files changed after the merge stopped:  $(printf '%s\n' "${work_changed}" | paste -s -d ' ' -)."
    return 0
  fi
  if [ -n "${work_changed}" ]; then
    printf '%s\n' "Its conflicted files differ from git's automatic merge and from any resolution that \`git rerere\` replayed, but no script of this package recorded them, so who changed them is unknown:  $(printf '%s\n' "${work_changed}" | paste -s -d ' ' -)."
    return 0
  fi
  work_other="$(resolve_other_changes "${work_files}")"
  if [ -n "${work_other}" ]; then
    echo "Files that it did not leave conflicted changed after it stopped:  $(printf '%s\n' "${work_other}" | paste -s -d ' ' -)."
  fi
}

## Usage: stop_for_agents DIRECTORY UPSTREAM REASON
## Returns 1, after printing a diagnostic, if an AI agent is working in
## DIRECTORY, the top level of a working tree and the current directory (see
## `agent_processes_in`), as when the user is resolving the conflicts of the
## merge in progress there in a session that a script of this package
## printed a command to resume, or if the current directory of a running AI
## agent cannot be read, so that it might be working in DIRECTORY; it then
## leaves the merge in progress, and notes it in AGENTS-TODO.md with REASON,
## which is empty or ends with a sentence, and with UPSTREAM (see
## `stop_at_merge`).  Returns 0 otherwise.  If `agent_processes_in` cannot
## tell at all whether an AI agent is working in DIRECTORY (see
## `processes_in`), this function returns 0, after
## printing a diagnostic that says that it proceeds as if none is.
stop_for_agents() {
  # `agent_processes_in` has said why it cannot tell.
  agents_found="$(agent_processes_in "$1")"
  agents_status=$?
  case "${agents_status}" in
    0 | 2) ;;
    *)
      echo "${SCRIPT_NAME}: proceeding as if no AI agent is working in $1" >&2
      return 0
      ;;
  esac
  # What to do, unless `stop_at_merge` says to abort a redundant merge.
  agents_todo=''
  if [ -z "$2" ]; then
    agents_todo="; finish the merge, or abort it with \`git merge --abort\`"
  fi
  if [ -n "${agents_found}" ]; then
    printf '%s\n' "${agents_found}" | while read -r agents_pid agents_command; do
      echo "${SCRIPT_NAME}: ${agents_command} (process ${agents_pid}) is working in $1" >&2
    done
    stop_at_merge "${SCRIPT_NAME}: a merge is in progress in $1, and an AI agent is working there${agents_todo}" \
      "${3:+$3  }An AI agent was working in the directory:  $(printf '%s\n' "${agents_found}" \
        | sed -e 's/^\([0-9]*\) \(.*\)/\2 (process \1)/' | paste -s -d ' ' -)." "$2"
    return 1
  fi
  if [ "${agents_status}" -eq 2 ]; then
    stop_at_merge "${SCRIPT_NAME}: a merge is in progress in $1, and an AI agent whose current directory cannot be read might be working there${agents_todo}" \
      "${3:+$3  }The current directory of an AI agent's process could not be read, so the agent might have been working in the directory." "$2"
    return 1
  fi
  return 0
}

## Usage: settle_merge_in_progress DIRECTORY FINISH [REASON]
## Prepares the merge in progress, if any, in DIRECTORY, the top level of a
## working tree and the current directory, for the caller to finish it, if
## FINISH is 1, or to refuse it and not pull DIRECTORY, if FINISH is 0.  If
## the merge is redundant, because the branch's upstream branch already
## contains both of its sides (see `redundant_merge_upstream`), as when
## another clone of the repository made the same merge and pushed it, and
## nobody has worked on it (see `merge_work`), aborts it, and removes the
## entries of AGENTS-TODO.md about it (see `prune_agent_todo`).  Aborting it
## loses nothing, and a pull of DIRECTORY then fast-forwards the branch.
##
## Returns 0 if no merge is in progress in DIRECTORY when this function
## returns, and 2 if a merge remains in progress for the caller to finish or
## to refuse:  one that is not redundant, or, if FINISH is 0, one whose
## upstream branch cannot be fetched, so that whether it is redundant is
## unknown.  Returns 1, after printing a diagnostic, and leaves the merge in
## progress, which it notes in AGENTS-TODO.md with REASON, such as "It was in
## progress when `git-push-to` tried to pull.", followed by a sentence that
## says why (see `stop_at_merge`), in these cases:
##  * An AI agent is working in DIRECTORY, or might be (see
##    `stop_for_agents`).  If FINISH is 0, this matters only for a merge
##    that would be aborted.
##  * FINISH is 1, and the upstream branch cannot be fetched, so that whether
##    the merge is redundant is unknown.  Finishing a redundant merge would
##    duplicate the merge that the upstream branch already contains.
##  * The merge is redundant, but somebody has worked on it, which the
##    diagnostic says, or it cannot be aborted.
settle_merge_in_progress() {
  if ! git rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    return 0
  fi
  settle_in_progress="${SCRIPT_NAME}: a merge is in progress in $1"
  settle_reason="${3:+$3  }"
  # A caller that finishes the merge must not do so while an agent works on
  # it, whether or not it is redundant.
  if [ "$2" -eq 1 ] && ! stop_for_agents "$1" '' "${3:-}"; then
    return 1
  fi
  settle_upstream="$(redundant_merge_upstream)"
  case "$?" in
    0) ;;
    2)
      if [ "$2" -eq 0 ]; then
        return 2
      fi
      stop_at_merge "${settle_in_progress}, and whether it is redundant is unknown; run \`${SCRIPT_NAME}\` again once its upstream branch can be fetched" \
        "${settle_reason}Whether it is redundant is unknown, because its upstream branch could not be fetched."
      return 1
      ;;
    *) return 2 ;;
  esac
  settle_work="$(merge_work)"
  if [ -n "${settle_work}" ]; then
    stop_at_merge "${settle_in_progress}.  ${settle_work}" "${settle_reason}${settle_work}" "${settle_upstream}"
    return 1
  fi
  if [ "$2" -eq 0 ] && ! stop_for_agents "$1" "${settle_upstream}" "${3:-}"; then
    return 1
  fi
  echo "${SCRIPT_NAME}: aborting the merge of commit $(git rev-parse --verify --quiet MERGE_HEAD) in $1, which is redundant:  ${settle_upstream}, the upstream branch, already contains both of its sides" >&2
  if ! git merge --abort; then
    stop_at_merge "${settle_in_progress}, and cannot be aborted" \
      "${settle_reason}\`${SCRIPT_NAME}\` could not abort it." "${settle_upstream}"
    return 1
  fi
  forget_conflicted_files
  prune_agent_todo 0
  return 0
}

## Usage: merge_stops_at_conflicts COMMIT
## Returns 0 if merging COMMIT, such as "origin/feature", into the current
## branch stops at a conflict that `git rerere` does not resolve, and 1
## otherwise, as when `git rerere` has recorded a resolution of every
## conflict or when the merge cannot start.  Makes the merge in the working
## tree, without committing it, and then aborts it, so no merge can be in
## progress already, and the tracked files must have no uncommitted changes.
## Returns 2, after printing a diagnostic and noting the merge in
## AGENTS-TODO.md, if it cannot abort the merge.
merge_stops_at_conflicts() {
  # `rerere.autoUpdate` true stages each file that `git rerere` resolves, so
  # only the unresolved files remain unmerged.
  git -c rerere.autoUpdate=true merge -q --no-commit --no-ff --no-squash "$1" > /dev/null 2>&1 || true
  # Unlike `git ls-files --unmerged`, `git diff` also lists the files that
  # are outside the current directory.
  msac_unresolved="$(git diff --name-only --diff-filter=U)"
  if ! git rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    return 1
  fi
  if ! git merge --abort; then
    echo "${SCRIPT_NAME}: cannot abort a trial merge in $(pwd); the merge is in progress; abort it with \`git merge --abort\`" >&2
    report_merge_in_progress_in . "It is a trial merge that \`${SCRIPT_NAME}\` could not abort."
    return 2
  fi
  [ -n "${msac_unresolved}" ]
}

## Usage: refuse_conflicting_parallel_work [DEFAULT]
## Returns 1, after printing a diagnostic and noting the problem in the file
## AGENTS-TODO.md, if the current branch, such as "feature", and its upstream
## branch, such as "origin/feature", each have a commit of their own that the
## other lacks, and if merging the upstream branch into the current branch
## would have conflicts that `git rerere` does not resolve.  That
## usually means that two people or AI agent sessions changed the branch in
## parallel, perhaps in different ways for the same purpose, as when each
## addressed the same review comments.  Combining such work takes a person's
## judgment, so the caller should not pull, which would ask an AI agent to
## resolve the conflicts.  Fetches the upstream branch first, into
## FETCH_HEAD.
##
## A branch's own commits are the commits that are reached by following only
## the first parent of each merge, other than a merge, a commit of a hook's
## changes to a merge (see `split_merge_commit`), and a commit of DEFAULT, the upstream repository's default branch, such as
## "refs/remotes/upstream/master", if it is given.  So a commit that a merge
## of another branch brought in, as when `git-push-to` merges the branch of a
## prerequisite pull request, is not the branch's own.
##
## Does not append an entry to AGENTS-TODO.md if the file already has an entry
## about parallel work on the current branch in this working tree.  Removes
## such an entry if there is no longer such work (see `prune_agent_todo`).
##
## Returns 0 otherwise, as when a merge is in progress (the pull then reports
## the merge), when the current branch has no upstream branch, when the fetch
## fails (the pull then reports the failure), or when git is older than 2.42,
## which `merge_conflicts` needs.  Also returns 1, after printing a
## diagnostic, if it cannot abort a trial merge (see
## `merge_stops_at_conflicts`).  The tracked files must have no uncommitted
## changes, unless a merge is in progress.
refuse_conflicting_parallel_work() {
  if git rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    return 0
  fi
  git_at_least 42 2> /dev/null || return 0
  if ! rcpw_top="$(git rev-parse --show-toplevel)" \
    || ! rcpw_branch="$(current_branch)" \
    || ! rcpw_remote="$(git config --get "branch.${rcpw_branch}.remote")" \
    || ! rcpw_merge="$(git config --get "branch.${rcpw_branch}.merge")" \
    || ! git fetch -q "${rcpw_remote}" "${rcpw_merge}" 2> /dev/null \
    || ! rcpw_fetched="$(git rev-parse --verify --quiet 'FETCH_HEAD^{commit}')"; then
    return 0
  fi
  rcpw_local="$(own_commits --first-parent HEAD "^${rcpw_fetched}" ${1:+"^$1"})" || return 0
  rcpw_remote_only="$(own_commits --first-parent "${rcpw_fetched}" ^HEAD ${1:+"^$1"})" || return 0
  # Convert each list of commits to its length.
  rcpw_local="$(printf '%s' "${rcpw_local}" | awk 'END { print NR }')"
  rcpw_remote_only="$(printf '%s' "${rcpw_remote_only}" | awk 'END { print NR }')"
  rcpw_status=1
  # shellcheck disable=SC2154 # `merge_conflicts` sets the variable.
  if [ "${rcpw_local}" -gt 0 ] && [ "${rcpw_remote_only}" -gt 0 ] \
    && merge_conflicts HEAD "${rcpw_fetched}" \
    && [ "${merge_conflicts_regions}" -gt 0 ]; then
    merge_stops_at_conflicts "${rcpw_fetched}"
    rcpw_status=$?
  fi
  case "${rcpw_status}" in
    0) ;;
    1)
      prune_agent_todo 0 parallel
      return 0
      ;;
    *) return 1 ;;
  esac
  rcpw_upstream="$(upstream_description)"
  # shellcheck disable=SC2154 # `merge_conflicts` sets the variable.
  rcpw_files="$(printf '%s\n' "${merge_conflicts_files}" | awk 'NR > 1 { printf ", " } { printf "%s", $0 }')"
  # prune-agent-todo.awk recognizes the start of the first line and the end
  # of the last line.
  rcpw_start="Parallel work on branch ${rcpw_branch} is in ${rcpw_top}:  "
  rcpw_note="${rcpw_start}the branch has ${rcpw_local} commits of its own, other than merges, that ${rcpw_upstream} lacks, and ${rcpw_upstream} has ${rcpw_remote_only} that the branch lacks.  Merging them has ${merge_conflicts_regions} conflict regions, in ${rcpw_files}.
Two people or sessions probably changed the branch in parallel.  Decide how to combine their work (perhaps one side's commits are obsolete), pull and commit the result, and run \`${SCRIPT_NAME}\` again; then delete this entry."
  echo "${SCRIPT_NAME}: branch ${rcpw_branch} and ${rcpw_upstream} each have commits that the other lacks, and merging them has conflicts in ${rcpw_files}; this command does not pull, merge, or push; combine the two by hand, and run \`${SCRIPT_NAME}\` again" >&2
  if ! rcpw_todo="$(agent_todo_path)" \
    || { [ -f "${rcpw_todo}" ] && grep -q -F -e "${rcpw_start}" -- "${rcpw_todo}"; }; then
    return 1
  fi
  if append_agent_note "${rcpw_todo}" 'Combine parallel work on the branch' "${rcpw_note}"; then
    echo "${SCRIPT_NAME}: noted the parallel work in ${rcpw_todo}" >&2
  fi
  return 1
}

## Usage: refuse_merge_in_progress DIRECTORY REASON
## Runs `settle_merge_in_progress` at the top level of the working tree that
## contains DIRECTORY, so that a merge in progress there that is redundant
## and that nobody has worked on is aborted:  the function might fetch the
## branch's upstream branch, and might abort the merge.  Then returns 1,
## after printing a diagnostic, if a merge remains in progress in DIRECTORY,
## or if the index of DIRECTORY has unmerged files, as after a cherry-pick, a
## revert, or a `git stash apply` that stopped at conflicts.  `git pull`
## refuses to run in either case.  Returns 0 otherwise.  A merge that remains
## in progress is noted in AGENTS-TODO.md with REASON, such as "It was in
## progress when `git-push-to` tried to pull.":  by
## `settle_merge_in_progress`, followed by a sentence that says why, if it
## stopped at the merge, as when an AI agent is working there or when the
## merge is redundant but somebody has worked on it; and otherwise by
## `report_merge_in_progress_in`, as when the merge is not redundant or the
## upstream branch cannot be fetched, keeping an entry of AGENTS-TODO.md that
## says that running the script again suffices (see `agent_rerun_advice`).
refuse_merge_in_progress() {
  if git -C "$1" rev-parse --verify --quiet MERGE_HEAD > /dev/null; then
    # A subshell leaves the current directory unchanged.
    (
      if ! refuse_top="$(git -C "$1" rev-parse --show-toplevel)" \
        || ! refuse_top="$(physical_path "${refuse_top}")" \
        || ! cd -- "${refuse_top}"; then
        echo "${SCRIPT_NAME}: cannot cd to the top level of $1" >&2
        exit 2
      fi
      settle_merge_in_progress "${refuse_top}" 0 "$2"
    )
    case "$?" in
      0) ;;
      1) return 1 ;;
      *)
        echo "${SCRIPT_NAME}: a merge is in progress in $1; finish it, or abort it with \`git merge --abort\`" >&2
        # An entry that says to abort the merge and then to run the script
        # again still holds.
        report_merge_in_progress_in "$1" "$2" keep
        return 1
        ;;
    esac
  fi
  if [ -n "$(git -C "$1" ls-files --unmerged)" ]; then
    echo "${SCRIPT_NAME}: $1 has unmerged files; resolve them, or abort the operation that left them, such as a cherry-pick" >&2
    return 1
  fi
  return 0
}

## Usage: record_built_head DIRECTORY COMMIT
## Records COMMIT, a full hash such as
## "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b" or the empty string, in the git
## directory of the working tree that contains DIRECTORY, for
## `recorded_built_head`, replacing the commit that it recorded before.  A
## failure to record leaves the earlier record, which `recorded_built_head`
## then prints.
record_built_head() {
  if built_head_file="$(git -C "$1" rev-parse --path-format=absolute --git-path "${built_head_record}")"; then
    printf '%s\n' "$2" 2> /dev/null > "${built_head_file}" || true
  fi
}

## Usage: recorded_built_head DIRECTORY
## Prints the commit that the latest `record_built_head` in DIRECTORY
## recorded, as a full hash such as
## "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b".  `pull_resolving` records the
## head that it fetched, and `merge_build_push` records the head that it
## pushed; either commit's history was built where it was pushed.  Prints
## nothing if that call recorded the empty string, as `pull_resolving` does
## when the upstream repository's branches need not have been built, or if no
## call has recorded a commit in DIRECTORY.  Unlike FETCH_HEAD, which a later
## fetch overwrites, the record changes only when `record_built_head` runs in
## DIRECTORY again.
recorded_built_head() {
  if recorded_file="$(git -C "$1" rev-parse --path-format=absolute --git-path "${built_head_record}" 2> /dev/null)" \
    && [ -f "${recorded_file}" ] \
    && IFS= read -r recorded_hash < "${recorded_file}" \
    && [ -n "${recorded_hash}" ]; then
    git -C "$1" rev-parse --verify --quiet "${recorded_hash}^{commit}" || true
  fi
}

## Usage: report_merge_in_progress_in DIRECTORY [REASON [ADVICE]]
## Runs `report_merge_in_progress` with REASON, no upstream branch, and
## ADVICE at the top level of the working tree that contains DIRECTORY, in a
## subshell that leaves the current directory unchanged.
report_merge_in_progress_in() {
  (
    if report_in_top="$(git -C "$1" rev-parse --show-toplevel)" && cd -- "${report_in_top}"; then
      report_merge_in_progress "${2:-}" '' "${3:-}"
    fi
  )
}

## Usage: commit_staged_before DIRECTORY
## Records the state of the working tree whose top level is DIRECTORY, before
## a commit or a merge, for `commit_staged_again`:  sets
## ${commit_staged_clean} to 1 if the working tree matches the index and its
## untracked files can be listed, and to 0 otherwise, and sets
## ${commit_staged_untracked} to those files, as `untracked_files` prints
## them.
commit_staged_before() {
  commit_staged_clean=0
  if git -C "$1" diff --quiet \
    && commit_staged_untracked="$(cd -- "$1" && untracked_files)"; then
    commit_staged_clean=1
  fi
}

## Usage: untracked_files_changed
## Returns 0 if the files of the working tree in the current directory that
## git does not track and does not ignore differ from those in
## ${commit_staged_untracked} (see `commit_staged_before`), or if they cannot
## be listed, and 1 otherwise.
untracked_files_changed() {
  ! untracked_files_changed_list="$(untracked_files)" \
    || [ "${untracked_files_changed_list}" != "${commit_staged_untracked}" ]
}

## Usage: commit_staged MESSAGE [COMMAND...]
## Commits the changes that are staged in the current directory, the top
## level of a working tree, with the message MESSAGE; the commit is a merge
## commit if a merge is in progress.  `--cleanup=whitespace` keeps every line
## of MESSAGE, whatever comment character the configuration names.  If a
## pre-commit hook rejects the commit, commits again if
## `commit_staged_again`, given COMMAND, can.  Sets ${commit_staged_tree} to
## the tree that the index held before a hook ran, as a hash, so that the
## caller can report the comments that a hook's changes left ragged (see
## `review_split_comments`).
##
## Returns 0 if a commit succeeded, and a nonzero status otherwise.
commit_staged() {
  commit_staged_message="$1"
  shift
  commit_staged_before .
  # `git write-tree` fails if the index has unmerged entries, as git's
  # commit does.
  commit_staged_tree="$(git write-tree 2> /dev/null)" || commit_staged_tree=''
  if printf '%s\n' "${commit_staged_message}" | git commit -q --cleanup=whitespace -F -; then
    return 0
  fi
  commit_staged_again pre-commit "${commit_staged_message}" "${commit_staged_tree}" "$@"
}

## Usage: review_unstaged_changes HOOK RESULT
## Prints a notice for each file that has unstaged changes in the current
## directory, the top level of a working tree, after this package's scripts
## staged the changes of the hook HOOK, such as "pre-commit", as when the hook
## changed the file again when it ran again, and appends the notice to the
## summary (see `review_notice`).  The notice asks for a review of the
## changes, which RESULT, such as "are not staged".
review_unstaged_changes() {
  print_nul_lines git diff --name-only --no-renames -z | while IFS= read -r review_unstaged_file; do
    if [ -n "${review_unstaged_file}" ]; then
      review_notice "${review_unstaged_file} changed after the $1 hook's changes were staged; review its changes, which $2"
    fi
  done
}

## Usage: review_split_comments OLD NEW
## Prints a notice for each place where a formatter, whose changes are those
## between the commits or trees OLD and NEW of the repository of the current
## directory, split a line of a "//" comment's paragraph without refilling the
## paragraph, as google-java-format does (see find-split-comments.awk), and
## appends the notice to the summary (see `review_notice`).  A notice is such
## as "src/A.java:12: the formatter split a comment line here; refill the
## comment's paragraph".
review_split_comments() {
  git diff -U1 --no-ext-diff --no-textconv --no-color --no-prefix --no-renames "$1" "$2" \
    | awk -f "${SCRIPT_DIR}/find-split-comments.awk" \
    | while IFS= read -r review_split_place; do
      review_notice "${review_split_place}: the formatter split a comment line here; refill the comment's paragraph"
    done
}

## Usage: hook_changes_state HOOK TREE
## Prints a phrase that says which of the changes that the hook HOOK, such as
## "pre-commit", made to tracked files in the current directory, the top
## level of a working tree, are staged and which are not, such as "; the
## pre-commit hook's changes to a.txt are staged; its changes to b.txt are
## not staged".  TREE is the tree that the index held when the hook ran, as a
## hash.  The staged changes are those between TREE and the index, and the
## unstaged ones are those between the index and the working tree.  Prints
## nothing if neither exists.
hook_changes_state() {
  hook_state_staged="$(print_nul_lines git diff --cached --name-only --no-renames -z "$2" | paste -s -d ' ' -)"
  hook_state_unstaged="$(print_nul_lines git diff --name-only --no-renames -z | paste -s -d ' ' -)"
  hook_state_owner="the $1 hook's"
  if [ -n "${hook_state_staged}" ]; then
    printf '%s' "; ${hook_state_owner} changes to ${hook_state_staged} are staged"
    hook_state_owner=its
  fi
  if [ -n "${hook_state_unstaged}" ]; then
    printf '%s' "; ${hook_state_owner} changes to ${hook_state_unstaged} are not staged"
  fi
}

## Matches, as a basic regular expression, the whole subject that
## `split_merge_commit` writes for a commit of a hook's changes to a merge, such
## as "Apply the changes of the pre-commit hook".  Compare it only to the
## subject of a commit, not to every line of the message as `git log --grep`
## does, because the body of another commit's message can quote such a subject,
## as when GitHub squashes a pull request.
hook_commit_regexp='Apply the changes of the [a-z-]* hook'

## Usage: hook_commits LOG_ARGUMENT...
## Prints a line "PARENT COMMIT", such as "1a2b3c4... 5d6e7f8..." but with full
## hashes, for each commit that `git log --no-merges LOG_ARGUMENT...` lists and
## whose subject is that of a commit of a hook's changes to a merge (see
## `split_merge_commit`).  Returns 1 if git fails.
hook_commits() {
  hook_commits_log="$(git log --no-show-signature --no-merges --format='%P %H %s' "$@")" || return 1
  printf '%s\n' "${hook_commits_log}" \
    | sed -n -e "s/^\([0-9a-f]* [0-9a-f]*\) ${hook_commit_regexp}\$/\1/p"
}

## Usage: own_commits LOG_ARGUMENT...
## Prints the full hash, one per line, of each commit that
## `git log --no-merges LOG_ARGUMENT...` lists, other than each commit of a
## hook's changes to a merge (see `is_hook_commit`).  Returns 1 if git fails.
own_commits() {
  own_commits_log="$(git log --no-show-signature --no-merges --format='%H %s' "$@")" || return 1
  # Call `is_hook_commit`, which runs several processes, only for a commit
  # whose subject matches.
  for own_commits_hook in $(printf '%s\n' "${own_commits_log}" \
    | sed -n -e "s/^\([0-9a-f]*\) ${hook_commit_regexp}\$/\1/p"); do
    if is_hook_commit "${own_commits_hook}"; then
      own_commits_log="$(printf '%s\n' "${own_commits_log}" | sed -e "/^${own_commits_hook} /d")"
    fi
  done
  printf '%s\n' "${own_commits_log}" | sed -e '/^$/d' -e 's/ .*//'
}

## Usage: is_hook_commit COMMIT
## Returns 0 if COMMIT contains a hook's changes to the merge that is its
## parent, as a commit that `split_merge_commit` made does, and a nonzero
## status otherwise, as when a rebase replayed COMMIT without the merge.
is_hook_commit() {
  git log -1 --format=%s "$1" | grep -q -x -e "${hook_commit_regexp}" \
    && git rev-parse --verify --quiet "$1^1^2" > /dev/null
}

## Usage: split_merge_commit HOOK TREE
## If HEAD, in the current directory, is a merge commit whose tree is not
## TREE, replaces it by two commits:  a merge of the same parents with the
## same message but with the tree TREE, and then a commit of the rest of the
## changes, whose subject says that they are those of the hook HOOK, such as
## "pre-commit".  That subject distinguishes the commit from the branch's own
## work (see ${hook_commit_regexp}).  So a reader can see what the hook changed,
## which `git show` of a single merge commit would mix with the merge's
## resolution of conflicts.  HEAD must be a commit that the caller just made and
## that nothing has pushed, of the files as the hook left them.  TREE is the
## tree that the merge had before the hook changed it, as a hash.  Neither the
## index nor the working tree changes, because the second commit has the tree
## that HEAD had.
## No hook runs:  the hooks accepted the tree of the second commit when the
## caller committed it.  The commits are signed if `commit.gpgSign` is true.
## If the commits cannot be made, prints a notice and leaves HEAD unchanged.
split_merge_commit() {
  if ! split_merge_old="$(git rev-parse --verify --quiet HEAD)" \
    || ! git rev-parse --verify --quiet 'HEAD^2' > /dev/null \
    || [ "$(git rev-parse --verify --quiet 'HEAD^{tree}')" = "$2" ]; then
    return 0
  fi
  split_merge_hook="$1"
  split_merge_tree="$2"
  # `git commit-tree` ignores `commit.gpgSign`.
  if [ "$(git config --type=bool commit.gpgSign 2> /dev/null)" = true ]; then
    split_merge_sign=-S
  else
    split_merge_sign=''
  fi
  # `git commit-tree` succeeds even if it receives no parents or an empty
  # message, so this function checks the status of each command that reads them.
  split_merge_parents="$(git rev-parse "${split_merge_old}^@")" || split_merge_parents=''
  set --
  for split_merge_parent in ${split_merge_parents}; do
    set -- "$@" -p "${split_merge_parent}"
  done
  # The first empty line of a commit object ends its header.
  if [ -n "${split_merge_parents}" ] \
    && split_merge_object="$(git cat-file commit "${split_merge_old}")" \
    && split_merge_message="$(printf '%s\n' "${split_merge_object}" | sed -e '1,/^$/d')" \
    && split_merge_new="$(printf '%s\n' "${split_merge_message}" \
      | git commit-tree ${split_merge_sign:+"${split_merge_sign}"} "$@" "${split_merge_tree}")" \
    && split_merge_new="$(printf '%s\n' "Apply the changes of the ${split_merge_hook} hook" \
      | git commit-tree ${split_merge_sign:+"${split_merge_sign}"} -p "${split_merge_new}" "${split_merge_old}^{tree}")" \
    && git update-ref -m "commit: apply the changes of the ${split_merge_hook} hook" \
      HEAD "${split_merge_new}" "${split_merge_old}"; then
    echo "${SCRIPT_NAME}: committed the ${split_merge_hook} hook's changes separately from the merge, in commit $(git rev-parse --short HEAD)" >&2
  else
    echo "${SCRIPT_NAME}: cannot commit the ${split_merge_hook} hook's changes separately; the merge commit $(git rev-parse --short "${split_merge_old}") includes them" >&2
  fi
}

## Usage: commit_staged_again HOOK MESSAGE TREE [COMMAND...]
## Commits again, with `git commit` and the message MESSAGE, in the current
## directory, the top level of a working tree, after the hook HOOK, such as
## "pre-commit", rejected a commit there.  A hook, such as one that runs a
## formatter, can reject a commit after changing the files that the commit
## changes, so that a commit of the files as the hook left them succeeds.  A
## hook that formats the whole project, such as one that runs
## `./gradlew spotlessApply`, can also change a file that the commit does not
## change, relative to HEAD, if that file was not formatted at HEAD; the
## commit then includes the hook's changes to that file too.  If the commit is
## a merge, this function then moves the hook's changes to a commit of their
## own, which follows the merge (see `split_merge_commit`).  If the commit of
## the files as the hook left them succeeds, the hook accepted its changes, so
## they need no review.
## TREE is the tree that the rejected commit would have had, as a hash such
## as "4b825dc642cb6eb9a060e54bf8d69288fbee4904", or empty if it is not
## known.  This function stages the hook's changes only if
##  * the working tree matched the index before the commit, as
##    ${commit_staged_clean} says (see `commit_staged_before`);
##  * the index still has the tree TREE, so that the hook staged nothing;
##  * the untracked files are still those in ${commit_staged_untracked}, so
##    that the hook created and deleted none (a file that git ignores is not
##    checked); and
##  * the hook changed at least one file, and only modified files.
## Then, if HOOK is "pre-merge-commit", which `git commit` does not run, it
## runs the hook again, with `GIT_EDITOR=:`, as `git merge` runs it, on the
## files as the hook left them, and requires that it succeed without
## changing or staging a file or creating or deleting an untracked file.
## Then it runs COMMAND, if it is given, as a check of those files, and
## commits only if COMMAND succeeds.  `git commit` runs the pre-commit hook
## again.  If a condition above does not hold, it does not stage the hook's
## changes; if a later step fails, the hook's changes stay staged, and the
## commit is not made.  In either case it prints a notice that says that the
## hook rejected the commit, why it was not made again, and which changes
## are staged, and appends the notice to the summary (see `review_notice`).
## A notice for a condition that does not hold names the files whose changes
## are staged, as by a hook that staged them, and those whose changes are not
## (see `hook_changes_state`).  If the hook changed no tracked file but
## created or deleted an untracked file, it prints such a notice too; if the
## hook changed nothing, it prints none.
## For each file that has unstaged changes afterward, as when the hook
## changed a file again when it ran again, it also prints a notice and
## appends it to the summary (see `review_unstaged_changes`).
##
## Sets ${commit_again_fixable} to 1 if the commit failed only because a hook
## rejected files that the index holds and that the working tree matches:
## the hook changed nothing, or this function staged the hook's changes and
## then the hook rejected the files as it left them, and no hook staged a
## change or created or deleted an untracked file.  A fix of the files that
## the hook rejected can then be committed (see `fix_rejected_commit`).  Sets
## it to 0 otherwise.
##
## Returns 0 if the commit succeeded, and a nonzero status otherwise.
commit_staged_again() {
  commit_again_hook="$1"
  commit_again_message="$2"
  commit_again_tree="$3"
  shift 3
  commit_again_fixable=0
  # The record is of the state before one commit, so it is not used again.
  commit_again_clean="${commit_staged_clean:-0}"
  commit_staged_clean=0
  # Without a working tree that matched the index before the commit, or
  # without TREE, the hook's changes cannot be told from others.
  # `git diff --name-status -z TREE` writes, for each file that differs
  # between TREE and the working tree, a status, such as "M" for a modified
  # file, and then a pathname, so the lines alternate between the two.
  # `--no-renames` keeps git from pairing a deleted file with an added one.
  # An empty status means that the hook changed nothing.
  if [ "${commit_again_clean}" != 1 ] || [ -z "${commit_again_tree}" ] \
    || ! commit_again_status="$(print_nul_lines git diff --name-status --no-renames -z "${commit_again_tree}")"; then
    return 1
  fi
  if [ -z "${commit_again_status}" ]; then
    # The hook changed no tracked file, but it might have created or deleted
    # an untracked file, which is reported as for a hook that also changed a
    # tracked file.
    if untracked_files_changed; then
      review_notice "the ${commit_again_hook} hook rejected the commit; not committing again, because the ${commit_again_hook} hook created or deleted an untracked file"
    elif [ "$(git write-tree 2> /dev/null)" = "${commit_again_tree}" ]; then
      commit_again_fixable=1
    fi
    return 1
  fi
  commit_again_changed="$(printf '%s\n' "${commit_again_status}" | sed -n -e 'n;p')"
  if [ "$(git write-tree 2> /dev/null)" != "${commit_again_tree}" ]; then
    commit_again_refusal="the ${commit_again_hook} hook staged a change"
  elif untracked_files_changed; then
    commit_again_refusal="the ${commit_again_hook} hook created or deleted an untracked file"
  elif printf '%s\n' "${commit_again_status}" | sed -n -e 'p;n' | grep -v -x -q M; then
    commit_again_refusal="the ${commit_again_hook} hook did more than modify files"
  elif ! git add -u || ! commit_again_staged="$(git write-tree)"; then
    commit_again_refusal="the hook's changes cannot be staged"
  else
    commit_again_refusal=''
  fi
  if [ -n "${commit_again_refusal}" ]; then
    review_notice "the ${commit_again_hook} hook rejected the commit; not committing again, because ${commit_again_refusal}$(hook_changes_state "${commit_again_hook}" "${commit_again_tree}")"
    return 1
  fi
  printf '%s\n' "${commit_again_changed}" | while IFS= read -r commit_again_file; do
    echo "${SCRIPT_NAME}: the ${commit_again_hook} hook changed ${commit_again_file}; staged its changes" >&2
  done

  commit_again_failure=''
  if [ "${commit_again_hook}" = pre-merge-commit ]; then
    # `git merge` runs the hook with `GIT_EDITOR=:`, which a hook can
    # require; `git hook run` does not set it.
    if ! GIT_EDITOR=: git hook run --ignore-missing pre-merge-commit; then
      commit_again_failure="the pre-merge-commit hook, run again, failed"
    elif ! git diff --quiet; then
      commit_again_failure="the pre-merge-commit hook, run again, changed a file"
    elif [ "$(git write-tree 2> /dev/null)" != "${commit_again_staged}" ]; then
      commit_again_failure="the pre-merge-commit hook, run again, staged a change"
    elif untracked_files_changed; then
      commit_again_failure="the pre-merge-commit hook, run again, created or deleted an untracked file"
    fi
  fi
  # 1 if a hook rejected the files as the hook left them, rather than
  # COMMAND or the commit itself failing for another reason.
  commit_again_rejected=0
  if [ -n "${commit_again_failure}" ]; then
    case "${commit_again_failure}" in
      *"run again, failed") commit_again_rejected=1 ;;
    esac
  elif [ $# -gt 0 ] && ! "$@"; then
    commit_again_failure="\`$*\` failed"
  else
    echo "${SCRIPT_NAME}: committing again in $(pwd)" >&2
    if ! printf '%s\n' "${commit_again_message}" | git commit -q --cleanup=whitespace -F -; then
      commit_again_failure="the commit failed"
      commit_again_rejected=1
    fi
  fi
  if [ -n "${commit_again_failure}" ]; then
    commit_again_later=''
    if [ "$(git write-tree 2> /dev/null)" != "${commit_again_staged}" ]; then
      commit_again_later="; later changes are staged too"
    fi
    if ! git diff --quiet || untracked_files_changed; then
      commit_again_later="${commit_again_later}; the working tree has later changes, which are not staged"
    fi
    if [ "${commit_again_rejected}" -eq 1 ] && [ -z "${commit_again_later}" ]; then
      commit_again_fixable=1
    fi
    review_notice "the ${commit_again_hook} hook rejected the commit; not committed again, because ${commit_again_failure}; the changes that the ${commit_again_hook} hook made when it rejected the commit are staged${commit_again_later}"
    review_unstaged_changes "${commit_again_hook}" "are not staged"
    return 1
  fi
  split_merge_commit "${commit_again_hook}" "${commit_again_tree}"
  review_unstaged_changes "${commit_again_hook}" "are not committed"
}

## The least number of consecutive non-blank lines that
## `duplicated_blocks_in` considers a block.
duplicated_block_min_lines=10

## Usage: duplicated_blocks_in MERGE PATHNAME
## Reads PATHNAME, which is relative to the top level of the working tree, in
## MERGE, a merge commit, in its first two parents, and in HEAD.  Prints the
## line numbers, in HEAD, of each block of text that occurs at least twice, and
## more often than in either parent, both in MERGE and in HEAD, such as
## "lines 447-667, lines 668-888".  Prints nothing if there is no such block,
## as when a commit after MERGE deleted the extra copy, or if any of the four
## commits lacks PATHNAME.
## A block is at least ${duplicated_block_min_lines} consecutive lines, not
## counting blank lines.  Occurrences that overlap count as one.
duplicated_blocks_in() {
  for dbi_commit in "$1^1" "$1^2" "$1" HEAD; do
    git cat-file blob "${dbi_commit}:$2" 2> /dev/null || return 0
    # End the last line, if the file does not, and then end the file.
    printf '\n\001\n'
  done | LC_ALL=C awk -v size="${duplicated_block_min_lines}" '
    # Parts 1 and 2 are the parents, part 3 is MERGE, and part 4 is HEAD.
    function duplicated(key,  copies) {
      copies = count[3, key] < count[4, key] ? count[3, key] : count[4, key]
      return copies >= 2 && copies > count[1, key] && copies > count[2, key]
    }
    BEGIN { part = 1 }
    $0 == "\001" {
      for (i = 1; i + size - 1 <= n; i++) {
        key = text[i]
        for (j = i + 1; j < i + size; j++) { key = key "\n" text[j] }
        if (part == 4) { keys[i] = key }
        if (!((part, key) in next_start) || i >= next_start[part, key]) {
          count[part, key]++
          next_start[part, key] = i + size
        }
      }
      if (part < 4) { n = 0; line = 0 }
      part++
      next
    }
    { line++ }
    /[^ \t\r]/ { n++; text[n] = $0; number[n] = line }
    END {
      for (i = 1; i + size - 1 <= n; i++) {
        if (!duplicated(keys[i])) { continue }
        # Extend the block while the next window of lines is duplicated too.
        for (j = i + 1; j + size - 1 <= n; j++) {
          if (!duplicated(keys[j])) { break }
        }
        printf "%slines %d-%d", separator, number[i], number[j + size - 2]
        separator = ", "
        i = j
      }
      if (separator != "") { print "" }
    }'
}

## Usage: warn_duplicated_blocks BUILT [OLD_HEAD]
## Prints a warning for each text file in which a merge duplicated a block of
## text that HEAD still duplicates (see `duplicated_blocks_in`), and appends
## the warning to the summary (see `append_summary`).  Examines each merge
## commit, on the first-parent chain of the current branch, that is in the
## history of none of these:  the remote-tracking branches that the current
## branch pushes to and pulls from, and the commits in BUILT, a list of
## commits, separated by spaces, such as "refs/remotes/upstream/main 1a2b3c4d".
## So it examines a merge that a pull made, and one that an earlier run made
## but did not push.  Ignores a commit in BUILT that is not in the repository.
## If none of those branches and commits exists, examines the merge commits
## since OLD_HEAD, such as the value of HEAD before a merge, or none if
## OLD_HEAD is not given.  Git merges a file without a conflict but
## duplicates a block when each side added the block at a different place, as
## when one side contains a squashed copy of the commits that the other side
## contains.  Sets ${duplicated_blocks_note} to the warnings, separated by two
## spaces, or to the empty string if there are none.  Examines only the files
## that differ from both parents, because in any other file, the merge has the
## text of one parent.  Does not examine a file that has a different pathname in
## a parent or in HEAD, as when one side of the merge renamed the file.  A
## failure to read a commit or a file is not an error.
warn_duplicated_blocks() {
  duplicated_blocks_note=''
  # Unlike `remote_branch_refs`, this does not fetch:  an out-of-date
  # remote-tracking branch leads only to examining more merges.
  wdb_excluded=''
  for wdb_commit in '@{push}' '@{upstream}' $1; do
    if wdb_hash="$(git rev-parse --verify --quiet "${wdb_commit}^{commit}" 2> /dev/null)"; then
      wdb_excluded="${wdb_excluded} ${wdb_hash}"
    fi
  done
  if [ -z "${wdb_excluded}" ]; then
    wdb_excluded="${2:-HEAD}"
  fi
  # Each iteration removes the first line from ${wdb_rest}, whose lines are
  # "MERGE PATHNAME".
  # shellcheck disable=SC2086 # the variable is a list of commits
  wdb_rest="$(git rev-list --first-parent --merges --reverse HEAD --not ${wdb_excluded} 2> /dev/null \
    | while read -r wdb_merge; do
      # Each line of `--numstat` is "ADDED<tab>DELETED<tab>PATHNAME", where
      # ADDED is "-" for a binary file, and PATHNAME is quoted if it contains
      # a special character.  `--no-relative` overrides `diff.relative`, which
      # would omit the files outside the current directory.
      for wdb_parent in 1 2; do
        git -c core.quotePath=false diff --no-ext-diff --no-relative --no-renames --diff-filter=M --numstat \
          "${wdb_merge}^${wdb_parent}" "${wdb_merge}"
      done 2> /dev/null | awk -F '\t' -v merge="${wdb_merge}" '
        $1 != "-" && $3 !~ /^"/ && ++seen[$3] == 2 { print merge " " $3 }'
    done)"
  while [ -n "${wdb_rest}" ]; do
    wdb_line="${wdb_rest%%
*}"
    case "${wdb_rest}" in
      *'
'*) wdb_rest="${wdb_rest#*
}" ;;
      *) wdb_rest='' ;;
    esac
    wdb_merge="${wdb_line%% *}"
    wdb_file="${wdb_line#* }"
    wdb_blocks="$(duplicated_blocks_in "${wdb_merge}" "${wdb_file}")"
    if [ -z "${wdb_blocks}" ]; then continue; fi
    wdb_warning="merge commit $(git rev-parse --short "${wdb_merge}") has more copies of some text in file ${wdb_file} than either of its parents has (${wdb_blocks}); check whether the extra copy is intended, and delete it only if it is redundant, as when one side of the merge squash-merged commits that the other side contains"
    echo "${SCRIPT_NAME}: warning: in $(pwd), ${wdb_warning}" >&2
    append_summary "in $(pwd): ${wdb_warning}"
    duplicated_blocks_note="${duplicated_blocks_note}${duplicated_blocks_note:+  }Warning:  ${wdb_warning}."
  done
}

## Usage: commit_rejected_merge MESSAGE
## Commits, with the message MESSAGE, the merge without conflicts that is in
## progress in the current directory, the top level of a working tree, after
## a pre-merge-commit hook rejected the commit that `git merge` or `git pull`
## tried to make.  It commits as `commit_staged_again` describes, which
## requires that `commit_staged_before` recorded the state of the working
## tree before the merge.  Before committing, it runs the pre-merge-commit
## hook again, on the files as the hook left them; `git commit` then runs the
## pre-commit hook, as for a merge whose conflicts were resolved.  Sets
## ${commit_rejected_tree} to the tree of the merge without any hook's
## changes, as a hash, or to the empty string if it cannot be determined.
##
## Returns 0 if the commit succeeded, and a nonzero status otherwise.
commit_rejected_merge() {
  # The tree of the merge, which the index held when the hook ran.
  commit_rejected_tree="$(git merge-tree --write-tree --no-messages HEAD MERGE_HEAD 2> /dev/null)" \
    || commit_rejected_tree=''
  commit_staged_again pre-merge-commit "$1" "${commit_rejected_tree}"
}

## Usage: commit_resolved_merge RESOLVER COMMIT SOURCE MESSAGE
## Resolves the conflicts of the merge of COMMIT that is in progress in the
## current directory, the top level of a working tree, with
## `resolve_merge_conflicts`, given RESOLVER, COMMIT, and SOURCE, and commits
## the merge with the message MESSAGE.  A merge without conflicts, whose
## commit a pre-merge-commit hook rejected, is committed with
## `commit_rejected_merge` instead.  If a hook rejects the commit of the
## files that the index holds, and RESOLVER, an AI agent such as "claude", is
## not empty, the agent fixes what the hook rejected (see
## `fix_rejected_commit`).  After the commit, prints a notice for each comment
## that the changes of the hooks and of that agent left ragged (see
## `review_split_comments`).  Returns 1, after printing a diagnostic, on
## failure, and leaves the merge in progress, which it notes in
## AGENTS-TODO.md, as `resolve_merge_conflicts` does.  The note gives the end
## of the hooks' output, if the agent ran.
commit_resolved_merge() {
  if [ -z "$(git ls-files --unmerged)" ]; then
    commit_resolved_with=commit_rejected_merge
    commit_resolved_hook=pre-merge-commit
  elif ! resolve_merge_conflicts "$1" "$2" "$3"; then
    return 1
  else
    commit_resolved_with=commit_staged
    commit_resolved_hook=pre-commit
  fi
  # The message is MESSAGE, rather than MERGE_MSG, to which `git merge`
  # appended a list of the conflicts.
  if ! "${commit_resolved_with}" "$4" && ! fix_rejected_merge "$@"; then
    return 1
  fi
  if [ "${commit_resolved_with}" = commit_staged ]; then
    review_split_comments "${commit_staged_tree}" HEAD
  else
    review_split_comments "${commit_rejected_tree}" HEAD
  fi
  forget_conflicted_files
  # The entries of AGENTS-TODO.md about the merge are out of date.
  prune_agent_todo 0
  return 0
}

## Usage: fix_rejected_merge RESOLVER COMMIT SOURCE MESSAGE
## For `commit_resolved_merge`, with the same arguments, after its commit of
## the merge failed:  asks RESOLVER, an AI agent such as "claude", to fix
## what a hook rejected, if it is not empty and if ${commit_again_fixable}
## is 1 (see `commit_staged_again`), and then commits the merge (see
## `fix_rejected_commit`).  Returns 0 if the commit succeeded.  Otherwise
## prints a diagnostic, notes the merge in progress in AGENTS-TODO.md, with
## the end of the hooks' output if the agent ran, and returns 1.
fix_rejected_merge() {
  fix_merge_failed="${SCRIPT_NAME}: cannot commit the merge of $3 in $(pwd); the merge is in progress; finish it with \`git commit\`, or abort it with \`git merge --abort\`"
  fix_merge_reason="\`${SCRIPT_NAME}\` could not commit it."
  if [ -z "$1" ] || [ "${commit_again_fixable:-0}" -ne 1 ]; then
    stop_at_merge "${fix_merge_failed}" "${fix_merge_reason}"
    return 1
  fi
  if ! agent_available "$1"; then
    stop_at_merge "${fix_merge_failed}" "${fix_merge_reason}${agent_unavailable_reason:+  ${agent_unavailable_reason}}"
    return 1
  fi
  # An earlier entry that says that running the script again suffices is
  # out of date once the agent runs.
  prune_agent_todo 0 merge
  fix_merge_branch="$(current_branch)" || fix_merge_branch=HEAD
  fix_rejected_commit "$1" "${commit_resolved_hook}" "$4" \
    "The script merged $3 into branch ${fix_merge_branch}, and the merge is in progress, with every change staged."
  fix_merge_status=$?
  case "${fix_merge_status}" in
    0) return 0 ;;
    2)
      # The agent changed git's configuration, so no git command runs, and
      # the note names the commit that MERGE_HEAD named before the agent ran.
      echo "${fix_merge_failed}" >&2
      # shellcheck disable=SC2154 # set by `fix_rejected_commit`, in agent-functions.sh
      report_agent_session "Fix what the ${commit_resolved_hook} hook rejected in the merge of $3" \
        "$(merge_note "${hook_fix_merge_head}" "\`${SCRIPT_NAME}\` could not commit it, because $1, an AI agent, changed git's configuration, attributes, or hooks while it fixed what the ${commit_resolved_hook} hook rejected.")"
      return 1
      ;;
    3)
      stop_at_merge "${fix_merge_failed}" "${fix_merge_reason}  $(agent_unchanged_reason "$1")"
      return 1
      ;;
  esac
  # shellcheck disable=SC2154 # set by `fix_rejected_commit`, in agent-functions.sh
  if [ "${hook_fix_unnamed}" -eq 1 ]; then
    fix_merge_reason="\`${SCRIPT_NAME}\` could not commit it, and $1, an AI agent, could not fix it, because the output of the failed commit names no file that git tracks.  The accepted changes of $1, if any, are staged."
  else
    fix_merge_reason="\`${SCRIPT_NAME}\` could not commit it, because the ${commit_resolved_hook} hook rejected the commit, and $1, an AI agent, did not fix what the hooks reported.  Its accepted changes, if any, are staged."
  fi
  # The output is indented, so that no line of it starts an entry, and it
  # has no blank line, which would end the paragraph of the note (see
  # prune-agent-todo.awk).
  # shellcheck disable=SC2154 # set by `fix_rejected_commit`, in agent-functions.sh
  if [ -n "${hook_fix_output}" ]; then
    fix_merge_reason="${fix_merge_reason}  The end of the output of the hooks:
$(tail -n 20 -- "${hook_fix_output}" | grep -v '^[[:space:]]*$' | sed -e 's/^/    /')"
  fi
  if [ -n "${agent_session_ids:-}" ]; then
    echo "${fix_merge_failed}" >&2
    report_agent_session "Fix what the ${commit_resolved_hook} hook rejected in the merge of $3" \
      "$(merge_in_progress_note "${fix_merge_reason}")"
  else
    stop_at_merge "${fix_merge_failed}" "${fix_merge_reason}"
  fi
  return 1
}
