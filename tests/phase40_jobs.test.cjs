"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const root = path.join(__dirname, "..", "nyx_ai_translator", "gui", "static");
const script = new vm.Script(fs.readFileSync(path.join(root, "nyx.js"), "utf8"));

function page(lang = "en") {
  const locale = JSON.parse(fs.readFileSync(path.join(root, "locales", lang + ".json"), "utf8"));
  const nodes = new Map(), calls = [], timers = new Map();
  const element = key => {
    if (!nodes.has(key)) nodes.set(key, {
      value:"", style:{}, dataset:{}, options:[], children:[], querySelector:element, querySelectorAll:() => [],
      classList:{add(){},remove(){},toggle(){}}, addEventListener(){}, setAttribute(name, value){ this[name] = value; },
      replaceChildren(...children){ this.children = children; }, removeAttribute(){}, contains(){ return false; },
    });
    return nodes.get(key);
  };
  const ctx = vm.createContext({
    locale, URLSearchParams, window:{addEventListener(){}}, document:{documentElement:{lang}, querySelector:element,
      addEventListener(){}, querySelectorAll:() => [], createElement:() => ({})},
    localStorage:{getItem(){return null;}, setItem(){}, removeItem(){}},
    MutationObserver:class {observe(){}}, HTMLSelectElement:class {get value(){return "";} set value(_){}},
    setTimeout(fn, ms){timers.set(fn, ms); return fn;}, clearTimeout(fn){timers.delete(fn);},
    fetch(url, options) {
      return new Promise(resolve => calls.push({url,options,reply(data, status=200){
        resolve({status,ok:status===200,json:async()=>data});
      }}));
    },
  });
  script.runInContext(ctx);
  const run = code => vm.runInContext(code, ctx);
  run("uiLocale = locale; updateNameFallbackWarning = () => {};");
  return {run, ctx, element, calls, timers, strings:locale.strings};
}

const job = (n, extra = {}) => ({
  id:"demo", state:"translating", progress_current:n, progress_total:10, updated_at:n, usage:{},
  summary:{input_mode:"subtitle",input_path:"demo.srt",target_languages:["ar"],provider:"demo"},
  message:"Translating chunk " + n + "/10 (1 subtitle text units)", ...extra,
});
const listing = (...jobs) => ({jobs, page:1, pages:1, total:jobs.length});

function retryPage(lang) {
  const p = page(lang);
  p.ctx.fixtureParent = job(10,{state:"failed",batch_results:[{status:"failed",input_path:"demo.srt"}]});
  p.ctx.retryButton = () => ({dataset:{retrySelected:"demo"},closest:() => ({
    querySelectorAll:() => [{dataset:{retryPath:"demo.srt"}}],
  })});
  p.run("loadJobs = async () => {}; showView = pollJob = () => {}; renderJobs([fixtureParent])");
  p.element("#errorSummary").focus = () => {};
  return p;
}

test("repeating a local estimate does not consume the translation guard", async () => {
  const {run,calls,ctx} = retryPage();
  ctx.fixtureParent.summary.estimate_only = true;
  run("renderJobs([fixtureParent])");
  const first = run("runJobAction('demo','retry')");
  const second = run("runJobAction('demo','retry')");
  assert.equal(calls.length, 2);
  for (const call of calls) call.reply(job(10,{id:"estimate",state:"completed"}));
  await Promise.all([first, second]);
});

const submissions = {
  retry:"runJobAction('demo','retry')",
  "retry-selected":"retrySelectedBatch(retryButton())",
  "run-again":"runJobAction('demo','run-again')",
};

test("only an accepted selection for the same job dismisses its remaining-files guidance", async () => {
  const guidance = "Nothing in the last selection needs retrying. Open Details → Per-file results, choose the remaining files and use Retry selected failures.";
  for (const scenario of ["success", "other job", "another error", "rejected"]) {
    const {run,calls,element,strings} = retryPage("ar");
    const summary = element("#errorSummary");
    const refused = run(scenario === "other job" ? "runJobAction('other','retry')" : submissions.retry);
    calls[0].reply({error:guidance}, 400);
    await refused;
    assert.equal(summary.hidden, false);
    assert.equal(element("#errorSummaryText").textContent, strings[guidance]);
    await run("retrySelectedBatch({closest:()=>({querySelectorAll:()=>[]})})");
    assert.equal(calls.length, 1);
    assert.equal(summary.hidden, false);
    const selected = run(submissions["retry-selected"]);
    assert.equal(summary.hidden, false);
    if (scenario === "another error") run("showErrorSummary('New warning')");
    if (scenario === "rejected") calls[1].reply({error:"Selection refused"}, 400);
    else calls[1].reply(job(10, {id:"child",state:"completed"}));
    await selected;
    assert.equal(summary.hidden, scenario === "success", scenario);
    if (scenario === "another error") assert.equal(element("#errorSummaryText").textContent, "New warning");
    if (scenario === "rejected") assert.equal(element("#errorSummaryText").textContent, "Selection refused");
  }
});

for (const [action, submit] of Object.entries(submissions)) {
  test(action + " blocks duplicate child jobs across redraws and fast success, then permits another attempt", async () => {
    const {run,calls,timers} = retryPage();
    const pending = run(submit);
    run("renderJobs([]); renderJobs([fixtureParent])");
    const concurrent = Object.values(submissions).map(run);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/jobs/demo/" + action);
    assert.deepEqual(JSON.parse(calls[0].options.body), action === "retry-selected" ? {paths:["demo.srt"]} : {});
    calls[0].reply(job(10,{id:"child",state:"completed"}));
    await Promise.all([pending,...concurrent]);

    run("renderJobs([]); renderJobs([fixtureParent])");
    const rapid = Object.values(submissions).map(run);
    assert.equal(calls.length, 1);
    await Promise.all(rapid);
    for (const [expire, ms] of timers) {
      assert.ok(ms > 0 && ms <= 1000);
      timers.delete(expire);
      expire();
    }
    const later = run(submit);
    assert.equal(calls.length, 2);
    calls[1].reply(job(10,{id:"next",state:"completed"}));
    await later;
  });
}

test("retry protection is per parent, leaves controls available and releases immediately on failure", async () => {
  const {run,calls,element} = retryPage();
  const pending = run(submissions["retry-selected"]);
  const other = run("runJobAction('other','retry')");
  const stop = run("runJobAction('demo','stop')");
  assert.deepEqual(calls.map(call => call.url), [
    "/api/jobs/demo/retry-selected", "/api/jobs/other/retry", "/api/jobs/demo/stop",
  ]);
  calls[0].reply({error:"Synthetic rejection"},400);
  await pending;
  assert.equal(element("#toast").textContent,"Synthetic rejection");
  const corrected = run(submissions.retry);
  assert.equal(calls[3].url,"/api/jobs/demo/retry");
  calls[1].reply(job(10,{id:"other-child",state:"completed"}));
  calls[2].reply(job(10,{state:"stopped"}));
  calls[3].reply(job(10,{id:"child",state:"completed"}));
  await Promise.all([other,stop,corrected]);
});

test("the active poll updates the Jobs row and details without another list request", async () => {
  const {run,ctx,calls,element,timers} = page();
  ctx.first = job(1);
  run("renderJobs([first]); expandedJobs.add('demo')");
  const poll = run("pollJob('demo')");
  calls[0].reply(job(3));
  await poll;
  assert.equal(element(".progress-track")["aria-valuenow"], "30");
  assert.match(element("#jobsList").innerHTML, /Translating 30%/);
  assert.match(element("#jobsList").innerHTML, /Translating chunk 3\/10/);
  assert.deepEqual([...timers.values()], [600]);
  assert.equal(calls.length, 1);
  const toggle = element("toggle");
  ctx.row = {dataset:{jobRow:"demo"}, querySelector:()=>toggle, nextElementSibling:element("detail")};
  run("restoreJobRow(row)");
  assert.equal(ctx.row.nextElementSibling.hidden, false);
  assert.equal(toggle["aria-expanded"], "true");
});

test("late list and poll replies cannot undo a newer page, job or progress", async () => {
  const {run,calls,element,timers} = page();
  const first = run("loadJobs()");
  element("#jobSearch").value = "demo";
  element("#jobStateFilter").value = "translating";
  const second = run("jobsPage = 2; loadJobs()");
  assert.match(calls[1].url, /page=2.*state=translating.*q=demo/);
  calls[1].reply({...listing(job(3)),page:2,pages:3,total:51});
  await second;
  calls[0].reply(listing());
  await first;
  assert.equal(run("jobsPage"), 2);
  assert.equal(run("jobsTotal"), 51);
  assert.deepEqual([...timers.values()], [2000]);
  const oldPoll = run("pollJob('demo')");
  const poll = run("pollJob('demo')");
  const refresh = run("loadJobs()");
  calls[3].reply(job(5));
  await poll;
  calls[4].reply(listing(job(3)));
  await refresh;
  calls[2].reply({error:"job not found"},404);
  await oldPoll;
  assert.equal(run("activeJobId"), "demo");
  assert.equal(run("displayedJobs[0].progress_current"), 5);
  assert.deepEqual([...timers.values()], [600]);
  assert.equal(element("#jobSearch").value, "demo");
});

test("stopped and cancelled jobs never show the success notice", async () => {
  for (const state of ["stopped","cancelled","needs-ocr"]) {
    const {run,calls,element,strings,timers} = page("ar");
    const poll = run("pollJob('demo')");
    calls[0].reply(job(5,{state,message:""}));
    await poll;
    assert.equal(element("#toast").textContent, run("jobStateLabel('" + state + "')"));
    assert.notEqual(element("#toast").textContent, strings["Translation completed."]);
    assert.ok(![...timers.values()].includes(600));
  }
});

for (const lang of ["en","ar"]) {
  test(lang + " separates pending and unavailable usage from a reported zero", () => {
    const {run,ctx,strings} = page(lang);
    const details = (state,usage) => {
      ctx.data = job(1,{state,usage});
      return run("jobDetails(data,false)");
    };
    assert.ok(details("translating",{}).includes(strings.Pending));
    assert.ok(details("failed",{}).includes(strings.Unknown));
    assert.equal(run("jobCost(data)"), strings.Unknown);
    assert.ok(details("completed",{request_count:0,cost:0}).includes("<bdi>0</bdi>"));
    assert.match(run("jobCost(data)"), /\$0\.00/);
    assert.ok(!details("failed",{request_count:0,cost:0,incomplete_metrics:["request_count","cost"]}).includes("<bdi>0</bdi>"));
    assert.equal(run("jobCost(data)"), strings.Unknown);
    assert.ok(details("completed",{request_count:8,total_tokens:127,retry_count:1,
      same_size_retry_count:0,validation_split_count:2}).includes("1 / 0 / 2"));
  });

  test(lang + " recovery requires a server-listed selection and saves once without retrying translation", async () => {
    const {run,ctx,calls,element,strings} = page(lang);
    const operation = "a".repeat(32), other = "b".repeat(32), file = "C:\\synthetic\\copy $&.srt";
    const record = {target:"ar",extension:".srt",expected_size:21,source_verified:false};
    ctx.failed = job(10, {id:"a/b",state:"failed",error:"Provider notice: <b>Recovery operation " + operation + "</b>"});
    ctx.panel = element("panel");
    ctx.panel.dataset.recoveryJob = ctx.failed.id;
    const render = () => run("jobDetails(failed,false)");
    assert.match(render(), /&lt;b&gt;/);
    assert.doesNotMatch(render(), /data-recovery-save/);
    const lookup = run("requestRecovery(panel,false)");
    assert.equal(calls[0].url, "/api/jobs/a%2Fb/recovery");
    assert.equal(calls[0].options.credentials, "same-origin");
    calls[0].reply({source_verified:false,operation_recorded:false,records:[{...record,operation},
      {...record,operation:other},{...record,operation:'"><img src=x>'}]});
    await lookup;
    assert.equal(render().match(/data-recovery-choice/g).length, 2);
    assert.doesNotMatch(render(), /<img| checked/);
    assert.match(render(), /data-recovery-save disabled/);
    await run("requestRecovery(panel,true)");
    assert.equal(calls.length, 1);
    ctx.select = (key, value) => ({value, closest:()=>ctx.panel, matches:s=>s==="[data-recovery-"+key+"]"});
    ctx.operation = other;
    ctx.file = file;
    run("recoveryInput(select('choice',operation)); recoveryInput(select('destination','relative.srt'))");
    await run("requestRecovery(panel,true)");
    assert.equal(calls.length, 1);
    run("recoveryInput(select('destination',file))");
    const save = run("requestRecovery(panel,true)");
    await run("requestRecovery(panel,true)");
    assert.equal(calls.length, 2);
    assert.equal(calls[1].url, calls[0].url);
    assert.equal(calls[1].options.method, "POST");
    assert.deepEqual(JSON.parse(calls[1].options.body), {operation:other,destination:file});
    calls[1].reply({path:file,created:true,source_verified:false});
    await save;
    assert.ok(render().includes(strings["Copy saved"]));
    assert.ok(render().includes("copy $&amp;.srt"));
    run("recoveryInput(select('destination',''))");
    const repeat = run("requestRecovery(panel,true)");
    assert.deepEqual(JSON.parse(calls[2].options.body), {operation:other});
    calls[2].reply({path:file,created:false,source_verified:false});
    await repeat;
    assert.ok(render().includes(strings["Already saved"]));
    assert.equal(ctx.failed.state, "failed");
    assert.equal(ctx.failed.output_path, undefined);
    assert.equal(calls.length, 3);
  });
}

test("authentication errors, failed validation and missing evidence cannot authorize a save", async () => {
  const {run,ctx,calls,element,strings} = page("ar");
  ctx.failed = job(10,{state:"failed"});
  ctx.panel = element("panel");
  ctx.panel.dataset.recoveryJob = ctx.failed.id;
  for (const [payload,status] of [[{error:"invalid GUI session"},403],
    [{records:[],source_verified:false,operation_recorded:true},200]]) {
    const lookup = run("requestRecovery(panel,false)");
    calls.at(-1).reply(payload,status);
    await lookup;
    const html = run("recoveryPanel(failed)");
    assert.ok(html.includes(status===403 ? strings["SubNyx was restarted after this page opened. Reload the page to reconnect, then try again."] : run("t(recoveryManual)")));
    assert.doesNotMatch(html,/data-recovery-save/);
  }
  for (const override of [{summary:{estimate_only:true}},{summary:{input_mode:"folder"}},{runnable:false},
    {state:"completed"},{publication_failure:{validation_passed:false}}]) {
    ctx.override = override;
    assert.doesNotMatch(run("recoveryPanel({...failed,...override})"),/data-recovery-list/);
  }
  assert.equal(calls.length, 2);
});

test("uncertain recovery is localized with or without a recorded operation", () => {
  const detail = "SubNyx could not verify whether a complete copy was saved. Keep any recovery files and check local recovery before translating again.";
  const operation = "a".repeat(32);
  for (const lang of ["en","ar","da","es","fa","fr","id","it","pt-BR","vi"]) {
    const {run,ctx,strings} = page(lang);
    for (const indexed of [true,false]) {
      ctx.text = "Translation publication failed (publish subtitle, WinError 87). Validation passed. " +
        detail + (indexed ? " Recovery operation " + operation + "." : "");
      const shown = run("jobMessage({error:text})");
      assert.ok(strings[detail] && shown.includes(strings[detail]) && shown.includes("WinError 87"), lang);
      assert.equal(shown.includes(operation), indexed);
      if (lang !== "en") {
        assert.doesNotMatch(shown, /could not verify|Recovery operation/);
        ctx.text = ctx.text.replace("SubNyx", "Nyx");
        assert.equal(run("jobMessage({error:text})"), shown);
      }
    }
  }
});

test("Arabic runtime messages preserve paths, operation IDs, unrecognized prose and dismissal text", () => {
  const {run,ctx} = page("ar");
  const operation = "a".repeat(32), filename = "C:\\synthetic\\.nyx-" + operation + ".pending";
  const localize = message => {ctx.text = message;return run("jobMessage({message:text})");};
  for (const text of [
    "Translating chunk 3/10 (1 subtitle text units)", "targeted retry: 1 missing cue ID(s): 3",
    "Multilingual QA: passed (Arabic)", "Provider rate limit. Waiting 1.5 seconds before retrying.",
    "Validation failed: output is empty. Saved failed output: C:\\synthetic\\bad.failed.srt",
    "Batch saved 1 translated subtitle(s) next to their source files: completed=1, failed=1",
    "Paused before worker start","Continuing from the next safe boundary",
    'usage: {"request_count":4,"total_tokens":125,"cost":null}',
  ]) assert.match(localize(text),/\p{Script=Arabic}/u);
  const failure = localize("Translation publication failed (publish subtitle, WinError 87). Validation passed. " +
    "Completed text saved for recovery at " + filename + ". Use save-only recovery to make a separate copy. " +
    "No new translation is needed. The original source is unverified. Recovery operation " + operation + ".");
  assert.doesNotMatch(failure, /Translation publication failed|Validation passed|Recovery operation/);
  assert.ok(failure.includes(filename) && failure.includes("WinError 87"));
  const legacy = localize("Translation publication failed (OSError). Completed text saved for recovery at " +
    filename + ". Copy this file to a new name ending in .srt to use it.");
  assert.ok(legacy.includes(filename) && legacy.includes(".srt"));
  assert.doesNotMatch(legacy,/Copy this file/);
  const prose = "Saved 3/10 <img src=x> $&";
  assert.ok(localize("Provider notice: " + prose).endsWith(prose));
  assert.equal(localize("Other provider message"), "Other provider message");
  const warning = "translation inline-spacing: Possible missing space across inline emphasis.";
  ctx.raw = "another notice; " + warning;
  const localized = run("reviewWarningText(raw)");
  assert.match(localized, /another notice; .*مسافة/);
  assert.equal(ctx.raw, "another notice; " + warning);
  assert.equal(run("uiLocale={language:'en',strings:{}}; reviewWarningText(raw)"), ctx.raw);
});
