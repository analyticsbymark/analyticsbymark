#!/usr/bin/env python3
"""Write a Markdown inventory from local LL2 pages, without network access."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from ll2_corpus import ROOT, TABLES, atomic

# Paths are hypotheses until observed. IDs are scoped to their endpoint.
JOINS = {
    "launches": {
        "pad.id": "pads",
        "pad.location.id": "locations",
        "launch_service_provider.id": "agencies",
        "rocket.configuration.id": "launcher_configurations",
        "rocket.launcher_stage[].launcher.id": "launchers",
        "rocket.spacecraft_stage.spacecraft.id": "spacecraft",
    },
    "pads": {"location.id": "locations"},
    "launcher_configurations": {"manufacturer.id": "agencies", "families[].id": "launcher_configuration_families"},
    "launchers": {"launcher_config.id": "launcher_configurations"},
    "spacecraft": {"spacecraft_config.id": "spacecraft_configurations"},
    "astronauts": {"agency.id": "agencies"},
    "events": {"launches[].id": "launches", "space_stations[].id": "space_stations"},
    "space_stations": {"owners[].id": "agencies"},
}


def flatten(value, path, fields):
    """Record types per path per row; repeated list elements count once."""
    if path:
        fields[path].add(type(value).__name__)
    if isinstance(value, dict):
        for key, child in value.items():
            flatten(child, f"{path}.{key}" if path else key, fields)
    elif isinstance(value, list):
        for child in value:
            flatten(child, path + "[]", fields)


def ids_at(row, path):
    values = [row]
    for part in path.split("."):
        out = []
        for item in values:
            if not isinstance(item, dict):
                continue
            value = item.get(part.removesuffix("[]"))
            if part.endswith("[]"):
                if isinstance(value, list):
                    out.extend(value)
            else:
                out.append(value)
        values = out
    return {value for value in values if type(value) in (int, str) and value != ""}


def scan(root, table, gaps):
    pages = rows = 0
    offsets = []
    keys = Counter()
    present, nonnull = Counter(), Counter()
    kinds = defaultdict(set)
    refs = defaultdict(set)
    nets = []
    for path in sorted((root / table).glob("[0-9]*.json")):
        try:
            offset = int(path.stem)
            batch = json.loads(path.read_bytes())["results"]
            if not isinstance(batch, list) or not all(isinstance(r, dict) for r in batch):
                raise ValueError("expected a results list of objects")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            gaps.append(f"`{table}/{path.name}` could not be read: {exc}")
            continue
        pages += 1
        offsets.append(offset)
        if table == "launches" and offsets[-1] != rows:
            gaps.append(f"`launches` has a non-contiguous page at offset {offset}.")
        for row in batch:
            rows += 1
            keys.update(ids_at(row, "id"))
            fields = defaultdict(set)
            flatten(row, "", fields)
            present.update(fields.keys())
            nonnull.update(path for path, types in fields.items() if types - {"NoneType"})
            for field, types in fields.items():
                kinds[field].update(types)
            for field in JOINS.get(table, {}):
                refs[field].update(ids_at(row, field))
            if table == "launches" and isinstance(row.get("net"), str):
                try:
                    net = datetime.fromisoformat(row["net"].replace("Z", "+00:00"))
                    if net.utcoffset() is not None:
                        nets.append(net.astimezone(timezone.utc))
                except ValueError:
                    pass
    return pages, rows, keys, present, nonnull, kinds, refs, nets


def dataset(root, kind):
    gaps = []
    table_names = TABLES if kind == "dev" else ("launches",)
    try:
        state = json.loads((root / "manifest.json").read_bytes())
    except (OSError, ValueError) as exc:
        state = {}
        gaps.append(f"Manifest unavailable: {exc}")
    stats = {table: scan(root, table, gaps) for table in table_names}
    lines = [
        "## Dev reference tables and launch fallback" if kind == "dev" else "## Production launch history (mining and reader gate)", "",
        f"Manifest source: `{state.get('source_host', 'unknown')}`; "
        f"launch NET cutoff: `{state.get('launch_net_before') or 'none'}`.", "",
    ]
    if kind == "dev":
        info = state.get("dev_comparison", {})
        lag = info.get("past_net_lag_vs_prod_seconds")
        lag_label = "not measured" if lag is None else f"{lag / 3600:+.1f} hours vs saved prod (positive = older)"
        lines += ["Space Devs describes dev as stale and limited; a completed cache covers only what dev serves.", "",
                  f"Dev maximum NET: `{info.get('max_net', 'unknown')}` "
                  f"(signed age at check: {info.get('max_net_age_seconds', 'unknown')} seconds; negative = future). "
                  f"Latest past NET at the shared cutoff `{info.get('past_cutoff', 'unknown')}`: "
                  f"`{info.get('max_past_net', 'unknown')}`; lag {lag_label}. "
                  "NET is a schedule field, not evidence of when the database was refreshed.", "",
                  f"Normal-mode top-level key diff: dev-only `{info.get('only_dev', 'unknown')}`, "
                  f"prod-only `{info.get('only_prod', 'unknown')}` (one record per host).", ""]
    lines += [
        "### Tables", "",
        "| Table | Pages read | Rows read | API count last seen | Manifest status | Distinct IDs | Duplicate excess | Missing IDs |",
        "| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
    ]
    for table, (pages, rows, keys, *_) in stats.items():
        manifest = state.get("tables", {}).get(table, {})
        status = manifest.get("status", "unknown")
        missing = rows - sum(keys.values())
        duplicates = sum(keys.values()) - len(keys)
        lines.append(f"| `{table}` | {pages} | {rows} | {manifest.get('api_count', '—') or '—'} | "
                     f"{status} | {len(keys)} | {duplicates} | {missing} |")
        if status not in ("complete", "slice_complete"):
            gaps.append(f"`{table}`: {status}; cached rows do not establish full coverage.")
        if rows != manifest.get("rows", 0):
            gaps.append(f"`{table}`: rows read differ from the manifest; rerun after the downloader finishes its page.")
        if missing or duplicates:
            gaps.append(f"`{table}`: {missing} rows without an ID; {duplicates} duplicate excess rows.")
    launch = state.get("tables", {}).get("launches", {})
    lines += ["", f"Launch pages fetched from `{launch.get('first_fetched_at') or 'unknown'}` "
                  f"through `{launch.get('last_fetched_at') or 'unknown'}`."]
    if kind == "prod":
        lines += ["", "Mine all cached production launch pages, newest first. The reader gate "
                  "uses only the newest 1,000 (first ten contiguous pages). The table counts above "
                  "refer to the full cache, not the gate."]
    else:
        lines += ["", "Use dev for reference tables and as a labelled launch fallback. Dev joins "
                  "below describe dev rows only; verify production-to-dev IDs separately."]
    nets = stats["launches"][-1]
    if nets:
        lines += ["", f"Observed launch NET range: {min(nets).isoformat()} to {max(nets).isoformat()}. "
                  "NET means no earlier than, not actual liftoff."]
    lines += ["", "### Candidate joins", "",
              "Matches use distinct cached IDs. Unmatched IDs can reflect incomplete target tables; "
              "zero observed source keys means the path is not validated in this cache.", "",
              "| Source path | Target | Source keys | Matched | Unmatched |",
              "| --- | --- | ---: | ---: | ---: |"]
    for table, joins in JOINS.items():
        for field, target in joins.items():
            if table not in stats or target not in stats:
                continue
            refs = stats[table][6][field]
            matches = len(refs.intersection(stats[target][2]))
            lines.append(f"| `{table}.{field}` | `{target}.id` | {len(refs)} | {matches} | {len(refs) - matches} |")
    lines += ["", "### Gaps and caveats", "",
              "- Offset pages are not a frozen snapshot; records can move or change mid-download.",
              "- Coverage describes cached rows and serializer fields, not the whole database.",
              *(f"- {gap}" for gap in gaps), "", "### Field coverage", "",
              "Counts are per row. Null differs from absent; an empty array is non-null."]
    for table, (_, rows, _, present, nonnull, kinds, _, _) in stats.items():
        if not rows:
            continue
        lines += ["", f"#### `{table}`", "", "| Field | Present | Non-null | Types |",
                  "| --- | ---: | ---: | --- |"]
        for field in sorted(present):
            lines.append(f"| `{field}` | {present[field]}/{rows} | {nonnull[field]}/{rows} "
                         f"| {', '.join(sorted(kinds[field]))} |")
    return lines


def profile(root):
    lines = ["# Launch Library 2 local data map", "",
             "Source: [Launch Library 2 by The Space Devs](https://thespacedevs.com/llapi). "
             "Local cache only; do not redistribute raw pages.", "",
             f"Profiled {datetime.now(timezone.utc).isoformat(timespec='seconds')}.", ""]
    for kind in ("dev", "prod"):
        lines += dataset(root / kind, kind) + [""]
    atomic(root / "data_map.md", ("\n".join(lines) + "\n").encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="local corpus directory")
    args = parser.parse_args()
    args.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    profile(args.root)
    print(args.root / "data_map.md")
