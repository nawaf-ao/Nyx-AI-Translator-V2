"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const root = path.join(__dirname, "../nyx_ai_translator/gui/static");
const source = fs.readFileSync(path.join(root, "nyx.js"), "utf8");
const jobFn = source.slice(source.indexOf("function jobMessage("), source.indexOf("function jobDetails("));
const keys = [
  "Subtitle saved — review incomplete.",
  "The provider rejected optional review due to quota.",
  "The provider rejected the optional review. Check the provider settings.",
  "Review delivery is uncertain. The request may have been billed. Check provider usage before retrying.",
  "Further provider work was skipped. Saved to {path}",
  "Resume stopped. Saved progress conflicts or cannot be verified. Starting a new translation without resume may repeat requests and incur charges.",
  "Could not save translation progress. Work since the last save may be missing. Check provider usage before resuming.",
  "Saving translation progress failed. A parallel request lost its reply and may have been billed. Check provider usage and saved progress before retrying."
];

test("review status and cost warnings stay localized in progress, saved jobs and folder results", () => {
  const [title, quota, rejected, uncertain, destination, ...errors] = keys;
  const file = "C:\\local\\ملف $& {path}.fr.srt";
  for (const lang of ["en", "ar", "fa", "id", "fr", "vi", "pt-BR", "da", "es", "it"]) {
    const uiLocale = JSON.parse(fs.readFileSync(path.join(root, "locales", lang + ".json"), "utf8"));
    const {strings} = uiLocale;
    const jobMessage = vm.runInNewContext(
      source.slice(source.indexOf("function t("), source.indexOf("// Previews live only")) +
      source.slice(source.indexOf("function isolate(value)"), source.indexOf("\n}", source.indexOf("function isolate(value)")) + 2) +
      jobFn + "\njobMessage", {uiLocale, window:{}, folderStatus:s => s});
    for (const key of keys) {
      assert.ok(strings[key]?.trim(), lang + " missing " + key);
      if (lang !== "en") assert.notEqual(strings[key], key);
    }
    for (const reason of [quota, rejected, uncertain]) {
      const notice = [title, reason, destination.replace("{path}", () => file)].join(" ");
      const expected = [strings[title], strings[reason],
        strings[destination].replace("{path}", () => "\u2068" + file + "\u2069")].join(" ");
      assert.equal(jobMessage({message:notice}), expected);
      assert.equal(jobMessage({message:"Warning: " + notice}), expected);
      assert.equal(jobMessage({message:notice, inFolder:true}), expected);
      const batch = "Batch saved 1 translated subtitle(s) next to their source files: completed-with-warnings=1";
      assert.ok(jobMessage({message:notice + "\n" + batch}).startsWith(expected));
    }
    for (const error of errors) assert.equal(jobMessage({error}), strings[error]);
    assert.equal(jobMessage({message:"Unrecognized local message"}), "Unrecognized local message");
  }
});
