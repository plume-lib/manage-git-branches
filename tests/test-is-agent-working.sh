#!/bin/sh

# Tests `is-agent-working`:
#  * it reports an AI agent whose current directory is the top level of the
#    working tree, or a subdirectory of it, whichever directory of the
#    working tree it is given;
#  * it reports no agent that works in another working tree, even one nested
#    in the working tree, and none that is an ancestor of itself;
#  * it says that it cannot tell if the current directory of an agent cannot
#    be read;
#  * with --recent, it reports a session in another directory that recently
#    named the working tree in a tool call or made a tool call there, and no
#    other session;
#  * it rejects a directory that is not in a working tree, and bad usage.
#
# Usage:
#   tests/test-is-agent-working.sh
#
# The test creates its repositories under a temporary directory, which it
# removes when it exits.  A program named `claude` stands in for an AI agent
# (see `make_stand_in_agent` in common-test-functions.sh).  On a system where
# `ps` does not name it "claude", the tests of agents are skipped.

set -e

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
SCRIPT_NAME="$(basename -- "$0")"
REPO_DIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd -P)"

. "${SCRIPT_DIR}/lib-git-test-env.sh"
# shellcheck source=common-test-functions.sh
. "${SCRIPT_DIR}/common-test-functions.sh"

# The process ids of the stand-in agents that are running.
agent_pids=''
cleanup() {
  for pid in ${agent_pids}; do
    kill "${pid}" 2> /dev/null || true
  done
  rm -rf "${workdir}"
}

workdir="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")"
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM
# Resolve symbolic links, such as /tmp -> /private/tmp on macOS, so that the
# directories match the current directories that the system reports.
workdir="$(CDPATH='' cd -- "${workdir}" && pwd -P)"

fail() {
  echo "${SCRIPT_NAME}: FAILURE: $1" >&2
  exit 1
}

sanitize_git_env "${workdir}"

for repo in one two; do
  git init -q -b main "${workdir}/${repo}"
  git -C "${workdir}/${repo}" commit -q --allow-empty -m 'Initial commit'
done
mkdir "${workdir}/one/sub" "${workdir}/plain"
git -C "${workdir}/one" worktree add -q -b nested "${workdir}/one/nested"

mkdir "${workdir}/agent-bin" "${workdir}/runner-bin"
make_stand_in_agent "${workdir}/agent-bin"
# A stand-in for an agent that runs a command:  it runs its arguments.
cat > "${workdir}/runner-bin/claude" << 'AGENT_EOF'
#!/bin/sh
# Not the last command, so that the shell does not replace itself with "$@".
"$@"
exit "$?"
AGENT_EOF
chmod +x "${workdir}/runner-bin/claude"

## Usage: start_agent DIR
## Starts the stand-in agent in DIR (see `start_stand_in_agent`), and records
## its process id for `cleanup`.
start_agent() {
  start_stand_in_agent "$1" || return 1
  agent_pids="${agent_pids} ${agent_pid}"
}

## Usage: stop_agent
## Stops the stand-in agent that `start_agent` started last.
stop_agent() {
  stop_stand_in_agent
}

## Usage: check DESCRIPTION EXPECTED-STATUS EXPECTED-OUTPUT ARGUMENT...
## Runs `is-agent-working ARGUMENT...` and fails unless its exit status is
## EXPECTED-STATUS and its standard output is EXPECTED-OUTPUT.
check() {
  check_description="$1"
  check_status="$2"
  check_output="$3"
  shift 3
  set +e
  actual_output="$("${REPO_DIR}/is-agent-working" "$@" 2> "${workdir}/errors")"
  actual_status=$?
  set -e
  if [ "${actual_status}" -ne "${check_status}" ]; then
    fail "${check_description}: status ${actual_status}, not ${check_status}; output: ${actual_output}; errors: $(cat "${workdir}/errors")"
  fi
  if [ "${actual_output}" != "${check_output}" ]; then
    fail "${check_description}: output \"${actual_output}\", not \"${check_output}\""
  fi
}

check "no agent" 1 '' "${workdir}/one"
check "not a working tree" 3 '' "${workdir}/plain"
check "two arguments" 64 '' "${workdir}/one" "${workdir}/two"
check "not a directory" 64 '' "${workdir}/absent"
check "--recent without a number" 64 '' --recent
check "--recent with a directory as the number" 64 '' --recent "${workdir}/one"
check "--recent 0" 64 '' --recent 0 "${workdir}/one"

if ! start_agent "${workdir}/one"; then
  echo "${SCRIPT_NAME}: skipping the tests of agents, because ps does not name the stand-in agent claude"
  exit 0
fi
stop_agent

for agent_dir in one one/sub; do
  start_agent "${workdir}/${agent_dir}"
  for query_dir in one one/sub; do
    check "agent in ${agent_dir}, query ${query_dir}" 0 "${agent_pid} claude" "${workdir}/${query_dir}"
  done
  check "agent in ${agent_dir}, query two" 1 '' "${workdir}/two"
  check "agent in ${agent_dir}, query nested" 1 '' "${workdir}/one/nested"
  stop_agent
done

# The current directory is the default.
(
  cd "${workdir}/one"
  start_agent "${workdir}/one"
  check "agent in one, default directory one" 0 "${agent_pid} claude"
  stop_agent
)

start_agent "${workdir}/one/nested"
check "agent in nested, query one" 1 '' "${workdir}/one"
check "agent in nested, query nested" 0 "${agent_pid} claude" "${workdir}/one/nested"
stop_agent

# An agent that runs `is-agent-working` in its own directory is an ancestor
# of it, which it does not report.  `ps` names the script `claude` on Linux,
# but after its interpreter on some other systems, where the agent is no
# agent at all; either way, the status is 1.
check_ancestor_output="$(cd "${workdir}/one" && "${workdir}/runner-bin/claude" "${REPO_DIR}/is-agent-working" 2>&1)" \
  && fail "an agent that runs is-agent-working: status 0; output: ${check_ancestor_output}"
check_ancestor_status=$?
if [ "${check_ancestor_status}" -ne 1 ]; then
  fail "an agent that runs is-agent-working: status ${check_ancestor_status}, not 1; output: ${check_ancestor_output}"
fi

# An agent whose current directory cannot be read, here because a stand-in
# `find` omits it, as `find` omits a process that forbids reading its current
# directory, might be working anywhere.  The stand-in matters only where
# `find` reads /proc (see `processes_in` in merge-functions.sh).
if [ -n "$(find /proc/self/cwd -maxdepth 0 -printf '%l' 2> /dev/null)" ]; then
  mkdir "${workdir}/find-bin"
  cat > "${workdir}/find-bin/find" << FIND_EOF
#!/bin/sh
'$(command -v find)' "\$@" | grep -v "^/proc/\${UNREADABLE_CWD_PID} "
FIND_EOF
  chmod +x "${workdir}/find-bin/find"
  start_agent "${workdir}/two"
  saved_path="${PATH}"
  PATH="${workdir}/find-bin:${PATH}"
  UNREADABLE_CWD_PID="${agent_pid}"
  export UNREADABLE_CWD_PID
  check "agent whose current directory cannot be read" 2 '' "${workdir}/one"
  # An agent that is found takes precedence.
  unreadable_pid="${agent_pid}"
  start_agent "${workdir}/one"
  check "agent in one, and one whose current directory cannot be read" 0 "${agent_pid} claude" "${workdir}/one"
  PATH="${saved_path}"
  unset UNREADABLE_CWD_PID
  stop_agent
  agent_pid="${unreadable_pid}"
  stop_agent
fi

# The tests of --recent use a home directory that holds a stand-in session
# record and transcript.  A stand-in `ps` hides each agent that this test did
# not start, because no record in that home directory describes it.  It
# prints each line of the file ${EXTRA_PS_LINES} too.  If the file
# ${EXIT_AFTER_PS} exists, it stops the visible agent after printing it;
# `is-agent-working` runs `ps` before agents_naming_directory.py does, so
# the stand-in creates that file when it runs with ${EXIT_AFTER_PS} set.
mkdir -p "${workdir}/ps-bin" "${workdir}/home/.claude-x/sessions" \
  "${workdir}/home/.claude-x/projects/p/session-1/subagents"
cat > "${workdir}/ps-bin/ps" << PS_EOF
#!/bin/sh
'$(command -v ps)' "\$@" | awk -v keep="\${VISIBLE_AGENT_PID}" '!/(^|[ \/])(claude|codex)\$/ || \$1 == keep'
if [ -n "\${EXTRA_PS_LINES}" ]; then cat "\${EXTRA_PS_LINES}"; fi
if [ -n "\${EXIT_AFTER_PS}" ]; then
  if [ -e "\${EXIT_AFTER_PS}" ]; then kill "\${VISIBLE_AGENT_PID}" 2> /dev/null; fi
  : > "\${EXIT_AFTER_PS}"
fi
PS_EOF
chmod +x "${workdir}/ps-bin/ps"
transcript="${workdir}/home/.claude-x/projects/p/session-1.jsonl"
subagent_transcript="${workdir}/home/.claude-x/projects/p/session-1/subagents/agent-1.jsonl"
now="$(date -u '+%Y-%m-%dT%H:%M:%S.000Z')"

## Usage: tool_call TIME COMMAND [CWD]
## Prints a line of a transcript that records a tool call at TIME that runs
## COMMAND, which is the contents of a JSON string.
## With CWD, the session's shell is in that directory.
tool_call() {
  printf '{"cwd":"%s","timestamp":"%s","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"%s"}}]}}\n' "${3:-/}" "$1" "$2"
}

## Usage: session_record [FIELDS]
## Writes the session record of the agent that `start_agent` started last.
## FIELDS is more fields of the JSON object, starting with a comma.
session_record() {
  printf '{"pid":%s,"sessionId":"session-1"%s}\n' "${agent_pid}" "${1:-}" \
    > "${workdir}/home/.claude-x/sessions/${agent_pid}.json"
}

start_agent "${workdir}/two"
saved_path="${PATH}"
saved_home="${HOME}"
PATH="${workdir}/ps-bin:${PATH}"
HOME="${workdir}/home"
VISIBLE_AGENT_PID="${agent_pid}"
export HOME VISIBLE_AGENT_PID
unset CLAUDE_CONFIG_DIR

check "--recent, session without a record" 2 '' --recent 10 "${workdir}/one"
# A session has no transcript until its first prompt.  A session that never
# saves a transcript, such as `claude -p --no-session-persistence`, is busy.
session_record ',"status":"idle"'
check "--recent, session that waits for its first prompt" 1 '' --recent 10 "${workdir}/one"
session_record ',"status":"busy"'
check "--recent, busy session without a transcript" 2 '' --recent 10 "${workdir}/one"
session_record ',"status":"idle","promptedAt":1797914949006'
check "--recent, prompted session without a transcript" 2 '' --recent 10 "${workdir}/one"

tool_call "${now}" "touch ${workdir}/one/file" > "${transcript}"
check "tool call, without --recent" 1 '' "${workdir}/one"
check "--recent, tool call" 5 "${agent_pid} claude" --recent 10 "${workdir}/one"
check "--recent, tool call, query a subdirectory" 5 "${agent_pid} claude" --recent 10 "${workdir}/one/sub"
check "--recent, agent in the working tree" 0 "${agent_pid} claude" --recent 10 "${workdir}/two"

tool_call 2020-01-01T00:00:00.000Z "touch ${workdir}/one/file" > "${transcript}"
check "--recent, old tool call" 1 '' --recent 10 "${workdir}/one"

{
  tool_call "${now}" "ls ${workdir}/one-branch-x ${workdir}/one.old /elsewhere${workdir}/one"
  printf '{"timestamp":"%s","message":{"content":[{"type":"text","text":"%s and \\"tool_use\\""}]}}\n' "${now}" "${workdir}/one"
  printf '{"timestamp":"%s","message":{"content":[{"type":"tool_use","input":{"command":"%s' "${now}" "${workdir}/one"
} > "${transcript}"
check "--recent, similar names, text, and an incomplete line" 1 '' --recent 10 "${workdir}/one"

tool_call "${now}" "cd ${workdir}/one" > "${subagent_transcript}"
check "--recent, subagent's tool call" 5 "${agent_pid} claude" --recent 10 "${workdir}/one"
: > "${subagent_transcript}"

git init -q -b main "${workdir}/home/repo"
# shellcheck disable=SC2088 # The transcript holds the tilde itself.
tool_call "${now}" '~/repo/script' > "${transcript}"
check "--recent, name that starts with a tilde" 5 "${agent_pid} claude" --recent 10 "${workdir}/home/repo"

# In each of these commands, a shell or a program finds the working tree's
# name next to other characters.  The transcript holds "$HOME" itself.
git init -q -b main "${workdir}/home/my repo"
# shellcheck disable=SC2016
for command in "cd ${workdir}/home/my\\\\ repo" "cd '${workdir}/home/my repo'" \
  "cd ~/my\\\\ repo" 'cd \"$HOME\"/my\\ repo' 'cd \"${HOME}/my repo\"'; do
  tool_call "${now}" "${command}" > "${transcript}"
  check "--recent, name with a blank: ${command}" 5 "${agent_pid} claude" --recent 10 "${workdir}/home/my repo"
done
# shellcheck disable=SC2016
for command in 'cd \"$HOME\"/repo' 'cd \"${HOME}\"/repo' "git -C${workdir}/home/repo status" \
  "gcc -isystem${workdir}/home/repo/include x.c" 'gcc -I$HOME/repo x.c' \
  "curl file://${workdir}/home/repo/x"; do
  tool_call "${now}" "${command}" > "${transcript}"
  check "--recent, ${command}" 5 "${agent_pid} claude" --recent 10 "${workdir}/home/repo"
done
tool_call "${now}" "ls a-b${workdir}/one x/-C${workdir}/one" > "${transcript}"
check "--recent, longer names that contain the name" 1 '' --recent 10 "${workdir}/one"

# The working tree can be the home directory itself.
git init -q -b main "${workdir}/home"
# shellcheck disable=SC2016
for command in 'echo x >> ~/.bashrc' 'cd ~' 'cp x --target-directory=~/bin' \
  'ls $HOME' 'ls \"${HOME}\"/bin'; do
  tool_call "${now}" "${command}" > "${transcript}"
  check "--recent, home directory: ${command}" 5 "${agent_pid} claude" --recent 10 "${workdir}/home"
done
# shellcheck disable=SC2016
tool_call "${now}" '[[ $x =~ ^a ]]; git show HEAD~; ls ~other $HOMEPAGE' > "${transcript}"
check "--recent, text that resembles the home directory" 1 '' --recent 10 "${workdir}/home"
for command in 'ls ~+' 'ls ~+/x' 'ls ~+1' 'ls ~-' 'ls ~-/x' 'ls ~-1' 'ls ~1'; do
  tool_call "${now}" "${command}" > "${transcript}"
  check "--recent, directory stack: ${command}" 1 '' --recent 10 "${workdir}/home"
done

# A session that crashed leaves its record, and a later session with another
# configuration directory can have the same process id.  The search reads
# .claude, which holds the record of the crashed session, before .claude-x.
mkdir -p "${workdir}/home/.claude/sessions" "${workdir}/home/.claude/projects/p"
stale_record="${workdir}/home/.claude/sessions/${agent_pid}.json"
stale_transcript="${workdir}/home/.claude/projects/p/session-0.jsonl"
printf '{"pid":%s,"sessionId":"session-0","startedAt":1000}\n' "${agent_pid}" > "${stale_record}"
session_record ',"startedAt":2000'
tool_call "${now}" "touch ${workdir}/one/file" > "${transcript}"
check "--recent, crashed session without a transcript" 5 "${agent_pid} claude" --recent 10 "${workdir}/one"
tool_call "${now}" "touch ${workdir}/one/file" > "${stale_transcript}"
tool_call "${now}" 'ls' > "${transcript}"
check "--recent, crashed session's tool call" 1 '' --recent 10 "${workdir}/one"

# Where /proc exists, the start time of the process identifies its record.
if [ -r "/proc/${agent_pid}/stat" ]; then
  agent_start="$(sed 's/.*) //' "/proc/${agent_pid}/stat" | cut -d ' ' -f 20)"
  tool_call "${now}" "touch ${workdir}/one/file" > "${transcript}"
  session_record ",\"procStart\":\"${agent_start}\""
  printf '{"pid":' > "${stale_record}"
  check "--recent, crashed session's incomplete record" 5 "${agent_pid} claude" --recent 10 "${workdir}/one"
  # The running session has not written its record.
  session_record ',"procStart":"1"'
  mv "${stale_record}" "${workdir}/incomplete-record.json"
  check "--recent, only a crashed session's record" 2 '' --recent 10 "${workdir}/one"
  session_record
fi
mv "${workdir}/home/.claude" "${workdir}/old-config"

# A tool call can name a file by a pathname relative to the shell's directory.
for cwd in one one/sub; do
  tool_call "${now}" 'touch file' "${workdir}/${cwd}" > "${transcript}"
  check "--recent, tool call in ${cwd}" 5 "${agent_pid} claude" --recent 10 "${workdir}/one"
done
for cwd in one/nested one-branch-x two; do
  tool_call "${now}" 'touch file' "${workdir}/${cwd}" > "${transcript}"
  check "--recent, tool call in ${cwd}" 1 '' --recent 10 "${workdir}/one"
done
tool_call 2020-01-01T00:00:00.000Z 'touch file' "${workdir}/one" > "${transcript}"
check "--recent, old tool call in one" 1 '' --recent 10 "${workdir}/one"

# A process can have an empty name, or one that is not valid UTF-8.
printf '%s\n' "999999999 $(id -u) 1 S " > "${workdir}/extra-ps-lines"
printf '%s \377\n' "999999998 $(id -u) 1 S" >> "${workdir}/extra-ps-lines"
EXTRA_PS_LINES="${workdir}/extra-ps-lines"
export EXTRA_PS_LINES
check "--recent, processes with odd names" 1 '' --recent 10 "${workdir}/one"
unset EXTRA_PS_LINES

# A session that exits during the search is not working anywhere.
mv "${workdir}/home/.claude-x/sessions/${agent_pid}.json" "${workdir}/old-record.json"
EXIT_AFTER_PS="${workdir}/exit-after-ps"
export EXIT_AFTER_PS
check "--recent, session that exits during the search" 1 '' --recent 10 "${workdir}/one"
unset EXIT_AFTER_PS

PATH="${saved_path}"
HOME="${saved_home}"
stop_agent

echo "${SCRIPT_NAME}: all tests passed"
