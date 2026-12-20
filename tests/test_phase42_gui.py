"""Compatibility notices remain visible after progress replaces older events."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from bs4 import BeautifulSoup

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.checkpoint import RETIRED_NOTICE


STATIC = Path(__file__).parents[1] / "nyx_ai_translator/gui/static"


def test_new_jobs_and_localized_preset_default():
    page = BeautifulSoup((STATIC / "index.html").read_text("utf-8"), "html.parser")
    js = (STATIC / "nyx.js").read_text("utf-8")
    assert not page.select('#domainPack, option[value="fantasy-rpg"]')
    assert "domainPack" not in js and 'domain_pack: "none"' in js
    assert page.select_one("#presetName")["value"] == "Subtitle corrections"
    en, ar = [json.loads((STATIC / "locales" / f"{lang}.json").read_text("utf-8"))["strings"]
              for lang in ("en", "ar")]
    assert en.keys() == ar.keys()
    for key in (core.LEGACY_PACK_NOTICE, RETIRED_NOTICE, "Subtitle corrections"):
        assert en[key] == key and ar[key] and ar[key] != key


def test_legacy_warning_once_per_panel_and_language():
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node.js")
    source = (STATIC / "nyx.js").read_text("utf-8")
    script = source[source.index("function t("):source.index("window.nyxTranslate")]
    script += source[source.index("function jobMessage("):source.index("function jobDetails(")]
    script += source[source.index("function renderJobText("):source.index("function renderJob(")]
    script += r"""
const assert = require('node:assert/strict');
const nodes = {}, $ = key => nodes[key] ??= {};
const document = {createElement: () => ({})}, jobStateLabel = state => state;
$('#jobEvents').replaceChildren = (...items) => {$('#jobEvents').items = items;};
let uiLocale;
for (const lang of ['en', 'ar']) {
  uiLocale = require('./locales/' + lang + '.json');
  const warning = process.argv[2], stopped = process.argv[3];
  for (const count of [0, 1, 12]) {
    const events = [{message:warning}, ...Array(count).fill({message:'progress'})];
    renderJobText({domain_pack_warning:warning, events, message:events.at(-1).message});
    const visible = [$('#jobMessage'), $('#jobDomainWarning'), ...$('#jobEvents').items];
    assert.equal(visible.filter(x => !x.hidden && x.textContent === t(warning)).length, 1);
  }
  renderJobText({error:stopped});
  assert.equal($('#jobMessage').textContent, t(stopped));
  assert.ok($('#jobDomainWarning').hidden);
}
"""
    subprocess.run([node, "-", core.LEGACY_PACK_NOTICE, RETIRED_NOTICE], input=script,
                   cwd=STATIC, encoding="utf-8", check=True, timeout=10)
