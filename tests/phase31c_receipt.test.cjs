const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("the receipt displays remote reviewers and fallback destinations for local translation", () => {
  const source = fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/nyx.js"), "utf8");
  const fn = source.slice(source.indexOf("function renderPrivacyReceipt"), source.indexOf("function renderEstimate("));
  const fields = {};
  const render = vm.runInNewContext("(" + fn.trim() + ")", {
    providerRoutes: [], $: id => fields[id] ??= {}, formatTokenCount: String, t: key => key,
  });
  const local = {destination: "this computer", subtitle_text_units: 10, subtitle_characters: 100};
  render({...local, network_transfer: true, reviewer_destination: "OpenRouter"});
  assert.match(fields["#privacyDestination"].textContent, /May leave SubNyx → OpenRouter/);
  render({...local, network_transfer: true, full_review_destination: "OpenRouter",
    fallback_destinations: ["Google Translate or MyMemory"]});
  assert.match(fields["#privacyDestination"].textContent, /OpenRouter.*MyMemory/);
  assert.match(fields["#privacySent"].textContent, /every source and translated cue/);
  render({...local, destination: "this computer only", network_transfer: false});
  assert.equal(fields["#privacyDestination"].textContent, "this computer only");
  assert.doesNotMatch(fields["#privacySent"].textContent, /OpenRouter/);
});

test("legacy defaults explain Free online in English and Arabic alongside any permission warnings", () => {
  const dir = path.join(__dirname, "../nyx_ai_translator/gui/static");
  const source = fs.readFileSync(path.join(dir, "nyx.js"), "utf8");
  const fn = source.slice(source.indexOf("function settingsWarningText"), source.indexOf("function showSettingsWarning"));
  for (const lang of ["en", "ar"]) {
    const {strings} = JSON.parse(fs.readFileSync(path.join(dir, "locales", lang + ".json"), "utf8"));
    const message = vm.runInNewContext("(" + fn.trim() + ")", {t: key => strings[key]});
    const migrated = message(["general.default_provider"]);
    assert.match(migrated, lang === "en" ? /Free online/ : /المجانية عبر الإنترنت/);
    assert.doesNotMatch(migrated, /Invalid saved settings|غير صالحة/);
    assert.match(message(["general.default_provider", "ocr.allow_download"]), /ocr.allow_download/);
  }
});


test("receipt details distinguish reuse, external drafts and key authentication in both languages", () => {
  const source = fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/nyx.js"), "utf8");
  const fn = source.slice(source.indexOf("function renderPrivacyReceipt"), source.indexOf("function renderEstimate("));
  for (const lang of ["en", "ar"]) {
    const fields = {};
    const {strings} = JSON.parse(fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/locales", lang + ".json"), "utf8"));
    const render = vm.runInNewContext("(" + fn.trim() + ")", {
      document: {documentElement:{lang}}, providerRoutes: [], $: id => fields[id] ??= {}, formatTokenCount: String,
      t: key => strings[key] ?? key,
    });
    const row = {destination:"this computer", primary_network_transfer:false, network_transfer:true,
      subtitle_text_units:0, source_cues:10, memory_hits:10, context_characters:72, cast_cues:2,
      authentication_providers:["openrouter"], full_review_destination:"OpenRouter", may_send_drafts:true};
    render(row, {ar: row, fr:{...row, subtitle_text_units:8}});
    const sent = fields["#privacySent"].textContent;
    assert.match(sent, /ar 0.*fr 8.*OpenRouter/);
    assert.match(sent, lang === "ar" ? /على جهازك/ : /starts locally/);
    assert.match(fields["#privacyBreakdown"].textContent, lang === "ar" ? /الذاكرة 10.*السياق 72.*للمصادقة/ : /Memory matches 10.*Context characters 72.*authenticate/);
    render(null);
    assert.equal(fields["#privacyDetails"].hidden, true);
    assert.equal(fields["#privacyBreakdown"].textContent, "");
    assert.doesNotMatch(fields["#privacyDestination"].textContent, /OpenRouter/);
  }
});

test("authorization changes clear stale consent and invalidate the old receipt immediately", () => {
  const source = fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/nyx.js"), "utf8");
  const fields = {}, listeners = {};
  const $ = id => fields[id] ??= {setAttribute(){}, addEventListener(event, fn){ listeners[id] = fn; }};
  const context = { $, document:{getElementById:id => $("#" + id)}, lastEstimate:{}, estimateRevision:3,
    validatedPath:"ten.srt", estimateTimer:null, clearTimeout(){}, setTimeout(){}, refreshEstimate(){}, updateWorkerLimit(){},
    renderPrivacyReceipt:receipt => {context.receipt = receipt;} };
  vm.runInNewContext(source.slice(source.indexOf("function scheduleEstimate"), source.indexOf("function updateProviderApplicability"))
    + source.slice(source.indexOf('  ["contextFile", "fallbackProviders"'), source.indexOf('  $("#loadReview").addEventListener')), context);
  for (const key of ["providerSelect", "fallbackProviders", "targetLanguage", "reviewMaxCues"]) {
    $("#reviewerConsent").checked = true;
    listeners["#" + key]();
    assert.equal($("#reviewerConsent").checked, false);
    assert.equal(context.lastEstimate, null);
    assert.equal(context.receipt, null);
  }
  listeners["#contextFile"]();
  listeners["#nfoContext"]();
  assert.equal(context.estimateRevision, 9);
});
