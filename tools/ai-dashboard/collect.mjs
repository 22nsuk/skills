#!/usr/bin/env node
// Reads what Claude, Codex (the ChatGPT desktop app) and Mixdog keep on this PC and prints one JSON
// snapshot of the work in them. It only reads: no app file is written and no session is started.
//
//   node collect.mjs [--days 7] [--pretty]
//
// The output is ASCII (other characters as \uXXXX), so a reader that splits it into chunks cannot
// break a character. Needs Node 22.13 or newer for node:sqlite.
import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const MINUTE = 60_000;
// The longest gap between two records of a running Codex task was 5 minutes on the PC this was built for.
export const SILENT_AFTER = 10 * MINUTE;
const TAIL_BYTES = 2 * 1024 * 1024;
export const MIXDOG_SCHEMA = 22;

// ---- text -------------------------------------------------------------------------------------

export function oneLine(text, max = 90) {
  const line = String(text ?? "").replace(/\s+/g, " ").trim();
  const chars = [...line];
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : line;
}

const ASKS = /(\?|？|까요[.!]?|(알려|말씀해|골라|선택해|정해|승인해|확인해)\s?(주세요|주십시오)[.!]?)$/;
const TIDY = /(보관|아카이브|archive|worktree|워크트리|지울까요|삭제할까요|정리할까요|닫을까요)/i;

/** The sentence near the end of a reply that asks for an answer, or null. A guess made from wording. */
export function findAsk(text) {
  const lines = String(text ?? "")
    .replace(/```[\s\S]*?```/g, "\n")
    .split("\n")
    .map((line) => line.replace(/^[\s>#*\-\d.)]+/, "").replace(/[*_`\s"'”’)]+$/g, "").trim())
    .filter(Boolean)
    .slice(-3);
  for (const line of lines.reverse()) {
    const sentences = line.match(/[^.?!？]+[.?!？]*/g) ?? [line];
    for (const sentence of sentences.reverse()) {
      if (ASKS.test(sentence.trim())) return oneLine(sentence, 160);
    }
  }
  return null;
}

/** "tidy" for a question that is only about archiving or cleaning up, else "decision". */
export const askKind = (ask) => (TIDY.test(ask) ? "tidy" : "decision");

const asked = (ask) => ({ state: "needs", kind: askKind(ask), ask });

// ---- files ------------------------------------------------------------------------------------

/** The JSON records in the last part of a JSONL file. A first line cut by the limit is dropped. */
export function readTail(file, bytes = TAIL_BYTES) {
  const fd = fs.openSync(file, "r");
  try {
    const { size } = fs.fstatSync(fd);
    const start = Math.max(0, size - bytes);
    const buffer = Buffer.alloc(size - start);
    let read = 0;
    while (read < buffer.length) {
      const n = fs.readSync(fd, buffer, read, buffer.length - read, start + read);
      if (!n) break;
      read += n;
    }
    const lines = buffer.toString("utf8", 0, read).split("\n");
    if (start > 0) lines.shift();
    const records = [];
    for (const line of lines) {
      if (!line.trim()) continue;
      try {
        records.push(JSON.parse(line));
      } catch {
        // The app may be in the middle of writing the last line.
      }
    }
    return records;
  } finally {
    fs.closeSync(fd);
  }
}

const time = (value) => {
  const ms = typeof value === "number" ? value : Date.parse(value ?? "");
  return Number.isFinite(ms) && ms > 1e12 ? ms : null;
};

const folderName = (cwd) => (cwd ? String(cwd).replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "");

async function openDb(file) {
  const { DatabaseSync } = await import("node:sqlite");
  return new DatabaseSync(file, { readOnly: true, timeout: 1000 });
}

// ---- Claude -----------------------------------------------------------------------------------

const textOf = (content) =>
  typeof content === "string"
    ? content
    : (Array.isArray(content) ? content : [])
        .filter((block) => ["text", "input_text", "output_text"].includes(block?.type))
        .map((block) => block.text)
        .join("\n");

/** State of one entry of `claude agents --json`, with the records of its transcript's tail. */
export function claudeState(entry, records) {
  let reply = null;
  let lastAt = null;
  let bridge = null;
  for (const record of records) {
    if (record.type === "bridge-session" && record.bridgeSessionId) bridge = record.bridgeSessionId;
    if (record.isSidechain || (record.type !== "assistant" && record.type !== "user")) continue;
    lastAt = time(record.timestamp) ?? lastAt;
    if (record.type === "assistant") {
      const text = textOf(record.message?.content);
      if (text.trim()) reply = text;
    } else if (!record.isMeta && textOf(record.message?.content).trim()) {
      reply = null; // The person wrote after that reply, so its question is answered.
    }
  }
  const found = { lastAt, bridge };
  // A background session reports `state`, an open one `status`.
  if (entry.status === "waiting" || entry.state === "blocked") {
    return { ...found, state: "needs", kind: "decision", ask: findAsk(reply), reason: entry.waitingFor || "waiting" };
  }
  if (entry.status === "busy" || entry.state === "working") return { ...found, state: "running" };
  if (entry.state === "failed") return { ...found, state: "check", reason: "failed" };
  if (entry.status === "idle" || ["done", "stopped"].includes(entry.state)) {
    const ask = findAsk(reply);
    return { ...found, ...(ask ? asked(ask) : { state: "done" }) };
  }
  return { ...found, state: "check", reason: "unknown" };
}

function claudeAgents() {
  return new Promise((resolve, reject) => {
    execFile("claude", ["agents", "--json", "--all"],
      { timeout: 15_000, maxBuffer: 16 * 1024 * 1024, windowsHide: true },
      (error, stdout) => {
        if (error) return reject(new Error(error.code === "ENOENT" ? "claude is not on PATH" : oneLine(error.message, 200)));
        try {
          resolve(JSON.parse(stdout));
        } catch {
          reject(new Error("claude agents did not print JSON"));
        }
      });
  });
}

/** claude.ai link of a session, or null when the id has another shape. */
export function claudeUrl(bridge) {
  const match = /^(?:session|cse)_([A-Za-z0-9]+)$/.exec(bridge ?? "");
  return match ? `https://claude.ai/code/session_${match[1]}` : null;
}

export async function collectClaude({ home, listAgents = claudeAgents }) {
  const entries = await listAgents();
  const projects = path.join(home, "projects");
  const folders = fs.existsSync(projects) ? fs.readdirSync(projects) : [];
  const items = entries.map((entry) => {
    const id = entry.sessionId ?? entry.id ?? String(entry.pid);
    const file = folders.map((folder) => path.join(projects, folder, `${id}.jsonl`)).find((name) => fs.existsSync(name));
    const { bridge, lastAt, ...state } = claudeState(entry, file ? readTail(file) : []);
    return {
      id: `claude:${id}`,
      tool: "claude",
      title: oneLine(entry.name || folderName(entry.cwd) || id),
      folder: folderName(entry.cwd),
      lastAt: lastAt ?? time(entry.startedAt),
      url: claudeUrl(bridge),
      ...state,
    };
  });
  return { items };
}

// ---- Codex ------------------------------------------------------------------------------------

/** State of a Codex thread from the tail of its rollout file. */
export function codexState(records, now) {
  if (!records.length) return { state: "check", reason: "unreadable", lastAt: null };
  let mark = null;
  let reply = null;
  let question = false;
  let lastAt = null;
  for (const { type, payload = {}, timestamp } of records) {
    lastAt = time(timestamp) ?? lastAt;
    if (type === "event_msg" && ["task_started", "task_complete", "turn_aborted"].includes(payload.type)) mark = payload.type;
    if (type !== "response_item") continue;
    if (payload.type === "function_call" && payload.name === "request_user_input_async") question = true;
    if (payload.type !== "message") continue;
    const text = textOf(payload.content);
    if (payload.role === "assistant" && text.trim()) reply = text;
    if (payload.role === "user") {
      reply = null;
      question = false;
    }
  }
  if (mark === "task_complete") {
    const ask = findAsk(reply);
    if (question) return { lastAt, state: "needs", kind: "decision", ask: ask ?? null, reason: "question" };
    return { lastAt, ...(ask ? asked(ask) : { state: "done" }) };
  }
  if (mark === "turn_aborted") return { lastAt, state: "done", reason: "interrupted" };
  // Started, or a turn so long that its start lies before the tail: an end would be near the end of the file.
  if (lastAt && now - lastAt <= SILENT_AFTER) return { lastAt, state: "running" };
  return { lastAt, state: "check", reason: "silent" };
}

/** Thread id of the parent, from the `source` a spawned thread carries. */
export function codexParent(source) {
  try {
    return JSON.parse(source)?.subagent?.thread_spawn?.parent_thread_id ?? null;
  } catch {
    return null;
  }
}

function codexTail(file, now) {
  try {
    return codexState(readTail(file), now);
  } catch {
    return { state: "check", reason: "unreadable", lastAt: null };
  }
}

export async function collectCodex({ home, now, since }) {
  const file = path.join(home, "state_5.sqlite");
  if (!fs.existsSync(file)) throw new Error("state_5.sqlite not found");
  const db = await openDb(file);
  let rows;
  try {
    rows = db.prepare(`SELECT id, rollout_path, source, thread_source, cwd, title, name, updated_at
      FROM threads WHERE archived = 0 AND updated_at >= ? ORDER BY updated_at DESC`).all(Math.floor(since / 1000));
  } finally {
    db.close();
  }
  const mine = rows.filter((row) => row.thread_source === "user" || (!row.thread_source && ["vscode", "cli"].includes(row.source)));
  const children = new Map();
  for (const row of rows) {
    const parent = codexParent(row.source);
    if (!parent || row.updated_at * 1000 < now - 60 * MINUTE) continue;
    if (codexTail(row.rollout_path, now).state === "running") children.set(parent, (children.get(parent) ?? 0) + 1);
  }
  const items = mine.map((row) => {
    let state = codexTail(row.rollout_path, now);
    const running = children.get(row.id) ?? 0;
    if (running && state.state !== "needs") state = { state: "running", lastAt: state.lastAt };
    return {
      id: `codex:${row.id}`,
      tool: "codex",
      title: oneLine(row.name || row.title || row.id),
      folder: folderName(row.cwd),
      url: null,
      ...(running ? { children: running } : {}),
      ...state,
      lastAt: state.lastAt ?? row.updated_at * 1000,
    };
  });
  return { items };
}

// ---- Mixdog -----------------------------------------------------------------------------------

export async function collectMixdog({ home, now, since }) {
  const file = path.join(home, "index", "store.sqlite");
  if (!fs.existsSync(file)) throw new Error("index/store.sqlite not found");
  const db = await openDb(file);
  let rows, waiting, version;
  try {
    version = db.prepare("PRAGMA user_version").get().user_version;
    rows = db.prepare(`SELECT s.id, s.parent_session_id AS parent, s.source_type, s.visibility, s.cwd, s.title, s.user_name,
        s.updated_at, s.archived, s.summary,
        (SELECT t.phase FROM turns t WHERE t.session = s.id ORDER BY t.started_ordinal DESC LIMIT 1) AS phase
      FROM sessions s WHERE s.deleted = 0 AND s.closed = 0 AND s.updated_at >= ? ORDER BY s.updated_at DESC`).all(since);
    waiting = new Set(db.prepare("SELECT DISTINCT session FROM approvals").all().map((row) => row.session));
  } finally {
    db.close();
  }
  for (const row of rows) {
    try {
      row.summary = JSON.parse(row.summary);
    } catch {
      row.summary = {};
    }
    // `activity` stands still during a long turn; the heartbeat and updated_at do not.
    row.lastAt = Math.max(time(row.updated_at) ?? 0, time(row.summary.lastHeartbeatAt) ?? 0) || null;
    row.fresh = row.lastAt !== null && now - row.lastAt <= SILENT_AFTER;
  }
  const byParent = Map.groupBy(rows.filter((row) => row.parent), (row) => row.parent);
  const below = (id, seen = new Set([id])) =>
    (byParent.get(id) ?? []).filter((row) => !seen.has(row.id)).flatMap((row) => {
      seen.add(row.id);
      return [row, ...below(row.id, seen)];
    });
  const items = rows
    .filter((row) => row.source_type === "lead" && row.visibility === "ordinary" && !row.archived)
    .map((row) => {
      const agents = below(row.id);
      const running = agents.filter((agent) => agent.phase === "started" && agent.fresh);
      let state = { state: "done" };
      if ([row, ...agents].some((one) => waiting.has(one.id))) state = { state: "needs", kind: "decision", ask: null, reason: "approval" };
      else if ((row.phase === "started" && row.fresh) || running.length) state = { state: "running" };
      else if (row.phase === "started") state = { state: "check", reason: "silent" };
      else if (row.phase === "failed") state = { state: "check", reason: "failed" };
      else if (row.phase === "interrupted") state = { state: "done", reason: "interrupted" };
      else {
        const ask = findAsk(row.summary.lastMessagePreview);
        if (ask) state = asked(ask);
      }
      return {
        id: `mixdog:${row.id}`,
        tool: "mixdog",
        title: oneLine(row.user_name || row.title || row.summary.title || row.id),
        folder: folderName(row.cwd),
        lastAt: Math.max(row.lastAt ?? 0, ...running.map((agent) => agent.lastAt)) || null,
        url: null,
        ...(running.length ? { children: running.length } : {}),
        ...state,
      };
    });
  return { items, ...(version === MIXDOG_SCHEMA ? {} : { warning: `store version ${version}, checked with ${MIXDOG_SCHEMA}` }) };
}

// ---- snapshot ---------------------------------------------------------------------------------

/** One source that fails does not hide the others: its error is reported beside their items. */
export async function snapshot({ now = Date.now(), days = 7, env = process.env, homedir = os.homedir(), listAgents } = {}) {
  const since = now - days * 24 * 60 * MINUTE;
  const jobs = {
    claude: () => collectClaude({ home: env.CLAUDE_CONFIG_DIR || path.join(homedir, ".claude"), listAgents }),
    codex: () => collectCodex({ home: env.CODEX_HOME || path.join(homedir, ".codex"), now, since }),
    mixdog: () => collectMixdog({ home: env.MIXDOG_DATA_DIR || path.join(homedir, ".mixdog", "data"), now, since }),
  };
  const items = [];
  const sources = await Promise.all(Object.entries(jobs).map(async ([id, job]) => {
    const started = performance.now();
    const ms = () => Math.round(performance.now() - started);
    try {
      const { items: found, warning } = await job();
      items.push(...found);
      return { id, ok: true, count: found.length, ms: ms(), ...(warning ? { warning } : {}) };
    } catch (error) {
      return { id, ok: false, count: 0, ms: ms(), error: oneLine(error.message, 200) };
    }
  }));
  items.sort((a, b) => (b.lastAt ?? 0) - (a.lastAt ?? 0));
  return { version: 1, generatedAt: now, days, sources, items };
}

export const toAscii = (value, indent) =>
  JSON.stringify(value, null, indent).replace(/[\u007f-\uffff]/g, (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);

if (process.argv[1] && import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href) {
  const at = process.argv.indexOf("--days");
  const days = at > 0 ? Number(process.argv[at + 1]) : 7;
  if (!(days > 0)) {
    console.error("--days needs a number above 0");
    process.exit(2);
  }
  process.stdout.write(`${toAscii(await snapshot({ days }), process.argv.includes("--pretty") ? 2 : undefined)}\n`);
}
