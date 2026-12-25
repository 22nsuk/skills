import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";

const page = fs.readFileSync(new URL("../page/index.html", import.meta.url), "utf8").replaceAll("\r\n", "\n");
/** A function of the page that needs nothing else from it. */
const fromPage = (name) => new Function(`${page.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, "m"))[0]}; return ${name};`)();

test("while GitHub cannot be asked, new pull requests are shown and the known ones keep their state", () => {
  const keepStates = fromPage("keepStates");
  const pull = (number, state = null, more = {}) => ({ url: `https://github.com/me/shop/pull/${number}`, number, state, ...more });
  const states = (now, before) => keepStates(now, before).map((one) => [one.number, one.state]);
  const known = pull(11, "open", { title: "a", checks: "pass" });
  assert.deepEqual(keepStates([pull(12), pull(11)], [known]), [pull(12), known]);
  assert.deepEqual(keepStates([pull(12), pull(11)], keepStates([pull(12), pull(11)], [known])), [pull(12), known], "a long outage");
  assert.deepEqual(states([pull(11)], [known, pull(10, "merged")]), [[11, "open"], [10, "merged"]], "one that only GitHub could confirm");
  assert.deepEqual(states([pull(11, "merged")], [known]), [[11, "merged"]], "the app knows that it has ended");
  assert.deepEqual(states([pull(11, "open")], [pull(11, "draft")]), [[11, "draft"]]);
  assert.deepEqual(states([pull(11, "open")], [pull(11, "merged")]), [[11, "merged"]], "the app's record is older");
  assert.deepEqual(states([pull(11, "open")], [pull(11)]), [[11, "open"]]);
  assert.deepEqual(states([], []), []);
});
