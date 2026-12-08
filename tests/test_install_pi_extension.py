from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from agent_monitor.install_pi_extension import (
    MARKER,
    default_pi_agent_dir,
    extension_path,
    extension_source,
    extension_status,
    install_extension,
    main,
    uninstall_extension,
)


class InstallPiExtensionTests(unittest.TestCase):
    def test_install_is_idempotent_and_removable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            path = extension_path(agent_dir)
            self.assertTrue(install_extension(agent_dir))
            payload = path.read_bytes()
            self.assertTrue(payload.startswith(MARKER))
            self.assertFalse(install_extension(agent_dir))
            self.assertEqual(path.read_bytes(), payload)
            self.assertTrue(uninstall_extension(agent_dir))
            self.assertFalse(path.exists())
            self.assertFalse(uninstall_extension(agent_dir))

    def test_agent_dir_honors_pi_environment(self) -> None:
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": "/tmp/pi-custom"}):
            self.assertEqual(default_pi_agent_dir(), Path("/tmp/pi-custom"))

    def test_cli_reports_uninstall_accurately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            install_extension(agent_dir)
            output = StringIO()
            with redirect_stdout(output):
                result = main(["--uninstall", "--agent-dir", str(agent_dir)])
            self.assertEqual(result, 0)
            self.assertIn("Pi extension: uninstalled", output.getvalue())
            self.assertFalse(extension_path(agent_dir).exists())

    def test_unrelated_extension_is_never_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            path = extension_path(agent_dir)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"// unrelated user extension\n")
            with self.assertRaises(ValueError):
                install_extension(agent_dir)
            self.assertEqual(path.read_bytes(), b"// unrelated user extension\n")

    def test_extension_status_reports_missing_current_outdated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            missing = extension_status(agent_dir)
            self.assertEqual(missing["detail"], "missing")
            self.assertFalse(missing["current"])
            install_extension(agent_dir)
            current = extension_status(agent_dir)
            self.assertEqual(current["detail"], "current")
            self.assertTrue(current["current"])
            path = extension_path(agent_dir)
            path.write_bytes(MARKER + b"// stale copy from an older release\n")
            stale = extension_status(agent_dir)
            self.assertEqual(stale["detail"], "outdated")
            self.assertFalse(stale["current"])
            self.assertEqual(stale["path"], str(path))
            self.assertNotIn(extension_source().decode("utf-8")[:20], str(stale))

    def test_extension_status_does_not_adopt_foreign_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            path = extension_path(agent_dir)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"// unrelated user extension\n")
            status = extension_status(agent_dir)
            self.assertEqual(status["detail"], "unusable")
            self.assertFalse(status["current"])
            self.assertEqual(path.read_bytes(), b"// unrelated user extension\n")

    def test_check_reports_stale_extension_and_failure_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            install_extension(agent_dir)
            extension_path(agent_dir).write_bytes(MARKER + b"// stale\n")
            output = StringIO()
            with redirect_stdout(output):
                result = main(["--check", "--agent-dir", str(agent_dir)])
            self.assertEqual(result, 1)
            self.assertIn("Pi extension: outdated", output.getvalue())
            install_extension(agent_dir)
            output = StringIO()
            with redirect_stdout(output):
                result = main(["--check", "--agent-dir", str(agent_dir)])
            self.assertEqual(result, 0)
            self.assertIn("Pi extension: current", output.getvalue())

    def test_symlink_extension_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / "agent"
            path = extension_path(agent_dir)
            path.parent.mkdir(parents=True)
            target = agent_dir / "other.mjs"
            target.write_bytes(MARKER)
            path.symlink_to(target)
            with self.assertRaises(ValueError):
                install_extension(agent_dir)
            self.assertTrue(path.is_symlink())


if __name__ == "__main__":
    unittest.main()
