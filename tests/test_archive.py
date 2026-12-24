"""Archive to long-term storage (D315, A229): the script generator, and one archive run end to
end on this computer: the plan from the outputs' folders, the generated script run with the
real bash and rsync on a temporary "cluster", its report read back and applied, the apply
undone, and a run to another host with ssh stood in for by a stub. The keeper's side (listing,
creating the script, sending outputs, the report's OSC) is in tests/test_remote.py."""

import ast
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import chembook3d
from chembook3d import claude_panel, sync
from chembook3d.models import ArchiveFile, ArchiveRecord, ArchiveRun, HistoryEntry, SourceFile
from chembook3d.remote import client as keeper_client
from chembook3d.remote.servers import Server
from chembook3d.services import archive, archive_delete, archive_script
from tests import gaussian_text

FORBIDDEN = re.compile(r"\b(rm|mv|chmod|chown|ln|truncate|unlink|rmdir|cp)\b")
HOSTILE = 'ts1_ it\'s $HOME `x` -n "q" ø.txt'
SAGA = Server(id="saga", name="Saga", host="saga.sigma2.no")
ATTEMPT = "node-" + "a1" * 16
APP = "http://127.0.0.1:8765"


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


def _imports(path: Path) -> set[str]:
    """The chembook3d modules a source file imports (a `from a import b` names a.b too)."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module} | {f"{node.module}.{a.name}" for a in node.names}
    return {name for name in found if name.split(".")[0] == "chembook3d"}


def test_the_delete_script_lists_quoted_files_deletes_only_with_rm_and_reaches_no_server():
    """D315d, A231: only rm -- "$f" deletes; the module reaches neither the keeper nor the api."""
    sha = "ab" * 32
    targets = [
        archive_delete.Target(f"/w/{name}", "/nird/NS1", f"Top/j/{name}", sha, None, 1, "Top/j")
        for name in (HOSTILE, "-rf", "a'b", "$(touch x)", "Ünïcødé ✓.log")
    ]
    listing = archive_delete.Listing("saga", "Saga\nrm -rf /", "Ru\nrm -rf /", [1], targets)
    text = archive_delete.script(listing, "20261215", "delete-Saga-20261215-run1.sh")
    body = text[text.index("set -euo pipefail") :]
    assert "set -o noclobber" in body and "read -r ANSWER < /dev/tty" in body
    assert "[ ! -t 0 ]" in body and '[ "$ANSWER" != delete ]' in body
    assert "\nrm -rf /" not in text and "  '/w/ts1_ it'\\''s $HOME `x` -n \"q\" ø.txt'\n" in text
    code = re.sub(
        r"'[^']*'", "''", "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    )
    assert re.findall(r"\brm\b.*", code) == ['rm -- "$f" < /dev/null; then']
    assert (
        re.findall(r"\b(rmdir|find|mv|cp|ln|chmod|chown|truncate|unlink|shred|xargs)\b", code) == []
    )
    assert re.search(r"\brm\s+-[a-zA-Z]", code) is None  # no rm -r, -f, -rf
    assert re.search(r"(?<![\d&])>(?!>| /dev/null)\s*\"\$LOG", body)  # the log only as a new file
    with pytest.raises(archive_delete.DeleteError):
        archive_delete.script(archive_delete.Listing("saga", "S", "R", []), "20261215", "d.sh")
    for bad in (
        archive_delete.Target("/nird/NS1/x", "/nird/NS1", "T/j/x", sha, None, 1, "T/j"),
        archive_delete.Target("/w/a\nb", "/nird/NS1", "T/j/x", sha, None, 1, "T/j"),
        archive_delete.Target("/w/../x", "/nird/NS1", "T/j/x", sha, None, 1, "T/j"),
        archive_delete.Target("/w/x", "/nird/NS1", "T/../x", sha, None, 1, "T/j"),
        archive_delete.Target("/w/x", "/nird/NS1", "T/j/x", sha, "-oProxy=x", 1, "T/j"),
    ):
        with pytest.raises(ValueError):
            archive_delete.script(
                archive_delete.Listing("s", "S", "R", [1], [bad]), "20261215", "d.sh"
            )
    # No path from the delete script's module to a server or to the routes: every chembook3d
    # module it imports, and theirs, is outside chembook3d.remote and chembook3d.api.
    root = Path(chembook3d.__file__).parent
    seen, waiting = set(), ["chembook3d.services.archive_delete"]
    while waiting:
        name = waiting.pop()
        parts = name.split(".")[1:]
        for path in (
            root.joinpath(*parts).with_suffix(".py"),
            root.joinpath(*parts, "__init__.py"),
        ):
            if path.is_file() and name not in seen:
                seen.add(name)
                waiting += sorted(_imports(path))
                waiting += [".".join(name.split(".")[:k]) for k in range(1, len(name.split(".")))]
    assert "chembook3d.services.archive_script" in seen and "chembook3d.models" in seen
    assert [n for n in seen if n.startswith(("chembook3d.remote", "chembook3d.api"))] == []
    # Its routes import nothing of chembook3d.remote, and the archive code that sends files to a
    # server shares nothing with them.
    routes = _imports(root / "api" / "archive_delete.py")
    assert [n for n in routes if n.startswith(("chembook3d.remote", "chembook3d.api.remote"))] == []
    assert "chembook3d.api.archive" not in routes
    assert "archive_delete" not in (root / "api" / "archive.py").read_text(encoding="utf-8")
    assert "archive/" in sync.IGNORED  # it stays on this computer, also when synced


def test_levels_keep_only_the_jobs_behind_their_energies(open_client, tmp_path):
    """D316, T-ARC-05: at the level single point // DFT optimization a node's single point and
    its opt-freq job are kept; its pre-optimization and a node with only a low-level job (a
    MACE or xTB result) are left out and counted; no level keeps everything."""
    from tests.test_pre_optimization import DFT_END, GUESS, PRE_END, pre_optimization, xyz

    client = open_client
    investigation = client.app.state.investigation
    work = tmp_path / "work"
    work.mkdir()
    files = {
        "a_pre.log": pre_optimization(),
        "a_opt.log": gaussian_text.opt_freq(PRE_END, DFT_END),
        "a_sp.log": gaussian_text.single_point(DFT_END),
        "m_ml.log": pre_optimization(),
    }
    nodes = {}
    for label, names in (("A", ["a_pre.log", "a_opt.log", "a_sp.log"]), ("M", ["m_ml.log"])):
        nodes[label] = client.post("/api/nodes", json={"label": label, "xyz": xyz(GUESS)}).json()
        for name in names:
            (work / name).write_text(files[name], encoding="utf-8")
            _import(client, name, files[name], nodes[label]["id"], "Saga", f"saga:{work / name}")
    options = client.get("/api/energies/options").json()["levels"]
    key = next(
        o["key"] for o in options if o["label"].endswith("DEF2TZVP // Gaussian B3LYP/6-31G(D)")
    )

    def planned(*levels):
        with investigation.sessions() as session:
            collected = archive.collect(
                session, investigation.folder, SAGA, [SAGA], archive.parse_location("/nird/NS1")
            )
            archive.narrow(session, collected, levels)
            found = archive.plan(session, collected, _listings(collected))
        return found, sorted(j.stem for j in found.planned)

    everything, names = planned()
    assert names == ["a_opt", "a_pre", "a_sp", "m_ml"] and everything.outside_levels == 0
    found, names = planned(key)
    assert names == ["a_opt", "a_sp"] and found.outside_levels == 2
    assert found.stored()["levels"][0]["key"] == key
    counts = {o["key"]: o["jobs"] for o in found.as_dict()["levels"]}
    assert counts[key] == 2 and max(counts.values()) <= 3
    assert found.as_dict()["counts"]["outside_levels"] == 2
    with pytest.raises(archive.ArchiveError):
        planned("nonsense")


def test_a_job_left_out_holds_no_other_file(open_client, tmp_path):
    """T-ARC-07 (D331a): with the folder's first job left out, a file ticked in the folder and
    the checkpoint both jobs name go with the next job; with no job to go with, or when its job
    is left out after all, a ticked file is named in a warning."""
    stored = tmp_path / "stored.log"
    stored.write_text(" %chk=shared\n", encoding="utf-8")
    work, names = "/work", ("a.log", "b.log")
    outputs = [
        archive.Output(n, n, "Saga", f"saga:{work}/{n}", "", 10, stored, f"{work}/{n}")
        for n in names
    ]
    listed = ("a.log", "a.gjf", "b.log", "b.gjf", "shared.chk", "notes[1].txt", "notes_1_.txt")
    notes, twin = f"{work}/notes[1].txt", f"{work}/notes_1_.txt"

    def planned(missing=(), location="/nird/NS1", **ticks):
        collected = archive.Collected(SAGA, archive.parse_location(location), "Test", outputs)
        files = [archive.Listed(f"{work}/{n}", 10) for n in listed if n not in missing]
        with open_client.app.state.investigation.sessions() as session:
            found = archive.plan(session, collected, {work: files}, **ticks)
        return found, {job.stem: sorted(f.name for f in job.files) for job in found.planned}

    found, files = planned(include=[notes])
    assert files == {"a": ["a.gjf", "a.log", "notes[1].txt", "shared.chk"], "b": ["b.gjf", "b.log"]}
    left_out = ({"missing": ["a.log"]}, {"exclude": [f"{work}/a.log"]})
    for reason in left_out:
        found, files = planned(include=[notes], **reason)
        assert files == {"b": ["b.gjf", "b.log", "notes[1].txt", "shared.chk"]}, reason
        assert found.warnings == []
        assert [c.path for c in found.planned[0].choices] == [twin]  # a.gjf stays with its job

    found, files = planned(include=[notes], exclude=[f"{work}/{n}" for n in names])
    assert files == {} and found.warnings == [
        f"{notes} is not one of the plan's choices; not added."
    ]
    found, files = planned(location="host:/nird", include=[notes, twin])
    assert files == {"b": ["b.gjf", "b.log"]}  # both would be notes_1_.txt there
    assert [w.split(" was ticked")[0] for w in found.warnings] == [notes, twin]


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


def _run(client, location: str, sessions, folder, home: Path) -> tuple[ArchiveRun, archive.Plan]:
    with sessions.begin() as session:
        collected = archive.collect(session, folder, SAGA, [SAGA], archive.parse_location(location))
        found = archive.plan(session, collected, _listings(collected))
        run = ArchiveRun(token="t0k3n" * 4, server_id="saga", location=location)
        run.plan = found.stored()
        session.add(run)
        session.flush()
        run.script_path = str(home / archive.script_name("Test", run.id, run.created_at))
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


def _delete_script(sessions, folder: Path, run_id: int | None = None) -> Path:
    """The delete script for Saga, saved beside the archive script as the person would."""
    with sessions() as session:
        listing = archive_delete.collect(session, "saga", run_id)
    name = f"delete-{run_id or 'all'}.sh"
    (folder / name).write_text(archive_delete.script(listing, "20261215", name), encoding="utf-8")
    return folder / name


def _bash(script: Path, *args: str, env=None) -> subprocess.CompletedProcess:
    """Run without a terminal (stdin not one)."""
    return subprocess.run(
        ["bash", script.name, *args],
        cwd=script.parent,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
    )


def _typed(script: Path, word: str, env=None, meanwhile=None) -> str:
    """`bash <script> --delete` in a pseudo-terminal of its own, `word` typed at its prompt
    after `meanwhile()` changed files between its check and its deleting."""
    import pty
    import select

    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", claude_panel._TAKE_TERMINAL, shutil.which("bash"),
             "bash", script.name, "--delete"],
            cwd=script.parent, env=env, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True, close_fds=True,
        )  # fmt: skip
    finally:
        os.close(slave)
    out = b""
    typed = False
    try:
        while select.select([master], [], [], 20)[0]:
            try:
                chunk = os.read(master, 65536)
            except OSError:  # the terminal closed: the script ended
                break
            if not chunk:
                break
            out += chunk
            if not typed and b"(anything else stops): " in out:
                if meanwhile is not None:
                    meanwhile()
                os.write(master, word.encode() + b"\n")
                typed = True
    finally:
        os.close(master)
        process.wait(timeout=20)
    return out.decode("utf-8", errors="replace").replace("\r\n", "\n")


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
    run, found, text = _run(client, str(nird), sessions, folder, home)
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

    # D315d, A231: the delete script lists the applied helper job's three files (the output of
    # this computer went straight into the archive: no original here) with the kept sums.
    with sessions() as session:
        listing = archive_delete.collect(session, "saga", run.id)
        assert sorted(t.original for t in listing.targets) == sorted(
            str(attempt / n) for n in ("log.txt", "submission/water.gjf", "submission/water.out")
        )
        assert {t.sha256 for t in listing.targets} >= {_sha(helper)}
        # An apply from before the sums were kept lists its outputs only; an output whose
        # origin changed after the apply leaves its job out.
        for kept in session.scalars(select(ArchiveFile)):
            session.delete(kept)
        session.flush()
        older = archive_delete.collect(session, "saga", run.id)
        assert [t.original for t in older.targets] == [str(helper)]
        assert any("2 file(s) besides the outputs" in why for why in older.left_out)
        moved = session.scalars(select(SourceFile).where(SourceFile.original_name == "water.out"))
        moved.one().origin_path = "saga:/elsewhere/water.out"
        session.flush()
        assert archive_delete.collect(session, "saga", run.id).targets == []
        session.rollback()
    delete = _delete_script(sessions, home, run.id)
    checked_only = _bash(delete)
    assert checked_only.returncode == 0, checked_only.stdout + checked_only.stderr
    assert checked_only.stdout.count("would delete: ") == 3
    assert "This was only a check: nothing was deleted." in checked_only.stdout
    refused = _bash(delete, "--delete")
    assert refused.returncode == 1 and "Nothing was deleted." in refused.stdout
    assert _typed(delete, "yes").count("Not confirmed: nothing was deleted.") == 1
    assert all(p.is_file() for p in (attempt / "log.txt", helper, attempt / "submission/water.gjf"))
    # Between the check and the typed word the original of one file changes and the copy of
    # another: checked again right before each rm, only the third goes. Its folder, the other
    # files and everything not listed stay.
    copy_gjf = nird / "Test" / "Water" / ATTEMPT / "submission" / "water.gjf"

    def meanwhile():
        (attempt / "log.txt").write_text("wrapper log, later\n", encoding="utf-8")
        copy_gjf.write_text("#P Opt changed\n", encoding="utf-8")

    out = _typed(delete, "delete", meanwhile=meanwhile)
    assert out.count("would delete: ") == 3
    assert f"deleted: {helper} (its copy: {nird}/Test/Water/{ATTEMPT}/submission/water.out)" in out
    assert f"kept: {attempt}/log.txt: it changed since it was archived" in out
    assert f"kept: {attempt}/submission/water.gjf: its copy {copy_gjf} has another SHA-256" in out
    assert "Deleted 1 file(s); kept 2; could not delete 0." in out
    assert not helper.exists() and (attempt / "submission").is_dir()
    assert (attempt / "log.txt").is_file() and (attempt / "submission/water.gjf").is_file()
    assert sorted(p.name for p in home.glob("delete-1.log*")) == [
        "delete-1.log-2.txt", "delete-1.log-3.txt", "delete-1.log.txt"
    ]  # fmt: skip
    assert "deleted: " in (home / "delete-1.log-3.txt").read_text(encoding="utf-8")
    # Put back what the later steps use.
    shutil.copyfile(nird / "Test" / "Water" / ATTEMPT / "submission" / "water.out", helper)
    (attempt / "log.txt").write_text("wrapper log\n", encoding="utf-8")
    copy_gjf.write_text("#P Opt\n", encoding="utf-8")
    # Applied again: nothing more; a new plan leaves the archived outputs out, and a node
    # archived before keeps its folder when renamed (D315f).
    assert all(c.state != "ready" for c in _apply(sessions, run.id, report2))
    client.patch(f"/api/nodes/{water_node}", json={"label": "H2O"})
    extra = gaussian_text.single_point(water, energy=-76.6)
    _import(client, "extra.log", extra, water_node, "laptop", "C:\\Users\\me\\extra.log")
    _, later, _ = _run(client, str(nird), sessions, folder, home)
    assert sorted(j.folder for j in later.jobs) == [
        "Test/TS 1/ts1",
        "Test/TS 1/ts1_sp",
        "Test/Water/extra",
    ]

    # D317: a run whose apply stands cannot be discarded (the page, and the agent as well).
    local = TestClient(client.app, base_url=APP, client=("127.0.0.1", 50000))
    page, agent = {"origin": APP}, {"x-chembook-client": "claude"}
    refused = local.post(f"/api/archive/runs/{run.id}/discard", headers=agent)
    assert refused.status_code == 409 and "Undo the apply" in refused.json()["detail"]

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

    # D317: applied and undone, the run can be discarded; its report is then never checked or
    # applied, outputs are not sent for it, and a new plan takes the same outputs into the same
    # folders (no -2 from a discarded run).
    _, before, _ = _run(client, str(nird), sessions, folder, home)
    discarded = local.post(f"/api/archive/runs/{run.id}/discard", headers=page)
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["state"] == "discarded"
    assert (
        str(home) in discarded.json()["note"] and "does not delete it" in discarded.json()["note"]
    )
    for call in (
        local.get(f"/api/archive/runs/{run.id}/report"),
        local.post(f"/api/archive/runs/{run.id}/apply", headers=page),
        local.post(f"/api/archive/runs/{run.id}/outputs", headers=page),
        local.post(f"/api/archive/runs/{run.id}/discard", headers=page),
    ):
        assert call.status_code == 409 and f"run {run.id} was discarded" in call.text.lower()
    assert [r["state"] for r in local.get("/api/archive").json()["runs"] if r["id"] == run.id] == [
        "discarded"
    ]
    _, after, _ = _run(client, str(nird), sessions, folder, home)
    assert sorted(j.folder for j in after.jobs) == sorted(j.folder for j in before.jobs)
    assert not any("-2" in j.folder for j in after.jobs)
    with sessions() as session:
        assert archive_delete.collect(session, "saga", run.id).targets == []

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
    run, found, text = _run(client, f"me@store.example:{far}", sessions, folder, home)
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

    # D315d, A229-2: its delete script, for every run on Saga (run 1 was undone, run 2 never
    # applied), checks the copies on the other host in one ssh and also lists the outputs of
    # this computer waiting beside the archive script. A copy changed before the check, and a
    # copy removed and an original made a link between the check and the typed word, keep
    # theirs; the others go; folders and unlisted files (a link, ts1_sp.chk, notes.txt) stay.
    staged = sorted(p for p in (home / f"{script.stem}-pc").rglob("*") if p.is_file())
    assert len(staged) == 2
    (far / "Test" / "TS 1" / "ts1" / "ts1-dz.chk").write_text("other\n", encoding="utf-8")
    delete = _delete_script(sessions, home)
    checked_only = _bash(delete, env=env)
    assert checked_only.returncode == 0, checked_only.stdout + checked_only.stderr
    assert checked_only.stdout.count("would delete: ") == 9, checked_only.stdout
    assert f"keep: {work}/ts1-dz.chk: its copy me@store.example:{far}/" in checked_only.stdout

    def meanwhile():
        (far / "Test" / "TS 1" / "ts1" / "ts1.gjf").unlink()
        (attempt / "log.txt").unlink()
        (attempt / "log.txt").symlink_to(far / "Test" / "H2O" / ATTEMPT / "log.txt")

    out = _typed(delete, "delete", env, meanwhile)
    gone = [work / "ts1.log", work / HOSTILE, work / "ts1_sp.log", helper,
            attempt / "submission" / "water.gjf", *staged]  # fmt: skip
    assert [p for p in gone if p.exists()] == [], out
    assert (
        f"kept: {work}/ts1.gjf: its copy me@store.example:{far}/Test/TS 1/ts1/ts1.gjf is not" in out
    )
    assert f"kept: {attempt}/log.txt: it is a link" in out and (attempt / "log.txt").is_symlink()
    assert "Deleted 7 file(s); kept 2; could not delete 0." in out, out
    left = {p.name for p in work.iterdir()}
    assert left == {"ts1.gjf", "ts1-dz.chk", "ts1_sp.chk", "notes.txt", "ts1.lnk"}
    assert (attempt / "submission").is_dir() and (home / f"{script.stem}-pc").is_dir()

    # The page downloads it and the agent saves it as a new file in the investigation, with
    # nothing ever reaching a server (the keeper refuses every call here).
    def no_keeper(*args, **kwargs):
        raise AssertionError("the delete script reached the keeper")

    keeper_client.call, kept_call = no_keeper, keeper_client.call
    try:
        local = TestClient(client.app, base_url=APP, client=("127.0.0.1", 50000))
        body = {"server_id": "saga", "run_id": run.id}
        page = local.post("/api/archive/delete-script", json=body, headers={"origin": APP})
        assert page.status_code == 200, page.text
        assert f"-run{run.id}.sh" in page.headers["content-disposition"]
        assert page.text.startswith("#!/usr/bin/env bash") and f"  '{work}/ts1.log'" in page.text
        agent = {"x-chembook-client": "claude"}
        assert local.post("/api/archive/delete-script", json=body, headers=agent).status_code == 403
        assert local.post("/api/archive/delete-script/save", json=body).status_code == 403
        saved = [local.post("/api/archive/delete-script/save", json=body, headers=agent).json()]
        saved.append(local.post("/api/archive/delete-script/save", json=body, headers=agent).json())
        assert [s["file"][-5:] for s in saved] == ["-1.sh", "-2.sh"]
        assert Path(saved[0]["path"]) == folder / saved[0]["file"]
        assert Path(saved[0]["path"]).read_bytes() == page.content.replace(
            page.headers["content-disposition"].split('"')[1].encode(),
            saved[0]["file"].split("/")[1].encode(),
        )
        assert "nothing was sent to any server" in saved[0]["note"] and saved[0]["files"] == 10
        missing = local.post("/api/archive/delete-script/save", json={"server_id": "nowhere"},
                             headers=agent)  # fmt: skip
        assert missing.status_code == 422
    finally:
        keeper_client.call = kept_call
