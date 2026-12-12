"""Offline workflow and draft-only HTTP boundary tests."""
import builtins
import json
import shutil
import socket
from types import SimpleNamespace

import pytest
import requests
import yaml

import sys
from importlib import import_module
from pathlib import Path

# Pytest's importlib mode does not add the repo root to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    newsletter = import_module("scripts.newsletter")
    bd = import_module("scripts.newsletter_buttondown")
finally:
    sys.path.pop(0)


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    expected, seen = [], []

    def send(session, request, **options):
        assert expected, f"Unexpected {request.method} request"
        method, suffix, code, body = expected.pop(0)
        assert request.method == method
        assert request.url == bd.ORIGIN + suffix
        assert request.headers["Authorization"] == "Token bd-SENTINEL"
        assert request.headers["X-API-Version"] == "2026-04-01"
        assert "X-Buttondown-Live-Dangerously" not in request.headers
        assert options["timeout"] == 10 and not options["allow_redirects"]
        seen.append(json.loads(request.body) if request.body else None)
        if code is None:
            raise requests.Timeout("bd-SENTINEL must never escape")
        response = requests.Response()
        response.status_code = code
        response._content = json.dumps(body).encode()
        response.request = request
        return response

    def no_connect(*args, **kwargs):
        pytest.fail("Real network connection attempted")

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connect)
    monkeypatch.delenv(bd.KEY, raising=False)
    monkeypatch.delenv("ABM_DRAFTS_DIR", raising=False)
    yield expected, seen
    assert not expected


@pytest.fixture
def repo(tmp_path):
    drafts = tmp_path / "website/drafts/posts"
    published = tmp_path / "website/docs/blog/posts"
    for path in (drafts, published, tmp_path / "scripts"):
        path.mkdir(parents=True)
    (tmp_path / "website/mkdocs.yml").write_text(
        "site_url: https://www.analyticsbymark.blog\nextra:\n  newsletter:\n    username: analyticsbymark\n"
    )
    shutil.copy(newsletter.ROOT / "scripts/newsletter_config.yml", tmp_path / "scripts")
    post = drafts / "sample.md"
    post.write_text(
        "---\nslug: sample\nstatus: draft\nsummary: 'TODO(publish): add summary'\n"
        "description: A short preview of the evidence.\n---\n"
        "# A source headline\n\nActual source prose with [reference](javascript:danger).\n\n"
        "```html\nNever include code.\n```\n\n<!-- more -->\n\nNever include the ending.\n"
    )
    return SimpleNamespace(root=tmp_path, post=post, published=published,
                           folder=tmp_path / ".newsletter/sample",
                           run=lambda *args: newsletter.main(args, root=tmp_path))


def edit(repo, **fields):
    path = repo.folder / "issue.yml"
    data = yaml.safe_load(path.read_text())
    data.update(fields)
    path.write_text(yaml.safe_dump(data))


def test_local_selection_and_review(repo, monkeypatch, capsys):
    def no_secret(*args, **kwargs):
        pytest.fail("Local workflow read a credential")

    monkeypatch.setattr(bd, "credential", no_secret)
    monkeypatch.setattr(bd, "dotenv_values", no_secret)
    (repo.published / "sample.md").write_text(repo.post.read_text())
    (repo.published / "dummy-example.md").write_text(repo.post.read_text())
    outside = repo.root / "private.md"
    outside.write_text("# Not a post\n\nPRIVATE")
    (repo.post.parent / "escape.md").symlink_to(outside)
    initial = repo.post.read_bytes(), repo.post.stat().st_mtime_ns
    assert repo.run("list") == 0
    output = capsys.readouterr()
    assert "draft:sample" in output.out and "published:sample" in output.out
    assert "unsafe source path" in output.err and "PRIVATE" not in output.out
    assert repo.run("compose", "sample") == 1
    assert repo.run("compose", "../../private.md") == 1
    assert repo.run("compose", "draft:sample") == 0
    page = (repo.folder / "preview.html").read_text()
    text = (repo.folder / "preview.txt").read_text()
    assert "summary missing or placeholder" in page and "full-post link omitted" in page
    assert "Actual source prose with reference" in text
    assert all(term not in page + text for term in ("Never include", "javascript:", "TODO(publish)", "<img"))
    assert (repo.folder.stat().st_mode & 0o777) == 0o700
    edit(repo, subject="An edited subject")
    assert repo.run("compose", "published:sample") == 1
    assert repo.run("preview", "sample") == 0
    assert "An edited subject" in (repo.folder / "preview.txt").read_text()
    assert initial == (repo.post.read_bytes(), repo.post.stat().st_mtime_ns)


@pytest.mark.parametrize("value", ["{{ subscriber.email }}", "{% include 'private' %}",
                                   "&#123;&#123; subscriber.email }}",
                                   "<!-- buttondown-editor-mode: plaintext -->"])
def test_provider_directives_rejected(repo, value):
    assert repo.run("compose", "sample") == 0
    edit(repo, excerpt=value)
    assert repo.run("preview", "sample") == 1
    assert value not in (repo.folder / "preview.html").read_text()


def test_public_links_hero_and_html_escaping(repo):
    repo.post.rename(repo.published / repo.post.name)
    assert repo.run("compose", "published:sample") == 0
    origin = "https://www.analyticsbymark.blog"
    edit(repo, subject='<script>alert("x")</script>', excerpt='<img src=x onerror="run()">',
         canonical_url=origin + "/blog/2026/12/12/sample/",
         hero={"url": origin + "/assets/images/hero.png", "alt": 'A chart with "two lines"'})
    assert repo.run("preview", "sample") == 0
    rendered = newsletter.reviewed(repo.root, repo.folder)
    assert "<script>" not in rendered.preview and "&lt;script&gt;" in rendered.preview
    assert "<img src=x" not in rendered.fragment
    assert "<img" not in rendered.preview and "not fetched" in rendered.preview
    assert '<img src="' + origin in rendered.fragment
    assert 'href="' + origin + "/blog/" in rendered.fragment
    for bad in ("javascript:alert(1)", "//evil.test/a.png", origin + "/drafts/image.png",
                origin + "/assets/../image.png", origin + "/assets/pixel.png?file=x"):
        edit(repo, hero={"url": bad, "alt": "Two plotted lines"})
        assert repo.run("preview", "sample") == 1


def test_no_fallback_no_unattended_or_stale_save(repo, monkeypatch, capsys):
    (repo.root / ".env").write_text("BUTTONDOWN_API_KEY=old-key-secret\n")
    assert repo.run("compose", "sample") == 0
    monkeypatch.setattr(bd.sys.stdin, "isatty", lambda: False)
    assert repo.run("save-draft", "sample") == 1
    assert "interactive confirmation" in capsys.readouterr().err
    monkeypatch.setattr(bd.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt: bd.APPROVAL)
    assert repo.run("save-draft", "sample") == 1
    error = capsys.readouterr().err
    assert bd.KEY in error and "old-key-secret" not in error
    edit(repo, subject="Changed but not previewed")
    assert repo.run("save-draft", "sample") == 1
    assert "Preview is stale" in capsys.readouterr().err


@pytest.fixture
def saving(repo, monkeypatch):
    assert repo.run("compose", "sample") == 0
    monkeypatch.setenv(bd.KEY, "bd-SENTINEL")
    monkeypatch.setattr(bd.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt: bd.APPROVAL)
    marker = {"abm_tool": "newsletter-v1", "abm_source": newsletter.digest("analyticsbymark:sample")}

    def email(**overrides):
        rendered = newsletter.reviewed(repo.root, repo.folder)
        return dict({"absolute_url": "https://buttondown.com/analyticsbymark/archive/sample/",
                     "id": "em_sample", "status": "draft", "modification_date": "2026-12-12T12:00:00Z",
                     "metadata": marker, "subject": rendered.subject, "body": rendered.fragment}, **overrides)

    return email, marker, repo.folder / ".buttondown.json"


def test_create_and_update_same_id(repo, saving, transport):
    email, marker, state = saving
    expected, seen = transport
    first = email()
    expected.append(("POST", "/v1/emails", 201, first))
    assert repo.run("save-draft", "sample") == 0
    assert seen == [{"subject": first["subject"], "body": first["body"], "status": "draft", "metadata": marker}]
    assert first["body"].startswith(newsletter.MODE)
    edit(repo, subject="Revised")
    assert repo.run("preview", "sample") == 0
    updated = email(modification_date="2026-12-12T12:10:00Z")
    expected.extend([("GET", "/v1/emails/em_sample", 200, first),
                     ("PATCH", "/v1/emails/em_sample", 200, updated)])
    assert repo.run("save-draft", "sample") == 0
    assert seen[1:] == [None, {"subject": "Revised", "body": updated["body"]}]
    saved = json.loads(state.read_text())
    assert saved["synced"]["id"] == "em_sample" and saved["pending"] is None
    assert state.stat().st_mode & 0o777 == 0o600
    assert first["body"] not in state.read_text() and "bd-SENTINEL" not in state.read_text()


@pytest.mark.parametrize("remote_change", [
    {"status": "scheduled"},
    {"metadata": {}},
    {"absolute_url": "https://buttondown.com/another/archive/sample/"},
    {"modification_date": "2026-12-12T13:00:00Z"},
])
def test_preflight_refuses_unverified_or_changed_draft(repo, saving, transport, remote_change):
    email, _, state = saving
    transport[0].append(("POST", "/v1/emails", 201, email()))
    assert repo.run("save-draft", "sample") == 0
    old = state.read_bytes()
    edit(repo, subject="Revised")
    assert repo.run("preview", "sample") == 0
    transport[0].append(("GET", "/v1/emails/em_sample", 200, email(**remote_change)))
    assert repo.run("save-draft", "sample") == 1
    assert state.read_bytes() == old


@pytest.mark.parametrize("code,status", [(None, "draft"), (201, "about_to_send"), (302, "draft")])
def test_uncertain_create_blocks_replay_and_recovers_read_only(repo, saving, transport, capsys, code, status):
    email, _, state = saving
    expected, seen = transport
    expected.append(("POST", "/v1/emails", code, email(status=status)))
    assert repo.run("save-draft", "sample") == 1
    error = capsys.readouterr().err
    assert "may have succeeded" in error and "bd-SENTINEL" not in error
    pending = json.loads(state.read_text())
    assert pending["synced"] is None and pending["pending"]
    assert repo.run("save-draft", "sample") == 1
    assert len(seen) == 1
    expected.extend([
        ("GET", "/v1/emails?page=1", 200, {"next": "https://untrusted.invalid/", "results": []}),
        ("GET", "/v1/emails?page=2", 200, {"next": None, "results": [email()]}),
        ("GET", "/v1/emails/em_sample", 200, email()),
    ])
    assert repo.run("save-draft", "sample", "--reconcile") == 0
    assert seen[1:] == [None, None, None]
    assert json.loads(state.read_text())["synced"]["id"] == "em_sample"


def test_ambiguous_patch_and_concurrent_save(repo, saving, transport):
    email, _, state = saving
    first = email()
    with bd.locked(repo.folder):
        assert repo.run("save-draft", "sample") == 1
    transport[0].append(("POST", "/v1/emails", 201, first))
    assert repo.run("save-draft", "sample") == 0
    edit(repo, subject="Revised")
    assert repo.run("preview", "sample") == 0
    transport[0].extend([("GET", "/v1/emails/em_sample", 200, first),
                         ("PATCH", "/v1/emails/em_sample", None, None)])
    assert repo.run("save-draft", "sample") == 1
    assert repo.run("save-draft", "sample") == 1
    transport[0].append(("GET", "/v1/emails/em_sample", 200, first))
    assert repo.run("save-draft", "sample", "--reconcile") == 1
    assert json.loads(state.read_text())["pending"]


@pytest.mark.parametrize("in_drafts_dir", [True, False])
def test_material_drafts_have_no_cta(repo, capsys, in_drafts_dir):
    post = repo.published / ("drafts/article.md" if in_drafts_dir else "article.md")
    post.parent.mkdir(exist_ok=True)
    post.write_text(("---\ndraft: true\n---\n" if not in_drafts_dir else "") +
                    "# Article\n\nAn eligible local excerpt.\n")
    assert repo.run("list") == 0
    assert "draft:article\tdraft" in capsys.readouterr().out
    assert repo.run("compose", "draft:article") == 0
    issue = repo.root / ".newsletter/article/issue.yml"
    model = yaml.safe_load(issue.read_text())
    model["canonical_url"] = "https://www.analyticsbymark.blog/blog/2026/12/12/article/"
    issue.write_text(yaml.safe_dump(model))
    assert repo.run("preview", "article") == 1
    model["source"]["kind"] = "published"
    issue.write_text(yaml.safe_dump(model))
    assert repo.run("preview", "article") == 1


def test_symlinked_drafts_parent_is_rejected(repo, capsys):
    drafts = repo.post.parent.parent
    moved = drafts.rename(repo.root / "outside")
    drafts.symlink_to(moved, target_is_directory=True)
    assert repo.run("list") == 1
    assert "Unsafe draft posts directory" in capsys.readouterr().err


def test_excerpt_keeps_claims_cleans_structure_and_flags_omissions(repo):
    repo.post.write_text(
        "# A source headline\n\n"
        "The loss ratio is < 5% and the trend is > 2 points.\n\n"
        "- Name *columns* for the question\n- Prefer **event tables**\n\n"
        "> Check the denominator.[^note] :material-chart-line:\n"
        "{ .example }\n\n"
        "[^note]: A note not needed in email.\n\n"
        "Don't lose the meaning of `{{ ref('claims') }}` in this paragraph.\n\n"
        "Open localhost:8000/preview and read /tmp/claims.csv.\n\n"
        "<!-- more -->\n\nThis belongs after the marker.\n"
    )
    assert repo.run("compose", "sample") == 0
    text = (repo.folder / "preview.txt").read_text()
    page = (repo.folder / "preview.html").read_text()
    assert "The loss ratio is < 5% and the trend is > 2 points." in text
    assert "Name columns for the question\n\nPrefer event tables" in text
    assert "Check the denominator." in text
    assert not any(term in text for term in ("[^note]", "material-chart", "{ .example", "ref(", "localhost",
                                            "/tmp/", "after the marker", "> Check"))
    assert "Omitted source prose containing template syntax" in page
    assert "Omitted source prose containing a local URL or filesystem path" in page
    assert "No distinct source preheader" in page
    assert text.count("The loss ratio is") == 1
    assert all(token in page for token in ("JetBrains Mono", "#2A3A36", "#8FD1B5", "#F6F8F7", "role=\"presentation\""))
    for reference in ("file:///tmp/claims.csv", "/claims.csv", r"C:\claims.csv",
                      "https://localhost:8000", "https://www.analyticsbymark.blog/drafts/article/"):
        edit(repo, excerpt=f"Open {reference} to continue.")
        assert repo.run("preview", "sample") == 1


def test_long_opening_stops_at_complete_sentence():
    assert newsletter.excerpt_from(["A complete opening sentence. " + "word " * 305]) == "A complete opening sentence."


def test_zero_match_requires_verified_resolution_and_rechecks(repo, saving, transport, monkeypatch):
    email, _, state = saving
    expected, seen = transport
    expected.append(("POST", "/v1/emails", None, None))
    assert repo.run("save-draft", "sample") == 1
    pending = state.read_bytes()
    empty = ("GET", "/v1/emails?page=1", 200, {"next": None, "results": []})
    expected.append(empty)
    assert repo.run("save-draft", "sample", "--reconcile") == 1
    assert state.read_bytes() == pending
    monkeypatch.setattr(builtins, "input", lambda prompt: "NOT CREATED")
    expected.append(("GET", "/v1/emails?page=1", 200, {"results": []}))
    assert repo.run("save-draft", "sample", "--reconcile", "--confirm-not-created") == 1
    assert state.read_bytes() == pending
    expected.append(empty)
    assert repo.run("save-draft", "sample", "--reconcile", "--confirm-not-created") == 0
    assert json.loads(state.read_text())["recheck_create"] is True
    assert seen[1:] == [None, None, None]
    monkeypatch.setattr(builtins, "input", lambda prompt: bd.APPROVAL)
    expected.append(("GET", "/v1/emails?page=1", 200, {"next": None, "results": [email(status="sent")]}))
    assert repo.run("save-draft", "sample") == 1
    expected.extend([empty, ("POST", "/v1/emails", 201, email())])
    assert repo.run("save-draft", "sample") == 0
    assert json.loads(state.read_text())["recheck_create"] is False


def test_missing_draft_and_non_draft_update_preserve_state(repo, saving, transport, capsys):
    email, _, state = saving
    expected, _ = transport
    first = email()
    expected.append(("POST", "/v1/emails", 201, first))
    assert repo.run("save-draft", "sample") == 0
    saved = state.read_bytes()
    edit(repo, subject="Revised")
    assert repo.run("preview", "sample") == 0
    expected.append(("GET", "/v1/emails/em_sample", 404, {}))
    assert repo.run("save-draft", "sample") == 1
    assert "will not recreate" in capsys.readouterr().err
    assert state.read_bytes() == saved
    expected.extend([("GET", "/v1/emails/em_sample", 200, first),
                     ("PATCH", "/v1/emails/em_sample", 200, email(status="sent"))])
    assert repo.run("save-draft", "sample") == 1
    current = json.loads(state.read_bytes())
    assert current["synced"] == json.loads(saved)["synced"] and current["pending"]


def test_corrupt_state_and_primary_environment_key_fail_closed(repo, saving, monkeypatch, capsys):
    _, _, state = saving
    monkeypatch.delenv(bd.KEY)
    monkeypatch.setenv("BUTTONDOWN_API_KEY", "not-the-draft-credential")
    (repo.root / ".env").write_text("")
    assert repo.run("save-draft", "sample") == 1
    assert bd.KEY in capsys.readouterr().err
    state.write_text("not json")
    assert repo.run("save-draft", "sample") == 1
    assert "Invalid or mismatched draft state" in capsys.readouterr().err
