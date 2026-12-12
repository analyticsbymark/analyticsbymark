# Obsidian pipeline test and review plan

- Date: 2026-12-11
- POC: Evaluator (test and review); pipeline builder (implementation)
- TL;DR: Baseline is 99 passed, 2 skipped, 0 failed. Use synthetic notes to prove the vault stays unchanged, re-import preserves draft-owned edits, failed promotion rolls back, and drafts stay out of Git and non-preview builds.

## Baseline and current coverage

On `feature-blog-workflow` at `f9e23da`, `uv run pytest -q` ran once: **99 passed, 2 skipped, 0 failed** in 100.04 seconds. Quiet output did not report skip reasons. No Markdown posts were tracked; the posts tree had a tracked `drafts/.meta.yml` containing `draft: true`. `.agents/` was already untracked. The evaluator did not inspect that directory or access the vault.

| Source | What it covers now, and what remains |
| --- | --- |
| `pyproject.toml`, `tests/conftest.py` | Python 3.11+, pytest importlib mode, discovery in `tests` and `website/docs_src`. Use the blog tests' `tmp_path` and `monkeypatch` pattern to isolate paths and environment. |
| `tests/test_blog_agents.py` | Existing top-level posts are checked for metadata, category, dates, slug, hero, author, a single body H1 and local Markdown links. This parametrization skips when there are no top-level posts. Other tests cover agent exports, SEO, sitemap and guard behavior. Wikilinks are outside the link regex. |
| `tests/test_blog_build.py`, `scripts/verify_blog_build.py` | Strict builds with real templates cover exports, metadata, signup forms and cards. The verifier only inspects entries already present, so assert the expected slug separately. |
| `hooks/samples.py`, `scripts/preview_samples.py` | The sample hook accepts `1`, `true`, or `yes`, injects virtual files at priority 100, and can merge authors. It currently replaces matching virtual URIs. The launcher builds both modes but assumes zero normal posts and requires samples. |
| `hooks/blog_agents.py`, `website/mkdocs.yml` | Material enforces allowed categories. Posts can surface in HTML, search, archives, categories, tags, RSS and cards. The agent hook also emits `blog/index.json`, `llms.txt`, raw Markdown and sitemap changes. |
| `.gitignore`, `.github/workflows/build.yml`, `scripts/check_no_dummy_posts.py` | The baseline ignores `website/samples/` but has no pipeline-draft rule. CI syncs frozen dependencies, runs pytest and builds strictly with preview off. Only non-PR `master` runs the production guard, which blocks the sample env, dummy posts and unapproved villain/style combinations. |
| `website/docs/blog-authoring-guide.md`, `website/docs/blog/.authors.yml` | The guide documents normal authoring and strict builds but not this workflow. The public author ID is `abm`. The guide targets 140–160 description characters; the existing pytest check accepts 120–170 inclusive. |

## Targeted tests after implementation

Put CLI and lifecycle cases in the proposed `tests/test_obsidian_import.py`; extend `tests/test_blog_agents.py` for production guards, `tests/test_hero_prompt.py` for draft installs, and exercise the real preview/build path in an isolated integration test. Use `tmp_path` vault and draft fixtures, a controlled clock and a disposable docs tree or checkout. Exercise all three CLI subcommands in at least one subprocess smoke path. Test the default vault path as a value only.

### Import and status

| Case | Fixture and assertions |
| --- | --- |
| Parser and selection | Use a synthetic note with blank lines in the header and `--- ` as its closing delimiter. Cover BOM, CRLF, trailing whitespace on delimiters, quoted and multiline YAML, and a body with its own `---`. No-header scratch notes and missing `status` are skipped; malformed YAML, an unclosed header, duplicate required keys or non-mapping YAML must not produce a draft. Include valid siblings in the same batch; distinguish routine skips from parse errors or conflicts that cause a nonzero exit. Pin how invalid status/category values affect exit codes. |
| CLI paths and dry run | Verify vault precedence: `--vault` > environment > `.env` > default. Use sentinel secrets in `.env` and assert they are not logged. Test a missing/unreadable vault, a vault path with spaces, `--drafts-dir` and `ABM_DRAFTS_DIR` precedence, and `import NOTE ...` selecting only named notes (including a nested path). `import --dry-run` reports intended actions without creating a draft, backup, asset, README or state file. |
| Metadata and filenames | Use both statuses, all five categories, mixed-case and one-item-list category inputs per the builder design, and reject blank, unknown or multi-item categories. Exercise list, comma-separated and single-string tags with leading `#`. Assert defaults and overrides: filename-derived title, kebab-case slug, dates, `authors: [abm]`, hero path, `dummy: false`, `prerequisites: []`, and `TODO(publish)` placeholders for missing description, summary, keywords and key points. A note may supply those enrichment fields. Test `Café Claims 2026.md`, an all-non-ASCII name that slugifies to empty, normalized slug collisions, and invalid explicit slugs. Ignore `.obsidian/`, `.trash/`, other dot-folders and non-Markdown files as note candidates. |
| Hashes, conflicts and backups | A source mtime-only change reports `unchanged` without touching draft or state; a content change with restored mtime refreshes. A refresh keeps local fields the note does not set; a note-set field wins, `created` and slug stay stable, `updated` advances. Changing both source and draft body reports `conflict` without writes, including asset and state writes. `--force` backs up the previous draft bytes before refresh, and an unchanged source never overwrites a local body edit. An interrupted or failed refresh must not advance state past the bytes on disk. |
| Status and lifecycle | With the same vault and draft roots, verify `status` reports newly imported, changed/stale, conflicted, orphaned (renamed or removed source), and published notes, plus multiple readiness blockers. Compare filesystem snapshots to prove `status` never writes. Deleting a local draft and re-importing recreates it with the original slug and import creation date. An unchanged published note reports `published (unchanged)` and creates no draft. A changed published note seeds a new draft with published enrichment without rewriting the published post. |
| Read-only vault | Before and after import, status, successful/refused promotion and forced refresh, compare source paths, bytes, modes and mtimes, including `.obsidian`; ignore access times. Check aliased destination roots and symlinked assets against resolved paths. Use a synthetic unreadable source to check that existing drafts/state are not treated as deleted. |

### Obsidian body and assets

- Check H1 and `<!-- more -->` insertion, a mismatched H1 warning, multiple H1 refusal, and removal of `%%` comments. Markdown examples in fenced or inline code should not be rewritten or treated as live unresolved links.
- Test resolved `[[Note]]`, aliases, and heading links; assert the destination and fragment. Unresolved wikilinks become plain label text with a warning. A link resolvable only to an unpromoted draft must still fail promotion. Unhandled live `[[`, `![[` or `%%` syntax blocks promotion.
- Test copying and rewriting `![[diagram.png]]` and a sized embed with spaces in the filename. Check generated link resolution in preview and after promotion. Missing images and note transclusions produce `TODO(publish)` and block promotion. Check basename ambiguity and symlink targets; never silently select or copy a file outside the vault. Deferred callout, highlight and inline `#tag` syntax stays as written.
- Test `hero_prompt.py --install` writes a draft hero into the draft assets tree, once for the default path and once for the supported override. Nothing goes into docs until promotion. Also exercise the existing public and sample hero paths as controls.

### Promotion and rollback

- **Static refusal and dry run.** Call `promote` by slug and source note name; test unknown or ambiguous names and a stale source hash. Parameterize non-ready or missing status, `tags: [test]`, each generated `TODO(publish)` marker (front matter, one list member and body), invalid categories/dates/slug/authors, description length (119/120/170/171 plus blank), missing hero, invalid enrichment, H1 count, broken final-location links, dummy status, and unapproved villain/style. Seed several defects at once and check that applicable blockers are listed together. `--dry-run` runs only static checks and leaves draft, state, assets and docs byte-identical.
- **Collision and update.** Refuse an unrelated occupied destination, duplicate published slug under another filename, or an asset collision outside the note's own update. A state-linked update may replace only its own public files. Test both new publication and update; assert dates, resulting canonical URL, and RSS metadata, including the prior URL behavior on update. Render the approve/publish fixture in the strict build, rather than relying on successful file copying.
- **Runner and failure paths.** Verify order: production guard, pytest, strict MkDocs build. `--skip-tests` skips pytest only; guard and strict build still run. Even when both preview toggles are set in the caller, all validation subprocesses run with both unset. Independently fail each stage, time out the build, and inject a write error after copying an asset. For both first publish and a linked update, compare before/after snapshots: remove every new public file, restore overwritten post and asset bytes, keep the draft and its assets, and leave state and Git HEAD/index unchanged. Include unrelated public files as controls; no later check runs after a failure.
- **Success.** Set the clock to a day different from import. Confirm both date fields use the promotion day, `status` is stripped, post and required assets exist in docs, the `published` state matches the post, and the draft Markdown is deleted only after validation succeeds. The command prints a `git add` hint but never runs it; Git HEAD/index and the vault stay unchanged. An immediate repeat cannot create a duplicate.

### Preview, Git and CI

- Seed a public post, a sample and two distinguishable drafts (`draft` with placeholders and `ready` but unpromoted). Check neither flag, each flag alone, and both flags together. Direct `ABM_DRAFTS=1` and `preview_samples.py serve --drafts` must agree on draft visibility; only the latter also enables samples. Test `ABM_DRAFTS_DIR` without the flag, false values, empty folders and a drafts-only preview without a sample folder. A state-linked update may shadow its own public post in preview only, with a log; unrelated collisions must not silently replace posts or assets. Preview never writes into docs.
- With drafts still present, run strict builds with both flags unset, first into a fresh output and then into a previously used preview output without `--dirty`. Assert draft-only slugs, body markers and assets are absent from paths and contents: HTML, raw Markdown, blog JSON, `llms.txt`, search JSON, RSS, archive/category/tag pages, social cards, sitemap and decompressed sitemap. Assert public content remains and a shadowed update reverts to the public version. Repeat in a CI-like checkout with no local drafts or vault mount.
- Verify `website/drafts/` is ignored, including posts, assets, backups and `.import_state.json`, and absent from the index. Promoted Markdown and assets must not be swallowed by ignore rules. The tracked `website/docs/blog/posts/drafts/.meta.yml` stays byte-identical and unused. Test the production guard with `ABM_DRAFTS` set (including `0` if, like `ABM_SAMPLES`, the guard rejects any nonempty value), and with `TODO(publish)` separately in public front matter and prose. Review the UAT path separately because it does not run the production guard.
- In the strict build after promotion, require the exact promoted slug and canonical URL in the expected HTML, raw Markdown and agent exports, a working hero and social card, and absence of the remaining unpromoted draft. Run the build verifier and follow the updated authoring guide once using the synthetic fixture.

## Final commands

Run after handoff from the repo root in a disposable checkout; `$fixture_vault` points only to synthetic notes. Unset inherited preview flags and draft-path overrides for the default-layout smoke run. Run the dry-run promotion on a complete fixture to expect success, and on a stale or incomplete fixture to expect refusal.

```bash
unset ABM_SAMPLES ABM_DRAFTS ABM_DRAFTS_DIR
uv sync --frozen
uv run pytest -q tests/test_obsidian_import.py tests/test_blog_agents.py tests/test_blog_build.py tests/test_hero_prompt.py
uv run pytest -q -rs
export ABM_OBSIDIAN_VAULT="$fixture_vault"
uv run python scripts/obsidian_import.py import --dry-run
uv run python scripts/obsidian_import.py import
uv run python scripts/obsidian_import.py status
uv run python scripts/obsidian_import.py promote "$fixture_slug" --dry-run
git check-ignore -v -- "website/drafts/posts/$fixture_slug.md" website/drafts/.import_state.json
git ls-files -- website/drafts website/docs/blog/posts
```

Run the preview build before promotion and compare its outputs with a normal build. Stop the manual preview server after checking it. For the final smoke run, promote without `--skip-tests`.

```bash
preview_dir="$(mktemp -d)"
site_dir="$(mktemp -d)"
ABM_DRAFTS=1 uv run mkdocs build --strict -f website/mkdocs.yml --site-dir "$preview_dir"
uv run python scripts/preview_samples.py serve --drafts
uv run python scripts/obsidian_import.py promote "$fixture_slug"
uv run pytest -v
uv run python scripts/check_no_dummy_posts.py
uv run mkdocs build --strict -f website/mkdocs.yml --site-dir "$site_dir"
uv run python scripts/verify_blog_build.py "$site_dir"
git status --short --branch
git diff --check
git diff --cached --check
```

Run `preview_samples.py check --skip-tests` with a sample fixture only after its normal-build assertion handles existing public posts. Compare identities and markers rather than raw counts. Do not run a publishing workflow.

## Response to builder plan

### Decisions for this implementation

1. Promotion sets **both** `date.created` and `date.updated` to the promotion day. Do not add `--keep-date`. This supersedes the builder’s proposed exception for updates: since Material uses the creation date in the URL, a later re-promotion can move a public post. The update behavior needs an explicit old-URL policy before release; do not silently claim stable URLs.
2. Fill `summary`, `keywords` and `key_points` in the local draft by default. The Obsidian note may set them and wins for keys it supplies on refresh. Document that ownership rule and make overrides visible in the import report.
3. A `test` tag blocks promotion. Check the normalized tag (including a stripped leading `#` and case-insensitive comparison); do not block unrelated tags such as `testing`.
4. Defer callout and `==highlight==` conversion. Preserve source syntax and document the v1 rendering.
5. Leave `website/docs/blog/posts/drafts/` and its tracked `.meta.yml` alone. The pipeline uses `website/drafts/` exclusively by default.
6. Delete the draft Markdown after successful promotion. Keep it on any failure. Define which draft assets and backups stay local and ensure retained files do not shadow public assets on the next preview.

### Risks and gaps to close

- **Rollback must cover state and assets.** Specify the success commit point: the CLI must not report success if writing `published` or deleting the draft fails. Snapshot overwritten assets as well as the post; a cleanup failure must leave a recoverable state. Fake-runner tests prove rollback for handled errors, not power loss, `SIGKILL`, or concurrent writers. Document the process model and recovery steps; do not claim crash-atomic promotion without a journal or equivalent. Keep backups under the ignored draft root.
- **State promises need state fields.** The proposed JSON example does not store `date.created` for deleted-draft recovery or the published file identity needed to authorize replacement. Specify both. Define whether draft body hashes cover source or rendered Markdown (use stored rendered bytes for local-edit detection). Specify `status` and `promote` access to an overridden drafts root, the env-vs-flag precedence, and whether state from one vault can be reused with another. A relative path alone must not authorize replacing an unrelated post from a different vault.
- **Resolve conflicting contracts.** The original author contract says one exact category; the builder accepts case variants and a one-item list. The matrix tests the builder’s normalization, but confirm that change before documenting it. Also pin `import` exit statuses for semantic skips, explicit slug changes after first import, and duplicate attachment basenames. Resolve links against the final public tree plus only the assets being promoted, not other draft files. Validate explicit slugs and paths before creating any file. Keep the MkDocs YAML read safe; do not execute Python-tag constructors to obtain the allowlist.
- **Preview and CI need explicit boundaries.** Author and asset merging can replace existing public definitions as well as posts; permit shadowing for a known update, not by glob order. A gitignore rule does not prevent force-add, and UAT skips the production guard, so check the tracked tree/index with test fixtures regardless of flags. The launcher’s zero-public-post assertion already fails after publication; fix it before making `preview_samples.py check` a required acceptance command.
- **Keep v1 proportionate.** Reuse one candidate-validation contract for `status`, `promote` and publish tests where practical. Avoid duplicating the same rules in three implementations or adding date switches, automatic rename recovery or broad edit merging. Keep subprocess checks in the real CLI, use a fake runner for fault cases, and run one real end-to-end promotion. WSL/iCloud hydration and watcher behavior cannot be guaranteed by temp fixtures; simulate read failures and treat live reload as manual smoke coverage only if promised.
