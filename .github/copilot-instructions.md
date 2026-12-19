# Copilot instructions: Analytics by Mark

A MkDocs Material site (analyticsbymark.blog: blog, `/learn/` tutorials, newsletter) plus the Python scripts and tests that support it. Python 3.11, dependencies managed with uv.

## Commands

- Install: `uv sync --frozen`
- Tests: `uv run pytest -q -m 'not buttondown and not bitly'` (the two markers are live API checks and need secrets; leave them deselected)
- Strict site build (must pass with zero warnings): `uv run mkdocs build --strict -f website/mkdocs.yml -d /tmp/site_out`
- Guard for real posts: `uv run python scripts/check_no_dummy_posts.py`

CI (`.github/workflows/build.yml`) runs pytest and the strict build on PRs to `develop` and pushes to `develop` and `master`; the guard runs only on pushes to `master`. Social cards need Cairo (`libcairo2-dev`).

## Layout

- `website/mkdocs.yml`: the one site config. `website/docs/` holds the pages; `website/docs/blog/posts/` holds blog posts (written by Mark, don't edit their prose); `website/overrides/` and `website/layouts/` hold theme overrides and social card layouts.
- `website/docs_src/`: tutorial source code embedded in pages with `--8<--` snippets. Each curiosity folder has its own `tests/`, and those tests check the snippet line ranges; change code and range together.
- `hooks/` and `ext/`: MkDocs hooks and extensions. `scripts/`: standalone tools (Bitly links, Excel downloads, LL2 corpus and profile, newsletter, Obsidian import). `tests/`: repo-level tests.

## Rules

- **Branches:** work on a `feature-*` branch from `develop`; open PRs into `develop`, never `master`.
- **Plotly only** for charts. No matplotlib, seaborn or altair. Use `pathlib.Path`, not `os.path`.
- **Code style:** PEP 8, Black formatting, docstrings on functions, comments that explain why, not what. Keep changes small and focused.
- **Tests:** add or update tests with every behaviour change. Tests must run offline: no network calls, no API keys. Test basenames must be unique across the repo (pytest runs with `--import-mode=importlib`).
- **Newsletter:** never hard-code a sign-up URL. The form is defined once in `website/mkdocs.yml` (`extra.newsletter`) and `website/overrides/partials/newsletter.html`; link to `#newsletter` or `newsletter.md`.
- **Data:** never add raw Launch Library 2 (The Space Devs) API responses to the repo. Derived results only, with the credit to The Space Devs.
- **Private paths:** `.claude/`, `agents/`, `CLAUDE.md`, `website/samples/` and `docs/private/` are gitignored and private. Never create, commit or reference their contents.
- **Secrets:** never commit `.env` or tokens. Bitly and Buttondown keys come from the environment.
- **PR descriptions:** summary and test plan only. Don't add a "Generated with" footer.
