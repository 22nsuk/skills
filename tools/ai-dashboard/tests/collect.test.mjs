import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  askKind, claudeState, claudeUrl, codexParent, codexState, findAsk, oneLine, readTail, snapshot, toAscii,
} from "../collect.mjs";

const NOW = Date.parse("2026-12-24T05:00:00Z");
const ago = (minutes) => new Date(NOW - minutes * 60_000).toISOString();
const made = [];
const tempDir = () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ai-dashboard-"));
  made.push(dir);
  return dir;
};
after(() => made.forEach((dir) => fs.rmSync(dir, { recursive: true, force: true })));
const jsonl = (file, records) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, records.map((record) => `${JSON.stringify(record)}\n`).join(""));
};

const say = (role, text, minutes = 1, extra = {}) =>
  ({ type: role, timestamp: ago(minutes), message: { role, content: [{ type: "text", text }] }, ...extra });
const event = (type, minutes) => ({ type: "event_msg", timestamp: ago(minutes), payload: { type } });
const message = (role, text, minutes) => ({ type: "response_item", timestamp: ago(minutes),
  payload: { type: "message", role, content: [{ type: role === "user" ? "input_text" : "output_text", text }] } });

test("findAsk finds a question near the end and ignores earlier ones", () => {
  assert.equal(findAsk("다 고쳤습니다.\n\n**PR을 열까요?**"), "PR을 열까요?");
  assert.equal(findAsk("시험이 통과했습니다. main에 병합할까요? 기본은 squash입니다."), "main에 병합할까요?");
  assert.equal(findAsk("Shall I push it?\n\n- yes\n- no"), "Shall I push it?");
  assert.equal(findAsk("둘 중 하나를 골라 주세요."), "둘 중 하나를 골라 주세요.");
  assert.equal(findAsk("왜 실패했을까요?\n원인은 경로였습니다.\n고쳤습니다.\n시험도 통과했습니다."), null);
  assert.equal(findAsk("끝났습니다.\n```\nwhat?\n```"), null);
  assert.equal(findAsk(""), null);
  assert.equal(findAsk(undefined), null);
});

test("questions about archiving or cleaning up are kept apart", () => {
  assert.equal(askKind("이 세션을 보관할까요?"), "tidy");
  assert.equal(askKind("Archive this session?"), "tidy");
  assert.equal(askKind("수정 커밋을 푸시할까요?"), "decision");
});

test("claudeState", () => {
  const idle = { status: "idle" };
  assert.equal(claudeState({ status: "busy" }, [say("assistant", "할까요?")]).state, "running");
  assert.equal(claudeState(idle, [say("assistant", "끝났습니다.")]).state, "done");
  assert.deepEqual(claudeState(idle, [say("assistant", "푸시할까요?", 3)]),
    { lastAt: NOW - 180_000, bridge: null, state: "needs", kind: "decision", ask: "푸시할까요?" });
  assert.equal(claudeState(idle, [say("assistant", "푸시할까요?", 3), say("user", "응", 2)]).state, "done");
  // A tool result is a user record without text: it does not answer the question.
  const toolResult = { type: "user", timestamp: ago(1), message: { content: [{ type: "tool_result", content: "ok" }] } };
  assert.equal(claudeState(idle, [say("assistant", "푸시할까요?"), toolResult]).state, "needs");
  assert.equal(claudeState(idle, [say("assistant", "끝."), say("assistant", "계속할까요?", 1, { isSidechain: true })]).state, "done");
  const waiting = claudeState({ status: "waiting", waitingFor: "permission prompt" }, []);
  assert.deepEqual([waiting.state, waiting.reason], ["needs", "permission prompt"]);
  assert.equal(claudeState({ state: "blocked" }, []).state, "needs");
  assert.equal(claudeState({ state: "failed" }, []).state, "check");
  assert.equal(claudeState({ status: "something new" }, []).state, "check");
});

test("claudeUrl takes only a session id", () => {
  assert.equal(claudeUrl("session_01Ab"), "https://claude.ai/code/session_01Ab");
  assert.equal(claudeUrl("cse_01Ab"), "https://claude.ai/code/session_01Ab");
  assert.equal(claudeUrl("session_01/../x"), null);
  assert.equal(claudeUrl(null), null);
});

test("codexState", () => {
  assert.equal(codexState([event("task_started", 3), message("assistant", "보는 중", 2)], NOW).state, "running");
  assert.deepEqual(codexState([event("task_started", 40), event("token_count", 30)], NOW),
    { lastAt: NOW - 30 * 60_000, state: "check", reason: "silent" });
  // An interrupted app can leave an earlier start without an end: only the last mark counts.
  assert.equal(codexState([event("task_started", 40), event("task_started", 20), event("task_complete", 10)], NOW).state, "done");
  assert.equal(codexState([message("assistant", "적용할까요?", 2), event("task_complete", 2)], NOW).state, "needs");
  assert.equal(codexState([event("task_started", 9), event("turn_aborted", 8)], NOW).reason, "interrupted");
  assert.equal(codexState([event("token_count", 1)], NOW).state, "running", "the start lies before the tail");
  assert.equal(codexState([], NOW).state, "check");
  const question = { type: "response_item", timestamp: ago(5), payload: { type: "function_call", name: "request_user_input_async" } };
  assert.equal(codexState([question, event("task_complete", 4)], NOW).reason, "question");
  assert.equal(codexState([question, message("user", "A안", 3), event("task_complete", 2)], NOW).state, "done");
});

test("codexParent reads a spawned thread's source", () => {
  assert.equal(codexParent('{"subagent":{"thread_spawn":{"parent_thread_id":"p1","depth":1}}}'), "p1");
  assert.equal(codexParent("vscode"), null);
  assert.equal(codexParent(null), null);
});

test("readTail drops the cut first line and an unfinished last line", () => {
  const file = path.join(tempDir(), "a.jsonl");
  fs.writeFileSync(file, `{"n":1,"pad":"${"가".repeat(50)}"}\n{"n":2}\n{"n":3}\n{"n":`);
  assert.deepEqual(readTail(file).map((record) => record.n), [1, 2, 3]);
  assert.deepEqual(readTail(file, 40).map((record) => record.n), [2, 3]);
});

test("oneLine and toAscii keep whole characters", () => {
  assert.equal(oneLine("a\n b", 10), "a b");
  assert.equal(oneLine("😀😀😀", 2), "😀…");
  const text = toAscii({ a: "작업 😀" });
  assert.match(text, /^[\x20-\x7e]+$/);
  assert.deepEqual(JSON.parse(text), { a: "작업 😀" });
});

function codexHome(dir) {
  const home = path.join(dir, ".codex");
  fs.mkdirSync(home, { recursive: true });
  const db = new DatabaseSync(path.join(home, "state_5.sqlite"));
  db.exec(`CREATE TABLE threads (id TEXT, rollout_path TEXT, source TEXT, thread_source TEXT, cwd TEXT, title TEXT, name TEXT,
    updated_at INTEGER, archived INTEGER)`);
  const add = (id, source, threadSource, records, { minutes = 5, archived = 0 } = {}) => {
    const file = path.join(home, `rollout-${id}.jsonl`);
    jsonl(file, records);
    db.prepare("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)").run(
      id, file, source, threadSource, "C:\\work\\바둑", `제목 ${id}`, null, (NOW - minutes * 60_000) / 1000, archived);
  };
  const spawned = (parent) => JSON.stringify({ subagent: { thread_spawn: { parent_thread_id: parent } } });
  add("run", "vscode", "user", [event("task_started", 2)]);
  add("parent", "vscode", "user", [event("task_complete", 4)]);
  add("child", spawned("parent"), "subagent", [event("task_started", 1)]);
  add("exec", "exec", null, [event("task_started", 1)]);
  add("old", "vscode", "user", [event("task_complete", 4)], { minutes: 60 * 24 * 30 });
  add("archived", "vscode", "user", [event("task_complete", 4)], { archived: 1 });
  db.close();
}

function mixdogHome(dir, version) {
  const index = path.join(dir, ".mixdog", "data", "index");
  fs.mkdirSync(index, { recursive: true });
  const db = new DatabaseSync(path.join(index, "store.sqlite"));
  db.exec(`PRAGMA user_version = ${version};
    CREATE TABLE sessions (id TEXT, parent_session_id TEXT, source_type TEXT, visibility TEXT, cwd TEXT, title TEXT, user_name TEXT,
      updated_at REAL, activity REAL, archived INTEGER, closed INTEGER, deleted INTEGER, summary TEXT);
    CREATE TABLE turns (session TEXT, started_ordinal INTEGER, phase TEXT);
    CREATE TABLE approvals (session TEXT, aid TEXT)`);
  const add = (id, phases, { parent = null, minutes = 1, summary = {}, archived = 0 } = {}) => {
    db.prepare("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)").run(id, parent, parent ? "cli" : "lead",
      parent ? "agent-only" : "ordinary", "C:\\work\\Skills", `제목 ${id}`, null, NOW - minutes * 60_000, 1, archived, 0, 0, JSON.stringify(summary));
    phases.forEach((phase, i) => db.prepare("INSERT INTO turns VALUES (?,?,?)").run(id, i, phase));
  };
  add("lead", ["completed"]);
  add("agent", ["completed", "started"], { parent: "lead" });
  add("grandchild", ["started"], { parent: "agent" });
  add("stuck", ["started"], { minutes: 30 });
  add("beating", ["started"], { minutes: 30, summary: { lastHeartbeatAt: NOW - 60_000 } });
  add("failed", ["completed", "failed"]);
  add("asks", ["completed"], { summary: { lastMessagePreview: "어느 쪽으로 할까요?" } });
  add("approve", ["started"]);
  add("filed", ["completed"], { archived: 1 });
  db.prepare("INSERT INTO approvals VALUES ('approve', 'a1')").run();
  db.close();
}

const take = (options) => snapshot({ now: NOW, env: {}, ...options });
const states = (result, tool) => Object.fromEntries(
  result.items.filter((item) => item.tool === tool).map((item) => [item.id.split(":")[1], item.state]));

test("snapshot joins the three apps and leaves out agents, archived and old work", async () => {
  const dir = tempDir();
  jsonl(path.join(dir, ".claude", "projects", "p", "s1.jsonl"),
    [{ type: "bridge-session", bridgeSessionId: "session_01Ab" }, say("assistant", "보관할까요?")]);
  codexHome(dir);
  mixdogHome(dir, 22);
  const listAgents = async () => [{ sessionId: "s1", name: "정리", status: "idle", cwd: "/work/skills/", startedAt: NOW }];
  const result = await take({ homedir: dir, listAgents });
  assert.deepEqual(result.sources.map(({ id, ok, warning }) => [id, ok, warning]),
    [["claude", true, undefined], ["codex", true, undefined], ["mixdog", true, undefined]]);
  const claude = result.items.find((item) => item.tool === "claude");
  assert.deepEqual([claude.title, claude.folder, claude.kind, claude.url], ["정리", "skills", "tidy", "https://claude.ai/code/session_01Ab"]);
  assert.deepEqual(states(result, "codex"), { run: "running", parent: "running" });
  assert.equal(result.items.find((item) => item.id === "codex:parent").children, 1);
  assert.equal(result.items.find((item) => item.id === "codex:run").folder, "바둑");
  assert.deepEqual(states(result, "mixdog"), {
    lead: "running", stuck: "check", beating: "running", failed: "check", asks: "needs", approve: "needs",
  });
  assert.equal(result.items.find((item) => item.id === "mixdog:lead").children, 2);
});

test("an app that cannot be read is reported and the others stay", async () => {
  const dir = tempDir();
  mixdogHome(dir, 23);
  const result = await take({ homedir: dir, listAgents: async () => { throw new Error("claude is not on PATH"); } });
  const [claude, codex, mixdog] = result.sources;
  assert.deepEqual([claude.ok, claude.error], [false, "claude is not on PATH"]);
  assert.equal(codex.ok, false);
  assert.match(mixdog.warning, /23/);
  assert.ok(mixdog.count > 0);
});

test("reading leaves the apps' files as they were", async () => {
  const dir = tempDir();
  codexHome(dir);
  mixdogHome(dir, 22);
  const files = () => fs.readdirSync(dir, { recursive: true }).sort().map((name) => {
    const stat = fs.statSync(path.join(dir, name));
    return [name, stat.isFile() ? fs.readFileSync(path.join(dir, name)).toString("base64") : ""];
  });
  const before = files();
  await take({ homedir: dir, listAgents: async () => [] });
  assert.deepEqual(files(), before);
});

test("the command prints one ASCII JSON line, also from a path that is not ASCII", () => {
  const dir = path.join(tempDir(), "작업 폴더");
  fs.mkdirSync(dir);
  const script = path.join(dir, "collect.mjs");
  fs.copyFileSync(fileURLToPath(new URL("../collect.mjs", import.meta.url)), script);
  // PATH is empty, so this cannot reach the real `claude`; the homes do not exist.
  const env = { ...process.env, PATH: "", Path: "", CLAUDE_CONFIG_DIR: dir, CODEX_HOME: dir, MIXDOG_DATA_DIR: dir };
  const done = spawnSync(process.execPath, [script, "--days", "2"], { encoding: "utf8", env });
  assert.equal(done.status, 0, done.stderr);
  assert.match(done.stdout, /^[\x20-\x7e]+\n$/);
  assert.equal(JSON.parse(done.stdout).days, 2);
  assert.equal(spawnSync(process.execPath, [script, "--days", "x"], { env }).status, 2);
});
