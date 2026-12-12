"""Check the local Bitly setup and, when configured, the read-only API."""

import re
import subprocess
from urllib.parse import quote, urlsplit

import pytest
import requests
import yaml
from dotenv import dotenv_values

API_BASE = "https://api-ssl.bitly.com/v4"
TOKEN_NAME = "BITLY_API_TOKEN"
BITLY_URL = re.compile(r"https://bit\.ly/[A-Za-z0-9_-]+(?=[/?#\s\"'<>,)\]]|$)", re.I)


class BitlyAuth(requests.auth.AuthBase):
    """Attach a bearer token without exposing it in repr or errors."""

    def __init__(self, token):
        if not token or not all("!" <= char <= "~" for char in token):
            raise ValueError("BITLY_API_TOKEN must be a nonempty ASCII token.")
        self._token = token

    def __repr__(self):
        return "BitlyAuth(<redacted>)"

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        return request

    def redact(self, text):
        return text.replace(self._token, "<redacted>").replace(
            quote(self._token, safe=""), "<redacted>"
        )


def test_bitly_example_has_empty_token(repo_root):
    example = dotenv_values(repo_root / ".env.example", interpolate=False)
    if example.get(TOKEN_NAME) != "":
        pytest.fail(".env.example must define an empty BITLY_API_TOKEN.", pytrace=False)


def test_bitly_env_is_ignored(repo_root):
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", ".env"], cwd=repo_root, check=False
    )
    assert result.returncode == 0, "The repo-root .env must be ignored and untracked."


def test_bitly_auth_header_redacts_token():
    dummy = "offline-test-token"
    auth = BitlyAuth(dummy)
    request = requests.Request("GET", f"{API_BASE}/user", auth=auth).prepare()
    assert request.headers["Authorization"] == f"Bearer {dummy}"
    assert dummy not in repr(auth)
    with pytest.raises(ValueError) as error:
        BitlyAuth(f"{dummy}\n")
    assert dummy not in str(error.value)
    assert dummy not in repr(error.value)


def test_bitly_request_failure_redacts_token(monkeypatch):
    dummy = "offline-test-token"

    def fail_request(*args, **kwargs):
        raise requests.ConnectionError(f"Authorization: Bearer {dummy}")

    monkeypatch.setattr(requests, "get", fail_request)
    with pytest.raises(pytest.fail.Exception) as error:
        _get(BitlyAuth(dummy), f"/{dummy}")
    assert dummy not in str(error.value)
    assert "<redacted>" in str(error.value)


@pytest.fixture
def bitly_auth(repo_root):
    values = dotenv_values(repo_root / ".env", interpolate=False)
    token = (values.get(TOKEN_NAME) or "").strip()
    if not token:
        pytest.skip("Set BITLY_API_TOKEN in the repo-root .env to run live checks.")
    try:
        return BitlyAuth(token)
    except ValueError:
        pytest.fail("BITLY_API_TOKEN in .env is not a valid token format.", pytrace=False)


def _get(auth, path, *, params=None, read_json=True):
    safe_path = auth.redact(path)
    try:
        with requests.get(
            f"{API_BASE}{path}", auth=auth, params=params, timeout=10,
            allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                pytest.fail(
                    f"Bitly GET {safe_path} returned HTTP {response.status_code}; expected 200.",
                    pytrace=False,
                )
            if not read_json:
                return None
            payload = response.json()
            if isinstance(payload, dict):
                return payload
    except requests.RequestException:
        pass
    pytest.fail(f"Bitly GET {safe_path} failed (network error or invalid JSON).", pytrace=False)


@pytest.fixture
def bitly_group_guids(bitly_auth):
    groups = _get(bitly_auth, "/groups").get("groups")
    guids = [
        group["guid"] for group in groups
        if isinstance(group, dict) and isinstance(group.get("guid"), str) and group["guid"]
    ] if isinstance(groups, list) else []
    if not guids:
        pytest.fail("Bitly returned no groups with a GUID.", pytrace=False)
    return guids


@pytest.mark.bitly
def test_bitly_token_is_valid(bitly_auth):
    user = _get(bitly_auth, "/user")
    if not any(isinstance(user.get(field), str) and user[field].strip() for field in ("login", "name")):
        pytest.fail("Bitly returned a user without a login or name.", pytrace=False)


@pytest.mark.bitly
def test_bitly_has_group(bitly_group_guids):
    print(f"Bitly group GUID count: {len(bitly_group_guids)}")


@pytest.mark.bitly
def test_bitly_group_links_are_readable(bitly_auth, bitly_group_guids):
    guid = quote(bitly_group_guids[0], safe="")
    _get(bitly_auth, f"/groups/{guid}/bitlinks", params={"size": 5}, read_json=False)


@pytest.mark.bitly
def test_bitly_created_registry_links_are_readable(repo_root, bitly_auth):
    registry = yaml.safe_load((repo_root / "docs/brand/links.yml").read_text(encoding="utf-8"))
    for key, entry in registry["links"].items():
        if entry.get("status") != "created":
            continue
        domain = registry["domain"]
        back_half = entry["back_half"]
        bitlink_id = quote(f"{domain}/{back_half}", safe="/")
        payload = _get(bitly_auth, f"/bitlinks/{bitlink_id}")
        if payload.get("long_url") != entry["url"]:
            pytest.fail(f"Bitly destination mismatch for registry entry {key!r}.", pytrace=False)


@pytest.mark.bitly
def test_bitly_configured_links_are_readable(repo_root, bitly_auth):
    config = (repo_root / "website/mkdocs.yml").read_text(encoding="utf-8")
    ids = sorted({f"bit.ly{urlsplit(url).path}" for url in BITLY_URL.findall(config)})
    if not ids:
        pytest.skip("No https://bit.ly/ links configured in website/mkdocs.yml.")
    for bitlink_id in ids:
        payload = _get(bitly_auth, f"/bitlinks/{quote(bitlink_id, safe='/')}")
        destination = payload.get("long_url")
        if not isinstance(destination, str) or not destination:
            pytest.fail("Bitly returned no long_url for a configured link.", pytrace=False)
        # Escape control characters and redact the token even if the API echoes it.
        print(f"{bitly_auth.redact(bitlink_id)!r} -> {bitly_auth.redact(destination)!r}")
