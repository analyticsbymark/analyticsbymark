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

    registry_path.write_text(insert_entries(raw, added), encoding="utf-8")
    return 0


def insert_entries(raw, added):
    """Insert pending entries at the end of links:, leaving comments and existing YAML intact."""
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
    return "".join(lines)


def site_url_from(mkdocs_path=MKDOCS):
    match = re.search(r"^site_url:\s*['\"]?([^\s'\"]+)['\"]?\s*$", mkdocs_path.read_text(encoding="utf-8"), re.M)
    if not match:
        raise ValueError(f"site_url is missing from {mkdocs_path}.")
    return match.group(1).rstrip("/")


def plan_links(slug, dests, channel, placement=None, registry=None, site_url="", tags=()):
    """Build (key, entry) pairs for links from a piece of content to named destinations.

    tags: extra Bitly tags (e.g. the content's theme: card-p1-joins, villain-join-juggler), added after the defaults.
    """
    if not isinstance(slug, str) or not BACK_HALF.fullmatch(slug):
        raise ValueError(f"Invalid slug {slug!r}; use lowercase letters, digits, or hyphens.")
    if placement is not None and not BACK_HALF.fullmatch(placement):
        raise ValueError(f"Invalid placement {placement!r}; use lowercase letters, digits, or hyphens.")
    for tag in tags:
        if not isinstance(tag, str) or not BACK_HALF.fullmatch(tag):
            raise ValueError(f"Invalid tag {tag!r}; use lowercase letters, digits, or hyphens (at most 50).")
    channels = registry.get("channels", {})
    destinations = registry.get("destinations", {})
    if channel not in channels:
        raise ValueError(f"Unknown channel {channel!r}. Valid channels: {', '.join(channels)}.")
    selected = [d.strip() for d in dests.split(",") if d.strip()] if isinstance(dests, str) else list(dests)
    if not selected:
        raise ValueError("Give at least one destination.")
    params = channels[channel]
    content = f"{channel}-{placement}" if placement else channel
    entries = []
    for dest in selected:
        if dest not in destinations:
            raise ValueError(f"Unknown destination {dest!r}. Valid destinations: {', '.join(destinations)}.")
        target = destinations[dest]
        if "path" in target:
            base = f"{site_url}{target['path']}"
        elif "url" in target:
            base = target["url"]
        else:
            raise ValueError(f"Destination {dest!r} needs a path or url.")
        if target.get("utm", "path" in target):
            base = f"{base}?{urlencode({'utm_source': params['source'], 'utm_medium': params['medium'], 'utm_campaign': slug, 'utm_content': content})}"
        key = f"{slug}-{content}-{dest}"
        if not BACK_HALF.fullmatch(key):
            raise ValueError(f"Back-half {key!r} is longer than 50 characters; pass a shorter --slug.")
        label = f"{params['source']} {placement}" if placement else params["source"]
        entries.append((key, {
            "url": base, "back_half": key, "short_url": "", "status": "pending",
            "title": f"{target.get('title', dest.title())} - {slug} ({label})",
            "tags": list(dict.fromkeys([slug, params["source"], dest, *tags])),
        }))
    return entries


def add_link(slug, dests, channel, placement=None, dry_run=False,
             registry_path=REGISTRY, mkdocs_path=MKDOCS, tags=()):
    """Add pending links from one piece of content (post, file, page) to named destinations."""
    raw = registry_path.read_text(encoding="utf-8")
    registry = yaml.safe_load(raw)
    existing = registry.setdefault("links", {}) or {}
    entries = plan_links(slug, dests, channel, placement, registry, site_url_from(mkdocs_path), tags=tags)
    back_halves = {entry.get("back_half"): key for key, entry in existing.items()}
    added = []
    for key, entry in entries:
        if key in existing:
            same = existing[key].get("url") == entry["url"]
            print(f"Skipped existing {key}" + ("" if same else f" (registry URL differs: {existing[key].get('url')})"))
        elif entry["back_half"] in back_halves:
            raise ValueError(f"Back-half {entry['back_half']!r} is already used by {back_halves[entry['back_half']]!r}.")
        else:
            added.append((key, entry))
    if dry_run:
        for key, entry in added:
            print(f"Would add {key}: {entry['url']}  tags={entry['tags']}")
        return 0
    if added:
        registry_path.write_text(insert_entries(raw, added), encoding="utf-8")
    return 0


def list_links(slug=None, registry_path=REGISTRY):
    """Print registry links (optionally one slug's) with ready-to-paste formats."""
    registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    rows = [(k, e) for k, e in (registry.get("links") or {}).items()
            if slug is None or slug in (e.get("tags") or []) or k.startswith(f"{slug}-")]
    if not rows:
        print("No matching links.")
    for key, entry in rows:
        short = entry.get("short_url") or f"(pending) https://{registry['domain']}/{entry['back_half']}"
        print(f"{key}\t{entry.get('status')}\t{short}\n  -> {entry['url']}")
        if entry.get("status") == "created":
            tags = entry.get("tags") or []
            dest = registry.get("destinations", {}).get(tags[-1], {}) if tags else {}
            text = dest.get("label") or entry.get("title", key)
            print(f"  markdown: link:{key}\n  excel:    =HYPERLINK(\"{short}\",\"{text}\")")
    return 0


def verify(slug=None, registry_path=REGISTRY, env_path=None):
    """Read-only: confirm each created link's Bitly long URL matches the registry."""
    registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    values = dotenv_values(env_path or ROOT / ".env", interpolate=False)
    token = (values.get("BITLY_API_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("BITLY_API_TOKEN is missing from .env.")
    domain, failures = registry["domain"], 0
    for key, entry in (registry.get("links") or {}).items():
        if entry.get("status") != "created" or (slug and slug not in (entry.get("tags") or []) and not key.startswith(f"{slug}-")):
            continue
        bitlink = f"{domain}/{entry['back_half']}"
        path = f"/bitlinks/{quote(bitlink, safe='/')}"
        found = request("GET", path, token, allow_redirects=False).json().get("long_url")
        ok = found == entry["url"]
        failures += not ok
        print(f"{'OK  ' if ok else 'DIFF'} {key}: {found}" + ("" if ok else f" (registry: {entry['url']})"))
    return 1 if failures else 0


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
    link_parser = subparsers.add_parser("add-link", help="add pending links from a piece of content to named destinations")
    link_parser.add_argument("--slug", required=True, help="content slug, used as utm_campaign")
    link_parser.add_argument("--dest", required=True, help="comma-separated destination keys from links.yml")
    link_parser.add_argument("--channel", required=True, help="channel key from links.yml (where the link is placed)")
    link_parser.add_argument("--placement", help="optional position within the content, e.g. cover")
    link_parser.add_argument("--tag", action="append", default=[], dest="tags",
                             help="extra Bitly tag, repeatable (e.g. card-p1-joins)")
    link_parser.add_argument("--dry-run", action="store_true", help="print entries without writing")
    list_parser = subparsers.add_parser("list", help="print links with ready-to-paste formats")
    list_parser.add_argument("--slug")
    verify_parser = subparsers.add_parser("verify", help="read-only check that created links point at the registry URL")
    verify_parser.add_argument("--slug")
    args = parser.parse_args(argv)
    try:
        if args.command == "sync":
            return sync(apply=args.apply, meta=args.meta)
        if args.command == "add-link":
            return add_link(args.slug, args.dest, args.channel, args.placement, dry_run=args.dry_run, tags=args.tags)
        if args.command == "list":
            return list_links(args.slug)
        if args.command == "verify":
            return verify(args.slug)
        return add(args.post, channels=args.channels, slug=args.slug, url=args.url, dry_run=args.dry_run)
    except Exception as exc:
        print(f"Error: {redact(exc, (dotenv_values(ROOT / '.env', interpolate=False).get('BITLY_API_TOKEN') or '').strip())}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
