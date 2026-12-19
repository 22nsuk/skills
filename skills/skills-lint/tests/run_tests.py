#!/usr/bin/env python3
"""Run CLI regression tests on temporary packages and isolated home folders."""
import json
import runpy
import stat
from types import SimpleNamespace
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "skills_lint.py")


def front(name, desc="Describe the task and when to use it.", extra=""):
    return f"---\nname: {name}\ndescription: {desc}\n{extra}---\n"


class LintTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="skills-lint-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.home, self.repo = self.p("home"), self.p("repo")
        os.makedirs(self.home)
        os.makedirs(self.repo)

    def p(self, *names):
        return os.path.join(self.tmp, *names)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)

    def skill(self, folder, text, base=None):
        self.write(os.path.join(base or self.repo, folder, "SKILL.md"), text)

    def link(self, source, target, directory=True):
        try:
            os.symlink(source, target, target_is_directory=directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("This Windows account cannot create symlinks")
            raise

    def call(self, *args, codex_home=None):
        env = dict(os.environ, HOME=self.home, USERPROFILE=self.home,
                   CODEX_HOME=codex_home or os.path.join(self.home, ".codex"))
        return subprocess.run([sys.executable, "-I", "-X", "utf8", SCRIPT, *args],
                              capture_output=True, text=True, encoding="utf-8", cwd=self.home, env=env)

    def lint(self, *args):
        r = self.call(*(args or ("--root", self.repo)), "--json", "--fail-on", "never")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def codes(self, *args):
        return sorted(i["code"] for i in self.lint(*args)["issues"])

    def one(self, text, folder="alpha"):
        """Return codes for a single-skill repository."""
        self.skill(folder, text)
        return self.codes()

    # Valid package
    def test_clean_skill(self):
        self.assertEqual(self.one(front("alpha", '"Task: when to use it"', "license: MIT\nmetadata:\n  version: \"1.0\"\n") + "Body\n"), [])

    # Frontmatter
    def test_frontmatter_missing_and_unclosed(self):
        self.assertEqual(self.one("# Title\n"), ["frontmatter-missing"])
        self.assertEqual(self.one("---\nname: alpha\ndescription: x\n# Body\n"), ["frontmatter-unclosed"])

    def test_broken_yaml_shapes(self):
        bad = {"colon": "fix: this", "trailing colon": "items:", "continuation colon": "one\n  two: three", "inner double quote": '"a "b" c"',
               "inner apostrophe": "'it's'", "unclosed": '"open', "bracket": "[old] x", "at sign": "@x", "asterisk": "*x", "list": "- a"}
        for why, desc in bad.items():
            self.assertEqual(self.one(front("alpha", desc)), ["frontmatter-yaml"], why)

    def test_valid_yaml_shapes(self):
        good = {"double quotes": '"a: b"', "single quotes": "'it''s: ok'", "comment": "text # see: comment", "URL": "https://example.com here",
                "folded": ">-\n  a: b\n  c", "multiple lines": "one\n  two", "multiline quotes": '"one\n  two: three"'}
        for why, desc in good.items():
            self.assertEqual(self.one(front("alpha", desc)), [], why)

    def test_mapping_with_inline_comment(self):
        for suffix in ("", " # package metadata", "  # version: information"):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.one(front("alpha", extra=f"metadata:{suffix}\n  version: '1'\n")), [])
        self.assertEqual(self.one(front("alpha", extra="metadata: value # comment\n  version: '1'\n")),
                         ["frontmatter-yaml"])

    def test_line_that_is_not_a_field_and_tab(self):
        self.assertEqual(self.one("---\nname: alpha\ndescription: x\ninvalid line\n---\n"), ["frontmatter-yaml"])
        self.assertEqual(self.one("---\nname: alpha\ndescription: x\nmetadata:\n\tversion: y\n---\n"), ["frontmatter-yaml"])

    def test_bom_and_crlf_are_read(self):
        self.assertEqual(self.one("\ufeff" + front("alpha").replace("\n", "\r\n")), [])

    # Field checks
    def test_name_rules(self):
        for name in ("Alpha", "al_pha", "-alpha", "al--pha", "a" * 65):
            self.assertEqual(self.one(front(name), folder=name), ["name-format"], name)
            os.rename(self.repo, self.p("done-" + str(len(os.listdir(self.tmp)))))
        self.assertEqual(self.one(front("a" * 64), folder="a" * 64), [])

    def test_name_exception_is_explicit_and_only_for_the_format(self):
        self.skill("old_name", front("old_name"))
        self.skill("bad_name", front("bad_name"))
        allow = ("--root", self.repo, "--allow-name", "old_name")
        self.assertEqual([(i["code"], i["message"][-8:]) for i in self.lint(*allow)["issues"]], [("name-format", "bad_name")])
        self.assertEqual(self.call(*allow, "--allow-name", "bad_name").returncode, 0)
        self.assertEqual(self.codes(), ["name-format", "name-format"])
        self.skill("other", front("old_name"))
        self.assertIn("name-folder", self.codes(*allow))

    def test_name_must_match_folder(self):
        self.assertEqual(self.one(front("beta")), ["name-folder"])

    def test_required_fields(self):
        self.assertEqual(self.one("---\nlicense: MIT\n---\n"), ["description-missing", "name-missing"])

    def test_plain_yaml_nulls_are_missing(self):
        for value in ("null", "~", "Null # comment", "NULL"):
            with self.subTest(value=value):
                self.skill("alpha", front("alpha", value))
                result = self.lint()
                self.assertEqual([(i["code"], i["line"]) for i in result["issues"]], [("description-missing", 3)])
                self.assertEqual(result["desc_chars_invocable"], 0)
        for value in ('"null"', "'~'", "|-\n  null", ">-\n  ~", "nUlL", "null value"):
            self.assertEqual(self.one(front("alpha", value)), [], value)
        self.assertEqual(self.one(front("null")), ["name-missing"])

    def test_description_scalar_types(self):
        for value in ("false", "TRUE # flag", "42", "-7", "0x2A", "0o52", "+.5", "1e3", "-.Inf", ".NaN"):
            with self.subTest(value=value):
                self.skill("alpha", front("alpha", value))
                result = self.lint()
                self.assertEqual([(i["code"], i["level"], i["line"]) for i in result["issues"]],
                                 [("frontmatter-yaml", "error", 3)])
                self.assertEqual(result["desc_chars_invocable"], 0)
        for value in ('"false"', '"42"', "'True'", "|-\n  42", ">-\n  false", "42 items", "false alarm", "yes", "1.2.3"):
            self.assertEqual(self.one(front("alpha", value)), [], value)

    def test_description_length_boundary(self):
        self.assertEqual(self.one(front("alpha", "가" * 1024)), [])
        self.assertEqual(self.one(front("alpha", "가" * 1025)), ["description-length"])

    def test_compatibility_length(self):
        self.assertEqual(self.one(front("alpha", extra="compatibility: " + "x" * 501 + "\n")), ["compatibility-length"])

    def test_fields_outside_the_spec(self):
        issues = self.one(front("alpha", extra="allowed-tools: Read\nargument-hint: \"[x]\"\nhooks:\n  Stop: x\n"))
        self.assertEqual(issues, ["field-unknown", "field-unknown"])

    # Description estimates
    def test_description_cost_skips_manual_skills(self):
        self.skill("alpha", front("alpha", '"12345"', "when_to_use: 678\n"))
        self.skill("beta", front("beta", "x" * 100, "disable-model-invocation: true\n"))
        r = self.lint()
        self.assertEqual((r["skills"], r["invocable"], r["desc_chars_invocable"]), (2, 1, 8))
        self.assertEqual(r["longest"], [dict(name="alpha", desc_chars=8)])

    def test_scripts_without_tests(self):
        self.skill("alpha", front("alpha"))
        self.write(os.path.join(self.repo, "alpha", "scripts", "a.py"), "")
        self.assertEqual(self.lint()["scripts_without_tests"], ["alpha"])
        self.write(os.path.join(self.repo, "alpha", "tests", "t.py"), "")
        self.assertEqual(self.lint()["scripts_without_tests"], [])

    # Names and quoted phrases
    def test_duplicate_name_is_error_in_repo(self):
        self.skill("alpha", front("alpha"))
        self.skill("pack/alpha", front("alpha"))
        r = self.lint()
        self.assertEqual([(i["code"], i["level"]) for i in r["issues"]], [("name-duplicate", "error")])
        self.assertIn("text identical", r["issues"][0]["message"])

    def test_trigger_overlap_uses_quoted_phrases_only(self):
        self.skill("alpha", front("alpha", "\"Create slides. '슬라이드 생성', 'make deck' on request.\""))
        self.skill("beta", front("beta", "\"Slides. '슬라이드  생성', “Make Deck” on request. user's own words, it's fine.\""))
        self.skill("gamma", front("gamma", "슬라이드 생성 without quotes."))
        self.skill("delta", front("delta", "\"'make deck'\"", "disable-model-invocation: true\n"))
        self.assertEqual(self.lint()["trigger_overlaps"], [dict(phrase="make deck", skills=["alpha", "beta"]),
                                                           dict(phrase="슬라이드 생성", skills=["alpha", "beta"])])

    # Links and paths
    def test_broken_links(self):
        self.write(os.path.join(self.repo, "alpha", "references", "a b.md"), "[up](../SKILL.md) [peer](a%20b.md) [missing](x.md)\n")
        self.skill("alpha", front("alpha") + "\n".join([
            "[valid](references/a%20b.md#section) [web](https://example.com/x.md) [fragment](#section) [example](url) [placeholder](<name>.md) ![](img/none.png)",
            "`[code](none.md)` <!-- [comment](none.md) -->", "```", "[code](none.md)", "```", "[definition]: references/none.md"]))
        got = sorted((i["code"], i["level"], i["message"].split(": ")[1], i["line"]) for i in self.lint()["issues"])
        self.assertEqual(got, [("broken-link", "error", "img/none.png", 5), ("broken-link", "error", "references/none.md", 10),
                               ("broken-link", "error", "x.md", 1)])

    def links_in(self, body):
        """Return broken link line numbers in a nested document."""
        self.skill("alpha", front("alpha"))
        self.write(os.path.join(self.repo, "alpha", "references", "doc.md"), body)
        return [i["line"] for i in self.lint()["issues"] if i["code"] == "broken-link"]

    def test_list_markers_in_paragraphs(self):
        for body, lines in (
            ("text\n2. >     [real](a.md)", [2]),
            ("text\n2. >\n       [real](a.md)", [3]),
            ("> text\n> 12) >     [real](a.md)", [2]),
            ("text\n1. >     [code](a.md)", []),
            ("text\n\n2. >     [code](a.md)", []),
            ("1. first\n2. >     [code](a.md)", []),
            ("text\n+\n    [real](a.md)", [3]),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.links_in(body), lines)

    def test_reference_definitions_in_containers(self):
        body = ("> [guide]: missing.md\n> [ok]: ../SKILL.md\n>     [code](x.md)\n\n"
                "- > [nested]: <missing file.md>\n  > [text][nested]\n\n"
                "prose\n[literal]: ignored.md\n\n> prose\n> [literal]: ignored.md\n\n> ~~~\n> [code]: ignored.md\n> ~~~\n")
        self.assertEqual(self.links_in(body), [1, 5])
        self.assertEqual(self.links_in('> [ref]: bad.md "Title"\n\n> [literal]: see [real](a.md)'), [1, 3])

    def test_escapes_in_reference_definitions(self):
        for body, lines in (
            ('[ref]: a.md "A \\"quote\\""', [1]),
            ("> [ref]: a.md 'it\\'s'", [1]),
            ("[ref]: a.md (a \\) b)", [1]),
            ("[re\\]f]: a.md", [1]),
            ('[ref]: a.md "A "bad" title"', []),
            ('[ref]: a.md "title" trailing', []),
            ("[re[f]: a.md", []),
            ("[ref\\]: a.md", []),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.links_in(body), lines)

    def test_escaped_link_syntax_is_literal(self):
        for body, lines in (
            ("\\[example](a.md)", []),
            ("[example\\](a.md)", []),
            ("!\\[image](a.png)", []),
            ("example](a.md)", []),
            ("[\n\n\\[example](a.md)", []),
            ("\\\\[real](a.md)", [1]),
            ("\\![real](a.png)", [1]),
            ("\\[literal] [real](a.md)", [1]),
            ("[wrapped\ntext](a.md)", [2]),
            ("[![image](a.png)](b.md)", [1, 1]),
            ("\\`[real](a.md)\\`", [1]),
            ("\\``[code](a.md)`", []),
            ("\\<!-- [real](a.md) -->", [1]),
            ("`<!--` [real](a.md) `-->`", [1]),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.links_in(body), lines)

    def test_inline_literals_do_not_change_link_brackets(self):
        for body, lines in (
            ("[before `code\n]` after](a.md)", [2]),
            ("> [``a`\nlazy\n> ]``](a.md)", [3]),
            ('[<span title="> ]">text</span>](a.md)', [1]),
            ("[<i data-x=']'>text</i>](a.md)", [1]),
            ("[<i data-x=]>text</i>](a.md)", [1]),
            ("[x <![CDATA[]]]> <?pi ]?> <!DOCTYPE ]>](a.md)", [1]),
            ("[a <!--> ]--> z](a.md)", []),
            ("text `start\n[code](a.md)`", []),
            ('text <span title="[sample](a.md)">\n[real](b.md)</span>', [2]),
            ("x <i bad [real](a.md) >", [1]),
            ("open `\n\n[real](a.md)\nend`", [3]),
            ("- open `\n- [real](a.md)\n- end`", [2]),
            ("open `\n# [real](a.md)\nend`", [2]),
            ("open `\n--\n[real](a.md) end`", [3]),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.links_in(body), lines)

    def test_html_block_boundaries(self):
        for body, lines in (
            ("> text\n<hr>\n    [code](x.md)\n\n[real](a.md)", [5]),
            ("text\n<HR />\n[code](x.md)\n[ref]: x.md\n\n[real](a.md)", [6]),
            ("> <div>\n> [code](x.md)\n[real](a.md)", [3]),
            ("text <hr> [real](a.md)\n<hr-extra> [real](b.md)", [1, 2]),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.links_in(body), lines)

    def test_indented_code_is_not_a_link(self):
        code = "    [sample](no.md)"
        for why, body in {
            "start": code, "after blank": "text\n\n" + code, "continuation": f"text\n\n{code}\n{code}\n\n{code}",
            "tab": "text\n\n\t[sample](no.md)", "after heading": "# Title\n" + code, "after fence": "```\nx\n```\n" + code,
            "after list": "- one\n\ntext\n\n" + code, "list code": "- one\n\n      [sample](no.md)",
        }.items():
            self.assertEqual(self.links_in(body + "\n"), [], why)
        self.assertEqual(self.links_in(f"text\n\n{code}\n\n[real](no.md)\n"), [5])

    def test_indented_paragraph_is_still_a_paragraph(self):
        for why, body, line in (
            ("paragraph continuation", "text\n    [real](no.md)", 2), ("three spaces", "text\n\n   [real](no.md)", 3),
            ("list continuation", "- text\n      [real](no.md)", 2), ("second paragraph in item", "1. text\n\n    [real](no.md)", 3),
            ("back to outer item", "- a\n  - b\n    - c\n\n    [real](no.md)", 5),
            ("deep item", "- a\n  - b\n    - [real](no.md)", 3),
        ):
            self.assertEqual(self.links_in(body + "\n"), [line], why)

    def test_fences_inside_lists_are_not_links(self):
        for why, body in {
            "in item": "1. one\n   ```\n   [sample](no.md)\n   ```\n", "nested item": "- a\n  - b\n\n    ~~~md\n    [sample](no.md)\n    ~~~\n",
            "item start": "- ```\n  [sample](no.md)\n  ```\n", "longer fence": "````\n```\n[sample](no.md)\n```\n````\n",
        }.items():
            self.assertEqual(self.links_in(body), [], why)
            self.assertEqual(self.links_in(body + "\n[real](no.md)\n"), [body.count("\n") + 2], why)

        self.assertEqual(self.links_in("- ```\n  [sample](no.md)\n\n[real](no.md)\n"), [4], "fence ends with item")

    def test_fences_inside_blockquotes(self):
        for why, body, lines in (
            ("quoted", "> [real](a.md)\n> ```md\n> [sample](x.md)\n> ```\n> [real](b.md)\n", [1, 5]),
            ("nested", "  > >~~~\n  > >[sample](x.md)\n  > >~~~~\n  > [real](a.md)\n", [4]),
            ("leaving quote", "> ```\n> [sample](x.md)\n[real](a.md)\n", [3]),
            ("leaving inner quote", ">> ~~~\n>> [sample](x.md)\n> [real](a.md)\n", [3]),
            ("literal marker", "> ```\n> > ```\n> [sample](x.md)\n> ```\n[real](a.md)\n", [5]),
            ("outer fence", "```\n> ```\n[sample](x.md)\n```\n[real](a.md)\n", [5]),
        ):
            with self.subTest(why=why):
                self.assertEqual(self.links_in(body), lines)

    def test_lazy_continuation_after_a_blockquote(self):
        for why, body, lines in (
            ("indented continuation", "> quoted text\n    [real](a.md)\n", [2]),
            ("blank line makes it code", "> quoted text\n\n    [sample](x.md)\n", []),
            ("tab", "> quoted text\n\t[real](a.md)\n", [2]),
            ("one level dropped", "> > quoted text\n>     [real](a.md)\n", [2]),
            ("item in quote", "> - item text\n    [real](a.md)\n", [2]),
            ("back inside the quote", "> quoted text\n    [real](a.md)\n> [real](b.md)\n", [2, 3]),
            ("fence is not a continuation", "> quoted text\n```\n[sample](x.md)\n```\n", []),
        ):
            with self.subTest(why=why):
                self.assertEqual(self.links_in(body), lines)

    def test_fences_in_blockquotes_inside_list_items(self):
        for why, body in {
            "numbered item": "1. one\n\n   > ```md\n   > [sample](x.md)\n   > ```\n",
            "two-digit item": "10. one\n\n    > ```md\n    > [sample](x.md)\n    > ```\n",
            "nested numbers": "1. one\n   1. two\n\n      > ```md\n      > [sample](x.md)\n      > ```\n",
            "nested bullets": "- a\n  - b\n\n    > ```md\n    > [sample](x.md)\n    > ```\n",
            "quote on the item line": "- > ```md\n  > [sample](x.md)\n  > ```\n",
        }.items():
            with self.subTest(why=why):
                self.assertEqual(self.links_in(body), [])
                self.assertEqual(self.links_in(body + "\n[real](no.md)\n"), [body.count("\n") + 2])

    def test_footnote_body_is_not_indented_code(self):
        note = "text[^env]\n\n[^env]: first paragraph\n\n"
        for why, body, lines in (
            ("second paragraph", note + "    [real](no.md)\n", [5]), ("no blank", "[^a]: text\n    [real](no.md)\n", [2]),
            ("empty first line", "[^a]:\n\n    [real](no.md)\n", [3]), ("footnote list", note + "    - one\n\n      [real](no.md)\n", [7]),
            ("footnote code", note + "        [sample](no.md)\n", []), ("footnote fence", note + "    ```\n    [sample](no.md)\n    ```\n", []),
            ("after footnote", note + "text\n\n    [sample](no.md)\n", []), ("ordinary text", "[^a] text\n\n    [sample](no.md)\n", []),
        ):
            self.assertEqual(self.links_in(body), lines, why)

    def test_html_comment_line_is_not_a_paragraph(self):
        code = "    [sample](no.md)\n"
        for why, body, lines in (
            ("one line", "<!-- Markdown example -->\n" + code, []), ("multiple lines", "<!--\ndescription\n-->\n" + code, []),
            ("after paragraph", "text\n<!-- x -->\n" + code, []), ("in list", "- <!-- x -->\n\n  <!-- y -->\n  " + code, []),
            ("fence in comment", "<!--\n```\n-->\n[real](no.md)\n", [4]), ("link in comment", "<!--\n[sample](no.md)\n\n" + code + "-->\n", []),
            ("blank line after comment", "<!-- x -->\n\n[real](no.md)\n", [3]), ("inline comment", "text <!-- x -->\n    [real](no.md)\n", [2]),
            ("comment ends with item", "- <!-- x\n\n[real](no.md)\n", [3]),
        ):
            self.assertEqual(self.links_in(body), lines, why)

    def test_code_example_does_not_fail_ci(self):
        self.skill("alpha", front("alpha") + "\ndescription\n\n    [example](missing.md)\n")
        self.assertEqual(self.call("--root", self.repo, "--fail-on", "error").returncode, 0)

    def test_links_resolve_from_the_document_not_the_skill_root(self):
        self.write(os.path.join(self.repo, "alpha", "file.md"), "")
        self.write(os.path.join(self.repo, "alpha", "references", "test.md"), "[root only](file.md) [valid](../file.md)\n")
        self.skill("alpha", front("alpha") + "[valid](file.md)\n")
        self.assertEqual([(i["code"], i["message"].split(": ")[1], i["line"]) for i in self.lint()["issues"]],
                         [("broken-link", "file.md", 1)])

    def test_stale_paths_inside_the_skill(self):
        self.write(os.path.join(self.repo, "alpha", "scripts", "ok.py"), "")
        self.write(os.path.join(self.repo, "beta", "references", "shared.md"), "")
        self.skill("beta", front("beta"))
        self.skill("alpha", front("alpha") + "\n".join([
            "`scripts/ok.py` `scripts/gone.py` python3 <skill>/scripts/gone2.py ${CLAUDE_SKILL_DIR}/scripts/ok.py",
            "/beta의 `references/shared.md`, in this repository app/scripts/x.py, scripts/*.py, scripts/<name>.py, assets/out.png",
            "again scripts/gone.py"]))
        self.assertEqual([(i["code"], i["message"].split(": ")[1], i["line"]) for i in self.lint()["issues"]],
                         [("stale-path", "scripts/gone.py", 5), ("stale-path", "scripts/gone2.py", 5)])

    def test_install_paths_to_known_skills(self):
        self.write(os.path.join(self.repo, "alpha", "scripts", "ok.py"), "")
        self.skill("alpha", front("alpha") + "~/.claude/skills/alpha/scripts/ok.py\n~/.claude/skills/alpha/scripts/gone.py\n"
                   "~/.claude/skills/other/x.py\n~/.claude/skills/<name>/x.py\n")
        self.assertEqual([(i["code"], i["line"]) for i in self.lint()["issues"]], [("stale-path", 6)])

    def test_absolute_home_paths_in_repo(self):
        self.skill("alpha", front("alpha") + "/Users/" + "someone/work\n/home/user/work\nhttps://example.com/home/someone\n")
        self.assertEqual([(i["code"], i["line"]) for i in self.lint()["issues"]], [("abs-path", 5)])

    # Installed folders
    def test_installed_roots_symlinks_and_levels(self):
        self.skill("alpha", front("alpha"), self.p("src"))
        for d in (".claude", ".agents"):
            os.makedirs(os.path.join(self.home, d, "skills"))
            self.link(self.p("src", "alpha"), os.path.join(self.home, d, "skills", "alpha"))
        self.link(self.p("gone"), os.path.join(self.home, ".claude", "skills", "old"))
        self.skill("beta", front("beta", "one"), os.path.join(self.home, ".claude", "skills"))
        self.skill("beta", front("beta", "two"), os.path.join(self.home, ".agents", "skills"))
        self.skill("deep/nested", front("nested"), os.path.join(self.home, ".claude", "skills"))
        r = self.lint("--fail-on", "never")
        self.assertEqual((r["mode"], r["skills"]), ("installed", 3))
        self.assertEqual([(i["code"], i["level"]) for i in r["issues"]], [("dangling-symlink", "error"), ("name-duplicate", "warning")])
        self.assertIn("text differs", r["issues"][1]["message"])
        self.assertEqual([(x["path"], x["skills"]) for x in r["roots"]], [(os.path.normpath(".claude/skills"), 2), (os.path.normpath(".agents/skills"), 2)])

    def test_installed_stale_paths(self):
        base = os.path.join(self.home, ".claude", "skills")
        self.write(self.p("here", "x.txt"), "")
        self.skill("alpha", front("alpha") + "~/.claude/skills/removed/run.py\n/Users/" + "someone/none/x.py\n~/.cache/made-later\n", base)
        self.assertEqual([(i["code"], i["line"]) for i in self.lint("--fail-on", "never")["issues"]], [("stale-path", 5), ("stale-path", 6)])

    # Repository discovery
    def test_repo_search(self):
        for path in ("a", "skills/b", "skills/pack/c", ".claude/skills/d", "plugins/p/skills/e"):
            self.skill(path, front(os.path.basename(path)))
        for path in ("a/inner", "a/tests/fixtures/x", "tests/y", "node_modules/z", ".hidden/w"):
            self.skill(path, "broken")
        r = self.lint()
        self.assertEqual([s["name"] for s in r["items"]], ["a", "b", "c", "d", "e"])
        self.assertEqual(r["issues"], [])

    def test_nested_link_is_skipped_in_repository_mode(self):
        self.skill("alpha", front("alpha"))
        self.skill("beta", front("beta"), self.p("outside"))
        self.link(self.p("outside", "beta"), self.p("repo", "beta"))
        self.assertEqual([i["name"] for i in self.lint()["items"]], ["alpha"])

    def test_root_that_is_one_skill(self):
        self.skill("alpha", front("alpha"))
        self.assertEqual(self.lint("--root", os.path.join(self.repo, "alpha"))["skills"], 1)

    # Status and side effects
    def test_isolated_installation_excludes_unrelated_defaults(self):
        self.skill("alpha", front("alpha"), self.p("home", ".codex", "skills"))
        self.skill("beta", front("beta"), self.p("home", ".agents", "skills"))
        self.skill("nested/gamma", front("gamma"), self.p("home", ".codex", "skills"))
        r = self.lint("--installed-root", self.p("home", ".codex", "skills"))
        self.assertEqual([s["name"] for s in r["items"]], ["alpha"])

    def test_exit_codes(self):
        self.skill("alpha", front("alpha", extra="argument-hint: x\n"))
        root = ("--root", self.repo)
        self.assertEqual(self.call(*root).returncode, 0)
        self.assertEqual(self.call(*root, "--fail-on", "warning").returncode, 1)
        self.skill("beta", front("other"))
        self.assertEqual(self.call(*root).returncode, 1)
        self.assertEqual(self.call(*root, "--fail-on", "never").returncode, 0)
        self.assertEqual(self.call("--root", self.p("none")).returncode, 2)
        os.makedirs(self.p("empty"))
        self.assertEqual(self.call("--root", self.p("empty")).returncode, 2)
        self.assertEqual(self.call().returncode, 2)

    def test_does_not_change_files_and_hides_home(self):
        base = os.path.join(self.home, ".claude", "skills")
        self.skill("alpha", front("beta") + "[x](none.md)\n", base)
        path = os.path.join(base, "alpha", "SKILL.md")
        before = (os.stat(path).st_mtime_ns, sorted(os.listdir(os.path.dirname(path))))
        out = self.call("--fail-on", "never")
        self.assertEqual((os.stat(path).st_mtime_ns, sorted(os.listdir(os.path.dirname(path)))), before)
        self.assertIn("broken-link", out.stdout)
        self.assertNotIn(self.home, out.stdout)


    def test_duplicate_fields_and_blank_values(self):
        self.skill("alpha", front("alpha", extra='description: "  "\n'))
        self.assertEqual([(i["code"], i["line"]) for i in self.lint()["issues"]],
                         [("description-missing", 4), ("frontmatter-yaml", 4)])
        self.assertEqual(self.one(front('"  "')), ["name-missing"])
        self.assertEqual(self.one(front("alpha", extra="metadata:\n  name: nested\n")), [])

    def test_missing_local_file_is_not_supplied_by_a_neighbor(self):
        self.skill("beta", front("beta"))
        self.write(os.path.join(self.repo, "beta", "scripts", "start.py"), "")
        self.skill("alpha", front("alpha") + "/beta's `scripts/start.py`\n<skill>/scripts/start.py\nscripts/start.py\n")
        self.assertEqual([(i["code"], i["line"]) for i in self.lint()["issues"]], [("stale-path", 6)])
        self.assertEqual(self.one(front("alpha") + "scripts/start.py"), ["stale-path"])
        self.assertEqual(self.one(front("alpha") + "../beta/scripts/start.py"), [])

    def test_parenthesized_links(self):
        self.write(os.path.join(self.repo, "alpha", "references", "demo(v1).md"), "")
        self.assertEqual(self.links_in('[a](demo(v1).md#body "title")\n[b](demo(v2).md)\n'), [2])

    def test_windows_paths(self):
        self.skill("alpha", front("alpha") + r".\scripts\check.py" + "\n" + r"C:\Users\someone\file.txt" + "\n")
        self.assertEqual(self.codes(), ["abs-path", "stale-path"])
        self.write(os.path.join(self.repo, "alpha", "scripts", "check.py"), "")
        self.assertEqual(self.codes(), ["abs-path"])

    def test_each_explicit_root_must_contribute(self):
        self.skill("alpha", front("alpha"))
        os.makedirs(self.p("empty"))
        for flag in ("--root", "--installed-root"):
            run = self.call(flag, self.repo, flag, self.p("empty"), "--fail-on", "never")
            self.assertEqual(run.returncode, 2)
            self.assertIn("empty", run.stderr)
            self.assertEqual(run.stdout, "")

    def test_explicit_installation_scope(self):
        self.skill("alpha", front("alpha"))
        self.skill("pack/hidden", front("hidden"))
        self.skill("beta", front("beta"), self.p("home", ".codex", "skills"))
        self.skill("alpha", front("alpha"), self.p("elsewhere"))
        args = ("--installed-root", self.repo, "--installed-root", self.p("elsewhere"))
        r = self.lint(*args)
        self.assertEqual((r["mode"], r["skills"]), ("installed", 2))
        self.assertEqual([(i["code"], i["level"]) for i in r["issues"]], [("name-duplicate", "warning")])
        self.assertEqual(self.call(*args, "--root", self.repo).returncode, 2)

    def test_codex_home_override(self):
        self.skill("alpha", front("alpha"), self.p("custom", "skills"))
        self.skill("unrelated", front("unrelated"), self.p("home", ".codex", "skills"))
        r = self.call("--json", codex_home=self.p("custom"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([i["name"] for i in json.loads(r.stdout)["items"]], ["alpha"])

    def test_invalid_utf8_is_an_incomplete_scan(self):
        self.skill("alpha", front("alpha"))
        with open(os.path.join(self.repo, "alpha", "bad.md"), "wb") as f:
            f.write(b"\xff")
        r = self.call("--root", self.repo, "--fail-on", "never")
        self.assertEqual(r.returncode, 2)
        self.assertIn("bad.md", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_directory_reparse_point_classification(self):
        is_link = runpy.run_path(SCRIPT)["is_link"]
        info = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_DIRECTORY)
        self.assertFalse(is_link(info))
        info.st_file_attributes |= stat.FILE_ATTRIBUTE_REPARSE_POINT
        self.assertTrue(is_link(info))

    def test_linked_markdown_is_not_read(self):
        self.skill("alpha", front("alpha"))
        self.write(self.p("external.md"), "[example](external-link.md)")
        self.link(self.p("external.md"), self.p("repo", "alpha", "external.md"), directory=False)
        r = self.call("--root", self.repo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("external.md", r.stderr)
        self.assertNotIn("external-link.md", r.stdout + r.stderr)

    def test_test_files_inside_scripts(self):
        self.skill("alpha", front("alpha"))
        for rel in ("scripts/check.test.mjs", "scripts/nested/test_job.py", "scripts/nested/job_test.py",
                    "scripts/check.spec.ts", "scripts/test_job.py.txt"):
            path = self.p("repo", "alpha", rel)
            self.write(path, "")
            expected = ["alpha"] if rel.endswith(".txt") else []
            self.assertEqual(self.lint()["scripts_without_tests"], expected, rel)
            os.remove(path)

    def test_path_context_preserves_real_references(self):
        self.skill("alpha", front("alpha") + "<!-- Generated by scripts/build.sh -->\n"
                   "~~~markdown\n[x](references/example.md)\n~~~\n"
                   "- **Examples:** scripts/real.py and assets/demo.png\n"
                   "Copy this file to references/output.png\n"
                   "Run scripts/real.py\n" + chr(96)*3 + "bash\npython scripts/run.py\n" + chr(96)*3 + "\n"
                   "[real](references/example.md)\n")
        issues = self.lint()["issues"]
        self.assertEqual([(i["code"], i["line"]) for i in issues],
                         [("broken-link", 15), ("stale-path", 11), ("stale-path", 13)])

    def plugin(self, plugin, version, folder, text):
        root = self.p("home", ".codex", "plugins", "cache", "market", plugin, version)
        self.write(os.path.join(root, ".codex-plugin", "plugin.json"), json.dumps({"name": plugin}))
        self.skill(folder, text, os.path.join(root, "skills"))
        return root

    def test_linked_cache_ancestors(self):
        self.plugin("external", "1", "outside", front("outside"))
        for part in ("plugins", "plugins/cache"):
            with self.subTest(part=part):
                home = self.p("alternate", os.path.basename(part))
                self.skill("local", front("local"), os.path.join(home, "skills"))
                target = os.path.join(home, part)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                source = self.p("home", ".codex", part)
                if os.name == "nt":
                    import _winapi
                    _winapi.CreateJunction(os.path.normpath(source), os.path.normpath(target))
                else:
                    self.link(source, target)
                self.assertTrue(os.path.samefile(source, target))
                result = self.lint("--codex-home", home)
                self.assertEqual([item["name"] for item in result["items"]], ["local"])

    def test_plugin_paths_respect_explicit_ownership(self):
        d = self.plugin("one", "1", "alpha", front("alpha") +
                        "From the plugin root directory under scripts/run.py\n"
                        "Use ../../scripts/other.py and ../../scripts/missing.py\n"
                        "python scripts/other.py\n"
                        "Use scripts/local.py and <skill>/scripts/run.py\n"
                        "Use [link](scripts/run.py)\n"
                        "This plugin build requires scripts/run.py\n"
                        "See scripts/build.sh\n<plugin-root>/scripts/build.sh\n")
        self.write(os.path.join(d, "scripts", "build.sh"), "")
        for f in ("run.py", "other.py", "local.py"):
            self.write(os.path.join(d, "scripts", f), "")
        r = self.lint("--installed-root", os.path.join(d, "skills"))
        self.assertEqual([(i["code"], i["line"]) for i in r["issues"]],
                         [("broken-link", 9), ("stale-path", 6), ("stale-path", 8), ("stale-path", 8)])

    def test_codex_inventory_and_snapshot(self):
        home = self.p("home", ".codex")
        self.skill("sample", front("sample"), os.path.join(home, "skills"))
        self.skill("helper", front("helper"), os.path.join(home, "skills", ".system"))
        self.skill("peer", front("peer"), self.p("home", ".agents", "skills"))
        old = self.plugin("one", "1", "alpha", front("Alpha") + "[broken](gone.md)")
        new = self.plugin("one", "2", "alpha", front("Alpha", extra="disable-model-invocation: true\n"))
        self.plugin("two", "1", "alpha", front("Alpha"))
        self.write(os.path.join(new, "skills", "alpha", "agents", "openai.yaml"),
                   "interface:\n  icon_small: ./assets/missing.svg\npolicy:\n  allow_implicit_invocation: false\n")
        rows = [dict(name="one:Alpha", path=os.path.join(new, "skills", "alpha", "SKILL.md"), enabled=True),
                dict(name="sample", path=os.path.join(home, "skills", "sample", "SKILL.md"), enabled=False),
                dict(name="extra", path=self.p("other", "SKILL.md"), enabled=True)]
        snap = self.p("list.json")
        self.write(snap, json.dumps(dict(cwd=self.home, rows=rows, errors=[])))
        args = ("--codex-home", home, "--codex-list", snap)
        r = self.lint(*args)
        self.assertEqual(r["skills"], 6)
        self.assertEqual(r["registration"]["counts"], dict(enabled=1, disabled=1, unlisted=4))
        self.assertEqual(r["registration"]["unmatched_rows"], 1)
        self.assertEqual({i["code"]: i["registration"] for i in r["issues"] if i["level"] == "error"},
                         {"missing-icon": "enabled", "broken-link": "unlisted"})
        self.assertEqual(len(r["cache_versions"]), 1)
        current, = [s for s in r["items"] if s["registration"] == "enabled"]
        self.assertFalse(current["allow_implicit_invocation"])
        self.assertEqual(current["registered_name"], "one:Alpha")
        self.assertEqual(current["extensions"], ["disable-model-invocation"])
        self.assertEqual(sorted(i["code"] for i in r["issues"] if i["level"] == "error"),
                         ["broken-link", "missing-icon"])
        self.assertNotIn("name-duplicate", [i["code"] for i in r["issues"]])
        self.assertIn("name-duplicate", self.codes("--installed-root", os.path.join(old, "skills"),
                                                   "--installed-root", os.path.join(new, "skills")))
        self.assertEqual(self.call(*args).returncode, 1)
        for invalid in ({"skills": rows, "errors": ["unreadable"]}, {"skills": rows + rows, "errors": []},
                        {"skills": [dict(rows[0], enabled="false")], "errors": []}, {}, []):
            self.write(snap, json.dumps(invalid))
            res = self.call(*args, "--fail-on", "never")
            self.assertEqual((res.returncode, res.stdout), (2, ""))
            self.assertNotIn("Traceback", res.stderr)

    def test_snapshot_conflicts_and_absent_snapshot(self):
        base = self.p("home", ".codex")
        self.skill("alpha", front("alpha"), os.path.join(base, "skills"))
        self.skill("alpha", front("alpha"), self.p("home", ".agents", "skills"))
        args = ("--codex-home", base)
        r = self.lint(*args)
        self.assertIsNone(r["registration"])
        self.assertEqual(self.codes(*args), ["name-duplicate"])
        snap = self.p("list.json")
        rows = [dict(name="alpha", path=self.p("home", d, "skills", "alpha", "SKILL.md"), enabled=True)
                for d in (".codex", ".agents")]
        self.write(snap, json.dumps(dict(data=[dict(cwd=self.home, skills=rows, errors=[])])))
        self.assertIn("registered-duplicate", self.codes(*args, "--codex-list", snap))
        self.assertEqual(self.call("--root", self.repo, "--codex-list", snap).returncode, 2)

    def test_custom_home_scope_and_codex_policy(self):
        base = self.p("alternate")
        self.skill("alpha", front("alpha", extra="argument-hint: foo\nunexpected: true\n"), os.path.join(base, "skills"))
        self.skill("other", front("other"), self.p("home", ".agents", "skills"))
        self.write(os.path.join(base, "skills", "alpha", "agents", "openai.yaml"),
                   "policy:\n  allow_implicit_invocation: 'false'\ninterface:\n  icon_large: ./assets/icon.svg\n")
        self.write(os.path.join(base, "skills", "alpha", "assets", "icon.svg"), "")
        r = self.lint("--codex-home", base)
        self.assertCountEqual([i["code"] for i in r["issues"]], ["policy-value", "field-unknown"])
        self.assertEqual(r["skills"], 1)
        self.assertIsNone(r["items"][0]["allow_implicit_invocation"])
        self.assertIn("Unknown", self.call("--codex-home", base).stdout)

    def test_cache_names_are_not_a_general_exemption(self):
        home = self.p("home", ".codex")
        self.plugin("one", "1", "one", front("Alpha"))
        self.plugin("one", "1", "two", front("Alpha"))
        self.skill("Alpha", front("Alpha"), os.path.join(home, "skills"))
        r = self.lint("--codex-home", home)
        self.assertEqual([i["code"] for i in r["issues"] if i["level"] == "error"], ["name-format"])
        self.assertEqual(sum(i["code"] == "name-duplicate" for i in r["issues"]), 1)
        self.assertEqual(r["cache_versions"], [])

    def test_text_commands_stay_checked_and_ambiguous_paths_stay_visible(self):
        self.skill("alpha", front("alpha") + "~~~text\npython scripts/command.py\n~~~\n"
                   "Read references/input.md before writing an output.\n"
                   "Use scripts/update.sh from the app directory.\n"
                   "Write the results to assets/data.png\n"
                   "See scripts/source.py before copying to references/output.md\n")
        self.assertEqual([i["line"] for i in self.lint()["issues"]], [6, 8, 9, 11])

    def test_overlap_uses_registered_names_and_explicit_policy(self):
        base = self.p("home", ".codex")
        rows = []
        for plugin in ("one", "two", "hidden", "manual", "old"):
            d = self.plugin(plugin, "1", "alpha", front("alpha", "Use 'do it' when asked."))
            package = os.path.join(d, "skills", "alpha")
            if plugin == "manual":
                self.write(os.path.join(package, "agents", "openai.yaml"), "policy:\n  allow_implicit_invocation: false\n")
            if plugin != "old":
                rows.append(dict(name=plugin + ":alpha", path=os.path.join(package, "SKILL.md"), enabled=plugin != "hidden"))
        snap = self.p("snapshot.json")
        self.write(snap, json.dumps(dict(cwd=self.home, skills=rows, errors=[])))
        args = ("--codex-home", base)
        self.assertEqual(self.lint(*args)["trigger_overlaps"], [])
        r = self.lint(*args, "--codex-list", snap)
        self.assertEqual(r["trigger_overlaps"], [dict(phrase="do it", skills=["one:alpha", "two:alpha"])])
        self.assertIn("3 enabled", self.call(*args, "--codex-list", snap).stdout)

    def test_quoted_commands_preserve_paths_and_boundaries(self):
        self.write(self.p("repo", "alpha", "scripts", "has space.py"), "")
        self.skill("alpha", front("alpha") +
                   'python "scripts/has space.py"\n'
                   'python3 -B "scripts/no file.py"\n'
                   "Example: " + chr(96) + "node 'scripts/lost.mjs'" + chr(96) + "\n"
                   'pwsh -File ".\\scripts\\run job.ps1"\n'
                   'python "<skill>/scripts/task one.py"\n'
                   "~~~bash\nbash 'scripts/check.sh'\n~~~\n"
                   'Example: python scripts/missing.py\n'
                   'You may need to run scripts/repair.py for larger inputs.\n'
                   'Example: "scripts/fake.py"\n'
                   'python "scripts/$output.py"\n'
                   'Read [these notes](<references/real file.md>).\n')
        r = self.lint()
        self.assertEqual([(i["code"], i["line"]) for i in r["issues"]],
                         [("broken-link", 17)] + [("stale-path", n) for n in (6, 7, 8, 9, 11, 13, 14)])
        self.assertIn("scripts/no file.py", r["issues"][1]["message"])

    def test_context_and_strongest_reference_per_owner(self):
        d = self.plugin("tools", "1", "alpha", front("alpha") +
                        "A build may justify a " + chr(96) + "scripts/do.py" + chr(96) + " helper.\n"
                        "Run scripts/do.py from the app directory.\n"
                        "python scripts/do.py\n"
                        "Use <skill>/scripts/do.py\n"
                        "Also <plugin-root>/scripts/do.py\n"
                        "Use scripts/check.py from the app directory. Run scripts/local.py here.\n"
                        "A task may need a " + chr(96) + "references/schema.md" + chr(96) + " guide.\n"
                        "Read references/schema.md before running.\n"
                        "Example: run scripts/build.py now.\n")
        r = self.lint("--installed-root", os.path.join(d, "skills"))
        self.assertEqual([i["line"] for i in r["issues"]], [8, 9, 10, 10, 12, 13])
        self.assertIn("app directory", r["issues"][2]["message"])
        self.assertNotIn("app directory", r["issues"][3]["message"])
        self.assertFalse(r.get("notes"))

    def test_documented_examples_are_notes_only(self):
        q = chr(96)
        self.skill("alpha", front("alpha") +
                   "For example, a sample skill can use this layout:\n\n"
                   "~~~text\nother/\n|-- SKILL.md\n|-- references/\n    |-- one.md\n~~~\n\n"
                   f"When using one, read {q}references/one.md{q}.\n"
                   f"- A task may justify a {q}scripts/task.py{q} helper.\n"
                   f"- A skill may need a {q}references/schema.md{q} guide.\n")
        r = self.lint()
        self.assertEqual(r["counts"], {"error": 0, "warning": 0})
        self.assertEqual([n["line"] for n in r["notes"]], [14, 15, 16])
        cli = self.call("--root", self.repo, "--fail-on", "warning")
        self.assertEqual(cli.returncode, 0)
        self.assertIn("path-example", cli.stdout)

    def test_layout_scope_and_commands_stay_strict(self):
        q = chr(96)
        layout = "For example, a skill can contain:\n~~~text\nother/\n|-- scripts/\n    |-- start.py\n~~~\n"
        self.skill("alpha", front("alpha") + layout +
                   f"Run {q}python scripts/start.py{q} and read {q}references/start.py{q}.\n\n"
                   f"Use {q}scripts/other.py{q}.\n" + layout +
                   f"Use <skill>/scripts/start.py.\n")
        self.assertEqual([i["line"] for i in self.lint()["issues"]], [11, 13, 20])

    def test_sample_tree_stops_at_markdown_block_boundaries(self):
        layout = ("For example, a skill can contain:\n~~~text\nother/\n|-- references/\n"
                  "    |-- guide.md\n~~~\nThis sample illustrates the layout.\n")
        use = "Read `references/guide.md`.\n"
        for boundary in ("## Required input\n", "\n## Required input\n", "   # Required\n",
                         "===\n", "   \n", "- ", "> ", "---\n", "~~~text\n"):
            with self.subTest(boundary=boundary):
                before = front("alpha") + layout + boundary
                self.skill("alpha", before + use)
                cli = self.call("--root", self.repo, "--fail-on", "warning", "--json")
                self.assertEqual(cli.returncode, 1, cli.stdout)
                report = json.loads(cli.stdout)
                self.assertEqual([(i["code"], i["line"]) for i in report["issues"]],
                                 [("stale-path", before.count("\n") + 1)])
                self.assertFalse(report.get("notes"))
        self.skill("alpha", front("alpha") + layout + use)
        self.assertEqual([n["code"] for n in self.lint()["notes"]], ["path-example"])

    def test_sample_tree_does_not_treat_setext_titles_as_examples(self):
        layout = ("For example, a skill can contain:\n~~~text\nother/\n|-- references/\n"
                  "    |-- guide.md\n~~~\n")
        before = front("alpha") + layout
        title = "Required input: \x60references/guide.md\x60\n"
        line = before.count("\n") + 1
        args = ("--root", self.repo, "--fail-on", "warning", "--json")
        for underline in ("====\n", "----\n"):
            for continuation in ("", "for this task\n"):
                with self.subTest(underline=underline, continuation=continuation):
                    self.skill("alpha", before + title + continuation + underline)
                    cli = self.call(*args)
                    self.assertEqual(cli.returncode, 1, cli.stdout)
                    report = json.loads(cli.stdout)
                    self.assertEqual([(i["code"], i["line"]) for i in report["issues"]],
                                     [("stale-path", line)])
                    self.assertFalse(report.get("notes"))

        self.skill("alpha", before + "In the sample, read \x60references/guide.md\x60.\n\n----\n")
        cli = self.call(*args)
        self.assertEqual(cli.returncode, 0, cli.stdout)
        report = json.loads(cli.stdout)
        self.assertEqual(report["issues"], [])
        self.assertEqual([(i["code"], i["line"]) for i in report["notes"]],
                         [("path-example", line)])

    def test_cache_case_note_requires_unique_active_registration(self):
        home = self.p("home", ".codex")
        d = self.plugin("tools", "1", "alpha", front("Alpha"))
        folder = os.path.join(d, "skills", "alpha")
        args = ("--codex-home", home)
        snap = self.p("list.json")
        row = dict(name="tools:Alpha", path=os.path.join(folder, "SKILL.md"), enabled=True)

        def scan(*rows):
            self.write(snap, json.dumps(dict(cwd=self.home, skills=rows, errors=[])))
            return self.lint(*args, "--codex-list", snap)

        both = ["name-folder", "name-format"]
        self.assertEqual(self.codes(*args), both)
        for rows in ([], [dict(row, enabled=False)], [dict(row, name="tools:Other")],
                     [row, dict(row, path=self.p("external", "SKILL.md"))]):
            self.assertEqual([i["code"] for i in scan(*rows)["issues"]], both)
        r = scan(row)
        self.assertEqual(r["issues"], [])
        self.assertEqual([n["code"] for n in r["notes"]], ["name-case"])
        self.assertEqual(self.call(*args, "--codex-list", snap, "--fail-on", "warning").returncode, 0)
        for scope, path in (("--root", folder), ("--installed-root", os.path.dirname(folder))):
            self.assertEqual(self.lint(scope, path)["counts"]["error"], 2)
        second = self.plugin("tools", "2", "alpha", front("Alpha"))
        duplicate = dict(row, path=os.path.join(second, "skills", "alpha", "SKILL.md"))
        self.assertCountEqual([i["code"] for i in scan(row, duplicate)["issues"]],
                              both * 2 + ["registered-duplicate"])

    def test_codex_config_paths_and_conflicts(self):
        home = self.p("home", ".codex")
        self.skill("alpha", front("alpha"), os.path.join(home, "skills"))
        real = os.path.join(home, "skills", "alpha", "SKILL.md")
        gone = os.path.join(home, "skills", "gone", "SKILL.md")
        foreign = "/mnt/c/old/SKILL.md" if os.name == "nt" else r"C:\old\SKILL.md"
        config = os.path.join(home, "config.toml")

        def entry(path, enabled):
            return f"[[skills.config]]\npath = {json.dumps(path)}\nenabled = {str(enabled).lower()}\n"

        self.write(config, 'private_value = "never-echo-this"\n[[skills.config]]\nname = "app:alpha"\nenabled = false\n'
                   + entry(gone, False) + entry(foreign, False) + entry(real, True)
                   + entry(real, True) + entry(os.path.join(home, "skills", ".", "alpha", "SKILL.md"), False))
        args = "--codex-home", home
        r = self.lint(*args)
        self.assertEqual([i["code"] for i in r["issues"]], ["config-conflict"])
        self.assertCountEqual([n["code"] for n in r["notes"]], ["config-missing", "config-foreign", "config-duplicate"])
        self.assertNotIn("never-echo-this", json.dumps(r))
        self.write(config, entry(gone, True))
        self.assertEqual(self.codes(*args), ["config-missing"])
        self.assertEqual(self.call(*args, "--fail-on", "warning").returncode, 1)
        self.assertEqual(self.codes("--installed-root", os.path.dirname(os.path.dirname(real))), [])
        self.write(config, 'private_value = "never-echo-this')
        failed = self.call(*args, "--json", "--fail-on", "never")
        self.assertEqual((failed.returncode, failed.stdout), (2, ""))
        self.assertNotIn("never-echo-this", failed.stderr)

    def test_command_inputs_outputs_and_labeled_sentences(self):
        self.write(self.p("repo", "alpha", "scripts", "build.py"), "")
        self.skill("alpha", front("alpha") +
                   'python3 -I -X utf8 "scripts/some job (2).py"\n'
                   'python scripts/build.py --out "assets/report.png" --output ./assets/gone.png\n'
                   'python "scripts/build.py" --config "references/required file.json"\n'
                   'Example: scripts/demo.py. Required: scripts/check.py.\n'
                   'Examples: scripts/sample.py and scripts/stub.py\n'
                   'Run "scripts/helper.py" from the app directory.\n'
                   'Example: `python scripts/first.py`.\n'
                   'Example: scripts/unused.py; then run scripts/last.py.\n')
        r = self.lint()
        self.assertEqual([(i["line"], i["message"].split(": ")[-1]) for i in r["issues"]],
                         [(5, "scripts/some job (2).py"), (7, "references/required file.json"),
                          (8, "scripts/check.py"), (10, "scripts/helper.py"),
                          (11, "scripts/first.py"), (12, "scripts/last.py")])

    def test_shared_assets_do_not_mask_local_paths(self):
        d = self.plugin("tools", "1", "alpha", front("alpha") +
                        "Run assets/common.js\nRun assets/absent.js\n"
                        "Use ./assets/common.js\n"
                        "Use <plugin-root>/scripts/check.py\n"
                        "Run scripts/check.py from the skill directory.\n")
        for path in ("assets/common.js", "scripts/check.py"):
            self.write(os.path.join(d, path), "")
        r = self.lint("--installed-root", os.path.join(d, "skills"))
        self.assertEqual([i["line"] for i in r["issues"]], [6, 7, 9])

    def test_codex_config_rejects_ignored_selectors_before_path_checks(self):
        home = self.p("home", ".codex")
        self.skill("alpha", front("alpha"), os.path.join(home, "skills"))
        path = json.dumps(os.path.join(home, "skills", "alpha", "SKILL.md"))
        config = os.path.join(home, "config.toml")
        mixed = f'[[skills.config]]\npath = {path}\nname = "alpha"\nenabled = false\n'
        self.write(config, mixed)
        self.assertEqual(self.codes("--codex-home", home), ["config-invalid"])
        self.write(config, mixed + f'[[skills.config]]\npath = {path}\nenabled = true\n')
        cli = self.call("--codex-home", home, "--fail-on", "warning", "--json")
        self.assertEqual(cli.returncode, 1, cli.stdout)
        report = json.loads(cli.stdout)
        self.assertEqual([i["code"] for i in report["issues"]], ["config-invalid"])
        self.assertIn("entry 1", report["issues"][0]["message"])
        self.assertFalse(report.get("notes"))
        self.write(config, '[[skills.config]]\nenabled = false\n'
                   '[[skills.config]]\nname = "   "\nenabled = false\n'
                   '[[skills.config]]\nname = "alpha"\nenabled = "false"\n'
                   '[[skills.config]]\nname = "app:alpha"\nenabled = false\n')
        self.assertEqual(self.codes("--codex-home", home), ["config-invalid"] * 3)

    def test_config_skips_indirect_paths_but_checks_repeated_settings(self):
        home = self.p("home", ".codex")
        self.skill("alpha", front("alpha"), os.path.join(home, "skills"))
        self.write(os.path.join(home, "config.toml"),
                   '[[skills.config]]\npath = "skills/test/SKILL.md"\nenabled = false\n'
                   '[[skills.config]]\npath = "skills/test/SKILL.md"\nenabled = true\n'
                   '[[skills.config]]\npath = "//server/data/SKILL.md"\nenabled = true\n')
        r = self.lint("--codex-home", home)
        self.assertEqual([i["code"] for i in r["issues"]], ["config-conflict"])
        self.assertEqual([i["code"] for i in r["notes"]], ["config-skipped"] * 2)

    def test_english_summary_and_json_contract(self):
        self.skill("alpha", front("alpha") + "[file](missing.md)")
        r = self.call("--root", self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Skills 1 | Errors 1 | Warnings 0", r.stdout)
        self.assertIn("Missing link target: missing.md", r.stdout)
        self.assertEqual(self.lint()["schema"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
