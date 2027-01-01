"""Build the on-brand hero-image prompt for a blog post. Pure and offline.

    uv run python scripts/hero_prompt.py website/samples/posts/dummy-loss-ratio-dashboard-kirk.md
    uv run python scripts/hero_prompt.py POST --style mascot      # try another preset
    uv run python scripts/hero_prompt.py POST --json              # machine-readable
    uv run python scripts/hero_prompt.py POST --install chosen.png [--force]
    uv run python scripts/hero_prompt.py POST --video             # short-video brief for AdaL
    uv run python scripts/hero_prompt.py --intro captain-manual   # villain introduction brief
    uv run python scripts/hero_prompt.py --clip captain-manual    # 4-second looping joke

Reads `title`, `description`, `villain`, `slug`, `image` and `dummy` from the post's
front matter and the style from docs/brand/image_style.yml. It never calls an image
model: the agent (see .claude/skills/sk_hero_image) generates images from this
prompt. `--install` only crops/resizes a chosen image to 1200x630 WebP at the output
path.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STYLE_FILE = ROOT / "docs" / "brand" / "image_style.yml"
SAMPLE_IMAGES = Path("website/samples/assets/images/blog")
DOCS = Path("website/docs")
DRAFTS = Path("website/drafts")


class HeroPromptError(ValueError):
    """A post or style file cannot produce a prompt."""


def front_matter(path):
    """Return the YAML front matter of a Markdown file as a dict."""
    text = Path(path).read_text(encoding="utf-8-sig")
    if not text.startswith("---"):
        raise HeroPromptError(f"{path}: no front matter")
    parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.M)
    if len(parts) < 3:
        raise HeroPromptError(f"{path}: front matter is not closed with ---")
    return yaml.safe_load(parts[1]) or {}


def load_style(style_file=STYLE_FILE):
    return yaml.safe_load(Path(style_file).read_text(encoding="utf-8")) or {}


def output_path(meta, post_path, root=ROOT):
    """Samples go to website/samples/assets, Obsidian drafts to website/drafts/assets;
    real posts use their `image` field under website/docs."""
    slug = meta.get("slug") or Path(post_path).stem.removeprefix("dummy-")
    if meta.get("dummy") is True:
        return Path(root) / SAMPLE_IMAGES / f"{slug}.webp"
    image = meta.get("image") or f"assets/images/blog/{slug}.webp"
    for drafts in {Path(root) / DRAFTS, Path(os.environ.get("ABM_DRAFTS_DIR") or Path(root) / DRAFTS)}:
        if Path(post_path).resolve().is_relative_to(drafts.resolve()):
            return drafts / image
    return Path(root) / DOCS / image


def build(post_path, style=None, style_file=STYLE_FILE, root=ROOT):
    """Return the prompt, negative prompt, size and output path for one post."""
    meta = front_matter(post_path)
    cfg = load_style(style_file)
    brand = cfg["brand"]
    styles = cfg.get("styles", {})
    villains = cfg.get("villains", {})

    style_name = style or cfg.get("active_style")
    if style_name not in styles:
        raise HeroPromptError(
            f"Unknown style {style_name!r}. Valid styles: {', '.join(sorted(styles))}"
        )

    villain_slug = meta.get("villain")
    if villain_slug is None:
        villain = None
        subject = brand["default_subject"]
    elif villain_slug in villains:
        villain = villains[villain_slug]
        subject = villain["subject"]
    else:
        raise HeroPromptError(
            f"{post_path}: unknown villain {villain_slug!r}. "
            f"Valid villains: {', '.join(sorted(villains))}"
        )

    palette = ", ".join(f"{p['hex']} ({p['role']})" for p in brand["palette"])
    if villain and villain.get("accent"):
        palette += f", plus {villain['accent']['hex']} ({villain['accent']['role']})"
    theme = meta.get("description") or meta.get("title") or ""
    lines = [
        styles[style_name]["prompt"].strip(),
        f"Subject: {subject.strip()}",
        f"Theme (for mood only, do not write it in the image): {theme.strip()}",
        f"Setting: {brand['motif'].strip()}",
        f"Palette: use only these brand colours: {palette}.",
        f"Composition: {brand['composition'].strip()}",
        " ".join(brand["text_rule"].split()),
    ]
    size = brand["size"]
    out = output_path(meta, post_path, root)
    try:
        out_display = out.relative_to(root).as_posix()
    except ValueError:
        out_display = out.as_posix()
    return {
        "post": str(post_path),
        "title": meta.get("title"),
        "dummy": meta.get("dummy") is True,
        "villain": villain_slug,
        "villain_name": villain["name"] if villain else None,
        "villain_status": villain.get("status") if villain else None,
        "reference": villain.get("reference") if villain else None,
        "style": style_name,
        "style_status": styles[style_name].get("status"),
        "style_file_status": cfg.get("status"),
        "prompt": "\n".join(lines),
        "negative_prompt": " ".join(brand["negative_prompt"].split()),
        "width": size["width"],
        "height": size["height"],
        "aspect_ratio": "16:9",
        "output_path": out_display,
    }


def flat(text):
    return " ".join(str(text or "").split())


def video_villain(cfg, slug, root):
    """Return a villain that is ready for video, or say what is missing."""
    villains = cfg.get("villains", {})
    if slug not in villains:
        raise HeroPromptError(f"unknown villain {slug!r}. Valid villains: {', '.join(sorted(villains))}")
    villain = villains[slug]
    missing = [key for key in ("reference", "personality", "motion") if not villain.get(key)]
    if missing:
        raise HeroPromptError(f"{slug}: not ready for video, missing {', '.join(missing)}")
    if not (Path(root) / villain["reference"]).is_file():
        raise HeroPromptError(f"{villain['reference']}: reference picture not found")
    return villain


def character_brief(cfg, villain, structure):
    """The part of a video brief that is the same for every kind of video."""
    brand, video = cfg["brand"], cfg["video"]
    palette = ", ".join(f"{p['hex']} ({p['role']})" for p in brand["palette"])
    if villain.get("accent"):
        palette += f", plus {villain['accent']['hex']} ({villain['accent']['role']})"
    return [
        f"Character reference picture (attach to every clip): {villain['reference']}",
        f"Character: {flat(villain['subject'])}",
        f"Personality: {flat(villain['personality'])}",
        f"Movement: {flat(villain['motion'])}",
        f"Problem it stands for: {flat(villain['problem'])}",
        "",
        f"Video model for the character clips: {video['model']}",
        f"Structure: {flat(structure)}",
        f"Style: {flat(cfg['styles'][cfg['active_style']]['prompt'])}",
        f"Palette: {palette}.",
        f"Rules: {flat(video['rules'])}",
        f"Avoid: {flat(brand['negative_prompt'])}",
        "",
        "Show me the script, shot list and estimated cost first. Generate nothing until I approve.",
    ]


def video_brief(post_path, style_file=STYLE_FILE, root=ROOT):
    """Return a short-video brief for AdaL, using only the post's front matter and title."""
    root = Path(root)
    drafts = {root / DRAFTS, Path(os.environ.get("ABM_DRAFTS_DIR") or root / DRAFTS)}
    if any(Path(post_path).resolve().is_relative_to(d.resolve()) for d in drafts):
        raise HeroPromptError(f"{post_path}: drafts stay private; promote the post first")
    meta, cfg = front_matter(post_path), load_style(style_file)
    if not meta.get("villain"):
        raise HeroPromptError(f"{post_path}: a video needs a `villain:` in the front matter")
    villain, video = video_villain(cfg, meta["villain"], root), cfg["video"]
    heading = re.search(r"^# (.+)$", Path(post_path).read_text(encoding="utf-8-sig"), re.M)
    title = meta.get("title") or (heading.group(1) if heading else villain["name"])
    return "\n".join([
        f"Make a {video['seconds']}-second {video['aspect_ratio']} video summarising this blog post.",
        "",
        f"Post: {flat(title)}",
        f"Summary: {flat(meta.get('summary') or meta.get('description'))}",
        "Key points:",
        *[f"- {flat(point)}" for point in meta.get("key_points") or []],
        "",
        *character_brief(cfg, villain, video["structure"]),
    ])


def intro_brief(slug, style_file=STYLE_FILE, root=ROOT):
    """Return a brief for a short video that introduces one villain. Needs no post."""
    cfg = load_style(style_file)
    villain, video = video_villain(cfg, slug, root), cfg["video"]
    return "\n".join([
        f"Make a {video['intro_seconds']}-second {video['aspect_ratio']} video introducing "
        f"{villain['name']}, one of the recurring villains on the Analytics by Mark blog.",
        "Viewers: insurance professionals and data analysts on LinkedIn who have never seen this "
        "character. They should recognise the problem from their own work and smile, not feel mocked.",
        "",
        *character_brief(cfg, villain, video["intro_structure"]),
    ])


def clip_brief(slug, style_file=STYLE_FILE, root=ROOT):
    """Return AdaL instructions for one 4-second looping clip. Running them spends credits."""
    cfg = load_style(style_file)
    villain, video = video_villain(cfg, slug, root), cfg["video"]
    if not villain.get("clip"):
        raise HeroPromptError(f"{slug}: not ready for video, missing clip")
    reference = villain.get("clip_reference") or villain["reference"]
    if not (Path(root) / reference).is_file():
        raise HeroPromptError(f"{reference}: reference picture not found")
    return "\n".join([
        f'Load the video-producer capability. Create a project with video_project("new", name="{slug}-clip") '
        f"and bring in {reference} with import_asset. Then call generate_video exactly once and "
        "wait for it with check_video_status until it finishes. One clip only: no retries, voice-over, music, "
        "captions, editing or other generation. If anything fails, report the exact error and stop.",
        f'- model: "{video["model"]}"',
        f"- reference_images: the imported {Path(reference).name}",
        f"- duration_seconds: {video['clip_seconds']}",
        f'- aspect_ratio: "{video["aspect_ratio"]}"',
        '- output_filename: "clip.mp4"',
        "- prompt: the text between the markers, word for word.",
        "Report the saved path, duration and cost.",
        "",
        "<<<PROMPT",
        "Flat 2D vector cartoon animation, thick even outlines, plain pale background, locked camera, one "
        "continuous shot. The whole character stays inside the frame with clear space on every side, and keeps "
        "exactly the design in the reference picture throughout.",
        f"Character: {flat(villain.get('clip_subject') or villain['subject'])}",
        f"Action: {flat(villain['clip'])}",
        "The clip loops: the last frame matches the first frame exactly.",
        "Gently funny, never frightening. No extra characters, objects, text or logos. No mouth, music or dialogue.",
        "PROMPT>>>",
    ])


def install(src, dest, width=1200, height=630, force=False):
    """Centre-crop and resize `src` to width x height and save it as WebP at `dest`."""
    from PIL import Image, ImageOps

    dest = Path(dest)
    if dest.exists() and not force:
        raise HeroPromptError(f"{dest} already exists; pass --force to replace it")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as image:
        fitted = ImageOps.fit(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
        fitted.save(dest, "WEBP", quality=88, method=6)
    return dest


def render(result):
    villain = result["villain_name"] or "none (generic brand motif)"
    notes = [
        f"post:      {result['post']}",
        f"villain:   {villain}" + (f" [{result['villain_status']}]" if result["villain"] else ""),
        f"style:     {result['style']} [{result['style_status']}]",
        f"size:      {result['width']}x{result['height']} WebP "
        f"(generate at {result['aspect_ratio']}, then --install crops to 1.91:1)",
        f"output:    {result['output_path']}",
        *([f"reference: {result['reference']} (attach as an input image)"] if result["reference"] else []),
        "",
        "PROMPT:",
        result["prompt"],
        "",
        "NEGATIVE PROMPT:",
        result["negative_prompt"],
    ]
    return "\n".join(notes)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("post", nargs="?", help="path to the blog post Markdown file")
    parser.add_argument("--style", help="style preset override (default: active_style)")
    parser.add_argument("--style-file", default=str(STYLE_FILE))
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    parser.add_argument("--install", metavar="IMAGE", help="crop/resize IMAGE to the output path")
    parser.add_argument("--force", action="store_true", help="with --install, overwrite")
    parser.add_argument("--video", action="store_true", help="print a short-video brief for AdaL")
    parser.add_argument("--intro", metavar="VILLAIN", help="print a villain introduction brief (no post)")
    parser.add_argument("--clip", metavar="VILLAIN", help="print AdaL instructions for a 4-second clip (no post)")
    args = parser.parse_args(argv)
    if sum(map(bool, (args.post, args.intro, args.clip))) != 1:
        parser.error("give one of: a post, --intro VILLAIN, --clip VILLAIN")
    try:
        if args.clip:
            print(clip_brief(args.clip, style_file=args.style_file))
            return 0
        if args.intro:
            print(intro_brief(args.intro, style_file=args.style_file))
            return 0
        if args.video:
            print(video_brief(args.post, style_file=args.style_file))
            return 0
        result = build(args.post, style=args.style, style_file=args.style_file)
        if args.install:
            install(args.install, ROOT / result["output_path"],
                    result["width"], result["height"], force=args.force)
            print(f"Saved {result['output_path']} ({result['width']}x{result['height']} WebP)")
            return 0
    except (HeroPromptError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
