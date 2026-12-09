#!/usr/bin/env python3
"""Manage the committed Bitly short-link registry."""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

import requests
import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "docs" / "brand" / "links.yml"
MKDOCS = ROOT / "website" / "mkdocs.yml"
API = "https://api-ssl.bitly.com/v4"
BACK_HALF = re.compile(r"[a-z0-9-]{1,50}\Z")


def redact(text, token):
    if not token:
        return str(text)
    return str(text).replace(token, "<redacted>").replace(quote(token, safe=""), "<redacted>")


def request(method, path, token, *, check_status=True, **kwargs):
    try:
        response = requests.request(
            method, f"{API}{path}", headers={"Authorization": f"Bearer {token}"},
            timeout=15, **kwargs,
        )
        if check_status and not response.ok:
            raise RuntimeError(f"Bitly {method} {path} returned HTTP {response.status_code}: {response.text}")
        return response
    except Exception as exc:
        raise RuntimeError(redact(exc, token)) from None


def update_yaml_text(text, links):
    """Update only short_url/status values, retaining comments and formatting."""
    lines = text.splitlines(keepends=True)
    for key, item in links.items():
        start = next((i for i, line in enumerate(lines) if line.startswith(f"  {key}:")), None)
        if start is None:
            raise ValueError(f"Registry entry missing from source text: {key}")
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("  ") and not lines[i].startswith("    ")), len(lines))
        for i in range(start + 1, end):
            if re.match(r"^    short_url:", lines[i]):
                lines[i] = f"    short_url: {item['short_url']}\n"
            elif re.match(r"^    status:", lines[i]):
                lines[i] = f"    status: {item['status']}\n"
    return "".join(lines)


def sync(apply=False, registry_path=REGISTRY, env_path=None, meta=False):
    raw = registry_path.read_text(encoding="utf-8")
    registry = yaml.safe_load(raw)
    if meta:
        values = dotenv_values(env_path or ROOT / ".env", interpolate=False)
        token = (values.get("BITLY_API_TOKEN") or "").strip()
        if not token:
            raise RuntimeError("BITLY_API_TOKEN is missing from .env.")
        if not all("!" <= char <= "~" for char in token):
            raise RuntimeError("BITLY_API_TOKEN must be a nonempty ASCII token.")
        domain = registry["domain"]
        for key, entry in registry["links"].items():
            if entry.get("status") != "created":
                continue
            bitlink_path = f"{domain}/{entry['back_half']}"
            path = f"/bitlinks/{quote(bitlink_path, safe='/')}"
            current = request("GET", path, token, allow_redirects=False).json()
            desired = {"title": entry.get("title", ""), "tags": entry.get("tags", [])}
            found = {"title": current.get("title", ""), "tags": current.get("tags", [])}
            if found == desired:
                print(f"Up to date {key}: title={desired['title']!r}, tags={desired['tags']!r}")
                continue
            print(f"Metadata diff {key}: title {found['title']!r} -> {desired['title']!r}; tags {found['tags']!r} -> {desired['tags']!r}")
            if apply:
                request("PATCH", path, token, json=desired, allow_redirects=False)
                print(f"Updated metadata {key}")
        return 0

    pending = [(key, entry) for key, entry in registry["links"].items() if entry.get("status") == "pending"]
    if not apply:
        for key, entry in pending:
            print(f"Would create {registry['domain']}/{entry['back_half']} -> {entry['url']} ({key})")
        if not pending:
            print("No pending Bitly links.")
        return 0

    values = dotenv_values(env_path or ROOT / ".env", interpolate=False)
    token = (values.get("BITLY_API_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("BITLY_API_TOKEN is missing from .env.")
    if not all("!" <= char <= "~" for char in token):
        raise RuntimeError("BITLY_API_TOKEN must be a nonempty ASCII token.")

    group_guid = None
    for key, entry in pending:
        domain = registry["domain"]
        back_half = entry["back_half"]
        encoded = quote(f"{domain}/{back_half}", safe="/")
        existing = request("GET", f"/bitlinks/{encoded}", token, check_status=False, allow_redirects=False)
        if existing.status_code == 200:
            payload = existing.json()
            entry["short_url"] = payload.get("link") or f"https://{domain}/{back_half}"
            entry["status"] = "created"
            print(f"Reused {entry['short_url']} ({key})")
            continue

        if group_guid is None:
            groups = request("GET", "/groups", token, allow_redirects=False).json().get("groups", [])
            group_guid = next((group.get("guid") for group in groups if isinstance(group, dict) and group.get("guid")), None)
            if not group_guid:
                raise RuntimeError("Bitly returned no groups with a GUID.")
        created = request("POST", "/bitlinks", token, json={
            "long_url": entry["url"], "domain": domain, "group_guid": group_guid,
            **({"title": entry["title"]} if entry.get("title") is not None else {}),
            **({"tags": entry["tags"]} if entry.get("tags") is not None else {}),
        }).json()
        bitlink_id = created.get("id")
        if not bitlink_id:
            raise RuntimeError("Bitly create response did not include a bitlink id.")
        request("POST", "/custom_bitlinks", token, json={
            "custom_bitlink": f"{domain}/{back_half}", "bitlink_id": bitlink_id,
        })
        entry["short_url"] = f"https://{domain}/{back_half}"
        entry["status"] = "created"
        print(f"Created {entry['short_url']} ({key})")

    registry_path.write_text(update_yaml_text(raw, registry["links"]), encoding="utf-8")
    return 0


def post_details(post_path, mkdocs_path=MKDOCS):
    """Read front matter and construct the public blog URL."""
    text = post_path.read_text(encoding="utf-8")
    match = re.match(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", text, re.S)
    if not match:
        raise ValueError(f"Post has no YAML front matter: {post_path}")
    metadata = yaml.safe_load(match.group(1)) or {}
    slug = metadata.get("slug") or re.sub(r"^dummy-", "", post_path.stem)
    if not isinstance(slug, str) or not slug:
        raise ValueError("Post slug must be a nonempty string.")
    created = (metadata.get("date") or {}).get("created")
    if not created:
        raise ValueError("Post front matter must include date.created to build its public URL.")
    created = created.isoformat() if hasattr(created, "isoformat") else str(created)
    date_match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", created)
    if not date_match:
        raise ValueError("Post date.created must use YYYY-MM-DD.")
    config_text = mkdocs_path.read_text(encoding="utf-8")
    site_match = re.search(r"^site_url:\s*['\"]?([^\s'\"]+)['\"]?\s*$", config_text, re.M)
    site_url = site_match.group(1).rstrip("/") if site_match else ""
    if not site_url:
        raise ValueError(f"site_url is missing from {mkdocs_path}.")
    year, month, day = date_match.groups()
    url = f"{site_url}/blog/{year}/{month}/{day}/{slug}/"
    title = metadata.get("title") or slug
    return slug, url, title


def add(post_path, channels=None, slug=None, url=None, dry_run=False,
        registry_path=REGISTRY, mkdocs_path=MKDOCS):
    post_slug, post_url, post_title = post_details(Path(post_path), mkdocs_path)
    slug = slug or post_slug
    if not isinstance(slug, str) or not slug:
        raise ValueError("Slug must be a nonempty string.")
    destination_url = url or post_url
    raw = registry_path.read_text(encoding="utf-8")
    registry = yaml.safe_load(raw)
    existing = registry.setdefault("links", {})
    channel_map = registry.get("channels", {})
    selected = [value.strip() for value in channels.split(",")] if isinstance(channels, str) and channels else list(channels or [])
    for channel in selected:
        if channel not in channel_map:
            valid = ", ".join(channel_map)
            raise ValueError(f"Unknown channel {channel!r}. Valid channels: {valid}.")

    entries = []
    for channel in selected:
        key = f"{slug}-{channel}"
        back_half = key
        if not BACK_HALF.fullmatch(back_half):
            raise ValueError(f"Invalid back-half {back_half!r}; use 1-50 lowercase letters, digits, or hyphens.")
        params = channel_map[channel]
        long_url = f"{destination_url}?{urlencode({'utm_source': params['source'], 'utm_medium': params['medium'], 'utm_campaign': slug})}"
        channel_name = {"linkedin": "LinkedIn", "buttondown": "Buttondown", "x": "X", "buffer": "Buffer"}.get(params["source"], params["source"].title())
        entries.append((key, {
            "url": long_url, "back_half": back_half, "short_url": "", "status": "pending",
            "title": f"{post_title} - {channel_name}", "tags": [slug, params["source"]],
        }))
    if not selected:
        key = slug
        if not BACK_HALF.fullmatch(key):
            raise ValueError(f"Invalid back-half {key!r}; use 1-50 lowercase letters, digits, or hyphens.")
        entries.append((key, {
            "url": destination_url, "back_half": key, "short_url": "", "status": "pending",
            "title": post_title, "tags": [slug],
        }))

    added = []
    for key, entry in entries:
        if key in existing:
            print(f"Skipped existing {key}")
        else:
            added.append((key, entry))
    if dry_run:
        for key, entry in added:
            print(f"Would add {key}: {entry['url']}")
        return 0
    if not added:
        return 0

    # Insert before the next top-level section, leaving comments and existing YAML intact.
    lines = raw.splitlines(keepends=True)
    links_line = next((i for i, line in enumerate(lines) if line.strip() == "links:"), None)
    if links_line is None:
        raise ValueError("Registry is missing the top-level links: section.")
    section_end = next((i for i in range(links_line + 1, len(lines)) if lines[i] and not lines[i][0].isspace() and not lines[i].startswith("#")), len(lines))
    addition = []
    if section_end > links_line + 1 and not lines[section_end - 1].endswith("\n"):
        lines[section_end - 1] += "\n"
    for key, entry in added:
        addition.extend([
            f"  {key}:\n", f"    url: {entry['url']}\n", f"    back_half: {entry['back_half']}\n",
            '    short_url: ""\n', "    status: pending\n",
            f"    title: {json.dumps(entry['title'], ensure_ascii=False)}\n",
            f"    tags: {json.dumps(entry['tags'], ensure_ascii=False)}\n",
        ])
        print(f"Added {key}: {entry['url']}")
    lines[section_end:section_end] = addition
    registry_path.write_text("".join(lines), encoding="utf-8")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    sync_parser = subparsers.add_parser("sync", help="sync pending links")
    sync_parser.add_argument("--apply", action="store_true", help="create/reuse links and update the registry")
    sync_parser.add_argument("--meta", action="store_true", help="compare/update metadata on created links")
    add_parser = subparsers.add_parser("add", help="add pending post links to the registry")
    add_parser.add_argument("post", type=Path)
    add_parser.add_argument("--channels", help="comma-separated channel keys")
    add_parser.add_argument("--slug")
    add_parser.add_argument("--url", help="override the public post URL")
    add_parser.add_argument("--dry-run", action="store_true", help="print entries without writing")
    args = parser.parse_args(argv)
    try:
        if args.command == "sync":
            return sync(apply=args.apply, meta=args.meta)
        return add(args.post, channels=args.channels, slug=args.slug, url=args.url, dry_run=args.dry_run)
    except Exception as exc:
        print(f"Error: {redact(exc, (dotenv_values(ROOT / '.env', interpolate=False).get('BITLY_API_TOKEN') or '').strip())}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
