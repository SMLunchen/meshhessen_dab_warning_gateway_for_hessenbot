"""The scripts of the web interface must load together.

Both files are classic scripts and share one global scope in the browser. A name
declared in both stops the second script with a SyntaxError - which a per-file
syntax check does not see. That exact mistake once left the interface without any
working tab. This test loads the files the way a browser does (one context, page
order) with a stub DOM. The full check in a real browser is ``tools/ui_smoke.mjs``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[2] / "gateway" / "dabgw" / "web" / "static"

RUNNER = r"""
const vm = require("node:vm"), fs = require("node:fs");
const el = () => new Proxy(function () {}, {
  get: (t, k) => (k === "hidden" ? false : k === "classList" ? { toggle() {}, add() {}, remove() {} } : el()),
  set: () => true, apply: () => el(),
});
const sandbox = {
  console, setInterval: () => 0, clearInterval() {}, setTimeout, URLSearchParams,
  document: { getElementById: () => el(), createElement: () => el(), createElementNS: () => el(),
              createTextNode: () => el(), querySelectorAll: () => [], body: el() },
  location: { hash: "" },
  fetch: async () => ({ ok: true, status: 200, json: async () => ({ role: null, roles_available: {} }) }),
};
sandbox.window = sandbox;
sandbox.addEventListener = () => {};
const context = vm.createContext(sandbox);
for (const file of process.argv.slice(1)) {  // with "node -e" the arguments start at index 1
  try { vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file }); }
  catch (error) { console.log(`LOAD-ERROR ${file}: ${error.name}: ${error.message}`); process.exit(1); }
}
console.log("LOADED " + Object.keys(sandbox.DabCharts || {}).join(","));
"""


VENDORED = {"leaflet.js"}  # third-party, unchanged; needs a real DOM and is checked in the browser run


def all_scripts() -> list[Path]:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    return [STATIC / name for name in re.findall(r'<script src="/static/([^"]+)">', html)]


def page_scripts() -> list[Path]:
    """Our own scripts, in page order."""
    return [s for s in all_scripts() if s.name not in VENDORED]


def test_page_references_existing_scripts_in_dependency_order():
    scripts = all_scripts()
    assert [s.name for s in scripts] == ["leaflet.js", "chart.js", "scope.js", "map.js", "app.js"]
    assert all(s.is_file() for s in scripts)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_scripts_load_together_in_one_global_scope():
    result = subprocess.run(
        ["node", "-e", RUNNER, *map(str, page_scripts())], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("LOADED lineChart,lockStrip,fmtNumber")


def test_scripts_do_not_leak_names_into_the_global_scope():
    """Everything is wrapped in a function; only window.DabCharts, DabScope and DabMap are exported."""
    for script in page_scripts():
        code = script.read_text(encoding="utf-8")
        body = re.sub(r"/\*.*?\*/", "", code, flags=re.S).strip()
        assert body.startswith("(function () {") and body.endswith("})();"), script.name
