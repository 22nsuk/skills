import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";

const page = fs.readFileSync(new URL("../page/index.html", import.meta.url), "utf8").replaceAll("\r\n", "\n");
/** A function of the page that needs nothing else from it. */
const fromPage = (name) => new Function(`${page.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, "m"))[0]}; return ${name};`)();

test("a pull request that GitHub did not answer for keeps its last state, and the others get their new one", () => {
  const mergePulls = fromPage("mergePulls");
  const pull = (number, state = null, more = {}) => ({ url: `https://github.com/me/shop/pull/${number}`, number, state, ...more });
  const unread = (number, state, more) => pull(number, state, { unread: true, ...more });
  const merge = (now, before, sources = [{ id: "codex", ok: true }]) => mergePulls({ sources, items: [{ id: "codex:a", prs: now }] }, { "codex:a": before })["codex:a"];
  const states = (now, before) => merge(now, before).map((one) => [one.number, one.state, Boolean(one.unread)]);
  const known = pull(11, "open", { title: "a", checks: "pass" });
  const outage = [unread(12), unread(11)];
  assert.deepEqual(merge(outage, [known]), [unread(12), { ...known, unread: true }], "a new link stays");
  assert.deepEqual(merge(outage, merge(outage, [known])), merge(outage, [known]), "a long outage");
  assert.deepEqual(states([pull(11, "open"), unread(51)], [pull(11, "draft"), pull(51, "open")]), [[11, "open", false], [51, "open", true]], "one of them failed");
  assert.deepEqual(merge([known], [unread(11, "draft")]), [known], "answered again");
  assert.deepEqual(states([unread(10, null, { unsure: true }), unread(13, null, { unsure: true })], [pull(10, "merged")]), [[10, "merged", true]], "one that only GitHub could confirm");
  assert.deepEqual(states([unread(11, "merged")], [known]), [[11, "merged", true]], "the app knows that it has ended");
  assert.deepEqual(states([unread(11, "open")], [pull(11, "draft")]), [[11, "draft", true]]);
  assert.deepEqual(states([unread(11, "open")], [pull(11, "merged")]), [[11, "merged", true]], "the app's record is older");
  assert.deepEqual(states([unread(11, "open")], [unread(11)]), [[11, "open", true]]);
  assert.deepEqual(states([], [known]), [], "the app no longer has it");
  assert.deepEqual(mergePulls({ sources: [{ id: "codex", ok: false }], items: [] }, { "codex:a": [known], "claude:b": [known] }), { "codex:a": [known] });
});
