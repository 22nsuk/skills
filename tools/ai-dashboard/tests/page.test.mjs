import assert from "node:assert/strict";
import { test } from "node:test";
import { fromPage, page } from "./from-page.mjs";

test("a pull request that GitHub did not answer for keeps its last state, and the others get their new one", () => {
  const mergePulls = fromPage("asUnread", "fillIn", "mergePulls");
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
  assert.deepEqual(merge([pull(14, "open", { unsure: true })], [pull(14, "open", { likely: true })]), [pull(14, "open", { likely: true })], "that it is open does not say whose it is");
  assert.deepEqual(states([unread(11, "merged")], [known]), [[11, "merged", true]], "the app knows that it has ended");
  assert.deepEqual(states([unread(11, "open")], [pull(11, "draft")]), [[11, "draft", true]]);
  assert.deepEqual(states([unread(11, "open")], [pull(11, "merged")]), [[11, "merged", true]], "the app's record is older");
  assert.deepEqual(states([unread(11, "open")], [unread(11)]), [[11, "open", true]]);
  assert.deepEqual(states([], [known]), [], "the app no longer has it");
  assert.deepEqual(mergePulls({ sources: [{ id: "codex", ok: false }], items: [] }, { "codex:a": [known], "claude:b": [known] }), { "codex:a": [{ ...known, unread: true, unlisted: true }] }, "the app could not be read");
});

test("what GitHub did not say of a pull request keeps its last value and is marked", () => {
  const mergePulls = fromPage("asUnread", "fillIn", "mergePulls");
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

const judge = fromPage("RULES", "judge");

test("the strongest fact of a task decides where it goes", () => {
  const order = ["waiting", "busy", "question", "background", "stuck", "left", "child", "aside", "pull", "unread", "stopped"];
  const all = Object.fromEntries(order.toReversed().map((fact) => [fact, { reason: fact }]));
  for (const fact of order) {
    assert.deepEqual([judge({ facts: all }).rule, judge({ facts: all }).reason], [fact, fact]);
    delete all[fact];
  }
  assert.equal(judge({ facts: {} }).state, "done");
  assert.equal(judge({ ask: "old?", reason: "old", facts: { busy: {} } }).ask, undefined);
});

test("a pull request that only likely belongs to a task may add it to the list but not take its question off", () => {
  const body = page.match(/^function settle\([\s\S]*?^}/m)[0];
  const settle = (state, ...pulls) => new Function("pullsOf", "isOpen", "pulls", "judge", `${body}; return settle;`)(
    () => pulls.filter((pull) => !pull.unsure), (pull) => pull.state === "open", { a: pulls }, judge)({ id: "a", lastAt: state === "late" ? 3 : 1, facts: { earlier: { aside: { reason: "earlier", ask: "?", at: 1 } }, late: { question: { ask: "?", at: 1 } }, needs: { question: { ask: "?" } }, waits: { waiting: {} }, done: {}, stuck: { stuck: { reason: "failed" } } }[state] });
  const open = { state: "open" }, ended = { state: "merged", endedAt: 2 }, likely = true;
  assert.equal(settle("done", open).reason, "pull");
  assert.equal(settle("done", { ...open, likely }).reason, "likely");
  assert.equal(settle("done", { ...open, likely }, open).reason, "pull");
  assert.equal(settle("done", ended).state, "done");
  assert.equal(settle("late", ended).reason, "settled", "an agent of it went on after that");
  assert.deepEqual([settle("earlier", ended).state, settle("earlier", { ...ended, endedAt: 0.5 }).reason, settle("earlier", open).reason], ["done", "earlier", "earlier"]);
  assert.equal(settle("waits", ended).state, "needs", "the app says so");
  assert.deepEqual([settle("stuck", open).reason, settle("stuck", open).facts.pull], ["failed", { reason: "pull" }], "both are known");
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
  const families = fromPage("RULES", "judge", "families");
  const FACTS = { needs: { question: {} }, running: { busy: {} }, done: {} };
  const item = (id, state, parent, { lastAt = 1, facts } = {}) => judge({ id, title: id, lastAt, ...(parent && { parent }), facts: facts ?? FACTS[state] });
  const rows = (items, isAway = () => false) => families(items, isAway).map((row) => [row.id, row.state, row.reason, row.under, row.kids?.map((kid) => kid.id)]);
  const plain = (id, state = "done") => [id, state, undefined, undefined, undefined];
  assert.deepEqual(rows([item("a", "done"), item("b", "done", "a"), item("c", "done", "b")]), [["a", "done", undefined, undefined, ["b", "c"]]]);
  assert.deepEqual(rows([item("a", "done"), item("b", "needs", "a"), item("c", "running", "b")]), [plain("a"), ["b", "needs", undefined, "a", undefined], ["c", "running", undefined, "a", undefined]]);
  assert.deepEqual(rows([item("b", "check", "gone", { facts: { stuck: { reason: "failed" } } })]), [["b", "check", "failed", undefined, undefined]], "the one above is not in the list");
  const failed = item("b", "check", "a", { facts: { stuck: { reason: "failed" } }, lastAt: 9 });
  assert.deepEqual(rows([item("a", "done"), failed]), [["a", "check", "child", undefined, ["b"]]]);
  assert.equal(families([item("a", "done"), failed], () => false)[0].lastAt, 9);
  assert.deepEqual(families([item("b", "done", { lastAt: 7 }), item("a", "done"), failed], () => false).map((row) => row.id), ["a", "b"], "by the latest of its sessions");
  assert.equal(rows([item("a", "running"), failed])[0][1], "running");
  assert.equal(rows([item("a", "done", null, { lastAt: 10 }), failed])[0][1], "done", "the one above went on after it");
  assert.equal(rows([item("a", "done", null, { lastAt: 10 }), { ...failed, facts: { ...failed.facts, pull: { reason: "pull" } } }])[0][1], "check", "its pull request is still open");
  assert.deepEqual(rows([item("a", "done"), failed], (one) => one.id === "b"), [["b", "check", "failed", "a", undefined], plain("a")], "it was put away");
  for (const fact of ["unread", "aside"]) {
    assert.equal(rows([item("a", "done"), item("b", "check", "a", { lastAt: 9, facts: { [fact]: {} } })])[0][1], "done", fact);
    assert.equal(rows([item("a", "done"), item("b", "check", "a", { facts: { [fact]: {}, pull: {} } })])[0][1], "check", fact);
  }
  assert.deepEqual(rows([item("a", "done", "b"), item("b", "done", "a")]), [plain("a"), plain("b")], "no task is lost in a circle");
});

test("a heading counts the rows it shows and names those behind a line", () => {
  const countOf = fromPage("countOf");
  assert.deepEqual([countOf(5, 4, "오래된 것"), countOf(0, 4, "오래된 것"), countOf(5, 0, "오래된 것"), countOf(5, false, "지난 질문")], ["5 + 오래된 것 4", "0 + 오래된 것 4", "5", "5"]);
});

test("each open pull request is either old or not, also at the very edge", () => {
  const byAge = fromPage("byAge");
  const [before, at, after] = [99, 100, 101].map((updatedAt) => ({ updatedAt }));
  assert.deepEqual(byAge([after, at, before], 100), { old: [before], rest: [after, at] });
  assert.deepEqual(byAge([], 100), { old: [], rest: [] });
});

test("all open pull requests are listed with the task each belongs to", () => {
  const openOf = new Function(`const pulls = {}; ${["isOpen", "pullsOf", "pullName"].map((name) => page.match(new RegExp(`^const ${name} = .*$`, "m"))[0]).join("\n")}
    ${page.match(/^function openOf\([\s\S]*?^}/m)[0]} return openOf;`)();
  const pull = (number, more) => ({ url: `https://github.com/me/shop/pull/${number}`, repo: "shop", number, title: "", state: "open", ...more });
  const open = [pull(1), pull(2, { title: "Fix login" }), pull(3)];
  const items = [
    { title: "확인", tool: "codex", prs: [{ ...pull(1), likely: true }] },
    { title: "장바구니", tool: "claude", parent: "x", prs: [{ ...pull(1), url: "https://github.com/Me/Shop/pull/1" }, { repo: "shop", number: 42 }] },
    { title: "모름", tool: "mixdog", prs: [{ ...pull(3), unsure: true }] }];
  const found = (more) => openOf(open, items, { tool: "", words: "", ...more }).map((one) => [one.number, ...one.owners.map(({ item, likely }) => item.title + (likely ? "?" : ""))]);
  assert.deepEqual(found(), [[1, "장바구니", "확인?"], [2], [3]], "also of a session under another one");
  assert.deepEqual(found({ words: "login" }), [[2]]);
  assert.deepEqual(found({ words: "shop #1" }), [[1, "장바구니", "확인?"]]);
  assert.deepEqual(found({ words: "장바" }), [[1, "장바구니", "확인?"]], "by the name of its task");
  assert.deepEqual(found({ words: "확인" }), [[1, "확인?", "장바구니"]], "the one looked for comes first");
  assert.deepEqual([found({ tool: "codex" }), found({ tool: "mixdog" })], [[[1, "확인?"]], []]);
});

test("open pull requests that GitHub left out of its answer stay as they were", () => {
  const mergeMine = fromPage("fillIn", "mergeMine");
  const pull = (number, more) => ({ url: `https://github.com/me/shop/pull/${number}`, number, state: "open", ...more });
  const before = [pull(1, { checks: "fail" }), pull(2, { checks: "pass" })];
  const part = [pull(1, { missing: ["checks"] })];
  assert.deepEqual(mergeMine({ openPulls: part, openPullsLost: 1 }, before), [{ ...part[0], checks: "fail" }, { ...before[1], unread: true }]);
  assert.deepEqual(mergeMine({ openPulls: part }, before), [{ ...part[0], checks: "fail" }], "the other is not open any more");
  assert.deepEqual(mergeMine({}, before), before.map((one) => ({ ...one, unread: true })));
});

test("when the collector fails, all pull requests are marked as not read again", async () => {
  const known = { url: "https://github.com/me/shop/pull/1", number: 1, state: "closed", endedAt: 2 };
  const names = ["pulls", "run", "collector", "kept", "data", "draw", "TOOLS", "PULLS_EVERY"];
  const body = `let mine = [], mineNote = "", pullsAt = 0, pullsBusy = false, pullsNote = ""; ${page.match(/^const asUnread = .*$/m)[0]} ${page.match(/^const fillIn = .*$/m)[0]} ${page.match(/^function mergeMine\([\s\S]*?^}/m)[0]}
    ${page.match(/^function mergePulls\([\s\S]*?^}/m)[0]} ${page.match(/^async function loadPulls\([\s\S]*?^}/m)[0]} return loadPulls().then(() => [pulls, pullsNote]);`;
  const load = (run) => new Function(...names, body)({ "codex:a": [known] }, run, async () => "", { days: 7 }, null, () => {}, {}, 1);
  const [pulls, note] = await load(async () => { throw new Error("timeout"); });
  assert.deepEqual(pulls, { "codex:a": [{ ...known, unread: true, unlisted: true }] });
  assert.match(note, /timeout/);
  const [read] = await load(async () => JSON.stringify({ sources: [{ id: "codex", ok: true }], items: [{ id: "codex:a", prs: [known] }] }));
  assert.deepEqual(JSON.parse(JSON.stringify(read)), { "codex:a": [known] });
});
