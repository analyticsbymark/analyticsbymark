"""Opt-in local content for previews: sample posts and Obsidian drafts.

Sample (fictional) blog posts live in ``website/samples/`` and imported drafts in
``website/drafts/`` (see ``scripts/obsidian_import.py``). Both are gitignored, so they
can never be committed or merged. Each source has its own switch:

    ABM_SAMPLES=1 uv run mkdocs serve -f website/mkdocs.yml     # samples
    ABM_DRAFTS=1 uv run mkdocs serve -f website/mkdocs.yml      # drafts

Without the variables this hook does nothing, so normal builds and CI never see them.
``ABM_DRAFTS_DIR`` overrides the drafts folder (used by tests).

Layout of each source folder::

    posts/*.md            copied into blog/posts/
    assets/**             copied into assets/ (hero images, avatars)
    authors.yml           extra authors, merged into blog/.authors.yml
"""

import logging
import os
import tempfile
from pathlib import Path

import yaml
from mkdocs.plugins import event_priority
from mkdocs.structure.files import File

log = logging.getLogger("mkdocs.hooks.samples")
ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "website" / "samples"


def _flag(name):
    return os.environ.get(name, "").lower() in {"1", "true", "yes"}


def enabled():
    return _flag("ABM_SAMPLES")


def drafts_dir():
    return Path(os.environ.get("ABM_DRAFTS_DIR") or ROOT / "website" / "drafts")


def sources():
    """(label, folder, env var) for each source switched on."""
    found = []
    if enabled():
        found.append(("sample", SAMPLES_DIR, "ABM_SAMPLES"))
    if _flag("ABM_DRAFTS"):
        found.append(("draft", drafts_dir(), "ABM_DRAFTS"))
    return found


@event_priority(100)
def on_config(config):
    """Point the blog plugin at an authors file that includes the extra authors."""
    blog = config.plugins.get("material/blog")
    extras = [folder / "authors.yml" for _, folder, _ in sources() if (folder / "authors.yml").is_file()]
    if not (extras and blog):
        return config
    base = Path(config["docs_dir"]) / blog.config.blog_dir / ".authors.yml"
    merged = (yaml.safe_load(base.read_text()) or {}) if base.is_file() else {}
    for extra in extras:
        merged.setdefault("authors", {}).update(
            (yaml.safe_load(extra.read_text()) or {}).get("authors", {})
        )
    path = Path(tempfile.mkdtemp(prefix="abm-samples-")) / ".authors.yml"
    path.write_text(yaml.safe_dump(merged, sort_keys=False))
    blog.config.authors_file = str(path)  # absolute, so it overrides docs_dir
    return config


@event_priority(100)  # run before the blog plugin reads the file list
def on_files(files, config):
    for label, folder, var in sources():
        if not folder.is_dir():
            log.warning("%s is set but %s does not exist; no %ss added", var, folder, label)
            continue

        def add(src_uri, abs_src_path):
            existing = files.get_file_from_path(src_uri)
            if existing is not None:
                if label == "draft" and src_uri.startswith("blog/posts/"):
                    log.info("%s=1: draft replaces published %s in this preview", var, src_uri)
                files.remove(existing)
            files.append(File.generated(config, src_uri, abs_src_path=str(abs_src_path)))

        posts = sorted((folder / "posts").glob("*.md"))
        for post in posts:
            add(f"blog/posts/{post.name}", post)
        for asset in sorted((folder / "assets").rglob("*")):
            if asset.is_file():
                rel = asset.relative_to(folder / "assets").as_posix()
                add(f"assets/{rel}", asset)

        log.info("%s=1: added %d %s posts. Do not deploy this build.", var, len(posts), label)
    return files


def on_serve(server, config, builder):
    """Reload the preview when a sample or draft changes."""
    for _, folder, _ in sources():
        if folder.is_dir():
            server.watch(str(folder))
    return server
