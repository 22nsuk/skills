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
// break a character. Needs Node 22.15 or 23.10 or newer: node:sqlite takes file: addresses and zlib reads zstd.
import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { zstdDecompressSync } from "node:zlib";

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
// Requests that may need no answer, in the plain forms that say so: tell me if you wish, to undo it, or if something
// comes up. After "if there is", one that names what to tell ("the name") wants an answer, and so does any with a comma
// or a second condition, which says what to answer in more than one case. Whatever is not surely one of these waits.
// They are shown as worth a look, never left out, since the wording cannot tell for sure.
const TELL = String.raw`(말씀해|알려|확인해)\s?(주세요|주십시오)[.!]?$`;
const OPTIONAL = [
  String.raw`((원하시|원치 않으시|(?<!지)원하|싶으시|싶으|필요하시|필요하)면|(되돌리|취소하|중단하|멈추|끄)려면|언제든지?)\s(.*\s)?`,
  String.raw`^(?!.*[다라]고\s).*(있으시|있으|보이|나오|생기|CI가?\s?끝나|CI가?\s?실패하)면\s((?!\S*[을를고]\s)\S+\s)*`,
].map((form) => new RegExp(form + TELL));
const CONDITION = /(?<![화측표장반정전후방국단서])면\s|경우/g; // Not a noun that ends the same way (화면).
const mayNeedNone = (ask) => OPTIONAL.some((form) => form.test(ask ?? "")) && !/[,，]/.test(ask) && (ask.match(CONDITION) ?? []).length <= 1;
// The few questions that ask only whether to put away what is left once the work is done: this session, the merged
// branch, session AB-12. They have to be the whole sentence. In any other, the work may wait for the answer.
const TIDY = [
  new RegExp([
    /^((이제|그럼|이|이번|그|끝난|완료된|병합된|남은|작업의|[\w-]*\d[\w-]*)\s)*(작업(?=[을도은]?\s?(보관|아카이브))|세션|대화|스레드|워크트리|브랜치|session|thread|worktree|branch)(들|\s?\d+개)?/,
    /((와|과|,|·)\s?((임시|작업|남은|[\w-]+)\s)?(세션|대화|스레드|워크트리|브랜치|폴더|worktree|branch))*(을|를|도|은|는)?\s?((이제|지금|모두|다|전부|바로)\s)?/,
    /((보관할|아카이브할|지울|삭제할|정리할|닫을)까요|(보관하|아카이브하|지우|삭제하|정리하|닫으)려면 (말씀해|알려) ?주세요|(보관해|아카이브해|지워|삭제해|정리해|닫아)도 ?(될까요|되나요|괜찮을까요|괜찮나요))[?.]*$/,
  ].map((part) => part.source).join(""), "i"),
  new RegExp(String.raw`^((should|shall|can|may) i |(do you want|would you like) me to )?((archive|close)( DET)+ (session|thread|chat)s?|(archive|delete|remove|clean up)( DET)+ (worktrees?|branch(es)?))( now)?[?.]*$`
    .replaceAll("DET", String.raw`(this|that|the|these|old|finished|completed|merged|unused|[\w-]*\d[\w-]*)`), "i"),
];

// A box of side notes some replies end with. Its questions are not for the person.
const NOTES = /`?[★✶] Insight ─+`?[\s\S]*?(\n`?─{5,}`?|$)/g;
/** Whether a sentence stops inside a quotation: `"할까요?` of `"할까요?"라고 묻습니다`. */
const quoted = (sentence) => (sentence.match(/"/g) ?? []).length % 2 === 1 || sentence.lastIndexOf("“") > sentence.lastIndexOf("”");

const LINK = /\[([^\]\n]*)\]\((\w+:|[./#])[^)\n]*\)/g;
const bare = (line) => line.replace(/^\s*(>\s*|(#{1,6}|[*+-]|\d+[.)])\s+)+/, "").replace(/^[\s*]+/, "").replace(/[*_`\s"'”’)]+$/g, "").trim();
/** The sentences of a line. They do not stop at the point of `0.5` or `a.md`, nor at the `?` of an address. */
const sentencesOf = (line) => line.match(/([^.?!？]|\.(?=[^\s.?!？])|\?(?=[\w%&=/#]))+[.?!？]*/g) ?? [line];
const STARTS = /^\s*([|#]|[*+-]\s|\d+[.)]\s)|^[^\p{L}\p{N}]*$/u;
const ENDS = /[.?!？…:|]["'”’)*_`]*\s*$|^\s*#|^\s*\*\*[^*]+\*\*\s*$|^[^\p{L}\p{N}]*$/u; // A title is whole as well.

/**
 * The lines of a text. One that stops inside a sentence goes on in the next, however it was broken: what comes first
 * may change what is asked. A question about cleaning up is whole by itself, and what is above it is then a title.
 */
function linesOf(text) {
  const lines = [];
  for (const line of text.split("\n").map((one) => one.replace(/^\s*(>\s*)+/, ""))) {
    const goesOn = lines.length && !ENDS.test(lines.at(-1)) && !STARTS.test(line) && !isTidy(sentencesOf(bare(line))[0]);
    lines.push(goesOn ? `${lines.pop().replace(/\\?\s*$/, "")} ${line.trim()}` : line);
  }
  return lines;
}

/**
 * The sentence near the end of a reply that asks for an answer, or null. One that the work surely waits for goes
 * first, then one about cleaning up, then one that may need no answer. A guess made from wording.
 */
export function findAsk(text) {
  const lines = linesOf(String(text ?? "").replace(/```[\s\S]*?```/g, "\n\n").replace(NOTES, "\n\n").replace(LINK, "$1")).map(bare).filter(Boolean).slice(-3);
  const asks = lines.reverse().flatMap((line) =>
    sentencesOf(line).reverse().filter((sentence) => ASKS.test(sentence.trim()) && !quoted(sentence)).map((sentence) => oneLine(sentence, Infinity)));
  return asks.find((ask) => !mayNeedNone(ask) && !isTidy(ask)) ?? asks.find((ask) => !mayNeedNone(ask)) ?? asks[0] ?? null;
}

/** Whether a question is only about archiving or cleaning up. A task can wait for an answer without a known question (null). */
export const isTidy = (ask) => TIDY.some((form) => form.test((ask ?? "").trim()));

// ---- facts ------------------------------------------------------------------------------------
// A task carries all that is known of it, each fact with the reason and the question to show. The page has one table that
// says which of them decides where the task goes (`RULES`), since it learns more later: the state of pull requests.
// A question also has the time it was asked (`at`). The task may go on after that without anyone answering.
//   waiting     the app says that it waits for the person       stuck    it failed, went silent or cannot be read
//   busy        it works now                                    left     it stopped with something still to do
//   question    it ended with a question it needs answered      unread   the person has not opened the result
//   aside       it ended with a question that can wait          stopped  the person or the app interrupted it
//   background  something it started still runs

/** A question as it is shown. What it is has to be judged from all of it. */
const short = (ask) => (ask ? oneLine(ask, 160) : null);

/**
 * The fact that a question is. `aside` says why it can wait, if what else is known of it says so. The wording may say
 * that it needs no answer, unless the app says that the work stands still without one (`isNeeded`).
 */
const asking = (ask, at, aside, isNeeded = false) => {
  const reason = isTidy(ask) ? "tidy" : aside || (!isNeeded && mayNeedNone(ask) ? "optional" : null);
  return reason ? { aside: { reason, ask: short(ask), at } } : { question: { ask: short(ask), at } };
};
const known = (facts) => Object.fromEntries(Object.entries(facts).filter(([, fact]) => fact));

// ---- files ------------------------------------------------------------------------------------

const ZSTD = Buffer.from([0x28, 0xb5, 0x2f, 0xfd]);

/** The records in lines of JSON. One that the app is in the middle of writing, or that was cut, is left out. */
const parseLines = (lines) => lines.flatMap((line) => {
  try {
    return line.trim() ? [JSON.parse(line)] : [];
  } catch {
    return [];
  }
});

/** The last part of a file, from the start of a line, and whether that is all of it. `bytes` counts what is in a compressed one. */
function lastOf(file, bytes) {
  const fd = fs.openSync(file, "r");
  try {
    const { size } = fs.fstatSync(fd);
    const magic = Buffer.alloc(4);
    fs.readSync(fd, magic, 0, 4, 0);
    // Codex compresses old records, with or without a new name.
    const all = magic.equals(ZSTD) ? zstdDecompressSync(fs.readFileSync(file)) : null;
    const start = Math.max(0, (all?.length ?? size) - bytes);
    const buffer = all ? all.subarray(start) : Buffer.alloc(size - start);
    let read = all ? buffer.length : 0;
    while (read < buffer.length) {
      const n = fs.readSync(fd, buffer, read, buffer.length - read, start + read);
      if (!n) break;
      read += n;
    }
    return { last: buffer.subarray(start > 0 ? buffer.indexOf(10) + 1 || read : 0, read), isAll: start === 0 };
  } finally {
    fs.closeSync(fd);
  }
}

/** The JSON records in the last part of a JSONL file: more of it if one line, such as a long output, fills that part. */
export function readTail(file, bytes = TAIL_BYTES) {
  const { last, isAll } = lastOf(file, bytes);
  const records = parseLines(last.toString("utf8").split("\n"));
  return records.length || isAll ? records : readTail(file, 8 * bytes);
}

/** The JSON records in the first part of a JSONL file. A last line cut by the limit is dropped. */
function readHead(file, bytes) {
  const fd = fs.openSync(file, "r");
  try {
    const buffer = Buffer.alloc(bytes);
    const read = fs.readSync(fd, buffer, 0, bytes, 0);
    return parseLines(buffer.toString("utf8", 0, read).split("\n"));
  } finally {
    fs.closeSync(fd);
  }
}

const time = (value) => {
  const ms = typeof value === "number" ? value : Date.parse(value ?? "");
  return Number.isFinite(ms) && ms > 1e12 ? ms : null;
};

const folderName = (cwd) => (cwd ? String(cwd).replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "");

/** The name of a repository in the address of a remote, or null. */
export const remoteName = (address) => /[/:]([^/:\s]+?)(\.git)?\/*$/.exec(address ?? "")?.[1] ?? null;

/** The name of the repository that a folder is in, from its `origin`, or null. A worktree has it in the main folder. */
export function repoOf(dir) {
  try {
    for (let at = path.resolve(dir), up; ; at = up) {
      const git = path.join(at, ".git");
      const stat = fs.statSync(git, { throwIfNoEntry: false });
      if (stat) {
        let home = git;
        if (stat.isFile()) {
          home = path.resolve(at, /^gitdir:\s*(.+?)\s*$/m.exec(fs.readFileSync(git, "utf8"))[1]);
          const common = path.join(home, "commondir");
          if (fs.existsSync(common)) home = path.resolve(home, fs.readFileSync(common, "utf8").trim());
        }
        const config = fs.readFileSync(path.join(home, "config"), "utf8");
        return remoteName(/^\[remote "origin"\][^[]*?^\s*url\s*=\s*(.+?)\s*$/m.exec(config)?.[1]);
      }
      up = path.dirname(at);
      if (up === at) return null;
    }
  } catch {
    return null; // Gone, or not to be read.
  }
}

/** `repoOf` for many tasks, which often share a folder. */
const repoReader = (known = new Map()) => (dir) => {
  if (!dir) return null;
  if (!known.has(dir)) known.set(dir, repoOf(dir));
  return known.get(dir);
};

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

/** What the page calls the parts of a pull request that GitHub may fail to read while it reads the rest. */
const LOST = { commits: "checks", mergeable: "conflict" };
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
      const lost = own.map((one) => LOST[one.path[2]]);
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

/**
 * The open pull requests of the person `gh` is signed in as, newest change first. The page shows those that no task
 * here has: they were opened in the cloud, on another computer or long ago. GitHub may answer in part: `missing` names
 * what it did not say of one, `lost` counts those it left out, and `error` says why. `ended` has the last ones that are
 * no longer open.
 */
export async function readOpenPulls(ask = gh) {
  const { data, errors } = await ask(JSON.stringify({ query: `{ viewer { pullRequests(states: OPEN, first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
    nodes { url number title isDraft createdAt updatedAt mergeable repository { name owner { login } } commits(last: 1) { nodes { commit { statusCheckRollup { state } } } } } }
    ended: pullRequests(states: [MERGED, CLOSED], first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
    nodes { url number title state createdAt mergedAt closedAt repository { name owner { login } } } } } }` })).then(({ data, errors = [] }) =>
    ({ data, errors: errors.filter(({ path }) => path?.[1] !== "ended") })); // Those only name what a task has done.
  const nodes = data?.viewer?.pullRequests?.nodes;
  if (!nodes) throw new Error(errors[0]?.message ?? "GitHub did not list the open pull requests");
  const pulls = nodes.flatMap((one, i) => {
    if (!one?.url || !one.repository?.owner) return [];
    const missing = [...new Set(errors.filter(({ path }) => path?.[3] === i).map(({ path }) => LOST[path[4]]).filter(Boolean))];
    const checks = CHECKS[one.commits?.nodes?.[0]?.commit?.statusCheckRollup?.state];
    return { url: one.url, owner: one.repository.owner.login, repo: one.repository.name, number: one.number, title: oneLine(one.title),
      state: one.isDraft ? "draft" : "open", createdAt: time(one.createdAt), updatedAt: time(one.updatedAt), ...(checks ? { checks } : {}), ...(one.mergeable === "CONFLICTING" ? { conflict: true } : {}),
      ...(missing.length ? { missing } : {}) };
  });
  const lost = nodes.length - pulls.length;
  const ended = (data.viewer.ended?.nodes ?? []).filter((one) => one?.url && one.repository?.owner).map((one) => ({ url: one.url, owner: one.repository.owner.login, repo: one.repository.name,
    number: one.number, title: oneLine(one.title), state: one.state.toLowerCase(), createdAt: time(one.createdAt), endedAt: time(one.mergedAt ?? one.closedAt) }));
  return { pulls, ended, lost, error: errors[0]?.message ?? (lost ? "GitHub left a pull request out of its answer" : undefined) };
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
/** Who a user record is from, as the app says: "human", "sdk", "task-notification", "peer" and others, or null in older records. */
const originOf = (record) => record.origin?.kind ?? record.turnOrigin?.kind ?? record.turnOrigin ?? null;
/** Whether a user record is from the app or another session: news of what it started, a report. The session goes on after it. */
const isNotice = (record, text) => originOf(record) === null ? /^\s*<task-notification>/.test(text) : !["human", "sdk"].includes(originOf(record));

/** Whether a user record is something the person wrote, not a tool result, command output, notice or summary. */
function fromPerson(record) {
  if (record.isMeta || record.isCompactSummary) return false;
  const text = textOf(record.message?.content);
  return Boolean(text.trim()) && !COMMAND_RECORD.test(text) && !isNotice(record, text);
}

/**
 * Keeps in `jobs` what a session runs in the background, by id with the time it started: commands, agents, monitors.
 * An end is told in a notice, which is looked for only where the app writes one, since a tool may print the same tags.
 */
function followJobs(jobs, record) {
  const result = record.type === "user" && !record.isSidechain && record.toolUseResult;
  if (result && typeof result === "object") {
    const started = result.backgroundTaskId ?? result.resumedAgentId ?? (result.isAsync ? result.agentId : null)
      ?? (result.taskId && /^Monitor started/.test(textOf(record.message?.content?.[0]?.content ?? record.message?.content)) ? result.taskId : null);
    if (started) jobs.set(started, time(record.timestamp));
    else if (result.task_id && result.task_type) jobs.delete(result.task_id); // It was stopped.
  }
  const notice = record.type === "user" ? record.message?.content : record.type === "attachment" ? record.attachment?.prompt
    : record.type === "queue-operation" && record.operation === "enqueue" ? record.content : null;
  if (!notice || (record.type === "user" && !isNotice(record, textOf(notice)))) return; // The person may quote one.
  for (const [, text] of textOf(notice).matchAll(/<task-notification>([\s\S]*?)<\/task-notification>/g)) {
    const id = /<task-id>\s*([^<\s]+)\s*<\/task-id>/.exec(text)?.[1];
    if (id && (/<status>\s*(completed|failed|killed|stopped)\s*<\/status>/.test(text) || text.includes("[Monitor expired after"))) jobs.delete(id);
  }
}

/**
 * The last reply in a transcript that the person has not answered, when it was written, and the session's link id.
 * `earlier` is what a turn before it asked, if since then only the app or another session made the session go on.
 * `heard` tells whether the person wrote anything in these records, `over` whether the last turn has ended and nothing
 * has begun another.
 */
export function claudeTail(records) {
  let isTurnOver = false;
  const tail = { earlier: null, heard: false, over: false, reply: null, replyId: null, repliedAt: null, command: false, lastAt: null, bridge: null, jobs: new Map() };
  for (const record of records) {
    followJobs(tail.jobs, record);
    if (record.type === "bridge-session" && record.bridgeSessionId) tail.bridge = record.bridgeSessionId;
    if (record.isSidechain || (record.type !== "assistant" && record.type !== "user")) continue;
    const text = textOf(record.message?.content);
    if (record.type === "assistant") tail.over = record.message?.stop_reason === "end_turn";
    else if (text.trim()) tail.over = false;
    if (record.type === "assistant") {
      if (text.trim()) Object.assign(tail, { reply: text, replyId: record.uuid ?? null, repliedAt: time(record.timestamp), command: false });
      isTurnOver = record.message?.stop_reason !== "tool_use";
    } else if (fromPerson(record)) {
      Object.assign(tail, { reply: null, replyId: null, repliedAt: null, earlier: null, heard: true }); // Its question is answered.
    } else if (text.trim()) {
      if (/^\s*<command-name>/.test(text)) tail.command = true;
      const ask = isTurnOver && isNotice(record, text) ? findAsk(tail.reply) : null;
      if (ask) tail.earlier = { ask, at: tail.repliedAt };
      continue; // A command or notice is not work on the task.
    }
    tail.lastAt = time(record.timestamp) ?? tail.lastAt;
  }
  return tail;
}

/** What the desktop app says about the last reply of a session, or null: its summary may be about an earlier one. */
const summaryOf = (session, replyId) => (replyId && session?.postTurnSummary?.summarizes_uuid === replyId ? session.postTurnSummary : null);
const isFinished = (summary) => ["completed", "review_ready"].includes(summary?.status_category);
/** Whether what still runs in the background matters. After finished work it is something like a development server. */
const mayWait = (entry, summary) => entry?.status === "idle" && !(isFinished(summary) && !summary.goes_on);

/**
 * The facts of a Claude session. `entry` is its line in `claude agents --json`, or null when it is not open.
 * `session` is what the desktop app keeps about it.
 */
export function claudeFacts(entry, { reply, replyId, repliedAt, command, jobs, earlier, over }, session) {
  const ask = findAsk(reply);
  // A background session reports `state`, an open one `status`.
  if (entry?.status === "waiting" || entry?.state === "blocked") return { waiting: { ask: short(ask), reason: entry.waitingFor || "waiting" } };
  // The app also calls a session busy whose turn has ended while the agents it started go on. What it asked waits then.
  const isBusy = entry?.status === "busy" || entry?.state === "working";
  if (isBusy && !over) return { busy: {} };
  if (entry?.state === "failed") return { stuck: { reason: "failed" } };
  if (entry && !isBusy && entry.status !== "idle" && !["done", "stopped"].includes(entry.state)) return { stuck: { reason: "unknown" } };
  const summary = summaryOf(session, replyId);
  const isBlocked = summary?.status_category === "blocked";
  const action = isBlocked ? oneLine(summary.needs_action, Infinity) || ask : null;
  // The app knows better than the wording whether a reply asks. Without its word the wording has to do. Someone who runs
  // only a command after a question has seen it and may be done with the task.
  const asks = isBlocked ? summary.asks_user && asking(action, repliedAt, null, true)
    : isFinished(summary) ? summary.asks_user && ask && asking(ask, repliedAt, "offer")
    : ask && asking(ask, repliedAt, command && "command");
  // A session that a project chat or another session started reports there, and the person reads and answers it there.
  const isReported = session?.remoteControlSpawn || session?.spawnedFrom;
  // The app calls a session idle while it waits for what it runs in the background. That ends with the app that started it.
  const waits = isBusy || (mayWait(entry, summary) && [...(jobs ?? [])].some(([, at]) => at >= entry.startedAt));
  const isRead = !repliedAt || !session || isReported || session.lastFocusedAt >= repliedAt;
  return known({
    // Nobody answered an earlier question, but the session may have found the answer itself: that is worth a look.
    ...(asks || (earlier && !isReported && asking(earlier.ask, earlier.at, "earlier"))),
    background: waits && { reason: "background", ...(isBlocked && !summary.goes_on && action ? { ask: short(action) } : {}) },
    left: !session?.remoteControlSpawn && (isBlocked && !summary.asks_user ? { reason: "blocked", ask: short(action) } : summary?.goes_on && { reason: "unfinished" }),
    unread: !isRead && { reason: "unread" },
  });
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

const HTML = { lt: "<", gt: ">", amp: "&", quot: '"', "#34": '"', "#39": "'" };

/**
 * What a project chat started a session for, from the session's first records, or "": what it told the session to do,
 * else what the person had written to it, which may have started several sessions.
 */
export function requestIn(records) {
  const texts = records.filter((record) => record.type === "user").map((record) => textOf(record.message?.content)).join("\n");
  const said = [/<note\b[^>]*>([\s\S]*?)<\/note>/, /<message\b[^>]*\btrigger="true"[^>]*>([\s\S]*?)<\/message>/].map((form) => form.exec(texts)?.[1].trim()).find(Boolean) ?? "";
  return oneLine(said.replace(/&(lt|gt|amp|quot|#34|#39);/g, (_, name) => HTML[name]));
}

/** The names of the repositories a session worked in: those it wrote to, else those of its pull requests, else its folder's. */
function claudeRepos(session, cwd, repoIn) {
  const written = (Array.isArray(session?.writtenRepositories) ? session.writtenRepositories : []).map(repoIn);
  const names = [...new Set([...written, ...claudePulls(session).map((pull) => pull.repo)].filter(Boolean))];
  return names.length ? names : [repoIn(cwd)].filter(Boolean);
}

export async function collectClaude({ home, desktop, since, prs, listAgents = claudeAgents, repoIn = repoReader() }) {
  const entries = new Map((await listAgents()).map((entry) => [entry.sessionId ?? entry.id ?? String(entry.pid), entry]));
  const sessions = desktop ? desktopSessions(desktop, since) : new Map();
  const projects = path.join(home, "projects");
  const files = new Map(list(projects).flatMap((folder) =>
    list(path.join(projects, folder)).filter((name) => name.endsWith(".jsonl")).map((name) => [name, path.join(projects, folder, name)])));
  const bySession = new Map([...sessions].map(([id, session]) => [session.sessionId, id]));
  const items = [];
  for (const id of new Set([...entries.keys(), ...sessions.keys()])) {
    const entry = entries.get(id) ?? null;
    const session = sessions.get(id);
    if (!entry && !(session.lastActivityAt >= since)) continue;
    if (session?.isArchived && !(entry?.status === "busy" || entry?.state === "working")) continue;
    const file = files.get(`${id}.jsonl`);
    let tail = claudeTail(file ? readTail(file, TAIL_BYTES / 8) : []);
    // The start of what runs in the background may lie further back. It matters only while the session is open and idle.
    // So may a question that nobody has answered.
    const isOwn = !session?.remoteControlSpawn && !session?.spawnedFrom;
    if (file && (!tail.reply || (isOwn && !tail.heard && !findAsk(tail.reply)) || mayWait(entry, summaryOf(session, tail.replyId)))) tail = claudeTail(readTail(file));
    // Only a session the desktop app does not know needs its web link, and that may lie anywhere in the file.
    if (file && !session) tail.bridge ??= claudeBridge(file);
    const cwd = entry?.cwd ?? session?.cwd;
    const repos = claudeRepos(session, cwd, repoIn);
    // A session of a project chat has a title of its own, or this one from the app. What it was started for says more.
    const isGiven = !session?.title || session.title === "Local session (from a project)";
    const own = !session?.remoteControlSpawn ? "" : !isGiven ? session.title : file ? requestIn(readHead(file, TAIL_BYTES / 8)) : "";
    items.push({
      id: `claude:${id}`,
      tool: "claude",
      title: oneLine(own || entry?.name || session?.title || folderName(cwd) || id),
      folder: folderName(cwd),
      ...(repos.length ? { repos } : {}),
      ...(session?.remoteControlSpawn ? { spawned: true } : {}),
      lastAt: tail.lastAt ?? time(session?.lastActivityAt) ?? time(entry?.startedAt),
      app: session?.sessionId ? `claude://claude.ai/epitaxy/${session.sessionId}` : null,
      url: claudeUrl(tail.bridge ?? session?.bridgeSessionIds?.at?.(-1)),
      facts: claudeFacts(entry, tail, session),
      ...(prs ? { prs: claudePulls(session) } : {}),
    });
  }
  const shown = new Set(items.map((item) => item.id));
  for (const item of items) {
    // The nearest session above it that is in the list.
    const above = new Set([item.id.slice(7)]);
    for (let id = bySession.get(sessions.get(item.id.slice(7))?.spawnedFrom?.sessionId); id && !above.has(id); id = bySession.get(sessions.get(id)?.spawnedFrom?.sessionId)) {
      above.add(id);
      if (shown.has(`claude:${id}`)) {
        item.parent = `claude:${id}`;
        break;
      }
    }
  }
  return { items, ...(desktop && !sessions.size ? { warning: "desktop app session list not found" } : {}) };
}

// ---- Codex ------------------------------------------------------------------------------------

const parsed = (text) => {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
};

/** What the person wrote in a record, or null. The app also adds messages of its own as the user's, such as AGENTS.md, and says so. */
function codexSaid({ type, payload = {} }) {
  if (type !== "response_item" || payload.type !== "message" || payload.role !== "user") return null;
  const kinds = payload.internal_chat_message_metadata_passthrough?.content_item_kinds;
  return !Array.isArray(kinds) || !kinds.length || kinds.some((kind) => String(kind).startsWith("user.")) ? textOf(payload.content) : null;
}

/**
 * What a task asked with a tool and nobody has answered, by the id of the call. It may go on meanwhile, so a question
 * stays open until the answer to it comes or the person writes something else. `isWhole` tells that one asked before
 * these records cannot be open any more.
 */
export function codexQuestions(records) {
  const open = new Map();
  let isWhole = false;
  for (const record of records) {
    const { type, payload = {} } = record, text = codexSaid(record);
    if (text !== null) {
      const answers = /<send_user_message_question_reply>([\s\S]*?)<\/send_user_message_question_reply>/.exec(text);
      if (answers) for (const one of [parsed(answers[1])].flat()) open.delete(parsed(one?.questionItemId)?.[1]);
      else open.clear();
      isWhole ||= !answers;
    }
    if (type !== "response_item") continue;
    if (payload.type === "function_call" && /^request_user_input(_async)?$/.test(payload.name)) {
      const question = parsed(payload.arguments)?.questions?.[0];
      open.set(payload.call_id, question?.title ?? question?.question ?? null);
    }
    // This says that the app took the question. Any other output is the answer, or says that nobody was asked.
    if (payload.type === "function_call_output" && parsed(payload.output)?.accepted !== true) open.delete(payload.call_id);
  }
  return { open, isWhole };
}

/** The facts of a Codex thread from the tail of its rollout file, and when it last did something. */
export function codexFacts(records, now, { open } = codexQuestions(records)) {
  if (!records.length) return { lastAt: null, facts: { stuck: { reason: "unreadable" } } };
  let mark = null;
  let reply = null;
  let repliedAt = null;
  let lastAt = null;
  for (const record of records) {
    const { type, payload = {}, timestamp } = record;
    lastAt = time(timestamp) ?? lastAt;
    if (type === "event_msg" && ["task_started", "task_complete", "turn_aborted"].includes(payload.type)) mark = payload.type;
    if (codexSaid(record) !== null) reply = null;
    if (type !== "response_item" || payload.type !== "message" || payload.role !== "assistant") continue;
    const text = textOf(payload.content);
    if (text.trim()) {
      reply = text;
      repliedAt = lastAt;
    }
  }
  const waiting = open.size > 0 && { waiting: { ask: short([...open.values()].at(-1) ?? findAsk(reply)), reason: "question" } };
  if (mark === "task_complete") {
    const ask = findAsk(reply);
    return { lastAt, facts: waiting || (ask ? asking(ask, repliedAt) : {}) };
  }
  if (mark === "turn_aborted") return { lastAt, facts: { stopped: { reason: "interrupted" } } };
  // Started, or a turn so long that its start lies before the tail: an end would be near the end of the file.
  if (lastAt && now - lastAt <= SILENT_AFTER) return { lastAt, facts: { ...waiting, busy: {} } };
  return { lastAt, facts: { ...waiting, stuck: { reason: "silent" } } };
}

/** Thread id of the parent, from the `source` a spawned thread carries. */
export function codexParent(source) {
  try {
    return JSON.parse(source)?.subagent?.thread_spawn?.parent_thread_id ?? null;
  } catch {
    return null;
  }
}

const rolloutOf = (file) => (fs.existsSync(file) ? file : `${file}.zst`);

/** The records of a rollout file that tell of questions and of what the person wrote. The others are not even parsed. */
function askedIn(bytes) {
  const lines = new Map();
  for (const mark of ['"request_user_input', '"role":"user"', '"function_call_output"']) {
    for (let at = bytes.indexOf(mark); at >= 0;) {
      const end = bytes.indexOf(10, at), to = end < 0 ? bytes.length : end, from = bytes.lastIndexOf(10, at) + 1;
      lines.set(from, to);
      at = bytes.indexOf(mark, to);
    }
  }
  return parseLines([...lines].sort(([a], [b]) => a - b).map(([from, to]) => bytes.toString("utf8", from, to)));
}

/** With `isOwn` it looks for open questions as far back as the person last wrote something else than an answer. */
function codexTail(file, now, isOwn = false) {
  try {
    const at = rolloutOf(file), records = readTail(at);
    let questions = codexQuestions(records);
    for (let bytes = 8 * TAIL_BYTES, isAll = !isOwn; !isAll && !questions.isWhole; bytes *= 8) {
      const part = lastOf(at, bytes);
      questions = codexQuestions(askedIn(part.last));
      isAll = part.isAll;
    }
    return codexFacts(records, now, questions);
  } catch {
    return codexFacts([], now);
  }
}

export async function collectCodex({ home, now, since, prs, repoIn = repoReader() }) {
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
    const origin = db.prepare("PRAGMA table_info(threads)").all().some((column) => column.name === "git_origin_url");
    return db.prepare(`SELECT id, rollout_path, source, thread_source, cwd, title, name, updated_at, archived${origin ? ", git_origin_url" : ""}
      FROM threads ORDER BY updated_at DESC`).all();
  });
  const parents = new Map(rows.map((row) => [row.id, codexParent(row.source)]));
  const children = new Map();
  for (const row of rows) {
    if (!parents.get(row.id) || row.archived || row.updated_at * 1000 < now - 60 * MINUTE) continue;
    const { facts, lastAt } = codexTail(row.rollout_path, now);
    if (!facts.busy) continue;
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
    let { facts, lastAt } = codexTail(row.rollout_path, now, true);
    // Old records are compressed or removed. A task that has been still for a day is not running.
    if (facts.stuck?.reason === "unreadable" && row.updated_at * 1000 < now - 24 * 60 * MINUTE) facts = {};
    const running = children.get(row.id);
    const repo = remoteName(row.git_origin_url) ?? repoIn(row.cwd);
    if (running) {
      facts = { ...facts, background: {} };
      lastAt = Math.max(lastAt ?? 0, running.lastAt);
    }
    return {
      id: `codex:${row.id}`,
      tool: "codex",
      title: oneLine(row.name || row.title || row.id),
      folder: folderName(row.cwd),
      ...(repo ? { repos: [repo] } : {}),
      ...(row.thread_source === "agent_created_thread" ? { spawned: true } : {}),
      app: `codex://threads/${row.id}`,
      url: null,
      ...(running ? { children: running.count } : {}),
      ...(prs ? { prs: pulls.get(row.id) ?? [] } : {}),
      facts,
      lastAt: lastAt ?? row.updated_at * 1000,
    };
  });
  return { items };
}

// ---- Mixdog -----------------------------------------------------------------------------------

/**
 * The last reply of a Mixdog session and when it was written, or "" if the person wrote after it. The store has only its
 * first 160 characters; the log has all of it. The session may have gone on after it without a word (see `activity`).
 */
function mixdogReply(db, home, session) {
  const rows = db.prepare(`SELECT file_no, frame_offset, frame_len FROM history
    WHERE session = ? AND superseded_rev IS NULL ORDER BY ordinal DESC LIMIT 40`).all(session);
  for (const row of rows) {
    const fd = fs.openSync(path.join(home, "sessions", session, `log.${String(row.file_no).padStart(6, "0")}`), "r");
    try {
      const frame = Buffer.alloc(row.frame_len);
      const text = frame.toString("utf8", 0, fs.readSync(fd, frame, 0, frame.length, row.frame_offset));
      const record = JSON.parse(text.slice(text.indexOf("{")));
      if (record.role === "user" && record.prompt) return { text: "" }; // The app's own messages have none.
      const item = record.role === "assistant" ? record.body?.inline : null;
      const content = textOf(item?.content);
      if (content.trim()) return { text: content, at: time(item.meta?.transcript?.at) }; // Only calls of tools have `createdAt`.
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

/** Whether a word is a variable, which may stand for any option, `--dry-run` too: that prints the text of the pull request. */
const isOpaque = (word) => /^\$|^@(?!me$)|^-[^=]*=\$/.test(word);

/** The title that a command gives the pull request it creates, null if it gives none, undefined if it creates none. */
function createdTitle(words) {
  const own = words[1] === "=" && words[0].startsWith("$") ? words.slice(2) : words.slice(words.findIndex((word) => !/^(\w+=.*|then|else|do)$/s.test(word)));
  if (!/^(.*[\\/])?gh(\.exe)?$/i.test(own[0])) return undefined;
  const args = own.slice(1);
  if (args[0] !== "pr" || args[1] !== "create" || args.some((word) => /^--dry-run(=(1|t|true))?$/i.test(word))) return undefined;
  const at = args.findLastIndex((word) => /^(-t|--title(=.*)?)$/s.test(word));
  return at < 0 ? null : args[at].startsWith("--title=") ? args[at].slice(8) : args[at + 1] ?? null;
}

/**
 * The pull requests a Mixdog session may have opened, from what its `gh pr create` commands printed. The same command
 * line may have looked up others, so each carries in `made` when each command line that printed it ran, the titles it
 * gave and whether it did nothing else; `opened` decides with those.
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
        const titles = commands.map(createdTitle).filter((title) => title !== undefined);
        if (titles.length) calls.set(id, { from: time(item.createdAt), titles, single: clear && commands.length === 1 && !commands[0].some(isOpaque) });
      } else if (name === "task" && tasks.has(args?.task_id)) calls.set(id, tasks.get(args.task_id));
    }
    const call = calls.get(item?.toolCallId);
    if (!call) continue;
    calls.delete(item.toolCallId);
    const text = textOf(item.content);
    const task = /^task_id:\s*(\S+)/m.exec(text)?.[1];
    if (task) tasks.set(task, call);
    const printed = pullsIn(createdIn(text));
    for (const pull of printed) {
      const key = pull.url.toLowerCase();
      if (!pulls.has(key)) pulls.set(key, { ...pull, made: [] });
      pulls.get(key).made.push({ ...call, single: call.single && printed.length === 1, to: time(item.toolTiming?.resultCompletedAt) });
    }
  }
  return [...pulls.values()].reverse();
}

const plain = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

/**
 * Whether a session opened a pull request: "yes", "likely", "no", or "unsure" while GitHub has not answered or the
 * title is not known. What `gh pr create` alone printed is what it created. A longer command line may have printed
 * others, and may not even have run its `gh pr create`: no reading of it can prove which one it created. One that came
 * into being while it ran, under a title that it gave, is likely that one.
 */
export function opened({ made, unread, createdAt, createdAs }) {
  if (!made || made.some((run) => run.single)) return "yes"; // Without `made` the app says so itself.
  if (unread) return "unsure";
  const titles = made.filter(({ from, to }) => from && to && createdAt >= from - MINUTE && createdAt <= to + MINUTE).flatMap((run) => run.titles);
  if (titles.some((title) => title && plain(title) === plain(createdAs))) return "likely";
  return titles.some((title) => title === null || title.includes("$")) ? "unsure" : "no";
}

function mixdogLog(home, session) {
  const dir = path.join(home, "sessions", session);
  return list(dir).filter((name) => /^log\.\d+$/.test(name)).sort()
    .flatMap((name) => fs.readFileSync(path.join(dir, name), "utf8").split("\n"));
}

export async function collectMixdog({ home, now, since, prs, repoIn = repoReader() }) {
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
      const isStarted = row.phase === "started", isFailed = row.phase === "failed", isStopped = row.phase === "interrupted";
      const ask = isStarted || isFailed || isStopped ? null : findAsk(row.reply?.text ?? row.summary.lastMessagePreview);
      const facts = known({
        waiting: [row, ...agents].some((one) => waiting.has(one.id)) && { ask: null, reason: "approval" },
        busy: isStarted && row.fresh && {},
        ...(ask && asking(ask, row.reply?.at ?? row.lastAt)),
        background: running.length > 0 && {},
        stuck: isFailed ? { reason: "failed" } : isStarted && !row.fresh && { reason: "silent" },
        unread: row.phase === "completed" && row.summary.readState?.messageCount < row.summary.messageCount && { reason: "unread" },
        stopped: isStopped && { reason: "interrupted" },
      });
      const repo = repoIn(row.cwd);
      return {
        id: `mixdog:${row.id}`,
        tool: "mixdog",
        title: oneLine(row.user_name || row.title || row.summary.title || row.id),
        folder: folderName(row.cwd),
        ...(repo ? { repos: [repo] } : {}),
        lastAt: Math.max(row.lastAt ?? 0, ...running.map((agent) => agent.lastAt)) || null,
        app: `mixdog://session/${row.id}`,
        url: null,
        ...(running.length ? { children: running.length } : {}),
        ...(prs ? { prs: mixdogPulls(mixdogLog(home, row.id)) } : {}),
        facts,
      };
    });
  return { items, ...(version === MIXDOG_SCHEMA ? {} : { warning: `store version ${version}, checked with ${MIXDOG_SCHEMA}` }) };
}

// ---- the three apps ---------------------------------------------------------------------------

/**
 * What the apps keep under one home. One that fails does not hide the others: its error is reported beside their items.
 * With `isGuest` one that is not there is no error.
 */
export async function readApps({ now, days, prs = false, isGuest = false, env = process.env, homedir = os.homedir(), listAgents }) {
  const since = now - days * 24 * 60 * MINUTE;
  const repoIn = repoReader();
  const jobs = {
    claude: () => collectClaude({ home: env.CLAUDE_CONFIG_DIR || path.join(homedir, ".claude"), since, prs, listAgents, repoIn,
      desktop: env.LOCALAPPDATA ? path.join(env.LOCALAPPDATA, "Claude-Data") : null }),
    codex: () => collectCodex({ home: env.CODEX_HOME || path.join(homedir, ".codex"), now, since, prs, repoIn }),
    mixdog: () => collectMixdog({ home: env.MIXDOG_DATA_DIR || path.join(homedir, ".mixdog", "data"), now, since, prs, repoIn }),
  };
  if (isGuest) {
    const isThere = (...parts) => fs.existsSync(path.join(homedir, ...parts));
    const projects = path.join(homedir, ".claude", "projects");
    const isRecent = (file) => fs.statSync(file, { throwIfNoEntry: false })?.mtimeMs >= since;
    if (!list(projects).some((one) => list(path.join(projects, one)).some((name) => name.endsWith(".jsonl") && isRecent(path.join(projects, one, name))))) delete jobs.claude;
    if (!isThere(".codex", "state_5.sqlite")) delete jobs.codex;
    if (!isThere(".mixdog", "data", "index", "store.sqlite")) delete jobs.mixdog;
  }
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
  return { items, sources };
}

// ---- which task opened a pull request ----------------------------------------------------------

// The output of a command that opens one is written when the command ends, which may do more after that.
const PRINTED_WITHIN = 2 * MINUTE;

/** When a record of any of the apps with the output of a tool was written, or null for another record. */
function outputAt(record) {
  const inline = record.role === "tool" && record.body?.inline;
  if (inline) return time(inline.toolTiming?.resultCompletedAt);
  const isOutput = record.type === "user" ? record.message?.content?.some?.((block) => block?.type === "tool_result")
    : record.type === "response_item" && /_output$/.test(record.payload?.type);
  return isOutput ? time(record.timestamp) : null;
}

/**
 * When the output of a tool first named each of some pull requests, by address, of those it did soon after they were
 * opened, and the session that a Claude record says it is of.
 */
export function namedIn(bytes, pulls) {
  const found = new Map();
  for (const { url, createdAt } of pulls) {
    // A tool may print the names of the owner and the repository in other letters, large or small, than GitHub.
    const address = url.toLowerCase(), end = address.slice(address.lastIndexOf("/pull/"));
    const next = (from) => {
      for (let at = bytes.indexOf(end, from); at >= 0; at = bytes.indexOf(end, at + 1)) {
        const start = at + end.length - address.length;
        if (start >= 0 && bytes.toString("latin1", start, at + end.length).toLowerCase() === address && !/\d/.test(bytes.toString("latin1", at + end.length, at + end.length + 1))) return at;
      }
      return -1;
    };
    for (let at = next(0); at >= 0;) {
      const stop = bytes.indexOf(10, at), to = stop < 0 ? bytes.length : stop, line = bytes.toString("utf8", bytes.lastIndexOf(10, at) + 1, to);
      const record = parsed(line.slice(line.indexOf("{")));
      const when = record ? outputAt(record) : null;
      if (when > createdAt + PRINTED_WITHIN) break;
      if (when >= createdAt - MINUTE) {
        found.set(url, { at: when, by: record.sessionId });
        break;
      }
      at = next(to);
    }
  }
  return found;
}

/** A task and those above it, from a map of each one's parent. */
function lineOf(id, parents) {
  const line = new Set();
  for (let one = id; one && !line.has(one); one = parents.get(one)) line.add(one);
  return [...line];
}

/** The records of every task of the three apps: the file and the ids of the task and those above it, nearest first. */
async function logsOf({ env, homedir }) {
  const logs = [];
  const projects = path.join(env.CLAUDE_CONFIG_DIR || path.join(homedir, ".claude"), "projects");
  for (const name of fs.existsSync(projects) ? fs.readdirSync(projects, { recursive: true }) : []) {
    const id = /^[^\\/]+[\\/]([^\\/]+?)(\.jsonl|[\\/]subagents[\\/].*\.jsonl)$/.exec(name)?.[1];
    if (id) logs.push({ file: path.join(projects, name), ids: [`claude:${id}`] });
  }
  const codex = path.join(env.CODEX_HOME || path.join(homedir, ".codex"), "state_5.sqlite");
  if (fs.existsSync(codex)) {
    const rows = await readDb(codex, (db) => db.prepare("SELECT id, rollout_path, source, updated_at FROM threads").all());
    const parents = new Map(rows.map((row) => [row.id, codexParent(row.source)]));
    // Its id begins with the time it was made (UUID 7). A record that was compressed says neither that nor when it ended.
    for (const row of rows) logs.push({ file: rolloutOf(row.rollout_path), until: row.updated_at * 1000, from: row.id[14] === "7" ? parseInt(row.id.slice(0, 8) + row.id.slice(9, 13), 16) : undefined, ids: lineOf(row.id, parents).map((id) => `codex:${id}`) });
  }
  const mixdog = env.MIXDOG_DATA_DIR || path.join(homedir, ".mixdog", "data");
  if (fs.existsSync(path.join(mixdog, "index", "store.sqlite"))) {
    const rows = await readDb(path.join(mixdog, "index", "store.sqlite"), (db) => db.prepare("SELECT id, parent_session_id AS parent FROM sessions").all());
    const parents = new Map(rows.map((row) => [row.id, row.parent]));
    for (const { id } of rows) {
      const dir = path.join(mixdog, "sessions", id);
      for (const name of list(dir).filter((one) => /^log\.\d+$/.test(one))) logs.push({ file: path.join(dir, name), ids: lineOf(id, parents).map((one) => `mixdog:${one}`) });
    }
  }
  return logs;
}

/**
 * The tasks that opened some pull requests, by address: for each the one in whose tools it was first named, however it
 * was opened. Its command may be inside a script, or have the title in a variable. Newest first, as far as `limit` ms
 * allow; `null` tells that no task here did, and one that is left out was not looked for.
 */
export async function findMakers({ pulls, limit = 8000, env = process.env, homedir = os.homedir() }) {
  const started = performance.now();
  const makers = {};
  const logs = (await logsOf({ env, homedir })).flatMap((log) => {
    const stat = fs.statSync(log.file, { throwIfNoEntry: false });
    return stat ? [{ ...log, until: /\.zst$/.test(log.file) ? log.until : stat.mtimeMs }] : [];
  });
  /** When its first record was written: a file that begins later cannot tell of what was opened before. */
  const begins = (log) => log.from ??= (/\.jsonl$/.test(log.file) && time(readHead(log.file, 64 * 1024).find((record) => record.timestamp)?.timestamp)) || 0;
  const queue = [...pulls].sort((a, b) => b.createdAt - a.createdAt);
  while (queue.length && performance.now() - started < limit) {
    const some = queue.splice(0, 10);
    for (const { url } of some) makers[url] = null;
    for (const log of logs) {
      const asked = some.filter(({ createdAt }) => log.until >= createdAt - MINUTE && begins(log) <= createdAt + PRINTED_WITHIN);
      if (!asked.length) continue;
      try {
        const bytes = fs.readFileSync(log.file);
        for (const [url, { at, by }] of namedIn(bytes.subarray(0, 4).equals(ZSTD) ? zstdDecompressSync(bytes) : bytes, asked)) {
          // A session that was split off from another one has the records of that one too, and they say whose they are.
          if (!makers[url] || at < makers[url].at) makers[url] = { at, ids: by ? [`claude:${by}`] : log.ids };
        }
      } catch {
        // Gone, or too long to read at once.
      }
    }
  }
  return makers;
}

/**
 * Adds to the tasks the pull requests they opened that their apps did not tell of. The answers are kept in `file`: once
 * a pull request is some minutes old, no new record can change who opened it, and all of a place has to be read for one.
 * `places` are functions that look there.
 */
async function addMade({ items, open, file, now, places }) {
  let kept = {};
  try {
    kept = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    // The first time, or being written.
  }
  const linked = new Set(items.flatMap((item) => (item.prs ?? []).filter((pull) => ["yes", "likely"].includes(opened(pull))).map((pull) => pull.url.toLowerCase())));
  const listed = [...(open?.pulls ?? []), ...(open?.ended ?? [])].filter((pull) => pull.createdAt);
  for (const { url, owner, repo, number, title, state, createdAt, endedAt } of listed) {
    kept[url] = { ...kept[url], seen: kept[url]?.seen ?? [], pull: { url, owner, repo, number, title, state, createdAt, ...(endedAt && { endedAt }) } };
  }
  for (const [place, look] of Object.entries(places)) {
    const asked = listed.filter(({ url }) => !linked.has(url.toLowerCase()) && !kept[url].seen.includes(place)).map(({ url, createdAt }) => ({ url, createdAt }));
    if (!asked.length) continue;
    const makers = await look(asked).catch(() => ({}));
    for (const [url, maker] of Object.entries(makers ?? {})) {
      const one = kept[url];
      if (maker && (!one.maker || maker.at <= one.maker.at)) one.maker = maker;
      if (now - one.pull.createdAt > 5 * MINUTE) one.seen.push(place);
    }
  }
  const byUrl = new Map(listed.map((pull) => [pull.url, pull]));
  const byId = new Map(items.map((item) => [item.id, item]));
  for (const [url, { maker, pull }] of Object.entries(kept)) {
    if (!byUrl.has(url) && now - pull.createdAt > 90 * 24 * 60 * MINUTE) delete kept[url];
    const item = byId.get(maker?.ids.find((id) => byId.has(id)));
    if (!item || linked.has(url.toLowerCase())) continue;
    const { createdAt, updatedAt, ...shown } = byUrl.get(url) ?? pull;
    // One that GitHub did not list now may have changed, unless it was merged.
    item.prs = [{ ...shown, likely: true, ...(!byUrl.has(url) && pull.state !== "merged" && { unread: true }) }, ...(item.prs ?? []).filter((one) => one.url.toLowerCase() !== url.toLowerCase())];
  }
  writeOwn(file, kept);
}

/** Keeps something for the next reading. If another one has the file open, the next reading finds it out again. */
function writeOwn(file, value) {
  const fresh = `${file}.${process.pid}`;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(fresh, JSON.stringify(value));
    fs.renameSync(fresh, file);
  } catch {
    fs.rmSync(fresh, { force: true });
  }
}

// ---- WSL --------------------------------------------------------------------------------------

// Apart enough for a distribution that nothing else uses to go to sleep between two readings (after 15 seconds).
const WSL_EVERY = 55_000;

/** Runs `wsl.exe`. Its own messages are UTF-16 in older versions. */
const runWsl = (args, input) => new Promise((resolve, reject) => {
  const child = execFile("wsl.exe", args, { timeout: 12_000, maxBuffer: 64 * 1024 * 1024, windowsHide: true, encoding: "buffer", env: { ...process.env, WSL_UTF8: "1" } },
    (error, ...outputs) => {
      const [out, err] = outputs.map((output) => output.toString(output.includes(0) ? "utf16le" : "utf8"));
      if (error) reject(Object.assign(error, { message: (err || out || error.message).trim() }));
      else resolve(out);
    });
  child.stdin.on("error", () => {}); // It ended before it read all of it; the callback reports why.
  child.stdin.end(input);
});

/**
 * The distributions that run. Without WSL there is no such program, or it ends saying how to install it. Any other error
 * says nothing about them: no answer in time, or one that WSL gives as `Wsl/…/Service/…` or `Wsl/0x…`.
 */
const runningIn = async (wsl) => (await wsl(["--list", "--running", "--quiet"]).catch((error) => {
  if (error.code === "ENOENT" || (Number.isInteger(error.code) && !/\bWsl\/(?!WSL_E_)/i.test(error.message))) return "";
  throw error;
})).split(/\s*\n\s*/)
  .filter((name) => /^[\w.-]+$/.test(name) && !/^docker-desktop/.test(name));

/**
 * Calls a function of this file inside a distribution, where the apps' databases can be read while they are in use:
 * SQLite cannot do that over \\wsl.localhost. Null if none of the apps has been there. The code goes in through stdin
 * and nothing is written there. PATH leaves out the folders of Windows, whose `claude` would list the sessions here.
 */
async function askInside(wsl, distro, name, options) {
  const code = `${fs.readFileSync(fileURLToPath(import.meta.url), "utf8")}\nprocess.stdout.write(toAscii(await ${name}(${toAscii(options)})));\n`;
  const out = await wsl(["-d", distro, "--exec", "sh", "-c",
    "cd; [ -e .codex/state_5.sqlite ] || [ -d .claude/projects ] || [ -e .mixdog/data/index/store.sqlite ] || exit 0; PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin exec node --input-type=module"], code);
  return out.trim() ? JSON.parse(out) : null;
}

/**
 * What the apps did in WSL. Only a distribution that runs is asked, since asking would start it. What was read last is
 * kept in `file`, beside the collector: a task that waits for an answer still does when its distribution sleeps.
 */
export async function readWsl({ wsl, file, now, days, shown }) {
  const started = performance.now();
  let kept = {};
  try {
    kept = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    // The first time, or being written.
  }
  if (!(kept.at <= now && now - kept.at < WSL_EVERY && kept.days >= days)) {
    let failure;
    const running = await runningIn(wsl).catch((error) => { failure = error.message; return []; });
    const distros = Object.fromEntries(Object.entries(kept.distros ?? {}).map(([name, one]) => [name, { ...one, runs: Boolean(failure) && one.runs, error: undefined }]));
    await Promise.all(running.map(async (name) => {
      const before = distros[name]?.items ?? [];
      try {
        const read = await askInside(wsl, name, "readApps", { now, days, prs: true, isGuest: true });
        const failed = (read?.sources ?? []).filter((source) => !source.ok || source.warning);
        const lost = failed.filter((source) => !source.ok).map((source) => source.id);
        distros[name] = { runs: true, items: [...(read?.items ?? []), ...before.filter((item) => lost.includes(item.tool))],
          error: failed.map((source) => `${source.id}: ${source.error ?? source.warning}`).join(", ") || undefined };
      } catch (error) {
        distros[name] = { runs: true, items: before, error: error.message };
      }
    }));
    kept = { at: now, days, distros, failure };
    if (Object.keys(distros).length) writeOwn(file, kept);
  }
  const items = Object.entries(kept.distros).flatMap(([wslName, { runs, items: found }]) => found.map(({ facts: { busy, background, ...facts }, ...item }) => ({
    ...item, wsl: wslName, ...(item.tool === "mixdog" && { app: null }), // Its app looks for the session on Windows.
    facts: runs || !(busy || background) ? { ...facts, ...(busy && { busy }), ...(background && { background }) } : { ...facts, stuck: { reason: "asleep" } },
  })).filter((item) => item.lastAt >= now - days * 24 * 60 * MINUTE && !shown.has(item.id)));
  const errors = Object.entries(kept.distros).filter(([, one]) => one.error).map(([name, one]) => `${name}: ${one.error}`);
  if (kept.failure) errors.push(kept.failure);
  return { items, places: Object.keys(kept.distros), source: (items.length || errors.length) && { id: "wsl", ok: !errors.length, count: items.length, ms: Math.round(performance.now() - started), ...(errors.length ? { error: oneLine(errors.join(" / "), 200) } : {}) } };
}

/** `findMakers` in a distribution. One that went to sleep since it was read is not started: it is asked another time. */
async function findInside(wsl, distro, pulls) {
  if (!(await runningIn(wsl)).includes(distro)) return {};
  return await askInside(wsl, distro, "findMakers", { pulls }) ?? Object.fromEntries(pulls.map(({ url }) => [url, null]));
}

// ---- snapshot ---------------------------------------------------------------------------------

export async function snapshot({ now = Date.now(), days = 7, prs = false, askGitHub, env = process.env, homedir = os.homedir(), listAgents,
  wsl = process.platform === "win32" ? runWsl : null } = {}) {
  const { items, sources } = await readApps({ now, days, prs, env, homedir, listAgents });
  const own = (name) => path.join(homedir, ".ai-dashboard", name);
  const guests = wsl && await readWsl({ wsl, file: own("wsl.json"), now, days, shown: new Set(items.map((item) => item.id)) });
  if (guests) {
    items.push(...guests.items.map(({ prs: pulls, ...item }) => (prs ? { ...item, prs: pulls } : item)));
    if (guests.source) sources.push(guests.source);
  }
  items.sort((a, b) => (b.lastAt ?? 0) - (a.lastAt ?? 0));
  const pulls = items.flatMap((item) => item.prs ?? []);
  let open;
  const [prError = "", openPullsError] = prs ? await Promise.all([
    pulls.length ? readPulls(pulls, askGitHub) : undefined,
    readOpenPulls(askGitHub).then((found) => { open = found; return found.error; }, (error) => error.message),
  ]) : [];
  if (prs) await addMade({ items, open, file: own("makers.json"), now, places: { here: (asked) => findMakers({ pulls: asked, env, homedir }),
    ...Object.fromEntries((guests?.places ?? []).map((name) => [name, (asked) => findInside(wsl, name, asked)])) } });
  const listedAs = new Map(open?.pulls.map((pull) => [pull.url.toLowerCase(), pull]));
  /** What GitHub did not say of one by itself may be in its list of the open ones. */
  const orListed = (pull) => {
    const listed = listedAs.get(pull.url.toLowerCase());
    if (!listed || !(pull.unread || pull.missing)) return pull;
    const { createdAt, updatedAt, ...state } = listed, { unread, missing = [], ...own } = pull;
    if (unread) return { ...own, endedAt: undefined, checks: undefined, conflict: undefined, ...state };
    const still = missing.filter((part) => listed.missing?.includes(part)), said = missing.filter((part) => !still.includes(part) && listed[part]);
    return { ...own, ...Object.fromEntries(said.map((part) => [part, listed[part]])), ...(still.length ? { missing: still } : {}) };
  };
  for (const item of items) {
    // One that is `unsure` stays in: the page may know the answer from before, and it may be one that is still open.
    if (item.prs) item.prs = item.prs.map((pull) => [opened(pull), pull]).filter(([how]) => how !== "no")
      .map(([how, pull]) => (how === "yes" ? pull : { ...pull, [how]: true }))
      .map(({ made, createdAt, createdAs, ...pull }) => orListed(pull));
  }
  return { version: 2, generatedAt: now, days, sources, items, ...(open ? { openPulls: open.pulls.map(({ createdAt, ...pull }) => pull) } : {}), ...(open?.lost ? { openPullsLost: open.lost } : {}),
    ...(prError ? { prError: oneLine(prError, 200) } : {}), ...(openPullsError ? { openPullsError: oneLine(openPullsError, 200) } : {}) };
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
