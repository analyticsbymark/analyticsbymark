# Obsidian → draft → published post pipeline: plan

- **Date:** 2026-12-11
- **POC:** Mark Cooper (owner), AdaL (builder)
- **Branch:** `feature-blog-workflow`
- **Status:** planning only. No code written yet.

**TL;DR.** One new script, `scripts/obsidian_import.py`, with `import`, `status` and `promote` subcommands. It reads the vault without writing to it and turns each note that opts in (it has a `status:` field) into a full blog post in a new gitignored folder, `website/drafts/`. That folder has the same layout as `website/samples/`. The existing `hooks/samples.py` is generalised so `ABM_DRAFTS=1` adds drafts to a preview the same way `ABM_SAMPLES=1` adds samples. `promote` checks the draft, moves it into `website/docs/blog/posts/`, runs the guard, pytest and a strict build, and rolls back if any of them fail. It never touches git. Re-importing follows one rule: **the note wins for every key it sets and for the body; the draft keeps everything else.** If you have edited a draft's body locally, re-importing refuses to overwrite it unless you pass `--force`, which saves a backup first.

---

## 1. What exists today (findings)

| Piece | What it does | What it means for this plan |
|---|---|---|
| `hooks/samples.py` | When `ABM_SAMPLES=1`, adds `website/samples/posts/*.md` as `blog/posts/<name>` and `website/samples/assets/**` as `assets/**`, and merges `authors.yml`. Without the variable it does nothing. | This is the pattern for previewing drafts. Generalise it to two sources rather than building a second hook. |
| `website/samples/` | Gitignored (`.gitignore`: `website/samples/`) and holds fictional `dummy: true` posts. | Drafts are real posts (`dummy: false`), so they get their own gitignored folder with the same layout. Mixing them in would break `preview_samples.py check`'s assumption that everything in there is a sample. |
| `scripts/preview_samples.py` | `serve` and `check`. `run()` strips `ABM_SAMPLES` from the environment. `check` builds with samples off and on, runs pytest, runs the guard and checks git tracking. | Needs `ABM_DRAFTS` stripped as well, plus a `serve --drafts` option. |
| `scripts/check_no_dummy_posts.py` | Production guard that runs on `master` in CI. It blocks when `ABM_SAMPLES` is set, when any post under `blog/posts/` (searched recursively) has `dummy: true`, or when a villain or style isn't approved. It only parses files that start with `---\n`. | Extend it: also block when `ABM_DRAFTS` is set and when a post contains a `TODO(publish)` placeholder. |
| `tests/test_blog_agents.py::test_post_front_matter` | Runs on every top-level `website/docs/blog/posts/*.md` and requires: the keys `date, categories, tags, slug, description, keywords, summary, key_points, prerequisites, image, dummy, authors`; a description of **120–170 chars**; ≥2 keywords; 3–5 key points; 0–3 prerequisites; a kebab-case slug; ISO dates; exactly one allowed category; the **image file existing** under `website/docs/`; **exactly one H1**; authors listed in `.authors.yml`; and every relative link resolving. | This is the real bar for publishing. `promote` repeats these as readable pre-checks, then runs pytest as the final word. |
| `website/mkdocs.yml` | `categories_allowed` lists the 5 categories, the hooks are already registered, and the RSS plugin uses `date.created/updated`. The file contains `!!python/...` tags, so a plain `yaml.safe_load` fails on it. | Read `categories_allowed` with a SafeLoader that ignores `python/` tags, so the list is never duplicated. No change to `mkdocs.yml` is needed. |
| `scripts/hero_prompt.py` | Builds the hero prompt. `--install` writes a 1200×630 WebP to `website/samples/assets/...` if the post is `dummy`, otherwise to `website/docs/<image>`. | Small change: posts under `website/drafts/` install into `website/drafts/assets/<image>`, so a draft's hero never lands in the tracked docs tree before promote. |
| `website/docs/blog/.authors.yml` | The only author is `abm`. | Default `authors: [abm]`. |
| `website/docs/blog/posts/drafts/.meta.yml` | Tracked and contains `draft: true` (Material's draft folder). It holds no posts. | Not used: files there would be **tracked by git**, which is the accident we're trying to prevent. Left untouched (see open questions). |
| CI (`build.yml`) | `pytest -v` on every push and PR, then the guard (master only), then `mkdocs build --strict`. | Gitignored drafts can't reach CI. The guard and test additions are a second line of defence. |
| Real vault | `ABM Blog Post/` contains `.obsidian/` and `ABM Blog Post Test.md`. The note has blank lines in its frontmatter and `--- ` (with a trailing space) as its closing line. | The parser must accept this; it's a test case. |

---

## 2. Approach

```
Obsidian vault (read-only)
   │  scripts/obsidian_import.py import
   ▼
website/drafts/            (gitignored, same layout as website/samples/)
   posts/<slug>.md         full blog front matter + placeholders
   assets/images/blog/<slug>.webp, assets/images/blog/<slug>/<img>
   .import_state.json      hashes and provenance per note
   │  ABM_DRAFTS=1 → hooks/samples.py injects into preview
   │  scripts/obsidian_import.py promote <slug>
   ▼
website/docs/blog/posts/<slug>.md  (+ assets)  →  user runs git add / commit / push
```

Principles: reuse the samples hook and the guard, keep everything in one script built from small pure functions so it's easy to test, and never write anywhere except `website/drafts/` (on import) and `website/docs/{blog/posts,assets/images/blog}` (on promote).

---

## 3. CLI shape

```bash
uv run python scripts/obsidian_import.py import  [--vault PATH] [--drafts-dir PATH] [--dry-run] [--force] [NOTE ...]
uv run python scripts/obsidian_import.py status  [--vault PATH]
uv run python scripts/obsidian_import.py promote SLUG|"Note name.md" [--dry-run] [--skip-tests]

# preview (existing script, new flag)
uv run python scripts/preview_samples.py serve --drafts     # drafts + samples
ABM_DRAFTS=1 uv run mkdocs serve -f website/mkdocs.yml       # drafts only
```

- **`import`**: scans the vault and creates or refreshes drafts. It prints one line per note: `created`, `updated`, `unchanged`, `conflict`, `skipped: <reason>` or `published (unchanged)`. `--dry-run` writes nothing. `--force` overwrites conflicts after saving a backup. Optional `NOTE` arguments limit the run to specific notes. The exit code is non-zero if any note conflicts or fails to parse, so problems are obvious.
- **`status`**: read-only. Shows each note's state compared with its draft and published post, plus the list of things still blocking `promote` (for example: `status is draft`, `3 placeholders`, `description 37 chars (need 120–170)`, `hero image missing`).
- **`promote`**: see §7. `--dry-run` runs only the static checks. `--skip-tests` skips pytest but **still runs** the guard and the strict build (same idea as `preview_samples.py check --skip-tests`).
- **Vault path precedence:** `--vault` > env `ABM_OBSIDIAN_VAULT` > `.env` key `ABM_OBSIDIAN_VAULT` (via `python-dotenv`, which is already a dependency; only that one key is read) > default `/mnt/c/Users/markc/iCloudDrive/iCloud~md~obsidian/ABM Blog Post/`. A missing vault gives a clear error. Add `ABM_OBSIDIAN_VAULT=` to `.env.example`.

---

## 4. Drafts folder

`website/drafts/` is added to `.gitignore` next to `website/samples/`, with the same layout so the hook handles both:

- `posts/<slug>.md`: filename = slug, so it has no spaces even when the note's name does
- `assets/images/blog/<slug>.webp`: hero image (installed with `hero_prompt.py --install`)
- `assets/images/blog/<slug>/<file>`: images embedded in the note, copied from the vault
- `.import_state.json`: provenance (see §6)
- `README.md`: written on first import, explaining what the folder is (like `website/samples/README.md`)

The drafts directory can be overridden with `--drafts-dir` or env `ABM_DRAFTS_DIR`. The hook reads the same env var, which keeps tests isolated.

---

## 5. Front matter mapping

**Parsing the note.** Strip a BOM and normalise CRLF to LF. Front matter only exists if the file's first line is `---` (trailing whitespace allowed). It runs to the next line that is `---` plus optional trailing whitespace, which handles `--- `. Blank lines inside are fine for `yaml.safe_load`. Invalid YAML means the note is reported and skipped.

| Note (author-facing) | Draft / published key | Rule / default |
|---|---|---|
| `status: draft\|ready` (required) | *draft only*, removed on promote | Missing or any other value: note skipped with a message. Only `ready` can be promoted. |
| `category: X` (required) | `categories: [X]` | Must match `categories_allowed` from `mkdocs.yml`, ignoring case, and is written in its canonical form. A one-item list is also accepted. Missing or invalid: note skipped with the allowed list shown, because a wrong category would also fail the preview build. |
| `tags` (optional) | `tags` | Accepts a list, a comma-separated string or a single string, and strips a leading `#`. Default `[]`. |
| `title` (optional) | `title` + body H1 | Default: filename without `.md`. |
| `description` (optional at import) | `description` | Placeholder if missing. Promote requires 120–170 chars. |
| *(none)* | `slug` | Kebab case of the title (NFKD → ASCII, lowercase, runs of non-alphanumerics → `-`). Set once and kept afterwards, so the URL doesn't change when the title does. A note may set `slug:` explicitly. If the slug is empty or two notes share it, the later note is skipped. |
| *(none)* | `date.created`, `date.updated` | Today at first import. A re-import that changes content sets `updated` to today. Promote sets both to the publish date on first publication (see open question 1). |
| *(none)* | `authors: [abm]` | Default author from `.authors.yml`. |
| *(none)* | `image: assets/images/blog/<slug>.webp` | The path is written straight away. The file must exist before promote. |
| *(none)* | `summary` | `"TODO(publish): two or three factual sentences for agents."` |
| *(none)* | `keywords` | `["TODO(publish): primary keyword", "TODO(publish): secondary keyword"]` |
| *(none)* | `key_points` | Three `"TODO(publish): concrete takeaway"` items |
| *(none)* | `prerequisites` | `[]` (valid as it is) |
| *(none)* | `dummy: false` | Required key. Promote refuses `true`. |
| optional full keys (`summary`, `keywords`, `key_points`, `prerequisites`, `villain`, `series`, `series_part`, `series_total`, `start_here`, `slug`) | same | If the note sets one, it's passed through and the note wins. Any other key (`aliases`, `created`, plugin keys and so on) is ignored, with a notice. |

Placeholders all use the marker `TODO(publish)`, so they're easy to find and the guard can search for one string. They're valid YAML of the right type, so the preview build passes while they're still there.

**Body conversion** (decided and documented in the guide):

| Obsidian syntax | Behaviour |
|---|---|
| No H1 | Insert `# {title}`. If the body has an H1 that differs from `title`, warn. More than one H1 is reported by `status` and blocks promote. |
| No `<!-- more -->` | Insert it after the first paragraph so the blog index shows an excerpt. |
| `![[img.png]]`, `![[img.png\|300]]` | Find the file by name anywhere in the vault (Obsidian's own rule) and copy it to `drafts/assets/images/blog/<slug>/`. Rewrite to `![img](../../assets/images/blog/<slug>/img.png)`, adding `{ width="300" }` when a size is given. If the file isn't found, leave a `TODO(publish): missing image img.png` marker, which blocks promote. |
| `![[Other note]]` (transclusion) | Not supported. Replaced with a `TODO(publish)` marker. |
| `[[Note]]`, `[[Note\|alias]]`, `[[Note#Heading]]` | If `Note` is another imported or published post, link to `<slug>.md` (both live in `blog/posts/`, so the relative link is valid in preview and production). Otherwise convert it to plain text (the alias or the note name) and warn. This keeps the strict build free of broken links. |
| `%% comment %%` | Removed. |
| Callouts `> [!note]`, `==highlight==`, inline `#tags` | Left as they are: they render as a blockquote, literal `==` and text. See open question 4. |
| Notes with no front matter | **Skipped** and listed as `skipped: no front matter (add status: and category:)`. Having a `status:` is how a note opts in, so scratch notes in the vault are never imported. |
| `.obsidian/`, `.trash/`, any dot-folder, non-`.md` files | Ignored. Subfolders are scanned recursively. Spaces in filenames are fine, because the draft filename is the slug. |

---

## 6. Change detection and overwrite rule

`website/drafts/.import_state.json` is keyed by the note's path relative to the vault:

```json
{"ABM Blog Post Test.md": {"slug": "abm-blog-post-test", "source_sha256": "…",
  "body_sha256": "…", "imported": "2026-12-11", "published": null}}
```

Content hashes are used, not modification times, because iCloud and WSL timestamps aren't reliable.

**The rule:** *the note owns the body and every key it sets; the draft owns every other key.*

| Situation | Action |
|---|---|
| New note | Create the draft. |
| Note's hash unchanged | `unchanged`, nothing written. Edits you made to the draft's enrichment keys are untouched. |
| Note changed, draft body unchanged since the last import | Refresh: new body and note-set keys. Keep the draft-owned keys (summary, keywords, key points, image, slug, `date.created` and so on). `date.updated` = today. |
| Note changed **and** draft body edited locally (draft body hash ≠ `body_sha256`) | `conflict`: nothing written. The message says to move the prose edits into Obsidian, or run `--force`, which saves `posts/<slug>.md.bak-YYYYMMDD-HHMMSS` and then refreshes. |
| Draft file deleted by the user, state entry still there | Recreated, with the state entry's `slug` and `date.created` kept. |
| Already published (`published` set) and note unchanged | `published (unchanged)`. No draft is recreated, so the preview doesn't show a duplicate. |
| Already published and note changed | Recreate the draft **using the published post's front matter** for the draft-owned keys, so the enrichment carries over, and mark it as an update. Promoting it replaces the published post, keeping `date.created` and setting `updated` = today. |
| Note renamed or removed in the vault | `status` reports the orphaned draft. It isn't deleted automatically. |

So the expected workflow, writing prose in Obsidian and filling in metadata in the draft, never produces a conflict. A conflict only happens when the body was edited in two places.

---

## 7. Promote checks

`promote` collects **all** problems and lists them together instead of stopping at the first one. In order:

1. **Draft found** (by slug or by note name). **Up to date**: if the note's hash differs from the state file, refuse with "re-run import first".
2. **`status: ready`**.
3. **No placeholders**: no `TODO(publish)` in the front matter or body, and no leftover Obsidian syntax (`[[`, `![[`, `%%`).
4. **Category**: exactly one, within `categories_allowed`.
5. **Front matter rules from `test_post_front_matter`** as readable messages: required keys, description 120–170 chars, ≥2 non-empty keywords, 3–5 key points, ≤3 prerequisites, slug regex, ISO dates, authors in `.authors.yml`, exactly one H1 outside code, `dummy` is false, the hero image exists (in the drafts or docs assets), and every relative link resolves *from the final location*.
6. **Slug collision**: if a different post already uses `blog/posts/<slug>.md`, refuse. Replacing is only allowed when the state file links that post to this note (the update path in §6).
7. **Villain/style**: run `check_no_dummy_posts.villain_problems` on the draft.

If all of that passes (and it isn't `--dry-run`): write `website/docs/blog/posts/<slug>.md` with the draft-only keys (`status`) removed and the dates set, and copy its assets into `website/docs/assets/images/blog/`. Then run:

- `python scripts/check_no_dummy_posts.py` (with `ABM_SAMPLES` and `ABM_DRAFTS` removed from the environment)
- `uv run pytest -q` (unless `--skip-tests`)
- `uv run mkdocs build --strict -f website/mkdocs.yml -d <tmp>` (environment cleaned the same way, with a timeout as in `preview_samples.py`)

If any of them fail, **roll back**: delete or restore the files just written and leave the draft where it was. On success, delete the draft, set `published` in the state file, and print the exact `git add …` command. Nothing is committed or pushed.

The heavy checks are passed in as a function, so unit tests can swap in a fake runner without starting subprocesses.

---

## 8. Preview integration (with no leaks)

- **`hooks/samples.py`**: generalise to a small list of sources, `[("ABM_SAMPLES", website/samples), ("ABM_DRAFTS", ABM_DRAFTS_DIR or website/drafts)]`. `on_files` and `on_config` loop over the enabled sources with the same copy logic as now. Each source logs its own "Do not deploy this build" line. If a draft has the same name as a published post, it replaces that post in the preview, which is the point of previewing an update, and a log line says so. With neither variable set, the hook still does nothing.
- **How leaks are prevented** (several layers):
  1. `website/drafts/` is gitignored, so CI never has the files.
  2. The hook needs `ABM_DRAFTS=1`.
  3. The guard blocks when `ABM_DRAFTS` is set.
  4. The guard and `test_post_front_matter` reject `TODO(publish)` in tracked posts.
  5. `preview_samples.py run()` removes `ABM_DRAFTS` along with `ABM_SAMPLES`, and `check` adds "drafts not tracked by git" and "guard blocks ABM_DRAFTS" checks.
- **`preview_samples.py serve --drafts`** sets `ABM_DRAFTS=1` in addition to `ABM_SAMPLES=1`.

---

## 9. Files to add or change

| File | Change |
|---|---|
| `scripts/obsidian_import.py` | **New.** Parse, map, convert, state, `import`/`status`/`promote`. Pure functions with paths passed in, and a small CLI. |
| `tests/test_obsidian_import.py` | **New.** See §11. |
| `hooks/samples.py` | Generalise to samples + drafts (about 20 lines changed). Update the docstring. |
| `scripts/preview_samples.py` | Strip `ABM_DRAFTS`; `serve --drafts`; two more `check` lines. |
| `scripts/check_no_dummy_posts.py` | Block `ABM_DRAFTS`; block `TODO(publish)` in posts. |
| `scripts/hero_prompt.py` | Posts under the drafts dir install into `website/drafts/assets/<image>`. |
| `tests/test_blog_agents.py` | Guard tests for `ABM_DRAFTS` and placeholders. `test_post_front_matter` asserts no `TODO(publish)`. |
| `tests/test_hero_prompt.py` | One test for the drafts output path. |
| `.gitignore` | Add `website/drafts/`. |
| `.env.example` | Add `ABM_OBSIDIAN_VAULT=`. |
| `website/docs/blog-authoring-guide.md` | New short section, "From Obsidian to a published post": the note's front matter, the import, filling in placeholders and the hero, preview, promote, then git. Includes the Obsidian syntax table in brief. |
| `README.md` *(optional, one line)* | Point "Write a new blog post" at the guide section. |

No change to `mkdocs.yml` or CI.

---

## 10. Risks and assumptions

- **iCloud Files On-Demand:** a note that hasn't been downloaded can fail to read or read as empty. Report it as `skipped: unreadable` and never treat it as a deletion.
- **The vault must stay read-only.** The script opens the vault only with `read_text`/`read_bytes` and `shutil.copyfile` *from* it. Its write helpers refuse any destination outside the drafts and docs directories (tested).
- **`.env` contains secrets.** Only `ABM_OBSIDIAN_VAULT` is read, and values are never printed.
- The real test note's 37-char description is far below 120, so promoting it is *expected* to be refused. That's a useful first end-to-end check.
- A preview build fails if a draft's category is invalid. That's why import skips such notes rather than writing them.
- Material's `draft: true` folder (`blog/posts/drafts/`) isn't used. Someone putting files there would get them committed, though not built.
- Assumed: one author (`abm`), WebP heroes made with `hero_prompt.py`, and published posts at the top level of `blog/posts/` (which is what `test_post_front_matter` globs).

---

## 11. Done criteria and validation

**Tests** (`tests/test_obsidian_import.py`, using a tmp vault, tmp drafts and a tmp docs dir):
- Parses the real note's shape (blank lines, `--- ` with a trailing space, BOM, CRLF). Skips a note with no front matter. Invalid YAML gives a clear skip.
- Ignores `.obsidian/`. A filename with spaces produces a kebab slug. Defaults: title from the filename, dates, author, image path, placeholders.
- Category normalisation and refusal. Tag forms.
- Wikilinks (resolved and plain), embedded images (copied, missing → marker), `%%` comments removed, H1 and `<!-- more -->` inserted.
- Re-import: unchanged → no write. Changed with an untouched body → refreshed with enrichment kept. Locally edited body → conflict and file unchanged. `--force` → `.bak` plus a refresh. A published note that changes → the draft is seeded from the published post.
- **The vault is unchanged**: compare a hash and mtime snapshot before and after `import` and `promote`.
- Promote refusals (each has a readable message): not ready, placeholders, bad category, description length, missing hero, multiple H1s, broken link, slug collision, note changed since import. Success moves the file, strips `status`, sets the dates and prints the `git add` hint. When the fake check runner fails, everything is rolled back.
- Hook: `ABM_DRAFTS=1` with `ABM_DRAFTS_DIR=tmp` adds the draft. Unset, it adds nothing. Guard blocks `ABM_DRAFTS` and `TODO(publish)`.

**Commands** (all must pass):
```bash
uv run pytest -q
uv run python scripts/obsidian_import.py import --dry-run
uv run python scripts/obsidian_import.py import && uv run python scripts/obsidian_import.py status
git check-ignore website/drafts/posts/abm-blog-post-test.md          # ignored
ABM_DRAFTS=1 uv run mkdocs build --strict -f website/mkdocs.yml -d /tmp/abm-drafts   # draft in blog/index.json
uv run mkdocs build --strict -f website/mkdocs.yml -d /tmp/abm-clean                 # draft absent
uv run python scripts/preview_samples.py check
uv run python scripts/obsidian_import.py promote abm-blog-post-test --dry-run        # expected refusal, listing reasons
# vault untouched:
find "$VAULT" -type f -not -path '*/.obsidian/*' -exec sha256sum {} + | sort > before   # …run import…, compare after
```
Done means: all of the above pass, the test note appears styled in `preview_samples.py serve --drafts`, `git status` shows no drafts, and the guide section is written.

---

## 12. Open questions

1. **Publish date:** should `promote` reset `date.created` to the day of publishing (recommended, because the URL and RSS use it and the guide calls it "first publication date") or keep the import date? Suggested default: reset, with `--keep-date` to keep the import date.
2. **Where enrichment gets written:** the plan expects summary, keywords and key points to be filled in the *draft* (the note can optionally set them too). Is that how you'd like to work, or would you rather do everything in Obsidian so the draft is purely generated?
3. **The test note's `tags: [test]`:** fine to publish as it is, or should a `test` tag be refused?
4. **Obsidian callouts and highlights:** convert `> [!note]` into Material admonitions and enable `pymdownx.mark` for `==highlights==` now, or leave them as described in §5 (recommended for v1)?
5. **Material draft folder:** should the tracked, empty `website/docs/blog/posts/drafts/.meta.yml` be removed to avoid confusion? It's out of scope unless you say so.
6. **Promote after success:** delete the draft (planned, so the preview doesn't show a duplicate) or keep a copy?

**Resolved 2026-12-11** (see "Response to evaluator plan" below).

---

## Response to evaluator plan

Reviewed `docs/adal/obsidian_pipeline_test_plan.md`. Engineer decisions from 2026-12-11 are folded in here. Where this section conflicts with §1–12, **this section wins**.

### A. Decisions folded in

| # | Decision | Effect on the plan |
|---|---|---|
| 1 | Promote sets `date.created` = `date.updated` = the day it runs | §7 write step always stamps both with today. `--keep-date` is dropped. Replacing an already-published post also gets today for both (one rule, no special case). |
| 2 | Enrichment is filled in the draft; the note may also set it | §5/§6 unchanged. |
| 3 | A `test` tag blocks promote | New promote check: refuse if `tags` contains `test` (case-insensitive), with the message "remove the `test` tag". The real test note is therefore expected to be refused for four reasons: `status: draft`, a 37-char description, no hero image, and the `test` tag (plus placeholders still in place). |
| 4 | Callouts and highlights deferred | They pass through as plain text, as in §5. Documented as unsupported in the guide. |
| 5 | `blog/posts/drafts/` left alone | Out of scope. No change, no test. |
| 6 | Delete the draft after a successful promote | As in §7. |
| — | Proportional: one script, one hook extension, no heavy state machine | §6 simplified (see B). Tests go in **one** new module, `tests/test_obsidian_import.py`, plus small additions to `test_blog_agents.py` and `test_hero_prompt.py`, not three modules. Seeding a re-import from the published post is dropped. |

### B. Simplified overwrite rule (replaces the §6 table)

The state file stores only `{note path: {slug, source_sha256, body_sha256, published}}`. Import decides each note with four rules:

1. **Same `source_sha256`** → skip and write nothing. An mtime-only touch counts as unchanged.
2. **Source changed, draft body hash matches `body_sha256`** (or there is no draft) → write the new body and the keys the note sets. Keep the draft's other keys if a draft exists. `slug` always stays as recorded.
3. **Source changed and draft body edited locally** → conflict, nothing written. `--force` saves a `.bak` first, then applies rule 2.
4. **`published: true` and source unchanged** → skip. If the source has changed, rule 2 creates a fresh draft from the note with placeholders. Promoting it requires an explicit `promote --replace`, which overwrites the published file in place and keeps its slug. The enrichment has to be re-entered or copied by hand. That's a deliberate trade-off: it's rare and keeps the state small.

Writes are atomic: write a temp file in the same directory, then `os.replace`. The state file is updated only after the draft write succeeds. Orphan detection is dropped from `status`.

### C. Agree with (will implement or test)

- **Front matter variants:** LF, CRLF, BOM, quoted colons, multiline description, a `---` horizontal rule in the body, and no closing delimiter (skip with a message).
- **Invalid input is skipped with file and reason**, and a valid note in the same batch is still imported. Exit code is non-zero if any note was skipped for invalid front matter or conflicted. Covers: YAML that isn't a mapping, missing or empty `status`/`category`, bad status, multi-item `category`. Wrong-case categories are **normalised, not rejected** (§5). The test asserts normalisation.
- **Filenames:** `Café Claims 2026.md` gives `cafe-claims-2026`. An all-non-ASCII name gives an empty slug, so the note is skipped with "set `slug:` in the note". Two notes with the same slug: notes are processed in sorted order, the first wins and the second is skipped with a message. `.obsidian/` and non-`.md` files are ignored. A vault path containing spaces works through `--vault`.
- **Vault untouched:** before/after manifest of paths, bytes, modes and mtimes, on both success and failure. In addition, one write helper resolves every destination and refuses anything outside the drafts dir or the docs posts/assets dirs, and anything inside the vault, including via `..` or a symlink. Tested with a symlink pointing into the vault.
- **Re-import cases** as listed, including failed writes preserving the prior draft (simulated by monkeypatching `os.replace`), and import never touching `website/docs/`.
- **Promote happy path once:** a repeat attempt fails with "no draft" and creates no duplicate. `status` is stripped. `dummy: false`. Dates = today under a controlled clock (**corrected from the evaluator's "dates preserved"**, because of decision 1).
- **Promote refusals:** every case listed, each built from importer-generated placeholder values. Each asserts the draft bytes are preserved and the posts tree is unchanged. Description boundaries: 119 and 171 fail, 120 and 170 pass. Promote warns, but doesn't refuse, outside the guide's 140–160 target, because pytest is the hard bar.
- **Collisions:** promote compares slugs against the `slug:` field of **every** published post, not just filenames. It also refuses if `<slug>.md` already exists, unless `--replace` is used and that file belongs to this note. The test also covers a failure on the final write, which must leave no partial public file and must keep the draft.
- **Links and embeds:** as listed, including `[[Note#Heading|label]]` and **no conversion inside inline code or fenced code**. Only image extensions referenced by `![[...]]` are copied, never other vault files.
- **Leaks into normal builds:** one isolated build (the `test_real_post_build` pattern) with a draft present and `ABM_DRAFTS` unset. Then scan the whole site dir recursively, decompressing `sitemap.xml.gz`, for the draft's unique body marker and slug, and assert the control post is present. One scan covers HTML, raw `.md`, `index.json`, `llms.txt`, search, RSS, archives, tags and the sitemap. `enabled()` is unit-tested so that `0`, `false` and an empty value stay off.
- **Git:** `git check-ignore` for a draft, a draft asset and `.import_state.json`, plus a check that a promoted post and hero are **not** ignored. The script contains no git calls, which review confirms; tests don't touch the real index.
- **CLI wiring:** call `main(argv)` in-process (as `test_hero_prompt.py` does) for one happy path and one refusal per subcommand.
- **A finding worth fixing:** `preview_samples.py check` asserts `post_count(off) == 0`, which breaks once one real post exists. Change it to "no sample or draft slugs in the normal build" and "samples-on count ≥ off count + samples". This adds a line to §9 for `preview_samples.py`.
- **Live reload:** the hook gains an `on_serve` that watches the enabled sample and drafts dirs, about 3 lines, so editing a draft refreshes the preview.

### D. Tests I think are wrong for this design

1. **"With `ABM_SAMPLES=1`, `preview_samples.py serve` exposes both drafts."** Drafts use their own flag, `ABM_DRAFTS=1`, or `serve --drafts`. `ABM_SAMPLES=1` on its own must **not** show drafts. The test should assert that.
2. **"A draft collision with a published URI must not shadow the public post."** That shadowing is intentional, and only happens in preview: it's how you preview a `--replace` update before promoting it. The correct test is that shadowing happens only when `ABM_DRAFTS=1`, a log line names the shadowed post, and the normal build still has the published version.
3. **"Promoted dates preserved."** Superseded by decision 1. Assert today's date.
4. **"Wrong-case category rejected."** By design it's normalised (`ai agents` → `AI Agents`). Only categories that match nothing in the list are rejected.
5. **Three test modules.** Consolidated into `tests/test_obsidian_import.py`, so the evaluator's final commands should name that file.

### E. Out of scope

- Detecting duplicate YAML keys. PyYAML keeps the last value. Promote's other checks still gate the result, and this is documented.
- A rebuild with drafts off into the same output dir after a preview. MkDocs cleans `site_dir` on a non-dirty build, so that's MkDocs's behaviour, not ours. The fresh-output leak test covers our part.
- A CI-like disposable checkout with no vault mount. It's a reasonable manual check for the evaluator, but not an automated test (CI never has the vault or drafts anyway).
- Read-only permission tests on the real `/mnt/c` vault (`chmod` is ineffective on drvfs). Only the tmp fixture vault is tested.
- Exposure through `pymdownx.snippets`. Snippets resolve from `website/` and the repo root, not the vault, and missing paths fail the strict build. No extra handling.
- Callouts and highlights (decision 4), and the `blog/posts/drafts/` folder (decision 5).
- Deleting orphaned drafts, and carrying enrichment over when re-importing a published post (see B.4).
