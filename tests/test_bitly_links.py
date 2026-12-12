import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


links_hook = load_module("links_hook", ROOT / "hooks" / "links.py")
bitly = load_module("bitly_links", ROOT / "scripts" / "bitly_links.py")


def test_hook_replaces_known_key():
    text = "[profile](link:linkedin-pill) <a href=\"link:linkedin-pill\">LinkedIn</a>"
    result = links_hook._LINK.sub(
        lambda match: f"{match.group(1) or match.group(4)}{links_hook.resolve(match.group(2) or match.group(5), {'linkedin-pill': {'status': 'created', 'short_url': 'https://example.test/pill'}})}{match.group(3) or match.group(6)}",
        text,
    )
    assert result == "[profile](https://example.test/pill) <a href=\"https://example.test/pill\">LinkedIn</a>"


def test_hook_resolves_social_link(tmp_path, monkeypatch):
    registry = tmp_path / "links.yml"
    registry.write_text(
        "domain: example.test\\nlinks:\\n  linkedin-footer:\\n    status: created\\n    short_url: https://example.test/footer\\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(links_hook, "load_registry", lambda: {
        "linkedin-footer": {"status": "created", "short_url": "https://example.test/footer"}
    })
    config = type("Config", (), {"extra": {"social": [{"link": "link:linkedin-footer"}]}})()
    links_hook.on_config(config)
    assert config.extra["social"][0]["link"] == "https://example.test/footer"


def test_hook_rejects_unknown_and_pending():
    with pytest.raises(ValueError, match="Unknown link key"):
        links_hook.resolve("missing", {})
    with pytest.raises(ValueError, match="not created"):
        links_hook.resolve("pending", {"pending": {"status": "pending", "short_url": ""}})


def make_registry(path):
    path.write_text(
        "# keep this header\ndomain: example.test\nlinks:\n  new-item:\n    url: https://destination.test/\n    back_half: new-item\n    short_url: \"\"\n    status: pending\n    title: Example title\n    tags: [campaign, linkedin]\n",
        encoding="utf-8",
    )


def test_sync_dry_run_writes_nothing(tmp_path, capsys):
    registry = tmp_path / "links.yml"
    make_registry(registry)
    before = registry.read_text(encoding="utf-8")
    assert bitly.sync(registry_path=registry) == 0
    assert registry.read_text(encoding="utf-8") == before
    assert "Would create example.test/new-item" in capsys.readouterr().out


def test_sync_apply_creates_and_writes_back(tmp_path, monkeypatch):
    registry = tmp_path / "links.yml"
    make_registry(registry)
    env = tmp_path / ".env"
    env.write_text("BITLY_API_TOKEN=test-token\n", encoding="utf-8")
    calls = []

    class Response:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self.ok = status_code < 400
            self.text = ""
            self._payload = payload or {}

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith("/bitlinks/example.test/new-item"):
            return Response(404)
        if url.endswith("/groups"):
            return Response(payload={"groups": [{"guid": "group-1"}]})
        if url.endswith("/bitlinks"):
            return Response(payload={"id": "bit.ly/abc123"})
        if url.endswith("/custom_bitlinks"):
            return Response(payload={})
        raise AssertionError(url)

    monkeypatch.setattr(bitly.requests, "request", fake_request)
    assert bitly.sync(apply=True, registry_path=registry, env_path=env) == 0
    written = registry.read_text(encoding="utf-8")
    loaded = yaml.safe_load(written)
    assert written.startswith("# keep this header\n")
    assert loaded["links"]["new-item"]["short_url"] == "https://example.test/new-item"
    assert loaded["links"]["new-item"]["status"] == "created"
    assert [call[0] for call in calls] == ["GET", "GET", "POST", "POST"]
    assert calls[2][2]["json"] == {
        "long_url": "https://destination.test/", "domain": "example.test", "group_guid": "group-1",
        "title": "Example title", "tags": ["campaign", "linkedin"]
    }
    assert calls[3][2]["json"] == {
        "custom_bitlink": "example.test/new-item", "bitlink_id": "bit.ly/abc123"
    }
