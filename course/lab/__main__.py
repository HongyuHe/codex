import argparse
import fcntl
import os
import secrets

from aiohttp import web

from .config import ROOT, Settings, digest


def main():
    parser = argparse.ArgumentParser(description="Run a Twinet course workspace on loopback.")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--config", default="course.toml")
    parser.add_argument("--data")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--issue-code", action="store_true")
    args = parser.parse_args()
    if args.issue_code:
        code = secrets.token_urlsafe(24)
        print(f"Private access code  {code}\nRoster code_hash     {digest(code)}")
        return
    from .server import Server

    os.umask(0o077)
    try:
        settings = Settings(args.config, args.port, args.codex, args.data, args.demo)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(f"Check the course configuration. {exc}")
    if not (ROOT / "web/dist/index.html").exists():
        parser.error("Build the student UI with npm --prefix web run build first.")
    settings.data.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (settings.data / "server.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("A course server already owns this data directory.")
        marker = settings.data / "mode"
        mode = "demo" if args.demo else "course"
        if marker.exists() and marker.read_text() != mode:
            parser.error("Use separate data directories for demo and course sessions.")
        marker.write_text(mode)
        web.run_app(Server(settings).app(), host="127.0.0.1", port=args.port, access_log=None)


if __name__ == "__main__":
    main()
