"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));
const paths = ["#reviewSource", "#reviewOutput", "#reviewCsvPath", "#reviewMemoryPath"];

function page() {
  const elements = new Map(), pending = [], calls = [], answers = [];
  const cue = {dataset:{reviewEdit:"1"}, value:"My edit"};
  function el(id) {
    if (!elements.has(id)) elements.set(id, {
      value:"", dataset:{}, checked:false, options:[], click(){}, replaceChildren(){},
      addEventListener(type, fn) { this[type] = fn; },
    });
    return elements.get(id);
  }
  const context = vm.createContext({
    window:{addEventListener(){}, dispatchEvent(){}, confirm:()=>answers.shift() ?? false},
    HTMLSelectElement:class {}, MutationObserver:class {observe(){}}, CustomEvent:class {},
    document:{
      querySelector:el, addEventListener(){}, documentElement:{lang:"en"},
      querySelectorAll:s => s === "[data-review-edit]" ? [cue] : [],
    },
    localStorage:{getItem:()=>null}, cue,
    request(url, options) {
      const payload = options.body && JSON.parse(options.body);
      calls.push({url, payload, method:options.method});
      if (url !== "/api/review/open") return Promise.resolve({path:"copy.srt"});
      return new Promise((resolve, reject) => pending.push({
        payload, reject, reply(id) {
          resolve({review_id:id, data:{output:payload.output_path, rows:[{id:"1", translated:"Text " + id}]}});
        },
      }));
    },
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  run('activeReviewId = "A"; reviewSaved = reviewBaseline = {"1":"Text A"};' +
    'showView = () => {}; jsonRequest = request;' +
    'renderReview = data => {reviewData = data; cue.value = data.rows[0].translated;};' +
    'window.nyxEncodingChoices = (id, previews, choose) => {window.retry = choose;};');
  run(source.slice(source.indexOf('  $("#jobsList").addEventListener("click"'),
    source.indexOf('  $("#jobsList").addEventListener("change"')));
  paths.forEach((id, i) => { el(id).value = ["A.en.srt","A.fr.srt","A.csv","A.sqlite"][i]; });
  function job(id) {
    const dataset = {reviewSource:id + ".en.srt", reviewOutput:id + ".fr.srt"};
    el("#jobsList").click({target:{closest:s => s === "[data-review-output]" ? {dataset} : null}});
  }
  const state = () => [run("activeReviewId"), cue.value, ...paths.map(id => el(id).value)];
  return {job, state, run, cue, el, calls, pending, answers};
}

test("cancelling or failing a Jobs switch leaves the prior pair, attachments and editable session intact", async () => {
  const {job, state, run, calls, pending, answers} = page();
  const original = state();
  job("B");
  assert.deepEqual(state(), original);
  assert.equal(calls.length, 0);
  answers.push(true);
  job("B");
  assert.deepEqual(state(), original);
  pending[0].reject(Error("missing subtitle"));
  await tick();
  assert.deepEqual(state(), original);
  await run("saveReview()");
  assert.equal(calls.at(-1).url, "/api/review/A/save");
  assert.deepEqual(calls.at(-1).payload.edits, {"1":"My edit"});
});

test("Jobs switches send only the chosen pair, including an encoding retry, then save the new edit", async () => {
  const {job, state, run, cue, calls, pending, answers} = page();
  answers.push(true, true);
  job("B");
  pending[0].reject(Object.assign(Error("encoding"), {previews:[{}]}));
  await tick();
  run('window.retry("windows-1252")');
  for (const {payload} of pending) {
    assert.equal(payload.source_path, "B.en.srt");
    assert.equal(payload.output_path, "B.fr.srt");
    assert.equal(payload.review_csv, null);
    assert.equal(payload.memory_path, null);
  }
  assert.equal(pending[1].payload.input_encoding, "windows-1252");
  pending[1].reply("B");
  await tick();
  assert.deepEqual(state(), ["B","Text B","B.en.srt","B.fr.srt","",""]);
  job("C");
  pending[2].reply("C");
  await tick();
  assert.deepEqual(state(), ["C","Text C","C.en.srt","C.fr.srt","",""]);
  cue.value = "Final edit";
  await run("saveReview()");
  assert.equal(calls.at(-1).url, "/api/review/C/save");
  assert.deepEqual(calls.at(-1).payload.edits, {"1":"Final edit"});
});

test("a delayed Jobs response cannot overwrite newer paths, typing or an explicit manual open", async () => {
  const {job, state, run, cue, el, calls, pending, answers} = page();
  answers.push(true, true, true, true);
  job("B");
  el("#reviewCsvPath").value = "selected.csv";
  pending[0].reply("B");
  await tick();
  assert.deepEqual(state(), ["A","My edit","A.en.srt","A.fr.srt","selected.csv","A.sqlite"]);
  job("C");
  cue.value = "Newer typing";
  pending[1].reply("C");
  await tick();
  assert.equal(cue.value, "Newer typing");
  job("D");
  const manual = run("loadReview()");
  assert.equal(pending[3].payload.review_csv, "selected.csv");
  assert.equal(pending[3].payload.memory_path, "A.sqlite");
  pending[3].reply("manual");
  await manual;
  pending[2].reply("D");
  await tick();
  assert.deepEqual(state(), ["manual","Text manual","A.en.srt","A.fr.srt","selected.csv","A.sqlite"]);
  assert.deepEqual(calls.filter(c=>c.method === "DELETE").map(c=>c.url),
    ["/api/review/B","/api/review/C","/api/review/D"]);
});

test("cancelling an encoding retry leaves the same choice usable and keeps the original session", async () => {
  const {job, state, run, pending, answers} = page();
  answers.push(true, false, true);
  const original = state();
  job("B");
  pending[0].reject(Object.assign(Error("encoding"), {previews:[{}]}));
  await tick();
  run('const pickAgain = () => {const pick = window.retry; window.retry = undefined; pick("windows-1252");};pickAgain()');
  await tick();
  assert.equal(pending.length,1);
  assert.deepEqual(state(),original);
  run('pickAgain()');
  pending[1].reply("B");
  await tick();
  assert.equal(state()[0],"B");
});

test("cancelling a second switch keeps the first confirmed open active", async () => {
  const {job, state, pending, answers} = page();
  answers.push(true, false);
  job("B");
  job("C");
  assert.equal(pending.length,1);
  pending[0].reply("B");
  await tick();
  assert.equal(state()[0],"B");
});
