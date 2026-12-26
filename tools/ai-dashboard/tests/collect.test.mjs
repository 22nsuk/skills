import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { zstdCompressSync } from "node:zlib";
import {
  claudeFacts, claudeTail, claudeUrl, codexFacts, codexParent, codexQuestions, findAsk, isTidy, mixdogPulls, oneLine, opened, pullsIn, readDb, readOpenPulls, readPulls, readTail, remoteName, repoOf, requestIn, snapshot, toAscii,
} from "../collect.mjs";
import { fromPage } from "./from-page.mjs";

// Where the page puts a task that has these facts.
const judge = fromPage("RULES", "judge");
const verdict = (facts) => Object.fromEntries(Object.entries(judge({ facts })).filter(([key, value]) => ["state", "reason", "ask"].includes(key) && value !== undefined));
const claudeState = (...from) => verdict(claudeFacts(...from));
const codexState = (...from) => (({ lastAt, facts }) => ({ lastAt, ...verdict(facts) }))(codexFacts(...from));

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
  assert.equal(findAsk("끝났습니다. 0.5GB인 a.md를 지울까요? 기본은 유지입니다."), "0.5GB인 a.md를 지울까요?");
  assert.equal(findAsk("#20을 병합할까요?"), "#20을 병합할까요?");
  for (const mark of ["## ", "> ", "- ", "1. ", "> - **"]) assert.equal(findAsk(`${mark}2.5 버전으로 할까요?`), "2.5 버전으로 할까요?", mark);
  assert.equal(findAsk("둘 중 하나를 골라 주세요."), "둘 중 하나를 골라 주세요.");
  assert.equal(findAsk("왜 실패했을까요?\n원인은 경로였습니다.\n고쳤습니다.\n시험도 통과했습니다."), null);
  assert.equal(findAsk("끝났습니다.\n```\nwhat?\n```"), null);
  assert.equal(findAsk('버튼 이름은 "보낼까요?"입니다.'), null, "a quoted question");
  assert.equal(findAsk('"빠른 길"로 할까요?'), '"빠른 길"로 할까요?');
  assert.equal(findAsk("끝났습니다.\n`★ Insight ─────────`\n왜 그럴까요?\n`─────────`"), null, "a box of side notes");
  const both = "브랜치가 없으면 없다고, 있으면 이름을 알려 주세요.";
  for (const wrapped of [both.replace(", ", ",\n"), both.replace(", ", ",  \n"), both.replace(", ", ",\\\n"), `> ${both.replace(", ", ",\n> ")}`, `- ${both.replace(", ", ",\n  ")}`]) assert.equal(findAsk(wrapped), both, "a sentence over two lines");
  const other = "브랜치가 없으면 없다고 하고 있으면 알려 주세요.";
  for (const end of ["\n", "  \n", "\\\n", "\r\n"]) assert.equal(findAsk(other.replace("하고 ", `하고${end}`)), other, "stopped anywhere");
  for (const above of ["**결과**", "## 결과", "| a | b |", "- 결과", "결과:", "결과  ", "결과", "결과\n---"]) assert.equal(findAsk(`${above}\n${above === "- 결과" ? "- " : ""}세션을 보관할까요?`), "세션을 보관할까요?", above);
  for (const text of ["[결과](https://a.test/b?c=1)를 남겼습니다.", "결과는 https://a.test/b?c=1 에 있습니다.", "결과: https://a.test/?q"]) assert.equal(findAsk(text), null, "an address");
  assert.equal(findAsk("[PR 3](https://a.test/b?c=1)을 병합할까요?"), "PR 3을 병합할까요?");
  assert.equal(findAsk("https://a.test/b?c=1 을 열까요?"), "https://a.test/b?c=1 을 열까요?");
  assert.equal(findAsk("바꾼 것: a,\n- 세션을 보관할까요?"), "세션을 보관할까요?");
  assert.equal(findAsk(""), null);
  assert.equal(findAsk(undefined), null);
});

test("questions about archiving or cleaning up are kept apart", () => {
  for (const ask of ["이 세션을 보관할까요?", "Archive this session?", "이 작업은 보관해도 될까요?", "세션을 이제 닫으려면 말씀해 주세요.", "끝난 워크트리를 정리할까요?", "워크트리와 임시 폴더를 지울까요?", "세션 3개를 닫아도 될까요?", "worktree 정리할까요?", "이 작업의 worktree, 브랜치, QA 폴더를 지울까요?", "Archive this AB-12 session?", "병합된 브랜치를 지울까요?", "Should I delete the merged branch?", "워크트리, 브랜치, 임시 폴더를 지울까요?", "Should I remove the old worktree?"]) assert.equal(isTidy(ask), true, ask);
  for (const ask of ["수정 커밋을 푸시할까요?", "PR을 병합하고 워크트리를 정리할까요?", "어느 워크트리에서 작업할까요?", "테스트용 워크트리를 만들까요?", "Which worktree should I use?",
    "보관함 화면부터 만들까요?", "이 설정 파일을 삭제할까요?", "세션 만료 코드를 지울까요?", "세션을 저장하는 코드를 삭제할까요?",
    "원본 파일을 삭제하려면 승인이 필요합니다. 진행할까요?", "지우려면 말씀해 주세요.", "Should I archive the repository before migrating it?", "Should I remove the session cookie check?",
    "Should I remove this file from the worktree?", "Should I delete the file on this branch?", "워크트리에서 이 파일을 지울까요?", "워크트리와 원본 파일을 삭제할까요?",
    "Should I delete files outside the worktree?", "Should I delete everything inside this worktree?", "Should I close the active database session?", "로그인 세션을 삭제할까요?", "남은 작업을 정리할까요?", "데이터베이스 세션을 닫아도 될까요?",
    "이 세션을 닫을까요, 아니면 실패한 시험을 계속 고칠까요?", "Should I close the session, or continue debugging the failing tests?", "Should I back up the changes before I delete the worktree?"]) assert.equal(isTidy(ask), false, ask);
});

test("claudeTail finds the reply the person has not answered", () => {
  const ask = say("assistant", "푸시할까요?", 3, { uuid: "r1" });
  const reply = (...records) => claudeTail([ask, ...records]).reply;
  assert.deepEqual(claudeTail([ask]), 
    { reply: "푸시할까요?", over: false, replyId: "r1", repliedAt: NOW - 180_000, command: false, lastAt: NOW - 180_000, bridge: null, jobs: new Map(), earlier: null, heard: false });
  assert.equal(reply(say("user", "응", 2)), null);
  assert.equal(reply(say("user", "응", 2, { turnOrigin: { kind: "human" } })), null);
  assert.equal(reply(say("user", "<command-message>review</command-message>", 2)), null, "a skill command is a new task");
  // None of these is an answer.
  const others = [
    { type: "user", timestamp: ago(1), message: { content: [{ type: "tool_result", content: "ok" }] } },
    say("user", "<command-name>/keepwarm</command-name>"),
    say("user", "<local-command-stdout>ok</local-command-stdout>"),
    say("user", "caveat", 1, { isMeta: true }),
    say("user", "summary", 1, { isCompactSummary: true, turnOrigin: "human" }),
    say("user", "done", 1, { turnOrigin: "task_notification" }),
    say("user", "done", 1, { origin: { kind: "task-notification" } }),
    { type: "user", timestamp: ago(1), message: { content: "<task-notification>\n<status>completed</status>\n</task-notification>" } },
    say("assistant", "계속할까요?", 1, { isSidechain: true }),
  ];
  for (const record of others) assert.equal(reply(record), "푸시할까요?", JSON.stringify(record));
  assert.equal(claudeTail([ask, others[1]]).lastAt, NOW - 180_000, "a command is not work on the task");
  assert.deepEqual(others.map((record) => claudeTail([ask, record]).command), [false, true, false, false, false, false, false, false, false]);
  assert.equal(claudeTail([others[1], ask]).command, false, "only a command after the reply counts");
});

test("a question stays open while only notices make the session go on", () => {
  const ask = say("assistant", "푸시할까요?", 9), notice = say("user", "<task-notification>끝</task-notification>", 5), done = say("assistant", "빌드가 끝났습니다.", 4, { uuid: "r2" });
  const state = (records, session) => claudeState({ status: "idle", startedAt: NOW }, claudeTail(records), session);
  const facts = claudeFacts(null, claudeTail([ask, notice, done]), undefined);
  assert.deepEqual(facts, { aside: { reason: "earlier", ask: "푸시할까요?", at: NOW - 9 * 60_000 } });
  assert.equal(state([ask, notice, done, notice, done]).reason, "earlier", "after a second one too");
  for (const from of [{ isMeta: true, turnOrigin: { kind: "host_synthetic" } }, { origin: { kind: "peer" } }]) assert.equal(state([ask, say("user", "보고", 5, from), done]).reason, "earlier", "a session it started reports");
  assert.equal(state([ask, say("user", "계속해", 5, { turnOrigin: "sdk" }), done]).state, "done", "a program speaks for the person");
  assert.equal(state([ask, say("user", "응", 6), notice, done]).state, "done", "the person answered");
  assert.equal(state([ask, notice, say("assistant", "병합할까요?", 4)]).ask, "병합할까요?", "it asked something else");
  assert.equal(state([{ ...ask, message: { ...ask.message, stop_reason: "tool_use" } }, notice, done]).state, "done", "it asked itself and went on");
  for (const session of [{ remoteControlSpawn: {} }, { spawnedFrom: {} }]) assert.equal(state([ask, notice, done], session).state, "done", "its question was answered elsewhere");
  assert.equal(state([ask, notice, done], { lastFocusedAt: NOW, postTurnSummary: { summarizes_uuid: "r2", status_category: "completed" } }).reason, "earlier", "the summary is about the last reply");
});

test("a request that may need no answer is worth a look, any other waits for one", () => {
  const state = (reply) => claudeState({ status: "idle" }, { reply });
  for (const text of ["문제가 생기면 말씀해 주세요.", "원하시면 말씀해 주세요.", "더 필요하면 알려 주세요.", "다른 의견이 있으면 언제든 말씀해 주세요.", "되돌리려면 이 스레드에서 말씀해 주세요.", "오류가 보이면 바로 알려주세요.", "CI가 끝나면 말씀해 주세요.", "설정을 바꾸려면 언제든지 말씀해 주세요.", "취소하려면 '취소'라고 말씀해 주세요.", "되돌리려면 대상 커밋을 알려 주세요.", "언제든 말씀해 주세요.", "이 화면 아래에 다른 문제가 있으면 바로 알려 주세요."]) assert.deepEqual(state(text), { state: "check", reason: "optional", ask: text });
  for (const text of ["시험이 통과하면 병합할지 정해 주세요.", "로그인이 완료되면 알려 주세요.", "인증이 끝나면 알려 주세요.", "진행하려면 말씀해 주세요.", "문제가 없으면 승인해 주세요.", "문제가 있으면 되돌릴까요?", "어느 쪽이 좋은지 알려 주세요.",
    "작업을 계속하려면 대상 브랜치를 알려 주세요.", "계속하려면 여기에 말씀해 주세요.", "배포하려면 어느 환경인지 알려 주세요.", "적용하려면 대상 브랜치를 이 스레드에 알려 주세요.", "배포하려면 경로 알려 주세요.",
    "배포하려면 대상 브랜치가 main이 맞는지 확인해 주세요.", "이 기능을 지원하면 알려 주세요.", "진행하려면 '진행'이라고 말씀해 주세요.",
    "브랜치가 있으면 이름을, 없으면 '없음'이라고 알려 주세요.", "브랜치가 없으면 없다고, 있으면 이름을 알려 주세요.",
    "브랜치가 있으면 이름을, 없다면 없다고 알려 주세요.", "브랜치가 있으면 이름을, 없는 경우 없다고 알려 주세요.", "브랜치가 있으면 이름을 적고 없어도 알려 주세요.",
    "브랜치가 있으면 이름을, 없을 땐 없다고 알려 주세요.", "브랜치가 있으면 이름을, 없을 시에는 없다고 알려 주세요.", "브랜치가 없을 땐 없다고 하고 있으면 알려 주세요.", "브랜치가 있으면 이름을 알려 주세요."]) assert.deepEqual(state(text), { state: "needs", ask: text });
  assert.equal(findAsk("병합할까요? 문제가 있으면 말씀해 주세요."), "병합할까요?");
  const tidy = "이 세션을 보관할까요?", extra = "문제가 있으면 말씀해 주세요.";
  assert.equal(findAsk(`어느 브랜치를 사용할까요?\n${tidy}\n${extra}`), "어느 브랜치를 사용할까요?");
  assert.equal(findAsk(`${tidy}\n${extra}`), tidy);
  const long = `${"자세한 설명과 ".repeat(30)}다른 의견이 있으면 말씀해 주세요.`;
  assert.deepEqual(state(long), { state: "check", reason: "optional", ask: oneLine(long, 160) }, "judged from all of it");
  assert.equal(findAsk(`병합할까요?\n${long}`), "병합할까요?");
});

test("a session that waits for what it runs in the background is running", () => {
  const did = (minutes, toolUseResult, text = "ok") => ({ type: "user", timestamp: ago(minutes), toolUseResult, message: { content: [{ type: "tool_result", content: text }] } });
  const notice = (id, body) => `<task-notification>\n<task-id>${id}</task-id>\n${body}\n</task-notification>`;
  const ended = (id, status = "completed") => notice(id, `<status>${status}</status>`);
  const jobs = (...records) => [...claudeTail(records).jobs.keys()];
  const start = did(9, { backgroundTaskId: "b1" });
  assert.deepEqual(jobs(start, did(8, { isAsync: true, agentId: "a1" }), did(7, { taskId: "m1" }, "Monitor started (task m1, expires in 5m)"), did(6, { taskId: "t1" }, "Updated task")), ["b1", "a1", "m1"]);
  assert.deepEqual(jobs(start, { type: "user", timestamp: ago(5), message: { content: ended("b1") } }), []);
  assert.deepEqual(jobs(start, say("user", ended("b1"), 5, { origin: { kind: "task-notification" } })), [], "as a block of text");
  for (const text of [ended("b1"), `예: ${ended("b1")}`]) assert.deepEqual(jobs(start, say("user", text, 5, { origin: { kind: "human" } })), ["b1"], "the person quotes one");
  assert.deepEqual(jobs(start, { type: "attachment", attachment: { prompt: ended("b1", "failed") } }), []);
  assert.deepEqual(jobs(start, { type: "queue-operation", operation: "enqueue", content: ended("b1", "killed") }), []);
  assert.deepEqual(jobs(start, did(5, { task_id: "b1", task_type: "local_bash" })), [], "it was stopped");
  assert.deepEqual(jobs(start, did(5, {}, ended("b1"))), ["b1"], "a tool printed it");
  assert.deepEqual(jobs(start, { type: "user", message: { content: notice("b1", "<event>line</event>") } }), ["b1"]);
  assert.deepEqual(jobs(start, { type: "user", message: { content: notice("b1", "<event>[Monitor expired after 5m]</event>") } }), []);
  assert.deepEqual(jobs(did(9, { isAsync: true, agentId: "a1" }), { type: "user", message: { content: ended("a1") } }, did(3, { resumedAgentId: "a1" })), ["a1"]);

  const open = { status: "idle", startedAt: NOW - 60 * 60_000 }, tail = { reply: "기다립니다.", replyId: "r", jobs: new Map([["b1", NOW - 9 * 60_000]]) };
  const state = (summary, entry = open, more = {}) => claudeState(entry, { ...tail, ...more }, { ...(summary && { postTurnSummary: { summarizes_uuid: "r", ...summary } }) });
  assert.deepEqual(state(null), { state: "running", reason: "background" });
  assert.equal(state({ status_category: "review_ready", goes_on: true }).state, "running");
  assert.equal(state({ status_category: "review_ready", goes_on: true }, open, { jobs: new Map() }).reason, "unfinished");
  assert.equal(state({ status_category: "completed" }).state, "done", "a server that stays on");
  assert.equal(state({ status_category: "blocked", needs_action: "승인", asks_user: true, goes_on: true }).state, "needs");
  assert.deepEqual(state({ status_category: "blocked", needs_action: "승인" }), { state: "running", reason: "background", ask: "승인" });
  assert.equal(state(null, open, { reply: "어느 쪽으로 할까요?" }).state, "needs");
  assert.equal(state(null, open, { reply: "이 세션을 보관할까요?" }).state, "running", "that can wait");
  assert.equal(state(null, null).state, "done", "the session is closed");
  assert.equal(state(null, { ...open, startedAt: NOW }).state, "done", "it ran before the app was started again");
});

test("repoOf reads the remote of a folder, also in a worktree", () => {
  for (const address of ["https://github.com/me/shop.git", "https://github.com/me/shop", "git@github.com:me/shop.git", "ssh://git@host/me/shop/"]) assert.equal(remoteName(address), "shop", address);
  assert.equal(remoteName(null), null);
  const dir = tempDir(), main = path.join(dir, "folder"), tree = path.join(dir, "tree");
  fs.mkdirSync(path.join(main, ".git", "worktrees", "tree"), { recursive: true });
  fs.mkdirSync(path.join(main, "src"));
  fs.mkdirSync(tree);
  assert.equal(repoOf(main), null, "no config");
  fs.writeFileSync(path.join(main, ".git", "config"), '[remote "fork"]\n\turl = https://github.com/me/other.git\n[remote "origin"]\n\tfetch = x\n\turl = https://github.com/me/shop.git\n');
  fs.writeFileSync(path.join(main, ".git", "worktrees", "tree", "commondir"), "../..\n");
  fs.writeFileSync(path.join(tree, ".git"), `gitdir: ${path.join(main, ".git", "worktrees", "tree")}\n`);
  assert.deepEqual([main, path.join(main, "src"), tree, path.join(dir, "gone")].map(repoOf), ["shop", "shop", "shop", null]);
});

test("requestIn takes what the person asked for from the first message of a session", () => {
  const first = '<wake><message from="agent" id="1">no</message><message trigger="true" from="human">링크 &amp; 버튼을\n고쳐줘</message></wake>';
  assert.equal(requestIn([{ type: "mode" }, say("user", "<wake>전달문</wake>", 9, { isMeta: true }), say("user", first), say("user", "later")]), "링크 & 버튼을 고쳐줘");
  assert.equal(requestIn([say("user", "<relay><note>\n시험을 돌린다.</note></relay>", 9, { isMeta: true }), say("user", first)]), "시험을 돌린다.");
  assert.equal(requestIn([say("user", "그냥 시작")]), "");
  assert.equal(requestIn([]), "");
});

test("readOpenPulls lists the person's open pull requests", async () => {
  const node = { url: url(1), number: 1, title: "a", isDraft: true, updatedAt: ago(5), mergeable: "CONFLICTING", repository: { name: "shop", owner: { login: "me" } }, commits: { nodes: [{ commit: { statusCheckRollup: { state: "FAILURE" } } }] } };
  assert.deepEqual(await readOpenPulls(async () => ({ data: { viewer: { pullRequests: { nodes: [node] } } } })), { lost: 0, error: undefined, ended: [], pulls:
    [{ url: url(1), owner: "me", repo: "shop", number: 1, title: "a", state: "draft", createdAt: null, updatedAt: NOW - 5 * 60_000, checks: "fail", conflict: true }] });
  // GitHub answers with what it could read and says what it could not.
  const errors = [{ message: "timeout", path: ["viewer", "pullRequests", "nodes", 0, "commits", "nodes", 0] }, { message: "no access", path: ["viewer", "pullRequests", "nodes", 1] }];
  const { pulls: [part, ...others], lost, error } = await readOpenPulls(async () => ({ data: { viewer: { pullRequests: { nodes: [{ ...node, commits: null }, null, { ...node, repository: null }] } } }, errors }));
  assert.deepEqual([part.checks, part.conflict, part.missing, others, lost, error], [undefined, true, ["checks"], [], 2, "timeout"]);
  const ended = { url: url(2), number: 2, title: "b", state: "MERGED", createdAt: ago(9), mergedAt: ago(3), closedAt: ago(3), repository: node.repository };
  const both = await readOpenPulls(async () => ({ data: { viewer: { pullRequests: { nodes: [node] }, ended: { nodes: [ended, null] } } }, errors: [{ message: "timeout", path: ["viewer", "ended", "nodes", 1] }] }));
  assert.deepEqual([both.error, both.ended], [undefined, [{ url: url(2), owner: "me", repo: "shop", number: 2, title: "b", state: "merged", createdAt: NOW - 9 * 60_000, endedAt: NOW - 3 * 60_000 }]]);
  await assert.rejects(readOpenPulls(async () => ({ data: { viewer: null }, errors: [{ message: "Bad credentials" }] })), /Bad credentials/);
});

test("claudeState", () => {
  const idle = { status: "idle" };
  const ends = (reply) => ({ reply, replyId: "r1" });
  assert.equal(claudeState({ status: "busy" }, ends("할까요?")).state, "running");
  assert.deepEqual(claudeState(idle, ends("푸시할까요?")), { state: "needs", ask: "푸시할까요?" });
  assert.deepEqual(claudeState(idle, { ...ends("푸시할까요?"), command: true }), { state: "check", reason: "command", ask: "푸시할까요?" });
  assert.deepEqual(claudeState(idle, ends("이 세션을 보관할까요?")), { state: "check", reason: "tidy", ask: "이 세션을 보관할까요?" });
  for (const entry of [idle, null]) {
    assert.equal(claudeState(entry, ends("끝났습니다.")).state, "done");
    assert.equal(claudeState(entry, ends(null)).state, "done");
  }
  assert.deepEqual(claudeState({ status: "waiting", waitingFor: "permission prompt" }, ends(null)),
    { state: "needs", ask: null, reason: "permission prompt" });
  assert.equal(claudeState({ state: "blocked" }, ends(null)).state, "needs");
  assert.equal(claudeState({ state: "failed" }, ends(null)).state, "check");
  assert.equal(claudeState({ status: "something new" }, ends(null)).state, "check");
});

test("a question asked before the agents it started are done is not hidden under them", () => {
  const ends = (stop_reason, text = "병합할까요?") => { const record = say("assistant", text, 9, { uuid: "r1" }); record.message.stop_reason = stop_reason; return record; };
  const state = (records, entry = { status: "busy" }, session = undefined) => claudeState(entry, claudeTail(records), session);
  for (const entry of [{ status: "busy" }, { state: "working" }]) assert.deepEqual(state([ends("end_turn")], entry), { state: "needs", ask: "병합할까요?" });
  assert.ok(claudeFacts({ status: "busy" }, claudeTail([ends("end_turn")])).background, "and that they go on is still told");
  assert.deepEqual(state([ends("end_turn", "끝나면 알리겠습니다.")]), { state: "running", reason: "background" });
  for (const stop of ["tool_use", null, undefined]) assert.equal(state([ends(stop)]).state, "running", "in the middle of a turn");
  const next = [say("user", "응"), say("user", "<command-name>/compact</command-name>"), say("user", "<task-notification>끝</task-notification>"), say("user", "보고", 1, { origin: { kind: "peer" } })];
  for (const record of next) assert.deepEqual(state([ends("end_turn"), record]), { state: "running" }, "something began another turn");
  const summary = { postTurnSummary: { summarizes_uuid: "r1", status_category: "completed", asks_user: true } };
  assert.equal(state([ends("end_turn")], undefined, summary).state, "running", "an offer after finished work can wait");
});

test("claudeState trusts the desktop app's summary only while it is about the last reply", () => {
  const tail = { reply: "승인하시길 권합니다.", replyId: "r2" };
  const state = (summary, of = tail, entry = null) => claudeState(entry, of, { postTurnSummary: { summarizes_uuid: "r2", ...summary } });
  const blocked = { status_category: "blocked", needs_action: "병합 승인", asks_user: true };
  assert.deepEqual(state(blocked), { state: "needs", ask: "병합 승인" });
  assert.equal(state({ ...blocked, needs_action: "어느 워크트리에서 작업할까요?" }).state, "needs");
  const optional = "쓰고 싶은 이름이 있으면 알려 주세요.";
  assert.deepEqual(state({ ...blocked, needs_action: optional }), { state: "needs", ask: optional }, "the app says that it needs an answer");
  assert.equal(state({ ...blocked, needs_action: "끝난 워크트리를 정리할까요?" }).reason, "tidy");
  for (const needs_action of [undefined, null, " "]) assert.deepEqual(state({ ...blocked, needs_action }), { state: "needs", ask: null });
  assert.deepEqual(state({ ...blocked, asks_user: undefined }), { state: "check", reason: "blocked", ask: "병합 승인" });
  assert.equal(state({ ...blocked, summarizes_uuid: "r1" }).state, "done");
  assert.equal(state(blocked, tail, { status: "busy" }).state, "running");
  assert.equal(state({ status_category: "review_ready", goes_on: true }).reason, "unfinished");
  assert.equal(claudeState(null, tail, { remoteControlSpawn: {}, postTurnSummary: { summarizes_uuid: "r2", status_category: "review_ready", goes_on: true } }).state, "done");
  const question = { reply: "다음 단계도 할까요?", replyId: "r2" };
  assert.equal(state({ status_category: "completed" }, question).state, "done");
  assert.equal(state({ status_category: "completed", asks_user: true }, question).reason, "offer");
  assert.equal(state({ status_category: "new" }, question).state, "needs");
});

test("claudeState asks for a look at a result the person has not opened", () => {
  const tail = { reply: "끝났습니다.", replyId: "r1", repliedAt: NOW };
  const state = (session) => claudeState(null, tail, session);
  assert.deepEqual(state({ lastFocusedAt: NOW - 1 }), { state: "check", reason: "unread" });
  assert.equal(state({}).reason, "unread", "never opened");
  assert.equal(state({ lastFocusedAt: NOW }).state, "done");
  assert.equal(state({ remoteControlSpawn: {} }).state, "done", "its report is read in the project chat");
  assert.equal(state(undefined).state, "done", "not a desktop session");
  assert.equal(claudeState({ status: "busy" }, tail, {}).state, "running");
  assert.equal(claudeState(null, { ...tail, reply: "할까요?" }, {}).state, "needs");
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
  // It may go on while its question waits.
  const ask = (id, title) => ({ type: "response_item", timestamp: ago(5), payload: { type: "function_call", name: "request_user_input_async", call_id: id, arguments: JSON.stringify({ questions: [{ title }] }) } });
  const output = (id, accepted) => ({ type: "response_item", timestamp: ago(5), payload: { type: "function_call_output", call_id: id, output: JSON.stringify({ accepted }) } });
  const answer = (id) => message("user", `<send_user_message_question_reply>${JSON.stringify([{ questionItemId: JSON.stringify(["request_user_input_async", id, 0]), answer: "A" }])}</send_user_message_question_reply>`, 3);
  const asked = [event("task_started", 6), ask("q1", "A와 B 중 어느 쪽?"), output("q1", true), message("assistant", "이어서 합니다.", 4)];
  const waits = { state: "needs", reason: "question", ask: "A와 B 중 어느 쪽?" };
  assert.equal(codexQuestions([ask("q2", "이름은?"), answer("q1")]).open.size, 1, "an answer to one asked before these records");
  const verdictOf = (...records) => { const { lastAt, ...rest } = codexState(records, NOW); return rest; };
  assert.deepEqual(verdictOf(...asked), waits);
  assert.ok(codexFacts(asked, NOW).facts.busy, "and that it goes on is still told");
  assert.deepEqual(verdictOf(...asked, event("task_complete", 2)), waits);
  assert.deepEqual(verdictOf(...asked, ask("q2", "이름은?"), answer("q2")), waits, "the other one was answered");
  for (const said of [answer("q1"), message("user", "A로 해 줘", 3)]) assert.deepEqual(verdictOf(...asked, said), { state: "running" });
  assert.deepEqual(verdictOf(event("task_started", 6), ask("q1", "?"), output("q1", false)), { state: "running" }, "the app did not take it");
  assert.deepEqual(verdictOf(event("task_started", 6), ask("q1", "?"), { type: "response_item", timestamp: ago(5), payload: { type: "function_call_output", call_id: "q1", output: "aborted before it ran" } }), { state: "running" });
  const older = ask("q3", "이름은?");
  older.payload.name = "request_user_input"; // The turn stands still until it is answered.
  assert.equal(verdictOf(event("task_started", 40), older).state, "needs");
  assert.equal(verdictOf(event("task_started", 6), older, { type: "response_item", timestamp: ago(3), payload: { type: "function_call_output", call_id: "q3", output: '{"answers":{}}' } }).state, "running");
});

test("codexState takes only what the person wrote for an answer", () => {
  const user = (...kinds) => ({ ...message("user", "글", 1), payload: { ...message("user", "글", 1).payload, internal_chat_message_metadata_passthrough: { content_item_kinds: kinds } } });
  const state = (...records) => codexState([message("assistant", "적용할까요?", 3), ...records, event("task_complete", 1)], NOW).state;
  assert.equal(state(user("agents_md.project", "environments.context")), "needs");
  assert.equal(state(user("environments.context", "user.text")), "done");
  assert.equal(state(message("user", "응", 2)), "done", "a record that does not say");
  assert.equal(codexFacts([message("assistant", "적용할까요?", 3), event("task_complete", 1)], NOW).facts.question.at, NOW - 3 * 60_000);
});

test("a question of a long Codex task stays open whatever else was answered since", async () => {
  const dir = tempDir();
  codexHome(dir);
  const file = path.join(dir, ".codex", "rollout-run.jsonl");
  const ask = (id) => ({ type: "response_item", timestamp: ago(9), payload: { type: "function_call", name: "request_user_input_async", call_id: id, arguments: JSON.stringify({ questions: [{ title: `${id}?` }] }) } });
  const answer = (id) => message("user", `<send_user_message_question_reply>${JSON.stringify([{ questionItemId: JSON.stringify(["request_user_input_async", id, 0]) }])}</send_user_message_question_reply>`, 3);
  const work = (mb) => Array.from({ length: mb }, () => ({ type: "response_item", timestamp: ago(5), payload: { type: "custom_tool_call_output", output: "가".repeat(340_000) } }));
  const state = async (...records) => {
    jsonl(file, [message("user", "시작", 20), ...records, event("task_complete", 1)]);
    const { state: at, ask: text } = (await take({ homedir: dir, listAgents: async () => [] })).items.find((item) => item.id === "codex:run");
    return [at, text];
  };
  assert.deepEqual(await state(ask("A"), ...work(3), ask("B"), answer("B")), ["needs", "A?"]);
  assert.deepEqual(await state(ask("A"), ...work(3), ask("B"), answer("A")), ["needs", "B?"]);
  assert.deepEqual(await state(ask("A"), ...work(18), ask("B"), answer("B")), ["needs", "A?"], "however long it is");
  const long = [message("user", "시작", 20), ask("A"), ...work(18), ask("B"), answer("B"), event("task_complete", 1)];
  jsonl(file, long);
  fs.writeFileSync(`${file}.zst`, zstdCompressSync(fs.readFileSync(file)));
  fs.rmSync(file);
  assert.equal((await take({ homedir: dir, listAgents: async () => [] })).items.find((item) => item.id === "codex:run").ask, "A?", "and when it is compressed");
  fs.rmSync(`${file}.zst`);
  jsonl(file, [message("user", "시작", 20), ask("A"), { type: "response_item", timestamp: ago(1), payload: { type: "custom_tool_call_output", output: "x".repeat(2_400_000) } }]);
  const one = (await take({ homedir: dir, listAgents: async () => [] })).items.find((item) => item.id === "codex:run");
  assert.deepEqual([one.ask, Boolean(one.facts.busy)], ["A?", true], "below one output longer than what is read first");
  assert.deepEqual(await state(ask("A"), ...work(3), ask("B"), answer("B"), answer("A")), ["done", undefined]);
  assert.deepEqual(await state(ask("A"), ...work(3), message("user", "다른 일부터 해 줘", 2)), ["done", undefined]);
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
  fs.writeFileSync(file, zstdCompressSync(fs.readFileSync(file)));
  assert.deepEqual(readTail(file).map((record) => record.n), [1, 2, 3], "Codex compresses old records");
});

test("oneLine and toAscii keep whole characters", () => {
  assert.equal(oneLine("a\n b", 10), "a b");
  assert.equal(oneLine("😀😀😀", 2), "😀…");
  const text = toAscii({ a: "작업 😀" });
  assert.match(text, /^[\x20-\x7e]+$/);
  assert.deepEqual(JSON.parse(text), { a: "작업 😀" });
});

const url = (number, repo = "shop") => `https://github.com/me/${repo}/pull/${number}`;

test("pullsIn takes each GitHub pull request once", () => {
  assert.deepEqual(pullsIn(`see ${url(1)}/files and ${url(1)}`, `${url(2, "a.b-c")}, https://example.com/me/shop/pull/3`),
    [{ url: url(1), owner: "me", repo: "shop", number: 1, state: null }, { url: url(2, "a.b-c"), owner: "me", repo: "a.b-c", number: 2, state: null }]);
  assert.deepEqual(pullsIn(undefined), []);
});

test("mixdogPulls takes what `gh pr create` printed and not addresses that were only read", () => {
  const line = (inline) => `0001 0002 0000abcd 0000abcd ${JSON.stringify({ k: "item", body: { inline } })}`;
  const call = (id, name, args) => line({ role: "assistant", content: "", toolCalls: [{ id, name, arguments: args }] });
  const result = (toolCallId, content) => line({ role: "tool", content, toolCallId });
  const lines = [
    call("a", "shell", { command: "gh pr view 9" }), result("a", url(9)),
    call("b", "shell", { command: "gh pr create --fill" }), call("c", "shell", { command: "ls" }), result("c", url(8)), result("b", `done\n${url(1)}`),
    call("d", "shell", { command: 'gh "pr" "create"' }), result("d", "background task\ntask_id: t1\n"),
    call("e", "task", { action: "wait", task_id: "other" }), result("e", url(7)),
    call("f", "task", { action: "wait", task_id: "t1" }), result("f", url(2)),
    line({ role: "user", content: `gh pr create ${url(6)}` }), "0001 {\"pr create",
  ];
  assert.deepEqual(mixdogPulls(lines).map((pull) => pull.number), [2, 1]);

  const printed = (text) => mixdogPulls([call("a", "shell", { command: "gh pr create" }), result("a", text)]).map((pull) => pull.number);
  const found = (command) => mixdogPulls([call("a", "shell", { command }), result("a", url(1))])[0]?.made[0];
  const single = (command) => found(command).single;
  for (const command of ["gh pr create --dry-run=false", 'gh pr create --title "a; b & c" --body "x\n| y `n `"z`" $5"', "gh pr create --body 'a\n$(b)'\n", `gh pr create --body @'\nit's; "x\n'@ --draft`]) {
    assert.equal(single(command), true, command);
  }
  for (const command of ["gh pr create; cat a", "gh pr create\ncat a", "gh pr create | tee a", "git push && gh pr create", 'gh pr create --body "$(cat a)"', "gh pr create --body 'a'; cat 'b'", "gh pr create -t a $more", "gh pr create @more", "gh pr create --draft=$draft", "gh pr create --dry-run=$dry"]) {
    assert.equal(single(command), false, command);
  }
  const titles = (command) => found(command)?.titles;
  for (const [command, expected] of [
    ["git push; gh pr create --title 'it''s; a' --body x", ["it's; a"]],
    ['cd a && gh pr create -t "say `"hi`" & go"', ['say "hi" & go']],
    ['cd a && gh pr create -t "say \\"hi\\""', ['say "hi"']],
    ["$url = gh pr create --title=a`\n  --draft; $url", ["a"]],
    ["if ($?) { C:\\bin\\gh.exe pr create -R me/shop --title 'a' 2>&1 }", ["a"]],
    ["gh pr create --title a; gh pr create --fill", ["a", null]],
    ["GH_HOST=github.com gh pr create --title a | cat", ["a"]],
    ["cat > b.md <<'EOF'\ngh pr create --title no\nEOF\ngh pr create --title a --body-file b.md", ["a"]],
    ["@'\ngh pr create --title no\n'@ | Set-Content b.md\ngh pr create --title a", ["a"]],
    ["# gh pr create --title no\ngh pr create --title a", ["a"]],
    ["gh pr list --search 'gh pr create'", undefined], ["gh pr list --search create; echo pr create", undefined], ["echo gh pr create", undefined],
    ["gh pr create --dry-run", undefined], ["gh pr create --dry-run=true -t a", undefined], ["gh pr create --dry-run=false -t a", ["a"]], ["gh pr create --dry-run=$dry -t a", ["a"]], ["rg 'x; gh pr create'", undefined], ["(gh pr view) # ; gh pr create", undefined],
  ]) assert.deepEqual(titles(command), expected, command);
  const exists = `a pull request for branch "x" into branch "main" already exists:\n${url(5)}`;
  assert.deepEqual(printed(`[exit code: 1]\n${exists}\n`), []);
  assert.deepEqual(printed(`[exit code: 0]\r\n${exists.replace("\n", "\r\n")}\r\n${url(5)}\r\n`), [], "and shown again by a later command");
  assert.deepEqual(printed(`${exists}\n${url(6)}`), [6]);
  assert.deepEqual(printed(`[exit code: 8]\n${url(6)}\nchecks pending  ${url(6)}/checks`), [6], "created, and a later command failed");
  assert.deepEqual(printed(`see ${url(5)} for the template`), []);
});

test("readPulls fills in the states and keeps what it had for one GitHub does not return", async () => {
  const pulls = pullsIn(url(1), url(2), url(3), url(4), url(5));
  const again = pullsIn(url(1))[0];
  pulls[4].state = "merged";
  const checks = (state) => ({ nodes: [{ commit: { statusCheckRollup: state && { state } } }] });
  const answers = [
    { state: "OPEN", isDraft: false, title: "a", timelineItems: { nodes: [{ previousTitle: "first" }] }, mergeable: "CONFLICTING", commits: checks("FAILURE") },
    { state: "OPEN", isDraft: true, title: "b", mergeable: "UNKNOWN", commits: checks(null) },
    { state: "MERGED", mergedAt: ago(5), isDraft: false, title: "c", mergeable: "UNKNOWN", commits: checks("FAILURE") },
    { state: "CLOSED", isDraft: true, title: "d", mergeable: "CONFLICTING", commits: checks("SUCCESS") },
  ];
  let calls = 0;
  const failure = await readPulls([...pulls, again], async (input) => {
    calls++;
    assert.match(JSON.parse(input).query, /p4: repository\(owner: "me", name: "shop"\)/);
    return { data: { ...Object.fromEntries(answers.map((pullRequest, i) => [`p${i}`, { pullRequest }])), p4: null }, errors: [{ path: ["p4"], type: "NOT_FOUND" }] };
  });
  assert.equal(failure, undefined, "that there is none is an answer");
  assert.ok(![...pulls, again].some((pull) => pull.unread));
  assert.equal(calls, 1);
  assert.deepEqual(pulls.map(({ state, checks: check, conflict }) => [state, check, conflict]), [
    ["open", "fail", true], ["draft", undefined, undefined], ["merged", undefined, undefined], ["closed", undefined, undefined], ["merged", undefined, undefined]]);
  assert.equal(again.state, "open");
  assert.deepEqual(pulls.slice(0, 2).map((pull) => pull.createdAs), ["first", "b"], "the title it was created with");
  assert.equal(pulls[2].endedAt, NOW - 5 * 60_000);
});

test("readPulls marks only the pull requests that GitHub did not answer for", async () => {
  const pullRequest = { state: "OPEN", title: "a" };
  const many = pullsIn(...Array.from({ length: 150 }, (_, i) => url(i + 1)));
  const some = await readPulls(many, async (input) => {
    if (input.includes("(number: 101)")) throw new Error("offline");
    const data = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`p${i}`, { pullRequest }]));
    return { data: { ...data, p50: { pullRequest: null } }, errors: [{ path: ["p50", "pullRequest"], message: "Something went wrong" }] };
  });
  assert.equal(some, "Something went wrong");
  assert.deepEqual(many.filter((pull) => pull.unread).map((pull) => pull.number), [51, ...Array.from({ length: 50 }, (_, i) => i + 101)]);
  assert.ok(many.every((pull) => pull.unread ? pull.state === null : pull.state === "open"));
  assert.equal(await readPulls(pullsIn(url(1), url(2)), async () => ({ data: { p0: { pullRequest }, p1: null }, errors: [{ path: ["p1"], message: "Try again" }] })), "Try again");

  const three = pullsIn(url(1), url(2), url(3));
  const failed = (i, ...path) => ({ path: [`p${i}`, "pullRequest", ...path], message: "Timeout" });
  assert.equal(await readPulls(three, async () => ({ data: { p0: { pullRequest }, p1: { pullRequest }, p2: { pullRequest: { ...pullRequest, state: "MERGED" } } },
    errors: [failed(0, "commits", "nodes", 0, "commit", "statusCheckRollup"), failed(1, "timelineItems"), failed(2, "mergeable")] })), "Timeout");
  assert.deepEqual(three.map(({ state, missing, unread }) => [state, missing, unread]),
    [["open", ["checks"], undefined], [null, undefined, true], ["merged", undefined, undefined]], "a part of the answer is missing");

  let running = 0, most = 0;
  await readPulls(pullsIn(...Array.from({ length: 250 }, (_, i) => url(i + 1))), async () => {
    most = Math.max(most, ++running);
    await new Promise((resolve) => setTimeout(resolve, 5));
    running--;
    return { data: {} };
  });
  assert.equal(most, 3, "all at once, within one time limit");
});

function codexHome(dir) {
  const home = path.join(dir, ".codex");
  fs.mkdirSync(home, { recursive: true });
  const db = new DatabaseSync(path.join(home, "state_5.sqlite"));
  db.exec(`PRAGMA journal_mode = WAL;
    CREATE TABLE threads (id TEXT, rollout_path TEXT, source TEXT, thread_source TEXT, cwd TEXT, title TEXT, name TEXT,
    updated_at INTEGER, archived INTEGER);
    CREATE TABLE thread_attachments (id TEXT, thread_id TEXT, attachment_type TEXT, payload TEXT, created_at INTEGER)`);
  const attach = db.prepare("INSERT INTO thread_attachments VALUES (?,?,?,?,?)");
  attach.run("1", "run", "pull_request", JSON.stringify({ url: url(1), root: null }), 1);
  attach.run("2", "run", "archived_worktree", JSON.stringify({ pullRequests: [{ payload: { url: url(2) } }, { payload: { url: url(1) } }] }), 2);
  attach.run("3", "run", "image", JSON.stringify({ url: url(3) }), 3);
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
  add("top", "vscode", "user", [event("task_complete", 4)]);
  add("middle", spawned("top"), "subagent", [event("task_complete", 60 * 25)], { minutes: 60 * 25 });
  add("deep", spawned("middle"), "subagent", [event("task_started", 1)]);
  add("ancient", "vscode", "user", [event("task_complete", 60 * 24 * 30)], { minutes: 60 * 24 * 30 });
  add("late", spawned("ancient"), "subagent", [event("task_started", 1)]);
  add("follow", "vscode", "mcp_app_follow_up", [event("task_complete", 4)]);
  add("gone", "vscode", "user", [], { minutes: 60 * 48 });
  fs.rmSync(path.join(home, "rollout-gone.jsonl"));
  add("packed", "vscode", "user", [message("assistant", "적용할까요?", 60 * 48), event("task_complete", 60 * 48)], { minutes: 60 * 48 });
  const packed = path.join(home, "rollout-packed.jsonl");
  fs.writeFileSync(`${packed}.zst`, zstdCompressSync(fs.readFileSync(packed)));
  fs.rmSync(packed);
  add("exec", "exec", null, [event("task_started", 1)]);
  add("old", "vscode", "user", [event("task_complete", 4)], { minutes: 60 * 24 * 30 });
  add("archived", "vscode", "user", [event("task_complete", 4)], { archived: 1 });
  db.close();
}

function mixdogHome(dir, version) {
  const index = path.join(dir, ".mixdog", "data", "index");
  fs.mkdirSync(index, { recursive: true });
  const db = new DatabaseSync(path.join(index, "store.sqlite"));
  db.exec(`PRAGMA journal_mode = WAL; PRAGMA user_version = ${version};
    CREATE TABLE sessions (id TEXT, parent_session_id TEXT, source_type TEXT, visibility TEXT, cwd TEXT, title TEXT, user_name TEXT,
      updated_at REAL, activity REAL, archived INTEGER, closed INTEGER, deleted INTEGER, summary TEXT, row_count INTEGER);
    CREATE TABLE history (session TEXT, ordinal INTEGER, superseded_rev INTEGER, file_no INTEGER, frame_offset INTEGER, frame_len INTEGER);
    CREATE TABLE turns (session TEXT, started_ordinal INTEGER, phase TEXT);
    CREATE TABLE approvals (session TEXT, aid TEXT)`);
  const add = (id, phases, { parent = null, minutes = 1, summary = {}, activity = 1, archived = 0, count = 2, log = null } = {}) => {
    db.prepare("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)").run(id, parent, parent ? "cli" : "lead",
      parent ? "agent-only" : "ordinary", "C:\\work\\Skills", `제목 ${id}`, null, NOW - minutes * 60_000, activity, archived, 0, 0, JSON.stringify(summary), count);
    if (log) {
      const file = path.join(dir, ".mixdog", "data", "sessions", id, "log.000000");
      fs.mkdirSync(path.dirname(file), { recursive: true });
      let offset = 0;
      log.forEach(([role, content, prompt, at], i) => {
        const frame = Buffer.from(`0001 0002 0000abcd 0000abcd ${JSON.stringify({ k: "item", role, prompt, body: { inline: { content, ...(at && { meta: { transcript: { at } } }) } } })}\n`);
        fs.appendFileSync(file, frame);
        db.prepare("INSERT INTO history VALUES (?,?,?,?,?,?)").run(id, i, null, 0, offset, frame.length);
        offset += frame.length;
      });
    }
    phases.forEach((phase, i) => db.prepare("INSERT INTO turns VALUES (?,?,?)").run(id, i, phase));
  };
  add("lead", ["completed"]);
  add("agent", ["completed", "started"], { parent: "lead" });
  add("grandchild", ["started"], { parent: "agent" });
  add("top", ["completed"], { minutes: 6 });
  add("middle", ["completed"], { parent: "top", minutes: 60 * 25 });
  add("deep", ["started"], { parent: "middle" });
  add("ancient", ["completed"], { minutes: 60 * 24 * 30 });
  add("late", ["started"], { parent: "ancient" });
  add("old", ["completed"], { minutes: 60 * 24 * 30, summary: { lastMessagePreview: "할까요?" } });
  add("stuck", ["started"], { minutes: 30 });
  add("quiet", ["started"], { minutes: 15 });
  add("empty", [], { count: 0 });
  add("beating", ["started"], { minutes: 30, summary: { lastHeartbeatAt: NOW - 60_000 } });
  add("failed", ["completed", "failed"]);
  add("unread", ["completed"], { summary: { messageCount: 4, readState: { messageCount: 2 } } });
  add("read", ["completed"], { activity: NOW - 9 * 60_000, summary: { messageCount: 4, readState: { messageCount: 4 } } });
  add("asks", ["completed"], { summary: { lastMessagePreview: "어느 쪽으로 할까요?" } });
  add("asksOn", ["completed"], { summary: { lastMessagePreview: "어느 쪽으로 할까요?" } });
  add("helper", ["started"], { parent: "asksOn" });
  const preview = { lastMessagePreview: "긴 답변의 앞부분" };
  add("asksLate", ["completed"], { summary: preview, log: [["user", "해 줘"], ["assistant", "긴 답변.\n진행할까요?"], ["assistant", ""]] });
  add("answered", ["completed"], { summary: { lastMessagePreview: "할까요?" }, log: [["assistant", "할까요?"], ["user", "응"], ["assistant", "끝."]] });
  add("wordless", ["completed"], { summary: preview, log: [["assistant", "할까요?"], ["user", "응", {}], ["assistant", ""]] });
  add("noticed", ["completed"], { activity: NOW - 5 * 60_000, summary: preview, log: [["assistant", "할까요?", undefined, NOW - 26 * 3_600_000], ["user", "에이전트가 끝났습니다."], ["assistant", ""]] });
  add("approve", ["started"]);
  add("filed", ["completed"], { archived: 1 });
  db.prepare("INSERT INTO approvals VALUES ('approve', 'a1')").run();
  db.close();
}

const take = async (options) => {
  const result = await snapshot({ now: NOW, env: {}, wsl: null, ...options });
  return { ...result, items: result.items.map(judge) };
};
const states = (result, tool) => Object.fromEntries(
  result.items.filter((item) => item.tool === tool).map((item) => [item.id.split(":")[1], item.state]));

test("snapshot joins the three apps and leaves out agents, archived and old work", async () => {
  const dir = tempDir();
  jsonl(path.join(dir, ".claude", "projects", "p", "s1.jsonl"),
    [{ type: "bridge-session", bridgeSessionId: "session_01Ab" }, say("assistant", "이 세션을 보관할까요?")]);
  codexHome(dir);
  mixdogHome(dir, 22);
  const listAgents = async () => [{ sessionId: "s1", name: "정리", status: "idle", cwd: "/work/skills/", startedAt: NOW }];
  const result = await take({ homedir: dir, listAgents });
  assert.deepEqual(result.sources.map(({ id, ok, warning }) => [id, ok, warning]),
    [["claude", true, undefined], ["codex", true, undefined], ["mixdog", true, undefined]]);
  const claude = result.items.find((item) => item.tool === "claude");
  assert.deepEqual([claude.title, claude.folder, claude.reason, claude.url], ["정리", "skills", "tidy", "https://claude.ai/code/session_01Ab"]);
  assert.deepEqual(states(result, "codex"), { run: "running", parent: "running", top: "running", ancient: "running", follow: "done", gone: "done", packed: "needs" });
  assert.equal(result.items.find((item) => item.id === "codex:parent").children, 1);
  assert.equal(result.items.find((item) => item.id === "codex:top").children, 1, "an agent started by an agent");
  assert.equal(result.items.find((item) => item.id === "codex:run").folder, "바둑");
  assert.deepEqual(states(result, "mixdog"), {
    lead: "running", top: "running", ancient: "running", stuck: "check", beating: "running", failed: "check", asks: "needs", asksOn: "needs", approve: "needs",
    quiet: "running", asksLate: "needs", answered: "done", wordless: "done", noticed: "needs", unread: "check", read: "done",
  });
  assert.equal(result.items.find((item) => item.id === "mixdog:lead").children, 2);
  assert.equal(result.items.find((item) => item.id === "mixdog:read").lastAt, NOW - 9 * 60_000, "updated_at moves on after a turn");
  const noticed = result.items.find((item) => item.id === "mixdog:noticed");
  assert.deepEqual([noticed.facts.question.at, noticed.lastAt], [NOW - 26 * 3_600_000, NOW - 5 * 60_000], "a turn without a word does not ask again");
  assert.deepEqual(["claude:s1", "codex:run", "mixdog:lead"].map((id) => result.items.find((item) => item.id === id).app),
    [null, "codex://threads/run", "mixdog://session/lead"], "a Claude session the desktop app does not know has only its web link");
});

test("work in WSL is read inside it, and only while it runs", { skip: process.platform === "win32" && "sh and node stand in for the distribution" }, async () => {
  const dir = tempDir(), inside = path.join(dir, "inside"), home = path.join(dir, "home");
  codexHome(inside);
  mixdogHome(inside, 22);
  let running = "Ubuntu\r\ndocker-desktop\r\nEmpty\r\n", broken = false, reads = 0;
  const wsl = async (args, input) => {
    if (args[0] === "--list") {
      if (running === null) throw Object.assign(new Error("not found"), { code: "ENOENT" });
      if (running === "none") throw Object.assign(new Error("실행 중인 배포가 없습니다."), { code: 1 });
      if (running === "broken") throw Object.assign(new Error(`${"긴 설명 ".repeat(60)}Error code: Wsl/EnumerateDistros/Service/0x8000ffff`), { code: 4294967295 });
      if (running === "late") throw Object.assign(new Error("timed out"), { code: null, killed: true });
      return running;
    }
    const [, name, exec, sh, flag, line, ...rest] = args;
    assert.deepEqual([exec, sh, flag, rest], ["--exec", "sh", "-c", []]);
    assert.ok(["Ubuntu", "Empty"].includes(name), name);
    if (broken) throw new Error("node: not found");
    if (name === "Ubuntu") reads++;
    const cwd = name === "Ubuntu" ? inside : path.join(dir, name);
    fs.mkdirSync(cwd, { recursive: true });
    const done = spawnSync("sh", ["-c", line.replace("/usr/local/bin:", `${path.dirname(process.execPath)}:`)], { input, encoding: "utf8", env: { HOME: cwd } });
    assert.equal(done.status, 0, done.stderr);
    assert.match(done.stdout, /^[\x20-\x7e]*$/);
    return done.stdout;
  };
  const run = (more) => take({ homedir: home, listAgents: async () => [], wsl, ...more });
  const one = (result, id) => result.items.find((item) => item.id === id);
  const result = await run();
  assert.deepEqual(states(result, "codex"), { run: "running", parent: "running", top: "running", ancient: "running", follow: "done", gone: "done", packed: "needs" });
  assert.deepEqual([one(result, "codex:run").wsl, one(result, "codex:run").prs, one(result, "mixdog:lead").app], ["Ubuntu", undefined, null]);
  assert.deepEqual(result.sources.at(-1), { ...result.sources.at(-1), id: "wsl", ok: true, count: result.items.length });
  assert.deepEqual(fs.readdirSync(path.join(home, ".ai-dashboard")), ["wsl.json"]);

  // Asking it more often would keep it awake.
  assert.equal((await run({ now: NOW + 30_000 })).items.length, result.items.length);
  assert.equal(reads, 1);
  const pulls = await run({ now: NOW + 30_000, prs: true, askGitHub: async () => { throw new Error("offline"); } });
  assert.deepEqual(one(pulls, "codex:run").prs.map((pull) => pull.number), [2, 1]);
  jsonl(path.join(inside, ".codex", "rollout-deep.jsonl"), [event("task_started", 40), { type: "response_item", timestamp: ago(29), payload: { type: "function_call_output", output: url(31) } }]);
  const listed = await run({ now: NOW + 30_000, prs: true, askGitHub: async () => ({ data: { viewer: { pullRequests: { nodes: [{ url: url(31), number: 31, createdAt: ago(30), repository: { name: "shop", owner: { login: "me" } } }] } } } }) });
  assert.deepEqual(one(listed, "codex:top").prs.map((pull) => [pull.number, pull.likely]), [[31, true]], "opened there");
  await run({ now: NOW + 60_000 });
  await run({ now: NOW + 70_000, days: 14 });
  assert.equal(reads, 4, "once to look for the pull request, after a minute, and for a longer period");

  broken = true;
  const failed = await run({ now: NOW + 130_000 });
  assert.ok(one(failed, "codex:run"), "what was read last stays");
  assert.match(failed.sources.at(-1).error, /Ubuntu: node: not found/);
  for (const [i, [how, error]] of [["late", /timed out/], ["broken", /긴 설명/]].entries()) {
    running = how;
    const unknown = await run({ now: NOW + 190_000 + i * 60_000 });
    assert.match(unknown.sources.at(-1).error, error);
    assert.equal(one(unknown, "codex:run").state, "running", "that it sleeps is not known");
  }
  for (const [i, off] of ["실행 중인 배포가 없습니다.\r\n", "none", null].entries()) {
    running = off;
    const asleep = await run({ now: NOW + 310_000 + i * 60_000 });
    assert.equal(asleep.sources.at(-1).ok, true);
    assert.deepEqual([one(asleep, "codex:run").reason, one(asleep, "codex:packed").state, one(asleep, "codex:follow").state], ["asleep", "needs", "done"]);
  }
  // The same task on Windows is the one to show, and work of long ago goes.
  codexHome(home);
  const both = await run({ now: NOW + 490_000 });
  assert.equal(both.items.filter((item) => item.id === "codex:run").length, 1);
  assert.equal(one(both, "codex:run").wsl, undefined);
  assert.ok(!(await run({ now: NOW + 40 * 24 * 60 * 60_000 })).items.some((item) => item.wsl));
  const none = tempDir();
  assert.equal((await take({ homedir: none, listAgents: async () => [], wsl: async () => { throw Object.assign(new Error("no WSL"), { code: 1 }); } })).sources.length, 3);
  assert.deepEqual(fs.readdirSync(none), [], "nothing to keep");
});

test("the period of the list does not cut the line from a running agent to its task", async () => {
  const dir = tempDir();
  codexHome(dir);
  mixdogHome(dir, 22);
  for (const days of [1, 3]) {
    const result = await take({ homedir: dir, days, listAgents: async () => [] });
    for (const id of ["codex:top", "mixdog:top", "codex:ancient", "mixdog:ancient"]) {
      const item = result.items.find((one) => one.id === id);
      assert.deepEqual([item?.state, item?.children], ["running", 1], `${id} over ${days} days`);
      if (item.tool === "codex") assert.equal(item.lastAt, NOW - 60_000, "the time of the agent's work");
    }
    assert.ok(!result.items.some((item) => item.id.endsWith(":old")));
  }
});

test("a pull request that a command line only looked up is not the session's", async () => {
  const dir = tempDir();
  mixdogHome(dir, 22);
  const log = path.join(dir, ".mixdog", "data", "sessions", "lead", "log.000000");
  const START = NOW - 60 * 60_000;
  const run = async (command, output, askGitHub) => {
    const line = (inline) => `0001 0002 0000abcd 0000abcd ${JSON.stringify({ body: { inline } })}\n`;
    fs.mkdirSync(path.dirname(log), { recursive: true });
    fs.writeFileSync(log, line({ createdAt: START, toolCalls: [{ id: "a", name: "shell", arguments: { command } }] })
      + line({ toolCallId: "a", content: output, toolTiming: { resultCompletedAt: START + 30_000 } }));
    const result = await take({ homedir: dir, prs: true, listAgents: async () => [], askGitHub });
    const { prs } = result.items.find((item) => item.id === "mixdog:lead");
    for (const pull of prs) assert.ok(!("made" in pull) && !("createdAt" in pull) && !("createdAs" in pull));
    return prs.map((pull) => (pull.unsure ? `${pull.number}?` : pull.likely ? `~${pull.number}` : pull.number));
  };
  // 11 was created by the command, 12 a day before it, 13 half a minute before it and 14 during it, by other tasks.
  const created = { 11: START + 10_000, 12: START - 24 * 60 * 60_000, 13: START - 30_000, 14: START + 20_000, 15: START + 20_000 };
  const titles = { 11: "장바구니 (1/2): 합계 고침", 12: "a", 13: "결제 화면", 14: "로그인", 15: "합계 고침" };
  const answers = (input) => Object.fromEntries([...JSON.parse(input).query.matchAll(/(p\d+): [^{]*{\s*pullRequest\(number: (\d+)\)/g)]
    .map(([, key, number]) => [key, { pullRequest: { state: "OPEN", title: titles[number], createdAt: new Date(created[number]).toISOString() } }]));
  const github = async (input) => ({ data: answers(input) });
  const partly = (...failed) => async (input) => {
    const data = answers(input);
    const lost = Object.keys(data).filter((key) => failed.some((number) => data[key].pullRequest.title === titles[number]));
    for (const key of lost) data[key] = null;
    return { data, errors: lost.map((key) => ({ path: [key], message: "Something went wrong" })) };
  };
  const down = async () => { throw new Error("offline"); };
  const create = `gh pr create --title "${titles[11]}" --body "x"`;
  const both = `${create}; gh pr view 12 --json url --jq .url`;
  assert.deepEqual(await run(both, `${url(11)}\n${url(12)}`, github), ["~11"]);
  assert.deepEqual(await run(both, `${url(11)}\n${url(13)}\n${url(14)}`, github), ["~11"], "others created at that moment");
  assert.deepEqual(await run(both, `[exit code: 0]\npull request create failed\n${url(12)}`, github), []);
  assert.deepEqual(await run(`${create}; cat prs.txt`, `${url(11)}\n${url(12)}`, github), ["~11"]);
  assert.deepEqual(await run(both, `${url(11)}\n${url(12)}`, down), ["12?", "11?"], "GitHub cannot say which one was created");
  assert.deepEqual(await run(both, `${url(11)}\n${url(12)}`, partly(11)), ["11?"]);
  assert.deepEqual(await run(both, `${url(11)}\n${url(12)}`, partly(12)), ["12?", "~11"]);
  // No reading of the command tells these apart, so neither is certain.
  assert.deepEqual(await run(`foreach ($r in 'me/shop', 'me/beta') { ${create} -R $r }`, `${url(11)}\n${url(11, "beta")}`, github), ["~11", "~11"], "one title in two repositories");
  assert.deepEqual(await run(`gh pr view 11 || ${create}`, url(11), github), ["~11"]);
  assert.deepEqual(await run(`${create}; cat prs.txt`, `${url(11)}\n${url(12)}`, down), ["12?", "11?"]);
  // Another task created 15, whose title is a part of that of 11, at the same time.
  assert.deepEqual(await run(`${create}; gh pr view 15`, `${url(11)}\n${url(15)}`, github), ["~11"]);
  for (const ask of [github, down]) {
    assert.deepEqual(await run("gh pr list --search 'pr create' --json url --jq .[].url", `${url(11)}\n${url(12)}`, ask), [], "it only looks");
    assert.deepEqual(await run(`echo "${create.replaceAll('"', "'")}"; gh pr view 11`, url(11), ask), []);
  }
  for (const ask of [github, down]) assert.deepEqual(await run("gh pr create --fill", url(11), ask), [11], "nothing else ran");
  assert.deepEqual(await run("gh pr create --fill", `${url(11)}\n${url(12)}`, github), ["11?"], "one creation prints one");
});

test("opened", () => {
  const made = [{ from: NOW, to: NOW + 1000, titles: [null, "Fix `a` in  b"], single: false }];
  const createdAs = "Fix `a` in b";
  assert.equal(opened({}), "yes", "the app says so itself");
  assert.equal(opened({ made, createdAt: NOW + 500, createdAs }), "likely");
  for (const other of ["Other", "", "Fix"]) assert.equal(opened({ made: [{ ...made[0], titles: ["Fix `a` in b"] }], createdAt: NOW, createdAs: other }), "no", other);
  assert.equal(opened({ made }), "no", "GitHub does not know it");
  assert.equal(opened({ made, unread: true }), "unsure", "GitHub has yet to say");
  for (const title of [null, "$title"]) assert.equal(opened({ made: [{ ...made[0], titles: [title] }], createdAt: NOW, createdAs }), "unsure", "nothing to compare its title with");
  assert.equal(opened({ made, createdAt: NOW - 3 * 60_000, createdAs }), "no");
  assert.equal(opened({ made: [...made, { ...made[0], from: NOW - 200_000, to: NOW - 170_000 }], createdAt: NOW - 180_000, createdAs }), "likely", "any of its commands");
  assert.equal(opened({ made: [...made, { from: null, to: null, titles: [null], single: true }] }), "yes", "a log without times");
});

test("Claude sessions that are not open come from the desktop app's list", async () => {
  const dir = tempDir();
  const local = path.join(dir, "Local");
  const base = path.join(local, "Claude-Data", "claude_x", "claude-code-sessions", "a", "b");
  const add = (id, extra, reply = "끝났습니다.") => {
    jsonl(path.join(dir, ".claude", "projects", "p", `${id}.jsonl`), [say("assistant", reply, 5, { uuid: `${id}-r` })]);
    fs.mkdirSync(base, { recursive: true });
    fs.writeFileSync(path.join(base, `local_${id}.json`), JSON.stringify({ sessionId: `local_${id}`, cliSessionId: id, title: `제목 ${id}`, cwd: "C:\\work\\Skills",
      lastActivityAt: NOW - 60_000, lastFocusedAt: NOW, isArchived: false, bridgeSessionIds: ["session_01Old", "session_01New"], ...extra }));
  };
  add("open", { postTurnSummary: { summarizes_uuid: "open-r", status_category: "blocked", needs_action: "승인", asks_user: true } });
  add("closed", {}, "진행할까요?");
  add("wordless", { postTurnSummary: { summarizes_uuid: "wordless-r", status_category: "blocked", asks_user: true } });
  add("filed", { isArchived: true });
  add("old", { lastActivityAt: NOW - 30 * 24 * 60 * 60_000 });
  fs.writeFileSync(path.join(base, "local_cut.json"), '{"cliSessionId":');
  const run = (env) => take({ homedir: dir, env, listAgents: async () => [{ sessionId: "open", name: "열림", status: "idle", startedAt: NOW }] });
  const result = await run({ LOCALAPPDATA: local });
  assert.deepEqual(states(result, "claude"), { open: "needs", closed: "needs", wordless: "needs" });
  const closed = result.items.find((item) => item.id === "claude:closed");
  assert.deepEqual([closed.title, closed.folder, closed.url, closed.app],
    ["제목 closed", "Skills", "https://claude.ai/code/session_01New", "claude://claude.ai/epitaxy/local_closed"]);
  add("child", { spawnedFrom: { sessionId: "local_filed" } });
  add("grandchild", { spawnedFrom: { sessionId: "local_child" } });
  add("filed", { isArchived: true, spawnedFrom: { sessionId: "local_closed" } });
  add("loop", { spawnedFrom: { sessionId: "local_loop" } });
  for (const [id, text] of [["job1", "링크를 고쳐줘"], ["job2", "PR을 보여줘"]]) {
    add(id, { title: "Local session (from a project)", remoteControlSpawn: {}, prs: [{ url: url(1), own: true }], postTurnSummary: { summarizes_uuid: `${id}-r`, status_category: "blocked" } });
    jsonl(path.join(dir, ".claude", "projects", "p", `${id}.jsonl`), [say("user", `<message trigger="true">${text}</message>`, 9), say("assistant", "끝났습니다.", 5, { uuid: `${id}-r` })]);
  }
  add("archived", { title: "따로 붙인 제목", remoteControlSpawn: {}, isArchived: true });
  for (const [id, title] of [["alone", "Local session (from a project)"], ["named", "따로 붙인 제목"]]) {
    add(id, { title, remoteControlSpawn: {} });
    jsonl(path.join(dir, ".claude", "projects", "p", `${id}.jsonl`), [say("user", '<message trigger="true">하나뿐인 일</message>', 9), say("assistant", "끝났습니다.", 5)]);
  }
  // What it waits for was started 300 KB before the end of its transcript.
  add("open", { postTurnSummary: { summarizes_uuid: "open-r", status_category: "blocked", needs_action: "승인" } });
  jsonl(path.join(dir, ".claude", "projects", "p", "open.jsonl"), [{ type: "user", timestamp: new Date(NOW).toISOString(), toolUseResult: { backgroundTaskId: "b1" }, message: { content: [] } },
    { type: "system", content: "x".repeat(300_000) }, say("assistant", "기다립니다.", 5, { uuid: "open-r" })]);
  // So was what it asked, and only a notice has made it go on.
  add("asked", {});
  jsonl(path.join(dir, ".claude", "projects", "p", "asked.jsonl"), [say("assistant", "병합할까요?", 9), say("user", "끝", 8, { origin: { kind: "task-notification" } }),
    { type: "system", content: "x".repeat(300_000) }, say("assistant", "빌드가 끝났습니다.", 5)]);
  const more = await run({ LOCALAPPDATA: local });
  const one = (id) => more.items.find((item) => item.id === `claude:${id}`);
  assert.deepEqual(["child", "grandchild", "loop", "closed"].map((id) => one(id).parent), ["claude:closed", "claude:child", undefined, undefined], "past one that is archived");
  assert.deepEqual(["job1", "job2"].map((id) => [one(id).title, one(id).spawned, one(id).repos, one(id).state]),
    [["링크를 고쳐줘", true, ["shop"], "done"], ["PR을 보여줘", true, ["shop"], "done"]], "the project chat has its result");
  assert.deepEqual([one("alone").title, one("named").title], ["하나뿐인 일", "따로 붙인 제목"]);
  assert.deepEqual([one("asked").reason, one("asked").ask], ["earlier", "병합할까요?"]);
  assert.deepEqual([one("open").state, one("open").reason], ["running", "background"]);
  add("open", {});
  const without = await run({ LOCALAPPDATA: dir });
  assert.deepEqual(states(without, "claude"), { open: "done" });
  assert.match(without.sources[0].warning, /not found/);
});

test("with prs each task has its pull requests, also when GitHub cannot be asked", async () => {
  const dir = tempDir();
  codexHome(dir);
  const local = path.join(dir, "Local");
  const base = path.join(local, "Claude-Data", "claude_x", "claude-code-sessions", "a", "b");
  fs.mkdirSync(base, { recursive: true });
  fs.writeFileSync(path.join(base, "local_s.json"), JSON.stringify({ sessionId: "local_s", cliSessionId: "s", lastActivityAt: NOW,
    prs: [{ url: url(4), own: true, state: "MERGED" }, { url: url(5), state: "OPEN" }, { url: url(6), own: true, state: "OPEN" }] }));
  const options = { homedir: dir, env: { LOCALAPPDATA: local }, listAgents: async () => [] };
  const prs = (result, id) => result.items.find((item) => item.id === id).prs?.map((pull) => [pull.number, pull.state]);
  const result = await take({ ...options, prs: true, askGitHub: async () => { throw new Error("gh is not on PATH"); } });
  assert.equal(result.prError, "gh is not on PATH");
  assert.equal(result.openPullsError, "gh is not on PATH");
  assert.deepEqual(prs(result, "claude:s"), [[6, "open"], [4, "merged"]]);
  assert.deepEqual(prs(result, "codex:run"), [[2, null], [1, null]]);
  assert.deepEqual(prs(result, "codex:parent"), []);
  // GitHub answers for the list of the open ones alone: 2, whose state the app does not know, is in it.
  const listing = (alone) => async (input) => {
    if (!input.includes("viewer")) return alone(input);
    return { data: { viewer: { pullRequests: { nodes: [{ url: url(2), number: 2, title: "b", isDraft: false, mergeable: "MERGEABLE", updatedAt: new Date(NOW).toISOString(),
      repository: { name: "shop", owner: { login: "me" } }, commits: { nodes: [{ commit: { statusCheckRollup: { state: "FAILURE" } } }] } }] } } } };
  };
  const listed = await take({ ...options, prs: true, askGitHub: listing(async () => { throw new Error("Something went wrong"); }) });
  assert.deepEqual(prs(listed, "codex:run"), [[2, "open"], [1, null]]);
  const [two, one] = listed.items.find((item) => item.id === "codex:run").prs;
  assert.deepEqual([two.checks, two.unread, one.unread], ["fail", undefined, true]);
  // It answers for 2 by itself but for its checks, which the list has.
  const partly = await take({ ...options, prs: true, askGitHub: listing(async (input) => {
    const [, key] = /(p\d+): [^{]*{\s*pullRequest\(number: 2\)/.exec(JSON.parse(input).query);
    return { data: { [key]: { pullRequest: { state: "OPEN", title: "b", mergeable: "CONFLICTING", commits: null } } }, errors: [{ path: [key, "pullRequest", "commits"], message: "timeout" }] };
  }) });
  const pull = partly.items.find((item) => item.id === "codex:run").prs.find((one) => one.number === 2);
  assert.deepEqual([pull.checks, pull.conflict, pull.missing], ["fail", true, undefined]);
  const without = await take({ ...options, askGitHub: async () => assert.fail("GitHub is asked only with prs") });
  assert.equal(prs(without, "codex:run"), undefined);
});

test("a pull request goes to the task in whose tools it was first named", async () => {
  const dir = tempDir();
  codexHome(dir);
  mixdogHome(dir, 22);
  const projects = path.join(dir, ".claude", "projects", "p");
  const result = (text, minutes) => ({ type: "user", timestamp: ago(minutes), message: { content: [{ type: "tool_result", content: text }] } });
  const output = (text, minutes) => ({ type: "response_item", timestamp: ago(minutes), payload: { type: "custom_tool_call_output", output: text } });
  const created = 30; // Minutes ago.
  jsonl(path.join(projects, "maker.jsonl"), [say("user", "PR을 열어 줘", 40), say("assistant", `곧 ${url(21)}이 생깁니다.`, 31), { ...result(`done ${url(21)}\n`, created - 0.5), sessionId: "maker" }, { ...result(url(210), created - 0.4), sessionId: "maker" }]);
  jsonl(path.join(projects, "watcher.jsonl"), [say("user", "봐 줘", 40), result(`${url(21)}\n${url(22)}`, created - 1.5), result(url(23), created - 20)]);
  for (const name of ["afork", "zfork"]) fs.writeFileSync(path.join(projects, `${name}.jsonl`), fs.readFileSync(path.join(projects, "maker.jsonl"))); // Read before it and after it.
  jsonl(path.join(projects, "maker", "subagents", "agent-a.jsonl"), [say("user", "해 줘", 40), result(url(24), created - 0.1)]);
  jsonl(path.join(projects, "later.jsonl"), [say("user", "해 줘", 5), result(url(21), 4)]);
  jsonl(path.join(dir, ".codex", "rollout-deep.jsonl"), [event("task_started", 40), output(url(22).replace("me/shop", "Me/Shop"), created - 0.2)]);
  const log = path.join(dir, ".mixdog", "data", "sessions", "grandchild", "log.000000");
  fs.mkdirSync(path.dirname(log), { recursive: true });
  fs.writeFileSync(log, `#group\n0001 0002 ${JSON.stringify({ k: "item", role: "tool", body: { inline: { content: url(25), toolTiming: { resultCompletedAt: NOW - created * 60_000 + 9000 } } } })}\n`);
  let looks = 0, isUp = true;
  const node = (number, minutes = created) => ({ url: url(number), number, title: `t${number}`, createdAt: ago(minutes), updatedAt: ago(minutes), repository: { name: "shop", owner: { login: "me" } } });
  const askGitHub = async (input) => {
    if (!isUp || !input.includes("viewer")) throw new Error("offline");
    looks++;
    return { data: { viewer: { pullRequests: { nodes: [21, 22, 23, 24, 210].map((number) => node(number)) }, ended: { nodes: [{ ...node(25), state: "MERGED", mergedAt: ago(9) }] } } } };
  };
  const listAgents = async () => ["afork", "maker", "watcher", "later", "zfork"].map((sessionId) => ({ sessionId, status: "idle", startedAt: NOW }));
  const run = async (more) => {
    const read = await take({ homedir: dir, prs: true, listAgents, askGitHub, ...more });
    const found = read.items.flatMap((item) => item.prs.filter((pull) => pull.likely).map((pull) => [pull.number, item.id, pull.state, pull.unread]));
    return { read, found: found.sort((a, b) => a[0] - b[0]) };
  };
  const { read, found } = await run();
  assert.deepEqual(found, [[21, "claude:maker", "open", undefined], [22, "codex:top", "open", undefined], [24, "claude:maker", "open", undefined], [25, "mixdog:lead", "merged", undefined], [210, "claude:maker", "open", undefined]]);
  for (const pull of read.items.flatMap((item) => item.prs)) assert.ok(!("createdAt" in pull) && !("updatedAt" in pull));
  assert.ok(read.openPulls.every((pull) => !("createdAt" in pull)));

  // Each is looked for once: the logs may go.
  for (const name of ["afork", "maker", "watcher", "zfork"]) fs.rmSync(path.join(projects, `${name}.jsonl`));
  assert.deepEqual((await run()).found, found);
  isUp = false;
  assert.deepEqual((await run()).found, found.map(([number, id, state]) => [number, id, state, state === "open" || undefined]), "what is known stays when GitHub does not answer");
  const cache = path.join(dir, ".ai-dashboard", "makers.json");
  fs.writeFileSync(cache, fs.readFileSync(cache, "utf8").replace('"state":"merged"', '"state":"closed"'));
  assert.deepEqual((await run()).found.find(([number]) => number === 25), [25, "mixdog:lead", "closed", true], "it may have been opened again");
  const kept = JSON.parse(fs.readFileSync(path.join(dir, ".ai-dashboard", "makers.json"), "utf8"));
  assert.deepEqual([kept[url(23)].maker, kept[url(23)].seen], [undefined, ["here"]]);
  assert.equal(looks, 2);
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

test("a session only the terminal knows keeps its web link however long it gets", async () => {
  const dir = tempDir();
  const link = { type: "bridge-session", bridgeSessionId: "session_01Ab" };
  const filler = (bytes) => Array.from({ length: Math.ceil(bytes / 1000) }, () => ({ type: "progress", pad: "가".repeat(330) }));
  const sizes = { short: 0, long: 400_000, huge: 3_000_000 };
  for (const [id, bytes] of Object.entries(sizes)) {
    jsonl(path.join(dir, ".claude", "projects", "p", `${id}.jsonl`), [link, ...filler(bytes), say("assistant", '"bridge-session" 기록을 찾았습니다.')]);
  }
  const result = await take({ homedir: dir, listAgents: async () => Object.keys(sizes).map((id) => ({ sessionId: id, status: "idle" })) });
  const claude = result.items.filter((item) => item.tool === "claude");
  assert.equal(claude.length, 3);
  for (const item of claude) assert.equal(item.url, "https://claude.ai/code/session_01Ab", item.id);
});

test("GitHub.com is asked even when gh is set to another host", { skip: process.platform === "win32" && "the stand-in for gh is a shell script" }, () => {
  const dir = tempDir();
  codexHome(dir);
  fs.writeFileSync(path.join(dir, "gh"), `#!/bin/sh\necho "$@" > "${dir}/args"\ncat > /dev/null\necho '{"data":{"p0":null,"p1":null},"errors":[{"path":["p0"],"type":"NOT_FOUND"},{"path":["p1"],"type":"NOT_FOUND"}]}'\n`, { mode: 0o755 });
  const env = { PATH: `${dir}:/usr/bin:/bin`, HOME: dir, CODEX_HOME: path.join(dir, ".codex"), GH_HOST: "ghe.example.com" };
  const done = spawnSync(process.execPath, [fileURLToPath(new URL("../collect.mjs", import.meta.url)), "--prs", "--days", "3650"], { encoding: "utf8", env });
  assert.equal(JSON.parse(done.stdout).prError, undefined);
  assert.match(fs.readFileSync(path.join(dir, "args"), "utf8"), /--hostname github\.com/);
});

test("readDb has the newest records and leaves no file behind, whatever state the app left the database in", async () => {
  const dir = path.join(tempDir(), "작업 #1 %20");
  fs.mkdirSync(dir);
  const file = path.join(dir, "a.sqlite");
  const count = (db) => db.prepare("SELECT count(*) AS n FROM t").get().n;
  // The -shm file is SQLite's shared lock table, which every reader of an open database marks.
  const files = (at) => fs.readdirSync(at).sort().map((name) => [name, name.endsWith("-shm") ? "" : fs.readFileSync(path.join(at, name)).toString("base64")]);
  const same = async (target, expected, state) => {
    const before = files(path.dirname(target));
    assert.equal(await readDb(target, count), expected, state);
    assert.deepEqual(files(path.dirname(target)), before, state);
  };
  const app = new DatabaseSync(file);
  app.exec("PRAGMA journal_mode = WAL; CREATE TABLE t (x); INSERT INTO t VALUES (1)");
  app.exec("PRAGMA wal_checkpoint(TRUNCATE); INSERT INTO t VALUES (2)");
  await same(file, 2, "open, with a record only in the -wal file");
  const crashed = path.join(tempDir(), "a.sqlite");
  for (const end of ["", "-wal"]) fs.copyFileSync(file + end, crashed + end);
  await same(crashed, 2, "not closed properly");
  app.close();
  assert.deepEqual(fs.readdirSync(dir), ["a.sqlite"]);
  await same(file, 2, "closed");
  fs.writeFileSync(`${file}-wal`, "");
  await same(file, 2, "closed, with an empty -wal file left");
  fs.rmSync(`${file}-wal`);

  let reads = 0;
  const late = await readDb(file, (db) => {
    const seen = count(db);
    if (++reads === 1) {
      const writer = new DatabaseSync(file);
      writer.exec("INSERT INTO t VALUES (3)");
      writer.close();
    }
    return seen;
  });
  assert.deepEqual([late, reads], [3, 2], "the app wrote while the file was read alone");
  await assert.rejects(readDb(file, () => { throw new Error("no such table"); }), /no such table/);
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
  // PATH is empty, so this cannot reach the real `claude` or WSL; the homes do not exist.
  const env = { ...process.env, HOME: dir, USERPROFILE: dir, PATH: "", Path: "", CLAUDE_CONFIG_DIR: dir, CODEX_HOME: dir, MIXDOG_DATA_DIR: dir };
  const done = spawnSync(process.execPath, [script, "--days", "2"], { encoding: "utf8", env });
  assert.equal(done.status, 0, done.stderr);
  assert.match(done.stdout, /^[\x20-\x7e]+\n$/);
  assert.equal(JSON.parse(done.stdout).days, 2);
  assert.equal(spawnSync(process.execPath, [script, "--days", "x"], { env }).status, 2);
});
