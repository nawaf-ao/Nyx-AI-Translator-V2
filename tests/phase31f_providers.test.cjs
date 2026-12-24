const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const base = "nyx_ai_translator/gui/static/";
const script = fs.readFileSync(base + "nyx.js", "utf8");
const section = (start, end) => script.slice(script.indexOf("function " + start + "("), script.indexOf("function " + end + "("));
function context(language) {
  const strings = JSON.parse(fs.readFileSync(base + "locales/" + language + ".json", "utf8")).strings;
  const ctx = {t: key => strings[key] || key, isolate: String, formatTokenCount: String};
  vm.runInNewContext(section("certificationLabel", "updateProviderHint") + section("providerBadge", "providerAction"), ctx);
  return ctx;
}
for (const language of ["en", "ar"]) {
  test("provider history and transaction status in " + language, () => {
    const ctx = context(language);
    const route = {slug: "automatic", certification: "tested", historical: true,
      certification_version: "0.6.2", certification_date: "2026-07-15"};
    const label = ctx.certificationLabel(route);
    assert.match(label, /0\.6\.2/);
    assert.match(label, /2026-07-15/);
    assert.equal(ctx.providerBadge(route)[1], label);
    const limited = ctx.certificationLabel({...route, slug:"ai-openrouter", limited_check_date:"2026-12-16"});
    assert.match(limited, /v0\.6\.2/);
    assert.match(limited, language === "ar" ? /اختبار محدود 2026-12-16/ : /Limited check 2026-12-16/);
    const labels = [label, ctx.certificationLabel({...route, historical: false}),
      ...["blocked", "partial", "not-tested"].map(certification => ctx.certificationLabel({certification}))];
    assert.equal(new Set(labels).size, 5);
    if (language === "ar") labels.forEach(text => assert.match(text, /[\u0600-\u06ff]/));
    const result = ctx.transactionSummary({status: "failed", failure_category: "routing", request_count: 2,
      total_tokens: 8, cost: 0.01, structural_compliance: true, target_script_evidence: false, message: "Recorded openrouter (test/model) · Contact translation returned · retries=1"}, route);
    if (language === "ar") {
      assert.ok(result.includes("وردت ترجمة"));
      assert.doesNotMatch(result, /routing|البنية نجح(?: |$)/);
      assert.ok(result.includes("البنية نجحت"));
    }
    for (const expected of [label, "test/model", ctx.t("routing"), "0.01", "8"]) assert.ok(result.includes(expected));
  });

  test("historical badge and dropdown in " + language, () => {
    const ctx = context(language);
    const route = {category:"Automatic", value:"auto", label:"Auto", certification:"tested", historical:true};
    const select = {};
    ctx.$ = key => key === "#providerSelect" ? select : null;
    ctx.escapeText = String;
    vm.runInNewContext(script.slice(script.indexOf("function renderProviderSelect("), script.indexOf("// One plain sentence per route")), ctx);
    ctx.renderProviderSelect([route]);
    assert.ok(select.innerHTML.includes(">" + ctx.t(route.label) + "</option>"));
    assert.equal(ctx.providerBadge(route)[0], "ready");
    for (const certification of ["partial", "blocked", "compatibility-only", "not-tested"]) {
      const warning = {...route, certification};
      ctx.renderProviderSelect([warning]);
      assert.ok(select.innerHTML.includes(ctx.certificationLabel(warning)));
      assert.equal(ctx.providerBadge(warning)[0], "warning");
    }
  });

  test("undated OpenAI scope in " + language, () => {
    const label = context(language).certificationLabel({slug:"ai-openai", historical:true, certification:"tested"});
    assert.match(label, /gpt-4o-mini/);
    assert.match(label, language === "ar" ? /ويندوز.*لينكس/ : /Windows.*Linux/);
    assert.match(label, language === "ar" ? /التاريخ غير مسجّل/ : /Date not recorded/);
  });

  test("no subtitle reply in " + language, () => {
    const ctx = context(language);
    for (const category of ["rate-limit", "network", "authentication", "quota", "provider-unavailable", "provider-http"]) {
      const contact = category === "network" ? "attempt recorded, response unknown" : "provider returned an error (" + category + ")";
      const summary = ctx.transactionSummary({status:"failed", failure_category:category, request_count:1,
        structural_compliance:false, target_script_evidence:false, message:"Contact " + contact}, {certification:"tested"});
      assert.equal(summary.split(language === "ar" ? "لم تُفحص" : "not checked").length, 3);
      if (language === "ar") assert.doesNotMatch(summary, /[a-z]/i);
      else assert.ok(summary.includes(contact));
    }
  });
}

test("switching language renders the last result without another request", async () => {
  const ctx = context("en");
  const output = {};
  let calls = 0;
  Object.assign(ctx, {activeProviderRoute: {slug:"ai-openai",certification:"tested"}, providerRoutes:[], featureData:[], jobContactMessage:"",
    dataInventory:null, updateQualityHint(){}, updateOcrRuntimeStatus(){}, refreshInputSummary(){}, renderCallWarning(){}, refreshManagerNote(){},
    $:key => key === "#providerResult" ? output : {}, window:{confirm:()=>true},
    async jsonRequest() { calls++; return {status:"failed", failure_category:"rate-limit", request_count:1}; }});
  vm.runInNewContext(section("refreshLocalizedDynamicContent", "renderProviders") + "async " +
    section("runProviderTransactionTest", "loadModels").trim().replace(/async$/, ""), ctx);
  await ctx.runProviderTransactionTest();
  assert.match(output.textContent, /Transaction/);
  ctx.t = context("ar").t;
  ctx.refreshLocalizedDynamicContent();
  assert.match(output.textContent, /اختبار الترجمة/);
  assert.equal(calls, 1);
});
