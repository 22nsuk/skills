#!/usr/bin/env python3
"""pr-risk-gate: PR을 건드린 경로로 분류한다. 허용 목록에 든 변경만 자동, 나머지는 사람.

Python 3.11+ (표준 라이브러리만). 로컬 명령은 Git, GitHub 명령은 로그인된 gh가 필요하다.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.1.0"
MARKER = "<!-- pr-risk-gate -->"
OWN_DIR = ".github/pr-risk-gate/"
# Actions가 pull_request로 깨운 실행. 이때 워크플로 파일은 PR이 고칠 수 있는 사본이다.
UNTRUSTED_EVENT = os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
BOT = os.environ.get("PR_GATE_BOT", "github-actions[bot]")
TIERS = {
    "auto": ("🟢", "자동 머지 가능", "gate:auto", "2da44e"),
    "review": ("🟠", "사람이 훑어볼 PR", "gate:review", "d4a72c"),
    "critical": ("🔴", "사람이 꼼꼼히 볼 PR", "gate:critical", "cf222e"),
}
STEPS = {"intent": "의도", "necessity": "필요성", "design": "설계", "code": "코드", "tests": "테스트"}
VERDICTS = {"ok": "문제 없음", "concern": "확인 필요", "block": "막음"}
SEVERITIES = {"block": "막음", "fix": "고치면 좋음", "note": "참고"}

DEFAULTS = {
    "version": 1,
    "mode": "observe",
    "paths": {
        "critical": [
            ".github/**", ".claude/**", "REVIEW.md", "**/CODEOWNERS", ".gitattributes", ".gitmodules",
            "**/.mcp.json", "**/*.sql", "**/Dockerfile*", "**/*.tf", "**/.env*",
            "**/package.json", "**/package-lock.json", "**/pnpm-lock.yaml", "**/yarn.lock",
            "**/requirements*.txt", "**/pyproject.toml", "**/poetry.lock", "**/uv.lock",
            "**/go.mod", "**/go.sum", "**/Cargo.toml", "**/Cargo.lock", "**/Gemfile*",
        ],
        "critical_keywords": [
            "auth", "oauth", "login", "signin", "signup", "sso", "saml", "jwt", "session", "password",
            "passwd", "credential", "secret", "token", "crypto", "security", "csrf", "cors",
            "permission", "rbac", "acl", "admin", "payment", "billing", "checkout", "refund",
            "invoice", "payout", "subscription", "migrat", "schema", "deploy", "infra", "terraform",
            "helm", "k8s", "kube", "docker", "webhook",
        ],
        "ignore_tokens": ["author", "authors", "authored", "tokenize", "tokenizer", "tokenizers"],
        "keyword_exempt": ["**/*.md", "**/*.mdx", "**/*.rst",
                           "**/*.png", "**/*.jpg", "**/*.jpeg", "**/*.gif", "**/*.webp"],
        # 에이전트가 읽고 따르는 글. 형식은 문서지만 바뀌면 에이전트의 동작이 바뀐다.
        "review": ["**/CLAUDE.md", "**/AGENTS.md", "**/SKILL.md", "**/skills/**", "**/prompts/**"],
        "safe": ["**/*.md", "**/*.mdx", "**/*.rst",
                 "docs/**/*.png", "docs/**/*.jpg", "docs/**/*.jpeg", "docs/**/*.gif", "docs/**/*.webp"],
        "safe_with_tests": [],
        "hotspots": [],
    },
    "limits": {"auto_max_lines": 300, "auto_max_files": 15, "with_tests_max_lines": 120,
               "large_lines": 600, "large_files": 25},
    "authors": {"trusted": ["OWNER", "MEMBER", "COLLABORATOR"], "auto_bots": []},
    "checks": {"commands": [], "timeout_seconds": 900},
    "merge": {"method": "squash", "hold_label": "gate:hold"},
    "notes": {"content": True},
}

CONTENT_NOTES = [
    # 종류를 지정한 except(except KeyError:)는 정상이다. 전부 잡는 것과 잡고 버리는 것만 본다.
    (r"^\s*except\s*:|^\s*except\s+\(?\s*(Base)?Exception\b[^:]*:|^\s*except\b[^:]*:\s*pass\s*$", "예외를 삼킬 수 있음"),
    (r"catch\s*(\([^)]*\))?\s*\{\s*\}", "빈 catch"),
    (r"\btime\.sleep\(|\bThread\.sleep\(", "sleep으로 타이밍을 맞춤"),
    # 주석 머리에 오거나 콜론·괄호가 붙은 표시만. 설명문 속의 낱말 TODO는 잡지 않는다.
    (r"(#|//|/\*|<!--|--|;)\s*(TODO|FIXME|HACK|XXX)\b|\b(TODO|FIXME|HACK|XXX)\s*[:(]", "미완 표시"),
    (r"@ts-ignore|@ts-nocheck|eslint-disable|#\s*type:\s*ignore|#\s*noqa|//\s*nolint", "검사를 끔"),
    (r"\.skip\(|\bxit\(|\bxdescribe\(|@pytest\.mark\.skip|@unittest\.skip|\bt\.Skip\(", "테스트를 건너뜀"),
    (r"--no-verify|verify\s*=\s*False|rejectUnauthorized\s*:\s*false", "검증을 끔"),
]
CONTENT_NOTES = [(re.compile(pattern), label) for pattern, label in CONTENT_NOTES]
# 명령 자리에 온 gh pr create만 잡는다. 커밋 메시지 속의 같은 글자는 잡지 않는다.
PR_CREATE = re.compile(r"(?:^|[;&|(]\s*)(?:\w+=\S*\s+)*(?:\S*[\\/])?gh(?:\.exe)?\s+pr\s+create\b", re.MULTILINE)
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
TEST_TOKENS = {"test", "tests", "spec", "specs", "e2e"}


class GateError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


# ---------------------------------------------------------------- 설정

def glob_re(pattern):
    """`**`는 여러 폴더, `*`는 한 구간, `?`는 한 글자. 저장소 루트 기준, 대소문자 무시."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


def merged(base, extra, where="설정"):
    result = {}
    unknown = set(extra) - set(base)
    if unknown:
        # 오타 난 키를 조용히 무시하면 엄격하게 쓴 줄이 통째로 빠진다.
        raise GateError(f"{where}에 모르는 키가 있어요: {', '.join(sorted(unknown))}")
    for key, default in base.items():
        value = extra.get(key, default)
        if isinstance(default, dict):
            if not isinstance(value, dict):
                raise GateError(f"{where}.{key}는 표(table)여야 해요.")
            value = merged(default, value, f"{where}.{key}")
        elif isinstance(default, list):
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise GateError(f"{where}.{key}는 문자열 목록이어야 해요.")
        elif type(value) is not type(default):
            raise GateError(f"{where}.{key}의 값 종류가 달라요.")
        result[key] = value
    return result


class Config:
    def __init__(self, data=None, source="기본값"):
        self.data = merged(DEFAULTS, data or {})
        self.source = source
        if self.data["version"] != 1:
            raise GateError("설정의 version은 1이어야 해요.")
        if self.data["mode"] not in ("observe", "enforce"):
            raise GateError("설정의 mode는 observe 또는 enforce여야 해요.")
        if self.data["merge"]["method"] not in ("squash", "merge", "rebase"):
            raise GateError("merge.method는 squash, merge, rebase 중 하나여야 해요.")
        paths = self.data["paths"]
        self.mode = self.data["mode"]
        self.critical = [(glob, glob_re(glob)) for glob in paths["critical"]]
        self.review = [(glob, glob_re(glob)) for glob in paths["review"]]
        self.safe = [(glob, glob_re(glob)) for glob in paths["safe"]]
        self.with_tests = [(glob, glob_re(glob)) for glob in paths["safe_with_tests"]]
        self.exempt = [glob_re(glob) for glob in paths["keyword_exempt"]]
        self.hotspots = [(glob, glob_re(glob)) for glob in paths["hotspots"]]
        self.keywords = [word.lower() for word in paths["critical_keywords"]]
        self.ignore = {word.lower() for word in paths["ignore_tokens"]}
        self.limits = self.data["limits"]
        self.trusted = set(self.data["authors"]["trusted"])
        self.auto_bots = set(self.data["authors"]["auto_bots"])
        self.checks = self.data["checks"]
        self.method = self.data["merge"]["method"]
        self.hold_label = self.data["merge"]["hold_label"]
        self.content_notes = self.data["notes"]["content"]


def load_config(path):
    path = Path(path)
    if not path.is_file():
        return Config(source="기본값(설정 파일 없음)")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise GateError(f"설정 파일을 읽지 못했어요({path.name}): {error}") from error
    return Config(data, source=path.as_posix())


def load_config_at(repo, base, relative):
    """로컬 명령은 기준 브랜치의 설정을 쓴다. 리뷰할 브랜치가 고친 사본은 등급도 검사 명령도 바꾸지 못한다."""
    try:
        text = git(repo, "show", f"{base}:{relative}")
    except GateError:
        cfg = load_config(Path(repo, relative))  # 아직 기준 브랜치에 올리지 않은 첫 설치
        cfg.source += " (작업 폴더 사본)"
        return cfg
    try:
        return Config(tomllib.loads(text), source=f"{relative}@{base}")
    except tomllib.TOMLDecodeError as error:
        raise GateError(f"{base}의 설정 파일을 읽지 못했어요: {error}") from error


# ---------------------------------------------------------------- 분류

def tokens(path):
    """경로를 낱말로 쪼갠다. AuthService.ts -> auth, service, ts (+ 쪼개기 전 조각)."""
    found = []
    for part in re.split(r"[^A-Za-z0-9]+", path):
        if not part:
            continue
        found.append(part.lower())
        found += [piece.lower() for piece in
                  re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", part)]
    return found


def is_test(path):
    return bool(TEST_TOKENS & set(tokens(path)))


def classify_path(path, cfg):
    """(분류, 이유). critical, review, safe 순서로 본다."""
    path = path.replace("\\", "/")
    for glob, pattern in cfg.critical:
        if pattern.match(path):
            return "critical", f"경로 규칙 `{glob}`"
    if not any(pattern.match(path) for pattern in cfg.exempt):
        for token in tokens(path):
            if token in cfg.ignore:
                continue
            for word in cfg.keywords:
                if token.startswith(word):
                    return "critical", f"키워드 `{word}`"
    for glob, pattern in cfg.review:
        if pattern.match(path):
            return "review", f"항상 리뷰 `{glob}`"
    for glob, pattern in cfg.safe:
        if pattern.match(path):
            return "safe", f"허용 목록 `{glob}`"
    for glob, pattern in cfg.with_tests:
        if pattern.match(path):
            return "conditional", f"조건부 허용 `{glob}`"
    return "normal", "허용 목록에 없음"


def diff_rows(patch):
    old = new = None
    for text in (patch or "").split("\n"):
        match = HUNK.match(text)
        if match:
            old, new = map(int, match.groups())
        elif old is None:
            continue
        elif text.startswith("+"):
            yield "add", new, text[1:]
            new += 1
        elif text.startswith("-"):
            yield "del", old, text[1:]
            old += 1
        elif text.startswith(" "):
            old += 1
            new += 1


def code(text, limit=80):
    text = " ".join(str(text).split()).replace("`", "'")
    return "`" + (text[:limit] + "…" if len(text) > limit else text) + "`"


def classify(pr, cfg, *, local=False):
    """PR 하나의 등급과 근거. auto는 막는 이유가 하나도 없을 때만 나온다."""
    rank = {"safe": 0, "conditional": 1, "normal": 2, "review": 3, "critical": 4}
    rows, notes = [], []
    for file in pr["files"]:
        names = [file["filename"]] + ([file["previous_filename"]] if file.get("previous_filename") else [])
        cls, why = max((classify_path(name, cfg) for name in names), key=lambda item: rank[item[0]])
        hot = next((glob for name in names for glob, pattern in cfg.hotspots if pattern.match(name)), None)
        rows.append({"path": file["filename"], "class": cls, "why": why, "hotspot": hot,
                     "test": is_test(file["filename"]), "status": file.get("status", "modified"),
                     "lines": file["additions"] + file["deletions"]})
        # 게이트 자신의 파일은 찾을 무늬를 글자 그대로 담고 있어서 훑지 않는다(어차피 critical이다).
        if cfg.content_notes and cls != "safe" and not file["filename"].startswith(OWN_DIR):
            for kind, line, text in diff_rows(file.get("patch")):
                if kind != "add" or len(notes) >= 12:
                    continue
                label = next((label for pattern, label in CONTENT_NOTES if pattern.search(text)), None)
                if label:
                    notes.append({"path": file["filename"], "line": line, "label": label, "text": text.strip()})

    lines = sum(row["lines"] for row in rows)
    limits = cfg.limits
    critical = [row for row in rows if row["class"] == "critical"]
    conditional = [row for row in rows if row["class"] == "conditional"]
    for row in rows:  # 조건부 허용 코드와 함께 온 테스트 파일은 그 통로의 일부로 본다
        if conditional and row["class"] == "normal" and row["test"]:
            row["class"], row["why"] = "conditional", "조건부 허용 코드의 테스트"
    normal = [row for row in rows if row["class"] == "normal"]
    always = [row for row in rows if row["class"] == "review"]
    hot = [row for row in rows if row["hotspot"]]
    tests = [row for row in rows if row["test"]]
    test_add = sum(f["additions"] for f in pr["files"] if is_test(f["filename"]))
    test_del = sum(f["deletions"] for f in pr["files"] if is_test(f["filename"]))
    held = cfg.hold_label in pr.get("labels", [])

    blockers, attention = [], []  # auto를 막는 이유 / 사람이 먼저 볼 곳
    if not rows:
        blockers.append("변경된 파일이 없음")
    if pr.get("incomplete"):
        blockers.append("GitHub이 준 파일 목록이 완전하지 않음")
    if always:
        blockers.append(f"항상 사람이 보는 파일 {len(always)}개: " + ", ".join(code(row["path"]) for row in always[:3])
                        + (" 외" if len(always) > 3 else ""))
    if normal:
        blockers.append(f"허용 목록 밖 파일 {len(normal)}개")
    if lines > limits["auto_max_lines"]:
        blockers.append(f"변경 {lines}줄 (자동 한도 {limits['auto_max_lines']}줄)")
    if len(rows) > limits["auto_max_files"]:
        blockers.append(f"파일 {len(rows)}개 (자동 한도 {limits['auto_max_files']}개)")
    if not local:
        if pr.get("fork"):
            blockers.append("포크에서 온 PR")
        if pr.get("association") not in cfg.trusted and pr.get("author") not in cfg.auto_bots:
            blockers.append(f"작성자 {pr.get('author')}가 신뢰 목록에 없음 ({pr.get('association')})")
    if hot:
        text = f"최근 되돌림·수정 이력이 있는 파일 {len(hot)}개"
        blockers.append(text)
        attention.append(text + ": " + ", ".join(code(row["path"]) for row in hot[:5]))
    removed_tests = [row for row in tests if row["status"] == "removed"]
    if removed_tests:
        text = f"테스트 파일 삭제 {len(removed_tests)}개"
        blockers.append(text)
        attention.append(text + ": " + ", ".join(code(row["path"]) for row in removed_tests[:5]))
    elif test_del >= 10 and test_del > 2 * test_add:
        text = f"테스트가 줄어듦 (-{test_del} / +{test_add}줄)"
        blockers.append(text)
        attention.append(text)
    if conditional:
        unmet = []
        if not test_add:
            unmet.append("테스트 추가 없음")
        if lines > limits["with_tests_max_lines"]:
            unmet.append(f"{lines}줄 (조건부 한도 {limits['with_tests_max_lines']}줄)")
        if notes:
            unmet.append(f"임시 처리로 보이는 줄 {len(notes)}곳")
        if unmet:
            blockers.append("조건부 허용의 조건을 못 채움: " + ", ".join(unmet))
    if lines > limits["large_lines"] or len(rows) > limits["large_files"]:
        attention.append(f"큰 변경: {len(rows)}개 파일 {lines}줄. 나눌 수 있는지 먼저 확인")
    # 글과 그림 형식(keyword_exempt)만 바뀐 PR에는 테스트를 묻지 않는다.
    if not tests and any(not any(pattern.match(row["path"]) for pattern in cfg.exempt)
                         for row in normal + conditional + always):
        attention.append("코드가 바뀌었는데 테스트 변경이 없음")

    reasons = []
    if held:
        reasons.append(f"보류 라벨 `{cfg.hold_label}`이 붙어 있음")
    if critical:
        reasons.append(f"민감 파일 {len(critical)}개")
    tier = "critical" if critical or held else "review" if blockers else "auto"
    if tier == "auto":
        reasons.append("코드는 조건부 허용 경로 안이고 테스트가 함께 바뀌었으며 크기 한도 안" if conditional
                       else "모든 파일이 허용 목록 안이고 크기 한도 안")
    return {
        "tier": tier, "reasons": reasons, "blockers": blockers, "attention": attention,
        "notes": notes, "files": rows, "stats": {"files": len(rows), "lines": lines},
        "mode": cfg.mode, "config": cfg.source,
    }


def render(result, *, merge_note=None):
    icon, title, _, _ = TIERS[result["tier"]]
    stats = result["stats"]
    out = [MARKER, f"### {icon} {title} · `{result['tier']}`", "",
           f"파일 {stats['files']}개 · 변경 {stats['lines']}줄 · 모드 `{result['mode']}`"]
    if merge_note:
        out += ["", f"**자동 머지:** {merge_note}"]
    out += ["", "**이 등급인 이유**"] + [f"- {reason}" for reason in result["reasons"]]
    for row in [row for row in result["files"] if row["class"] == "critical"][:15]:
        out.append(f"  - {code(row['path'])}: {row['why']}")
    if result["tier"] != "auto":
        out += [f"- 자동이 아닌 이유: {blocker}" for blocker in result["blockers"]]
    if result["attention"] or result["notes"]:
        out += ["", "**먼저 볼 곳**"] + [f"- {item}" for item in result["attention"]]
        out += [f"- {code(note['path'] + ':' + str(note['line']))} {note['label']}: {code(note['text'], 60)}"
                for note in result["notes"]]
    out += ["", "<details><summary>파일별 분류</summary>", "", "| 파일 | 분류 | 근거 | 줄 |", "| --- | --- | --- | --- |"]
    out += [f"| {code(row['path'])} | {row['class']} | {row['why']} | {row['lines']} |"
            for row in result["files"][:100]]
    if len(result["files"]) > 100:
        out.append(f"| 외 {len(result['files']) - 100}개 | | | |")
    out += ["", "</details>", "",
            f"<sub>pr-risk-gate {VERSION} · 설정 {result['config']} · 경로와 크기만 본 분류이고, 코드가 맞는지는 판단하지 않아요.</sub>"]
    return "\n".join(out)


# ---------------------------------------------------------------- Git / GitHub

def run(args, *, data=None, cwd=None):
    try:
        done = subprocess.run(args, input=data, capture_output=True, cwd=cwd)
    except FileNotFoundError as error:
        name = "GitHub CLI(gh)" if args[0] == "gh" else args[0]
        raise GateError(f"{name}를 찾을 수 없어요. 설치하고 PATH에 넣어 주세요.") from error
    if done.returncode:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise GateError(f"{args[0]} 실패 (exit {done.returncode}): {tail[-1] if tail else '출력 없음'}")
    return done.stdout


def git(repo, *args):
    return run(["git", "--no-pager", "--literal-pathspecs", "-C", str(repo), *args]).decode("utf-8", "replace")


def local_pr(repo, base, head="HEAD"):
    try:
        base_sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
        head_sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{head}^{{commit}}").strip()
        fork_point = git(repo, "merge-base", base_sha, head_sha).strip()
    except GateError as error:
        raise GateError(f"base({base})나 head({head})를 찾지 못했어요. 브랜치 이름과 fetch 상태를 확인하세요.") from error
    options = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
    status = git(repo, "diff", *options, "--name-status", "-z", fork_point, head_sha).split("\0")[:-1]
    states = {"A": "added", "D": "removed"}
    status = {path: states.get(code_, "modified") for code_, path in zip(status[::2], status[1::2])}
    files = []
    for record in git(repo, "diff", *options, "--numstat", "-z", fork_point, head_sha).split("\0")[:-1]:
        plus, minus, path = record.split("\t", 2)
        patch = "" if plus == "-" else git(repo, "diff", *options, "--unified=0", fork_point, head_sha, "--", path)
        start = re.search(r"^@@ ", patch, re.MULTILINE)
        files.append({"filename": path, "status": status.get(path, "modified"),
                      "additions": 0 if plus == "-" else int(plus), "deletions": 0 if minus == "-" else int(minus),
                      "patch": patch[start.start():] if start else ""})
    return {"number": 0, "title": git(repo, "log", "-1", "--format=%s", head_sha).strip(),
            "head": head_sha, "base_sha": base_sha, "base": base, "labels": [], "files": files}


def gh(endpoint, *, paginate=None, method="GET", data=None):
    args = ["gh", "api", "--method", method, endpoint]
    if paginate:
        args += ["--paginate", "--slurp"]
    if data is not None:
        args += ["--input", "-"]
    output = run(args, data=None if data is None else json.dumps(data).encode())
    result = json.loads(output) if output.strip() else None
    if paginate:
        return [item for page in result for item in (page[paginate] if isinstance(paginate, str) else page)]
    return result


def pull_endpoint(repo, number):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or number < 1:
        raise GateError("OWNER/REPO 형식의 저장소 이름과 1 이상의 PR 번호가 필요해요.")
    return f"repos/{repo}/pulls/{number}"


def normalize(raw, files):
    head_repo = (raw["head"].get("repo") or {}).get("full_name")
    return {
        "number": raw["number"], "title": raw["title"], "body": raw.get("body") or "",
        "state": raw["state"], "draft": raw.get("draft", False), "merged_at": raw.get("merged_at"),
        "author": (raw.get("user") or {}).get("login", ""), "association": raw.get("author_association", "NONE"),
        "labels": [label["name"] for label in raw.get("labels", [])],
        "fork": head_repo != raw["base"]["repo"]["full_name"],
        "head": raw["head"]["sha"], "base_sha": raw["base"]["sha"], "node_id": raw.get("node_id"),
        "auto_merge": raw.get("auto_merge"), "incomplete": len(files) != raw.get("changed_files", len(files)),
        "files": [{"filename": f["filename"], "previous_filename": f.get("previous_filename"),
                   "status": f.get("status", "modified"), "additions": f.get("additions", 0),
                   "deletions": f.get("deletions", 0), "patch": f.get("patch") or ""} for f in files],
    }


def fetch_pr(repo, number):
    endpoint = pull_endpoint(repo, number)
    return normalize(gh(endpoint), gh(endpoint + "/files?per_page=100", paginate=True))


def ci_status(repo, sha, ignore=("pr-risk-gate",)):
    """passed는 성공한 체크가 하나 이상 있고 실패·대기가 없을 때만."""
    try:
        runs = gh(f"repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100", paginate="check_runs")
        combined = gh(f"repos/{repo}/commits/{sha}/status")
    except (GateError, KeyError, TypeError, ValueError):
        return "unknown"
    runs = [item for item in runs if item.get("name") not in ignore]
    done = {item.get("conclusion") for item in runs if item.get("status") == "completed"}
    state = combined.get("state") if combined.get("total_count") else None
    if done - {"success", "neutral", "skipped"} or state in ("error", "failure"):
        return "failed"
    if any(item.get("status") != "completed" for item in runs) or state == "pending":
        return "pending"
    return "passed" if "success" in done or state == "success" else "unknown"


AUTO_ON = ("mutation($id: ID!, $method: PullRequestMergeMethod!) { enablePullRequestAutoMerge("
           "input: {pullRequestId: $id, mergeMethod: $method}) { clientMutationId } }")
AUTO_OFF = "mutation($id: ID!) { disablePullRequestAutoMerge(input: {pullRequestId: $id}) { clientMutationId } }"


def graphql(query, **variables):
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        args += ["-f", f"{key}={value}"]
    return run(args)


def set_labels(repo, number, tier, current):
    wanted = TIERS[tier][2]
    ours = {label for _, _, label, _ in TIERS.values()}
    if wanted not in current:
        existing = {item["name"] for item in gh(f"repos/{repo}/labels?per_page=100", paginate=True)}
        if wanted not in existing:
            try:
                gh(f"repos/{repo}/labels", method="POST",
                   data={"name": wanted, "color": TIERS[tier][3], "description": "pr-risk-gate"})
            except GateError:
                pass  # 다른 PR의 작업이 같은 라벨을 먼저 만들었을 수 있다. 아래 호출이 실패하면 그때 알린다.
        gh(f"repos/{repo}/issues/{number}/labels", method="POST", data={"labels": [wanted]})
    for old in sorted((set(current) & ours) - {wanted}):
        gh(f"repos/{repo}/issues/{number}/labels/{old.replace(':', '%3A')}", method="DELETE")


def upsert_comment(repo, number, body):
    comments = gh(f"repos/{repo}/issues/{number}/comments?per_page=100", paginate=True)
    mine = next((item for item in comments if (item.get("user") or {}).get("login") == BOT
                 and (item.get("body") or "").startswith(MARKER)), None)
    if mine and mine["body"] == body:
        return
    if mine:
        gh(f"repos/{repo}/issues/comments/{mine['id']}", method="PATCH", data={"body": body})
    else:
        gh(f"repos/{repo}/issues/{number}/comments", method="POST", data={"body": body})


def step_summary(text):
    """GitHub Actions의 실행 요약에 덧붙인다. Actions 밖에서는 아무 일도 하지 않는다."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def run_ci(repo, number, head, cfg, *, post):
    pr = fetch_pr(repo, number)
    if pr["state"] != "open" or pr["draft"] or pr["head"] != head:
        print("건너뜀: 닫혔거나 draft이거나 더 새 커밋이 있는 PR.")
        return None
    result = classify(pr, cfg)
    if not post:
        print(render(result))
        return result
    fresh = fetch_pr(repo, number)
    if fresh["state"] != "open" or fresh["head"] != head or fresh["base_sha"] != pr["base_sha"]:
        print("건너뜀: 분류하는 동안 PR이 바뀜.")
        return None
    try:
        merge_note = publish(repo, number, result, fresh, cfg)
    except GateError as error:
        if "HTTP 403" not in str(error):
            raise
        # pull_request 이벤트로 받은 포크 PR은 토큰이 읽기 전용이다. 실패로 끝내지 않고 실행 요약에 남긴다.
        step_summary(render(result) + "\n\n" + "> 이 실행의 토큰에 쓰기 권한이 없어 라벨과 코멘트는 달지 못했어요.")
        print(f"PR #{number}: {result['tier']} · 쓰기 권한이 없어 라벨과 코멘트는 건너뜀 (실행 요약에 적음)")
        return result
    print(f"PR #{number}: {result['tier']}" + (f" · 자동 머지 {merge_note}" if merge_note else ""))
    return result


def publish(repo, number, result, fresh, cfg):
    """라벨, (enforce면) 자동 머지, 코멘트 순서로 쓴다. 코멘트에 적은 자동 머지 메모를 돌려준다."""
    set_labels(repo, number, result["tier"], fresh["labels"])
    merge_note = None
    enabled_by = ((fresh.get("auto_merge") or {}).get("enabled_by") or {}).get("login")
    if cfg.mode == "enforce" and result["tier"] == "auto" and UNTRUSTED_EVENT:
        # pull_request로 돌면 워크플로 파일이 PR 쪽 사본이다. PR이 자기 판정을 바꿀 수 있는 자리에서는 머지를 켜지 않는다.
        merge_note = "켜지 않음. 자동 머지는 `pull_request_target`으로 돌 때만 켜요(지금은 `pull_request`)."
    elif cfg.mode == "enforce" and result["tier"] == "auto":
        if fresh.get("auto_merge"):
            merge_note = "이미 켜져 있음. 필수 체크가 통과하면 GitHub이 머지해요."
        else:
            try:
                graphql(AUTO_ON, id=fresh["node_id"], method=cfg.method.upper())
                merge_note = "켬. 필수 체크가 통과하면 GitHub이 머지해요."
            except GateError as error:
                # 필수 체크 규칙이 없으면 GitHub이 거절한다. 그때 직접 머지하지 않는다.
                merge_note = f"켜지 못함. 저장소의 auto-merge 설정과 브랜치의 필수 체크를 확인하세요. ({error})"
    elif enabled_by == BOT:
        # 새 커밋으로 등급이 올라갔다. 전에 이 게이트가 켠 자동 머지는 꺼야 한다.
        try:
            graphql(AUTO_OFF, id=fresh["node_id"])
            merge_note = "등급이 바뀌어 껐어요." if result["tier"] != "auto" else "observe 모드라 껐어요."
        except GateError as error:
            merge_note = f"끄지 못함. 직접 꺼 주세요. ({error})"
    body = render(result, merge_note=merge_note)
    upsert_comment(repo, number, body)
    step_summary(body)
    return merge_note


# ---------------------------------------------------------------- 로컬 리뷰 기록

def validate_review(raw, pr):
    """리뷰 JSON의 모양을 확인한다. (통과 여부, 문제 목록, 정리된 리뷰)"""
    problems = []
    if not isinstance(raw, dict):
        return False, ["리뷰는 JSON 객체여야 해요."], {}

    def text(value, name, limit=2000):
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{name}이(가) 비어 있어요.")
            return ""
        return value.strip()[:limit]

    review = {"summary": text(raw.get("summary"), "summary"), "steps": {}, "findings": []}
    steps = raw.get("steps") if isinstance(raw.get("steps"), dict) else {}
    for key, label in STEPS.items():
        item = steps.get(key) if isinstance(steps.get(key), dict) else {}
        verdict = item.get("verdict")
        if verdict not in VERDICTS:
            problems.append(f"steps.{key}.verdict는 ok, concern, block 중 하나여야 해요.")
        review["steps"][key] = {"verdict": verdict, "note": text(item.get("note"), f"steps.{key}.note ({label})", 600)}
    changed = {file["filename"] for file in pr["files"]}
    for index, item in enumerate(raw.get("findings") or []):
        if not isinstance(item, dict) or item.get("severity") not in SEVERITIES:
            problems.append(f"findings[{index}].severity는 block, fix, note 중 하나여야 해요.")
            continue
        if item.get("path") not in changed:
            problems.append(f"findings[{index}].path가 이 변경에 없는 파일이에요: {item.get('path')}")
            continue
        review["findings"].append({
            "severity": item["severity"], "path": item["path"],
            "line": item.get("line") if type(item.get("line")) is int else None,
            "rule": item.get("rule") if isinstance(item.get("rule"), str) else None,
            "body": text(item.get("body"), f"findings[{index}].body", 800), "resolved": item.get("resolved") is True,
        })
    plan = [entry for entry in raw.get("test_plan") or [] if isinstance(entry, str) and entry.strip()]
    if not plan:
        problems.append("test_plan에 실제로 확인한 방법을 한 줄 이상 적어 주세요.")
    review["test_plan"] = plan
    review["evidence"] = [entry for entry in raw.get("evidence") or [] if isinstance(entry, str) and entry.strip()]
    blocked = [f"{STEPS[key]} 단계가 '막음'" for key, item in review["steps"].items() if item["verdict"] == "block"]
    blocked += [f"풀리지 않은 '막음' 지적: {item['path']}" + (f":{item['line']}" if item["line"] else "")
                + f" · {item['body'][:60]}" for item in review["findings"]
                if item["severity"] == "block" and not item["resolved"]]
    return not problems and not blocked, problems + blocked, review


def record_path(repo, sha):
    return Path(repo, git(repo, "rev-parse", "--git-path", "pr-risk-gate").strip()) / f"{sha}.json"


def preflight(repo, base, cfg, *, review_file=None, waive=None, skip_checks=False, allow_dirty=False):
    pr = local_pr(repo, base)
    if not allow_dirty and git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        raise GateError("커밋하지 않은 변경이 있어요. 리뷰는 커밋된 내용만 봐요. 커밋하거나 --allow-dirty를 쓰세요.")
    result = classify(pr, cfg, local=True)
    record = {"version": VERSION, "head": pr["head"], "base": base, "tier": result["tier"],
              "created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "checks": [], "passed": False}
    problems = []
    if not skip_checks:
        for line in cfg.checks["commands"]:
            try:
                # 셸 한 줄 그대로 돌린다(npm 스크립트와 같은 성격). 명령은 기준 브랜치의 설정에서만 온다.
                done = subprocess.run(line, shell=True, cwd=repo, capture_output=True,
                                      timeout=cfg.checks["timeout_seconds"])
                exit_code = done.returncode
                tail = (done.stdout + done.stderr).decode("utf-8", "replace").strip().splitlines()[-5:]
            except subprocess.TimeoutExpired:
                exit_code, tail = 124, ["시간 초과"]
            record["checks"].append({"command": line, "exit": exit_code, "tail": tail})
            if exit_code:
                problems.append(f"검사 실패 (exit {exit_code}): {line}")
    if waive:
        record["waived"] = waive.strip()
    else:
        if not review_file:
            raise GateError("--review 리뷰.json 또는 --waive \"이유\" 중 하나가 필요해요.")
        try:
            raw = json.loads(Path(review_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise GateError(f"리뷰 JSON을 읽지 못했어요: {error}") from error
        ok, review_problems, record["review"] = validate_review(raw, pr)
        problems += review_problems
    record["passed"] = not problems
    out = [f"### 로컬 확인: {'통과' if record['passed'] else '보류'}", "",
           f"- 예상 등급: {TIERS[result['tier']][0]} `{result['tier']}` ({result['stats']['files']}개 파일, {result['stats']['lines']}줄)"]
    out += [f"- 검사 `{check['command']}`: exit {check['exit']}" for check in record["checks"]]
    if not record["checks"]:
        out.append("- 검사 명령: " + ("건너뜀" if skip_checks else "설정에 없음 (checks.commands)"))
    if waive:
        out.append(f"- 리뷰 생략: {record['waived']}")
    out += [f"- 문제: {problem}" for problem in problems]
    if record["passed"]:
        path = record_path(repo, pr["head"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        out.append(f"- 기록: {pr['head'][:12]} 커밋에 대해 저장함. 새 커밋을 올리면 다시 확인해야 해요.")
    print("\n".join(out))
    return record


def pr_body(repo):
    head = git(repo, "rev-parse", "HEAD").strip()
    path = record_path(repo, head)
    if not path.is_file():
        raise GateError("이 커밋의 확인 기록이 없어요. 먼저 preflight를 실행하세요.")
    record = json.loads(path.read_text(encoding="utf-8"))
    review = record.get("review") or {}
    out = ["## Summary", "", review.get("summary") or f"(리뷰 생략: {record.get('waived', '')})", "", "## Test plan", ""]
    out += [f"- [x] {entry}" for entry in review.get("test_plan", [])]
    out += [f"- [{'x' if not check['exit'] else ' '}] `{check['command']}` (exit {check['exit']})" for check in record["checks"]]
    out += ["", "## 증거", ""] + ([f"- {entry}" for entry in review.get("evidence", [])] or ["- 없음"])
    if review:
        out += ["", "## 사전 리뷰", "", "| 단계 | 판정 | 메모 |", "| --- | --- | --- |"]
        out += [f"| {STEPS[key]} | {VERDICTS.get(item['verdict'], '?')} | {item['note'].replace('|', '/')} |"
                for key, item in review["steps"].items()]
        for item in review["findings"]:
            where = item["path"] + (f":{item['line']}" if item["line"] else "")
            state = " (해결함)" if item["resolved"] else ""
            rule = f"[{item['rule']}] " if item["rule"] else ""
            out.append(f"- {SEVERITIES[item['severity']]}{state} · `{where}` · {rule}{item['body']}")
    out += ["", f"<sub>pr-risk-gate 로컬 확인 · {record['head'][:12]} · 예상 등급 {record['tier']} · 작성자 쪽 기록이라 독립 리뷰는 아니에요.</sub>"]
    print("\n".join(out))


def paths_report(repo, cfg):
    """저장소의 추적 파일 전체를 지금 설정으로 분류해 본다. 설정을 고친 뒤 올리기 전에 확인하는 용도."""
    groups = {}
    for name in git(repo, "ls-files", "-z").split("\0")[:-1]:
        groups.setdefault(classify_path(name, cfg), []).append(name)
    order = {"critical": 0, "review": 1, "conditional": 2, "safe": 3, "normal": 4}
    total = sum(len(names) for names in groups.values()) or 1
    print(f"설정 {cfg.source} 기준, 추적 파일 {total}개", "", "| 분류 | 근거 | 파일 | 예 |", "| --- | --- | --- | --- |", sep="\n")
    for (cls, why), names in sorted(groups.items(), key=lambda item: (order[item[0][0]], -len(item[1]))):
        print(f"| {cls} | {why} | {len(names)} | {', '.join(code(name, 50) for name in names[:3])} |")
    for cls in order:
        count = sum(len(names) for (kind, _), names in groups.items() if kind == cls)
        print(f"- {cls}: {count}개 ({count * 100 // total}%)")
    print("파일 하나의 분류예요. PR 등급은 그 PR이 건드린 파일 전부와 크기로 정해져요.")


def hook():
    """Claude Code PreToolUse 훅. `gh pr create`를 이 커밋의 통과 기록이 있을 때만 보낸다."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        command = (data.get("tool_input") or {}).get("command") or ""
    except (ValueError, AttributeError):
        return 0
    if not PR_CREATE.search(command):
        return 0
    cwd = data.get("cwd") or os.getcwd()
    try:
        head = git(cwd, "rev-parse", "HEAD").strip()
        path = record_path(cwd, head)
        if path.is_file() and json.loads(path.read_text(encoding="utf-8")).get("passed"):
            return 0
    except (GateError, OSError, ValueError):
        return 0  # Git 저장소가 아니거나 기록을 읽을 수 없으면 막지 않는다.
    print(f"pr-risk-gate: 커밋 {head[:12]}의 로컬 확인 기록이 없어 PR 생성을 멈췄어요. "
          "pr-risk-gate 스킬의 '로컬 리뷰' 순서(5단계 리뷰 JSON 작성 → gate.py preflight)를 먼저 하세요. "
          "사용자가 생략하라고 했으면 preflight --waive \"이유\"로 기록을 남기면 돼요.", file=sys.stderr)
    return 2


def sweep(repo, cfg, *, merge):
    rows = []
    for item in gh(f"repos/{repo}/pulls?state=open&per_page=100", paginate=True):
        if item.get("draft"):
            continue
        pr = fetch_pr(repo, item["number"])
        result = classify(pr, cfg)
        ci = ci_status(repo, pr["head"])
        action = ""
        if merge and result["tier"] == "auto" and ci == "passed":
            done = gh(pull_endpoint(repo, pr["number"]) + "/merge", method="PUT",
                      data={"sha": pr["head"], "merge_method": cfg.method})
            action = "머지함" if (done or {}).get("merged") else "머지 실패"
        elif result["tier"] == "auto":
            action = "머지 가능" if ci == "passed" else f"CI {ci}"
        why = (result["reasons"] + result["blockers"])[0]
        rows.append((result["tier"], pr["number"], pr["title"], ci, why, action))
    order = {"critical": 0, "review": 1, "auto": 2}
    print("| PR | 등급 | CI | 이유 | 조치 |", "| --- | --- | --- | --- | --- |", sep="\n")
    for tier, number, title, ci, why, action in sorted(rows, key=lambda row: (order[row[0]], row[1])):
        print(f"| #{number} {title.replace('|', '/')[:60]} | {TIERS[tier][0]} {tier} | {ci} | {why} | {action} |")
    if not rows:
        print("| 열린 PR 없음 | | | | |")


# ---------------------------------------------------------------- CLI

def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    default_config = ".github/pr-risk-gate/config.toml"
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    def add(name, text):
        item = sub.add_parser(name, help=text)
        item.add_argument("--config", help=f"설정 파일 (기본: 저장소의 {default_config})")
        return item

    local = add("local", "로컬 브랜치의 등급을 미리 본다")
    local.add_argument("repo", type=Path)
    local.add_argument("--base", required=True)
    local.add_argument("--head", default="HEAD")
    local.add_argument("--json", action="store_true")
    pre = add("preflight", "검사 명령을 돌리고 리뷰 JSON을 확인해 이 커밋의 통과 기록을 남긴다")
    pre.add_argument("repo", type=Path)
    pre.add_argument("--base", required=True)
    pre.add_argument("--review", type=Path, help="5단계 리뷰 JSON")
    pre.add_argument("--waive", help="리뷰를 생략하는 이유 (사용자가 말했을 때만)")
    pre.add_argument("--skip-checks", action="store_true")
    pre.add_argument("--allow-dirty", action="store_true")
    listing = add("paths", "저장소의 파일들이 지금 설정(작업 폴더 사본)으로 어떻게 분류되는지 본다")
    listing.add_argument("repo", type=Path)
    body = sub.add_parser("pr-body", help="통과 기록으로 PR 본문을 만든다")
    body.add_argument("repo", type=Path)
    sub.add_parser("hook", help="Claude Code PreToolUse 훅 (stdin으로 JSON을 받는다)")
    ci = add("ci", "GitHub PR 하나를 분류한다 (--post: 라벨과 코멘트 게시)")
    ci.add_argument("repo")
    ci.add_argument("number", type=int)
    ci.add_argument("--head", required=True)
    ci.add_argument("--post", action="store_true")
    sw = add("sweep", "열린 PR을 등급별로 나열한다 (--merge: auto이고 CI가 통과한 PR을 머지)")
    sw.add_argument("--repo", required=True)
    sw.add_argument("--merge", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.action == "hook":
            return hook()
        if args.action == "pr-body":
            pr_body(args.repo)
            return 0
        if args.action in ("local", "preflight"):
            cfg = load_config(args.config) if args.config else load_config_at(args.repo, args.base, default_config)
        elif args.action == "ci":
            cfg = load_config(args.config or Path(__file__).resolve().parent / "config.toml")
            ref = os.environ.get("PR_GATE_REF", "")
            if ref and not args.config and "없음" not in cfg.source:
                # 워크플로가 받아 온 사본이다. 러너의 임시 경로 대신 어느 커밋의 설정인지 적는다.
                cfg.source = f"{default_config}@{ref[:7]}"
        else:
            cfg = load_config(args.config or default_config)
        if args.action == "paths":
            paths_report(args.repo, load_config(args.config or Path(args.repo, default_config)))
        elif args.action == "local":
            pr = local_pr(args.repo, args.base, args.head)
            if not pr["files"]:
                raise GateError(f"{args.base}와 {args.head} 사이에 바뀐 파일이 없어요. 설정만 확인하려면 paths 명령을 쓰세요.")
            result = classify(pr, cfg, local=True)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
        elif args.action == "preflight":
            record = preflight(args.repo, args.base, cfg, review_file=args.review, waive=args.waive,
                               skip_checks=args.skip_checks, allow_dirty=args.allow_dirty)
            return 0 if record["passed"] else 1
        elif args.action == "ci":
            run_ci(args.repo, args.number, args.head, cfg, post=args.post)
        elif args.action == "sweep":
            sweep(args.repo, cfg, merge=args.merge)
    except GateError as error:
        print(f"pr-risk-gate: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
