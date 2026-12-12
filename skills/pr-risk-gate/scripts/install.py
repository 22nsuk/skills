#!/usr/bin/env python3
"""pr-risk-gate를 로컬 Git 저장소에 설치한다. 기본은 미리보기이고 --apply를 줘야 쓴다.

항상 observe(라벨과 코멘트만)로 설치한다. 자동 머지는 --enforce on으로 따로 켠다. 그때 병합 워크플로를 더한다.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
GATE_DIR = ".github/pr-risk-gate"
WORKFLOW = ".github/workflows/pr-risk-gate.yml"
# enforce일 때만 있는 파일. auto PR을 CI가 통과하면 머지한다. 깨울 워크플로 목록은 저장소마다 채워 넣는다.
MERGE_WORKFLOW = ".github/workflows/pr-risk-gate-merge.yml"
TRIGGER_LINE = "    workflows: [PR Risk Gate]\n"
CONFIG = f"{GATE_DIR}/config.toml"
# (대상 경로, 원본, 종류) — kit: 스킬이 관리(--update로 갱신) / yours: 한 번 만들고 다시 건드리지 않음
FILES = [
    (f"{GATE_DIR}/gate.py", "scripts/gate.py", "kit"),
    # 워크플로는 쓰지 않는다. 저장소에서 바로 돌리는 읽기 전용 도구다(백테스트, 교훈 모으기, 밀린 일 확인).
    (f"{GATE_DIR}/learn.py", "scripts/learn.py", "kit"),
    (WORKFLOW, "assets/workflow.yml", "kit"),
    (CONFIG, "assets/config.toml", "yours"),
    ("REVIEW.md", "assets/REVIEW.md", "yours"),
    (".github/pull_request_template.md", "assets/pull_request_template.md", "yours"),
]
# 짝으로만 까는 파일 → 그 짝. learn.py는 옆의 gate.py를 불러 쓰므로, gate.py를 예전 판으로 둔 채 learn.py만 새로 깔면
# 새 learn.py가 예전 gate.py에 없는 함수를 부르다 멈춘다. 짝(gate.py)이 FILES에서 먼저 나와야 한다.
PAIRED = {f"{GATE_DIR}/learn.py": f"{GATE_DIR}/gate.py"}
PR_TEMPLATES = (".github/pull_request_template.md", "pull_request_template.md", "docs/pull_request_template.md",
                ".github/PULL_REQUEST_TEMPLATE.md", ".github/PULL_REQUEST_TEMPLATE")
MODES = ('mode = "observe"', 'mode = "enforce"')  # config.toml에서 --enforce가 바꾸는 줄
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
    # 분류 워크플로는 머지하지 않으니 enforce여도 바꿔도 된다. 머지는 늘 기본 브랜치에서 도는 병합 워크플로가 한다.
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


def watched_workflows(root):
    """병합 워크플로를 깨울 워크플로의 이름. PR 커밋에서 돌 수 있는 것(pull_request, push)만. (이름들, 알릴 말)

    CI가 끝날 때 깨어나야 그 커밋의 CI가 모두 통과했는지 볼 수 있다. 분류 워크플로도 여기에 든다.
    """
    names, notes = [], []
    folder = root / ".github" / "workflows"
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        relative = path.relative_to(root).as_posix()
        if path.suffix not in (".yml", ".yaml") or relative == MERGE_WORKFLOW or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"\b(?:pull_request(?:_target)?|push)\b", text):
            continue  # 예약 실행이나 수동 실행만 하는 워크플로
        match = re.search(r"^name:[ \t]*(.*?)[ \t]*$", text, re.MULTILINE)
        name = (match.group(1) if match else "").split(" #")[0].strip()
        if name[:1] in ("'", '"') and name.endswith(name[0]) and len(name) > 1:
            name = name[1:-1]
        if not name:
            name = relative  # 이름이 없으면 GitHub은 경로를 이름으로 보여 준다
            notes.append(f"{relative}에 name이 없어 경로로 적었어요. 그 워크플로가 끝나도 깨지 않으면 name을 달아 주세요.")
        names.append(name)
    return names, notes


def merge_workflow(root):
    """이 저장소에 맞춘 병합 워크플로의 내용. (bytes, 깨울 워크플로 이름들, 알릴 말)"""
    template = (KIT / "assets" / "merge-workflow.yml").read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
    names, notes = watched_workflows(root)
    if names:
        listed = ", ".join(json.dumps(name, ensure_ascii=False) for name in names)
        template = template.replace(TRIGGER_LINE, f"    workflows: [{listed}]\n")
    return template.encode("utf-8"), names, notes


def merge_habit(root):
    """기본 브랜치 최근 커밋 중 병합 커밋의 수. (병합 커밋 수, 본 커밋 수) 또는 None."""
    for ref in ("origin/HEAD", "HEAD"):
        done = subprocess.run(["git", "-C", str(root), "log", "--first-parent", "-n", "30", "--format=%P", ref],
                              capture_output=True, text=True)
        parents = [line.split() for line in done.stdout.splitlines()] if done.returncode == 0 else []
        if parents:
            return sum(len(item) > 1 for item in parents), len(parents)
    return None


def enforcing(root):
    """설치된 config.toml의 mode가 enforce인가. 읽지 못하면 아니라고 본다(그때는 분류 워크플로가 멈춘다)."""
    try:
        return tomllib.loads((root / CONFIG).read_text(encoding="utf-8")).get("mode") == "enforce"
    except (OSError, tomllib.TOMLDecodeError):
        return False


def toggle_enforce(root, turn_on, apply):
    """config.toml의 mode 줄을 바꾸고 병합 워크플로를 쓰거나 지운다. 분류 워크플로는 건드리지 않는다."""
    config, merge = root / CONFIG, root / MERGE_WORKFLOW
    for relative in (CONFIG, WORKFLOW):
        if not (root / relative).is_file():
            sys.exit(f"{relative}이 없어요. 먼저 설치하세요.")
    text = config.read_text(encoding="utf-8")
    old, new = MODES if turn_on else MODES[::-1]
    lines, writes = [], []
    if text.count(new) == 1 and old not in text:
        lines.append(f"KEEP   {CONFIG}")
    elif text.count(old) == 1:
        writes.append((config, text.replace(old, new).encode("utf-8")))
        lines.append(f"EDIT   {CONFIG}: {old} → {new}")
    else:
        sys.exit(f"{CONFIG}에서 바꿀 줄({old})을 하나로 특정하지 못했어요. 직접 고쳐 주세요.")
    if turn_on:
        content, names, notes = merge_workflow(root)
        current = merge.read_bytes().replace(b"\r\n", b"\n") if merge.is_file() else None
        action = "KEEP  " if current == content else "UPDATE" if current else "WRITE "
        lines.append(f"{action} {MERGE_WORKFLOW} (끝나면 깨우는 워크플로: {', '.join(names) or '없음'})")
        lines += [f"NOTE   {note}" for note in notes]
        if current != content:
            writes.append((merge, content))
        try:
            method = tomllib.loads(text).get("merge", {}).get("method", "squash")
        except tomllib.TOMLDecodeError as error:
            sys.exit(f"{CONFIG}을 읽지 못했어요: {error}")
        habit = merge_habit(root)
        if habit and method != "merge" and habit[0] * 2 >= habit[1]:
            lines.append(f"NOTE   최근 기본 브랜치 커밋 {habit[1]}개 중 {habit[0]}개가 병합 커밋인데 merge.method는 \"{method}\"예요. "
                         "평소처럼 병합 커밋으로 머지하려면 config.toml의 merge.method를 \"merge\"로 바꾸세요.")
    elif merge.is_file():
        lines.append(f"DELETE {MERGE_WORKFLOW}")
    if apply:
        for path, content in writes:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.replace(b"\r\n", b"\n"))
        if not turn_on and merge.is_file():
            merge.unlink()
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
    parser.add_argument("--update", action="store_true", help="스킬이 관리하는 파일(gate.py, learn.py, 워크플로)이 다르면 덮어쓴다")
    parser.add_argument("--hook", choices=("local", "project", "off"), default="local",
                        help="Claude Code 훅 위치. local: .claude/settings.local.json(이 PC만), project: .claude/settings.json(커밋됨)")
    parser.add_argument("--python", default="python" if os.name == "nt" else "python3", help="훅이 부를 파이썬 명령")
    parser.add_argument("--enforce", choices=("on", "off"),
                        help="설치된 저장소의 자동 머지를 켜거나 끈다. config의 mode 줄과 병합 워크플로만 바꾼다")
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
        lines, pending, kept_old = [f"이벤트: {event} ({why})"], [], set()  # kept_old: 스킬의 것과 달라 그대로 둔 kit 파일
        has_template = any((root / name).exists() for name in PR_TEMPLATES)
        for relative, source, kind in FILES:
            dest, content = root / relative, (KIT / source).read_bytes().replace(b"\r\n", b"\n")
            if relative == WORKFLOW:
                content = content.replace(EVENT_LINE.format(EVENTS[0]).encode(), EVENT_LINE.format(event).encode())
            if dest.is_symlink():
                sys.exit(f"심볼릭 링크에는 쓰지 않아요: {relative}")
            if relative.endswith("pull_request_template.md") and has_template and not dest.is_file():
                lines.append(f"SKIP   {relative} (다른 위치에 PR 템플릿이 있음. 스킬의 템플릿에서 '이어지는 PR'·'민감한 곳'·'다음에도 지킬 것' 칸을 줄 끝의 표식째 옮겨 주세요)")
            elif not dest.exists() and PAIRED.get(relative) in kept_old:
                lines.append(f"SKIP   {relative} ({PAIRED[relative]}를 갱신하지 않아 함께 두었어요. "
                             "같은 판의 gate.py를 불러 쓰는 파일이에요. 둘 다 깔려면 --update)")
            elif not dest.exists():
                pending.append((dest, content))
                lines.append(f"WRITE  {relative}")
            elif kind == "yours":
                lines.append(f"KEEP   {relative} (이미 있음. 덮어쓰지 않음)")
            else:
                current = dest.read_bytes().replace(b"\r\n", b"\n")
                if current == content:
                    lines.append(f"KEEP   {relative}")
                elif args.update:
                    pending.append((dest, content))
                    lines.append(f"UPDATE {relative}")
                else:
                    kept_old.add(relative)
                    lines.append(f"DIFFER {relative} (스킬의 것과 달라요. 갱신하려면 --update)")
        merge = root / MERGE_WORKFLOW
        if merge.is_file() or enforcing(root):  # enforce인 저장소. 깨울 워크플로 목록도 지금 저장소에 맞춰 다시 만든다
            content, names, _ = merge_workflow(root)
            current = merge.read_bytes().replace(b"\r\n", b"\n") if merge.is_file() else None
            if current == content:
                lines.append(f"KEEP   {MERGE_WORKFLOW}")
            elif args.update:
                pending.append((merge, content))
                lines.append(f"{'UPDATE' if current else 'WRITE '} {MERGE_WORKFLOW} (끝나면 깨우는 워크플로: {', '.join(names)})")
            elif current is None:
                # 1.6까지의 enforce는 이 워크플로 없이 GitHub의 auto-merge를 켰다. 이제는 이것이 없으면 아무것도 머지되지 않는다
                lines.append(f"MISSING {MERGE_WORKFLOW} (mode가 enforce인데 병합 워크플로가 없어 머지되지 않아요. 쓰려면 --update)")
            else:
                lines.append(f"DIFFER {MERGE_WORKFLOW} (스킬의 것이나 저장소의 워크플로 목록과 달라요. 갱신하려면 --update)")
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
    if args.enforce == "on":
        print(f"다음: {CONFIG}와 {MERGE_WORKFLOW}를 기본 브랜치에 올리세요. 그 뒤로 auto PR은 그 커밋의 CI가 모두 통과하면 머지돼요.\n"
              "확인할 것: 기본 브랜치 규칙이 머지 전에 승인을 요구하면 GitHub Actions 토큰의 머지가 거절돼요. "
              "이 토큰으로 한 머지는 push로 도는 워크플로를 깨우지 않아요. 멈추려면 PR에 gate:hold 라벨을 붙이세요.")
    elif args.enforce == "off":
        print(f"다음: 바뀐 {CONFIG}와 지운 {MERGE_WORKFLOW}를 기본 브랜치에 올리세요. 그 전까지는 병합 워크플로가 계속 돌아요.")


if __name__ == "__main__":
    main()
