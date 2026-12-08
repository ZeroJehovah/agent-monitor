from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from agent_monitor.classify import is_pi_process
from agent_monitor.monitor import discover_sessions
from agent_monitor.pi_state import (
    STATUSES,
    default_pi_state_dir,
    pi_session_state,
    pi_state_dir,
    pi_state_health,
)
from agent_monitor.procfs import read_processes
from tests.test_monitor import _write_common_proc, _write_process

BOOT_ID = "0199f6c2-ee9a-7b66-b1f7-ff0db8b0f581"


class PiStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.proc = root / "proc"
        self.proc.mkdir()
        (self.proc / "sys" / "kernel" / "random").mkdir(parents=True)
        (self.proc / "sys" / "kernel" / "random" / "boot_id").write_text(BOOT_ID, encoding="utf-8")
        _write_common_proc(self.proc)
        self.state_dir = root / "state"
        (self.state_dir / "agent-monitor" / "pi").mkdir(parents=True)
        self.pid = 400
        _write_process(
            self.proc, self.pid, "pi", "S", 1,
            ["/usr/local/bin/pi"], "/work/pi",
        )
        self.processes = read_processes(self.proc)
        self.process = self.processes[self.pid]

    def _write(self, **changes: object) -> None:
        record = {
            "schema_version": 1,
            "pid": self.pid,
            "start_ticks": str(self.process.start_ticks),
            "boot_id": BOOT_ID,
            "session_id": "session-pi",
            "turn_id": "turn-pi",
            "directory": "/work/pi",
            "status": "running",
            "waiting_reason": None,
            "updated_at": self.process.started_at + 1,
        }
        record.update(changes)
        (self.state_dir / "agent-monitor" / "pi" / f"{self.pid}.json").write_text(
            json.dumps(record), encoding="utf-8"
        )

    def test_exact_registration_produces_a_pi_session(self) -> None:
        self._write()
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_dir)}):
            sessions = discover_sessions(self.proc, codex_home=self.state_dir / "codex")
        self.assertEqual(len(sessions), 1)
        session = sessions[0]
        self.assertEqual(session.cli_type, "pi")
        self.assertEqual(session.display_status, "运行中")
        self.assertEqual(session.root.cwd, "/work/pi")
        self.assertEqual(session.binding_method, "pi_extension_registration")
        self.assertEqual(session.binding_confidence, 1.0)

    def test_waiting_reason_and_terminal_statuses_survive(self) -> None:
        for status, expected, reason in (
            ("running", STATUSES["running"], None),
            ("waiting", STATUSES["waiting"], "confirm"),
            ("success", STATUSES["success"], None),
            ("failure", STATUSES["failure"], None),
        ):
            with self.subTest(status=status):
                self._write(status=status, waiting_reason=reason)
                state = pi_session_state(
                    self.process,
                    proc_root=self.proc,
                    state_dir=self.state_dir / "agent-monitor" / "pi",
                )
                self.assertEqual(state.status, expected)
                self.assertEqual(state.waiting_reason, reason)

    def test_pid_reuse_boot_change_and_malformed_records_fail_closed(self) -> None:
        changes = (
            {"pid": 401},
            {"start_ticks": str(self.process.start_ticks + 1)},
            {"boot_id": "other-boot"},
            {"session_id": "not valid"},
            {"turn_id": None},
            {"updated_at": self.process.started_at - 5},
            {"status": "unknown"},
            {"waiting_reason": "free-form text"},
            {"schema_version": 2},
            {"directory": "relative/path"},
            {"extra": "field"},
        )
        for change in changes:
            with self.subTest(change=change):
                self._write(**change)
                self.assertIsNone(
                    pi_session_state(
                        self.process,
                        proc_root=self.proc,
                        state_dir=self.state_dir / "agent-monitor" / "pi",
                    )
                )

    def test_other_process_registration_is_never_inherited(self) -> None:
        self._write(pid=401)
        self.assertIsNone(
            pi_session_state(
                self.process,
                proc_root=self.proc,
                state_dir=self.state_dir / "agent-monitor" / "pi",
            )
        )

    def test_symlink_record_is_rejected(self) -> None:
        self._write()
        directory = self.state_dir / "agent-monitor" / "pi"
        target = directory / "target.json"
        (directory / f"{self.pid}.json").rename(target)
        (directory / f"{self.pid}.json").symlink_to(target)
        self.assertIsNone(
            pi_session_state(
                self.process,
                proc_root=self.proc,
                state_dir=self.state_dir / "agent-monitor" / "pi",
            )
        )

    def test_duplicate_fields_and_control_characters_are_rejected(self) -> None:
        directory = self.state_dir / "agent-monitor" / "pi"
        path = directory / f"{self.pid}.json"
        record = {
            "schema_version": 1,
            "pid": self.pid,
            "start_ticks": str(self.process.start_ticks),
            "boot_id": BOOT_ID,
            "session_id": "session-pi",
            "turn_id": "turn-pi",
            "directory": "/work/pi",
            "status": "running",
            "waiting_reason": None,
            "updated_at": self.process.started_at + 1,
        }
        duplicate = json.dumps(record)[:-1] + ',"session_id":"other"}'
        path.write_text(duplicate, encoding="utf-8")
        self.assertIsNone(
            pi_session_state(self.process, proc_root=self.proc, state_dir=directory)
        )
        record["directory"] = "/work/pi\nforged"
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertIsNone(
            pi_session_state(self.process, proc_root=self.proc, state_dir=directory)
        )

    def test_state_directory_honors_xdg_state_home(self) -> None:
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_dir)}):
            self.assertEqual(default_pi_state_dir(), pi_state_dir())
            self.assertEqual(
                default_pi_state_dir(),
                self.state_dir / "agent-monitor" / "pi",
            )
            self.assertEqual(pi_state_health()["record_count"], 0)

    def test_health_reports_installed_extension_state(self) -> None:
        agent_dir = self.state_dir / "agent"
        with patch.dict(
            os.environ,
            {
                "XDG_STATE_HOME": str(self.state_dir),
                "PI_CODING_AGENT_DIR": str(agent_dir),
            },
        ):
            from agent_monitor.install_pi_extension import (
                MARKER,
                extension_path,
                install_extension,
            )

            missing = pi_state_health()
            self.assertTrue(missing["healthy"])
            self.assertEqual(missing["extension"]["detail"], "missing")
            self.assertNotIn("remedy", missing)

            install_extension(agent_dir)
            current = pi_state_health()
            self.assertTrue(current["healthy"])
            self.assertEqual(current["extension"]["detail"], "current")
            self.assertEqual(current["extension"]["path"], str(extension_path(agent_dir)))
            self.assertEqual(current["record_count"], 0)

            # A pre-rename extension keeps writing to its own snapshot path,
            # so health must flag the mismatch instead of reporting silence.
            extension_path(agent_dir).write_bytes(MARKER + b"// stale build\n")
            stale = pi_state_health()
            self.assertFalse(stale["healthy"])
            self.assertEqual(stale["extension"]["detail"], "outdated")
            self.assertIn("agent-monitor-install-pi-extension", stale["remedy"])
            self.assertNotIn("record_count", stale["remedy"])

    def test_node_entrypoint_and_tty_requirements_are_exact(self) -> None:
        node_pi = replace(
            self.process,
            comm="node",
            cmdline=(
                "node",
                "/home/user/.npm/@earendil-works/pi-coding-agent/dist/bundle/cli.js",
            ),
        )
        self.assertTrue(is_pi_process(node_pi))
        self.assertFalse(is_pi_process(replace(
            self.process,
            comm="node",
            exe="/usr/bin/node",
            cmdline=("node", "-e", "prompt mentions pi"),
        )))
        self.assertIsNone(pi_session_state(replace(self.process, tty=None)))


if __name__ == "__main__":
    unittest.main()
