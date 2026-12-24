"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const script = new vm.Script(fs.readFileSync("nyx_ai_translator/gui/static/nyx.js", "utf8"));
const defaults = {default_provider:"auto", batch_tokens:900, ocr_language:"English", ocr_engine:"auto",
  source_language:"en", target_language:"ar", ocr_allow_download:false, ocr_install_runtime:false};

function workspace() {
  const nodes = new Map(), calls = [], timers = [];
  function element(id) {
    if (!nodes.has(id)) nodes.set(id, {
      value:"", hidden:true, checked:false, children:[], options:[], style:{}, dataset:{},
      classList:{add(){}, remove(){}, toggle(){}}, querySelector:element,
      querySelectorAll:() => [], addEventListener(){}, dispatchEvent(){}, replaceChildren(...items){this.children = items;},
      setAttribute(){}, removeAttribute(){}, remove(){}, scrollIntoView(){}, focus(){this.focused = true;},
    });
    return nodes.get(id);
  }
  const state = {settings:{...defaults}, selected:["/example/ten.srt"]};
  Object.defineProperty(element("#folderItems"), "innerHTML", {
    set(html) {
      this.html = html;
      state.selected = [...html.matchAll(/data-folder-path="([^"]+)" checked/g)].map(match => match[1]);
    },
    get() { return this.html; },
  });
  const document = {
    querySelector:element, createElement:() => ({}), documentElement:{lang:"en"}, addEventListener(){}, dispatchEvent(){},
    querySelectorAll:selector => selector === "[data-folder-path]:checked"
      ? state.selected.map(folderPath => ({dataset:{folderPath}})) : [],
  };
  const context = vm.createContext({
    document, window:{addEventListener(){}}, console, HTMLSelectElement:class {get value(){return '';} set value(_){}},
    MutationObserver:class {observe(){}}, Event:class {}, CustomEvent:class {},
    localStorage:{getItem(){return null;}, setItem(){}, removeItem(){}},
    setTimeout(fn, ms){timers.push(ms);}, clearTimeout(){}, setInterval(){}, clearInterval(){},
    async fetch(url, options) {
      const body = options.body && JSON.parse(options.body);
      calls.push({url, body});
      let data;
      if (url === "/api/settings") {
        if (state.fail) throw Error("settings unavailable");
        if (body) state.settings = body;
        data = state.settings;
      } else if (url === "/api/path/validate") {
        data = state.path || {path:body.path, name:"ten.sup", suffix:".sup", kind:"file", bytes:2};
      } else if (url === "/api/media/scan") {
        data = state.scan ? await state.scan(body) : {recommended:body.source_language === "ja" ? 1 : null, confidence:"high", explanation:"fixture",
          tracks:["eng", "jpn"].map((language, subtitle_ordinal) => ({language, subtitle_ordinal, kind:"text", codec:"subrip"}))};
      } else if (url === "/api/folders/discover") {
        data = state.discover ? await state.discover(body) : {items:["ten.srt", "two.srt"].map(relative_path => ({
          relative_path, path:body.path + "/" + relative_path, status:"ready", selected:true, selectable:true,
        }))};
      } else if (url === "/api/estimate") {
        data = {status:"estimated", components:{}, translation_batches_per_target:1, cues:10, target_count:1, ...state.notices};
      } else if (url === "/api/jobs/quote/retry") data = {id:"again", state:"completed", summary:{estimate_only:true}};
      else if (url === "/api/projects/consistency/audit") data = {findings:Array(state.count)};
      else if (url === "/api/jobs") data = {id:"new"};
      else if (url === "/api/data/inventory") data = {entries:[]};
      else if (url === "/api/data/cleanup") data = state.removal;
      else if (url === "/api/jobs/old") data = state.history;
      else if (url.startsWith("/api/jobs?")) data = {jobs:[state.history]};
      else throw Error("Unexpected request " + url);
      return {ok:true, json:async () => data};
    },
  });
  script.runInContext(context);
  const run = code => vm.runInContext(code, context);
  run('renderPrivacyReceipt = updateWorkerLimit = updateCallWarning = updateSceneGapVisibility = () => {};');
  run('validatedPath = "/example/ten.sup"; selectedPathInfo = {suffix:".sup"}; activeMode = "subtitle";');
  element("#pathInput").value = "/example/ten.sup";
  element("#ocrPanel").hidden = false;
  element("#ocrEnabled").checked = true;
  element("#ocrLanguage").value = "English";
  element("#batchTokens").value = "900";
  element("#sourceLanguage").value = "en";
  element("#targetLanguage").value = "ar";
  return {run, element, state, calls, timers};
}

for (const download of [false, true]) for (const install of [false, true]) {
  for (const ready of [false, true]) {
    test("download=" + download + " install=" + install + " ready=" + ready, async () => {
      const {run, element, calls, state} = workspace();
      run("ocrRuntimeReady = " + ready);
      element("#settingsOcrDownload").checked = download;
      element("#settingsOcrRuntime").checked = install;
      element("#settingsBatchTokens").value = "900";
      element("#settingsOcrLanguage").value = "English";
      element("#settingsSourceLanguage").value = "en";
      element("#settingsTargetLanguage").value = "ar";
      await run("saveSettings({preventDefault(){}})");
      assert.equal(state.settings.ocr_install_runtime, install);
      assert.equal(state.settings.ocr_allow_download, download);
      element("#ocrConsent").checked = !download;
      await run("loadSettings(true)");
      assert.equal(element("#ocrConsent").checked, download);
      element("#settingsOcrRuntime").checked = !install; // unsaved edit
      await run("refreshEstimate({prepareEmbedded:true})");
      const preview = calls.at(-1);
      assert.equal(preview.url, "/api/estimate");
      assert.equal(preview.body.ocr_install_runtime, install);
      assert.equal(preview.body.ocr_allow_download, download);
      assert.equal(preview.body.prepare_embedded, true);
      element("#ocrConsent").checked = !download;
      run("renderJob = pollJob = () => {}");
      await run("startTranslation()");
      const job = calls.find(call => call.url === "/api/jobs");
      if (!ready && !install) {
        assert.equal(job, undefined);
        assert.ok(element("#ocrInstallationSettings").focused);
      } else {
        assert.ok(job);
        assert.equal(job.body.ocr.install_runtime, install);
        assert.equal(job.body.ocr.allow_download, !download);
      }
    });
  }
}

test("failed reload, missing and malformed saved permissions fail closed", async () => {
  const {run, element, calls, state} = workspace();
  state.settings.ocr_install_runtime = true;
  await run("loadSettings(true)");
  assert.equal(run("workspaceOcrPermissions().install_runtime"), true);
  state.fail = true;
  await run("loadSettings(false)");
  assert.equal(run("workspaceOcrPermissions().install_runtime"), false);
  state.fail = false;
  for (const value of [undefined, null, 1, "false", "true", [], {}]) {
    state.settings.ocr_install_runtime = state.settings.ocr_allow_download = value;
    await run("loadSettings(true)");
    element("#settingsOcrRuntime").checked = true;
    await run("refreshEstimate({prepareEmbedded:true})");
    assert.equal(calls.at(-1).body.ocr_install_runtime, false);
    assert.equal(calls.at(-1).body.ocr_allow_download, false);
  }
});

test("folder estimate uses local preview only", async () => {
  const {run, element, calls, state} = workspace();
  run('activeMode = "folder";');
  element("#pathInput").value = "/example";
  state.path = {path:"/example", name:"example", kind:"folder"};
  await run("validatePath()");
  calls.length = 0;
  element("#estimateOnly").checked = true;
  await run("startTranslation()");
  assert.deepEqual(calls.map(call => call.url), ["/api/estimate"]);
  assert.deepEqual(calls[0].body.selected_inputs, state.selected);
  assert.equal(calls[0].body.prepare_embedded, false);
});

function folderWorkspace(path = "/example") {
  const ui = workspace();
  ui.run('activeMode = "folder"; renderJob = pollJob = () => {};');
  ui.element("#pathInput").value = path;
  ui.state.path = {path:"/example", name:"example", kind:"folder"};
  return ui;
}

function readyFile(name, track) {
  return {relative_path:name, path:"/example/" + name, status:"ready", selected:true, selectable:true, track};
}

for (const path of ["/example", '"/example"', "/example/"]) {
  test("normalized folder submission keeps unchecked files out: " + path, async () => {
    const {run, element, state, calls} = folderWorkspace(path);
    await run("validatePath()");
    assert.equal(element("#pathInput").value, "/example");
    state.selected = ["/example/two.srt"];
    run("updateFolderSelection()");
    state.discover = () => ({items:["two.srt", "new.vtt", "ten.srt"].map(name => readyFile(name))});
    element("#pathInput").value = "'/example/'";
    await run("startTranslation()");
    const jobs = calls.filter(call => call.url === "/api/jobs");
    assert.equal(jobs.length, 1);
    assert.equal(jobs[0].body.input_path, "/example");
    assert.deepEqual(jobs[0].body.selected_inputs, ["/example/two.srt"]);
  });
}

test("changed and missing selections require review before a job can start", async () => {
  const {run, element, state, calls} = folderWorkspace();
  const video = ordinal => readyFile("video.mkv", {ordinal, kind:"text", codec:"subrip", language:"en"});
  state.discover = () => ({items:[video(0), readyFile("lost.srt"), readyFile("keep.vtt"), readyFile("skip.ass")]});
  await run("validatePath()");
  state.discover = () => ({items:[video(1), readyFile("keep.vtt"), {
    ...readyFile("skip.ass"), selectable:false, selected:false, status:"skipped-existing",
  }]});
  element("#pathInput").value = "/example/";
  await run("startTranslation()");
  assert.deepEqual(state.selected, ["/example/keep.vtt"]);
  const notice = element("#folderBuckets").innerHTML;
  assert.match(notice, /lost.srt/);
  assert.match(notice, /video.mkv · track 0/);
  assert.match(notice, /skip.ass/);
  assert.ok(!calls.some(call => call.url === "/api/jobs"));
  await run("startTranslation({detail:2})");
  assert.ok(!calls.some(call => call.url === "/api/jobs"));
  await run("startTranslation({detail:1})");
  assert.deepEqual(calls.find(call => call.url === "/api/jobs").body.selected_inputs, ["/example/keep.vtt"]);
});

test("pending, failed and obsolete target scans cannot replace or submit the checked set", async () => {
  const {run, element, state, calls} = folderWorkspace();
  await run("validatePath()");
  state.selected = ["/example/ten.srt"];
  run("updateFolderSelection()");
  let release;
  state.discover = () => new Promise(resolve => { release = resolve; });
  element("#targetLanguage").value = "fr";
  const old = run("discoverFolder()");
  await run("startTranslation()");
  state.discover = () => {throw Error("offline scan failed");};
  element("#targetLanguage").value = "es";
  await run("discoverFolder()");
  await run("startTranslation()");
  assert.ok(!calls.some(call => call.url === "/api/jobs"));
  state.discover = () => ({items:[readyFile("ten.srt"), readyFile("two.srt")]});
  await run("discoverFolder()");
  release({items:[readyFile("obsolete.srt")]});
  await old;
  assert.deepEqual(state.selected, ["/example/ten.srt"]);
  await run("startTranslation()");
  const jobs = calls.filter(call => call.url === "/api/jobs");
  assert.equal(jobs.length, 1);
  assert.deepEqual(jobs[0].body.selected_inputs, ["/example/ten.srt"]);
  assert.deepEqual(jobs[0].body.target_languages, ["es"]);
});

test("non-runnable history cannot poll or count as active", async () => {
  for (const status of ["created","queued","scanning","translating","waiting-agent","paused","validating","completed"]) {
    const {run, element, calls, state, timers} = workspace();
    state.history = {id:"old", state:status, runnable:false};
    await run('pollJob("old")');
    assert.equal(timers.includes(600), false);
    assert.equal(element("#jobPanel").hidden, true);
    assert.match(element("#toast").textContent, /Invalid saved options/);
    await run("refreshRunningCount()");
    assert.equal(element("#navRunningCount").textContent, "0");
    assert.equal(calls.length, 2);
  }
});

for (const lang of ["en", "ar"]) {
  test(lang + " guidance and keyboard focus for missing reader", async () => {
    const {run, element, state, calls} = workspace();
    const locale = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/" + lang + ".json", "utf8"));
    run("uiLocale = " + JSON.stringify(locale));
    await run("loadSettings(true)");
    const status = element("#ocrRuntimeStatus");
    assert.match(status.textContent, lang === "ar" ? /الإعدادات/ : /Settings/);
    element("#ocrConsent").checked = true;
    element("#settingsOcrRuntime").checked = true;
    state.fail = true;
    await run("saveSettings({preventDefault(){}})");
    await run("startTranslation()");
    assert.equal(calls.some(call => call.url === "/api/jobs"), false);
    assert.equal(element("#ocrInstallationSettings").focused, true);
    assert.match(element("#toast").textContent, lang === "ar" ? /الإعدادات/ : /Settings/);
    state.fail = false;
    state.settings.ocr_install_runtime = true;
    await run("loadSettings(true)");
    assert.match(status.textContent, lang === "ar" ? /الاستخراج/ : /extractor/);
    run("ocrRuntimeReady = true; updateOcrRuntimeStatus()");
    assert.match(status.textContent, lang === "ar" ? /الإنجليزية/ : /English model/);
    assert.match(status.textContent, lang === "ar" ? /إذن التنزيل/ : /download permission/);
  });
}

test("SUP status follows language changes without changing the filename", async () => {
  const {run, element} = workspace();
  await run("validatePath()");
  const status = element("#pathStatus");
  assert.equal(status.textContent, "\u2068ten.sup\u2069 · file · 1 KB · ready to translate");
  const ar = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8"));
  run("uiLocale = " + JSON.stringify(ar) + "; refreshLocalizedDynamicContent()");
  assert.equal(status.textContent, "\u2068ten.sup\u2069 · ملف · 1 كيلوبايت · جاهز للترجمة");
  assert.match(ar.strings["OCR defaults"], /التعرّف الضوئي/);
  assert.match(ar.strings["Allow verified OCR component and language downloads in playback"], /في مشغّل الفيديو/);
});

for (const lang of ["en", "ar"]) {
  const locale = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/" + lang + ".json", "utf8"));
  test(lang + " confirms the displayed revision and reports partial cleanup", async () => {
    const {run, element, state, calls} = workspace();
    run("uiLocale = " + JSON.stringify(locale));
    state.removal = {status:"partial", removed_files:1,
      note:"Cleanup stopped after removing some verified items. Remaining items were preserved."};
    run('renderDataInventory({entries:[{id:"ocr-cache",cleanup_allowed:true,revision:"original"}]})');
    assert.match(element("#dataInventory").innerHTML, /data-revision="original"/);
    run("window.confirm = () => false");
    await run('cleanupDataCategory("ocr-cache", "original")');
    assert.equal(calls.length, 0);
    run("window.confirm = () => true");
    await run('cleanupDataCategory("ocr-cache", "original")');
    assert.deepEqual(calls[0].body, {category:"ocr-cache", confirmed:true, revision:"original"});
    assert.equal(calls[1].url, "/api/data/inventory");
    assert.equal(element("#settingsTransferStatus").textContent, locale.strings[state.removal.note]);
  });

  test(lang + " shows the source warning and actual numbered translation path", () => {
    const {run, element} = workspace();
    run("uiLocale = " + JSON.stringify(locale));
    const path = "/example/ten.ar.2.srt";
    const message = "Warning: preserved the source file. Saved output to " + path;
    const job = {id:"numbered", state:"completed", summary:{estimate_only:false},
      events:[{message}], output_path:path};
    run("renderJob(" + JSON.stringify(job) + ")");
    const warning = element("#jobEvents").children[0].textContent;
    assert.equal(warning, lang === "en" ? message :
      locale.strings["Warning: preserved the source file. Saved output to {path}"].replace("{path}", "\u2068" + path + "\u2069"));
    assert.ok(warning.includes(path));
    assert.equal(element("#outputPath").textContent, path);
    assert.equal(element("#outputArtifact").hidden, false);
  });

  test(lang + " history distinguishes saved estimates and uses the retry endpoint", async () => {
    const {run, element, calls} = workspace();
    run("uiLocale = " + JSON.stringify(locale));
    const estimate = {id:"quote", state:"completed", summary:{estimate_only:true,
      input_path:"/example/ten.srt", target_languages:["ar"], provider:"unused-route"}};
    const translation = {id:"other", state:"completed", summary:{input_path:"/example/two.srt",
      target_languages:["ar"], provider:"real-route"}};
    run("renderJobs(" + JSON.stringify([estimate, translation]) + ")");
    const html = element("#jobsList").innerHTML;
    const [row, other] = html.split('data-job-row="other"');
    assert.ok(row.includes(lang === "ar" ? "اللغة الهدف" : "Target language"));
    assert.ok(row.includes(lang === "ar" ? "<small>تقدير</small>" : "<small>Estimate</small>"));
    assert.ok(row.includes('data-job-action="retry" data-job-id="quote"'));
    assert.ok(row.includes(lang === "ar" ? "إعادة التقدير" : "Estimate again"));
    assert.doesNotMatch(row, /unused-route|Translated to|تُرجمت إلى|Run again|تشغيل مجددًا/);
    assert.ok(other.includes("real-route"));
    assert.ok(other.includes(lang === "ar" ? "تشغيل مجددًا" : "Run again"));
    run("renderJobs(" + JSON.stringify([translation]) + ")");
    assert.ok(element("#jobsList").innerHTML.includes(locale.strings["Translated to"]));
    run("loadJobs = async () => {}");
    await run('runJobAction("quote", "retry")');
    assert.equal(run("activeJobId"), "again");
    assert.equal(element("#toast").textContent, undefined);
    assert.equal(calls[0].url, "/api/jobs/quote/retry");
    assert.equal(JSON.stringify(calls[0].body), "{}");
  });
}

test("estimate hints and folder type follow intent and language", async () => {
  const {run, element, state} = workspace();
  const ar = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8"));
  const hint = element("#actionHint"), status = element("#pathStatus");
  await run("validatePath()");
  assert.match(hint.textContent, /Translation runs/);
  element("#estimateOnly").checked = true;
  run("refreshInputSummary()");
  assert.match(hint.textContent, /local estimate/);
  assert.match(status.textContent, /ready to estimate/);
  state.path = {path:"/example/folder", name:"folder", kind:"folder"};
  element("#pathInput").value = state.path.path;
  await run('activeMode = "folder"; validatePath()');
  assert.match(status.textContent, /Folder “.*folder.*” · Matching files \(2\)/);
  assert.match(hint.textContent, /local estimate/);
  run("uiLocale = " + JSON.stringify(ar) + "; refreshLocalizedDynamicContent()");
  assert.match(status.textContent, /المجلد «.*folder.*» · الملفات المطابقة \(2\)/);
  assert.equal(hint.textContent, "جاهز للتقدير المحلي. لن تبدأ أي ترجمة.");
  element("#estimateOnly").checked = false;
  run("refreshInputSummary()");
  assert.match(hint.textContent, /الترجمة في الخلفية/);
});


test("live language switch relabels inventory without losing the approved revision", async () => {
  const {run, element, state, calls} = workspace();
  const ar = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8"));
  run('renderDataInventory({entries:[{id:"ocr-cache", file_count:2, revision:"keep-me", cleanup_allowed:true}]})');
  assert.match(element("#dataInventory").innerHTML, /Files: 2/);
  const before = calls.length;
  run("uiLocale = " + JSON.stringify(ar) + "; refreshLocalizedDynamicContent()");
  assert.match(element("#dataInventory").innerHTML, /الملفات: 2/);
  assert.match(element("#dataInventory").innerHTML, /data-revision="keep-me"/);
  assert.equal(calls.length, before);
  assert.match(run('loggingWarning("DiagnosticRotationDeferred")'), /تدوير السجلات/);
  assert.match(run('loggingWarning("")'), /التسجيل غير متاح/);
  assert.match(run('t("Nothing is stored here yet.")'), /هنا بعد/);
  state.history = {id:"old", state:"completed", summary:{estimate_only:true}, artifacts:{estimate:"out.json"}};
  run('renderJob = () => {}');
  await run('pollJob("old")');
  assert.equal(element("#toast").textContent, ar.strings["Estimate completed; no provider request was made"]);
  const details = run('jobDetails({id:"old", state:"completed", report_path:"C:\\\\media\\\\report.json"}, false)');
  assert.match(details, /<dd dir="ltr"><code dir="ltr">C:\\media\\report\.json/);
  run('uiLocale = {language:"en", strings:' + JSON.stringify(JSON.parse(
    fs.readFileSync("nyx_ai_translator/gui/static/locales/en.json", "utf8")).strings) +
    '}; refreshLocalizedDynamicContent()');
  assert.match(element("#dataInventory").innerHTML, /Files: 2/);
  assert.match(run('loggingWarning("DiagnosticRotationDeferred")'), /Log rotation is delayed/);
});

test("glossary and audit counts distinguish one from zero and many", async () => {
  const {run, element, state} = workspace();
  const panel = element("#estimateExplanation");
  panel.append = child => panel.children.push(child);
  for (const count of [1, 2, 0]) {
    panel.children = [];
    state.notices = {glossary_pair_skipped:count};
    await run("refreshEstimate({prepareEmbedded:true})");
    assert.equal(panel.children.length, count ? 1 : 0);
    if (count) assert.ok(panel.children[0].textContent.startsWith(count === 1 ? "Skipped 1 approved entry " : "Skipped 2 approved entries "));
    state.count = count;
    await run('activeProject = {path:"synthetic"}; consistencyPairs = [{}]; renderConsistencyFindings = () => {}; runConsistencyAudit()');
    assert.equal(element("#consistencyStatusText").textContent, `${count} ${count === 1 ? "finding" : "findings"}. No provider requests.`);
  }
  const ar = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8"));
  run("uiLocale = " + JSON.stringify(ar));
  state.count = state.notices.glossary_pair_skipped = 1;
  await run("refreshEstimate({prepareEmbedded:true})");
  await run("runConsistencyAudit()");
  assert.equal(panel.children[0].textContent, ar.strings["Skipped {count} approved entries for a different language pair. Check the glossary languages."].replace("{count}", "1"));
  assert.equal(element("#consistencyStatusText").textContent, ar.strings["{count} findings. No provider requests."].replace("{count}", "1"));
});

test("resume notices keep their own direction apart from the batch count", async () => {
  const {run, element, state} = workspace();
  const panel = element("#estimateExplanation");
  panel.append = child => panel.children.push(child);
  state.notices = {checkpoint_notice:"Charge warning", history_notice:"History unavailable"};
  await run("refreshEstimate({prepareEmbedded:true})");
  assert.match(panel.textContent, /1 translation batch/);
  assert.deepEqual(panel.children.map(line => line.textContent), Object.values(state.notices));
  assert.ok(panel.children.every(line => line.dir === "auto"));
});

test("media scan follows source, preserves explicit zero and never treats unavailable Auto as zero", async () => {
  const {run, element} = workspace();
  run('activeMode = "media"; validatedPath = "/test.mkv"; selectedPathInfo = {name:"test.mkv"};');
  element("#trackSelect").value = "auto";
  element("#sourceLanguage").value = "ja";
  await run("scanMedia()");
  assert.equal(run("selectedMediaTrack().language"), "jpn");
  element("#sourceLanguage").value = "de";
  await run("scanMedia(true)");
  assert.equal(run("selectedMediaTrack()"), null);
  element("#trackSelect").value = "0";
  await run("scanMedia(true)");
  assert.equal(run("selectedMediaTrack().language"), "eng");
});

function mediaWorkspace() {
  const ui = workspace();
  ui.run('activeMode = "media"; renderJob = pollJob = () => {};');
  ui.state.path = {path:"/test.mkv", name:"test.mkv", suffix:".mkv", kind:"file", bytes:1000};
  ui.element("#sourceLanguage").value = "ja";
  ui.element("#pathInput").value = '"/test.mkv"';
  // Replacing the option list resets a native select to its first option.
  Object.defineProperty(ui.element("#trackSelect"), "innerHTML", {set() { this.value = "auto"; }});
  return ui;
}

test("a quoted video path submits the explicit non-recommended track without another scan", async () => {
  const {run, element, calls} = mediaWorkspace();
  await run("validatePath()");
  assert.equal(element("#pathInput").value, "/test.mkv");
  assert.equal(run("selectedMediaTrack().subtitle_ordinal"), 1);
  element("#trackSelect").value = "0";
  await run("startTranslation()");
  assert.equal(calls.filter(call => call.url === "/api/media/scan").length, 1);
  assert.equal(calls.find(call => call.url === "/api/jobs").body.track, "0");
});

test("equivalent media validation preserves the choice but a replacement at that ordinal requires a choice", async () => {
  const {run, element, state, calls} = mediaWorkspace();
  await run("validatePath()");
  element("#trackSelect").value = "0";
  element("#pathInput").value = "'/test.mkv'";
  await run('validatedPath = ""; validatePath()');
  assert.equal(element("#trackSelect").value, "0");
  let finish;
  state.scan = () => new Promise(resolve => { finish = resolve; });
  const scan = run("scanMedia(true)");
  await run("startTranslation()");
  finish({recommended:0, confidence:"high", tracks:[
    {subtitle_ordinal:0, language:"spa", kind:"text", codec:"subrip"},
  ]});
  await scan;
  await run("startTranslation()");
  assert.equal(element("#trackSelect").value, "");
  assert.ok(!calls.some(call => call.url === "/api/jobs"));
  element("#trackSelect").value = "0";
  await run("startTranslation()");
  assert.equal(calls.find(call => call.url === "/api/jobs").body.track, "0");
});


test("uncertain encoding previews use text and the current embedded estimate", () => {
  const {run, element, calls} = workspace();
  const panel = element("#sourceEncodingChoices");
  panel.append = (...items) => panel.children.push(...items);
  run('document.createElement = () => ({children:[], append(...items){this.children.push(...items);}, add(){}, setAttribute(){}});');
  run('globalThis.Option = class {}; sourceEncodingChoices([{encoding:"cp1252", preview:"<i>Price</i>"}], true)');
  assert.equal(panel.hidden, false);
  const [button, , sample] = panel.children[1].children;
  assert.equal(sample.textContent, "<i>Price</i>");
  assert.equal(sample.innerHTML, undefined);
  button.onclick();
  assert.equal(element("#inputEncoding").value, "windows-1252");
  assert.equal(run("prepareEmbeddedEstimate"), true);
  assert.equal(panel.children.length, 0);
  assert.equal(calls.length, 0);
});


test("Arabic source notices keep folder keys, track score and source language intact", () => {
  const {run, element} = workspace();
  const ar = JSON.parse(fs.readFileSync("nyx_ai_translator/gui/static/locales/ar.json", "utf8"));
  const message = "Subtitle encoding is uncertain. Compare the samples and choose an encoding.";
  const trace = "score=68: +15 unlabelled; +50 text subtitle. Track language is unlabelled. Using ja as the source.";
  run('renderFolderItems({items:[{status:"encoding-uncertain",relative_path:"Price.srt",detail:' +
      JSON.stringify(message) + '}],counts:{"encoding-uncertain":1}})');
  const row = element("#folderItems").innerHTML;
  assert.match(row, /data-folder-status="encoding-uncertain"/);
  assert.match(row, />Encoding uncertain</);
  assert.match(element("#folderStatusFilter").innerHTML, /value="encoding-uncertain">Encoding uncertain/);
  assert.match(element("#folderBuckets").innerHTML, /Encoding uncertain/);
  run("uiLocale = " + JSON.stringify(ar));
  for (const text of ["Encoding uncertain", message]) {
    assert.match(run("localizedValue(" + JSON.stringify(text) + ")"), /[\u0600-\u06ff]/);
  }
  run('globalThis.trackText = {parentElement:{id:"trackExplanation",closest(){return null;}}, nodeValue:' +
      JSON.stringify(trace) + '}; localizeTextNode(trackText)');
  const localized = run("trackText.nodeValue");
  assert.match(localized, /score=68.*\+15.*[\u0600-\u06ff].*ja/);
  assert.doesNotMatch(localized, /unlabelled|as the source/);
  run('uiLocale = {language:"en",strings:{}}; localizeTextNode(trackText)');
  assert.equal(run("trackText.nodeValue"), trace);
});

test("inspection preserves an explicit OCR language and keeps metadata scoped to Auto", () => {
  const {element,run}=workspace(), select=element("#ocrLanguage");
  select.appendChild=opt=>{opt.remove=()=>select.options.splice(select.options.indexOf(opt),1); select.options.push(opt);};
  run('document.createElement=()=>({dataset:{}});showOcr=()=>{};selectedMediaTrack=()=>({kind:"image",language:"ara",ocr_language:"Arabic"});updateOcrForTrack()');
  assert.equal(select.value,"English");
  select.value="auto";
  run("updateOcrForTrack()");
  assert.equal(select.options[0].value,"auto");
  run('selectedMediaTrack=()=>({kind:"image",language:"und"});updateOcrForTrack()');
  assert.equal(select.options.length,0);
  assert.equal(select.value,"auto");
});
