#!/usr/bin/env python3
"""pr-risk-gate의 학습 도구: 과거 기록에서 규칙 후보를 모으고(learn), 분류가 맞았는지 되짚는다(audit).

둘 다 읽기만 한다. Python 3.11+, 로그인된 gh. learn의 --git은 로컬 Git 기록도 본다.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate  # noqa: E402

FIX = re.compile(r"^\s*(revert|hotfix|rollback|fix)\b|\b(revert|hotfix|rollback|되돌|롤백|핫픽스)", re.IGNORECASE)
REVERT = re.compile(r"^\s*revert\b|\breverts?\s+#\d+|되돌", re.IGNORECASE)  # 커밋 제목 한 줄에만 쓴다
# PR은 본문이 길어서 "되돌"과 아무 "#N"을 따로 찾으면 무관한 PR이 걸린다. 되돌린다고 말한 그 자리의 번호만 읽는다.
REVERT_TITLE = re.compile(r"^\s*revert\b|되돌|롤백", re.IGNORECASE)
REVERTS_REF = re.compile(r"\breverts?\s+(?:pr\s+)?(?:[\w.-]+/[\w.-]+)?#(\d+)", re.IGNORECASE)
REF_REVERTED = re.compile(r"#(\d+)\s*(?:을|를|의\s*변경을?)?\s*(?:되돌|롤백)")


def reverted_numbers(title, body):
    """(되돌림 PR인가, 되돌린 PR 번호들)."""
    numbers = {int(n) for n in REVERTS_REF.findall(title + "\n" + body) + REF_REVERTED.findall(title + "\n" + body)}
    in_title = bool(REVERT_TITLE.search(title))
    if in_title:
        numbers |= {int(n) for n in re.findall(r"#(\d+)", title)}
    return in_title or bool(numbers), numbers


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def area(path, depth=2):
    parts = path.split("/")
    return "/".join(parts[:depth]) if len(parts) > depth else "/".join(parts[:-1]) or "(루트)"


def merged_prs(repo, days, limit):
    """기간 안에 머지된 PR을 최근 것부터. 파일 목록까지 붙인다."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    root = gate.pull_endpoint(repo, 1).rsplit("/", 1)[0]
    found, page = [], 1
    while len(found) < limit:
        batch = gate.gh(f"{root}?state=closed&sort=updated&direction=desc&per_page=100&page={page}")
        recent = [item for item in batch if when(item["updated_at"]) >= cutoff]
        found += [item for item in recent if item.get("merged_at") and when(item["merged_at"]) >= cutoff]
        if len(batch) < 100 or len(recent) < len(batch):
            break
        page += 1
    result = []
    for item in sorted(found, key=lambda item: item["merged_at"], reverse=True)[:limit]:
        files = gate.gh(gate.pull_endpoint(repo, item["number"]) + "/files?per_page=100", paginate=True)
        result.append(gate.normalize(item, files))
    return result


def learn(repo, days, git_dir, limit):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    comments = gate.gh(f"repos/{repo}/pulls/comments?sort=created&direction=desc&since={since}&per_page=100",
                       paginate=True)[:limit]
    areas = defaultdict(list)
    for item in comments:
        body = " ".join((item.get("body") or "").split())
        if not body or body.startswith(gate.MARKER) or not item.get("path"):
            continue
        login = (item.get("user") or {}).get("login", "")
        areas[area(item["path"])].append({
            "path": item["path"], "line": item.get("line") or item.get("original_line"),
            "author": login, "bot": login.endswith("[bot]"), "url": item.get("html_url"), "body": body[:400],
        })
    review_areas = [{"area": name, "comments": len(items), "people": len({i["author"] for i in items if not i["bot"]}),
                     "samples": items[:6]} for name, items in sorted(areas.items(), key=lambda kv: -len(kv[1]))]

    fixes, per_file = [], Counter()
    if git_dir:
        log = gate.git(git_dir, "log", f"--since={days} days ago", "--no-merges", "--name-only",
                       "--format=%x1e%H%x1f%s")
        for chunk in log.split("\x1e")[1:]:
            head, _, names = chunk.partition("\n")
            sha, _, subject = head.partition("\x1f")
            if not FIX.search(subject):
                continue
            files = [name for name in names.splitlines() if name.strip()]
            fixes.append({"sha": sha[:12], "subject": subject, "revert": bool(REVERT.search(subject)), "files": files[:30]})
            per_file.update(files)
    reverted = {name for item in fixes if item["revert"] for name in item["files"]}
    # 그 뒤에 지워지거나 옮겨진 파일은 뺀다. 없는 파일을 hotspots에 적어 봐야 걸릴 PR이 없다.
    alive = set(gate.git(git_dir, "ls-files", "-z").split("\0")) if git_dir else set()
    hotspots = [{"path": name, "fix_commits": count, "reverted": name in reverted}
                for name, count in per_file.most_common() if name in alive and (count >= 2 or name in reverted)][:40]
    return {"repo": repo, "days": days, "review_comments": sum(len(v) for v in areas.values()),
            "review_areas": review_areas[:25], "fix_commits": fixes[:60], "hotspot_candidates": hotspots}


def audit(repo, days, limit, cfg, fix_days):
    prs = merged_prs(repo, days, limit)
    rows = []
    for pr in prs:
        result = gate.classify(pr, cfg)
        rows.append({"number": pr["number"], "title": pr["title"], "merged_at": pr["merged_at"],
                     "tier": result["tier"], "why": (result["reasons"] + result["blockers"])[:2],
                     "files": {f["filename"] for f in pr["files"]}, "body": pr["body"],
                     "normal": [f["path"] for f in result["files"] if f["class"] == "normal"],
                     "reverted_by": None, "fixed_by": None})
    by_number = {row["number"]: row for row in rows}
    ordered = sorted(rows, key=lambda row: row["merged_at"])
    for index, later in enumerate(ordered):
        is_revert, numbers = reverted_numbers(later["title"], later["body"])
        if is_revert:
            for number in numbers:
                if number in by_number and number != later["number"]:
                    by_number[number]["reverted_by"] = later["number"]
            continue  # 되돌림 PR은 되돌린 대상만 가리킨다. 같은 파일을 건드린 다른 PR의 "수정"으로 세지 않는다
        if not FIX.search(later["title"]):
            continue
        for earlier in ordered[:index]:
            close = when(later["merged_at"]) - when(earlier["merged_at"]) <= timedelta(days=fix_days)
            if close and earlier["files"] & later["files"] and not earlier["fixed_by"]:
                earlier["fixed_by"] = later["number"]

    tiers = {tier: {"prs": 0, "reverted": 0, "fixed_soon": 0} for tier in gate.TIERS}
    areas = defaultdict(lambda: {"prs": 0, "bad": 0})
    auto_areas = Counter()
    for row in rows:
        bucket = tiers[row["tier"]]
        bucket["prs"] += 1
        bucket["reverted"] += bool(row["reverted_by"])
        bucket["fixed_soon"] += bool(row["fixed_by"]) and not row["reverted_by"]
        if row["tier"] == "auto":
            auto_areas.update({area(path) for path in row["files"]})
        for name in {area(path) for path in row["normal"]}:
            areas[name]["prs"] += 1
            areas[name]["bad"] += bool(row["reverted_by"] or row["fixed_by"])
    try:  # 그 뒤에 없어진 폴더를 넓힐 후보로 내지 않으려고 지금의 파일 목록을 본다
        tree = [item["path"] for item in gate.gh(f"repos/{repo}/git/trees/HEAD?recursive=1")["tree"]]
    except (gate.GateError, KeyError, TypeError):
        tree = None

    def exists(name):
        return tree is None or name == "(루트)" or any(path.startswith(name + "/") for path in tree)

    return {
        "repo": repo, "days": days, "prs": len(rows), "tiers": tiers,
        "auto_misses": [{k: row[k] for k in ("number", "title", "reverted_by", "fixed_by")}
                        for row in rows if row["tier"] == "auto" and (row["reverted_by"] or row["fixed_by"])],
        "areas": [{"area": name, **stats, "exists": exists(name)}
                  for name, stats in sorted(areas.items(), key=lambda kv: -kv[1]["prs"])][:20],
        "auto_areas": [{"area": name, "prs": count} for name, count in auto_areas.most_common(10)],
        "rows": [{k: row[k] for k in ("number", "title", "tier", "why", "reverted_by", "fixed_by")} for row in rows],
    }


def render_audit(report, cfg):
    total = report["prs"] or 1
    out = [f"## 백테스트: {report['repo']} · 최근 {report['days']}일 · 머지된 PR {report['prs']}건", "",
           f"지금 설정({cfg.source})을 그때 썼다면 어떻게 나뉘었을지 본 것이에요.", "",
           "| 등급 | PR | 비율 | 되돌려짐 | 곧 수정됨 |", "| --- | --- | --- | --- | --- |"]
    for tier, stats in report["tiers"].items():
        out.append(f"| {gate.TIERS[tier][0]} {tier} | {stats['prs']} | {stats['prs'] * 100 // total}% "
                   f"| {stats['reverted']} | {stats['fixed_soon']} |")
    out += ["", "'곧 수정됨'은 같은 파일을 건드린 fix 제목의 PR이 며칠 안에 머지됐다는 뜻이에요. 의심 신호이고 확정은 아니에요."]
    if report["auto_areas"]:
        # 되돌림 0건은 "안전했다"가 아니라 "아직 안 터졌다"일 수 있다. 무엇이 자동으로 지나갔을지 직접 보게 한다.
        out += ["", "**auto였을 PR이 건드린 곳**"]
        out += [f"- `{item['area']}/`: {item['prs']}건" for item in report["auto_areas"]]
        out += ["사람이 보지 않아도 되는 곳인지 확인하세요. 제품이 글인 저장소(스킬, 프롬프트 등)라면 "
                "그 폴더를 `paths.review`에 넣어야 해요."]
    if report["auto_misses"]:
        out += ["", "**auto였을 PR 중 사고가 의심되는 것 (허용 목록을 좁힐 후보)**"]
        out += [f"- #{row['number']} {row['title']} → #{row['reverted_by'] or row['fixed_by']}" for row in report["auto_misses"]]
    promote = [item for item in report["areas"] if item["prs"] >= 5 and not item["bad"] and item["exists"]]
    if promote:
        out += ["", "**허용 목록을 넓힐 후보 (PR 5건 이상, 사고 의심 0건)**"]
        out += [f"- `{item['area']}/`: {item['prs']}건" for item in promote]
        out += ["표본이 작아요. 넓히기 전에 그 폴더가 무엇을 하는지 직접 확인하고, 실행되지 않는 형식부터 넓히세요."]
    if report["prs"] < 20:
        out += ["", f"PR이 {report['prs']}건뿐이라 비율을 믿기 어려워요. 등급 조정 근거로 쓰기엔 부족해요."]
    return "\n".join(out)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("learn", help="리뷰 댓글과 수정 커밋에서 규칙·hotspot 후보를 모은다")
    one.add_argument("--repo", required=True, help="OWNER/REPO")
    one.add_argument("--git", type=Path, help="로컬 checkout 경로 (수정·되돌림 커밋을 본다)")
    one.add_argument("--days", type=int, default=180)
    one.add_argument("--max-comments", type=int, default=1000)
    one.add_argument("--out", type=Path, default=Path("review-candidates.json"))
    two = sub.add_parser("audit", help="머지된 PR에 지금 설정을 적용해 본다 (백테스트)")
    two.add_argument("--repo", required=True)
    two.add_argument("--config", type=Path, default=Path(".github/pr-risk-gate/config.toml"))
    two.add_argument("--days", type=int, default=90)
    two.add_argument("--max", type=int, default=200)
    two.add_argument("--fix-days", type=int, default=7)
    two.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "learn":
            data = learn(args.repo, args.days, args.git, args.max_comments)
            args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"리뷰 댓글 {data['review_comments']}개(폴더 {len(data['review_areas'])}곳), "
                  f"수정·되돌림 커밋 {len(data['fix_commits'])}개, hotspot 후보 {len(data['hotspot_candidates'])}개 → {args.out}")
        else:
            cfg = gate.load_config(args.config)
            report = audit(args.repo, args.days, args.max, cfg, args.fix_days)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_audit(report, cfg))
    except gate.GateError as error:
        print(f"pr-risk-gate: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
