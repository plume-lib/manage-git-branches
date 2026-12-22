"""Print each running Claude Code session that recently named or used a directory.

Usage:
  python3 agents_naming_directory.py PROGRAM MINUTES DIRECTORY

`is-agent-working --recent` runs this program to find a session that works in DIRECTORY
from a current directory elsewhere.  PROGRAM is the name that begins each diagnostic.
DIRECTORY is the absolute pathname of the top level of a git working tree.

A Claude Code session records its process id and its session id in the file
sessions/PID.json of its configuration directory.  It records each tool call in a
transcript, projects/PROJECT/SESSION-ID.jsonl, with the current directory of the
session's shell, which can differ from that of the session's process.  A subagent's
transcript is in the directory projects/PROJECT/SESSION-ID/subagents.  The configuration
directories are $CLAUDE_CONFIG_DIR, if it is set, and each directory whose name is
".claude" or starts with ".claude-" in the home directory.

This program searches for each session that made a tool call within the past MINUTES
minutes whose input contains the name of DIRECTORY or of a file in it, or that the session
made while its shell's current directory was in the working tree DIRECTORY.  For each such
session, this program prints the session's process id, a blank, and "claude", as in
"4242 claude", and prints a diagnostic that says when the session made the most recent
such tool call.  This program ignores its own ancestors, so a session that runs this
program does not find itself.

The exit status is 0 if this program examined every running session, and 3 if it could
not examine some session, after printing a diagnostic.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator


def config_dirs() -> list[Path]:
    """Return the Claude Code configuration directories that exist.

    Returns:
        the directories, with symbolic links resolved and without duplicates.
    """
    candidates = [Path.home() / ".claude", *sorted(Path.home().glob(".claude-*"))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        candidates.insert(0, Path(os.environ["CLAUDE_CONFIG_DIR"]))
    return list(dict.fromkeys(d.resolve() for d in candidates if d.is_dir()))


def claude_pids() -> list[int]:
    """Return the process id of each Claude Code process of the current user.

    Returns:
        the process ids, except those of this process's ancestors and of processes that
        have exited.
    """
    listing = subprocess.run(
        ["ps", "-A", "-o", "pid=", "-o", "uid=", "-o", "ppid=", "-o", "stat=", "-o", "comm="],
        check=True,
        capture_output=True,
        text=True,
        # A process can set its name to bytes that are not valid text.
        errors="replace",
    ).stdout
    parents: dict[int, int] = {}
    commands: dict[int, str] = {}
    for line in listing.splitlines():
        # The command name is absent if the process set its name to the empty string.
        pid, uid, parent, state, command = [*line.split(None, 4), ""][:5]
        parents[int(pid)] = int(parent)
        # A state that starts with "Z" is that of a process that has exited.
        if int(uid) == os.getuid() and not state.startswith("Z"):
            # On macOS, `ps` prints the executable's full pathname.
            commands[int(pid)] = command.rpartition("/")[2].strip()
    ancestors: set[int] = set()
    ancestor = os.getpid()
    while ancestor in parents and ancestor not in ancestors:
        ancestors.add(ancestor)
        ancestor = parents[ancestor]
    return [
        pid for pid, command in commands.items() if command == "claude" and pid not in ancestors
    ]


def shell_name_regex(name: str) -> str:
    """Return a regular expression for a pathname as a shell command writes it.

    Args:
        name: a pathname or a part of one.

    Returns:
        a regular expression that matches `name`, with or without a backslash before each
        character that is special to a shell, such as a blank.
    """
    return "".join(
        re.escape(char) if re.match(r"[\w./-]", char) else r"\\?" + re.escape(char) for char in name
    )


def directory_regex(directory: str) -> re.Pattern[str]:
    """Return a regular expression for a mention of a directory or of a file in it.

    Args:
        directory: an absolute pathname.

    Returns:
        a regular expression that matches the pathname, but not within a longer name such
        as "/home/me/repo-branch-x" for "/home/me/repo".  If the directory is the home
        directory or is in it, the regular expression also matches the pathname written with "~",
        "$HOME", or "${HOME}", as in '"$HOME"/repo'.  In each form, a backslash can
        precede each special character, such as a blank.
    """
    names = [shell_name_regex(directory)]
    homes = dict.fromkeys([str(Path.home()), str(Path.home().resolve())])
    # A "~" that follows "=" and does not precede "/" is part of the operator "=~".
    # "~+" and "~+1" are directories in the shell's directory stack.  The end of the regular
    # expression that this function returns excludes "~-", "~-1", "~1", and "~user".
    home_regex = r"(?:(?<!=)~(?!\+)|~(?=/)|\$HOME\"?|\$\{HOME\}\"?)"
    names.extend(
        home_regex + shell_name_regex(directory[len(home) :])
        for home in homes
        if directory == home or directory.startswith(home + "/")
    )
    # The name can directly follow an option, as in "-C/home/me/repo", or "file://".
    start = r"(?:(?<![\w.~/-])(?:-[A-Za-z]+)?|\bfile://)"
    # A period continues a name only if a name character follows it, so a period that ends
    # a sentence does not.
    return re.compile(start + "(?:" + "|".join(names) + r")(?![\w-]|\.[\w-])")


def strings_in(value: Any) -> Iterator[str]:
    """Yield each string in a value parsed from JSON, except the keys of dicts.

    Args:
        value: a string, number, boolean, None, list, or dict.

    Yields:
        each string in `value`, at any depth.
    """
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for element in value.values():
            yield from strings_in(element)
    elif isinstance(value, list):
        for element in value:
            yield from strings_in(element)


def in_working_tree(cwd: str, top: Path) -> bool:
    """Return true if a directory is in a working tree, but not in one nested in it.

    Args:
        cwd: an absolute pathname, which need not exist.
        top: the top level of a git working tree.

    Returns:
        true if `cwd` is `top` or is below it, and no directory from `cwd` up to but not
        including `top` is the top level of another working tree.
    """
    path = Path(cwd)
    if path != top and top not in path.parents:
        return False
    while path != top:
        if (path / ".git").exists():
            return False
        path = path.parent
    return True


def last_use(
    transcript: Path, directory: str, regex: re.Pattern[str], since: dt.datetime
) -> dt.datetime | None:
    """Return the time of the last tool call in `transcript` that names or uses `directory`.

    Args:
        transcript: a file of JSON objects, one per line.
        directory: the absolute pathname of the top level of a git working tree.
        regex: the result of `directory_regex(directory)`.
        since: the time before which tool calls are ignored.

    Returns:
        the time of the last tool call whose input matches `regex` or that the session made
        while its shell's current directory was in the working tree `directory`, or None if
        there is none since `since`.
    """
    if transcript.stat().st_mtime < since.timestamp():
        return None
    result = None
    with transcript.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            # This test is cheap, and most lines of a transcript fail it.
            if '"tool_use"' not in line:
                continue
            try:
                entry = json.loads(line)
                call_time = dt.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                content = entry["message"]["content"]
            except (ValueError, KeyError, TypeError, AttributeError):
                # The line is not a message, or the session is still writing it.
                continue
            if call_time < since or not isinstance(content, list):
                continue
            inputs = [
                block.get("input")
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_use"
            ]
            if not inputs:
                continue
            cwd = entry.get("cwd")
            if (isinstance(cwd, str) and in_working_tree(cwd, Path(directory))) or any(
                regex.search(string) for string in strings_in(inputs)
            ):
                result = call_time if result is None else max(result, call_time)
    return result


def process_start(pid: int) -> str | None:
    """Return the start time of a process, in the form that a session record uses on Linux.

    Args:
        pid: a process id.

    Returns:
        the number of clock ticks from the system's boot to the process's start, such as
        "7013853", or None if the process has exited or the system has no /proc/PID/stat.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    # The second field is the command name in parentheses, which can contain blanks and
    # parentheses.  The start time is the 22nd field.
    return stat.rpartition(b")")[2].split()[19].decode()


def session_record(pid: int, configs: list[Path]) -> tuple[Path, dict[str, Any]]:
    """Return the record of a running session.

    More than one configuration directory can have a record for `pid`, because a session that
    crashes leaves its record, and a later session can have the same process id.  The running
    session's record is the one whose "procStart" is the start time of the process.  If the
    start time is not available, as on macOS, or a record lacks "procStart", then the running
    session's record is the one with the latest "startedAt".

    Args:
        pid: the process id of the session.
        configs: the Claude Code configuration directories.

    Returns:
        the configuration directory that holds the record, and the record, as a dict parsed
        from JSON, with keys such as "sessionId" and "status".

    Raises:
        LookupError: if no configuration directory records the session, or if a record is not
            valid JSON and no other record has the start time of the process.
    """
    start = process_start(pid)
    candidates: list[tuple[Path, dict[str, Any]]] = []
    malformed: Path | None = None
    for config in configs:
        file = config / "sessions" / f"{pid}.json"
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except ValueError:
            malformed = file
            continue
        if start is not None and record.get("procStart") == start:
            return config, record
        if start is None or "procStart" not in record:
            candidates.append((config, record))
    if malformed is not None:
        message = f"{malformed} is not valid JSON"
        raise LookupError(message)
    if not candidates:
        message = "no Claude Code configuration directory records its session"
        raise LookupError(message)
    return max(candidates, key=lambda candidate: candidate[1].get("startedAt", 0))


def session_transcripts(pid: int, configs: list[Path]) -> list[Path]:
    """Return the transcripts of a running session, including those of its subagents.

    Args:
        pid: the process id of the session.
        configs: the Claude Code configuration directories.

    Returns:
        the transcripts, which is empty if the session still waits for its first prompt.

    Raises:
        LookupError: if `session_record` cannot find the session's record, or if the session
            has had a prompt but has no transcript, as for a session that
            `claude -p --no-session-persistence` started.
    """
    config, record = session_record(pid, configs)
    session_id = record["sessionId"]
    projects = config / "projects"
    transcripts = [
        *projects.glob(f"*/{session_id}.jsonl"),
        *projects.glob(f"*/{session_id}/subagents/**/*.jsonl"),
    ]
    # `claude -p` does not record "promptedAt", but it is never idle.
    unprompted = record.get("status") == "idle" and "promptedAt" not in record
    if not transcripts and not unprompted:
        message = "it has no transcript"
        raise LookupError(message)
    return transcripts


def main() -> None:
    """Print the sessions that recently named or used a directory."""
    program, minutes, directory = sys.argv[1:]
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=int(minutes))
    regex = directory_regex(directory)
    configs = config_dirs()
    # Maps the process id of each session that cannot be examined to the reason.
    failures: dict[int, Exception] = {}
    for pid in claude_pids():
        try:
            times = [
                last_use(t, directory, regex, since) for t in session_transcripts(pid, configs)
            ]
        except (OSError, ValueError, LookupError, TypeError) as e:
            failures[pid] = e
            continue
        uses = [use for use in times if use is not None]
        if uses:
            when = max(uses).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            print(f"{pid} claude")
            print(
                f"{program}: claude (process {pid}) named or used {directory}"
                f" in a tool call at {when}",
                file=sys.stderr,
            )
    if failures:
        # A session deletes its record shortly before its process exits.  Ignore a session
        # that has exited.
        time.sleep(1)
        running = set(claude_pids())
        failures = {pid: e for pid, e in failures.items() if pid in running}
    for pid, e in failures.items():
        print(
            f"{program}: cannot read the tool calls of claude (process {pid}): {e}",
            file=sys.stderr,
        )
    sys.exit(3 if failures else 0)


if __name__ == "__main__":
    main()
