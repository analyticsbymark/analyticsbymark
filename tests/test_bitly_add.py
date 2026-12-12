import importlib.util

import pytest
import yaml

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bitly_links_add", ROOT / "scripts" / "bitly_links.py")
bitly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bitly)


@pytest.fixture
def setup_files(tmp_path):
    post = tmp_path / "dummy-example-post.md"
    post.write_text(
        "---\ntitle: Example\ndate: {created: 2026-04-03}\nslug: example-post\n---\nBody\n",
        encoding="utf-8",
    )
    registry = tmp_path / "links.yml"
    registry.write_text(
        "# preserve me\ndomain: example.test\nlinks:\n  existing: {url: https://old.test, back_half: existing, short_url: '', status: pending}\nchannels:\n  li: {source: linkedin, medium: social}\n  nl: {source: buttondown, medium: email}\n  x: {source: x, medium: social}\n  buffer: {source: buffer, medium: social}\n",
        encoding="utf-8",
    )
    config = tmp_path / "mkdocs.yml"
    config.write_text("site_url: https://example.test\n", encoding="utf-8")
    return post, registry, config


def test_add_channels_builds_entries_and_utms(setup_files, capsys):
    post, registry, config = setup_files
    bitly.add(post, channels="li,nl", registry_path=registry, mkdocs_path=config)
    result = yaml.safe_load(registry.read_text(encoding="utf-8"))
    links = result["links"]
    assert links["example-post-li"] == {
        "url": "https://example.test/blog/2026/04/03/example-post/?utm_source=linkedin&utm_medium=social&utm_campaign=example-post",
        "back_half": "example-post-li", "short_url": "", "status": "pending",
        "title": "Example - LinkedIn", "tags": ["example-post", "linkedin"],
    }
    assert links["example-post-nl"]["url"].endswith("?utm_source=buttondown&utm_medium=email&utm_campaign=example-post")
    assert "# preserve me" in registry.read_text(encoding="utf-8")
    assert "Added example-post-li" in capsys.readouterr().out


def test_add_without_channels_uses_plain_url(setup_files):
    post, registry, config = setup_files
    bitly.add(post, registry_path=registry, mkdocs_path=config)
    result = yaml.safe_load(registry.read_text(encoding="utf-8"))
    assert result["links"]["example-post"] == {
        "url": "https://example.test/blog/2026/04/03/example-post/",
        "back_half": "example-post", "short_url": "", "status": "pending",
        "title": "Example", "tags": ["example-post"],
    }


def test_add_skips_existing_key(setup_files, capsys):
    post, registry, config = setup_files
    bitly.add(post, slug="existing", registry_path=registry, mkdocs_path=config)
    assert "Skipped existing existing" in capsys.readouterr().out
    assert yaml.safe_load(registry.read_text(encoding="utf-8"))["links"]["existing"]["url"] == "https://old.test"


def test_add_rejects_unknown_channel(setup_files):
    post, registry, config = setup_files
    with pytest.raises(ValueError, match="Valid channels: li, nl, x, buffer"):
        bitly.add(post, channels="bad", registry_path=registry, mkdocs_path=config)


def test_add_dry_run_does_not_write(setup_files, capsys):
    post, registry, config = setup_files
    before = registry.read_text(encoding="utf-8")
    bitly.add(post, channels="li", dry_run=True, registry_path=registry, mkdocs_path=config)
    assert registry.read_text(encoding="utf-8") == before
    assert "Would add example-post-li" in capsys.readouterr().out
