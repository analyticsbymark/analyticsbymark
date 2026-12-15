# Analytics by Mark

Practical notes and tutorials on building insurance data models, with and for AI agents. This repo holds the whole site at [analyticsbymark.blog](https://www.analyticsbymark.blog): the blog, the tutorials, and the tested Python code behind them.

| Section | URL | What's there |
|---------|-----|--------------|
| Blog | `/blog/` | Articles on data engineering, analytics and AI agents in insurance |
| Learn | `/learn/` | Hands-on tutorials with runnable Python code (SpaceX launch data as the practice dataset) |
| Newsletter | `/newsletter/` | The Agentic Layer, a weekly email via Buttondown |

## Quick start

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # install dependencies
uv run pytest                             # run every tutorial's tests (45 at time of writing)
uv run mkdocs serve -f website/mkdocs.yml # preview the site at http://127.0.0.1:8000
```

### Preview with sample blog posts (local only)

Fictional demo posts live in the gitignored `website/samples/` and never get committed. See `website/samples/README.md`.

```bash
uv run python scripts/preview_samples.py serve   # live preview with samples
uv run python scripts/preview_samples.py check   # builds, tests and guards, before a PR
```

## Write a new blog post

Writing in Obsidian? Use `scripts/obsidian_import.py` (import, preview, promote). See "From Obsidian to a published post" in the private workflow guide (`docs/private/blog-authoring-guide.md`, available in the private checkout).

Otherwise, add **one markdown file** in `website/docs/blog/posts/`:

```markdown
---
date:
  created: 2026-10-10
categories:
  - Actuarial
tags:
  - Pydantic
authors:
  - abm
slug: my-post-slug
---

# Post title

Intro paragraph shown on the blog index.

<!-- more -->

Rest of the post.
```

The newsletter sign-up form, share buttons, RSS feed, tags and LinkedIn card are added automatically.
Allowed categories are listed in `website/mkdocs.yml` under `plugins > blog > categories_allowed`.

## Add a tutorial

1. Create the tested code in `website/docs_src/space_dev/...` with a `tests/` folder beside it.
2. Add a markdown page in `website/docs/learn/` and embed code with `--8<-- "docs_src/path/to/file.py:start:end"`.
3. Add the page to the `Learn` nav in `website/mkdocs.yml`.

## Project layout

```
website/
  mkdocs.yml            # the one site config (nav, plugins, newsletter form, consent)
  docs/                 # pages: index, about, newsletter, cookie-policy
    blog/posts/         # blog posts
    learn/              # tutorials
  docs_src/space_dev/   # tutorial source code + tests
  overrides/            # theme overrides (announce bar, newsletter form partial)
  layouts/              # social card layouts
hooks/                  # MkDocs hook: share buttons on blog posts
tests/                  # shared pytest fixtures
docs/adal/              # planning and review notes
```

## Buttondown setup

The newsletter section and the signup card in the floating Stay connected pill both use `extra.newsletter.username` from `website/mkdocs.yml`. They open Buttondown in a new tab and send a signup-source tag: `home`, `blog`, `learn`, `newsletter`, `site`, or `pill`. The forms do not need an API key.

In Buttondown, go to Settings > Programming > API and paste your key as `BUTTONDOWN_API_KEY` in the repo-root `.env`. Run `uv run pytest -m buttondown` for the read-only checks, or add `-s` to show the newsletter username and sending-domain status. The checks skip if the key is blank.

### Turn a post into a newsletter draft

From the repo root:

```sh
uv run python scripts/newsletter.py list
uv run python scripts/newsletter.py compose draft:<slug>
# Edit .newsletter/<slug>/issue.yml, then refresh and review both previews:
uv run python scripts/newsletter.py preview .newsletter/<slug>
# Only after separate approval for a real Buttondown write:
uv run python scripts/newsletter.py save-draft .newsletter/<slug>
```

Use `published:<slug>` to select from the site's posts. The first three commands work offline, leave the blog and vault untouched, and keep unpublished excerpts in the gitignored `.newsletter/` directory. `compose` never overwrites an existing issue. Edit the subject, preheader, introduction or excerpt in `issue.yml`; run `preview` again before saving. Change the newsletter name or promise in `scripts/newsletter_config.yml`.

By default there is no hero or full-post link. For an issue from the published tree, set `canonical_url` only after confirming the exact public article URL. For a useful hero, add `hero: {url: ..., alt: ...}` using an approved JPEG, PNG or GIF URL on the public site with descriptive alt text. The local preview describes the hero without loading it. Buttondown controls the delivered footer and plain-text alternative; verify those in its UI before sending.

Before the first real write, obtain separate approval, verify the intended newsletter and API version (`2026-04-01` or later), and set `BUTTONDOWN_DRAFT_API_KEY` in the environment or repo-root `.env`. Use a dedicated key with email write access and sending, subscribers and other permissions disabled. Do not reuse the primary or read-only key. The CLI pins the API version, asks for confirmation, creates only drafts and updates only the same verified draft. Do not edit, schedule or send the issue in Buttondown during a CLI save; its preflight check is not an atomic lock on the remote record.

If a write may have succeeded, don't retry or remove the local state. Inspect the draft in Buttondown, then use `save-draft .newsletter/<slug> --reconcile` for a read-only lookup. If a mapped email returns 404, verify the newsletter and draft in the UI. The CLI will not recreate it. If a pending first create has no match, leave it blocked unless you can independently verify in the correct account that the original request is no longer in flight and no email was created in any status. Only then run `save-draft .newsletter/<slug> --reconcile --confirm-not-created` and type `NOT CREATED`. A complete lookup with no matches clears the pending state locally; it does not write to Buttondown. A later, separately confirmed `save-draft` checks for matches again before creating anything. Conflicting matches, an incomplete lookup, or a matching draft whose content cannot be verified leave recovery blocked. Buttondown may normalize the body, so an exact-content check can fail even when a write succeeded. Inspect the issue in the UI without deleting the local state. The CLI cannot send test or subscriber email. Do either in Buttondown's UI only as a separate action, with fresh confirmation of the specific draft, subject and recipient for an inbox test.

## Bitly setup

In Bitly, go to Settings > Developer settings > API > Generate access token. Paste the token as `BITLY_API_TOKEN` in the repo-root `.env`, then run `uv run pytest -m bitly -rs` for the read-only checks. They skip if the token is blank.

Links live in `docs/brand/links.yml`. Add them as pending, preview, then create:

- `uv run python scripts/bitly_links.py add <post.md> --channels li,nl` adds share links for a post.
- `uv run python scripts/bitly_links.py add-link --slug <slug> --dest newsletter,linkedin --channel xlsx` adds links placed inside content, such as a workbook, pointing at a destination from `destinations:`.
- `sync` previews; `sync --apply` creates the links in Bitly. `list --slug <slug>` prints Markdown (`link:<key>`) and Excel `HYPERLINK` formats. `verify --slug <slug>` checks, read-only, that each created link points at its registry URL.

Newsletter links carry UTMs. `website/docs/assets/javascripts/newsletter-utm.js` adds them to the subscriber's Buttondown tags as `<source>:<campaign>:<content>`. Allowed sources match the channels in `links.yml`.

## Deployment

Push to `develop` (UAT) or `master` (production). GitHub Actions runs the tests, builds the site with `mkdocs build --strict`, and force-pushes the output to `gh-pages-uat` or `gh-pages-prod`. DigitalOcean serves from those branches.

## Parked: A/B testing

Statsig experimentation was removed to keep the site simple. The full implementation is in git tag `archive/statsig-v1`; see `docs/adal/statsig_parked.md`.

## Tech stack

**Site** — [Material for MkDocs](https://squidfunk.github.io/mkdocs-material/) 9.7.0, GitHub Actions, DigitalOcean

**Data** — Python 3.11+, pandas, SQLModel, Pydantic, requests; [uv](https://docs.astral.sh/uv/) for dependencies

**Visualisation** — Plotly, Dash, Kaleido (image export)

## License

MIT
