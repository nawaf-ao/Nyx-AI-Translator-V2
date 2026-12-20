"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const root = "nyx_ai_translator/gui/static";
const source = fs.readFileSync(root + "/nyx.js", "utf8");

function workspace(settings) {
  const nodes = new Map(), writes = [];
  function element(id) {
    if (!nodes.has(id)) nodes.set(id, {
      value:"", checked:false, dataset:{}, querySelector:element, focus(){},
      addEventListener(type, fn) { this[type] = fn; },
      dispatchEvent({type}) { this[type]?.({target:this}); },
    });
    return nodes.get(id);
  }
  const context = vm.createContext({
    document:{querySelector:element, querySelectorAll:()=>[], addEventListener(){}, dispatchEvent(){},
      documentElement:{}, body:{dataset:{}}},
    window:{addEventListener(){}}, HTMLSelectElement:class {}, Event:class {}, CustomEvent:class {},
    MutationObserver:class {observe(){}}, localStorage:{getItem:()=>null},
    async fetch(url, options) {
      if (url.startsWith("/static/locales/")) {
        return {ok:true, json:async () => JSON.parse(fs.readFileSync(root + url.slice(7), "utf8"))};
      }
      assert.equal(url, "/api/settings");
      if (options.method === "PATCH") {
        writes.push(JSON.parse(options.body));
        Object.assign(settings, writes.at(-1));
      }
      return {ok:true, json:async () => ({...settings})};
    },
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  run("localizeDynamicTree = updateOcrRuntimeStatus = updateProviderApplicability = updateCallWarning = " +
      "scheduleEstimate = updateSceneGapVisibility = () => {};" +
      "qualityDefaults = {fast:{context_memory:'none'},balanced:{context_memory:'smart'},refined:{},best:{}};");
  run(source.slice(source.indexOf('  $("#settingsProvider").addEventListener'), source.indexOf('  $("#reviewTranslationArtifact").addEventListener')));
  const change = (id, value) => {
    element(id).value = value;
    element(id).dispatchEvent({type:"change"});
  };
  return {run, change, writes, choice:() => run('providerJobOptions(["fr"]).rtl_inline_style_cleanup')};
}

test("emphasis persists independently of quality, context and UI language", async () => {
  const settings = {default_provider:"ollama", source_language:"en", target_language:"fr", quality:"balanced", batch_tokens:900};
  const {run, change, writes, choice} = workspace(settings);
  await run("loadSettings(true)");
  assert.equal(choice(), "remove");
  for (const mode of ["keep", "automatic", "remove"]) {
    change("#rtlInlineStyleCleanup", mode);
    for (const quality of ["fast", "balanced", "refined", "best"]) {
      change("#qualitySelect", quality);
      change("#contextMemory", "smart");
      assert.equal(choice(), mode);
    }
    const before = run('JSON.stringify(providerJobOptions(["fr"]))');
    for (const language of ["ar", "en"]) {
      await run('setUiLanguage("' + language + '", {persist:false})');
      assert.equal(run("uiLocale.language"), language);
      assert.equal(run('JSON.stringify(providerJobOptions(["fr"]))'), before);
    }
    await run("inlineStyleSave");
    const reopened = workspace(settings);
    await reopened.run("loadSettings(true)");
    assert.equal(reopened.choice(), mode);
    assert.deepEqual(reopened.writes, []);
  }
  assert.deepEqual(writes, ["keep", "automatic", "remove"].map(rtl_inline_style_cleanup => ({rtl_inline_style_cleanup})));
});

test("legacy choices load without writing back", async () => {
  for (const [stored, shown] of [["off", "keep"], ["emphasis", "emphasis"]]) {
    const {run, choice, writes} = workspace({rtl_inline_style_cleanup:stored, default_provider:"ollama",
      source_language:"en", target_language:"fr", quality:"fast", batch_tokens:1500});
    await run("loadSettings(true)");
    assert.equal(choice(), shown);
    assert.deepEqual(writes, []);
  }
});
