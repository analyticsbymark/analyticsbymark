"""Offline tests for scripts/ll2_profile.py practice-card candidates (synthetic cache, no network)."""
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
prof = importlib.import_module("ll2_profile")
corpus = importlib.import_module("ll2_corpus")


def launch(i, status, designator, agencies, pad):
    """One synthetic launch: pad totals repeat per pad; net is an ISO string."""
    return {
        "id": f"id-{i}", "name": f"Launch {i}", "net": f"2026-{1 + i % 12:02d}-01T12:00:00Z",
        "status": {"abbrev": status}, "launch_designator": designator,
        "mission": {"agencies": [{"name": a} for a in agencies]},
        "pad": {"id": pad, "name": f"Pad {pad}", "total_launch_count": 100 * pad},
    }


def make_cache(root):
    rows = []
    for i in range(60):
        failed = i % 6 == 0                      # 10 failures, all without a designator
        rows.append(launch(i, "Failure" if failed else "Success", None if failed else f"2026-{i:03d}",
                           [] if i % 5 == 0 else ["A", "B"] if i % 7 == 0 else ["A"], 1 + i % 6))
    launches = root / "prod" / "launches"
    launches.mkdir(parents=True)
    (launches / "00000000.json").write_text(json.dumps({"count": 60, "next": None, "results": rows}))
    (root / "prod" / "manifest.json").write_text(json.dumps({"source_host": "ll.thespacedevs.com", "tables": {}}))
    (root / "dev").mkdir()
    return rows


def section(text, title):
    return text.split(title, 1)[1].split("###", 1)[0]


def test_candidates_find_each_card_shape(tmp_path):
    make_cache(tmp_path)
    prof.profile(tmp_path)
    text = (tmp_path / "data_map.md").read_text()
    assert "## Practice-card candidates (prod launches)" in text
    keys = section(text, "### P1 joins: keys")
    assert "| `launch_designator` | 10/60 (17%) | 10/10 (100%) | 0/50 (0%) |" in keys
    lists = section(text, "### P1 joins: lists")
    assert "`mission.agencies`" in lists
    totals = section(text, "### P5 aggregations")
    assert "`pad.total_launch_count` | 6 |" in totals
    assert "| `net` | 60 | `2026-01-01T12:00:00Z` |" in section(text, "### P4 types")
    assert "Outcome rate: slice 10/60 (17%) not successful vs full 10/60 (17%)." in text


def test_pad_totals_sum_and_once(tmp_path):
    rows = make_cache(tmp_path)
    lines = "\n".join(prof.candidates(tmp_path))
    total = sum(r["pad"]["total_launch_count"] for r in rows)
    once = sum(100 * p for p in range(1, 7))
    assert f"| {total:,} | {once:,} |" in lines


def test_no_launch_pages_is_reported(tmp_path):
    (tmp_path / "prod").mkdir()
    assert prof.candidates(tmp_path)[-1] == "No prod launch pages cached."


def test_downloader_refreshes_map_without_failing(tmp_path, monkeypatch, capsys):
    make_cache(tmp_path)
    monkeypatch.setattr(corpus, "ROOT", tmp_path)
    corpus.refresh_map()
    assert (tmp_path / "data_map.md").exists()
    monkeypatch.setattr(corpus, "ROOT", tmp_path / "missing" / "deeper")
    corpus.refresh_map()  # a profile error is logged, never raised
    assert "Data map" in capsys.readouterr().out
