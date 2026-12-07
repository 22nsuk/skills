#!/usr/bin/env python3
"""Check every skill and mod folder in this collection, then run the tests each skill ships.

A skill is a folder under skills/ with a SKILL.md. A mod is a Claude Code plugin folder
under mods/ whose hooks/hooks.json lists the modules it loads; mods bring their own
test setups (Node, the claude CLI), so only their layout is checked here.
Standard library only.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
MODS = ROOT / "mods"
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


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


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    folders = sorted(path for path in SKILLS.iterdir() if path.is_dir())
    failed = not folders
    if not folders:
        print("No skill folders under skills/.")
    for folder in folders:
        problems = check(folder, readme)
        tests = folder / "tests"
        if not problems and tests.is_dir():
            run = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(tests)],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if run.returncode:
                problems.append("tests failed:\n" + run.stderr.strip()[-3000:])
            else:
                print(f"ok    {folder.name}: {run.stderr.strip().splitlines()[-3]}")
        elif not problems:
            print(f"ok    {folder.name}: no tests")
        for problem in problems:
            failed = True
            print(f"FAIL  {folder.name}: {problem}")
    mods = sorted(path for path in MODS.iterdir() if path.is_dir()) if MODS.is_dir() else []
    for folder in mods:
        problems = check_mod(folder, readme)
        if not problems:
            print(f"ok    mods/{folder.name}: manifest and hook modules (its own tests are in its README)")
        for problem in problems:
            failed = True
            print(f"FAIL  mods/{folder.name}: {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
