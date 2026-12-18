"""D306: standing rules the person sets in advance for one D303 exception (05 §9, "Standing
approvals for exceptions"; A223).

A rule approves only taking the top of a running Saga scan that has clearly passed it
(`KIND`, D303d). It is the person's alone: the routes that set and end it take the app's own
page only (`api/standing_rules.py`, NOT_OFFERED in tests/test_mcp.py); Claude can list rules but
never set, widen, extend or renew one.

Rules are kept per investigation in `standing-rules/<investigation uuid>.json` in the app's
config folder, beside this computer's last looks at Saga attempts (`saga-local.json`; the
attempt records themselves are in the investigation, D320a), together with the
investigation's folder: a rule applies only in that folder.
They are not in the investigation's database, so a playground made from it (its own uuid), a
read-only copy, a merge and Git sync never carry them; turning a playground into its own
investigation (D236) forgets its rules (`forget`, from `playgrounds.detach`).

A use is counted when the app approves on the rule (`claim`, under one lock with the check
that a use is left), so two asks cannot both take the last use; when the approval then does
nothing on Saga (the scan has not clearly passed its top, or the helper refused), the use is
given back (`release`).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FOLDER = "standing-rules"
KIND = "scan_top_clear"  # D306a: a running scan past a clear top (D303d)
CHOICES = ("stop", "keep_running")  # D306b, the values of hpc_jobs.SCAN_TOP_CHOICES
DEFAULT_CHOICE = "stop"
DEFAULT_HOURS = 24  # D306e
MAX_HOURS = 7 * 24
DEFAULT_USES = 2  # D306e
MAX_USES = 10  # A223
KEPT = 50  # rules kept per investigation, the oldest ended ones dropped first
SET_BY = "the person"
HEX32 = re.compile(r"[0-9a-f]{32}")
NOTICE_HOURS = 24  # the panel's notice names a use this recent

_lock = threading.Lock()


class RuleError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _path(investigation_id: str) -> Path:
    from chembook3d.remote import servers

    if not isinstance(investigation_id, str) or not re.fullmatch(r"[0-9A-Za-z-]{1,64}",
                                                                 investigation_id):  # fmt: skip
        raise RuleError("This investigation has no ID, so it cannot have standing rules.")
    return servers.folder() / FOLDER / f"{investigation_id}.json"


def _load(investigation_id: str, folder: Path | str) -> list[dict]:
    """The investigation's rules, or none when it is kept for another folder (a copy)."""
    try:
        data = json.loads(_path(investigation_id).read_text("utf-8"))
    except FileNotFoundError:
        return []
    if str(data.get("folder")) != str(folder):
        return []
    return list(data.get("rules", []))


def _save(investigation_id: str, folder: Path | str, rules: list[dict]) -> None:
    path = _path(investigation_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"folder": str(folder), "rules": rules}, stream)
        os.replace(name, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def state(rule: dict, now: datetime | None = None) -> str:
    """active, ended (by the person), expired or used_up."""
    now = now or _now()
    if rule.get("ended_at"):
        return "ended"
    if now >= _when(rule["expires_at"]):
        return "expired"
    if len(rule["uses"]) >= rule["uses_allowed"]:
        return "used_up"
    return "active"


def _out(rule: dict, now: datetime) -> dict:
    return {**rule, "state": state(rule, now), "uses_left": max(0, rule["uses_allowed"] -
                                                                 len(rule["uses"]))}  # fmt: skip


def rules(investigation_id: str, folder: Path | str) -> list[dict]:
    """Every rule kept for the investigation, newest first, each with its state."""
    now = _now()
    with _lock:
        found = _load(investigation_id, folder)
    return [_out(r, now) for r in reversed(found)]


def create(
    investigation_id: str,
    folder: Path | str,
    *,
    choice: str = DEFAULT_CHOICE,
    hours: int = DEFAULT_HOURS,
    uses: int = DEFAULT_USES,
) -> dict:
    """D306: a new rule, set by the person on the app's page. One active rule at a time."""
    if choice not in CHOICES:
        raise RuleError("Choose 'stop' or 'keep_running' for the scan (D306b).")
    if type(hours) is not int or not 1 <= hours <= MAX_HOURS:
        raise RuleError(f"A rule lasts from 1 to {MAX_HOURS} hours (D306e).")
    if type(uses) is not int or not 1 <= uses <= MAX_USES:
        raise RuleError(f"A rule allows from 1 to {MAX_USES} uses (D306e, A223).")
    now = _now()
    with _lock:
        found = _load(investigation_id, folder)
        if any(state(r, now) == "active" for r in found):
            raise RuleError("A standing rule is active already; end it first.")
        rule = {
            "id": secrets.token_hex(16),
            "kind": KIND,
            "choice": choice,
            "created_at": stamp(now),
            "created_by": SET_BY,
            "expires_at": stamp(now + timedelta(hours=hours)),
            "uses_allowed": uses,
            "uses": [],
            "ended_at": None,
            "ended_by": None,
        }
        found.append(rule)
        while len(found) > KEPT:
            old = next((r for r in found if state(r, now) != "active"), None)
            if old is None:
                break
            found.remove(old)
        _save(investigation_id, folder, found)
    return _out(rule, now)


def end(investigation_id: str, folder: Path | str, rule_id: str) -> dict:
    """The person ends a rule; ending one that is over already changes nothing."""
    now = _now()
    with _lock:
        found = _load(investigation_id, folder)
        rule = next((r for r in found if r["id"] == rule_id), None)
        if rule is None:
            raise KeyError(rule_id)
        if not rule["ended_at"]:
            rule["ended_at"] = stamp(now)
            rule["ended_by"] = SET_BY
            _save(investigation_id, folder, found)
    return _out(rule, now)


def claim(investigation_id: str | None, folder: Path | str, use: dict) -> tuple[dict, int] | None:
    """D306: the active rule and the number of the use it gives `use` (its confirmation,
    attempt, ...), counted at once; None when no rule applies (the dialog is shown)."""
    if not investigation_id:
        return None
    now = _now()
    with _lock:
        try:
            found = _load(investigation_id, folder)
        except RuleError:
            return None
        rule = next((r for r in found if state(r, now) == "active"), None)
        if rule is None:
            return None
        number = len(rule["uses"]) + 1
        rule["uses"].append({**use, "use": number, "at": stamp(now), "state": "reserved"})
        _save(investigation_id, folder, found)
    return _out(rule, now), number


def _use(found: list[dict], rule_id: str, confirmation: str) -> tuple[dict, dict] | None:
    rule = next((r for r in found if r["id"] == rule_id), None)
    if rule is None:
        return None
    entry = next((u for u in rule["uses"] if u.get("confirmation") == confirmation), None)
    return None if entry is None else (rule, entry)


def held(investigation_id: str, folder: Path | str, rule_id: str, confirmation: str) -> dict:
    """The rule a confirmation claimed a use of, checked again: not ended, not expired, and
    the use is still that confirmation's."""
    now = _now()
    with _lock:
        found = _load(investigation_id, folder)
        pair = _use(found, rule_id, confirmation)
    if pair is None:
        raise RuleError(f"Rule {rule_id} gave no use to this request.")
    rule, entry = pair
    if entry["state"] != "reserved":
        raise RuleError(f"Rule {rule_id}: this use was made already.")
    if rule.get("ended_at"):
        raise RuleError(f"Rule {rule_id} was ended by the person.")
    if now >= _when(rule["expires_at"]):
        raise RuleError(f"Rule {rule_id} has expired.")
    return _out(rule, now)


def release(investigation_id: str, folder: Path | str, rule_id: str, confirmation: str) -> None:
    """Give a use back: the approval did nothing on Saga, so no use is counted."""
    with _lock:
        found = _load(investigation_id, folder)
        pair = _use(found, rule_id, confirmation)
        if pair is None or pair[1]["state"] != "reserved":
            return
        rule, entry = pair
        rule["uses"].remove(entry)
        for number, other in enumerate(rule["uses"], start=1):
            other["use"] = number
        _save(investigation_id, folder, found)


def record_use(
    investigation_id: str, folder: Path | str, rule_id: str, confirmation: str, **done: Any
) -> None:
    """D306f: what the use did, in the rule's list of uses."""
    with _lock:
        found = _load(investigation_id, folder)
        pair = _use(found, rule_id, confirmation)
        if pair is None:
            return
        pair[1].update(done, state="used")
        _save(investigation_id, folder, found)


def notice(investigation_id: str | None, folder: Path | str) -> str | None:
    """D306f: one line for the Claude panel on the latest use in the last day, or None."""
    if not investigation_id:
        return None
    now = _now()
    try:
        with _lock:
            found = _load(investigation_id, folder)
    except RuleError:
        return None
    latest = None
    for rule in found:
        for use in rule["uses"]:
            if use.get("state") != "used":
                continue
            if now - _when(use["at"]) > timedelta(hours=NOTICE_HOURS):
                continue
            if latest is None or use["at"] >= latest[1]["at"]:
                latest = (rule, use)
    if latest is None:
        return None
    rule, use = latest
    node = use.get("node_label") or use.get("node_id") or "a node"
    return (
        f"Standing rule {rule['id'][:8]} approved a scan top for {node} at {use['at']} "
        f"(use {use['use']} of {rule['uses_allowed']}): {use.get('done', '')}"
    ).rstrip(": ")


def forget(investigation_id: str | None) -> None:
    """D306d: a playground made its own investigation does not keep its rules."""
    if not investigation_id:
        return
    with _lock:
        try:
            _path(investigation_id).unlink(missing_ok=True)
        except RuleError:
            return


# ---------- D306a: a clear top, read by the app itself from the scan's own output ----------

COMPLETED = b"\n Optimization completed"  # also "... on the basis of negligible forces."


def converged_part(data: bytes) -> bytes:
    """A running output up to the end of its last converged point's line, as the helper cuts
    a snapshot (saga_prepare.converged_part)."""
    at = data.rfind(COMPLETED)
    if at < 0:
        return data
    end = data.find(b"\n", at + 1)
    return data if end < 0 else data[: end + 1]


def scan_points(data: bytes) -> list[tuple[int, float]]:
    """The converged points of the relaxed scan step in a running Gaussian output, in order,
    read with the app's own parser; [] when there is no readable scan."""
    from chembook3d.parsers import gaussian

    text = converged_part(data).decode("utf-8", errors="replace").replace("\r\n", "\n")
    try:
        parsed = gaussian.parse(text)
    except (ValueError, IndexError, KeyError):
        return []
    scans = [s for s in parsed.steps if s.scan]
    if not scans:
        return []
    step = scans[-1]
    points: dict[int, float] = {}
    for index in step.converged_geometries:
        point = step.geometry_points[index] if index < len(step.geometry_points) else None
        energy = step.geometry_energies[index] if index < len(step.geometry_energies) else None
        if point is not None and energy is not None:
            points[point] = energy
    return sorted(points.items())


def clear_top(points: list[tuple[int, float]]) -> int | None:
    """D306a: the point of a clear top, or None. The converged points must run 1, 2, 3, ...
    without a gap; the highest must be higher than every other point and not the first, and
    the two points after it must be converged and each lower than the one before."""
    if len(points) < 4 or [p for p, _ in points] != list(range(1, len(points) + 1)):
        return None
    energies = [e for _, e in points]
    highest = max(range(len(energies)), key=lambda n: energies[n])
    if any(e >= energies[highest] for n, e in enumerate(energies) if n != highest):
        return None
    if highest == 0 or highest + 2 >= len(energies):
        return None
    if not energies[highest + 2] < energies[highest + 1] < energies[highest]:
        return None
    return points[highest][0]
