"""Newsletter UTM pass-through: newsletter-utm.js adds one allowlisted Buttondown tag."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "website/docs/assets/javascripts/newsletter-utm.js"
ACTION = "https://buttondown.com/api/emails/embed-subscribe/analyticsbymark"

# Minimal DOM: one capture-phase submit listener, forms holding hidden inputs.
HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const [script, cases] = [fs.readFileSync(process.argv[1], 'utf8'), JSON.parse(process.argv[2])];
class HTMLFormElement {
  constructor(action) { this.action = action; this.inputs = [{name: 'tag', value: 'blog', dataset: {}}]; }
  querySelectorAll() { return this.inputs.filter(i => 'abmUtm' in i.dataset).map(i => ({remove: () => this.inputs.splice(this.inputs.indexOf(i), 1)})); }
  append(input) { this.inputs.push(input); }
}
const out = [];
for (const c of cases) {
  let handler;
  const ctx = vm.createContext({URLSearchParams, HTMLFormElement,
    window: {location: {search: c.search}},
    document: {addEventListener: (type, fn, capture) => { if (type === 'submit' && capture === true) handler = fn; },
               createElement: () => ({dataset: {}})}});
  vm.runInContext(script, ctx);
  const form = new HTMLFormElement(c.action);
  for (let i = 0; i < (c.submits || 1); i++) handler({target: form});
  out.push(form.inputs.filter(i => i.name === 'tag').map(i => i.value));
}
console.log(JSON.stringify(out));
"""

CASES = [
    ({"search": "?utm_source=excel&utm_medium=download&utm_campaign=join-deletes-failures&utm_content=xlsx"},
     ["blog", "excel:join-deletes-failures:xlsx"]),
    ({"search": "?utm_source=linkedin&utm_campaign=join-deletes-failures"}, ["blog", "linkedin:join-deletes-failures"]),
    ({"search": "?utm_source=Excel&utm_campaign=Join%20Deletes%20Failures!"}, ["blog", "excel:join-deletes-failures"]),
    ({"search": ""}, ["blog"]),
    ({"search": "?utm_source=spam&utm_campaign=x"}, ["blog"]),
    ({"search": "?utm_source=excel"}, ["blog"]),
    ({"search": "?utm_source=excel&utm_campaign=abc", "submits": 3}, ["blog", "excel:abc"]),
    ({"search": "?utm_source=excel&utm_campaign=abc", "action": "https://example.org/subscribe"}, ["blog"]),
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_utm_tag_added_only_for_allowlisted_sources():
    cases = [dict({"action": ACTION}, **case) for case, _ in CASES]
    result = subprocess.run(["node", "-e", HARNESS, str(SCRIPT), json.dumps(cases)],
                            capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(result.stdout) == [expected for _, expected in CASES]


def test_allowlist_matches_link_registry_channels():
    registry = yaml.safe_load((ROOT / "docs/brand/links.yml").read_text(encoding="utf-8"))
    sources = {channel["source"] for channel in registry["channels"].values()}
    match = re.search(r"const SOURCES = \[([^\]]*)\]", SCRIPT.read_text(encoding="utf-8"))
    assert match and set(re.findall(r'"([^"]+)"', match.group(1))) == sources
    assert registry["channels"]["xlsx"] == {"source": "excel", "medium": "download"}


def test_script_is_loaded_site_wide():
    config = (ROOT / "website/mkdocs.yml").read_text(encoding="utf-8")
    assert "  - assets/javascripts/newsletter-utm.js" in config
