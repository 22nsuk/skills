#!/usr/bin/env python3
"""pr-risk-gate를 로컬 Git 저장소에 설치한다. 기본은 미리보기이고 --apply를 줘야 쓴다.

항상 observe(라벨과 코멘트만)로 설치한다. 자동 머지는 --enforce on으로 따로 켠다.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
GATE_DIR = ".github/pr-risk-gate"
WORKFLOW = ".github/workflows/pr-risk-gate.yml"
CONFIG = f"{GATE_DIR}/config.toml"
# (대상 경로, 원본, 종류) — kit: 스킬이 관리(--update로 갱신) / yours: 한 번 만들고 다시 건드리지 않음
FILES = [
    (f"{GATE_DIR}/gate.py", "scripts/gate.py", "kit"),
    (WORKFLOW, "assets/workflow.yml", "kit"),
    (CONFIG, "assets/config.toml", "yours"),
    ("REVIEW.md", "assets/REVIEW.md", "yours"),
    (".github/pull_request_template.md", "assets/pull_request_template.md", "yours"),
]
PR_TEMPLATES = (".github/pull_request_template.md", "pull_request_template.md", "docs/pull_request_template.md",
                ".github/PULL_REQUEST_TEMPLATE.md", ".github/PULL_REQUEST_TEMPLATE")
ENFORCE = {  # 파일: (observe일 때 줄, enforce일 때 줄)
    WORKFLOW: ("  contents: read\n", "  contents: write\n"),
    CONFIG: ('mode = "observe"', 'mode = "enforce"'),
}
HOOK_MARK = "pr-risk-gate/gate.py"
EVENTS = ("pull_request_target", "pull_request")  # 워크플로의 on: 아래 한 줄. 템플릿에는 앞의 것이 적혀 있다
EVENT_LINE = "  {}:\n"


def event_of(text):
    return next((name for name in EVENTS if EVENT_LINE.format(name) in text), None)


def detect_event(root):
    """(이벤트, 그렇게 고른 이유). 공개 저장소는 pull_request_target이 기본으로 막혀 있다(GitHub, 2026-12-02부터)."""
    try:
        url = subprocess.run(["git", "-C", str(root), "remote", "get-url", "origin"],
                             capture_output=True, text=True).stdout.strip()
        match = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
        if match:
            seen = subprocess.run(["gh", "api", f"repos/{match.group(1)}", "--jq", ".visibility"],
                                  capture_output=True, text=True, timeout=30)
            if seen.returncode == 0 and seen.stdout.strip() in ("private", "internal"):
                return EVENTS[0], "비공개 저장소"
            if seen.returncode == 0:
                return EVENTS[1], "공개 저장소는 GitHub이 pull_request_target을 기본으로 막음"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return EVENTS[1], "저장소의 공개 범위를 확인하지 못해 어디서나 도는 쪽으로"


def toggle_event(root, event, apply):
    path = root / WORKFLOW
    text = path.read_text(encoding="utf-8")
    current = event_of(text)
    if current == event:
        return [f"KEEP   {WORKFLOW} (이미 {event})"]
    if event == "pull_request" and "  contents: write\n" in text:
        sys.exit("자동 머지(enforce)가 켜진 상태에서는 pull_request로 바꿀 수 없어요. 먼저 --enforce off를 실행하세요.")
    if apply:
        path.write_text(text.replace(EVENT_LINE.format(current), EVENT_LINE.format(event)), encoding="utf-8", newline="\n")
    return [f"EDIT   {WORKFLOW}: {current} → {event}"]


def hook_entry(python):
    return {"matcher": "Bash|PowerShell", "hooks": [{
        "type": "command", "timeout": 30,
        "command": f'{python} "${{CLAUDE_PROJECT_DIR}}/{GATE_DIR}/gate.py" hook',
    }]}


def install_hook(root, where, python, apply):
    path = root / ".claude" / ("settings.json" if where == "project" else "settings.local.json")
    relative = path.relative_to(root).as_posix()
    settings = {}
    if path.is_file():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return f"SKIP   {relative} (JSON으로 읽을 수 없어 건드리지 않음. 훅은 직접 넣어 주세요)"
    groups = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
    if any(HOOK_MARK in (hook.get("command") or "") for group in groups for hook in group.get("hooks", [])):
        return f"KEEP   {relative} (훅이 이미 있음)"
    groups.append(hook_entry(python))
    if apply:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    hint = "" if where == "project" else ". 이 PC 전용이라 커밋하지 않는 파일이에요(.gitignore 확인)"
    return f"WRITE  {relative} (gh pr create 앞에 로컬 확인 훅{hint})"


def toggle_enforce(root, turn_on, apply):
    lines, edits = [], []
    for relative, (off, on) in ENFORCE.items():
        path = root / relative
        if not path.is_file():
            sys.exit(f"{relative}이 없어요. 먼저 설치하세요.")
        text = path.read_text(encoding="utf-8")
        if turn_on and relative == WORKFLOW and event_of(text) != "pull_request_target":
            sys.exit("자동 머지는 pull_request_target으로 도는 워크플로에서만 켤 수 있어요. pull_request에서는 워크플로 파일이 "
                     "PR 쪽 사본이라 PR이 자기 판정을 바꿀 수 있어요.\n먼저 `--event pull_request_target --apply`로 바꾸세요. "
                     "공개 저장소라면 그 전에 Settings → Actions → Policies에서 이 이벤트를 허용해야 해요.")
        old, new = (off, on) if turn_on else (on, off)
        if text.count(new) == 1 and old not in text:
            lines.append(f"KEEP   {relative}")
        elif text.count(old) == 1:
            edits.append((path, text.replace(old, new)))
            lines.append(f"EDIT   {relative}: {old.strip()} → {new.strip()}")
        else:
            sys.exit(f"{relative}에서 바꿀 줄({old.strip()})을 하나로 특정하지 못했어요. 직접 고쳐 주세요.")
    if apply:
        for path, text in edits:
            path.write_text(text, encoding="utf-8", newline="\n")
    return lines


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="설치할 Git 저장소의 루트")
    parser.add_argument("--apply", action="store_true", help="실제로 쓴다 (없으면 미리보기)")
    parser.add_argument("--update", action="store_true", help="스킬이 관리하는 파일(gate.py, 워크플로)이 다르면 덮어쓴다")
    parser.add_argument("--hook", choices=("local", "project", "off"), default="local",
                        help="Claude Code 훅 위치. local: .claude/settings.local.json(이 PC만), project: .claude/settings.json(커밋됨)")
    parser.add_argument("--python", default="python" if os.name == "nt" else "python3", help="훅이 부를 파이썬 명령")
    parser.add_argument("--enforce", choices=("on", "off"), help="설치된 저장소의 자동 머지를 켜거나 끈다 (다른 일은 하지 않음)")
    parser.add_argument("--event", choices=("auto", *EVENTS), default="auto",
                        help="워크플로를 깨울 이벤트. auto: 비공개 저장소는 pull_request_target, 공개 저장소는 pull_request. "
                             "이미 설치된 저장소에 주면 그 줄만 바꾼다")
    args = parser.parse_args()

    root = args.target.resolve()
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit("Git을 찾을 수 없어요.")
    if top.returncode or Path(top.stdout.strip()).resolve() != root:
        sys.exit("Git 저장소의 루트 경로를 주세요.")

    installed = event_of((root / WORKFLOW).read_text(encoding="utf-8")) if (root / WORKFLOW).is_file() else None
    event = None
    if args.enforce:
        lines = toggle_enforce(root, args.enforce == "on", args.apply)
    elif args.event != "auto" and installed:
        lines = toggle_event(root, args.event, args.apply)
    else:
        if installed:
            event, why = installed, "설치된 값을 유지"
        elif args.event != "auto":
            event, why = args.event, "지정한 값"
        else:
            event, why = detect_event(root)
        lines, pending = [f"이벤트: {event} ({why})"], []
        has_template = any((root / name).exists() for name in PR_TEMPLATES)
        for relative, source, kind in FILES:
            dest, content = root / relative, (KIT / source).read_bytes().replace(b"\r\n", b"\n")
            if relative == WORKFLOW:
                content = content.replace(EVENT_LINE.format(EVENTS[0]).encode(), EVENT_LINE.format(event).encode())
            if dest.is_symlink():
                sys.exit(f"심볼릭 링크에는 쓰지 않아요: {relative}")
            if relative.endswith("pull_request_template.md") and has_template and not dest.is_file():
                lines.append(f"SKIP   {relative} (다른 위치에 PR 템플릿이 있음. 스킬의 템플릿에서 '이어지는 PR'·'민감한 곳'·'다음에도 지킬 것' 칸을 줄 끝의 표식째 옮겨 주세요)")
            elif not dest.exists():
                pending.append((dest, content))
                lines.append(f"WRITE  {relative}")
            elif kind == "yours":
                lines.append(f"KEEP   {relative} (이미 있음. 덮어쓰지 않음)")
            else:
                current = dest.read_bytes().replace(b"\r\n", b"\n")
                for off, on in ([ENFORCE[relative]] if relative in ENFORCE else []):
                    current = current.replace(on.encode(), off.encode())  # enforce로 바꾼 줄은 차이로 세지 않는다
                if current == content:
                    lines.append(f"KEEP   {relative}")
                elif args.update:
                    pending.append((dest, content))
                    lines.append(f"UPDATE {relative}" + (" (enforce였다면 --enforce on을 다시 실행)" if relative in ENFORCE else ""))
                else:
                    lines.append(f"DIFFER {relative} (스킬의 것과 달라요. 갱신하려면 --update)")
        if args.hook != "off":
            lines.append(install_hook(root, args.hook, args.python, args.apply))
        if args.apply:
            for dest, content in pending:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
    print("\n".join(lines))
    print("모드:", "적용함" if args.apply else "미리보기 (쓰려면 --apply)")
    if event and args.apply:
        print("다음: config.toml을 저장소에 맞게 고치고, 이 파일들을 기본 브랜치에 올리세요. 그 전에는 게이트가 돌지 않아요.")
    if event == "pull_request":
        print("참고: pull_request로 돌면 라벨과 코멘트까지만 해요. 자동 머지(enforce)는 pull_request_target에서만 켜져요. "
              "공개 저장소는 Settings → Actions → Policies에서 그 이벤트를 허용한 뒤 --event pull_request_target으로 바꾸세요.")


if __name__ == "__main__":
    main()
