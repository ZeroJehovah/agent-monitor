// agent-monitor Pi extension v1
// Pi 1.8+: notification-only lifecycle observation. No conversation data.
import { readFileSync } from "node:fs";
import { mkdir, open, rename, unlink, opendir, readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import { randomUUID } from "node:crypto";

const WRITER = Symbol.for("agent-monitor.pi.writer.v1");
const OUTCOMES = new Set(["completed", "aborted", "error"]);
const KINDS = new Set(["select", "confirm", "input", "editor", "custom"]);

function startTicks(stat) {
  return stat.slice(stat.lastIndexOf(")") + 2).trim().split(/\s+/)[19];
}

// At most one write in flight and one replacement pending, including /reload.
// Handlers never await disk I/O, never return a decision, and never publish an
// incomplete record that the monitor would have to interpret heuristically.
function enqueue(writer, item) {
  writer.pending = item;
  if (writer.busy) return;
  writer.busy = true;
  void (async () => {
    try {
      await mkdir(writer.directory, { recursive: true, mode: 0o700 });
      while (writer.pending !== undefined) {
        const pending = writer.pending;
        writer.pending = undefined;
        const temporary = join(writer.directory, "." + process.pid + "-" + randomUUID() + ".tmp");
        try {
          if (pending.generation !== writer.generation) continue;
          if (pending.remove) {
            await unlink(pending.path).catch((error) => {
              if (error.code !== "ENOENT") throw error;
            });
            continue;
          }
          const file = await open(temporary, "wx", 0o600);
          try { await file.writeFile(pending.payload); } finally { await file.close(); }
          if (pending.generation !== writer.generation) {
            await unlink(temporary).catch(() => {});
            continue;
          }
          await rename(temporary, pending.path);
        } catch {
          await unlink(temporary).catch(() => {});
        }
      }
    } catch {
      writer.pending = undefined;
    } finally {
      writer.busy = false;
    }
  })();
}

// Bound stale-file maintenance; no timers, process commands, or network calls.
async function prune(directory) {
  try {
    const entries = await opendir(directory);
    let count = 0;
    for await (const entry of entries) {
      if (++count > 256) break;
      if (!entry.isFile() || !/^\d+\.json$/.test(entry.name)) continue;
      const pid = entry.name.slice(0, -5);
      if (Number(pid) === process.pid) continue;
      try { await readFile("/proc/" + pid + "/stat", "utf8"); }
      catch (error) {
        if (error.code === "ENOENT") await unlink(join(directory, entry.name)).catch(() => {});
      }
    }
  } catch { /* monitoring is always fail-open */ }
}

export default function (pi) {
  let ticks, boot;
  try {
    ticks = startTicks(readFileSync("/proc/self/stat", "utf8"));
    boot = readFileSync("/proc/sys/kernel/random/boot_id", "utf8").trim();
    if (!/^\d+$/.test(ticks) || !/^[a-f0-9-]{36}$/.test(boot)) return;
  } catch { return; }
  const directory = join(process.env.XDG_STATE_HOME || join(homedir(), ".local/state"),
    "agent-monitor", "pi");
  const path = join(directory, process.pid + ".json");
  const writer = globalThis[WRITER] ||= {
    directory, busy: false, pending: undefined, generation: 0,
  };
  void prune(directory);
  let session, turn, status, waiting, outcome;

  const clear = () => {
    writer.generation += 1;
    enqueue(writer, { generation: writer.generation, remove: true, path });
  };
  const publish = (ctx) => {
    if (ctx.mode !== "tui" || !process.stdin.isTTY || !process.stdout.isTTY) return;
    if (!turn || !status) return;
    const id = ctx.sessionManager.getSessionId();
    if (typeof id !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(id)) return;
    if (typeof ctx.cwd !== "string" || !ctx.cwd.startsWith("/") || ctx.cwd.length > 4096) return;
    if (id !== session) { session = id; turn = status = waiting = outcome = undefined; return; }
    enqueue(writer, {
      generation: writer.generation,
      path,
      payload: JSON.stringify({
        schema_version: 1, pid: process.pid, start_ticks: ticks, boot_id: boot,
        session_id: session, turn_id: turn, directory: ctx.cwd,
        status, waiting_reason: waiting ?? null, updated_at: Date.now() / 1000,
      }),
    });
  };
  const on = (name, handler) => {
    pi.on(name, (event, ctx) => {
      try { handler(event, ctx); } catch { /* no errors or bodies leave the extension */ }
    });
  };
  const reset = (_event, ctx) => {
    session = undefined;
    turn = status = waiting = outcome = undefined;
    clear();
  };
  const isOpen = () => status === "running" || status === "waiting";
  const begin = (_event, ctx) => {
    const id = ctx.sessionManager.getSessionId();
    if (id !== session) reset(undefined, ctx);
    session = id;
    // A continuation starts a new low-level agent run. Never let an outcome
    // from the preceding run close this one.
    outcome = undefined;
    if (!isOpen()) {
      turn = randomUUID();
      status = "running";
      waiting = undefined;
      publish(ctx);
    }
  };
  on("session_start", reset);
  on("session_shutdown", reset);
  on("session_tree", reset);
  on("session_before_compact", (event, ctx) => {
    // Pi can auto-compact a submitted run before it emits before_agent_start.
    // A mid/post-run check must not reset a pending decision or turn_end outcome.
    if (event.reason !== "threshold" && event.reason !== "overflow") return;
    if (isOpen() && ctx.sessionManager.getSessionId() === session) return;
    begin(event, ctx);
  });
  on("before_agent_start", begin);
  on("agent_start", begin);
  on("turn_end", (event) => {
    if (OUTCOMES.has(event.outcome)) outcome = event.outcome;
  });
  on("agent_before_settle", (event) => {
    if (OUTCOMES.has(event.outcome)) outcome = event.outcome;
  });
  // agent_end is deliberately ignored: retries/compaction/queues can continue.
  on("agent_settled", (event, ctx) => {
    if (!turn) return;
    if (event.aborted === true || outcome === "aborted" || outcome === "error") status = "failure";
    else if (outcome === "completed") status = "success";
    else return; // no affirmative terminal outcome; never invent success
    waiting = undefined;
    publish(ctx);
  });
  on("ui_prompt_start", (event, ctx) => {
    if (!turn || !isOpen()) return;
    status = "waiting";
    waiting = KINDS.has(event.kind) ? event.kind : "custom";
    publish(ctx);
  });
  on("ui_prompt_end", (_event, ctx) => {
    if (!turn || status !== "waiting") return;
    status = "running";
    waiting = undefined;
    publish(ctx);
  });
}
