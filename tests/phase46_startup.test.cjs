"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const root = __dirname + "/../nyx_ai_translator/gui/static/";
const script = new vm.Script(fs.readFileSync(root + "nyx.js", "utf8"));
const html = fs.readFileSync(root + "index.html", "utf8");
const routes = ["free", "mymemory", "google_free", "openrouter"].map(value => ({
  value, canonical:value, label:value, slug:value, readiness:"configured", certification:"tested",
  category:value === "openrouter" ? "AI / premium" : "Free online",
}));
const bootstrap = {
  app:"Nyx-AI-Translator", version:"test", parity:{cli_feature_count:1}, provider_routes:routes,
  requirements:{ffmpeg:true, ffprobe:true},
  quality_defaults:{fast:{batch_tokens:1500}, balanced:{batch_tokens:900}, refined:{batch_tokens:600}},
};
const settings = {
  default_provider:"free", quality:"refined", source_language:"auto", target_language:"ar",
  parallel:1, batch_tokens:600, scene_gap_seconds:2, ocr_language:"auto", ocr_engine:"auto",
};
const file = {path:"ten.srt", name:"ten.srt", suffix:".srt", kind:"file", bytes:800};
const tick = () => new Promise(resolve => setImmediate(resolve));

// Use the actual initial disabled/inert markup and the page's event handlers.
// No wall-clock delays. Even aborted requests can be delivered out of order here.
function page() {
  const elements = new Map(), timers = new Map(), calls = [], ready = [];
  function el(id) {
    if (!elements.has(id)) {
      const listeners = {};
      elements.set(id, {
        id, options:[], selectedOptions:[], dataset:{}, value:"", checked:false, disabled:false,
        querySelector:el, querySelectorAll:()=>[], replaceChildren(){}, remove(){}, setAttribute(){}, focus(){},
        removeAttribute(name) { this[name] = false; },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        dispatchEvent(event) {
          for (const fn of listeners[event.type] || []) fn({...event, target:this});
        },
      });
    }
    return elements.get(id);
  }
  const startup = [];
  for (const [tag, id] of html.matchAll(/<[^>]*?\bid="([^"]+)"[^>]*>/g)) {
    const control = el(id);
    control.inert = /\binert\b/.test(tag);
    control.disabled = /\bdisabled\b/.test(tag);
    if (tag.includes("data-startup")) startup.push(control);
  }
  const ctx = vm.createContext({
    AbortController, window:{addEventListener(){}, confirm:()=>true},
    HTMLSelectElement:class {}, MutationObserver:class {observe(){}}, Option:class {},
    Event:class {constructor(type) { this.type = type; }}, CustomEvent:class {},
    localStorage:{getItem:()=>null, setItem(){}},
    document:{
      documentElement:{lang:"en"}, querySelector:id=>el(id.replace(/^#/, "")), getElementById:el,
      querySelectorAll:id=>id === "[data-startup]" ? startup : [], dispatchEvent(){},
      addEventListener(type, fn) { if (type === "DOMContentLoaded") ready.push(fn); },
    },
    setTimeout(fn, ms) { timers.set(fn,ms); return fn; }, clearTimeout(fn) { timers.delete(fn); },
    fetch(url, options) {
      return new Promise(resolve => calls.push({
        url, body:options.body && JSON.parse(options.body), signal:options.signal,
        reply(data, status=200) { resolve({status, ok:status===200, json:async()=>data}); },
      }));
    },
  });
  script.runInContext(ctx);
  const run = code => vm.runInContext(code, ctx);
  run("initializeLocalization = async () => {}; installFieldHelp = renderProviderCenter = " +
      "renderJob = pollJob = showView = toast = sourceEncodingChoices = loadDataInventory = () => {};");
  ready[0]();
  function edit(id, value) {
    const input = el(id);
    assert.equal(input.disabled, false, id);
    input.value = value;
    input.dispatchEvent({type:"change"});
    el(id.startsWith("settings") ? "settingsForm" : "workspaceView").dispatchEvent({type:"input"});
  }
  return {run, el, edit, calls, timers};
}

function locked({run, el, calls}) {
  assert.equal(el("translationSetup").inert, true);
  assert.notEqual(el("systemState").textContent, "Ready");
  for (const id of ["sourceLanguage", "targetLanguage", "providerSelect", "modelInput", "qualitySelect",
                    "inspectButton", "estimateOnly", "translateButton", "useProjectButton", "planComparison",
                    "paidReviewStart", "importSettings"]) assert.equal(el(id).disabled, true, id);
  assert.equal(el("browseButton").disabled, false);
  el("pathInput").value = file.path;
  el("pathInput").dispatchEvent({type:"keydown", key:"Enter"});
  for (const id of ["inspectButton", "translateButton", "estimateEmbeddedButton", "planComparison"]) {
    el(id).dispatchEvent({type:"click"});
  }
  run("updateNameFallbackWarning(); loadSettings(); refreshEstimate(); startTranslation();");
  assert.equal(el("translateButton").disabled, true);
  for (const action of ["retry", "retry-selected", "run-again", "continue"]) {
    assert.match(run('jobButton({id:"old"}, "' + action + '", "Action")'), /disabled/);
    run('postJobAction("old", "' + action + '")');
  }
  assert.doesNotMatch(run('jobButton({id:"old"}, "stop", "Stop")'), /disabled/);
  assert.deepEqual(calls.map(c=>c.url), ["/api/bootstrap", "/api/settings"]);
}

for (const [provider, quality, first] of [["mymemory", "refined", 0], ["google_free", "balanced", 1]]) {
  test(provider + " stays locked until both replies, then immediate double Start uses the edit once", async () => {
    const p = page(), {el, edit, calls} = p;
    const replies = [bootstrap, {...settings, quality}];
    locked(p);
    calls[first].reply(replies[first]);
    await tick();
    locked(p);
    calls[1-first].reply(replies[1-first]);
    await tick();
    assert.equal(el("versionLabel").textContent, "SubNyx vtest");
    assert.equal(el("systemState").textContent, "Ready");
    assert.equal(el("providerSelect").value, "free");
    assert.equal(el("qualitySelect").value, quality);
    edit("providerSelect", provider);
    edit("qualitySelect", "fast");
    edit("sourceLanguage", "en");
    edit("targetLanguage", "fr");
    const start = () => el("translateButton").dispatchEvent({type:"click"});
    start();
    p.run('setTranslationBusy(false, "job")');
    start();
    assert.deepEqual(calls.slice(2).map(c=>c.url), ["/api/path/validate"]);
    calls[2].reply(file);
    await tick();
    p.run('setTranslationBusy(false, "job")');
    start();
    assert.deepEqual(calls.slice(3).map(c=>c.url), ["/api/jobs"]);
    const {body} = calls[3];
    assert.equal(body.provider, provider);
    assert.equal(body.quality, "fast");
    assert.equal(body.batch_tokens, 1500);
    assert.equal(body.source_language, "en");
    assert.deepEqual(body.target_languages, ["fr"]);
    calls[3].reply({id:"new"});
  });
}

for (const outcome of ["acknowledged", "unknown"]) {
  test("only the opted-in translation receives the name, then clears it on " + outcome, async () => {
    const {calls, el, run} = page();
    calls[0].reply({...bootstrap, legacy_credit:true});
    calls[1].reply(settings);
    await tick();
    assert.equal(el("legacyCreditNotice").hidden, false);
    assert.equal(el("systemState").textContent, "Ready");
    el("pathInput").value = file.path;
    const validation = run("validatePath()");
    assert.equal(calls.at(-1).url, "/api/path/validate");
    calls.at(-1).reply(file);
    assert.equal(await validation, true);
    const opt = el("contributorOptIn"), name = el("translatorNoteText");
    const toggle = checked => { opt.checked = checked; opt.dispatchEvent({type:"change"}); };
    const type = text => { name.value = text; name.dispatchEvent({type:"input"}); };
    const post = async (data, status=200) => {
      const before = calls.length;
      const pending = run("startTranslation()");
      assert.equal(calls.length, before + 1);
      const request = calls.at(-1);
      assert.equal(request.url, "/api/jobs");
      request.reply(data, status);
      await pending;
      return request.body;
    };
    assert.equal(name.disabled, true);
    toggle(true);
    assert.equal(name.disabled, false);
    for (const unsafe of ["<em>name</em>", "line\nbreak", "abc\u202edef"]) {
      type(unsafe);
      assert.equal(el("contributorName").textContent, "");
      assert.equal(el("contributorLine").hidden, true);
    }
    const invalid = await post({error:"Invalid name"}, 400);
    assert.equal(invalid.translator_note_text, "abc\u202edef");
    assert.equal(opt.checked, true);
    type("A");
    toggle(false);
    assert.equal(name.value, "");
    toggle(true);
    const raw = "  نُور A\u200cB  ";
    type(raw);
    assert.equal(el("contributorName").textContent, raw.trim());
    assert.equal(el("contributorLine").hidden, false);
    el("estimateOnly").checked = true;
    const estimate = await post({id:"estimate"});
    assert.equal(estimate.contributor_opt_in, false);
    assert.equal(estimate.translator_note_text, null);
    assert.equal(name.value, raw);
    el("estimateOnly").checked = false;
    const body = outcome === "unknown" ? await post({}, 503) : await post({id:"translated"});
    assert.equal(body.translator_note, "auto");
    assert.equal(body.contributor_opt_in, true);
    assert.equal(body.translator_note_text, raw);
    assert.equal(opt.checked, false);
    assert.equal(name.value, "");
    assert.equal(name.disabled, true);
    assert.equal(el("contributorLine").hidden, true);
    if (outcome === "unknown") {
      assert.equal(el("translateButton").disabled, true);
      assert.equal(el("jobContact").hidden, false);
    } else {
      const next = await post({id:"next"});
      assert.equal(next.contributor_opt_in, false);
      assert.equal(next.translator_note_text, null);
    }
  });
}

for (const failure of ["bootstrap", "settings", "missing routes", "malformed settings", "timeout"]) {
  test(failure + " leaves a retryable lock, and late failed-attempt responses are inert", async () => {
    const p = page(), {calls, el, edit, timers} = p;
    if (failure === "timeout") {
      calls[0].reply(bootstrap);
      const [expire] = [...timers].find(([,ms])=>ms===30000);
      expire();
    } else if (failure === "missing routes" || failure === "malformed settings") {
      calls[0].reply(failure === "missing routes" ? {...bootstrap, provider_routes:[]} : bootstrap);
      calls[1].reply(failure === "malformed settings" ? {} : settings);
    } else calls[Number(failure === "settings")].reply({error:"Unavailable"}, 500);
    await tick();
    locked(p);
    assert.equal(calls[0].signal.aborted, true);
    assert.equal(el("startupError").hidden, false);
    assert.equal(el("systemState").textContent, "Unavailable");
    el("retryStartup").dispatchEvent({type:"click"});
    el("retryStartup").dispatchEvent({type:"click"});
    assert.equal(calls.length, 4);
    calls[2].reply(bootstrap);
    calls[3].reply(settings);
    await tick();
    assert.equal(el("startupError").hidden, true);
    assert.equal(el("systemState").textContent, "Ready");
    edit("providerSelect", "mymemory");
    calls[0].reply(bootstrap);
    calls[1].reply(settings);
    await tick();
    assert.equal(el("providerSelect").value, "mymemory");
  });
}

test("reversed provider refreshes and late settings preserve edits until explicit Apply", async () => {
  const {calls, run, edit, el} = page();
  calls[0].reply(bootstrap);
  calls[1].reply(settings);
  await tick();
  const older = run("refreshProviderRoutes()"), newer = run("refreshProviderRoutes()");
  const reload = run("loadSettings()");
  edit("providerSelect", "openrouter");
  edit("modelInput", "synthetic/model");
  edit("qualitySelect", "fast");
  edit("targetLanguage", "de");
  edit("settingsModel", "keep my edit");
  calls[3].reply({routes:routes.map(r=>({...r, configured_model:"fresh"}))});
  calls[4].reply({...settings, default_provider:"google_free", target_language:"es"});
  await Promise.all([reload, newer]);
  calls[2].reply({routes});
  await older;
  assert.equal(run('providerModel("openrouter")'), "fresh");
  assert.equal(el("settingsModel").value, "keep my edit");
  assert.equal(el("providerSelect").value, "openrouter");
  assert.equal(el("modelInput").value, "synthetic/model");
  assert.equal(el("qualitySelect").value, "fast");
  assert.equal(el("targetLanguage").value, "de");
  el("applySettings").dispatchEvent({type:"click"});
  assert.equal(el("providerSelect").value, "google_free");
  assert.equal(el("modelInput").value, "");
  assert.equal(el("targetLanguage").value, "es");
});

test("saving defaults cannot replace a subsequent edit, including in a keyboard-checked estimate", async () => {
  const {calls, run, edit, el} = page();
  calls[0].reply(bootstrap);
  calls[1].reply(settings);
  await tick();
  const saving = run("saveSettings({preventDefault(){}})");
  assert.equal(calls[2].body.default_provider, "free");
  edit("providerSelect", "openrouter");
  edit("modelInput", "test/override");
  edit("targetLanguage", "it");
  calls[2].reply(settings);
  await saving;
  el("pathInput").value = file.path;
  el("pathInput").dispatchEvent({type:"keydown", key:"Enter"});
  assert.equal(calls[3].url, "/api/path/validate");
  calls[3].reply(file);
  await tick();
  el("estimateOnly").checked = true;
  el("translateButton").dispatchEvent({type:"click"});
  assert.equal(calls[4].url, "/api/jobs");
  assert.equal(calls[4].body.estimate_only, true);
  assert.equal(calls[4].body.provider, "openrouter");
  assert.equal(calls[4].body.model, "test/override");
  assert.deepEqual(calls[4].body.target_languages, ["it"]);
  calls[4].reply({id:"estimate"});
});
