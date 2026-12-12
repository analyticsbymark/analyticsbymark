"""Reject sample blog posts, local drafts, unfilled placeholders and unready hero-image
villains before a production build."""

import argparse
import os
from pathlib import Path

import yaml

STYLE_FILE = Path(__file__).resolve().parent.parent / "docs" / "brand" / "image_style.yml"
PLACEHOLDER = "TODO(publish)"


def _posts(posts_dir):
    for path in sorted(Path(posts_dir).rglob("*.md")):
        text = path.read_text(encoding="utf-8-sig")
        if text.startswith("---\n"):
            parts = text.split("---", 2)
            yield path, yaml.safe_load(parts[1]) or {}


def dummy_posts(posts_dir):
    return [path for path, meta in _posts(posts_dir) if meta.get("dummy") is True]


def placeholder_posts(posts_dir):
    """Posts still carrying an Obsidian-import placeholder (scripts/obsidian_import.py)."""
    return [path for path in sorted(Path(posts_dir).rglob("*.md"))
            if PLACEHOLDER in path.read_text(encoding="utf-8-sig")]


def villain_problems(posts_dir, style_file=STYLE_FILE):
    """Real posts may only use an approved villain, drawn in an approved active style.

    Sample posts (`dummy: true`) are exempt, so placeholder villains can be tested.
    """
    style_file = Path(style_file)
    cfg = yaml.safe_load(style_file.read_text(encoding="utf-8")) if style_file.is_file() else {}
    cfg = cfg or {}
    villains = cfg.get("villains") or {}
    styles = cfg.get("styles") or {}
    active = cfg.get("active_style")
    problems = []
    for path, meta in _posts(posts_dir):
        slug = meta.get("villain")
        if meta.get("dummy") is True or slug is None:
            continue
        if slug not in villains:
            problems.append(
                f"{path}: unknown villain {slug!r} (valid: {', '.join(sorted(villains)) or 'none'})"
            )
            continue
        if villains[slug].get("status") != "approved":
            problems.append(
                f"{path}: villain {slug!r} is {villains[slug].get('status', 'unset')!r}, "
                f"not 'approved' in {style_file.name}"
            )
        if active not in styles:
            problems.append(f"{path}: active_style {active!r} is not defined in {style_file.name}")
        elif styles[active].get("status") != "approved":
            problems.append(
                f"{path}: active_style {active!r} is {styles[active].get('status', 'unset')!r}, "
                f"not 'approved' in {style_file.name}"
            )
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("posts_dir", nargs="?", default="website/docs/blog/posts")
    parser.add_argument("--style-file", default=str(STYLE_FILE))
    args = parser.parse_args(argv)
    if os.environ.get("ABM_SAMPLES"):
        print("Production blocked: ABM_SAMPLES is set, so this build would include sample posts.")
        return 1
    if os.environ.get("ABM_DRAFTS"):
        print("Production blocked: ABM_DRAFTS is set, so this build would include local drafts.")
        return 1
    found = dummy_posts(args.posts_dir)
    if found:
        print("Production blocked: remove sample posts before publishing:")
        for path in found:
            print(f"  {path}")
        return 1
    unfinished = placeholder_posts(args.posts_dir)
    if unfinished:
        print(f"Production blocked: fill in {PLACEHOLDER} placeholders before publishing:")
        for path in unfinished:
            print(f"  {path}")
        return 1
    problems = villain_problems(args.posts_dir, args.style_file)
    if problems:
        print("Production blocked: hero-image villain or style is not approved:")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print("No dummy posts found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
