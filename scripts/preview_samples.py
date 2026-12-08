"""Preview or check the site with the local-only sample blog posts.

    uv run python scripts/preview_samples.py serve    # live preview with samples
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

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "website" / "samples"
CONFIG = ROOT / "website" / "mkdocs.yml"
results = []


def run(cmd, env_extra=None, capture=True, timeout=None):
    env = {k: v for k, v in os.environ.items() if k != "ABM_SAMPLES"}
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


def check(skip_tests):
    n_samples = len(list((SAMPLES / "posts").glob("*.md"))) if SAMPLES.is_dir() else 0
    report("samples folder has posts", n_samples > 0, f"{n_samples} posts in website/samples/posts")
    with tempfile.TemporaryDirectory() as tmp:
        off, on = Path(tmp) / "off", Path(tmp) / "on"

        proc = build(off, samples=False)
        report("strict build, samples OFF", proc.returncode == 0, "" if proc.returncode == 0 else tail(proc)[0])
        if proc.returncode == 0:
            report("no sample posts in the normal build", post_count(off) == 0, f"{post_count(off)} posts")

        proc = build(on, samples=True)
        report("strict build, samples ON", proc.returncode == 0, "" if proc.returncode == 0 else tail(proc)[0])
        if proc.returncode == 0:
            report("all samples appear in blog/index.json", post_count(on) >= n_samples,
                   f"{post_count(on)} posts, expected at least {n_samples}")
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

    git = run(["git", "status", "--porcelain", "--", "website/samples"])
    tracked = run(["git", "ls-files", "website/samples", "website/docs/blog/posts"])
    leaked = [p for p in tracked.stdout.splitlines() if "dummy-" in p or p.startswith("website/samples")]
    report("samples not tracked by git", not git.stdout.strip() and not leaked,
           ", ".join(leaked) or git.stdout.strip())

    ok = all(results)
    print("\nREADY: safe to open a PR." if ok else "\nNOT READY: fix the failures above.")
    return 0 if ok else 1


def serve():
    env = {**os.environ, "ABM_SAMPLES": "1"}
    print("Serving with sample posts at http://127.0.0.1:8000 (Ctrl+C to stop)")
    return subprocess.call(["uv", "run", "mkdocs", "serve", "-f", str(CONFIG)], cwd=ROOT, env=env)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="build with and without samples, run tests and guards")
    c.add_argument("--skip-tests", action="store_true")
    sub.add_parser("serve", help="live preview with samples")
    args = parser.parse_args(argv)
    return serve() if args.command == "serve" else check(args.skip_tests)


if __name__ == "__main__":
    raise SystemExit(main())
