"""`chembook3d shortcut` (D107, FR-RUN-01)."""

import json
import os
import shlex
import shutil
import sys
from pathlib import Path

import pytest

from chembook3d import launcher, shortcut


def test_the_launcher_runs_with_a_python_that_uv_sync_leaves_alone():
    python = shortcut.base_python(windowless=True)
    assert python.is_file()
    if sys.platform == "win32":
        assert python.name.lower() == "pythonw.exe"  # no console window
    assert ".venv" not in python.parts


def test_settings_name_uv_and_the_tools_folders(tmp_path):
    path = shortcut.save_settings(tmp_path, "/opt/uv/uv", "/mnt/c/Windows/explorer.exe")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["uv"] == "/opt/uv/uv" and saved["browser"] == "/mnt/c/Windows/explorer.exe"
    git = shutil.which("git")
    assert git is not None and str(Path(git).parent) in saved["path"]
    assert launcher.load_settings(tmp_path) == saved  # what the launcher reads


def test_desktop_entry_arguments_are_quoted_by_the_specification():
    assert shortcut.desktop_quote("/usr/bin/python3") == "/usr/bin/python3"
    assert shortcut.desktop_quote("/home/me/My Chembook3D") == '"/home/me/My Chembook3D"'
    assert shortcut.desktop_quote('/a "b"') == '"/a \\\\"b\\\\""'
    assert shortcut.desktop_quote("/a$b") == '"/a\\\\$b"'
    assert shortcut.desktop_quote("/100%") == "/100%%"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Linux app menu entry")
def test_a_linux_menu_entry_runs_the_launcher_without_a_terminal(tmp_path):
    [made] = shortcut.make_linux(tmp_path / "applications")
    entry = Path(made)
    assert entry.name == "chembook3d.desktop" and os.access(entry, os.X_OK)
    lines = dict(line.split("=", 1) for line in entry.read_text(encoding="utf-8").splitlines()[1:])
    assert lines["Name"] == "Chembook3D" and lines["Terminal"] == "false"
    command = shlex.split(lines["Exec"])
    assert command[1:] == ["-I", str(Path(launcher.__file__))]
    assert Path(command[0]).is_file()
    assert Path(lines["Icon"]).is_file() and lines["Icon"].endswith(".png")


def test_the_wsl_script_hides_the_console_and_quotes_paths():
    text = shortcut.wsl_script("Ubuntu 24.04", "/usr/bin/python3", "/home/me/a b/launcher.py")
    assert text.endswith(
        'shell.Run "wsl.exe -d ""Ubuntu 24.04"" -e ""/usr/bin/python3"" -I '
        '""/home/me/a b/launcher.py""", 0, False\r\n'
    )


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows .lnk file")
def test_a_windows_shortcut_runs_the_launcher_with_its_icon(tmp_path):
    # Written and read back in this process, through the Shell's link object: no PowerShell to
    # start, which on a busy CI runner once took over a minute.
    link = tmp_path / "Chembook3D.lnk"
    target = str(shortcut.base_python(windowless=True))
    arguments = f'-I "{Path(launcher.__file__)}"'
    icon = str(shortcut.ASSETS / "chembook3d.ico")
    shortcut.write_lnk_here(str(link), target, arguments, str(launcher.REPO), icon)
    saved = shortcut.read_lnk_here(str(link))
    assert str(saved["target"]).lower() == target.lower()
    assert saved["arguments"] == arguments
    assert str(saved["workdir"]).lower() == str(launcher.REPO).lower()
    assert str(saved["icon"]).lower() == icon.lower() and saved["icon_index"] == 0
    assert saved["description"] == shortcut.DESCRIPTION
    folders = shortcut.known_folders()
    assert Path(folders["Desktop"]).is_dir() and Path(folders["Programs"]).is_dir()


def test_wsl_writes_its_windows_shortcut_with_quoted_paths(monkeypatch):
    # From WSL the shortcut still goes through powershell.exe; its script quotes every path.
    scripts = []
    monkeypatch.setattr(shortcut, "powershell", lambda exe, script: scripts.append(script) or "")
    shortcut.write_lnk(
        "powershell.exe",
        r"C:\Users\O'Neil\Chembook3D.lnk",
        "wscript.exe",
        '"a b.vbs"',
        r"C:\x",
        r"C:\x\i.ico",
    )
    [script] = scripts
    assert "CreateShortcut('C:\\Users\\O''Neil\\Chembook3D.lnk')" in script
    assert "$s.Arguments = '\"a b.vbs\"'" in script
    assert "$s.IconLocation = 'C:\\x\\i.ico,0'" in script
    assert script.endswith("$s.Save()")
