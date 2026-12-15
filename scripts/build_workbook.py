#!/usr/bin/env python3
"""Build a branded Excel download for an article from a YAML spec.

The spec (docs/downloads/<slug>.yml) lists a trimmed data snapshot and the
article's exhibits. Exhibit cells use a small vocabulary (count, sum, ratio,
value, ref) that the builder turns into live Excel formulas AND evaluates in
Python, so each formula is stored with its computed result and checked against
the number published in the article (`expect`). Any mismatch stops the build.

Usage:
  uv run python scripts/build_workbook.py docs/downloads/<slug>.yml [--draft] [--out PATH]

--draft writes to the gitignored kit folder and uses long URLs for links that
are not yet created in Bitly; a final build needs created short links.
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path

import xlsxwriter
import yaml
from io import BytesIO
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    bitly = import_module("scripts.bitly_links")
finally:
    sys.path.pop(0)

LOGO = ROOT / "website/docs/assets/logo.png"
DOWNLOADS = ROOT / "website/docs/assets/downloads"
KITS = ROOT / "website/samples/kits"
CORPUS = ROOT / "website/samples/ll2-local/corpus/prod"
CREDIT = "Launch Library 2 by The Space Devs"
CREDIT_URL = "https://thespacedevs.com/llapi"
TERMS_URL = "https://github.com/TheSpaceDevs/Tutorials/blob/main/faqs/faq_TSD.md#terms-of-use"

# Brand palette (website/docs/assets/extra.css).
INK, DEEP, MID, ACCENT, MINT, SOFT, PALE = "#2A3A36", "#384D48", "#5C8076", "#2E6650", "#8FD1B5", "#C9D8D2", "#EAF0EE"
SERIES = [ACCENT, "#9AA5B1", MID, MINT]

MAX_COLUMNS = 12
MAX_ROWS = 1000
NAME = re.compile(r"[a-z][a-z0-9_]{0,30}\Z")
CELLISH = re.compile(r"[a-z]{1,3}[0-9]+|r[0-9]*c?[0-9]*|c[0-9]*")
# Only short factual fields go into a public snapshot: no free text, media or links.
DENIED = re.compile(r"(^|\.)(description|image|images|thumbnail|infographic|logo|program|[a-z_]*urls?|map_image)(\.|$)", re.I)


class SpecError(ValueError):
    """The spec or its data does not meet the workbook rules."""


# ---------------------------------------------------------------- data


def pluck(row, path):
    value = row
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            raise SpecError(f"Field {path!r} is missing from a launch row.")
        value = value[part]
    if isinstance(value, (dict, list)):
        raise SpecError(f"Field {path!r} is not a single value; pick a scalar field.")
    return value


def load_rows(data, corpus=CORPUS):
    """Return (rows, meta) for the snapshot the spec asks for."""
    if data.get("source") != "ll2-prod":
        raise SpecError("data.source must be ll2-prod.")
    newest = data.get("newest")
    if not isinstance(newest, int) or not 1 <= newest <= MAX_ROWS:
        raise SpecError(f"data.newest must be 1-{MAX_ROWS} rows.")
    manifest = json.loads((corpus / "manifest.json").read_text())
    pages = sorted((corpus / "launches").glob("*.json"))
    raw = []
    for page in pages:
        raw.extend(json.loads(page.read_text())["results"])
        if len(raw) >= newest:
            break
    raw = raw[:newest]
    if len(raw) < newest or len({r["id"] for r in raw}) != len(raw):
        raise SpecError("Cache does not hold that many unique launches.")
    columns = data.get("columns") or {}
    if not columns or len(columns) > MAX_COLUMNS:
        raise SpecError(f"data.columns must list 1-{MAX_COLUMNS} fields.")
    for name, path in columns.items():
        if not NAME.fullmatch(name):
            raise SpecError(f"Column name {name!r} must be snake_case.")
        if DENIED.search(path):
            raise SpecError(f"Field {path!r} is free text, media or a link; it can't go in a public snapshot.")
    rows = [{name: pluck(r, path) for name, path in columns.items()} for r in raw]
    for spec in data.get("derived") or []:
        name = spec["name"]
        if not NAME.fullmatch(name) or name in rows[0]:
            raise SpecError(f"Derived column {name!r} must be a new snake_case name.")
        for row in rows:
            row[name] = derive(spec, row)
    nets = [r["net"] for r in raw]
    meta = {"cutoff": manifest["launch_net_before"], "n": len(rows),
            "net_min": min(nets)[:10], "net_max": max(nets)[:10]}
    return rows, meta


def derive(spec, row):
    if "if_equals" in spec:
        col, value = spec["if_equals"]["column"], spec["if_equals"]["value"]
        return spec["then"] if row[col] == value else spec["else"]
    if "if_blank" in spec:
        value = row[spec["if_blank"]]
        return spec["then"] if value is None or str(value).strip() == "" else spec["else"]
    raise SpecError(f"Derived column {spec.get('name')!r} needs if_equals or if_blank.")


def derive_formula(spec, table):
    """Excel formula for a derived column, as a this-row structured reference."""
    if "if_equals" in spec:
        col, value = spec["if_equals"]["column"], spec["if_equals"]["value"]
        return f'=IF({table}[[#This Row],[{col}]]={json.dumps(value)},{json.dumps(spec["then"])},{json.dumps(spec["else"])})'
    col = spec["if_blank"]
    return f'=IF(LEN({table}[[#This Row],[{col}]])=0,{json.dumps(spec["then"])},{json.dumps(spec["else"])})'


# ------------------------------------------------------------- cells


class Calc:
    """Evaluate the exhibit cell vocabulary and emit matching Excel formulas."""

    def __init__(self, rows, table):
        self.rows, self.table, self.names = rows, table, {}

    def cell(self, spec):
        """Return (formula or None, value)."""
        if not isinstance(spec, dict):
            return None, spec
        if "value" in spec:
            return None, spec["value"]
        if "count" in spec:
            criteria = spec["count"] or {}
            for col in criteria:
                if col not in self.rows[0]:
                    raise SpecError(f"count uses unknown column {col!r}.")
            value = sum(all(row[c] == v for c, v in criteria.items()) for row in self.rows)
            if not criteria:
                first = next(iter(self.rows[0]))
                return f"=ROWS({self.table}[{first}])", value
            parts = ",".join(f"{self.table}[{c}],{json.dumps(v)}" for c, v in criteria.items())
            return f"=COUNTIFS({parts})", value
        if "sum" in spec:
            refs = spec["sum"]
            return "=" + "+".join(refs), sum(self.lookup(r) for r in refs)
        if "ratio" in spec:
            top, bottom = spec["ratio"]
            den = self.lookup(bottom)
            return f"=IF({bottom}=0,0,{top}/{bottom})", (self.lookup(top) / den if den else 0)
        if "ref" in spec:
            return f"={spec['ref']}", self.lookup(spec["ref"])
        raise SpecError(f"Unknown cell {spec!r}; use value, count, sum, ratio or ref.")

    def lookup(self, name):
        if name not in self.names:
            raise SpecError(f"Name {name!r} is used before it is defined.")
        return self.names[name]


def close(actual, expect, fmt):
    """Compare a built value with the article's: percents as displayed (one decimal place)."""
    if isinstance(expect, str) or isinstance(actual, str):
        return str(actual) == str(expect)
    if fmt == "percent":
        return round(actual * 100, 1) == round(float(expect), 1)
    return abs(actual - expect) < 1e-9


# ------------------------------------------------------------- build


def resolve_links(spec, draft, registry_path=bitly.REGISTRY, mkdocs_path=bitly.MKDOCS):
    """Return [(label, url)] for the front page. Keys are computed exactly as /sk_links makes them."""
    registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    site_url = bitly.site_url_from(mkdocs_path)
    links = []
    for item in spec.get("links") or []:
        planned = bitly.plan_links(spec["slug"], item["dest"], item["channel"], item.get("placement"),
                                   registry=registry, site_url=site_url)
        key, plan = planned[0]
        entry = (registry.get("links") or {}).get(key)
        if entry and entry.get("url") != plan["url"]:
            raise SpecError(f"Registry link {key!r} points at {entry.get('url')}, expected {plan['url']}.")
        if entry and entry.get("status") == "created" and entry.get("short_url"):
            url = entry["short_url"]
        elif draft:
            url = plan["url"]
        else:
            raise SpecError(f"Link {key!r} is not created in Bitly yet; run /sk_links or build with --draft.")
        label = registry.get("destinations", {}).get(item["dest"], {}).get("label") or plan["title"]
        links.append((label, url))
    return links


def build(spec_path, draft=False, out=None, corpus=CORPUS, registry_path=bitly.REGISTRY, mkdocs_path=bitly.MKDOCS):
    spec = yaml.safe_load(Path(spec_path).read_text(encoding="utf-8"))
    slug = spec.get("slug", "")
    if not bitly.BACK_HALF.fullmatch(slug or ""):
        raise SpecError("spec.slug must be a lowercase kebab-case slug.")
    rows, meta = load_rows(spec["data"], corpus)
    links = resolve_links(spec, draft, registry_path, mkdocs_path)
    if out is None:
        out = (KITS / slug / f"{slug}-draft.xlsx") if draft else (DOWNLOADS / f"{slug}.xlsx")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)

    wb = xlsxwriter.Workbook(str(out))
    wb.set_properties({"title": spec["title"], "author": "Analytics by Mark", "company": "Analytics by Mark",
                       "comments": f"Data: {CREDIT} ({CREDIT_URL}). Snapshot NET before {meta['cutoff']}."})
    f = {
        "title": wb.add_format({"bold": True, "font_size": 20, "font_color": INK}),
        "sub": wb.add_format({"font_size": 12, "font_color": MID, "text_wrap": True, "valign": "top"}),
        "h": wb.add_format({"bold": True, "font_size": 13, "font_color": INK}),
        "body": wb.add_format({"font_size": 11, "font_color": INK, "text_wrap": True, "valign": "top"}),
        "small": wb.add_format({"font_size": 9, "font_color": MID, "text_wrap": True, "valign": "top"}),
        "link": wb.add_format({"font_color": ACCENT, "underline": 1, "bold": True}),
        "button": wb.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": ACCENT, "align": "center",
                                 "valign": "vcenter", "underline": 0}),
        "th": wb.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": DEEP, "border": 1,
                             "border_color": SOFT, "text_wrap": True, "valign": "vcenter"}),
        "td": wb.add_format({"border": 1, "border_color": SOFT}),
        "rowh": wb.add_format({"bold": True, "border": 1, "border_color": SOFT, "bg_color": PALE}),
        "int": wb.add_format({"border": 1, "border_color": SOFT, "num_format": "#,##0"}),
        "percent": wb.add_format({"border": 1, "border_color": SOFT, "num_format": "0.0%"}),
        "band": wb.add_format({"bg_color": INK}),
    }

    # Front page.
    front = wb.add_worksheet("Start here")
    front.hide_gridlines(2)
    front.set_column("A:A", 3)
    front.set_column("B:B", 20)
    front.set_column("C:C", 70)
    for r in range(0, 2):
        front.set_row(r, 8, f["band"])
    logo = Image.open(LOGO)
    logo.thumbnail((110, 110))
    buffer = BytesIO()
    logo.save(buffer, format="PNG", optimize=True)
    front.insert_image("B4", "logo.png", {"image_data": buffer, "object_position": 3,
                                          "description": "Analytics by Mark logo"})
    front.set_row(3, 30)
    front.write("C4", spec["title"], f["title"])
    front.set_row(4, 36)
    front.write("C5", spec.get("subtitle", ""), f["sub"])
    row = 8
    if draft:
        front.write(row, 2, "DRAFT: links are long URLs and this file is not for publishing.", f["h"])
        row += 2
    for label, url in links:
        front.set_row(row, 24)
        front.write_url(row, 2, url, f["button"], string=label, tip=url)
        row += 2
    if spec.get("article_url"):
        front.write_url(row, 2, spec["article_url"], f["link"], string="Read the article")
        row += 2
    front.write(row, 1, "Inside", f["h"])
    row += 1
    exhibits = spec.get("exhibits") or []
    for ex in exhibits:
        front.write_url(row, 1, f"internal:'{ex['sheet']}'!A1", f["link"], string=ex["sheet"])
        front.write(row, 2, ex["title"], f["body"])
        row += 1
    front.write_url(row, 1, "internal:'Data'!A1", f["link"], string="Data")
    front.write(row, 2, f"The {meta['n']:,} launches behind every exhibit, with formula columns.", f["body"])
    row += 2
    front.write(row, 1, "How it works", f["h"])
    front.write(row + 1, 2, spec.get("how_it_works", "Every number on the exhibit sheets is a formula over the Data "
                "sheet. Change a filter or a value and watch the exhibits update."), f["body"])
    front.set_row(row + 1, 45)
    row += 3
    front.write(row, 1, "Source", f["h"])
    front.write_url(row + 1, 2, CREDIT_URL, f["link"], string=CREDIT)
    front.write_url(row + 2, 2, TERMS_URL, f["link"], string="The Space Devs terms of use")
    front.write(row + 3, 2, (f"Snapshot of the {meta['n']:,} newest launches with NET before {meta['cutoff']} "
                             f"(NET {meta['net_min']} to {meta['net_max']}), trimmed to the fields this lesson needs. "
                             "NET means no earlier than, not actual liftoff. Live data changes, so numbers will drift. "
                             "No accuracy guarantee. Analytics by Mark is not affiliated with or endorsed by "
                             "The Space Devs."), f["small"])
    front.set_row(row + 3, 60)
    front.activate()

    # Exhibits (written before Data so the tab order reads front to back).
    sheets = {ex["sheet"]: wb.add_worksheet(ex["sheet"]) for ex in exhibits}
    data_ws = wb.add_worksheet("Data")
    table = spec["data"].get("table", "Launches")
    calc = Calc(rows, table)
    mismatches = []
    for ex in exhibits:
        ws = sheets[ex["sheet"]]
        ws.hide_gridlines(2)
        ws.set_column("A:A", 34)
        ws.set_column("B:F", 15)
        ws.write("A1", ex["title"], f["title"])
        ws.write("A2", ex.get("note", ""), f["sub"])
        ws.set_row(1, 34)
        ws.write_url("A3", "internal:'Start here'!A1", f["link"], string="← Start here")
        header, top = ex["table"]["header"], 4
        for c, text in enumerate(header):
            ws.write(top, c, text, f["th"])
        ws.set_row(top, 30)
        for r, cells in enumerate(ex["table"]["rows"], start=top + 1):
            for c, cell in enumerate(cells):
                if c == 0:
                    ws.write(r, c, cell if not isinstance(cell, dict) else cell.get("value"), f["rowh"])
                    continue
                formula, value = calc.cell(cell)
                fmt = cell.get("format", "int") if isinstance(cell, dict) else "int"
                style = f["percent"] if fmt == "percent" else f["int"]
                if formula:
                    ws.write_formula(r, c, formula, style, value)
                else:
                    ws.write(r, c, value, style)
                if isinstance(cell, dict) and cell.get("name"):
                    name = cell["name"]
                    if not NAME.fullmatch(name) or name in calc.names:
                        raise SpecError(f"Cell name {name!r} must be new and snake_case.")
                    if CELLISH.fullmatch(name):
                        raise SpecError(f"Cell name {name!r} looks like a cell reference; Excel will reject it.")
                    calc.names[name] = value
                    col = xlsxwriter.utility.xl_col_to_name(c)
                    wb.define_name(name, f"='{ex['sheet']}'!${col}${r + 1}")
                if isinstance(cell, dict) and "expect" in cell and not close(value, cell["expect"], fmt):
                    mismatches.append(f"{ex['id']} {header[c]!r} row {r - top}: built {value!r}, article says {cell['expect']!r}")
        last = top + len(ex["table"]["rows"])
        if ex.get("source_note"):
            ws.write(last + 2, 0, ex["source_note"], f["small"])
        chart_spec = ex.get("chart")
        if chart_spec:
            chart = wb.add_chart({"type": chart_spec.get("type", "bar")})
            first = chart_spec.get("rows", [1, len(ex["table"]["rows"])])
            r0, r1 = top + first[0], top + first[1]
            for i, col in enumerate(chart_spec["values"]):
                colours = chart_spec.get("colors")
                points = [{"fill": {"color": colours[k]}} for k in range(r1 - r0 + 1)] if colours else None
                chart.add_series({
                    "name": [ex["sheet"], top, col],
                    "categories": [ex["sheet"], r0, 0, r1, 0],
                    "values": [ex["sheet"], r0, col, r1, col],
                    "fill": {"color": SERIES[i % len(SERIES)]},
                    "points": points,
                    "data_labels": {"value": True, "num_format": "0.0%" if chart_spec.get("percent") else "#,##0",
                                    "font": {"color": INK, "size": 11}},
                    "gap": 60,
                })
            chart.set_title({"name": chart_spec["title"], "name_font": {"size": 13, "color": INK, "bold": True}})
            chart.set_legend({"none": len(chart_spec["values"]) == 1})
            axis = {"num_format": "0%" if chart_spec.get("percent") else "#,##0", "min": 0,
                    "major_gridlines": {"visible": False}, "line": {"none": True}, "num_font": {"color": MID}}
            chart.set_x_axis(axis if chart_spec.get("type", "bar") == "bar" else {"num_font": {"color": INK}})
            chart.set_y_axis({"reverse": True, "num_font": {"color": INK}} if chart_spec.get("type", "bar") == "bar" else axis)
            chart.set_chartarea({"border": {"none": True}})
            chart.set_size({"width": 760, "height": 340})
            ws.insert_chart(last + 4, 0, chart, {"x_offset": 4, "y_offset": 4})

    if mismatches:
        wb.close()
        out.unlink(missing_ok=True)
        raise SpecError("Workbook does not match the article:\n  " + "\n  ".join(mismatches))

    # Data sheet as an Excel table; derived columns are live formulas.
    names = list(rows[0])
    derived = {d["name"]: d for d in spec["data"].get("derived") or []}
    columns = []
    for name in names:
        col = {"header": name}
        columns.append(col)
    data_ws.add_table(0, 0, len(rows), len(names) - 1, {
        "name": table, "columns": columns, "style": "Table Style Light 15",
        "data": [[row[n] if n not in derived else "" for n in names] for row in rows],
    })
    for r, row in enumerate(rows, start=1):
        for c, n in enumerate(names):
            if n in derived:
                data_ws.write_formula(r, c, derive_formula(derived[n], table), None, row[n])
    data_ws.freeze_panes(1, 0)
    for c, n in enumerate(names):
        width = min(max(len(n), *(len(str(row[n] or "")) for row in rows[:200])) + 2, 48)
        data_ws.set_column(c, c, width)
    wb.close()
    return out, meta


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--draft", action="store_true", help="kit-folder output; long URLs allowed")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        out, meta = build(args.spec, draft=args.draft, out=args.out)
    except (SpecError, KeyError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    size = out.stat().st_size
    print(f"Built {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out} ({size / 1024:.0f} KB, "
          f"{meta['n']:,} rows, NET before {meta['cutoff']}) at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
