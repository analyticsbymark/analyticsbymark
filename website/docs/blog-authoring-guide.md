---
title: Blog authoring guide
description: Front matter, keyword targeting, agent summaries, and checks for publishing a blog post.
---

# Blog authoring guide

Create a Markdown file in `website/docs/blog/posts/`. The build derives its public URL from the creation date and slug. Keep this guide outside navigation and search-engine indexes.

## Front matter template

```yaml
---
title: "A specific title"                      # Matches the single H1 below
date:
  created: 2026-11-08                         # First publication date
  updated: 2026-11-08                         # Last substantive revision
categories: [Data Engineering]               # One allowed category; see below
tags: [validation, insurance]                 # Existing topic labels where possible
slug: a-specific-title                        # Stable kebab-case public slug
description: >-                              # Aim for 140-160 characters; include primary keyword
  Insurance data validation checks for policy and claims feeds, with practical examples of schema rules, exception handling, and repeatable reporting.
keywords:                                    # First keyword is the primary target
  - insurance data validation
  - policy schema
  - claims feeds
summary: >-                                  # Two or three factual sentences for agents
  This post defines validation rules for policy and claims feeds.
  It explains which errors to reject and which to report for review.
key_points:                                  # Three to five concrete takeaways
  - Validate types before aggregating records.
  - Record rejected rows with a reason.
  - Separate schema checks from business rules.
prerequisites:                               # Zero to three; use [] when none
  - Basic Python and tabular data knowledge
image: assets/images/blog/a-specific-title.webp # Hero path relative to docs/
dummy: true                                  # Samples only; production rejects true
authors: [sample-author]                      # Must exist in blog/.authors.yml
villain: join-juggler                         # Optional; one slug from docs/brand/image_style.yml
series: Insurance data pipelines              # Optional shared series name
series_part: 1                               # Optional integer sequence
series_total: 4                              # Optional total number of parts
start_here: false                            # Optional curated starting-point flag
---

# A specific title

!!! note "Sample post"
    This is demonstration content, not a report of real project results.

Opening paragraph with the primary keyword.

<!-- more -->

## A useful subheading

Post body with descriptive links to related posts and relevant tutorials.
```

Allowed categories: Data Engineering, Analytics, APIs, Actuarial, AI Agents.

## Hero image and villain

`villain` is optional and names the one recurring villain a post is about: `ref-reaper`, `the-untouchable`, `captain-manual`, `null-and-void`, `join-juggler` or `disruptive-drifter`. The hero image prompt comes from `docs/brand/image_style.yml`, which keeps what a villain is separate from how it is drawn (`active_style`). Without a villain, the prompt uses a generic brand motif.

```bash
uv run python scripts/hero_prompt.py website/docs/blog/posts/<post>.md            # print the prompt
uv run python scripts/hero_prompt.py <post>.md --install chosen.png              # save 1200x630 WebP
```

Real posts may only use a villain, and an active style, marked `approved` in the style file. `scripts/check_no_dummy_posts.py` blocks production otherwise. Sample posts are exempt.

## Before publishing

- Give the post one primary keyword and at least one secondary keyword. Use the primary naturally in the title, description, and opening.
- Write a factual summary of two or three sentences, with three to five key points. Avoid invented results or claims.
- Include exactly one H1 in the Markdown body. Put secondary keywords in headings only where they describe the section.
- Link supporting posts back to their pillar and to relevant tutorials using relative Markdown paths. Check image paths and alt text.
- Add the hero image and an author entry before building. Keep `dummy: true` and the visible sample admonition on demo content.
- Run `uv run pytest -q` and `uv run mkdocs build --strict -f website/mkdocs.yml`.

The build publishes a collapsed agent summary, structured data, raw Markdown, `/llms.txt`, and `/blog/index.json`. Sample posts remain in these resources with explicit labels.

## From Obsidian to a published post

Write the post in the Obsidian vault, with this short front matter:

```yaml
---
status: draft            # draft | ready (required)
category: AI Agents      # exactly one allowed category (required)
tags: [agents]           # optional
title: A specific title  # optional; defaults to the file name
description: ...         # optional to import; 120-170 characters to publish
---
```

1. **Import:** `uv run python scripts/obsidian_import.py import`. The vault is only read. Notes without `status:` are skipped. Each note becomes a full post in the gitignored `website/drafts/posts/<slug>.md`, with `TODO(publish)` placeholders for `summary`, `keywords` and `key_points`. The vault path comes from `--vault`, then `ABM_OBSIDIAN_VAULT` (env or `.env`), then the iCloud "ABM Blog Post" vault.
2. **Fill in the draft:** replace the placeholders in the draft (you can also set them in the note). Add the hero with `uv run python scripts/hero_prompt.py website/drafts/posts/<slug>.md --install chosen.png`, which saves it under `website/drafts/assets/`.
3. **Preview:** `ABM_DRAFTS=1 uv run mkdocs serve -f website/mkdocs.yml`, or `uv run python scripts/preview_samples.py serve --drafts` to show the samples too. Drafts never appear without `ABM_DRAFTS=1`, and the production guard fails if it is set.
4. **Re-import after editing the note:** the note owns the body and every key it sets, and the draft keeps the rest, so your summary, keywords and hero survive. An unchanged note is skipped. If you edited the draft's *body* and the note changed too, import refuses that note. Move the prose edits into Obsidian, or use `--force`, which saves a `.bak` first.
5. **Check:** `uv run python scripts/obsidian_import.py status` lists every note and what still blocks publishing.
6. **Publish:** set `status: ready` in the note, re-import, then `uv run python scripts/obsidian_import.py promote <slug>`. Promote refuses, listing every reason, unless:
    - the draft matches the note;
    - no placeholders remain;
    - the category is allowed;
    - there is no `test` tag;
    - the description is 120–170 characters;
    - the hero exists;
    - links resolve;
    - the slug is free.

    It then moves the post into `website/docs/blog/posts/`, sets `date.created` and `date.updated` to today, runs the guard, pytest and a strict build, and rolls back if any of them fail. It never commits: run the printed `git add`, commit and push yourself.
7. **Update a published post:** edit the note, import, then `promote <slug> --replace`. The slug and `date.created` (and so the URL) stay the same, and only `date.updated` changes.

Gotchas:

- Set `status: ready` in the note, not the draft, then re-import. Status always comes from the note.
- Edit prose in Obsidian. If you edit the draft body and the note changes, import refuses until you use `--force`.
- Re-importing a published note resets `summary`, `keywords` and `key_points` to placeholders. Keep them in the note so they carry over.
- The slug is fixed at first import. Renaming the title later doesn't change the URL.
- Drafts exist only on your machine (`website/drafts/` is gitignored). Deleting that folder loses your enrichment and heroes.
- `--drafts-dir` must stay inside the checkout, outside `website/docs`, and free of symlinks.
- Promote runs the full test suite, which takes a minute or two. Use `--skip-tests` only if you've just run the tests.

Obsidian syntax:

- `![[image.png|300]]` copies the image from the vault and sets the width.
- `[[Note|label]]` becomes a link if the note is a post, otherwise plain text (with a warning).
- `%%comments%%` are removed.
- An H1 and `<!-- more -->` are added if missing.
- Embedded notes (`![[Note]]`) and missing images leave a `TODO(publish)` marker.
- Callouts (`> [!note]`) and `==highlights==` are not converted yet.

## Sample content (local only)

Fictional demo posts live in `website/samples/` (gitignored, so never committed or merged). Preview them on any branch:

```bash
ABM_SAMPLES=1 uv run mkdocs serve -f website/mkdocs.yml
```

Without `ABM_SAMPLES=1` the site builds with only real posts. `scripts/check_no_dummy_posts.py` runs on the production workflow and fails if a tracked post has `dummy: true` or if `ABM_SAMPLES` is set.
