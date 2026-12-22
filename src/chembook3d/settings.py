"""App-wide settings and the recently opened list, kept in the user's config folder
(docs/spec/06 §3). Investigation-specific values live in the investigation's database."""

import json
import math
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

from platformdirs import user_config_dir

from chembook3d.thermochem import DEFAULT_CUTOFF, DEFAULT_TEMPERATURE

ENERGY_UNITS = ("kcal/mol", "kJ/mol", "eV", "hartree")  # P14; kcal/mol default (D28)
MAX_RECENT = 10
# D62: RMSD in Å after alignment. A step's results attach to a node only
# within GEOMETRY_TOLERANCE (ID-7); another node within DUPLICATE_TOLERANCE is flagged as a
# possible duplicate (ID-8).
GEOMETRY_TOLERANCE = 0.001
DUPLICATE_TOLERANCE = 0.05
CREST_COUNT = 10  # D34: the lowest N conformers of a CREST ensemble are ticked (A16)
# Hydrogens drawn in the 3D views and on structure-mode cards: all of them, only those not
# bonded to carbon (hydrides, O–H, N–H), or none.
HYDROGEN_MODES = ("all", "polar", "none")
# D84: colours of the steric maps, low to high (the difference map keeps blue–grey–red).
STERIC_COLOURS = ("blue", "green-yellow-red", "rainbow", "viridis", "grey")
# D185: the app's colours, light, dark or as the system prefers (the default). Exported figures,
# steric map images and the read-only copy stay light whatever is chosen.
THEMES = ("light", "dark", "system")
# D95: the standard state of G and G_qh, the 1 atm ideal gas of the files and the reference
# script (D57) or 1 mol/L, which adds RT ln(V_m / 1 L mol⁻¹) to each molecule.
STANDARD_STATES = ("1 atm", "1 M")
# D97, A44: suffixes taken off an output's file name before it is matched to a node label in a
# batch import (* and ? as in the file filter, D78).
BATCH_SUFFIXES = ("_SP*", "_freq", "_opt", "_irc")

# D106: how energy profiles are drawn, in the app and in the PNG and SVG saved from them. Each
# key takes one of the listed choices or a number within its bounds; "Screen" is the look
# before D106 and the default. `edge_tags` shows the "no TS" tag on a direct connection (D108).
PROFILE_CHOICES: dict[str, tuple[str, ...]] = {
    "font": ("system", "arial", "helvetica", "times"),
    "colours": ("branch", "colour-blind", "grey", "black"),
    "text": ("soft", "black"),
    "connector": ("straight", "curved"),
    "dash": ("solid", "dashed", "dotted", "by-pathway"),
    "value_position": ("above", "below", "hidden"),
    "name_position": ("below", "above", "bottom", "hidden"),  # bottom: along the x axis, D109
    "brackets": ("none", "round", "square"),
    "decimals": ("unit", "0", "1", "2", "3"),
    "legend": ("top-right", "top-left", "hidden"),
    "background": ("white", "none"),
}
PROFILE_NUMBERS: dict[str, tuple[float, float]] = {
    "width": (300, 4000),
    "height": (150, 3000),
    "font_size": (6, 32),
    "level_width": (6, 200),
    "level_thickness": (0.5, 12),
    "connector_width": (0.25, 8),
    "png_scale": (1, 8),
}
PROFILE_FLAGS = ("title", "grid", "y_axis", "step_names", "edge_tags")
PROFILE_PRESETS: dict[str, dict] = {
    "screen": {
        "width": 960,
        "height": 360,
        "font": "system",
        "font_size": 11,
        "colours": "branch",
        "text": "soft",
        "level_width": 60,
        "level_thickness": 3.5,
        "connector": "straight",
        "dash": "solid",
        "connector_width": 1.4,
        "value_position": "above",
        "name_position": "below",
        "brackets": "none",
        "decimals": "unit",
        "title": True,
        "legend": "top-right",
        "grid": True,
        "y_axis": True,
        "step_names": True,
        "edge_tags": True,
        "background": "white",
        "png_scale": 2,
    },
    "publication": {
        "width": 960,
        "height": 480,
        "font": "arial",
        "font_size": 12,
        "colours": "colour-blind",
        "text": "black",
        "level_width": 50,
        "level_thickness": 3,
        "connector": "curved",
        "dash": "solid",
        "connector_width": 1.5,
        "value_position": "above",
        "name_position": "below",
        "brackets": "none",
        "decimals": "1",
        "title": False,
        "legend": "top-left",
        "grid": False,
        "y_axis": True,
        "step_names": True,
        "edge_tags": True,
        "background": "none",
        "png_scale": 4,
    },
}


def config_dir() -> Path:
    override = os.environ.get("CHEMBOOK3D_CONFIG_DIR")
    return Path(override) if override else Path(user_config_dir("chembook3d", appauthor=False))


CONFIG_REFUSED = "Chembook's own settings folder is not read by these tools."


def _compared(path: Path) -> str:
    """`path` as compared: case ignored where the file system usually ignores it."""
    text = os.path.normcase(str(path))
    return text.casefold() if sys.platform == "darwin" else text


def inside_config(path: str | Path) -> bool:
    """Whether `path` is the config folder or inside it (D312b, A226-3), which holds the Saga
    login's token (`remote/keeper.json`) and the Claude panel's folders. Both sides are
    resolved, so a link, a junction or `..` into it counts too. A path that cannot be resolved
    is left to the caller, whose own read fails the same way."""
    try:
        target = _compared(Path(path).expanduser().resolve())
        config = _compared(config_dir().expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return False
    return target == config or target.startswith(config.rstrip(os.sep) + os.sep)


TIDY_ARROW_ROOM = 220
TIDY_ARROW_ROOM_RANGE = (40, 1000)
# D278e: the keeper logs out of a server after this many hours without use (A69), set on the
# Settings page only (no MCP tool), so Claude cannot lengthen its own login.
IDLE_HOURS = 24
IDLE_HOURS_RANGE = (1, 72)
SETTINGS_FILE = "settings.json"
# One change at a time: two requests loading, changing and saving would lose one's change.
_lock = threading.RLock()
_Result = TypeVar("_Result")


@dataclass
class Settings:
    energy_unit: str = "kcal/mol"
    recent: list[str] = field(default_factory=list)
    # D182: what the start page shows for each recent folder, by its path in `recent`: the
    # investigation's name, when it was last opened (UTC, ISO 8601) and its node and branch
    # counts, written when it is opened and refreshed when it is closed, so listing them never
    # opens a database. A folder opened by an older version has none of them.
    recent_info: dict[str, dict] = field(default_factory=dict)
    last_device: str = ""  # FR-FILE-02: origin device defaults to the last one used
    # D78: the import file browser starts in the folder a file was last picked from
    last_import_folder: str = ""
    geometry_tolerance: float = GEOMETRY_TOLERANCE
    duplicate_tolerance: float = DUPLICATE_TOLERANCE
    # D58: G_qh temperature (K) and cutoff (cm⁻¹); every G_qh value is shown with them.
    qh_temperature: float = DEFAULT_TEMPERATURE
    qh_cutoff: float = DEFAULT_CUTOFF
    standard_state: str = "1 atm"
    crest_count: int = CREST_COUNT
    hydrogens: str = "all"
    steric_colours: str = "blue"
    # D209: room between two boxes an arrow joins when Tidy uses springs (px, D207/D208)
    tidy_arrow_room: int = TIDY_ARROW_ROOM
    # D278e: hours without use before the keeper logs out of a server (A69)
    idle_hours: int = IDLE_HOURS
    theme: str = "system"
    batch_suffixes: list[str] = field(default_factory=lambda: list(BATCH_SUFFIXES))
    profile_style: dict = field(default_factory=lambda: dict(PROFILE_PRESETS["screen"]))


def clean_profile_style(data: object) -> dict:
    """A full profile style (D106) from `data`: each known key with a valid value is kept (a
    number is clamped to its bounds), every other key takes the "Screen" default."""
    data = data if isinstance(data, dict) else {}
    style = dict(PROFILE_PRESETS["screen"])
    for key, choices in PROFILE_CHOICES.items():
        if data.get(key) in choices:
            style[key] = data[key]
    for key, (low, high) in PROFILE_NUMBERS.items():
        value = data.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool) and value == value:
            value = min(high, max(low, value))
            style[key] = round(value) if key in ("width", "height", "png_scale") else value
    for key in PROFILE_FLAGS:
        if isinstance(data.get(key), bool):
            style[key] = data[key]
    return style


RECENT_COUNTS = ("nodes", "branches")


def clean_recent_info(data: object, recent: list[str]) -> dict[str, dict]:
    """The start page's details of the recent folders (D182) from `data`: only folders still in
    `recent`, and in each only the known fields with valid values (a settings file from before
    D182 has none, and its folders show without them)."""
    data = data if isinstance(data, dict) else {}
    cleaned: dict[str, dict] = {}
    for path in recent:
        entry = data.get(path)
        if not isinstance(entry, dict):
            continue
        info: dict = {}
        if isinstance(entry.get("name"), str) and entry["name"].strip():
            info["name"] = entry["name"]
        opened = entry.get("opened")
        if isinstance(opened, str):
            try:
                when = datetime.fromisoformat(opened)
            except ValueError:
                pass
            else:
                info["opened"] = (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()
        for key in RECENT_COUNTS:
            value = entry.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                info[key] = value
        if info:
            cleaned[path] = info
    return cleaned


def _path() -> Path:
    return config_dir() / SETTINGS_FILE


def clean_idle_hours(value: object) -> int:
    """D278e: the login time from a settings file, a whole number of hours kept within
    IDLE_HOURS_RANGE; anything but a number is the default (A69)."""
    if not isinstance(value, int | float) or isinstance(value, bool) or value != value:
        return IDLE_HOURS
    low, high = IDLE_HOURS_RANGE
    return round(min(high, max(low, value)))


def idle_hours(folder: Path) -> int:
    """D278e: the login time saved in the app's settings in the config folder `folder`, read
    by the keeper at each idle check so a change applies to logins already made."""
    try:
        data = json.loads((folder / SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return IDLE_HOURS
    return clean_idle_hours(data.get("idle_hours") if isinstance(data, dict) else None)


def _retried(action: Callable[[], _Result]) -> _Result:
    """Run a file operation, trying again while Windows refuses it because another thread or
    process has the file open for a moment."""
    for pause in (0.01, 0.02, 0.04, 0.08):
        try:
            return action()
        except PermissionError:
            time.sleep(pause)
    return action()


def _read() -> dict:
    """What the settings file holds, {} when there is none. ValueError when its contents are
    not settings; an OSError when it cannot be read."""
    try:
        data = json.loads(_retried(lambda: _path().read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("The settings file does not hold a JSON object")
    return data


def load() -> Settings:
    """The saved settings; the defaults when there are none or the file's contents are unusable
    (the file is then left as it is until the next save)."""
    try:
        data = _read()
    except ValueError:
        return Settings()
    settings = Settings()
    if data.get("energy_unit") in ENERGY_UNITS:
        settings.energy_unit = data["energy_unit"]
    if isinstance(data.get("recent"), list):
        settings.recent = [p for p in data["recent"] if isinstance(p, str)][:MAX_RECENT]
    settings.recent_info = clean_recent_info(data.get("recent_info"), settings.recent)
    for key in ("last_device", "last_import_folder"):
        if isinstance(data.get(key), str):
            setattr(settings, key, data[key])
    for key in ("geometry_tolerance", "duplicate_tolerance", "qh_temperature"):
        value = data.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool) and 0 < value < math.inf:
            setattr(settings, key, float(value))
    count = data.get("crest_count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 1:
        settings.crest_count = count
    if data.get("hydrogens") in HYDROGEN_MODES:
        settings.hydrogens = data["hydrogens"]
    if data.get("standard_state") in STANDARD_STATES:
        settings.standard_state = data["standard_state"]
    if data.get("steric_colours") in STERIC_COLOURS:
        settings.steric_colours = data["steric_colours"]
    room = data.get("tidy_arrow_room")
    if isinstance(room, int | float) and not isinstance(room, bool) and room == room:
        low, high = TIDY_ARROW_ROOM_RANGE
        settings.tidy_arrow_room = round(min(high, max(low, room)))
    if "idle_hours" in data:
        settings.idle_hours = clean_idle_hours(data["idle_hours"])
    if data.get("theme") in THEMES:
        settings.theme = data["theme"]
    suffixes = data.get("batch_suffixes")
    if isinstance(suffixes, list) and all(isinstance(s, str) for s in suffixes):
        settings.batch_suffixes = [s.strip() for s in suffixes if s.strip()]
    if "profile_style" in data:
        settings.profile_style = clean_profile_style(data["profile_style"])
    cutoff = data.get("qh_cutoff")
    if isinstance(cutoff, int | float) and not isinstance(cutoff, bool) and 0 <= cutoff < math.inf:
        settings.qh_cutoff = float(cutoff)
    return settings


def save(settings: Settings) -> None:
    """Replace the settings file in one step, so a reader or a crash never finds half of it. A
    file with unusable contents is kept as settings.json.unreadable; one that cannot be read
    at all is not written over (the OSError is raised)."""
    with _lock:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _read()
        except ValueError:
            _retried(lambda: os.replace(path, path.with_name(f"{SETTINGS_FILE}.unreadable")))
        temporary = path.with_name(f"{SETTINGS_FILE}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
            _retried(lambda: os.replace(temporary, path))
        finally:
            temporary.unlink(missing_ok=True)


def update(change: Callable[[Settings], object]) -> Settings:
    """Load, apply `change` and save as one step, and return the settings. A `change` that
    returns False had nothing to change, and nothing is saved."""
    with _lock:
        settings = load()
        if change(settings) is not False:
            save(settings)
        return settings


def _details(name: str | None, nodes: int | None, branches: int | None) -> dict:
    found = {"name": name, "nodes": nodes, "branches": branches}
    return {key: value for key, value in found.items() if value is not None}


def remember_recent(
    folder: Path, name: str | None = None, nodes: int | None = None, branches: int | None = None
) -> None:
    """Put a folder that was just opened first in the recent list, with its details (D182)."""
    path = str(Path(folder).resolve())

    def change(settings: Settings) -> None:
        settings.recent = [path] + [p for p in settings.recent if p != path]
        settings.recent = settings.recent[:MAX_RECENT]
        info = settings.recent_info.get(path, {}) | _details(name, nodes, branches)
        info["opened"] = datetime.now(UTC).isoformat()
        merged = settings.recent_info | {path: info}
        settings.recent_info = clean_recent_info(merged, settings.recent)

    update(change)


def refresh_recent(
    folder: Path, name: str | None = None, nodes: int | None = None, branches: int | None = None
) -> None:
    """D182: an investigation being closed updates its name and counts in the recent list,
    keeping its place and the time it was opened; a folder no longer listed is left out."""
    path = str(Path(folder).resolve())

    def change(settings: Settings) -> bool:
        if path not in settings.recent:
            return False
        info = settings.recent_info.get(path, {}) | _details(name, nodes, branches)
        merged = settings.recent_info | {path: info}
        settings.recent_info = clean_recent_info(merged, settings.recent)
        return True

    update(change)


def keep_recent(folder: Path, name: str | None = None) -> None:
    """D235: a playground being opened keeps its original on the recent list, where the start
    page shows it: added first when missing, else left where it is with its details."""
    path = str(Path(folder).resolve())

    def change(settings: Settings) -> bool:
        if path in settings.recent:
            return False
        settings.recent = ([path] + settings.recent)[:MAX_RECENT]
        info = settings.recent_info.get(path, {}) | _details(name, None, None)
        merged = settings.recent_info | {path: info}
        settings.recent_info = clean_recent_info(merged, settings.recent)
        return True

    update(change)


def forget_recent(path: str) -> None:
    """D229: take a folder off the recent list, by its path exactly as the list holds it; the
    folder itself is never touched."""

    def change(settings: Settings) -> None:
        settings.recent = [p for p in settings.recent if p != path]
        settings.recent_info = clean_recent_info(settings.recent_info, settings.recent)

    update(change)


def missing_recent(recent: list[str], db_name: str) -> list[str]:
    """D229: the recent folders that no longer hold an investigation (the folder or its
    database is gone), found by looking for the file only, never by opening it."""
    missing = []
    for path in recent:
        try:
            found = (Path(path) / db_name).is_file()
        except OSError:
            found = False
        if not found:
            missing.append(path)
    return missing


def remember_import_folder(folder: Path) -> None:
    update(lambda settings: setattr(settings, "last_import_folder", str(folder)))


def import_folder(settings: Settings) -> str:
    """The folder to start the import file browser in, or "" (the home folder) when none was
    used yet or it no longer exists (D78)."""
    folder = settings.last_import_folder
    return folder if folder and Path(folder).is_dir() else ""
