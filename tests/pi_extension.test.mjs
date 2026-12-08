import assert from "node:assert/strict";
import { access, mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const source = await readFile(
  new URL("../src/codex_cli_monitor/pi_assets/agent-monitor.mjs", import.meta.url),
  "utf8",
);

async function waitFor(check, attempts = 100) {
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      return await check();
    } catch {
      await new Promise(resolve => setTimeout(resolve, 5));
    }
  }
  return check();
}

test("Pi extension publishes only affirmative structured lifecycle states", async () => {
  const root = await mkdtemp(join(tmpdir(), "agent-monitor-pi-extension-"));
  const previousStateHome = process.env.XDG_STATE_HOME;
  const stdinDescriptor = Object.getOwnPropertyDescriptor(process.stdin, "isTTY");
  const stdoutDescriptor = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
  process.env.XDG_STATE_HOME = root;
  Object.defineProperty(process.stdin, "isTTY", { value: true, configurable: true });
  Object.defineProperty(process.stdout, "isTTY", { value: true, configurable: true });
  try {
    const handlers = new Map();
    const module = await import(
      "data:text/javascript;base64," + Buffer.from(source).toString("base64")
    );
    module.default({
      on(name, handler) {
        handlers.set(name, handler);
      },
    });
    let sessionId = "session-one";
    const ctx = {
      mode: "tui",
      cwd: "/work/pi",
      sessionManager: { getSessionId: () => sessionId },
    };
    const path = join(root, "codex-cli-monitor", "pi", process.pid + ".json");
    const readState = async () => JSON.parse(await readFile(path, "utf8"));

    handlers.get("session_start")({}, ctx);
    handlers.get("before_agent_start")({ messageType: "user", prompt: "secret prompt" }, ctx);
    await waitFor(() => access(path));
    let state = await readState();
    assert.equal(state.status, "running");
    assert.equal(state.waiting_reason, null);
    assert.equal(state.session_id, "session-one");
    assert.match(state.turn_id, /^[0-9a-f-]{36}$/);
    assert.doesNotMatch(JSON.stringify(state), /secret prompt/);

    handlers.get("ui_prompt_start")({ kind: "confirm", title: "secret title" }, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.status, "waiting");
    });
    assert.equal(state.waiting_reason, "confirm");
    assert.doesNotMatch(JSON.stringify(state), /secret title/);

    handlers.get("ui_prompt_end")({ kind: "confirm" }, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.status, "running");
    });
    assert.equal(handlers.has("agent_end"), false);
    handlers.get("agent_settled")({ aborted: false }, ctx);
    state = await readState();
    assert.equal(state.status, "running", "agent_end without an outcome must stay open");

    handlers.get("turn_end")({ outcome: "error", message: { content: "secret error" } }, ctx);
    handlers.get("agent_before_settle")({ outcome: "error" }, ctx);
    handlers.get("agent_settled")({ aborted: false }, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.status, "failure");
    });
    assert.doesNotMatch(JSON.stringify(state), /secret error/);

    sessionId = "session-two";
    handlers.get("before_agent_start")({}, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.session_id, "session-two");
      assert.equal(state.status, "running");
    });
    handlers.get("turn_end")({ outcome: "completed" }, ctx);
    handlers.get("agent_before_settle")({ outcome: "completed" }, ctx);
    handlers.get("agent_start")({}, ctx);
    handlers.get("agent_settled")({ aborted: false }, ctx);
    state = await readState();
    assert.equal(state.status, "running", "an earlier outcome must not close a later run");

    handlers.get("agent_before_settle")({ outcome: "completed" }, ctx);
    handlers.get("agent_settled")({ aborted: false }, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.status, "success");
    });

    handlers.get("agent_settled")({ aborted: true }, ctx);
    await waitFor(async () => {
      state = await readState();
      assert.equal(state.status, "failure");
    });

    handlers.get("session_tree")({}, ctx);
    await waitFor(async () => {
      await assert.rejects(access(path));
    });

    Object.defineProperty(process.stdin, "isTTY", { value: false, configurable: true });
    handlers.get("before_agent_start")({}, ctx);
    await new Promise(resolve => setTimeout(resolve, 20));
    await assert.rejects(access(path), "non-TUI sessions must never publish");
  } finally {
    if (previousStateHome === undefined) delete process.env.XDG_STATE_HOME;
    else process.env.XDG_STATE_HOME = previousStateHome;
    if (stdinDescriptor) Object.defineProperty(process.stdin, "isTTY", stdinDescriptor);
    else delete process.stdin.isTTY;
    if (stdoutDescriptor) Object.defineProperty(process.stdout, "isTTY", stdoutDescriptor);
    else delete process.stdout.isTTY;
    await rm(root, { recursive: true, force: true });
  }
});
