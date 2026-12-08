"""Public entry point for Agent Monitor.

The existing implementation package remains available to installed hooks and
integrations under ``codex_cli_monitor``.
"""

from codex_cli_monitor import discover_sessions

__all__ = ["discover_sessions"]
