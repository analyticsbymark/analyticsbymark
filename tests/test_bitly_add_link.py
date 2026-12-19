"""Offline tests for bitly_links.py add-link, list and verify."""
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bitly_links_add_link", ROOT / "scripts" / "bitly_links.py")
bitly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bitly)

REGISTRY = """# preserve me
domain: example.test
links:
  existing-pill:
    url: https://www.linkedin.com/in/someone/
    back_half: existing-pill
    short_url: https://example.test/existing-pill
    status: created
    title: "LinkedIn - pill"
    tags: [LinkedIn]
channels:
  li: {source: linkedin, medium: social}
  xlsx: {source: excel, medium: download}
# destinations comment
destinations:
  newsletter: {path: /newsletter/, title: Newsletter, label: Join The Agentic Layer}
  linkedin: {url: "https://www.linkedin.com/in/someone/", title: LinkedIn, label: Follow on LinkedIn}
"""
NEWSLETTER = ("https://example.test/newsletter/?utm_source=excel&utm_medium=download"
              "&utm_campaign=sample-kit&utm_content=xlsx")


@pytest.fixture
def files(tmp_path):
    registry = tmp_path / "links.yml"
    registry.write_text(REGISTRY, encoding="utf-8")
    config = tmp_path / "mkdocs.yml"
    config.write_text("site_url: https://example.test/\n", encoding="utf-8")
    return registry, config


def load(registry):
    return yaml.safe_load(registry.read_text(encoding="utf-8"))


def test_adds_newsletter_with_utms_and_external_without(files, capsys):
    registry, config = files
    bitly.add_link("sample-kit", "newsletter,linkedin", "xlsx", registry_path=registry, mkdocs_path=config)
    data = load(registry)
    assert data["links"]["sample-kit-xlsx-newsletter"] == {
        "url": NEWSLETTER, "back_half": "sample-kit-xlsx-newsletter", "short_url": "", "status": "pending",
        "title": "Newsletter - sample-kit (excel)", "tags": ["sample-kit", "excel", "newsletter"],
    }
    assert data["links"]["sample-kit-xlsx-linkedin"]["url"] == "https://www.linkedin.com/in/someone/"
    text = registry.read_text(encoding="utf-8")
    assert "# preserve me" in text and "# destinations comment" in text
    assert list(data) == ["domain", "links", "channels", "destinations"]
    assert "Added sample-kit-xlsx-newsletter" in capsys.readouterr().out


def test_placement_sets_utm_content_and_key(files):
    registry, config = files
    bitly.add_link("sample-kit", "newsletter", "xlsx", placement="cover", registry_path=registry, mkdocs_path=config)
    entry = load(registry)["links"]["sample-kit-xlsx-cover-newsletter"]
    assert entry["url"].endswith("&utm_content=xlsx-cover")
    assert entry["title"] == "Newsletter - sample-kit (excel cover)"


def test_dry_run_writes_nothing(files, capsys):
    registry, config = files
    before = registry.read_text(encoding="utf-8")
    bitly.add_link("sample-kit", "newsletter", "xlsx", dry_run=True, registry_path=registry, mkdocs_path=config)
    assert registry.read_text(encoding="utf-8") == before
    assert f"Would add sample-kit-xlsx-newsletter: {NEWSLETTER}" in capsys.readouterr().out


def test_rerun_skips_existing_and_reports_url_drift(files, capsys):
    registry, config = files
    bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config)
    once = registry.read_text(encoding="utf-8")
    bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config)
    assert registry.read_text(encoding="utf-8") == once
    assert "Skipped existing sample-kit-xlsx-newsletter" in capsys.readouterr().out
    registry.write_text(once.replace("utm_content=xlsx", "utm_content=old"), encoding="utf-8")
    bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config)
    assert "registry URL differs" in capsys.readouterr().out


@pytest.mark.parametrize("args,message", [
    (("sample-kit", "nowhere", "xlsx"), "Unknown destination 'nowhere'. Valid destinations: newsletter, linkedin"),
    (("sample-kit", "newsletter", "fax"), "Unknown channel 'fax'. Valid channels: li, xlsx"),
    (("Sample Kit", "newsletter", "xlsx"), "Invalid slug"),
    (("a" * 40, "newsletter", "xlsx"), "longer than 50 characters"),
    (("sample-kit", "", "xlsx"), "at least one destination"),
])
def test_rejects_bad_input_without_writing(files, args, message):
    registry, config = files
    before = registry.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        bitly.add_link(*args, registry_path=registry, mkdocs_path=config)
    assert registry.read_text(encoding="utf-8") == before


def test_rejects_back_half_used_by_another_key(files):
    registry, config = files
    registry.write_text(REGISTRY.replace("back_half: existing-pill", "back_half: sample-kit-xlsx-newsletter"), encoding="utf-8")
    with pytest.raises(ValueError, match="already used by 'existing-pill'"):
        bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config)


def test_list_prints_paste_formats_for_created_links(files, capsys):
    registry, config = files
    bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config)
    capsys.readouterr()
    text = registry.read_text(encoding="utf-8").replace('short_url: ""', "short_url: https://example.test/sample-kit-xlsx-newsletter").replace("status: pending", "status: created")
    registry.write_text(text, encoding="utf-8")
    bitly.list_links("sample-kit", registry_path=registry)
    out = capsys.readouterr().out
    assert "link:sample-kit-xlsx-newsletter" in out
    assert '=HYPERLINK("https://example.test/sample-kit-xlsx-newsletter","Join The Agentic Layer")' in out
    assert "existing-pill" not in out


def test_verify_is_read_only_and_flags_drift(files, monkeypatch, capsys):
    registry, _ = files
    env = registry.parent / ".env"
    env.write_text("BITLY_API_TOKEN=offline-token\n", encoding="utf-8")
    calls = []

    class Response:
        def __init__(self, url):
            self.url = url

        def json(self):
            return {"long_url": self.url}

    def fake(method, path, token, **kwargs):
        calls.append((method, path))
        return Response("https://www.linkedin.com/in/someone/")

    monkeypatch.setattr(bitly, "request", fake)
    assert bitly.verify(registry_path=registry, env_path=env) == 0
    assert calls == [("GET", "/bitlinks/example.test/existing-pill")]
    assert "OK   existing-pill" in capsys.readouterr().out
    monkeypatch.setattr(bitly, "request", lambda *a, **k: Response("https://elsewhere.test/"))
    assert bitly.verify(registry_path=registry, env_path=env) == 1
    assert "DIFF existing-pill" in capsys.readouterr().out


def test_real_registry_destinations_are_safe():
    data = yaml.safe_load((ROOT / "docs/brand/links.yml").read_text(encoding="utf-8"))
    destinations = data["destinations"]
    assert destinations["newsletter"]["path"] == "/newsletter/"
    assert all("buttondown" not in str(d).lower() for d in destinations.values())


def test_extra_tags_follow_defaults_without_duplicates(files, capsys):
    registry, config = files
    bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config,
                   tags=["card-p1-joins", "villain-join-juggler", "excel"])
    entry = load(registry)["links"]["sample-kit-xlsx-newsletter"]
    assert entry["tags"] == ["sample-kit", "excel", "newsletter", "card-p1-joins", "villain-join-juggler"]


def test_extra_tags_shown_in_dry_run_and_validated(files, capsys):
    registry, config = files
    before = registry.read_text(encoding="utf-8")
    bitly.add_link("sample-kit", "newsletter", "xlsx", dry_run=True, registry_path=registry, mkdocs_path=config,
                   tags=["course-03-spark"])
    assert "tags=['sample-kit', 'excel', 'newsletter', 'course-03-spark']" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Invalid tag"):
        bitly.add_link("sample-kit", "newsletter", "xlsx", registry_path=registry, mkdocs_path=config,
                       tags=["Card P1"])
    assert registry.read_text(encoding="utf-8") == before
