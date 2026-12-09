"""Resolve link:<key> references from the committed Bitly registry."""

import re
from pathlib import Path

import yaml

REGISTRY = Path(__file__).resolve().parents[1] / "docs" / "brand" / "links.yml"
_LINK = re.compile(r"(\]\()link:([A-Za-z0-9_-]+)(\))|(\bhref\s*=\s*[\"'])link:([A-Za-z0-9_-]+)([\"'])")


def load_registry(path=REGISTRY):
    with path.open(encoding="utf-8") as stream:
        registry = yaml.safe_load(stream)
    if not isinstance(registry, dict) or not isinstance(registry.get("links"), dict):
        raise ValueError(f"Invalid link registry: {path}")
    return registry["links"]


def resolve(key, links):
    entry = links.get(key)
    if entry is None:
        raise ValueError(f"Unknown link key: {key}")
    if entry.get("status") != "created" or not entry.get("short_url"):
        raise ValueError(f"Link '{key}' is not created (status: {entry.get('status', 'missing')}).")
    return entry["short_url"]


def on_config(config):
    links = load_registry()
    config.extra.setdefault("follow_pill", {})
    pill_url = config.extra["follow_pill"].get("linkedin_url")
    if isinstance(pill_url, str) and pill_url.startswith("link:"):
        config.extra["follow_pill"]["linkedin_url"] = resolve(pill_url[5:], links)
    for social in config.extra.get("social", []):
        social_url = social.get("link")
        if isinstance(social_url, str) and social_url.startswith("link:"):
            social["link"] = resolve(social_url[5:], links)
    global _LINKS
    _LINKS = links
    return config


def on_page_markdown(markdown, page, config, files):
    links = globals().get("_LINKS")
    if links is None:
        links = load_registry()

    def replace(match):
        key = match.group(2) or match.group(5)
        url = resolve(key, links)
        return f"{match.group(1) or match.group(4)}{url}{match.group(3) or match.group(6)}"

    return _LINK.sub(replace, markdown)
