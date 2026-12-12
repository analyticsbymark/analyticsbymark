"""Preview or check the site with the local-only sample blog posts.

    uv run python scripts/preview_samples.py serve    # live preview with samples
    uv run python scripts/preview_samples.py serve --drafts   # ...and Obsidian drafts
    uv run python scripts/preview_samples.py check    # full pre-PR check
    uv run python scripts/preview_samples.py check --skip-tests

Samples live in the gitignored ``website/samples/`` and are only added to a build when
``ABM_SAMPLES=1`` (see ``hooks/samples.py``).
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "website" / "samples"
DRAFTS = Path(os.environ.get("ABM_DRAFTS_DIR") or ROOT / "website" / "drafts")
CONFIG = ROOT / "website" / "mkdocs.yml"
results = []


def run(cmd, env_extra=None, capture=True, timeout=None):
    env = {k: v for k, v in os.environ.items() if k not in {"ABM_SAMPLES", "ABM_DRAFTS"}}
    env.update(env_extra or {})
    try:
        return subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=capture, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s")


def report(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def tail(proc):
    return (proc.stdout + proc.stderr).strip().splitlines()[-1:] or [""]


def build(site, samples):
    env = {"ABM_SAMPLES": "1"} if samples else {}
    proc = run(["uv", "run", "mkdocs", "build", "--strict", "-f", str(CONFIG), "-d", str(site)], env, timeout=120)
    return proc


def post_count(site):
    return len(json.loads((site / "blog" / "index.json").read_text()))


def local_posts_in(site, drafts_dir=None):
    """Slugs of sample (dummy) or local draft posts present in a build.

    A draft counts as leaked only if a page was built from the draft's own source: the
    build exports each post's raw Markdown, and that must not be byte-identical to a draft.
    A published post that shares a draft's slug (an update in progress) is not a leak.
    """
    posts = Path(drafts_dir or DRAFTS) / "posts"
    drafts = {p.read_bytes() for p in posts.glob("*.md")} if posts.is_dir() else set()
    leaked = []
    for post in json.loads((site / "blog" / "index.json").read_text()):
        raw = site / urlsplit(post["url"]).path.strip("/") / "index.md"
        if post.get("dummy") or (raw.is_file() and raw.read_bytes() in drafts):
            leaked.append(post["slug"])
    return leaked


def check(skip_tests):
    n_samples = len(list((SAMPLES / "posts").glob("*.md"))) if SAMPLES.is_dir() else 0
    report("samples folder has posts", n_samples > 0, f"{n_samples} posts in website/samples/posts")
    with tempfile.TemporaryDirectory() as tmp:
        off, on = Path(tmp) / "off", Path(tmp) / "on"

        proc = build(off, samples=False)
        report("strict build, samples OFF", proc.returncode == 0, "" if proc.returncode == 0 else tail(proc)[0])
        if proc.returncode == 0:
            leaked = local_posts_in(off)
            report("no sample or draft posts in the normal build", not leaked,
                   ", ".join(leaked) or f"{post_count(off)} real posts")

        proc = build(on, samples=True)
        report("strict build, samples ON", proc.returncode == 0, "" if proc.returncode == 0 else tail(proc)[0])
        if proc.returncode == 0:
            real = post_count(off) if (off / "blog" / "index.json").is_file() else 0
            report("all samples appear in blog/index.json", post_count(on) >= real + n_samples,
                   f"{post_count(on)} posts, expected at least {real} real + {n_samples} samples")
            v = run([sys.executable, "scripts/verify_blog_build.py", str(on)])
            report("JSON-LD, metadata, markdown, cards verify", v.returncode == 0, tail(v)[0])

    if not skip_tests:
        for label, env in (("samples OFF", {}), ("samples ON", {"ABM_SAMPLES": "1"})):
            t = run(["uv", "run", "pytest", "-q"], env)
            report(f"tests, {label}", t.returncode == 0, tail(t)[0])

    g = run([sys.executable, "scripts/check_no_dummy_posts.py"])
    report("production guard passes with samples OFF", g.returncode == 0, tail(g)[0])
    g = run([sys.executable, "scripts/check_no_dummy_posts.py"], {"ABM_SAMPLES": "1"})
    report("production guard blocks samples ON", g.returncode == 1)
    g = run([sys.executable, "scripts/check_no_dummy_posts.py"], {"ABM_DRAFTS": "1"})
    report("production guard blocks drafts ON", g.returncode == 1)

    git = run(["git", "status", "--porcelain", "--", "website/samples", "website/drafts"])
    tracked = run(["git", "ls-files", "website/samples", "website/drafts", "website/docs/blog/posts"])
    leaked = [p for p in tracked.stdout.splitlines()
              if "dummy-" in p or p.startswith(("website/samples", "website/drafts"))]
    report("samples and drafts not tracked by git", not git.stdout.strip() and not leaked,
           ", ".join(leaked) or git.stdout.strip())

    ok = all(results)
    print("\nREADY: safe to open a PR." if ok else "\nNOT READY: fix the failures above.")
    return 0 if ok else 1


def serve(drafts=False):
    env = {k: v for k, v in os.environ.items() if k != "ABM_DRAFTS"}
    env.update({"ABM_SAMPLES": "1", **({"ABM_DRAFTS": "1"} if drafts else {})})
    what = "sample posts and drafts" if drafts else "sample posts"
    print(f"Serving with {what} at http://127.0.0.1:8000 (Ctrl+C to stop)")
    return subprocess.call(["uv", "run", "mkdocs", "serve", "-f", str(CONFIG)], cwd=ROOT, env=env)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="build with and without samples, run tests and guards")
    c.add_argument("--skip-tests", action="store_true")
    s = sub.add_parser("serve", help="live preview with samples")
    s.add_argument("--drafts", action="store_true", help="also show Obsidian drafts (ABM_DRAFTS=1)")
    args = parser.parse_args(argv)
    return serve(args.drafts) if args.command == "serve" else check(args.skip_tests)


if __name__ == "__main__":
    raise SystemExit(main())
