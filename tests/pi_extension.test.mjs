import assert from "node:assert/strict";
import { access, mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const source = await readFile(
  new URL("../src/agent_monitor/pi_assets/agent-monitor.mjs", import.meta.url),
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

test("Pi extension publishes only affirmative structured lifecycle states", async t => {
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
    const path = join(root, "agent-monitor", "pi", process.pid + ".json");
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

    await t.test("automatic compaction opens the next submitted turn before agent startup", async () => {
      const previous = state.turn_id;
      const compact = reason => handlers.get("session_before_compact")({
        reason, willRetry: false,
        get preparation() { throw new Error("must not read compaction data"); },
        get branchEntries() { throw new Error("must not read session entries"); },
      }, ctx);
      for (const reason of ["manual", undefined, "unknown"]) {
        assert.equal(compact(reason), undefined);
        // An ignored compaction must not open a turn that can enter waiting.
        handlers.get("ui_prompt_start")({ kind: "confirm" }, ctx);
      }
      assert.equal(compact("threshold"), undefined);
      const current = await waitFor(async () => {
        const snapshot = await readState();
        assert.equal(snapshot.status, "running");
        assert.notEqual(snapshot.turn_id, previous);
        assert.equal(snapshot.waiting_reason, null);
        return snapshot.turn_id;
      });
      handlers.get("agent_settled")({ aborted: false }, ctx);
      handlers.get("ui_prompt_start")({ kind: "select" }, ctx);
      await waitFor(async () => assert.equal((await readState()).status, "waiting"));
      handlers.get("ui_prompt_end")({}, ctx);
      handlers.get("before_agent_start")({}, ctx);
      handlers.get("agent_start")({}, ctx);
      handlers.get("turn_end")({ outcome: "completed" }, ctx);
      // Post-run auto-compaction is still this turn, not a fresh agent run.
      compact("threshold");
      handlers.get("agent_settled")({ aborted: false }, ctx);
      await waitFor(async () => {
        const snapshot = await readState();
        assert.equal(snapshot.status, "success");
        assert.equal(snapshot.turn_id, current);
      });
    });

    await t.test("overflow compaction preserves a pending decision and aborts with the run", async () => {
      const previous = (await readState()).turn_id;
      const overflow = { reason: "overflow", willRetry: true };
      handlers.get("session_before_compact")(overflow, ctx);
      const current = await waitFor(async () => {
        const snapshot = await readState();
        assert.equal(snapshot.status, "running");
        assert.notEqual(snapshot.turn_id, previous);
        return snapshot.turn_id;
      });
      handlers.get("ui_prompt_start")({ kind: "confirm" }, ctx);
      handlers.get("session_before_compact")(overflow, ctx);
      await waitFor(async () => {
        const snapshot = await readState();
        assert.equal(snapshot.status, "waiting");
        assert.equal(snapshot.waiting_reason, "confirm");
      });
      handlers.get("agent_settled")({ aborted: true }, ctx);
      await waitFor(async () => {
        const snapshot = await readState();
        assert.equal(snapshot.status, "failure");
        assert.equal(snapshot.turn_id, current);
      });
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
