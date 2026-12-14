"""Project file paths can't escape the project folder (release audit, security).

Before the fix, saving a file named ``../../x`` through the files API wrote
outside the project; syncing a git-backed project folder also deleted every
file the IDE did not know about, build output included.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

from core.safe_paths import UnsafePathError, clean_relative_path, resolve_inside


@pytest.mark.parametrize("path,expected", [
    ("src/main.cpp", "src/main.cpp"),
    ("/src/main.cpp", "src/main.cpp"),
    ("src\\lib\\x.h", "src/lib/x.h"),
    ("./src/./a.c", "src/a.c"),
])
def test_clean_relative_path_accepts_project_files(path, expected):
    assert clean_relative_path(path) == expected


@pytest.mark.parametrize("path", [
    "../x", "src/../../x", "..\\..\\x", "C:/Windows/x.txt", "C:\\x", "", "/", "a\x00b",
])
def test_clean_relative_path_refuses_escapes(path):
    with pytest.raises(UnsafePathError):
        clean_relative_path(path)


def test_resolve_inside_stays_in_root(tmp_path):
    assert resolve_inside(tmp_path, "/src/a.c") == (tmp_path / "src" / "a.c").resolve()
    with pytest.raises(UnsafePathError):
        resolve_inside(tmp_path, "../outside.txt")


def _git() -> bool:
    return shutil.which("git") is not None


def _manager(tmp_path, real: bool):
    from agent.git_manager import GitManager

    mgr = GitManager.__new__(GitManager)
    mgr.project_id = "t"
    mgr.workspace_dir = tmp_path
    mgr.using_real_path = real
    mgr.ensure_repo = lambda: None
    return mgr


def test_sync_skips_paths_outside_the_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _manager(ws, real=False).sync_db_to_disk({
        "src/main.cpp": {"content": "ok"},
        "../escaped.txt": {"content": "bad"},
    })
    assert (ws / "src" / "main.cpp").read_text() == "ok"
    assert not (tmp_path / "escaped.txt").exists()


@pytest.mark.skipif(not _git(), reason="needs git")
def test_sync_into_a_real_folder_keeps_untracked_files_and_build_output(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("a")
    (tmp_path / "src" / "old.cpp").write_text("old")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    (tmp_path / "notes.txt").write_text("user's own file")
    (tmp_path / ".pio" / "build").mkdir(parents=True)
    (tmp_path / ".pio" / "build" / "firmware.elf").write_text("elf")

    mgr = _manager(tmp_path, real=True)
    from agent.git_manager import GitManager
    mgr._run_git = GitManager._run_git.__get__(mgr)
    mgr.sync_db_to_disk({"src/main.cpp": {"content": "b"}})

    assert (tmp_path / "src" / "main.cpp").read_text() == "b"
    assert not (tmp_path / "src" / "old.cpp").exists()  # tracked, removed in the IDE
    assert (tmp_path / "notes.txt").exists()
    assert (tmp_path / ".pio" / "build" / "firmware.elf").exists()
