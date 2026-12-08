"""Opt-in sample content for local previews.

Sample (fictional) blog posts live in ``website/samples/`` which is gitignored, so
they can never be committed or merged. Set ``ABM_SAMPLES=1`` to add them to a build:

    ABM_SAMPLES=1 uv run mkdocs serve -f website/mkdocs.yml

Without the variable this hook does nothing, so normal builds and CI never see them.

Layout of ``website/samples/``::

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
SAMPLES_DIR = Path(__file__).resolve().parent.parent / "website" / "samples"


def enabled():
    return os.environ.get("ABM_SAMPLES", "").lower() in {"1", "true", "yes"}


@event_priority(100)
def on_config(config):
    """Point the blog plugin at an authors file that includes the sample authors."""
    extra = SAMPLES_DIR / "authors.yml"
    blog = config.plugins.get("material/blog")
    if not (enabled() and extra.is_file() and blog):
        return config
    base = Path(config["docs_dir"]) / blog.config.blog_dir / ".authors.yml"
    merged = (yaml.safe_load(base.read_text()) or {}) if base.is_file() else {}
    merged.setdefault("authors", {}).update(
        (yaml.safe_load(extra.read_text()) or {}).get("authors", {})
    )
    path = Path(tempfile.mkdtemp(prefix="abm-samples-")) / ".authors.yml"
    path.write_text(yaml.safe_dump(merged, sort_keys=False))
    blog.config.authors_file = str(path)  # absolute, so it overrides docs_dir
    return config


@event_priority(100)  # run before the blog plugin reads the file list
def on_files(files, config):
    if not enabled():
        return files
    if not SAMPLES_DIR.is_dir():
        log.warning("ABM_SAMPLES is set but %s does not exist; no samples added", SAMPLES_DIR)
        return files

    def add(src_uri, abs_src_path):
        existing = files.get_file_from_path(src_uri)
        if existing is not None:
            files.remove(existing)
        files.append(File.generated(config, src_uri, abs_src_path=str(abs_src_path)))

    posts = sorted((SAMPLES_DIR / "posts").glob("*.md"))
    for post in posts:
        add(f"blog/posts/{post.name}", post)
    for asset in sorted((SAMPLES_DIR / "assets").rglob("*")):
        if asset.is_file():
            rel = asset.relative_to(SAMPLES_DIR / "assets").as_posix()
            add(f"assets/{rel}", asset)

    log.info("ABM_SAMPLES=1: added %d sample posts. Do not deploy this build.", len(posts))
    return files
