#!/usr/bin/env python3
"""Check every skill folder in this collection, then run the tests each one ships.

A skill is a folder under skills/ with a SKILL.md. Standard library only.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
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
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
