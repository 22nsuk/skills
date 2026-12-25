import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";

const page = fs.readFileSync(new URL("../page/index.html", import.meta.url), "utf8").replaceAll("\r\n", "\n");
/** The last of some functions of the page, which need nothing else from it. */
const fromPage = (...names) => new Function(`${names.map((name) =>
  page.match(new RegExp(`^(function ${name}\\([\\s\\S]*?^}|const ${name} = [\\s\\S]*?;$)`, "m"))[0]).join("\n")}; return ${names.at(-1)};`)();

test("a pull request that GitHub did not answer for keeps its last state, and the others get their new one", () => {
  const mergePulls = fromPage("asUnread", "mergePulls");
  const pull = (number, state = null, more = {}) => ({ url: `https://github.com/me/shop/pull/${number}`, number, state, ...more });
  const unread = (number, state, more) => pull(number, state, { unread: true, ...more });
  const merge = (now, before) => JSON.parse(JSON.stringify(
    mergePulls({ sources: [{ id: "codex", ok: true }], items: [{ id: "codex:a", prs: now }] }, { "codex:a": before })["codex:a"]));
  const states = (now, before) => merge(now, before).filter((one) => !one.unsure).map((one) => [one.number, one.state, Boolean(one.unread)]);
  const known = pull(11, "open", { title: "a", checks: "pass" });
  const outage = [unread(12), unread(11)];
  assert.deepEqual(merge(outage, [known]), [unread(12), { ...known, unread: true }], "a new link stays");
  assert.deepEqual(merge(outage, merge(outage, [known])), merge(outage, [known]), "a long outage");
  assert.deepEqual(states([pull(11, "open"), unread(51)], [pull(11, "draft"), pull(51, "open")]), [[11, "open", false], [51, "open", true]], "one of them failed");
  assert.deepEqual(merge([known], [unread(11, "draft")]), [known], "answered again");
  assert.deepEqual(states([unread(10, null, { unsure: true }), unread(13, null, { unsure: true })], [pull(10, "merged")]), [[10, "merged", true]], "one that only GitHub could confirm");
  assert.deepEqual(merge([unread(11)], [{ ...known, unlisted: true }]), [{ ...known, unread: true }], "the list was read again");
  const doubt = [unread(13, null, { unsure: true })];
  assert.deepEqual(merge(doubt, merge(doubt, [])), doubt, "it is kept, but as one that is not known, however often it is read");
  assert.deepEqual(states([pull(10, "merged", { unsure: true }), pull(13, "open", { unsure: true })], [pull(10, "open")]), [[10, "merged", false]], "another one was not answered for");
  assert.deepEqual(states([unread(11, "merged")], [known]), [[11, "merged", true]], "the app knows that it has ended");
  assert.deepEqual(states([unread(11, "open")], [pull(11, "draft")]), [[11, "draft", true]]);
  assert.deepEqual(states([unread(11, "open")], [pull(11, "merged")]), [[11, "merged", true]], "the app's record is older");
  assert.deepEqual(states([unread(11, "open")], [unread(11)]), [[11, "open", true]]);
  assert.deepEqual(states([], [known]), [], "the app no longer has it");
  assert.deepEqual(mergePulls({ sources: [{ id: "codex", ok: false }], items: [] }, { "codex:a": [known], "claude:b": [known] }), { "codex:a": [{ ...known, unread: true, unlisted: true }] }, "the app could not be read");
});

test("what GitHub did not say of a pull request keeps its last value and is marked", () => {
  const mergePulls = fromPage("asUnread", "mergePulls");
  const pullState = fromPage("pullState");
  const pullDoubt = fromPage("pullState", "pullDoubt");
  const url = "https://github.com/me/shop/pull/1";
  const shown = (now, before) => {
    const [pull] = mergePulls({ sources: [], items: [{ id: "codex:a", prs: [{ url, ...now }] }] }, { "codex:a": before ? [{ url, ...before }] : [] })["codex:a"];
    return pullState(pull) + pullDoubt(pull)[0];
  };
  const missing = ["checks"];
  assert.equal(shown({ state: "open", missing }, { state: "open", checks: "fail" }), "검사 실패 (이전)");
  assert.equal(shown({ state: "open", missing }, { state: "draft" }), "열림 (일부 미확인)");
  assert.equal(shown({ state: "open", missing }), "열림 (일부 미확인)");
  assert.equal(shown({ state: "open", missing, conflict: true }, { state: "open", checks: "fail" }), "충돌 (일부 미확인)");
  assert.equal(shown({ state: "open", checks: "pass", missing: ["conflict"] }, { state: "open", conflict: true }), "충돌 (이전)");
  assert.equal(shown({ state: "open" }, { state: "open", checks: "fail" }), "열림", "it has no checks any more");
  assert.equal(shown({ state: "merged" }, { state: "open", checks: "fail" }), "병합됨");
  assert.equal(shown({ state: null, unread: true }, { state: "open", checks: "fail" }), "검사 실패 (이전)");
  assert.equal(shown({ state: null, unread: true }), "");
});

test("a pull request that only likely belongs to a task may add it to the list but not take its question off", () => {
  const body = page.match(/^function settle\([\s\S]*?^}/m)[0];
  const settle = (state, ...pulls) => new Function("pullsOf", "isOpen", "pulls", `${body}; return settle;`)(
    () => pulls.filter((pull) => !pull.unsure), (pull) => pull.state === "open", { a: pulls })({ id: "a", state, lastAt: 1 });
  const open = { state: "open" }, ended = { state: "merged", endedAt: 2 }, likely = true;
  assert.equal(settle("done", open).reason, "pull");
  assert.equal(settle("done", { ...open, likely }).reason, "likely");
  assert.equal(settle("done", { ...open, likely }, open).reason, "pull");
  assert.equal(settle("done", ended).state, "done");
  assert.equal(settle("needs", ended).reason, "settled");
  assert.equal(settle("needs", { ...ended, likely }).state, "needs");
  assert.equal(settle("needs", ended, { ...ended, likely }).state, "needs");
  assert.equal(settle("needs", ended, { state: null, unread: true, unsure: true }).state, "needs", "it may be open");
  assert.equal(settle("done", ended, { ...open, unsure: true }).state, "done");
  const closed = { state: "closed", endedAt: 2 }, unread = true;
  assert.equal(settle("needs", ended, closed).reason, "settled");
  assert.equal(settle("needs", ended, { ...closed, unread }).state, "needs", "it may have been opened again");
  assert.equal(settle("needs", closed, { ...ended, unread }).reason, "settled", "a merge is final");
  assert.equal(settle("needs", { ...ended, unread, unlisted: true }).state, "needs", "there may be a new one");
});

test("a session started by another one is shown under it unless it needs the person", () => {
  const families = fromPage("isAside", "families");
  const item = (id, state, parent, more) => ({ id, state, title: id, lastAt: 1, ...(parent && { parent }), ...more });
  const hasOpen = (one) => Boolean(one.open);
  const rows = (items, isAway = () => false) => families(items, isAway, hasOpen).map((row) => [row.id, row.state, row.reason, row.under, row.kids?.map((kid) => kid.id)]);
  const plain = (id, state = "done") => [id, state, undefined, undefined, undefined];
  assert.deepEqual(rows([item("a", "done"), item("b", "done", "a"), item("c", "done", "b")]), [["a", "done", undefined, undefined, ["b", "c"]]]);
  assert.deepEqual(rows([item("a", "done"), item("b", "needs", "a"), item("c", "running", "b")]), [plain("a"), ["b", "needs", undefined, "a", undefined], ["c", "running", undefined, "a", undefined]]);
  assert.deepEqual(rows([item("b", "check", "gone", { reason: "failed" })]), [["b", "check", "failed", undefined, undefined]], "the one above is not in the list");
  const failed = item("b", "check", "a", { reason: "failed", lastAt: 9 });
  assert.deepEqual(rows([item("a", "done"), failed]), [["a", "check", "child", undefined, ["b"]]]);
  assert.equal(families([item("a", "done"), failed], () => false, hasOpen)[0].lastAt, 9);
  assert.equal(rows([item("a", "running"), failed])[0][1], "running");
  assert.equal(rows([item("a", "done", null, { lastAt: 10 }), failed])[0][1], "done", "the one above went on after it");
  assert.equal(rows([item("a", "done", null, { lastAt: 10 }), { ...failed, open: true }])[0][1], "check", "its pull request is still open");
  assert.equal(rows([item("a", "done"), failed], (one) => one.id === "b")[0][1], "done", "it was put away");
  for (const reason of ["unread", "tidy", "settled"]) {
    assert.equal(rows([item("a", "done"), item("b", "check", "a", { reason })])[0][1], "done", reason);
    assert.equal(rows([item("a", "done"), item("b", "check", "a", { reason, open: true })])[0][1], "check", reason);
  }
  assert.deepEqual(rows([item("a", "done", "b"), item("b", "done", "a")]), [plain("a"), plain("b")], "no task is lost in a circle");
});

test("open pull requests that no task shows are listed apart", () => {
  const looseOf = fromPage("looseOf");
  const pull = (number, title = "") => ({ url: `https://github.com/me/shop/pull/${number}`, repo: "shop", number, title });
  const open = [pull(1), pull(2, "Fix login")];
  const numbers = (shown, more) => looseOf(open, shown, { tool: "", words: "", ...more }).map((one) => one.number);
  assert.deepEqual(numbers([{ url: "https://github.com/Me/Shop/pull/1" }]), [2]);
  assert.deepEqual(numbers([{ repo: "shop", number: 42 }]), [1, 2], "one of the example has no address");
  assert.deepEqual(numbers([], { words: "login" }), [2]);
  assert.deepEqual(numbers([], { words: "shop #1" }), [1]);
  assert.deepEqual(numbers([], { tool: "codex" }), [], "they belong to no app");
});

test("when the collector fails, all pull requests are marked as not read again", async () => {
  const known = { url: "https://github.com/me/shop/pull/1", number: 1, state: "closed", endedAt: 2 };
  const names = ["pulls", "run", "collector", "kept", "data", "draw", "TOOLS", "PULLS_EVERY"];
  const body = `let mine = [], mineNote = "", pullsAt = 0, pullsBusy = false, pullsNote = ""; ${page.match(/^const asUnread = .*$/m)[0]}
    ${page.match(/^function mergePulls\([\s\S]*?^}/m)[0]} ${page.match(/^async function loadPulls\([\s\S]*?^}/m)[0]} return loadPulls().then(() => [pulls, pullsNote]);`;
  const load = (run) => new Function(...names, body)({ "codex:a": [known] }, run, async () => "", { days: 7 }, null, () => {}, {}, 1);
  const [pulls, note] = await load(async () => { throw new Error("timeout"); });
  assert.deepEqual(pulls, { "codex:a": [{ ...known, unread: true, unlisted: true }] });
  assert.match(note, /timeout/);
  const [read] = await load(async () => JSON.stringify({ sources: [{ id: "codex", ok: true }], items: [{ id: "codex:a", prs: [known] }] }));
  assert.deepEqual(JSON.parse(JSON.stringify(read)), { "codex:a": [known] });
});
