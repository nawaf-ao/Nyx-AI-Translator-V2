const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const path = require("node:path");

function helper(file, name, end, ctx) {
  const source = fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static", file), "utf8");
  const start = source.indexOf(name);
  const stop = source.indexOf(end, start);
  assert.ok(start >= 0 && stop > start);
  return vm.runInNewContext("(" + source.slice(start, stop).trim() + ")", ctx);
}

test("interrupted cleanup requires confirmation and sends the observed revision", async () => {
  let confirmed = false;
  const requests = [];
  const cleanup = helper("nyx.js", "async function cleanupDataCategory", "async function exportTransferableSettings", {
    window: {confirm(prompt) { assert.match(prompt, /Drafts/); return confirmed; }},
    jsonRequest(url, options) { requests.push(JSON.parse(options.body)); return {status:"partial", note:"kept"}; },
    t: x => x, $: () => ({}), loadDataInventory() {},
  });
  await cleanup("abandoned-workspaces", "version");
  assert.equal(requests.length, 0);
  confirmed = true;
  await cleanup("abandoned-workspaces", "version");
  assert.deepEqual(requests, [{category:"abandoned-workspaces", confirmed:true, revision:"version"}]);
});

test("draft controls require an explicit choice and confirm the specific discard", async () => {
  let confirmed = false;
  const requests = [];
  const buttons = [];
  const render = helper("playback-review.js", "function playbackDraftControls", "function syncHistoryButtons", {
    byId: () => ({querySelector() {}, append() {}}),
    document: {createElement() { return {append(button) { buttons.push(button); },
      addEventListener(event, callback) { this.click = callback; }}; }},
    busy: false, navigatingCue: false, pendingTyping: () => false, editAction: fn => fn(),
    state: {session:{session_id:"s"}, track:{id:"t"}, cueCache:new Map()},
    tr:x => x, window:{confirm:() => confirmed},
    api(url, options) {
      assert.equal(url, "/api/playback/s/tracks/t/draft");
      requests.push(JSON.parse(options.body));
      return {dirty:true};
    },
    loadTrackIndex() {}, renderTrackTabs() {}, refreshRendererContent() {}, updateActiveCue() {},
  });
  render({revision:0, draft_choices:["first","second"].map(id => ({id, revision:2, count:1}))});
  assert.equal(requests.length, 0);
  await buttons[1].click();
  assert.deepEqual(requests, [{id:"second", action:"restore", revision:0}]);
  render({revision:2, draft_id:"second"});
  await buttons[2].click();
  assert.equal(requests.length, 1);
  confirmed = true;
  await buttons[2].click();
  assert.deepEqual(requests[1], {id:"second", action:"discard", revision:2});
});

for (const lang of ["en", "ar"]) {
  test(lang + " cleanup shows preserved counts and review failures have local text", async () => {
    const {strings} = JSON.parse(fs.readFileSync(path.join(__dirname,
      "../nyx_ai_translator/gui/static/locales", lang + ".json"), "utf8"));
    for (const key of ["Choose a new, separate destination for this export.",
      "Review CSV requires a new path separate from inputs, outputs and protected files.",
      "Draft was published but could not be verified. Reopen the track before editing.",
      "select the findings to correct", "stale finding, repeat the audit",
      "preserve presentation controls", "invalid control or subtitle boundary",
      "each correction requires a matching finding", "Storage is busy. Try again when the other operation finishes."]) {
      assert.ok(strings[key]);
      if (lang === "ar") assert.match(strings[key], /[\u0600-\u06ff]/);
    }
    const field = {};
    const ctx = {window:{confirm:()=>true}, $:()=>field, t:k=>strings[k] || k, escapeText:String,
      humanBytes:String, loadDataInventory(){}, jsonRequest:()=>({status:"ok", kept_files:3, removed_files:2})};
    helper("nyx.js", "function renderDataInventory", "async function loadDataInventory", ctx)(
      {entries:[{id:"ocr-cache", kept_files:3, cleanup_allowed:true}]});
    assert.ok(field.innerHTML.includes(strings["Unverified files kept: {count}"].replace("{count}", "3")));
    await helper("nyx.js", "async function cleanupDataCategory", "async function exportTransferableSettings", ctx)(
      "ocr-cache", "current");
    assert.ok(field.textContent.includes(strings["Unverified files preserved: {count}"].replace("{count}", "3")));
  });
}
