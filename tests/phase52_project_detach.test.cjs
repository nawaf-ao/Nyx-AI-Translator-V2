"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const script = new vm.Script(require("node:fs").readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8"));

function page() {
  const elements = new Map(), ready = [], jobs = [];
  function el(id) {
    if (!elements.has(id)) {
      const listeners = {};
      elements.set(id, {
        id, value:"", checked:false, dataset:{}, options:[], selectedOptions:[], classList:{toggle(){}},
        querySelector:el, querySelectorAll:()=>[], replaceChildren(){}, setAttribute(){}, focus(){},
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        dispatchEvent({type}) { for (const fn of listeners[type] || []) fn({target:this}); },
      });
    }
    return elements.get(id);
  }
  const context = vm.createContext({
    window:{addEventListener(){}}, HTMLSelectElement:class {}, MutationObserver:class {observe(){}},
    Event:class {constructor(type){ this.type = type; }},
    CustomEvent:class {constructor(type){ this.type = type; }}, Option:class {},
    localStorage:{getItem:()=>null, setItem(){}},
    document:{
      documentElement:{lang:"en"}, getElementById:el, querySelector:s=>el(s.replace(/^#/, "")),
      querySelectorAll:s => s === ".adv-group" ? [el("advanced")] : [],
      dispatchEvent:event => el("document").dispatchEvent(event),
      addEventListener(type, fn) {
        if (type === "DOMContentLoaded") ready.push(fn);
        if (type === "nyx:workspacedefaults") el("document").addEventListener(type, fn);
      },
    },
    async fetch(url, options) {
      if (url === "/api/projects/cast") return {ok:true, json:async () => ({sheet:{cast:[]}})};
      assert.equal(url, "/api/jobs");
      jobs.push(JSON.parse(options.body));
      return {ok:true, json:async () => ({id:"local"})};
    },
  });
  script.runInContext(context);
  vm.runInContext('initializeLocalization = () => new Promise(() => {});' +
    'loadBootstrap = loadTerminology = loadConsistency = loadComparisons = scheduleEstimate = showView =' +
    'renderJob = pollJob = toast = () => {};' +
    'qualityDefaults = {fast:{batch_tokens:1500,context_memory:"none",qa_mode:"relaxed"},' +
    'balanced:{batch_tokens:900,context_memory:"smart",qa_mode:"normal"},' +
    'refined:{batch_tokens:600,context_memory:"smart",qa_mode:"pro"}};' +
    'validatedPath = $("#pathInput").value = "/files/example.srt";', context);
  ready[0]();
  for (const id of ["bilingualOutput","reviewCsv","reviewHtml","reportJson","rollingSummary","termProposals"]) {
    el(id).type = "checkbox";
  }
  const click = id => el(id).dispatchEvent({type:"click"});
  const clear = () => click("clearActiveProject");
  const use = () => click("useProjectButton");
  function open(name, status = "active", defaults = {}) {
    context.renderProject({
      path:"/projects/" + name, name, status, glossary_path:name + "/terms.json",
      translation_memory_path:name + "/memory.sqlite", defaults:{
        source_language:"en", target_languages:["fr"], provider:"openrouter", model:"vendor/" + name,
        quality:"fast", context:"Private " + name, review_csv:true, bilingual:true, ...defaults,
      },
    });
  }
  async function submit() {
    const count = jobs.length;
    await context.startTranslation();
    assert.equal(jobs.length, count + 1);
    return jobs.at(-1);
  }
  el("sourceLanguage").value = "auto";
  el("targetLanguage").value = "ar";
  el("providerSelect").value = "free";
  el("parallelWorkers").value = "1";
  el("batchTokens").value = "820";
  el("batchTokens").dataset.edited = "1";
  el("advanced").querySelectorAll = () => [
    "contextText", "contextFile", "glossaryPath", "translationMemory", "showName", "artifactDirectory",
    "modelInput", "batchTokens", "qaMode", "contextMemory", "reviewCsv", "reviewHtml", "reportJson",
  ].map(el);
  return {el, open, use, clear, submit, applySettings:context.applySettingsToWorkspace};
}

test("reapplying a project still restores the standalone job and keeps the cast draft on detach", async () => {
  const {el, open, use, clear, submit} = page();
  el("artifactDirectory").value = "/standalone/reports";
  el("contextText").value = "Independent notes";
  el("contextFile").value = "/standalone/hints";
  const before = await submit();
  open("Atlas");
  use();
  use();
  const attached = await submit();
  assert.equal(attached.context, "Private Atlas");
  assert.equal(attached.artifact_directory, "/projects/Atlas/reports");
  assert.equal(attached.model, "vendor/Atlas");
  assert.equal(attached.review_csv, true);
  el("castSheet").value = "draft in progress";
  el("reviewerConsent").checked = true;
  clear();
  assert.equal(el("castSheet").value, "draft in progress");
  assert.equal(el("batchTokens").dataset.edited, "1");
  assert.deepEqual(await submit(), before);
});

test("applying saved settings while attached cannot seed Advanced reset with project fields", async () => {
  const {el, open, use, clear, submit, applySettings} = page();
  el("contextText").value = "Independent notes";
  el("contextFile").value = "/standalone/hints";
  open("Atlas");
  use();
  applySettings({
    default_provider:"openrouter", source_language:"auto", target_language:"ar", quality:"balanced",
    batch_tokens:900, parallel:1, artifact_directory:"/standalone/reports", ocr_language:"auto", ocr_engine:"auto",
    translator_note_text:"", scene_gap_seconds:2, request_interval:0,
  });
  clear();
  el("contextFile").value = "/temporary";
  el("resetAdvanced").dispatchEvent({type:"click"});
  const job = await submit();
  assert.equal(job.project_path, null);
  assert.equal(job.context, "Independent notes");
  assert.equal(job.context_file, "/standalone/hints");
  assert.equal(job.artifact_directory, "/standalone/reports");
  assert.equal(job.show_name, "");
  assert.equal(job.glossary, null);
  assert.equal(job.translation_memory, null);
  assert.doesNotMatch(JSON.stringify(job), /Atlas/);
});

function openLocalProject() {
  const ui = page();
  const {el, open, use} = ui;
  el("providerSelect").value = "openrouter";
  el("modelInput").value = "vendor/previous";
  el("qualitySelect").value = "fast";
  el("batchTokens").value = "1500";
  el("contextMemory").value = "none";
  el("qaMode").value = "relaxed";
  open("Atlas", "active", {provider:"ollama", model:"", quality:"balanced"});
  use();
  return ui;
}

for (const action of ["detach", "reset"]) {
  test("matching saved defaults keep their local route and quality after " + action, async () => {
    const {el, clear, applySettings, submit} = openLocalProject();
    applySettings({
      default_provider:"ollama", source_language:"en", target_language:"fr", quality:"balanced",
      batch_tokens:900, parallel:1, artifact_directory:"/projects/Atlas/reports",
      report_json:true, review_csv:true, review_html:false, ocr_language:"auto", ocr_engine:"auto",
      translator_note_text:"", scene_gap_seconds:2, request_interval:0,
    });
    if (action === "detach") clear();
    else el("resetAdvanced").dispatchEvent({type:"click"});
    const job = await submit();
    assert.equal(job.provider, "ollama");
    assert.equal(job.model, null);
    assert.equal(job.quality, "balanced");
    assert.equal(job.context_memory, "smart");
    assert.equal(job.batch_tokens, 900);
    assert.equal(job.qa_mode, "normal");
    assert.equal(job.source_language, "en");
    assert.deepEqual(job.target_languages, ["fr"]);
    assert.equal(job.review_csv, true);
    assert.equal(job.artifact_directory, "/projects/Atlas/reports");
    assert.equal(job.context, "");
    assert.equal(job.translation_memory, null);
  });
}

test("a manual quality selection keeps all preset values together after detach", async () => {
  const {el, clear, submit} = openLocalProject();
  el("qualitySelect").value = "refined";
  el("qualitySelect").dispatchEvent({type:"change"});
  clear();
  const job = await submit();
  assert.equal(job.quality, "refined");
  assert.equal(job.batch_tokens, 600);
  assert.equal(job.qa_mode, "pro");
  assert.equal(job.context_memory, "smart");
  assert.equal(job.provider, "openrouter");
  assert.equal(job.model, "vendor/previous");
});

test("switching without Use removes old paths and applying the next project does not retain them", async () => {
  const {open, use, clear, submit} = page();
  const before = await submit();
  open("Atlas");
  use();
  open("Beacon");
  assert.deepEqual(await submit(), {...before, project_path:"/projects/Beacon"});
  use();
  const applied = await submit();
  assert.equal(applied.context, "Private Beacon");
  assert.equal(applied.glossary, "Beacon/terms.json");
  assert.equal(applied.translation_memory, "Beacon/memory.sqlite");
  assert.equal(applied.show_name, "Beacon");
  open("Atlas");
  use();
  clear();
  assert.deepEqual(await submit(), before);
});

test("manual values, explicit clears and the matching model route survive a switch or deletion", async () => {
  for (const action of ["switch", "delete", "detach"]) {
    const {el, open, use, clear, submit} = page();
    el("glossaryPath").value = "/previous/terms.json";
    open("Atlas");
    use();
    el("contextText").value = "Current job only";
    el("glossaryPath").value = "";
    el("translationMemory").value = "/standalone/manual.sqlite";
    el("artifactDirectory").value = "/standalone/manual";
    el("modelInput").value = "vendor/manual";
    el("reviewCsv").checked = false;
    if (action === "switch") open("Beacon");
    else if (action === "detach") clear();
    else { open("Atlas", "deleted"); use(); }
    const job = await submit();
    assert.equal(job.project_path, action === "switch" ? "/projects/Beacon" : null);
    assert.equal(job.show_name, "");
    assert.equal(job.context, "Current job only");
    assert.equal(job.glossary, null);
    assert.equal(job.translation_memory, "/standalone/manual.sqlite");
    assert.equal(job.artifact_directory, "/standalone/manual");
    assert.equal(job.provider, "openrouter");
    assert.equal(job.model, "vendor/manual");
    assert.equal(job.review_csv, false);
    assert.doesNotMatch(JSON.stringify(job), /Atlas/);
  }
});
