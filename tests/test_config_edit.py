from __future__ import annotations

from pathlib import Path

import pytest

from claude_rc.config import parse_config
from claude_rc.config_edit import add_project, project_spans, remove_project, write_atomic
from claude_rc.errors import ConfigError
from claude_rc.installer import data_text

CONFIG = """\
[defaults]
capacity = 8

# first project
[[project]]
dir = "~/p/one"

# second project: keep this comment
[[project]]
dir = "/srv/two"
name = "second"

[project.env]
B = "2"

# about the defaults' env, not about "second"
[defaults.env]
A = "1"

[[project]]
dir = "~/p/three"
"""


def names(text: str) -> list[str]:
    return [project.name for project in parse_config(text).projects]


def test_add_appends_and_writes_home_as_tilde(home: Path) -> None:
    new, project = add_project(CONFIG, f"{home}/p/four", None, {"spawn": "worktree", "capacity": 3})
    assert new.startswith(CONFIG.rstrip("\n"))
    assert new.endswith('[[project]]\ndir = "~/p/four"\nspawn = "worktree"\ncapacity = 3\n')
    assert (project.name, project.spawn, project.capacity) == ("four", "worktree", 3)


def test_add_with_name_and_escaping() -> None:
    new, project = add_project("", '/srv/we"ird', "weird")
    assert project.dir == '/srv/we"ird'
    assert project.name == "weird"
    assert parse_config(new).projects[0].dir == '/srv/we"ird'


def test_add_rejects_duplicates_and_bad_values(home: Path) -> None:
    with pytest.raises(ConfigError, match="already listed"):
        add_project(CONFIG, f"{home}/p/one", "other")
    with pytest.raises(ConfigError, match="cannot write"):
        add_project(CONFIG, "/srv/five", None, {"capacity": 1.5})


def test_spans_include_subtables_and_leading_comments() -> None:
    lines = CONFIG.splitlines()
    spans = project_spans(CONFIG)
    assert [lines[start] for start, _ in spans] == [
        "# first project",
        "# second project: keep this comment",
        "[[project]]",
    ]
    second_start, second_end = spans[1]
    assert "[project.env]" in lines[second_start:second_end]
    assert lines[second_end] == '# about the defaults\' env, not about "second"'


def test_remove_middle() -> None:
    new = remove_project(CONFIG, "second")
    assert names(new) == ["one", "three"]
    assert "B = " not in new
    assert "second project" not in new
    assert "# about the defaults' env" in new
    assert parse_config(new).projects[0].env == {"A": "1"}


def test_remove_first_and_last() -> None:
    new = remove_project(CONFIG, "one")
    assert names(new) == ["second", "three"]
    assert "# first project" not in new
    assert "# second project: keep this comment" in new
    assert names(remove_project(new, "three")) == ["second"]


def test_round_trip_on_the_example() -> None:
    example = data_text("config.example.toml")
    added, _ = add_project(example, "/srv/x")
    assert remove_project(added, "x").rstrip("\n") == example.rstrip("\n")


def test_remove_unknown() -> None:
    with pytest.raises(ConfigError, match="no project named"):
        remove_project(CONFIG, "nope")


def test_remove_gives_up_on_unusual_layout() -> None:
    # Two entries written as an inline array cannot be cut out line by line.
    text = 'project = [{ dir = "/srv/a" }, { dir = "/srv/b" }]\n'
    with pytest.raises(ConfigError, match="edit the config by hand"):
        remove_project(text, "a")


def test_write_atomic_new_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.toml"
    write_atomic(path, "x = 1\n")
    assert path.read_text() == "x = 1\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not path.with_name("config.toml.bak").exists()


def test_write_atomic_keeps_mode_and_backup(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("old\n")
    path.chmod(0o640)
    write_atomic(path, "new\n")
    assert path.read_text() == "new\n"
    assert path.stat().st_mode & 0o777 == 0o640
    assert path.with_name("config.toml.bak").read_text() == "old\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_write_atomic_cleans_up_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError, match="disk full"):
        write_atomic(path, "x\n")
    assert list(tmp_path.iterdir()) == []


def test_remove_refuses_to_change_another_project() -> None:
    # [project.env] after [defaults] belongs to "b"; cutting "b" out would hand it to "a".
    text = '[[project]]\ndir = "/srv/a"\n\n[[project]]\ndir = "/srv/b"\n\n[defaults]\n\n[project.env]\nTOKEN = "x"\n'
    assert parse_config(text).require("b").env == {"TOKEN": "x"}
    with pytest.raises(ConfigError, match="edit the config by hand"):
        remove_project(text, "b")


def test_remove_keeps_other_text_exactly() -> None:
    text = (
        '[defaults]\nname_prefix = """line one\n\n\n\nline five"""\n\n'
        '[[project]]\ndir = "/srv/a"\n\n[[project]]\ndir = "/srv/b"\n\n[[project]]\ndir = "/srv/c"\n'
    )
    new = remove_project(text, "b")
    assert new == text.replace('[[project]]\ndir = "/srv/b"\n\n', "")
    assert parse_config(new).projects[0].name_prefix == "line one\n\n\n\nline five"


def test_write_atomic_writes_through_a_symlink(tmp_path: Path) -> None:
    dotfiles = tmp_path / "dotfiles" / "config.toml"
    dotfiles.parent.mkdir()
    dotfiles.write_text("old\n")
    link = tmp_path / "config.toml"
    link.symlink_to(dotfiles)
    write_atomic(link, "new\n")
    assert link.is_symlink()
    assert dotfiles.read_text() == "new\n"


def test_write_atomic_creates_a_private_folder(tmp_path: Path) -> None:
    write_atomic(tmp_path / "new" / "config.toml", "x\n")
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700
