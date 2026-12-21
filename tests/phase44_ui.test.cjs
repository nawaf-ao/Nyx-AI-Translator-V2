"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const read = file => fs.readFileSync(__dirname + "/../nyx_ai_translator/gui/static/" + file, "utf8");
const source = read("nyx.js");
const languages = ["en", "ar", "fa", "id", "fr", "vi", "pt-BR", "da", "es", "it"];

function page(saved = "en") {
  const nodes = new Map(), textNodes = [], events = [], requests = [];
  function element(id) {
    if (!nodes.has(id)) nodes.set(id, {
      id, nodeType:1, dataset:{}, value:"", attributes:{}, options:[], closest:()=>null,
      querySelectorAll:()=>[], addEventListener(name, fn) { this[name] = fn; },
      replaceChildren(...items) { this.options = items; },
      getAttribute(name) { return this.attributes[name]; },
      setAttribute(name, value) { this.attributes[name] = value; },
    });
    return nodes.get(id);
  }
  const body = element("body");
  body.querySelectorAll = () => [...nodes.values()];
  const document = {
    body, documentElement:{}, querySelector:element, querySelectorAll:()=>[], addEventListener(){},
    dispatchEvent(event) { events.push(event); },
    createTreeWalker() {
      let i = 0;
      return {nextNode() { return this.currentNode = textNodes[i++]; }};
    },
  };
  const storage = new Map([["nyx.uiLanguage", saved]]);
  const context = vm.createContext({
    document, window:{addEventListener(){}}, HTMLSelectElement:class {},
    Option:class { constructor(text, value) { Object.assign(this, {text,value}); } },
    CustomEvent:class { constructor(type, {detail}) { Object.assign(this, {type, detail}); } },
    MutationObserver:class { constructor(notify) { this.notify = notify; } observe(){} },
    Node:{ELEMENT_NODE:1,TEXT_NODE:3}, NodeFilter:{SHOW_TEXT:4},
    localStorage:{getItem:key=>storage.get(key), setItem:(key,value)=>storage.set(key,value)},
    async fetch(url, options) {
      requests.push({url, options});
      const language = url.split("/").pop().split(".")[0];
      const strings = language === "en" ? {} : {
        Open:language + "-Open", Save:language + "-Save",
        "Complete the existing SubNyx translation job {job}. Do not start another job.":"changed {job}",
      };
      return {ok:true,json:async()=>({schema_version:1, language, strings, direction:"wrong"})};
    },
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  const select = language => run("setUiLanguage(" + JSON.stringify(language) + ")");
  return {context, document, element, textNodes, events, requests, storage, run, select};
}

test("both native pickers use one exact registry, and the handoff and job fields stay invariant", async () => {
  const {document, element, requests, run, storage, select} = page("PT-br");
  element("#sourceLanguage").value = "auto";
  element("#targetLanguage").value = "fr";
  element("#contextText").value = "Save";
  element("#presetName").value = "Open";
  const payload = () => run('JSON.stringify(providerJobOptions(["fr"]))');
  const instruction = () => run('agentInstruction("sample-job")');
  const before = payload(), english = instruction();
  assert.match(english, /^subnyx agent agent-batch --job-id=sample-job$/m);
  assert.match(english, /^subnyx agent submit-agent-batch --job-id=sample-job /m);
  await run("initializeLocalization()");
  assert.equal(document.documentElement.lang, "pt-BR");
  for (const id of ["#uiLanguage", "#uiLanguageToggle"]) {
    const picker = element(id);
    assert.equal(typeof picker.change, "function");
    assert.deepEqual(picker.options.map(option=>option.value), languages);
    for (const option of picker.options) {
      assert.equal(option.lang, option.value);
      assert.equal(option.translate, false);
      assert.equal(option.dir, ["ar","fa"].includes(option.value) ? "rtl" : "ltr");
      assert.ok(option.text.length > 2);
    }
  }
  for (const code of languages) {
    await select(code);
    assert.equal(document.documentElement.dir, ["ar","fa"].includes(code) ? "rtl" : "ltr");
    assert.equal(document.body.dataset.uiLanguage, code);
    const date = run("jobDateFormat()");
    assert.equal(date.resolvedOptions().locale.split("-")[0], code.split("-")[0]);
    assert.equal(date.resolvedOptions().calendar, "gregory");
    assert.match(date.format(new Date(2026, 3, 4, 13, 41)), /13\D+41/);
    assert.equal(element("#uiLanguage").value, code);
    assert.equal(element("#uiLanguageToggle").value, code);
    assert.equal(element("#presetName").value, "Open");
    assert.equal(storage.get("nyx.uiLanguage"), code);
    assert.equal(payload(), before);
    assert.equal(instruction(), english);
  }
  await select("../other");
  assert.equal(document.documentElement.lang, "en");
  assert.deepEqual(requests.map(item=>item.url), ["pt-BR", ...languages, "en"].map(code=>"/static/locales/" + code + ".json"));
  assert.ok(requests.every(({options})=>!options.body && !options.method && options.cache === "no-store"));
});

test("a late success or failure cannot replace a newer choice or persist it", async () => {
  for (const ok of [true, false]) {
    const {context, select, events, storage} = page();
    const fetch = context.fetch;
    let release;
    context.fetch = (...args) => new Promise(resolve => { release = () => resolve(ok ? fetch(...args) : {ok:false}); });
    const first = select("fa");
    context.fetch = fetch;
    await select("fr");
    release();
    assert.equal(await first, false);
    assert.deepEqual(events.map(event=>event.detail.language), ["fr"]);
    assert.equal(storage.get("nyx.uiLanguage"), "fr");
  }
});

test("a temporary language failure keeps the last stored choice", async () => {
  const {context, document, storage, select} = page();
  await select("fa");
  context.fetch = async () => ({ok:false});
  await select("fr");
  assert.equal(document.documentElement.lang, "en");
  assert.equal(storage.get("nyx.uiLanguage"), "fa");
});

test("missing or malformed catalogs and substitutions fall back safely with blocked storage", async () => {
  const {context, document, run, select} = page();
  context.localStorage = null;
  await run("initializeLocalization()");
  const valid = {schema_version:1,language:"pt-BR",strings:{
    Open:"Abrir", Save:"  ", File:42, "{x} {x}":"{x}", "Cue {id}":"Item {num}",
  }};
  for (const payload of [{...valid, language:"pt-br"}, {...valid, schema_version:2}, {...valid, strings:[]}, null]) {
    context.fetch = async () => ({ok:true, json:async()=>payload});
    await select("pt-BR");
    assert.equal(document.documentElement.lang, "en");
  }
  context.fetch = async () => ({ok:true,json:async()=>valid});
  await select("pt-br");
  assert.equal(run('t("Open")'), "Abrir");
  for (const key of ["Missing","Save","File","{x} {x}","Cue {id}","constructor"]) {
    assert.equal(context.window.nyxTranslate(key), key);
  }
});

test("new text and attributes switch from their original key, protecting editor and preview contents", async () => {
  const {element, textNodes, run, select, context} = page();
  await select("fa");
  const parent = element("#dynamic");
  parent.attributes["aria-label"] = "Save";
  const label = {nodeType:3,parentElement:parent,nodeValue:" Open "};
  textNodes.push(label);
  for (const selector of ["[translate='no']", ".cue-text", "#playbackTextOverlay", "textarea", "bdi"]) {
    textNodes.push({nodeType:3,parentElement:{closest:query=>query.includes(selector)},nodeValue:"Save"});
  }
  context.label = label;
  run('dynamicLocaleObserver.notify([{type:"childList",addedNodes:[label]}])');
  assert.equal(label.nodeValue, " fa-Open ");
  for (const language of ["fr", "es", "en"]) {
    await select(language);
    const prefix = language === "en" ? "" : language + "-";
    assert.equal(label.nodeValue, " " + prefix + "Open ");
    assert.equal(parent.attributes["aria-label"], prefix + "Save");
    assert.ok(textNodes.slice(1).every(node=>node.nodeValue === "Save"));
  }
  await select("ar");
  label.nodeValue = "Save";
  parent.attributes["aria-label"] = "Open";
  await select("it");
  assert.equal(label.nodeValue, "it-Save");
  assert.equal(parent.attributes["aria-label"], "it-Open");
});

test("playback formats translated counts and inserts track labels literally", () => {
  const playback = read("playback-review.js");
  const strings = {
    "{count} subtitle track(s) discovered.":"Pistes : {count}",
    "OCR created {count} editable cue(s).":"OCR : {count}",
    "Recommended {language} track.":"Piste {language}",
  };
  const context = {window:{nyxTranslate:key=>strings[key] || key}};
  vm.runInNewContext(playback.slice(playback.indexOf("const tr ="), playback.indexOf("const ROW_HEIGHT")), context);
  assert.equal(context.runtimeText("12 subtitle track(s) discovered."), "Pistes : 12");
  assert.equal(context.runtimeText("OCR created 81 editable cue(s)."), "OCR : 81");
  assert.equal(context.runtimeText("Recommended $& track: detail"), "Piste $&");
});
