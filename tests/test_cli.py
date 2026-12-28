from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from agent_monitor.cli import _is_monitor_api_process, main
from agent_monitor.hook_state import append_hook_event


class CliTests(unittest.TestCase):
    def test_stop_recognizes_current_and_legacy_daemons_only(self) -> None:
        for module in ("agent_monitor", "agent_monitor"):
            with self.subTest(module=module), patch.object(
                Path, "read_bytes", return_value=f"python3\0-m\0{module}\0--serve\0".encode(),
            ):
                self.assertTrue(_is_monitor_api_process(123))
        for command in (
            b"python3\0-m\0unrelated\0--serve\0--log-file\0agent_monitor.log\0",
            b"python3\0-m\0agent_monitor\0--json\0",
        ):
            with patch.object(Path, "read_bytes", return_value=command):
                self.assertFalse(_is_monitor_api_process(123))

    def test_json_output_includes_codex_state_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            home = root / "codex-home"
            proc.mkdir()
            home.mkdir()
            (proc / "uptime").write_text("200.00 0.00\n", encoding="utf-8")
            session = home / "sessions" / "2026" / "06" / "26" / "rollout.jsonl"
            session.parent.mkdir(parents=True)
            session.write_text("{}\n", encoding="utf-8")
            stdout = StringIO()

            with redirect_stdout(stdout):
                result = main(
                    [
                        "--json",
                        "--sample-window",
                        "0",
                        "--proc-root",
                        str(proc),
                        "--codex-home",
                        str(home),
                    ]
                )

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(payload["session_count"], 0)
        self.assertIn("hook_health", payload)
        self.assertIn("schema_versions", payload["hook_health"]["runtime"])
        self.assertIn("installation", payload["hook_health"])
        self.assertEqual(payload["codex_state"]["codex_home"], str(home))
        self.assertEqual(payload["codex_state"]["newest_files"], [])

    def test_json_output_uses_display_status_for_session_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            home = root / "codex-home"
            proc.mkdir()
            home.mkdir()
            hook_log = root / "hooks.jsonl"
            _write_common_proc(proc)
            _write_process(proc, 100, "codex", "S", 1, ["codex"], "/work/a")
            append_hook_event(
                "user_prompt_submit",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload={"session_id": "session-a", "turn_id": "turn-a"},
            )
            append_hook_event(
                "stop",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload={"session_id": "session-a", "turn_id": "turn-a"},
            )
            stdout = StringIO()

            with redirect_stdout(stdout):
                result = main(
                    [
                        "--json",
                        "--sample-window",
                        "0",
                        "--proc-root",
                        str(proc),
                        "--codex-home",
                        str(home),
                        "--hook-log",
                        str(hook_log),
                    ]
                )

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(payload["sessions"][0]["status"], "成功")
        self.assertEqual(
            payload["sessions"][0]["inferred_status"]["status"],
            "success_hook",
        )

    def test_text_output_includes_explicit_session_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            home = root / "codex-home"
            proc.mkdir()
            home.mkdir()
            (proc / "uptime").write_text("200.00 0.00\n", encoding="utf-8")
            stdout = StringIO()

            with redirect_stdout(stdout):
                result = main(
                    [
                        "--sample-window",
                        "0",
                        "--proc-root",
                        str(proc),
                        "--codex-home",
                        str(home),
                    ]
                )

        text = stdout.getvalue()
        self.assertEqual(result, 0)
        self.assertIn("Open CLI sessions: 0", text)
        self.assertIn(
            "No open agent sessions found.",
            text,
        )

    def test_text_output_uses_display_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            home = root / "codex-home"
            proc.mkdir()
            home.mkdir()
            hook_log = root / "hooks.jsonl"
            _write_common_proc(proc)
            _write_process(proc, 100, "codex", "S", 1, ["codex"], "/work/a")
            append_hook_event(
                "user_prompt_submit",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload={"session_id": "session-a", "turn_id": "turn-a"},
            )
            append_hook_event(
                "stop",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload={"session_id": "session-a", "turn_id": "turn-a"},
            )
            stdout = StringIO()

            with redirect_stdout(stdout):
                result = main(
                    [
                        "--sample-window",
                        "0",
                        "--proc-root",
                        str(proc),
                        "--codex-home",
                        str(home),
                        "--hook-log",
                        str(hook_log),
                    ]
                )

        text = stdout.getvalue()
        self.assertEqual(result, 0)
        self.assertIn("成功", text)
        self.assertNotIn("waiting_user_likely", text)

    def test_text_output_names_what_a_waiting_session_needs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            home = root / "codex-home"
            proc.mkdir()
            home.mkdir()
            hook_log = root / "hooks.jsonl"
            _write_common_proc(proc)
            _write_process(proc, 100, "codex", "S", 1, ["codex"], "/work/a")
            payload = {"session_id": "session-a", "turn_id": "turn-a"}
            append_hook_event(
                "user_prompt_submit",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload=payload,
            )
            append_hook_event(
                "permission_request",
                tool="Bash",
                cwd="/work/a",
                ppid=100,
                path=hook_log,
                hook_payload=payload,
            )
            stdout = StringIO()

            with redirect_stdout(stdout):
                result = main(
                    [
                        "--sample-window",
                        "0",
                        "--proc-root",
                        str(proc),
                        "--codex-home",
                        str(home),
                        "--hook-log",
                        str(hook_log),
                    ]
                )

        text = stdout.getvalue()
        self.assertEqual(result, 0)
        self.assertIn("WAITING FOR", text)
        self.assertIn("待确认", text)
        self.assertIn("Bash", text)


def _write_common_proc(proc: Path) -> None:
    (proc / "uptime").write_text("200.00 0.00\n", encoding="utf-8")


def _write_process(
    proc: Path,
    pid: int,
    comm: str,
    state: str,
    ppid: int,
    cmdline: list[str],
    cwd: str,
) -> None:
    pid_dir = proc / str(pid)
    (pid_dir / "fd").mkdir(parents=True)
    (pid_dir / "stat").write_text(_stat_line(pid, comm, state, ppid), encoding="utf-8")
    (pid_dir / "cmdline").write_bytes(b"\0".join(item.encode() for item in cmdline) + b"\0")
    (pid_dir / "cwd").symlink_to(cwd)
    (pid_dir / "exe").symlink_to(f"/usr/bin/{cmdline[0]}")
    (pid_dir / "fd" / "0").symlink_to("/dev/pts/3")


def _stat_line(pid: int, comm: str, state: str, ppid: int) -> str:
    fields = [
        state,
        str(ppid),
        "0",
        "0",
        "34816",
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",
        "5",
        "7",
        "0",
        "0",
        "20",
        "0",
        "1",
        "0",
        "100",
    ]
    return f"{pid} ({comm}) {' '.join(fields)}\n"


class ResidentLifecycleDiagnosticsTests(unittest.TestCase):
    def test_sigterm_records_bounded_exit_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_MONITOR_")}
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
            env["XDG_STATE_HOME"] = str(root / "state")
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "agent_monitor",
                    "--serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--cache-seconds",
                    "0.05",
                    "--no-agent-history",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 10.0
                diagnostic = process.stderr
                assert diagnostic is not None
                startup = diagnostic.readline()
                while startup and "server starting" not in startup and time.monotonic() < deadline:
                    startup = diagnostic.readline()
                self.assertIn("server starting", startup)
                self.assertIn(f"port={port}", startup)
                process.send_signal(signal.SIGTERM)
                remainder = diagnostic.read()
                self.assertEqual(process.wait(timeout=10.0), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5.0)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            combined = startup + remainder
            self.assertIn("reason=signal:SIGTERM", combined)
            self.assertIn("server stopped", combined)
            self.assertNotIn("Traceback", combined)


if __name__ == "__main__":
    unittest.main()
