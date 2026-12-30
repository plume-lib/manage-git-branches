# shellcheck shell=sh

# Functions that run an AI agent, such as Claude or Codex; that record, in the
# file AGENTS-TODO.md, the agent sessions and merges that a person needs to
# continue; and that ask an agent to fix a failed build.
#
# `common-functions.sh` sources this file.  A script uses these functions by
# sourcing that file, which says what the script must set first.

## Usage: agent_available AGENT
## Succeeds if the command AGENT, "claude" or "codex", can be found and is
## ready to run (see `agent_ready`).  Otherwise prints a diagnostic and
## returns 1, after setting ${agent_unavailable_reason} to a sentence for an
## entry of AGENTS-TODO.md that says why, such as "claude, an AI agent, did
## not run, because it was not ready to run:  it exited with status 1 and
## said "Not logged in".", or to the empty string if AGENT is not on the
## PATH, as when the user does not use it.  Skips the check of `agent_ready`
## if an earlier check in the same run of the script succeeded (see
## `agent_ready_record`), because each check costs a request to the agent's
## service.
##
## A check can fail because the agent's service was briefly unavailable, or
## because a busy machine kept the agent from replying in time.  So
## `agent_available` makes a failed check again, up to ${agent_retries} more
## times, each after a pause of ${MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE}
## seconds, 60 by default, as `run_agent` runs an agent again.  It does not
## make the check again after a failure that a later check would soon find
## too, as when the agent is not logged in or has reached a usage limit (see
## `agent_ready`).  After every check of a call fails, it records that in the
## file that `agent_ready_record` names, so that each later call in the same
## run of the script makes only one check:  if the agent's service is down
## for the whole run, then the pauses delay the script once, not once for
## each working tree that needs the agent.
agent_available() {
  agent_unavailable_reason=''
  if ! command -v "$1" > /dev/null 2>&1; then
    echo "${SCRIPT_NAME}: cannot run $1, which is not on the PATH" >&2
    return 1
  fi
  agent_available_retries_left="${agent_retries}"
  if agent_available_record="$(agent_ready_record)"; then
    case "$(cat -- "${agent_available_record}" 2> /dev/null)" in
      "$$ $1") return 0 ;;
      "$$ $1 unready") agent_available_retries_left=0 ;;
    esac
  else
    agent_available_record=''
  fi
  while true; do
    if agent_ready "$1"; then
      return 0
    elif [ $? -eq 2 ]; then
      agent_available_retries_left=0
    else
      # The pause is checked only when it is needed, so that a malformed
      # value stops no check that succeeds at once.
      agent_available_pause="${MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE:-60}"
      case "${agent_available_pause}" in
        "" | *[!0-9]*)
          echo "${SCRIPT_NAME}: MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE is not a number of seconds, so whether $1 is ready to run is not checked again: ${agent_available_pause}" >&2
          agent_available_retries_left=0
          ;;
      esac
    fi
    if [ "${agent_available_retries_left}" -eq 0 ]; then
      # A failure to write the record costs only more checks.
      if [ -n "${agent_available_record}" ]; then
        printf '%s %s unready\n' "$$" "$1" > "${agent_available_record}" 2> /dev/null || true
      fi
      # shellcheck disable=SC2034 # set for the caller
      agent_unavailable_reason="$1, an AI agent, did not run, because it was not ready to run:  ${agent_ready_message}."
      return 1
    fi
    agent_available_retries_left=$((agent_available_retries_left - 1))
    echo "${SCRIPT_NAME}: checking again in ${agent_available_pause} seconds whether $1 is ready to run" >&2
    sleep "${agent_available_pause}"
  done
}

## Usage: agent_ready_record
## Prints the pathname of the file in which `agent_ready` records that an AI
## agent was ready to run, and in which `agent_available` records that every
## check of a call failed:  manage-git-branches-agent-ready in the common git
## directory of the current directory, such as
## "/home/me/myrepo/.git/manage-git-branches-agent-ready".  The file holds
## the process id of the script, which every subshell shares as `$$`, and the
## agent, as in "12345 claude", followed by " unready" after the failures, as
## in "12345 claude unready".  A later run of the script, which has another
## process id, ignores the file.  Neither agent can write the git
## directory.  Prints nothing, and returns 1, if the current directory is not
## in a working tree.
agent_ready_record() {
  agent_ready_dir="$(git rev-parse --path-format=absolute --git-common-dir 2> /dev/null)" \
    && [ -n "${agent_ready_dir}" ] \
    && printf '%s\n' "${agent_ready_dir}/manage-git-branches-agent-ready"
}

## Usage: agent_rerun_advice AGENT TASK [STEP]
## Prints a sentence for an entry of AGENTS-TODO.md that says that running
## the same command again, once the AI agent AGENT can run, asks it to do
## TASK, such as "resolve the conflicts", so that no person needs to.  If
## STEP is given, such as "abort the merge with `git merge --abort`", the
## sentence says to do STEP before running the command again.  The sentence
## does not name the command:  `git-pull-from` and `git-rebase-to` run
## `git-push-to`, whose name ${SCRIPT_NAME} would then give.
## The end of the sentence that `agent_rerun_advice` prints, by which
## `prune_agent_todo` recognizes an entry that gives such advice.
agent_rerun_advice_end=', so no person needs to.'
agent_rerun_advice() {
  if [ -n "${3:-}" ]; then
    printf 'Once %s can run, %s; then running the same command again asks %s to %s%s\n' "$1" "$3" "$1" "$2" "${agent_rerun_advice_end}"
  else
    printf 'Once %s can run, running the same command again asks it to %s%s\n' "$1" "$2" "${agent_rerun_advice_end}"
  fi
}

## Usage: agent_unchanged_reason AGENT
## Prints a sentence for an entry of AGENTS-TODO.md that says that the AI
## agent AGENT failed without changing anything and is not ready to run, as
## `run_agent` reports with status 3, and why the last check of `agent_ready`
## failed, as ${agent_ready_message} says.
agent_unchanged_reason() {
  printf '%s, an AI agent, failed before changing anything, and it is not ready to run:  %s.\n' "$1" "${agent_ready_message}"
}

## Usage: agent_ready AGENT [--quiet]
## Succeeds if the AI agent AGENT, "claude" or "codex", is ready to run:  if
## it answers a request for a one-word reply.  The request fails if the agent
## is not logged in, if it has reached a usage limit, or if it cannot reach
## its service; it costs a fraction of a cent.  (`codex login status` would
## succeed in the last two cases, and Claude can report that a user is
## logged in although the login has expired.)  The request runs in the root
## directory, so that no file of a working tree configures the agent, with
## no tools for Claude and a read-only sandbox for Codex, and without
## keeping a session.  Otherwise sets ${agent_ready_diagnostic} to a
## diagnostic, which includes the agent's own message, and prints it unless
## --quiet is given, after setting ${agent_ready_message} to a phrase for
## an entry of AGENTS-TODO.md that says how the request failed, such as "it
## exited with status 1 and said "Not logged in"" (see
## `agent_ready_summary`).  Then returns 2 if a request made soon would fail
## too:  if the agent's output says that it is not logged in, that it has
## reached a usage limit, or that it has no credit (see
## ${agent_lasting_failure_RE}), or if AGENT is neither "claude" nor "codex";
## for such output, it also appends a line to the summary (see
## `note_agent_lasting_failure`).  Otherwise returns 1, as when the agent's
## service was briefly unavailable or the agent did not reply in time.  Writes
## the file that `agent_ready_record` names after a success, and removes it
## after a failure.
agent_ready_prompt='Reply with the single word OK.'
## The number of seconds that `agent_ready` waits for the agent's reply.
agent_ready_time_limit=120
## Matches, with case ignored, output of an AI agent that says that the
## agent has reached a usage limit or has no credit, such as "Claude AI usage
## limit reached", "You've hit your usage limit", "You've hit your 5-hour
## limit · resets 4:20pm (America/Los_Angeles) · out of usage credits", or
## "Credit balance is too low", but not "Rate limit exceeded" or "Rate limit
## reached for gpt-5 in organization org-abc on tokens per min", which a
## later request can avoid.
agent_usage_limit_RE='usage limit|hit your ((usage|[0-9]+-hour|daily|weekly|monthly) )?limit|credit balance|out of ([a-z]+ )?(usage|credits)'
## Matches, with case ignored, output of an AI agent that says that a request
## failed for a reason that lasts:  output that ${agent_usage_limit_RE}
## matches, or output that says that the agent is not logged in, such as "Not
## logged in · Please run /login", "Invalid API key", "OAuth token has
## expired", or "401 Unauthorized", but not "Service unavailable" or
## "Authentication service temporarily unavailable", which a later request
## can avoid.
agent_lasting_failure_RE="log ?in|logged (in|out)|api key|oauth token|token (has )?expired|authentication[_ ](error|failed)|not authenticated|unauthori[sz]ed|forbidden|${agent_usage_limit_RE}"
agent_ready() {
  case "$1" in
    claude)
      agent_ready_login='claude auth login'
      agent_ready_output="$(cd / && printf '%s\n' "${agent_ready_prompt}" \
        | run_with_time_limit "${agent_ready_time_limit}" claude -p --restricted \
          --strict-mcp-config --no-session-persistence --tools '' 2>&1)"
      ;;
    codex)
      agent_ready_login='codex login'
      agent_ready_output="$(cd / && printf '%s\n' "${agent_ready_prompt}" \
        | run_with_time_limit "${agent_ready_time_limit}" codex exec \
          --skip-git-repo-check --ephemeral --sandbox read-only - 2>&1)"
      ;;
    *)
      agent_ready_message='it is neither claude nor codex'
      agent_ready_diagnostic="${SCRIPT_NAME}: unknown AI agent: $1"
      if [ "${2-}" != --quiet ]; then
        echo "${agent_ready_diagnostic}" >&2
      fi
      return 2
      ;;
  esac
  agent_ready_status=$?
  agent_ready_file="$(agent_ready_record)" || agent_ready_file=''
  if [ "${agent_ready_status}" -eq 0 ]; then
    # A failure to write the record costs only another check.
    if [ -n "${agent_ready_file}" ]; then
      printf '%s %s\n' "$$" "$1" > "${agent_ready_file}" 2> /dev/null || true
    fi
    return 0
  fi
  if [ -n "${agent_ready_file}" ]; then
    rm -f -- "${agent_ready_file}"
  fi
  agent_ready_message="$(agent_ready_summary "${agent_ready_status}" "${agent_ready_output}")"
  # The message gives the login command last:  checkbashisms takes a closing
  # backquote followed by text such as ".  It said" for a `.` command with
  # arguments.  An agent that has reached a usage limit is logged in, so the
  # message then omits the login command.
  if printf '%s\n' "${agent_ready_output}" | grep -q -i -E -e "${agent_usage_limit_RE}"; then
    agent_ready_diagnostic="${SCRIPT_NAME}: $1 is not ready to run (status ${agent_ready_status}).  It said: ${agent_ready_output}"
  else
    agent_ready_diagnostic="${SCRIPT_NAME}: $1 is not ready to run (status ${agent_ready_status}).  It said: ${agent_ready_output}  If it is not logged in, log in with \`${agent_ready_login}\`"
  fi
  if [ "${2-}" != --quiet ]; then
    printf '%s\n' "${agent_ready_diagnostic}" >&2
  fi
  if [ "${agent_ready_status}" -le 128 ] \
    && printf '%s\n' "${agent_ready_output}" | grep -q -i -E -e "${agent_lasting_failure_RE}"; then
    note_agent_lasting_failure "$1"
    return 2
  fi
  return 1
}

## The text after AGENT in the line that `note_agent_lasting_failure` appends.
agent_lasting_failure_phrase=', an AI agent, is not ready to run, and a request made soon would fail too:  '

## Usage: note_agent_lasting_failure AGENT
## Appends to the summary (see `append_summary`), unless the summary already
## contains it, a line that says that the AI agent AGENT is not ready to run
## and that a request made soon would fail too, followed by
## ${agent_ready_message}, as in "claude, an AI agent, is not ready to run, and
## a request made soon would fail too:  it exited with status 1 and said
## "You've hit your 5-hour limit"".  `resolve-conflicts` recognizes the line
## by ${agent_lasting_failure_phrase}, and runs no further chain.
note_agent_lasting_failure() {
  note_lasting_line="$1${agent_lasting_failure_phrase}${agent_ready_message}"
  if [ -n "${summary_file:-}" ] \
    && ! grep -q -F -x -e "${note_lasting_line}" -- "${summary_file}" 2> /dev/null; then
    append_summary "${note_lasting_line}"
  fi
}

## Usage: agent_ready_summary STATUS OUTPUT
## Prints a phrase that says how the request of `agent_ready` failed, given
## its exit status STATUS, such as 1, and the agent's output OUTPUT, such as
## "Not logged in":  for example, "it exited with status 1 and said "Not
## logged in"", or "it was ended by signal 15, as when it does not reply
## within 120 seconds" for a STATUS above 128, which `run_with_time_limit`
## causes when the agent runs too long.  The phrase omits each line of OUTPUT
## up to and including the last line that is the request
## ${agent_ready_prompt}:  Codex begins its output with a header, such as
## "OpenAI Codex v0.50.0", "workdir: /", and "session id: ...", that ends
## with the request, and any error message follows it.  The phrase is one
## line:  it gives the rest of OUTPUT with each run of whitespace, including
## newlines, replaced by one space, and with only the last 300 characters of
## a longer result, where an agent's final error message is.
agent_ready_summary() {
  if [ "$1" -gt 128 ]; then
    printf 'it was ended by signal %s, as when it does not reply within %s seconds' "$(($1 - 128))" "${agent_ready_time_limit}"
  else
    printf 'it exited with status %s' "$1"
  fi
  agent_ready_summary_output="$(printf '%s\n' "$2" \
    | awk -v prompt="${agent_ready_prompt}" '$0 == prompt { n = 0; next } { line[++n] = $0 } END { for (i = 1; i <= n; i++) print line[i] }' \
    | tr -s '[:space:]' ' ' | sed -e 's/^ //' -e 's/ $//')"
  # Counts UTF-8 characters, not bytes, from the end:  each byte that is not
  # a continuation byte, \200 through \277, begins a character.  The C locale
  # makes awk see bytes, whatever the user's locale.
  agent_ready_summary_output="$(printf '%s\n' "${agent_ready_summary_output}" \
    | LC_ALL=C awk '{ s = s (NR > 1 ? "\n" : "") $0 }
        END {
          # start is where the last character counted so far begins.
          chars = 0
          for (i = length(s); i >= 1; i--) {
            if (substr(s, i, 1) !~ /^[\200-\277]$/) {
              if (++chars > 300) {
                printf "...%s", substr(s, start)
                exit
              }
              start = i
            }
          }
          printf "%s", s
        }')"
  if [ -n "${agent_ready_summary_output}" ]; then
    printf ' and said "%s"' "${agent_ready_summary_output}"
  fi
  printf '\n'
}

## The number of times that `run_agent` runs an agent again after it fails
## without changing anything, and that `agent_available` checks again whether
## an agent is ready to run.
agent_retries=2

## Usage: index_digest
## Prints a checksum of the index of the current directory's working tree,
## such as "1234567890 512".  If two runs print the same checksum, then the
## index did not change in between, barring a checksum collision.
index_digest() {
  git ls-files --stage -z | cksum
}

## A directory, such as /tmp/git-push-to.Xy34Zw/git-push-to-build-log.Ab12Cd,
## that the agent that `run_agent` runs can read, besides the working tree and
## the repository, or the empty string for none.  A caller sets it to give
## the agent a file that the agent's sandbox would otherwise keep it from
## reading.  Claude can also write files in the directory, so the directory
## must hold nothing else that matters.
agent_read_dir=''

## Usage: run_agent AGENT PROMPT [MARKER PATHS]
## Runs the AI agent AGENT, "claude" or "codex", in the current directory, the
## top level of a working tree, with
## the instructions PROMPT.  The agent can read and edit the files of the
## working tree and read the repository and ${agent_read_dir}, but nothing
## else; PROMPT can contain
## text from other people, such as conflicting changes, which might try to
## make the agent do more.  Returns 2, after printing a diagnostic, if the
## agent changed git's configuration, attributes, or hooks, after which no git
## command should run in the current directory.  Returns 3, after printing a
## diagnostic, if the agent failed each time without changing anything and
## is not ready to run (see below).  Otherwise returns 1, after printing a
## diagnostic, if the agent fails.
##
## An agent that fails, other than by running out of time or by a signal, as
## when the user interrupts it, without changing HEAD, the index, or any file
## of the working tree, even one that git ignores, did no work that anyone
## must review, and it might succeed if it is run again, as when its service
## was briefly unavailable.  Entries of the form that a script of
## manage-git-branches appends to AGENTS-TODO.md, as another program can
## while the agent runs, do not count as a change (see
## `agent_todo_appended`).  It is run again, up to ${agent_retries} more
## times, each after a pause of ${MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE}
## seconds, 60 by default.  Before each further attempt, this function checks
## whether the agent is ready to run (see `agent_ready`); if a request made
## soon would fail too, as when the agent has reached a usage limit, this
## function makes no further attempt and returns 3 at once.  All of the
## attempts, with the pauses between them, take at most
## ${MANAGE_GIT_BRANCHES_LLM_TIMEOUT} seconds together, 1800 by default, or 0
## for no limit:  at that time, a running attempt is stopped, and no further
## attempt starts.  So an agent that runs long and then fails is run again
## only for the time that remains, if any.  If its last attempt fails so, and
## the agent is then not ready to run (see `agent_ready`), this function
## returns 3:  running the agent again once it is ready, as by running the
## script again, can succeed, and no person need finish its task.  An agent
## that fails so but is ready to run, as when it rejects an option that this
## function passes, makes this function return 1.
##
## MARKER and PATHS, if given, are what the caller uses to find the agent's
## changes:  MARKER is a file in the git directory, which neither agent can
## write, and PATHS is the output of `working_tree_paths`, which the caller
## ran after `wait_for_later_time MARKER`, and the caller also ran
## `linked_files_snapshot MARKER.linked` and
## `agent_todo_snapshot MARKER.agent-todo`; see `resolve_with_agent`.  This
## function then uses them too, and leaves MARKER, MARKER.linked, and
## MARKER.agent-todo in place.  Otherwise, it writes a marker, a record of
## the files with several hard links, and a copy of AGENTS-TODO.md of its
## own, waits, and lists the pathnames, before the first attempt.  An
## attempt that changed nothing leaves them valid for the next attempt.
##
## Appends to ${agent_session_ids}, a blank-separated list, the UUID that
## names the agent's last attempt's session, such as
## "1e55b89c-cfb5-468f-a783-cb104201809b"; the earlier attempts did nothing
## worth continuing.  Appends nothing if this function returns 3, for the
## same reason.
## A caller that sets ${agent_session_ids} to the empty string first can
## report every session that the agent ran in since then, such as one per
## attempt to fix a build.  Prints a diagnostic and appends nothing if the
## session has no UUID:  for Claude, if this system cannot make one, and for
## Codex, if Codex does not print the one that it chose.  Also sets the
## variables that `report_agent_session` reads:  ${agent_session_agent}, which
## is AGENT; ${agent_session_command}, the command that continues a session
## given its UUID, "claude --resume" or "codex resume"; ${agent_session_dir},
## the current directory; and ${agent_session_todo}, the pathname of the file
## AGENTS-TODO.md at the top level of the working tree, or the empty string if
## that file must not be written because git tracks it or the top level is
## unknown.  It is computed before the agent runs, because no git command
## should run after the agent has changed git's configuration.
##
## The agent can read every file of the working tree, including files that
## git ignores, such as a ".env" file, and the repository, including its
## configuration.  Instructions in the conflicting text can make it copy a
## secret from such a file into any file that git tracks, where no check
## finds it, and the script then commits and pushes that file.
run_agent() {
  # Each agent's sandbox keeps it from changing git's configuration or hooks,
  # which name commands that git runs.  Check that anyway.
  if ! git_control_record; then
    echo "${SCRIPT_NAME}: cannot read git's configuration, attributes, or hooks in $(pwd)" >&2
    return 1
  fi
  run_agent_limit="${MANAGE_GIT_BRANCHES_LLM_TIMEOUT:-1800}"
  case "${run_agent_limit}" in
    *[!0-9]*)
      echo "${SCRIPT_NAME}: MANAGE_GIT_BRANCHES_LLM_TIMEOUT is not a number of seconds: ${run_agent_limit}" >&2
      return 1
      ;;
  esac
  case "$1" in
    claude)
      agent_session_command="claude --resume"
      ;;
    codex)
      agent_session_command="codex resume"
      if ! run_agent_repository="$(git rev-parse --path-format=absolute --git-common-dir)" \
        || ! run_agent_codex="$(codex_installation)"; then
        echo "${SCRIPT_NAME}: cannot find the files that codex needs to read" >&2
        return 1
      fi
      # Codex chooses its session's UUID and prints it on standard error, in
      # a header line such as "session id: 01a19ac9-dab5-7570-93b6-6ba41bf65093".
      # `tee` copies standard error to a file, from which the first such line
      # is read, and still shows it to the user.  The file and the file that
      # holds Codex's exit status are in the git directory, which Codex
      # cannot write.
      if ! run_agent_git_dir="$(git rev-parse --absolute-git-dir)"; then
        echo "${SCRIPT_NAME}: cannot find the git directory of $(pwd)" >&2
        return 1
      fi
      run_agent_log="${run_agent_git_dir}/manage-git-branches-agent-stderr"
      run_agent_status_file="${run_agent_git_dir}/manage-git-branches-agent-status"
      ;;
    *)
      echo "${SCRIPT_NAME}: unknown AI agent: $1" >&2
      return 1
      ;;
  esac
  run_agent_retries_left="${agent_retries}"
  agent_session_agent="$1"
  agent_session_dir="$(pwd)"
  run_agent_session=''
  agent_session_todo="$(agent_todo_path)" || agent_session_todo=''
  run_agent_earlier_ids="${agent_session_ids:-}"
  # A failed attempt changed nothing if it changed neither HEAD nor the
  # index, compared by their contents, nor the working tree, compared by its
  # pathnames and by each file's ctime, as `resolve_with_agent` explains.
  # If no marker can be written, a failed attempt is not run again.
  # ${run_agent_own_marker} is the marker that this function wrote, which it
  # removes before it returns.
  run_agent_own_marker=''
  run_agent_watched=0
  if [ -n "${3:-}" ]; then
    run_agent_marker="$3"
    run_agent_paths="$4"
    run_agent_watched=1
  elif run_agent_marker="$(git rev-parse --path-format=absolute --git-path manage-git-branches-agent-attempt)" \
    && : > "${run_agent_marker}"; then
    run_agent_own_marker="${run_agent_marker}"
    if wait_for_later_time "${run_agent_marker}" "$(pwd)"; then
      run_agent_paths="$(working_tree_paths)"
      linked_files_snapshot "${run_agent_marker}.linked"
      agent_todo_snapshot "${run_agent_marker}.agent-todo"
      run_agent_watched=1
    fi
  fi
  if [ "${run_agent_watched}" -eq 1 ]; then
    run_agent_head="$(git rev-parse --verify --quiet HEAD)"
    run_agent_index="$(index_digest)"
  fi
  # Each agent reads its instructions from standard input.
  #
  # Claude's restricted mode confines the file tools to the current
  # directory, and it ignores the settings files, whose rules, such as a
  # user's "Write(*)", would otherwise permit edits anywhere; a project's
  # settings file could come from the merged branch.  `--strict-mcp-config`
  # leaves out MCP servers, whose tools could act elsewhere.  Of the git
  # commands that Claude can run, which read the repository, `git diff`,
  # `git log`, and `git show` can write a file named by `--output`.  Claude
  # refuses a shell redirection of their output to a file outside the
  # working tree or in `.git`.  `git diff` can also read any file, as in
  # `git diff --no-index /dev/null ~/.ssh/id_rsa`;
  # "blockReadsOutsideWorkingDirectories" refuses a command that names a file
  # outside the working tree.  `--add-dir` makes ${agent_read_dir} a working
  # directory too, so that Claude's file tools can read it, and, under
  # "acceptEdits", write it.
  #
  # Codex's permission profile, which overrides any `sandbox_mode` in the
  # user's configuration, lets the commands that Codex runs write only the
  # working tree, other than `.git`, and read only the working tree, the
  # repository, ${agent_read_dir}, the system's programs and libraries
  # (":minimal"), and Codex's own installation, which its sandbox runs.
  #
  # All attempts share one deadline, so that an attempt that runs long and
  # then fails leaves little or no time for another attempt.
  run_agent_deadline=$(($(date +%s) + run_agent_limit))
  while :; do
    agent_session_ids="${run_agent_earlier_ids}"
    # ${run_agent_attempt_limit} is the number of seconds that this attempt
    # can run, or 0 for no limit.
    run_agent_attempt_limit=0
    if [ "${run_agent_limit}" -ne 0 ]; then
      run_agent_attempt_limit=$((run_agent_deadline - $(date +%s)))
      # The pause before this attempt can end a moment after the deadline;
      # the check after this attempt then reports that time ran out.
      if [ "${run_agent_attempt_limit}" -lt 1 ]; then
        run_agent_attempt_limit=1
      fi
    fi
    case "$1" in
      claude)
        run_agent_session="$(new_uuid)"
        if [ -z "${run_agent_session}" ]; then
          echo "${SCRIPT_NAME}: cannot make a UUID to name claude's session, so no command will be able to continue it" >&2
        fi
        # The UUID contains no character that field splitting or globbing
        # would change, so the unquoted expansion is one option and its value.
        # The expansion of ${agent_read_dir} is quoted, so it is one value.
        # shellcheck disable=SC2086
        printf '%s\n' "$2" | run_with_time_limit "${run_agent_attempt_limit}" claude -p --restricted --strict-mcp-config \
          ${run_agent_session:+--session-id ${run_agent_session}} \
          ${agent_read_dir:+--add-dir "${agent_read_dir}"} \
          --settings '{"permissions": {"blockReadsOutsideWorkingDirectories": true}}' \
          --tools 'Read,Edit,Write,Grep,Glob,Bash' --permission-mode acceptEdits \
          --allowedTools 'Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git status:*),Bash(git ls-files:*),Bash(git merge-base:*)' \
          --disallowedTools 'Bash(git diff *--output*),Bash(git log *--output*),Bash(git show *--output*)'
        run_agent_status=$?
        ;;
      codex)
        # Codex's sandbox protects some names in the working tree, even absent
        # ones, by creating an empty directory to mount over.  Each such
        # directory that did not exist before is removed afterwards.
        run_agent_absent=''
        for run_agent_name in .agents .aws .codex; do
          if [ ! -e "${run_agent_name}" ] && [ ! -L "${run_agent_name}" ]; then
            run_agent_absent="${run_agent_absent} ${run_agent_name}"
          fi
        done
        rm -f -- "${run_agent_status_file}"
        run_agent_codex_extra=''
        if [ -n "${agent_read_dir}" ]; then
          run_agent_codex_extra=", $(toml_string "${agent_read_dir}") = \"read\""
        fi
        {
          {
            printf '%s\n' "$2" | run_with_time_limit "${run_agent_attempt_limit}" codex exec -c 'default_permissions="resolve_conflicts"' \
              -c "permissions.resolve_conflicts.filesystem={\":minimal\" = \"read\", \":project_roots\" = {\".\" = \"write\"}, $(toml_string "${run_agent_repository}") = \"read\", $(toml_string "${run_agent_codex}") = \"read\"${run_agent_codex_extra}}" \
              - 2>&1 1>&3 3>&-
            echo "$?" > "${run_agent_status_file}"
          } | tee -- "${run_agent_log}" >&2
        } 3>&1
        run_agent_status="$(cat -- "${run_agent_status_file}" 2> /dev/null)"
        case "${run_agent_status}" in
          "" | *[!0-9]*) run_agent_status=1 ;;
        esac
        run_agent_session="$(sed -n -e 's/^session id: //p' "${run_agent_log}" 2> /dev/null | head -n 1)"
        if ! is_uuid "${run_agent_session}"; then
          run_agent_session=''
          echo "${SCRIPT_NAME}: codex printed no line \"session id: UUID\", so no command will be able to continue its session" >&2
        fi
        rm -f -- "${run_agent_log}" "${run_agent_status_file}"
        for run_agent_name in ${run_agent_absent}; do
          if [ -d "${run_agent_name}" ] && [ ! -L "${run_agent_name}" ]; then
            # `rmdir` removes only an empty directory.
            rmdir -- "${run_agent_name}" 2> /dev/null || true
          fi
        done
        ;;
    esac
    if [ -n "${run_agent_session}" ]; then
      agent_session_ids="${agent_session_ids:-}${agent_session_ids:+ }${run_agent_session}"
    fi
    if git_control_changed; then
      run_agent_remove_marker
      echo "${SCRIPT_NAME}: $1 changed git's configuration, attributes, or hooks in $(pwd); check them before running git there" >&2
      return 2
    fi
    # The agent left git's configuration unchanged, so git commands are safe.
    if [ "${run_agent_status}" -eq 0 ]; then
      run_agent_remove_marker
      return 0
    fi
    if [ "${run_agent_limit}" -ne 0 ] && [ "$(date +%s)" -ge "${run_agent_deadline}" ]; then
      run_agent_remove_marker
      echo "${SCRIPT_NAME}: $1 did not finish within ${run_agent_limit} seconds; set MANAGE_GIT_BRANCHES_LLM_TIMEOUT to change the limit" >&2
      return 1
    fi
    echo "${SCRIPT_NAME}: $1 failed with status ${run_agent_status}" >&2
    # A status above 128 means that a signal ended the agent, as when the
    # user interrupted it.
    if [ "${run_agent_status}" -gt 128 ]; then
      run_agent_remove_marker
      echo "${SCRIPT_NAME}: $1 was ended by signal $((run_agent_status - 128)), so it is not run again" >&2
      return 1
    fi
    if [ "${run_agent_watched}" -eq 1 ]; then
      run_agent_changes="$(: | working_tree_changes "${run_agent_paths}" "${run_agent_marker}")"
      if agent_todo_appended "${run_agent_marker}.agent-todo"; then
        run_agent_changes="$(printf '%s\n' "${run_agent_changes}" | without_agent_todo_change)"
      fi
    fi
    if [ "${run_agent_watched}" -eq 0 ] \
      || [ "$(git rev-parse --verify --quiet HEAD)" != "${run_agent_head}" ] \
      || [ "$(index_digest)" != "${run_agent_index}" ] \
      || [ -n "${run_agent_changes}" ]; then
      run_agent_remove_marker
      return 1
    fi
    if [ "${run_agent_retries_left}" -eq 0 ]; then
      break
    fi
    # The pause is checked only when it is needed, so that a malformed value
    # stops no agent that succeeds at once.
    run_agent_pause="${MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE:-60}"
    case "${run_agent_pause}" in
      "" | *[!0-9]*)
        echo "${SCRIPT_NAME}: MANAGE_GIT_BRANCHES_LLM_RETRY_PAUSE is not a number of seconds, so $1 is not run again: ${run_agent_pause}" >&2
        break
        ;;
    esac
    if [ "${run_agent_limit}" -ne 0 ] \
      && [ "$(($(date +%s) + run_agent_pause))" -ge "${run_agent_deadline}" ]; then
      echo "${SCRIPT_NAME}: $1 changed nothing, and too little of the ${run_agent_limit} seconds that MANAGE_GIT_BRANCHES_LLM_TIMEOUT allows remains to run it again" >&2
      break
    fi
    # An agent that failed because it is not logged in or has reached a usage
    # limit would fail the same way if it ran again soon.  The diagnostic of
    # `agent_ready` is printed only then, because otherwise the agent runs
    # again.  This check comes after each check that can end the loop, so
    # that the check after the loop is not made too.
    if agent_ready "$1" --quiet; then
      :
    elif [ $? -eq 2 ]; then
      printf '%s\n' "${agent_ready_diagnostic}" >&2
      run_agent_remove_marker
      agent_session_ids="${run_agent_earlier_ids}"
      echo "${SCRIPT_NAME}: $1 failed before changing anything in $(pwd), and it is not run again" >&2
      return 3
    fi
    run_agent_retries_left=$((run_agent_retries_left - 1))
    echo "${SCRIPT_NAME}: $1 changed nothing; running it again in ${run_agent_pause} seconds" >&2
    sleep "${run_agent_pause}"
  done
  run_agent_remove_marker
  # Every attempt failed without changing anything.
  if agent_ready "$1"; then
    echo "${SCRIPT_NAME}: $1 failed before changing anything in $(pwd), although it is ready to run" >&2
    return 1
  fi
  agent_session_ids="${run_agent_earlier_ids}"
  echo "${SCRIPT_NAME}: $1 failed before changing anything in $(pwd)" >&2
  return 3
}

## Usage: run_agent_remove_marker
## For `run_agent`:  removes the marker that it wrote, if any, and the files
## that go with the marker.
run_agent_remove_marker() {
  if [ -n "${run_agent_own_marker}" ]; then
    rm -f -- "${run_agent_own_marker}" "${run_agent_own_marker}.agent-todo" \
      "${run_agent_own_marker}.linked"
  fi
}

## Usage: report_agent_session TASK [NOTE]
## Prints a command that continues, interactively, each session of the AI
## agent that `run_agent` recorded in ${agent_session_ids}, such as
## "cd /home/me/myrepo && claude --resume 1e55b89c-cfb5-468f-a783-cb104201809b".
## The user can then ask the agent about its work, or tell it to finish the
## work in a way that its instructions forbade, such as by creating a file.
## Also appends the commands, under a heading that gives TASK and the time,
## and after NOTE, if NOTE is given and not empty, to the file
## ${agent_session_todo} (see `append_agent_todo`), where the user is less
## likely to overlook them than in the script's output, and appends NOTE, without its last line (see
## `append_merge_note_summary`), and the commands to the summary (see
## `append_summary`).  NOTE is a paragraph such as `merge_in_progress_note`
## prints, or a line that names the saved output of a failed build, such as
## `merge_build_push` writes.  TASK is what
## the agent was asked to do, such as "Fix the build after merging branch
## 'main'"; only its first line is used.  Neither prints nor writes anything
## if no session is recorded.
##
## Runs no git command, because the agent might have changed git's
## configuration.
agent_todo_file=AGENTS-TODO.md
report_agent_session() {
  if [ -z "${agent_session_ids:-}" ]; then
    return 0
  fi
  report_note="${2:-}"
  append_merge_note_summary "${report_note}"
  # The UUIDs contain no character that field splitting or globbing would
  # change, so each unquoted expansion below is the list of UUIDs.
  # shellcheck disable=SC2086
  set -- "$1" ${agent_session_ids}
  report_task="$(printf '%s\n' "$1" | head -n 1)"
  shift
  report_count=$#
  # The Markdown entry for ${agent_session_todo}.
  report_entry="
## ${report_task} (${SCRIPT_NAME}, $(date '+%Y-%m-%d %H:%M:%S'))
"
  if [ -n "${report_note}" ]; then
    report_entry="${report_entry}
${report_note}
"
  fi
  report_index=0
  for report_id in "$@"; do
    report_index=$((report_index + 1))
    report_command="cd $(shell_word "${agent_session_dir}") && ${agent_session_command} ${report_id}"
    if [ "${report_count}" -eq 1 ]; then
      report_session="the session"
    else
      report_session="session ${report_index} of ${report_count}"
      report_entry="${report_entry}
Session ${report_index} of ${report_count}:
"
    fi
    # `echo` in some shells, such as dash, would interpret a backslash in the
    # directory.
    printf '%s\n' "${SCRIPT_NAME}: to continue ${report_session} of ${agent_session_agent}:  ${report_command}" >&2
    append_summary "to continue ${report_session} of ${agent_session_agent} (${report_task}):  ${report_command}"
    report_entry="${report_entry}
\`\`\`sh
${report_command}
\`\`\`
"
  done
  if ! append_agent_todo "${agent_session_todo:-}" "${report_entry}"; then
    return 0
  fi
  if [ "${report_count}" -eq 1 ]; then
    echo "${SCRIPT_NAME}: appended that command to ${agent_session_todo}" >&2
  else
    echo "${SCRIPT_NAME}: appended those commands to ${agent_session_todo}" >&2
  fi
}

## Usage: is_unsafe_to_write FILE
## Returns 0 if FILE exists but is not a regular file with one link:  if it
## is a symbolic link or has another hard link, either of which could make it
## another file outside the working tree, or if it is anything else but a
## regular file.  Returns 1 if FILE does not exist or is a regular file with
## one link.
is_unsafe_to_write() {
  # `find -links +1` prints the file if it has more than one hard link.
  [ -L "$1" ] \
    || { [ -e "$1" ] && [ ! -f "$1" ]; } \
    || [ -n "$(find "$1" -prune -links +1 2> /dev/null)" ]
}

# The title and the explanation with which `append_agent_todo` starts a file
# AGENTS-TODO.md.
# The backquotes are Markdown, not command substitutions.
# shellcheck disable=SC2016
agent_todo_preamble='# AI agent sessions to continue

A script of manage-git-branches, such as `git-push-to`, appends an entry
here when an AI agent fails, when the script rejects its work, or when
the script leaves a merge in progress.  An entry'"'"'s command continues the
agent'"'"'s session interactively.  Delete the entry once you have dealt with
it.'
# Another title and explanation that a file AGENTS-TODO.md can start with,
# which do not mention a merge in progress.  `prune_agent_todo` treats them
# as it treats ${agent_todo_preamble}.
# shellcheck disable=SC2016
agent_todo_preamble_without_merge='# AI agent sessions to continue

A script of manage-git-branches, such as `git-push-to`, appends an entry
here when an AI agent fails or when the script rejects its work.  The
entry'"'"'s command continues the agent'"'"'s session interactively.  Delete the
entry once you have dealt with it.'

## Usage: append_agent_todo FILE ENTRY
## Appends ENTRY, Markdown text that begins with a blank line and a heading,
## to FILE, the pathname of a file AGENTS-TODO.md, which this function creates,
## starting with ${agent_todo_preamble}, if it does not exist.  Returns 1, after
## printing a diagnostic, if it did not write FILE:  because FILE is empty, as
## `agent_todo_path` leaves it if the file must not be written; because FILE
## is unsafe to write (see `is_unsafe_to_write`); or because writing failed.
## Runs no git command.
append_agent_todo() {
  if [ -z "$1" ]; then
    echo "${SCRIPT_NAME}: did not write ${agent_todo_file}, which git tracks or whose working tree is unknown" >&2
    return 1
  fi
  if is_unsafe_to_write "$1"; then
    echo "${SCRIPT_NAME}: did not write $1, which is not a regular file with one link" >&2
    return 1
  fi
  append_todo_new=no
  if [ ! -e "$1" ]; then
    append_todo_new=yes
  fi
  if ! {
    if [ "${append_todo_new}" = yes ]; then
      printf '%s\n' "${agent_todo_preamble}"
    fi
    printf '%s' "$2"
  } >> "$1"; then
    echo "${SCRIPT_NAME}: cannot write $1" >&2
    return 1
  fi
  return 0
}

## Usage: agent_todo_path
## Prints the pathname of the file AGENTS-TODO.md at the top level of the
## working tree that contains the current directory, such as
## "/home/me/myrepo/AGENTS-TODO.md".  Prints nothing, and returns 1, if that
## file must not be written, because git tracks it or because the current
## directory is not in a working tree.
agent_todo_path() {
  agent_todo_top="$(git rev-parse --show-toplevel 2> /dev/null)" || return 1
  if [ -z "${agent_todo_top}" ] \
    || git -C "${agent_todo_top}" ls-files --error-unmatch -- "${agent_todo_file}" > /dev/null 2>&1; then
    return 1
  fi
  printf '%s\n' "${agent_todo_top}/${agent_todo_file}"
}

## Usage: agent_todo_snapshot SNAPSHOT
## Copies the file AGENTS-TODO.md in the current directory, the top level of a
## working tree, to SNAPSHOT, a pathname in the git directory, which no AI
## agent can write, such as "/home/me/myrepo/.git/manage-git-branches-
## agent-start.agent-todo".  Removes SNAPSHOT instead if AGENTS-TODO.md does
## not exist or is unsafe to write (see `is_unsafe_to_write`).
## `agent_todo_appended SNAPSHOT` later compares AGENTS-TODO.md with SNAPSHOT.
agent_todo_snapshot() {
  rm -f -- "$1"
  if [ -f "${agent_todo_file}" ] && ! is_unsafe_to_write "${agent_todo_file}"; then
    cp -- "${agent_todo_file}" "$1" || rm -f -- "$1"
  fi
}

## Usage: agent_todo_appended SNAPSHOT
## Returns 0 if the file AGENTS-TODO.md in the current directory, the top
## level of a working tree, is what it was when `agent_todo_snapshot SNAPSHOT`
## ran, followed by nothing but entries of the form that a script of
## manage-git-branches appends:  each one a blank line, a heading that ends
## with the script's name and a time, as in "## Fix the build after merges
## (git-push-to, 2026-11-10 07:51:59)", and text without a heading.  If
## SNAPSHOT does not exist, then AGENTS-TODO.md must either not exist or begin
## with ${agent_todo_preamble} or ${agent_todo_preamble_without_merge}, as
## `append_agent_todo` writes it.  Returns 1 otherwise:  if AGENTS-TODO.md was
## deleted, if any of its text was changed or removed, if text other than
## such entries was added to it, or if it is unsafe to write (see
## `is_unsafe_to_write`).  Sets ${agent_todo_grew} to 1 if it returns 0 and
## AGENTS-TODO.md has entries that SNAPSHOT lacks, and to 0 otherwise.
##
## An AI agent that runs in the working tree can append such an entry as
## easily as another program can, so a caller reports an appended entry for
## review.
agent_todo_appended() {
  agent_todo_grew=0
  if [ ! -e "${agent_todo_file}" ] && [ ! -L "${agent_todo_file}" ]; then
    [ ! -f "$1" ]
    return
  fi
  if [ ! -f "${agent_todo_file}" ] || is_unsafe_to_write "${agent_todo_file}"; then
    return 1
  fi
  if [ -f "$1" ]; then
    # The number of bytes of SNAPSHOT, which AGENTS-TODO.md must begin with.
    appended_size="$(wc -c < "$1")" || return 1
    appended_size=$((appended_size))
    if ! head -c "${appended_size}" -- "${agent_todo_file}" | cmp -s - "$1"; then
      return 1
    fi
    appended_entries="$(tail -c +"$((appended_size + 1))" -- "${agent_todo_file}" \
      | agent_todo_entries_only '')" || return 1
  elif ! appended_entries="$(agent_todo_entries_only "${agent_todo_preamble}" < "${agent_todo_file}")" \
    && ! appended_entries="$(agent_todo_entries_only "${agent_todo_preamble_without_merge}" < "${agent_todo_file}")"; then
    return 1
  fi
  if [ "${appended_entries}" -gt 0 ]; then
    agent_todo_grew=1
  fi
  return 0
}

## Usage: without_agent_todo_change
## Copies standard input, an output of `working_tree_changes`, to standard
## output, without the line that says that AGENTS-TODO.md at the top level was
## created or changed.  A caller uses it after `agent_todo_appended` returned
## 0.
without_agent_todo_change() {
  grep -F -x -v -e "created a file: ${agent_todo_file}" -e "changed a file: ${agent_todo_file}" || true
}

## Usage: agent_todo_entries_only PREAMBLE
## For `agent_todo_appended`:  prints the number of entries in standard
## input, and returns 0 if standard input is PREAMBLE, which is empty or one
## of the preambles that `append_agent_todo` writes, followed by nothing but
## blank lines and entries of the form that a script of manage-git-branches
## appends (see `agent_todo_appended`).  Returns 1 otherwise.
agent_todo_entries_only() {
  AGENT_TODO_PREAMBLE="$1" awk '
    BEGIN {
      preamble_lines = ENVIRON["AGENT_TODO_PREAMBLE"] == "" ? 0 : split(ENVIRON["AGENT_TODO_PREAMBLE"], preamble, "\n")
      # The same pattern as script_heading_re in prune-agent-todo.awk.
      script_heading_re = "^## .* \\([A-Za-z0-9._-]+, [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9]\\)$"
      ok = 1
      entries = 0
    }
    { sub(/\r$/, "") }
    NR <= preamble_lines { if ($0 != preamble[NR]) ok = 0; next }
    # Every heading, and every other line that begins with "#", must be the
    # heading of an entry, which a blank line precedes.
    /^#/ {
      if ($0 ~ script_heading_re && previous == "") entries++
      else ok = 0
    }
    # Text before the first entry.
    !/^#/ && $0 != "" && entries == 0 { ok = 0 }
    { previous = $0 }
    END {
      if (NR < preamble_lines) ok = 0
      print entries
      exit !ok
    }'
}

## Usage: prune_agent_todo BUILT [RERUN]
## Removes, from the file AGENTS-TODO.md at the top level of the working tree
## that contains the current directory (see `agent_todo_path`), each entry
## that a script of this package wrote about that working tree and that no
## longer applies.  The heading of such an entry ends with the script's name
## and a time, as in "## Fix the build after merges (git-push-to,
## 2026-11-10 07:51:59)".  An entry no longer applies if
##  * it says that the merge of a commit is in progress in the working tree,
##    as `merge_in_progress_note` writes, and no merge of that commit is in
##    progress there, because someone finished or aborted it; or
##  * BUILT is 1, which says that the working tree's HEAD was just built
##    successfully, and the entry gives the command that continues an AI
##    agent's attempt to fix the build of the working tree, as
##    `report_agent_session` writes it for a task such as "Fix the build after
##    merging branch 'main'", or says that running the script again suffices
##    to fix the build of the working tree, as `merge_build_note` writes; or
##  * it says that running the script again suffices (see
##    `agent_rerun_advice`), and RERUN is "merge" and the entry is about the
##    merge in progress in the working tree, or RERUN is "build" and the
##    entry is about a failed build of the working tree, as when the script
##    is about to write a newer entry or to run the agent again; or
##  * RERUN is "parallel", which says that the current branch and its upstream
##    branch have no parallel work that conflicts, and the entry is about
##    such work on the current branch in the working tree, as
##    `refuse_conflicting_parallel_work` writes.
## An entry is about the working tree if it names the working tree's top
## level.  Each other entry is kept:  one with a heading of another form, such
## as one that a person wrote; one of another kind, such as an entry of
## `fix-renovate-prs`; one about another working tree, as in the copy of
## AGENTS-TODO.md that `git-new-branch` makes along with the rest of a working
## tree; and one to which a person added text, such as a note after its
## command.  Lines that follow the last entry belong to it.
##
## Deletes the file if no entry remains and the file holds nothing else but
## ${agent_todo_preamble} or ${agent_todo_preamble_without_merge}, even if no
## entry was removed.  Says what it removed.  Does nothing if the file does
## not exist or is unsafe to write (see `is_unsafe_to_write`).  Replaces the
## file atomically, keeping its permissions.  Just before it replaces or
## deletes the file, checks that the file has not changed since this function
## read it, as when another script appended an entry, and leaves a changed
## file unchanged; this narrows, but does not close, the window in which such
## an append is lost.  A failure to read or to rewrite the file leaves the
## entries for a person to delete, and is reported but is not an error, so
## this function always returns 0.
prune_agent_todo() {
  prune_built="$1"
  prune_rerun="${2:-}"
  prune_todo="$(agent_todo_path)" || return 0
  if [ ! -e "${prune_todo}" ] || is_unsafe_to_write "${prune_todo}"; then
    return 0
  fi
  # The top level of the working tree, as an entry can name it:  as git
  # prints it, with symbolic links resolved, and as `pwd` prints it, which
  # can contain symbolic links.  `merge_in_progress_note` and `run_agent`
  # name the current directory, which is the top level, as `pwd` prints it.
  prune_top="${prune_todo%/*}"
  prune_pwd_top="$(pwd)"
  if prune_prefix="$(git rev-parse --show-prefix)" && [ -n "${prune_prefix}" ]; then
    prune_pwd_top="${prune_pwd_top%/"${prune_prefix%/}"}"
  fi
  set -- "${prune_top}"
  if [ "${prune_pwd_top}" != "${prune_top}" ]; then
    set -- "$@" "${prune_pwd_top}"
  fi
  prune_dirs=''
  prune_prefixes=''
  for prune_dir in "$@"; do
    prune_dirs="${prune_dirs}${prune_dir}
"
    prune_prefixes="${prune_prefixes}$(printf 'cd %s && ' "$(shell_word "${prune_dir}")")
"
  done
  prune_merge_head="$(git rev-parse --verify --quiet MERGE_HEAD)" || prune_merge_head=''
  prune_branch=''
  if [ "${prune_rerun}" = parallel ]; then
    prune_branch="$(current_branch)" || prune_branch=''
  fi
  # A copy of the file, which awk reads, and awk's output are written in the
  # git directory, which is outside the working tree.  The copy also shows
  # whether the file changed while awk read the copy.
  if ! prune_base="$(git rev-parse --path-format=absolute --git-path manage-git-branches-agent-todo)"; then
    echo "${SCRIPT_NAME}: cannot find the git directory of $(pwd), so ${prune_todo} was not pruned" >&2
    return 0
  fi
  if ! prune_old="$(mktemp "${prune_base}.XXXXXX")"; then
    echo "${SCRIPT_NAME}: cannot create a temporary file in the git directory of $(pwd), so ${prune_todo} was not pruned" >&2
    return 0
  fi
  prune_output="${prune_old}.new"
  if ! cp "${prune_todo}" "${prune_old}"; then
    echo "${SCRIPT_NAME}: cannot read ${prune_todo}, so it was not pruned" >&2
    rm -f "${prune_old}"
    return 0
  fi
  # The first line of the output is the counts, and the rest is the new
  # content of the file.  The step fails if awk cannot run the script, as
  # when the script is missing, or if the output cannot be written; either
  # way, awk or the shell prints the cause.
  if ! PRUNE_DIRS="${prune_dirs}" PRUNE_CD_PREFIXES="${prune_prefixes}" \
    PRUNE_MERGE_HEAD="${prune_merge_head}" PRUNE_BUILT="${prune_built}" \
    PRUNE_PARALLEL_BRANCH="${prune_branch}" \
    PRUNE_RERUN="${prune_rerun}" PRUNE_RERUN_END="${agent_rerun_advice_end}" \
    awk -f "${SCRIPT_DIR}/prune-agent-todo.awk" < "${prune_old}" > "${prune_output}" \
    || ! prune_counts="$(head -n 1 "${prune_output}")" || [ -z "${prune_counts}" ]; then
    echo "${SCRIPT_NAME}: cannot process ${prune_todo} with ${SCRIPT_DIR}/prune-agent-todo.awk, so it was not pruned" >&2
    rm -f "${prune_old}" "${prune_output}"
    return 0
  fi
  prune_removed="${prune_counts% *}"
  prune_kept="${prune_counts#* }"
  # `tr` removes the carriage returns of CRLF line endings, and the command
  # substitution removes the final newline.
  prune_delete=0
  if [ "${prune_kept}" -eq 0 ]; then
    prune_rest="$(sed 1d "${prune_output}" | tr -d '\r')"
    if [ "${prune_rest}" = "${agent_todo_preamble}" ] \
      || [ "${prune_rest}" = "${agent_todo_preamble_without_merge}" ]; then
      prune_delete=1
    fi
  fi
  if [ "${prune_removed}" -eq 1 ]; then
    prune_what='1 entry that no longer applies'
  else
    prune_what="${prune_removed} entries that no longer apply"
  fi
  if [ "${prune_delete}" -eq 1 ]; then
    if [ "${prune_removed}" -eq 0 ]; then
      prune_why='which has no entry'
    else
      prune_why='whose entries no longer apply'
    fi
    if ! cmp -s "${prune_old}" "${prune_todo}"; then
      echo "${SCRIPT_NAME}: ${prune_todo} changed while it was being pruned, so it was not deleted" >&2
    elif rm -f "${prune_todo}"; then
      echo "${SCRIPT_NAME}: deleted ${prune_todo}, ${prune_why}" >&2
    else
      echo "${SCRIPT_NAME}: cannot delete ${prune_todo}, ${prune_why}" >&2
    fi
  elif [ "${prune_removed}" -gt 0 ]; then
    # The new file is a copy of the file, so that it keeps the file's
    # permissions, in the same directory, so that `mv` replaces the file
    # atomically.
    if ! prune_new="$(mktemp "${prune_top}/.${agent_todo_file}.XXXXXX")"; then
      echo "${SCRIPT_NAME}: cannot create a temporary file in ${prune_top}, so ${prune_todo} was not pruned" >&2
    elif ! cp -p "${prune_todo}" "${prune_new}" \
      || ! sed 1d "${prune_output}" > "${prune_new}"; then
      echo "${SCRIPT_NAME}: cannot write ${prune_new}, so ${prune_todo} was not pruned" >&2
      rm -f "${prune_new}"
    elif ! cmp -s "${prune_old}" "${prune_todo}"; then
      echo "${SCRIPT_NAME}: ${prune_todo} changed while it was being pruned, so it was not pruned" >&2
      rm -f "${prune_new}"
    elif mv -f "${prune_new}" "${prune_todo}"; then
      echo "${SCRIPT_NAME}: removed from ${prune_todo} ${prune_what}" >&2
    else
      echo "${SCRIPT_NAME}: cannot rewrite ${prune_todo} to remove ${prune_what}" >&2
      rm -f "${prune_new}"
    fi
  fi
  rm -f "${prune_old}" "${prune_output}"
  return 0
}

## Usage: merge_in_progress_note [REASON [UPSTREAM]]
## Prints a paragraph for an entry of AGENTS-TODO.md that says that a merge is
## in progress in the current directory, the top level of a working tree.
## Its first line identifies the merge, as in "The merge of commit
## 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b is in progress in
## /home/me/myrepo-branch-feature."; then come REASON, such as "No conflicted
## file remains.", if it is given and not empty; then, if UPSTREAM is given
## and not empty, a line that says that the merge is probably redundant,
## because UPSTREAM, the name of the branch's upstream branch, such as
## "origin/feature", already contains both of its sides, and otherwise the
## line, if any, that `merge_head_source` prints, which says which branch has
## the merged commit; and last, a line that says what to do, which is to
## abort the merge if it is redundant.  Prints nothing if no merge is in
## progress.
merge_in_progress_note() {
  if ! note_merge_head="$(git rev-parse --verify --quiet MERGE_HEAD)"; then
    return 0
  fi
  note_reason="${1:-}"
  # If UPSTREAM is given, the note says that UPSTREAM has the merged commit.
  # `merge_head_source` could contradict that, because it examines the
  # remote-tracking branch, which can be older than UPSTREAM.
  if [ -z "${2:-}" ]; then
    note_source="$(merge_head_source "${note_merge_head}")"
    if [ -n "${note_source}" ]; then
      note_reason="${note_reason:+${note_reason}
}${note_source}"
    fi
  fi
  merge_note "${note_merge_head}" "${note_reason}" "${2:-}"
}

## Usage: merge_head_source COMMIT
## Prints a sentence that says which branch has COMMIT, a full commit hash
## such as "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b", whose merge is in
## progress in the current directory, the top level of a working tree, so
## that a person can tell what the merge brings into the current branch, such
## as "feature".  If the upstream branch of the current branch has COMMIT in
## its history, the sentence says so, as in "The merged commit is in the
## history of origin/feature, the upstream branch of branch feature.", as
## after a `git pull` that stopped at conflicts.  Otherwise, if the default
## branch of the upstream repository (see `find_upstream_ref`) has COMMIT in
## its history, the sentence names that branch, as in "The merged commit is
## in the history of upstream/master, the default branch of the upstream
## repository."  Otherwise, the sentence says that neither branch has it.
## Examines the refs that earlier fetches wrote, without contacting any
## remote.  Prints nothing if HEAD is detached, or if neither branch is known
## to have COMMIT and the clone has no ref for one of them, as when the
## current branch has no upstream branch, when `branch.NAME.remote` is a URL,
## or when `upstream/HEAD` does not exist, or if the clone does not record
## whether its GitHub repository is a fork (see `fork_upstream`).
merge_head_source() {
  if ! source_branch="$(current_branch)"; then
    return 0
  fi
  source_upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2> /dev/null)" \
    || source_upstream=''
  if [ -n "${source_upstream}" ] \
    && git merge-base --is-ancestor "$1" '@{upstream}' 2> /dev/null; then
    printf 'The merged commit is in the history of %s, the upstream branch of branch %s.\n' \
      "${source_upstream}" "${source_branch}"
    return 0
  fi
  if ! find_upstream_ref 2 2> /dev/null; then
    return 0
  fi
  # shellcheck disable=SC2154 # `find_upstream_ref` sets ${upstream_ref}.
  if git merge-base --is-ancestor "$1" "${upstream_ref}" 2> /dev/null; then
    printf 'The merged commit is in the history of %s, the default branch of the upstream repository.\n' \
      "${upstream_ref#refs/remotes/}"
  elif [ -n "${source_upstream}" ]; then
    printf 'The merged commit is in the history of neither the upstream branch of branch %s nor the default branch of the upstream repository.\n' \
      "${source_branch}"
  fi
}

## Usage: merge_note COMMIT [REASON [UPSTREAM]]
## Prints the paragraph that `merge_in_progress_note` describes, for the
## merge of COMMIT, a full commit hash such as
## "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b", which the caller has found
## in MERGE_HEAD.  Runs no git command, so a caller can use it after an AI
## agent changed git's configuration (see `run_agent`).
merge_note() {
  printf 'The merge of commit %s is in progress in %s.\n' "$1" "$(pwd)"
  shift
  if [ -n "${1:-}" ]; then
    printf '%s\n' "$1"
  fi
  # The last line ends with "; then delete this entry.", by which
  # prune-agent-todo.awk recognizes the end of the paragraph.  The backquotes
  # are Markdown, not command substitutions.
  if [ -n "${2:-}" ]; then
    printf 'It is probably redundant:  %s, the upstream branch, already contains both of its sides.\n' "$2"
    # shellcheck disable=SC2016
    printf 'Unless its resolution has changes that %s lacks, abort it with `git merge --abort`, and run `%s` again; then delete this entry.\n' "$2" "${SCRIPT_NAME}"
  else
    # shellcheck disable=SC2016
    printf '%s\n' 'Finish it (resolve its conflicts and commit it), or abort it with `git merge --abort`; then delete this entry.'
  fi
}

## Usage: report_merge_in_progress [REASON [UPSTREAM [ADVICE]]]
## Appends to AGENTS-TODO.md an entry that says that a merge is in progress in
## the current directory, the top level of a working tree, as
## `merge_in_progress_note` writes it, given REASON and UPSTREAM (see
## `append_agent_note`).  First removes each entry about a merge that is no
## longer in progress, and, unless ADVICE is "keep", each earlier entry about
## the same merge that says that running the script again suffices, whose
## advice is out of date (see `prune_agent_todo`).  ADVICE is "keep" when
## that advice still holds, as when the script refuses to start while the
## merge is in progress (see `refuse_merge_in_progress`).  Then does nothing
## if an entry of the file still has the note's first line, which identifies
## the merge, and its last line, which says what to do, as after an earlier
## run stopped at the same merge:  the earlier entry, such as one that asks a
## person for help, stays.  So an entry that says that a merge is redundant
## is appended even if an earlier entry, written before the merge was
## redundant, notes the same merge.  Does nothing if no merge is in
## progress.  Appends the note to the summary (see
## `append_merge_note_summary`) in each case.  Runs git commands, so it must
## not be called after an AI agent ran without its work being checked; see
## `report_agent_session`.
report_merge_in_progress() {
  report_merge_note="$(merge_in_progress_note "${1:-}" "${2:-}")"
  if [ -z "${report_merge_note}" ]; then
    return 0
  fi
  append_merge_note_summary "${report_merge_note}"
  report_merge_todo="$(agent_todo_path)" || report_merge_todo=''
  if [ "${3:-}" = keep ]; then
    prune_agent_todo 0
  else
    prune_agent_todo 0 merge
  fi
  # The awk program succeeds if an entry, which starts with a line "## ...",
  # has the line ${REPORT_FIRST} and then the line ${REPORT_LAST}.
  if [ -n "${report_merge_todo}" ] && [ -f "${report_merge_todo}" ] \
    && REPORT_FIRST="$(printf '%s\n' "${report_merge_note}" | head -n 1)" \
      REPORT_LAST="$(printf '%s\n' "${report_merge_note}" | tail -n 1)" \
      awk '/^## / { first = 0 }
        first && $0 == ENVIRON["REPORT_LAST"] { found = 1 }
        $0 == ENVIRON["REPORT_FIRST"] { first = 1 }
        END { exit !found }' "${report_merge_todo}"; then
    return 0
  fi
  if append_agent_note "${report_merge_todo}" 'Finish the merge in progress' "${report_merge_note}"; then
    echo "${SCRIPT_NAME}: noted the merge in progress in ${report_merge_todo}" >&2
  fi
}

## Usage: append_agent_note FILE TASK NOTE
## Appends to FILE, a file AGENTS-TODO.md (see `append_agent_todo`), an entry
## under a heading that gives the first line of TASK, such as "Finish the
## merge in progress", and the time, whose text is NOTE, a paragraph such as
## `merge_in_progress_note` prints.  Returns 1, after printing a diagnostic,
## if it does not write FILE.  Runs no git command.
append_agent_note() {
  append_agent_note_task="$(printf '%s\n' "$2" | head -n 1)"
  append_agent_todo "$1" "
## ${append_agent_note_task} (${SCRIPT_NAME}, $(date '+%Y-%m-%d %H:%M:%S'))

$3
"
}

## Usage: stop_at_merge DIAGNOSTIC REASON [UPSTREAM]
## Prints DIAGNOSTIC, which says why the caller leaves the merge in progress
## in the current directory, the top level of a working tree.  If UPSTREAM,
## the name of the branch's upstream branch, such as "origin/feature", is
## given and not empty, then the merge is redundant (see
## `redundant_merge_upstream`):  DIAGNOSTIC does not say what
## to do, and this function then prints a diagnostic that says that the
## merge is probably redundant and should be aborted.  Otherwise DIAGNOSTIC
## says what to do.  Notes the merge in AGENTS-TODO.md, with REASON, such as
## "No conflicted file remains.", and with UPSTREAM (see
## `report_merge_in_progress`).
stop_at_merge() {
  echo "$1" >&2
  if [ -n "${3:-}" ]; then
    echo "${SCRIPT_NAME}: the merge is probably redundant:  $3, the upstream branch, already contains both of its sides; unless its resolution has changes that $3 lacks, abort it with \`git merge --abort\`, and run \`${SCRIPT_NAME}\` again" >&2
  fi
  report_merge_in_progress "$2" "${3:-}"
}

## Usage: new_uuid
## Prints a new random UUID in lowercase, such as
## "1e55b89c-cfb5-468f-a783-cb104201809b", or prints nothing if this system
## cannot make one.
new_uuid() {
  if command -v uuidgen > /dev/null 2>&1; then
    new_uuid_value="$(uuidgen 2> /dev/null | tr 'A-F' 'a-f')"
  else
    new_uuid_value="$(cat /proc/sys/kernel/random/uuid 2> /dev/null)"
  fi
  if is_uuid "${new_uuid_value}"; then
    printf '%s\n' "${new_uuid_value}"
  fi
}

## Usage: is_uuid STRING
## Succeeds if STRING is a UUID in lowercase, such as
## "1e55b89c-cfb5-468f-a783-cb104201809b".
is_uuid() {
  printf '%s\n' "$1" \
    | grep -x -q '[0-9a-f]\{8\}-[0-9a-f]\{4\}-[0-9a-f]\{4\}-[0-9a-f]\{4\}-[0-9a-f]\{12\}'
}

## Usage: codex_installation
## Prints the absolute pathname of the directory that contains Codex's
## programs:  the parent of the directory that contains the `codex` command
## on the PATH, after any symbolic links to that command are followed, such
## as "~/.codex/packages/standalone/releases/0.165.0-x86_64-unknown-linux-musl"
## for ".../bin/codex", or the `@openai/codex` package of an npm installation
## for ".../bin/codex.js".  Returns 1 if `codex` is not on the PATH.
codex_installation() {
  codex_installation_file="$(command -v codex)" || return 1
  codex_installation_links=0
  while [ -L "${codex_installation_file}" ]; do
    codex_installation_links=$((codex_installation_links + 1))
    if [ "${codex_installation_links}" -gt 40 ]; then return 1; fi
    codex_installation_link="$(readlink -- "${codex_installation_file}")" || return 1
    case "${codex_installation_link}" in
      /*) codex_installation_file="${codex_installation_link}" ;;
      *) codex_installation_file="$(dirname -- "${codex_installation_file}")/${codex_installation_link}" ;;
    esac
  done
  physical_path "$(dirname -- "${codex_installation_file}")/.."
}

## Usage: toml_string STRING
## Prints STRING as a TOML basic string, in quotation marks, such as
## "a\"b" for a"b.
toml_string() {
  printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
}

## Usage: git_control_record
## Records what in the current repository names commands that git runs, or
## chooses among them, for `git_control_changed` to compare with:  git's
## configuration, including each file that it includes; the repository's
## `info/attributes` file; and its hooks that are outside the working tree.
## Also records the names of the repository's branches and of the current
## branch.  Returns 1 if it cannot read them.  The current directory must be
## the top level of the working tree.
git_control_record() {
  # Empty if HEAD is detached.
  git_control_record_current="$(current_branch)" || git_control_record_current=''
  git_control_record_branches="$(git for-each-ref --format='%(refname:strip=2)' refs/heads/)" || return 1
  git_control_record_config="$(git_config_entries)" || return 1
  git_control_record_files="$(git_control_files_state)" || return 1
}

## Usage: git_control_changed
## Returns 0 if what `git_control_record` recorded has changed since then, or
## cannot be read or compared now, and 1 otherwise.
##
## It ignores these changes to git's configuration, which another process can
## make at any time, because linked worktrees share one configuration file:
##  * the removal of an entry for a branch, such as "branch.NAME.remote" or
##    "branch.NAME.merge", if the branch did not exist both when
##    `git_control_record` ran and now, as when another process deletes the
##    branch.
##  * the addition of an entry for a branch that exists now but did not when
##    `git_control_record` ran, as when another process creates a worktree
##    for the branch:  "branch.NAME.createdForBranchDirectory" if its value is
##    "true", "branch.NAME.remote" if its value names a configured remote,
##    such as "origin", and "branch.NAME.merge" if its value names a branch,
##    such as "refs/heads/main".
##  * the addition of an upstream to a branch that had none, other than the
##    branch that was current when `git_control_record` ran, as another
##    process's `git push -u` adds it:  "branch.NAME.remote" if its value
##    names a configured remote, and "branch.NAME.merge" if its value is
##    "refs/heads/NAME".
## Any other change of an entry for a branch counts.  That includes an entry
## for a branch that does not exist, which takes effect if a branch of that
## name is created later, and a change of an upstream that a branch already
## has, which takes effect at once in a working tree of that branch.
## The current directory must be the top level of the working tree.
git_control_changed() {
  git_control_changed_branches="$(git for-each-ref --format='%(refname:strip=2)' refs/heads/)" || return 0
  git_control_changed_config="$(git_config_entries)" || return 0
  git_control_changed_files="$(git_control_files_state)" || return 0
  git_control_changed_remotes="$(git remote)" || return 0
  if [ "${git_control_changed_files}" != "${git_control_record_files}" ]; then
    return 0
  fi
  ! git_config_unchanged "${git_control_record_branches}" "${git_control_changed_branches}" \
    "${git_control_record_current}" "${git_control_changed_remotes}" \
    "${git_control_record_config}" "${git_control_changed_config}"
}

## Usage: git_config_entries
## Prints the entries of git's configuration, including those of each file
## that it includes, one per line:  each entry's key, and then, if the entry
## has a value, a control-A character and the value, in which each newline is
## replaced by a control-A character.  For example, it prints the entry
## "core.bare = false" as "core.bare^Afalse", where ^A is the control-A
## character.  Returns 1 if it cannot read the configuration.
git_config_entries() {
  # A pipeline's status is that of its last command, so check first that git
  # can read the configuration.
  git config --list > /dev/null || return 1
  # "--list -z" ends each entry with a NUL character and separates its key
  # from its value with a newline, so that a newline in a value cannot make
  # the rest of the value look like another entry, as it would without "-z".
  git config --list -z | tr '\000\012' '\012\001'
}

## Usage: git_config_unchanged BRANCHES1 BRANCHES2 CURRENT REMOTES CONFIG1 CONFIG2
## Returns 0 if CONFIG2 equals CONFIG1, apart from the changes that
## `git_control_changed` ignores, and 1 otherwise, including if it cannot
## compare them.  CONFIG1 is entries of git's configuration, in the form that
## `git_config_entries` prints, and CONFIG2 is the entries at a later time;
## BRANCHES1 and BRANCHES2 are the names of the repository's branches at
## those times, one per line; CURRENT is the name of the branch, such as
## "main", that was current at the first time, or the empty string if HEAD
## was detached; and REMOTES is the names of the configured remotes, such as
## "origin", one per line.
git_config_unchanged() {
  # The names and entries go to awk on standard input, not in the
  # environment, whose variables have a size limit, about 128 KiB on Linux,
  # that the names of a repository's branches can exceed.  A line that is a
  # control-A character ends each list; no name of a branch or remote, and no
  # entry, is such a line.
  git_config_unchanged_end="$(printf '\001')"
  printf '%s\n' "$1" "${git_config_unchanged_end}" "$2" "${git_config_unchanged_end}" \
    "$4" "${git_config_unchanged_end}" "$5" "${git_config_unchanged_end}" "$6" \
    | GIT_CONFIG_UNCHANGED_CURRENT="$3" awk '
      # Sets name and key, and returns 1, if the current entry is for a
      # branch.  A key is "SECTION.NAME" or "SECTION.SUBSECTION.NAME", in
      # which only SUBSECTION, here the branch name, can contain a dot.  Git
      # prints SECTION and NAME in lower case.
      function branch_entry() {
        if (substr($1, 1, 7) != "branch." || !match(substr($1, 8), /\.[^.]*$/)) {
          return 0
        }
        name = substr($1, 8, RSTART - 1)
        key = substr($1, 8 + RSTART)
        return 1
      }
      # Returns 1 if the current entry, of CONFIG2, is for a branch and is
      # one that `git_control_changed` ignores.  A value that contains a
      # newline, which `git_config_entries` prints as a control-A character,
      # makes NF greater than 2.
      function ignored() {
        if (!branch_entry()) {
          return 0
        }
        if (!(name in both)) {
          # CONFIG1 omits the entries for such a branch, and so does CONFIG2
          # for an entry that CONFIG1 has.
          if ($0 in entry1) {
            return 1
          }
          if (!(name in branches2) || NF != 2) {
            return 0
          }
          return (key == "createdforbranchdirectory" && $2 == "true") \
            || (key == "remote" && ($2 in remote)) \
            || (key == "merge" && substr($2, 1, 11) == "refs/heads/")
        }
        if (name == current || ($1 in key1) || NF != 2) {
          return 0
        }
        return (key == "remote" && ($2 in remote)) \
          || (key == "merge" && $2 == "refs/heads/" name)
      }
      BEGIN {
        FS = "\001"
        current = ENVIRON["GIT_CONFIG_UNCHANGED_CURRENT"]
      }
      $0 == "\001" { list++; next }
      list == 0 { if ($0 != "") { branches1[$0] = 1 }; next }
      list == 1 {
        if ($0 != "") {
          branches2[$0] = 1
          if ($0 in branches1) { both[$0] = 1 }
        }
        next
      }
      list == 2 { if ($0 != "") { remote[$0] = 1 }; next }
      list == 3 {
        entry1[$0] = 1
        key1[$1] = 1
        if (!branch_entry() || (name in both)) { kept[++count1] = $0 }
        next
      }
      ignored() { next }
      ++count2 > count1 || kept[count2] != $0 { differs = 1; exit }
      END { if (differs || list != 4 || count2 != count1) { exit 1 } }
    '
}

## Usage: git_control_files_state
## Prints a summary of the repository's `info/attributes` file and of its
## hooks that are outside the working tree, which name commands that git
## runs, or choose among them.  The summary changes if the contents of any of
## them changes, or if a hook becomes executable or stops being executable,
## because git ignores a hook that is not executable.  If a hook is a symbolic
## link, the same holds for the file to which the link leads, unless that file
## is in the working tree.
## The summary contains SHA-256 digests, because an AI agent could forge a
## weaker checksum, such as that of `cksum`.  Returns 1, after printing a
## diagnostic, if neither `sha256sum` nor `shasum` is installed; also returns
## 1 if it cannot read the attributes file, a hook, or the file to which a
## hook leads, or cannot determine what that file is, as when it is in a
## directory that the user may not search.  A hook that is a dangling link is
## not a failure.
## The current directory must be the top level of the working tree.
git_control_files_state() {
  # The positional parameters are the command that prints a digest.
  if command -v sha256sum > /dev/null; then
    set -- sha256sum
  elif command -v shasum > /dev/null; then
    set -- shasum -a 256
  else
    echo "${SCRIPT_NAME}: neither sha256sum nor shasum is installed" >&2
    return 1
  fi
  git_control_attributes="$(git rev-parse --path-format=absolute --git-path info/attributes)" || return 1
  if [ -f "${git_control_attributes}" ]; then
    "$@" < "${git_control_attributes}" || return 1
  else
    echo "no ${git_control_attributes}"
  fi
  git_control_hooks="$(git rev-parse --path-format=absolute --git-path hooks)" || return 1
  if [ ! -d "${git_control_hooks}" ]; then
    return 0
  fi
  # A hook in the working tree, as with `core.hooksPath` ".githooks", is a
  # file of the working tree, which `resolve_with_agent` checks:  it rejects
  # an agent's change to such a hook unless the hook is a conflicted file,
  # whose conflicts the agent resolves.  So the summary omits the contents of a
  # directory of hooks in the working tree, and the contents of a file in the
  # working tree that a hook links to.
  git_control_hooks_physical="$(physical_path "${git_control_hooks}")" || return 1
  git_control_top="$(pwd -P)"
  case "${git_control_hooks_physical}/" in
    "${git_control_top}/.git/"*) ;;
    "${git_control_top}/"*)
      echo "hooks in the working tree: ${git_control_hooks}"
      return 0
      ;;
  esac
  # A pipeline's status is that of its last command, so do not pipe `find`
  # to `sort`, which would hide a failure to read a hook.
  # shellcheck disable=SC2016 # The inner shell expands ${hook}.
  git_control_hooks_state="$(find "${git_control_hooks}" \( -type f -exec "$@" {} + \
    -exec sh -c 'for hook; do if [ -x "${hook}" ]; then printf "executable: %s\n" "${hook}"; fi; done' sh {} + \) \
    -o -print)" || return 1
  printf '%s\n' "${git_control_hooks_state}" | sort
  git_control_links="$(find "${git_control_hooks}" -type l -print)" || return 1
  printf '%s\n' "${git_control_links}" | sort | while IFS= read -r git_control_link; do
    if [ ! -L "${git_control_link}" ]; then continue; fi
    printf '%s -> %s\n' "${git_control_link}" "$(readlink -- "${git_control_link}")"
    # Do not pipe `link_pathnames` to `tail`, which would hide its failure.
    if ! git_control_targets="$(link_pathnames "${git_control_link}")"; then
      echo "${SCRIPT_NAME}: cannot determine the file to which hook ${git_control_link} leads" >&2
      exit 1
    fi
    git_control_target="$(printf '%s\n' "${git_control_targets}" | tail -n 1)"
    printf 'leads to: %s\n' "${git_control_target}"
    case "${git_control_target}" in
      "${git_control_top}/.git/"*) ;;
      "${git_control_top}/"*) continue ;;
    esac
    if [ -f "${git_control_target}" ]; then
      "$@" < "${git_control_target}" || exit 1
      if [ -x "${git_control_target}" ]; then
        echo "executable"
      fi
    fi
  done
}

## Usage: link_pathnames LINK
## Prints, one per line, the absolute pathname of each file to which the
## symbolic link LINK leads:  LINK's target, then, if that target is itself a
## symbolic link, its target, and so on.  Resolves symbolic links in the
## directory of each pathname.  Stops before a pathname whose directory does
## not exist, and after 40 links, as the kernel's resolution does, in case
## the links form a loop.  Prints nothing if LINK is not a symbolic link.
## Returns 1, after printing the pathnames before the failure, if it cannot
## read a link or cannot tell whether a directory exists, as when the user
## may not search the directory or one that contains it.
link_pathnames() {
  lp_path="$1"
  lp_count=0
  while [ -L "${lp_path}" ] && [ "${lp_count}" -lt 40 ]; do
    lp_count=$((lp_count + 1))
    lp_target="$(readlink -- "${lp_path}")" || return 1
    case "${lp_target}" in
      /*) lp_path="${lp_target}" ;;
      *) lp_path="$(dirname -- "${lp_path}")/${lp_target}" ;;
    esac
    # The directory of the link's target can itself be reached through a
    # link.
    lp_parent="$(dirname -- "${lp_path}")"
    if ! lp_dir="$(physical_path "${lp_parent}" 2> /dev/null)"; then
      if directory_is_missing "${lp_parent}"; then
        return 0
      fi
      return 1
    fi
    lp_path="${lp_dir%/}/$(basename -- "${lp_path}")"
    printf '%s\n' "${lp_path}"
  done
}

## Usage: directory_is_missing DIRECTORY
## Returns 0 if the pathname DIRECTORY leads to no directory:  a component of
## it does not exist or is not a directory, or its symbolic links form a loop.
## Returns 1 if DIRECTORY exists, or if that cannot be determined, as when the
## user may not search a directory that contains it.
directory_is_missing() {
  # `test -d` and `cd` fail in the same way for a missing directory as for an
  # inaccessible one, so examine the reason that `ls` gives.  Any reason other
  # than these counts as "cannot be determined".  "Symbolic link loop" is
  # musl's reason for a loop.  For a loop, the `ls` of uutils coreutils, which
  # Ubuntu uses, ends its diagnostic with
  #   'Os { ..., message: "Too many levels of symbolic links" }'
  # Each pattern matches the end of the diagnostic, because DIRECTORY, which
  # the diagnostic contains, could itself contain the text of a reason.
  if dim_error="$(LC_ALL=C ls -d -- "$1/." 2>&1 > /dev/null)"; then
    return 1
  fi
  case "${dim_error}" in
    *": No such file or directory" | *": Not a directory") return 0 ;;
    *": Too many levels of symbolic links" | *": Symbolic link loop") return 0 ;;
    *", message: \"Too many levels of symbolic links\" }'" | *", message: \"Symbolic link loop\" }'") return 0 ;;
    *) return 1 ;;
  esac
}

## Usage: working_tree_hooks
## Prints the pathname, relative to the top level of the working tree, of
## the directory of git's hooks, if that directory is in the working tree but
## not in `.git`, as with `core.hooksPath` ".githooks"; prints "." if it is
## the top level itself; and prints nothing otherwise.  The directory need
## not exist.  The current directory must be the top level of the working
## tree.  Git resolves a symbolic link in `core.hooksPath`, so the pathname
## is that of the directory that the link leads to; `git_control_changed`
## detects a change to such a link.
working_tree_hooks() {
  wth_hooks="$(git rev-parse --path-format=absolute --git-path hooks)" || return 0
  wth_physical="$(physical_path "${wth_hooks}" 2> /dev/null)" || wth_physical="${wth_hooks}"
  wth_physical="${wth_physical%/}"
  for wth_top in "$(pwd -P)" "$(pwd)"; do
    case "${wth_physical}/" in
      "${wth_top}/") echo "." ;;
      "${wth_top}/.git/"*) ;;
      "${wth_top}/"*) printf '%s\n' "${wth_physical#"${wth_top}"/}" ;;
      *) continue ;;
    esac
    return 0
  done
}

## Usage: build_logged LOG
## Runs `compile-project` in the current directory, writing its output, both
## standard output and standard error, to standard output and to the file LOG.
## Returns the exit status of `compile-project`.
build_logged() {
  # `tee` ignores SIGINT, so that after a Ctrl-C, it still copies the output
  # that `compile-project` prints when it is interrupted.
  { "${SCRIPT_DIR}"/compile-project 2>&1; echo "$?" > "$1.status"; } | (
    trap '' INT
    exec tee "$1"
  )
  build_logged_status="$(cat "$1.status")"
  return "${build_logged_status:-1}"
}

## Usage: fix_failed_build AGENT LOG MESSAGE ACCOUNT
## Asks the AI agent AGENT ("claude" or "codex") to fix the build of the
## current directory, the top level of a working tree, which failed with the
## output in the file LOG, without building; then builds again with
## `compile-project`, writing the output to LOG.  The agent reads a copy of
## LOG, in a temporary directory that it can read (see `with_fix_log_dir`).
## The agent reads the copy
## because its sandbox can keep it from reading LOG itself:  LOG is in the
## git directory, which is outside the working tree of a linked worktree,
## such as one that `git worktree add` made.  It makes up to
## ${build_fix_attempts} attempts.  The agent's instructions begin with
## ACCOUNT, which says what might have broken the build and which commands
## show it, such as "The script just merged commit 1a2b3c4d into branch
## feature.  Branch feature has commits that ...".  Once the build succeeds,
## commits the agent's changes, if any, with the message MESSAGE, such as
## "Fix the build after merging branch 'main'", and prints a notice that
## names the commit, for review (see `review_notice`).  An entry that
## another program, or the agent, appends to AGENTS-TODO.md while the agent
## runs is reported for review and not committed; any other change to
## AGENTS-TODO.md makes this function return 1 (see `agent_todo_appended`).
## If a pre-commit hook rejects the commit after changing files, builds
## again before committing the files as the hook left them (see
## `commit_staged`), and prints a notice for each comment that the hook's
## changes left ragged (see `review_split_comments`).  Returns 1, after
## printing a diagnostic, if the build still fails or the changes cannot be
## committed; the agent's changes then remain, staged but not committed.
## Returns 3 instead if `run_agent` returned 3 for the first attempt:  the
## agent failed each time without changing anything and is not ready to
## run, so nothing remains to review, and no session can be continued.
## Sets ${fix_built} to "failed" or "succeeded" according to the last build
## of the agent's changes, whose output LOG then holds, or to "" if no build
## of them ran, so that LOG still holds the output of the build that failed
## before this call.
build_fix_attempts=3
fix_failed_build() {
  fix_built=''
  # No session is reported if this function fails before the agent runs.
  agent_session_ids=''
  with_fix_log_dir build-log fix_failed_build_attempts "$@"
}

## Usage: with_fix_log_dir NAME FUNCTION [ARGUMENT...]
## Creates a temporary directory, whose name contains NAME, such as
## "build-log", in ${temp_dir} if the script set it (see `make_temp_dir`), so
## that the script's traps remove it if a signal ends the script, and
## otherwise in ${TMPDIR}.  Sets ${fix_log_dir} to its pathname and
## ${agent_read_dir} to the same, so that an AI agent can read the files that
## FUNCTION writes there, and sets ${fix_log_prefix} to the directory's path
## in the working tree (see below).  Then calls FUNCTION with the ARGUMENTs,
## and afterward removes the directory and sets ${agent_read_dir} to the
## empty string.  Returns the exit status of FUNCTION, or 1, after printing a
## diagnostic, if the directory cannot be created.
with_fix_log_dir() {
  with_fix_name="$1"
  shift
  if ! fix_log_dir="$(mktemp -d "${temp_dir:-${TMPDIR:-/tmp}}/${SCRIPT_NAME}-${with_fix_name}.XXXXXX")" \
    || [ -z "${fix_log_dir}" ]; then
    echo "${SCRIPT_NAME}: cannot create a temporary directory" >&2
    return 1
  fi
  # mktemp returns a relative pathname if ${TMPDIR} is relative.
  case "${fix_log_dir}" in
    /*) ;;
    *) fix_log_dir="$(pwd)/${fix_log_dir}" ;;
  esac
  # If ${TMPDIR} is relative or is inside the working tree, so is
  # ${fix_log_dir}, and git lists the files in it:  those that FUNCTION
  # writes, and any file that the agent writes there.  ${fix_log_prefix} is the directory's
  # path relative to the top level of the working tree, followed by "/",
  # such as "tmp/git-push-to.Xy34Zw/git-push-to-build-log.Ab12Cd/", or the
  # empty string if the directory is outside the working tree.  Neither
  # pathname is a symbolic link once `pwd -P` resolves it.
  fix_log_top="$(pwd -P)"
  fix_log_real="$(cd -- "${fix_log_dir}" && pwd -P)" || fix_log_real="${fix_log_dir}"
  case "${fix_log_real}/" in
    "${fix_log_top}"/*) fix_log_prefix="${fix_log_real#"${fix_log_top}"/}/" ;;
    *) fix_log_prefix='' ;;
  esac
  agent_read_dir="${fix_log_dir}"
  "$@"
  fix_status=$?
  agent_read_dir=''
  rm -rf -- "${fix_log_dir}"
  return "${fix_status}"
}

## Usage: without_fix_log_dir
## Copies standard input to standard output, one pathname relative to the
## top level of the working tree per line, without each line that names a
## file in ${fix_log_dir} (see ${fix_log_prefix} in `fix_failed_build`).
without_fix_log_dir() {
  # `awk -v` would interpret a backslash in the prefix, but ENVIRON does not.
  FIX_LOG_PREFIX="${fix_log_prefix}" awk '
    ENVIRON["FIX_LOG_PREFIX"] == "" || index($0, ENVIRON["FIX_LOG_PREFIX"]) != 1'
}

## Usage: fix_failed_build_attempts AGENT LOG MESSAGE ACCOUNT
## Does the work of `fix_failed_build`, with the same arguments, after that
## function has set ${fix_log_dir} to a directory that the agent can read
## and ${fix_log_prefix} to that directory's path in the working tree.
fix_failed_build_attempts() {
  fix_with="$1"
  fix_log="$2"
  fix_log_copy="${fix_log_dir}/$(basename -- "${fix_log}")"
  # The agent's changes are committed below, and so would be any change that
  # the build made to tracked files.
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "${SCRIPT_NAME}: the build changed tracked files in $(pwd); fix the build by hand" >&2
    return 1
  fi
  fix_head="$(git rev-parse --verify HEAD)" || return 1
  fix_attempt=1
  fix_earlier=''
  while :; do
    # Each build rewrites LOG, so each attempt reads a fresh copy.
    if ! cp -- "${fix_log}" "${fix_log_copy}"; then
      echo "${SCRIPT_NAME}: cannot copy ${fix_log} to ${fix_log_dir}" >&2
      return 1
    fi
    if ! fix_untracked="$(untracked_files)"; then
      echo "${SCRIPT_NAME}: cannot list the untracked files of $(pwd)" >&2
      return 1
    fi
    fix_ignored="$(ignored_files)"
    if [ "${fix_attempt}" -gt 1 ]; then
      fix_earlier="

Earlier attempts to fix the build changed files, but the build still failed.  Their changes are staged; \`git diff --cached\` shows them."
    fi
    fix_prompt="You are fixing a failed build in the git working tree $(pwd).
$4  A script then built the project, which failed.  The end of the build output is below; the full output is in ${fix_log_copy}.${fix_earlier}

Rules:

* Make the smallest change that fixes the build and that respects the intent of the current branch and of every branch merged into it.  Often, merging combined changes that do not fit together, such as a call to a method that another branch renamed.
* Do not disable, delete, or weaken tests, checks, or warnings to make the build pass.
* Do not run any git command that changes the index, HEAD, or any other ref, such as \`git add\`, \`git commit\`, \`git checkout\`, \`git restore\`, \`git reset\`, \`git merge\`, \`git stash\`, or \`git rebase\`.  The script commits your changes.
* Run commands in the current directory, which is the working tree, without \`cd\` or \`git -C\`.  A command in another form needs approval, which nobody is present to give.
* Do not build the project or run its tests; the script builds it after you finish.
* Do not create another working copy.
* If you cannot fix the build with confidence, change nothing, and say why.

Finish with a brief summary of the cause of the failure and of your fix.

The end of the build output:

$(tail -n 100 "${fix_log}")"
    # AGENTS-TODO.md, unless git tracks it, is compared with its copy after
    # the agent runs (see `agent_todo_appended`).
    fix_todo_snapshot=''
    if agent_todo_path > /dev/null \
      && fix_todo_snapshot="$(git rev-parse --path-format=absolute --git-path manage-git-branches-build-fix-agent-todo)"; then
      agent_todo_snapshot "${fix_todo_snapshot}"
    fi
    echo "${SCRIPT_NAME}: asking ${fix_with} to fix the build in $(pwd) (attempt ${fix_attempt} of ${build_fix_attempts})" >&2
    run_agent "${fix_with}" "${fix_prompt}"
    fix_agent_status=$?
    # Another program can append entries to AGENTS-TODO.md while the agent
    # runs, and the agent can too.  Neither is staged, and both are reported.
    # Any other change to the file is rejected.
    fix_todo_ok=1
    agent_todo_grew=0
    if [ -n "${fix_todo_snapshot}" ]; then
      if ! agent_todo_appended "${fix_todo_snapshot}"; then
        fix_todo_ok=0
      fi
      rm -f -- "${fix_todo_snapshot}"
    fi
    if [ "${agent_todo_grew}" -eq 1 ]; then
      review_notice "entries were appended to ${agent_todo_file} while ${fix_with} ran, by another program or by ${fix_with}; review them"
    fi
    if [ "${fix_agent_status}" -ne 0 ]; then
      # After a later attempt, the earlier attempts' changes remain staged.
      if [ "${fix_agent_status}" -eq 3 ] && [ "${fix_attempt}" -eq 1 ]; then
        return 3
      fi
      return 1
    fi
    if [ "$(git rev-parse --verify HEAD)" != "${fix_head}" ]; then
      echo "${SCRIPT_NAME}: ${fix_with} changed HEAD in $(pwd)" >&2
      return 1
    fi
    if [ "${fix_todo_ok}" -eq 0 ]; then
      echo "${SCRIPT_NAME}: ${fix_with}, or another program, changed ${agent_todo_file} in $(pwd) other than by appending entries" >&2
      return 1
    fi
    # Stage the agent's changes:  to tracked files, and the files that it
    # created.  The changes of earlier attempts are already staged.
    if ! fix_now_untracked="$(untracked_files)"; then
      echo "${SCRIPT_NAME}: cannot list the untracked files of $(pwd)" >&2
      return 1
    fi
    # A file that the agent writes in ${fix_log_dir} is not part of the fix.
    fix_new="$(printf '%s\n' "${fix_now_untracked}" | grep -F -x -v -- "${fix_untracked}" \
      | grep -F -x -v -e "${agent_todo_file}" | without_fix_log_dir)"
    # A file that git ignores would not be committed, but the build could use
    # it.
    fix_new_ignored="$(ignored_files | grep -F -x -v -- "${fix_ignored}" \
      | grep -F -x -v -e "${agent_todo_file}" | without_fix_log_dir)"
    if [ -n "${fix_new_ignored}" ]; then
      printf '%s\n' "${fix_new_ignored}" | sed -e "s/^/${SCRIPT_NAME}: ${fix_with} created a file that git ignores: /" >&2
      return 1
    fi
    if git diff --quiet && [ -z "${fix_new}" ]; then
      echo "${SCRIPT_NAME}: ${fix_with} did not fix the build in $(pwd); it changed nothing" >&2
      return 1
    fi
    if ! git add -u \
      || ! printf '%s\n' "${fix_new}" | while IFS= read -r fix_file; do
        if [ -n "${fix_file}" ]; then
          GIT_LITERAL_PATHSPECS=1 git add -- "${fix_file}" || exit 1
        fi
      done; then
      echo "${SCRIPT_NAME}: cannot stage the changes of ${fix_with} in $(pwd)" >&2
      return 1
    fi
    if git diff --cached --quiet; then
      echo "${SCRIPT_NAME}: ${fix_with} did not fix the build in $(pwd); its changes undo one another" >&2
      return 1
    fi
    if build_logged "${fix_log}"; then
      fix_built=succeeded
      break
    fi
    # shellcheck disable=SC2034 # set for the caller
    fix_built=failed
    echo "${SCRIPT_NAME}: unable to build in $(pwd)" >&2
    # The next attempt's changes are staged with \`git add -u\`, which would
    # also stage any change that the build made.
    if ! git diff --quiet; then
      echo "${SCRIPT_NAME}: the build changed tracked files in $(pwd); fix the build by hand" >&2
      return 1
    fi
    if [ "${fix_attempt}" -ge "${build_fix_attempts}" ]; then
      echo "${SCRIPT_NAME}: ${fix_with} did not fix the build in $(pwd) in ${build_fix_attempts} attempts; its changes are staged" >&2
      return 1
    fi
    fix_attempt=$((fix_attempt + 1))
  done
  # A pre-commit hook that changes the files is followed by another build.
  if ! commit_staged "$3" "${SCRIPT_DIR}"/compile-project; then
    echo "${SCRIPT_NAME}: cannot commit the changes of ${fix_with} in $(pwd)" >&2
    return 1
  fi
  review_notice "${fix_with} fixed the build in commit $(git rev-parse --short HEAD); review it"
  # shellcheck disable=SC2154 # set by `commit_staged`, in merge-functions.sh
  review_split_comments "${commit_staged_tree}" HEAD
  return 0
}

## Usage: fix_rejected_commit AGENT HOOK MESSAGE ACCOUNT
## Asks the AI agent AGENT ("claude" or "codex") to fix the files that the
## hook HOOK, "pre-commit" or "pre-merge-commit", rejected when the script
## tried to commit, with the message MESSAGE, the changes that are staged in
## the current directory, the top level of a working tree.  Call it only
## after `commit_staged_again` set ${commit_again_fixable} to 1, so that the
## working tree matches the index and no hook staged a change or created or
## deleted a file.  The agent's instructions begin with ACCOUNT, which says
## what the staged changes are, such as "The script merged branch 'main'
## into the current branch, feature.".
##
## First, this function tries the commit again, to capture the output of the
## hook, which `git merge` or `git commit` printed without saving it; that
## costs another run of the hooks.  It tries the commit as
## `commit_staged_again` does:  for "pre-merge-commit", which `git commit`
## does not run, it runs that hook with `git hook run`, and then it runs
## `git commit`, which runs the pre-commit hook.  The output of the try that
## failed is in the file hook-output, in a temporary directory that the
## agent can read (see `with_fix_log_dir`).  A hook can change files when it
## rejects a commit, as a formatter does; if a hook only modified tracked
## files, without staging a change, this function stages its changes and
## tries again, so that the hook checks the files as it left them.  A hook
## that changes the index, as by staging a change, when it rejects a commit,
## or when it is the pre-merge-commit hook and accepts one, ends this
## function, because it might stage a change that nothing checks.  Then the
## agent gets the end of the output, and this function stages the agent's
## changes and tries again.  It asks the agent up to ${hook_fix_attempts}
## times.
##
## The agent can only modify files that git tracks, and only those that the
## hook's output names, such as "docs/CHANGELOG.md" in
## "docs/CHANGELOG.md:41:81 error MD013/line-length" (see
## `hook_output_names`).  A hook that names no file, or names a file by
## another pathname, so leaves the agent's changes rejected.  If the output
## of a failed try names no file that git tracks, as when `git commit`
## failed because it could not sign the commit rather than because a hook
## rejected it, this function does not ask the agent, which could not fix
## it.  The output that
## is checked is a copy that the script made before the agent ran, because
## the agent can write the file of the output that it reads.  The agent
## cannot change the configuration of the hooks, prek.toml and
## .pre-commit-config.yaml in any directory, nor a hook in the working tree,
## as with `core.hooksPath` ".githooks", nor a file in the working tree to
## which a hook is a symbolic link, because git runs the hooks outside the
## agent's sandbox.  But the agent can change a file that a hook reads, such
## as the configuration of a linter, if the hook's output names that file.
## Any other change rejects the agent's work:  to HEAD, MERGE_HEAD, or the
## index; to git's configuration or hooks (see `run_agent`); the creation or
## deletion of a file, even one in a directory that git ignores; or a change
## to a file that git does not track or ignores (see
## `hook_fix_untracked_changes`), even by another program while the agent
## runs.  The exception is AGENTS-TODO.md, to which the agent or another
## program can append entries, as for `fix_failed_build`.
##
## Once a commit succeeds, prints a notice that names it, for review (see
## `review_notice`), and returns 0.  Returns 1, after printing a diagnostic,
## if no commit succeeded; the changes of each hook and of each accepted
## attempt of the agent then remain staged.  Sets ${hook_fix_unnamed} to 1
## if it returned 1 because the output of the last try names no file that
## git tracks, and to 0 otherwise.  Sets ${hook_fix_output} to the
## pathname of a file that holds the output of the last try, which the
## caller can read until it calls this function again, or to the empty
## string if no try ran.  Returns 2 if the agent changed git's
## configuration, attributes, or hooks, after which no git command should run
## (see `run_agent`).  Returns 3 if `run_agent` returned 3 for the first
## attempt:  the agent failed without changing anything and is not ready to
## run (see `run_agent`).
hook_fix_attempts=3
fix_rejected_commit() {
  # No session is reported if this function fails before the agent runs.
  agent_session_ids=''
  hook_fix_output=''
  hook_fix_unnamed=0
  if ! hook_fix_saved="$(git rev-parse --path-format=absolute --git-path manage-git-branches-hook-output)"; then
    echo "${SCRIPT_NAME}: cannot find the git directory of $(pwd)" >&2
    return 1
  fi
  # The output that an earlier call saved is not this call's.
  rm -f -- "${hook_fix_saved}"
  with_fix_log_dir hook-output fix_rejected_commit_attempts "$@"
  hook_fix_status=$?
  # The copy in the temporary directory is gone, so the caller reads the
  # saved one, which is in the git directory.  After status 2, no git
  # command ran, and the saved copy can be out of date.
  if [ "${hook_fix_status}" -ne 2 ] && [ -f "${hook_fix_saved}" ]; then
    # shellcheck disable=SC2034 # set for the caller
    hook_fix_output="${hook_fix_saved}"
  fi
  return "${hook_fix_status}"
}

## Usage: hook_fix_try HOOK MESSAGE LOG
## Tries to commit the changes that are staged in the current directory, the
## top level of a working tree, with the message MESSAGE, as
## `fix_rejected_commit` describes for HOOK, writing the output of the hooks
## and of `git commit` to the file LOG and to standard error.  Returns 0 if
## the commit succeeded, and a nonzero status otherwise.
hook_fix_try() {
  : > "$3" || return 1
  if [ "$1" = pre-merge-commit ]; then
    hook_try_index="$(git write-tree)" || return 1
    # `git merge` runs the hook with `GIT_EDITOR=:`, as `commit_staged_again`
    # explains.
    GIT_EDITOR=: git hook run --ignore-missing pre-merge-commit > "$3" 2>&1
    hook_try_status=$?
    cat -- "$3" >&2
    if [ "${hook_try_status}" -ne 0 ]; then
      return "${hook_try_status}"
    fi
    # The pre-merge-commit hook must not change what the commit holds, in
    # the working tree or in the index.
    if ! git diff --quiet; then
      echo "the pre-merge-commit hook changed a file" >> "$3"
      return 1
    fi
    if [ "$(git write-tree 2> /dev/null)" != "${hook_try_index}" ]; then
      echo "the pre-merge-commit hook changed the index" >> "$3"
      return 1
    fi
  fi
  printf '%s\n' "$2" | git commit -q --cleanup=whitespace -F - > "$3" 2>&1
  hook_try_status=$?
  cat -- "$3" >&2
  return "${hook_try_status}"
}

## Usage: hook_fix_changes
## Prints the files that differ between the index and the working tree of
## the current directory, the top level of a working tree, one per line,
## each preceded by its status and a blank, as in "M docs/CHANGELOG.md".
## `print_nul_lines` turns each newline within a pathname into the byte 001.
hook_fix_changes() {
  print_nul_lines git diff --name-status --no-renames -z | sed -e 'N;s/\n/ /'
}

## Usage: fix_rejected_commit_attempts AGENT HOOK MESSAGE ACCOUNT
## Does the work of `fix_rejected_commit`, with the same arguments, after
## `with_fix_log_dir` has set ${fix_log_dir} to a directory that the agent
## can read and ${fix_log_prefix} to that directory's path in the working
## tree.
fix_rejected_commit_attempts() {
  hook_fix_with="$1"
  hook_fix_hook="$2"
  hook_fix_log="${fix_log_dir}/hook-output"
  if [ -n "$(git ls-files --unmerged)" ] || ! git diff --quiet; then
    echo "${SCRIPT_NAME}: the working tree $(pwd) does not match its index, so ${hook_fix_with} is not asked to fix what the ${hook_fix_hook} hook rejected" >&2
    return 1
  fi
  hook_fix_head="$(git rev-parse --verify HEAD)" || return 1
  hook_fix_merge_head="$(git rev-parse --verify --quiet MERGE_HEAD)" || hook_fix_merge_head=''
  # The tree before the agent's first attempt, against which `git diff
  # --cached` shows every attempt's changes.
  hook_fix_start_tree="$(git write-tree)" || return 1
  if ! hook_fix_untracked="$(hook_fix_files untracked_files)"; then
    echo "${SCRIPT_NAME}: cannot list the untracked files of $(pwd)" >&2
    return 1
  fi
  # Git runs the hooks when the script commits, outside the agent's sandbox.
  hook_fix_hooks_dir="$(working_tree_hooks)"
  hook_fix_attempt=0
  # The number of times that a hook changed files when it rejected a try.
  hook_fix_hook_changes=0
  # The index that each try commits.  A hook that rejects the commit must
  # not change it, because a change that a hook stages, unlike one that it
  # leaves in the working tree, is not checked below.
  hook_fix_index="${hook_fix_start_tree}"
  while :; do
    if hook_fix_try "${hook_fix_hook}" "$3" "${hook_fix_log}"; then
      break
    fi
    cp -- "${hook_fix_log}" "${hook_fix_saved}" 2> /dev/null || true
    # The agent can write ${hook_fix_log}, so `hook_fix_refusals` reads
    # ${hook_fix_output_text}, the output as it was before the agent ran.
    hook_fix_output_text="$(cat -- "${hook_fix_log}")" || hook_fix_output_text=''
    if ! hook_fix_now_index="$(git write-tree)"; then
      echo "${SCRIPT_NAME}: cannot read the index of $(pwd)" >&2
      return 1
    fi
    if [ "${hook_fix_now_index}" != "${hook_fix_index}" ]; then
      echo "${SCRIPT_NAME}: a hook changed the index of $(pwd) when it rejected the commit" >&2
      return 1
    fi
    if [ "$(git rev-parse --verify HEAD)" != "${hook_fix_head}" ]; then
      echo "${SCRIPT_NAME}: HEAD changed in $(pwd), although the commit failed" >&2
      return 1
    fi
    # A hook that changed files when it rejected the commit gets to check
    # the files as it left them, as in `commit_staged_again`.
    hook_fix_changed="$(hook_fix_changes)"
    if [ -n "${hook_fix_changed}" ]; then
      if ! hook_fix_now_untracked="$(hook_fix_files untracked_files)" \
        || [ "${hook_fix_now_untracked}" != "${hook_fix_untracked}" ] \
        || printf '%s\n' "${hook_fix_changed}" | grep -v -q '^M '; then
        echo "${SCRIPT_NAME}: a hook did more than modify files in $(pwd)" >&2
        return 1
      fi
      if ! git add -u || ! hook_fix_index="$(git write-tree)"; then
        echo "${SCRIPT_NAME}: cannot stage the hook's changes in $(pwd)" >&2
        return 1
      fi
      echo "${SCRIPT_NAME}: a hook changed files when it rejected the commit; staged its changes:" \
        "$(printf '%s\n' "${hook_fix_changed}" | cut -c 3- | paste -s -d ' ' -)" >&2
      hook_fix_hook_changes=$((hook_fix_hook_changes + 1))
      if [ "${hook_fix_hook_changes}" -gt "${hook_fix_attempts}" ]; then
        echo "${SCRIPT_NAME}: the hooks changed files each of ${hook_fix_attempts} times that they rejected the commit in $(pwd); all of their changes are staged" >&2
        return 1
      fi
      continue
    fi
    hook_fix_attempt=$((hook_fix_attempt + 1))
    if [ "${hook_fix_attempt}" -gt "${hook_fix_attempts}" ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with} did not fix what the ${hook_fix_hook} hook rejected in $(pwd) in ${hook_fix_attempts} attempts; its changes are staged" >&2
      return 1
    fi
    # `hook_fix_refusals` accepts a change only to a file that the output
    # names, so the agent cannot fix output that names no tracked file.
    if ! printf '%s\n' "${hook_fix_output_text}" | hook_output_names_tracked; then
      # shellcheck disable=SC2034 # set for the caller
      hook_fix_unnamed=1
      echo "${SCRIPT_NAME}: the output of the failed commit in $(pwd) names no file that git tracks, so ${hook_fix_with} is not asked to fix it" >&2
      return 1
    fi
    hook_fix_earlier=''
    if [ "${hook_fix_attempt}" -gt 1 ]; then
      hook_fix_earlier="

Earlier attempts to fix what the hooks rejected changed files, but the hooks still rejected the commit.  Their changes are staged; \`git diff --cached ${hook_fix_start_tree}\` shows them."
    fi
    hook_fix_prompt="You are fixing files that a git hook rejected, in the git working tree $(pwd).
$4  The script then tried to commit the staged changes, and the ${hook_fix_hook} hook rejected the commit.  The end of the output of the hooks is below; the full output is in ${hook_fix_log}.${hook_fix_earlier}

Rules:

* Fix only the problems that the output reports, with the smallest change that fixes each one and that keeps the meaning of the text or code, such as rewrapping a line that is too long.
* Change only files that the output names, by the pathname that it gives them.  The script rejects a change to any other file.
* Do not disable, suppress, or weaken a check, such as by adding a comment that turns a check off, or by changing the configuration of the hooks or of a tool that a hook runs.
* Do not create, delete, or rename a file.
* Do not run any git command that changes the index, HEAD, or any other ref, such as \`git add\`, \`git commit\`, \`git checkout\`, \`git restore\`, \`git reset\`, \`git merge\`, \`git stash\`, or \`git rebase\`.  The script commits your changes.
* Run commands in the current directory, which is the working tree, without \`cd\` or \`git -C\`.  A command in another form needs approval, which nobody is present to give.
* Do not run the hooks, build the project, or run its tests; the script runs the hooks after you finish.
* If you cannot fix the problems with confidence, change nothing, and say why.

Finish with a brief summary of the problems and of your fix.

The end of the output of the hooks:

$(tail -n 100 "${hook_fix_log}")"
    # AGENTS-TODO.md, unless git tracks it, is compared with its copy after
    # the agent runs, as in `fix_failed_build_attempts`.
    hook_fix_todo_snapshot=''
    if agent_todo_path > /dev/null \
      && hook_fix_todo_snapshot="$(git rev-parse --path-format=absolute --git-path manage-git-branches-hook-fix-agent-todo)"; then
      agent_todo_snapshot "${hook_fix_todo_snapshot}"
    fi
    # A hook can create files that git ignores, such as build output, so the
    # files that git ignores are compared only across the agent's run.  Each
    # one is listed, even in a directory that git ignores entirely, so that
    # a file that the agent creates there is found.
    if ! hook_fix_ignored="$(hook_fix_files ignored_each_file)"; then
      echo "${SCRIPT_NAME}: cannot list the ignored files of $(pwd)" >&2
      return 1
    fi
    # A file that is not tracked, and that the agent changes, is found by its
    # status-change time, which is later than the time of this marker.  The
    # marker is in the git directory, which the agent cannot write.
    if ! hook_fix_marker="$(git rev-parse --path-format=absolute --git-path manage-git-branches-hook-fix-marker)" \
      || ! : > "${hook_fix_marker}"; then
      echo "${SCRIPT_NAME}: cannot create a file in the git directory of $(pwd)" >&2
      return 1
    fi
    linked_files_snapshot "${hook_fix_marker}.linked"
    echo "${SCRIPT_NAME}: asking ${hook_fix_with} to fix what the ${hook_fix_hook} hook rejected in $(pwd) (attempt ${hook_fix_attempt} of ${hook_fix_attempts})" >&2
    run_agent "${hook_fix_with}" "${hook_fix_prompt}"
    hook_fix_agent_status=$?
    if [ "${hook_fix_agent_status}" -eq 2 ]; then
      if [ -n "${hook_fix_todo_snapshot}" ]; then
        rm -f -- "${hook_fix_todo_snapshot}"
      fi
      return 2
    fi
    hook_fix_todo_ok=1
    agent_todo_grew=0
    if [ -n "${hook_fix_todo_snapshot}" ]; then
      if ! agent_todo_appended "${hook_fix_todo_snapshot}"; then
        hook_fix_todo_ok=0
      fi
      rm -f -- "${hook_fix_todo_snapshot}"
    fi
    if [ "${agent_todo_grew}" -eq 1 ]; then
      review_notice "entries were appended to ${agent_todo_file} while ${hook_fix_with} ran, by another program or by ${hook_fix_with}; review them"
    fi
    if [ "${hook_fix_agent_status}" -ne 0 ]; then
      if [ "${hook_fix_agent_status}" -eq 3 ] && [ "${hook_fix_attempt}" -eq 1 ]; then
        return 3
      fi
      return 1
    fi
    if [ "$(git rev-parse --verify HEAD)" != "${hook_fix_head}" ] \
      || [ "$(git rev-parse --verify --quiet MERGE_HEAD)" != "${hook_fix_merge_head}" ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with} changed HEAD or MERGE_HEAD in $(pwd)" >&2
      return 1
    fi
    if [ "$(git write-tree 2> /dev/null)" != "${hook_fix_index}" ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with} changed the index in $(pwd)" >&2
      return 1
    fi
    if [ "${hook_fix_todo_ok}" -eq 0 ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with}, or another program, changed ${agent_todo_file} in $(pwd) other than by appending entries" >&2
      return 1
    fi
    if ! hook_fix_now_untracked="$(hook_fix_files untracked_files)" \
      || [ "${hook_fix_now_untracked}" != "${hook_fix_untracked}" ] \
      || ! hook_fix_now_ignored="$(hook_fix_files ignored_each_file)" \
      || [ "${hook_fix_now_ignored}" != "${hook_fix_ignored}" ]; then
      rm -f -- "${hook_fix_marker}" "${hook_fix_marker}.linked"
      echo "${SCRIPT_NAME}: ${hook_fix_with} created or deleted a file in $(pwd)" >&2
      return 1
    fi
    if ! hook_fix_touched="$(hook_fix_untracked_changes "${hook_fix_marker}")"; then
      rm -f -- "${hook_fix_marker}" "${hook_fix_marker}.linked"
      echo "${SCRIPT_NAME}: cannot find the files that ${hook_fix_with} changed in $(pwd)" >&2
      return 1
    fi
    rm -f -- "${hook_fix_marker}" "${hook_fix_marker}.linked"
    if [ -n "${hook_fix_touched}" ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with} changed files that git does not track in $(pwd):" \
        "$(printf '%s\n' "${hook_fix_touched}" | paste -s -d ' ' -)" >&2
      return 1
    fi
    hook_fix_changed="$(hook_fix_changes)"
    if [ -z "${hook_fix_changed}" ]; then
      echo "${SCRIPT_NAME}: ${hook_fix_with} did not fix what the ${hook_fix_hook} hook rejected in $(pwd); it changed nothing" >&2
      return 1
    fi
    if ! hook_fix_refusal="$(printf '%s\n' "${hook_fix_output_text}" \
      | hook_fix_refusals "${hook_fix_changed}" "${hook_fix_hooks_dir}")"; then
      printf '%s\n' "${hook_fix_refusal}" | sed -e "s/^/${SCRIPT_NAME}: ${hook_fix_with} /" >&2
      return 1
    fi
    if ! git add -u || ! hook_fix_index="$(git write-tree)"; then
      echo "${SCRIPT_NAME}: cannot stage the changes of ${hook_fix_with} in $(pwd)" >&2
      return 1
    fi
  done
  if [ "${hook_fix_attempt}" -gt 0 ]; then
    review_notice "${hook_fix_with} fixed what the ${hook_fix_hook} hook rejected, in commit $(git rev-parse --short HEAD); review it"
  fi
  return 0
}

## Usage: hook_fix_files COMMAND
## Prints the output of COMMAND, `untracked_files` or `ignored_each_file`,
## without the lines that name AGENTS-TODO.md, to which the agent or another
## program can append entries, or a file in ${fix_log_dir}, which is not part
## of a fix (see `without_fix_log_dir`).  Returns the exit status of COMMAND.
hook_fix_files() {
  hook_fix_listed="$("$1")" || return
  printf '%s\n' "${hook_fix_listed}" | grep -F -x -v -e "${agent_todo_file}" | without_fix_log_dir
  return 0
}

## Usage: ignored_each_file
## Prints, one per line, each file of the working tree that git ignores,
## including each file in a directory that git ignores entirely, which
## `ignored_files` prints as a single line.  `print_nul_lines` turns each
## newline within a pathname into the byte 001.  Returns the exit status of
## `git ls-files`.
ignored_each_file() {
  print_nul_lines git ls-files -z --others --ignored --exclude-standard
}

## Usage: hook_fix_untracked_changes MARKER
## Prints, one per line, each file of the working tree, other than a
## directory, that git does not track and whose status changed -- by a
## write, a rename, or a change of its permissions -- after the file MARKER
## was last modified, without the files that `unchanged_linked_files MARKER`
## prints, AGENTS-TODO.md, and the files in ${fix_log_dir}
## (see `hook_fix_files`).  So it finds a change that an AI agent made to an
## existing file that git ignores or does not track, which a hook might read
## or run; it also finds a change that another program made meanwhile.  The
## status-change time, unlike the modification time, cannot be set back.  It
## does not look in `.git`.  Returns 1 if it cannot search the working tree.
hook_fix_untracked_changes() {
  hfuc_found="$(print_nul_lines find . -path ./.git -prune -o ! -type d -cnewer "$1" -print0)" || return 1
  if [ -z "${hfuc_found}" ]; then
    return 0
  fi
  hfuc_tracked="$(print_nul_lines git ls-files -z)" || return 1
  hfuc_unchanged="$(unchanged_linked_files "$1" | sed -e 's/^\.\///')"
  # A line that is a control-A character ends the files to omit; no
  # pathname is such a line, as `print_nul_lines` prints it.
  printf '%s\n' "${hfuc_tracked}" "${hfuc_unchanged}" "$(printf '\001')" "${hfuc_found}" \
    | awk '
      $0 == "\001" { found = 1; next }
      !found { omit[$0] = 1; next }
      { sub(/^\.\//, "") }
      !($0 in omit)' \
    | grep -F -x -v -e "${agent_todo_file}" | without_fix_log_dir
}

## Usage: hook_link_targets
## Prints, one per line, the pathname relative to the top level of the
## working tree of each file in the working tree to which a hook is a
## symbolic link, and of each link in the working tree that leads to it.  Git
## runs the file that a link leads to, so an agent's change to that file is a
## change to the hook.  The current directory must be the top level of the
## working tree.
hook_link_targets() {
  hlt_hooks="$(git rev-parse --path-format=absolute --git-path hooks)" || return 0
  if [ ! -d "${hlt_hooks}" ]; then
    return 0
  fi
  hlt_top="$(pwd -P)"
  for hlt_hook in "${hlt_hooks}"/*; do
    link_pathnames "${hlt_hook}" | while IFS= read -r hlt_path; do
      case "${hlt_path}" in
        "${hlt_top}/"*) printf '%s\n' "${hlt_path#"${hlt_top}"/}" ;;
      esac
    done
  done
}

## Usage: hook_output_names PATHNAME
## Returns 0 if standard input, the output of the hooks, names PATHNAME, a
## pathname relative to the top level of the working tree, and 1 otherwise.
## The output names it if it contains PATHNAME as a complete pathname, not
## part of a longer one, so that "docs/lint.txt" does not name "lint.txt".
## PATHNAME can be preceded by "./" or by the absolute pathname of the top
## level and "/", and followed by a suffix such as ":41:81", as in
## "docs/lint.txt:41:81", or by a period that ends a sentence.  The
## characters that delimit a pathname are white space, quotation marks,
## brackets, and the characters of ":;,=|".
hook_output_names() {
  HOOK_OUTPUT_NAME="$1" HOOK_OUTPUT_TOP="$(pwd)" HOOK_OUTPUT_TOP_P="$(pwd -P)" awk '
    function delimiter(c) {
      return c == "" || index(" \t\r\"\047`(){}[]<>:;,=|", c) > 0
    }
    BEGIN {
      name = ENVIRON["HOOK_OUTPUT_NAME"]
      if (name == "") {
        exit
      }
      prefix[1] = ""
      prefix[2] = "./"
      prefix[3] = ENVIRON["HOOK_OUTPUT_TOP"] "/"
      prefix[4] = ENVIRON["HOOK_OUTPUT_TOP_P"] "/"
    }
    {
      # Each occurrence of name, at position p of the line.
      p = 0
      while ((i = index(substr($0, p + 1), name)) > 0) {
        p += i
        after = substr($0, p + length(name), 1)
        if (after == ".") {
          after = substr($0, p + length(name) + 1, 1)
          if (after != "" && after != " " && after != "\t") {
            continue
          }
        } else if (!delimiter(after)) {
          continue
        }
        for (k = 1; k <= 4; k++) {
          start = p - length(prefix[k])
          if (start >= 1 && substr($0, start, length(prefix[k])) == prefix[k] \
            && (start == 1 || delimiter(substr($0, start - 1, 1)))) {
            named = 1
            exit
          }
        }
      }
    }
    END { exit !named }'
}

## Usage: hook_output_names_tracked
## Returns 0 if standard input, the output of the hooks, names a file that
## git tracks, as `hook_output_names` decides, and 1 otherwise, or if it
## cannot list the tracked files.  It considers only a pathname that
## contains no delimiter of `hook_output_names`, such as
## "docs/CHANGELOG.md" in "docs/CHANGELOG.md:41:81 error
## MD013/line-length".  The current directory must be the top level of the
## working tree.
hook_output_names_tracked() {
  hont_output="$(cat)"
  hont_tracked="$(print_nul_lines git ls-files -z)" || return 1
  # Each word of the output, without a prefix that `hook_output_names`
  # allows, that is a tracked pathname.  A line that is a control-A
  # character ends the tracked files, as in `hook_fix_untracked_changes`.
  hont_named="$(printf '%s\n' "${hont_tracked}" "$(printf '\001')" "${hont_output}" \
    | HOOK_OUTPUT_TOP="$(pwd)" HOOK_OUTPUT_TOP_P="$(pwd -P)" awk '
      BEGIN {
        delimiters = "[][ \t\r\"\047`(){}<>:;,=|]+"
        top = ENVIRON["HOOK_OUTPUT_TOP"] "/"
        top_p = ENVIRON["HOOK_OUTPUT_TOP_P"] "/"
      }
      $0 == "\001" { found = 1; next }
      !found { tracked[$0] = 1; next }
      {
        n = split($0, words, delimiters)
        for (i = 1; i <= n; i++) {
          w = words[i]
          if (index(w, top) == 1) {
            w = substr(w, length(top) + 1)
          } else if (index(w, top_p) == 1) {
            w = substr(w, length(top_p) + 1)
          } else if (index(w, "./") == 1) {
            w = substr(w, 3)
          }
          if (!(w in tracked)) {
            sub(/\.$/, "", w)
          }
          if (w in tracked) {
            print w
          }
        }
      }' | sort -u)"
  if [ -z "${hont_named}" ]; then
    return 1
  fi
  # `hook_output_names` decides, as for `hook_fix_refusals`, as when a
  # period follows a pathname.
  while IFS= read -r hont_name; do
    if printf '%s\n' "${hont_output}" | hook_output_names "${hont_name}"; then
      return 0
    fi
  done << EOF_NAMED
${hont_named}
EOF_NAMED
  return 1
}

## Usage: hook_fix_refusals CHANGES HOOKS
## Prints, one per line, the reasons to reject the changes CHANGES, as
## `hook_fix_changes` prints them, that an AI agent made to fix what a hook
## rejected, such as "changed sub/x.txt, which the output of the hooks does
## not name".  Standard input is the output of the hooks that the agent
## read, as the script saved it before the agent ran, so that the agent
## cannot change it.  HOOKS is the directory of hooks in the working tree, as
## `working_tree_hooks` prints it, or empty.  A change to a file to which a
## hook links (see `hook_link_targets`) is rejected too.  Returns 1 if it
## prints a reason, and 0 otherwise.
hook_fix_refusals() {
  hook_refusals_output="$(cat)"
  hook_refusals_targets="$(hook_link_targets)"
  printf '%s\n' "$1" | {
    hook_refusals_status=0
    while IFS= read -r hook_refusals_line; do
      hook_refusals_file="${hook_refusals_line#? }"
      hook_refusals_reason=''
      case "${hook_refusals_line}" in
        "M "*) ;;
        *) hook_refusals_reason="did more than modify ${hook_refusals_file}" ;;
      esac
      case "/${hook_refusals_file}" in
        */prek.toml | */.pre-commit-config.yaml | */.pre-commit-config.yml)
          hook_refusals_reason="changed ${hook_refusals_file}, which configures the hooks"
          ;;
      esac
      if [ "$2" = . ]; then
        hook_refusals_reason="changed ${hook_refusals_file}, in the directory of hooks"
      elif [ -n "$2" ]; then
        case "${hook_refusals_file}" in
          "$2"/*) hook_refusals_reason="changed ${hook_refusals_file}, a hook" ;;
        esac
      fi
      if [ -n "${hook_refusals_targets}" ] \
        && printf '%s\n' "${hook_refusals_targets}" | grep -F -x -q -e "${hook_refusals_file}"; then
        hook_refusals_reason="changed ${hook_refusals_file}, to which a hook links"
      fi
      if [ -z "${hook_refusals_reason}" ] \
        && ! printf '%s\n' "${hook_refusals_output}" | hook_output_names "${hook_refusals_file}"; then
        hook_refusals_reason="changed ${hook_refusals_file}, which the output of the hooks does not name"
      fi
      if [ -n "${hook_refusals_reason}" ]; then
        printf '%s\n' "${hook_refusals_reason}"
        hook_refusals_status=1
      fi
    done
    exit "${hook_refusals_status}"
  }
}

## The AI agent that the commands ask to resolve merge conflicts and to fix a
## failed build:  "claude", "codex", or empty for none.  `parse_llm_option`
## sets it.
llm_agent=claude
## The AI agent that "--llm" turns on.  `parse_llm_option` sets it.
llm_choice=claude
## The usage of the options that `parse_llm_option` recognizes.
# shellcheck disable=SC2034 # used by the commands that source this file
llm_options_usage='[--llm | --no-llm] [--claude | --codex]'

## Usage: parse_llm_option OPTION
## Returns 0, after setting ${llm_agent}, if OPTION chooses the AI agent:
## "--claude" and "--codex" choose it and turn it on, "--no-llm" turns it off,
## and "--llm" turns it on.  The agent that "--llm" turns on is the one that
## the last "--claude" or "--codex" chose, or Claude if neither was given.
## Returns 1 if OPTION is not one of those.
# shellcheck disable=SC2034 # llm_agent is used by the commands that source this file
parse_llm_option() {
  case "$1" in
    --llm) llm_agent="${llm_choice}" ;;
    --no-llm) llm_agent='' ;;
    --claude | --codex)
      llm_choice="${1#--}"
      llm_agent="${llm_choice}"
      ;;
    *) return 1 ;;
  esac
  return 0
}
