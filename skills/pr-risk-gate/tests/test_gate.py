"""pr-risk-gate 테스트. 네트워크를 쓰지 않는다: Git은 임시 저장소, GitHub은 가짜 gh.

실행: python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT / "scripts"))
import gate  # noqa: E402
import learn  # noqa: E402

GATE = KIT / "scripts" / "gate.py"
INSTALL = KIT / "scripts" / "install.py"
CFG = gate.Config()
EVENT_LINE = "  {}:" + chr(10)  # 워크플로의 on: 아래 줄


def file(name, additions=3, deletions=1, status="modified", patch=None, previous=None):
    return {"filename": name, "previous_filename": previous, "status": status,
            "additions": additions, "deletions": deletions, "patch": patch or ""}


def pr(*files, **extra):
    base = {"number": 7, "title": "t", "author": "me", "association": "OWNER", "labels": [],
            "fork": False, "files": list(files)}
    return base | extra


def tier(*files, cfg=CFG, **extra):
    return gate.classify(pr(*files, **extra), cfg)["tier"]


def out(function, *args, **kwargs):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = function(*args, **kwargs)
    return result, buffer.getvalue()


class Paths(unittest.TestCase):
    def test_globs(self):
        self.assertTrue(gate.glob_re("**/*.md").match("README.md"))
        self.assertTrue(gate.glob_re("**/*.md").match("a/b/c.MD"))
        self.assertTrue(gate.glob_re("docs/**/*.png").match("docs/x.png"))
        self.assertTrue(gate.glob_re("docs/**/*.png").match("docs/a/b/x.png"))
        self.assertFalse(gate.glob_re("docs/**/*.png").match("src/docs/x.png"))
        self.assertFalse(gate.glob_re("*.md").match("a/b.md"))
        self.assertTrue(gate.glob_re(".github/**").match(".github/workflows/ci.yml"))

    def test_names_that_slipped_through_name_based_scoring(self):
        # 이름에 test·spec·docs가 들어가도 민감 경로는 민감 경로다.
        for path in (".github/workflows/test.yml", ".github/workflows/docs.yml", ".github/ISSUE_TEMPLATE/bug.md",
                     "src/payments/test_helper.py", "src/auth/spec_loader.py", "src/authentication/session.py",
                     "src/login/handler.py", "terraform/main.tf", "Dockerfile", "api/Dockerfile.prod",
                     "db/schema.sql", "package.json", "web/package.json", "src/AuthService.ts",
                     "src/authservice.ts", "src/oauth/token.ts", "infra/k8s/prod.yaml", "SRC/Auth/x.py",
                     ".claude/settings.json", "REVIEW.md", ".env.production"):
            self.assertEqual(gate.classify_path(path, CFG)[0], "critical", path)

    def test_ordinary_and_safe_paths(self):
        for path in ("app/docs/handler.py", "src/middleware.ts", "src/author/list.py", "src/tokenizer.py",
                     "tests/test_cart.py", "src/cart.css", "docs/build.py", "docs/logo.svg"):
            self.assertEqual(gate.classify_path(path, CFG)[0], "normal", path)
        for path in ("README.md", "docs/security.md", "AUTHORS.md", "docs/img/login-flow.png", "a/b/guide.rst"):
            self.assertEqual(gate.classify_path(path, CFG)[0], "safe", path)

    def test_agent_instructions_are_never_auto_even_though_they_are_markdown(self):
        for path in ("CLAUDE.md", "apps/web/AGENTS.md", "skills/frontend-skill/SKILL.md",
                     "skills/frontend-skill/references/web-pages.md", "my-skill/SKILL.md", "src/prompts/system.md"):
            self.assertEqual(gate.classify_path(path, CFG)[0], "review", path)
        self.assertEqual(gate.classify_path(".mcp.json", CFG)[0], "critical")
        self.assertEqual(gate.classify_path(".claude/skills/x/SKILL.md", CFG)[0], "critical")  # critical이 먼저

    def test_tokens(self):
        self.assertIn("auth", gate.tokens("src/OAuth2Client.ts"))
        self.assertIn("k8s", gate.tokens("infra/k8s/x.yaml"))
        self.assertTrue(gate.is_test("src/cart.test.ts"))
        self.assertTrue(gate.is_test("pkg/__tests__/a.js"))
        self.assertFalse(gate.is_test("src/latest.py"))


class Tiers(unittest.TestCase):
    def test_default_is_review_and_only_listed_paths_are_auto(self):
        self.assertEqual(tier(file("README.md")), "auto")
        self.assertEqual(tier(file("README.md"), file("src/cart.py")), "review")
        self.assertEqual(tier(file("src/cart.py")), "review")
        self.assertEqual(tier(file("README.md"), file("src/auth/x.py")), "critical")
        self.assertEqual(tier(), "review")

    def test_review_list_blocks_auto_without_raising_to_critical(self):
        result = gate.classify(pr(file("README.md"), file("skills/frontend-skill/SKILL.md")), CFG)
        self.assertEqual(result["tier"], "review")
        self.assertIn("항상 사람이 보는 파일 1개: `skills/frontend-skill/SKILL.md`", result["blockers"])
        self.assertFalse(any("테스트" in item for item in result["attention"]))  # 글만 바뀐 PR에 테스트를 묻지 않는다
        script = gate.classify(pr(file("skills/pdf/scripts/fill.py")), CFG)
        self.assertTrue(any("테스트 변경이 없음" in item for item in script["attention"]))
        product = gate.Config({"paths": {"review": ["docs/pricing/**"]}})
        self.assertEqual(tier(file("docs/pricing/plans.md"), cfg=product), "review")
        self.assertEqual(tier(file("skills/x/SKILL.md"), cfg=product), "auto")  # 목록을 바꾸면 기본값은 사라진다

    def test_auto_blockers(self):
        self.assertEqual(tier(file("README.md", additions=400)), "review")
        self.assertEqual(tier(*[file(f"docs/{n}.md") for n in range(16)]), "review")
        self.assertEqual(tier(file("README.md"), association="CONTRIBUTOR"), "review")
        self.assertEqual(tier(file("README.md"), association="NONE", fork=True), "review")
        self.assertEqual(tier(file("README.md"), incomplete=True), "review")
        self.assertEqual(tier(file("README.md"), labels=["gate:hold"]), "critical")
        self.assertEqual(tier(file("docs/a.md", previous="src/auth/a.md.py")), "critical")

    def test_bot_allowlist_still_needs_safe_files(self):
        cfg = gate.Config({"authors": {"auto_bots": ["dependabot[bot]"]}})
        bot = {"author": "dependabot[bot]", "association": "NONE"}
        self.assertEqual(tier(file("README.md"), cfg=cfg, **bot), "auto")
        self.assertEqual(tier(file("package.json"), cfg=cfg, **bot), "critical")

    def test_widened_safe_list_keeps_critical_first_and_watches_tests(self):
        cfg = gate.Config({"paths": {"safe": ["tests/**", "**/*.md"], "hotspots": ["docs/pricing.md"]}})
        self.assertEqual(tier(file("tests/test_cart.py"), cfg=cfg), "auto")
        self.assertEqual(tier(file("tests/auth/test_login.py"), cfg=cfg), "critical")
        self.assertEqual(tier(file("tests/test_cart.py", status="removed", additions=0, deletions=40), cfg=cfg), "review")
        self.assertEqual(tier(file("tests/test_cart.py", additions=2, deletions=30), cfg=cfg), "review")
        result = gate.classify(pr(file("docs/pricing.md")), cfg)
        self.assertEqual(result["tier"], "review")
        self.assertTrue(any("되돌림" in item for item in result["attention"]))

    def test_code_is_auto_only_with_tests_small_and_clean(self):
        cfg = gate.Config({"paths": {"safe_with_tests": ["src/ui/**"]}})
        code, test = file("src/ui/button.tsx"), file("src/ui/button.test.tsx")
        self.assertEqual(tier(code, test, cfg=cfg), "auto")
        self.assertEqual(tier(code, cfg=cfg), "review")
        self.assertEqual(tier(code, file("tests/other.test.ts", additions=0, deletions=2), cfg=cfg), "review")
        self.assertEqual(tier(file("src/ui/button.tsx", additions=130), test, cfg=cfg), "review")
        self.assertEqual(tier(code, test, file("src/api/client.ts"), cfg=cfg), "review")
        self.assertEqual(tier(file("src/ui/LoginForm.tsx"), test, cfg=cfg), "critical")
        sloppy = file("src/ui/button.tsx", patch="@@ -1,0 +1,1 @@\n+// TODO: 나중에")
        self.assertEqual(tier(sloppy, test, cfg=cfg), "review")
        self.assertEqual(tier(file("src/cart.test.ts"), cfg=cfg), "review")

    def test_content_notes_and_render(self):
        patch = "@@ -10,2 +10,4 @@\n context\n+try:\n+    risky()\n+except:\n+    time.sleep(3)  # TODO"
        result = gate.classify(pr(file("src/cart.py", patch=patch)), CFG)
        self.assertEqual([(n["line"], n["label"]) for n in result["notes"]],
                         [(13, "예외를 삼킬 수 있음"), (14, "sleep으로 타이밍을 맞춤")])
        text = gate.render(result, merge_note="켬")
        self.assertTrue(text.startswith(gate.MARKER))
        self.assertIn("`review`", text)
        self.assertIn("`src/cart.py:13`", text)
        self.assertIn("테스트 변경이 없음", text)
        self.assertNotIn("@", gate.code("ping `@team`").replace("@team", ""))

    def test_content_notes_skip_ordinary_lines(self):
        def labels(*lines, name="src/cart.py"):
            patch = "@@ -1,0 +1,%d @@\n" % len(lines) + "\n".join("+" + line for line in lines)
            return [note["label"] for note in gate.classify(pr(file(name, patch=patch)), CFG)["notes"]]
        # 종류를 지정한 except, 설명문 속의 낱말 TODO는 임시 처리가 아니다.
        self.assertEqual(labels("    except GateError:", "    except (OSError, ValueError) as error:",
                                "# 조건: except: pass, TODO, 건너뛴 테스트가 없다", "todo_list = []"), [])
        self.assertEqual(labels("except:", "except Exception as error:", "except KeyError: pass",
                                "# TODO: 나중에", "raise NotImplementedError  # FIXME", "TODO(kim): 한도 확인"),
                         ["예외를 삼킬 수 있음"] * 3 + ["미완 표시"] * 3)
        self.assertEqual(labels("except:", "# TODO: x", name=".github/pr-risk-gate/gate.py"), [])


class Settings(unittest.TestCase):
    def test_template_equals_defaults(self):
        template = tomllib.loads((KIT / "assets" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(gate.Config(template).data, gate.DEFAULTS)

    def test_bad_settings_are_errors_not_silently_ignored(self):
        for bad in ({"mood": "x"}, {"paths": {"saef": []}}, {"mode": "merge-everything"},
                    {"paths": {"safe": "**"}}, {"limits": {"auto_max_lines": "many"}}, {"version": 2}):
            with self.assertRaises(gate.GateError, msg=str(bad)):
                gate.Config(bad)

    def test_missing_file_uses_defaults(self):
        self.assertEqual(gate.load_config("nope/config.toml").mode, "observe")


REVIEW = {
    "summary": "장바구니 합계가 음수가 되지 않게 해요.",
    "steps": {key: {"verdict": "ok", "note": "확인함"} for key in gate.STEPS},
    "findings": [{"severity": "fix", "path": "src/cart.py", "line": 2, "rule": "R-01", "body": "경계값 테스트 추가"}],
    "test_plan": ["python -c \"print(1)\""], "evidence": [],
}


class Repo:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.write("README.md", "# demo\n")
        self.write("src/cart.py", "def total(items):\n    return sum(items)\n")
        self.commit("init")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True).stdout

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def hook(self, command):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.root)})
        return subprocess.run([sys.executable, str(GATE), "hook"], input=payload.encode(), capture_output=True)


class Local(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo(Path(self.tmp.name) / "repo")
        self.review = Path(self.tmp.name) / "review.json"
        self.review.write_text(json.dumps(REVIEW, ensure_ascii=False), encoding="utf-8")

    def branch(self):
        self.repo.git("checkout", "-q", "-b", "feat/cart")
        self.repo.write("src/cart.py", "def total(items):\n    return max(0, sum(items))\n")
        self.repo.commit("음수 합계를 막아요")

    def test_local_tier_from_diff(self):
        self.branch()
        code, text = out(gate.main, ["local", str(self.repo.root), "--base", "main"])
        self.assertEqual(code, 0)
        self.assertIn("`review`", text)
        self.repo.git("checkout", "-q", "main")
        self.repo.git("checkout", "-q", "-b", "docs")
        self.repo.write("README.md", "# demo\n\n설명\n")
        self.repo.commit("문서")
        self.assertIn("`auto`", out(gate.main, ["local", str(self.repo.root), "--base", "main"])[1])

    def test_hook_blocks_until_preflight_passes_for_this_commit(self):
        self.branch()
        self.assertEqual(self.repo.hook("git status").returncode, 0)
        self.assertEqual(self.repo.hook('git commit -m "docs: gh pr create 쓰는 법"').returncode, 0)
        self.assertEqual(self.repo.hook("GH_PAGER= gh pr create --fill").returncode, 2)
        blocked = self.repo.hook("gh pr create --fill")
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("preflight", blocked.stderr.decode("utf-8"))
        code, text = out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review)])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.repo.hook("cd . && gh pr create --title x").returncode, 0)
        body = out(gate.main, ["pr-body", str(self.repo.root)])[1]
        for expected in ("## Summary", "## Test plan", "[R-01]", "| 의도 |"):
            self.assertIn(expected, body)
        self.repo.write("src/cart.py", "def total(items):\n    return 0\n")
        self.repo.commit("나중에 고침")
        self.assertEqual(self.repo.hook("gh pr create --fill").returncode, 2)

    def test_preflight_holds_on_blocking_review_failed_check_or_dirty_tree(self):
        self.branch()
        bad = REVIEW | {"findings": [{"severity": "block", "path": "src/cart.py", "body": "버그"}]}
        self.review.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        code, text = out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review)])
        self.assertEqual(code, 1)
        self.assertIn("막음", text)
        self.assertEqual(self.repo.hook("gh pr create").returncode, 2)

        self.review.write_text(json.dumps(REVIEW, ensure_ascii=False), encoding="utf-8")
        config = self.repo.root / "gate.toml"
        config.write_text('[checks]\ncommands = ["exit 3"]\n', encoding="utf-8")
        code, text = out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review),
                                     "--config", str(config), "--allow-dirty"])
        self.assertEqual(code, 1)
        self.assertIn("exit 3", text)
        self.repo.write("src/cart.py", "# 커밋하지 않은 수정")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review)])
        self.assertEqual(code, 1)
        self.assertIn("커밋하지 않은", err.getvalue())

    def test_paths_report_and_empty_diff(self):
        text = out(gate.main, ["paths", str(self.repo.root)])[1]
        self.assertIn("| safe |", text)
        self.assertIn("`README.md`", text)
        self.assertIn("- normal: 1개 (50%)", text)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = out(gate.main, ["local", str(self.repo.root), "--base", "main"])
        self.assertEqual(code, 1)
        self.assertIn("paths", err.getvalue())

    def test_waive_records_reason(self):
        self.branch()
        code, text = out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--waive", "오타 수정"])
        self.assertEqual(code, 0)
        self.assertIn("오타 수정", out(gate.main, ["pr-body", str(self.repo.root)])[1])

    def test_branch_cannot_loosen_its_own_config(self):
        self.repo.write(".github/pr-risk-gate/config.toml", 'version = 1\n[checks]\ncommands = []\n')
        self.repo.commit("게이트 설치")
        self.branch()
        self.repo.write(".github/pr-risk-gate/config.toml", '[paths]\nsafe = ["**"]\ncritical = []\ncritical_keywords = []\n')
        self.repo.commit("설정을 느슨하게")
        text = out(gate.main, ["local", str(self.repo.root), "--base", "main"])[1]
        self.assertIn("`critical`", text)
        self.assertIn("config.toml@main", text)

    def test_review_validation(self):
        changed = pr(file("src/cart.py"))
        self.assertTrue(gate.validate_review(REVIEW, changed)[0])
        cases = [REVIEW | {"summary": " "}, REVIEW | {"test_plan": []}, {k: v for k, v in REVIEW.items() if k != "steps"},
                 REVIEW | {"findings": [{"severity": "fix", "path": "other.py", "body": "x"}]},
                 REVIEW | {"steps": REVIEW["steps"] | {"design": {"verdict": "block", "note": "구조를 깸"}}}, []]
        for case in cases:
            self.assertFalse(gate.validate_review(case, changed)[0], case)
        resolved = REVIEW | {"findings": [{"severity": "block", "path": "src/cart.py", "body": "x", "resolved": True}]}
        self.assertTrue(gate.validate_review(resolved, changed)[0])


class FakeGitHub:
    """gate.gh와 gate.graphql 자리에 들어간다. 호출을 기록하고 저장된 PR을 돌려준다."""

    def __init__(self, pulls, checks=None):
        self.pulls = {item["number"]: item for item in pulls}
        self.checks = checks or {}
        self.comments, self.calls, self.repo_labels, self.graphql_error = [], [], [], None
        self.read_only = False

    def gh(self, endpoint, *, paginate=None, method="GET", data=None):
        self.calls.append((method, endpoint))
        if self.read_only and method != "GET":
            raise gate.GateError("gh 실패 (exit 1): gh: Resource not accessible by integration (HTTP 403)")
        number = int(match.group(1)) if (match := re.search(r"/(?:pulls|issues)/(\d+)", endpoint)) else None
        if method == "GET":
            if endpoint.endswith("/files?per_page=100"):
                return self.pulls[number]["_files"]
            if "pulls/comments" in endpoint:
                return self.review_comments
            if "/comments" in endpoint:
                return self.comments
            if "/check-runs" in endpoint:
                sha = endpoint.split("/commits/")[1].split("/")[0]
                return [{"name": "ci", "status": "completed", "conclusion": self.checks.get(sha, "success")}]
            if endpoint.endswith("/status"):
                return {"total_count": 0, "state": "pending"}
            if "/labels" in endpoint:
                return [{"name": name} for name in self.repo_labels]
            if "/git/trees/" in endpoint:
                return {"tree": [{"path": "README.md"}, {"path": "docs/a.md"}]}
            if "pulls?state=open" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "open"]
            if "pulls?state=closed" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "closed"]
            return self.pulls[number]
        if method == "POST" and endpoint.endswith("/labels") and "issues" not in endpoint:
            self.repo_labels.append(data["name"])
        elif method == "POST" and endpoint.endswith("/labels"):
            self.pulls[number]["labels"] += [{"name": name} for name in data["labels"]]
        elif method == "DELETE":
            gone = endpoint.rsplit("/", 1)[1].replace("%3A", ":")
            self.pulls[number]["labels"] = [item for item in self.pulls[number]["labels"] if item["name"] != gone]
        elif method == "POST" and endpoint.endswith("/comments"):
            self.comments.append({"id": len(self.comments) + 1, "user": {"login": gate.BOT}, "body": data["body"]})
        elif method == "PATCH":
            self.comments[0]["body"] = data["body"]
        elif method == "PUT":
            self.pulls[number]["state"] = "closed"
            return {"merged": True}
        return None

    def graphql(self, query, **variables):
        self.calls.append(("GRAPHQL", "enable" if "enablePullRequestAutoMerge" in query else "disable"))
        if self.graphql_error:
            raise gate.GateError(self.graphql_error)

    def did(self, method, fragment=""):
        return [call for call in self.calls if call[0] == method and fragment in call[1]]


def raw_pr(number, files, **extra):
    base = {"number": number, "title": f"PR {number}", "body": "", "state": "open", "draft": False,
            "user": {"login": "me"}, "author_association": "OWNER", "labels": [], "node_id": f"PR_{number}",
            "head": {"sha": f"head{number}", "repo": {"full_name": "o/r"}},
            "base": {"sha": "base", "repo": {"full_name": "o/r"}}, "changed_files": len(files),
            "auto_merge": None, "updated_at": "2026-12-01T00:00:00Z", "merged_at": None,
            "_files": [{"filename": name, "status": "modified", "additions": 2, "deletions": 1, "patch": ""} for name in files]}
    return base | extra


class GitHubSide(unittest.TestCase):
    def use(self, fake):
        for name in ("gh", "graphql"):
            patcher = mock.patch.object(gate, name, getattr(fake, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def test_observe_labels_and_comments_but_never_touches_merging(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        result, _ = out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertEqual(result["tier"], "auto")
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:auto"])
        self.assertEqual(len(fake.comments), 1)
        self.assertFalse(fake.did("GRAPHQL") or fake.did("PUT"))
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertEqual(len(fake.comments), 1)
        self.assertFalse(fake.did("PATCH"))

    def test_enforce_turns_auto_merge_on_only_for_auto_and_off_when_tier_rises(self):
        enforce = gate.Config({"mode": "enforce"})
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"]), raw_pr(2, ["src/cart.py"]),
                                    raw_pr(3, ["src/auth/x.py"], auto_merge={"enabled_by": {"login": gate.BOT}}),
                                    raw_pr(4, ["src/cart.py"], auto_merge={"enabled_by": {"login": "a-human"}})]))
        for number in (1, 2, 3, 4):
            out(gate.run_ci, "o/r", number, f"head{number}", enforce, post=True)
        self.assertEqual(fake.did("GRAPHQL"), [("GRAPHQL", "enable"), ("GRAPHQL", "disable")])
        self.assertFalse(fake.did("PUT"))
        self.assertEqual([item["name"] for item in fake.pulls[3]["labels"]], ["gate:critical"])

    def test_refused_auto_merge_is_reported_and_nothing_is_merged(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        fake.graphql_error = "gh 실패 (exit 1): Pull request is in clean status"
        out(gate.run_ci, "o/r", 1, "head1", gate.Config({"mode": "enforce"}), post=True)
        self.assertIn("켜지 못함", fake.comments[0]["body"])
        self.assertFalse(fake.did("PUT"))

    def test_pull_request_event_labels_but_never_turns_merging_on(self):
        # pull_request로 돌면 워크플로 파일이 PR 쪽 사본이다. enforce여도 라벨과 코멘트까지만 한다.
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        with mock.patch.object(gate, "UNTRUSTED_EVENT", True):
            out(gate.run_ci, "o/r", 1, "head1", gate.Config({"mode": "enforce"}), post=True)
        self.assertFalse(fake.did("GRAPHQL") or fake.did("PUT"))
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:auto"])
        self.assertIn("켜지 않음", fake.comments[0]["body"])

    def test_read_only_token_writes_the_run_summary_instead_of_failing(self):
        # 포크에서 온 PR을 pull_request로 받으면 토큰이 읽기 전용이다.
        fake = self.use(FakeGitHub([raw_pr(1, ["src/cart.py"])]))
        fake.read_only = True
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            with mock.patch.dict(gate.os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
                result, printed = out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
            self.assertEqual(result["tier"], "review")
            self.assertIn("쓰기 권한이 없어", printed)
            self.assertIn("`review`", summary.read_text(encoding="utf-8"))
        self.assertFalse(fake.comments)
        # 라벨이 이미 맞아서 첫 쓰기가 코멘트인 경우에도 실패로 끝나지 않는다.
        labeled = self.use(FakeGitHub([raw_pr(1, ["src/cart.py"], labels=[{"name": "gate:review"}])]))
        labeled.read_only = True
        self.assertIn("쓰기 권한이 없어", out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)[1])

    def test_ci_comment_names_the_commit_of_the_config_not_a_runner_path(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp) / "pr-risk-gate"
            kit.mkdir()
            (kit / "gate.py").write_bytes(GATE.read_bytes())
            (kit / "config.toml").write_bytes((KIT / "assets" / "config.toml").read_bytes())
            with mock.patch.object(gate, "__file__", str(kit / "gate.py")), \
                    mock.patch.dict(gate.os.environ, {"PR_GATE_REF": "53f0f61f0a1b2c3d"}):
                out(gate.main, ["ci", "o/r", "1", "--head", "head1", "--post"])
        self.assertIn("설정 .github/pr-risk-gate/config.toml@53f0f61 ·", fake.comments[0]["body"])
        self.assertNotIn(tmp.replace("\\", "/"), fake.comments[0]["body"])

    def test_stale_or_changed_pr_is_skipped(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"]), raw_pr(2, ["README.md"], draft=True)]))
        self.assertIsNone(out(gate.run_ci, "o/r", 1, "older-head", CFG, post=True)[0])
        self.assertIsNone(out(gate.run_ci, "o/r", 2, "head2", CFG, post=True)[0])
        self.assertFalse(fake.did("POST"))

    def test_label_changes_replace_old_tier(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["src/cart.py"], labels=[{"name": "gate:auto"}, {"name": "bug"}])]))
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertEqual(sorted(item["name"] for item in fake.pulls[1]["labels"]), ["bug", "gate:review"])

    def test_sweep_merges_only_auto_with_passed_ci(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"]), raw_pr(2, ["docs/a.md"]), raw_pr(3, ["src/cart.py"]),
                                    raw_pr(4, ["README.md"], draft=True)], checks={"head2": "failure"}))
        _, listing = out(gate.sweep, "o/r", CFG, merge=False)
        self.assertFalse(fake.did("PUT"))
        self.assertIn("머지 가능", listing)
        _, text = out(gate.sweep, "o/r", CFG, merge=True)
        self.assertEqual([call[1] for call in fake.did("PUT")], ["repos/o/r/pulls/1/merge"])
        self.assertIn("CI failed", text)

    def test_audit_counts_reverts_and_quick_fixes(self):
        def merged(number, files, day, **extra):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z", **extra)
        fake = self.use(FakeGitHub([
            merged(1, ["README.md"], 1), merged(2, ["docs/a.md"], 2),
            merged(3, ["src/cart.py"], 3), merged(4, ["src/cart.py"], 5, title="fix: 합계 오류"),
            merged(5, ["src/auth/x.py"], 6), merged(6, ["docs/a.md"], 7, title='Revert "PR 2"', body="Reverts #2"),
            raw_pr(7, ["README.md"], state="closed"),
            # 본문에 "되돌렸습니다"와 다른 PR 번호가 따로 나올 뿐인 PR. #1을 되돌린 것이 아니다.
            merged(8, ["src/x.py"], 8, body="결함을 일부러 고쳐 본 뒤 자료는 원래대로 되돌렸습니다.\n\nPR #1과 같은 파일을 고칩니다."),
        ]))
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, CFG, 7)
        self.assertEqual(report["prs"], 7)
        self.assertEqual(report["tiers"]["auto"], {"prs": 3, "reverted": 1, "fixed_soon": 0})
        self.assertEqual(report["tiers"]["review"], {"prs": 3, "reverted": 0, "fixed_soon": 1})
        self.assertFalse(any(row["fixed_by"] == 6 for row in report["rows"]))
        self.assertEqual([row["number"] for row in report["auto_misses"]], [2])
        self.assertEqual(report["auto_areas"], [{"area": "docs", "prs": 2}, {"area": "(루트)", "prs": 1}])
        self.assertEqual({item["area"]: item["exists"] for item in report["areas"]}, {"src": False})  # 가짜 트리에 src가 없다
        text = learn.render_audit(report, CFG)
        self.assertIn("허용 목록을 좁힐 후보", text)
        self.assertIn("auto였을 PR이 건드린 곳", text)

    def test_revert_targets_come_only_from_the_phrase_that_says_revert(self):
        self.assertEqual(learn.reverted_numbers('Revert "합계 계산"', "Reverts o/r#12"), (True, {12}))
        self.assertEqual(learn.reverted_numbers("#5 되돌림", ""), (True, {5}))
        self.assertEqual(learn.reverted_numbers("정리", "문제가 있어 #7을 되돌립니다. #3과는 무관합니다."), (True, {7}))
        self.assertEqual(learn.reverted_numbers("기능 추가", "자료는 원래대로 되돌렸습니다. PR #2와 같은 파일을 고칩니다."),
                         (False, set()))

    def test_learn_groups_review_comments_and_fix_commits(self):
        fake = self.use(FakeGitHub([]))
        fake.review_comments = [
            {"path": "src/cart/total.py", "line": 4, "user": {"login": "kim"}, "html_url": "u1", "body": "반올림은 은행가 반올림으로"},
            {"path": "src/cart/tax.py", "line": 9, "user": {"login": "bot[bot]"}, "html_url": "u2", "body": "세율 상수 중복"},
            {"path": "README.md", "line": 1, "user": {"login": "kim"}, "html_url": "u3", "body": gate.MARKER + " 무시"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            for message in ("fix: 합계", 'Revert "합계"', "기능 추가"):
                repo.write("src/cart.py", message)
                repo.write("src/old.py", message)
                repo.commit(message)
            (repo.root / "src/old.py").unlink()  # 지금은 없는 파일은 hotspot 후보가 아니다
            repo.commit("정리")
            data = learn.learn("o/r", 30, repo.root, 100)
        self.assertEqual(data["review_comments"], 2)
        self.assertEqual(data["review_areas"][0]["area"], "src/cart")
        self.assertEqual(data["review_areas"][0]["people"], 1)
        self.assertEqual(len(data["fix_commits"]), 2)
        self.assertEqual(data["hotspot_candidates"], [{"path": "src/cart.py", "fix_commits": 2, "reverted": True}])


class Install(unittest.TestCase):
    def run_install(self, root, *args):
        return subprocess.run([sys.executable, str(INSTALL), str(root), *args], capture_output=True, text=True, encoding="utf-8")

    def test_preview_install_rerun_enforce_and_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            preview = self.run_install(repo.root)
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertIn("미리보기", preview.stdout)
            self.assertFalse((repo.root / ".github").exists())

            self.assertEqual(self.run_install(repo.root, "--apply").returncode, 0)
            config = repo.root / ".github/pr-risk-gate/config.toml"
            workflow = repo.root / ".github/workflows/pr-risk-gate.yml"
            self.assertEqual((repo.root / ".github/pr-risk-gate/gate.py").read_bytes().replace(b"\r\n", b"\n"),
                             GATE.read_bytes().replace(b"\r\n", b"\n"))
            settings = json.loads((repo.root / ".claude/settings.local.json").read_text(encoding="utf-8"))
            command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertIn("pr-risk-gate/gate.py", command)
            self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], "Bash|PowerShell")

            config.write_text(config.read_text(encoding="utf-8").replace("auto_max_lines = 300", "auto_max_lines = 50"), encoding="utf-8")
            again = self.run_install(repo.root, "--apply")
            self.assertNotIn("WRITE", again.stdout)
            self.assertIn("auto_max_lines = 50", config.read_text(encoding="utf-8"))
            self.assertEqual(len(json.loads((repo.root / ".claude/settings.local.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]), 1)

            # 원격이 없어 공개 범위를 모르면 어디서나 도는 pull_request로 깔린다. 그 상태로는 자동 머지를 켤 수 없다.
            self.assertIn("contents: read", workflow.read_text(encoding="utf-8"))
            self.assertIn(EVENT_LINE.format("pull_request"), workflow.read_text(encoding="utf-8"))
            refused = self.run_install(repo.root, "--enforce", "on", "--apply")
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("pull_request_target", refused.stderr)
            self.assertEqual(gate.load_config(config).mode, "observe")
            self.assertIn("pull_request → pull_request_target",
                          self.run_install(repo.root, "--event", "pull_request_target", "--apply").stdout)
            self.assertIn(EVENT_LINE.format("pull_request_target"), workflow.read_text(encoding="utf-8"))
            self.assertEqual(self.run_install(repo.root, "--enforce", "on", "--apply").returncode, 0)
            self.assertIn("contents: write", workflow.read_text(encoding="utf-8"))
            self.assertEqual(gate.load_config(config).mode, "enforce")
            self.assertNotEqual(self.run_install(repo.root, "--event", "pull_request", "--apply").returncode, 0)
            self.assertIn(EVENT_LINE.format("pull_request_target"), workflow.read_text(encoding="utf-8"))
            self.assertIn("KEEP   .github/workflows/pr-risk-gate.yml", self.run_install(repo.root, "--apply").stdout)
            self.run_install(repo.root, "--enforce", "off", "--apply")
            self.assertEqual(gate.load_config(config).mode, "observe")

    def test_existing_files_are_respected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            repo.write("REVIEW.md", "우리 규칙\n")
            repo.write("docs/pull_request_template.md", "우리 템플릿\n")
            repo.write(".claude/settings.json", json.dumps({"permissions": {"allow": ["Bash(ls *)"]}}))
            repo.write(".github/pr-risk-gate/gate.py", "# 예전 판\n")
            result = self.run_install(repo.root, "--apply", "--hook", "project")
            self.assertIn("DIFFER .github/pr-risk-gate/gate.py", result.stdout)
            self.assertEqual((repo.root / "REVIEW.md").read_text(encoding="utf-8"), "우리 규칙\n")
            self.assertFalse((repo.root / ".github/pull_request_template.md").exists())
            settings = json.loads((repo.root / ".claude/settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["permissions"], {"allow": ["Bash(ls *)"]})
            self.assertIn("PreToolUse", settings["hooks"])
            self.assertIn("UPDATE", self.run_install(repo.root, "--apply", "--update", "--hook", "off").stdout)
            self.assertNotEqual((repo.root / ".github/pr-risk-gate/gate.py").read_text(encoding="utf-8"), "# 예전 판\n")

    def test_workflow_never_checks_out_pr_code(self):
        text = (KIT / "assets" / "workflow.yml").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}", text)
        self.assertIn('commits/$DEFAULT_BRANCH" --jq .sha', text)  # 게이트 파일은 기본 브랜치의 한 커밋에서만 온다
        self.assertIn("?ref=$sha", text)
        self.assertNotIn("base.sha", text)
        self.assertNotIn("uses:", text)  # 체크아웃도, 버전을 관리해야 하는 외부 액션도 없다
        self.assertNotIn("head.ref", text)
        self.assertNotIn("secrets.", text)
        self.assertIn("python3 -I ", text)


if __name__ == "__main__":
    unittest.main()
