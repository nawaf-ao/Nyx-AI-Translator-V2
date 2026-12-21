"use strict";

const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const read = name => fs.readFileSync("nyx_ai_translator/gui/static/" + name, "utf8");
const main = read("nyx.js"), playback = read("playback-review.js");
const ar = JSON.parse(read("locales/ar.json"));
function page() {
  const nodes = {};
  const $ = id => nodes[id] ||= {value:"", dataset:{}, style:{}, options:[], children:[], checked:false,
    querySelector:$, querySelectorAll:()=>[], replaceChildren(...a){this.children=a;}, append(a){this.children.push(a);},
    setAttribute(){},removeAttribute(){},classList:{toggle(){},add(){},remove(){}},addEventListener(){}};
  const ctx = vm.createContext({ar,document:{querySelector:$,querySelectorAll:()=>[],createElement:()=>({}),
    documentElement:{lang:"ar"},addEventListener(){}}, window:{addEventListener(){}},localStorage:{getItem:()=>null},
    MutationObserver:class {observe(){}},HTMLSelectElement:class {get value(){return "";} set value(_){}}});
  const run = code => vm.runInContext(code, ctx);
  run(main);
  run("uiLocale=ar; showOcr = scheduleEstimate = updateWorkerLimit = renderPrivacyReceipt = sourceEncodingChoices = () => {}");
  return {$,run};
}

test("Arabic estimates retain the local numbers through a locale switch", async () => {
  const {$,run}=page();
  run('$("#batchTokens").value="900"; validatedPath=$("#pathInput").value="demo.srt"; let calls=0;' +
      'jsonRequest=async()=>{calls++;return {status:"estimated",cues:3,target_count:1,components:{},translation_batches_per_target:2};}');
  await run("refreshEstimate()");
  assert.match($("#estimateState").textContent, /\p{Script=Arabic}/u);
  assert.doesNotMatch($("#estimateExplanation").textContent,/translation batch|unpredictable/);
  run('uiLocale={language:"en",strings:{}}; refreshInterfaceLanguage()');
  assert.match($("#estimateExplanation").textContent,/2 translation batches/);
  assert.equal(run("calls"),1);
});

test("SubNyx folder states and job messages are localized but wire values and paths survive", () => {
  const {$,run}=page();
  run('renderFolderItems({counts:{malformed:1},items:[{path:"a",relative_path:"Save",status:"skipped-existing",detail:"Nyx output already exists"}]})');
  assert.match($("#folderItems").innerHTML,/data-folder-status="skipped-existing"/);
  assert.doesNotMatch($("#folderItems").innerHTML,/Nyx output already exists|>skipped-existing</);
  assert.doesNotMatch($("#folderBuckets").innerHTML,/>malformed/);
  for (const detail of [
    "Nyx output already exists: Nyx.srt",
    "earlier Nyx output is incomplete; translating again; kept unchanged: Nyx.srt",
    "no complete Nyx output; Nyx adds its own file beside Nyx.srt (kept unchanged)",
  ]) {
    const current = detail.replaceAll(/Nyx(?!\.srt)/g, "SubNyx");
    const shown = run("folderDetail(" + JSON.stringify(detail) + ")");
    assert.equal(shown, run("folderDetail(" + JSON.stringify(current) + ")"));
    assert.match(shown, /\p{Script=Arabic}/u);
    assert.match(shown, /\bNyx\.srt/);
  }
  const saved=run('jobMessage({message:"Saved example.ar.srt with QA warnings"})');
  assert.match(saved,/example\.ar\.srt/);assert.doesNotMatch(saved,/Saved|warnings/);
  assert.match(run('jobMessage({message:"project is busy; try again after the current edit finishes"})'), /حاول/);
  assert.equal(run('jobMessage({message:"Other 19"})'), "Other 19");
});

test("approved terms, cue text and user names never become labels", () => {
  const {$,run}=page();
  run('terminologyRows=[{source_term:"Save",target_term:"Edit",status:"approved"}]; renderTerminologyRows()');
  assert.match($("#terminologyRows").innerHTML, /<bdi[^>]*>Save<\/bdi>/);
  assert.doesNotMatch($("#terminologyRows").innerHTML, /confidence|>approved|>Delete</);
  run('renderApprovals({glossary:[{source_term:"Edit",status:"proposed"}]})');
  assert.doesNotMatch($("#reviewGlossary").innerHTML,/>proposed</);
  assert.match($("#reviewMemory").innerHTML, /\p{Script=Arabic}/u);
});

test("style navigation uses displayed ordinals and skips dismissed, filtered and dirty cues", () => {
  const {$,run}=page();
  $("#reviewSeverity").value="style";
  assert.equal(run('reviewRowMatches({severity:"ok", reading:{issues:["cpl"]}})'),true);
  assert.equal(run('reviewRowMatches({severity:"warning", reading:{issues:[]}})'),false);
  const ctx={};
  vm.runInNewContext(playback.slice(playback.indexOf("function issueOrdinal("), playback.indexOf("\n}",playback.indexOf("function issueOrdinal("))+2),ctx);
  const rows=[{id:"10",style_issue:true},{id:"27"},{id:"91",style_issue:true}];
  assert.equal(ctx.issueOrdinal(rows,"10",null,1),2);
  assert.equal(ctx.issueOrdinal(rows,"91",[1,2],1),2);
  assert.equal(ctx.issueOrdinal(rows,"10",[1],1),-1);
  assert.equal(ctx.issueOrdinal(rows,"10",null,-1),2);
});

test("review displays returned measurements, pending edits and local evidence separately", () => {
  const {run}=page();
  run('let data = {cps:null,cpl:17,lines:2,limits:[13,20,2],issues:["cpl"]}');
  const shown=run('readingLabel(data,false)');
  assert.match(shown,/17\/20/);
  assert.ok(shown.includes(ar.strings.Unavailable));
  assert.doesNotMatch(run('readingLabel(data,true)'),/17\/20/);
  run('reviewData={rows:[{original:"<img>"}, {original:"Save"}], glossary:[{source_term:"Save", status:"approved",target_term:"حفظ"}]}');
  const context=run('localContext(reviewData.rows[1],1)');
  assert.match(context,/&lt;img&gt;/);
  assert.match(context,/Save → حفظ/);
  assert.ok(context.includes(ar.strings["Sent context is not recorded here."]));
  run('$("#reviewSeverity").value="style"');
  assert.equal(run('reviewRowMatches({translated:"new", measuredText:"old", reading:data})'),false);
  assert.equal(run('reviewRowMatches({translated:"new", measuredText:"new", reading:data})'),true);
});

test("missing optional readings clear stale numbers only on changed rows", () => {
  const {$,run}=page();
  run('let articles=[$("#first"),$("#second")]; document.querySelectorAll=()=>articles;'+
      'const metric={cps:5,cpl:5,lines:1,limits:[20,42,2],issues:[]};'+
      'reviewData={rows:["a","b"].map(id=>({id,reading:metric,measuredText:id,translated:id}))};'+
      'reviewData.rows[0].translated="new"; updateReadings(null, {a:"new",b:"b"})');
  assert.equal($(".cue-reading").textContent.includes("5/20"),true);
  assert.equal(run("reviewData.rows[0].reading"),null);
  assert.equal(run("reviewData.rows[1].reading.cps"),5);
  run('updateReadings({a:metric,b:metric},{a:"new",b:"b"})');
  assert.equal(run("reviewData.rows[0].reading.cps"),5);
});

test("translated media keeps track zero, a visible source warning and a separate trace", () => {
  const {$,run}=page();
  run('selectedPathInfo={name:"Save.mkv"}; scannedTracks=[{subtitle_ordinal:0,codec:"srt",language:"und",kind:"text"}];'+
    'recommendedTrackOrdinal=0; $("#trackSelect").value="0"; renderTracks({tracks:scannedTracks,recommended:0,confidence:"high",'+
    'explanation:"selected subtitle 0 score=55 confidence=high. Track language is unlabelled. Using ja as the source."},true)');
  assert.equal($("#trackSelect").value,"0");
  assert.match($("#pathStatus").textContent,/Save\.mkv/);
  assert.doesNotMatch($("#pathStatus").textContent,/confidence|subtitle|score/);
  assert.match($("#trackExplanation").textContent,/ja/);
  assert.doesNotMatch($("#trackExplanation").textContent,/score/);
  assert.match($("#trackTrace").textContent,/score=55/);
});

test("settings and audit presentation leave the model, paths, text and form values alone", () => {
  const {$,run}=page();
  run('activeProviderRoute={endpoint_origin:"example.org",endpoint_source:"settings",setup_fields:["api_key"],'+
    'certification_note:""}; refreshManagerNote(activeProviderRoute)');
  assert.doesNotMatch($("#managerNote").textContent,/settings|missing/);
  assert.match($("#managerNote").textContent,/example.org/);
  run('consistencyFindings=[{status:"open", rule:"approved-term-violation",source_path:"test.en.srt",source_text:"Save",'+
     'target_text:"<Edit>",expected:"London",cue_id:9}];renderConsistencyFindings()');
  const html=$("#consistencyFindings").innerHTML;
  assert.doesNotMatch(html,/Approve variant|>open<|Correct cue|suspicious/);
  assert.match(html,/&lt;Edit&gt;/);
  assert.match(html,/test\.en\.srt/);
});
