const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const base = __dirname + "/../nyx_ai_translator/gui/static/";
for (const language of ["en", "ar"]) {
  const strings = JSON.parse(fs.readFileSync(base + "locales/" + language + ".json", "utf8")).strings;
  function translate(key) {
    assert.ok(strings[key]);
    return strings[key];
  }
  function load(file, name) {
    const src = fs.readFileSync(base + file, "utf8");
    const start = src.indexOf("function " + name + "(");
    assert.ok(start >= 0);
    return vm.runInNewContext("(" + src.slice(start, src.indexOf("\n}", start) + 2) + ")", {tr:translate, t:translate});
  }
  test(language + " keeps the copy visible on history failure", () => {
    const status = load("nyx.js", "consistencySaveStatus");
    const normal = status({path:"copy.srt"});
    assert.match(normal, /copy\.srt/);
    assert.ok(status({path:"copy.srt", history_pending:true}).length > normal.length);
  });
  test(language + " distinguishes successful save with remaining draft", () => {
    const status = load("playback-review.js", "savedDraftStatus");
    assert.equal(status("copy", {}), "copy");
    assert.match(status("copy", {draft_warning:true}), /^copy .+/);
  });
}
