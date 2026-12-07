"""pr-risk-gate 테스트. 네트워크를 쓰지 않는다: Git은 임시 저장소, GitHub은 가짜 gh.

실행: python -m unittest discover -s tests -v
"""
import base64
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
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
        # 다른 에이전트 호스트의 설정 폴더도 같다. 그 안의 .md가 문서 허용 목록으로 새지 않는다.
        for path in (".codex/agents/reviewer.md", ".codex/agents/reviewer.toml", ".agents/notes/plan.md", ".cursor/rules/x.mdc"):
            self.assertEqual(gate.classify_path(path, CFG)[0], "review", path)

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

    def test_project_policy_protects_evaluation_and_instruction_documents(self):
        # 글이라는 이유만으로 제품의 검증 기준이나 사용 계약까지 auto로 보내지 않는다.
        cfg = gate.Config({"paths": {"review": CFG.data["paths"]["review"] + [
            "docs/cases/**", "docs/evaluation.md", "docs/evaluation-record.md", "README.md"]}})
        for name in ("docs/cases/example.md", "docs/evaluation.md",
                     "docs/evaluation-record.md", "README.md", "skills/example/SKILL.md"):
            with self.subTest(path=name):
                self.assertEqual(tier(file(name), cfg=cfg), "review")
        self.assertEqual(tier(file("docs/ordinary.md"), cfg=cfg), "auto")
        self.assertEqual(tier(file(".github/workflows/ci.yml"), cfg=cfg), "critical")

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

    def test_bot_lane_opens_listed_critical_paths_only_for_commits_the_bot_made(self):
        cfg = gate.Config({"authors": {"auto_bots": ["dependabot[bot]"]},
                           "paths": {"bot_updates": ["**/uv.lock", ".github/workflows/*.yml"]}})
        bump = [file("uv.lock", additions=8), file(".github/workflows/ci.yml")]
        bot = {"author": "dependabot[bot]", "association": "CONTRIBUTOR"}
        result = gate.classify(pr(*bump, bot_only=True, **bot), cfg)
        self.assertEqual(result["tier"], "auto")
        self.assertIn("커밋이 전부 dependabot[bot]의 것", result["reasons"][0])
        self.assertEqual({row["why"] for row in result["files"]}, {"봇 업데이트 `**/uv.lock`", "봇 업데이트 `.github/workflows/*.yml`"})
        # 봇 브랜치에 사람이 커밋을 얹었다. 통로가 닫히고 평소 규칙으로 돌아간다.
        mixed = gate.classify(pr(*bump, bot_only=False, **bot), cfg)
        self.assertEqual(mixed["tier"], "critical")
        self.assertTrue(any("다른 커밋이 섞여" in item for item in mixed["blockers"]))
        self.assertEqual(tier(file("README.md"), cfg=cfg, bot_only=False, **bot), "review")
        # 커밋을 확인하지 못한 PR(bot_only 없음)에도 통로는 열리지 않는다.
        self.assertEqual(tier(*bump, cfg=cfg, **bot), "critical")
        # 목록 밖의 민감 파일, 사람이 올린 같은 변경, 큰 변경은 그대로다.
        self.assertEqual(tier(*bump, file("pyproject.toml"), cfg=cfg, bot_only=True, **bot), "critical")
        self.assertEqual(tier(*bump, cfg=cfg, bot_only=True), "critical")
        self.assertEqual(tier(file("uv.lock", additions=400), cfg=cfg, bot_only=True, **bot), "review")
        self.assertEqual(gate.classify(pr(*bump, bot_only=True, **bot), cfg, local=True)["tier"], "critical")
        self.assertEqual(tier(*bump, cfg=gate.Config({"authors": {"auto_bots": ["dependabot[bot]"]}}), bot_only=True, **bot),
                         "critical")

    def test_bot_only_trusts_github_signed_commits_not_author_names(self):
        def commit(author, committer, verified=True, parents=1):
            return {"author": {"login": author}, "committer": {"login": committer},
                    "commit": {"verification": {"verified": verified}}, "parents": [{}] * parents}
        bot = "dependabot[bot]"
        real = commit(bot, "web-flow")
        self.assertTrue(gate.bot_only([real], bot))
        self.assertTrue(gate.bot_only([real, commit("me", "web-flow", parents=2)], bot))  # '브랜치 업데이트' 버튼
        self.assertTrue(gate.bot_only([commit("renovate[bot]", "renovate[bot]")], "renovate[bot]"))
        self.assertFalse(gate.bot_only([], bot))
        self.assertFalse(gate.bot_only([real] * 250, bot))  # GitHub이 주는 한도. 못 본 커밋이 있을 수 있다
        self.assertFalse(gate.bot_only([real, commit("me", "me", verified=False)], bot))
        self.assertFalse(gate.bot_only([commit(bot, "me", verified=False)], bot))  # 작성자 이름만 봇인 커밋
        self.assertFalse(gate.bot_only([commit(bot, "me")], bot))                  # 사람이 서명한 봇 이름 커밋
        self.assertFalse(gate.bot_only([real, commit("me", "web-flow")], bot))     # 웹 편집기로 고친 커밋
        self.assertFalse(gate.bot_only([real, commit("me", "me", verified=False, parents=2)], bot))  # 로컬에서 만든 병합
        self.assertFalse(gate.bot_only([{"author": None, "committer": None, "commit": {}}], bot))

    def test_blockers_carry_a_kind_for_counting(self):
        result = gate.classify(pr(file("src/cart.py", additions=400), file("skills/x/SKILL.md"), association="NONE"), CFG)
        self.assertEqual(result["blocked_by"], ["작성자", "크기 한도", "항상 사람이 보는 파일", "허용 목록 밖 파일"])
        self.assertEqual(len(result["blockers"]), 4)
        self.assertEqual(gate.classify(pr(file("README.md")), CFG)["blocked_by"], [])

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
        # 테스트 줄은 조건부 한도에 세지 않는다. 테스트를 충실히 쓴 PR이 먼저 떨어지면 안 된다. 전체 한도는 그대로다.
        self.assertEqual(tier(code, file("src/ui/button.test.tsx", additions=200), cfg=cfg), "auto")
        self.assertEqual(tier(code, file("src/ui/button.test.tsx", additions=320), cfg=cfg), "review")
        big = gate.classify(pr(file("src/ui/button.tsx", additions=130), test), cfg)
        self.assertIn("테스트를 뺀 코드 131줄 (조건부 한도 120줄)", big["blockers"][0])
        self.assertEqual(tier(code, test, file("src/api/client.ts"), cfg=cfg), "review")
        self.assertEqual(tier(file("src/ui/LoginForm.tsx"), test, cfg=cfg), "critical")
        sloppy = file("src/ui/button.tsx", patch="@@ -1,0 +1,1 @@\n+// TODO: 나중에")
        self.assertEqual(tier(sloppy, test, cfg=cfg), "review")
        self.assertEqual(tier(file("src/cart.test.ts"), cfg=cfg), "review")

    def test_template_marks_are_the_ones_the_gate_reads(self):
        template = (KIT / "assets" / "pull_request_template.md").read_text(encoding="utf-8")
        # 빈 템플릿 그대로 올린 PR은 아무것도 표시하지 않은 것이다.
        self.assertEqual(gate.declared_sensitive(template), [])
        self.assertEqual(gate.marked(template, "follows"), ["후속 수정 대상: 없음"])
        self.assertEqual(gate.marked(template, "lesson"), [""])
        self.assertEqual(len(gate.marked(template, "sensitive")), 5)
        self.assertEqual(learn.follows_numbers(template), set())
        filled = (template.replace("- [ ] 비밀값", "- [x] 비밀값").replace("후속 수정 대상: 없음", "후속 수정 대상: #12, other/repo#9, #15")
                  .replace("-  <!-- gate:lesson -->", "- 설정 키를 더하면 내보내기 테스트도 고친다 <!-- gate:lesson -->"))
        self.assertEqual(gate.declared_sensitive(filled.replace("\n", "\r\n")), ["비밀값, 자격 증명, 권한 검사를 다룬다"])
        self.assertEqual(learn.follows_numbers(filled), {12, 15})
        self.assertEqual(gate.marked(filled, "lesson"), ["설정 키를 더하면 내보내기 테스트도 고친다"])

    def test_author_can_mark_a_change_sensitive_and_that_only_raises_the_tier(self):
        cfg = gate.Config({"paths": {"safe_with_tests": ["src/ui/**"]}})
        files = (file("src/ui/export.ts"), file("src/ui/export.test.ts"))
        marked = "- [x] 내보내는 파일에 무엇이 담기는지를 바꾼다 <!-- gate:sensitive -->\n- [ ] 해당 없음"
        self.assertEqual(tier(*files, cfg=cfg, body=marked.replace("[x]", "[ ]")), "auto")
        result = gate.classify(pr(*files, body=marked), cfg)
        self.assertEqual((result["tier"], result["blocked_by"]), ("review", ["작성자 표시"]))
        self.assertEqual(result["declared"], ["내보내는 파일에 무엇이 담기는지를 바꾼다"])
        self.assertIn("작성자가 민감한 변경이라고 표시함", gate.render(result))
        # 체크하지 않은 "해당 없음"이나 표식 없는 체크는 아무것도 바꾸지 않는다. 표시로 등급을 내릴 수도 없다.
        self.assertEqual(tier(*files, cfg=cfg, body="- [x] 해당 없음"), "auto")
        self.assertEqual(tier(file("src/auth/login.ts"), cfg=cfg, body="- [x] 해당 없음"), "critical")
        self.assertEqual(tier(file("README.md"), body=marked), "review")
        # 건너뛴 Java 테스트도 "먼저 볼 곳"에 나온다.
        skipped = file("src/ui/FooTest.java", patch="@@ -1,0 +1,2 @@\n+@Disabled\n+void t() {}")
        self.assertEqual([note["label"] for note in gate.classify(pr(skipped), cfg)["notes"]], ["테스트를 건너뜀"])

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
        for expected in ("## Summary", "## Test plan", "[R-01]", "| 의도 |",
                         "- 후속 수정 대상: 없음 <!-- gate:follows -->", "- [x] 해당 없음"):
            self.assertIn(expected, body)
        self.assertNotIn("gate:lesson", body)
        # 리뷰 JSON에 적은 후속 대상, 민감한 곳, 배운 것은 본문의 표식 줄이 된다.
        self.review.write_text(json.dumps(REVIEW | {"follows": [12, "x"], "sensitive": ["합계 계산이 결제 금액에 쓰인다"],
                                                    "lessons": ["합계를 고치면 반올림 테스트도 본다"]}, ensure_ascii=False),
                               encoding="utf-8")
        out(gate.main, ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review)])
        body = out(gate.main, ["pr-body", str(self.repo.root)])[1]
        self.assertEqual(learn.follows_numbers(body), {12})
        self.assertEqual(gate.declared_sensitive(body), ["합계 계산이 결제 금액에 쓰인다"])
        self.assertEqual(gate.marked(body, "lesson"), ["합계를 고치면 반올림 테스트도 본다"])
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
        self.assertNotIn("열어 볼 파일", text)
        # 통로에 넣은 파일 가운데 프로세스를 띄우거나 밖으로 요청을 보내는 것은 이름으로 드러나지 않는다. 따로 짚어 준다.
        self.repo.write("src/run.py", "import subprocess\nsubprocess.run(['make'])\n")
        self.repo.write("src/test_run.py", "import subprocess\n")
        self.repo.write("src/plain.py", "x = 1\n")
        self.repo.commit("코드")
        lane = Path(self.tmp.name) / "lane.toml"
        lane.write_text('version = 1\n[paths]\nsafe_with_tests = ["src/**/*.py"]\n', encoding="utf-8")
        text = out(gate.main, ["paths", str(self.repo.root), "--config", str(lane)])[1]
        self.assertIn("**조건부 허용 통로 안에서 열어 볼 파일: 1개**", text)
        self.assertIn("| `src/run.py` | 프로세스 실행 1곳 |", text)
        self.assertNotIn("test_run.py` | 프로세스", text)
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

    def test_installed_base_missing_config_does_not_use_pr_copy(self):
        self.repo.write(".github/pr-risk-gate/gate.py", "# installed\n")
        self.repo.commit("install without config")
        self.branch()
        self.repo.write(".github/pr-risk-gate/config.toml", "[checks]\ncommands = []\n")
        self.repo.commit("config only on PR branch")
        with contextlib.redirect_stderr(io.StringIO()):
            code, _ = out(gate.main, ["local", str(self.repo.root), "--base", "main"])
        self.assertNotEqual(code, 0, "설치된 기준 브랜치의 설정 오류가 PR 사본으로 가려지면 안 된다")

    def pass_preflight(self, *extra):
        args = ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review), *extra]
        code, printed = out(gate.main, args)
        self.assertEqual(code, 0, printed)
        self.assertEqual(self.repo.hook("gh pr create").returncode, 0)
        self.assertEqual(out(gate.main, ["pr-body", str(self.repo.root)])[0], 0)
        return args

    def assert_record_rejected(self):
        hook = self.repo.hook("gh pr create")
        body = subprocess.run([sys.executable, str(GATE), "pr-body", str(self.repo.root)],
                              capture_output=True)
        self.assertEqual((hook.returncode, body.returncode), (2, 1),
                         "훅과 pr-body 모두 오래되거나 깨진 기록을 거절해야 한다")

    def test_failed_review_rerun_invalidates_previous_pass_for_same_head(self):
        self.branch()
        args = self.pass_preflight()
        bad = REVIEW | {"findings": [{"severity": "block", "path": "src/cart.py", "body": "버그"}]}
        self.review.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        code, printed = out(gate.main, args)
        self.assertEqual(code, 1, printed)
        self.assert_record_rejected()

    def test_failed_check_rerun_invalidates_previous_pass_for_same_head(self):
        # 검사 명령은 기준 설정에 고정하고, 외부 검사 결과만 바뀌게 한다.
        flag = Path(self.tmp.name) / "fail"
        command = f'"{sys.executable}" -c "import pathlib,sys; sys.exit(int(pathlib.Path(sys.argv[1]).exists()))" "{flag}"'
        config = Path(self.tmp.name) / "config.toml"
        config.write_text("[checks]\ncommands = [" + json.dumps(command) + "]\n", encoding="utf-8")
        self.branch()
        args = self.pass_preflight("--config", str(config))
        flag.touch()
        code, printed = out(gate.main, args)
        self.assertEqual(code, 1, printed)
        self.assertIn("exit 1", printed)
        self.assert_record_rejected()

    def test_invalid_config_on_rerun_invalidates_previous_pass(self):
        config = Path(self.tmp.name) / "config.toml"
        config.write_text("version = 1\n", encoding="utf-8")
        self.branch()
        args = self.pass_preflight("--config", str(config))
        config.write_text("version = [\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            code, _ = out(gate.main, args)
        self.assertEqual(code, 1)
        self.assert_record_rejected()
        # 설정을 복원해도 실패한 재검사 이전의 통과 기록이 되살아나면 안 된다.
        config.write_text("version = 1\n", encoding="utf-8")
        self.assert_record_rejected()

    def test_pass_record_expires_when_base_advances_without_head_change(self):
        self.branch()
        self.pass_preflight()
        head = self.repo.git("rev-parse", "HEAD").strip()
        self.repo.git("checkout", "-q", "main")
        self.repo.write("README.md", "# new base\n")
        self.repo.commit("advance base")
        self.repo.git("checkout", "-q", "feat/cart")
        self.assertEqual(self.repo.git("rev-parse", "HEAD").strip(), head)
        self.assert_record_rejected()

    def test_pass_record_expires_when_selected_config_changes(self):
        config = Path(self.tmp.name) / "config.toml"
        config.write_text("version = 1\n", encoding="utf-8")
        self.branch()
        self.pass_preflight("--config", str(config))
        config.write_text('[checks]\ncommands = ["exit 3"]\n', encoding="utf-8")
        self.assert_record_rejected()

    def test_corrupt_record_does_not_bypass_hook(self):
        self.branch()
        self.pass_preflight()
        head = self.repo.git("rev-parse", "HEAD").strip()
        gate.record_path(self.repo.root, head).write_text("{", encoding="utf-8")
        self.assert_record_rejected()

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
        self.tree = ["README.md", "docs/a.md"]
        self.default_branch = "main"
        self.remote_config = 'mode = "enforce"\n'
        self.protection = {"required_status_checks": {"strict": True, "contexts": ["ci"],
                                                     "checks": [{"context": "ci", "app_id": 15368}]},
                           "enforce_admins": {"enabled": True}}

    def gh(self, endpoint, *, paginate=None, method="GET", data=None):
        self.calls.append((method, endpoint))
        if self.read_only and method != "GET":
            raise gate.GateError("gh 실패 (exit 1): gh: Resource not accessible by integration (HTTP 403)")
        number = int(match.group(1)) if (match := re.search(r"/(?:pulls|issues)/(\d+)", endpoint)) else None
        if method == "GET":
            if endpoint.endswith("/files?per_page=100"):
                return self.pulls[number]["_files"]
            if endpoint.endswith("/commits?per_page=100"):
                return self.pulls[number].get("_commits", [])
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
                return {"tree": [{"path": path} for path in self.tree]}
            if "pulls?state=open" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "open"]
            if "pulls?state=closed" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "closed"]
            if endpoint == f"repos/o/r/commits/{self.default_branch}":
                return {"sha": "base"}
            if endpoint == "repos/o/r/contents/.github/pr-risk-gate/config.toml?ref=base":
                return {"encoding": "base64",
                        "content": base64.b64encode(self.remote_config.encode("utf-8")).decode("ascii")}
            if endpoint == f"repos/o/r/branches/{self.default_branch}/protection":
                if self.protection is None:
                    raise gate.GateError("gh: Branch not protected (HTTP 404)")
                return self.protection
            if endpoint == f"repos/o/r/rules/branches/{self.default_branch}":
                return []
            if endpoint.count("/") == 2:  # repos/o/r
                return {"default_branch": self.default_branch}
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
            # 관리자 계정의 직접 머지를 가정한다. 잘못된 요청은 서버가 막아 준다고 가정하지 않는다.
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
            "base": {"sha": "base", "ref": "main", "repo": {"full_name": "o/r"}}, "changed_files": len(files),
            "auto_merge": None, "updated_at": "2026-12-01T00:00:00Z", "merged_at": None,
            "_files": [{"filename": name, "status": "modified", "additions": 2, "deletions": 1, "patch": ""} for name in files]}
    return base | extra


class GitHubSide(unittest.TestCase):
    def setUp(self):
        # 실제 테스트 러너의 이벤트가 가짜 GitHub 상황을 바꾸지 않게 한다.
        self.enterContext(mock.patch.object(gate, "UNTRUSTED_EVENT", False))
        self.enterContext(mock.patch.dict(gate.os.environ, {
            "GITHUB_ACTIONS": "false", "GITHUB_STEP_SUMMARY": "", "PR_GATE_REF": ""}))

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
        # 사람이 고르기만 하면 되게 피드백 라벨을 저장소에 만들어 둔다. PR에 붙이지는 않는다.
        self.assertEqual(fake.repo_labels, ["gate:auto", "gate:too-strict", "gate:too-loose"])
        self.assertIn("gate:too-loose", fake.comments[0]["body"])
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
        enforce = gate.Config({"mode": "enforce"})
        _, listing = out(gate.sweep, "o/r", CFG, merge=False)
        self.assertFalse(fake.did("PUT"))
        self.assertIn("머지 가능", listing)
        _, text = out(gate.sweep, "o/r", enforce, merge=True)
        self.assertEqual([call[1] for call in fake.did("PUT")], ["repos/o/r/pulls/1/merge"])
        self.assertIn("CI failed", text)

    def assert_sweep_does_not_merge(self, fake, cfg):
        try:
            out(gate.sweep, "o/r", cfg, merge=True)
        except gate.GateError:
            pass  # 거절하거나 건너뛰어도 된다. 머지 요청을 보내지 않는 것이 조건이다.
        self.assertFalse(fake.did("PUT", "/merge"), fake.calls)
        self.assertEqual(fake.pulls[1]["state"], "open")

    def test_sweep_observe_never_merges_even_when_ci_passes(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        fake.remote_config = 'mode = "observe"\n'
        self.assert_sweep_does_not_merge(fake, CFG)

    def test_sweep_never_merges_into_non_default_branch(self):
        pull = raw_pr(1, ["README.md"])
        pull["base"]["ref"] = "release"
        fake = self.use(FakeGitHub([pull]))
        self.assert_sweep_does_not_merge(fake, gate.Config({"mode": "enforce"}))

    def test_sweep_needs_confirmed_required_checks_not_just_a_successful_check(self):
        for protection in (None, {"required_status_checks": None, "enforce_admins": {"enabled": True}}):
            with self.subTest(protection=protection):
                fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
                fake.protection = protection
                self.assertEqual(gate.ci_status("o/r", "head1"), "passed")
                self.assert_sweep_does_not_merge(fake, gate.Config({"mode": "enforce"}))

    def test_sweep_rechecks_hold_and_sensitive_body_after_observing_ci(self):
        # head SHA는 그대로 두고, CI를 읽는 동안 사람이 머지를 보류한다.
        for changes in ({"labels": [{"name": "gate:hold"}]},
                        {"body": "- [x] 민감한 변경 <!-- gate:sensitive -->"}):
            with self.subTest(changes=changes):
                fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))

                def changed_gh(endpoint, **kwargs):
                    if "/check-runs" in endpoint:
                        fake.pulls[1].update(changes)
                    return fake.gh(endpoint, **kwargs)

                with mock.patch.object(gate, "gh", side_effect=changed_gh):
                    self.assert_sweep_does_not_merge(fake, gate.Config({"mode": "enforce"}))
                self.assertTrue(fake.did("GET", "/check-runs"), "PR이 바뀌는 시점을 실제로 거쳐야 한다")

    def test_ci_does_not_publish_old_auto_after_hold_is_added(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        reads = 0

        def changed_gh(endpoint, **kwargs):
            nonlocal reads
            if endpoint == "repos/o/r/pulls/1" and kwargs.get("method", "GET") == "GET":
                reads += 1
                if reads == 2:
                    fake.pulls[1]["labels"] = [{"name": "gate:hold"}]
            return fake.gh(endpoint, **kwargs)

        with mock.patch.object(gate, "gh", side_effect=changed_gh):
            out(gate.run_ci, "o/r", 1, "head1", gate.Config({"mode": "enforce"}), post=True)
        self.assertGreaterEqual(reads, 2)
        self.assertFalse(fake.did("GRAPHQL", "enable"))
        self.assertNotIn("gate:auto", [label["name"] for label in fake.pulls[1]["labels"]])

    def test_ci_post_without_base_config_is_an_error_and_does_not_publish(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gate, "__file__", str(Path(tmp) / "gate.py")), \
                    mock.patch.dict(gate.os.environ, {"PR_GATE_REF": "base"}), \
                    contextlib.redirect_stderr(io.StringIO()):
                code, _ = out(gate.main, ["ci", "o/r", "1", "--head", "head1", "--post"])
        self.assertNotEqual(code, 0)
        self.assertFalse(any(method != "GET" for method, _ in fake.calls), fake.calls)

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
        self.assertEqual(report["tiers"]["auto"], {"prs": 3, "reverted": 1, "named": 0, "fixed_soon": 0})
        self.assertEqual(report["tiers"]["review"], {"prs": 3, "reverted": 0, "named": 0, "fixed_soon": 1})
        self.assertFalse(any(row["fixed_by"] == 6 for row in report["rows"]))
        self.assertEqual([row["number"] for row in report["auto_misses"]], [2])
        self.assertEqual(report["auto_areas"], [{"area": "docs", "prs": 2}, {"area": "(루트)", "prs": 1}])
        self.assertEqual({item["area"]: item["exists"] for item in report["areas"]}, {"src": False})  # 가짜 트리에 src가 없다
        text = learn.render_audit(report, CFG)
        self.assertIn("허용 목록을 좁힐 후보", text)
        self.assertIn("auto였을 PR이 건드린 곳", text)

    def test_after_merge_signals_separate_a_named_follow_up_from_a_file_overlap(self):
        def merged(number, files, day, **extra):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z", **extra)
        hub = "src/registry.py"  # 다섯 PR이 함께 고치는 파일. 겹쳐도 근거가 아니다
        self.use(FakeGitHub([
            merged(1, ["src/a.py", hub, "tests/test_all.py"], 1),
            merged(2, ["src/b.py", hub, "tests/test_all.py"], 2),
            merged(3, ["src/c.py", hub, "docs/guide.md"], 3),
            merged(4, ["src/c.py", hub], 4),
            # 본문이 #1의 후속이라고 말한다. #2는 배경으로 들었을 뿐이고, 뒤의 #3은 원본 저장소의 번호다.
            merged(5, ["src/a.py", "src/c.py", hub, "tests/test_all.py", "docs/guide.md"], 5, title="Fix parser edge cases",
                   body="Follow-up to the review of PR #1.\n\n#2가 병합된 master를 기준으로 합니다. Review backport of upstream #3."),
            merged(6, ["src/d.py"], 6, title="Address PR 4 review follow-ups"),
        ]))
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, CFG, 7)
        rows = {row["number"]: row for row in report["rows"]}
        self.assertEqual({n: rows[n]["named_by"] for n in rows}, {1: 5, 2: None, 3: None, 4: 6, 5: None, 6: None})
        # src/c.py를 마지막으로 건드린 것은 #4다. #3은 같은 파일을 건드렸어도 표시하지 않는다.
        # #1은 이미 가리킴으로 잡혔고, #2와는 허브 파일과 테스트만 겹친다.
        self.assertEqual({n: rows[n]["fixed_by"] for n in rows}, {1: None, 2: None, 3: None, 4: 5, 5: None, 6: None})
        self.assertEqual(report["tiers"]["review"], {"prs": 6, "reverted": 0, "named": 2, "fixed_soon": 0})
        self.assertEqual(report["fix_titles"], 1)
        self.assertEqual(learn.named_numbers("Fix #9", "See #8. Review of PR 7 found a gap; owner/repo#6 is unrelated."), {9, 7})
        self.assertEqual(learn.bad_note([4, 9], [7]), "2건 (#4, #9), 어림 1건 (#7)")

    def test_audit_points_at_a_sensitive_file_that_routine_changes_keep_touching(self):
        def merged(number, files, day):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z")
        workflow = ".github/workflows/engine.yml"  # 테스트를 더할 때마다 한 줄씩 등록하는 워크플로
        self.use(FakeGitHub([merged(n, [f"src/m{n}.py", f"tests/test_m{n}.py", workflow], n) for n in (1, 2, 3)]
                            + [merged(4, [workflow, "package.json"], 4), merged(5, ["src/x.py"], 5)]))
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, CFG, 7)
        # package.json은 한 번뿐이고 그 PR은 워크플로도 건드려서 어느 쪽도 '하나 때문'이 아니다.
        self.assertEqual(report["busy_critical"], [{"path": workflow, "prs": 4, "sole": 3, "median_lines": 3}])
        text = learn.render_audit(report, CFG)
        self.assertIn("`.github/workflows/engine.yml`: PR 4건, 그중 3건은 이 파일 하나 때문에 critical", text)
        self.assertIn("규칙을 빼지 말고", text)

    def test_busy_sensitive_file_counts_as_alone_when_only_its_own_test_comes_along(self):
        def merged(number, files, day):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z")
        cfg = gate.Config({"paths": {"critical": gate.DEFAULTS["paths"]["critical"] + ["scripts/**"]}})
        runner = ["scripts/run_ci.py", "scripts/test_run_ci.py"]  # CI가 돌릴 테스트를 적는 스크립트와 그 테스트
        self.use(FakeGitHub([merged(n, [f"src/m{n}.py"] + runner, n) for n in (1, 2, 3)]
                            + [merged(n, ["package.json"], n) for n in range(4, 16)]))
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, cfg, 7)
        self.assertEqual([(item["path"], item["prs"], item["sole"]) for item in report["busy_critical"]],
                         [("package.json", 12, 12), ("scripts/run_ci.py", 3, 3)])
        # 기준은 critical PR 가운데 몫이다(5분의 1). 2건뿐인 파일이나 몫이 작은 파일은 나오지 않는다.
        self.use(FakeGitHub([merged(n, [f"src/m{n}.py"] + runner, n) for n in (1, 2, 3)]
                            + [merged(n, [f"pkg{n}/package.json"], n) for n in range(4, 22)]))
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            self.assertEqual(learn.audit("o/r", 90, 200, cfg, 7)["busy_critical"], [])

    def test_audit_counts_only_the_default_branch_and_splits_a_wide_folder_into_lanes(self):
        def merged(number, files, day, **extra):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z", **extra)
        packages = ["ui"] * 5 + ["io"] * 3
        pulls = [merged(n, [f"src/main/java/app/{name}/F{n}.java", f"src/test/java/app/{name}/F{n}Test.java"], n)
                 for n, name in enumerate(packages, 1)]
        stacked = merged(9, ["src/main/java/app/ui/G.java"], 9,
                         base={"sha": "base", "ref": "feature", "repo": {"full_name": "o/r"}})
        fake = self.use(FakeGitHub(pulls + [stacked]))
        fake.tree = [name for item in pulls for name in (f["filename"] for f in item["_files"])]
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, CFG, 7)
        self.assertEqual(report["prs"], 8)  # 게이트는 기본 브랜치로 가는 PR에만 돈다
        self.assertFalse(fake.did("GET", "pulls/9/files"))
        # src/main 하나로는 너무 넓다. java/app처럼 폴더가 하나뿐인 단계는 건너뛰고 처음 갈라지는 곳을 후보로 낸다.
        self.assertEqual({item["globs"][0]: item["auto"] for item in report["lanes"]},
                         {"src/main/**": 8, "src/main/java/app/ui/**": 5, "src/main/java/app/io/**": 3})
        self.assertEqual(learn.narrower("lib", {"lib/a.py", "lib/x/b.py"}), ["lib/x"])
        self.assertEqual(learn.narrower("lib", {"lib/x/y/b.py", "lib/x/y/c.py"}), [])

    def test_audit_reads_what_people_wrote_on_the_prs(self):
        def merged(number, files, day, **extra):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z", **extra)
        cfg = gate.Config({"paths": {"safe_with_tests": ["src/**"]}})
        fake = self.use(FakeGitHub([
            merged(1, ["src/export.py", "tests/test_export.py"], 1),
            # 제목은 fix가 아니지만 템플릿의 '후속 수정 대상' 줄이 1번을 가리킨다.
            merged(2, ["src/other.py", "tests/test_other.py"], 2, title="내보내기 범위 정리",
                   body="## 이어지는 PR\n- 후속 수정 대상: #1 <!-- gate:follows -->"),
            merged(3, ["src/export.py", "tests/test_export.py"], 3,
                   body="- [x] 내보내는 파일에 무엇이 담기는지를 바꾼다 <!-- gate:sensitive -->"),
            merged(4, ["package.json"], 4, labels=[{"name": "gate:too-strict"}, {"name": "bug"}]),
            merged(5, ["README.md"], 5, body="- README에는 설치 명령을 한 줄로 적는다 <!-- gate:lesson -->\n-  <!-- gate:lesson -->"),
        ]))
        fake.review_comments = []
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, cfg, 7)
            lessons = learn.learn("o/r", 90, None, 100)["lessons"]
        rows = {row["number"]: row for row in report["rows"]}
        self.assertEqual((rows[1]["tier"], rows[1]["named_by"]), ("auto", 2))
        self.assertEqual(report["tiers"]["auto"]["named"], 1)
        self.assertEqual(rows[3]["tier"], "review")
        self.assertEqual(report["declared"], [{"number": 3, "title": "PR 3", "tier": "review",
                                               "declared": ["내보내는 파일에 무엇이 담기는지를 바꾼다"], "paths": ["src/export.py"]}])
        self.assertEqual([(item["number"], item["tier"], item["labels"]) for item in report["feedback"]],
                         [(4, "critical", ["gate:too-strict"])])
        text = learn.render_audit(report, cfg)
        self.assertIn("**사람이 등급이 틀렸다고 표시한 PR**", text)
        self.assertIn("- #4 PR 4 · 지금 설정에서 `critical` · `gate:too-strict`", text)
        self.assertIn("**작성자가 민감하다고 표시했는데 민감 경로에는 없던 PR**", text)
        self.assertIn("`src/export.py`", text)
        self.assertEqual(lessons, [{"number": 5, "title": "PR 5", "text": "README에는 설치 명령을 한 줄로 적는다"}])

    def merged_history(self):
        """작은 코드+테스트 PR, 낱말만 민감한 PR, 봇의 버전 올림이 섞인 기록."""
        def merged(number, files, day, **extra):
            return raw_pr(number, files, state="closed", merged_at=f"2026-11-{day:02d}T00:00:00Z",
                          updated_at=f"2026-11-{day:02d}T00:00:00Z", **extra)
        signed = {"author": {"login": "dependabot[bot]"}, "committer": {"login": "web-flow"},
                  "commit": {"verification": {"verified": True}}, "parents": [{}]}
        mine = {"author": {"login": "me"}, "committer": {"login": "me"},
                "commit": {"verification": {"verified": False}}, "parents": [{}]}
        bot = {"user": {"login": "dependabot[bot]"}, "author_association": "CONTRIBUTOR"}
        return FakeGitHub([
            merged(1, ["ops/run.py", "tests/test_run.py"], 1),
            merged(2, ["ops/run.py", "tests/test_run.py"], 2, title="fix: 실행 순서"),
            merged(3, ["ops/schemas/report.schema.json"], 3),
            merged(4, ["ops/schemas/report.schema.json", "ops/report.py"], 4),
            merged(5, ["uv.lock"], 5, _commits=[signed], **bot),
            merged(6, ["uv.lock", "ops/pins.py"], 6, _commits=[signed, mine], **bot),
            merged(7, ["web/app.py"], 7),
        ])

    def test_audit_shows_what_made_prs_critical_and_what_each_lane_would_let_through(self):
        fake = self.use(self.merged_history())
        with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            report = learn.audit("o/r", 90, 200, CFG, 7)
        self.assertEqual(len(fake.did("GET", "/commits?per_page=100")), 2)  # 봇 PR에서만 커밋을 받는다
        self.assertEqual({tier: stats["prs"] for tier, stats in report["tiers"].items()},
                         {"auto": 0, "review": 3, "critical": 4})
        rules = {item["rule"]: item for item in report["critical_rules"]}
        self.assertEqual((rules["키워드 `schema`"]["prs"], rules["키워드 `schema`"]["sole"]), (2, 2))
        self.assertEqual(rules["키워드 `schema`"]["samples"], [{"path": "ops/schemas/report.schema.json", "prs": 2}])
        self.assertEqual((rules["경로 규칙 `**/uv.lock`"]["prs"], rules["경로 규칙 `**/uv.lock`"]["sole"]), (2, 2))
        self.assertEqual(report["review_blockers"], [("허용 목록 밖 파일", 3)])
        # 가짜 트리에는 ops가 없어서 후보가 안 나온다. 있는 폴더만 넓힐 후보다.
        self.assertEqual(report["lanes"], [])
        self.assertEqual(report["bots"], [{"author": "dependabot[bot]", "prs": 2, "bot_only": 1, "in_auto_bots": False,
                                          "paths": ["uv.lock"]}])
        text = learn.render_audit(report, CFG)
        self.assertIn("| 키워드 `schema` | 2 | 2 | 1 | `ops/schemas/report.schema.json` 2건 |", text)
        self.assertIn("dependabot[bot]의 PR 2건 중 1건은 커밋이 전부 봇의 것", text)

    def test_audit_lanes_and_compare_name_the_prs_that_would_skip_review(self):
        fake = self.use(self.merged_history())
        fake.tree = ["ops/run.py", "ops/schemas/report.schema.json", "tests/test_run.py", "web/app.py"]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
            clock.now.return_value = learn.datetime(2026, 12, 1, tzinfo=learn.timezone.utc)
            cache = Path(tmp) / "prs.json"
            prs = learn.cached_prs("o/r", 90, 200, cache)
            calls = len(fake.calls)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(learn.cached_prs("o/r", 90, 200, cache), prs)  # 두 번째는 파일에서
                self.assertEqual(len(fake.calls), calls)
                with self.assertRaises(gate.GateError):
                    learn.cached_prs("o/other", 90, 200, cache)
            before = learn.audit("o/r", 90, 200, CFG, 7, prs)
            # ops를 열면 #1, #2가 넘어온다. #2가 #1의 파일을 곧 고쳤지만 #1을 가리키지 않아서 어림으로만 센다.
            self.assertEqual(before["lanes"], [{"globs": ["ops/**"], "auto": 2, "bad": [], "maybe": [1], "numbers": [2, 1]}])
            self.assertEqual(before["lane_ceiling"]["auto"], 2)
            self.assertIn("| `ops/**` | 2 | 0건, 어림 1건 (#1) |", learn.render_audit(before, CFG))
            tuned = gate.Config({
                "authors": {"auto_bots": ["dependabot[bot]"]},
                "paths": {"critical_keywords": ["auth"], "safe_with_tests": ["ops/**"], "bot_updates": ["uv.lock"]},
            }, source="후보")
            after = learn.audit("o/r", 90, 200, tuned, 7, prs)
        self.assertEqual({tier: stats["prs"] for tier, stats in after["tiers"].items()},
                         {"auto": 3, "review": 3, "critical": 1})
        text = learn.render_compare(before, after, CFG, tuned)
        self.assertIn("| 🟢 auto | 0 (0%) | 3 (42%) | 0 | 0 | 1 |", text)
        self.assertIn("새로 auto가 되는 PR: 3건", text)
        self.assertIn("- #1 PR 1 · 6줄 · me · 같은 파일을 곧 고침(어림) → #2", text)
        self.assertIn("- #5 PR 5 · 3줄 · dependabot[bot]", text)
        self.assertNotIn("- #6 ", text.split("critical → review")[0])  # 사람이 커밋을 얹은 봇 PR은 auto가 아니다
        self.assertIn("**critical → review: 2건**", text)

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

    def test_workflow_passes_on_the_pr_that_installs_the_gate(self):
        text = (KIT / "assets" / "workflow.yml").read_text(encoding="utf-8")
        missing = text.index('*"HTTP 404"*)')  # 기본 브랜치에 gate.py가 아직 없을 때만 통과하고, 다른 오류는 실패한다
        self.assertLess(text.index('if ! problem="$(fetch gate.py 2>&1)"; then'), missing)
        self.assertLess(missing, text.index("exit 0 ;;"))
        self.assertLess(text.index("exit 0 ;;"), text.index('*) echo "$problem" >&2; exit 1 ;;'))


@unittest.skipUnless(sys.platform.startswith("linux"), "배포 워크플로의 실행 환경은 ubuntu-latest")
class WorkflowExecution(unittest.TestCase):
    def run_workflow(self, gate_http="200", config_http="200"):
        # 실제 템플릿의 run 블록을 실행한다. 외부 API와 게이트 실행만 가짜 함수로 대신한다.
        text = (KIT / "assets" / "workflow.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(text.split("        run: |\n", 1)[1])
        stub = """
gh() {
    case "$*" in
        *"/commits/main"*) printf 'base\\n'; return 0 ;;
        *"/gate.py?ref=base"*) code="$GATE_HTTP" ;;
        *"/config.toml?ref=base"*) code="$CONFIG_HTTP" ;;
        *) echo "unexpected gh invocation: $*" >&2; return 92 ;;
    esac
    if [ "$code" != "200" ]; then
        echo "gh: simulated failure (HTTP $code)" >&2
        return 1
    fi
    printf '# fixture\\n'
}
python3() {
    echo "GATE_INVOKED"
    test "$PR_GATE_REF" = base
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": tmp, "RUNNER_TEMP": tmp,
                   "GITHUB_REPOSITORY": "o/r", "DEFAULT_BRANCH": "main", "PR_NUMBER": "1",
                   "PR_HEAD": "head1", "GATE_HTTP": gate_http, "CONFIG_HTTP": config_http}
            return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", stub + script],
                                  env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)

    def test_workflow_invokes_gate_only_after_successful_downloads(self):
        done = self.run_workflow()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("GATE_INVOKED", done.stdout)

    def test_workflow_preserves_install_exception_and_reports_other_gate_errors(self):
        missing = self.run_workflow(gate_http="404")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertIn("::notice::", missing.stdout)
        self.assertNotIn("GATE_INVOKED", missing.stdout)
        unavailable = self.run_workflow(gate_http="500")
        self.assertNotEqual(unavailable.returncode, 0)
        self.assertNotIn("GATE_INVOKED", unavailable.stdout)

    def test_workflow_fails_closed_if_installed_config_cannot_be_downloaded(self):
        for status in ("404", "403", "500"):
            with self.subTest(http=status):
                done = self.run_workflow(config_http=status)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("GATE_INVOKED", done.stdout)


if __name__ == "__main__":
    unittest.main()
