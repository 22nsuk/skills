#!/usr/bin/env python3
"""Check every skill and mod folder in this collection, then run the tests each one declares.

A skill is a folder under skills/ with a SKILL.md; its tests/ folder runs under unittest.
A mod is a Claude Code plugin folder under mods/ whose hooks/hooks.json lists the modules
it loads. A mod declares the tests this script runs in its own files: the "test" and
"test:mutations" scripts of its package.json (run with npm, so Node.js must be installed)
and tools/test_*.py (run under unittest). Tests that need the claude CLI are never run
here, so a mod with neither of those files gets only its layout checked.
Standard library only.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
MODS = ROOT / "mods"
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MOD_SCRIPTS = ("test", "test:mutations")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
TAP_FAILURE = re.compile(r"not ok \d+ - (.*)")
SPEC_FAILURE = re.compile(r"✖ (.*) \(\d+(?:\.\d+)?ms\)")  # U+2716, the spec reporter's failure mark


def run(label, command, folder):
    """Run one test command, after a `run` line that names it.

    The command's own output is captured and reported only when it ends, so if a test never
    ends and CI's job limit stops this script, that line is what shows where it stopped.
    """
    print(f"run   {label}", flush=True)
    return subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")


def frontmatter(text):
    """The top-level `key: value` pairs between the first two --- lines, or None without such a block."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((index for index, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if end is None:
        return None
    pairs = (line.partition(":") for line in lines[1:end])
    return {key: value.strip() for key, _, value in pairs if key and not key[0].isspace() and not key.startswith("#")}


def check(folder, readme):
    problems = []
    skill = folder / "SKILL.md"
    if not NAME.fullmatch(folder.name):
        problems.append("folder name must be lowercase words joined by hyphens")
    if not skill.is_file():
        return problems + ["SKILL.md is missing"]
    fields = frontmatter(skill.read_text(encoding="utf-8"))
    if fields is None:
        return problems + ["SKILL.md must start with a --- frontmatter block"]
    if fields.get("name") != folder.name:
        problems.append(f"frontmatter name is {fields.get('name')!r}, expected {folder.name!r}")
    if not fields.get("description"):
        problems.append("frontmatter description is missing")
    if f"skills/{folder.name}/" not in readme:
        problems.append("not listed in the root README.md table")
    for link in folder.rglob("*"):
        if link.is_symlink():
            problems.append(f"{link.relative_to(folder).as_posix()} is a link; skills are copied as plain files")
    return problems


def check_mod(folder, readme):
    problems = []
    if not NAME.fullmatch(folder.name):
        problems.append("folder name must be lowercase words joined by hyphens")
    if f"mods/{folder.name}/" not in readme:
        problems.append("not listed in the root README.md")
    if not any(folder.iterdir()):
        return problems + ["folder is empty; a submodule needs: git submodule update --init"]
    manifest = folder / ".claude-plugin" / "plugin.json"
    if not manifest.is_file():
        return problems + [".claude-plugin/plugin.json is missing"]
    try:
        fields = json.loads(manifest.read_text(encoding="utf-8"))
    except ValueError as error:
        return problems + [f".claude-plugin/plugin.json is not valid JSON: {error}"]
    if not isinstance(fields, dict):
        return problems + [".claude-plugin/plugin.json must be a JSON object"]
    if fields.get("name") != folder.name:
        problems.append(f"plugin name is {fields.get('name')!r}, expected {folder.name!r}")
    for key in ("version", "description"):
        if not fields.get(key):
            problems.append(f"plugin {key} is missing")
    hooks = folder / "hooks" / "hooks.json"
    try:
        modules = json.loads(hooks.read_text(encoding="utf-8")).get("modules")
    except (OSError, ValueError, AttributeError):
        modules = None
    if not isinstance(modules, list) or not modules:
        problems.append("hooks/hooks.json must list the modules the mod loads")
    else:
        for module in modules:
            if not isinstance(module, str) or not (hooks.parent / module).is_file():
                problems.append(f"hooks/hooks.json lists {module!r}, which is not a file under hooks/")
    return problems


def summary(output):
    """What a passing npm script reported: node's pass count if it printed one, else its last line.

    npm's output starts with its own `> package@version script` and `> command` lines; they are
    not the script's output, so a script that printed nothing does not get the command as its summary.
    """
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    while lines and lines[0].startswith("> "):
        lines.pop(0)
    counts = [line for line in lines if re.fullmatch(r"\S+ pass \d+", line)]
    return (counts or lines or ["passed with no output"])[-1]


def failing_tests(output):
    """The top-level tests a `node --test` run reported as failed, by name, in the order seen.

    Off a terminal Node 22 writes TAP (`not ok 3 - name`) and Node 23 and later write spec
    (`✖ name (1.2ms)`). Indented lines are subtests, or in the mutation runner's output the
    mutations it detected, so only lines at the margin count. Spec ends with a "failing tests:"
    list that repeats each failure, subtests too, at the margin, so reading stops there.
    """
    names = []
    for line in output.splitlines():
        line = ANSI.sub("", line).rstrip()
        if line == "✖ failing tests:":
            break
        match = TAP_FAILURE.fullmatch(line) or SPEC_FAILURE.fullmatch(line)
        if match:
            names.append(match.group(1))
    return list(dict.fromkeys(names))


def npm_failure(name, done):
    """A failed npm script's report: node's failing tests by name, then the end of its output.

    The end of a long log can hold only a failure's details and npm's own error lines, so the
    heading names what failed.
    """
    failing = failing_tests(done.stdout)
    shown = "; ".join(failing[:5]) + (f"; {len(failing) - 5} more" if len(failing) > 5 else "")
    heading = f"npm run {name} failed" + (f" ({len(failing)} failing: {shown})" if failing else "")
    return heading + ":\n" + (done.stdout + done.stderr).strip()[-3000:]


def mod_tests(folder):
    """Run the tests a mod declares; return (one line per passing run, problems).

    Node tests are the package.json scripts named in MOD_SCRIPTS, Python tests are
    tools/test_*.py. A mod that declares neither gets two empty lists.
    """
    passed, problems = [], []
    scripts = {}
    package = folder / "package.json"
    if package.is_file():
        try:
            # npm reads a package.json that starts with a UTF-8 byte order mark, so this does too.
            fields = json.loads(package.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            problems.append(f"package.json is not valid JSON: {error}")
        else:
            if not isinstance(fields, dict):
                problems.append("package.json must be a JSON object")
            elif not isinstance(fields.get("scripts", {}), dict):
                problems.append('package.json "scripts" must be a JSON object')
            else:
                scripts = fields.get("scripts", {})
    declared = [name for name in MOD_SCRIPTS if name in scripts]
    # On Windows, beside npm.cmd sits an extensionless npm shell script that subprocess cannot
    # start, so look for npm.cmd first; which() then finds an npm.exe through PATHEXT.
    npm = (os.name == "nt" and shutil.which("npm.cmd")) or shutil.which("npm")
    if declared and not (npm and shutil.which("node")):
        problems.append(f"package.json declares the {' and '.join(declared)} scripts, but Node.js is missing "
                        "(node and npm must be on PATH)")
        declared = []
    for name in declared:
        done = run(f"mods/{folder.name}: npm run {name}", [npm, "run", name], folder)
        if done.returncode:
            problems.append(npm_failure(name, done))
        else:
            passed.append(f"npm run {name}: {summary(done.stdout)}")
    if any((folder / "tools").glob("test_*.py")):
        command = [sys.executable, "-m", "unittest", "discover", "-s", "tools", "-p", "test_*.py"]
        done = run(f"mods/{folder.name}: tools/test_*.py", command, folder)
        if done.returncode:
            problems.append("tools/test_*.py failed:\n" + done.stderr.strip()[-3000:])
        else:
            passed.append(f"tools/test_*.py: {done.stderr.strip().splitlines()[-3]}")
    return passed, problems


def main():
    for stream in (sys.stdout, sys.stderr):
        # Line by line, so CI's log keeps every finished line even if the job is stopped mid-run.
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    folders = sorted(path for path in SKILLS.iterdir() if path.is_dir())
    failed = not folders
    if not folders:
        print("No skill folders under skills/.")
    for folder in folders:
        problems = check(folder, readme)
        tests = folder / "tests"
        if not problems and tests.is_dir():
            done = run(f"{folder.name}: tests/", [sys.executable, "-m", "unittest", "discover", "-s", str(tests)], folder)
            if done.returncode:
                problems.append("tests failed:\n" + done.stderr.strip()[-3000:])
            else:
                print(f"ok    {folder.name}: {done.stderr.strip().splitlines()[-3]}")
        elif not problems:
            print(f"ok    {folder.name}: no tests")
        for problem in problems:
            failed = True
            print(f"FAIL  {folder.name}: {problem}")
    mods = sorted(path for path in MODS.iterdir() if path.is_dir()) if MODS.is_dir() else []
    for folder in mods:
        problems = check_mod(folder, readme)
        if not problems:
            # The layout result comes before the `run` lines of the mod's test commands.
            print(f"ok    mods/{folder.name}: manifest and hook modules")
            passed, problems = mod_tests(folder)
            if not passed and not problems:
                passed = ["declares no tests this script runs; its own tests are in its README"]
            for line in passed:
                print(f"ok    mods/{folder.name}: {line}")
        for problem in problems:
            failed = True
            print(f"FAIL  mods/{folder.name}: {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
