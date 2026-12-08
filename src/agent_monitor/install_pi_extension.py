"""Atomic, removable installation of the official-API Pi observer extension."""
from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
from importlib.resources import files
from pathlib import Path

MARKER = b"// agent-monitor Pi extension v1\n"
FILE_NAME = "agent-monitor.js"
RELOAD_HINT = "If Pi is already running, use /reload or restart it to apply this change."
EXTENSION_MODE = 0o644


def default_pi_agent_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi/agent")


def extension_source() -> bytes:
    return files("agent_monitor").joinpath("pi_assets/agent-monitor.mjs").read_bytes()


def extension_path(agent_dir: Path) -> Path:
    return agent_dir / "extensions" / FILE_NAME


def _existing(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError("refusing a symlink, special file, or oversized extension")
    payload = path.read_bytes()
    if not payload.startswith(MARKER):
        raise ValueError("refusing to modify an extension not owned by Agent Monitor")
    return payload


def extension_status(agent_dir: Path | None = None) -> dict:
    """Report whether the installed extension matches the packaged one.

    The result stays non-secret: one path and a bounded detail label. A stale
    extension keeps writing to its own snapshot directory, so an upgrade that
    renamed that directory would otherwise look like "no Pi sessions".
    """
    directory = (agent_dir or default_pi_agent_dir()).expanduser()
    path = extension_path(directory)
    try:
        packaged = extension_source()
    except (OSError, ValueError):
        return {"path": str(path), "current": False, "detail": "packaged_unavailable"}
    try:
        installed = _existing(path)
    except ValueError:
        return {"path": str(path), "current": False, "detail": "unusable"}
    except OSError:
        return {"path": str(path), "current": False, "detail": "unreadable"}
    if installed is None:
        detail = "missing"
    elif installed == packaged:
        detail = "current"
    else:
        detail = "outdated"
    return {"path": str(path), "current": detail == "current", "detail": detail}


def install_extension(agent_dir: Path) -> bool:
    path = extension_path(agent_dir)
    payload = extension_source()
    if not payload.startswith(MARKER):
        raise ValueError("unrecognized packaged Pi extension")
    if _existing(path) == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".agent-monitor-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(name, EXTENSION_MODE)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return True


def uninstall_extension(agent_dir: Path) -> bool:
    path = extension_path(agent_dir)
    if _existing(path) is None:
        return False
    path.unlink()
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install the optional Pi 1.8+ lifecycle observer")
    parser.add_argument("--agent-dir", type=Path, default=default_pi_agent_dir())
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--check", action="store_true")
    operations.add_argument("--uninstall", action="store_true")
    args = parser.parse_args(argv)
    directory = args.agent_dir.expanduser()
    try:
        if args.check:
            status = extension_status(directory)
            print(f"Pi extension: {status['detail']} ({status['path']})")
            return 0 if status["current"] else 1
        if args.uninstall:
            changed = uninstall_extension(directory)
            state = "uninstalled" if changed else "not installed"
        else:
            changed = install_extension(directory)
            state = "updated" if changed else "unchanged"
        print(f"Pi extension: {state} ({extension_path(directory)})")
        if changed:
            print(RELOAD_HINT)
        return 0
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
