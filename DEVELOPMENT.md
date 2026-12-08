# Agent Monitor development

Agent Monitor observes Codex, OpenCode, Claude Code, Qoder, Pi, and Paseo using
bounded structured signals. Keep process, session, and turn identities exact.
Do not patch monitored agents or collect prompts, responses, tool bodies,
permission text, credentials, or free-form error messages. Statuses remain
运行中、待确认、成功、失败; silence and elapsed time never establish a status.

## Checkout and workspace

This repository is independently buildable. Run all commands below from its
root. Maintainers use a parent `agent-monitor/` workspace with this repository
in `src/` and a separate private repository in `docs/`. The parent has no Git
repository or submodules. Public installation and operations stay in README.md;
requirements, plans, and internal environment notes belong in private docs.

## Commands and compatibility

The distribution, command, and implementation package are all `agent-monitor`;
source checkouts can run `./bin/agent-monitor` or
`PYTHONPATH=src python3 -m agent_monitor`. Every other surface uses the same
project name: `AGENT_MONITOR_*` variables, Codex/OpenCode hook markers and plugin
IDs, `agent-monitor-*` services, `/etc/agent-monitor/`, user config and state
directories, `AgentMonitorWidget.exe`/`AgentMonitorWidget.ini`, registry keys,
and diagnostic locations. The repository keeps no aliases or compatibility layer
for the former project name; integrations installed under an old name must be
reinstalled with `./bin/agent-monitor-install-hooks` or the matching installer.

## Validation

Python 3.10+ is required. There are no runtime Python dependencies.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
node --test tests/web_client.test.mjs tests/pi_extension.test.mjs
python3 -m pip wheel --no-deps . -w dist/wheels
windows/AgentMonitorWidget/build-widget.sh
git diff --check
```

The Node commands validate browser transport and the optional Pi extension
event-to-state transitions; Node is not a runtime dependency. Win32 changes
require the documented build script, which reuses a private MinGW toolchain
without system-wide installation. Preserve the existing
INI when deploying and verify the executable hash. Keep live configuration,
logs, build artifacts, and plaintext agent instructions out of this repository.

Changes use Angular-style commit messages. Stage only the intended files, run
relevant checks, and commit/push independently in each affected repository.
