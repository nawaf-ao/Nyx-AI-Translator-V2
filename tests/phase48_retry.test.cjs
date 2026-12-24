"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = new vm.Script(fs.readFileSync(__dirname + "/../nyx_ai_translator/gui/static/nyx.js", "utf8"));
const parent = {id:"row", state:"failed", summary:{input_mode:"folder"}, batch_results:[
  {status:"completed", input_path:"one.srt"},
  {status:"failed", input_path:"two.srt"},
  {status:"needs-ocr", input_path:"three.sup"},
]};
const other = {id:"other", state:"failed", summary:{}};
const completed = {id:"row", state:"completed", summary:{}};
const estimate = {id:"row", state:"completed", summary:{estimate_only:true}};

// Use the buttons emitted by renderJobs, including after a full page replacement.
// Keep the controls alive between redraws to check in-place updates independently.
function page() {
  let now = 0, buttons = [];
  const elements = new Map(), calls = [], timers = new Map(), checked = [];
  function el(id) {
    if (!elements.has(id)) elements.set(id, {
      value:"", inert:false, dataset:{}, options:[], addEventListener(){}, querySelectorAll:()=>[],
      focus(){document.activeElement = this;}, removeAttribute(name){this[name] = false;},
    });
    return elements.get(id);
  }
  const setup = el("#translationSetup"), list = el("#jobsList");
  const document = {
    documentElement:{lang:"en"}, addEventListener(){}, querySelector:el,
    querySelectorAll:selector=>selector === "[data-startup]" ? [setup, ...list.querySelectorAll(selector)] : [],
  };
  const key = name=>name.replace(/-([a-z])/g, (_, c)=>c.toUpperCase());
  list.querySelectorAll = selector => buttons.filter(b => key(selector.slice(6,-1)) in b.dataset);
  Object.defineProperty(list, "innerHTML", {set(html) {
    buttons = [...html.matchAll(/<button\b[^>]*>/g)].map(([tag]) => {
      const dataset = {};
      for (const [,name,value] of tag.matchAll(/ data-([\w-]+)(?:="([^"]*)")?/g)) dataset[key(name)] = value ?? "";
      return {dataset, disabled:/\sdisabled\b/.test(tag), closest:()=>({querySelectorAll:()=>checked}),
        removeAttribute(name){this[name] = false;}, focus(){if (!this.disabled) document.activeElement = this;}};
    });
  }});
  const ctx = vm.createContext({
    document, window:{addEventListener(){}}, localStorage:{getItem(){return null;}, setItem(){}},
    HTMLSelectElement:class {}, MutationObserver:class {observe(){}}, AbortController,
    setTimeout(fn, ms) { timers.set(fn, now + ms); return fn; }, clearTimeout(fn) { timers.delete(fn); },
    fetch(url, options) {
      if (url === "/api/bootstrap" || url === "/api/settings") {
        const data = url === "/api/bootstrap" ? {provider_routes:[{}], quality_defaults:{fast:{}}, parity:{}, requirements:{}}
          : {default_provider:"free", quality:"fast", source_language:"en", target_language:"ar"};
        return Promise.resolve({ok:true, json:async()=>data});
      }
      return new Promise((resolve, reject) => calls.push({
        url, body:options.body && JSON.parse(options.body), reject,
        reply(data, status=200) { resolve({ok:status === 200, status, json:async()=>data}); },
      }));
    },
  });
  el("#providerSelect").value = "free";
  el("#qualitySelect").value = "fast";
  script.runInContext(ctx);
  vm.runInContext("showView = renderJob = pollJob = toast = renderProviders = populateSettings = " +
    "applySettingsToWorkspace = updateNameFallbackWarning = () => {};", ctx);
  function advance(ms) {
    now += ms;
    for (const [fn, due] of timers) if (due <= now) { timers.delete(fn); fn(); }
  }
  function button(action, id="row") {
    const found = buttons.find(({dataset:d}) => action === "retry-selected" ? d.retrySelected === id
      : d.jobAction === action && d.jobId === id);
    assert.ok(found, id + " " + action);
    return found;
  }
  function select(path) {
    checked.length = 0;
    if (path) checked.push({dataset:{retryPath:path}});
    return ctx.retrySelectedBatch(button("retry-selected"));
  }
  return {button, calls, advance, document, select, setup, render:ctx.renderJobs, post:ctx.postJobAction, startup:ctx.loadBootstrap};
}

test("pending and successful selections lock both buttons until 700 ms after success, without resending", async () => {
  const {button, calls, advance, document, select, render, post} = page();
  render([parent, other]);
  await select();
  assert.equal(calls.length, 0);
  const selected = button("retry-selected");
  selected.focus();
  const first = select("two.srt");
  assert.equal(selected.disabled, true);
  assert.equal(button("retry").disabled, true);
  assert.equal(button("retry", "other").disabled, false);
  advance(1200);
  render([]);
  render([parent, other]);
  assert.notEqual(button("retry-selected"), selected);
  assert.equal(button("retry-selected").disabled, true);
  assert.equal(button("retry").disabled, true);
  // Direct invocation bypasses native disabled behavior.
  await select("three.sup");
  await post("row", "retry");
  await post("row", "run-again");
  assert.equal(calls.length, 1);
  calls[0].reply({id:"child"});
  await first;
  advance(699);
  await select("three.sup");
  assert.equal(button("retry-selected").disabled, true);
  assert.equal(calls.length, 1);
  const replacement = button("retry-selected"), neighbor = button("retry", "other");
  neighbor.focus();
  advance(1);
  assert.equal(calls.length, 1);
  assert.equal(button("retry-selected"), replacement);
  assert.equal(replacement.disabled, false);
  assert.equal(button("retry").disabled, false);
  assert.equal(document.activeElement, neighbor);
  replacement.focus();
  assert.equal(document.activeElement, replacement);
  const second = select("three.sup");
  assert.deepEqual(calls.map(c=>[c.url,c.body]), [
    ["/api/jobs/row/retry-selected", {paths:["two.srt"]}],
    ["/api/jobs/row/retry-selected", {paths:["three.sup"]}],
  ]);
  calls[1].reply({error:"stale selection"}, 400);
  await second;
  assert.equal(replacement.disabled, false);
  assert.equal(button("retry").disabled, false);
});

test("Run again guards the same parent, leaving estimates, other jobs and unrelated actions independent", async () => {
  const {button, calls, advance, render, post} = page();
  render([completed, other]);
  const first = post("row", "run-again");
  assert.equal(button("run-again").disabled, true);
  const second = post("other", "retry");
  assert.equal(button("retry","other").disabled, true);
  render([parent, other]);
  assert.equal(button("retry").disabled, true);
  assert.equal(button("retry-selected").disabled, true);
  render([{...other, id:"row", state:"paused"}, other]);
  assert.equal(button("continue").disabled, false);
  assert.equal(button("stop").disabled, false);
  render([estimate, other]);
  assert.equal(button("retry").disabled, false);
  const repeat = post("row", "retry");
  assert.equal(calls.length, 3);
  calls[2].reply({id:"quote"});
  await repeat;
  render([completed, other]);
  assert.equal(button("run-again").disabled, true);
  calls[0].reject(new Error("reply lost"));
  await assert.rejects(first, /reply lost/);
  assert.equal(button("run-again").disabled, true);
  assert.equal(button("retry","other").disabled, true);
  calls[1].reply({id:"accepted"});
  await second;
  render([]);
  advance(1000);
  render([completed, other]);
  assert.equal(button("run-again").disabled, true);
  assert.equal(button("retry","other").disabled, false);
  await post("row", "run-again");
  assert.equal(calls.length, 3);
});

for (const startupFirst of [true, false]) {
  test((startupFirst ? "startup" : "submission") + " unlock cannot cancel the other restriction", async () => {
    const {button, calls, advance, render, post, setup, startup} = page();
    render([parent, other]);
    const pending = post("row", "retry");
    setup.inert = true;
    render([parent, other]);
    const retry = button("retry"), selected = button("retry-selected");
    assert.equal(retry.disabled, true);
    assert.equal(selected.disabled, true);
    calls[0].reply({id:"child"});
    await pending;
    if (startupFirst) await startup();
    else advance(700);
    assert.equal(retry.disabled, true);
    assert.equal(selected.disabled, true);
    assert.equal(button("retry","other").disabled, !startupFirst);
    await post("row", "retry");
    assert.equal(calls.length, 1);
    if (startupFirst) advance(700);
    else await startup();
    assert.equal(setup.inert, false);
    assert.equal(retry.disabled, false);
    assert.equal(selected.disabled, false);
    assert.equal(calls.length, 1);
  });
}
