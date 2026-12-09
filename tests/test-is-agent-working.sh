#!/bin/sh

# Tests `is-agent-working`:
#  * it reports an AI agent whose current directory is the top level of the
#    working tree, or a subdirectory of it, whichever directory of the
#    working tree it is given;
#  * it reports no agent that works in another working tree, even one nested
#    in the working tree, and none that is an ancestor of itself;
#  * it says that it cannot tell if the current directory of an agent cannot
#    be read;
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

echo "${SCRIPT_NAME}: all tests passed"
