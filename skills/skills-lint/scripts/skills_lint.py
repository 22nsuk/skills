#!/usr/bin/env python3
"""Check skill packages for structural problems without executing or editing them.

Exit codes: 0 below threshold, 1 findings at threshold, 2 incomplete scan.
"""
import argparse
import json
import os
import re
import stat
import sys
import tomllib
from collections import Counter
from pathlib import Path
from urllib.parse import unquote


def installed_roots():
    codex = os.environ.get("CODEX_HOME") or "~/.codex"
    return ["~/.claude/skills", "~/.agents/skills", os.path.join(codex, "skills"),
            ".claude/skills", ".agents/skills"]


SPEC_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
TEXT_FIELDS = {"name", "description", "license", "compatibility", "when_to_use"}
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NAME_LIMIT, DESC_LIMIT, COMPAT_LIMIT = 64, 1024, 500
MAX_DEPTH = 5
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "tests", "test", "fixtures", "evals"}
AGENT_DIRS = {".claude", ".agents", ".codex", ".cursor"}
SAMPLE_USERS = {"you", "user", "username", "name", "yourname", "me", "runner"}


# ---- Discovery ----

def scan_dirs(path):
    with os.scandir(path) as it:
        return sorted(it, key=lambda e: e.name)


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                             & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def regular_document(path):
    info = os.lstat(path)
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise OSError(f"Expected a regular file, found a link or special file: {shown(path)}")


def has_skill(folder):
    try:
        regular_document(os.path.join(folder, "SKILL.md"))
    except FileNotFoundError:
        return False
    return True


def find_installed(root):
    """Inspect immediate children, including linked installations."""
    found, dangling = [], []
    for e in scan_dirs(root):
        if is_link(e.stat(follow_symlinks=False)) and not os.path.exists(e.path):
            dangling.append(e.path)
        elif e.is_dir() and has_skill(e.path):
            found.append(e.path)
    return found, dangling


def find_in_repo(root, depth=0):
    """Stop at skill boundaries. Skip nested directory links and test fixtures."""
    if has_skill(root):
        return [root]
    found = []
    if depth < MAX_DEPTH:
        for e in scan_dirs(root):
            hidden = e.name.startswith(".") and e.name not in AGENT_DIRS
            if not hidden and e.name not in SKIP_DIRS and e.is_dir(follow_symlinks=False) and not is_link(e.stat(follow_symlinks=False)):
                found += find_in_repo(e.path, depth + 1)
    return found


def cache_roots(path, depth=0):
    """Walk only the fixed cache layout. Do not enter linked version trees."""
    if depth == 4:
        yield path
        return
    for e in scan_dirs(path):
        if depth == 3 and e.name != "skills":
            continue
        info = e.stat(follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode) and not is_link(info):
            yield from cache_roots(e.path, depth + 1)


def codex_roots(home):
    """Return user, system and cache scopes separately from repository discovery."""
    home = Path(home).expanduser().absolute()
    if not home.is_dir():
        raise OSError(f"Not a Codex home: {shown(home)}")
    scopes = {home / "skills": "user", home / "skills/.system": "system"}
    if home == Path.home() / ".codex":
        scopes[Path.home() / ".agents/skills"] = "user"
    # Check each component before looking up its child.
    cache = home / "plugins/cache"
    for directory in (cache.parent, cache):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            break
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            break
    else:
        scopes.update({Path(p): "cache" for p in cache_roots(cache)})
    return {str(p): kind for p, kind in scopes.items() if p.is_dir()}


def path_key(path):
    return os.path.normcase(os.path.normpath(path))


def load_snapshot(filename):
    """Consume one skills/list cwd result, never launch a server or scan row paths."""
    data = json.loads(read(filename))
    if isinstance(data, dict) and "result" in data:
        data = data["result"]
    if isinstance(data, dict) and "data" in data:
        entries = data["data"]
        if not isinstance(entries, list) or len(entries) != 1:
            raise ValueError("Supply a skills/list result for exactly one working directory")
        data = entries[0]
    if not isinstance(data, dict) or data.get("errors") != [] or ("skills" in data and "rows" in data):
        raise ValueError("Expected one skills/list entry with an empty errors array")
    rows = data.get("skills", data.get("rows"))
    cwd = data.get("cwd")
    if not isinstance(rows, list) or not isinstance(cwd, str) or not Path(cwd).is_absolute() or "\0" in cwd:
        raise ValueError("Expected skills and an absolute cwd from this host")
    result = {}
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("enabled"), bool)
                or not isinstance(row.get("name"), str) or not row["name"].strip()
                or not isinstance(row.get("path"), str) or not Path(row["path"]).is_absolute()
                or "\0" in row["path"] or os.path.basename(row["path"]) != "SKILL.md"):
            raise ValueError("Expected an absolute SKILL.md path, a name and boolean enabled per row")
        key = path_key(row["path"])
        if key in result:
            raise ValueError("Ambiguous skills/list snapshot with duplicate paths")
        result[key] = row
    return shown(cwd), result


# ---- Frontmatter ----

def read(path):
    regular_document(path)
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise OSError(f"Invalid UTF-8 in {shown(path)}") from exc


def split_front(text):
    """Return the frontmatter or an issue code. Content starts on line two."""
    if not re.match(r"---[ \t]*(?:\n|$)", text):
        return None, "frontmatter-missing"
    m = re.match(r"---[ \t]*\n(.*?)^---[ \t]*$", text, re.S | re.M)
    return (m.group(1), None) if m else (None, "frontmatter-unclosed")


def fields(front):
    """Collect top-level keys, continuation lines and syntax issues with source lines."""
    out, bad, key = {}, [], None
    for i, line in enumerate(front.split("\n"), start=2):
        if re.match(r"[ ]*\t", line) and line.strip():
            bad.append(("Tab in frontmatter indentation", i))
        m = re.match(r"([A-Za-z_][\w-]*)[ \t]*:(?:[ \t]+(.*))?$", line)
        if m:
            key = m.group(1)
            if key in out:
                bad.append((f"Duplicate field {key} (previously on line {out[key][1]})", i))
            out[key] = (m.group(2) or "", i)
        elif key and (line[:1] in (" ", "\t") or line.startswith("- ")):
            out[key] = (out[key][0] + "\n" + line.strip(), out[key][1])
        elif line.strip() and not line.startswith("#"):
            bad.append((f"Expected a key and value, found {line.strip()[:40]!r}", i))
    return out, bad


# YAML 1.2 Core resolves these plain scalars as booleans or numbers.
BOOL_OR_NUMBER = re.compile(
    r"true|True|TRUE|false|False|FALSE|0o[0-7]+|0x[0-9a-fA-F]+|"
    r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|"
    r"[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)")


def scalar(raw, key):
    """Decode common YAML scalar forms and flag a limited set of syntax errors."""
    raw = raw.strip()
    if re.match(r"[>|][+-]?\d?[+-]?[ \t]*(?:#[^\n]*)?(?:\n|$)", raw):
        head, _, body = raw.partition("\n")
        return (body if head[0] == "|" else " ".join(body.split("\n"))).strip(), None
    for q, ok in (('"', r'"((?:[^"\\]|\\.)*)"'), ("'", r"'((?:[^']|'')*)'")):
        if raw[:1] == q:
            m = re.fullmatch(ok + r"[ \t]*(?:#.*)?", raw, re.S)
            if not m:
                return raw.strip(q), f"Unclosed or unescaped {q} in quoted value"
            value = m.group(1).replace('\\"', '"') if q == '"' else m.group(1).replace("''", "'")
            return " ".join(value.split("\n")), None
    plain = " ".join(re.split(r"(?:^|[ \t])#", line)[0].strip() for line in raw.split("\n")).strip()
    if plain in {"null", "Null", "NULL", "~"}:
        return "", None
    if key == "description" and BOOL_OR_NUMBER.fullmatch(plain):
        return None, "Expected a string. Quote boolean or numeric text."
    if raw.startswith("- ") or raw[:1] and raw[0] in ("%@`[{*&!" if key in TEXT_FIELDS else "%@`"):
        return plain, f"Unexpected initial character '{raw[0]}' in unquoted value"
    if raw[:1] not in ("[", "{") and re.search(r":(?:\s|$)", plain):
        return plain, "Quote a value containing a colon followed by whitespace or end of line"
    return plain, None


# ---- Markdown links and path hints ----

def blank(pattern, text):
    """Mask matches without moving line boundaries."""
    return re.sub(pattern, lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S | re.M)


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


QUOTE_MARKER = re.compile(r" {0,3}> ?")
LIST_ITEM = re.compile(r" {0,3}(?:[-*+]|([0-9]{1,9})[.)])(?: {1,4}(?! )|(?= {5})|$)")
FOOTNOTE = re.compile(r" {0,3}\[\^[^\]\s]+\]:")
RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,} *$")
SETEXT = re.compile(r" {0,3}(?:=+|-+) *")
HEADING = re.compile(r" {0,3}#{1,6}(?: |$)")
FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")
# A backslash keeps the next character from closing a label or title.
REFERENCE = re.compile(
    r""" {0,3}\[(?!\^)(?:[^\[\]\\]|\\.)+\]: *(?:<([^>]+)>|(\S+))"""
    r"""(?: +(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\((?:[^()\\]|\\.)*\)))? *""")
# Only complete tags are literal. A quoted attribute can contain both ">" and brackets.
ATTRIBUTE = r"""\s+[a-zA-Z_:][a-zA-Z0-9_.:-]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?"""
HTML_TAG = rf"<[A-Za-z][A-Za-z0-9-]*(?:{ATTRIBUTE})*\s*/?>"
HTML_SPECIAL = r"<!--(?:-?>|.*?-->)|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<![A-Za-z][^>]*>"
# Consume literals before counting brackets. Code delimiters must be equal, whole runs.
INLINE = re.compile(
    r"\\[!-/:-@\[-`{-~]|(`++).+?(?<!`)\1(?!`)|`+|"
    rf"{HTML_TAG}|{HTML_SPECIAL}|[\[\]]", re.S)
# Allow one level of balanced parentheses in unbracketed destinations.
DESTINATION = re.compile(r"\([ \t]*(?:<([^>\n]+)>|((?:[^()\s]|\([^()\s]*\))+))"
                         r"(?:[ \t]+[\"'][^\n]*?[\"'])?[ \t]*\)")
# CommonMark type 6 HTML blocks interrupt paragraphs and run up to a blank line.
HTML_BLOCK = re.compile(
    r" {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|"
    r"dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|"
    r"iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|"
    r"table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?= |/?>|$)", re.I)
COMMENT_END = re.compile("-->")
BLANK_LINE = re.compile(r"^ *$")


def literal_end(text):
    """Return the closing pattern when a literal block starts on this line."""
    if fence := FENCE.match(text):
        return re.compile(r"^ {0,3}" + fence[1] + fence[1][0] + "* *$")
    if re.match(r" {0,3}<!--", text):
        return COMMENT_END
    if HTML_BLOCK.match(text):
        return BLANK_LINE


def container_start(text, paragraph):
    """Return prefix length and continuation width (None for a quote)."""
    if match := QUOTE_MARKER.match(text):
        return match.end(), None
    if match := FOOTNOTE.match(text):
        return match.end(), 4
    if (match := LIST_ITEM.match(text)) and not RULE.match(text):
        # Only a nonempty bullet or an ordered list starting at 1 can interrupt prose.
        if paragraph and (int(match[1] or 1) != 1 or not text[match.end():].strip()):
            return None
        width = match.end() + (not match[0].endswith(" "))
        return width, width


def paragraph_continues(text, marker, underline):
    return (bool(text.strip()) and not marker and not underline
            and not (RULE.match(text) or HEADING.match(text) or literal_end(text)))


def link_targets(text):
    """Keep inline syntax within one Markdown block and retain source line numbers."""
    paragraph = []
    blocks = []  # Outermost first: None for a quote, otherwise the required indentation.
    end = None
    # A final blank line closes any pending paragraph.
    for n, line in enumerate((text + "\n").split("\n"), 1):
        s = line.expandtabs(4)
        pos = kept = 0
        for width in blocks:
            if width is None:
                marker = QUOTE_MARKER.match(s, pos)
                if not marker:
                    break
                pos = marker.end()
            elif s.startswith(" " * width, pos):
                pos += width
            elif s[pos:].strip():
                break
            kept += 1
        rest = s[pos:]
        left_container = kept < len(blocks)
        if left_container:
            end = None
        elif end:
            if end.search(rest):
                end = None
            continue
        marker = container_start(rest, bool(paragraph) and not left_container)
        if paragraph:
            # Lazy continuations can omit container prefixes until another block starts.
            underline = not left_container and SETEXT.fullmatch(rest)
            if paragraph_continues(rest, marker, underline):
                paragraph.append(rest)
                continue
            yield from inline_targets("\n".join(paragraph), n - len(paragraph))
            paragraph.clear()
            if underline:
                continue
        del blocks[kept:]
        while marker:
            length, width = marker
            blocks.append(width)
            rest = rest[length:]
            marker = container_start(rest, False)
        if not rest.strip() or rest.startswith("    ") or RULE.match(rest):
            continue
        if end := literal_end(rest):
            if end is COMMENT_END and end.search(rest):
                end = None
        elif ref := REFERENCE.fullmatch(rest):
            yield ref[1] or ref[2], n
        elif HEADING.match(rest):
            yield from inline_targets(rest, n)
        else:
            paragraph.append(rest)


def inline_targets(text, first_line):
    pos = depth = 0
    while token := INLINE.search(text, pos):
        pos = token.end()
        if token[0] == "[":
            depth += 1
        elif token[0] == "]" and depth:
            depth -= 1
            if link := DESTINATION.match(text, pos):
                yield link[1] or link[2], first_line + text.count("\n", 0, token.start())
                pos = link.end()


def broken_links(path):
    for target, line in link_targets(read(path)):
        if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:|[#/~]", target) or re.search(r"[{}<>$*…]|\.\.\.", target):
            continue
        rel = unquote(re.split(r"[#?]", target)[0])
        if rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
            continue
        if re.search(r"[./]", rel) and not os.path.exists(os.path.join(os.path.dirname(path), rel)):
            yield target, line


HOME = r"(?:~|\$HOME|\$\{HOME\}|/Users/[\w.-]+|/home/[\w.-]+)"
REST = r"([A-Za-z0-9_./-]*)(?![^\x00-\x7f<{*$])"  # Avoid matching truncated paths.
SKILL_REF = re.compile(HOME + r"/\.(?:claude|agents|codex|cursor)/skills/([A-Za-z0-9_.-]+)" + r"(?:/" + REST + r")?(?![\w<{*$])")
SKILL_PREFIX = r'(?:\./|(?:<[^>\n]*(?:skill|스킬)[^>\n]*>|\$\{?\w*SKILL\w*\}?)"?/)'
OWN_REF = re.compile(
    r"""(?:(?<![\w/.~}>$*"'-])(?P<quote>["'])?|(?<![\w/.])(?=\./|<|\$))"""
    rf"(?P<root>{SKILL_PREFIX})?"
    r"(?P<path>(?:scripts|references|assets)/(?(quote)[\w./ ()-]+|[A-Za-z0-9_./-]*[A-Za-z0-9_-])\.[a-z0-9]{1,5})"
    r"(?(quote)(?P=quote)|(?![\w/*<{$]))", re.I)
COMMAND = re.compile(
    r"(?i)(?<![\w.-])(?:python(?:3(?:\.\d+)?)?|py|node|bash|sh|pwsh|powershell|ruby|run|execute)"
    r"(?:\.exe)?(?:[ \t]+(?:-X[ \t]+\w+|-[\w.=-]+))*[ \t]+\x60?$"
    r"|[ \t]--(?:input|config|file)(?:=|[ \t]+)$")
OUTPUT_ARG = re.compile(r"(?:^|\s)(?:--out(?:put)?|-o)(?:=|[ \t]+)$")
LABELED_SAMPLE = re.compile(r"(?i)^\s*(?:[-*+]\s+)?(?:\*\*)?examples?:(?!.*[.!?;]\s)")
SKILL_DIR = re.compile(r"(?i)\x60?[ \t]+from (?:this |the )?skill (?:root|directory)\b")
APP_DIR = re.compile(r"(?i)\x60?[ \t]+from (?:the )?(?:app|project|working) directory\b")
ABS_REF = re.compile(r"(?<![\w/.:])/(?:Users|home)/([A-Za-z0-9_.-]+)(/[A-Za-z0-9_./-]*)?")


def plugin_root(folder):
    root = Path(folder).absolute().parent
    if root.name == "skills" and (root.parent / ".codex-plugin/plugin.json").is_file():
        return root.parent
    return None


def path_context(text):
    """Mask comments and documentation samples while retaining runnable shell examples."""
    text = blank(r"<!--.*?(?:-->|\Z)", text)
    return blank(r"^[ \t]*(\x60{3,}|~{3,})[ \t]*(?:markdown|md)[ \t]*\n.*?^[ \t]*\1[ \t]*$", text)


# Bind a labeled sample tree to just its explanatory paragraph.
EXAMPLE_TREE = re.compile(
    r"(?im)^(?:for example[,:]|example:)[^\n]*\n\s*(\x60{3,}|~{3,})(?:text)?[ \t]*\n"
    r"([\w.-]+/\n(?:[^\n]+\n)+?)\1[ \t]*\n(?:[ \t]*\n)*")
TEXT_LINE = re.compile(r"^.*", re.M)
TREE_ENTRY = re.compile(r"([ |│├└─\x60+-]+)([\w.-]+/?)\s*$")
RESOURCE_NOUN = re.compile(r"(?i)\x60 (?:helper|guide)\b")


def explanatory_lines(text, start):
    """Keep source offsets even when expanding tabs to identify Markdown blocks."""
    lines = []
    for line in TEXT_LINE.finditer(text, start):
        body = line[0].expandtabs(4)
        first = line.start() == start
        if first and (body.startswith("    ") or REFERENCE.fullmatch(body)):
            break
        if SETEXT.fullmatch(body):
            # The underline makes the entire preceding block a heading, not an explanation.
            return []
        if not paragraph_continues(body, container_start(body, not first), False):
            break
        lines.append(line)
    return lines


def example_paths(text):
    examples = set()
    for match in EXAMPLE_TREE.finditer(text):
        files, stack = set(), []
        for row in match[2].splitlines()[1:]:
            entry = TREE_ENTRY.fullmatch(row)
            if not entry:
                break
            indent, name = entry.groups()
            while stack and stack[-1][0] >= len(indent):
                stack.pop()
            if name.endswith("/"):
                stack.append((len(indent), name))
            else:
                files.add("".join(part for _, part in stack) + name)
        else:
            for line in explanatory_lines(text, match.end()):
                for ref in re.finditer(r"\x60([^\x60]+)\x60", line[0]):
                    if ref[1] in files:
                        examples.add(line.start() + ref.start(1))
    return examples


# A later, stronger reference replaces a tentative location for the same owner and path.
EXAMPLE, WORKDIR, PROSE, RUN, LOCAL = range(5)


def local_paths(text, skill_dir, by_folder, plugin):
    normalized = text.replace("\\", "/")
    examples = example_paths(text)
    attributed = set()
    paths = {}

    def record(root, rel, rank, pos):
        key = (root, rel)
        if key not in paths or rank > paths[key][0]:
            paths[key] = rank, pos

    if plugin:
        for m in re.finditer(r"(?i)(?<![\w./])(?:\.\./\.\.|<plugin[ -]root>)/"
                             r"((?:scripts|references|assets)/[\w./-]+\.\w+)", normalized):
            rel = m[1].rstrip(".")
            if ".." not in rel.split("/"):
                attributed.add(rel)
                record(plugin, rel, LOCAL, m.start())

    for m in OWN_REF.finditer(normalized):
        rel = m["path"]
        prefix = text[text.rfind("\n", 0, m.start()) + 1:m.start()]
        if re.search(r"\](?:\(|:)[ \t]*<?$", prefix):
            continue
        if OUTPUT_ARG.search(prefix):
            continue
        if m["root"]:
            record(skill_dir, rel, LOCAL, m.start())
            continue
        command = COMMAND.search(prefix)
        if m["quote"] and not command and not APP_DIR.match(text, m.end()):
            continue
        if not command:
            if LABELED_SAMPLE.match(prefix):
                continue
            if re.search(r"(?i)\b(?:copy|copying|write|save|export)\b[^\n]*\bto\s*[\x60'\" ]*$", prefix):
                continue
            if rel.startswith("assets/") and re.search(r"(?i)\bgenerated (?:directory|folder) contains\b", prefix):
                continue
        if plugin and (re.search(r"(?i)\bskill (?:root|directory)\b[^.]*$", prefix)
                       or SKILL_DIR.match(text, m.end())):
            record(skill_dir, rel, LOCAL, m.start())
            continue
        if plugin and (rel in attributed or re.search(r"(?i)\bplugin root\b[^.]*$", prefix)):
            attributed.add(rel)
            record(plugin, rel, PROSE, m.start())
            continue
        owner = re.search(r"(?:^|\s)/([\w.-]+?)(?:의|'s)?[ \t]+\x60?$", prefix)
        if owner and any(os.path.isfile(os.path.join(p, rel)) for p in by_folder.get(owner[1], [])):
            continue
        if rel.startswith("assets/") and not os.path.isdir(os.path.join(skill_dir, "assets")):
            # Bare asset commands can use shared plugin assets. Explicit local paths never do.
            if not command or (plugin and (plugin / rel).is_file()):
                continue
        if APP_DIR.match(text, m.end()):
            rank = WORKDIR
        elif command:
            rank = RUN
        elif m.start() in examples or (
                re.search(r"(?i)\bmay (?:justify|need) an? \x60$", prefix)
                and RESOURCE_NOUN.match(text, m.end())):
            rank = EXAMPLE
        else:
            rank = PROSE
        record(skill_dir, rel, rank, m.start())

    for (root, rel), (rank, pos) in paths.items():
        if os.path.isfile(os.path.join(root, rel)):
            continue
        line = line_of(text, pos)
        if rank == EXAMPLE:
            yield "path-example", f"Illustrative resource: {rel}", line
        elif rank == WORKDIR:
            yield "stale-path", f"Check the app directory or project working directory for: {rel}", line
        else:
            owner = "plugin" if root == plugin else "local"
            yield "stale-path", f"Missing {owner} file: {rel}", line


def stale_paths(text, skill_dir, by_folder, repo_mode, plugin):
    text = path_context(text)
    yield from local_paths(text, skill_dir, by_folder, plugin)
    covered = []
    for m in SKILL_REF.finditer(text):
        name, rest = m.group(1).rstrip("."), (m.group(2) or "").rstrip(".")
        covered.append(m.span())
        targets = [os.path.join(p, rest) for p in by_folder.get(name, [])]
        if not targets and not repo_mode:
            targets = [os.path.expanduser(os.path.expandvars(m.group(0).rstrip(".")))]
        if targets and not any(os.path.exists(t) for t in targets):
            yield "stale-path", f"Missing skill path: {tilde(m.group(0))}", line_of(text, m.start())
    for m in ABS_REF.finditer(text):
        if any(a <= m.start() < b for a, b in covered) and not repo_mode:
            continue
        if repo_mode:
            if m.group(1).lower() not in SAMPLE_USERS:
                yield "abs-path", "Machine-specific absolute home path", line_of(text, m.start())
        elif m.group(1).lower() not in SAMPLE_USERS and text[m.end():m.end() + 1].isascii() \
                and not os.path.exists(m.group(0).rstrip(".")):
            yield "stale-path", f"Missing path: {tilde(m.group(0))}", line_of(text, m.start())
    if repo_mode:
        for m in re.finditer(r"(?i)(?<![\w/])[a-z]:[\\/]users[\\/]([\w.-]+)[\\/]", text):
            if m[1].lower() not in SAMPLE_USERS:
                yield "abs-path", "Machine-specific Windows home path", line_of(text, m.start())


def triggers(desc):
    """Collect normalized quoted phrases only."""
    found = re.findall(r"(?:^|(?<=[\s(\[,/·:;|]))(?:'([^'\n]{2,40})'|\"([^\"\n]{2,40})\")(?![A-Za-z0-9])", desc)
    found += [(x, "") for x in re.findall(r"“([^”\n]{2,40})”|‘([^’\n]{2,40})’|「([^」\n]{2,40})」", desc) for x in x if x]
    return {" ".join((a or b).split()).strip(" .,!?").casefold() for a, b in found} - {""}


# ---- Checks ----

def tilde(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def shown(path):
    try:
        rel = os.path.relpath(path)
    except ValueError:  # Different Windows volumes.
        return tilde(os.path.abspath(path))
    return rel if not rel.startswith("..") else tilde(os.path.abspath(path))


def issue(code, level, path, line, message):
    return dict(code=code, level=level, file=shown(path), line=line, message=message)


TEST_FILE = re.compile(r"(?:test_.+\.py|.+_test\.(?:py|go)|.+\.(?:spec|test)\.[cm]?[jt]sx?)$", re.I)
EXTENSIONS = {"user-invocable", "argument-hint", "disable-model-invocation", "when_to_use"}


def codex_metadata(folder, rec, add):
    """Read direct block keys only. Unrecognized policy syntax stays unknown."""
    path = Path(folder) / "agents/openai.yaml"
    rec["allow_implicit_invocation"] = None
    if not os.path.lexists(path.parent) or is_link(os.lstat(path.parent)) or not os.path.lexists(path):
        return
    section, indent = None, None
    for n, line in enumerate(read(path).splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            m = re.fullmatch(r"(policy|interface):\s*(?:#.*)?", line)
            section, indent = m[1] if m else None, None
        elif section:
            depth = len(line) - len(line.lstrip())
            if indent is None:
                indent = depth
            if depth != indent:
                continue
            key, _, value = line.strip().partition(":")
            if section == "policy" and key == "allow_implicit_invocation":
                flag = re.split(r"\s+#", value.strip(), maxsplit=1)[0].lower()
                if flag in {"true", "false"}:
                    rec[key] = flag == "true"
                else:
                    add("policy-value", "warning", n, "Expected a boolean invocation policy", str(path))
            if section == "interface" and key in {"icon_small", "icon_large"}:
                icon = re.split(r"\s+#", value.strip(), maxsplit=1)[0].strip("'\"")
                if re.match(r"^(?:\./)?assets/[^{}$]+$", icon) and not (Path(folder) / icon).is_file():
                    add("missing-icon", "error", n, f"Missing {key} file: {icon}", str(path))


def check(skill_dir, locations, by_folder, repo_mode, allow_names, source=None):
    path, issues = os.path.join(skill_dir, "SKILL.md"), []
    folder = os.path.basename(os.path.abspath(locations[0]))

    def add(code, level, line, message, file=path):
        issues.append(issue(code, level, file, line, message))

    text = read(path)
    plugin = plugin_root(skill_dir)
    rec = dict(name=folder, folder=folder, path=shown(skill_dir), locations=[shown(p) for p in locations], invocable=True,
               desc_chars=0, has_scripts=os.path.isdir(os.path.join(skill_dir, "scripts")),
               has_tests=os.path.isdir(os.path.join(skill_dir, "tests")), triggers=set())
    if source:
        rec.update(source=source, extensions=[])
        codex_metadata(skill_dir, rec, add)
    front, problem = split_front(text)
    if front is None:
        add(problem, "error", 1, "Missing opening ---" if problem == "frontmatter-missing" else "Missing closing ---")
    else:
        found, bad = fields(front)
        for message, line in bad:
            add("frontmatter-yaml", "error", line, message)
        values = {}
        for key, (raw, line) in found.items():
            first, newline, _ = raw.partition("\n")
            nested = newline and (not first.strip() or first.lstrip().startswith("#"))
            if nested and key not in TEXT_FIELDS:
                continue
            values[key], problem = scalar(raw, key)
            if problem:
                add("frontmatter-yaml", "error", line, f"{key}: {problem}")
        for key in found.keys() - SPEC_FIELDS:
            if source and key in EXTENSIONS:
                rec["extensions"].append(key)
                continue
            add("field-unknown", "warning", found[key][1], f"Nonstandard field {key}. Check host support.")
        if source:
            rec["extensions"].sort()
        at = lambda key: found[key][1] if key in found else 1
        name, desc = values.get("name", ""), values.get("description", "")
        if not name.strip():
            add("name-missing", "error", at("name"), "Missing or blank name")
        else:
            rec["name"] = name
            convention = "warning" if source == "cache" else "error"
            if name not in allow_names and (len(name) > NAME_LIMIT or not NAME_RE.fullmatch(name)):
                add("name-format", convention, at("name"), f"Expected 1-{NAME_LIMIT} lowercase letters or digits with single hyphen separators: {name}")
            for loc in locations:
                if os.path.basename(os.path.abspath(loc)) != name:
                    actual = os.path.basename(os.path.abspath(loc))
                    add("name-folder", convention, at("name"), f"Name {name} differs from folder {actual}")
        if desc is None:  # Already reported a type error. Exclude it from the character count.
            desc = ""
        elif not desc.strip():
            add("description-missing", "error", at("description"), "Missing or blank description")
        elif len(desc) > DESC_LIMIT:
            add("description-length", "error", at("description"), f"Description has {len(desc)} characters (limit {DESC_LIMIT})")
        if len(values.get("compatibility", "")) > COMPAT_LIMIT:
            length = len(values["compatibility"])
            add("compatibility-length", "error", at("compatibility"), f"Compatibility has {length} characters (limit {COMPAT_LIMIT})")
        rec["invocable"] = values.get("disable-model-invocation", "").lower() != "true"
        rec["desc_chars"] = len(desc) + len(values.get("when_to_use", ""))
        rec["triggers"] = triggers(desc)
    for code, message, line in stale_paths(text, skill_dir, by_folder, repo_mode, plugin):
        add(code, "info" if code == "path-example" else "warning", line, message)

    def scan_error(error):
        raise error

    for base, dirs, files in os.walk(skill_dir, onerror=scan_error):
        if not rec["has_tests"]:
            rec["has_tests"] = any(TEST_FILE.fullmatch(f) and stat.S_ISREG(os.lstat(os.path.join(base, f)).st_mode)
                                   for f in files)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                         and not is_link(os.lstat(os.path.join(base, d))))
        for f in sorted(files):
            if f.lower().endswith(".md"):
                for target, line in broken_links(os.path.join(base, f)):
                    add("broken-link", "error", line, f"Missing link target: {target}", os.path.join(base, f))
    return rec, issues


def config_findings(home):
    """Validate skill selectors and audit path overrides. Never read the target or expand foreign paths."""
    path = Path(home).expanduser().absolute() / "config.toml"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if is_link(info):
        yield issue("config-skipped", "info", path, 0, "Linked config was not inspected")
        return
    try:
        config = tomllib.loads(read(path))
    except tomllib.TOMLDecodeError:
        raise ValueError(f"Invalid TOML in {shown(path)}") from None
    section = config.get("skills", {})
    entries = section.get("config", []) if isinstance(section, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError(f"Expected skills.config tables in {shown(path)}")
    seen = {}
    for index, entry in enumerate(entries, 1):
        label = f"skills.config entry {index}"
        selectors = entry.keys() & {"path", "name"}
        if len(selectors) != 1:
            yield issue("config-invalid", "warning", path, 0, f"{label} needs exactly one of path or name")
            continue
        selector, = selectors
        raw, enabled = entry[selector], entry.get("enabled")
        if not isinstance(raw, str) or not raw.strip() or "\0" in raw or not isinstance(enabled, bool):
            yield issue("config-invalid", "warning", path, 0, f"{label} needs a nonempty {selector} and boolean enabled")
            continue
        if selector == "name":
            continue
        key = path_key(raw)
        if key in seen:
            first, previous = seen[key]
            if enabled == previous:
                yield issue("config-duplicate", "info", path, 0, f"{label} repeats entry {first}")
            else:
                yield issue("config-conflict", "warning", path, 0, f"{label} conflicts with entry {first}")
            continue
        seen[key] = index, enabled
        target = Path(raw)
        level = "warning" if enabled else "info"
        if raw.startswith(("//", "\\\\")) or not target.is_absolute():
            foreign = (raw.startswith("/") and not raw.startswith("//") if os.name == "nt"
                       else bool(re.match(r"^[a-zA-Z]:[\\/]", raw)))
            if foreign:
                yield issue("config-foreign", level, path, 0, f"{label} uses a foreign absolute path")
            else:
                yield issue("config-skipped", "info", path, 0, f"{label} uses a relative or network path")
            continue
        if not target.is_file():
            yield issue("config-missing", level, path, 0, f"{label} has no file at {shown(raw)}")


def annotate_registration(rec, findings, enabled):
    """Keep cache convention warnings unless the loader confirms a case-only difference."""
    for finding in findings:
        finding["registration"] = rec["registration"]
    name, folder, registered = rec["name"], rec["folder"], rec["registered_name"]
    if (rec["source"] != "cache" or rec["registration"] != "enabled"
            or len(rec["locations"]) != 1 or enabled[registered] != 1
            or registered != f"{rec['plugin']}:{name}" or not name.isascii()
            or name == folder or name.lower() != folder
            or len(folder) > NAME_LIMIT or not NAME_RE.fullmatch(folder)):
        return
    findings[:] = [i for i in findings if i["code"] != "name-format"]
    for finding in findings:
        if finding["code"] == "name-folder":
            finding.update(code="name-case", level="info",
                           message=f"Registered {registered} uses {name} in folder {folder}")


def registration_summary(snapshot, skills, places, issues):
    if snapshot is None:
        return None
    cwd, rows = snapshot
    counts = dict(enabled=0, disabled=0, unlisted=0)
    active = {}
    for real, rec in skills.items():
        keys = {path_key(os.path.join(p, "SKILL.md")) for p in [real, *places[real]]}
        matches = [rows[key] for key in keys if key in rows]
        if len(matches) > 1:
            raise ValueError(f"Multiple skills/list paths for the same package: {shown(real)}")
        row = matches[0] if matches else None
        status = "unlisted" if row is None else ("enabled" if row["enabled"] else "disabled")
        rec.update(registration=status, registered_name=row["name"] if row else None)
        counts[status] += 1
        if status == "enabled":
            active.setdefault(row["name"], []).append(real)
    for name, paths in active.items():
        if len(paths) > 1:
            issues.append(issue("registered-duplicate", "warning", os.path.join(paths[0], "SKILL.md"), 1,
                                f"Multiple enabled paths for {name}: " + ", ".join(map(shown, paths))))
    return dict(cwd=cwd, counts=counts, unmatched_rows=len(rows) - counts["enabled"] - counts["disabled"])


def lint(roots, repo_mode, allow_names, require_each=False, scopes=None, snapshot=None, codex_home=None):
    issues, places, per_root = [], {}, []
    for root in roots:
        found, dangling = (find_in_repo(root), []) if repo_mode else find_installed(root)
        if (repo_mode or require_each) and not found and not dangling:
            raise OSError(f"No SKILL.md found under {shown(root)}")
        for p in dangling:
            issues.append(issue("dangling-symlink", "error", p, 0, f"Dangling link: {tilde(os.readlink(p))}"))
        reals = set()
        for p in found:
            real = os.path.realpath(p)
            places.setdefault(real, []).append(p)
            reals.add(real)
        per_root.append((root, reals))
    if codex_home:
        if not places and not issues:
            raise ValueError("No skill folders found")
        issues.extend(config_findings(codex_home))
    by_folder = {}
    for p in (p for locs in places.values() for p in locs):
        by_folder.setdefault(os.path.basename(p), []).append(p)
    skills, package_issues = {}, {}
    for real, locs in places.items():
        source = scopes[os.path.dirname(locs[0])] if scopes else None
        rec, found = check(locs[0], locs, by_folder, repo_mode, allow_names, source)
        skills[real] = rec
        package_issues[real] = found

    registration = registration_summary(snapshot, skills, places, issues)
    enabled = Counter(row["name"] for row in snapshot[1].values() if row["enabled"]) if snapshot else None
    by_name, by_phrase, cached = {}, {}, {}
    for real, s in skills.items():
        if s.get("source") == "cache":
            version = Path(places[real][0]).parents[1]
            s.update(plugin=version.parent.name, version=version.name, marketplace=version.parents[1].name)
            cached.setdefault((s["plugin"], s["name"]), []).append(s["path"])
            # Two packages in one version can still conflict.
            by_name.setdefault((version, s["name"]), []).append(real)
        else:
            by_name.setdefault((None, s["name"]), []).append(real)
        if snapshot:
            annotate_registration(s, package_issues[real], enabled)
            if s["registration"] != "enabled" or s["allow_implicit_invocation"] is False:
                continue
            trigger_name = s["registered_name"]
        else:
            if not s["invocable"] or s.get("source") == "cache" or s.get("allow_implicit_invocation") is False:
                continue
            trigger_name = s["name"]
        for phrase in s["triggers"]:
            by_phrase.setdefault(phrase, {})[trigger_name] = real
    for findings in package_issues.values():
        issues.extend(findings)
    for (_, name), group in by_name.items():
        if len(group) > 1:
            same = len({read(os.path.join(real, "SKILL.md")) for real in group}) == 1
            issues.append(issue("name-duplicate", "error" if repo_mode else "warning", os.path.join(group[0], "SKILL.md"), 1,
                                f"Duplicate name {name} in {len(group)} locations, SKILL.md text {'identical' if same else 'differs'}: "
                                + ", ".join(skills[k]["path"] for k in group)))
    overlaps = [dict(phrase=p, skills=sorted(n)) for p, n in sorted(by_phrase.items()) if len(n) > 1]
    for o in overlaps:
        first = by_phrase[o["phrase"]][o["skills"][0]]
        issues.append(issue("trigger-overlap", "warning", os.path.join(first, "SKILL.md"), 1,
                            f"Shared quoted phrase '{o['phrase']}': {', '.join(o['skills'])}"))

    issues.sort(key=lambda i: (i["level"] != "error", i["file"], i["line"], i["code"]))
    notes = [i for i in issues if i["level"] == "info"]
    issues = [i for i in issues if i["level"] != "info"]
    on = [s for s in skills.values() if s["invocable"]]
    result = dict(
        schema=1, mode="root" if repo_mode else "installed", skills=len(skills), invocable=len(on),
        desc_chars_invocable=sum(s["desc_chars"] for s in on),
        roots=[dict(path=shown(r), skills=len(reals), invocable=sum(skills[x]["invocable"] for x in reals),
                    desc_chars_invocable=sum(skills[x]["desc_chars"] for x in reals if skills[x]["invocable"])) for r, reals in per_root],
        longest=[dict(name=s["name"], desc_chars=s["desc_chars"]) for s in sorted(on, key=lambda s: (-s["desc_chars"], s["name"]))[:5]],
        scripts_without_tests=sorted({s["name"] for s in skills.values() if s["has_scripts"] and not s["has_tests"]}),
        trigger_overlaps=overlaps,
        counts={lv: sum(i["level"] == lv for i in issues) for lv in ("error", "warning")},
        issues=issues,
        items=sorted(({k: v for k, v in s.items() if k != "triggers"} for s in skills.values()), key=lambda s: (s["name"], s["path"])))
    if notes:
        result["notes"] = notes
    if scopes is not None:
        versions = [dict(plugin=p, name=n, paths=paths) for (p, n), paths in sorted(cached.items())
                    if len({Path(x).parents[1] for x in paths}) > 1]
        result.update(mode="codex", registration=registration, cache_versions=versions,
                      sources=dict(Counter(s["source"] for s in skills.values())))
    return result


def report(r):
    out = [f"Skills {r['skills']} | Errors {r['counts']['error']} | Warnings {r['counts']['warning']}", "",
           f"[Description estimate] {r['invocable']} candidates, {r['desc_chars_invocable']:,} characters"]
    if r["mode"] == "codex":
        reg = r["registration"]
        sources = ", ".join(f"{v} {k}" for k, v in r["sources"].items())
        out[2:] = [f"[Files] {sources} | Multi-version cache groups: {len(r['cache_versions'])}",
                   f"[Registration at {reg['cwd']}] " + ", ".join(f"{v} {k}" for k, v in reg["counts"].items())
                   + f" | Unmatched rows: {reg['unmatched_rows']}"
                   if reg else "[Registration] Unknown. No skills/list snapshot supplied.",
                   f"[Policy] Explicit-only declarations: {sum(x['allow_implicit_invocation'] is False for x in r['items'])}",
                   "[Static description estimate across all copies]"]
    out += [f"  {x['path']}: {x['skills']} skills, {x['invocable']} candidates, {x['desc_chars_invocable']:,} characters"
            for x in r["roots"]]
    out.append("  Longest: " + (", ".join(f"{x['name']} ({x['desc_chars']:,})" for x in r["longest"]) or "none"))
    if r["scripts_without_tests"]:
        out.append("[Scripts without detected test layout] " + ", ".join(r["scripts_without_tests"]))
    for level, title in (("error", "Errors"), ("warning", "Warnings"), ("info", "Notes")):
        rows = r.get("notes", []) if level == "info" else [i for i in r["issues"] if i["level"] == level]
        if rows:
            out += ["", f"[{title} {len(rows)}]"]
            for i in rows:
                state = f"[{i['registration']}] " if "registration" in i else ""
                out.append(f"  {state}{i['file']}:{i['line']} {i['code']}: {i['message']}")
    return "\n".join(out)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--root", action="append", help="Scan a skill or repository recursively (repeatable)")
    scope.add_argument("--installed-root", action="append", help="Scan immediate installed skills, including linked folders (repeatable)")
    scope.add_argument("--codex-home", metavar="DIR", help="Inventory Codex user, system and plugin cache packages")
    ap.add_argument("--codex-list", metavar="FILE", help="Match one local skills/list snapshot by path with --codex-home")
    ap.add_argument("--json", action="store_true", help="Print the report as JSON")
    ap.add_argument("--fail-on", choices=["error", "warning", "never"], default="error", help="Exit threshold (default error)")
    ap.add_argument("--allow-name", action="append", default=[], metavar="NAME",
                    help="Exempt only this exact name from name-format (repeatable)")
    a = ap.parse_args(argv)
    if a.codex_home == "" or a.codex_list == "":
        ap.error("Supply a nonempty Codex path")
    if a.codex_list and not a.codex_home:
        ap.error("--codex-list requires --codex-home")
    roots, seen = [], set()
    explicit = a.root or a.installed_root
    for r in ([] if a.codex_home else explicit or installed_roots()):
        path = os.path.expanduser(r)
        if os.path.isdir(path):
            if os.path.realpath(path) not in seen:
                seen.add(os.path.realpath(path))
                roots.append(path)
        elif explicit:
            print(f"Not a directory: {r}", file=sys.stderr)
            return 2
    try:
        scopes = codex_roots(a.codex_home) if a.codex_home else None
        snapshot = load_snapshot(a.codex_list) if a.codex_list else None
        result = lint(scopes if scopes is not None else roots, bool(a.root), set(a.allow_name),
                      require_each=bool(explicit), scopes=scopes, snapshot=snapshot, codex_home=a.codex_home)
    except (OSError, ValueError) as exc:
        print(f"Scan incomplete: {exc}", file=sys.stderr)
        return 2
    if not result["skills"] and not result["issues"]:
        print("No skill folders found", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1) if a.json else report(result))
    worst = result["counts"]["error"] + (result["counts"]["warning"] if a.fail_on == "warning" else 0)
    return 1 if a.fail_on != "never" and worst else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
