#!/usr/bin/env python3
"""Write a Markdown inventory from local LL2 pages, without network access."""
import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from ll2_corpus import PROD_PAGES, ROOT, TABLES, atomic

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
        lines += ["", "Mine all cached production launch pages, newest first. Angle screening uses "
                  "the newest 1,000 (first ten contiguous pages); each reader query is then tested "
                  "against this cache with its own filters. The table counts above refer to the "
                  "full cache."]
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
    return lines, stats


def cross_host(prod, dev):
    """Report prod launch references that resolve in dev reference tables."""
    lines = ["### Cross-host joins (prod launches to dev reference tables)", "",
             "IDs are matched across hosts; unmatched keys may be newer than the stale dev cache.", "",
             "| Source path | Target | Source keys | Matched | Unmatched |",
             "| --- | --- | ---: | ---: | ---: |"]
    if "launches" not in prod:
        return lines + ["", "No prod launch pages to check."]
    refs = prod["launches"][6]
    for field, target in JOINS["launches"].items():
        if target not in dev or not refs[field]:
            continue
        matches = len(refs[field].intersection(dev[target][2]))
        lines.append(f"| `launches.{field}` | dev `{target}.id` | {len(refs[field])} | {matches} | "
                     f"{len(refs[field]) - matches} |")
    return lines


# ---------------------------------------------------------------- practice-card candidates
SLICE_ROWS = PROD_PAGES * 100  # the screening slice: newest 1,000 prod launches
SKIP = re.compile(r"(url|image|logo|description|social|wiki|info_|map_|thumbnail|credit|license)", re.I)
KEYLIKE = re.compile(r"(^|\.)(id|launch_designator|designator|serial_number|serial|code|abbrev|slug)$")
COUNTER = re.compile(r"(total|count|successful|failed|attempted|consecutive|pending)", re.I)
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")
MIN_PARENTS = 5  # a grouping with fewer parents (e.g. celestial body: Earth) isn't a useful report
ERAS = ((1957, 1979), (1980, 1999), (2000, 2019), (2020, 2099))
TOP = 8


def per_parent(items, at, keep):
    """Keep at most `keep` items per parent path (item[at] is the field path), in order."""
    seen, out = Counter(), []
    for item in items:
        parent = item[at].rpartition(".")[0] or item[at]
        if seen[parent] < keep:
            seen[parent] += 1
            out.append(item)
    return out


def leaves(row, path=""):
    """Flatten dicts (not lists) to {path: value}; a list or null stays a leaf at its own path."""
    out = {}
    for key, value in row.items():
        here = f"{path}.{key}" if path else key
        if isinstance(value, dict):
            out.update(leaves(value, here))
        else:
            out[here] = value
    return out


def prod_rows(root):
    """Prod launch rows in page order (newest first), flattened."""
    rows = []
    for path in sorted((root / "prod" / "launches").glob("[0-9]*.json")):
        try:
            batch = json.loads(path.read_bytes())["results"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        rows.extend(leaves(r) for r in batch if isinstance(r, dict))
    return rows


def share(n, d):
    return f"{n}/{d} ({n / d:.0%})" if d else "0/0"


def year(row):
    net = row.get("net")
    return int(net[:4]) if isinstance(net, str) and net[:4].isdigit() else None


def candidates(root):
    """Leads for practice-card angles, from field shapes in the prod launch cache."""
    rows = prod_rows(root)
    lines = ["## Practice-card candidates (prod launches)", "",
             "Leads, not findings: field shapes that often make a practice-card angle "
             "(`.claude/skills/sk_space_example/practices.md`). Check each on the task before using it. "
             f"Slice = the newest {SLICE_ROWS:,} launches (screening slice); full = every cached launch."]
    if not rows:
        return lines + ["", "No prod launch pages cached."]
    sl, full = rows[:SLICE_ROWS], rows
    bad = lambda r: r.get("status.abbrev") not in (None, "Success")  # noqa: E731
    paths = sorted({p for r in sl for p in r} - {"id"})
    nul = lambda r, p: r.get(p) in (None, "")  # noqa: E731
    nb, ng = sum(map(bad, sl)), len(sl) - sum(map(bad, sl))
    fb, fn = sum(map(bad, full)), len(full)
    lines += ["", f"Slice: {len(sl):,} launches, {share(nb, len(sl))} not successful. "
              f"Full: {fn:,} launches, {share(fb, fn)} not successful."]

    # P1 lookup: a key that is often missing, and missing more for one outcome
    keyrows = []
    for p in paths:
        if not KEYLIKE.search(p) or SKIP.search(p) or "[]" in p:
            continue
        if any(isinstance(r.get(p), (list, dict, bool)) for r in sl):
            continue
        miss = sum(nul(r, p) for r in sl)
        if not 0.02 <= miss / len(sl) <= 0.9:
            continue
        mb = sum(nul(r, p) for r in sl if bad(r))
        mg = miss - mb
        gap = (mb / nb if nb else 0) - (mg / ng if ng else 0)
        keyrows.append((abs(gap), p, miss, mb, mg, sum(nul(r, p) for r in full)))
    lines += ["", "### P1 joins: keys that are often missing (a lookup on them drops rows)", "",
              "| Key | Missing in slice | Missing, not successful | Missing, successful | Missing in full |",
              "| --- | ---: | ---: | ---: | ---: |"]
    for _, p, miss, mb, mg, mf in sorted(keyrows, reverse=True)[:TOP]:
        lines.append(f"| `{p}` | {share(miss, len(sl))} | {share(mb, nb)} | {share(mg, ng)} | {share(mf, fn)} |")
    lines += ["", "A big gap between the two outcome columns means the key is not missing at random: "
              "an inner join changes the outcome rate."]

    # P1 fan-out: a list with zero, one or many items per launch
    lists = [p for p in paths if any(isinstance(r.get(p), list) for r in sl) and not SKIP.search(p)]
    fan = []
    for p in lists:
        n = [len(r[p]) if isinstance(r.get(p), list) else 0 for r in sl]
        zero, one, many = sum(v == 0 for v in n), sum(v == 1 for v in n), sum(v > 1 for v in n)
        if many == 0 and zero == 0:
            continue
        fan.append((many + zero, p, zero, one, many, sum(n), sum(max(v, 1) for v in n)))
    lines += ["", "### P1 joins: lists with zero, one or many items (a join drops or repeats rows)", "",
              "| List | No items | One | Several | Rows after inner join | Rows after left join |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for _, p, zero, one, many, inner, left in sorted(fan, reverse=True)[:TOP]:
        lines.append(f"| `{p}` | {zero:,} | {one:,} | {many:,} | {inner:,} | {left:,} |")

    # P5: a parent's counter repeated on each child row
    reps = []
    for p in paths:
        parent, _, name = p.rpartition(".")
        if not parent or "[]" in p or not COUNTER.search(name) or SKIP.search(p):
            continue
        vals = [(r.get(f"{parent}.id"), r.get(p)) for r in sl]
        vals = [(k, v) for k, v in vals if k is not None and isinstance(v, int) and not isinstance(v, bool)]
        if len(vals) < len(sl) * 0.5:
            continue
        by = defaultdict(set)
        rowsper = Counter()
        for k, v in vals:
            by[k].add(v)
            rowsper[k] += 1
        if len(by) < MIN_PARENTS or sum(len(v) == 1 for v in by.values()) < 0.95 * len(by) or max(rowsper.values()) < 2:
            continue
        once = sum(max(v) for v in by.values())
        total = sum(v for _, v in vals)
        if not once or total <= once:
            continue
        top = max(rowsper, key=lambda k: rowsper[k] * max(by[k]))
        label = next((r.get(f"{parent}.name") for r in sl if r.get(f"{parent}.id") == top), top)
        reps.append((total / once, p, len(by), total, once, label, rowsper[top], max(by[top])))
    lines += ["", "### P5 aggregations: a parent's total repeated on every row (summing it inflates)", "",
              "| Field | Parents | Sum over rows | Once per parent | × | Biggest example |",
              "| --- | ---: | ---: | ---: | ---: | --- |"]
    for x, p, parents, total, once, label, nrows, value in per_parent(sorted(reps, reverse=True), 1, 2)[:TOP]:
        lines.append(f"| `{p}` | {parents} | {total:,} | {once:,} | {x:,.0f} | {label}: {nrows} rows × {value:,} |")

    # P4: timestamps that arrive as text
    stamps = []
    for p in paths:
        vals = [r.get(p) for r in sl if isinstance(r.get(p), str) and r.get(p)]
        if len(vals) < 0.5 * len(sl) or SKIP.search(p):
            continue
        ok = sum(bool(ISO.match(v)) for v in vals)
        if ok >= 0.95 * len(vals):
            stamps.append((len(vals), p, vals[0]))
    lines += ["", "### P4 types: timestamps stored as text (a CSV opened in Excel keeps them as text)", "",
              "| Field | Non-empty in slice | Example |", "| --- | ---: | --- |"]
    for n, p, ex in sorted(stamps, reverse=True)[:TOP]:
        lines.append(f"| `{p}` | {n:,} | `{ex}` |")

    # P3: the slice is not the history
    eras = [(a, b, [r for r in full if year(r) and a <= year(r) <= b]) for a, b in ERAS]
    shifts = []
    for p in paths:
        if "[]" in p or SKIP.search(p):
            continue
        s1 = sum(not nul(r, p) for r in sl) / len(sl)
        s2 = sum(not nul(r, p) for r in full) / fn
        if abs(s1 - s2) >= 0.2:
            shifts.append((abs(s1 - s2), p, s1, s2,
                           [sum(not nul(r, p) for r in e) / len(e) if e else 0 for _, _, e in eras]))
    lines += ["", "### P3 samples: fields whose coverage in the slice differs from the full history", "",
              f"Outcome rate: slice {share(nb, len(sl))} not successful vs full {share(fb, fn)}.", "",
              "| Field | Non-null, slice | Non-null, full | " + " | ".join(f"{a}–{str(b)[2:] if b < 2099 else ''}" for a, b in ERAS) + " |",
              "| --- | ---: | ---: | " + " | ".join("---:" for _ in ERAS) + " |"]
    for _, p, s1, s2, es in per_parent(sorted(shifts, reverse=True), 1, 1)[:TOP]:
        lines.append(f"| `{p}` | {s1:.0%} | {s2:.0%} | " + " | ".join(f"{e:.0%}" for e in es) + " |")
    return lines


def profile(root):
    lines = ["# Launch Library 2 local data map", "",
             "Source: [Launch Library 2 by The Space Devs](https://thespacedevs.com/llapi). "
             "Local cache only; do not redistribute raw pages.", "",
             f"Profiled {datetime.now(timezone.utc).isoformat(timespec='seconds')}.", ""]
    stats = {}
    for kind in ("dev", "prod"):
        section, stats[kind] = dataset(root / kind, kind)
        lines += section + [""]
    lines += cross_host(stats["prod"], stats["dev"]) + [""]
    lines += candidates(root) + [""]
    atomic(root / "data_map.md", ("\n".join(lines) + "\n").encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="local corpus directory")
    args = parser.parse_args()
    args.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    profile(args.root)
    print(args.root / "data_map.md")
