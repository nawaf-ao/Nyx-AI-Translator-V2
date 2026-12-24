"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const source = fs.readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8");

function page() {
  const nodes = new Map();
  function element(id) {
    const listeners = {};
    if (!nodes.has(id)) nodes.set(id, {
      value:"", checked:false, options:[], dataset:{}, querySelector:element,
      replaceChildren(){}, removeAttribute(){},
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      dispatchEvent({type}) { for (const fn of listeners[type] || []) fn({target:this}); },
    });
    return nodes.get(id);
  }
  const context = vm.createContext({
    arabic:JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8")),
    document:{querySelector:element, querySelectorAll:()=>[], addEventListener(){}, dispatchEvent(){}, documentElement:{lang:"en"}},
    window:{addEventListener(){}}, localStorage:{getItem:()=>null}, HTMLSelectElement:class {get value(){return "";} set value(_){}},
    Event:class {constructor(type){this.type=type;}}, CustomEvent:class {}, MutationObserver:class {observe(){}},
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  run('providerRoutes = [{value:"local:ollama",canonical:"ollama",configured_model:"A"},' +
      '{value:"openrouter",canonical:"openrouter",configured_model:"B"}];' +
      'updateProviderHint = updateOcrRuntimeStatus = updateProviderApplicability = updateCallWarning = ' +
      'showView = refreshSourceSelection = toast = renderActiveProject = updateSceneGapVisibility = () => {};' +
      'scheduleEstimate = () => {lastEstimate = null;};' +
      'populateSettings({default_provider:"ollama", default_model:"A", rtl_ass_auto_direction:true,' +
      'source_language:"en",target_language:"fr",quality:"balanced",parallel:4,batch_tokens:900});');
  run(source.slice(source.indexOf('  $("#parallelWorkers").addEventListener'), source.lastIndexOf('  document.querySelectorAll("[data-control-mode]"')));
  const change = (id, value, type="change") => {
    element(id).value = value;
    element(id).dispatchEvent({type});
  };
  return {run, el:element, change};
}

test("provider switch restores each model, only intentional changes are submitted", () => {
  const {run, el, change} = page();
  change("#settingsProvider", "openrouter");
  assert.equal(el("#settingsModel").value, "B");
  change("#settingsProvider", "local:ollama");
  assert.equal(el("#settingsModel").value, "A");
  assert.equal(run("settingsPayload().default_model"), undefined);
  change("#settingsModel", "", "input");
  assert.equal(run("settingsPayload().default_model"), "");
  assert.equal(run("settingsPayload().rtl_ass_auto_direction"), true);
  el("#settingsProvider").value = "openrouter";
  assert.equal(run("settingsPayload().default_model"), undefined);
});

test("neither saved nor imported legacy credits opt in or become defaults", () => {
  const {run, el, change} = page();
  for (const credit of ["Translated by SubNyx", "ترجمة الفريق", "My Nyx Studio"]) {
    run(`populateSettings({...savedSettings, translator_note:false, translator_note_text:${JSON.stringify(credit)}}); applySettingsToWorkspace()`);
    assert.equal(el("#translatorNoteText").value, "");
    assert.equal(el("#translatorNoteText").disabled, true);
    assert.equal(el("#contributorOptIn").checked, false);
    el("#contributorOptIn").checked = true;
    change("#contributorOptIn", "on");
    change("#translatorNoteText", "Alex", "input");
    assert.equal(el("#contributorName").textContent, "Alex");
    change("#settingsProvider", "openrouter");
    for (const field of ["translator_note", "translator_note_text", "contributor_opt_in"]) {
      assert.equal(Object.hasOwn(run("settingsPayload()"), field), false);
      assert.equal(Object.hasOwn(run('providerJobOptions(["fr"])'), field), false);
    }
  }
});

test("project application replaces stale overrides and invalidates consent and estimate", () => {
  const {run, el, change} = page();
  el("#reviewerConsent").checked = true;
  el("#modelInput").value = "stale";
  run('lastEstimate = {}; activeProject = {defaults:{provider:"ollama", model:"local", bilingual:true, quality:"fast", qa_mode:"normal", context_memory:"smart"}}; useActiveProject()');
  assert.equal(el("#modelInput").value, "local");
  assert.equal(el("#providerSelect").value, "local:ollama");
  assert.equal(el("#bilingualOutput").checked, true);
  assert.equal(el("#reviewerConsent").checked, false);
  assert.equal(run("lastEstimate"), null);
  assert.equal(el("#qaMode").value, "normal");
  change("#providerSelect", "local:ollama");
  assert.equal(el("#modelInput").value, "local");
  change("#providerSelect", "openrouter");
  assert.equal(el("#modelInput").value, "");
  el("#reviewerConsent").checked = true;
  el("#modelInput").value = "override";
  run("applySettingsToWorkspace()");
  assert.equal(el("#reviewerConsent").checked, false);
  assert.equal(el("#modelInput").value, "");
});

test("provider refresh and imported models replace stale initial values", async () => {
  const {run, el, change} = page();
  run('renderProviders = routes => { providerRoutes = routes; }; window.confirm = () => true; loadDataInventory = () => {}; ' +
    'const imported = {...savedSettings, default_model:"imported"}; jsonRequest = async url => url === "/api/settings" ? imported : ' +
    '{routes:providerRoutes.map(r => ({...r,configured_model:r.canonical === "ollama" ? "edited" : "B2"}))}');
  await run("refreshProviderRoutes()");
  assert.equal(el("#settingsModel").value, "edited");
  el("#settingsImportPath").value = "test.json";
  await run("importTransferableSettings()");
  assert.equal(el("#settingsModel").value, "imported");
  change("#settingsProvider", "openrouter");
  assert.equal(el("#settingsModel").value, "B2");
  assert.equal(run("settingsPayload().default_model"), undefined);
  el("#editProjectModel").value = "old";
  change("#editProjectProvider", "openrouter");
  assert.equal(el("#editProjectModel").value, "");
});

test("preset changes leave edited controls alone even at factory values", () => {
  const {el, run, change} = page();
  run('qualityDefaults = {fast:{batch_tokens:1500, context_memory:"none", qa_mode:"relaxed"}}');
  change("#batchTokens", "900", "input");
  change("#qualitySelect", "fast");
  assert.equal(el("#contextMemory").value, "none");
  assert.equal(el("#qaMode").value, "relaxed");
  assert.equal(el("#batchTokens").value, "900");
  change("#editProjectQaMode", "normal");
  change("#editProjectQuality", "fast");
  assert.equal(el("#editProjectContextMemory").value, "none");
  assert.equal(el("#editProjectQaMode").value, "normal");
});

test("Fast with a rolling summary keeps Smart or an explicit Full context", () => {
  const {run, el, change} = page();
  run('qualityDefaults = {fast:{batch_tokens:1500, context_memory:"none", qa_mode:"relaxed"}}');
  el("#contextMemory").value = "smart";
  el("#rollingSummary").checked = true;
  change("#qualitySelect", "fast");
  assert.equal(run('providerJobOptions(["fr"]).context_memory'), "smart");
  change("#contextMemory", "full");
  change("#qualitySelect", "fast");
  assert.equal(el("#contextMemory").value, "full");
  change("#editProjectQuality", "fast");
  assert.equal(el("#editProjectContextMemory").value, "none");
});

test("saved and edited batch overrides are visible beside quality and match submission", () => {
  const {run, el, change} = page();
  run('qualityDefaults = {fast:{batch_tokens:1500, context_memory:"none", qa_mode:"relaxed"}};' +
      'applySettingsToWorkspace({...savedSettings,quality:"fast",batch_tokens:900})');
  assert.equal(run('providerJobOptions(["fr"]).batch_tokens'), 900);
  assert.match(el("#qualityHint").textContent || "", /900.*1500/);
  change("#batchTokens", "720", "input");
  assert.match(el("#qualityHint").textContent, /720.*1500/);
  run("uiLocale = arabic; updateQualityHint()");
  assert.match(el("#qualityHint").textContent, /\p{Script=Arabic}.*720.*1500/u);
  change("#batchTokens", "1500", "input");
  assert.doesNotMatch(el("#qualityHint").textContent, /720|900/);
});

test("empty and too-small batch sizes explain the minimum before preview or submit", async () => {
  const {run, el, change} = page();
  run('validatedPath = $("#pathInput").value = "example.srt"; activeMode = "subtitle";' +
      'renderPrivacyReceipt = sourceEncodingChoices = () => {}; updateNameFallbackWarning = () => false;' +
      'let requests = 0; jsonRequest = async () => {requests++; throw new Error("unexpected call");};');
  for (const value of ["", "99"]) {
    change("#batchTokens", value, "input");
    await run("refreshEstimate()");
    assert.match(el("#estimateExplanation").textContent, /batch size.*100/i);
    await run("startTranslation()");
    assert.equal(run("requests"), 0);
  }
  run("uiLocale = arabic");
  await run("refreshEstimate()");
  assert.match(el("#estimateExplanation").textContent, /\p{Script=Arabic}.*100/u);
});

test("disabled Smart submits none, short inputs and metadata do not erase worker preference", () => {
  const {el, run, change} = page();
  el("#contextMemory").value = "smart";
  el("#contextMemory").disabled = true;
  change("#parallelWorkers", "4", "input");
  assert.equal(run("contextWorkerLimit()"), 4);
  run("updateWorkerLimit(1)");
  assert.equal(el("#parallelWorkers").value, "1");
  el("#rollingSummary").checked = true;
  run("updateWorkerLimit(10)");
  assert.equal(el("#parallelWorkers").value, "1");
  el("#rollingSummary").checked = false;
  run("updateWorkerLimit(10)");
  assert.equal(el("#parallelWorkers").value, "4");
  run("lastEstimate = {maximum_parallel_workers:2, translation_batches_per_target:6}; updateWorkerLimit()");
  assert.equal(el("#parallelWorkers").value, "2");
  change("#providerSelect", "agent:claude");
  assert.equal(run("contextWorkerLimit()"), 1);
});
