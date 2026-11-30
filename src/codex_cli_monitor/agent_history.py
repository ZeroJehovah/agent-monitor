"""Record bounded, body-free local agent process/session transitions."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Iterable, Mapping

from .models import DISPLAY_STATUSES, CodexSession, normalize_waiting_reason


AGENT_HISTORY_RETENTION_SECONDS = 24 * 60 * 60
AGENT_HISTORY_CHECKPOINT_SECONDS = 60.0
AGENT_HISTORY_HEARTBEAT_SECONDS = 1.0
AGENT_HISTORY_MAX_BYTES = 128 * 1024 * 1024
AGENT_HISTORY_MAX_SESSIONS = 256
AGENT_HISTORY_MAX_LINE_BYTES = 2 * 1024 * 1024
_PRUNE_INTERVAL_SECONDS = 60.0


def default_agent_history_path() -> Path:
    state_home = os.environ.get("XDG_STATE_HOME")
    root = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return root / "codex-cli-monitor" / "agent-history"


class AgentHistoryRecorder:
    """Append process/session changes to private, per-minute JSONL files.

    Each minute starts with a complete state checkpoint, so a historical query
    reads only one small file. Old files are removed and the partial file at the
    24-hour boundary is compacted, avoiding repeated rewrites of the full day.
    Records contain no command lines or conversation/tool content.
    """

    def __init__(
        self,
        path: Path | None = None,
        retention_seconds: int = AGENT_HISTORY_RETENTION_SECONDS,
        checkpoint_seconds: float = AGENT_HISTORY_CHECKPOINT_SECONDS,
    ) -> None:
        self.path = (path or default_agent_history_path()).expanduser()
        self.retention_seconds = max(60, int(retention_seconds))
        self.checkpoint_seconds = max(1.0, float(checkpoint_seconds))
        self._lock = threading.Lock()
        self._active: dict[str, dict] = {}
        self._current_minute: int | None = None
        self._current_file: Path | None = None
        self._last_checkpoint: float | None = None
        self._last_heartbeat: float | None = None
        self._last_prune = 0.0
        self._record_count = 0
        self._size_bytes = 0
        self._last_record_at: float | None = None
        self._last_error: str | None = None
        self._dropped_sessions = 0
        self._needs_checkpoint = True
        self._load_existing()

    def record(
        self,
        sessions: Iterable[CodexSession],
        observed_at: float | None = None,
        server_id: str | None = None,
    ) -> None:
        """Record one successful observation; filesystem failures stay fail-open."""
        now = time.time() if observed_at is None else float(observed_at)
        try:
            current = self._sessions_by_key(sessions, server_id or "local")
            with self._lock:
                minute = _minute_start(now)
                if minute != self._current_minute:
                    self._current_minute = minute
                    self._current_file = self._file_for_minute(minute)
                    self._last_checkpoint = None
                    self._last_heartbeat = None
                    self._record_count = 0
                    self._needs_checkpoint = True

                pending: list[dict] = []
                for key, item in current.items():
                    previous = self._active.get(key)
                    if previous is not None:
                        # procfs derives wall time from time.time() - uptime;
                        # that estimate jitters by milliseconds between scans.
                        # Keep the first observed value stable for this exact
                        # PID/start_ticks identity so it cannot create a fake
                        # change event on every poll.
                        item["started_at"] = previous.get("started_at")
                    if previous is None:
                        event = "started"
                    elif previous != item:
                        event = "changed"
                    else:
                        continue
                    pending.append(
                        {
                            "record_type": "transition",
                            "event": event,
                            "observed_at": now,
                            **item,
                        }
                    )

                for key, item in self._active.items():
                    if key not in current:
                        pending.append(
                            {
                                "record_type": "transition",
                                "event": "ended",
                                "observed_at": now,
                                **item,
                            }
                        )

                checkpoint_due = (
                    self._needs_checkpoint
                    or self._last_checkpoint is None
                    or now - self._last_checkpoint >= self.checkpoint_seconds
                )
                heartbeat_due = (
                    self._last_heartbeat is None
                    or now - self._last_heartbeat >= AGENT_HISTORY_HEARTBEAT_SECONDS
                )
                if checkpoint_due:
                    pending.append(
                        {
                            "record_type": "checkpoint",
                            "observed_at": now,
                            "sessions": list(current.values()),
                            "dropped_sessions": self._dropped_sessions,
                        }
                    )
                if heartbeat_due:
                    pending.append(
                        {
                            "record_type": "heartbeat",
                            "observed_at": now,
                            "session_count": len(current),
                        }
                    )

                if pending:
                    if self._size_bytes > AGENT_HISTORY_MAX_BYTES:
                        self._prune(now)
                    bytes_written = self._append_records(pending)
                    self._size_bytes += bytes_written
                    self._record_count += len(pending)
                    self._last_record_at = now
                    self._last_error = None
                self._active = current
                if checkpoint_due:
                    self._last_checkpoint = now
                    self._needs_checkpoint = False
                if heartbeat_due:
                    self._last_heartbeat = now
                if now - self._last_prune >= _PRUNE_INTERVAL_SECONDS:
                    self._prune(now)
                    self._last_prune = now
        except (OSError, ValueError, TypeError):
            # Monitoring and CLI workflows must continue if local diagnostics
            # storage is unavailable or full.
            with self._lock:
                self._last_error = "history_write_failed"

    def health(self) -> dict[str, object]:
        with self._lock:
            return {
                "enabled": True,
                "path": str(self.path),
                "format": "per-minute JSONL",
                "retention_seconds": self.retention_seconds,
                "checkpoint_seconds": self.checkpoint_seconds,
                "heartbeat_seconds": AGENT_HISTORY_HEARTBEAT_SECONDS,
                "active_sessions": len(self._active),
                "current_file_record_count": self._record_count,
                "dropped_sessions": self._dropped_sessions,
                "size_bytes": self._size_bytes,
                "last_record_at": self._last_record_at,
                "last_error": self._last_error,
            }

    def _sessions_by_key(
        self,
        sessions: Iterable[CodexSession],
        server_id: str,
    ) -> dict[str, dict]:
        result: dict[str, dict] = {}
        ordered = sorted(
            sessions,
            key=lambda session: (
                session.cli_type,
                session.root.pid,
                session.root.started_at or 0.0,
                session.instance_id or "",
            ),
        )
        self._dropped_sessions = max(0, len(ordered) - AGENT_HISTORY_MAX_SESSIONS)
        for session in ordered[:AGENT_HISTORY_MAX_SESSIONS]:
            root = session.root
            pid = int(root.pid)
            started_at = _optional_timestamp(root.started_at)
            start_ticks = (
                int(root.start_ticks)
                if isinstance(root.start_ticks, int) and root.start_ticks > 0
                else None
            )
            cli_type = _limited_string(session.cli_type, 32) or "unknown"
            instance_id = _limited_string(session.instance_id, 160) or ""
            process_start_identity = (
                f"ticks:{start_ticks}"
                if start_ticks is not None
                else f"seconds:{int(started_at) if started_at is not None else 'unknown'}"
            )
            identity = "\0".join(
                (
                    server_id[:128], cli_type, str(pid), process_start_identity,
                    instance_id,
                )
            )
            key = hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()
            item = {
                "key": key,
                "server_id": server_id[:128],
                "cli_type": cli_type,
                "program": _limited_string(root.command_name, 128),
                "pid": pid,
                "ppid": int(root.ppid) if root.ppid is not None else None,
                "started_at": started_at,
                "start_ticks": start_ticks,
                "directory": _limited_string(root.cwd, 4096),
                "session_id": _limited_string(session.session_id, 256),
                "turn_id": _limited_string(session.turn_id, 256),
                "status": session.display_status
                if session.display_status in DISPLAY_STATUSES
                else "运行中",
                "waiting_reason": normalize_waiting_reason(session.waiting_reason),
                "instance_id": instance_id or None,
            }
            result[key] = item
        return result

    def _file_for_minute(self, minute: int) -> Path:
        stamp = dt.datetime.fromtimestamp(minute, dt.timezone.utc).strftime(
            "%Y%m%dT%H%MZ"
        )
        return self.path / f"{self.path.name}-{stamp}.jsonl"

    def _history_files(self) -> list[Path]:
        try:
            return sorted(self.path.glob(f"{self.path.name}-*.jsonl"))
        except OSError:
            return []

    def _append_records(self, records: list[dict]) -> int:
        if self._current_file is None:
            raise OSError("agent history file is not selected")
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.path, 0o700)
        except OSError:
            pass
        encoded_rows = []
        for record in records:
            encoded = (
                json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            ).encode("utf-8")
            if len(encoded) > AGENT_HISTORY_MAX_LINE_BYTES:
                raise ValueError("agent history record exceeds size limit")
            encoded_rows.append(encoded)
        total = sum(len(row) for row in encoded_rows)
        if self._size_bytes + total > AGENT_HISTORY_MAX_BYTES:
            raise OSError("agent history size limit reached")
        descriptor = os.open(
            self._current_file,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        try:
            os.fchmod(descriptor, 0o600)
            for encoded in encoded_rows:
                view = memoryview(encoded)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short agent history write")
                    view = view[written:]
        finally:
            os.close(descriptor)
        return total

    def _load_existing(self) -> None:
        files = self._history_files()
        for path in files:
            try:
                self._size_bytes += path.stat().st_size
            except OSError:
                continue
        for path in reversed(files):
            try:
                records = list(_read_records(path))
            except OSError:
                continue
            if not records:
                continue
            self._current_file = path
            self._current_minute = _minute_from_file(path, self.path.name)
            if self._current_minute is None:
                self._current_minute = _minute_start(
                    _optional_timestamp(records[-1].get("observed_at")) or time.time()
                )
            self._record_count = len(records)
            for record in records:
                self._apply_record(record)
            self._needs_checkpoint = self._last_checkpoint is None
            self._last_record_at = _optional_timestamp(records[-1].get("observed_at"))
            break

    def _apply_record(self, record: Mapping) -> None:
        kind = record.get("record_type")
        if kind == "checkpoint":
            sessions = record.get("sessions")
            if isinstance(sessions, list):
                self._active = {
                    item["key"]: dict(item)
                    for item in sessions
                    if isinstance(item, dict) and isinstance(item.get("key"), str)
                }
            at = _optional_timestamp(record.get("observed_at"))
            if at is not None:
                self._last_checkpoint = at
            return
        if kind == "heartbeat":
            at = _optional_timestamp(record.get("observed_at"))
            if at is not None:
                self._last_heartbeat = at
            return
        if kind != "transition":
            return
        key = record.get("key")
        if not isinstance(key, str):
            return
        event = record.get("event")
        if event == "ended":
            self._active.pop(key, None)
        elif event in {"started", "changed"}:
            fields = (
                "key", "server_id", "cli_type", "program", "pid", "ppid",
                "started_at", "start_ticks", "directory", "session_id", "turn_id", "status",
                "waiting_reason", "instance_id",
            )
            self._active[key] = {name: record.get(name) for name in fields}

    def _prune(self, now: float) -> None:
        cutoff = now - self.retention_seconds
        files = self._history_files()
        for path in files:
            minute = _minute_from_file(path, self.path.name)
            if minute is None:
                continue
            if minute + 60 <= cutoff:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if minute > cutoff:
                continue
            try:
                records = list(_read_records(path))
            except OSError:
                continue
            if not records:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            baseline = _state_at(records, cutoff)
            retained = [
                record
                for record in records
                if (_optional_timestamp(record.get("observed_at")) or 0.0) > cutoff
            ]
            has_checkpoint = any(
                record.get("record_type") == "checkpoint"
                and (_optional_timestamp(record.get("observed_at")) or float("inf"))
                <= cutoff
                for record in records
            )
            if has_checkpoint:
                retained.insert(
                    0,
                    {
                        "record_type": "checkpoint",
                        "observed_at": cutoff,
                        "sessions": list(baseline.values()),
                        "dropped_sessions": self._dropped_sessions,
                    },
                )
            self._replace_records(path, retained)
        self._size_bytes = sum(
            path.stat().st_size
            for path in self._history_files()
            if path.exists()
        )

    def _replace_records(self, path: Path, records: list[dict]) -> None:
        temporary = path.with_name(path.name + ".tmp")
        encoded_rows = [
            (
                json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            ).encode("utf-8")
            for record in records
        ]
        total = sum(len(row) for row in encoded_rows)
        if total > AGENT_HISTORY_MAX_BYTES:
            raise ValueError("agent history exceeds size limit")
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            os.fchmod(descriptor, 0o600)
            for encoded in encoded_rows:
                view = memoryview(encoded)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short agent history rewrite")
                    view = view[written:]
        except Exception:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise
        finally:
            os.close(descriptor)
        if records:
            os.replace(temporary, path)
        else:
            temporary.unlink(missing_ok=True)
            path.unlink(missing_ok=True)


def _read_records(path: Path) -> Iterable[dict]:
    with path.open("rb") as stream:
        for line in stream:
            if len(line) > AGENT_HISTORY_MAX_LINE_BYTES or not line.endswith(b"\n"):
                continue
            try:
                record = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(record, dict):
                yield record


def _state_at(records: Iterable[Mapping], at: float) -> dict[str, dict]:
    active: dict[str, dict] = {}
    for record in records:
        observed_at = _optional_timestamp(record.get("observed_at"))
        if observed_at is None or observed_at > at:
            continue
        kind = record.get("record_type")
        if kind == "checkpoint":
            sessions = record.get("sessions")
            if isinstance(sessions, list):
                active = {
                    item["key"]: dict(item)
                    for item in sessions
                    if isinstance(item, dict) and isinstance(item.get("key"), str)
                }
            continue
        key = record.get("key")
        if not isinstance(key, str):
            continue
        if record.get("event") == "ended":
            active.pop(key, None)
        elif record.get("event") in {"started", "changed"}:
            fields = (
                "key", "server_id", "cli_type", "program", "pid", "ppid",
                "started_at", "start_ticks", "directory", "session_id", "turn_id", "status",
                "waiting_reason", "instance_id",
            )
            active[key] = {name: record.get(name) for name in fields}
    return active


def _minute_start(timestamp: float) -> int:
    return int(timestamp // 60) * 60


def _minute_from_file(path: Path, prefix: str) -> int | None:
    marker = f"{prefix}-"
    if not path.name.startswith(marker) or not path.name.endswith(".jsonl"):
        return None
    try:
        value = path.name[len(marker):-6]
        parsed = dt.datetime.strptime(value, "%Y%m%dT%H%MZ").replace(
            tzinfo=dt.timezone.utc
        )
        return int(parsed.timestamp())
    except ValueError:
        return None


def _limited_string(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(character for character in value if character.isprintable())
    return cleaned[:limit] or None


def _optional_timestamp(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value <= 0 or value != value or value in {float("inf"), float("-inf")}:
        return None
    return value
