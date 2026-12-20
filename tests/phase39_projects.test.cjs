const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8");
const rate = source.slice(source.indexOf("async function rateComparison("), source.indexOf("function showView("));

test("comparison winner uses committed project defaults and cannot edit a newly opened project", async () => {
  const defaults = {provider:"openrouter", model:null, quality:"refined"};
  const context = {
    activeProject:{path:"first", defaults:{provider:"ollama", model:"local"}},
    jsonRequest:async () => ({ok:true, defaults}),
    renderProject(project) { context.activeProject = project; },
    toast() {}, msg:key=>key, isolate:String,
  };
  vm.runInNewContext(rate, context);
  await context.rateComparison("test", "openrouter", 5, true);
  assert.deepEqual(context.activeProject.defaults, defaults);
  const second = {path:"second", defaults:{provider:"free"}};
  const pending = context.rateComparison("test", "ollama", 5, true);
  context.activeProject = second;
  await pending;
  assert.equal(context.activeProject, second);
  assert.equal(second.defaults.provider, "free");
});
