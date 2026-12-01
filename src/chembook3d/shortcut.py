"""`chembook3d shortcut` (D107, FR-RUN-01): the Chembook3D shortcut that runs the launcher.

- Windows: on the desktop and in the Start menu, running `launcher.py` with a windowless Python,
  written through the Shell's own link object in this process.
- Linux: an entry in the app menu (`~/.local/share/applications`), with no terminal.
- WSL: a Windows shortcut on the desktop and in the Start menu, whose small script starts the
  launcher inside WSL with its console window hidden.

It also saves, in the app's config folder, where uv is and the folders of the tools the app
uses (git, Node.js, Claude Code), because a shortcut does not get the terminal's PATH. Running
it again repairs the shortcut, for example after uv, Node.js or the checkout moved.
"""

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from chembook3d import launcher
from chembook3d.cli import running_in_wsl

NAME = "Chembook3D"
DESCRIPTION = "Notebook for computational chemistry mechanism investigations"
ASSETS = Path(__file__).parent / "assets"
TOOLS = ("uv", "git", "node", "npm", "claude")  # whose folders the launcher puts on the PATH


class ShortcutError(Exception):
    pass


def find_uv() -> str | None:
    found = os.environ.get("UV") or shutil.which("uv")  # `uv run` names itself in UV
    return found if found and Path(found).is_file() else None


def base_python(windowless: bool = False) -> Path:
    """The Python the launcher runs with: the one uv made the environment from. The
    environment's own may be replaced by the `uv sync` the launcher starts, and the launcher
    needs only the standard library. On Windows the windowless pythonw.exe beside it."""
    base = Path(getattr(sys, "_base_executable", None) or sys.executable)
    if windowless and sys.platform == "win32":
        pythonw = base.with_name("pythonw.exe")
        if pythonw.is_file():
            return pythonw
    return base


def save_settings(folder: Path, uv: str, browser: str | None = None) -> Path:
    paths: list[str] = []
    for tool in TOOLS:
        found = shutil.which(tool)
        if found:
            paths.append(str(Path(found).parent))
    settings = {"uv": uv, "path": list(dict.fromkeys(paths)), "browser": browser}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / launcher.SETTINGS
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path


# ---------- Windows (also from WSL) ----------


def ps_quote(text: str) -> str:
    """A PowerShell string literal."""
    return "'" + text.replace("'", "''") + "'"


def powershell(exe: str, script: str) -> str:
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", script],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if result.returncode != 0:
        raise ShortcutError(f"PowerShell failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


def windows_folders(exe: str) -> dict[str, str]:
    """The Windows desktop, Start menu programs and local app data folders (also when the
    desktop is moved to OneDrive)."""
    names = ("Desktop", "Programs", "LocalApplicationData", "System")
    script = "; ".join(f"[Environment]::GetFolderPath('{name}')" for name in names)
    lines = [line.strip() for line in powershell(exe, script).splitlines() if line.strip()]
    if len(lines) != len(names):
        raise ShortcutError("Windows did not name its desktop and Start menu folders")
    return dict(zip(names, lines, strict=True))


def write_lnk(exe: str, link: str, target: str, arguments: str, workdir: str, icon: str) -> None:
    """A Windows .lnk file, made through the WScript.Shell COM object (no extra package)."""
    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({ps_quote(link)}); "
        f"$s.TargetPath = {ps_quote(target)}; $s.Arguments = {ps_quote(arguments)}; "
        f"$s.WorkingDirectory = {ps_quote(workdir)}; $s.IconLocation = {ps_quote(icon + ',0')}; "
        f"$s.Description = {ps_quote(DESCRIPTION)}; $s.Save()"
    )
    powershell(exe, script)


def windows_shortcuts(exe: str, target: str, arguments: str, workdir: str, icon: str) -> list[str]:
    folders = windows_folders(exe)
    made = []
    for key in ("Desktop", "Programs"):
        link = folders[key].rstrip("\\") + f"\\{NAME}.lnk"
        write_lnk(exe, link, target, arguments, workdir, icon)
        made.append(link)
    return made


# ---------- Windows, in this process ----------
# On Windows itself the shortcut is written through the Shell's own COM object, here, rather
# than by starting PowerShell: no process to start (PowerShell took up to a minute to start on a
# busy CI runner) and nothing that a PowerShell policy such as Constrained Language Mode, which
# forbids COM objects, can refuse. WSL still goes through powershell.exe above.

_CLSID_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
_IID_SHELL_LINK_W = "{000214F9-0000-0000-C000-000000000046}"
_IID_PERSIST_FILE = "{0000010B-0000-0000-C000-000000000046}"
_KNOWN_FOLDERS = {
    "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Programs": "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}",
}
# Places in the interfaces' method tables (after IUnknown's QueryInterface, AddRef, Release).
_QUERY_INTERFACE, _RELEASE = 0, 2
_GET_DESCRIPTION, _SET_DESCRIPTION, _GET_WORKDIR, _SET_WORKDIR = 6, 7, 8, 9
_GET_ARGUMENTS, _SET_ARGUMENTS, _GET_ICON, _SET_ICON, _SET_PATH, _GET_PATH = 10, 11, 16, 17, 20, 3
_LOAD, _SAVE = 5, 6  # IPersistFile


class _Com:
    """The calls this module needs from a COM interface pointer, through ctypes alone."""

    def __init__(self, pointer):
        self.pointer = pointer

    def call(self, index: int, *args, types=()):
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        function = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])
        return function(self.pointer, *args)

    def release(self) -> None:
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[_RELEASE])(self.pointer)


def _guid(text: str):
    buffer = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(buffer))
    return buffer


class _ShellLink:
    """A Shell link (IShellLinkW and its IPersistFile) for one block of work on this thread."""

    def __enter__(self):
        ole32 = ctypes.oledll.ole32
        try:
            ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
            self.initialized = True
        except OSError:  # this thread's apartment was set otherwise; the Shell link works in it
            self.initialized = False
        self.link = self.file = None
        try:
            pointer = ctypes.c_void_p()
            ole32.CoCreateInstance(
                ctypes.byref(_guid(_CLSID_SHELL_LINK)),
                None,
                1,  # CLSCTX_INPROC_SERVER
                ctypes.byref(_guid(_IID_SHELL_LINK_W)),
                ctypes.byref(pointer),
            )
            self.link = _Com(pointer)
            file = ctypes.c_void_p()
            self.link.call(
                _QUERY_INTERFACE,
                ctypes.byref(_guid(_IID_PERSIST_FILE)),
                ctypes.byref(file),
                types=(ctypes.c_void_p, ctypes.c_void_p),
            )
            self.file = _Com(file)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc) -> None:
        for interface in (self.file, self.link):
            if interface is not None:
                interface.release()
        if self.initialized:
            ctypes.oledll.ole32.CoUninitialize()

    def set(self, index: int, text: str) -> None:
        self.link.call(index, text, types=(ctypes.c_wchar_p,))

    def get(self, index: int, *more, types=()) -> str:
        buffer = ctypes.create_unicode_buffer(1024)
        self.link.call(
            index, buffer, len(buffer), *more, types=(ctypes.c_wchar_p, ctypes.c_int, *types)
        )
        return buffer.value


def write_lnk_here(link: str, target: str, arguments: str, workdir: str, icon: str) -> None:
    """A Windows .lnk file, written through the Shell's link object in this process."""
    with _ShellLink() as shell:
        shell.set(_SET_PATH, target)
        shell.set(_SET_ARGUMENTS, arguments)
        shell.set(_SET_WORKDIR, workdir)
        shell.set(_SET_DESCRIPTION, DESCRIPTION)
        shell.link.call(_SET_ICON, icon, 0, types=(ctypes.c_wchar_p, ctypes.c_int))
        shell.file.call(_SAVE, link, True, types=(ctypes.c_wchar_p, ctypes.c_int))


def read_lnk_here(link: str) -> dict[str, str | int]:
    """What a .lnk file holds, read back through the Shell's link object (for the tests)."""
    with _ShellLink() as shell:
        shell.file.call(_LOAD, link, 0, types=(ctypes.c_wchar_p, ctypes.c_ulong))  # STGM_READ
        index = ctypes.c_int()
        icon = shell.get(_GET_ICON, ctypes.byref(index), types=(ctypes.c_void_p,))
        return {
            # SLGP_RAWPATH: the path as stored, environment variables not expanded
            "target": shell.get(_GET_PATH, None, 4, types=(ctypes.c_void_p, ctypes.c_ulong)),
            "arguments": shell.get(_GET_ARGUMENTS),
            "workdir": shell.get(_GET_WORKDIR),
            "description": shell.get(_GET_DESCRIPTION),
            "icon": icon,
            "icon_index": index.value,
        }


def known_folders() -> dict[str, str]:
    """The Windows desktop and Start menu programs folders (also when the desktop is moved to
    OneDrive)."""
    found = {}
    for name, folder_id in _KNOWN_FOLDERS.items():
        path = ctypes.c_wchar_p()
        ctypes.oledll.shell32.SHGetKnownFolderPath(
            ctypes.byref(_guid(folder_id)), 0, None, ctypes.byref(path)
        )
        try:
            found[name] = path.value
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    return found


def make_windows() -> list[str]:
    python = base_python(windowless=True)
    # -I: the launcher's folder is not put on sys.path, so nothing there shadows the library.
    arguments = f'-I "{Path(launcher.__file__)}"'
    icon = str(ASSETS / "chembook3d.ico")
    made = []
    for folder in known_folders().values():
        link = folder.rstrip("\\") + f"\\{NAME}.lnk"
        write_lnk_here(link, str(python), arguments, str(launcher.REPO), icon)
        made.append(link)
    return made


def wsl_script(distro: str, python: str, script: str) -> str:
    """A VBScript that starts the launcher in WSL with wsl.exe's console window hidden."""

    def vbs(text: str) -> str:
        return text.replace('"', '""')

    command = f'wsl.exe -d "{distro}" -e "{python}" -I "{script}"'
    return (
        "' Chembook3D: starts the launcher inside WSL with no window (D107).\r\n"
        'Set shell = CreateObject("WScript.Shell")\r\n'
        f'shell.Run "{vbs(command)}", 0, False\r\n'
    )


def make_wsl() -> tuple[list[str], str | None]:
    exe = shutil.which("powershell.exe")
    distro = os.environ.get("WSL_DISTRO_NAME")
    if exe is None or not distro:
        raise ShortcutError("Windows' PowerShell cannot be reached from WSL (is interop on?)")
    folders = windows_folders(exe)
    win_folder = folders["LocalApplicationData"].rstrip("\\") + "\\Chembook3D"
    converted = subprocess.run(["wslpath", "-u", win_folder], capture_output=True, text=True)
    if converted.returncode != 0:
        raise ShortcutError(f"wslpath could not convert {win_folder}")
    here = Path(converted.stdout.strip())
    here.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / "chembook3d.ico", here / "chembook3d.ico")
    text = wsl_script(distro, str(base_python()), str(Path(launcher.__file__)))
    (here / "chembook3d-wsl.vbs").write_text(text, encoding="utf-16")  # with a BOM for wscript
    wscript = folders["System"].rstrip("\\") + "\\wscript.exe"
    made = windows_shortcuts(
        exe,
        wscript,
        f'"{win_folder}\\chembook3d-wsl.vbs"',
        win_folder,
        f"{win_folder}\\chembook3d.ico",
    )
    return made, shutil.which("explorer.exe")


# ---------- Linux ----------


def desktop_quote(arg: str) -> str:
    """One argument of a desktop entry's Exec key (Desktop Entry Specification)."""
    if arg and not any(c in arg for c in " \t\n\"'\\><~|&;$*?#()`"):
        return arg.replace("%", "%%")
    inner = "".join("\\" + c if c in '"`$\\' else c for c in arg)
    # The string escape (\\ for a backslash) applies before the quoting.
    return '"' + inner.replace("\\", "\\\\").replace("%", "%%") + '"'


def desktop_entry(python: str, script: str, repo: str, icon: str) -> str:
    command = " ".join(desktop_quote(a) for a in (python, "-I", script))
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.5\n"
        f"Name={NAME}\n"
        f"Comment={DESCRIPTION}\n"
        f"Exec={command}\n"
        f"Path={repo}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "StartupNotify=false\n"
        "Categories=Science;Chemistry;\n"
    )


def applications_dir() -> Path:
    data = os.environ.get("XDG_DATA_HOME", "").strip() or str(Path.home() / ".local" / "share")
    return Path(data) / "applications"


def make_linux(folder: Path | None = None) -> list[str]:
    folder = folder or applications_dir()
    folder.mkdir(parents=True, exist_ok=True)
    entry = folder / "chembook3d.desktop"
    text = desktop_entry(
        str(base_python()),
        str(Path(launcher.__file__)),
        str(launcher.REPO),
        str(ASSETS / "chembook3d.png"),
    )
    entry.write_text(text, encoding="utf-8")
    entry.chmod(0o755)
    update = shutil.which("update-desktop-database")
    if update:  # the menu picks it up sooner; not needed
        subprocess.run([update, str(folder)], capture_output=True)
    return [str(entry)]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="chembook3d shortcut",
        description="Create (or repair) the Chembook3D shortcut that starts the app without a "
        "terminal: it updates this checkout, rebuilds the interface when needed and opens the "
        "app in the browser; closing the browser stops it (D107).",
    )
    parser.parse_args(argv)
    if not (launcher.REPO / "pyproject.toml").is_file():
        sys.exit("The shortcut works from a git checkout of Chembook3D (see README.md).")
    uv = find_uv()
    if uv is None:
        sys.exit("uv was not found. Run this as `uv run chembook3d shortcut`.")
    browser = None
    try:
        if running_in_wsl():
            made, browser = make_wsl()
            where = "on the Windows desktop and in the Start menu (it starts it inside WSL)"
        elif sys.platform == "win32":
            made = make_windows()
            where = "on the desktop and in the Start menu"
        elif sys.platform.startswith("linux"):
            made = make_linux()
            where = "in the app menu"
        else:
            sys.exit(
                "Shortcuts are made on Windows, Linux and WSL only. On this system the launcher "
                f"can be run as: python3 -I {Path(launcher.__file__)}"
            )
    except (ShortcutError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"The shortcut could not be made: {exc}")
    settings = save_settings(launcher.config_dir(), uv, browser)
    for path in made:
        print(f"Created {path}")
    print(f"Saved the tools' locations in {settings}")
    print(
        f"Start Chembook3D with the {NAME} shortcut {where}. It updates this checkout, rebuilds "
        "the interface when needed and opens the app in your browser; closing the browser tab "
        "stops it. Run this command again if the shortcut stops working."
    )
