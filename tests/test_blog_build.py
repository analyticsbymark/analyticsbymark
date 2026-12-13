"""Exercise the real Material templates with an isolated, disposable post."""

import gzip
import json
import re
import shutil
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from mkdocs.commands.build import build
from mkdocs.config import load_config
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class SignupHTML(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.sections = Counter()
        self.forms = []
        self.form = None
        self.popover_depth = 0
        self.pill_popovers = []
        self.pill_triggers = []
        self.pill_labels = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        if tag == "section" and attrs.get("id") == "newsletter":
            self.sections["newsletter-email"] += 1
        if tag == "nav" and "abm-follow" in attrs.get("class", "").split():
            self.sections["follow-pill-email"] += 1
        if tag == "button" and attrs.get("aria-controls") == "follow-pill-signup":
            self.pill_triggers.append(attrs)
        if tag == "div":
            if self.popover_depth:
                self.popover_depth += 1
            elif attrs.get("id") == "follow-pill-signup":
                self.popover_depth = 1
                self.pill_popovers.append(attrs)
        if tag == "label" and attrs.get("for") == "follow-pill-email":
            assert self.popover_depth
            self.pill_labels.append(attrs)
        if tag == "form":
            self.form = (attrs, [])
            self.forms.append(self.form)
        if tag == "input" and attrs.get("id") == "follow-pill-email":
            assert self.popover_depth and self.form is not None
        if tag == "input" and self.form is not None:
            self.form[1].append(attrs)

    def handle_endtag(self, tag):
        if tag == "div" and self.popover_depth:
            self.popover_depth -= 1
        if tag == "form":
            self.form = None


def assert_signup_forms(html, username, source):
    assert not re.search(r"mailchimp|list-manage", html, re.IGNORECASE)
    action = f"https://buttondown.com/api/emails/embed-subscribe/{username}"
    info = SignupHTML(html)
    seen = Counter()
    for attrs, fields in info.forms:
        form_ids = {field.get("id") for field in fields} & {
            "newsletter-email", "follow-pill-email"
        }
        if not form_ids and attrs.get("action") != action:
            continue
        assert len(form_ids) == 1
        field_id = form_ids.pop()
        seen[field_id] += 1
        assert attrs.get("action") == action
        assert attrs.get("method", "").lower() == "post"
        assert attrs.get("target") == "_blank"
        emails = [field for field in fields if field.get("name") == "email"]
        assert len(emails) == 1
        assert emails[0].get("id") == field_id and emails[0].get("type") == "email"
        assert "required" in emails[0]
        tags = [field for field in fields if field.get("name") == "tag"]
        assert len(tags) == 1 and tags[0].get("type") == "hidden"
        assert tags[0].get("value") == ("pill" if field_id == "follow-pill-email" else source)
        if field_id == "follow-pill-email":
            assert "noopener" in attrs.get("rel", "").split()
    assert seen == info.sections
    if seen["follow-pill-email"]:
        trigger, = info.pill_triggers
        assert trigger["type"] == "button"
        assert trigger["aria-expanded"] == "false"
        assert trigger["aria-label"]
        popover, = info.pill_popovers
        assert "hidden" in popover
        assert popover["role"] == "group" and popover["aria-labelledby"]
        label, = info.pill_labels
        assert "md-visually-hidden" in label["class"].split()
    return seen


def test_built_site_buttondown_forms(tmp_path, monkeypatch):
    monkeypatch.delenv("ABM_SAMPLES", raising=False)
    monkeypatch.chdir(ROOT)
    site = tmp_path / "site"
    config_path = ROOT / "website/mkdocs.yml"
    for path in (config_path, ROOT / "website/docs/cookie-policy.md"):
        assert not re.search(r"mailchimp|list-manage", path.read_text(encoding="utf-8"), re.I)
    config = load_config(config_file=str(config_path), strict=True, site_dir=str(site))
    username = config.extra["newsletter"]["username"]
    assert re.fullmatch(r"[A-Za-z0-9_-]+", username)
    config.plugins.on_startup(command="build", dirty=False)
    try:
        build(config)
    finally:
        config.plugins.on_shutdown()

    tested_sources = set()
    for path in sorted(site.rglob("*.html")):
        relative = path.relative_to(site).as_posix()
        section = relative.split("/", 1)[0]
        source = (
            "home" if relative == "index.html"
            else section if section in {"blog", "learn", "newsletter"}
            else "site"
        )
        try:
            forms = assert_signup_forms(path.read_text(encoding="utf-8"), username, source)
            assert forms["follow-pill-email"] == 1
            if forms["newsletter-email"]:
                tested_sources.add(source)
            if relative == "cookie-policy/index.html":
                assert forms["newsletter-email"] == 0
        except AssertionError as error:
            pytest.fail(f"{relative}: {error}", pytrace=False)
    assert tested_sources == {"home", "blog", "learn", "newsletter", "site"}


def test_real_post_build(tmp_path, monkeypatch):
    monkeypatch.delenv("ABM_SAMPLES", raising=False)  # isolated docs_dir; no local samples
    docs = tmp_path / "docs"
    posts = docs / "blog/posts"
    posts.mkdir(parents=True)
    (docs / "assets").mkdir()
    for name in ("logo.png", "logo.svg", "favicon.svg"):
        shutil.copyfile(ROOT / "website/docs/assets" / name, docs / "assets" / name)
    (docs / "index.md").write_text("# Home\n")
    (docs / "blog/index.md").write_text("# Blog\n")
    for page in ("start-here", "showcase"):
        (docs / f"{page}.md").write_text(f"# {page}\n")
    title = 'Insurance data validation "quoted" policies & claims workflows for repeatable monthly jobs'
    assert len(title) == 90
    source = (
        '---\ntitle: >-\n  ' + title + '\n'
        'date: {created: 2026-01-02, updated: 2026-02-03}\n'
        'categories: [Analytics]\ntags: [validation]\nslug: long-title\n'
        'description: A practical description of validation rules for insurance policy and claims feeds.\n'
        'keywords: [insurance validation, claims]\n'
        'summary: A factual summary. A second factual sentence.\n'
        'key_points: [First point, Second point, Third point]\nprerequisites: [Python]\n'
        'image: assets/logo.png\ndummy: true\n---\n\n# ' + title + '\n\n'
        '!!! note "Sample post"\n    Demonstration content.\n\n<!-- more -->\n\n## Checks\n\nBody.\n'
    )
    (posts / "example.md").write_text(source, encoding="utf-8")
    site = tmp_path / "site"
    config = load_config(
        config_file=str(ROOT / "website/mkdocs.yml"), strict=True,
        docs_dir=str(docs), site_dir=str(site),
        nav=[{"Home": "index.md"}, {"Blog": "blog/index.md"}],
        extra_css=[], extra_javascript=[],
    )
    config.plugins.on_startup(command="build", dirty=False)
    try:
        build(config)
    finally:
        config.plugins.on_shutdown()
    entries = json.loads((site / "blog/index.json").read_text())
    assert len(entries) == 1 and entries[0]["dummy"] is True
    url_path = urlsplit(entries[0]["url"]).path.lstrip("/")
    html = (site / url_path / "index.html").read_text()
    scripts = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    article, breadcrumb = [json.loads(script) for script in scripts]
    assert article["headline"] == title and article["dateModified"].startswith("2026-02-03")
    assert breadcrumb["@type"] == "BreadcrumbList"
    assert html.count('name="description"') == 1 and html.count('rel="canonical"') == 1
    assert 'property="article:published_time"' in html and 'property="article:tag"' in html
    assert "Summary for agents" in html and "View as Markdown" in html
    assert assert_signup_forms(html, config.extra["newsletter"]["username"], "blog") == {
        "newsletter-email": 1, "follow-pill-email": 1,
    }
    assert (site / url_path / "index.md").read_text() == source
    assert '&quot;quoted&quot;' in html or '&#34;quoted&#34;' in html
    for property_name in ("og:image", "twitter:image"):
        image_url = re.search(rf'property="{property_name}" content="([^"]+)"', html)[1]
        image_path = site / urlsplit(image_url).path.lstrip("/")
        assert image_path.is_file()
        with Image.open(image_path) as image:
            assert image.size == (1200, 630)
    sitemap = (site / "sitemap.xml").read_bytes()
    assert gzip.decompress((site / "sitemap.xml.gz").read_bytes()) == sitemap
    for excluded in ("start-here", "showcase"):
        assert excluded.encode() not in sitemap
        assert 'name="robots" content="noindex"' in (site / excluded / "index.html").read_text()
        assert f"/{excluded}/" in (site / "llms.txt").read_text()
    assert b"blog-authoring-guide" not in sitemap
    assert "blog-authoring-guide" not in (site / "llms.txt").read_text()
    assert not (site / "blog-authoring-guide").exists()
    assert not (site / "blog-authoring-guide.html").exists()
