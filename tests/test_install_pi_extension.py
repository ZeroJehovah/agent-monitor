from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from codex_cli_monitor.install_pi_extension import (
    MARKER,
    default_pi_agent_dir,
    extension_path,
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
