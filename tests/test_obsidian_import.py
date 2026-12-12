"""scripts/obsidian_import.py, its preview hook and guards. Every vault is a tmp dir."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 11)
LATER = date(2026, 12, 20)
REAL_NOTE = (
    "---\n\nstatus: draft\n\ncategory: AI Agents\n\ntags: [test]\n\ntitle: ABM Blog Post Test\n\n"
    "description: Testing the Obsidian to blog workflow\n\n--- \n\n"
    "this is a test blog post on ai agents. ai agents use tokens.\n\n"
)
DESC = ("Practical loss ratio charts for insurance analytics teams, with earned premium "
        "denominators, honest axes and review steps before charts reach a board pack.")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


obs = load_module("obsidian_import", ROOT / "scripts/obsidian_import.py")
hook = load_module("samples_hook", ROOT / "hooks/samples.py")
guard = load_module("dummy_guard_obsidian", ROOT / "scripts/check_no_dummy_posts.py")
hero = load_module("hero_prompt_obsidian", ROOT / "scripts/hero_prompt.py")


@pytest.fixture
def paths(tmp_path):
    vault = tmp_path / "vault with spaces"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text("{}")
    (vault / ".obsidian" / "hidden.md").write_text("---\nstatus: draft\ncategory: Analytics\n---\nHidden\n")
    docs = tmp_path / "docs"
    (docs / "blog" / "posts").mkdir(parents=True)
    shutil.copyfile(ROOT / "website/docs/blog/.authors.yml", docs / "blog" / ".authors.yml")
    return obs.Paths(vault=vault, drafts=tmp_path / "drafts", docs=docs,
                     config=ROOT / "website/mkdocs.yml", repo=tmp_path)


def note(paths, name, text):
    path = paths.vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def ready_note(paths, name="Loss ratio charts.md", **extra):
    meta = {
        "status": "ready", "category": "Analytics", "tags": ["charts"],
        "title": "Loss ratio charts that behave", "description": DESC,
        "summary": "Charts should show earned loss ratios. Review the denominator first.",
        "keywords": ["loss ratio charts", "earned premium"],
        "key_points": ["Use earned premium", "Label the axes", "Review before sharing"],
        **extra,
    }
    return note(paths, name, "---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\nOpening paragraph.\n\nMore.\n")


def run_import(paths, today=TODAY, **kwargs):
    lines = []
    code = obs.import_notes(paths, today=today, out=lines.append, **kwargs)
    return code, "\n".join(lines)


def run_promote(paths, target, runner=None, today=TODAY, **kwargs):
    lines = []
    runner = runner or (lambda p, skip: [("fake checks", True, "")])
    code = obs.promote(paths, target, runner=runner, today=today, out=lines.append, **kwargs)
    return code, "\n".join(lines)


def draft(paths, slug):
    path = paths.draft_posts / f"{slug}.md"
    meta, body = obs.split_front_matter(path.read_text(encoding="utf-8"))
    return path, meta, body


def edit_draft(paths, draft_slug, body=None, **changes):
    path, meta, old_body = draft(paths, draft_slug)
    meta.update(changes)
    path.write_text(obs.dump_post(meta, old_body if body is None else body), encoding="utf-8")


def install_hero(paths, slug):
    hero_path = paths.drafts / "assets/images/blog" / f"{slug}.webp"
    hero_path.parent.mkdir(parents=True, exist_ok=True)
    hero_path.write_bytes(b"RIFF-fake-webp")


def snapshot(root):
    root = Path(root)
    return {
        path.relative_to(root).as_posix(): (
            path.read_bytes() if path.is_file() else None, path.stat().st_mode, path.stat().st_mtime_ns,
        )
        for path in sorted(root.rglob("*"))
    }


# ---------------------------------------------------------------- import

def test_vault_resolution_order(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    monkeypatch.delenv("ABM_OBSIDIAN_VAULT", raising=False)
    assert obs.resolve_vault(None, env_file) == obs.DEFAULT_VAULT
    env_file.write_text("ABM_OBSIDIAN_VAULT=\n")
    assert obs.resolve_vault(None, env_file) == obs.DEFAULT_VAULT
    env_file.write_text("ABM_OBSIDIAN_VAULT=/from/dotenv\n")
    assert obs.resolve_vault(None, env_file) == Path("/from/dotenv")
    monkeypatch.setenv("ABM_OBSIDIAN_VAULT", "/from/env")
    assert obs.resolve_vault(None, env_file) == Path("/from/env")
    assert obs.resolve_vault("/from/cli", env_file) == Path("/from/cli")
    assert obs.DEFAULT_VAULT.as_posix().endswith("iCloud~md~obsidian/ABM Blog Post")


@pytest.mark.parametrize("variant", ["lf", "crlf-bom"])
def test_real_note_format_gives_full_front_matter(paths, variant):
    text = REAL_NOTE if variant == "lf" else "\ufeff" + REAL_NOTE.replace("\n", "\r\n")
    note(paths, "ABM Blog Post Test.md", text)
    before = snapshot(paths.vault)
    code, out = run_import(paths)
    assert code == 0, out
    assert snapshot(paths.vault) == before
    path, meta, body = draft(paths, "abm-blog-post-test")
    assert meta["title"] == "ABM Blog Post Test"
    assert meta["slug"] == "abm-blog-post-test"
    assert meta["date"] == {"created": TODAY, "updated": TODAY}
    assert meta["categories"] == ["AI Agents"] and meta["tags"] == ["test"]
    assert meta["description"] == "Testing the Obsidian to blog workflow"
    assert meta["authors"] == ["abm"] and meta["dummy"] is False and meta["prerequisites"] == []
    assert meta["image"] == "assets/images/blog/abm-blog-post-test.webp"
    assert meta["status"] == "draft"
    for key in ("summary", "keywords", "key_points"):
        assert obs.MARK in json.dumps(meta[key])
    assert len(meta["keywords"]) == 2 and len(meta["key_points"]) == 3
    assert body.lstrip().startswith("# ABM Blog Post Test\n")
    assert "<!-- more -->" in body and "ai agents use tokens" in body
    assert "&id" not in path.read_text()  # no YAML anchors
    assert not (paths.draft_posts / "hidden.md").exists()


def test_title_defaults_to_filename_and_unicode_slugs(paths):
    note(paths, "Café Claims 2026.md", "---\nstatus: draft\ncategory: actuarial\n---\nBody.\n")
    note(paths, "日本語.md", "---\nstatus: draft\ncategory: Analytics\n---\nBody.\n")
    code, out = run_import(paths)
    assert code == 0, out
    _, meta, body = draft(paths, "cafe-claims-2026")
    assert meta["title"] == "Café Claims 2026" and meta["categories"] == ["Actuarial"]
    assert "# Café Claims 2026" in body
    fallback = f"post-{obs.sha256('日本語')[:8]}"
    assert re.fullmatch(r"post-[0-9a-f]{8}", fallback)
    assert draft(paths, fallback)[1]["title"] == "日本語"


@pytest.mark.parametrize(("text", "reason"), [
    ("# Just a note\n", "no front matter"),
    ("---\nstatus: draft\ncategory: Analytics\nBody without a closing line\n", "not closed"),
    ("---\nstatus: [draft\ncategory: Analytics\n---\nBody\n", "not valid YAML"),
    ("---\n- status\n- draft\n---\nBody\n", "must be a mapping"),
    ("---\ncategory: Analytics\n---\nBody\n", "no status:"),
    ("---\nstatus: \ncategory: Analytics\n---\nBody\n", "no status:"),
    ("---\nstatus: published\ncategory: Analytics\n---\nBody\n", "is not draft or ready"),
    ("---\nstatus: draft\n---\nBody\n", "no category:"),
    ("---\nstatus: draft\ncategory: Cooking\n---\nBody\n", "category 'Cooking' is not allowed"),
    ("---\nstatus: draft\ncategory: [Analytics, APIs]\n---\nBody\n", "exactly one of"),
])
def test_invalid_notes_are_skipped_with_reason(paths, text, reason):
    note(paths, "Bad note.md", text)
    ready_note(paths)
    (paths.vault / "attachment.pdf").write_bytes(b"%PDF")
    code, out = run_import(paths)
    assert f"skipped  Bad note.md: " in out and reason in out
    assert code == (0 if reason == "no front matter" else 1)
    assert sorted(p.name for p in paths.draft_posts.glob("*.md")) == ["loss-ratio-charts-that-behave.md"]
    if reason.startswith("category"):
        assert "Data Engineering, Analytics, APIs, Actuarial, AI Agents" in out


def test_slug_collisions_are_reported(paths):
    note(paths, "A.md", "---\nstatus: draft\ncategory: APIs\ntitle: Same Title\n---\nA\n")
    note(paths, "B.md", "---\nstatus: draft\ncategory: APIs\ntitle: Same title!\n---\nB\n")
    (paths.posts / "old.md").write_text("---\nslug: taken\n---\n# Old\n")
    note(paths, "C.md", "---\nstatus: draft\ncategory: APIs\ntitle: Taken\n---\nC\n")
    code, out = run_import(paths)
    assert code == 1
    assert "B.md: slug 'same-title' is already used by A.md" in out
    assert "C.md: slug 'taken' is already used by published post old.md" in out
    assert [p.name for p in paths.draft_posts.glob("*.md")] == ["same-title.md"]


def test_reimport_rules(paths):
    source = ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    assert run_import(paths)[0] == 0
    path = paths.draft_posts / f"{slug}.md"

    # Unchanged note (even with a new mtime) -> skipped, draft untouched.
    os.utime(source, ns=(source.stat().st_atime_ns, source.stat().st_mtime_ns + 10**9))
    draft_before = (path.read_bytes(), path.stat().st_mtime_ns)
    code, out = run_import(paths, today=LATER)
    assert code == 0 and "unchanged" in out
    assert (path.read_bytes(), path.stat().st_mtime_ns) == draft_before

    # Changed note, draft-only fields edited -> refreshed, edits kept.
    edit_draft(paths, slug, villain="join-juggler", prerequisites=["Python"])
    source.write_text(source.read_text().replace("Opening paragraph.", "New opening."))
    code, out = run_import(paths, today=LATER)
    assert code == 0 and "updated" in out
    _, meta, body = draft(paths, slug)
    assert "New opening." in body
    assert meta["villain"] == "join-juggler" and meta["prerequisites"] == ["Python"]
    assert meta["date"] == {"created": TODAY, "updated": LATER}

    # Both changed -> conflict, draft byte-identical.
    edit_draft(paths, slug, body="# Loss ratio charts that behave\n\nLocal prose edit.\n")
    source.write_text(source.read_text().replace("New opening.", "Third opening."))
    edited = path.read_bytes()
    code, out = run_import(paths, today=LATER)
    assert code == 1 and "conflict" in out and "--force" in out
    assert path.read_bytes() == edited

    # --force backs up, then overwrites.
    code, out = run_import(paths, today=LATER, force=True)
    assert code == 0 and "backup" in out
    backups = list(paths.draft_posts.glob(f"{slug}.md.bak-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == edited
    assert "Third opening." in draft(paths, slug)[2]


def test_failed_write_keeps_previous_draft_and_state(paths, monkeypatch):
    source = ready_note(paths)
    run_import(paths)
    path = paths.draft_posts / "loss-ratio-charts-that-behave.md"
    before, state = path.read_bytes(), paths.state_file.read_bytes()
    source.write_text(source.read_text().replace("Opening", "Changed"))

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(obs.os, "replace", broken)
    with pytest.raises(OSError):
        run_import(paths)
    assert path.read_bytes() == before and paths.state_file.read_bytes() == state
    assert not list(paths.draft_posts.glob(".tmp-*"))


def test_obsidian_syntax(paths):
    (paths.vault / "attachments").mkdir()
    (paths.vault / "attachments" / "My Chart.PNG").write_bytes(b"png-bytes")
    (paths.vault / "secret.txt").write_text("not copied")
    ready_note(paths, "Other note.md", title="Other note")
    note(paths, "Main.md", (
        "---\nstatus: draft\ncategory: Analytics\n---\n"
        "See [[Other note]] and [[Other note#Axes|the axes]] and [[Nowhere]].\n"
        "%% private\ncomment %%Kept ![[My Chart.PNG|300]] and ![[gone.png]] and ![[Other note]].\n\n"
        "Inline `[[not a link]]` stays.\n\n```\n[[fenced]] %%x%%\n```\n"
    ))
    code, out = run_import(paths)
    assert code == 0, out
    _, _, body = draft(paths, "main")
    assert "[Other note](other-note.md)" in body and "[the axes](other-note.md#axes)" in body
    assert "and Nowhere." in body and "[[Nowhere]] is not a blog post" in out
    assert "private" not in body and "Kept" in body
    assert '![My Chart](../../assets/images/blog/main/my-chart.png){ width="300" }' in body
    assert (paths.drafts / "assets/images/blog/main/my-chart.png").read_bytes() == b"png-bytes"
    assert f"{obs.MARK}: missing image gone.png" in body
    assert f'{obs.MARK}: embedded note "Other note" is not supported' in body
    assert "`[[not a link]]`" in body and "[[fenced]] %%x%%" in body
    assert not list(paths.drafts.rglob("secret.txt"))


def test_existing_h1_and_more_are_kept(paths):
    note(paths, "Kept.md", "---\nstatus: draft\ncategory: APIs\n---\n# Kept\n\nIntro.\n\n<!-- more -->\n\nRest.\n")
    run_import(paths)
    body = draft(paths, "kept")[2]
    assert body.count("# Kept") == 1 and body.count("<!-- more -->") == 1


def test_status_is_read_only(paths):
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    run_import(paths)
    before = snapshot(paths.vault), snapshot(paths.drafts)
    lines = []
    assert obs.status(paths, out=lines.append) == 0
    out = "\n".join(lines)
    assert "imported   ABM Blog Post Test.md (draft) -> abm-blog-post-test" in out
    assert "blocks promote: status is 'draft'" in out
    assert (snapshot(paths.vault), snapshot(paths.drafts)) == before


def test_writer_refuses_paths_outside_allowed_roots(paths, tmp_path):
    writer = obs.Writer(paths)
    for bad in (tmp_path / "elsewhere.md", paths.drafts / ".." / "escape.md",
                paths.vault / "x.md", paths.docs / "index.md"):
        with pytest.raises(obs.PipelineError):
            writer.write_text(bad, "x")
    paths.drafts.mkdir()
    (paths.drafts / "link").symlink_to(paths.vault, target_is_directory=True)
    with pytest.raises(obs.PipelineError, match="inside the vault"):
        writer.write_text(paths.drafts / "link" / "x.md", "x")
    writer.write_text(paths.draft_posts / "ok.md", "ok")
    assert (paths.draft_posts / "ok.md").read_text() == "ok"
    assert not (paths.vault / "x.md").exists() and not (tmp_path / "elsewhere.md").exists()


# ---------------------------------------------------------------- promote

def test_real_note_promote_refuses_with_all_reasons(paths):
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    run_import(paths)
    path = paths.draft_posts / "abm-blog-post-test.md"
    before = path.read_bytes()
    code, out = run_promote(paths, "abm-blog-post-test")
    assert code == 1
    for reason in ("status is 'draft'", "description is 37 chars (need 120-170)",
                   "hero image missing", "tags include 'test'", "TODO(publish) placeholder"):
        assert reason in out
    assert path.read_bytes() == before and not list(paths.posts.iterdir())


@pytest.mark.parametrize(("change", "reason"), [
    ({"status": "draft"}, "status is 'draft'"),
    ({"categories": ["Cooking"]}, "categories must be exactly one of"),
    ({"categories": ["Analytics", "APIs"]}, "categories must be exactly one of"),
    ({"tags": ["charts", "Test"]}, "tags include 'test'"),
    ({"description": "a" * 119}, "description is 119 chars"),
    ({"description": "a" * 171}, "description is 171 chars"),
    ({"summary": f"{obs.MARK}: fill me"}, "placeholder(s) remain in: summary"),
    ({"key_points": ["One", "Two", f"{obs.MARK}: three"]}, "placeholder(s) remain in: key_points"),
    ({"keywords": ["only one"]}, "keywords need at least two"),
    ({"authors": ["nobody"]}, "authors must be a list of authors"),
    ({"authors": "abm"}, "authors must be a list of authors"),
    ({"tags": 123}, "tags must be a list, not 123"),
    ({"dummy": True}, "dummy must be false"),
    ({"slug": "Bad Slug"}, "not kebab-case"),
    ({"date": {"created": "soon", "updated": "later"}}, "ISO dates"),
    ({"villain": "goblin"}, "unknown villain 'goblin'"),
    ({"body": "No heading here.\n"}, "exactly one H1 (found 0)"),
    ({"body": "# One\n\n# Two\n"}, "exactly one H1 (found 2)"),
    ({"body": "# T\n\nSee [[Leftover]].\n"}, "leftover Obsidian syntax"),
    ({"body": "# T\n\n[gone](missing-post.md)\n"}, "broken link: missing-post.md"),
    ({"hero": False}, "hero image missing"),
])
def test_promote_refusals(paths, change, reason):
    ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    run_import(paths)
    change = dict(change)
    if change.pop("hero", True):
        install_hero(paths, slug)
    edit_draft(paths, slug, body=change.pop("body", None), **change)
    before = (paths.draft_posts / f"{slug}.md").read_bytes()
    code, out = run_promote(paths, slug)
    assert code == 1 and reason in out, out
    assert (paths.draft_posts / f"{slug}.md").read_bytes() == before
    assert not list(paths.posts.iterdir())


@pytest.mark.parametrize("length", [120, 170])
def test_description_boundaries_pass(paths, length):
    ready_note(paths)
    run_import(paths)
    install_hero(paths, "loss-ratio-charts-that-behave")
    edit_draft(paths, "loss-ratio-charts-that-behave", description="a" * length)
    assert run_promote(paths, "loss-ratio-charts-that-behave", dry_run=True)[0] == 0


def test_promote_refuses_stale_draft_and_collisions(paths):
    source = ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    run_import(paths)
    install_hero(paths, slug)
    source.write_text(source.read_text() + "\nEdited in Obsidian.\n")
    code, out = run_promote(paths, slug)
    assert code == 1 and "changed since import; re-run import" in out
    run_import(paths)
    other = paths.posts / "older.md"
    other.write_text(f"---\nslug: {slug}\n---\n# Older\n")
    code, out = run_promote(paths, slug)
    assert code == 1 and "already published at older.md" in out and "--replace" in out
    code, out = run_promote(paths, slug, replace=True)
    assert code == 1 and "was not published from this note" in out
    assert other.read_text() == f"---\nslug: {slug}\n---\n# Older\n"
    assert not (paths.posts / f"{slug}.md").exists()


def test_promote_success_then_replace_keeps_created_date(paths, monkeypatch):
    source = ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    (paths.vault / "chart.png").write_bytes(b"chart")
    source.write_text(source.read_text() + "\n![[chart.png]]\n")
    run_import(paths)
    install_hero(paths, slug)
    vault_before = snapshot(paths.vault)
    calls = []
    monkeypatch.setattr(obs.subprocess, "run", lambda *a, **k: calls.append(a) or pytest.fail("subprocess"))
    code, out = run_promote(paths, slug, today=LATER)
    assert code == 0, out
    assert calls == [] and snapshot(paths.vault) == vault_before
    published = paths.posts / f"{slug}.md"
    meta, body = obs.split_front_matter(published.read_text())
    assert "status" not in meta and meta["dummy"] is False
    assert meta["date"] == {"created": LATER, "updated": LATER}
    assert (paths.docs / "assets/images/blog" / f"{slug}.webp").is_file()
    assert (paths.docs / "assets/images/blog" / slug / "chart.png").read_bytes() == b"chart"
    assert not (paths.draft_posts / f"{slug}.md").exists()
    assert not (paths.drafts / "assets/images/blog" / f"{slug}.webp").exists()
    assert "git add" in out and "Nothing was committed" in out
    assert json.loads(paths.state_file.read_text())["Loss ratio charts.md"]["published"] is True

    # Repeat attempt cannot create another post; unchanged note is not re-imported.
    assert "no draft found" in run_promote(paths, slug)[1]
    assert "published Loss ratio charts.md" in run_import(paths)[1]

    # Updating the note recreates a draft; promote needs --replace and keeps date.created.
    source.write_text(source.read_text().replace("More.", "More, revised."))
    code, out = run_import(paths, today=LATER)
    assert code == 0 and "update of a published post" in out
    install_hero(paths, slug)
    assert "use --replace" in run_promote(paths, slug)[1]
    final = date(2027, 1, 5)
    code, out = run_promote(paths, slug, replace=True, today=final)
    assert code == 0, out
    meta, body = obs.split_front_matter(published.read_text())
    assert meta["date"] == {"created": LATER, "updated": final} and meta["slug"] == slug
    assert "More, revised." in body
    assert len(list(paths.posts.glob("*.md"))) == 1


def test_promote_rolls_back_when_checks_fail(paths):
    ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    run_import(paths)
    install_hero(paths, slug)
    drafts_before = snapshot(paths.drafts)
    failing = lambda p, skip: [("production guard", True, ""), ("pytest", False, "1 failed")]
    code, out = run_promote(paths, slug, runner=failing)
    assert code == 1 and "[FAIL] pytest: 1 failed" in out and "rolled back" in out
    assert not list(paths.posts.iterdir())
    assert not (paths.docs / "assets").exists()
    assert snapshot(paths.drafts) == drafts_before


def test_cli_wiring(paths, capsys):
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    assert obs.main(["import", "--dry-run"], paths=paths) == 0
    assert not paths.drafts.exists()
    assert obs.main(["import"], paths=paths) == 0
    assert obs.main(["status"], paths=paths) == 0
    assert obs.main(["promote", "ABM Blog Post Test"], paths=paths,
                    runner=lambda p, s: pytest.fail("checks must not run")) == 1
    assert "Refused" in capsys.readouterr().out
    assert obs.main(["import", "--vault", str(paths.vault / "missing")], paths=paths) == 2


def test_script_never_calls_git():
    source = (ROOT / "scripts/obsidian_import.py").read_text()
    assert not re.search(r"""["']git["']""", source)


# ---------------------------------------------------------------- preview, guard, git

def test_hook_sources_are_opt_in(monkeypatch, tmp_path):
    monkeypatch.setenv("ABM_DRAFTS_DIR", str(tmp_path))
    for var in ("ABM_SAMPLES", "ABM_DRAFTS"):
        monkeypatch.delenv(var, raising=False)
    assert hook.sources() == []
    monkeypatch.setenv("ABM_SAMPLES", "1")
    assert [label for label, *_ in hook.sources()] == ["sample"]
    for off in ("0", "false", ""):
        monkeypatch.setenv("ABM_DRAFTS", off)
        assert "draft" not in [label for label, *_ in hook.sources()]
    monkeypatch.setenv("ABM_DRAFTS", "yes")
    assert ("draft", tmp_path, "ABM_DRAFTS") in hook.sources()


def build_site(tmp_path, site, monkeypatch):
    from mkdocs.commands.build import build
    from mkdocs.config import load_config

    docs = tmp_path / "site-docs"
    if not docs.exists():
        (docs / "blog/posts").mkdir(parents=True)
        (docs / "assets").mkdir()
        for name in ("logo.png", "logo.svg", "favicon.svg"):
            shutil.copyfile(ROOT / "website/docs/assets" / name, docs / "assets" / name)
        shutil.copyfile(ROOT / "website/docs/blog/.authors.yml", docs / "blog/.authors.yml")
        (docs / "index.md").write_text("# Home\n")
        (docs / "blog/index.md").write_text("# Blog\n")
        for page in ("start-here", "showcase", "blog-authoring-guide"):
            (docs / f"{page}.md").write_text(f"# {page}\n")
        (docs / "blog/posts/control.md").write_text(
            "---\ndate: {created: 2026-01-02}\ncategories: [Analytics]\nslug: control-post\n"
            "authors: [abm]\n---\n# Control post\n\nControl body.\n"
        )
    monkeypatch.chdir(ROOT)
    config = load_config(
        config_file=str(ROOT / "website/mkdocs.yml"), strict=True,
        docs_dir=str(docs), site_dir=str(site),
        nav=[{"Home": "index.md"}, {"Blog": "blog/index.md"}], extra_css=[], extra_javascript=[],
    )
    config.plugins.on_startup(command="build", dirty=False)
    try:
        build(config)
    finally:
        config.plugins.on_shutdown()


def site_contains(site, marker):
    import gzip

    hits = []
    for path in site.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if path.suffix == ".gz":
                data = gzip.decompress(data)
            if marker.encode() in data or marker in path.as_posix():
                hits.append(path.relative_to(site).as_posix())
    return hits


def test_drafts_only_in_preview_builds(paths, tmp_path, monkeypatch):
    note(paths, "Preview marker.md",
         "---\nstatus: draft\ncategory: Analytics\n---\nDraftbodymarker7731 opening.\n\nMore.\n")
    assert run_import(paths)[0] == 0
    monkeypatch.setenv("ABM_DRAFTS_DIR", str(paths.drafts))
    monkeypatch.delenv("ABM_SAMPLES", raising=False)

    monkeypatch.setenv("ABM_DRAFTS", "1")
    on = tmp_path / "on"
    build_site(tmp_path, on, monkeypatch)
    slugs = [post["slug"] for post in json.loads((on / "blog/index.json").read_text())]
    assert "preview-marker" in slugs and "control-post" in slugs
    assert site_contains(on, "Draftbodymarker7731")

    monkeypatch.delenv("ABM_DRAFTS")
    off = tmp_path / "off"
    build_site(tmp_path, off, monkeypatch)
    assert site_contains(off, "Draftbodymarker7731") == []
    assert site_contains(off, "preview-marker") == []
    assert [post["slug"] for post in json.loads((off / "blog/index.json").read_text())] == ["control-post"]


def test_guard_blocks_drafts_env_and_placeholders(tmp_path, monkeypatch):
    monkeypatch.delenv("ABM_SAMPLES", raising=False)
    monkeypatch.delenv("ABM_DRAFTS", raising=False)
    (tmp_path / "real.md").write_text("---\ndummy: false\n---\n# Real\n")
    assert guard.main([str(tmp_path)]) == 0
    monkeypatch.setenv("ABM_DRAFTS", "1")
    assert guard.main([str(tmp_path)]) == 1
    monkeypatch.delenv("ABM_DRAFTS")
    (tmp_path / "unfinished.md").write_text("---\nsummary: 'TODO(publish): x'\n---\n# U\n")
    assert guard.main([str(tmp_path)]) == 1


def test_published_posts_have_no_placeholders():
    assert guard.placeholder_posts(ROOT / "website/docs/blog/posts") == []


def test_hero_prompt_installs_draft_heroes_into_drafts(tmp_path):
    post = tmp_path / "website/drafts/posts/joins.md"
    post.parent.mkdir(parents=True)
    meta = {"slug": "joins", "image": "assets/images/blog/joins.webp", "dummy": False}
    out = hero.output_path(meta, post, root=tmp_path)
    assert out == tmp_path / "website/drafts/assets/images/blog/joins.webp"
    real = tmp_path / "website/docs/blog/posts/joins.md"
    assert hero.output_path(meta, real, root=tmp_path) == tmp_path / "website/docs/assets/images/blog/joins.webp"


@pytest.mark.parametrize(("path", "ignored"), [
    ("website/drafts/posts/abm-blog-post-test.md", True),
    ("website/drafts/.import_state.json", True),
    ("website/drafts/assets/images/blog/abm-blog-post-test.webp", True),
    ("website/docs/blog/posts/abm-blog-post-test.md", False),
    ("website/docs/assets/images/blog/abm-blog-post-test.webp", False),
])
def test_gitignore_covers_drafts_only(path, ignored):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    proc = subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT)
    assert proc.returncode == (0 if ignored else 1)


# ---------------------------------------------------------------- evaluator regressions (F1-F7)

preview = load_module("preview_samples_obsidian", ROOT / "scripts/preview_samples.py")


def ready_draft(paths):
    ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    assert run_import(paths)[0] == 0
    install_hero(paths, slug)
    return slug


def test_f1_runner_exception_rolls_back_everything(paths):
    slug = ready_draft(paths)
    drafts_before, docs_before = snapshot(paths.drafts), snapshot(paths.docs)
    docs_dir_time = paths.docs.stat().st_mtime_ns

    def exploding(p, skip):
        raise OSError("check subprocess could not start")

    code, out = run_promote(paths, slug, runner=exploding)
    assert code == 1 and "OSError: check subprocess could not start" in out and "rolled back" in out
    assert not list(paths.posts.iterdir()) and not (paths.docs / "assets").exists()
    assert snapshot(paths.drafts) == drafts_before  # bytes, modes and mtimes, folders included
    assert snapshot(paths.docs) == docs_before and paths.docs.stat().st_mtime_ns == docs_dir_time


def test_f1_cleanup_failure_after_checks_rolls_back(paths, monkeypatch):
    slug = ready_draft(paths)
    drafts_before = snapshot(paths.drafts)
    real_remove = obs.Writer.remove

    def failing_remove(self, dest):
        if Path(dest).name == f"{slug}.webp" and paths.drafts in Path(dest).parents:
            raise PermissionError("draft hero is locked")
        return real_remove(self, dest)

    monkeypatch.setattr(obs.Writer, "remove", failing_remove)
    code, out = run_promote(paths, slug)
    assert code == 1 and "PermissionError" in out
    assert not list(paths.posts.iterdir()) and not (paths.docs / "assets").exists()
    assert snapshot(paths.drafts) == drafts_before  # draft deleted mid-cleanup is restored


def test_f1_failed_replace_restores_public_files_exactly(paths):
    slug = ready_draft(paths)
    assert run_promote(paths, slug)[0] == 0
    source = paths.vault / "Loss ratio charts.md"
    source.write_text(source.read_text().replace("More.", "More, revised."))
    run_import(paths)
    install_hero(paths, slug)
    public = [p for p in sorted(paths.docs.rglob("*")) if p.is_file()]
    os_times = {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) for p in public}
    code, out = run_promote(paths, slug, replace=True,
                            runner=lambda p, s: [("strict build", False, "boom")])
    assert code == 1
    assert {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) for p in public} == os_times


def test_f1_run_checks_survives_commands_that_cannot_start(paths, monkeypatch):
    def cannot_start(*args, **kwargs):
        raise FileNotFoundError("no such interpreter")

    monkeypatch.setattr(obs.subprocess, "run", cannot_start)
    results = obs.run_checks(paths)
    assert results and not any(ok for _, ok, _ in results)
    assert all("could not start" in detail for _, _, detail in results)


def test_f2_selective_force_never_takes_another_notes_draft(paths):
    ready_note(paths, "Café Insurance.md", title="Café Insurance")
    ready_note(paths, "Other owner.md", title="Café Insurance")
    assert run_import(paths, only={"Café Insurance.md"})[0] == 0
    path = paths.draft_posts / "cafe-insurance.md"
    before = path.read_bytes()
    code, out = run_import(paths, only={"Other owner.md"}, force=True)
    assert code == 1 and "already used by Café Insurance.md" in out and "--force never" in out
    assert path.read_bytes() == before
    state = json.loads(paths.state_file.read_text())
    assert [rel for rel, e in state.items() if e["slug"] == "cafe-insurance"] == ["Café Insurance.md"]
    assert not list(paths.draft_posts.glob("*.bak-*"))


def test_f2_slug_of_deleted_note_with_no_draft_is_released(paths):
    old = ready_note(paths, "Old name.md", title="Shared")
    run_import(paths)
    (paths.draft_posts / "shared.md").unlink()
    old.unlink()
    ready_note(paths, "New name.md", title="Shared")
    code, out = run_import(paths)
    assert code == 0, out
    assert list(json.loads(paths.state_file.read_text())) == ["New name.md"]


def test_f3_writer_refuses_roots_outside_the_checkout(paths, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    with pytest.raises(obs.PipelineError, match="outside the checkout"):
        obs.Writer(obs.Paths(paths.vault, outside, paths.docs, paths.config, repo=paths.repo))
    link = paths.repo / "symlink-drafts"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(obs.PipelineError, match="outside the checkout"):
        obs.Writer(obs.Paths(paths.vault, link, paths.docs, paths.config, repo=paths.repo))
    with pytest.raises(obs.PipelineError, match="overlaps the vault"):
        obs.Writer(obs.Paths(paths.vault, paths.vault / "drafts", paths.docs, paths.config, repo=paths.repo))
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    paths.drafts = link
    code, out = run_import_cli_error(paths)
    assert code == 2 and not list(outside.iterdir())


def run_import_cli_error(paths):
    try:
        return run_import(paths)
    except obs.PipelineError as error:
        return 2, str(error)


def test_f3_cli_refuses_drafts_dir_outside_checkout(tmp_path, capsys):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "ABM Blog Post Test.md").write_text(REAL_NOTE)
    outside = tmp_path / "drafts"
    code = obs.main(["import", "--vault", str(vault), "--drafts-dir", str(outside)])
    assert code == 2 and "outside the checkout" in capsys.readouterr().err
    assert not outside.exists()


def test_f4_published_update_with_same_slug_is_not_a_leak(tmp_path):
    site, drafts = tmp_path / "site", tmp_path / "drafts"
    (drafts / "posts").mkdir(parents=True)
    (drafts / "posts/cafe-insurance.md").write_text("---\nslug: cafe-insurance\n---\n# Draft update\n")
    page = site / "blog/2024/07/08/cafe-insurance"
    page.mkdir(parents=True)
    (page / "index.md").write_text("---\nslug: cafe-insurance\n---\n# Published\n")
    entry = {"slug": "cafe-insurance", "url": "https://x.test/blog/2024/07/08/cafe-insurance/", "dummy": False}
    (site / "blog/index.json").write_text(json.dumps([entry]))
    assert preview.local_posts_in(site, drafts) == []
    (page / "index.md").write_bytes((drafts / "posts/cafe-insurance.md").read_bytes())  # a real leak
    assert preview.local_posts_in(site, drafts) == ["cafe-insurance"]
    (site / "blog/index.json").write_text(json.dumps([{**entry, "slug": "s", "dummy": True}]))
    assert preview.local_posts_in(site, drafts) == ["s"]


def test_f5_more_marker_never_lands_in_code(paths):
    ready_note(paths, "Other Note.md", title="Other Note")
    note(paths, "Fenced.md", (
        "---\nstatus: draft\ncategory: APIs\n---\n"
        "```python\nfirst = 1\n\nsecond = 2\n```\n\nProse after code.\n\n"
        "See [[Other Note#A Heading|heading]].\n"
    ))
    note(paths, "Marker in code.md", (
        "---\nstatus: draft\ncategory: APIs\n---\nIntro.\n\n```html\n<!-- more -->\n```\n\nRest.\n"
    ))
    assert run_import(paths)[0] == 0
    body = draft(paths, "fenced")[2]
    assert "```python\nfirst = 1\n\nsecond = 2\n```\n\n<!-- more -->" in body
    assert "[heading](other-note.md#a-heading)" in body
    body = draft(paths, "marker-in-code")[2]
    assert "Intro.\n\n<!-- more -->" in body and body.count("<!-- more -->") == 2


def test_f6_status_lists_orphan_and_untracked_drafts(paths):
    source = note(paths, "Aggregate.md", "---\nstatus: draft\ncategory: Analytics\n---\nBody.\n")
    run_import(paths)
    source.rename(paths.vault / "Renamed.md")
    (paths.draft_posts / "hand-made.md").write_text("---\nslug: hand-made\n---\n# Hand\n")
    lines = []
    obs.status(paths, out=lines.append)
    out = "\n".join(lines)
    assert "new        Renamed.md" in out
    assert "orphan     Aggregate.md" in out and "draft aggregate.md still exists" in out
    assert "untracked  hand-made.md" in out


def test_f7_mistyped_fields_still_list_every_reason(paths):
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    run_import(paths)
    edit_draft(paths, "abm-blog-post-test", tags=123, authors="abm", villain=["a", "b"])
    (paths.vault / "ABM Blog Post Test.md").write_text(REAL_NOTE + "stale\n")
    code, out = run_promote(paths, "abm-blog-post-test")
    assert code == 1 and "Traceback" not in out
    for reason in ("changed since import", "status is 'draft'", "tags must be a list, not 123",
                   "authors must be a list", "description is 37 chars", "hero image missing",
                   "placeholder(s) remain", "villain check could not run"):
        assert reason in out, reason


def test_replace_is_bound_to_the_import_record(paths):
    slug = ready_draft(paths)
    state = json.loads(paths.state_file.read_text())
    state["Loss ratio charts.md"]["vault"] = "/some/other/vault"
    paths.state_file.write_text(json.dumps(state))
    edit_draft(paths, slug, slug="hand-edited-slug")
    code, out = run_promote(paths, slug)
    assert code == 1 and "imported from another vault" in out
    assert "differs from the imported slug" in out


def test_r1_symlinks_under_drafts_are_refused(paths):
    note(paths, "ABM Blog Post Test.md", REAL_NOTE)
    alias = paths.repo / "draft-alias"  # in-checkout alias onto the public blog tree
    alias.symlink_to(paths.docs / "blog", target_is_directory=True)
    real_drafts, paths.drafts = paths.drafts, alias
    with pytest.raises(obs.PipelineError, match="symlinks are not allowed"):
        run_import(paths)
    assert not list(paths.posts.iterdir())
    paths.drafts = real_drafts
    slug = ready_draft(paths)
    hero_file = paths.drafts / "assets/images/blog" / f"{slug}.webp"
    hero_file.rename(paths.drafts / "real.webp")
    hero_file.symlink_to(paths.drafts / "real.webp")
    for call in (lambda: run_import(paths), lambda: obs.status(paths, out=lambda s: None),
                 lambda: run_promote(paths, slug), lambda: run_promote(paths, slug, dry_run=True)):
        with pytest.raises(obs.PipelineError, match="symlinks are not allowed"):
            call()
    assert not list(paths.posts.iterdir()) and hero_file.is_symlink()



def test_r2_a_second_vault_cannot_inherit_another_vaults_record(paths, tmp_path):
    slug = ready_draft(paths)
    assert run_promote(paths, slug)[0] == 0
    state_before = paths.state_file.read_bytes()
    vault_b = tmp_path / "vault B"
    vault_b.mkdir()
    shutil.copyfile(paths.vault / "Loss ratio charts.md", vault_b / "Loss ratio charts.md")
    (vault_b / "Loss ratio charts.md").write_text(
        (vault_b / "Loss ratio charts.md").read_text().replace("More.", "Vault B text."))
    paths.vault = vault_b
    code, out = run_import(paths)
    assert code == 1 and "imported from another vault" in out
    assert paths.state_file.read_bytes() == state_before
    assert not (paths.draft_posts / f"{slug}.md").exists()
    assert "no draft found" in run_promote(paths, slug, replace=True, dry_run=True)[1]


def test_r3_promote_refuses_symlinked_files_it_would_touch(paths, tmp_path):
    slug = ready_draft(paths)
    public_hero = paths.images / f"{slug}.webp"
    public_hero.parent.mkdir(parents=True)
    (tmp_path / "elsewhere.webp").write_bytes(b"other")
    public_hero.symlink_to(tmp_path / "elsewhere.webp")
    drafts_before, docs_before = snapshot(paths.drafts), snapshot(paths.docs)
    code, out = run_promote(paths, slug)
    assert code == 1 and "will not touch symlinks" in out and str(public_hero) in out
    assert snapshot(paths.drafts) == drafts_before and snapshot(paths.docs) == docs_before
    assert public_hero.is_symlink() and (tmp_path / "elsewhere.webp").read_bytes() == b"other"


def test_replace_keeps_a_quoted_created_date_as_a_date(paths):
    slug = ready_draft(paths)
    assert run_promote(paths, slug)[0] == 0
    published = paths.posts / f"{slug}.md"
    published.write_text(published.read_text().replace(
        f"created: {TODAY.isoformat()}", "created: '2024-07-08'"))
    source = paths.vault / "Loss ratio charts.md"
    source.write_text(source.read_text() + "\nUpdate.\n")
    run_import(paths)
    install_hero(paths, slug)
    assert run_promote(paths, slug, replace=True, today=LATER)[0] == 0
    meta, _ = obs.split_front_matter(published.read_text())
    assert meta["date"] == {"created": date(2024, 7, 8), "updated": LATER}


def test_forced_backups_never_share_a_name(paths):
    source = ready_note(paths)
    slug = "loss-ratio-charts-that-behave"
    run_import(paths)
    for n in range(2):
        edit_draft(paths, slug, body=f"# Loss ratio charts that behave\n\nLocal edit {n}.\n")
        source.write_text(source.read_text() + f"\nchange {n}\n")
        assert run_import(paths, force=True)[0] == 0
    assert len(list(paths.draft_posts.glob(f"{slug}.md.bak-*"))) == 2


def test_hero_prompt_honours_drafts_dir_override(tmp_path, monkeypatch):
    custom = tmp_path / "custom-drafts"
    monkeypatch.setenv("ABM_DRAFTS_DIR", str(custom))
    post = custom / "posts/joins.md"
    post.parent.mkdir(parents=True)
    meta = {"slug": "joins", "image": "assets/images/blog/joins.webp", "dummy": False}
    assert hero.output_path(meta, post, root=tmp_path) == custom / "assets/images/blog/joins.webp"


def test_samples_only_serve_clears_inherited_drafts_flag(monkeypatch):
    seen = {}
    monkeypatch.setenv("ABM_DRAFTS", "1")
    monkeypatch.setattr(preview.subprocess, "call", lambda cmd, cwd, env: seen.update(env) or 0)
    preview.serve(drafts=False)
    assert seen["ABM_SAMPLES"] == "1" and "ABM_DRAFTS" not in seen
    preview.serve(drafts=True)
    assert seen["ABM_DRAFTS"] == "1"


def test_drafts_dir_inside_docs_is_refused(paths):
    paths.drafts = paths.docs / "blog"
    with pytest.raises(obs.PipelineError, match="overlaps the published docs"):
        obs.Writer(paths)
    with pytest.raises(obs.PipelineError, match="overlaps the published docs"):
        obs.import_notes(paths)
    assert not list((paths.docs / "blog" / "posts").glob("*.md"))
