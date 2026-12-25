#!/usr/bin/env node
// Reads what Claude, Codex (the ChatGPT desktop app) and Mixdog keep on this PC and prints one JSON
// snapshot of the work in them. It only reads: no app file is written and no session is started.
//
//   node collect.mjs [--days 7] [--prs] [--pretty]
//
// --prs adds the pull requests of each task and asks GitHub for their state through `gh`. That takes
// seconds, so the page does it less often.
//
// The output is ASCII (other characters as \uXXXX), so a reader that splits it into chunks cannot
// break a character. Needs Node 22.15 or newer, whose node:sqlite takes file: addresses.
import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const MINUTE = 60_000;
// The longest gap between two records of a running Codex task was 5 minutes on the PC this was built for.
export const SILENT_AFTER = 10 * MINUTE;
// A running Mixdog task went more than 6 minutes without a heartbeat there.
export const MIXDOG_SILENT_AFTER = 20 * MINUTE;
const TAIL_BYTES = 2 * 1024 * 1024;
export const MIXDOG_SCHEMA = 22;

// ---- text -------------------------------------------------------------------------------------

export function oneLine(text, max = 90) {
  const line = String(text ?? "").replace(/\s+/g, " ").trim();
  const chars = [...line];
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : line;
}

const ASKS = /(\?|？|까요[.!]?|(알려|말씀해|골라|선택해|정해|승인해|확인해)\s?(주세요|주십시오)[.!]?)$/;
const TIDY = /(보관|아카이브|archive|worktree|워크트리|(지울|삭제할|정리할|닫을)까요|(지우|삭제하|정리하|닫으)려면|(지워|삭제해|정리해|닫아)도)/i;
const WORK = /(병합|머지|merge|푸시|push|커밋|commit|배포|deploy|\bPR)/i;

// A box of side notes some replies end with. Its questions are not for the person.
const NOTES = /`?[★✶] Insight ─+`?[\s\S]*?(\n`?─{5,}`?|$)/g;
/** Whether a sentence stops inside a quotation: `"할까요?` of `"할까요?"라고 묻습니다`. */
const quoted = (sentence) => (sentence.match(/"/g) ?? []).length % 2 === 1 || sentence.lastIndexOf("“") > sentence.lastIndexOf("”");

/** The sentence near the end of a reply that asks for an answer, or null. A guess made from wording. */
export function findAsk(text) {
  const lines = String(text ?? "")
    .replace(/```[\s\S]*?```/g, "\n")
    .replace(NOTES, "\n")
    .split("\n")
    .map((line) => line.replace(/^[\s>#*\-\d.)]+/, "").replace(/[*_`\s"'”’)]+$/g, "").trim())
    .filter(Boolean)
    .slice(-3);
  for (const line of lines.reverse()) {
    const sentences = line.match(/[^.?!？]+[.?!？]*/g) ?? [line];
    for (const sentence of sentences.reverse()) {
      if (ASKS.test(sentence.trim()) && !quoted(sentence)) return oneLine(sentence, 160);
    }
  }
  return null;
}

/** Whether a question is only about archiving or cleaning up. */
export const isTidy = (ask) => TIDY.test(ask) && !WORK.test(ask);

// "needs" is work that stands still until the person answers. "check" is worth a look, but waits for nothing.
const asked = (ask) => (isTidy(ask) ? { state: "check", reason: "tidy", ask } : { state: "needs", ask });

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

/**
 * Gives `read` an app's database and leaves no file behind. A plain read-only connection is not enough for that: on a
 * database in WAL mode that no app has open it creates the -wal and -shm files, and nobody removes them.
 *
 * - Open in the app (both files are there): read through them, which has the newest records.
 * - Closed: everything is in the main file, so read that alone (`immutable`).
 * - Not closed properly (a -wal with records but no -shm): read a copy, which SQLite can recover without touching ours.
 *
 * The app may open or close it meanwhile. If the files changed under one of the last two, that reading is thrown away.
 */
export async function readDb(file, read) {
  const { DatabaseSync } = await import("node:sqlite");
  const stat = (name) => fs.statSync(name, { throwIfNoEntry: false });
  const look = () => {
    const [main, wal, shm, journal] = ["", "-wal", "-shm", "-journal"].map((end) => stat(file + end));
    return { inUse: Boolean((wal && shm) || journal), left: wal?.size > 0,
      mark: [main?.size, main?.mtimeMs, wal?.size, wal?.mtimeMs, Boolean(shm), Boolean(journal)].join() };
  };
  const use = (target) => {
    const db = new DatabaseSync(target, { readOnly: true, timeout: 1000 });
    try {
      return read(db);
    } finally {
      db.close();
    }
  };
  for (let attempt = 0; attempt < 3; attempt++) {
    const { inUse, left, mark } = look();
    if (inUse) return use(file);
    let copy, result, failure;
    try {
      if (left) {
        copy = fs.mkdtempSync(path.join(os.tmpdir(), "ai-dashboard-db-"));
        for (const end of ["", "-wal"]) fs.copyFileSync(file + end, path.join(copy, `db${end}`));
        result = use(path.join(copy, "db"));
      } else {
        const address = pathToFileURL(file);
        address.searchParams.set("immutable", "1");
        result = use(address);
      }
    } catch (error) {
      failure = error;
    } finally {
      if (copy) fs.rmSync(copy, { recursive: true, force: true });
    }
    if (look().mark !== mark) continue;
    if (failure) throw failure;
    return result;
  }
  throw new Error("the app was opening or closing its database");
}

// ---- pull requests ----------------------------------------------------------------------------

const PULL = /https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/pull\/(\d+)/g;

/** The pull requests named in some texts, each once. */
export function pullsIn(...texts) {
  const found = new Map();
  for (const [url, owner, repo, number] of texts.join("\n").matchAll(PULL)) {
    found.set(url.toLowerCase(), { url, owner, repo, number: Number(number), state: null });
  }
  return [...found.values()];
}

function gh(input) {
  return new Promise((resolve, reject) => {
    const child = execFile("gh", ["api", "graphql", "--hostname", "github.com", "--input", "-"],
      { timeout: 25_000, maxBuffer: 16 * 1024 * 1024, windowsHide: true },
      (error, stdout, stderr) => {
        // One pull request that cannot be read makes gh fail, but the others are in the output.
        try {
          const answer = JSON.parse(stdout);
          if (answer.data) return resolve(answer);
        } catch {
          // Not an answer: report the error below.
        }
        reject(new Error(error?.code === "ENOENT" ? "gh is not on PATH" : oneLine(stderr || error?.message || "gh gave no answer", 200)));
      });
    child.stdin.on("error", () => {}); // gh ended before it read the query; the callback reports why.
    child.stdin.end(input);
  });
}

const CHECKS = { SUCCESS: "pass", FAILURE: "fail", ERROR: "fail", PENDING: "pending", EXPECTED: "pending" };

/**
 * Fills in the state of pull requests from GitHub, in place, and returns what went wrong, if anything did. Those it
 * could not read keep what they had and are marked `unread`; `missing` names what it could not read of the others.
 * That GitHub does not know or show one is an answer too.
 */
export async function readPulls(pulls, ask = gh) {
  let failure;
  const groups = [...Map.groupBy(pulls, (pull) => pull.url.toLowerCase()).values()];
  const parts = Array.from({ length: Math.ceil(groups.length / 100) }, (_, i) => groups.slice(i * 100, (i + 1) * 100));
  // Together, so that many pull requests take no longer than a few.
  await Promise.all(parts.map(async (part) => {
    const fields = part.map(([{ owner, repo, number }], i) => `p${i}: repository(owner: "${owner}", name: "${repo}") {
      pullRequest(number: ${number}) { state isDraft createdAt mergedAt closedAt title mergeable commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        timelineItems(first: 1, itemTypes: RENAMED_TITLE_EVENT) { nodes { ... on RenamedTitleEvent { previousTitle } } } } }`);
    const { data = {}, errors = [] } = await ask(JSON.stringify({ query: `{ ${fields.join("\n")} }` })).catch((error) => ({ errors: [error] }));
    part.forEach((same, i) => {
      const found = data[`p${i}`]?.pullRequest;
      const own = errors.filter((one) => one.path?.[0] === `p${i}`);
      if (!found && own[0]?.type === "NOT_FOUND") return;
      const lost = own.map((one) => ({ commits: "checks", mergeable: "conflict" })[one.path[2]]);
      if (!found || own.length) failure ??= (own[0] ?? errors[0])?.message ?? "GitHub left a pull request out of its answer";
      if (!found || lost.includes(undefined)) {
        for (const pull of same) pull.unread = true;
        return;
      }
      const open = found.state === "OPEN";
      const checks = CHECKS[found.commits?.nodes?.[0]?.commit?.statusCheckRollup?.state];
      const state = { state: open && found.isDraft ? "draft" : found.state.toLowerCase(), title: oneLine(found.title),
        createdAt: time(found.createdAt), createdAs: found.timelineItems?.nodes?.[0]?.previousTitle ?? found.title, endedAt: time(found.mergedAt ?? found.closedAt),
        ...(open && checks ? { checks } : {}), ...(open && found.mergeable === "CONFLICTING" ? { conflict: true } : {}), ...(open && lost.length ? { missing: lost } : {}) };
      for (const pull of same) Object.assign(pull, state);
    });
  }));
  return failure;
}

// ---- Claude -----------------------------------------------------------------------------------

const textOf = (content) =>
  typeof content === "string"
    ? content
    : (Array.isArray(content) ? content : [])
        .filter((block) => ["text", "input_text", "output_text"].includes(block?.type))
        .map((block) => block.text)
        .join("\n");

// What a command such as /compact leaves behind. A skill command starts with <command-message> and is real input.
const COMMAND_RECORD = /^\s*<(command-name|local-command-)/;

/** Whether a user record is something the person wrote, not a tool result, command output, notice or summary. */
function fromPerson(record) {
  if (record.isMeta || record.isCompactSummary) return false;
  const origin = record.turnOrigin?.kind ?? record.turnOrigin;
  if (typeof origin === "string" && origin !== "human") return false;
  const text = textOf(record.message?.content);
  return Boolean(text.trim()) && !COMMAND_RECORD.test(text);
}

/** The last reply in a transcript that the person has not answered, when it was written, and the session's link id. */
export function claudeTail(records) {
  const tail = { reply: null, replyId: null, repliedAt: null, command: false, lastAt: null, bridge: null };
  for (const record of records) {
    if (record.type === "bridge-session" && record.bridgeSessionId) tail.bridge = record.bridgeSessionId;
    if (record.isSidechain || (record.type !== "assistant" && record.type !== "user")) continue;
    const text = textOf(record.message?.content);
    if (record.type === "assistant") {
      if (text.trim()) Object.assign(tail, { reply: text, replyId: record.uuid ?? null, repliedAt: time(record.timestamp), command: false });
    } else if (fromPerson(record)) {
      Object.assign(tail, { reply: null, replyId: null, repliedAt: null }); // Its question is answered.
    } else if (text.trim()) {
      if (/^\s*<command-name>/.test(text)) tail.command = true;
      continue; // A command or notice is not work on the task.
    }
    tail.lastAt = time(record.timestamp) ?? tail.lastAt;
  }
  return tail;
}

/**
 * State of a Claude session. `entry` is its line in `claude agents --json`, or null when it is not open.
 * `session` is what the desktop app keeps about it. Its summary of a reply counts only while it is about the last one.
 */
export function claudeState(entry, { reply, replyId, repliedAt, command }, session) {
  // A background session reports `state`, an open one `status`.
  if (entry?.status === "waiting" || entry?.state === "blocked") {
    return { state: "needs", ask: findAsk(reply), reason: entry.waitingFor || "waiting" };
  }
  if (entry?.status === "busy" || entry?.state === "working") return { state: "running" };
  if (entry?.state === "failed") return { state: "check", reason: "failed" };
  if (entry && entry.status !== "idle" && !["done", "stopped"].includes(entry.state)) return { state: "check", reason: "unknown" };
  const ask = findAsk(reply);
  // A session that a project chat started reports there, and the person reads it there.
  const unread = repliedAt && session && !session.remoteControlSpawn && !(session.lastFocusedAt >= repliedAt);
  const ended = unread ? { state: "check", reason: "unread" } : { state: "done" };
  const summary = session?.postTurnSummary;
  if (replyId && summary?.summarizes_uuid === replyId) {
    const action = oneLine(summary.needs_action, 160) || ask;
    if (summary.status_category === "blocked") return summary.asks_user ? asked(action) : { state: "check", reason: "blocked", ask: action };
    if (summary.goes_on && !session.remoteControlSpawn) return { state: "check", reason: "unfinished" };
    if (["completed", "review_ready"].includes(summary.status_category)) {
      return summary.asks_user && ask ? { state: "check", reason: isTidy(ask) ? "tidy" : "offer", ask } : ended;
    }
  }
  if (!ask) return ended;
  // Someone who runs only a command after a question has seen it and may be done with the task.
  return command && !isTidy(ask) ? { state: "check", reason: "command", ask } : asked(ask);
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

const list = (dir) => {
  try {
    return fs.readdirSync(dir);
  } catch {
    return [];
  }
};

/** What the desktop app keeps about its sessions, by session id. It also knows the ones that are not open. */
function desktopSessions(root, since) {
  const sessions = new Map();
  for (const app of list(root).filter((name) => name.startsWith("claude_"))) {
    const base = path.join(root, app, "claude-code-sessions");
    for (const file of list(base).flatMap((one) => list(path.join(base, one)).flatMap((two) =>
      list(path.join(base, one, two)).filter((name) => /^local_.*\.json$/.test(name)).map((name) => path.join(base, one, two, name))))) {
      try {
        if (fs.statSync(file).mtimeMs < since) continue;
        const session = JSON.parse(fs.readFileSync(file, "utf8"));
        if (session.cliSessionId) sessions.set(session.cliSessionId, session);
      } catch {
        // The app may be writing or removing it. The next reading has it.
      }
    }
  }
  return sessions;
}

/** The pull requests a Claude session opened. The app also lists ones the session only looked at. */
const claudePulls = (session) => (session?.prs ?? []).filter((one) => one.own).flatMap((one) =>
  pullsIn(one.url).map((pull) => ({ ...pull, state: one.state?.toLowerCase() ?? null }))).reverse();

/** The link id a session last had, from the whole transcript. */
function claudeBridge(file) {
  const bytes = fs.readFileSync(file);
  for (let at = bytes.length; at > 0;) {
    at = bytes.lastIndexOf('"bridge-session"', at - 1);
    if (at < 0) break;
    const end = bytes.indexOf(10, at);
    try {
      const record = JSON.parse(bytes.toString("utf8", bytes.lastIndexOf(10, at) + 1, end < 0 ? bytes.length : end));
      if (record.type === "bridge-session" && record.bridgeSessionId) return record.bridgeSessionId;
    } catch {
      // Being written.
    }
  }
  return null;
}

export async function collectClaude({ home, desktop, since, prs, listAgents = claudeAgents }) {
  const entries = new Map((await listAgents()).map((entry) => [entry.sessionId ?? entry.id ?? String(entry.pid), entry]));
  const sessions = desktop ? desktopSessions(desktop, since) : new Map();
  const projects = path.join(home, "projects");
  const files = new Map(list(projects).flatMap((folder) =>
    list(path.join(projects, folder)).filter((name) => name.endsWith(".jsonl")).map((name) => [name, path.join(projects, folder, name)])));
  const items = [];
  for (const id of new Set([...entries.keys(), ...sessions.keys()])) {
    const entry = entries.get(id) ?? null;
    const session = sessions.get(id);
    if (!entry && !(session.lastActivityAt >= since)) continue;
    if (session?.isArchived && !(entry?.status === "busy" || entry?.state === "working")) continue;
    const file = files.get(`${id}.jsonl`);
    let tail = claudeTail(file ? readTail(file, TAIL_BYTES / 8) : []);
    if (file && !tail.reply) tail = claudeTail(readTail(file));
    // Only a session the desktop app does not know needs its web link, and that may lie anywhere in the file.
    if (file && !session) tail.bridge ??= claudeBridge(file);
    const cwd = entry?.cwd ?? session?.cwd;
    items.push({
      id: `claude:${id}`,
      tool: "claude",
      title: oneLine(entry?.name || session?.title || folderName(cwd) || id),
      folder: folderName(cwd),
      lastAt: tail.lastAt ?? time(session?.lastActivityAt) ?? time(entry?.startedAt),
      app: session?.sessionId ? `claude://claude.ai/epitaxy/${session.sessionId}` : null,
      url: claudeUrl(tail.bridge ?? session?.bridgeSessionIds?.at?.(-1)),
      ...claudeState(entry, tail, session),
      ...(prs ? { prs: claudePulls(session) } : {}),
    });
  }
  return { items, ...(desktop && !sessions.size ? { warning: "desktop app session list not found" } : {}) };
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
    if (question) return { lastAt, state: "needs", ask, reason: "question" };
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

export async function collectCodex({ home, now, since, prs }) {
  const file = path.join(home, "state_5.sqlite");
  if (!fs.existsSync(file)) throw new Error("state_5.sqlite not found");
  const pulls = new Map();
  const rows = await readDb(file, (db) => {
    if (prs) {
      // Its payload may be a pull request, or a finished worktree with the ones opened from it.
      const attached = db.prepare(`SELECT thread_id, payload FROM thread_attachments
        WHERE attachment_type IN ('pull_request', 'archived_worktree') ORDER BY created_at DESC, id`).all();
      for (const [id, found] of Map.groupBy(attached, (one) => one.thread_id)) pulls.set(id, pullsIn(...found.map((one) => one.payload)));
    }
    // All of them, however old: an agent that runs now may have been started by one that has been still for days.
    return db.prepare(`SELECT id, rollout_path, source, thread_source, cwd, title, name, updated_at, archived
      FROM threads ORDER BY updated_at DESC`).all();
  });
  const parents = new Map(rows.map((row) => [row.id, codexParent(row.source)]));
  const children = new Map();
  for (const row of rows) {
    if (!parents.get(row.id) || row.archived || row.updated_at * 1000 < now - 60 * MINUTE) continue;
    const { state, lastAt } = codexTail(row.rollout_path, now);
    if (state !== "running") continue;
    // An agent may have been started by another agent: it counts for every task above it.
    const above = new Set([row.id]);
    for (let id = parents.get(row.id); id && !above.has(id); id = parents.get(id)) {
      above.add(id);
      const one = children.get(id) ?? { count: 0, lastAt: 0 };
      children.set(id, { count: one.count + 1, lastAt: Math.max(one.lastAt, lastAt) });
    }
  }
  const mine = rows.filter((row) => !row.archived && (row.updated_at * 1000 >= since || children.has(row.id))
    && (row.thread_source === "user" || (row.thread_source !== "subagent" && ["vscode", "cli"].includes(row.source))));
  const items = mine.map((row) => {
    let state = codexTail(row.rollout_path, now);
    // Old records are compressed or removed. A task that has been still for a day is not running.
    if (state.reason === "unreadable" && row.updated_at * 1000 < now - 24 * 60 * MINUTE) state = { state: "done", lastAt: null };
    const running = children.get(row.id);
    if (running) state = { ...(state.state === "needs" ? state : { state: "running" }), lastAt: Math.max(state.lastAt ?? 0, running.lastAt) };
    return {
      id: `codex:${row.id}`,
      tool: "codex",
      title: oneLine(row.name || row.title || row.id),
      folder: folderName(row.cwd),
      app: `codex://threads/${row.id}`,
      url: null,
      ...(running ? { children: running.count } : {}),
      ...(prs ? { prs: pulls.get(row.id) ?? [] } : {}),
      ...state,
      lastAt: state.lastAt ?? row.updated_at * 1000,
    };
  });
  return { items };
}

// ---- Mixdog -----------------------------------------------------------------------------------

/** The last reply of a Mixdog session. The store has only its first 160 characters; the log has all of it. */
function mixdogReply(db, home, session) {
  const rows = db.prepare(`SELECT file_no, frame_offset, frame_len FROM history
    WHERE session = ? AND superseded_rev IS NULL ORDER BY ordinal DESC LIMIT 40`).all(session);
  for (const row of rows) {
    const fd = fs.openSync(path.join(home, "sessions", session, `log.${String(row.file_no).padStart(6, "0")}`), "r");
    try {
      const frame = Buffer.alloc(row.frame_len);
      const text = frame.toString("utf8", 0, fs.readSync(fd, frame, 0, frame.length, row.frame_offset));
      const record = JSON.parse(text.slice(text.indexOf("{")));
      const content = record.role === "assistant" ? textOf(record.body?.inline?.content) : "";
      if (content.trim()) return content;
    } finally {
      fs.closeSync(fd);
    }
  }
  return null;
}

/**
 * The addresses in the output of a command line with `gh pr create` that may be of what it created. Each stands alone
 * on a line, but so does the one of a pull request that was there already, below a line that says so. The exit code
 * cannot tell them apart: it is that of the whole command line, which often goes on after `gh`.
 */
function createdIn(text) {
  const lines = text.split("\n").map((line) => line.trim()).filter(Boolean);
  const alone = lines.filter((line) => /^https:\/\/\S+$/.test(line));
  const existing = new Set(lines.filter((line, i) => /already exists:$/.test(lines[i - 1])));
  return alone.filter((line) => !existing.has(line)).join("\n");
}

/** The parts of a command line: here-strings, a here-document, comments, quoted text, separators, spaces. */
const PART = new RegExp([
  /@'\n(?<raw>[\s\S]*?)\n'@/, /@"\n(?<here>[\s\S]*?)\n"@/, /<<-?\s*(?<q>['"]?)(?<end>\w+)\k<q>[^\n]*\n[\s\S]*?^\s*\k<end>$/,
  /(?<=^|\s)#[^\n]*|<#[\s\S]*?#>|[`\\]\n|[\d*]?>&\d|[ \t]+/, /'(?<single>(?:[^']|'')*)'/, /"(?<double>(?:[^"\\`]|""|[\\`][\s\S])*)"/,
  /(?<split>[;&|\n(){}])/, /[\\`](?<escaped>["'`$])/, /(?<other>[\s\S])/,
].map((part) => part.source).join("|"), "gm");

/**
 * The commands in a command line, each as its words. PowerShell and sh differ, and either may have run it: where the
 * two could read it differently, or something in it runs out of sight, it is not `clear`.
 */
function commandsIn(line) {
  const commands = [[]];
  let word = null, clear = true;
  const end = () => { if (word !== null) commands.at(-1).push(word); word = null; };
  for (const { groups } of line.replaceAll("\r\n", "\n").matchAll(PART)) {
    const { raw, here, end: mark, single, double, split, escaped, other } = groups;
    const quoted = here ?? double;
    if (quoted !== undefined && /\$\(|\\["`$]/.test(quoted)) clear = false;
    if (split || mark) { end(); commands.push([]); if (mark) clear = false; }
    else if (raw !== undefined) word = (word ?? "") + raw;
    else if (single !== undefined) word = (word ?? "") + single.replaceAll("''", "'");
    else if (quoted !== undefined) {
      word = (word ?? "") + quoted.replace(/""|`([\s\S])|\\(["`$])/g, (_, tick, slash) => ({ n: "\n", r: "\r", t: "\t" })[tick] ?? tick ?? slash ?? '"');
    } else if (escaped || other) {
      if (escaped || /["'`]/.test(other)) clear = false;
      word = (word ?? "") + (escaped ?? other);
    } else end();
  }
  end();
  return { commands: commands.filter((words) => words.length), clear };
}

/** The value of an option of `gh`, null if it is not given. */
function option(args, short, long) {
  const at = args.findLastIndex((word) => word === long || word.startsWith(short) || word.startsWith(`${long}=`));
  if (at < 0) return null;
  return args[at] === short || args[at] === long ? args[at + 1] ?? null : args[at].slice(args[at].startsWith("--") ? long.length + 1 : 2);
}

/** A word, or the text that the command line gives the variable it names. One that may have another value stays as it is. */
function resolve(word, commands) {
  const name = /^\$(\w+)$/.exec(word ?? "")?.[1].toLowerCase();
  if (!name) return word;
  const values = [];
  for (const [first, ...rest] of commands) {
    const set = /^\$?(\w+)(\W?=)?/.exec(first);
    if (/^(for|read|export|local|declare|set-variable|sv)$/i.test(first)) {
      if (rest.some((one) => one.toLowerCase().replace(/=.*/s, "") === name)) return word;
    } else if (set?.[1].toLowerCase() === name && (set[2] || rest.length)) { // `$a='b'`, `$a = 'b'` or `a=b`
      const given = set[2] ? [set[2], first.slice(set[0].length), ...rest].filter(Boolean) : rest;
      if (given[0] !== "=" || given.length !== 2 || /\$/.test(given[1])) return word;
      values.push(given[1]);
    }
  }
  return values.length === 1 ? values[0] : word;
}

/**
 * The title and the repository that a command gives the pull request it creates, each null if it gives none; undefined
 * if it creates none. A repository that only the shell knew is "?".
 */
function creation(words, commands) {
  const own = words[1] === "=" && words[0].startsWith("$") ? words.slice(2) : words.slice(words.findIndex((word) => !/^(\w+=.*|then|else|do)$/s.test(word)));
  if (!/^(.*[\\/])?gh(\.exe)?$/i.test(own[0])) return undefined;
  const args = own.slice(1);
  if (args[0] !== "pr" || args[1] !== "create" || args.includes("--dry-run")) return undefined;
  const given = resolve(option(args, "-R", "--repo"), commands);
  const repo = given === null ? null : /^(?:https?:\/\/)?(?:[^/\s$]+\/)?([^/\s$]+\/[^/\s$]+?)(?:\.git)?\/?$/.exec(given)?.[1].toLowerCase() ?? "?";
  return { title: resolve(option(args, "-t", "--title"), commands), repo };
}

/**
 * The pull requests a Mixdog session may have opened, from what its `gh pr create` commands printed. The same command
 * line may have looked up others, so each carries in `made` when each command line that printed it ran, what it created
 * and whether it did nothing else; `opened` decides with those.
 */
export function mixdogPulls(lines) {
  const calls = new Map();
  const tasks = new Map(); // A long command goes on in the background, and a later `task` call has its output.
  const pulls = new Map();
  for (const line of lines) {
    if (!/pr\W+create/.test(line) && !(tasks.size && line.includes('"toolCalls"')) && !(calls.size && line.includes('"toolCallId"'))) continue;
    let item;
    try {
      item = JSON.parse(line.slice(line.indexOf("{"))).body?.inline;
    } catch {
      continue; // Being written.
    }
    for (const { id, name, arguments: args } of item?.toolCalls ?? []) {
      if (name === "shell" && /pr\W+create/.test(args?.command)) {
        const { commands, clear } = commandsIn(args.command);
        const creations = commands.map((words) => creation(words, commands)).filter(Boolean);
        if (creations.length) calls.set(id, { from: time(item.createdAt), creations, single: clear && commands.length === 1 });
      } else if (name === "task" && tasks.has(args?.task_id)) calls.set(id, tasks.get(args.task_id));
    }
    const call = calls.get(item?.toolCallId);
    if (!call) continue;
    calls.delete(item.toolCallId);
    const text = textOf(item.content);
    const task = /^task_id:\s*(\S+)/m.exec(text)?.[1];
    if (task) tasks.set(task, call);
    for (const pull of pullsIn(createdIn(text))) {
      const key = pull.url.toLowerCase();
      if (!pulls.has(key)) pulls.set(key, { ...pull, made: [] });
      pulls.get(key).made.push({ ...call, to: time(item.toolTiming?.resultCompletedAt) });
    }
  }
  return [...pulls.values()].reverse();
}

const plain = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

/**
 * Whether a pull request is what a command line created: made while it ran, under the title and in the repository
 * given. Null if that takes an answer that GitHub did not give.
 */
function fits({ title, repo }, { from, to }, pull) {
  if (!title || !from || !to || (repo && repo !== `${pull.owner}/${pull.repo}`.toLowerCase())) return false;
  if (pull.unread) return null;
  return pull.createdAt >= from - MINUTE && pull.createdAt <= to + MINUTE && plain(title) === plain(pull.createdAs);
}

/**
 * Whether a session opened a pull request, given all it may have opened; null if GitHub has yet to say. What
 * `gh pr create` alone printed is what it created. A longer command line may have printed others, even ones another
 * task created at that moment: there it has to fit what the command created, and be the only one that does.
 */
export function opened(pull, all = [pull]) {
  if (!pull.made || pull.made.some((run) => run.single)) return true; // Without `made` the app says so itself.
  const answers = pull.made.flatMap((run) => run.creations.map((one) => {
    const beside = all.filter((other) => other !== pull && other.made?.some((its) => its.creations === run.creations)).map((other) => fits(one, run, other));
    const own = fits(one, run, pull);
    return own === false || (own && beside.includes(true)) ? false : own && !beside.includes(null) ? true : null;
  }));
  return answers.includes(true) || (answers.includes(null) ? null : false);
}

function mixdogLog(home, session) {
  const dir = path.join(home, "sessions", session);
  return list(dir).filter((name) => /^log\.\d+$/.test(name)).sort()
    .flatMap((name) => fs.readFileSync(path.join(dir, name), "utf8").split("\n"));
}

export async function collectMixdog({ home, now, since, prs }) {
  const file = path.join(home, "index", "store.sqlite");
  if (!fs.existsSync(file)) throw new Error("index/store.sqlite not found");
  const isMine = (row) => row.source_type === "lead" && row.visibility === "ordinary" && !row.archived && !row.closed && !row.deleted
    && row.row_count > 0;
  const { rows, waiting, version } = await readDb(file, (db) => {
    const found = db.prepare(`SELECT s.id, s.parent_session_id AS parent, s.source_type, s.visibility, s.cwd, s.title, s.user_name,
        s.updated_at, s.activity, s.archived, s.closed, s.deleted, s.summary, s.row_count,
        (SELECT t.phase FROM turns t WHERE t.session = s.id ORDER BY t.started_ordinal DESC LIMIT 1) AS phase
      FROM sessions s ORDER BY s.updated_at DESC`).all(); // However old: see collectCodex.
    for (const row of found.filter((one) => isMine(one) && one.updated_at >= since && one.phase === "completed")) {
      try {
        row.reply = mixdogReply(db, home, row.id);
      } catch {
        // Fall back on the preview below.
      }
    }
    return {
      rows: found,
      waiting: new Set(db.prepare("SELECT DISTINCT session FROM approvals").all().map((row) => row.session)),
      version: db.prepare("PRAGMA user_version").get().user_version,
    };
  });
  for (const row of rows) {
    try {
      row.summary = JSON.parse(row.summary);
    } catch {
      row.summary = {};
    }
    // `activity` stands still during a long turn; the heartbeat and updated_at do not.
    row.lastAt = Math.max(time(row.updated_at) ?? 0, time(row.summary.lastHeartbeatAt) ?? 0) || null;
    // After a turn it is the other way round: updated_at moves on while nothing happens.
    if (row.phase !== "started") row.lastAt = time(row.activity) ?? row.lastAt;
    row.fresh = row.lastAt !== null && now - row.lastAt <= MIXDOG_SILENT_AFTER;
  }
  const byParent = Map.groupBy(rows.filter((row) => row.parent), (row) => row.parent);
  const below = (id, seen = new Set([id])) =>
    (byParent.get(id) ?? []).filter((row) => !seen.has(row.id)).flatMap((row) => {
      seen.add(row.id);
      return [row, ...below(row.id, seen)];
    });
  const items = rows
    .filter(isMine)
    .map((row) => {
      const agents = below(row.id).filter((agent) => !agent.closed && !agent.deleted);
      return { row, agents, running: agents.filter((agent) => agent.phase === "started" && agent.fresh) };
    })
    .filter(({ row, agents, running }) => row.updated_at >= since || running.length || [row, ...agents].some((one) => waiting.has(one.id)))
    .map(({ row, agents, running }) => {
      let state = { state: "done" };
      if ([row, ...agents].some((one) => waiting.has(one.id))) state = { state: "needs", ask: null, reason: "approval" };
      else if ((row.phase === "started" && row.fresh) || running.length) state = { state: "running" };
      else if (row.phase === "started") state = { state: "check", reason: "silent" };
      else if (row.phase === "failed") state = { state: "check", reason: "failed" };
      else if (row.phase === "interrupted") state = { state: "done", reason: "interrupted" };
      else {
        const ask = findAsk(row.reply ?? row.summary.lastMessagePreview);
        if (ask) state = asked(ask);
        else if (row.phase === "completed" && row.summary.readState?.messageCount < row.summary.messageCount) state = { state: "check", reason: "unread" };
      }
      return {
        id: `mixdog:${row.id}`,
        tool: "mixdog",
        title: oneLine(row.user_name || row.title || row.summary.title || row.id),
        folder: folderName(row.cwd),
        lastAt: Math.max(row.lastAt ?? 0, ...running.map((agent) => agent.lastAt)) || null,
        app: `mixdog://session/${row.id}`,
        url: null,
        ...(running.length ? { children: running.length } : {}),
        ...(prs ? { prs: mixdogPulls(mixdogLog(home, row.id)) } : {}),
        ...state,
      };
    });
  return { items, ...(version === MIXDOG_SCHEMA ? {} : { warning: `store version ${version}, checked with ${MIXDOG_SCHEMA}` }) };
}

// ---- snapshot ---------------------------------------------------------------------------------

/** One source that fails does not hide the others: its error is reported beside their items. */
export async function snapshot({ now = Date.now(), days = 7, prs = false, askGitHub, env = process.env, homedir = os.homedir(), listAgents } = {}) {
  const since = now - days * 24 * 60 * MINUTE;
  const jobs = {
    claude: () => collectClaude({ home: env.CLAUDE_CONFIG_DIR || path.join(homedir, ".claude"), since, prs, listAgents,
      desktop: env.LOCALAPPDATA ? path.join(env.LOCALAPPDATA, "Claude-Data") : null }),
    codex: () => collectCodex({ home: env.CODEX_HOME || path.join(homedir, ".codex"), now, since, prs }),
    mixdog: () => collectMixdog({ home: env.MIXDOG_DATA_DIR || path.join(homedir, ".mixdog", "data"), now, since, prs }),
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
  const pulls = items.flatMap((item) => item.prs ?? []);
  const prError = pulls.length ? oneLine(await readPulls(pulls, askGitHub) ?? "", 200) : "";
  for (const item of items) {
    // One that GitHub's answer could still confirm stays in as `unsure`: the page may have seen it confirmed before.
    if (item.prs) item.prs = item.prs.filter((pull) => opened(pull, item.prs) !== false)
      .map((pull) => (opened(pull, item.prs) ? pull : { ...pull, unsure: true }))
      .map(({ made, createdAt, createdAs, ...pull }) => pull);
  }
  return { version: 1, generatedAt: now, days, sources, items, ...(prError ? { prError } : {}) };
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
  process.stdout.write(`${toAscii(await snapshot({ days, prs: process.argv.includes("--prs") }), process.argv.includes("--pretty") ? 2 : undefined)}\n`);
}
