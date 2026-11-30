from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

from codex_cli_monitor.agent_history import AgentHistoryRecorder, _read_records, _state_at
from codex_cli_monitor.models import (
    STATUS_RUNNING,
    STATUS_SUCCESS,
    STATUS_WAITING,
    CodexSession,
    Inference,
    ProcessInfo,
)


class AgentHistoryTests(unittest.TestCase):
    def test_records_transitions_and_reconstructs_state_at_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            recorder = AgentHistoryRecorder(path, checkpoint_seconds=60)
            base = 1_800_000_000.0

            recorder.record((make_session(STATUS_RUNNING),), base, "test-host")
            recorder.record((make_session(STATUS_WAITING),), base + 1, "test-host")
            recorder.record((make_session(STATUS_SUCCESS),), base + 2, "test-host")
            recorder.record((), base + 3, "test-host")

            records = _all_records(path)
            self.assertEqual(
                [row["event"] for row in records if row.get("record_type") == "transition"],
                ["started", "changed", "changed", "ended"],
            )
            self.assertEqual(_status_at(records, base), STATUS_RUNNING)
            self.assertEqual(_status_at(records, base + 1), STATUS_WAITING)
            self.assertEqual(_status_at(records, base + 2), STATUS_SUCCESS)
            self.assertEqual(_state_at(records, base + 3), {})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(file.stat().st_mode) == 0o600 for file in _files(path)))

    def test_reloads_open_process_and_marks_it_ended_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            base = 1_800_000_000.0
            AgentHistoryRecorder(path).record(
                (make_session(STATUS_RUNNING),), base, "test-host"
            )

            resumed_writer = AgentHistoryRecorder(path)
            resumed_writer.record((), base + 2, "test-host")

            records = _all_records(path)
            state_before_end = _state_at(records, base + 1)
            self.assertEqual(
                next(iter(state_before_end.values()))["status"], STATUS_RUNNING
            )
            self.assertEqual(_state_at(records, base + 2), {})

    def test_process_identity_uses_stable_start_ticks_not_wall_time_estimate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history"
            base = 1_800_000_000.0
            first = make_session(STATUS_RUNNING, started_at=base, start_ticks=123456)
            jittered = make_session(
                STATUS_RUNNING,
                started_at=base + 0.003,
                start_ticks=123456,
            )
            recorder = AgentHistoryRecorder(path)
            recorder.record((first,), base + 2, "test-host")
            recorder.record((jittered,), base + 3, "test-host")

            records = _all_records(path)
            transitions = [row for row in records if row.get("record_type") == "transition"]
            self.assertEqual([row["event"] for row in transitions], ["started"])
            self.assertEqual(transitions[0]["start_ticks"], 123456)

    def test_new_minute_checkpoint_restores_process_state_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history"
            base = 1_800_000_000.0
            session = make_session(STATUS_RUNNING)
            AgentHistoryRecorder(path).record((session,), base, "test-host")
            AgentHistoryRecorder(path).record((session,), base + 60, "test-host")

            resumed_writer = AgentHistoryRecorder(path)
            resumed_writer.record((), base + 61, "test-host")

            at_start_of_new_minute = _all_records(path)
            self.assertEqual(
                _status_at(at_start_of_new_minute, base + 60), STATUS_RUNNING
            )
            self.assertEqual(_state_at(at_start_of_new_minute, base + 61), {})

    def test_prune_removes_expired_minute_and_keeps_current_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            recorder = AgentHistoryRecorder(
                path,
                retention_seconds=60,
                checkpoint_seconds=10,
            )
            base = 1_800_000_000.0
            session = make_session(STATUS_RUNNING)
            recorder.record((session,), base, "test-host")
            recorder.record((session,), base + 61, "test-host")

            self.assertEqual(len(_files(path)), 2)
            records = _all_records(path)
            self.assertEqual(_status_at(records, base + 61), STATUS_RUNNING)
            self.assertTrue(all(item.get("observed_at", 0) >= base + 1 for item in records))

    def test_history_contains_no_session_content_or_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            # These fields exist on the observed object but are deliberately not
            # copied into the durable history schema.
            session = make_session(
                STATUS_RUNNING,
                cmdline=("codex", "--prompt", "private prompt marker"),
                inference=Inference(
                    status="running_hook",
                    confidence=1.0,
                    evidence=(),
                    limitations=("private assistant marker",),
                ),
            )
            AgentHistoryRecorder(path).record((session,), 1_800_000_000, "test-host")
            text = "\n".join(file.read_text(encoding="utf-8") for file in _files(path))
            self.assertNotIn("private prompt marker", text)
            self.assertNotIn("private assistant marker", text)
            for line in text.splitlines():
                row = json.loads(line)
                self.assertNotIn("cmdline", row)
                self.assertNotIn("inference", row)


def make_session(
    status: str,
    cmdline: tuple[str, ...] = ("codex", "--prompt", "must not be recorded"),
    inference: Inference | None = None,
    started_at: float = 1_799_999_000.0,
    start_ticks: int | None = 1_234_000,
) -> CodexSession:
    return CodexSession(
        root=ProcessInfo(
            pid=4321,
            ppid=1234,
            comm="codex",
            state="S",
            cmdline=cmdline,
            cwd="/work/example",
            exe="/usr/bin/codex",
            tty="/dev/pts/2",
            tty_nr=34816,
            elapsed_seconds=10.0,
            cpu_seconds=1.0,
            started_at=started_at,
            start_ticks=start_ticks,
        ),
        descendants=(),
        connections=(),
        inference=inference or Inference(status="running_hook", confidence=1.0, evidence=()),
        display_status=status,
        cli_type="codex",
        session_id="session-1",
        turn_id="turn-1" if status != STATUS_SUCCESS else "turn-2",
    )


def _status_at(records: list[dict], at: float) -> str | None:
    rows = _state_at(records, at)
    return next(iter(rows.values())).get("status") if rows else None


def _files(path: Path) -> list[Path]:
    return sorted(path.glob("*.jsonl")) if path.is_dir() else [path]


def _all_records(path: Path) -> list[dict]:
    return [row for file in _files(path) for row in _read_records(file)]


if __name__ == "__main__":
    unittest.main()
