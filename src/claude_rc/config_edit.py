"""Editing the config file in place for `add` and `remove`, keeping everything else as written.

TOML has no round-trip writer in the standard library, so entries are added and removed as text.
Each edit is checked by parsing the result before anything is written.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path

from claude_rc import paths
from claude_rc.config import Config, Project, parse_config
from claude_rc.errors import ConfigError

_TABLE_HEADER = re.compile(r"^\s*\[")
_PROJECT_HEADER = re.compile(r"^\s*\[\[\s*project\s*\]\]")
_PROJECT_SUBTABLE = re.compile(r"^\s*\[\[?\s*project\s*\.")


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def project_spans(text: str) -> list[tuple[int, int]]:
    """Line ranges [start, end) of every [[project]] entry.

    An entry owns the comment lines directly above its header (no blank line between) and its
    [project.xxx] sub-tables. Comment lines directly above the next unrelated header belong to that
    header instead.
    """
    lines = text.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if _PROJECT_HEADER.match(line)]
    spans = []
    for header in headers:
        start = header
        while start > 0 and _is_comment(lines[start - 1]):
            start -= 1
        end = len(lines)
        for i in range(header + 1, len(lines)):
            if _TABLE_HEADER.match(lines[i]) and not _PROJECT_SUBTABLE.match(lines[i]):
                end = i
                while end > header + 1 and _is_comment(lines[end - 1]):
                    end -= 1
                break
        spans.append((start, end))
    return spans


def add_project(
    text: str, directory: str, name: str | None = None, options: Mapping[str, object] | None = None
) -> tuple[str, Project]:
    """Append a [[project]] entry. Returns the new text and the project as it will run."""
    lines = ["", "[[project]]", f"dir = {_toml_value(paths.tilde(directory))}"]
    if name:
        lines.append(f"name = {_toml_value(name)}")
    lines += [f"{key} = {_toml_value(value)}" for key, value in (options or {}).items()]
    new_text = text.rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    return new_text, parse_config(new_text).projects[-1]


def _cut(lines: list[str], start: int, end: int) -> str:
    """The text without lines[start:end], without leaving two blank lines in a row behind."""
    head, tail = lines[:start], lines[end:]
    if head and tail and not head[-1].strip() and not tail[0].strip():
        tail = tail[1:]
    if not tail:  # the last entry went: so do the blank lines that led to it
        while head and not head[-1].strip():
            head = head[:-1]
    return "".join(head + tail)


def remove_project(text: str, name: str) -> str:
    """Drop the [[project]] entry called `name`, leaving every other entry exactly as it was."""
    before = parse_config(text)
    before.require(name)
    expected = tuple(project for project in before.projects if project.name != name)
    lines = text.splitlines(keepends=True)
    for start, end in project_spans(text):
        candidate = _cut(lines, start, end)
        try:
            after: Config = parse_config(candidate)
        except ConfigError:
            continue
        if after.projects == expected:
            return candidate
    raise ConfigError(f"could not remove {name!r} automatically; edit the config by hand")


def _toml_value(value: object) -> str:
    # A JSON string, number, boolean or list of those is also a valid TOML value.
    if not isinstance(value, str | int | bool | list):
        raise ConfigError(f"cannot write {value!r} to the config")
    return json.dumps(value, ensure_ascii=False)


def write_atomic(path: Path, text: str) -> None:
    """Replace path with text in one step, keeping its mode and the previous version as `<name>.bak`.

    A symlinked file (a dotfiles setup) is written through: the link stays and its target changes.
    A missing folder is created private to the user.
    """
    path = Path(os.path.realpath(path))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = 0o600
    if path.exists():
        mode = path.stat().st_mode & 0o777
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
