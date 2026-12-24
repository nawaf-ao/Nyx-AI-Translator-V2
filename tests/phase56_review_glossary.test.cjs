"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const script = require("node:fs").readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8");

function page() {
  const nodes = new Map(), calls = [], responses = [], confirmations = [];
  const el = key => {
    if (!nodes.has(key)) nodes.set(key, {dataset:{}, addEventListener(){}, setAttribute(){}, options:[]});
    return nodes.get(key);
  };
  const data = {
    rows:[{id:"2", original:"Other", translated:"other"},
          {id:"1", original:"<Pier>", translated:"unsaved edit"}],
    glossary_revision:"v1", glossary_file:"demo.glossary.json",
    glossary_files:[{name:"demo.glossary.json", modified:"2026-01-02"},
                    {name:"demo.glossary.2.json", modified:"2026-02-03"}],
    glossary_source_language:"en", glossary_target_language:"fr",
    glossary:[
      {source_term:"Pier", status:"proposed", row_id:"local", example_cue_ids:["1"]},
      {source_term:"Pier", status:"approved", row_id:"model", target_language:"es", source_language:"en",
       suggested_target:"<proposed>", target_term:"muelle", example_cue_ids:["404"]},
    ],
  };
  const context = vm.createContext({
    initial:data, HTMLSelectElement:class {}, MutationObserver:class {observe(){}},
    document:{querySelector:el, querySelectorAll:()=>[], addEventListener(){}, documentElement:{lang:"en"}},
    window:{addEventListener(){}, confirm:()=>confirmations.shift()}, localStorage:{getItem:()=>null},
    async request(url, opts={}) {
      calls.push([url, opts.body && JSON.parse(opts.body)]);
      const result = responses.shift();
      if (result instanceof Error) throw result;
      return result;
    },
  });
  const run = code => vm.runInContext(code, context);
  run(script);
  run('activeReviewId="A"; reviewData=initial; reviewBaseline={"1":"saved text"}; jsonRequest=request; toast=()=>{}; renderApprovals(reviewData)');
  function editor(id, target, language="fr") {
    const inputs = Object.entries({source_language:"en", target_language:language, target_term:target})
      .map(([termField,value]) => ({dataset:{termField}, value, required:true,
        reportValidity(){this.invalid=true;}}));
    const row = {dataset:{glossaryEntry:id}, querySelectorAll:()=>inputs, after(){}};
    context.captureGlossaryDraft(row);
    return {inputs, row};
  }
  function click(row, approvalStatus="approved", glossaryFile) {
    return context.reviewApproval({isConnected:true, closest:()=>row, focus(){}, after(){},
      dataset:{approvalKind:"glossary", approvalStatus, glossaryFile}});
  }
  const html = () => el("#reviewGlossary").innerHTML;
  const refresh = (changes={}) => ({data:{...data, glossary_revision:"v2", ...changes}});
  return {el, calls, responses, confirmations, data, run, editor, click, html, refresh};
}

test("review shows aligned saved evidence by ID and distinguishes approved target from unverified proposal", () => {
  const {html, run} = page();
  assert.match(html(), /&lt;Pier&gt;[\s\S]*saved text/);
  assert.doesNotMatch(html(), /unsaved edit|<Pier>|<proposed>|>Other<|Cue 404/);
  assert.match(html(), /Suggestion · <bdi>&lt;proposed&gt;/);
  assert.match(html(), /Approved target · <bdi>muelle/);
  assert.match(html(), /value="es" readonly/);
  assert.match(html(), /value="muelle"/);
  assert.match(html(), /No matching example/);
  run('reviewData.glossary_file=""; reviewData.glossary_files.shift(); renderApprovals(reviewData)');
  assert.doesNotMatch(html(), /data-glossary-entry/);
  assert.match(html(), /demo\.glossary\.2\.json[\s\S]*2026-02-03/);
  assert.match(html(), /Choose a file/);
});

test("one opaque row decision, no duplicate POST, unrelated drafts survive refresh and locale change", async () => {
  const {data, calls, responses, editor, click, html, run, refresh} = page();
  const other = editor("model","mi edición","es");
  const {row} = editor("local","  jetée ");
  responses.push({ok:true}, refresh({glossary:[
    {...data.glossary[0],status:"approved",target_term:"jetée"}, data.glossary[1],
  ], rows:[], translation_memory:["ignored"]}));
  await Promise.all([click(row),click(row)]);
  assert.deepEqual(calls, [["/api/review/A/glossary", {
    source_term:"Pier", row_id:"local", revision:"v1", status:"approved",
    source_language:"en", target_language:"fr", target_term:"jetée",
  }], ["/api/review/A", undefined]]);
  run("renderApprovals(reviewData)");
  assert.equal(data.rows[1].translated, "unsaved edit");
  assert.equal(data.translation_memory, undefined);
  assert.match(html(), /value="mi edición"/);
  assert.match(html(), /Approved target · <bdi>jetée/);
  await click(other.row,"cancel");
  assert.doesNotMatch(html(), /mi edición/);
  assert.equal(calls.length,2);
});

test("blank target or missing language blocks approval, rejection remains available", async () => {
  const {data, calls, responses, editor, click, refresh} = page();
  const blank = editor("local","  ");
  await click(blank.row);
  assert.ok(blank.inputs[2].invalid);
  const missing = editor("local","alt","");
  await click(missing.row);
  assert.ok(missing.inputs[1].invalid);
  assert.equal(calls.length,0);
  responses.push({ok:true}, refresh({glossary:[{...data.glossary[0], status:"rejected"}, data.glossary[1]]}));
  await click(blank.row, "rejected");
  assert.equal(calls[0][1].status, "rejected");
  assert.equal(calls[0][1].row_id, "local");
});

test("file selection requires a separate action and honours cancellation with unfinished edits", async () => {
  const {calls, responses, confirmations, editor, click, refresh, run} = page();
  const file = "demo.glossary.2.json";
  editor("local","unfinished");
  confirmations.push(false,true);
  await click(null,"select",file);
  assert.equal(calls.length,0);
  assert.equal(run("glossaryDrafts.size"),1);
  responses.push({ok:true}, refresh({glossary_file:file, glossary:[]}));
  await click(null,"select",file);
  assert.deepEqual(calls[0][1], {select_file:file, revision:"v1"});
  assert.equal(run("glossaryDrafts.size"),0);
});

test("stale, uncertain or failed saves preserve drafts and never replay a decision", async () => {
  for (const scenario of ["stale","conflict","lost","refresh"]) {
    const {calls, responses, editor, click, el, run} = page();
    const {row} = editor("local","typed");
    if (scenario === "refresh") responses.push({ok:true}, Error("refresh failed"));
    else if (scenario === "lost") responses.push(Error("connection lost"));
    else responses.push(Object.assign(Error(scenario === "stale" ?
      "The glossary or subtitles changed. Reopen review before saving." : "conflict"), {status:400}));
    await click(row);
    assert.equal(run("glossaryBusy"),false);
    assert.equal(run("glossaryLocked"),scenario !== "conflict");
    assert.ok(el("[data-glossary-notice]").textContent);
    assert.equal(run('glossaryDrafts.get("local").target_term'),"typed");
    assert.equal(run("reviewData.glossary_revision"),"v1");
    if (scenario !== "conflict") await click(row);
    assert.equal(calls.filter(([,body])=>body).length,1);
  }
});

test("an older review cannot apply a late glossary response to a new session", async () => {
  const {calls, responses, editor, click, run} = page();
  responses.push({ok:true});
  const promise = click(editor("local","first").row);
  run('activeReviewId="B"; reviewData={glossary_revision:"other"}; glossaryBusy=false');
  await promise;
  assert.equal(calls.length,1);
  assert.equal(run("reviewData.glossary_revision"),"other");
});
