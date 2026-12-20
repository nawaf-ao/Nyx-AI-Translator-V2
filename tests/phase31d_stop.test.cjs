const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("a stopped job displays its exact saved path in English and Arabic", () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const fn = source.slice(source.indexOf("function jobMessage("), source.indexOf("function jobDetails("));
  const output = "F:\\Café\\ملف $&.srt";
  const job = {state: "stopped", output_path: output, message: "Stopped. Subtitle already saved at " + output};
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const message = vm.runInNewContext("(" + fn.trim() + ")", {t: key => strings[key] || key});
    if (lang === "en") assert.equal(message(job), job.message);
    else {
      assert.match(message(job), /^توقفت الترجمة/);
      assert.ok(message(job).endsWith("\u2066" + output + "\u2069"));
    }
    assert.equal(message({...job, error: "failure"}), "failure");
    assert.equal(message({...job, message: "unrelated"}), "unrelated");
    const revoked = Object.keys(strings).filter(key => key.endsWith("Check for .recovery files beside the output."));
    assert.equal(revoked.length, 2);
    for (const key of revoked) {
      const guidance = message({...job, output_path: null, message: key});
      assert.match(guidance, /\.recovery/);
      if (lang === "ar") assert.match(guidance, /ابحث.*\u2066\.recovery\u2069 بجوار ملف الإخراج/);
    }
  }
});

test("completed jobs run again, interrupted jobs and partial folders retry", () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const fn = source.slice(source.indexOf("function jobActionButtons("), source.indexOf("// Secondary actions"));
  const actions = vm.runInNewContext("(" + fn.trim() + ")", {
    terminalStates: new Set(["stopped", "completed", "completed-with-warnings"]),
    jobReviewButton: () => "", jobButton: (_, action) => action,
  });
  assert.equal(actions({state: "stopped"}), "retry");
  assert.equal(actions({state: "completed"}), "run-again");
  assert.equal(actions({state: "completed-with-warnings", batch_results: [{status: "failed"}]}), "retry");
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const warnings = Object.entries(strings).filter(([k]) => k.startsWith("Check provider usage before retrying."));
    assert.equal(warnings.length, 2);
    if (lang === "ar") assert.ok(warnings.every(([k, v]) => k !== v));
  }
});

test("cost labels distinguish reused work and restart notices are translated", () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const cost = source.slice(source.indexOf("function jobCost("), source.indexOf("function jobStatusBadge("));
  const notice = source.slice(source.indexOf("function jobMessage("), source.indexOf("function jobDetails("));
  const label = "Includes completed work from the original job";
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const context = {t: key => strings[key] || key, escapeText: text => text};
    const renderCost = vm.runInNewContext("(" + cost.trim() + ")", context);
    const message = vm.runInNewContext("(" + notice.trim() + ")", context);
    const job = {usage: {cost: 0.50}};
    assert.ok(renderCost(job).includes("$0.50"));
    assert.equal(renderCost({usage: {cost: 0.5, incomplete_metrics: ["cost"]}}), strings.Unknown);
    assert.equal(renderCost({usage: {no_fee: true}}), strings["No fee"]);
    assert.ok(!renderCost(job).includes(strings[label]));
    assert.ok(strings[label] && renderCost({...job, includes_previous_usage: true}).includes(strings[label]));
    for (const text of ["Recovered after GUI restart.", "Recovered after agent worker interruption."]) {
      const translated = message({state: "stopped", message: text});
      assert.equal(translated, strings[text]);
      assert.equal(message({state: "stopped", message: text + " Check provider usage before retrying."}), translated);
      if (lang === "ar") assert.notEqual(translated, text);
    }
  }
});


test("review validation and provider guidance use the selected GUI language", async () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const jobFn = source.slice(source.indexOf("function jobMessage("), source.indexOf("function jobDetails("));
  const requestFn = source.slice(source.indexOf("async function jsonRequest("), source.indexOf("function certificationLabel("));
  const empty = "remove empty lines inside the edited cue";
  const cooldown = "Provider requested more than 10 minutes of cooldown. Retry later. Resume reuses compatible saved progress. Unfinished requests may already have been billed.";
  const limit = "The model reached its output limit before writing any text. Increase the output token limit or reduce reasoning effort where supported.";
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const t = key => strings[key] || key;
    const jobMessage = vm.runInNewContext("(" + jobFn.trim() + ")", {t});
    const errors = [cooldown, limit, "Provider request too large. Reduce context or batch size.",
      "Provider blocked two full batches. Review saved progress before retrying.",
      "DeepL authentication failed. Check the API key and Free or Pro endpoint.",
      "Gemini model discovery incomplete. Check the selected model and try again."];
    for (const key of [empty, ...errors]) {
      if (lang === "ar") assert.match(strings[key], /[\u0600-\u06ff]/);
      else assert.equal(strings[key], key);
    }
    for (const error of errors) {
      assert.equal(jobMessage({state: "failed", error}), strings[error]);
    }
    const request = vm.runInNewContext("(" + requestFn.trim() + ")", {
      t, showErrorSummary: value => assert.equal(value, strings[empty]),
      fetch: async () => ({ok: false, status: 400, json: async () => ({error: empty})}),
    });
    await assert.rejects(request("/api/review/test/save"), error => error.message === strings[empty]);
  }
});


test("batched DeepL qualification and unknown observations are localized", async () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const label = source.slice(source.indexOf("function certificationLabel("), source.indexOf("function certificationNote("));
  const matrix = source.slice(source.indexOf("async function loadBenchmarks("), source.indexOf("function diagnosticRow("));
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const t = key => strings[key] || key;
    const badge = vm.runInNewContext("(" + label.trim() + ")", {t});
    assert.equal(badge({slug: "ai-deepl", certification: "not-tested"}), strings["Batched translation unverified"]);
    const panel = {};
    const render = vm.runInNewContext("(" + matrix.trim() + ")", {
      t, escapeText: String, $: () => panel, jsonRequest: async () => ({rows: [{cost: null}, {cost: 0}, {cost: 0, no_fee: true}]})
    });
    await render();
    assert.ok(panel.innerHTML.includes(strings.Unknown));
    assert.ok(panel.innerHTML.includes(strings["No fee"]));
    const line = source.split("\n").find(s => s.includes('$("#estimateExplanation").textContent = parts'));
    for (const key of ["Token prices do not apply to this route.", "price not entered; token estimate remains available"]) {
      const note = {};
      vm.runInNewContext(line, {$: () => note, t, parts: [t(key)]});
      assert.ok(note.textContent.endsWith(". " + t("Approximation excludes unpredictable retries.")) && !note.textContent.includes(".."));
    }
    assert.equal(panel.innerHTML.split("$0.000000").length, 2);
  }
});
