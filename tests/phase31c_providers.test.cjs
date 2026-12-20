const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/nyx.js"), "utf8");
const request = script.slice(script.indexOf("async function jsonRequest("), script.indexOf("function certificationLabel("));
const form = script.slice(script.indexOf("async function saveProvider("), script.indexOf("async function runProviderHealth("));

for (const lang of ["en", "ar"]) {
  const locale = JSON.parse(fs.readFileSync(path.join(__dirname, "../nyx_ai_translator/gui/static/locales", lang + ".json"), "utf8"));
  test("provider destination confirmation and active environment key in " + lang, async () => {
    const elements = {}, requests = [], confirmations = [];
    let confirm = false, needsConsent = false;
    const context = {
      URL,
      activeProviderRoute: {slug:"ai-azure", label:"Azure", setup_fields:["endpoint", "api_key"],
                            has_api_key:true, credential_source:"environment"},
      document: {documentElement:{lang}, querySelectorAll: () =>
        [{dataset:{providerField:"endpoint"}, value:"https://lan.invalid/api?private=test"}]},
      $: selector => (elements[selector] ||= {}),
      window: {confirm(question) { confirmations.push(question); return confirm; }},
      t: text => locale.strings[text] || text,
      showErrorSummary: message => { elements.error = message; },
      fetch: async (_, options) => {
        const payload = JSON.parse(options.body);
        requests.push(payload);
        if (needsConsent && !payload.confirm_endpoint_change && !payload.clear_api_key) {
          return {ok:false, status:400, json:async () => ({code:"endpoint-consent-required", error:"Confirm"})};
        }
        return {ok:true, json:async () => ({saved:true})};
      },
      refreshProviderRoutes: async () => {},
    };
    const isolate = script.slice(script.indexOf("function isolate(value)"), script.indexOf("\n}", script.indexOf("function isolate(value)")) + 2);
    const msg = script.slice(script.indexOf("function msg("), script.indexOf("\n}", script.indexOf("function msg(")) + 2);
    vm.runInNewContext(isolate + msg + request + form, context);
    const event = {preventDefault() {}};
    await context.saveProvider(event);
    assert.equal(confirmations.length, 0, "keyless or unchanged endpoint accepted by server");
    assert.equal(requests.length, 1);
    needsConsent = true;
    await context.saveProvider(event);
    assert.equal(requests.length, 2, "declined prompt must not resubmit");
    assert.equal(elements.error, undefined);
    assert.equal(confirmations[0], locale.strings["Allow the existing key to be used at this destination?"]
      + " \u2068https://lan.invalid\u2069");
    assert.ok(!confirmations[0].includes("private"));
    confirm = true;
    await context.saveProvider(event);
    assert.equal(requests.length, 4);
    assert.equal(requests[2].confirm_endpoint_change, undefined);
    assert.deepEqual(requests[3], {...requests[2], confirm_endpoint_change:true});
    await context.clearProviderCredential();
    assert.equal(requests[4].clear_api_key, true);
    assert.match(elements["#providerResult"].textContent, lang === "ar" ? /البيئة/ : /environment key is still active/);
    context.fetch = async () => ({ok:false, status:400, json:async () => ({error:"Invalid endpoint"})});
    await context.saveProvider(event);
    assert.equal(confirmations.length, 3, "ordinary errors never ask for consent");
    assert.equal(elements.error, "Invalid endpoint");
  });
}
