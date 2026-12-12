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

Writing in Obsidian? Use `scripts/obsidian_import.py` (import, preview, promote). See "From Obsidian to a published post" in `website/docs/blog-authoring-guide.md`.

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

## Bitly setup

In Bitly, go to Settings > Developer settings > API > Generate access token. Paste the token as `BITLY_API_TOKEN` in the repo-root `.env`, then run `uv run pytest -m bitly -rs` for the read-only checks. They skip if the token is blank.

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
