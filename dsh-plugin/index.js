import { execFile } from "node:child_process";
import { accessSync, constants, statSync, watch } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const name = "dsh-tb-console";
export const inject = ["webServer", "llm"];

export const API_PATH = "/api/tb-console";
export const EVENTS_PATH = "/api/tb-console/events";
export const MAX_BODY_BYTES = 1024 * 1024;
const SSE_DEBOUNCE_MS = 150;
const SSE_HEARTBEAT_MS = 15_000;
const SSE_MAX_BUFFERED_BYTES = 64 * 1024;
const MAX_PLAN_BODY_BYTES = 14 * 1024 * 1024;
const DEFAULT_TIMEOUT_MS = 20_000;
const MAX_OUTPUT_BYTES = 4 * 1024 * 1024;
const TOO_LARGE = Symbol("too-large");
const PROJECT_TB_COMMAND = fileURLToPath(new URL("../bin/tb", import.meta.url));
const GET_ACTIONS = new Set(["overview", "models", "task", "pipeline", "file"]);
const POST_ACTIONS = new Set([
  "save_setup",
  "config_save",
  "enqueue",
  "cancel",
  "worker_start",
  "worker_stop",
  "pipeline_submit",
  "pipeline_pause",
  "pipeline_resume",
  "pipeline_delete",
  "pipeline_retry",
  "step_review",
  "pipeline_check",
  "plan_submit",
  "task_retry",
]);

function errorResponse(code, message) {
  return { ok: false, error: { code, message } };
}

function sendJson(res, status, value) {
  if (res.headersSent || res.writableEnded) return;
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
  });
  res.end(JSON.stringify(value));
}

function messageOf(error) {
  const message = error && typeof error.message === "string" ? error.message : String(error);
  return message.slice(0, 1000);
}

function statusForCode(code) {
  if (code === "NOT_FOUND") return 404;
  if (code === "CONFIG_CONFLICT" || code === "STATE_CONFLICT") return 409;
  if (code === "PAYLOAD_TOO_LARGE") return 413;
  if (["BAD_REQUEST", "INVALID_JSON", "UNKNOWN_ACTION"].includes(code)) return 400;
  return 500;
}

function isSameOrigin(req) {
  const headers = req.headers || {};
  if (headers["sec-fetch-site"] === "cross-site") return false;
  const origin = headers.origin;
  if (origin === undefined) return true;
  if (typeof origin !== "string" || typeof headers.host !== "string") return false;
  try {
    return new URL(origin).host === new URL(`http://${headers.host}`).host;
  } catch {
    return false;
  }
}

function isContractResponse(value) {
  if (!value || typeof value !== "object" || Array.isArray(value) || typeof value.ok !== "boolean") {
    return false;
  }
  if (value.ok) return Object.hasOwn(value, "data");
  return value.error && typeof value.error.code === "string" && typeof value.error.message === "string";
}

function timeoutMs() {
  const configured = Number(process.env.TB_API_TIMEOUT_MS || DEFAULT_TIMEOUT_MS);
  return Number.isFinite(configured) && configured >= 1000 && configured <= 120_000
    ? configured
    : DEFAULT_TIMEOUT_MS;
}

function isExecutableFile(path) {
  try {
    if (!statSync(path).isFile()) return false;
    accessSync(path, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function tbCommand() {
  // Desktop may not inherit an interactive shell's PATH. An explicit command
  // wins; a checkout's project sibling works next, with PATH as the last resort.
  if (process.env.TB_COMMAND) return process.env.TB_COMMAND;
  if (isExecutableFile(PROJECT_TB_COMMAND)) return PROJECT_TB_COMMAND;
  return "tb";
}

/** Invoke the independent CLI with an argv array; never through a shell. */
export function runTbApi(payload) {
  return new Promise((resolve) => {
    let child;
    try {
      child = execFile(
        tbCommand(),
        ["api"],
        {
          encoding: "utf8",
          env: process.env,
          maxBuffer: MAX_OUTPUT_BYTES,
          shell: false,
          timeout: timeoutMs(),
          windowsHide: true,
        },
        (error, stdout, stderr) => {
          // Domain errors are valid protocol responses even if a future CLI
          // version also chooses a non-zero process exit status.
          try {
            const parsed = JSON.parse(String(stdout || ""));
            if (isContractResponse(parsed)) {
              resolve({ status: parsed.ok ? 200 : statusForCode(parsed.error.code), body: parsed });
              return;
            }
          } catch {
            // Map process/protocol failures below instead of echoing stdout.
          }
          if (error) {
            if (error.killed || error.signal === "SIGTERM" || error.code === "ETIMEDOUT") {
              resolve({ status: 504, body: errorResponse("TIMEOUT", "tb api 执行超时") });
              return;
            }
            if (error.code === "ENOENT") {
              resolve({
                status: 503,
                body: errorResponse("TB_UNAVAILABLE", "找不到 tb 命令；请检查 TB_COMMAND、项目 bin/tb 或 PATH"),
              });
              return;
            }
            if (error.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
              resolve({ status: 502, body: errorResponse("TB_OUTPUT_TOO_LARGE", "tb api 输出过大") });
              return;
            }
            const detail = String(stderr || "").trim().slice(0, 500);
            resolve({
              status: 502,
              body: errorResponse("TB_EXEC_FAILED", detail || `tb api 启动或执行失败: ${messageOf(error)}`),
            });
            return;
          }
          resolve({ status: 502, body: errorResponse("INVALID_TB_RESPONSE", "tb api 未返回契约 JSON") });
        },
      );
    } catch (error) {
      resolve({ status: 502, body: errorResponse("TB_EXEC_FAILED", messageOf(error)) });
      return;
    }
    // An early process failure can close stdin before end(); callback still
    // owns the response, while this listener prevents an unhandled EPIPE.
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(payload), "utf8");
  });
}

/** Read a bounded JSON body and continue draining a rejected request. */
export function readJsonBody(req, limit = MAX_BODY_BYTES) {
  return new Promise((resolve, reject) => {
    const declared = Number(req.headers && req.headers["content-length"]);
    if (Number.isFinite(declared) && declared > limit) {
      req.resume();
      resolve(TOO_LARGE);
      return;
    }
    const chunks = [];
    let size = 0;
    let settled = false;
    req.on("data", (chunk) => {
      if (settled) return;
      const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      size += buffer.length;
      if (size > limit) {
        settled = true;
        chunks.length = 0;
        resolve(TOO_LARGE);
        return;
      }
      chunks.push(buffer);
    });
    req.on("end", () => {
      if (settled) return;
      settled = true;
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
      } catch (error) {
        reject(error);
      }
    });
    req.on("error", (error) => {
      if (!settled) {
        settled = true;
        reject(error);
      }
    });
  });
}

function normalizeProvider(entry) {
  if (typeof entry === "string") return entry.trim();
  if (!entry || typeof entry !== "object") return "";
  return String(entry.id ?? entry.provider ?? "").trim();
}

function normalizeModel(entry) {
  const id = typeof entry === "string"
    ? entry.trim()
    : entry && typeof entry === "object"
      ? String(entry.id ?? entry.model ?? "").trim()
      : "";
  if (!id) return null;
  const displayName = entry && typeof entry === "object"
    ? String(entry.name ?? entry.label ?? entry.displayName ?? id).trim() || id
    : id;
  return { id, name: displayName };
}

/** Build the model catalog exclusively from the current Host LLM registry. */
export async function modelCatalog(llm) {
  const routes = [];
  const errors = [];
  let providers;
  try {
    providers = await Promise.resolve(llm.listProviders());
  } catch (error) {
    return { routes, errors: [{ provider: "", message: messageOf(error) }] };
  }
  if (!Array.isArray(providers)) {
    return {
      routes,
      errors: [{ provider: "", message: "listProviders() 未返回数组" }],
    };
  }
  const entries = await Promise.all(providers.map(async (entry) => {
    const provider = normalizeProvider(entry);
    if (!provider) {
      return { route: null, error: { provider: "", message: "Provider 缺少稳定 id" } };
    }
    try {
      const listed = await llm.listModels(provider);
      const seen = new Set();
      const models = (Array.isArray(listed) ? listed : [])
        .map(normalizeModel)
        .filter((model) => {
          if (!model || seen.has(model.id)) return false;
          seen.add(model.id);
          return true;
        });
      return { route: { provider, models }, error: null };
    } catch (error) {
      return {
        route: { provider, models: [] },
        error: { provider, message: messageOf(error) },
      };
    }
  }));
  for (const entry of entries) {
    if (entry.route) routes.push(entry.route);
    if (entry.error) errors.push(entry.error);
  }
  return { routes, errors };
}

async function handle(req, res, ctx) {
  if (!isSameOrigin(req)) {
    sendJson(res, 403, errorResponse("FORBIDDEN", "仅允许同源请求"));
    return;
  }
  if (req.method !== "GET" && req.method !== "POST") {
    res.setHeader("allow", "GET, POST");
    sendJson(res, 405, errorResponse("METHOD_NOT_ALLOWED", "仅支持 GET 或 POST"));
    return;
  }

  let payload;
  const query = new URL(req.url || API_PATH, "http://tb.local").searchParams;
  if (req.method === "GET") {
    const action = query.get("action") || "";
    if (!GET_ACTIONS.has(action)) {
      const known = POST_ACTIONS.has(action);
      sendJson(
        res,
        known ? 405 : 400,
        errorResponse(known ? "METHOD_NOT_ALLOWED" : "UNKNOWN_ACTION", known ? `${action} 需要 POST` : `未知 action: ${action}`),
      );
      return;
    }
    if (action === "models") {
      sendJson(res, 200, { ok: true, data: await modelCatalog(ctx.llm) });
      return;
    }
    payload = { action };
    if (query.has("id")) payload.id = query.get("id");
    if (query.has("path")) payload.path = query.get("path");
    if (query.has("refresh")) payload.refresh = query.get("refresh") === "1" || query.get("refresh") === "true";
  } else {
    const contentType = String((req.headers && req.headers["content-type"]) || "").toLowerCase();
    if (!contentType.startsWith("application/json")) {
      sendJson(res, 415, errorResponse("UNSUPPORTED_MEDIA_TYPE", "Content-Type 必须是 application/json"));
      return;
    }
    const planUpload = query.get("action") === "plan_submit";
    let parsed;
    try {
      parsed = await readJsonBody(req, planUpload ? MAX_PLAN_BODY_BYTES : MAX_BODY_BYTES);
    } catch {
      sendJson(res, 400, errorResponse("INVALID_JSON", "请求体不是有效 JSON"));
      return;
    }
    if (parsed === TOO_LARGE) {
      sendJson(res, 413, errorResponse("PAYLOAD_TOO_LARGE", planUpload ? "附件请求超过 14 MiB" : "请求体超过 1MB"));
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      sendJson(res, 400, errorResponse("BAD_REQUEST", "请求体必须是 JSON 对象"));
      return;
    }
    if (typeof parsed.action !== "string" || !parsed.action) {
      sendJson(res, 400, errorResponse("BAD_REQUEST", "action 不能为空"));
      return;
    }
    if (planUpload && parsed.action !== "plan_submit") {
      sendJson(res, 400, errorResponse("BAD_REQUEST", "附件请求只能创建流水线"));
      return;
    }
    if (!POST_ACTIONS.has(parsed.action)) {
      const known = GET_ACTIONS.has(parsed.action);
      sendJson(
        res,
        known ? 405 : 400,
        errorResponse(known ? "METHOD_NOT_ALLOWED" : "UNKNOWN_ACTION", known ? `${parsed.action} 需要 GET` : `未知 action: ${parsed.action}`),
      );
      return;
    }
    payload = parsed;
  }

  const result = await runTbApi(payload);
  sendJson(res, result.status, result.body);
}

export function createHandler(ctx) {
  return async (req, res) => {
    try {
      await handle(req, res, ctx);
    } catch (error) {
      sendJson(res, 500, errorResponse("INTERNAL_ERROR", messageOf(error)));
    }
  };
}

function tbDataDir() {
  return process.env.TB_DATA_DIR || join(homedir(), ".tb");
}

/** A Host owns one lazy set of watchers, shared by all of its SSE clients. */
function createEventHub() {
  const clients = new Set();
  const watchers = new Map();
  const root = tbDataDir();
  const taskStates = ["pending", "running", "done", "failed", "canceled", "needs_input", "input_blocked"];
  const directories = [root, join(root, "pipelines"), ...taskStates.map((state) => join(root, "tasks", state))];
  let retryTimer;
  let disposed = false;

  function closeWatcher(directory) {
    const watcher = watchers.get(directory);
    watchers.delete(directory);
    watcher?.close();
  }

  function startWatchers() {
    for (const directory of directories) {
      if (watchers.has(directory)) continue;
      try {
        const watcher = watch(directory, { persistent: false }, (_event, filename) => {
          const name = String(filename || "");
          if (directory === root && (name === "pipelines" || name === "tasks")) {
            for (const child of directories.slice(1)) closeWatcher(child);
            startWatchers();
          }
          if (!name || (directory === root ? ["events.jsonl", "config.yaml", "pipelines", "tasks"].includes(name) : name.endsWith(".json"))) {
            for (const client of clients) client.notify();
          }
        });
        watchers.set(directory, watcher);
        watcher.on("error", () => closeWatcher(directory));
      } catch {
        // Layout creation and watcher failures are retried while subscribed.
      }
    }
  }

  function idle() {
    clearInterval(retryTimer);
    retryTimer = undefined;
    for (const directory of watchers.keys()) closeWatcher(directory);
  }

  return {
    add(client) {
      if (disposed) return () => {};
      clients.add(client);
      if (clients.size === 1) {
        startWatchers();
        retryTimer = setInterval(startWatchers, 2000);
        retryTimer.unref();
      }
      return () => {
        clients.delete(client);
        if (!clients.size) idle();
      };
    },
    stop() {
      disposed = true;
      for (const client of [...clients]) client.close();
      clients.clear();
      idle();
    },
  };
}

export function createEventsHandler(hub = createEventHub()) {
  const handler = (req, res) => {
    if (!isSameOrigin(req)) {
      sendJson(res, 403, errorResponse("FORBIDDEN", "仅允许同源请求"));
      return;
    }
    if (req.method !== "GET") {
      res.setHeader("allow", "GET");
      sendJson(res, 405, errorResponse("METHOD_NOT_ALLOWED", "仅支持 GET"));
      return;
    }

    let closed = false;
    let debounceTimer = null;
    let heartbeatTimer = null;
    let unsubscribe = null;

    function cleanup() {
      if (closed) return;
      closed = true;
      clearTimeout(debounceTimer);
      clearInterval(heartbeatTimer);
      debounceTimer = null;
      heartbeatTimer = null;
      if (unsubscribe) unsubscribe();
      unsubscribe = null;
      req.removeListener("aborted", cleanup);
      req.removeListener("error", cleanup);
      res.removeListener("close", cleanup);
      res.removeListener("error", cleanup);
    }

    function close() {
      if (closed) return;
      cleanup();
      if (!res.writableEnded && !res.destroyed) res.end();
    }

    function write(message) {
      if (closed || res.writableEnded || res.destroyed) {
        close();
        return;
      }
      // Do not let a slow EventSource accumulate an unbounded response queue.
      if (res.writableLength + Buffer.byteLength(message) > SSE_MAX_BUFFERED_BYTES) {
        close();
        if (!res.destroyed) res.destroy();
        return;
      }
      try {
        res.write(message);
      } catch {
        close();
      }
    }

    function notify() {
      if (closed || debounceTimer) return;
      debounceTimer = setTimeout(() => {
        debounceTimer = null;
        write("event: change\ndata: {}\n\n");
      }, SSE_DEBOUNCE_MS);
      debounceTimer.unref();
    }

    try {
      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store",
        connection: "keep-alive",
        "x-accel-buffering": "no",
        "x-content-type-options": "nosniff",
      });
      res.flushHeaders();
      req.on("aborted", cleanup);
      req.on("error", cleanup);
      res.on("close", cleanup);
      res.on("error", cleanup);
      unsubscribe = hub.add({ notify, close });
      heartbeatTimer = setInterval(() => write(": heartbeat\n\n"), SSE_HEARTBEAT_MS);
      heartbeatTimer.unref();
      // An initial invalidation also covers changes before watchers are ready.
      write("event: change\ndata: {}\n\n");
    } catch {
      close();
    }
  };
  handler.dispose = () => hub.stop();
  return handler;
}

export function apply(ctx) {
  ctx.effect(
    () => ctx.webServer.register({ kind: "exact", path: API_PATH, handler: createHandler(ctx) }),
    "dsh-tb-console: /api/tb-console",
  );
  const eventsHandler = createEventsHandler();
  ctx.effect(
    () => {
      const unregister = ctx.webServer.register({ kind: "exact", path: EVENTS_PATH, handler: eventsHandler });
      return () => {
        eventsHandler.dispose();
        if (typeof unregister === "function") unregister();
      };
    },
    "dsh-tb-console: /api/tb-console/events",
  );
}
