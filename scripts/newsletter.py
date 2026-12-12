"""Compose and preview ABM newsletter excerpts; explicitly save Buttondown drafts."""
import argparse
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from dataclasses import dataclass
from urllib.parse import urlsplit

import markdown
import yaml

if __package__:
    from .obsidian_import import MARK, PipelineError, ROOT, h1s, slugify, split_front_matter
else:
    from obsidian_import import MARK, PipelineError, ROOT, h1s, slugify, split_front_matter


class NewsletterError(ValueError):
    """An actionable newsletter error, safe to show in the CLI."""


SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
DIRECTIVE = re.compile(r"^\s*(?:!!!|\?\?\?|===|--8<--|\{\s*[.:]|\[\^.+?\]:)")
UNSAFE_TEMPLATE = re.compile(r"\{\{|\{%|\{#|<!--\s*buttondown-editor-mode", re.I)
MODE = "<!-- buttondown-editor-mode: fancy -->"
CTA_PATH = re.compile(r"/blog/\d{4}/\d{2}/\d{2}/[a-z0-9-]+/")
ASSET_PATH = re.compile(r"/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|gif)", re.I)
ISSUE_FIELDS = {
    "version", "source", "subject", "preheader", "intro", "excerpt",
    "canonical_url", "hero", "provenance", "warnings",
}


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def atomic_text(path, text):
    """Replace a regular workspace entry; mkstemp creates it with mode 0600."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise NewsletterError(f"Refusing unsafe workspace file: {path.name}")
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        # Commit the directory entry before a caller can make a remote write.
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def workspace_text(path):
    if path.is_symlink() or not path.is_file():
        raise NewsletterError(f"Missing or unsafe workspace file: {path.name}")
    return path.read_text(encoding="utf-8")


def mapping(text, label):
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError):
        raise NewsletterError(f"Invalid YAML in {label}.") from None
    if not isinstance(data, dict):
        raise NewsletterError(f"{label} must be a YAML mapping.")
    return data


def content_roots(root):
    drafts = Path(os.environ.get("ABM_DRAFTS_DIR") or root / "website/drafts").absolute()
    roots = {"draft": drafts / "posts", "published": root / "website/docs/blog/posts"}
    for kind, base in roots.items():
        if base != base.resolve() or any(parent.is_symlink() for parent in (base, *base.parents)):
            raise NewsletterError(f"Unsafe {kind} posts directory: symlinked or noncanonical path.")
    return roots


def contained(path, base):
    return path.resolve().is_relative_to(base.resolve())


def issue_location(root, slug, *, create=False):
    if not SLUG.fullmatch(slug):
        raise NewsletterError("Expected an issue slug or .newsletter/<slug>.")
    base = root / ".newsletter"
    issue = base / slug
    if any(contained(base, path.parent) or contained(path.parent, base)
           for path in content_roots(root).values()):
        raise NewsletterError("Newsletter workspace overlaps a source tree.")
    for folder in (base, issue):
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise NewsletterError("Refusing unsafe newsletter directory.")
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
    return issue


def issue_argument(root, value):
    path = Path(value)
    if value != path.name and path.absolute() != root / ".newsletter" / path.name:
        raise NewsletterError("Expected an issue slug or .newsletter/<slug> under this checkout.")
    return issue_location(root, path.name)


PRIVATE_REFERENCE = re.compile(
    r"(?i)(?:\b(?:localhost(?:\.[\w.-]+)?|127(?:\.\d+){3}|0\.0\.0\.0)(?:[:/][^\s<>]*)?"
    r"|\[::1\]|\bfile:[^\s<>]+"
    r"|/(?:drafts|preview|samples)(?=[/\s<>,.;:!?)]|$)"
    r"|(?<![\w:/])(?:[a-z]:[\\/]|~/|\\\\)[\w.~%-]+"
    r"|(?<![\w:/])/[\w.~%-]+(?:/[\w.~%-]+|\.[\w%-]+)"
    r"|(?<![\w:/])/(?:home|tmp|var|mnt|etc|Users|workspace)\b)"
)
BLOCK_TAGS = {"p", "li", "blockquote", "div", "ul", "ol", "br", "hr"}
DROP_TAGS = {"script", "style", "iframe", "pre", "table"}


class DisplayText(HTMLParser):
    """Keep text nodes only; no source markup or link destinations survive."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in DROP_TAGS:
            self.hidden.append(tag)
        elif not self.hidden and tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def decoded_has(pattern, value):
    while True:
        if pattern.search(value):
            return True
        decoded = html.unescape(value)
        if decoded == value:
            return False
        value = decoded


def prose(text):
    """Convert common source formatting to text, never to active email markup."""
    text = re.sub(r"<!--.*?(?:-->|$)|%%.*?(?:%%|$)", "", text, flags=re.S)
    text = re.sub(r"!?\[\[([^\]\n]*)\]\]", lambda m: m[1].split("|")[-1], text)
    text = re.sub(r"\[\^[^\]\n]+\]|\{[.:][^}\n]*\}|:[a-zA-Z][a-zA-Z0-9_+-]*:", "", text)
    # Markdown's generated tags delimit real blocks; source HTML is never rendered.
    parser = DisplayText()
    parser.feed(markdown.markdown(text, extensions=["tables", "attr_list"]).replace("\n", " "))
    parser.close()
    return "\n".join(line for raw in "".join(parser.parts).splitlines() if (line := " ".join(raw.split())))


def paragraphs(body):
    before, after, block = [], [], []
    target = before
    fence = None
    warnings = set()

    def flush():
        if not block:
            return
        raw = "\n".join(block)
        block.clear()
        if MARK in raw:
            warnings.add("Omitted source prose containing a publication placeholder.")
        elif decoded_has(UNSAFE_TEMPLATE, raw):
            warnings.add("Omitted source prose containing template syntax; review the excerpt against the source.")
        else:
            text = prose(raw)
            if decoded_has(PRIVATE_REFERENCE, text):
                warnings.add("Omitted source prose containing a local URL or filesystem path.")
            elif text:
                # Preserve paragraph/list/quote boundaries, not Markdown's soft line wraps.
                target.extend(text.split("\n"))

    # Remove multiline HTML/comments except the excerpt marker.
    body = re.sub(r"<(?:script|style|iframe|pre)\b[^>]*>.*?(?:</(?:script|style|iframe|pre)\s*>|$)",
                  "", body, flags=re.I | re.S)
    body = re.sub(r"<!--.*?(?:-->|$)|%%.*?(?:%%|$)",
                  lambda m: m[0] if m[0] == "<!-- more -->" else "", body, flags=re.S)
    for line in body.splitlines():
        marker = FENCE.match(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                if not line[marker.end():].strip():
                    fence = None
            continue
        if marker:
            flush()
            fence = marker[1]
        elif line.strip() == "<!-- more -->":
            flush()
            target = after
        elif (not line.strip() or line.startswith(("    ", "\t", "|"))
              or re.match(r"^\s*(?:#{1,6}\s|[-*_]{3,}\s*$|\[[^]]+\]:)", line) or DIRECTIVE.match(line)):
            flush()
        else:
            block.append(line)
    flush()
    return before or after, sorted(warnings)


def excerpt_from(blocks):
    result = []
    words, chars = 300, 8000
    for block in blocks:
        if len(block.split()) > words or len(block) > chars:
            if result:
                break
            # A long opening paragraph may still contain a usable complete sentence.
            sentences = re.findall(r".+?[.!?](?:[”’\"')]+)?(?=\s|$)", block)
            for sentence in sentences:
                sentence = sentence.strip()
                if len(sentence.split()) > words or len(sentence) > chars:
                    break
                result.append(sentence)
                words -= len(sentence.split())
                chars -= len(sentence) + 2
            break
        result.append(block)
        words -= len(block.split())
        chars -= len(block) + 2
    return "\n\n".join(result)


def source_kind(tree, relative, meta):
    if tree == "draft" or meta.get("draft") is True or Path(relative).parts[0] == "drafts":
        return "draft"
    return "published"


def bounded(text, words, chars):
    kept = []
    size = 0
    for word in text.split()[:words]:
        if size + len(word) + bool(kept) > chars:
            break
        kept.append(word)
        size += len(word) + (len(kept) > 1)
    return " ".join(kept)


@dataclass
class Post:
    kind: str
    slug: str
    relative: str
    title: str
    meta: dict
    excerpt: str
    fingerprint: str
    tree: str
    warnings: list[str]

    @property
    def selector(self):
        return f"{self.kind}:{self.slug}"


def discover(root):
    posts, skipped = [], []
    for kind, base in content_roots(root).items():
        if not contained(base, base.parent) or base.is_symlink():
            raise NewsletterError(f"Unsafe {kind} posts directory.")
        if kind == "published" and not contained(base, root):
            raise NewsletterError("Published posts directory escapes the checkout.")
        for path in sorted(base.rglob("*.md")):
            relative = path.relative_to(base).as_posix()
            try:
                if path.is_symlink() or not contained(path, base):
                    raise NewsletterError("unsafe source path")
                # A renamed secret or device is not a post.
                if not path.is_file():
                    raise NewsletterError("not a regular source file")
                raw = path.read_text(encoding="utf-8")
                meta, body = split_front_matter(raw)
                meta = meta or {}
                if meta.get("dummy") is True or path.stem.startswith("dummy-"):
                    continue
                slug = meta.get("slug", slugify(path.stem))
                if not isinstance(slug, str) or not SLUG.fullmatch(slug):
                    raise NewsletterError("invalid slug")
                headings = h1s(body)
                title = meta_text(meta, "title") or " ".join(prose(headings[0] if headings else "").split())
                if MARK in title:
                    title = ""
                if decoded_has(PRIVATE_REFERENCE, title) or decoded_has(UNSAFE_TEMPLATE, title):
                    title = ""
                blocks, warnings = paragraphs(body)
                excerpt = excerpt_from(blocks)
                if not title or not excerpt:
                    raise NewsletterError("missing usable title or prose" + (f" ({' '.join(warnings)})" if warnings else ""))
                posts.append(Post(source_kind(kind, relative, meta), slug, relative, title,
                                  meta, excerpt, digest(raw), kind, warnings))
            except (OSError, UnicodeError, PipelineError, NewsletterError, RecursionError) as error:
                detail = str(error) if isinstance(error, (PipelineError, NewsletterError)) else "unreadable source"
                skipped.append(f"{kind}:{relative}: {detail}")
    return posts, skipped


def select(posts, selector):
    if not re.fullmatch(r"(?:(?:draft|published):)?[a-z0-9]+(?:-[a-z0-9]+)*", selector):
        raise NewsletterError("Use a slug, draft:<slug> or published:<slug>; paths are not selectors.")
    matches = [p for p in posts if selector in (p.slug, p.selector)]
    if len(matches) != 1:
        choices = ", ".join(f"{p.selector} ({p.relative})" for p in matches)
        raise NewsletterError(f"Ambiguous selector: {choices}" if matches else "No eligible post matches.")
    return matches[0]


def meta_text(meta, key):
    value = meta.get(key)
    if not isinstance(value, str) or MARK in value or decoded_has(UNSAFE_TEMPLATE, value):
        return ""
    value = " ".join(prose(value).split())
    return "" if decoded_has(PRIVATE_REFERENCE, value) else value


def compose_model(post):
    preheader_key = next((key for key in ("description", "summary")
                          if (value := meta_text(post.meta, key)) and value not in post.excerpt), None)
    preheader = meta_text(post.meta, preheader_key) if preheader_key else ""
    warnings = [f"{key} missing or placeholder." for key in ("description", "summary", "keywords", "key_points")
                if not post.meta.get(key) or MARK in str(post.meta[key])]
    warnings.extend(post.warnings)
    if not preheader:
        warnings.append("No distinct source preheader; add one in issue.yml if useful.")
    if isinstance(post.meta.get("tags"), list) and "test" in post.meta["tags"]:
        warnings.append("Source is tagged test; use it for review, not editorial sign-off.")
    if not meta_text(post.meta, "title"):
        warnings.append("Title metadata missing or placeholder; used H1.")
    if post.meta.get("image"):
        warnings.append("Source hero not imported; configure an approved public image only if it adds value.")
    return {
        "version": 1,
        "source": {"kind": post.kind, "slug": post.slug, "path": post.relative, "sha256": post.fingerprint,
                   **({"tree": post.tree} if post.tree != post.kind else {})},
        "subject": bounded(post.title, 30, 240) or " ".join(post.title[:240].split()),
        "preheader": bounded(preheader, 26, 160),
        "intro": "",
        "excerpt": post.excerpt,
        "canonical_url": None,
        "hero": None,
        "provenance": {"subject": "post title or H1", "preheader": preheader_key or "optional author edit",
                       "excerpt": "post body (before excerpt marker when usable)", "intro": "optional author edit"},
        "warnings": warnings,
    }


def site_settings(root):
    # Read only these scalar settings; MkDocs config also contains Python YAML tags.
    config = (root / "website/mkdocs.yml").read_text(encoding="utf-8")
    site = re.search(r"^site_url:\s*(https://[A-Za-z0-9.-]+)/?[ \t]*$", config, re.M)
    account = re.search(r"^  newsletter:[ \t]*\n    username:[ \t]*([a-zA-Z0-9_-]+)[ \t]*$", config, re.M)
    if not site or not account:
        raise NewsletterError("Missing or invalid site_url or newsletter username in MkDocs settings.")
    return site[1], account[1]


def text_field(value, name, limit, *, optional=False, multiline=False):
    if (not isinstance(value, str) or len(value) > limit or
            (not value.strip() and not optional) or
            any(ord(c) < 32 and not (multiline and c in "\n\t") or ord(c) == 127 for c in value)):
        raise NewsletterError(f"Invalid {name} (expected text up to {limit} characters).")
    if decoded_has(UNSAFE_TEMPLATE, value):
        raise NewsletterError(f"Provider template syntax is not allowed in {name}.")
    if decoded_has(PRIVATE_REFERENCE, value):
        raise NewsletterError(f"Local URLs or filesystem paths are not allowed in {name}.")
    return value.strip()


def public_url(value, origin, rule, name):
    value = text_field(value, name, 1024)
    if not value.startswith(origin + "/"):
        raise NewsletterError(f"{name} must use the configured public HTTPS site origin.")
    path = value[len(origin):]
    if not rule.fullmatch(path) or any(part.lower() in {".", "..", "drafts", "preview", "samples"}
                                      for part in path.split("/")):
        raise NewsletterError(f"{name} must be a public article or approved email image path.")
    return value


@dataclass
class Render:
    fragment: str
    preview: str
    plain: str
    subject: str
    source: dict
    warnings: list[str]


def render(root, folder, model):
    if set(model) != ISSUE_FIELDS or model["version"] != 1:
        raise NewsletterError("Unsupported issue schema.")
    source = model["source"]
    if (not isinstance(source, dict) or set(source) - {"tree"} != {"kind", "slug", "path", "sha256"}
            or source["kind"] not in ("draft", "published") or source["slug"] != folder.name
            or not isinstance(source["path"], str) or not isinstance(source["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])):
        raise NewsletterError("Invalid issue source identity.")
    relative = Path(source["path"])
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".md":
        raise NewsletterError("Invalid issue source path.")
    tree = source.get("tree", source["kind"])
    if tree not in ("draft", "published"):
        raise NewsletterError("Invalid issue source tree.")
    base = content_roots(root)[tree]
    path = base / relative
    if path.resolve() != path or not contained(path, base) or not path.is_file():
        raise NewsletterError("Issue source is missing or escapes the source root.")
    try:
        meta, _ = split_front_matter(path.read_text(encoding="utf-8"))
    except PipelineError:
        raise NewsletterError("Issue source has invalid front matter.") from None
    if source_kind(tree, relative, meta or {}) != source["kind"]:
        raise NewsletterError("Issue source publication status changed or is invalid; re-compose the issue.")
    subject = text_field(model["subject"], "subject", 240)
    preheader = text_field(model["preheader"], "preheader", 300, optional=True)
    intro = text_field(model["intro"], "intro", 3000, optional=True, multiline=True)
    excerpt = text_field(model["excerpt"], "excerpt", 8000, multiline=True)
    config = mapping((root / "scripts/newsletter_config.yml").read_text(encoding="utf-8"), "branding")
    name, author, promise = [text_field(config.get(key), key, 320) for key in ("name", "author", "promise")]
    origin, _ = site_settings(root)
    if not isinstance(model["warnings"], list) or not isinstance(model["provenance"], dict):
        raise NewsletterError("Invalid issue warnings or provenance.")
    warnings = [text_field(w, "warning", 320) for w in model["warnings"]]
    provenance = "; ".join(f"{text_field(k, 'provenance field', 40)}: {text_field(v, 'provenance', 320)}"
                           for k, v in model["provenance"].items())
    if MARK in "\n".join((subject, preheader, intro, excerpt)):
        raise NewsletterError("Remove TODO(publish) placeholders from the issue copy.")

    cta = model["canonical_url"]
    if cta is not None:
        if source["kind"] != "published":
            raise NewsletterError("Local drafts cannot include a full-post CTA.")
        cta = public_url(cta, origin, CTA_PATH, "Canonical URL")
        if cta.rsplit("/", 2)[-2] != folder.name:
            raise NewsletterError("Canonical URL must match the selected article slug.")
    else:
        warnings.append("No confirmed public article URL; full-post link omitted.")

    escape = html.escape
    hero = model["hero"]
    photo = local_photo = ""
    if hero is not None:
        if not isinstance(hero, dict) or set(hero) != {"url", "alt"}:
            raise NewsletterError("Hero must specify url and alt, or be null.")
        url = public_url(hero["url"], origin, ASSET_PATH, "Hero URL")
        alt = text_field(hero["alt"], "hero alt text", 240)
        if alt.lower().rstrip(".") in {"image", "hero", "photo", "picture"} or alt == urlsplit(url).path.split("/")[-1]:
            raise NewsletterError("Describe what the hero shows in its alt text.")
        photo = (f'<img src="{escape(url)}" alt="{escape(alt)}" '
                 'style="display:block;width:100%;max-width:100%;height:auto;margin:20px 0">')
        local_photo = f"<p>Hero (not fetched in local preview): {escape(alt)}</p>"

    def body(image):
        words = "".join(f'<p style="margin:0 0 16px">{escape(p).replace(chr(10), "<br>")}</p>'
                        for p in "\n\n".join(filter(None, (intro, excerpt))).split("\n\n") if p.strip())
        link = (f'<p style="margin:24px 0 0"><a href="{escape(cta)}" '
                f'aria-label="Read the full post: {escape(subject)}" '
                'style="display:inline-block;padding:12px 16px;background:#384D48;color:#FFFFFF;'
                'text-decoration:none;font-weight:bold;border-radius:4px">Read the full post &#8594;</a></p>'
                if cta else "")
        lead = (f'<div style="display:none;max-height:0;max-width:0;overflow:hidden;'
                f'opacity:0;mso-hide:all" aria-hidden="true">{escape(preheader)}</div>'
                if preheader else "")
        # Mirrors the Ledger tokens and type stack in website/docs/assets/extra.css.
        return (
            f'{lead}<!--[if mso]><table role="presentation" align="center" width="620"><tr><td><![endif]-->'
            '<table role="presentation" align="center" width="100%" cellspacing="0" cellpadding="0" '
            'style="max-width:620px;border-collapse:collapse;overflow-wrap:anywhere;'
            "font:16px/1.65 'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,"
            "'Liberation Mono',monospace\">"
            '<tr><td style="padding:22px 24px;background:#2A3A36;color:#FFFFFF;border-bottom:4px solid #8FD1B5">'
            '<div style="font-size:12px;font-weight:bold;letter-spacing:2px;color:#8FD1B5">ANALYTICS BY MARK</div>'
            f'<div style="font-size:22px;font-weight:bold">{escape(name)}</div></td></tr>'
            '<tr><td style="padding:26px 24px;background:#F6F8F7;color:#14201D">'
            f'<h1 style="font-size:30px;line-height:1.2;margin:0 0 22px">{escape(subject)}</h1>'
            f'{image}{words}{link}</td></tr>'
            '<tr><td style="padding:18px 24px;background:#EAF0EE;color:#384D48;'
            'border-top:1px solid #D5DFDB;font-size:13px">'
            f'<strong>{escape(author)}</strong><br>{escape(promise)}</td></tr></table>'
            '<!--[if mso]></td></tr></table><![endif]-->'
        )

    plain_parts = [name, subject, preheader, intro, excerpt, f"Read the full post: {cta}" if cta else "",
                   f"{author}\n{promise}"]
    notes = ["Local preview. Buttondown controls the delivered footer and plain-text alternative.",
             f"Inbox preheader: {preheader}" if preheader else "", provenance, *warnings]
    preview = ('<!doctype html>\n<html lang="en"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               f'<title>{escape(subject)}</title><body>{body(local_photo)}'
               '<aside aria-label="Review notes" style="margin:24px auto;max-width:620px"><ul>'
               + "".join(f"<li>{escape(n)}</li>" for n in notes if n) + "</ul></aside></body></html>\n")
    return Render(MODE + body(photo), preview, "\n\n".join(filter(None, plain_parts)) + "\n",
                  subject, source, warnings)


def review_digest(raw, rendered):
    return digest(json.dumps([raw, rendered.fragment, rendered.preview, rendered.plain], ensure_ascii=False))


def refresh(root, folder):
    raw = workspace_text(folder / "issue.yml")
    rendered = render(root, folder, mapping(raw, "issue.yml"))
    atomic_text(folder / "preview.html", rendered.preview)
    atomic_text(folder / "preview.txt", rendered.plain)
    atomic_text(folder / ".preview-digest", review_digest(raw, rendered) + "\n")
    for warning in rendered.warnings:
        print(f"Note: {warning}", file=sys.stderr)
    print(f"Edit {folder / 'issue.yml'}; preview: {folder / 'preview.html'} and preview.txt.")


def reviewed(root, folder):
    raw = workspace_text(folder / "issue.yml")
    rendered = render(root, folder, mapping(raw, "issue.yml"))
    if (workspace_text(folder / ".preview-digest").strip() != review_digest(raw, rendered)
            or workspace_text(folder / "preview.html") != rendered.preview
            or workspace_text(folder / "preview.txt") != rendered.plain):
        raise NewsletterError("Preview is stale or changed. Run preview and review it again before saving.")
    # Never automatically replace a different source variant, even if the slug matches.
    base = content_roots(root)[rendered.source.get("tree", rendered.source["kind"])]
    source_path = base / rendered.source["path"]
    if not source_path.is_file() or digest(source_path.read_text(encoding="utf-8")) != rendered.source["sha256"]:
        raise NewsletterError("The source post changed or moved. Review and re-compose before saving.")
    return rendered


def main(argv=None, *, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list eligible local and published posts")
    compose_cmd = commands.add_parser("compose", help="compose a new editable issue and local previews")
    compose_cmd.add_argument("selector")
    preview_cmd = commands.add_parser("preview", help="refresh previews after editing issue.yml")
    preview_cmd.add_argument("issue_dir")
    save_cmd = commands.add_parser("save-draft", help="explicitly create or update a Buttondown draft")
    save_cmd.add_argument("issue_dir")
    save_cmd.add_argument("--reconcile", action="store_true", help="read-only recovery after an uncertain write")
    save_cmd.add_argument("--confirm-not-created", action="store_true",
                          help="with --reconcile, clear a pending create only after operator verification")
    args = parser.parse_args(argv)
    if args.command == "save-draft" and args.confirm_not_created and not args.reconcile:
        parser.error("--confirm-not-created requires --reconcile")
    root = Path(root).resolve()
    try:
        if args.command in ("list", "compose"):
            posts, skipped = discover(root)
            for note in skipped:
                print(f"Skipped {note}", file=sys.stderr)
            if args.command == "list":
                for post in posts:
                    status = post.meta.get("status") if post.kind == "draft" else "published"
                    if post.kind == "draft" and status != "ready":
                        status = "draft"
                    print(f"{post.selector}\t{status}\t{post.title}\t{post.relative}")
                return 0
            post = select(posts, args.selector)
            folder = issue_location(root, post.slug, create=True)
            path = folder / "issue.yml"
            if path.exists() or path.is_symlink():
                raise NewsletterError("Issue already exists. Edit issue.yml and run preview; no edits were overwritten.")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                raise NewsletterError("Issue already exists; no edits were overwritten.") from None
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                yaml.safe_dump(compose_model(post), stream, sort_keys=False, allow_unicode=True)
            refresh(root, folder)
        elif args.command == "preview":
            refresh(root, issue_argument(root, args.issue_dir))
        else:
            if __package__:
                from .newsletter_buttondown import save_draft
            else:
                from newsletter_buttondown import save_draft
            save_draft(root, issue_argument(root, args.issue_dir), reconcile=args.reconcile,
                       confirm_not_created=args.confirm_not_created)
    except (NewsletterError, OSError, UnicodeError, RuntimeError) as error:
        print(f"Newsletter: {error if isinstance(error, NewsletterError) else 'Could not safely access newsletter files.'}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Avoid a second copy of the CLI module when the remote client imports its helpers.
    sys.modules.setdefault("newsletter", sys.modules[__name__])
    raise SystemExit(main())
