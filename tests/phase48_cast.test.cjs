"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = new vm.Script(fs.readFileSync(__dirname + "/../nyx_ai_translator/gui/static/nyx.js", "utf8"));
const cast = "/api/projects/cast", draft = "/api/cast-draft";
const saved = {sheet:{cast:[{name:"ليلى", aliases:["Léa", "ليلو"]}]}};
const generated = {sheet:{cast:[{name:"René", aliases:[]}]}, with_gender:0};
const project = (path, notes = "") => ({path, name:path, defaults:{provider:"auto"}, status:"active", notes});
const tick = () => new Promise(resolve => setImmediate(resolve));

// Run the page handlers with coalesced <details> toggles and independently releasable HTTP replies.
function page(open = true) {
  const elements = new Map(), ready = [], calls = [], prompts = [], answers = [];
  function el(id) {
    if (!elements.has(id)) {
      const listeners = {};
      elements.set(id, {
        id, dataset:{}, value:"", textContent:"", checked:false, disabled:false, options:[], selectedOptions:[],
        querySelector:el, querySelectorAll:()=>[], replaceChildren(){}, setAttribute(){}, focus(){},
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        select(){}, classList:{toggle(){}}, showModal(){ this.open = true; }, close(){ this.open = false; },
        fire(type, target = this) { for (const fn of listeners[type] || []) fn({type, target, preventDefault(){}}); },
      });
    }
    return elements.get(id);
  }
  const manager = el("castManager"), sheet = el("castSheet"), save = el("castSave"), status = el("castStatus");
  let queued = false;
  Object.defineProperty(manager, "open", {
    get() { return open; },
    set(value) { if (value !== open) queued = true; open = value; },
  });
  function flush() {
    if (!queued) return;
    queued = false;
    manager.fire("toggle");
  }
  function toggle() { manager.open = !manager.open; flush(); }
  el("errorSummary").hidden = true;
  el("castDraftLocalOnly").checked = true;
  el("castDraftInput").value = "sample.srt";
  const context = vm.createContext({
    window:{addEventListener(){}, confirm(message){ prompts.push(message); return answers.shift() ?? false; }},
    HTMLSelectElement:class {}, MutationObserver:class {observe(){}},
    CustomEvent:class {}, Option:class {}, localStorage:{getItem:()=>null, setItem(){}},
    document:{
      documentElement:{lang:"en"}, getElementById:el, querySelector:s=>el(s.replace(/^#/, "")),
      querySelectorAll:()=>[], dispatchEvent(){},
      addEventListener(type, fn) { if (type === "DOMContentLoaded") ready.push(fn); },
    },
    fetch(url, options) {
      return new Promise(resolve => calls.push({
        url, body:options.body && JSON.parse(options.body),
        async reply(data, status = 200) {
          resolve({ok:status === 200, status, json:async()=>data});
          await tick();
        },
      }));
    },
  });
  script.runInContext(context);
  vm.runInContext(`
    initializeLocalization = () => new Promise(() => {});
    loadBootstrap = loadTerminology = loadConsistency = loadComparisons = scheduleEstimate = toast = () => {};
  `, context);
  ready[0]();
  function show(path, notes = "") {
    context.renderProject(project(path, notes));
  }
  function click(id) { el(id).fire("click"); }
  function openPath(path) { el("projectOpenPath").value = path; click("openProjectButton"); }
  function recent(path) { el("recentProjects").fire("click", {closest:()=>({dataset:{openProject:path}})}); }
  function edit(value) { sheet.value = value; sheet.fire("input"); }
  return {answers, calls, click, edit, el, flush, manager, openPath, prompts, recent, save, sheet, show, status, toggle};
}

test("open project, switch and reopen read one sheet each, while settings redraw preserves approval", async () => {
  const {show, calls, sheet, el, save, edit, click, toggle} = page();
  show("one");
  assert.deepEqual(calls.map(c=>[c.url,c.body]), [[cast,{project_path:"one"}]]);
  await calls[0].reply(saved);
  assert.deepEqual(JSON.parse(sheet.value), saved.sheet);
  edit("[]");
  click("castPreview");
  await calls[1].reply({approval:"clear", changes:{removed:1}});
  show("one", "updated");
  assert.equal(el("editProjectNotes").value, "updated");
  assert.equal(calls.length, 2);
  assert.equal(sheet.value, "[]");
  assert.equal(save.disabled, false);
  edit("[] ");
  assert.equal(save.disabled, true);
  click("castSave");
  assert.equal(calls.length, 2);
  show("two");
  assert.equal(sheet.value, "");
  assert.deepEqual(calls[2].body, {project_path:"two"});
  await calls[2].reply({sheet:{cast:[]}});
  assert.deepEqual(JSON.parse(sheet.value), {cast:[]});
  toggle();
  toggle();
  assert.deepEqual(calls.slice(3).map(c=>c.body), [{project_path:"two"}]);
});

test("queued open uses only the latest project and never supersedes typing", async () => {
  const {show, flush, calls, sheet, edit, toggle} = page(false);
  show("one");
  assert.equal(calls.length, 0);
  show("two");
  flush();
  assert.deepEqual(calls.map(c=>c.body), [{project_path:"two"}]);
  edit("typing");
  await calls[0].reply(saved);
  assert.equal(sheet.value, "typing");
  toggle();
  show("three");
  edit("newer edit");
  flush();
  assert.equal(calls.length, 1);
  assert.equal(sheet.value, "newer edit");
});

test("A-B-A invalidates old approval and ignores late reads and import errors, including global errors", async () => {
  const {show, flush, calls, sheet, edit, click, save, el, status} = page(false);
  show("A");
  flush();
  edit("[]");
  click("castPreview");
  await calls[1].reply({approval:"old"});
  show("B");
  el("castFile").value = "list.json";
  click("castLoad");
  const imported = calls.at(-1);
  show("A");
  click("castSave"); // Even a synthetic click must not use A's old token.
  assert.deepEqual(calls.map(c=>c.body), [
    {project_path:"A"}, {project_path:"A", sheet:[]}, {project_path:"B"},
    {project_path:"B", cast_import_path:"list.json"}, {project_path:"A"},
  ]);
  assert.equal(save.disabled, true);
  assert.equal(el("castFile").value, "");
  await calls[4].reply(generated);
  click("castPreview");
  await calls[5].reply({approval:"current", changes:{added:1}});
  const message = status.textContent;
  await imported.reply({error:"old import"}, 400);
  await calls[2].reply({error:"old read"}, 400);
  await calls[0].reply(saved);
  assert.equal(el("errorSummary").hidden, true);
  assert.deepEqual(JSON.parse(sheet.value), generated.sheet);
  assert.equal(status.textContent, message);
  assert.equal(save.disabled, false);
  click("castSave");
  assert.deepEqual(calls[6].body, {project_path:"A", sheet:generated.sheet, approval:"current"});
  assert.equal(calls.length, 7);
});

test("current local read and preview failures are visible, reopening recovers without writing", async () => {
  const {show, flush, calls, toggle, sheet, status, click, save} = page(false);
  show("one");
  flush();
  await calls[0].reply({error:"unavailable"}, 400);
  assert.equal(status.textContent, "unavailable");
  assert.equal(sheet.value, "");
  toggle();
  toggle();
  await calls[1].reply(saved);
  assert.equal(status.textContent, "");
  assert.deepEqual(JSON.parse(sheet.value), saved.sheet);
  click("castPreview");
  await calls[2].reply({error:"rejected"}, 400);
  assert.equal(status.textContent, "rejected");
  assert.equal(save.disabled, true);
  assert.equal(calls.length, 3);
});

for (const local of [true, false]) {
  test((local ? "local" : "simulated AI") + " draft opens a collapsed editor without starting a competing read", async () => {
    const {show, flush, calls, toggle, manager, sheet, click, save, el} = page(false);
    show("one");
    flush();
    await calls[0].reply(saved);
    toggle();
    el("castDraftLocalOnly").checked = local;
    el("castDraftConfirm").checked = !local;
    click("castDraftButton");
    assert.equal(calls[1].body.local_only, local);
    assert.equal(calls[1].body.confirm_request, !local);
    await calls[1].reply(generated);
    flush();
    assert.equal(manager.open, true);
    assert.deepEqual(calls.map(c=>c.url), [cast, draft]);
    assert.deepEqual(JSON.parse(sheet.value), generated.sheet.cast);
    assert.equal(save.disabled, true);
    toggle();
    toggle();
    assert.equal(calls.length, 2);
    assert.deepEqual(JSON.parse(sheet.value), generated.sheet.cast);
  });
}

test("a delayed user-open read cannot replace a draft, even if opened during generation", async () => {
  for (const draftFirst of [false, true]) {
    const {show, flush, calls, toggle, sheet, click, save, status} = page(false);
    show("one");
    flush();
    await calls[0].reply(saved);
    toggle();
    if (draftFirst) click("castDraftButton");
    toggle();
    if (!draftFirst) click("castDraftButton");
    const pending = calls.slice(1);
    assert.deepEqual(pending.map(c=>c.url), draftFirst ? [draft,cast] : [cast,draft]);
    await pending.find(c=>c.url === draft).reply(generated);
    await pending.find(c=>c.url === cast).reply(saved);
    assert.deepEqual(JSON.parse(sheet.value), generated.sheet.cast);
    assert.equal(status.textContent, "");
    assert.equal(save.disabled, true);
    assert.equal(calls.length, 3);
  }
});

test("clearing the workspace project still allows a standalone draft, but no project operations", async () => {
  const {answers, show, flush, calls, sheet, click, el, save, status} = page(false);
  show("one");
  flush();
  await calls[0].reply(saved);
  click("castPreview");
  await calls[1].reply({approval:"old"});
  assert.equal(save.disabled, false);
  click("clearActiveProject");
  assert.equal(save.disabled, true);
  click("castSave");
  click("castDraftButton");
  assert.deepEqual(calls.map(c=>c.url), [cast, cast, draft]);
  assert.equal(calls[2].body.local_only, true);
  assert.equal("project_path" in calls[2].body, false);
  await calls[2].reply(generated);
  assert.deepEqual(JSON.parse(sheet.value), generated.sheet.cast);
  assert.equal(el("castDraftResult").dataset.tone, "ok");
  for (const id of ["castPreview", "castLoad"]) {
    status.textContent = "";
    click(id);
    assert.equal(status.textContent, "Open a project folder");
    assert.equal(save.disabled, true);
  }
  assert.equal(calls.length, 3);
  answers.push(true);
  click("castDraftButton");
  show("two");
  await calls[4].reply(saved);
  await calls[3].reply(generated);
  assert.deepEqual(JSON.parse(sheet.value), saved.sheet);
  assert.equal(el("castDraftResult").textContent, "");
});

test("a pending draft cannot overwrite a later edit or populate another project, even after returning", async () => {
  for (const action of ["edit", "switch", "return"]) {
    const {show, flush, calls, sheet, edit, click, el} = page(false);
    show("one");
    flush();
    await calls[0].reply(saved);
    click("castDraftButton");
    if (action === "edit") edit("typing");
    else show("two");
    if (action === "return") show("one");
    const before = sheet.value;
    await calls[1].reply(generated);
    assert.equal(sheet.value, before, action);
    assert.equal(el("castDraftButton").disabled, false);
    assert.equal(el("castDraftResult").textContent, "");
  }
});

test("Cancel returns to the standalone draft, a failed open preserves it and accepting loads once", async () => {
  const {answers, calls, click, el, openPath, prompts, recent, sheet, show} = page();
  show("first");
  await calls[0].reply(saved);
  click("clearActiveProject");
  click("castDraftButton");
  await calls[1].reply(generated);
  const text = sheet.value, result = el("castDraftResult").textContent;
  click("allProjectsButton");
  assert.equal(el("projectDashboard").hidden, true);
  recent("next");
  assert.equal(prompts.length, 1);
  assert.match(prompts[0], /unsaved cast draft/i);
  assert.equal(calls.length, 2);
  assert.equal(el("activeProjectPath").value, "");
  assert.equal(el("projectDashboard").hidden, false);
  assert.equal(sheet.value, text);
  assert.equal(el("castDraftResult").textContent, result);

  answers.push(true, false, true);
  openPath("missing");
  await calls[2].reply({error:"missing"}, 400);
  openPath("next");
  assert.equal(prompts.length, 3);
  assert.equal(calls.length, 3);
  assert.equal(sheet.value, text);
  recent("next");
  assert.equal(sheet.value, text);
  await calls[3].reply(project("next"));
  assert.equal(prompts.length, 4);
  assert.deepEqual(calls.slice(3).map(c=>[c.url,c.body]), [
    ["/api/projects/open", {path:"next"}], [cast, {project_path:"next"}], ["/api/projects", undefined],
  ]);
  await calls[4].reply(saved);
  assert.deepEqual(JSON.parse(sheet.value), saved.sheet);
  assert.equal(el("castDraftResult").textContent, "");
});

test("a preview survives reopening, same-project refresh and cancelled replacements until Apply", async () => {
  const {calls, click, edit, el, openPath, prompts, save, sheet, show, status, toggle} = page();
  show("one");
  await calls[0].reply(saved);
  const text = ' [ {"name":"Éva"} ] ';
  edit(text);
  click("castPreview");
  await calls[1].reply({approval:"keep", changes:{added:1}});
  const message = status.textContent;
  toggle();
  toggle();
  openPath(" one ");
  assert.equal(prompts.length, 0);
  await calls[2].reply(project("one"));
  await calls[3].reply({projects:[]});
  el("castFile").value = "replacement.json";
  el("castDraftLocalOnly").checked = false;
  el("castDraftConfirm").checked = true;
  click("castLoad");
  click("castDraftButton");
  el("projectCreateForm").fire("submit");
  openPath("other");
  assert.equal(prompts.length, 4);
  assert.equal(calls.length, 4);
  assert.equal(el("activeProjectPath").value, "one");
  assert.equal(el("castFile").value, "replacement.json");
  assert.equal(sheet.value, text);
  assert.equal(status.textContent, message);
  assert.equal(save.disabled, false);
  click("castSave");
  assert.deepEqual(calls[4].body, {project_path:"one", sheet:JSON.parse(text), approval:"keep"});
  await calls[4].reply({saved:true});
  openPath("other");
  assert.equal(prompts.length, 4);
  assert.equal(calls[5].url, "/api/projects/open");
});

test("restoring the loaded text is clean unless Apply may have changed the saved cast", async () => {
  for (const apply of [false, true]) {
    const {calls, click, edit, el, openPath, prompts, sheet, show} = page();
    show("one");
    await calls[0].reply(saved);
    const original = sheet.value;
    edit("[]");
    click("castPreview");
    await calls[1].reply({approval:"clear"});
    if (apply) click("castSave");
    edit(original);
    if (apply) await calls[2].reply({saved:true});
    openPath("other");
    assert.equal(prompts.length, apply ? 1 : 0);
    assert.equal(calls.length, 3);
    assert.equal(calls[2].url, apply ? cast : "/api/projects/open");
    assert.equal(el("activeProjectPath").value, "one");
    assert.equal(sheet.value, original);
  }
});

for (const action of ["create", "duplicate", "relocate"]) {
  test(action + " asks before sending the request when the editor has a file import", async () => {
    const {answers, calls, click, el, prompts, sheet, show} = page();
    show("/work/one");
    await calls[0].reply(saved);
    el("castFile").value = "import.json";
    click("castLoad");
    await calls[1].reply(generated);
    function submit() {
      if (action === "create") return el("projectCreateForm").fire("submit");
      if (!el("projectLifecycleDialog").open) click(action + "Project");
      el("projectLifecycleDialogInput").value = "destination";
      el("projectLifecycleDialogForm").fire("submit");
    }
    submit();
    assert.equal(prompts.length, 1);
    assert.equal(calls.length, 2);
    assert.deepEqual(JSON.parse(sheet.value), generated.sheet);
    assert.equal(el("activeProjectPath").value, "/work/one");
    answers.push(true);
    submit();
    assert.equal(calls[2].url, action === "create" ? "/api/projects" : "/api/projects/lifecycle");
    if (action !== "create") assert.equal(calls[2].body.action, action);
    await calls[2].reply(project("/new/two"));
    assert.equal(prompts.length, 2);
    assert.deepEqual(calls.slice(3).map(c=>c.url), [cast, "/api/projects"]);
    assert.deepEqual(calls[3].body, {project_path:"/new/two"});
  });
}

test("an open in flight has no consent for newer text or a newly completed draft", async () => {
  for (const manual of [true, false]) {
    const {answers, calls, click, edit, el, openPath, sheet, show} = page();
    show("one");
    await calls[0].reply(saved);
    if (manual) {
      edit("first edit");
      answers.push(true);
    } else click("castDraftButton");
    openPath("two");
    const pending = calls.at(-1);
    assert.equal(pending.url, "/api/projects/open");
    if (manual) edit("new edit");
    else await calls[1].reply(generated);
    const text = sheet.value, count = calls.length;
    await pending.reply(project("two"));
    assert.equal(sheet.value, text);
    assert.equal(el("activeProjectPath").value, "one");
    assert.equal(calls.length, count);
  }
});

test("a superseded open cannot replace the newest project or consume its draft", async () => {
  for (const dirty of [false, true]) {
    const {calls, edit, el, openPath, prompts, recent, sheet, show} = page();
    show("start");
    await calls[0].reply(saved);
    openPath("slow");
    recent("latest");
    assert.equal(prompts.length, 0);
    await calls[2].reply(project("latest"));
    await calls[3].reply(generated);
    if (dirty) edit("draft for latest");
    const text = sheet.value;
    await calls[1].reply(project("slow"));
    assert.equal(calls.length, 5);
    assert.equal(el("activeProjectPath").value, "latest");
    assert.equal(sheet.value, text);
    assert.equal(prompts.length, 0);
  }
});

test("a completed relocation updates the path but preserves edits made after confirmation", async () => {
  const {answers, calls, click, edit, el, openPath, prompts, save, sheet, show} = page();
  show("/old/one");
  await calls[0].reply(saved);
  edit("draft before move");
  answers.push(true);
  click("relocateProject");
  el("projectLifecycleDialogInput").value = "/new";
  el("projectLifecycleDialogForm").fire("submit");
  assert.equal(calls[1].body.action, "relocate");
  edit("[]");
  click("castPreview");
  await calls[2].reply({approval:"old-path"});
  assert.equal(save.disabled, false);
  await calls[1].reply(project("/new/one"));
  assert.equal(el("activeProjectPath").value, "/new/one");
  assert.equal(sheet.value, "[]");
  assert.equal(save.disabled, true);
  openPath("other");
  assert.equal(prompts.length, 2);
  assert.deepEqual(calls.map(c=>c.url), [cast, "/api/projects/lifecycle", cast, "/api/projects"]);
});
