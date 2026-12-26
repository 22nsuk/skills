"""pr-risk-gate 테스트. 네트워크를 쓰지 않는다: Git은 임시 저장소, GitHub은 가짜 gh.

실행: python -m unittest discover -s tests -v
"""
import base64
import contextlib
import io
import json
import os
import re
import shutil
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

    def test_critical_except_carves_a_narrow_part_out_of_a_path_rule(self):
        cfg = gate.Config({"paths": {"critical": gate.DEFAULTS["paths"]["critical"] + ["scripts/**"],
                                     "critical_except": [".github/ISSUE_TEMPLATE/**", "scripts/test_*.py", ".github/**", "src/**",
                                                         "*.md"]}})
        # 예외에 걸린 파일은 경로 규칙만 건너뛴다. 허용 목록에 없으면 normal(등급은 review)이고 근거에 예외가 남는다.
        self.assertEqual(gate.classify_path(".github/ISSUE_TEMPLATE/bug.yml", cfg),
                         ("normal", "critical 예외 `.github/ISSUE_TEMPLATE/**` · 허용 목록에 없음"))
        self.assertEqual(gate.classify_path("scripts/test_release.py", cfg),
                         ("normal", "critical 예외 `scripts/test_*.py` · 허용 목록에 없음"))
        self.assertEqual(gate.classify_path("scripts/release.py", cfg), ("critical", "경로 규칙 `scripts/**`"))
        self.assertEqual(gate.classify_path("scripts/fixtures/test_data.py", cfg)[0], "critical")  # *는 폴더를 넘지 않는다
        # 키워드는 예외와 상관없이 본다.
        self.assertEqual(gate.classify_path("scripts/test_deploy.py", cfg),
                         ("critical", "critical 예외 `scripts/test_*.py` · 키워드 `deploy`"))
        # 게이트 자신의 파일, 워크플로와 워크플로가 부르는 저장소 안 액션은 아무리 넓은 예외로도 빠지지 않는다.
        for path in (".github/pr-risk-gate/config.toml", ".github/pr-risk-gate/gate.py", ".github/workflows/ci.yml",
                     ".GitHub/Workflows/ci.yml", ".github/actions/setup/action.yml"):
            self.assertEqual(gate.classify_path(path, cfg), ("critical", "경로 규칙 `.github/**`"), path)
        # 리뷰 규칙이 사는 REVIEW.md도 그렇다("*.md" 예외가 걸려도).
        self.assertEqual(gate.classify_path("REVIEW.md", cfg), ("critical", "경로 규칙 `REVIEW.md`"))
        # 경로 규칙에 걸리지 않는 파일에는 예외가 한 일이 없으니 근거에 적지 않는다.
        self.assertEqual(gate.classify_path("src/cart.py", cfg), ("normal", "허용 목록에 없음"))
        # 등급: 이슈 양식과 스크립트 테스트만 고친 PR은 critical이 아니라 review다. 문서 허용 목록에는 여전히 듣는다.
        self.assertEqual(tier(file(".github/ISSUE_TEMPLATE/bug.yml"), file("scripts/test_release.py", 30), file("README.md"), cfg=cfg), "review")
        self.assertEqual(tier(file(".github/ISSUE_TEMPLATE/bug.yml"), file("scripts/release.py"), cfg=cfg), "critical")
        self.assertEqual(tier(file(".github/ISSUE_TEMPLATE/guide.md"), cfg=cfg), "auto")
        # 기본값은 예외가 없다.
        self.assertEqual(gate.classify_path(".github/ISSUE_TEMPLATE/bug.yml", CFG)[0], "critical")

    def test_critical_except_can_join_conditional_lane_but_does_not_waive_its_checks(self):
        paths = {"critical": gate.DEFAULTS["paths"]["critical"] + ["scripts/**"],
                 "critical_except": ["scripts/test_*.py"], "safe_with_tests": ["src/**"]}
        cfg = gate.Config({"paths": paths})
        code, test = file("src/cart.py"), file("scripts/test_cart.py", 20)
        result = gate.classify(pr(code, test), cfg)
        self.assertEqual(result["tier"], "auto")
        self.assertEqual(result["files"][1]["class"], "conditional")
        self.assertIn("critical 예외", result["files"][1]["why"])
        self.assertEqual(tier(test, cfg=cfg), "review")
        self.assertEqual(tier(code, file("scripts/test_cart.py", 0), cfg=cfg), "review")
        self.assertEqual(tier(code, file("scripts/test_cart.py", 20, status="added"), cfg=cfg), "review")
        self.assertEqual(tier(code, test, cfg=gate.Config({"paths": paths | {"critical_except": []}})), "critical")
        self.assertEqual(tier(code, test, cfg=gate.Config({"paths": paths | {"review": ["scripts/test_*.py"]}})), "review")

    def test_broad_critical_except_keeps_agent_instructions_and_pr_template_critical(self):
        # 설치된 저장소처럼 review 목록을 직접 적은 설정에 넓은 예외를 더한다. 이 파일들은 그 review 목록에 없고 형식이 문서라서,
        # 예외로 빠지면 문서 허용 목록으로 auto가 되고 enforce에서는 CI가 통과하면 머지된다.
        data = tomllib.loads((KIT / "assets" / "config.toml").read_text(encoding="utf-8"))
        data["paths"]["critical_except"] = [".github/**", ".claude/**", "**/*.md"]
        cfg = gate.Config(data)
        for path, rule in ((".github/copilot-instructions.md", ".github/**"), (".github/instructions/py.instructions.md", ".github/**"),
                           (".github/agents/reviewer.agent.md", ".github/**"), (".github/chatmodes/plan.chatmode.md", ".github/**"),
                           (".github/pull_request_template.md", ".github/**"), (".github/PULL_REQUEST_TEMPLATE/release.md", ".github/**"),
                           (".claude/commands/ship.md", ".claude/**"), (".claude/agents/scout.md", ".claude/**"),
                           (".claude/rules/style.md", ".claude/**"), (".claude/settings.json", ".claude/**")):
            self.assertEqual(gate.classify_path(path, cfg), ("critical", f"경로 규칙 `{rule}`"), path)
            self.assertEqual(gate.classify_path(path, CFG), ("critical", f"경로 규칙 `{rule}`"), path)  # 예외가 없을 때와 같다
        # 템플릿에서 gate:sensitive 칸을 지우는 PR이 auto가 되지 않는다.
        self.assertEqual(tier(file(".github/pull_request_template.md", 0, 6), cfg=cfg), "critical")
        # 예외는 여전히 이슈 양식이나 기여 안내 같은 곳에 듣는다.
        self.assertEqual(tier(file(".github/ISSUE_TEMPLATE/guide.md"), file(".github/CONTRIBUTING.md"), cfg=cfg), "auto")
        # 예외 불가 목록은 모두 기본 critical 규칙 안이다. 그래서 예외를 적지 않은 저장소의 등급은 바뀌지 않는다.
        for prefix in gate.NO_EXCEPTION:
            self.assertEqual(gate.classify_path(prefix + "x.md", CFG)[0], "critical", prefix)
        for name in gate.NO_EXCEPTION_FILES:
            self.assertEqual(gate.classify_path(name, CFG)[0], "critical", name)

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
        # 테스트 줄은 조건부 한도에 세지 않는다. 테스트를 충실히 쓴 PR이 먼저 떨어지면 안 된다.
        # 전체 한도도 근거인 테스트 추가 줄은 빼고 센다. 지운 줄과 테스트 밖의 줄은 그대로 센다.
        self.assertEqual(tier(code, file("src/ui/button.test.tsx", additions=200), cfg=cfg), "auto")
        self.assertEqual(tier(code, file("src/ui/button.test.tsx", additions=320), cfg=cfg), "auto")
        churn = gate.classify(pr(code, file("src/ui/button.test.tsx", additions=320, deletions=310)), cfg)
        self.assertEqual(churn["tier"], "review")
        self.assertIn("변경 314줄 (자동 한도 300줄, 조건부 통로의 테스트 추가 320줄은 빼고 셈)", churn["blockers"])
        self.assertEqual(tier(file("README.md", additions=200), file("docs/b.md", additions=120)), "review")  # 통로 밖은 그대로
        # 빼고 세는 것은 큰 변경 기준(large_lines) 안에서만. 테스트가 아무리 많아도 큰 변경은 사람이 먼저 본다.
        huge = gate.classify(pr(code, file("src/ui/button.test.tsx", additions=597, deletions=0)), cfg)
        self.assertEqual(huge["blockers"], ["변경 601줄 (큰 변경 600줄 넘음. 테스트 추가 줄을 빼고 세도 자동으로 보내지 않음)"])
        big = gate.classify(pr(file("src/ui/button.tsx", additions=130), test), cfg)
        self.assertIn("테스트를 뺀 코드 131줄 (조건부 한도 120줄)", big["blockers"][0])
        self.assertEqual(tier(code, test, file("src/api/client.ts"), cfg=cfg), "review")
        self.assertEqual(tier(file("src/ui/LoginForm.tsx"), test, cfg=cfg), "critical")
        sloppy = file("src/ui/button.tsx", patch="@@ -1,0 +1,1 @@\n+// TODO: 나중에")
        self.assertEqual(tier(sloppy, test, cfg=cfg), "review")
        self.assertEqual(tier(file("src/cart.test.ts"), cfg=cfg), "review")

    def test_docs_named_like_tests_are_not_tests(self):
        # 테스트 목록을 설명하는 문서(KG_LOCAL_TESTS.md)를 고친 줄이 테스트 추가로 세어져 조건부 통로가 열릴 뻔했다.
        for path in ("docs/KG_LOCAL_TESTS.md", "tests/README.md", "spec/guide.rst", "e2e/notes.mdx"):
            self.assertFalse(gate.is_test(path), path)
        cfg = gate.Config({"paths": {"safe_with_tests": ["src/ui/**"], "tests": ["docs/TESTING.md"]}})
        self.assertFalse(gate.is_test("docs/TESTING.md", cfg))  # 설정에 적어도 문서는 테스트가 아니다
        result = gate.classify(pr(file("src/ui/button.tsx"), file("docs/KG_LOCAL_TESTS.md")), cfg)
        self.assertEqual(result["tier"], "review")
        self.assertIn("조건부 허용의 조건을 못 채움: 테스트 추가 없음", result["blockers"])
        self.assertIn("코드가 바뀌었는데 테스트 변경이 없음", result["attention"])

    def test_new_test_file_counts_only_where_ci_finds_tests_by_name(self):
        # 등록해야 도는 저장소에서는 새 테스트 파일을 더했다는 것이 그 테스트가 CI에서 돌았다는 근거가 못 된다.
        lane = {"safe_with_tests": ["src/ui/**"]}
        code = file("src/ui/button.tsx")
        added = file("src/ui/button.test.tsx", status="added", deletions=0)
        result = gate.classify(pr(code, added), gate.Config({"paths": lane}))
        self.assertEqual(result["tier"], "review")
        self.assertIn("밖이라 등록해야 돌아요. 근거로 세지 않음: `src/ui/button.test.tsx`", result["blockers"][0])
        cfg = gate.Config({"paths": lane | {"discovered_tests": ["src/**/*.test.tsx"]}})
        self.assertEqual(tier(code, added, cfg=cfg), "auto")
        # 이미 있던 테스트 파일에 더한 줄은 어디에 있든 센다. 그 파일은 이미 돌고 있다. 옮긴 파일은 새 파일로 본다.
        self.assertEqual(tier(code, file("e2e/button.spec.ts"), cfg=cfg), "auto")
        self.assertEqual(tier(code, file("e2e/button.spec.ts", status="renamed", previous="e2e/old.spec.ts"), cfg=cfg), "review")
        # 근거가 못 되는 새 테스트 줄은 전체 크기에서도 빼지 않는다.
        big = gate.classify(pr(code, file("e2e/big.spec.ts", status="added", additions=320, deletions=0),
                               file("src/ui/b.test.tsx")), cfg)
        self.assertIn("변경 325줄 (자동 한도 300줄, 조건부 통로의 테스트 추가 3줄은 빼고 셈)", big["blockers"])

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

    def test_comment_puts_where_to_look_right_under_the_tier(self):
        # 사람이 읽는 것은 등급과 "먼저 볼 곳"이다. 민감 파일이 많아도 그 목록이 밀려 내려가지 않는다.
        workflows = [file(f".github/workflows/w{n}.yml") for n in range(5)]
        result = gate.classify(pr(file("README.md"), file("src/cart.py"), *workflows, file("src/auth/login.py")), CFG)
        text = gate.render(result)
        lines = text.splitlines()
        self.assertEqual(result["tier"], "critical")
        self.assertLess(lines.index("**먼저 볼 곳**"), lines.index("**이 등급인 이유**"))
        self.assertLess(lines.index("**먼저 볼 곳**"), 8)
        # 민감 파일은 걸린 규칙별로 한 줄씩 묶고, 파일 하나하나는 접힌 표로 보낸다.
        self.assertIn("- 민감 파일 6개", lines)
        self.assertIn("  - 경로 규칙 `.github/**` 5개: `.github/workflows/w0.yml`, `.github/workflows/w1.yml`, "
                      "`.github/workflows/w2.yml` 외 2개", lines)
        self.assertIn("  - 키워드 `auth` 1개: `src/auth/login.py`", lines)
        self.assertNotIn("  - `.github/workflows/w4.yml`: 경로 규칙 `.github/**`", lines)
        # 접힌 표는 민감한 것부터. 같은 분류 안에서는 PR의 순서 그대로다.
        table = [line.split(" | ")[0].strip("| `") for line in lines if line.startswith("| `")]
        self.assertEqual(table[:6], [f".github/workflows/w{n}.yml" for n in range(5)] + ["src/auth/login.py"])
        self.assertEqual(table[6:], ["src/cart.py", "README.md"])
        # 꼬리말은 짧게. 라벨은 남길 수 있다고만 하고, 알릴 일이 있을 때만 한 줄이 더 붙는다.
        footer = lines[-1]
        self.assertIn("gate:too-strict", footer)
        self.assertNotIn("<br>", footer)
        self.assertIn("<br>쌓인 일</sub>", gate.render(result, upkeep="쌓인 일"))
        # 먼저 볼 것이 없는 PR에는 그 제목도 없다.
        self.assertNotIn("**먼저 볼 곳**", gate.render(gate.classify(pr(file("README.md")), CFG)))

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

    def test_skipped_test_note_is_for_test_frameworks_not_streams(self):
        def labels(*lines):
            patch = "@@ -1,0 +1,%d @@\n" % len(lines) + "\n".join("+" + line for line in lines)
            return [note["label"] for note in gate.classify(pr(file("src/Reader.java", patch=patch)), CFG)["notes"]]
        # Java 스트림과 입력의 skip(n)은 건너뛴 테스트가 아니다(운영 중인 저장소의 Java 코드에서 잘못 잡았다).
        self.assertEqual(labels("lines.stream().skip(1).forEach(this::add);", "in.skip(header);", "iterator.skip(n);"), [])
        self.assertEqual(labels("it.skip('x', () => {})", "describe.skip('y', fn)", "xit('z', fn)",
                                't.Skip("later")', "@pytest.mark.skip(reason='x')", "@Ignore"), ["테스트를 건너뜀"] * 6)

    def test_display_tests_that_skip_without_a_screen_are_noted(self):
        # 화면 없는 CI에서는 건너뛰어 통과로 끝난다(Java 데스크톱 앱). 화면이 있는 작업에 등록됐는지는 사람이 본다.
        def labels(*lines):
            patch = "@@ -1,0 +1,%d @@\n" % len(lines) + "\n".join("+" + line for line in lines)
            return [note["label"] for note in gate.classify(pr(file("src/test/java/a/ViewTest.java", patch=patch)), CFG)["notes"]]
        self.assertEqual(labels("Assumptions.assumeFalse(GraphicsEnvironment.isHeadless());",
                                'assumeTrue(!java.awt.GraphicsEnvironment.isHeadless(), "needs a display");',
                                '@DisabledIfSystemProperty(named = "java.awt.headless", matches = "true")'),
                         ["화면이 없으면 건너뜀"] * 3)
        self.assertEqual(labels("if (GraphicsEnvironment.isHeadless()) { return null; }"), [])
        cfg = gate.Config({"paths": {"safe_with_tests": ["src/main/java/**"],
                                     "discovered_tests": ["src/test/java/**/*Test.java"]}})
        view = file("src/test/java/a/ViewTest.java", status="added", deletions=0,
                    patch="@@ -0,0 +1,1 @@\n+    Assumptions.assumeFalse(GraphicsEnvironment.isHeadless());")
        result = gate.classify(pr(file("src/main/java/a/View.java"), view), cfg)
        self.assertEqual(result["tier"], "review")
        self.assertIn("조건부 허용의 조건을 못 채움: 먼저 볼 줄 1곳", result["blockers"])

    def test_runner_files_listed_in_paths_tests_count_as_tests(self):
        # C++ 포크의 PR: 테스트 실행기(runtests.cpp)를 고쳤는데 "테스트 변경이 없음"이라고 적었다. 낱말 규칙에 안 걸리는 이름이다.
        files = (file("cpp/command/runtests.cpp", additions=40), file("cpp/runcmdtests.sh", additions=10),
                 file("cpp/search/search.cpp"))
        plain = gate.classify(pr(*files), CFG)
        self.assertFalse(any(row["test"] for row in plain["files"]))
        self.assertNotIn("코드가 바뀌었는데 테스트 변경이 없음", plain["attention"])
        hint = next(item for item in plain["attention"] if "paths.tests" in item)
        self.assertIn("이름에 test가 든 파일: `cpp/command/runtests.cpp`, `cpp/runcmdtests.sh`", hint)
        cfg = gate.Config({"paths": {"tests": ["cpp/command/runtests.cpp", "cpp/runcmdtests.sh"]}})
        listed = gate.classify(pr(*files), cfg)
        self.assertEqual([row["test"] for row in listed["files"]], [True, True, False])
        self.assertFalse(any("테스트" in item for item in listed["attention"]))
        self.assertIn("| `cpp/command/runtests.cpp` | normal · 테스트 |", gate.render(listed))
        # 이름에 test가 들었다고 테스트가 되지는 않는다. 조건부 통로를 넓히는 일이라 설정에 적은 것만 더한다.
        self.assertFalse(gate.is_test("src/latest.py", cfg))
        lane = {"safe_with_tests": ["cpp/search/**"]}
        change = (file("cpp/search/search.cpp"), file("cpp/command/runtests.cpp"))
        self.assertEqual(tier(*change, cfg=gate.Config({"paths": lane})), "review")
        self.assertEqual(tier(*change, cfg=gate.Config({"paths": lane | {"tests": ["cpp/command/runtests.cpp"]}})), "auto")

    def test_shrinking_tests_names_the_files(self):
        # 건너뛰기 목록이 줄어든 PR에 "테스트가 줄었다"고만 적어 무엇을 볼지 몰랐다. 어느 파일인지 적는다.
        result = gate.classify(pr(file("tests/test_cart.py", additions=2, deletions=30),
                                  file("tests/test_ui.py", additions=5, deletions=1)), CFG)
        self.assertIn("테스트로 보는 파일에서 줄이 줄어듦 (-31 / +7줄): `tests/test_cart.py` (-30 / +2)", result["blockers"])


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
        # 통로가 있으면 새 테스트 파일을 근거로 세는 범위(discovered_tests)를 보여 준다. 비어 있으면 새 테스트 파일은 근거가 못 된다.
        self.assertIn("**새 테스트 파일을 조건부 통로의 근거로 세는 곳(`paths.discovered_tests`): 테스트 파일 1개 중 0개**", text)
        self.assertIn("밖에 있는 테스트 파일 예: `src/test_run.py`", text)
        lane.write_text('version = 1\n[paths]\nsafe_with_tests = ["src/**/*.py"]\ndiscovered_tests = ["src/test_*.py"]\n',
                        encoding="utf-8")
        text = out(gate.main, ["paths", str(self.repo.root), "--config", str(lane)])[1]
        self.assertIn("테스트 파일 1개 중 1개**", text)
        self.assertNotIn("밖에 있는 테스트 파일", text)
        # 이름에 test가 들었지만 테스트로 세지 않는 코드를 짚는다. paths.tests에 적으면 빠진다. 문서는 짚지 않는다.
        self.repo.write("cpp/runtests.cpp", "int main() {}\n")
        self.repo.write("src/latest.json", "{}\n")
        self.repo.write("docs/TESTING.rst", "테스트 목록\n")
        self.repo.commit("실행기")
        text = out(gate.main, ["paths", str(self.repo.root)])[1]
        self.assertIn("**이름에 test가 들었지만 테스트로 보지 않는 파일: 1개**", text)
        self.assertIn("- `cpp/runtests.cpp`", text)
        listed = Path(self.tmp.name) / "tests.toml"
        listed.write_text('version = 1\n[paths]\ntests = ["cpp/runtests.cpp"]\n', encoding="utf-8")
        self.assertNotIn("테스트로 보지 않는 파일", out(gate.main, ["paths", str(self.repo.root), "--config", str(listed)])[1])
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

    def test_revision_evidence_and_stale_base(self):
        self.branch()
        pr_ = gate.local_pr(self.repo.root, "main")
        revision = {key: pr_[key] for key in ("head", "base_sha")}
        review = REVIEW | {"revision": revision, "contracts": ["consumer contract"],
                           "verification_limits": ["GPU not run"], "integrations": ["engine abc / client def: CPU pass"]}
        self.review.write_text(json.dumps(review), encoding="utf-8")
        args = ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review), "--skip-checks"]
        code, text = out(gate.main, args)
        self.assertEqual(code, 0, text)
        body = out(gate.main, ["pr-body", str(self.repo.root)])[1]
        for expected in (*revision.values(), "consumer contract", "GPU not run", "engine abc / client def", "--skip-checks"):
            self.assertIn(expected, body)
        self.assertIn("| 설정 검사 명령 | 미실행: 명시적으로 건너뜀 (--skip-checks) |", body)
        self.assertNotIn("SHA는 제공되지 않아", body)
        self.assertEqual(self.repo.hook("gh pr create").returncode, 0)
        self.repo.git("checkout", "-q", "main")
        self.repo.write("README.md", "# changed base\n")
        self.repo.commit("advance base")
        self.repo.git("checkout", "-q", "feat/cart")
        self.assertEqual(self.repo.hook("gh pr create").returncode, 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(out(gate.main, ["pr-body", str(self.repo.root)])[0], 1)
        self.assertEqual(out(gate.main, args)[0], 1)  # old revision cannot be reused
        self.assertEqual(self.repo.hook("gh pr create").returncode, 2)

    def test_pr_body_records_what_ran_on_which_commit_and_what_is_left(self):
        # 로컬 통과, PR head의 CI, 병합 후 CI는 서로 다른 검증이다. 본문이 그 구분을 남겨야 다음 사람이 빈 검사부터 잇는다.
        self.branch()
        config = Path(self.tmp.name) / "checks.toml"
        config.write_text('version = 1\n[checks]\ncommands = ["exit 0"]\n', encoding="utf-8")
        args = ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review), "--config", str(config)]
        code, text = out(gate.main, args)
        self.assertEqual(code, 0, text)
        head = self.repo.git("rev-parse", "HEAD").strip()
        body = out(gate.main, ["pr-body", str(self.repo.root)])[1]
        self.assertIn("## 검증 기록\n\n| 검증한 커밋·패키지 | 실제로 실행한 검사 | 결과(통과·실패·미실행) |", body)
        self.assertIn(f"| `{head}` 로컬 (base `main` `", body)
        self.assertIn("| `exit 0` | 통과 |", body)
        self.assertIn(f"| `{head}` PR head | CI | 미실행: PR을 올린 뒤 확인 |", body)
        self.assertIn("- 남은 확인:\n  - 이 head의 PR CI, 병합 후 커밋의 CI.", body)
        self.assertIn("SHA는 제공되지 않아", body)
        # 검사 명령이 없으면 없다고 적는다. 빈칸은 통과로 읽힌다.
        self.assertEqual(out(gate.main, args[:-2])[0], 0)
        self.assertIn("| 설정 검사 명령 | 미실행: 설정에 없음 (checks.commands) |", out(gate.main, ["pr-body", str(self.repo.root)])[1])

    def test_failed_retry_invalidates_old_pass(self):
        self.branch()
        args = ["preflight", str(self.repo.root), "--base", "main", "--review", str(self.review)]
        self.assertEqual(out(gate.main, args)[0], 0)
        self.review.write_text(json.dumps(REVIEW | {"verification_limits": "not a list"}), encoding="utf-8")
        self.assertEqual(out(gate.main, args)[0], 1)
        self.assertEqual(self.repo.hook("gh pr create").returncode, 2)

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
        # 커밋별 CI: 결론("success", "failure"), "pending"(아직 도는 중), "none"(체크 없음). 기본은 success.
        self.checks = checks or {}
        self.runs, self.reviews, self.before = {}, {}, []  # 커밋별 Actions 실행 / PR별 리뷰 / (경로 조각, 할 일)
        self.comments, self.calls, self.repo_labels, self.graphql_error = [], [], [], None
        self.read_only, self.merge_error, self.merged = False, None, []
        self.compared = {}  # (앞, 뒤): 뒤에만 있는 커밋. "merge"로 시작하면 병합 커밋이다
        self.tree = ["README.md", "docs/a.md"]
        self.default_branch = "main"
        self.review_md = None  # 기본 브랜치의 REVIEW.md 내용. None이면 파일이 없다(404)
        self.config_changed = None  # 기본 브랜치에서 config.toml을 마지막으로 바꾼 때 (ISO 문자열)
        self.config_sha = "c0ffee1" + "0" * 33
        self.config_text = "version = 1\n"
        self.config_by_ref = {}  # ref(커밋이나 브랜치)별로 다른 config.toml. 없는 ref는 config_text
        self.default_head = "d" * 40  # 기본 브랜치의 최신 커밋

    def gh(self, endpoint, *, paginate=None, method="GET", data=None):
        self.calls.append((method, endpoint))
        for fragment, action in list(self.before):  # 이 호출 직전에 누군가 PR을 바꾼 상황을 흉내 낸다
            if fragment in endpoint:
                self.before.remove((fragment, action))
                action()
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
            if "/comments" in endpoint:  # 게이트가 단 코멘트는 그 PR에서만 보인다
                return [item for item in self.comments if item.get("issue", number) == number]
            if "/reviews" in endpoint:
                return self.reviews.get(number, [])
            if "/actions/runs?head_sha=" in endpoint:
                return self.runs.get(endpoint.split("head_sha=")[1].split("&")[0], [])
            if re.search(r"/commits/\w+/pulls", endpoint):
                # GitHub 문서대로: 기본 브랜치에 있는 커밋이면 그 커밋을 들여온 머지된 PR만, 없으면 그 커밋과 연결된 머지된 PR과
                # 열린 PR. 머리 커밋이 아니어도 PR에 담긴 커밋이면 연결된 것이다. 기본 브랜치로 머지된 PR에 담겼으면 기본 브랜치에 있다.
                sha = endpoint.split("/commits/")[1].split("/")[0]
                linked = [item for item in self.pulls.values()
                          if item["head"]["sha"] == sha or sha in [commit.get("sha") for commit in item.get("_commits", [])]]
                landed = [item for item in linked if item.get("merged_at") and item["base"]["ref"] == self.default_branch]
                if landed:
                    return [min(landed, key=lambda item: item["merged_at"])]
                return [item for item in linked if item.get("merged_at") or item["state"] == "open"]
            if "/compare/" in endpoint:
                assert paginate == "commits", endpoint  # 한 쪽만 읽으면 250개에서 잘린다
                commits = self.compared.get(tuple(endpoint.split("/compare/")[1].split("?")[0].split("...")), [])
                if isinstance(commits, Exception):
                    raise commits
                return [{"sha": name, "parents": [{}] * (2 if name.startswith("merge") else 1)} for name in commits]
            if "/check-runs" in endpoint:
                state = self.checks.get(endpoint.split("/commits/")[1].split("/")[0], "success")
                if isinstance(state, list):
                    return state
                if state == "none":
                    return []
                if state == "pending":
                    return [{"name": "ci", "status": "in_progress", "conclusion": None}]
                return [{"name": "ci", "status": "completed", "conclusion": state}]
            if endpoint.endswith("/status"):
                return {"total_count": 0, "state": "pending"}
            if re.fullmatch(r"repos/o/r/commits/[^?]+", endpoint):  # 브랜치의 최신 커밋
                return {"sha": self.default_head}
            if "/labels" in endpoint:
                return [{"name": name} for name in self.repo_labels]
            if "/git/trees/" in endpoint:
                return {"tree": [{"path": path} for path in self.tree]}
            if "/commits?path=" in endpoint:
                return [{"sha": self.config_sha, "commit": {"committer": {"date": self.config_changed}}}] if self.config_changed else []
            if "/contents/.github/pr-risk-gate/config.toml" in endpoint:
                text = self.config_by_ref.get(endpoint.split("?ref=", 1)[1] if "?ref=" in endpoint else "", self.config_text)
                return {"content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
            if "/contents/REVIEW.md" in endpoint:
                if self.review_md is None:
                    raise gate.GateError("gh 실패 (exit 1): gh: Not Found (HTTP 404)")
                if isinstance(self.review_md, Exception):
                    raise self.review_md
                return {"content": base64.b64encode(self.review_md.encode("utf-8")).decode("ascii")}
            if "pulls?state=open" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "open"]
            if "pulls?state=all" in endpoint:
                page = int(endpoint.rsplit("page=", 1)[1])
                items = sorted(self.pulls.values(), key=lambda item: item["number"])
                # 실제 목록 API처럼 changed_files를 뺀다. 그 수는 PR 하나를 받아야 나온다.
                return [{key: value for key, value in item.items() if key != "changed_files"}
                        for item in items[(page - 1) * 100:page * 100]]
            if "pulls?state=closed" in endpoint:
                return [item for item in self.pulls.values() if item["state"] == "closed"]
            if endpoint.count("/") == 2:  # repos/o/r
                return {"default_branch": self.default_branch}
            return self.pulls[number]
        if method == "POST" and endpoint.endswith("/labels") and "issues" not in endpoint:
            self.repo_labels.append(data["name"])
        elif method == "POST" and endpoint.endswith("/labels"):
            self.pulls[number]["labels"] += [{"name": name} for name in data["labels"]]
        elif method == "DELETE":
            gone = endpoint.rsplit("/", 1)[1].replace("%3A", ":")
            if gone not in [item["name"] for item in self.pulls[number]["labels"]]:
                raise gate.GateError("gh 실패 (exit 1): gh: Label does not exist (HTTP 404)")
            self.pulls[number]["labels"] = [item for item in self.pulls[number]["labels"] if item["name"] != gone]
        elif method == "POST" and endpoint.endswith("/comments"):
            self.comments.append({"id": len(self.comments) + 1, "issue": number, "user": {"login": gate.BOT},
                                  "body": data["body"]})
        elif method == "PATCH":
            comment_id = int(endpoint.rsplit("/", 1)[1])
            next(item for item in self.comments if item["id"] == comment_id)["body"] = data["body"]
        elif method == "PUT":
            if self.merge_error:
                raise gate.GateError(self.merge_error)
            if data["sha"] != self.pulls[number]["head"]["sha"]:  # GitHub도 head가 다르면 거절한다
                raise gate.GateError("gh 실패 (exit 1): gh: Head branch was modified. Review and try the merge again. (HTTP 409)")
            self.pulls[number]["state"] = "closed"
            self.merged.append((number, data["sha"], data["merge_method"]))
            return {"merged": True}
        return None

    def graphql(self, query, **variables):
        self.calls.append(("GRAPHQL", "enable" if "enablePullRequestAutoMerge" in query else "disable"))
        if self.graphql_error:
            raise gate.GateError(self.graphql_error)

    def did(self, method, fragment=""):
        return [call for call in self.calls if call[0] == method and fragment in call[1]]

    def comment(self, number):
        return next(item["body"] for item in self.comments if item.get("issue") == number)


def sha(number):
    return f"{number:040x}"


def headed(number, files, **extra):
    """merge 명령이 받는 40자리 head SHA를 단 PR."""
    return raw_pr(number, files, **({"head": {"sha": sha(number), "repo": {"full_name": "o/r"}}} | extra))


def review(text, commit, *, auto=True, **extra):
    """자동 리뷰 하나. PR 작성자와 같은 계정이 의견(COMMENTED)으로 남긴다."""
    mark = f"\n\n<!-- dot-automatic-review: repo=o/r pr=1 head={commit} -->" if auto else ""
    return {"user": {"login": "me"}, "state": "COMMENTED", "author_association": "OWNER", "commit_id": commit,
            "body": text + mark} | extra


ENFORCE = gate.Config({"mode": "enforce"})


class Calls(unittest.TestCase):
    """gh를 부르는 자리. 실제 프로세스 대신 정해 둔 답을 돌려준다."""

    def replies(self, *replies):
        done = [subprocess.CompletedProcess([], code, stdout.encode(), stderr.encode()) for code, stdout, stderr in replies]
        for patcher in (mock.patch.object(gate.subprocess, "run", side_effect=done), mock.patch.object(gate.time, "sleep")):
            started = patcher.start()
            self.addCleanup(patcher.stop)
            yield started

    def test_reads_are_retried_after_a_passing_failure(self):
        broken, busy = (1, "", "unexpected end of JSON input"), (1, "", "gh: No server is currently available (HTTP 503)")
        ran, slept = self.replies(broken, busy, (0, '{"ok": 1}', ""))
        self.assertEqual(gate.gh("repos/o/r"), {"ok": 1})
        self.assertEqual((ran.call_count, slept.call_count), (3, 2))

    def test_retries_end_and_never_repeat_a_write_or_a_refusal(self):
        busy = (1, "", "gh: busy (HTTP 502)")
        for method, replies, times in (("GET", [busy] * 4, 3), ("PUT", [busy] * 2, 1), ("POST", [busy] * 2, 1),
                                       ("GET", [(1, "", "gh: Not Found (HTTP 404)")] * 2, 1)):
            with self.subTest(method=method, times=times):
                ran, _ = self.replies(*replies)
                with self.assertRaises(gate.GateError):
                    gate.gh("repos/o/r", method=method)
                self.assertEqual(ran.call_count, times)

    def test_a_refusal_written_over_several_lines_keeps_its_reason(self):
        # 실제로 겪었다. 마지막 줄만 보면 " (HTTP 405)"만 남아 이유를 알 수 없었다.
        list(self.replies((1, "", "gh: Repository rule violations found\n\nHead branch is out of date\n\n (HTTP 405)\n")))
        with self.assertRaises(gate.GateError) as caught:
            gate.gh("repos/o/r/pulls/1/merge", method="PUT", data={})
        self.assertIn("Repository rule violations found Head branch is out of date (HTTP 405)", str(caught.exception))


def raw_pr(number, files, **extra):
    base = {"number": number, "title": f"PR {number}", "body": "", "state": "open", "draft": False,
            "user": {"login": "me"}, "author_association": "OWNER", "labels": [], "node_id": f"PR_{number}",
            "head": {"sha": f"head{number}", "repo": {"full_name": "o/r"}},
            "base": {"sha": "base", "ref": "main", "repo": {"full_name": "o/r", "default_branch": "main"}},
            "changed_files": len(files),
            "auto_merge": None, "updated_at": "2026-12-01T00:00:00Z", "merged_at": None,
            "_files": [{"filename": name, "status": "modified", "additions": 2, "deletions": 1, "patch": ""} for name in files]}
    return base | extra


class GitHubSide(unittest.TestCase):
    def setUp(self):
        # UNTRUSTED_EVENT는 import 때 러너의 GITHUB_EVENT_NAME으로 정해진다. pull_request로 도는 CI에서도
        # 결과가 같도록 False로 고정하고, pull_request 길을 보는 테스트만 True로 바꾼다.
        self.enterContext(mock.patch.object(gate, "UNTRUSTED_EVENT", False))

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

    def test_ci_labels_and_comments_but_never_merges(self):
        # 분류 워크플로는 enforce여도 머지하지 않는다. auto PR의 코멘트에는 병합 워크플로가 이어받는다고 적는다.
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"]), raw_pr(2, ["src/cart.py"]), raw_pr(3, ["src/auth/x.py"])]))
        for number in (1, 2, 3):
            out(gate.run_ci, "o/r", number, f"head{number}", ENFORCE, post=True)
        self.assertFalse(fake.did("GRAPHQL") or fake.did("PUT"))
        self.assertEqual([[item["name"] for item in fake.pulls[n]["labels"]] for n in (1, 2, 3)],
                         [["gate:auto"], ["gate:review"], ["gate:critical"]])
        self.assertIn(gate.MERGE_PENDING, fake.comment(1))
        self.assertNotIn("자동 머지:", fake.comment(2) + fake.comment(3))
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)  # observe면 머지 이야기를 하지 않는다
        self.assertNotIn("자동 머지:", fake.comment(1))

    def test_ci_classifies_with_the_labels_read_right_before_writing(self):
        # 파일을 받는 사이 사람이 보류 라벨을 붙였다. 쓰기 직전의 라벨로 분류해야 auto라고 적지 않는다.
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        fake.before.append(("/files", lambda: fake.pulls[1]["labels"].append({"name": "gate:hold"})))
        result, _ = out(gate.run_ci, "o/r", 1, "head1", ENFORCE, post=True)
        self.assertEqual(result["tier"], "critical")
        self.assertIn("gate:critical", [item["name"] for item in fake.pulls[1]["labels"]])
        self.assertNotIn(gate.MERGE_PENDING, fake.comment(1))

    def test_merge_waits_for_ci_then_merges_the_commit_it_classified(self):
        fake = self.use(FakeGitHub([headed(1, ["README.md"])], checks={sha(1): "pending"}))
        out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        self.assertFalse(fake.merged)
        self.assertIn("CI를 기다려요", fake.comment(1))
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:auto"])
        fake.checks[sha(1)] = "success"
        _, printed = out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        self.assertEqual(fake.merged, [(1, sha(1), "squash")])
        self.assertIn("CI가 모두 통과해서 머지했어요", fake.comment(1))
        self.assertIn("머지함", printed)
        # 머지된 뒤에 늦게 끝난 CI가 깨워도 할 일이 없다.
        self.assertIn("열린 PR이 없음", out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)[1])
        self.assertEqual(len(fake.merged), 1)

    def test_merge_leaves_review_critical_and_observe_alone(self):
        fake = self.use(FakeGitHub([headed(1, ["src/cart.py"]), headed(2, ["src/auth/x.py"]), headed(3, ["README.md"])]))
        for number in (1, 2):
            out(gate.run_merge, "o/r", sha(number), ENFORCE, post=True)
        out(gate.run_merge, "o/r", sha(3), CFG, post=True)
        self.assertFalse(fake.merged)
        self.assertEqual([[item["name"] for item in fake.pulls[n]["labels"]] for n in (1, 2, 3)],
                         [["gate:review"], ["gate:critical"], ["gate:auto"]])
        self.assertNotIn("자동 머지:", fake.comment(1) + fake.comment(2) + fake.comment(3))
        self.assertFalse(fake.did("GET", "/actions/runs"))  # auto가 아니거나 observe면 CI를 볼 일도 없다

    def test_merge_needs_every_check_to_pass_and_no_change_request(self):
        fake = self.use(FakeGitHub([headed(n, ["README.md"]) for n in (1, 2, 3, 4)],
                                   checks={sha(1): "failure", sha(2): "none"}))
        # 체크는 모두 통과했지만 아직 체크가 붙지 않은 워크플로가 있다. 그것도 기다린다.
        fake.runs[sha(3)] = [{"path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success"},
                             {"path": ".github/workflows/slow.yml", "status": "queued", "conclusion": None}]
        fake.reviews[4] = [{"user": {"login": "kim"}, "state": "CHANGES_REQUESTED"},
                           {"user": {"login": "lee"}, "state": "COMMENTED"}]
        for number in (1, 2, 3, 4):
            out(gate.run_merge, "o/r", sha(number), ENFORCE, post=True)
        self.assertFalse(fake.merged)
        self.assertIn("CI가 실패해서", fake.comment(1))
        self.assertIn("통과한 CI가 없어서", fake.comment(2))
        self.assertIn("CI를 기다려요", fake.comment(3))
        self.assertIn("변경 요청 리뷰", fake.comment(4))
        # 같은 사람이 나중에 승인하면 변경 요청은 풀린다.
        fake.reviews[4].append({"user": {"login": "kim"}, "state": "APPROVED"})
        out(gate.run_merge, "o/r", sha(4), ENFORCE, post=True)
        self.assertEqual(fake.merged, [(4, sha(4), "squash")])

    def test_ci_status_does_not_count_the_gate_itself(self):
        fake = self.use(FakeGitHub([]))
        fake.runs["s"] = [{"path": ".github/workflows/pr-risk-gate.yml", "status": "in_progress", "conclusion": None},
                          {"path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success"}]
        self.assertEqual(gate.ci_status("o/r", "s"), "passed")
        fake.runs["s"].append({"path": ".github/workflows/lint.yml", "status": "completed", "conclusion": "cancelled"})
        self.assertEqual(gate.ci_status("o/r", "s"), "failed")
        fake.checks["t"] = [{"name": "pr-risk-gate", "status": "completed", "conclusion": "failure"},
                            {"name": "build", "status": "completed", "conclusion": "success"}]
        self.assertEqual(gate.ci_status("o/r", "t"), "passed")

    def test_ci_status_counts_only_the_newest_run_of_a_workflow(self):
        # PR을 닫았다 다시 열어 CI가 다시 돌았다. 동시 실행 설정이 앞 실행을 취소했다. 마지막 실행이 통과했으면 통과다.
        fake = self.use(FakeGitHub([]))
        run = {"path": ".github/workflows/ci.yml", "event": "pull_request", "status": "completed"}
        fake.runs["s"] = [run | {"id": 9, "conclusion": "success"}, run | {"id": 7, "conclusion": "cancelled"}]
        self.assertEqual(gate.ci_status("o/r", "s"), "passed")
        # 순서가 아니라 번호로 고른다. 더 새 실행이 실패했으면 실패다.
        fake.runs["s"] = [run | {"id": 7, "conclusion": "success"}, run | {"id": 9, "conclusion": "failure"}]
        self.assertEqual(gate.ci_status("o/r", "s"), "failed")
        # 다른 이벤트로 돈 같은 워크플로는 따로 센다.
        fake.runs["s"] = [run | {"id": 9, "conclusion": "success"},
                          run | {"id": 8, "event": "push", "conclusion": "failure"}]
        self.assertEqual(gate.ci_status("o/r", "s"), "failed")

    def test_merge_rechecks_the_pr_right_before_merging(self):
        # CI를 보는 사이 사람이 보류 라벨을 붙였다. 머지 직전에 다시 분류해서 멈춘다.
        fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
        fake.before.append(("/actions/runs", lambda: fake.pulls[1]["labels"].append({"name": "gate:hold"})))
        out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        self.assertFalse(fake.merged)
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:hold", "gate:critical"])
        self.assertIn("`critical`", fake.comment(1))
        # 그 사이 새 커밋이 올라왔다면 이 실행은 손을 뗀다. 새 커밋은 그 커밋의 실행이 다시 분류한다.
        moved = self.use(FakeGitHub([headed(2, ["README.md"])]))
        moved.before.append(("/reviews", lambda: moved.pulls[2]["head"].update(sha="f" * 40)))
        self.assertEqual(out(gate.run_merge, "o/r", sha(2), ENFORCE, post=True)[0], [None])
        self.assertFalse(moved.merged or moved.comments)

    def test_merge_skips_prs_it_must_not_touch(self):
        fake = self.use(FakeGitHub([
            headed(1, ["README.md"], draft=True),
            headed(2, ["README.md"], head={"sha": sha(2), "repo": {"full_name": "someone/r"}}),
            headed(3, ["README.md"], base={"sha": "base", "ref": "develop",
                                           "repo": {"full_name": "o/r", "default_branch": "main"}}),
            headed(4, ["README.md"]),
        ]))
        for number in (1, 2, 3):
            self.assertEqual(out(gate.run_merge, "o/r", sha(number), ENFORCE, post=True)[0], [None])
        # 병합 워크플로가 받은 커밋이 이미 head가 아니면 그 PR을 머지하지 않는다.
        self.assertIsNone(out(gate.merge_pr, "o/r", 4, "e" * 40, ENFORCE, post=True)[0])
        self.assertFalse(fake.merged or fake.comments or fake.did("POST"))

    def test_merge_reports_a_refused_merge_and_turns_off_old_auto_merge(self):
        fake = self.use(FakeGitHub([headed(1, ["README.md"], auto_merge={"enabled_by": {"login": gate.BOT}}),
                                    headed(2, ["src/cart.py"], auto_merge={"enabled_by": {"login": "a-human"}})]))
        fake.merge_error = "gh 실패 (exit 1): gh: Pull Request is not mergeable (HTTP 405)"
        out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        out(gate.run_merge, "o/r", sha(2), ENFORCE, post=True)
        self.assertEqual(fake.did("GRAPHQL"), [("GRAPHQL", "disable")])  # 사람이 켠 자동 머지는 그대로 둔다
        self.assertIn("예전 판이 켠 GitHub 자동 머지를 껐어요", fake.comment(1))
        self.assertIn("머지하지 못했어요.", fake.comment(1))
        self.assertIn("(GitHub의 답: Pull Request is not mergeable (HTTP 405))", fake.comment(1))
        self.assertEqual(fake.pulls[1]["state"], "open")

    def test_refused_merge_says_why_and_what_to_do(self):
        cases = [("behind", "브랜치가 뒤처짐", "gh api -X PUT repos/o/r/pulls/1/update-branch"), ("dirty", "충돌", "충돌을 풀어"),
                 ("blocked", "규칙이 막음", "브랜치 규칙이 막았어요"), ("unknown", "머지 실패", "이유를 확인한 뒤")]
        for state, short, todo in cases:
            with self.subTest(state=state):
                fake = self.use(FakeGitHub([headed(1, ["README.md"], mergeable_state=state)]))
                fake.merge_error = "gh 실패 (exit 1): gh: Repository rule violations found (HTTP 405)"
                out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
                self.assertIn(todo, fake.comment(1))
                self.assertIn("Repository rule violations found", fake.comment(1))
                self.assertIn(f"| {short} |", out(gate.sweep, "o/r", CFG, merge=True)[1])
                self.assertFalse(fake.did("PUT", "update-branch"))  # 알려 주기만 하고 브랜치를 바꾸지 않는다
        # 거절된 사이 다른 곳에서 머지됐거나 새 커밋이 올라왔으면 그렇게 적는다.
        for change, said in ((lambda pull: pull.update(merged=True), "먼저 머지했어요"),
                             (lambda pull: pull["head"].update(sha="f" * 40), "새 커밋이 올라왔어요")):
            fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
            fake.merge_error = "gh 실패 (exit 1): gh: Head branch was modified (HTTP 409)"
            fake.before.append(("/merge", lambda: change(fake.pulls[1])))
            out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
            self.assertIn(said, fake.comment(1))

    def test_a_blocking_review_stops_the_merge_and_no_review_does_not(self):
        # 자동 리뷰는 작성자와 같은 계정이라 "변경 요청"이 아니라 의견으로 온다. 리뷰가 없는 PR은 그대로 머지한다.
        fake = self.use(FakeGitHub([headed(n, ["README.md"]) for n in (1, 2, 3)]))
        fake.reviews[2] = [review("1. **[P2] 기록이 사라집니다.**", "a", html_url="https://github.com/o/r/pull/2#r1")]
        fake.reviews[3] = [review("**[P3] 문구**", "a")]
        for number in (1, 2, 3):
            out(gate.run_merge, "o/r", sha(number), ENFORCE, post=True)
        self.assertEqual([number for number, *_ in fake.merged], [1, 3])
        self.assertIn("[독립 리뷰](https://github.com/o/r/pull/2#r1)가 막고 있어서 머지하지 않아요 (P2 지적)", fake.comment(2))
        self.assertIn(gate.BY_HAND, fake.comment(2))
        self.assertIn("리뷰가 막음 |", out(gate.sweep, "o/r", CFG, merge=True)[1])
        self.assertEqual(len(fake.merged), 2)
        # CI가 아직 돌고 있어도 막는 리뷰를 먼저 알린다.
        fake.checks[sha(2)] = "pending"
        out(gate.run_merge, "o/r", sha(2), ENFORCE, post=True)
        self.assertIn("막고 있어서", fake.comment(2))
        # 고친 커밋이 올라오면 새 리뷰가 없어도 풀린다.
        fake.checks[sha(2)] = "success"
        fake.compared = {("a", sha(2)): ["c2"], ("main", sha(2)): ["c1", "c2"]}
        out(gate.run_merge, "o/r", sha(2), ENFORCE, post=True)
        self.assertEqual(fake.merged[-1], (2, sha(2), "squash"))

    def test_a_review_posted_while_ci_is_read_stops_the_merge(self):
        for late in (review("[P2] 늦게 찾음", sha(1)), {"user": {"login": "kim"}, "state": "CHANGES_REQUESTED"}):
            for merge in (lambda: gate.run_merge("o/r", sha(1), ENFORCE, post=True), lambda: gate.sweep("o/r", CFG, merge=True)):
                fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
                # sweep은 CI를 먼저 읽으니, 첫 리뷰 조회가 끝난 뒤의 PR 재조회 때 올라온 것으로 흉내 낸다.
                reads = []
                real = fake.gh

                def gh(endpoint, **options):
                    answer = real(endpoint, **options)
                    if "/reviews" in endpoint:
                        reads.append(list(answer))
                        fake.reviews[1] = [late]
                    return answer
                with mock.patch.object(gate, "gh", gh):
                    out(merge)
                self.assertEqual(reads, [[], [late]])
                self.assertFalse(fake.did("PUT"))

    def merges_while(self, reviews, step, change):
        """경로에 step이 든 읽기의 답을 받은 직후 change(fake, 몇 번째인지)가 일어날 때, 두 병합 경로가 머지한 수와 기록된 호출."""
        for merge in (lambda: gate.run_merge("o/r", sha(1), ENFORCE, post=True), lambda: gate.sweep("o/r", ENFORCE, merge=True)):
            fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
            fake.reviews[1] = reviews
            fake.compared = {("a", sha(1)): ["c2"], ("b", sha(1)): ["c1", "c2"], ("main", sha(1)): ["c1", "c2"]}
            real, seen = fake.gh, []

            def gh(endpoint, **options):
                answer = real(endpoint, **options)
                if step in endpoint:
                    seen.append(endpoint)
                    change(fake, len(seen))
                return answer
            with mock.patch.object(gate, "gh", gh):
                out(merge)
            yield len(fake.merged), fake.calls

    def test_a_review_posted_while_commits_are_compared_stops_the_merge(self):
        # 앞선 막음이 풀렸는지 비교하는 사이 새 리뷰가 올라온다. 비교는 두 번(리뷰 뒤, 기본 브랜치와)씩 처음 볼 때와
        # 머지 직전에 하고, 끝으로 기본 브랜치와 한 번 더 한다.
        old = review("[P2] 앞선 문제", "a")
        for number in (1, 2, 3, 4, 5):
            for late, merged in ((review("[P1] 새 문제", sha(1)), 0), (review("문제 없음", sha(1)), 1)):
                def post(fake, count, number=number, late=late):
                    if count == number:
                        fake.reviews[1] = [old, late]
                for result, calls in self.merges_while([old], "/compare/", post):
                    self.assertEqual(result, merged, number)
                    if merged:  # 마지막에는 PR 읽기, 리뷰 읽기, 머지 요청만 이어진다
                        put = next(n for n, (method, _) in enumerate(calls) if method == "PUT")
                        self.assertEqual([endpoint.split("?")[0] for _, endpoint in calls[put - 2:put]],
                                         ["repos/o/r/pulls/1", "repos/o/r/pulls/1/reviews"])

    def test_a_hold_put_on_while_commits_are_compared_stops_the_merge(self):
        # 비교하는 사이 사람이 보류 라벨을 붙이거나, 작성자가 본문에 민감하다고 표시하거나, draft로 되돌렸다.
        changes = (("gate:critical", lambda pull: pull["labels"].append({"name": "gate:hold"})),
                   ("gate:review", lambda pull: pull.update(body="- [x] 비밀값을 다룬다 <!-- gate:sensitive -->")),
                   (None, lambda pull: pull.update(draft=True)))
        for number in (1, 2, 3, 4, 5):
            for label, change in changes:
                def hold(fake, count, number=number, change=change):
                    if count == number:
                        change(fake.pulls[1])
                for n, (result, calls) in enumerate(self.merges_while([review("[P2] 앞선 문제", "a")], "/compare/", hold)):
                    self.assertEqual(result, 0, (label, number))
                    if label and n == 0:  # 병합 워크플로는 새 등급도 적는다
                        self.assertIn(("POST", "repos/o/r/issues/1/labels"), calls)

    def test_a_preview_reads_the_pr_again_without_writing(self):
        for change, tier in ((lambda pull: pull["labels"].append({"name": "gate:hold"}), "critical"),
                             (lambda pull: pull.update(draft=True), None), (lambda pull: None, "auto")):
            fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
            fake.reviews[1] = [review("[P2] 하나", "a"), review("[P2] 둘", "b")]
            fake.compared = {("a", sha(1)): ["c1", "c2"], ("b", sha(1)): ["c2"], ("main", sha(1)): ["c1", "c2"]}
            fake.before.append(("/status", lambda change=change: change(fake.pulls[1])))
            results, printed = out(gate.run_merge, "o/r", sha(1), ENFORCE, post=False)
            self.assertEqual(results[0] and results[0]["tier"], tier)
            self.assertEqual("--post로 돌면" in printed, tier == "auto")
            self.assertFalse([call for call in fake.calls if call[0] != "GET"])
        # 기본 브랜치와는 처음 볼 때 한 번, 머지 직전에 두 번 비교한다. 막는 리뷰가 여럿이어도 늘지 않는다.
        self.assertEqual(sum("/compare/main..." in endpoint for _, endpoint in fake.calls), 3)

    def test_a_block_is_judged_again_with_the_base_right_before_the_merge(self):
        # 막음을 푼 커밋이 처음 확인한 뒤 기본 브랜치에 들어갔다. PR이 더한 커밋이 없어졌으니 막음이 남는다.
        for step, number in (("/status", 1), ("/reviews", 2)):  # CI를 읽은 뒤, PR과 라벨을 마지막으로 읽은 뒤
            def land(fake, count, number=number):
                if count == number:
                    fake.compared["main", sha(1)] = ["c1"]
            for result, _ in self.merges_while([review("[P2] x", "a")], step, land):
                self.assertEqual(result, 0, step)
        # 막는 리뷰가 둘이면 비교가 일곱 번이다(처음에 셋, 머지 직전에 셋, 끝으로 기본 브랜치와 하나). 마지막 비교가 끝나기 전에 움직이면 모두 안다.
        for number in range(1, 8):
            def land_between(fake, count, number=number):
                if count == number:
                    fake.compared["main", sha(1)] = ["c1"]
            for result, calls in self.merges_while([review("[P2] 둘", "b"), review("[P2] 하나", "a")], "/compare/", land_between):
                self.assertEqual(result, number == 7, number)
                if number == 7:
                    self.assertEqual(sum("/compare/" in endpoint for _, endpoint in calls), 7)

    def test_a_new_commit_clears_a_block_but_merging_the_base_does_not(self):
        fake = self.use(FakeGitHub([]))
        # b는 리뷰가 본 커밋이고, PR은 그때까지 c1·c2를 더했다. m1·m2는 기본 브랜치의 커밋이다. head마다 (b 뒤의 커밋, main에 없는 커밋)
        heads = {"merged": (["m1", "merge1"], ["c1", "c2", "merge1"]),
                 "again": (["m1", "merge1", "m2", "merge2"], ["c1", "c2", "merge1", "merge2"]),
                 "landed": (["m1", "merge1"], ["c2", "merge1"]),  # c1이 기본 브랜치에 따로 들어간 뒤 합쳤다
                 "reset": ([], ["c1"]),  # 커밋을 덜어 내기만 했다
                 "fix": (["c3"], ["c1", "c2", "c3"]), "both": (["m1", "c3", "merge1"], ["c1", "c2", "c3", "merge1"]),
                 "pulled": (["c3", "merge1"], ["c1", "c2", "c3", "merge1"]),  # 고친 브랜치를 합쳤다
                 "amended": (["c4"], ["c1", "c4"])}
        for head, (after, own) in heads.items():
            fake.compared.update({("b", head): after, ("main", head): own})
        fake.compared["gone", "fix"] = gate.GateError("gh 실패 (exit 1): gh: Not Found (HTTP 404)")

        def held(head, *reviews):
            return bool(gate.review_block("o/r", {"base_ref": "main", "head": head}, reviews, CFG.trusted, {}))
        block = review("[P2] x", "b")
        self.assertFalse(held("b"))  # 리뷰가 없으면 막지 않는다
        self.assertTrue(held("b", block))
        self.assertFalse(fake.calls)  # 막는 리뷰가 없거나 head를 본 리뷰면 비교할 것도 없다
        for head in ("merged", "again", "landed", "reset"):
            self.assertTrue(held(head, block), head)
        for head in ("fix", "both", "pulled", "amended"):
            self.assertFalse(held(head, block), head)
            self.assertTrue(held(head, block, review("[P1] 새 문제", head)), head)
        # 올라온 순서나 깨끗한 리뷰는 상관없다. 새 커밋이 올라오지 않은 막는 리뷰가 있는지만 본다.
        self.assertTrue(held("merged", review("문제 없음", "merged"), block, review("문제 없음", "merged")))
        self.assertTrue(held("fix", review("[P2] x", "gone")))  # 비교하지 못하면 사람이 본다

    def test_what_counts_as_a_blocking_review(self):
        def finding(text, **extra):
            return gate.review_finding(review(text, "a", **extra), CFG.trusted)
        mark = "<!-- gate:review block -->"
        self.assertEqual(finding("**[P2] 하나** [P1, 차단] 둘 [P3] 셋"), "P1, P2")
        for text in ("문제 없음", "기존 P2 해소", "[P3, 비차단] 문구"):
            self.assertIsNone(finding(text), text)
        # 표식은 본문의 맨 앞이나 맨 끝에 한 줄로 적는다. 표식이 여럿이면 이어서 적는다.
        auto = "<!-- dot-automatic-review: repo=o/r pr=1 head=a -->"
        for text in (mark, f"{mark}\n고쳐 주세요\n\n---\n_서명_", f"고쳐 주세요\n\n{mark}\n", f"\r\n{mark}\r\n고쳐 주세요\r\n", f"{auto}\n{mark}\n글",
                     f"글\n{mark}\n\n{auto}", "<!-- gate:review block: 데이터 손실 -->\n글", f"{mark}\n\n예: `{mark}`\n```\n{mark}\n```", f"```\n닫지 않은 코드\n\n{mark}"):
            self.assertEqual(finding(text, auto=False), "", text)
        self.assertEqual(finding(f"{auto}\n## 리뷰\n[P1] 문제", auto=False), "P1")
        # 같은 봇이 같은 커밋에 뒤이어 올리는 보충 리뷰도 같은 규칙으로 읽는다. 실제 표식의 모양이다.
        extra = "<!-- dot-automatic-review-supplement: repo=o/r pr=1 head=a finding=opened-content-digest -->"
        self.assertEqual(finding(f"{extra}\n### 추가 1건\n\n**[P2] 문제**", auto=False), "P2")
        for text in (f"{extra}\n추가 비차단 P3", f"{extra}\n[P3] 문구", f"글\n{extra}\n[P2] 인용", "<!-- dot-automatic-reviewer: x -->\n[P2] 문제"):
            self.assertIsNone(finding(text, auto=False), text)
        # 글 가운데, 코드 블록, 인용 안의 표식은 예문이다. 섞여 있어도 같다.
        inline, quoted = f"글 {mark} 글", f"> {mark}"
        fenced = [f"{space}{fence}\n{mark}\n{space}{fence}" for space in ("", " ", "   ") for fence in ("```", "~~~~")]
        examples = [inline, f"문서의 `{mark}` 설명", quoted, f"    {mark}", *fenced]
        for text in [*examples, "\n\n".join(examples), "\n\n".join(reversed(examples)), f"{inline}\n\n{fenced[0]}", f"{quoted}\n\n{fenced[1]}",
                     f"예:\n{mark}\n이렇게 적어요", f"{mark} 이렇게 적어요", "", "[P1] 이런 뜻인가요?", f"[P1] 인용\n```\n{auto}\n```", f"> [P2] 문제\n> {auto}\n\n고쳤습니다"]:
            self.assertIsNone(finding(text, auto=False), text)
        self.assertIsNone(finding("[P1] x", author_association="NONE"))
        self.assertIsNone(finding("[P1] x", state="DISMISSED"))

    def test_an_example_mark_does_not_stop_a_merge(self):
        mark = "<!-- gate:review block -->"
        example = review(f"글 {mark} 글\n\n ```\n{mark}\n ```", sha(1), auto=False)
        for merge in (lambda: gate.run_merge("o/r", sha(1), ENFORCE, post=True), lambda: gate.sweep("o/r", ENFORCE, merge=True)):
            for reviews, merged in (([example], 1), ([example, review(mark, sha(1), auto=False)], 0)):
                fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
                fake.checks[sha(1)] = "success"
                fake.reviews[1] = reviews
                out(merge)
                self.assertEqual(len(fake.merged), merged)

    def test_github_error_details_left_out_of_stderr_are_kept(self):
        def failure(body, stderr="gh: Validation Failed (HTTP 422)"):
            done = subprocess.CompletedProcess([], 1, body if isinstance(body, bytes) else json.dumps(body).encode(), stderr.encode())
            with mock.patch.object(gate.subprocess, "run", return_value=done), self.assertRaises(gate.GateError) as caught:
                gate.run(["gh", "api", "x"])
            return str(caught.exception).removeprefix("gh 실패 (exit 1): gh: ")
        # 실제 응답의 모양이다(gh 2.89.0). stderr에는 앞의 한 줄만 나온다.
        self.assertEqual(failure({"message": "Validation Failed", "errors": [{"resource": "Search", "field": "q", "code": "missing"}]}),
                         "Validation Failed (HTTP 422) (Search q missing)")
        self.assertEqual(failure({"message": "Validation Failed", "errors": [{"code": "custom", "message": "첫째\n줄"}, "둘째"]}),
                         "Validation Failed (HTTP 422) (첫째 줄; 둘째)")
        self.assertEqual(failure({"errors": "Not allowed"}), "Validation Failed (HTTP 422) (Not allowed)")
        # gh가 이미 적은 이유는 되풀이하지 않는다.
        self.assertEqual(failure({"errors": [{"message": "규칙 위반"}]}, "gh: Validation Failed\n규칙 위반 (HTTP 422)"),
                         "Validation Failed 규칙 위반 (HTTP 422)")
        for body in (b"", b"<html>", {"message": "Not Found"}, ["x"], {"errors": None}, {"errors": [None, {}]}):
            self.assertEqual(failure(body), "Validation Failed (HTTP 422)", body)

    def test_a_long_refusal_keeps_its_reason(self):
        fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
        fake.merge_error = f"gh 실패 (exit 1): gh: {'rule ' * 300}핵심 이유 {'tail ' * 20}(HTTP 405)"
        out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        self.assertIn("핵심 이유", fake.comment(1))
        fake.merge_error = f"gh 실패 (exit 1): gh: {'rule ' * 20000}핵심 이유 (HTTP 405)"
        _, printed = out(gate.run_merge, "o/r", sha(1), ENFORCE, post=True)
        self.assertIn("핵심 이유", printed)
        self.assertLess(len(fake.comment(1)), 65536)

    def test_merge_refuses_untrusted_runs_and_bad_input(self):
        # pull_request로 돌면 워크플로 파일이 PR 쪽 사본이다. 거기서는 분류만 하고 merge 명령은 거절한다.
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        with mock.patch.object(gate, "UNTRUSTED_EVENT", True):
            out(gate.run_ci, "o/r", 1, "head1", ENFORCE, post=True)
            with self.assertRaises(gate.GateError):
                gate.run_merge("o/r", sha(1), ENFORCE, post=True)
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:auto"])
        for repo, head in (("o/r", "head1"), ("o/r", "A" * 40), ("o/r/../x", sha(1))):
            with self.assertRaises(gate.GateError):
                gate.run_merge(repo, head, ENFORCE, post=True)
        self.assertFalse(fake.did("GRAPHQL") or fake.did("PUT") or fake.did("GET", "/commits/"))

    def test_merge_command_reads_the_fetched_config_and_stops_without_it(self):
        fake = self.use(FakeGitHub([headed(1, ["README.md"])]))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "gate.py").write_bytes(GATE.read_bytes())
            with mock.patch.object(gate, "__file__", str(Path(tmp) / "gate.py")), \
                    mock.patch.dict(gate.os.environ, {"PR_GATE_REF": "53f0f61f0a1b2c3d"}):
                # 워크플로가 설정을 받지 못했다. 기본값(observe, 기본 경로 규칙)으로 분류하지 않고 멈춘다.
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    codes = [gate.main(["ci", "o/r", "1", "--head", sha(1), "--post"]),
                             gate.main(["merge", "o/r", "--head", sha(1), "--post"])]
                self.assertEqual(codes, [1, 1])
                self.assertIn("config.toml이 없어요", err.getvalue())
                self.assertFalse(fake.did("POST"))
                (Path(tmp) / "config.toml").write_text('version = 1\nmode = "enforce"\n[merge]\nmethod = "merge"\n',
                                                       encoding="utf-8")
                self.assertEqual(out(gate.main, ["merge", "o/r", "--head", sha(1), "--post"])[0], 0)
        self.assertEqual(fake.merged, [(1, sha(1), "merge")])
        self.assertIn("설정 .github/pr-risk-gate/config.toml@53f0f61 ·", fake.comment(1))

    def test_label_someone_already_removed_is_not_an_error(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])]))
        gate.set_labels("o/r", 1, "auto", ["gate:review"])  # 다른 실행이 방금 뗀 라벨
        self.assertEqual([item["name"] for item in fake.pulls[1]["labels"]], ["gate:auto"])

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
                                    raw_pr(4, ["README.md"], draft=True),
                                    raw_pr(5, ["README.md"], base={"sha": "base", "ref": "release",
                                                                   "repo": {"full_name": "o/r", "default_branch": "main"}}),
                                    raw_pr(6, ["README.md"])], checks={"head2": "failure"}))
        fake.reviews[6] = [{"user": {"login": "kim"}, "state": "CHANGES_REQUESTED"}]
        _, listing = out(gate.sweep, "o/r", CFG, merge=False)
        self.assertFalse(fake.did("PUT"))
        self.assertIn("머지 가능", listing)
        _, text = out(gate.sweep, "o/r", CFG, merge=True)
        self.assertEqual([call[1] for call in fake.did("PUT")], ["repos/o/r/pulls/1/merge"])
        self.assertIn("CI failed", text)
        self.assertIn("| #5 PR 5 | 🟢 auto | passed | 모든 파일이 허용 목록 안이고 크기 한도 안 | 기본 브랜치로 가는 PR이 아님 |", text)
        self.assertIn("변경 요청 있음 |", text)

    def lesson_prs(self, count, day=1):
        return [raw_pr(100 + n, ["README.md"], state="closed", merged_at=f"2026-11-{day + n:02d}T10:00:00Z",
                       body=f"## 다음에도 지킬 것\n- 교훈 {n} <!-- gate:lesson -->\n-  <!-- gate:lesson -->")
                for n in range(count)]

    def test_lessons_are_pending_until_review_md_says_they_were_looked_at(self):
        pulls = self.lesson_prs(3) + [raw_pr(200, ["README.md"], state="closed", body="- 머지 안 됨 <!-- gate:lesson -->")]
        self.assertEqual([row["text"] for row in gate.lessons_after(pulls, None)], ["교훈 0", "교훈 1", "교훈 2"])
        # 표식은 시각이고, 그 시각까지 머지된 PR을 검토한 것이다. 한국 시각 19시는 UTC 10시다.
        self.assertEqual([row["number"] for row in gate.lessons_after(pulls, learn.when("2026-11-02T19:00:00+09:00"))], [102])
        self.assertEqual([row["number"] for row in gate.lessons_after(pulls, learn.when("2026-11-02T18:59:59+09:00"))],
                         [101, 102])
        # 표식이 여럿이면 가장 늦은 것을 쓴다. 리뷰 라운드 동안 출력된 Z 표식도 읽는다.
        self.assertEqual(gate.lessons_through("# REVIEW\n<!-- gate:lessons-through 2026-11-02T19:00:00+09:00 -->\n"
                                              "<!-- gate:lessons-through 2026-11-05T01:02:03Z -->"),
                         learn.when("2026-11-05T01:02:03Z"))
        self.assertIsNone(gate.lessons_through("표식 없음 <!-- gate:lessons-through 어제 -->"))

    def test_lesson_marker_counts_only_a_past_time_with_a_zone(self):
        now = learn.when("2026-11-20T00:30:00+09:00")  # 한국 시각 0시 30분. UTC로는 아직 11월 19일이다

        def check(stamp):
            used, skipped = gate.lesson_marks(f"<!-- gate:lessons-through {stamp} -->", now)
            return used, [item["why"] for item in skipped]
        # 한국 시각 0–9시에 한국 시각으로 적은 표식도 쓴다. 읽을 때 UTC로 바꿔 비교한다.
        self.assertEqual(check("2026-11-20T00:10:00+09:00"), (learn.when("2026-11-19T15:10:00Z"), []))
        self.assertEqual(check("2026-11-19T15:10:00Z"), (learn.when("2026-11-19T15:10:00Z"), []))
        self.assertEqual(check("2026-11-20T00:30:00+09:00"), (now, []))  # 지금과 같은 초는 이미 온 때다
        # 날짜만 적은 표식은 쓰지 않는다. 그날 적은 뒤 머지된 PR까지 덮고, 어느 시간대의 하루인지도 알 수 없다.
        used, why = check("2026-11-20")
        self.assertIsNone(used)
        self.assertEqual(why, ["날짜만 적은 표식은 그날 적은 뒤 머지된 PR까지 덮게 돼요. upkeep이 출력한 시각 표식을 적어요"])
        # 시간대가 없거나 꼴이 틀린 것, 없는 날짜, 아직 오지 않은 때도 쓰지 않는다.
        for stamp, reason in (("2026-11-02T09:00:00", "시간대가 적힌 시각"), ("2026-11-02T9:00:00Z", "시간대가 적힌 시각"),
                              ("2026-11-02T09:00:00.5Z", "시간대가 적힌 시각"), ("2026-11-02T09:00:00+9:00", "시간대가 적힌 시각"),
                              ("어제", "시간대가 적힌 시각"), ("", "시간대가 적힌 시각"),
                              ("2026-02-30T00:00:00+09:00", "없는 날짜나 시각"),
                              ("2026-11-20T00:30:01+09:00", "아직 오지 않은 때예요(지금 2026-11-20T00:30:00+09:00)")):
            used, why = check(stamp)
            self.assertEqual((used, len(why)), (None, 1), stamp)
            self.assertIn(reason, why[0], stamp)
        # 예시로 적은 미래 표식(코드 블록 안이라도) 하나가 진짜 표식을 덮어 알림을 영영 끄지 않는다.
        example = ("<!-- gate:lessons-through 2026-11-02T19:00:00+09:00 -->\n```\n"
                   "<!-- gate:lessons-through 2099-01-01T00:00:00+09:00 -->\n```\n")
        self.assertEqual(gate.lessons_through(example, now), learn.when("2026-11-02T10:00:00Z"))
        # 설치하는 REVIEW.md 틀의 안내 주석은 표식으로 읽히지 않는다(쓰지 않은 표식으로 알리지도 않는다).
        self.assertEqual(gate.lesson_marks((KIT / "assets" / "REVIEW.md").read_text(encoding="utf-8")), (None, []))
        # 게이트 알림도 같은 표식을 쓴다. 미래 표식만 있으면 표식이 없는 것과 같고, 쓰지 않은 표식은 개수만 덧붙인다.
        fake = self.use(FakeGitHub(self.lesson_prs(5)))
        fake.review_md = "<!-- gate:lessons-through 2099-01-01T00:00:00+09:00 -->\n"
        note = gate.upkeep_note("o/r", CFG)
        self.assertIn("5줄", note)
        self.assertIn("REVIEW.md의 표식 1개는 쓰지 않았어요(이유는 upkeep 출력에 나와요).", note)
        self.assertNotIn("2099", note)
        # upkeep은 그 폴더의 REVIEW.md를 읽으니, 알림과 같은 답을 내도록 어디서 돌릴지 적는다.
        self.assertIn("최신 기본 브랜치를 받은 저장소 루트에서 모아 보기", note)

    def test_a_marker_is_read_within_one_line(self):
        # 닫지 않은 표식이 뒤의 올바른 표식을 삼키지 않는다. 닫는 -->가 없다고 알리고 뒤의 표식은 그대로 읽는다.
        now = learn.when("2026-12-01T00:00:00Z")
        unclosed = "<!-- gate:lessons-through 2026-11-02T19:00:00+09:00"
        used, skipped = gate.lesson_marks(f"{unclosed}\n<!-- gate:lessons-through 2026-11-03T19:00:00+09:00 -->\n", now)
        self.assertEqual((used, skipped), (learn.when("2026-11-03T10:00:00Z"),
                                           [{"mark": unclosed, "why": "닫는 `-->`가 없어요. 표식은 한 줄 안에서 닫아요"}]))
        # 여러 줄에 걸쳐 적은 표식도 그 줄에서 닫히지 않은 것이다.
        used, skipped = gate.lesson_marks("<!-- gate:lessons-through\n2026-11-03T19:00:00+09:00 -->", now)
        self.assertEqual((used, [item["why"] for item in skipped]), (None, ["닫는 `-->`가 없어요. 표식은 한 줄 안에서 닫아요"]))
        # 보정 표식도 한 줄 안에서만 읽는다. 닫지 않은 표식 뒤의 표식을 읽고, 줄을 넘긴 표식은 읽지 않는다.
        revision = {"branch": "main", "sha": "c" * 40, "at": "2026-11-01T00:00:00Z"}
        key = "o/r main " + "c" * 40
        review = (f"<!-- gate:calibrated {key} 2026-11-05T09:00:00+09:00\n"
                  f"<!-- gate:calibrated {key} 2026-11-06T09:00:00+09:00 -->\n"
                  f"<!-- gate:calibrated o/r main\n{'c' * 40} 2026-11-07T00:00:00Z -->\n")
        self.assertEqual(learn.calibration_start("o/r", revision, review, now), learn.when("2026-11-06T00:00:00Z"))

    def test_a_future_calibration_marker_does_not_move_the_calibration_start(self):
        # 예시로 적은 미래 표식 하나가 보정 기준을 그때로 옮기면 재보정 알림이 영영 꺼진다.
        fake = self.use(FakeGitHub([]))
        fake.config_changed = "2026-11-01T00:00:00Z"
        revision = {"branch": "main", "sha": fake.config_sha, "at": fake.config_changed}
        now = learn.when("2026-12-01T00:00:00Z")
        past = f"<!-- gate:calibrated o/r main {fake.config_sha} 2026-11-06T09:00:00+09:00 -->"
        future = f"<!-- gate:calibrated o/r main {fake.config_sha} 2099-01-01T00:00:00+09:00 -->"
        self.assertEqual(learn.calibration_start("o/r", revision, f"{past}\n{future}\n", now), learn.when("2026-11-06T00:00:00Z"))
        self.assertEqual(learn.calibration_start("o/r", revision, future, now), learn.when(fake.config_changed))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "REVIEW.md").write_text(future + "\n", encoding="utf-8")
            changed = learn.upkeep("o/r", Path(tmp), now=now)["config_changed"]
        self.assertEqual((changed["since"], changed["days"], changed["due"]), ("2026-11-01T09:00:00+09:00", 30, True))

    def test_upkeep_shows_korean_dates_where_they_differ_from_utc(self):
        # UTC 15시부터는 한국 날짜로 다음 날이다. 설정 변경일과 PR의 머지 날짜를 한국 날짜로 보인다.
        fake = self.use(FakeGitHub([raw_pr(101, ["README.md"], state="closed", merged_at="2026-11-21T16:30:00Z",
                                           body="- 교훈 <!-- gate:lesson -->")]))
        fake.config_changed = "2026-11-20T15:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            report = learn.upkeep("o/r", Path(tmp), now=learn.when("2026-11-25T00:00:00Z"))
        self.assertEqual((report["config_changed"]["date"], report["mark"]), ("2026-11-21", "2026-11-22T01:30:00+09:00"))
        text = learn.render_upkeep(report)
        self.assertIn("config.toml의 마지막 변경: 2026-11-21 (c0ffee1).", text)
        self.assertIn("- #101 PR 101 (머지 2026-11-22)\n  - 교훈", text)

    def test_review_state_calls_pending_only_later_markers_that_take_the_place_of_older_ones(self):
        fake = self.use(FakeGitHub([]))
        now = learn.when("2026-12-01T00:00:00Z")
        old, new = "a" * 40, "b" * 40
        lessons = "<!-- gate:lessons-through 2026-11-20T19:00:00+09:00 -->"
        remote = f"# REVIEW.md\n{lessons}\n<!-- gate:calibrated o/r main {old} 2026-11-21T09:00:00+09:00 -->\n"
        added = f"<!-- gate:calibrated o/r main {new} 2026-11-28T09:00:00+09:00 -->"

        def state(local, default=remote):
            fake.review_md = default
            return learn.review_state("o/r", local, now)
        # 설정을 바꾼 뒤 문서대로 새 설정 커밋의 보정 표식으로 옛 표식을 바꿔 적으면, 아직 머지하지 않은 더 늦은 표식이다.
        self.assertEqual(state(remote.replace(f"{old} 2026-11-21T09:00:00+09:00", f"{new} 2026-11-28T09:00:00+09:00")), "pending")
        self.assertEqual(state(remote + added + "\n"), "pending")
        # 표식을 지우기만 한 것은 더 늦은 표식이 아니다(쓰지 않는 표식을 지운 것도).
        self.assertEqual(state(remote, remote + "<!-- gate:lessons-through 2026-11-21 -->\n"), "differs")
        # 한 종류의 표식을 지우고 다른 종류의 더 늦은 표식을 더하면, 지운 종류는 뒤로 간 것이다.
        self.assertEqual(state(remote.replace(lessons + "\n", "") + added + "\n"), "differs")
        # 같은 종류에서 가장 늦은 표식을 지우고 더 이른 표식만 남겨도 뒤로 간 것이다.
        self.assertEqual(state(remote + added + "\n", remote + "<!-- gate:lessons-through 2026-11-25T19:00:00+09:00 -->\n"),
                         "differs")
        # 아직 오지 않은 때의 보정 표식은 더 늦은 표식이 아니다.
        self.assertEqual(state(remote + f"<!-- gate:calibrated o/r main {new} 2099-01-01T00:00:00+09:00 -->\n"), "differs")
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_comment_reminds_once_enough_lessons_wait_outside_review_md(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"])] + self.lesson_prs(5)))
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertIn("머지된 PR 5건에 적힌 '다음에도 지킬 것' 5줄이 아직 REVIEW.md로 옮겨지지 않았어요", fake.comment(1))
        self.assertIn("python .github/pr-risk-gate/learn.py upkeep --repo o/r --git .", fake.comment(1))
        # 교훈의 글은 코멘트에 옮기지 않고 개수만 적는다. PR 본문은 자료라 게이트 코멘트로 퍼뜨리지 않는다.
        for n in range(5):
            self.assertNotIn(f"교훈 {n}", fake.comment(1))
        # 날짜만 적은 표식은 쓰지 않는다. 알림에는 쓰지 않은 표식의 수만 덧붙이고 이유는 upkeep에서 보게 한다.
        fake.review_md = "# REVIEW.md\n<!-- gate:lessons-through 2026-11-02 -->\n"
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertIn("5줄이 아직 REVIEW.md로 옮겨지지 않았어요. REVIEW.md의 표식 1개는 쓰지 않았어요(이유는 upkeep 출력에 나와요).",
                      fake.comment(1))
        self.assertNotIn("2026-11-02 -->", fake.comment(1))
        # REVIEW.md의 표식이 앞의 둘을 검토했다고 하면 셋만 남아 기준(5줄)에 못 미친다.
        fake.review_md = "# REVIEW.md\n<!-- gate:lessons-through 2026-11-02T19:00:00+09:00 -->\n"
        out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertNotIn("REVIEW.md로 옮겨지지", fake.comment(1))
        self.assertIsNone(gate.upkeep_note("o/r", CFG))
        self.assertIn("3줄", gate.upkeep_note("o/r", gate.Config({"upkeep": {"lessons": 3}})))
        # 0이면 끈다. 그때는 읽으러 가지도 않는다.
        fake.review_md, fake.calls = None, []
        self.assertIsNone(gate.upkeep_note("o/r", gate.Config({"upkeep": {"lessons": 0}})))
        self.assertEqual(fake.calls, [])
        # 알림은 분류를 막지 않는다. REVIEW.md를 읽다가 404가 아닌 오류가 나면 "하나도 안 옮김"으로 치지 않고 건너뛴다.
        fake.review_md = gate.GateError("gh 실패 (exit 1): gh: API rate limit exceeded (HTTP 403)")
        self.assertIsNone(gate.upkeep_note("o/r", CFG))
        result, _ = out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertEqual(result["tier"], "auto")
        # 응답 모양이 뜻밖이어도(빈 응답 등) 알림만 빠지고 코멘트는 고쳐 쓴다.
        fake.review_md = None
        with mock.patch.object(gate, "recently_closed", return_value=None):
            self.assertIsNone(gate.upkeep_note("o/r", CFG))
            fake.comments[0]["body"] = gate.MARKER + "\n낡은 코멘트"
            result, _ = out(gate.run_ci, "o/r", 1, "head1", CFG, post=True)
        self.assertEqual(result["tier"], "auto")
        self.assertEqual(len(fake.comments), 1)
        self.assertNotIn("낡은 코멘트", fake.comment(1))
        # 열린 PR 정리(sweep)의 끝에도 같은 말이 나온다.
        fake.review_md = None
        self.assertIn("5줄이 아직 REVIEW.md로", out(gate.sweep, "o/r", CFG, merge=False)[1])

    def test_upkeep_lists_waiting_lessons_and_says_when_to_backtest_again(self):
        fake = self.use(FakeGitHub(self.lesson_prs(3, day=20)))
        fake.config_changed = "2026-11-21T00:00:00Z"
        changed = learn.when(fake.config_changed)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "REVIEW.md").write_text("# REVIEW.md\n<!-- gate:lessons-through 2026-11-20T19:00:00+09:00 -->\n",
                                            encoding="utf-8")
            report = learn.upkeep("o/r", root, now=changed + learn.timedelta(days=3))
            # 표식과 사람에게 보이는 시각은 한국 시각(+09:00)이다. #102는 UTC 11-22 10:00에 머지됐다.
            self.assertEqual(([row["number"] for row in report["lessons"]], report["mark"]),
                             ([101, 102], "2026-11-22T19:00:00+09:00"))
            self.assertEqual(report["config_changed"], {"applied": True, "date": "2026-11-21", "commit": "c0ffee1",
                                                        "sha": fake.config_sha, "branch": "main",
                                                        "since": "2026-11-21T09:00:00+09:00",
                                                        "until": "2026-11-24T08:59:59+09:00",
                                                        "days": 3, "merged_since": 2, "due": False})
            text = learn.render_upkeep(report)
            self.assertIn("REVIEW.md의 표식: 2026-11-20T19:00:00+09:00까지 검토함.", text)
            self.assertIn("조회 범위: 2026-11-24T08:59:59+09:00까지 머지된 PR.", text)
            self.assertIn("- #101 PR 101 (머지 2026-11-21)\n  - 교훈 1", text)
            self.assertIn("<!-- gate:lessons-through 2026-11-22T19:00:00+09:00 -->", text)
            self.assertIn("config.toml의 마지막 변경: 2026-11-21 (c0ffee1). 보정 기준: 2026-11-21T09:00:00+09:00 (3일 전).", text)
            self.assertIn("아직 일러요", text)
            # 그 표식을 REVIEW.md에 적으면 남은 줄이 없다. 2주가 지나면 백테스트를 다시 보라고 한다.
            (root / "REVIEW.md").write_text(f"# REVIEW.md\n<!-- gate:lessons-through {report['mark']} -->\n", encoding="utf-8")
            later = learn.upkeep("o/r", root, now=changed + learn.timedelta(days=15))
            self.assertEqual((later["lessons"], later["config_changed"]["due"]), ([], True))
            text = learn.render_upkeep(later)
            self.assertIn("그 뒤에 남은 줄이 없어요.", text)
            self.assertIn("python .github/pr-risk-gate/learn.py audit --repo o/r --calibrate --git .", text)
            # 명령으로도 돈다. 게이트가 아직 기본 브랜치에 없으면 보정 절은 그렇게 말한다.
            fake.config_changed = None
            code, printed = out(learn.main, ["upkeep", "--repo", "o/r", "--git", str(root)])
            self.assertEqual(code, 0)
            self.assertIn("기본 브랜치에서 config.toml의 커밋을 찾지 못했어요", printed)
            # --repo를 생략하면 origin에서 읽는다. origin이 GitHub이 아니면 --repo를 달라고 한다.
            repo = Repo(root / "clone")
            repo.git("remote", "add", "origin", "git@github.com:o/r.git")
            self.assertEqual(learn.origin_repo(repo.root), "o/r")
            repo.git("remote", "set-url", "origin", "https://github.com/o/r.name/")
            self.assertEqual(learn.origin_repo(repo.root), "o/r.name")
            repo.git("remote", "set-url", "origin", "https://example.com/o/r.git")
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code, _ = out(learn.main, ["upkeep", "--git", str(repo.root)])
            self.assertEqual(code, 1)
            self.assertIn("--repo OWNER/REPO를 주세요", errors.getvalue())
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_upkeep_reads_every_page_before_proposing_a_lesson_marker(self):
        pulls = [raw_pr(n, ["README.md"], state="closed", merged_at="2026-11-21T10:00:00Z",
                        body=f"- lesson {n} <!-- gate:lesson -->") for n in range(1, 102)]
        pulls += [raw_pr(102, ["README.md"], state="closed", body="- unmerged <!-- gate:lesson -->"),
                  raw_pr(103, ["README.md"], state="closed", merged_at="2026-12-01T00:00:00Z",
                         body="- later <!-- gate:lesson -->")]
        fake = self.use(FakeGitHub(pulls))
        now = learn.when("2026-12-01T00:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = learn.upkeep("o/r", root, now=now)
            self.assertEqual([row["number"] for row in report["lessons"]], list(range(1, 102)))
            self.assertEqual(report["mark"], "2026-11-21T19:00:00+09:00")
            self.assertTrue(fake.did("GET", "state=all&sort=created&direction=asc&per_page=100&page=2"))
            (root / "REVIEW.md").write_text(f"<!-- gate:lessons-through {report['mark']} -->", encoding="utf-8")
            self.assertEqual([row["number"] for row in learn.upkeep("o/r", root, now=now + learn.timedelta(seconds=1))["lessons"]], [103])
            def fail_page():
                raise gate.GateError("page 2 unavailable")
            fake.before.append(("state=all&sort=created&direction=asc&per_page=100&page=2", fail_page))
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                code, printed = out(learn.main, ["upkeep", "--repo", "o/r", "--git", str(root)])
            self.assertEqual(code, 1)
            self.assertNotIn("gate:lessons-through", printed)
            self.assertIn("page 2 unavailable", errors.getvalue())
            self.assertEqual((root / "REVIEW.md").read_text(encoding="utf-8"), f"<!-- gate:lessons-through {report['mark']} -->")
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_upkeep_names_skipped_marks_and_tells_an_unmerged_later_marker_from_another_checkout(self):
        fake = self.use(FakeGitHub(self.lesson_prs(3, day=20)))
        now = learn.when("2026-11-25T00:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = "<!-- gate:lessons-through 2026-11-21T9:00:00Z -->"
            text = f"# REVIEW.md\n<!-- gate:lessons-through 2026-11-20T19:00:00+09:00 -->\n{bad}\n"
            (root / "REVIEW.md").write_text(text, encoding="utf-8")
            fake.review_md = text
            report = learn.upkeep("o/r", root, now=now)
            # 꼴이 틀린 표식은 쓰지 않고 이름을 대서 알린다. 쓰면 #101(UTC 11-21 10:00)까지 검토한 것으로 친다.
            self.assertEqual((report["through"], [row["number"] for row in report["lessons"]]),
                             ("2026-11-20T19:00:00+09:00", [101, 102]))
            self.assertEqual([item["mark"] for item in report["skipped_marks"]], [bad])
            self.assertIsNone(report["review_state"])
            rendered = learn.render_upkeep(report)
            self.assertIn(f"쓰지 않은 표식: `{bad}` (시간대가 적힌 시각", rendered)
            self.assertNotIn("기본 브랜치의 것과 달라요", rendered)
            # 머지 전에 표식만 더 늦게 고쳐 적었으면 체크아웃 경고 대신 아직 머지하지 않은 표식이라고 알린다.
            later = text.replace("2026-11-20T19:00:00+09:00", "2026-11-21T19:00:00+09:00")
            (root / "REVIEW.md").write_text(later + f"<!-- gate:calibrated o/r main {'c' * 40} 2026-11-22T09:00:00+09:00 -->\n",
                                            encoding="utf-8")
            report = learn.upkeep("o/r", root, now=now)
            self.assertEqual(report["review_state"], "pending")
            rendered = learn.render_upkeep(report)
            self.assertIn("아직 머지하지 않은 표식이에요. 머지되기 전까지 게이트 알림은 기본 브랜치의 표식을 써요.", rendered)
            self.assertNotIn("기본 브랜치의 것과 달라요", rendered)
            # 그 밖의 차이는 체크아웃 경고다: 기본 브랜치보다 이른 표식, 표식 밖의 글, 쓰지 않는 표식, 기본 브랜치에 없는 REVIEW.md.
            for local in (text.replace("2026-11-20T19:00:00+09:00", "2026-11-19T19:00:00+09:00"),
                          later + "- 새 규칙\n", text + "<!-- gate:lessons-through 2026-11-22 -->\n"):
                (root / "REVIEW.md").write_text(local, encoding="utf-8")
                report = learn.upkeep("o/r", root, now=now)
                self.assertEqual(report["review_state"], "differs", local)
                self.assertIn("이 폴더의 REVIEW.md가 기본 브랜치의 것과 달라요", learn.render_upkeep(report))
            fake.review_md = None
            (root / "REVIEW.md").write_text(later, encoding="utf-8")
            self.assertEqual(learn.upkeep("o/r", root, now=now)["review_state"], "differs")
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_upkeep_and_calibration_check_that_the_folder_is_the_latest_default_commit(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"], state="closed", merged_at="2026-11-22T00:00:00Z")]))
        fake.config_changed = "2026-11-21T00:00:00Z"
        now = learn.when("2026-12-11T00:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "r")
            head = repo.git("rev-parse", "HEAD").strip()
            fake.default_head = head
            self.assertIsNone(learn.upkeep("o/r", repo.root, now=now)["checkout"])
            report, _ = learn.calibrate("o/r", repo.root, 7, now=now)
            self.assertTrue(report["calibration"]["mark"].startswith("<!-- gate:calibrated o/r main "))
            self.assertTrue(fake.did("GET", "repos/o/r/commits/main"))  # fetch 없이 API로 본다
            # 기본 브랜치가 그 뒤로 나아갔다(오래된 체크아웃이나 기능 브랜치). HEAD가 최신 커밋과 다르면 알린다.
            fake.default_head = "e" * 40
            report = learn.upkeep("o/r", repo.root, now=now)
            self.assertEqual(report["checkout"], {"head": head, "latest": "e" * 40, "script_inside": False})
            text = learn.render_upkeep(report)
            self.assertTrue(text.startswith(f"이 폴더(--git)의 HEAD({head[:7]})가 기본 브랜치의 최신 커밋(eeeeeee)과 달라요."))
            self.assertNotIn("PR이 고친 스크립트", text)
            # 보정은 완료 표식을 내지 않는다. 범위의 시작과 분류 코드가 기본 브랜치의 것이라고 할 수 없다.
            report, cfg = learn.calibrate("o/r", repo.root, 7, now=now)
            self.assertIsNone(report["calibration"]["mark"])
            text = learn.render_audit(report, cfg)
            self.assertIn("그래서 보정 완료 표식을 내지 않았어요", text)
            self.assertNotIn("gate:calibrated", text)
            # 실행 중인 스크립트가 그 체크아웃 안의 파일이면 PR이 고친 스크립트일 수 있다고까지 알린다.
            with mock.patch.object(learn, "__file__", str(repo.root / ".github" / "pr-risk-gate" / "learn.py")):
                report = learn.upkeep("o/r", repo.root, now=now)
            self.assertTrue(report["checkout"]["script_inside"])
            self.assertIn("PR이 고친 스크립트를 실행하고 있을 수 있어요", learn.render_upkeep(report))
            # Git 체크아웃이 아니면 확인하지 못했다고 하고, 보정 표식도 내지 않는다.
            plain = Path(tmp) / "plain"
            plain.mkdir()
            report = learn.upkeep("o/r", plain, now=now)
            self.assertEqual(report["checkout"]["head"], "")
            self.assertIn("Git 체크아웃이 아니어서", learn.render_upkeep(report))
            self.assertIsNone(learn.calibrate("o/r", plain, 7, now=now)[0]["calibration"]["mark"])
            # API에서 최신 커밋을 읽지 못해(빈 값) HEAD도 빈 값이면, 둘이 같아도 확인한 것이 아니다.
            fake.default_head = None
            self.assertEqual(learn.upkeep("o/r", plain, now=now)["checkout"], {"head": "", "latest": "", "script_inside": False})
            self.assertIsNone(learn.calibrate("o/r", plain, 7, now=now)[0]["calibration"]["mark"])
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_upkeep_stops_on_a_page_it_cannot_trust(self):
        pulls = [raw_pr(n, ["README.md"], state="closed", merged_at="2026-11-21T10:00:00Z",
                        body=f"- lesson {n} <!-- gate:lesson -->") for n in range(1, 151)]
        fake = self.use(FakeGitHub(pulls))
        until = learn.when("2026-12-01T00:00:00Z")
        self.assertEqual(len(learn.scan_merged("o/r", until)), 150)
        # 같은 PR이 두 페이지에 나오면 목록이 밀린 것이다. 부분 결과로 완료 표식을 내지 않고 멈춘다.
        real = fake.gh
        with mock.patch.object(gate, "gh", lambda endpoint, **kwargs: real(endpoint.replace("&page=2", "&page=1"), **kwargs)):
            with self.assertRaisesRegex(gate.GateError, "PR 페이지가 겹쳤어요"):
                learn.scan_merged("o/r", until)
        # 목록이 아닌 응답(오류 본문 등)도 끝까지 읽은 것으로 치지 않는다. 명령은 실패로 끝나고 표식 줄을 내지 않는다.
        with mock.patch.object(gate, "gh", return_value={"message": "Server Error"}):
            with self.assertRaisesRegex(gate.GateError, "끝까지 읽지 못했어요"):
                learn.scan_merged("o/r", until)
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()) as errors:
                code, printed = out(learn.main, ["upkeep", "--repo", "o/r", "--git", tmp])
        self.assertEqual(code, 1)
        self.assertNotIn("gate:lessons-through", printed)
        self.assertIn("완료 표식을 갱신하지 마세요", errors.getvalue())

    def test_calibration_uses_the_same_exact_default_branch_window_and_records_a_completed_cycle(self):
        changed = "2026-11-21T12:30:00Z"
        after = "2026-11-21T12:30:01Z"
        pulls = [raw_pr(1, ["README.md"], state="closed", merged_at=changed),
                 raw_pr(2, ["README.md"], state="closed", merged_at=after)]
        pulls += [raw_pr(n, ["README.md"], state="closed", merged_at=after,
                         base={"sha": "base", "ref": "feature", "repo": {"full_name": "o/r"}}) for n in range(3, 23)]
        fake = self.use(FakeGitHub(pulls))
        fake.config_changed = changed
        fake.config_text = 'version = 1\n[paths]\nsafe = []\n'
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "r")  # 기본 브랜치의 최신 커밋을 받은 체크아웃
            root = repo.root
            fake.default_head = repo.git("rev-parse", "HEAD").strip()
            now = learn.when(changed) + learn.timedelta(days=8, hours=12)
            status = learn.upkeep("o/r", root, now=now)["config_changed"]
            self.assertEqual((status["merged_since"], status["due"]), (1, False))
            later = now + learn.timedelta(days=6)
            with mock.patch.object(learn, "datetime", wraps=learn.datetime) as clock:
                clock.now.return_value = later
                code, output = out(learn.main, ["audit", "--repo", "o/r", "--git", str(root), "--calibrate", "--json"])
            self.assertEqual(code, 0, output)
            report = json.loads(output)
            cycle = report["calibration"]
            self.assertEqual([row["number"] for row in report["rows"]], [2])
            self.assertEqual(report["rows"][0]["tier"], "review")  # 원격 설정으로 분류
            self.assertEqual((cycle["since"], cycle["until"], cycle["config_sha"]),
                             ("2026-11-21T21:30:00+09:00", gate.kst(learn.snapshot_end(later)), fake.config_sha))
            self.assertEqual(cycle["mark"], f"<!-- gate:calibrated o/r main {fake.config_sha} {cycle['until']} -->")
            self.assertFalse(fake.did("GET", "pulls/3/files"))
            self.assertFalse((root / "REVIEW.md").exists())  # 자동 기록하지 않음
            (root / "REVIEW.md").write_text(cycle["mark"], encoding="utf-8")
            again = learn.upkeep("o/r", root, now=later + learn.timedelta(days=1))["config_changed"]
            self.assertEqual((again["since"], again["merged_since"], again["due"]), (cycle["until"], 0, False))
            fake.pulls[23] = raw_pr(23, ["README.md"], state="closed", merged_at=learn.utc_stamp(later))
            new, _ = learn.calibrate("o/r", root, 7, now=later + learn.timedelta(days=2))
            self.assertEqual([row["number"] for row in new["rows"]], [23])
            fake.config_sha = "f" * 40  # 설정 변경 뒤에는 이전 표식을 재사용하지 않음
            fake.config_changed = learn.utc_stamp(later)
            reset = learn.upkeep("o/r", root, now=later + learn.timedelta(days=3))["config_changed"]
            self.assertEqual((reset["since"], reset["merged_since"], reset["due"]), (gate.kst(later), 0, False))
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

    def test_calibration_starts_when_the_config_commit_reached_the_default_branch(self):
        # 병합 커밋 방식으로 머지하면 경로로 찾은 커밋은 기능 브랜치의 것이라 committer 날짜가 머지보다 이르다.
        written, landed = "2026-11-20T09:00:00Z", "2026-11-24T09:00:00Z"
        config_pr = raw_pr(2, [".github/pr-risk-gate/config.toml"], state="closed", merged_at=landed,
                           head={"sha": "c0ffee1" + "0" * 33, "repo": {"full_name": "o/r"}})
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"], state="closed", merged_at="2026-11-22T00:00:00Z"),
                                    config_pr,
                                    raw_pr(3, ["README.md"], state="closed", merged_at="2026-11-25T00:00:00Z")]))
        fake.config_changed = written
        now = learn.when("2026-12-01T00:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            status = learn.upkeep("o/r", Path(tmp), now=now)["config_changed"]
            # 그 사이(#1)에 머지된 PR은 이전 설정으로 등급을 받았으니 보정 범위에 넣지 않는다.
            self.assertEqual((status["date"], status["since"], status["merged_since"], status["days"]),
                             ("2026-11-24", gate.kst(learn.when(landed)), 1, 6))
            # 커밋을 들여온 PR이 기본 브랜치로 머지된 것이 아니면 그 시각을 쓰지 않고 committer 날짜로 돌아간다.
            config_pr["base"] = {"sha": "base", "ref": "feature", "repo": {"full_name": "o/r"}}
            status = learn.upkeep("o/r", Path(tmp), now=now)["config_changed"]
            self.assertEqual((status["since"], status["merged_since"]), (gate.kst(learn.when(written)), 2))
            # 설정 커밋이 PR의 마지막 커밋이 아니어도 그 PR을 찾는다. 기본 브랜치에 들어온 커밋이면 실제 API는 그 커밋을
            # 들여온 머지된 PR만 돌려주고, 같은 커밋을 담은 열린 PR은 돌려주지 않는다.
            config_pr["base"] = {"sha": "base", "ref": "main", "repo": {"full_name": "o/r"}}
            config_pr["head"] = {"sha": "ab" * 20, "repo": {"full_name": "o/r"}}
            config_pr["_commits"] = [{"sha": fake.config_sha}, {"sha": "ab" * 20}]
            fake.pulls[4] = raw_pr(4, ["README.md"], _commits=[{"sha": fake.config_sha}])
            self.assertEqual([item["number"] for item in gate.gh(f"repos/o/r/commits/{fake.config_sha}/pulls?per_page=100")], [2])
            self.assertEqual(learn.upkeep("o/r", Path(tmp), now=now)["config_changed"]["since"], gate.kst(learn.when(landed)))
            # 기본 브랜치에 없는 커밋이면 그 커밋과 연결된 머지된 PR과 열린 PR을 돌려준다.
            config_pr["base"] = {"sha": "base", "ref": "feature", "repo": {"full_name": "o/r"}}
            self.assertEqual(sorted(item["number"] for item in gate.gh(f"repos/o/r/commits/{fake.config_sha}/pulls")), [2, 4])
        self.assertTrue(fake.did("GET", f"commits/{fake.config_sha}/pulls"))

    def test_calibration_does_not_propose_a_marker_for_incomplete_or_changed_evidence(self):
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"], state="closed",
                                          merged_at="2026-11-22T00:00:00Z", changed_files=2)]))
        fake.config_changed = "2026-11-21T00:00:00Z"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = learn.when("2026-12-11T00:00:00Z")
            with self.assertRaisesRegex(gate.GateError, "파일 목록이 불완전"):
                learn.calibrate("o/r", root, 7, now=now)
            fake.pulls[1]["changed_files"] = 1
            fake.before.append(("/pulls/1/files", lambda: setattr(fake, "config_sha", "f" * 40)))
            with self.assertRaisesRegex(gate.GateError, "설정이 바뀌었어요"):
                learn.calibrate("o/r", root, 7, now=now)
            with contextlib.redirect_stderr(io.StringIO()):
                code, output = out(learn.main, ["audit", "--repo", "o/r", "--calibrate", "--max", "1"])
            self.assertEqual((code, output), (1, ""))
            self.assertFalse((root / "REVIEW.md").exists())

    def test_calibration_stops_when_the_chosen_config_commit_is_not_what_the_default_branch_runs(self):
        # 경로 이력의 첫 커밋은 날짜순이라, 병합에서 고르지 않은 쪽의 커밋이 나올 수 있다. 그 내용으로 보정한 결과에
        # 지금 설정의 완료 표식을 달면 안 된다.
        fake = self.use(FakeGitHub([raw_pr(1, ["README.md"], state="closed", merged_at="2026-11-22T00:00:00Z")]))
        fake.config_changed = "2026-11-21T00:00:00Z"
        fake.config_by_ref["main"] = 'version = 1\n[paths]\nsafe = []\n'
        now = learn.when("2026-12-11T00:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "r")
            root = repo.root
            fake.default_head = repo.git("rev-parse", "HEAD").strip()
            # upkeep도 같은 함수로 같은 확인을 한다. 그 커밋으로 마지막 변경일과 주기를 셈하지 않고, 보정도 멈춘다고 알린다.
            changed = learn.upkeep("o/r", root, now=now)["config_changed"]
            self.assertFalse({"date", "since", "days", "merged_since", "due"} & changed.keys())
            self.assertEqual((changed["applied"], changed["commit"], changed["branch"]), (False, "c0ffee1", "main"))
            text = learn.render_upkeep(learn.upkeep("o/r", root, now=now))
            self.assertIn("고른 설정 커밋(c0ffee1)의 config.toml이 기본 브랜치(main)의 지금 설정과 달라요.", text)
            self.assertIn("이대로는 audit --calibrate도 멈춰요.", text)
            self.assertNotIn("config.toml의 마지막 변경", text)
            with self.assertRaisesRegex(gate.GateError, "지금 설정과 달라요"):
                learn.calibrate("o/r", root, 7, now=now)
            with contextlib.redirect_stderr(io.StringIO()):
                code, output = out(learn.main, ["audit", "--repo", "o/r", "--git", str(root), "--calibrate"])
            self.assertEqual((code, output), (1, ""))
            self.assertTrue(fake.did("GET", "contents/.github/pr-risk-gate/config.toml?ref=main"))
            # 내용이 같으면(줄 끝만 달라도) 보정한다. 보정 기준은 이 폴더의 REVIEW.md에서 오니, 기본 브랜치의 것과 다르면 표식 앞에서 알린다.
            fake.config_by_ref["main"] = fake.config_text.replace("\n", "\r\n")
            self.assertTrue(learn.upkeep("o/r", root, now=now)["config_changed"]["applied"])
            (root / "REVIEW.md").write_text("# 아직 머지하지 않은 REVIEW.md\n", encoding="utf-8")
            report, cfg = learn.calibrate("o/r", root, 7, now=now)
            self.assertEqual(report["calibration"]["review_state"], "differs")
            text = learn.render_audit(report, cfg)
            self.assertLess(text.index("이 폴더의 REVIEW.md가 기본 브랜치의 것과 달라요"), text.index(report["calibration"]["mark"]))
            fake.review_md = "# 아직 머지하지 않은 REVIEW.md\n"
            report, cfg = learn.calibrate("o/r", root, 7, now=now)
            self.assertNotIn("기본 브랜치의 것과 달라요", learn.render_audit(report, cfg))
        self.assertFalse(fake.did("POST") or fake.did("PATCH") or fake.did("PUT"))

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
        # 템플릿의 안내 주석에도 "후속"과 예시 번호가 있다. 칸을 비워 두면 아무 PR도 가리키지 않는다.
        template = (KIT / "assets" / "pull_request_template.md").read_text(encoding="utf-8")
        self.assertIn("#12", template)
        self.assertEqual(learn.named_numbers("Fix the parser", template), set())
        self.assertEqual(learn.named_numbers("Fix", "`<!--`\nFollow-up to the review of PR #7.\n" + template), {7})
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
            # learn.py도 옆에 깐다. 템플릿과 코멘트가 안내하는 명령이 그 저장소에서 바로 돌아야 한다.
            self.assertEqual((repo.root / ".github/pr-risk-gate/learn.py").read_bytes().replace(b"\r\n", b"\n"),
                             (KIT / "scripts" / "learn.py").read_bytes().replace(b"\r\n", b"\n"))
            listed = subprocess.run([sys.executable, str(repo.root / ".github/pr-risk-gate/learn.py"), "--help"],
                                    capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertIn("upkeep", listed.stdout)
            settings = json.loads((repo.root / ".claude/settings.local.json").read_text(encoding="utf-8"))
            command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertIn("pr-risk-gate/gate.py", command)
            self.assertEqual(settings["hooks"]["PreToolUse"][0]["matcher"], "Bash|PowerShell")

            config.write_text(config.read_text(encoding="utf-8").replace("auto_max_lines = 300", "auto_max_lines = 50"), encoding="utf-8")
            again = self.run_install(repo.root, "--apply")
            self.assertNotIn("WRITE", again.stdout)
            self.assertIn("auto_max_lines = 50", config.read_text(encoding="utf-8"))
            self.assertEqual(len(json.loads((repo.root / ".claude/settings.local.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]), 1)

            # 원격이 없어 공개 범위를 모르면 어디서나 도는 pull_request로 깔린다. 그 상태로도 자동 머지를 켤 수 있다.
            # 머지는 기본 브랜치의 파일로 도는 병합 워크플로가 하고, 분류 워크플로의 권한은 그대로 읽기다.
            self.assertIn(EVENT_LINE.format("pull_request"), workflow.read_text(encoding="utf-8"))
            repo.write(".github/workflows/ci.yml", "name: CI\non: [push, pull_request]\njobs: {}\n")
            repo.write(".github/workflows/nightly.yml", "name: Nightly\non:\n  schedule:\n    - cron: '0 0 * * *'\njobs: {}\n")
            merge = repo.root / ".github/workflows/pr-risk-gate-merge.yml"
            self.assertIn("WRITE  .github/workflows/pr-risk-gate-merge.yml", self.run_install(repo.root, "--enforce", "on").stdout)
            self.assertFalse(merge.exists())
            enforce = self.run_install(repo.root, "--enforce", "on", "--apply")
            self.assertEqual(enforce.returncode, 0, enforce.stderr)
            self.assertEqual(gate.load_config(config).mode, "enforce")
            self.assertIn('    workflows: ["CI", "PR Risk Gate"]\n', merge.read_text(encoding="utf-8"))  # 예약 실행만 하는 것은 빼고
            self.assertIn("  contents: read\n", workflow.read_text(encoding="utf-8"))
            self.assertNotIn("contents: write", workflow.read_text(encoding="utf-8"))
            # 분류 워크플로는 머지하지 않으니, enforce여도 이벤트를 바꿀 수 있다.
            self.assertIn("pull_request → pull_request_target",
                          self.run_install(repo.root, "--event", "pull_request_target", "--apply").stdout)
            self.assertIn("pull_request_target → pull_request", self.run_install(repo.root, "--event", "pull_request", "--apply").stdout)
            rerun = self.run_install(repo.root, "--apply").stdout
            self.assertIn("KEEP   .github/workflows/pr-risk-gate.yml", rerun)
            self.assertIn("KEEP   .github/workflows/pr-risk-gate-merge.yml", rerun)
            # CI 워크플로가 늘면 깨울 목록도 다시 만든다.
            repo.write(".github/workflows/lint.yaml", "name: 'Lint'  # 빠른 검사\non:\n  pull_request:\njobs: {}\n")
            self.assertIn("DIFFER .github/workflows/pr-risk-gate-merge.yml", self.run_install(repo.root, "--apply").stdout)
            self.assertIn("UPDATE .github/workflows/pr-risk-gate-merge.yml", self.run_install(repo.root, "--apply", "--update").stdout)
            self.assertIn('    workflows: ["CI", "Lint", "PR Risk Gate"]\n', merge.read_text(encoding="utf-8"))
            off = self.run_install(repo.root, "--enforce", "off", "--apply")
            self.assertIn("DELETE .github/workflows/pr-risk-gate-merge.yml", off.stdout)
            self.assertFalse(merge.exists())
            self.assertEqual(gate.load_config(config).mode, "observe")

    def test_update_adds_the_merge_workflow_to_a_repo_already_in_enforce(self):
        # 1.6까지의 enforce는 병합 워크플로 없이 GitHub의 auto-merge를 켰다. 그대로 올리면 코멘트는 머지한다는데 아무것도 머지되지 않는다.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            self.assertEqual(self.run_install(repo.root, "--apply", "--hook", "off").returncode, 0)
            config = repo.root / ".github/pr-risk-gate/config.toml"
            config.write_text(config.read_text(encoding="utf-8").replace('mode = "observe"', 'mode = "enforce"'), encoding="utf-8")
            merge = repo.root / ".github/workflows/pr-risk-gate-merge.yml"
            self.assertIn("MISSING .github/workflows/pr-risk-gate-merge.yml",
                          self.run_install(repo.root, "--apply", "--hook", "off").stdout)
            self.assertFalse(merge.exists())
            self.assertIn("WRITE  .github/workflows/pr-risk-gate-merge.yml",
                          self.run_install(repo.root, "--apply", "--update", "--hook", "off").stdout)
            self.assertIn('    workflows: ["PR Risk Gate"]\n', merge.read_text(encoding="utf-8"))
            # observe인 저장소에는 --update가 병합 워크플로를 더하지 않는다.
            config.write_text(config.read_text(encoding="utf-8").replace('mode = "enforce"', 'mode = "observe"'), encoding="utf-8")
            merge.unlink()
            self.assertNotIn("pr-risk-gate-merge", self.run_install(repo.root, "--apply", "--update", "--hook", "off").stdout)
            self.assertFalse(merge.exists())

    def test_enforce_points_out_a_merge_method_that_differs_from_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            for name in ("a", "b"):  # 평소 병합 커밋으로 머지하는 저장소
                repo.git("checkout", "-q", "-b", name)
                repo.write(f"docs/{name}.md", name)
                repo.commit(name)
                repo.git("checkout", "-q", "main")
                repo.git("merge", "-q", "--no-ff", "-m", f"Merge {name}", name)
            self.assertEqual(self.run_install(repo.root, "--apply", "--hook", "off").returncode, 0)
            self.assertIn('merge.method는 "squash"', self.run_install(repo.root, "--enforce", "on").stdout)
            config = repo.root / ".github/pr-risk-gate/config.toml"
            config.write_text(config.read_text(encoding="utf-8").replace('method = "squash"', 'method = "merge"'), encoding="utf-8")
            self.assertNotIn("merge.method", self.run_install(repo.root, "--enforce", "on").stdout)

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

    def test_learn_is_installed_only_with_a_matching_gate(self):
        # 예전 판이 깔린 저장소에 --update 없이 설치하면 gate.py는 그대로 남는다. 그 옆에 새 learn.py만 깔면
        # learn.py upkeep이 예전 gate.py에 없는 함수(lessons_through)를 부르다 AttributeError로 멈춘다.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            repo.write(".github/pr-risk-gate/gate.py", 'VERSION = "1.7.0"\n')
            learn_py = repo.root / ".github/pr-risk-gate/learn.py"
            result = self.run_install(repo.root, "--apply", "--hook", "off")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("DIFFER .github/pr-risk-gate/gate.py", result.stdout)
            skipped = [line for line in result.stdout.splitlines() if line.startswith("SKIP   .github/pr-risk-gate/learn.py")]
            self.assertEqual(len(skipped), 1, result.stdout)
            self.assertIn("--update", skipped[0])
            self.assertFalse(learn_py.exists())
            self.assertTrue((repo.root / ".github/pr-risk-gate/config.toml").is_file())  # 짝이 없는 파일은 그대로 깐다
            # --update면 둘을 함께 깐다.
            updated = self.run_install(repo.root, "--apply", "--update", "--hook", "off").stdout
            self.assertIn("UPDATE .github/pr-risk-gate/gate.py", updated)
            self.assertIn("WRITE  .github/pr-risk-gate/learn.py", updated)
            self.assertEqual(learn_py.read_bytes().replace(b"\r\n", b"\n"),
                             (KIT / "scripts" / "learn.py").read_bytes().replace(b"\r\n", b"\n"))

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
        # 설정을 못 받으면 기본값으로 분류하지 않고 실패한다.
        self.assertIn('fetch config.toml || { echo "::error::', text)
        self.assertNotIn("기본값으로 분류해요", text)

    @unittest.skipUnless(sys.platform != "win32" and shutil.which("bash"), "Ubuntu 워크플로의 Bash 실행")
    def test_workflow_runs_gate_only_after_pinned_downloads_succeed(self):
        # 실제 run 블록으로 분류 스크립트·설정 다운로드의 분기와 Bash 종료 상태를 검증한다.
        text = (KIT / "assets" / "workflow.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(text.split("        run: |\n", 1)[1])
        stub = r"""
gh() {
    case "$*" in
        "api repos/o/r/commits/main --jq .sha") echo pinned; return ;;
        "api -H Accept: application/vnd.github.raw+json repos/o/r/contents/.github/pr-risk-gate/gate.py?ref=pinned")
            code="$GATE_HTTP"; fixture=gate.py ;;
        "api -H Accept: application/vnd.github.raw+json repos/o/r/contents/.github/pr-risk-gate/config.toml?ref=pinned")
            code="$CONFIG_HTTP"; fixture=config.toml ;;
        *) echo "unexpected gh invocation: $*" >&2; return 92 ;;
    esac
    if [[ "$code" != 200 ]]; then
        echo "gh: simulated failure (HTTP $code)" >&2
        return 1
    fi
    echo "$fixture"
}
python3() {
    echo GATE_INVOKED
    [[ "$#" == 8 && "$1" == -I && "$2" == "$RUNNER_TEMP/pr-risk-gate/gate.py" &&
       "${*:3}" == "ci o/r 1 --head head1 --post" && "$PR_GATE_REF" == pinned &&
       "$(cat "$2")" == gate.py && "$(cat "$RUNNER_TEMP/pr-risk-gate/config.toml")" == config.toml ]] || return 93
}
"""
        cases = [
            ("200", "200", 0, "GATE_INVOKED"),
            ("404", "200", 0, "::notice::"),
            ("500", "200", 1, "HTTP 500"),
            *(("200", status, 1, "::error::") for status in ("404", "403", "500")),
        ]
        for gate_http, config_http, exit_code, message in cases:
            with self.subTest(gate=gate_http, config=config_http), tempfile.TemporaryDirectory(prefix="gate run ") as tmp:
                env = {"PATH": os.environ["PATH"], "HOME": tmp, "RUNNER_TEMP": tmp, "GITHUB_REPOSITORY": "o/r",
                       "DEFAULT_BRANCH": "main", "PR_NUMBER": "1", "PR_HEAD": "head1",
                       "GATE_HTTP": gate_http, "CONFIG_HTTP": config_http}
                done = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", stub + script],
                                      cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
                out = done.stdout + done.stderr
                self.assertEqual(done.returncode, exit_code, out)
                self.assertIn(message, out)
                self.assertEqual("GATE_INVOKED" in out, message == "GATE_INVOKED", out)

    def test_merge_workflow_runs_only_default_branch_code(self):
        text = (KIT / "assets" / "merge-workflow.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_run:\n", text)  # PR이 고친 사본이 아니라 기본 브랜치의 이 파일로 돈다
        self.assertIn("    workflows: [PR Risk Gate]\n", text)  # install.py가 저장소의 워크플로 목록으로 바꾸는 줄
        self.assertNotIn("pull_request:", text)
        self.assertNotIn("pull_request_target", text)
        self.assertIsNone(re.search(r"^\s*(?:-\s*)?uses:", text, re.MULTILINE))  # 체크아웃도, 외부 액션도 없다
        self.assertNotIn("secrets.", text)
        self.assertIn('commits/$DEFAULT_BRANCH" --jq .sha', text)
        self.assertIn("?ref=$sha", text)
        self.assertIn('python3 -I "$dir/gate.py" merge "$GITHUB_REPOSITORY" --head "$HEAD_SHA" --post', text)
        self.assertNotIn("${{", text.split("run: |", 1)[1])  # 이벤트 값은 env로만 넘긴다
        self.assertEqual([line.strip() for line in text.splitlines() if "head_branch" in line],
                         ["if: github.event.workflow_run.head_branch != github.event.repository.default_branch"])
        self.assertIn("  contents: write\n", text)
        classify = (KIT / "assets" / "workflow.yml").read_text(encoding="utf-8")
        self.assertIn("  contents: read\n", classify)
        self.assertNotIn("contents: write", classify)


if __name__ == "__main__":
    unittest.main()
