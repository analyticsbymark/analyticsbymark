#!/usr/bin/env python3
"""Cache LL2 2.3.0 locally. Run from any directory; rerun to resume."""
import argparse
import fcntl
import json
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1] / "website/samples/ll2-local/corpus"
HOSTS = {"dev": "lldev.thespacedevs.com", "prod": "ll.thespacedevs.com"}
PROD_PAGES = 10
TABLES = (
    "launches", "launcher_configurations", "launcher_configuration_families",
    "pads", "locations", "agencies", "astronauts", "events", "space_stations",
    "spacecraft", "spacecraft_configurations", "launchers",
)
INTERVAL = 305  # At most 12 requests per rolling hour from this job.
CAP = 500_000_000
RESERVE = 1_000_000  # Room for manifest, profile and log growth.
MAX_PAGE = 25_000_000
UA = "AnalyticsByMark-LL2-local/1.0"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def log(message):
    print(f"{utc()} {message}", flush=True)


def atomic(path, data):
    temp = path.with_suffix(".tmp")
    try:
        with temp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def page_url(host, table, cutoff):
    query = {"limit": 100, "mode": "normal"}
    if table == "launches":
        query["ordering"] = "-net,id"
        if cutoff:
            query["net__lt"] = cutoff
    else:
        query["ordering"] = "id"
    return f"https://{host}/2.3.0/{table}/?" + urlencode(query)


def offset_for(url, table, host):
    p = urlsplit(url)
    if (p.scheme, p.netloc, p.path) != ("https", host, f"/2.3.0/{table}/"):
        raise ValueError(f"unexpected pagination URL for {table}")
    offset = int(parse_qs(p.query).get("offset", ["0"])[0])
    if offset < 0:
        raise ValueError("negative page offset")
    return offset


def check_page(data, table, offset, host):
    page = json.loads(data)
    rows = page["results"]
    if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
            or not isinstance(page["count"], int) or page["count"] < 0):
        raise ValueError("unexpected pagination payload")
    if page["next"] is not None and offset_for(page["next"], table, host) <= offset:
        raise ValueError("pagination did not advance")
    return page


def wait_seconds(value):
    if value:
        try:
            return max(0, int(value))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(value).timestamp() - time.time())
            except (ValueError, OverflowError, TypeError):
                pass
    return 0


def run(kind, root):
    host = HOSTS[kind]
    prod = kind == "prod"
    interval = INTERVAL if prod else 2
    tables_to_fetch = ("launches",) if prod else TABLES
    # Split the existing combined disk budget between the independent jobs.
    cap = 150_000_000 if prod else CAP - 150_000_000
    manifest = root / "manifest.json"
    if manifest.exists():
        state = json.loads(manifest.read_text())
        if state["source_host"] != host or state["api_version"] != "2.3.0":
            raise ValueError("manifest belongs to a different source")
    else:
        now = utc()
        cutoff = now if prod else None
        state = dict(source_host=host, api_version="2.3.0", started_at=now,
                     launch_net_before=cutoff, next_request_at=0, turn=0, tables={})
        for table in tables_to_fetch:
            state["tables"][table] = dict(
                cursor=page_url(host, table, cutoff), pages=0, rows=0, api_count=None,
                status="pending", failures=0, first_fetched_at=None, last_fetched_at=None)
    if prod:
        state["tables"] = {"launches": state["tables"]["launches"]}
        state.pop("launch_page_limit", None)
        state["reader_slice_page_limit"] = PROD_PAGES
    state["launch_ordering"] = "-net,id"
    state["launch_mode"] = "normal"

    def save():
        state["updated_at"] = utc()
        atomic(manifest, (json.dumps(state, indent=2) + "\n").encode())

    opener = build_opener(NoRedirect())
    log(f"Starting/resuming from {host}; launch NET cutoff: {state['launch_net_before'] or 'none'}")
    tables = state["tables"]
    launches = tables["launches"]
    if prod and launches["status"] == "slice_complete":
        last = sorted((root / "launches").glob("[0-9]*.json"))[-1]
        page = check_page(last.read_bytes(), "launches", int(last.stem), host)
        launches.update(cursor=page["next"], status="partial" if page["next"] else "complete")
    save()
    while True:
        # Seed launches early; then rotate through any remaining dev tables.
        if launches["cursor"] and launches["pages"] < PROD_PAGES and not launches["failures"]:
            idx = 0
        else:
            n = len(tables_to_fetch)
            order = [(state["turn"] + i) % n for i in range(n)]
            idx = next((i for i in order if tables[tables_to_fetch[i]]["cursor"]), None)
        if idx is None:
            log("No remaining cursors; see manifest for table status.")
            return
        table = tables_to_fetch[idx]
        entry = tables[table]
        url = entry["cursor"]
        offset = offset_for(url, table, host)
        directory = root / table
        directory.mkdir(exist_ok=True)
        path = directory / f"{offset:08d}.json"
        if path.exists():  # Recovery if the process stopped between page and manifest writes.
            page = check_page(path.read_bytes(), table, offset, host)
        else:
            used = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
            budget = cap - RESERVE - used
            if budget <= 0:
                log("Storage cap reached; cursor left intact.")
                return
            time.sleep(max(0, state["next_request_at"] - time.time()))
            state["next_request_at"] = time.time() + interval
            save()  # Preserve throttling even across a restart.
            try:
                request = Request(url, headers={"Accept": "application/json", "User-Agent": UA})
                with opener.open(request, timeout=90) as response:
                    raw = response.read(min(MAX_PAGE, budget) + 1)
                if len(raw) > budget:
                    log("Next page would exceed the storage cap; cursor left intact.")
                    return
                if len(raw) > MAX_PAGE:
                    raise ValueError("page exceeds the 25 MB safety limit")
                page = check_page(raw, table, offset, host)
            except HTTPError as exc:
                code = exc.code
                retry_after = wait_seconds(exc.headers.get("Retry-After"))
                exc.close()
                if code == 404 and offset == 0:
                    entry.update(status="unavailable", cursor=None, error=f"HTTP {code}")
                    state["turn"] = (idx + 1) % len(tables_to_fetch)
                    save()
                    log(f"{table}: HTTP {code}; endpoint unavailable.")
                    continue
                if code not in (408, 429) and not 500 <= code < 600:
                    entry.update(status="blocked", error=f"HTTP {code}")
                    save()
                    log(f"{table}: HTTP {code}; stopped with cursor intact.")
                    return
                entry["failures"] += 1
                delay = max(retry_after, (900 if prod else 60) if code == 429 else 15,
                            min(3600, max(15, interval) * 2 ** min(entry["failures"] - 1, 4)))
                state["next_request_at"] = max(state["next_request_at"], time.time() + delay)
                entry.update(status="retrying", error=f"HTTP {code}")
                save()
                log(f"{table} offset={offset}: HTTP {code}; backing off {delay:.0f}s.")
                continue
            except (URLError, OSError, ValueError, KeyError, TypeError) as exc:
                entry["failures"] += 1
                delay = min(3600, max(15, interval) * 2 ** min(entry["failures"] - 1, 4))
                state["next_request_at"] = time.time() + delay
                entry.update(status="retrying", error=str(exc))
                save()
                log(f"{table} offset={offset}: {exc}; backing off {delay}s.")
                continue
            atomic(path, raw)

        fetched = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        entry["first_fetched_at"] = entry["first_fetched_at"] or fetched
        entry["last_fetched_at"] = fetched
        entry["pages"] += 1
        entry["rows"] += len(page["results"])
        entry["api_count"] = page["count"]
        entry.update(cursor=page["next"], status="partial" if page["next"] else "complete",
                     failures=0)
        if not prod and table == "launches":
            record_dev_comparison(state, page, offset)
        entry.pop("error", None)
        state["turn"] = (idx + 1) % len(tables_to_fetch)
        save()
        log(f"{table} offset={offset}: +{len(page['results'])} rows "
            f"({entry['rows']}/{entry['api_count']}; {entry['pages']} pages)")


def record_dev_comparison(state, page, offset):
    info = state.setdefault("dev_comparison", {})
    rows = page["results"]
    if offset == 0 and rows:
        now = utc()
        maximum = rows[0].get("net")
        info.update(checked_at=now, max_net=maximum,
                    max_net_age_seconds=net_age(now, maximum))
        try:
            prod_root = ROOT / "prod"
            baseline = json.loads((prod_root / "launches/00000000.json").read_bytes())["results"][0]
            cutoff = json.loads((prod_root / "manifest.json").read_bytes())["launch_net_before"]
        except (OSError, ValueError, KeyError, IndexError):
            info["key_check"] = "production baseline unavailable"
        else:
            info.update(key_check="first normal-mode row from each host",
                        only_dev=sorted(rows[0].keys() - baseline.keys()),
                        only_prod=sorted(baseline.keys() - rows[0].keys()),
                        prod_max_past_net=baseline.get("net"), past_cutoff=cutoff)
    cutoff = info.get("past_cutoff") or info.get("checked_at")
    if cutoff and "max_past_net" not in info:
        past = next((r["net"] for r in rows if r.get("net") and net_age(cutoff, r["net"]) > 0), None)
        if past:
            info.update(max_past_net=past, past_net_age_seconds=net_age(cutoff, past))
            if info.get("prod_max_past_net"):
                info["past_net_lag_vs_prod_seconds"] = net_age(info["prod_max_past_net"], past)


def net_age(reference, net):
    if not net:
        return None
    return (datetime.fromisoformat(reference.replace("Z", "+00:00"))
            - datetime.fromisoformat(net.replace("Z", "+00:00"))).total_seconds()


def migrate_production(root):
    # Run under the new host lock, and ensure the old job released its lock.
    with (ROOT / ".download.lock").open("a") as old_lock:
        fcntl.flock(old_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("launches", "manifest.json"):
            old, new = ROOT / name, root / name
            if old.exists():
                if new.exists():
                    raise FileExistsError(f"resolve duplicate production cache: {new}")
                old.rename(new)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=HOSTS, default="dev")
    args = parser.parse_args()
    root = ROOT / args.host
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".download.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("A downloader already holds the lock.")
            return
        if args.host == "prod":
            migrate_production(root)
        run(args.host, root)
    refresh_map()


def refresh_map():
    """Rewrite data_map.md so the profile (and its practice-card candidates) matches the cache."""
    try:
        from ll2_profile import profile  # local import: ll2_profile imports this module

        profile(ROOT)
        log(f"Data map refreshed: {ROOT / 'data_map.md'}")
    except Exception as exc:  # never lose a download over a profile error
        log(f"Data map not refreshed ({exc}); run scripts/ll2_profile.py.")


if __name__ == "__main__":
    main()
