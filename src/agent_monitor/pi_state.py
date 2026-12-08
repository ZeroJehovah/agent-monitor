"""Read only the body-free snapshots emitted by the optional Pi extension."""

from __future__ import annotations

import json
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .install_pi_extension import extension_status
from .models import (
    ProcessInfo, STATUS_FAILURE, STATUS_RUNNING, STATUS_SUCCESS, STATUS_WAITING,
)

MAX_RECORD_BYTES = 8192
STATUSES = {
    "running": STATUS_RUNNING, "waiting": STATUS_WAITING,
    "success": STATUS_SUCCESS, "failure": STATUS_FAILURE,
}
WAITING_KINDS = {"select", "confirm", "input", "editor", "custom"}
FIELDS = {
    "schema_version", "pid", "start_ticks", "boot_id", "session_id", "turn_id",
    "directory", "status", "waiting_reason", "updated_at",
}


@dataclass(frozen=True)
class PiSessionState:
    session_id: str
    turn_id: str
    directory: str
    status: str
    waiting_reason: str | None


def default_pi_state_dir() -> Path:
    return pi_state_dir()


def pi_state_dir(env: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if env is None else env
    base = Path(environment.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "agent-monitor" / "pi"


def pi_session_state(
    process: ProcessInfo,
    *,
    proc_root: Path = Path("/proc"),
    state_dir: Path | None = None,
) -> PiSessionState | None:
    if not process.start_ticks or not process.tty:
        return None
    path = (state_dir or pi_state_dir()) / f"{process.pid}.json"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECORD_BYTES:
                return None
            record = json.loads(
                handle.read(MAX_RECORD_BYTES + 1),
                object_pairs_hook=_strict_object,
            )
        if not isinstance(record, dict) or set(record) != FIELDS:
            return None
        if type(record["schema_version"]) is not int or record["schema_version"] != 1:
            return None
        if type(record["pid"]) is not int:
            return None
        if record["pid"] != process.pid or record["start_ticks"] != str(process.start_ticks):
            return None
        boot = (proc_root / "sys/kernel/random/boot_id").read_text().strip()
        if not boot or record["boot_id"] != boot:
            return None
        session = record["session_id"]
        turn = record["turn_id"]
        if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)
                   for value in (session, turn)):
            return None
        directory = record["directory"]
        if (
            not isinstance(directory, str)
            or not directory.startswith("/")
            or len(directory) > 4096
            or any(ord(character) < 32 or ord(character) == 127 for character in directory)
        ):
            return None
        # Pi may switch a session's workspace without changing the engine cwd.
        # This exact process registration is the authoritative session directory.
        updated = record["updated_at"]
        if type(updated) not in (int, float) or not math.isfinite(updated):
            return None
        if process.started_at is not None and updated < process.started_at:
            return None
        status = STATUSES.get(record["status"])
        if status is None:
            return None
        reason = record["waiting_reason"]
        if status == STATUS_WAITING:
            if reason not in WAITING_KINDS:
                return None
        elif reason is not None:
            return None
        return PiSessionState(session, turn, directory, status, reason)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate snapshot field")
        result[key] = value
    return result


def pi_state_health() -> dict:
    directory = pi_state_dir()
    count = 0
    try:
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= 256:
                    break
                if re.fullmatch(r"\d+\.json", entry.name) and entry.is_file(follow_symlinks=False):
                    count += 1
    except OSError:
        pass
    # A stale extension keeps writing to the directory it was built for, which
    # looks exactly like "Pi never submitted work" while records pile up
    # somewhere the monitor no longer reads. Compare installed bytes with the
    # packaged ones so that state is visible without reading any session data.
    extension = extension_status()
    healthy = extension["detail"] in {"current", "missing"}
    payload = {
        "state_dir": str(directory),
        "state_dir_exists": directory.is_dir(),
        "record_count": count,
        "healthy": healthy,
        "extension": extension,
    }
    if extension["detail"] == "outdated":
        payload["remedy"] = (
            "run agent-monitor-install-pi-extension, then /reload or restart Pi"
        )
    elif not healthy:
        payload["remedy"] = (
            "move the unowned extension file away, then install the packaged one"
        )
    return payload
