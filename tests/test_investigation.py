"""Investigation folders: FR-INV-*, T-OPS-01, T-OPS-03, T-OPS-04."""

import asyncio
import json
import shutil
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from chembook3d import autonomy
from chembook3d import investigation as inv
from chembook3d import settings as app_settings
from chembook3d.models import Calculation, InvestigationInfo, Node, Transition
from chembook3d.services import repairs
from tests.conftest import WATER


def test_new_investigation_is_one_folder_with_database_and_files(tmp_path):
    investigation = inv.create_investigation(tmp_path / "study", "Ru-CAAC")
    try:
        assert (tmp_path / "study" / "investigation.sqlite").is_file()
        assert (tmp_path / "study" / "files").is_dir()
        assert investigation.name == "Ru-CAAC"
    finally:
        investigation.close()
    assert not (tmp_path / "study" / inv.LOCK_NAME).exists()


def test_refuses_non_empty_folder(tmp_path):
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "something.txt").write_text("x")
    with pytest.raises(inv.InvestigationError, match="not empty"):
        inv.create_investigation(tmp_path / "busy", "x")


def test_moved_folder_opens_with_everything_intact(tmp_path, client):
    # T-OPS-01 / FR-INV-03: nothing refers to the original location.
    original = tmp_path / "here"
    client.post("/api/investigations", json={"folder": str(original), "name": "Portable"})
    node = client.post("/api/nodes", json={"label": "INT1", "xyz": WATER}).json()
    client.post("/api/investigations/close")

    assert str(tmp_path).encode() not in (original / "investigation.sqlite").read_bytes()
    moved = tmp_path / "elsewhere" / "copy"
    shutil.copytree(original, moved)
    shutil.rmtree(original)

    response = client.post("/api/investigations/open", json={"folder": str(moved)})
    assert response.status_code == 200
    assert response.json()["name"] == "Portable"
    reopened = client.get(f"/api/nodes/{node['id']}").json()
    assert reopened["xyz"] == node["xyz"]
    assert len(client.get("/api/history").json()) == 1


def test_folders_and_damaged_databases_are_refused_with_the_reason(tmp_path, client, monkeypatch):
    # D329
    def refusal(route: str, **body) -> str:
        response = client.post(route, json=body)
        assert response.status_code == 422, response.text
        return response.json()["detail"]

    for url, extra in (("", {"name": "x"}), ("/open", {}), ("/clone", {"url": "u"})):
        for folder in ("   ", "../../etc"):
            said = refusal("/api/investigations" + url, folder=folder, **extra)
            assert said.startswith("Give the whole path of the folder")
        said = refusal("/api/investigations" + url, folder=str(tmp_path / "a\0b"), **extra)
        assert said == "The path contains a character that folder names cannot have"
    assert client.get("/api/folders", params={"path": "relative"}).status_code == 422

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    new = tmp_path / "new"
    with monkeypatch.context() as patched:
        patched.setattr(inv, "acquire_ownership", denied)
        said = refusal("/api/investigations", folder=str(new), name="x")
    assert said == f"The investigation could not be created in {new}: Permission denied"
    assert not new.exists()

    folder = tmp_path / "damaged"
    inv.create_investigation(folder, "D").close()
    (folder / inv.DB_NAME).write_bytes(b"junk" * 1000)
    said = refusal("/api/investigations/open", folder=str(folder))
    assert "is damaged and cannot be read. Nothing was changed." in said
    assert "There is no backup of it in backups/." in said
    (folder / inv.BACKUP_DIR).mkdir()
    (folder / inv.BACKUP_DIR / f"{inv.DB_NAME}.claude-1.bak").write_bytes(b"")
    said = refusal("/api/investigations/open", folder=str(folder))
    assert f"The newest backup is backups/{inv.DB_NAME}.claude-1.bak." in said
    assert not (folder / inv.LOCK_NAME).exists()  # released


def _foreign_lock(folder, host="other-machine", pid=4242):
    (folder / inv.LOCK_NAME).write_text(
        json.dumps({"host": host, "pid": pid, "opened_at": "2026-09-29T10:00:00"})
    )


def test_locked_elsewhere_is_refused_unless_forced(tmp_path, client):
    # T-OPS-03, P22
    folder = tmp_path / "shared"
    inv.create_investigation(folder, "Shared").close()
    _foreign_lock(folder)

    response = client.post("/api/investigations/open", json={"folder": str(folder)})
    assert response.status_code == 409
    assert response.json()["detail"]["locked"]["host"] == "other-machine"

    forced = client.post("/api/investigations/open", json={"folder": str(folder), "force": True})
    assert forced.status_code == 200


def test_stale_lock_from_this_machine_is_taken_over(tmp_path):
    folder = tmp_path / "crashed"
    inv.create_investigation(folder, "Crashed").close()
    _foreign_lock(folder, host=socket.gethostname(), pid=2**22 + 12345)  # no such process
    inv.open_investigation(folder).close()


def test_schema_upgrade_backs_up_the_database_first(tmp_path, monkeypatch):
    # T-OPS-04 / NFR-DATA-03: simulate a newer app whose head revision is ahead of the file.
    folder = tmp_path / "old"
    investigation = inv.create_investigation(folder, "Old")
    with investigation.sessions.begin() as session:
        session.add(Node(label="keep me"))
    investigation.close()

    head = inv._scripts().get_current_head()
    upgrades = []
    monkeypatch.setattr(inv.ScriptDirectory, "get_current_head", lambda self: "9999")
    monkeypatch.setattr(inv.command, "upgrade", lambda config, rev: upgrades.append(rev))
    inv.open_investigation(folder).close()

    assert upgrades == ["head"]
    backups = list((folder / inv.BACKUP_DIR).iterdir())
    assert len(backups) == 1 and backups[0].name.startswith(f"investigation.sqlite.{head}.")
    assert b"keep me" in backups[0].read_bytes()


def test_phase_1_investigation_is_migrated_with_its_calculations(tmp_path):
    # T-OPS-04 on a real revision: a phase 1 file (0001) with a calculation opens in phase 2.
    folder = tmp_path / "phase1"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0001")
        connection.exec_driver_sql("INSERT INTO investigation_info VALUES (1, 'Old', '2026-09-29')")
        connection.exec_driver_sql(
            "INSERT INTO nodes (id, seq, label, role, status, tags, notes, pos_x, pos_y,"
            " created_at, updated_at) VALUES ('n1', 1, 'kept', 'minimum', 'done', '[]', '',"
            " 0, 0, '2026-09-29', '2026-09-29')"
        )
        connection.exec_driver_sql(
            "INSERT INTO calculations (id, node_id, type, program, notes, created_at)"
            " VALUES ('c1', 'n1', 'single_point', 'Gaussian', '', '2026-09-29')"
        )
    engine.dispose()

    investigation = inv.open_investigation(folder)
    try:
        with investigation.sessions() as session:
            calculation = session.get(Calculation, "c1")
            assert calculation.node.label == "kept"
            assert calculation.termination == "unknown" and calculation.parse_warnings == []
            assert calculation.level is None and calculation.result is None
            # 0003 rebuilt the nodes table; the node keeps its calculation and gains no links.
            assert calculation.node.step_id is None and calculation.node.branch_id is None
            assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1
            # D324: a long wait for another writer, but not on the event loop, which the
            # writer may need to finish; a big transaction does not stop reading.
            assert session.execute(text("PRAGMA cache_spill")).scalar() == 0
            assert session.execute(text("PRAGMA busy_timeout")).scalar() == 60_000

        async def on_the_loop() -> int:
            with investigation.sessions() as session:
                return session.execute(text("PRAGMA busy_timeout")).scalar()

        assert asyncio.run(on_the_loop()) == 5_000
    finally:
        investigation.close()
    assert len(list((folder / inv.BACKUP_DIR).iterdir())) == 1


def test_group_members_get_their_branch_back_on_upgrade(tmp_path):
    # T-BR-18, A22: before D66 a member lost its branch on joining a group; opening such an
    # investigation puts it back in the branch it came from. CREST members had none.
    folder = tmp_path / "pre-d66"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0004")
        sql = connection.exec_driver_sql
        sql("INSERT INTO investigation_info VALUES (1, 'Old', '2026-09-29')")
        sql(
            "INSERT INTO branches (id, seq, name, colour, status, notes, created_at)"
            " VALUES ('b1', 1, 'A', '#2459c6', 'planned', '', '2026-09-29')"
        )
        sql(
            "INSERT INTO group_nodes (id, seq, label, notes, pos_x, pos_y, layout, created_at)"
            " VALUES ('g1', 1, 'G', '', 0, 0, 'grid', '2026-09-29')"
        )
        for node_id, origin in (("n1", "'b1'"), ("n2", "NULL")):
            sql(
                "INSERT INTO nodes (id, seq, label, role, status, tags, notes, pos_x, pos_y,"
                " created_at, updated_at, group_id, origin_branch_id) VALUES"
                f" ('{node_id}', 1, '{node_id}', 'minimum', 'done', '[]', '', 0, 0,"
                f" '2026-09-29', '2026-09-29', 'g1', {origin})"
            )
    engine.dispose()

    investigation = inv.open_investigation(folder)
    try:
        with investigation.sessions() as session:
            assert session.get(Node, "n1").branch_id == "b1"
            assert session.get(Node, "n2").branch_id is None
    finally:
        investigation.close()


def test_nodes_stay_pathway_nodes_on_upgrade_to_free_species(tmp_path):
    # D69: opening an investigation made before free species keeps every node a pathway node.
    folder = tmp_path / "pre-d69"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0005")
        sql = connection.exec_driver_sql
        sql("INSERT INTO investigation_info VALUES (1, 'Old', '2026-09-29')")
        sql(
            "INSERT INTO nodes (id, seq, label, role, status, tags, notes, pos_x, pos_y,"
            " created_at, updated_at) VALUES ('n1', 1, 'kept', 'minimum', 'done', '[]', '',"
            " 0, 0, '2026-09-29', '2026-09-29')"
        )
    engine.dispose()

    investigation = inv.open_investigation(folder)
    try:
        with investigation.sessions() as session:
            assert session.get(Node, "n1").kind == "node"
    finally:
        investigation.close()


def test_transitions_keep_left_to_right_on_upgrade_to_sides(tmp_path):
    # A29: a transition made before D76 still leaves on the right and arrives on the left.
    folder = tmp_path / "pre-d76"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0007")
        sql = connection.exec_driver_sql
        sql("INSERT INTO investigation_info VALUES (1, 'Old', '2026-09-30')")
        for node_id in ("n1", "n2"):
            sql(
                "INSERT INTO nodes (id, seq, label, role, status, tags, notes, pos_x, pos_y,"
                f" created_at, updated_at, kind) VALUES ('{node_id}', 1, '{node_id}', 'minimum',"
                " 'done', '[]', '', 0, 0, '2026-09-30', '2026-09-30', 'node')"
            )
        sql(
            "INSERT INTO transitions (id, seq, source_node_id, target_node_id, status, notes,"
            " created_at) VALUES ('t1', 1, 'n1', 'n2', 'planned', '', '2026-09-30')"
        )
    engine.dispose()

    investigation = inv.open_investigation(folder)
    try:
        with investigation.sessions() as session:
            transition = session.get(Transition, "t1")
            assert (transition.source_side, transition.target_side) == ("right", "left")
    finally:
        investigation.close()


def test_group_members_keep_their_order_on_upgrade(tmp_path):
    # D89: members of a group made before the order could be set keep the order they were
    # made in; nodes outside a group get no place.
    folder = tmp_path / "pre-d89"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0014")
        sql = connection.exec_driver_sql
        sql("INSERT INTO investigation_info VALUES (1, 'Old', '2026-10-01')")
        for group_id in ("g1", "g2"):
            sql(
                "INSERT INTO group_nodes (id, seq, label, notes, pos_x, pos_y, layout, created_at)"
                f" VALUES ('{group_id}', 1, 'G', '', 0, 0, 'grid', '2026-10-01')"
            )
        for node_id, seq, group in (
            ("a", 5, "g1"),
            ("b", 2, "g1"),
            ("c", 9, "g1"),
            ("d", 4, "g2"),
            ("e", 1, None),
        ):
            group_sql = f"'{group}'" if group else "NULL"
            sql(
                "INSERT INTO nodes (id, seq, label, role, status, tags, notes, pos_x, pos_y,"
                " created_at, updated_at, kind, group_id) VALUES"
                f" ('{node_id}', {seq}, '{node_id}', 'minimum', 'done', '[]', '', 0, 0,"
                f" '2026-10-01', '2026-10-01', 'node', {group_sql})"
            )
    engine.dispose()

    investigation = inv.open_investigation(folder)
    try:
        with investigation.sessions() as session:
            positions = {n: session.get(Node, n).group_position for n in "abcde"}
            assert positions == {"a": 2, "b": 1, "c": 3, "d": 1, "e": None}
    finally:
        investigation.close()


def test_profiles_take_the_views_reference_on_upgrade(tmp_path):
    # D205: profiles made before each kept its own reference start from the energy view's.
    folder = tmp_path / "pre-d199"
    folder.mkdir()
    engine = inv._make_engine(folder / inv.DB_NAME)
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0030")
        sql = connection.exec_driver_sql
        sql("INSERT INTO investigation_info (id, name, created_at) VALUES (1, 'Old', '2026-10-01')")
        sql("""UPDATE investigation_info SET view_state = '{"reference_id": "n1"}'""")
        sql(
            "INSERT INTO energy_profiles (id, seq, name, paths, created_at, updated_at) VALUES"
            """ ('p1', 1, 'Profile 1', '[{"ids": ["n1"]}]', '2026-10-01', '2026-10-01')"""
        )
    with engine.begin() as connection:
        inv.command.upgrade(inv._alembic_config(connection), "0031")
        found = connection.exec_driver_sql("SELECT reference_id FROM energy_profiles").scalar()
    engine.dispose()
    assert found == "n1"


def test_recent_list_remembers_opened_folders(tmp_path, client):
    client.post("/api/investigations", json={"folder": str(tmp_path / "a"), "name": "A"})
    client.post("/api/investigations", json={"folder": str(tmp_path / "b"), "name": "B"})
    recent = client.get("/api/settings").json()["recent"]
    assert recent[:2] == [str((tmp_path / "b").resolve()), str((tmp_path / "a").resolve())]


def test_recent_list_keeps_name_time_and_counts(tmp_path, client):
    # D182: written when an investigation is opened, refreshed when it is closed.
    a, b = str((tmp_path / "a").resolve()), str((tmp_path / "b").resolve())
    client.post("/api/investigations", json={"folder": a, "name": "Metathesis"})
    info = client.get("/api/settings").json()["recent_info"]
    assert info[a] | {"opened": None} == {
        "name": "Metathesis",
        "nodes": 0,
        "branches": 0,
        "opened": None,
    }
    opened = info[a]["opened"]
    assert opened.endswith(("Z", "+00:00"))

    client.post("/api/nodes", json={"label": "S1"})
    client.post("/api/nodes", json={"label": "S2"})
    client.post("/api/nodes", json={"kind": "species", "label": "ethene"})  # not counted
    client.post("/api/branches", json={"name": "A"})
    client.post("/api/investigations/close")
    after = client.get("/api/settings").json()
    assert after["recent"][0] == a
    assert after["recent_info"][a] == {
        "name": "Metathesis",
        "nodes": 2,
        "branches": 1,
        "opened": opened,
    }

    # Opening another folder closes the first, which refreshes it too.
    client.post("/api/investigations/open", json={"folder": a})
    client.post("/api/nodes", json={"label": "S3"})
    client.post("/api/investigations", json={"folder": b, "name": "Other"})
    after = client.get("/api/settings").json()
    assert after["recent"][:2] == [b, a]
    assert after["recent_info"][a]["nodes"] == 3
    assert after["recent_info"][b]["name"] == "Other"

    # The start page reads only the settings: a folder that is gone still shows its details.
    client.post("/api/investigations/close")
    shutil.rmtree(a)
    assert client.get("/api/settings").json()["recent_info"][a]["nodes"] == 3


def test_recent_list_marks_missing_folders_and_forgets_on_request(tmp_path, client):
    # D229: a folder that no longer holds an investigation is marked, and any folder can be
    # taken off the list without touching its files.
    a, b, c = (str((tmp_path / x).resolve()) for x in "abc")
    for folder in (a, b, c):
        client.post("/api/investigations", json={"folder": folder, "name": folder[-1]})
    client.post("/api/investigations/close")
    assert client.get("/api/settings").json()["recent_missing"] == []

    shutil.rmtree(a)
    (tmp_path / "b" / inv.DB_NAME).unlink()  # the folder is there, its investigation is not
    found = client.get("/api/settings").json()
    assert found["recent"][:3] == [c, b, a]
    assert found["recent_missing"] == [b, a]

    after = client.delete("/api/settings/recent", params={"folder": c}).json()
    assert after["recent"][:2] == [b, a]
    assert c not in after["recent_info"]
    assert (tmp_path / "c" / inv.DB_NAME).is_file()
    after = client.delete("/api/settings/recent", params={"folder": a}).json()
    assert after["recent"][:1] == [b]
    assert after["recent_missing"] == [b]
    # A folder not on the list changes nothing.
    unknown = client.delete("/api/settings/recent", params={"folder": "/x/none"}).json()
    assert unknown["recent"] == [b]


def test_recent_list_from_before_its_details(config_dir, client):
    # D182: a settings file with only the folders keeps working, and bad details are dropped.
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "settings.json").write_text(
        json.dumps(
            {
                "recent": ["/x/one", "/x/two", 3],
                "recent_info": {
                    "/x/two": {
                        "name": "Two",
                        "opened": "yesterday",
                        "nodes": -1,
                        "branches": True,
                    },
                    "/x/gone": {"name": "Gone"},
                },
            }
        ),
        encoding="utf-8",
    )
    found = client.get("/api/settings").json()
    assert found["recent"] == ["/x/one", "/x/two"]
    assert found["recent_info"] == {
        "/x/two": {"name": "Two", "opened": None, "nodes": None, "branches": None}
    }
    (config_dir / "settings.json").write_text(json.dumps({"recent": ["/x/one"]}), "utf-8")
    assert client.get("/api/settings").json()["recent_info"] == {}
    # A naive time is taken as UTC.
    (config_dir / "settings.json").write_text(
        json.dumps(
            {"recent": ["/x/one"], "recent_info": {"/x/one": {"opened": "2026-10-23T08:00:00"}}}
        ),
        "utf-8",
    )
    opened = client.get("/api/settings").json()["recent_info"]["/x/one"]["opened"]
    assert opened.startswith("2026-10-23T08:00:00") and opened.endswith(("Z", "+00:00"))


def test_settings_survive_overlapping_changes_and_an_unreadable_file(config_dir):
    app_settings.save(app_settings.Settings(theme="dark"))

    def count(key):
        for _ in range(25):
            app_settings.update(lambda s: setattr(s, key, getattr(s, key) + 1))

    def read():
        return {app_settings.load().theme for _ in range(200)}

    before = app_settings.Settings()
    keys = ("crest_count", "tidy_arrow_room")
    with ThreadPoolExecutor(4) as pool:
        themes = pool.submit(read)
        for done in [pool.submit(count, k) for k in keys for _ in "ab"]:
            done.result()
    after = app_settings.load()
    assert themes.result() == {"dark"}  # no load saw a half-written file, and so the defaults
    assert after.crest_count == before.crest_count + 50
    assert after.tidy_arrow_room == before.tidy_arrow_room + 50
    # A file that holds no settings is left alone by a load and kept aside by the next save.
    path = config_dir / "settings.json"
    path.write_bytes(b'{"theme": "dark", \xff')
    assert app_settings.load() == app_settings.Settings()
    assert path.read_bytes().endswith(b"\xff")
    app_settings.remember_import_folder(config_dir)
    assert (config_dir / "settings.json.unreadable").read_bytes().endswith(b"\xff")
    assert app_settings.load().last_import_folder == str(config_dir)
    assert not list(config_dir.glob("*.tmp"))


def test_energy_unit_setting(client):
    # FR-SET-01, D28
    assert client.get("/api/settings").json()["energy_unit"] == "kcal/mol"
    assert (
        client.put("/api/settings", json={"energy_unit": "kJ/mol"}).json()["energy_unit"]
        == "kJ/mol"
    )
    assert client.put("/api/settings", json={"energy_unit": "furlongs"}).status_code == 422


def test_folder_browser_lists_subfolders_and_marks_investigations(tmp_path, client):
    # FR-INV-02: the page cannot read local paths itself, so the backend lists folders.
    inv.create_investigation(tmp_path / "study", "Study").close()
    (tmp_path / "plain").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "file.txt").write_text("x")

    listing = client.get("/api/folders", params={"path": str(tmp_path)}).json()
    assert listing["path"] == str(tmp_path.resolve())
    assert listing["parent"] == str(tmp_path.resolve().parent)
    assert [(e["name"], e["is_investigation"]) for e in listing["entries"]] == [
        ("plain", False),
        ("study", True),
    ]
    assert (
        client.get("/api/folders", params={"path": str(tmp_path / "file.txt")}).status_code == 422
    )


def test_times_are_sent_as_utc(open_client):
    node = open_client.post("/api/nodes", json={}).json()
    assert node["created_at"].endswith("Z") or node["created_at"].endswith("+00:00")
    entry = open_client.get("/api/history").json()[0]
    assert entry["timestamp"].endswith("Z") or entry["timestamp"].endswith("+00:00")


def test_demo_script_builds_a_usable_investigation(tmp_path, client):
    from scripts.make_demo import make_demo

    make_demo(tmp_path / "demo")
    client.post("/api/investigations/open", json={"folder": str(tmp_path / "demo")})
    listed = client.get("/api/nodes").json()
    # Phase 1 and 2 nodes, then the phase 3 mechanism (one trunk node, two branches of three).
    assert [n["calculation_count"] for n in listed[:3]] == [0, 1, 0]
    assert len(listed) == 10
    canvas = client.get("/api/canvas").json()
    assert [b["name"] for b in canvas["branches"]] == ["T", "A", "B"]
    assert len(canvas["steps"]) == 4


def _forget_repair(folder, name: str) -> None:
    investigation = inv.open_investigation(folder)
    with investigation.sessions.begin() as session:
        info = session.get(InvestigationInfo, 1)
        info.repairs = [r for r in info.repairs if r != name]
    investigation.close()


def _repair_backups(folder) -> list:
    found = (folder / inv.BACKUP_DIR).glob(f"{inv.DB_NAME}.repair-*.bak")
    return sorted(p.name for p in found)


def test_a_repair_without_a_migration_backs_up_the_database_first(tmp_path, monkeypatch):
    # T-OPS-19, D248: a repair can ship without a schema revision, so nothing else backs up.
    folder = tmp_path / "study"
    investigation = inv.create_investigation(folder, "Study")
    with investigation.sessions.begin() as session:
        session.add(Node(label="keep me"))
    investigation.close()
    assert _repair_backups(folder) == []  # every repair is done in a new investigation

    seen = []
    name = next(iter(repairs.REPAIRS))
    real = repairs.REPAIRS[name]

    def watched(session, where):
        # the copy exists before the repair changes anything
        seen.append(len(_repair_backups(where)))
        return real(session, where)

    monkeypatch.setitem(repairs.REPAIRS, name, watched)
    _forget_repair(folder, name)
    inv.open_investigation(folder).close()  # runs it, after a backup
    assert seen == [1]
    backups = _repair_backups(folder)
    assert len(backups) == 1 and b"keep me" in (folder / inv.BACKUP_DIR / backups[0]).read_bytes()
    inv.open_investigation(folder).close()  # nothing pending: no copy
    assert len(_repair_backups(folder)) == 1


def test_a_failing_repair_is_backed_up_for_once(tmp_path, monkeypatch):
    # D248: tried again at every open, but its set of repairs has one backup.
    folder = tmp_path / "study"
    inv.create_investigation(folder, "Study").close()

    def broken(session, where):
        raise RuntimeError("a bug in this repair")

    monkeypatch.setitem(repairs.REPAIRS, "broken", broken)
    for _ in range(3):
        inv.open_investigation(folder).close()
    assert len(_repair_backups(folder)) == 1


def test_a_failed_backup_leaves_the_repairs_for_the_next_open(tmp_path, monkeypatch):
    folder = tmp_path / "study"
    inv.create_investigation(folder, "Study").close()
    ran = []
    monkeypatch.setitem(repairs.REPAIRS, "later", lambda session, where: ran.append(1))

    def full_disk(folder, label):
        raise OSError("no space left on device")

    monkeypatch.setattr(autonomy, "backup_database", full_disk)
    inv.open_investigation(folder).close()
    assert ran == []
    monkeypatch.undo()
    monkeypatch.setitem(repairs.REPAIRS, "later", lambda session, where: ran.append(1))
    inv.open_investigation(folder).close()
    assert ran == [1] and len(_repair_backups(folder)) == 1
