"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const read = name => fs.readFileSync(__dirname + "/../nyx_ai_translator/gui/static/" + name, "utf8");
const script = new vm.Script(read("nyx.js"));

function dialog(accept, language = "en", onApply) {
  const calls = [], prompts = [], nodes = {};
  const element = id => nodes[id] ??= {value:"", addEventListener(){}};
  element("#terminologyImportPath").value = "file.csv";
  element("#terminologyConflict").value = "replace";
  const preview = {
    token:"reviewed", ready:true, project_name:"Harbour", row_count:21, kind:"memory",
    sample:[{source_text:"Moon", target_text:"Lune"}],
    language_pairs:[["en", "fr"], ["de", "pt-BR"]], other_pairs:true,
  };
  const ctx = vm.createContext({
    document:{addEventListener(){}, querySelector:element, querySelectorAll:()=>[]},
    window:{addEventListener(){}, confirm(text) { prompts.push(text); return accept; }},
    MutationObserver:class {observe(){}}, HTMLSelectElement:class {},
    locale:JSON.parse(read("locales/" + language + ".json")),
    async fetch(url, options) {
      calls.push([url, JSON.parse(options.body)]);
      if (url.endsWith("apply")) await onApply?.();
      return {ok:true, json:async()=>url.endsWith("preview") ? preview : {added:21, skipped:0, replaced:0}};
    },
  });
  const run = code => vm.runInContext(code, ctx);
  script.runInContext(ctx);
  run('uiLocale = locale; activeProject = {path:"local/Harbour"}; terminologyKind = "memory"; loadTerminology = async () => {}');
  return {calls, prompts, element, run, preview, start:()=>run("previewTerminologyImport()")};
}

test("confirmation includes destination, all pairs and legacy warning, cancellation sends no Apply", async () => {
  const page = dialog(false);
  await page.start();
  assert.equal(page.calls.length, 1);
  assert.match(page.prompts[0], /Harbour[\s\S]*en → fr[\s\S]*de → pt-BR[\s\S]*another language pair/);
  assert.match(page.element("#terminologyTransferStatus").textContent, /cancelled/);
});

test("double click sends one preview and one Apply using that token and the displayed policy", async () => {
  const page = dialog(true, "ar");
  await Promise.all([page.start(), page.start()]);
  assert.equal(page.prompts.length, 1);
  assert.match(page.prompts[0], /زوج لغات آخر/);
  assert.equal(page.calls.length, 2);
  assert.deepEqual(page.calls[1], ["/api/projects/terminology/import-apply", {token:"reviewed", conflict:"replace"}]);
  assert.equal(page.element("#previewTerminologyImport").disabled, false);
});

test("a delayed preview cannot prompt or apply to a changed selection", async () => {
  for (const mutation of ['activeProject = {path:"other"}', 'terminologyKind = "glossary"',
    '$("#terminologyImportPath").value = "new.csv"', '$("#terminologyConflict").value = "skip"']) {
    const page = dialog(true);
    const pending = page.start();
    page.run(mutation);
    await pending;
    assert.equal(page.prompts.length, 0);
    assert.equal(page.calls.length, 1);
    assert.equal(page.element("#previewTerminologyImport").disabled, false);
  }
});

test("an in-flight Apply reports to the same project and kind even if import controls change", async () => {
  for (const [mutation, visible] of [
    ['$("#terminologyImportPath").value = "next.csv"', true],
    ['$("#terminologyConflict").value = "skip"', true],
    ['activeProject = {path:"other"}', false],
    ['terminologyKind = "glossary"', false],
  ]) {
    for (const failed of [false, true]) {
      const page = dialog(true, "en", async () => {
        page.run(mutation);
        if (failed) throw new Error("Apply failed");
      });
      page.run("let refreshes = 0; loadTerminology = async () => { refreshes++; }; toast = () => {}");
      await page.start();
      assert.equal(page.calls.length, 2);
      const message = page.element("#terminologyTransferStatus").textContent;
      if (visible) assert.match(message, failed ? /Apply failed/ : /Added 21/);
      else assert.equal(message, "");
      assert.equal(page.run("refreshes"), visible && !failed ? 1 : 0);
    }
  }
});

test("ambiguous targets explain how to supply the missing field", async () => {
  const page = dialog(true, "ar");
  page.preview.ready = false;
  page.preview.errors = [{row:7, error:"Set target_language to a language code such as fr."}];
  await page.start();
  assert.equal(page.prompts.length, 0);
  assert.match(page.element("#terminologyTransferStatus").textContent, /الصف 7 .*target_language/);
});
