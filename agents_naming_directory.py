"""Print each running Claude Code session that recently named a directory in a tool call.

Usage:
  python3 agents_naming_directory.py PROGRAM MINUTES DIRECTORY

`is-agent-working --recent` runs this program to find a session that works in DIRECTORY
from a current directory elsewhere.  PROGRAM is the name that begins each diagnostic.
DIRECTORY is an absolute pathname.

A Claude Code session records its process id and its session id in the file
sessions/PID.json of its configuration directory, and records each tool call in a
transcript, projects/PROJECT/SESSION-ID.jsonl.  A subagent's transcript is in the
directory projects/PROJECT/SESSION-ID/subagents.  The configuration directories are
$CLAUDE_CONFIG_DIR, if it is set, and each directory whose name is ".claude" or starts
with ".claude-" in the home directory.

For each session that made a tool call within the past MINUTES minutes whose input
contains the name of DIRECTORY or of a file in it, this program prints the session's
process id, a blank, and "claude", as in "4242 claude", and prints a diagnostic that says
when the session made the most recent such tool call.  It ignores this process's
ancestors, so a session that runs this program does not find itself.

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
        the process ids, except those of this process's ancestors.
    """
    listing = subprocess.run(
        ["ps", "-A", "-o", "pid=", "-o", "uid=", "-o", "ppid=", "-o", "comm="],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    parents: dict[int, int] = {}
    commands: dict[int, str] = {}
    for line in listing.splitlines():
        pid, uid, parent, command = line.split(None, 3)
        parents[int(pid)] = int(parent)
        if int(uid) == os.getuid():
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


def directory_regex(directory: str) -> re.Pattern[str]:
    """Return a regular expression for a mention of a directory or of a file in it.

    Args:
        directory: an absolute pathname.

    Returns:
        a regular expression that matches the pathname, but not within a longer name such
        as "/home/me/repo-branch-x" for "/home/me/repo".  If the directory is in the home
        directory, the regular expression also matches the pathname written with "~",
        "$HOME", or "${HOME}".
    """
    names = [re.escape(directory)]
    homes = dict.fromkeys([str(Path.home()), str(Path.home().resolve())])
    names.extend(
        r"(?:~|\$HOME|\$\{HOME\})" + re.escape(directory[len(home) :])
        for home in homes
        if directory.startswith(home + "/")
    )
    # A period continues a name only if a name character follows it, so a period that ends
    # a sentence does not.
    return re.compile(r"(?<![\w.~/-])(?:" + "|".join(names) + r")(?![\w-]|\.[\w-])")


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


def last_mention(
    transcript: Path, regex: re.Pattern[str], since: dt.datetime
) -> dt.datetime | None:
    """Return the time of the last tool call in `transcript` whose input matches `regex`.

    Args:
        transcript: a file of JSON objects, one per line.
        regex: what to search for in the input of each tool call.
        since: the time before which tool calls are ignored.

    Returns:
        the time of the last matching tool call, or None if there is none since `since`.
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
                time = dt.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                content = entry["message"]["content"]
            except (ValueError, KeyError, TypeError, AttributeError):
                # The line is not a message, or the session is still writing it.
                continue
            if time < since or not isinstance(content, list):
                continue
            if any(
                regex.search(string)
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_use"
                for string in strings_in(block.get("input"))
            ):
                result = time if result is None else max(result, time)
    return result


def session_transcripts(pid: int, configs: list[Path]) -> list[Path]:
    """Return the transcripts of a running session, including those of its subagents.

    Args:
        pid: the process id of the session.
        configs: the Claude Code configuration directories.

    Returns:
        the transcripts, which is empty if the session has not written one yet.

    Raises:
        LookupError: if no configuration directory records the session.
    """
    for config in configs:
        record = config / "sessions" / f"{pid}.json"
        if record.is_file():
            session_id = json.loads(record.read_text(encoding="utf-8"))["sessionId"]
            projects = config / "projects"
            return [
                *projects.glob(f"*/{session_id}.jsonl"),
                *projects.glob(f"*/{session_id}/subagents/**/*.jsonl"),
            ]
    message = "no Claude Code configuration directory records its session"
    raise LookupError(message)


def main() -> None:
    """Print the sessions that recently named a directory."""
    program, minutes, directory = sys.argv[1:]
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=int(minutes))
    regex = directory_regex(directory)
    configs = config_dirs()
    status = 0
    for pid in claude_pids():
        try:
            times = [last_mention(t, regex, since) for t in session_transcripts(pid, configs)]
        except (OSError, ValueError, LookupError, TypeError) as e:
            print(
                f"{program}: cannot read the tool calls of claude (process {pid}): {e}",
                file=sys.stderr,
            )
            status = 3
            continue
        mentions = [time for time in times if time is not None]
        if mentions:
            when = max(mentions).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            print(f"{pid} claude")
            print(
                f"{program}: claude (process {pid}) named {directory} in a tool call at {when}",
                file=sys.stderr,
            )
    sys.exit(status)


if __name__ == "__main__":
    main()
