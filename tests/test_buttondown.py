"""Check the local Buttondown setup and, when configured, the live API."""

import subprocess
from urllib.parse import quote

import pytest
import requests
from dotenv import dotenv_values
from mkdocs.config import load_config

API_BASE = "https://api.buttondown.com/v1"
KEY_NAME = "BUTTONDOWN_API_KEY"


class ButtondownAuth(requests.auth.AuthBase):
    """Add a token to outgoing requests without exposing it in repr."""

    def __init__(self, key: str):
        if not key or not all("!" <= character <= "~" for character in key):
            raise ValueError("BUTTONDOWN_API_KEY must be a nonempty ASCII token.")
        self._key = key

    def __repr__(self) -> str:
        return "ButtondownAuth(<redacted>)"

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        request.headers["Authorization"] = f"Token {self._key}"
        return request

    def redact(self, text: str) -> str:
        return text.replace(self._key, "<redacted>")


def test_buttondown_example_has_empty_key(repo_root):
    example = dotenv_values(repo_root / ".env.example", interpolate=False)
    if KEY_NAME not in example or example[KEY_NAME] != "":
        pytest.fail(".env.example must define an empty BUTTONDOWN_API_KEY.", pytrace=False)


def test_local_env_is_ignored(repo_root):
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--", ".env"], cwd=repo_root, check=False
    )
    assert result.returncode == 0, "The repo-root .env must be ignored and untracked."


def test_buttondown_auth_header_redacts_key():
    fake_key = "offline-test-token"
    auth = ButtondownAuth(fake_key)
    request = requests.Request("GET", f"{API_BASE}/newsletters", auth=auth).prepare()
    assert request.headers["Authorization"] == f"Token {fake_key}"
    assert fake_key not in repr(auth)
    with pytest.raises(ValueError) as error:
        ButtondownAuth(f"{fake_key}\n")
    assert fake_key not in str(error.value)
    assert fake_key not in repr(error.value)


@pytest.fixture
def buttondown_auth(repo_root):
    values = dotenv_values(repo_root / ".env", interpolate=False)
    key = (values.get(KEY_NAME) or "").strip()
    if not key:
        pytest.skip("Set BUTTONDOWN_API_KEY in the repo-root .env to run live checks.")
    try:
        return ButtondownAuth(key)
    except ValueError:
        pytest.fail("BUTTONDOWN_API_KEY in .env is not a valid token format.", pytrace=False)


def _get(auth, path, *, read_json=False, missing_ok=False):
    try:
        with requests.get(
            f"{API_BASE}{path}",
            auth=auth,
            timeout=10,
            allow_redirects=False,
            stream=True,
        ) as response:
            if missing_ok and response.status_code == 404:
                return None
            if response.status_code != 200:
                pytest.fail(
                    f"Buttondown GET {auth.redact(path)} returned HTTP "
                    f"{response.status_code}; expected 200.",
                    pytrace=False,
                )
            return response.json() if read_json else None
    except requests.RequestException:
        # Do not report the exception, request headers, or response content.
        pass
    pytest.fail(
        f"Buttondown GET {auth.redact(path)} failed (network error or invalid JSON).",
        pytrace=False,
    )


@pytest.mark.buttondown
def test_buttondown_key_is_valid(buttondown_auth):
    _get(buttondown_auth, "/newsletters")


@pytest.mark.buttondown
def test_buttondown_has_newsletter(buttondown_auth):
    payload = _get(buttondown_auth, "/newsletters", read_json=True)
    newsletters = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(newsletters, list) or not newsletters:
        pytest.fail("Buttondown did not return any newsletters.", pytrace=False)
    newsletter = newsletters[0]
    if not isinstance(newsletter, dict) or not all(
        isinstance(newsletter.get(field), str) and newsletter[field]
        for field in ("id", "username")
    ):
        pytest.fail("Buttondown returned a newsletter without an ID or username.", pytrace=False)

    newsletter_id = quote(newsletter["id"], safe="")
    domain = _get(
        buttondown_auth, f"/newsletters/{newsletter_id}/sending-domain",
        read_json=True, missing_ok=True,
    )
    status = domain.get("status") or "not reported" if isinstance(domain, dict) else "unavailable"
    print(buttondown_auth.redact(
        f"Buttondown newsletter: {newsletter['username']}; sending-domain status: {status}"
    ))


@pytest.mark.buttondown
def test_buttondown_subscribers_are_readable(buttondown_auth):
    _get(buttondown_auth, "/subscribers")


@pytest.mark.buttondown
def test_configured_username_matches_buttondown(repo_root, buttondown_auth):
    config = load_config(config_file=str(repo_root / "website" / "mkdocs.yml"))
    username = config.extra["newsletter"]["username"]
    payload = _get(buttondown_auth, "/newsletters", read_json=True)
    if not any(newsletter.get("username") == username for newsletter in payload["results"]):
        pytest.fail("MkDocs newsletter username is not listed by Buttondown.", pytrace=False)
