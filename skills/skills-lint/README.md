# Skills Lint

This local edition of [skills-lint](https://github.com/jha0313/skills_repo) extends the MIT-licensed version 1.0.0. It requires Python 3.11 or later and uses the standard library. Run these examples from the package directory. On Windows, replace `python3` with `python`.

```bash
python3 -I -X utf8 scripts/skills_lint.py --root .
python3 -I -X utf8 scripts/skills_lint.py --root "<repository>" --json --fail-on warning
python3 -I -X utf8 scripts/skills_lint.py --installed-root "<skills-directory>"
python3 -I -X utf8 tests/run_tests.py
```

## Discovery

| Option | Search | Duplicate name |
| --- | --- | --- |
| `--root DIR` | Check DIR itself, then up to five levels below it. Stop at each SKILL.md. Skip nested directory links. | Error |
| `--installed-root DIR` | Inspect direct child packages, including linked installations. Count multiple links to one physical folder once. | Warning |
| `--codex-home DIR` | Inventory one Codex home, including the plugin cache. | Compare within the same plugin version or among non-cache packages. |
| No scope flag | Use installation mode across the default locations below. | Warning |

Repeat `--root` or `--installed-root` to compare related roots. The modes are mutually exclusive. Default locations include the skills folders under the user's `.claude`, `.agents` and Codex homes, plus `.claude/skills` and `.agents/skills` in the working directory. CODEX_HOME overrides the default `~/.codex`. Default discovery excludes plugin caches.

Repository discovery skips hidden directories except `.claude`, `.agents`, `.codex` and `.cursor`. Both repository discovery and Markdown traversal skip `node_modules`, `__pycache__`, `venv`, `test`, `tests`, `fixtures` and `evals`. Markdown traversal also skips hidden and linked subdirectories. Choose trusted local roots. The tool checks target existence, including relative paths outside a package, and does not sandbox filesystem access.

## Codex inventory

```bash
python3 -I -X utf8 scripts/skills_lint.py --codex-home "~/.codex" --json
python3 -I -X utf8 scripts/skills_lint.py --codex-home "~/.codex" --codex-list snapshot.json
```

The scanner checks direct packages in `skills`, `skills/.system` and `plugins/cache/<market>/<plugin>/<version>/skills`. It skips linked directories in the cache hierarchy, including `plugins` and `plugins/cache` themselves. This includes Windows junctions. The standard home also includes `~/.agents/skills`. Alternate homes stay isolated. Check project roots separately. Compare file counts with the intended locations, especially for custom layouts.

The optional snapshot is a local UTF-8 JSON file from a trusted Codex app-server. Request `skills/list` with `{"cwds":["<absolute project path>"],"forceReload":true}`. Save the single entry in `result.data`, the single-entry result, or its JSON-RPC response. Each entry needs an absolute `cwd`, `errors: []`, and a `skills` array (also accepted as `rows` for saved inventories). Keep only `name`, absolute `path` ending in `SKILL.md`, and boolean `enabled` per row. Use the same machine and client for capture and interpretation. The linter reads the file offline and cannot verify its age.

- `registration` is null without a snapshot. With one, match normalized paths, including discovered aliases. Review `unmatched_rows` for paths outside the inventory. A missing match means `unlisted` in this snapshot. Resolve loader errors, duplicate path rows or multiple working directories before retrying an incomplete scan.
- Each item records its source. Cache entries also carry marketplace, plugin and version. `cache_versions` groups repeated plugin and skill pairs across cache folders. `registered-duplicate` flags the same full enabled name across distinct packages. A cached package can have real defects even when unlisted. File errors still affect the exit code.
- For cached packages only, `name-format` and `name-folder` are convention warnings. They become one `name-case` note when a single installation path is enabled under the exact `plugin:name`, that name is unique among enabled snapshot rows, and ASCII lowercasing alone produces the valid folder name. Missing or conflicting registration evidence keeps the warnings. The ordinary repository and installed-root checks retain their strict naming rules. Codex mode lists `disable-model-invocation`, `user-invocable`, `argument-hint` and `when_to_use` under `extensions` without assuming host support. Other unknown fields still warn.
- For simple block-style `agents/openai.yaml`, `allow_implicit_invocation` records the declared policy. False means explicit-only, null means no recognized declaration. `policy-value` flags an unrecognized boolean and `missing-icon` checks local assets in `icon_small` and `icon_large`. This is a limited parser. Confirm complex YAML independently.
- With a snapshot, quoted trigger comparisons use enabled registered names. Without one, they exclude cache copies. Both exclude explicit-only declarations. Registration and trigger overlap cannot establish which skill an agent used.

### Skill settings

Only `--codex-home` reads the selected home's regular `config.toml`. It validates selectors under `[[skills.config]]` and checks file locations only for path entries. It does not resolve names against installed skills. Entry numbers start at one. The check compares normalized paths using host rules and tests local absolute paths for file existence. It never opens the configured target as part of this check.

- `config-missing` and `config-foreign` warn about enabled paths without a file or using the other platform's absolute path syntax. Disabled entries produce notes because an intentional disable can outlive an installation.
- `config-conflict` warns about different enabled flags for one path. `config-duplicate` notes repeated settings. `config-invalid` warns unless an entry has exactly one nonempty string selector (`path` or `name`) and a boolean `enabled`. Invalid entries are excluded from path checks and comparisons.
- `config-skipped` identifies linked configuration files and relative or network paths whose targets were not checked. An absent config is fine. Invalid TOML or an unexpected skills table structure stops the scan with exit 2.

## Rules and limits

| Finding | Interpretation |
| --- | --- |
| `frontmatter-missing`, `frontmatter-unclosed`, `frontmatter-yaml` | Check delimiters, duplicate top-level keys, indentation, quoting and description type. The parser handles a subset of YAML. Confirm unusual syntax with the host parser. |
| `name-missing`, `name-format`, `name-folder` | Require a matching folder name with 1–64 lowercase ASCII letters, digits and single internal hyphens. Repeat `--allow-name NAME` for approved format exceptions. |
| `description-missing`, `description-length`, `compatibility-length` | Require a nonblank description of up to 1,024 characters. Limit top-level compatibility to 500 characters. |
| `broken-link`, `dangling-symlink` | Resolve common Markdown links and reference definitions from their containing document. Check dangling installation links in installation mode. |
| `name-duplicate` | Compare SKILL.md text across locations. Other package contents may differ. |
| `field-unknown` | Warn about fields outside name, description, license, compatibility, metadata and allowed-tools. Individual hosts may accept a different set. |
| `trigger-overlap` | Warn when normalized quoted phrases of 2–40 characters match across names. Semantic overlap and actual activation are outside this check. |
| `stale-path`, `abs-path` | Warn about likely missing local scripts, references, assets and installation paths in SKILL.md, or machine-specific home paths in repository mode. |

For portability, the linter applies YAML 1.2 Core scalar rules to plain descriptions. Quote text such as `"false"` or `"42"` to keep it a string. The Agent Skills reference parser uses StrictYAML, which can read the unquoted forms as strings. Block strings and ordinary descriptions such as `42 examples` remain valid.

A same-named file in another package does not satisfy a local path. Explicit cross-skill references and runtime output paths can require manual review. For packages without a local assets directory, bare asset mentions in prose are ignored. Commands using bare assets can use the same path under their plugin root. Paths in code examples may produce warnings. Link checks skip web URLs, fragments, placeholders and simple extensionless names. Use angle brackets around destinations with spaces or deeply nested parentheses. Link checks do not validate headings. The scanner handles single-line reference definitions inside lists and block quotes. It skips code, comments and CommonMark type 6 HTML blocks such as `<hr>` through the next blank line or container boundary. It implements a subset of Markdown.

Path hints ignore comments, fenced Markdown samples, simple example labels and some output destinations. An explicit plugin-root reference can establish ownership of a bare path. Explicit skill references and Markdown links still resolve locally.

- Common commands in prose or shell and text fences are checked even after an example label. Quoted relative paths can contain spaces and Windows separators. Examples include `python3 -I -X utf8 "scripts/build report.py"` and `node 'scripts/check.mjs'`. This is a heuristic for common command forms and flags. Dynamic paths and full shell syntax are outside its scope.
- `path-example` notes identify likely hypothetical guides and helpers or exact file mentions in the first paragraph after a labeled sample tree. A new heading, list, quote or fence ends that paragraph even without a blank line. For a given owner and path, explicit local references take priority over commands, ordinary prose, working-directory hints and examples, in that order.
- A command scoped to an app or project directory can still produce `stale-path`. Verify the file in the intended project before editing the package.

## Automation

- Exit 0 means no findings reached the threshold. Exit 1 means at least one did. The default `--fail-on error` counts errors. Use `warning` to include warnings or `never` to report without failing on findings.
- Exit 2 covers invalid arguments, a missing or empty explicit scan target, an unreadable directory, or a linked, nonregular or invalid UTF-8 Markdown input. A dangling installation link is a finding. Inspect stderr on failure. Do not parse an incomplete run as a clean JSON report.
- JSON schema 1 retains `schema`, `mode`, `skills`, `invocable`, `desc_chars_invocable`, `roots`, `longest`, `scripts_without_tests`, `trigger_overlaps`, `counts`, `issues` and `items`. Match issue codes and levels instead of localized text. An optional `notes` array carries informational records with `level` set to `info`. These are excluded from `issues`, `counts` and all exit thresholds. Line zero indicates a file-level finding.
- The legacy `invocable` estimate excludes entries marked `disable-model-invocation: true`. It does not consult Codex policy or prove visibility. Description counts include `when_to_use` where present.
- `scripts_without_tests` uses the top-level `tests/` folder and common test filenames in scanned directories, including Python, Go and JavaScript or TypeScript test and spec files. Presence alone does not establish coverage. No tests from inspected packages are executed.

The test suite uses temporary fixtures and isolated home paths. On Windows, tests that require unavailable symlink privileges report a skip.
