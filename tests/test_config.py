from __future__ import annotations

import os
from pathlib import Path

import pytest

from claude_rc import config as config_module
from claude_rc.config import Config, load_config, parse_config
from claude_rc.errors import ConfigError
from claude_rc.installer import data_text
from tests.conftest import make_project, write_config

CONFIG = """\
[defaults]
capacity = 8
permission_mode = "acceptEdits"

[defaults.env]
A = "1"

[[project]]
dir = "~/p/one"

[[project]]
dir = "/srv/two"
name = "second"
spawn = "worktree"
capacity = 2

[project.env]
B = "2"

[[project]]
dir = "~/p/three"
enabled = false
"""


def test_example_config_is_valid_and_empty() -> None:
    assert parse_config(data_text("config.example.toml")).projects == ()


def test_example_config_enables_session_recovery() -> None:
    example = data_text("config.example.toml")
    project = parse_config(example + '\n[[project]]\ndir = "/srv/demo"\n').projects[0]
    assert "--create-session-in-dir" in project.server_args()


def test_defaults_and_overrides(home: Path) -> None:
    one, two, three = parse_config(CONFIG).projects
    assert (one.name, one.dir, one.capacity, one.spawn) == ("one", f"{home}/p/one", 8, "same-dir")
    assert (two.name, two.capacity, two.spawn, two.permission_mode) == ("second", 2, "worktree", "acceptEdits")
    assert one.env == {"A": "1"}
    assert two.env == {"A": "1", "B": "2"}
    assert not three.enabled


def test_config_lookup() -> None:
    config = parse_config(CONFIG)
    assert config.get("second") is not None
    assert config.get("nope") is None
    assert config.enabled_names == {"one", "second"}
    with pytest.raises(ConfigError, match="no project named 'nope'"):
        config.require("nope")


def test_server_args_same_dir() -> None:
    project = make_project(capacity=8, permission_mode="acceptEdits")
    assert project.server_args() == [
        "remote-control",
        "--spawn",
        "same-dir",
        "--capacity",
        "8",
        "--create-session-in-dir",
        "--permission-mode",
        "acceptEdits",
    ]


def test_server_args_session_mode_and_extras(home: Path) -> None:
    project = make_project(
        spawn="session", name_prefix="media", settings="~/rc.json", extra_args=("--chrome",), create_session_in_dir=True
    )
    assert project.server_args() == [
        "remote-control",
        "--spawn",
        "session",
        "--remote-control-session-name-prefix",
        "media",
        "--settings",
        f"{home}/rc.json",
        "--chrome",
    ]


def test_server_args_can_opt_out_of_session_recovery() -> None:
    project = parse_config('[[project]]\ndir = "/srv/demo"\ncreate_session_in_dir = false\n').projects[0]
    assert "--no-create-session-in-dir" in project.server_args()


@pytest.mark.parametrize(
    "changed",
    [
        make_project(capacity=3),
        make_project(directory="/other"),
        make_project(env={"X": "1"}),
        make_project(login_shell=False),
        make_project(claude="/opt/claude"),
        make_project(extra_args=("--chrome",)),
    ],
)
def test_fingerprint_changes_with_what_the_server_starts_with(changed: object) -> None:
    assert isinstance(changed, type(make_project()))
    assert changed.fingerprint() != make_project().fingerprint()


def test_fingerprint_ignores_what_does_not_affect_a_running_server() -> None:
    assert make_project().fingerprint() == make_project().fingerprint()
    assert make_project(enabled=False).fingerprint() == make_project().fingerprint()


def test_trailing_slash_is_the_same_folder() -> None:
    config = parse_config('[[project]]\ndir = "/srv/x/"\n')
    assert config.projects[0].dir == "/srv/x"
    assert config.projects[0].name == "x"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("nope = 1\n", "unknown top-level"),
        ("defaults = 1\n", "write [defaults] as a table"),
        ('[defaults]\nspwan = "x"\n', "unknown key"),
        ('[[project]]\nname = "x"\n', "dir is required"),
        ('[[project]]\ndir = ""\n', "dir must be an absolute path or start with ~"),
        ('[[project]]\ndir = "relative/x"\n', "dir must be an absolute path"),
        ('[[project]]\ndir = "$HOME/x"\n', "dir must be an absolute path"),
        ('[[project]]\ndir = "/a"\nsettings = "rc.json"\n', "settings must be an absolute path"),
        ('[[project]]\ndir = "/a"\nenv = { "A=B" = "1" }\n', "not a valid variable name"),
        ('[[project]]\ndir = "/a"\nenv = { "" = "1" }\n', "not a valid variable name"),
        ('[[project]]\ndir = "/a"\nenv = { X = "a\\u0000b" }\n', "X must be a string"),
        ('[[project]]\ndir = "/a"\nenv = 3\n', "env must be a table"),
        ('[[project]]\ndir = "/a"\nextra_args = ["a\\u0000b"]\n', "extra_args must be a list"),
        ("project = [1]\n", "write each project as a"),
        ('[[project]]\ndir = "/a b/c d"\n', "may only hold"),
        ('[[project]]\ndir = "/a/x"\n[[project]]\ndir = "/b/x"\n', "already used"),
        ('[[project]]\ndir = "/a/x"\n[[project]]\ndir = "/a/x/"\nname = "y"\n', "already listed"),
        ('[[project]]\ndir = "/a"\nspawn = "tree"\n', "spawn must be one of"),
        ('[[project]]\ndir = "/a"\ncapacity = 0\n', "capacity must be"),
        ('[[project]]\ndir = "/a"\ncapacity = true\n', "capacity must be"),
        ('[[project]]\ndir = "/a"\nenv = { X = 1 }\n', "X must be a string"),
        ('[[project]]\ndir = "/a"\nextra_args = "--x"\n', "extra_args must be a list"),
        ('[[project]]\ndir = "/a"\nenabled = "yes"\n', "enabled must be true or false"),
        ('[[project]]\ndir = "/a"\nname_prefix = 3\n', "name_prefix must be a string"),
        ('[[project]]\ndir = "/a"\npermission_mode = "yolo"\n', 'permission_mode must be one of "", acceptEdits'),
        ("[[project\n", "config:"),
    ],
)
def test_invalid_configs(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message.replace("[", r"\[")):
        parse_config(text)


def test_load_config(home: Path) -> None:
    path = write_config(home / "c" / "config.toml", '[[project]]\ndir = "/srv/x"\n')
    config = load_config(path)
    assert isinstance(config, Config)
    assert config.source == str(path)


def test_load_config_missing(home: Path) -> None:
    with pytest.raises(ConfigError, match="claude-rc install"):
        load_config(home / "missing.toml")


def test_load_config_refuses_writable_by_others(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module, "_is_private_group", lambda gid: False)
    path = write_config(home / "c" / "config.toml", "")
    path.chmod(0o620)
    with pytest.raises(ConfigError, match="chmod go-w"):
        load_config(path)
    path.chmod(0o600)
    path.parent.chmod(0o777)
    with pytest.raises(ConfigError, match="chmod go-w"):
        load_config(path)


def test_load_config_refuses_other_owner(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_config(home / "c" / "config.toml", "")
    monkeypatch.setattr(os, "getuid", lambda: os.stat(path).st_uid + 1)
    with pytest.raises(ConfigError, match="belongs to another user"):
        load_config(path)


def test_load_config_accepts_group_write_for_a_private_group(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # umask 002 systems give each user a group of their own; group write is harmless there.
    monkeypatch.setattr(config_module, "_is_private_group", lambda gid: True)
    path = write_config(home / "c" / "config.toml", "")
    path.chmod(0o660)
    path.parent.chmod(0o770)
    assert load_config(path).projects == ()


@pytest.mark.parametrize(
    ("group_name", "members", "same_gid", "private"),
    [("me", [], True, True), ("me", ["me"], True, True), ("me", ["other"], True, False),
     ("staff", [], True, False), ("me", [], False, False)],
)  # fmt: skip
def test_private_group(
    monkeypatch: pytest.MonkeyPatch, group_name: str, members: list[str], same_gid: bool, private: bool
) -> None:
    import grp
    import pwd

    user = pwd.struct_passwd(("me", "x", 1000, 1000, "", "/home/me", "/bin/bash"))
    group = grp.struct_group((group_name, "x", 1000 if same_gid else 2000, members))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: user)
    monkeypatch.setattr(grp, "getgrgid", lambda gid: group)
    assert config_module._is_private_group(group.gr_gid) is private


def test_private_group_unknown_gid(monkeypatch: pytest.MonkeyPatch) -> None:
    import grp

    def missing(gid: int) -> grp.struct_group:
        raise KeyError(gid)

    monkeypatch.setattr(grp, "getgrgid", missing)
    assert config_module._is_private_group(12345) is False


def test_load_config_refuses_non_utf8(home: Path) -> None:
    path = write_config(home / "c" / "config.toml", "")
    path.write_bytes(b"x = '\xff'\n")
    with pytest.raises(ConfigError, match="not UTF-8"):
        load_config(path)


def test_same_folder_through_a_symlink_is_a_duplicate(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    text = f'[[project]]\ndir = "{tmp_path}/real"\n[[project]]\ndir = "{tmp_path}/link"\nname = "other"\n'
    with pytest.raises(ConfigError, match="already listed"):
        parse_config(text)


def test_real_dir_and_account() -> None:
    project = make_project(env={"CLAUDE_CONFIG_DIR": "/accounts/b"})
    assert project.claude_config_dir == "/accounts/b"
    assert make_project().claude_config_dir is None
    assert make_project(directory="/").real_dir() == "/"
