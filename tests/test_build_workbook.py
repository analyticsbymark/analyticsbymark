"""Offline tests for scripts/build_workbook.py (branded Excel downloads)."""
import json
import sys
import zipfile
from importlib import import_module
from pathlib import Path

import openpyxl
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    wbmod = import_module("scripts.build_workbook")
finally:
    sys.path.pop(0)

ROWS = [
    {"id": "a", "name": "A", "net": "2026-01-04T00:00:00Z", "status": {"abbrev": "Success"}, "launch_designator": "2026-001",
     "pad": {"name": "P1"}, "image": {"url": "x"}},
    {"id": "b", "name": "B", "net": "2026-01-03T00:00:00Z", "status": {"abbrev": "Failure"}, "launch_designator": None,
     "pad": {"name": "P1"}, "image": {"url": "x"}},
    {"id": "c", "name": "C", "net": "2026-01-02T00:00:00Z", "status": {"abbrev": "Success"}, "launch_designator": None,
     "pad": {"name": "P2"}, "image": {"url": "x"}},
    {"id": "d", "name": "D", "net": "2026-01-01T00:00:00Z", "status": {"abbrev": "Failure"}, "launch_designator": "2026-000",
     "pad": {"name": "P2"}, "image": {"url": "x"}},
]
REGISTRY = """domain: example.test
links:
  demo-xlsx-newsletter:
    url: https://example.test/newsletter/?utm_source=excel&utm_medium=download&utm_campaign=demo&utm_content=xlsx
    back_half: demo-xlsx-newsletter
    short_url: https://example.test/demo-xlsx-newsletter
    status: created
    title: "Newsletter - demo (excel)"
    tags: ["demo", "excel", "newsletter"]
channels:
  xlsx: {source: excel, medium: download}
destinations:
  newsletter: {path: /newsletter/, title: Newsletter, label: Join The Agentic Layer}
  linkedin: {url: "https://www.linkedin.com/in/someone/", title: LinkedIn, label: Follow on LinkedIn}
"""


def spec(**overrides):
    base = {
        "slug": "demo", "title": "Demo workbook", "subtitle": "Sub",
        "links": [{"dest": "newsletter", "channel": "xlsx"}],
        "data": {"source": "ll2-prod", "newest": 4, "table": "Launches",
                 "columns": {"id": "id", "net": "net", "status": "status.abbrev", "designator": "launch_designator"},
                 "derived": [{"name": "state", "if_blank": "designator", "then": "Missing", "else": "Present"}]},
        "exhibits": [{
            "id": "E1", "sheet": "1 Counts", "title": "Counts", "note": "n",
            "table": {"header": ["Outcome", "Present", "Missing", "Rate missing"], "rows": [
                ["All", {"count": {}, "name": "all_rows", "expect": 4}, {"value": 7}, {"ref": "all_rows"}],
                ["Failure", {"count": {"status": "Failure", "state": "Present"}, "name": "f_p", "expect": 1},
                 {"count": {"status": "Failure", "state": "Missing"}, "name": "f_m", "expect": 1},
                 {"ratio": ["f_m", "all_rows"], "format": "percent", "expect": 25.0}],
            ]},
            "chart": {"type": "bar", "title": "Chart", "values": [1], "colors": ["#2E6650", "#9AA5B1"]},
        }],
    }
    base.update(overrides)
    return base


@pytest.fixture
def env(tmp_path):
    corpus = tmp_path / "corpus"
    (corpus / "launches").mkdir(parents=True)
    (corpus / "manifest.json").write_text(json.dumps({"launch_net_before": "2026-02-01T00:00:00Z"}))
    (corpus / "launches/00000000.json").write_text(json.dumps({"results": ROWS}))
    registry = tmp_path / "links.yml"
    registry.write_text(REGISTRY)
    mkdocs = tmp_path / "mkdocs.yml"
    mkdocs.write_text("site_url: https://example.test\n")

    def run(data=None, draft=False, out=None):
        path = tmp_path / "spec.yml"
        path.write_text(yaml.safe_dump(data or spec(), sort_keys=False))
        out = out or tmp_path / "out.xlsx"
        return wbmod.build(path, draft=draft, out=out, corpus=corpus, registry_path=registry, mkdocs_path=mkdocs)
    return run


def test_builds_branded_workbook_with_live_formulas(env):
    out, meta = env()
    assert meta == {"cutoff": "2026-02-01T00:00:00Z", "n": 4, "net_min": "2026-01-01", "net_max": "2026-01-04"}
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Start here", "1 Counts", "Data"]
    front = [c for row in wb["Start here"].iter_rows() for c in row if c.value]
    texts = " ".join(str(c.value) for c in front)
    assert "Demo workbook" in texts and "Launch Library 2 by The Space Devs" in texts and "not affiliated" in texts
    links = {str(c.value): c.hyperlink.target for c in front if c.hyperlink and c.hyperlink.target}
    assert links["Join The Agentic Layer"] == "https://example.test/demo-xlsx-newsletter"
    assert links["The Space Devs terms of use"].startswith("https://github.com/TheSpaceDevs/")
    sheet = wb["1 Counts"]
    assert sheet["A5"].value == "Outcome"
    assert sheet["B6"].value == "=ROWS(Launches[id])"
    assert sheet["B7"].value == '=COUNTIFS(Launches[status],"Failure",Launches[state],"Present")'
    assert sheet["D7"].value == "=IF(all_rows=0,0,f_m/all_rows)"
    cached = openpyxl.load_workbook(out, data_only=True)["1 Counts"]
    assert [cached["B6"].value, cached["B7"].value, cached["C7"].value, cached["D7"].value] == [4, 1, 1, 0.25]
    data = wb["Data"]
    assert [c.value for c in data[1]] == ["id", "net", "status", "designator", "state"]
    assert data["E3"].value == '=IF(LEN(Launches[[#This Row],[designator]])=0,"Missing","Present")'
    names = zipfile.ZipFile(out).namelist()
    assert "xl/charts/chart1.xml" in names and any(n.startswith("xl/media/") for n in names)
    assert out.stat().st_size < 500_000


def test_mismatch_with_article_stops_build_and_leaves_no_file(env, tmp_path):
    data = spec()
    data["exhibits"][0]["table"]["rows"][1][1]["expect"] = 2
    with pytest.raises(wbmod.SpecError, match="E1 'Present' row 2: built 1, article says 2"):
        env(data)
    assert not (tmp_path / "out.xlsx").exists()


@pytest.mark.parametrize("columns,message", [
    ({"id": "id", "pic": "image.url"}, "free text, media or a link"),
    ({"id": "id", "pad": "pad"}, "not a single value"),
    ({"id": "id", "missing": "nope"}, "missing from a launch row"),
    ({f"c{i}": "id" for i in range(13)}, "1-12 fields"),
])
def test_snapshot_rules(env, columns, message):
    data = spec()
    data["data"]["columns"] = columns
    data["data"]["derived"] = []
    data["exhibits"] = []
    with pytest.raises(wbmod.SpecError, match=message):
        env(data)


def test_row_cap(env):
    data = spec()
    data["data"]["newest"] = 1001
    with pytest.raises(wbmod.SpecError, match="1-1000 rows"):
        env(data)


def test_final_build_needs_created_links_but_draft_uses_long_url(env):
    data = spec(links=[{"dest": "linkedin", "channel": "xlsx"}])
    with pytest.raises(wbmod.SpecError, match="demo-xlsx-linkedin' is not created"):
        env(data)
    out, _ = env(data, draft=True)
    front = openpyxl.load_workbook(out)["Start here"]
    cells = [c for row in front.iter_rows() for c in row if c.value]
    assert any("DRAFT" in str(c.value) for c in cells)
    assert any(c.hyperlink and c.hyperlink.target == "https://www.linkedin.com/in/someone/" for c in cells)


def test_unknown_name_and_bad_cell_are_errors(env):
    data = spec()
    data["exhibits"][0]["table"]["rows"][1][3] = {"ratio": ["f_m", "later"], "format": "percent"}
    with pytest.raises(wbmod.SpecError, match="'later' is used before it is defined"):
        env(data)
    data["exhibits"][0]["table"]["rows"][1][3] = {"median": ["f_m"]}
    with pytest.raises(wbmod.SpecError, match="Unknown cell"):
        env(data)
    data = spec()
    data["exhibits"][0]["table"]["rows"][0][1]["name"] = "ab12"
    with pytest.raises(wbmod.SpecError, match="looks like a cell reference"):
        env(data)


def test_committed_specs_parse_and_downloads_carry_credit():
    for path in (ROOT / "docs/downloads").glob("*.yml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if "card" in data:  # practice-card workbook (built by the private card builder); no course fields in public
            assert data["slug"] == path.stem and data["card"] in {"P1", "P2", "P3", "P4", "P5"}
            assert "module" not in data and "angle" not in data and data.get("expect")
            continue
        assert data["slug"] == path.stem and data["data"]["source"] == "ll2-prod"
        assert len(data["data"]["columns"]) <= wbmod.MAX_COLUMNS
        assert not any(wbmod.DENIED.search(field) for field in data["data"]["columns"].values())
    for xlsx in (ROOT / "website/docs/assets/downloads").glob("*.xlsx"):
        assert (ROOT / "docs/downloads" / f"{xlsx.stem}.yml").exists(), f"{xlsx.name} has no spec"
        front = openpyxl.load_workbook(xlsx)["Start here"]
        text = " ".join(str(c.value) for row in front.iter_rows() for c in row if c.value)
        assert "Launch Library 2 by The Space Devs" in text and "DRAFT" not in text
