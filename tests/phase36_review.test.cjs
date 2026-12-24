const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const file = name => require("node:fs").readFileSync(__dirname + "/../nyx_ai_translator/gui/static/" + name, "utf8");
const playback = file("playback-review.js").replace(/^import .*$/m, "");
const gui = file("nyx.js");
const tick = () => new Promise(resolve => setImmediate(resolve));

function player(shared = {}) {
  const nodes = {};
  function el(id) {
    return nodes[id] ||= {
      dataset:{}, classList:{toggle(){},remove(){}}, setAttribute(){}, value:"",
      addEventListener(k,fn){this[k]=fn;}, replaceChildren(){}, querySelector(){return null;}, querySelectorAll(){return [];},
      pause(){},load(){},removeAttribute(){},scrollIntoView(){},
    };
  }
  const calls = [];
  const context = {window:Object.assign(el("window"), {nyxReadingLabel:()=>"",nyxReadingOptions:()=>({})}),document:Object.assign(el("doc"),{getElementById:el,body:el("body")}),
    requestAnimationFrame(){},clearTimeout,setTimeout, console, navigator:{}, ...shared};
  context.window.nyxEncodingChoices=()=>{};
  const run = s => vm.runInNewContext(s,context);
  run(playback);
  const state = run("state");
  const track = {id:"a",origin:"manual",filename:"a.srt"};
  const session = {session_id:"session",selected_id:"a",tracks:[track,{id:"b",filename:"lost.srt"}]};
  Object.assign(state,{session,track,selectedCueId:"1",trackIndex:{cues:[{id:"1"}]}});
  state.cueCache.set("1",{id:"1",text:"old"});
  el("playbackCueText").value = "old";
  context.api = async url => {calls.push(url);throw Error("unexpected call");};
  run("const realUpdate=updateActiveCue, realRefresh=refreshRendererContent");
  run("renderTrackTabs=syncHistoryButtons=renderCueWindow=updateActiveCue=refreshRendererContent=restoreSelectedCue=async()=>{}");
  return {state,run,el,context,calls,session};
}

test("cue focus keeps both localized follow labels available for toolbar sizing", () => {
  const {el,run,context} = player();
  const toggle = el("playbackFollowCue");
  toggle.setAttribute = (key, value) => {toggle[key] = value;};
  context.document.createElement = tag => Object.assign(el(tag), {style:{}, append(){}});
  const row = run("cueElement({id:'2',ordinal:2,text:'Next'},1,'Original')");
  for (const locale of ["ar","en","fr"]) {
    const strings = JSON.parse(file("locales/" + locale + ".json")).strings;
    context.window.nyxTranslate = key => strings[key];
    const on = strings["Auto-scroll: on"], off = strings["Auto-scroll: off"];
    run("setFollowCue(true, {announce:false})");
    assert.deepEqual([toggle.textContent,toggle.dataset.alternateLabel,toggle["aria-pressed"]], [on,off,"true"]);
    row.focus();
    assert.deepEqual([toggle.textContent,toggle.dataset.alternateLabel,toggle["aria-pressed"]], [off,on,"false"]);
  }
});

test("textarea undo and redo stay native", () => {
  const {el} = player();
  const target = el("playbackCueText");
  Object.assign(target,{tagName:"TEXTAREA",matches:()=>true,closest:()=>target});
  for(const key of ["z","y"]) {
    let cancelled = false;
    el("playbackWorkspace").keydown({key,ctrlKey:true,target,preventDefault(){cancelled=true;}});
    assert.equal(cancelled,false);
  }
});

test("add/remove, history and close cannot replace pending typing", async () => {
  const {el,run,calls,state} = player();
  el("playbackSubtitlePath").value = "test.srt";
  el("playbackCueText").value = "still typing";
  for(const cmd of ["addSubtitle()", "removeManualTrack()", "historyAction('undo')", "closePlayback()"]) {
    await run(cmd);
    assert.deepEqual(calls,[]);
    assert.equal(state.track.id,"a");
  }
});

test("late undo cannot mutate a replacement track", async () => {
  const {context,state,run} = player();
  let release;
  context.api = () => new Promise(resolve => {release=resolve;});
  const done = run("historyAction('undo')");
  await tick();
  state.track = {id:"b"};
  state.revision = 12;
  release({revision:2,cue:{id:"1",text:"wrong"}});
  await done;
  assert.equal(state.revision,12);
  assert.equal(state.cueCache.get("1").text,"old");
});

test("Save All invalidates original cache and names failed tracks", async () => {
  const {context,state,session,run,el} = player();
  context.api = async () => ({session,saved:1,failed_tracks:["b"]});
  let stale;
  context.loadTrackIndex = async () => {stale=state.cueCache.has("1");};
  await run("saveAllTracks()");
  assert.equal(stale,false);
  assert.match(el("playbackSaveStatus").textContent,/lost\.srt/);
  context.window.nyxTranslate = key => key === "Tracks still unsaved:" ? "Sin guardar:" : key;
  run("state.session = null; localizePlaybackDynamic()");
  assert.match(el("playbackSaveStatus").textContent,/Sin guardar: lost\.srt/);
});

function textReview(rows) {
  const context = {activeReviewId:"A",readingOptions:()=>({}), updateReadings(){}, refreshReviewContext(){}, reviewBaseline:Object.fromEntries(rows.map(r=>[r.dataset.reviewEdit,r.value])),
    reviewSaved:{},reviewSaveGeneration:0,reviewApprovalGeneration:0,glossaryDrafts:new Map(),
    document:{querySelectorAll:()=>rows,querySelector:()=>rows[0]},CSS:{escape:x=>x},
    unsavedReview:()=>false,$:()=>({}), t:x=>x,toast(){}, renderReview(){}, currentReviewEdits:()=>Object.fromEntries(rows.map(r=>[r.dataset.reviewEdit,r.value]))};
  vm.runInNewContext(gui.slice(gui.indexOf("async function saveReview("),gui.indexOf("async function loadBenchmarks(")), context);
  return context;
}
test("sparse save includes earlier edits on the next separate copy", async () => {
  const rows=Array.from({length:6000},(_,i)=>({dataset:{reviewEdit:String(i+1)},value:"مرحبا ".repeat(20)}));
  const review=textReview(rows), bodies=[];
  review.jsonRequest=async (url,o)=>{bodies.push(JSON.parse(o.body));return {path:"copy"};};
  rows[0].value="one";
  await review.saveReview();
  rows[1].value="two";
  await review.saveReview();
  assert.deepEqual(bodies.map(b=>Object.keys(b.edits).length),[1,2]);
  assert.deepEqual(bodies[1].edits,{"1":"one","2":"two"});
});

test("approval cannot restore old text across reviews", async () => {
  const input={dataset:{reviewEdit:"1"},value:"first"};
  const review=textReview([input]);
  review.jsonRequest=async()=>({data:{}});
  const done=review.reviewApproval({dataset:{approvalKind:"tm",approvalKey:"1"}});
  review.activeReviewId="B";input.value="second";
  await done;
  assert.equal(input.value,"second");
});

test("reload recovers a live session while duplicate tabs cannot share it", async () => {
  const stored=new Map(), held=new Set();
  const shared={sessionStorage:{setItem:(k,v)=>stored.set(k,v),getItem:k=>stored.get(k),removeItem:k=>stored.delete(k)},
    navigator:{locks:{async request(key,options,cb){
      if(held.has(key)) return cb(null);
      held.add(key);try {await cb({name:key});} finally {held.delete(key);}
    }}}};
  const first=player(shared);
  first.state.session=null;
  first.context.api=async()=>first.session;
  first.run("clearTrackWorkspace=showDiscoveryNote=selectTrack=beginPlaybackPreparation=setFollowCue=async()=>{}");
  await first.run("openPlayback({mediaPathOverride:'synthetic.mkv'})");
  assert.equal(stored.size,1);
  const duplicate=player({...shared,sessionStorage:{...shared.sessionStorage,removeItem(){}}});
  await tick();
  assert.deepEqual(duplicate.calls,[]);
  first.el("window").pagehide({});
  await tick();
  const refreshed=player(shared);
  refreshed.state.session=null;
  refreshed.run("clearTrackWorkspace=showDiscoveryNote=selectTrack=waitForPreparation=setFollowCue=async()=>{}");
  refreshed.context.api=async url=>{refreshed.calls.push(url);return refreshed.session;};
  await tick();
  assert.deepEqual(refreshed.calls,["/api/playback/session"]);
  assert.equal(refreshed.state.session.session_id,"session");
  await refreshed.run("closePlayback()");
  assert.equal(stored.size,0);
  assert.equal(refreshed.state.session,null);
  await tick();
  assert.equal(held.size,0);
});

test("late patch, search and cue pages preserve newer input and revision",async()=>{
  const {context,run,state,el}=player();
  let release;
  context.api=()=>new Promise(resolve=>{release=resolve;});
  const input=el("playbackCueText");
  input.value="submitted";
  const patch=run("applyCueEdit('submitted')");
  input.value="typed later";
  release({revision:1,dirty:true,cue:{id:"1",text:"submitted"}});
  await patch;
  assert.equal(input.value,"typed later");
  assert.equal(run("hasTypedEdit()"),true);
  el("playbackCueSearch").value="x";
  run("setFollowCue=()=>{}");
  const search=run("searchTrack()");
  state.revision++;
  release({revision:1,matches:[{id:"1",text:"stale"}]});
  await search;
  assert.equal(state.revision,2);
  assert.equal(state.cueCache.get("1").text,"submitted");
  state.trackIndex.cues.push({id:"2"});
  const select=run("selectCue('2')");
  state.revision++;
  release({revision:2,cues:[{id:"2",text:"wrong"}]});
  await select;
  assert.equal(state.selectedCueId,"1");
  assert.equal(input.value,"typed later");
});

test("failed text save retains typing and latest save uses its own snapshot",async()=>{
  const input={dataset:{reviewEdit:"1"},value:"base"};
  const review=textReview([input]);
  input.value="pending";
  review.jsonRequest=async()=>{throw Error("disk full");};
  await review.saveReview();
  assert.equal(input.value,"pending");
  assert.deepEqual(review.reviewSaved,{});
  review.jsonRequest=async()=>({path:"saved"});
  const pending=review.saveReview();
  input.value="newer";
  await pending;
  assert.equal(review.reviewSaved["1"],"pending");
  assert.equal(input.value,"newer");
});

function timed(id, start_ms, end_ms, ordinal) {
  return {id, start_ms, end_ms, ordinal, text:id};
}

test("long unsorted signs, simultaneous cues and backward seeks respect half-open bounds", async()=>{
  const {state,run,el,context} = player();
  const cues=[timed("later",500,700,1),timed("sign",0,500,2),
    ...Array.from({length:20},(_,i)=>timed("x"+i,i*5,5+i*5,i+3)),
    timed("Help\nمرحبا",200,300,23),timed("line",200,400,24)];
  state.trackIndex={cues}; state.followCue=false;
  context.document.createElement=()=>({dataset:{}});
  const overlay=el("playbackTextOverlay");
  overlay.replaceChildren=(...nodes)=>{overlay.nodes=nodes;};
  for(const row of cues) state.cueCache.set(row.id,row);
  assert.equal(run("activeIndexAt(490)"),1);
  assert.equal(run("activeIndexAt(500)"),0);
  assert.equal(run("activeIndexAt(700)"),-1);
  for(const t of [0.22,0.3,0.22]){
    el("playbackVideo").currentTime=t;
    await run("realUpdate()");
    assert.deepEqual(overlay.nodes.map(n=>n.textContent),t===.3?["sign","line"]:["sign","Help","مرحبا","line"]);
    if(t===.22) assert.equal(overlay.nodes[2].dir,"rtl");
  }
});

test("aligned visible ordinals beat shifted IDs, ambiguous ties stay empty",async()=>{
  const {state,run,el,context}=player();
  const a=timed("2",0,200,1), b=timed("3",0,200,2);
  state.trackIndex={cues:[a,b]}; el("playbackReference").value="r";
  context.updateColumnHeadings=()=>{};
  context.api=async()=>({cues:[timed("1",0,200,1),timed("2",0,200,2)]});
  await run("configureReference()");
  assert.equal(run("referenceMatch(reference,state.trackIndex.cues[0]).ordinal"),1);
  state.trackIndex.cues=[timed("t",5,205,1)];
  await run("configureReference()");
  assert.equal(run("referenceMatch(reference,state.trackIndex.cues[0])"),null);
  context.api=async()=>({cues:[timed("1",0,200,1),timed("2",180,400,2)]});
  await run("configureReference()");
  assert.equal(run("referenceMatch(reference,state.trackIndex.cues[0]).id"),"1");
});

test("missing comparison index or page leaves primary editor usable",async()=>{
  const {state,el,run,context}=player();
  state.trackIndex.cues=[timed("1",0,200,1)];
  el("playbackReference").value="r"; context.updateColumnHeadings=()=>{};
  context.api=async()=>{throw Error("missing");};
  await run("configureReference()");
  assert.equal(run("reference"),null);
  context.api=async url=>{if(url.endsWith("index"))return state.trackIndex;throw Error("missing");};
  await run("configureReference()");
  assert.equal(await run("referenceText(reference,state.trackIndex.cues[0])"),"—");
  assert.equal(el("playbackCueText").value,"old");
});

test("navigation stays inside filtered ordinals and reports blocked actions",async()=>{
  const {state,run,context,el}=player();
  state.trackIndex={cue_count:3,cues:[{id:"1"},{id:"2"},{id:"3"}]};
  state.filteredOrdinals=[0,2];
  let moved;
  context.navigateToCue=id=>{moved=id;};
  await run("moveCue(1)");
  assert.equal(moved,"3");
  await run("busy=true;editAction(()=>{})");
  assert.ok(el("playbackSaveStatus").textContent);
});

for(const action of ["timeout","close","error","replace"])test("pending renderer disposal on "+action,async()=>{
  let loaded, fail, expire, disposed=0;
  class Engine {
    constructor(){this._loaded=new Promise(resolve=>{loaded=resolve;});}
    addEventListener(type,fn){if(type==="error") fail=fn;}
    setCurrentTime(){}
    _render(){}
    destroy(){disposed++;}
  }
  const {state,run,context,el}=player({JASSUB:Engine,setTimeout:fn=>{expire=fn;},console:{warn(){}}});
  el("playbackTextOverlay").classList.add=()=>{};
  state.track.format="ass"; context.api=async()=>({content:"styled"});
  const setup=run("setupRenderer()");
  await tick();
  if(action==="timeout")expire();
  else if(action==="error")fail(new Error("worker"));
  else if(action==="replace"){state.track={id:"b",format:"srt"};await run("setupRenderer()");}
  else await run("destroyRenderer()");
  await tick();
  assert.equal(disposed,1);
  loaded(); await setup;
  assert.equal(state.renderer,null);
  assert.equal(disposed,1);
});

test("late content does not target replacement renderer", async()=>{
  const {state,run,context}=player();
  let finish, count=0;
  state.renderer={setTrack(){count++;}};
  context.api=()=>new Promise(resolve=>{finish=resolve;});
  const pending=run("realRefresh()");
  state.renderer={setTrack(){count++;}};
  finish({content:"old"}); await pending;
  assert.equal(count,0);
});

test("text review discard is explicit and never consumes newer typing",async()=>{
  const row={dataset:{reviewEdit:"1"},value:"unsaved"}, c=textReview([row]);
  let yes=false,asked=0,requests=0;
  Object.assign(c,{reviewLoadGeneration:0,unsavedReview:()=>true,window:{confirm(){asked++;return yes;},nyxEncodingChoices(){}},
    $:()=>({value:""}),jsonRequest:async(url,opts)=>{
      if(opts.method==="POST"){requests++;row.value="newer";return {review_id:"new"};}
    }});
  vm.runInNewContext(gui.slice(gui.indexOf("async function loadReview("),gui.indexOf("\n}",gui.indexOf("async function loadReview("))+2),c);
  await c.loadReview();
  assert.equal(asked,1); assert.equal(requests,0);
  yes=true;await c.loadReview("utf-8");
  assert.equal(requests,1);assert.equal(c.activeReviewId,"A");assert.equal(row.value,"newer");
});

test("renderer keeps painting after save refreshes the same track metadata",async()=>{
  let renders=0,disposals=0,error;
  class Engine {
    constructor(){this._loaded=Promise.resolve();}
    addEventListener(_,fn){error=fn;}
    setCurrentTime(){}
    setTrack(){}
    _render(){renders++;}
    destroy(){disposals++;}
  }
  const {state,run,context}=player({JASSUB:Engine});
  state.track.format="ass"; context.api=async()=>({content:"styled"});
  await run("setupRenderer()");
  state.track={...state.track,dirty:false};
  await run("realRefresh()");
  state.renderer._render({});
  assert.equal(renders,1);
  error();
  assert.equal(disposals,1);
  assert.equal(state.renderer,null);
});

test("a failed playing page preserves typing and recovers on seek",async()=>{
  const {state,run,el,context}=player();
  state.followCue=false;
  state.trackIndex={cues:[timed("2",0,1000,1)]};
  el("playbackCueText").value="still editing";
  const overlay=el("playbackTextOverlay");
  overlay.nodes=["stale"];
  overlay.replaceChildren=(...nodes)=>{overlay.nodes=nodes;};
  context.document.createElement=()=>({});
  context.api=async()=>{throw Error("offline");};
  await run("realUpdate()");
  assert.equal(overlay.nodes.length,0);
  assert.equal(el("playbackCueText").value,"still editing");
  context.api=async()=>({revision:0,cues:[{id:"2",text:"recovered"}]});
  await run("realUpdate(true)");
  assert.equal(overlay.nodes[0].textContent,"recovered");
  assert.equal(el("playbackCueText").value,"still editing");
});

test("late OCR start and status cannot select another track or language", async () => {
  for(const stage of ["start","poll"]) {
    const {context,state,el,run} = player();
    let release, count = 0;
    context.api = async () => {
      if (++count === (stage === "start" ? 1 : 2)) await new Promise(r => release=r);
      return {state:"completed", task_id:"1",result_track_id:"private"};
    };
    const op=run("runOcr()");
    await tick();
    if(stage==="start") state.track={id:"b"};
    else el("playbackOcrLanguage").value="Arabic";
    release();
    await op;
    await tick();
    assert.equal(count,stage==="start" ? 1 : 2);
    assert.notEqual(state.track.id,"private");
  }
});

test("switching UI language updates open OCR findings without reloading the track", () => {
  const {state,el,context,run,calls} = player();
  run("updatePreparation=setFollowCue=updateColumnHeadings=showEditorOriginal=()=>{}");
  Object.assign(state.trackIndex,{ocr_language:"eng",ocr_language_name:"English",ocr_issues:["2","4"]});
  el("playbackCueText").value="unsaved";
  el("doc")["nyx:languagechange"]();
  assert.equal(el("ocrFindings").textContent,"English · OCR findings · 2");
  const ar=JSON.parse(file("locales/ar.json")).strings;
  context.window.nyxTranslate=text=>ar[text] || text;
  el("doc")["nyx:languagechange"]();
  assert.equal(el("ocrFindings").textContent,"الإنجليزية · ملاحظات التعرف · 2");
  assert.equal(el("playbackCueText").value,"unsaved");
  assert.deepEqual(calls,[]);
});

test("style jumps respect dirty typing, search and stale sessions", async () => {
  const {state,run,context,el}=player();
  const rows=[{id:"1"},{id:"24",style_issue:true},{id:"37",style_issue:true}];
  state.trackIndex={cue_count:3,cues:rows};
  state.filteredOrdinals=[0,2];
  el("playbackIssue").value="style";
  el("playbackCueText").value="typing";
  let visited;
  context.selectCue=async id=>{visited=id;};
  await run("moveCue(1)");
  assert.equal(visited,undefined);
  assert.equal(el("playbackCueText").value,"typing");
  el("playbackCueText").value="old";
  await run("moveCue(1)");
  assert.equal(visited,"37");
  visited=undefined;
  el("playbackIssue").value="all";
  el("playbackCueText").value="typing";
  context.applyCueEdit=async()=>{ state.track={id:"b"}; el("playbackCueText").value="old"; };
  await run("moveCue(1)");
  assert.equal(visited,undefined);
});
