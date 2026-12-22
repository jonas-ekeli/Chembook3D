"""Command-line entry point: `chembook3d` starts the local server and opens the browser;
`chembook3d mcp` runs the MCP server through which Claude works in it (D91);
`chembook3d shortcut` creates the shortcut that starts it without a terminal (D107);
`chembook3d claude-stop` is the Claude panel's Stop hook while Claude works on its own (D231), and
`chembook3d claude-prompt` its UserPromptSubmit hook (D287)."""

import argparse
import gc
import platform
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

# The web app (fastapi, the routes, the database) is imported in main() only when the server
# starts: the Claude panel's hooks run this module on every turn and need none of it.

HOST = "127.0.0.1"  # loopback only (NFR-SEC-01)
KEEP_ALIVE = 60  # seconds an idle connection stays open
GC_THRESHOLD = (2_000, 10, 10)  # see main()


def running_in_wsl() -> bool:
    if platform.system() != "Linux":
        return False
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def open_browser(url: str) -> None:
    """Open the app in a browser tab. Under WSL that is the Windows default browser: the Linux
    side usually has none, and xdg-open only prints an error there."""
    if running_in_wsl():
        explorer = shutil.which("explorer.exe")
        if explorer is not None:
            # explorer.exe returns 1 even when it opened the page, so its result is not checked.
            subprocess.run([explorer, url], cwd="/", capture_output=True)
        return
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["saga-ts-bundle"]:
        import json

        from chembook3d.remote.saga_ts_bundle import export_bundle

        parser = argparse.ArgumentParser(prog="chembook3d saga-ts-bundle")
        parser.add_argument("parent", type=Path, help="Archived constrained pre-optimization .inp")
        parser.add_argument("child", type=Path, help="Reviewed unconstrained project TS .inp")
        parser.add_argument("destination", type=Path, help="New private bundle directory")
        parser.add_argument("--parent-job-id", required=True)
        parser.add_argument("--mode-index", required=True, type=int)
        args = parser.parse_args(argv[1:])
        try:
            review = export_bundle(
                args.parent, args.child, args.parent_job_id, args.mode_index, args.destination
            )
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        print(json.dumps(review, indent=2))
        return
    if argv[:1] == ["saga-probe"]:
        import asyncio
        import json

        from chembook3d.remote import client

        parser = argparse.ArgumentParser(prog="chembook3d saga-probe")
        parser.add_argument("server", nargs="?", default="saga", help="Saved Saga server ID")
        args = parser.parse_args(argv[1:])
        try:
            reply = asyncio.run(client.call("saga_probe", server=args.server, timeout=16))
        except client.KeeperError as exc:
            if "Unknown operation" in str(exc):
                parser.exit(
                    1, "The open HPC login uses an older keeper. See the Saga test procedure.\n"
                )
            parser.exit(1, f"{exc}\n")
        print(json.dumps(reply["probe"]))
        return
    if argv[:1] == ["mcp"]:  # D91: the MCP server for Claude, beside the running app
        from chembook3d.mcp_server import main as mcp_main

        mcp_main(argv[1:])
        return
    if argv[:1] == ["claude-stop"]:  # D231: the panel's Stop hook while Claude works alone
        from chembook3d.keep_going import hook_main

        hook_main(argv[1:])
        return
    if argv[:1] == ["claude-prompt"]:  # D287: the panel's UserPromptSubmit hook, alone
        from chembook3d.keep_going import prompt_main

        prompt_main(argv[1:])
        return
    if argv[:1] == ["shortcut"]:  # D107: the one-click launcher's shortcut
        from chembook3d.shortcut import main as shortcut_main

        shortcut_main(argv[1:])
        return
    parser = argparse.ArgumentParser(prog="chembook3d", description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    # D107: started by the launcher, which has opened the tab already; the server then stops
    # when the last tab closes, and the tabs show the launcher's notices.
    parser.add_argument("--launched", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--notice", action="append", default=[], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    import uvicorn

    from chembook3d.app import create_app, static_dir

    url = f"http://{HOST}:{args.port}/"
    if args.launched:
        print(f"Chembook3D is running at {url}, started by the launcher", flush=True)
    else:
        # Without a desktop browser no tab opens; the address is then opened by hand.
        print(f"Chembook3D is running at {url} (press Ctrl+C to stop)", flush=True)
    if static_dir() is None:
        print(
            "The interface has not been built. Stop the server and run: "
            "uv run python scripts/build_frontend.py",
            flush=True,
        )
    if not (args.no_browser or args.launched):
        threading.Timer(1.0, open_browser, args=(url,)).start()
    app = create_app(launched=args.launched, notices=args.notice)
    # The imports and records keep hundreds of thousands of objects alive; with the default
    # threshold of Python 3.11 and 3.12 (700), full garbage collections took about half of a
    # canvas request. 2000 is the default from 3.13; much higher ones cost 200 MB more memory.
    gc.set_threshold(*GC_THRESHOLD)
    # Open long polls and terminals would otherwise hold up a shut-down. An idle connection is
    # kept for a minute, not uvicorn's 5 s: a client that reuses one just as the server drops it
    # gets a reset (Playwright's request context on the Windows runners, "socket hang up").
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=HOST,
            port=args.port,
            timeout_graceful_shutdown=5,
            timeout_keep_alive=KEEP_ALIVE,
        )
    )
    # Shut down in the app (D107) stops the server as Ctrl+C does.
    app.state.lifetime.exit = lambda: setattr(server, "should_exit", True)
    try:
        server.run()
    except KeyboardInterrupt:
        # uvicorn stops cleanly on Ctrl+C, then raises the signal again for the caller, which
        # asyncio turns into a KeyboardInterrupt. Ctrl+C is the normal way to stop, so it ends
        # with status 0 and no traceback, on Linux and Windows alike.
        pass


if __name__ == "__main__":
    main()
