"""Archive to long-term storage (D315, A229): the script generator, and one archive run end to
end on this computer: the plan from the outputs' folders, the generated script run with the
real bash and rsync on a temporary "cluster", its report read back and applied, the apply
undone, and a run to another host with ssh stood in for by a stub. The keeper's side (listing,
creating the script, sending outputs, the report's OSC) is in tests/test_remote.py."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from chembook3d.models import ArchiveRecord, ArchiveRun, HistoryEntry, SourceFile
from chembook3d.remote.servers import Server
from chembook3d.services import archive, archive_script
from tests import gaussian_text

FORBIDDEN = re.compile(r"\b(rm|mv|chmod|chown|ln|truncate|unlink|rmdir|cp)\b")
HOSTILE = 'ts1_ it\'s $HOME `x` -n "q" ø.txt'
SAGA = Server(id="saga", name="Saga", host="saga.sigma2.no")
ATTEMPT = "node-" + "a1" * 16


def test_the_script_quotes_every_name_and_holds_nothing_that_deletes():
    entries = [
        archive_script.Entry("Top/N/-job", f"/w/{name}", f"Top/N/-job/{name}")
        for name in (HOSTILE, "-rf", "a'b", "$(touch x)", "Ünïcødé ✓.log")
    ]
    spec = archive_script.Spec(
        "0123456789abcdef", 7, "Ru\nrm -rf /", "/nird/NS1", "Top", "20261215", entries
    )
    text = archive_script.script(spec)
    body = text[text.index("set -euo pipefail") :]
    assert "set -o noclobber" in body and "rsync -a --ignore-existing" in body
    # The commands, without comments and the quoted data (the names' "rm -rf" is only data)
    code = re.sub(
        r"'[^']*'", "''", "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    )
    assert FORBIDDEN.findall(code) == []
    assert "\nrm -rf /" not in text  # the name's new line cannot end its comment
    assert '# Chembook3D archive script: run 7 of the investigation "Ru rm -rf /"' in text
    assert "  '/w/ts1_ it'\\''s $HOME `x` -n \"q\" ø.txt'\n" in text
    assert re.search(r"(?<![\d&])>(?!>| /dev/null)\s*\"\$", body)  # only new files with >
    for bad in ("a\nb", "a\tb"):
        with pytest.raises(ValueError):
            archive_script.script(
                archive_script.Spec(
                    "0123456789abcdef", 1, "R", "/a", "T", "20261215",
                    [archive_script.Entry("T/j", f"/w/{bad}", "T/j/x")],
                )
            )  # fmt: skip
    with pytest.raises(ValueError):
        archive_script.script(
            archive_script.Spec("0123456789abcdef", 1, "R", "/a", "T", "20261215",
                                [archive_script.Entry("T/j", "/w/x", "T/../x")])
        )  # fmt: skip
    for text, expected in (
        ("/nird/datapeak/NS1234K/", ("/nird/datapeak/NS1234K", None)),
        ("me@store.example.org:/archive", ("/archive", "me@store.example.org")),
    ):
        found = archive.parse_location(text)
        assert (found.path, found.host) == expected
    for bad in ("relative/path", "/", "/a/../b", "host:relative", "-oProxy=x:/a"):
        with pytest.raises(archive.ArchiveError):
            archive.parse_location(bad)
    assert archive.part("..", "d") == "d" and archive.part("-x [1]*", "d") == "_x _1__"


# ---------- one run end to end (Linux: bash and rsync) ----------

needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("rsync") is None or shutil.which("bash") is None,
    reason="the archive script runs on the Linux login nodes; it needs bash and rsync",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _import(client, name: str, text: str, node_id: str, device: str, origin: str) -> None:
    params = {"filename": name, "node_id": node_id}
    plan = client.post("/api/imports", params=params, content=text.encode())
    assert plan.status_code == 200, plan.text
    body = {"target_node_id": node_id, "origin_device": device, "origin_path": origin}
    response = client.post(f"/api/imports/{plan.json()['token']}/commit", json=body)
    assert response.status_code == 200, response.text


def _listings(collected: archive.Collected) -> archive.Listings:
    """What the keeper's `list` gives, from this computer's files."""

    def listed(path: Path) -> archive.Listed:
        return archive.Listed(str(path), path.stat().st_size, path.is_symlink())

    flat, whole = collected.folders()
    found: archive.Listings = {}
    for folder in flat:
        found[folder] = [listed(p) for p in Path(folder).iterdir() if p.is_file()]
    for folder in whole:
        found[folder] = [listed(p) for p in Path(folder).rglob("*") if p.is_file()]
    return found


def _run(client, location: str, sessions, folder) -> tuple[ArchiveRun, archive.Plan]:
    with sessions.begin() as session:
        collected = archive.collect(session, folder, SAGA, [SAGA], archive.parse_location(location))
        found = archive.plan(session, collected, _listings(collected))
        run = ArchiveRun(token="t0k3n" * 4, server_id="saga", location=location)
        run.plan = found.stored()
        session.add(run)
        session.flush()
        text = archive_script.script(archive.spec(session, run, "Test"))
        session.expunge(run)
    return run, found, text


def _execute(script: Path, text: str, env=None) -> str:
    if not script.exists():
        script.write_text(text, encoding="utf-8")
    done = subprocess.run(
        ["bash", script.name], cwd=script.parent, capture_output=True, text=True, env=env
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _apply(sessions, run_id: int, report: Path) -> list[archive.Checked]:
    with sessions.begin() as session:
        run = session.get(ArchiveRun, run_id)
        checked = archive.check(
            session, run, archive.parse_report(report.read_text(encoding="utf-8"), run)
        )
        archive.apply(session, run, SAGA, checked)
        return checked


def _origins(sessions) -> dict[str, tuple[str, str]]:
    with sessions() as session:
        return {
            s.original_name: (s.origin_device, s.origin_path)
            for s in session.scalars(select(SourceFile))
        }


@needs_bash
def test_an_archive_run_copies_checks_applies_and_is_undone(open_client, tmp_path):
    client = open_client
    investigation = client.app.state.investigation
    sessions, folder = investigation.sessions, investigation.folder
    work = tmp_path / "cluster" / "work"
    attempt = tmp_path / "cluster" / "pilot" / ATTEMPT
    (attempt / "submission").mkdir(parents=True)
    work.mkdir()
    water = gaussian_text.WATER
    ts = gaussian_text.opt_freq(water, water).replace(
        " Gaussian 16:", " %chk=ts1-dz\n Gaussian 16:", 1
    )
    files = {
        work / "ts1.log": ts,
        work / "ts1.gjf": "#P B3LYP Opt\n",
        work / HOSTILE: "odd name\n",
        work / "ts1-dz.chk": "checkpoint\n",
        work / "notes.txt": "mine\n",
        work / "ts1_sp.log": gaussian_text.single_point(water),
        work / "ts1_sp.chk": "sp checkpoint\n",
        attempt / "submission" / "water.out": gaussian_text.opt_freq(water, water, -76.41),
        attempt / "submission" / "water.gjf": "#P Opt\n",
        attempt / "log.txt": "wrapper log\n",
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")
    (work / "ts1.lnk").symlink_to(work / "notes.txt")
    ts_node = client.post("/api/nodes", json={"label": "TS 1"}).json()["id"]
    water_node = client.post("/api/nodes", json={"label": "Water"}).json()["id"]
    for path in (work / "ts1.log", work / "ts1_sp.log"):
        _import(client, path.name, files[path], ts_node, "Saga", f"saga:{path}")
    helper = attempt / "submission" / "water.out"
    _import(client, "water.out", files[helper], water_node, "Saga", f"saga:{helper}")
    pc = gaussian_text.single_point(water, energy=-76.5)
    _import(client, "water_sp.log", pc, water_node, "laptop", "C:\\Users\\me\\water_sp.log")
    with sessions.begin() as session:  # the same file imported again (as IRC end points are)
        first = session.scalars(select(SourceFile).where(SourceFile.original_name == "water.out"))
        first = first.one()
        session.add(
            SourceFile(
                **{c: getattr(first, c) for c in ("stored_path", "origin_device", "origin_path")},
                original_name="water-again.out",
                checksum=first.checksum,
                size=first.size,
            )
        )

    nird = tmp_path / "nird" / "NS1234K"
    nird.mkdir(parents=True)
    home = tmp_path / "cluster" / "home"
    home.mkdir()
    run, found, text = _run(client, str(nird), sessions, folder)
    jobs = {j.folder: j for j in found.jobs}
    assert sorted(jobs) == [
        "Test/TS 1/ts1",
        "Test/TS 1/ts1_sp",
        f"Test/Water/{ATTEMPT}",
        "Test/Water/water_sp",
    ]
    assert {(f.name, f.why) for f in jobs["Test/TS 1/ts1"].files} == {
        ("ts1.log", "output"),
        ("ts1.gjf", "sibling"),
        (HOSTILE, "sibling"),
        ("ts1-dz.chk", "checkpoint"),  # named by %chk, without its .chk
    }
    assert [c.path for c in jobs["Test/TS 1/ts1"].choices] == [str(work / "notes.txt")]
    assert any("ts1.lnk" in w and "link" in w for w in jobs["Test/TS 1/ts1"].warnings)
    assert {f.name for f in jobs[f"Test/Water/{ATTEMPT}"].files} == {
        "log.txt",
        "submission/water.gjf",
        "submission/water.out",
    }
    assert len(jobs[f"Test/Water/{ATTEMPT}"].outputs) == 2  # one file, both outputs
    assert [(f.source, f.expected) for f in jobs["Test/Water/water_sp"].files] == [
        ("-", hashlib.sha256(pc.encode()).hexdigest())
    ]

    # A different file where one goes, the same file where another goes, the PC output sent
    # (as the keeper's `place` does); after the plan a sibling becomes a link.
    top = nird / "Test"
    (top / "TS 1" / "ts1").mkdir(parents=True)
    (top / "TS 1" / "ts1" / "ts1.gjf").write_text("someone else's\n", encoding="utf-8")
    (top / "Water" / ATTEMPT).mkdir(parents=True)
    (top / "Water" / ATTEMPT / "log.txt").write_text("wrapper log\n", encoding="utf-8")
    (top / "Water" / "water_sp").mkdir()
    (top / "Water" / "water_sp" / "water_sp.log").write_text(pc, encoding="utf-8")
    (work / "ts1_sp.chk").unlink()
    (work / "ts1_sp.chk").symlink_to(work / "notes.txt")

    script = home / archive.script_name("Test", run.id, run.created_at)
    out = _execute(script, text)
    report = home / f"{script.stem}.report.tsv"
    statuses = {
        line.destination: line.status
        for line in archive.parse_report(report.read_text(encoding="utf-8"), run)
    }
    assert statuses == {
        "Test/TS 1/ts1/ts1.log": "copied",
        "Test/TS 1/ts1/ts1.gjf": "conflict",
        f"Test/TS 1/ts1/{HOSTILE}": "copied",
        "Test/TS 1/ts1/ts1-dz.chk": "copied",
        "Test/TS 1/ts1_sp/ts1_sp.log": "copied",
        "Test/TS 1/ts1_sp/ts1_sp.chk": "link",
        f"Test/Water/{ATTEMPT}/log.txt": "present",
        f"Test/Water/{ATTEMPT}/submission/water.gjf": "copied",
        f"Test/Water/{ATTEMPT}/submission/water.out": "copied",
        "Test/Water/water_sp/water_sp.log": "present",
    }
    assert "conflict: Test/TS 1/ts1/ts1.gjf" in out and f"Report: {report}" in out
    assert "Nothing was deleted, moved or overwritten." in out
    assert out.endswith(f"\x1b]1337;ArchiveReport={report}\x07")
    assert (top / "TS 1" / "ts1" / "ts1.gjf").read_text() == "someone else's\n"
    assert _sha(top / "TS 1" / "ts1" / HOSTILE) == _sha(work / HOSTILE)
    index = (top / f"index-{run.created_at:%Y%m%d}-{run.id}.tsv").read_text(encoding="utf-8")
    assert "Water\toptimization step 1 " in index and str(helper) in index
    assert (
        top / f"report-{run.created_at:%Y%m%d}-{run.id}.tsv"
    ).read_bytes() == report.read_bytes()

    # Again: nothing is copied or changed, and a second report beside the first.
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in nird.rglob("*") if p.is_file()}
    _execute(script, text)
    report2 = home / f"{script.stem}.report-2.tsv"
    again = archive.parse_report(report2.read_text(encoding="utf-8"), run)
    assert {line.status for line in again} == {"present", "conflict", "link"}
    assert {p: v for p, v in before.items()} == {
        p: (p.stat().st_mtime_ns, p.read_bytes())
        for p in nird.rglob("*")
        if p.is_file() and p in before
    }
    assert archive.report_number(script.stem, report2.name) == 2

    # Apply: the two jobs with every file good; the others stay with the reason.
    original = _origins(sessions)
    checked = {c.folder: c for c in _apply(sessions, run.id, report2)}
    assert {f: c.state for f, c in checked.items()} == {
        "Test/TS 1/ts1": "skipped",
        "Test/TS 1/ts1_sp": "skipped",
        f"Test/Water/{ATTEMPT}": "ready",
        "Test/Water/water_sp": "ready",
    }
    assert "ts1.gjf: conflict" in checked["Test/TS 1/ts1"].why
    now = _origins(sessions)
    assert now["water.out"] == ("Saga", f"saga:{nird}/Test/Water/{ATTEMPT}/submission/water.out")
    assert now["water_sp.log"] == ("Saga", f"saga:{nird}/Test/Water/water_sp/water_sp.log")
    assert now["water-again.out"] == now["water.out"]
    assert now["ts1.log"] == original["ts1.log"]
    calculations = client.get(f"/api/nodes/{water_node}/calculations").json()
    was = {
        c["source_file"]["original_name"]: c["source_file"]["archived_from"] for c in calculations
    }
    assert was["water_sp.log"]["path"] == "C:\\Users\\me\\water_sp.log"
    assert was["water_sp.log"]["differs_from_import"] is False
    with sessions() as session:
        source = session.scalars(
            select(SourceFile).where(SourceFile.original_name == "water.out")
        ).one()
        assert archive.import_origin(session, source) == original["water.out"]
    entry = client.get("/api/history").json()[0]
    assert (entry["action"], entry["undo"]) == ("archive", "archive")
    # Applied again: nothing more; a new plan leaves the archived outputs out, and a node
    # archived before keeps its folder when renamed (D315f).
    assert all(c.state != "ready" for c in _apply(sessions, run.id, report2))
    client.patch(f"/api/nodes/{water_node}", json={"label": "H2O"})
    extra = gaussian_text.single_point(water, energy=-76.6)
    _import(client, "extra.log", extra, water_node, "laptop", "C:\\Users\\me\\extra.log")
    _, later, _ = _run(client, str(nird), sessions, folder)
    assert sorted(j.folder for j in later.jobs) == [
        "Test/TS 1/ts1",
        "Test/TS 1/ts1_sp",
        "Test/Water/extra",
    ]

    # Undo puts the old origins back and lets a later run take the files again.
    with sessions.begin() as session:
        moved = session.scalars(select(SourceFile).where(SourceFile.original_name == "water.out"))
        moved = moved.one()
        kept, moved.origin_path = moved.origin_path, "saga:/elsewhere/water.out"
        assert archive.undo_plan(session, entry["id"]).blockers  # changed after the apply
        moved.origin_path = kept
        assert archive.undo_plan(session, entry["id"]).blockers == []
        archive.undo(session, entry["id"])
    assert {n: o for n, o in _origins(sessions).items() if n != "extra.log"} == original
    with sessions() as session:
        assert session.scalars(select(ArchiveRecord)).all() == []
        assert session.scalars(
            select(HistoryEntry).where(HistoryEntry.action == archive.UNDO_ACTION)
        ).one()
        with pytest.raises(archive.ArchiveError, match="undone already"):
            archive.undo_plan(session, entry["id"])

    # To another host: folders made over ssh (a stub that runs the command here), each file
    # copied by rsync over it, the outputs of this computer copied on from beside the script.
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "ssh").write_text(
        "#!/bin/sh\n"
        "while [ $# -gt 0 ]; do case $1 in --) shift; break;; -l|-p|-o) shift 2;; -*) shift;; "
        "*) break;; esac; done\n"
        'shift\nexec sh -c "$*"\n',
        encoding="utf-8",
    )
    (stub / "ssh").chmod(0o755)
    far = tmp_path / "far"
    far.mkdir()
    with (work / "ts1_sp.log").open("a", encoding="utf-8") as more:  # it ran on after import
        more.write(" Normal termination of Gaussian 16\n")
    run, found, text = _run(client, f"me@store.example:{far}", sessions, folder)
    script = home / archive.script_name("Test", run.id, run.created_at)
    with sessions() as session:
        for f in (f for j in found.planned for f in j.files if f.source == "-"):
            sent = (
                home
                / f"{script.stem}-pc"
                / next(j.folder for j in found.planned if f in j.files)
                / f.name
            )
            sent.parent.mkdir(parents=True, exist_ok=True)
            stored = folder / session.get(SourceFile, f.outputs[0]).stored_path
            sent.write_bytes(stored.read_bytes())
    (work / "ts1_sp.chk").unlink()
    (work / "ts1_sp.chk").write_text("sp checkpoint\n", encoding="utf-8")
    env = {**os.environ, "PATH": f"{stub}{os.pathsep}{os.environ['PATH']}"}
    out = _execute(script, text, env)
    assert "take that folder away yourself" in out
    report = home / f"{script.stem}.report.tsv"
    lines = archive.parse_report(report.read_text(encoding="utf-8"), run)
    assert {line.status for line in lines} == {"ok"}, out
    assert (far / "Test" / f"report-{run.created_at:%Y%m%d}-{run.id}.tsv").is_file()
    assert _sha(far / "Test" / "TS 1" / "ts1" / HOSTILE) == _sha(work / HOSTILE)
    checked = _apply(sessions, run.id, report)
    assert {c.state for c in checked} == {"ready"}
    assert [(c.folder, c.flagged) for c in checked if c.flagged] == [
        ("Test/TS 1/ts1_sp", ["ts1_sp.log"])  # A229-4: still archived, and flagged
    ]
    assert any("bytes on the server" in w for j in found.jobs for w in j.warnings)
    now = _origins(sessions)
    assert now["ts1.log"] == ("store.example", f"store.example:{far}/Test/TS 1/ts1/ts1.log")
    assert now["water_sp.log"] == (
        "store.example",
        f"store.example:{far}/Test/H2O/water_sp/water_sp.log",  # after undo: sorted anew
    )
