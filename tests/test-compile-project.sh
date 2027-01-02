#!/bin/sh

# Tests for the `compile-project` script.
#
# Usage:
#   tests/test-compile-project.sh
#
# The exit status is 0 if all tests pass, 1 otherwise.

SCRIPT_NAME="$(basename -- "$0")"
SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
COMPILE_PROJECT="${SCRIPT_DIR}/../compile-project"

. "${SCRIPT_DIR}/lib-git-test-env.sh"

status=0

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  status=1
}

# Do not let the invoking environment change what the script under test does.
# These flag variables are passed to the build tool, so they could keep
# `compile-project` from writing the log lines that the tests look for.
# `CLEAN` is deliberately not unset:  the last test below checks that
# `compile-project` ignores it.
unset MAKE_FLAGS
unset GRADLE_ASSEMBLE_FLAGS
unset MVN_COMPILE_FLAGS
unset ERR_IF_NO_BUILDFILE
unset SLOW_TYPECHECKING_WAIT_SECONDS
unset PREK_QUIET
# A `make` that inherits these from a `make` that runs this test prints
# "Entering directory" lines, which the checks of the output below do not
# expect.
unset MAKELEVEL
unset MAKEFLAGS
unset MFLAGS

if ! tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/manage-git-branches-test.XXXXXX")" || [ -z "${tmpdir}" ]; then
  echo "${SCRIPT_NAME}: cannot create a temporary directory" >&2
  exit 1
fi
# The signal handlers re-raise the signal with the handler removed, so that
# the script dies of the signal rather than resuming where it was
# interrupted, and so that the caller sees that it was killed by a signal.
trap 'rm -rf "${tmpdir}"' EXIT
trap 'rm -rf "${tmpdir}"; trap - INT; kill -s INT "$$"' INT
trap 'rm -rf "${tmpdir}"; trap - TERM; kill -s TERM "$$"' TERM

sanitize_git_env "${tmpdir}"

# On macOS, $TMPDIR ends with "/", so the template above contains "//" and
# macOS `mktemp` echoes the duplicated "/" back.  `cd` collapses it, so a path
# built from ${tmpdir} would not match the paths that `compile-project` prints.
# Normalize the path the same way that `compile-project` does: with `pwd`, not
# `pwd -P`, so that symbolic links (such as /tmp or /var on macOS) are left
# alone here just as they are there.
if ! tmpdir="$(CDPATH='' cd -- "${tmpdir}" && pwd)" || [ -z "${tmpdir}" ]; then
  echo "$0: cannot determine the absolute temporary directory" >&2
  exit 1
fi

# Do not let a repository above ${tmpdir} (say, if TMPDIR is within a working
# tree) affect the top-level directory that `compile-project` discovers.
GIT_CEILING_DIRECTORIES="${tmpdir}"
export GIT_CEILING_DIRECTORIES

# Creates, in the given directory, a Makefile whose "all" target appends
# "built" to a file named "log" and whose "clean" target appends "cleaned"
# to that file and then exits with the status given as the second argument.
make_project() {
  mkdir -p "$1"
  {
    printf 'all:\n\t@echo built >> log\n'
    printf 'clean:\n\t@echo cleaned >> log\n\t@exit %s\n' "$2"
  } > "$1/Makefile"
}

# Without --clean, the project is compiled but not cleaned.
noclean="${tmpdir}/noclean"
make_project "${noclean}" 0
if ! "${COMPILE_PROJECT}" "${noclean}" > /dev/null; then
  fail "nonzero exit status in ${noclean}"
fi
if [ "$(cat "${noclean}/log")" != "built" ]; then
  fail "without --clean, expected only \"built\" but got: $(cat "${noclean}/log")"
fi

# With --clean, the project is cleaned and then compiled.
withclean="${tmpdir}/withclean"
make_project "${withclean}" 0
if ! "${COMPILE_PROJECT}" --clean "${withclean}" > /dev/null; then
  fail "nonzero exit status in ${withclean}"
fi
if [ "$(cat "${withclean}/log")" != "cleaned
built" ]; then
  fail "with --clean, expected \"cleaned\" then \"built\" but got: $(cat "${withclean}/log")"
fi

# CLEAN in the environment does not clean the project.
inherited="${tmpdir}/inherited"
make_project "${inherited}" 0
if ! CLEAN=anything "${COMPILE_PROJECT}" "${inherited}" > /dev/null; then
  fail "nonzero exit status in ${inherited}"
fi
if [ "$(cat "${inherited}/log")" != "built" ]; then
  fail "with CLEAN in the environment, expected only \"built\" but got: $(cat "${inherited}/log")"
fi

# Checks that `compile-project <directory>` exits with status 1 and complains
# on stderr that <directory> is not a directory.
expect_not_a_directory() {
  expect_stderr="$("${COMPILE_PROJECT}" "$1" 2>&1 > /dev/null)"
  expect_status=$?
  if [ "${expect_status}" != 1 ]; then
    fail "exit status ${expect_status}, not 1, for $1"
  fi
  case "${expect_stderr}" in
    *"not a directory: $1"*) ;;
    *) fail "expected \"not a directory: $1\" on stderr, got: ${expect_stderr}" ;;
  esac
}

# A directory that does not exist is an error.
expect_not_a_directory "${tmpdir}/does-not-exist"

# A file that is not a directory is an error.
notadirectory="${tmpdir}/regular-file"
# Without this check, a failure to create the file would leave the test
# indistinguishable from the preceding one, which uses a nonexistent path.
if ! touch "${notadirectory}" || [ ! -f "${notadirectory}" ]; then
  fail "could not create the regular file ${notadirectory}"
fi
expect_not_a_directory "${notadirectory}"

# The error message reports the path as given, without expanding backslash
# sequences in it.
expect_not_a_directory "${tmpdir}/backslash\\tname"

# A directory that contains a buildfile is still compiled.
project="${tmpdir}/project"
mkdir -p "${project}"
printf 'all:\n\t@touch built.txt\n' > "${project}/Makefile"
if ! "${COMPILE_PROJECT}" "${project}" > /dev/null; then
  fail "nonzero exit status for directory ${project}"
fi
if [ ! -f "${project}/built.txt" ]; then
  fail "did not build the project in ${project}"
fi

# A directory within a repository compiles the top level of the repository.
repo="${tmpdir}/repo"
mkdir -p "${repo}/sub/dir"
printf 'all:\n\t@touch built.txt\n' > "${repo}/Makefile"
git -c init.defaultBranch=main init -q "${repo}"
if ! "${COMPILE_PROJECT}" "${repo}/sub/dir" > /dev/null; then
  fail "nonzero exit status for directory ${repo}/sub/dir"
fi
if [ ! -f "${repo}/built.txt" ]; then
  fail "did not build the top level of the repository ${repo}"
fi

# A directory that contains no buildfile is not an error.
nobuildfile="${tmpdir}/no-buildfile"
mkdir -p "${nobuildfile}"
if ! "${COMPILE_PROJECT}" "${nobuildfile}" > /dev/null; then
  fail "nonzero exit status for directory without a buildfile ${nobuildfile}"
fi

# When no buildfile is found, the reported directory is absolute, even if the
# argument was relative.
nobuildfile_stderr="$(cd -- "${tmpdir}" && ERR_IF_NO_BUILDFILE=1 "${COMPILE_PROJECT}" no-buildfile 2>&1 > /dev/null)"
case "${nobuildfile_stderr}" in
  *"did nothing in ${nobuildfile}"*) ;;
  *) fail "expected \"did nothing in ${nobuildfile}\" on stderr, got: ${nobuildfile_stderr}" ;;
esac

# $GIT_DIR and $GIT_WORK_TREE in the environment (as when running under a git
# hook, `git rebase --exec`, `git bisect run`, or `git submodule foreach`) do
# not redirect the build to the caller's repository.
gitdirrepo="${tmpdir}/gitdir-repo"
gitdirtarget="${tmpdir}/gitdir-target"
mkdir -p "${gitdirrepo}" "${gitdirtarget}"
printf 'all:\n\t@touch wrong.txt\n' > "${gitdirrepo}/Makefile"
printf 'all:\n\t@touch built.txt\n' > "${gitdirtarget}/Makefile"
git -c init.defaultBranch=main init -q "${gitdirrepo}"
if ! GIT_DIR="${gitdirrepo}/.git" GIT_WORK_TREE="${gitdirrepo}" \
  "${COMPILE_PROJECT}" "${gitdirtarget}" > /dev/null; then
  fail "nonzero exit status for directory ${gitdirtarget} with GIT_DIR set"
fi
if [ ! -f "${gitdirtarget}/built.txt" ]; then
  fail "did not build ${gitdirtarget} when GIT_DIR was set"
fi
if [ -f "${gitdirrepo}/wrong.txt" ]; then
  fail "built the repository named by GIT_DIR, not the given directory"
fi

# $CDPATH in the environment does not redirect the build to a same-named
# directory elsewhere.
cdpathdecoy="${tmpdir}/cdpath-decoy"
cdpathhere="${tmpdir}/cdpath-here"
mkdir -p "${cdpathdecoy}/proj" "${cdpathhere}/proj"
printf 'all:\n\t@touch wrong.txt\n' > "${cdpathdecoy}/proj/Makefile"
printf 'all:\n\t@touch built.txt\n' > "${cdpathhere}/proj/Makefile"
if ! (cd -- "${cdpathhere}" && CDPATH="${cdpathdecoy}" "${COMPILE_PROJECT}" proj > /dev/null); then
  fail "nonzero exit status for directory proj with CDPATH set"
fi
if [ ! -f "${cdpathhere}/proj/built.txt" ]; then
  fail "did not build ${cdpathhere}/proj when CDPATH was set"
fi
if [ -f "${cdpathdecoy}/proj/wrong.txt" ]; then
  fail "built the directory found through CDPATH, not the given directory"
fi

# A git failure other than "not a git repository" is an error; the directory is
# not treated as its own top level, which would build the wrong project.
badrepo="${tmpdir}/bad-repo"
mkdir -p "${badrepo}/sub"
printf 'all:\n\t@touch built.txt\n' > "${badrepo}/sub/Makefile"
git -c init.defaultBranch=main init -q "${badrepo}"
# Edit the file directly; `git config` would itself reject the repository.
if ! sed -i.bak 's/repositoryformatversion = 0/repositoryformatversion = 99/' "${badrepo}/.git/config"; then
  fail "could not make ${badrepo} unreadable"
fi
badrepo_stderr="$("${COMPILE_PROJECT}" "${badrepo}/sub" 2>&1 > /dev/null)"
badrepo_status=$?
if [ "${badrepo_status}" = 0 ]; then
  fail "zero exit status for the unreadable repository ${badrepo}"
fi
if [ -z "${badrepo_stderr}" ]; then
  fail "no diagnostic for the unreadable repository ${badrepo}"
fi
if [ -f "${badrepo}/sub/built.txt" ]; then
  fail "built ${badrepo}/sub although the top level could not be determined"
fi

# With --clean and a clean that succeeds, the project is cleaned and then compiled.
cleanok="${tmpdir}/clean-ok"
make_project "${cleanok}" 0
if ! "${COMPILE_PROJECT}" --clean "${cleanok}" > /dev/null; then
  fail "nonzero exit status in ${cleanok}"
fi
if [ "$(cat "${cleanok}/log")" != "cleaned
built" ]; then
  fail "with a successful clean, expected \"cleaned\" then \"built\" but got: $(cat "${cleanok}/log")"
fi

# With --clean and a clean that fails, the project is not compiled and the
# exit status is failure.
cleanfails="${tmpdir}/clean-fails"
make_project "${cleanfails}" 3
if "${COMPILE_PROJECT}" --clean "${cleanfails}" > /dev/null 2>&1; then
  fail "zero exit status despite a failing clean in ${cleanfails}"
fi
if [ "$(cat "${cleanfails}/log")" != "cleaned" ]; then
  fail "with a failing clean, expected only \"cleaned\" but got: $(cat "${cleanfails}/log")"
fi

# With --clean and a clean whose exit status is 222, the project is not compiled and
# the exit status is failure.  222 is the internal signal for "not a git repository",
# so a clean that exited with it must not be mistaken for that.
sentinel="${tmpdir}/sentinel"
mkdir -p "${sentinel}"
cat > "${sentinel}/gradlew" << 'EOF'
#!/bin/sh
dir="$(dirname -- "$0")"
for argument in "$@"; do
  if [ "${argument}" = clean ]; then
    echo cleaned >> "${dir}/log"
    exit 222
  fi
done
echo built >> "${dir}/log"
EOF
chmod +x "${sentinel}/gradlew"
"${COMPILE_PROJECT}" --clean "${sentinel}" > /dev/null 2>&1
sentinel_status=$?
if [ "${sentinel_status}" != 222 ]; then
  fail "expected exit status 222 from a clean that exited 222 in ${sentinel}, but got ${sentinel_status}"
fi
if [ "$(cat "${sentinel}/log")" != "cleaned" ]; then
  fail "with a clean that exited 222, expected only \"cleaned\" but got: $(cat "${sentinel}/log")"
fi

# A Gradle build that fails while a Gradle daemon runs a deleted Java
# executable is run again after that daemon is stopped.  The daemon is a copy
# of `sh` that is deleted after it starts.  The fake `gradlew` lists that
# daemon alone as idle in its `--status` output, so that the test stops no
# real daemon, and its build fails while the daemon runs.  Only systems with
# /proc can recognize such a daemon.
if [ -d /proc ]; then
  stale="${tmpdir}/stale"
  mkdir -p "${stale}"
  cp "$(command -v sh)" "${stale}/java"
  # The loop's "; :" keeps the shell from replacing itself with `sleep`.  The
  # daemon is started from a subshell that exits, so that it is not a child of
  # this shell, which would keep it as a zombie after it is stopped.
  stale_daemon="$(
    "${stale}/java" -c 'while :; do sleep 1; done; :' < /dev/null > /dev/null 2>&1 &
    echo "$!"
  )"
  # Wait until the shell has replaced its fork with ${stale}/java.
  stale_tries=0
  while [ "$(readlink "/proc/${stale_daemon}/exe" 2> /dev/null)" != "${stale}/java" ] \
    && [ "${stale_tries}" -lt 50 ]; do
    sleep 0.1
    stale_tries=$((stale_tries + 1))
  done
  rm -f "${stale}/java"
  cat > "${stale}/gradlew" << EOF
#!/bin/sh
case " \$* " in
  *" --status "*)
    echo "   PID STATUS   INFO"
    echo "${stale_daemon} IDLE     0.0"
    exit 0
    ;;
esac
if kill -0 ${stale_daemon} 2> /dev/null; then
  echo "error=0, Failed to exec spawn helper: pid: 1, exit value: 1" >&2
  exit 1
fi
echo built >> "${stale}/log"
EOF
  chmod +x "${stale}/gradlew"
  stale_output="$("${COMPILE_PROJECT}" "${stale}" 2>&1)"
  stale_status=$?
  if [ "${stale_status}" != 0 ]; then
    fail "a build that failed because of a stale Gradle daemon was not run again: ${stale_output}"
  fi
  if [ "$(cat "${stale}/log" 2> /dev/null)" != "built" ]; then
    fail "with a stale Gradle daemon, expected \"built\" but got: $(cat "${stale}/log" 2> /dev/null)"
  fi
  case "${stale_output}" in
    *"stopping Gradle daemons whose Java executable was deleted"*"(process ids "*"${stale_daemon}"*) ;;
    *) fail "no notice about stopping the stale Gradle daemon ${stale_daemon}: ${stale_output}" ;;
  esac
  if kill -0 "${stale_daemon}" 2> /dev/null; then
    fail "the stale Gradle daemon ${stale_daemon} is still running"
    kill "${stale_daemon}" 2> /dev/null
  fi

  # A Gradle build that fails with no stale daemon is not run again.
  cat > "${stale}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${stale}/attempts"
exit 1
EOF
  if "${COMPILE_PROJECT}" "${stale}" > /dev/null 2>&1; then
    fail "zero exit status from a failing Gradle build in ${stale}"
  fi
  if [ "$(cat "${stale}/attempts")" != "attempt" ]; then
    fail "a failing Gradle build without a stale daemon was run more than once: $(cat "${stale}/attempts")"
  fi
fi

# Gradle and Maven compile the tests too.  The fake Gradle prints the init script
# that it is given, which makes `assemble` depend on `testClasses`.
compiletests="${tmpdir}/compiletests"
mkdir -p "${compiletests}/gradle" "${compiletests}/maven"
cat > "${compiletests}/gradle/gradlew" << 'EOF'
#!/bin/sh
echo "arguments: $*"
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--init-script" ]; then cat "$2"; fi
  shift
done
exit 1
EOF
printf '#!/bin/sh\necho "arguments: $*"\nexit 1\n' > "${compiletests}/maven/mvnw"
chmod +x "${compiletests}/gradle/gradlew" "${compiletests}/maven/mvnw"
compiletests_output="$("${COMPILE_PROJECT}" "${compiletests}/gradle" 2>&1)"
case "${compiletests_output}" in
  *"arguments: "*" assemble "*'dependsOn("testClasses")'*) ;;
  *) fail "Gradle was not told to compile the tests: ${compiletests_output}" ;;
esac
# The init script is found even when `compile-project` is run through a symbolic
# link in another directory, both by its pathname and by its name on the PATH.
# The link is relative and leads to a second link, which is absolute.
mkdir -p "${compiletests}/links/more"
ln -s "$(dirname -- "${SCRIPT_DIR}")/compile-project" "${compiletests}/links/compile-project"
ln -s ../compile-project "${compiletests}/links/more/compile-project"
for compiletests_command in "${compiletests}/links/more/compile-project" compile-project; do
  compiletests_output="$(PATH="${compiletests}/links/more:${PATH}" \
    "${compiletests_command}" "${compiletests}/gradle" 2>&1)"
  case "${compiletests_output}" in
    *"arguments: "*" assemble "*'dependsOn("testClasses")'*) ;;
    *) fail "${compiletests_command}, run through a symbolic link, did not find its init script: ${compiletests_output}" ;;
  esac
done
compiletests_output="$("${COMPILE_PROJECT}" "${compiletests}/maven" 2>&1)"
case "${compiletests_output}" in
  *"arguments: -q test-compile"*) ;;
  *) fail "Maven was not told to compile the tests: ${compiletests_output}" ;;
esac

# A Gradle build that fails because a process of Gradle's was killed is run
# once more.  The fake `gradlew` fails so on its first run only.
killed="${tmpdir}/killed"
mkdir -p "${killed}"
cat > "${killed}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${killed}/attempts"
if [ "\$(grep -c . "${killed}/attempts")" -eq 1 ]; then
  echo "   > Process 'Gradle Worker Daemon 5' finished with non-zero exit value 143 (this value may indicate that the process was terminated with the SIGTERM signal)" >&2
  exit 1
fi
EOF
chmod +x "${killed}/gradlew"
killed_output="$("${COMPILE_PROJECT}" "${killed}" 2>&1)"
killed_status=$?
if [ "${killed_status}" != 0 ]; then
  fail "a Gradle build whose worker was killed was not run again: ${killed_output}"
fi
if [ "$(grep -c . "${killed}/attempts")" -ne 2 ]; then
  fail "a Gradle build whose worker was killed once was not run exactly twice: $(cat "${killed}/attempts")"
fi
case "${killed_output}" in
  *"a Gradle process was killed"*"building again"*) ;;
  *) fail "no notice about building again after a Gradle process was killed: ${killed_output}" ;;
esac

# The output of a Gradle build omits the line that Gradle's file-system
# watching prints for a directory that the source tree reaches twice, but
# keeps Gradle's other lines, including in a second run after a Gradle
# process was killed.
noise="${tmpdir}/noise"
mkdir -p "${noise}"
cat > "${noise}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${noise}/attempts"
echo "Caught exception: Already watching path: ${noise}/src/lib" >&2
echo "a real warning" >&2
if [ "\$(grep -c . "${noise}/attempts")" -eq 1 ]; then
  echo "Gradle build daemon disappeared unexpectedly (it may have been killed or may have crashed)" >&2
  exit 1
fi
EOF
chmod +x "${noise}/gradlew"
if ! noise_output="$("${COMPILE_PROJECT}" "${noise}" 2>&1)"; then
  fail "a Gradle build that prints file-watching noise failed: ${noise_output}"
fi
case "${noise_output}" in
  *"Already watching path"*) fail "the file-watching noise was not omitted: ${noise_output}" ;;
esac
if [ "$(printf '%s\n' "${noise_output}" | grep -c -x 'a real warning')" -ne 2 ]; then
  fail "Gradle's other lines of standard error were not kept in both runs: ${noise_output}"
fi

# A Gradle build whose daemon disappears every time is run only twice.
rm -f "${killed}/attempts"
cat > "${killed}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${killed}/attempts"
echo "Gradle build daemon disappeared unexpectedly (it may have been killed or may have crashed)" >&2
exit 1
EOF
if "${COMPILE_PROJECT}" "${killed}" > /dev/null 2>&1; then
  fail "zero exit status from a Gradle build whose daemon always disappears"
fi
if [ "$(grep -c . "${killed}/attempts")" -ne 2 ]; then
  fail "a Gradle build whose daemon always disappears was not run exactly twice: $(cat "${killed}/attempts")"
fi

# A Gradle build that fails only because of `slow.typechecking` warnings is run
# once more, after the load average drops.  The fake `uptime` reports a high
# load average only the first time.
slow="${tmpdir}/slow"
mkdir -p "${slow}/bin"
# Writes ${slow}/gradlew, which fails on its first ${1} runs.  Its output
# explains the failure by the lines ${2}.
make_slow_gradlew() {
  rm -f "${slow}/attempts" "${slow}/uptimes"
  cat > "${slow}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${slow}/attempts"
if [ "\$(grep -c . "${slow}/attempts")" -le $1 ]; then
  cat >&2 << 'EOF2'
/p/Mock.java:28: warning: no comment
error: warnings found and -Werror specified

FAILURE: Build failed with an exception.

* What went wrong:
Execution failed for task ':compileJava'.
> Compilation failed; see the compiler output below.
$2
  1 error

* Try:
> Run with --scan to get full insights from a Build Scan.
EOF2
  exit 1
fi
EOF
  chmod +x "${slow}/gradlew"
}
cat > "${slow}/bin/uptime" << EOF
#!/bin/sh
echo call >> "${slow}/uptimes"
if [ "\$(grep -c . "${slow}/uptimes")" -eq 1 ]; then
  echo " 08:21:12 up 2 days, 14:54,  2 users,  load average: 99999.73, 106.70, 139.89"
else
  echo "8:21  up 2 days, 14:54, 2 users, load averages: 0.73 1.70 2.89"
fi
EOF
chmod +x "${slow}/bin/uptime"
slow_warning='  /p/Foo.java:63: warning: [value:slow.typechecking] typechecking took 53 seconds; consider making inferred type variables explicit
  public class Foo {
         ^'
for slow_lines in "${slow_warning}" \
  '  /p/Foo.java:63: warning: [slow.typechecking] typechecking took 53 seconds' \
  '  /p/Foo.java:63: warning: [[nullness, allcheckers]:slow.typechecking] typechecking took 53 seconds'; do
  make_slow_gradlew 1 "${slow_lines}"
  if ! slow_output="$(PATH="${slow}/bin:${PATH}" SLOW_TYPECHECKING_WAIT_SECONDS=1 \
    "${COMPILE_PROJECT}" "${slow}" 2>&1)"; then
    fail "a Gradle build that failed because of slow type-checking was not run again: ${slow_output}"
  fi
  if [ "$(grep -c . "${slow}/attempts")" -ne 2 ]; then
    fail "a Gradle build that failed because of slow type-checking was not run exactly twice: ${slow_output}"
  fi
  case "${slow_output}" in
    *"type-checking was slow"*) ;;
    *) fail "no notice about slow type-checking: ${slow_output}" ;;
  esac
done

# If type-checking is slow every time, then the build is run only twice.
make_slow_gradlew 9 "${slow_warning}"
if PATH="${slow}/bin:${PATH}" SLOW_TYPECHECKING_WAIT_SECONDS=1 \
  "${COMPILE_PROJECT}" "${slow}" > /dev/null 2>&1; then
  fail "zero exit status from a Gradle build whose type-checking is always slow"
fi
if [ "$(grep -c . "${slow}/attempts")" -ne 2 ]; then
  fail "a Gradle build whose type-checking is always slow was not run exactly twice"
fi

# A Gradle build that fails because of another diagnostic too is not run again.
for slow_other in '  /p/Foo.java:70: error: cannot find symbol' \
  '  /p/Foo.java:70: warning: [unchecked] unchecked cast' \
  '  warning: [options] source value 8 is obsolete' \
  "  /p/x.jar(/a/B.class): warning: Cannot find annotation method 'when()' in type 'Nonnull'"; do
  make_slow_gradlew 1 "${slow_warning}
${slow_other}"
  if PATH="${slow}/bin:${PATH}" "${COMPILE_PROJECT}" "${slow}" > /dev/null 2>&1; then
    fail "zero exit status from a Gradle build that failed because of: ${slow_other}"
  fi
  if [ "$(grep -c . "${slow}/attempts")" -ne 1 ]; then
    fail "a Gradle build was run again although it failed because of: ${slow_other}"
  fi
done

# If several tasks fail, the build is run again only if each of them failed
# only because of `slow.typechecking` warnings.  The fake `gradlew` prints $1
# as the explanation of the second failure.
make_slow_gradlew_two_failures() {
  rm -f "${slow}/attempts" "${slow}/uptimes"
  cat > "${slow}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${slow}/attempts"
if [ "\$(grep -c . "${slow}/attempts")" -eq 1 ]; then
  cat >&2 << 'EOF2'
FAILURE: Build completed with 2 failures.

1: Task failed with an exception.
-----------
* What went wrong:
Execution failed for task ':a:compileJava'.
> Compilation failed; see the compiler output below.
${slow_warning}
  error: warnings found and -Werror specified
  1 error
  1 warning

* Try:
> Run with --scan to get full insights from a Build Scan.
==============================================================================

2: Task failed with an exception.
-----------
* What went wrong:
$1

* Try:
> Run with --scan to get full insights from a Build Scan.
==============================================================================
EOF2
  exit 1
fi
EOF
  chmod +x "${slow}/gradlew"
}
make_slow_gradlew_two_failures "Execution failed for task ':b:compileJava'.
> Compilation failed; see the compiler output below.
${slow_warning}
  error: warnings found and -Werror specified
  1 error
  1 warning"
if ! slow_output="$(PATH="${slow}/bin:${PATH}" SLOW_TYPECHECKING_WAIT_SECONDS=1 \
  "${COMPILE_PROJECT}" "${slow}" 2>&1)"; then
  fail "a Gradle build, two of whose tasks failed because of slow type-checking, was not run again: ${slow_output}"
fi
make_slow_gradlew_two_failures "Execution failed for task ':b:test'.
> There were failing tests. See the report at: file:///p/index.html"
if PATH="${slow}/bin:${PATH}" SLOW_TYPECHECKING_WAIT_SECONDS=1 \
  "${COMPILE_PROJECT}" "${slow}" > /dev/null 2>&1; then
  fail "zero exit status from a Gradle build that failed because of slow type-checking and a failing test"
fi
if [ "$(grep -c . "${slow}/attempts")" -ne 1 ]; then
  fail "a Gradle build was run again although a test failed too"
fi

# While compile-project waits for the machine to become less busy, it has
# already said so on its standard error.  The fake `uptime` records what
# compile-project has printed when it asks for the load average the second
# time, which is after the first sleep.
mkdir -p "${slow}/bin-wait"
cat > "${slow}/bin-wait/uptime" << EOF
#!/bin/sh
echo call >> "${slow}/uptimes"
if [ "\$(grep -c . "${slow}/uptimes")" -eq 1 ]; then
  echo " 08:21:12 up 2 days, 14:54,  2 users,  load average: 99999.73, 106.70, 139.89"
else
  cp "${slow}/wait-output" "${slow}/wait-output-during"
  echo " 08:21:12 up 2 days, 14:54,  2 users,  load average: 0.73, 106.70, 139.89"
fi
EOF
# The fake `sleep` makes the wait end at once.
printf '#!/bin/sh\n' > "${slow}/bin-wait/sleep"
chmod +x "${slow}/bin-wait/uptime" "${slow}/bin-wait/sleep"
make_slow_gradlew 1 "${slow_warning}"
if ! PATH="${slow}/bin-wait:${PATH}" SLOW_TYPECHECKING_WAIT_SECONDS=60 \
  "${COMPILE_PROJECT}" "${slow}" > "${slow}/wait-output" 2>&1; then
  fail "a Gradle build that waited for a less busy machine failed: $(cat "${slow}/wait-output")"
fi
if ! grep -q 'waiting at most 60 seconds' "${slow}/wait-output-during"; then
  fail "compile-project did not say that it was waiting: $(cat "${slow}/wait-output-during")"
fi

# A Gradle build whose forked compiler, whose process name contains quotes,
# is killed is run once more.
rm -f "${killed}/attempts"
cat > "${killed}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${killed}/attempts"
if [ "\$(grep -c . "${killed}/attempts")" -eq 1 ]; then
  echo "   > Process 'command '/usr/bin/java'' finished with non-zero exit value 137" >&2
  exit 1
fi
EOF
if ! "${COMPILE_PROJECT}" "${killed}" > /dev/null 2>&1; then
  fail "a Gradle build whose forked compiler was killed was not run again"
fi
if [ "$(grep -c . "${killed}/attempts")" -ne 2 ]; then
  fail "a Gradle build whose forked compiler was killed once was not run exactly twice: $(cat "${killed}/attempts")"
fi

# A Gradle build in which a command that the build runs, not one of Gradle's
# own processes, exits with 143 is not run again:  the build might have
# stopped the command on purpose, as with a timeout.
rm -f "${killed}/attempts"
cat > "${killed}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${killed}/attempts"
echo "   > Process 'command 'timeout'' finished with non-zero exit value 143" >&2
exit 1
EOF
if "${COMPILE_PROJECT}" "${killed}" > /dev/null 2>&1; then
  fail "zero exit status from a failing Gradle build in ${killed}"
fi
if [ "$(cat "${killed}/attempts")" != "attempt" ]; then
  fail "a Gradle build whose own command exited with 143 was run more than once: $(cat "${killed}/attempts")"
fi

# A Gradle build that fails with an exit value other than 137 or 143 is not
# run again.
rm -f "${killed}/attempts"
cat > "${killed}/gradlew" << EOF
#!/bin/sh
echo attempt >> "${killed}/attempts"
echo "   > Process 'command 'javac'' finished with non-zero exit value 1" >&2
exit 1
EOF
if "${COMPILE_PROJECT}" "${killed}" > /dev/null 2>&1; then
  fail "zero exit status from a failing Gradle build in ${killed}"
fi
if [ "$(cat "${killed}/attempts")" != "attempt" ]; then
  fail "a Gradle build that failed with exit value 1 was run more than once: $(cat "${killed}/attempts")"
fi

# `compile-project` gets a temporary directory of its own, so that the checks
# below can tell whether it removes its temporary files.
quiet_tmp="${tmpdir}/quiet-tmp"
mkdir -p "${quiet_tmp}"

# Runs `compile-project` on directory $1, with its standard output in
# ${quiet_stdout}, its standard error in ${quiet_stderr}, and its exit status
# in ${quiet_status}.  Reports a failure if it leaves temporary files behind.
run_quiet() {
  quiet_stdout="$(TMPDIR="${quiet_tmp}" "${COMPILE_PROJECT}" "$1" 2> "${tmpdir}/quiet-stderr")"
  quiet_status=$?
  quiet_stderr="$(cat "${tmpdir}/quiet-stderr")"
  if [ -n "$(ls -A "${quiet_tmp}")" ]; then
    fail "temporary files left behind for $1: $(ls -A "${quiet_tmp}")"
  fi
}

# A successful build that writes only to standard output prints nothing.
quietok="${tmpdir}/quiet-ok"
mkdir -p "${quietok}"
printf 'all:\n\techo building\n' > "${quietok}/Makefile"
run_quiet "${quietok}"
if [ "${quiet_status}" != 0 ]; then
  fail "nonzero exit status ${quiet_status} in ${quietok}: ${quiet_stderr}"
fi
if [ -n "${quiet_stdout}${quiet_stderr}" ]; then
  fail "a successful build printed output in ${quietok}: ${quiet_stdout}${quiet_stderr}"
fi

# A successful build that writes to standard error prints, to standard error,
# where it ran and the build's standard output and standard error together, in
# order.  The build pauses between writes, because the order is exact only for
# writes that are separated in time.
quietstderr="${tmpdir}/quiet-stderr-project"
mkdir -p "${quietstderr}"
printf 'all:\n\t@echo out 1\n\t@sleep 0.3\n\t@echo err 1 >&2\n\t@sleep 0.3\n\t@echo out 2\n' \
  > "${quietstderr}/Makefile"
run_quiet "${quietstderr}"
if [ "${quiet_status}" != 0 ]; then
  fail "nonzero exit status ${quiet_status} in ${quietstderr}: ${quiet_stderr}"
fi
if [ -n "${quiet_stdout}" ]; then
  fail "expected no standard output in ${quietstderr}, got: ${quiet_stdout}"
fi
if [ "${quiet_stderr}" != "Running compile-project in ${quietstderr}
out 1
err 1
out 2" ]; then
  fail "expected the output in order on standard error in ${quietstderr}, got: ${quiet_stderr}"
fi

# A failing build that writes only to standard output prints its output, to
# standard error, and exits with the build's status.
quietfails="${tmpdir}/quiet-fails"
mkdir -p "${quietfails}"
printf 'all:\n\t@echo the reason\n\t@exit 3\n' > "${quietfails}/Makefile"
run_quiet "${quietfails}"
if [ "${quiet_status}" != 2 ]; then
  fail "expected exit status 2, the status of make, in ${quietfails}, got ${quiet_status}"
fi
if [ -n "${quiet_stdout}" ]; then
  fail "expected no standard output in ${quietfails}, got: ${quiet_stdout}"
fi
case "${quiet_stderr}" in
  "Running compile-project in ${quietfails}
the reason"*) ;;
  *) fail "expected the build's output on standard error in ${quietfails}, got: ${quiet_stderr}" ;;
esac

## Tests of --format.

# Usage: expect_format_log DIRECTORY EXPECTED DESCRIPTION
# Runs `compile-project --format DIRECTORY`, and reports a failure, about
# DESCRIPTION, if it fails or if the file DIRECTORY/log does not contain
# EXPECTED.  A missing log counts as an empty one.
expect_format_log() {
  if ! "${COMPILE_PROJECT}" --format "$1" > /dev/null 2>&1; then
    fail "--format: nonzero exit status for $3 in $1"
  fi
  format_log="$(cat "$1/log" 2> /dev/null)"
  if [ "${format_log}" != "$2" ]; then
    fail "--format: for $3, expected \"$2\" but got: ${format_log}"
  fi
}

# Usage: make_logging_command FILE
# Creates the executable FILE, which appends its arguments to the file "log" in
# its directory.
make_logging_command() {
  # shellcheck disable=SC2016 # The created command expands the variables.
  printf '#!/bin/sh\necho "$*" >> "$(dirname -- "$0")/log"\n' > "$1"
  chmod +x "$1"
}

# A Makefile with a rule for "reformat" runs that target rather than building.
fmtreformat="${tmpdir}/format-reformat"
mkdir -p "${fmtreformat}"
printf 'all:\n\t@echo built >> log\nformat:\n\t@echo format >> log\nreformat:\n\t@echo reformat >> log\n' \
  > "${fmtreformat}/Makefile"
expect_format_log "${fmtreformat}" reformat 'a Makefile with "reformat" and "format" rules'

# A Makefile with a rule for "format" but not "reformat" runs "format".
fmtformat="${tmpdir}/format-format"
mkdir -p "${fmtformat}"
printf 'all:\n\t@echo built >> log\nformat: all\n\t@echo format >> log\n' > "${fmtformat}/Makefile"
expect_format_log "${fmtformat}" 'built
format' 'a Makefile with a "format" rule'

# A rule with several targets, one of which is "format", runs "format".
fmtmulti="${tmpdir}/format-multi-target"
mkdir -p "${fmtmulti}"
printf 'all:\n\t@echo built >> log\nlint format check:\n\t@echo format >> log\n' > "${fmtmulti}/Makefile"
expect_format_log "${fmtmulti}" format 'a Makefile with a multi-target "format" rule'

# A double-colon rule for "format" runs "format".
fmtdouble="${tmpdir}/format-double-colon"
mkdir -p "${fmtdouble}"
printf 'all:\n\t@echo built >> log\nformat::\n\t@echo format >> log\n' > "${fmtdouble}/Makefile"
expect_format_log "${fmtdouble}" format 'a Makefile with a double-colon "format" rule'

# A Makefile without such a rule is neither reformatted nor built.  A variable
# named "format" or "reformat" is not a rule, whatever its assignment operator.
fmtnone="${tmpdir}/format-none"
mkdir -p "${fmtnone}"
printf 'format := x\nformat ::= x\nformat :::= x\nreformat=y\nall:\n\t@echo built >> log\n' > "${fmtnone}/Makefile"
expect_format_log "${fmtnone}" '' 'a Makefile without a formatting rule'

# A failing formatter makes the exit status failure.
fmtfails="${tmpdir}/format-fails"
mkdir -p "${fmtfails}"
printf 'reformat:\n\t@exit 3\n' > "${fmtfails}/Makefile"
if "${COMPILE_PROJECT}" --format "${fmtfails}" > /dev/null 2>&1; then
  fail "--format: zero exit status from a failing formatter in ${fmtfails}"
fi

# A Gradle project that mentions Spotless runs `spotlessApply`.
fmtgradle="${tmpdir}/format-gradle"
mkdir -p "${fmtgradle}"
make_logging_command "${fmtgradle}/gradlew"
printf 'plugins {\n  id("com.diffplug.spotless") version "8.0.0"\n}\n' > "${fmtgradle}/build.gradle"
expect_format_log "${fmtgradle}" "--project-dir ${fmtgradle} spotlessApply -q" \
  'a Gradle project that mentions Spotless in build.gradle'

# Spotless can be mentioned only in a convention plugin under buildSrc/.
fmtbuildsrc="${tmpdir}/format-buildsrc"
mkdir -p "${fmtbuildsrc}/buildSrc/src/main/groovy"
make_logging_command "${fmtbuildsrc}/gradlew"
printf 'plugins {\n  id("my-conventions")\n}\n' > "${fmtbuildsrc}/build.gradle"
printf 'apply plugin: "com.diffplug.spotless"\n' \
  > "${fmtbuildsrc}/buildSrc/src/main/groovy/my-conventions.gradle"
expect_format_log "${fmtbuildsrc}" "--project-dir ${fmtbuildsrc} spotlessApply -q" \
  'a Gradle project that mentions Spotless in buildSrc/'

# A plugin alias of a version catalog refers to Spotless.
fmtalias="${tmpdir}/format-alias"
mkdir -p "${fmtalias}/gradle"
make_logging_command "${fmtalias}/gradlew"
printf 'plugins {\n  alias(libs.plugins.spotless)\n}\n' > "${fmtalias}/build.gradle.kts"
expect_format_log "${fmtalias}" "--project-dir ${fmtalias} spotlessApply -q" \
  'a Gradle project that applies Spotless by a version-catalog alias'

# Spotless can be applied only in a subproject that is nested two levels deep.
fmtnested="${tmpdir}/format-nested"
mkdir -p "${fmtnested}/services/api"
make_logging_command "${fmtnested}/gradlew"
printf 'plugins {\n  id("java")\n}\n' > "${fmtnested}/build.gradle"
printf 'plugins {\n  id("com.diffplug.spotless")\n}\n' > "${fmtnested}/services/api/build.gradle.kts"
expect_format_log "${fmtnested}" "--project-dir ${fmtnested} spotlessApply -q" \
  'a Gradle project that applies Spotless in a nested subproject'

# A comment that mentions Spotless, even by its plugin id, or a version
# catalog that declares a plugin that no project applies, does not count.
fmtcomment="${tmpdir}/format-comment"
mkdir -p "${fmtcomment}/gradle"
make_logging_command "${fmtcomment}/gradlew"
printf '// TODO: adopt spotless\nplugins {\n  id("java")\n  // id("com.diffplug.spotless")\n}\n/*\n * alias(libs.plugins.spotless)\n */\n' \
  > "${fmtcomment}/build.gradle"
printf '[plugins]\nspotless = { id = "com.diffplug.spotless", version = "8.0.0" }\n' \
  > "${fmtcomment}/gradle/libs.versions.toml"
expect_format_log "${fmtcomment}" '' 'a Gradle project that only mentions Spotless'

# A Gradle project without a wrapper whose only buildfile is
# `build.gradle.kts` runs `gradle spotlessApply`.
fmtkts="${tmpdir}/format-kts"
mkdir -p "${fmtkts}/bin"
make_logging_command "${fmtkts}/bin/gradle"
printf 'plugins {\n  id("com.diffplug.spotless")\n}\n' > "${fmtkts}/build.gradle.kts"
if ! PATH="${fmtkts}/bin:${PATH}" "${COMPILE_PROJECT}" --format "${fmtkts}" > /dev/null 2>&1; then
  fail "--format: nonzero exit status for a wrapperless build.gradle.kts in ${fmtkts}"
elif [ "$(cat "${fmtkts}/bin/log" 2> /dev/null)" != "--project-dir ${fmtkts} spotlessApply -q" ]; then
  fail "--format: for a wrapperless build.gradle.kts, got: $(cat "${fmtkts}/bin/log" 2> /dev/null)"
fi

# A Gradle project that does not mention Spotless is neither reformatted nor
# built.
fmtgradlenone="${tmpdir}/format-gradle-none"
mkdir -p "${fmtgradlenone}"
make_logging_command "${fmtgradlenone}/gradlew"
printf 'plugins {\n  id("java")\n}\n' > "${fmtgradlenone}/build.gradle"
expect_format_log "${fmtgradlenone}" '' 'a Gradle project without Spotless'

# A Maven project that uses the Spotless plugin runs `spotless:apply`.
fmtmaven="${tmpdir}/format-maven"
mkdir -p "${fmtmaven}"
make_logging_command "${fmtmaven}/mvnw"
printf '<project><build><plugins><plugin><artifactId>spotless-maven-plugin</artifactId></plugin></plugins></build></project>\n' \
  > "${fmtmaven}/pom.xml"
expect_format_log "${fmtmaven}" '-q spotless:apply' 'a Maven project with Spotless'

# Usage: make_prek_project DIRECTORY HOOK...
# Creates DIRECTORY, a project that has a `prek.toml` and an executable
# DIRECTORY/bin/prek that stands in for prek.  `prek list` prints each HOOK,
# such as ".:shfmt", on its own line; it prints nothing if PREK_QUIET is set, and
# it fails if the file DIRECTORY/hooks does not exist.  `prek run` appends its
# arguments to DIRECTORY/log.  Its Nth run exits with the status on line N of the
# file DIRECTORY/statuses, or 0 if there is no such line.
make_prek_project() {
  make_prek_dir="$1"
  shift
  mkdir -p "${make_prek_dir}/bin"
  : > "${make_prek_dir}/prek.toml"
  : > "${make_prek_dir}/statuses"
  printf '%s\n' "$@" > "${make_prek_dir}/hooks"
  cat > "${make_prek_dir}/bin/prek" << 'END_OF_PREK'
#!/bin/sh
dir="$(dirname -- "$0")/.."
case " $* " in
  *" list "*)
    if [ -z "${PREK_QUIET:-}" ]; then
      cat "${dir}/hooks"
    fi
    ;;
  *" run "*)
    echo "$*" >> "${dir}/log"
    echo "prek ran"
    status="$(sed -n "$(($(wc -l < "${dir}/log")))p" "${dir}/statuses")"
    exit "${status:-0}"
    ;;
esac
END_OF_PREK
  chmod +x "${make_prek_dir}/bin/prek"
}

# Usage: expect_prek_log DIRECTORY EXPECTED DESCRIPTION
# Like `expect_format_log`, but with DIRECTORY/bin/prek as `prek`.
expect_prek_log() {
  saved_path="${PATH}"
  PATH="$1/bin:${PATH}"
  expect_format_log "$@"
  PATH="${saved_path}"
}

# A project without a buildfile runs the formatter hooks of prek, and no other
# hook, even one whose id contains the id of a formatter hook.
fmtprek="${tmpdir}/format-prek"
make_prek_project "${fmtprek}" .:ruff-check .:ruff-format .:shellcheck .:shfmt .:my-shfmt .:yamlfmt
expect_prek_log "${fmtprek}" 'run --all-files ruff-format
run --all-files shfmt
run --all-files yamlfmt' \
  'a project whose only formatters are hooks of prek'

# A hook of a nested project of prek counts, and each id is named once.
fmtpreknested="${tmpdir}/format-prek-nested"
make_prek_project "${fmtpreknested}" .:shfmt sub/dir:shfmt sub/dir:ruff-format
expect_prek_log "${fmtpreknested}" 'run --all-files ruff-format
run --all-files shfmt' \
  'a project with a nested project of prek'

# A formatter hook fails when it reformats a file, so a hook that fails and then
# succeeds is a success, and prints nothing.
fmtprekchanges="${tmpdir}/format-prek-changes"
make_prek_project "${fmtprekchanges}" .:shfmt
printf '1\n0\n' > "${fmtprekchanges}/statuses"
expect_prek_log "${fmtprekchanges}" 'run --all-files shfmt
run --all-files shfmt' 'a hook of prek that reformats a file'
printf '1\n0\n' > "${fmtprekchanges}/statuses"
: > "${fmtprekchanges}/log"
format_output="$(PATH="${fmtprekchanges}/bin:${PATH}" "${COMPILE_PROJECT}" --format "${fmtprekchanges}" 2>&1)"
if [ -n "${format_output}" ]; then
  fail "--format: for a hook of prek that reformats a file, expected no output but got: ${format_output}"
fi

# Each hook runs again if it fails, even if an earlier hook also failed.  With
# `fail_fast = true`, prek would not run the later hook in the same command.
fmtprekchangestwo="${tmpdir}/format-prek-changes-two"
make_prek_project "${fmtprekchangestwo}" .:ruff-format .:shfmt
printf '1\n0\n1\n0\n' > "${fmtprekchangestwo}/statuses"
expect_prek_log "${fmtprekchangestwo}" 'run --all-files ruff-format
run --all-files ruff-format
run --all-files shfmt
run --all-files shfmt' 'two hooks of prek that each reformat a file'

# If two hooks have the same id, then with `fail_fast = true` each of them can
# make one run fail.  That is a success, and prints nothing.
fmtpreksameid="${tmpdir}/format-prek-same-id"
make_prek_project "${fmtpreksameid}" .:shfmt sub/dir:shfmt
printf '1\n1\n0\n' > "${fmtpreksameid}/statuses"
format_output="$(PATH="${fmtpreksameid}/bin:${PATH}" "${COMPILE_PROJECT}" --format "${fmtpreksameid}" 2>&1)"
if [ "$(cat "${fmtpreksameid}/log")" != 'run --all-files shfmt
run --all-files shfmt
run --all-files shfmt' ]; then
  fail "--format: for two hooks of prek with the same id, unexpected runs: $(cat "${fmtpreksameid}/log")"
fi
if [ -n "${format_output}" ]; then
  fail "--format: for two hooks of prek with the same id, expected no output but got: ${format_output}"
fi

# Usage: expect_prek_notice DIRECTORY EXPECTED...
# Runs `compile-project --format DIRECTORY` with DIRECTORY/bin/prek as `prek`,
# and reports a failure if it fails or if its output lacks any EXPECTED.
expect_prek_notice() {
  notice_dir="$1"
  shift
  if ! format_output="$(PATH="${notice_dir}/bin:${PATH}" "${COMPILE_PROJECT}" --format "${notice_dir}" 2>&1)"; then
    fail "--format: nonzero exit status from a failure of prek in ${notice_dir}"
  fi
  for notice_expected in "$@"; do
    case "${format_output}" in
      *"${notice_expected}"*) ;;
      *) fail "--format: in ${notice_dir}, expected \"${notice_expected}\" in the output but got: ${format_output}" ;;
    esac
  done
}

# A hook that fails twice yields a notice and the hook's output, but not a
# failure, so that a caller keeps the changes of the formatters that succeeded.
# Later hooks still run.
fmtprekfails="${tmpdir}/format-prek-fails"
make_prek_project "${fmtprekfails}" .:ruff-format .:shfmt
printf '1\n1\n0\n' > "${fmtprekfails}/statuses"
expect_prek_notice "${fmtprekfails}" 'prek ran' 'the formatter hook ruff-format of prek failed'
if [ "$(tail -n 1 "${fmtprekfails}/log")" != 'run --all-files shfmt' ]; then
  fail "--format: a failing hook of prek kept a later hook from running"
fi

# A failure to list the hooks, as when prek cannot clone the repository of an
# unrelated hook, or outside a git repository, yields only a notice.
fmtpreklistfails="${tmpdir}/format-prek-list-fails"
make_prek_project "${fmtpreklistfails}" .:shfmt
rm "${fmtpreklistfails}/hooks"
expect_prek_notice "${fmtpreklistfails}" 'cannot list the hooks of prek'

# A hook that is interrupted does not run again, no later hook runs, and the exit
# status is that of the interrupted hook.  130 is prek's status after a SIGINT.
fmtprekinterrupted="${tmpdir}/format-prek-interrupted"
make_prek_project "${fmtprekinterrupted}" .:ruff-format .:shfmt
printf '130\n' > "${fmtprekinterrupted}/statuses"
PATH="${fmtprekinterrupted}/bin:${PATH}" "${COMPILE_PROJECT}" --format "${fmtprekinterrupted}" > /dev/null 2>&1
format_status=$?
if [ "${format_status}" -ne 130 ]; then
  fail "--format: expected exit status 130 from an interrupted hook of prek but got ${format_status}"
fi
if [ "$(cat "${fmtprekinterrupted}/log")" != 'run --all-files ruff-format' ]; then
  fail "--format: ran a hook of prek after an interruption: $(cat "${fmtprekinterrupted}/log")"
fi

# PREK_QUIET, which makes `prek list` print nothing, does not disable the hooks.
fmtprekquiet="${tmpdir}/format-prek-quiet"
make_prek_project "${fmtprekquiet}" .:shfmt
PREK_QUIET=1
export PREK_QUIET
expect_prek_log "${fmtprekquiet}" 'run --all-files shfmt' 'a hook of prek when PREK_QUIET is set'
unset PREK_QUIET

# A project whose configuration has no formatter hook runs no hook.
fmtpreknone="${tmpdir}/format-prek-none"
make_prek_project "${fmtpreknone}" .:ruff-check .:shellcheck
expect_prek_log "${fmtpreknone}" '' 'a project whose hooks of prek include no formatter'

# A project without a configuration file for prek runs no hook.
fmtprekunconfigured="${tmpdir}/format-prek-unconfigured"
make_prek_project "${fmtprekunconfigured}" .:shfmt
rm "${fmtprekunconfigured}/prek.toml"
expect_prek_log "${fmtprekunconfigured}" '' 'a project without a configuration file for prek'

# The formatter of the buildfile runs first, and then the hooks of prek, whose
# configuration can also be in `.pre-commit-config.yaml`.
fmtprekmake="${tmpdir}/format-prek-make"
make_prek_project "${fmtprekmake}" .:shfmt
mv "${fmtprekmake}/prek.toml" "${fmtprekmake}/.pre-commit-config.yaml"
printf 'reformat:\n\t@echo reformat >> log\n' > "${fmtprekmake}/Makefile"
expect_prek_log "${fmtprekmake}" 'reformat
run --all-files shfmt' 'a Makefile with a "reformat" rule and a hook of prek'

# Without --format, no hook runs.
fmtprekbuild="${tmpdir}/format-prek-build"
make_prek_project "${fmtprekbuild}" .:shfmt
PATH="${fmtprekbuild}/bin:${PATH}" "${COMPILE_PROJECT}" "${fmtprekbuild}" > /dev/null 2>&1
if [ -e "${fmtprekbuild}/log" ]; then
  fail "a build without --format ran a hook of prek"
fi

# --format and --clean cannot be combined.
if "${COMPILE_PROJECT}" --format --clean "${fmtreformat}" > /dev/null 2>&1; then
  fail "--format --clean: zero exit status"
fi

# Creates, in directory $1, a Makefile whose "all" target copies the file
# "stderr.txt", which holds the remaining arguments, one per line, to standard
# error, and then exits with status 0.
make_stderr_project() {
  make_stderr_dir="$1"
  shift
  mkdir -p "${make_stderr_dir}"
  printf 'all:\n\t@cat stderr.txt >&2\n' > "${make_stderr_dir}/Makefile"
  printf '%s\n' "$@" > "${make_stderr_dir}/stderr.txt"
}

# Prints, to standard output, warnings about missing documentation, as javadoc
# prints them.
missing_doc_warnings() {
  printf '%s\n' \
    '/p/src/Foo.java:42: warning: no @param for x' \
    '  void bar(int x) {' \
    '       ^' \
    '/p/src/Foo.java:50: warning: no comment' \
    '  private void baz() {' \
    '               ^' \
    '/p/src/Foo.java:60: warning: no @return' \
    '   * Returns the answer.' \
    '     ^'
}

# A build whose only output to standard error is warnings about missing
# documentation, and their count, prints nothing.
elideall="${tmpdir}/elide-all"
make_stderr_project "${elideall}" "$(missing_doc_warnings)" '3 warnings'
if ! elide_output="$("${COMPILE_PROJECT}" "${elideall}" 2>&1)"; then
  fail "elide-all: nonzero exit status: ${elide_output}"
elif [ -n "${elide_output}" ]; then
  fail "elide-all: expected no output, got: ${elide_output}"
fi

# Other warnings remain, with their source and caret lines, and their count
# says how many warnings were elided.
elidesome="${tmpdir}/elide-some"
make_stderr_project "${elidesome}" "$(missing_doc_warnings)" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' \
  '    ^' \
  '4 warnings'
elide_expected="$(printf '%s\n' \
  "Running compile-project in ${elidesome}" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' \
  '    ^' \
  '1 warning (and 3 about missing documentation, which are not shown)')"
if ! elide_output="$("${COMPILE_PROJECT}" "${elidesome}" 2>&1)"; then
  fail "elide-some: nonzero exit status: ${elide_output}"
elif [ "${elide_output}" != "${elide_expected}" ]; then
  fail "elide-some: expected:
${elide_expected}
but got:
${elide_output}"
fi

# With "-Werror", the warnings caused the failure, so none is elided.
elidewerror="${tmpdir}/elide-werror"
make_stderr_project "${elidewerror}" 'error: warnings found and -Werror specified' \
  "$(missing_doc_warnings)" '1 error' '3 warnings'
printf 'all:\n\t@cat stderr.txt >&2; exit 1\n' > "${elidewerror}/Makefile"
if elide_output="$("${COMPILE_PROJECT}" "${elidewerror}" 2>&1)"; then
  fail "elide-werror: zero exit status"
else
  case "${elide_output}" in
    *"$(cat "${elidewerror}/stderr.txt")"*) ;;
    *) fail "elide-werror: expected every warning, but got: ${elide_output}" ;;
  esac
fi

# Prints, to standard output, the lines that are its arguments, each prefixed
# by "[WARNING] ", as Maven prints javadoc's output.
maven_warnings() {
  printf '[WARNING] %s\n' "$@"
}

# Checks that compile-project, run on directory $2, exits with status 0 and
# prints the remaining arguments, one per line, after the line that says that
# compile-project is running.  $1 names the test; used for diagnostics.
expect_elided_output() {
  expect_name="$1"
  expect_dir="$2"
  shift 2
  expect_expected="$(printf '%s\n' "Running compile-project in ${expect_dir}" "$@")"
  if ! expect_output="$("${COMPILE_PROJECT}" "${expect_dir}" 2>&1)"; then
    fail "${expect_name}: nonzero exit status: ${expect_output}"
  elif [ "${expect_output}" != "${expect_expected}" ]; then
    fail "${expect_name}: expected:
${expect_expected}
but got:
${expect_output}"
  fi
}

# Maven prefixes each line with a log level and removes leading whitespace.
# Those warnings are elided, with their source and caret lines, and the count
# keeps its prefix.
elidemaven="${tmpdir}/elide-maven"
make_stderr_project "${elidemaven}" \
  "$(maven_warnings '/p/src/Foo.java:42: warning: no @param for x' \
    'void bar(int x) {' '^' \
    '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
    'old();' '^' '2 warnings')"
expect_elided_output elide-maven "${elidemaven}" \
  '[WARNING] /p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '[WARNING] old();' \
  '[WARNING] ^' \
  '[WARNING] 1 warning (and 1 about missing documentation, which are not shown)'

# A count of 100 warnings, at which javadoc stops by default, is not removed
# even if every warning that it counts was elided, because javadoc might have
# stopped before printing other warnings.
elidemax="${tmpdir}/elide-max"
make_stderr_project "${elidemax}" \
  "$(for _ in $(seq 100); do
    printf '%s\n' '/p/src/Foo.java:42: warning: no comment' '  void bar() {' '       ^'
  done)" '100 warnings'
expect_elided_output elide-max "${elidemax}" \
  '0 warnings (and 100 about missing documentation, which are not shown); other warnings might not be printed, because javadoc and javac stop at 100 unless given -Xmaxwarns'

# A count that is smaller than the number of warnings elided, as when two
# builds' output is interleaved, is removed if every warning since the last
# count was elided.
elidesmall="${tmpdir}/elide-small"
make_stderr_project "${elidesmall}" "$(missing_doc_warnings)" '2 warnings'
if ! elide_output="$("${COMPILE_PROJECT}" "${elidesmall}" 2>&1)"; then
  fail "elide-small: nonzero exit status: ${elide_output}"
elif [ -n "${elide_output}" ]; then
  fail "elide-small: expected no output, got: ${elide_output}"
fi

# Otherwise, such a count is left unchanged.
elidesmallkept="${tmpdir}/elide-small-kept"
make_stderr_project "${elidesmallkept}" "$(missing_doc_warnings)" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' '    ^' '2 warnings'
expect_elided_output elide-small-kept "${elidesmallkept}" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' '    ^' '2 warnings'

# After such a count, which of the remaining warnings were elided is unknown,
# so a later count that might count a warning that is not elided is left
# unchanged.  Here, three builds' output is interleaved:  the first build
# prints the deprecation warning and the last count.
elidesmallafter="${tmpdir}/elide-small-after"
make_stderr_project "${elidesmallafter}" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '/p/src/Bar.java:10: warning: no comment' \
  '1 warning' \
  '/p/src/Baz.java:20: warning: no comment' \
  '/p/src/Baz.java:30: warning: no comment' \
  '1 warning'
expect_elided_output elide-small-after "${elidesmallafter}" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '1 warning' '1 warning'

# When the output of builds that run in parallel, as Gradle's tasks do, is
# interleaved, the source line of a warning is found by its text, which is read
# from the file that the warning names.  Here, one build prints the warnings
# about A.java, and another prints those about B.java.
elideinter="${tmpdir}/elide-interleaved"
mkdir -p "${elideinter}/a" "${elideinter}/b"
printf '%s\n' 'class A {' '  public Constant copy() {' '    BOTTOM,' '}' > "${elideinter}/a/A.java"
printf '%s\n' 'class B {' '  public R visitPrimitive(' '    THEN,' '    old();' '}' > "${elideinter}/b/B.java"
make_stderr_project "${elideinter}" \
  "${elideinter}/a/A.java:2: warning: no comment" \
  "${elideinter}/b/B.java:2: warning: no comment" \
  '  public Constant copy() {' \
  '  public R visitPrimitive(' \
  '           ^' \
  '                  ^' \
  "${elideinter}/a/A.java:3: warning: no comment" \
  "${elideinter}/b/B.java:3: warning: no comment" \
  '    BOTTOM,' \
  '    THEN,' \
  '    ^' \
  '2 warnings' \
  '    ^' \
  '2 warnings'
if ! elide_output="$("${COMPILE_PROJECT}" "${elideinter}" 2>&1)"; then
  fail "elide-interleaved: nonzero exit status: ${elide_output}"
elif [ -n "${elide_output}" ]; then
  fail "elide-interleaved: expected no output, got: ${elide_output}"
fi

# A warning that is not elided keeps its source line and caret line when the
# output is interleaved.  Each count counts both elided warnings and other
# warnings, and which ones it counts is unknown, so the counts are unchanged.
elideinterkept="${tmpdir}/elide-interleaved-kept"
mkdir -p "${elideinterkept}"
cp -R "${elideinter}/a" "${elideinter}/b" "${elideinterkept}/"
make_stderr_project "${elideinterkept}" \
  "${elideinterkept}/a/A.java:2: warning: no comment" \
  "${elideinterkept}/b/B.java:4: warning: [deprecation] old() in B has been deprecated" \
  '  public Constant copy() {' \
  '    old();' \
  '           ^' \
  '    ^' \
  "${elideinterkept}/a/A.java:3: warning: no comment" \
  "${elideinterkept}/b/B.java:3: warning: no comment" \
  '    THEN,' \
  '    BOTTOM,' \
  '    ^' \
  '2 warnings' \
  '    ^' \
  '2 warnings'
expect_elided_output elide-interleaved-kept "${elideinterkept}" \
  "${elideinterkept}/b/B.java:4: warning: [deprecation] old() in B has been deprecated" \
  '    old();' \
  '    ^' \
  '2 warnings' \
  '2 warnings'

# Expects compile-project, run on directory $2, to succeed and to print
# nothing; $1 names the test, for diagnostics.
expect_no_output() {
  if ! expect_output="$("${COMPILE_PROJECT}" "$2" 2>&1)"; then
    fail "$1: nonzero exit status: ${expect_output}"
  elif [ -n "${expect_output}" ]; then
    fail "$1: expected no output, got: ${expect_output}"
  fi
}

# A warning of make names a file that is not a Java file, so no source line is
# expected for it, even though make then echoes a command that is the text of
# the line that the warning names.  So the caret line of an elided warning is
# not printed.  Make's warnings are not counted, so the count is removed.
elidemake="${tmpdir}/elide-make"
mkdir -p "${elidemake}"
printf 'all:\n\t@cat stderr.txt >&2\nall:\n\tcat err.txt >&2\n' > "${elidemake}/Makefile"
printf '%s\n' 'class F {' '  // F' '  void foo() {}' '}' > "${elidemake}/F.java"
printf '%s\n' 'F.java:3: warning: no comment' '  void foo() {}' '       ^' '1 warning' \
  > "${elidemake}/err.txt"
if ! elide_output="$("${COMPILE_PROJECT}" "${elidemake}" 2>&1)"; then
  fail "elide-make: nonzero exit status: ${elide_output}"
elif printf '%s\n' "${elide_output}" | grep -q -E -e '\^|warning: no comment|foo\(\)|1 warning'; then
  fail "elide-make: an elided warning or its count was printed: ${elide_output}"
elif ! printf '%s\n' "${elide_output}" | grep -q -F -e 'cat err.txt >&2'; then
  fail "elide-make: make's echo of a command was not printed: ${elide_output}"
fi

# Warnings of other tools, such as make and git, are not counted, so a count
# whose warnings were all elided is removed.
elideother="${tmpdir}/elide-other-tools"
make_stderr_project "${elideother}" \
  "Makefile:3: warning: overriding recipe for target 'all'" \
  'warning: in the working copy of x.txt, LF will be replaced by CRLF' \
  "$(missing_doc_warnings)" '3 warnings'
expect_elided_output elide-other-tools "${elideother}" \
  "Makefile:3: warning: overriding recipe for target 'all'" \
  'warning: in the working copy of x.txt, LF will be replaced by CRLF'

# A source line that looks like a warning is still the source line of an
# elided warning.
elidelookalike="${tmpdir}/elide-lookalike"
mkdir -p "${elidelookalike}"
printf '%s\n' 'class F {' '  String MSG = "x: warning: y";' '}' > "${elidelookalike}/F.java"
make_stderr_project "${elidelookalike}" \
  "${elidelookalike}/F.java:2: warning: no comment" \
  '  String MSG = "x: warning: y";' \
  '         ^' \
  '1 warning'
expect_no_output elide-lookalike "${elidelookalike}"

# A line that directly follows an elided warning, but whose text differs from
# the source line, which can be read, belongs to another build, as does the
# caret line that follows it.
elideotherline="${tmpdir}/elide-other-line"
mkdir -p "${elideotherline}"
printf '%s\n' 'class F {' '  // F' '  void foo() {}' '}' > "${elideotherline}/F.java"
make_stderr_project "${elideotherline}" \
  '/nonexistent/B.java:5: warning: [deprecation] old() in B has been deprecated' \
  "${elideotherline}/F.java:3: warning: no comment" \
  '    old();' \
  '    ^' \
  '  void foo() {}' \
  '       ^'
expect_elided_output elide-other-line "${elideotherline}" \
  '/nonexistent/B.java:5: warning: [deprecation] old() in B has been deprecated' \
  '    old();' \
  '    ^'

# A relative file name is relative to the directory in which the build runs,
# here a subdirectory of the project, which has no buildfile.  The project
# directory has a different file at the same relative name.
elidesubdir="${tmpdir}/elide-subdir"
mkdir -p "${elidesubdir}/src" "${elidesubdir}/sub"
printf '%s\n' 'class A {' '  int x;' '  int y;' '}' > "${elidesubdir}/src/A.java"
cp -R "${elideinter}/a" "${elideinter}/b" "${elidesubdir}/sub/"
mkdir -p "${elidesubdir}/sub/src"
cp "${elideinter}/a/A.java" "${elidesubdir}/sub/src/A.java"
make_stderr_project "${elidesubdir}/sub" \
  'src/A.java:2: warning: no comment' \
  'b/B.java:2: warning: no comment' \
  '  public Constant copy() {' \
  '  public R visitPrimitive(' \
  '           ^' \
  '                  ^' \
  'src/A.java:3: warning: no comment' \
  'b/B.java:3: warning: no comment' \
  '    BOTTOM,' \
  '    THEN,' \
  '    ^' \
  '2 warnings' \
  '    ^' \
  '2 warnings'
expect_no_output elide-subdir "${elidesubdir}"

# When Maven fails because of warnings, it writes the message to standard
# output, and no warning is elided.
for elidefail_message in \
  '[ERROR] error: warnings found and -Werror specified' \
  '[ERROR] warnings found and -Werror specified' \
  '[ERROR] Failed to execute goal: Project contains Javadoc Warnings -> [Help 1]'; do
  elidefail="${tmpdir}/elide-fail"
  rm -rf "${elidefail}"
  mkdir -p "${elidefail}"
  maven_warnings '/p/src/Foo.java:42: warning: no @param for x' \
    'void bar(int x) {' '^' '1 warning' > "${elidefail}/stdout.txt"
  printf '%s\n' "${elidefail_message}" >> "${elidefail}/stdout.txt"
  printf 'all:\n\t@cat stdout.txt; exit 1\n' > "${elidefail}/Makefile"
  if elide_output="$("${COMPILE_PROJECT}" "${elidefail}" 2>&1)"; then
    fail "elide-fail (${elidefail_message}): zero exit status"
  else
    case "${elide_output}" in
      *"$(cat "${elidefail}/stdout.txt")"*) ;;
      *) fail "elide-fail (${elidefail_message}): expected every warning, but got: ${elide_output}" ;;
    esac
  fi
done

# A source line that a warning quotes, and that contains a message with which a
# build fails because of warnings, does not stop the warning from being elided
# when the build succeeds.
elidequote="${tmpdir}/elide-quote"
make_stderr_project "${elidequote}" \
  '/p/src/Foo.java:42: warning: no comment' \
  '  public static final String MSG = "error: warnings found and -Werror specified";' \
  '                                ^' \
  '/p/src/Foo.java:43: warning: no comment' \
  '  public static final String MSG2 = "Project contains Javadoc Warnings";' \
  '                                ^' \
  "$(maven_warnings '/p/src/Foo.java:44: warning: no comment' \
    'String MSG3 = "[ERROR] warnings found and -Werror specified";' '^')" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' \
  '    ^' \
  '4 warnings'
expect_elided_output elide-quote "${elidequote}" \
  '/p/src/Foo.java:70: warning: [deprecation] old() in Foo has been deprecated' \
  '    old();' \
  '    ^' \
  '1 warning (and 3 about missing documentation, which are not shown)'

if [ "${status}" = 0 ]; then
  echo "${SCRIPT_NAME}: OK"
fi
exit "${status}"
