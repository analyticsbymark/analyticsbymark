import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bitly_links_meta", ROOT / "scripts" / "bitly_links.py")
bitly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bitly)


def test_meta_patches_only_differences_with_only_metadata_payload(tmp_path, monkeypatch, capsys):
    registry = tmp_path / "links.yml"
    registry.write_text(
        "domain: example.test\nlinks:\n"
        "  changed:\n    back_half: changed\n    status: created\n    title: New title\n    tags: [LinkedIn]\n"
        "  same:\n    back_half: same\n    status: created\n    title: Same title\n    tags: [LinkedIn]\n",
        encoding="utf-8",
    )
    env = tmp_path / ".env"
    env.write_text("BITLY_API_TOKEN=offline-token\n", encoding="utf-8")
    calls = []
    current = {
        "example.test/changed": {"title": "Old title", "tags": []},
        "example.test/same": {"title": "Same title", "tags": ["LinkedIn"]},
    }

    class Response:
        ok = True
        status_code = 200
        text = ""

        def __init__(self, payload=None):
            self.payload = payload or {}

        def json(self):
            return self.payload

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            key = url.rsplit("/bitlinks/", 1)[1]
            return Response(current[key])
        return Response()

    monkeypatch.setattr(bitly.requests, "request", fake_request)
    assert bitly.sync(apply=True, meta=True, registry_path=registry, env_path=env) == 0
    patches = [call for call in calls if call[0] == "PATCH"]
    assert len(patches) == 1
    assert patches[0][1].endswith("/bitlinks/example.test/changed")
    assert patches[0][2]["json"] == {"title": "New title", "tags": ["LinkedIn"]}
    assert "long_url" not in patches[0][2]["json"]
    assert "Metadata diff changed" in capsys.readouterr().out
