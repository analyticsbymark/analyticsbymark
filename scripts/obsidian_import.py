"""Obsidian vault -> local drafts -> published blog posts.

    uv run python scripts/obsidian_import.py import [--vault PATH] [--dry-run] [--force] [NOTE ...]
    uv run python scripts/obsidian_import.py status [--vault PATH]
    uv run python scripts/obsidian_import.py promote SLUG [--replace] [--dry-run] [--skip-tests]

Preview drafts with ``ABM_DRAFTS=1 uv run mkdocs serve -f website/mkdocs.yml`` or
``uv run python scripts/preview_samples.py serve --drafts``.

The vault is only ever read. Notes opt in with ``status:`` and ``category:`` in their
front matter and are written as full blog posts to the gitignored ``website/drafts/``.
On re-import the note owns the body and every key it sets; the draft keeps the rest.
``promote`` moves a ready draft into ``website/docs/blog/posts/``, runs the guard,
pytest and a strict build, and rolls back if any of them fail. It never runs git.

Vault path: --vault > env ABM_OBSIDIAN_VAULT > ABM_OBSIDIAN_VAULT in .env > default.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown.extensions.toc import slugify as toc_slugify

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VAULT = Path("/mnt/c/Users/markc/iCloudDrive/iCloud~md~obsidian/ABM Blog Post")
MARK = "TODO(publish)"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif"}
DRAFT_ONLY_KEYS = ("status",)
PASSTHROUGH = (
    "slug", "summary", "keywords", "key_points", "prerequisites", "villain",
    "series", "series_part", "series_total", "start_here",
)
AUTHOR_KEYS = {"status", "category", "categories", "tags", "title", "description"}
REQUIRED = (
    "date", "categories", "tags", "slug", "description", "keywords",
    "summary", "key_points", "prerequisites", "image", "dummy", "authors",
)
FENCE = re.compile(r"^(`{3,}|~{3,})[^\n]*\n.*?^\1[ \t]*$", re.M | re.S)
INLINE = re.compile(r"(`+)[^\n]+?\1")
FRONT = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.M | re.S)
EMBED = re.compile(r"!\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
COMMENT = re.compile(r"%%.*?%%", re.S)


class PipelineError(Exception):
    """A note, draft or path that the pipeline refuses to handle."""


@dataclass
class Paths:
    vault: Path
    drafts: Path
    docs: Path
    config: Path
    repo: Path = ROOT  # every write must resolve inside this checkout; tests inject a tmp root

    @property
    def posts(self):
        return self.docs / "blog" / "posts"

    @property
    def images(self):
        return self.docs / "assets" / "images" / "blog"

    @property
    def draft_posts(self):
        return self.drafts / "posts"

    @property
    def state_file(self):
        return self.drafts / ".import_state.json"


def default_paths(vault=None, env_file=ROOT / ".env"):
    return Paths(
        vault=resolve_vault(vault, env_file),
        drafts=Path(os.environ.get("ABM_DRAFTS_DIR") or ROOT / "website" / "drafts"),
        docs=ROOT / "website" / "docs",
        config=ROOT / "website" / "mkdocs.yml",
    )


def resolve_vault(cli=None, env_file=ROOT / ".env"):
    if cli:
        return Path(cli)
    if os.environ.get("ABM_OBSIDIAN_VAULT"):
        return Path(os.environ["ABM_OBSIDIAN_VAULT"])
    if Path(env_file).is_file():
        from dotenv import dotenv_values

        value = dotenv_values(env_file).get("ABM_OBSIDIAN_VAULT")
        if value:
            return Path(value)
    return DEFAULT_VAULT


# ---------------------------------------------------------------- guarded writes

def _inside(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def refuse_draft_symlinks(paths):
    """Simple rule: nothing under the drafts folder (or the folder itself) may be a symlink."""
    root = Path(paths.drafts)
    found = [root] if root.is_symlink() else []
    if root.is_dir() and not found:
        for folder, dirs, files in os.walk(root):
            found += [Path(folder) / n for n in dirs + files if (Path(folder) / n).is_symlink()]
    if found:
        raise PipelineError(f"symlinks are not allowed under the drafts folder {root}: "
                            + ", ".join(str(p) for p in found[:5]) + " (replace them with real files)")


class Writer:
    """The only way this script writes, moves or deletes anything."""

    def __init__(self, paths, dry_run=False):
        self.dry_run = dry_run
        self.vault = Path(paths.vault).resolve()
        repo = Path(paths.repo).resolve()
        self.allowed = []
        for name, root in (("drafts", paths.drafts), ("posts", paths.posts), ("assets", paths.images)):
            resolved = Path(root).resolve()  # follows a symlinked root to where it really points
            if not _inside(resolved, repo):
                raise PipelineError(f"{name} folder {root} resolves to {resolved}, outside the checkout {repo}")
            if _inside(resolved, self.vault) or _inside(self.vault, resolved):
                raise PipelineError(f"{name} folder {root} overlaps the vault {self.vault}")
            self.allowed.append(resolved)
        self.docs = (Path(paths.docs) / "assets").resolve()
        refuse_draft_symlinks(paths)
        docs_root = Path(paths.docs).resolve()
        if _inside(self.allowed[0], docs_root) or _inside(docs_root, self.allowed[0]):
            raise PipelineError(f"drafts folder {paths.drafts} overlaps the published docs {docs_root}; "
                                "drafts must live outside website/docs (default website/drafts)")

    def check(self, dest):
        dest = Path(dest)
        resolved = (dest.parent.resolve() / dest.name)
        if dest.is_symlink() or dest.exists():
            resolved = dest.resolve()
        if _inside(resolved, self.vault):
            raise PipelineError(f"refusing to write inside the vault: {dest}")
        if not any(_inside(resolved, root) for root in self.allowed):
            raise PipelineError(f"refusing to write outside drafts/posts/assets: {dest}")
        return resolved

    def _mkdir(self, directory):
        self.check(directory / "x")
        directory.mkdir(parents=True, exist_ok=True)

    def write_bytes(self, dest, data):
        dest = Path(dest)
        self.check(dest)
        if self.dry_run:
            return
        self._mkdir(dest.parent)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-", suffix=dest.suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def write_text(self, dest, text):
        self.write_bytes(dest, text.encode("utf-8"))

    def copy(self, src, dest):
        self.write_bytes(dest, Path(src).read_bytes())

    def restore(self, dest, saved):
        """Put back a file captured by snapshot(): bytes, mode and timestamps; or remove it."""
        if saved is None:
            self.remove(dest)
            return
        data, stat = saved
        self.write_bytes(dest, data)
        if not self.dry_run:
            os.chmod(dest, stat.st_mode & 0o7777)
            os.utime(dest, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    def restore_dir_times(self, directory, stat):
        """Timestamps only: a folder in an allowed root, or a parent of one inside docs/."""
        resolved = Path(directory).resolve()
        if not (_inside(resolved, self.docs.parent) and any(_inside(r, resolved) for r in self.allowed)):
            self.check(Path(directory) / "x")
        if not self.dry_run and Path(directory).is_dir():
            os.utime(directory, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    @staticmethod
    def snapshot(path):
        path = Path(path)
        return (path.read_bytes(), path.stat()) if path.is_file() else None

    def remove(self, dest):
        dest = Path(dest)
        self.check(dest)
        if not self.dry_run and (dest.exists() or dest.is_symlink()):
            dest.unlink()

    def rmdir_if_empty(self, directory):
        """Remove an empty folder inside an allowed root, or an empty parent of one under docs."""
        directory = Path(directory)
        resolved = directory.resolve()
        parent_of_root = any(_inside(root, resolved) for root in self.allowed) and _inside(resolved, self.docs)
        if not parent_of_root:
            self.check(directory / "x")
        if not self.dry_run and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


# ---------------------------------------------------------------- parsing helpers

def sha256(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def normalise(text):
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def split_front_matter(text):
    """Return (meta or None, body). Raises PipelineError on bad front matter."""
    text = normalise(text)
    match = FRONT.match(text)
    if not match:
        if re.match(r"\A---[ \t]*\n", text):
            raise PipelineError("front matter is not closed with ---")
        return None, text
    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError as error:
        raise PipelineError(f"front matter is not valid YAML ({error.__class__.__name__})")
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise PipelineError("front matter must be a mapping of key: value")
    return meta, text[match.end():]


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def dump_post(meta, body):
    header = yaml.dump(meta, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)
    return f"---\n{header}---\n\n{body.strip(chr(10))}\n"


def slugify(text):
    ascii_text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def _ignore_python_tags(loader, suffix, node):
    return None


class _ConfigLoader(yaml.SafeLoader):
    pass


_ConfigLoader.add_multi_constructor("tag:yaml.org,2002:python/", _ignore_python_tags)
_ConfigLoader.add_multi_constructor("!", _ignore_python_tags)


def allowed_categories(config_file):
    config = yaml.load(Path(config_file).read_text(encoding="utf-8"), Loader=_ConfigLoader) or {}
    for plugin in config.get("plugins", []):
        if isinstance(plugin, dict) and "blog" in plugin:
            return list((plugin["blog"] or {}).get("categories_allowed") or [])
    return []


def known_authors(docs):
    path = Path(docs) / "blog" / ".authors.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return list(((data or {}).get("authors") or {}).keys())


def outside_code(text, fn):
    """Apply fn to the parts of text that are not fenced or inline code."""
    out, last = [], 0
    for match in FENCE.finditer(text):
        out.append(_outside_inline(text[last:match.start()], fn))
        out.append(match.group(0))
        last = match.end()
    out.append(_outside_inline(text[last:], fn))
    return "".join(out)


def _outside_inline(text, fn):
    out, last = [], 0
    for match in INLINE.finditer(text):
        out.append(fn(text[last:match.start()]))
        out.append(match.group(0))
        last = match.end()
    out.append(fn(text[last:]))
    return "".join(out)


def code_free(text):
    return INLINE.sub("", FENCE.sub("", text))


def body_hash(body):
    return sha256(body.strip("\n") + "\n")


def h1s(body):
    return re.findall(r"^#\s+(\S.*)$", FENCE.sub("", body), re.M)


def tags_list(value):
    if value is None:
        return []
    items = value if isinstance(value, list) else str(value).split(",")
    return [str(tag).strip().lstrip("#").strip() for tag in items if str(tag).strip().lstrip("#").strip()]


def read_state(paths):
    try:
        return json.loads(paths.state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(writer, paths, state):
    writer.write_text(paths.state_file, json.dumps(state, indent=2, sort_keys=True) + "\n")


def published_posts(paths):
    """{slug: path} for every published post (slug field, else file stem)."""
    found = {}
    if paths.posts.is_dir():
        for path in sorted(paths.posts.rglob("*.md")):
            try:
                meta, _ = split_front_matter(path.read_text(encoding="utf-8"))
            except (PipelineError, OSError, UnicodeDecodeError):
                meta = None
            slug = (meta or {}).get("slug") or path.stem
            found.setdefault(str(slug), path)
    return found


# ---------------------------------------------------------------- vault reading

def discover(vault):
    vault = Path(vault)
    if not vault.is_dir():
        raise PipelineError(f"vault not found: {vault} (set --vault or ABM_OBSIDIAN_VAULT)")
    notes = []
    for path in vault.rglob("*.md"):
        rel = path.relative_to(vault)
        if any(part.startswith(".") for part in rel.parts) or not path.is_file():
            continue
        notes.append(rel)
    return sorted(notes, key=lambda rel: rel.as_posix())


def vault_files(vault):
    """{casefolded basename: path} for attachments, first match in sorted order."""
    index = {}
    for path in sorted(Path(vault).rglob("*")):
        rel = path.relative_to(vault)
        if path.is_file() and not any(part.startswith(".") for part in rel.parts):
            index.setdefault(path.name.casefold(), path)
    return index


@dataclass
class Note:
    rel: str
    source_sha: str
    meta: dict
    body: str
    title: str
    slug: str
    category: str


def parse_note(vault, rel, categories):
    """Read and validate one note. Returns a Note or raises PipelineError."""
    path = Path(vault) / rel
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise PipelineError(f"unreadable ({error.__class__.__name__}); is it downloaded from iCloud?")
    meta, body = split_front_matter(text)
    if meta is None:
        raise PipelineError("no front matter (add status: and category: to opt in)")
    status = meta.get("status")
    if status is None or str(status).strip() == "":
        raise PipelineError("no status: (use status: draft or status: ready)")
    if str(status).strip().lower() not in {"draft", "ready"}:
        raise PipelineError(f"status {status!r} is not draft or ready")
    category = meta.get("category", meta.get("categories"))
    if isinstance(category, list):
        if len(category) != 1:
            raise PipelineError(f"category must be exactly one of: {', '.join(categories)}")
        category = category[0]
    if category is None or str(category).strip() == "":
        raise PipelineError(f"no category: (use one of: {', '.join(categories)})")
    canonical = {c.casefold(): c for c in categories}.get(str(category).strip().casefold())
    if canonical is None:
        raise PipelineError(f"category {category!r} is not allowed (use one of: {', '.join(categories)})")
    title = str(meta.get("title") or Path(rel).stem).strip()
    slug = slugify(meta.get("slug") or title)
    if not slug:  # e.g. a title entirely in Japanese: stable, valid, and replaceable with slug:
        slug = f"post-{sha256(title)[:8]}"
    return Note(Path(rel).as_posix(), sha256(raw), meta, body, title, slug, canonical)


# ---------------------------------------------------------------- conversion

def convert_body(note, targets, attachments, warnings):
    """Convert Obsidian syntax. Returns (body, [(src, asset path relative to drafts)])."""
    copies = []

    def embed(match):
        name, option = match.group(1).strip(), (match.group(2) or "").strip()
        if Path(name).suffix.lower() not in IMAGE_EXTS:
            warnings.append(f"embedded note ![[{name}]] is not supported")
            return f'{MARK}: embedded note "{name}" is not supported'
        src = attachments.get(Path(name).name.casefold())
        if src is None:
            warnings.append(f"image {name} not found in the vault")
            return f"{MARK}: missing image {name}"
        safe = (slugify(Path(name).stem) or "image") + Path(name).suffix.lower()
        rel = f"assets/images/blog/{note.slug}/{safe}"
        copies.append((src, rel))
        size = re.fullmatch(r"(\d+)(?:x(\d+))?", option)
        alt = Path(name).stem if (size or not option) else option
        attrs = ""
        if size:
            attrs = f'{{ width="{size.group(1)}"' + (f' height="{size.group(2)}"' if size.group(2) else "") + " }"
        return f"![{alt}](../../{rel}){attrs}"

    def link(match):
        name, alias = match.group(1).strip(), (match.group(2) or "").strip()
        text = alias or name
        target = targets.get(Path(name).stem.casefold())
        if target and target != f"{note.slug}.md":
            heading = re.match(r"\[\[[^\]|#]+#([^\]|]+)", match.group(0))
            anchor = f"#{toc_slugify(heading.group(1).strip(), '-')}" if heading else ""
            return f"[{text}]({target}{anchor})"
        warnings.append(f"[[{name}]] is not a blog post; converted to plain text")
        return text

    def convert(chunk):
        chunk = COMMENT.sub("", chunk)
        chunk = EMBED.sub(embed, chunk)
        return WIKILINK.sub(link, chunk)

    body = outside_code(normalise(note.body), convert).strip("\n")
    headings = h1s(body)
    if not headings:
        body = f"# {note.title}\n\n{body}".rstrip("\n")
    elif headings[0].strip() != note.title:
        warnings.append(f"H1 {headings[0].strip()!r} differs from title {note.title!r}")
    if "<!-- more -->" not in code_free(body):
        body = insert_more(body)
    return body + "\n", copies


def insert_more(body):
    """Add <!-- more --> after the first block below the H1, never inside a code fence."""
    lines = body.split("\n")
    fence_open = re.compile(r"^(`{3,}|~{3,})")
    i = next((n for n, line in enumerate(FENCE.sub(lambda m: "\n" * m.group(0).count("\n"), body).split("\n"))
              if re.match(r"^#\s", line)), -1) + 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines):
        return body + "\n\n<!-- more -->"
    opened = fence_open.match(lines[i])
    if opened:  # the first block is a code fence: the break goes after its closing line
        i += 1
        while i < len(lines) and not re.match(rf"^{re.escape(opened.group(1))}[ \t]*$", lines[i]):
            i += 1
        i += 1
    else:
        while i < len(lines) and lines[i].strip() and not fence_open.match(lines[i]):
            i += 1
    return "\n".join(lines[:i] + ["", "<!-- more -->"] + lines[i:])


def build_meta(note, existing, authors, today):
    """Full front matter. The note wins for keys it sets; existing draft keeps the rest."""
    placeholder = {
        "summary": f"{MARK}: two or three factual sentences for agents.",
        "keywords": [f"{MARK}: primary keyword", f"{MARK}: secondary keyword"],
        "key_points": [f"{MARK}: concrete takeaway"] * 3,
    }
    base = {
        "title": note.title,
        "date": {"created": today, "updated": today},
        "categories": [note.category],
        "tags": [],
        "slug": note.slug,
        "description": f"{MARK}: 120-170 characters including the primary keyword.",
        "keywords": placeholder["keywords"],
        "summary": placeholder["summary"],
        "key_points": placeholder["key_points"],
        "prerequisites": [],
        "image": f"assets/images/blog/{note.slug}.webp",
        "dummy": False,
        "authors": ["abm"] if "abm" in authors or not authors else [authors[0]],
    }
    meta = {**base, **(existing or {})}
    if existing:
        created = (existing.get("date") or {}).get("created", today)
        meta["date"] = {"created": created, "updated": today}
    meta["title"] = note.title
    meta["categories"] = [note.category]
    meta["slug"] = note.slug
    meta["status"] = str(note.meta["status"]).strip().lower()
    if "tags" in note.meta:
        meta["tags"] = tags_list(note.meta["tags"])
    if note.meta.get("description"):
        meta["description"] = " ".join(str(note.meta["description"]).split())
    for key in PASSTHROUGH:
        if key in note.meta and key != "slug":
            meta[key] = note.meta[key]
    return meta


# ---------------------------------------------------------------- import

def import_notes(paths, only=(), force=False, dry_run=False, today=None, out=print):
    """Import notes from the vault. Returns an exit code (1 if any conflict/invalid)."""
    today = today or date.today()
    writer = Writer(paths, dry_run=dry_run)
    categories = allowed_categories(paths.config)
    authors = known_authors(paths.docs)
    state = read_state(paths)
    published = published_posts(paths)
    attachments = vault_files(paths.vault)
    code = 0

    vault_id = str(Path(paths.vault).resolve())
    all_notes = discover(paths.vault)
    discovered = {rel.as_posix() for rel in all_notes}

    def other_owner(slug, me):
        """Another note that owns this slug: it still exists, or its draft or post does."""
        for rel, other in state.items():
            if rel != me and other.get("slug") == slug and (
                rel in discovered or other.get("published") or (paths.draft_posts / f"{slug}.md").exists()
            ):
                return rel
        return None

    notes, seen = [], {}
    for rel in all_notes:
        if only and rel.name not in only and rel.stem not in only and rel.as_posix() not in only:
            continue
        try:
            note = parse_note(paths.vault, rel, categories)
        except PipelineError as error:
            out(f"skipped  {rel.as_posix()}: {error}")
            if "no front matter" not in str(error):
                code = 1
            continue
        entry = state.get(note.rel) or {}
        if entry.get("vault", vault_id) != vault_id:  # records belong to the vault that made them
            out(f"skipped  {note.rel}: its draft/post {entry.get('slug')!r} was imported from another "
                f"vault ({entry['vault']}); rename the note or use a separate --drafts-dir")
            code = 1
            continue
        note.slug = entry.get("slug", note.slug)
        owner = seen.get(note.slug) or other_owner(note.slug, note.rel)
        if owner:
            out(f"skipped  {note.rel}: slug {note.slug!r} is already used by {owner}; set slug: in the "
                f"note (--force never takes over another note's draft)")
            code = 1
            continue
        if note.slug in published and not entry.get("published"):
            out(f"skipped  {note.rel}: slug {note.slug!r} is already used by published post "
                f"{published[note.slug].name}; set slug: in the note")
            code = 1
            continue
        seen[note.slug] = note.rel
        notes.append(note)

    targets = {path.stem.casefold(): path.name for path in published.values()}
    for slug, path in published.items():
        targets.setdefault(slug.casefold(), path.name)
    for note in notes:
        targets[Path(note.rel).stem.casefold()] = f"{note.slug}.md"
        targets[note.title.casefold()] = f"{note.slug}.md"

    for note in notes:
        entry = state.get(note.rel) or {}
        draft = paths.draft_posts / f"{note.slug}.md"
        if entry.get("source_sha256") == note.source_sha and (draft.exists() or entry.get("published")):
            out(f"{'published' if entry.get('published') and not draft.exists() else 'unchanged'}"
                f" {note.rel}")
            continue
        existing, action = None, "created"
        if draft.exists():
            existing, draft_body = split_front_matter(draft.read_text(encoding="utf-8"))
            edited = not entry or body_hash(draft_body) != entry.get("body_sha256")
            if edited and not force:
                out(f"conflict {note.rel}: draft body of {draft.name} was edited locally. Move the "
                    f"edits into Obsidian, or re-run with --force (saves a .bak first)")
                code = 1
                continue
            if edited:
                backup = draft.with_name(f"{draft.name}.bak-{datetime.now():%Y%m%d-%H%M%S-%f}")
                writer.copy(draft, backup)
                out(f"backup   {backup.name}")
            action = "updated"
        warnings = []
        body, copies = convert_body(note, targets, attachments, warnings)
        meta = build_meta(note, existing, authors, today)
        if entry.get("published") and not existing:
            action = "created (update of a published post; promote with --replace)"
        for src, rel in copies:
            writer.copy(src, paths.drafts / rel)
        writer.write_text(draft, dump_post(meta, body))
        for rel in [r for r, other in state.items() if r != note.rel and other.get("slug") == note.slug]:
            del state[rel]  # stale: other_owner() found no live note, draft or post behind it
        state[note.rel] = {
            "slug": note.slug, "source_sha256": note.source_sha,
            "body_sha256": body_hash(body), "published": bool(entry.get("published")),
            "vault": vault_id,
        }
        if not dry_run:
            save_state(writer, paths, state)
        out(f"{action} {note.rel} -> {draft.relative_to(paths.drafts.parent).as_posix()}")
        for warning in warnings:
            out(f"  warning: {warning}")
    if dry_run:
        out("(dry run: nothing written)")
    return code


# ---------------------------------------------------------------- validation

def _load_guard():
    spec = importlib.util.spec_from_file_location("check_no_dummy_posts", ROOT / "scripts" / "check_no_dummy_posts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def draft_problems(paths, draft, meta, body, text):
    """Every reason this draft cannot be published, as readable strings."""
    problems = []
    categories = allowed_categories(paths.config)
    if meta.get("status") != "ready":
        problems.append(f"status is {meta.get('status')!r}, not 'ready' (set status: ready in the note, then import)")
    count = text.count(MARK)
    if count:
        fields = [k for k, v in meta.items() if MARK in json.dumps(v, default=str)]
        where = ", ".join(fields + (["body"] if MARK in body else []))
        problems.append(f"{count} {MARK} placeholder(s) remain in: {where}")
    cleaned = code_free(body)
    if "[[" in cleaned or "%%" in cleaned:
        problems.append("leftover Obsidian syntax ([[...]] or %%) in the body")
    missing = [key for key in REQUIRED if key not in meta]
    if missing:
        problems.append(f"missing keys: {', '.join(missing)}")
    cats = meta.get("categories") or []
    if not (isinstance(cats, list) and len(cats) == 1 and cats[0] in categories):
        problems.append(f"categories must be exactly one of: {', '.join(categories)}")
    tags = meta.get("tags")
    if tags is not None and not isinstance(tags, list):
        problems.append(f"tags must be a list, not {tags!r}")
    elif any(str(tag).casefold() == "test" for tag in tags or []):
        problems.append("tags include 'test' (remove the test tag)")
    description = " ".join(str(meta.get("description") or "").split())
    if MARK not in description and not 120 <= len(description) <= 170:
        problems.append(f"description is {len(description)} chars (need 120-170)")
    keywords = meta.get("keywords") or []
    if not (isinstance(keywords, list) and len(keywords) >= 2 and all(isinstance(k, str) and k.strip() for k in keywords)):
        problems.append("keywords need at least two non-empty entries")
    if not (isinstance(meta.get("key_points"), list) and 3 <= len(meta["key_points"]) <= 5):
        problems.append("key_points need 3-5 entries")
    if not (isinstance(meta.get("prerequisites", []), list) and len(meta.get("prerequisites") or []) <= 3):
        problems.append("prerequisites need 0-3 entries")
    if not str(meta.get("summary") or "").strip():
        problems.append("summary is empty")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", str(meta.get("slug") or "")):
        problems.append(f"slug {meta.get('slug')!r} is not kebab-case")
    dates = meta.get("date") if isinstance(meta.get("date"), dict) else {}
    try:
        for key in ("created", "updated"):
            datetime.fromisoformat(str(dates[key]))
    except (KeyError, ValueError):
        problems.append("date.created and date.updated must be ISO dates")
    if meta.get("dummy") is not False:
        problems.append("dummy must be false for a real post")
    authors = known_authors(paths.docs)
    listed = meta.get("authors")
    if not (isinstance(listed, list) and listed and all(str(a) in authors for a in listed)):
        problems.append(f"authors must be a list of authors in blog/.authors.yml ({', '.join(authors)})")
    headings = h1s(body)
    if len(headings) != 1:
        problems.append(f"body needs exactly one H1 (found {len(headings)})")
    image = str(meta.get("image") or "")
    if not image or not ((paths.drafts / image).is_file() or (paths.docs / image).is_file()):
        problems.append(f"hero image missing: {image or '(no image key)'} "
                        f"(install with scripts/hero_prompt.py {draft.as_posix()} --install IMAGE)")
    for target in broken_links(paths, body):
        problems.append(f"broken link: {target}")
    try:
        guard = _load_guard()
        problems += [p.split(": ", 1)[-1] for p in guard.villain_problems(paths.draft_posts)
                     if p.startswith(str(draft))]
    except Exception as error:  # a hand-edited draft must not hide the other reasons
        problems.append(f"villain check could not run ({error.__class__.__name__}: {error})")
    return problems


def broken_links(paths, body):
    text = FENCE.sub("", body)
    links = re.findall(r"!?\[[^\]]*\]\(\s*<?([^\s)>]+)>?", text)
    links += re.findall(r"^\s*\[[^\]]+\]:\s*<?([^\s>]+)", text, re.M)
    broken = []
    for link in links:
        target = urlsplit(link)
        if target.scheme or target.netloc or not target.path or MARK in link:
            continue
        relative = unquote(target.path)
        resolved = (paths.docs / relative.lstrip("/")) if relative.startswith("/") else (paths.posts / relative)
        resolved = Path(os.path.normpath(resolved))
        candidates = [resolved, resolved / "index.md", resolved.with_suffix(".md")]
        if _inside(resolved, Path(os.path.normpath(paths.docs))):
            candidates.append(paths.drafts / resolved.relative_to(Path(os.path.normpath(paths.docs))))
        if not any(candidate.exists() for candidate in candidates):
            broken.append(link)
    return broken


# ---------------------------------------------------------------- status

def status(paths, out=print):
    refuse_draft_symlinks(paths)
    categories = allowed_categories(paths.config)
    state = read_state(paths)
    for rel in discover(paths.vault):
        try:
            note = parse_note(paths.vault, rel, categories)
        except PipelineError as error:
            out(f"skipped    {rel.as_posix()}: {error}")
            continue
        entry = state.get(note.rel) or {}
        slug = entry.get("slug", note.slug)
        draft = paths.draft_posts / f"{slug}.md"
        if not entry:
            label = "new"
        elif entry.get("source_sha256") != note.source_sha:
            label = "changed"
        elif draft.exists():
            label = "imported"
        else:
            label = "published" if entry.get("published") else "missing draft"
        out(f"{label:<10} {note.rel} ({note.meta.get('status')}) -> {slug}")
        if draft.exists():
            text = draft.read_text(encoding="utf-8")
            meta, body = split_front_matter(text)
            if entry and body_hash(body) != entry.get("body_sha256"):
                out("           draft body edited locally (a changed note will conflict)")
            for problem in draft_problems(paths, draft, meta, body, text):
                out(f"           blocks promote: {problem}")
    discovered = {rel.as_posix() for rel in discover(paths.vault)}
    for rel, entry in sorted(state.items()):
        if rel not in discovered:
            draft = paths.draft_posts / f"{entry.get('slug')}.md"
            where = f"draft {draft.name} still exists" if draft.exists() else (
                "published" if entry.get("published") else "no draft")
            out(f"{'orphan':<10} {rel} (note not found in the vault; renamed or deleted?) "
                f"-> {entry.get('slug')}: {where}")
    recorded = {entry.get("slug") for entry in state.values()}
    if paths.draft_posts.is_dir():
        for draft in sorted(paths.draft_posts.glob("*.md")):
            if draft.stem not in recorded:
                out(f"{'untracked':<10} {draft.name} (no import record; not from this vault)")
    return 0


# ---------------------------------------------------------------- promote

def run_checks(paths, skip_tests=False):
    """Guard, pytest and a strict build, with preview flags removed."""
    env = {k: v for k, v in os.environ.items() if k not in {"ABM_SAMPLES", "ABM_DRAFTS"}}
    results = []

    def run(name, cmd, timeout=600):
        try:
            proc = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, timeout=timeout)
            lines = (proc.stdout + proc.stderr).strip().splitlines() or [""]
            failed = [line.strip() for line in lines if line.startswith(("FAILED ", "ERROR "))]
            detail = "\n    ".join([lines[-1], *failed[:10]]) if proc.returncode else lines[-1]
            results.append((name, proc.returncode == 0, detail))
        except subprocess.TimeoutExpired:
            results.append((name, False, f"timed out after {timeout}s"))
        except OSError as error:
            results.append((name, False, f"could not start ({error})"))

    run("production guard", [sys.executable, "scripts/check_no_dummy_posts.py", str(paths.posts)])
    if not skip_tests:
        run("pytest", [sys.executable, "-m", "pytest", "-q", "-rfE"])
    with tempfile.TemporaryDirectory() as site:
        run("strict build", [sys.executable, "-m", "mkdocs", "build", "--strict", "-q",
                             "-f", str(paths.config), "-d", site], timeout=300)
    return results


class _ChecksFailed(Exception):
    """The guard, pytest or the build reported a failure."""


def find_draft(paths, target, state):
    target = str(target).removesuffix(".md")
    for rel, entry in state.items():
        if target in {rel, rel.removesuffix(".md"), Path(rel).stem, entry.get("slug")}:
            return rel, entry, paths.draft_posts / f"{entry['slug']}.md"
    return None, {}, paths.draft_posts / f"{slugify(target)}.md"


def promote(paths, target, replace=False, dry_run=False, skip_tests=False,
            runner=run_checks, today=None, out=print):
    today = today or date.today()
    Writer(paths)  # containment and no-symlinks-under-drafts rules, before anything is read
    state = read_state(paths)
    rel, entry, draft = find_draft(paths, target, state)
    if not draft.is_file():
        out(f"Refused: no draft found for {target!r} in {paths.draft_posts} (run import first)")
        return 1
    text = draft.read_text(encoding="utf-8")
    meta, body = split_front_matter(text)
    meta = meta or {}
    problems = []
    if rel is None:
        problems.append("draft has no import record; re-run import")
    else:
        try:
            current = sha256((Path(paths.vault) / rel).read_bytes())
        except OSError:
            current = None
        if current is None:
            problems.append(f"note {rel} is not readable in the vault")
        elif current != entry.get("source_sha256"):
            problems.append(f"note {rel} changed since import; re-run import")
        if entry.get("vault") and entry["vault"] != str(Path(paths.vault).resolve()):
            problems.append(f"draft was imported from another vault ({entry['vault']})")
        if meta.get("slug") != entry.get("slug"):
            problems.append(f"draft slug {meta.get('slug')!r} differs from the imported slug "
                            f"{entry.get('slug')!r}; the slug is fixed at first import")
    problems += draft_problems(paths, draft, meta, body, text)

    slug = str(meta.get("slug") or draft.stem)
    dest = paths.posts / f"{slug}.md"
    published = published_posts(paths)
    owner = published.get(slug)
    existing_meta = None
    if dest.exists() or owner:
        clash = owner or dest
        if not replace:
            problems.append(f"slug {slug!r} is already published at {clash.name}; "
                            "use --replace if this is an update of that post")
        elif not entry.get("published") or (owner and owner != dest):
            problems.append(f"--replace refused: {clash.name} was not published from this note")
        else:
            existing_meta, _ = split_front_matter(dest.read_text(encoding="utf-8"))
    elif replace:
        problems.append(f"--replace given but nothing is published at {dest.name}")

    if problems:
        out(f"Refused: {draft.name} cannot be promoted:")
        for problem in problems:
            out(f"  - {problem}")
        return 1
    if dry_run:
        out(f"Dry run: {draft.name} passes all static checks.")
        return 0

    created = today
    if existing_meta:
        created = (existing_meta.get("date") or {}).get("created", today)
        if isinstance(created, str):  # a hand-quoted "2024-07-08" would fail the blog plugin
            try:
                created = datetime.fromisoformat(created).date()
            except ValueError:
                pass  # left as is; the strict build reports it and promote rolls back
    public = {k: v for k, v in meta.items() if k not in DRAFT_ONLY_KEYS}
    public["date"] = {"created": created, "updated": today}

    image = str(meta["image"])
    moves = []
    if (paths.drafts / image).is_file():
        moves.append((paths.drafts / image, paths.docs / image))
    asset_dir = paths.drafts / "assets" / "images" / "blog" / slug
    if asset_dir.is_dir():
        for src in sorted(asset_dir.rglob("*")):
            if src.is_file():
                moves.append((src, paths.docs / src.relative_to(paths.drafts)))

    writer = Writer(paths)
    targets = [dest] + [d for _, d in moves]
    removals = [draft] + [src for src, _ in moves]
    links = [p for p in targets + removals + [paths.state_file] if p.is_symlink()]
    if links:  # simple rule: promote never touches a symlink, so it never has to restore one
        out("Refused: promote will not touch symlinks: " + ", ".join(str(p) for p in links))
        return 1
    # Everything the transaction may touch, captured first so any failure restores it exactly.
    saved = {path: Writer.snapshot(path) for path in targets + removals + [paths.state_file]}
    created_dirs = []
    for path in targets:
        parent = path.parent
        while not parent.exists() and parent != paths.docs:
            created_dirs.append(parent)
            parent = parent.parent
    folders = {p.parent for p in saved} | {d.parent for d in created_dirs}
    dir_times = {d: d.stat() for d in folders if d.is_dir()}

    def rollback():
        """Restore everything; returns False if any step failed (each failure is printed)."""
        ok = True
        steps = [(lambda p=p, s=s: writer.restore(p, s), f"restore {p}") for p, s in saved.items()]
        steps += [(lambda d=d: writer.rmdir_if_empty(d), f"remove {d}")
                  for d in sorted(set(created_dirs), key=lambda p: len(p.parts), reverse=True)]
        steps += [(lambda d=d, s=s: writer.restore_dir_times(d, s), f"restore times of {d}")
                  for d, s in dir_times.items()]
        for step, label in steps:
            try:
                step()
            except Exception as error:  # keep restoring the rest; report what could not be
                out(f"  rollback could not {label}: {error}")
                ok = False
        if not ok:
            out("  ROLLBACK INCOMPLETE: check the paths above by hand.")
        return ok

    try:
        writer.write_text(dest, dump_post(public, body))
        for src, target_path in moves:
            writer.copy(src, target_path)
        results = runner(paths, skip_tests)
        for name, ok, detail in results:
            out(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))
        if not results or not all(ok for _, ok, _ in results):
            raise _ChecksFailed()
        if rel is not None:
            state[rel] = {**entry, "published": True}
            save_state(writer, paths, state)
        for path in removals:
            writer.remove(path)
        if asset_dir.is_dir():
            writer.rmdir_if_empty(asset_dir)
    except _ChecksFailed:
        done = rollback()
        out(f"Refused: checks failed; {dest.name} "
            + ("rolled back and the draft kept." if done else "rollback INCOMPLETE (see above)."))
        return 1
    except Exception as error:
        done = rollback()
        out(f"Refused: promote failed ({error.__class__.__name__}: {error}); "
            + ("every change was rolled back and the draft kept." if done
               else "rollback INCOMPLETE (see above)."))
        return 1
    except BaseException:  # Ctrl+C and friends: undo, then let them through
        rollback()
        raise
    added = " ".join(sorted({t.relative_to(ROOT).as_posix() if _inside(t.resolve(), ROOT) else t.as_posix()
                             for t in targets}))
    out(f"Promoted {draft.name} -> {dest}")
    out("Nothing was committed. Review, then run:")
    out(f"  git add {added}")
    return 0


# ---------------------------------------------------------------- CLI

def main(argv=None, paths=None, runner=run_checks):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="create or refresh drafts from the vault")
    imp.add_argument("notes", nargs="*", help="only these notes (file name or stem)")
    imp.add_argument("--force", action="store_true", help="overwrite conflicting drafts after a .bak")
    imp.add_argument("--dry-run", action="store_true")
    st = sub.add_parser("status", help="read-only report of notes, drafts and promote blockers")
    pro = sub.add_parser("promote", help="publish a ready draft into website/docs/blog/posts/")
    pro.add_argument("target", help="draft slug or note name")
    pro.add_argument("--replace", action="store_true", help="update a post published from this note")
    pro.add_argument("--dry-run", action="store_true", help="static checks only")
    pro.add_argument("--skip-tests", action="store_true", help="skip pytest (guard and build still run)")
    for p in (imp, st, pro):
        p.add_argument("--vault", help="Obsidian vault folder (read-only)")
        p.add_argument("--drafts-dir", help="drafts folder (default website/drafts or ABM_DRAFTS_DIR)")
    args = parser.parse_args(argv)
    if paths is None:
        paths = default_paths(args.vault)
        if args.drafts_dir:
            paths.drafts = Path(args.drafts_dir)
    elif args.vault:
        paths.vault = Path(args.vault)
    try:
        if args.command == "import":
            return import_notes(paths, only=set(args.notes), force=args.force, dry_run=args.dry_run)
        if args.command == "status":
            return status(paths)
        return promote(paths, args.target, replace=args.replace, dry_run=args.dry_run,
                       skip_tests=args.skip_tests, runner=runner)
    except PipelineError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
