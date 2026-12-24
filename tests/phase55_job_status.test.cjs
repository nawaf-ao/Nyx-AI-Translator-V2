"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const root = __dirname + "/../nyx_ai_translator/gui/static/";
const script = new vm.Script(fs.readFileSync(root + "nyx.js", "utf8"));
const job = (state, extra={}) => ({id:"local", state, message:"Step one", ...extra});

// Keep the real fetch, lock, rendering and polling paths. Deliver replies out of order.
function page(storage = new Map(), lang = "en") {
  const requests = [], timers = new Map(), nodes = new Map(), confirms = [];
  const element = id => {
    if (!nodes.has(id)) nodes.set(id, {
      hidden:true, value:"", checked:false, dataset:{}, style:{}, options:[],
      classList:{add(){},remove(){},toggle(){}}, replaceChildren(){}, querySelectorAll:()=>[],
      setAttribute(key, value){ this[key] = value; }, removeAttribute(key){ delete this[key]; }, focus(){}, addEventListener(){},
    });
    return nodes.get(id);
  };
  const local = {
    getItem:key=>storage.get(key) ?? null, setItem:(key,value)=>storage.set(key,value),
    removeItem:key=>storage.delete(key),
  };
  const ctx = vm.createContext({
    locale:JSON.parse(fs.readFileSync(root + "locales/" + lang + ".json","utf8")),
    document:{querySelector:element, documentElement:{lang}, querySelectorAll:()=>[],
      createElement:()=>({}), addEventListener(){}},
    window:{addEventListener(){}, confirm(message){ confirms.push(message); return ctx.allow; }},
    HTMLSelectElement:class {}, MutationObserver:class {observe(){}},
    localStorage:local, sessionStorage:local,
    setTimeout(fn,ms){timers.set(fn,ms); return fn;}, clearTimeout(fn){timers.delete(fn);},
    fetch(url,opts) {
      return new Promise((resolve,reject) => requests.push({
        url, method:opts.method || "GET", lose:()=>reject(new Error("Disconnected")),
        send(data,status=200){resolve({status,ok:status===200,json:async()=>data});},
      }));
    },
  });
  script.runInContext(ctx);
  const run = code => vm.runInContext(code,ctx);
  run('uiLocale = locale; validatedPath = $("#pathInput").value = "offline.srt"; providerJobOptions = () => ({});');
  element("#sourceLanguage").value = "en";
  element("#targetLanguage").value = "fr";
  element("#batchTokens").value = "900";
  async function read(data,status=200) {
    const pending = run('pollJob("local")');
    const req = requests.at(-1);
    if (data === undefined) req.lose();
    else req.send(data,status);
    await pending;
  }
  return {run, ctx, element, storage, requests, timers, confirms, read};
}

test("lost status keeps progress and ID across reload until a safe read succeeds", async () => {
  const p = page(new Map([["nyx.lastJobId","local"]]));
  await p.read(job("translating",{progress_current:1,progress_total:2,progress_unit:"cues",progress_kept:0}));
  assert.equal(p.element(".progress-track")["aria-valuenow"],"50");
  for (const [data,status] of [[undefined], [{error:"temporary"},503], [{error:"job not found"},404],
    [{code:"job-not-found"},500], [null], [job("completed",{id:"other"})], [job("bogus")],
    [job("completed",{events:[null]})], [job("failed",{summary:[]})]]) {
    await p.read(data,status);
    assert.equal(p.element("#jobPanel").hidden,false);
    assert.equal(p.element("#jobDisplay").hidden,false);
    assert.equal(p.element("#jobContact").hidden,false);
    assert.equal(p.element("#reconnectJob").hidden,false);
    assert.equal(p.element("#translateButton").disabled,true);
    assert.equal(p.element("#jobMessage").textContent,"Step one");
    assert.equal(p.run("activeJobId"),"local");
    assert.equal(p.storage.get("nyx.lastJobId"),"local");
    assert.equal(p.timers.size,0);
  }
  const restored = page(p.storage);
  const pending = restored.run("restoreLastJob()");
  assert.equal(restored.element("#translateButton").disabled,true);
  restored.requests[0].send(job("completed-with-warnings",{message:"Check the result."}));
  await pending;
  assert.equal(restored.element("#jobContact").hidden,true);
  assert.equal(restored.element("#translateButton").disabled,false);
  assert.equal(restored.element("#jobMessage").textContent,"Check the result.");
  assert.equal(restored.storage.has("nyx.runningJobId"),false);
  assert([...p.requests,...restored.requests].every(r=>r.url==="/api/jobs/local" && r.method==="GET"));
});

test("session and render failures hide untrusted content without unlocking or retrying", async () => {
  const p = page(new Map([["nyx.lastJobId","local"]]),"ar");
  await p.read(job("paused"));
  await p.read({error:"private text"},403);
  const notice = p.element("#jobContactMessage");
  assert.match(notice.textContent,/\p{Script=Arabic}/u);
  assert.doesNotMatch(notice.textContent,/private text/);
  assert.equal(p.element("#jobDisplay").hidden,true);
  await p.read(job("translating"));
  assert.equal(p.element("#jobDisplay").hidden,false);
  p.run('const original = renderJobText; renderJobText = () => { throw Error("draw failed"); };');
  await p.read(job("completed"));
  assert.equal(notice.textContent,p.run("t(jobDisplayError)"));
  assert.equal(p.run("displayedJob.state"),"translating");
  assert.equal(p.element("#translateButton").disabled,true);
  assert.equal(p.timers.size,0);
  p.run("renderJobText = original");
  await p.read(job("completed"));
  assert.equal(p.element("#translateButton").disabled,false);
});

test("only a coded 404 releases the remembered job, preserving an unrelated lock", async () => {
  for (const running of [false,true]) {
    const storage = new Map([["nyx.lastJobId","local"]]);
    if (running) await page(storage).read(job("translating"));
    const p = page(storage);
    p.run('setTranslationBusy(true, "submit")');
    const startup = p.run("restoreLastJob()");
    p.requests[0].send({error:"translated API text",code:"job-not-found"},404);
    await startup;
    assert.equal(p.element("#jobPanel").hidden,true);
    assert.equal(p.run("activeJobId"),null);
    assert.equal(p.storage.has("nyx.lastJobId"),false);
    assert.equal(p.element("#translateButton").disabled,true);
    assert.equal(p.element("#errorSummary").hidden,!running);
    if (running) assert.match(p.element("#errorSummaryText").textContent,/billed/);
    p.run('setTranslationBusy(false,"submit")');
    assert.equal(p.element("#translateButton").disabled,false);
  }
});

test("a repeated local estimate cannot displace a disconnected translation", async () => {
  const p = page(new Map([["nyx.lastJobId","local"]]));
  await p.read(job("translating"));
  await p.read(undefined);
  p.run('displayedJobs = [{id:"quote",state:"completed",summary:{estimate_only:true}}]; loadJobs = async () => {};');
  const repeat = p.run('runJobAction("quote","retry")');
  assert.equal(p.requests.at(-1).url,"/api/jobs/quote/retry");
  p.requests.at(-1).send(job("completed",{id:"new-quote",summary:{estimate_only:true}}));
  await repeat;
  assert.equal(p.run("activeJobId"),"local");
  assert.equal(p.storage.get("nyx.lastJobId"),"local");
  assert.equal(p.element("#jobContact").hidden,false);
  assert.equal(p.element("#translateButton").disabled,true);
  assert.equal(p.requests.filter(r=>r.method==="POST").length,1);
  await p.read(job("completed"));
  assert.equal(p.element("#translateButton").disabled,false);
});

for (const action of ["retry","retry-selected","run-again"]) {
  test(action + " retains the parent lock after a lost reply, unrelated status and reload", async () => {
    const storage = new Map([["nyx.lastJobId","local"]]);
    const p = page(storage);
    const submit = action === "retry-selected"
      ? 'retrySelectedBatch({dataset:{retrySelected:"parent"},closest:()=>({querySelectorAll:()=>[{dataset:{retryPath:"a.srt"}}]})})'
      : 'runJobAction("parent","' + action + '")';
    const active = p.run("restoreLastJob()");
    const first = p.run(submit);
    const accepted = p.requests[1];
    assert.equal(accepted.url,"/api/jobs/parent/" + action);
    assert.equal(accepted.method,"POST");
    assert.deepEqual(JSON.parse(storage.get("nyx.pendingJobActions")),["parent"]);
    accepted.lose();
    await first;
    await p.run(submit);
    p.requests[0].send(job("completed"));
    await active;
    assert.equal(p.requests.length,2);
    assert.equal(p.element("#translateButton").disabled,true);
    assert.match(p.element("#jobContactMessage").textContent,/Check Jobs/);

    const restored = page(storage);
    const reload = restored.run("restoreLastJob()");
    restored.requests[0].send({error:"missing",code:"job-not-found"},404);
    await reload;
    await restored.run(submit);
    restored.run("dismissJobContact()");
    assert.equal(restored.run('submittingParents.has("parent")'),true);
    assert.equal(restored.element("#translateButton").disabled,true);
    assert.equal(restored.element("#jobContact").hidden,false);
    assert.equal(restored.requests.length,1);
    assert.deepEqual(JSON.parse(storage.get("nyx.pendingJobActions")),["parent"]);
    restored.ctx.allow = true;
    restored.run("dismissJobContact()");
    assert.equal(restored.run('submittingParents.has("parent")'),false);
    assert.equal(restored.element("#translateButton").disabled,false);
    assert.equal(storage.has("nyx.pendingJobActions"),false);
    assert.equal(restored.requests.length,1);
    const correction = restored.run(submit);
    assert.equal(restored.requests[1].url,accepted.url);
    restored.requests[1].send({error:"Invalid settings"},400);
    await correction;
    assert.equal(restored.run('submittingParents.has("parent")'),false);
    assert.equal(storage.has("nyx.pendingJobActions"),false);
  });
}

test("uncertain siblings do not lose their locks when another parent succeeds or an estimate repeats", async () => {
  const p = page();
  p.run('displayedJobs = [{id:"quote", summary:{estimate_only:true}}]');
  const one = p.run('postJobAction("one","run-again")');
  const two = p.run('postJobAction("two","retry")');
  p.requests[0].send({});
  await assert.rejects(one,/Check Jobs/);
  p.requests[1].send(job("completed",{id:"child"}));
  await two;
  const estimate = p.run('postJobAction("quote","retry")');
  p.requests[2].send(job("completed",{id:"estimate",summary:{estimate_only:true}}));
  await estimate;
  assert.deepEqual(JSON.parse(p.storage.get("nyx.pendingJobActions")),["one"]);
  assert.equal(p.element("#translateButton").disabled,true);
  assert.equal(p.run('submittingParents.has("one")'),true);
});

test("a lost submission stays locked on reload, with no guessed job, retry or automatic resend", async () => {
  for (const outcome of ["lost","malformed","server"]) {
    const p = page();
    const post = p.run("startTranslation()");
    assert.equal(p.requests[0].method,"POST");
    assert.equal(p.requests[0].url,"/api/jobs");
    assert.equal(p.storage.get("nyx.pendingSubmission"),"1");
    if (outcome==="lost") p.requests[0].lose();
    else if (outcome==="server") p.requests[0].send({error:"temporary"},503);
    else p.requests[0].send({});
    await post;
    await p.run("startTranslation()");
    assert.equal(p.requests.length,1);
    assert.equal(p.element("#translateButton").disabled,true);
    assert.equal(p.element("#jobState").textContent,"");
    assert.equal(p.element("#jobMessage").textContent,"");
    assert.match(p.element("#jobContactMessage").textContent,/Check Jobs/);
    const restored = page(p.storage);
    await restored.run("restoreLastJob()");
    assert.equal(restored.element("#jobPanel").hidden,false);
    assert.equal(restored.element("#reconnectJob").hidden,true);
    assert.match(restored.element("#jobContactMessage").textContent,/Check Jobs/);
    restored.run("dismissJobContact()");
    await restored.run("startTranslation()");
    assert.equal(restored.element("#translateButton").disabled,true);
    assert.match(restored.confirms[0],/charges/);
    restored.ctx.allow = true;
    restored.run("dismissJobContact()");
    assert.equal(restored.requests.length,0);
    assert.equal(restored.element("#translateButton").disabled,false);
    assert.equal(restored.storage.has("nyx.pendingSubmission"),false);
  }
});

test("rejected settings are editable and late reads cannot restore a dismissed or superseded job", async () => {
  const p = page();
  const post = p.run("startTranslation()");
  p.requests[0].send({error:"Invalid settings"},400);
  await post;
  assert.equal(p.storage.has("nyx.pendingSubmission"),false);
  assert.equal(p.element("#translateButton").disabled,false);
  await p.read(undefined);
  const refresh = p.run('pollJob("local")');
  p.ctx.allow = true;
  p.run("dismissJobContact()");
  p.requests.at(-1).send(job("translating"));
  await refresh;
  assert.equal(p.run("activeJobId"),null);
  const older = p.run('pollJob("local")');
  const newer = p.run('pollJob("next")');
  p.requests.at(-1).send(job("paused",{id:"next"}));
  await newer;
  p.requests.at(-2).send({error:"job not found",code:"job-not-found"},404);
  await older;
  assert.equal(p.run("activeJobId"),"next");
  assert.equal(p.element("#jobContact").hidden,true);
  assert.equal(p.element("#translateButton").disabled,true);
  assert.equal([...p.timers.values()].filter(ms=>ms===600).length,1);
});

test("simultaneous lost retry and lost status retain safe reconnect and both warnings", async () => {
  for (const retryFirst of [true, false]) {
    const p = page(new Map([["nyx.lastJobId","local"]]));
    const active = p.run("restoreLastJob()");
    const retry = p.run('runJobAction("parent","retry")');
    for (const index of retryFirst ? [1,0] : [0,1]) {
      p.requests[index].lose();
      await (index ? retry : active);
    }
    assert.equal(p.element("#reconnectJob").hidden,false);
    assert.match(p.element("#jobContactMessage").textContent,/Check Jobs/);
    assert.ok(p.element("#jobContactMessage").textContent.includes(p.run("t(statusWarning)")));
    await p.read(job("completed"));
    assert.equal(p.requests.length,3);
    assert.equal(p.requests[2].method,"GET");
    assert.equal(p.element("#translateButton").disabled,true);
    assert.deepEqual(JSON.parse(p.storage.get("nyx.pendingJobActions")),["parent"]);
  }
});
