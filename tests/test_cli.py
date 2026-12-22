from chembook3d import cli


def test_server_binds_to_loopback_only():
    # NFR-SEC-01: the backend must never listen on external interfaces.
    assert cli.HOST == "127.0.0.1"


def test_wsl_opens_the_windows_browser(monkeypatch):
    # Under WSL xdg-open has no browser and prints a gio error; explorer.exe opens the Windows one.
    calls = []
    monkeypatch.setattr(cli, "running_in_wsl", lambda: True)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/mnt/c/Windows/{name}")
    monkeypatch.setattr(cli.subprocess, "run", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: calls.append(["webbrowser", url]))
    cli.open_browser("http://127.0.0.1:8765/")
    assert calls == [["/mnt/c/Windows/explorer.exe", "http://127.0.0.1:8765/"]]


def test_ctrl_c_stops_without_a_traceback(monkeypatch, capsys):
    # uvicorn raises SIGINT again after a clean stop; Ctrl+C must not end in a traceback.
    import uvicorn

    from chembook3d.app import shutdown_sync_line
    from chembook3d.sync import MESSAGES, SyncStatus

    def interrupted(server):
        raise KeyboardInterrupt

    monkeypatch.setattr(uvicorn.Server, "run", interrupted)
    thresholds = []  # not set for real: it would stay for the rest of the test run
    monkeypatch.setattr(cli.gc, "set_threshold", lambda *t: thresholds.append(t))
    cli.main(["--no-browser"])  # returns, so the exit status is 0
    assert thresholds == [cli.GC_THRESHOLD]
    line = shutdown_sync_line("RuCAAC", SyncStatus("diverged", MESSAGES["diverged"]))
    assert line == (
        "Chembook3D sync of RuCAAC: This computer and GitHub both have changes (not pushed; "
        "when you next open it, Chembook3D asks which copy to keep)."
    )
